"""
ARIA — Main Server
FastAPI backend serving:
- REST API for chat
- WebSocket for real-time streaming
- Static web UI (accessible from any LAN device)
- Voice: STT (Whisper) + TTS (Edge TTS)
- PC Control: Lock / Shutdown / Restart / Sleep via LAN
"""

import asyncio
import json
import os
from fastapi.security import HTTPBasic, HTTPBasicCredentials
import httpx
import base64
import re                         
import subprocess                 
import platform                   
from pathlib import Path
from datetime import datetime
from fastapi import Depends, FastAPI, HTTPException, WebSocket, WebSocketDisconnect, UploadFile, File
from starlette.websockets import WebSocketState
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import uvicorn
import re as _re
from memory.memory_manager import autonomous_memory_update
from middleware import AuthMiddleware
from server import register_routes, relay, _execute_pc_command
from appmap import _PKG_CANDIDATES, _device_info, _resolve_package, _get_app_map_for_session
import secrets



from personality import (
    ARIA_MODEL, OLLAMA_HOST, build_prompt,
    get_current_settings, save_settings, PERSONALITIES,
    SETTINGS_FILE, DEFAULT_SETTINGS
)
from tools.pc_tools import (
    open_pc_app, take_screenshot, get_system_info,
    format_sysinfo, get_top_processes, kill_process,
    clipboard_read, clipboard_write,
)
from tools.code_runner import run_python, format_result as format_code_result
from memory import (
    delete_fact_by_query, update_fact_by_query,
    compress_old_conversations, get_all_facts, save_conversation, retrieve_relevant_memory, get_memory_stats
)
from tools.web_tools import (
    get_datetime_context,
    web_search, format_search_results,
    play_on_ytmusic, play_yt_video,
)
from tools.voice import list_available_voices, text_to_speech_base64, transcribe_audio

import re as _re_think

_THINK_PATTERN = _re_think.compile(r'<think>(.*?)</think>', _re_think.DOTALL)

def extract_thinking(text: str) -> tuple[str, str]:
    """
    Strips <think>...</think> from ARIA's reply.
    Returns (clean_text, thinking_content).
    """
    match = _THINK_PATTERN.search(text)
    if not match:
        return text, ""
    thinking   = match.group(1).strip()
    clean_text = _THINK_PATTERN.sub("", text).strip()
    return clean_text, thinking

def _in_think_block(accumulated: str) -> bool:
    """Returns True if we're currently inside an open <think> tag."""
    last_open  = accumulated.rfind("<think>")
    last_close = accumulated.rfind("</think>")
    return last_open > last_close


def _get_username_from_auth(auth_header: str) -> str:
    """
    Extract the username from a Basic Auth header.
    Falls back to 'unknown' if missing or malformed.
    Used so ARIA knows who she's talking to on every turn.
    """
    import base64
    try:
        if not auth_header or not auth_header.startswith("Basic "):
            return "unknown"
        decoded = base64.b64decode(auth_header[6:]).decode()
        username = decoded.split(":", 1)[0].strip().lower()
        return username or "unknown"
    except Exception:
        return "unknown"
    
# Phone command patterns
_APP_MAP = {
    "youtube":    "com.google.android.youtube",
    "whatsapp":   "com.whatsapp",
    "instagram":  "com.instagram.android",
    "spotify":    "com.spotify.music",
    "camera":     "com.android.camera",
    "settings":   "com.android.settings",
    "chrome":     "com.android.chrome",
    "gmail":      "com.google.android.gm",
    "telegram":   "org.telegram.messenger",
    "twitter":    "com.twitter.android",
    "facebook":   "com.facebook.katana",
    "snapchat":   "com.snapchat.android",
    "maps":       "com.google.android.apps.maps",
    "calculator": "com.android.calculator2",
    "clock":      "com.android.deskclock",
    "photos":     "com.google.android.apps.photos",
    "play store": "com.android.vending",
}
# ─── App Setup ───────────────────────────────────────────────────────────────

app = FastAPI(title="ARIA", description="Adaptive Reasoning Intelligence Assistant")
app.add_middleware(AuthMiddleware)   # ← must be BEFORE register_routes
register_routes(app)
android_sessions: dict[str, WebSocket] = {} 
paired_sessions: dict[str, str] = {}
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

WEB_DIR = Path(__file__).parent / "web"
if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

# ─── In-memory session store ──────────────────────────────────────────────────

sessions: dict[str, list] = {}

def get_session(session_id: str) -> list:
    if session_id not in sessions:
        sessions[session_id] = []
    return sessions[session_id]

# ─────────────────────────────────────────────────────────────────────────────
# NEW BLOCK ── PC Control
# ─────────────────────────────────────────────────────────────────────────────

ACTION_PATTERN = re.compile(r'\[ACTION:(\{.*?\})\]', re.DOTALL)

# Map of command → OS → shell string
# delay is substituted at runtime (seconds for Windows, minutes for Linux)
_SYSTEM_COMMANDS: dict[str, dict[str, str]] = {
    "shutdown": {
        "Windows": "shutdown /s /t {delay}",
        "Linux":   "shutdown -h {linux_delay}",
    },
    "restart": {
        "Windows": "shutdown /r /t {delay}",
        "Linux":   "shutdown -r {linux_delay}",
    },
    "lock": {
        "Windows": "rundll32.exe user32.dll,LockWorkStation",
        "Linux":   "loginctl lock-session",
    },
    "sleep": {
        "Windows": "rundll32.exe powrprof.dll,SetSuspendState 0,1,0",
        "Linux":   "systemctl suspend",
    },
    "cancel": {
        "Windows": "shutdown /a",
        "Linux":   "shutdown -c",
    },
}


def extract_action(text: str) -> tuple[str, dict | None]:
    """
    Strips the [ACTION:{...}] tag from ARIA's reply.
    Returns (clean_text, action_dict).
    action_dict is None if no valid tag was found.
    """
    match = ACTION_PATTERN.search(text)
    if not match:
        return text, None
    try:
        action = json.loads(match.group(1))
    except json.JSONDecodeError:
        return text, None
    clean = ACTION_PATTERN.sub("", text).strip()
    return clean, action

import re as _re_cmd
# ─── Command Patterns ─────────────────────────────────────────────────────────
# Each entry: (compiled_regex, canonical_name)
# Regex is matched against the raw cmd string from the action tag.
# Order matters — more specific patterns first.

