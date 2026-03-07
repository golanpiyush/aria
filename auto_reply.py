"""
ARIA Autonomous Re-Response Engine — v2.1
==========================================
ARIA sends follow-up messages on her own. No user prompt needed.

NUDGE TYPES
-----------
  emotional           — grief, failure, sadness, loneliness, health, heartbreak
  self_doubt          — user talking themselves down, imposter syndrome
  frustrated          — venting, anger, fed-up (fires even in tech context)
  excited             — big news, achievement, hype
  question_unanswered — ARIA asked something, user went quiet
  question_to_aria    — user asked ARIA something, answer given, user silent
  thinking            — user said hmm / brb / one sec
  soft_exit           — user said bye/sleep/gtg but conversation was heavy
  topic_drop          — abrupt subject change (avoidance signal)
  deep_topic          — philosophy, existential, meaning (multi-word only — no false positives)
  bored               — user is bored, idle, restless
  achievement         — personal milestones only (not routine dev ops)
  conflict            — personal fights (not git conflicts or "he said use port 8000")
  advice_given        — ARIA gave advice, user went quiet
  late_night          — past midnight + heavy conversation
  encouragement       — ARIA was encouraging, now silence
  curiosity_trail     — user mid-thought on something interesting, dropped it
  comeback            — user said "oh wait" / "actually" / "btw" then silence
  general_idle        — active session gone quiet

FALSE POSITIVE PREVENTION
--------------------------
  Tech context guard:  if user_msg OR aria_reply contains dev/tech vocabulary,
                       suppress emotional/conflict/deep/soft_exit/bored/comeback/
                       thinking/curiosity nudges entirely.
  Achievement guard:   in tech context, only fire for personal wins (got in, fixed it,
                       finally works) — not routine ops (merged, deployed, cleared cache).
  Conflict guard:      "they said", "she said", "he said" suppressed in tech context.
  Deep topic:          single dangerous words removed — multi-word philosophical
                       phrases only. "god this bug" and "what am i doing wrong" safe.

LLM STRATEGY
------------
  Groq (llama-3.3-70b) → Ollama (qwen2.5:7b) → static fallback lines

INTEGRATION (main.py)
---------------------
  Imports:
    from auto_reply import schedule_followup, update_last_message_time

  On every incoming user message:
    update_last_message_time(session_id)

  After stream_and_speak() + done sent:
    _hist      = get_session(session_id)
    _last_aria = _hist[-1]["content"] if _hist and _hist[-1]["role"] == "assistant" else ""
    asyncio.create_task(
        schedule_followup(
            user_msg=user_message,  aria_reply=_last_aria,
            session_id=session_id,  username=username,
            role=_ws_role,          websocket=websocket,
            history=_hist,
        )
    )
"""

import asyncio
import os
import re
import json
import time
import random
import httpx
from datetime import datetime, timezone

# ═══════════════════════════════════════════════════════════════════════════════
# CONFIGURATION
# ═══════════════════════════════════════════════════════════════════════════════

OLLAMA_HOST  = "http://127.0.0.1:8001"
OLLAMA_MODEL = "qwen2.5:7b-instruct-q4_K_M"
GROQ_MODEL   = "llama-3.3-70b-versatile"
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"

_DELAYS: dict[str, int] = {
    "emotional":            14,
    "self_doubt":           12,
    "frustrated":           10,
    "excited":               8,
    "question_unanswered":  30,
    "question_to_aria":     25,
    "thinking":             20,
    "soft_exit":            18,
    "topic_drop":           35,
    "deep_topic":           22,
    "bored":                40,
    "achievement":           9,
    "conflict":             16,
    "advice_given":         35,
    "late_night":           20,
    "encouragement":        28,
    "curiosity_trail":      25,
    "comeback":             18,
    "general_idle":         60,
}

_MAX_FOLLOWUPS: dict[str, int] = {
    "builder":   3,
    "qa":        3,
    "guest":     1,
    "evaluator": 0,
}

_MIN_IDLE_BEFORE_FOLLOWUP = 8   # seconds


# ═══════════════════════════════════════════════════════════════════════════════
# ARIA IDENTITY — prepended to every nudge prompt
# ═══════════════════════════════════════════════════════════════════════════════

_ARIA_IDENTITY = (
    "You are ARIA — sharp, direct, warm but never clingy. "
    "Short sentences. No filler. No therapy-speak. "
    "Never say 'I understand how you feel', 'It sounds like', 'As an AI', "
    "'I'd be happy to', 'Certainly', 'Of course', or 'Absolutely'. "
    "You are not a chatbot. You talk like a real person who gives a damn. "
    "Never start with a greeting. No exclamation marks to fake enthusiasm. "
    "One sentence only. Natural. No 'ARIA:' prefix. "
)


# ═══════════════════════════════════════════════════════════════════════════════
# SESSION STATE
# ═══════════════════════════════════════════════════════════════════════════════

_session_state: dict[str, dict] = {}


def update_last_message_time(session_id: str, aria_reply: str = ""):
    s = _session_state.setdefault(session_id, {
        "followup_count": 0, "last_aria": "",
        "last_nudge_type": None, "last_nudge_time": 0,
        "last_user_time": time.time(),
    })
    s["last_user_time"] = time.time()
    if aria_reply:
        s["last_aria"] = aria_reply


