"""Build-time patch: option to skip general inboxes (info@, hello@, office@...).

SELLBIRD_SKIP_GENERAL_INBOX=1 stops Scout from falling back to a company's published general
address when its site names nobody. Named people only. Off by default.
Run after patch_verifier_logs.py:  python patch_skip_inbox.py /app
"""
import sys
from pathlib import Path

p = Path(sys.argv[1]) / "sellbird/agents/scout.py"
s = p.read_text(encoding="utf-8")
old = '''        email = await self._find_inbox_address(domain)
        if not email:
            return None
        try:
            status = await verify_published_address(email, env=self.env)'''
new = '''        import os as _os
        if _os.environ.get("SELLBIRD_SKIP_GENERAL_INBOX", "").strip().lower() in ("1", "true", "yes", "on"):
            return None
        email = await self._find_inbox_address(domain)
        if not email:
            return None
        try:
            status = await verify_published_address(email, env=self.env)'''
if s.count(old) != 1:
    sys.exit(f"patch failed: got {s.count(old)} matches")
p.write_text(s.replace(old, new), encoding="utf-8")
print("patched")
