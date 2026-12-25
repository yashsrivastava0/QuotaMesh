"""Several ``qm/<name>`` routes: separate limits, shared quotas and usage that stays private."""

import json
from datetime import UTC, datetime, timedelta

import httpx
from qm_routes import (
    call,
    client_for,
    decisions,
    rotate,
    rows,
    save_route,
    saved,
    setup,
    totals,
)
from test_qm_routing import Events

from quotamesh.app import create_app
from quotamesh.store import Store

TARGET = {"provider_id": "custom", "model": "model", "input_price": 1, "output_price": 1}


def manage(app):
    """The command line's header; the one from ``setup`` is for ``/v1`` only."""
    return {"Authorization": "Bearer " + app.state.cli_key}


def ok(_request):
    return httpx.Response(
        200,
        json={
            "choices": [],
            "usage": {"prompt_tokens": 2, "completion_tokens": 3, "cost_usd": 0.6},
        },
    )


async def test_named_routing_scopes_paid_caps_and_preserves_aliases_across_restart(tmp_path):
    app, client, auth = await setup(tmp_path, ok, keys=[{"plan_type": "PAID"}], targets=[TARGET])
    async with client:
        store = app.state.store
        save_route(store, "free-only", [TARGET], allow_trial=0)
        backup = save_route(store, "paid-backup", [TARGET], allow_paid=1, paid_daily_cap_usd=1)
        assert (await call(client, auth, model="qm/free-only")).status_code == 403
        first = await call(client, auth, model="qm/paid-backup", extension={"preserve": True})
        assert first.status_code == 200 and first.headers["x-quotamesh-profile"] == "paid-backup"
        assert (await call(client, auth, model="qm/paid-backup")).status_code == 200
        assert (await call(client, auth, model="qm/paid-backup")).status_code == 503
        save_route(store, "other-paid", [TARGET], allow_paid=1, paid_daily_cap_usd=1)
        assert (await call(client, auth, model="qm/other-paid")).status_code == 200
        usage = totals(store, profile_id=backup)
        assert usage["provider_cost_usd"] == 1.2
        assert usage["estimated_cost_usd"] == 0  # The estimate is not counted a second time.
        assert saved(app)["usage"]["daily"] == 0
    restarted = create_app(tmp_path, httpx.MockTransport(ok), allow_test_host=True)
    async with client_for(restarted) as client:
        assert (await call(client, auth, model="qm/paid-backup")).status_code == 503
        ids = {m["id"] for m in (await client.get("/v1/models", headers=auth)).json()["data"]}
        assert {"qm/default", "qm/paid-backup", "qm/free-only"} <= ids


async def test_named_stream_updates_usage_once_and_passes_extensions(tmp_path):
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(
            200,
            stream=Events(
                b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n',
                b'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":5}}\n\n',
                b"data: [DONE]\n\n",
            ),
            headers={"content-type": "text/event-stream"},
        )

    app, client, auth = await setup(tmp_path, handler)
    async with client:
        route = save_route(app.state.store, "stream-app", [TARGET])
        response = await call(
            client, auth, model="qm/stream-app", stream=True, future_option={"x": 1}
        )
        assert response.status_code == 200 and "[DONE]" in response.text
        assert seen[0]["model"] == "model" and seen[0]["future_option"] == {"x": 1}
        usage = totals(app.state.store, profile_id=route)
        assert usage["routed_requests"] == usage["attempts"] == 1
        assert usage["input_tokens"] == 4 and usage["output_tokens"] == 5


async def test_profiles_share_real_quota_boundary_and_disabled_route_is_not_called(tmp_path):
    calls = []

    def limited(req):
        calls.append(req)
        return httpx.Response(
            429, json={"error": {"message": "rate limit"}}, headers={"Retry-After": "30"}
        )

    app, client, auth = await setup(
        tmp_path, limited, keys=[{"quota_group": "shared"}, {"quota_group": "shared"}]
    )
    async with client:
        save_route(app.state.store, "second", [TARGET])
        await call(client, auth)
        assert (await call(client, auth, model="qm/second")).status_code == 429
        assert len(calls) == 1
        save_route(app.state.store, "second", [TARGET], enabled=0)
        assert (await call(client, auth, model="qm/second")).status_code == 503
        assert {d["skip_reason"] for d in decisions(app, "second")} == {"disabled"}
        assert (await call(client, auth, model="qm/missing")).status_code == 404
        assert (await call(client, auth, model="qm/Bad Alias")).status_code == 400
        assert len(calls) == 1


