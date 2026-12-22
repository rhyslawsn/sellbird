// The board on Today, and one person's emails (railway/patch_board.py).
const BD_TABS = ['Companies', 'People', 'Products', 'Outreach'];
const BD_TAG = {Researched: 'acc', Waiting: 'plain', Skipped: '', Verified: 'good', Guessed: 'wait', 'Catch-all': '', Invalid: 'bad',
                Draft: 'wait', Approved: 'acc', Sent: 'good', Failed: 'bad'};
const _bd = {data: null, q: '', only: false, open: {}, tab: 'People', drag: '', loading: {}, run: 0, timer: 0};

const bdTag = t => t ? '<span class="bt ' + (own(BD_TAG, t) || '') + '">' + escHtml(t) + '</span>' : '';
const bdQuery = () => 'q=' + encodeURIComponent(_bd.q) + '&researched=' + _bd.only;
const bdOpen = (key, first) => own(_bd.open, key) === undefined ? !!first : _bd.open[key];

async function loadBoard() {
  bdTools();
  const run = ++_bd.run;
  const d = await api('/api/board?' + bdQuery());
  if (run !== _bd.run) return;  // a newer search is on its way
  const el = document.getElementById('board');
  el.removeAttribute('aria-busy');
  if (!d) { if (!_bd.data) el.innerHTML = offlineState(); return; }
  if (d.error) { el.innerHTML = emptyState(icon('alert'), 'Couldn\'t load the board', escHtml(d.error)); return; }
  _bd.data = d;
  bdPaint();
}

function bdTools() {
  const el = document.getElementById('board-tools');
  if (el.firstChild) return;
  el.innerHTML = '<input type="search" class="form-input" placeholder="Company or person" aria-label="Search companies and people" oninput="bdSearch(this.value)">' +
    '<button type="button" class="btn btn-secondary btn-sm" aria-pressed="false" onclick="bdOnly(this)">Researched only</button>';
}
function bdSearch(q) {
  _bd.q = q.trim();
  clearTimeout(_bd.timer);
  _bd.timer = setTimeout(loadBoard, 250);
}
function bdOnly(btn) {
  _bd.only = !_bd.only;
  btn.classList.toggle('on', _bd.only);
  btn.setAttribute('aria-pressed', String(_bd.only));
  loadBoard();
}

// Repaint everything, keeping each list where it was scrolled to.
function bdPaint() {
  const el = document.getElementById('board'), d = _bd.data, at = {};
  if (!d) return;
  el.querySelectorAll('.bd-list').forEach(l => { at[l.dataset.list] = l.scrollTop; });
  const c = d.companies, p = d.people, o = d.outreach;
  const tags = ['Draft', 'Approved', 'Sent', 'Failed'].filter(t => o.tags[t]).map(t => num(o.tags[t]) + ' ' + t.toLowerCase()).join(', ');
  const col = (name, count, sub, body) => '<section class="bd-col' + (_bd.tab === name ? ' on' : '') + '" aria-label="' + name + '"><div class="bd-h"><div><h2>' +
    name + '</h2><span>' + count + '</span></div><p>' + sub + '</p></div><div class="bd-list" tabindex="0" role="region" aria-label="' + name + ' list" data-list="' +
    name.toLowerCase() + '" onscroll="bdMore(this)">' + body + '</div></section>';
  el.innerHTML = '<div class="bd-tabs">' + BD_TABS.map(t => '<button type="button" aria-pressed="' + (t === _bd.tab) + '" onclick="bdTab(' + jsq(t) + ')">' + t + '</button>').join('') +
    '</div><div class="bd">' +
    col('Companies', num(c.all), num(c.researched) + ' researched, ' + num(c.waiting) + ' waiting, ' + num(c.skipped) + ' skipped',
        c.items.map(bdCompany).join('') || bdNone('companies')) +
    col('People', num(p.all), num(p.unmatched) + ' not matched to a product yet', p.items.map(bdPerson).join('') || bdNone('people')) +
    col('Products', '', 'Drag a person here to draft for them', bdProducts(d.products)) +
    col('Outreach', num(o.total), 'One sequence per person' + (tags ? ': ' + tags : ''), o.items.map(bdOutreach).join('') || bdNone('emails')) + '</div>';
  el.querySelectorAll('.bd-list').forEach(l => { l.scrollTop = at[l.dataset.list] || 0; });
}
function bdNone(what) {
  return '<p class="bd-none">' + (_bd.q || _bd.only ? 'No ' + what + ' match.' : 'No ' + what + ' yet.') + '</p>';
}
function bdTab(t) { _bd.tab = t; bdPaint(); }
function bdToggle(key, first) { _bd.open[key] = !bdOpen(key, first); bdPaint(); bdRefocus(key); }
function bdRefocus(key) {
  const b = document.querySelector('#board [data-key="' + CSS.escape(key) + '"]');
  if (b) b.focus({preventScroll: true});
}

