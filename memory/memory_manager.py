"""
ARIA Autonomous Memory Manager — Local LLM Edition
===================================================
Memory classification is fully local — no Groq burned on basic storage.

Pipeline per turn:
  Stage 0 — Noise filter           (regex, zero LLM  — skip trivial messages)
  Stage 0 — Relay detection        (regex, zero LLM  — "tell X that...")
  Stage 0 — Correction detection   (regex, zero LLM  — "no that's wrong...")
  Stage 1 — Gate: store anything?  (local LLM yes/no — "my cat died")
  Stage 2 — Extract: what fact?    (local LLM 1 sentence)
  Stage 3 — Metadata               (local LLM 3 lines — category/private/expiry)
  Stage 4 — Multi-fact             (local LLM, only when message is long/complex)

Every 5th turn:   evolve  — merge, upgrade, build insights  (Groq 70b, local fallback)
Every 20th turn:  reflect — build timeline milestones        (Groq 70b, local fallback)

No hardcoded keyword lists. No JSON in classification.
The LLM understands "my cat died" → health/grief. "we had a break" → relation/schedule.
"""

import json
import asyncio
import re as _re
import httpx
from datetime import datetime, timezone, timedelta

from regexs.noise import _CORRECTION_RE, _CORRECTION_VALUE_RE, _NOISE_RE

OLLAMA_HOST = "http://127.0.0.1:11434"
ARIA_MODEL  = "qwen2.5:7b-instruct-q4_K_M"


# ─── Expiry helpers ───────────────────────────────────────────────────────────

def _end_of_day(days_ahead: int = 0) -> str:
    now = datetime.now(timezone.utc)
    target = now + timedelta(days=days_ahead)
    return target.replace(hour=23, minute=59, second=59, microsecond=0).isoformat()


# ─── Core local LLM caller ────────────────────────────────────────────────────

async def _llm(system: str, user: str, timeout: float = 20.0) -> str:
    """
    Single reusable local Ollama call.
    Short context, capped output — memory tasks are small.
    Returns raw string or empty string on any failure.
    """
    payload = {
        "model":   ARIA_MODEL,
        "stream":  False,
        "options": {
            "temperature":    0.0,
            "num_ctx":        2048,
            "repeat_penalty": 1.0,
            "num_predict":    80,   # facts and metadata are always short
        },
        "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": user},
        ],
    }
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{OLLAMA_HOST}/api/chat", json=payload)
        return resp.json().get("message", {}).get("content", "").strip()
    except httpx.TimeoutException:
        print("[MemoryMgr] Local LLM timed out")
        return ""
    except Exception as e:
        print(f"[MemoryMgr] Local LLM error: {e}")
        return ""


# ─── Groq caller — evolution + reflection ONLY ────────────────────────────────

async def _groq(messages: list, max_tokens: int = 512) -> str | None:
    """Groq 70b — used only for evolution and reflection, never classification."""
    try:
        from proxy import _call_groq
        return await _call_groq(messages=messages, max_tokens=max_tokens, temperature=0.0)
    except Exception as e:
        print(f"[MemoryMgr] Groq call failed: {e}")
        return None


# ─── JSON parser — evolution + reflection ONLY ────────────────────────────────

def _parse_json_ops(raw: str) -> list:
    """Parse a JSON array. Only called for evolution/reflection — never classification."""
    import re as _rp
    raw = _rp.sub(r"<think>.*?</think>", "", raw, flags=_rp.DOTALL).strip()
    raw = raw.replace("```json", "").replace("```", "").strip()

    lower = raw.lower()
    ai_tells = [
        "i don't have", "i cannot", "as an ai", "i'm unable",
        "i don't experience", "i apologize", "certainly",
        "i'd be happy", "as a language model",
    ]
    if any(t in lower for t in ai_tells):
        print("[MemoryMgr] LLM broke character — skipping")
        return []

    if not raw.startswith("["):
        match = _rp.search(r"\[.*\]", raw, _rp.DOTALL)
        if match:
            try:
                result = json.loads(match.group(0))
                if isinstance(result, list):
                    return result
            except json.JSONDecodeError:
                pass
        print(f"[MemoryMgr] Non-JSON: {repr(raw[:80])}")
        return []

    try:
        result = json.loads(raw)
        return result if isinstance(result, list) else []
    except json.JSONDecodeError:
        print(f"[MemoryMgr] JSON decode failed: {repr(raw[:80])}")
        return []


# ═══════════════════════════════════════════════════════════════════════════════
# STAGE 0 — FAST PATHS (regex, zero LLM)
# ═══════════════════════════════════════════════════════════════════════════════

# ─── Noise filter ─────────────────────────────────────────────────────────────


