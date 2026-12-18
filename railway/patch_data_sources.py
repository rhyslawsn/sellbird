"""Build-time patch: Set up, Data sources. One page for everything Sellbird reads from.

* Your site (MCP) and past clients, from Brand research on Campaigns.
* Event calendars (Google Sheets and CSVs), from Event campaigns on Campaigns.
* Directory pages, from Find businesses.
* What Sellbird learned from training, from Your company (shown only once there is some).
Campaigns and Find businesses keep the results and settings, with a link here. Only the screens
move: the routes and what is saved stay as they were.
Run after patch_brand_research.py:  python patch_data_sources.py /app
"""
import re
import sys
from pathlib import Path

root = Path(sys.argv[1])


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:70]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


H, A = "sellbird/web/index.html", "sellbird/web/app.js"

# Directory pages: lift the card off Find businesses, as it is.
html = (root / H).read_text(encoding="utf-8")
found = re.findall(r'  <div class="subhead">Directory pages</div>\n(  <div class="card">.*?\n  </div>\n)', html, re.S)
if len(found) != 1 or 'id="disc-pages"' not in found[0]:
    sys.exit("patch failed: could not find the Directory pages card")
pages = found[0].replace('  <div class="card">', '  <div class="card" id="ds-pages">\n    <h3>Directory pages</h3>', 1)
pages = pages.replace("as the source above to read them", "on Find businesses to read them")
html = html.replace('  <div class="subhead">Directory pages</div>\n' + found[0],
                    '  <p class="desc">Directory pages are saved in <a href="#datasources" '
                    'onclick="dsOpen(\'ds-pages\');return false">Data sources</a>. Pick <b>Directory pages</b> '
                    'above to read them.</p>\n')
(root / H).write_text(html, encoding="utf-8")

sub(H, "<!-- Set up: everything built and connected -->\n", """<!-- Data sources: everything Sellbird reads from (railway/patch_data_sources.py) -->
<div id="datasources" class="section">
  <div class="section-head">
    <div>
      <h1 tabindex="-1">Data sources</h1>
      <p>Everything Sellbird reads from to find companies and write to them.</p>
    </div>
  </div>
  <div class="card" id="ds-site">
    <h3>Your site</h3>
    <p class="desc">Your pages, how much interest they get, and mockups of a brand's product on them. Brand research uses this before every first email.</p>
    <div id="ds-site-body">Loading...</div>
  </div>
  <div class="card" id="ds-clients">
    <h3>Past clients</h3>
    <div id="ds-clients-body">Loading...</div>
  </div>
  <div class="card" id="ds-events">
    <h3>Event calendars</h3>
    <p class="desc">Sheets of upcoming campaigns and events. Sellbird re-reads them every day; what it does with each event is on <a href="#campaigns" onclick="goTab('campaigns');return false">Campaigns</a>.</p>
    <div id="ds-events-body">Loading...</div>
  </div>
""" + pages + """  <div class="card" id="ds-learned" hidden>
    <h3>Product knowledge</h3>
    <div id="ds-learned-body"></div>
  </div>
</div>

<!-- Set up: everything built and connected -->
""")

sub(A, "  neveremail:    {place: 'setup', parent: 'setup'},\n",
    "  neveremail:    {place: 'setup', parent: 'setup'},\n  datasources:   {place: 'setup', parent: 'setup'},\n")
sub(A, "    case 'neveremail': loadNeverEmail(); break;\n",
    "    case 'neveremail': loadNeverEmail(); break;\n    case 'datasources': loadDataSources(); break;\n")
sub(A, "['su-finding', 'Finding people'], ", "['su-data', 'Data sources'], ['su-finding', 'Finding people'], ")
sub(A, "    sec('su-finding', 'Finding people', ", "    sec('su-data', 'Data sources', dsRows()) +\n    sec('su-finding', 'Finding people', ")
sub(A, "  watchSetupIndex();\n  if (!_report)", "  watchSetupIndex();\n  dsTags();\n  if (!_report)")
sub(A, "  loadDiscoveryPages();\n  fillRecommended(", "  fillRecommended(")

# What it learned from training: from Your company to Data sources.
js = (root / A).read_text(encoding="utf-8")
learned = re.findall(r"\n\n  \$\{data\.knowledge \|\| data\.competitors \? `<section.*?</section>` : ''\}`;", js, re.S)
if len(learned) != 1:
    sys.exit("patch failed: could not find the learned section on Your company")