// Companies and people load as you scroll.
async function bdMore(el) {
  const kind = el.dataset.list;
  if (kind !== 'companies' && kind !== 'people') return;
  const list = _bd.data[kind];
  if (_bd.loading[kind] || list.items.length >= list.total || el.scrollHeight - el.scrollTop - el.clientHeight > 300) return;
  await bdNext(kind);
}
async function bdNext(kind) {
  const list = _bd.data[kind];
  _bd.loading[kind] = true;
  const d = await api('/api/board/list/' + kind + '?offset=' + list.items.length + '&' + bdQuery());
  _bd.loading[kind] = false;
  if (!d || !d.items || !_bd.data || _bd.data[kind] !== list) return;  // searched for something else meanwhile
  const have = new Set(list.items.map(x => x.id));
  const fresh = d.items.filter(x => !have.has(x.id));
  list.items.push(...fresh);
  list.total = fresh.length ? d.total : list.items.length;
  const el = document.querySelector('#board [data-list="' + kind + '"]');
  if (el) el.insertAdjacentHTML('beforeend', fresh.map(kind === 'people' ? bdPerson : bdCompany).join(''));
}
// On a phone the page scrolls, not the list.
window.addEventListener('scroll', () => {
  if (currentTab !== 'today' || !_bd.data) return;
  const kind = _bd.tab.toLowerCase(), el = document.querySelector('#board .bd-col.on [data-list="' + kind + '"]');
  if (!el || (kind !== 'companies' && kind !== 'people') || getComputedStyle(el).maxHeight !== 'none') return;
  const list = _bd.data[kind];
  if (!_bd.loading[kind] && list.items.length < list.total && el.getBoundingClientRect().bottom < window.innerHeight + 400) bdNext(kind);
}, {passive: true});

function bdResearch(key, x, tag) {
  if (!x.facts.length) return '';
  const on = bdOpen(key);
  return '<div class="bc-more"><button type="button" data-key="' + escHtml(key) + '" aria-expanded="' + on + '" onclick="bdToggle(' + jsq(key) + ')">' + icon('chevron', 'chev') +
    'Research details</button>' + bdTag(tag) + '</div>' + (on ? '<dl class="bc-facts">' + x.facts.map(f => '<dt>' + escHtml(f.label) + '</dt><dd>' + escHtml(f.value) + '</dd>').join('') + '</dl>' : '');
}
function bdCompany(c) {
  const more = bdResearch('c-' + c.id, c, c.tag);
  return '<div class="bc"><div class="bc-b"><b>' + escHtml(c.name) + '</b><div class="bc-r"><span class="s">' + escHtml(c.detail) + '</span>' + (more ? '' : bdTag(c.tag)) + '</div></div>' + more + '</div>';
}
function bdPerson(p) {
  const role = [p.title, p.company].filter(Boolean).join(', ');
  const more = bdResearch('p-' + p.id, p, 'Researched');
  return '<div class="bc" tabindex="0" ' + (p.email ? 'draggable="true" ondragstart="bdDrag(event,' + jsq(p.id) + ')" ondragend="bdDrop()"' : '') + '><div class="bc-b"><b>' +
    personLink(p.id, escHtml(p.name)) + '</b><span class="s">' + escHtml(role) + '</span><div class="bc-r mail"><span>' + escHtml(p.email || 'No email address yet') + '</span>' + bdTag(p.check) + '</div>' +
    (p.researched && !more ? '<div class="bc-r"><span></span>' + bdTag('Researched') + '</div>' : '') + '</div>' + more + (p.email ? bdMoveMenu(p) : '') + '</div>';
}
// The same as dragging, for touch and the keyboard.
function bdMoveMenu(p) {
  return '<div class="bc-move"><select class="form-input" aria-label="Move ' + escHtml(p.name) + ' to a product" onchange="bdMove(' + jsq(p.id) + ',this.value)"><option value="">Move to a product</option>' +
    _bd.data.products.map(x => '<option value="' + escHtml(x.key) + '">' + escHtml(x.name) + '</option>').join('') + '</select></div>';
}

