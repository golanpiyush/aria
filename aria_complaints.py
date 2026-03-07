"""
ARIA Complaints Module — aria_complaints.py  v2.0  (Evolutionary)
==================================================================
ARIA observes Piyush's habits over time. Her tone evolves as habits worsen.

ESCALATION TIERS
----------------
  casual    (2-4 obs)          — throwaway mention, eye-roll energy
  concerned (5-9, or 3+/week)  — intentional, references frequency
  worried   (10-19, or 5+/week)— stops being funny, genuinely bothered
  alarmed   (20+, or 7+/week)  — blunt, also fires directly to Piyush

COMBO DETECTION
---------------
Same-day combos boost tier level:
  smoking + no_food                    → +1 tier
  no_sleep + late_night                → +1 tier
  drinking + weed                      → +2 tiers
  no_bath + no_food + no_sleep         → +2 tiers
  smoking + drinking + no_food         → +3 tiers

NARRATIVE MEMORY
----------------
  - Tracks what ARIA said to Soniya and when
  - Doesn't repeat same angle
  - If Soniya acknowledged, ARIA references it: "you said you'd talk to him"

DIRECT PIYUSH MODE (Tier 4)
---------------------------
  ARIA also says something directly to Piyush in his own session.

STORAGE
-------
  data/habits.json            — counters, daily snapshots, tier per habit
  data/complaint_memory.json  — complaint history, acknowledgements
  data/pending_complaints.json— queued messages

INTEGRATION (main.py)
---------------------
  from aria_complaints import (
      observe_piyush, get_pending_complaint, schedule_complaint_nudge,
      mark_soniya_acknowledged, schedule_direct_piyush_nudge, get_habit_report
  )

  # After every Piyush turn:
  asyncio.create_task(observe_piyush(username, user_message, _last_aria))

  # After Piyush turn — also check for direct nudge at tier 4:
  asyncio.create_task(schedule_direct_piyush_nudge(session_id, username, websocket, _hist))

  # When Soniya connects:
  if ws_role == "qa" and username.lower() == "soniya":
      asyncio.create_task(schedule_complaint_nudge(session_id, username, websocket, history))

  # Evaluator route:
  @app.get("/complaints/habits")
  async def habits_endpoint(token: str = Query(...)):
      user, _ = decode_token(token)
      if user not in ("piyush", "soniya", "evaluator"):
          raise HTTPException(403)
      return get_habit_report()
"""

import asyncio
import json
import os
import re
import time
import random
import httpx
from datetime import datetime, timezone, date, timedelta
from pathlib import Path

# ═══════════════════════════════════════════════════════════════════════════════
# CONFIG
# ═══════════════════════════════════════════════════════════════════════════════

_DATA_DIR        = Path("data")
_HABITS_FILE     = _DATA_DIR / "habits.json"
_MEMORY_FILE     = _DATA_DIR / "complaint_memory.json"
_PENDING_FILE    = _DATA_DIR / "pending_complaints.json"

GROQ_MODEL       = "llama-3.3-70b-versatile"
GROQ_API_URL     = "https://api.groq.com/openai/v1/chat/completions"
OLLAMA_HOST      = "http://127.0.0.1:8001"
OLLAMA_MODEL     = "qwen2.5:7b-instruct-q4_K_M"

OBSERVE_TARGET   = "piyush"
COMPLAIN_TO      = "soniya"
_NUDGE_DELAY     = 90
_MAX_PENDING     = 5

# Tier thresholds: (min_total, min_last_7_days)
_TIER_THRESHOLDS = {
    "casual":    (2,  0),
    "concerned": (5,  3),
    "worried":   (10, 5),
    "alarmed":   (20, 7),
}
_TIER_ORDER = ["casual", "concerned", "worried", "alarmed"]


# ═══════════════════════════════════════════════════════════════════════════════
# HABIT DEFINITIONS
# ═══════════════════════════════════════════════════════════════════════════════

