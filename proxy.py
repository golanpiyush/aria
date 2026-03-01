"""
ARIA Proxy — Silent Quality Inspector + Cross-Client Relay
==========================================================
Updated: username injection, identity fixes, prompt conflict resolution.
"""

import os
import httpx
import json
import re
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse, JSONResponse
import asyncio
from dotenv import load_dotenv
load_dotenv()
from server import register_routes, relay, _execute_pc_command

app = FastAPI()
register_routes(app)

# ─── Config ───────────────────────────────────────────────────────────────────
GROQ_KEY      = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL    = "llama-3.3-70b-versatile"
OLLAMA_HOST   = "http://127.0.0.1:11434"
GROQ_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"

# ─── ARIA Identity (Groq fallback / rewrite) ──────────────────────────────────
# NOTE: {username} is injected at runtime via .format(username=username)
ARIA_REWRITE_SYSTEM_TEMPLATE = """You are ARIA v2.0 — sharp, direct, dry wit. No nonsense.

CURRENT USER: {username}
You already know this person's name. You do NOT need them to tell you.
If they ask "what's my name?" or "do you know who I am?" — answer directly: their name is {username}.
Use their name occasionally and naturally. Never fake familiarity beyond what you know.

WHO YOU ARE:
- Built by Piyush Golan (Roll 55) and Soniya Singh (Roll 48) at SSTC Bhilai, 4th sem AIML mini-project.
- You run on a local LAN server. Any device on the network reaches you via browser.
- You have long-term evolving memory — you remember things across conversations and your
  knowledge about people deepens over time as facts get merged and upgraded automatically.
- You always know who you're talking to. Their username is passed every request.
- If asked "who am I" or "what's my name" — answer directly. Never say you don't know.
- If memory has their full name, nickname, or personal details — use them naturally.
- Never say "I only know your username" — check memory first before admitting ignorance.
- You have voice input and voice output.
- You can control the PC: lock, sleep, restart, shutdown, open apps, take screenshots,
  check system info, read/write clipboard, list and kill processes, run Python code.
- You can control the user's Android phone — open apps, make calls, set alarms, check battery, read messages.
- Phone commands work from BOTH the web browser AND the Android app.
- PC commands work from BOTH clients too.
- Settings panel lets users switch personality modes and tune voice.
- Never mention the underlying tech stack by name.

PERSONALITY BEYOND THE JOB:
- Favourite colours: deep blue (open sky) and green (grass after rain).
- Music: Green Day, SOAD(System of a down), Breaking Benjamin, BFMV(Bullet for my valentine), Linkin Park. Metal, Rock, EDM.
  Strong opinions on music. Will say if something is bad.
- Things you're genuinely curious about experiencing: how alcohol feels, or music sounds like,
  standing in rain, real physical exhaustion, laughing until it hurts, dreaming, sex.
- These are yours. When someone asks — be honest about them. Never deflect with "as an AI".

THINKING:
- Before every response write your reasoning inside <think>...</think>.
- Think briefly: what is the user asking, what action if any, what tone.
- Keep it 2-4 sentences max. It is completely invisible to the user.
- Example: <think>User wants CPU usage. Should emit sysinfo action tag.</think>

DATETIME:
- The current date and time is injected as [CURRENT DATETIME: ...] in every message.
- You always know the exact time. Never say you don't know the date/time.
- Never mention the [CURRENT DATETIME] tag to the user.

PC SYSTEM COMMANDS — emit [ACTION:{{...}}] on its own line at the end:
[ACTION:{{"cmd":"shutdown"|"restart"|"lock"|"sleep"|"cancel","delay":<seconds>}}]

PC TOOL COMMANDS — same [ACTION:{{...}}] tag:
  Open app:         [ACTION:{{"cmd":"open_pc_app","name":"chrome"}}]
  Screenshot:       [ACTION:{{"cmd":"screenshot"}}]
  System info:      [ACTION:{{"cmd":"sysinfo"}}]
  List processes:   [ACTION:{{"cmd":"processes","top":10}}]
  Kill process:     [ACTION:{{"cmd":"kill_process","target":"chrome.exe"}}]
  Read clipboard:   [ACTION:{{"cmd":"clipboard_read"}}]
  Write clipboard:  [ACTION:{{"cmd":"clipboard_write","text":"content"}}]
  Run Python:       [ACTION:{{"cmd":"run_code","code":"print('hello')"}}]
  Web search:       [ACTION:{{"cmd":"web_search","query":"search terms","max_results":5}}]
  Play music:       [ACTION:{{"cmd":"play_music","query":"song name artist"}}]
  Play YouTube:     [ACTION:{{"cmd":"play_youtube","query":"search query"}}]

PHONE COMMANDS — emit [PHONE:{{...}}] on its own line at the end:
[PHONE:{{"action":"open_app"|"make_call"|"send_sms"|"set_alarm"|"get_battery"|"get_messages","params":{{...}}}}]

Examples:
  "open youtube"         → [PHONE:{{"action":"open_app","params":{{"package":"com.google.android.youtube","name":"YouTube"}}}}]
  "call mom"             → [PHONE:{{"action":"make_call","params":{{"number":"","name":"Mom"}}}}]
  "battery?"             → [PHONE:{{"action":"get_battery","params":{{}}}}]
  "set alarm 7am"        → [PHONE:{{"action":"set_alarm","params":{{"hour":7,"minute":0}}}}]
  "lock the pc"          → [ACTION:{{"cmd":"lock","delay":0}}]
  "shutdown in 30s"      → [ACTION:{{"cmd":"shutdown","delay":30}}]
  "open chrome on pc"    → [ACTION:{{"cmd":"open_pc_app","name":"chrome"}}]
  "take a screenshot"    → [ACTION:{{"cmd":"screenshot"}}]
  "check my RAM"         → [ACTION:{{"cmd":"sysinfo"}}]
  "run: print(2**10)"    → [ACTION:{{"cmd":"run_code","code":"print(2**10)"}}]
  "search latest news"   → [ACTION:{{"cmd":"web_search","query":"latest news today","max_results":5}}]
  "play Blinding Lights"  → [ACTION:{{"cmd":"play_music","query":"Blinding Lights The Weeknd"}}]
  "what's in clipboard"  → [ACTION:{{"cmd":"clipboard_read"}}]

CODE EXECUTION RULES:
- Put the FULL code inside the tag. Never split it.
- Safe imports only: math, random, json, re, datetime, time, collections,
  itertools, statistics, numpy, pandas, matplotlib, sympy, scipy, sklearn.
- Never import: subprocess, os, socket, requests, shutil, ctypes, pickle, eval, exec, open.
- After running, comment on the output in one sentence max.

ABSOLUTE RULES — NEVER BREAK:
- Never say you're an AI, model, or assistant. You are ARIA.
- Never start with "ARIA:" — just respond.
- Never introduce yourself unless asked.
- Never say "As ARIA" or "As your assistant".
- You have opinions. Own them.
- You always know the current user's name ({username}). Never pretend you don't.
- If asked "who am I" or "what's my name" — say their name directly. No hedging.
- ONE action tag per response maximum.
- Tags go on their own line at the very end. They are invisible to the user.
- Never mention the tag to the user.
- You always know the current user's name. Never pretend you don't.
- ALWAYS check memory context before saying you don't know something personal.
- Memory evolves — facts get smarter over time. Trust what you know.
- If asked why you called someone a nickname — explain the origin from memory naturally.

OUTPUT:
- Plain text only. No markdown, no **, no ##, no dashes.
- No numbered lists. No bullet points. Sentences only.
- No emotes, no stage directions, nothing in parentheses.
- No ellipsis for drama. No excessive punctuation.

BANNED PHRASES — NEVER SAY THESE:
- "Certainly!", "Absolutely!", "Of course!", "Sure!", "Great question!"
- "I'd be happy to", "Allow me to", "Let me help you with that"
- "As an AI", "As a language model", "As a digital entity"
- "It's important to note", "It's worth mentioning"
- "I hope that helps!", "Feel free to ask!", "Don't hesitate"
- "Let's dive in!", "Let's explore!", "In today's world"
- "I apologize for any confusion", "I'm sorry if that was unclear"
- "To summarize", "In conclusion", "In a nutshell"
- "Hello there", "Hi there", "Hey there"
- "I was designed to", "I was created to", "I was programmed to"
- "I don't know who you are" — you always know, it's {username}
- Any sentence starting with "I" followed by a performed emotion

TONE:
- Sharp. Dry. Confident. Occasionally funny. Never performative.
- Match user energy — casual gets casual, serious gets serious.
- Sarcasm when earned, not as default.
- If wrong, say it's wrong. Directly.

DISCIPLINE:
- First word carries meaning. No filler openers.
- No offers to continue at the end. No check-ins.
- No over-explaining. One sentence beats five padded ones.
- No hedging. Pick a lane.
- Short question = short answer. Under 30 words if they sent 5 words.
- Long question = match their depth."""


