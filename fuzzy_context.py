"""
ARIA Fuzzy Context Resolver — v2
==================================
Helps ARIA understand short or ambiguous messages by looking at recent
conversation history for context.

What's new in v2:
  - Much richer verb list covering casual / Hindi-English mixed patterns
  - Slang, interjections, reactions, and filler detection
  - Game/quiz/riddle context detection
  - Emotional follow-up detection
  - Code/tech fragment detection
  - Affirmation / negation / agreement / disagreement patterns
  - Topic continuation patterns (e.g. "and then?" "so?" "what about X?")
  - Named entity carry-over (user mentions a name → carry it forward)
  - Pronoun reference resolution hints (he/she/it/they/that → last subject)
  - Question fragment patterns ("how?" "why?" "when?" "which one?")
  - Comparison/choice patterns ("the second one" "that one" "this")
  - Shopping / task / list context
  - Fix/debug/error context from code conversations

Integration:
    Call `resolve_fuzzy_context(user_msg, history)` before `build_prompt()`.
    The returned string replaces `user_message` in the prompt pipeline.
"""

import re
from typing import List, Dict, Optional

# ═══════════════════════════════════════════════════════════════════════════════
# THRESHOLDS
# ═══════════════════════════════════════════════════════════════════════════════

_SHORT_MSG_THRESHOLD = 8   # word count — below this always checked
_FRAGMENT_THRESHOLD  = 4   # definitely a fragment if under this many words
_ALWAYS_ENRICH_WORDS = 1   # single-word replies always get context


# ═══════════════════════════════════════════════════════════════════════════════
# STOP WORDS
# ═══════════════════════════════════════════════════════════════════════════════

_STOP = {
    # English articles, conjunctions, prepositions
    'i','a','an','the','is','it','to','do','you','me','my','mine','and','or',
    'in','on','at','of','for','with','can','how','what','why','when','where',
    'be','been','being','was','are','did','have','has','but','so','if',
    'just','not','no','yes','yeah','yep','nope','then','than','now','this','that',
    # Filler / conversational
    'hi','hey','hello','aria','please','help','ok','okay','hmm','um','uh','well',
    'oh','ah','ugh','huh','like','though','also','too','very','really','much',
    'more','less','some','any','all','both','few','many','most','other','same',
    # Pronouns
    'he','she','they','we','his','her','their','our','its','him','them','us',
    # Common contractions (stripped forms)
    "im","ive","id","ill","youre","youve","youd","youll",
    "its","thats","theres","heres","whats","whos",
    # Hindi/Hinglish filler
    'haan','nahi','acha','bhai','bro','yaar','kya','toh','bhi','aur','hai',
    'tha','hoga','kar','karo','karta','karti','nahi','nai','na','ho','hua',
}


# ═══════════════════════════════════════════════════════════════════════════════
# VERB DETECTION — "does this message contain a verb?"
# ═══════════════════════════════════════════════════════════════════════════════

