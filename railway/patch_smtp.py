"""Build-time patch: ask the mail server itself when no verifier gives an answer.

Upstream only pings small self-hosted servers, and only reads an accept. This uses
smtp_check for Google and Microsoft domains too, after the verifier keys, and re-checks
old guesses each cycle. Needs outbound port 25 (Railway: Pro plan).
Run after patch_tinyfish.py:  python patch_smtp.py /app
"""
import shutil
import sys
from pathlib import Path

root = Path(sys.argv[1])
shutil.copy(Path(__file__).with_name("smtp_check.py"), root / "sellbird/smtp_check.py")


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:60]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


F = "sellbird/integrations/email_finder.py"

# Google, Microsoft and gateways: the ping is the last resort.
sub(F, '''            if status is not None:
                return status, catch_all_seen
        return None, catch_all_seen
''', '''            if status is not None:
                return status, catch_all_seen
        status = None if catch_all_seen else await _ping(email)
        return status, catch_all_seen or status == "risky"
''')

# Small servers: the same stricter ping replaces the accept-only one.
p = root / F
s = p.read_text(encoding="utf-8")
start, end = s.index("    smtp = await verify_email_smtp(email)\n"), s.index("    if hunter_key:\n        verdict = await verify_hunter")
s = s[:start] + """    status = await _ping(email)
    if status is not None:
        return status, catch_all_seen or status == "risky"

""" + s[end:]
p.write_text(s, encoding="utf-8")

sub(F, "async def verify_published_address(", '''async def _ping(email: str) -> Optional[str]:
    from sellbird import smtp_check

    mx_host = await get_mx_host(email.rpartition("@")[2])
    return await smtp_check.check(email, mx_host) if mx_host else None


async def verify_published_address(''')

sub("sellbird/main.py", '''                tasks.append(("profile", run_profile_stage(state, limit=25, config=config)))
''', '''                tasks.append(("profile", run_profile_stage(state, limit=25, config=config)))

            from sellbird import smtp_check
            tasks.append(("email_recheck", smtp_check.recheck(state, env)))
''')
# Someone new whose address doesn't exist: try the other usual formats straight away.
sub(F, '''    if status is None:
        # Verification couldn't decide''', '''    if status == "invalid":
        from sellbird import smtp_check
        try:
            other, _ = await smtp_check.other_formats(state, first_name, last_name, candidate, other_people, env)
        except Exception as e:
            logger.debug(f"Other formats failed for {domain}: {e}")
            other = ""
        if other:
            candidate, status = other, "verified"

    if status is None:
        # Verification couldn't decide''')
print("patched")
