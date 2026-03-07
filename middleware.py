"""
ARIA Auth Middleware
====================
Reads Basic Auth, validates against auth.json,
injects request.state.username and request.state.role.
Allows /public/* and /health unauthenticated.
"""

import base64
import json
from pathlib import Path
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response, JSONResponse

_AUTH_FILE = Path(__file__).parent / "auth.json"

PUBLIC_PATHS = {
    "/health",
    "/public/chat",
    "/public/status",
    "/public/demo",
    "/",
    "/bg.mp4",
}

PUBLIC_PREFIXES = (
    "/static",
    "/ws",
    "/public",
    "/eval",
    "/memory",
    "/timeline",
    "/debug",
)

def _load_auth() -> dict:
    try:
        with open(_AUTH_FILE) as f:
            return json.load(f)
    except Exception:
        return {}

def _parse_basic(header: str) -> tuple[str, str]:
    try:
        decoded = base64.b64decode(header[6:]).decode()
        username, _, password = decoded.partition(":")
        return username.strip().lower(), password
    except Exception:
        return "", ""

class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path

        # Always allow public paths and websocket upgrades
        if path in PUBLIC_PATHS or any(path.startswith(p) for p in PUBLIC_PREFIXES):
            request.state.username = "guest"
            request.state.role     = "guest"
            return await call_next(request)

        auth_header = request.headers.get("Authorization", "")

         # No auth header — reject silently (no WWW-Authenticate header = no browser popup)
        if not auth_header.startswith("Basic "):
            return JSONResponse(
                {"error": "Authentication required"},
                status_code=401,
            )

        username, password = _parse_basic(auth_header)
        auth = _load_auth()
        user_entry = auth.get(username)

        # Legacy format: {"piyush": "password"}
        if isinstance(user_entry, str):
            if user_entry != password:
                return JSONResponse({"error": "Invalid credentials"}, status_code=401)
            role = "builder" if username in ("piyush", "soniya") else "guest"

        # New format: {"piyush": {"password": "...", "role": "builder"}}
        elif isinstance(user_entry, dict):
            stored_pw = user_entry.get("password", "")
            # Guest role: empty password allowed
            if stored_pw and stored_pw != password:
                return JSONResponse({"error": "Invalid credentials"}, status_code=401)
            role = user_entry.get("role", "guest")

        else:
            return JSONResponse({"error": "Invalid credentials"}, status_code=401)

        request.state.username = username
        request.state.role     = role
        return await call_next(request)