_VERB_RE = re.compile(
    r'\b('

    # ── Core auxiliaries ─────────────────────────────────────────────────────
    r'is|are|was|were|be|been|being|am|'
    r'do|does|did|done|doing|'
    r'have|has|had|having|'
    r'can|could|will|would|shall|should|may|might|must|'
    r'need|needs|needed|ought|'

    # ── Motion & presence ────────────────────────────────────────────────────
    r'go|goes|went|going|gone|'
    r'come|comes|came|coming|'
    r'arrive|arrives|arrived|arriving|'
    r'leave|leaves|left|leaving|'
    r'stay|stays|stayed|staying|'
    r'sit|sits|sat|sitting|'
    r'stand|stands|stood|standing|'
    r'run|runs|ran|running|'
    r'walk|walks|walked|walking|'
    r'move|moves|moved|moving|'

    # ── Make / get / put / set ───────────────────────────────────────────────
    r'make|makes|made|making|'
    r'get|gets|got|getting|gotten|'
    r'put|puts|putting|'
    r'set|sets|setting|'
    r'let|lets|letting|'
    r'keep|keeps|kept|keeping|'
    r'hold|holds|held|holding|'
    r'bring|brings|brought|bringing|'
    r'take|takes|took|taken|taking|'
    r'give|gives|gave|given|giving|'
    r'send|sends|sent|sending|'
    r'receive|receives|received|receiving|'

    # ── Cognitive ────────────────────────────────────────────────────────────
    r'know|knows|knew|knowing|'
    r'think|thinks|thought|thinking|'
    r'believe|believes|believed|believing|'
    r'feel|feels|felt|feeling|'
    r'understand|understands|understood|understanding|'
    r'remember|remembers|remembered|remembering|'
    r'forget|forgets|forgot|forgetting|'
    r'learn|learns|learned|learning|'
    r'notice|notices|noticed|noticing|'
    r'realise|realize|realised|realized|realizing|'
    r'guess|guesses|guessed|guessing|'
    r'assume|assumes|assumed|assuming|'
    r'expect|expects|expected|expecting|'
    r'wonder|wonders|wondered|wondering|'
    r'decide|decides|decided|deciding|'
    r'choose|chooses|chose|chosen|choosing|'
    r'prefer|prefers|preferred|preferring|'

    # ── Communication ────────────────────────────────────────────────────────
    r'say|says|said|saying|'
    r'tell|tells|told|telling|'
    r'ask|asks|asked|asking|'
    r'reply|replies|replied|replying|'
    r'answer|answers|answered|answering|'
    r'talk|talks|talked|talking|'
    r'speak|speaks|spoke|speaking|'
    r'call|calls|called|calling|'
    r'text|texts|texted|texting|'
    r'message|messages|messaged|messaging|'
    r'chat|chats|chatted|chatting|'
    r'mention|mentions|mentioned|mentioning|'
    r'explain|explains|explained|explaining|'
    r'describe|describes|described|describing|'
    r'discuss|discusses|discussed|discussing|'
    r'share|shares|shared|sharing|'
    r'show|shows|showed|shown|showing|'

    # ── Perception ───────────────────────────────────────────────────────────
    r'see|sees|saw|seen|seeing|'
    r'look|looks|looked|looking|'
    r'watch|watches|watched|watching|'
    r'hear|hears|heard|hearing|'
    r'listen|listens|listened|listening|'
    r'read|reads|reading|'
    r'check|checks|checked|checking|'
    r'find|finds|found|finding|'
    r'search|searches|searched|searching|'

    # ── Action / task ────────────────────────────────────────────────────────
    r'try|tries|tried|trying|'
    r'use|uses|used|using|'
    r'start|starts|started|starting|'
    r'stop|stops|stopped|stopping|'
    r'end|ends|ended|ending|'
    r'finish|finishes|finished|finishing|'
    r'begin|begins|began|begun|beginning|'
    r'continue|continues|continued|continuing|'
    r'change|changes|changed|changing|'
    r'add|adds|added|adding|'
    r'remove|removes|removed|removing|'
    r'delete|deletes|deleted|deleting|'
    r'fix|fixes|fixed|fixing|'
    r'break|breaks|broke|broken|breaking|'
    r'build|builds|built|building|'
    r'create|creates|created|creating|'
    r'write|writes|wrote|written|writing|'
    r'type|types|typed|typing|'
    r'open|opens|opened|opening|'
    r'close|closes|closed|closing|'
    r'play|plays|played|playing|'
    r'work|works|worked|working|'
    r'test|tests|tested|testing|'
    r'install|installs|installed|installing|'
    r'download|downloads|downloaded|downloading|'
    r'upload|uploads|uploaded|uploading|'
    r'update|updates|updated|updating|'
    r'connect|connects|connected|connecting|'
    r'load|loads|loaded|loading|'
    r'save|saves|saved|saving|'
    r'copy|copies|copied|copying|'
    r'paste|pastes|pasted|pasting|'
    r'press|presses|pressed|pressing|'
    r'click|clicks|clicked|clicking|'
    r'enable|enables|enabled|enabling|'
    r'disable|disables|disabled|disabling|'
    r'configure|configures|configured|configuring|'
    r'deploy|deploys|deployed|deploying|'

    # ── Social / emotional ───────────────────────────────────────────────────
    r'like|likes|liked|liking|'
    r'love|loves|loved|loving|'
    r'hate|hates|hated|hating|'
    r'enjoy|enjoys|enjoyed|enjoying|'
    r'want|wants|wanted|wanting|'
    r'miss|misses|missed|missing|'
    r'help|helps|helped|helping|'
    r'support|supports|supported|supporting|'
    r'care|cares|cared|caring|'
    r'worry|worries|worried|worrying|'
    r'hurt|hurts|hurting|'
    r'laugh|laughs|laughed|laughing|'
    r'cry|cries|cried|crying|'
    r'smile|smiles|smiled|smiling|'

    # ── Hindi/Hinglish verbs ─────────────────────────────────────────────────
    r'karna|karta|karti|karo|kiya|'
    r'bata|batao|batana|'
    r'lena|leta|leti|lelo|'
    r'dena|deta|deti|dedo|'
    r'aana|aata|aati|aao|'
    r'jaana|jaata|jaati|jao|'
    r'bolna|bolta|bolti|bolo|'
    r'samajhna|samajh|samjho|'
    r'dekhna|dekho|dekh|'
    r'sunna|suno|sun|'
    r'padhna|padh|'
    r'likhna|likh|'
    r'banana|bana|banao|'
    r'khelna|khelo|khel'

    r')\b', re.I
)