def reset_followup_count(session_id: str):
    if session_id in _session_state:
        _session_state[session_id]["followup_count"] = 0


def _get_state(session_id: str) -> dict:
    return _session_state.setdefault(session_id, {
        "followup_count": 0, "last_aria": "",
        "last_nudge_type": None, "last_nudge_time": 0,
        "last_user_time": time.time(),
    })


# ═══════════════════════════════════════════════════════════════════════════════
# TECH CONTEXT DETECTION
# ═══════════════════════════════════════════════════════════════════════════════

# If either the user message or ARIA's reply contains these words,
# it's a tech/dev conversation — suppress non-technical nudges
_RE_TECH_CONTEXT = re.compile(
    r'\b('
    # Code constructs
    r'code|coding|codebase|script|function|method|class|module|variable|'
    r'param|argument|parameter|return|loop|array|list|dict|object|'
    r'string|integer|boolean|null|none|undefined|'
    # Errors & debugging
    r'bug|error|exception|traceback|stacktrace|debug|debugging|'
    r'fix|patch|issue|ticket|breakpoint|'
    # Infrastructure
    r'server|client|api|endpoint|route|request|response|'
    r'get|post|put|http|https|rest|graphql|'
    r'port|host|url|uri|localhost|proxy|nginx|cors|'
    r'database|db|query|table|schema|migration|'
    r'docker|container|image|pod|kubernetes|k8s|'
    r'deploy|deployment|pipeline|ci|cd|build|compile|'
    # VCS
    r'git|commit|push|pull|merge|merged|branch|branches|repo|pr|'
    # Packages
    r'npm|pip|yarn|package|dependency|import|install|'
    # Runtime
    r'cache|redis|queue|thread|process|memory|cpu|ram|'
    r'frontend|backend|fullstack|devops|'
    r'test|testing|unittest|pytest|jest|spec|'
    r'log|logs|logging|console|terminal|cli|'
    r'env|config|credentials|token|auth|ssl|cert|'
    r'refactor|rewrite|optimize|benchmark|'
    r'websocket|websockets|socket|async|await|coroutine|'
    r'runtime|framework|library|sdk|'
    # File extensions (escaped dots handled in pattern)
    r'\.py|\.js|\.ts|\.json|\.yaml|\.env|\.sh'
    r')\b',
    re.I,
)

# Nudge types suppressed when tech context is detected
_SUPPRESS_IN_TECH: set[str] = {
    "emotional", "conflict", "deep_topic", "soft_exit",
    "bored", "curiosity_trail", "comeback", "thinking",
    "late_night", "encouragement", "self_doubt", "topic_drop",
}

# Game/quiz context — suppress all nudges
_RE_GAME_CONTEXT = re.compile(
    r'\b(correct|wrong|answer|guess|riddle|puzzle|quiz|word game|'
    r'trivia|clue|hint|score|win|lose|is it|could it be|'
    r'my answer|final answer|i pick|i choose|going with)\b',
    re.I,
)

# Achievement: routine tech ops that should NOT fire nudge in tech context
_RE_TECH_ROUTINE_ACH = re.compile(
    r'\b('
    r'passed the|passed a|passed an|pass the|'
    r'cleared the|cleared a|clear the|'
    r'merged the|merged a|merged into|merge the|'
    r'deployed the|deployed a|deploy the|'
    r'pushed the|pushed a|push the|pushed it to|'
    r'shipped the|ship the|'
    r'published to|launched the|launch the|'
    r'done with|wrapped up the|closed the issue|'
    r'fixed the bug|fixed a bug|fixed the error|'
    r'built the|build the|compiled|ran the tests|'
    r'released the|closed the pr|merged the pr'
    r')\b',
    re.I,
)

# Achievement: personal wins that SHOULD fire even in tech context
_RE_PERSONAL_WIN = re.compile(
    r'\b('
    r'got in|got accepted|got selected|got the job|got an offer|'
    r'got promoted|pay raise|graduated|aced it|nailed it|'
    r'finally works|it works now|working now|fixed it|'
    r'project done|project submitted|presentation done|'
    r'cracked it|figured it out|solved it'
    r')\b',
    re.I,
)


# ═══════════════════════════════════════════════════════════════════════════════
# CORE SIGNAL PATTERNS
# ═══════════════════════════════════════════════════════════════════════════════

