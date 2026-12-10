"""Build-time patch: the MCP agent gets what the dashboard can do, short of sending and secrets.

Opens to the agent (and adds an MCP tool for each):
  company_set                 edit Your company (not the compliance lines)
  offer_proposal_dismiss      clear a proposed offer
  lead_dismiss, conversation_set_status, mention_set_status
  social_playbook_switch, social_post_edit, social_post_skip
  outbox_edit, outbox_reject, text_reject   (editing never approves; approving stays yours)
  engine_start, engine_stop, engine_logs
  discover_run, discover_stop, profile_run  (free sources only; a paid source is refused for the agent)
Still yours alone, in the dashboard: approving or sending email and texts, keys and settings, consent,
suppressions and opt-outs, sending mode and resuming, confirming signals and watch terms, the
compliance footer, paid discovery, the agent's own access.
Also lets the agent read and save the directory pages (discovery_pages, discovery_pages_set).
Run after patch_pages.py:  python patch_parity.py /app
"""
import sys
from pathlib import Path

root = Path(sys.argv[1])


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:60]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


# 1. Two guards inside routes the agent can now reach.
sub("sellbird/dashboard.py",
    '        max_spend = float(body.get("max_spend") or 1.0)\n',
    '''        if _who(request) == "agent":
            from sellbird.collectors.discover import estimate_cost
            if estimate_cost(provider, queries) > 0:
                return JSONResponse({"success": False,
                                     "message": "That source costs money, so only you can run it, from the "
                                                "dashboard. Free sources (OpenStreetMap, Directory pages) are fine."},
                                    status_code=403)
        max_spend = float(body.get("max_spend") or 1.0)
''')
sub("sellbird/dashboard.py",
    '    section = str((body or {}).get("section") or "")\n',
    '''    section = str((body or {}).get("section") or "")
    if _who(request) == "agent" and section == "compliance":
        return JSONResponse({"success": False,
                             "message": "The opt-out line and postal address are yours to set, on Your company."},
                            status_code=403)
''')

# Saving directory pages can add to the list instead of replacing it.
sub("sellbird/dashboard.py",
    '    pages, problems = clean_pages((body or {}).get("pages"))\n    if problems:',
    '''    pages, problems = clean_pages((body or {}).get("pages"))
    if (body or {}).get("add"):  # add to the saved list instead of replacing it
        from sellbird.collectors.pages_source import load_pages
        pages, more = clean_pages(load_pages(DB_PATH.parent) + pages)
        problems += more
    if problems:''')

# 2. The agent may call them.
sub("sellbird/agent_policy.py",
    '    ("POST", r"/api/lead-profile"),            # who to look for; sends nothing, keeps a .bak\n',
    '    ("POST", r"/api/lead-profile"),            # who to look for; sends nothing, keeps a .bak\n'
    '    ("GET", r"/api/discover/pages"),\n'
    '    ("POST", r"/api/discover/pages"),          # the saved directory pages; nothing is read until a run\n'
    '    ("POST", r"/api/company"),                 # not the compliance lines (refused in the route)\n'
    '    ("DELETE", r"/api/offer/propose"),         # clears a proposal; nothing is sent\n'
    '    ("POST", r"/api/leads/[^/]+/dismiss"),\n'
    '    ("POST", r"/api/conversations/[^/]+/status"),\n'
    '    ("POST", r"/api/mentions/[^/]+/status"),\n'
    '    ("POST", r"/api/social/playbooks/[^/]+"),  # on or off; drafts still need your approval\n'
    '    ("POST", r"/api/social/posts/[^/]+/(?:edit|skip)"),   # never approve\n'
    '    ("POST", r"/api/outbox/[^/]+/edit"),       # rewrites a draft; never approves it\n'
    '    ("POST", r"/api/outbox/[^/]+/reject"),\n'
    '    ("POST", r"/api/texts/[^/]+/reject"),\n'
    '    ("GET", r"/api/sellbird/logs"),\n'
    '    ("POST", r"/api/sellbird/start"),\n'
    '    ("POST", r"/api/sellbird/stop"),\n'
    '    ("POST", r"/api/discover/run"),            # free sources only (refused in the route)\n'
    '    ("POST", r"/api/discover/stop"),\n'
    '    ("POST", r"/api/profile/run"),             # reads company websites; free\n')
