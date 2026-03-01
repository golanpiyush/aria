"""
ARIA Debug Logger
=================
Logs two streams:
  1. Memory operations (store / update / delete) with timestamps
  2. ARIA's thinking scratchpad (<think>...</think> blocks stripped from responses)

Logs are written to:
  logs/memory_ops.jsonl   — one JSON object per line
  logs/aria_thinking.jsonl

View via:
  GET /debug/memory-log
  GET /debug/thinking
  GET /debug/memory-log?tail=50
  GET /debug/thinking?tail=20
"""

import json
import os
from datetime import datetime
from pathlib import Path

LOG_DIR = Path(__file__).parent / "logs"
LOG_DIR.mkdir(exist_ok=True)

MEMORY_LOG   = LOG_DIR / "memory_ops.jsonl"
THINKING_LOG = LOG_DIR / "aria_thinking.jsonl"


def _write(path: Path, record: dict):
    record["ts"] = datetime.now().isoformat(timespec="seconds")
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _read_tail(path: Path, n: int) -> list[dict]:
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(l) for l in lines[-n:] if l.strip()]


# ─── Memory log ──────────────────────────────────────────────────────────────

def log_memory_op(op: str, detail: dict, session_id: str = ""):
    """
    op: "store" | "update" | "delete" | "skip"
    detail: whatever is relevant (fact, old, new, query, reason)
    """
    _write(MEMORY_LOG, {"op": op, "session": session_id, **detail})
    icon = {"store": "💾", "update": "✏️", "delete": "🗑️", "skip": "·"}.get(op, "?")
    print(f"[Memory:{op}] {icon} {json.dumps(detail, ensure_ascii=False)[:120]}")


def get_memory_log(tail: int = 100) -> list[dict]:
    return _read_tail(MEMORY_LOG, tail)


# ─── Thinking log ─────────────────────────────────────────────────────────────

def log_thinking(session_id: str, user_msg: str, thinking: str, reply: str):
    _write(THINKING_LOG, {
        "session":  session_id,
        "user":     user_msg[:300],
        "thinking": thinking[:2000],
        "reply":    reply[:500],
    })


def get_thinking_log(tail: int = 50) -> list[dict]:
    return _read_tail(THINKING_LOG, tail)