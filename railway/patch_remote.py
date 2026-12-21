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
# OAuth only, switched on from the dashboard (Your agent). It also imports site_auth (patch_oauth.py).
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
    '    """Read channels.email.provider from the active config (best-effort)."""\n    try:',
    '    """Read channels.email.provider from the active config (best-effort)."""\n'
    '    if os.environ.get("SELLBIRD_EMAIL_PROVIDER", "").strip():\n'
    '        return os.environ["SELLBIRD_EMAIL_PROVIDER"].strip().lower()\n    try:')
sub("sellbird/config.py",
    "        config = SellbirdConfig(**data)\n        config._source_path = str(config_path)",
    '        _prov = os.environ.get("SELLBIRD_EMAIL_PROVIDER", "").strip().lower()\n'
    "        if _prov:\n"
    '            data.setdefault("channels", {}).setdefault("email", {})["provider"] = _prov\n'
    '        _from = os.environ.get("SELLBIRD_FROM_EMAIL", "").strip()\n'
    "        if _from:\n"
    '            data.setdefault("persona", {})["email"] = _from\n'
    "        config = SellbirdConfig(**data)\n        config._source_path = str(config_path)")

# 7. Resend on the Settings page (Sending and keys): key, From, Reply-To, on/off switch, Test.
# Values land in .env like every other key there, and apply at once (no restart).
_NEW_KEYS = '"RESEND_API_KEY", "RESEND_REPLY_TO", "SELLBIRD_FROM_EMAIL", "SELLBIRD_EMAIL_PROVIDER",\n        '
sub("sellbird/dashboard.py",
    '        "INSTANTLY_API_KEY", "LINKEDIN_EMAIL", "LINKEDIN_PASSWORD",\n        "CLOUDFLARE_ACCOUNT_ID"',
    '        "INSTANTLY_API_KEY", "LINKEDIN_EMAIL", "LINKEDIN_PASSWORD",\n        ' + _NEW_KEYS + '"CLOUDFLARE_ACCOUNT_ID"')
sub("sellbird/dashboard.py",
    '        for key in ["INSTANTLY_API_KEY", "LINKEDIN_EMAIL", "LINKEDIN_PASSWORD",\n                     "CLOUDFLARE_ACCOUNT_ID"',
    '        for key in ["INSTANTLY_API_KEY", "LINKEDIN_EMAIL", "LINKEDIN_PASSWORD",\n                     "RESEND_API_KEY", "RESEND_REPLY_TO", "SELLBIRD_FROM_EMAIL", "SELLBIRD_EMAIL_PROVIDER",\n                     "CLOUDFLARE_ACCOUNT_ID"')
sub("sellbird/dashboard.py",
    '                if len(value) > 4096 or "\\x00" in value:',
    '                if key == "SELLBIRD_EMAIL_PROVIDER" and value.strip().lower() not in ("", "resend"):\n'
    '                    return JSONResponse({"success": False, "message": "Provider can only be switched to or from Resend here."},\n'
    '                                        status_code=400)\n'
    '                if len(value) > 4096 or "\\x00" in value:')
sub("sellbird/dashboard.py",
    '        "reoon_api_key_set": is_set("REOON_API_KEY"),\n        "zerobounce_api_key_set"',
    '        "resend_api_key_set": is_set("RESEND_API_KEY"),\n'
    '        "resend_reply_to": env_vars.get("RESEND_REPLY_TO", ""),\n'
    '        "resend_from_email": env_vars.get("SELLBIRD_FROM_EMAIL", ""),\n'
    '        "resend_active": (env_vars.get("SELLBIRD_EMAIL_PROVIDER", "") or os.getenv("SELLBIRD_EMAIL_PROVIDER", "")).strip().lower() == "resend",\n'
    '        "reoon_api_key_set": is_set("REOON_API_KEY"),\n        "zerobounce_api_key_set"')
sub("sellbird/dashboard.py",
    '@app.post("/api/trulyinbox/connect")',
    '''@app.post("/api/settings/test-resend")
async def test_resend():
    """Check the saved Resend key: can it send, can it read replies, is the From domain verified."""
    from sellbird.config import load_config, load_env
    from sellbird.integrations.resend_mail import ResendProvider
    try:
        config = load_config()
    except Exception as e:
        return {"success": False, "message": f"Config problem: {str(e)[:200]}"}
    ok, detail = await ResendProvider(config, load_env()).test_connection()
    return {"success": ok, "message": detail}


@app.post("/api/trulyinbox/connect")''')

