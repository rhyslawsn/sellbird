"""Ask a company's own mail server whether an address exists, and re-check old guesses.

The check connects to the domain's mail server on port 25, names a made-up address and then
the real one, and hangs up without sending anything. An address counts as verified only when
the server turns the made-up one away and accepts the real one. A server that accepts both is
catch-all ("risky"). A refusal of the prober itself (blocklist, policy) means "don't know".
"""
from __future__ import annotations

import logging
import os
import re
import time
import uuid

import aiosmtplib

from sellbird import engine_options

logger = logging.getLogger("sellbird.smtp_check")

PORT = 25
TIMEOUT = 10
MAX_UNREACHABLE = 5
BACKOFF = 3600
AGAIN_AFTER = 7 * 86400
_unreachable = 0
_paused_until = 0.0

_NO_MAILBOX = re.compile(r"\b5\.1\.(1|10)\b|user unknown|no such user|does not exist", re.I)
_ABOUT_US = re.compile(r"\b5\.7\.\d+\b|spamhaus|blocklist|blacklist|blocked|banned|reputation", re.I)


async def _reply(smtp, command: str) -> tuple[int, str]:
    response = await smtp.execute_command(*command.encode().split(b" ", 1))
    return response.code, response.message


async def check(email: str, mx_host: str) -> str | None:
    """"verified", "invalid", "risky" (catch-all), or None when the server won't say."""
    global _unreachable, _paused_until
    if not engine_options.get("email_ping") or time.monotonic() < _paused_until:
        return None
    domain = email.rpartition("@")[2]
    sender = os.environ.get("SELLBIRD_FROM_EMAIL", "").strip().strip("<>")
    sender = sender if re.fullmatch(r"[^@\s<>]+@[^@\s<>]+", sender) else ""
    if not re.fullmatch(r"[^@\s<>]+@[^@\s<>]+", email):
        return None
    smtp = aiosmtplib.SMTP(hostname=mx_host, port=PORT, timeout=TIMEOUT, start_tls=False,
                           local_hostname=sender.rpartition("@")[2] or None)
    try:
        await smtp.connect()
    except Exception as e:
        logger.debug(f"Mail server {mx_host} unreachable: {e}")
        _unreachable += 1
        if _unreachable >= MAX_UNREACHABLE:
            _unreachable, _paused_until = 0, time.monotonic() + BACKOFF
            logger.warning(f"Mail server check: {MAX_UNREACHABLE} servers in a row didn't answer "
                           "on port 25; pausing it for an hour.")
        return None
    _unreachable = 0
    try:
        await smtp.ehlo()
        if (await _reply(smtp, f"MAIL FROM:<{sender}>"))[0] != 250:
            return None
        fake_code, fake_text = await _reply(smtp, f"RCPT TO:<no-{uuid.uuid4().hex[:12]}@{domain}>")
        code, text = await _reply(smtp, f"RCPT TO:<{email}>")
        if fake_code in (250, 251):
            return "risky" if code in (250, 251) else None
        if fake_code < 500 or _ABOUT_US.search(fake_text):
            return None
        if code in (250, 251):
            return "verified"
        if code >= 500 and _NO_MAILBOX.search(text) and not _ABOUT_US.search(text):
            return "invalid"
        return None
    except Exception as e:
        logger.debug(f"Mail server check failed for {domain}: {e}")
        return None
    finally:
        try:
            await smtp.quit()
        except Exception:
            pass


async def recheck(state, env) -> int:
    """Check some of the people whose address is still a guess. Returns how many were settled."""
    from sellbird.integrations import email_finder

    limit = int(engine_options.get("email_recheck_per_cycle"))
    if limit <= 0:
        return 0
    done_at = float(await state.get_setting("email_recheck_done_at", "0") or 0)
    if time.time() - done_at < AGAIN_AFTER:
        return 0
    cursor = await state.get_setting("email_recheck_cursor", "")
    async with state._connect() as db:
        rows = await (await db.execute(
            "SELECT id, email, created_at || '|' || id FROM prospects "
            "WHERE email_status = 'guess' AND status = 'new' AND COALESCE(email, '') != '' "
            "AND created_at || '|' || id > ? ORDER BY created_at || '|' || id LIMIT ?",
            (cursor, limit))).fetchall()
    if not rows:
        # Been through them all: start over in a week, for servers that didn't answer.
        await state.set_setting("email_recheck_cursor", "")
        await state.set_setting("email_recheck_done_at", str(time.time()))
        return 0
    tally: dict[str, int] = {}
    for prospect_id, email, position in rows:
        try:
            # No mail server found may be a DNS hiccup, so it never marks anyone invalid.
            if await email_finder.get_mx_host(email.rpartition("@")[2]):
                status = await email_finder.verify_published_address(email, env)
                tally[status] = tally.get(status, 0) + 1
                if status != "guess":
                    await state.update_prospect_email(prospect_id, email, status)
        except Exception as e:
            logger.debug(f"Re-check failed for one address: {e}")
        await state.set_setting("email_recheck_cursor", position)
    logger.info(f"Email re-check: {len(rows)} old guesses, {tally.get('verified', 0)} verified, "
                f"{tally.get('risky', 0)} catch-all, {tally.get('invalid', 0)} invalid, "
                f"{tally.get('guess', 0)} still unknown.")
    return len(rows) - tally.get("guess", 0)
