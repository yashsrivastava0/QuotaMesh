"""Encrypted storage, the v5 upgrade, and recovery. Synthetic values only."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import stat
import sys
import types
from pathlib import Path

import pytest
from conftest import REAL_SCRYPT
from qm_routes import rotate, rows
from typer.testing import CliRunner

from quotamesh import vault as vault_module
from quotamesh.cli import app as cli
from quotamesh.recovery import export, restore
from quotamesh.store import SCHEMA_VERSION, Store
from quotamesh.vault import KEY_FILE, Vault, VaultError, mask, read_recovery, write_recovery

GEMINI, CLAUDE = "fake-v5-gemini-key-0001", "fake-v5-claude-key-0002"


@pytest.fixture
def fake_keychain(monkeypatch):
    """An in-memory stand-in for the OS credential store."""
    saved = {}
    errors = types.ModuleType("keyring.errors")
    errors.KeyringError = type("KeyringError", (Exception,), {})
    keyring = types.ModuleType("keyring")
    keyring.errors = errors
    keyring.get_password = lambda service, name: saved.get((service, name))
    keyring.set_password = lambda service, name, value: saved.__setitem__((service, name), value)
    monkeypatch.setitem(sys.modules, "keyring", keyring)
    monkeypatch.setitem(sys.modules, "keyring.errors", errors)
    return saved


def v5_database(tmp_path):
    path = tmp_path / "quotamesh.db"
    conn = sqlite3.connect(path)
    conn.executescript((Path(__file__).parent / "fixtures/schema_v5.sql").read_text())
    conn.close()
    return path


def on_disk(tmp_path):
    return b"".join(p.read_bytes() for p in tmp_path.glob("quotamesh.db*"))


def test_sealed_values_are_bound_to_their_row_and_key():
    vault = Vault(b"k" * 32)
    sealed = vault.seal("secret-value", "credential:1")
    assert vault.open(sealed, "credential:1") == "secret-value"
    assert sealed != vault.seal("secret-value", "credential:1")  # fresh nonce every time
    for other, context in ((vault, "credential:2"), (Vault(b"x" * 32), "credential:1")):
        with pytest.raises(VaultError) as error:
            other.open(sealed, context)
        assert "secret-value" not in str(error.value)
    with pytest.raises(VaultError):
        vault.open("secret-value", "credential:1")  # plain text is never accepted as sealed
    assert "k" * 8 not in repr(vault)


def test_v5_upgrade_encrypts_every_key_and_leaves_no_plain_text(tmp_path):
    v5_database(tmp_path)
    assert GEMINI.encode() in on_disk(tmp_path)
    store = Store(tmp_path)
    assert store.reveal(1) == GEMINI and store.reveal(2) == CLAUDE
    with store.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        keys = conn.execute("SELECT * FROM credentials ORDER BY id").fetchall()
        assert [r["hint"] for r in keys][2] == "$OPENAI_API_KEY"
        assert keys[1]["starting_credit_usd"] == 20 and keys[1]["kind"] == "ai"
    assert rows(store, "usage_rollups")[0]["input_tokens"] == 10
    store.close()
    blob = on_disk(tmp_path)
    assert GEMINI.encode() not in blob and CLAUDE.encode() not in blob
    again = Store(tmp_path)
    assert again.reveal(1) == GEMINI and again.setting("scrub_pending") is None


def test_failed_upgrade_leaves_the_v5_database_untouched(tmp_path, monkeypatch):
    path = v5_database(tmp_path)
    monkeypatch.setattr(Vault, "open", lambda self, token, context: "something else")
    with pytest.raises(VaultError):
        Store(tmp_path)
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    assert conn.execute("SELECT secret_value FROM secrets WHERE credential_id=1").fetchone()[0] == (
        GEMINI
    )
    conn.close()


def test_new_and_rotated_keys_are_sealed_and_deduplicated(tmp_path):
    store = Store(tmp_path)
    values = {
        "provider_id": "custom",
        "label": "Key",
        "plan_type": "FREE",
        "base_url": "https://example.com/v1",
        "env_name": None,
    }
    first = store.add_credential(**values, secret_value="fake-plain-value-1")
    with pytest.raises(ValueError, match="already saved"):
        store.add_credential(**values, secret_value="fake-plain-value-1")
    rotate(store, first, "fake-plain-value-2")
    assert store.reveal(first) == "fake-plain-value-2"
    store.add_credential(**values, secret_value="fake-plain-value-1")
    store.close()
    assert b"fake-plain-value" not in on_disk(tmp_path)


def test_master_key_goes_to_the_keychain_and_is_never_silently_replaced(tmp_path, fake_keychain):
    store = Store(tmp_path, keychain=True)
    store.set_setting("probe", "1")
    assert store.setting("vault_location") == "keychain" and len(fake_keychain) == 1
    assert not (tmp_path / KEY_FILE).exists()
    assert Store(tmp_path, keychain=True).setting("probe") == "1"
    fake_keychain.clear()
    with pytest.raises(VaultError, match="quotamesh restore"):
        Store(tmp_path, keychain=True)
    assert not fake_keychain  # no new key was invented for the existing vault


def test_unusable_keychain_falls_back_to_a_private_file(tmp_path, fake_keychain, monkeypatch):
    monkeypatch.setattr(sys.modules["keyring"], "get_password", lambda *_: None)
    store = Store(tmp_path, keychain=True)
    assert store.setting("vault_location") == "file" and (tmp_path / KEY_FILE).exists()
    assert Store(tmp_path, keychain=True).setting("vault_location") == "file"


def test_wrong_key_file_is_rejected_before_any_use(tmp_path):
    Store(tmp_path).close()
    vault_module.save_master(tmp_path, "ignored", b"z" * 32, keychain=False)
    with pytest.raises(VaultError):
        Store(tmp_path)


def test_recovery_file_needs_its_passphrase(monkeypatch):
    assert REAL_SCRYPT == {"n": 2**17, "r": 8, "p": 1}
    monkeypatch.setitem(vault_module.SCRYPT, "n", REAL_SCRYPT["n"])
    content = write_recovery({"keys": ["fake-recovery-value"]}, "correct horse")
    assert b"fake-recovery-value" not in content
    assert read_recovery(content, "correct horse") == {"keys": ["fake-recovery-value"]}
    with pytest.raises(VaultError, match="passphrase"):
        read_recovery(content, "wrong horse!")
    with pytest.raises(ValueError, match="at least"):
        write_recovery({}, "short")
    for broken in (b"{}", b"not json", content.replace(b'"n": 131072', b'"n": 1073741824')):
        with pytest.raises(VaultError, match="not a QuotaMesh"):
            read_recovery(broken, "correct horse")


def test_recovery_unlocks_the_same_vault_and_rebuilds_a_new_one(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    v5_database(old)
    store = Store(old)
    content = export(store, "correct horse")
    assert store.setting("recovery_saved_at") is None  # nothing is on disk yet
    store.close()
    (old / KEY_FILE).unlink()  # the master key is lost, the database is not
    with pytest.raises(VaultError):
        Store(old)
    assert restore(old, content, "correct horse") == {"unlocked": True, "added": 0, "total": 2}
    assert Store(old).reveal(2) == CLAUDE
    # A different computer: nothing but the file.
    assert restore(new, content, "correct horse") == {"unlocked": False, "added": 2, "total": 2}
    rebuilt = Store(new)
    assert {rebuilt.reveal(1), rebuilt.reveal(2)} == {GEMINI, CLAUDE}


def test_a_failed_backup_counts_for_nothing_and_leaves_the_old_file(tmp_path, monkeypatch):
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "data"))
    file = tmp_path / "file.qmr"

    def backup(target):
        answers = "correct horse\ncorrect horse\n"
        return CliRunner().invoke(cli, ["backup", str(target)], input=answers)

    def saved_at():
        with contextlib.closing(Store(tmp_path / "data")) as store:
            return store.setting("recovery_saved_at")

    assert backup(tmp_path / "absent" / "file.qmr").exit_code == 1 and saved_at() is None
    monkeypatch.setattr(os, "fsync", lambda _: (_ for _ in ()).throw(OSError("disk is full")))
    result = backup(file)
    assert result.exit_code == 1 and "Could not write" in result.output
    assert saved_at() is None and not file.exists() and not list(tmp_path.glob("*.tmp"))
    monkeypatch.undo()
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "data"))
    assert backup(file).exit_code == 0 and saved_at()
    assert read_recovery(file.read_bytes(), "correct horse")["keys"] == []
    if os.name != "nt":
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize(
    "value,kind,expected",
    [
        ("sk-ant-api03-abcdefghijklmnopWXYZ", "ai", "sk-ant-…WXYZ"),
        ("AIzaSyA1234567890abcdefghijklmnop1234", "ai", "AIz…1234"),
        ("hunter2", "password", "••••••"),
        ("a-long-application-secret-value", "app", "••••••"),
        ("postgres://app:hunter2@db.example.com/main?x=hunter2", "database", None),
        ("https://hooks.zapier.com/hooks/catch/123/abc", "ai", "https://hooks.zapier.com/…/abc"),
        ("https://hook.eu1.make.com/ab3de5gh7jk9", "ai", "https://hook.eu1.make.com/…"),
        (f"https://{'aB3' * 9}@github.com/acme/shop", "other", "https://…@github.com/acme/shop"),
        ("https://api.example.com/v1/users", "other", "https://api.example.com/v1/users"),
    ],
)
def test_previews_identify_without_revealing(value, kind, expected):
    preview = mask(value, kind)
    if expected is None:
        assert preview == "postgres://app@db.example.com/main" and "hunter2" not in preview
    else:
        assert preview == expected
