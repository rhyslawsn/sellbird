"""Build-time patch: "Directory pages" as a source on Find businesses.

Adds a free source, Directory pages: you save pages that list the businesses you want (an agent
list, a member directory) and Sellbird reads each one and takes the businesses it links to.
  * the source (railway/pages_source.py, copied into sellbird/collectors/)
  * GET/POST /api/discover/pages to read and save the list (saved in data/discovery_pages.json)
  * a card on Find businesses to edit the list
Companies it finds go through the same junk filter, do-not-contact list and bad-fit rules as any
other source, and Claude's fit check still runs before anyone at them is looked up.
Run after patch_fitgate.py:  python patch_pages.py /app
"""
import shutil
import sys
from pathlib import Path

root = Path(sys.argv[1])


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:60]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


shutil.copy(Path(__file__).with_name("pages_source.py"), root / "sellbird" / "collectors" / "pages_source.py")

# Register the source.
sub("sellbird/collectors/discover.py",
    '\nDEFAULT_PROVIDER = "osm"\n',
    '''
DEFAULT_PROVIDER = "osm"

try:  # Directory pages (railway/pages_source.py); the module adds itself to PROVIDERS
    import sellbird.collectors.pages_source  # noqa: F401
except Exception:  # never let an extra source take the menu down
    logger.exception("Directory pages source unavailable")
''')

# Its queries are the saved pages, not the ICP.
sub("sellbird/dashboard.py",
    '''def _discovery_queries(body: dict, config):
    from sellbird.collectors.discover import build_queries, preset_problem
''',
    '''def _discovery_queries(body: dict, config):
    from sellbird.collectors.discover import build_queries, preset_problem

    if str(body.get("provider") or "") == "pages":
        from sellbird.collectors.pages_source import saved_queries
        queries = saved_queries(DB_PATH.parent, limit=int(body.get("limit") or 100))
        if not queries:
            raise ValueError("Add at least one directory page first (Directory pages, below the sources).")
        return queries
''')

sub("sellbird/dashboard.py",
    '@app.post("/api/discover/estimate")',
    '''@app.get("/api/discover/pages")
async def get_discovery_pages():
    from sellbird.collectors.pages_source import load_pages
    return {"pages": load_pages(DB_PATH.parent)}


@app.post("/api/discover/pages")
async def save_discovery_pages(request: Request):
    """Replace the saved directory pages."""
    from sellbird.collectors.pages_source import clean_pages, save_pages
    try:
        body = await request.json()
    except Exception:
        body = {}
    pages, problems = clean_pages((body or {}).get("pages"))
    if problems:
        return JSONResponse({"success": False, "message": "Not saved: " + "; ".join(problems[:3])},
                            status_code=400)
    save_pages(DB_PATH.parent, pages)
    return {"success": True, "pages": pages}


@app.post("/api/discover/estimate")''')

# The card.
sub("sellbird/web/index.html",
    '  <div id="discover-providers"></div>\n',
    '''  <div id="discover-providers"></div>
  <div class="subhead">Directory pages</div>
  <div class="card">
    <p class="muted" style="font-size:13px;margin-top:0">Pages that list the businesses you want: an agent list, a member directory, an exhibitor page. One per line, with a note after a | if you like. Pick <b>Directory pages</b> as the source above to read them. Pages that need a login, or that build their list with JavaScript, come back empty.</p>
    <textarea class="form-input" id="disc-pages" rows="5" placeholder="https://example.com/members | Wine agencies"></textarea>
    <div class="offer-actions"><button class="btn btn-primary btn-sm" onclick="saveDiscoveryPages()">Save pages</button></div>
  </div>
''')

sub("sellbird/web/app.js",
    "async function loadDiscoverProviders() {\n  fillRecommended('discover-recommended', ['businesses', 'people']);",
    '''let _pagesLoaded = false;
async function loadDiscoveryPages() {
  if (_pagesLoaded) return;
  const d = await api('/api/discover/pages');
  const box = document.getElementById('disc-pages');
  if (!d || !d.pages || !box) return;
  box.value = d.pages.map(p => p.url + (p.note ? ' | ' + p.note : '')).join('\\n');
  _pagesLoaded = true;
}

async function saveDiscoveryPages() {
  const lines = document.getElementById('disc-pages').value.split('\\n').map(s => s.trim()).filter(Boolean);
  const pages = lines.map(l => {
    const i = l.indexOf('|');
    return i < 0 ? {url: l, note: ''} : {url: l.slice(0, i).trim(), note: l.slice(i + 1).trim()};
  });
  const d = await api('/api/discover/pages', {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({pages}),
  });
  if (d && d.success) {
    showToast('Saved ' + d.pages.length + ' page' + (d.pages.length === 1 ? '' : 's') +
              '. Pick Directory pages as the source to read them.', 'success');
  } else {
    showToast((d && d.message) || 'Could not save.', 'error');
  }
}

async function loadDiscoverProviders() {
  loadDiscoveryPages();
  fillRecommended('discover-recommended', ['businesses', 'people']);''')
print("patched")
