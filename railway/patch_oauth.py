"""Build-time patch: OAuth both ways (railway/site_auth.py, railway/remote_mcp.py).

* Your site: Data sources signs in with OAuth (the Connect button is in patch_brand_research.py).
* Remote agents: a card on Your agent to switch /mcp on, approve a request and disconnect.
Run after patch_data_sources.py:  python patch_oauth.py /app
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


shutil.copy(Path(__file__).with_name("site_auth.py"), root / "sellbird/site_auth.py")

# Routes. Not on the agent's allowlist, so its token is refused; changes are the owner's alone.
sub("sellbird/dashboard.py", '@app.get("/api/event-campaigns")\n', '''@app.get("/api/remote-agents")
async def remote_agents_get():
    from sellbird import remote_mcp
    if remote_mcp.access is None:
        return {"available": False, "enabled": False, "url": "", "pending": [], "connected": []}
    return remote_mcp.access.overview()


@app.post("/api/remote-agents")
async def remote_agents_action(request: Request):
    refused = _yours_alone(request)
    if refused:
        return refused
    from sellbird import remote_mcp
    access = remote_mcp.access
    if access is None or not access.public:
        return _refuse("Remote agents work on a hosted Sellbird with a public https address.")
    body = await _ev_body(request)
    action, ident = body.get("action"), str(body.get("id", ""))
    state = _state()
    await state.init_db()
    if action in ("enable", "disable"):
        access.set_enabled(action == "enable")
        message = "Remote agents are on." if action == "enable" else "Remote agents are off."
    elif action in ("approve", "deny"):
        if not access.decide(ident, action == "approve"):
            return _refuse("That request expired. Start again from your agent.")
        message = "Approved. Its page moves on by itself." if action == "approve" else "Refused."
    elif action == "disconnect":
        access.disconnect(ident)
        message = "Disconnected."
    else:
        return _refuse("Unknown action.", 400)
    await state.log_action("remote_agents_changed", "user", {"action": action})
    return {"success": True, "message": message}


@app.get("/api/event-campaigns")
''')

sub("sellbird/web/index.html", '  <div id="agent-body"></div>\n',
    '  <div id="agent-body"></div>\n  <div class="card" id="remote-agents" hidden></div>\n')
A = "sellbird/web/app.js"
sub(A, "case 'agent': loadAgent(); break;", "case 'agent': loadAgent(); loadRemoteAgents(); break;")
sub(A, "async function loadAgent() {", r"""var _raTimer = null, _raDrawn = '';
async function loadRemoteAgents() {
  clearTimeout(_raTimer);
  const el = document.getElementById('remote-agents');
  if (!el) return;
  const d = await api('/api/remote-agents');
  if (!d || d.error || !d.available) { el.hidden = true; return; }
  const row = (title, sub, buttons) => '<div class="row"><div class="grow"><p class="t">' + title + '</p>' +
    (sub ? '<p class="s">' + sub + '</p>' : '') + '</div>' + buttons + '</div>';
  const btn = (label, action, id, kind) => ' <button class="btn btn-' + kind + ' btn-sm" onclick="raAct(' + jsq(action) + ',' + jsq(id) + ')">' + label + '</button>';
  const html = '<h3>Remote agents</h3><p class="desc">Agents that are not on this computer, such as Claude or ChatGPT on the web. ' +
    'Each signs in and waits for your approval here. They get the same limits as your local agent.</p>' +
    (d.enabled
      ? row('Address to give your agent', '<span class="mono">' + escHtml(d.url) + '</span>', btn('Turn off', 'disable', '', 'ghost')) +
        d.pending.map(p => row(escHtml(p.name) + ' wants to connect', 'Returns to ' + escHtml(p.host) +
          '. Approve only if you just started this and its page shows <b class="mono">' + escHtml(p.code) + '</b>.',
          btn('Approve', 'approve', p.id, 'primary') + btn('Refuse', 'deny', p.id, 'ghost'))).join('') +
        d.connected.map(c => row(escHtml(c.name), 'Connected through ' + escHtml(c.host),
          btn('Disconnect', 'disconnect', c.id, 'secondary'))).join('')
      : row('Off', 'No agent can reach Sellbird from outside.', btn('Turn on', 'enable', '', 'primary')));
  el.hidden = false;
  if (html !== _raDrawn || !el.innerHTML) el.innerHTML = _raDrawn = html;
  if (d.enabled && currentTab === 'agent') _raTimer = setTimeout(loadRemoteAgents, 4000);
}
async function raAct(action, id) {
  const r = await api('/api/remote-agents', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({action, id})});
  showToast((r && r.message) || 'That did not work.', r && r.success ? 'success' : 'error');
  loadRemoteAgents();
}

async function loadAgent() {""")
print("patched")