sub("sellbird/agent_policy.py",
    '    (r"/api/lead-profile", "Set what a good lead looks like"),\n',
    '    (r"/api/lead-profile", "Set what a good lead looks like"),\n'
    '    (r"/api/discover/pages", "Read or save the directory pages used as a source"),\n'
    '    (r"/api/company", "Edit Your company"),\n'
    '    (r"/api/offer/propose", "Clear a proposed offer"),\n'
    '    (r"/api/leads/[^/]+/dismiss", "Set a lead aside"),\n'
    '    (r"/api/conversations/[^/]+/status", "Close or reopen a conversation"),\n'
    '    (r"/api/mentions/[^/]+/status", "Mark what happened to a mention"),\n'
    '    (r"/api/social/playbooks/[^/]+", "Turn a social playbook on or off"),\n'
    '    (r"/api/social/posts/[^/]+/(?:edit|skip)", "Edit or skip a social post draft"),\n'
    '    (r"/api/outbox/[^/]+/edit", "Edit a draft email (never approves it)"),\n'
    '    (r"/api/outbox/[^/]+/reject", "Reject a draft email"),\n'
    '    (r"/api/texts/[^/]+/reject", "Reject a draft text"),\n'
    '    (r"/api/sellbird/logs", "Read the engine log"),\n'
    '    (r"/api/sellbird/start", "Start the engine"),\n'
    '    (r"/api/sellbird/stop", "Stop the engine"),\n'
    '    (r"/api/discover/run", "Run Find businesses (free sources only)"),\n'
    '    (r"/api/discover/stop", "Stop a Find businesses run"),\n'
    '    (r"/api/profile/run", "Read the websites of companies found"),\n')

