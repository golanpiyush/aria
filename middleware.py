import os
import base64
import secrets
from dotenv import load_dotenv
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request as StarletteRequest
from starlette.responses import Response

load_dotenv()

# Read env
ARIA_USERS = [
    u.strip().lower()
    for u in os.environ.get("ARIA_USER", "aria").split(",")
]

ARIA_PASSWORD = os.environ.get("ARIA_PASS", "changeme")

# Paths that are always public (no auth required)
_PUBLIC_PATHS = {"/", "/favicon.ico"}

class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: StarletteRequest, call_next):
        # Skip WebSocket auth (handled separately)
        if request.url.path.startswith("/ws"):
            return await call_next(request)

        # Serve index.html and favicon freely so the JS login screen
        # can load before any credentials are entered
        if request.url.path in _PUBLIC_PATHS and request.method == "GET":
            return await call_next(request)

        auth = request.headers.get("Authorization", "")

        if auth.startswith("Basic "):
            try:
                decoded = base64.b64decode(auth[6:]).decode()
                username, password = decoded.split(":", 1)

                valid_user = username.lower() in ARIA_USERS
                valid_pass = secrets.compare_digest(
                    password.encode(),
                    ARIA_PASSWORD.encode()
                )

                if valid_user and valid_pass:
                    return await call_next(request)

            except Exception:
                pass

        # Return 401 with NO WWW-Authenticate header.
        # Omitting that header is what prevents the browser from
        # showing its own native username/password popup dialog.
        # The JS login screen handles authentication instead.
        return Response("Unauthorized", status_code=401)