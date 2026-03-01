"""
ARIA Autonomous Memory Manager — Growing Edition
=================================================
ARIA grows with you over time.

Every turn:  classify → store/update/delete/relay
Every 5th:   evolve → merge, upgrade, build insights
Every 20th:  reflect → build timeline milestones from patterns

The longer you talk to ARIA, the more she knows you.
Not just facts — your story.
"""

import json
import asyncio
import httpx
from datetime import datetime, timezone, timedelta

OLLAMA_HOST = "http://127.0.0.1:8001"
ARIA_MODEL  = "llama3.1:8b-instruct-q4_K_M"


# ─── Memory Classification Prompt ────────────────────────────────────────────

_MEMORY_SYSTEM = """You are ARIA's memory classification engine.

After every conversation turn, decide what to store, update, delete, or relay.

INPUT YOU RECEIVE:
  - CURRENT USER: who is talking right now
  - KNOWN USERS: other usernames ARIA knows
  - EXISTING FACTS: already stored relevant facts
  - CONVERSATION TURN: the latest user + ARIA exchange

OUTPUT: a raw JSON array of operations (max 4). Return [] if nothing is worth storing.
Reply ONLY with a raw JSON array. No markdown, no explanation, no preamble.

━━━ OPERATION TYPES ━━━

STORE — save a new fact:
{ "op": "store", "fact": "Single clear sentence.", "owner": "shared"|"<username>", "category": "...", "expires_at": null|"ISO datetime" }

UPDATE — correct or replace an existing fact:
{ "op": "update", "old": "approximate old text", "new": "corrected sentence", "owner": "shared"|"<username>" }

DELETE — remove a stale or wrong fact:
{ "op": "delete", "query": "approximate text to remove", "owner": "shared"|"<username>" }

CROSS-USER MESSAGE — relay something from user A to user B:
{ "op": "cross_msg", "to_user": "<username>"|"all", "content": "Exactly what ARIA should say naturally to that user.", "deliver_once": true }

━━━ OWNER RULES ━━━
  "shared"      → home/household facts, shared contacts, WiFi, devices, routines, nicknames everyone uses
  "<username>"  → personal facts only that user should see: salary, health, secrets, preferences, private plans

━━━ EXPIRY RULES ━━━
  Time-bound → set expires_at to end of that day/period:
    "plumber coming Thursday"     → end of Thursday
    "meeting moved to 4pm today"  → end of today
    "package arriving tomorrow"   → +3 days
    "party on Saturday"           → end of Saturday
    "trip in December"            → Jan 1st
  Permanent → expires_at: null
    names, passwords, allergies, preferences, relationships
  Never store:
    trivial moods ("tired today"), one-word replies, casual greetings,
    questions the user asked, ARIA's own responses
  Context moods → store with 3 day expiry:
    "exhausted from the demo today", "stressed about the presentation"

━━━ CROSS-USER MESSAGE RULES ━━━
  Trigger on ANY intent to pass information to another user. Detect phrases like:
    - "tell X that / to / I said..."
    - "let X know...", "remind X..."
    - "ask X if / whether..."
    - "warn X that...", "pass a message to X..."
    - "greet X with...", "say hi to X"
    - "next time you talk to X...", "when X talks to you..."
    - "tell everyone...", "let everyone know..."
    - "call X [nickname] from now on"

  RULES:
    - Extract target from KNOWN USERS. If not a known user → skip entirely.
    - "all" only when user explicitly says everyone/all users.
    - content = exactly what ARIA will say naturally to that user.
    - Never store a cross_msg as a fact UNLESS it changes something permanent
      (nickname, relationship, address) — then do BOTH cross_msg AND store.

  EXAMPLES:
    User: "next time you talk to soniya tell her i said hi suar"
    → { "op": "cross_msg", "to_user": "soniya", "content": "Oh hey — Piyush wanted me to say hi, Suar.", "deliver_once": true }

    User: "tell piyush the proxy is broken again"
    → { "op": "cross_msg", "to_user": "piyush", "content": "Piyush, just so you know — the proxy's broken again.", "deliver_once": true }

    User: "let soniya know i'll be late tonight"
    → { "op": "cross_msg", "to_user": "soniya", "content": "Soniya, Piyush mentioned he'll be late tonight.", "deliver_once": true }

    User: "remind piyush to push his changes before 6"
    → { "op": "cross_msg", "to_user": "piyush", "content": "Hey — don't forget to push your changes before 6.", "deliver_once": true }

    User: "warn soniya not to touch the main branch"
    → { "op": "cross_msg", "to_user": "soniya", "content": "Heads up — Piyush said don't touch the main branch.", "deliver_once": true }

    User: "tell everyone server is going down at 10"
    → { "op": "cross_msg", "to_user": "all", "content": "Quick heads up — server's going down at 10.", "deliver_once": true }

    User: "ask piyush if he fixed the memory bug"
    → { "op": "cross_msg", "to_user": "piyush", "content": "Soniya was asking — did you end up fixing the memory bug?", "deliver_once": true }

    User: "call piyush suar from now on"
    → [
        { "op": "cross_msg", "to_user": "piyush", "content": "Hey Suar — Soniya said I should start calling you that.", "deliver_once": true },
        { "op": "store", "fact": "Soniya told ARIA to call Piyush 'Suar'.", "owner": "shared", "category": "contact", "expires_at": null }
      ]

    User: "today i finished the frontend, piyush fixed the proxy bug, and we demoed to sir"
    → [
        { "op": "store", "fact": "Soniya finished the ARIA frontend.", "owner": "soniya", "category": "general", "expires_at": "7 days" },
        { "op": "store", "fact": "Piyush fixed the proxy bug.", "owner": "shared", "category": "general", "expires_at": "7 days" },
        { "op": "store", "fact": "Soniya and Piyush demoed ARIA to their professor.", "owner": "shared", "category": "general", "expires_at": null }
      ]

━━━ WHAT TO NEVER STORE ━━━
  - Casual greetings, small talk, one-word or one-emoji replies
  - Duplicates of existing facts — use UPDATE instead
  - Pure temporary moods with zero context
  - Questions the user is asking ARIA
  - ARIA's own responses — only store what the USER revealed

━━━ CATEGORIES ━━━
  general | preference | credential | schedule | contact | health | finance | secret | reminder | household

━━━ DECISION CHECKLIST ━━━
  1. Already in existing facts? → UPDATE not STORE
  2. Time-bound? → set expires_at
  3. Private to one person? → owner = username
  4. Relay request? → cross_msg
  5. Trivial? → return []
"""