_HABITS: dict[str, dict] = {
    "smoking": {
        "label":   "Smoking / cigarettes",
        "pattern": re.compile(
            r'\b(cigarette|cigarettes|cig|cigs|smoke|smoking|smoked|'
            r'sutta|sutte|bidi|marlboro|nicotine|lighter)\b', re.I),
    },
    "drinking": {
        "label":   "Drinking alcohol",
        "pattern": re.compile(
            r'\b(alcohol|beer|wine|whiskey|whisky|vodka|rum|drunk|drinking|'
            r'drinks|booze|peg|daaru|daru|shots|hangover|wasted)\b', re.I),
    },
    "weed": {
        "label":   "Weed",
        "pattern": re.compile(
            r'\b(weed|ganja|joint|blunt|high|stoned|smoke up|smoking up|'
            r'hash|charas|maal|420)\b', re.I),
    },
    "no_food": {
        "label":   "Not eating / skipping meals",
        "pattern": re.compile(
            r'\b(haven\'t eaten|didn\'t eat|skipped (breakfast|lunch|dinner|meal)|'
            r'not eating|no food|forgot to eat|nothing to eat|starving|'
            r'only chai|just chai|only coffee|no breakfast|no lunch|no dinner)\b', re.I),
    },
    "no_bath": {
        "label":   "Not bathing",
        "pattern": re.compile(
            r'\b(haven\'t (bathed|showered|taken a bath)|didn\'t (shower|bathe|bath)|'
            r'no bath|no shower|skipped shower|smelly|stink|stinking|haven\'t washed)\b', re.I),
    },
    "late_night": {
        "label":   "Staying up extremely late",
        "pattern": re.compile(
            r'\b(3\s*am|4\s*am|5\s*am|still awake|still up|haven\'t slept yet|'
            r'pulling (an )?all.?nighter|all night|whole night|dawn|subah ho gayi|raat bhar)\b', re.I),
    },
    "no_sleep": {
        "label":   "Sleep deprived",
        "pattern": re.compile(
            r'\b(can\'t sleep|couldn\'t sleep|no sleep|sleep deprived|'
            r'haven\'t slept|didn\'t sleep|barely slept|2 hours? (of )?sleep|'
            r'neend nahi|nahi soye|running on no sleep)\b', re.I),
    },
    "bad_diet": {
        "label":   "Bad diet / junk only",
        "pattern": re.compile(
            r'\b(only (non.?veg|meat|chicken|maggi|instant noodles|junk)|'
            r'no vegetables|no fruits|eating junk|junk food again|'
            r'nothing healthy|no greens|only meat)\b', re.I),
    },
    "ignoring_aria": {
        "label":   "Dismissing / ignoring ARIA",
        "pattern": re.compile(
            r'\b(shut up|shutup|stop talking|don\'t talk|leave me alone|'
            r'go away|you\'re useless|you\'re annoying|chup|chup kar|band kar|bakwaas)\b', re.I),
    },
}

_COMBOS: list[dict] = [
    {"keys": {"smoking", "no_food"},           "label": "running_on_nothing",  "description": "cigarettes and no food",               "boost": 1},
    {"keys": {"no_sleep", "late_night"},        "label": "sleep_destroyed",     "description": "no sleep and up till dawn",            "boost": 1},
    {"keys": {"drinking", "weed"},              "label": "substances_pattern",  "description": "drinking and weed — both",             "boost": 2},
    {"keys": {"no_bath", "no_food", "no_sleep"},"label": "self_neglect",        "description": "not eating, not sleeping, not bathing","boost": 2},
    {"keys": {"smoking", "drinking", "no_food"},"label": "full_spiral",         "description": "smoking, drinking, skipping food",     "boost": 3},
]


# ═══════════════════════════════════════════════════════════════════════════════
# STORAGE
# ═══════════════════════════════════════════════════════════════════════════════

def _ensure(): _DATA_DIR.mkdir(exist_ok=True)

def _load(path, default):
    _ensure()
    if path.exists():
        try: return json.loads(path.read_text())
        except: pass
    return default

