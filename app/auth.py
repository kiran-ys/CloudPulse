"""Authentication.

- Dashboard users log in with a username/password (from env) and get a signed, HttpOnly session cookie.
- Remote agents authenticate with an API key header: X-API-Key.
- If CLOUDPULSE_PASSWORD is not set, auth is disabled (handy for local development).
"""
import base64
import hashlib
import hmac
import os
import secrets
import time

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse

USERNAME = os.getenv("CLOUDPULSE_USER", "admin")
PASSWORD = os.getenv("CLOUDPULSE_PASSWORD", "")
AGENT_KEY = os.getenv("CLOUDPULSE_AGENT_KEY", "")
# A fixed secret keeps users logged in across restarts; a random one is used if none is set.
SECRET = (os.getenv("CLOUDPULSE_SECRET") or secrets.token_hex(32)).encode()
SESSION_HOURS = float(os.getenv("CLOUDPULSE_SESSION_HOURS", 12))
COOKIE = "cloudpulse_session"

PUBLIC_PATHS = {"/login", "/api/login", "/api/health", "/favicon.ico"}


def auth_enabled() -> bool:
    return bool(PASSWORD)


def check_credentials(user: str, password: str) -> bool:
    ok_user = hmac.compare_digest(user.encode(), USERNAME.encode())
    ok_pass = hmac.compare_digest(password.encode(), PASSWORD.encode())
    return ok_user and ok_pass


def _sign(payload: str) -> str:
    return hmac.new(SECRET, payload.encode(), hashlib.sha256).hexdigest()


def make_token(user: str) -> str:
    payload = f"{user}|{int(time.time() + SESSION_HOURS * 3600)}"
    return base64.urlsafe_b64encode(f"{payload}|{_sign(payload)}".encode()).decode()


def verify_token(token: str | None) -> str | None:
    if not token:
        return None
    try:
        user, exp, sig = base64.urlsafe_b64decode(token.encode()).decode().split("|")
    except Exception:
        return None
    if not hmac.compare_digest(sig, _sign(f"{user}|{exp}")) or int(exp) < time.time():
        return None
    return user


def _agent_ok(request: Request) -> bool:
    key = request.headers.get("x-api-key", "")
    return bool(AGENT_KEY) and hmac.compare_digest(key.encode(), AGENT_KEY.encode())


async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if not auth_enabled() or path in PUBLIC_PATHS or path.startswith("/static/"):
        return await call_next(request)
    if path == "/api/metrics" and request.method == "POST" and _agent_ok(request):
        return await call_next(request)
    if verify_token(request.cookies.get(COOKIE)):
        return await call_next(request)
    if path.startswith("/api/") or path in ("/docs", "/openapi.json", "/redoc"):
        return JSONResponse({"detail": "Not authenticated"}, status_code=401)
    return RedirectResponse("/login")