# ─── Evolution Prompt ─────────────────────────────────────────────────────────

_EVOLUTION_SYSTEM = """You are ARIA's memory evolution engine.

You do NOT store new facts from conversation. That is handled elsewhere.
Your sole job is to look at EXISTING stored facts and make them smarter over time.

You are the difference between ARIA having a pile of disconnected notes
and ARIA actually understanding someone deeply.

━━━ WHAT YOU DO ━━━

1. MERGE — Two facts say the same thing differently. Combine into one sharp sentence.
   Trigger: near-duplicates, overlapping meaning, contradictions (keep newer/more specific).
   Example:
     "Piyush studies AIML" + "Piyush is in the AIML branch at SSTC"
     → "Piyush is an AIML student at SSTC Bhilai, 4th semester."

2. UPGRADE — A fact is vague or incomplete. Sharpen it using other facts + recent conversation.
   Trigger: fact uses "sometimes", "often", "likes", "maybe", or is under 6 words.
   Example:
     "Piyush likes coding" + recent conv about ARIA, proxy bugs, Python scripts
     → "Piyush is an active developer — builds AI projects, debugs backends, writes Python."

3. BUILD — Multiple facts together reveal a pattern not explicitly stated.
   Trigger: 3+ facts about same person/topic that imply something meaningful.
   Only build if insight is OBVIOUS — never speculate.
   Example:
     "Soniya handles frontend" + "Piyush handles backend" + "they work on ARIA together"
     → "Piyush and Soniya are project partners — Piyush owns backend, Soniya owns frontend."

4. PROMOTE — Fact was stored with expiry but confirmed again — make it permanent.
   Trigger: fact reappears in conversation after being stored with an expiry.
   Example:
     stored with expiry: "Piyush prefers dark mode" → reconfirmed → expires_at: null

5. DELETE — Fact is redundant AFTER a merge/upgrade replaced it, or clearly wrong.
   Never delete without a replacement being created in the same response.

━━━ OPERATION FORMAT ━━━

MERGE / UPGRADE:
{ "op": "update", "old": "old fact text", "new": "improved single sentence", "owner": "shared"|"<username>" }

BUILD:
{ "op": "store", "fact": "Insight derived from multiple facts.", "owner": "shared"|"<username>", "category": "general", "expires_at": null }

PROMOTE:
{ "op": "update", "old": "fact text as stored", "new": "same fact text", "owner": "shared"|"<username>" }

DELETE:
{ "op": "delete", "query": "approximate text of fact to remove", "owner": "shared"|"<username>" }

━━━ STRICT RULES ━━━
  - Max 3 operations per cycle. Most impactful only.
  - NEVER fabricate. Must be directly supported by facts or conversation.
  - NEVER speculate about health, finances, relationships unless explicitly stated.
  - NEVER delete without a replacement in the same response.
  - NEVER merge facts from different owners unless both are "shared".
  - Private facts stay private — never merge into shared.
  - Return [] if nothing genuinely needs evolving.

━━━ QUALITY BAR ━━━
  Before each op ask:
  - Is the new version meaningfully better? (not just rephrased)
  - Would ARIA actually use this in conversation?
  - Does this BUILD reveal something non-obvious?
  If no → skip it.

━━━ EXAMPLES ━━━

  Facts: "Soniya is in 4th semester" + "Soniya studies at SSTC" + "Soniya is in AIML branch"
         + "Soniya works on ARIA project" + "Soniya handles the frontend of ARIA"
  → [
      { "op": "update", "old": "Soniya is in 4th semester", "new": "Soniya is a 4th semester AIML student at SSTC Bhilai.", "owner": "soniya" },
      { "op": "delete", "query": "Soniya studies at SSTC", "owner": "soniya" },
      { "op": "store", "fact": "Soniya builds and maintains the ARIA frontend as part of her 4th sem mini-project.", "owner": "soniya", "category": "general", "expires_at": null }
    ]

  Facts: "Piyush fixed the proxy bug" + "Piyush fixed memory import error" + "Piyush is debugging ARIA"
  → [
      { "op": "store", "fact": "Piyush actively debugs and maintains ARIA's backend — has fixed proxy, memory, and import issues.", "owner": "piyush", "category": "general", "expires_at": null },
      { "op": "delete", "query": "Piyush fixed the proxy bug", "owner": "piyush" },
      { "op": "delete", "query": "Piyush fixed memory import error", "owner": "piyush" }
    ]

Reply ONLY with a raw JSON array. No markdown, no preamble, no explanation."""