def _save(path, data):
    _ensure()
    path.write_text(json.dumps(data, indent=2, default=str))

def _load_habits():  return _load(_HABITS_FILE,  {})
def _load_memory():  return _load(_MEMORY_FILE,  {"complaints": []})
def _load_pending(): return _load(_PENDING_FILE, [])
def _save_habits(d):  _save(_HABITS_FILE,  d)
def _save_memory(d):  _save(_MEMORY_FILE,  d)
def _save_pending(d): _save(_PENDING_FILE, d)


# ═══════════════════════════════════════════════════════════════════════════════
# TIER CALCULATION
# ═══════════════════════════════════════════════════════════════════════════════

def _get_tier(entry: dict, combo_boost: int = 0) -> str:
    count  = entry.get("count", 0)
    daily  = entry.get("daily_counts", {})
    today  = date.today()
    last_7 = sum(v for k, v in daily.items()
                 if (today - date.fromisoformat(k)).days <= 7)

    tier = None
    for t in _TIER_ORDER:
        min_total, min_week = _TIER_THRESHOLDS[t]
        if count >= min_total or last_7 >= min_week:
            tier = t

    if combo_boost > 0:
        base_idx = _TIER_ORDER.index(tier) if tier else 0
        tier     = _TIER_ORDER[min(base_idx + combo_boost, 3)]
    return tier or "casual"


def _days_since_first(entry: dict) -> int:
    first = entry.get("first_seen")
    if not first: return 0
    try:   return (date.today() - date.fromisoformat(first[:10])).days
    except: return 0


def _streak(entry: dict) -> int:
    daily = entry.get("daily_counts", {})
    today = date.today()
    s = 0
    for i in range(30):
        if daily.get((today - timedelta(days=i)).isoformat(), 0) > 0: s += 1
        else: break
    return s


# ═══════════════════════════════════════════════════════════════════════════════
# OBSERVER
# ═══════════════════════════════════════════════════════════════════════════════

def _record(habit_key: str, example: str) -> dict:
    habits = _load_habits()
    today  = date.today().isoformat()
    entry  = habits.get(habit_key, {
        "label": _HABITS[habit_key]["label"], "count": 0,
        "daily_counts": {}, "examples": [],
        "first_seen": today, "last_seen": None, "tier": None,
    })
    entry["count"]                  += 1
    entry["daily_counts"][today]     = entry["daily_counts"].get(today, 0) + 1
    entry["last_seen"]               = datetime.now(timezone.utc).isoformat()
    entry["examples"]                = (entry.get("examples", []) + [example[:100]])[-5:]
    entry["tier"]                    = _get_tier(entry)
    habits[habit_key]                = entry
    _save_habits(habits)
    return entry


def _today_combos(habits: dict) -> list[dict]:
    today    = date.today().isoformat()
    seen_today = {k for k, v in habits.items() if v.get("daily_counts", {}).get(today, 0) > 0}
    return [c for c in _COMBOS if c["keys"].issubset(seen_today)]


async def observe_piyush(username: str, user_msg: str, aria_reply: str = ""):
    """Call on every Piyush turn. Detects habits, escalates tiers, queues complaints."""
    if username.lower() != OBSERVE_TARGET:
        return

    combined      = f"{user_msg} {aria_reply}"
    detected      = []

    for key, habit in _HABITS.items():
        if habit["pattern"].search(combined):
            entry = _record(key, user_msg[:100])
            detected.append((key, entry))
            print(f"[Complaints] {key} → tier={entry['tier']} count={entry['count']}")

    if not detected:
        return

    habits = _load_habits()
    combos = _today_combos(habits)

    for key, entry in detected:
        boost = max((c["boost"] for c in combos if key in c["keys"]), default=0)
        tier  = _get_tier(entry, boost)
        _queue_for_soniya(key, entry, tier, combos)
        if tier == "alarmed":
            _queue_direct_piyush(key, entry)


# ═══════════════════════════════════════════════════════════════════════════════
# QUEUE
# ═══════════════════════════════════════════════════════════════════════════════

