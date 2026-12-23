"""What your agent can do for people and their emails: add and update someone, check an address,
and write a sequence.

Everything written here waits for your approval, on autopilot too: the agent can never approve.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone

from sellbird import board, brand_research

logger = logging.getLogger("sellbird.agent_tools")

MAX_EMAILS = 10
MAX_CHECKS = 10
MAX_DELAY = 60
_EMAIL_RE = re.compile(r"^[^@\s,;<>\"']+@[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,63}$", re.I)
VERDICTS = {
    "verified": "The mailbox exists.",
    "risky": "The domain accepts every address, so nobody can tell whether this mailbox exists.",
    "invalid": "The mailbox or its domain doesn't exist.",
    "guess": "No checker could tell.",
}
PERSON = {"first_name": 80, "last_name": 80, "title": 160, "phone": 40, "linkedin_url": 300, "notes": 2000}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _clean(value, limit: int) -> str:
    return re.sub(r"[ \t\r\f\v]+", " ", str(value or "")).strip()[:limit]


# --- checking addresses --------------------------------------------------------------------

async def check_emails(state, env, emails) -> list[dict]:
    """Check up to MAX_CHECKS addresses. Someone in Sellbird with that address gets the answer too."""
    if isinstance(emails, str):
        emails = [emails]
    wanted = list(dict.fromkeys(str(e or "").strip().lower() for e in (emails if isinstance(emails, list) else []) if str(e or "").strip()))
    if not wanted:
        raise ValueError("Give at least one email address.")
    if len(wanted) > MAX_CHECKS:
        raise ValueError(f"Check at most {MAX_CHECKS} addresses at a time.")
    from sellbird import smtp_check
    from sellbird.integrations import email_finder
    gate = asyncio.Semaphore(4)

    async def one(email: str) -> dict:
        if not _EMAIL_RE.match(email):
            return {"email": email, "status": "invalid", "meaning": "That isn't an email address."}
        domain = email.rpartition("@")[2]
        async with gate:
            if not await email_finder.get_mx_host(domain):
                # A DNS hiccup looks the same, so nothing is saved.
                return {"email": email, "status": "guess", "meaning": "No mail server was found for that domain."}
            status = await email_finder.verify_published_address(email, env)
        person = await state.get_prospect_by_email(email)
        if person is not None and status != "guess" and status != person.email_status:
            await state.update_prospect_email(person.id, email, status)
        return {"email": email, "status": status, "meaning": VERDICTS[status],
                **({"server_said": smtp_check.said[domain]} if status == "guess" and domain in smtp_check.said else {}),
                **({"prospect_id": person.id} if person else {})}

    return [{**r, "check": board.CHECKS[r["status"]], "can_be_emailed": r["status"] == "verified"}
            for r in await asyncio.gather(*(one(e) for e in wanted))]


# --- people ----------------------------------------------------------------------------------

def person_fields(body: dict) -> dict:
    """The person fields given, trimmed. An empty value is ignored, never saved over a real one."""
    out = {k: _clean(body.get(k), cap) for k, cap in PERSON.items()}
    if out["linkedin_url"] and not re.match(r"https?://([a-z0-9-]+\.)*linkedin\.com/", out["linkedin_url"], re.I):
        raise ValueError("That isn't a LinkedIn address.")
    return {k: v for k, v in out.items() if v}


def _address(body: dict) -> str:
    email = str(body.get("email") or "").strip().lower()
    if email and not _EMAIL_RE.match(email):
        raise ValueError("That isn't an email address.")
    return email


async def _company(state, body: dict, by: str):
    """The company named in the body: by id, website, or exact name. A new one is recorded."""
    from sellbird.collectors.discover import normalize_domain
    from sellbird.models.company import Company
    if body.get("company_id"):
        found = await state.get_company(str(body["company_id"]))
        if found is None:
            raise ValueError("No company has that id.")
        return found
    name, website = _clean(body.get("company"), 200), _clean(body.get("website"), 300)
    domain = ""
    if website:
        try:
            domain = normalize_domain(website)
        except ValueError:
            domain = ""
        if "." not in domain or " " in domain:
            raise ValueError("That website isn't a web address.")
        found = await state.get_company_by_domain(domain)
        if found is not None:
            return found
    elif name:
        rows = await board._rows(state, "SELECT id FROM companies WHERE lower(name)=lower(?)", (name,))
        if len(rows) > 1:
            raise ValueError("Several companies have that name. Give the website or the company_id.")
        if rows:
            return await state.get_company(rows[0]["id"])
    if not name and not domain:
        return None
    cid = await state.add_company(Company(name=name or domain, domain=domain, website=website, source=by))
    return await state.get_company(cid)


async def add_person(state, env, body: dict, by: str = "agent") -> dict:
    """Record one person. Someone already known by that address or LinkedIn page is left as they are."""
    from sellbird.models.prospect import Prospect
    fields, email = person_fields(body), _address(body)
    if not email and not fields.get("first_name"):
        raise ValueError("Give at least a first name or an email address.")
    if email and await state.is_suppressed(email):
        raise ValueError("That address is on the never-email list, so they weren't added.")
    known = await state.get_prospect_by_email(email) if email else None
    if known is None and fields.get("linkedin_url"):
        rows = await board._rows(state, "SELECT id FROM prospects WHERE linkedin_url=?", (fields["linkedin_url"],))
        known = await state.get_prospect(rows[0]["id"]) if rows else None
    if known is not None:
        return {"prospect_id": known.id, "created": False, "message": "Already recorded. Nothing was changed; use person_update."}
    company = await _company(state, body, by)
    if company is None and not email:
        raise ValueError("Give their company or their email address.")
    if not email:
        rows = await board._rows(state, "SELECT id FROM prospects WHERE company_id=? AND lower(first_name)=lower(?) AND lower(last_name)=lower(?)",
                                 (company.id, fields["first_name"], fields.get("last_name", "")))
        if rows:
            return {"prospect_id": rows[0]["id"], "created": False, "message": "Already recorded. Nothing was changed; use person_update."}
    notes = fields.pop("notes", "")
    pid = await state.add_prospect(Prospect(**fields, email=email, email_status="guess" if email else "", source=by, personalization_notes=notes,
                                            company_id=company.id if company else "", company=company.name if company else "",
                                            industry=company.industry if company else ""))
    await state.log_action("person_added", by, {"prospect_id": pid})
    out = {"prospect_id": pid, "created": True, "company_id": company.id if company else ""}
    if not email:
        return {**out, "message": "Added. Sellbird can't write to them until they have an email address."}
    checked = (await check_emails(state, env, [email]))[0]
    return {**out, "email_check": {k: checked[k] for k in ("status", "check", "meaning", "can_be_emailed")}}


async def update_person(state, env, prospect_id: str, body: dict, by: str = "agent") -> dict:
    """Change the details given and nothing else. A new address is checked, and drafts waiting for
    approval follow it. Never touches consent, opt-outs or status."""
    person = await state.get_prospect(prospect_id)
    if person is None:
        raise ValueError("No person has that id.")
    fields, email = person_fields(body), _address(body)
    changing = bool(email) and email != person.email
    if changing:
        if await state.is_suppressed(email) or (person.email and await state.is_suppressed(person.email)) or person.status == "opted_out":
            raise ValueError("They're on the never-email list, so their address can't be changed here.")
        other = await state.get_prospect_by_email(email)
        if other is not None and other.id != prospect_id:
            raise ValueError("Someone else in Sellbird has that address.")
        if await board._rows(state, "SELECT 1 FROM outbox WHERE prospect_id=? AND status IN ('approved','sending','sent') LIMIT 1", (prospect_id,)):
            raise ValueError("An email to their current address is approved or sent, so the address can't be changed here.")
    company = await _company(state, body, by) if any(body.get(k) for k in ("company_id", "company", "website")) else None
    if company is not None:
        fields.update(company_id=company.id, company=company.name)
    if "notes" in fields:
        fields["personalization_notes"] = fields.pop("notes")
    if not fields and not changing:
        raise ValueError("Nothing to change was given.")
    if fields:
        extra = ", phone_verified=0" if fields.get("phone") and fields["phone"] != person.phone else ""
        await board._exec(state, f"UPDATE prospects SET {', '.join(f'{k}=?' for k in fields)}{extra}, updated_at=? WHERE id=?",
                          (*fields.values(), _now().isoformat(), prospect_id))
    out = {"prospect_id": prospect_id, "changed": sorted([*fields, *(["email"] if changing else [])])}
    if changing:
        await state.update_prospect_email(prospect_id, email, "guess")
        await board._exec(state, "UPDATE outbox SET to_email=? WHERE prospect_id=? AND status='pending_review'", (email, prospect_id))
        checked = (await check_emails(state, env, [email]))[0]
        out["email_check"] = {k: checked[k] for k in ("status", "check", "meaning", "can_be_emailed")}
    await state.log_action("person_updated", by, {"prospect_id": prospect_id, "changed": out["changed"]})
    return out


# --- sequences -------------------------------------------------------------------------------

def _ready(raw: dict, step: int, person, config, footer: str) -> dict:
    """One email, tidied, signed and checked the way the Sender will check it. Raises on a problem."""
    from sellbird.email_style import style_problems, tidy
    from sellbird.gate import pre_send_check
    subject, body = _clean(raw.get("subject"), 200), str(raw.get("body") or "").replace("\r\n", "\n").strip()[:5000]
    if not subject or not body:
        raise ValueError(f"Email {step} needs a subject and a body.")
    if re.search(r"\{\{.*?\}\}", subject + body):
        raise ValueError(f"Email {step} has a merge field. Write the actual words.")
    first = ((getattr(getattr(config, "persona", None), "name", "") or "").strip().split(" ") or [""])[0]
    body = tidy(body)
    if first and body.split("\n")[-1].strip(" .,").lower() != first.lower():
        body = brand_research._signed(body, config)
    names = [n for n in (person.company, person.first_name, person.last_name) if n]
    style = style_problems(subject, body, shape=False, names=names, kind="cold")
    if style:
        raise ValueError(f"The Sender would hold email {step}: it " + "; ".join(style) + ".")
    gate = pre_send_check("reviewer@example.com", subject, body + ("\n\n" + footer if footer else ""))
    if not gate:
        raise ValueError(f"The Sender would block email {step}: " + "; ".join(gate.reasons) + ".")
    return {"step": step, "subject": subject, "body": body, "delay_days": _delay(raw.get("delay_days"), step)}


def _delay(value, step: int) -> int:
    from sellbird.agents.writer import follow_up_delay
    if step <= 1:
        return 0
    if value is None or value == "":
        return follow_up_delay(step)
    if isinstance(value, bool) or not str(value).isdigit() or int(value) > MAX_DELAY:
        raise ValueError(f"delay_days is a whole number of days after the email before, up to {MAX_DELAY}.")
    return max(1, int(value))


def _pictures(person, emails: list[dict]) -> bool:
    """Whether the emails show the company's mockup. Refuses a picture that doesn't exist."""
    shown = False
    for m in emails:
        n = m["body"].count(brand_research.MARK)
        if not n:
            continue
        if m["step"] > 2 or n > 1 or not person.company_id or not brand_research.mockup_path(person.company_id, m["step"]).is_file():
            raise ValueError(f"Email {m['step']} says {brand_research.MARK}, but there's no mockup to show there.")
        shown = True
    return shown


async def _alike(state, person, email: dict) -> str:
    return board.too_alike(email, await board.colleagues(state, person))


async def write_sequence(state, config, prospect_id: str, emails, product: str = "", footer: str = "", by: str = "agent") -> dict:
    """Write someone's whole sequence, in place of the drafts waiting for them."""
    from sellbird.models.campaign import Campaign, EmailStep
    person = await state.get_prospect(prospect_id)
    if person is None:
        raise ValueError("No person has that id.")
    if not isinstance(emails, list) or not 1 <= len(emails) <= MAX_EMAILS or not all(isinstance(m, dict) for m in emails):
        raise ValueError(f"Give 1 to {MAX_EMAILS} emails, each with a subject and a body.")
    await board.can_write_to(state, person)
    if len(emails) > 1 and not getattr(config.channels.email, "follow_ups", True):
        raise ValueError("Follow-ups are turned off, so only the first email can be written.")
    chosen = await board.find_product(state, product) if product else None
    ready = [_ready(m, i, person, config, footer) for i, m in enumerate(emails, 1)]
    shown = _pictures(person, ready)
    alike = await _alike(state, person, ready[0])
    if alike:
        raise ValueError(f"Email 1 {alike}.")
    # Nothing is dropped until everything above has passed.
    await board.clear_waiting(state, prospect_id)
    if chosen:
        await board.place(state, prospect_id, chosen, False)
    else:
        await board._exec(state, "UPDATE board_products SET requested=0 WHERE prospect_id=?", (prospect_id,))
    name = f"{person.company or person.email}: {chosen['name'] if chosen else 'written by ' + ('your agent' if by == 'agent' else 'you')} ({person.first_name or person.email})"
    cid = await state.add_campaign(Campaign(id="", name=name[:160], channel="email", prospect_ids=[prospect_id], status="active",
                                            sequence=[EmailStep(**m) for m in ready]))
    when = _now()
    for m in ready:
        when += timedelta(days=m["delay_days"])
        await state.add_outbox_item(prospect_id=prospect_id, campaign_id=cid, step=m["step"], to_email=person.email, subject=m["subject"],
                                    body=m["body"], send_at=when.isoformat(), status="pending_review", provider=config.channels.email.provider)
    if shown:
        await board._exec(state, "INSERT OR REPLACE INTO brand_drafts (prospect_id, company_id, picture, created_at) VALUES (?,?,'shown',?)",
                          (prospect_id, person.company_id, _now().isoformat()))
    if person.status in ("no_tip", "write_failed"):
        await board._exec(state, "UPDATE prospects SET status='new' WHERE id=?", (prospect_id,))
    await state.queue_prospect_if_unsent(prospect_id)
    await state.log_action("sequence_written", by, {"prospect_id": prospect_id, "campaign_id": cid, "steps": len(ready)})
    return {"steps": len(ready), "emails": ready, "sendable": person.email_status == "verified",
            "message": "Written. Every email waits for the user's approval." +
                       ("" if person.email_status == "verified" else " Their address isn't verified, so nothing can go out until it is.")}


