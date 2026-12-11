"""Learn the owner's writing preferences from how they edit and reject drafts.

Built on the approach in "Aligning LLM Agents by Learning Latent Preference from User Edits"
(Gao et al., NeurIPS 2024, PRELUDE/CIPHER) and PROSE (2025):

1. Record. Saving an Outbox edit keeps the draft as written next to the owner's version;
   rejecting keeps the rejected draft. Each record carries its context: which email in the
   sequence, the prospect's industry, and whether it went to a named person or a general inbox.
2. Distill. Each cycle the engine turns new records into 1-3 short lessons ("Drops 'I hope
   this finds you well'"), matching them to lessons it already has.
3. Verify. A lesson applies only once enough separate edits show it (engine option
   "lesson_confirmations", 2 by default; 0 = only when the owner approves it), or when the
   owner approves or pins it in the dashboard. A newer lesson can replace an older one.
4. Retrieve. Before drafting, the Writer gets the lessons that fit this email's step,
   industry and recipient, plus up to two of the owner's own edits behind them.
5. Measure. How much the owner changes reviewed drafts, week by week, should fall.
"""
from __future__ import annotations

import difflib
import json
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger("sellbird.draft_learning")

DDL = """
CREATE TABLE IF NOT EXISTS draft_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    outbox_id TEXT DEFAULT '',
    campaign_id TEXT DEFAULT '',
    step INTEGER DEFAULT 1,
    email_kind TEXT DEFAULT '',
    old_subject TEXT DEFAULT '',
    old_body TEXT DEFAULT '',
    new_subject TEXT DEFAULT '',
    new_body TEXT DEFAULT '',
    source TEXT DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_draft_feedback_kind ON draft_feedback(kind, id);
CREATE TABLE IF NOT EXISTS draft_lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    step INTEGER DEFAULT 0,
    industry TEXT DEFAULT '',
    recipient TEXT DEFAULT '',
    status TEXT DEFAULT 'waiting',
    evidence INTEGER DEFAULT 1,
    feedback_ids TEXT DEFAULT '[]',
    replaced_by INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""
# Columns added to draft_feedback after it first shipped.
EXTRA_COLUMNS = {
    "prospect_id": "TEXT DEFAULT ''",
    "industry": "TEXT DEFAULT ''",
    "recipient": "TEXT DEFAULT ''",
    "distilled": "INTEGER DEFAULT 0",
}

APPLIED = ("active", "pinned")
STATUSES = ("waiting", "active", "pinned", "dismissed", "replaced")
MAX_LESSONS_IN_PROMPT = 10
MAX_EXAMPLES = 2
MAX_LESSON_CHARS = 220
DISTILL_PER_CYCLE = 5
CLIP = 700


async def _ensure(db) -> None:
    await db.executescript(DDL)
    async with db.execute("PRAGMA table_info(draft_feedback)") as cur:
        have = {r[1] for r in await cur.fetchall()}
    for col, decl in EXTRA_COLUMNS.items():
        if col not in have:
            await db.execute(f"ALTER TABLE draft_feedback ADD COLUMN {col} {decl}")


def _rows(cur_rows) -> list[dict]:
    return [dict(r) for r in cur_rows]


def _row_factory(db):
    import aiosqlite
    db.row_factory = aiosqlite.Row


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _same(a: str, b: str) -> bool:
    return " ".join((a or "").split()) == " ".join((b or "").split())


def change_ratio(before: str, after: str) -> float:
    """0.0 = untouched, 1.0 = entirely rewritten (word-level)."""
    a, b = (before or "").split(), (after or "").split()
    if not a and not b:
        return 0.0
    return round(1.0 - difflib.SequenceMatcher(None, a, b, autojunk=False).ratio(), 3)


def _norm_industry(text: str) -> str:
    return " ".join(str(text or "").lower().split())[:60]


async def _context(state, item: dict) -> dict:
    ctx = {"prospect_id": item.get("prospect_id", "") or "", "industry": "", "recipient": ""}
    try:
        p = await state.get_prospect(ctx["prospect_id"]) if ctx["prospect_id"] else None
    except Exception:
        p = None
    if p is not None:
        ctx["industry"] = _norm_industry(getattr(p, "industry", ""))
        ctx["recipient"] = "inbox" if getattr(p, "is_company_inbox", False) else "person"
    return ctx


async def _insert(state, values: dict) -> bool:
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    async with state._connect() as db:
        await _ensure(db)
        await db.execute(f"INSERT INTO draft_feedback ({cols}) VALUES ({marks})", tuple(values.values()))
        await db.commit()
    return True


async def record_edit(state, item: dict, new_subject: str, new_body: str, source: str = "") -> bool:
    """Keep the draft as written next to the owner's edit. Never raises."""
    old_subject, old_body = item.get("subject", "") or "", item.get("body", "") or ""
    if _same(old_subject, new_subject) and _same(old_body, new_body):
        return False
    try:
        ctx = await _context(state, item)
        return await _insert(state, {
            "kind": "edit", "outbox_id": item.get("id", ""), "campaign_id": item.get("campaign_id", ""),
            "step": int(item.get("step") or 1), "email_kind": item.get("kind", ""),
            "old_subject": old_subject, "old_body": old_body, "new_subject": new_subject,
            "new_body": new_body, "source": source, **ctx})
    except Exception as e:
        logger.warning(f"Draft learning: could not record an edit: {type(e).__name__}: {e}")
        return False


