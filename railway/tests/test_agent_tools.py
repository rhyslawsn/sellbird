import json

import pytest
import pytest_asyncio

from sellbird import agent_policy, agent_tools as at, board, brand_research as br, engine_options
from sellbird.config import SellbirdConfig
from sellbird.integrations import email_finder
from sellbird.models.company import Company
from sellbird.models.prospect import Prospect
from sellbird.state import StateManager

pytestmark = pytest.mark.asyncio

EMAILS = [{"subject": "ridge rigatoni in a baked ziti", "body": "Ciao Ana,\n\nYour rigatoni would suit our baked ziti.\n\nWould you like to see it there?"},
          {"subject": "ridge rigatoni in a baked ziti", "body": "Ciao Ana,\n\nIt also holds a slow tomato sauce well.\n\nShall I send a picture?", "delay_days": 5}]


def config(**email):
    return SellbirdConfig(persona={"name": "Penny Doe", "role": "Partnerships", "company": "Example Kitchen", "email": "penny@example.com", "linkedin": "", "tone": ""},
                          product={"name": "Example", "description": "Recipes.", "pricing": "", "key_benefits": [], "objection_responses": {}},
                          icp={"industries": [], "company_size": "1-50", "titles": [], "geography": [], "signals": []}, channels={"email": {"provider": "resend", **email}})


@pytest_asyncio.fixture
async def state(tmp_path, monkeypatch):
    s = StateManager(tmp_path / "s.db")
    await s.init_db()
    monkeypatch.setattr(engine_options, "_saved", {})
    answers = {"good@ridge.example": "verified", "bad@ridge.example": "invalid", "any@ridge.example": "risky"}

    async def mx(domain):
        return "" if domain == "nowhere.example" else "mx." + domain

    async def verdict(email, env=None):
        return answers.get(email, "guess")
    monkeypatch.setattr(email_finder, "get_mx_host", mx)
    monkeypatch.setattr(email_finder, "verify_published_address", verdict)
    return s


async def ana(state, **kw):
    cid = await state.add_company(Company(name="Ridge Pasta", domain="ridge.example"))
    return await state.add_prospect(Prospect(**{"first_name": "Ana", "last_name": "Lee", "title": "Founder", "email": "good@ridge.example",
                                                "email_status": "verified", "company_id": cid, "company": "Ridge Pasta", **kw}))


async def outbox(state, pid):
    return await br._rows(state, "SELECT * FROM outbox WHERE prospect_id=? AND status != 'rejected' ORDER BY step", (pid,))


async def test_checking_addresses(state):
    pid = await ana(state, email_status="guess")
    out = await at.check_emails(state, None, ["Good@ridge.example", "bad@ridge.example", "any@ridge.example", "x@nowhere.example", "nonsense"])
    assert [r["status"] for r in out] == ["verified", "invalid", "risky", "guess", "invalid"]
    assert [r["can_be_emailed"] for r in out] == [True, False, False, False, False]
    assert out[0]["prospect_id"] == pid and (await state.get_prospect(pid)).email_status == "verified"
    with pytest.raises(ValueError, match="at most"):
        await at.check_emails(state, None, [f"a{i}@ridge.example" for i in range(11)])


async def test_adding_people(state):
    out = await at.add_person(state, None, {"first_name": "Bo", "email": "good@ridge.example", "company": "Ridge Pasta", "website": "https://www.ridge.example/shop"})
    p = await state.get_prospect(out["prospect_id"])
    assert out["created"] and out["email_check"]["can_be_emailed"] and p.email_status == "verified" and p.company == "Ridge Pasta"
    again = await at.add_person(state, None, {"first_name": "Other", "email": "good@ridge.example"})
    assert not again["created"] and again["prospect_id"] == p.id and (await state.get_prospect(p.id)).first_name == "Bo"
    cy = await at.add_person(state, None, {"first_name": "Cy", "company": "ridge pasta"})
    assert cy["company_id"] == p.company_id and "until they have an email" in cy["message"]
    for bad in ({"title": "Chef"}, {"first_name": "Di"}, {"email": "no"}, {"first_name": "Di", "company": "X", "linkedin_url": "https://evil.example"}):
        with pytest.raises(ValueError):
            await at.add_person(state, None, bad)


async def test_updating_people(state):
    pid = await ana(state)
    await at.write_sequence(state, config(), pid, EMAILS)
    out = await at.update_person(state, None, pid, {"title": "Owner", "first_name": "", "email": "any@ridge.example"})
    p = await state.get_prospect(pid)
    assert (p.title, p.first_name, p.email, p.email_status) == ("Owner", "Ana", "any@ridge.example", "risky")
    assert out["changed"] == ["email", "title"] and {m["to_email"] for m in await outbox(state, pid)} == {"any@ridge.example"}
    await state.approve_outbox((await outbox(state, pid))[0]["id"])
    with pytest.raises(ValueError, match="approved or sent"):
        await at.update_person(state, None, pid, {"email": "good@ridge.example"})
    with pytest.raises(ValueError):
        await at.update_person(state, None, pid, {"status": "new", "consent": "yes"})  # not details: nothing to change


