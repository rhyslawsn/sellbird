"""Opt-in remote access for the Sellbird dashboard (Railway deploy).

Applied to an upstream checkout at build time. Without SELLBIRD_ALLOW_REMOTE=1
the dashboard behaves exactly as upstream (loopback only). With it set, the
dashboard may bind 0.0.0.0 and answers to the hostnames in
SELLBIRD_ALLOWED_HOSTS (comma-separated). The bearer-token requirement is
unchanged.
"""
import sys
from pathlib import Path

root = Path(sys.argv[1])

def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:60]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")

# 1. Host header allowlist
sub("sellbird/dashboard_auth.py",
    "def is_loopback(host: str) -> bool:",
    '''def extra_allowed_hosts() -> set[str]:
    import os
    if os.environ.get("SELLBIRD_ALLOW_REMOTE") != "1":
        return set()
    return {h.strip().lower() for h in os.environ.get("SELLBIRD_ALLOWED_HOSTS", "").split(",") if h.strip()}


def is_loopback(host: str) -> bool:''')
sub("sellbird/dashboard_auth.py",
    "if host is None or not is_loopback(host):",
    "if host is None or not (is_loopback(host) or host in extra_allowed_hosts()):")
# 2. Origin check: allow https for an allowed remote host
sub("sellbird/dashboard_auth.py",
    'origins[0].lower() != f"http://{host_header}"):',
    'origins[0].lower() not in (f"http://{host_header}", f"https://{host_header}" if (parse_host(host_header) in extra_allowed_hosts()) else "")):')
# 3. Bind check
sub("sellbird/dashboard.py",
    "    if not auth.is_loopback(name):\n        raise DashboardSetupError(",
    '    if os.environ.get("SELLBIRD_ALLOW_REMOTE") == "1":\n        return name\n    if not auth.is_loopback(name):\n        raise DashboardSetupError(')
print("patched")