function bdProducts(items) {
  const events = items.filter(p => p.kind === 'event'), mine = items.filter(p => p.kind === 'campaign'), offers = items.filter(p => p.kind === 'offer');
  const people = offers.reduce((n, p) => n + p.count, 0), on = bdOpen('offers');
  return (events.length ? '<h3 class="bd-group">Events</h3>' + events.map(bdProduct).join('') : '') +
    (mine.length ? '<h3 class="bd-group">Your campaigns</h3>' + mine.map(bdProduct).join('') : '') +
    (offers.length ? '<div class="bc" ondragenter="bdOffers()"><button type="button" class="bp" data-key="offers" aria-expanded="' + on + '" onclick="bdToggle(\'offers\')">' + icon('chevron', 'chev') +
      '<span><b>Always-on offers</b><span class="s">' + plural(offers.length, 'offer', 'offers') + '</span></span><span class="bn">' + num(people) + '</span></button></div>' +
      (on ? offers.map(bdProduct).join('') : '') : '') ||
    '<p class="bd-none">Nothing to offer yet. Add events under Set up, Data sources, or offers under Engine options.</p>';
}
function bdProduct(p) {
  const key = 'x-' + p.key, on = bdOpen(key);
  const when = p.kind === 'event' ? 'Goes live ' + bdDay(p.date) + (p.confirmed ? '' : ', not confirmed') : p.kind === 'offer' ? 'Always on' : 'Created by you';
  return '<div class="bc" data-product="' + escHtml(p.key) + '" ondragover="bdOver(event,this)" ondragleave="this.classList.remove(\'over\')" ondrop="bdDropOn(event,' + jsq(p.key) + ')">' +
    '<button type="button" class="bp" data-key="' + escHtml(key) + '" aria-expanded="' + on + '" onclick="bdToggle(' + jsq(key) + ')">' + icon('chevron', 'chev') +
    '<span><b>' + escHtml(p.name) + '</b><span class="s">' + escHtml(when) + '</span></span><span class="bn">' + num(p.count) + '</span></button>' +
    (on ? '<div class="bc-in">' + (p.people.map(m => '<div class="in" draggable="true" ondragstart="bdDrag(event,' + jsq(m.id) + ')" ondragend="bdDrop()">' + personLink(m.id, escHtml([m.name, m.company].filter(Boolean).join(', '))) +
      (m.why ? '<div class="s">' + escHtml(m.why) + '</div>' : '') + '</div>').join('') || '<p class="s in">Nobody yet. Drag someone here to draft for them.</p>') +
      (p.count > p.people.length ? '<p class="s in">And ' + num(p.count - p.people.length) + ' more</p>' : '') + '</div>' : '') + '</div>';
}
function bdDay(iso) {
  const d = new Date(iso + 'T12:00:00');
  return isNaN(d) ? '' : d.toLocaleDateString(undefined, {month: 'short', day: 'numeric', ...(d.getFullYear() !== new Date().getFullYear() && d - new Date() > 3e10 ? {year: 'numeric'} : {})});
}

function bdDrag(e, id) {
  _bd.drag = id;
  e.dataTransfer.setData('text/plain', id);
  e.dataTransfer.effectAllowed = 'move';
  e.currentTarget.classList.add('moving');
}
function bdDrop() {
  _bd.drag = '';
  document.querySelectorAll('#board .moving, #board .over').forEach(x => x.classList.remove('moving', 'over'));
}
function bdOver(e, el) {
  if (!_bd.drag) return;
  e.preventDefault();
  el.classList.add('over');
}
// Dragging over the closed offers opens them, without redrawing the card being dragged.
function bdOffers() {
  if (!_bd.drag || bdOpen('offers')) return;
  _bd.open.offers = true;
  const el = document.querySelector('#board [data-list="products"]'), at = el.scrollTop;
  el.innerHTML = bdProducts(_bd.data.products);
  el.scrollTop = at;
}
function bdDropOn(e, key) {
  e.preventDefault();
  const id = _bd.drag;
  bdDrop();
  if (id) bdMove(id, key);
}
async function bdMove(id, key) {
  if (!key) return;
  const d = await api('/api/board/move', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({prospect_id: id, product: key})});
  if (d && d.success) showToast('A draft for ' + d.name + ' is on its way to Outreach.', 'success');
  else showToast(failMsg(d, 'That didn\'t work. Is the dashboard still running?'), 'error');
  loadBoard();
}

