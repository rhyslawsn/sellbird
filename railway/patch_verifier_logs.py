"""Build-time patch: say why an email verifier gave no answer.

Upstream, a verifier that returns an HTTP error (bad key, out of credits, rate limit) is
silently treated as "no answer" and the address stays 'guess'. This logs each distinct
failure once per run, at WARNING, with the provider, HTTP status and a short reason from the
provider (never the key). Run after patch_alwayson.py:  python patch_verifier_logs.py /app
"""
import sys
from pathlib import Path

root = Path(sys.argv[1])
P = root / "sellbird/integrations/email_finder.py"
s = P.read_text(encoding="utf-8")


def sub(old, new):
    global s
    if s.count(old) != 1:
        sys.exit(f"patch failed: expected 1 match, got {s.count(old)} for {old[:70]!r}")
    s = s.replace(old, new)


sub("logger = logging.getLogger(\"sellbird.email_finder\")\n",
    '''logger = logging.getLogger("sellbird.email_finder")

_SEEN_VERIFIER_PROBLEMS: set = set()


def _verifier_problem(provider: str, detail: str, api_key: str = "") -> None:
    """Log one distinct verifier failure once per run, never the key."""
    detail = (detail or "").replace("\\n", " ")[:160]
    if api_key:
        detail = detail.replace(api_key, "***")
    if (provider, detail) in _SEEN_VERIFIER_PROBLEMS:
        return
    _SEEN_VERIFIER_PROBLEMS.add((provider, detail))
    logger.warning(f"Email verifier {provider} gave no answer: {detail}. "
                   "Addresses stay 'guess' until this is fixed.")
''')

sub('''        logger.debug(f"Reoon request failed for {email}: {_redact(e, api_key)}")
        return None
    if resp.status_code != 200:
        return None
''', '''        logger.debug(f"Reoon request failed for {email}: {_redact(e, api_key)}")
        _verifier_problem("Reoon", f"request failed: {type(e).__name__}", api_key)
        return None
    if resp.status_code != 200:
        _verifier_problem("Reoon", f"HTTP {resp.status_code} {resp.text[:120]}", api_key)
        return None
''')
sub('''    status = str(data.get("status") or "").lower()
    if status == "role_account":''', '''    status = str(data.get("status") or "").lower()
    if status in ("", "error"):
        _verifier_problem("Reoon", f"status {status or 'empty'}: {data.get('reason') or data.get('message') or ''}", api_key)
    if status == "role_account":''')

sub('''        logger.debug(f"ZeroBounce request failed for {email}: {_redact(e, api_key)}")
        return None
    if resp.status_code != 200:
        return None
''', '''        logger.debug(f"ZeroBounce request failed for {email}: {_redact(e, api_key)}")
        _verifier_problem("ZeroBounce", f"request failed: {type(e).__name__}", api_key)
        return None
    if resp.status_code != 200:
        _verifier_problem("ZeroBounce", f"HTTP {resp.status_code} {resp.text[:120]}", api_key)
        return None
''')

sub('''        logger.debug(f"Hunter verify failed for {email}: {_redact(e, api_key)}")
        return None
    if resp.status_code != 200:
        return None
''', '''        logger.debug(f"Hunter verify failed for {email}: {_redact(e, api_key)}")
        _verifier_problem("Hunter", f"request failed: {type(e).__name__}", api_key)
        return None
    if resp.status_code != 200:
        _verifier_problem("Hunter", f"HTTP {resp.status_code} {resp.text[:120]}", api_key)
        return None
''')

sub('''    hunter_key = _hunter_api_key()

    catch_all_seen = False
''', '''    hunter_key = _hunter_api_key()
    if not (reoon_key or zerobounce_key or hunter_key):
        _verifier_problem("(none)", "no REOON_API_KEY, ZEROBOUNCE_API_KEY or HUNTER_API_KEY reached the engine process; "
                          "only the SMTP check ran")

    catch_all_seen = False
''')
P.write_text(s, encoding="utf-8")
print("patched")
