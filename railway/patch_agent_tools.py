"""Build-time patch: the agent can match people to products, write sequences, add and update people,
and check addresses.

  products_list, person_match       the products on Today, and who is offered what
  outreach_get                      one person's emails
  sequence_write, sequence_update   every email waits for approval, on autopilot too
  person_add, person_update         never consent, opt-outs or status
  email_check                       up to ten addresses
Approving and sending stay the owner's.
Run after patch_board.py:  python patch_agent_tools.py /app
"""
import shutil
import sys
from pathlib import Path

root, here = Path(sys.argv[1]), Path(__file__).parent
shutil.copy(here / "agent_tools.py", root / "sellbird/agent_tools.py")


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:70]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


D, P, M = "sellbird/dashboard.py", "sellbird/agent_policy.py", "sellbird/mcp_server.py"

sub(D, '''        done = await board.move(state, str(body.get("prospect_id") or ""), str(body.get("product") or ""))
''', '''        done = await board.move(state, str(body.get("prospect_id") or ""), str(body.get("product") or ""),
                                draft=body.get("draft") is not False)
''')
sub(D, '@app.get("/api/board/list/{kind}")\n', '''@app.get("/api/board/products")
async def board_products():
    """Every product someone can be matched to, and how many people each has."""
    from sellbird import board
    state, config = await _board_state()
    found = (await board.board(state, config=config))["products"]
    return {"products": [{k: p[k] for k in ("key", "kind", "name", "date", "confirmed", "count")} for p in found]}


async def _agent_tool(request: Request, run):
    """One of sellbird.agent_tools' actions: its refusals come back in plain words."""
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        return _refuse("Send the details as JSON.", 400)
    state, config = await _board_state()
    try:
        return {"success": True, **await run(state, config, body)}
    except ValueError as e:
        return _refuse(str(e))


@app.post("/api/prospects")
async def add_person_route(request: Request):
    from sellbird import agent_tools
    from sellbird.config import load_env
    return await _agent_tool(request, lambda s, c, b: agent_tools.add_person(s, load_env(), b, _who(request)))


@app.post("/api/prospects/{prospect_id}")
async def update_person_route(prospect_id: str, request: Request):
    from sellbird import agent_tools
    from sellbird.config import load_env
    return await _agent_tool(request, lambda s, c, b: agent_tools.update_person(s, load_env(), prospect_id, b, _who(request)))


@app.post("/api/prospects/{prospect_id}/sequence")
async def write_sequence_route(prospect_id: str, request: Request):
    from sellbird import agent_tools

    async def run(state, config, body):
        if config is None:
            raise ValueError("Sellbird isn't set up yet.")
        return await agent_tools.write_sequence(state, config, prospect_id, body.get("emails"), str(body.get("product") or ""),
                                                _compliance_view()["footer"], _who(request))
    return await _agent_tool(request, run)


@app.post("/api/prospects/{prospect_id}/sequence/{step}")
async def update_sequence_route(prospect_id: str, step: int, request: Request):
    from sellbird import agent_tools

    async def run(state, config, body):
        if config is None:
            raise ValueError("Sellbird isn't set up yet.")
        return await agent_tools.update_step(state, config, prospect_id, step, body, _compliance_view()["footer"], _who(request))
    return await _agent_tool(request, run)


@app.post("/api/email-check")
async def email_check_route(request: Request):
    from sellbird import agent_tools
    from sellbird.config import load_env

    async def run(state, config, body):
        return {"results": await agent_tools.check_emails(state, load_env(), body.get("emails"))}
    return await _agent_tool(request, run)


@app.get("/api/board/list/{kind}")
''')

sub(P, '    ("POST", r"/api/companies"),               # records a company; sends nothing\n',
    '''    ("GET", r"/api/board/products"),
    ("GET", r"/api/board/outreach/[^/]+"),
    ("POST", r"/api/board/move"),              # matches a person to a product; at most asks for a draft
    ("POST", r"/api/prospects"),               # records a person; sends nothing
    ("POST", r"/api/prospects/[^/]+"),         # their details, never consent, opt-outs or status
    ("POST", r"/api/prospects/[^/]+/sequence"),        # drafts; only you approve them
    ("POST", r"/api/prospects/[^/]+/sequence/\\d+"),
    ("POST", r"/api/email-check"),             # asks whether a mailbox exists; no email is sent
    ("POST", r"/api/companies"),               # records a company; sends nothing
''')
sub(P, '    (r"/api/companies", "Add a company"),\n', '''    (r"/api/board/products", "Read the products on Today"),
    (r"/api/board/outreach/[^/]+", "Read one person's sequence"),
    (r"/api/board/move", "Match a person to a product"),
    (r"/api/prospects/[^/]+/sequence", "Write a person's sequence for you to approve"),
    (r"/api/prospects/[^/]+/sequence/\\d+", "Change one email of a sequence"),
    (r"/api/email-check", "Check email addresses"),
    (r"/api/companies", "Add a company"),
''')

