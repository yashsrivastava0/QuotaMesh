"""The dashboard's API for tags, accounts, kept files, devices and shares."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_library import write
from test_library_api import app, browser, client_for, folder, state  # noqa: F401 - fixtures
from test_recognize import CLAUDE, OPENAI, fake

from quotamesh import monitor
from quotamesh.sync import FOLDER

pytestmark = pytest.mark.usefixtures("home")
STRIPE = fake("sk" + "_live_", 30)


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setattr(Path, "home", lambda: path)
    return path


async def post(client, path, **body):
    return await client.post(path, json=body)


async def key(client, service):
    return next(k for k in (await state(client))["keys"] if k["service"] == service)


async def test_an_account_is_entered_and_its_password_never_shown(browser):  # noqa: F811
    await post(browser, "/api/keys", text=OPENAI, owner="Company", tags=["Office"])
    saved = await key(browser, "openai")
    changes = {"email": "team@example.com", "password": "Tr0ub4dor&3", "expires": "2030-01-01"}
    assert (await browser.patch(f"/api/keys/{saved['id']}", json=changes)).status_code == 200
    text = (await browser.get("/api/state")).text
    assert "Tr0ub4dor" not in text and OPENAI not in text
    saved = await key(browser, "openai")
    assert (saved["email"], saved["tags"], saved["login"]["label"]) == (
        "team@example.com",
        ["Office"],
        "OpenAI login",
    )
    login = await browser.post(f"/api/keys/{saved['login']['id']}/reveal")
    assert login.json()["value"] == "Tr0ub4dor&3"
    bad = await browser.patch(f"/api/keys/{saved['id']}", json={"expires": "soon"})
    assert bad.status_code == 400 and "year-month-day" in bad.json()["error"]["message"]


async def test_several_keys_at_once(browser, folder):  # noqa: F811
    await post(browser, "/api/folders", paths=[str(folder)])
    ids = [k["id"] for k in (await state(browser))["keys"]]
    assert (await post(browser, "/api/keys/change", ids=ids, add_tags=["Office"])).is_success
    assert all(k["tags"] == ["Office"] for k in (await state(browser))["keys"])
    env = await post(browser, "/api/keys/env", ids=ids)
    assert f"ANTHROPIC_API_KEY={CLAUDE}\n" in env.json()["text"]
    assert env.headers["cache-control"] == "no-store"
    removed = await post(browser, "/api/keys/remove", ids=ids[:2])
    assert removed.json() == {"removed": 2, "kept": []}
    assert len((await state(browser))["keys"]) == 1


async def test_values_leave_only_through_the_signed_in_browser(app, browser):  # noqa: F811
    """The local API key can manage, but Reveal, .env lines, shares and codes need the page."""
    await post(browser, "/api/keys", text=OPENAI)
    async with client_for(app) as script:
        script.headers["Authorization"] = f"Bearer {app.state.local_key}"
        assert (await script.get("/api/state")).status_code == 200
        for path in ("/api/keys/env", "/api/keys/share"):
            assert (await post(script, path, ids=[1])).status_code == 401, path
        for path in ("/api/files/1/reveal", "/api/devices/code", "/api/keys/1/reveal"):
            assert (await script.post(path)).status_code == 401, path
        assert (await post(script, "/api/devices", folder="/tmp")).status_code == 401


async def test_a_share_is_opened_where_keys_are_pasted(browser):  # noqa: F811
    await post(browser, "/api/keys", text=OPENAI)
    saved = await key(browser, "openai")
    share = (await post(browser, "/api/keys/share", ids=[saved["id"]])).json()
    await browser.delete(f"/api/keys/{saved['id']}")
    missing = await post(browser, "/api/keys", text=share["text"])
    assert missing.status_code == 400 and "code" in missing.json()["error"]["message"]
    result = await post(
        browser, "/api/keys", text=share["text"], code=share["code"], owner="Mine", tags=["Client"]
    )
    assert len(result.json()["added"]) == 1
    saved = await key(browser, "openai")
    assert (saved["owner"], saved["tags"]) == ("Mine", ["Client"])


async def test_kept_files_are_shown_and_created_when_missing(browser, folder):  # noqa: F811
    await post(browser, "/api/folders", paths=[str(folder)])
    shop = (await state(browser))["projects"][1]
    file = shop["files"][0]
    assert (file["file"], file["missing"], file["versions"]) == (".env", False, 1)
    text = (await browser.post(f"/api/files/{file['id']}/reveal")).json()["content"]
    assert text == (folder / "shop/.env").read_bytes().decode()
    refused = await post(browser, f"/api/files/{file['id']}/create")
    assert refused.status_code == 400 and "already exists" in refused.json()["error"]["message"]
    (folder / "shop/.env").unlink()
    assert (await post(browser, f"/api/files/{file['id']}/create")).status_code == 200
    assert (folder / "shop/.env").read_bytes().decode() == text
    versions = (await browser.get(f"/api/files/{file['id']}/versions")).json()["versions"]
    assert len(versions) == 1
    assert (await browser.get("/api/files/99/versions")).status_code == 404


async def test_devices_are_set_up_from_the_dashboard(app, browser, home):  # noqa: F811
    cloud = home / "OneDrive"
    cloud.mkdir()
    places = (await browser.get("/api/devices/places")).json()["places"]
    assert places == [{"name": "OneDrive", "path": str(cloud)}]
    made = (await post(browser, "/api/devices", folder=str(cloud))).json()
    assert re.fullmatch(r"(\w{4}-){4}\w{4}", made["code"]) and not made["joined"]
    assert (await browser.post("/api/devices/code")).json()["code"] == made["code"]
    await post(browser, "/api/devices/name", name="Work PC")
    sync = (await state(browser))["sync"]
    assert sync["folder"] == str((cloud / FOLDER).resolve()) and sync["device"]["name"] == "Work PC"
    assert (await post(browser, "/api/devices/sync")).json() == {"problem": None}
    await browser.delete("/api/devices")
    assert (await state(browser))["sync"]["folder"] is None
    # The header stays, so the same folder now asks for the code.
    asked = (await post(browser, "/api/devices", folder=str(cloud))).json()
    assert asked["needs_code"] and "code" in asked["message"]
    joined = await post(browser, "/api/devices", folder=str(cloud), code=made["code"])
    assert joined.json() == {"joined": True, "code": None}


async def test_tool_files_are_asked_about_once(browser, home):  # noqa: F811
    write(home / ".zshrc", f"export OPENAI_API_KEY={OPENAI}\n")
    assert (await state(browser))["settings"]["tool_files"] is None
    await post(browser, "/api/settings", tool_files=True)
    data = await state(browser)
    assert data["settings"]["tool_files"] is True and data["projects"][0]["computer"]
    await post(browser, "/api/settings", tool_files=False)
    data = await state(browser)
    assert data["settings"]["tool_files"] is False and data["projects"] == []
    assert data["keys"][0]["places"][0]["gone"]


async def test_the_desktop_app_says_when_a_key_needs_its_owner(app, browser, monkeypatch):  # noqa: F811
    monkeypatch.setattr(monitor, "NEWS_EVERY", 0.01)
    said = asyncio.Queue()
    loop = asyncio.get_running_loop()
    notify = SimpleNamespace(notify=lambda text: loop.call_soon_threadsafe(said.put_nowait, text))
    app.state.desktop = notify
    await post(browser, "/api/keys", text=OPENAI)
    task = asyncio.create_task(monitor.watch_news(app))
    try:
        async with asyncio.timeout(5):
            await asyncio.sleep(0.1)
            app.state.library.event("empty", 1)
            assert await said.get() == "OpenAI has no credit."
        app.state.store.set_setting("notify", "0")
        app.state.library.event("rejected", 1)
        await asyncio.sleep(0.1)
        assert said.empty()
    finally:
        task.cancel()


async def test_other_devices_arrive_in_the_background(app, home, monkeypatch):  # noqa: F811
    monkeypatch.setattr(monitor, "DEVICES_EVERY", 0.01)
    rounds = []
    monkeypatch.setattr(app.state.sync, "run", lambda: rounds.append(1) or len(rounds) == 2)
    queue = app.state.activity.subscribe(asyncio.get_running_loop())
    task = asyncio.create_task(monitor.watch_devices(app))
    async with asyncio.timeout(5):
        await queue.get()
    task.cancel()
    assert len(rounds) >= 2
