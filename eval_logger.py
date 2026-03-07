"""
ARIA Eval Session Logger
========================
Auto-logs every QA turn to logs/eval_YYYYMMDD_HHMMSS.txt
One file per session. Never overwrites. Appends each turn.
Only active when role == 'qa'.
"""

import os
from pathlib import Path
from datetime import datetime

_LOG_DIR = Path(__file__).parent / "logs"
_LOG_DIR.mkdir(exist_ok=True)

# session_id → open file path
_active_logs: dict[str, Path] = {}


def _get_log_path(session_id: str) -> Path:
    """Get or create a log file for this eval session."""
    if session_id not in _active_logs:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = _LOG_DIR / f"eval_{ts}_{session_id[:8]}.txt"
        _active_logs[session_id] = path
        # Write header
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"ARIA v2.0 — QA Eval Session Log\n")
            f.write(f"Started : {datetime.now().strftime('%A %d %B %Y · %H:%M:%S')}\n")
            f.write(f"Session : {session_id}\n")
            f.write("=" * 60 + "\n\n")
    return _active_logs[session_id]


def log_eval_turn(
    session_id: str,
    username: str,
    user_msg: str,
    aria_reply: str,
    action: dict | None = None,
    tts: bool = False,
    qa_turn: bool = False,
):
    """
    Write one conversation turn to the eval log.
    Call this after every turn when role == 'qa'.
    """
    try:
        path = _get_log_path(session_id)
        now  = datetime.now().strftime("%H:%M:%S")

        qa_flag = " [QA TURN]" if qa_turn else ""
        action_str = f"action={action.get('cmd', '?')}" if action else "action=None"

        with open(path, "a", encoding="utf-8") as f:
            f.write(f"[{now}]{qa_flag} USER:  {user_msg}\n")
            f.write(f"[{now}]       ARIA:  {aria_reply}\n")
            f.write(f"[{now}]       META:  {action_str} | tts={tts} | user={username}\n")
            f.write("---\n")

    except Exception as e:
        print(f"[EvalLogger] Write failed: {e}")


def close_eval_session(session_id: str):
    """Write footer and remove from active logs."""
    if session_id not in _active_logs:
        return
    try:
        path = _active_logs[session_id]
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"\nSession ended: {datetime.now().strftime('%H:%M:%S')}\n")
            f.write("=" * 60 + "\n")
        print(f"[EvalLogger] Closed: {path.name}")
    except Exception as e:
        print(f"[EvalLogger] Close failed: {e}")
    finally:
        _active_logs.pop(session_id, None)


def list_eval_logs() -> list[dict]:
    """Return metadata for all saved eval logs."""
    logs = []
    for f in sorted(_LOG_DIR.glob("eval_*.txt"), reverse=True):
        stat = f.stat()
        logs.append({
            "filename": f.name,
            "path":     str(f),
            "size_kb":  round(stat.st_size / 1024, 1),
            "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
        })
    return logs