"""Sharing with the person's own devices: share files, paired computers and the phone page.

These routes are part of the dashboard on 127.0.0.1. What other devices can reach is a separate
listener: see :mod:`quotamesh.devices`.
"""

from __future__ import annotations

import base64
import binascii
import os

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from quotamesh import share
from quotamesh.library import LibraryError
from quotamesh.routes.desktop import desktop_app
from quotamesh.routes.library import NO_STORE, Body, in_browser, signed_in
from quotamesh.store import utc_now
from quotamesh.vault import MIN_PASSPHRASE, VaultError

MAX_FILE = 32 * 1024 * 1024
router = APIRouter(dependencies=[Depends(signed_in)])


class ShareFile(Body):
    passphrase: str = Field(max_length=1000)
    keys: list[int] | None = Field(None, min_length=1, max_length=10_000)


class Received(Body):
    content: str = Field(max_length=MAX_FILE * 4 // 3 + 4)
    passphrase: str = Field(max_length=1000)


class OpenShare(Body):
    passphrase: str = Field(max_length=1000)
    waiting: bool = False  # a file that the person opened with QuotaMesh


class Switch(Body):
    on: bool | None = None
    name: str | None = Field(None, max_length=200)


class Join(Body):
    address: str = Field(min_length=1, max_length=260)
    code: str = Field(min_length=1, max_length=40)


class Meet(Body):
    address: str = Field(min_length=1, max_length=260)


class Match(Body):
    number: str = Field(min_length=1, max_length=20)


# --- Share files ---------------------------------------------------------------------------


def _write(request: Request, body: ShareFile) -> bytes:
    if len(body.passphrase) < MIN_PASSPHRASE:
        raise LibraryError(f"Use at least {MIN_PASSPHRASE} characters.")
    return share.write_file(request.app.state.library, body.passphrase, body.keys)


def _receive(request: Request, content: bytes, passphrase: str) -> dict:
    if request.app.state.demo_folder:
        raise LibraryError("The demo is deleted when it stops, so it takes no real keys.")
    try:
        payload = share.read_file(content, passphrase)
    except VaultError as exc:
        raise LibraryError(str(exc)) from None
    result = share.merge(request.app.state.library, payload)
    request.app.state.activity.changed()
    return {"from": str(payload.get("from") or "")[:60]} | result


@router.post("/api/share/file", dependencies=[Depends(in_browser)])
def share_file(request: Request, body: ShareFile):
    """Download the chosen keys in one passphrase-protected file."""
    return Response(
        _write(request, body),
        media_type="application/octet-stream",
        headers=NO_STORE | {"Content-Disposition": 'attachment; filename="quotamesh-share.qms"'},
    )


@router.post("/api/share/receive", dependencies=[Depends(in_browser)])
def receive_file(request: Request, body: Received):
    """Add the keys of a share file from another device."""
    try:
        content = base64.b64decode(body.content, validate=True)
    except (binascii.Error, ValueError):
        raise LibraryError("This is not a QuotaMesh share file.") from None
    return _receive(request, content, body.passphrase)


@router.post("/api/desktop/share", dependencies=[Depends(in_browser)])
def save_share(request: Request, body: ShareFile):
    """Save a share file where the person chooses. Web views have no downloads."""
    desktop = desktop_app(request)
    content = _write(request, body)
    path = desktop.choose_save_file(f"quotamesh-share-{utc_now()[:10]}.qms")
    if path is None:
        return {"saved": False}
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
    except OSError:
        raise LibraryError("The share file could not be saved there.") from None
    desktop.saved_share(path)
    return {"saved": True}


@router.post("/api/desktop/send-share", dependencies=[Depends(in_browser)])
def send_share(request: Request):
    """Help send the share file saved last: AirDrop on a Mac, its folder on Windows."""
    return {"sent": desktop_app(request).send_share()}


@router.post("/api/desktop/open-share", dependencies=[Depends(in_browser)])
def open_share(request: Request, body: OpenShare):
    """Add the keys of a share file: the one that waits, or one chosen in the system's dialog."""
    desktop = desktop_app(request)
    path = desktop.take_share_file() if body.waiting else desktop.choose_share_file()
    if path is None:
        return {"cancelled": True}
    try:
        if path.stat().st_size > MAX_FILE:
            raise LibraryError("This is not a QuotaMesh share file.")
        content = path.read_bytes()
    except OSError:
        raise LibraryError("The file could not be read.") from None
    try:
        return _receive(request, content, body.passphrase)
    except LibraryError:
        if body.waiting:
            desktop.offer_share_file(path)  # For another try with the right passphrase.
        raise


# --- Paired computers and the phone --------------------------------------------------------


@router.post("/api/sharing", dependencies=[Depends(in_browser)])
async def switch(request: Request, body: Switch):
    sharing = request.app.state.sharing
    if body.name is not None:
        await sharing.rename(body.name)
    if body.on is not None:
        await sharing.switch(body.on)
    request.app.state.activity.changed()
    return {"saved": True}


@router.post("/api/sharing/pairing", dependencies=[Depends(in_browser)])
async def open_pairing(request: Request):
    """Show a code that lets one other computer pair with this one."""
    result = await request.app.state.sharing.open_pairing()
    request.app.state.activity.changed()
    return result


@router.delete("/api/sharing/pairing", dependencies=[Depends(in_browser)])
async def close_pairing(request: Request):
    await request.app.state.sharing.close_pairing()
    request.app.state.activity.changed()
    return {"closed": True}


@router.post("/api/sharing/join", dependencies=[Depends(in_browser)])
async def join(request: Request, body: Join):
    """Pair with the computer that shows this code."""
    result = await request.app.state.sharing.join(body.address, body.code)
    request.app.state.activity.changed()
    return result


@router.post("/api/sharing/meet", dependencies=[Depends(in_browser)])
async def meet(request: Request, body: Meet):
    """Ask a computer nearby to pair. Both then show the same number."""
    return await request.app.state.sharing.meet(body.address)


@router.post("/api/sharing/meet/confirm", dependencies=[Depends(in_browser)])
async def confirm_meet(request: Request, body: Match):
    """The person saw this number on both computers."""
    return await request.app.state.sharing.confirm(body.number)


@router.delete("/api/sharing/meet", dependencies=[Depends(in_browser)])
async def decline_meet(request: Request):
    """The numbers differ, or the person changed their mind. Ends it on both computers."""
    await request.app.state.sharing.decline()
    return {"stopped": True}


@router.post("/api/sharing/sync", dependencies=[Depends(in_browser)])
async def sync(request: Request):
    result = await request.app.state.sharing.sync()
    request.app.state.activity.changed()
    return result


@router.delete("/api/sharing/devices/{identifier}", dependencies=[Depends(in_browser)])
async def forget(request: Request, identifier: int):
    await request.app.state.sharing.forget(identifier)
    request.app.state.activity.changed()
    return {"removed": True}


@router.post("/api/sharing/phone", dependencies=[Depends(in_browser)])
async def open_phone(request: Request):
    """Open the phone page for a few minutes and give its link, shown as a QR code."""
    sharing = request.app.state.sharing
    if not sharing.on:
        await sharing.switch(True)
    addresses = await run_in_threadpool(sharing.addresses, True)
    if not addresses:
        raise LibraryError("This computer is not on a network. Join the phone's Wi-Fi first.")
    result = sharing.phone.open(addresses[0], sharing.port)
    request.app.state.activity.changed()
    return result


@router.delete("/api/sharing/phone", dependencies=[Depends(in_browser)])
def close_phone(request: Request):
    request.app.state.sharing.phone.close()
    request.app.state.activity.changed()
    return {"closed": True}


@router.delete("/api/sharing/phones/{identifier}", dependencies=[Depends(in_browser)])
def forget_phone(request: Request, identifier: int):
    """Disconnect a phone that stayed connected."""
    request.app.state.sharing.phone.forget(identifier)
    request.app.state.activity.changed()
    return {"removed": True}


@router.get("/api/sharing/phone/qr.svg", dependencies=[Depends(in_browser)])
def phone_code(request: Request):
    """The one-time link as a picture. Only the signed-in dashboard can load it."""
    phone = request.app.state.sharing.phone
    if not (phone.view() or {}).get("url"):
        raise LibraryError("Make a new code.")
    return Response(phone.qr_svg(), media_type="image/svg+xml", headers=NO_STORE)