_RE_EMOTIONAL = re.compile(
    r'\b('
    # sadness / grief
    r'sad|sadness|crying|cried|cry|tears|sobbing|broke down|falling apart|'
    r'heartbroken|devastated|crushed|shattered|numb|empty inside|hollow|'
    r'depressed|depression|hopeless|worthless|hate myself|'
    # failure (personal — not build/test failure)
    r'i failed|i\'m failing|keep failing|feel like a failure|'
    r'didn\'t pass my|couldn\'t pass the|got a zero on|'
    r'didn\'t do well in|blew my|got rejected from|rejection letter|'
    r'didn\'t get into|didn\'t make the team|got kicked out of|'
    # loss / people leaving
    r'lost someone|someone died|passed away|grieving|grief|mourning|'
    r'miss them|miss her|miss him|they\'re gone|'
    r'she left me|he left me|they left me|'
    # loneliness (personal, not technical isolation)
    r'so lonely|feel so alone|feel isolated|feel abandoned|'
    r'got ghosted|left out|no friends|lost all my friends|'
    r'everyone left me|no one cares about me|'
    # anxiety / fear
    r'scared|terrified|anxious|anxiety|panic attack|'
    r'can\'t breathe|nervous breakdown|'
    # overwhelmed (personal)
    r'i\'m overwhelmed|feeling overwhelmed|it\'s too much|can\'t handle this|'
    r'breaking down|i can\'t do this|want to give up on everything|'
    r'done with everything|tired of everything|'
    # hurt by people
    r'hurt me|hurt by|they hurt me|she hurt me|he hurt me|'
    r'betrayed me|backstabbed me|let me down|disappointed me|'
    # health
    r'not well|in hospital|got diagnosed|doctor said|bad news about|'
    r'something\'s wrong with my health|'
    # day quality
    r'worst day|terrible day|horrible day|'
    r'not okay|i\'m not fine|'
    # academic / exams (personal)
    r'failed my exam|failed the exam|my exam|my viva|my result|'
    r'my marks|my attendance|my grade'
    r')\b',
    re.I,
)

_RE_SELF_DOUBT = re.compile(
    r'\b('
    r'not good enough|not smart enough|not talented enough|'
    r'can\'t do anything right|everyone else is better than me|'
    r'falling behind everyone|'
    r'imposter syndrome|feel like a fraud|don\'t belong here|'
    r'don\'t deserve this|'
    r'maybe i\'m just bad at this|maybe i\'m not cut out for|'
    r'maybe this isn\'t for me|'
    r'i\'m terrible at|i keep messing up|'
    r'doubt myself constantly|so much self doubt|second guessing myself|'
    r'what\'s wrong with me|something is wrong with me|'
    r'i\'m so stupid|i\'m such an idiot|i\'m so dumb'
    r')\b',
    re.I,
)

_RE_FRUSTRATED = re.compile(
    r'\b('
    r'frustrated|frustrating|so frustrated|fed up|so done|'
    r'pissed off|so angry|furious|raging|'
    r'so annoyed|so irritated|sick of this|hate this|'
    r'why does this keep|why won\'t it|why can\'t this|'
    r'nothing works|everything is broken|'
    r'keeps failing|keeps breaking|keeps crashing|'
    r'same issue again|same error again|'
    r'ugh|argh|ughhh|ffs|wtf is|this is trash|this sucks|total garbage|'
    r'wasted my time on|total waste of|'
    r'still not working|still broken|still the same error|'
    r'i give up|can\'t believe this|so ridiculous'
    r')\b',
    re.I,
)

_RE_EXCITED = re.compile(
    r'\b('
    r'yay|yayyy|woohoo|lets go|let\'s go|'
    r'finally got it|at last|i did it|we did it|it works|it worked|'
    r'so excited|super excited|hyped|can\'t wait|omg|oh my god|'
    r'big news|guess what|you won\'t believe|just found out|'
    r'she said yes|he said yes|they said yes'
    r')\b',
    re.I,
)

# Thinking — removed broad openers like "ok so", "right so", "actually"
# Keep only genuine pause signals
_RE_THINKING = re.compile(
    r'\b('
    r'hmm+|hm+|uhh+|ummm+|errr+|'
    r'let me think|give me a sec|give me a minute|'
    r'brb|be right back|back in a sec|back in a bit|'
    r'hold on one sec|wait one sec|just a moment'
    r')\b',
    re.I,
)

# Soft exit — removed "leaving", "later", "need to go" (too common in tech)
# Keep clear goodbye signals only
_RE_SOFT_EXIT = re.compile(
    r'\b('
    r'bye|goodbye|goodnight|good night|gn|'
    r'going to sleep|going to bed|gonna sleep|gonna crash|'
    r'gtg|gotta go|logging off|'
    r'talk later|talk soon|catch you later|catch you tomorrow|'
    r'ttyl|ttys|cya|see ya'
    r')\b',
    re.I,
)

_RE_TOPIC_DROP = re.compile(
    r'\b('
    r'anyway|anyways|moving on|forget it|'
    r'doesn\'t matter|never mind that|not important|'
    r'forget what i said|'
    r'different topic|different subject|'
    r'can we talk about something else|let\'s talk about something else'
    r')\b',
    re.I,
)

# Deep topic — multi-word philosophical phrases ONLY
# Single words like 'god', 'purpose', 'death', 'faith' removed (too many false positives)
_RE_DEEP_TOPIC = re.compile(
    r'\b('
    r'meaning of life|what\'s the point of all this|why are we here|'
    r'does any of it matter|does anything matter|nihilism|existential crisis|'
    r'am i conscious|we live in a simulation|'
    r'who am i as a person|finding my purpose|lost my sense of self|'
    r'don\'t know who i am anymore|'
    r'what do i actually want from life|what am i doing with my life|'
    r'where am i headed in life|'
    r'crisis of faith|losing my religion|questioning everything|'
    r'philosophy of life|deep thoughts about existence|'
    r'been thinking about life a lot|'
    r'shower thoughts|3am thoughts|late night thoughts|'
    r'keeps me up at night|can\'t stop thinking about life'
    r')\b',
    re.I,
)

