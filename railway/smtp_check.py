"""Ask a company's own mail server whether an address exists, try the other usual formats when it
doesn't, and re-check people whose address isn't settled.

The check connects to the domain's mail server on port 25, names a made-up address and then
the real one, and hangs up without sending anything. An address counts as verified only when
the server turns the made-up one away and accepts the real one. A server that accepts both is
catch-all ("risky"). A refusal of the prober itself (blocklist, policy) means "don't know".
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import uuid
from collections import Counter

import aiosmtplib

from sellbird import engine_options

logger = logging.getLogger("sellbird.smtp_check")

PORT = 25
TIMEOUT = 10
MAX_UNREACHABLE = 12
BACKOFF = 3600
AGAIN_AFTER = 7 * 86400
_unreachable = 0
_paused_until = 0.0
# Why servers gave no answer, for the log. Counts and reply codes only.
silent: Counter = Counter()
# What the last server at each domain said when it wouldn't answer, with addresses taken out.
said: dict[str, str] = {}

# The other formats to try when an address doesn't exist, likeliest first. Never a bare last name:
# at a family business that is often somebody else.
FORMATS = ("{f}.{l}", "{f}", "{fi}{l}", "{f}{l}", "{fi}.{l}", "{f}_{l}")
# Raise this to go through everyone unsettled once more, without the per-cycle limit.
FULL_PASS = "2"
FULL_PASS_SECONDS = 1200
AT_ONCE = 5

_NO_MAILBOX = re.compile(r"\b5\.1\.(1|10)\b|user unknown|no such user|does not exist", re.I)
_ABOUT_US = re.compile(r"\b5\.7\.\d+\b|spamhaus|blocklist|blacklist|blocked|banned|reputation", re.I)


async def _reply(smtp, command: str) -> tuple[int, str]:
    response = await smtp.execute_command(*command.encode().split(b" ", 1))
    return response.code, response.message


def paused() -> bool:
    return not engine_options.get("email_ping") or time.monotonic() < _paused_until


def _reoon_key(env) -> str:
    return getattr(env, "reoon_api_key", "") or ""


def _code(code: int, text: str) -> str:
    more = re.search(r"\b[245]\.\d+\.\d+\b", text or "")
    return f"{code} {more.group()}" if more else str(code)


def _quote(domain: str, code, text: str) -> None:
    words = re.sub(r"[^\s<>@]+@[^\s<>@]+", "(address)", " ".join(str(text or "").split()))
    if len(said) > 2000:
        said.clear()
    said[domain] = f"{code} {words}".strip()[:300]


async def probe(emails: list[str], mx_host: str) -> dict[str, str]:
    """Ask about addresses at one domain, in order, in one connection, stopping at the first that
    exists. {address: "verified" | "invalid" | "risky"}; one the server won't settle is left out."""
    global _unreachable, _paused_until
    emails = [e for e in emails if re.fullmatch(r"[^@\s<>]+@[^@\s<>]+", e)]
    if paused() or not emails:
        return {}
    domain = emails[0].rpartition("@")[2]
    sender = os.environ.get("SELLBIRD_FROM_EMAIL", "").strip().strip("<>")
    sender = sender if re.fullmatch(r"[^@\s<>]+@[^@\s<>]+", sender) else ""
    smtp = aiosmtplib.SMTP(hostname=mx_host, port=PORT, timeout=TIMEOUT, start_tls=False,
                           local_hostname=sender.rpartition("@")[2] or None)
    try:
        await smtp.connect()
    except Exception as e:
        logger.debug(f"Mail server {mx_host} unreachable: {e}")
        silent["no connection"] += 1
        _quote(domain, getattr(e, "code", ""), f"{type(e).__name__}: {e}")
        _unreachable += 1
        if _unreachable >= MAX_UNREACHABLE:
            _unreachable, _paused_until = 0, time.monotonic() + BACKOFF
            logger.warning(f"Mail server check: {MAX_UNREACHABLE} servers in a row didn't answer "
                           "on port 25; pausing it for an hour.")
        return {}
    _unreachable = 0
    said.pop(domain, None)
    found: dict[str, str] = {}
    try:
        await smtp.ehlo()
        code, text = await _reply(smtp, f"MAIL FROM:<{sender}>")
        if code != 250:
            silent[f"refused us: {_code(code, text)}"] += 1
            _quote(domain, code, text)
            return found
        fake_code, fake_text = await _reply(smtp, f"RCPT TO:<no-{uuid.uuid4().hex[:12]}@{domain}>")
        accepts_all = fake_code in (250, 251)
        if not accepts_all and (fake_code < 500 or _ABOUT_US.search(fake_text)):
            silent[f"refused us: {_code(fake_code, fake_text)}"] += 1
            _quote(domain, fake_code, fake_text)
            return found
        for email in emails:
            code, text = await _reply(smtp, f"RCPT TO:<{email}>")
            yes = code in (250, 251)
            if accepts_all:
                if yes:
                    found[email] = "risky"
                return found
            if yes:
                found[email] = "verified"
                return found
            if code >= 500 and _NO_MAILBOX.search(text) and not _ABOUT_US.search(text):
                found[email] = "invalid"
            else:
                silent[f"unclear: {_code(code, text)}"] += 1
                _quote(domain, code, text)
                return found  # it has stopped answering plainly
    except Exception as e:
        silent["dropped the connection"] += 1
        _quote(domain, getattr(e, "code", ""), f"{type(e).__name__}: {e}")
        logger.debug(f"Mail server check failed for {domain}: {e}")
    finally:
        try:
            await smtp.quit()
        except Exception:
            pass
    return found


