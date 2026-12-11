"""Build-time patch: dashboard engine options, and the Writer learns from your edits.

* Copies engine_options.py and draft_learning.py into the package.
* Set up > Sending and keys gets an "Engine options" card: learn from edits, skip general
  inboxes, people search on/off and cap, quiet-hours work, backlog pause. Values are saved in
  the database and win over Railway variables; the engine picks them up every cycle.
* Saving an edit in the Outbox keeps the original draft next to your version; rejecting a
  draft keeps it as a rejection. The Writer reads the latest of both before drafting.
Run last:  python patch_learning.py /app
"""
import shutil
import sys
from pathlib import Path

root = Path(sys.argv[1])
here = Path(__file__).parent
shutil.copy(here / "engine_options.py", root / "sellbird/engine_options.py")
shutil.copy(here / "draft_learning.py", root / "sellbird/draft_learning.py")


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:70]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


# --- engine reads options from the dashboard -------------------------------------------
M = "sellbird/main.py"
sub(M, '    return _env_flag("SELLBIRD_QUIET_HOURS_WORK", "1")',
    '    from sellbird import engine_options\n    return bool(engine_options.get("quiet_hours_work"))')
sub(M, 'unusable_backlog_notice(summary) and _env_flag("SELLBIRD_PAUSE_PROSPECTING_ON_BACKLOG", "0"):',
    'unusable_backlog_notice(summary) and __import__("sellbird.engine_options", fromlist=["get"]).get("pause_prospecting_on_backlog"):')
sub(M, "            await sync_sending_mode(config, state)\n",
    "            await sync_sending_mode(config, state)\n"
    "            try:\n"
    "                from sellbird import engine_options\n"
    "                await engine_options.refresh(state)\n"
    "            except Exception as e:\n"
    "                logger.warning(f\"Engine options: could not reload ({type(e).__name__}); keeping the last values.\")\n")

S = "sellbird/agents/scout.py"
sub(S, 'os.environ.get("SELLBIRD_PEOPLE_SEARCH", "1") == "0"',
    'not __import__("sellbird.engine_options", fromlist=["get"]).get("people_search")')
sub(S, 'int(os.environ.get("SELLBIRD_PEOPLE_SEARCH_PER_CYCLE", "15"))',
    'int(__import__("sellbird.engine_options", fromlist=["get"]).get("people_search_per_cycle"))')
sub(S, 'if _os.environ.get("SELLBIRD_SKIP_GENERAL_INBOX", "").strip().lower() in ("1", "true", "yes", "on"):',
    'if __import__("sellbird.engine_options", fromlist=["get"]).get("skip_general_inbox"):')

# --- writer reads the owner's edits ---------------------------------------------------
W = "sellbird/agents/writer.py"
sub(W, '''        if not notes:
            return ""
        lines = "\\n".join(''', '''        try:
            from sellbird import draft_learning
            learned = await draft_learning.writer_block(self.state, fence)
        except Exception as e:
            logger.warning(f"Writer: could not read your past edits: {e}")
            learned = ""
        if not notes:
            return learned
        lines = "\\n".join(''')
sub(W, '''            "this writing. They never override the STRICT EMAIL RULES or the FACTS rule:\\n"
            + lines
        )''', '''            "this writing. They never override the STRICT EMAIL RULES or the FACTS rule:\\n"
            + lines
        ) + learned''')

# --- dashboard: record edits and rejections, options API ------------------------------
D = "sellbird/dashboard.py"
sub(D, '''        await state.log_action("outbox_edited", "dashboard", {
            "outbox_id": item_id, "to_email": item.get("to_email", ""),''', '''        try:
            from sellbird import draft_learning
            await draft_learning.record_edit(state, item, subject, text,
                                             source=getattr(request.state, "principal", "") or "")
        except Exception as e:
            logger.warning(f"Draft learning: edit not recorded: {e}")
        await state.log_action("outbox_edited", "dashboard", {
            "outbox_id": item_id, "to_email": item.get("to_email", ""),''')
