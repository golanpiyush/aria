"""
soniya_controller.py — Soniya's PC Controller
==============================================
Piyush's PC is controlled because the ARIA server runs ON his PC.
Soniya's PC has no server on it — so ARIA can't reach it directly.

This is a lightweight Python script Soniya runs on her own PC.
It connects to the ARIA server as a "pc_controller" WebSocket client,
listens for commands, and executes them locally on her machine.

HOW IT WORKS:
  1. Soniya runs this script on her PC (python soniya_controller.py)
  2. It connects to the ARIA server via WebSocket as device_type=pc_controller
  3. The server registers it in DeviceRegistry under username=soniya
  4. When ARIA sends Soniya a PC command, server relays it here
  5. This script executes it on Soniya's PC and sends back confirmation

SETUP (Soniya's PC):
  pip install websockets
  python soniya_controller.py

  Optional: add to Windows startup so it auto-connects on boot.

CONFIG:
  Edit ARIA_SERVER and SONIYA_PASSWORD below, or set env vars:
    ARIA_SERVER=ws://192.168.1.8:8000
    SONIYA_PASSWORD=nangupangu76!
"""

import asyncio
import json
import os
import platform
import subprocess
import sys
import webbrowser
import base64
from datetime import datetime

import websockets

# ─── Config ───────────────────────────────────────────────────────────────────

ARIA_SERVER      = os.environ.get("ARIA_SERVER",      "ws://192.168.1.8:8000")
SONIYA_USERNAME  = os.environ.get("SONIYA_USERNAME",  "soniya")
SONIYA_PASSWORD  = os.environ.get("SONIYA_PASSWORD",  "nangupangu76!")
RECONNECT_DELAY  = 5   # seconds between reconnect attempts

WS_URL = (
    f"{ARIA_SERVER}/ws/soniya_pc_{SONIYA_USERNAME}"
    f"?token={base64.b64encode(f'{SONIYA_USERNAME}:{SONIYA_PASSWORD}'.encode()).decode()}"
    f"&device_type=pc_controller"
)

SYSTEM = platform.system()

# ─── Chrome Launcher ──────────────────────────────────────────────────────────

def _open_in_chrome(url: str):
    """
    Open a URL in Chrome. Falls back to default browser if Chrome not found.
    """
    chrome_paths_windows = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    chrome_paths_linux = [
        "google-chrome",
        "google-chrome-stable",
        "chromium-browser",
        "chromium",
    ]
    chrome_paths_mac = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]

    try:
        if SYSTEM == "Windows":
            for path in chrome_paths_windows:
                if os.path.exists(path):
                    subprocess.Popen([path, url])
                    print(f"[Music] Opened Chrome: {path}")
                    return
            # Chrome not found — fall back to default browser
            print("[Music] Chrome not found, using default browser")
            os.startfile(url)

        elif SYSTEM == "Darwin":
            chrome = chrome_paths_mac[0]
            if os.path.exists(chrome):
                subprocess.Popen([chrome, url])
                print(f"[Music] Opened Chrome (Mac)")
            else:
                print("[Music] Chrome not found on Mac, using default browser")
                subprocess.Popen(["open", url])

        else:  # Linux
            for binary in chrome_paths_linux:
                try:
                    subprocess.Popen([binary, url])
                    print(f"[Music] Opened Chrome: {binary}")
                    return
                except FileNotFoundError:
                    continue
            # None found — fall back
            print("[Music] Chrome not found on Linux, using default browser")
            subprocess.Popen(["xdg-open", url])

    except Exception as e:
        print(f"[Music] Browser open failed: {e}, trying webbrowser module")
        webbrowser.open(url)


# ─── PC Command Executor ──────────────────────────────────────────────────────