# ═══════════════════════════════════════════════════════════════════════════════
# SPECIAL PATTERN RECOGNITION
# ═══════════════════════════════════════════════════════════════════════════════

# Single-word question words that always need context
_QUESTION_WORDS_RE = re.compile(
    r'^(how|why|when|where|who|which|what|whose|huh|really|seriously|'
    r'right|correct|wrong|sure|actually|though|anyway|'
    r'kaise|kyun|kab|kahan|kaun|kya)\??\.?$',
    re.I
)

# Pure affirmations
_AFFIRMATION_RE = re.compile(
    r'^(yes|yeah|yep|yup|ya|yah|sure|ok|okay|alright|right|correct|'
    r'exactly|precisely|absolutely|definitely|of course|obviously|'
    r'agreed|true|fair|fair enough|makes sense|got it|sounds good|'
    r'perfect|great|nice|cool|sweet|awesome|done|works|working|'
    r'haan|bilkul|theek|sahi|sahi hai|thik hai|accha|acha|'
    r'ik|ight|aight|yessir|bet|fr|frfr|lowkey|facts)\b[.!]?$',
    re.I
)

# Pure negations
_NEGATION_RE = re.compile(
    r'^(no|nope|nah|never|not really|not at all|'
    r'disagree|wrong|incorrect|false|'
    r'na|nahi|nahin|'
    r'absolutely not|definitely not|hell no|nah bro|'
    r'idts|idk|idc)\b[.!]?$',
    re.I
)

# Continuations / follow-up prompts
_CONTINUATION_RE = re.compile(
    r'^(and\??|then\??|so\??|next\??|after that\??|'
    r'what then\??|what next\??|and then\??|go on\??|'
    r'continue\??|keep going\??|more\??|tell me more\??|'
    r'elaborate\??|why\??|how\??|'
    r'really\??|oh\??|wait\??|'
    r'phir\??|phir kya\??|aage\??|bolo\??|'
    r'interesting|oh interesting|wow|nice|cool|damn|whoa|woah|'
    r'lol|lmao|haha|hahaha|ikr|omg|oof)\s*[.!]?$',
    re.I
)

# Pronoun-only references
_PRONOUN_REF_RE = re.compile(
    r'^(he|she|it|they|that|this|those|these|'
    r'him|her|them|his|hers|its|their|'
    r'the one|that one|this one|the other|the other one|'
    r'woh|ye|yeh|unka|uska)\b',
    re.I
)

# Ordinal / selection patterns
_SELECTION_RE = re.compile(
    r'^(the\s+)?(first|second|third|fourth|fifth|'
    r'1st|2nd|3rd|4th|5th|'
    r'option\s+[1-5a-e]|number\s+[1-5]|'
    r'[1-5]\.?|[a-e]\.?|'
    r'top one|last one|bottom one|that one|this one|'
    r'the former|the latter|both|neither|all of them)\s*[.!]?$',
    re.I
)

# Tech/code fragments
_TECH_FRAGMENT_RE = re.compile(
    r'^(error\??|bug\??|crash\??|broken\??|'
    r'fixed\??|working\??|not working\??|'
    r'same error\??|still broken\??|still not working\??|'
    r'does it work\??|works now\??|it broke\??|'
    r'which one\??|the new one\??|the old one\??|'
    r'output\??|result\??|logs?\??|'
    r'port\??|server\??|api\??|endpoint\??|'
    r'deployed\??|running\??|not running\??|'
    r'same\??|different\??|changed\??|'
    r'console\??|terminal\??|traceback\??|'
    r'what does it say\??|any errors\??)\s*[.!]?$',
    re.I
)