sub(M, '''    @server.tool()
    async def outbox_edit(item_id: str, subject: str, body: str) -> dict:
''', '''    def person(prospect_id: str) -> str:
        return f"/api/prospects/{quote(prospect_id, safe='')}"

    @server.tool()
    async def products_list() -> dict:
        """What a person can be matched to: events from the user's sheet (with their date and whether
        they are confirmed), the user's own campaigns, and always-on offers."""
        return await read("/api/board/products")

    @server.tool()
    async def person_match(prospect_id: str, product: str, draft: bool = True) -> dict:
        """Match one person to a product or event, as dragging them on the Today board does.
        `product` is a key or name from products_list. With `draft` (the default) any draft waiting
        for them is dropped and Sellbird writes a new one for that product on its next cycle, even
        without research; it waits for the user's approval. With draft false only the match is
        saved, which is right before sequence_write. If `confirmed` comes back false the user hasn't
        confirmed that event, so tell them. Refused once an email to them is approved or sent."""
        return await guarded(lambda c: c.post("/api/board/move", {"prospect_id": prospect_id, "product": product, "draft": draft}))

    @server.tool()
    async def outreach_get(prospect_id: str) -> dict:
        """One person's sequence: each email with its text and status, the product it is for, why
        they fit, and which colleagues are being emailed too. Read it before changing an email."""
        return await read(f"/api/board/outreach/{quote(prospect_id, safe='')}")

    @server.tool()
    async def sequence_write(prospect_id: str, emails: list[dict], product: str = "") -> dict:
        """Write one person's whole email sequence, replacing drafts waiting for them. `emails` is 1
        to 10 of {"subject", "body", "delay_days"} in order; delay_days counts from the email before
        (left out: 3, then 4). Write the finished text: no {{merge}} fields, no dashes between words,
        no exclamation marks, no links. The sender's sign-off is added for you. Use only facts you
        have: read person_get, company_profile and brand_research first, and never state anything
        about them you can't point to. Give each colleague a different email. `product` (from
        products_list) records what it offers. Every email waits for the user's approval; you can't
        approve. Refused if a check fails, with the reason, or once one is approved or sent."""
        return await guarded(lambda c: c.post(person(prospect_id) + "/sequence", {"emails": emails, "product": product}, timeout=60.0))

    @server.tool()
    async def sequence_update(prospect_id: str, step: int, subject: str = "", body: str = "",
                              delay_days: int | None = None) -> dict:
        """Change one email of a sequence, or add the next one (step = how many there are plus 1).
        Only what you pass changes. It then waits for the user's approval. Refused for an email
        that is approved or sent."""
        return await guarded(lambda c: c.post(f"{person(prospect_id)}/sequence/{int(step)}",
                                              {"subject": subject, "body": body, "delay_days": delay_days}, timeout=60.0))

    @server.tool()
    async def person_add(first_name: str = "", last_name: str = "", email: str = "", title: str = "", company: str = "",
                         website: str = "", company_id: str = "", phone: str = "", linkedin_url: str = "",
                         notes: str = "") -> dict:
        """Add one person to reach out to. Give a company_id, or the company's website or name: a
        company not on record yet is added. The address is checked right away. Someone already
        recorded is left as they are and their id comes back. Sends nothing. Use lead_add instead
        for someone who contacted the user."""
        return await guarded(lambda c: c.post("/api/prospects", {
            "first_name": first_name, "last_name": last_name, "email": email, "title": title, "company": company,
            "website": website, "company_id": company_id, "phone": phone, "linkedin_url": linkedin_url, "notes": notes}, timeout=120.0))

    @server.tool()
    async def person_update(prospect_id: str, first_name: str = "", last_name: str = "", email: str = "", title: str = "",
                            company: str = "", website: str = "", company_id: str = "", phone: str = "",
                            linkedin_url: str = "", notes: str = "") -> dict:
        """Change one person's details. Only what you pass changes, and it replaces what was there.
        A new address is checked, and drafts waiting for approval move to it; it is refused once an
        email to them is approved or sent. For the stage or deal use person_set_stage and
        person_update_deal."""
        return await guarded(lambda c: c.post(person(prospect_id), {
            "first_name": first_name, "last_name": last_name, "email": email, "title": title, "company": company,
            "website": website, "company_id": company_id, "phone": phone, "linkedin_url": linkedin_url, "notes": notes}, timeout=120.0))

    @server.tool()
    async def email_check(emails: list[str]) -> dict:
        """Check whether up to 10 email addresses exist. No email is sent. `status` is verified,
        risky (the domain accepts everything), invalid, or guess (nobody could tell; `server_said`
        is the mail server's own reason, if it gave one). Only verified
        ones can be emailed unless the user allows risky. Someone in Sellbird with that address gets
        the result saved. Can take a minute, and may use the user's verifier credits."""
        return await guarded(lambda c: c.post("/api/email-check", {"emails": emails}, timeout=150.0))

    @server.tool()
    async def outbox_edit(item_id: str, subject: str, body: str) -> dict:
''')
sub(M, "businesses with a free source, and start or stop the engine. Approving", '''businesses with a free source, and start or stop the engine. You can add and update people, check
email addresses, match a person to a product or event, and write or change their email sequence;
every email you write waits for the user's approval. Approving''')
print("patched")
