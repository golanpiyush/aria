"""
ARIA Role Layer
==============
Resolves username → role → capabilities.
Single source of truth for what each role can do.
"""

import json
import re
from pathlib import Path

# ─── Role definitions ─────────────────────────────────────────────────────────

ROLES = {
    "builder":   "builder",
    "qa":        "qa",
    "evaluator": "evaluator",
    "guest":     "guest",
}

# What each role is allowed to do
ROLE_CAPS = {
    "builder": {
        "memory_read":    True,
        "memory_write":   True,
        "private_facts":  True,
        "pc_control":     "full",       # all commands
        "phone_control":  True,
        "self_diagnostic":True,
        "eval_logging":   False,
        "showcase_mode":  False,
        "session_only":   False,
    },
    "qa": {
        "memory_read":    True,
        "memory_write":   True,
        "private_facts":  True,
        "pc_control":     "full",
        "phone_control":  True,
        "self_diagnostic":True,
        "eval_logging":   True,         # auto-log every turn
        "showcase_mode":  False,
        "session_only":   False,
    },
    "evaluator": {
        "memory_read":    False,
        "memory_write":   False,
        "private_facts":  False,
        "pc_control":     "limited",    # screenshot + sysinfo only
        "phone_control":  False,
        "self_diagnostic":False,
        "eval_logging":   False,
        "showcase_mode":  True,         # impress mode
        "session_only":   True,         # no facts persist
    },
    "guest": {
        "memory_read":    False,
        "memory_write":   False,
        "private_facts":  False,
        "pc_control":     "none",
        "phone_control":  False,
        "self_diagnostic":False,
        "eval_logging":   False,
        "showcase_mode":  False,
        "session_only":   True,
    },
}

EVALUATOR_PC_ALLOWED = {"screenshot", "sysinfo"}

# ─── Auth loading ─────────────────────────────────────────────────────────────

_AUTH_FILE = Path(__file__).parent / "auth.json"

def _load_auth() -> dict:
    try:
        with open(_AUTH_FILE) as f:
            return json.load(f)
    except Exception:
        return {}

def get_role(username: str) -> str:
    """Return role string for a username. Defaults to 'guest'."""
    auth = _load_auth()
    user = auth.get(username.lower(), {})
    if isinstance(user, str):
        # Legacy format: {"piyush": "password"} — treat as builder
        return "builder" if username.lower() in ("piyush", "soniya") else "guest"
    return user.get("role", "guest")

def get_caps(username: str) -> dict:
    """Return full capabilities dict for a username."""
    role = get_role(username)
    return ROLE_CAPS.get(role, ROLE_CAPS["guest"])

def can_use_pc_command(username: str, cmd: str) -> bool:
    """Check if a username is allowed to run a specific PC command."""
    caps = get_caps(username)
    level = caps.get("pc_control", "none")
    if level == "full":
        return True
    if level == "limited":
        return cmd.lower() in EVALUATOR_PC_ALLOWED
    return False

def is_session_only(username: str) -> bool:
    return get_caps(username).get("session_only", True)

def wants_eval_logging(username: str) -> bool:
    return get_caps(username).get("eval_logging", False)

def is_showcase(username: str) -> bool:
    return get_caps(username).get("showcase_mode", False)

# ─── QA mode detection ────────────────────────────────────────────────────────

_QA_PATTERNS = re.compile(
    r'\b(section\s*\d+|test\s*\d+|expected|result|pass|fail|partial|'
    r'eval\s*start|testing\s*mode|qa\s*mode|check\s*\d+|item\s*\d+|'
    r'does aria|should say|should not say|should respond)\b',
    re.I
)

def is_qa_turn(username: str, message: str) -> bool:
    """Returns True if this turn looks like an active eval/test turn."""
    if get_role(username) != "qa":
        return False
    return bool(_QA_PATTERNS.search(message))

# ─── Known issues loader ──────────────────────────────────────────────────────

_ISSUES_FILE = Path(__file__).parent / "known_issues.json"

def load_known_issues() -> list[dict]:
    try:
        with open(_ISSUES_FILE) as f:
            return json.load(f)
    except Exception:
        return []

def format_known_issues() -> str:
    issues = load_known_issues()
    if not issues:
        return ""
    lines = []
    for i in issues:
        pri  = i.get("priority", "medium").upper()
        desc = i.get("description", "")
        stat = i.get("status", "open")
        lines.append(f"[{pri}] {desc} (status: {stat})")
    return "\n".join(lines)