"""
ARIA Code Runner — Sandboxed Python execution via subprocess
Runs code in a child process with a hard timeout. No dangerous imports allowed.
"""

import asyncio
import os
import sys
import tempfile

TIMEOUT_SECONDS  = 15
MAX_OUTPUT_CHARS = 4000

# ─── Static Safety Block List ────────────────────────────────────────────────
# These patterns are checked BEFORE execution.
_BLOCKED_PATTERNS = [
    "import subprocess",
    "import shutil",
    "import ctypes",
    "import socket",
    "import pickle",
    "import importlib",
    "__import__",
    "importlib.import_module",
    "os.system",
    "os.popen",
    "os.remove",
    "os.unlink",
    "os.rmdir",
    "shutil.rmtree",
    "shutil.move",
    "open(",             # file I/O
    "eval(",
    "exec(",
    "compile(",
    "globals(",
    "locals(",
    "vars(",
    "requests.",
    "httpx.",
    "urllib.",
    "socket.",
]

# These imports ARE allowed (whitelist approach for common data/math libs)
_SAFE_IMPORT_WHITELIST = {
    "math", "random", "json", "re", "datetime", "time",
    "collections", "itertools", "functools", "string",
    "statistics", "decimal", "fractions", "numbers",
    "textwrap", "pprint", "typing", "dataclasses",
    "numpy", "np", "pandas", "pd", "matplotlib",
    "sympy", "scipy", "sklearn",
}


def _safety_check(code: str) -> tuple[bool, str]:
    """
    Returns (is_safe, reason).
    Checks blocked patterns first, then validates imports against whitelist.
    """
    lower = code.lower()

    # Check hard-blocked patterns
    for pattern in _BLOCKED_PATTERNS:
        if pattern.lower() in lower:
            return False, f"Blocked: '{pattern}'"

    # Check import statements — only allow whitelisted libs
    import re
    import_lines = re.findall(r'^\s*(?:import|from)\s+(\w+)', code, re.MULTILINE)
    for lib in import_lines:
        if lib not in _SAFE_IMPORT_WHITELIST and lib != "os":  # os allowed for read ops below
            # Special case: allow `import os` only if no os.system / os.popen used
            if lib == "os":
                continue
            return False, f"Import not allowed: '{lib}'. Allowed: {sorted(_SAFE_IMPORT_WHITELIST)}"

    return True, ""


async def run_python(code: str) -> dict:
    """
    Execute Python code in an isolated subprocess.

    Returns:
        {
            "output":    str,           # stdout
            "error":     str | None,    # stderr (None if clean)
            "exit_code": int,
            "blocked":   bool,          # True if safety check failed
            "timed_out": bool,
        }
    """
    safe, reason = _safety_check(code)
    if not safe:
        return {
            "output":    "",
            "error":     f"Code blocked: {reason}",
            "exit_code": -1,
            "blocked":   True,
            "timed_out": False,
        }

    # Write to temp file
    tmp = tempfile.NamedTemporaryFile(
        mode="w", suffix=".py", delete=False, encoding="utf-8"
    )
    try:
        tmp.write(code)
        tmp.close()

        proc = await asyncio.create_subprocess_exec(
            sys.executable, tmp.name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(), timeout=TIMEOUT_SECONDS
            )
            timed_out = False
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            return {
                "output":    "",
                "error":     f"Execution timed out after {TIMEOUT_SECONDS}s.",
                "exit_code": -1,
                "blocked":   False,
                "timed_out": True,
            }

        out = stdout_bytes.decode(errors="replace").strip()
        err = stderr_bytes.decode(errors="replace").strip()

        # Trim long outputs
        if len(out) > MAX_OUTPUT_CHARS:
            out = out[:MAX_OUTPUT_CHARS] + f"\n... (truncated, {len(out)} chars total)"
        if len(err) > MAX_OUTPUT_CHARS:
            err = err[:MAX_OUTPUT_CHARS] + "\n... (truncated)"

        return {
            "output":    out,
            "error":     err if err else None,
            "exit_code": proc.returncode,
            "blocked":   False,
            "timed_out": False,
        }

    finally:
        try:
            os.unlink(tmp.name)
        except Exception:
            pass


def format_result(result: dict) -> str:
    """Format code execution result into a readable string for display."""
    if result.get("blocked"):
        return f"⛔ {result['error']}"

    if result.get("timed_out"):
        return f"⏱ {result['error']}"

    parts = []
    if result.get("output"):
        parts.append(result["output"])
    if result.get("error"):
        parts.append(f"[stderr]\n{result['error']}")
    if not parts:
        parts.append("(no output)")

    code = result.get("exit_code", 0)
    if code not in (0, None):
        parts.append(f"[exit code: {code}]")

    return "\n".join(parts)