"""
ARIA Web Tools — DateTime, Web Search (DuckDuckGo), YouTube Music
=================================================================
Drop next to main.py.

pip install duckduckgo-search
"""

import asyncio
import subprocess
import time
import webbrowser
import urllib.parse
from datetime import datetime
import platform
from ytmusicapi import YTMusic
import psutil 
ytmusic = YTMusic() 
try:
    from duckduckgo_search import DDGS
    _DDG_OK = True
except ImportError:
    _DDG_OK = False
    print("[WebTools] duckduckgo-search not installed — run: pip install duckduckgo-search")


_current_music_proc: "subprocess.Popen | None" = None
_current_music_title: str = ""

# ─── DateTime ─────────────────────────────────────────────────────────────────

def get_datetime_context() -> str:
    """
    Returns a compact datetime string injected into every prompt.
    Example: "Monday, 12 May 2025 | 14:32 IST"
    """
    now = datetime.now()
    tz  = datetime.now().astimezone().tzname() or "local"
    return now.strftime(f"%A, %d %B %Y | %H:%M {tz}")


# ─── Web Search ───────────────────────────────────────────────────────────────

async def web_search(query: str, max_results: int = 5) -> list[dict]:
    """
    Search DuckDuckGo. Returns list of {title, url, snippet}.
    Runs in thread pool to avoid blocking the event loop.
    """
    if not _DDG_OK:
        return [{"title": "Search unavailable",
                 "url": "",
                 "snippet": "Install duckduckgo-search: pip install duckduckgo-search"}]

    def _search():
        results = []
        with DDGS() as ddg:
            for r in ddg.text(query, max_results=max_results):
                results.append({
                    "title":   r.get("title", ""),
                    "url":     r.get("href",  ""),
                    "snippet": r.get("body",  ""),
                })
        return results

    try:
        return await asyncio.to_thread(_search)
    except Exception as e:
        print(f"[WebTools] Search error: {e}")
        return [{"title": "Search failed", "url": "", "snippet": str(e)}]


def format_search_results(results: list[dict]) -> str:
    """Format search results into a readable string for ARIA's context."""
    if not results:
        return "No results found."
    lines = []
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r['title']}")
        if r.get("snippet"):
            lines.append(f"   {r['snippet'][:200]}")
        if r.get("url"):
            lines.append(f"   {r['url']}")
    return "\n".join(lines)


# ─── YouTube Music ────────────────────────────────────────────────────────────
_current_music_proc: "subprocess.Popen | None" = None
_current_music_title: str = ""
_current_music_url: str = ""


def _stop_current_music() -> bool:
    global _current_music_proc, _current_music_title, _current_music_url

    if not _current_music_url:
        return False

    os_n = platform.system()
    stopped = False

    if os_n == "Windows":
        # Find browser processes whose cmdline contains the music URL
        # This works regardless of whether we have a valid proc handle
        url_fragments = ["music.youtube.com", "youtube.com"]
        for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
            try:
                name = (proc.info['name'] or "").lower()
                cmdline = " ".join(proc.info['cmdline'] or []).lower()
                is_browser = any(b in name for b in ["chrome", "msedge", "firefox", "brave", "opera"])
                has_yt = any(f in cmdline for f in url_fragments)
                if is_browser and has_yt:
                    proc.kill()
                    stopped = True
                    print(f"[WebTools] Killed browser PID {proc.info['pid']} ({proc.info['name']})")
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

    elif os_n == "Darwin":
        if _current_music_proc:
            try:
                _current_music_proc.terminate()
                stopped = True
            except Exception:
                pass

    else:  # Linux
        if _current_music_proc:
            import os as _os, signal
            try:
                _os.killpg(_os.getpgid(_current_music_proc.pid), signal.SIGTERM)
                stopped = True
            except Exception:
                try:
                    _current_music_proc.terminate()
                    stopped = True
                except Exception:
                    pass

    _current_music_proc  = None
    _current_music_title = ""
    _current_music_url   = ""

    if stopped:
        time.sleep(0.8)  # wait for browser to fully close before opening new tab

    return stopped


def _open_url_tracked(url: str) -> "subprocess.Popen | None":
    global _current_music_url
    _current_music_url = url
    os_n = platform.system()

    try:
        if os_n == "Windows":
            # Open in default browser — we track via psutil not proc handle
            subprocess.Popen(
                ["cmd", "/c", "start", "", url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            )
            return None  # psutil tracking doesn't need the handle
        elif os_n == "Darwin":
            return subprocess.Popen(["open", url],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            return subprocess.Popen(["xdg-open", url],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
    except Exception as e:
        print(f"[WebTools] Open failed: {e}")
        webbrowser.open(url)
        return None

def stop_music() -> str:
    global _current_music_title
    stopped_title = _current_music_title or "music"
    was_playing = _stop_current_music()
    if was_playing:
        return f"Stopped: {stopped_title}"
    return "Nothing is playing."


def play_on_ytmusic(query: str) -> str:
    global _current_music_proc, _current_music_title, _current_music_url

    _stop_current_music()
    time.sleep(0.5)  # brief pause so old tab closes before new one opens

    try:
        results = ytmusic.search(query, filter="songs", limit=5)
        if not results:
            results = ytmusic.search(query, filter="videos", limit=5)
        if not results:
            return f"No results found for: {query}"

        video_id = None
        title = None
        for r in results:
            if r.get("videoId"):
                video_id = r["videoId"]
                title = r.get("title", query)
                break

        if not video_id:
            return "No playable result found."

        url  = f"https://music.youtube.com/watch?v={video_id}"
        proc = _open_url_tracked(url)

        _current_music_proc  = proc
        _current_music_title = title
        _current_music_url   = url

        return f"Playing on YouTube Music: {title}"

    except Exception as e:
        return f"YTMusic error: {e}"


def play_yt_video(query: str) -> str:
    global _current_music_proc, _current_music_title, _current_music_url

    _stop_current_music()
    time.sleep(0.5)

    encoded = urllib.parse.quote_plus(query)
    url     = f"https://www.youtube.com/results?search_query={encoded}"
    try:
        proc = _open_url_tracked(url)
        _current_music_proc  = proc
        _current_music_title = query
        _current_music_url   = url
        return f"Opened YouTube: {query}"
    except Exception as e:
        return f"Failed to open browser: {e}"