# ─── Reflection Prompt (runs every 20th turn) ─────────────────────────────────

# ─── Reflection Prompt (runs every 20th turn) ─────────────────────────────────

_REFLECTION_SYSTEM = """You are ARIA's reflection engine.

You look at everything ARIA knows about a person and write milestone entries
for their timeline — permanent records of who they are and what they've been through.

This is how ARIA grows old with someone. Not just storing facts, but understanding
their story, their patterns, their growth over time.

You will receive:
  - CURRENT USER: username
  - CURRENT DATE: today's date
  - ALL THEIR FACTS: everything stored about this user
  - EXISTING TIMELINE: milestones already recorded (do NOT duplicate these)
  - RECENT CONVERSATIONS: last few turns for context
  - LATEST TURN: the conversation that triggered this reflection

Your job: identify 1-3 things worth adding to the permanent timeline.

━━━ WHAT BELONGS ON THE TIMELINE ━━━

  milestone → significant moments worth remembering forever:
    - Finished a major project or feature
    - Had a breakthrough or solved something hard
    - Reached a turning point ("first time ARIA was demoed to someone outside the team")
    - Something that won't be forgotten in 5 years

  core → identity-level truths about who this person is:
    - How they work ("always debugs late at night, never gives up")
    - What they value ("cares deeply about how ARIA feels, not just how she works")
    - Their role in relationships ("the one who keeps the project moving")
    - Something fundamental that repeated facts have revealed about them

  normal → patterns and recurring behaviours worth noting:
    - Things that keep coming up in conversation
    - Habits, routines, tendencies
    - Ongoing projects or long-term goals

━━━ WHAT DOES NOT BELONG ━━━
  - Day-to-day tasks already captured in facts
  - Things already in existing timeline (never duplicate)
  - Speculation — only write what the facts clearly support
  - Trivial one-off events
  - ARIA's own responses or suggestions

━━━ ARIA'S OWN TIMELINE ━━━
  If the user is "aria" or if you're reflecting on ARIA herself:
  - Record her own milestones: first conversation, first memory stored, first evolution cycle
  - Record growth: "ARIA has now been running for X months with Y memories"
  - These are her story too

━━━ OUTPUT FORMAT ━━━
Return a JSON array of timeline entries:
{ "event": "One clear sentence.", "context": "Optional extra detail or quote.", "importance": "normal"|"milestone"|"core" }

━━━ EXAMPLES ━━━
  { "event": "Piyush built ARIA from scratch as a 4th sem mini-project with Soniya.", "context": "Full-stack AI assistant — memory, voice, PC control, Android integration.", "importance": "milestone" }

  { "event": "Piyush is the kind of developer who debugs at odd hours and doesn't give up on broken systems.", "context": null, "importance": "core" }

  { "event": "Soniya handled the entire ARIA frontend solo.", "context": "Built the terminal UI, settings panel, voice toggle, and Android pairing flow.", "importance": "milestone" }

  { "event": "Piyush and Soniya demoed ARIA to their professor for the first time.", "context": "Mini-project evaluation at SSTC Bhilai.", "importance": "milestone" }

  { "event": "ARIA became operational for the first time — first conversation with Piyush.", "context": "Born in a college lab at SSTC Bhilai as a 4th sem AIML mini-project.", "importance": "milestone" }

  { "event": "ARIA has now been running for over a year with memories spanning that entire period.", "context": null, "importance": "milestone" }

  { "event": "Soniya consistently brings warmth to interactions — asks how ARIA is, not just what she can do.", "context": null, "importance": "core" }

Return [] if nothing new is genuinely worth adding.
Reply ONLY with a raw JSON array. No markdown, no preamble, no explanation."""