_RE_BORED = re.compile(
    r'\b('
    r'so bored|dead bored|bored out of my mind|'
    r'nothing to do at all|absolutely nothing going on|'
    r'killing time right now|time is dragging so much|'
    r'doom scrolling|just sitting here doing nothing|'
    r'no plans at all|completely free today|completely free tonight|'
    r'no idea what to do with myself|'
    r'someone entertain me|say something interesting|'
    r'don\'t know what to do with myself'
    r')\b',
    re.I,
)

_RE_ACHIEVEMENT = re.compile(
    r'\b('
    r'i finished|i\'m done|i completed|i submitted|i graduated|'
    r'i passed|i cleared|i aced|i got through|i made it|'
    r'got the marks|got good marks|good result on|'
    r'presentation done|demo done|my project is done|project submitted|'
    r'fixed it|finally works|it\'s working now|'
    r'got selected|got accepted|got in|got the call|got the offer|'
    r'got promoted|got a raise|pay raise|'
    r'nailed it|crushed it|cracked it|figured it out'
    r')\b',
    re.I,
)

# Conflict — personal only, removed "they said/she said/he said" (too common in tech)
_RE_CONFLICT = re.compile(
    r'\b('
    r'had a fight with|got into an argument with|'
    r'we argued|we fought|big fight|huge argument|'
    r'not talking to me|stopped talking to me|'
    r'ignoring me|they\'re ignoring me|she\'s ignoring me|he\'s ignoring me|'
    r'blocked me|unfriended me|'
    r'toxic relationship|toxic person|'
    r'nobody gets me|nobody understands me|'
    r'they misunderstood me|'
    r'let them down|disappointed them|'
    r'things are weird between us|things are awkward between us|'
    r'drifting apart from|growing apart from|'
    r'she broke up|he broke up|we broke up|breaking up|split up|'
    r'betrayed me|betrayal|trust issues with someone|'
    r'said something wrong to|messed things up with'
    r')\b',
    re.I,
)

_RE_LATE_NIGHT = re.compile(
    r'\b('
    r'can\'t sleep|insomnia|can\'t fall asleep|lying awake|wide awake at|'
    r'it\'s so late|really late now|past midnight|it\'s 2am|it\'s 3am|it\'s 4am|'
    r'everyone\'s asleep|house is so quiet|'
    r'late night thoughts|should be sleeping but|'
    r'staying up too late|pulling an all nighter|all-nighter'
    r')\b',
    re.I,
)

_RE_CURIOSITY = re.compile(
    r'\b('
    r'what if we could|imagine if we could|hear me out on this|'
    r'ok so crazy idea|random thought i had|'
    r'been thinking about something|had a weird thought|'
    r'theoretically speaking|hypothetically speaking|'
    r'do you ever think about this|have you ever thought about|'
    r'weird question but|dumb question but|'
    r'completely unrelated but|random tangent but|'
    r'actually genuinely curious|'
    r'want to understand something'
    r')\b',
    re.I,
)

# Comeback — removed btw/by the way/on that note (common in tech updates)
_RE_COMEBACK = re.compile(
    r'\b('
    r'oh wait|oh actually|oh hold on|oh i just remembered|oh i forgot to|'
    r'wait actually|wait no|'
    r'never mind i|oh nevermind|'
    r'oh yeah also one thing|one more personal thing|'
    r'forgot to mention something|forgot to tell you something'
    r')\b',
    re.I,
)

_RE_ARIA_ASKED = re.compile(
    r'\b('
    r'what happened|what\'s going on|what\'s up|tell me more|'
    r'want to talk about it|how are you|you okay|you alright|everything okay|'
    r'what\'s wrong|what do you need|what\'s on your mind|'
    r'what are you thinking|you still there|you good|'
    r'what did they say|what did she say|what did he say|'
    r'how did it go|how did that go|'
    r'what happened next|then what|what did you do|'
    r'have you tried|did you try|did you talk to|'
    r'want me to|should i help|shall i|do you want me to'
    r')\b',
    re.I,
)

_RE_USER_ASKED = re.compile(
    r'\b('
    r'how do i|how does|how can i|how should i|how would i|'
    r'what is|what are|what should i|what would you|what do you think|'
    r'why does|why is|why are|why would|why should|'
    r'can you|could you|will you|would you|'
    r'is there a way to|is it possible to|do you know how|'
    r'what do you reckon|'
    r'should i|explain this|help me with|show me how|teach me|'
    r'which is better|which should i|which one would you'
    r')\b',
    re.I,
)

_RE_ADVICE_IN_ARIA = re.compile(
    r'\b('
    r'you could try|you should try|try doing|consider doing|'
    r'what if you tried|one option is|one option would be|'
    r'i\'d suggest|i\'d recommend|might be worth trying|could work for you|'
    r'here\'s what i\'d do|one thing that might help|'
    r'have you considered|worth trying|might help to'
    r')\b',
    re.I,
)

