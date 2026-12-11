"""Learn from how the owner edits and rejects drafts.

Every edit saved in the Outbox keeps the draft as Sellbird wrote it next to the owner's
version, and every rejection keeps the rejected draft. The Writer reads the most recent of
these before it drafts, as examples of the owner's taste. Turned on and off with the
"Learn from your edits and rejections" engine option.
"""
from __future__ import annotations

import logging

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
"""

MAX_EDITS = 6
MAX_REJECTIONS = 4
CLIP = 900


async def _ensure(db) -> None:
    await db.executescript(DDL)


def _same(a: str, b: str) -> bool:
    return " ".join((a or "").split()) == " ".join((b or "").split())


async def record_edit(state, item: dict, new_subject: str, new_body: str, source: str = "") -> bool:
    """Keep the draft as written next to the owner's edit. Never raises."""
    old_subject, old_body = item.get("subject", "") or "", item.get("body", "") or ""
    if _same(old_subject, new_subject) and _same(old_body, new_body):
        return False
    try:
        async with state._connect() as db:
            await _ensure(db)
            await db.execute(
                "INSERT INTO draft_feedback (kind, outbox_id, campaign_id, step, email_kind, "
                "old_subject, old_body, new_subject, new_body, source) VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("edit", item.get("id", ""), item.get("campaign_id", ""), int(item.get("step") or 1),
                 item.get("kind", ""), old_subject, old_body, new_subject, new_body, source))
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"Draft learning: could not record an edit: {type(e).__name__}: {e}")
        return False


async def record_rejection(state, item: dict, source: str = "") -> bool:
    try:
        async with state._connect() as db:
            await _ensure(db)
            await db.execute(
                "INSERT INTO draft_feedback (kind, outbox_id, campaign_id, step, email_kind, "
                "old_subject, old_body, source) VALUES (?,?,?,?,?,?,?,?)",
                ("reject", item.get("id", ""), item.get("campaign_id", ""), int(item.get("step") or 1),
                 item.get("kind", ""), item.get("subject", "") or "", item.get("body", "") or "", source))
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"Draft learning: could not record a rejection: {type(e).__name__}: {e}")
        return False


async def recent(state, kind: str, limit: int) -> list[dict]:
    try:
        async with state._connect() as db:
            await _ensure(db)
            db.row_factory = __import__("aiosqlite").Row
            async with db.execute(
                "SELECT * FROM draft_feedback WHERE kind = ? AND email_kind != 'reply' "
                "ORDER BY id DESC LIMIT ?", (kind, limit)) as cur:
                return [dict(r) for r in await cur.fetchall()]
    except Exception as e:
        logger.debug(f"Draft learning: read failed: {e}")
        return []


async def counts(state) -> dict:
    try:
        async with state._connect() as db:
            await _ensure(db)
            async with db.execute("SELECT kind, COUNT(*) FROM draft_feedback GROUP BY kind") as cur:
                rows = await cur.fetchall()
        got = {k: n for k, n in rows}
        return {"edits": got.get("edit", 0), "rejections": got.get("reject", 0)}
    except Exception:
        return {"edits": 0, "rejections": 0}


async def clear(state) -> int:
    async with state._connect() as db:
        await _ensure(db)
        cur = await db.execute("DELETE FROM draft_feedback")
        await db.commit()
        return cur.rowcount


def _clip(text: str) -> str:
    text = (text or "").strip()
    return text if len(text) <= CLIP else text[:CLIP].rstrip() + " [...]"


async def writer_block(state, fence) -> str:
    """Prompt text with the owner's recent edits and rejections ("" when off or none)."""
    from sellbird import engine_options
    if not engine_options.get("learn_from_edits"):
        return ""
    edits = await recent(state, "edit", MAX_EDITS)
    rejects = await recent(state, "reject", MAX_REJECTIONS)
    if not (edits or rejects):
        return ""
    parts = []
    for n, e in enumerate(edits, 1):
        parts.append(
            f"EDIT {n} (email {e.get('step') or 1} of a sequence)\n"
            f"As we drafted it:\nSubject: {e['old_subject']}\n{_clip(e['old_body'])}\n\n"
            f"As the owner rewrote it:\nSubject: {e['new_subject']}\n{_clip(e['new_body'])}")
    for n, r in enumerate(rejects, 1):
        parts.append(
            f"REJECTED {n} (email {r.get('step') or 1}): the owner threw this draft away\n"
            f"Subject: {r['old_subject']}\n{_clip(r['old_body'])}")
    return (
        "\n\nHOW THE OWNER REWRITES OUR DRAFTS: recent drafts, newest first, next to the owner's\n"
        "edited version, plus drafts the owner rejected outright. Study what they change: length,\n"
        "tone, openings, what they cut or add, how they ask, the subject lines they prefer. Write\n"
        "this email the way the owner's edits show, and avoid what the rejected drafts do.\n"
        "Never copy a name, company or fact from these examples into this email: they were\n"
        "written to other people. They never override the STRICT EMAIL RULES or the FACTS rule.\n"
        + fence("\n\n---\n\n".join(parts), "owner's past edits")
    )