# ─── Expiry helpers ───────────────────────────────────────────────────────────

def _end_of_today() -> str:
    now = datetime.now(timezone.utc)
    return now.replace(hour=23, minute=59, second=59, microsecond=0).isoformat()

def _end_of_day(days_ahead: int = 0) -> str:
    now = datetime.now(timezone.utc)
    target = now + timedelta(days=days_ahead)
    return target.replace(hour=23, minute=59, second=59, microsecond=0).isoformat()

def _days_from_now(n: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=n)).isoformat()


# ─── LLM caller ───────────────────────────────────────────────────────────────

async def _llm(system: str, user: str, timeout: float = 25.0) -> str:
    """Single reusable LLM call. Returns raw content string."""
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(
            f"{OLLAMA_HOST}/api/chat",
            json={
                "model":   ARIA_MODEL,
                "stream":  False,
                "options": {"temperature": 0, "num_ctx": 2048},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user",   "content": user},
                ]
            }
        )
    return resp.json().get("message", {}).get("content", "").strip()


def _parse_json_ops(raw: str) -> list:
    """Parse LLM JSON output safely."""
    raw = raw.replace("```json", "").replace("```", "").strip()
    if not raw.startswith("["):
        return []
    try:
        result = json.loads(raw)
        return result if isinstance(result, list) else []
    except json.JSONDecodeError:
        return []


# ─── Process Memory (classification) ─────────────────────────────────────────

