"""Small SQLite repository. Every operation owns a short transaction.

Connections are reused per thread instead of being opened for every operation: opening a
connection repeats its PRAGMAs, loses the prepared-statement cache, and closing the last
connection checkpoints and deletes the WAL file. See :meth:`Store.connection` for the
transaction rules and :meth:`Store.close` for the handle lifecycle.
"""

from __future__ import annotations

import itertools
import logging
import os
import secrets
import sqlite3
import threading
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from quotamesh.vault import (
    Vault,
    VaultError,
    keychain_enabled,
    load_master,
    mask,
    save_master,
)

LOG = logging.getLogger("quotamesh")
SCHEMA_VERSION = 8


# Why a key is not checked, switched to or sent anywhere: a file gives it an address of its own.
OWN_ADDRESS = "own_address"


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def later(*moments: str | None) -> str:
    """Now, or just after these moments when the clock of another device was ahead.

    The latest change wins on every device, so a change has to be later than what it changes.
    """
    after = [datetime.fromisoformat(m) + timedelta(microseconds=1) for m in moments if m]
    return max([utc_now(), *(moment.isoformat() for moment in after)])


def identity(
    kind: str, service: str, username: str | None, value: str, site: str | None = None
) -> str:
    """What makes a saved entry the same one again.

    That is its value, except that two logins may share a password, and two services an ID.
    """
    if kind == "password" and (username or site):
        return "\0".join(["password", (username or "").lower(), value, *([site] if site else [])])
    return f"id\0{service}\0{value}" if kind == "id" else value


class _ThreadConnection:
    """One thread's reusable connection and its ``Store.connection()`` nesting depth."""

    __slots__ = ("__weakref__", "conn", "depth", "generation")

    def __init__(self, conn: sqlite3.Connection, generation: int):
        self.conn = conn
        self.depth = 0
        self.generation = generation


def _close_quietly(conn: sqlite3.Connection) -> None:
    try:
        conn.close()
    except sqlite3.Error:
        LOG.warning("Could not close a local database connection")


def _release(registry: set, lock: threading.Lock, conn: sqlite3.Connection) -> None:
    """Close one thread's connection when that thread (and its local state) goes away."""
    with lock:
        registry.discard(conn)
    _close_quietly(conn)


def _close_all(registry: set, lock: threading.Lock) -> None:
    with lock:
        connections = list(registry)
        registry.clear()
    for conn in connections:
        _close_quietly(conn)


class DuplicateCredential(ValueError):
    """A sanitized management conflict, never containing secret material."""