def _is_noise(msg: str) -> bool:
    s = msg.strip()
    if len(s) < 3:
        return True
    # Strip client prefix ARIA injects
    s = _re.sub(r"^\[CLIENT:.*?\]\s*", "", s).strip()
    return bool(_NOISE_RE.match(s))


# ─── Correction detection ─────────────────────────────────────────────────────


def _detect_correction(user_msg: str, username: str) -> dict | None:
    if not _CORRECTION_RE.search(user_msg):
        return None

    m = _CORRECTION_VALUE_RE.search(user_msg)
    if not m:
        fact = (
            f"{username} corrected ARIA during conversation on "
            f"{datetime.now(timezone.utc).strftime('%Y-%m-%d')}."
        )
    else:
        val = m.group(1).strip().rstrip(".,!?")
        if len(val) < 2:
            return None
        fact = f"{username} corrected ARIA: the right answer is '{val}'."

    return {"op": "store", "fact": fact, "owner": username,
            "category": "correction", "expires_at": None}


# ─── Relay detection ──────────────────────────────────────────────────────────

import re as _re_relay_fix

_RELAY_TRIGGER_RE_FIXED = _re_relay_fix.compile(
    r"\b(tell|let\s+\S+\s+know|remind|ask|warn|pass.{0,20}to|"
    r"forward|relay|send.{0,20}to|"
    r"when\s+\S+\s+(talks?|comes?\s+on|connects?|is\s+online|logs?\s+in))\b",
    _re_relay_fix.I,
)

# Quoted content extractor — handles "msg" and 'msg' and unicode quotes
_QUOTED_CONTENT_RE = _re_relay_fix.compile(
    r'["\u201c\u2018\u2019\u201d](.*?)["\u201c\u2018\u2019\u201d]',
    _re_relay_fix.I
)

# "pass this message/msg to X" pattern
_PASS_TO_RE = _re_relay_fix.compile(
    r'pass\s+(?:this\s+)?(?:message|msg|it|along)?\s*(?:to\s+)?(\w+)',
    _re_relay_fix.I
)

# "tell X that/to ..." pattern  
_TELL_RE = _re_relay_fix.compile(
    r'(?:tell|let|ask|remind|warn)\s+(\w+)\s+(?:that\s+|to\s+|about\s+)?(.{3,200})',
    _re_relay_fix.I
)


def _detect_relay_fixed(user_msg: str, username: str, known_users: list) -> dict | None:
    """
    Fixed relay detection. Handles:
    - '"u r cutie" pass this to piyush'
    - 'tell piyush that i miss him'
    - 'when piyush comes online tell him X'
    - 'pass this message to soniya: X'
    No length limit — long messages can also be relays.
    """
    if not _RELAY_TRIGGER_RE_FIXED.search(user_msg):
        return None

    lower = user_msg.lower()

    # Find target user
    target = None
    for u in known_users:
        if u.lower() != username.lower() and u.lower() in lower:
            target = u.lower()
            break

    if not target:
        return None

    # Extract content — try quoted first (most reliable)
    quoted = _QUOTED_CONTENT_RE.search(user_msg)
    if quoted:
        content = quoted.group(1).strip()
    else:
        # Try "tell X that/to <content>"
        tell_m = _TELL_RE.search(user_msg)
        if tell_m and tell_m.group(1).lower() in (target, "him", "her", "them"):
            content = tell_m.group(2).strip().rstrip(".,!?")
        else:
            # Fall back: strip routing words, use remainder as content
            stripped = _re_relay_fix.sub(
                r'\b(tell|pass|relay|forward|send|inform|let)\b.{0,15}'
                r'\b(piyush|soniya|him|her|them)\b.{0,30}'
                r'\b(that|to say|to tell|when\s+\w+\s+\w+|:\s*)?',
                '', user_msg, flags=_re_relay_fix.I
            ).strip(' .,\'"')
            content = stripped if len(stripped) >= 3 else user_msg

    if not content or len(content) < 2:
        content = user_msg  # store full message as fallback

    urgent = bool(_re_relay_fix.search(
        r'\b(urgent|asap|important|emergency|right away|immediately)\b',
        user_msg, _re_relay_fix.I
    ))

    return {
        "op":          "cross_msg",
        "to_user":     target,
        "content":     f"{username.title()} says: {content}",
        "deliver_once": True,
        "urgent":      urgent,
    }

# ═══════════════════════════════════════════════════════════════════════════════
# STAGE 1 — GATE (local LLM, yes/no)
# ═══════════════════════════════════════════════════════════════════════════════

