"""Build-time patch: MARKETING_CHANNELS signal (what marketing a business shows on its homepage).

* New signal in the catalog (proposed; you confirm it in the Signals tab).
* The profile stage reads it from the homepage it already holds; companies profiled before it
  existed are read a few dozen per cycle once it is confirmed.
* Engine options choose which groups to look for: email, social links, paid and partners.
Run after patch_learning.py:  python patch_marketing.py /app
"""
import shutil
import sys
from pathlib import Path

root = Path(sys.argv[1])
shutil.copy(Path(__file__).parent / "marketing.py", root / "sellbird/collectors/marketing.py")


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:70]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


sub("sellbird/signals.py", '''    {
        "code": "TECH_STACK",''', '''    {
        "code": "MARKETING_CHANNELS",
        "label": "Marketing channels",
        "description": "What marketing the homepage shows: an email tool or newsletter signup, the social profiles it links to, and other ad pixels or affiliate and referral tools. It says what is on the page, not how active they are, and a channel not found is not claimed as absent. Choose which groups to look for under Engine options.",
        "category": "profile",
        "value_type": "text",
        "collector": "profile",
        "cost_note": "free (homepage HTML)",
        "confidence_floor": 0.0,
    },
    {
        "code": "TECH_STACK",''')

sub("sellbird/collectors/profile.py",
    '        add("RUNNING_META_ADS", num=1 if self._any(home, META_PIXEL) else 0)\n',
    '''        add("RUNNING_META_ADS", num=1 if self._any(home, META_PIXEL) else 0)
        if self.wants("MARKETING_CHANNELS"):
            from sellbird.collectors import marketing
            found = marketing.detect(home)
            if found:
                add("MARKETING_CHANNELS", text=found, conf=0.9)
            await marketing.mark_checked(self.state, company_id)
''')

sub("sellbird/pipeline.py", '''    pending = await state.companies_needing_profile(limit=limit,
                                                    stale_days=stale_days)
    if not pending:
        return 0, 0, ""
''', '''    try:
        from sellbird.collectors import marketing
        await marketing.backfill(state)
    except Exception as e:
        logger.warning("marketing: backfill skipped (%s)", type(e).__name__)

    pending = await state.companies_needing_profile(limit=limit,
                                                    stale_days=stale_days)
    if not pending:
        return 0, 0, ""
''')


# --- dashboard: a signal's "Settings" button jumps to its options ------------------------
sub("sellbird/web/app.js", "function sigRow(sig) {\n", """// Signals that have options under Settings, and which options.
const SIGNAL_SETTINGS = {
  MARKETING_CHANNELS: ['marketing_email', 'marketing_social', 'marketing_paid'],
};
function goSignalSettings(code) {
  const names = SIGNAL_SETTINGS[code] || [];
  goFix('settings', 'optrow-' + names[0]);
  setTimeout(() => names.forEach(n => {
    const el = document.getElementById('optrow-' + n);
    if (el) { el.classList.add('opt-flash'); setTimeout(() => el.classList.remove('opt-flash'), 2500); }
  }), 400);
}

function sigRow(sig) {
""")
sub("sellbird/web/app.js", """    '<div class="sig-decide">' + decide + '</div>' +""",
    """    '<div class="sig-decide">' + decide +
      (SIGNAL_SETTINGS[sig.code] ? '<button class="btn btn-ghost btn-sm" onclick="goSignalSettings(' + jsq(sig.code) +
        ')">Settings</button>' : '') + '</div>' +""")
sub("sellbird/web/app.js", """      return `<div class="form-group"><label class="check-line"><input type="checkbox" data-opt=""",
    """      return `<div class="form-group" id="optrow-${escHtml(o.name)}"><label class="check-line"><input type="checkbox" data-opt=""")
sub("sellbird/web/app.js", """    return `<div class="form-group"><label class="form-label" for="opt-${escHtml(o.name)}">""",
    """    return `<div class="form-group" id="optrow-${escHtml(o.name)}"><label class="form-label" for="opt-${escHtml(o.name)}">""")
css = root / "sellbird/web/app.css"
css.write_text(css.read_text(encoding="utf-8") + "\n.opt-flash{background:rgba(250,204,21,.18);outline:2px solid rgba(250,204,21,.6);border-radius:8px;transition:background .4s}\n", encoding="utf-8")
print("patched")
