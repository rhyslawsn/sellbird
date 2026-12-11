"""Build-time patch: dashboard engine options, and lessons learned from your draft edits.

* Copies engine_options.py and draft_learning.py into the package.
* Set up > Sending and keys gets an "Engine options" card (saved values win over Railway
  variables; the engine reloads them every cycle) and a "What Sellbird has learned" card.
* Saving an Outbox edit or rejecting a draft is recorded with its context. Each cycle the engine
  turns new records into short lessons; a lesson applies once enough edits confirm it
  (lesson_confirmations, default 2; 0 = only when you approve it). The Writer gets the lessons
  that fit the email's step, industry and recipient, plus up to two of your edits behind them.
* Read-only MCP tool learned_lessons.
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

sub(M, "            # 6a. Texts (sellbird.texting)",
    "            # 6a0. Lessons from the owner's draft edits (sellbird.draft_learning).\n"
    "            if not brain.paused_reason:\n"
    "                try:\n"
    "                    from sellbird import draft_learning\n"
    "                    learned = await asyncio.wait_for(draft_learning.distill(brain, state), timeout=300)\n"
    "                    if learned.get(\"read\") or learned.get(\"activated\"):\n"
    "                        logger.info(f\"Draft learning: {learned}\")\n"
    "                except Exception as e:\n"
    "                    logger.warning(f\"Draft learning: this cycle's pass failed: {type(e).__name__}\")\n\n"
    "            # 6a. Texts (sellbird.texting)")

# --- writer reads the owner's edits ---------------------------------------------------
W = "sellbird/agents/writer.py"
sub(W, "    async def _feedback_block(self, prospect_ids: list[str]) -> str:",
    "    async def _feedback_block(self, prospect_ids: list[str], context_prospects=None) -> str:")
sub(W, "        prompt += await self._feedback_block([])\n",
    "        prompt += await self._feedback_block([], context_prospects=prospects)\n")
sub(W, '''        if not notes:
            return ""
        lines = "\\n".join(''', '''        learned = ""
        try:
            from sellbird import draft_learning
            step, ps = None, list(context_prospects or [])
            if not ps and prospect_ids:
                one = await self.state.get_prospect(prospect_ids[0])
                ps, step = ([one] if one else []), 1  # one person's first email
            inds = {(getattr(p, "industry", "") or "").strip().lower() for p in ps}
            recs = {"inbox" if getattr(p, "is_company_inbox", False) else "person" for p in ps}
            learned = await draft_learning.writer_block(
                self.state, fence, step=step,
                industry=inds.pop() if len(inds) == 1 else "",
                recipient=recs.pop() if len(recs) == 1 else "")
        except Exception as e:
            logger.warning(f"Writer: could not read learned lessons: {e}")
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


@app.get("/api/draft-learning")
async def draft_learning_get():
    from sellbird import draft_learning, engine_options
    state = _state()
    await state.init_db()
    await engine_options.refresh(state)
    return {"lessons": await draft_learning.lessons(state),
            "stats": await draft_learning.stats(state)}


@app.post("/api/draft-learning/lesson/{lesson_id}")
async def draft_learning_lesson(lesson_id: int, request: Request):
    refused = _yours_alone(request)
    if refused:
        return refused
    from sellbird import draft_learning
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    state = _state()
    await state.init_db()
    try:
        row = await draft_learning.update_lesson(state, lesson_id, str(body.get("action") or ""),
                                                 str(body.get("text") or ""))
    except ValueError as e:
        return JSONResponse({"success": False, "message": str(e)}, status_code=400)
    if row is None:
        return JSONResponse({"success": False, "message": "No such lesson."}, status_code=404)
    await state.log_action("lesson_changed", "dashboard", {"lesson": lesson_id, "action": body.get("action")})
    return {"success": True, "lesson": row}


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

  <div class="subhead">What Sellbird has learned <span class="hint">From your Outbox edits and rejections</span></div>
  <div class="card">
    <div class="settings-row" style="align-items:center">
      <div>
        <h3>Learn from your edits and rejections</h3>
        <p class="desc">Sellbird turns your Outbox edits and rejections into short lessons, and the Writer follows the confirmed ones.</p>
      </div>
      <label class="sb-switch" title="Learn from your edits and rejections" style="justify-self:end;margin-left:auto">
        <input type="checkbox" id="learn-toggle" onchange="toggleLearning(this.checked)">
        <span class="sb-slider"></span>
      </label>
    </div>
    <div id="lessons-body">
      <div class="form-group" style="margin-top:12px">
        <label class="form-label" for="lesson-confirmations">Edits needed before a lesson applies</label>
        <div class="with-btn" style="max-width:260px">
          <input type="number" class="form-input" id="lesson-confirmations" min="0" max="10">
          <button class="btn btn-secondary btn-sm" onclick="saveLessonConfirmations()">Save</button>
        </div>
        <p class="desc" style="margin-top:2px">A lesson starts applying once this many separate edits or rejections show it. 0 = never on its own: approve each lesson yourself.</p>
      </div>
      <div id="lessons-stats" class="desc" style="margin:10px 0"></div>
      <div id="lessons-list">Loading...</div>
    </div>
    <p class="desc" id="lessons-off" style="display:none;margin-top:8px">Off. Your edits and rejections are still recorded, but the Writer ignores what it learned until you turn this back on.</p>
  </div>

  <div class="subhead">Optional</div>
''')

JS = "sellbird/web/app.js"
sub(JS, "  fillRecommended('verify-recommended', ['verify', 'verify_catchall']);\n  const data = await api('/api/settings');",
    "  fillRecommended('verify-recommended', ['verify', 'verify_catchall']);\n  loadEngineOptions();\n  loadLessons();\n  const data = await api('/api/settings');")
p = root / JS
p.write_text(p.read_text(encoding="utf-8") + r'''

// Engine options (railway/patch_learning.py)
async function loadEngineOptions() {
  const box = document.getElementById('engine-options');
  if (!box) return;
  const data = await api('/api/engine-options');
  if (!data) { box.textContent = 'Could not load engine options.'; return; }
  const src = {dashboard: 'set here', env: 'from a Railway variable', default: 'default'};
  const inLessons = ['learn_from_edits', 'lesson_confirmations'];
  box.innerHTML = data.options.filter(o => !inLessons.includes(o.name)).map(o => {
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
  if (r && r.success) { showToast('Engine options saved. They apply from the next cycle.', 'success'); loadEngineOptions(); loadLessons(); }
  else showToast((r && r.message) || 'Could not save engine options.', 'error');
}

async function loadLessons() {
  const box = document.getElementById('lessons-list');
  if (!box) return;
  const [data, opts] = await Promise.all([api('/api/draft-learning'), api('/api/engine-options')]);
  if (!data) { box.textContent = 'Could not load lessons.'; return; }
  const opt = n => ((opts && opts.options) || []).find(o => o.name === n) || {};
  const on = opt('learn_from_edits').value !== false;
  document.getElementById('learn-toggle').checked = on;
  document.getElementById('lessons-body').style.display = on ? '' : 'none';
  document.getElementById('lessons-off').style.display = on ? 'none' : '';
  const conf = document.getElementById('lesson-confirmations');
  if (conf && document.activeElement !== conf) conf.value = opt('lesson_confirmations').value ?? 2;
  const st = data.stats || {};
  const need = st.threshold;
  const weeks = (st.weeks || []).slice(-6).map(w =>
    `${escHtml(w.week)}: ${Math.round(w.avg_change * 100)}% changed (${w.drafts} draft${w.drafts === 1 ? '' : 's'})`).join(' · ');
  document.getElementById('lessons-stats').innerHTML =
    `${st.edits || 0} edit(s) and ${st.rejections || 0} rejection(s) recorded. ` +
    (need > 0 ? `A lesson applies once ${need} separate edit(s) show it, or when you approve it.`
              : 'Lessons apply only when you approve them.') +
    (weeks ? `<br>How much you change reviewed drafts, by week (should fall): ${weeks}` : '');
  const order = {pinned: 0, active: 1, waiting: 2, replaced: 3, dismissed: 4};
  const label = {pinned: 'Always applies', active: 'Applies', waiting: 'Waiting', replaced: 'Replaced', dismissed: 'Removed'};
  const rows = (data.lessons || [])
    .sort((a, b) => (order[a.status] - order[b.status]) || (b.evidence - a.evidence));
  if (!rows.length) { box.innerHTML = '<p class="desc">Nothing yet. Edit or reject a draft in the Outbox and Sellbird will learn from it within a cycle.</p>'; return; }
  box.innerHTML = rows.map(l => {
    const scope = [l.step ? `email ${l.step} only` : '', l.industry ? escHtml(l.industry) + ' only' : '',
                   l.recipient ? (l.recipient === 'inbox' ? 'general inboxes only' : 'named people only') : '']
                  .filter(Boolean).join(', ');
    const seen = l.status === 'waiting' && need > 0 ? `seen in ${l.evidence} of ${need} edits` : `seen in ${l.evidence} edit(s)`;
    const btn = (a, t) => `<button class="btn btn-ghost btn-sm" onclick="lessonAction(${l.id}, '${a}')">${t}</button>`;
    const acts = l.status === 'waiting' ? btn('approve', 'Approve') + btn('dismiss', 'Remove')
      : l.status === 'active' ? btn('pin', 'Always apply') + btn('dismiss', 'Remove')
      : l.status === 'pinned' ? btn('unpin', 'Unpin') + btn('dismiss', 'Remove')
      : btn('restore', 'Restore');
    const dim = (l.status === 'dismissed' || l.status === 'replaced') ? ' style="opacity:.55"' : '';
    return `<div class="settings-row"${dim}><div style="flex:1">
        <input class="form-input" id="lesson-text-${l.id}" value="${escHtml(l.text)}" onchange="lessonAction(${l.id}, 'edit')">
        <p class="desc" style="margin-top:4px"><span class="email-tag ${l.status === 'waiting' ? 'guess' : (l.status === 'active' || l.status === 'pinned') ? 'verified' : ''}" style="margin:0">${label[l.status] || l.status}</span>
        ${escHtml(seen)}${scope ? ' · ' + scope : ''}</p></div>
      <div class="btn-group" style="align-self:center">${acts}</div></div>`;
  }).join('');
}

async function lessonAction(id, action) {
  const payload = {action};
  if (action === 'edit') payload.text = (document.getElementById('lesson-text-' + id) || {}).value || '';
  const r = await api('/api/draft-learning/lesson/' + id, {method: 'POST', headers: {'Content-Type': 'application/json'},
                                                           body: JSON.stringify(payload)});
  if (r && r.success) { if (action !== 'edit') loadLessons(); else showToast('Lesson saved.', 'success'); }
  else showToast((r && r.message) || 'Could not change that lesson.', 'error');
}

async function saveOptions(options) {
  return api('/api/engine-options', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                     body: JSON.stringify({options})});
}

async function toggleLearning(on) {
  const r = await saveOptions({learn_from_edits: on});
  if (r && r.success) showToast(on ? 'Learning from your edits is on.' : 'Learning from your edits is off.', 'success');
  else showToast((r && r.message) || 'Could not change that.', 'error');
  loadLessons();
}

async function saveLessonConfirmations() {
  const r = await saveOptions({lesson_confirmations: document.getElementById('lesson-confirmations').value});
  if (r && r.success) showToast('Saved. It applies from the next cycle.', 'success');
  else showToast((r && r.message) || 'Could not save that.', 'error');
  loadLessons();
}

async function clearLearnedEdits() {
  const r = await api('/api/draft-learning/clear', {method: 'POST'});
  if (r && r.success) { showToast(`Forgot ${r.removed} recorded edit(s) and lesson(s). Pinned lessons stay.`, 'success'); loadEngineOptions(); loadLessons(); }
  else showToast((r && r.message) || 'Could not clear learned edits.', 'error');
}
''', encoding="utf-8")
sub("sellbird/agent_policy.py",
    '    ("GET", r"/api/today"),\n',
    '    ("GET", r"/api/today"),\n    ("GET", r"/api/draft-learning"),\n')
sub("sellbird/mcp_server.py",
    '    @server.tool()\n    async def setup_status(',
    '''    @server.tool()
    async def learned_lessons() -> dict:
        """What Sellbird has learned from the owner's Outbox edits and rejections: each lesson
        with its status (waiting, active, pinned, dismissed, replaced), how many edits show it and
        its scope, plus how much the owner changes reviewed drafts week by week. Read-only:
        approving, pinning or removing lessons is the owner's, in the dashboard."""
        return await read("/api/draft-learning")

    @server.tool()
    async def setup_status(''')
css = root / "sellbird/web/app.css"
css.write_text(css.read_text(encoding="utf-8") + """
/* railway/patch_learning.py: on/off switch */
.sb-switch { position: relative; display: inline-block; width: 40px; height: 22px; flex: none; cursor: pointer; }
.sb-switch input { opacity: 0; width: 0; height: 0; position: absolute; }
.sb-slider { position: absolute; inset: 0; border-radius: 999px; background: #5b616b; transition: background .15s; }
.sb-slider::before { content: ""; position: absolute; width: 16px; height: 16px; left: 3px; top: 3px; border-radius: 50%;
  background: #f4f5f7; transition: transform .15s; box-shadow: 0 1px 2px rgba(0,0,0,.3); }
.sb-switch input:checked + .sb-slider { background: var(--accent); }
.sb-switch input:checked + .sb-slider::before { transform: translateX(18px); }
.sb-switch input:focus-visible + .sb-slider { outline: 2px solid var(--accent); outline-offset: 2px; }
""", encoding="utf-8")
print("patched")