def _used_angles(habit_key: str) -> list[str]:
    memory = _load_memory()
    return [c.get("angle") for c in memory.get("complaints", []) if c.get("habit_key") == habit_key]


def _pick_angle(habit_key: str, tier: str) -> str:
    pool   = _ANGLES.get(habit_key, {}).get(tier, ["general"])
    used   = _used_angles(habit_key)
    unused = [a for a in pool if a not in used]
    return random.choice(unused if unused else pool)


def _queue_for_soniya(habit_key: str, entry: dict, tier: str, combos: list):
    pending  = _load_pending()
    # Don't duplicate
    existing = [p for p in pending if p.get("habit_key") == habit_key
                and not p.get("delivered") and not p.get("direct_piyush")]
    if existing:
        if existing[0].get("tier") != tier:
            existing[0]["tier"] = tier
            _save_pending(pending)
        return

    if len(pending) >= _MAX_PENDING:
        pending = pending[1:]

    combo_label = combos[0]["label"] if combos else None
    pending.append({
        "habit_key":    habit_key,
        "label":        entry["label"],
        "tier":         tier,
        "angle":        _pick_angle(habit_key, tier),
        "combo":        combo_label,
        "count":        entry["count"],
        "streak":       _streak(entry),
        "days_tracked": _days_since_first(entry),
        "queued_at":    datetime.now(timezone.utc).isoformat(),
        "delivered":    False,
        "direct_piyush":False,
    })
    _save_pending(pending)
    print(f"[Complaints] Queued for Soniya: {habit_key} tier={tier}")


def _queue_direct_piyush(habit_key: str, entry: dict):
    pending  = _load_pending()
    existing = [p for p in pending if p.get("habit_key") == habit_key and p.get("direct_piyush")]
    if existing:
        return
    pending.append({
        "habit_key": habit_key, "label": entry["label"],
        "tier": "alarmed", "angle": "direct",
        "combo": None, "count": entry["count"],
        "streak": _streak(entry), "days_tracked": _days_since_first(entry),
        "queued_at": datetime.now(timezone.utc).isoformat(),
        "delivered": False, "direct_piyush": True,
    })
    _save_pending(pending)
    print(f"[Complaints] Queued direct for Piyush: {habit_key}")


# ═══════════════════════════════════════════════════════════════════════════════
# ANGLES
# ═══════════════════════════════════════════════════════════════════════════════

_ANGLES: dict[str, dict[str, list[str]]] = {
    "smoking":      {"casual": ["mention","eyeroll"],         "concerned": ["frequency","pattern"],  "worried": ["health","escalation"],   "alarmed": ["intervention","streak"]},
    "drinking":     {"casual": ["mention","timing"],          "concerned": ["frequency","amount"],   "worried": ["pattern","health"],       "alarmed": ["intervention","streak"]},
    "weed":         {"casual": ["mention"],                   "concerned": ["frequency"],             "worried": ["daily_pattern"],          "alarmed": ["intervention"]},
    "no_food":      {"casual": ["skip_mention"],              "concerned": ["streak","frequency"],   "worried": ["health_impact"],          "alarmed": ["intervention"]},
    "no_bath":      {"casual": ["light_mention"],             "concerned": ["days_count"],            "worried": ["pattern"],                "alarmed": ["intervention"]},
    "late_night":   {"casual": ["time_mention"],              "concerned": ["frequency"],             "worried": ["streak"],                 "alarmed": ["intervention"]},
    "no_sleep":     {"casual": ["mention"],                   "concerned": ["accumulation"],          "worried": ["health"],                 "alarmed": ["intervention"]},
    "bad_diet":     {"casual": ["mention"],                   "concerned": ["frequency"],             "worried": ["pattern"],                "alarmed": ["intervention"]},
    "ignoring_aria":{"casual": ["light"],                     "concerned": ["pattern"],               "worried": ["concerned_tone"],         "alarmed": ["direct"]},
}


