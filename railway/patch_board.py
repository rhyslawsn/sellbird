"""Build-time patch: the home page board, and the rules it runs on.

* Today opens on a board: companies, people, products and outreach (sellbird.board, web/board.js).
* Quiet hours stop only sending. Replies are read and answers drafted all night.
* No Claude usage cap unless the usage_cap option is on.
* A campaign waiting to go out no longer keeps the Writer from writing.
* No minimum score, and everyone reachable at a researched company is written to, each differently.
* A draft you asked for by dragging someone onto a product skips research and address checks. It
  still needs your approval, and it can't leave before the address is verified.
Run after patch_smtp.py:  python patch_board.py /app
"""
import re
import shutil
import sys
from pathlib import Path

root, here = Path(sys.argv[1]), Path(__file__).parent
shutil.copy(here / "board.py", root / "sellbird/board.py")
for name in ("board.js", "board.css"):
    shutil.copy(here / name, root / "sellbird/web" / name)


def sub(path, old, new):
    p = root / path
    s = p.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"patch failed: {path}: expected 1 match, got {s.count(old)} for {old[:70]!r}")
    p.write_text(s.replace(old, new), encoding="utf-8")


M, B, W = "sellbird/main.py", "sellbird/brand_research.py", "sellbird/agents/writer.py"
S, D, H, A = "sellbird/agents/sender.py", "sellbird/dashboard.py", "sellbird/web/index.html", "sellbird/web/app.js"

# --- quiet hours: only sending stops ---------------------------------------------------------
sub(M, "            background = bool(quiet and not send_only and works_through_quiet_hours())\n",
    "            cold_only = send_only\n"
    "            if send_only and works_through_quiet_hours():\n"
    "                send_only = False  # recipients' own hours are open: work as usual, send only cold email\n"
    "            background = bool(quiet and not cold_only and works_through_quiet_hours())\n")
sub(M, "            if quiet and not send_only and not background:\n", "            if quiet and not cold_only and not background:\n")
sub(M, "            sender.cold_only = send_only\n", "            sender.cold_only = cold_only\n")
sub(M, '''                    logger.info("Quiet hours: finding people and writing drafts go on; "
                                "nothing is sent and replies wait for your hours.")
''', '''                    logger.info("Quiet hours: everything goes on except sending emails and texts.")
''')
sub(M, "                pass  # quiet hours: no sending, no replies\n", "                pass  # quiet hours: no sending\n")
sub(M, "            if not background and (sender.is_native or has_open_convos):\n",
    "            if sender.is_native or (has_open_convos and not background):  # Instantly would answer at once\n")

# --- no usage cap unless you want one --------------------------------------------------------
sub(M, "            if not await brain.is_within_budget(max_calls, max_percent=cap):\n",
    '            if engine_options.get("usage_cap") and not await brain.is_within_budget(max_calls, max_percent=cap):\n')

# --- a waiting campaign doesn't hold up writing: the Sender runs every cycle anyway ------------
sub(M, "    deployable = 0 if held else draft_campaigns\n",
    '    deployable = 0 if held or getattr(email, "provider", "") in NATIVE_PROVIDERS else draft_campaigns\n')
sub(M, '''                    state, summary.get("writable_prospects") or 0, config)
''', '''                    state, summary.get("writable_prospects") or 0, config)
                from sellbird import board
                summary["writable_prospects"] += len(await board.requested(state))
''')

# --- everyone reachable at a researched company ------------------------------------------------
sub(B, '''        prospect_id TEXT PRIMARY KEY, company_id TEXT, picture TEXT DEFAULT 'none',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
''', '''        prospect_id TEXT PRIMARY KEY, company_id TEXT, picture TEXT DEFAULT 'none',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
    from sellbird import board
    await board.ensure(db)
''')
sub(B, '''    """One person per researched company: a verified address first, then a named person, then the
    best score. Three near-identical personal emails to one company would give the game away."""
    rows = await _rows(state, f"""SELECT p.id, p.company_id FROM prospects p''',
    '''    """Everyone reachable at a researched company, verified addresses first. A general inbox only
    when no named person can be written to. Each email is written to differ (board.colleague_rule)."""
    rows = await _rows(state, f"""SELECT p.id, p.company_id, p.source FROM prospects p''')
