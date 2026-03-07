"""
connection_state.py — Live Device Connection Registry
======================================================
Single source of truth for what is actually connected per user.

ARIA must NEVER guess connection state. She reads from here.
If a device isn't in this registry, it isn't connected. Full stop.

Tracked per username:
  - web sessions (browser tabs)
  - android sessions (ARIA Android app)
  - pc_controller sessions (Soniya's PC controller — see soniya_controller.py)

Last-seen timestamps are persisted to last_seen.json so they survive
server restarts. ARIA can now answer "when was X last online" accurately.
"""

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# ─── Constants ────────────────────────────────────────────────────────────────

DEVICE_WEB           = "web"
DEVICE_ANDROID       = "android"
DEVICE_PC_CONTROLLER = "pc_controller"

_LAST_SEEN_FILE = Path(__file__).parent / "last_seen.json"

# ─── Persistence ──────────────────────────────────────────────────────────────

def _load_last_seen() -> dict:
    try:
        if _LAST_SEEN_FILE.exists():
            return json.loads(_LAST_SEEN_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}

def _persist_last_seen(data: dict) -> None:
    try:
        _LAST_SEEN_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"[DeviceRegistry] Could not save last_seen.json: {e}")

# ─── Human-readable timestamp ─────────────────────────────────────────────────

def _format_last_seen(iso: str) -> str:
    """
    Convert an ISO timestamp to a natural string.
    Examples:
      "just now"
      "5 minutes ago"
      "today at 1:29 AM (2h ago)"
      "yesterday at 6:00 PM"
      "3 days ago (Monday at 11:00 PM)"
      "12 Mar at 9:15 PM"
    """
    try:
        then = datetime.fromisoformat(iso)
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        now  = datetime.now(timezone.utc)
        diff = now - then
        secs = int(diff.total_seconds())

        if secs < 60:
            return "just now"
        if secs < 3600:
            m = secs // 60
            return f"{m} minute{'s' if m != 1 else ''} ago"

        # Use local time for clock display
        local_then = then.astimezone()

        if secs < 86400:
            h = secs // 3600
            t = local_then.strftime("%I:%M %p").lstrip("0")
            return f"today at {t} ({h}h ago)"
        if secs < 172800:
            t = local_then.strftime("%I:%M %p").lstrip("0")
            return f"yesterday at {t}"
        if diff.days < 7:
            t = local_then.strftime("%A at %I:%M %p").lstrip("0")
            return f"{diff.days} days ago ({t})"
        return local_then.strftime("%d %b at %I:%M %p").lstrip("0")
    except Exception:
        try:
            return iso[:16].replace("T", " ") + " UTC"
        except Exception:
            return "unknown"

# ─── Internal state ───────────────────────────────────────────────────────────

_lock = threading.Lock()

# session_id → { username, device_type, connected_at }
_sessions: dict[str, dict] = {}

# username → ISO timestamp of last seen (connect or disconnect)
# Loaded from disk on startup so it survives restarts.
_last_seen: dict[str, str] = _load_last_seen()

# ─── Registry ─────────────────────────────────────────────────────────────────