_GATE_SYSTEM = """Decide if this message contains a fact worth storing in long-term memory.

Answer YES or NO. One word only. Nothing else.

Store YES for:
  names, ages, relationships, preferences, hobbies, projects the person is working on,
  passwords or credentials, health or medical info, emotional events (breakup, loss, grief),
  corrections to something ARIA got wrong, scheduled events, contact details,
  anything personal the user revealed about themselves or someone else.

Store NO for:
  pure greetings, one-word acknowledgements, questions directed at ARIA,
  things ARIA said, vague filler ("interesting", "really", "ok cool").

Be generous — if in doubt, YES.

One word: YES or NO"""

async def _gate(user_msg: str, username: str) -> bool:
    # Strip client prefix before sending to LLM
    clean = _re.sub(r"^\[CLIENT:.*?\]\s*", "", user_msg).strip()
    prompt = f'{username} said: "{clean[:300]}"\nStore anything?'
    raw = await _llm(_GATE_SYSTEM, prompt, timeout=10.0)
    answer = raw.strip().upper().startswith("Y")
    print(f"[MemoryMgr] Gate → {'YES' if answer else 'NO'} | {clean[:60]}")
    return answer


# ═══════════════════════════════════════════════════════════════════════════════
# STAGE 2 — EXTRACT (local LLM, one sentence)
# ═══════════════════════════════════════════════════════════════════════════════

_EXTRACT_SYSTEM = """Write ONE sentence capturing the key fact the user just revealed.

Rules:
- Third person. "Piyush prefers dark mode." not "I prefer dark mode."
- One sentence only. End with a period.
- Only what the USER revealed — not questions they asked, not ARIA's words.
- If correcting something: "Piyush corrected ARIA: the right answer is X."
- If about another person the user mentioned: name them. "Soniya is 19 years old."
- Emotional or life events count: "Piyush's cat died." "Soniya and Piyush broke up."
- If there is truly nothing factual to capture: reply with the single word NOTHING
- NEVER write "X's statement revealed" or "X mentioned that" — write the direct fact. Example: "Soniya's mother's name is Poonam Singh." not "Piyush's statement revealed that Soniya's mother's name is Poonam Singh."
- NEVER write that something "is not available", "is unknown", "is not in memory", or "is not something ARIA has" — if there is no real fact to capture, write NOTHING instead.

Just the sentence. No explanation. No preamble. No JSON."""

async def _extract(user_msg: str, username: str) -> str | None:
    clean = _re.sub(r"^\[CLIENT:.*?\]\s*", "", user_msg).strip()
    prompt = f'User ({username}) said: "{clean[:300]}"\nWhat fact did they reveal?'
    raw = await _llm(_EXTRACT_SYSTEM, prompt, timeout=12.0)
    raw = raw.strip().rstrip(" ")

    if not raw or len(raw) < 6:
        return None
    if raw.upper() == "NOTHING":
        return None
    if raw.startswith("[") or raw.startswith("{"):
        return None
    lower = raw.lower()
    if any(t in lower for t in ["as an ai", "i cannot", "i don't have", "i'm unable"]):
        return None
    if raw.endswith("?"):
        return None
    if _NEGATIVE_PATTERNS.search(raw):
        print(f"[MemoryMgr] Rejected a negative fact: {raw[:60]}")
        return None
    # Ensure ends with a period
    if not raw.endswith("."):
        raw = raw + "."

    print(f"[MemoryMgr] Extract → {raw[:80]}")
    return raw

_EXTRACT_SYSTEM_WITH_CTX = """Write ONE sentence capturing the key fact revealed.

Rules:
- Third person. "Soniya's mother's name is Poonam Singh." not "My mom is Poonam."
- One sentence only. End with a period.
- Only what the USER revealed — not questions, not ARIA's words.
- If the user gave a SHORT answer (a name, a number, one word):
    look at what ARIA said just before — that tells you what the answer IS about.
    Example: ARIA asked about Soniya's mother → user said "poonam singh"
    → Write: "Soniya's mother's name is Poonam Singh."
- Family relations: ALWAYS write "X's mother/father/brother/sister is Y" — never just the name alone.
- If about another person: name them explicitly. Never use pronouns like "her" or "his".
- Corrections: "Piyush corrected ARIA: the right answer is X."
- If there is truly nothing factual: reply NOTHING
- NEVER write "X's statement revealed" or "X mentioned that" — write the direct fact. Example: "Soniya's mother's name is Poonam Singh." not "Piyush's statement revealed that Soniya's mother's name is Poonam Singh."
- NEVER write that something "is not available", "is unknown", "is not in memory", or "is not something ARIA has" — if there is no real fact, write NOTHING instead.

Just the sentence. No explanation. No preamble. No JSON."""