sub(B, '''AND r.status='ready'
          AND p.company_id NOT IN (SELECT company_id FROM brand_drafts)
        ORDER BY''', '''AND r.status='ready'
        ORDER BY''')
sub(B, '''    first: dict = {}
    for r in rows:
        first.setdefault(r["company_id"], r["id"])
    return list(first.values())
''', '''    from sellbird.models.prospect import COMPANY_INBOX_SOURCE
    named = {r["company_id"] for r in rows if r["source"] != COMPANY_INBOX_SOURCE}
    named |= {r["company_id"] for r in await _rows(state, "SELECT company_id FROM brand_drafts")}
    return [r["id"] for r in rows if r["source"] != COMPANY_INBOX_SOURCE or r["company_id"] not in named]
''')
sub(B, '''          AND p.company_id NOT IN (SELECT company_id FROM brand_drafts)
          AND (r.company_id IS NULL''', '''          AND (r.company_id IS NULL''')
sub(B, '''UPDATE prospects SET status='no_tip' WHERE status='new' AND company_id IN
        (SELECT company_id FROM brand_research WHERE status='skip')""")''',
    '''UPDATE prospects SET status='no_tip' WHERE status='new' AND company_id IN
        (SELECT company_id FROM brand_research WHERE status='skip')
        AND id NOT IN (SELECT prospect_id FROM board_products WHERE requested=1)""")''')

# --- the researched email: the product you picked, and nothing a colleague already read --------
sub(B, '    d, config = _to_write(entry["dossier"], await site_views(writer.state)), writer.config\n',
    '''    from sellbird import board
    chosen, offered = await board.apply(writer.state, prospect, entry["dossier"])
    others = await board.colleagues(writer.state, prospect)
    d, config = _to_write(chosen, await site_views(writer.state)), writer.config
''')
sub(B, '            lines.append(f"- Our upcoming feature, which this recipe is part of: {_dish(e[\'name\'])}. {_timing(d)}")\n',
    '''            lines.append((f"- Our upcoming feature: {_dish(e['name'])}. The recipe above is not in it; it only shows a dish their product suits. "
                          if e.get("loose") else f"- Our upcoming feature, which this recipe is part of: {_dish(e['name'])}. ") + _timing(d))
''')
sub(B, '''    if d.get("client"):
        lines.append(f"- A past client, in these exact words''', '''    if d.get("offer"):
        lines.append(f"- What we'd like to offer them: their product {d['offer']}")
    if d.get("client"):
        lines.append(f"- A past client, in these exact words''')
sub(B, '''                   + f"\\n  2. One of them is our recipe, and it has no {kind} yet. Then that you think their product would be a lovely match for it")
''', '''                   + ("\\n  2. That you think their product would be a lovely match for it. Our recipe is one dish it goes with, not part of the feature"
                      if d["event"].get("loose") else
                      f"\\n  2. One of them is our recipe, and it has no {kind} yet. Then that you think their product would be a lovely match for it"))
''')
sub(B, '''        close = f"Ask if they would like to see {product} there."
''', '''        close = f"Ask if they would like to see {product} {d['offer']}." if d.get("offer") else f"Ask if they would like to see {product} there."
''')
sub(B, '''{await writer._feedback_block_base([prospect.id])}

Answer as a JSON array of {length}''', '''{await writer._feedback_block_base([prospect.id])}{board.colleague_rule(others, prospect.title)}

Answer as a JSON array of {length}''')
sub(B, '''                                  greeting=greeting)
        if not problems:
''', '''                                  greeting=greeting)
        alike = board.too_alike(emails[0], others, [greeting, client_line(d.get("client") or {}), _timing(d) if d.get("event") else ""])
        if alike:
            problems.append(f"Email 1 {alike}")
        if not problems:
            await board.drafted(writer.state, prospect.id, offered)
''')

# --- the Writer: the people you dragged first, and no minimum score ----------------------------
w = (root / W).read_text(encoding="utf-8")
top, tail = "        # Get prospects that haven't been contacted yet\n", "        # Batch prospects into campaign groups (by industry/title for relevance)\n"
if w.count(top) != 1 or w.count(tail) != 1:
    sys.exit("patch failed: writer selection")
