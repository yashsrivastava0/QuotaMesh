"""Passphrase-protected recovery file: the vault's master key plus every saved key.

It answers two different accidents. If only the operating system's copy of the master key is
lost, the file unlocks the existing database. If the whole computer is lost, it rebuilds the
saved keys in a new one.
"""

from __future__ import annotations

import base64
import os
import secrets
import sqlite3
from contextlib import suppress
from pathlib import Path

from quotamesh.exchange import RECOVERED, collect, collect_files, join, join_device
from quotamesh.library import Library
from quotamesh.store import Store, utc_now
from quotamesh.vault import (
    Vault,
    VaultError,
    keychain_enabled,
    read_recovery,
    save_master,
    write_recovery,
)

PROJECT_FIELDS = ("name", "slug", "path", "owner", "connected_at")


def export(store: Store, passphrase: str) -> bytes:
    """The content of a recovery file. It counts as saved only after :func:`mark_saved`."""
    library = Library(store)
    return write_recovery(
        {
            "projects": _connected_projects(store),
            "vault_id": store.setting("vault_id"),
            "master": base64.b64encode(store.vault.master_key()).decode("ascii"),
            "created_at": utc_now(),
            "files": collect_files(library),
            **collect(library),
        },
        passphrase,
    )


def mark_saved(store: Store, taken: str) -> None:
    """A file with everything up to ``taken`` is safely stored.

    Connect takes real keys out of project files on the strength of this.
    """
    store.set_setting("recovery_saved_at", taken)


def write_private(path: Path, content: bytes) -> None:
    """Put a complete file that only this person can read in place, or leave what was there."""
    path = Path(os.path.realpath(path))  # a link stays a link
    temporary = path.with_name(f".quotamesh-{secrets.token_hex(6)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        with os.fdopen(os.open(temporary, flags, 0o600), "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        with suppress(OSError):
            temporary.unlink()  # gone already when all went well


def _connected_projects(store: Store) -> list[dict]:
    """Connected folders with their tokens and original lines, so they work again after a loss."""
    projects = []
    with store.connection() as conn:
        for row in conn.execute(
            f"SELECT id,token,{','.join(PROJECT_FIELDS)} FROM project_profiles "
            "WHERE connected_at IS NOT NULL AND token IS NOT NULL AND deleted_at IS NULL"
        ).fetchall():
            project = {name: row[name] for name in PROJECT_FIELDS}
            project["token"] = store.vault.open(row["token"], f"project:{row['id']}")
            project["connections"] = [
                {
                    "service": c["service"],
                    "file": c["file"],
                    "created_at": c["created_at"],
                    "edits": store.vault.open(c["edits"], f"connection:{row['id']}"),
                }
                for c in conn.execute(
                    "SELECT * FROM connections WHERE project_id=? ORDER BY id", (row["id"],)
                )
            ]
            projects.append(project)
    return projects


def _restore_projects(store: Store, projects: list[dict]) -> None:
    with store.connection() as conn:
        for project in projects:
            if conn.execute(
                "SELECT 1 FROM project_profiles WHERE token_digest=? AND connected_at IS NOT NULL "
                "AND deleted_at IS NULL",
                (store.vault.digest(project["token"]),),
            ).fetchone():
                continue
            here = conn.execute(
                "SELECT * FROM project_profiles WHERE path=?", (project["path"],)
            ).fetchone()
            if here and here["connected_at"]:
                continue  # connected again here since then, with lines of its own
            if here:
                # QuotaMesh has scanned the folder before the restore. Its files hold the token.
                identifier = here["id"]
                conn.execute(
                    "UPDATE project_profiles SET owner=COALESCE(?,owner),connected_at=?,"
                    "deleted_at=NULL WHERE id=?",
                    (project["owner"], project["connected_at"], identifier),
                )
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO project_profiles(id,name,slug,max_attempts) "
                    "VALUES(1,'Default','default',5)"
                )
                slug = Library.free_slug(conn, project["slug"])
                identifier = conn.execute(
                    f"INSERT INTO project_profiles({','.join(PROJECT_FIELDS)},allow_paid,"
                    f"max_attempts) VALUES({','.join('?' for _ in PROJECT_FIELDS)},1,5)",
                    [(project | {"slug": slug})[name] for name in PROJECT_FIELDS],
                ).lastrowid
            conn.execute(
                "UPDATE project_profiles SET token=?,token_digest=? WHERE id=?",
                (
                    store.vault.seal(project["token"], f"project:{identifier}"),
                    store.vault.digest(project["token"]),
                    identifier,
                ),
            )
            for c in project["connections"]:
                conn.execute(
                    "INSERT INTO connections(project_id,service,file,edits,created_at) "
                    "VALUES(?,?,?,?,?)",
                    (
                        identifier,
                        c["service"],
                        c["file"],
                        store.vault.seal(c["edits"], f"connection:{identifier}"),
                        c["created_at"],
                    ),
                )


def _unlock(data_dir: Path, payload: dict) -> bool:
    """Put the master key back when this database belongs to the recovery file."""
    path = data_dir / "quotamesh.db"
    if not path.exists():
        return False
    conn = sqlite3.connect(path, timeout=5)
    try:
        saved = dict(conn.execute("SELECT key,value FROM settings WHERE key LIKE 'vault_%'"))
        if saved.get("vault_id") != payload["vault_id"]:
            return False
        master = base64.b64decode(payload["master"])
        Vault(master).open(saved["vault_check"], "vault")
        location = save_master(data_dir, saved["vault_id"], master, keychain=keychain_enabled())
        conn.execute("UPDATE settings SET value=? WHERE key='vault_location'", (location,))
        conn.commit()
    except sqlite3.Error:
        return False
    finally:
        conn.close()
    return True


def restore(data_dir: Path, content: bytes, passphrase: str) -> dict[str, int | bool]:
    """Unlock the matching database, then add any key from the file that it does not have."""
    payload = read_recovery(content, passphrase)
    try:
        unlocked = _unlock(data_dir, payload)
        store = Store(data_dir)
        library = Library(store)
        merged, _ = join(library, payload, "recovery")
        _restore_projects(store, payload.get("projects", []))
        if payload.get("files") and not unlocked:
            # A new computer: its .env files wait in Projects until they are put somewhere.
            join_device(library, RECOVERED, {"files": payload["files"]})
    except (KeyError, TypeError):
        raise VaultError("The recovery file is damaged.") from None
    store.close()
    return {"unlocked": unlocked, "added": len(merged.added), "total": len(payload["keys"])}
