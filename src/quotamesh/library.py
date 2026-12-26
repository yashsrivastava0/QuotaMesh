"""Keys, projects, owners and folders: everything the dashboard and commands show.

A *key* is any saved secret. A *project* is a folder. An *owner* is whoever pays. The library
records what the scanner finds, keeps where each key is used, and builds the views; it never
returns a secret value except through :meth:`Library.reveal`.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from quotamesh.config import registry
from quotamesh.engine.select import quota_key
from quotamesh.envfile import suggested_plan
from quotamesh.recognize import TOKEN_PREFIX, in_browser
from quotamesh.scan import FileScan, Found, likely_folders, project_root, read_file, walk
from quotamesh.services import CATEGORIES, service, services
from quotamesh.store import Store, utc_now
from quotamesh.vault import mask

EVENT_LIMIT = 500
NOT_ALLOWED = "QuotaMesh may not open this folder." + (
    " Allow it in System Settings, Privacy & Security, Files and Folders."
    if sys.platform == "darwin"
    else ""
)
STATES = {
    "working": "Working",
    "no_credit": "No credit",
    "limited": "Rate limited",
    "rejected": "Rejected",
    "blocked": "Blocked",
    "unchecked": "Not checked",
    "off": "Turned off",
    "stored": "Saved",
}
REASONS = {
    "funds_or_account": "The service says this account has no credit or needs billing attention.",
    "auth": "The service rejected this key. It was probably revoked or replaced.",
    "region_blocked": "The service does not accept this key from your location.",
    "balance": "The balance reported by the service is used up.",
}
# How the dashboard looks and sorts. The first choice of each is the default.
CHOICES = {
    "theme": ("system", "light", "dark"),
    "accent": ("blue", "purple", "pink", "orange", "green", "graphite"),
    "keys_view": ("list", "grid"),
    "keys_sort": ("status", "name", "newest", "used"),
}
PINS = "pinned_keys"
VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SUMMED = ("requests", "input_tokens", "output_tokens", "cost_usd", "unknown_cost")
TOTALS = """sum(u.attempts) AS requests,sum(u.input_tokens) AS input_tokens,
    sum(u.output_tokens) AS output_tokens,
    sum(u.provider_cost_usd+u.estimated_cost_usd) AS cost_usd,
    sum(u.unknown_cost) AS unknown_cost"""


class LibraryError(ValueError):
    """A request that cannot be done; the message is safe to show."""

    status = 400


class NotFound(LibraryError):
    status = 404


def clean(text: str | None, limit: int = 100) -> str | None:
    """Trimmed printable text, or None when nothing is left."""
    value = "".join(ch for ch in (text or "").strip() if ch.isprintable())
    return value[:limit] or None


def variable_name(places: list[dict[str, Any]], saved: str | None, service_id: str) -> str | None:
    """The name to copy a key under: from its file, its reference, or the service's usual one."""
    used = next((p["name"] for p in places if not p["gone"] and not p["commented"]), None)
    known, usual = service(service_id), None
    if known.category in {"ai", "search"} and known.names:
        usual = "_".join(known.names[0]) + "_API_KEY"
    return next((n for n in (used, saved, usual) if n and VARIABLE.fullmatch(n)), None)