def execute_command(cmd: str, params: dict) -> dict:
    """Execute a PC command on Soniya's machine. Returns result dict."""
    try:

        # ── System commands ────────────────────────────────────────────────
        if cmd == "lock":
            if SYSTEM == "Windows":
                subprocess.Popen(["rundll32.exe", "user32.dll,LockWorkStation"])
            elif SYSTEM == "Darwin":
                subprocess.Popen(["osascript", "-e",
                    'tell application "System Events" to keystroke "q" '
                    'using {control down, command down}'])
            else:
                subprocess.Popen(["xdg-screensaver", "lock"])
            return {"status": "ok", "result": "PC locked"}

        elif cmd == "sleep":
            if SYSTEM == "Windows":
                subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0", "1", "0"])
            elif SYSTEM == "Darwin":
                subprocess.Popen(["pmset", "sleepnow"])
            else:
                subprocess.Popen(["systemctl", "suspend"])
            return {"status": "ok", "result": "PC sleeping"}

        elif cmd == "shutdown":
            delay = int(params.get("delay", 0))
            if SYSTEM == "Windows":
                subprocess.Popen(["shutdown", "/s", "/t", str(delay)])
            elif SYSTEM == "Darwin":
                subprocess.Popen(["shutdown", "-h", f"+{delay // 60}"])
            else:
                subprocess.Popen(["shutdown", "-h", f"+{delay // 60}"])
            return {"status": "ok", "result": f"Shutting down in {delay}s"}

        elif cmd == "restart":
            delay = int(params.get("delay", 0))
            if SYSTEM == "Windows":
                subprocess.Popen(["shutdown", "/r", "/t", str(delay)])
            elif SYSTEM == "Darwin":
                subprocess.Popen(["shutdown", "-r", "now"])
            else:
                subprocess.Popen(["shutdown", "-r", "now"])
            return {"status": "ok", "result": f"Restarting in {delay}s"}

        elif cmd == "cancel":
            if SYSTEM == "Windows":
                subprocess.Popen(["shutdown", "/a"])
            else:
                subprocess.Popen(["shutdown", "-c"])
            return {"status": "ok", "result": "Shutdown cancelled"}

        # ── Open PC app ────────────────────────────────────────────────────
        elif cmd == "open_pc_app":
            name = params.get("name", "").lower()
            APP_MAP = {
                "chrome":      "chrome",
                "firefox":     "firefox",
                "notepad":     "notepad",
                "calculator":  "calc",
                "vscode":      "code",
                "spotify":     "spotify",
                "discord":     "discord",
                "vlc":         "vlc",
                "steam":       "steam",
                "terminal":    "cmd" if SYSTEM == "Windows" else "gnome-terminal",
                "cmd":         "cmd",
                "explorer":    "explorer",
                "word":        "winword",
                "excel":       "excel",
                "powerpoint":  "powerpnt",
                "settings":    "ms-settings:",
                "paint":       "mspaint",
            }
            app = APP_MAP.get(name, name)
            if SYSTEM == "Windows":
                if ":" in app:
                    os.startfile(app)
                else:
                    subprocess.Popen([app])
            else:
                subprocess.Popen([app])
            return {"status": "ok", "result": f"Opened {name}"}

        # ── Screenshot ─────────────────────────────────────────────────────
        elif cmd == "screenshot":
            import tempfile
            try:
                import pyautogui
                path = os.path.join(tempfile.gettempdir(), "aria_screenshot.png")
                pyautogui.screenshot(path)
                with open(path, "rb") as f:
                    data = base64.b64encode(f.read()).decode()
                return {"status": "ok", "result": "screenshot_taken", "image_b64": data}
            except ImportError:
                return {"status": "error", "result": "pyautogui not installed — run: pip install pyautogui"}

        # ── System info ────────────────────────────────────────────────────
        elif cmd == "sysinfo":
            try:
                import psutil
                cpu  = psutil.cpu_percent(interval=0.5)
                ram  = psutil.virtual_memory()
                disk = psutil.disk_usage("/")
                return {
                    "status": "ok",
                    "result": "sysinfo",
                    "data": {
                        "cpu_percent":   cpu,
                        "ram_used_gb":   round(ram.used / 1e9, 1),
                        "ram_total_gb":  round(ram.total / 1e9, 1),
                        "ram_percent":   ram.percent,
                        "disk_used_gb":  round(disk.used / 1e9, 1),
                        "disk_total_gb": round(disk.total / 1e9, 1),
                        "disk_percent":  disk.percent,
                    }
                }
            except ImportError:
                return {"status": "error", "result": "psutil not installed — run: pip install psutil"}

        # ── Processes ──────────────────────────────────────────────────────
        elif cmd == "processes":
            try:
                import psutil
                top_n = int(params.get("top", 10))
                procs = sorted(
                    psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]),
                    key=lambda p: p.info["cpu_percent"] or 0,
                    reverse=True
                )[:top_n]
                return {
                    "status": "ok",
                    "result": "processes",
                    "data": [
                        {"pid": p.info["pid"], "name": p.info["name"],
                         "cpu": round(p.info["cpu_percent"] or 0, 1),
                         "mem": round(p.info["memory_percent"] or 0, 1)}
                        for p in procs
                    ]
                }
            except ImportError:
                return {"status": "error", "result": "psutil not installed"}

        # ── Kill process ───────────────────────────────────────────────────
        elif cmd == "kill_process":
            try:
                import psutil
                target = params.get("target", "").lower()
                killed = []
                for proc in psutil.process_iter(["pid", "name"]):
                    if target in (proc.info["name"] or "").lower():
                        proc.kill()
                        killed.append(proc.info["name"])
                if killed:
                    return {"status": "ok", "result": f"Killed: {', '.join(killed)}"}
                return {"status": "error", "result": f"No process matching '{target}'"}
            except ImportError:
                return {"status": "error", "result": "psutil not installed"}

        # ── Clipboard read ─────────────────────────────────────────────────
        elif cmd == "clipboard_read":
            try:
                import pyperclip
                text = pyperclip.paste()
                return {"status": "ok", "result": "clipboard_read", "text": text}
            except ImportError:
                return {"status": "error", "result": "pyperclip not installed — run: pip install pyperclip"}

        # ── Clipboard write ────────────────────────────────────────────────
        elif cmd == "clipboard_write":
            try:
                import pyperclip
                text = params.get("text", "")
                pyperclip.copy(text)
                return {"status": "ok", "result": f"Clipboard set to: {text[:40]}"}
            except ImportError:
                return {"status": "error", "result": "pyperclip not installed"}

        # ── Play music — open Chrome with YouTube Music ────────────────────
        elif cmd == "play_music":
            query = params.get("query", "").strip()
            if not query:
                return {"status": "error", "result": "No query provided"}
            import subprocess as _sp
            import sys as _sys
            import threading as _threading

            def _play_async():
                try:
                    from ytmusicapi import YTMusic
                    yt = YTMusic()
                    results = yt.search(query, filter="songs", limit=1)
                    video_id = results[0]["videoId"] if results else None
                    source = "ytmusicapi"

                    if not video_id:
                        r = _sp.run(
                            [_sys.executable, "-m", "yt_dlp",
                            "--no-playlist", "--get-id", "--no-warnings", "--quiet",
                            "--no-check-certificates", f"ytmsearch1:{query}"],
                            capture_output=True, text=True, timeout=30
                        )
                        vid = r.stdout.strip().split("\n")[0].strip()
                        video_id = vid if len(vid) == 11 else None
                        source = "yt-dlp ytmsearch"

                    if not video_id:
                        r = _sp.run(
                            [_sys.executable, "-m", "yt_dlp",
                            "--no-playlist", "--get-id", "--no-warnings", "--quiet",
                            "--no-check-certificates", f"ytsearch1:{query} official audio"],
                            capture_output=True, text=True, timeout=30
                        )
                        vid = r.stdout.strip().split("\n")[0].strip()
                        video_id = vid if len(vid) == 11 else None
                        source = "yt-dlp ytsearch"

                    if not video_id:
                        print(f"[Music] No ID found for '{query}'")
                        return

                    import webbrowser as _wb
                    url = f"https://music.youtube.com/watch?v={video_id}&autoplay=1"
                    _wb.open(url)
                    print(f"[Music] ✓ Opened via {source} | ID: {video_id}")

                except Exception as e:
                    print(f"[Music] Failed: {e}")

            _threading.Thread(target=_play_async, daemon=True).start()
            return {"status": "ok", "result": f"Playing '{query}'"}

        # ── Stop music ─────────────────────────────────────────────────────
        elif cmd == "stop_music":
            try:
                import subprocess as _sp
                _sp.run(["taskkill", "/f", "/im", "ffplay.exe"], capture_output=True)
                print("[Music] ✓ Stopped")
            except Exception as e:
                print(f"[Music] stop failed: {e}")
            return {"status": "ok", "result": "Music stopped"}

        # ── Play YouTube video ─────────────────────────────────────────────
        elif cmd == "play_youtube":
            query = params.get("query", "").strip()
            if not query:
                return {"status": "error", "result": "No query provided"}
            try:
                import subprocess as _sp
                import sys as _sys
                result = _sp.run(
                    [_sys.executable, "-m", "yt_dlp",
                    "--no-playlist", "--get-id", "--no-warnings", "--quiet",
                    "--no-check-certificates",
                    f"ytsearch1:{query}"],
                    capture_output=True, text=True, timeout=30
                )
                video_id = result.stdout.strip().split("\n")[0].strip()
                if video_id and len(video_id) == 11:
                    url = f"https://www.youtube.com/watch?v={video_id}&autoplay=1"
                    print(f"[Music] Found ID: {video_id} → {url}")
                else:
                    raise ValueError(f"Bad ID: '{video_id}'")
            except Exception as e:
                print(f"[Music] yt-dlp failed: {e}, falling back to search")
                encoded = query.replace(" ", "+")
                url = f"https://www.youtube.com/results?search_query={encoded}"
            _open_in_chrome(url)
            return {"status": "ok", "result": f"Playing '{query}' on YouTube"}

        # ── Run code ───────────────────────────────────────────────────────
        elif cmd == "run_code":
            import tempfile
            code = params.get("code", "")
            with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
                f.write(code)
                tmp = f.name
            result = subprocess.run(
                [sys.executable, tmp],
                capture_output=True, text=True, timeout=10
            )
            os.unlink(tmp)
            output = result.stdout.strip() or result.stderr.strip() or "(no output)"
            return {"status": "ok", "result": "code_run", "output": output[:500]}

        else:
            return {"status": "error", "result": f"Unknown command: {cmd}"}

    except Exception as e:
        return {"status": "error", "result": str(e)}