function bdOutreach(o) {
  const key = 'o-' + o.id, on = bdOpen(key);
  const steps = Array.from({length: Math.max(o.steps, 1)}, (_, i) => i + 1);
  return '<div class="bc"><button type="button" class="bp top" data-key="' + escHtml(key) + '" aria-expanded="' + on + '" onclick="bdToggle(' + jsq(key) + ')">' + icon('chevron', 'chev') +
    '<span><b>' + escHtml(o.name) + '</b><span class="s">' + escHtml(o.company + (o.product ? ', for ' + o.product : '')) + '</span><span style="display:block;margin-top:4px;font-size:13px;line-height:18px">' +
    escHtml(o.note) + '</span></span>' + bdTag(o.tag) + '</button>' +
    (on ? '<div class="bc-in">' + (o.steps ? '<p class="s in">Email sequence, ' + plural(o.steps, 'email', 'emails') + '</p>' + steps.map(n =>
      '<div class="in">Email ' + n + '<div class="s">' + (n <= o.sent ? 'Sent' : n === o.sent + 1 ? escHtml(o.note) : o.tag === 'Failed' ? 'Won\'t be sent' : 'If there\'s no reply') + '</div></div>').join('') +
      '<button type="button" class="btn btn-secondary btn-sm" onclick="openOutreach(' + jsq(o.id) + ')">Open sequence</button>'
      : '<p class="s in">The emails show here once they\'re written.</p>') + '</div>' : '') + '</div>';
}

