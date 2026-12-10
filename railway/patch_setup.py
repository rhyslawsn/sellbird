"""Build-time patch: the dashboard's Start Sellbird button does setup first.

`sellbird setup` is an interactive terminal wizard, which a button can't answer. On a hosted
deploy its work is already done elsewhere (keys are Railway variables, the company page is the
config), so Start now does the non-interactive part: create .env if it's missing, check the
company name is filled in, then start the engine. If the company name is still the template's,
it says so instead of telling you to open a terminal. Run after patch_remote.py:
python patch_setup.py /app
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


sub("sellbird/dashboard.py",
    '@app.post("/api/sellbird/start")\nasync def start_sellbird():',
    '''def _setup_from_saved() -> str:
    """The non-interactive part of `sellbird setup`, from what is already saved.
    Returns "" when setup is complete, else one plain line on what is missing."""
    env_file = PROJECT_ROOT / ".env"
    try:
        if not env_file.exists():
            env_file.write_text("# Created by Start Sellbird. Keys set as hosting variables stay there.\\n",
                                encoding="utf-8")
            try:
                env_file.chmod(0o600)
            except OSError:
                pass
    except OSError as e:
        return f"Setup couldn't create the .env file: {e}"
    try:
        cfg = yaml.safe_load(read_user_text(_resolve_config_file())) or {}
    except Exception as e:
        return f"Setup couldn't read the config: {e}"
    company = str((cfg.get("persona") or {}).get("company", "") if isinstance(cfg, dict) else "").strip()
    if company in ("Your Company", ""):
        # The Your company page couldn't set persona.company (now it can). Take it from the
        # SELLBIRD_COMPANY variable when one is set, and save it into the config.
        named = os.environ.get("SELLBIRD_COMPANY", "").strip()
        if not named:
            return ("Setup needs your company name. Fill it in on Your company (Set up, then Your company), "
                    "then press Start again.")
        try:
            from sellbird.offer import save_company
            save_company(_offer_config_file(), "persona", {"company": named})
        except Exception as e:
            return f"Setup couldn't save the company name: {e}"
    return ""


@app.post("/api/sellbird/start")
async def start_sellbird():''')

sub("sellbird/dashboard.py",
    '''    from sellbird.main import _needs_setup
    if _needs_setup():
        return {"success": False,
                "message": "Sellbird isn't set up yet. Run `sellbird setup` in a terminal first."}
''',
    '''    from sellbird.main import _needs_setup
    did_setup = False
    if _needs_setup():
        problem = _setup_from_saved()
        if problem or _needs_setup():
            return {"success": False,
                    "message": problem or "Setup didn't finish. Check Your company and Sending and keys."}
        did_setup = True
''')

sub("sellbird/dashboard.py",
    '    return {"success": True, "pid": _sellbird_process.pid}\n\n\n@app.post("/api/sellbird/stop")',
    '    return {"success": True, "pid": _sellbird_process.pid, "setup": did_setup}\n\n\n@app.post("/api/sellbird/stop")')

sub("sellbird/web/app.js",
    "if (data && data.success) showToast('Sellbird started.', 'success');",
    "if (data && data.success) showToast(data.setup ? 'Setup finished. Sellbird started.' : 'Sellbird started.', 'success');")

# The engine subprocess runs with cwd = the home folder (on Railway a volume, not /app), and the
# package is run from its source folder, not pip-installed, so `python -m sellbird` can't import
# it from there. Put the code folder on PYTHONPATH for the child.
sub("sellbird/dashboard.py",
    '''    try:
        log_handle = open(LOG_FILE, "a", encoding="utf-8")''',
    '''    _code_dir = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = _code_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    try:
        log_handle = open(LOG_FILE, "a", encoding="utf-8")''')

# Your company page: let the company name be edited (it drives who the writer says it writes for).
sub("sellbird/offer.py",
    '"persona": {"name": str, "role": str, "tone": str},',
    '"persona": {"name": str, "role": str, "company": str, "tone": str, "email": str},')
sub("sellbird/web/app.js",
    """      <div class="form-group"><label class="form-label" for="co-s-role">Role</label>
        <input class="form-input" id="co-s-role" value="${ce(s.role)}"></div>
    </div>""",
    """      <div class="form-group"><label class="form-label" for="co-s-role">Role</label>
        <input class="form-input" id="co-s-role" value="${ce(s.role)}"></div>
    </div>
    <div class="form-group"><label class="form-label" for="co-s-company">Company <span class="hint">who the emails are written for</span></label>
      <input class="form-input" id="co-s-company" value="${ce(s.company)}"></div>
    <div class="form-group"><label class="form-label" for="co-s-email">Sending address <span class="hint">the From address; its domain is the one Email records checks</span></label>
      <input class="form-input" id="co-s-email" type="email" value="${ce(s.email)}"></div>""")
sub("sellbird/web/app.js",
    "fields = {name: v('co-s-name'), role: v('co-s-role'), tone: v('co-s-tone')};",
    "fields = {name: v('co-s-name'), role: v('co-s-role'), company: v('co-s-company'), email: v('co-s-email'), tone: v('co-s-tone')};")
# Start the engine by itself when the dashboard boots (a redeploy or restart kills the child
# process). Off with SELLBIRD_AUTOSTART=0. Does nothing until setup is complete.
sub("sellbird/dashboard.py",
    '''    from sellbird import dashboard_instance
    dashboard_instance.write(DB_PATH.parent, host=bind, port=port, instance=INSTANCE_ID)
    try:
        uvicorn.run(''',
    '''    from sellbird import dashboard_instance
    dashboard_instance.write(DB_PATH.parent, host=bind, port=port, instance=INSTANCE_ID)
    if os.environ.get("SELLBIRD_AUTOSTART", "1") != "0":
        import threading

        def _autostart():
            import asyncio
            import time
            time.sleep(10)  # let the server come up first
            try:
                result = asyncio.run(start_sellbird())
                logger.info("Autostart: %s", result)
            except Exception as e:
                logger.warning("Autostart failed: %s", e)

        threading.Thread(target=_autostart, daemon=True, name="sellbird-autostart").start()
    try:
        uvicorn.run(''')

# Resend signs with the selector "resend", which isn't in the common list, so the Email records
# page reported "No DKIM key" for a domain Resend had verified.
sub("sellbird/deliverability.py",
    '"protonmail", "protonmail2", "mandrill", "smtp", "sig1", "everlytickey1",',
    '"protonmail", "protonmail2", "mandrill", "smtp", "sig1", "everlytickey1", "resend",')

print("patched")