async def check(email: str, mx_host: str) -> str | None:
    """"verified", "invalid", "risky" (catch-all), or None when the server won't say."""
    return (await probe([email], mx_host)).get(email)


# --- other formats -------------------------------------------------------------------------

async def _colleagues(state, domain: str) -> list[tuple[str, str, str, str]]:
    """(address, first name, last name, status) of everyone recorded at a domain."""
    async with state._connect() as db:
        return [tuple(r) for r in await (await db.execute(
            "SELECT email, COALESCE(first_name,''), COALESCE(last_name,''), COALESCE(email_status,'') FROM prospects "
            "WHERE email LIKE '%@' || ?", (domain,))).fetchall()]


async def other_formats(state, first: str, last: str, tried: str, other_people=None, env=None) -> tuple[str, str]:
    """An address that didn't exist: try the other usual formats. (address, "verified"), or
    ("", "invalid") when none exists, or ("", "guess") when the server stopped answering.

    An address that is, or by its format could be, somebody else's we know of there is never tried."""
    from sellbird.integrations import email_finder as ef

    domain = tried.rpartition("@")[2].lower()
    me = ef._clean_name_part(first), ef._clean_name_part(last)
    if not all(me) or not domain:
        return "", "invalid"
    mx_host = await ef.get_mx_host(domain)
    if not mx_host or (paused() and not _reoon_key(env)):
        return "", "guess"
    known = await _colleagues(state, domain) if state is not None else []
    others = [n for n in [*[(f, l) for _, f, l, _ in known], *(other_people or [])]
              if (ef._clean_name_part(n[0]), ef._clean_name_part(n[1])) != me]
    taken = {e.lower() for e, *_ in known} | {tried.lower()}
    # A colleague's verified address shows this company's format, so that one goes first.
    proven = [ef.infer_pattern_from_email(e, f, l) for e, f, l, s in known if s == "verified"]
    ways: dict[str, str] = {}
    for pattern in dict.fromkeys([p for p in proven if p] + list(FORMATS)):
        email = ef.build_email(pattern, first, last, domain)
        if email and email not in taken and email not in ways and \
                not ef._belongs_to_someone_else(email, pattern, (first, last), domain, others, None):
            ways[email] = pattern
    if not ways:
        return "", "invalid"
    found = await probe(list(ways), mx_host)
    hit = next((e for e, s in found.items() if s == "verified"), "")
    if hit:
        if state is not None:
            await state.save_email_pattern(domain, pattern=ways[hit], source="verified_format", confidence=0.95)
        return hit, "verified"
    if len(found) == len(ways):
        return "", "invalid"
    # The server won't talk to us: Reoon can ask instead, a credit each, for the likeliest few.
    left = [e for e in ways if e not in found][:int(engine_options.get("reoon_formats_per_person"))]
    if not left or not _reoon_key(env):
        return "", "guess"
    for email in left:
        verdict = await ef.verify_reoon(email, _reoon_key(env))
        status = ef._status_from_verdict(verdict) if verdict else None
        silent["Reoon credits on other formats"] += 1
        if status == "verified":
            if state is not None:
                await state.save_email_pattern(domain, pattern=ways[email], source="verified_format", confidence=0.95)
            return email, "verified"
        if status != "invalid":
            return "", "guess"
    return "", "invalid"


# --- everyone who isn't settled ---------------------------------------------------------------