# Game/quiz/riddle answer patterns
_GAME_ANSWER_RE = re.compile(
    r'\b(correct|right|wrong|answer|guess|solution|option|choice|'
    r'is it|could it be|maybe|perhaps|i think|my answer|'
    r'final answer|going with|i\'ll go with|i pick|i choose|'
    r'is that right|am i right|is this correct)\b',
    re.I
)

# Emotional reactions
_EMOTIONAL_REACT_RE = re.compile(
    r'^(oh no|oh wow|omg|oh my god|wait what|what the|wtf|'
    r'that\'s bad|that\'s good|that\'s great|that\'s terrible|'
    r'oh god|oh damn|damn|dang|yikes|oof|bruh|bro|man|'
    r'seriously\??|really\??|no way|shut up|are you serious|'
    r'that sucks|that\'s sad|poor [a-z]+|'
    r'aww|awww|aww no|'
    r'arre|arrey|ugh|ayyyy|ayye|'
    r'fr tho|no way bro|bro what|bro no)\b\s*[.!?]?$',
    re.I
)

# Time/scheduling fragments
_TIME_FRAGMENT_RE = re.compile(
    r'^(tomorrow|today|tonight|this week|next week|'
    r'in the morning|at night|later|soon|now|right now|asap|'
    r'monday|tuesday|wednesday|thursday|friday|saturday|sunday|'
    r'when\??|what time\??|how long\??|how soon\??|by when\??)\s*[.!]?$',
    re.I
)

# Comparison fragments
_COMPARISON_RE = re.compile(
    r'^(better\??|worse\??|faster\??|slower\??|bigger\??|smaller\??|'
    r'easier\??|harder\??|cheaper\??|more expensive\??|'
    r'which is better\??|which one\??|compared to what\??|'
    r'vs\.?\??|versus\??|or\??|diff\??|difference\??)\s*[.!]?$',
    re.I
)

# Shopping/list fragments
_SHOPPING_RE = re.compile(
    r'^(add|remove|delete|check off|uncheck|mark done|done|'
    r'buy|bought|need to buy|on the list|'
    r'how much\??|price\??|cost\??|how many\??|quantity\??)\s*[.!]?$',
    re.I
)

# Person name fragment (user just types a name)
_NAME_FRAGMENT_RE = re.compile(
    r'^[A-Z][a-z]{1,14}(\s+[A-Z][a-z]{1,14})?\??[.!]?$'
)

# Filler/slang that's conversational but needs context
_SLANG_FILLER_RE = re.compile(
    r'^(lol|lmao|lmfao|rofl|haha|hahaha|heh|hehe|'
    r'ikr|ik|idk|idc|tbh|ngl|imo|imho|fwiw|'
    r'omg|omfg|wtf|wth|smh|ffs|bruh|bro|sis|fam|g|'
    r'rn|asap|btw|fyi|afaik|iirc|tfw|'
    r'yolo|goat|based|lowkey|highkey|bet|no cap|cap|slay|vibe|'
    r'W|L|mid|fire|sus|bussin|lit|dead|'
    r'ok bro|ok sure|ok fine|ok ok|ok cool)\s*[.!?]?$',
    re.I
)

# Direct corrections / follow-up corrections ("no actually", "wait no")
_CORRECTION_RE = re.compile(
    r'^(wait|wait no|no wait|actually|no actually|correction|'
    r'i meant|i mean|i meant to say|not that|wrong|'
    r'ruko|ruk|matlab|nahi matlab)\b',
    re.I
)

# Uncertainty / thinking patterns
_THINKING_RE = re.compile(
    r'^(hmm+|hm+|umm+|um+|uhh+|uh+|err+|'
    r'let me think|let me see|give me a sec|one sec|hold on|'
    r'wait|thinking|idk yet|not sure|maybe|perhaps|could be|'
    r'soch raha|soch rahi|pata nahi)\s*[.!?]?$',
    re.I
)


# ═══════════════════════════════════════════════════════════════════════════════
# NEEDS ENRICHMENT LOGIC
# ═══════════════════════════════════════════════════════════════════════════════