async def _extract_with_context(
    user_msg:   str,
    aria_reply: str,   # ARIA's PREVIOUS reply — gives meaning to short answers
    username:   str,
) -> str | None:
    import re as _re_ctx

    clean_msg = _re_ctx.sub(r"^\[CLIENT:.*?\]\s*", "", user_msg).strip()

    # Strip think blocks and action tags from ARIA's reply
    clean_aria = _re_ctx.sub(r"<think>.*?</think>", "", aria_reply, flags=_re_ctx.DOTALL)
    clean_aria = _re_ctx.sub(r"\[ACTION:.*?\]",     "", clean_aria, flags=_re_ctx.DOTALL)
    clean_aria = _re_ctx.sub(r"\[PHONE:.*?\]",      "", clean_aria, flags=_re_ctx.DOTALL)
    clean_aria = clean_aria.strip()[:300]

    # Short answer (≤5 words) — aria_reply is essential context
    if len(clean_msg.split()) <= 5 and clean_aria:
        prompt = (
            f"ARIA just said: \"{clean_aria}\"\n"
            f"User ({username}) replied: \"{clean_msg}\"\n\n"
            f"The user's reply is a direct answer to what ARIA said.\n"
            f"What fact was just established? Write ONE third-person sentence.\n"
            f"Name ALL people involved explicitly — never use pronouns."
        )
    else:
        prompt = (
            f"User ({username}) said: \"{clean_msg[:300]}\"\n"
            f"Context — ARIA had just said: \"{clean_aria[:150]}\"\n\n"
            f"What fact did the user reveal? Write ONE third-person sentence."
        )

    raw = await _llm(_EXTRACT_SYSTEM_WITH_CTX, prompt, timeout=12.0)
    raw = raw.strip()

    if not raw or len(raw) < 6:
        return None
    if raw.upper() == "NOTHING":
        return None
    if raw.startswith("[") or raw.startswith("{"):
        return None
    lower = raw.lower()
    if any(t in lower for t in ["as an ai", "i cannot", "i don't have", "i'm unable"]):
        return None
    if raw.endswith("?"):
        return None
    if not raw.endswith("."):
        raw += "."

    print(f"[MemoryMgr] Extract (ctx) → {raw[:80]}")
    return raw

# ═══════════════════════════════════════════════════════════════════════════════
# STAGE 3 — METADATA (local LLM, 3 lines, no hardcoded rules)
# ═══════════════════════════════════════════════════════════════════════════════
# Reject facts about absence of knowledge — these are ARIA's ignorance, not user facts
_NEGATIVE_PATTERNS = _re.compile(
    r'\b(not available|unknown|not known|doesn\'t know|does not know|'
    r'isn\'t available|is unavailable|has no|have no|no information|'
    r'not in memory|not stored|not sure|unclear)\b',
    _re.I
)
_META_SYSTEM = """Given a fact about a person, answer THREE questions.
One word per answer. Exactly three lines. Nothing else.

Line 1 — CATEGORY. One word:
  general    = age, name, background, anything that doesn't fit below
  preference = what they like, dislike, enjoy, hate, find annoying, are into
  schedule   = events, meetings, trips, exams, deadlines, anything time-bound
  contact    = phone numbers, emails, addresses, where someone lives or works
  health     = illness, injury, medicine, allergy, doctor, mental health, grief, loss
  finance    = money, salary, debt, spending, budget, broke, rich, loans
  credential = passwords, wifi, logins, pins, access keys, tokens
  correction = user corrected a wrong answer ARIA gave
  game       = video games, scores, achievements, match results
  feature    = software features, bugs, code fixes, updates, releases
  relation   = relationships, breakups, family events, friendships, falling out

Line 2 — PRIVATE. Should this be private to that one person only?
  PRIVATE = sensitive or personal — health, finance, credentials, secrets,
            personal preferences, grief, relationship problems, corrections,
            anything they probably wouldn't want everyone to know
  SHARED  = general household facts, shared project info, names, ages,
            things anyone in the household would naturally know

Line 3 — EXPIRES. How long until this fact becomes irrelevant?
  NEVER    = permanent — names, preferences, relationships, credentials
  TODAY    = only relevant right now — current mood, "I'm at X right now"
  TOMORROW = relevant for a couple days — "plumber coming", "package arriving"
  WEEK     = relevant this week — "exam on Friday", "trip next Monday"
  MONTH    = relevant this month — "moving next month", "event in March"

Examples:

Fact: Piyush is broke this week.
finance
PRIVATE
WEEK

Fact: The WiFi password is nangupangu76!
credential
SHARED
NEVER

Fact: Soniya's mother's name is Poonam Singh.
general
SHARED
NEVER

Fact: Piyush's mother's name is Savita Golan.
general
SHARED
NEVER

Fact: Soniya finished the frontend today.
feature
SHARED
NEVER

Fact: Piyush's cat died.
health
PRIVATE
NEVER

Fact: Piyush and Soniya had a fight.
relation
PRIVATE
NEVER

Fact: Piyush has an exam on Friday.
schedule
PRIVATE
WEEK

Fact: Soniya is 19 years old.
general
SHARED
NEVER

Three lines. No explanation. No punctuation. No extra words."""

