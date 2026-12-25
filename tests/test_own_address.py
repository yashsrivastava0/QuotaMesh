"""A key beside an address of its own, such as a company's AI gateway, goes nowhere else."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from test_accounts import only
from test_library import write
from test_library_api import client_for
from test_recognize import CLAUDE, fake
from test_sync import DEVICE
from test_wiring import SITE, project_with

from quotamesh import exchange, fill, wiring
from quotamesh.app import create_app
from quotamesh.library import Library, LibraryError
from quotamesh.scan import read_pasted
from quotamesh.store import Store

KEY = fake("sk-", 48)  # nothing in it says who made it
OTHER = fake("sk-", 48, "ZyXwVuTsRqPoNmLk0123456789")
CORP = "OPENAI_BASE_URL=https://llm.corp.example/v1\n"


@pytest.fixture
def library(tmp_path):
    library = Library(Store(tmp_path / "data"))
    library.store.set_setting("recovery_saved_at", "2999-01-01T00:00:00+00:00")
    return library


def scanned(library, root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        write(root / "app" / name, text)
    (root / "app/.git").mkdir(parents=True, exist_ok=True)
    folders = library.folders() or [library.add_folder(str(root))]
    library.scan_folder(folders[0]["id"])


def sent(library, key) -> bool:
    """Whether QuotaMesh would send a key anywhere, by a check or for a connected project."""
    project = {"id": 0, "owner": "Company"}
    library.update_key(key["id"], {"owner": "Company"})
    legacy = library.store.routing_snapshot(datetime.now(UTC), "default")[2]
    return bool(
        key["id"] in [c["id"] for c in legacy]  # the older qm/<name> routes
        or library.prepare_check(key["id"], manual=True)
        or key["id"] in library.checkable()
        or key["id"] in library.due_checks()
        or key["id"] in [k["id"] for k in library.keys_for(project, key["service"])]
    )


@pytest.mark.parametrize(
    "env,service",
    [
        (CORP + f"OPENAI_API_KEY={KEY}\n", "openai"),
        (f"OPENAI_API_KEY={KEY}\nOPENAI_API_BASE=http://localhost:4000\n", "openai"),
        (f"ANTHROPIC_BASE_URL=https://ai.corp.example\nANTHROPIC_AUTH_TOKEN={KEY}\n", "anthropic"),
        (f"OPENAI_ENDPOINT=http://10.0.0.5/v1\nOPENAI_KEY={KEY}\n", "openai"),
        # The format is certain, but people run these themselves, and their keys look alike.
        (
            f"GITLAB_URL=https://git.corp.example\nGITLAB_TOKEN={fake('glpat' + '-', 20)}\n",
            "gitlab",
        ),
        (
            f"GITHUB_API_URL=https://git.corp.example/api/v3\nGITHUB_TOKEN={fake('gh' + 'p_', 36)}\n",
            "github",
        ),
        (f"SENTRY_URL=https://errors.corp.example\nSENTRY_AUTH_TOKEN={fake('', 64)}\n", "sentry"),
        (f"LLM_BASE_URL=https://llm.corp.example\nLLM_API_KEY={KEY}\n", "unknown"),
    ],
)
def test_a_key_beside_an_address_of_its_own_is_never_sent(library, tmp_path, env, service):
    scanned(library, tmp_path / "work", {".env": env})
    key = only(library, service)
    assert key["state"] == "stored" and not key["checkable"]
    assert "address of its own" in key["reason"]
    assert not sent(library, key)


@pytest.mark.parametrize(
    "env,service",
    [
        (f"OPENAI_API_KEY={KEY}\n", "openai"),
        (f"OPENAI_BASE_URL=https://api.openai.com/v1\nOPENAI_API_KEY={KEY}\n", "openai"),
        (f"OPENAI_BASE_URL=https://eu.api.openai.com/v1\nOPENAI_API_KEY={KEY}\n", "openai"),
        (f"OPENAI_BASE_URL={SITE}/px/openai/v1\nOPENAI_API_KEY={KEY}\n", "openai"),
        (f"LLM_BASE_URL=https://api.deepseek.com/v1\nLLM_API_KEY={KEY}\n", "deepseek"),
        # A key of Anthropic's own shape is Anthropic's, whatever relays its calls.
        (f"ANTHROPIC_BASE_URL=https://ai.corp.example\nANTHROPIC_API_KEY={CLAUDE}\n", "anthropic"),
        (f"APP_URL=https://shop.example\nOPENAI_API_KEY={KEY}\n", "openai"),
    ],
)
def test_other_keys_are_checked_as_before(library, tmp_path, env, service):
    scanned(library, tmp_path / "work", {".env": env})
    key = only(library, service)
    assert key["checkable"] and "own" not in key["reason"] and sent(library, key)


def test_no_request_leaves_for_the_key_of_a_company_gateway(tmp_path):
    def forbidden(request):
        pytest.fail(f"A request went to {request.url.host}")

    app = create_app(tmp_path / "data", httpx.MockTransport(forbidden), allow_test_host=True)
    scanned(app.state.library, tmp_path / "work", {".env": CORP + f"OPENAI_API_KEY={KEY}\n"})

    async def run():
        async with client_for(app) as client:
            await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
            key = only(app.state.library, "openai")["id"]
            assert (await client.post(f"/api/keys/{key}/check", json={})).status_code < 500
            assert (await client.post("/api/check", json={})).status_code < 500

    import asyncio

    asyncio.run(run())


def test_a_saved_key_is_corrected_on_the_next_scan_and_freed_again(library, tmp_path):
    root = tmp_path / "work"
    scanned(library, root, {".env": f"OPENAI_API_KEY={KEY}\n"})
    identifier = only(library, "openai")["id"]
    # What an earlier version learned by sending it to OpenAI means nothing.
    with library.store.connection() as conn:
        conn.execute(
            "UPDATE credentials SET status='INVALID',status_reason='auth',checked_at='2026-01-01'"
        )
    scanned(library, root, {".env": CORP + f"OPENAI_API_KEY={KEY}\n"})
    key = only(library, "openai")
    assert (key["id"], key["state"], key["checkable"]) == (identifier, "stored", False)
    library.set_state(identifier, _digest(library, identifier), "rejected", "auth")
    assert only(library, "openai")["state"] == "stored"  # a check that was still running
    scanned(library, root, {".env": f"OPENAI_API_KEY={KEY}\n"})
    key = only(library, "openai")
    assert key["checkable"] and key["state"] == "unchecked" and identifier in library.due_checks()


def _digest(library, identifier):
    return library.key(identifier)["digest"]


@pytest.mark.parametrize("first", [".env", ".env.local"])
def test_one_file_with_an_address_of_its_own_is_enough(library, tmp_path, first):
    root = tmp_path / "work"
    plain, gateway = f"OPENAI_API_KEY={KEY}\n", CORP + f"OPENAI_API_KEY={KEY}\n"
    second = ".env.local" if first == ".env" else ".env"
    scanned(library, root, {first: gateway, second: plain})
    library.scan_folder(library.folders()[0]["id"])
    assert not only(library, "openai")["checkable"]
    # It stays so until no file says it any more.
    scanned(library, root, {first: plain})
    assert only(library, "openai")["checkable"]


def test_choosing_a_service_by_hand_does_not_send_it(library, tmp_path):
    scanned(
        library,
        tmp_path / "work",
        {".env": f"LLM_BASE_URL=https://llm.corp.example\nLLM_API_KEY={KEY}\n"},
    )
    identifier = only(library, "unknown")["id"]
    library.update_key(identifier, {"service": "openai"})
    key = only(library, "openai")
    assert not key["checkable"] and "address of its own" in key["reason"] and not sent(library, key)


def test_a_pasted_line_with_its_address_is_not_sent(library):
    library.add_pasted(read_pasted(CORP + f"OPENAI_API_KEY={KEY}\n"))
    key = only(library, "openai")
    assert not key["checkable"] and not sent(library, key)


def test_connect_and_other_projects_leave_the_gateway_key_alone(library, tmp_path):
    root = tmp_path / "work"
    identifier = project_with(library, root, {".env": CORP + f"OPENAI_API_KEY={KEY}\n"})
    library.add_pasted(read_pasted(f"OPENAI_API_KEY={OTHER}"), "Company")
    plan = wiring.plan_connect(library, identifier, SITE)
    assert not plan.changes and "points somewhere else" in plan.kept[0]["reason"]
    keys = {key["hint"][-4:]: key for key in library.all_keys()}
    gateway, ordinary = keys[KEY[-4:]], keys[OTHER[-4:]]
    assert gateway["own_address"] and not ordinary["own_address"]
    library.update_key(gateway["id"], {"owner": "Company"})
    with pytest.raises(LibraryError, match="address of its own"):
        wiring.plan_replace(library, ordinary["id"], gateway["id"])
    first = fill.candidates("OPENAI_API_KEY", [library.all_keys()[0]], "Company")
    assert not any(row["sure"] for row in first if row["id"] == gateway["id"])


def test_a_key_replaced_by_hand_stays_at_home(library, tmp_path):
    scanned(library, tmp_path / "work", {".env": CORP + f"OPENAI_API_KEY={KEY}\n"})
    old = only(library, "openai")["id"]
    new = library.add_successor(old, OTHER)
    view = next(k for k in library.all_keys() if k["id"] == new)
    assert view["own_address"] and not view["checkable"]


def test_other_devices_learn_that_a_key_stays_at_home(library, tmp_path):
    scanned(library, tmp_path / "work", {".env": CORP + f"OPENAI_API_KEY={KEY}\n"})
    there = Library(Store(tmp_path / "there"))
    exchange.join_device(there, DEVICE, exchange.collect_device(library))
    key = only(there, "openai")
    assert key["own_address"] and not key["checkable"] and not sent(there, key)
    # What this computer's own files say wins over what arrives.
    scanned(there, tmp_path / "other", {".env": f"OPENAI_API_KEY={KEY}\n"})
    assert only(there, "openai")["checkable"]
    exchange.join_device(there, DEVICE, exchange.collect_device(library))
    assert only(there, "openai")["checkable"]
