"""Local API for looking after files and keys: check-ups, repairs, new keys and notices."""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from quotamesh import fill
from quotamesh.check import run_check
from quotamesh.library import LibraryError
from quotamesh.routes.library import NO_STORE, Body, signed_in

router = APIRouter(dependencies=[Depends(signed_in)])


# --- The files of a project -----------------------------------------------------------------


class Choice(Body):
    """One value: a saved key, its user name, what the example says, or typed text."""

    key: int | None = Field(None, ge=1)
    user: bool = False
    example: bool = False
    text: str | None = Field(None, max_length=20_000)


class Help(Body):
    action: Literal["fill", "restore", "repair", "ignore", "example", "copy"]
    file: str | None = Field(None, max_length=400)
    template: str | None = Field(None, max_length=400)
    values: dict[str, Choice] | None = Field(None, max_length=500)
    names: list[str] | None = Field(None, max_length=500)
    files: list[int] | None = Field(None, min_length=1, max_length=100)
    docker: bool | None = None
    version: str | None = Field(None, max_length=64)


@router.get("/api/projects/{identifier}/checkup")
def checkup(request: Request, identifier: int):
    """What is missing or odd in one project, read now. Names only, never a value."""
    library = request.app.state.library
    with library.scan_lock:
        return JSONResponse(fill.report(library, identifier), headers=NO_STORE)


@router.post("/api/projects/{identifier}/checkup")
def help_project(request: Request, identifier: int, body: Help):
    """Without a version, the lines that would change; with it, the change itself."""
    library = request.app.state.library
    options = body.model_dump(exclude_none=True, exclude={"action", "version"})
    with library.scan_lock:
        prepared = fill.prepare(library, identifier, body.action, options)
        if body.version is None:
            return JSONResponse(prepared.view(library), headers=NO_STORE)
        files = prepared.apply(library, body.version)
    request.app.state.activity.changed()
    return {"files": files}


# --- Keys that change -----------------------------------------------------------------------


class Successor(Body):
    value: str = Field(min_length=1, max_length=20_000)
    username: str | None = Field(None, max_length=400)


@router.post("/api/keys/{identifier}/successor", status_code=201)
async def add_successor(request: Request, identifier: int, body: Successor):
    """Save and check the key that takes over. The files change in a second step."""
    library = request.app.state.library
    new = await run_in_threadpool(library.add_successor, identifier, body.value, body.username)
    checks = await run_in_threadpool(library.checks_on)
    result = await run_check(request.app, new, manual=True) if checks else None
    state = result.state if result else None
    if checks and result is None:
        # The background may have been quicker. A rejected key must not go into a file.
        while new in request.app.state.checking:
            await asyncio.sleep(0.05)
        key = await run_in_threadpool(library.key, new)
        state = "rejected" if key["status"] == "INVALID" else None
    request.app.state.activity.changed()
    return {"id": new, "state": state}


@router.post("/api/keys/{identifier}/paid")
def just_paid(request: Request, identifier: int):
    """Credit was added, so look every two minutes for an hour."""
    request.app.state.library.just_paid(identifier)
    request.app.state.activity.changed()
    return {"saved": True}


# --- Notices --------------------------------------------------------------------------------


class Notice(Body):
    subject: str = Field(min_length=3, max_length=600, pattern=r"^[a-z]+:")
    off: bool = True


@router.post("/api/notices")
def wave_off(request: Request, body: Notice):
    """Hide one notice, or show it again. It also returns when its cause changes."""
    if not body.subject.isprintable():
        raise LibraryError("This notice cannot be hidden.")
    request.app.state.library.wave_off(body.subject, body.off)
    request.app.state.activity.changed()
    return {"saved": True}


@router.delete("/api/notices")
def show_all_again(request: Request):
    request.app.state.library.show_all_again()
    request.app.state.activity.changed()
    return {"saved": True}
