"""Build-time patch: the Finish-setting-up card tells the truth for this deployment.

* Email step: the provider can be set in the volume .env (dashboard-saved), not only in the
  process environment, so a Resend setup no longer shows the Gmail step.
* Product step: done when the product (What you sell) is filled in, or a trained
  product_knowledge.md exists.
* Warmup step: the key field and "I use another service" show while the step is still ahead,
  not only once it becomes the next step.
Run after patch_marketing.py:  python patch_setupcard.py /app
"""
import sys
from pathlib import Path

root = Path(sys.argv[1])


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:70]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


sub("sellbird/dashboard.py", '''    if os.environ.get("SELLBIRD_EMAIL_PROVIDER", "").strip():
        return os.environ["SELLBIRD_EMAIL_PROVIDER"].strip().lower()
''', '''    if os.environ.get("SELLBIRD_EMAIL_PROVIDER", "").strip():
        return os.environ["SELLBIRD_EMAIL_PROVIDER"].strip().lower()
    try:
        saved = (_read_env_file().get("SELLBIRD_EMAIL_PROVIDER", "") or "").strip().lower()
        if saved:
            return saved
    except Exception:
        pass
''')

sub("sellbird/dashboard.py", '''    product_trained = (PROJECT_ROOT / "skills" / "product_knowledge.md").exists()
''', '''    product_trained = (PROJECT_ROOT / "skills" / "product_knowledge.md").exists()
    if not product_trained:
        try:
            _prod = (yaml.safe_load(read_user_text(_resolve_config_file())) or {}).get("product") or {}
            _desc = str(_prod.get("description", "") or "").strip()
            product_trained = bool(_desc) and not _desc.startswith("Describe what your product") \\
                and str(_prod.get("name", "") or "").strip() not in ("", "Your Product")
        except Exception:
            pass
''')

sub("sellbird/web/app.js",
    "const why = state === 'next' || (c.id === 'signals' && !c.done);",
    "const why = state === 'next' || (c.id === 'signals' && !c.done) || (c.id === 'warmup_service' && !c.done);")
sub("sellbird/web/app.js",
    "(state === 'todo' && c.id !== 'signals' && c.fix ?",
    "(state === 'todo' && c.id !== 'signals' && c.id !== 'warmup_service' && c.fix ?")
print("patched")
