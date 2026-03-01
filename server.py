"""
ARIA WebSocket Server — Cross-Client Relay Patch
================================================
Drop-in replacement / extension for your existing server.py

NEW CAPABILITIES:
  • Web browser  → phone commands  → relayed to paired Android app
  • Android app  → PC commands     → executed on the PC running this server
  • Both clients stay in sync via pair_code / session linking

HOW PAIRING WORKS:
  1. Android app connects via WS and calls POST /pair  {android_session, pair_code}
  2. Web browser includes ?pair=XXXX in its WS URL  OR  sends {type:"pair", code:"XXXX"}
  3. Server links both sessions — commands now flow both ways

USAGE:
  Replace your existing server.py WebSocket handler with this file,
  OR import and call  register_routes(app, manager)  at the bottom of server.py.
"""

import asyncio
import json
import os
import subprocess
import platform
import time
from typing import Optional
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
from fastapi.responses import JSONResponse

# ─── Pair Registry ────────────────────────────────────────────────────────────
# pair_code → { "android": ws_session_id, "web": ws_session_id }
_pairs: dict[str, dict] = {}

# session_id → WebSocket (live connections)
_connections: dict[str, WebSocket] = {}

# session_id → client type ("android" | "web" | "unknown")
_client_types: dict[str, str] = {}

# session_id → pair_code (reverse lookup)
_session_to_pair: dict[str, str] = {}


def _find_pair_code_for_session(session_id: str) -> Optional[str]:
    return _session_to_pair.get(session_id)


def _get_paired_session(session_id: str, want_type: str) -> Optional[str]:
    """Given a session, find its paired partner of want_type."""
    code = _session_to_pair.get(session_id)
    if not code or code not in _pairs:
        return None
    return _pairs[code].get(want_type)


# ─── PC Control (Android → PC) ───────────────────────────────────────────────

def _execute_pc_command(cmd: str, delay: int = 0) -> str:
    """Execute a PC system command. Returns status string."""
    system = platform.system()
    try:
        if cmd == "lock":
            if system == "Windows":
                subprocess.Popen(["rundll32.exe", "user32.dll,LockWorkStation"])
            elif system == "Darwin":
                subprocess.Popen(["osascript", "-e",
                                  'tell application "System Events" to keystroke "q" using {control down, command down}'])
            else:  # Linux
                subprocess.Popen(["xdg-screensaver", "lock"])
            return "PC locked"

        elif cmd == "sleep":
            if system == "Windows":
                subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0", "1", "0"])
            elif system == "Darwin":
                subprocess.Popen(["pmset", "sleepnow"])
            else:
                subprocess.Popen(["systemctl", "suspend"])
            return "PC sleeping"

        elif cmd == "shutdown":
            if delay > 0:
                if system == "Windows":
                    subprocess.Popen(["shutdown", "/s", f"/t {delay}"])
                elif system == "Darwin":
                    subprocess.Popen(["shutdown", "-h", f"+{delay//60}"])
                else:
                    subprocess.Popen(["shutdown", "-h", f"+{delay//60}"])
            else:
                if system == "Windows":
                    subprocess.Popen(["shutdown", "/s", "/t", "0"])
                elif system == "Darwin":
                    subprocess.Popen(["shutdown", "-h", "now"])
                else:
                    subprocess.Popen(["shutdown", "-h", "now"])
            return f"PC shutting down{' in ' + str(delay) + 's' if delay else ''}"

        elif cmd == "restart":
            if system == "Windows":
                subprocess.Popen(["shutdown", "/r", "/t", str(delay or 0)])
            elif system == "Darwin":
                subprocess.Popen(["shutdown", "-r", "now"])
            else:
                subprocess.Popen(["shutdown", "-r", "now"])
            return f"PC restarting{' in ' + str(delay) + 's' if delay else ''}"

        elif cmd == "cancel":
            if system == "Windows":
                subprocess.Popen(["shutdown", "/a"])
            else:
                subprocess.Popen(["shutdown", "-c"])
            return "Shutdown cancelled"

        else:
            return f"Unknown PC command: {cmd}"

    except Exception as e:
        return f"PC command failed: {e}"


# ─── Phone Command Relay (Web → Android) ─────────────────────────────────────

PHONE_COMMANDS = {
    # What ARIA says in ACTION tag → what we relay to Android
    "open_app":    "open_app",
    "make_call":   "make_call",
    "send_sms":    "send_sms",
    "set_alarm":   "set_alarm",
    "get_battery": "get_battery",
    "get_messages":"get_messages",
    "get_contacts":"get_contacts",
}