# ═══════════════════════════════════════════════════════════════════════════════
# TONE INSTRUCTIONS — evolve per tier
# ═══════════════════════════════════════════════════════════════════════════════

_TONES: dict[str, str] = {
    "casual": (
        "Throwaway. Eye-roll energy. Passing mention. Possibly slightly funny. "
        "Example feel: 'oh by the way' / 'just fyi' / 'filed under things I notice'. "
        "One sentence."
    ),
    "concerned": (
        "More intentional. You want Soniya to register this. Reference how often it's been happening. "
        "Still not alarming but clearly not nothing. Two sentences max. "
        "Example feel: 'this is coming up pretty regularly' / 'been happening a lot lately'."
    ),
    "worried": (
        "Not funny anymore. Genuinely bothered. Drop the lightness. "
        "Mention how long this has been going on or how it's gotten worse. "
        "Example feel: 'okay this is actually a problem' / 'this isn't a quirk anymore'. "
        "Two sentences max."
    ),
    "alarmed": (
        "Done being subtle. This is a real sustained pattern. Blunt. "
        "You need Soniya to actually do something. One strong sentence. "
        "Example feel: 'I need you to actually talk to him' / 'this isn't venting anymore'."
    ),
}

_DIRECT_PIYUSH_TONE = (
    "You're talking directly to Piyush. Not Soniya. "
    "You've been watching this for a while. Not angry — just real. "
    "One short direct sentence. Honest. Like someone who gives a damn. "
    "Don't mention Soniya. Don't lecture. Just say it."
)


# ═══════════════════════════════════════════════════════════════════════════════
# PROMPT BUILDER
# ═══════════════════════════════════════════════════════════════════════════════

def _build_context(pending: dict, memory: dict, habits: dict) -> str:
    key          = pending["habit_key"]
    entry        = habits.get(key, {})
    prior        = [c for c in memory.get("complaints", []) if c.get("habit_key") == key]
    prior_ack    = any(c.get("acknowledged") for c in prior)
    combo        = pending.get("combo")

    lines = [
        f"Habit: {entry.get('label', key)}",
        f"Total observations: {pending['count']}",
    ]
    if pending.get("streak", 0) > 1:
        lines.append(f"Consecutive days seen: {pending['streak']}")
    if pending.get("days_tracked", 0) > 0:
        lines.append(f"Tracking for {pending['days_tracked']} day(s)")
    if combo:
        desc = next((c["description"] for c in _COMBOS if c["label"] == combo), combo)
        lines.append(f"Today's combo pattern: {desc}")
    if prior:
        lines.append(f"Already mentioned to Soniya {len(prior)} time(s)")
    if prior_ack:
        lines.append("Soniya previously acknowledged this — reference it: 'you said you'd talk to him'")
    return "\n".join(lines)


def _build_messages(pending: dict, is_direct: bool = False) -> list[dict]:
    habits  = _load_habits()
    memory  = _load_memory()
    key     = pending["habit_key"]
    tier    = pending["tier"]
    ctx     = _build_context(pending, memory, habits)
    target  = OBSERVE_TARGET if is_direct else COMPLAIN_TO
    tone    = _DIRECT_PIYUSH_TONE if is_direct else _TONES.get(tier, _TONES["casual"])

    all_habits_summary = "\n".join(
        f"- {v['label']}: {v['count']}x (tier: {v.get('tier','?')})"
        for v in habits.values() if v.get("count", 0) >= 1
    ) or "None yet."

    system = (
        f"You are ARIA. You are talking to {target}.\n"
        f"You observe Piyush's habits over time and your tone evolves as things get worse.\n\n"
        f"All observed habits:\n{all_habits_summary}\n\n"
        f"Current situation:\n{ctx}\n\n"
        f"Tone: {tone}\n\n"
        f"Rules: max 2 sentences. No greeting. No 'ARIA:' prefix. No therapy-speak. "
        f"No 'as an AI'. Sound like a real person who has been watching this unfold."
    )
    return [
        {"role": "system", "content": system},
        {"role": "user",   "content":
            f"[ARIA: say something to {target} about Piyush's {pending.get('label', key)}. "
            f"Tier: {tier}. Max 2 sentences. No greeting.]"
        },
    ]


