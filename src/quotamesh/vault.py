"""Encryption for saved secrets, and where the key that unlocks them lives.

Every saved value is sealed with AES-256-GCM under one random master key. The master key is
kept outside the database: in the operating system's credential store when there is one, or in
a file only the current user can read. A copied database is therefore useless on its own.

The master key is never regenerated for an existing vault. If it goes missing, opening fails
with advice to restore the recovery file instead of quietly starting an empty vault.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

KEYCHAIN_SERVICE = "QuotaMesh"
KEY_FILE = "vault.key"
SEALED = "v1:"
RECOVERY_FORMAT = "quotamesh-recovery"
SHARE_FORMAT = "quotamesh-share"
FILE_NAMES = {RECOVERY_FORMAT: "recovery", SHARE_FORMAT: "share"}
MIN_PASSPHRASE = 8
# Scrypt cost for the recovery passphrase: about 128 MB and well under a second.
SCRYPT = {"n": 2**17, "r": 8, "p": 1}


class VaultError(RuntimeError):
    """The vault cannot be opened. Messages never include secret material."""


MISSING_KEY = (
    "The key that unlocks your saved secrets is missing from this computer. "
    "Restore it with `quotamesh restore <recovery file>`."
)


def _derive(master: bytes, purpose: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"quotamesh " + purpose.encode()
    ).derive(master)


class Vault:
    """Seals, opens and fingerprints values. Never prints key material."""

    __slots__ = ("_cipher", "_digest_key", "_master")

    def __init__(self, master: bytes):
        if len(master) != 32:
            raise VaultError("The vault key has the wrong length.")
        self._master = master
        self._cipher = AESGCM(_derive(master, "seal v1"))
        self._digest_key = _derive(master, "digest v1")

    def __repr__(self) -> str:
        return "Vault(<key hidden>)"

    def seal(self, text: str, context: str) -> str:
        """Encrypt ``text``. ``context`` ties the result to one row, so rows cannot be swapped."""
        nonce = secrets.token_bytes(12)
        sealed = self._cipher.encrypt(nonce, text.encode("utf-8"), context.encode())
        return SEALED + base64.b64encode(nonce + sealed).decode("ascii")

    def open(self, token: str, context: str) -> str:
        if not token.startswith(SEALED):
            raise VaultError("A saved secret is not in the encrypted format.")
        try:
            raw = base64.b64decode(token[len(SEALED) :], validate=True)
            return self._cipher.decrypt(raw[:12], raw[12:], context.encode()).decode("utf-8")
        except (InvalidTag, binascii.Error, ValueError):
            raise VaultError("A saved secret could not be decrypted with this vault key.") from None

    def digest(self, text: str) -> str:
        """Keyed fingerprint used to recognise the same value again.

        A plain hash would let anyone holding the database guess short passwords offline.
        """
        return hmac.new(self._digest_key, text.encode("utf-8"), hashlib.sha256).hexdigest()

    def master_key(self) -> bytes:
        """Only for writing the recovery file."""
        return self._master


def portable_digest(text: str) -> str:
    """Recognises the same value on another computer, whose vault key is different.

    Not keyed, so it is only ever saved encrypted and only ever sent to a paired computer.
    """
    return hashlib.sha256(b"quotamesh-share v1\0" + text.encode("utf-8")).hexdigest()


def keychain_enabled() -> bool:
    return os.environ.get("QUOTAMESH_KEYCHAIN", "on").strip().lower() not in {"off", "0", "false"}


def _keychain_get(vault_id: str) -> str | None:
    import keyring
    from keyring.errors import KeyringError

    try:
        return keyring.get_password(KEYCHAIN_SERVICE, vault_id)
    except (KeyringError, OSError, RuntimeError):
        return None


def _keychain_set(vault_id: str, value: str) -> bool:
    """Save and read back; a keychain that cannot return the value is treated as absent."""
    import keyring
    from keyring.errors import KeyringError

    try:
        keyring.set_password(KEYCHAIN_SERVICE, vault_id, value)
    except (KeyringError, OSError, RuntimeError):
        return False
    return _keychain_get(vault_id) == value


def _write_key_file(path: Path, value: str) -> None:
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as stream:
            stream.write(value + "\n")
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def save_master(data_dir: Path, vault_id: str, master: bytes, *, keychain: bool) -> str:
    """Store the master key and return where it went: ``keychain`` or ``file``."""
    value = base64.b64encode(master).decode("ascii")
    if keychain and _keychain_set(vault_id, value):
        return "keychain"
    _write_key_file(data_dir / KEY_FILE, value)
    return "file"


def load_master(data_dir: Path, vault_id: str, location: str) -> bytes:
    if location == "keychain":
        value = _keychain_get(vault_id)
    else:
        try:
            value = (data_dir / KEY_FILE).read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            value = None
    if not value:
        raise VaultError(MISSING_KEY)
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise VaultError(MISSING_KEY) from None


def mask(value: str, kind: str = "ai") -> str:
    """A recognisable but useless preview, such as ``sk-ant-…x9Qz``."""
    if "://" in value:
        try:
            url = urlsplit(value)
            host = url.hostname or ""
        except ValueError:
            return "••••••"
        user = f"{url.username}@" if url.username else ""
        return f"{url.scheme}://{user}{host}{url.path}"[:80]
    if value.startswith("-----BEGIN"):
        return value.split("-----")[1].removeprefix("BEGIN ").capitalize()[:40]
    if kind in {"password", "app"} or len(value) < 16:
        return "••••••"
    prefix = re.match(r"[A-Za-z]{2,6}[-_](?:[A-Za-z]{2,5}[-_])?", value)
    return (prefix.group() if prefix else value[:3]) + "…" + value[-4:]


def _recovery_cipher(passphrase: str, salt: bytes, cost: dict[str, int]) -> AESGCM:
    kdf = Scrypt(salt=salt, length=32, n=cost["n"], r=cost["r"], p=cost["p"])
    return AESGCM(kdf.derive(passphrase.encode("utf-8")))


def write_recovery(payload: dict, passphrase: str, kind: str = RECOVERY_FORMAT) -> bytes:
    """Encrypt a recovery or share file under a passphrase, for use somewhere else."""
    if len(passphrase) < MIN_PASSPHRASE:
        raise ValueError(f"Use a passphrase of at least {MIN_PASSPHRASE} characters.")
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    header = {"format": kind, "version": 1, "scrypt": SCRYPT}
    cipher = _recovery_cipher(passphrase, salt, SCRYPT)
    sealed = cipher.encrypt(nonce, json.dumps(payload).encode(), kind.encode())
    body = {
        name: base64.b64encode(raw).decode("ascii")
        for name, raw in (("salt", salt), ("nonce", nonce), ("data", sealed))
    }
    return json.dumps(header | body, indent=1).encode()


def read_recovery(content: bytes, passphrase: str, kind: str = RECOVERY_FORMAT) -> dict:
    name = FILE_NAMES[kind]
    try:
        outer = json.loads(content)
        cost = outer["scrypt"]
        # Bound the cost so a crafted file cannot exhaust memory.
        if (
            outer["format"] != kind
            or outer["version"] != 1
            or not (2 <= cost["n"] <= 2**20 and 1 <= cost["r"] <= 16 and 1 <= cost["p"] <= 4)
        ):
            raise VaultError(f"This is not a QuotaMesh {name} file.")
        salt, nonce, data = (base64.b64decode(outer[k]) for k in ("salt", "nonce", "data"))
        cipher = _recovery_cipher(passphrase, salt, cost)
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise VaultError(f"This is not a QuotaMesh {name} file.") from None
    try:
        return json.loads(cipher.decrypt(nonce, data, kind.encode()))
    except InvalidTag:
        raise VaultError(f"Wrong passphrase, or the {name} file is damaged.") from None