# ─── WebSocket Client Loop ────────────────────────────────────────────────────

async def run():
    print(f"\n[SoniyaController] Starting — connecting to {ARIA_SERVER}")
    print(f"[SoniyaController] User: {SONIYA_USERNAME}")
    print(f"[SoniyaController] Press Ctrl+C to stop\n")

    while True:
        try:
            async with websockets.connect(
                WS_URL,
                ping_interval=20,
                ping_timeout=10,
                close_timeout=5,
            ) as ws:
                print(f"[SoniyaController] ✓ Connected to ARIA server")

                # Announce ourselves
                await ws.send(json.dumps({
                    "type":        "hello",
                    "device_type": "pc_controller",
                    "username":    SONIYA_USERNAME,
                    "platform":    SYSTEM,
                    "timestamp":   datetime.now().isoformat(),
                }))

                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        continue

                    msg_type = msg.get("type", "")

                    # ── PC / tool command received ─────────────────────────
                    if msg_type in ("pc_command", "tool_action", "command"):
                        # Normalise across all three message shapes
                        if msg_type == "tool_action":
                            action_data = msg.get("action", {})
                            action = action_data.get("cmd", "")
                            params = {k: v for k, v in action_data.items() if k != "cmd"}
                        else:
                            action = msg.get("action") or msg.get("cmd", "")
                            params = msg.get("params") or {}

                        print(f"[SoniyaController] ← {action} {params}")
                        result = execute_command(action, params)
                        print(f"[SoniyaController] → {result['result']}")

                        # Send result back to server
                        await ws.send(json.dumps({
                            "type":      "command_result",
                            "cmd":       action,
                            "result":    result["result"],
                            "status":    result["status"],
                            "data":      result.get("data"),
                            "image_b64": result.get("image_b64"),
                            "output":    result.get("output"),
                            "text":      result.get("text"),
                        }))

                    # ── Heartbeat ──────────────────────────────────────────
                    elif msg_type == "ping":
                        await ws.send(json.dumps({"type": "pong"}))

        except websockets.exceptions.ConnectionClosedOK:
            print("[SoniyaController] Connection closed cleanly. Reconnecting...")
        except websockets.exceptions.ConnectionClosedError as e:
            print(f"[SoniyaController] Connection error: {e}. Reconnecting in {RECONNECT_DELAY}s...")
        except OSError as e:
            print(f"[SoniyaController] Cannot reach server: {e}. Retrying in {RECONNECT_DELAY}s...")
        except Exception as e:
            print(f"[SoniyaController] Unexpected error: {e}. Retrying in {RECONNECT_DELAY}s...")

        await asyncio.sleep(RECONNECT_DELAY)


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        print("\n[SoniyaController] Stopped.")