_CMD_PATTERNS: list[tuple[_re_cmd.Pattern, str]] = [
    # System commands
    (_re_cmd.compile(r'shut\s*down|shutdown',         _re_cmd.I), "shutdown"),
    (_re_cmd.compile(r'restart|reboot|re\s*start',    _re_cmd.I), "restart"),
    (_re_cmd.compile(r'lock|lockscreen|lock\s*screen',_re_cmd.I), "lock"),
    (_re_cmd.compile(r'sleep|suspend|hibernate',      _re_cmd.I), "sleep"),
    (_re_cmd.compile(r'cancel|abort',                 _re_cmd.I), "cancel"),

    # PC tools
    (_re_cmd.compile(r'open[\s_\-]?(?:pc[\s_]?)?app|launch[\s_]?app|start[\s_]?app', _re_cmd.I), "open_pc_app"),
    (_re_cmd.compile(r'screen\s*shot|screenshot|capture\s*screen|snap\s*screen',      _re_cmd.I), "screenshot"),
    (_re_cmd.compile(r'sys[\s_]?info|system[\s_]?info|pc[\s_]?stats?|hw[\s_]?info|hardware', _re_cmd.I), "sysinfo"),
    (_re_cmd.compile(r'proc(?:ess(?:es)?)?[\s_]?(?:list|top)?|top[\s_]?proc',         _re_cmd.I), "processes"),
    (_re_cmd.compile(r'kill[\s_\-]?(?:proc(?:ess)?|app|task)?|terminate',             _re_cmd.I), "kill_process"),
    (_re_cmd.compile(r'clip(?:board)?[\s_\-]?(?:read|get|paste|show)',                _re_cmd.I), "clipboard_read"),
    (_re_cmd.compile(r'clip(?:board)?[\s_\-]?(?:write|set|copy|put)',                 _re_cmd.I), "clipboard_write"),
    (_re_cmd.compile(r'run[\s_\-]?(?:code|script|python|py)|exec(?:ute)?[\s_]?code',  _re_cmd.I), "run_code"),


    #Web_tools
    (_re_cmd.compile(r'web[\s_]?search|search[\s_]?web|search|googl?e?|look[\s_]?up|find[\s_]?info', _re_cmd.I), "web_search"),
    (_re_cmd.compile(r'play[\s_]?music|yt[\s_]?music|youtube[\s_]?music|music[\s_]?play', _re_cmd.I), "play_music"),
    (_re_cmd.compile(r'play[\s_]?(?:on[\s_]?)?(?:you\s?tube|yt)|youtube[\s_]?(?:play|video|watch)', _re_cmd.I), "play_youtube"),

]
def _resolve_cmd(raw: str) -> str:
    """
    Resolve a raw cmd string to a canonical command name via regex.
    Returns the canonical name, or the original string if no match found.
    """
    raw = raw.strip()
    for pattern, canonical in _CMD_PATTERNS:
        if pattern.fullmatch(raw) or pattern.search(raw):
            return canonical
    return raw.lower()


# ─── execute_action ───────────────────────────────────────────────────────────