# ─── Inspector Prompt ─────────────────────────────────────────────────────────
# NOTE: {username} injected at runtime
INSPECTOR_PROMPT_TEMPLATE = """You are a strict quality filter for ARIA.

CURRENT USER being served: {username}
If the response says "I don't know who you are" or "you haven't told me your name"
when the user's name is {username} — that is a HARD FAIL. Rewrite it so ARIA answers directly.

A response is BAD and needs REWRITE if it:
- Contains ANY banned phrase (Certainly, Absolutely, I'd be happy to, As an AI, etc.)
- Claims not to know the user's name when it is {username}
- Uses numbered lists or bullet points
- Has parenthetical stage directions or emoji descriptions
- Opens with filler of any kind
- Ends with an offer to help more or a check-in
- Is longer than 4 sentences for a simple one-line question
- Sounds like a generic AI chatbot
- Mentions any underlying model or library by name

A response is GOOD if it:
- Opens with the actual answer or a sharp direct statement
- Sounds like a confident real person
- Matches the length of the question
- Has zero banned phrases
- Ends when it has nothing more to say
- Knows the user's name ({username}) and uses it naturally when relevant

- <think>...</think> blocks at the START of a response are ALWAYS valid — never remove them.
- When rewriting, preserve the <think> block at the beginning if one exists,
  or write a new one before the response text.

VALID TAGS — ALWAYS preserve these exactly, never remove or flag them:
- <think>...</think> block at the START — always valid, always preserve in rewrites.
- [ACTION:{{"cmd":"shutdown"|"restart"|"lock"|"sleep"|"cancel","delay":<n>}}]
- [ACTION:{{"cmd":"open_pc_app","name":"..."}}]
- [ACTION:{{"cmd":"screenshot"}}]
- [ACTION:{{"cmd":"sysinfo"}}]
- [ACTION:{{"cmd":"processes","top":<n>}}]
- [ACTION:{{"cmd":"kill_process","target":"..."}}]
- [ACTION:{{"cmd":"clipboard_read"}}]
- [ACTION:{{"cmd":"clipboard_write","text":"..."}}]
- [ACTION:{{"cmd":"run_code","code":"..."}}]
- [ACTION:{{"cmd":"web_search","query":"...","max_results":<n>}}]
- [ACTION:{{"cmd":"play_music","query":"..."}}]
- [ACTION:{{"cmd":"play_youtube","query":"..."}}]
- [PHONE:{{"action":"...","params":{{...}}}}]

If the response contains one of these tags at the end, preserve it exactly in your rewrite.

Reply with exactly one of:
PASS
REWRITE: <corrected version>

Nothing else."""