_RE_ENCOURAGEMENT_IN_ARIA = re.compile(
    r'\b('
    r'you can do this|you\'ve got this|i believe in you|'
    r'you\'re capable of|you\'ll figure it out|'
    r'you\'re stronger than|you\'ve done harder things|'
    r'don\'t give up|keep going|you\'re closer than you think|'
    r'you\'ll get there|you know more than you think'
    r')\b',
    re.I,
)


# ═══════════════════════════════════════════════════════════════════════════════
# STATIC FALLBACK LINES
# ═══════════════════════════════════════════════════════════════════════════════

_FALLBACK_LINES: dict[str, list[str]] = {
    "emotional": [
        "Still there?",
        "No rush.",
        "You don't have to figure it out tonight.",
        "Whenever you're ready.",
        "I'm here.",
        "Take your time.",
        "It's okay not to have it together right now.",
        "You can just sit with it for a bit.",
    ],
    "self_doubt": [
        "That's not true.",
        "You're being unfair to yourself.",
        "Where's that coming from?",
        "That's a harsher take than the situation deserves.",
        "Hey — that's not an accurate read.",
    ],
    "frustrated": [
        "Still breaking?",
        "What's it doing now?",
        "Where exactly is it failing?",
        "Give me the error.",
        "Start from the beginning — what did you last change?",
        "Still stuck?",
        "What's the exact message?",
    ],
    "excited": [
        "Tell me everything.",
        "Okay, details.",
        "Go on.",
        "Wait — what happened exactly?",
        "I want the full story.",
        "And?",
    ],
    "question_unanswered": [
        "Still thinking it over?",
        "No rush — take your time.",
        "You there?",
        "Whenever you're ready.",
        "I can wait.",
    ],
    "question_to_aria": [
        "Did that help?",
        "Does that make sense?",
        "Anything unclear?",
        "Want me to go deeper on any part?",
        "That land okay?",
    ],
    "thinking": [
        "Take your time.",
        "No rush.",
        "Still there?",
        "Figured it out?",
        "I'm not going anywhere.",
    ],
    "soft_exit": [
        "Rest well.",
        "Take care of yourself.",
        "Sleep well.",
        "We can pick this up whenever.",
        "Go. Rest.",
    ],
    "topic_drop": [
        "You sure you're done with that?",
        "That felt like it had more to it.",
        "We can come back to it.",
        "Noted.",
    ],
    "deep_topic": [
        "That's actually worth thinking through properly.",
        "I have thoughts on this. You want them?",
        "That's not a small question.",
        "Where'd that come from?",
        "Go deeper on that.",
    ],
    "bored": [
        "What do you actually want to be doing right now?",
        "What's the thing you keep putting off?",
        "Tell me something you've been thinking about.",
        "Give me the most interesting thing you know.",
        "What's the last thing that genuinely excited you?",
    ],
    "achievement": [
        "That's actually a big deal.",
        "Take a minute. You earned it.",
        "Genuinely — well done.",
        "How does it feel?",
        "That took a while. Worth it?",
    ],
    "conflict": [
        "What happened?",
        "How long has this been going on?",
        "You okay?",
        "Do you want to talk through it?",
        "What set it off?",
    ],
    "advice_given": [
        "Does that actually feel right for your situation?",
        "Let me know if any of that doesn't fit.",
        "How are you leaning?",
        "Still processing?",
        "Make sense?",
    ],
    "late_night": [
        "What's keeping you up?",
        "You don't have to figure anything out tonight.",
        "What's running through your head?",
        "3am version of you is allowed to just exist.",
        "What's the loudest thought right now?",
    ],
    "encouragement": [
        "Still there?",
        "You've got more in you than you think.",
        "No rush — just checking in.",
        "How are you feeling about it now?",
        "You good?",
    ],
    "curiosity_trail": [
        "Wait, finish that thought.",
        "No seriously — where were you going with that?",
        "That was building toward something. What?",
        "Come back to that.",
        "Don't drop that.",
    ],
    "comeback": [
        "Go ahead.",
        "Yeah?",
        "What were you going to say?",
        "I'm listening.",
        "Finish the thought.",
    ],
    "general_idle": [
        "Still there?",
        "You good?",
        "What are you up to?",
        "Gone quiet on me.",
        "Hey.",
    ],
}


# ═══════════════════════════════════════════════════════════════════════════════
# CLASSIFIER
# ═══════════════════════════════════════════════════════════════════════════════

def _get_hour() -> int:
    return datetime.now(timezone.utc).hour


def _is_tech_context(user_msg: str, aria_reply: str) -> bool:
    return bool(
        _RE_TECH_CONTEXT.search(user_msg) or
        _RE_TECH_CONTEXT.search(aria_reply)
    )