async def record_rejection(state, item: dict, source: str = "") -> bool:
    try:
        ctx = await _context(state, item)
        return await _insert(state, {
            "kind": "reject", "outbox_id": item.get("id", ""), "campaign_id": item.get("campaign_id", ""),
            "step": int(item.get("step") or 1), "email_kind": item.get("kind", ""),
            "old_subject": item.get("subject", "") or "", "old_body": item.get("body", "") or "",
            "source": source, **ctx})
    except Exception as e:
        logger.warning(f"Draft learning: could not record a rejection: {type(e).__name__}: {e}")
        return False


# --- lessons -------------------------------------------------------------------------

async def lessons(state, statuses=None) -> list[dict]:
    async with state._connect() as db:
        await _ensure(db)
        _row_factory(db)
        q = "SELECT * FROM draft_lessons"
        args: tuple = ()
        if statuses:
            q += f" WHERE status IN ({','.join('?' for _ in statuses)})"
            args = tuple(statuses)
        async with db.execute(q + " ORDER BY id", args) as cur:
            out = _rows(await cur.fetchall())
    for lesson in out:
        try:
            lesson["feedback_ids"] = json.loads(lesson.get("feedback_ids") or "[]")
        except ValueError:
            lesson["feedback_ids"] = []
    return out


def _threshold() -> int:
    from sellbird import engine_options
    return int(engine_options.get("lesson_confirmations"))


async def _promote_ready(db, threshold: int) -> int:
    if threshold <= 0:
        return 0
    cur = await db.execute(
        "UPDATE draft_lessons SET status = 'active', updated_at = ? "
        "WHERE status = 'waiting' AND evidence >= ?", (_now(), threshold))
    return cur.rowcount or 0


def _clean_lesson(text) -> str:
    text = " ".join(str(text or "").split()).strip(" -•")
    return text[:MAX_LESSON_CHARS]


