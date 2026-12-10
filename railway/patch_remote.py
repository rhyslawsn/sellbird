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
# 4. Make schema upgrades re-runnable. A migration is not atomic (ALTER commits,
# user_version is set afterwards), so a restart mid-upgrade leaves the DB stuck
# on "duplicate column name". Skip ALTER ... ADD COLUMN for columns that exist.
sub("sellbird/state.py",
    "                    await db.executescript(script)\n",
    "                    await db.executescript(await _skip_existing_columns(db, script))\n")
p = root / "sellbird/state.py"
p.write_text(p.read_text(encoding="utf-8") + '''

import re as _re

_ALTER_ADD = _re.compile(r"^[ \\t]*ALTER\\s+TABLE\\s+(\\w+)\\s+ADD\\s+COLUMN\\s+(\\w+)[^;]*;[ \\t]*$", _re.I | _re.M)


async def _skip_existing_columns(db, script):
    cols = {}
    out = script
    for m in list(_ALTER_ADD.finditer(script)):
        table, col = m.group(1), m.group(2)
        if table not in cols:
            async with db.execute(f"PRAGMA table_info({table})") as cur:
                cols[table] = {r[1] for r in await cur.fetchall()}
        if col in cols[table]:
            out = out.replace(m.group(0), "-- skipped: column already present")
    return out
''', encoding="utf-8")

# 5. Remote MCP endpoint: same tools and agent limits as `sellbird mcp`, over HTTP at /mcp.
# Needs SELLBIRD_MCP_TOKEN; without it the dashboard runs exactly as before.
import shutil
shutil.copy(Path(__file__).with_name("remote_mcp.py"), root / "sellbird" / "remote_mcp.py")
sub("sellbird/dashboard.py",
    '        uvicorn.run(app, host=bind, port=port, log_level="warning",',
    '        uvicorn.run(__import__("sellbird.remote_mcp", fromlist=["wrap"]).wrap(app, port=port),\n                    host=bind, port=port, log_level="warning",')

# 6. Resend as a mail provider (one API key instead of SMTP + IMAP): railway/resend_mail.py.
shutil.copy(Path(__file__).with_name("resend_mail.py"), root / "sellbird" / "integrations" / "resend_mail.py")
sub("sellbird/integrations/mail_provider.py",
    'NATIVE_PROVIDERS = ("gmail", "smtp", "microsoft")',
    'NATIVE_PROVIDERS = ("gmail", "smtp", "microsoft", "resend")')
sub("sellbird/integrations/mail_provider.py",
    "        return MicrosoftProvider(config, env)\n    return None",
    "        return MicrosoftProvider(config, env)\n"
    '    if provider == "resend":\n'
    "        from sellbird.integrations.resend_mail import ResendProvider\n"
    "        return ResendProvider(config, env)\n    return None")
sub("sellbird/dashboard.py",
    'config.channels.email.provider in ("gmail", "microsoft", "smtp")',
    'config.channels.email.provider in ("gmail", "microsoft", "smtp", "resend")')
sub("sellbird/dashboard.py",
    '    elif provider == "smtp":\n        provider_done = _has("SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD")',
    '    elif provider == "resend":\n'
    '        provider_done = _has("RESEND_API_KEY")\n'
    '        provider_help = "Set RESEND_API_KEY (a full-access Resend API key) as an environment variable."\n'
    '    elif provider == "smtp":\n        provider_done = _has("SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD")')
# Environment overrides, so a host without a shell can pick the provider and From address.
sub("sellbird/dashboard.py",
    '        return ((cfg.get("channels") or {}).get("email") or {}).get("provider", "instantly")',
    '        return (os.environ.get("SELLBIRD_EMAIL_PROVIDER", "").strip().lower()\n'
    '                or ((cfg.get("channels") or {}).get("email") or {}).get("provider", "instantly"))')
sub("sellbird/config.py",
    "        config = SellbirdConfig(**data)\n        config._source_path = str(config_path)",
    '        _prov = os.environ.get("SELLBIRD_EMAIL_PROVIDER", "").strip().lower()\n'
    "        if _prov:\n"
    '            data.setdefault("channels", {}).setdefault("email", {})["provider"] = _prov\n'
    '        _from = os.environ.get("SELLBIRD_FROM_EMAIL", "").strip()\n'
    "        if _from:\n"
    '            data.setdefault("persona", {})["email"] = _from\n'
    "        config = SellbirdConfig(**data)\n        config._source_path = str(config_path)")
