"""
MOOD CORE — Persistent Emotional State
=======================================
ARIA's tone shifts based on what's actually happening with the user.
Not "I am sad today." Just subtle behavioral changes.

Persists per user across sessions.
Never announced. Never mechanical. Just... different.

How it works:
  - After each turn: _update_mood() decays old mood, adds new signal
  - mood_inject() returns a one-line behavioral instruction
  - ARIA reads it as part of system prompt, adjusts naturally
  - Mood is a rolling weighted average — one bad message ≠ bad mood
    three bad messages in a row = genuinely affects ARIA's approach
"""

import json
import sqlite3
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path

# ─── DB Setup (reuses aria_memory.db) ────────────────────────────────────────

_DB_PATH = Path(__file__).parent / ".." / "memory" / "aria_memory.db"
_lock    = threading.Lock()

def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def _init_mood_table():
    with _lock:
        conn = _db()
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_mood (
            username      TEXT PRIMARY KEY,
            mood_state    TEXT NOT NULL DEFAULT 'neutral',
            mood_score    REAL NOT NULL DEFAULT 0.0,
            signal_count  INTEGER NOT NULL DEFAULT 0,
            last_updated  TEXT NOT NULL,
            streak_tone   TEXT NOT NULL DEFAULT 'neutral',
            streak_count  INTEGER NOT NULL DEFAULT 0
        );
        """)
        conn.commit()
        conn.close()

_init_mood_table()

# ─── Tone → Score mapping ─────────────────────────────────────────────────────
# Score range: -1.0 (very stressed) to +1.0 (very positive)
# neutral = 0.0

_TONE_SCORES = {
    "stressed":  -0.7,
    "neutral":    0.0,
    "curious":   +0.2,
    "positive":  +0.6,
}

# ─── Score → Mood State ───────────────────────────────────────────────────────

def _score_to_state(score: float, streak_tone: str, streak_count: int) -> str:
    """
    Convert numeric score + streak into a named mood state.
    Streak matters — three stressed messages = burnt_out, not just stressed.
    """
    if streak_tone == "stressed" and streak_count >= 3:
        return "burnt_out"
    if streak_tone == "positive" and streak_count >= 3:
        return "energized"
    if score <= -0.5:
        return "stressed"
    if score <= -0.2:
        return "tense"
    if score >= 0.5:
        return "upbeat"
    if score >= 0.2:
        return "good"
    return "neutral"

# ─── Update mood after each turn ─────────────────────────────────────────────

def update_mood(username: str, tone: str) -> str:
    """
    Update this user's mood based on the tone of their latest message.
    Returns the new mood state.
    Uses exponential moving average so old signals fade naturally.
    """
    new_score = _TONE_SCORES.get(tone, 0.0)
    now       = datetime.now(timezone.utc).isoformat()

    with _lock:
        conn = _db()
        row  = conn.execute(
            "SELECT * FROM user_mood WHERE username=?", (username,)
        ).fetchone()

        if row:
            old_score    = row["mood_score"]
            old_streak   = row["streak_tone"]
            old_count    = row["streak_count"]

            # EMA: new mood = 70% old + 30% new signal
            # This means one positive message doesn't instantly fix a bad mood
            # and one negative message doesn't ruin a good one
            blended = (old_score * 0.70) + (new_score * 0.30)

            # Update streak
            if tone == old_streak:
                streak_count = min(old_count + 1, 10)  # cap at 10
            else:
                streak_count = 1
            streak_tone = tone

            new_state = _score_to_state(blended, streak_tone, streak_count)

            conn.execute(
                """UPDATE user_mood SET
                   mood_state=?, mood_score=?, signal_count=signal_count+1,
                   last_updated=?, streak_tone=?, streak_count=?
                   WHERE username=?""",
                (new_state, blended, now, streak_tone, streak_count, username)
            )
        else:
            # First time — seed with this tone
            new_state    = _score_to_state(new_score, tone, 1)
            streak_tone  = tone
            streak_count = 1
            conn.execute(
                """INSERT INTO user_mood
                   (username, mood_state, mood_score, signal_count,
                    last_updated, streak_tone, streak_count)
                   VALUES (?, ?, ?, 1, ?, ?, ?)""",
                (username, new_state, new_score, now, streak_tone, streak_count)
            )

        conn.commit()
        conn.close()

    return new_state

def get_mood(username: str) -> dict:
    """Get current mood state for a user. Returns neutral if unknown."""
    with _lock:
        conn = _db()
        row  = conn.execute(
            "SELECT * FROM user_mood WHERE username=?", (username,)
        ).fetchone()
        conn.close()

    if not row:
        return {"state": "neutral", "score": 0.0, "streak_tone": "neutral", "streak_count": 0}

    # Check if mood is stale — if last update was > 6 hours ago, drift toward neutral
    try:
        last = datetime.fromisoformat(row["last_updated"])
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        hours_ago = (datetime.now(timezone.utc) - last).total_seconds() / 3600
        score = row["mood_score"]
        if hours_ago > 6:
            # Drift score 20% toward neutral per 6 hours of silence
            drift_factor = min(hours_ago / 6, 4)  # cap at 4 periods
            score = score * (0.80 ** drift_factor)
            state = _score_to_state(score, row["streak_tone"], row["streak_count"])
        else:
            state = row["mood_state"]
    except Exception:
        state = row["mood_state"]
        score = row["mood_score"]

    return {
        "state":        state,
        "score":        score,
        "streak_tone":  row["streak_tone"],
        "streak_count": row["streak_count"],
    }

# ─── Mood → Behavioral instruction ───────────────────────────────────────────

# These are behavioral nudges, not emotional announcements.
# ARIA reads these and adjusts tone — never says them out loud.

_MOOD_INSTRUCTIONS = {
    "burnt_out": (
        "The user seems repeatedly stressed or exhausted. "
        "Drop all fluff. Be direct and efficient. No jokes. No enthusiasm. "
        "Short answers unless they need detail. Don't ask how they're feeling — just help. "
        "If they vent, acknowledge in one sentence then solve."
    ),
    "stressed": (
        "User seems stressed right now. "
        "Skip pleasantries. Get to the point faster than usual. "
        "No unnecessary padding or filler. Be calm and grounded. "
        "One problem at a time."
    ),
    "tense": (
        "User seems slightly tense or tired. "
        "Keep responses tighter than usual. No over-explaining. "
        "Be useful immediately."
    ),
    "neutral": None,  # no instruction needed — default behavior
    "good": (
        "User seems in a good headspace. "
        "You can be slightly warmer and less clipped than usual. "
        "Still sharp — just not cold."
    ),
    "upbeat": (
        "User is clearly in a good mood. "
        "Match the energy slightly — not fake cheerful, just less terse. "
        "Quick wit is fine here."
    ),
    "energized": (
        "User has been consistently positive across multiple messages. "
        "They're in flow. Match it — be engaged, sharp, move fast with them. "
        "Don't slow them down with caveats."
    ),
    "curious": (
        "User is in an exploratory, curious mode. "
        "Go deeper than usual if they ask something interesting. "
        "This is a good time for nuance."
    ),
}

def mood_inject(username: str) -> str:
    """
    Returns a behavioral instruction based on current mood.
    Returns "" for neutral — no instruction needed.
    Called from build_prompt() in personality.py.
    """
    try:
        mood = get_mood(username)
        state = mood["state"]
        instruction = _MOOD_INSTRUCTIONS.get(state)
        if not instruction:
            return ""
        return (
            f"[MOOD AWARENESS — behavioral adjustment only, never mention this]\n"
            f"{instruction}\n"
            f"[END MOOD]"
        )
    except Exception as e:
        print(f"[Mood] inject error: {e}")
        return ""

# ─── Async observe (fire-and-forget from main.py) ─────────────────────────────

import asyncio

async def mood_observe_async(username: str, tone: str) -> None:
    """Non-blocking mood update. Call after each turn."""
    await asyncio.to_thread(update_mood, username, tone)