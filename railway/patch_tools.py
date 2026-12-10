"""Build-time patch: three MCP tools for cleaning up and checking who Sellbird found.

  icp_audit        read-only: scores every company and person against the ICP, with reasons.
  prospect_skip    takes one NOT-yet-contacted person out of the writing queue (reversible).
  company_remove   deletes one company and its people, only when nothing was ever sent,
                   drafted or answered for them.

Run after patch_signals.py:  python patch_tools.py /app
"""
import shutil
import sys
from pathlib import Path

root = Path(sys.argv[1])


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:60]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


# 0. The audit logic lives in railway/icp_audit.py.
shutil.copy(Path(__file__).with_name("icp_audit.py"), root / "sellbird" / "icp_audit.py")

# 1. The agent may call the two cleanup routes (and they are logged like every agent call).
sub("sellbird/agent_policy.py",
    '    ("POST", r"/api/signals/propose"),     # a recommendation; you confirm each signal\n',
    '    ("POST", r"/api/signals/propose"),     # a recommendation; you confirm each signal\n'
    '    ("POST", r"/api/prospects/[^/]+/skip"),    # only someone not yet contacted; sends nothing\n'
    '    ("POST", r"/api/companies/[^/]+/remove"),  # only a company with no outreach history\n')
sub("sellbird/agent_policy.py",
    '    (r"/api/signals/propose", "Recommend signals for you to confirm"),\n',
    '    (r"/api/signals/propose", "Recommend signals for you to confirm"),\n'
    '    (r"/api/prospects/[^/]+/skip", "Skip a person who was never contacted"),\n'
    '    (r"/api/companies/[^/]+/remove", "Remove a company nothing was ever sent to"),\n')

# 2. The two dashboard routes.
sub("sellbird/dashboard.py",
    '@app.get("/api/companies/{company_id}/profile")',
    '''_OUTREACH_TABLES = ("outbox", "conversations", "meetings", "consents", "texts", "leads", "mentions")


async def _outreach_history(prospect_ids: list[str]) -> str:
    """The first table that has a row for any of these people, or ''."""
    if not prospect_ids:
        return ""
    marks = ",".join("?" for _ in prospect_ids)
    for table in _OUTREACH_TABLES:
        rows = await query_db(
            f"SELECT 1 AS x FROM {table} WHERE prospect_id IN ({marks}) LIMIT 1", tuple(prospect_ids))
        if rows:
            return table
    return ""


@app.post("/api/prospects/{prospect_id}/skip")
async def skip_prospect(prospect_id: str, request: Request):
    """Take one person who was never contacted out of the writing queue: {"why": "..."}.
    They become Lost (the stage page can move them back). Sends nothing."""
    try:
        body = await request.json()
    except ValueError:
        body = None
    why = str((body or {}).get("why") or "").strip()[:300] if isinstance(body, dict) else ""
    state = _state()
    await state.init_db()
    rows = await query_db("SELECT status FROM prospects WHERE id = ?", (prospect_id,))
    if not rows:
        return _refuse("No such person.", 404)
    if rows[0]["status"] not in ("new", "queued"):
        return _refuse("Only someone who hasn't been contacted can be skipped.", 409)
    if await _outreach_history([prospect_id]):
        return _refuse("This person already has a draft or a record, so skipping is yours to do.", 409)
    await state.update_prospect_status(prospect_id, "lost")
    await state.set_stage(prospect_id, "lost", by=_who(request), reason=why or "Skipped: not in the ICP",
                          manual=True)
    return {"success": True, "prospect_id": prospect_id, "status": "lost"}


@app.post("/api/companies/{company_id}/remove")
async def remove_company(company_id: str, request: Request):
    """Delete one company and its people, only when none of them was ever written to,
    drafted for, answered or booked: {"why": "..."}. Refuses otherwise."""
    from sellbird.state import _new_id
    try:
        body = await request.json()
    except ValueError:
        body = None
    why = str((body or {}).get("why") or "").strip()[:300] if isinstance(body, dict) else ""
    state = _state()
    await state.init_db()
    company = await query_db("SELECT id, name, domain FROM companies WHERE id = ?", (company_id,))
    if not company:
        return _refuse("No such company.", 404)
    people = await query_db("SELECT id, status FROM prospects WHERE company_id = ?", (company_id,))
    if any(p["status"] not in ("new", "lost") for p in people):
        return _refuse("Someone here has been contacted or has replied, so removing it is yours to do.", 409)
    ids = [p["id"] for p in people]
    hit = await _outreach_history(ids)
    if hit:
        return _refuse(f"There is a record for this company in {hit}, so removing it is yours to do.", 409)
    async with state._connect() as db:
        if ids:
            marks = ",".join("?" for _ in ids)
            await db.execute(f"DELETE FROM stage_events WHERE prospect_id IN ({marks})", tuple(ids))
            await db.execute(f"DELETE FROM observations WHERE prospect_id IN ({marks})", tuple(ids))
            await db.execute(f"DELETE FROM prospects WHERE id IN ({marks})", tuple(ids))
        await db.execute("DELETE FROM observations WHERE company_id = ?", (company_id,))
        await db.execute("DELETE FROM companies WHERE id = ?", (company_id,))
        await db.execute(
            "INSERT INTO actions (id, action_type, agent, details_json) VALUES (?, ?, ?, ?)",
            (_new_id(), "company_removed", "agent", json.dumps({
                "company_id": company_id, "name": company[0]["name"], "domain": company[0]["domain"],
                "people_removed": len(ids), "why": why, "by": _who(request)})))
        await db.commit()
    return {"success": True, "removed": company[0]["name"], "people_removed": len(ids)}


@app.get("/api/companies/{company_id}/profile")''')

# 3. The three MCP tools.
sub("sellbird/mcp_server.py",
    '        return await guarded(lambda c: c.post("/api/signals/propose", {"codes": codes, "why": why}))\n',
    '        return await guarded(lambda c: c.post("/api/signals/propose", {"codes": codes, "why": why}))\n'
    '\n'
    '    @server.tool()\n'
    '    async def prospect_skip(prospect_id: str, why: str = "") -> dict:\n'
    '        """Take one person who was never contacted out of the writing queue, with a short\n'
    '        reason in `why`. They become Lost and can be moved back with person_set_stage. It\n'
    '        refuses anyone with a draft, a send or a reply: that stays the user\'s."""\n'
    '        return await guarded(lambda c: c.post(f"/api/prospects/{prospect_id}/skip", {"why": why}))\n'
    '\n'
    '    @server.tool()\n'
    '    async def company_remove(company_id: str, why: str = "") -> dict:\n'
    '        """Delete one company and its people, for a company that is clearly not a target. It\n'
    '        refuses when anyone there was ever contacted, drafted for, answered or booked, and\n'
    '        the removal is logged. It cannot be undone, and a later search may find it again."""\n'
    '        return await guarded(lambda c: c.post(f"/api/companies/{company_id}/remove", {"why": why}))\n'
    '\n'
    '    @server.tool()\n'
    '    async def icp_audit() -> dict:\n'
    '        """Check every company and person Sellbird found against the ICP (industries, titles,\n'
    '        size, places) and say who fits and why not. Read-only. Run it after a discovery run."""\n'
    '        from sellbird.icp_audit import audit\n'
    '        async def run(c):\n'
    '            def rows(x):\n'
    '                return x.get("result", []) if isinstance(x, dict) else (x or [])\n'
    '            return audit((await c.get("/api/company")), rows(await c.get("/api/companies")),\n'
    '                         rows(await c.get("/api/prospects")))\n'
    '        return await guarded(run)\n')

print("patched")
