"""
ARIA PC Tools — App Control, Screenshots, System Info, Clipboard, Processes
Drop this file next to main.py. No changes to existing files needed for this module itself.

pip install pyautogui psutil pyperclip Pillow
"""

import asyncio
import base64
import io
import subprocess
import platform
import psutil

_OS = platform.system()

try:
    import pyautogui
    pyautogui.FAILSAFE = False
    _PYAUTOGUI = True
except ImportError:
    _PYAUTOGUI = False
    print("[PC Tools] pyautogui not installed — screenshots disabled")

try:
    import pyperclip
    _PYPERCLIP = True
except ImportError:
    _PYPERCLIP = False
    print("[PC Tools] pyperclip not installed — clipboard disabled")


# ─── App Name Maps ────────────────────────────────────────────────────────────

_WIN_APPS: dict[str, str] = {
    "chrome":        "chrome",
    "google chrome": "chrome",
    "firefox":       "firefox",
    "edge":          "msedge",
    "notepad":       "notepad",
    "calculator":    "calc",
    "explorer":      "explorer",
    "file explorer": "explorer",
    "cmd":           "cmd",
    "command prompt":"cmd",
    "terminal":      "wt",
    "powershell":    "powershell",
    "vscode":        "code",
    "vs code":       "code",
    "word":          "winword",
    "excel":         "excel",
    "powerpoint":    "powerpnt",
    "outlook":       "outlook",
    "spotify":       "spotify",
    "discord":       "discord",
    "steam":         "steam",
    "vlc":           "vlc",
    "paint":         "mspaint",
    "task manager":  "taskmgr",
    "control panel": "control",
    "settings":      "ms-settings:",
    "snipping tool": "snippingtool",
    "obs":           "obs64",
    "slack":         "slack",
    "zoom":          "zoom",
    "teams":         "teams",
}

_LINUX_APPS: dict[str, str] = {
    "chrome":         "google-chrome",
    "google chrome":  "google-chrome",
    "firefox":        "firefox",
    "terminal":       "gnome-terminal",
    "files":          "nautilus",
    "vscode":         "code",
    "vs code":        "code",
    "vlc":            "vlc",
    "spotify":        "spotify",
    "discord":        "discord",
    "calculator":     "gnome-calculator",
    "text editor":    "gedit",
    "settings":       "gnome-control-center",
}


# ─── App Control ──────────────────────────────────────────────────────────────

def open_pc_app(app_name: str) -> str:
    """Open a PC application by name. Returns status string."""
    name = app_name.lower().strip()

    if _OS == "Windows":
        exe = _WIN_APPS.get(name, name)
        try:
            # shell=True lets Windows resolve PATH + ms-settings: URIs
            subprocess.Popen(exe, shell=True,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return f"Opened {app_name} on PC."
        except Exception as e:
            return f"Could not open {app_name}: {e}"

    elif _OS == "Linux":
        exe = _LINUX_APPS.get(name, name)
        try:
            subprocess.Popen([exe],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return f"Opened {app_name} on PC."
        except Exception as e:
            return f"Could not open {app_name}: {e}"

    elif _OS == "Darwin":
        try:
            subprocess.Popen(["open", "-a", app_name],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return f"Opened {app_name} on PC."
        except Exception as e:
            return f"Could not open {app_name}: {e}"

    return f"App control not supported on {_OS}"


# ─── Screenshot ───────────────────────────────────────────────────────────────

async def take_screenshot() -> str | None:
    """
    Captures the screen.
    Returns base64-encoded PNG string, or None if unavailable.
    """
    if not _PYAUTOGUI:
        return None
    try:
        def _capture() -> str:
            img = pyautogui.screenshot()
            # Downscale to keep size sane (1280px wide max)
            max_w = 1280
            if img.width > max_w:
                ratio = max_w / img.width
                img = img.resize(
                    (max_w, int(img.height * ratio)),
                    resample=2  # BILINEAR
                )
            buf = io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
            return base64.b64encode(buf.getvalue()).decode()

        return await asyncio.to_thread(_capture)
    except Exception as e:
        print(f"[PC Tools] Screenshot error: {e}")
        return None


# ─── System Info ──────────────────────────────────────────────────────────────

def get_system_info() -> dict:
    """Returns CPU, RAM, disk usage as a dict."""
    try:
        cpu   = psutil.cpu_percent(interval=0.5)
        ram   = psutil.virtual_memory()
        disks = []
        for part in psutil.disk_partitions():
            try:
                usage = psutil.disk_usage(part.mountpoint)
                disks.append({
                    "mount":    part.mountpoint,
                    "total_gb": round(usage.total / 1e9, 1),
                    "used_gb":  round(usage.used  / 1e9, 1),
                    "percent":  usage.percent,
                })
            except PermissionError:
                pass
        return {
            "cpu_percent":  cpu,
            "ram_used_gb":  round(ram.used  / 1e9, 2),
            "ram_total_gb": round(ram.total / 1e9, 2),
            "ram_percent":  ram.percent,
            "disks":        disks,
        }
    except Exception as e:
        return {"error": str(e)}


def format_sysinfo(info: dict) -> str:
    """Human-readable one-liner for system info."""
    if "error" in info:
        return f"Sysinfo error: {info['error']}"
    disk_str = "  |  ".join(
        f"{d['mount']} {d['used_gb']}/{d['total_gb']} GB ({d['percent']}%)"
        for d in info.get("disks", [])[:2]
    )
    return (
        f"CPU: {info['cpu_percent']}%  "
        f"RAM: {info['ram_used_gb']}/{info['ram_total_gb']} GB ({info['ram_percent']}%)  "
        f"Disk: {disk_str}"
    )


# ─── Processes ────────────────────────────────────────────────────────────────

def get_top_processes(top_n: int = 10) -> list[dict]:
    """Top N processes by CPU usage."""
    try:
        procs = []
        for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
            try:
                procs.append(p.info)
            except Exception:
                pass
        procs.sort(key=lambda x: x.get("cpu_percent") or 0, reverse=True)
        return procs[:top_n]
    except Exception as e:
        return [{"error": str(e)}]


def kill_process(name_or_pid: str) -> str:
    """Kill a process by name or PID."""
    try:
        if name_or_pid.isdigit():
            p = psutil.Process(int(name_or_pid))
            name = p.name()
            p.terminate()
            return f"Killed {name} (PID {name_or_pid})"
        else:
            killed = []
            for p in psutil.process_iter(["pid", "name"]):
                try:
                    if name_or_pid.lower() in (p.info["name"] or "").lower():
                        p.terminate()
                        killed.append(p.info["name"])
                except Exception:
                    pass
            if killed:
                return f"Killed: {', '.join(killed)}"
            return f"No process matching '{name_or_pid}' found."
    except psutil.NoSuchProcess:
        return f"Process not found: {name_or_pid}"
    except Exception as e:
        return f"Kill failed: {e}"


# ─── Clipboard ────────────────────────────────────────────────────────────────

def clipboard_read() -> str:
    if not _PYPERCLIP:
        return "pyperclip not installed — run: pip install pyperclip"
    try:
        content = pyperclip.paste()
        return content if content else "(clipboard is empty)"
    except Exception as e:
        return f"Clipboard read error: {e}"


def clipboard_write(text: str) -> str:
    if not _PYPERCLIP:
        return "pyperclip not installed — run: pip install pyperclip"
    try:
        pyperclip.copy(text)
        return f"Copied {len(text)} chars to clipboard."
    except Exception as e:
        return f"Clipboard write error: {e}"