js = js.replace(learned[0], "`;")
js += r"""

// ── Data sources (railway/patch_data_sources.py) ──
var _dsTarget = '';
const DS_ROWS = [
  ['ds-site', 'discover', 'Your site', 'Your pages, their demand and mockups, used before every first email'],
  ['ds-clients', 'company', 'Past clients', 'Who you have worked with, so an email can name one like them'],
  ['ds-events', 'campaigns', 'Event calendars', 'Sheets of upcoming campaigns and events'],
  ['ds-pages', 'discover', 'Directory pages', 'Member lists and directories Sellbird finds businesses on'],
];
function dsRows() {
  return '<div class="w">' + DS_ROWS.map(([id, ic, title, text]) => '<div class="row rowlink">' +
    '<span class="who" aria-hidden="true">' + icon(SETUP_ICONS[ic] || 'settings') + '</span>' +
    '<div class="grow"><p class="t"><a class="rowmain" href="#datasources" onclick="dsOpen(' + jsq(id) + ');return false">' + title +
    '</a></p><p class="s">' + text + '</p></div><span class="tag" data-dstag="' + id + '" hidden></span>' + icon('chevron', 'chev') + '</div>').join('') + '</div>';
}
async function dsTags() {
  const [br, ev, pg] = await Promise.all([api('/api/brand-research'), api('/api/event-campaigns'), api('/api/discover/pages')]);
  const set = (id, text, tone) => {
    const el = document.querySelector('[data-dstag="' + id + '"]');
    if (el) { el.textContent = text; el.className = 'tag ' + (tone || ''); el.hidden = false; }
  };
  if (br) {
    set('ds-site', br.problem ? 'Problem' : ((br.reach || {}).metrics || []).some(m => m.was) ? 'Numbers fell' : br.connected ? 'Connected' : 'Not connected', br.connected && !br.problem && !((br.reach || {}).metrics || []).some(m => m.was) ? 'good' : 'wait');
    const n = br.clients ? br.clients.split('\n').length : 0;
    set('ds-clients', br.clients_proposed ? 'To check' : n ? n + ' saved' : 'None yet', br.clients_proposed ? 'wait' : n ? 'good' : '');
  }
  if (ev) {
    const n = (ev.sources || []).length, bad = (ev.sources || []).some(s => s.error);
    set('ds-events', bad ? 'Problem' : n ? n + ' connected' : 'None yet', bad ? 'wait' : n ? 'good' : '');
  }
  if (pg && pg.pages) set('ds-pages', pg.pages.length ? pg.pages.length + ' saved' : 'None yet', pg.pages.length ? 'good' : '');
}
// Open Data sources at one card.
function dsOpen(id) { _dsTarget = id; showTab('datasources', {focus: false}); }
async function loadDataSources() {
  await Promise.all([loadBrandResearch(), loadEventCampaigns(), loadDiscoveryPages(), dsLearned()]);
  const el = _dsTarget && document.getElementById(_dsTarget);
  _dsTarget = '';
  if (!el || currentTab !== 'datasources') return;
  el.scrollIntoView({block: 'start'});
  const h = el.querySelector('h3');
  if (h) { h.setAttribute('tabindex', '-1'); h.focus({preventScroll: true}); }
}
async function dsLearned() {
  const d = await api('/api/company');
  const card = document.getElementById('ds-learned');
  card.hidden = !d || !(d.knowledge || d.competitors);
  if (card.hidden) return;
  document.getElementById('ds-learned-body').innerHTML =
    '<p class="desc">What Sellbird learned from your site in training. Retrain with <code>sellbird train &lt;url&gt;</code></p>' +
    (d.knowledge ? '<details class="company-learned"><summary>Product knowledge</summary><pre>' + escHtml(d.knowledge) + '</pre></details>' : '') +
    (d.competitors ? '<details class="company-learned"><summary>Competitors</summary><pre>' + escHtml(d.competitors) + '</pre></details>' : '');
}
"""
(root / A).write_text(js, encoding="utf-8")
css = root / "sellbird/web/app.css"
css.write_text(css.read_text(encoding="utf-8") + """
#datasources>.card{margin-bottom:16px;scroll-margin-top:72px}
#datasources>.card>h3:focus{outline:none}
#ds-site-body .br-row,#ds-clients-body .br-row{margin-top:10px}
#ds-site-body .form-label:not(:first-child){margin-top:10px}
""", encoding="utf-8")
sub("sellbird/mcp_cards.py", '"setup": "setup", "set up": "setup",',
    '"setup": "setup", "set up": "setup", "datasources": "datasources", "data sources": "datasources",')
print("patched")
