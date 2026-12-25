"""Native dialogs and clipboard for the desktop app's own window.

Web views have no reliable downloads or clipboard, so the app does these itself. Only the signed-in
window can call them, and in the browser version they do not exist.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from contextlib import suppress

from fastapi import APIRouter, Depends, Request

from quotamesh import lists
from quotamesh.library import LibraryError, NotFound
from quotamesh.recovery import export
from quotamesh.routes.library import Passphrase, Shown, Some, in_browser
from quotamesh.routes.lists import Handover, Understood
from quotamesh.store import utc_now
from quotamesh.vault import MIN_PASSPHRASE


def desktop_app(request: Request):
    if request.app.state.desktop is None:
        raise NotFound("This is part of the desktop app.")
    return request.app.state.desktop


router = APIRouter(prefix="/api/desktop", dependencies=[Depends(in_browser), Depends(desktop_app)])


@router.post("/folder")
def choose_folder(request: Request):
    """Show the system's folder dialog. ``path`` is null when it was cancelled."""
    return {"path": desktop_app(request).choose_folder()}


@router.post("/keys/{identifier}/copy")
def copy_key(request: Request, identifier: int):
    """Copy a key without sending it to the page."""
    desktop_app(request).copy(request.app.state.library.reveal(identifier), secret=True)
    return {"copied": True}


class Copied(Shown):
    secret: bool = False  # a kept file, which leaves the clipboard again like a key


@router.post("/copy")
def copy_text(request: Request, body: Copied):
    """Copy text that the window already shows, such as a share or the devices' code."""
    desktop_app(request).copy(body.text, secret=body.secret)
    return {"copied": True}


@router.post("/env")
def copy_env(request: Request, body: Some):
    """Copy chosen keys as ``.env`` lines without sending them to the page."""
    desktop_app(request).copy(request.app.state.library.as_env(body.ids), secret=True)
    return {"copied": True}


def save_as(request: Request, name: str, content: Callable[[], bytes]) -> dict[str, bool]:
    """Ask for a place and write a file there that only this person can read."""
    path = desktop_app(request).choose_save_file(name)
    if path is None:
        return {"saved": False}
    try:
        data = content()
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            with suppress(OSError, AttributeError):  # some drives and Windows have no such modes
                os.fchmod(stream.fileno(), 0o600)  # an older file keeps its own mode otherwise
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        raise LibraryError("The file could not be saved there.") from None
    return {"saved": True}


@router.post("/calendar")
def save_calendar(request: Request):
    """Save the end dates, for the person's own calendar."""
    file = lists.calendar(request.app.state.library)
    return save_as(request, file.name, lambda: file.content)


@router.post("/handover")
def save_handover(request: Request, body: Handover):
    """Save the list for a client or a successor."""
    library = request.app.state.library
    file = lists.handover(library, body.project, body.owner, table=body.csv)
    return save_as(request, file.name, lambda: file.content)


@router.post("/passwords")
def save_passwords(request: Request, body: Understood):
    """Save every value in readable text, to move to a password manager."""
    body.confirmed()
    file = lists.passwords(request.app.state.library)
    return save_as(request, file.name, lambda: file.content)


@router.post("/recovery")
def save_recovery(request: Request, body: Passphrase):
    """Save the recovery file where the person chooses.

    Connect removes real keys from project files once a recovery file exists, so it counts as
    saved only after it is on disk.
    """
    if len(body.passphrase) < MIN_PASSPHRASE:
        raise LibraryError(f"Use at least {MIN_PASSPHRASE} characters.")
    store, name = request.app.state.store, f"quotamesh-recovery-{utc_now()[:10]}.qmr"
    before = store.setting("recovery_saved_at")
    try:
        result = save_as(request, name, lambda: export(store, body.passphrase))
    except LibraryError:
        store.set_setting("recovery_saved_at", before)
        raise
    request.app.state.activity.changed()
    return result


@router.post("/restore")
def restore_recovery(request: Request):
    """Ask for a recovery file. QuotaMesh stops, adds its keys and starts again by itself."""
    desktop_app(request).restore()
    return {"asking": True}