def _distill_prompt(row: dict, existing: list[dict]) -> str:
    from sellbird.untrusted import UNTRUSTED_RULE, fence
    known = "\n".join(f"#{l['id']} [{l['status']}] {l['text']}" for l in existing) or "(none yet)"
    if row["kind"] == "edit":
        change = (f"OUR DRAFT (email {row['step']} of a cold sequence)\nSubject: {row['old_subject']}\n"
                  f"{row['old_body'][:2500]}\n\nTHE OWNER'S EDITED VERSION\nSubject: {row['new_subject']}\n"
                  f"{row['new_body'][:2500]}")
        task = ("The owner edited one of our cold-email drafts before approving it. Work out what the "
                "edit shows about how they want their emails written.")
    else:
        change = (f"REJECTED DRAFT (email {row['step']} of a cold sequence)\nSubject: {row['old_subject']}\n"
                  f"{row['old_body'][:2500]}")
        task = ("The owner rejected this cold-email draft outright. Work out what about it they most "
                "likely would not want in their emails.")
    rec = row.get("recipient")
    rec_text = "a general company inbox" if rec == "inbox" else "a named person" if rec == "person" else "unknown"
    rec_only = "general inboxes" if rec == "inbox" else "named people"
    return f"""{task}

Context: industry "{row.get('industry') or 'unknown'}", sent to {rec_text}.

{fence(change, "owner's draft review")}

{UNTRUSTED_RULE}

Lessons already learned (id, status, text):
{known}

Write at most 3 lessons. Each is one short imperative sentence about style or approach that
would apply to future emails to other people: length, tone, openings and sign-offs, subject
lines, the ask, words to avoid. Never a fact about this one recipient (their name, company,
products) and never a correction of a fact or typo. If the change teaches nothing reusable,
return no lessons.

For each lesson:
- "same_as": the id of an existing lesson that says the same thing, else null.
- "replaces": ids of existing lessons this one contradicts (the owner changed their mind), else [].
- "step_only": true only if it clearly applies to this email's position in the sequence alone
  (e.g. only follow-ups), else false.
- "industry_only": true only if it clearly applies to this industry alone, else false.
- "recipient_only": true only if it clearly applies only to {rec_only}, else false.

Return ONLY JSON: {{"lessons": [{{"text": "...", "same_as": null, "replaces": [], "step_only": false, "industry_only": false, "recipient_only": false}}]}}"""


async def distill(brain, state, limit: int = DISTILL_PER_CYCLE) -> dict:
    """Turn new edits and rejections into lessons. Returns counts; never raises."""
    from sellbird import engine_options
    done = {"read": 0, "new": 0, "confirmed": 0, "replaced": 0, "activated": 0}
    if not engine_options.get("learn_from_edits"):
        return done
    try:
        async with state._connect() as db:
            await _ensure(db)
            _row_factory(db)
            async with db.execute(
                "SELECT * FROM draft_feedback WHERE distilled = 0 AND email_kind != 'reply' "
                "ORDER BY id LIMIT ?", (limit,)) as cur:
                pending = _rows(await cur.fetchall())
            done["activated"] += await _promote_ready(db, _threshold())
            await db.commit()
    except Exception as e:
        logger.warning(f"Draft learning: could not read new edits: {e}")
        return done

    for row in pending:
        existing = await lessons(state, ("waiting", "active", "pinned"))
        try:
            result = await brain.think_json(_distill_prompt(row, existing), session_id="sellbird-lessons",
                                            agent="writer", task="learn_from_edits")
        except Exception as e:
            logger.warning(f"Draft learning: lesson call failed ({type(e).__name__}); will retry next cycle.")
            break
        if result is None:
            break  # brain unavailable: retry next cycle
        items = result.get("lessons") if isinstance(result, dict) else result
        items = items if isinstance(items, list) else []
        by_id = {l["id"]: l for l in existing}
        async with state._connect() as db:
            await _ensure(db)
            for item in items[:3]:
                if not isinstance(item, dict):
                    continue
                text = _clean_lesson(item.get("text"))
                if len(text) < 8:
                    continue
                same = item.get("same_as")
                same = int(same) if isinstance(same, (int, str)) and str(same).isdigit() else None
                if same in by_id:
                    lesson = by_id[same]
                    ids = list(dict.fromkeys(lesson["feedback_ids"] + [row["id"]]))
                    await db.execute(
                        "UPDATE draft_lessons SET evidence = ?, feedback_ids = ?, updated_at = ? WHERE id = ?",
                        (len(ids), json.dumps(ids), _now(), same))
                    lesson["feedback_ids"] = ids
                    done["confirmed"] += 1
                    continue
                cur = await db.execute(
                    "INSERT INTO draft_lessons (text, step, industry, recipient, status, evidence, feedback_ids) "
                    "VALUES (?, ?, ?, ?, 'waiting', 1, ?)",
                    (text, int(row["step"] or 1) if item.get("step_only") else 0,
                     row.get("industry", "") if item.get("industry_only") else "",
                     row.get("recipient", "") if item.get("recipient_only") else "",
                     json.dumps([row["id"]])))
                new_id = cur.lastrowid
                done["new"] += 1
                for old in item.get("replaces") or []:
                    if str(old).isdigit() and int(old) in by_id and by_id[int(old)]["status"] != "pinned":
                        await db.execute(
                            "UPDATE draft_lessons SET status = 'replaced', replaced_by = ?, updated_at = ? WHERE id = ?",
                            (new_id, _now(), int(old)))
                        done["replaced"] += 1
            await db.execute("UPDATE draft_feedback SET distilled = 1 WHERE id = ?", (row["id"],))
            done["activated"] += await _promote_ready(db, _threshold())
            await db.commit()
        done["read"] += 1
    return done