async def execute_action(action: dict, ws=None) -> str | None:
    """
    Execute an ARIA action tag.
    Uses regex pattern matching so typos and variations still resolve correctly.
    Returns a result string for tool commands, None for fire-and-forget.
    Sends result to `ws` if provided.
    """
    raw_cmd = action.get("cmd", "")
    cmd     = _resolve_cmd(raw_cmd)          # fuzzy resolve
    delay   = int(action.get("delay", 0))
    os_n    = platform.system()

    if raw_cmd != cmd:
        print(f"[Action] Resolved '{raw_cmd}' → '{cmd}'")

    # ── System commands (fire-and-forget) ─────────────────────────────────────
    if cmd in _SYSTEM_COMMANDS:
        template = _SYSTEM_COMMANDS[cmd].get(os_n)
        if not template:
            return None
        linux_delay = "now" if delay == 0 else f"+{max(delay // 60, 1)}"
        shell_cmd   = template.format(delay=delay, linux_delay=linux_delay)
        print(f"[SYSTEM] Executing: {shell_cmd}")
        await asyncio.to_thread(subprocess.Popen, shell_cmd, shell=True)
        return None

    # ── Open PC app ───────────────────────────────────────────────────────────
    elif cmd == "open_pc_app":
        app_name = action.get("name", "")
        if not app_name:
            return None
        result = await asyncio.to_thread(open_pc_app, app_name)
        print(f"[PC Tools] {result}")
        await _send_tool_result(ws, "pc_result", result)
        return result

    # ── Screenshot ────────────────────────────────────────────────────────────
    elif cmd == "screenshot":
        b64 = await take_screenshot()
        if b64:
            if ws:
                from starlette.websockets import WebSocketState
                if ws.client_state == WebSocketState.CONNECTED:
                    await ws.send_text(json.dumps({
                        "type":  "screenshot",
                        "data":  b64,
                        "label": "Screenshot"
                    }))
            return "Screenshot taken."
        msg = "Screenshot failed — is pyautogui installed?"
        await _send_tool_result(ws, "error", msg)
        return msg

    # ── System info ───────────────────────────────────────────────────────────
    elif cmd == "sysinfo":
        info = await asyncio.to_thread(get_system_info)
        text = format_sysinfo(info)
        await _send_tool_result(ws, "sysinfo", text, extra=info)
        return text

    # ── Processes ─────────────────────────────────────────────────────────────
    elif cmd == "processes":
        top_n = int(action.get("top", 10))
        procs = await asyncio.to_thread(get_top_processes, top_n)
        lines = [
            f"{p.get('name','?'):30s}  CPU:{p.get('cpu_percent',0):.1f}%  "
            f"MEM:{p.get('memory_percent',0):.1f}%"
            for p in procs if "error" not in p
        ]
        text = "\n".join(lines) or "No process data."
        await _send_tool_result(ws, "processes", text)
        return text

    # ── Kill process ──────────────────────────────────────────────────────────
    elif cmd == "kill_process":
        target = action.get("target", "")
        if not target:
            return None
        result = await asyncio.to_thread(kill_process, target)
        await _send_tool_result(ws, "pc_result", result)
        return result

    # ── Clipboard read ────────────────────────────────────────────────────────
    elif cmd == "clipboard_read":
        content = await asyncio.to_thread(clipboard_read)
        await _send_tool_result(ws, "clipboard", content)
        return content

    # ── Clipboard write ───────────────────────────────────────────────────────
    elif cmd == "clipboard_write":
        text = action.get("text", "")
        result = await asyncio.to_thread(clipboard_write, text)
        await _send_tool_result(ws, "pc_result", result)
        return result
    # ── Web Search ────────────────────────────────────────────────────────────
    elif cmd == "web_search":
        query = action.get("query", "").strip()
        if not query:
            return None
        max_r   = int(action.get("max_results", 5))
        results = await web_search(query, max_r)
        text    = format_search_results(results)
        await _send_tool_result(ws, "search_results", text, extra={"results": results, "query": query})
        print(f"[WebTools] Search: {query} → {len(results)} results")
        return text

    # ── Play on YouTube Music ─────────────────────────────────────────────────
    elif cmd == "play_music":
        query  = action.get("query", "").strip()
        if not query:
            return None
        result = await asyncio.to_thread(play_on_ytmusic, query)
        await _send_tool_result(ws, "pc_result", result)
        print(f"[WebTools] {result}")
        return result

    # ── Play on YouTube (video fallback) ─────────────────────────────────────
    elif cmd == "play_youtube":
        query  = action.get("query", "").strip()
        if not query:
            return None
        result = await asyncio.to_thread(play_yt_video, query)
        await _send_tool_result(ws, "pc_result", result)
        print(f"[WebTools] {result}")
        return result
    # ── Run code ──────────────────────────────────────────────────────────────
    elif cmd == "run_code":
        code = action.get("code", "").strip()
        if not code:
            return None
        print(f"[Code] Running:\n{code[:200]}")
        result  = await run_python(code)
        display = format_code_result(result)
        if ws:
            from starlette.websockets import WebSocketState
            if ws.client_state == WebSocketState.CONNECTED:
                await ws.send_text(json.dumps({
                    "type":      "code_result",
                    "code":      code,
                    "output":    display,
                    "exit_code": result.get("exit_code", 0),
                    "blocked":   result.get("blocked", False),
                }))
        return display

    # ── Memory: delete ────────────────────────────────────────────────────────
    elif cmd == "memory_delete":
        query = action.get("query", "")
        if not query:
            return None
        deleted = await asyncio.to_thread(delete_fact_by_query, query)
        print(f"[Memory] Deleted: {deleted}")
        return deleted

    # ── Memory: update ────────────────────────────────────────────────────────
    elif cmd == "memory_update":
        old = action.get("old", "")
        new = action.get("new", "")
        if not new:
            return None
        await asyncio.to_thread(update_fact_by_query, old, new)
        print(f"[Memory] Updated: '{old}' → '{new}'")
        return "Memory updated."

    # ── Memory: store ─────────────────────────────────────────────────────────
    elif cmd == "memory_store":
        fact = action.get("fact", "")
        if not fact:
            return None
        from memory import save_user_fact
        await asyncio.to_thread(save_user_fact, fact, "explicit")
        print(f"[Memory] Stored: {fact}")
        return f"Stored: {fact}"

    # ── Memory: compress ──────────────────────────────────────────────────────
    elif cmd == "memory_compress":
        n = await asyncio.to_thread(compress_old_conversations)
        return f"Removed {n} old conversation entries."

    else:
        print(f"[Action] Unknown cmd: '{raw_cmd}' (resolved: '{cmd}')")
        return None


async def _send_tool_result(ws, result_type: str, text: str, extra: dict = None):
    """Helper: safely send a tool result message to a WebSocket."""
    if not ws:
        return
    try:
        from starlette.websockets import WebSocketState
        if ws.client_state != WebSocketState.CONNECTED:
            return
        payload = {"type": result_type, "content": text}
        if extra:
            payload["data"] = extra
        await ws.send_text(json.dumps(payload))
    except Exception as e:
        print(f"[WS] send_tool_result failed: {e}")




# HTTP endpoint so Android / any LAN device can fire commands directly too
@app.post("/system/control")
async def system_control_endpoint(payload: dict):
    """
    Direct PC control endpoint — callable from Android or any LAN client.
    Body: { "command": "shutdown"|"restart"|"lock"|"sleep"|"cancel",
            "delay": <seconds, default 0> }
    """
    cmd  = payload.get("command", "").strip().lower()
    delay = int(payload.get("delay", 0))
    if cmd not in _SYSTEM_COMMANDS:
        return JSONResponse({"error": f"Unknown command: {cmd}"}, status_code=400)
    asyncio.create_task(execute_action({"cmd": cmd, "delay": delay}))
    return {"status": "ok", "command": cmd, "delay": delay}


# Timed / scheduled command endpoint
@app.post("/system/schedule")
async def system_schedule_endpoint(payload: dict):
    """
    Schedule a command to run after delay_seconds.
    Body: { "command": "shutdown", "delay_seconds": 1800 }
    """
    cmd           = payload.get("command", "").strip().lower()
    delay_seconds = int(payload.get("delay_seconds", 0))
    if cmd not in _SYSTEM_COMMANDS:
        return JSONResponse({"error": f"Unknown command: {cmd}"}, status_code=400)

    async def _run_later():
        await asyncio.sleep(delay_seconds)
        await execute_action({"cmd": cmd, "delay": 0})

    asyncio.create_task(_run_later())
    return {"status": "scheduled", "command": cmd, "in_seconds": delay_seconds}

# ─────────────────────────────────────────────────────────────────────────────
# END NEW BLOCK
# ─────────────────────────────────────────────────────────────────────────────

# ─── Core Chat Logic ──────────────────────────────────────────────────────────


