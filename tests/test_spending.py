"""A project's spending limit holds when calls arrive together, fail, or are dropped."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from starlette.requests import ClientDisconnect, Request
from test_library_api import client_for
from test_proxy import CLAUDES, GOOGLES, HELLO, OPENAIS, STREAM, add, events

from quotamesh.app import create_app
from quotamesh.routes.proxy import proxy

# $5 per million tokens of answer, so one such call sets 50 cents aside.
HALF = {"model": "claude-haiku-4-5", "messages": [], "max_tokens": 100_000}
# And this one sets two dollars aside: alone it fills a limit of one dollar.
WHOLE = HALF | {"max_tokens": 400_000}


class Held(httpx.AsyncByteStream):
    """A stream that sends its start and then nothing, until it is closed."""

    def __init__(self, *start):
        self.start, self.closed = start, False

    async def __aiter__(self):
        for chunk in self.start:
            yield chunk
        await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


class Service:
    """Answers when the gate is open; ``answer`` replaces the usual reply once."""

    def __init__(self):
        self.requests, self.answer, self.body = [], None, HELLO
        self.gate = asyncio.Event()
        self.gate.set()

    async def __call__(self, request):
        self.requests.append(request)
        answer, self.answer = self.answer, None
        await self.gate.wait()
        if isinstance(answer, Exception):
            raise answer
        return answer or httpx.Response(200, json=self.body)


@pytest.fixture
def upstream():
    return Service()


@pytest.fixture
def app(tmp_path, upstream):
    return create_app(tmp_path / "data", httpx.MockTransport(upstream), allow_test_host=True)


@pytest.fixture
def library(app):
    return app.state.library


@pytest.fixture
def project(tmp_path, library):
    root = tmp_path / "work"
    (root / "shop").mkdir(parents=True)
    (root / "shop/.env").write_text(f"ANTHROPIC_API_KEY={CLAUDES[0]}\n")
    library.scan_folder(library.add_folder(str(root))["id"])
    identifier = library.projects()[0]["id"]
    library.update_project(identifier, {"owner": "Company", "paid_daily_cap_usd": 1})
    return identifier


@pytest.fixture
async def call(app, library, project):
    token = library.project_token(project)
    async with client_for(app) as client:

        async def send(body=HALF, path="anthropic/v1/messages"):
            request = client.post("/px/" + path, json=body, headers={"x-api-key": token})
            return await asyncio.wait_for(request, 3)  # a call that is let through would wait

        send.token = token
        yield send


async def settle(upstream, calls):
    """Wait until every call is either refused or waiting at the service."""
    for _ in range(500):
        if len(upstream.requests) + sum(c.done() for c in calls) >= len(calls):
            return
        await asyncio.sleep(0.01)


async def together(upstream, call, count, body):
    upstream.gate.clear()
    calls = [asyncio.create_task(call(body)) for _ in range(count)]
    await settle(upstream, calls)
    upstream.gate.set()
    return await asyncio.gather(*calls)


def scope_of(token, body, version="2.3"):
    content = json.dumps(body).encode()
    headers = [
        (b"host", b"testserver"),
        (b"x-api-key", token.encode()),
        (b"content-type", b"application/json"),
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": version},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/px/anthropic/v1/messages",
        "raw_path": b"/px/anthropic/v1/messages",
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    waiting = [{"type": "http.request", "body": content, "more_body": False}]
    return scope, waiting


def outcomes(library):
    return [row["outcome"] for row in library.store.recent_attempts()]


async def test_calls_that_arrive_together_share_the_limit(library, project, call, upstream):
    upstream.body = HELLO | {"usage": {"input_tokens": 0, "output_tokens": 100_000}}
    replies = await together(upstream, call, 30, HALF)
    assert len(upstream.requests) == 2
    assert sorted(r.status_code for r in replies) == [200] * 2 + [429] * 28
    refused = next(r for r in replies if r.status_code == 429)
    assert "still running" in refused.json()["error"]["message"]
    assert refused.headers["x-should-retry"] == "true" and int(refused.headers["retry-after"]) > 0
    assert library.spent(project)["daily"] == pytest.approx(1.0)
    # Now it is spent, so waiting would not help.
    response = await call()
    assert response.status_code == 402 and "daily spending limit" in response.text


async def test_a_call_without_a_stated_length_still_sets_money_aside(call, upstream):
    body = {"model": "claude-opus-5-6", "messages": ["word " * 80_000]}  # 100,000 tokens, $0.40
    replies = await together(upstream, call, 30, body)
    assert len(upstream.requests) == 3 and [r.status_code for r in replies].count(429) == 27


async def test_without_a_limit_nothing_is_set_aside(library, project, call, upstream):
    library.update_project(project, {"paid_daily_cap_usd": None})
    replies = await together(upstream, call, 30, WHOLE)
    assert {r.status_code for r in replies} == {200} and len(upstream.requests) == 30


async def test_free_keys_are_not_held_back(library, call, upstream):
    library.update_key(library.all_keys()[0]["id"], {"free": True})
    replies = await together(upstream, call, 10, WHOLE)
    assert {r.status_code for r in replies} == {200} and len(upstream.requests) == 10


@pytest.mark.parametrize(
    "answer",
    [
        httpx.ConnectError("offline"),
        httpx.Response(500, json={"error": {"message": "broken"}}),
        httpx.Response(429, json={"error": {"type": "rate_limit_error"}}),
        RuntimeError("unexpected"),
    ],
    ids=["unreachable", "server error", "rate limit", "crash"],
)
async def test_a_call_that_fails_gives_its_money_back(call, upstream, answer):
    upstream.answer = answer
    if isinstance(answer, RuntimeError):
        with pytest.raises(RuntimeError):
            await call(WHOLE)
    else:
        assert (await call(WHOLE)).status_code >= 429
    assert (await call(WHOLE)).status_code == 200


async def test_the_next_key_is_set_aside_for_on_its_own(library, call, upstream):
    add(library, CLAUDES[1])
    upstream.answer = httpx.Response(429, json={"error": {"type": "rate_limit_error"}})
    assert (await call(WHOLE)).status_code == 200 and len(upstream.requests) == 2
    assert (await call(WHOLE)).status_code == 200


@pytest.mark.parametrize("when", ["before the answer", "during the stream"])
async def test_hanging_up_gives_the_money_back(app, library, call, upstream, when):
    held = Held(events(*STREAM[:2]))
    if when == "during the stream":
        upstream.answer = httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=held
        )
    else:
        upstream.gate.clear()
    scope, waiting = scope_of(call.token, WHOLE | {"stream": True})
    hang_up, started = asyncio.Event(), asyncio.Event()

    async def receive():
        if waiting:
            return waiting.pop()
        await hang_up.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            started.set()

    running = asyncio.create_task(app(scope, receive, send))
    if when == "during the stream":
        await asyncio.wait_for(started.wait(), 5)
    else:
        for _ in range(500):
            if upstream.requests:
                break
            await asyncio.sleep(0.01)
    assert (await call(WHOLE)).status_code == 429  # its money is still set aside
    hang_up.set()
    await asyncio.wait_for(running, 5)
    upstream.gate.set()
    assert (await call(WHOLE)).status_code == 200
    assert "CLIENT_CANCELLED" in outcomes(library)
    assert when == "before the answer" or held.closed


async def test_a_stream_that_is_never_read_is_still_closed(app, library, call, upstream):
    held = Held(events(*STREAM[:2]))
    upstream.answer = httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=held
    )
    scope, waiting = scope_of(call.token, WHOLE | {"stream": True}, version="2.4")

    async def receive():
        return waiting.pop() if waiting else {"type": "http.disconnect"}

    async def send(message):
        raise OSError("gone")

    reply = await proxy(Request(scope | {"app": app}, receive), "anthropic")
    assert (await call(WHOLE)).status_code == 429
    with pytest.raises(ClientDisconnect):
        await reply(scope, receive, send)
    assert held.closed and outcomes(library)[0] == "CLIENT_CANCELLED"
    assert (await call(WHOLE)).status_code == 200


@pytest.mark.parametrize(
    "usage",
    [{}, {"speed": "fast"}],
    ids=["unknown model", "unlisted way of billing"],
)
async def test_an_unpriced_model_counts_at_the_dearest_price(
    library, project, call, upstream, usage
):
    model = "claude-haiku-4-5" if usage else "claude-next"
    upstream.body = {
        "type": "message",
        "model": model,
        "usage": {"input_tokens": 1_000_000, "output_tokens": 0, **usage},
    }
    assert (await call({"model": model, "messages": []})).status_code == 200
    assert library.spent(project)["daily"] == pytest.approx(10)  # the dearest Claude input price
    row = library.store.recent_attempts()[0]
    assert row["estimated_cost_usd"] == pytest.approx(10) and row["provider_cost_usd"] is None
    assert (await call({"model": model, "messages": []})).status_code == 402


async def test_an_unpriced_model_stays_uncounted_without_a_limit(library, project, call, upstream):
    library.update_project(project, {"paid_daily_cap_usd": None})
    upstream.body = {"type": "message", "model": "claude-next", "usage": {"input_tokens": 5}}
    assert (await call({"model": "claude-next", "messages": []})).status_code == 200
    assert library.store.recent_attempts()[0]["estimated_cost_usd"] is None


@pytest.mark.parametrize(
    ("path", "key", "body"),
    [
        (
            "openai/v1/chat/completions",
            OPENAIS[0],
            {"model": "gpt-4o-mini", "max_completion_tokens": 1_000_000, "n": 4},
        ),
        ("openai/v1/responses", OPENAIS[0], {"model": "gpt-4o", "max_output_tokens": 200_000}),
        (
            "gemini/v1beta/models/gemini-3.6-flash:generateContent",
            GOOGLES[0],
            {"generationConfig": {"maxOutputTokens": 400_000, "candidateCount": 2}},
        ),
    ],
    ids=["chat", "responses", "gemini"],
)
async def test_each_service_says_how_long_an_answer_may_be(
    library, call, upstream, path, key, body
):
    library.update_key(add(library, key), {"free": False})
    upstream.body = {}
    upstream.gate.clear()
    first = asyncio.create_task(call(body, path))
    await settle(upstream, [first])
    assert (await call(body, path)).status_code == 429
    upstream.gate.set()
    assert (await first).status_code == 200
