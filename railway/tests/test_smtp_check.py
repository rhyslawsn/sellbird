import asyncio
import time
from types import SimpleNamespace

import pytest
import pytest_asyncio

from sellbird import engine_options, smtp_check
from sellbird.integrations import email_finder
from sellbird.models.prospect import Prospect
from sellbird.state import StateManager

pytestmark = pytest.mark.asyncio


async def server(replies):
    """A mail server that answers each RCPT by the address's local part ("*" for any other)."""
    async def talk(reader, writer):
        writer.write(b"220 ready\r\n")
        while line := await reader.readline():
            text = line.decode().strip()
            if text.upper().startswith("RCPT"):
                local = text.split("<")[1].split("@")[0]
                writer.write(replies.get(local, replies["*"]).encode() + b"\r\n")
            elif text.upper().startswith("QUIT"):
                writer.write(b"221 bye\r\n")
                break
            else:
                writer.write(b"250 ok\r\n")
        await writer.drain()
        writer.close()

    return await asyncio.start_server(talk, "127.0.0.1", 0)


@pytest.mark.parametrize("replies, expected", [
    ({"jane": "250 ok", "*": "550 5.1.1 user unknown"}, "verified"),
    ({"*": "550 5.1.1 user unknown"}, "invalid"),
    ({"*": "250 ok"}, "risky"),
    ({"*": "550 5.7.1 blocked using Spamhaus"}, None),
    ({"jane": "250 ok", "*": "451 try later"}, None),
    ({"jane": "550 5.4.1 access denied", "*": "550 5.4.1 access denied"}, None),
])
async def test_reads_the_server_answer(monkeypatch, replies, expected):
    monkeypatch.setattr(smtp_check, "_paused_until", 0.0)
    mail = await server(replies)
    monkeypatch.setattr(smtp_check, "PORT", mail.sockets[0].getsockname()[1])
    async with mail:
        assert await smtp_check.check("jane@example.com", "127.0.0.1") == expected
    assert ("example.com" in smtp_check.said) == (expected is None)


async def test_the_servers_reason_is_kept_without_addresses():
    smtp_check._quote("example.com", 550, "5.7.1 <jane@example.com>: blocked\nsee https://example.org")
    assert smtp_check.said["example.com"] == "550 5.7.1 <(address)>: blocked see https://example.org"


@pytest_asyncio.fixture
async def people(tmp_path, monkeypatch):
    """A database, a mail server where only bo.ray, jdoe and amy exist, and no verifier keys."""
    state = StateManager(tmp_path / "s.db")
    await state.init_db()
    mail = await server({"bo.ray": "250 ok", "jdoe": "250 ok", "amy": "250 ok", "*": "550 5.1.1 user unknown"})
    monkeypatch.setattr(smtp_check, "_paused_until", 0.0)
    monkeypatch.setattr(smtp_check, "PORT", mail.sockets[0].getsockname()[1])
    monkeypatch.setattr(email_finder, "_hunter_api_key", lambda: "")

    async def mx(domain):
        return "127.0.0.1"
    monkeypatch.setattr(email_finder, "get_mx_host", mx)

    async def add(first, last, email, email_status="guess", **kw):
        return await state.add_prospect(Prospect(first_name=first, last_name=last, email=email, email_status=email_status, **kw))
    async with mail:
        yield state, add


async def seen(state, pid):
    p = await state.get_prospect(pid)
    return p.email, p.email_status


async def test_a_full_pass_tries_other_formats_once(people):
    state, add = people
    bo = await add("Bo", "Ray", "bo.ray@example.com")
    jane = await add("Jane", "Doe", "jane.doe@example.com")
    amy = await add("Amy", "Lin", "amy.lin@example.com", "invalid")
    zed = await add("Zed", "Orr", "zed.orr@example.com", "invalid")
    gone = await add("Amy", "Orr", "amy.orr@example.com", "invalid", status="bounced")
    assert await smtp_check.recheck(state, None) == 2
    assert await seen(state, bo) == ("bo.ray@example.com", "verified")
    assert await seen(state, jane) == ("jdoe@example.com", "verified")
    assert await seen(state, zed) == ("zed.orr@example.com", "invalid")
    assert await seen(state, gone) == ("amy.orr@example.com", "invalid")
    # Another Amy is known there, so amy@ could be hers: never tried.
    assert await seen(state, amy) == ("amy.lin@example.com", "invalid")