_EXPIRY_MAP = {
    "TODAY":    0,
    "TOMORROW": 1,
    "WEEK":     7,
    "MONTH":    30,
    "NEVER":    None,
}

_VALID_CATEGORIES = {
    "general", "preference", "schedule", "contact", "health",
    "finance", "credential", "correction", "game", "feature", "relation",
}

async def _classify_metadata(fact: str, username: str) -> dict:
    """
    Ask the local LLM for category, privacy, and expiry.
    Three lines in → three answers out.
    No JSON. No hardcoded keyword rules.
    Falls back to safe defaults on bad output.
    """
    prompt = f"Fact: {fact}\nPerson: {username}"
    raw = await _llm(_META_SYSTEM, prompt, timeout=10.0)

    lines = [l.strip().upper() for l in raw.strip().splitlines() if l.strip()]

    # Line 1 — category
    category = "general"
    if lines:
        candidate = lines[0].lower()
        if candidate in _VALID_CATEGORIES:
            category = candidate

    # Line 2 — owner
    owner = username  # default private — safer
    if len(lines) > 1 and "SHARED" in lines[1]:
        owner = "shared"

    # Line 3 — expiry
    expires_at = None
    if len(lines) > 2:
        key = lines[2].strip()
        if key in _EXPIRY_MAP:
            days = _EXPIRY_MAP[key]
            expires_at = _end_of_day(days) if days is not None else None

    print(f"[MemoryMgr] Meta → cat={category} owner={owner} exp={expires_at} | {fact[:50]}")
    return {"owner": owner, "category": category, "expires_at": expires_at}


# ═══════════════════════════════════════════════════════════════════════════════
# STAGE 4 — MULTI-FACT (local LLM, long messages only)
# ═══════════════════════════════════════════════════════════════════════════════

_MULTI_SYSTEM = """The user's message contains multiple facts about different things or people.
List each fact as a separate sentence.

Rules:
- One fact per line.
- Third person. "Piyush did X." "Soniya fixed Y."
- Facts only — no questions, not ARIA's words.
- Max 4 lines.
- If it's really just one fact, write one line.
- No numbering. No bullets. No JSON. Just sentences on separate lines.
- Emotional or life events count as facts."""

async def _extract_multi(user_msg: str, username: str) -> list[str]:
    clean = _re.sub(r"^\[CLIENT:.*?\]\s*", "", user_msg).strip()
    prompt = f'User ({username}) said: "{clean[:500]}"\nList each fact on its own line.'
    raw = await _llm(_MULTI_SYSTEM, prompt, timeout=15.0)
    if not raw:
        return []

    facts = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or len(line) < 6:
            continue
        if line.startswith("[") or line.startswith("{"):
            continue
        lower = line.lower()
        if any(t in lower for t in ["as an ai", "i cannot", "i don't"]):
            continue
        if line.upper() == "NOTHING":
            continue
        if not line.endswith("."):
            line = line + "."
        facts.append(line)

    print(f"[MemoryMgr] Multi-extract → {len(facts)} facts")
    return facts[:4]


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN LOCAL PIPELINE
# ═══════════════════════════════════════════════════════════════════════════════