class Store:
    # Retention pruning runs at startup and after every PRUNE_EVERY recorded attempts,
    # instead of two DELETE statements inside every attempt transaction.
    PRUNE_EVERY = 500

    def __init__(self, data_dir: Path, *, keychain: bool | None = None):
        self.data_dir = data_dir
        self._keychain = keychain_enabled() if keychain is None else keychain
        self.vault: Vault
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            self.data_dir.chmod(0o700)
        self.path = data_dir / "quotamesh.db"
        self.accounting_marker = data_dir / "paid-accounting-incomplete"
        self._local = threading.local()
        self._lock = threading.Lock()
        self._registry: set[sqlite3.Connection] = set()
        self._generation = 0
        self._inserts = itertools.count(1)
        # Short-lived stores (tests, CLI commands) release their handles when collected.
        self._finalizer = weakref.finalize(self, _close_all, self._registry, self._lock)
        try:
            self._migrate()
            self._scrub()
        except BaseException:
            self.close()
            raise

    def _thread_connection(self) -> _ThreadConnection:
        state = getattr(self._local, "state", None)
        # Never swap connections underneath an open transaction, even after close().
        if state is not None and (state.depth or state.generation == self._generation):
            return state
        # check_same_thread=False only lets close()/finalizers run from another thread;
        # each connection is otherwise used exclusively by the thread that opened it.
        conn = sqlite3.connect(self.path, timeout=5, check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA synchronous=NORMAL")
        except BaseException:
            conn.close()
            raise
        state = _ThreadConnection(conn, self._generation)
        with self._lock:
            self._registry.add(conn)
        # A finished worker thread drops its local state; close its connection with it.
        weakref.finalize(state, _release, self._registry, self._lock, conn)
        self._local.state = state
        return state

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Yield this thread's connection inside one short transaction.

        The outermost ``with`` commits on success and rolls back on any exception. A nested
        ``with`` on the same thread uses ``SAVEPOINT``/``RELEASE``/``ROLLBACK TO`` when a
        transaction is already open, so an inner failure undoes only the inner work. When
        no transaction is open yet, the nested level owns its own transaction (exactly like
        the separate connection it used to open). Code inside the block must not ``await``:
        coroutines on the event-loop thread share one connection.

        Durability: connections use WAL with ``synchronous=NORMAL``. A crash of QuotaMesh
        itself loses no committed data; only an operating-system crash or power loss can
        lose the most recent commits (the database stays consistent).
        """
        state = self._thread_connection()
        conn = state.conn
        savepoint = None
        if state.depth and conn.in_transaction:
            savepoint = f"quotamesh_level_{state.depth}"
            conn.execute(f"SAVEPOINT {savepoint}")
        elif not state.depth and conn.in_transaction:
            # Never inherit a transaction that an interrupted exit left open.
            conn.rollback()
        state.depth += 1
        try:
            yield conn
        except BaseException:
            state.depth -= 1
            self._undo(conn, savepoint)
            raise
        state.depth -= 1
        if savepoint is None:
            try:
                conn.commit()
            except BaseException:
                self._undo(conn, None)
                raise
        elif conn.in_transaction:
            conn.execute(f"RELEASE {savepoint}")

    @staticmethod
    def _undo(conn: sqlite3.Connection, savepoint: str | None) -> None:
        """Roll back one level without masking the exception that caused it."""
        try:
            if savepoint is None:
                conn.rollback()
            elif conn.in_transaction:
                conn.execute(f"ROLLBACK TO {savepoint}")
                conn.execute(f"RELEASE {savepoint}")
        except sqlite3.Error:
            # SQLite may already have rolled the whole transaction back (for example
            # after SQLITE_FULL); the original exception is the one worth raising.
            pass

    @staticmethod
    def _begin_immediate(conn: sqlite3.Connection) -> None:
        """Take the write lock up front, unless an enclosing level already opened a transaction."""
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")

    def close(self) -> None:
        """Close every connection this store opened, in all threads.

        Called from the app lifespan shutdown so the database, WAL and shared-memory files
        are released (Windows cannot delete open files). The store stays usable: the next
        operation in any thread opens a fresh connection.
        """
        with self._lock:
            self._generation += 1
            connections = list(self._registry)
            self._registry.clear()
        for conn in connections:
            _close_quietly(conn)

    def _migrate(self) -> None:
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError(f"Database schema {version} is newer than this QuotaMesh build")
            if version == 0:
                conn.executescript(
                    """
                    BEGIN;
                    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    CREATE TABLE credentials (
                      id INTEGER PRIMARY KEY, provider_id TEXT NOT NULL, label TEXT NOT NULL,
                      plan_type TEXT NOT NULL, account_label TEXT, quota_group TEXT,
                      priority INTEGER NOT NULL DEFAULT 0, starting_credit_usd REAL,
                      trial_expires_at TEXT, base_url TEXT NOT NULL, fingerprint TEXT NOT NULL,
                      status TEXT NOT NULL DEFAULT 'ACTIVE', status_reason TEXT,
                      enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL
                    );
                    CREATE TABLE secrets (
                      credential_id INTEGER PRIMARY KEY REFERENCES credentials(id) ON DELETE CASCADE,
                      secret_value TEXT, env_name TEXT,
                      CHECK ((secret_value IS NOT NULL) != (env_name IS NOT NULL))
                    );
                    CREATE TABLE project_profiles (
                      id INTEGER PRIMARY KEY, name TEXT NOT NULL, slug TEXT NOT NULL UNIQUE,
                      allow_paid INTEGER NOT NULL DEFAULT 0, allow_trial INTEGER NOT NULL DEFAULT 1,
                      max_attempts INTEGER NOT NULL DEFAULT 1,
                      nonstream_deadline_s INTEGER NOT NULL DEFAULT 45,
                      first_event_timeout_s INTEGER NOT NULL DEFAULT 30,
                      paid_daily_cap_usd REAL, paid_monthly_cap_usd REAL,
                      enabled INTEGER NOT NULL DEFAULT 1
                    );
                    CREATE TABLE profile_targets (
                      profile_id INTEGER NOT NULL REFERENCES project_profiles(id) ON DELETE CASCADE,
                      position INTEGER NOT NULL, provider_id TEXT NOT NULL, model TEXT NOT NULL,
                      credential_id INTEGER REFERENCES credentials(id),
                      PRIMARY KEY (profile_id, position)
                    );
                    CREATE TABLE attempts (
                      id INTEGER PRIMARY KEY, ts TEXT NOT NULL, request_id TEXT NOT NULL,
                      profile_id INTEGER NOT NULL, client_label TEXT,
                      attempt_idx INTEGER NOT NULL, provider_id TEXT NOT NULL, model TEXT NOT NULL,
                      credential_id INTEGER, outcome TEXT NOT NULL, http_status INTEGER,
                      error_class TEXT, latency_ms INTEGER, streamed INTEGER NOT NULL,
                      input_tokens INTEGER, output_tokens INTEGER,
                      provider_cost_usd REAL, estimated_cost_usd REAL
                    );
                    CREATE INDEX attempts_recent ON attempts(ts DESC);
                    PRAGMA user_version=1;
                    COMMIT;
                    """
                )
            if version < 2:
                conn.executescript("""
                    BEGIN;
                    ALTER TABLE project_profiles ADD COLUMN allow_unknown_price INTEGER NOT NULL DEFAULT 0;
                    ALTER TABLE profile_targets ADD COLUMN input_price REAL;
                    ALTER TABLE profile_targets ADD COLUMN output_price REAL;
                    ALTER TABLE attempts ADD COLUMN paid INTEGER NOT NULL DEFAULT 0;
                    ALTER TABLE attempts ADD COLUMN skipped_json TEXT;
                    CREATE TABLE quota_state (
                      quota_group TEXT NOT NULL, model TEXT NOT NULL, status TEXT NOT NULL,
                      until TEXT, strikes INTEGER NOT NULL DEFAULT 0, reason TEXT,
                      PRIMARY KEY(quota_group, model)
                    );
                    CREATE TABLE daily_usage (
                      day TEXT NOT NULL, profile_id INTEGER NOT NULL,
                      cost_usd REAL NOT NULL DEFAULT 0, unknown_cost INTEGER NOT NULL DEFAULT 0,
                      PRIMARY KEY(day, profile_id)
                    );
                    UPDATE project_profiles SET max_attempts=5;
                    UPDATE attempts SET paid=1 WHERE credential_id IN
                        (SELECT id FROM credentials WHERE plan_type IN ('PAID','UNKNOWN'));
                    INSERT INTO daily_usage(day,profile_id,cost_usd,unknown_cost)
                        SELECT substr(ts,1,10),profile_id,0,count(*) FROM attempts
                        WHERE paid=1 GROUP BY substr(ts,1,10),profile_id;
                    PRAGMA user_version=2;
                    COMMIT;
                """)
            if version < 3:
                conn.executescript("""
                    BEGIN;
                    ALTER TABLE credentials ADD COLUMN deleted_at TEXT;
                    ALTER TABLE project_profiles ADD COLUMN deleted_at TEXT;
                    ALTER TABLE attempts ADD COLUMN plan_type TEXT;
                    ALTER TABLE attempts ADD COLUMN credential_label TEXT;
                    ALTER TABLE attempts ADD COLUMN profile_slug TEXT;
                    CREATE TABLE usage_rollups (
                      day TEXT NOT NULL, profile_id INTEGER NOT NULL, credential_id INTEGER NOT NULL,
                      provider_id TEXT NOT NULL, model TEXT NOT NULL, plan_type TEXT NOT NULL,
                      attempts INTEGER NOT NULL, routed_requests INTEGER NOT NULL, failures INTEGER NOT NULL,
                      input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
                      input_missing INTEGER NOT NULL, output_missing INTEGER NOT NULL,
                      provider_cost_usd REAL NOT NULL, estimated_cost_usd REAL NOT NULL,
                      provider_cost_count INTEGER NOT NULL, estimated_cost_count INTEGER NOT NULL,
                      unknown_cost INTEGER NOT NULL, last_success_at TEXT, last_error_at TEXT,
                      last_error_class TEXT, last_seen_at TEXT NOT NULL, last_latency_ms INTEGER,
                      PRIMARY KEY(day,profile_id,credential_id,provider_id,model,plan_type)
                    );
                    CREATE INDEX attempts_request ON attempts(request_id,id);
                    CREATE INDEX usage_credential ON usage_rollups(credential_id,day);
                    CREATE INDEX usage_profile ON usage_rollups(profile_id,day);
                    UPDATE attempts SET
                      plan_type=COALESCE((SELECT plan_type FROM credentials WHERE id=credential_id),'UNKNOWN'),
                      credential_label=COALESCE((SELECT label FROM credentials WHERE id=credential_id),'Removed credential'),
                      profile_slug=COALESCE((SELECT slug FROM project_profiles WHERE id=profile_id),'Removed profile');
                    UPDATE attempts SET estimated_cost_usd=0,provider_cost_usd=NULL
                      WHERE outcome!='OK' AND http_status>=400 AND provider_cost_usd=0;
                    INSERT OR REPLACE INTO settings(key,value) VALUES('usage_coverage','complete gateway observations since installation');
                """)
                if version:
                    conn.execute(
                        "UPDATE settings SET value=? WHERE key='usage_coverage'",
                        (
                            "retained history before schema v3; complete gateway observations afterwards",
                        ),
                    )
                from quotamesh.usage import record_rollup

                for row in conn.execute("SELECT * FROM attempts ORDER BY id"):
                    record_rollup(conn, dict(row))
                conn.execute("PRAGMA user_version=3")
            if version < 4:
                if not conn.in_transaction:
                    conn.execute("BEGIN")
                # Written by versions 0.2 and earlier only.
                conn.execute("""CREATE TABLE credential_checks (
                    credential_id INTEGER NOT NULL REFERENCES credentials(id),
                    revision TEXT NOT NULL, base_url TEXT NOT NULL, checked_at TEXT NOT NULL,
                    mode TEXT NOT NULL, outcome TEXT NOT NULL, http_status INTEGER,
                    latency_ms INTEGER, models_json TEXT NOT NULL DEFAULT '[]',
                    request_id TEXT, PRIMARY KEY(credential_id,mode)
                )""")
                conn.execute("PRAGMA user_version=4")
            if version < 5:
                if not conn.in_transaction:
                    conn.execute("BEGIN")
                conn.execute("ALTER TABLE attempts ADD COLUMN ttfb_ms INTEGER")
                conn.execute("ALTER TABLE usage_rollups ADD COLUMN last_ttfb_ms INTEGER")
                # Written by versions 0.2 and earlier only.
                conn.execute("""CREATE TABLE rate_observations (
                    credential_id INTEGER NOT NULL, revision TEXT NOT NULL,
                    quota_group TEXT NOT NULL, model TEXT NOT NULL, dimension TEXT NOT NULL,
                    remaining INTEGER NOT NULL, window TEXT NOT NULL, observed_at TEXT NOT NULL,
                    reset_at TEXT, stale_at TEXT NOT NULL,
                    PRIMARY KEY(credential_id,model,dimension)
                )""")
                conn.execute("PRAGMA user_version=5")
            if version < 6:
                # Overwrite replaced pages, so earlier plain-text keys do not linger on disk.
                conn.execute("PRAGMA secure_delete=ON")
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                self._migrate_vault(conn, upgrade=version > 0)
                conn.execute("PRAGMA user_version=6")
            else:
                self.vault = self._open_vault(conn)
            if version < 7:
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                self._migrate_accounts(conn)
                conn.execute("PRAGMA user_version=7")
            if version < 8:
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                self._migrate_care(conn)
                conn.execute("PRAGMA user_version=8")
        if os.name != "nt":
            self.path.chmod(0o600)

    def _migrate_vault(self, conn: sqlite3.Connection, *, upgrade: bool) -> None:
        """Schema v6: encrypted values, owners, projects as folders, sightings and events."""
        for column in (
            "kind TEXT NOT NULL DEFAULT 'ai'",
            "owner TEXT",
            "hint TEXT NOT NULL DEFAULT ''",
            "digest TEXT NOT NULL DEFAULT ''",
            "username TEXT",
            "note TEXT",
            "source TEXT NOT NULL DEFAULT 'manual'",
            "credit_used_usd REAL NOT NULL DEFAULT 0",
            "credit_unknown INTEGER NOT NULL DEFAULT 0",
            "credit_set_at TEXT",
            "balance_json TEXT",
            "checked_at TEXT",
            "next_check_at TEXT",
            "last_used_at TEXT",
        ):
            conn.execute("ALTER TABLE credentials ADD COLUMN " + column)
        for column in (
            "path TEXT",
            "owner TEXT",
            "token TEXT",
            "token_digest TEXT",
            "connected_at TEXT",
            "last_request_at TEXT",
        ):
            conn.execute("ALTER TABLE project_profiles ADD COLUMN " + column)
        for statement in (
            "CREATE INDEX credentials_digest ON credentials(digest)",
            "CREATE UNIQUE INDEX projects_path ON project_profiles(path) WHERE path IS NOT NULL",
            """CREATE UNIQUE INDEX projects_token ON project_profiles(token_digest)
                WHERE token_digest IS NOT NULL""",
            """CREATE TABLE folders (
                id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, added_at TEXT NOT NULL,
                scanned_at TEXT, files INTEGER NOT NULL DEFAULT 0, problem TEXT
            )""",
            """CREATE TABLE sightings (
                id INTEGER PRIMARY KEY,
                credential_id INTEGER NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
                project_id INTEGER NOT NULL REFERENCES project_profiles(id) ON DELETE CASCADE,
                file TEXT NOT NULL, line INTEGER NOT NULL, name TEXT NOT NULL,
                commented INTEGER NOT NULL DEFAULT 0, linked INTEGER NOT NULL DEFAULT 0,
                seen_at TEXT NOT NULL, gone_at TEXT,
                UNIQUE(credential_id, file, name)
            )""",
            "CREATE INDEX sightings_project ON sightings(project_id)",
            "CREATE INDEX sightings_file ON sightings(file)",
            """CREATE TABLE connections (
                id INTEGER PRIMARY KEY,
                project_id INTEGER NOT NULL REFERENCES project_profiles(id) ON DELETE CASCADE,
                service TEXT NOT NULL, file TEXT NOT NULL, edits TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE events (
                id INTEGER PRIMARY KEY, ts TEXT NOT NULL, kind TEXT NOT NULL,
                credential_id INTEGER, project_id INTEGER, detail TEXT NOT NULL DEFAULT ''
            )""",
        ):
            conn.execute(statement)

        self.vault = self._create_vault(conn)
        rows = conn.execute(
            "SELECT c.id,s.secret_value,s.env_name FROM credentials c "
            "JOIN secrets s ON s.credential_id=c.id"
        ).fetchall()
        for row in rows:
            secret = row["secret_value"]
            values = self._identity(secret, row["env_name"])
            if secret is not None:
                sealed = self.vault.seal(secret, f"credential:{row['id']}")
                if self.vault.open(sealed, f"credential:{row['id']}") != secret:
                    raise VaultError("Encrypting a saved key could not be verified.")
                conn.execute(
                    "UPDATE secrets SET secret_value=? WHERE credential_id=?", (sealed, row["id"])
                )
            conn.execute(
                "UPDATE credentials SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
                [*values.values(), row["id"]],
            )
        conn.execute(
            "UPDATE credentials SET credit_used_usd=COALESCE((SELECT "
            "sum(provider_cost_usd+estimated_cost_usd) FROM usage_rollups "
            "WHERE credential_id=credentials.id),0) WHERE starting_credit_usd IS NOT NULL"
        )
        if upgrade and rows:
            self._set(conn, "scrub_pending", "1")

    def _migrate_accounts(self, conn: sqlite3.Connection) -> None:
        """Schema v7: tags, accounts, end dates, kept .env files and other devices."""
        for table, columns in {
            "credentials": (
                "uid TEXT NOT NULL DEFAULT ''",  # the same on every device
                "tags TEXT NOT NULL DEFAULT '[]'",
                "variable TEXT",  # the name it was found or pasted under
                "email TEXT",
                "site TEXT",  # the website of a login
                "account_json TEXT",  # what the service itself reports
                "login_id INTEGER",  # the saved password of this account
                "expires_at TEXT",
                "expires_source TEXT",  # service, value or entered
                "testable INTEGER NOT NULL DEFAULT 1",
                "edited_at TEXT",  # last change made by the person, for other devices
            ),
            "project_profiles": ("remote TEXT", "git_email TEXT"),
            "sightings": ("tracked INTEGER NOT NULL DEFAULT 0",),  # the file is in Git
            "folders": ("read_at TEXT",),  # start of the last scan; code is re-read since then
        }.items():
            for column in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
        for statement in (
            """CREATE TABLE devices (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, system TEXT NOT NULL DEFAULT '',
                synced_at TEXT NOT NULL
            )""",
            """CREATE TABLE remote_places (
                device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
                credential_id INTEGER NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
                project TEXT NOT NULL, remote TEXT, file TEXT NOT NULL, line INTEGER NOT NULL,
                name TEXT NOT NULL, commented INTEGER NOT NULL DEFAULT 0
            )""",
            "CREATE INDEX remote_places_key ON remote_places(credential_id)",
            # Copies of .env files, sealed. Without a device they are this computer's own.
            """CREATE TABLE env_files (
                id INTEGER PRIMARY KEY,
                device_id TEXT REFERENCES devices(id) ON DELETE CASCADE,
                project_id INTEGER REFERENCES project_profiles(id) ON DELETE CASCADE,
                project TEXT NOT NULL, remote TEXT, file TEXT NOT NULL, content TEXT NOT NULL,
                digest TEXT NOT NULL, saved_at TEXT NOT NULL, current INTEGER NOT NULL DEFAULT 1
            )""",
            "CREATE INDEX env_files_project ON env_files(project_id)",
        ):
            conn.execute(statement)
        from quotamesh.library import facts_of

        for row in conn.execute(
            "SELECT c.*,s.secret_value,(SELECT name FROM sightings g WHERE g.credential_id=c.id "
            "ORDER BY g.id LIMIT 1) AS variable_name FROM credentials c "
            "LEFT JOIN secrets s ON s.credential_id=c.id"
        ).fetchall():
            values: dict[str, Any] = {
                "uid": secrets.token_hex(12),
                "variable": row["variable_name"],
            }
            if row["secret_value"] is not None:
                value = self.vault.open(row["secret_value"], f"credential:{row['id']}")
                values |= facts_of(row["variable_name"] or "KEY", value, row)
                same = identity(row["kind"], row["provider_id"], row["username"], value)
                values["digest"] = self.vault.digest(same)
                if not values["testable"]:
                    # Earlier versions sent these to the check and showed them as rejected.
                    values |= {"status": "ACTIVE", "status_reason": None}
                    values |= {"checked_at": None, "next_check_at": None}
            conn.execute(
                "UPDATE credentials SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
                [*values.values(), row["id"]],
            )

    def _migrate_care(self, conn: sqlite3.Connection) -> None:
        """Schema v8: the check-up of projects, replaced keys, reminders and what was waved off."""
        for table, column in (
            ("credentials", "replaced_at TEXT"),  # another key took over in the files
            ("credentials", "renew_at TEXT"),  # when the person wants to change it
            ("credentials", "credit_ends_at TEXT"),
            ("credentials", "paid_at TEXT"),  # the person has just paid, so look again soon
            ("credentials", "sign_in TEXT"),  # with Google, GitHub, an email address
            ("credentials", "arrived_at TEXT"),  # when another device's value came to this one
            ("project_profiles", "checkup TEXT"),  # see care.py; names only
            ("folders", "unread TEXT"),  # files the last scan could not read: [{file, why}]
            # Which of the other device's projects it is, as two may have the same name.
            ("remote_places", "origin TEXT"),
            ("env_files", "origin TEXT"),
        ):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
        # Notices the person does not want to see again.
        conn.execute("CREATE TABLE waved_off (subject TEXT PRIMARY KEY, created_at TEXT NOT NULL)")
        # Whom a key was shared with, as typed when sharing.
        conn.execute(
            """CREATE TABLE given (
                credential_id INTEGER NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
                person TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY (credential_id, person)
            )"""
        )
        # Before, the preview of an address showed all of a webhook.
        for row in conn.execute(
            "SELECT c.id,c.kind,s.secret_value FROM credentials c JOIN secrets s "
            "ON s.credential_id=c.id WHERE c.hint LIKE 'http%' AND s.secret_value IS NOT NULL"
        ).fetchall():
            value = self.vault.open(row["secret_value"], f"credential:{row['id']}")
            conn.execute(
                "UPDATE credentials SET hint=? WHERE id=?", (mask(value, row["kind"]), row["id"])
            )

    @staticmethod
    def _set(conn: sqlite3.Connection, key: str, value: str | None) -> None:
        if value is None:
            conn.execute("DELETE FROM settings WHERE key=?", (key,))
        else:
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (key, value))

    def setting(self, key: str, default: str | None = None) -> str | None:
        with self.connection() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return row[0] if row else default

    def set_setting(self, key: str, value: str | None) -> None:
        with self.connection() as conn:
            self._set(conn, key, value)

    def _create_vault(self, conn: sqlite3.Connection) -> Vault:
        vault_id, master = secrets.token_hex(8), secrets.token_bytes(32)
        location = save_master(self.data_dir, vault_id, master, keychain=self._keychain)
        vault = Vault(master)
        self._set(conn, "vault_id", vault_id)
        self._set(conn, "vault_location", location)
        self._set(conn, "vault_check", vault.seal(vault_id, "vault"))
        return vault

    def _open_vault(self, conn: sqlite3.Connection) -> Vault:
        saved = dict(conn.execute("SELECT key,value FROM settings WHERE key LIKE 'vault_%'"))
        vault = Vault(load_master(self.data_dir, saved["vault_id"], saved["vault_location"]))
        vault.open(saved["vault_check"], "vault")  # Proves this is the key that sealed the rows.
        return vault

    def _scrub(self) -> None:
        """Rebuild the file once after the upgrade, so no plain-text key remains in free pages."""
        if self.setting("scrub_pending") is None:
            return
        conn = self._thread_connection().conn
        try:
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            LOG.warning("Could not compact the upgraded database yet; it is retried next start")
            return
        self.set_setting("scrub_pending", None)

    def _identity(self, secret: str | None, env: str | None) -> dict[str, str]:
        """Columns that recognise one value again without revealing it."""
        if secret is None:
            digest = self.vault.digest("env:" + (env or ""))
            return {"digest": "", "fingerprint": digest[:12], "hint": "$" + (env or "")}
        digest = self.vault.digest(secret)
        return {"digest": digest, "fingerprint": digest[:12], "hint": mask(secret)}

    def _save_secret(self, conn, identifier, secret, env) -> None:
        sealed = None if secret is None else self.vault.seal(secret, f"credential:{identifier}")
        conn.execute(
            "INSERT INTO secrets(credential_id,secret_value,env_name) VALUES(?,?,?) "
            "ON CONFLICT(credential_id) DO UPDATE SET "
            "secret_value=excluded.secret_value,env_name=excluded.env_name",
            (identifier, sealed, env),
        )

    def _opened(self, row: sqlite3.Row, identifier: str = "id") -> dict[str, Any]:
        """A credential row joined with its secret, decrypted for immediate use."""
        values = dict(row)
        if values["secret_value"] is not None:
            values["secret_value"] = self.vault.open(
                values["secret_value"], f"credential:{values[identifier]}"
            )
        return values

    def reveal(self, identifier: int) -> str | None:
        """The current value of one key, or None when it is gone."""
        with self.connection() as conn:
            row = conn.execute(
                "SELECT s.* FROM secrets s JOIN credentials c ON c.id=s.credential_id "
                "WHERE c.id=? AND c.deleted_at IS NULL",
                (identifier,),
            ).fetchone()
        if not row:
            return None
        opened = self._opened(row, "credential_id")
        return opened["secret_value"] or os.environ.get(opened["env_name"] or "") or None

    def _find_duplicate(self, conn, provider, base_url, secret, env, exclude=0):
        """ID of saved access with the same reference or effective secret, if any."""
        effective = secret or os.environ.get(env or "")
        digest = self.vault.digest(effective) if effective else None
        for row in conn.execute(
            "SELECT c.id,c.digest,s.env_name FROM credentials c JOIN secrets s "
            "ON c.id=s.credential_id WHERE c.deleted_at IS NULL AND c.provider_id=? "
            "AND c.base_url=? AND c.id!=?",
            (provider, base_url, exclude),
        ):
            other = os.environ.get(row["env_name"] or "")
            if env and env == row["env_name"]:
                return row["id"]
            if digest and digest == (row["digest"] or (self.vault.digest(other) if other else "")):
                return row["id"]
        return None

    def _reject_duplicate(self, conn, provider, base_url, secret, env, exclude=0):
        if self._find_duplicate(conn, provider, base_url, secret, env, exclude) is not None:
            raise DuplicateCredential("This key is already saved.")

    def gateway_key(self) -> str:
        """For apps that call ``/v1``; `quotamesh key` prints it."""
        return self._local_key("gateway-key")

    def cli_key(self) -> str:
        """For the command line to manage the running app. No command prints it."""
        return self._local_key("cli-key")

    def _local_key(self, name: str) -> str:
        """A secret of this data folder, made on first use and readable by its owner only."""
        path = self.data_dir / name
        if not path.exists():
            key = secrets.token_urlsafe(32)
            try:
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    stream.write(key + "\n")
        return path.read_text(encoding="utf-8").strip()

    def record_attempt(self, **values: Any) -> None:
        values.setdefault("ttfb_ms", None)
        columns = (
            "ts",
            "request_id",
            "profile_id",
            "client_label",
            "attempt_idx",
            "provider_id",
            "model",
            "credential_id",
            "outcome",
            "http_status",
            "error_class",
            "latency_ms",
            "streamed",
            "input_tokens",
            "output_tokens",
            "provider_cost_usd",
            "estimated_cost_usd",
            "paid",
            "skipped_json",
            "plan_type",
            "credential_label",
            "profile_slug",
            "ttfb_ms",
        )
        with self.connection() as conn:
            # Legacy callers can omit snapshots; gateway callers supply immutable attempt metadata.
            if not values.get("plan_type"):
                row = conn.execute(
                    "SELECT plan_type,label FROM credentials WHERE id=?",
                    (values.get("credential_id"),),
                ).fetchone()
                values["plan_type"] = row["plan_type"] if row else "UNKNOWN"
                values["credential_label"] = row["label"] if row else "Removed credential"
            if not values.get("profile_slug"):
                row = conn.execute(
                    "SELECT slug FROM project_profiles WHERE id=?", (values["profile_id"],)
                ).fetchone()
                values["profile_slug"] = row["slug"] if row else "Removed profile"
            conn.execute(
                f"INSERT INTO attempts ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
                [values.get(column, 0 if column == "paid" else None) for column in columns],
            )

            if values.get("paid"):
                cost = values.get("provider_cost_usd")
                if cost is None:
                    cost = values.get("estimated_cost_usd")
                conn.execute(
                    """INSERT INTO daily_usage(day,profile_id,cost_usd,unknown_cost)
                    VALUES (?,?,?,?) ON CONFLICT(day,profile_id) DO UPDATE SET
                    cost_usd=cost_usd+excluded.cost_usd,
                    unknown_cost=unknown_cost+excluded.unknown_cost""",
                    (values["ts"][:10], values["profile_id"], cost or 0, int(cost is None)),
                )

            from quotamesh.usage import record_rollup

            record_rollup(conn, values)
            if values.get("credential_id"):
                cost = values.get("provider_cost_usd")
                if cost is None:
                    cost = values.get("estimated_cost_usd")
                conn.execute(
                    "UPDATE credentials SET last_used_at=?,credit_used_usd=credit_used_usd+?,"
                    "credit_unknown=credit_unknown+? WHERE id=?",
                    (values["ts"], cost or 0, int(cost is None), values["credential_id"]),
                )
        if next(self._inserts) % self.PRUNE_EVERY == 0:
            self._prune_after_insert(values["ts"])

    def _prune_after_insert(self, ts: str) -> None:
        """Periodic retention; a failure here never un-records the committed attempt."""
        try:
            now = datetime.fromisoformat(ts)
        except (TypeError, ValueError):
            now = datetime.now(UTC)
        try:
            self.prune_history(now)
        except sqlite3.Error:
            LOG.warning("Could not prune request history; it is retried later")

    def recent_attempts(self, limit: int = 10) -> list[dict[str, Any]]:
        with self.connection() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    """SELECT ts, request_id, provider_id, model, outcome, http_status,
                          latency_ms, ttfb_ms, streamed, attempt_idx, error_class, skipped_json,
                          provider_cost_usd, estimated_cost_usd, profile_slug, credential_label,
                          plan_type FROM attempts ORDER BY id DESC LIMIT ?""",
                    (limit,),
                )
            ]

    def routing_snapshot(self, now, slug="default"):
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM project_profiles WHERE slug=? AND deleted_at IS NULL", (slug,)
            ).fetchone()
            profile = dict(row) if row else None
            targets = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM profile_targets WHERE profile_id=? ORDER BY position",
                    (profile["id"] if profile else -1,),
                )
            ]
            credentials = [
                self._opened(r)
                for r in conn.execute(
                    "SELECT c.*,s.secret_value,s.env_name FROM credentials c "
                    "JOIN secrets s ON c.id=s.credential_id "
                    "WHERE c.deleted_at IS NULL AND c.kind!='id' AND c.status_reason IS NOT ?",
                    (OWN_ADDRESS,),
                )
            ]
            states = {
                (r["quota_group"], r["model"]): dict(r)
                for r in conn.execute("SELECT * FROM quota_state")
            }
            day, month = now.date().isoformat(), now.strftime("%Y-%m")
            usage = {
                "daily": 0,
                "monthly": 0,
                "unknown": False,
                "unknown_daily": False,
                "unknown_monthly": False,
            }
            for r in conn.execute(
                "SELECT * FROM daily_usage WHERE profile_id=? AND day LIKE ?",
                (profile["id"] if profile else -1, month + "%"),
            ):
                usage["monthly"] += r["cost_usd"]
                usage["unknown"] |= bool(r["unknown_cost"])
                usage["unknown_monthly"] |= bool(r["unknown_cost"])
                if r["day"] == day:
                    usage["daily"] += r["cost_usd"]
                    usage["unknown_daily"] |= bool(r["unknown_cost"])
            return profile, targets, credentials, states, usage

    def add_credential(self, **values):
        now = utc_now()
        secret = values.pop("secret_value")
        env = values.pop("env_name")
        values.update(
            uid=secrets.token_hex(12),
            created_at=now,
            updated_at=now,
            **(self._identity(secret, env) | {k: values[k] for k in ("hint",) if k in values}),
        )
        with self.connection() as conn:
            self._begin_immediate(conn)
            self._reject_duplicate(conn, values["provider_id"], values["base_url"], secret, env)
            cursor = conn.execute(
                f"INSERT INTO credentials ({','.join(values)}) VALUES ({','.join('?' for _ in values)})",
                list(values.values()),
            )
            identifier = cursor.lastrowid
            self._save_secret(conn, identifier, secret, env)
            return identifier

    def apply_outcome(self, decision, outcome, now):
        from quotamesh.engine.classify import next_quota_state

        if outcome.scope == "credential":
            with self.connection() as conn:
                conn.execute(
                    "UPDATE credentials SET status=?,status_reason=?,updated_at=? WHERE id=? "
                    "AND (fingerprint=? OR ? IS NULL)",
                    (
                        outcome.state,
                        outcome.kind,
                        now.isoformat(),
                        decision["credential_id"],
                        decision.get("credential_revision"),
                        decision.get("credential_revision"),
                    ),
                )
        elif outcome.scope == "quota" or outcome.kind == "ok":
            with self.connection() as conn:
                key = (decision["quota_group"], decision["model"])
                row = conn.execute(
                    "SELECT * FROM quota_state WHERE quota_group=? AND model=?", key
                ).fetchone()
                if (
                    outcome.kind == "ok"
                    and row
                    and row["until"]
                    and datetime.fromisoformat(row["until"]) > now
                ):
                    # A success already in flight must not erase a more recent throttle.
                    return
                state = next_quota_state(dict(row) if row else {}, outcome, now)
                if row and all(row[name] == state[name] for name in state):
                    return  # Steady-state success: skip a write that would change nothing.
                conn.execute(
                    """INSERT INTO quota_state VALUES(?,?,?,?,?,?)
                    ON CONFLICT(quota_group,model) DO UPDATE SET status=excluded.status,
                    until=excluded.until,strikes=excluded.strikes,reason=excluded.reason""",
                    (*key, state["status"], state["until"], state["strikes"], state["reason"]),
                )

    def aliases(self):
        """Slugs callable as ``qm/<slug>``: profiles with a target. Scanned projects have none."""
        with self.connection() as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT slug FROM project_profiles p WHERE deleted_at IS NULL AND enabled=1 "
                    "AND EXISTS(SELECT 1 FROM profile_targets t WHERE t.profile_id=p.id) "
                    "ORDER BY id"
                )
            ]

    def delete_credential(self, identifier, at: str | None = None):
        with self.connection() as conn:
            row = conn.execute(
                "SELECT created_at,edited_at FROM credentials WHERE id=? AND deleted_at IS NULL",
                (identifier,),
            ).fetchone()
            if not row:
                raise LookupError("Credential not found")
            # An old qm/ route that named this key goes with it.
            conn.execute("DELETE FROM profile_targets WHERE credential_id=?", (identifier,))
            conn.execute(
                "UPDATE credentials SET deleted_at=?,enabled=0,status='DISABLED' WHERE id=?",
                (later(row["created_at"], row["edited_at"], at), identifier),
            )
            conn.execute("DELETE FROM secrets WHERE credential_id=?", (identifier,))

    def settle_accounting(self) -> bool:
        """Count a paid request whose record was lost as an unknown amount on its day.

        A route with a spending limit then waits for the next UTC day or month, as it does for any
        unknown cost. False means that storage still refuses writes.
        """
        try:
            lost = self.accounting_marker.stat().st_mtime
        except FileNotFoundError:
            return True
        except OSError:
            return False
        day = datetime.fromtimestamp(lost, UTC).date().isoformat()
        try:
            with self.connection() as conn:
                conn.execute(
                    "INSERT INTO daily_usage(day,profile_id,cost_usd,unknown_cost) "
                    "SELECT ?,id,0,1 FROM project_profiles WHERE deleted_at IS NULL "
                    "ON CONFLICT(day,profile_id) DO UPDATE SET unknown_cost=unknown_cost+1",
                    (day,),
                )
            self.accounting_marker.unlink(missing_ok=True)
        except (sqlite3.Error, OSError):
            LOG.warning("Could not settle a lost record of paid use; it is retried next start")
            return False
        return True

    def prune_history(self, now, max_rows=50000, days=30):
        with self.connection() as conn:
            conn.execute(
                "DELETE FROM attempts WHERE ts<?", ((now - timedelta(days=days)).isoformat(),)
            )
            # Keep complete request traces when the row limit cuts through a multi-attempt request.
            conn.execute(
                "DELETE FROM attempts WHERE request_id IN "
                "(SELECT request_id FROM attempts ORDER BY id DESC LIMIT -1 OFFSET ?)",
                (max_rows,),
            )