async def test_never_takes_someone_elses_address(people):
    state, add = people
    await add("John", "Doe", "john.doe@example.com", "risky")
    jane = await add("Jane", "Doe", "jane.doe@example.com", "invalid")
    assert await smtp_check.other_formats(state, "Jane", "Doe", "jane.doe@example.com") == ("", "invalid")  # jdoe@ could be John's
    amy = await add("Amy", "Lin", "amy.lin@example.com", "invalid")
    assert await smtp_check.other_formats(state, "Amy", "Lin", "amy.lin@example.com") == ("amy@example.com", "verified")
    assert (await state.get_email_pattern("example.com"))["pattern"] == "{f}"
    assert (await seen(state, jane))[1] == (await seen(state, amy))[1] == "invalid"


async def test_drafts_follow_unless_one_is_approved(people):
    state, add = people
    jane = await add("Jane", "Doe", "jane.doe@example.com", "invalid", status="queued")
    draft = await state.add_outbox_item(prospect_id=jane, to_email="jane.doe@example.com", subject="hi", body="x", send_at="2026-01-01")
    await state.approve_outbox(draft)
    await smtp_check.recheck(state, None)
    assert (await seen(state, jane))[0] == "jane.doe@example.com"
    async with state._connect() as db:
        await db.execute("UPDATE outbox SET status='pending_review'")
        await db.execute("DELETE FROM email_rechecks")
        await db.commit()
    await smtp_check.recheck(state, None)
    assert (await seen(state, jane))[0] == (await state.get_outbox_item(draft))["to_email"] == "jdoe@example.com"


async def test_later_cycles_keep_to_the_limit_and_skip_the_settled(people, monkeypatch):
    state, add = people
    zed = await add("Zed", "Orr", "zed.orr@example.com")
    await smtp_check.recheck(state, None)
    assert (await seen(state, zed))[1] == "invalid"
    asked = []
    real = smtp_check.probe

    async def probe(emails, mx_host):
        asked.append(emails)
        return await real(emails, mx_host)
    monkeypatch.setattr(smtp_check, "probe", probe)
    await smtp_check.recheck(state, None)
    assert asked == []
    monkeypatch.setattr(engine_options, "get", lambda name: 1 if name == "email_recheck_per_cycle" else 3 if name == "reoon_formats_per_person" else True)
    await add("Bo", "Ray", "bo.ray@example.com")
    await add("Kit", "Orr", "kit.orr@example.com")
    await smtp_check.recheck(state, None)
    assert len({e[0] for e in asked if "." in e[0].split("@")[0]}) == 1


async def test_a_new_person_gets_the_other_formats_too(people):
    state, _ = people
    found = await email_finder.find_email("Jane", "Doe", "example.com", state=state)
    assert (found.email, found.status) == ("jdoe@example.com", "verified")
    found = await email_finder.find_email("Jane", "Doe", "example.com", state=state, other_people=[("Jim", "Doe")])
    assert found.status != "verified"


async def test_reoon_tries_formats_when_the_server_wont_talk(people, monkeypatch):
    state, add = people
    env = SimpleNamespace(reoon_api_key="k", zerobounce_api_key="")
    asked = []

    async def silent_server(emails, mx_host):
        return {}

    async def reoon(email, key):
        asked.append(email)
        return {"status": "safe" if email == "jdoe@example.com" else "invalid", "catch_all": False}
    monkeypatch.setattr(smtp_check, "probe", silent_server)
    monkeypatch.setattr(email_finder, "verify_reoon", reoon)
    jane = await add("Jane", "Doe", "jane.doe@example.com")
    zed = await add("Zed", "Orr", "zed.orr@other.example")
    # Both were tried a moment ago without an answer: a new full pass takes them anyway.
    async with state._connect() as db:
        await db.execute("CREATE TABLE IF NOT EXISTS email_rechecks (prospect_id TEXT PRIMARY KEY, result TEXT, checked_at REAL)")
        await db.executemany("INSERT INTO email_rechecks VALUES (?, 'guess', ?)", [(jane, time.time() - 60), (zed, time.time() - 60)])
        await db.commit()
    await smtp_check.recheck(state, env)
    assert await seen(state, jane) == ("jdoe@example.com", "verified") and await seen(state, zed) == ("zed.orr@other.example", "invalid")
    assert len([e for e in asked if e.endswith("other.example")]) == 4  # the address, then three formats
    asked.clear()
    await smtp_check.recheck(state, env)
    assert asked == []


async def test_running_out_of_credits_leaves_it_open(people, monkeypatch):
    state, _ = people

    async def nothing(*a):
        return None

    async def silent_server(emails, mx_host):
        return {}
    monkeypatch.setattr(smtp_check, "probe", silent_server)
    monkeypatch.setattr(email_finder, "verify_reoon", nothing)
    env = SimpleNamespace(reoon_api_key="k")
    assert await smtp_check.other_formats(state, "Jane", "Doe", "jane.doe@example.com", env=env) == ("", "guess")
