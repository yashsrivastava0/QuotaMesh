"""Apps with a ``qm/<name>`` model: fallback, limits and spending rules, on fake services."""

import asyncio
import json
import sqlite3

import httpx
import pytest
from qm_routes import call, chosen, client_for, decisions, save_route, saved, setup

from quotamesh.app import create_app


@pytest.mark.parametrize("status", [401, 402, 429])
async def test_retryable_key_failure_falls_back(tmp_path, status):
    calls = []

    def handler(req):
        calls.append(req.headers["authorization"])
        return httpx.Response(
            status if len(calls) == 1 else 200,
            json={"error": {"message": "rate limit"}} if len(calls) == 1 else {"choices": []},
            headers={"Retry-After": "120"},
        )

    app, client, auth = await setup(tmp_path, handler)
    async with client:
        response = await call(client, auth, future_extension={"a": 1})
        assert response.status_code == 200
        assert response.headers["x-quotamesh-attempts"] == "2"
        assert response.headers["x-quotamesh-fallback"] == "true"
        assert calls == ["Bearer fake-1", "Bearer fake-2"]
        assert len(app.state.store.recent_attempts()) == 2


async def test_shared_group_skips_sibling_survives_restart_and_other_model_works(tmp_path):
    calls = []

    def handler(req):
        calls.append(req.headers["authorization"])
        return httpx.Response(
            429, json={"error": {"message": "rate limit"}}, headers={"Retry-After": "5"}
        )

    _app, client, auth = await setup(
        tmp_path, handler, keys=[{"quota_group": "same"}, {"quota_group": "same"}]
    )
    async with client:
        assert (await call(client, auth)).status_code == 429
        assert calls == ["Bearer fake-1"]
    restarted = create_app(tmp_path, httpx.MockTransport(handler), allow_test_host=True)
    async with client_for(restarted) as client:
        response = await call(client, auth)
        assert response.status_code == 429 and response.headers["retry-after"] == "5"
        assert calls == ["Bearer fake-1"]
        assert all(d["skip_reason"] == "cooldown" for d in decisions(restarted))
        save_route(restarted.state.store, targets=[{"model": "other"}])
        assert chosen(restarted) == 1  # The limit belongs to one model.


@pytest.mark.parametrize("status", [400, 422])
async def test_bad_request_is_terminal(tmp_path, status):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(status, json={"error": {"message": "malformed input"}})

    _, client, auth = await setup(tmp_path, handler)
    async with client:
        assert (await call(client, auth)).status_code == status
    assert len(calls) == 1


async def test_context_length_skips_pool_and_moves_to_next_model(tmp_path):
    calls = []

    def handler(req):
        model = json.loads(req.content)["model"]
        calls.append((req.headers["authorization"], model))
        return (
            httpx.Response(400, json={"error": {"code": "context_length_exceeded"}})
            if model == "short"
            else httpx.Response(200, json={"choices": []})
        )

    _, client, auth = await setup(
        tmp_path,
        handler,
        targets=[
            {"provider_id": "custom", "model": "short"},
            {"provider_id": "custom", "model": "long"},
        ],
    )
    async with client:
        assert (await call(client, auth)).status_code == 200
    assert calls == [("Bearer fake-1", "short"), ("Bearer fake-1", "long")]


