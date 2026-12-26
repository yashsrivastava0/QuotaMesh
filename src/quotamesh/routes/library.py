"""Local API behind the dashboard: keys, projects, folders and settings.

Every reply is metadata. The only route that returns a secret is ``reveal``, which answers the
signed-in browser alone and is never cached.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from quotamesh import __version__, autostart, monitor, wiring
from quotamesh.check import run_all, run_check
from quotamesh.envfile import MAX_BYTES
from quotamesh.library import CHOICES, LibraryError
from quotamesh.recovery import export
from quotamesh.scan import SKIPPED, read_pasted
from quotamesh.security import api_error, browser_authorized, management_authorized
from quotamesh.services import CATEGORIES, services
from quotamesh.vault import MIN_PASSPHRASE

NO_STORE = {"Cache-Control": "no-store"}
SPARK_DAYS = 14
SUGGESTED = (
    "Desktop",
    "OneDrive/Desktop",
    "Projects",
    "projects",
    "Code",
    "code",
    "dev",
    "source/repos",
    "repos",
    "git",
    "www",
    "Documents",
)


class Unauthorized(LibraryError):
    status = 401


def signed_in(request: Request) -> None:
    if not management_authorized(request):
        raise Unauthorized("Sign in again: run `quotamesh open`.")


def in_browser(request: Request) -> None:
    if not browser_authorized(request):
        raise Unauthorized("Only the signed-in dashboard can do this.")


router = APIRouter(dependencies=[Depends(signed_in)])
Money = Annotated[float, Field(ge=0, le=1_000_000, allow_inf_nan=False)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


def snapshot(app) -> dict:
    """Everything the dashboard shows, in one reply."""
    library = app.state.library
    keys = library.all_keys()
    store = library.store
    demo = app.state.demo_folder is not None
    return {
        "keys": keys,
        "projects": library.projects(keys),
        "folders": library.folders(),
        "events": library.events(),
        "owners": library.owners(),
        "services": sorted(
            (
                {"id": s.id, "name": s.name, "kind": s.category, "switches": s.proxy is not None}
                for s in services().values()
            ),
            key=lambda s: s["name"].lower(),
        ),
        "kinds": CATEGORIES,
        "scan": app.state.scan,
        "checking": sorted(app.state.checking),
        "settings": {
            "recovery_saved_at": store.setting("recovery_saved_at"),
            "vault": store.setting("vault_location"),
            "min_passphrase": MIN_PASSPHRASE,
            "checks_enabled": library.checks_on(),
            "paid_checks": store.setting("paid_checks", "1") == "1",
            "autostart": autostart.enabled() if autostart.supported() and not demo else None,
            **library.preferences(),
        },
        "sharing": app.state.sharing.view(),
        "version": __version__,
        "spark": [
            {name: day[name] for name in ("day", "requests", "cost_usd")}
            for day in library.usage_by_day(SPARK_DAYS)
        ],
        "demo": demo,
        "desktop": app.state.desktop.system if app.state.desktop else False,
    }


@router.get("/api/state")
def state(request: Request):
    return JSONResponse(snapshot(request.app), headers=NO_STORE)


@router.get("/api/activity")
def activity(request: Request, days: Annotated[int, Query(ge=1, le=90)] = 30):
    """Use over the last days, for the Activity page."""
    return JSONResponse(request.app.state.library.activity(days), headers=NO_STORE)


@router.get("/events")
async def events(request: Request):
    """Tell an open dashboard that something changed. Events carry no saved data."""
    feed = request.app.state.activity
    queue = feed.subscribe(asyncio.get_running_loop())
    if queue is None:
        return api_error(503, "Too many open dashboards", "subscriber_limit")

    async def stream():
        try:
            yield 'event: refresh\ndata: {"refresh":true}\n\n'
            while not await request.is_disconnected():
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                    if event is None:  # QuotaMesh is stopping
                        return
                    yield f"id: {event['id']}\nevent: activity\ndata: {json.dumps(event)}\n\n"
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            feed.subscribers.discard(queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers=NO_STORE | {"X-Accel-Buffering": "no"},
    )


# --- Folders -------------------------------------------------------------------------------


class FolderPaths(Body):
    paths: list[Annotated[str, Field(max_length=1000)]] = Field(min_length=1, max_length=20)


@router.post("/api/folders", status_code=201)
def add_folders(request: Request, body: FolderPaths):
    """Add folders and scan them. The dashboard follows progress while this runs."""
    library, demo = request.app.state.library, request.app.state.demo_folder
    if demo and not all(Path(path).resolve().is_relative_to(demo) for path in body.paths):
        # Connect would write a token into real files that stops working when the demo ends.
        raise LibraryError("The demo uses its own sample folder. Run `quotamesh start` for yours.")
    added = [library.add_folder(path)["id"] for path in body.paths]
    return monitor.scan(request.app, added)


@router.delete("/api/folders/{identifier}")
def remove_folder(request: Request, identifier: int):
    request.app.state.library.remove_folder(identifier)
    request.app.state.activity.changed()
    return {"removed": True}


@router.post("/api/scan")
def scan_now(request: Request):
    return monitor.scan(request.app)


def _children(path: Path) -> list[dict[str, str]]:
    found = []
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    hidden = entry.name.startswith((".", "$")) or entry.name.lower() in SKIPPED
                    if not hidden and entry.is_dir():
                        found.append({"name": entry.name, "path": entry.path})
                except OSError:
                    continue
    except OSError:
        raise LibraryError("That folder cannot be opened.") from None
    return sorted(found, key=lambda item: item["name"].lower())[:500]


@router.get("/api/browse")
def browse(path: str = ""):
    """Folder names for the folder picker; never file names or contents."""
    home = Path.home()
    folder = Path(path) if path else home
    if not folder.is_absolute() or not folder.is_dir():
        raise LibraryError("That folder does not exist.")
    parent = str(folder.parent) if folder.parent != folder else None
    drives = [f"{letter}:\\" for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"] if os.name == "nt" else []
    seen, suggestions = set(), []
    for name in SUGGESTED:
        candidate = home / name
        key = os.path.normcase(candidate)
        if key not in seen and candidate.is_dir():
            seen.add(key)
            suggestions.append({"name": name.split("/")[-1], "path": str(candidate)})
    return {
        "path": str(folder),
        "parent": parent,
        "folders": _children(folder),
        "drives": [drive for drive in drives if os.path.isdir(drive)],
        "suggestions": suggestions,
    }


# --- Keys ----------------------------------------------------------------------------------


class Pasted(Body):
    text: str = Field(min_length=1, max_length=MAX_BYTES)
    owner: str | None = Field(None, max_length=100)


class Typed(Body):
    name: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=20_000)
    username: str | None = Field(None, max_length=400)
    note: str | None = Field(None, max_length=1000)
    owner: str | None = Field(None, max_length=100)


class KeyChanges(Body):
    label: str | None = Field(None, max_length=200)
    owner: str | None = Field(None, max_length=100)
    username: str | None = Field(None, max_length=400)
    note: str | None = Field(None, max_length=1000)
    service: str | None = Field(None, max_length=60)
    enabled: bool | None = None
    free: bool | None = None
    credit_usd: Money | None = None
    pinned: bool | None = None


@router.post("/api/keys", status_code=201)
def paste_keys(request: Request, body: Pasted):
    """Save a pasted key, ``NAME=value`` line or whole ``.env`` file."""
    result = request.app.state.library.add_pasted(read_pasted(body.text), body.owner)
    request.app.state.activity.changed()
    return result


@router.post("/api/secrets", status_code=201)
def add_secret(request: Request, body: Typed):
    """Save something typed by hand, such as a website password."""
    identifier = request.app.state.library.add_secret(**body.model_dump())
    request.app.state.activity.changed()
    return {"added": [identifier], "existing": []}


@router.patch("/api/keys/{identifier}")
def update_key(request: Request, identifier: int, body: KeyChanges):
    request.app.state.library.update_key(identifier, body.model_dump(exclude_unset=True))
    request.app.state.activity.changed()
    return {"saved": True}


@router.delete("/api/keys/{identifier}")
def remove_key(request: Request, identifier: int):
    request.app.state.library.remove_key(identifier)
    request.app.state.activity.changed()
    return {"removed": True}


@router.post("/api/keys/{identifier}/reveal", dependencies=[Depends(in_browser)])
def reveal_key(request: Request, identifier: int):
    """Return one value after an explicit click. The browser session is required."""
    value = request.app.state.library.reveal(identifier)
    return JSONResponse({"value": value}, headers=NO_STORE)


# --- Checks --------------------------------------------------------------------------------


@router.post("/api/keys/{identifier}/check")
async def check_key(request: Request, identifier: int):
    """Check one key now. The dashboard shows the result from the refreshed state."""
    await run_in_threadpool(request.app.state.library.key, identifier)
    result = await run_check(request.app, identifier, manual=True)
    if result is None:
        raise LibraryError("This key cannot be checked, or a check is already running.")
    return {"state": result.state, "reason": result.reason}


@router.post("/api/check")
async def check_all(request: Request):
    """Check every key that can be checked. Results arrive in the dashboard one by one."""
    keys = await run_in_threadpool(request.app.state.library.checkable)
    await run_all(request.app, keys, manual=True)
    return {"checked": len(keys)}


class Preferences(Body):
    checks_enabled: bool | None = None
    paid_checks: bool | None = None
    autostart: bool | None = None
    theme: Literal[CHOICES["theme"]] | None = None
    accent: Literal[CHOICES["accent"]] | None = None
    keys_view: Literal[CHOICES["keys_view"]] | None = None
    keys_sort: Literal[CHOICES["keys_sort"]] | None = None
    reduce_glass: bool | None = None


@router.post("/api/settings")
def save_settings(request: Request, body: Preferences):
    values = body.model_dump(exclude_none=True)
    if "autostart" in values:
        if request.app.state.demo_folder or not autostart.supported():
            raise LibraryError("Only on Windows and in the Mac app, and not in the demo.")
        try:
            autostart.switch(values.pop("autostart"), request.url.port or 8787)
        except OSError:
            raise LibraryError("Your computer did not allow this change.") from None
    for name, value in values.items():
        text = value if isinstance(value, str) else str(int(value))
        request.app.state.store.set_setting(name, text)
    request.app.state.activity.changed()
    return {"saved": True}


# --- Projects ------------------------------------------------------------------------------


class ProjectChanges(Body):
    name: str | None = Field(None, max_length=200)
    owner: str | None = Field(None, max_length=100)
    paid_daily_cap_usd: Money | None = None
    paid_monthly_cap_usd: Money | None = None


class Owners(Body):
    projects: list[int] = Field(min_length=1, max_length=1000)
    owner: str | None = Field(None, max_length=100)


@router.patch("/api/projects/{identifier}")
def update_project(request: Request, identifier: int, body: ProjectChanges):
    request.app.state.library.update_project(identifier, body.model_dump(exclude_unset=True))
    request.app.state.activity.changed()
    return {"saved": True}


@router.post("/api/projects/owner")
def set_owner(request: Request, body: Owners):
    """Say who pays for several projects at once."""
    for identifier in body.projects:
        request.app.state.library.update_project(identifier, {"owner": body.owner})
    request.app.state.activity.changed()
    return {"saved": True}


def _site(request: Request) -> str:
    """The address this dashboard was opened at, always written as 127.0.0.1."""
    return f"http://127.0.0.1:{request.url.port or 80}"


class Version(Body):
    version: str = Field(max_length=64)


class Replacement(Version):
    key: int = Field(ge=1)


@router.get("/api/projects/{identifier}/connect")
def preview_connect(request: Request, identifier: int):
    """The exact lines Connect would change. Keys are shortened."""
    library = request.app.state.library
    plan = wiring.plan_connect(library, identifier, _site(request))
    view = plan.view(library, library.project(identifier)["path"])
    return view | {"needs_recovery": wiring.needs_recovery(library, plan.keys)}


@router.post("/api/projects/{identifier}/connect")
def connect_project(request: Request, identifier: int, body: Version):
    result = wiring.connect(request.app.state.library, identifier, _site(request), body.version)
    request.app.state.activity.changed()
    return result


@router.post("/api/projects/{identifier}/disconnect")
def disconnect_project(request: Request, identifier: int):
    result = wiring.disconnect(request.app.state.library, identifier)
    request.app.state.activity.changed()
    return result


@router.get("/api/keys/{identifier}/replace")
def preview_replace(request: Request, identifier: int, key: int):
    """The exact lines that would hold another key instead."""
    library = request.app.state.library
    return wiring.plan_replace(library, identifier, key).view(library)


@router.post("/api/keys/{identifier}/replace")
def replace_key(request: Request, identifier: int, body: Replacement):
    result = wiring.replace(request.app.state.library, identifier, body.key, body.version)
    request.app.state.activity.changed()
    return result


# --- Recovery ------------------------------------------------------------------------------


class Passphrase(Body):
    passphrase: str = Field(max_length=1000)


@router.post("/api/recovery", dependencies=[Depends(in_browser)])
def recovery_file(request: Request, body: Passphrase):
    """Download every key in one passphrase-protected file."""
    if len(body.passphrase) < MIN_PASSPHRASE:
        raise LibraryError(f"Use at least {MIN_PASSPHRASE} characters.")
    content = export(request.app.state.store, body.passphrase)
    request.app.state.activity.changed()
    return Response(
        content,
        media_type="application/octet-stream",
        headers=NO_STORE | {"Content-Disposition": 'attachment; filename="quotamesh-recovery.qmr"'},
    )
