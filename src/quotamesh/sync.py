"""Share keys between a person's own devices through a folder they already have on all of them.

QuotaMesh stays off the network: OneDrive, iCloud Drive, Dropbox, Google Drive, a network folder or
a USB stick carries the files. Every device writes one encrypted file of its own and reads the
others, so two devices never write the same file. A code made on the first device opens them all;
the folder itself is useless without it.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import platform
import re
import secrets
import sys
import threading
from pathlib import Path
from typing import Any

from quotamesh.exchange import (
    RECOVERED,
    collect,
    collect_device,
    join,
    join_device,
    leave_device,
)
from quotamesh.library import Library, LibraryError
from quotamesh.store import Store, utc_now
from quotamesh.vault import (
    SCRYPT,
    VaultError,
    derive_key,
    new_code,
    pack,
    typed_code,
    unpack,
)

FOLDER, HEADER, ENDING = "QuotaMesh Sync", "quotamesh-sync.json", ".qms"
FORMAT = "quotamesh-sync"
MAX_FILE = 64 * 1024 * 1024
SYSTEMS = {"win32": "Windows", "darwin": "Mac", "linux": "Linux"}
SETTINGS = ("sync_folder", "sync_key", "sync_code", "sync_written", "sync_problem", "synced_at")
SETTINGS += ("sync_header",)
UNREACHABLE = "The shared folder cannot be reached right now."
UNREAD = "The file of another device could not be read yet."


class CodeNeeded(LibraryError):
    """The folder already belongs to other devices."""


def this_device(store: Store) -> dict[str, str]:
    identifier = store.setting("device_id")
    if not identifier:
        identifier = secrets.token_hex(8)
        store.set_setting("device_id", identifier)
    name = store.setting("device_name") or platform.node().split(".")[0] or "This device"
    return {"id": identifier, "name": name[:60], "system": SYSTEMS.get(sys.platform, "")}


def likely_places(home: Path) -> list[dict[str, str]]:
    """Folders that probably appear on the person's other devices too."""
    names = {
        "OneDrive": "OneDrive",
        "Dropbox": "Dropbox",
        "iCloudDrive": "iCloud Drive",
        "Library/Mobile Documents/com~apple~CloudDocs": "iCloud Drive",
        "Google Drive": "Google Drive",
        "My Drive": "Google Drive",
        "Nextcloud": "Nextcloud",
        "Syncthing": "Syncthing",
        "Sync": "Sync",
    }
    found = [(name, home / path) for path, name in names.items()]
    try:
        found += [(p.name, p) for p in sorted(home.glob("OneDrive - *"))]
        cloud = home / "Library/CloudStorage"
        found += [(p.name.replace("-", " · ", 1), p) for p in sorted(cloud.glob("*"))]
    except OSError:
        pass
    return [{"name": name, "path": str(path)} for name, path in found if path.is_dir()]