class Events(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            if isinstance(chunk, Exception):
                raise chunk
            if isinstance(chunk, float):
                await asyncio.sleep(chunk)
            else:
                yield chunk

    async def aclose(self):
        self.closed = True


FIRST = b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n'
DONE = b"data: [DONE]\n\n"


async def test_first_sse_error_falls_back_and_comment_does_not_commit(tmp_path):
    streams = [
        Events(b": keepalive\n\n", b'data: {"error":{"code":429}}\n\n'),
        Events(b": hi\n\n" + FIRST + DONE),
    ]
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(
            200, stream=streams[len(calls) - 1], headers={"content-type": "text/event-stream"}
        )

    app, client, auth = await setup(tmp_path, handler)
    async with client:
        response = await call(client, auth, stream=True)
        assert response.status_code == 200
        assert response.headers["x-quotamesh-attempts"] == "2"
        assert response.content == b": hi\n\n" + FIRST + DONE
    assert all(stream.closed for stream in streams)
    assert app.state.store.recent_attempts()[0]["outcome"] == "OK"


@pytest.mark.parametrize(
    "tail", [httpx.ReadError("cut"), b"", b'data: {"error":{"message":"cut"}}\n\n']
)
async def test_no_midstream_fallback_and_truncation_detected(tmp_path, tail):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(
            200, stream=Events(FIRST, tail), headers={"content-type": "text/event-stream"}
        )

    app, client, auth = await setup(tmp_path, handler)
    async with client:
        response = await call(client, auth, stream=True)
        assert response.status_code == 200 and response.content.startswith(FIRST)
    assert len(calls) == 1
    assert app.state.store.recent_attempts()[0]["outcome"] == "MID_STREAM_FAILURE"


async def test_stream_usage_cost_paid_cap_and_persistence(tmp_path):
    usage = b'data: {"choices":[],"usage":{"prompt_tokens":1000000,"completion_tokens":0}}\n\n'
    app, client, auth = await setup(
        tmp_path,
        lambda req: httpx.Response(
            200, stream=Events(FIRST, usage, DONE), headers={"content-type": "text/event-stream"}
        ),
        keys=[{"plan_type": "PAID"}],
        targets=[{"provider_id": "custom", "model": "model", "input_price": 2, "output_price": 3}],
        policy={"allow_paid": True, "paid_daily_cap_usd": 1},
    )
    async with client:
        assert (await call(client, auth, stream=True)).status_code == 200
        assert (await call(client, auth)).status_code == 503
        assert saved(app)["usage"]["daily"] == 2
        assert decisions(app)[0]["skip_reason"] == "cap_reached"
    with app.state.store.connection() as conn:
        conn.execute("DELETE FROM attempts")
    assert saved(app)["usage"]["daily"] == 2


async def test_paid_default_unknown_price_expiry_and_attempt_limit(tmp_path):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    app, client, auth = await setup(
        tmp_path,
        handler,
        keys=[{"trial_expires_at": "2020-01-01T00:00:00+00:00"}, {"plan_type": "PAID"}, {}, {}],
        policy={"max_attempts": 1},
    )
    async with client:
        assert [d["skip_reason"] for d in decisions(app)] == ["expired", "paid_blocked", None, None]
        response = await call(client, auth)
        assert response.status_code == 401 and len(calls) == 1
        assert calls[0].headers["authorization"] == "Bearer fake-3"
        assert app.state.store.recent_attempts()[0]["attempt_idx"] == 1
        save_route(
            app.state.store,
            targets=[{"model": "paid", "credential_id": 2}],
            allow_paid=1,
            paid_daily_cap_usd=1,
        )
        assert [d["skip_reason"] for d in decisions(app)] == ["unknown_price"]
        assert (await call(client, auth)).status_code == 503
        assert len(calls) == 1


async def test_total_deadline_cancels_upstream_and_closes_stream(tmp_path):
    stream = Events(0.2, FIRST, DONE)
    app, client, auth = await setup(
        tmp_path,
        lambda req: httpx.Response(
            200, stream=stream, headers={"content-type": "text/event-stream"}
        ),
        policy={"first_event_timeout_s": 0.05},
    )
    async with client:
        response = await call(client, auth, stream=True)
        assert response.status_code == 504
    assert stream.closed
    assert len(app.state.store.recent_attempts()) == 1


async def test_parallel_calls_recompute_cooldown_before_selection(tmp_path):
    calls = []

    async def handler(req):
        calls.append(req.headers["authorization"])
        if req.headers["authorization"] == "Bearer fake-1":
            return httpx.Response(429, json={"error": {}}, headers={"Retry-After": "120"})
        await asyncio.sleep(0.01)
        return httpx.Response(200, json={"choices": []})

    _, client, auth = await setup(tmp_path, handler)
    async with client:
        assert (await call(client, auth)).status_code == 200
        responses = await asyncio.gather(*(call(client, auth) for _ in range(20)))
        assert all(r.status_code == 200 for r in responses)
    assert calls.count("Bearer fake-1") == 1
    assert calls.count("Bearer fake-2") == 21


async def test_diagnostic_write_failure_keeps_response_and_fails_closed_for_paid(
    tmp_path, monkeypatch
):
    app, client, auth = await setup(
        tmp_path,
        lambda req: httpx.Response(200, json={"choices": []}),
        keys=[{"plan_type": "PAID"}],
        policy={"allow_paid": True},
    )

    def fail(**values):
        raise sqlite3.OperationalError("unavailable")

    monkeypatch.setattr(app.state.store, "record_attempt", fail)
    async with client:
        assert (await call(client, auth)).status_code == 200
        assert app.state.diagnostic_write_failures == 1
        assert (await call(client, auth)).status_code == 503


async def test_provider_model_errors_move_to_next_target_without_invalidating_key(tmp_path):
    calls = []

    def handler(req):
        model = json.loads(req.content)["model"]
        calls.append(model)
        return httpx.Response(
            503 if model == "broken" else 200,
            json={"error": {"message": "overloaded"}} if model == "broken" else {"choices": []},
        )

    app, client, auth = await setup(
        tmp_path,
        handler,
        targets=[
            {"provider_id": "custom", "model": "broken"},
            {"provider_id": "custom", "model": "working"},
        ],
    )
    async with client:
        response = await call(client, auth)
        assert response.status_code == 200 and calls == ["broken", "working"]
        assert all(c["status"] == "ACTIVE" for c in saved(app)["credentials"])
        assert decisions(app)[0]["skip_reason"] == "degraded"


async def test_transport_error_and_malformed_json_fallback(tmp_path):
    calls = []

    def handler(req):
        model = json.loads(req.content)["model"]
        calls.append(model)
        if model == "network":
            raise httpx.ConnectError("synthetic failure")
        if model == "bad-json":
            return httpx.Response(200, content=b"not json")
        return httpx.Response(200, json={"choices": []})

    _, client, auth = await setup(
        tmp_path,
        handler,
        targets=[
            {"provider_id": "custom", "model": model}
            for model in ("network", "bad-json", "working")
        ],
    )
    async with client:
        response = await call(client, auth)
        assert response.status_code == 200 and response.headers["x-quotamesh-attempts"] == "3"
    assert calls == ["network", "bad-json", "working"]


async def test_paid_unknown_cost_blocks_next_request_with_cap_and_override_works(tmp_path):
    app, client, auth = await setup(
        tmp_path,
        lambda req: httpx.Response(200, json={"choices": []}),
        keys=[{"plan_type": "PAID"}],
        policy={"allow_paid": True, "paid_daily_cap_usd": 1},
        targets=[{"provider_id": "custom", "model": "model", "input_price": 1, "output_price": 1}],
    )
    async with client:
        assert (await call(client, auth)).status_code == 200
        assert (await call(client, auth)).status_code == 503
        assert saved(app)["usage"]["unknown"]
        save_route(app.state.store, allow_paid=1, allow_unknown_price=1, paid_daily_cap_usd=1)
        assert (await call(client, auth)).status_code == 200


async def test_late_success_does_not_erase_newer_shared_cooldown(tmp_path):
    success_started = asyncio.Event()
    throttle_completed = asyncio.Event()
    requests = 0

    async def handler(req):
        nonlocal requests
        requests += 1
        if requests == 1:
            success_started.set()
            await throttle_completed.wait()
            return httpx.Response(200, json={"choices": []})
        return httpx.Response(429, json={"error": {}}, headers={"Retry-After": "120"})

    app, client, auth = await setup(tmp_path, handler, keys=[{}])
    async with client:
        success = asyncio.create_task(call(client, auth))
        await success_started.wait()
        assert (await call(client, auth)).status_code == 429
        throttle_completed.set()
        assert (await success).status_code == 200
        assert chosen(app) is None
        assert (await call(client, auth)).status_code == 503
    assert requests == 2


async def test_stream_cancel_closes_upstream_without_backup(tmp_path):
    from starlette.requests import Request

    from quotamesh.routes.gateway import chat_completions

    stream = Events(FIRST, 100.0, DONE)
    app, client, auth = await setup(
        tmp_path,
        lambda req: httpx.Response(
            200, stream=stream, headers={"content-type": "text/event-stream"}
        ),
    )
    await client.aclose()
    body = json.dumps({"model": "qm/default", "stream": True}).encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/v1/chat/completions",
            "headers": [(b"authorization", auth["Authorization"].encode())],
            "app": app,
        },
        receive,
    )
    response = await chat_completions(request)
    assert await anext(response.body_iterator) == FIRST
    task = asyncio.create_task(anext(response.body_iterator))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stream.closed
    assert app.state.store.recent_attempts()[0]["outcome"] == "CLIENT_CANCELLED"