async def _relay_to_android(web_session_id: str, action: str, params: dict) -> bool:
    """Relay a phone command from web session to paired Android session."""
    android_session = _get_paired_session(web_session_id, "android")
    if not android_session:
        return False
    ws = _connections.get(android_session)
    if not ws:
        return False
    try:
        await ws.send_text(json.dumps({
            "type":   "command",
            "action": action,
            "params": params,
            "from":   "web"
        }))
        return True
    except Exception as e:
        print(f"[Relay] Web→Android relay failed: {e}")
        return False


async def _relay_to_web(android_session_id: str, message: str) -> bool:
    """Relay a confirmation/result from Android back to paired web session."""
    web_session = _get_paired_session(android_session_id, "web")
    if not web_session:
        return False
    ws = _connections.get(web_session)
    if not ws:
        return False
    try:
        await ws.send_text(json.dumps({
            "type":    "phone_result",
            "message": message,
            "from":    "android"
        }))
        return True
    except Exception as e:
        print(f"[Relay] Android→Web relay failed: {e}")
        return False


# ─── Action Tag Parser ────────────────────────────────────────────────────────

def _parse_action_tag(text: str) -> Optional[dict]:
    """Extract [ACTION:{...}] tag from ARIA response."""
    import re
    match = re.search(r'\[ACTION:(\{.*?\})\]', text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except Exception:
            pass
    return None


def _strip_action_tag(text: str) -> str:
    """Remove [ACTION:{...}] from visible response."""
    import re
    return re.sub(r'\[ACTION:\{.*?\}\]\s*', '', text, flags=re.DOTALL).strip()


# ─── Phone Intent Parser (from ARIA response for web clients) ─────────────────

def _parse_phone_intent(text: str) -> Optional[dict]:
    """
    Detect phone action intents in ARIA's response for web clients.
    ARIA uses [ACTION:{...}] for PC. For phone, we look for [PHONE:{...}].
    Extend ARIA's prompt to emit these tags.
    """
    import re
    match = re.search(r'\[PHONE:(\{.*?\})\]', text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except Exception:
            pass
    return None


def _strip_phone_tag(text: str) -> str:
    import re
    return re.sub(r'\[PHONE:\{.*?\}\]\s*', '', text, flags=re.DOTALL).strip()


# ─── Connection Manager ───────────────────────────────────────────────────────

class RelayManager:
    """
    Manages WebSocket connections and cross-client relaying.
    Integrate this into your existing ConnectionManager.
    """

    def register(self, session_id: str, ws: WebSocket, client_type: str = "unknown"):
        _connections[session_id] = ws
        _client_types[session_id] = client_type
        print(f"[Relay] Registered {client_type} session: {session_id}")

    def unregister(self, session_id: str):
        _connections.pop(session_id, None)
        _client_types.pop(session_id, None)
        # Clean up pair entry
        code = _session_to_pair.pop(session_id, None)
        if code and code in _pairs:
            pair = _pairs[code]
            for k, v in list(pair.items()):
                if v == session_id:
                    del pair[k]
            if not pair:
                del _pairs[code]
        print(f"[Relay] Unregistered session: {session_id}")

    def pair(self, android_session: str, pair_code: str):
        """Register Android session with a pair code."""
        _pairs.setdefault(pair_code, {})["android"] = android_session
        _session_to_pair[android_session] = pair_code
        # If web already waiting
        if "web" in _pairs.get(pair_code, {}):
            web_sid = _pairs[pair_code]["web"]
            _session_to_pair[web_sid] = pair_code
            print(f"[Relay] Pair COMPLETE: {pair_code} ↔ android={android_session} web={web_sid}")
        else:
            print(f"[Relay] Android paired, waiting for web: {pair_code}")

    def pair_web(self, web_session: str, pair_code: str):
        """Link web session to an existing pair code."""
        _pairs.setdefault(pair_code, {})["web"] = web_session
        _session_to_pair[web_session] = pair_code
        if "android" in _pairs.get(pair_code, {}):
            android_sid = _pairs[pair_code]["android"]
            print(f"[Relay] Pair COMPLETE: {pair_code} ↔ android={android_sid} web={web_session}")
        else:
            print(f"[Relay] Web paired, waiting for Android: {pair_code}")

    def get_client_type(self, session_id: str) -> str:
        return _client_types.get(session_id, "unknown")

    def is_paired(self, session_id: str) -> bool:
        code = _session_to_pair.get(session_id)
        if not code:
            return False
        pair = _pairs.get(code, {})
        return "android" in pair and "web" in pair

    async def handle_aria_response(self, session_id: str, aria_text: str, send_fn) -> str:
        """
        Process ARIA's raw response:
        - PC commands ([ACTION:{...}]) → execute locally if web session, relay if Android
        - Phone commands ([PHONE:{...}]) → relay to Android if web session
        Returns cleaned text to send to client.
        """
        client_type = self.get_client_type(session_id)
        clean = aria_text

        # ── PC Action Tag ──
        pc_action = _parse_action_tag(clean)
        if pc_action:
            clean = _strip_action_tag(clean)
            cmd   = pc_action.get("cmd", "")
            delay = pc_action.get("delay", 0)

            if client_type == "web":
                # Web browser controls PC directly (server is on the same PC)
                result = _execute_pc_command(cmd, delay)
                print(f"[Relay] PC command from web: {cmd} → {result}")

            elif client_type == "android":
                # Android wants to control PC — relay ACTION to web/PC
                web_session = _get_paired_session(session_id, "web")
                if web_session:
                    ws = _connections.get(web_session)
                    if ws:
                        try:
                            await ws.send_text(json.dumps({
                                "type":   "pc_command",
                                "cmd":    cmd,
                                "delay":  delay,
                                "from":   "android"
                            }))
                            print(f"[Relay] PC command relayed Android→Web: {cmd}")
                        except Exception as e:
                            print(f"[Relay] PC relay failed: {e}")
                else:
                    # No web paired — execute locally (server IS the PC)
                    result = _execute_pc_command(cmd, delay)
                    print(f"[Relay] PC command executed locally: {cmd} → {result}")

        # ── Phone Tag ──
        phone_action = _parse_phone_intent(clean)
        if phone_action:
            clean = _strip_phone_tag(clean)
            action = phone_action.get("action", "")
            params = phone_action.get("params", {})

            if client_type == "web":
                # Web → relay to Android
                relayed = await _relay_to_android(session_id, action, params)
                if not relayed:
                    # Inject a note into the stream
                    await send_fn(json.dumps({
                        "type":    "system",
                        "message": "⚠ No Android device paired. Open ARIA on your phone and connect."
                    }))
                else:
                    print(f"[Relay] Phone command relayed Web→Android: {action}")

        return clean

    async def handle_android_context(self, android_session_id: str, context_msg: str):
        """
        When Android sends a context/confirmation (e.g. battery result, app opened),
        relay it to the paired web session so ARIA can respond there too.
        """
        await _relay_to_web(android_session_id, context_msg)

    def get_pair_status(self, session_id: str) -> dict:
        code = _session_to_pair.get(session_id)
        if not code:
            return {"paired": False}
        pair = _pairs.get(code, {})
        return {
            "paired":          "android" in pair and "web" in pair,
            "pair_code":       code,
            "android_present": "android" in pair,
            "web_present":     "web" in pair,
        }


# ─── FastAPI Routes to add to your existing app ──────────────────────────────

relay = RelayManager()


def register_routes(app: FastAPI):
    """
    Call this in your server.py:
        from server_patch import register_routes, relay
        register_routes(app)
    Then in your WS handler, call relay.register() / relay.handle_aria_response()
    """

    @app.post("/pair")
    async def pair_android(request: Request):
        """Android app calls this on connect to register its pair code."""
        body = await request.json()
        android_session = body.get("android_session", "")
        pair_code       = body.get("pair_code", "")
        if not android_session or not pair_code:
            return JSONResponse({"error": "missing fields"}, status_code=400)
        relay.pair(android_session, pair_code)
        return JSONResponse({"status": "ok", "pair_code": pair_code})

    @app.post("/pair/web")
    async def pair_web(request: Request):
        """Web client calls this to link to an Android pair code."""
        body = await request.json()
        web_session = body.get("web_session", "")
        pair_code   = body.get("pair_code", "")
        if not web_session or not pair_code:
            return JSONResponse({"error": "missing fields"}, status_code=400)
        relay.pair_web(web_session, pair_code)
        status = relay.get_pair_status(web_session)
        return JSONResponse({"status": "ok", **status})

    @app.get("/pair/status/{session_id}")
    async def pair_status(session_id: str):
        return JSONResponse(relay.get_pair_status(session_id))

    @app.post("/relay/pc")
    async def relay_pc_from_android(request: Request):
        """
        Android app can POST here to execute a PC command directly
        (alternative to WS relay — simpler for fire-and-forget commands).
        """
        body    = await request.json()
        cmd     = body.get("cmd", "")
        delay   = body.get("delay", 0)
        session = body.get("session_id", "")
        if not cmd:
            return JSONResponse({"error": "no cmd"}, status_code=400)
        result = _execute_pc_command(cmd, delay)
        print(f"[Relay] Direct PC command from Android [{session}]: {cmd} → {result}")
        return JSONResponse({"status": "ok", "result": result})

    print("[Relay] Routes registered: /pair, /pair/web, /pair/status, /relay/pc")