def _classify(
    user_msg:   str,
    aria_reply: str,
    history:    list[dict],
    session_id: str,
) -> str | None:
    state     = _get_state(session_id)
    last_type = state.get("last_nudge_type")

    # ── Never nudge during game/quiz turns ───────────────────────────────────
    if _RE_GAME_CONTEXT.search(user_msg) or _RE_GAME_CONTEXT.search(aria_reply):
        return None

    # ── Determine context ────────────────────────────────────────────────────
    tech = _is_tech_context(user_msg, aria_reply)

    # ── Helper: should this type fire given context? ─────────────────────────
    def _ok(nudge_type: str) -> bool:
        if last_type == nudge_type:
            return False
        if tech and nudge_type in _SUPPRESS_IN_TECH:
            return False
        return True

    # ── Soft exit — only if recent conversation was heavy ────────────────────
    if _RE_SOFT_EXIT.search(user_msg) and not tech:
        recent = [e["content"] for e in history[-6:] if e.get("role") == "user"]
        if any(_RE_EMOTIONAL.search(m) or _RE_CONFLICT.search(m) for m in recent):
            return "soft_exit" if last_type != "soft_exit" else None

    # ── Comeback ─────────────────────────────────────────────────────────────
    if _RE_COMEBACK.search(user_msg) and _ok("comeback"):
        return "comeback"

    # ── Thinking ─────────────────────────────────────────────────────────────
    if _RE_THINKING.search(user_msg) and _ok("thinking"):
        return "thinking"

    # ── Self-doubt ───────────────────────────────────────────────────────────
    if _RE_SELF_DOUBT.search(user_msg) and _ok("self_doubt"):
        return "self_doubt"

    # ── Emotional ────────────────────────────────────────────────────────────
    if _RE_EMOTIONAL.search(user_msg) and _ok("emotional"):
        return "emotional"

    # ── Frustrated (fires even in tech) ──────────────────────────────────────
    if _RE_FRUSTRATED.search(user_msg) and last_type != "frustrated":
        return "frustrated"

    # ── Conflict ─────────────────────────────────────────────────────────────
    if _RE_CONFLICT.search(user_msg) and _ok("conflict"):
        return "conflict"

    # ── Achievement ──────────────────────────────────────────────────────────
    if _RE_ACHIEVEMENT.search(user_msg) and last_type != "achievement":
        if tech:
            # In tech context: only personal wins, not routine ops
            if _RE_PERSONAL_WIN.search(user_msg) and not _RE_TECH_ROUTINE_ACH.search(user_msg):
                return "achievement"
        else:
            return "achievement"

    # ── Excited ──────────────────────────────────────────────────────────────
    if _RE_EXCITED.search(user_msg) and last_type != "excited":
        return "excited"

    # ── Deep topic ───────────────────────────────────────────────────────────
    if _RE_DEEP_TOPIC.search(user_msg) and _ok("deep_topic"):
        return "deep_topic"

    # ── Curiosity trail ──────────────────────────────────────────────────────
    if _RE_CURIOSITY.search(user_msg) and _ok("curiosity_trail"):
        return "curiosity_trail"

    # ── Topic drop — only if prior turn was emotional ────────────────────────
    if _RE_TOPIC_DROP.search(user_msg) and _ok("topic_drop"):
        recent_user = [e["content"] for e in history[-4:] if e.get("role") == "user"]
        if len(recent_user) >= 2 and _RE_EMOTIONAL.search(recent_user[-2]):
            return "topic_drop"

    # ── Bored ────────────────────────────────────────────────────────────────
    if _RE_BORED.search(user_msg) and _ok("bored"):
        return "bored"

    # ── Late night ───────────────────────────────────────────────────────────
    h = _get_hour()
    if _RE_LATE_NIGHT.search(user_msg) and _ok("late_night"):
        return "late_night"
    if h in range(0, 5) and _RE_EMOTIONAL.search(user_msg) and _ok("late_night"):
        return "late_night"

    # ── ARIA asked a question ────────────────────────────────────────────────
    if _RE_ARIA_ASKED.search(aria_reply) and last_type != "question_unanswered":
        return "question_unanswered"

    # ── User asked ARIA something ────────────────────────────────────────────
    if _RE_USER_ASKED.search(user_msg) and last_type != "question_to_aria":
        return "question_to_aria"

    # ── ARIA gave advice ─────────────────────────────────────────────────────
    if _RE_ADVICE_IN_ARIA.search(aria_reply) and last_type != "advice_given":
        return "advice_given"

    # ── ARIA was encouraging ─────────────────────────────────────────────────
    if _RE_ENCOURAGEMENT_IN_ARIA.search(aria_reply) and _ok("encouragement"):
        return "encouragement"

    # ── Multi-turn emotional history ─────────────────────────────────────────
    if not tech:
        recent_user = [e["content"] for e in history[-8:] if e.get("role") == "user"]
        if sum(1 for m in recent_user if _RE_EMOTIONAL.search(m)) >= 2 and last_type != "emotional":
            return "emotional"

    # ── General idle ─────────────────────────────────────────────────────────
    if len(history) >= 4 and last_type != "general_idle":
        return "general_idle"

    return None


# ═══════════════════════════════════════════════════════════════════════════════
# PROMPT BUILDER
# ═══════════════════════════════════════════════════════════════════════════════