start, end = w.index(top), w.index(tail)
block = w[start:end]
score = block.index("        # channels.email.min_write_score"), block.index("        # writer.require_tip: no draft")
block = block[:score[0]] + block[score[1]:]
block = re.sub(r"(?m)^( +)return$", r"\1return []", block)
w = (w[:start] + '''        from sellbird import board, brand_research
        asked = await board.requested(self.state)
        chosen = {p.id for p in asked}
        prospects_with_email = asked + [p for p in await self._who_to_write_for() if p.id not in chosen]
        if not prospects_with_email:
            return

''' + w[end:])
at = "    def _min_write_score(self) -> int:\n"
if w.count(at) != 1:
    sys.exit("patch failed: writer method")
w = w.replace(at, '    async def _who_to_write_for(self) -> list:\n        """New people the Writer may write to now."""\n'
              + block.rstrip() + "\n        return prospects_with_email\n\n" + at)
(root / W).write_text(w, encoding="utf-8")
sub(W, "        self._research_key = await brand_research.campaign_keys(self.state, prospects_with_email)\n",
    "        self._research_key = {**await board.request_keys(self.state, asked),\n"
    "                              **await brand_research.campaign_keys(self.state, prospects_with_email)}\n")
sub(W, '''            # Native providers: replace the shared template for email 1 with
''', '''            for p in prospects:
                if p.id in chosen and p.id not in self._researched:
                    await board.drafted(self.state, p.id, await board.for_person(self.state, p))

            # Native providers: replace the shared template for email 1 with
''')
sub(W, '''        text = await self._feedback_block_base(prospect_ids, context_prospects=context_prospects)
''', '''        text = await self._feedback_block_base(prospect_ids, context_prospects=context_prospects)
        try:
            from sellbird import board
            note, picked = await board.writer_note(
                self.state, list(prospect_ids or []) or [p.id for p in (context_prospects or [])])
            text += note
            if picked:
                return text
        except Exception as e:
            logger.warning(f"Writer: could not read what you picked: {e}")
''')

# --- the Sender: an unverified address waits, it doesn't fail ---------------------------------
sub(S, '''        gate = pre_send_check(
            item["to_email"], item["subject"], self._outgoing_body(item),
''', '''        if item["kind"] == "sequence" and (prospect.email_status or "guess") == "guess":
            return "pending_review", HELD_FOR_REVIEW + "the address isn't verified yet"
        gate = pre_send_check(
            item["to_email"], item["subject"], self._outgoing_body(item),
''')
sub(S, '''            if (prospect.email_status or "guess") not in sendable_email:
                skipped += 1
                continue
            if await self.state.colleague_who_replied(prospect.id):
                answered += 1     # their company already answered
''', '''            if (prospect.email_status or "guess") not in sendable_email:
                skipped += 1
                unverified += (prospect.email_status or "guess") == "guess"
                continue
            if await self.state.colleague_who_replied(prospect.id):
                answered += 1     # their company already answered
''')
sub(S, '''        answered = 0
        now = _utcnow()
        seen_emails: set[str] = set()
        window = send_window_of(self.config)
''', '''        answered = 0
        unverified = 0
        now = _utcnow()
        seen_emails: set[str] = set()
        window = send_window_of(self.config)
''')
sub(S, '''        await self.state.update_campaign(campaign.id, status="active")
        if skipped:
''', '''        if unverified and not staged:
            return  # its follow-ups are planned once the address is verified
        await self.state.update_campaign(campaign.id, status="active")
        if skipped:
''')
sub("sellbird/smtp_check.py", "AND status = 'new' AND COALESCE(email, '')", "AND status IN ('new', 'queued') AND COALESCE(email, '')")