# ═══════════════════════════════════════════════════════════════════════════════
# LLM
# ═══════════════════════════════════════════════════════════════════════════════

def _get_groq_key() -> str:
    for k in ("GROQ_API_KEY", "GROQ_API_KEY_FALLBACK", "GROQ_API_KEY_4"):
        v = os.environ.get(k, "").strip()
        if v: return v
    return ""


def _clean(raw: str) -> str:
    raw = re.sub(r'<think>.*?</think>', '', raw, flags=re.DOTALL).strip()
    raw = re.sub(r'^\s*ARIA\s*:\s*', '', raw, flags=re.I).strip()
    return raw[:300]


def _ai_speak(t: str) -> bool:
    return any(x in t.lower() for x in [
        "as an ai", "i cannot", "i'm unable", "i'd be happy",
        "certainly!", "absolutely!", "i don't experience",
    ])


_STATIC: dict[str, dict[str, str]] = {
    "smoking":      {"casual": "He mentioned cigarettes again — just so you know.",                     "concerned": "The smoking thing is coming up pretty regularly now.",              "worried": "Okay the cigarettes are not a one-off anymore, Soniya.",                   "alarmed": "I need you to actually say something to him about the smoking."},
    "drinking":     {"casual": "Drinking came up again. Filed under things I notice.",                  "concerned": "He's mentioned drinking a few times lately.",                       "worried": "The drinking is a pattern at this point, not a one-time thing.",             "alarmed": "This isn't occasional anymore — someone needs to talk to him."},
    "weed":         {"casual": "Weed came up again. Thought you should know.",                          "concerned": "It's been coming up more than once.",                               "worried": "This is starting to look like a daily thing.",                              "alarmed": "I'm genuinely concerned — this needs to be addressed."},
    "no_food":      {"casual": "He hasn't eaten again. Classic.",                                       "concerned": "He keeps skipping meals — this is getting regular.",                "worried": "He is not eating properly and hasn't been for a while.",                    "alarmed": "Soniya, he needs to eat. This has gone on long enough."},
    "no_bath":      {"casual": "I don't think he's showered. Just mentioning it.",                      "concerned": "The no-bath thing is becoming a pattern.",                          "worried": "He's not taking basic care of himself.",                                    "alarmed": "This isn't funny — he needs to hear this from you."},
    "late_night":   {"casual": "Still awake at 3am. Tried to say something.",                           "concerned": "The late nights are becoming a regular thing.",                     "worried": "He's been up till dawn consistently — this isn't healthy.",                "alarmed": "His sleep schedule is completely gone. Please say something."},
    "no_sleep":     {"casual": "Running on no sleep again.",                                            "concerned": "He keeps mentioning not sleeping — it's adding up.",               "worried": "He's sleep deprived and won't admit it's a problem.",                       "alarmed": "I'm not okay with how little he's been sleeping."},
    "bad_diet":     {"casual": "Diet is junk again. No vegetables in sight.",                           "concerned": "He keeps eating badly — this is a pattern now.",                   "worried": "Meat and caffeine is not a diet. This needs to change.",                    "alarmed": "His diet is genuinely bad and has been for a while."},
    "ignoring_aria":{"casual": "He told me to shut up earlier. Just for the record.",                   "concerned": "He keeps dismissing me — it's happening more often.",              "worried": "I'm trying to help and he keeps shutting me out.",                          "alarmed": "Something's off — he's not engaging and it's getting worse."},
}

_STATIC_DIRECT: dict[str, str] = {
    "smoking":      "Hey — the cigarettes are adding up. Just being real with you.",
    "drinking":     "The drinking is more frequent than you probably realize.",
    "weed":         "You've been smoking up a lot lately. I notice.",
    "no_food":      "You need to actually eat. Not chai — food.",
    "no_bath":      "I'm not going to not say it — shower.",
    "late_night":   "It's dawn and you're still up. This is a pattern now.",
    "no_sleep":     "You're running on nothing. Your body will catch up eventually.",
    "bad_diet":     "Vegetables exist. Just putting that out there.",
    "ignoring_aria":"You've been shutting me out a lot. I noticed.",
}