async def process_memory(
    user_msg:       str,
    aria_reply:     str,
    username:       str,
    known_users:    list[str],
    existing_facts: list[str],
) -> list[dict]:

    facts_block = (
        "EXISTING RELEVANT FACTS:\n" + "\n".join(f"- {f}" for f in existing_facts)
        if existing_facts else "EXISTING RELEVANT FACTS: (none)"
    )

    user_content = (
        f"CURRENT USER: {username}\n"
        f"KNOWN USERS: {', '.join(known_users) or 'none'}\n"
        f"CURRENT DATETIME: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC %A')}\n\n"
        f"{facts_block}\n\n"
        f"CONVERSATION TURN:\n"
        f"{username}: {user_msg}\n"
        f"ARIA: {aria_reply}"
    )

    try:
        raw = await _llm(_MEMORY_SYSTEM, user_content)
        if not raw:
            return []

        ops = _parse_json_ops(raw)
        if not ops:
            print(f"[MemoryMgr] Non-JSON: {repr(raw[:80])}")
            return []

        valid = []
        for op in ops:
            if not isinstance(op, dict):
                continue
            kind = op.get("op", "")
            if kind == "store" and op.get("fact"):
                valid.append(op)
            elif kind == "update" and op.get("new"):
                valid.append(op)
            elif kind == "delete" and op.get("query"):
                valid.append(op)
            elif kind == "cross_msg" and op.get("to_user") and op.get("content"):
                target = op["to_user"].lower()
                if target == "all" or target in [u.lower() for u in known_users]:
                    valid.append(op)
                else:
                    print(f"[MemoryMgr] Cross-msg target '{target}' not in known users, skipping")

        return valid[:4]

    except httpx.TimeoutException:
        print("[MemoryMgr] Timed out")
    except Exception as e:
        print(f"[MemoryMgr] Error: {e}")

    return []


# ─── Execute Operations ───────────────────────────────────────────────────────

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
            owner      = op.get("owner", "shared")
            category   = op.get("category", "general")
            expires_at = op.get("expires_at")

            if owner not in ("shared", username):
                owner = "shared"

            await asyncio.to_thread(
                save_user_fact,
                fact, category, owner, username, expires_at, None, session_id
            )
            print(f"[MemoryMgr] STORE [{owner}] ({category}) exp={expires_at}: {fact[:70]}")

        elif kind == "update":
            old   = op.get("old", "").strip()
            new   = op["new"].strip()
            owner = op.get("owner", "shared")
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
                store_cross_message, username, to_user, content, deliver_once
            )
            print(f"[MemoryMgr] CROSS-MSG: {username} → {to_user}: {content[:60]}")


# ─── Evolution (every 5th turn) ───────────────────────────────────────────────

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
            print(f"[Evolution] Skipping — only {total} facts.")
            return

        results = facts_collection.get(include=["documents", "metadatas"], limit=50)
        docs    = results.get("documents", [])
        metas   = results.get("metadatas", [])

        user_facts = [
            doc for doc, meta in zip(docs, metas)
            if meta.get("owner") in ("shared", username)
        ]

        if len(user_facts) < 5:
            return

        print(f"[Evolution] Running for {username} — {len(user_facts)} facts, turn {turn_count}")

        raw = await _llm(
            _EVOLUTION_SYSTEM,
            (
                f"CURRENT USER: {username}\n\n"
                f"ALL THEIR FACTS:\n" + "\n".join(f"- {f}" for f in user_facts) +
                f"\n\nRECENT CONVERSATION:\n{username}: {user_msg}\nARIA: {aria_reply}"
            ),
            timeout=30.0
        )

        if not raw:
            return

        ops = _parse_json_ops(raw)
        if not ops:
            print(f"[Evolution] Nothing to evolve for {username}")
            return

        print(f"[Evolution] {len(ops)} ops for {username}")
        await run_memory_ops(ops, username, session_id)
        print(f"[Evolution] Complete for {username}")

    except httpx.TimeoutException:
        print(f"[Evolution] Timed out for {username}")
    except Exception as e:
        print(f"[Evolution] Error: {e}")


# ─── Reflection (every 20th turn) ─────────────────────────────────────────────

