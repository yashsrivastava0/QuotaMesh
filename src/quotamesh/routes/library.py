"""Local API behind the dashboard: keys, projects, folders and settings.

Every reply is metadata. The only route that returns a secret is ``reveal``, which answers the
signed-in browser alone and is never cached.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections import deque
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from quotamesh import autostart, leftovers, monitor, wiring
from quotamesh.check import run_all, run_check
from quotamesh.library import LibraryError
from quotamesh.recovery import export, mark_saved
from quotamesh.scan import SKIPPED, read_pasted
from quotamesh.security import api_error, browser_authorized, management_authorized
from quotamesh.services import CATEGORIES, services
from quotamesh.store import utc_now
from quotamesh.sync import SHARED, CodeNeeded, likely_places, make_share, open_share
from quotamesh.vault import MIN_PASSPHRASE

NO_STORE = {"Cache-Control": "no-store"}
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
        "waiting": library.waiting(),
        "elsewhere": library.elsewhere(),
        "folders": library.folders(),
        "events": library.events(),
        "waved_off": library.waved_off(),
        "owners": library.owners(),
        "services": sorted(
            (
                {"id": s.id, "name": s.name, "kind": s.category, "switches": s.proxy is not None}
                for s in services().values()
            ),
            key=lambda s: s["name"].lower(),
        ),
        # A list, because the page sorts the names of an object and loses this order.
        "kinds": [{"id": kind, "name": name} for kind, name in CATEGORIES.items()],
        "scan": app.state.scan,
        "checking": sorted(app.state.checking),
        "settings": {
            "recovery_saved_at": store.setting("recovery_saved_at"),
            "vault": store.setting("vault_location"),
            "min_passphrase": MIN_PASSPHRASE,
            "checks_enabled": library.checks_on(),
            "paid_checks": store.setting("paid_checks", "1") == "1",
            "scan_code": store.setting("scan_code", "1") == "1",
            "notify": store.setting("notify", "1") == "1",
            # None until the person answered, so Home can ask once.
            "tool_files": {"1": True, "0": False}.get(store.setting("tool_files") or ""),
            "autostart": autostart.enabled() if autostart.supported() and not demo else None,
        },
        "sync": app.state.sync.view(),
        "demo": demo,
        "desktop": app.state.desktop.system if app.state.desktop else False,
    }


@router.get("/api/state")
def state(request: Request):
    return JSONResponse(snapshot(request.app), headers=NO_STORE)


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
    """Read all folders again, including code that did not change."""
    return monitor.scan(request.app, everything=True)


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


Tags = Annotated[list[Annotated[str, Field(max_length=60)]], Field(max_length=20)]
Chosen = Annotated[list[int], Field(min_length=1, max_length=2000)]


class Pasted(Body):
    text: str = Field(min_length=1, max_length=2_000_000)
    owner: str | None = Field(None, max_length=100)
    tags: Tags = []
    code: str | None = Field(None, max_length=60)


class Typed(Body):
    name: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=20_000)
    username: str | None = Field(None, max_length=400)
    site: str | None = Field(None, max_length=2000)
    note: str | None = Field(None, max_length=1000)
    owner: str | None = Field(None, max_length=100)
    tags: Tags = []


class KeyChanges(Body):
    label: str | None = Field(None, max_length=200)
    owner: str | None = Field(None, max_length=100)
    email: str | None = Field(None, max_length=400)
    site: str | None = Field(None, max_length=2000)
    password: str | None = Field(None, max_length=20_000)
    value: str | None = Field(None, max_length=20_000)
    tags: Tags | None = None
    expires: str | None = Field(None, max_length=40)
    renew: str | None = Field(None, max_length=40)
    credit_ends: str | None = Field(None, max_length=40)
    sign_in: str | None = Field(None, max_length=60)
    replaced: bool | None = None
    username: str | None = Field(None, max_length=400)
    note: str | None = Field(None, max_length=1000)
    service: str | None = Field(None, max_length=60)
    enabled: bool | None = None
    free: bool | None = None
    credit_usd: Money | None = None


class ManyChanges(Body):
    ids: Chosen
    owner: str | None = Field(None, max_length=100)
    enabled: bool | None = None
    renew: str | None = Field(None, max_length=40)
    add_tags: Tags | None = None
    remove_tags: Tags | None = None


class Some(Body):
    ids: Chosen


class Share(Some):
    person: str | None = Field(None, max_length=100)


class Shown(Body):
    text: str = Field(min_length=1, max_length=2_000_000)


@router.post("/api/keys", status_code=201)
def paste_keys(request: Request, body: Pasted):
    """Save a pasted key, ``NAME=value`` line, whole ``.env`` file, or a share with its code."""
    library = request.app.state.library
    if SHARED in body.text:
        if not body.code:
            raise LibraryError("This is a share from QuotaMesh. Enter its code as well.")
        result = open_share(library, body.text, body.code, body.owner)
    else:
        result = library.add_pasted(read_pasted(body.text), body.owner)
    if body.tags and result["added"]:
        library.update_keys(result["added"], {"add_tags": body.tags})
    request.app.state.activity.changed()
    return result


@router.post("/api/keys/change")
def update_keys(request: Request, body: ManyChanges):
    """The same change for several keys."""
    changes = body.model_dump(exclude_unset=True, exclude={"ids"})
    request.app.state.library.update_keys(body.ids, changes)
    request.app.state.activity.changed()
    return {"saved": True}


@router.post("/api/keys/remove")
def remove_keys(request: Request, body: Some):
    """Remove several keys. The ones a connected project needs stay."""
    kept = []
    for identifier in body.ids:
        try:
            request.app.state.library.remove_key(identifier)
        except LibraryError as exc:
            kept.append(str(exc))
    request.app.state.activity.changed()
    return {"removed": len(body.ids) - len(kept), "kept": sorted(set(kept))}


@router.post("/api/keys/env", dependencies=[Depends(in_browser)])
def keys_as_env(request: Request, body: Some):
    """Chosen keys as ``.env`` lines, after an explicit click. This is Reveal for several keys."""
    text = request.app.state.library.as_env(body.ids)
    return JSONResponse({"text": text}, headers=NO_STORE)


@router.post("/api/keys/share", dependencies=[Depends(in_browser)])
def share_keys(request: Request, body: Share):
    """Chosen keys as one encrypted text, and the code to give separately."""
    share = make_share(request.app.state.library, body.ids, body.person)
    request.app.state.activity.changed()
    return JSONResponse(share, headers=NO_STORE)


@router.post("/api/secrets", status_code=201)
def add_secret(request: Request, body: Typed):
    """Save something typed by hand, such as a website password."""
    library = request.app.state.library
    identifier = library.add_secret(**body.model_dump(exclude={"tags"}))
    if body.tags:
        library.update_keys([identifier], {"add_tags": body.tags})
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
    scan_code: bool | None = None
    notify: bool | None = None
    tool_files: bool | None = None
    autostart: bool | None = None


@router.post("/api/settings")
def save_settings(request: Request, body: Preferences):
    values = body.model_dump(exclude_none=True)
    if "autostart" in values:
        if request.app.state.demo_folder or not autostart.supported():
            raise LibraryError("Not available in the demo or on this system.")
        try:
            autostart.switch(values.pop("autostart"), request.url.port or 8787)
        except OSError:
            raise LibraryError("Your computer did not allow this change.") from None
    for name, value in values.items():
        request.app.state.store.set_setting(name, str(int(value)))
    library = request.app.state.library
    if "tool_files" in values and not request.app.state.demo_folder:
        with library.scan_lock:
            if values["tool_files"]:
                library.scan_tools()
            else:
                library.forget_tools()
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


@router.delete("/api/projects/{identifier}")
def forget_project(request: Request, identifier: int):
    """For a project whose folder is gone. Its kept files go too, its keys stay."""
    request.app.state.library.forget_project(identifier)
    request.app.state.activity.changed()
    return {"removed": True}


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
    retire: bool = False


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


class Ending(Body):
    leave: bool = False  # give up on lines that cannot be put back


@router.post("/api/projects/{identifier}/disconnect")
def disconnect_project(request: Request, identifier: int, body: Ending | None = None):
    """``left`` in the answer lists the lines to change by hand; Undo works again after that."""
    leave = body is not None and body.leave
    result = wiring.disconnect(request.app.state.library, identifier, leave=leave)
    request.app.state.activity.changed()
    return result


@router.get("/api/keys/{identifier}/replace")
def preview_replace(request: Request, identifier: int, key: int):
    """The exact lines that would hold another key instead."""
    library = request.app.state.library
    return wiring.plan_replace(library, identifier, key).view(library)


@router.post("/api/keys/{identifier}/replace")
def replace_key(request: Request, identifier: int, body: Replacement):
    library = request.app.state.library
    result = wiring.replace(library, identifier, body.key, body.version, retire=body.retire)
    request.app.state.activity.changed()
    return result


# --- Copies that were left behind ------------------------------------------------------------------


@router.post("/api/leftovers", dependencies=[Depends(in_browser)])
def find_leftovers(request: Request):
    """Look for saved keys in chats with AI assistants and command histories, after a press.

    The demo has its own made-up chats beside its projects and never reads the real ones.
    """
    home = request.app.state.demo_folder or Path.home()
    return JSONResponse(leftovers.search(request.app.state.library, home), headers=NO_STORE)


@router.post("/api/projects/{identifier}/history", dependencies=[Depends(in_browser)])
def find_in_history(request: Request, identifier: int):
    """Look for saved keys in the old commits of one project, after a press."""
    return JSONResponse(leftovers.history(request.app.state.library, identifier), headers=NO_STORE)


# --- Kept .env files -------------------------------------------------------------------------


class Target(Body):
    folder: str | None = Field(None, max_length=1000)


@router.get("/api/files/{identifier}/versions")
def file_versions(request: Request, identifier: int):
    return {"versions": request.app.state.library.file_versions(identifier)}


@router.post("/api/files/{identifier}/reveal", dependencies=[Depends(in_browser)])
def reveal_file(request: Request, identifier: int):
    """The text of one kept file after an explicit click."""
    file = request.app.state.library.kept_file(identifier)
    text = {"file": file["file"], "content": file["content"], "saved_at": file["saved_at"]}
    return JSONResponse(text, headers=NO_STORE)


@router.post("/api/files/{identifier}/create")
def create_file(request: Request, identifier: int, body: Target):
    """Create a kept file where it is missing. Files that exist are never changed."""
    library, demo = request.app.state.library, request.app.state.demo_folder
    if demo and body.folder and not Path(body.folder).resolve().is_relative_to(demo):
        raise LibraryError("The demo uses its own sample folder. Run `quotamesh start` for yours.")
    with library.scan_lock:
        path, disconnected = library.put_back(identifier, body.folder)
    request.app.state.activity.changed()
    return {"path": path, "disconnected": disconnected}


# --- Devices ---------------------------------------------------------------------------------


class SharedFolder(Body):
    folder: str = Field(min_length=1, max_length=1000)
    code: str | None = Field(None, max_length=60)


class DeviceName(Body):
    name: str = Field(max_length=100)


@router.get("/api/devices/places")
def device_places():
    """Folders on this computer that a sync service carries to other devices."""
    return {"places": likely_places(Path.home())}


@router.post("/api/devices", dependencies=[Depends(in_browser)])
def share_devices(request: Request, body: SharedFolder):
    """Start sharing through a folder. The code is shown once here, and again on request."""
    if request.app.state.demo_folder:
        raise LibraryError("The demo's made-up keys are not shared with other devices.")
    try:
        result = request.app.state.sync.start(body.folder, body.code)
    except CodeNeeded as exc:
        return JSONResponse({"needs_code": True, "message": str(exc)}, headers=NO_STORE)
    request.app.state.activity.changed()
    return JSONResponse(result, headers=NO_STORE)


@router.post("/api/devices/sync")
def sync_devices(request: Request):
    request.app.state.sync.run()
    request.app.state.activity.changed()
    return {"problem": request.app.state.store.setting("sync_problem")}


@router.post("/api/devices/code", dependencies=[Depends(in_browser)])
def device_code(request: Request):
    """The code for one more device."""
    return JSONResponse({"code": request.app.state.sync.code()}, headers=NO_STORE)


@router.post("/api/devices/name")
def name_device(request: Request, body: DeviceName):
    request.app.state.sync.rename(body.name)
    request.app.state.activity.changed()
    return {"saved": True}


@router.delete("/api/devices")
def leave_devices(request: Request):
    """Take this device out. Its keys stay here."""
    request.app.state.sync.stop()
    request.app.state.activity.changed()
    return {"removed": True}


# --- Recovery ------------------------------------------------------------------------------


class Passphrase(Body):
    passphrase: str = Field(max_length=1000)


@router.post("/api/recovery", dependencies=[Depends(in_browser)])
def recovery_file(request: Request, body: Passphrase):
    """Download every key in one passphrase-protected file."""
    if len(body.passphrase) < MIN_PASSPHRASE:
        raise LibraryError(f"Use at least {MIN_PASSPHRASE} characters.")
    taken = utc_now()
    content = export(request.app.state.store, body.passphrase)
    _offered(request).append(taken)
    return Response(
        content,
        media_type="application/octet-stream",
        headers=NO_STORE
        | {"Content-Disposition": 'attachment; filename="quotamesh-recovery.qmr"'}
        | {"X-Recovery-Snapshot": taken},
    )


def _offered(request: Request) -> deque[str]:
    """When the downloads of this run were taken, the last few of them."""
    state = request.app.state
    if not hasattr(state, "recovery_downloads"):
        state.recovery_downloads = deque(maxlen=20)
    return state.recovery_downloads


class Snapshot(Body):
    snapshot: str = Field(max_length=100)


@router.post("/api/recovery/saved", dependencies=[Depends(in_browser)])
def recovery_saved(request: Request, body: Snapshot):
    """The person saw the download arrive, which only they can know."""
    if body.snapshot not in _offered(request):
        raise LibraryError("Save the recovery file again.")
    mark_saved(request.app.state.store, body.snapshot)
    request.app.state.activity.changed()
    return {"saved": True}
