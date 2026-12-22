import json

import pytest
import pytest_asyncio

from sellbird import board, brand_research as br, engine_options, event_campaigns as ec
from sellbird.models.prospect import Prospect
from sellbird.state import StateManager

pytestmark = pytest.mark.asyncio

DOSSIER = {"v": 99, "kind": "pasta", "product": {"name": "Ridge Rigatoni"}, "uses": {"text": "long bakes"}, "why": "It holds sauce",
           "page": {"dish": "baked ziti", "title": "Baked Ziti"}, "group": {}}


@pytest_asyncio.fixture
async def state(tmp_path, monkeypatch):
    s = StateManager(tmp_path / "s.db")
    await s.init_db()
    monkeypatch.setattr(engine_options, "_saved", {})
    return s


async def person(state, first, title, company="c1", status="verified", **kw):
    return await state.add_prospect(Prospect(first_name=first, last_name="Doe", title=title, company_id=company, company="Ridge Pasta",
                                             email=f"{first.lower()}@{company}.example", email_status=status, **kw))


async def company(state, cid="c1", research="ready", dossier=DOSSIER, reason=""):
    await br._exec(state, "INSERT INTO companies (id, name, domain) VALUES (?,?,?)", (cid, f"Company {cid}", f"{cid}.example"))
    if research:
        await br._save(state, cid, research, reason, dossier)


async def event(state, eid="e1", name="Pasta Nights", when="2099-01-03"):
    await ec._exec(state, "INSERT INTO event_sources (id, kind, last_read, mapping_json) VALUES ('s','csv','2026-01-01',?)", (json.dumps({"status": 1}),))
    await ec._exec(state, "INSERT INTO event_items (id, source_id, row_key, name, date, status) VALUES (?,'s',?,?,?,'Suggested')", (eid, eid, name, when))


async def test_everyone_reachable_is_written_to_and_the_inbox_only_without_them(state):
    await company(state)
    a, b = await person(state, "Ana", "Founder"), await person(state, "Bo", "Brand manager")
    inbox = await person(state, "", "", source="company_inbox")
    await person(state, "Cy", "Marketing", status="guess")
    assert set(await br._ready_people(state)) == {a, b}
    await br._exec(state, "UPDATE prospects SET email_status='guess' WHERE id IN (?,?)", (a, b))
    assert await br._ready_people(state) == [inbox]


async def test_the_board_places_people(state):
    await company(state)
    await company(state, "c2", "skip", {}, "No product photo.")
    await company(state, "c3", None)
    ana, cy = await person(state, "Ana", "Founder"), await person(state, "Cy", "Chef", status="guess")
    await person(state, "Dee", "Owner", "c3")
    b = await board.board(state)
    assert [c["tag"] for c in b["companies"]["items"]] == ["Researched", "Waiting", "Skipped"]
    assert b["companies"]["items"][1]["detail"] == "Next in line for research"
    ingredient = next(p for p in b["products"] if p["name"] == "Ingredient line")
    assert [p["id"] for p in ingredient["people"]] == [ana] and ingredient["people"][0]["why"] == "It holds sauce"
    assert b["people"]["items"][0]["id"] == cy and b["people"]["items"][0]["researched"] and b["people"]["unmatched"] == 2
    assert (await board.listing(state, "people", 0, "dee"))["total"] == 1


async def test_dragging_asks_for_a_draft_that_skips_the_checks(state):
    await company(state, "c1", "skip", {}, "No photo.")
    await event(state)
    cy = await person(state, "Cy", "Chef", status="guess")
    await br.park_skipped(state)
    assert (await state.get_prospect(cy)).status == "no_tip"
    await board.move(state, cy, "event:e1")
    await br.park_skipped(state)
    assert [p.id for p in await board.requested(state)] == [cy]
    note, picked = await board.writer_note(state, [cy])
    assert picked and "Pasta Nights" in note
    shown = (await board.board(state))["outreach"]["items"]
    assert [(o["tag"], o["product"]) for o in shown] == [("Draft", "Pasta Nights")]
    with pytest.raises(ValueError):
        await board.move(state, cy, "event:gone")


async def test_an_approved_email_has_its_own_tag_and_cannot_be_moved(state):
    await company(state)
    ana = await person(state, "Ana", "Founder")
    item = await state.add_outbox_item(prospect_id=ana, to_email="ana@c1.example", subject="hi", body="hello", send_at="2026-01-01", campaign_id="x")
    assert (await board.board(state))["outreach"]["items"][0]["tag"] == "Draft"
    await state.approve_outbox(item)
    assert (await board.board(state))["outreach"]["items"][0]["tag"] == "Approved"
    with pytest.raises(ValueError, match="approved or sent"):
        await board.move(state, ana, "offer:newsletter")
    assert (await board.outreach(state, ana))["emails"][0]["status"] == "approved"


async def test_the_email_uses_the_product_you_picked(state):
    await company(state, dossier={**DOSSIER, "event": {"name": "Other", "date": "2099-02-01"}})
    await event(state)
    ana = await person(state, "Ana", "Founder")
    p = await state.get_prospect(ana)
    await board.move(state, ana, "offer:newsletter")
    d, product = await board.apply(state, p, {**DOSSIER, "event": {"name": "Other"}})
    assert "event" not in d and d["offer"] == "in our dinner newsletter" and product["by"] == "you"
    await board.move(state, ana, "event:e1")
    d, _ = await board.apply(state, p, DOSSIER)
    assert d["event"]["name"] == "Pasta Nights" and d["event"]["loose"]
    assert "not in it" in br._facts_text(br._to_write(d, 0), "none")


async def test_colleagues_get_different_emails():
    first = {"first_name": "Ana", "title": "Founder", "subject": "ridge rigatoni in a bake",
             "body": "Your rigatoni would pair really well with the baked ziti we published for people who cook at home."}
    assert "same subject" in board.too_alike({"subject": "Ridge rigatoni in a bake", "body": "x"}, [first])
    assert "repeats" in board.too_alike({"subject": "other", "body": first["body"]}, [first])
    assert not board.too_alike({"subject": "other", "body": "Someone planning a Sunday dinner decides what pasta to buy right there on the page."}, [first])
    assert board.angle_for("Head of Marketing", 1) != board.angle_for("Founder", 1)
    assert "Ana" in board.colleague_rule([first], "Head of Marketing")


async def test_offers_follow_the_kind_of_product(state):
    items = await board.products(state)
    pick = lambda kind: board.best_offer({"kind": kind}, items)["name"]
    assert pick("brandy") == "Drink pairing"
    assert (pick("red wine"), pick("skillet"), pick("hot sauce"), pick("storage containers")) == \
        ("Drink pairing", "Kitchen essentials", "Ingredient line", "Storage essentials")