sub("sellbird/web/index.html",
    '    <div class="settings-row">\n      <div>\n        <h3>SMTP + IMAP mailbox</h3>',
    '''    <div class="settings-row">
      <div>
        <h3>Resend <span id="resend-status" class="email-tag"></span></h3>
        <p class="desc">Send and read replies with one Resend API key, no SMTP or IMAP mailbox. Use a full-access key (a sending-only key can't read replies). The From address must be on a domain verified in Resend. For replies, that domain's inbound mail must point at Resend, or set Reply-To to your <code>*.resend.app</code> address.</p>
      </div>
      <div class="fields">
        <div class="form-group"><label class="form-label" for="resend-key">API key</label>
          <div class="with-btn"><input type="password" class="form-input" id="resend-key" placeholder="re_..." autocomplete="off">
            <button class="btn btn-secondary" onclick="toggleVisibility('resend-key')">Show</button></div></div>
        <div class="form-group"><label class="form-label" for="resend-from">From address</label>
          <input type="text" class="form-input" id="resend-from" placeholder="penny@yourdomain.com" autocomplete="off"></div>
        <div class="form-group"><label class="form-label" for="resend-reply">Reply-To <span class="hint">optional</span></label>
          <input type="text" class="form-input" id="resend-reply" placeholder="Same as From" autocomplete="off"></div>
        <label class="check-line"><input type="checkbox" id="resend-active"> Send and read replies with Resend</label>
        <div style="display:flex;gap:8px">
          <button class="btn btn-primary btn-sm" onclick="saveResend()">Save Resend</button>
          <button class="btn btn-secondary btn-sm" onclick="testResend()">Test</button>
        </div>
      </div>
    </div>

    <div class="settings-row">
      <div>
        <h3>SMTP + IMAP mailbox</h3>''')
sub("sellbird/web/index.html", "to gmail, microsoft, smtp or instantly", "to gmail, microsoft, smtp, resend or instantly")

sub("sellbird/web/app.js",
    "  document.getElementById('smtp-host').value = data.smtp_host || '';",
    "  document.getElementById('resend-from').value = data.resend_from_email || '';\n"
    "  document.getElementById('resend-reply').value = data.resend_reply_to || '';\n"
    "  document.getElementById('resend-active').checked = !!data.resend_active;\n"
    "  savedPh('resend-key', data.resend_api_key_set, 're_...');\n"
    "  const rs = document.getElementById('resend-status');\n"
    "  if (rs) {\n"
    "    rs.className = 'email-tag ' + (data.resend_active && data.resend_api_key_set ? 'verified' : (data.resend_api_key_set ? 'risky' : 'guess'));\n"
    "    rs.textContent = data.resend_active && data.resend_api_key_set ? 'in use' : (data.resend_api_key_set ? 'key saved, not in use' : 'not set up');\n"
    "  }\n"
    "  document.getElementById('smtp-host').value = data.smtp_host || '';")
sub("sellbird/web/app.js",
    "function saveMicrosoft() {",
    '''async function saveResend() {
  const from = document.getElementById('resend-from').value.trim();
  const active = document.getElementById('resend-active').checked;
  if (from && !/^[^@\\s<>]+@[^@\\s<>]+\\.[^@\\s<>]+$/.test(from)) { showToast('That From address does not look right.', 'error'); return; }
  if (active && !from) { showToast('Add the From address Penny sends from.', 'error'); return; }
  const payload = {
    SELLBIRD_FROM_EMAIL: from,
    RESEND_REPLY_TO: document.getElementById('resend-reply').value.trim(),
    SELLBIRD_EMAIL_PROVIDER: active ? 'resend' : '',
  };
  const key = document.getElementById('resend-key').value.trim();
  if (key) payload.RESEND_API_KEY = key;
  await saveEnv(payload, active ? 'Resend saved and in use.' : 'Resend saved. Tick the box to use it.');
  loadSettings();
}

async function testResend() {
  const data = await api('/api/settings/test-resend', {method: 'POST'});
  showToast((data && data.message) || 'Could not run the test.', data && data.success ? 'success' : 'error');
}

function saveMicrosoft() {''')
print("patched")
