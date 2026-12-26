"""A short-lived page for the user's own phone: copy a key, or send one to this computer.

The computer shows a QR code. Scanning it opens the page once, on that phone only, over the
encrypted door that :mod:`quotamesh.devices` runs. The link and the page both stop working after
a few minutes. Nothing here is saved, and a value is sent only when someone asks for that key.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Request
from fastapi import Path as PathValue
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from quotamesh.envfile import MAX_BYTES
from quotamesh.library import LibraryError, NotFound
from quotamesh.scan import read_pasted
from quotamesh.security import api_error, secret_matches
from quotamesh.share import device_name

UI = Path(__file__).parent / "ui" / "phone"
ASSETS = {"phone.css": "text/css", "phone.js": "text/javascript"}
# The prefix makes the browser refuse this cookie unless it came over HTTPS from this address.
COOKIE = "__Host-qm_phone"
MINUTES = 10
MAX_WRONG = 10  # wrong links before the real one stops working too
MAX_BODY = MAX_BYTES * 6 + 4096  # JSON may write one byte as six
SHOWN = ("id", "label", "service_name", "owner", "hint", "kind_name", "username")
CLOSED = "This page has closed. Make a new code on your computer and scan it."
NOT_ALLOWED = "Some values are missing or not allowed."
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
    ),
}


class Closed(LibraryError):
    status = 401


class Refused(LibraryError):
    status = 403


class Sent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=MAX_BYTES)
    owner: str | None = Field(None, max_length=100)


class PhoneRoute(APIRoute):
    """Same safe headers on every reply, and errors that never repeat what was sent."""

    def get_route_handler(self) -> Callable:
        handle = super().get_route_handler()

        async def safe(request: Request) -> Response:
            try:
                response = await handle(request)
            except LibraryError as exc:
                codes = {401: "unauthorized", 403: "forbidden_origin", 404: "not_found"}
                code = codes.get(exc.status, "invalid_request")
                response = api_error(exc.status, str(exc), code)
            except RequestValidationError:
                response = api_error(400, NOT_ALLOWED, "invalid_request")
            response.headers.update(HEADERS)
            return response

        return safe


def closed_page() -> HTMLResponse:
    """What the phone sees when its link was used, replaced or is too old."""
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
        '<title>Closed · QuotaMesh</title><link rel="stylesheet" href="/phone/static/phone.css">'
        '</head><body><main class="closed"><h1>This page has closed</h1>'
        "<p>A code works once and only for a few minutes. "
        "On your computer, make a new code and scan it.</p></main></body></html>",
        status_code=401,
    )


class Phone:
    """One link and one phone at a time. Used from several threads, so changes take the lock."""

    def __init__(self, sharing):
        self.sharing = sharing
        self._lock = threading.Lock()
        self._forget()
        self.router = APIRouter(prefix="/phone", route_class=PhoneRoute)
        add = self.router.add_api_route
        add("", self._page, methods=["GET"])
        add("/open", self._open_link, methods=["GET"])
        add("/static/{name}", self._asset, methods=["GET"])
        add("/keys", self._keys, methods=["GET"])
        add("/keys/{identifier}/value", self._value, methods=["POST"])
        add("/send", self._send, methods=["POST"])

    # --- For the dashboard --------------------------------------------------------------------

    def open(self, address: str, port: int, minutes: float = MINUTES) -> dict[str, Any]:
        """Make a new single-use link. An earlier link or open phone page stops working."""
        if getattr(self.sharing.app.state, "demo_folder", None) is not None:
            raise LibraryError("The demo cannot connect to other devices.")
        with self._lock:
            self._forget()
            self._link = secrets.token_urlsafe(32)
            self._url = f"https://{address}:{port}/phone/open?t={self._link}"
            self._expires_at = datetime.now(UTC) + timedelta(minutes=minutes)
            self._deadline = time.monotonic() + minutes * 60
            return {"url": self._url, "expires_at": self._expires_at.isoformat()}

    def close(self) -> None:
        with self._lock:
            self._forget()

    def view(self) -> dict[str, Any] | None:
        """The link while it waits to be scanned, or that a phone has the page open."""
        with self._lock:
            if not self._seconds_left():
                return None
            return {
                "url": self._url,
                "expires_at": self._expires_at.isoformat(),
                "opened": self._session is not None,
            }

    def qr_svg(self) -> str:
        """The waiting link as a QR code, dark on white so it scans in dark mode too."""
        import segno

        url = (self.view() or {}).get("url")
        if not url:
            raise NotFound("There is no code to scan. Make a new one.")
        image = BytesIO()
        segno.make(url, error="m", micro=False).save(
            image, kind="svg", scale=6, border=4, dark="#000000", light="#ffffff"
        )
        return image.getvalue().decode("utf-8")

    # --- The session ----------------------------------------------------------------------------

    def _forget(self) -> None:
        self._link: str | None = None
        self._url: str | None = None
        self._session: str | None = None
        self._expires_at: datetime | None = None
        self._deadline = 0.0
        self._wrong = 0

    def _seconds_left(self) -> int:
        """Whole seconds until everything stops working. Call with the lock held."""
        if self._expires_at is None:
            return 0
        # The steady clock can pause while a laptop sleeps, and the other one can be set back.
        left = min(
            self._deadline - time.monotonic(),
            (self._expires_at - datetime.now(UTC)).total_seconds(),
        )
        if left <= 0:
            self._forget()
            return 0
        return max(1, int(left))

    def _signed_in(self, request: Request) -> int:
        """Seconds left for the phone that opened the link, or 0 for anyone else."""
        with self._lock:
            left = self._seconds_left()
            return left if secret_matches(request.cookies.get(COOKIE), self._session) else 0

    def _require(self, request: Request) -> int:
        if request.method != "GET":
            origin = request.headers.get("origin")
            if origin and origin != f"{request.url.scheme}://{request.headers.get('host')}":
                raise Refused("Foreign Origin is not allowed")
            if request.headers.get("sec-fetch-site", "same-origin").lower() != "same-origin":
                raise Refused("Cross-site requests are not allowed")
        left = self._signed_in(request)
        if not left:
            raise Closed(CLOSED)
        return left

    def _spend(self, supplied: str) -> tuple[str, int] | None:
        """Use the link once. Returns the phone's cookie and how long it lasts."""
        with self._lock:
            left = self._seconds_left()
            if not left or self._link is None or not supplied:
                return None
            if not secret_matches(supplied, self._link):
                self._wrong += 1
                if self._wrong >= MAX_WRONG:
                    self._forget()
                return None
            self._link = self._url = None
            self._session = secrets.token_urlsafe(32)
            return self._session, left

    # --- For the phone ----------------------------------------------------------------------------

    def _open_link(self, request: Request, t: str = "") -> Response:
        if self._signed_in(request):  # Safari may load a page twice; the same phone may return
            return RedirectResponse("/phone", status_code=303)
        spent = self._spend(t)
        if spent is None:
            return closed_page()
        self.sharing.app.state.activity.changed()
        response = RedirectResponse("/phone", status_code=303)
        response.set_cookie(
            COOKIE,
            spent[0],
            max_age=spent[1],
            path="/",
            secure=True,
            httponly=True,
            samesite="strict",
        )
        return response

    def _page(self, request: Request) -> Response:
        if not self._signed_in(request):
            return closed_page()
        return HTMLResponse((UI / "phone.html").read_bytes())

    def _asset(self, name: str) -> Response:
        if name not in ASSETS:
            raise NotFound("Not found")
        return Response((UI / name).read_bytes(), media_type=ASSETS[name])

    def _keys(self, request: Request) -> Response:
        """What the list shows. Values are not part of it."""
        left = self._require(request)
        library = self.sharing.app.state.library
        keys = [{name: key[name] for name in SHOWN} for key in library.all_keys()]
        return JSONResponse(
            {
                "keys": sorted(keys, key=lambda key: key["label"].lower()),
                "owners": library.owners(),
                "computer": device_name(library.store),
                "seconds_left": left,
            }
        )

    def _value(
        self, request: Request, identifier: Annotated[int, PathValue(ge=1, le=2**63 - 1)]
    ) -> Response:
        """One value, after a tap on that key."""
        self._require(request)
        return JSONResponse({"value": self.sharing.app.state.library.reveal(identifier)})

    async def _send(self, request: Request) -> Response:
        """Save what the phone sent: a key, a ``NAME=value`` line or several lines."""
        self._require(request)  # before reading, so a stranger cannot fill the memory
        content = bytearray()
        async for chunk in request.stream():
            content += chunk
            if len(content) > MAX_BODY:
                raise LibraryError("That text is too long.")
        try:
            sent = Sent.model_validate_json(bytes(content))
        except ValidationError:
            raise LibraryError(NOT_ALLOWED) from None
        result = await run_in_threadpool(self._save, sent)
        return JSONResponse(result, status_code=201)

    def _save(self, sent: Sent) -> dict[str, Any]:
        state = self.sharing.app.state
        result = state.library.add_pasted(read_pasted(sent.text), sent.owner)
        state.activity.changed()
        return result