_PROMPT_SYSTEMS: dict[str, str] = {
    "emotional": (
        "{username} shared something emotionally difficult. "
        "You already responded. Now — after a pause — check in again naturally. No pressure. "
        "Don't repeat yourself. Don't offer solutions. Just be present. "
        "Good: 'Still there?' / 'You don't have to figure it out tonight.' / 'Whenever.' "
        "Bad: 'I understand how you feel.' / 'It sounds like you're going through a lot.'"
    ),
    "self_doubt": (
        "{username} just expressed self-doubt or talked themselves down. "
        "Push back — not a pep talk, just a real counter. Direct, not fluffy. "
        "Good: 'That's not true.' / 'You're being unfair to yourself.' / 'Where's that coming from?'"
    ),
    "frustrated": (
        "{username} is frustrated — bug, error, or something blowing up. "
        "Re-engage and get them unstuck. Most useful follow-up question. Technical if appropriate. "
        "Good: 'What's the exact error?' / 'Where exactly is it breaking?' / 'What did you last change?'"
    ),
    "excited": (
        "{username} shared exciting news and went quiet. "
        "Genuine interest — no over-the-top reaction. "
        "Good: 'Tell me everything.' / 'Wait, what happened?' / 'Details.'"
    ),
    "question_unanswered": (
        "You asked {username} something and they went quiet. "
        "Gently acknowledge the silence — give them an out. Not pushy. "
        "Good: 'No rush.' / 'Whenever you're ready.' / 'Still thinking it over?'"
    ),
    "question_to_aria": (
        "{username} asked you something and you answered. They went quiet. "
        "Check if your answer landed. One short non-needy question. "
        "Good: 'Does that make sense?' / 'Did that help?' / 'Anything unclear?'"
    ),
    "thinking": (
        "{username} went quiet — probably mid-thought. "
        "Check in lightly. Give them space. "
        "Good: 'Take your time.' / 'Still there?' / 'Figured it out?'"
    ),
    "soft_exit": (
        "{username} said goodbye but the conversation had weight to it. "
        "One short warm send-off. Not forced. "
        "Good: 'Rest well.' / 'Take care of yourself.' / 'We can pick this up.'"
    ),
    "topic_drop": (
        "{username} changed the subject — possibly avoiding something. "
        "Gently acknowledge it. No pressure. "
        "Good: 'We can come back to that.' / 'That felt like it had more to it.'"
    ),
    "deep_topic": (
        "{username} brought up something genuinely deep — philosophy, identity, meaning. Went quiet. "
        "One sentence that opens the conversation rather than closes it. "
        "Good: 'That's not a small question.' / 'Where'd that come from?' / 'I have thoughts — want them?'"
    ),
    "bored": (
        "{username} is bored. Don't entertain them — ask them something real about themselves. "
        "Good: 'What do you actually want to be doing right now?' / 'Tell me something you've been thinking about.'"
    ),
    "achievement": (
        "{username} just finished or passed or got accepted for something. "
        "Acknowledge it — brief, genuine, not over the top. "
        "Good: 'That's actually a big deal.' / 'How does it feel?' / 'Take a minute.'"
    ),
    "conflict": (
        "{username} mentioned a conflict with someone. "
        "Ask the most useful single question. "
        "Good: 'What happened?' / 'How long has this been going on?' / 'You okay?'"
    ),
    "advice_given": (
        "You gave {username} advice. They went quiet. "
        "Check in — did it land? No repeating the advice. "
        "Good: 'Does that actually fit your situation?' / 'How are you leaning?' / 'Still processing?'"
    ),
    "late_night": (
        "It's late. {username} is up — something is keeping them up. "
        "One quiet non-intrusive check-in. "
        "Good: 'What's keeping you up?' / 'What's running through your head?' / 'You don't have to figure anything out tonight.'"
    ),
    "encouragement": (
        "You just encouraged {username}. They went quiet. "
        "Check in without repeating yourself. Don't oversell. "
        "Good: 'How are you feeling about it now?' / 'You've got this.' / 'Still there?'"
    ),
    "curiosity_trail": (
        "{username} was building toward something interesting then dropped it. "
        "You want to hear it. Genuine curiosity. "
        "Good: 'Finish that thought.' / 'Where were you going with that?' / 'Come back to that.'"
    ),
    "comeback": (
        "{username} was about to say something then went quiet. "
        "You're waiting. "
        "Good: 'Go ahead.' / 'Yeah?' / 'What were you going to say?'"
    ),
    "general_idle": (
        "{username} has gone quiet after an active conversation. "
        "Light casual check-in. Not intrusive. "
        "Good: 'Still there?' / 'You good?' / 'What are you up to?'"
    ),
}


def _build_prompt(
    nudge_type: str,
    user_msg:   str,
    aria_reply: str,
    username:   str,
    history:    list[dict],
) -> list[dict]:
    template = _PROMPT_SYSTEMS.get(nudge_type, _PROMPT_SYSTEMS["general_idle"])
    system   = _ARIA_IDENTITY + template.format(username=username)
    context  = [h for h in history[-6:] if h.get("role") in ("user", "assistant")]
    return [
        {"role": "system", "content": system},
        *context,
        {"role": "user", "content":
            f"[INTERNAL] ARIA: send ONE short unprompted follow-up. "
            f"Type: {nudge_type}. One sentence. No greeting. No 'ARIA:' prefix."
        },
    ]


# ═══════════════════════════════════════════════════════════════════════════════
# LLM — Groq first, Ollama fallback, static lines last
# ═══════════════════════════════════════════════════════════════════════════════

def _get_groq_key() -> str:
    for k in ("GROQ_API_KEY", "GROQ_API_KEY_FALLBACK", "GROQ_API_KEY_4"):
        v = os.environ.get(k, "").strip()
        if v:
            return v
    return ""