def _write(path: Path, content: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        temporary.write_bytes(content)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _open_header(path: Path, code: str) -> bytes:
    """The key of an existing folder, when the code is right."""
    try:
        header = json.loads(path.read_text(encoding="utf-8"))
        if header["format"] != FORMAT or header["version"] != 1:
            raise ValueError
        key = derive_key(typed_code(code), base64.b64decode(header["salt"]), header["scrypt"])
        check = base64.b64decode(header["check"])
    except (OSError, ValueError, KeyError, TypeError, binascii.Error):
        raise LibraryError("The shared folder could not be read. Is it still syncing?") from None
    try:
        unpack(check, key, FORMAT)
    except VaultError:
        raise LibraryError("That code does not open this folder.") from None
    return key


class Sync:
    """This device's part. One round at a time; ``seen`` avoids reading unchanged files again."""

    def __init__(self, library: Library):
        self.library, self.store = library, library.store
        self.lock = threading.Lock()
        self.seen: dict[str, tuple[int, int]] = {}
        self.unread: set[str] = set()

    def folder(self) -> Path | None:
        saved = self.store.setting("sync_folder")
        return Path(saved) if saved else None

    def start(self, folder: str, code: str | None = None) -> dict[str, Any]:
        """Set up a folder, or join one that other devices use already."""
        place = Path(folder.strip().strip('"')).expanduser()
        if not folder.strip() or not place.is_absolute() or not place.is_dir():
            raise LibraryError("That folder does not exist. Paste its full path.")
        place = place.resolve()
        if place.name != FOLDER:
            place = place / FOLDER
        header = place / HEADER
        with self.lock:
            joined = header.is_file()
            if joined:
                if not code or not code.strip():
                    raise CodeNeeded("Other devices use this folder already. Enter their code.")
                code, key = typed_code(code), _open_header(header, code)
            else:
                code, salt = new_code(5), secrets.token_bytes(16)
                key = derive_key(code, salt)
                content = {
                    "format": FORMAT,
                    "version": 1,
                    "scrypt": SCRYPT,
                    "salt": base64.b64encode(salt).decode("ascii"),
                    "check": base64.b64encode(pack({}, key, FORMAT)).decode("ascii"),
                }
                try:
                    place.mkdir(exist_ok=True)
                    _write(header, json.dumps(content, indent=1).encode())
                except OSError:
                    raise LibraryError("QuotaMesh may not write to that folder.") from None
            vault = self.store.vault
            self.store.set_setting(
                "sync_key", vault.seal(base64.b64encode(key).decode("ascii"), "sync-key")
            )
            self.store.set_setting("sync_code", vault.seal(code, "sync-code"))
            self.store.set_setting("sync_folder", str(place))
            self.store.set_setting("sync_written", None)
            self.store.set_setting("sync_header", None)
            self.seen.clear()
        self.run()
        return {"joined": joined, "code": None if joined else code}

    def code(self) -> str:
        sealed = self.store.setting("sync_code")
        if not sealed:
            raise LibraryError("Sharing between devices is off.")
        return self.store.vault.open(sealed, "sync-code")

    def rename(self, name: str) -> None:
        self.store.set_setting("device_name", name.strip()[:60] or None)

    def stop(self) -> None:
        """Take this device out. Its keys stay here, and the others keep what they have."""
        folder = self.folder()
        with self.lock:
            if folder:
                try:
                    (folder / (this_device(self.store)["id"] + ENDING)).unlink(missing_ok=True)
                except OSError:
                    pass
            for name in SETTINGS:
                self.store.set_setting(name, None)
            for device in self._others():
                leave_device(self.library, device)
            self.seen.clear()

    def run(self) -> bool:
        """Read the other devices and write this one. True when something changed here."""
        folder = self.folder()
        if folder is None:
            return False
        with self.lock:
            sealed = self.store.setting("sync_key")
            if not sealed:
                return False
            key = base64.b64decode(self.store.vault.open(sealed, "sync-key"))
            try:
                changed, problem = self._read(folder, key)
                self._send(folder, key)
            except OSError:
                changed, problem = False, UNREACHABLE
            changed = changed or problem != self.store.setting("sync_problem")
            self.store.set_setting("sync_problem", problem)
            if problem != UNREACHABLE:
                self.store.set_setting("synced_at", utc_now())
        return changed

    def _read(self, folder: Path, key: bytes) -> tuple[bool, str | None]:
        mine, present, changed = this_device(self.store)["id"], set(), False
        with os.scandir(folder) as entries:
            listed = {entry.name: entry for entry in entries}
        if HEADER in listed:
            if not self.store.setting("sync_header"):
                text = (folder / HEADER).read_text(encoding="utf-8", errors="replace")
                self.store.set_setting("sync_header", text[:10_000])
        elif f".{HEADER}.icloud" not in listed:
            header = self.store.setting("sync_header")
            if not header or mine + ENDING not in listed:
                return False, UNREACHABLE  # not synced yet, or somebody emptied the folder
            _write(folder / HEADER, header.encode())  # only this file was lost
        for name, entry in sorted(listed.items()):
            # iCloud shows ``.name.icloud`` for a file it has not downloaded.
            found = re.fullmatch(r"\.?([0-9a-f]{16})\.qms(\.icloud)?", name)
            if not found or found[1] == mine:
                continue
            present.add(found[1])
            info = entry.stat()
            state = (info.st_mtime_ns, info.st_size)
            if self.seen.get(name) != state:
                self.unread.discard(name)
            if found[2] or self.seen.get(name) == state or info.st_size > MAX_FILE:
                continue
            try:
                package = unpack(Path(entry.path).read_bytes(), key, f"{FORMAT}:{found[1]}")
                device = package["device"]
                device = {n: str(device.get(n, ""))[:60] for n in ("name", "system")}
                merged = join_device(self.library, device | {"id": found[1]}, package)
            except (VaultError, KeyError, TypeError, AttributeError):
                # Usually still being copied, and some programs set its size and time first.
                self.unread.add(name)
                continue
            changed = changed or bool(merged)
            self.seen[name] = state
        for device in self._others() - present:
            leave_device(self.library, device)
            changed = True
            # Its file may come back exactly as it was, and is then read again.
            self.seen = {name: state for name, state in self.seen.items() if device not in name}
        self.unread &= listed.keys()
        return changed, UNREAD if self.unread else None

    def _send(self, folder: Path, key: bytes) -> None:
        device = this_device(self.store)
        package = collect_device(self.library) | {"device": device}
        digest = self.store.vault.digest(json.dumps(package, sort_keys=True))
        path = folder / (device["id"] + ENDING)
        if self.store.setting("sync_written") == digest and path.is_file():
            return
        _write(path, pack(package | {"at": utc_now()}, key, f"{FORMAT}:{device['id']}"))
        self.store.set_setting("sync_written", digest)

    def _others(self) -> set[str]:
        """The other devices that share now."""
        with self.store.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM devices WHERE id!=? AND synced_at!=''", (RECOVERED["id"],)
            )
            return {row["id"] for row in rows}

    def view(self) -> dict[str, Any]:
        with self.store.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM devices WHERE id!=? AND synced_at!='' ORDER BY name",
                (RECOVERED["id"],),
            )
            devices = [dict(row) for row in rows]
        folder = self.folder()
        return {
            "device": this_device(self.store),
            "folder": str(folder) if folder else None,
            "problem": self.store.setting("sync_problem"),
            "synced_at": self.store.setting("synced_at"),
            "devices": devices,
        }