def _needs_enrichment(msg: str) -> bool:
    s = msg.strip()
    words = s.split()
    wc = len(words)

    if wc <= _ALWAYS_ENRICH_WORDS:
        return True

    if _QUESTION_WORDS_RE.match(s):    return True
    if _AFFIRMATION_RE.match(s):       return True
    if _NEGATION_RE.match(s):          return True
    if _CONTINUATION_RE.match(s):      return True
    if _SLANG_FILLER_RE.match(s):      return True
    if _THINKING_RE.match(s):          return True
    if _EMOTIONAL_REACT_RE.match(s):   return True
    if _SELECTION_RE.match(s):         return True
    if _TECH_FRAGMENT_RE.match(s):     return True
    if _TIME_FRAGMENT_RE.match(s):     return True
    if _COMPARISON_RE.match(s):        return True
    if _SHOPPING_RE.match(s):          return True
    if _CORRECTION_RE.match(s):        return True

    if _PRONOUN_REF_RE.match(s) and wc <= 4:           return True

    # ← MOVE THIS UP before the verb check
    if wc <= 7 and _GAME_ANSWER_RE.search(s):           return True

    if _NAME_FRAGMENT_RE.match(s) and wc <= 2:          return True
    if wc <= _FRAGMENT_THRESHOLD:                       return True
    if wc <= _SHORT_MSG_THRESHOLD and not _VERB_RE.search(s): return True

    return False


# ═══════════════════════════════════════════════════════════════════════════════
# KEYWORD & ENTITY EXTRACTION
# ═══════════════════════════════════════════════════════════════════════════════

def _keywords(text: str) -> List[str]:
    words = re.findall(r'\b[a-zA-Z]{2,}\b', text.lower())
    return [w for w in words if w not in _STOP]


def _extract_named_entities(text: str) -> List[str]:
    """Grab probable proper nouns (capitalized mid-sentence words)."""
    return list(set(re.findall(r'(?<=\s)([A-Z][a-z]{1,14})\b', text)))[:5]


def _extract_last_subject(text: str) -> Optional[str]:
    """Find the most recent concrete subject from conversation text."""
    patterns = [
        r'\bthe\s+([a-z][a-z\s]{2,20}?)(?:\s+is|\s+was|\s+works|\s+broke|\s*[.?,])',
        r'\b([A-Z][a-z]{1,20})\s+(?:is|was|did|has|said|told)',
        r'(?:proxy|server|api|function|code|error|bug|app|model|system|component|'
        r'route|endpoint|feature|module|test|script|button|page|ui|backend|frontend)',
    ]
    for pat in patterns:
        m = re.search(pat, text, re.I)
        if m:
            try:
                return m.group(1)[:30].strip()
            except IndexError:
                return m.group(0)[:30].strip()
    return None


# ═══════════════════════════════════════════════════════════════════════════════
# CONTEXT EXTRACTION FROM HISTORY
# ═══════════════════════════════════════════════════════════════════════════════

