"""Connected projects: choosing, switching and forwarding, against stand-in services."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from test_library_api import client_for
from test_recognize import GOOGLE, fake

from quotamesh.app import create_app
from quotamesh.check import Result
from quotamesh.metering import Meter, Usage, cost, prices
from quotamesh.scan import read_pasted

ALPHABETS = ("Ab1Cd2Ef3Gh4Ij5", "Kl6Mn7Op8Qr9St0", "Uv1Wx2Yz3Ab4Cd5")
CLAUDES = [fake("sk-ant-" + "api03-", 93, a) + "AA" for a in ALPHABETS]
GOOGLES = [fake("AQ" + ".", 50, a) for a in ALPHABETS]
OPENAIS = [fake("sk-" + "proj-", 100, a) for a in ALPHABETS]
EMPTY = (400, {"error": {"type": "invalid_request_error", "message": "credit balance is too low"}})
REVOKED = (401, {"error": {"type": "authentication_error", "message": "invalid x-api-key"}})
SLOW = (429, {"error": {"type": "rate_limit_error", "message": "Slow down"}})
HELLO = {
    "type": "message",
    "model": "claude-haiku-4-5-20251001",
    "content": [{"type": "text", "text": "Hello"}],
    "usage": {"input_tokens": 1000, "output_tokens": 100},
}


class Upstream:
    """Answers per key; a key without an entry works."""

    def __init__(self):
        self.answers, self.requests, self.body = {}, [], HELLO

    def __call__(self, request):
        self.requests.append(request)
        key = self.key(request)
        answer = self.answers.get(key, (200, self.body))
        if isinstance(answer, httpx.Response):
            return answer
        if isinstance(answer, Exception):
            raise answer
        status, body, *headers = answer
        return httpx.Response(status, json=body, headers=headers[0] if headers else {})

    @staticmethod
    def key(request):
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
        return bearer or request.headers.get("x-api-key") or request.headers.get("x-goog-api-key")

    @property
    def used(self):
        return [self.key(r) for r in self.requests]


@pytest.fixture
def upstream():
    return Upstream()


@pytest.fixture
def app(tmp_path, upstream):
    return create_app(tmp_path / "data", httpx.MockTransport(upstream), allow_test_host=True)


@pytest.fixture
def library(app):
    return app.state.library


@pytest.fixture
def project(tmp_path, library):
    """A company project whose first Claude key is the one in its own file."""
    root = tmp_path / "work"
    (root / "shop").mkdir(parents=True)
    (root / "shop/.env").write_text(f"ANTHROPIC_API_KEY={CLAUDES[0]}\n")
    library.scan_folder(library.add_folder(str(root))["id"])
    identifier = library.projects()[0]["id"]
    library.update_project(identifier, {"owner": "Company"})
    return identifier


def add(library, value, owner="Company"):
    return library.add_pasted(read_pasted(value), owner)["added"][0]


def state(library, identifier):
    return next(k["state"] for k in library.all_keys() if k["id"] == identifier)


def kinds(library):
    return [e["kind"] for e in library.events()]


@pytest.fixture
async def call(app, library, project):
    token = library.project_token(project)
    async with client_for(app) as client:

        async def send(path="anthropic/v1/messages", body=None, **options):
            options.setdefault("headers", {"x-api-key": token})
            body = {"model": "claude-haiku-4-5", "messages": []} if body is None else body
            return await client.post("/px/" + path, json=body, **options)

        send.client, send.token = client, token
        yield send


# --- Forwarding ----------------------------------------------------------------------------


async def test_only_the_key_changes_on_the_way(app, call, upstream):
    content = b'{"model": "claude-haiku-4-5",  "messages": [], "unknown_field": 1.0}'
    response = await call.client.post(
        "/px/anthropic/v1/messages?beta=true",
        content=content,
        headers={
            "x-api-key": call.token,
            "authorization": "Bearer something-else",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "a,b",
            "content-type": "application/json",
            "cookie": "qm_session=private",
        },
    )
    assert response.status_code == 200 and response.json() == HELLO
    sent = upstream.requests[0]
    assert str(sent.url) == "https://api.anthropic.com/v1/messages?beta=true"
    assert sent.content == content and sent.headers["x-api-key"] == CLAUDES[0]
    assert sent.headers["anthropic-beta"] == "a,b" and sent.headers["host"] == "api.anthropic.com"
    assert "authorization" not in sent.headers and "cookie" not in sent.headers
    assert call.token not in str(sent.headers.raw) + str(sent.url)
    assert response.headers["x-quotamesh-key"] == "Claude"


@pytest.mark.parametrize(
    "place", [{"authorization": "Bearer {}"}, {"x-goog-api-key": "{}"}, {"query": "{}"}]
)
async def test_every_usual_place_for_a_key_works(library, call, upstream, place):
    add(library, GOOGLES[0])
    upstream.body = {"usageMetadata": {"promptTokenCount": 3}}
    name, form = next(iter(place.items()))
    value = form.format(call.token)
    path = "gemini/v1beta/models/gemini-3.6-flash:generateContent?alt=json"
    options = {"headers": {name: value}}
    if name == "query":
        path, options = f"{path}&key={value}", {"headers": {}}
    assert (await call(path, {}, **options)).status_code == 200
    sent = upstream.requests[0]
    assert upstream.used == [GOOGLES[0]] and call.token not in str(sent.url)
    assert str(sent.url).endswith("gemini-3.6-flash:generateContent?alt=json")
    # The same way in is the same way out, except that a key never travels in an address.
    expected = "authorization" if name == "authorization" else "x-goog-api-key"
    assert GOOGLES[0] in sent.headers[expected]


async def test_other_methods_encoded_paths_and_missing_versions(call, upstream):
    token = {"x-api-key": call.token}
    await call.client.get("/px/anthropic/v1/files/a%2Fb?limit=2", headers=token)
    await call.client.delete("/px/anthropic/v1/files/x", headers=token)
    await call("anthropic/messages")
    assert [(r.method, str(r.url)) for r in upstream.requests] == [
        ("GET", "https://api.anthropic.com/v1/files/a%2Fb?limit=2"),
        ("DELETE", "https://api.anthropic.com/v1/files/x"),
        ("POST", "https://api.anthropic.com/v1/messages"),
    ]


@pytest.mark.parametrize(
    "path",
    [
        "%6Fpenai%2F@evil.example/x",
        "openai%2F@evil.example/x",
        "openai%2Fv1/models",
        "%6F%70%65%6E%61%69/v1/models",
    ],
)
async def test_an_encoded_path_cannot_send_the_key_elsewhere(library, call, upstream, path):
    """The service is named plainly, so nothing after it can become part of the host."""
    add(library, OPENAIS[0])
    headers = {"authorization": "Bearer " + call.token}
    response = await call.client.get("/px/" + path, headers=headers)
    assert [r.url.host for r in upstream.requests] == []
    assert response.status_code == 404 and response.json()["error"]["type"] == "not_found"


async def test_strangers_are_refused(app, call, upstream):
    for headers in (
        {},
        {"x-api-key": "sk-qm-unknown"},
        {"authorization": "Bearer " + app.state.local_key},
    ):
        response = await call(headers=headers)
        assert response.status_code == 401
        assert response.json()["error"]["type"] == "authentication_error"
    assert (await call("serper/search")).status_code == 404
    assert (await call("nowhere/x")).status_code == 404
    foreign = {"x-api-key": call.token, "origin": "https://evil.example"}
    assert (await call(headers=foreign)).status_code == 403
    assert not upstream.requests


async def test_replies_keep_their_headers_and_addresses_stay_local(call, upstream):
    upstream.answers[CLAUDES[0]] = httpx.Response(
        200,
        json={},
        headers={
            "request-id": "abc",
            "set-cookie": "x=1",
            "x-upload-url": "https://api.anthropic.com/upload?id=1",
        },
    )
    response = await call()
    assert response.headers["request-id"] == "abc" and "set-cookie" not in response.headers
    assert response.headers["x-upload-url"] == "http://testserver/px/anthropic/upload?id=1"


# --- Switching -----------------------------------------------------------------------------


async def test_an_empty_key_is_skipped_until_it_is_recharged(app, library, call, upstream):
    first, second = library.all_keys()[0]["id"], add(library, CLAUDES[1])
    assert (await call()).status_code == 200 and upstream.used == [CLAUDES[0]]
    upstream.answers[CLAUDES[0]] = EMPTY
    upstream.requests.clear()
    assert (await call()).status_code == 200
    assert upstream.used == [CLAUDES[0], CLAUDES[1]]
    assert state(library, first) == "no_credit" and state(library, second) == "working"
    assert kinds(library)[:2] == ["switched", "empty"]
    upstream.requests.clear()
    await call()
    assert upstream.used == [CLAUDES[1]]  # The empty key is not asked again.

    # Everything empty: the reply says so, and a recharge is noticed by the next request.
    upstream.answers[CLAUDES[1]] = EMPTY
    response = await call()
    assert response.status_code == 402 and response.headers["x-should-retry"] == "false"
    error = response.json()["error"]
    assert error["type"] == "billing_error" and "2 without credit" in error["message"]
    assert not any(key in response.text for key in CLAUDES)
    upstream.answers.clear()
    upstream.requests.clear()
    assert (await call()).status_code == 402 and not upstream.requests  # Not again within a minute.
    app.state.probed = {k: v - 61 for k, v in app.state.probed.items()}
    assert (await call()).status_code == 200
    assert state(library, first) == "working" and "recharged" in kinds(library)


@pytest.mark.parametrize("checked_first", [False, True], ids=["found by the call", "known"])
async def test_the_first_call_after_connect_reports_the_switch(
    library, call, upstream, checked_first
):
    """No key has answered the project yet, so the one it moves away from is its own."""
    own = library.all_keys()[0]["id"]
    add(library, CLAUDES[1])
    upstream.answers[CLAUDES[0]] = EMPTY
    if checked_first:
        digest = library.key(own)["digest"]
        library.record_check(own, digest, Result("no_credit", "funds_or_account"))
    assert (await call()).status_code == 200
    assert upstream.used == ([CLAUDES[1]] if checked_first else CLAUDES[:2])
    switched = [event["label"] for event in library.events() if event["kind"] == "switched"]
    assert switched == ["Claude (2)"]


async def test_a_key_of_another_owner_is_never_used(library, project, call, upstream):
    mine = add(library, CLAUDES[1], "Mine")
    nobody = add(library, CLAUDES[2], None)
    upstream.answers[CLAUDES[0]] = REVOKED
    response = await call()
    # A lone key's own reply is passed on as it came.
    assert response.status_code == 401 and response.json() == REVOKED[1]
    assert upstream.used == [CLAUDES[0]]
    assert state(library, mine) == state(library, nobody) == "unchecked"
    library.update_key(mine, {"owner": "Company"})
    assert (await call()).status_code == 200
    library.update_project(project, {"owner": None})
    assert (await call()).status_code == 401


async def test_a_replaced_key_is_never_used_again(library, call, upstream):
    """It may have leaked, so a project that lost its key does not fall back to it."""
    old = add(library, CLAUDES[1])
    library.update_key(old, {"replaced": True})
    upstream.answers[CLAUDES[0]] = REVOKED
    assert (await call()).status_code == 401 and upstream.used == [CLAUDES[0]]
    library.update_key(old, {"replaced": False})
    assert (await call()).status_code == 200 and upstream.used[-1] == CLAUDES[1]


async def test_rate_limits_move_on_and_come_back(app, library, call, upstream):
    first, second = library.all_keys()[0]["id"], add(library, CLAUDES[1])
    upstream.answers[CLAUDES[0]] = (*SLOW, {"retry-after": "30"})
    assert (await call()).status_code == 200
    assert state(library, first) == "limited" and "switched" not in kinds(library)
    # Another model has its own limit, so the first key is asked for that one.
    upstream.requests.clear()
    await call(body={"model": "claude-opus-5-6"})
    assert upstream.used[0] == CLAUDES[0]

    upstream.answers[CLAUDES[1]] = (*SLOW, {"retry-after": "20"})
    response = await call()
    assert response.status_code == 429
    assert 1 <= int(response.headers["retry-after"]) <= 20
    assert response.json()["error"]["type"] == "rate_limit_error"
    upstream.answers.clear()
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    with app.state.store.connection() as conn:
        conn.execute("UPDATE quota_state SET until=?", (past,))
    upstream.requests.clear()
    assert (await call()).status_code == 200 and upstream.used == [CLAUDES[0]]
    assert state(library, first) == state(library, second) == "working"


async def test_many_free_gemini_keys_take_turns(library, call, upstream):
    for value in GOOGLES:
        add(library, value)
    daily = {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "message": "Quota exceeded",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [
                        {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}
                    ],
                }
            ],
        }
    }
    upstream.body = {"usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 7}}
    path = "gemini/v1beta/models/gemini-3.6-flash:generateContent"
    options = {"headers": {"x-goog-api-key": call.token}}
    for value in GOOGLES[:2]:
        assert (await call(path, {}, **options)).status_code == 200
        upstream.answers[value] = (429, daily)
    assert (await call(path, {}, **options)).status_code == 200
    assert upstream.used == [GOOGLES[0], GOOGLES[0], GOOGLES[1], GOOGLES[1], GOOGLES[2]]
    assert kinds(library).count("switched") == 2
    upstream.answers[GOOGLES[2]] = (429, daily)
    response = await call(path, {}, **options)
    assert response.status_code == 429
    assert response.json()["error"]["status"] == "RESOURCE_EXHAUSTED"
    assert int(response.headers["retry-after"]) > 60 or response.headers["x-should-retry"] == "true"
    usage = [k["usage"] for k in library.all_keys() if k["service"] == "gemini"]
    assert sum(u["cost_usd"] for u in usage) == 0  # Free keys cost nothing.


async def test_request_mistakes_and_outages_are_passed_on_once(library, call, upstream):
    add(library, CLAUDES[1])
    for status in (400, 500, 529):
        upstream.answers[CLAUDES[0]] = (status, {"error": {"type": "x", "message": "no"}})
        upstream.requests.clear()
        response = await call()
        assert response.status_code == status and len(upstream.requests) == 1
    upstream.answers[CLAUDES[0]] = httpx.ConnectError("offline")
    response = await call()
    assert response.status_code == 502 and response.headers["x-should-retry"] == "true"
    assert "could not reach Claude" in response.json()["error"]["message"]


async def test_a_model_only_another_account_has(library, call, upstream):
    add(library, CLAUDES[1])
    missing = (404, {"error": {"type": "not_found_error", "message": "model: x"}})
    upstream.answers[CLAUDES[0]] = missing
    assert (await call()).status_code == 200
    upstream.requests.clear()
    await call()
    assert upstream.used == [CLAUDES[1]]  # Remembered for a while.
    upstream.answers[CLAUDES[1]] = missing
    response = await call()
    assert response.status_code == 404 and response.json() == missing[1]


async def test_a_project_spending_limit_stops_paid_keys(library, project, call, upstream):
    upstream.body = HELLO | {"usage": {"input_tokens": 1_000_000, "output_tokens": 0}}
    library.update_project(project, {"paid_daily_cap_usd": 1.5})
    assert (await call()).status_code == 200 and (await call()).status_code == 200
    response = await call()
    assert response.status_code == 402 and "daily spending limit" in response.text
    assert len(upstream.requests) == 2
    library.update_project(project, {"paid_daily_cap_usd": None})
    assert (await call()).status_code == 200


# --- Streaming -----------------------------------------------------------------------------


def events(*items):
    return b"".join(b"event: x\ndata: " + json.dumps(item).encode() + b"\n\n" for item in items)


STREAM = [
    {
        "type": "message_start",
        "message": {
            "model": "claude-haiku-4-5-20251001",
            "usage": {
                "input_tokens": 10,
                "cache_read_input_tokens": 1000,
                "cache_creation_input_tokens": 300,
                "cache_creation": {"ephemeral_1h_input_tokens": 100},
                "output_tokens": 1,
            },
        },
    },
    {"type": "content_block_delta", "delta": {"text": "Hé"}},
    {"type": "message_delta", "usage": {"output_tokens": 50}},
    {"type": "message_stop"},
]


class Chunks(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk


def streamed(*chunks):
    return httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=Chunks(*chunks)
    )


async def test_streams_pass_through_and_are_counted(library, call, upstream):
    content = events(*STREAM)
    pieces = [content[i : i + 7] for i in range(0, len(content), 7)]
    upstream.answers[CLAUDES[0]] = streamed(*pieces)
    response = await call(body={"model": "claude-haiku-4-5", "stream": True})
    assert response.content == content
    assert response.headers["content-type"].startswith("text/event-stream")
    usage = library.all_keys()[0]["usage"]
    assert (usage["input_tokens"], usage["output_tokens"]) == (1310, 50)
    expected = (10 * 1 + 1000 * 0.1 + 200 * 1.25 + 100 * 2 + 50 * 5) / 1e6
    assert usage["cost_usd"] == pytest.approx(expected) and not usage["unknown_cost"]


async def test_a_stream_that_starts_with_a_key_problem_switches(library, call, upstream):
    add(library, CLAUDES[1])
    error = {"type": "error", "error": {"type": "rate_limit_error", "message": "limit"}}
    upstream.answers[CLAUDES[0]] = streamed(events(error))
    upstream.answers[CLAUDES[1]] = streamed(events(*STREAM))
    response = await call(body={"model": "claude-haiku-4-5", "stream": True})
    assert response.content == events(*STREAM) and len(upstream.requests) == 2
    # Trouble on the service's side is not a reason to spend a second key.
    overloaded = events({"type": "error", "error": {"type": "overloaded_error", "message": "x"}})
    upstream.answers[CLAUDES[1]] = streamed(overloaded)
    upstream.requests.clear()
    response = await call(body={"model": "claude-haiku-4-5", "stream": True})
    assert response.content == overloaded and len(upstream.requests) == 1


async def test_a_broken_stream_ends_with_an_error_event(library, call, upstream):
    start = events(*STREAM[:2])
    upstream.answers[CLAUDES[0]] = streamed(start, httpx.ReadError("gone"))
    response = await call(body={"model": "claude-haiku-4-5", "stream": True})
    assert response.content.startswith(start) and b"interrupted" in response.content
    last = response.content.split(b"data: ")[-1]
    assert json.loads(last)["error"]["type"] == "api_error"
    assert library.store.recent_attempts()[0]["outcome"] == "MID_STREAM_FAILURE"


async def test_openai_streams_are_counted_without_showing_it(library, call, upstream):
    add(library, OPENAIS[0])
    chunk = {"object": "chat.completion.chunk", "model": "gpt-4o-mini-2024-07-18", "choices": [{}]}
    totals = {
        "choices": [],
        "usage": {
            "prompt_tokens": 1000,
            "completion_tokens": 10,
            "total_tokens": 1010,
            "prompt_tokens_details": {"cached_tokens": 400},
        },
    }
    content, extra, done = events(chunk), events(totals), b"data: [DONE]\n\n"
    path, headers = "openai/v1/chat/completions", {"authorization": "Bearer " + call.token}
    body = b' {"model":"gpt-4o-mini", "stream":true, "seed": 12345678901234567890}'
    options = {"content": body, "headers": headers | {"content-type": "application/json"}}
    upstream.answers[OPENAIS[0]] = streamed(content + extra[:9], extra[9:] + done)
    response = await call.client.post("/px/" + path, **options)
    assert response.content == content + done
    sent = upstream.requests[-1].content
    assert json.loads(sent)["stream_options"] == {"include_usage": True}
    assert sent.endswith(b'"model":"gpt-4o-mini", "stream":true, "seed": 12345678901234567890}')
    usage = next(k["usage"] for k in library.all_keys() if k["service"] == "openai")
    assert usage["cost_usd"] == pytest.approx((600 * 0.15 + 400 * 0.075 + 10 * 0.6) / 1e6)

    # A client that decides for itself gets exactly what it asked for.
    asked = {"model": "gpt-4o-mini", "stream": True, "stream_options": {"include_usage": True}}
    upstream.answers[OPENAIS[0]] = streamed(content + extra + done)
    response = await call(path, asked, headers=headers)
    assert response.content == content + extra + done
    assert json.loads(upstream.requests[-1].content) == asked


class Slow(httpx.AsyncByteStream):
    """Chunks with a pause before each. ``hang`` then sends nothing more until closed."""

    def __init__(self, chunks, pause=0.0, hang=False):
        self.chunks, self.pause, self.hang, self.closed = chunks, pause, hang, False

    async def __aiter__(self):
        for chunk in self.chunks:
            await asyncio.sleep(self.pause)
            yield chunk
        if self.hang:
            await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


def slow(stream, kind="text/event-stream"):
    return httpx.Response(200, headers={"content-type": kind}, stream=stream)


@pytest.fixture
def impatient(monkeypatch):
    monkeypatch.setattr("quotamesh.routes.proxy.STREAM_IDLE", 0.2)


async def test_a_stream_that_goes_quiet_ends_with_an_error(impatient, library, call, upstream):
    start = events(*STREAM[:2])
    stream = Slow([start], hang=True)
    upstream.answers[CLAUDES[0]] = slow(stream)
    body = {"model": "claude-haiku-4-5", "stream": True}
    response = await asyncio.wait_for(call(body=body), 5)
    assert response.content.startswith(start) and b"interrupted" in response.content
    assert stream.closed
    assert library.store.recent_attempts()[0]["outcome"] == "MID_STREAM_FAILURE"


async def test_a_stream_that_never_starts_is_given_up(impatient, call, upstream):
    stream = Slow([], hang=True)
    upstream.answers[CLAUDES[0]] = slow(stream)
    response = await asyncio.wait_for(call(body={"model": "claude-haiku-4-5", "stream": True}), 5)
    assert response.status_code == 502 and stream.closed


async def test_a_plain_reply_that_goes_quiet_is_cut_off(impatient, library, call, upstream):
    stream = Slow([b'{"type": '], hang=True)
    upstream.answers[CLAUDES[0]] = slow(stream, "application/json")
    with pytest.raises(httpx.ReadTimeout):
        await asyncio.wait_for(call(), 5)
    assert stream.closed
    assert library.store.recent_attempts()[0]["outcome"] == "MID_STREAM_FAILURE"


async def test_a_slow_stream_that_keeps_coming_is_left_alone(impatient, call, upstream):
    chunks = [events(item) for item in STREAM] + [events({"type": "ping"})] * 2
    upstream.answers[CLAUDES[0]] = slow(Slow(chunks, 0.05))  # 0.3 seconds in all
    response = await call(body={"model": "claude-haiku-4-5", "stream": True})
    assert response.content == b"".join(chunks)


async def test_a_burst_of_throttled_calls_blocks_the_key_briefly(app, call):
    gate = asyncio.Event()

    async def throttled(request):
        await gate.wait()
        return httpx.Response(429, json={"error": {"type": "rate_limit_error"}})

    app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(throttled))
    calls = [asyncio.create_task(call()) for _ in range(30)]
    await asyncio.sleep(0.5)
    gate.set()
    assert {r.status_code for r in await asyncio.gather(*calls)} == {429}
    with app.state.store.connection() as conn:
        assert [row["strikes"] for row in conn.execute("SELECT strikes FROM quota_state")] == [1]
    await app.state.client.aclose()


# --- Counting ------------------------------------------------------------------------------


def read(service, *items):
    meter = Meter(service)
    for item in items:
        meter.event(item)
    return meter


def test_usage_formats():
    responses = read(
        "openai",
        {
            "type": "response.completed",
            "response": {
                "model": "gpt-6.2-sol",
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "total_tokens": 120,
                    "input_tokens_details": {"cached_tokens": 30},
                },
            },
        },
    )
    assert responses.done and responses.model == "gpt-6.2-sol"
    assert responses.usage == Usage(fresh=70, cached=30, output=20)
    gemini = read(
        "gemini",
        [
            {"usageMetadata": {"promptTokenCount": 9}, "modelVersion": "gemini-3.6-flash"},
            {
                "usageMetadata": {
                    "promptTokenCount": 9,
                    "candidatesTokenCount": 4,
                    "thoughtsTokenCount": 6,
                }
            },
        ],
    )
    assert gemini.usage == Usage(fresh=9, output=10) and gemini.model == "gemini-3.6-flash"
    router = read("openrouter", {"usage": {"prompt_tokens": 1, "cost": 0.25}})
    assert router.record(free=False, billable=True)["provider_cost_usd"] == 0.25
    odd = read("anthropic", {"usage": {"input_tokens": "many", "output_tokens": -4}}, 7, None)
    assert odd.usage == Usage()


def test_prices_are_used_only_where_they_apply():
    million = Usage(fresh=1_000_000)
    assert cost("anthropic", "claude-haiku-5-5", Usage(fresh=1000)) == pytest.approx(0.0001)
    assert cost("anthropic", "claude-haiku-5-5", million) == pytest.approx(0.5)  # long prompt
    assert cost("gemini", "gemini-3.6-flash", million, "2026-12-31") == pytest.approx(0.75)
    assert cost("gemini", "gemini-3.6-flash", million, "2027-01-01") == pytest.approx(1.5)
    assert cost("openai", "some-new-model", million) is None
    assert cost("groq", "claude-haiku-5-5", million) is None
    assert cost("openai", "gpt-5.5-pro", Usage(cached=10)) is None  # no cached price is listed
    fast = read("anthropic", {"usage": {"input_tokens": 10, "speed": "fast"}})
    assert cost("anthropic", "claude-opus-5-6", fast.usage) is None
    extras = {"inference_geo": "us", "server_tool_use": {"web_search_requests": 2}}
    extra = read("anthropic", {"usage": {"input_tokens": 1_000_000, **extras}})
    assert cost("anthropic", "claude-opus-4-8", extra.usage) == pytest.approx(5 * 1.1 + 0.02)
    for models in prices().values():
        assert all(p.input > 0 and (p.long is None or p.above) for p in models.values())


async def test_entered_credit_counts_down(library, call, upstream):
    key = library.all_keys()[0]["id"]
    library.update_key(key, {"credit_usd": 20})
    upstream.body = HELLO | {"usage": {"input_tokens": 2_000_000, "output_tokens": 0}}
    await call()
    credit = library.all_keys()[0]["credit"]
    assert credit["remaining"] == 18 and credit["limit"] == 20 and not credit["uncounted"]
    upstream.body = {"type": "message", "model": "claude-next", "usage": {"input_tokens": 5}}
    await call()
    await call("anthropic/v1/messages/count_tokens")
    credit = library.all_keys()[0]["credit"]
    assert credit["remaining"] == 18 and credit["uncounted"] == 1


async def test_nothing_private_is_recorded(app, library, call, upstream):
    await call(body={"model": "claude-haiku-4-5", "messages": ["my private prompt"]})
    with app.state.store.connection() as conn:
        rows = [tuple(r) for r in conn.execute("SELECT * FROM attempts")]
        project = library.projects()[0]
    assert len(rows) == 1 and "private" not in str(rows) and call.token not in str(rows)
    assert project["last_request_at"] and project["usage"]["requests"] == 1


async def test_scanned_projects_are_not_gateway_models(app, call):
    headers = {"authorization": "Bearer " + app.state.local_key}
    assert (await call.client.get("/v1/models", headers=headers)).json()["data"] == []
    assert GOOGLE  # shared synthetic values stay importable


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, {"message": "Invalid schema for function 'get_billing_info': required is missing"}),
        (400, {"message": "prompt cache key has expired"}),
        (401, {"message": "Missing scopes: model.request", "code": "missing_scope"}),
    ],
    ids=["schema", "cache key", "scope"],
)
async def test_a_mistake_in_one_request_leaves_the_keys_alone(
    library, call, upstream, status, error
):
    first, second = library.all_keys()[0]["id"], add(library, CLAUDES[1])
    upstream.answers[CLAUDES[0]] = (status, {"error": error})
    response = await call()
    assert response.status_code == status and response.json() == {"error": error}
    assert upstream.used == [CLAUDES[0]]
    assert {state(library, first), state(library, second)} <= {"working", "unchecked"}
    assert not {"rejected", "empty"} & set(kinds(library))
    upstream.answers.clear()
    assert (await call()).status_code == 200 and upstream.used == [CLAUDES[0]] * 2