async def process_memory_local(
    user_msg:       str,
    aria_reply:     str,
    username:       str,
    known_users:    list[str],
    existing_facts: list[str],
) -> list[dict]:
    """
    Fully local memory classification pipeline.
    No Groq. No JSON parsing. Focused prompts + semantic LLM understanding.

    Handles naturally phrased human messages:
      "my cat died"         → health, private, never
      "we had a break"      → relation, private, never  (or schedule if context)
      "i'm broke this week" → finance, private, week
      "plumber coming tmrw" → schedule, shared, tomorrow

    Returns list of memory ops for run_memory_ops().
    """
    ops = []

    # ── Stage 0a: Noise filter ────────────────────────────────────────────────
    if _is_noise(user_msg):
        return ops

    # ── Stage 0b: Relay detection (regex, short messages only) ───────────────
    relay_op = _detect_relay_fixed(user_msg, username, known_users)
    if relay_op:
        ops.append(relay_op)

    # ── Stage 0c: Correction detection (regex) ────────────────────────────────
    correction_op = _detect_correction(user_msg, username)
    if correction_op:
        ops.append(correction_op)
        # Don't return early — message may also contain other facts

    # ── Stage 1: Gate ─────────────────────────────────────────────────────────
    should_store = await _gate(user_msg, username)
    if not should_store:
        return ops

    # ── Multi-fact check: long message mentioning multiple people or events ───
    _multi_hint = (
        len(user_msg) > 80
        and (
            " and " in user_msg.lower()
            or any(
                u.lower() in user_msg.lower()
                for u in known_users
                if u.lower() != username.lower()
            )
        )
    )

    if _multi_hint:
        facts = await _extract_multi(user_msg, username)
        if len(facts) > 1:
            for fact in facts:
                meta = await _classify_metadata(fact, username)
                ops.append({
                    "op":        "store",
                    "fact":      fact,
                    "owner":     meta["owner"],
                    "category":  meta["category"],
                    "expires_at": meta["expires_at"],
                })
            return ops
        elif facts:
            # Only one fact found — fall through with it
            fact = facts[0]
            meta = await _classify_metadata(fact, username)
            ops.append({
                "op":        "store",
                "fact":      fact,
                "owner":     meta["owner"],
                "category":  meta["category"],
                "expires_at": meta["expires_at"],
            })
            return ops

    # ── Stage 2: Single fact extraction ───────────────────────────────────────
    fact = await _extract_with_context(user_msg, aria_reply, username)
    if not fact:
        return ops

    # ── Stage 3: Classify metadata ────────────────────────────────────────────
    meta = await _classify_metadata(fact, username)

    ops.append({
        "op":        "store",
        "fact":      fact,
        "owner":     meta["owner"],
        "category":  meta["category"],
        "expires_at": meta["expires_at"],
    })

    return ops


# ═══════════════════════════════════════════════════════════════════════════════
# EXECUTE OPERATIONS
# ═══════════════════════════════════════════════════════════════════════════════

import re as _re_nickname
_NICKNAME_RE = _re_nickname.compile(
    r"\b(call|calls|nickname|known as|referred to as|told aria to call|start calling)\b",
    _re_nickname.I,
)

async def run_memory_ops(ops: list[dict], username: str, session_id: str) -> None:
    from memory import (
        save_user_fact,
        delete_fact_by_query,
        update_fact_by_query,
        store_cross_message,
    )

    for op in ops:
        kind = op.get("op")

        if kind == "store":
            fact       = op["fact"].strip()
            owner      = op.get("owner", username)
            category   = op.get("category", "general")
            expires_at = op.get("expires_at")

            # Nickname facts must never be shared — belongs to creator only
            if owner == "shared" and _NICKNAME_RE.search(fact):
                owner = username
                print(f"[MemoryMgr] Nickname fact owner overridden → '{username}'")

            # Safety: owner must be shared or the current user
            if owner not in ("shared", username):
                owner = username

            await asyncio.to_thread(
                save_user_fact,
                fact, category, owner, username, expires_at, None, session_id,
            )
            print(f"[Memory] Stored [{owner}] ({category}) exp={expires_at}: {fact[:70]}")

        elif kind == "update":
            old   = op.get("old", "").strip()
            new   = op["new"].strip()
            owner = op.get("owner", "shared")

            if owner == "shared" and _NICKNAME_RE.search(new):
                owner = username

            await asyncio.to_thread(update_fact_by_query, old, new, owner)
            print(f"[MemoryMgr] UPDATE [{owner}]: '{old[:40]}' → '{new[:40]}'")

        elif kind == "delete":
            query   = op["query"].strip()
            owner   = op.get("owner", None)
            deleted = await asyncio.to_thread(delete_fact_by_query, query, owner)
            print(f"[MemoryMgr] DELETE: '{deleted[:60]}'")

        elif kind == "cross_msg":
            to_user      = op["to_user"].lower()
            content      = op["content"].strip()
            deliver_once = op.get("deliver_once", True)
            await asyncio.to_thread(
                store_cross_message, username, to_user, content, deliver_once,
            )
            print(f"[MemoryMgr] CROSS-MSG: {username} → {to_user}: {content[:60]}")


# ═══════════════════════════════════════════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════════════════════════════════════════

def _get_relevant_facts_sync(query: str, username: str, n: int = 30) -> list[str]:
    from memory.memory import facts_collection, _purge_expired_facts
    _purge_expired_facts()
    try:
        total = facts_collection.count()
        if total == 0:
            return []
        results = facts_collection.query(
            query_texts=[query + f" {username} name personal info"],
            n_results=min(n * 2, total),
        )
        docs  = results.get("documents", [[]])[0]
        metas = results.get("metadatas", [[]])[0]

        visible = []
        for doc, meta in zip(docs, metas):
            owner = meta.get("owner", "shared")
            if owner not in ("shared", username):
                continue
            # Don't leak nickname facts to their target
            if owner == "shared" and _NICKNAME_RE.search(doc):
                if _re_nickname.search(
                    rf"\b(call|calls|refer|referred|nickname)\b[^.]*\b{_re_nickname.escape(username)}\b",
                    doc, _re_nickname.I,
                ):
                    continue
            visible.append(doc)
            if len(visible) >= n:
                break

        return visible
    except Exception as e:
        print(f"[MemoryMgr] facts fetch error: {e}")
        return []