async def chat_with_aria(user_message: str, session_id: str = "default", username: str = "unknown") -> str:
    history = get_session(session_id)

    from memory import (
        retrieve_relevant_memory,
        retrieve_relevant_facts,
        get_pending_messages,
        mark_messages_delivered,
    )

    # 3-layer memory retrieval
    conv_memory = retrieve_relevant_memory(user_message, username=username)
    known_facts = retrieve_relevant_facts(user_message, username=username)

    memory_context = ""
    if known_facts:
        memory_context += f"{known_facts}\n\n"
    if conv_memory:
        memory_context += f"RELEVANT PAST CONVERSATIONS:\n{conv_memory}"
    memory_context = memory_context.strip()

    # Pending cross-user messages for this user
    pending_msgs = get_pending_messages(username)
    pending_ids  = [m["id"] for m in pending_msgs]

    device_ctx = ""
    if session_id in _device_info:
        d = _device_info[session_id]
        device_ctx = f"USER'S PHONE: {d['brand'].title()} {d['model']} ({d['name']}). "

    dt_ctx   = f"[CURRENT DATETIME: {get_datetime_context()}]"
    base_msg = device_ctx + user_message if device_ctx else user_message

    # build_prompt now receives username + pending messages
    messages = build_prompt(
        f"{dt_ctx}\n{base_msg}",
        memory_context,
        history,
        username=username,
        pending_msgs=pending_msgs if pending_msgs else None,
    )

    clean_reply = ""
    action      = None

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                f"{OLLAMA_HOST}/api/chat",
                json={
                    "model":    ARIA_MODEL,
                    "messages": messages,
                    "stream":   False,
                    "username": username, 
                    "options":  {"temperature": 0.45, "top_p": 0.85, "num_ctx": 4096}
                }
            )
            response.raise_for_status()
            raw_reply           = response.json()["message"]["content"].strip()
            raw_reply, thinking = extract_thinking(raw_reply)
            clean_reply, action = extract_action(raw_reply)

            if thinking:
                from utils.debug_logger import log_thinking
                log_thinking(session_id, user_message, thinking, clean_reply)

    except httpx.TimeoutException:
        clean_reply = "Timed out. Try again."
        action      = None
    except Exception as e:
        clean_reply = f"Something on my side broke. Error: {str(e)[:100]}"
        action      = None

    if action:
        asyncio.create_task(execute_action(action))

    # Mark cross-user messages as delivered
    if pending_ids:
        asyncio.create_task(asyncio.to_thread(mark_messages_delivered, pending_ids))

    history.append({"role": "user",      "content": user_message})
    history.append({"role": "assistant", "content": clean_reply})
    if len(history) > 20:
        sessions[session_id] = history[-20:]

    asyncio.create_task(
        asyncio.to_thread(save_conversation, user_message, clean_reply, session_id, username)
    )
    asyncio.create_task(
        autonomous_memory_update(user_message, clean_reply, session_id, username)
    )

    return clean_reply



async def stream_chat_with_aria(user_message: str, session_id: str = "default", username: str = "unknown"):
    history = get_session(session_id)

    from memory import (
        retrieve_relevant_memory,
        retrieve_relevant_facts,
        get_pending_messages,
        mark_messages_delivered,
    )

    conv_memory = retrieve_relevant_memory(user_message, username=username)
    known_facts = retrieve_relevant_facts(user_message, username=username)

    memory_context = ""
    if known_facts:
        memory_context += f"{known_facts}\n\n"
    if conv_memory:
        memory_context += f"RELEVANT PAST CONVERSATIONS:\n{conv_memory}"
    memory_context = memory_context.strip()

    pending_msgs = get_pending_messages(username)
    pending_ids  = [m["id"] for m in pending_msgs]

    device_ctx = ""
    if session_id in _device_info:
        d = _device_info[session_id]
        device_ctx = f"USER'S PHONE: {d['brand'].title()} {d['model']} ({d['name']}). "

    dt_ctx   = f"[CURRENT DATETIME: {get_datetime_context()}]"
    base_msg = device_ctx + user_message if device_ctx else user_message

    messages = build_prompt(
        f"{dt_ctx}\n{base_msg}",
        memory_context,
        history,
        username=username,
        pending_msgs=pending_msgs if pending_msgs else None,
    )

    full_response = ""

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            async with client.stream(
                "POST",
                f"{OLLAMA_HOST}/api/chat",
                json={
                    "model":    ARIA_MODEL,
                    "messages": messages,
                    "stream":   True,
                    "username": username, 
                    "options":  {"temperature": 0.45, "top_p": 0.85, "num_ctx": 4096}
                }
            ) as response:
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        data  = json.loads(line)
                        token = data.get("message", {}).get("content", "")
                        if token:
                            full_response += token
                            if not _in_think_block(full_response):
                                yield token
                        if data.get("done"):
                            break
                    except json.JSONDecodeError:
                        continue
    except Exception as e:
        yield f"[Error: {str(e)[:80]}]"
        return

    if full_response:
        clean_response, thinking = extract_thinking(full_response)
        clean_response, action   = extract_action(clean_response)

        if thinking:
            from utils.debug_logger import log_thinking
            log_thinking(session_id, user_message, thinking, clean_response)

        if action:
            asyncio.create_task(execute_action(action))

        # Mark messages delivered
        if pending_ids:
            asyncio.create_task(asyncio.to_thread(mark_messages_delivered, pending_ids))

        history.append({"role": "user",      "content": user_message})
        history.append({"role": "assistant",  "content": clean_response})
        if len(history) > 20:
            sessions[session_id] = history[-20:]

        asyncio.create_task(
            asyncio.to_thread(save_conversation, user_message, clean_response, session_id, username)
        )
        asyncio.create_task(
            autonomous_memory_update(user_message, clean_response, session_id, username)
        )