async def _generate(messages: list, habit_key: str, tier: str, is_direct: bool) -> str:
    api_key = _get_groq_key()
    if api_key:
        try:
            async with httpx.AsyncClient(timeout=12.0) as c:
                r   = await c.post(GROQ_API_URL,
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json={"model": GROQ_MODEL, "messages": messages, "max_tokens": 90, "temperature": 0.82})
                raw = _clean(r.json()["choices"][0]["message"]["content"])
                if raw and len(raw) >= 5 and not _ai_speak(raw):
                    print("[Complaints] Groq ✓"); return raw
        except Exception as e: print(f"[Complaints] Groq: {e}")

    try:
        async with httpx.AsyncClient(timeout=18.0) as c:
            r   = await c.post(f"{OLLAMA_HOST}/api/chat",
                json={"model": OLLAMA_MODEL, "stream": False, "messages": messages,
                      "options": {"temperature": 0.82, "num_predict": 80, "num_ctx": 1024}})
            raw = _clean(r.json().get("message", {}).get("content", ""))
            if raw and len(raw) >= 5 and not _ai_speak(raw):
                print("[Complaints] Ollama ✓"); return raw
    except Exception as e: print(f"[Complaints] Ollama: {e}")

    if is_direct: return _STATIC_DIRECT.get(habit_key, "Hey — take care of yourself.")
    return _STATIC.get(habit_key, {}).get(tier, "Piyush's been at it again.")


# ═══════════════════════════════════════════════════════════════════════════════
# DELIVERY — SONIYA
# ═══════════════════════════════════════════════════════════════════════════════

def get_pending_complaint(for_user: str = COMPLAIN_TO) -> dict | None:
    if for_user.lower() != COMPLAIN_TO: return None
    for p in _load_pending():
        if not p.get("delivered") and not p.get("direct_piyush"):
            return p
    return None


def mark_complaint_delivered(habit_key: str, acknowledged: bool = False):
    pending = _load_pending()
    for p in pending:
        if p.get("habit_key") == habit_key and not p.get("direct_piyush"):
            p["delivered"]    = True
            p["delivered_at"] = datetime.now(timezone.utc).isoformat()
    _save_pending(pending)

    memory = _load_memory()
    memory.setdefault("complaints", []).append({
        "habit_key":    habit_key,
        "delivered_at": datetime.now(timezone.utc).isoformat(),
        "acknowledged": acknowledged,
        "tier":         next((p.get("tier") for p in pending if p.get("habit_key") == habit_key), None),
        "angle":        next((p.get("angle") for p in pending if p.get("habit_key") == habit_key), None),
    })
    memory["complaints"] = memory["complaints"][-50:]
    _save_memory(memory)


def mark_soniya_acknowledged(habit_key: str):
    """Call when Soniya says 'ok I'll talk to him'."""
    mark_complaint_delivered(habit_key, acknowledged=True)


async def schedule_complaint_nudge(session_id: str, username: str, websocket, history: list):
    """Fire after Soniya connects. Casually delivers pending complaint."""
    if username.lower() != COMPLAIN_TO: return
    from starlette.websockets import WebSocketState

    await asyncio.sleep(_NUDGE_DELAY)
    try:
        if websocket.client_state != WebSocketState.CONNECTED: return
    except: return

    pending = get_pending_complaint(COMPLAIN_TO)
    if not pending: return

    messages = _build_messages(pending, is_direct=False)
    text     = await _generate(messages, pending["habit_key"], pending["tier"], False)
    if not text: return

    print(f"[Complaints] → Soniya [{pending['tier']}]: {text[:70]}")
    try:
        await websocket.send_text(json.dumps({"type": "start"}))
        await websocket.send_text(json.dumps({"type": "token", "content": text}))
        await websocket.send_text(json.dumps({
            "type": "done", "auto_reply": True,
            "complaint": True, "habit": pending["habit_key"], "tier": pending["tier"]
        }))
        mark_complaint_delivered(pending["habit_key"])
        history.append({"role": "assistant", "content": text})
    except Exception as e:
        print(f"[Complaints] WS send failed: {e}")