// ── One person's emails ──
let _or = null;
function openOutreach(id) { _outreachId = id; showTab('outreach'); }
async function loadOutreach() {
  const id = _outreachId, body = document.getElementById('outreach-body');
  const d = await api('/api/board/outreach/' + encodeURIComponent(id));
  if (id !== _outreachId || currentTab !== 'outreach') return;
  if (!d || d.error) {
    document.getElementById('outreach-acts').innerHTML = '';
    body.innerHTML = d ? emptyState(icon('check'), 'No emails here', escHtml(d.error)) : offlineState();
    return;
  }
  _or = d;
  const role = [d.title, d.company].filter(Boolean).map(escHtml).join(', ');
  setAnswer('outreach', bdTag(d.tag), escHtml(d.name), 'Outreach');
  document.title = d.name + ' · Sellbird';
  const waiting = d.emails.filter(m => m.status === 'pending_review');
  document.getElementById('outreach-acts').innerHTML = waiting.length
    ? '<button type="button" class="btn btn-secondary btn-sm" onclick="orAct(\'reject\')">Reject</button>' +
      '<button type="button" class="btn btn-primary btn-sm" onclick="orAct(\'approve\')"' + (d.sendable ? '' : ' disabled title="The address has to be verified first"') + '>' +
      (waiting.length > 1 ? 'Approve all ' + waiting.length : 'Approve') + '</button>' : '';
  const side = (h, t) => t ? '<div class="side"><h3>' + h + '</h3><p>' + t + '</p></div>' : '';
  body.innerHTML = '<p class="muted" style="margin:0 0 20px">' + role + (d.product ? ', for ' + escHtml(d.product) : '') + '. ' + escHtml(d.note) + '.</p><div class="or"><div class="or-mails">' +
    d.emails.map(orMail).join('') + (d.emails.length ? '' : '<section class="sec"><p style="padding:0 0 14px">The emails show here once they\'re written.</p></section>') +
    '</div><aside class="sec"><h2>About this outreach</h2>' + side('Email address', escHtml(d.email) + ' ' + bdTag(d.check)) + side('Why this product', escHtml(d.why)) +
    side('Also being emailed there', d.colleagues.map(c => '<a href="#outreach/' + encodeURIComponent(c.id) + '" onclick="openOutreach(' + jsq(c.id) + ');return false">' + escHtml(c.name) + '</a>' + (c.title ? ', ' + escHtml(c.title) : '')).join('<br>')) +
    side('Texts', 'Texting is off. <a href="#texting" onclick="goTab(\'texting\');return false">Set it up</a>') + '</aside></div>';
  if (d.picture) orPicture(d.picture);
  orTexts();
}
function orMail(m) {
  const when = {pending_review: m.step === 1 ? 'Sends when approved' : 'Waiting for your approval', approved: 'Approved', sending: 'Sending now', failed: 'Didn\'t send',
                cancelled: 'Stopped', written: m.step === 1 ? 'Not in the Outbox yet' : 'If there\'s no reply'}[m.status] || '';
  const said = m.status === 'sent' ? 'Sent ' + relTime(m.sent_at) : when;
  const head = '<section class="sec"><h2>Email ' + m.step + ' <span class="hint">' + escHtml(said) + '</span></h2><div class="mail">';
  const note = m.error ? '<p class="muted">' + escHtml(m.error) + '</p>' : '';
  const pic = '<div data-pic="' + m.step + '"></div>';
  if (m.status !== 'pending_review') return head + note + '<b>' + escHtml(m.subject) + '</b><div class="body">' + escHtml(m.body) + '</div>' + pic + '</div></section>';
  const id = escHtml(m.id);
  return head + note + '<label for="or-s-' + id + '">Subject</label><input class="form-input" id="or-s-' + id + '" value="' + escHtml(m.subject) + '" oninput="orDirty(' + jsq(m.id) + ')">' +
    '<label for="or-b-' + id + '">Message</label><textarea class="form-input" id="or-b-' + id + '" oninput="orDirty(' + jsq(m.id) + ')">' + escHtml(m.body) + '</textarea>' + pic +
    '<button type="button" class="btn btn-secondary btn-sm" id="or-save-' + id + '" hidden onclick="orSave(' + jsq(m.id) + ',true)">Save changes</button></div></section>';
}
async function orPicture(company) {
  for (const m of _or.emails.filter(x => x.step <= 2 && (x.step === 1 || x.body.includes('[mockup]')))) {
    try {
      const r = await authFetch('/api/brand-research/mockup/' + encodeURIComponent(company) + '?step=' + m.step);
      const el = document.querySelector('#outreach-body [data-pic="' + m.step + '"]');
      if (!r.ok || !el) continue;
      const img = new Image();
      img.alt = 'The mockup this email shows';
      img.onload = () => URL.revokeObjectURL(img.src);
      img.src = URL.createObjectURL(await r.blob());
      el.replaceChildren(img);
    } catch { /* the email is still readable without it */ }
  }
}
async function orTexts() {
  const d = await api('/api/texting');
  const el = document.querySelector('#outreach-body aside .side:last-child p');
  if (el && d && d.enabled) el.innerHTML = 'Texting is on. <a href="#texts" onclick="goTab(\'texts\');return false">See texts</a>';
}
const orField = (k, id) => document.getElementById('or-' + k + '-' + id);
function orChanged(id) {
  const m = _or.emails.find(x => x.id === id), s = orField('s', id), b = orField('b', id);
  return !!(m && s && b && (s.value.trim() !== m.subject.trim() || b.value.trim() !== m.body.trim()));
}
function orDirty(id) { orField('save', id).hidden = !orChanged(id); }
async function orSave(id, say) {
  const subject = orField('s', id).value.trim(), body = orField('b', id).value.trim();
  const d = await api('/api/outbox/' + encodeURIComponent(id) + '/edit', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({subject, body})});
  if (!d || !d.success) { showToast(failMsg(d, 'Save failed.'), 'error'); return false; }
  Object.assign(_or.emails.find(x => x.id === id), {subject, body});
  orDirty(id);
  if (say) showToast('Saved. Still waiting for your approval.', 'success');
  return true;
}
async function orAct(action) {
  const waiting = _or.emails.filter(m => m.status === 'pending_review');
  document.querySelectorAll('#outreach-acts button').forEach(b => { b.disabled = true; });
  let failed = '';
  for (const m of waiting) {
    // What's on screen is what gets approved: unsaved edits are saved first.
    if (action === 'approve' && orChanged(m.id) && !(await orSave(m.id))) { loadActs(); return; }
    const d = await api('/api/outbox/' + encodeURIComponent(m.id) + '/' + action, {method: 'POST'});
    if (!(d && d.success)) failed = failMsg(d, 'That didn\'t work.');
  }
  if (failed) showToast(failed, 'error');
  else showToast(action === 'approve' ? 'Approved.' : 'Rejected. It won\'t be sent.', 'success');
  if (action === 'reject' && !failed) goBack('today'); else loadOutreach();
}
function loadActs() { document.querySelectorAll('#outreach-acts button').forEach(b => { b.disabled = false; }); }