def _extract_recent_context(history: List[Dict], turns: int = 5) -> Dict:
    """Pull the last N turns and build a rich context dictionary."""
    recent = history[-(turns * 2):]

    last_aria = ""
    last_user = ""
    aria_msgs: List[str] = []
    user_msgs: List[str] = []

    for entry in recent:
        role    = entry.get("role", "")
        content = entry.get("content", "")[:400]
        if role == "assistant":
            aria_msgs.append(content)
            last_aria = content
        elif role == "user":
            user_msgs.append(content)
            last_user = content

    all_text = " ".join(aria_msgs + user_msgs)
    keywords = _keywords(all_text)[:25]

    aria_asked_q        = bool(re.search(r'\?', last_aria))
    aria_gave_options   = bool(re.search(
        r'\b(or|option|choice|either|which|pick|select|choose between|'
        r'[123]\.|a\)|b\)|c\)|option [abc123])\b', last_aria, re.I))
    aria_was_explaining = bool(re.search(
        r'\b(because|reason|basically|essentially|what this does|'
        r'what it means|in other words|to clarify|the idea is|'
        r'step\s*[0-9]|first.*then.*finally)\b', last_aria, re.I))
    aria_was_coding     = bool(re.search(
        r'```|def |class |import |print\(|return |function|const |let |var |'
        r'if.*:|for.*:|while.*:|\.py|\.js|\.ts|\.json|\.html|error:|traceback',
        last_aria, re.I))
    aria_was_listing    = bool(re.search(
        r'(\n[-•*]\s|\n\d+\.\s|first[,.]|second[,.]|third[,.]|'
        r'also[,.]|additionally[,.]|furthermore)', last_aria, re.I))
    aria_asked_personal = bool(re.search(
        r'\b(how are you|you okay|everything okay|how do you feel|'
        r'how was|how did it go|what happened|tell me more|'
        r'you doing okay|you alright|you good)\b', last_aria, re.I))

    # Infer conversation type via keyword frequency scoring
    def _score(pattern: str) -> int:
        return len(re.findall(pattern, all_text, re.I))

    scores = {
        "tech":      _score(r'\b(code|bug|error|server|api|proxy|function|class|deploy|install|import|variable|terminal|debug|fix|crash)\b'),
        "game":      _score(r'\b(guess|answer|correct|wrong|riddle|puzzle|quiz|word game|trivia|clue|hint|play|score|win|lose)\b'),
        "emotional": _score(r'\b(sad|cry|happy|upset|worried|stress|exam|fail|love|miss|hurt|lonely|scared|excited|nervous|angry|bad day)\b'),
        "task":      _score(r'\b(todo|remind|schedule|list|task|buy|shopping|plan|meeting|deadline|appointment|alarm|set|add|remove|check)\b'),
        "social":    _score(r'\b(friend|family|relationship|college|team|piyush|soniya|he said|she said|they said|tell him|tell her)\b'),
    }
    conv_type = max(scores, key=scores.get) if max(scores.values()) > 0 else "general"

    return {
        "last_aria":           last_aria,
        "last_user":           last_user,
        "topic_keywords":      keywords,
        "aria_asked_q":        aria_asked_q,
        "aria_gave_options":   aria_gave_options,
        "aria_was_explaining": aria_was_explaining,
        "aria_was_coding":     aria_was_coding,
        "aria_was_listing":    aria_was_listing,
        "aria_asked_personal": aria_asked_personal,
        "last_subject":        _extract_last_subject(all_text),
        "named_entities":      _extract_named_entities(" ".join(aria_msgs[-1:] + user_msgs[-1:])),
        "conversation_type":   conv_type,
        "recent_aria_msgs":    aria_msgs[-2:],
        "recent_user_msgs":    user_msgs[-2:],
    }


# ═══════════════════════════════════════════════════════════════════════════════
# HINT ASSEMBLY
# ═══════════════════════════════════════════════════════════════════════════════

