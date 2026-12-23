"""Local API behind the dashboard: keys, projects, folders and settings.

Every reply is metadata. The only route that returns a secret is ``reveal``, which answers the
signed-in browser alone and is never cached.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from quotamesh import monitor
from quotamesh.envfile import MAX_BYTES
from quotamesh.library import LibraryError
from quotamesh.recovery import export
from quotamesh.scan import SKIPPED, read_pasted
from quotamesh.security import browser_authorized, management_authorized
from quotamesh.services import CATEGORIES, services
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
    return {
        "keys": keys,
        "projects": library.projects(keys),
        "folders": library.folders(),
        "events": library.events(),
        "owners": library.owners(),
        "services": sorted(
            ({"id": s.id, "name": s.name, "kind": s.category} for s in services().values()),
            key=lambda s: s["name"].lower(),
        ),
        "kinds": CATEGORIES,
        "scan": app.state.scan,
        "settings": {
            "recovery_saved_at": store.setting("recovery_saved_at"),
            "vault": store.setting("vault_location"),
            "min_passphrase": MIN_PASSPHRASE,
        },
        "demo": getattr(app.state, "demo_mode", False),
    }


@router.get("/api/state")
def state(request: Request):
    return JSONResponse(snapshot(request.app), headers=NO_STORE)


# --- Folders -------------------------------------------------------------------------------


class FolderPaths(Body):
    paths: list[Annotated[str, Field(max_length=1000)]] = Field(min_length=1, max_length=20)


@router.post("/api/folders", status_code=201)
def add_folders(request: Request, body: FolderPaths):
    """Add folders and scan them. The dashboard follows progress while this runs."""
    library = request.app.state.library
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