async def _save(state, prospect_id: str, old: str, new: str, status: str) -> bool:
    """Save a verdict. A different address is saved only when nothing went out, or is approved, to
    the old one; drafts waiting for approval follow it."""
    if new != old:
        if await state.is_suppressed(new) or await state.is_suppressed(old):
            return False
        async with state._connect() as db:
            if await (await db.execute("SELECT 1 FROM outbox WHERE prospect_id=? AND status IN ('approved','sending','sent') LIMIT 1",
                                       (prospect_id,))).fetchone():
                return False
    await state.update_prospect_email(prospect_id, new, status)
    if new != old:
        async with state._connect() as db:
            await db.execute("UPDATE outbox SET to_email=? WHERE prospect_id=? AND status='pending_review'", (new, prospect_id))
            await db.commit()
    return True


async def _settle(state, env, row, tally: Counter) -> None:
    from sellbird.integrations import email_finder as ef

    prospect_id, email, was, first, last = row
    result = was
    # No mail server found may be a DNS hiccup, so it never marks anyone invalid.
    if not await ef.get_mx_host(email.rpartition("@")[2]):
        result = "guess"
    else:
        if was == "guess":
            result = await ef.verify_published_address(email, env)
            if result != "guess":
                await _save(state, prospect_id, email, email, result)
        if result == "invalid":
            other, answer = await other_formats(state, first, last, email, env=env)
            if other and await _save(state, prospect_id, email, other, "verified"):
                result = "verified"
                tally["other format"] += 1
            elif answer == "guess":
                result = "guess"  # worth another try later; the address itself stays invalid
        if result == "guess" and paused() and not _reoon_key(env):
            return  # the check switched itself off: nothing was learned about this one
    tally[result] += 1
    async with state._connect() as db:
        await db.execute("INSERT OR REPLACE INTO email_rechecks (prospect_id, result, checked_at) VALUES (?,?,?)",
                         (prospect_id, result, time.time()))
        await db.commit()


async def recheck(state, env) -> int:
    """Check people whose address is a guess or doesn't exist: some each cycle, or everyone, over as
    many cycles as it takes, when a full pass is due. Returns how many now have a verified address."""
    limit = int(engine_options.get("email_recheck_per_cycle"))
    if limit <= 0 or (paused() and not _reoon_key(env)):
        return 0
    async with state._connect() as db:
        await db.execute("CREATE TABLE IF NOT EXISTS email_rechecks (prospect_id TEXT PRIMARY KEY, result TEXT, checked_at REAL)")
        await db.commit()
        full = await state.get_setting("email_full_pass", "") != FULL_PASS
        before = time.time() - AGAIN_AFTER
        if full:  # everyone unsettled when this pass began, however recently they were tried
            name, _, began = (await state.get_setting("email_full_pass_began", "")).partition("|")
            if name != FULL_PASS:
                began = str(time.time())
                await state.set_setting("email_full_pass_began", f"{FULL_PASS}|{began}")
            before = float(began)
        rows = await (await db.execute(
            "SELECT p.id, p.email, p.email_status, COALESCE(p.first_name,''), COALESCE(p.last_name,'') FROM prospects p "
            "LEFT JOIN email_rechecks r ON r.prospect_id = p.id "
            "WHERE p.email_status IN ('guess','invalid') AND p.status IN ('new','queued','no_tip','write_failed') "
            "AND COALESCE(p.email,'') != '' AND (r.prospect_id IS NULL OR (r.result = 'guess' AND r.checked_at < ?)) "
            "ORDER BY r.checked_at IS NOT NULL, p.created_at DESC LIMIT ?",
            (before, -1 if full else limit))).fetchall()
    tally: Counter = Counter()
    silent.clear()
    by_domain: dict[str, list] = {}
    for row in rows:
        by_domain.setdefault(row[1].rpartition("@")[2].lower(), []).append(tuple(row))
    stop_at, gate, left = time.monotonic() + FULL_PASS_SECONDS, asyncio.Semaphore(AT_ONCE), 0

    async def domain_of(people) -> None:
        nonlocal left
        async with gate:  # one conversation at a time with any one company
            for row in people:
                if time.monotonic() > stop_at or (paused() and not _reoon_key(env)):
                    left += 1
                    continue
                try:
                    await _settle(state, env, row, tally)
                except Exception as e:
                    logger.debug(f"Re-check failed for one address: {type(e).__name__}")

    await asyncio.gather(*(domain_of(p) for p in by_domain.values()))
    if full and not left:
        await state.set_setting("email_full_pass", FULL_PASS)
    if rows:
        why = ", ".join(f"{k} ({n})" for k, n in silent.most_common(6))
        logger.info(f"Email re-check{' (everyone)' if full else ''}: {len(rows) - left} checked, {tally['verified']} verified "
                    f"({tally['other format']} in another format), {tally['risky']} catch-all, {tally['invalid']} invalid, "
                    f"{tally['guess']} still unknown{f', {left} left for next cycle' if left else ''}."
                    + (f" Notes: {why}." if why else ""))
    return tally["verified"]