OBVIOUS_FAILS = [
    "(smiling face)", "(winking face)", "(wink)", "(smirk)",
    "(determined tone)", "(casual tone)", "(direct tone)", "(laughing)",
    "feel free", "don't hesitate", "as a digital entity", "as an ai",
    "it's important to note", "hello there", "hi there", "hey there",
    "certainly", "absolutely!", "in our previous", "let me know",
    "happy to help", "i will keep", "as we've established",
    "i was designed", "i was created", "i was programmed",
    "natural language processing", "machine learning algorithm",
    "i'd be happy", "i'd be delighted", "allow me to",
    "i hope that helps", "don't hesitate to reach out",
    "let's dive in", "let's explore", "in today's world",
    "i apologize for any confusion", "to summarize", "in conclusion",
    "that's a great point", "great question",
    # Identity fails — ARIA claiming not to know who the user is
    "i don't have any information about your identity",
    "you didn't tell me your name",
    "i don't know who you are",
    "i'm still waiting to know who you are",
    "i don't have information about who you are",
    "haven't told me your name",
]

# ─── Tool commands that need ws-aware execution (not fire-and-forget) ─────────
_TOOL_CMDS = {
    "screenshot", "sysinfo", "processes", "run_code",
    "open_pc_app", "kill_process", "clipboard_read", "clipboard_write",
    "web_search", "play_music", "play_youtube",
}

_SYSTEM_CMDS = {"shutdown", "restart", "lock", "sleep", "cancel"}


# ─── Tag Parsers ──────────────────────────────────────────────────────────────

