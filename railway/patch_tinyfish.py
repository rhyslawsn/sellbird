"""Build-time patch: set the TinyFish search key in the dashboard (Set up, Sending and keys).

The key is saved to .env like the other keys there. Scout reads it from that file at each
search, so a saved or changed key works without a restart.
Run after patch_search.py:  python patch_tinyfish.py /app
"""
import sys
from pathlib import Path

root = Path(sys.argv[1])


def sub(path, old, new, count=1):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != count:
        sys.exit(f"patch failed: {path}: expected {count} match(es), got {s.count(old)} for {old[:60]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


D, H, A = "sellbird/dashboard.py", "sellbird/web/index.html", "sellbird/web/app.js"

# The list of keys that may be shown as set, and the list that may be saved.
sub(D, '"REOON_API_KEY", "ZEROBOUNCE_API_KEY", "HUNTER_API_KEY"',
    '"TINYFISH_API_KEY", "REOON_API_KEY", "ZEROBOUNCE_API_KEY", "HUNTER_API_KEY"', count=2)
sub(D, '        "reoon_api_key_set": is_set("REOON_API_KEY"),\n',
    '        "tinyfish_api_key_set": is_set("TINYFISH_API_KEY"),\n'
    '        "reoon_api_key_set": is_set("REOON_API_KEY"),\n')
sub(D, 'for key in ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "M365_CLIENT_ID", "M365_TENANT_ID"):',
    'for key in ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "M365_CLIENT_ID", "M365_TENANT_ID",\n'
    '                        "TINYFISH_API_KEY"):')

sub(H, '  <div class="subhead">Email verification <span class="hint">Strongly recommended</span></div>\n',
    '''  <div class="subhead">Web search</div>
  <div class="card">
    <div class="settings-row">
      <div>
        <h3>TinyFish <span id="tinyfish-status" class="email-tag"></span></h3>
        <p class="desc">Free web search for finding companies (30 searches a minute). <a href="https://agent.tinyfish.ai/api-keys" target="_blank" rel="noopener">Get a key</a>. If a Serper key is set, Serper is tried first.</p>
      </div>
      <div class="fields">
        <div class="form-group"><label class="form-label" for="tinyfish-key">TinyFish API key</label>
          <input type="password" class="form-input" id="tinyfish-key" placeholder="Your TinyFish API key" autocomplete="off"></div>
        <button class="btn btn-primary btn-sm" onclick="saveTinyFish()">Save TinyFish key</button>
      </div>
    </div>
  </div>

  <div class="subhead">Email verification <span class="hint">Strongly recommended</span></div>
''')

sub(A, "function saveVerifiers() {",
    """function saveTinyFish() {
  const key = document.getElementById('tinyfish-key').value.trim();
  if (!key) { showToast('Enter a new key first. The saved one is kept.', 'error'); return; }
  saveEnv({TINYFISH_API_KEY: key}, 'TinyFish key saved.').then(loadSettings);
}

function saveVerifiers() {""")
sub(A, "  savedPh('reoon-key', data.reoon_api_key_set,",
    "  savedPh('tinyfish-key', data.tinyfish_api_key_set, 'Your TinyFish API key');\n"
    "  savedPh('reoon-key', data.reoon_api_key_set,")
sub(A, "  tag('reoon-status', data.reoon_api_key_set, 'set');",
    "  tag('tinyfish-status', data.tinyfish_api_key_set, 'set');\n"
    "  tag('reoon-status', data.reoon_api_key_set, 'set');")

sub("sellbird/agents/scout.py", '        tinyfish_key = getattr(self.env, "tinyfish_api_key", "") or ""\n',
    '''        from dotenv import dotenv_values
        from sellbird.paths import PROJECT_ROOT
        # Read the file each time: a key saved in the dashboard works without a restart.
        tinyfish_key = ((dotenv_values(PROJECT_ROOT / ".env").get("TINYFISH_API_KEY") or "").strip()
                        or getattr(self.env, "tinyfish_api_key", "") or "")
''')
print("patched")