# --- One-time shares ------------------------------------------------------------------------------

SHARED = "quotamesh-share:"
PRIVATE = ("uid", "login", "note", "account_json", "starting_credit_usd", "base_url", "edited_at")
PRIVATE += ("credit_ends_at", "renew_at", "replaced_at", "sign_in")


def make_share(
    library: Library, identifiers: list[int], person: str | None = None
) -> dict[str, Any]:
    """Chosen keys as one encrypted text, and the code that opens it."""
    package = collect(library, identifiers)
    if not package["keys"]:
        raise LibraryError("Choose at least one key.")
    for key in package["keys"]:
        for private in PRIVATE:
            key.pop(private, None)
    code, salt = new_code(4), secrets.token_bytes(16)
    sealed = salt + pack(package, derive_key(code, salt), SHARED)
    text = SHARED + base64.urlsafe_b64encode(sealed).decode("ascii").rstrip("=")
    library.remember_given(identifiers, person)
    return {"text": text, "code": code, "keys": len(package["keys"])}


def open_share(library: Library, text: str, code: str, owner: str | None = None) -> dict[str, Any]:
    body = re.sub(r"\s", "", text).partition(SHARED)[2]
    try:
        sealed = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        key = derive_key(typed_code(code), sealed[:16])
    except (binascii.Error, ValueError):
        raise LibraryError("This share is incomplete. Copy all of its text.") from None
    try:
        package = unpack(sealed[16:], key, SHARED)
    except VaultError:
        raise LibraryError("That code does not open this share.") from None
    if owner:
        for entry in package.get("keys", []):
            entry["owner"] = owner
    merged, _ = join(library, package, "share")
    library.announce(merged.added)
    return {"added": merged.added, "existing": [None] * (merged.total - len(merged.added))}
