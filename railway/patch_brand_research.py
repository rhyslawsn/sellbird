"""Build-time patch: brand research before writing (railway/brand_research.py).

* Engine: each cycle researches a few companies (their site, a web search, your site over MCP).
* Writer: while "Only write to researched companies" is on, it writes only for companies that
  passed, one campaign per person, every email from the checked facts. Nobody else is written to.
* Sender and Resend: a first email drafted to show the mockup carries it as an inline image.
* Dashboard: a Brand research card on Campaigns, the facts and mockup next to each draft in
  Outbound. MCP: brand_research (read-only) and past_clients_propose (the owner saves it).
Run after patch_usage_cap.py:  python patch_brand_research.py /app
"""
import shutil
import sys
from pathlib import Path

root = Path(sys.argv[1])
shutil.copy(Path(__file__).parent / "brand_research.py", root / "sellbird/brand_research.py")


def sub(path, old, new, count=1):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != count:
        sys.exit(f"patch failed: {path}: expected {count} match(es), got {s.count(old)} for {old[:70]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


# --- engine ------------------------------------------------------------------------------
M = "sellbird/main.py"
sub(M, "                summary = await state.get_state_summary()\n                if background:\n",
    '''                summary = await state.get_state_summary()
                # Only people whose company passed brand research can be written to. The rest
                # must not win the cycle, or finding people would stop.
                from sellbird import brand_research
                summary["writable_prospects"] = await brand_research.writable(
                    state, summary.get("writable_prospects") or 0, config)
                if background:
''')
sub(M, "            # 5. Execute — run independent agents in parallel where possible\n",
    '''            # 4c. Brand research (sellbird.brand_research): what has to be true before the Writer
            # writes to a company. Saved company by company, so a timeout loses one at most.
            if not send_only and not brain.paused_reason:
                try:
                    from sellbird import brand_research
                    br_result = await asyncio.wait_for(brand_research.run(brain, state, config, env), timeout=900)
                    if br_result:
                        logger.info(f"Brand research: {br_result}")
                except Exception as e:
                    logger.warning(f"Brand research: this cycle's pass failed: {type(e).__name__}: {e}")

            # 5. Execute — run independent agents in parallel where possible
''')

# --- writer ------------------------------------------------------------------------------
W = "sellbird/agents/writer.py"
sub(W, "        if self._require_tip():\n            kept = []\n",
    '''        from sellbird import brand_research, engine_options
        prospects_with_email = await brand_research.gate(self.state, prospects_with_email, self.config)
        if not prospects_with_email:
            logger.info("Writer: nobody at a researched company is waiting. See Campaigns, Brand research.")
            return
        if self._require_tip() and not engine_options.get("research_required"):
            kept = []
''')
sub(W, "        batches = self._group_prospects(prospects_with_email)\n",
    '''        self._researched = {}
        self._research_key = await brand_research.campaign_keys(self.state, prospects_with_email)
        batches = self._group_prospects(prospects_with_email)
''')
sub(W, "            if key not in batches:\n                batches[key] = []\n",
    '''            # A researched person gets a campaign of their own: the follow-ups are theirs too.
            key = (getattr(self, "_research_key", None) or {}).get(prospect.id) or key

            if key not in batches:
                batches[key] = []
''')
sub(W, "        return {key: group[:cap] for key, group in batches.items()}\n",
    '''        if getattr(self, "_research_key", None):
            # One campaign each, so cap the campaigns of a cycle instead of their size.
            batches = dict(list(batches.items())[:NATIVE_BATCH_CAP])
        return {key: group[:cap] for key, group in batches.items()}
''')
sub(W, '''        """Ask the brain to write a sequence of writer.sequence_length emails."""
        length = self._sequence_length()
''', '''        """Ask the brain to write a sequence of writer.sequence_length emails."""
        length = self._sequence_length()
        if len(prospects) == 1:
            from sellbird import brand_research
            emails = await brand_research.write_sequence(self, prospects[0], length)
            if emails is not None:
                if emails:
                    self._researched[prospects[0].id] = emails[0]
                return [EmailStep(step=i, subject=m["subject"], body=m["body"], delay_days=follow_up_delay(i))
                        for i, m in enumerate(emails, 1)]
''')
sub(W, "            try:\n                draft = await self._write_personal_email(prospect)\n",
    '''            if prospect.id in (getattr(self, "_researched", None) or {}):
                researched.append((prospect, self._researched[prospect.id]))
                continue
            try:
                draft = await self._write_personal_email(prospect)
''')
sub(W, "        pending = []\n        for prospect in prospects:\n", "        pending, researched = [], []\n        for prospect in prospects:\n")
sub(W, "        for (prospect, _), draft in zip(pending, polished):\n            draft = await self._keep_to_rules(draft, step=1, names=_names(prospect))\n            if draft is None:\n                continue\n",
    '''        # Researched emails were checked against their facts when written: nothing rewrites them.
        done = {p.id for p, _ in researched}
        for (prospect, _), draft in [*zip(pending, polished), *((r, r[1]) for r in researched)]:
            if prospect.id not in done:
                draft = await self._keep_to_rules(draft, step=1, names=_names(prospect))
            if draft is None:
                continue
''')

# --- sending the picture -----------------------------------------------------------------
S = "sellbird/agents/sender.py"
sub(S, "            extra = {\"headers\": headers} if headers else {}\n            try:\n                result = await provider.send_email(\n",
    '''            extra = {"headers": headers} if headers else {}
            # A first email that shows a mockup never goes out without it.
            from sellbird import brand_research
            try:
                picture = await brand_research.picture_for(self.state, item)
                if picture and provider.name != "resend":
                    raise ValueError("only Resend can send the mockup in the email")
            except Exception as e:
                await self.state.update_outbox_item(
                    item["id"], status="pending_review",
                    error=(HELD_FOR_REVIEW + f"the mockup can't be sent ({e}). Leave it out, or edit the email")[:300])
                continue
            shown = brand_research.INLINE.set(
                {**picture, "sign_off": (self.config.persona.name or "").split(" ")[0]} if picture else None)
            try:
                result = await provider.send_email(
''')
sub(S, "                logger.warning(f\"Sender: send to {item['to_email']} raised: {e}\")\n                continue\n",
    "                logger.warning(f\"Sender: send to {item['to_email']} raised: {e}\")\n                continue\n            finally:\n                brand_research.INLINE.reset(shown)\n")
R = "sellbird/integrations/resend_mail.py"
sub(R, "        text, html, inline = self._parts(msg)\n",
    '''        text, html, inline = self._parts(msg)
        from sellbird import brand_research
        picture = brand_research.INLINE.get()
        if picture:
            from sellbird.integrations.signature import render_html
            text, html, attached = brand_research.with_picture(
                body, picture.get("sign_off", ""), picture,
                render_html=(lambda b: render_html(b, sig)) if sig is not None else None)
            inline = [*inline, attached]
''')

# --- dashboard routes --------------------------------------------------------------------
D = "sellbird/dashboard.py"
sub(D, '"REOON_API_KEY", "ZEROBOUNCE_API_KEY", "HUNTER_API_KEY"]:\n            if key in data',
    '"REOON_API_KEY", "ZEROBOUNCE_API_KEY", "HUNTER_API_KEY"]:\n            if key in data')
sub(D, '            "signals": signals.get(p.get("company_id"), {}),\n        }\n    return items\n',
    '''            "signals": signals.get(p.get("company_id"), {}),
        }
    try:
        from sellbird import brand_research
        await brand_research.for_outbox(_state(), items)
    except Exception as e:
        logger.warning(f"Outbox: could not read brand research: {e}")
    return items
''')
sub(D, '@app.get("/api/event-campaigns")\n', '''_BR_OPTIONS = ("research_required", "research_require_hook", "research_require_mockup", "research_min_views", "research_per_day",
               "research_site_reach",
               "mockup_share", "research_greeting", "research_sign_off", "research_site_line", "research_source_url")


@app.get("/api/brand-research")
async def brand_research_get():
    from sellbird import brand_research, engine_options
    state = _state()
    await state.init_db()
    options = [o for o in await engine_options.describe(state) if o["name"] in _BR_OPTIONS]
    try:
        from sellbird.config import load_config
        config = load_config()
    except Exception:
        config = None
    return {**await brand_research.overview(state, config), "options": options}


@app.get("/api/brand-research/mockup/{company_id}")
async def brand_research_mockup(company_id: str, step: int = 1):
    from fastapi.responses import FileResponse
    from sellbird import brand_research
    path = brand_research.mockup_path(company_id, 2 if step == 2 else 1)
    if not path.is_file():
        return JSONResponse({"success": False, "message": "No mockup for this company."}, status_code=404)
    return FileResponse(path, media_type="image/jpeg")


@app.post("/api/brand-research")
async def brand_research_action(request: Request):
    refused = _yours_alone(request)
    if refused:
        return refused
    from sellbird import brand_research, engine_options
    body = await _ev_body(request)
    state = _state()
    await state.init_db()
    await engine_options.refresh(state)
    action = body.get("action")
    if action in ("connect", "disconnect"):
        import asyncio
        from sellbird import remote_mcp, site_auth
        if action == "disconnect":
            site_auth.forget()
            return {"success": True, "message": "Disconnected."}
        base = remote_mcp.public_base() or f"http://{request.headers.get('host', '')}/"
        try:
            url = await asyncio.to_thread(site_auth.start, brand_research.source_url(),
                                          base + site_auth.CALLBACK_PATH.lstrip("/"))
        except site_auth.SignInError as e:
            return _ev_fail(e)
        return {"success": True, "url": url}
    try:
        if action == "test":
            result = await brand_research.test_connection()
            await state.set_setting("brand_research_problem", "" if result["ok"] else result["message"])
            return {"success": result["ok"], "message": result["message"]}
        if action == "reach":
            result = await brand_research.sync_reach(state, force=True)
            return {"success": result["ok"], "message": result["message"]}
        if action == "clients":
            n = await brand_research.save_clients(state, str(body.get("text", ""))[:20000])
            return {"success": True, "message": f"Saved {n} past client(s)."}
        if action == "dismiss_clients":
            await state.set_setting(brand_research.CLIENTS_PROPOSED_KEY, "")
            return {"success": True, "message": "Dismissed."}
        if action == "retry":
            n = await brand_research.retry(state, str(body.get("company_id", "")))
            return {"success": bool(n), "message": "Back in line for research." if n else "An email to this company was already approved or sent."}
        if action == "retry_many":
            ids = body.get("company_ids")
            if not isinstance(ids, list) or not ids:
                return _ev_fail("Tick at least one company.")
            n, left = await brand_research.retry_many(state, ids[:500])
            note = f" {left} left alone: an email was already approved or sent, or it is in line already." if left else ""
            return {"success": bool(n), "message": f"{n} back in line for research.{note}"}
        if action == "redo_drafts":
            n = await brand_research.redo_drafts(state)
            return {"success": True, "message": f"Rejected {n} old draft(s). Their companies are in line for research."}
        if action == "picture":
            ok = await brand_research.set_picture(state, str(body.get("prospect_id", "")), bool(body.get("on")))
            return {"success": ok, "message": "Saved. Check the email's wording still fits." if ok else "There is no mockup for this one."}
    except ValueError as e:
        return _ev_fail(e)
    return _ev_fail("Unknown action.")


@app.post("/api/brand-research/clients/propose")
async def brand_research_propose_clients(request: Request):
    """Past clients from your agent, waiting for you to save them in Data sources."""
    from sellbird import brand_research
    body = await _ev_body(request)
    state = _state()
    await state.init_db()
    try:
        n = await brand_research.propose_clients(state, str(body.get("text", ""))[:20000])
    except ValueError as e:
        return _ev_fail(e)
    return {"ok": True, "message": f"Proposed {n} client(s). The user saves them under Set up, Data sources."}


@app.get("/api/event-campaigns")
''')
P = "sellbird/agent_policy.py"
sub(P, '    ("GET", r"/api/event-campaigns"),\n',
    '    ("GET", r"/api/event-campaigns"),\n    ("GET", r"/api/brand-research"),\n'
    '    ("POST", r"/api/brand-research/clients/propose"),  # you save it on Campaigns\n')
sub(P, '    (r"/api/offer/propose", "Propose an offer for you to confirm"),\n',
    '    (r"/api/offer/propose", "Propose an offer for you to confirm"),\n'
    '    (r"/api/brand-research/clients/propose", "Propose past clients for you to save"),\n')
sub("sellbird/mcp_server.py", "    @server.tool()\n    async def event_campaigns(", '''    @server.tool()
    async def brand_research() -> dict:
        """Brand research: each company Sellbird looked into before writing, with its product, the
        matched page, why they fit, any news (each with its source), and why a company was skipped.
        Read-only: the settings are the owner's, on Campaigns; the connection and past clients under Set up, Data sources."""
        return await read("/api/brand-research")

    @server.tool()
    async def past_clients_propose(text: str) -> dict:
        """Propose the user's past clients, one per line: Name | category | what was done for them.
        No results or numbers: a client's name never goes next to how they performed. It waits
        under Set up, Data sources until the user saves it."""
        return await guarded(lambda c: c.post("/api/brand-research/clients/propose", {"text": text}))

    @server.tool()
    async def event_campaigns(''')

# --- dashboard UI ------------------------------------------------------------------------
sub("sellbird/web/index.html", '  <div class="card" id="event-campaigns-card">\n', '''  <div class="card" id="brand-research-card">
    <h3>Brand research</h3>
    <p class="desc">Before writing to a company, Sellbird finds its best product, a busy page of yours it
      suits, and makes a mockup of it there. If any of that is missing, it doesn't email them.</p>
    <div id="br-body">Loading...</div>
  </div>
  <div class="card" id="event-campaigns-card">
''')
A = "sellbird/web/app.js"
sub(A, "loadCampaigns(); loadEventCampaigns(); break;", "loadCampaigns(); loadBrandResearch(); loadEventCampaigns(); break;")
sub(A, "loadCampaigns(); loadEventCampaigns({auto: true}); break;",
    "loadCampaigns(); loadBrandResearch({auto: true}); loadEventCampaigns({auto: true}); break;")
sub(A, ".filter(n => n.startsWith('events_')));", ".filter(n => /^(events_|research_|mockup_)/.test(n)));")
sub(A, "  const text = c.notes || signals.join('; ');\n",
    "  const r = c.research;\n  const text = (r && r.product ? brWhy(r) : '') || c.notes || signals.join('; ');\n")
sub(A, "      draft + (added ? '<div class=\"desk-footer\"",
    "      draft + brDraft(it) + (added ? '<div class=\"desk-footer\"")
js = root / A
js.write_text(js.read_text(encoding="utf-8") + r'''

// ── Brand research (railway/patch_brand_research.py) ──
function brWhy(r) {
  return [r.product.name, r.page ? 'on ' + r.page.title : '', r.why ? '(' + r.why + ')' : ''].filter(Boolean).join(' ');
}
function brFacts(r) {
  const row = (k, v) => v ? '<div class="k">' + k + '</div><div class="v">' + v + '</div>' : '';
  const src = f => f && safeHref(f.url) ? ' <a href="' + safeHref(f.url) + '" target="_blank" rel="noopener noreferrer">source</a>' : '';
  const t = r.trend || {};
  return '<div class="desk-context br-facts">' +
    row('Product', r.product ? escHtml(r.product.name) + (r.bestseller ? ' (best seller)' : '') + src(r.product) : '') +
    row('Goes with', r.uses ? escHtml(r.uses.text) + src(r.uses) : '') +
    row('Our page', r.page ? '<a href="' + safeHref(r.page.url) + '" target="_blank" rel="noopener noreferrer">' + escHtml(r.page.title) + '</a>' + (r.page.views ? ' (' + Number(r.page.views).toLocaleString() + ' visits in 28 days)' : '') : '') +
    row('Why', escHtml(r.why || '')) +
    row('News', r.news ? escHtml((r.news.date ? r.news.date + ': ' : '') + r.news.text) + src(r.news) : '') +
    row('Interest', t.usable ? 'Shown ' + escHtml(String(t.percent)) + '% more on Google in four weeks' : '') +
    row('Reach', r.group ? escHtml(Number(r.group.views).toLocaleString() + '+ views a month across ' + r.group.recipes + ' recipes' + (r.group.growing ? ', growing' : '')) : '') +
    row('Campaign', r.event ? (r.event.page && safeHref(r.event.page.url) ? '<a href="' + safeHref(r.event.page.url) + '" target="_blank" rel="noopener noreferrer">' + escHtml(r.event.name) + '</a>' + escHtml(r.event.page.section ? ', under ' + r.event.page.section : '') : escHtml(r.event.name + ', live ' + r.event.date)) + escHtml((r.event.deadline ? ', booking ' + (r.event.deadline === 'now' ? 'now' : 'until ' + r.event.deadline) : '')) : '') +
    row('Email 2', r.second ? '<a href="' + safeHref(r.second.url) + '" target="_blank" rel="noopener noreferrer">' + escHtml(r.second.title) + '</a>' : '') +
    row('Past client', escHtml(r.client || '')) +
    row('Mockup', escHtml(r.mockup_problem || '')) + '</div>';
}
function brDraft(it) {
  const r = it.context && it.context.research;
  if (!r) return '';
  const first = Number(it.step || 1) === 1;
  const pic = r.has_picture && Number(it.step || 1) <= 2 ? '<div class="br-pic"><img data-brpic="' + escHtml(r.company_id) + (first ? '' : '?step=2') + '" alt="Mockup" loading="lazy">' +
    (!first ? '</div>' : '<label class="check-line"><input type="checkbox" ' + (r.picture === 'shown' ? 'checked' : '') +
      ' onchange="brPicture(' + jsq(it.prospect_id) + ', this)"> Show this in the email, where it says [mockup]</label></div>') : '';
  if (pic) setTimeout(brPictures, 0);
  return pic + '<details class="br-details"><summary>What this is based on</summary>' + brFacts(r) + '</details>';
}
// var, not let: the page can open on Campaigns before this line has run.
var _brPics = {};
async function brPictures() {
  // A company researched again gets a new picture, so none is kept for more than a minute.
  if (Date.now() - (_brPics._at || 0) > 60000) _brPics = {_at: Date.now()};
  for (const img of document.querySelectorAll('img[data-brpic]:not([src])')) {
    const id = img.dataset.brpic;
    if (!_brPics[id]) {
      _brPics[id] = authFetch('/api/brand-research/mockup/' + id.split('?').map(encodeURIComponent).join('?').replace('step%3D', 'step='))
        .then(async r => {
          if (!r.ok) return '';
          const blob = await r.blob();
          // A data: address, because the page's security policy blocks blob: pictures.
          return await new Promise(done => {
            const f = new FileReader();
            f.onload = () => done(String(f.result || ''));
            f.onerror = () => done('');
            f.readAsDataURL(blob);
          });
        }).catch(() => '');
    }
    const url = await _brPics[id];
    if (url) img.src = url; else { delete _brPics[id]; img.alt = 'The mockup could not be loaded'; img.removeAttribute('data-brpic'); }
  }
}
async function brPicture(prospect, box) {
  const r = await evPost('/api/brand-research', {action: 'picture', prospect_id: prospect, on: box.checked});
  if (!r || !r.success) box.checked = !box.checked;
  showToast((r && r.message) || 'That did not work.', r && r.success ? 'success' : 'error');
}
// Each box is redrawn on its own, so saving one never throws away what you typed in another.
function brBusy(b) { return b.dataset.dirty === '1'; }
function brDraw(b, html) { if (!brBusy(b)) b.innerHTML = html; }
function brClean(id) { document.getElementById(id).dataset.dirty = ''; }
async function loadBrandResearch(how) {
  const box = document.getElementById('br-body');
  if (!box) return;
  if (how && how.auto && (brBusy(box) || box.contains(document.activeElement) || box.querySelector('details[open]'))) return;
  const site = document.getElementById('ds-site-body'), people = document.getElementById('ds-clients-body');  // Set up, Data sources
  for (const b of [box, site, people]) {
    if (b.dataset.wired) continue;
    b.dataset.wired = '1';
    b.addEventListener('input', () => { b.dataset.dirty = '1'; });
  }
  const d = await api('/api/brand-research');
  if (!d) { box.textContent = 'Could not load brand research.'; return; }
  const opt = Object.fromEntries((d.options || []).map(o => [o.name, o]));
  const on = opt.research_required && opt.research_required.value;
  const t = d.totals || {};
  const state = !on ? ['wait', 'Research is off', 'The Writer is sending ordinary first emails to the Outbox.']
    : !d.connected ? ['wait', 'Connect your site to start', 'Until then Sellbird writes no new first emails.']
    : d.problem ? ['bad', 'Your site could not be used', d.problem] : null;
  const banner = state ? '<div class="banner wait">' + icon('alert') + '<div><b>' + escHtml(state[1]) + '</b><p>' + escHtml(state[2]) + '</p>' +
    (on ? '<button class="btn btn-primary btn-sm" onclick="dsOpen(\'ds-site\')">' + (d.connected ? 'Check the connection' : 'Connect your site') + '</button>' : '') + '</div></div>' : '';
  const counts = '<p class="desc">' + (t.ready || 0) + ' ready, ' + (t.skip || 0) + ' skipped, ' + d.waiting + ' waiting. ' +
    d.today + ' researched today.</p>';
  const old = d.old_drafts && on ? '<div class="br-old"><span>' + d.old_drafts + ' waiting first email(s) were written without research.</span>' +
    '<button class="btn btn-secondary btn-sm" onclick="brAct({action: \'redo_drafts\'}, ' + jsq('Reject ' + d.old_drafts + ' old drafts and research those companies instead?') + ')">Replace them</button></div>' : '';
  const connect = (d.problem ? '<p class="desc" style="color:var(--danger,#e5484d)">' + escHtml(d.problem) + '</p>' : '') +
    '<label class="form-label" for="br-url">MCP address</label><input class="form-input" id="br-url" placeholder="https://api.example.com/mcp" value="' + escHtml(d.url || '') + '">' +
    '<p class="desc">' + (d.signed_in ? 'Signed in.' : 'Sellbird sends you to your site to approve the connection.') + '</p>' +
    '<div class="btn-group br-row"><button class="btn btn-primary btn-sm" onclick="brConnect()">' + (d.signed_in ? 'Connect again' : 'Connect') + '</button>' +
    (d.signed_in ? '<button class="btn btn-secondary btn-sm" onclick="brAct({action: \'test\'})">Test</button>' +
      '<button class="btn btn-ghost btn-sm" onclick="brAct({action: \'disconnect\'}, \'Sign Sellbird out of your site?\')">Disconnect</button>' : '') + '</div>';
  const numbers = brNumbers(d.reach || {}, d.connected);
  const clients = '<p class="desc">One per line: Name | category | what you did for them. Names can be used in emails. Add | performed well to a client whose campaign did. Leave out numbers: ad views come live from your site, with bots left out.</p>' +
    (d.clients_proposed ? '<div class="banner wait">' + icon('alert') + '<div><b>Your agent proposed this list</b><p>Check it, then save it.</p></div></div>' : '') +
    '<textarea class="form-input" id="br-clients" rows="8" placeholder="Example Winery | wine | pairing placement">' + escHtml(d.clients_proposed || d.clients || '') + '</textarea>' +
    '<div class="btn-group br-row"><button class="btn btn-primary btn-sm" onclick="brClients()">Save clients</button>' +
    (d.clients_proposed ? '<button class="btn btn-ghost btn-sm" onclick="brClean(\'ds-clients-body\');brAct({action: \'dismiss_clients\'})">Dismiss</button>' : '') + '</div>';
  const settings = '<details><summary><b>Settings</b></summary>' + (d.options || []).filter(o => o.name !== 'research_source_url').map(o => o.type === 'bool'
    ? `<label class="check-line"><input type="checkbox" data-bropt="${escHtml(o.name)}" ${o.value ? 'checked' : ''}> ${escHtml(o.label)}</label><p class="desc" style="margin:0 0 8px 24px">${escHtml(o.help)}</p>`
    : o.type === 'text' ? `<label class="form-label">${escHtml(o.label)}<input type="text" maxlength="300" class="form-input" data-bropt="${escHtml(o.name)}" value="${escHtml(String(o.value))}" style="display:block"></label><p class="desc" style="margin:2px 0 8px">${escHtml(o.help)}</p>`
    : `<label class="form-label">${escHtml(o.label)}<input type="number" class="form-input" data-bropt="${escHtml(o.name)}" min="${o.min}" max="${o.max}" value="${escHtml(String(o.value))}" style="max-width:120px;display:block"></label><p class="desc" style="margin:2px 0 8px">${escHtml(o.help)}</p>`).join('') +
    '<button class="btn btn-primary btn-sm" onclick="brOptions()">Save settings</button></details>';
  const label = {ready: 'Ready', skip: 'Skipped', retry: 'Will retry', 'new': 'Waiting'};
  const redo = (d.companies || []).filter(c => c.status === 'ready' || c.status === 'skip');
  _brRedo = Object.fromEntries(redo.map(c => [c.id, c.status]));
  _brPerDay = opt.research_per_day ? opt.research_per_day.value : 0;
  for (const id of [..._brSel]) if (!_brRedo[id]) _brSel.delete(id);
  const bulk = redo.length ? '<div class="br-bulk" oninput="event.stopPropagation()"><span class="hint">Select</span>' +
    [['all', 'All'], ['ready', 'Ready'], ['skip', 'Skipped'], ['none', 'None']].map(([k, v]) =>
      '<button class="btn btn-ghost btn-sm" onclick="brSelect(\'' + k + '\')">' + v + '</button>').join('') +
    '<button class="btn btn-secondary btn-sm" id="br-bulk-go" onclick="brRedoMany()" disabled>Research again</button></div>' : '';
  const rows = (d.companies || []).map(c => '<details class="br-co"><summary>' + (_brRedo[c.id]
    ? '<input type="checkbox" data-brsel="' + escHtml(c.id) + '" aria-label="' + escHtml('Select ' + (c.name || c.domain || 'company')) + '"' +
      ' oninput="event.stopPropagation()" onchange="brTick(this)"> ' : '') + '<b>' + escHtml(c.name || c.domain || '') + '</b> ' +
    '<span class="tag' + (c.status === 'ready' ? ' t-ok' : '') + '">' + escHtml(label[c.status] || c.status) + '</span> <span class="hint">' +
    escHtml(c.status === 'ready' && c.product && c.page ? c.product.name + ' on ' + c.page.title : (c.reason || '')) + '</span></summary>' +
    (c.product ? brFacts(c) : '') + (c.has_picture ? '<div class="br-pic"><img data-brpic="' + escHtml(c.id) + '" alt="Mockup"></div>' : '') +
    (c.status === 'skip' || c.status === 'ready' ? '<button class="btn btn-ghost btn-sm" onclick="brAct({action: \'retry\', company_id: ' + jsq(c.id) + '}' +
      (c.status === 'ready' ? ', ' + jsq('Reject any waiting draft to ' + (c.name || 'this company') + ' and research it again?') : '') + ')">Research again</button>' : '') +
    '</details>').join('');
  const name = {shown: 'Mockup in the email', offered: 'Mockup offered', none: 'No mockup'};
  const split = (d.picture_results || []).length ? '<p class="desc">Replies so far: ' + d.picture_results.map(p =>
    escHtml(name[p.picture] || p.picture) + ', ' + p.replied + ' of ' + p.sent).join('; ') + '.</p>' : '';
  brDraw(site, connect + numbers);
  brDraw(people, clients);
  const nClients = d.clients ? d.clients.split('\n').length : 0;
  const manage = '<p class="desc">' + (nClients ? plural(nClients, 'past client', 'past clients') + ' saved' : 'No past clients saved') +
    (d.clients_proposed ? ', and a list from your agent to check' : '') +
    '. <a href="#datasources" onclick="dsOpen(\'ds-clients\');return false">Manage in Data sources</a></p>';
  brDraw(box, banner + counts + split + old + manage + settings +
    (rows ? '<div class="subhead">Companies</div>' + bulk + rows : ''));
  brSelShow();
  box.querySelectorAll('.br-co').forEach(el => el.addEventListener('toggle', () => { if (el.open) brPictures(); }));
}
// Research several companies again. The ticks live here, so the list can refresh without losing them.
var _brSel = new Set(), _brRedo = {}, _brPerDay = 0;
function brTick(el) { if (el.checked) _brSel.add(el.dataset.brsel); else _brSel.delete(el.dataset.brsel); brSelShow(); }
function brSelect(which) {
  _brSel = new Set(Object.keys(_brRedo).filter(id => which === 'all' || _brRedo[id] === which));
  brSelShow();
}
function brSelShow() {
  document.querySelectorAll('#br-body [data-brsel]').forEach(el => { el.checked = _brSel.has(el.dataset.brsel); });
  const b = document.getElementById('br-bulk-go');
  if (!b) return;
  b.disabled = !_brSel.size;
  b.textContent = _brSel.size ? 'Research ' + _brSel.size + ' again' : 'Research again';
}
async function brRedoMany() {
  const ids = [..._brSel];
  if (!ids.length) return;
  if (!confirm('Research ' + plural(ids.length, 'company', 'companies') + ' again? Waiting drafts to them are rejected. Approved and sent emails stay.' +
    (_brPerDay ? ' Sellbird researches up to ' + _brPerDay + ' a day.' : ''))) return;
  const b = document.getElementById('br-bulk-go');
  if (b) b.disabled = true;
  const r = await evPost('/api/brand-research', {action: 'retry_many', company_ids: ids});
  showToast((r && r.message) || 'That did not work.', r && r.success ? 'success' : 'error');
  if (r && r.success) { _brSel.clear(); await loadBrandResearch(); }
  brSelShow();
}
// What your site says about its own reach. Read every day, so nobody types these in.
function brNumbers(r, connected) {
  if (!connected) return '';
  const rows = r.metrics || [], fell = rows.filter(m => m.was);
  const when = r.read ? new Date(r.read).toLocaleDateString(undefined, {month: 'short', day: 'numeric'}) : '';
  const raws = rows.some(m => typeof m.raw === 'number');
  const raw = m => typeof m.raw === 'number' ? escHtml(Number(m.raw).toLocaleString() + (m.unit === 'percent' ? '%' : '')) : '<span class="hint">None</span>';
  const show = m => m.value === null || m.value === undefined ? '<span class="hint">No number right now</span>'
    : escHtml(Number(m.value).toLocaleString() + (m.unit === 'percent' ? '%' : '+ ' + m.unit)) +
      (m.countedOn ? ' <span class="hint">counted by hand ' + escHtml(m.countedOn) + '</span>' : '') +
      (m.was ? ' <span class="tag wait">was ' + escHtml(Number(m.was).toLocaleString()) + '</span>' : '');
  return '<div class="subhead">Your numbers</div>' +
    (rows.length
      ? '<p class="desc">Last 28 days, read ' + escHtml(when) + '. Emails use the recipe views' + (r.fresh ? '' : ', but not now: these are over a week old') + '.</p>' +
        (fell.length ? '<div class="banner wait">' + icon('alert') + '<div><b>' + plural(fell.length, 'number', 'numbers') + ' fell by more than half</b><p>Check ' +
          escHtml(fell.map(m => m.label).join(', ')) + '.</p></div></div>' : '') +
        '<table class="br-numbers"><thead><tr><th scope="col">Number</th>' + (raws ? '<th scope="col">Raw total</th>' : '') + '<th scope="col">For emails</th></tr></thead><tbody>' +
        rows.map(m => '<tr><td>' + escHtml(m.label) + '</td>' + (raws ? '<td>' + raw(m) + '</td>' : '') + '<td>' + show(m) + '</td></tr>').join('') + '</tbody></table>' +
        (raws ? '<p class="desc">Raw totals count everything, bots included. Emails never use them.</p>' : '')
      : '') +
    (r.problem ? '<p class="desc">' + escHtml(r.problem) + '</p>' : '') +
    '<div class="btn-group br-row"><button class="btn btn-secondary btn-sm" onclick="brAct({action: \'reach\'})">Read numbers now</button></div>';
}
async function brAct(body, ask) {
  if (ask && !confirm(ask)) return;
  const r = await evPost('/api/brand-research', body);
  showToast((r && r.message) || 'That did not work.', r && r.success ? 'success' : 'error');
  if (r && r.success) loadBrandResearch();
}
async function brConnect() {
  const url = document.getElementById('br-url').value.trim();
  if (!/^https:\/\//.test(url)) { showToast('The address needs to start with https://', 'error'); return; }
  let r = await evPost('/api/engine-options', {options: {research_source_url: url}});
  if (r && r.success) r = await evPost('/api/brand-research', {action: 'connect'});
  if (!r || !r.success || !/^https:\/\//.test(r.url || '')) { showToast((r && r.message) || 'Could not connect.', 'error'); return; }
  window.location.assign(r.url);
}
function brClients() { brClean('ds-clients-body'); brAct({action: 'clients', text: document.getElementById('br-clients').value}); }
async function brOptions() {
  const options = {};
  document.querySelectorAll('#br-body [data-bropt]').forEach(el => { options[el.dataset.bropt] = el.type === 'checkbox' ? el.checked : el.value; });
  const r = await evPost('/api/engine-options', {options});
  showToast(r && r.success ? 'Saved. It applies from the next cycle.' : ((r && r.message) || 'Could not save.'), r && r.success ? 'success' : 'error');
  if (r && r.success) { brClean('br-body'); loadBrandResearch(); }
}
''', encoding="utf-8")
css = root / "sellbird/web/app.css"
css.write_text(css.read_text(encoding="utf-8") + '''
#brand-research-card{margin-bottom:16px}
#br-body>details{margin:10px 0}
#br-body>details>summary{cursor:pointer}
#br-body .br-row{margin-top:8px}
.br-old{display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap;border:1px solid var(--line,#2a2f36);border-radius:8px;padding:10px 12px;margin:8px 0}
.br-co .br-facts{margin:8px 0}
.br-numbers{margin:8px 0;border-collapse:collapse;width:100%;max-width:720px;font-size:14px}
.br-numbers th,.br-numbers td{text-align:left;font-weight:400;padding:6px 12px 6px 0;border-bottom:1px solid var(--line,#2a2f36);vertical-align:top}
.br-numbers thead th{font-weight:600}
.br-numbers td{font-variant-numeric:tabular-nums}
.br-bulk{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin:8px 0}
#br-bulk-go{margin-left:auto}
.br-pic{margin:12px 0}
.br-pic img{display:block;width:260px;max-width:100%;height:auto;border:1px solid var(--line,#2a2f36);border-radius:10px;margin-bottom:6px}
.br-details{margin:8px 0}
.br-details summary{cursor:pointer}
''', encoding="utf-8")
print("patched")