async def update_lesson(state, lesson_id: int, action: str, text: str = "") -> dict | None:
    """Owner actions from the dashboard: approve, pin, unpin, dismiss, restore, edit."""
    status_for = {"approve": "active", "pin": "pinned", "unpin": "active",
                  "dismiss": "dismissed", "restore": "active"}
    if action not in status_for and action != "edit":
        raise ValueError(f"unknown action: {action}")
    async with state._connect() as db:
        await _ensure(db)
        _row_factory(db)
        async with db.execute("SELECT * FROM draft_lessons WHERE id = ?", (lesson_id,)) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        row = dict(row)
        if action == "edit":
            text = _clean_lesson(text)
            if len(text) < 3:
                raise ValueError("A lesson needs some text.")
            await db.execute("UPDATE draft_lessons SET text = ?, updated_at = ? WHERE id = ?",
                             (text, _now(), lesson_id))
            row["text"] = text
        else:
            await db.execute("UPDATE draft_lessons SET status = ?, updated_at = ? WHERE id = ?",
                             (status_for[action], _now(), lesson_id))
            row["status"] = status_for[action]
        await db.commit()
        return row


# --- retrieval for the Writer --------------------------------------------------------

def _fits(lesson: dict, step, industry: str, recipient: str) -> tuple[bool, int]:
    """Whether a lesson applies to this email, and how specific the match is."""
    score = 0
    if lesson.get("step"):
        if step is not None and lesson["step"] != step:
            return False, 0
        score += 1
    if lesson.get("industry"):
        if not industry or lesson["industry"] != industry:
            return False, 0
        score += 1
    if lesson.get("recipient"):
        if not recipient or lesson["recipient"] != recipient:
            return False, 0
        score += 1
    return True, score


def _clip(text: str) -> str:
    text = (text or "").strip()
    return text if len(text) <= CLIP else text[:CLIP].rstrip() + " [...]"


async def writer_block(state, fence, step=None, industry: str = "", recipient: str = "") -> str:
    """Prompt text with the lessons that fit this email ("" when off or none).

    ``step`` is None for a whole sequence (each lesson then says which email it is for)."""
    from sellbird import engine_options
    if not engine_options.get("learn_from_edits"):
        return ""
    try:
        applied = await lessons(state, APPLIED)
    except Exception as e:
        logger.warning(f"Draft learning: could not read lessons: {e}")
        return ""
    industry = _norm_industry(industry)
    picked = []
    for lesson in applied:
        ok, score = _fits(lesson, step, industry, recipient)
        if ok:
            picked.append((lesson["status"] == "pinned", score, lesson["evidence"], lesson))
    if not picked:
        return ""
    picked.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
    chosen = [t[3] for t in picked[:MAX_LESSONS_IN_PROMPT]]

    def scope(lesson):
        if lesson.get("step") and step is None:
            return f" (email {lesson['step']} only)"
        return ""

    lines = "\n".join(f"- {l['text']}{scope(l)}" for l in chosen)
    block = (
        "\n\nOWNER'S WRITING PREFERENCES: learned from how the owner edits and rejects our drafts,\n"
        "and confirmed. Follow them. They never override the STRICT EMAIL RULES or the FACTS rule.\n"
        + lines)

    # Up to two of the owner's own edits behind these lessons, as worked examples.
    ids = []
    for lesson in chosen:
        ids.extend(lesson["feedback_ids"])
    examples = []
    if ids:
        try:
            async with state._connect() as db:
                await _ensure(db)
                _row_factory(db)
                marks = ",".join("?" for _ in ids)
                args = list(ids)
                q = f"SELECT * FROM draft_feedback WHERE kind = 'edit' AND id IN ({marks})"
                if step is not None:
                    q += " ORDER BY (step = ?) DESC, id DESC LIMIT ?"
                    args += [step, MAX_EXAMPLES]
                else:
                    q += " ORDER BY id DESC LIMIT ?"
                    args += [MAX_EXAMPLES]
                async with db.execute(q, args) as cur:
                    examples = _rows(await cur.fetchall())
        except Exception:
            examples = []
    if examples:
        shown = "\n\n---\n\n".join(
            f"Email {e['step']} as we drafted it:\nSubject: {e['old_subject']}\n{_clip(e['old_body'])}\n\n"
            f"As the owner rewrote it:\nSubject: {e['new_subject']}\n{_clip(e['new_body'])}"
            for e in examples)
        block += ("\n\nWorked examples of those preferences (the owner's own edits). Learn the style; "
                  "never copy a name, company or fact from them: they were written to other people.\n"
                  + fence(shown, "owner's past edits"))
    return block