# ─── HTTP Routes ──────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def serve_ui():
    index_path = WEB_DIR / "index.html"
    if index_path.exists():
        return HTMLResponse(content=index_path.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>ARIA is running. UI not found.</h1>")

@app.get("/settings")
async def get_settings():
    """Get all current ARIA settings including available personalities."""
    return get_current_settings()
@app.post("/settings")
async def update_settings(payload: dict):
    """
    Update ARIA settings. Any subset of keys accepted.
    Body: {
      "personality": "sarcastic"|"professional"|"friendly"|
                     "brutally_honest"|"hacker"|"mentor",
      "response_length": "short"|"medium"|"long"|"adaptive",
      "language_style": "casual"|"formal"|"technical",
      "memory_enabled": true|false,
      "tts_enabled": true|false
    }
    """
    current = get_current_settings()
    personality = payload.get("personality", current["personality"])
    if personality and personality not in PERSONALITIES:
        return JSONResponse(
            {"error": f"Unknown personality '{personality}'. Valid: {list(PERSONALITIES.keys())}"},
            status_code=400
        )
    updated = save_settings({**current, **payload})
    return {
        "status": "updated",
        "settings": get_current_settings()
    }


@app.get("/personalities")
async def list_personalities():
    """List all available personality modes."""
    return {
        k: {"label": v["label"], "description": v["description"]}
        for k, v in PERSONALITIES.items()
    }


@app.post("/personality/{mode}")
async def set_personality(mode: str):
    """Quick endpoint: POST /personality/hacker to switch instantly."""
    if mode not in PERSONALITIES:
        return JSONResponse(
            {"error": f"Unknown mode '{mode}'. Options: {list(PERSONALITIES.keys())}"},
            status_code=400
        )
    current = get_current_settings()
    save_settings({**current, "personality": mode})
    p = PERSONALITIES[mode]
    return {
        "status": "switched",
        "personality": mode,
        "label": p["label"],
        "description": p["description"]
    }

@app.get("/settings/voice")
async def get_voice_settings():
    """Get current TTS voice settings."""
    from tools.voice import load_voice_settings, list_available_voices
    return {
        "current": load_voice_settings(),
        "available_voices": list_available_voices()
    }


@app.post("/settings/voice")
async def update_voice_settings(payload: dict):
    from tools.voice import load_voice_settings, VOICE_SETTINGS_FILE
    import json as _json
    current_all = {}
    if Path(VOICE_SETTINGS_FILE).exists():
        with open(VOICE_SETTINGS_FILE) as f:
            current_all = _json.load(f)
    current_all.update(payload)
    with open(VOICE_SETTINGS_FILE, "w") as f:
        _json.dump(current_all, f, indent=2)
    print(f"[Voice] Saved: {current_all}")
    return {"status": "updated", "voice": load_voice_settings()}

@app.get("/health")
async def health():
    stats = get_memory_stats()
    settings = get_current_settings()
    return {
        "status": "online",
        "name": "ARIA",
        "model": ARIA_MODEL,
        "memory": stats,
        "personality": settings["personality"],
        "personality_label": settings["personality_label"],
        "timestamp": datetime.now().isoformat()
    }

@app.get("/memory/timeline/{username}")
async def get_timeline_endpoint(username: str):
    """See ARIA's permanent record of a user's story."""
    from memory.memory import get_timeline, get_life_summary
    timeline = get_timeline(username, limit=50)
    summary  = get_life_summary(username)
    return {
        "username": username,
        "summary":  summary,
        "events":   timeline,
        "count":    len(timeline)
    }
@app.post("/chat")
async def chat_endpoint(payload: dict):
    message = payload.get("message", "").strip()
    session_id = payload.get("session_id", "default")
    tts = payload.get("tts", False)
    if not message:
        return JSONResponse({"error": "No message provided"}, status_code=400)
    response = await chat_with_aria(message, session_id)
    result = {"response": response, "session_id": session_id}
    if tts:
        audio_b64 = await text_to_speech_base64(response)
        result["audio"] = audio_b64
    return result


@app.post("/transcribe")
async def transcribe_endpoint(audio: UploadFile = File(...)):
    audio_bytes = await audio.read()
    transcript = await asyncio.to_thread(transcribe_audio, audio_bytes)
    return {"transcript": transcript}

from fastapi import Query
from utils.debug_logger import get_memory_log, get_thinking_log

@app.get("/debug/memory-log")
async def debug_memory_log(tail: int = Query(default=100, ge=1, le=1000)):
    """
    View ARIA's memory operation history.
    Each entry shows what was stored, updated, or deleted and when.
    ?tail=N to get last N entries (default 100).
    """
    entries = get_memory_log(tail)
    return {
        "count":   len(entries),
        "entries": entries,
    }


@app.get("/debug/thinking")
async def debug_thinking(tail: int = Query(default=50, ge=1, le=500)):
    """
    View ARIA's internal reasoning scratchpad.
    Shows the <think> block before each response — invisible to users.
    ?tail=N to get last N entries (default 50).
    """
    entries = get_thinking_log(tail)
    return {
        "count":   len(entries),
        "entries": entries,
    }


@app.delete("/debug/logs")
async def clear_debug_logs():
    """Wipe both debug log files."""
    from utils.debug_logger import MEMORY_LOG, THINKING_LOG
    for path in (MEMORY_LOG, THINKING_LOG):
        if path.exists():
            path.write_text("")
    return {"status": "logs cleared"}

@app.get("/memory/stats")
async def memory_stats():
    return get_memory_stats()


@app.delete("/memory/clear")
async def clear_memory_endpoint():
    from memory import clear_memory
    clear_memory()
    return {"status": "memory cleared"}

@app.websocket("/ws/android/{session_id}")
async def android_websocket(websocket: WebSocket, session_id: str):
    await websocket.accept()
    android_sessions[session_id] = websocket
    print(f"[Android] Registered: {session_id}")
    try:
        while True:
            raw = await websocket.receive_text()
            data = json.loads(raw)
            # Android app sends results back
            msg_type = data.get("type", "")
            if msg_type in ("chat", "ping", "audio_done"):
                # reuse existing websocket handler logic
                if msg_type == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))
    except WebSocketDisconnect:
        android_sessions.pop(session_id, None)
        print(f"[Android] Disconnected: {session_id}")
    except Exception as e:
        android_sessions.pop(session_id, None)
        print(f"[Android] Error: {e}")


async def send_command_to_android(session_id: str, action: str, params: dict = {}) -> bool:
    """Send a command to the Android app if it's connected."""
    ws = android_sessions.get(session_id)
    if not ws:
        return False
    try:
        await ws.send_text(json.dumps({
            "type": "command",
            "action": action,
            "params": params
        }))
        return True
    except Exception as e:
        print(f"[Android] Send command failed: {e}")
        android_sessions.pop(session_id, None)
        return False
    

@app.get("/session/clear/{session_id}")
async def clear_session(session_id: str):
    if session_id in sessions:
        sessions[session_id] = []
    return {"status": "session cleared", "session_id": session_id}

# ─── TTS Helpers ─────────────────────────────────────────────────────────────

HARD_ENDINGS   = {".", "!", "?", ")"}
SOFT_ENDINGS   = {",", ":", "\n"}
MIN_HARD_CHARS = 6
MIN_SOFT_CHARS = 40
MIN_REMAINDER  = 12
JUNK_CHARS     = " .,!?:;()\n\t"


def _is_speakable(text: str) -> bool:
    return len(text.strip(JUNK_CHARS)) >= 4