class Library:
    def __init__(self, store: Store):
        self.store = store
        self.scan_lock = threading.Lock()  # one scan at a time, from any caller

    # --- Folders and scanning -------------------------------------------------------------

    def add_folder(self, path: str) -> dict[str, Any]:
        folder = Path(path.strip().strip('"')).expanduser()
        if not path.strip() or not folder.is_absolute() or not folder.is_dir():
            raise LibraryError("That folder does not exist. Paste its full path.")
        folder = folder.resolve()
        if folder == Path(folder.anchor):
            raise LibraryError("Choose the folder that holds your projects, not a whole drive.")
        with self.store.connection() as conn:
            for row in conn.execute("SELECT * FROM folders").fetchall():
                existing = Path(row["path"])
                if folder == existing or existing in folder.parents:
                    raise LibraryError(f"Already included in {existing}.")
                if folder in existing.parents:
                    conn.execute("DELETE FROM folders WHERE id=?", (row["id"],))
            cursor = conn.execute(
                "INSERT INTO folders(path,added_at) VALUES(?,?)", (str(folder), utc_now())
            )
            return {"id": cursor.lastrowid, "path": str(folder)}

    def add_usual_folders(self, home: Path | None = None) -> int:
        """Add the home's project folders once, for the desktop app's first start.

        It never happens again, so folders that were removed later stay removed.
        """
        if self.store.setting("usual_folders_added"):
            return 0
        added = 0
        if not self.folders():
            for folder in likely_folders(home or Path.home()):
                with suppress(LibraryError):
                    self.add_folder(str(folder))
                    added += 1
        self.store.set_setting("usual_folders_added", utc_now())
        return added

    def remove_folder(self, identifier: int) -> None:
        """Stop watching a folder. Its keys stay saved; their places are marked as gone."""
        with self.store.connection() as conn:
            row = conn.execute("SELECT path FROM folders WHERE id=?", (identifier,)).fetchone()
            if not row:
                raise NotFound("Folder not found")
            inside = [
                p
                for p in conn.execute("SELECT * FROM project_profiles WHERE path IS NOT NULL")
                if self._within(p["path"], row["path"])
            ]
            connected = [p["name"] for p in inside if p["connected_at"]]
            if connected:
                raise LibraryError(f"Undo Connect for {', '.join(connected)} first.")
            conn.execute("DELETE FROM folders WHERE id=?", (identifier,))
            for project in inside:
                conn.execute(
                    "UPDATE sightings SET gone_at=? WHERE project_id=? AND gone_at IS NULL",
                    (utc_now(), project["id"]),
                )
                conn.execute(
                    "UPDATE project_profiles SET deleted_at=? WHERE id=?",
                    (utc_now(), project["id"]),
                )

    @staticmethod
    def _within(path: str, folder: str) -> bool:
        path, folder = os.path.normcase(path), os.path.normcase(folder)
        return path == folder or path.startswith(folder.rstrip("\\/") + os.sep)

    def folders(self) -> list[dict[str, Any]]:
        with self.store.connection() as conn:
            return [
                dict(row) | {"exists": os.path.isdir(row["path"])}
                for row in conn.execute("SELECT * FROM folders ORDER BY path")
            ]

    def scan_folder(
        self, identifier: int, progress: Callable[[int, int], None] | None = None
    ) -> dict[str, int]:
        """Read every secret file in one folder and record the result."""
        with self.store.connection() as conn:
            row = conn.execute("SELECT * FROM folders WHERE id=?", (identifier,)).fetchone()
        if not row:
            raise NotFound("Folder not found")
        folder, first = Path(row["path"]), row["scanned_at"] is None
        started = time.monotonic()
        if not folder.is_dir():
            with self.store.connection() as conn:
                conn.execute(
                    "UPDATE folders SET problem=? WHERE id=?", ("Folder not found", identifier)
                )
            return {"files": 0, "keys": 0, "new": 0, "ms": 0}
        try:
            os.scandir(folder).close()
        except OSError:
            # Not the same as an empty folder: its keys must not be marked as gone.
            with self.store.connection() as conn:
                conn.execute("UPDATE folders SET problem=? WHERE id=?", (NOT_ALLOWED, identifier))
            return {"files": 0, "keys": 0, "new": 0, "ms": 0}
        cache: dict = {}
        files, keys, new = [], set(), []
        for file in walk(folder):
            root = project_root(file, folder, cache)
            found, created = self.record_file(file, root, read_file(file), quiet=first)
            files.append(str(file))
            keys.update(found)
            new.extend(created)
            if progress:
                progress(len(files), len(keys))
        with self.store.connection() as conn:
            known = [
                r["file"]
                for r in conn.execute("SELECT DISTINCT file FROM sightings WHERE gone_at IS NULL")
            ]
            present = {os.path.normcase(f) for f in files}
            for file in known:
                if self._within(file, str(folder)) and os.path.normcase(file) not in present:
                    self._mark_gone(conn, file)
            conn.execute(
                "UPDATE folders SET scanned_at=?,files=?,problem=NULL WHERE id=?",
                (utc_now(), len(files), identifier),
            )
            if first and new:
                count = "1 key" if len(new) == 1 else f"{len(new)} keys"
                self._event(conn, "scanned", detail=f"{count} in {folder.name}")
        return {
            "files": len(files),
            "keys": len(keys),
            "new": len(new),
            "ms": int((time.monotonic() - started) * 1000),
        }

    def scan_file(self, path: str) -> tuple[set[int], list[int]]:
        """Re-read one known file after it changed or disappeared."""
        file = Path(path)
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT p.path FROM sightings s JOIN project_profiles p ON p.id=s.project_id "
                "WHERE s.file=? LIMIT 1",
                (path,),
            ).fetchone()
            if not row:
                return set(), []
            if not file.is_file():
                self._mark_gone(conn, path)
                return set(), []
        return self.record_file(file, Path(row["path"]), read_file(file))

    def known_files(self) -> list[str]:
        with self.store.connection() as conn:
            return [
                row["file"]
                for row in conn.execute("SELECT DISTINCT file FROM sightings WHERE gone_at IS NULL")
            ]

    def _mark_gone(self, conn, file: str, keep: set[tuple[int, str]] = frozenset()) -> None:
        for row in conn.execute(
            "SELECT id,credential_id,name FROM sightings WHERE file=? AND gone_at IS NULL", (file,)
        ).fetchall():
            if (row["credential_id"], row["name"]) not in keep:
                conn.execute("UPDATE sightings SET gone_at=? WHERE id=?", (utc_now(), row["id"]))

    def record_file(
        self, file: Path, root: Path, scan: FileScan, *, quiet: bool = False
    ) -> tuple[set[int], list[int]]:
        """Save what one file holds. Returns (all key ids in it, ids that are new)."""
        if scan.problem:
            return set(), []  # Unreadable right now; what is known about it stays.
        keys, created, keep = set(), [], set()
        with self.store.connection() as conn:
            self.store._begin_immediate(conn)
            if not scan.found and not scan.tokens:
                self._mark_gone(conn, str(file))
                return set(), []
            project = self._project(conn, root)
            for found in scan.found:
                identifier, new = self._save_found(conn, found, project["owner"], source="scan")
                if identifier is None:
                    continue
                keys.add(identifier)
                keep.add((identifier, found.name))
                conn.execute(
                    """INSERT INTO sightings
                    (credential_id,project_id,file,line,name,commented,seen_at)
                    VALUES(?,?,?,?,?,?,?) ON CONFLICT(credential_id,file,name) DO UPDATE SET
                    project_id=excluded.project_id,line=excluded.line,commented=excluded.commented,
                    linked=0,seen_at=excluded.seen_at,gone_at=NULL""",
                    (
                        identifier,
                        project["id"],
                        str(file),
                        found.line,
                        found.name,
                        int(found.commented),
                        utc_now(),
                    ),
                )
                if new:
                    created.append(identifier)
                    if not quiet:
                        self._event(conn, "found", identifier, project["id"], found.name)
            if project["connected_at"]:
                # Connected variables hold a token now; the key behind them is still in use here.
                names = {name for name, _ in scan.tokens}
                for row in conn.execute(
                    "SELECT id,credential_id,name FROM sightings "
                    "WHERE file=? AND gone_at IS NULL AND commented=0",
                    (str(file),),
                ).fetchall():
                    place = (row["credential_id"], row["name"])
                    if row["name"] in names and place not in keep:
                        keep.add(place)
                        conn.execute("UPDATE sightings SET linked=1 WHERE id=?", (row["id"],))
            self._mark_gone(conn, str(file), keep)
        return keys, created

    def _save_found(
        self, conn, found: Found, owner: str | None, *, source: str
    ) -> tuple[int | None, bool]:
        value = found.value.reveal()
        digest = self.store.vault.digest(value)
        row = conn.execute(
            "SELECT id,owner,deleted_at,username FROM credentials WHERE digest=? "
            "ORDER BY deleted_at IS NOT NULL, id LIMIT 1",
            (digest,),
        ).fetchone()
        if row and row["deleted_at"]:
            if source == "scan":
                return None, False  # The user removed this key; do not bring it back.
            conn.execute("UPDATE credentials SET digest='' WHERE id=?", (row["id"],))
            row = None
        if row:
            if owner and not row["owner"]:
                conn.execute("UPDATE credentials SET owner=? WHERE id=?", (owner, row["id"]))
            if found.username and not row["username"]:
                conn.execute(
                    "UPDATE credentials SET username=? WHERE id=?", (found.username, row["id"])
                )
            return row["id"], False
        known, now = service(found.match.service), utc_now()
        label, number = found.label, 1
        while conn.execute(
            "SELECT 1 FROM credentials WHERE label=? AND deleted_at IS NULL", (label,)
        ).fetchone():
            number += 1
            label = f"{found.label} ({number})"
        legacy = registry().get(known.id)
        plan = suggested_plan(known.id)
        cursor = conn.execute(
            """INSERT INTO credentials(provider_id,label,plan_type,base_url,fingerprint,digest,hint,
            kind,owner,username,source,created_at,updated_at,next_check_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                known.id,
                label,
                "FREE" if known.free_tier else plan,
                legacy.base_url if legacy else "",
                digest[:12],
                digest,
                mask(value, found.match.kind),
                found.match.kind,
                owner,
                found.username,
                source,
                now,
                now,
                now if known.check else None,
            ),
        )
        self.store._save_secret(conn, cursor.lastrowid, value, None)
        return cursor.lastrowid, True

    # --- Projects ---------------------------------------------------------------------------

    def _project(self, conn, root: Path) -> dict[str, Any]:
        path = str(root)
        row = conn.execute("SELECT * FROM project_profiles WHERE path=?", (path,)).fetchone()
        if row:
            if row["deleted_at"]:
                conn.execute("UPDATE project_profiles SET deleted_at=NULL WHERE id=?", (row["id"],))
            return dict(row)
        base = re.sub(r"[^a-z0-9]+", "-", root.name.lower()).strip("-")[:50] or "project"
        slug, number = base, 1
        while (
            slug == "default"
            or conn.execute("SELECT 1 FROM project_profiles WHERE slug=?", (slug,)).fetchone()
        ):
            number += 1
            slug = f"{base}-{number}"
        # Id 1 belongs to the original "default" profile of earlier versions.
        conn.execute(
            "INSERT OR IGNORE INTO project_profiles(id,name,slug,max_attempts) "
            "VALUES(1,'Default','default',5)"
        )
        conn.execute(
            "INSERT INTO project_profiles(name,slug,path,allow_paid,max_attempts) VALUES(?,?,?,1,5)",
            ((clean(root.name) or path)[:100], slug, path),
        )
        return dict(conn.execute("SELECT * FROM project_profiles WHERE path=?", (path,)).fetchone())

    def project(self, identifier: int) -> dict[str, Any]:
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT * FROM project_profiles WHERE id=? AND deleted_at IS NULL "
                "AND path IS NOT NULL",
                (identifier,),
            ).fetchone()
        if not row:
            raise NotFound("Project not found")
        return dict(row)

    def update_project(self, identifier: int, changes: dict[str, Any]) -> None:
        """Rename a project, set who pays, or set its spending limits."""
        project = self.project(identifier)
        values: dict[str, Any] = {}
        if "name" in changes:
            values["name"] = clean(changes["name"]) or project["name"]
        if "owner" in changes:
            values["owner"] = clean(changes["owner"], 40)
        for name in ("paid_daily_cap_usd", "paid_monthly_cap_usd"):
            if name in changes:
                values[name] = changes[name]
        if not values:
            return
        with self.store.connection() as conn:
            conn.execute(
                "UPDATE project_profiles SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
                [*values.values(), identifier],
            )
            if "owner" in values:
                # Its keys follow, except those already marked as belonging to somebody else.
                now = utc_now()
                conn.execute(
                    "UPDATE credentials SET owner=?,share_edited_at=?,share_edits=json_set(share_edits,'$.owner',?) WHERE deleted_at IS NULL AND owner IS ? "
                    "AND id IN (SELECT credential_id FROM sightings WHERE project_id=? "
                    "AND gone_at IS NULL)",
                    (values["owner"], now, now, project["owner"], identifier),
                )
                conn.execute(
                    "UPDATE credentials SET owner=?,share_edited_at=?,share_edits=json_set(share_edits,'$.owner',?) WHERE deleted_at IS NULL AND owner IS NULL "
                    "AND id IN (SELECT credential_id FROM sightings WHERE project_id=? "
                    "AND gone_at IS NULL)",
                    (values["owner"], now, now, identifier),
                )

    def project_token(self, identifier: int) -> str:
        """The project's own local token, created on first use."""
        project = self.project(identifier)
        context = f"project:{identifier}"
        if project["token"]:
            return self.store.vault.open(project["token"], context)
        token = TOKEN_PREFIX + secrets.token_urlsafe(24)
        with self.store.connection() as conn:
            conn.execute(
                "UPDATE project_profiles SET token=?,token_digest=? WHERE id=?",
                (self.store.vault.seal(token, context), self.store.vault.digest(token), identifier),
            )
        return token

    def project_for_token(self, token: str) -> dict[str, Any] | None:
        if not token.startswith(TOKEN_PREFIX):
            return None
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT * FROM project_profiles WHERE token_digest=? AND deleted_at IS NULL",
                (self.store.vault.digest(token),),
            ).fetchone()
        return dict(row) if row else None

    def project_files(self, identifier: int) -> list[str]:
        """Files of a project that hold keys now."""
        with self.store.connection() as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT file FROM sightings WHERE project_id=? AND gone_at IS NULL "
                    "ORDER BY file",
                    (identifier,),
                )
            ]

    def project_of_file(self, file: str) -> int | None:
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT project_id FROM sightings WHERE file=? AND gone_at IS NULL LIMIT 1", (file,)
            ).fetchone()
        return row[0] if row else None

    # --- Keys ---------------------------------------------------------------------------------

    def key_for_value(self, value: str) -> dict[str, Any] | None:
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT * FROM credentials WHERE digest=? AND deleted_at IS NULL",
                (self.store.vault.digest(value),),
            ).fetchone()
        return dict(row) if row else None

    def key_files(self, identifier: int) -> list[str]:
        """Files that use a key right now, not counting comments."""
        with self.store.connection() as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT file FROM sightings WHERE credential_id=? AND gone_at IS NULL "
                    "AND commented=0 ORDER BY file",
                    (identifier,),
                )
            ]

    def add_pasted(self, scan: FileScan, owner: str | None = None) -> dict[str, Any]:
        if scan.problem:
            raise LibraryError(scan.problem)
        if not scan.found:
            raise LibraryError("No key was found in that text.")
        added, existing = [], []
        with self.store.connection() as conn:
            self.store._begin_immediate(conn)
            for found in scan.found:
                identifier, new = self._save_found(conn, found, clean(owner, 40), source="paste")
                (added if new else existing).append(identifier)
                if new:
                    self._event(conn, "added", identifier)
        return {"added": added, "existing": existing}

    def add_secret(
        self, *, name: str, value: str, username: str | None, note: str | None, owner: str | None
    ) -> int:
        """Save something typed in by hand, such as a website password."""
        from quotamesh.envfile import MAX_VALUE, Secret
        from quotamesh.recognize import Match, recognize

        label = clean(name)
        if not label or not value.strip() or len(value) > MAX_VALUE:
            raise LibraryError("Enter a name and a value.")
        match = recognize("API_KEY", value)
        if not match or not match.certain:
            match = Match("password", "password", False)
        found = Found(label, Secret(value), match, 1, False, label, clean(username, 200))
        with self.store.connection() as conn:
            self.store._begin_immediate(conn)
            identifier, new = self._save_found(conn, found, clean(owner, 40), source="manual")
            if not new:
                raise LibraryError("This value is already saved.")
            conn.execute("UPDATE credentials SET note=? WHERE id=?", (clean(note, 500), identifier))
            self._event(conn, "added", identifier)
        return identifier

    def key(self, identifier: int) -> dict[str, Any]:
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT c.*,s.env_name FROM credentials c JOIN secrets s ON s.credential_id=c.id "
                "WHERE c.id=? AND c.deleted_at IS NULL",
                (identifier,),
            ).fetchone()
        if not row:
            raise NotFound("Key not found")
        return dict(row)

    def update_key(self, identifier: int, changes: dict[str, Any]) -> None:
        key = self.key(identifier)
        values: dict[str, Any] = {}
        if "label" in changes:
            values["label"] = clean(changes["label"]) or key["label"]
        if "owner" in changes:
            values["owner"] = clean(changes["owner"], 40)
        if "note" in changes:
            values["note"] = clean(changes["note"], 500)
        if "username" in changes:
            values["username"] = clean(changes["username"], 200)
        if "enabled" in changes:
            values["enabled"] = int(bool(changes["enabled"]))
        if "free" in changes:
            values["plan_type"] = "FREE" if changes["free"] else "PAID"
        if "credit_usd" in changes:
            values |= {
                "starting_credit_usd": changes["credit_usd"],
                "credit_used_usd": 0,
                "credit_unknown": 0,
                "credit_set_at": utc_now() if changes["credit_usd"] is not None else None,
            }
        if "service" in changes:
            chosen = services().get(changes["service"])
            if not chosen:
                raise LibraryError("Choose a service from the list.")
            legacy = registry().get(chosen.id)
            values |= {
                "provider_id": chosen.id,
                "kind": chosen.category,
                "base_url": legacy.base_url if legacy else "",
                "plan_type": "FREE" if chosen.free_tier else suggested_plan(chosen.id),
                "status": "ACTIVE",
                "status_reason": None,
                "checked_at": None,
                "balance_json": None,
                "next_check_at": utc_now() if chosen.check else None,
            }
            if "label" not in values and key["provider_id"] == "unknown":
                values["label"] = f"{chosen.name} · {key['label']}"[:100]
        if changes.get("pinned") is not None:
            self.pin(identifier, changes["pinned"])
        if not values:
            return
        values["updated_at"] = utc_now()
        edited = set(changes) - {"credit_usd"}  # Counted per computer, so it is not shared.
        if edited:
            # Kept for each detail, so an old copy elsewhere cannot undo a change, or a clearing.
            edited |= {"free"} if "service" in edited else set()
            edited |= {"label"} if "label" in values else set()
            stamps = json.loads(key["share_edits"]) | dict.fromkeys(edited, values["updated_at"])
            values |= {"share_edited_at": values["updated_at"], "share_edits": json.dumps(stamps)}
        with self.store.connection() as conn:
            conn.execute(
                "UPDATE credentials SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
                [*values.values(), identifier],
            )

    def remove_key(self, identifier: int) -> None:
        """Forget a key. Its fingerprint stays, so the next scan does not bring it back."""
        self.key(identifier)
        with self.store.connection() as conn:
            if conn.execute(
                "SELECT 1 FROM connections WHERE project_id IN "
                "(SELECT project_id FROM sightings WHERE credential_id=? AND gone_at IS NULL)",
                (identifier,),
            ).fetchone():
                raise LibraryError(
                    "A connected project started from this key. Undo Connect there first."
                )
        self.store.delete_credential(identifier)
        with self.store.connection() as conn:
            conn.execute("DELETE FROM sightings WHERE credential_id=?", (identifier,))
        self.pin(identifier, False)

    def reveal(self, identifier: int) -> str:
        value = self.store.reveal(identifier)
        if value is None:
            raise NotFound("Key not found")
        return value

    def env_name(self, identifier: int) -> str | None:
        """The variable name one key is copied under, as :meth:`all_keys` shows it."""
        key = self.key(identifier)
        with self.store.connection() as conn:
            places = [
                dict(row)
                for row in conn.execute(
                    "SELECT name,commented,gone_at AS gone FROM sightings WHERE credential_id=? "
                    "ORDER BY file,line",
                    (identifier,),
                )
            ]
        return variable_name(places, key["env_name"], key["provider_id"])

    # --- Pins and preferences -------------------------------------------------------------------

    def pinned(self) -> set[int]:
        try:
            saved = json.loads(self.store.setting(PINS) or "[]")
            return {int(identifier) for identifier in saved}
        except (TypeError, ValueError):
            return set()

    def pin(self, identifier: int, on: bool) -> None:
        with self.store.connection() as conn:
            self.store._begin_immediate(conn)  # two quick clicks must not lose one another
            pins = self.pinned()
            if on == (identifier in pins):
                return
            self.store.set_setting(PINS, json.dumps(sorted(pins ^ {identifier})))

    def preferences(self) -> dict[str, Any]:
        """The saved look of the dashboard. Anything unreadable falls back to the default."""
        chosen: dict[str, Any] = {}
        for name, choices in CHOICES.items():
            saved = self.store.setting(name)
            chosen[name] = saved if saved in choices else choices[0]
        return chosen | {"reduce_glass": self.store.setting("reduce_glass") == "1"}

    # --- Checks -------------------------------------------------------------------------------

    def checks_on(self) -> bool:
        return self.store.setting("checks_enabled", "1") == "1"

    def due_checks(self, now: datetime | None = None) -> list[int]:
        """Keys whose next check has come, oldest first."""
        moment = now.isoformat() if now else utc_now()
        with self.store.connection() as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT id FROM credentials WHERE deleted_at IS NULL AND enabled=1 "
                    "AND next_check_at IS NOT NULL AND next_check_at<=? ORDER BY next_check_at",
                    (moment,),
                )
            ]

    def checkable(self) -> list[int]:
        """Every key that is turned on and whose service has a check."""
        known = [s.id for s in services().values() if s.check]
        with self.store.connection() as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT id FROM credentials WHERE deleted_at IS NULL AND enabled=1 "
                    f"AND provider_id IN ({','.join('?' * len(known))})",
                    known,
                )
            ]

    def prepare_check(self, identifier: int, manual: bool = False):
        """(service, secret, username, may generate, revision) or None when it cannot be checked."""
        try:
            key = self.key(identifier)
        except NotFound:
            return None
        known, legacy = service(key["provider_id"]), registry().get(key["provider_id"])
        # A key saved for another address, such as a local stand-in, never goes to the real one.
        elsewhere = key["base_url"] and legacy and key["base_url"] != legacy.base_url
        secret = self.store.reveal(identifier) or os.environ.get(key["env_name"] or "")
        if known.check is None or elsewhere or not secret:
            with self.store.connection() as conn:
                conn.execute("UPDATE credentials SET next_check_at=NULL WHERE id=?", (identifier,))
            return None
        # The paid one-token request is for new and empty keys, or a click on Check. The daily
        # look at a working key is free.
        generate = self.store.setting("paid_checks", "1") == "1" and (
            manual or not key["checked_at"] or key["status"] != "ACTIVE"
        )
        return known, secret, key["username"], generate, key["digest"]

    def record_check(self, identifier: int, revision: str, result) -> None:
        now = datetime.now(UTC)
        with self.store.connection() as conn:
            conn.execute(
                "UPDATE credentials SET next_check_at=? WHERE id=? AND digest=?",
                (result.next_check(now), identifier, revision),
            )
            if result.state == "unknown":
                return
            conn.execute(
                "UPDATE credentials SET checked_at=?,balance_json=COALESCE(?,balance_json) "
                "WHERE id=? AND digest=?",
                (
                    now.isoformat(),
                    json.dumps(result.balance) if result.balance else None,
                    identifier,
                    revision,
                ),
            )
        if result.state != "limited":  # A listing limit says nothing about using the key.
            self.set_state(identifier, revision, result.state, result.reason)

    def set_state(self, identifier: int, revision: str, state: str, reason: str | None) -> bool:
        """Record working, no_credit, rejected or blocked. True when that is news."""
        status = {"working": "ACTIVE", "rejected": "INVALID"}.get(state, "UNUSABLE")
        with self.store.connection() as conn:
            self.store._begin_immediate(conn)
            row = conn.execute(
                "SELECT status,status_reason,checked_at,last_used_at FROM credentials "
                "WHERE id=? AND digest=? AND deleted_at IS NULL",
                (identifier, revision),
            ).fetchone()
            if not row or (row["status"] == status and row["status_reason"] == reason):
                return False
            conn.execute(
                "UPDATE credentials SET status=?,status_reason=?,updated_at=? WHERE id=?",
                (status, reason, utc_now(), identifier),
            )
            event = {"no_credit": "empty", "rejected": "rejected", "blocked": "blocked"}.get(state)
            if state == "working":
                event = "recharged" if row["status"] == "UNUSABLE" else "working"
            self._event(conn, event, identifier)
        return True

    # --- Use by connected projects --------------------------------------------------------------

    def keys_for(self, project: dict[str, Any], service_id: str) -> list[dict[str, Any]]:
        """Keys a project may use: its own first, then others of the same owner. Never anyone else's."""
        if not project["owner"]:
            return []
        now = datetime.now(UTC)
        with self.store.connection() as conn:
            rows = [
                dict(row)
                for row in conn.execute(
                    """SELECT c.*,s.env_name FROM credentials c
                    JOIN secrets s ON s.credential_id=c.id
                    WHERE c.deleted_at IS NULL AND c.enabled=1 AND c.provider_id=? AND c.owner=?
                    ORDER BY EXISTS(SELECT 1 FROM sightings g WHERE g.credential_id=c.id
                    AND g.project_id=? AND g.gone_at IS NULL AND g.commented=0) DESC,
                    c.priority,c.id""",
                    (service_id, project["owner"], project["id"]),
                )
            ]
        legacy = registry().get(service_id)
        return [
            row
            for row in rows
            if not (row["base_url"] and legacy and row["base_url"] != legacy.base_url)
            and not (
                row["trial_expires_at"] and datetime.fromisoformat(row["trial_expires_at"]) <= now
            )
        ]

    def limits(self, groups: list[str], model: str, now: datetime) -> dict[str, dict[str, Any]]:
        """Rate limits that still apply to this model, by quota group."""
        if not groups:
            return {}
        with self.store.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM quota_state WHERE model=? AND status IN ('COOLDOWN','EXHAUSTED') "
                f"AND quota_group IN ({','.join('?' * len(groups))})",
                (model, *groups),
            ).fetchall()
        return {
            row["quota_group"]: dict(row)
            for row in rows
            if row["until"] and datetime.fromisoformat(row["until"]) > now
        }

    def clear_limit(self, group: str, model: str) -> None:
        """A key answered although a limit was expected to last longer."""
        with self.store.connection() as conn:
            conn.execute("DELETE FROM quota_state WHERE quota_group=? AND model=?", (group, model))

    def touch_project(self, identifier: int) -> None:
        with self.store.connection() as conn:
            conn.execute(
                "UPDATE project_profiles SET last_request_at=? WHERE id=?", (utc_now(), identifier)
            )

    def spent(self, identifier: int) -> dict[str, float]:
        """Known dollars a project spent on paid keys today and this month (UTC)."""
        day = datetime.now(UTC).date().isoformat()
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT sum(cost_usd),sum(CASE WHEN day=? THEN cost_usd ELSE 0 END) "
                "FROM daily_usage WHERE profile_id=? AND day LIKE ?",
                (day, identifier, day[:7] + "%"),
            ).fetchone()
        return {"monthly": row[0] or 0, "daily": row[1] or 0}

    def key_in_use(self, project_id: int, service_id: str) -> int | None:
        """The key that last answered this project."""
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT credential_id FROM attempts WHERE profile_id=? AND provider_id=? "
                "AND outcome='OK' ORDER BY id DESC LIMIT 1",
                (project_id, service_id),
            ).fetchone()
        return row[0] if row else None

    # --- Events -------------------------------------------------------------------------------

    def _event(self, conn, kind, credential_id=None, project_id=None, detail="") -> None:
        conn.execute(
            "INSERT INTO events(ts,kind,credential_id,project_id,detail) VALUES(?,?,?,?,?)",
            (utc_now(), kind, credential_id, project_id, detail[:200]),
        )
        conn.execute("DELETE FROM events WHERE id<=(SELECT max(id) FROM events)-?", (EVENT_LIMIT,))

    def event(self, kind, credential_id=None, project_id=None, detail="") -> None:
        with self.store.connection() as conn:
            self._event(conn, kind, credential_id, project_id, detail)

    def events(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.store.connection() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    """SELECT e.*,c.label,c.hint,c.provider_id,p.name AS project
                    FROM events e LEFT JOIN credentials c ON c.id=e.credential_id
                    LEFT JOIN project_profiles p ON p.id=e.project_id
                    ORDER BY e.id DESC LIMIT ?""",
                    (limit,),
                )
            ]

    # --- Views --------------------------------------------------------------------------------

    def all_keys(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """Every saved key as the dashboard shows it. No secret values."""
        now = now or datetime.now(UTC)
        with self.store.connection() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT c.*,s.env_name FROM credentials c JOIN secrets s "
                    "ON s.credential_id=c.id WHERE c.deleted_at IS NULL ORDER BY c.id"
                )
            ]
            places = defaultdict(list)
            for r in conn.execute(
                """SELECT s.*,p.name AS project,p.path AS root FROM sightings s
                JOIN project_profiles p ON p.id=s.project_id ORDER BY s.file,s.line"""
            ):
                places[r["credential_id"]].append(
                    {
                        "project_id": r["project_id"],
                        "project": r["project"],
                        "file": os.path.relpath(r["file"], r["root"]).replace("\\", "/"),
                        "line": r["line"],
                        "name": r["name"],
                        "commented": bool(r["commented"]),
                        "gone": bool(r["gone_at"]),
                        "browser": in_browser(r["name"]),
                        "connected": bool(r["linked"]) and not r["gone_at"],
                    }
                )
            limits = defaultdict(list)
            for r in conn.execute(
                "SELECT * FROM quota_state WHERE status IN ('COOLDOWN','EXHAUSTED')"
            ):
                if r["until"] and datetime.fromisoformat(r["until"]) > now:
                    limits[r["quota_group"]].append(dict(r))
            month = (now - timedelta(days=30)).date().isoformat()
            usage = {
                r["credential_id"]: dict(r)
                for r in conn.execute(
                    """SELECT credential_id,sum(attempts) AS requests,sum(input_tokens) AS input_tokens,
                    sum(output_tokens) AS output_tokens,
                    sum(provider_cost_usd+estimated_cost_usd) AS cost_usd,
                    sum(unknown_cost) AS unknown_cost
                    FROM usage_rollups WHERE day>? GROUP BY credential_id""",
                    (month,),
                )
            }
        pins = self.pinned()
        return [
            self._key_view(row, places[row["id"]], limits[quota_key(row)], usage.get(row["id"]))
            | {"pinned": row["id"] in pins}
            for row in rows
        ]

    @staticmethod
    def _key_view(row, places, limits, usage) -> dict[str, Any]:
        known = service(row["provider_id"])
        balance = json.loads(row["balance_json"]) if row["balance_json"] else None
        until = max((limit["until"] for limit in limits), default=None)
        if not row["enabled"]:
            state = "off"
        elif row["status"] == "INVALID":
            state = "rejected"
        elif row["status"] == "UNUSABLE":
            state = "blocked" if row["status_reason"] == "region_blocked" else "no_credit"
        elif limits:
            state = "limited"
        elif row["checked_at"] or row["last_used_at"]:
            state = "working"
        elif row["kind"] in {"password", "app", "database"} or known.id == "private_key":
            state = "stored"  # Nothing to test, so "not checked" would only raise questions.
        else:
            state = "unchecked"
        if balance:
            credit = balance | {"source": "service"}
        elif row["starting_credit_usd"] is not None:
            credit = {
                "remaining": round(max(0, row["starting_credit_usd"] - row["credit_used_usd"]), 4),
                "limit": row["starting_credit_usd"],
                "unit": "usd",
                "source": "entered",
                "at": row["credit_set_at"],
                "uncounted": row["credit_unknown"],
            }
        else:
            credit = None
        return {
            "id": row["id"],
            "service": known.id,
            "service_name": known.name,
            "kind": row["kind"],
            "kind_name": CATEGORIES.get(row["kind"], "Other"),
            "label": row["label"],
            "hint": row["hint"],
            "owner": row["owner"],
            "username": row["username"],
            "note": row["note"],
            "enabled": bool(row["enabled"]),
            "free": row["plan_type"] == "FREE",
            "state": state,
            "state_name": STATES[state],
            "reason": REASONS.get(row["status_reason"] or "", "") if state != "working" else "",
            "limited": [
                {
                    "model": limit["model"],
                    "until": limit["until"],
                    "daily": limit["reason"] == "daily_quota",
                }
                for limit in limits
            ],
            "until": until,
            "checkable": known.check is not None,
            "checked_at": row["checked_at"],
            "next_check_at": row["next_check_at"],
            "last_used_at": row["last_used_at"],
            "created_at": row["created_at"],
            "credit": credit,
            "usage": usage and {k: v for k, v in usage.items() if k != "credential_id"},
            "manage_url": known.manage_url,
            "places": places,
            "env_name": variable_name(places, row["env_name"], row["provider_id"]),
        }

    def projects(self, keys: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """Projects with a folder, each with the keys found in it."""
        keys = self.all_keys() if keys is None else keys
        now = datetime.now(UTC)
        month = (now - timedelta(days=30)).date().isoformat()
        with self.store.connection() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM project_profiles WHERE deleted_at IS NULL AND path IS NOT NULL "
                    "ORDER BY name COLLATE NOCASE"
                )
            ]
            usage = {
                r["profile_id"]: dict(r)
                for r in conn.execute(
                    """SELECT profile_id,sum(attempts) AS requests,sum(input_tokens) AS input_tokens,
                    sum(output_tokens) AS output_tokens,
                    sum(provider_cost_usd+estimated_cost_usd) AS cost_usd,
                    sum(unknown_cost) AS unknown_cost
                    FROM usage_rollups WHERE day>? GROUP BY profile_id""",
                    (month,),
                )
            }
            linked = defaultdict(list)
            for r in conn.execute("SELECT project_id,service,file FROM connections ORDER BY id"):
                linked[r["project_id"]].append({"service": r["service"], "file": r["file"]})
            in_use = {
                (r["profile_id"], r["provider_id"]): r["credential_id"]
                for r in conn.execute(
                    "SELECT profile_id,provider_id,credential_id,max(id) FROM attempts "
                    "WHERE outcome='OK' GROUP BY profile_id,provider_id"
                )
            }
        by_project = defaultdict(dict)
        for key in keys:
            for place in key["places"]:
                if not place["gone"]:
                    by_project[place["project_id"]].setdefault(key["id"], []).append(place)
        return [
            {
                "id": row["id"],
                "name": row["name"],
                "slug": row["slug"],
                "path": row["path"],
                "owner": row["owner"],
                "exists": os.path.isdir(row["path"]),
                "connected_at": row["connected_at"],
                "last_request_at": row["last_request_at"],
                "connections": [
                    {
                        "service": c["service"],
                        "service_name": service(c["service"]).name,
                        "file": os.path.relpath(c["file"], row["path"]).replace("\\", "/"),
                        "using": in_use.get((row["id"], c["service"])),
                    }
                    for c in linked[row["id"]]
                ],
                "daily_limit_usd": row["paid_daily_cap_usd"],
                "monthly_limit_usd": row["paid_monthly_cap_usd"],
                "spent": self.spent(row["id"])
                if (row["paid_daily_cap_usd"], row["paid_monthly_cap_usd"]) != (None, None)
                else None,
                "keys": [
                    {"id": key_id, "places": places}
                    for key_id, places in by_project[row["id"]].items()
                ],
                "usage": usage.get(row["id"])
                and {k: v for k, v in usage[row["id"]].items() if k != "profile_id"},
            }
            for row in rows
            if by_project[row["id"]] or row["connected_at"]
        ]

    # --- Activity -------------------------------------------------------------------------------

    def usage_by_day(self, days: int, now: datetime | None = None) -> list[dict[str, Any]]:
        """Use by connected projects per UTC day, oldest first, with every day present."""
        today = (now or datetime.now(UTC)).date()
        span = [(today - timedelta(days=back)).isoformat() for back in reversed(range(days))]
        with self.store.connection() as conn:
            found = {
                row["day"]: dict(row)
                for row in conn.execute(
                    f"SELECT u.day,{TOTALS} FROM usage_rollups u "
                    "WHERE u.day BETWEEN ? AND ? GROUP BY u.day",
                    (span[0], span[-1]),
                )
            }
        empty = dict.fromkeys(SUMMED, 0) | {"cost_usd": 0.0}
        return [found.get(day) or {"day": day} | empty for day in span]

    def activity(self, days: int, now: datetime | None = None) -> dict[str, Any]:
        """Totals, charts and the latest requests. Counts and names only, never content.

        Totals come from the daily rollups, which are kept. The single requests are pruned after
        30 days.
        """
        daily = self.usage_by_day(days, now)
        span = (daily[0]["day"], daily[-1]["day"])
        order = "ORDER BY requests DESC,cost_usd DESC,id LIMIT 20"
        with self.store.connection() as conn:
            by_project = [
                dict(row) | {"name": row["name"] or "Removed project"}
                for row in conn.execute(
                    "SELECT u.profile_id AS id,p.name,sum(u.attempts) AS requests,"
                    "sum(u.provider_cost_usd+u.estimated_cost_usd) AS cost_usd,"
                    "sum(u.unknown_cost) AS unknown_cost FROM usage_rollups u "
                    "LEFT JOIN project_profiles p ON p.id=u.profile_id "
                    f"WHERE u.day BETWEEN ? AND ? GROUP BY u.profile_id {order}",
                    span,
                )
            ]
            by_key = [
                {
                    "id": row["id"],
                    "label": row["label"],
                    "service": row["provider_id"],
                    "service_name": service(row["provider_id"]).name,
                    "requests": row["requests"],
                    "cost_usd": row["cost_usd"],
                    "unknown_cost": row["unknown_cost"],
                }
                for row in conn.execute(
                    "SELECT c.id,c.label,c.provider_id,sum(u.attempts) AS requests,"
                    "sum(u.provider_cost_usd+u.estimated_cost_usd) AS cost_usd,"
                    "sum(u.unknown_cost) AS unknown_cost FROM usage_rollups u "
                    "JOIN credentials c ON c.id=u.credential_id "
                    f"WHERE u.day BETWEEN ? AND ? GROUP BY c.id {order}",
                    span,
                )
            ]
            recent = [
                self._request_view(row)
                for row in conn.execute(
                    "SELECT a.*,p.name AS project,c.label FROM attempts a "
                    "LEFT JOIN project_profiles p ON p.id=a.profile_id "
                    "LEFT JOIN credentials c ON c.id=a.credential_id "
                    "WHERE a.ts>=? ORDER BY a.ts DESC,a.id DESC LIMIT 50",
                    (span[0],),
                )
            ]
        return {
            "days": daily,
            "totals": {name: sum(day[name] for day in daily) for name in SUMMED},
            "by_project": by_project,
            "by_key": by_key,
            "recent": recent,
        }

    @staticmethod
    def _request_view(row) -> dict[str, Any]:
        """One line of the request history. Columns are picked by name, never passed through."""
        cost = row["provider_cost_usd"]
        return {
            "ts": row["ts"],
            "project": row["project"] or row["profile_slug"] or "Removed project",
            "project_id": row["profile_id"],
            "key_id": row["credential_id"],
            "key_label": row["label"] or row["credential_label"] or "Removed key",
            "service": row["provider_id"],
            "service_name": service(row["provider_id"]).name,
            "model": clean(row["model"], 200) or "",
            "ok": row["outcome"] == "OK",
            "outcome": row["outcome"],
            "status": row["http_status"],
            "input_tokens": row["input_tokens"],
            "output_tokens": row["output_tokens"],
            "cost_usd": row["estimated_cost_usd"] if cost is None else cost,
        }

    def owners(self) -> list[str]:
        with self.store.connection() as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT owner FROM credentials WHERE owner IS NOT NULL AND deleted_at IS NULL "
                    "UNION SELECT owner FROM project_profiles WHERE owner IS NOT NULL "
                    "AND deleted_at IS NULL ORDER BY 1"
                )
            ]
