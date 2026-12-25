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
import zlib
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
MIN_PASSPHRASE = 8
MAX_UNPACKED = 64 * 1024 * 1024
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


# A path of plain words, such as /api/v1/users. Anything else in an address may be a secret.
WORDS = r"(?:/(?:[a-z_-]{1,20}|v\d\w{0,8}))*/?"


def mask(value: str, kind: str = "ai") -> str:
    """A recognisable but useless preview, such as ``sk-ant-…x9Qz``. IDs are shown as they are."""
    if kind == "id" and not re.search(r"//[^/@]*:[^/@]*@", value):
        return value[:120]
    if "://" in value:
        try:
            url = urlsplit(value)
            host = url.hostname or ""
        except ValueError:
            return "••••••"
        user, path = url.username or "", url.path
        if url.scheme.lower() in {"http", "https"}:
            # A webhook's path is its secret, and a token may stand where the user name belongs.
            user = "…" if len(user) > 15 else user
            if not re.fullmatch(WORDS, path):
                path = "/…" + (path[-4:] if len(path) > 16 else "")
        return f"{url.scheme}://{user and user + '@'}{host}{path}"[:80]
    if value.startswith("-----BEGIN"):
        return value.split("-----")[1].removeprefix("BEGIN ").capitalize()[:40]
    if kind in {"password", "app"} or len(value) < 16:
        return "••••••"
    prefix = re.match(r"[A-Za-z]{2,6}[-_](?:[A-Za-z]{2,5}[-_])?", value)
    return (prefix.group() if prefix else value[:3]) + "…" + value[-4:]


def derive_key(passphrase: str, salt: bytes, cost: dict[str, int] = SCRYPT) -> bytes:
    """A key from something a person can type. Slow on purpose, so guessing is slow too."""
    # Bound the cost so a crafted file cannot exhaust memory.
    if not (2 <= cost["n"] <= 2**20 and 1 <= cost["r"] <= 16 and 1 <= cost["p"] <= 4):
        raise ValueError("Unexpected cost")
    kdf = Scrypt(salt=salt, length=32, n=cost["n"], r=cost["r"], p=cost["p"])
    return kdf.derive(passphrase.encode("utf-8"))


# Without letters and digits that look alike, because people read a code from another screen.
CODE_LETTERS = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


def new_code(groups: int = 4) -> str:
    """``K7QM-2XHD-…``: about 20 bits for each group of four."""
    return "-".join("".join(secrets.choice(CODE_LETTERS) for _ in range(4)) for _ in range(groups))


def typed_code(text: str) -> str:
    """A code as it was made, whatever spaces, dashes or small letters were typed."""
    letters = re.sub(r"[^0-9A-Z]", "", text.upper())
    return "-".join(letters[i : i + 4] for i in range(0, len(letters), 4))


def pack(payload: dict, key: bytes, purpose: str) -> bytes:
    """Compressed and encrypted JSON. ``purpose`` must be the same when it is opened."""
    nonce = secrets.token_bytes(12)
    plain = zlib.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return nonce + AESGCM(key).encrypt(nonce, plain, purpose.encode())


def unpack(content: bytes, key: bytes, purpose: str) -> dict:
    try:
        plain = AESGCM(key).decrypt(content[:12], content[12:], purpose.encode())
        reader = zlib.decompressobj()
        text = reader.decompress(plain, MAX_UNPACKED)
        if reader.unconsumed_tail:
            raise ValueError("Too large")
        found = json.loads(text)
    except (InvalidTag, ValueError, zlib.error):
        raise VaultError("It could not be opened. The code is wrong or it is damaged.") from None
    if not isinstance(found, dict):
        raise VaultError("It could not be opened. The code is wrong or it is damaged.")
    return found


def write_recovery(payload: dict, passphrase: str) -> bytes:
    """Encrypt the master key and saved keys under a passphrase, for a file kept elsewhere."""
    if len(passphrase) < MIN_PASSPHRASE:
        raise ValueError(f"Use a passphrase of at least {MIN_PASSPHRASE} characters.")
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    header = {"format": RECOVERY_FORMAT, "version": 1, "scrypt": SCRYPT}
    cipher = AESGCM(derive_key(passphrase, salt))
    sealed = cipher.encrypt(nonce, json.dumps(payload).encode(), RECOVERY_FORMAT.encode())
    body = {
        name: base64.b64encode(raw).decode("ascii")
        for name, raw in (("salt", salt), ("nonce", nonce), ("data", sealed))
    }
    return json.dumps(header | body, indent=1).encode()


def read_recovery(content: bytes, passphrase: str) -> dict:
    try:
        outer = json.loads(content)
        if outer["format"] != RECOVERY_FORMAT or outer["version"] != 1:
            raise VaultError("This is not a QuotaMesh recovery file.")
        salt, nonce, data = (base64.b64decode(outer[k]) for k in ("salt", "nonce", "data"))
        cipher = AESGCM(derive_key(passphrase, salt, outer["scrypt"]))
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise VaultError("This is not a QuotaMesh recovery file.") from None
    try:
        return json.loads(cipher.decrypt(nonce, data, RECOVERY_FORMAT.encode()))
    except InvalidTag:
        raise VaultError("Wrong passphrase, or the recovery file is damaged.") from None
