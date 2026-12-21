"""Build-time patch: MCP tools for saving, checking and cleaning up companies and people.

  company_add      records a company (matched on its domain, so it is never added twice).
  company_update   changes the details of one company.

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

# 3. Saving and updating companies: the routes, then their tools. Sends nothing.
sub("sellbird/agent_policy.py",
    '    ("POST", r"/api/companies/[^/]+/remove"),  # only a company with no outreach history\n',
    '    ("POST", r"/api/companies/[^/]+/remove"),  # only a company with no outreach history\n'
    '    ("POST", r"/api/companies"),               # records a company; sends nothing\n'
    '    ("POST", r"/api/companies/[^/]+"),         # its details; sends nothing\n')
sub("sellbird/agent_policy.py",
    '    (r"/api/companies/[^/]+/remove", "Remove a company nothing was ever sent to"),\n',
    '    (r"/api/companies/[^/]+/remove", "Remove a company nothing was ever sent to"),\n'
    '    (r"/api/companies", "Add a company"),\n'
    '    (r"/api/companies/[^/]+", "Update a company"),\n')
sub("sellbird/dashboard.py",
    '@app.get("/api/companies/{company_id}/profile")',
    '''_COMPANY_FIELDS = {"name": 200, "website": 500, "industry": 200, "company_size": 100,
                   "location": 200, "phone": 50, "description": 2000, "notes": 4000}


async def _company_input(request: Request) -> dict:
    """The non-empty company fields in the body, trimmed and capped."""
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return {}
    fields = {k: str(body.get(k) or "").strip()[:cap] for k, cap in _COMPANY_FIELDS.items()}
    return {k: v for k, v in fields.items() if v}


def _company_domain(website: str) -> str:
    from sellbird.collectors.discover import normalize_domain
    try:
        domain = normalize_domain(website)
    except ValueError:
        return ""
    return domain if "." in domain and " " not in domain else ""


@app.post("/api/companies")
async def add_company_route(request: Request):
    """Record one company. One already known by that domain (or, with no website, by
    that name and place) is returned untouched."""
    from sellbird.models.company import Company
    fields = await _company_input(request)
    if not fields.get("name"):
        return _refuse("A company needs a name.", 400)
    domain = _company_domain(fields.get("website", ""))
    if fields.get("website") and not domain:
        return _refuse("That website isn't a web address.", 400)
    state = _state()
    await state.init_db()
    if domain:
        found = await query_db("SELECT id FROM companies WHERE domain = ?", (domain,))
    else:
        found = await query_db(
            "SELECT id FROM companies WHERE domain = '' AND lower(name) = lower(?) "
            "AND lower(location) = lower(?)", (fields["name"], fields.get("location", "")))
    if found:
        return {"success": True, "company_id": found[0]["id"], "created": False,
                "message": "Already recorded. Nothing was changed; use company_update."}
    company_id = await state.add_company(Company(**fields, domain=domain, source=_who(request)))
    return {"success": True, "company_id": company_id, "created": True}


@app.post("/api/companies/{company_id}")
async def update_company_route(company_id: str, request: Request):
    """Change the fields given; the rest stay as they are."""
    from sellbird.state import _new_id
    fields = await _company_input(request)
    if not fields:
        return _refuse("Nothing to change.", 400)
    state = _state()
    await state.init_db()
    if not await query_db("SELECT id FROM companies WHERE id = ?", (company_id,)):
        return _refuse("No such company.", 404)
    if "website" in fields:
        domain = _company_domain(fields["website"])
        if not domain:
            return _refuse("That website isn't a web address.", 400)
        if await query_db("SELECT id FROM companies WHERE domain = ? AND id != ?", (domain, company_id)):
            return _refuse("Another company already has that website.", 409)
        fields["domain"] = domain
    async with state._connect() as db:
        columns = ", ".join(f"{k} = ?" for k in fields)
        await db.execute(f"UPDATE companies SET {columns}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                         (*fields.values(), company_id))
        # People carry their own copy of these, and it is what a draft is written from.
        for column, mine in (("name", "company"), ("industry", "industry"), ("company_size", "company_size")):
            if column in fields:
                await db.execute(f"UPDATE prospects SET {mine} = ? WHERE company_id = ?",
                                 (fields[column], company_id))
        await db.execute(
            "INSERT INTO actions (id, action_type, agent, details_json) VALUES (?, ?, ?, ?)",
            (_new_id(), "company_updated", _who(request), json.dumps(
                {"company_id": company_id, "changed": sorted(fields), "by": _who(request)})))
        await db.commit()
    return {"success": True, "company_id": company_id, "changed": sorted(fields)}


@app.get("/api/companies/{company_id}/profile")''')
sub("sellbird/mcp_server.py",
    '    @server.tool()\n    async def company_contacts(company_id: str) -> dict:\n',
    '''    @server.tool()
    async def company_add(name: str, website: str = "", industry: str = "", company_size: str = "",
                          location: str = "", phone: str = "", description: str = "",
                          notes: str = "") -> dict:
        """Save a company. If one with that website (or, with no website, that name and
        location) is already recorded, its id comes back and nothing changes. Sends nothing."""
        body = {"name": name, "website": website, "industry": industry, "company_size": company_size,
                "location": location, "phone": phone, "description": description, "notes": notes}
        return await guarded(lambda c: c.post("/api/companies", body))

    @server.tool()
    async def company_update(company_id: str, name: str = "", website: str = "", industry: str = "",
                             company_size: str = "", location: str = "", phone: str = "",
                             description: str = "", notes: str = "") -> dict:
        """Change one company's details (an id from companies_list). Only the fields you
        give change, and each replaces what was there. Sends nothing."""
        body = {"name": name, "website": website, "industry": industry, "company_size": company_size,
                "location": location, "phone": phone, "description": description, "notes": notes}
        return await guarded(lambda c: c.post(f"/api/companies/{quote(company_id, safe='')}", body))

    @server.tool()
    async def company_contacts(company_id: str) -> dict:
''')

# 4. The cleanup and audit tools.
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
