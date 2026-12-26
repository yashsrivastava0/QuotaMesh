"""Native dialogs and clipboard for the desktop app's own window.

Web views have no reliable downloads or clipboard, so the app does these itself. Only the signed-in
window can call them, and in the browser version they do not exist.
"""

from __future__ import annotations

import os
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field

from quotamesh.envfile import assignment
from quotamesh.library import LibraryError, NotFound
from quotamesh.recovery import export
from quotamesh.routes.library import Body, Passphrase, in_browser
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


class CopyAs(Body):
    form: Literal["env"] | None = Field(None, alias="as")


@router.post("/keys/{identifier}/copy")
def copy_key(request: Request, identifier: int, body: CopyAs | None = None):
    """Copy a key, alone or as ``NAME=value``, without sending it to the page."""
    library = request.app.state.library
    text = library.reveal(identifier)
    if body and body.form == "env":
        name = library.env_name(identifier)
        if not name:
            raise LibraryError("This key has no variable name. Copy the value on its own.")
        text = assignment(name, text)
    desktop_app(request).copy(text)
    return {"copied": True}


@router.post("/recovery")
def save_recovery(request: Request, body: Passphrase):
    """Save the recovery file where the person chooses.

    Connect removes real keys from project files once a recovery file exists, so it counts as
    saved only after it is on disk.
    """
    if len(body.passphrase) < MIN_PASSPHRASE:
        raise LibraryError(f"Use at least {MIN_PASSPHRASE} characters.")
    path = desktop_app(request).choose_save_file(f"quotamesh-recovery-{utc_now()[:10]}.qmr")
    if path is None:
        return {"saved": False}
    store = request.app.state.store
    before = store.setting("recovery_saved_at")
    try:
        content = export(store, body.passphrase)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        store.set_setting("recovery_saved_at", before)
        raise LibraryError("The recovery file could not be saved there.") from None
    request.app.state.activity.changed()
    return {"saved": True}


@router.post("/restore")
def restore_recovery(request: Request):
    """Ask for a recovery file. QuotaMesh stops, adds its keys and starts again by itself."""
    desktop_app(request).restore()
    return {"asking": True}