async def test_writing_a_sequence_never_approves(state):
    pid = await ana(state)
    out = await at.write_sequence(state, config(require_approval=False), pid, EMAILS, "newsletter")
    rows = await outbox(state, pid)
    assert [(m["step"], m["status"]) for m in rows] == [(1, "pending_review"), (2, "pending_review")] and out["sendable"]
    assert rows[0]["body"].endswith("Penny") and [m["delay_days"] for m in out["emails"]] == [0, 5]
    shown = (await board.board(state))["outreach"]["items"][0]
    assert (shown["tag"], shown["product"], shown["steps"]) == ("Draft", "Newsletter", 2)
    await at.write_sequence(state, config(), pid, EMAILS[:1])
    assert [m["status"] for m in await outbox(state, pid)] == ["pending_review"]  # the old drafts are gone


async def test_a_refused_sequence_leaves_the_old_drafts(state):
    pid = await ana(state)
    await at.write_sequence(state, config(), pid, EMAILS)
    before = await outbox(state, pid)
    for bad in ([], [{"subject": "x"}], [{**EMAILS[0], "body": "Hi {{first_name}}, a word?"}], [{**EMAILS[0], "body": "Ciao Ana, great news!"}],
                [EMAILS[0], {**EMAILS[1], "delay_days": 500}], [{**EMAILS[0], "body": "Ciao Ana,\n\n[mockup]\n\nWould you like it?"}]):
        with pytest.raises(ValueError):
            await at.write_sequence(state, config(), pid, bad)
    with pytest.raises(ValueError):
        await at.write_sequence(state, config(), pid, EMAILS, "no such product")
    assert await outbox(state, pid) == before
    await state.approve_outbox(before[0]["id"])
    with pytest.raises(ValueError, match="approved or sent"):
        await at.write_sequence(state, config(), pid, EMAILS)


async def test_colleagues_cannot_get_the_same_email(state):
    pid = await ana(state)
    await at.write_sequence(state, config(), pid, EMAILS)
    bo = await state.add_prospect(Prospect(first_name="Bo", last_name="Ray", email="bo@ridge.example", email_status="verified",
                                           company_id=(await state.get_prospect(pid)).company_id, company="Ridge Pasta"))
    with pytest.raises(ValueError, match="same subject"):
        await at.write_sequence(state, config(), bo, EMAILS)


async def test_changing_one_email(state):
    pid = await ana(state)
    await at.write_sequence(state, config(), pid, EMAILS)
    await at.update_step(state, config(), pid, 2, {"body": "Ciao Ana,\n\nOne more thought on the sauce.\n\nWorth a look?"})
    rows = await outbox(state, pid)
    assert "One more thought" in rows[1]["body"] and rows[1]["subject"] == EMAILS[1]["subject"]
    await at.update_step(state, config(), pid, 3, {"subject": "someone else", "body": "Ciao Ana,\n\nIs there someone else I should ask?"})
    assert [m["status"] for m in await outbox(state, pid)] == ["pending_review"] * 3
    saved = json.loads((await br._rows(state, "SELECT sequence_json FROM campaigns"))[0]["sequence_json"])
    assert [s["step"] for s in saved] == [1, 2, 3] and saved[1]["delay_days"] == 5
    await state.approve_outbox(rows[0]["id"])
    with pytest.raises(ValueError, match="approved"):
        await at.update_step(state, config(), pid, 1, {"body": "Ciao Ana,\n\nChanged?"})
    with pytest.raises(ValueError, match="step is 1 to 4"):
        await at.update_step(state, config(), pid, 6, {"body": "x"})


async def test_matching_without_a_draft_and_by_name(state):
    pid = await ana(state)
    out = await board.move(state, pid, "Drink pairing", draft=False)
    assert out["product"] == "offer:drink-pairing" and await board.requested(state) == []
    with pytest.raises(ValueError, match="several"):
        await board.move(state, pid, "page feature")
    await board.move(state, pid, "home page")
    assert [p.id for p in await board.requested(state)] == [pid]


async def test_what_the_agent_may_reach():
    for path in ("/api/prospects", "/api/prospects/p1", "/api/prospects/p1/sequence", "/api/prospects/p1/sequence/2", "/api/email-check", "/api/board/move"):
        assert agent_policy.agent_may("POST", path)
    for path in ("/api/outbox/x/approve", "/api/outbox/approve-all", "/api/prospects/p1/sent", "/api/prospects/p1/opt-out/undo", "/api/sending/resume"):
        assert not agent_policy.agent_may("POST", path)
