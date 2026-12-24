"""Every older database upgrades in one step, keeps its history, and survives a failed upgrade."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from qm_routes import totals
from test_catalogue import token
from test_recognize import HEX, fake

from quotamesh.library import Library
from quotamesh.store import SCHEMA_VERSION, Store


def test_v1_database_migrates_without_erasing_connection_history_or_paid_uncertainty(tmp_path):
    with sqlite3.connect(tmp_path / "quotamesh.db") as conn:
        conn.executescript((Path(__file__).parent / "fixtures/schema_v1.sql").read_text())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            "INSERT INTO credentials(id,provider_id,label,plan_type,base_url,fingerprint,created_at,updated_at) VALUES(1,'custom','Legacy','PAID','https://example.com/v1','fingerprint',?,?)",
            (now, now),
        )
        conn.execute("INSERT INTO secrets VALUES(1,'old-secret',NULL)")
        conn.execute("INSERT INTO project_profiles(id,name,slug) VALUES(1,'Default','default')")
        conn.execute("INSERT INTO profile_targets VALUES(1,1,'custom','legacy-model',1)")
        conn.execute(
            "INSERT INTO attempts(ts,request_id,profile_id,attempt_idx,provider_id,model,credential_id,outcome,streamed) VALUES(?,'legacy',1,1,'custom','legacy-model',1,'OK',0)",
            (now,),
        )
    store = Store(tmp_path)
    _, targets, credentials, _, usage = store.routing_snapshot(datetime.now(UTC))
    assert targets[0]["model"] == "legacy-model" and usage["unknown"]
    assert credentials[0]["secret_value"] == "old-secret"
    assert store.recent_attempts()[0]["request_id"] == "legacy"
    Store(tmp_path)  # Reopening must not backfill the same history twice.
    with store.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT unknown_cost FROM daily_usage").fetchone()[0] == 1


def legacy_store(tmp_path):
    db = tmp_path / "quotamesh.db"
    with sqlite3.connect(db) as conn:
        conn.executescript((Path(__file__).parent / "fixtures/phase-two.sql").read_text())
    return db


def test_v2_upgrade_backfills_once_without_resetting_pruned_paid_spend(tmp_path):
    legacy_store(tmp_path)
    store = Store(tmp_path)
    now = datetime(2026, 10, 2, tzinfo=UTC)
    assert store.routing_snapshot(now)[2][0]["secret_value"] == "fake-legacy-secret"
    assert store.routing_snapshot(now)[4]["monthly"] == 3.25
    assert store.routing_snapshot(now)[4]["unknown_monthly"]
    usage = totals(store)
    assert usage["routed_requests"] == 1 and usage["provider_cost_usd"] == 0.25
    assert store.recent_attempts()[0]["credential_label"] == "Legacy paid"
    assert totals(Store(tmp_path)) == usage
    with store.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert (
            "retained history"
            in conn.execute("SELECT value FROM settings WHERE key='usage_coverage'").fetchone()[0]
        )


def test_failed_backfill_rolls_back_whole_migration(tmp_path, monkeypatch):
    path = legacy_store(tmp_path)

    def fail(*_):
        raise sqlite3.OperationalError("simulated failure")

    monkeypatch.setattr("quotamesh.usage.record_rollup", fail)
    with pytest.raises(sqlite3.OperationalError):
        Store(tmp_path)
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        assert "deleted_at" not in {r[1] for r in conn.execute("PRAGMA table_info(credentials)")}
        assert conn.execute("SELECT cost_usd FROM daily_usage").fetchone()[0] == 3.25


def test_v3_migration_preserves_rollups_and_rolls_back_on_failure(tmp_path):
    path = tmp_path / "quotamesh.db"
    with sqlite3.connect(path) as conn:
        conn.executescript((Path(__file__).parent / "fixtures/schema_v5.sql").read_text())
        conn.execute("DROP TABLE credential_checks")
        conn.execute("DROP TABLE rate_observations")
        conn.execute("ALTER TABLE attempts DROP COLUMN ttfb_ms")
        conn.execute("ALTER TABLE usage_rollups DROP COLUMN last_ttfb_ms")
        conn.execute("PRAGMA user_version=3")
        conn.execute("INSERT INTO daily_usage VALUES('2026-10-07',99,12.34,1)")
    store = Store(tmp_path)
    with store.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT cost_usd FROM daily_usage").fetchone()[0] == 12.34
        conn.execute("PRAGMA user_version=3")  # Existing conflicting table makes migration fail.
    with pytest.raises(sqlite3.OperationalError):
        Store(tmp_path)
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute("SELECT cost_usd FROM daily_usage").fetchone()[0] == 12.34


def test_v4_migration_preserves_spend_and_rolls_back_conflicts(tmp_path):
    path = tmp_path / "quotamesh.db"
    with sqlite3.connect(path) as conn:
        conn.executescript((Path(__file__).parent / "fixtures/schema_v5.sql").read_text())
        conn.execute("DROP TABLE rate_observations")
        conn.execute("ALTER TABLE attempts DROP COLUMN ttfb_ms")
        conn.execute("ALTER TABLE usage_rollups DROP COLUMN last_ttfb_ms")
        conn.execute("PRAGMA user_version=4")
        conn.execute("INSERT INTO daily_usage VALUES('2026-10-07',1,12.34,1)")
    migrated = Store(tmp_path)
    with migrated.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT cost_usd FROM daily_usage").fetchone()[0] == 12.34
        conn.execute("ALTER TABLE attempts DROP COLUMN ttfb_ms")
        conn.execute("ALTER TABLE usage_rollups DROP COLUMN last_ttfb_ms")
        conn.execute("PRAGMA user_version=4")
    with pytest.raises(sqlite3.OperationalError):
        Store(tmp_path)
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert "ttfb_ms" not in {r[1] for r in conn.execute("PRAGMA table_info(attempts)")}


ADDED_IN_V7 = {
    "credentials": (
        "uid tags variable email site account_json login_id expires_at expires_source testable edited_at"
    ),
    "project_profiles": "remote git_email",
    "sightings": "tracked",
    "folders": "read_at",
}


ADDED_IN_V8 = {
    "credentials": "replaced_at renew_at credit_ends_at paid_at sign_in arrived_at",
    "project_profiles": "checkup",
    "folders": "unread",
    "remote_places": "origin",
    "env_files": "origin",
}


def test_v7_database_keeps_everything_for_the_check_up(tmp_path):
    """The step from 0.4.0."""
    write = tmp_path / "code/shop/.env"
    write.parent.mkdir(parents=True)
    hook = "https://hooks.slack.com/services/" + "T0123ABCD/B0123ABCD/" + fake("", 24)
    write.write_text(f"STRIPE_SECRET_KEY={fake('sk' + '_live_', 24)}\nSLACK_WEBHOOK_URL={hook}\n")
    library = Library(Store(tmp_path / "data"))
    folder = library.add_folder(str(tmp_path / "code"))["id"]
    library.scan_folder(folder)
    with library.store.connection() as conn:
        for table in ("waved_off", "given"):
            conn.execute(f"DROP TABLE {table}")
        for table, columns in ADDED_IN_V8.items():
            for column in columns.split():
                conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        conn.execute("UPDATE credentials SET hint=? WHERE provider_id='slack'", (hook,))
        conn.execute("PRAGMA user_version=7")
    library.store.close()
    library = Library(Store(tmp_path / "data"))
    assert library.projects()[0]["files"][0]["versions"] == 1
    assert library.scan_folder(folder)["keys"] == len(library.all_keys()) == 2
    slack = next(key for key in library.all_keys() if key["service"] == "slack")
    assert slack["hint"] == "https://hooks.slack.com/…" + hook[-4:]  # all of it is the secret
    assert library.reveal(slack["id"]) == hook


def test_v6_database_learns_accounts_tags_and_end_dates(tmp_path):
    project = tmp_path / "code/shop"
    project.mkdir(parents=True)
    signing = fake("", 32, HEX)
    ends = token(exp=1798761600, iss="acme")
    (project / ".env").write_text(
        f"STRIPE_SECRET_KEY={fake('sk' + '_live_', 24)}\nSLACK_SIGNING_SECRET={signing}\n"
        f"ACME_TOKEN={ends}\nADMIN_EMAIL=owner@example.com\nADMIN_PASSWORD=Tr0ub4dor&3\n"
    )
    library = Library(Store(tmp_path / "data"))
    library.scan_folder(library.add_folder(str(tmp_path / "code"))["id"])
    with library.store.connection() as conn:
        # What 0.3 saved: every value under its own digest, and a wrong verdict for the secret
        # that its check could not judge.
        for row in conn.execute("SELECT id FROM credentials").fetchall():
            digest = library.store.vault.digest(library.reveal(row["id"]))
            conn.execute("UPDATE credentials SET digest=? WHERE id=?", (digest, row["id"]))
        conn.execute("UPDATE credentials SET status='INVALID',status_reason='auth',checked_at='x'")
        for table in ("remote_places", "env_files", "devices", "waved_off", "given"):
            conn.execute(f"DROP TABLE {table}")
        for added in (ADDED_IN_V7, ADDED_IN_V8):
            for table, columns in added.items():
                for column in (
                    columns.split() if table not in {"remote_places", "env_files"} else ()
                ):
                    conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        conn.execute("PRAGMA user_version=6")
    library.store.close()

    library = Library(Store(tmp_path / "data"))
    keys = {k["service"]: k for k in library.all_keys()}
    assert keys["stripe"]["tags"] == ["Live"] and keys["stripe"]["state"] == "rejected"
    assert keys["slack"]["state"] == "stored" and not keys["slack"]["checkable"]
    assert keys["unknown"]["expires_at"] == "2027-01-01T00:00:00+00:00"
    with library.store.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        uids = [r[0] for r in conn.execute("SELECT uid FROM credentials")]
    assert len(set(uids)) == 4 and all(uids)
    # The next scan recognises every entry again, also the login with its new identity.
    assert library.scan_folder(library.folders()[0]["id"])["new"] == 0
    assert len(library.all_keys()) == 4
    assert library.projects()[0]["files"][0]["file"] == ".env"
