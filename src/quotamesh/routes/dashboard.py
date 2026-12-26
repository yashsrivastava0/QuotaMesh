"""The dashboard's page, its sign-in link and the liveness check."""

from __future__ import annotations

import functools
import hashlib
import re
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from quotamesh.routes.library import snapshot
from quotamesh.security import (
    browser_authorized,
    consume_bootstrap_token,
    server_proof,
    session_cookie_name,
)

router = APIRouter()
UI = Path(__file__).parents[1] / "ui"
templates = Jinja2Templates(directory=str(UI / "templates"))

PAGES = {
    "/": "Home",
    "/keys": "Keys",
    "/projects": "Projects",
    "/activity": "Activity",
    "/devices": "Devices",
    "/settings": "Settings",
}
SESSION_SECONDS = 180 * 86400

LINK_USED = (
    "This login link was already used or has expired. "
    "Run <code>quotamesh open</code> to get a new one."
)
DASHBOARD_LOCKED = (
    "This browser is not signed in to your QuotaMesh. "
    "Run <code>quotamesh open</code> once and it stays signed in."
)
CONTENT_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)


@functools.lru_cache(maxsize=64)
def _asset_digest(name: str, mtime_ns: int, size: int) -> str:
    # Keyed by modification time and size, so an edited asset gets a new digest
    # without hashing every bundled file on every page render.
    return hashlib.sha256((UI / "static" / name).read_bytes()).hexdigest()[:12]


def asset_url(name: str) -> str:
    info = (UI / "static" / name).stat()
    return f"/static/{name}?v={_asset_digest(name, info.st_mtime_ns, info.st_size)}"


@router.get("/health")
def health(request: Request, challenge: str = "") -> dict[str, str]:
    """Return process liveness without exposing configuration state.

    With a challenge, also prove to the command line that this server holds the local key.
    """
    server = request.scope.get("server")
    if not server or not re.fullmatch(r"[0-9a-f]{32}", challenge):
        return {"status": "ok"}
    proof = server_proof(request.app.state.local_key, challenge, server[1])
    return {"status": "ok", "proof": proof}


def login_page(status: int, message: str) -> HTMLResponse:
    """A small static page (no scripts or inline styles) with the way back in."""
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Sign in · QuotaMesh</title></head><body><main>"
        f"<h1>QuotaMesh</h1><p>{message}</p></main></body></html>",
        status_code=status,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.get("/bootstrap")
def bootstrap(request: Request, token: str = "") -> Response:
    if browser_authorized(request):
        # Already signed in: keep the link usable (for example in another browser).
        return RedirectResponse("/", status_code=303)
    if not consume_bootstrap_token(request.app, token):
        return login_page(403, LINK_USED)
    response = RedirectResponse(
        "/",
        status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
    response.set_cookie(
        session_cookie_name(request),
        request.app.state.session_token,
        httponly=True,
        samesite="strict",
        path="/",
        max_age=SESSION_SECONDS,
    )
    return response


@router.get("/", response_class=HTMLResponse)
@router.get("/keys", response_class=HTMLResponse)
@router.get("/projects", response_class=HTMLResponse)
@router.get("/activity", response_class=HTMLResponse)
@router.get("/devices", response_class=HTMLResponse)
@router.get("/settings", response_class=HTMLResponse)
def home(request: Request) -> Response:
    """One shell for every page; its first data is embedded, so nothing has to load twice."""
    if not browser_authorized(request):
        return login_page(401, DASHBOARD_LOCKED)
    return templates.TemplateResponse(
        request,
        "app.html",
        {
            "pages": PAGES,
            "title": PAGES[request.url.path],
            "asset_url": asset_url,
            "state": snapshot(request.app),
        },
        headers={"Cache-Control": "no-store", "Content-Security-Policy": CONTENT_POLICY},
    )
