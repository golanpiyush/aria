"""
ARIA — Main Server
FastAPI backend serving:
- REST API for chat
- WebSocket for real-time streaming
- Static web UI (accessible from any LAN device)
- Voice: STT (Whisper) + TTS (Edge TTS)
- PC Control: Lock / Shutdown / Restart / Sleep via LAN
"""
import random as _random
from datetime import datetime as _dt, timezone as _tz
import asyncio
import json
import os
import time
from fastapi.security import HTTPBasic, HTTPBasicCredentials
import httpx
import base64
import re                         
import subprocess                 
import platform                   
from pathlib import Path
from datetime import datetime
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect, UploadFile, File
from starlette.websockets import WebSocketState
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import uvicorn
import re as _re
from memory.memory_manager import autonomous_memory_update
from middleware import AuthMiddleware
from server import register_routes, relay, _execute_pc_command, _connections
from appmap import _PKG_CANDIDATES, _device_info, _resolve_package, _get_app_map_for_session
import secrets
from connection_state import device_registry, DEVICE_WEB, DEVICE_ANDROID, DEVICE_PC_CONTROLLER
from fuzzy_context import resolve_fuzzy_context
from auto_reply import schedule_followup, update_last_message_time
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
from aria_complaints import (
    observe_piyush,
    get_pending_complaint,
    schedule_complaint_nudge,
    mark_soniya_acknowledged,
    schedule_direct_piyush_nudge,
    get_habit_report,
)
import re as _re_think

_THINK_PATTERN = _re_think.compile(r'<think>(.*?)</think>', _re_think.DOTALL)
import re as _re_lastseen
_AUTH_FILE = Path(__file__).parent / "auth.json"

_LAST_SEEN_RE = _re_lastseen.compile(
    r'\b(last\s+(?:online|seen|active|on)|'
    r'when\s+(?:was|were|is|did)\s+\w+\s+(?:last|online|on|active|seen)|'
    r'is\s+\w+\s+(?:online|connected|on)\s*\??|'
    r'when\s+(?:was|is)\s+\w+\s+(?:on|active|last))\b',
    _re_lastseen.IGNORECASE
)

_KNOWN_USERS_LASTSEEN = {"piyush", "soniya"}  # expand as needed
_PROACTIVE_CHECKINS: dict[str, dict] = {
    "food": {
        "habit_key":  "no_food",
        "ask_after_hour": 14,       # ask if past 2pm and no food mention today
        "cooldown_hours": 8,        # don't ask more than once per 8 hours
        "questions": [
            "Did you eat today?",
            "Have you had anything to eat?",
            "Hey — eaten anything today?",
            "What did you eat today?",
            "You've been at it for hours — did you eat?",
        ],
        "last_asked": {},           # session_id → timestamp
    },
    "sleep": {
        "habit_key":  "no_sleep",
        "ask_after_hour": 3,        # ask if it's 3am+ and they're active
        "cooldown_hours": 12,
        "questions": [
            "Have you slept at all?",
            "When did you last sleep?",
            "It's past 3am — are you okay?",
            "You've been up a while. Did you sleep?",
        ],
        "last_asked": {},
    },
    "bath": {
        "habit_key":  "no_bath",
        "ask_after_hour": 10,       # ask if it's past 10am
        "cooldown_hours": 24,       # max once a day
        "questions": [
            "Have you showered today?",
            "Did you take a bath today?",
        ],
        "last_asked": {},
        "only_if_habit_seen": True, # only ask if no_bath has been seen before
    },
}



async def _guard_last_seen(
    user_message: str,
    username: str,
    websocket,
    session_id: str,
) -> bool:
    """
    Intercept last-online / last-seen queries.
    Answers from DeviceRegistry real timestamps — never the LLM.
    Returns True if handled (skip LLM call entirely).
    """
    import json
    if not _LAST_SEEN_RE.search(user_message):
        return False

    lower = user_message.lower()
    asked_about = next(
        (u for u in _KNOWN_USERS_LASTSEEN if u in lower and u != username.lower()),
        None,
    )
    if not asked_about:
        return False

    from connection_state import device_registry
    from connection_state import _format_last_seen

    sessions  = device_registry.get_sessions_for_user(asked_about)
    is_online = len(sessions) > 0

    if is_online:
        device_types = [s.get("device_type", "") for s in sessions]
        since        = sessions[0].get("connected_at", "")
        since_str    = f" (connected {_format_last_seen(since)})" if since else ""
        if "web" in device_types or "pc_controller" in device_types:
            reply = f"{asked_about.capitalize()} is online right now{since_str}."
        else:
            reply = f"{asked_about.capitalize()} is connected via app right now{since_str}."
    else:
        human = device_registry.get_last_seen_human(asked_about)
        if human == "never":
            reply = (
                f"I've never seen {asked_about.capitalize()} connect "
                f"since I started tracking sessions."
            )
        else:
            reply = f"{asked_about.capitalize()} was last online {human}."

    await websocket.send_text(json.dumps({"type": "start"}))
    await websocket.send_text(json.dumps({"type": "token", "content": reply}))
    await websocket.send_text(json.dumps({"type": "done"}))
    print(f"[LastSeen] Intercepted → {reply}")
    return True

def extract_thinking(text: str) -> tuple[str, str]:
    match = _THINK_PATTERN.search(text)
    if not match:
        # Also strip orphaned closing tags
        clean = re.sub(r'.*?</think>\s*', '', text, flags=re.DOTALL).strip()
        return clean, ""
    thinking   = match.group(1).strip()
    clean_text = _THINK_PATTERN.sub("", text).strip()
    # Strip any remaining orphaned tags
    clean_text = re.sub(r'</?think>', '', clean_text).strip()
    return clean_text, thinking

def _in_think_block(accumulated: str) -> bool:
    """Returns True if we're currently inside an open <think> tag."""
    last_open  = accumulated.rfind("<think>")
    last_close = accumulated.rfind("</think>")
    return last_open > last_close


_active_users: dict[str, float] = {}
    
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
    

app = FastAPI(title="ARIA", description="Adaptive Reasoning Intelligence Assistant")
# ─── ALL MIDDLEWARE FIRST — before any routes ─────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(AuthMiddleware)   # ← AFTER CORSMiddleware so it runs first
# ─── ADD THIS STARTUP EVENT HANDLER ──────────────────────────────────────
@app.on_event("startup")
async def startup_event():
    """
    Initialize background tasks on server startup.
    """
    print("\n" + "="*55)
    print("🚀 ARIA Startup: Initializing background tasks...")
    print("="*55)
    
    # Helper to get Piyush's active websocket
    def _get_piyush_websocket():
        """Find Piyush's active websocket session."""
        sessions = device_registry.get_sessions_for_user("piyush")
        if not sessions:
            return None
        # Prefer web client, then any connected client
        for session_info in sessions:
            sid = session_info.get("session_id")
            if sid and sid in _connections:
                return _connections[sid]
        return None
    
    # Helper to get Piyush's session history
    def _get_piyush_session(session_id):
        """Get Piyush's conversation history."""
        return get_session(session_id)
    
    # Start the proactive check-in loop (it's defined in this file, no import needed!)
    asyncio.create_task(
        _proactive_checkin_loop(
            get_piyush_websocket_fn=_get_piyush_websocket,
            get_piyush_session_fn=_get_piyush_session
        )
    )
    
    print("✅ Proactive check-in loop started")
    print("="*55 + "\n")