async def test_model_permission_block_is_key_specific_and_model_404_skips_pool(tmp_path):
    calls = []

    def handler(req):
        calls.append(req.headers["authorization"])
        if req.headers["authorization"] == "Bearer fake-1":
            return httpx.Response(403, json={"error": {"message": "model access denied"}})
        return httpx.Response(200, json={"choices": []})

    app, client, auth = await setup(tmp_path, handler)
    async with client:
        assert (await call(client, auth)).status_code == 200
        assert calls == ["Bearer fake-1", "Bearer fake-2"]
        assert [d["skip_reason"] for d in decisions(app)] == ["degraded", None]


async def test_nonstream_deadline_and_raw_safety_refusal(tmp_path):
    async def slow(req):
        await asyncio.sleep(0.2)
        return httpx.Response(200, json={"choices": []})

    _, client, auth = await setup(tmp_path / "slow", slow, policy={"nonstream_deadline_s": 0.05})
    async with client:
        assert (await call(client, auth)).status_code == 504
    raw = b'{ "choices": [{"message":{"refusal":"cannot help"}}], "extension": true }'
    app, client, auth = await setup(
        tmp_path / "refusal", lambda req: httpx.Response(200, content=raw)
    )
    async with client:
        response = await call(client, auth)
        assert response.content == raw and response.headers["x-quotamesh-attempts"] == "1"
        assert all(c["status"] == "ACTIVE" for c in saved(app)["credentials"])


