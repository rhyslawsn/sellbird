"""Build-time patch: event campaigns (railway/event_campaigns.py).

* Engine: each cycle re-reads event sources (daily), fills in blanks with the agent, tags fitting
  new prospects with their best event, and proposes directory pages when nothing fits.
* Writer: tagged prospects get their own "Event: <name>" campaign, first email tied to the event.
* Dashboard: an Event campaigns card on the Campaigns screen (sources, columns, settings, events,
  add a person by hand, save page ideas). A read-only MCP tool, event_campaigns.
Run after patch_people_titles.py:  python patch_event_campaigns.py /app
"""
import shutil
import sys
from pathlib import Path

root = Path(sys.argv[1])
shutil.copy(Path(__file__).parent / "event_campaigns.py", root / "sellbird/event_campaigns.py")


def sub(path, old, new, count=1):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != count:
        sys.exit(f"patch failed: {path}: expected {count} match(es), got {s.count(old)} for {old[:70]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


# --- engine ------------------------------------------------------------------------------
sub("sellbird/main.py", "            # 5. Execute — run independent agents in parallel where possible\n",
    '''            # 4b. Event campaigns (sellbird.event_campaigns): read the event sheet daily and tag
            # fitting new prospects before the Writer groups them.
            if not send_only and not brain.paused_reason:
                try:
                    from sellbird import event_campaigns
                    ev_result = await asyncio.wait_for(event_campaigns.run(brain, state, config, env), timeout=600)
                    if ev_result.get("tagged") or ev_result.get("filled") or ev_result.get("ideas"):
                        logger.info(f"Event campaigns: {ev_result}")
                except Exception as e:
                    logger.warning(f"Event campaigns: this cycle's pass failed: {type(e).__name__}: {e}")

            # 5. Execute — run independent agents in parallel where possible
''')

# --- writer ------------------------------------------------------------------------------
W = "sellbird/agents/writer.py"
sub(W, "        batches = self._group_prospects(prospects_with_email)\n",
    '''        try:
            from sellbird import event_campaigns
            self._event_of = await event_campaigns.prospect_events(self.state, [p.id for p in prospects_with_email])
        except Exception as e:
            logger.warning(f"Writer: could not read event campaigns: {e}")
            self._event_of = {}
        batches = self._group_prospects(prospects_with_email)
''')
sub(W, '            key = f"{industry}-{kind}"\n',
    '''            key = f"{industry}-{kind}"
            _ev = (getattr(self, "_event_of", None) or {}).get(prospect.id)
            if _ev:
                key = f"Event: {_ev.get('name', '')[:80]}-{kind}"
''')
sub(W, "            campaign_id = await self.state.add_campaign(campaign)\n",
    '''            campaign_id = await self.state.add_campaign(campaign)
            try:
                from sellbird import event_campaigns
                await event_campaigns.link_campaign(self.state, [p.id for p in prospects], campaign_id)
            except Exception as e:
                logger.debug(f"Writer: event link failed: {e}")
''')
sub(W, "    async def _feedback_block(self, prospect_ids: list[str], context_prospects=None) -> str:\n",
    '''    async def _feedback_block(self, prospect_ids: list[str], context_prospects=None) -> str:
        """The owner's notes and lessons, plus the event a campaign is for."""
        text = await self._feedback_block_base(prospect_ids, context_prospects=context_prospects)
        try:
            from sellbird import event_campaigns
            ids = list(prospect_ids or []) + [p.id for p in (context_prospects or [])]
            known = getattr(self, "_event_of", None) or {}
            ev = next((known[i] for i in ids if i in known), None)
            if ev is None and ids:
                found = await event_campaigns.prospect_events(self.state, ids)
                ev = next(iter(found.values()), None)
            if ev:
                text += event_campaigns.writer_block(ev)
        except Exception as e:
            logger.debug(f"Writer: event block failed: {e}")
        return text

    async def _feedback_block_base(self, prospect_ids: list[str], context_prospects=None) -> str:
''')

# --- dashboard routes --------------------------------------------------------------------
sub("sellbird/dashboard.py", '@app.get("/api/engine-options")', '''async def _ev_body(request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    return body if isinstance(body, dict) else {}


def _ev_fail(e):
    return JSONResponse({"success": False, "message": str(e)[:300]}, status_code=400)


@app.get("/api/event-campaigns")
async def event_campaigns_get():
    from sellbird import engine_options, event_campaigns
    state = _state()
    await state.init_db()
    data = await event_campaigns.overview(state)
    data["options"] = [o for o in await engine_options.describe(state) if o["name"].startswith("events_")]
    return data


@app.post("/api/event-campaigns/sources")
async def event_campaigns_add_source(request: Request):
    refused = _yours_alone(request)
    if refused:
        return refused
    from sellbird import event_campaigns
    body = await _ev_body(request)
    state = _state()
    await state.init_db()
    try:
        report = await event_campaigns.add_source(state, str(body.get("kind", "")), url=str(body.get("url", "")),
                                                  name=str(body.get("name", "")), csv_text=str(body.get("csv", "")))
    except ValueError as e:
        return _ev_fail(e)
    return {"success": True, **report}


@app.post("/api/event-campaigns/sources/{sid}")
async def event_campaigns_source_action(sid: str, request: Request):
    refused = _yours_alone(request)
    if refused:
        return refused
    from sellbird import event_campaigns
    body = await _ev_body(request)
    state = _state()
    await state.init_db()
    try:
        action = body.get("action")
        if action == "remove":
            await event_campaigns.remove_source(state, sid)
            return {"success": True}
        if action == "mapping":
            return {"success": True, **await event_campaigns.set_mapping(state, sid, body.get("mapping") or {})}
        if action == "read":
            return {"success": True, **await event_campaigns.read_source(state, sid)}
    except ValueError as e:
        return _ev_fail(e)
    return _ev_fail("Unknown action.")


@app.post("/api/event-campaigns/events/{eid}")
async def event_campaigns_event_action(eid: str, request: Request):
    refused = _yours_alone(request)
    if refused:
        return refused
    from sellbird import event_campaigns
    body = await _ev_body(request)
    state = _state()
    await state.init_db()
    try:
        action = body.get("action")
        if action == "enable":
            await event_campaigns.set_enabled(state, eid, bool(body.get("on")))
            return {"success": True}
        if action == "add_person":
            return {"success": True, **await event_campaigns.add_person(state, eid, str(body.get("who", "")))}
    except ValueError as e:
        return _ev_fail(e)
    return _ev_fail("Unknown action.")


@app.get("/api/engine-options")''')

sub("sellbird/agent_policy.py", '    ("GET", r"/api/today"),\n',
    '    ("GET", r"/api/today"),\n    ("GET", r"/api/event-campaigns"),\n')
sub("sellbird/mcp_server.py", '    @server.tool()\n    async def setup_status(', '''    @server.tool()
    async def event_campaigns() -> dict:
        """Event campaigns: the owner's event sources (Google Sheet or CSV), each event with its date,
        when outreach starts, who it fits, how many people it has, and directory pages suggested when
        nobody fits. Read-only: adding sources, switching events and adding people are the owner's."""
        return await read("/api/event-campaigns")

    @server.tool()
    async def setup_status(''')

# --- dashboard UI ------------------------------------------------------------------------
sub("sellbird/web/index.html", '  <div id="campaigns-list"></div>\n', '''  <div class="card" id="event-campaigns-card">
    <h3>Event campaigns</h3>
    <p class="desc">Campaigns timed to events in your sheet. Sellbird re-reads it every day, starts each event's
      outreach when its lead time begins, and drafts still wait for you in Outbound.</p>
    <div id="ev-body">Loading...</div>
  </div>
  <div id="campaigns-list"></div>
''')
sub("sellbird/web/app.js", "    case 'campaigns': loadCampaigns(); break;\n    case 'outbox'",
    "    case 'campaigns': loadCampaigns(); loadEventCampaigns(); break;\n    case 'outbox'")
# The 15-second auto-refresh skips the card while you're editing it.
sub("sellbird/web/app.js", "    case 'campaigns': loadCampaigns(); break;\n    case 'conversations'",
    "    case 'campaigns': loadCampaigns(); loadEventCampaigns({auto: true}); break;\n    case 'conversations'")
sub("sellbird/web/app.js", "const inLessons = ['learn_from_edits', 'lesson_confirmations'];",
    "const inLessons = ['learn_from_edits', 'lesson_confirmations'].concat(data.options.map(o => o.name).filter(n => n.startsWith('events_')));")
js = (root / "sellbird/web/app.js")
js.write_text(js.read_text(encoding="utf-8") + r'''

// ── Event campaigns ──
async function evPost(path, body) {
  return api(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})});
}
var _evDirty = false;  // var: the page can open on Campaigns before this line has run
// A column number as the sheet shows it: 0 -> A, 25 -> Z, 26 -> AA.
function evCol(i) {
  let s = '';
  for (let n = i + 1; n > 0; n = Math.floor((n - 1) / 26)) s = String.fromCharCode(65 + (n - 1) % 26) + s;
  return s;
}
function evBusy(box) {
  // Something typed, chosen or opened in the card that a re-render would throw away.
  return _evDirty || box.contains(document.activeElement) ||
    !!box.querySelector('input[type=email], details[open]');
}
async function loadEventCampaigns(how) {
  const box = document.getElementById('ev-body');
  if (!box) return;
  const srcBox = document.getElementById('ds-events-body');  // Set up, Data sources
  if (how && how.auto && (evBusy(box) || evBusy(srcBox))) return;
  for (const b of [box, srcBox]) {
    if (b.dataset.evWired) continue;
    b.dataset.evWired = '1';
    b.addEventListener('input', () => { _evDirty = true; });
    b.addEventListener('change', e => { if (!e.target.closest('.sb-switch') && e.target.type !== 'file') _evDirty = true; });
  }
  _evDirty = false;
  const d = await api('/api/event-campaigns');
  if (!d) { box.textContent = 'Could not load event campaigns.'; return; }
  const fields = d.fields || {};
  const src = (d.sources || []).map(s => {
    const opts = (cur) => '<option value="">(none)</option>' + (s.headers || []).map((h, i) =>
      `<option value="${i}" ${cur === i ? 'selected' : ''}>${escHtml(evCol(i) + (h ? ': ' + h : ''))}</option>`).join('');
    const map = (s.headers || []).length ? '<div class="ev-map">' + Object.keys(fields).map(f =>
      `<label class="ev-field">${escHtml(fields[f])}<select class="form-input" data-evmap="${escHtml(f)}">${opts(s.mapping[f])}</select></label>`).join('') +
      `<button class="btn btn-secondary btn-sm" onclick="evSaveMapping(${jsq(s.id)}, this)">Save columns</button>` +
      `<span class="hint">Matched by ${escHtml(s.mapping_by === 'you' ? 'you' : (s.mapping_by || 'header words'))}</span></div>` : '';
    return `<div class="ev-src"><div class="ev-src-head"><b>${escHtml(s.name)}</b>` +
      (s.url ? ` <a href="${safeHref(s.url)}" target="_blank" rel="noopener">open</a>` : '') +
      `<span class="hint">${s.last_read ? 'read ' + escHtml(String(s.last_read).slice(0, 16).replace('T', ' ')) + ' UTC, ' + s.rows + ' events' : 'not read yet'}</span>` +
      `<span class="ev-acts"><button class="btn btn-ghost btn-sm" onclick="evSource(${jsq(s.id)}, 'read')">Read now</button>` +
      `<button class="btn btn-ghost btn-sm" onclick="evSource(${jsq(s.id)}, 'remove')">Remove</button></span></div>` +
      (s.error ? `<p class="desc" style="color:var(--danger,#e5484d)">${escHtml(s.error)}</p>` : '') + map + '</div>';
  }).join('');
  const add = `<div class="btn-group" style="margin:8px 0 4px;flex-wrap:wrap">
      <input class="form-input" id="ev-sheet-url" placeholder="Google Sheet link (shared: anyone with the link)" style="min-width:320px;flex:1">
      <button class="btn btn-primary btn-sm" onclick="evAddSheet()">Add sheet</button>
      <label class="btn btn-secondary btn-sm" style="cursor:pointer">Upload CSV<input type="file" accept=".csv,text/csv" style="display:none" onchange="evUploadCsv(this)"></label>
    </div>`;
  const opts = (d.options || []).map(o => o.type === 'bool'
    ? `<label class="check-line"><input type="checkbox" data-evopt="${escHtml(o.name)}" ${o.value ? 'checked' : ''}> ${escHtml(o.label)}</label><p class="desc" style="margin:0 0 8px 24px">${escHtml(o.help)}</p>`
    : `<label class="form-label">${escHtml(o.label)}</label><input type="number" class="form-input" data-evopt="${escHtml(o.name)}" min="${o.min}" max="${o.max}" value="${escHtml(String(o.value))}" style="max-width:120px"><p class="desc" style="margin:2px 0 8px">${escHtml(o.help)}</p>`).join('');
  const stageLabel = {live: 'Live', upcoming: 'Upcoming', past: 'Past', off: 'Off', 'no date': 'Date unclear'};
  const rows = (d.events || []).map(e => {
    const ideas = (e.ideas || []).length ? '<div class="ev-ideas"><span class="hint">Nobody fits yet. Pages to search:</span>' + e.ideas.map(i => i.url
        ? `<div><a href="${safeHref(i.url)}" target="_blank" rel="noopener">${escHtml(i.title || i.url)}</a> <button class="btn btn-ghost btn-sm" onclick="evSavePage(${jsq(i.url)}, ${jsq(e.name)})">Save to directory pages</button></div>`
        : `<div class="hint">Search: ${escHtml(i.query)}</div>`).join('') + '</div>' : '';
    return `<tr><td><b>${escHtml(e.name)}</b>${e.angle ? `<div class="hint">${escHtml(e.angle)}</div>` : ''}${ideas}</td>
      <td>${escHtml(e.date || e.raw_date || '?')}</td>
      <td>${e.starts ? escHtml(e.starts) : (e.waiting_for_agent ? 'agent deciding' : '?')}<div class="hint">${e.lead_days != null ? e.lead_days + ' days, ' + escHtml(e.lead_by) : ''}</div></td>
      <td>${escHtml(e.keywords || (e.waiting_for_agent ? 'agent deciding' : '?'))}<div class="hint">${escHtml(e.keywords_by === 'sheet' ? 'from sheet' : 'agent')}</div></td>
      <td>${escHtml(stageLabel[e.stage] || e.stage)}<div class="hint">${e.confirmed ? 'Planned: emails may mention it' : 'Not planned yet: emails never mention it'}</div></td>
      <td>${e.people} people, ${e.companies} cos${e.campaigns ? ', ' + e.campaigns + ' campaign' + (e.campaigns > 1 ? 's' : '') : ''}</td>
      <td style="white-space:nowrap"><label class="sb-switch" title="On or off"><input type="checkbox" ${e.enabled ? 'checked' : ''} onchange="evEnable(${jsq(e.id)}, this.checked)"><span class="sb-slider"></span></label>
        <button class="btn btn-ghost btn-sm" onclick="evAddPerson(${jsq(e.id)}, this)">Add person</button></td></tr>`;
  }).join('');
  srcBox.innerHTML = (src || '<p class="desc">No event sheet yet.</p>') + add;
  const n = (d.sources || []).length, broken = (d.sources || []).filter(s => s.error).length;
  box.innerHTML = '<p class="desc">' + (n ? plural(n, 'calendar', 'calendars') + (broken ? ', ' + broken + ' with a problem' : '') : 'No event calendar yet') +
    '. <a href="#datasources" onclick="dsOpen(\'ds-events\');return false">Manage in Data sources</a></p>' +
    '<details style="margin:12px 0"><summary><b>Settings</b></summary><div style="margin-top:8px">' + opts +
    '<button class="btn btn-primary btn-sm" onclick="evSaveOptions()">Save settings</button></div></details>' +
    '<div class="subhead">Events</div>' + (rows ? '<div style="overflow:auto"><table class="table"><thead><tr><th>Event</th><th>Date</th><th>Outreach starts</th><th>Fits</th><th>Status</th><th>So far</th><th></th></tr></thead><tbody>' + rows + '</tbody></table></div>'
      : '<p class="desc">Events appear here once a calendar is read.</p>') +
    '<p class="desc" style="margin-top:10px">Always: past events add no new people; a company that fits several events gets the best fit with the most reach, and at most one event campaign every 30 days; someone already in another campaign joins only when you add them.</p>';
}
async function evAddSheet() {
  const el = document.getElementById('ev-sheet-url');
  if (!el || !el.value.trim()) return;
  const r = await evPost('/api/event-campaigns/sources', {kind: 'gsheet', url: el.value.trim()});
  evDone(r, 'Sheet added.');
}
function evUploadCsv(input) {
  const f = input.files && input.files[0];
  if (!f) return;
  const reader = new FileReader();
  reader.onload = async () => {
    const r = await evPost('/api/event-campaigns/sources', {kind: 'csv', name: f.name, csv: String(reader.result || '')});
    input.value = '';
    evDone(r, 'CSV added.');
  };
  reader.readAsText(f);
}
function evDone(r, ok) {
  if (r && r.success) {
    showToast(r.error ? r.error : (ok + (r.events != null ? ' ' + r.events + ' events read.' : '')), r.error ? 'error' : 'success');
    loadEventCampaigns();
  } else showToast((r && r.message) || 'That did not work.', 'error');
}
async function evSource(id, action) {
  evDone(await evPost('/api/event-campaigns/sources/' + encodeURIComponent(id), {action}), action === 'remove' ? 'Removed.' : 'Read.');
}
async function evSaveMapping(id, btn) {
  const mapping = {};
  btn.parentElement.querySelectorAll('[data-evmap]').forEach(s => { if (s.value !== '') mapping[s.dataset.evmap] = Number(s.value); });
  evDone(await evPost('/api/event-campaigns/sources/' + encodeURIComponent(id), {action: 'mapping', mapping}), 'Columns saved.');
}
async function evEnable(id, on) {
  evDone(await evPost('/api/event-campaigns/events/' + encodeURIComponent(id), {action: 'enable', on}), on ? 'Event on.' : 'Event off.');
}
function evAddPerson(id, btn) {
  const cell = btn.parentElement;
  if (cell.querySelector('input[type=email]')) return;
  const wrap = document.createElement('div');
  wrap.className = 'btn-group';
  wrap.style.marginTop = '6px';
  wrap.innerHTML = '<input type="email" class="form-input" placeholder="their email" style="max-width:200px"><button class="btn btn-secondary btn-sm">Add</button>';
  wrap.querySelector('button').onclick = async () => {
    const who = wrap.querySelector('input').value.trim();
    if (!who) return;
    evDone(await evPost('/api/event-campaigns/events/' + encodeURIComponent(id), {action: 'add_person', who}), 'Added. The Writer drafts their event email next.');
  };
  cell.appendChild(wrap);
}
async function evSavePage(url, name) {
  const r = await evPost('/api/discover/pages', {pages: [{url, note: 'For event: ' + name}], add: true});
  if (r && r.success) showToast('Saved to directory pages in Data sources.', 'success'), _pagesLoaded = false;
  else showToast((r && r.message) || 'Could not save that page.', 'error');
}
async function evSaveOptions() {
  const options = {};
  document.querySelectorAll('#ev-body [data-evopt]').forEach(el => { options[el.dataset.evopt] = el.type === 'checkbox' ? el.checked : el.value; });
  const r = await evPost('/api/engine-options', {options});
  if (r && r.success) { showToast('Event settings saved. They apply from the next cycle.', 'success'); loadEventCampaigns(); }
  else showToast((r && r.message) || 'Could not save.', 'error');
}
''', encoding="utf-8")
css = root / "sellbird/web/app.css"
css.write_text(css.read_text(encoding="utf-8") + '''
#event-campaigns-card{margin-bottom:16px}
.ev-src{border:1px solid var(--border,#2a2f36);border-radius:8px;padding:10px 12px;margin:8px 0}
.ev-src-head{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.ev-acts{margin-left:auto}
.ev-map{display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end;margin-top:8px}
.ev-field{display:flex;flex-direction:column;font-size:12px;gap:2px}
.ev-field select{min-width:140px}
.ev-ideas{margin-top:6px;font-size:13px}
''', encoding="utf-8")
print("patched")
