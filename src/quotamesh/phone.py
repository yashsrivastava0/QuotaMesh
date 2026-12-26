"""A page for the user's own phone: copy a key, or send one to this computer.

The computer shows a QR code. Scanning it opens the page once, on that phone only, over the
encrypted door that :mod:`quotamesh.devices` runs. The link and the page both stop working after
a few minutes, unless the person asks on the phone to keep it connected. Then the page opens
whenever sharing is on, until the phone is removed or was not used for 90 days. Only a keyed
digest of its cookie is saved. A value is sent only when someone asks for that key.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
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
from quotamesh.store import utc_now

UI = Path(__file__).parent / "ui" / "phone"
ASSETS = {"phone.css": "text/css", "phone.js": "text/javascript"}
# The prefix makes the browser refuse this cookie unless it came over HTTPS from this address.
COOKIE = "__Host-qm_phone"
MINUTES = 10
MAX_WRONG = 10  # wrong links before the real one stops working too
KEPT_DAYS = 90  # without use, before a kept phone has to scan a code again
MAX_PHONES = 10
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


@dataclass(frozen=True)
class Visitor:
    """The phone behind a request: one that just scanned the code, or a kept one."""

    token: str = field(repr=False)
    seconds_left: int | None = None  # None: it stays connected
    kept: int | None = None  # its row in paired_phones
    renew: bool = False  # not seen for a day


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


def phone_name(user_agent: str) -> str:
    """What to call a phone in the list. Browsers tell no more than this."""
    names = {"iPhone": "iPhone", "iPad": "iPad", "Android": "Android phone"}
    return next((name for word, name in names.items() if word in user_agent), "Phone")


def days_ago(days: float) -> str:
    """A moment as the database writes it. In UTC these texts sort like the times."""
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def closed_page() -> HTMLResponse:
    """What the phone sees when its link was used, replaced or is too old, or it was removed."""
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
        "<title>Not connected · QuotaMesh</title>"
        '<link rel="stylesheet" href="/phone/static/phone.css">'
        '</head><body><main class="closed"><h1>This phone is not connected</h1>'
        "<p>On your computer, open Devices in QuotaMesh, make a new code and scan it. "
        "A code works once and only for a few minutes.</p></main></body></html>",
        status_code=401,
    )


class Phone:
    """One link and one visiting phone at a time, and the phones that stay connected.

    Used from several threads, so changes to the link and the visit take the lock.
    """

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
        add("/keep", self._keep, methods=["POST"])
        add("/leave", self._leave, methods=["POST"])

    @property
    def _store(self):
        return self.sharing.app.state.library.store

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

    def phones(self) -> list[dict[str, Any]]:
        """The phones that stay connected. Those not used for too long are dropped here."""
        with self._store.connection() as conn:
            query = "SELECT id,name,paired_at,seen_at FROM paired_phones ORDER BY id"
            rows = conn.execute(query).fetchall()
            if any(not days_ago(KEPT_DAYS) <= row["seen_at"] <= days_ago(-1) for row in rows):
                self._drop_old(conn)
                rows = conn.execute(query).fetchall()
        return [dict(row) for row in rows]

    def forget(self, identifier: int) -> None:
        """Remove a kept phone. A page it has open closes at its next request."""
        with self._store.connection() as conn:
            done = conn.execute("DELETE FROM paired_phones WHERE id=?", (identifier,))
        if not done.rowcount:
            raise NotFound("This phone is not connected any more.")

    @staticmethod
    def _drop_old(conn) -> None:
        conn.execute("DELETE FROM paired_phones WHERE seen_at<?", (days_ago(KEPT_DAYS),))
        # A clock that was far ahead must not keep an unused phone connected for longer.
        conn.execute(
            "UPDATE paired_phones SET seen_at=? WHERE seen_at>?", (days_ago(0), days_ago(-1))
        )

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

    def _digest(self, token: str) -> str:
        return self._store.vault.digest("phone:" + token)

    def _visitor(self, request: Request) -> Visitor | None:
        """The phone that opened the link or a kept one, and nothing for anyone else."""
        token = request.cookies.get(COOKIE)
        if not token:
            return None
        with self._lock:
            left = self._seconds_left()
            if secret_matches(token, self._session):
                return Visitor(token, left)
        with self._store.connection() as conn:
            row = conn.execute(
                "SELECT id,paired_at,seen_at FROM paired_phones WHERE token=? AND seen_at>=?",
                (self._digest(token), days_ago(KEPT_DAYS)),
            ).fetchone()
        if row is None:
            return None
        # The first time after keeping counts too, in case that answer never reached the phone.
        seen = row["seen_at"]
        renew = seen == row["paired_at"] or not days_ago(1) < seen < days_ago(-1)
        return Visitor(token, kept=row["id"], renew=renew)

    def _require(self, request: Request) -> Visitor:
        if request.method != "GET":
            origin = request.headers.get("origin")
            if origin and origin != f"{request.url.scheme}://{request.headers.get('host')}":
                raise Refused("Foreign Origin is not allowed")
            if request.headers.get("sec-fetch-site", "same-origin").lower() != "same-origin":
                raise Refused("Cross-site requests are not allowed")
        visitor = self._visitor(request)
        if visitor is None:
            raise Closed(CLOSED)
        return visitor

    @staticmethod
    def _set_cookie(response: Response, token: str, seconds: int) -> None:
        """Lax, so that it also comes along when the camera or a bookmark opens the page.

        Other sites still cannot use it: every change checks where the request came from.
        """
        response.set_cookie(
            COOKIE, token, max_age=seconds, path="/", secure=True, httponly=True, samesite="lax"
        )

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
        # Safari may load a page twice, and a kept phone needs no code: this one stays unused.
        if self._visitor(request):
            return RedirectResponse("/phone", status_code=303)
        spent = self._spend(t)
        if spent is None:
            return closed_page()
        self.sharing.app.state.activity.changed()
        response = RedirectResponse("/phone", status_code=303)
        self._set_cookie(response, *spent)
        return response

    def _page(self, request: Request) -> Response:
        if not self._visitor(request):
            return closed_page()
        return HTMLResponse((UI / "phone.html").read_bytes())

    def _asset(self, name: str) -> Response:
        if name not in ASSETS:
            raise NotFound("Not found")
        return Response((UI / name).read_bytes(), media_type=ASSETS[name])

    def _keys(self, request: Request) -> Response:
        """What the list shows. Values are not part of it."""
        visitor = self._require(request)
        library = self.sharing.app.state.library
        keys = [{name: key[name] for name in SHOWN} for key in library.all_keys()]
        response = JSONResponse(
            {
                "keys": sorted(keys, key=lambda key: key["label"].lower()),
                "owners": library.owners(),
                "computer": device_name(library.store),
                "seconds_left": visitor.seconds_left,
            }
        )
        if visitor.renew:
            with self._store.connection() as conn:
                conn.execute(
                    "UPDATE paired_phones SET seen_at=? WHERE id=?", (utc_now(), visitor.kept)
                )
            self._set_cookie(response, visitor.token, KEPT_DAYS * 86400)
            self.sharing.app.state.activity.changed()
        return response

    def _value(
        self, request: Request, identifier: Annotated[int, PathValue(ge=1, le=2**63 - 1)]
    ) -> Response:
        """One value, after a tap on that key."""
        self._require(request)
        return JSONResponse({"value": self.sharing.app.state.library.reveal(identifier)})

    async def _send(self, request: Request) -> Response:
        """Save what the phone sent: a key, a ``NAME=value`` line or several lines."""
        # Before reading, so a stranger cannot fill the memory.
        await run_in_threadpool(self._require, request)
        content = bytearray()
        async for chunk in request.stream():
            content += chunk
            if len(content) > MAX_BODY:
                raise LibraryError("That text is too long.")
        try:
            sent = Sent.model_validate_json(bytes(content))
        except ValidationError:
            raise LibraryError(NOT_ALLOWED) from None
        # Again, because the person may have removed this phone while the text was arriving.
        await run_in_threadpool(self._require, request)
        result = await run_in_threadpool(self._save, sent)
        return JSONResponse(result, status_code=201)

    def _save(self, sent: Sent) -> dict[str, Any]:
        state = self.sharing.app.state
        result = state.library.add_pasted(read_pasted(sent.text), sent.owner)
        state.activity.changed()
        return result

    def _keep(self, request: Request) -> Response:
        """Keep this phone connected. Asking twice changes nothing, so a lost answer does not matter."""
        visitor = self._require(request)
        if visitor.kept is None:
            self._save_phone(visitor.token, phone_name(request.headers.get("user-agent", "")))
            visitor = self._require(request)  # The computer may have closed the page just before.
            self.sharing.app.state.activity.changed()
        response = JSONResponse({"kept": True})
        self._set_cookie(response, visitor.token, KEPT_DAYS * 86400)
        return response

    def _save_phone(self, token: str, name: str) -> None:
        """Turn the running visit into a kept phone, which ends the visit and its QR code."""
        now = utc_now()
        with self._lock:
            if not self._seconds_left() or not secret_matches(token, self._session):
                return
            with self._store.connection() as conn:
                self._drop_old(conn)
                count = conn.execute("SELECT COUNT(*) FROM paired_phones").fetchone()[0]
                if count >= MAX_PHONES:
                    raise LibraryError(
                        f"{MAX_PHONES} phones are connected already. Remove one on your computer."
                    )
                conn.execute(
                    "INSERT INTO paired_phones(name,token,paired_at,seen_at) VALUES(?,?,?,?)",
                    (name, self._digest(token), now, now),
                )
            self._forget()

    def _leave(self, request: Request) -> Response:
        """Disconnect this phone, asked for on the phone itself."""
        visitor = self._require(request)
        with self._lock:
            if secret_matches(visitor.token, self._session):
                self._forget()
        with self._store.connection() as conn:
            conn.execute("DELETE FROM paired_phones WHERE token=?", (self._digest(visitor.token),))
        self.sharing.app.state.activity.changed()
        response = JSONResponse({"left": True})
        response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="lax")
        return response
