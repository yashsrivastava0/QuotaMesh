"""Passphrase-protected recovery file: the vault's master key plus every saved key.

It answers two different accidents. If only the operating system's copy of the master key is
lost, the file unlocks the existing database. If the whole computer is lost, it rebuilds the
saved keys in a new one.
"""

from __future__ import annotations

import base64
import sqlite3
from pathlib import Path

from quotamesh.store import DuplicateCredential, Store, utc_now
from quotamesh.vault import (
    Vault,
    VaultError,
    keychain_enabled,
    read_recovery,
    save_master,
    write_recovery,
)

FIELDS = (
    "provider_id",
    "label",
    "plan_type",
    "base_url",
    "kind",
    "owner",
    "username",
    "note",
    "starting_credit_usd",
)


def export(store: Store, passphrase: str) -> bytes:
    keys = []
    with store.connection() as conn:
        rows = [
            dict(row)
            for row in conn.execute(
                f"SELECT id,{','.join(FIELDS)} FROM credentials WHERE deleted_at IS NULL"
            )
        ]
    for row in rows:
        value = store.reveal(row.pop("id"))
        if value is not None:
            keys.append(row | {"value": value})
    content = write_recovery(
        {
            "vault_id": store.setting("vault_id"),
            "master": base64.b64encode(store.vault.master_key()).decode("ascii"),
            "created_at": utc_now(),
            "keys": keys,
        },
        passphrase,
    )
    store.set_setting("recovery_saved_at", utc_now())
    return content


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
        added = 0
        for key in payload["keys"]:
            values = {name: key.get(name) for name in FIELDS}
            try:
                store.add_credential(
                    **values, source="recovery", secret_value=key["value"], env_name=None
                )
                added += 1
            except DuplicateCredential:
                continue
    except (KeyError, TypeError):
        raise VaultError("The recovery file is damaged.") from None
    store.close()
    return {"unlocked": unlocked, "added": added, "total": len(payload["keys"])}
