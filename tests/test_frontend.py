"""The dashboard page is private and strict; the demo is isolated and shows the real flow."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from quotamesh.app import create_app
from quotamesh.demo import create_demo
from quotamesh.envfile import parse_env
from quotamesh.routes.dashboard import PAGES
from quotamesh.routes.library import snapshot

STATIC = Path(__file__).parents[1] / "src" / "quotamesh" / "ui" / "static"


def client_for(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


async def test_pages_are_private_versioned_and_safe_under_a_strict_policy(tmp_path):
    """Only external scripts and one JSON data block; nothing inline, nothing from elsewhere."""
    app = create_app(
        tmp_path,
        httpx.MockTransport(lambda r: pytest.fail("Pages must not probe providers")),
        allow_test_host=True,
    )
    app.state.library.add_secret(
        name="</script><b>x", value="Tr0ub4dor&3", username=None, note=None, owner=None
    )
    async with client_for(app) as client:
        for path in PAGES:
            assert (await client.get(path)).status_code == 401
        await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
        for path in PAGES:
            response = await client.get(path)
            html = response.text
            assert response.status_code == 200 and html.count('aria-current="page"') == 1
            assert response.headers["cache-control"] == "no-store"
            policy = response.headers["content-security-policy"]
            assert "script-src 'self';" in policy and "unsafe" not in policy
            for tag in re.findall(r"<script\b[^>]*>", html, re.IGNORECASE):
                assert re.search(r'\bsrc="/static/', tag) or 'type="application/json"' in tag, tag
            assert not re.search(r"<[^>]*\sstyle\s*=|<[^>]*\son[a-z]+\s*=", html, re.IGNORECASE)
            assert "<style" not in html and "javascript:" not in html
            assert "</script><b>" not in html and "Tr0ub4dor" not in html
            for asset in re.findall(r'(?:src|href)="(/static/[^\"]+)"', html):
                assert re.search(r"\?v=[a-f0-9]{12}$", asset)
                assert (await client.get(asset)).status_code == 200


async def test_the_browser_stays_signed_in_after_a_restart(tmp_path):
    first = create_app(tmp_path, allow_test_host=True)
    async with client_for(first) as client:
        response = await client.get("/bootstrap", params={"token": first.state.bootstrap_token})
        assert "max-age=" in response.headers["set-cookie"].lower()
        cookies = client.cookies
    token = first.state.session_token
    first.state.store.close()
    assert token.encode() not in b"".join(p.read_bytes() for p in tmp_path.glob("*.db*"))
    second = create_app(tmp_path, allow_test_host=True)
    async with client_for(second) as client:
        client.cookies = cookies
        assert (await client.get("/")).status_code == 200


def test_bundled_scripts_avoid_html_injection_inline_styles_and_storage():
    scripts = sorted(STATIC.rglob("*.js"))
    assert {"core.js", "app.js", "home.js", "keys.js"} <= {path.name for path in scripts}
    for path in scripts:
        text = path.read_text(encoding="utf-8")
        for forbidden in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
            "new Function",
            "localStorage",
            "sessionStorage",
            "indexedDB",
            ".style.",
            "setAttribute('style'",
        ):
            assert forbidden not in text, (path.name, forbidden)


SHARED = ("core.js", "connect.js", "care.js")


def in_node(expression: str, zone: str = "UTC"):
    """Evaluate one expression with the page's shared code, at noon (UTC) on 24 December 2026."""
    if not (node := shutil.which("node")):
        pytest.skip("Node.js is not installed")
    script = (
        "globalThis.document = {getElementById: () => ({textContent: '{}'})};"
        "const clock = Date, now = Date.UTC(2026, 11, 24, 12);"
        "globalThis.Date = class extends clock {"
        "  constructor(...parts) { super(...(parts.length ? parts : [now])); }"
        "  static now() { return now; } };"
        + "".join((STATIC / name).read_text(encoding="utf-8") for name in SHARED)
        + f"\nconsole.log(JSON.stringify({expression}));"
    )
    done = subprocess.run(
        [node, "-"],
        check=False,
        input=script,
        env=os.environ | {"TZ": zone},
        capture_output=True,
        encoding="utf-8",
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.mark.parametrize("zone", ["UTC", "Asia/Kolkata", "America/Los_Angeles"])
def test_an_end_date_is_the_same_day_wherever_it_is_shown(zone):
    """A typed day is saved as the midnight after it; a service names a moment."""
    days = {
        "2026-12-30T00:00:00+00:00": ("Expires in 5 days", "2026-12-29"),
        "2026-12-26T00:00:00+00:00": ("Expires tomorrow", "2026-12-25"),
        "2026-12-25T10:00:00+00:00": ("Expires tomorrow", "2026-12-25"),
        "2026-12-25T00:00:00+00:00": ("Expires today", "2026-12-24"),
        "2026-12-24T00:00:00+00:00": ("Expired on Dec 23, 2026", "2026-12-23"),
    }
    shown = in_node(
        f"{json.dumps(list(days))}.map(ends => [QM.endText({{expires_at: ends, enabled: true}}),"
        " QM.lastDay(ends).toLocaleDateString('sv')])",
        zone,
    )
    assert [tuple(row) for row in shown] == list(days.values())


def test_what_needs_attention_comes_in_order_of_urgency():
    place = {"project": "shop", "project_id": 1, "file": ".env", "name": "KEY"}
    browser = place | {"browser": True}

    def key(number, state, service="claude", **more):
        return {
            "id": number,
            "label": f"{service} ({number})",
            "service": service,
            "service_name": service,
            "state": state,
            "owner": "Mine",
            "enabled": True,
            "expires_at": None,
            "places": [place],
            "elsewhere": [],
            "kind": "ai",
            "tags": [],
            "created_at": "2026-12-01T00:00:00+00:00",
        } | more

    keys = [
        key(1, "unchecked", "unknown"),
        key(2, "working"),
        key(3, "working", "github", expires_at="2027-01-03T10:00:00+00:00"),
        key(4, "working", "gitlab", expires_at="2026-12-28T10:00:00+00:00"),
        key(5, "blocked"),
        key(6, "no_credit"),
        key(7, "expired"),
        key(8, "rejected"),
        key(9, "no_credit", "openai"),  # nothing else can take over
        key(10, "rejected", places=[]),  # used nowhere
        key(11, "off"),
        key(12, "working", "tavily", replaced_at="2026-12-20T00:00:00+00:00", places=[]),
        key(13, "rejected", "tavily", replaced_at="2026-12-20T00:00:00+00:00", places=[]),
        key(14, "working", "exa", credit_ends_at="2027-01-10T00:00:00+00:00"),
        key(15, "working", "gemini", places=[browser]),
        key(16, "working", "maps", places=[browser], tags=["Public"]),
        key(17, "working", "deepl", credit={"remaining": 3, "limit": 100, "unit": "usd"}),
    ]
    lost = {"file": ".env", "versions": [{"id": 1, "names": ["A", "B"]}], "accident": True}
    gap = {"needed": ["NEW"], "preset": [], "newer": True, "exists": True}
    checkup = {"lost": [lost], "odd": [], "missing": [gap], "certificates": []}
    shop = {"id": 1, "name": "shop", "exists": True, "checkup": checkup, "ending_models": []}
    folders = [{"path": "/a", "exists": True}, {"path": "/b", "exists": False}]
    state = {"keys": keys, "folders": folders, "sync": {"problem": "The folder is gone"}}
    state |= {"projects": [shop], "waiting": [], "waved_off": []}
    show = (
        f"(QM.state = {json.dumps(state)}, QM.attention(QM.state).map(item => "
        "[item.kind, ...(item.keys || [item.key]).map(key => key?.id)]))"
    )
    assert in_node(show) == [
        ["folder", None],
        ["leak", 15],  # strangers can use it now
        ["key", 9],
        ["lost", None],
        *(["key", number] for number in (8, 7, 6, 5)),
        ["ending", 4, 3],
        ["sync", None],
        ["credit", 14],
        ["low", 17],
        ["old", 12],
        ["unknown", 1],
        ["missing", None],
    ]
    # What can wait is not in the number of the menu, and what was hidden is gone.
    assert (
        in_node(f"({show}, QM.attention(QM.state).filter(item => !QM.canWait(item)).length)") == 13
    )
    hide = "QM.state.waved_off = QM.attention(QM.state).map(item => item.subject).filter(Boolean)"
    left = in_node(f"({show}, {hide}, QM.attention(QM.state).map(item => item.kind))")
    assert "missing" not in left and "leak" not in left and left.count("key") == 5


async def test_the_page_starts_with_the_types_in_their_own_order(tmp_path):
    app = create_app(tmp_path, allow_test_host=True)
    async with client_for(app) as client:
        await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
        html = (await client.get("/keys")).text
        first = json.loads(re.search(r'id="state">(.*?)</script>', html, re.DOTALL)[1])
        later = (await client.get("/api/state")).json()
    assert first["kinds"] == later["kinds"]
    assert [first["kinds"][0]["id"], first["kinds"][-1]["id"]] == ["ai", "id"]


def test_asset_digest_is_computed_once_per_file_version(tmp_path, monkeypatch):
    from quotamesh.routes import dashboard

    static = tmp_path / "static"
    static.mkdir()
    asset = static / "probe.js"
    asset.write_text("'use strict';", encoding="utf-8")
    monkeypatch.setattr(dashboard, "UI", tmp_path)
    dashboard._asset_digest.cache_clear()
    first = dashboard.asset_url("probe.js")
    assert re.fullmatch(r"/static/probe\.js\?v=[a-f0-9]{12}", first)
    assert dashboard.asset_url("probe.js") == first
    assert dashboard._asset_digest.cache_info().hits == 1
    asset.write_text("'use strict'; // changed", encoding="utf-8")
    assert dashboard.asset_url("probe.js") != first
    dashboard._asset_digest.cache_clear()


@pytest.fixture
def demo(tmp_path):
    app = create_demo(tmp_path.resolve(), 8788)
    yield app
    app.state.store.close()


def test_demo_shows_every_state_and_a_connected_project(demo):
    state = snapshot(demo)
    assert state["demo"] and state["settings"]["autostart"] is None
    assert {"working", "no_credit", "limited", "unchecked"} <= {k["state"] for k in state["keys"]}
    projects = {project["name"]: project for project in state["projects"]}
    assert set(projects) == {"online-shop", "research-agent", "client-site", "blog"}
    assert projects["blog"]["owner"] is None  # so Home asks who pays
    agent = projects["research-agent"]
    assert {c["service"] for c in agent["connections"]} == {"gemini", "anthropic"}
    assert agent["usage"]["cost_usd"] > 0 and agent["usage"]["unknown_cost"] == 0
    assert {"empty", "connected", "switched"} <= {event["kind"] for event in state["events"]}


def test_demo_shows_accounts_ids_tags_and_another_device(demo):
    state = snapshot(demo)
    keys = {key["label"]: key for key in state["keys"]}
    assert {"Vercel · Project ID", "Vercel · Team ID", "Stripe · Public key"} <= keys.keys()
    github = keys["GitHub"]
    assert github["account"]["email"] == "dev@example.com" and github["expires_at"]
    assert github["tags"] == ["Office"] and keys["Groq"]["places"][0]["code"]
    assert state["elsewhere"][0]["project"] == "mobile-app"
    assert keys["Supabase"]["elsewhere"][0]["device"] == "Office PC"
    assert not state["sync"]["folder"]


def test_demo_shows_a_check_up_and_a_replaced_key(demo):
    state = snapshot(demo)
    found = {project["name"]: project["checkup"] for project in state["projects"]}
    assert found["blog"]["lost"][0]["accident"]
    assert found["online-shop"]["missing"][0]["needed"] == ["RESEND_API_KEY"]
    assert found["online-shop"]["open"] and found["online-shop"]["deployed"][0]["on"] == "Vercel"
    assert not any(checkup["overridden"] for checkup in found.values())
    assert [folder["name"] for folder in state["waiting"]] == ["online-shop-new-design"]
    keys = {key["label"]: key for key in state["keys"]}
    assert keys["Tavily (old)"]["replaced_at"] and keys["Claude (3)"]["credit_ends_at"]


def test_demo_keys_are_made_when_it_starts(demo, tmp_path):
    source = Path(create_demo.__code__.co_filename).read_text(encoding="utf-8")
    env = parse_env((tmp_path / "Projects/client-site/server/.env").read_bytes())
    assert env.entries.pop("SMTP_USER").value.reveal().endswith("@example.com")  # not a secret
    for entry in env.entries.values():
        value = entry.value.reveal()
        assert value not in source and value[-12:] not in source


async def test_demo_stays_inside_its_own_folder(demo, tmp_path):
    other = tmp_path / "real-project"
    other.mkdir()
    (other / ".env").write_text("OPENAI_API_KEY=untouched\n", encoding="utf-8")
    demo.state.session_token = "demo-session"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=demo), base_url="http://127.0.0.1:8788"
    ) as client:
        client.cookies.set("qm_session_8788", "demo-session")
        for path in (str(other), str(tmp_path / "Projects" / ".." / "real-project")):
            refused = await client.post("/api/folders", json={"paths": [path]})
            assert refused.status_code == 400
            assert "sample folder" in refused.json()["error"]["message"]
        assert (await client.post("/api/settings", json={"autostart": True})).status_code == 400
    assert [f["path"] for f in demo.state.library.folders()] == [str(tmp_path / "Projects")]
    assert os.environ["QUOTAMESH_KEYCHAIN"] == "off"