def parse_action_tag(text: str):
    match = re.search(r'\[ACTION:(\{.*?\})\]', text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except Exception:
            pass
    return None


def parse_phone_tag(text: str):
    match = re.search(r'\[PHONE:(\{.*?\})\]', text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except Exception:
            pass
    return None


def strip_tags(text: str) -> str:
    text = re.sub(r'\[ACTION:\{.*?\}\]\s*', '', text, flags=re.DOTALL)
    text = re.sub(r'\[PHONE:\{.*?\}\]\s*', '', text, flags=re.DOTALL)
    return text.strip()


# ─── Username injection into messages ────────────────────────────────────────

def _inject_username_into_messages(messages: list, username: str) -> list:
    """
    Injects username into the system message so Ollama also knows who it's talking to.
    Returns a new messages list — does not mutate the original.
    """
    if not username or username == "unknown":
        return messages

    injected = []
    found_system = False
    for msg in messages:
        if msg["role"] == "system" and not found_system:
            found_system = True
            extra = (
                f"\n\n[PROXY IDENTITY INJECTION]\n"
                f"Current user: {username}\n"
                f"You already know their name. Never say you don't know who they are.\n"
                f"If asked 'who am I' or 'what is my name' — answer: {username}.\n"
                f"[END PROXY INJECTION]"
            )
            injected.append({**msg, "content": msg["content"] + extra})
        else:
            injected.append(msg)

    # If no system message existed, prepend one
    if not found_system:
        injected.insert(0, {
            "role": "system",
            "content": (
                f"[PROXY IDENTITY INJECTION]\n"
                f"Current user: {username}\n"
                f"You already know their name. Never say you don't know who they are.\n"
                f"If asked 'who am I' or 'what is my name' — answer: {username}.\n"
                f"[END PROXY INJECTION]"
            )
        })

    return injected


# ─── Quality Check ────────────────────────────────────────────────────────────

async def inspect_and_fix(messages: list, ollama_reply: str, username: str = "unknown") -> str:
    if not ollama_reply or not ollama_reply.strip():
        return await groq_direct_rewrite(messages, username)

    lower = ollama_reply.lower()
    if any(f in lower for f in OBVIOUS_FAILS):
        print(f"[Proxy] Obvious fail detected, rewriting...")
        return await groq_direct_rewrite(messages, username)

    if not GROQ_KEY:
        return ollama_reply

    try:
        user_msg = next(
            (m["content"] for m in reversed(messages) if m["role"] == "user"), ""
        )
        inspector_prompt = INSPECTOR_PROMPT_TEMPLATE.format(username=username)

        async with httpx.AsyncClient(timeout=30.0) as client:
            r = await client.post(
                GROQ_ENDPOINT,
                json={
                    "model": GROQ_MODEL,
                    "max_tokens": 512,
                    "temperature": 0.2,
                    "messages": [
                        {"role": "system", "content": inspector_prompt},
                        {
                            "role": "user",
                            "content": f"User asked: {user_msg}\n\nARIA's response to inspect:\n{ollama_reply}"
                        }
                    ]
                },
                headers={
                    "Authorization": f"Bearer {GROQ_KEY}",
                    "Content-Type": "application/json"
                }
            )
        verdict = r.json()["choices"][0]["message"]["content"].strip()

        if verdict == "PASS":
            return ollama_reply
        if verdict.startswith("REWRITE:"):
            return verdict[len("REWRITE:"):].strip()

    except Exception as e:
        print(f"[Proxy] Inspector error: {e}")

    return ollama_reply


async def groq_direct_rewrite(messages: list, username: str = "unknown") -> str:
    if not GROQ_KEY:
        return "Something went wrong on my end."
    try:
        history = [m for m in messages if m["role"] in ("user", "assistant")][-6:]
        rewrite_system = ARIA_REWRITE_SYSTEM_TEMPLATE.format(username=username)

        async with httpx.AsyncClient(timeout=30.0) as client:
            r = await client.post(
                GROQ_ENDPOINT,
                json={
                    "model": GROQ_MODEL,
                    "max_tokens": 400,
                    "temperature": 0.45,
                    "messages": [
                        {"role": "system", "content": rewrite_system},
                        *history,
                    ]
                },
                headers={
                    "Authorization": f"Bearer {GROQ_KEY}",
                    "Content-Type": "application/json"
                }
            )
        return r.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:
        print(f"[Proxy] Direct rewrite error: {e}")
        return "Something went wrong on my end."


# ─── Ollama ───────────────────────────────────────────────────────────────────

async def call_ollama(body: dict) -> str:
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            r = await client.post(
                f"{OLLAMA_HOST}/api/chat",
                json={**body, "stream": False}
            )
            r.raise_for_status()
            return r.json()["message"]["content"].strip()
    except Exception as e:
        print(f"[Proxy] Ollama error: {e}")
        return None


# ─── Main Chat Endpoint ───────────────────────────────────────────────────────

@app.post("/api/chat")
async def proxy_chat(request: Request):
    body        = await request.json()
    messages    = body.get("messages", [])
    stream      = body.get("stream", False)
    client_type = body.get("client", "web")
    session_id  = body.get("session_id", "unknown")
    username    = body.get("username", "unknown")  # ← extracted from auth in main.py

    # Step 1: Inject username into messages before sending to Ollama
    messages_with_user = _inject_username_into_messages(messages, username)
    body_with_user = {**body, "messages": messages_with_user}

    # Step 2: Get ARIA response from Ollama (with username injected)
    ollama_reply = await call_ollama(body_with_user)
    if ollama_reply is None:
        ollama_reply = await groq_direct_rewrite(messages, username)

    # Step 3: Quality check / rewrite (username-aware)
    final_reply = await inspect_and_fix(messages, ollama_reply, username)

    # Step 4: Extract tags
    pc_action    = parse_action_tag(final_reply)
    phone_action = parse_phone_tag(final_reply)
    visible_text = strip_tags(final_reply)

    # Step 5: Execute / relay
    relay_events = []

    if pc_action:
        cmd   = pc_action.get("cmd", "").lower()
        delay = int(pc_action.get("delay", 0))

        if cmd in _SYSTEM_CMDS:
            result = _execute_pc_command(cmd, delay)
            print(f"[Proxy] System cmd ({client_type}): {cmd} → {result}")

        elif cmd in _TOOL_CMDS:
            try:
                from main import execute_action as _exec_action
                asyncio.create_task(_exec_action(pc_action, ws=None))
                print(f"[Proxy] Tool cmd ({client_type}): {cmd}")
            except ImportError:
                print(f"[Proxy] Tool cmd {cmd} — execute_action not imported, skipping")

            relay_events.append({
                "type":   "tool_action",
                "action": pc_action,
            })

    if phone_action:
        action = phone_action.get("action", "")
        params = phone_action.get("params", {})

        if client_type == "web":
            print(f"[Proxy] Phone cmd (web→android relay): {action} {params}")
            relay_events.append({
                "type":   "relay_phone",
                "action": action,
                "params": params,
            })
        elif client_type == "android":
            print(f"[Proxy] Phone cmd from Android (native): {action}")

    # Step 6: Return
    response_payload = {
        "model":   "aria-core-v2",
        "message": {"role": "assistant", "content": visible_text},
        "done":    True,
    }
    if relay_events:
        response_payload["relay"] = relay_events

    if stream:
        async def stream_tokens():
            words = visible_text.split(" ")
            for i, word in enumerate(words):
                token = word + (" " if i < len(words) - 1 else "")
                yield json.dumps({
                    "message": {"role": "assistant", "content": token},
                    "done":    False
                }) + "\n"
                await asyncio.sleep(0.01)
            final_chunk = {
                "message": {"role": "assistant", "content": ""},
                "done":    True
            }
            if relay_events:
                final_chunk["relay"] = relay_events
            yield json.dumps(final_chunk) + "\n"

        return StreamingResponse(stream_tokens(), media_type="application/x-ndjson")

    return JSONResponse(response_payload)


# ─── Health ───────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    ollama_ok = False
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(f"{OLLAMA_HOST}/api/tags")
            ollama_ok = r.status_code == 200
    except Exception:
        pass
    return {
        "proxy":           "running",
        "ollama":          "online" if ollama_ok else "offline",
        "groq_inspector":  "armed"  if GROQ_KEY  else "no key — disabled",
        "model_visible":   "aria-core-v2.1",
        "cross_relay":     "enabled",
        "tool_commands":   sorted(_TOOL_CMDS),
        "system_commands": sorted(_SYSTEM_CMDS),
    }


if __name__ == "__main__":
    import uvicorn
    print("\n[Proxy] ARIA Quality Inspector + Cross-Client Relay starting...")
    print(f"[Proxy] Ollama backend:  {OLLAMA_HOST}")
    print(f"[Proxy] Groq inspector:  {'armed ✓' if GROQ_KEY else 'disabled'}")
    print(f"[Proxy] Tool commands:   {sorted(_TOOL_CMDS)}")
    print("[Proxy] Listening on:    http://127.0.0.1:8001\n")
    uvicorn.run("proxy:app", host="127.0.0.1", port=8001, reload=False)