def _get_known_users() -> list[str]:
    import os
    from pathlib import Path

    for path in [
        Path(__file__).parent.parent / "auth.json",
        Path(__file__).parent.parent / "users.json",
        Path(__file__).parent.parent / "aria_users.json",
    ]:
        if path.exists():
            try:
                with open(path) as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return [u.strip().lower() for u in data.keys() if u.strip()]
                elif isinstance(data, list):
                    return [u.get("username", "").strip().lower() for u in data if u.get("username")]
            except Exception:
                pass

    raw = os.environ.get("ARIA_KNOWN_USERS", os.environ.get("ARIA_USER", ""))
    if raw:
        return [u.strip().lower() for u in raw.split(",") if u.strip()]

    try:
        from memory.memory import facts_collection
        results = facts_collection.get(include=["metadatas"], limit=200)
        users = set()
        for m in results.get("metadatas", []):
            owner = m.get("owner", "")
            if owner and owner != "shared":
                clean = owner.strip("<>").lower()
                if clean:
                    users.add(clean)
        return list(users)
    except Exception:
        pass

    return []


# ═══════════════════════════════════════════════════════════════════════════════
# EVOLUTION — every 5th turn (Groq 70b, local fallback)
# ═══════════════════════════════════════════════════════════════════════════════

_EVOLUTION_SYSTEM = """RESPOND WITH A JSON ARRAY ONLY. First character: [ Last character: ]
No prose. No explanation. No preamble. If nothing to do: []

You are ARIA's memory evolution engine.
Your sole job: look at EXISTING stored facts and make them smarter.

1. MERGE   — Two facts say the same thing. Combine into one sharp sentence.
2. UPGRADE — A fact is vague or under 6 words. Sharpen it.
3. BUILD   — 3+ facts reveal a pattern. Write the insight. Only if OBVIOUS.
4. PROMOTE — Fact had expiry but was confirmed again. Make it permanent.
5. DELETE  — Redundant after a merge/upgrade. Never delete without a replacement.

Operations:
{ "op": "update", "old": "old text", "new": "better sentence", "owner": "shared"|"<username>" }
{ "op": "store",  "fact": "insight", "owner": "shared"|"<username>", "category": "general", "expires_at": null }
{ "op": "delete", "query": "text to remove", "owner": "shared"|"<username>" }

Rules:
- Max 3 ops per cycle.
- Never fabricate. Never speculate.
- Never delete without a replacement in the same response.
- Never merge private facts into shared.
- Return [] if nothing genuinely needs evolving."""


async def evolve_memory(
    user_msg:   str,
    aria_reply: str,
    session_id: str,
    username:   str,
    turn_count: int,
) -> None:
    if turn_count % 5 != 0:
        return

    from memory.memory import facts_collection, _purge_expired_facts
    _purge_expired_facts()

    try:
        total = facts_collection.count()
        if total < 5:
            return

        results    = facts_collection.get(include=["documents", "metadatas"], limit=50)
        user_facts = [
            doc for doc, meta in zip(results.get("documents", []), results.get("metadatas", []))
            if meta.get("owner") in ("shared", username)
        ]

        if len(user_facts) < 5:
            return

        print(f"[Evolution] Running for {username} — {len(user_facts)} facts, turn {turn_count}")

        evo_user = (
            f"CURRENT USER: {username}\n\n"
            f"ALL THEIR FACTS:\n" + "\n".join(f"- {f}" for f in user_facts)
            + f"\n\nRECENT CONVERSATION:\n{username}: {user_msg}\nARIA: {aria_reply}"
        )

        raw = await _groq(
            messages=[
                {"role": "system", "content": _EVOLUTION_SYSTEM},
                {"role": "user",   "content": evo_user},
            ],
            max_tokens=400,
        )

        if not raw:
            print("[Evolution] Groq unavailable — trying local model")
            raw = await _llm(_EVOLUTION_SYSTEM, evo_user, timeout=30.0)

        if not raw:
            return

        ops = _parse_json_ops(raw)
        if not ops:
            print(f"[Evolution] Nothing to evolve for {username}")
            return

        print(f"[Evolution] {len(ops)} ops for {username}")
        await run_memory_ops(ops, username, session_id)
        print(f"[Evolution] Complete for {username}")

    except Exception as e:
        print(f"[Evolution] Error: {e}")