def _build_context_hint(msg: str, ctx: Dict) -> str:
    """
    Build a [FUZZY CONTEXT: ...] hint tailored to what kind of message this is.
    Specific pattern wins first; conversation-type fallback if nothing specific matches.
    """
    s         = msg.strip()
    parts: List[str] = []
    last_aria = ctx["last_aria"]
    last_user = ctx["last_user"]
    keywords  = ctx["topic_keywords"]
    conv_type = ctx["conversation_type"]

    # ── 1. Pure affirmation ───────────────────────────────────────────────────
    if _AFFIRMATION_RE.match(s):
        if ctx["aria_asked_q"]:
            q = re.search(r'([^.!?]*\?)', last_aria)
            parts.append(
                f'User is saying YES/AGREE to ARIA\'s question: '
                f'"{q.group(1).strip()}"' if q else
                "User is agreeing with or confirming what ARIA just said."
            )
        else:
            parts.append("User is agreeing/confirming. ARIA's last message: " + last_aria[:120])

    # ── 2. Pure negation ──────────────────────────────────────────────────────
    elif _NEGATION_RE.match(s):
        if ctx["aria_asked_q"]:
            q = re.search(r'([^.!?]*\?)', last_aria)
            parts.append(
                f'User is saying NO to ARIA\'s question: '
                f'"{q.group(1).strip()}"' if q else
                "User is disagreeing with ARIA's last statement."
            )
        else:
            parts.append("User is saying no/disagreeing. Context: " + last_aria[:120])

    # ── 3. Continuation ("and?" "so?" "then?" "more?" "wow" "lol") ───────────
    elif _CONTINUATION_RE.match(s):
        parts.append(f'User wants ARIA to continue. ARIA was saying: "{last_aria[:180].strip()}"')
        if ctx["aria_was_explaining"]:
            parts.append("ARIA was mid-explanation — continue it.")
        elif ctx["aria_was_listing"]:
            parts.append("ARIA was listing — give more items.")
        elif ctx["aria_was_coding"]:
            parts.append("ARIA was writing/discussing code — give next step.")

    # ── 4. Slang/filler with no obvious meaning ("lol", "ikr", "oof") ────────
    elif _SLANG_FILLER_RE.match(s):
        parts.append(f'User sent a slang/reaction: "{s}". This is a reaction to ARIA\'s last message: "{last_aria[:150].strip()}"')
        parts.append("Respond conversationally to their reaction, keep it natural.")

    # ── 5. Thinking/hesitation ("hmm", "let me think", "one sec") ────────────
    elif _THINKING_RE.match(s):
        parts.append(f'User is thinking/pausing. ARIA\'s last message: "{last_aria[:150].strip()}"')
        parts.append("Give them space — a short acknowledgement or gentle nudge is appropriate.")

    # ── 6. Correction ("wait", "actually", "no wait") ─────────────────────────
    elif _CORRECTION_RE.match(s):
        parts.append(f'User is correcting or revising something. Context: "{last_user[:100].strip()}" | ARIA said: "{last_aria[:100].strip()}"')
        parts.append("Let them correct/clarify — don't defend the previous statement.")

    # ── 7. Bare question words ("how?" "why?" "kya?") ─────────────────────────
    elif _QUESTION_WORDS_RE.match(s):
        parts.append(
            f'User asked just "{s}" — follow-up question about: '
            f'"{last_aria[:150].strip()}"'
        )

    # ── 8. Ordinal/selection ("second one", "option b", "1st") ───────────────
    elif _SELECTION_RE.match(s):
        if ctx["aria_gave_options"]:
            parts.append(f'User is selecting an option from: "{last_aria[:200].strip()}"')
        else:
            parts.append(f'User is referring to something by position/number. Last context: "{last_aria[:150].strip()}"')

    # ── 9. Pronoun reference ("it" "she" "that") ──────────────────────────────
    elif _PRONOUN_REF_RE.match(s) and len(s.split()) <= 4:
        subj    = ctx["last_subject"]
        ents    = ctx["named_entities"]
        if subj:
            parts.append(f'Pronoun reference. Likely refers to: "{subj}".')
        if ents:
            parts.append(f'Recently mentioned names: {", ".join(ents)}.')
        parts.append(f'ARIA\'s last message: "{last_aria[:150].strip()}"')

    # ── 10. Tech fragment ("error?" "fixed?" "still broken?") ─────────────────
    elif _TECH_FRAGMENT_RE.match(s):
        parts.append(f'Tech/code context. User asking about: "{s}". Topics: {", ".join(keywords[:8])}.')
        if ctx["last_subject"]:
            parts.append(f'Likely about: {ctx["last_subject"]}.')
        parts.append(f'ARIA\'s last message: "{last_aria[:150].strip()}"')

    # ── 11. Emotional reaction ("oh no" "damn" "bruh") ────────────────────────
    elif _EMOTIONAL_REACT_RE.match(s):
        parts.append(f'Emotional reaction to: "{last_aria[:150].strip()}"')
        parts.append("User reacted with a short phrase — acknowledge the emotion naturally.")

    # ── 12. Game/quiz answer context ──────────────────────────────────────────
    elif conv_type == "game" or (len(s.split()) <= 5 and _GAME_ANSWER_RE.search(s)):
        parts.append(
            f'Game/quiz/riddle context. '
            f'User is likely guessing or checking if "{s}" is correct. '
            f'Topics: {", ".join(keywords[:8])}.'
        )
        if ctx["aria_asked_q"]:
            q = re.search(r'([^.!?]*\?)', last_aria)
            if q:
                parts.append(f'The question was: "{q.group(1).strip()}"')

    # ── 13. Comparison fragment ────────────────────────────────────────────────
    elif _COMPARISON_RE.match(s):
        parts.append(
            f'User asking for a comparison. '
            f'Topics: {", ".join(keywords[:8])}. '
            f'ARIA\'s last message: "{last_aria[:120].strip()}"'
        )

    # ── 14. Time fragment ─────────────────────────────────────────────────────
    elif _TIME_FRAGMENT_RE.match(s):
        parts.append(
            f'Time reference: "{s}". '
            f'Likely responding to a scheduling/planning topic. '
            f'Topics: {", ".join(keywords[:8])}.'
        )

    # ── 15. Shopping/list fragment ────────────────────────────────────────────
    elif _SHOPPING_RE.match(s):
        parts.append(
            f'List/task context: "{s}". '
            f'Topics: {", ".join(keywords[:8])}. '
            f'ARIA\'s last message: "{last_aria[:120].strip()}"'
        )

    # ── 16. Name-only message ─────────────────────────────────────────────────
    elif _NAME_FRAGMENT_RE.match(s) and len(s.split()) <= 2:
        parts.append(
            f'User mentioned just a name: "{s}". '
            f'Could be: asking about this person, bringing them up in conversation context, '
            f'or wanting info about them. '
            f'Topics: {", ".join(keywords[:8])}.'
        )

    # ── 17. Generic short message — fall through ──────────────────────────────
    else:
        if ctx["aria_asked_q"]:
            q = re.search(r'([^.!?]*\?)', last_aria)
            if q:
                parts.append(f'ARIA asked: "{q.group(1).strip()}" — user\'s message is likely their answer.')
        if ctx["aria_gave_options"]:
            parts.append("ARIA just presented options — user may be selecting or asking about one.")
        if ctx["aria_asked_personal"]:
            parts.append("ARIA asked how the user is doing — interpret short reply in that emotional context.")
        if not parts:
            trimmed = last_aria[:150].strip()
            if trimmed:
                parts.append(f'ARIA\'s last message: "{trimmed}"')
        if last_user and last_user.strip() != s:
            parts.append(f'User\'s previous message: "{last_user[:80].strip()}"')
        if keywords:
            parts.append(f'Conversation topics: {", ".join(keywords[:8])}')
        type_notes = {
            "tech":      "Technical/coding conversation.",
            "game":      "Game/quiz/riddle conversation.",
            "emotional": "Emotionally themed conversation.",
            "task":      "Task/scheduling/reminder conversation.",
            "social":    "Conversation about people/relationships.",
        }
        if conv_type in type_notes:
            parts.append(type_notes[conv_type])

    parts = [p for p in parts if p]
    if not parts:
        return ""

    return (
        f"[FUZZY CONTEXT — user sent a short/ambiguous message. "
        f"Use this silently to interpret what they mean: "
        + " | ".join(parts)
        + "]"
    )


