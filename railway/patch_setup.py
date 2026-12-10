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
        return ("Setup needs your company name. Fill it in on Your company (Set up, then Your company), "
                "then press Start again.")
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
print("patched")