async def update_step(state, config, prospect_id: str, step: int, body: dict, footer: str = "", by: str = "agent") -> dict:
    """Rewrite one email of a sequence, or add the next one. Never one you approved or that was sent."""
    person = await state.get_prospect(prospect_id)
    if person is None:
        raise ValueError("No person has that id.")
    if person.status in ("replied", "meeting", "closed", "lost", "opted_out") or await state.is_suppressed(person.email):
        raise ValueError("Their sequence has stopped, so there's nothing to change.")
    rows = await board._rows(state, "SELECT id, sequence_json FROM campaigns WHERE channel='email' AND prospect_ids_json LIKE ? "
                                    "ORDER BY created_at DESC, rowid DESC LIMIT 1", (f'%"{prospect_id}"%',))
    if not rows:
        raise ValueError("They have no sequence yet. Use sequence_write.")
    cid = rows[0]["id"]
    steps = json.loads(rows[0]["sequence_json"] or "[]")
    mail = {int(m["step"] or 1): m for m in await board._rows(
        state, "SELECT * FROM outbox WHERE prospect_id=? AND campaign_id=? AND kind='sequence'", (prospect_id, cid))}
    if not 1 <= step <= min(len(steps) + 1, MAX_EMAILS):
        raise ValueError(f"Their sequence has {len(steps)} emails, so step is 1 to {min(len(steps) + 1, MAX_EMAILS)}.")
    if step > 1 and not getattr(config.channels.email, "follow_ups", True):
        raise ValueError("Follow-ups are turned off, so only the first email can be written.")
    there = mail.get(step)
    if there and there["status"] != "pending_review":
        raise ValueError(f"Email {step} is {there['status'].replace('_', ' ')}, so it can't be changed.")
    others = await board._rows(state, "SELECT prospect_ids_json FROM campaigns WHERE id=?", (cid,))
    shared = len(json.loads(others[0]["prospect_ids_json"] or "[]")) > 1
    if shared and not there:
        raise ValueError("This email is a template shared with other people. Use sequence_write to give them their own.")
    old = {**(steps[step - 1] if step <= len(steps) else {}), **({"subject": there["subject"], "body": there["body"]} if there else {})}
    new = _ready({k: body.get(k) if body.get(k) not in (None, "") else old.get(k) for k in ("subject", "body", "delay_days")},
                 step, person, config, footer)
    if step == 1:
        alike = await _alike(state, person, new)
        if alike:
            raise ValueError(f"Email 1 {alike}.")
    drawn = await board._rows(state, "SELECT 1 FROM brand_drafts WHERE prospect_id=? AND picture='shown'", (prospect_id,))
    if _pictures(person, [new]) and not drawn:
        await board._exec(state, "INSERT OR REPLACE INTO brand_drafts (prospect_id, company_id, picture, created_at) VALUES (?,?,'shown',?)",
                          (prospect_id, person.company_id, _now().isoformat()))
    if not shared:
        steps[step - 1:step] = [{**(steps[step - 1] if step <= len(steps) else {}), **new}]
        await board._exec(state, "UPDATE campaigns SET sequence_json=? WHERE id=?", (json.dumps(steps), cid))
    if there:
        if not await state.edit_outbox_draft(there["id"], new["subject"], new["body"]):
            raise ValueError(f"Email {step} was approved or sent meanwhile, so it wasn't changed.")
    else:
        # Staged now, waiting for approval: left to the Sender it could go out on autopilot unread.
        days = sum(int(s.get("delay_days") or 0) for s in steps[:step])
        await state.add_outbox_item(prospect_id=prospect_id, campaign_id=cid, step=step, to_email=person.email, subject=new["subject"], body=new["body"],
                                    send_at=(_now() + timedelta(days=days)).isoformat(), status="pending_review", provider=config.channels.email.provider)
    await state.log_action("sequence_updated", by, {"prospect_id": prospect_id, "campaign_id": cid, "step": step})
    return {"email": new, "message": f"Email {step} is saved and waits for the user's approval."}