class DeviceRegistry:

    # ── Registration ──────────────────────────────────────────────────────────

    def register(self, username: str, session_id: str, device_type: str) -> None:
        """Call this when any WebSocket connects."""
        now = datetime.now(timezone.utc).isoformat()
        with _lock:
            _sessions[session_id] = {
                "username":     username.lower(),
                "device_type":  device_type,
                "connected_at": now,
            }
            # Record that we saw them right now
            _last_seen[username.lower()] = now
        _persist_last_seen(_last_seen)
        print(f"[DeviceRegistry] CONNECTED: {username} / {device_type} / {session_id[:16]}")

    def unregister(self, session_id: str) -> None:
        """Call this when any WebSocket disconnects."""
        entry = None
        with _lock:
            entry = _sessions.pop(session_id, None)
            if entry:
                now = datetime.now(timezone.utc).isoformat()
                _last_seen[entry["username"]] = now
        if entry:
            _persist_last_seen(_last_seen)
            print(
                f"[DeviceRegistry] DISCONNECTED: {entry['username']} / "
                f"{entry['device_type']} / {session_id[:16]}"
            )

    # ── Queries ───────────────────────────────────────────────────────────────

    def is_connected(self, username: str, device_type: str) -> bool:
        """Is a specific device type connected for this user right now?"""
        uname = username.lower()
        with _lock:
            return any(
                s["username"] == uname and s["device_type"] == device_type
                for s in _sessions.values()
            )

    def get_connected_devices(self, username: str) -> list[str]:
        """Return list of device types currently connected for this user."""
        uname = username.lower()
        with _lock:
            return list({
                s["device_type"]
                for s in _sessions.values()
                if s["username"] == uname
            })

    def get_active_users(self) -> list[str]:
        """All usernames with at least one active session."""
        with _lock:
            return list({s["username"] for s in _sessions.values()})

    def get_sessions_for_user(self, username: str) -> list[dict]:
        """All active sessions for a user (read-only snapshots)."""
        uname = username.lower()
        with _lock:
            return [
                {**s, "session_id": sid}
                for sid, s in _sessions.items()
                if s["username"] == uname
            ]

    def get_pc_controller_session(self, username: str) -> Optional[str]:
        """
        Return session_id of the user's connected PC controller, or None.
        Used by the relay to know where to send PC commands for Soniya.
        """
        uname = username.lower()
        with _lock:
            for sid, s in _sessions.items():
                if s["username"] == uname and s["device_type"] == DEVICE_PC_CONTROLLER:
                    return sid
        return None

    def get_android_session(self, username: str) -> Optional[str]:
        """Return session_id of the user's connected Android app, or None."""
        uname = username.lower()
        with _lock:
            for sid, s in _sessions.items():
                if s["username"] == uname and s["device_type"] == DEVICE_ANDROID:
                    return sid
        return None

    # ── Last-seen ─────────────────────────────────────────────────────────────

    def get_last_seen(self, username: str) -> Optional[str]:
        """
        ISO timestamp of when this user was last seen.
        Does fuzzy prefix matching so minor typos (piysuh/piyush) still resolve.
        """
        target = username.lower().strip()
        with _lock:
            # 1. Exact match first
            if target in _last_seen:
                return _last_seen[target]
            # 2. Prefix match — handles "piysuh" when we ask for "piyush"
            #    Find the closest key that shares 4+ leading chars
            candidates = [
                (k, v) for k, v in _last_seen.items()
                if len(k) >= 4 and len(target) >= 4
                and (k[:4] == target[:4] or k.startswith(target[:4]))
            ]
            if candidates:
                # Return the most recently seen among fuzzy matches
                best = max(candidates, key=lambda x: x[1])
                return best[1]
            # 3. Sessions (currently online) — also fuzzy
            for sid, s in _sessions.items():
                k = s["username"]
                if k == target or (len(k) >= 4 and len(target) >= 4 and k[:4] == target[:4]):
                    return s.get("connected_at")
            return None

    def get_last_seen_human(self, username: str) -> str:
        """
        Human-readable last-seen string.
        Fuzzy-matches username so typos in auth tokens don't break lookups.
        """
        # Check if currently online (fuzzy)
        sessions = self._fuzzy_sessions(username)
        if sessions:
            since = sessions[0].get("connected_at", "")
            since_str = _format_last_seen(since) if since else "a moment ago"
            return f"right now (connected {since_str})"

        ts = self.get_last_seen(username)
        if not ts:
            return None   # caller handles None — don't say "never" from here
        return _format_last_seen(ts)

    def _fuzzy_sessions(self, username: str) -> list[dict]:
        """get_sessions_for_user but with prefix-fuzzy matching."""
        target = username.lower().strip()
        with _lock:
            return [
                {**s, "session_id": sid}
                for sid, s in _sessions.items()
                if s["username"] == target
                or (len(s["username"]) >= 4 and len(target) >= 4
                    and s["username"][:4] == target[:4])
            ]


    def is_online(self, username: str) -> bool:
        return len(self.get_sessions_for_user(username)) > 0

    # ── Prompt Injection ──────────────────────────────────────────────────────

    def get_status_for_prompt(self, username: str) -> str:
        """
        Returns a [DEVICE STATUS] block for injection into ARIA's system prompt.
        Includes live connection state + real last-seen for all known users.
        ARIA reads this and knows exactly what is connected. No guessing.

        Example output:
            [DEVICE STATUS — facts only, never guess, never contradict this]
            Phone (Android app):  NOT CONNECTED
            PC Controller:        CONNECTED
            Web browser:          CONNECTED
            OTHER USERS:
              PIYUSH: OFFLINE — last seen today at 11:42 PM (2h ago)
              SONIYA: ONLINE via web (since 5 minutes ago)
            [END DEVICE STATUS]
        """
        devices = self.get_connected_devices(username)

        phone_status = "CONNECTED" if DEVICE_ANDROID       in devices else "NOT CONNECTED"
        pc_status    = "CONNECTED" if DEVICE_PC_CONTROLLER in devices else "NOT CONNECTED"
        web_status   = "CONNECTED" if DEVICE_WEB           in devices else "NOT CONNECTED"

        lines = [
            "[DEVICE STATUS — facts only, never guess, never contradict this]",
            f"Phone (Android app):  {phone_status}",
            f"PC Controller:        {pc_status}",
            f"Web browser:          {web_status}",
        ]

        # Show last-seen for other known users
        with _lock:
            all_known = set(
                list(_last_seen.keys()) +
                [s["username"] for s in _sessions.values()]
            )

        others = []
        for other in sorted(all_known):
            if other.lower() == username.lower():
                continue
            other_sessions = self.get_sessions_for_user(other)
            if other_sessions:
                types = ", ".join(s["device_type"] for s in other_sessions)
                since = other_sessions[0].get("connected_at", "")
                since_str = f" (since {_format_last_seen(since)})" if since else ""
                others.append(f"  {other.upper()}: ONLINE via {types}{since_str}")
            else:
                ts = self.get_last_seen(other)
                if ts:
                    others.append(
                        f"  {other.upper()}: OFFLINE — last seen {_format_last_seen(ts)}"
                    )

        if others:
            lines.append("OTHER USERS:")
            lines.extend(others)

        # Inject behavioural rules for current state
        rules = []
        if phone_status == "NOT CONNECTED":
            rules.append(
                "Phone is NOT connected. Do NOT confirm phone actions. "
                "Say: 'Your phone isn't connected to me right now.' Never fake it."
            )
        if pc_status == "NOT CONNECTED":
            rules.append(
                "PC Controller is NOT connected. "
                "PC commands will not reach this user's PC. Say so if asked."
            )
        if rules:
            lines.append("RULES GIVEN CURRENT STATE:")
            lines.extend(f"  - {r}" for r in rules)

        lines.append("[END DEVICE STATUS]")
        return "\n".join(lines)


# ─── Singleton ────────────────────────────────────────────────────────────────

device_registry = DeviceRegistry()