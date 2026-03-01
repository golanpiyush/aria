"""
ARIA Launcher — app.py
=======================
Starts proxy.py in a NEW terminal window, waits for it to be ready,
then starts main.py in the current terminal.

Usage:
    python app.py

Works on Windows, Linux, macOS.
"""

import sys
import os
import time
import signal
import platform
import subprocess
from pathlib import Path

# ─── Config ───────────────────────────────────────────────────────────────────

ROOT        = Path(__file__).parent.resolve()
PYTHON      = sys.executable          # same python that ran this script
PROXY_FILE  = ROOT / "proxy.py"
MAIN_FILE   = ROOT / "main.py"
PROXY_PORT  = 8001                    # port proxy.py listens on
PROXY_HOST  = "127.0.0.1"
PROXY_READY_TIMEOUT = 20              # seconds to wait for proxy to start

# ─── Colours ──────────────────────────────────────────────────────────────────

def _c(code, t): return f"\033[{code}m{t}\033[0m"
ok    = lambda t: print(_c("92", f"  ✓  {t}"))
err   = lambda t: print(_c("91", f"  ✗  {t}"))
info  = lambda t: print(_c("96", f"  ·  {t}"))
warn  = lambda t: print(_c("93", f"  ⚠  {t}"))
head  = lambda t: print(_c("1;96", f"\n{t}"))

# ─── Sanity checks ────────────────────────────────────────────────────────────

def check_files():
    missing = []
    for f in [PROXY_FILE, MAIN_FILE]:
        if not f.exists():
            missing.append(f.name)
    if missing:
        err(f"Missing files: {', '.join(missing)}")
        err(f"Make sure app.py is in the same directory as proxy.py and main.py")
        sys.exit(1)

# ─── Wait for proxy to accept connections ─────────────────────────────────────

def wait_for_proxy(timeout: int = PROXY_READY_TIMEOUT) -> bool:
    """Poll the proxy health endpoint until it responds or times out."""
    import socket
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((PROXY_HOST, PROXY_PORT), timeout=1):
                return True
        except (ConnectionRefusedError, OSError):
            time.sleep(0.5)
    return False

# ─── Launch proxy in a new terminal window ────────────────────────────────────

def launch_proxy() -> subprocess.Popen | None:
    system = platform.system()
    cmd    = [PYTHON, str(PROXY_FILE)]

    try:
        if system == "Windows":
            # Opens a new CMD window titled "ARIA Proxy"
            proc = subprocess.Popen(
                ["start", "ARIA — Proxy", "cmd", "/k"] + cmd,
                shell=True,
                cwd=ROOT,
            )

        elif system == "Darwin":  # macOS
            # Opens a new Terminal.app window
            apple_script = (
                f'tell application "Terminal" to do script '
                f'"cd {ROOT} && {PYTHON} proxy.py"'
            )
            proc = subprocess.Popen(
                ["osascript", "-e", apple_script],
                cwd=ROOT,
            )

        else:  # Linux — try common terminal emulators in order
            terminals = [
                ["gnome-terminal", "--title=ARIA Proxy", "--", *cmd],
                ["xterm", "-title", "ARIA Proxy", "-e", *cmd],
                ["konsole", "--title", "ARIA Proxy", "-e", *cmd],
                ["xfce4-terminal", "--title=ARIA Proxy", "-e", " ".join(str(c) for c in cmd)],
                ["lxterminal", "--title=ARIA Proxy", "-e", " ".join(str(c) for c in cmd)],
            ]
            proc = None
            for term_cmd in terminals:
                try:
                    proc = subprocess.Popen(term_cmd, cwd=ROOT)
                    info(f"Launched proxy in: {term_cmd[0]}")
                    break
                except FileNotFoundError:
                    continue

            if proc is None:
                # No GUI terminal found — run proxy as background process
                warn("No GUI terminal found. Running proxy as background process.")
                log_path = ROOT / "logs" / "proxy.log"
                log_path.parent.mkdir(exist_ok=True)
                with open(log_path, "w") as log_f:
                    proc = subprocess.Popen(
                        cmd,
                        cwd=ROOT,
                        stdout=log_f,
                        stderr=log_f,
                    )
                info(f"Proxy stdout → {log_path}")

        return proc

    except Exception as e:
        err(f"Failed to launch proxy: {e}")
        return None

# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    print()
    print(_c("1;96", "╔══════════════════════════════════════════╗"))
    print(_c("1;96", "║          ARIA  —  Launcher               ║"))
    print(_c("1;96", "╚══════════════════════════════════════════╝"))
    print()

    check_files()

    # ── Step 1: Launch proxy ──────────────────────────────────────────────────
    head("[ 1 / 3 ]  Starting proxy.py in a new terminal...")
    proxy_proc = launch_proxy()

    if proxy_proc is None:
        err("Could not start proxy. Aborting.")
        sys.exit(1)

    ok(f"Proxy process launched (PID: {proxy_proc.pid if hasattr(proxy_proc, 'pid') else 'n/a'})")

    # ── Step 2: Wait for proxy to be ready ────────────────────────────────────
    head(f"[ 2 / 3 ]  Waiting for proxy on {PROXY_HOST}:{PROXY_PORT}...")
    info(f"Timeout: {PROXY_READY_TIMEOUT}s")

    ready = wait_for_proxy(PROXY_READY_TIMEOUT)

    if ready:
        ok(f"Proxy is up on port {PROXY_PORT}")
    else:
        warn(f"Proxy did not respond within {PROXY_READY_TIMEOUT}s — starting main.py anyway.")
        warn("Check the proxy terminal for errors.")

    time.sleep(0.5)  # small grace period

    # ── Step 3: Start main.py in THIS terminal ────────────────────────────────
    head("[ 3 / 3 ]  Starting main.py (this terminal)...")
    print()
    print(_c("1;92", "  " + "─" * 44))
    print()

    try:
        # Replace current process with main.py so Ctrl+C works naturally
        os.execv(PYTHON, [PYTHON, str(MAIN_FILE)])

    except Exception as e:
        # execv not available (Windows edge case) — fall back to subprocess
        err(f"execv failed ({e}), using subprocess fallback")
        try:
            main_proc = subprocess.Popen(
                [PYTHON, str(MAIN_FILE)],
                cwd=ROOT,
            )
            main_proc.wait()
        except KeyboardInterrupt:
            info("Shutting down...")
            main_proc.terminate()


if __name__ == "__main__":
    main()