# --- stats and housekeeping ----------------------------------------------------------

async def stats(state, weeks: int = 6) -> dict:
    """How much the owner changes reviewed drafts, week by week (0 = sent as written)."""
    since = (datetime.now(timezone.utc) - timedelta(weeks=weeks)).strftime("%Y-%m-%d %H:%M:%S")
    out = {"edits": 0, "rejections": 0, "lessons": {s: 0 for s in STATUSES}, "weeks": [],
           "threshold": _threshold()}
    try:
        async with state._connect() as db:
            await _ensure(db)
            _row_factory(db)
            async with db.execute("SELECT kind, COUNT(*) n FROM draft_feedback GROUP BY kind") as cur:
                for r in await cur.fetchall():
                    out["edits" if r["kind"] == "edit" else "rejections"] = r["n"]
            async with db.execute("SELECT status, COUNT(*) n FROM draft_lessons GROUP BY status") as cur:
                for r in await cur.fetchall():
                    out["lessons"][r["status"]] = r["n"]
            async with db.execute(
                "SELECT id, status, body, updated_at FROM outbox WHERE kind != 'reply' "
                "AND status NOT IN ('pending_review', 'cancelled') AND updated_at >= ?", (since,)) as cur:
                reviewed = _rows(await cur.fetchall())
            first_draft: dict = {}
            async with db.execute(
                "SELECT outbox_id, old_body FROM draft_feedback WHERE kind = 'edit' ORDER BY id") as cur:
                for r in await cur.fetchall():
                    first_draft.setdefault(r["outbox_id"], r["old_body"])
    except Exception as e:
        logger.debug(f"Draft learning stats failed: {e}")
        return out
    buckets: dict[str, list[float]] = {}
    for r in reviewed:
        if r["status"] == "rejected":
            change = 1.0
        elif r["id"] in first_draft:
            change = change_ratio(first_draft[r["id"]], r["body"])
        else:
            change = 0.0
        try:
            day = datetime.fromisoformat(str(r["updated_at"]).replace("Z", "").replace("T", " ")[:19])
        except ValueError:
            continue
        monday = (day - timedelta(days=day.weekday())).strftime("%Y-%m-%d")
        buckets.setdefault(monday, []).append(change)
    out["weeks"] = [{"week": w, "drafts": len(v), "avg_change": round(sum(v) / len(v), 3)}
                    for w, v in sorted(buckets.items())]
    return out


async def counts(state) -> dict:
    s = await stats(state, weeks=1)
    return {"edits": s["edits"], "rejections": s["rejections"]}


async def clear(state) -> int:
    """Forget recorded edits and every lesson except pinned ones."""
    async with state._connect() as db:
        await _ensure(db)
        a = await db.execute("DELETE FROM draft_feedback")
        b = await db.execute("DELETE FROM draft_lessons WHERE status != 'pinned'")
        await db.commit()
        return (a.rowcount or 0) + (b.rowcount or 0)