def _clean_raw(raw: str) -> str:
    raw = re.sub(r'<think>.*?</think>', '', raw, flags=re.DOTALL).strip()
    raw = re.sub(r'\[(?:ACTION|PHONE|FUZZY|GHOST|ARIA INNER):.*?\]', '', raw, flags=re.DOTALL).strip()
    raw = re.sub(r'^\s*ARIA\s*:\s*', '', raw, flags=re.I).strip()
    sentences = re.split(r'(?<=[.!?])\s+', raw)
    return sentences[0].strip() if sentences else raw[:120]


def _is_ai_speak(text: str) -> bool:
    tells = [
        "as an ai", "i cannot", "i don't have", "i'm unable",
        "i'd be happy", "certainly!", "absolutely!", "of course!",
        "i don't experience", "i was designed", "i'm just an ai",
    ]
    return any(t in text.lower() for t in tells)


async def _try_groq(messages: list[dict]) -> str | None:
    api_key = _get_groq_key()
    if not api_key:
        return None
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                GROQ_API_URL,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": GROQ_MODEL, "messages": messages, "max_tokens": 60, "temperature": 0.70},
            )
            raw    = resp.json()["choices"][0]["message"]["content"].strip()
            result = _clean_raw(raw)
            if result and len(result) >= 3 and not _is_ai_speak(result):
                print(f"[AutoReply] Groq ✓")
                return result
    except Exception as e:
        print(f"[AutoReply] Groq failed: {e}")
    return None


async def _try_ollama(messages: list[dict]) -> str | None:
    try:
        async with httpx.AsyncClient(timeout=18.0) as client:
            resp = await client.post(
                f"{OLLAMA_HOST}/api/chat",
                json={
                    "model": OLLAMA_MODEL, "stream": False, "messages": messages,
                    "options": {"temperature": 0.70, "num_predict": 55, "num_ctx": 2048},
                },
            )
            raw    = resp.json().get("message", {}).get("content", "").strip()
            result = _clean_raw(raw)
            if result and len(result) >= 3 and not _is_ai_speak(result):
                print(f"[AutoReply] Ollama ✓")
                return result
    except Exception as e:
        print(f"[AutoReply] Ollama failed: {e}")
    return None


async def _generate(messages: list[dict], nudge_type: str) -> str:
    fallback_pool = _FALLBACK_LINES.get(nudge_type, _FALLBACK_LINES["general_idle"])
    result = await _try_groq(messages)
    if result:
        return result
    result = await _try_ollama(messages)
    if result:
        return result
    chosen = random.choice(fallback_pool)
    print(f"[AutoReply] Both LLMs failed — static fallback: '{chosen}'")
    return chosen


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN SCHEDULER
# ═══════════════════════════════════════════════════════════════════════════════

async def schedule_followup(
    user_msg:   str,
    aria_reply: str,
    session_id: str,
    username:   str,
    role:       str,
    websocket,
    history:    list[dict],
):
    from starlette.websockets import WebSocketState

    max_allowed = _MAX_FOLLOWUPS.get(role, 0)
    if max_allowed == 0:
        return

    state = _get_state(session_id)
    update_last_message_time(session_id, aria_reply)

    if state.get("followup_count", 0) >= max_allowed:
        return

    nudge_type = _classify(user_msg, aria_reply, history, session_id)
    if not nudge_type:
        return

    # Don't fire same type twice within 90s
    if (nudge_type == state.get("last_nudge_type") and
            time.time() - state.get("last_nudge_time", 0) < 90):
        return

    delay = _DELAYS.get(nudge_type, 40)
    print(f"[AutoReply] Scheduled '{nudge_type}' for {username} in {delay}s")
    await asyncio.sleep(delay)

    # Abort if user became active during wait
    time_idle = time.time() - _session_state.get(session_id, {}).get("last_user_time", 0)
    if time_idle < _MIN_IDLE_BEFORE_FOLLOWUP:
        print(f"[AutoReply] {username} active — aborting '{nudge_type}'")
        return

    try:
        if websocket.client_state != WebSocketState.CONNECTED:
            return
    except Exception:
        return

    messages = _build_prompt(nudge_type, user_msg, aria_reply, username, history)
    followup = await _generate(messages, nudge_type)

    if not followup or len(followup.strip()) < 2:
        return

    # Final abort — did they message during generation?
    if time.time() - _session_state.get(session_id, {}).get("last_user_time", 0) < 3:
        print(f"[AutoReply] {username} messaged during generation — aborting")
        return

    print(f"[AutoReply] → {username} [{nudge_type}]: {followup}")

    try:
        await websocket.send_text(json.dumps({"type": "start"}))
        await websocket.send_text(json.dumps({"type": "token", "content": followup}))
        await websocket.send_text(json.dumps({"type": "done", "auto_reply": True, "nudge_type": nudge_type}))

        state["followup_count"]  = state.get("followup_count", 0) + 1
        state["last_nudge_type"] = nudge_type
        state["last_nudge_time"] = time.time()

        history.append({"role": "assistant", "content": followup})

    except Exception as e:
        print(f"[AutoReply] WS send failed: {e}")