@app.get("/bg.mp4")
async def serve_bg_video():
    video_path = os.path.join(os.path.dirname(__file__), "web", "bg.mp4")
    return FileResponse(video_path, media_type="video/mp4")

@app.get("/public/status")
async def public_status():
    """Public status endpoint - no authentication required."""
    print("=== Public status check ===")
    
    # Check if Ollama is reachable
    ollama_status = "unknown"
    ollama_error = None
    model_loaded = False
    
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            r = await client.get(f"{OLLAMA_HOST}/api/tags")
            if r.status_code == 200:
                ollama_status = "online"
                print(f"✅ Ollama is online at {OLLAMA_HOST}")
                
                # Now check if our model exists in the list
                models = r.json().get('models', [])
                model_names = [m.get('name') for m in models]
                
                if ARIA_MODEL in model_names:
                    print(f"✅ Model '{ARIA_MODEL}' found")
                    
                    # Verify model is loadable
                    try:
                        r2 = await client.post(
                            f"{OLLAMA_HOST}/api/show",
                            json={"name": ARIA_MODEL},
                            timeout=2.0
                        )
                        model_loaded = r2.status_code == 200
                        if model_loaded:
                            print(f"✅ Model '{ARIA_MODEL}' is loadable")
                        else:
                            print(f"❌ Model '{ARIA_MODEL}' show failed: {r2.status_code}")
                    except Exception as e:
                        print(f"❌ Model check failed: {e}")
                        model_loaded = False
                else:
                    print(f"❌ Model '{ARIA_MODEL}' not found. Available: {model_names[:5]}")
                    model_loaded = False
            else:
                ollama_status = "error"
                ollama_error = f"HTTP {r.status_code}"
                print(f"❌ Ollama returned error: {r.status_code}")
    except httpx.ConnectError:
        ollama_status = "offline"
        ollama_error = "Connection refused - Ollama not running"
        print(f"❌ Cannot connect to Ollama at {OLLAMA_HOST}")
    except Exception as e:
        ollama_status = "error"
        ollama_error = str(e)
        print(f"❌ Unexpected error: {e}")

    # Determine overall system status
    if ollama_status == "online" and model_loaded:
        # Everything is working - ARIA is truly online
        system_status = "online"
        
        # Check if ARIA is currently processing any requests
        active_requests = len([s for s in sessions.keys() if s])
        
        if active_requests > 0:
            state = "busy"
            status_text = "PROCESSING"
        else:
            state = "idle"
            status_text = "IDLE"
            
    elif ollama_status == "online" and not model_loaded:
        # Ollama is running but model isn't available
        system_status = "degraded"
        state = "offline"
        status_text = f"MODEL '{ARIA_MODEL}' NOT FOUND"
        
    elif ollama_status == "offline":
        # Ollama is not running
        system_status = "offline"
        state = "offline"
        status_text = "OLLAMA NOT RUNNING"
        
    else:
        # Some other error
        system_status = "offline"
        state = "offline"
        status_text = f"ERROR: {ollama_error or 'Unknown'}"

    response_data = {
        "status": system_status,  # "online", "degraded", or "offline"
        "state": state,
        "status_text": status_text,
        "details": {
            "ollama": ollama_status,
            "model": {
                "name": ARIA_MODEL,
                "loaded": model_loaded
            },
            "error": ollama_error
        },
        "timestamp": datetime.now().isoformat()
    }
    
    print(f"Status response: {response_data}")
    return response_data

WEB_DIR = Path(__file__).parent / "web"