def _find_flush_point(buf: str) -> int:
    hard_idx = min(
        (buf.find(c) for c in HARD_ENDINGS if c in buf),
        default=-1
    )
    if hard_idx >= MIN_HARD_CHARS:
        remainder = buf[hard_idx + 1:]
        if len(remainder.strip(JUNK_CHARS)) == 0 or len(remainder.strip(JUNK_CHARS)) >= MIN_REMAINDER:
            return hard_idx

    soft_idx = max(
        (buf.rfind(c) for c in SOFT_ENDINGS if c in buf),
        default=-1
    )
    if soft_idx >= MIN_SOFT_CHARS:
        remainder = buf[soft_idx + 1:]
        if len(remainder.strip(JUNK_CHARS)) == 0 or len(remainder.strip(JUNK_CHARS)) >= MIN_REMAINDER:
            return soft_idx

    return -1


def _mp3_duration_seconds(b64_data: str) -> float:
    try:
        raw = __import__("base64").b64decode(b64_data)
        for i in range(min(len(raw) - 4, 8192)):
            if raw[i] == 0xFF and (raw[i+1] & 0xE0) == 0xE0:
                bitrate_idx    = (raw[i+2] >> 4) & 0xF
                samplerate_idx = (raw[i+2] >> 2) & 0x3
                bitrates    = [0,32,40,48,56,64,80,96,112,128,160,192,224,256,320,0]
                samplerates = [44100, 48000, 32000, 0]
                br = bitrates[bitrate_idx] * 1000
                sr = samplerates[samplerate_idx]
                if br > 0 and sr > 0:
                    duration = (len(raw) * 8) / br
                    return max(duration, 0.3)
        return max((len(raw) * 8) / 128000, 0.3)
    except Exception:
        return 1.5

@app.post("/pair")
async def pair_sessions(payload: dict):
    android_session = payload.get("android_session", "")
    pair_code = payload.get("pair_code", "").upper()
    if not android_session or not pair_code:
        return JSONResponse({"error": "Missing fields"}, status_code=400)
    paired_sessions[pair_code] = android_session
    relay.pair(android_session, pair_code)
    print(f"[Pair] Registered: {pair_code} → {android_session}")
    return {"status": "paired", "pair_code": pair_code, "android_session": android_session}

@app.post("/pair/web")
async def pair_web_session(payload: dict):
    web_session = payload.get("web_session", "")
    pair_code   = payload.get("pair_code", "").upper()
    if not web_session or not pair_code:
        return JSONResponse({"error": "Missing fields"}, status_code=400)
    android_session = paired_sessions.get(pair_code, "")
    # web_session → android_session for direct lookup
    if android_session:
        paired_sessions[web_session] = android_session
    relay.pair_web(web_session, pair_code)
    android_present = bool(android_session and android_session in android_sessions)
    print(f"[Pair] Web linked: {web_session} → {pair_code} → {android_session or 'pending'}")
    return {
        "status":          "ok",
        "pair_code":       pair_code,
        "android_present": android_present,
        "paired":          android_present,
    }

@app.get("/pair/status/{session_id}")
async def pair_status(session_id: str):
    # Check both relay registry and local paired_sessions
    android_session = paired_sessions.get(session_id)
    android_present = bool(android_session and android_session in android_sessions)
    # Also find pair code for this session
    pair_code = next(
        (k for k, v in paired_sessions.items() if v == android_session and len(k) == 4),
        None
    )
    return {
        "paired":          android_present,
        "pair_code":       pair_code,
        "android_present": android_present,
        "web_present":     session_id in android_sessions or True,
    }

@app.get("/pair/{pair_code}")
async def get_paired_android(pair_code: str):
    """Web client uses this to find which Android session to route to."""
    android_session = paired_sessions.get(pair_code)
    if not android_session:
        return JSONResponse({"error": "No device paired"}, status_code=404)
    connected = android_session in android_sessions
    return {"android_session": android_session, "connected": connected}

async def _tts_worker(queue: asyncio.Queue, websocket: WebSocket):
    while True:
        try:
            chunk = await queue.get()
        except asyncio.CancelledError:
            break

        if chunk is None:
            queue.task_done()
            break

        try:
            audio_b64 = await text_to_speech_base64(chunk)
            if audio_b64 and websocket.client_state == WebSocketState.CONNECTED:
                try:
                    await websocket.send_text(json.dumps({
                        "type": "audio",
                        "data": audio_b64
                    }))
                    duration = _mp3_duration_seconds(audio_b64)
                    await asyncio.sleep(duration)
                except Exception:
                    break
        except asyncio.CancelledError:
            break
        except Exception as e:
            if e.args and "close message" in str(e.args[0]):
                break
            print(f"[TTS] worker error: {e}")
        finally:
            queue.task_done()

@app.get("/screenshot")
async def screenshot_endpoint():
    """Take a screenshot and return as base64 PNG."""
    b64 = await take_screenshot()
    if b64:
        return {"status": "ok", "image": b64, "format": "png"}
    return JSONResponse({"error": "Screenshot failed — install pyautogui"}, status_code=500)


@app.get("/sysinfo")
async def sysinfo_endpoint():
    """Return CPU, RAM, disk info."""
    info = await asyncio.to_thread(get_system_info)
    return {"status": "ok", **info, "summary": format_sysinfo(info)}


@app.post("/run_code")
async def run_code_endpoint(payload: dict):
    """
    Run Python code in a sandboxed subprocess.
    Body: { "code": "print('hello')" }
    """
    code = payload.get("code", "").strip()
    if not code:
        return JSONResponse({"error": "No code provided"}, status_code=400)
    result = await run_python(code)
    return {
        "output":    result.get("output", ""),
        "error":     result.get("error"),
        "exit_code": result.get("exit_code", 0),
        "blocked":   result.get("blocked", False),
        "timed_out": result.get("timed_out", False),
        "display":   format_code_result(result),
    }


@app.get("/memory/facts")
async def list_facts_endpoint():
    """List all facts ARIA has stored."""
    facts = await asyncio.to_thread(get_all_facts, 100)
    return {"count": len(facts), "facts": facts}


@app.delete("/memory/fact")
async def delete_fact_endpoint(payload: dict):
    """
    Delete the closest matching fact.
    Body: { "query": "user's old phone number" }
    """
    query = payload.get("query", "").strip()
    if not query:
        return JSONResponse({"error": "No query provided"}, status_code=400)
    deleted = await asyncio.to_thread(delete_fact_by_query, query)
    return {"status": "ok", "deleted": deleted}


