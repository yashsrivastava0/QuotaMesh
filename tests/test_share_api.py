"""Share files through the dashboard, the desktop app and the command line."""

from __future__ import annotations

import base64
from contextlib import asynccontextmanager

import httpx
import pytest
from test_desktop import FakeShell
from test_library_api import client_for
from test_recognize import CLAUDE
from typer.testing import CliRunner

from quotamesh.app import create_app
from quotamesh.cli import app as cli
from quotamesh.library import Library
from quotamesh.scan import read_pasted
from quotamesh.store import Store

PASS = {"passphrase": "correct horse"}


@asynccontextmanager
async def signed_in(app):
    async with client_for(app) as client:
        await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
        yield client


def new_app(path):
    never = httpx.MockTransport(lambda r: pytest.fail("Nothing here may contact a provider"))
    return create_app(path, never, allow_test_host=True)


@pytest.fixture
async def mac(tmp_path):
    app = new_app(tmp_path / "mac")
    app.state.library.add_pasted(read_pasted(f"ANTHROPIC_API_KEY={CLAUDE}"), "Mine")
    async with signed_in(app) as client:
        yield client


@pytest.fixture
async def windows(tmp_path):
    async with signed_in(new_app(tmp_path / "windows")) as client:
        yield client


async def test_a_share_file_moves_keys_between_two_dashboards(mac, windows):
    file = await mac.post("/api/share/file", json=PASS)
    assert file.status_code == 200 and file.headers["cache-control"] == "no-store"
    assert ".qms" in file.headers["content-disposition"] and CLAUDE not in file.text
    body = {"content": base64.b64encode(file.content).decode()}
    wrong = await windows.post("/api/share/receive", json=body | {"passphrase": "wrong horse"})
    assert wrong.status_code == 400 and "Wrong passphrase" in wrong.json()["error"]["message"]
    done = await windows.post("/api/share/receive", json=body | PASS)
    assert done.json()["added"] == 1 and done.json()["from"]
    assert CLAUDE not in done.text
    keys = (await windows.get("/api/state")).json()["keys"]
    assert [(key["service"], key["owner"]) for key in keys] == [("anthropic", "Mine")]


async def test_bad_share_requests_are_refused_plainly(mac):
    for path, body, text in (
        ("file", {"passphrase": "short"}, "at least"),
        ("file", PASS | {"keys": [99]}, "no key"),
        ("receive", PASS | {"content": "%%%"}, "not a QuotaMesh share file"),
        ("receive", PASS | {"content": base64.b64encode(b"hello").decode()}, "not a QuotaMesh"),
    ):
        reply = await mac.post(f"/api/share/{path}", json=body)
        assert reply.status_code == 400 and text in reply.json()["error"]["message"]


async def test_only_the_browser_session_can_share(tmp_path):
    app = new_app(tmp_path)
    async with client_for(app) as client:
        client.headers["Authorization"] = "Bearer " + app.state.local_key
        assert (await client.get("/api/state")).status_code == 200
        for path in ("share/file", "share/receive", "sharing/pairing", "sharing/phone"):
            assert (await client.post(f"/api/{path}", json={})).status_code == 401, path
        assert (await client.get("/api/sharing/phone/qr.svg")).status_code == 401


async def test_the_demo_takes_no_real_keys(windows, tmp_path):
    windows._transport.app.state.demo_folder = tmp_path
    reply = await windows.post("/api/share/receive", json=PASS | {"content": "aGVsbG8="})
    assert reply.status_code == 400 and "demo" in reply.json()["error"]["message"]


async def test_the_desktop_app_saves_and_opens_share_files(mac, windows, tmp_path):
    assert (await mac.post("/api/desktop/share", json=PASS)).status_code == 404
    file = tmp_path / "keys.qms"
    mac._transport.app.state.desktop = FakeShell(save=file)
    windows._transport.app.state.desktop = FakeShell(save=file)
    assert (await mac.post("/api/desktop/share", json=PASS)).json() == {"saved": True}
    assert CLAUDE.encode() not in file.read_bytes()
    assert (await windows.post("/api/desktop/open-share", json=PASS)).json()["added"] == 1
    windows._transport.app.state.desktop = FakeShell()
    assert (await windows.post("/api/desktop/open-share", json=PASS)).json() == {"cancelled": True}
    file.unlink()
    windows._transport.app.state.desktop = FakeShell(save=file)
    assert (await windows.post("/api/desktop/open-share", json=PASS)).status_code == 400


def test_the_command_line_shares_and_receives(tmp_path, monkeypatch):
    run, file = CliRunner().invoke, tmp_path / "keys.qms"
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "mac"))
    Library(Store(tmp_path / "mac")).add_pasted(read_pasted(f"ANTHROPIC_API_KEY={CLAUDE}"))
    typed = PASS["passphrase"] + "\n"
    assert run(cli, ["share", str(file)], input=typed * 2).exit_code == 0
    assert run(cli, ["share", str(file)], input=typed * 2).exit_code == 1  # Never overwrites.
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "windows"))
    assert run(cli, ["receive", str(file)], input="wrong horse\n").exit_code == 1
    done = run(cli, ["receive", str(file)], input=typed)
    assert done.exit_code == 0 and "Added 1 key" in done.output and CLAUDE not in done.output
    assert len(Library(Store(tmp_path / "windows")).all_keys()) == 1