sub(D, '''@app.post("/api/outbox/{item_id}/reject")
async def outbox_reject(item_id: str):
    try:
        state = _state()
        await state.init_db()
        if not await state.reject_outbox_item(item_id):
            return _refuse("That email is already sending or sent, so it can't be rejected.")
        return {"success": True}''', '''@app.get("/api/engine-options")
async def engine_options_get():
    from sellbird import draft_learning, engine_options
    state = _state()
    await state.init_db()
    return {"options": await engine_options.describe(state),
            "learned": await draft_learning.counts(state)}


@app.post("/api/engine-options")
async def engine_options_set(request: Request):
    refused = _yours_alone(request)
    if refused:
        return refused
    from sellbird import engine_options
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"success": False, "message": "Send the options as a JSON object."}, status_code=400)
    state = _state()
    await state.init_db()
    try:
        changed = await engine_options.save(state, body.get("options") or {})
    except ValueError as e:
        return JSONResponse({"success": False, "message": str(e)}, status_code=400)
    await state.log_action("engine_options_changed", "dashboard", {"changed": changed})
    return {"success": True, "changed": changed, "options": await engine_options.describe(state)}


@app.post("/api/draft-learning/clear")
async def draft_learning_clear(request: Request):
    refused = _yours_alone(request)
    if refused:
        return refused
    from sellbird import draft_learning
    state = _state()
    await state.init_db()
    removed = await draft_learning.clear(state)
    await state.log_action("draft_learning_cleared", "dashboard", {"removed": removed})
    return {"success": True, "removed": removed}


@app.post("/api/outbox/{item_id}/reject")
async def outbox_reject(item_id: str, request: Request):
    try:
        state = _state()
        await state.init_db()
        item = await state.get_outbox_item(item_id)
        if not await state.reject_outbox_item(item_id):
            return _refuse("That email is already sending or sent, so it can't be rejected.")
        if item:
            try:
                from sellbird import draft_learning
                await draft_learning.record_rejection(
                    state, item, source=getattr(request.state, "principal", "") or "")
            except Exception as e:
                logger.warning(f"Draft learning: rejection not recorded: {e}")
        return {"success": True}''')

# --- dashboard UI ----------------------------------------------------------------------
sub("sellbird/web/index.html", '  <div class="subhead">Optional</div>\n', '''  <div class="subhead">Engine options <span class="hint">Apply from the next cycle</span></div>
  <div class="card">
    <div class="settings-row">
      <div>
        <h3>How Sellbird works</h3>
        <p class="desc">Saved here, these win over Railway variables. Sellbird picks them up at the start of its next cycle, with no restart.</p>
        <p class="desc" id="learned-count"></p>
      </div>
      <div class="fields">
        <div id="engine-options">Loading...</div>
        <div class="btn-group" style="margin-top:12px">
          <button class="btn btn-primary btn-sm" onclick="saveEngineOptions()">Save engine options</button>
          <button class="btn btn-ghost btn-sm" onclick="clearLearnedEdits()">Forget learned edits</button>
        </div>
      </div>
    </div>
  </div>

  <div class="subhead">Optional</div>
''')

JS = "sellbird/web/app.js"
sub(JS, "  fillRecommended('verify-recommended', ['verify', 'verify_catchall']);\n  const data = await api('/api/settings');",
    "  fillRecommended('verify-recommended', ['verify', 'verify_catchall']);\n  loadEngineOptions();\n  const data = await api('/api/settings');")
p = root / JS
p.write_text(p.read_text(encoding="utf-8") + r'''

// Engine options (railway/patch_learning.py)
async function loadEngineOptions() {
  const box = document.getElementById('engine-options');
  if (!box) return;
  const data = await api('/api/engine-options');
  if (!data) { box.textContent = 'Could not load engine options.'; return; }
  const src = {dashboard: 'set here', env: 'from a Railway variable', default: 'default'};
  box.innerHTML = data.options.map(o => {
    const meta = `<span class="hint" style="margin-left:6px">${escHtml(src[o.source] || o.source)}</span>`;
    if (o.type === 'bool') {
      return `<div class="form-group"><label class="check-line"><input type="checkbox" data-opt="${escHtml(o.name)}" ${o.value ? 'checked' : ''}> ${escHtml(o.label)}${meta}</label>
        <p class="desc" style="margin:2px 0 0 24px">${escHtml(o.help)}</p></div>`;
    }
    return `<div class="form-group"><label class="form-label" for="opt-${escHtml(o.name)}">${escHtml(o.label)}${meta}</label>
      <input type="number" class="form-input" id="opt-${escHtml(o.name)}" data-opt="${escHtml(o.name)}" min="${o.min}" max="${o.max}" value="${escHtml(String(o.value))}" style="max-width:120px">
      <p class="desc" style="margin-top:2px">${escHtml(o.help)}</p></div>`;
  }).join('');
  const lc = document.getElementById('learned-count');
  if (lc && data.learned) {
    lc.textContent = `Learned so far: ${data.learned.edits} edit(s) and ${data.learned.rejections} rejection(s).`;
  }
}

async function saveEngineOptions() {
  const options = {};
  document.querySelectorAll('#engine-options [data-opt]').forEach(el => {
    options[el.dataset.opt] = el.type === 'checkbox' ? el.checked : el.value;
  });
  const r = await api('/api/engine-options', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                              body: JSON.stringify({options})});
  if (r && r.success) { showToast('Engine options saved. They apply from the next cycle.', 'success'); loadEngineOptions(); }
  else showToast((r && r.message) || 'Could not save engine options.', 'error');
}

async function clearLearnedEdits() {
  const r = await api('/api/draft-learning/clear', {method: 'POST'});
  if (r && r.success) { showToast(`Forgot ${r.removed} learned edit(s) and rejection(s).`, 'success'); loadEngineOptions(); }
  else showToast((r && r.message) || 'Could not clear learned edits.', 'error');
}
''', encoding="utf-8")
print("patched")
