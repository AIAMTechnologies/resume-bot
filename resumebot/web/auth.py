"""Password gate for the dashboard when it is reachable from other devices (phone over Wi-Fi or Tailscale).

Requests from this Mac itself (loopback) never need a password, so the bot's own scripts and `curl` keep working.
Everything else needs the DASHBOARD_PASSWORD from .env, entered once on /login (30-day cookie), or sent as
`Authorization: Bearer <password>`. With no password set, the dashboard behaves as before (localhost only is wise).
"""
from __future__ import annotations

import hashlib
import hmac
import secrets

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ..config import env

COOKIE = "rb_session"
COOKIE_DAYS = 30
OPEN_PATHS = ("/login", "/logout", "/static/")
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def password() -> str:
    return getattr(env(), "dashboard_password", "") or ""


def _token(pw: str) -> str:
    """Cookie value: a keyed hash of the password, so the password itself is never stored on the phone."""
    return hmac.new(pw.encode(), b"resumebot-dashboard-session", hashlib.sha256).hexdigest()


def is_local(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host in _LOOPBACK


def authorized(request: Request) -> bool:
    pw = password()
    if not pw or is_local(request):
        return True
    if request.url.path.startswith(OPEN_PATHS):
        return True
    cookie = request.cookies.get(COOKIE, "")
    if cookie and hmac.compare_digest(cookie, _token(pw)):
        return True
    bearer = request.headers.get("authorization", "")
    return bearer.startswith("Bearer ") and hmac.compare_digest(bearer[7:], pw)


def login_page(error: str = "", next_url: str = "/") -> HTMLResponse:
    body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Resume Bot — sign in</title>
<link rel="stylesheet" href="/static/app.css"></head>
<body><main class="main" style="max-width:420px;margin:12vh auto;padding:0 16px">
<div class="card"><h1 style="margin-top:0">Resume Bot</h1>
<p class="muted small">Enter the dashboard password (DASHBOARD_PASSWORD in .env on the Mac).</p>
{f'<p class="small" style="color:var(--danger,#c33)">{error}</p>' if error else ''}
<form method="post" action="/login"><input type="hidden" name="next" value="{next_url}">
<input type="password" name="password" autofocus autocomplete="current-password" placeholder="Password" required
       style="width:100%;box-sizing:border-box;padding:10px;font-size:16px">
<div style="margin-top:10px"><button class="btn primary" style="width:100%">Sign in</button></div></form>
</div></main></body></html>"""
    return HTMLResponse(body, status_code=401 if error else 200)


def install(app) -> None:
    @app.middleware("http")
    async def _gate(request: Request, call_next):
        if authorized(request):
            return await call_next(request)
        if request.url.path.startswith("/api/") or request.method != "GET":
            return HTMLResponse("Sign in required", status_code=401)
        return RedirectResponse(f"/login?next={request.url.path}", status_code=303)

    @app.get("/login", response_class=HTMLResponse)
    async def login_form(request: Request, next: str = "/"):
        if authorized(request) and not password():
            return RedirectResponse("/", status_code=303)
        return login_page(next_url=next if next.startswith("/") else "/")

    @app.post("/login")
    async def login(request: Request):
        form = await request.form()
        pw = password()
        if not pw or not secrets.compare_digest(str(form.get("password", "")), pw):
            return login_page(error="Wrong password.", next_url=str(form.get("next", "/")))
        target = str(form.get("next", "/"))
        response = RedirectResponse(target if target.startswith("/") else "/", status_code=303)
        response.set_cookie(COOKIE, _token(pw), max_age=COOKIE_DAYS * 86400, httponly=True, samesite="lax")
        return response

    @app.get("/logout")
    async def logout():
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(COOKIE)
        return response
