"""Checking keys against stand-in services: states, balances, recharges and schedules."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from test_library_api import client_for
from test_recognize import CLAUDE, GOOGLE, HEX, OPENAI, fake

from quotamesh import monitor
from quotamesh.app import create_app
from quotamesh.check import cheapest, check_key, run_check, sign_aws
from quotamesh.scan import read_pasted
from quotamesh.services import services

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
TAVILY = fake("tvly" + "-", 32)
MODELS = {"data": [{"id": "claude-opus-5-6"}, {"id": "claude-haiku-5-5"}]}
NO_CREDIT = {
    "type": "error",
    "error": {
        "type": "invalid_request_error",
        "message": "Your credit balance is too low to access the Anthropic API.",
    },
}


def reply(status=200, body=None, **headers):
    return httpx.Response(status, json={} if body is None else body, headers=headers)


async def check(service, secret, handler, username=None, **options):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await check_key(client, services()[service], secret, username, now=NOW, **options)


@pytest.mark.parametrize(
    "service,body,remaining,limit,unit",
    [
        (
            "openrouter",
            {"data": {"limit": 20, "limit_remaining": 7.5, "usage": 12.5}},
            7.5,
            20,
            "usd",
        ),
        (
            "deepseek",
            {"balance_infos": [{"currency": "CNY", "total_balance": "110.00"}]},
            110,
            None,
            "CNY",
        ),
        ("moonshot", {"data": {"available_balance": 49.58}}, 49.58, None, "usd"),
        ("tavily", {"account": {"plan_usage": 250, "plan_limit": 1000}}, 750, 1000, "credits"),
        ("firecrawl", {"data": {"remainingCredits": 80, "planCredits": 500}}, 80, 500, "credits"),
        (
            "serpapi",
            {"total_searches_left": 5, "searches_per_month": 250},
            5,
            250,
            "searches",
        ),
        (
            "elevenlabs",
            {
                "character_count": 100,
                "character_limit": 10000,
                "next_character_count_reset_unix": 1798761600,
            },
            9900,
            10000,
            "characters",
        ),
        ("sendgrid", {"remain": 200, "total": 300}, 200, 300, "emails"),
    ],
)
async def test_balances_are_read_in_the_service_own_unit(service, body, remaining, limit, unit):
    secret = fake("SG" + ".", 32) if service == "sendgrid" else fake("", 32)

    def handler(request):
        assert request.method == "GET" and request.url.host == httpx.URL(url).host
        assert secret in str(request.headers.raw) + str(request.url)
        return reply(body=body)

    url = services()[service].check.url
    result = await check(service, secret, handler)
    assert result.state == "working"
    report = result.balance
    assert (report["remaining"], report["limit"], report["unit"]) == (remaining, limit, unit)
    assert result.next_check(NOW) == (NOW + timedelta(hours=6)).isoformat()


async def test_an_empty_balance_means_no_credit():
    body = {"data": {"limit": 20, "limit_remaining": 0}}
    result = await check("openrouter", "k" * 20, lambda r: reply(body=body))
    assert (result.state, result.reason) == ("no_credit", "balance")
    unlimited = {"data": {"limit": None, "limit_remaining": None}}
    result = await check("openrouter", "k" * 20, lambda r: reply(body=unlimited))
    assert result.state == "working" and result.balance is None


@pytest.mark.parametrize(
    "service,status,body,expected",
    [
        ("groq", 401, {"error": {"message": "Invalid API Key"}}, "rejected"),
        (
            "gemini",
            400,
            {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key."}},
            "rejected",
        ),
        ("gemini", 429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}}, "limited"),
        ("mistral", 402, {"message": "Payment required"}, "no_credit"),
        ("openai", 403, {"error": {"code": "unsupported_country_region_territory"}}, "blocked"),
        ("github", 503, {}, "unknown"),
        ("github", 302, {}, "unknown"),
        ("resend", 401, {"name": "restricted_api_key", "message": "only send emails"}, "working"),
        ("resend", 401, {"name": "missing_api_key", "message": "Missing API key"}, "rejected"),
    ],
)
async def test_replies_become_plain_states(service, status, body, expected):
    secret = fake("gh" + "p_", 36) if service == "github" else "k" * 30
    result = await check(service, secret, lambda r: reply(status, body))
    assert result.state == expected


async def test_network_trouble_and_odd_replies_change_nothing():
    def broken(request):
        raise httpx.ConnectError("offline")

    assert (await check("groq", "k" * 30, broken)).state == "unknown"
    odd = await check("groq", "k" * 30, lambda r: httpx.Response(200, text="<html>"))
    assert odd.state == "unknown"
    assert (await check("serper", "k" * 30, broken)).reason == "unsupported"
    assert (await check("groq", "bad\nkey", broken)).reason == "unsupported"


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (200, {"content": []}, "working"),
        (400, NO_CREDIT, "no_credit"),
        (402, {"error": {"type": "billing_error", "message": "x"}}, "no_credit"),
        (
            429,
            {
                "error": {
                    "type": "rate_limit_error",
                    "message": "Limit reached",
                    "details": {"error_code": "enforced_spend_limit_reached"},
                }
            },
            "no_credit",
        ),
        (429, {"error": {"type": "rate_limit_error", "message": "Slow down"}}, "limited"),
    ],
)
async def test_claude_credit_is_proven_with_one_token(status, body, expected):
    sent = []

    def handler(request):
        assert request.headers["authorization"] == "Bearer " + CLAUDE
        assert "x-api-key" not in request.headers and request.headers["anthropic-version"]
        if request.method == "GET":
            return reply(body=MODELS)
        sent.append(json.loads(request.content))
        return reply(status, body)

    assert (await check("anthropic", CLAUDE, handler, generate=True)).state == expected
    assert [(m["model"], m["max_tokens"]) for m in sent] == [("claude-haiku-5-5", 1)]
    sent.clear()
    assert (await check("anthropic", CLAUDE, handler)).state == "working"
    assert not sent  # Without permission only the free listing is used.


async def test_claude_and_openai_name_the_organization():
    """Neither tells an email address, but keys with the same ID belong to the same account."""
    uuid = "0f0e0d0c-1111-2222-3333-44445555abcd"

    def handler(request):
        if request.method == "GET":
            return reply(body=MODELS, **{"anthropic-organization-id": uuid})
        return reply(body={"error": None})

    for generate in (False, True):
        found = await check("anthropic", CLAUDE, handler, generate=generate)
        assert found.account == {"id": uuid, "name": "Organisation 5555abcd"}
    named = await check(
        "openai", OPENAI, lambda r: reply(body=MODELS, **{"openai-organization": "acme"})
    )
    assert named.account == {"id": "acme", "name": "Organisation acme"}
    assert (await check("openai", OPENAI, lambda r: reply(body=MODELS))).account is None


async def test_an_unusable_model_falls_through_to_the_next():
    tried = []

    def handler(request):
        if request.method == "GET":
            ids = ["gpt-6-luna", "gpt-5.4-nano", "text-embedding-3-small", "gpt-4o-mini-tts"]
            return reply(body={"data": [{"id": i} for i in ids]})
        tried.append(json.loads(request.content)["model"])
        if len(tried) == 1:
            return reply(404, {"error": {"code": "model_not_found", "message": "No access"}})
        return reply(429, {"error": {"code": "insufficient_quota", "message": "quota"}})

    assert (await check("openai", OPENAI, handler, generate=True)).state == "no_credit"
    assert tried == ["gpt-6-luna", "gpt-5.4-nano"]
    assert cheapest(services()["openai"].check, {"data": "odd"}) == []


def test_aws_signature_matches_the_published_example():
    """The "get-vanilla" case of the AWS Signature Version 4 test suite."""
    headers = sign_aws(
        "GET",
        "https://example.amazonaws.com/",
        b"",
        "AKIDEXAMPLE",
        "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
        datetime(2015, 8, 30, 12, 36, tzinfo=UTC),
        name="service",
    )
    assert headers["authorization"].endswith(
        "SignedHeaders=host;x-amz-date, "
        "Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31"
    )


async def test_aws_keys_use_an_identity_call():
    key_id = "AKIA" + "ABCDEFGHIJKLMNOP"

    def handler(request):
        assert request.method == "POST" and b"GetCallerIdentity" in request.content
        assert f"Credential={key_id}/20261223/us-east-1/sts/" in request.headers["authorization"]
        return httpx.Response(answers.pop(0), text=texts.pop(0))

    answers, texts = [200, 403, 500], ["<ok/>", "<Code>InvalidClientTokenId</Code>", ""]
    states = [(await check("aws", fake("", 40), handler, key_id)).state for _ in range(3)]
    assert states == ["working", "rejected", "unknown"]
    assert (await check("aws", fake("", 40), handler)).state == "unknown"


class Services:
    """A stand-in for every service, whose answers a test can change."""

    def __init__(self):
        self.credit = True
        self.valid = True
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if request.url.host == "api.anthropic.com":
            if not self.valid:
                return reply(401, {"error": {"type": "authentication_error"}})
            if request.method == "GET":
                return reply(body=MODELS)
            return reply() if self.credit else reply(400, NO_CREDIT)
        if request.url.host == "api.tavily.com":
            return reply(body={"account": {"plan_usage": 1, "plan_limit": 1000}})
        if request.url.host == "generativelanguage.googleapis.com":
            return reply(body={"models": []})
        pytest.fail(f"Unexpected request to {request.url.host}")


@pytest.fixture
def world():
    return Services()


@pytest.fixture
def app(tmp_path, world):
    return create_app(tmp_path / "data", httpx.MockTransport(world), allow_test_host=True)


def add(app, text):
    return app.state.library.add_pasted(read_pasted(text))["added"][0]


def view(app, identifier):
    return next(k for k in app.state.library.all_keys() if k["id"] == identifier)


def make_due(app):
    with app.state.store.connection() as conn:
        conn.execute("UPDATE credentials SET next_check_at='2020-01-01' WHERE next_check_at>''")


def kinds(app):
    return [e["kind"] for e in app.state.library.events()]


async def test_new_keys_are_checked_and_a_recharge_is_noticed(app, world):
    claude, tavily = add(app, CLAUDE), add(app, TAVILY)
    password = app.state.library.add_secret(
        name="Site", value="Tr0ub4dor&3", username=None, note=None, owner=None
    )
    world.credit = False
    assert await monitor.check_due(app) == 2
    assert view(app, claude)["state"] == "no_credit" and view(app, claude)["reason"]
    assert view(app, tavily)["credit"]["remaining"] == 999
    assert view(app, password)["state"] == "stored"
    assert await monitor.check_due(app) == 0  # Nothing is due again yet.
    wait = datetime.fromisoformat(view(app, claude)["next_check_at"]) - datetime.now(UTC)
    assert timedelta(minutes=29) < wait < timedelta(minutes=31)

    world.credit = True
    make_due(app)
    await monitor.check_due(app)
    assert view(app, claude)["state"] == "working"
    assert kinds(app)[:2] == ["recharged", "empty"]

    # The daily look at a working key is free: a listing, never a generation.
    world.requests.clear()
    make_due(app)
    await monitor.check_due(app)
    assert all(r.method == "GET" for r in world.requests) and len(world.requests) == 2
    world.valid = False
    make_due(app)
    await monitor.check_due(app)
    assert view(app, claude)["state"] == "rejected" and kinds(app)[0] == "rejected"


async def test_switching_checks_off_is_respected(app, world):
    claude = add(app, CLAUDE)
    async with client_for(app) as client:
        client.headers["Authorization"] = "Bearer " + app.state.local_key
        await client.post("/api/settings", json={"checks_enabled": False, "paid_checks": False})
        assert await monitor.check_due(app) == 0 and not world.requests
        # A click still works, without the paid part.
        result = await client.post(f"/api/keys/{claude}/check", json={})
        assert result.json()["state"] == "working"
        assert [r.method for r in world.requests] == ["GET"]
        await client.post("/api/settings", json={"paid_checks": True})
        assert (await client.post("/api/check", json={})).json() == {"checked": 1}
        assert [r.method for r in world.requests] == ["GET", "GET", "POST"]
        settings = (await client.get("/api/state")).json()["settings"]
        assert settings["paid_checks"] and not settings["checks_enabled"]
        assert (await client.post("/api/keys/99/check", json={})).status_code == 404


async def test_a_key_is_only_ever_sent_to_its_own_service(app, world):
    """A replaced or redirected key must not reach, or be judged by, the wrong place."""
    store = app.state.store
    local = store.add_credential(
        provider_id="groq",
        label="Stand-in",
        plan_type="FREE",
        base_url="http://127.0.0.1:9/v1",
        secret_value=fake("gsk" + "_", 40),
        env_name=None,
    )
    assert await run_check(app, local, manual=True) is None and not world.requests
    claude = add(app, CLAUDE)
    prepared = app.state.library.prepare_check(claude)
    app.state.library.remove_key(claude)
    from quotamesh.check import Result

    app.state.library.record_check(claude, prepared[4], Result("rejected", "auth"))
    assert kinds(app).count("rejected") == 0


async def test_keys_in_addresses_are_not_logged(caplog, tmp_path):
    secret = fake("", 64, HEX)
    app = create_app(
        tmp_path,
        httpx.MockTransport(lambda r: reply(body={"total_searches_left": 3})),
        allow_test_host=True,
    )
    with caplog.at_level(logging.INFO):
        key = add(app, f"SERPAPI_API_KEY={secret}")
        assert (await run_check(app, key)).state == "working"
    assert secret not in caplog.text


async def test_gemini_listing_uses_the_native_header(app, world):
    key = add(app, GOOGLE)
    assert (await run_check(app, key)).state == "working"
    assert world.requests[0].headers["x-goog-api-key"] == GOOGLE
    assert "authorization" not in world.requests[0].headers