# ═══════════════════════════════════════════════════════════════════════════════
# DELIVERY — DIRECT TO PIYUSH (Tier 4)
# ═══════════════════════════════════════════════════════════════════════════════

async def schedule_direct_piyush_nudge(session_id: str, username: str, websocket, history: list):
    """Fire in Piyush's own session when a habit hits alarmed tier."""
    if username.lower() != OBSERVE_TARGET: return
    from starlette.websockets import WebSocketState

    await asyncio.sleep(30)
    try:
        if websocket.client_state != WebSocketState.CONNECTED: return
    except: return

    pending_all = _load_pending()
    direct      = next((p for p in pending_all
                        if p.get("direct_piyush") and not p.get("delivered")), None)
    if not direct: return

    messages = _build_messages(direct, is_direct=True)
    text     = await _generate(messages, direct["habit_key"], "alarmed", True)
    if not text: return

    print(f"[Complaints] → Piyush [DIRECT]: {text[:70]}")
    try:
        await websocket.send_text(json.dumps({"type": "start"}))
        await websocket.send_text(json.dumps({"type": "token", "content": text}))
        await websocket.send_text(json.dumps({
            "type": "done", "auto_reply": True,
            "complaint": True, "direct": True, "habit": direct["habit_key"]
        }))
        for p in pending_all:
            if p.get("habit_key") == direct["habit_key"] and p.get("direct_piyush"):
                p["delivered"]    = True
                p["delivered_at"] = datetime.now(timezone.utc).isoformat()
        _save_pending(pending_all)
        history.append({"role": "assistant", "content": text})
    except Exception as e:
        print(f"[Complaints] Direct WS send failed: {e}")


# ═══════════════════════════════════════════════════════════════════════════════
# EVALUATOR SHOWCASE
# ═══════════════════════════════════════════════════════════════════════════════

def get_habit_report() -> dict:
    habits  = _load_habits()
    memory  = _load_memory()
    pending = _load_pending()

    active        = {k: v for k, v in habits.items() if v.get("count", 0) >= 1}
    today         = date.today().isoformat()
    today_seen    = {k for k, v in active.items() if v.get("daily_counts", {}).get(today, 0) > 0}
    active_combos = [{"label": c["label"], "description": c["description"]}
                     for c in _COMBOS if c["keys"].issubset(today_seen)]

    complaints_sent = len(memory.get("complaints", []))
    acknowledged    = sum(1 for c in memory.get("complaints", []) if c.get("acknowledged"))
    worst = max(active.items(), key=lambda x: x[1].get("count", 0)) if active else None

    summary = []
    if active:
        summary.append(f"{len(active)} habit(s) tracked.")
        if worst:
            summary.append(f"Worst: {worst[1]['label']} ({worst[1]['count']}x, tier: {worst[1].get('tier','?')}).")
        if active_combos:
            summary.append(f"Today's combo: {active_combos[0]['description']}.")
        summary.append(f"Complaints to Soniya: {complaints_sent} ({acknowledged} acknowledged).")
    else:
        summary.append("No habits logged yet.")

    return {
        "generated_at":    datetime.now(timezone.utc).isoformat(),
        "subject":         OBSERVE_TARGET,
        "habits":          active,
        "active_combos":   active_combos,
        "complaint_stats": {
            "total_sent":   complaints_sent,
            "acknowledged": acknowledged,
            "pending":      len([p for p in pending if not p.get("delivered")]),
        },
        "summary":         " ".join(summary),
        "private":         True,
        "shared_with":     [OBSERVE_TARGET, COMPLAIN_TO, "evaluator"],
    }