async def test_protocol_first_event_and_missing_secret_never_consume_skip_attempts(tmp_path):
    calls = []

    def handler(req):
        calls.append(req.headers["authorization"])
        stream = Events(b"data: not-json\n\n") if len(calls) == 1 else Events(FIRST, DONE)
        return httpx.Response(200, stream=stream, headers={"content-type": "text/event-stream"})

    _, client, auth = await setup(
        tmp_path,
        handler,
        keys=[{"env_name": "QUOTAMESH_TEST_MISSING_KEY"}, {}, {}],
        targets=[
            {"provider_id": "custom", "model": "bad"},
            {"provider_id": "custom", "model": "good"},
        ],
    )
    async with client:
        response = await call(client, auth, stream=True)
        assert response.status_code == 200 and response.headers["x-quotamesh-attempts"] == "2"
    assert calls == ["Bearer fake-2", "Bearer fake-2"]


@pytest.mark.parametrize(
    ("status", "error", "headers", "state"),
    [
        (400, {"message": "API key not valid"}, {}, "INVALID"),
        (429, {"message": "Quota exceeded: requests per day"}, {"Retry-After": "120"}, "EXHAUSTED"),
    ],
)
async def test_gemini_body_failure_persists_correct_scope(tmp_path, status, error, headers, state):
    calls = []

    def handler(req):
        calls.append(req)
        return (
            httpx.Response(status, json={"error": error}, headers=headers)
            if len(calls) == 1
            else httpx.Response(200, json={"choices": []})
        )

    app, client, auth = await setup(
        tmp_path,
        handler,
        keys=[{"provider_id": "gemini"}, {"provider_id": "gemini"}],
        targets=[{"provider_id": "gemini", "model": "test-model"}],
    )
    async with client:
        assert (await call(client, auth)).status_code == 200
    if state == "INVALID":
        assert [c["status"] for c in saved(app)["credentials"]] == ["INVALID", "ACTIVE"]
    else:
        assert saved(app)["states"][("gemini:account-1", "test-model")]["status"] == state