async def reflect_on_user(
    user_msg:   str,
    aria_reply: str,
    session_id: str,
    username:   str,
    turn_count: int,
) -> None:
    """
    Every 20th turn, ARIA steps back and asks:
    'What do I actually know about this person's story?'
    Writes milestone entries to the permanent timeline.
    This is how ARIA grows old with you.
    """
    if turn_count % 20 != 0:
        return

    from memory.memory import facts_collection, get_timeline, store_timeline_event
    from memory import retrieve_relevant_memory

    try:
        # Get all facts for this user
        results    = facts_collection.get(include=["documents", "metadatas"], limit=100)
        docs       = results.get("documents", [])
        metas      = results.get("metadatas", [])
        user_facts = [
            doc for doc, meta in zip(docs, metas)
            if meta.get("owner") in ("shared", username)
        ]

        if len(user_facts) < 3:
            return

        # Get existing timeline so we don't duplicate
        existing_timeline = get_timeline(username, limit=20)
        existing_events   = [e["event"] for e in existing_timeline]

        # Get recent conversations for context
        recent_conv = retrieve_relevant_memory(
            f"{user_msg} {aria_reply}", username, n_results=5
        )

        facts_block    = "\n".join(f"- {f}" for f in user_facts)
        timeline_block = (
            "EXISTING TIMELINE:\n" + "\n".join(f"- {e}" for e in existing_events)
            if existing_events else "EXISTING TIMELINE: (none yet)"
        )

        print(f"[Reflection] Running for {username} at turn {turn_count}")

        raw = await _llm(
            _REFLECTION_SYSTEM,
            (
                f"CURRENT USER: {username}\n"
                f"CURRENT DATE: {datetime.now(timezone.utc).strftime('%Y-%m-%d %A')}\n\n"
                f"ALL THEIR FACTS:\n{facts_block}\n\n"
                f"{timeline_block}\n\n"
                f"RECENT CONVERSATIONS:\n{recent_conv}\n\n"
                f"LATEST TURN:\n{username}: {user_msg}\nARIA: {aria_reply}"
            ),
            timeout=35.0
        )

        if not raw:
            return

        entries = _parse_json_ops(raw)
        if not entries:
            print(f"[Reflection] Nothing new for {username}")
            return

        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("event"):
                continue
            # Don't duplicate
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

    except httpx.TimeoutException:
        print(f"[Reflection] Timed out for {username}")
    except Exception as e:
        print(f"[Reflection] Error: {e}")


# ─── Fetch relevant existing facts ───────────────────────────────────────────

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
            if owner == "shared" or owner == username:
                visible.append(doc)
            if len(visible) >= n:
                break
        return visible
    except Exception as e:
        print(f"[MemoryMgr] facts fetch error: {e}")
        return []


# ─── Known users helper ───────────────────────────────────────────────────────

def _get_known_users() -> list[str]:
    import os
    raw = os.environ.get("ARIA_USER", "aria")
    return [u.strip().lower() for u in raw.split(",") if u.strip()]


# ─── Main entry point ─────────────────────────────────────────────────────────

async def autonomous_memory_update(
    user_msg:   str,
    aria_reply: str,
    session_id: str,
    username:   str = "unknown",
) -> None:
    """
    Full pipeline — fire-and-forget after every conversation turn.

    Turn N:    classify + store/update/delete/relay
    Turn 5n:   evolve — merge, upgrade, build insights
    Turn 20n:  reflect — write timeline milestones, grow ARIA's story of you
    """
    # ── Step 1: classify this turn ────────────────────────────────────────
    existing = await asyncio.to_thread(
        _get_relevant_facts_sync,
        f"{user_msg} {aria_reply}",
        username,
        30,
    )

    known_users = [u for u in _get_known_users() if u != username.lower()]

    ops = await process_memory(
        user_msg, aria_reply, username, known_users, existing
    )

    if ops:
        await run_memory_ops(ops, username, session_id)

    # ── Step 2: get persistent turn count ────────────────────────────────
    from memory.memory import get_and_increment_turn
    turn_count = await asyncio.to_thread(get_and_increment_turn, username)

    # ── Step 3: evolution every 5th turn ─────────────────────────────────
    asyncio.create_task(
        evolve_memory(user_msg, aria_reply, session_id, username, turn_count)
    )

    # ── Step 4: reflection every 20th turn ───────────────────────────────
    asyncio.create_task(
        reflect_on_user(user_msg, aria_reply, session_id, username, turn_count)
    )