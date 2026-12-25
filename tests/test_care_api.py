"""The dashboard's API for check-ups, new keys, notices and shares with a name."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from test_care import repository
from test_library import write
from test_library_api import app, browser, client_for, folder, state  # noqa: F401 - fixtures
from test_recognize import CLAUDE, OPENAI, fake

pytestmark = pytest.mark.usefixtures("home")
STRIPE = fake("sk" + "_live_", 30)


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setattr(Path, "home", lambda: path)
    return path


@pytest.fixture
async def shop(browser, tmp_path):  # noqa: F811
    root = tmp_path / "work/shop"
    write(root / ".env", f"OPENAI_API_KEY={OPENAI}\nNAME=\n")
    write(root / ".env.example", "OPENAI_API_KEY=\nNAME=\nSTRIPE_SECRET_KEY=\nPORT=3000\n")
    repository(root)
    reply = await browser.post("/api/folders", json={"paths": [str(tmp_path / "work")]})
    assert reply.status_code == 201
    return root


async def test_a_check_up_and_a_change_after_its_preview(browser, shop):  # noqa: F811
    await browser.post("/api/keys", json={"text": f"STRIPE_SECRET_KEY={STRIPE}"})
    view = (await state(browser))["projects"][0]
    assert view["checkup"]["missing"][0]["needed"] == ["STRIPE_SECRET_KEY"]
    assert "folders" not in view["checkup"]
    where = f"/api/projects/{view['id']}/checkup"
    report = await browser.get(where)
    assert report.headers["cache-control"] == "no-store"
    assert STRIPE not in report.text and OPENAI not in report.text
    choice = report.json()["missing"][0]["needed"][0]
    body = {"action": "fill", "file": ".env"}
    body["values"] = {choice["name"]: {"key": choice["keys"][0]["id"]}, "PORT": {"text": "4000"}}
    preview = await browser.post(where, json=body)
    assert STRIPE not in preview.text and "PORT=4000" in preview.text
    assert "STRIPE" not in (shop / ".env").read_text()  # nothing before the second step
    done = await browser.post(where, json=body | {"version": preview.json()["version"]})
    assert done.json() == {"files": 1}
    assert (shop / ".env").read_text().endswith(f"STRIPE_SECRET_KEY={STRIPE}\nPORT=4000\n")
    assert (await state(browser))["projects"][0]["checkup"]["missing"] == []
    late = await browser.post(where, json=body | {"version": "x"})
    assert late.status_code == 400


@pytest.mark.parametrize(
    "body",
    [
        {"action": "delete", "file": ".env"},
        {"action": "fill"},
        {"action": "fill", "file": ".env", "values": {"A": {"text": "1"}}, "root": "/"},
        {"action": "restore", "file": ".env", "names": ["A"]},
        {"action": "copy", "files": [1]},
        {"action": "repair", "file": "../x/.env"},
        {"action": "ignore", "file": ".env"},
    ],
)
async def test_odd_requests_get_a_clear_answer(browser, shop, body):  # noqa: F811
    reply = await browser.post("/api/projects/2/checkup", json=body)
    assert reply.status_code in {400, 422}, reply.text
    assert reply.json()["error"]["message"]


async def test_a_new_key_is_checked_and_takes_over(app, browser, shop):  # noqa: F811
    old = (await state(browser))["keys"][0]["id"]
    wrong = await browser.post(f"/api/keys/{old}/successor", json={"value": CLAUDE})
    assert wrong.status_code == 400 and "Claude" in wrong.json()["error"]["message"]
    fresh = fake("sk-" + "proj-", 90, "Zz9Yy8Xx7Ww6")
    refuse = httpx.MockTransport(lambda request: httpx.Response(401, json={"error": {}}))
    app.state.client = httpx.AsyncClient(transport=refuse)
    made = await browser.post(f"/api/keys/{old}/successor", json={"value": fresh})
    assert made.status_code == 201 and fresh not in made.text
    new = made.json()["id"]
    assert made.json()["state"] == "rejected"  # so the page can say it before a file changes
    plan = (await browser.get(f"/api/keys/{old}/replace", params={"key": new})).json()
    body = {"key": new, "version": plan["version"], "retire": True}
    assert (await browser.post(f"/api/keys/{old}/replace", json=body)).json()["retired"]
    keys = {k["id"]: k for k in (await state(browser))["keys"]}
    assert keys[old]["label"] == "OpenAI (old)" and keys[old]["replaced_at"]
    assert keys[new]["label"] == "OpenAI" and fresh in (shop / ".env").read_text()


async def test_dates_ways_to_sign_in_and_whom_a_key_was_given(browser):  # noqa: F811
    await browser.post("/api/keys", json={"text": OPENAI})
    changes = {"renew": "2030-03-01", "credit_ends": "2030-05-31", "sign_in": "GitHub"}
    assert (await browser.patch("/api/keys/1", json=changes)).is_success
    assert (await browser.post("/api/keys/1/paid")).is_success
    shared = await browser.post("/api/keys/share", json={"ids": [1], "person": " Anna "})
    assert shared.status_code == 200
    key = (await state(browser))["keys"][0]
    assert key["renew_at"].startswith("2030-03-02") and key["credit_ends_at"] > "2030-06-01"
    assert (key["sign_in"], key["given"][0]["person"]) == ("GitHub", "Anna")
    paid = datetime.fromisoformat(key["paid_at"])
    assert datetime.now(UTC) - paid < timedelta(minutes=1)
    assert key["billing_url"].startswith("https://platform.openai.com/") and key["credit_days"]
    bad = await browser.patch("/api/keys/1", json={"renew": "in spring"})
    assert bad.status_code == 400


async def test_a_notice_is_hidden_and_shown_again(browser):  # noqa: F811
    subject = {"subject": "missing:4:.env:STRIPE_SECRET_KEY"}
    assert (await browser.post("/api/notices", json=subject)).is_success
    assert (await state(browser))["waved_off"] == [subject["subject"]]
    assert (await browser.post("/api/notices", json=subject | {"off": False})).is_success
    assert (await state(browser))["waved_off"] == []
    for odd in ("", "x", "No:1", "a:" + "b" * 700, "key:\u202e1"):
        reply = await browser.post("/api/notices", json={"subject": odd})
        assert reply.status_code in {400, 422}, odd
    await browser.post("/api/notices", json=subject)
    assert (await browser.delete("/api/notices")).is_success
    assert (await state(browser))["waved_off"] == []


async def test_only_the_signed_in_person_changes_files(app, shop):  # noqa: F811
    async with client_for(app) as stranger:
        for path in ("/api/projects/2/checkup", "/api/keys/1/successor", "/api/notices"):
            assert (await stranger.post(path, json={})).status_code == 401, path
        assert (await stranger.get("/api/projects/2/checkup")).status_code == 401


async def test_nothing_secret_is_in_the_state(browser, shop):  # noqa: F811
    text = json.dumps(await state(browser))
    assert OPENAI not in text and OPENAI[10:40] not in text


async def test_a_new_key_waits_for_a_check_that_already_runs(app, browser, shop, monkeypatch):  # noqa: F811
    old = (await state(browser))["keys"][0]["id"]

    async def busy(app, identifier, *, manual=False):
        library = app.state.library
        app.state.checking.add(identifier)

        def refused():
            library.set_state(identifier, library.key(identifier)["digest"], "rejected", "auth")
            app.state.checking.discard(identifier)

        asyncio.get_running_loop().call_later(0.1, refused)

    monkeypatch.setattr("quotamesh.routes.care.run_check", busy)
    fresh = fake("sk-" + "proj-", 90, "Zz9Yy8Xx7Ww6")
    made = await browser.post(f"/api/keys/{old}/successor", json={"value": fresh})
    assert made.json()["state"] == "rejected"