async def test_fallback_activity_distinguishes_requests_and_attempts_and_is_private(tmp_path):
    seen = []

    def handler(req):
        seen.append(req)
        return (
            httpx.Response(401, json={"error": {"message": "secret-body-do-not-store"}})
            if len(seen) == 1
            else ok(req)
        )

    app, client, auth = await setup(tmp_path, handler)
    async with client:
        save_route(app.state.store, "work", [TARGET])
        response = await call(
            client, auth, model="qm/work", messages=[{"role": "user", "content": "private-prompt"}]
        )
        assert response.status_code == 200
        first, second = rows(app.state.store, "attempts")
        assert first["request_id"] == second["request_id"] != ""
        assert (first["attempt_idx"], first["outcome"], first["error_class"]) == (
            1,
            "UPSTREAM_ERROR",
            "auth",
        )
        assert (second["attempt_idx"], second["outcome"], second["http_status"]) == (2, "OK", 200)
        [skipped] = json.loads(second["skipped_json"])
        assert (skipped["label"], skipped["skip_reason"]) == ("Key 1", "invalid")
        usage = totals(app.state.store)
        assert (usage["routed_requests"], usage["attempts"], usage["failures"]) == (1, 2, 1)
        stored = json.dumps([first, second]) + (await client.get("/api/state", headers=auth)).text
        for forbidden in ("fake-1", "fake-2", "private-prompt", "secret-body-do-not-store"):
            assert forbidden not in stored


async def test_late_old_secret_failure_cannot_invalidate_rotated_key(tmp_path):
    holder = {}
    calls = []

    def handler(request):
        calls.append(request.headers["authorization"])
        if len(calls) == 1:
            rotate(holder["app"].state.store, 1, "fake-new-key")
            return httpx.Response(401, json={"error": {"message": "old key rejected"}})
        return ok(request)

    app, client, auth = await setup(tmp_path, handler, keys=[{}])
    holder["app"] = app
    async with client:
        assert (await call(client, auth)).status_code == 401
        assert saved(app)["credentials"][0]["status"] == "ACTIVE"
        assert (await call(client, auth)).status_code == 200
        assert calls == ["Bearer fake-1", "Bearer fake-new-key"]


async def test_profile_deleted_during_attempt_does_not_route_fallback_elsewhere(tmp_path):
    holder, calls = {}, []

    def handler(req):
        calls.append(req)
        with holder["app"].state.store.connection() as conn:
            conn.execute(
                "UPDATE project_profiles SET deleted_at='2026-12-23' WHERE slug='transient'"
            )
        return httpx.Response(429, json={"error": {"message": "rate limit"}})

    app, client, auth = await setup(tmp_path, handler)
    holder["app"] = app
    async with client:
        identifier = save_route(app.state.store, "transient", [TARGET])
        assert (await call(client, auth, model="qm/transient")).status_code == 429
        assert len(calls) == 1
        assert rows(app.state.store, "usage_rollups")[0]["profile_id"] == identifier
        assert (await call(client, auth, model="qm/transient")).status_code == 404


async def test_implausible_cost_stays_unknown_and_pauses_a_limited_route(tmp_path):
    app, client, auth = await setup(
        tmp_path,
        lambda _: httpx.Response(200, json={"choices": [], "usage": {"cost_usd": 1e308}}),
        keys=[{"plan_type": "PAID"}],
        targets=[TARGET],
        policy={"allow_paid": True, "paid_daily_cap_usd": 1},
    )
    async with client:
        assert (await call(client, auth)).status_code == 200
        assert (await client.get("/api/state", headers=manage(app))).status_code == 200
        assert totals(app.state.store)["unknown_cost"] == 1
        assert (await call(client, auth)).status_code == 503


def test_pruning_removes_old_requests_but_keeps_the_daily_totals(tmp_path):
    store = Store(tmp_path)
    now = datetime.now(UTC)
    for request_id, number in [("first", 1), ("second", 1), ("first", 2), ("third", 1)]:
        store.record_attempt(
            ts=now.isoformat(),
            request_id=request_id,
            profile_id=1,
            profile_slug="default",
            attempt_idx=number,
            provider_id="custom",
            model="model",
            credential_id=1,
            plan_type="FREE",
            credential_label="Fake",
            outcome="OK",
            streamed=0,
            provider_cost_usd=0.1,
        )
    before = totals(store)
    assert before["attempts"] == 4 and before["routed_requests"] == 3
    # A request is removed as a whole, even when the limit falls between its attempts.
    store.prune_history(now, max_rows=2)
    assert [row["request_id"] for row in rows(store, "attempts")] == ["third"]
    store.prune_history(now + timedelta(days=31))
    assert not rows(store, "attempts") and totals(Store(tmp_path)) == before


async def test_removing_a_key_also_removes_it_from_old_routes(tmp_path):
    app, client, auth = await setup(tmp_path, ok, targets=[{"credential_id": 1}, {"model": "b"}])
    async with client:
        assert (await client.delete("/api/keys/1", headers=manage(app))).status_code == 200
        assert [d["credential_id"] for d in decisions(app)] == [2]
        response = await call(client, auth)
        assert response.status_code == 200 and response.headers["x-quotamesh-model"] == "b"
        assert not [row for row in rows(app.state.store, "secrets") if row["credential_id"] == 1]