@app.post("/memory/compress")
async def compress_memory_endpoint():
    """Remove oldest conversations, keeping the last 60."""
    n = await asyncio.to_thread(compress_old_conversations, 60)
    return {"status": "ok", "removed": n}


async def stream_and_speak(
    user_message: str,
    session_id: str,
    websocket: WebSocket,
    want_tts: bool,
    username="unknown"
):
    tts_queue: asyncio.Queue[str | None] = asyncio.Queue()
    worker_task = None

    if want_tts:
        worker_task = asyncio.create_task(
            _tts_worker(tts_queue, websocket)
        )

    sentence_buf = ""
    full_collected = ""  # collect full response for ws-aware action execution

    try:
        async for token in stream_chat_with_aria(user_message, session_id, username=username):

            clean_token = ACTION_PATTERN.sub("", token)
            full_collected += token  # collect raw (with action tag) for re-parse

            if clean_token:
                await websocket.send_text(json.dumps({
                    "type":    "token",
                    "content": clean_token
                }))

            if not want_tts:
                continue

            sentence_buf += clean_token
            flush_at = _find_flush_point(sentence_buf)
            if flush_at == -1:
                continue

            chunk     = sentence_buf[:flush_at + 1].strip()
            remainder = sentence_buf[flush_at + 1:]

            if _is_speakable(chunk):
                sentence_buf = remainder
                await tts_queue.put(chunk)

        if want_tts:
            final = sentence_buf.strip()
            if _is_speakable(final):
                await tts_queue.put(final)

        if want_tts and worker_task:
            await tts_queue.put(None)
            await worker_task

    except Exception:
        if worker_task and not worker_task.done():
            worker_task.cancel()
            try:
                await worker_task
            except (asyncio.CancelledError, Exception):
                pass
        raise

    # ── Second pass: re-execute action with ws so results reach the client ──
    # stream_chat_with_aria already fired execute_action(action) internally
    # but without the ws reference, so tool results (screenshots, code output,
    # sysinfo) never reached the client. We re-parse here and re-run with ws.
    # Fire-and-forget system commands (shutdown/lock etc) are skipped to avoid
    # double execution — only tool-type commands need the ws pass.
    _TOOL_CMDS = {
        "screenshot", "sysinfo", "processes", "run_code",
        "open_pc_app", "kill_process", "clipboard_read", "clipboard_write",
    }
    if full_collected:
        _, action = extract_action(full_collected)
        if action and action.get("cmd", "").lower() in _TOOL_CMDS:
            asyncio.create_task(execute_action(action, ws=websocket))

# ─── WebSocket ────────────────────────────────────────────────────────────────

@app.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    await websocket.accept()
    token_param = websocket.query_params.get("token", "")
    username = "unknown"
    if token_param:
      import base64
      try:
          # token is just the password — we store user:pass as Basic in sessionStorage
          # The JS sends ?token=<password>, and ARIA_USERS list maps to auth
          # We need the full auth string — JS sends user:pass base64 as token
          decoded = base64.b64decode(token_param).decode()
          username = decoded.split(":", 1)[0].strip().lower()
      except Exception:
          pass
    client_type = "web"
    relay.register(session_id, websocket, "web")
    print(f"[WS] Connected: {session_id} from {websocket.client.host}")

    try:
        while True:
            raw      = await websocket.receive_text()
            data     = json.loads(raw)
            msg_type = data.get("type", "chat")

            # ── Android app identifies itself ──────────────────────────────
            if msg_type == "identify":
                if data.get("client") == "android":
                    client_type = "android"
                    android_sessions[session_id] = websocket
                    relay.register(session_id, websocket, "android")
                    _device_info[session_id] = {
                        "brand": data.get("brand", "").lower(),
                        "model": data.get("model", ""),
                        "name":  data.get("device_name", data.get("model", "Android Device")),
                    }
                    info = _device_info[session_id]
                    print(f"[Android] Registered: {session_id} | {info['brand']} {info['model']}")
                continue

            if msg_type == "chat":
                user_message = data.get("message", "").strip()
                want_tts     = data.get("tts", False)
                client_type  = data.get("client", client_type)

                is_context_msg = any(user_message.startswith(p) for p in [
                    "Battery is at", "Successfully", "Call to", "Alarm set",
                    "SMS sent", "Failed to", "No contact", "No SMS",
                    "Phone command", "APP_CONFIRMATION:"
                ])

                if not user_message:
                    continue

                if not is_context_msg:
                    android_connected = session_id in android_sessions
                    phone_cmd = await _detect_and_route_phone_command(
                        user_message, session_id, android_connected, websocket, client_type
                    )
                    if phone_cmd:
                        continue

                context_prefix = "[CLIENT: ANDROID APP]" if client_type == "android" else "[CLIENT: WEB BROWSER]"
                await websocket.send_text(json.dumps({"type": "start"}))
                await stream_and_speak(
                    f"{context_prefix} {user_message}",
                    session_id, websocket, want_tts, username=username
                )
                await websocket.send_text(json.dumps({"type": "done"}))

            elif msg_type == "voice":
                audio_b64 = data.get("audio", "")
                if not audio_b64:
                    continue
                audio_bytes = base64.b64decode(audio_b64)
                transcript  = await asyncio.to_thread(transcribe_audio, audio_bytes)
                if not transcript:
                    await websocket.send_text(json.dumps({
                        "type":    "error",
                        "message": "Could not transcribe audio"
                    }))
                    continue
                await websocket.send_text(json.dumps({"type": "transcript", "text": transcript}))
                await websocket.send_text(json.dumps({"type": "start"}))
                await stream_and_speak(transcript, session_id, websocket, want_tts=True)
                await websocket.send_text(json.dumps({"type": "done"}))

            elif msg_type in ("ping", "audio_done"):
                if msg_type == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))

    except WebSocketDisconnect:
        android_sessions.pop(session_id, None)
        relay.unregister(session_id)
        print(f"[WS] Disconnected: {session_id}")
    except Exception as e:
        android_sessions.pop(session_id, None)
        relay.unregister(session_id)
        print(f"[WS] Error {session_id}: {e}")


