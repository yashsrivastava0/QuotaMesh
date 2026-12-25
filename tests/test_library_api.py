"""The dashboard's local API and the folder watcher. Synthetic keys only."""

from __future__ import annotations

import asyncio
import os
import re

import httpx
import pytest
from test_library import SERPER, write
from test_recognize import CLAUDE, GOOGLE, fake

from quotamesh import monitor
from quotamesh.app import create_app
from quotamesh.recovery import restore
from quotamesh.store import Store


@pytest.fixture
def app(tmp_path):
    return create_app(
        tmp_path / "data",
        httpx.MockTransport(lambda r: pytest.fail("Nothing here may contact a provider")),
        allow_test_host=True,
    )


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "work"
    write(root / "shop/package.json", "{}")
    write(root / "shop/.env", f"ANTHROPIC_API_KEY={CLAUDE}\nSERPER_API_KEY={SERPER}\n")
    write(root / "blog/.env", f"GEMINI_API_KEY={GOOGLE}\n")
    return root


def client_for(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


@pytest.fixture
async def browser(app):
    async with client_for(app) as client:
        await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
        yield client


async def state(client):
    return (await client.get("/api/state")).json()


@pytest.mark.filterwarnings("ignore:Duplicate Operation ID")  # the proxy's one route
@pytest.mark.parametrize("who", ["stranger", "the printed key"])
async def test_every_route_needs_a_session(app, who):
    # `quotamesh key` is given to apps that call /v1, so it manages nothing.
    async with client_for(app) as stranger:
        if who != "stranger":
            stranger.headers["Authorization"] = "Bearer " + app.state.store.gateway_key()
        # The schema lists the routes of the included routers too; ``app.routes`` does not.
        paths = {p: m for p, m in app.openapi()["paths"].items() if p.startswith("/api/")}
        assert len(paths) > 30
        for path, methods in paths.items():
            for method in methods:
                url = re.sub(r"\{\w+\}", "1", path)
                response = await stranger.request(method, url, json={})
                assert response.status_code == 401, (method, path)


async def test_adding_a_folder_fills_the_dashboard(browser, folder):
    result = await browser.post("/api/folders", json={"paths": [str(folder)]})
    assert result.status_code == 201 and result.json()["new"] == 3
    data = await state(browser)
    assert [p["name"] for p in data["projects"]] == ["blog", "shop"]
    assert {k["service"] for k in data["keys"]} == {"anthropic", "serper", "gemini"}
    assert data["scan"] is None and data["folders"][0]["files"] == 2
    ids = [p["id"] for p in data["projects"]]
    assert (
        await browser.post("/api/projects/owner", json={"projects": ids, "owner": "Company"})
    ).status_code == 200
    data = await state(browser)
    assert {k["owner"] for k in data["keys"]} == {"Company"} and data["owners"] == ["Company"]
    again = await browser.post("/api/folders", json={"paths": [str(folder / "shop")]})
    assert again.status_code == 400 and "Already included" in again.json()["error"]["message"]
    assert (await browser.post("/api/scan", json={})).json()["new"] == 0
    removed = await browser.delete(f"/api/folders/{data['folders'][0]['id']}")
    assert removed.status_code == 200 and (await state(browser))["projects"] == []


async def test_values_leave_only_through_reveal_and_only_to_the_browser(app, browser):
    added = await browser.post("/api/keys", json={"text": f"ANTHROPIC_API_KEY={CLAUDE}"})
    key = added.json()["added"][0]
    assert added.status_code == 201 and CLAUDE not in added.text
    assert CLAUDE not in (await browser.get("/api/state")).text + (await browser.get("/")).text
    revealed = await browser.post(f"/api/keys/{key}/reveal", json={})
    assert revealed.json()["value"] == CLAUDE and revealed.headers["cache-control"] == "no-store"
    async with client_for(app) as program:
        program.headers["Authorization"] = "Bearer " + app.state.cli_key
        assert (await program.get("/api/state")).status_code == 200
        for path, body in (
            (f"/api/keys/{key}/reveal", {}),
            ("/api/recovery", {"passphrase": "correct horse"}),
            ("/api/recovery/saved", {"snapshot": "2999-01-01T00:00:00+00:00"}),
        ):
            assert (await program.post(path, json=body)).status_code == 401
    foreign = await browser.post(
        f"/api/keys/{key}/reveal", json={}, headers={"Origin": "http://evil.example"}
    )
    assert foreign.status_code == 403


async def test_keys_can_be_edited_and_removed(browser):
    key = (await browser.post("/api/keys", json={"text": fake("", 40)})).json()["added"][0]
    changes = {"service": "serper", "label": "Search", "owner": "Mine", "credit_usd": 12.5}
    assert (await browser.patch(f"/api/keys/{key}", json=changes)).status_code == 200
    saved = (await state(browser))["keys"][0]
    assert (saved["service"], saved["label"], saved["owner"]) == ("serper", "Search", "Mine")
    assert saved["credit"]["remaining"] == 12.5
    assert (await browser.patch(f"/api/keys/{key}", json={"credit_usd": None})).status_code == 200
    assert (await state(browser))["keys"][0]["credit"] is None
    assert (await browser.patch("/api/keys/999", json={"label": "x"})).status_code == 404
    assert (await browser.delete(f"/api/keys/{key}")).status_code == 200
    assert (await state(browser))["keys"] == []


async def test_rejected_input_is_never_repeated(browser):
    secret = "do-not-echo-" + "x" * 25_000
    response = await browser.post("/api/secrets", json={"name": "n", "value": secret})
    assert response.status_code == 400 and "do-not-echo" not in response.text
    response = await browser.post("/api/keys", json={"text": CLAUDE, CLAUDE: 1})
    assert response.status_code == 400 and CLAUDE not in response.text


async def test_recovery_file_downloads_and_restores(app, browser, tmp_path):
    await browser.post("/api/keys", json={"text": CLAUDE})
    assert (await browser.post("/api/recovery", json={"passphrase": "short"})).status_code == 400
    response = await browser.post("/api/recovery", json={"passphrase": "correct horse"})
    assert response.status_code == 200 and CLAUDE.encode() not in response.content
    assert "attachment" in response.headers["content-disposition"]
    # The server cannot know whether the download arrived, so the person says so.
    assert (await state(browser))["settings"]["recovery_saved_at"] is None
    url = "/api/recovery/saved"
    wrong = await browser.post(url, json={"snapshot": "2999-01-01T00:00:00+00:00"})
    assert wrong.status_code == 400
    assert (await state(browser))["settings"]["recovery_saved_at"] is None
    snapshot = {"snapshot": response.headers["x-recovery-snapshot"]}
    assert (await browser.post(url, json=snapshot)).status_code == 200
    assert (await state(browser))["settings"]["recovery_saved_at"] == snapshot["snapshot"]
    result = restore(tmp_path / "other", response.content, "correct horse")
    assert result["added"] == 1 and Store(tmp_path / "other").reveal(1) == CLAUDE


async def test_folder_browser_shows_names_only(browser, folder, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(folder.parent))
    monkeypatch.setenv("HOME", str(folder.parent))
    (folder.parent / "Desktop").mkdir()
    (folder / "node_modules").mkdir()
    home = (await browser.get("/api/browse")).json()
    assert home["path"] == str(folder.parent)
    assert [s["name"] for s in home["suggestions"]] == ["Desktop"]
    inside = (await browser.get("/api/browse", params={"path": str(folder)})).json()
    assert [f["name"] for f in inside["folders"]] == ["blog", "shop"]
    assert ".env" not in str(inside)
    assert (await browser.get("/api/browse", params={"path": "relative"})).status_code == 400


async def test_the_watcher_notices_changed_files_and_tells_the_dashboard(app, folder):
    library = app.state.library
    monitor.scan(app, [library.add_folder(str(folder))["id"]])
    watch = monitor.FileWatch(library)
    assert watch.check() == 0
    env = folder / "blog/.env"
    env.write_text(f"GEMINI_API_KEY={GOOGLE}\nTAVILY_API_KEY={fake('tvly' + '-', 32)}\n")
    os.utime(env, ns=(1, 1))
    assert watch.check() == 1 and watch.check() == 0
    assert {k["service"] for k in library.all_keys()} >= {"tavily", "gemini"}
    env.unlink()
    assert watch.check() == 1 and watch.check() == 0
    queue = app.state.activity.subscribe(asyncio.get_running_loop())
    await asyncio.to_thread(app.state.activity.changed)
    assert (await asyncio.wait_for(queue.get(), 2))["changed"]


async def test_the_background_loop_scans_at_start_and_survives_errors(app, folder, monkeypatch):
    library = app.state.library
    library.add_folder(str(folder))
    monkeypatch.setattr(monitor, "FILES_EVERY", 0.01)
    rounds = []
    monkeypatch.setattr(
        monitor.FileWatch, "check", lambda self: rounds.append(1) or 1 / (len(rounds) - 1)
    )
    task = asyncio.create_task(monitor.run(app))
    for _ in range(300):
        if len(rounds) >= 3:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    assert len(rounds) >= 3 and len(library.all_keys()) == 3
