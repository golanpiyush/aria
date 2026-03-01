"""
ARIA CLI — Terminal client
Connects to ARIA server over WebSocket
Works from any device on the LAN via: python aria_cli.py --host 192.168.x.x
"""

import asyncio
import json
import sys
import argparse
import base64
import os
import tempfile
import subprocess
import platform
import websockets
from datetime import datetime

# Try rich for pretty terminal output
try:
    from rich.console import Console
    from rich.text import Text
    from rich.panel import Panel
    from rich.live import Live
    RICH = True
    console = Console()
except ImportError:
    RICH = False
    print("[WARNING] Install 'rich' for better UI: pip install rich")


# ── Config ────────────────────────────────────────────────────────────────────
DEFAULT_HOST = "localhost"
DEFAULT_PORT = 8000
SESSION_ID = f"cli_{os.getpid()}"


# ── Colors (fallback without rich) ───────────────────────────────────────────
RESET  = "\033[0m"
PURPLE = "\033[35m"
CYAN   = "\033[36m"
GREEN  = "\033[32m"
YELLOW = "\033[33m"
RED    = "\033[31m"
GRAY   = "\033[90m"
BOLD   = "\033[1m"


def cprint(text, color="", end="\n"):
    print(f"{color}{text}{RESET}", end=end, flush=True)


def print_banner():
    banner = f"""
{PURPLE}{BOLD}
  ░█████╗░██████╗░██╗░█████╗░
  ██╔══██╗██╔══██╗██║██╔══██╗
  ███████║██████╔╝██║███████║
  ██╔══██║██╔══██╗██║██╔══██║
  ██║░░██║██║░░██║██║██║░░██║
{RESET}{GRAY}  Adaptive Reasoning Intelligence Assistant
  Terminal Client v1.0
{RESET}"""
    print(banner)


def play_audio_file(audio_b64: str):
    """Play base64 audio using system player."""
    try:
        audio_bytes = base64.b64decode(audio_b64)
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            f.write(audio_bytes)
            tmp_path = f.name

        system = platform.system()
        if system == "Windows":
            os.startfile(tmp_path)
        elif system == "Darwin":
            subprocess.Popen(["afplay", tmp_path])
        else:
            subprocess.Popen(["mpg123", "-q", tmp_path])

    except Exception as e:
        cprint(f"[Audio error: {e}]", GRAY)


# ── Main CLI Loop ─────────────────────────────────────────────────────────────
async def run_cli(host: str, port: int, tts: bool):
    ws_url = f"ws://{host}:{port}/ws/{SESSION_ID}"
    print_banner()
    cprint(f"  Connecting to ARIA at {ws_url}...", GRAY)

    try:
        async with websockets.connect(ws_url, ping_interval=20) as ws:
            cprint(f"  {GREEN}✓ Connected{RESET}  |  Session: {SESSION_ID}", GRAY)
            cprint(f"  Type your message and press Enter. 'quit' to exit.\n", GRAY)
            cprint("─" * 55, GRAY)

            async def receiver():
                """Handle incoming messages from ARIA."""
                full_response = ""
                in_response = False

                async for raw in ws:
                    data = json.loads(raw)
                    msg_type = data.get("type")

                    if msg_type == "start":
                        in_response = True
                        full_response = ""
                        ts = datetime.now().strftime("%H:%M:%S")
                        print(f"\n{GREEN}ARIA{RESET} {GRAY}[{ts}]{RESET}  ", end="", flush=True)

                    elif msg_type == "token":
                        token = data.get("content", "")
                        print(f"{CYAN}{token}{RESET}", end="", flush=True)
                        full_response += token

                    elif msg_type == "audio":
                        if tts:
                            play_audio_file(data["data"])

                    elif msg_type == "transcript":
                        transcript = data.get("text", "")
                        cprint(f"\n{YELLOW}🎤 You said:{RESET} {transcript}")

                    elif msg_type == "done":
                        print()  # newline after response
                        cprint("─" * 55, GRAY)
                        in_response = False
                        full_response = ""

                    elif msg_type == "error":
                        cprint(f"\n{RED}✗ Error: {data.get('message')}{RESET}")

            # Start receiver in background
            recv_task = asyncio.create_task(receiver())

            # Sender loop
            while True:
                try:
                    ts = datetime.now().strftime("%H:%M:%S")
                    user_input = await asyncio.get_event_loop().run_in_executor(
                        None, lambda: input(f"\n{PURPLE}YOU{RESET} {GRAY}[{ts}]{RESET}  ")
                    )

                    user_input = user_input.strip()
                    if not user_input:
                        continue

                    if user_input.lower() in ["quit", "exit", "q"]:
                        cprint("\n  Goodbye.", GRAY)
                        recv_task.cancel()
                        break

                    if user_input.lower() == "/memory":
                        await ws.send(json.dumps({"type": "ping"}))
                        # Fetch stats via HTTP
                        import httpx
                        async with httpx.AsyncClient() as client:
                            r = await client.get(f"http://{host}:{port}/memory/stats")
                            stats = r.json()
                            cprint(f"\n{GRAY}── Memory: {stats['total_conversations']} conversations, {stats['total_facts']} facts ──{RESET}")
                        continue

                    if user_input.lower() == "/clear":
                        import httpx
                        async with httpx.AsyncClient() as client:
                            await client.get(f"http://{host}:{port}/session/clear/{SESSION_ID}")
                        cprint(f"{GRAY}── Session cleared ──{RESET}")
                        continue

                    if user_input.lower() == "/help":
                        cprint(f"""
{GRAY}── Commands ──────────────────
  /memory  — show memory stats
  /clear   — clear this session
  /help    — show this help
  quit     — exit
──────────────────────────────{RESET}""")
                        continue

                    await ws.send(json.dumps({
                        "type": "chat",
                        "message": user_input,
                        "tts": tts
                    }))

                except (EOFError, KeyboardInterrupt):
                    cprint("\n  Interrupted.", GRAY)
                    recv_task.cancel()
                    break

    except ConnectionRefusedError:
        cprint(f"\n{RED}✗ Cannot connect to ARIA at {host}:{port}{RESET}", "")
        cprint(f"  Make sure the server is running:  python server/main.py", GRAY)
        sys.exit(1)
    except Exception as e:
        cprint(f"\n{RED}✗ Connection error: {e}{RESET}", "")
        sys.exit(1)


# ── Entry Point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="ARIA Terminal Client")
    parser.add_argument("--host", default=DEFAULT_HOST, help="ARIA server IP (default: localhost)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="ARIA server port (default: 8000)")
    parser.add_argument("--tts", action="store_true", help="Enable voice output")
    parser.add_argument("--no-tts", action="store_true", help="Disable voice output")
    args = parser.parse_args()

    tts_enabled = not args.no_tts

    try:
        asyncio.run(run_cli(args.host, args.port, tts_enabled))
    except KeyboardInterrupt:
        print("\n  Goodbye.")