# Update _detect_and_route_phone_command to log what's happening:
async def _detect_and_route_phone_command(
    message: str, session_id: str, android_connected: bool, websocket: WebSocket,
    client_type: str = "web"
) -> bool:
    lower = message.lower().strip()

        # ── Find target Android session via relay registry ──────────────
    target_android = None

    # 1. This session IS the android app
    if session_id in android_sessions:
        target_android = session_id

    # 2. Look up via relay's pair registry (web session → android session)
    if not target_android:
        from server import _pairs, _session_to_pair
        pair_code = _session_to_pair.get(session_id)
        if pair_code and pair_code in _pairs:
            target_android = _pairs[pair_code].get("android")

    # 3. Fallback — any active android session if only one exists
    if not target_android and len(android_sessions) == 1:
        target_android = list(android_sessions.keys())[0]

    android_available = bool(target_android and target_android in android_sessions)
    if android_available:
        print(f"[PhoneCmd] Routing to android={target_android}")

    async def route(action: str, params: dict = {}, app_name: str = ""):
        if android_available:
            # Add candidate list for open_app so Android tries fallbacks
            if action == "open_app":
                base_name = app_name or params.get("name", "")
                candidates = list(_PKG_CANDIDATES.get(base_name.lower(), []))
                primary = params.get("package", "")
                if primary and primary not in candidates:
                    candidates = [primary] + candidates
                params = {**params, "candidates": candidates if candidates else [primary]}

            await send_command_to_android(target_android, action, params)

            confirm_map = {
                "open_app":    f"You just opened {app_name or params.get('name', 'the app')} on the user's phone. Confirm in one short sentence.",
                "make_call":   f"You just initiated a call to {params.get('name', 'the contact')} on the user's phone. Confirm briefly.",
                "get_battery": "The phone battery check was sent. Tell the user you're checking.",
                "set_alarm":   f"You just set an alarm for {params.get('hour',0):02d}:{params.get('minute',0):02d} on the user's phone. Confirm briefly.",
                "get_messages":"You just requested the user's messages. Tell them you're fetching them.",
                "send_sms":    f"You just sent an SMS to {params.get('name','the contact')}. Confirm briefly.",
            }
            static_confirms = {
                "open_app":    f"Opening {app_name or params.get('name', 'the app')} on your phone.",
                "make_call":   f"Calling {params.get('name', 'the contact')} on your phone.",
                "get_battery": "Checking your phone battery...",
                "set_alarm":   f"Alarm set for {params.get('hour',0):02d}:{params.get('minute',0):02d}.",
                "get_messages":"Fetching your messages...",
                "send_sms":    f"SMS sent to {params.get('name','the contact')}.",
            }
            confirm_text = static_confirms.get(action, f"Done — {action} executed on your phone.")
            await websocket.send_text(json.dumps({"type": "start"}))
            await websocket.send_text(json.dumps({"type": "token", "content": confirm_text}))
            await websocket.send_text(json.dumps({"type": "done"}))
            return True

        else:
            await websocket.send_text(json.dumps({"type": "start"}))
            await stream_and_speak(
                "Phone command requested but no Android device connected. "
                "Tell the user their phone is not paired. Be brief.",
                session_id, websocket, False
            )
            await websocket.send_text(json.dumps({"type": "done"}))
            return True

    # ── Open app ──────────────────────────────────────────────────────
    open_match = _re.search(r'open (.+?)(?:\s+on\s+(?:my\s+)?(?:phone|android|mobile))?$', lower)
    phone_explicit = any(w in lower for w in [
        "on my phone", "on phone", "on android", "on mobile",
        "my phone", "phone me", "phone call"
    ])

    if open_match:
        app_name_raw = open_match.group(1).strip()
        app_name_raw = _re.sub(r'\s+on\s+(my\s+)?(phone|android|mobile)$', '', app_name_raw).strip()
        pkg, resolved_name = _resolve_package(app_name_raw, session_id)
        android_is_paired = bool(target_android and target_android in android_sessions)
        # Route to phone if: explicit phone mention, OR known app + phone is paired, OR from android
        if pkg and (phone_explicit or android_is_paired or client_type == "android"):
            return await route("open_app", {"package": pkg, "name": resolved_name}, resolved_name)
        # Unknown app or no phone — let ARIA answer naturally
        else:
            # Unknown app — let ARIA handle it naturally
            return False

    # ── Call ──────────────────────────────────────────────────────────
    call_match = _re.search(r'\bcall\s+(.+)', lower)
    if call_match and (phone_explicit or client_type == "android"):
        name = call_match.group(1).strip()
        return await route("make_call", {"name": name, "number": ""})

    # ── Battery ───────────────────────────────────────────────────────
    if "battery" in lower and (phone_explicit or client_type == "android"):
        return await route("get_battery", {})

    # ── Read messages ─────────────────────────────────────────────────
    if ("read" in lower or "show" in lower) and "message" in lower and (phone_explicit or client_type == "android"):
        return await route("get_messages", {"count": 5})

    # ── Alarm ─────────────────────────────────────────────────────────
    alarm_match = _re.search(r'alarm\s+(?:at\s+)?(\d{1,2}:?\d{0,2}\s*(?:am|pm)?)', lower)
    if alarm_match and (phone_explicit or client_type == "android"):
        time_str = alarm_match.group(1).strip()
        # Parse "7am", "7:30am", "07:30"
        time_parse = _re.search(r'(\d{1,2}):?(\d{2})?\s*(am|pm)?', time_str)
        if time_parse:
            h = int(time_parse.group(1))
            m = int(time_parse.group(2) or 0)
            meridiem = (time_parse.group(3) or "").lower()
            if meridiem == "pm" and h != 12:
                h += 12
            elif meridiem == "am" and h == 12:
                h = 0
            return await route("set_alarm", {"hour": h, "minute": m})

    return False
# ─── Entry Point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import socket
    hostname = socket.gethostname()
    local_ip = socket.gethostbyname(hostname)

    print("\n" + "="*55)
    print(" ░█████╗░██████╗░██╗░█████╗░")
    print(" ██╔══██╗██╔══██╗██║██╔══██╗")
    print(" ███████║██████╔╝██║███████║")
    print(" ██╔══██║██╔══██╗██║██╔══██║")
    print(" ██║░░██║██║░░██║██║██║░░██║")
    print(" Adaptive Reasoning Intelligence Assistant")
    print("="*55)
    print(f" Local:  http://localhost:8000")
    print(f" LAN:    http://{local_ip}:8000")
    print(f" Model:  {ARIA_MODEL}")
    print("="*55 + "\n")

    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        log_level="info"
    )