# --- the dashboard ---------------------------------------------------------------------------
sub(D, '@app.get("/api/event-campaigns")\n', '''async def _board_state():
    state = _state()
    await state.init_db()
    from sellbird import engine_options
    from sellbird.config import load_config
    await engine_options.refresh(state)
    try:
        config = load_config()
    except Exception:
        config = None
    return state, config


@app.get("/api/board")
async def board_get(q: str = "", researched: bool = False):
    from sellbird import board
    try:
        state, config = await _board_state()
        return await board.board(state, q[:100], researched, config)
    except Exception as e:
        logger.warning(f"Board: {type(e).__name__}: {e}")
        return {"error": str(e)}


@app.get("/api/board/list/{kind}")
async def board_list(kind: str, offset: int = 0, q: str = "", researched: bool = False):
    from sellbird import board
    try:
        state, config = await _board_state()
        return await board.listing(state, kind, offset, q[:100], researched, config)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)


@app.get("/api/board/outreach/{prospect_id}")
async def board_outreach(prospect_id: str):
    from sellbird import board
    state, config = await _board_state()
    found = await board.outreach(state, prospect_id, config)
    return found or JSONResponse({"error": "There are no emails for this person."}, status_code=404)


@app.post("/api/board/move")
async def board_move(request: Request):
    """Drag to a product: asks for a draft. It never approves or sends."""
    from sellbird import board
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    try:
        state, _ = await _board_state()
        done = await board.move(state, str(body.get("prospect_id") or ""), str(body.get("product") or ""))
        return {"success": True, **done}
    except ValueError as e:
        return JSONResponse({"success": False, "message": str(e)}, status_code=409)


@app.get("/api/event-campaigns")
''')
html = (root / H).read_text(encoding="utf-8")
html, n = re.subn(r'  <div id="today-kpis">.*?</div>\n\n(?=  <div class="secs one today-secs")',
                  '  <div id="board" aria-busy="true"><span class="skel"></span><span class="skel"></span><span class="skel"></span></div>\n\n', html, flags=re.S)
if n != 1:
    sys.exit("patch failed: index.html board")
(root / H).write_text(html, encoding="utf-8")
sub(H, '      <p id="today-lede">What is waiting on you, and how the pipeline is moving.</p>\n    </div>\n',
    '      <p id="today-lede">What is waiting on you, and how the pipeline is moving.</p>\n    </div>\n    <div id="board-tools"></div>\n')
sub(H, '  <div class="secs one today-secs" id="today-secs">', '  <div class="secs today-secs" id="today-secs">')
sub(H, '<link rel="stylesheet" href="/static/app.css">\n', '<link rel="stylesheet" href="/static/app.css">\n<link rel="stylesheet" href="/static/board.css">\n')
sub(H, '<script src="/static/app.js"></script>\n', '<script src="/static/board.js"></script>\n<script src="/static/app.js"></script>\n')
sub(H, "<!-- One number over time: a chart, a range and the records behind it -->\n", '''<!-- One person's emails, opened from the board -->
<div id="outreach" class="section">
  <div class="section-head">
    <div>
      <h1 tabindex="-1">Outreach</h1>
      <p></p>
    </div>
    <div id="outreach-acts"></div>
  </div>
  <div id="outreach-body"></div>
</div>

<!-- One number over time: a chart, a range and the records behind it -->
''')
sub(A, "  log:           {place: 'today', parent: 'today'},\n",
    "  log:           {place: 'today', parent: 'today'},\n  outreach:      {place: 'today', parent: 'today'},\n")
sub(A, "  if (raw === 'person' && !_personId) return 'prospects';\n", '''  if (raw === 'person' && !_personId) return 'prospects';
  if (raw.slice(0, 9) === 'outreach/') {
    try { _outreachId = decodeURIComponent(raw.slice(9)); } catch { _outreachId = ''; }
    return _outreachId ? 'outreach' : 'today';
  }
  if (raw === 'outreach' && !_outreachId) return 'today';
''')
sub(A, "let _statKey = 'found';", "let _outreachId = '';   // whose emails the outreach screen shows\nlet _statKey = 'found';")
sub(A, "                        : id === 'stat' ? 'stat/' + _statKey : id);",
    "                        : id === 'outreach' && _outreachId ? 'outreach/' + encodeURIComponent(_outreachId)\n"
    "                        : id === 'stat' ? 'stat/' + _statKey : id);")
sub(A, "    case 'log': loadLog(); break;\n", "    case 'log': loadLog(); break;\n    case 'outreach': loadOutreach(); break;\n")
sub(A, "  loadRenameNotice();\n  loadTrend();\n", "  loadRenameNotice();\n  loadBoard();\n")
print("patched")