async def test_404_skips_same_model_pool_and_moves_target(tmp_path):
    calls = []

    def handler(req):
        model = json.loads(req.content)["model"]
        calls.append(model)
        return (
            httpx.Response(404, json={"error": {"message": "model not found"}})
            if model == "missing"
            else httpx.Response(200, json={"choices": []})
        )

    _, client, auth = await setup(
        tmp_path,
        handler,
        targets=[
            {"provider_id": "custom", "model": "missing"},
            {"provider_id": "custom", "model": "exists"},
        ],
    )
    async with client:
        assert (await call(client, auth)).status_code == 200
    assert calls == ["missing", "exists"]


async def test_lost_paid_record_pauses_paid_use_then_counts_as_unknown(tmp_path, monkeypatch):
    def ok(request):
        return httpx.Response(200, json={"choices": []})

    prices = {"input_price": 1, "output_price": 1}
    app, client, auth = await setup(
        tmp_path,
        ok,
        keys=[{"plan_type": "PAID"}],
        targets=[prices],
        policy={"allow_paid": 1, "paid_daily_cap_usd": 5},
    )
    save_route(app.state.store, "no-limit", allow_paid=1)

    def fail(**values):
        raise sqlite3.OperationalError("unavailable")

    monkeypatch.setattr(app.state.store, "record_attempt", fail)
    async with client:
        assert (await call(client, auth)).status_code == 200
        assert decisions(app)[0]["skip_reason"] == "accounting_unavailable"
        blocked = await call(client, auth)
        assert blocked.status_code == 503
        [candidate] = blocked.json()["quotamesh"]["candidates"]
        assert "restart QuotaMesh" in candidate["recovery_action"]["label"]
    # After a restart that can write again, the lost amount is unknown on that day. Only a route
    # with a limit has to wait for it.
    restarted = create_app(tmp_path, httpx.MockTransport(ok), allow_test_host=True)
    assert not restarted.state.accounting_failed
    assert not restarted.state.store.accounting_marker.exists()
    assert decisions(restarted)[0]["skip_reason"] == "unknown_spend"
    async with client_for(restarted) as client:
        assert (await call(client, auth)).status_code == 503
        assert (await call(client, auth, model="qm/no-limit")).status_code == 200


async def test_storage_that_still_fails_keeps_paid_use_paused(tmp_path, monkeypatch):
    app, client, _ = await setup(tmp_path, lambda r: httpx.Response(200), keys=[{}])
    await client.aclose()
    app.state.store.accounting_marker.touch()

    def broken():
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(app.state.store, "connection", broken)
    assert app.state.store.settle_accounting() is False
    assert app.state.store.accounting_marker.exists()


async def test_legacy_aliases_cannot_retry_or_bypass_cooldown(tmp_path):
    calls = []

    def upstream(request):
        calls.append(request.headers["authorization"])
        return httpx.Response(429, headers={"retry-after": "120"}, json={"error": {}})

    app, client, auth = await setup(tmp_path, upstream)
    with app.state.store.connection() as conn:
        app.state.store._save_secret(conn, 2, "fake-1", None)
    async with client:
        assert (await call(client, auth)).status_code == 429
        await call(client, auth)
    assert calls == ["Bearer fake-1"]


async def test_first_byte_time_is_recorded(tmp_path):
    app, client, auth = await setup(tmp_path, lambda r: httpx.Response(200, json={"choices": []}))
    async with client:
        assert (await call(client, auth)).status_code == 200
    assert app.state.store.recent_attempts()[0]["ttfb_ms"] >= 0


async def test_no_paid_use_until_the_route_allows_it_then_prices_count_against_the_limit(tmp_path):
    """400k input + 100k output tokens at $2 / $4 per million are $1.20."""
    usage = {"prompt_tokens": 400_000, "completion_tokens": 100_000}
    app, client, auth = await setup(
        tmp_path,
        lambda r: httpx.Response(200, json={"choices": [], "usage": usage}),
        keys=[{"plan_type": "PAID"}],
    )
    async with client:
        assert (await call(client, auth)).status_code == 403
        save_route(
            app.state.store,
            targets=[{"input_price": 2, "output_price": 4}],
            allow_paid=1,
            paid_daily_cap_usd=1,
        )
        assert (await call(client, auth)).status_code == 200
        assert saved(app)["usage"]["daily"] == pytest.approx(1.2)
        assert (await call(client, auth)).status_code == 503
