import asyncio

import pytest

from sellbird import smtp_check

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


async def test_recheck_settles_old_guesses_once(tmp_path, monkeypatch):
    from sellbird.integrations import email_finder
    from sellbird.models.prospect import Prospect
    from sellbird.state import StateManager

    state = StateManager(tmp_path / "s.db")
    await state.init_db()
    pid = await state.add_prospect(Prospect(first_name="Jane", last_name="Doe", email="jane@example.com",
                                            email_status="guess", status="new"))

    async def mx(domain):
        return "mx.example.com"

    async def verdict(email, env=None):
        return "verified"

    monkeypatch.setattr(email_finder, "get_mx_host", mx)
    monkeypatch.setattr(email_finder, "verify_published_address", verdict)
    assert await smtp_check.recheck(state, None) == 1
    assert (await state.get_prospect(pid)).email_status == "verified"
    assert await smtp_check.recheck(state, None) == 0