# 3. The tools.
sub("sellbird/mcp_server.py",
    "        return await guarded(run)\n",
    "        return await guarded(run)\n" + '''
    @server.tool()
    async def discovery_pages() -> dict:
        """The directory pages saved as a source on Find businesses (url and note each)."""
        return await read("/api/discover/pages")

    @server.tool()
    async def discovery_pages_set(pages: list[str], add: bool = False) -> dict:
        """Save the directory pages Find businesses can read: pages that list the kind of business
        the user wants (an agent list, a member directory). One string per page: the web address,
        then an optional note after a |  (for example "https://example.com/members | Wine agencies").
        Replaces the saved list, or with add=True adds to it. Nothing is read until Find businesses
        is run with the Directory pages source (and a signal is confirmed)."""
        rows = []
        for line in pages:
            url, _, note = str(line).partition("|")
            rows.append({"url": url.strip(), "note": note.strip()})
        return await guarded(lambda c: c.post("/api/discover/pages", {"pages": rows, "add": add}))

    @server.tool()
    async def company_set(section: str, fields: dict) -> dict:
        """Edit one section of Your company: product (name, description, pricing, key_benefits,
        objection_responses), persona (name, role, company, tone, email), icp (industries, titles,
        company_size, geography), offer (entry, booking_url) or inbound (form_senders). Only the
        fields you pass change. The compliance lines (opt-out, postal address) are the user's.
        Tell the user what you changed: it shapes every email drafted from now on."""
        return await guarded(lambda c: c.post("/api/company", {"section": section, "fields": fields}))

    @server.tool()
    async def offer_proposal_dismiss() -> dict:
        """Clear the offer you proposed, if the user doesn't want it."""
        return await guarded(lambda c: c._request("DELETE", "/api/offer/propose"))

    @server.tool()
    async def lead_dismiss(lead_id: str) -> dict:
        """Set an inbound lead aside: no answer will be drafted, and a draft already in the Outbox
        is rejected."""
        return await guarded(lambda c: c.post(f"/api/leads/{quote(lead_id, safe='')}/dismiss"))

    @server.tool()
    async def conversation_set_status(conversation_id: str, status: str) -> dict:
        """status: closed (Sellbird is done with it) or open (Sellbird carries on and drafts
        answers to new replies)."""
        return await guarded(lambda c: c.post(
            f"/api/conversations/{quote(conversation_id, safe='')}/status", {"status": status}))

    @server.tool()
    async def mention_set_status(mention_id: str, status: str) -> dict:
        """Say what happened to a brand mention: replied, skipped, noted or new."""
        return await guarded(lambda c: c.post(
            f"/api/mentions/{quote(mention_id, safe='')}/status", {"status": status}))

    @server.tool()
    async def social_playbook_switch(key: str, active: bool) -> dict:
        """Turn a social playbook on or off. Drafts from a playbook still wait for the user."""
        return await guarded(lambda c: c.post(
            f"/api/social/playbooks/{quote(key, safe='')}", {"active": active}))

    @server.tool()
    async def social_post_edit(post_id: str, body: str) -> dict:
        """Rewrite a social post draft. Editing never approves it."""
        return await guarded(lambda c: c.post(
            f"/api/social/posts/{quote(post_id, safe='')}/edit", {"body": body}))

    @server.tool()
    async def social_post_skip(post_id: str) -> dict:
        """Skip a social post draft."""
        return await guarded(lambda c: c.post(f"/api/social/posts/{quote(post_id, safe='')}/skip"))

    @server.tool()
    async def outbox_edit(item_id: str, subject: str, body: str) -> dict:
        """Rewrite a draft email waiting for review. Never approves it: the user does that in the
        Outbox. A reply keeps its subject. Refused if the new text would fail the pre-send checks."""
        return await guarded(lambda c: c.post(
            f"/api/outbox/{quote(item_id, safe='')}/edit", {"subject": subject, "body": body}))

    @server.tool()
    async def outbox_reject(item_id: str) -> dict:
        """Reject a draft email so it is never sent (refused once it is sending or sent)."""
        return await guarded(lambda c: c.post(f"/api/outbox/{quote(item_id, safe='')}/reject"))

    @server.tool()
    async def text_reject(text_id: str) -> dict:
        """Reject a draft text so it is never sent."""
        return await guarded(lambda c: c.post(f"/api/texts/{quote(text_id, safe='')}/reject"))

    @server.tool()
    async def engine_logs() -> dict:
        """The last lines of the Sellbird engine's log."""
        return await read("/api/sellbird/logs")

    @server.tool()
    async def engine_start() -> dict:
        """Start the Sellbird engine (it does setup first if it hasn't). Anything it drafts still
        waits for the user's approval in the Outbox."""
        return await guarded(lambda c: c.post("/api/sellbird/start", timeout=60.0))

    @server.tool()
    async def engine_stop() -> dict:
        """Stop the Sellbird engine."""
        return await guarded(lambda c: c.post("/api/sellbird/stop", timeout=30.0))

    @server.tool()
    async def discover_run(provider: str, preset: str = "", cities: list[str] | None = None,
                           depth: int = 30, limit: int = 100) -> dict:
        """Run Find businesses with a free source (osm, pages). Estimate it first with
        discover_estimate. A source that costs money is refused: the user runs those from the
        dashboard. It needs at least one confirmed signal. Runs in the background."""
        body = {"provider": provider, "preset": preset, "cities": cities or [],
                "depth": depth, "limit": limit}
        return await guarded(lambda c: c.post("/api/discover/run", body))

    @server.tool()
    async def discover_stop() -> dict:
        """Stop a Find businesses run after its current query."""
        return await guarded(lambda c: c.post("/api/discover/stop"))

    @server.tool()
    async def profile_run() -> dict:
        """Read the websites of companies found but not yet looked at. Free."""
        return await guarded(lambda c: c.post("/api/profile/run"))
''')

# 4. What the agent is told about itself.
sub("sellbird/mcp_server.py",
    "never read data/dashboard-token.\n\"\"\"\n",
    "never read data/dashboard-token.\n\n"
    "You can also edit Your company, the saved directory pages, edit or reject draft emails and texts\n"
    "(never approve them), dismiss leads, close conversations, sort mentions, run or stop Find\n"
    "businesses with a free source, and start or stop the engine. Approving or sending, keys and\n"
    "settings, consent, suppressions, sending mode, confirming signals and watch terms, paid discovery\n"
    "and the compliance lines stay the user's.\n\"\"\"\n")
print("patched")
