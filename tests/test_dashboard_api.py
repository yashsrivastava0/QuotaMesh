"""Activity, preferences, pins and copy-as-``NAME=value``. Synthetic keys only."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise

import httpx
import pytest
from test_desktop import FakeShell
from test_library import SERPER, write
from test_recognize import CLAUDE, fake

from quotamesh import __version__
from quotamesh.app import create_app
from quotamesh.demo import create_demo
from quotamesh.envfile import assignment, assignments
from quotamesh.routes.dashboard import PAGES

EMPTY = {
    "requests": 0,
    "input_tokens": 0,
    "output_tokens": 0,
    "cost_usd": 0,
    "unknown_cost": 0,
}


@pytest.fixture
def app(tmp_path):
    return create_app(
        tmp_path / "data",
        httpx.MockTransport(lambda r: pytest.fail("Nothing here may contact a provider")),
        allow_test_host=True,
    )


@pytest.fixture
async def browser(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
        yield client


async def state(client):
    return (await client.get("/api/state")).json()


async def paste(client, text):
    return (await client.post("/api/keys", json={"text": text})).json()["added"][0]


def gapless(days, count):
    assert len(days) == count
    dates = [date.fromisoformat(day["day"]) for day in days]
    assert dates[-1] == datetime.now(UTC).date()
    assert all(later - earlier == timedelta(days=1) for earlier, later in pairwise(dates))


def attempt(store, when, **values):
    store.record_attempt(
        **{
            "ts": when.isoformat(),
            "request_id": when.isoformat(),
            "profile_id": 1,
            "profile_slug": "default",
            "attempt_idx": 1,
            "provider_id": "anthropic",
            "model": "claude-sonnet-5-6",
            "credential_id": None,
            "plan_type": "PAID",
            "credential_label": "Gone",
            "outcome": "OK",
            "streamed": 0,
        }
        | values
    )


def test_activity_is_the_third_page_from_the_end():
    assert list(PAGES.values()) == ["Home", "Keys", "Projects", "Activity", "Devices", "Settings"]


async def test_activity_with_nothing_to_show(browser):
    reply = await browser.get("/api/activity")
    assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
    data = reply.json()
    gapless(data["days"], 30)
    assert data["totals"] == EMPTY
    assert data["by_project"] == data["by_key"] == data["recent"] == []
    gapless((await browser.get("/api/activity?days=1")).json()["days"], 1)
    gapless((await browser.get("/api/activity?days=90")).json()["days"], 90)
    for days in ("0", "91", "week"):
        refused = await browser.get(f"/api/activity?days={days}")
        assert refused.status_code == 400
        assert refused.json()["error"]["code"] == "invalid_request"


async def test_activity_counts_what_fell_inside_the_window(app, browser):
    library, now = app.state.library, datetime.now(UTC)
    key = await paste(browser, CLAUDE)
    with library.store.connection() as conn:
        conn.execute("INSERT INTO project_profiles(id,name,slug) VALUES(1,'Default','default')")
    attempt(library.store, now - timedelta(days=40), credential_id=key, estimated_cost_usd=1.0)
    attempt(
        library.store,
        now - timedelta(seconds=1),
        credential_id=key,
        input_tokens=10,
        output_tokens=5,
        estimated_cost_usd=0.25,
    )
    attempt(library.store, now, outcome="UPSTREAM_ERROR", http_status=500)

    month = (await browser.get("/api/activity")).json()
    assert month["totals"] == {
        "requests": 2,
        "input_tokens": 10,
        "output_tokens": 5,
        "cost_usd": 0.25,
        "unknown_cost": 1,
    }
    assert [(row["id"], row["name"], row["requests"]) for row in month["by_project"]] == [
        (1, "Default", 2)
    ]
    assert [(row["id"], row["requests"], row["cost_usd"]) for row in month["by_key"]] == [
        (key, 1, 0.25)
    ]
    failed, worked = month["recent"]
    assert (failed["ok"], failed["status"], failed["cost_usd"]) == (False, 500, None)
    assert (failed["key_id"], failed["key_label"]) == (None, "Gone")
    assert (worked["ok"], worked["outcome"], worked["cost_usd"]) == (True, "OK", 0.25)
    assert (worked["project"], worked["service_name"], worked["status"]) == (
        "Default",
        "Claude",
        None,
    )
    quarter = (await browser.get("/api/activity?days=90")).json()
    assert quarter["totals"]["requests"] == 3 and quarter["totals"]["cost_usd"] == 1.25
    assert (await state(browser))["keys"][0]["usage"]["requests"] == 1  # the same 30 days


@pytest.fixture
def demo(tmp_path):
    app = create_demo(tmp_path.resolve(), 8788)  # runs its own event loop, so not in the test
    yield app
    app.state.store.close()


async def test_activity_of_the_demo(demo):
    demo.state.session_token = "demo-session"
    library = demo.state.library
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=demo), base_url="http://127.0.0.1:8788"
    ) as client:
        client.cookies.set("qm_session_8788", "demo-session")
        reply = await client.get("/api/activity?days=7")
        current = await state(client)
    data = reply.json()
    gapless(data["days"], 7)
    totals = data["totals"]
    assert totals["requests"] == sum(day["requests"] for day in data["days"]) >= 5
    assert totals["requests"] == len(data["recent"]) and totals["output_tokens"] > 0
    (agent,) = data["by_project"]
    assert agent["name"] == "research-agent" and agent["requests"] == totals["requests"]
    assert sum(row["requests"] for row in data["by_key"]) == totals["requests"]
    assert {row["service"] for row in data["by_key"]} == {"anthropic", "gemini"}
    assert [row["ts"] for row in data["recent"]] == sorted(
        (row["ts"] for row in data["recent"]), reverse=True
    )
    assert {True, False} == {row["ok"] for row in data["recent"]}  # one key ran out of quota
    project = next(p for p in current["projects"] if p["name"] == "research-agent")
    assert project["usage"]["requests"] == totals["requests"]
    shown = reply.text + json.dumps(current)
    assert library.project_token(agent["id"]) not in shown
    for key in current["keys"]:
        assert library.reveal(key["id"]) not in shown
    gapless(current["spark"], 14)
    assert current["spark"][-1]["requests"] == totals["requests"]


def test_a_project_with_a_limit_shows_what_it_spent(demo):
    library = demo.state.library

    def agent():
        return next(p for p in library.projects() if p["name"] == "research-agent")

    assert agent()["spent"] is None
    library.update_project(agent()["id"], {"paid_daily_cap_usd": 1.0})
    spent = agent()["spent"]
    assert spent == library.spent(agent()["id"])
    assert 0 < spent["daily"] <= spent["monthly"]


async def test_state_has_the_version_spark_and_default_preferences(browser):
    current = await state(browser)
    assert current["version"] == __version__
    gapless(current["spark"], 14)
    assert set(current["spark"][0]) == {"day", "requests", "cost_usd"}
    wanted = {
        "theme": "system",
        "accent": "blue",
        "reduce_glass": False,
        "keys_view": "list",
        "keys_sort": "status",
    }
    assert wanted.items() <= current["settings"].items()


async def test_preferences_are_saved_and_only_known_choices_are_taken(browser):
    chosen = {
        "theme": "dark",
        "accent": "graphite",
        "reduce_glass": True,
        "keys_view": "grid",
        "keys_sort": "used",
    }
    assert (await browser.post("/api/settings", json=chosen)).status_code == 200
    assert chosen.items() <= (await state(browser))["settings"].items()
    page = (await browser.get("/api/state")).json()
    assert page["settings"]["checks_enabled"] is True  # untouched by the others
    assert (await browser.post("/api/settings", json={"reduce_glass": False})).status_code == 200
    assert (await state(browser))["settings"]["reduce_glass"] is False
    for name in ("theme", "accent", "keys_view", "keys_sort"):
        refused = await browser.post("/api/settings", json={name: "mauve"})
        assert refused.status_code == 400, name
        assert refused.json()["error"]["code"] == "invalid_request"
    assert (await state(browser))["settings"]["theme"] == "dark"


async def test_keys_can_be_pinned_and_a_removed_key_loses_its_pin(app, browser):
    first = await paste(browser, CLAUDE)
    second = await paste(browser, f"SERPER_API_KEY={SERPER}")

    async def pins():
        return {key["id"] for key in (await state(browser))["keys"] if key["pinned"]}

    assert await pins() == set()
    for identifier in (first, second, second):
        reply = await browser.patch(f"/api/keys/{identifier}", json={"pinned": True})
        assert reply.status_code == 200
    assert await pins() == {first, second}
    await browser.patch(f"/api/keys/{first}", json={"pinned": False})
    assert await pins() == {second}
    assert (await browser.patch("/api/keys/999", json={"pinned": True})).status_code == 404
    assert (await browser.delete(f"/api/keys/{second}")).status_code == 200
    assert app.state.library.pinned() == set()


async def test_the_variable_name_of_a_key(browser, tmp_path):
    root = tmp_path / "work"
    write(root / "shop/.env", f"# OLD_KEY={CLAUDE}\nSUPPORT_CLAUDE_KEY={CLAUDE}\n")
    assert (await browser.post("/api/folders", json={"paths": [str(root)]})).status_code == 201
    await paste(browser, f"SERPER_API_KEY={SERPER}")
    await browser.post("/api/secrets", json={"name": "Mail box", "value": fake("", 24)})
    names = {key["service"]: key["env_name"] for key in (await state(browser))["keys"]}
    assert names == {
        "anthropic": "SUPPORT_CLAUDE_KEY",  # from its file, not the comment
        "serper": "SERPER_API_KEY",  # pasted, so the service's usual name
        "password": None,
    }


@pytest.mark.parametrize(
    "value",
    [
        "sk-proj-abc_DEF-123",
        "postgres://user:pass@host:5432/db?sslmode=require&x=1",
        "two words",
        "has # a hash",
        '"starts with a quote',
        "it's got $HOME and \\ in it",
        "both 'single' and \"double\" \\ quotes",
        "-----BEGIN KEY-----\nabc\n-----END KEY-----",
        "abc\\",
        r"p@ss\\word",
        "a#b",
        " lead",
        "trail ",
    ],
)
def test_a_copied_env_line_reads_back_as_the_same_value(value):
    [read] = assignments(assignment("NAME", value))
    assert (read.name, read.value.reveal()) == ("NAME", value)


@pytest.mark.parametrize("value", ["abc\\", r"p@ss\\word", "a&b?$c", "it's", ""])
def test_a_copied_env_line_stays_bare_without_spaces_hashes_or_a_leading_quote(value):
    assert assignment("NAME", value) == f"NAME={value}"


async def test_copy_as_env_in_the_desktop_app(app, browser):
    shell = app.state.desktop = FakeShell()
    key = await paste(browser, CLAUDE)
    password = fake("", 24)
    saved = await browser.post("/api/secrets", json={"name": "Mail", "value": password})
    url = f"/api/desktop/keys/{key}/copy"
    reply = await browser.post(url, json={"as": "env"})
    assert reply.status_code == 200 and CLAUDE not in reply.text
    assert (await browser.post(url, json={})).status_code == 200
    assert (await browser.post(url)).status_code == 200
    assert shell.copied == [f"ANTHROPIC_API_KEY={CLAUDE}", CLAUDE, CLAUDE]
    for body in ({"as": "json"}, {"other": 1}):
        assert (await browser.post(url, json=body)).status_code == 400
    nameless = f"/api/desktop/keys/{saved.json()['added'][0]}/copy"
    refused = await browser.post(nameless, json={"as": "env"})
    assert refused.status_code == 400 and password not in refused.text
    assert len(shell.copied) == 3
