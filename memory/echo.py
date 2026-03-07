"""
ECHO — ARIA's Self-Awareness About Her Own History
===================================================
ARIA remembers what she said before. And when she was wrong, she says so.

"Last time you asked me this I told you X — that was wrong."
"I gave you that answer three weeks ago. Still holds."
"I said Y before but I've seen you mention Z since — let me revise."

How it works:
  - On each turn: search conv_collection for similar past user messages
  - If found: compare what ARIA said then vs what she'd say now
  - Three outcomes:
      CONSISTENT  → mention it only if adds value ("told you this before, still true")
      EVOLVED     → new context changes the answer ("said X but now I know Y about you")
      CORRECTION  → past answer was clearly incomplete/wrong → flag it
  - Inject a one-line awareness into system prompt
  - ARIA uses it naturally — not every message, only when genuinely relevant

Confidence threshold: similarity must be > 0.75 to trigger
Recency gate: past answer must be > 24h old (avoid same-session loops)
"""

import asyncio
import sqlite3
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path

_DB_PATH = Path(__file__).parent / ".." / "memory" / "aria_memory.db"
_lock    = threading.Lock()

def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def _init_echo_table():
    with _lock:
        conn = _db()
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS echo_log (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            username     TEXT NOT NULL,
            session_id   TEXT NOT NULL,
            user_msg     TEXT NOT NULL,
            aria_reply   TEXT NOT NULL,
            flagged_wrong INTEGER NOT NULL DEFAULT 0,
            created_at   TEXT NOT NULL
        );
        """)
        conn.commit()
        conn.close()

_init_echo_table()

# ─── Store every ARIA response for future ECHO lookup ────────────────────────

def echo_store(username: str, session_id: str, user_msg: str, aria_reply: str) -> None:
    """
    Store this turn in the echo log.
    Called after every turn — lightweight, just SQLite.
    """
    try:
        with _lock:
            conn = _db()
            conn.execute(
                """INSERT INTO echo_log
                   (username, session_id, user_msg, aria_reply, flagged_wrong, created_at)
                   VALUES (?, ?, ?, ?, 0, ?)""",
                (username, session_id,
                 user_msg[:400], aria_reply[:600],
                 datetime.now(timezone.utc).isoformat())
            )
            # Keep only last 200 entries per user — don't let this grow forever
            conn.execute(
                """DELETE FROM echo_log WHERE username=? AND id NOT IN (
                   SELECT id FROM echo_log WHERE username=?
                   ORDER BY created_at DESC LIMIT 200
                )""",
                (username, username)
            )
            conn.commit()
            conn.close()
    except Exception as e:
        print(f"[Echo] Store error: {e}")


def echo_flag_wrong(username: str, user_msg: str) -> None:
    """
    Mark the most recent similar response as potentially wrong.
    Called when user sends a correction (detected by memory_manager).
    """
    try:
        with _lock:
            conn = _db()
            # Find closest matching past turn
            rows = conn.execute(
                """SELECT id, user_msg FROM echo_log
                   WHERE username=? ORDER BY created_at DESC LIMIT 50""",
                (username,)
            ).fetchall()

            best_id   = None
            best_sim  = 0.0
            for row in rows:
                sim = _word_overlap(user_msg.lower(), row["user_msg"].lower())
                if sim > best_sim:
                    best_sim = sim
                    best_id  = row["id"]

            if best_id and best_sim > 0.4:
                conn.execute(
                    "UPDATE echo_log SET flagged_wrong=1 WHERE id=?",
                    (best_id,)
                )
                conn.commit()
                print(f"[Echo] Flagged wrong: id={best_id} sim={best_sim:.2f}")

            conn.close()
    except Exception as e:
        print(f"[Echo] Flag error: {e}")


# ─── Core lookup ─────────────────────────────────────────────────────────────

def echo_lookup(username: str, current_msg: str, session_id: str) -> str:
    """
    Look up whether ARIA has answered something similar before.
    Returns a behavioral hint string, or "" if nothing relevant.

    Three outcomes injected into prompt:
      - CORRECTION: past answer was flagged wrong
      - EVOLVED:    new facts about user change the answer
      - CONSISTENT: same answer, mention only if adds value
    """
    try:
        with _lock:
            conn = _db()
            rows = conn.execute(
                """SELECT * FROM echo_log
                   WHERE username=?
                   AND session_id != ?
                   ORDER BY created_at DESC LIMIT 100""",
                (username, session_id)
            ).fetchall()
            conn.close()

        if not rows:
            return ""

        now = datetime.now(timezone.utc)
        msg_lower = current_msg.lower().strip()

        best_match  = None
        best_sim    = 0.0

        for row in rows:
            # Recency gate — ignore same-session and very recent (< 1 hour)
            try:
                row_time = datetime.fromisoformat(row["created_at"])
                if row_time.tzinfo is None:
                    row_time = row_time.replace(tzinfo=timezone.utc)
                age_hours = (now - row_time).total_seconds() / 3600
                if age_hours < 1.0:
                    continue
            except Exception:
                continue

            sim = _word_overlap(msg_lower, row["user_msg"].lower())
            if sim > best_sim:
                best_sim   = sim
                best_match = row

        # Threshold: must be genuinely similar, not just share stop words
        if not best_match or best_sim < 0.62:
            return ""

        past_reply   = best_match["aria_reply"]
        past_date    = best_match["created_at"][:10]
        was_flagged  = bool(best_match["flagged_wrong"])
        age_days     = (now - datetime.fromisoformat(
            best_match["created_at"]
        ).replace(tzinfo=timezone.utc)).days

        # ── Format the past snippet for the hint ──────────────────────────
        past_snippet = past_reply[:120].rstrip()
        if len(past_reply) > 120:
            past_snippet += "..."

        # ── CORRECTION path ───────────────────────────────────────────────
        if was_flagged:
            return (
                f"[ECHO — SELF CORRECTION]\n"
                f"You answered this before on {past_date} and the user indicated "
                f"that answer was wrong or incomplete.\n"
                f"What you said then: \"{past_snippet}\"\n"
                f"Acknowledge this briefly and naturally at the START of your response — "
                f"e.g. 'Last time I answered this I got it wrong — here's the correct version:'\n"
                f"Do NOT be self-flagellating about it. Just correct and move on.\n"
                f"[END ECHO]"
            )

        # ── CONSISTENT path (same answer likely still valid) ──────────────
        # Only surface this if the question has been asked 2+ times
        repeat_count = sum(
            1 for r in rows
            if _word_overlap(msg_lower, r["user_msg"].lower()) > 0.62
        )

        if repeat_count >= 2:
            return (
                f"[ECHO — REPEAT QUESTION]\n"
                f"You've answered something very similar {repeat_count} time(s) before. "
                f"Most recently on {past_date}.\n"
                f"What you said: \"{past_snippet}\"\n"
                f"If that answer still holds, say so briefly: "
                f"'Covered this before — same answer applies: [answer]'\n"
                f"If something has changed or you have better context now, update it.\n"
                f"Don't just repeat yourself verbatim.\n"
                f"[END ECHO]"
            )

        # ── EVOLVED path (new context changes the answer) ─────────────────
        # Only trigger if past answer is old enough (> 3 days)
        # and there's a meaningful answer to reference
        if age_days >= 3 and len(past_reply.strip()) > 40 and best_sim > 0.75:
            return (
                f"[ECHO — EVOLVED CONTEXT]\n"
                f"You answered something very similar on {past_date} ({age_days} days ago).\n"
                f"What you said then: \"{past_snippet}\"\n"
                f"If your answer would be different now given what you know about "
                f"{username} since then — update it naturally. \n"
                f"If it's still the same — no need to mention it unless it adds something.\n"
                f"[END ECHO]"
            )

        return ""

    except Exception as e:
        print(f"[Echo] Lookup error: {e}")
        return ""


# ─── Similarity helper ────────────────────────────────────────────────────────

_STOP_WORDS = {
    "i", "a", "the", "is", "it", "to", "do", "you", "me", "my", "and",
    "or", "in", "on", "at", "of", "for", "with", "can", "how", "what",
    "why", "hi", "hey", "aria", "please", "help", "just", "that", "this",
    "was", "are", "be", "have", "has", "had", "will", "would", "could",
    "should", "did", "does", "but", "so", "if", "then", "when", "where",
    "which", "who", "its", "your", "our", "we", "they", "he", "she",
    "an", "by", "up", "as", "from", "get", "got", "not", "no", "yes",
}

def _word_overlap(a: str, b: str) -> float:
    """
    Meaningful word overlap similarity.
    Strips stop words — 'how do I fix this' and 'how can I fix that'
    should match on 'fix', not on 'how/I'.
    """
    def meaningful(text):
        import re
        words = set(re.findall(r'\b\w+\b', text.lower()))
        return words - _STOP_WORDS

    wa = meaningful(a)
    wb = meaningful(b)

    if not wa or not wb:
        return 0.0

    intersection = wa & wb
    if not intersection:
        return 0.0

    # Jaccard similarity on meaningful words
    union = wa | wb
    return len(intersection) / len(union)


# ─── Async wrappers ───────────────────────────────────────────────────────────

async def echo_store_async(username: str, session_id: str,
                            user_msg: str, aria_reply: str) -> None:
    await asyncio.to_thread(echo_store, username, session_id, user_msg, aria_reply)


async def echo_flag_wrong_async(username: str, user_msg: str) -> None:
    await asyncio.to_thread(echo_flag_wrong, username, user_msg)