# THEN define routes
@app.get("/", response_class=HTMLResponse)
async def serve_ui():
    index_path = WEB_DIR / "index.html"
    if index_path.exists():
        return HTMLResponse(content=index_path.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>ARIA is running. UI not found.</h1>")

# THEN other routes
register_routes(app)
android_sessions: dict[str, WebSocket] = {} 
paired_sessions: dict[str, str] = {}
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
    match = ACTION_PATTERN.search(text)
    if not match:
        return text, None
    raw = match.group(1).strip()
    try:
        action = json.loads(raw)
    except json.JSONDecodeError:
        # Fix unquoted keys: {cmd:"foo"} → {"cmd":"foo"}
        try:
            fixed = re.sub(r'([{,]\s*)(\w+)\s*:', r'\1"\2":', raw)
            action = json.loads(fixed)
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

    (_re_cmd.compile(r'nickname[\s_]?(?:update|set)?|set[\s_]?nickname|update[\s_]?nickname|call[\s_]+\w+[\s_]+\w+', _re_cmd.I), "nickname_update"),
    #Web_tools
    (_re_cmd.compile(r'web[\s_]?search|search[\s_]?web|search|googl?e?|look[\s_]?up|find[\s_]?info', _re_cmd.I), "web_search"),
    (_re_cmd.compile(r'play[\s_]?music|yt[\s_]?music|youtube[\s_]?music|music[\s_]?play', _re_cmd.I), "play_music"),
    (_re_cmd.compile(r'stop[\s_]?music|pause[\s_]?music|stop[\s_]?playing|stop[\s_]?song', _re_cmd.I), "stop_music"),
    (_re_cmd.compile(r'play[\s_]?(?:on[\s_]?)?(?:you\s?tube|yt)|youtube[\s_]?(?:play|video|watch)', _re_cmd.I), "play_youtube"),
    (_re_cmd.compile(r'open[\s_]?browser|launch[\s_]?browser', _re_cmd.I), "open_pc_app"),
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
memory_pattern = re.compile(
    r'\b(memory_store|store in memory|remember(?: this| that thing)?)\b', 
    re.IGNORECASE
)

nickname_pattern = re.compile(
    r'\b(nickname_update|change\s+(piyush|soniya)\s+to\s+(this chat|him|her|that))\b',
    re.IGNORECASE
)
async def execute_action(action: dict, ws=None, username: str = "unknown", session_id: str = "default", role: str = None) -> str | None:
    from roles import can_use_pc_command, get_role as _get_role
    if role is None:
        role = _get_role(username)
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

    # Role gate — evaluator and guest have restricted PC access
    if not can_use_pc_command(username, cmd):
        msg = f"PC command '{cmd}' not available in your access level."
        await _send_tool_result(ws, "error", msg)
        print(f"[Action] Blocked '{cmd}' for role '{role}' ({username})")
        return msg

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
        app_name = action.get("name", "") or action.get("browser", "") or "chrome"
        # if cmd was open_browser with no name, default to chrome
        if not app_name:
            app_name = "chrome"
            return None
        result = await asyncio.to_thread(open_pc_app, app_name)
        print(f"[PC Tools] {result}")
        await _send_tool_result(ws, "pc_result", result)
        return result
    elif cmd in ("nickname_update", "nickname"):
        target   = action.get("target", "").strip()
        nickname = action.get("nickname", "").strip()
        if not target or not nickname:
            return None
        from memory import save_user_fact
        fact = f"{username} told ARIA to call {target} '{nickname}'."
        await asyncio.to_thread(
            save_user_fact,
            fact, "contact", username,
            username, None, None, session_id
        )
        print(f"[Memory] Nickname stored: {fact}")
        return f"Nickname set — I'll call {target} '{nickname}' when talking to you."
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
        query = action.get("query", "").strip()
        if not query:
            return None

        user_sessions = device_registry.get_sessions_for_user(username)
        print(f"[WebTools] play_music: username={username}, sessions={[s['device_type'] for s in user_sessions]}")

        # 1. Try PC controller first
        pc_session = next((s for s in user_sessions if s["device_type"] == "pc_controller"), None)
        if pc_session:
            target_ws = _connections.get(pc_session["session_id"])
            if target_ws:
                try:
                    await target_ws.send_text(json.dumps({
                        "type": "tool_action",
                        "action": {"cmd": "play_music", "query": query}
                    }))
                    result = f"Playing '{query}' on your PC."
                    await _send_tool_result(ws, "pc_result", result)
                    print(f"[WebTools] Routed play_music to {username}'s PC controller")
                    return result
                except Exception:
                    pass

        # 2. Fall back to web browser
        user_web = next((s for s in user_sessions if s["device_type"] == "web"), None)
        if user_web:
            target_ws = _connections.get(user_web["session_id"])
            if target_ws:
                try:
                    await target_ws.send_text(json.dumps({
                        "type": "tool_action",
                        "action": {"cmd": "play_music", "query": query}
                    }))
                    result = f"Playing '{query}' on your browser."
                    await _send_tool_result(ws, "pc_result", result)
                    print(f"[WebTools] Routed play_music to {username}'s browser")
                    return result
                except Exception:
                    pass

        # 3. Local fallback for Piyush only
        if username.lower() in ("piyush", "unknown"):
            result = await asyncio.to_thread(play_on_ytmusic, query)
            await _send_tool_result(ws, "pc_result", result)
            return result

        result = "No PC or browser session available to play music on."
        await _send_tool_result(ws, "pc_result", result)
        return result
     # ── Stop music ────────────────────────────────────────────────────────────
    elif cmd == "stop_music":
        user_sessions = device_registry.get_sessions_for_user(username)
        pc_session = next((s for s in user_sessions if s["device_type"] == "pc_controller"), None)
        if pc_session:
            target_ws = _connections.get(pc_session["session_id"])
            if target_ws:
                await target_ws.send_text(json.dumps({
                    "type": "tool_action",
                    "action": {"cmd": "stop_music"}
                }))
                result = "Music stopped."
                await _send_tool_result(ws, "pc_result", result)
                print(f"[WebTools] Routed stop_music to {username}'s PC controller")
                return result
        from tools.web_tools import stop_music
        result = await asyncio.to_thread(stop_music)
        await _send_tool_result(ws, "pc_result", result)
        return result
    # ── Play on YouTube (video fallback) ─────────────────────────────────────
    elif cmd == "play_youtube":
        query = action.get("query", "").strip()
        if not query:
            return None
        user_sessions = device_registry.get_sessions_for_user(username)

        # 1. Try PC controller first
        pc_session = next((s for s in user_sessions if s["device_type"] == "pc_controller"), None)
        if pc_session:
            target_ws = _connections.get(pc_session["session_id"])
            if target_ws:
                try:
                    await target_ws.send_text(json.dumps({
                        "type": "tool_action",
                        "action": {"cmd": "play_youtube", "query": query}
                    }))
                    result = f"Playing '{query}' on YouTube on your PC."
                    await _send_tool_result(ws, "pc_result", result)
                    print(f"[WebTools] Routed play_youtube to {username}'s PC controller")
                    return result
                except Exception:
                    pass

        # 2. Fallback — browser
        user_web = next((s for s in user_sessions if s["device_type"] == "web"), None)
        if user_web:
            target_ws = _connections.get(user_web["session_id"])
            if target_ws:
                try:
                    await target_ws.send_text(json.dumps({
                        "type": "tool_action",
                        "action": {"cmd": "play_youtube", "query": query}
                    }))
                    result = f"Playing '{query}' on YouTube in your browser."
                    await _send_tool_result(ws, "pc_result", result)
                    print(f"[WebTools] Routed play_youtube to {username}'s browser")
                    return result
                except Exception:
                    pass

        result = await asyncio.to_thread(play_yt_video, query)
        await _send_tool_result(ws, "pc_result", result)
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

    elif memory_pattern.search(cmd):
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


async def _proactive_checkin_loop(get_piyush_websocket_fn, get_piyush_session_fn):
    """
    Background loop. Every 30 minutes checks if ARIA should ask Piyush something.

    Args:
        get_piyush_websocket_fn: callable() → websocket | None
            Returns Piyush's active WebSocket if connected, else None.
            Example: lambda: _piyush_ws.get("piyush")

        get_piyush_session_fn: callable(session_id) → list[dict]
            Returns Piyush's current history.
            Example: lambda sid: get_session(sid)
    """
    from starlette.websockets import WebSocketState
    import json as _json

    while True:
        await asyncio.sleep(1800)   # check every 30 minutes

        ws = get_piyush_websocket_fn()
        if not ws:
            continue

        try:
            if ws.client_state != WebSocketState.CONNECTED:
                continue
        except Exception:
            continue

        now_utc = _dt.now(_tz.utc)
        hour    = now_utc.hour

        from aria_complaints import _load_habits
        habits  = _load_habits()
        today   = _dt.now(_tz.utc).strftime("%Y-%m-%d")

        for checkin_key, cfg in _PROACTIVE_CHECKINS.items():
            habit_key = cfg["habit_key"]

            # Only ask at the right hour
            if hour < cfg["ask_after_hour"]:
                continue

            # Only ask if habit has been seen before (if flag set)
            if cfg.get("only_if_habit_seen"):
                if habits.get(habit_key, {}).get("count", 0) == 0:
                    continue

            # Don't ask if habit was mentioned today already (they told us)
            if habits.get(habit_key, {}).get("daily_counts", {}).get(today, 0) > 0:
                continue

            # Cooldown check
            last_asked = cfg["last_asked"].get("piyush", 0)
            cooldown_s = cfg["cooldown_hours"] * 3600
            if time.time() - last_asked < cooldown_s:
                continue

            # Ask
            question = _random.choice(cfg["questions"])
            print(f"[Complaints] Proactive check-in [{checkin_key}]: {question}")

            try:
                await ws.send_text(_json.dumps({"type": "start"}))
                await ws.send_text(_json.dumps({"type": "token", "content": question}))
                await ws.send_text(_json.dumps({
                    "type": "done", "auto_reply": True,
                    "checkin": True, "checkin_type": checkin_key
                }))
                cfg["last_asked"]["piyush"] = time.time()
            except Exception as e:
                print(f"[Complaints] Checkin WS failed: {e}")

            # Only one checkin per cycle
            break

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

def _load_auth_cached() -> dict:
    """Load auth.json — simple, no caching needed at this scale."""
    try:
        with open(_AUTH_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def _resolve_ws_identity(token_param: str) -> tuple[str, str]:
    """
    Decode a Basic-auth token from a WebSocket query param,
    validate the username+password against auth.json,
    and return (canonical_username, role).

    Falls back to ("guest", "guest") on any failure so the
    connection is never hard-rejected — ARIA just treats them as a guest.

    Fixes:
      - Typo usernames (piysuh) are rejected and fall back to guest
        instead of silently becoming a phantom user
      - Password is actually checked
      - Returned username is always the canonical key from auth.json
    """
    if not token_param:
        return "guest", "guest"

    try:
        decoded  = base64.b64decode(token_param).decode()
        username, _, password = decoded.partition(":")
        username = username.strip().lower()
    except Exception:
        return "guest", "guest"

    auth = _load_auth_cached()
    entry = auth.get(username)

    # ── New format: {"piyush": {"password": "...", "role": "builder"}} ────────
    if isinstance(entry, dict):
        stored_pw = entry.get("password", "")
        # Guest role allows empty password
        if stored_pw and stored_pw != password:
            print(f"[WS Auth] Bad password for '{username}' — treating as guest")
            return "guest", "guest"
        role = entry.get("role", "guest")
        print(f"[WS Auth] ✓ {username} / role={role}")
        return username, role

    # ── Legacy format: {"piyush": "password"} ─────────────────────────────────
    elif isinstance(entry, str):
        if entry and entry != password:
            print(f"[WS Auth] Bad password for '{username}' — treating as guest")
            return "guest", "guest"
        role = "builder" if username in ("piyush", "soniya") else "guest"
        print(f"[WS Auth] ✓ {username} / role={role} (legacy)")
        return username, role

    # ── Unknown username ───────────────────────────────────────────────────────
    else:
        print(f"[WS Auth] Unknown username '{username}' — treating as guest")
        return "guest", "guest"

# ─── Core Chat Logic ──────────────────────────────────────────────────────────

async def chat_with_aria(user_message: str, session_id: str = "default", username: str = "unknown", role: str = "guest") -> str:
    print(f"[{username} → ARIA]: {user_message}")

    history = get_session(session_id)
    user_message = resolve_fuzzy_context(user_message, history)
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
    import re as _mem_re
    if _mem_re.search(r'\b(play|song|music|track|album|artist)\b', user_message, _mem_re.I):
        filtered_lines = [
            line for line in memory_context.splitlines()
            if not _mem_re.search(r'\b(play|played|playing|song|music|track)\b', line, _mem_re.I)
        ]
        memory_context = "\n".join(filtered_lines).strip()

    pending_msgs = get_pending_messages(username)
    pending_ids  = [m["id"] for m in pending_msgs]

    device_ctx = ""
    if session_id in _device_info:
        d = _device_info[session_id]
        device_ctx = f"USER'S PHONE: {d['brand'].title()} {d['model']} ({d['name']}). "

    dt_ctx   = f"[CURRENT DATETIME: {get_datetime_context()}]"
    base_msg = device_ctx + user_message if device_ctx else user_message

    if pending_msgs:
        base_msg = base_msg + " [PENDING MESSAGES TO DELIVER THIS TURN]"

    from roles import is_qa_turn as _is_qa_turn
    _qa_turn = _is_qa_turn(username, user_message)

    messages = build_prompt(
        f"{dt_ctx}\n{base_msg}",
        memory_context,
        history,
        username=username,
        pending_msgs=pending_msgs if pending_msgs else None,
        role=role,
        qa_turn=_qa_turn,
    )

    clean_reply = ""
    action      = None

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                f"http://127.0.0.1:8001/api/chat",
                json={
                    "model":    ARIA_MODEL,
                    "messages": messages,
                    "stream":   False,
                    "username": username,
                    "options": {
                        "temperature":    0.55,    # was 0.62 — sharper, less rambling
                        "top_p":          0.85,
                        "num_ctx":        8192,    # LOWER this from 12288 — frees VRAM for better generation
                        "repeat_penalty": 1.18,    # was 1.15 — reduces repetition more
                        "num_predict":    512,     # cap output length — prevents VRAM spike on long replies
                        "num_gpu":        99,      # force ALL layers to GPU, none to CPU
                        "num_thread":     6,       # use more CPU threads for prompt processing
                    }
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

    # Skip play commands here — stream_and_speak second pass handles them
        # with the real ws and real _connections. Running here causes double execution.
    _SKIP_INTERNAL = {"play_music", "play_youtube", "stop_music"}
    if action and action.get("cmd", "").lower() not in _SKIP_INTERNAL:
        asyncio.create_task(execute_action(action, username=username, session_id=session_id))

    # Only mark delivered if ARIA gave a substantive response
    if pending_ids:
        if len(clean_reply) > 40:
            asyncio.create_task(asyncio.to_thread(mark_messages_delivered, pending_ids))
            print(f"[CrossMsg] Delivered {len(pending_ids)} pending message(s) to {username}")
        else:
            print(f"[CrossMsg] Response too short ({len(clean_reply)} chars) — not marking delivered, will retry next turn")

    history.append({"role": "user",      "content": user_message})
    history.append({"role": "assistant", "content": clean_reply})
    if len(history) > 14:
        sessions[session_id] = history[-14:]

    asyncio.create_task(
        asyncio.to_thread(save_conversation, user_message, clean_reply, session_id, username)
    )
    from roles import is_session_only, wants_eval_logging
    from roles import is_qa_turn as _is_qa_turn

    if not is_session_only(username):
        asyncio.create_task(
            autonomous_memory_update(user_message, clean_reply, session_id, username)
        )

    if wants_eval_logging(username):
        from eval_logger import log_eval_turn
        _qa_turn = _is_qa_turn(username, user_message)
        log_eval_turn(
            session_id, username, user_message, clean_reply,
            action=action, tts=False, qa_turn=_qa_turn
        )

    print(f"[ARIA → {username}]: {clean_reply}")
    return clean_reply


async def stream_chat_with_aria(user_message: str, session_id: str = "default", username: str = "unknown", role: str = "guest"):
    print(f"[{username} → ARIA]: {user_message}")
    history = get_session(session_id)
    user_message = resolve_fuzzy_context(user_message, history)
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
    import re as _mem_re
    if _mem_re.search(r'\b(play|song|music|track|album|artist)\b', user_message, _mem_re.I):
        filtered_lines = [
            line for line in memory_context.splitlines()
            if not _mem_re.search(r'\b(play|played|playing|song|music|track)\b', line, _mem_re.I)
        ]
        memory_context = "\n".join(filtered_lines).strip()

    pending_msgs = get_pending_messages(username)
    pending_ids  = [m["id"] for m in pending_msgs]

    device_ctx = ""
    if session_id in _device_info:
        d = _device_info[session_id]
        device_ctx = f"USER'S PHONE: {d['brand'].title()} {d['model']} ({d['name']}). "

    dt_ctx   = f"[CURRENT DATETIME: {get_datetime_context()}]"
    base_msg = device_ctx + user_message if device_ctx else user_message

    if pending_msgs:
        base_msg = base_msg + " [PENDING MESSAGES TO DELIVER THIS TURN]"

    from roles import is_qa_turn as _is_qa_turn
    _qa_turn = _is_qa_turn(username, user_message)

    messages = build_prompt(
        f"{dt_ctx}\n{base_msg}",
        memory_context,
        history,
        username=username,
        pending_msgs=pending_msgs if pending_msgs else None,
        role=role,
        qa_turn=_qa_turn,
    )

    full_response = ""

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            async with client.stream(
                "POST",
                f"http://127.0.0.1:8001/api/chat",
                json={
                    "model":    ARIA_MODEL,
                    "messages": messages,
                    "stream":   True,
                    "username": username,
                    # "options": {
                    #     "temperature":    0.55,    # was 0.62 — sharper, less rambling
                    #     "top_p":          0.85,
                    #     "num_ctx":        8192,    # LOWER this from 12288 — frees VRAM for better generation
                    #     "repeat_penalty": 1.18,    # was 1.15 — reduces repetition more
                    #     "num_predict":    512,     # cap output length — prevents VRAM spike on long replies
                    #     "num_gpu":        99,      # force ALL layers to GPU, none to CPU
                    #     "num_thread":     6,       # use more CPU threads for prompt processing
                    # }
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
        print(f"[ARIA → {username}]: {clean_response}")
        if thinking:
            from utils.debug_logger import log_thinking
            log_thinking(session_id, user_message, thinking, clean_response)

        _SKIP_INTERNAL = {"play_music", "play_youtube", "stop_music"}
        if action and action.get("cmd", "").lower() not in _SKIP_INTERNAL:
            asyncio.create_task(execute_action(action, username=username, session_id=session_id))

        # Only mark delivered if ARIA gave a substantive response
        if pending_ids:
            if len(clean_response) > 40:
                asyncio.create_task(asyncio.to_thread(mark_messages_delivered, pending_ids))
                print(f"[CrossMsg] Delivered {len(pending_ids)} pending message(s) to {username}")
            else:
                print(f"[CrossMsg] Response too short ({len(clean_response)} chars) — not marking delivered, will retry next turn")

        history.append({"role": "user",      "content": user_message})
        history.append({"role": "assistant",  "content": clean_response})
        if len(history) > 14:
            sessions[session_id] = history[-14:]

        asyncio.create_task(
            asyncio.to_thread(save_conversation, user_message, clean_response, session_id, username)
        )
        from roles import is_session_only, wants_eval_logging
        from roles import is_qa_turn as _is_qa_turn

        if not is_session_only(username):
            asyncio.create_task(
                autonomous_memory_update(user_message, clean_response, session_id, username)
            )

        if wants_eval_logging(username):
            from eval_logger import log_eval_turn
            _qa_turn = _is_qa_turn(username, user_message)
            log_eval_turn(
                session_id, username, user_message, clean_response,
                action=action, tts=False, qa_turn=_qa_turn
            )


# ─── HTTP Routes ──────────────────────────────────────────────────────────────



@app.websocket("/ws/voice/{session_id}")
async def voice_chat_websocket(websocket: WebSocket, session_id: str):
    await websocket.accept()
    token_param    = websocket.query_params.get("token", "")
    username, role = _resolve_ws_identity(token_param)

    import os
    api_key = ""
    for _k in ("GROQ_API_KEY", "GROQ_API_KEY_FALLBACK", "GROQ_API_KEY_4"):
        api_key = os.environ.get(_k, "").strip()
        if api_key:
            break

    print(f"[VoiceChat WS] Connected: {session_id} as {username}")

    voice_task   = None
    interrupted  = asyncio.Event()   # ← interrupt signal

    async def send(payload: dict):
        try:
            from starlette.websockets import WebSocketState
            if websocket.client_state == WebSocketState.CONNECTED:
                await websocket.send_text(json.dumps(payload))
        except Exception:
            pass

    try:
        raw  = await websocket.receive_text()
        data = json.loads(raw)

        if data.get("type") != "start_voice_chat":
            await send({"type": "error", "message": "Send start_voice_chat first"})
            return

        await send({"type": "voice_status", "status": "starting"})

        from tools.voice_chat import run_voice_chat

        voice_task = asyncio.create_task(
            run_voice_chat(
                session_id    = session_id,
                username      = username,
                role          = role,
                api_key       = api_key,
                ws            = websocket,
                interrupted   = interrupted,        # ← pass event
                on_user_text  = lambda t: send({"type": "transcript",   "text": t}),
                on_aria_token = lambda t: send({"type": "token",        "content": t}),
                on_aria_done  = lambda r: send({"type": "voice_done",   "reply": r}),
                on_status     = lambda s: send({"type": "voice_status", "status": s}),
            )
        )

        while True:
            try:
                raw  = await asyncio.wait_for(websocket.receive_text(), timeout=1.0)
                data = json.loads(raw)

                if data.get("type") == "stop_voice_chat":
                    if voice_task and not voice_task.done():
                        voice_task.cancel()
                    await send({"type": "voice_status", "status": "stopped"})
                    break

                elif data.get("type") == "interrupt":
                    # User spoke over ARIA — signal the voice loop
                    interrupted.set()
                    await send({"type": "interrupted"})

                elif data.get("type") == "mute":
                    pass  # handled server side if needed

            except asyncio.TimeoutError:
                if voice_task and voice_task.done():
                    break
                continue
            except WebSocketDisconnect:
                break

    except WebSocketDisconnect:
        pass
    except Exception as e:
        print(f"[VoiceChat WS] Error: {e}")
        await send({"type": "error", "message": str(e)})
    finally:
        if voice_task and not voice_task.done():
            voice_task.cancel()
        print(f"[VoiceChat WS] Disconnected: {session_id}")
        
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


@app.get("/status")
async def get_aria_status():
    """
    Get ARIA's current operational status.
    Returns: online, offline, or busy with current state
    Used by login screen to show "ARIA IS ONLINE · IDLE" etc.
    """
    # Check if Ollama is reachable
    ollama_status = "unknown"
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            r = await client.get(f"{OLLAMA_HOST}/api/tags")
            if r.status_code == 200:
                ollama_status = "online"
            else:
                ollama_status = "error"
    except:
        ollama_status = "offline"

    # Check if ARIA model is loaded
    model_loaded = False
    if ollama_status == "online":
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                r = await client.post(
                    f"{OLLAMA_HOST}/api/show",
                    json={"name": ARIA_MODEL}
                )
                model_loaded = r.status_code == 200
        except:
            model_loaded = False

    # Determine overall state
    if ollama_status != "online":
        state = "offline"
        status_text = "OFFLINE"
    elif not model_loaded:
        state = "offline"
        status_text = "MODEL NOT LOADED"
    else:
        # Check if ARIA is currently processing any requests
        # You can track this with a global counter or check active websockets
        active_requests = len([ws for ws in android_sessions.values() if ws.client_state == WebSocketState.CONNECTED])
        
        # You might want to add a processing flag - for now using active websockets as heuristic
        if active_requests > 0:
            state = "busy"
            status_text = "PROCESSING"
        else:
            state = "idle"
            status_text = "& IDLE"

    # Get current personality settings
    settings = get_current_settings()
    
    # Get memory stats
    memory_stats = get_memory_stats()
    
    return {
        "status": "online",  # Overall server status
        "state": state,       # idle, busy, offline
        "status_text": status_text,  # Human-readable status
        "ollama": ollama_status,
        "model": {
            "name": ARIA_MODEL,
            "loaded": model_loaded
        },
        "personality": {
            "mode": settings["personality"],
            "label": settings["personality_label"]
        },
        "memory": {
            "conversations": memory_stats.get("total_conversations", 0),
            "facts": memory_stats.get("total_facts", 0)
        },
        "connections": {
            "web": len([s for s in sessions.keys() if s]),
            "android": len(android_sessions)
        },
        "timestamp": datetime.now().isoformat()
    }

# ─── TTS Debug ────────────────────────────────────────────────────────────────

async def debug_tts_pipeline(user_message: str, session_id: str, username: str = "unknown"):
    """
    Full TTS pipeline trace — call this from a test endpoint.
    Prints exactly where things break.
    """
    print("\n" + "="*60)
    print(f"[TTS DEBUG] Starting pipeline for: '{user_message[:50]}'")
    print("="*60)

    # ── Step 1: Check Edge TTS directly ───────────────────────────────
    print("\n[1] Testing Edge TTS directly...")
    try:
        from tools.voice import text_to_speech_base64, load_voice_settings
        vs = load_voice_settings()
        print(f"    Voice settings: {vs}")

        test_audio = await text_to_speech_base64("This is a test.")
        if test_audio:
            print(f"    ✓ Edge TTS works — got {len(test_audio)} chars of base64")
        else:
            print("    ✗ Edge TTS returned empty string — voice engine broken")
            print("      Check: is edge-tts installed? Run: pip install edge-tts")
    except Exception as e:
        print(f"    ✗ Edge TTS exception: {e}")

    # ── Step 2: Check flush logic ──────────────────────────────────────
    print("\n[2] Testing sentence flush logic...")
    test_sentences = [
        "Hello there.",
        "This is ARIA speaking, and I am working correctly.",
        "Short.",
        "No punctuation here",
        "First sentence. Second sentence. Third.",
    ]
    for s in test_sentences:
        flush = _find_flush_point(s)
        speakable = _is_speakable(s[:flush+1]) if flush != -1 else False
        print(f"    '{s[:40]}' → flush_at={flush}, speakable={speakable}")

    # ── Step 3: Stream tokens and trace TTS queue ──────────────────────
    print("\n[3] Streaming response and tracing TTS chunks...")
    sentence_buf = ""
    chunks_queued = []
    token_count = 0

    try:
        async for token in stream_chat_with_aria(user_message, session_id, username=username):
            token_count += 1
            clean_token = ACTION_PATTERN.sub("", token)
            sentence_buf += clean_token

            flush_at = _find_flush_point(sentence_buf)
            if flush_at != -1:
                chunk = sentence_buf[:flush_at + 1].strip()
                remainder = sentence_buf[flush_at + 1:]
                if _is_speakable(chunk):
                    chunks_queued.append(chunk)
                    print(f"    → Queued chunk #{len(chunks_queued)}: '{chunk[:60]}'")
                    sentence_buf = remainder

        # Final buffer
        final = sentence_buf.strip()
        if _is_speakable(final):
            chunks_queued.append(final)
            print(f"    → Queued final chunk: '{final[:60]}'")

        print(f"\n    Total tokens received: {token_count}")
        print(f"    Total TTS chunks queued: {len(chunks_queued)}")

        if token_count == 0:
            print("    ✗ No tokens from stream — LLM or streaming broken")
        if len(chunks_queued) == 0:
            print("    ✗ No chunks queued — flush logic never triggered")
            print(f"      Remaining in buffer: '{sentence_buf[:100]}'")
            print(f"      Buffer length: {len(sentence_buf)}")
            print(f"      MIN_HARD_CHARS={MIN_HARD_CHARS}, MIN_SOFT_CHARS={MIN_SOFT_CHARS}")

    except Exception as e:
        print(f"    ✗ Stream error: {e}")
        import traceback
        traceback.print_exc()

    # ── Step 4: Test TTS on each queued chunk ──────────────────────────
    print("\n[4] Testing TTS on each queued chunk...")
    if not chunks_queued:
        print("    ✗ No chunks to test")
    else:
        for i, chunk in enumerate(chunks_queued):
            try:
                audio = await text_to_speech_base64(chunk)
                if audio:
                    duration = _mp3_duration_seconds(audio)
                    print(f"    Chunk {i+1}: ✓ {len(audio)} chars b64, ~{duration:.2f}s | '{chunk[:50]}'")
                else:
                    print(f"    Chunk {i+1}: ✗ Empty audio | '{chunk[:50]}'")
                    # Check why
                    stripped = chunk.strip(" .,!?;:-–—()[]{}\"'\n\t")
                    has_alpha = any(c.isalpha() for c in stripped)
                    print(f"              stripped='{stripped[:40]}', has_alpha={has_alpha}, len={len(stripped)}")
            except Exception as e:
                print(f"    Chunk {i+1}: ✗ Exception: {e}")

    # ── Step 5: WebSocket send simulation ─────────────────────────────
    print("\n[5] Checking WebSocket audio send path...")
    print(f"    _mp3_duration_seconds test on dummy b64:")
    dummy = "//uQxAAAAAAAAAAAAAAAAAAAAAAAWGluZwAAAA8AAAACAAACcQCA"
    dur = _mp3_duration_seconds(dummy)
    print(f"    dummy duration = {dur:.3f}s (should be > 0)")
    if dur > 10:
        print("    ⚠ Duration seems too long — worker might be sleeping too long between chunks")
    elif dur <= 0:
        print("    ✗ Duration returned 0 or negative — sleep(0) means chunks overlap")

    print("\n" + "="*60)
    print("[TTS DEBUG] Done. Check output above for ✗ markers.")
    print("="*60 + "\n")


# ── Test endpoint — hit this from browser or curl ─────────────────────────────

@app.get("/debug/tts")
async def tts_debug_endpoint(msg: str = "Hey ARIA, are you working?", session: str = "debug_tts"):
    """
    GET /debug/tts?msg=hello&session=test
    Runs the full TTS debug pipeline and prints results to server console.
    """
    asyncio.create_task(debug_tts_pipeline(msg, session))
    return {
        "status": "running",
        "message": "Check server console for full TTS debug output.",
        "tip": "Look for ✗ markers to find the break point."
    }

@app.post("/public/chat")
async def public_chat(payload: dict):
    """
    Stateless public endpoint for evaluator/teacher demo.
    No facts stored. No private memory accessed.
    Session context only — resets on each POST unless session_id is passed.
    """
    message    = payload.get("message", "").strip()
    session_id = payload.get("session_id", "public_demo")
    if not message:
        return JSONResponse({"error": "No message provided"}, status_code=400)

    response = await chat_with_aria(
        message,
        session_id=session_id,
        username="evaluator",
        role="evaluator",
    )
    return {
        "response":   response,
        "session_id": session_id,
        "role":       "evaluator",
        "memory":     "session-only",
    }

@app.get("/public/demo")
async def serve_demo():
    """Serve the minimal demo page for teacher/evaluator."""
    demo_path = WEB_DIR / "demo.html"
    if demo_path.exists():
        return HTMLResponse(content=demo_path.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>ARIA Demo</h1><p>demo.html not found in web/</p>")


# ─── Eval Logs API (builder/qa only) ─────────────────────────────────────────

# @app.get("/eval/logs")
# async def list_eval_logs_endpoint(request: Request):
#     role = getattr(request.state, "role", "guest")
#     if role not in ("builder", "qa"):
#         return JSONResponse({"error": "Access denied"}, status_code=403)
#     from eval_logger import list_eval_logs
#     logs = list_eval_logs()
#     return {"count": len(logs), "logs": logs}


# @app.get("/eval/logs/{filename}")
# async def get_eval_log(filename: str, request: Request):
#     role = getattr(request.state, "role", "guest")
#     if role not in ("builder", "qa"):
#         return JSONResponse({"error": "Access denied"}, status_code=403)
#     from eval_logger import _LOG_DIR
#     path = _LOG_DIR / filename
#     if not path.exists() or not path.name.startswith("eval_"):
#         return JSONResponse({"error": "Log not found"}, status_code=404)
#     return HTMLResponse(
#         content=f"<pre>{path.read_text(encoding='utf-8')}</pre>",
#         media_type="text/html"
#     )

@app.get("/eval/logs")
async def list_eval_logs_endpoint():
    from eval_logger import list_eval_logs
    logs = list_eval_logs()
    return {"count": len(logs), "logs": logs}


@app.get("/eval/logs/{filename}")
async def get_eval_log(filename: str):
    from eval_logger import _LOG_DIR
    path = _LOG_DIR / filename
    if not path.exists() or not path.name.startswith("eval_"):
        return JSONResponse({"error": "Log not found"}, status_code=404)
    return HTMLResponse(
        content=f"<pre>{path.read_text(encoding='utf-8')}</pre>",
        media_type="text/html"
    )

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

# @app.get("/complaints/habits")
# async def habits_endpoint(token: str = Query(...)):
#     try:
#         username, role = decode_token(token)   # use your existing decode_token
#     except Exception:
#         raise HTTPException(status_code=401, detail="Invalid token")
#     if username.lower() not in ("piyush", "soniya", "evaluator"):
#         raise HTTPException(status_code=403, detail="Not authorized")
#     return get_habit_report()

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


def mark_user_active(username: str):
    if username and username != "unknown":
        _active_users[username] = time.time()

def get_active_users() -> list[str]:
    now = time.time()
    # Consider active if seen in last 5 minutes
    return [u for u, t in _active_users.items() if now - t < 300]

def mark_user_inactive(username: str):
    _active_users.pop(username, None)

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


def _action_makes_sense_local(user_msg: str, action: dict) -> bool:
    """Mirror of proxy.py's _action_makes_sense — prevents double-execution of hallucinated actions."""
    if not action:
        return True
    cmd = action.get("cmd", "").lower()
    trigger_words = {
        "screenshot":     ["screenshot", "screen", "capture"],
        "sysinfo":        ["cpu", "ram", "memory", "disk", "sysinfo", "system info", "stats"],
        "processes":      ["process", "running", "task"],
        "kill_process":   ["kill", "close", "terminate", "end"],
        "clipboard_read": ["clipboard", "paste", "copy"],
        "clipboard_write":["clipboard", "copy", "write"],
        "run_code":       ["run", "execute", "code", "script"],
    }
    words = trigger_words.get(cmd, [])
    if words and not any(w in user_msg for w in words):
        print(f"[Main] Blocked hallucinated ws-action '{cmd}'")
        return False
    return True

async def stream_and_speak(
    user_message: str,
    session_id: str,
    websocket: WebSocket,
    want_tts: bool,
    username="unknown",
    role="guest"
):  
    tts_queue: asyncio.Queue[str | None] = asyncio.Queue()
    worker_task = None

    if want_tts:
        worker_task = asyncio.create_task(
            _tts_worker(tts_queue, websocket)
        )

    sentence_buf = ""
    full_collected = ""  # collect full response for ws-aware action execution
 
    
    await websocket.send_text(json.dumps({"type": "thinking"}))

    try:
        async for token in stream_chat_with_aria(user_message, session_id, username=username, role=role):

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
    _TOOL_CMDS_WS_ONLY = {
        "screenshot", "sysinfo", "processes", "run_code",
        "clipboard_read", "clipboard_write","play_music", "play_youtube", "stop_music",
    }

    if full_collected:
        _, action = extract_action(full_collected)
        if action:
            cmd = action.get("cmd", "").lower()
            # Only re-run tool commands that need ws — and only if the action
            # was actually triggered by a real user request (not hallucinated)
            user_msg_for_check = user_message.lower()
            if cmd in _TOOL_CMDS_WS_ONLY and _action_makes_sense_local(user_msg_for_check, action):
                print(f"[WS-Tools] Second pass firing: {cmd} for {username}")
                asyncio.create_task(execute_action(action, ws=websocket, username=username, session_id=session_id))


# ─── WebSocket ────────────────────────────────────────────────────────────────
@app.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    await websocket.accept()
    token_param          = websocket.query_params.get("token", "")
    username, ws_role    = _resolve_ws_identity(token_param)
    mark_user_active(username)  # ← HERE, once on connect
    if username.lower() == "soniya":
        asyncio.create_task(
            schedule_complaint_nudge(session_id, username, websocket, [])
        )
    qs = str(websocket.url.query)
    if "device_type=pc_controller" in qs:
        client_type = "pc_controller"
    elif "device_type=android" in qs:
        client_type = "android"
    else:
        client_type = "web"
    relay.register(session_id, websocket, client_type)
    device_registry.register(username, session_id, client_type)
    # guarantee _connections is populated regardless of relay internals
    _connections[session_id] = websocket
    print(f"[WS] Connected: {session_id} from {websocket.client.host} as {username} [{client_type}]")

    try:
        while True:
            raw      = await websocket.receive_text()
            data     = json.loads(raw)
            msg_type = data.get("type", "chat")
            # ← REMOVE the bad username = raw.get(...) line that was here
            # ← REMOVE the misplaced mark_user_active that was here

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
                if user_message:
                    update_last_message_time(session_id)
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
                if await _guard_last_seen(user_message, username, websocket, session_id):
                    continue
                context_prefix = "[CLIENT: ANDROID APP]" if client_type == "android" else "[CLIENT: WEB BROWSER]"
                await websocket.send_text(json.dumps({"type": "start"}))
                _ws_role = ws_role
                
                await stream_and_speak(
                    f"{context_prefix} {user_message}",
                    session_id, websocket, want_tts,
                    username=username, role=_ws_role
                )
                await websocket.send_text(json.dumps({"type": "done"}))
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
                if username.lower() == "piyush":
                    asyncio.create_task(
                        observe_piyush(username, user_message, _last_aria)
                    )
                    # Also check if any habit just hit alarmed — fire direct nudge
                    asyncio.create_task(
                        schedule_direct_piyush_nudge(session_id, username, websocket, _hist)
                    )
                # ── Ghost: observe this turn for pattern detection ────────────
                try:
                    from memory.ghostmemory import ghost_observe_async
                    asyncio.create_task(
                        ghost_observe_async(username, user_message)
                    )
                except Exception:
                    pass
                # ── Mood: observe tone of this turn ──────────────────────────
                try:
                    from memory.ghostmemory import _extract_tone
                    from memory.mood import mood_observe_async
                    _tone = _extract_tone(user_message)
                    asyncio.create_task(mood_observe_async(username, _tone))
                except Exception:
                    pass
                    
                # ── Echo: store this turn + flag corrections ──────────────────
                try:
                    from memory.echo import echo_store_async, echo_flag_wrong_async
                    from memory.memory_manager import _CORRECTION_PATTERNS
                    # Store the completed response for future echo lookup
                    # We need the final reply — grab it from session history
                    _hist = get_session(session_id)
                    if _hist and len(_hist) >= 2:
                        _last_reply = _hist[-1].get("content", "")
                        asyncio.create_task(
                            echo_store_async(username, session_id, user_message, _last_reply)
                        )
                    # Flag if user is correcting a past answer
                    if _CORRECTION_PATTERNS.search(user_message):
                        asyncio.create_task(
                            echo_flag_wrong_async(username, user_message)
                        )
                except Exception:
                    pass
            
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
            elif msg_type == "command_result":
                # PC controller finished executing a command.
                # Forward the result to the user's paired web session.
                cmd        = data.get("cmd", "")
                status     = data.get("status", "ok")
                result_txt = data.get("result", "")

                user_sessions = device_registry.get_sessions_for_user(username)
                web_session   = next(
                    (s for s in user_sessions if s["device_type"] == "web"), None
                )
                target_ws = _connections.get(web_session["session_id"]) if web_session else None

                if target_ws:
                    from starlette.websockets import WebSocketState
                    if target_ws.client_state == WebSocketState.CONNECTED:
                        # Screenshot
                        if cmd == "screenshot" and data.get("image_b64"):
                            await target_ws.send_text(json.dumps({
                                "type":  "screenshot",
                                "data":  data["image_b64"],
                                "label": f"Screenshot from {username}'s PC",
                            }))
                        # System info
                        elif cmd == "sysinfo" and data.get("data"):
                            from tools.pc_tools import format_sysinfo
                            text = format_sysinfo(data["data"])
                            await target_ws.send_text(json.dumps({
                                "type":    "sysinfo",
                                "content": text,
                                "data":    data["data"],
                            }))
                        # Processes
                        elif cmd == "processes" and data.get("data"):
                            lines = [
                                f"{p.get('name','?'):30s}  CPU:{p.get('cpu',0):.1f}%"
                                f"  MEM:{p.get('mem',0):.1f}%"
                                for p in data["data"]
                            ]
                            await target_ws.send_text(json.dumps({
                                "type":    "processes",
                                "content": "\n".join(lines),
                            }))
                        # Code result
                        elif cmd == "run_code" and data.get("output"):
                            await target_ws.send_text(json.dumps({
                                "type":      "code_result",
                                "output":    data["output"],
                                "exit_code": 0,
                            }))
                        # Clipboard read
                        elif cmd == "clipboard_read" and data.get("text") is not None:
                            await target_ws.send_text(json.dumps({
                                "type":    "clipboard",
                                "content": data["text"],
                            }))
                        # Generic / everything else
                        elif result_txt:
                            await target_ws.send_text(json.dumps({
                                "type":    "pc_result",
                                "content": result_txt,
                            }))
                    print(f"[WS-Relay] Forwarded '{cmd}' result → {username}'s web session")
                else:
                    print(f"[WS-Relay] No web session found for {username} — dropping '{cmd}' result")


    except WebSocketDisconnect:
        mark_user_inactive(username)
        android_sessions.pop(session_id, None)
        relay.unregister(session_id)
        device_registry.unregister(session_id)
        _connections.pop(session_id, None)
        from eval_logger import close_eval_session
        close_eval_session(session_id)
        print(f"[WS] Disconnected: {session_id}")
    except Exception as e:
        mark_user_inactive(username)
        android_sessions.pop(session_id, None)
        relay.unregister(session_id)
        device_registry.unregister(session_id)
        _connections.pop(session_id, None)
        from eval_logger import close_eval_session
        close_eval_session(session_id)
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

    try:
        import json as _j
        _auth = _j.load(open("auth.json"))
        print("\n[Roles] auth.json loaded:")
        for _u, _e in _auth.items():
            _r = _e.get("role", "legacy") if isinstance(_e, dict) else "legacy"
            print(f"  {_u}: role={_r}")
    except Exception as _e:
        print(f"[Roles] auth.json check failed: {_e}")

    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        log_level="info"
    )