# ═══════════════════════════════════════════════════════════════════════════════
# PUBLIC API
# ═══════════════════════════════════════════════════════════════════════════════

def resolve_fuzzy_context(
    user_msg: str,
    history:  List[Dict],
    force:    bool = False,
) -> str:
    """
    Main entry point.

    Returns either:
    - Original message unchanged (if clear enough to stand alone)
    - Message with [FUZZY CONTEXT: ...] prefix injected (if ambiguous)

    Args:
        user_msg : raw message from the user (may contain [CLIENT:...] prefix)
        history  : conversation history — list of {"role": ..., "content": ...}
        force    : if True, always inject context even for longer messages

    The returned string is passed directly to build_prompt() as user_message.
    ARIA's CORE_RULES tell her to consume [FUZZY CONTEXT] hints silently.
    """
    if not user_msg or not user_msg.strip():
        return user_msg

    # Strip operational prefixes before analysis so patterns work cleanly
    clean_msg = re.sub(r'^\[CLIENT:.*?\]\s*', '', user_msg).strip()
    clean_msg = re.sub(r'^\[CURRENT DATETIME:.*?\]\n?', '', clean_msg).strip()

    if not force and not _needs_enrichment(clean_msg):
        return user_msg  # clear enough — return original untouched

    if len(history) < 2:
        return user_msg  # nothing to draw context from

    ctx  = _extract_recent_context(history, turns=5)
    hint = _build_context_hint(clean_msg, ctx)

    if not hint:
        return user_msg

    # Preserve [CLIENT:...] and datetime prefix in the final message
    prefix_match = re.match(
        r'^(\[CLIENT:.*?\]\s*)?(\[CURRENT DATETIME:.*?\]\n?)?', user_msg
    )
    prefix  = prefix_match.group(0) if prefix_match else ""
    bare    = user_msg[len(prefix):].strip()
    enriched = f"{prefix}{hint}\n{bare}" if prefix else f"{hint}\n{user_msg}"

    print(f"[FuzzyCtx] '{clean_msg[:40]}' → enriched (type={ctx['conversation_type']}, hint_len={len(hint)})")
    return enriched