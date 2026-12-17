"""Build-time patch: the engine reads the same .env the dashboard writes.

The dashboard saves keys to PROJECT_ROOT/.env (the volume), but load_env() only called
load_dotenv() with no path, which searches from the code's own folder. On Railway those
differ, so a key saved in the dashboard showed as set yet never reached the engine and every
address stayed 'guess'. Real environment variables still win (override=False).
Run after patch_skip_inbox.py:  python patch_envfile.py /app
"""
import sys
from pathlib import Path

p = Path(sys.argv[1]) / "sellbird/config.py"
s = p.read_text(encoding="utf-8")
old = '    """Load environment variables from .env file."""\n    load_dotenv()\n'
new = ('    """Load environment variables from .env file."""\n'
       '    try:\n'
       '        from sellbird.paths import PROJECT_ROOT as _root\n'
       '        load_dotenv(_root / ".env")\n'
       '    except Exception:\n'
       '        pass\n'
       '    load_dotenv()\n')
if s.count(old) != 1:
    sys.exit(f"patch failed: got {s.count(old)} matches")
p.write_text(s.replace(old, new), encoding="utf-8")

# The engine read its config before .env was loaded, so "send with Resend", saved in the dashboard
# as SELLBIRD_EMAIL_PROVIDER, never reached it: it ran as Gmail while the dashboard said Resend.
m = Path(sys.argv[1]) / "sellbird/main.py"
s = m.read_text(encoding="utf-8")
old = '    logger.info("Sellbird is online.")\n    logger.info("=" * 60)\n\n    try:\n        config = load_config()\n'
if s.count(old) != 1:
    sys.exit(f"patch failed (main.py): got {s.count(old)} matches")
m.write_text(s.replace(old, old.replace("    try:\n", "    load_env()\n    try:\n")), encoding="utf-8")
print("patched")
