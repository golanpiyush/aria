"""
ARIA Web Tools — DateTime, Web Search (DuckDuckGo), YouTube Music
=================================================================
Drop next to main.py.

pip install duckduckgo-search
"""

import asyncio
import webbrowser
import urllib.parse
from datetime import datetime
import platform
from ytmusicapi import YTMusic
ytmusic = YTMusic() 
try:
    from duckduckgo_search import DDGS
    _DDG_OK = True
except ImportError:
    _DDG_OK = False
    print("[WebTools] duckduckgo-search not installed — run: pip install duckduckgo-search")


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

def play_on_ytmusic(query: str) -> str:
    """
    Search YouTube Music using ytmusicapi and open the first playable track.
    """
    try:
        results = ytmusic.search(query, filter="songs", limit=5)

        if not results:
            # fallback to videos if no song results
            results = ytmusic.search(query, filter="videos", limit=5)

        if not results:
            return f"No results found for: {query}"

        # pick first result with a videoId
        video_id = None
        title = None

        for r in results:
            if r.get("videoId"):
                video_id = r["videoId"]
                title = r.get("title", query)
                break

        if not video_id:
            return "No playable result found."

        url = f"https://music.youtube.com/watch?v={video_id}"
        webbrowser.open(url)

        return f"Playing on YouTube Music: {title}"

    except Exception as e:
        return f"YTMusic error: {e}"


def play_yt_video(query: str) -> str:
    """
    Opens a YouTube search in the default browser (fallback for non-music).
    """
    encoded = urllib.parse.quote_plus(query)
    url     = f"https://www.youtube.com/results?search_query={encoded}"
    try:
        webbrowser.open(url)
        return f"Opened YouTube: {query}"
    except Exception as e:
        return f"Failed to open browser: {e}"