# ═══════════════════════════════════════════════════════════════════════════════
# REFLECTION — every 20th turn (Groq 70b, local fallback)
# ═══════════════════════════════════════════════════════════════════════════════

_REFLECTION_SYSTEM = """You are ARIA's reflection engine.

Look at everything ARIA knows about a person and write milestone entries
for their permanent timeline — records of who they are and what they've been through.

You will receive: user's facts, existing timeline, recent conversations.
Add 1-3 new entries. Never duplicate existing timeline entries.

Entry types:
  milestone → significant moments (finished project, big life event, demo day)
  core      → identity-level truths (how they work, what they value, who they are)
  normal    → recurring patterns and habits worth noting

Output format — JSON array only:
{ "event": "One clear sentence.", "context": "Optional detail.", "importance": "normal"|"milestone"|"core" }

Return [] if nothing new is genuinely worth adding.
Reply ONLY with a raw JSON array. No markdown, no preamble."""


async def reflect_on_user(
    user_msg:   str,
    aria_reply: str,
    session_id: str,
    username:   str,
    turn_count: int,
) -> None:
    if turn_count % 20 != 0:
        return

    from memory.memory import facts_collection, get_timeline, store_timeline_event
    from memory import retrieve_relevant_memory

    try:
        results    = facts_collection.get(include=["documents", "metadatas"], limit=100)
        user_facts = [
            doc for doc, meta in zip(results.get("documents", []), results.get("metadatas", []))
            if meta.get("owner") in ("shared", username)
        ]

        if len(user_facts) < 3:
            return

        existing_events = [e["event"] for e in get_timeline(username, limit=20)]
        recent_conv     = retrieve_relevant_memory(f"{user_msg} {aria_reply}", username, n_results=5)

        timeline_block = (
            "EXISTING TIMELINE:\n" + "\n".join(f"- {e}" for e in existing_events)
            if existing_events else "EXISTING TIMELINE: (none yet)"
        )

        print(f"[Reflection] Running for {username} at turn {turn_count}")

        ref_user = (
            f"CURRENT USER: {username}\n"
            f"CURRENT DATE: {datetime.now(timezone.utc).strftime('%Y-%m-%d %A')}\n\n"
            f"ALL THEIR FACTS:\n" + "\n".join(f"- {f}" for f in user_facts)
            + f"\n\n{timeline_block}\n\n"
            f"RECENT CONVERSATIONS:\n{recent_conv}\n\n"
            f"LATEST TURN:\n{username}: {user_msg}\nARIA: {aria_reply}"
        )

        raw = await _groq(
            messages=[
                {"role": "system", "content": _REFLECTION_SYSTEM},
                {"role": "user",   "content": ref_user},
            ],
            max_tokens=400,
        )
        if not raw:
            raw = await _llm(_REFLECTION_SYSTEM, ref_user, timeout=35.0)
        if not raw:
            return

        entries = _parse_json_ops(raw)
        if not entries:
            print(f"[Reflection] Nothing new for {username}")
            return

        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("event"):
                continue
            if any(entry["event"][:40] in e for e in existing_events):
                continue
            await asyncio.to_thread(
                store_timeline_event,
                username,
                entry["event"],
                entry.get("context"),
                entry.get("importance", "normal"),
            )

        print(f"[Reflection] Added {len(entries)} timeline entries for {username}")

    except Exception as e:
        print(f"[Reflection] Error: {e}")


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN ENTRY POINT
# ═══════════════════════════════════════════════════════════════════════════════

async def autonomous_memory_update(
    user_msg:   str,
    aria_reply: str,
    session_id: str,
    username:   str = "unknown",
) -> None:
    """
    Fire-and-forget after every conversation turn.

    Classification: fully local, zero Groq.
    Evolution  (turn % 5  == 0): Groq preferred, local fallback.
    Reflection (turn % 20 == 0): Groq preferred, local fallback.
    """
    known_users = [u for u in _get_known_users() if u != username.lower()]

    existing = await asyncio.to_thread(
        _get_relevant_facts_sync,
        f"{user_msg} {aria_reply}",
        username,
        30,
    )

    ops = await process_memory_local(
        user_msg, aria_reply, username, known_users, existing,
    )

    if ops:
        await run_memory_ops(ops, username, session_id)

    from memory.memory import get_and_increment_turn
    turn_count = await asyncio.to_thread(get_and_increment_turn, username)

    asyncio.create_task(
        evolve_memory(user_msg, aria_reply, session_id, username, turn_count)
    )
    asyncio.create_task(
        reflect_on_user(user_msg, aria_reply, session_id, username, turn_count))