"""The home page board: companies, people, what each person is offered, and their emails.

A product is something you offer a brand: an event from your sheet, a campaign you named, or an
always-on offer. Everyone researched with a sendable address gets the one that fits best, events
first. A person you drag onto a product gets that one instead, and a draft on the next engine
cycle, even without research or a verified address. Nothing here approves or sends anything.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date

from sellbird import brand_research, engine_options, event_campaigns

logger = logging.getLogger("sellbird.board")

PAGE = 30
MAX_REQUESTS = 8
STOPPED = ("contacted", "replied", "meeting", "closed", "lost", "opted_out", "suppressed", "bounced")
UNCHECKED = ("", "guess")
CHECKS = {"verified": "Verified", "risky": "Catch-all", "guess": "Guessed", "invalid": "Invalid"}

# What the first email says you're offering, for the offers whose name alone isn't a sentence.
PHRASES = {
    "newsletter": "in our dinner newsletter", "header banner": "in the banner at the top of our site",
    "home page feature": "on our home page", "meals page feature": "on our meals page",
    "drink page feature": "on our drinks page", "ingredient line": "as the ingredient named in that recipe",
    "drink pairing": "as the drink pairing on that recipe", "kitchen essentials": "in our kitchen essentials",
    "storage essentials": "in our storage essentials", "sponsored article": "in an article on our site",
    "social reel": "in a reel on our social channels",
}
_DRINK = r"wines?|brand(?:y|ies)|cognac|calvados|grappa|eau de vie|aperitifs?|ap[eé]ritifs?|amaro|ros[eé]|lagers?|ales?|stouts?|beers?|ciders?|spirits?|whiske?y|bourbon|gin|vodka|rum|tequila|mezcal|liqueurs?|vermouth|port|sak[eé]|champagne|prosecco|seltzers?|sodas?|coffee|teas?|juices?|kombucha|mixers?|bitters|cocktails?|drinks?|water"
_STORAGE = r"storage|containers?|jars?|wraps?|foil|food bags?"
_KITCHEN = r"cookware|bakeware|pans?|pots?|skillets?|knife|knives|cutlery|utensils?|appliances?|grills?|smokers?|ovens?|boards?|kitchenware|tableware|glassware|blenders?"


async def ensure(db) -> None:
    await db.execute("""CREATE TABLE IF NOT EXISTS board_products (
        prospect_id TEXT PRIMARY KEY, product TEXT DEFAULT '', name TEXT DEFAULT '', placed_by TEXT DEFAULT 'sellbird',
        requested INTEGER DEFAULT 0, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")


async def _rows(state, sql, params=()):
    return await brand_research._rows(state, sql, params)


async def _exec(state, sql, params=()):
    return await brand_research._exec(state, sql, params)


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _names(option: str) -> list[str]:
    return list(dict.fromkeys(x.strip() for x in str(engine_options.get(option) or "").split(",") if x.strip()))


# --- products ------------------------------------------------------------------------------

async def products(state) -> list[dict]:
    """Every product, in the order the board shows them. Events need a date that hasn't passed."""
    out, today = [], date.today().isoformat()
    for ev in await event_campaigns._rows(
            state, "SELECT e.*, s.mapping_json, s.last_read, s.error AS source_error FROM event_items e "
                   "LEFT JOIN event_sources s ON s.id=e.source_id WHERE e.present=1 AND e.enabled=1"):
        use = event_campaigns.resolved(ev)
        if use["date"] and use["date"] >= today:
            out.append({"key": f"event:{ev['id']}", "kind": "event", "name": ev["name"], "date": use["date"],
                        "confirmed": event_campaigns.confirmed(ev), "event": {**ev, "use": use}})
    out.sort(key=lambda p: p["date"])
    out += [{"key": f"campaign:{_slug(n)}", "kind": "campaign", "name": n} for n in _names("board_campaigns")]
    out += [{"key": f"offer:{_slug(n)}", "kind": "offer", "name": n} for n in _names("board_offers")]
    return out


def best_offer(dossier: dict, items: list[dict]) -> dict | None:
    """The always-on offer that suits a product: by what it is, else by the kind of page it matched."""
    offers = {_slug(p["name"]): p for p in items if p["kind"] == "offer"}
    if not offers:
        return None
    text = f"{dossier.get('kind') or ''} {(dossier.get('product') or {}).get('name') or ''}".lower()
    for words, name in ((_STORAGE, "storage-essentials"), (_KITCHEN, "kitchen-essentials"), (_DRINK, "drink-pairing")):
        if name in offers and re.search(rf"\b({words})\b", text):
            return offers[name]
    return offers.get("ingredient-line") or next(iter(offers.values()))


def best_product(dossier: dict, items: list[dict], tagged: str = "") -> dict | None:
    """Events first: the one research matched, else the confirmed one their company was tagged with."""
    events = [p for p in items if p["kind"] == "event"]
    said = ((dossier.get("event") or {}).get("name") or "").strip().lower()
    if said:
        for test in (lambda p: p["name"].lower() == said,
                     lambda p: said in p["name"].lower() or said in (p["event"].get("status") or "").lower()):
            hit = next((p for p in events if test(p)), None)
            if hit:
                return hit
    hit = next((p for p in events if p["key"] == f"event:{tagged}" and p["confirmed"]), None)
    return hit or best_offer(dossier, items)


async def saved(state, prospect_ids=None) -> dict:
    rows = await _rows(state, "SELECT * FROM board_products")
    want = set(prospect_ids) if prospect_ids is not None else None
    return {r["prospect_id"]: r for r in rows if want is None or r["prospect_id"] in want}


async def _tags(state) -> dict:
    return {r["prospect_id"]: r["event_id"] for r in await event_campaigns._rows(
        state, "SELECT prospect_id, event_id FROM event_prospects ORDER BY manual, created_at")}


async def for_person(state, prospect, dossier: dict | None = None) -> dict | None:
    """What this person is offered: {"key", "kind", "name", "by", ...}, or None."""
    items = await products(state)
    row = (await saved(state, [prospect.id])).get(prospect.id)
    if row and row["placed_by"] == "you":
        hit = next((p for p in items if p["key"] == row["product"]), None)
        if hit:
            return {**hit, "by": "you"}
    if not dossier:
        return None
    hit = best_product(dossier, items, (await _tags(state)).get(prospect.id, ""))
    return {**hit, "by": "sellbird"} if hit else None


# --- drafting ------------------------------------------------------------------------------

def _phrase(product: dict) -> str:
    return PHRASES.get(product["name"].lower(), f"in our {product['name']}")


def _feature(product: dict) -> dict:
    ev, use = product["event"], product["event"]["use"]
    return {"name": ev["name"], "date": use["date"], "keywords": use["keywords"], "angle": use["angle"],
            "status": ev.get("status") or "", "deadline": ev.get("deadline") or "",
            "searches": event_campaigns.searches(ev.get("demand") or ""), "known": True, "page": None, "loose": True}


async def apply(state, prospect, dossier: dict) -> tuple[dict, dict | None]:
    """The research as this person's email should use it, given the product they're offered."""
    product = await for_person(state, prospect, dossier)
    if not product or product["by"] != "you":
        return dossier, product
    if product["kind"] != "event":
        return {**{k: v for k, v in dossier.items() if k != "event"}, "offer": _phrase(product)}, product
    own = best_product({"event": dossier["event"]}, [product]) if dossier.get("event") else None
    return (dossier if own else {**dossier, "event": _feature(product)}), product


async def drafted(state, prospect_id: str, product: dict | None) -> None:
    """A draft exists: keep the product it was written for, and close the request."""
    if product:
        await _exec(state, "INSERT INTO board_products (prospect_id, product, name, placed_by) VALUES (?,?,?,?) "
                           "ON CONFLICT(prospect_id) DO UPDATE SET product=excluded.product, name=excluded.name, "
                           "placed_by=excluded.placed_by, requested=0, updated_at=CURRENT_TIMESTAMP",
                    (prospect_id, product["key"], product["name"], product["by"]))
    else:
        await _exec(state, "UPDATE board_products SET requested=0 WHERE prospect_id=?", (prospect_id,))


async def requested(state) -> list:
    """People you dragged onto a product who have no draft yet, oldest first."""
    out = []
    for r in await _rows(state, "SELECT b.prospect_id AS id FROM board_products b JOIN prospects p ON p.id=b.prospect_id "
                                "WHERE b.requested=1 AND p.status='new' AND COALESCE(p.email,'') != '' "
                                "ORDER BY b.updated_at LIMIT ?", (MAX_REQUESTS,)):
        prospect = await state.get_prospect(r["id"])
        if prospect and not await state.is_suppressed(prospect.email) and not await state.colleague_who_replied(prospect.id):
            out.append(prospect)
    return out


async def request_keys(state, prospects) -> dict:
    """A campaign each for the people you dragged, so their emails are their own."""
    rows = await saved(state, [p.id for p in prospects])
    return {p.id: f"{p.company}: {rows[p.id]['name']} ({p.first_name or p.email})"[:160] for p in prospects if p.id in rows}


async def colleagues(state, prospect) -> list[dict]:
    """First emails already written to other people at the same company."""
    if not prospect.company_id:
        return []
    return await _rows(state, """SELECT p.first_name, p.title, o.subject, o.body FROM outbox o JOIN prospects p ON p.id=o.prospect_id
        WHERE p.company_id=? AND p.id != ? AND o.kind='sequence' AND o.step=1
          AND o.status IN ('pending_review','approved','sending','sent') ORDER BY o.created_at DESC LIMIT 4""",
                       (prospect.company_id, prospect.id))


_ANGLES = (
    (r"founder|owner|chief executive|\bceo\b|president|managing director|partner\b", "what it would mean for the brand as a whole"),
    (r"social|content|communit|influencer|\bpr\b|communications", "how it would look and the story it tells"),
    (r"market|brand|growth|digital|e-?commerce", "who sees it, and the moment they see it in"),
    (r"sales|trade|account|partnership|business development|retail", "people choosing what to buy as they plan dinner"),
    (r"chef|culinary|product|innovation|winemaker|brewer|distiller|maker", "how the product cooks, pours or tastes with the dish"),
)
_SPARE = ("the dish itself and why the product belongs in it", "the moment in the week someone cooks this",
          "what someone would reach for in the shop")


def angle_for(title: str, already: int) -> str:
    for pattern, angle in _ANGLES:
        if re.search(pattern, title or "", re.I):
            return angle
    return _SPARE[already % len(_SPARE)]


def colleague_rule(others: list[dict], title: str) -> str:
    if not others:
        return ""
    from sellbird.untrusted import fence
    seen = "\n\n".join(f"To {o['first_name'] or 'the general inbox'}, {o['title'] or 'role unknown'}\n"
                       f"Subject: {o['subject']}\n{o['body']}" for o in others)
    return ("\n\nCOLLEAGUES at the same company already have the emails below, and they may compare. Write this one "
            f"afresh, for this person's job: lead with {angle_for(title, len(others))}. Where the instructions above say "
            "\"word for word\" about your opening or about why people come to us, use your own words instead, and keep any "
            "figure exact. Use a different subject, and don't reuse a sentence.\n" + fence(seen, "emails to colleagues"))


def _shingles(text: str) -> set:
    words = re.findall(r"[a-z0-9']+", text.lower())
    return {tuple(words[i:i + 5]) for i in range(len(words) - 4)}


def too_alike(email: dict, others: list[dict], fixed=()) -> str:
    """Why this reads like a colleague's email, or "". ``fixed``: sentences that have to match."""
    body = email["body"]
    for sentence in fixed:
        body = body.replace(sentence, " ")
    mine = _shingles(body)
    for o in others:
        if email["subject"].strip().lower() == (o["subject"] or "").strip().lower():
            return f"has the same subject as the email to {o['first_name'] or 'a colleague'}"
        if mine and len(mine & _shingles(o["body"] or "")) / len(mine) > 0.4:
            return f"repeats the email to {o['first_name'] or 'a colleague'}; say it differently"
    return ""


async def writer_note(state, prospect_ids) -> tuple[str, bool]:
    """For someone without research: what you picked for them and their colleagues' emails, and whether
    you picked something (then their event tag doesn't count)."""
    prospect = await state.get_prospect(prospect_ids[0]) if len(prospect_ids or []) == 1 else None
    if prospect is None:
        return "", False
    from sellbird.untrusted import fence
    text, product = "", await for_person(state, prospect)
    if product:
        facts = f"Offer: {product['name']}"
        if product["kind"] == "event":
            use = product["event"]["use"]
            facts += f"\nGoes live: {use['date']}\nNotes, to understand it, never to repeat: {use['angle']}"
        else:
            facts += f"\nIn a sentence: their product {_phrase(product)}"
        text += ("\n\nWHAT TO OFFER THIS PERSON, picked by the owner. The first email's one question asks if they'd "
                 "like to be part of it. Say nothing about it beyond this:\n" + fence(facts, "what to offer"))
    text += colleague_rule(await colleagues(state, prospect), prospect.title)
    return text, product is not None


async def can_write_to(state, prospect) -> None:
    """Raises, in plain words, when a new sequence can't be started for this person."""
    if not prospect.email:
        raise ValueError("Sellbird has no email address for them yet, so it can't write to them.")
    if await state.is_suppressed(prospect.email):
        raise ValueError("They're on the never-email list.")
    if await state.colleague_who_replied(prospect.id):
        raise ValueError("Someone at their company already replied, so nobody else there is emailed.")
    out = await _rows(state, "SELECT 1 FROM outbox WHERE prospect_id=? AND kind='sequence' AND status IN ('approved','sending','sent') LIMIT 1",
                      (prospect.id,))
    if out or prospect.status in STOPPED:
        raise ValueError("They already have an email that's approved or sent.")


async def find_product(state, wanted: str) -> dict:
    """A product by its key or its name. Part of a name is enough when only one has it."""
    items, want = await products(state), wanted.strip().lower()
    hits = [p for p in items if want in (p["key"].lower(), p["name"].lower())] or \
        [p for p in items if want and want in p["name"].lower()]
    if len(hits) != 1:
        raise ValueError("That product is no longer there. Refresh the page, or read the list again." if not hits else
                         "That could be several products: " + "; ".join(p["name"] for p in hits[:6]) + ".")
    return hits[0]


async def clear_waiting(state, prospect_id: str) -> None:
    """Drop the drafts waiting for this person, so a new one can take their place."""
    await brand_research._leave_old_campaigns(state, prospect_id)
    await _exec(state, "DELETE FROM brand_drafts WHERE prospect_id=?", (prospect_id,))


async def place(state, prospect_id: str, product: dict, ask: bool) -> None:
    await _exec(state, "INSERT INTO board_products (prospect_id, product, name, placed_by, requested) VALUES (?,?,?,'you',?) "
                       "ON CONFLICT(prospect_id) DO UPDATE SET product=excluded.product, name=excluded.name, "
                       "placed_by='you', requested=excluded.requested, updated_at=CURRENT_TIMESTAMP",
                (prospect_id, product["key"], product["name"], int(ask)))


async def move(state, prospect_id: str, wanted: str, draft: bool = True) -> dict:
    """You (or your agent) matched someone to a product. With ``draft``, a draft is asked for and any
    waiting one is dropped; without it, only the match is kept."""
    prospect = await state.get_prospect(prospect_id)
    if prospect is None:
        raise ValueError("That person is no longer there. Refresh the page.")
    product = await find_product(state, wanted)
    await can_write_to(state, prospect)
    if draft:
        await clear_waiting(state, prospect_id)
    await place(state, prospect_id, product, draft)
    if draft or prospect.status == "no_tip":
        await _exec(state, "UPDATE prospects SET status='new' WHERE id=?", (prospect_id,))
    return {"name": product["name"], "product": product["key"], "confirmed": product.get("confirmed", True)}


# --- the page ------------------------------------------------------------------------------

def _facts(d: dict, product: dict | None = None) -> list[dict]:
    page = d.get("page") or {}
    rows = [("Product", (d.get("product") or {}).get("name")), ("Goes with", (d.get("uses") or {}).get("text")),
            ("Your page that suits them", page.get("title")), ("Why they fit", d.get("why")),
            ("Best fit", product["name"] if product else "")]
    return [{"label": k, "value": str(v)} for k, v in rows if v]


async def _research(state) -> dict:
    return {r["company_id"]: {**r, "dossier": json.loads(r["dossier_json"] or "{}")}
            for r in await _rows(state, "SELECT company_id, status, reason, dossier_json FROM brand_research")}


async def _emails(state) -> dict:
    """{prospect id: their cold emails, by campaign}, without the ones you rejected."""
    out: dict = {}
    for r in await _rows(state, "SELECT id, prospect_id, campaign_id, step, subject, status, error, send_at, sent_at, updated_at "
                                "FROM outbox WHERE kind='sequence' AND status != 'rejected' ORDER BY created_at, step"):
        out.setdefault(r["prospect_id"], []).append(r)
    return out


def _status(p: dict, emails: list[dict], wanted: bool) -> tuple[str, str] | None:
    """(tag, one line) for a person's outreach, or None when there is none."""
    by = {s: [e for e in emails if e["status"] == s] for s in ("pending_review", "approved", "sending", "sent", "failed", "cancelled")}
    total = max([p.get("steps") or 0, *[int(e["step"] or 1) for e in emails]], default=0)
    if by["pending_review"]:
        first = min(int(e["step"] or 1) for e in by["pending_review"])
        if p["email_status"] in UNCHECKED:
            return "Draft", "Can't send until the address is verified"
        return "Draft", "Waiting for your approval" if first == 1 else f"Email {first} is waiting for your approval"
    if wanted:
        return "Draft", "Drafting on the next cycle"
    if p["status"] in ("replied", "meeting"):
        return "Sent", "They replied"
    if by["failed"] and not by["approved"]:
        why = re.sub(r"^gate:\s*", "", by["failed"][-1]["error"] or "It couldn't be sent")
        return "Failed", why[:140]
    if by["approved"] or by["sending"]:
        return "Approved", f"Email {len(by['sent'])} of {total} sent, the next is approved" if by["sent"] else "Approved, not sent yet"
    if by["sent"]:
        return "Sent", f"Email {len(by['sent'])} of {total} sent" + (", the rest stopped" if by["cancelled"] else "")
    if p["status"] == "write_failed":
        return "Failed", "Sellbird couldn't write a good draft"
    return None


_ORDER = {"Draft": 0, "Failed": 1, "Approved": 2, "Sent": 3}


async def _everything(state, config=None) -> dict:
    research, emails, items = await _research(state), await _emails(state), await products(state)
    rows, tags = await saved(state), await _tags(state)
    steps: dict = {}
    for c in await _rows(state, "SELECT id, sequence_json, prospect_ids_json FROM campaigns WHERE channel='email' ORDER BY created_at"):
        for pid in json.loads(c["prospect_ids_json"] or "[]"):
            steps[pid] = len(json.loads(c["sequence_json"] or "[]"))
    people = await _rows(state, "SELECT id, company_id, first_name, last_name, email, COALESCE(email_status,'') AS email_status, title, "
                                "COALESCE(company,'') AS company, status, COALESCE(score,0) AS score, created_at FROM prospects "
                                "ORDER BY created_at DESC")
    risky = config is not None and getattr(config.channels.email, "send_to_risky", False)
    sendable = ("verified", "risky") if risky else ("verified",)
    waiting, matched, outreach = [], {}, []
    for p in people:
        entry = research.get(p["company_id"]) or {}
        p["researched"] = entry.get("status") == "ready"
        d = entry.get("dossier") or {}
        row = rows.get(p["id"])
        p["steps"] = steps.get(p["id"], 0)
        mine = row and next((i for i in items if i["key"] == row["product"]), None)
        fit = mine or (best_product(d, items, tags.get(p["id"], "")) if p["researched"] else None)
        found = _status(p, emails.get(p["id"], []), bool(row and row["requested"] and p["status"] == "new"))
        name = " ".join(x for x in (p["first_name"], p["last_name"]) if x) or p["email"] or "Unnamed"
        card = {"id": p["id"], "name": name, "title": p["title"] or "", "company": p["company"], "email": p["email"] or "",
                "check": CHECKS.get(p["email_status"], "Guessed") if p["email"] else "", "researched": p["researched"],
                "facts": _facts(d, fit) if p["researched"] else []}
        if found:
            outreach.append({**card, "tag": found[0], "note": found[1], "product": (row or {}).get("name") or (fit or {}).get("name", ""),
                             "steps": p["steps"], "sent": sum(e["status"] == "sent" for e in emails.get(p["id"], []))})
        elif p["status"] in ("new", "no_tip", "queued"):  # queued with no emails left: you rejected them
            if fit and p["status"] == "new" and p["researched"] and p["email_status"] in sendable:
                matched.setdefault(fit["key"], []).append({**card, "why": d.get("why") or ""})
            else:
                waiting.append(card)
    waiting.sort(key=lambda c: not c["researched"])
    outreach.sort(key=lambda o: _ORDER[o["tag"]])
    return {"research": research, "products": items, "people": waiting, "matched": matched, "outreach": outreach, "total": len(people)}


def _reason(text: str) -> str:
    return "Your site couldn't make the mockup" if text.startswith("render_placement_mockup") else text


async def _companies(state, research: dict, config=None) -> list[dict]:
    line = [r["id"] for r in await brand_research._waiting(state, config)]
    place = {cid: i for i, cid in enumerate(line)}
    rows = await _rows(state, "SELECT c.id, c.name, c.domain, (SELECT COUNT(*) FROM prospects p WHERE p.company_id=c.id) AS people "
                              "FROM companies c ORDER BY c.created_at DESC")
    items = await products(state)
    out = []
    for c in rows:
        entry = research.get(c["id"]) or {}
        people = "No contact yet" if not c["people"] else "1 person" if c["people"] == 1 else f"{c['people']} people"
        card = {"id": c["id"], "name": c["name"] or c["domain"], "domain": c["domain"], "tag": "", "detail": people, "facts": [], "rank": 3}
        if c["id"] in place:
            n = place[c["id"]]
            card.update(tag="Waiting", rank=1, order=n, detail="Next in line for research" if n == 0 else f"Number {n + 1} in line for research")
        elif entry.get("status") == "ready":
            card.update(tag="Researched", rank=0, facts=_facts(entry["dossier"], best_product(entry["dossier"], items)))
        elif entry.get("status") == "skip":
            card.update(tag="Skipped", rank=2, detail=_reason(entry.get("reason") or "Skipped"))
        out.append(card)
    out.sort(key=lambda c: (c["rank"], c.get("order", 0)))
    return out


def _page(rows: list[dict], offset: int, q: str = "", researched: bool = False) -> dict:
    q = q.strip().lower()
    if researched:
        rows = [r for r in rows if r.get("researched") or r.get("tag") == "Researched"]
    if q:
        rows = [r for r in rows if q in " ".join(str(r.get(k) or "") for k in ("name", "company", "title", "email", "domain", "product")).lower()]
    offset = max(0, offset)
    return {"items": rows[offset:offset + PAGE], "total": len(rows)}


async def listing(state, kind: str, offset: int = 0, q: str = "", researched: bool = False, config=None) -> dict:
    if kind == "companies":
        return _page(await _companies(state, await _research(state), config), offset, q, researched)
    if kind == "people":
        return _page((await _everything(state, config))["people"], offset, q, researched)
    raise ValueError("Unknown list.")


async def board(state, q: str = "", researched: bool = False, config=None) -> dict:
    every = await _everything(state, config)
    companies = await _companies(state, every["research"], config)
    count = {t: sum(c["tag"] == t for c in companies) for t in ("Researched", "Waiting", "Skipped")}
    shown = []
    for p in every["products"]:
        people = every["matched"].get(p["key"], [])
        found = _page(people, 0, q, researched)
        shown.append({"key": p["key"], "kind": p["kind"], "name": p["name"], "date": p.get("date", ""),
                      "confirmed": p.get("confirmed", True), "count": found["total"], "people": found["items"]})
    q_out = q.strip().lower()
    outreach = [o for o in every["outreach"] if (not researched or o["researched"]) and
                (not q_out or q_out in f"{o['name']} {o['company']} {o['title']} {o['email']} {o['product']}".lower())]
    return {"companies": {**_page(companies, 0, q, researched), "all": len(companies), "researched": count["Researched"],
                          "waiting": count["Waiting"], "skipped": count["Skipped"]},
            "people": {**_page(every["people"], 0, q, researched), "all": every["total"], "unmatched": len(every["people"])},
            "products": shown, "outreach": {"items": outreach[:200], "total": len(outreach),
                                            "tags": {t: sum(o["tag"] == t for o in outreach) for t in _ORDER}}}


async def outreach(state, prospect_id: str, config=None) -> dict | None:
    """One person's sequence: each email with what can be done to it."""
    card = next((o for o in (await _everything(state, config))["outreach"] if o["id"] == prospect_id), None)
    if card is None:
        return None
    mail = await _rows(state, "SELECT * FROM outbox WHERE prospect_id=? AND kind='sequence' AND status != 'rejected' ORDER BY created_at, step",
                       (prospect_id,))
    campaign = await _rows(state, "SELECT id, sequence_json FROM campaigns WHERE channel='email' AND prospect_ids_json LIKE ? "
                                  "ORDER BY created_at DESC LIMIT 1", (f'%"{prospect_id}"%',))
    written = {int(s.get("step") or i): s for i, s in enumerate(json.loads(campaign[0]["sequence_json"] or "[]") if campaign else [], 1)}
    if campaign and any(m["campaign_id"] == campaign[0]["id"] for m in mail):
        mail = [m for m in mail if m["campaign_id"] == campaign[0]["id"]]
    staged = {int(m["step"] or 1): m for m in mail}
    emails = []
    for n in sorted({*written, *staged}):
        m, s = staged.get(n), written.get(n) or {}
        emails.append({"step": n, "id": m["id"] if m else "", "status": m["status"] if m else "written",
                       "subject": (m or s).get("subject") or "", "body": (m or s).get("body") or "",
                       "error": (m or {}).get("error") or "", "send_at": (m or {}).get("send_at") or "", "sent_at": (m or {}).get("sent_at") or "",
                       "delay_days": s.get("delay_days") or 0})
    who = await state.get_prospect(prospect_id)
    others = await _rows(state, """SELECT DISTINCT p.id, p.first_name, p.last_name, p.title FROM prospects p JOIN outbox o ON o.prospect_id=p.id
        WHERE p.company_id=? AND p.company_id != '' AND p.id != ? AND o.kind='sequence'
          AND o.status IN ('pending_review','approved','sending','sent')""", (who.company_id, prospect_id))
    draft = await _rows(state, "SELECT picture, company_id FROM brand_drafts WHERE prospect_id=?", (prospect_id,))
    picture = draft[0]["company_id"] if draft and draft[0]["picture"] == "shown" and \
        brand_research.mockup_path(draft[0]["company_id"]).is_file() else ""
    why = next((f["value"] for f in card["facts"] if f["label"] == "Why they fit"), "")
    return {**card, "emails": emails, "why": why, "picture": picture, "sendable": card["check"] not in ("Guessed", "Invalid", ""),
            "colleagues": [{"id": o["id"], "name": " ".join(x for x in (o["first_name"], o["last_name"]) if x) or "General inbox",
                            "title": o["title"] or ""} for o in others]}
