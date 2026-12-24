"""Old ``qm/<name>`` routes for tests.

The dashboard no longer creates them, but databases from version 0.2 have them and their apps must
keep working. These helpers write the same rows straight into a store.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx

from quotamesh.app import create_app
from quotamesh.config import registry
from quotamesh.routing import decision_snapshot

LOCAL = "http://127.0.0.1:8799/v1"
RULES = {
    "enabled": 1,
    "allow_paid": 0,
    "allow_trial": 1,
    "allow_unknown_price": 0,
    "max_attempts": 5,
    "nonstream_deadline_s": 90,
    "first_event_timeout_s": 45,
    "paid_daily_cap_usd": None,
    "paid_monthly_cap_usd": None,
}


def save_key(store, secret="fake-1", *, provider_id="custom", env_name=None, **values):
    base_url = registry()[provider_id].base_url or LOCAL
    return store.add_credential(
        **{"label": "Key", "plan_type": "FREE", "base_url": base_url, **values},
        provider_id=provider_id,
        secret_value=None if env_name else secret,
        env_name=env_name,
    )


def rotate(store, identifier, secret):
    """Give a saved key another value, as version 0.2 could."""
    with store.connection() as conn:
        store._save_secret(conn, identifier, secret, None)
        values = store._identity(secret, None) | {"status": "ACTIVE", "status_reason": None}
        conn.execute(
            "UPDATE credentials SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
            [*values.values(), identifier],
        )


def save_route(store, slug="default", targets=None, **rules):
    """Create or replace one route and return its ID."""
    values = RULES | rules
    with store.connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO project_profiles(id,name,slug) VALUES(1,'Default','default')"
        )
        conn.execute(
            "INSERT OR IGNORE INTO project_profiles(name,slug) VALUES(?,?)", (slug.title(), slug)
        )
        conn.execute(
            "UPDATE project_profiles SET " + ",".join(k + "=?" for k in values) + " WHERE slug=?",
            [*values.values(), slug],
        )
        [identifier] = conn.execute(
            "SELECT id FROM project_profiles WHERE slug=?", (slug,)
        ).fetchone()
        conn.execute("DELETE FROM profile_targets WHERE profile_id=?", (identifier,))
        for position, target in enumerate(targets or [{}], 1):
            row = {
                "provider_id": "custom",
                "model": "model",
                "credential_id": None,
                "input_price": None,
                "output_price": None,
                **target,
            }
            conn.execute(
                "INSERT INTO profile_targets(profile_id,position,provider_id,model,credential_id,"
                "input_price,output_price) VALUES(?,?,?,?,?,?,?)",
                (identifier, position, *row.values()),
            )
    return identifier


def client_for(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


async def setup(tmp_path, handler, *, keys=None, targets=None, policy=None):
    """An app with saved keys ``fake-1``, ``fake-2``… and a default route over all of them."""
    app = create_app(tmp_path, httpx.MockTransport(handler), allow_test_host=True)
    for number, values in enumerate(keys or [{}, {}], 1):
        save_key(
            app.state.store,
            **{
                "secret": f"fake-{number}",
                "label": f"Key {number}",
                "quota_group": f"account-{number}",
                **values,
            },
        )
    save_route(app.state.store, targets=targets, **(policy or {}))
    return app, client_for(app), {"Authorization": "Bearer " + app.state.local_key}


async def call(client, auth, **extra):
    return await client.post(
        "/v1/chat/completions", headers=auth, json={"model": "qm/default", "messages": [], **extra}
    )


def decisions(app, slug="default"):
    return decision_snapshot(app, slug)[0]


def chosen(app, slug="default"):
    """ID of the key the next request would use, or None."""
    return next((d["credential_id"] for d in decisions(app, slug) if d["eligible"]), None)


def saved(app, slug="default"):
    """What the store holds for one route, by name."""
    names = ("profile", "targets", "credentials", "states", "usage")
    return dict(zip(names, app.state.store.routing_snapshot(datetime.now(UTC), slug), strict=True))


def rows(store, table, order="rowid"):
    with store.connection() as conn:
        return [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY {order}")]


def totals(store, **where):
    """Sums over the daily usage totals, optionally of one route or key."""
    names = (
        "attempts",
        "routed_requests",
        "failures",
        "input_tokens",
        "output_tokens",
        "input_missing",
        "provider_cost_usd",
        "estimated_cost_usd",
        "unknown_cost",
    )
    found = [
        row
        for row in rows(store, "usage_rollups")
        if all(row[name] == value for name, value in where.items())
    ]
    return {name: sum(row[name] for row in found) for name in names}
