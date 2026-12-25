"""Keys, projects, owners and folders: everything the dashboard and commands show.

A *key* is any saved secret. A *project* is a folder. An *owner* is whoever pays. The library
records what the scanner finds, keeps where each key is used, and builds the views; it never
returns a secret value except through :meth:`Library.reveal`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import sqlite3
import stat
import sys
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from quotamesh import care, envwrite, gitinfo, tools
from quotamesh.checkup import mode, quoted
from quotamesh.config import registry
from quotamesh.engine.select import quota_key
from quotamesh.envfile import MAX_VALUE, Secret, suggested_plan
from quotamesh.recognize import (
    EMAIL,
    TOKEN_PREFIX,
    Match,
    expiry_of,
    identify,
    in_browser,
    not_an_api_key,
    recognize,
    services_at,
    tags_for,
)
from quotamesh.scan import (
    UNREADABLE,
    FileScan,
    Found,
    file_kind,
    is_code,
    likely_folders,
    project_root,
    read_file,
    walk,
    website,
)
from quotamesh.services import CATEGORIES, notice_for, notices, service, services
from quotamesh.store import OWN_ADDRESS, Store, identity, later, utc_now
from quotamesh.vault import mask

LOG = logging.getLogger("quotamesh")
EVENT_LIMIT = 500
KEPT_VERSIONS = 10  # of one .env file
MAX_TAGS = 12
PAID_AGAIN, PAID_FOR = timedelta(minutes=2), timedelta(hours=1)
COMPUTER = "This computer"  # the project that holds the tools' own settings
OWNER_RULES = "owner_rules"  # a setting: who pays for everything under a folder
NOT_ALLOWED = "QuotaMesh may not open this folder." + (
    " Allow it in System Settings, Privacy & Security, Files and Folders."
    if sys.platform == "darwin"
    else ""
)
MAX_UNREAD = 50  # files named per folder
ODD_NAME = "Its name or folder has characters that cannot be saved. Rename it"
STATES = {
    "working": "Working",
    "no_credit": "No credit",
    "limited": "Rate limited",
    "rejected": "Rejected",
    "expired": "Expired",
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
    "switched_off": "The service switched this key or its account off.",
    OWN_ADDRESS: "A file gives this key an address of its own, so QuotaMesh does not check it, "
    "send it anywhere or switch to it.",
}
# A name worth writing into a .env file; "in code" and a lone "KEY" are not.
VARIABLE = re.compile(r"(?!(?:API_)?KEY$|ID$)[A-Za-z_]\w{1,99}")
BLOCKED = frozenset(["region_blocked", "switched_off"])


# Changes worth a notification, and how it says them.
NEWS = {
    "rejected": "was rejected by the service",
    "empty": "has no credit",
    "blocked": "is blocked",
    "ending": "expires within a week",
    "expired": "has expired",
    "lost": "lost lines of its .env file",
}
GOOD_NEWS = {"paid": "has credit again"}


class LibraryError(ValueError):
    """A request that cannot be done; the message is safe to show."""

    status = 400


class NotFound(LibraryError):
    status = 404


def clean(text: str | None, limit: int = 100) -> str | None:
    """Trimmed printable text, or None when nothing is left."""
    value = "".join(ch for ch in (text or "").strip() if ch.isprintable())
    return value[:limit] or None


def showable(path: str) -> str:
    """A path as text. Linux allows names that are not."""
    return os.fsencode(path).decode("utf-8", "replace")


def there(project: str) -> str:
    """A project's name as seen from another device."""
    return "Tools" if project == COMPUTER else project


def clean_tags(tags: list[str]) -> list[str]:
    """Trimmed, without repeats that differ only in case."""
    found = {}
    for tag in tags:
        if text := clean(tag, 30):
            found.setdefault(text.lower(), text)
    return list(found.values())[:MAX_TAGS]


def end_date(text: str | None) -> str | None:
    """``2027-01-31`` or a full moment. A day counts until it is over."""
    if not text:
        return None
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        raise LibraryError("Enter the date as year-month-day.") from None
    if len(text) == 10:
        found += timedelta(days=1)
    return (found if found.tzinfo else found.replace(tzinfo=UTC)).isoformat()


def last_day(ends: str) -> str:
    """The last day on which something that ends at a moment still works."""
    return (datetime.fromisoformat(ends) - timedelta(seconds=1)).date().isoformat()


def facts_of(name: str, value: str, row) -> dict[str, Any]:
    """Columns that the value and its variable explain by themselves."""
    known, found = service(row["provider_id"]), recognize(name, value) or identify(name, value)
    certain = found is not None and found.certain and found.service == known.id
    match, ends = Match(known.id, row["kind"], certain), expiry_of(value)
    testable = row["kind"] != "id" and not not_an_api_key(name, match)
    return {
        "tags": json.dumps(tags_for(name, value, match)),
        "expires_at": ends,
        "expires_source": ends and "value",
        "testable": int(testable and (known.check is None or known.check.fits(value))),
    }


class Library:
    def __init__(self, store: Store):
        self.store = store
        self.scan_lock = threading.Lock()  # one scan at a time, from any caller
        self.environment: Mapping[str, str] = os.environ  # wins over .env files in most programs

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
                dict(row)
                | {
                    "exists": os.path.isdir(row["path"]),
                    "unread": json.loads(row["unread"] or "[]"),
                }
                for row in conn.execute("SELECT * FROM folders ORDER BY path")
            ]

    def scan_folder(
        self,
        identifier: int,
        progress: Callable[[int, int], None] | None = None,
        *,
        everything: bool = False,
    ) -> dict[str, int]:
        """Read every secret file in one folder and record the result.

        Code is read once and then only when it changed; ``everything`` reads all of it again.
        """
        with self.store.connection() as conn:
            row = conn.execute("SELECT * FROM folders WHERE id=?", (identifier,)).fetchone()
        if not row:
            raise NotFound("Folder not found")
        folder, first = Path(row["path"]), row["scanned_at"] is None
        started, now = time.monotonic(), utc_now()
        nothing = {"files": 0, "keys": 0, "new": 0, "unread": 0, "ms": 0}
        if not os.path.isdir(folder):
            with self.store.connection() as conn:
                conn.execute(
                    "UPDATE folders SET problem=? WHERE id=?", ("Folder not found", identifier)
                )
            return nothing
        try:
            os.scandir(folder).close()
        except OSError:
            # Not the same as an empty folder: its keys must not be marked as gone.
            with self.store.connection() as conn:
                conn.execute("UPDATE folders SET problem=? WHERE id=?", (NOT_ALLOWED, identifier))
            return nothing
        since, before = None, self._project_rows()
        if self.store.setting("scan_code", "1") == "1":
            read_at = row["read_at"] if not everything else None
            since = datetime.fromisoformat(read_at).timestamp() - 60 if read_at else 0.0
            if since and self._code_moved(row["scanned_at"]):
                since = 0.0  # moved files keep their old times
        cache: dict = {}
        repositories: dict[Path, gitinfo.Repository] = {}
        # Recorded by scan_tools(), under their own project.
        mine = tools.kinds(Path.home()) if self.store.setting("tool_files") == "1" else {}
        files, keys, new, plain = 0, set(), [], []
        present, code = set(), self._code_files()
        examples: dict[Path, list[Path]] = defaultdict(list)  # and certificates, by project
        unread: dict[str, str] = {}  # file or folder: why
        tokens: dict[int, set[int]] = defaultdict(set)  # project: whose tokens its files have

        def also(name: str, path: str) -> None:
            if path != showable(path):
                return
            if name == ".git":
                examples[Path(path).parent] += []
            elif care.noticed(name):
                examples[project_root(Path(path), folder, cache)].append(Path(path))

        def every() -> Iterator[Path]:
            yield from walk(folder, code_since=since, also=also, closed=unread.__setitem__)
            if since:
                # A project that is new here may have been moved, so all of its code is read.
                for project in self._project_rows().keys() - before.keys():
                    root = Path(self.project(project)["path"])
                    if self._within(str(root), str(folder)):
                        yield from walk(root, code_since=0.0)

        for file in every():
            path = os.path.normcase(file)
            if path in mine or path in present:
                continue
            present.add(path)
            try:
                scan = read_file(file)
                if why := scan.problem or scan.warning:
                    unread[str(file)] = why
                coded = file_kind(file.name, file.parent.name) is None
                if coded and not scan.found and path not in code:
                    continue  # ordinary code
                root = project_root(file, folder, cache)
                if root not in repositories:
                    repositories[root] = gitinfo.read(root)
                found, created = self.record_file(file, root, scan, repositories[root], quiet=first)
            except sqlite3.Error:
                raise
            except Exception as exc:  # noqa: BLE001 - one odd file must not end the scan
                unread[str(file)] = ODD_NAME if isinstance(exc, UnicodeError) else UNREADABLE
                continue
            for _, token in scan.tokens:
                if (owner := self.project_for_token(token)) and owner["path"] != str(root):
                    tokens[owner["id"]].add(self._project_at(root))
            files += not coded or bool(found)
            keys.update(found)
            new.extend(created)
            if scan.text and not found:
                plain.append((file, root, scan))
            if progress:
                progress(files, len(keys))
        for file, root, scan in plain:
            # Settings without a key still belong to the project once another file made it one.
            self._keep_plain(file, root, scan)
        names = [
            {"file": showable(os.path.relpath(path, folder)).replace("\\", "/"), "why": why}
            for path, why in sorted(unread.items())
        ]
        with self.store.connection() as conn:
            for file in self.known_files():
                path = os.path.normcase(file)
                skipped = path in mine or is_code(Path(file).name) and os.path.isfile(file)
                # Nobody knows what a folder holds that cannot be opened right now.
                skipped = skipped or any(self._within(file, place) for place in unread)
                if self._within(file, str(folder)) and path not in present and not skipped:
                    self._mark_gone(conn, file)
            conn.execute(
                "UPDATE folders SET scanned_at=?,read_at=?,files=?,unread=?,problem=NULL WHERE id=?",
                (
                    utc_now(),
                    now if since is not None else None,
                    files,
                    json.dumps(names[:MAX_UNREAD]),
                    identifier,
                ),
            )
            if first and new:
                count = "1 key" if len(new) == 1 else f"{len(new)} keys"
                self._event(conn, "scanned", detail=f"{count} in {folder.name}")
        self._reunite(before, tokens, lambda place: project_root(place / ".env", folder, cache))
        self._look_after(folder, examples)
        return {
            "files": files,
            "keys": len(keys),
            "new": len(new),
            "unread": len(unread),
            "ms": int((time.monotonic() - started) * 1000),
        }

    # --- Projects that moved ------------------------------------------------------------------

    def _project_rows(self) -> dict[int, dict[str, Any]]:
        with self.store.connection() as conn:
            return {
                row["id"]: dict(row)
                for row in conn.execute(
                    "SELECT * FROM project_profiles WHERE deleted_at IS NULL AND path IS NOT NULL"
                )
            }

    def _project_at(self, root: Path) -> int | None:
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT id FROM project_profiles WHERE path=? AND deleted_at IS NULL", (str(root),)
            ).fetchone()
        return row and row["id"]

    def _is_gone(self, folder: str) -> bool:
        """A project's folder does not exist any more, which is not the same as a missing drive."""
        return not os.path.isdir(folder) and self._is_there(folder) is False

    def _code_moved(self, scanned_at: str) -> bool:
        """Whether a project with keys in its code has disappeared since the last scan."""
        with self.store.connection() as conn:
            rows = conn.execute(
                "SELECT DISTINCT s.file,p.path FROM sightings s JOIN project_profiles p "
                "ON p.id=s.project_id WHERE (s.gone_at IS NULL OR s.gone_at>?) "
                "AND p.deleted_at IS NULL",
                (scanned_at,),
            ).fetchall()
        return any(self._is_gone(p) for p in {r["path"] for r in rows if is_code(r["file"])})

    def _reunite(
        self,
        before: dict[int, dict[str, Any]],
        tokens: dict[int, set[int]],
        root_of: Callable[[Path], Path],
    ) -> None:
        """Projects whose folder was moved or renamed, or whose root is another folder now.

        ``before`` are the projects from before this scan, and ``tokens`` says in which projects
        the token of another one was found.
        """
        rows = self._project_rows()
        fresh = [row for number, row in rows.items() if number not in before]
        if not fresh:
            return
        lost = [r for n, r in rows.items() if n in before and self._is_gone(r["path"])]
        moves = [(o, n) for o in lost for n in fresh if self._same_project(o, n, tokens)]
        seen = [row["id"] for move in moves for row in move]
        for old, new in moves:
            if seen.count(old["id"]) == seen.count(new["id"]) == 1:  # otherwise it is a guess
                self._take_over([old], new)
        for new in fresh:
            # Its files were in projects of their own until package.json appeared above them.
            parts = [
                r
                for n, r in rows.items()
                if n in before
                and Path(new["path"]) in Path(r["path"]).parents
                and not self.project_files(n)
                and root_of(Path(r["path"])) == Path(new["path"])
            ]
            connected = [part for part in parts if part["connected_at"]]
            if len({part["owner"] for part in parts}) == 1 and len(connected) <= 1:
                self._take_over(parts, new)

    def _same_project(self, old: dict, new: dict, tokens: dict[int, set[int]]) -> bool:
        if new["id"] in tokens[old["id"]] or old["remote"] and old["remote"] == new["remote"]:
            return True
        if old["remote"] and new["remote"]:
            return False
        with self.store.connection() as conn:
            return bool(
                conn.execute(
                    "SELECT 1 FROM env_files a JOIN env_files b ON a.file=b.file "
                    "AND a.digest=b.digest WHERE a.project_id=? AND b.project_id=? "
                    "AND a.current=1 AND b.current=1 AND a.device_id IS NULL "
                    "AND b.device_id IS NULL AND EXISTS(SELECT 1 FROM sightings s "
                    "WHERE s.project_id=b.project_id AND s.gone_at IS NULL)",
                    (old["id"], new["id"]),
                ).fetchone()
            )

    def _take_over(self, parts: list[dict[str, Any]], new: dict[str, Any]) -> None:
        """``new`` gets what was known about the same project in its former place."""
        target, vault, again = new["id"], self.store.vault, set()
        with self.store.connection() as conn:
            self.store._begin_immediate(conn)
            for old in parts:
                number, moved = old["id"], not os.path.isdir(old["path"])
                home = Path(new["path"]) if moved else Path(old["path"])
                inside = "" if moved else self.short_name(old["path"], new["path"]) + "/"

                def now_at(file: str, was: str = old["path"], home: Path = home) -> str:
                    return str(home / os.path.relpath(file, was))

                for row in conn.execute(
                    "SELECT * FROM sightings WHERE project_id=?", (number,)
                ).fetchall():
                    conn.execute(
                        "UPDATE OR IGNORE sightings SET project_id=?,file=?,gone_at=? WHERE id=?",
                        (
                            target,
                            now_at(row["file"]),
                            None if row["linked"] else row["gone_at"] or utc_now(),
                            row["id"],
                        ),
                    )
                for row in conn.execute(
                    "SELECT * FROM env_files WHERE project_id=? AND device_id IS NULL ORDER BY id",
                    (number,),
                ).fetchall():
                    file = inside + row["file"]
                    same = conn.execute(
                        "SELECT max(digest=?) AS held,count(*) AS here FROM env_files "
                        "WHERE project_id=? AND file=? AND current=1",
                        (row["digest"], target, file),
                    ).fetchone()
                    if not same["held"]:
                        conn.execute(
                            "UPDATE env_files SET project_id=?,file=?,current=? WHERE id=?",
                            (target, file, int(row["current"] and not same["here"]), row["id"]),
                        )
                for row in conn.execute(
                    "SELECT * FROM connections WHERE project_id=?", (number,)
                ).fetchall():
                    edits, file = vault.open(row["edits"], f"connection:{number}"), row["file"]
                    again.add(now_at(file))
                    conn.execute(
                        "UPDATE connections SET project_id=?,file=?,edits=? WHERE id=?",
                        (
                            target,
                            now_at(file),
                            vault.seal(edits, f"connection:{target}"),
                            row["id"],
                        ),
                    )
                values = {
                    name: old[name]
                    for name in ("connected_at", "paid_daily_cap_usd", "paid_monthly_cap_usd")
                    if old[name] is not None
                }
                if len(parts) == 1 and old["name"] != (
                    clean(Path(old["path"]).name) or old["path"]
                ):
                    values["name"] = old["name"]
                if old["connected_at"] and old["token"]:
                    token = vault.open(old["token"], f"project:{number}")
                    values["token"] = vault.seal(token, f"project:{target}")
                    values["token_digest"] = old["token_digest"]
                self._retire_project(conn, number)
                if values:
                    conn.execute(
                        "UPDATE project_profiles SET "
                        + ",".join(k + "=?" for k in values)
                        + " WHERE id=?",
                        [*values.values(), target],
                    )
                for table, column in (
                    ("attempts", "profile_id"),
                    ("usage_rollups", "profile_id"),
                    ("daily_usage", "profile_id"),
                    ("events", "project_id"),
                ):
                    conn.execute(
                        f"UPDATE OR IGNORE {table} SET {column}=? WHERE {column}=?",
                        (target, number),
                    )
        if parts[0]["owner"]:
            self.update_project(target, {"owner": parts[0]["owner"]})
        for file in sorted(again):
            # The lines with a token count as uses of their keys once the project is connected.
            self.record_file(Path(file), Path(new["path"]), self.read(Path(file)))

    @staticmethod
    def _retire_project(conn, identifier: int) -> None:
        """Forget a project: its places and kept files. Its keys stay saved."""
        for table in ("sightings", "env_files", "connections"):
            conn.execute(f"DELETE FROM {table} WHERE project_id=?", (identifier,))
        # The row stays for its history, without anything that would come back with the folder.
        conn.execute(
            "UPDATE project_profiles SET deleted_at=?,owner=NULL,token=NULL,token_digest=NULL,"
            "connected_at=NULL,checkup=NULL,paid_daily_cap_usd=NULL,paid_monthly_cap_usd=NULL "
            "WHERE id=?",
            (utc_now(), identifier),
        )

    def forget_project(self, identifier: int) -> None:
        """Take a project off the list once its folder is gone, with its kept files."""
        project = self.project(identifier)
        if not os.path.isdir(project["path"]):
            if not self._is_gone(project["path"]):
                raise LibraryError("Its folder cannot be reached right now, so it may come back.")
        elif self.project_files(identifier) or project["connected_at"]:
            raise LibraryError("This project is still in its folder. Remove it from there first.")
        with self.store.connection() as conn:
            self._retire_project(conn, identifier)

    def _look_after(self, folder: Path, examples: dict[Path, list[Path]]) -> None:
        """Look at the ``.env`` files of every project in a folder, also of one without any yet."""
        with self.store.connection() as conn:
            rows = conn.execute("SELECT * FROM project_profiles WHERE path IS NOT NULL").fetchall()
            addresses = {row["remote"] for row in rows if row["remote"] and not row["deleted_at"]}
            addresses |= {r[0] for r in conn.execute("SELECT DISTINCT remote FROM env_files")}
            known = {row["path"]: row for row in rows if not row["deleted_at"]}
            for root, found in examples.items():
                # A fresh clone or worktree: it needs a file that this copy does not have yet.
                if str(root) in known or root == Path.home():
                    continue
                remote = gitinfo.remote(root)
                near = any(file.parent == root for file in found)
                if (near and (root / ".git").exists()) or (remote and remote in addresses):
                    project = self._project(conn, root) | {"remote": remote}
                    conn.execute(
                        "UPDATE project_profiles SET remote=? WHERE id=?", (remote, project["id"])
                    )
                    known[str(root)] = project
        for path, project in known.items():
            if not self._within(path, str(folder)):
                continue
            try:
                care.look(self, dict(project), examples.get(Path(path), ()))
            except sqlite3.Error:
                raise
            except Exception as exc:  # noqa: BLE001 - the other projects are looked at anyway
                LOG.warning("Check-up failed: %s", type(exc).__name__)

    def look_again(self, project: int) -> dict[str, Any] | None:
        return care.look(self, self.project(project))

    def beside(self) -> dict[str, int]:
        """Files that change what a check-up says, and their project: a pulled example file, the
        rules of Git and Docker, and a ``.env`` file that somebody may be about to create."""
        with self.store.connection() as conn:
            rows = conn.execute(
                "SELECT id,path,checkup FROM project_profiles "
                "WHERE deleted_at IS NULL AND checkup IS NOT NULL"
            ).fetchall()
        result = {}
        for row in rows:
            found = json.loads(row["checkup"])
            names = {*found["examples"], ".gitignore", ".dockerignore"}
            names |= {gap["target"] for gap in found["missing"] if not gap["exists"]}
            if not found["files"]:
                names |= {".env", ".env.local"}
            result |= {os.path.join(row["path"], *name.split("/")): row["id"] for name in names}
        return result

    def look_beside(self, path: str, project: int) -> None:
        """One of the files of :meth:`beside` appeared, changed or went away."""
        file = Path(path)
        ours = file_kind(file.name, file.parent.name) == "env" and not file.is_symlink()
        if ours and self._is_there(path):
            self.record_file(file, Path(self.project(project)["path"]), self.read(file))
        self.look_again(project)

    def scan_file(self, path: str) -> tuple[set[int], list[int]]:
        """Re-read one known file after it changed or disappeared."""
        file, result, there = Path(path), (set(), []), self._is_there(path)
        if file.is_symlink() and not self.is_tool(path):
            there = False  # a link took its place, and a scan does not follow it either
        with self.store.connection() as conn:
            root = self._root_of(conn, path)
            if root is None or there is None:
                return result
            if not there:
                self._mark_gone(conn, path)
        if there:
            result = self.record_file(file, root, self.read(file))
        if file_kind(file.name, file.parent.name) == "env":
            with self.store.connection() as conn:
                project = self._project(conn, root)
            care.look(self, project)
        return result

    @staticmethod
    def _kept_places(conn) -> list[tuple[str, str, str]]:
        """(project folder, file, when it was read) for every .env file that is kept."""
        return [
            (row["path"], os.path.join(row["path"], *row["file"].split("/")), row["saved_at"])
            for row in conn.execute(
                "SELECT p.path,e.file,e.saved_at FROM env_files e JOIN project_profiles p "
                "ON p.id=e.project_id WHERE e.device_id IS NULL AND e.current=1 "
                "AND p.deleted_at IS NULL"
            )
        ]

    def _root_of(self, conn, path: str) -> Path | None:
        """The project of a known file, also of one without any key."""
        row = conn.execute(
            "SELECT p.path FROM sightings s JOIN project_profiles p ON p.id=s.project_id "
            "WHERE s.file=? ORDER BY s.gone_at IS NOT NULL,s.seen_at DESC LIMIT 1",
            (path,),
        ).fetchone()
        roots = [row["path"]] if row else []
        roots += [root for root, file, _ in self._kept_places(conn) if file == path and not row]
        return Path(roots[0]) if roots else None

    def _is_there(self, path: str) -> bool | None:
        """Whether a file still exists. None while its folder or drive cannot be reached."""
        try:
            mode = os.stat(path).st_mode
        except (FileNotFoundError, NotADirectoryError):
            added = [f for f in self.folders() if self._within(path, f["path"])]
            return False if all(f["exists"] for f in added) else None
        except OSError:
            return None
        # A named pipe may well hand out the same keys.
        return True if stat.S_ISREG(mode) else False if stat.S_ISDIR(mode) else None

    @staticmethod
    def read(file: Path) -> FileScan:
        """Read a known file in its own format, also when only its place tells which that is."""
        how = tools.kinds(Path.home()).get(os.path.normcase(file))
        return tools.read(file, how) if how else read_file(file)

    @staticmethod
    def is_tool(file: str) -> bool:
        """The settings of a command-line tool, which are read but never written."""
        return os.path.normcase(file) in tools.kinds(Path.home()) or tools.is_variables(file)

    # --- The tools' own settings on this computer --------------------------------------------

    def scan_tools(self, home: Path | None = None) -> dict[str, int]:
        """Read the keys that command-line tools keep in the home folder, once it is allowed."""
        home, started = home or Path.home(), time.monotonic()
        if self.store.setting("tool_files") != "1":
            return {"files": 0, "keys": 0, "new": 0, "ms": 0}
        first = self.store.setting("tools_scanned_at") is None
        files, keys, new = 0, set(), []
        for file, scan in tools.read_all(home):
            found, created = self.record_file(file, home, scan, gitinfo.Repository(), quiet=first)
            files += bool(found)
            keys.update(found)
            new.extend(created)
        self.store.set_setting("tools_scanned_at", utc_now())
        if first and new:
            count = "1 key" if len(new) == 1 else f"{len(new)} keys"
            self.event("scanned", detail=f"{count} in this computer's tools")
        ms = int((time.monotonic() - started) * 1000)
        return {"files": files, "keys": len(keys), "new": len(new), "ms": ms}

    def forget_tools(self, home: Path | None = None) -> None:
        """Stop reading the tools' files. Keys already saved stay, without their place."""
        kinds = tools.kinds(home or Path.home())
        with self.store.connection() as conn:
            for row in conn.execute("SELECT DISTINCT file FROM sightings").fetchall():
                if os.path.normcase(row["file"]) in kinds or tools.is_variables(row["file"]):
                    self._mark_gone(conn, row["file"])
        self.store.set_setting("tools_scanned_at", None)

    def known_files(self) -> list[str]:
        with self.store.connection() as conn:
            return [
                row["file"]
                for row in conn.execute("SELECT DISTINCT file FROM sightings WHERE gone_at IS NULL")
                if not tools.is_variables(row["file"])
            ]

    def watched(self) -> dict[str, str]:
        """Files to read again once they change, and when each was last read."""
        with self.store.connection() as conn:
            found = {file: read for _, file, read in self._kept_places(conn)}
            for row in conn.execute(
                "SELECT file,max(seen_at) AS seen FROM sightings WHERE gone_at IS NULL GROUP BY file"
            ):
                found[row["file"]] = max(row["seen"], found.get(row["file"], ""))
        return {file: read for file, read in found.items() if not tools.is_variables(file)}

    @staticmethod
    def short_name(file: str, root: str) -> str:
        """A file as people know it: its path inside the project, with ``/``."""
        if tools.is_variables(file):
            return "Windows user variables"
        return os.path.relpath(file, root).replace("\\", "/")

    def _code_files(self) -> set[str]:
        """Code that held a key at the last look, so its removal is noticed too."""
        return {os.path.normcase(f) for f in self.known_files() if is_code(Path(f).name)}

    def _mark_gone(self, conn, file: str, keep: set[tuple[int, str]] = frozenset()) -> None:
        for row in conn.execute(
            "SELECT id,credential_id,name FROM sightings WHERE file=? AND gone_at IS NULL", (file,)
        ).fetchall():
            if (row["credential_id"], row["name"]) not in keep:
                conn.execute("UPDATE sightings SET gone_at=? WHERE id=?", (utc_now(), row["id"]))

    def record_file(
        self,
        file: Path,
        root: Path,
        scan: FileScan,
        repository: gitinfo.Repository | None = None,
        *,
        quiet: bool = False,
    ) -> tuple[set[int], list[int]]:
        """Save what one file holds. Returns (all key ids in it, ids that are new).

        IDs and public keys are saved as well, but they are neither counted nor announced.
        """
        if scan.problem:
            return set(), []  # Unreadable right now; what is known about it stays.
        keys, created, keep = set(), [], set()
        here, away = set(), set()  # ids of the keys without and with an address of their own
        with self.store.connection() as conn:
            self.store._begin_immediate(conn)
            if not scan.found and not scan.ids and not scan.tokens:
                self._mark_gone(conn, str(file))
                if scan.text:
                    self._keep_plain(file, root, scan)
                return set(), []
            repository = repository or gitinfo.read(root)
            project = self._project(conn, root)
            if (project["remote"], project["git_email"]) != (repository.remote, repository.email):
                conn.execute(
                    "UPDATE project_profiles SET remote=?,git_email=? WHERE id=?",
                    (repository.remote, repository.email, project["id"]),
                )
                project |= {"remote": repository.remote, "git_email": repository.email}
            inside = self.short_name(str(file), str(root))
            tracked = int(inside in repository.tracked)
            for found in (*scan.found, *scan.ids):
                identifier, new = self._save_found(
                    conn, found, project["owner"], source="scan", file=str(file)
                )
                if identifier is None:
                    continue
                (away if found.own_address else here).add(identifier)
                keep.add((identifier, found.name))
                conn.execute(
                    """INSERT INTO sightings
                    (credential_id,project_id,file,line,name,commented,tracked,seen_at)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(credential_id,file,name) DO UPDATE SET
                    project_id=excluded.project_id,line=excluded.line,commented=excluded.commented,
                    tracked=excluded.tracked,linked=0,seen_at=excluded.seen_at,gone_at=NULL""",
                    (
                        identifier,
                        project["id"],
                        str(file),
                        found.line,
                        found.name,
                        int(found.commented),
                        tracked,
                        utc_now(),
                    ),
                )
                if found.match.kind == "id":
                    continue
                keys.add(identifier)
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
            if scan.text:
                self._keep_file(conn, project, file, scan.text.reveal())
        for identifier in here - away:
            self._come_home(identifier, str(file))
        return keys, created

    def _saved(self, conn, digest: str):
        return conn.execute(
            "SELECT * FROM credentials WHERE digest=? ORDER BY deleted_at IS NOT NULL, id LIMIT 1",
            (digest,),
        ).fetchone()

    def _same_entry(self, conn, found: Found, digest: str, plain: str, file: str | None):
        """The saved entry this is, also when a login's user name was not known in one place."""
        # What the person corrected about an entry stays with its place in the file.
        if file and (
            row := conn.execute(
                "SELECT c.* FROM sightings s JOIN credentials c ON c.id=s.credential_id "
                "WHERE s.file=? AND s.name=? AND c.fingerprint=? AND c.edited_at IS NOT NULL "
                "AND c.deleted_at IS NULL ORDER BY s.gone_at IS NOT NULL,s.id LIMIT 1",
                (file, found.name, plain[:12]),
            ).fetchone()
        ):
            return row
        if (row := self._saved(conn, digest)) or found.match.kind != "password":
            return row
        if found.username:
            row = self._saved(conn, plain)
            if row and row["kind"] == "password" and not row["username"]:
                conn.execute("UPDATE credentials SET digest=? WHERE id=?", (digest, row["id"]))
                return row
            return None
        logins = conn.execute(
            "SELECT * FROM credentials WHERE fingerprint=? AND kind='password' "
            "AND deleted_at IS NULL LIMIT 2",
            (plain[:12],),
        ).fetchall()
        return logins[0] if len(logins) == 1 else None

    def _save_found(
        self, conn, found: Found, owner: str | None, *, source: str, file: str | None = None
    ) -> tuple[int | None, bool]:
        value, match, vault = found.value.reveal(), found.match, self.store.vault
        same = identity(match.kind, match.service, found.username, value, found.site)
        digest = vault.digest(same)
        plain = vault.digest(value)
        row, removed = self._same_entry(conn, found, digest, plain, file), None
        if row and row["deleted_at"]:
            if source == "scan":
                return None, False  # The user removed this key; do not bring it back.
            conn.execute("UPDATE credentials SET digest='' WHERE id=?", (row["id"],))
            row, removed = None, row["deleted_at"]
        if row:
            learned = {"owner": owner, "username": found.username, "email": found.email}
            learned = {k: v for k, v in learned.items() if v and not row[k]}
            if learned:
                conn.execute(
                    "UPDATE credentials SET " + ",".join(k + "=?" for k in learned) + " WHERE id=?",
                    [*learned.values(), row["id"]],
                )
            self._save_login(conn, row["id"], found, owner, source)
            # What another device says does not count against the files here.
            if found.own_address and not (source == "device" and self._held(conn, row["id"])):
                self._stay_home(conn, row["id"])
            return row["id"], False
        known, now = service(match.service), utc_now()
        label, number = found.label, 1
        rows = conn.execute(
            "SELECT label FROM credentials WHERE substr(label,1,?)=? AND deleted_at IS NULL",
            (len(label), label),
        )
        taken = {row["label"] for row in rows}
        while label in taken:
            number += 1
            label = f"{found.label} ({number})"
        legacy = registry().get(known.id)
        ends = expiry_of(value)
        testable = (
            found.testable
            and not found.own_address
            and match.kind != "id"
            and (known.check is None or known.check.fits(value))
        )
        # What somebody typed as a name, such as "Mail", is a variable only when it looks like one.
        variable = VARIABLE.fullmatch(found.name) and (source != "manual" or found.name.isupper())
        values = {
            "uid": secrets.token_hex(12),
            "provider_id": known.id,
            "label": label,
            "variable": found.name if variable else None,
            "plan_type": "FREE" if known.free_tier else suggested_plan(known.id),
            "base_url": legacy.base_url if legacy else "",
            "fingerprint": plain[:12],
            "digest": digest,
            "hint": mask(value, match.kind),
            "kind": match.kind,
            "owner": owner,
            "username": found.username,
            "email": found.email,
            "site": found.site,
            "note": found.note,
            "tags": json.dumps(clean_tags(list(found.tags))),
            "expires_at": ends,
            "expires_source": ends and "value",
            "testable": int(testable),
            "status_reason": OWN_ADDRESS if found.own_address else None,
            "source": source,
            "created_at": later(removed),
            "updated_at": now,
            "next_check_at": now if known.check and testable else None,
        }
        identifier = conn.execute(
            f"INSERT INTO credentials({','.join(values)}) VALUES({','.join('?' for _ in values)})",
            list(values.values()),
        ).lastrowid
        self.store._save_secret(conn, identifier, value, None)
        self._save_login(conn, identifier, found, owner, source)
        return identifier, True

    @staticmethod
    def _held(conn, identifier: int) -> bool:
        """Whether a file on this computer has the key now."""
        return bool(
            conn.execute(
                "SELECT 1 FROM sightings WHERE credential_id=? AND gone_at IS NULL", (identifier,)
            ).fetchone()
        )

    @staticmethod
    def _stay_home(conn, identifier: int) -> None:
        """Never send a key anywhere from now on, and forget what sending it once told."""
        conn.execute(
            "UPDATE credentials SET testable=0,status='ACTIVE',status_reason=?,checked_at=NULL,"
            "balance_json=NULL,account_json=NULL,next_check_at=NULL,updated_at=? "
            "WHERE id=? AND status_reason IS NOT ?",
            (OWN_ADDRESS, utc_now(), identifier, OWN_ADDRESS),
        )

    def keep_home(self, identifier: int) -> None:
        """A key that was typed beside an address of its own is never sent anywhere."""
        with self.store.connection() as conn:
            self._stay_home(conn, identifier)

    def _come_home(self, identifier: int, file: str) -> None:
        """A key that no file gives an address of its own any more is checked again."""
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT * FROM credentials WHERE id=? AND status_reason=? AND deleted_at IS NULL",
                (identifier, OWN_ADDRESS),
            ).fetchone()
            if not row:
                return
            others = conn.execute(
                "SELECT DISTINCT file FROM sightings WHERE credential_id=? AND file!=? "
                "AND gone_at IS NULL AND commented=0",
                (identifier, file),
            ).fetchall()
        value = self.reveal(identifier)
        for other in others:
            scan = self.read(Path(other["file"]))
            if scan.problem or any(f.own_address and f.value.reveal() == value for f in scan.found):
                return
        known, match = service(row["provider_id"]), Match(row["provider_id"], row["kind"], False)
        testable = (
            row["kind"] != "id"
            and (known.check is None or known.check.fits(value))
            and not not_an_api_key(row["variable"] or "", match)
        )
        with self.store.connection() as conn:
            conn.execute(
                "UPDATE credentials SET testable=?,status_reason=NULL,next_check_at=?,updated_at=? "
                "WHERE id=?",
                (
                    int(testable),
                    utc_now() if known.check and testable else None,
                    utc_now(),
                    identifier,
                ),
            )

    def _save_login(self, conn, identifier: int, found: Found, owner, source: str) -> None:
        """Keep the account's password beside its key, when a comment told both."""
        if not found.login or not found.email:
            return
        row = conn.execute("SELECT login_id FROM credentials WHERE id=?", (identifier,)).fetchone()
        if row["login_id"]:
            return
        login = self._login(service(found.match.service).name, found.login, found.email)
        login_id, _ = self._save_found(conn, login, owner, source=source)
        conn.execute("UPDATE credentials SET login_id=? WHERE id=?", (login_id, identifier))

    def _link_login(self, conn, identifier: int) -> None:
        """Show a login beside the keys of its account: the same service and the same email."""
        login = conn.execute("SELECT * FROM credentials WHERE id=?", (identifier,)).fetchone()
        known, email = services_at(login["site"], login["label"]), (login["email"] or "").lower()
        for row in conn.execute(
            "SELECT id,provider_id,email,account_json FROM credentials WHERE login_id IS NULL "
            "AND deleted_at IS NULL AND kind NOT IN ('password','id')"
        ).fetchall():
            account = row["email"] or json.loads(row["account_json"] or "{}").get("email") or ""
            if email and account.lower() == email and row["provider_id"] in known:
                conn.execute(
                    "UPDATE credentials SET login_id=? WHERE id=?", (identifier, row["id"])
                )

    @staticmethod
    def _login(name: str, password: Secret, username: str | None) -> Found:
        match = Match("password", "password", False)
        variable = re.sub(r"\W+", "_", name).upper() + "_PASSWORD"
        email = username if username and EMAIL.fullmatch(username) else None
        label = f"{name} login"[:100]
        return Found(variable, password, match, 1, False, label, username, email=email)

    # --- Kept .env files ----------------------------------------------------------------------

    def _keep_plain(self, file: Path, root: Path, scan: FileScan) -> None:
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT * FROM project_profiles WHERE path=? AND deleted_at IS NULL", (str(root),)
            ).fetchone()
            if row:
                self._keep_file(conn, dict(row), file, scan.text.reveal())

    def _keep_file(self, conn, project: dict[str, Any], file: Path, text: str) -> None:
        """Remember what a .env file says, encrypted, with its last few versions."""
        lines = text.splitlines(keepends=True)
        if project["connected_at"]:
            # The real lines, so the copy also works where QuotaMesh does not run.
            edits = self.connected_edits(project["id"]).get(str(file), {}).values()
            names = set().union(*map(envwrite.names, edits))
            for row in edits:
                lines, _ = envwrite.undo(lines, row, names - envwrite.names(row))
        text = "".join(lines)
        if TOKEN_PREFIX in text:
            return
        inside = os.path.relpath(file, project["path"]).replace("\\", "/")
        digest = self.store.vault.digest(text)
        now = conn.execute(
            "SELECT digest FROM env_files WHERE project_id=? AND file=? AND current=1 "
            "AND device_id IS NULL",
            (project["id"], inside),
        ).fetchone()
        if now and now["digest"] == digest:
            return
        conn.execute(
            "UPDATE env_files SET current=0 WHERE project_id=? AND file=? AND device_id IS NULL",
            (project["id"], inside),
        )
        conn.execute(
            "INSERT INTO env_files(project_id,project,remote,file,content,digest,saved_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                project["id"],
                project["name"],
                project["remote"],
                inside,
                self.store.vault.seal(text, f"envfile:{digest}"),
                digest,
                utc_now(),
            ),
        )
        conn.execute(
            "DELETE FROM env_files WHERE project_id=? AND file=? AND device_id IS NULL "
            "AND id NOT IN (SELECT id FROM env_files WHERE project_id=? AND file=? "
            "AND device_id IS NULL ORDER BY id DESC LIMIT ?)",
            (project["id"], inside, project["id"], inside, KEPT_VERSIONS),
        )

    def kept_file(self, identifier: int) -> dict[str, Any]:
        """One kept file with its text. The text holds secrets, so it counts as Reveal."""
        with self.store.connection() as conn:
            row = conn.execute("SELECT * FROM env_files WHERE id=?", (identifier,)).fetchone()
        if not row:
            raise NotFound("That file is not kept any more.")
        text = self.store.vault.open(row["content"], f"envfile:{row['digest']}")
        return dict(row) | {"content": text}

    def file_versions(self, identifier: int) -> list[dict[str, Any]]:
        """Earlier versions of the same file, newest first."""
        file = self.kept_file(identifier)
        with self.store.connection() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    # A project here may have had another name at the time.
                    "SELECT id,saved_at,current FROM env_files WHERE file=? AND project_id IS ? "
                    "AND device_id IS ? AND origin IS ? AND (project=? OR project_id IS NOT NULL) "
                    "ORDER BY id DESC",
                    [file[n] for n in ("file", "project_id", "device_id", "origin", "project")],
                )
            ]

    def place_for(self, file: dict[str, Any], folder: str | None = None) -> Path:
        """Where a kept file belongs on this computer: in its project, or in a chosen folder."""
        if folder:
            root = Path(folder.strip().strip('"')).expanduser()
        else:
            local = self._local_project(file)
            if local is None:
                raise LibraryError("Choose the project's folder on this computer.")
            root = Path(local["path"])
        if not root.is_absolute() or not root.is_dir():
            raise LibraryError("That folder does not exist.")
        root = root.resolve()
        target = (root / file["file"]).resolve()
        if not target.is_relative_to(root) or file_kind(target.name, target.parent.name) != "env":
            raise LibraryError("This file cannot be put there.")
        return target

    def _local_project(self, file: dict[str, Any]) -> dict[str, Any] | None:
        """The same project on this computer: by its Git address, or else by its name.

        Many folders are called ``web``, so a name counts only together with a key or a file that
        both have, and only when one project fits.
        """
        with self.store.connection() as conn:
            rows = [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM project_profiles WHERE deleted_at IS NULL AND path IS NOT NULL"
                )
            ]
        if file["project_id"]:
            return next((r for r in rows if r["id"] == file["project_id"]), None)
        if file["remote"]:
            same = [r for r in rows if r["remote"] == file["remote"]]
            return next((r for r in same if os.path.isdir(r["path"])), None)
        same = [r for r in rows if r["name"].lower() == file["project"].lower()]
        same = [r for r in same if os.path.isdir(r["path"]) and self._shares(r["id"], file)]
        return same[0] if len(same) == 1 else None

    def _shares(self, project: int, file: dict[str, Any]) -> bool:
        """Whether a project here and one on another device have a key or a file in common."""
        there = [file[name] for name in ("device_id", "project", "remote", "origin")]
        same = "x.device_id=? AND x.project=? AND x.remote IS ? AND x.origin IS ?"
        with self.store.connection() as conn:
            return any(
                conn.execute(query + same, [project, *there]).fetchone()
                for query in (
                    (
                        "SELECT 1 FROM sightings s JOIN remote_places x "
                        "ON x.credential_id=s.credential_id WHERE s.project_id=? AND "
                    ),
                    (
                        "SELECT 1 FROM env_files e JOIN env_files x ON x.digest=e.digest "
                        "WHERE e.project_id=? AND "
                    ),
                )
            )

    def put_back(self, identifier: int, folder: str | None = None) -> tuple[str, bool]:
        """Create a kept file where it is missing. An existing file is never touched.

        The copy has the project's own lines, so Connect ends for this file. The second value
        says whether that was the project's last connected file.
        """
        file = self.kept_file(identifier)
        target = self.place_for(file, folder)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise LibraryError(
                f"{target.name} already exists there, so it was left as it is."
            ) from None
        except OSError:
            raise LibraryError("The file could not be created there.") from None
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(file["content"].encode("utf-8"))
        ended = self._connection_ended(str(target))
        root = Path(folder).resolve() if folder else Path(self._local_project(file)["path"])
        self.record_file(target, root, read_file(target), quiet=True)
        return str(target), ended

    def connected_edits(self, project: int) -> dict[str, dict[int, list[envwrite.Edit]]]:
        """What Connect changed in every file, newest first: file -> {row: edits}."""
        found: dict[str, dict[int, list[envwrite.Edit]]] = defaultdict(dict)
        with self.store.connection() as conn:
            for row in conn.execute(
                "SELECT * FROM connections WHERE project_id=? ORDER BY id DESC", (project,)
            ):
                edits = json.loads(self.store.vault.open(row["edits"], f"connection:{project}"))
                found[row["file"]][row["id"]] = [envwrite.Edit(**edit) for edit in edits]
        return found

    def _connection_ended(self, file: str) -> bool:
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT project_id FROM connections WHERE file=?", (file,)
            ).fetchone()
            if row is None:
                return False
            project = row["project_id"]
            conn.execute("DELETE FROM connections WHERE file=?", (file,))
            if conn.execute("SELECT 1 FROM connections WHERE project_id=?", (project,)).fetchone():
                return False
            conn.execute("UPDATE project_profiles SET connected_at=NULL WHERE id=?", (project,))
        self.event("disconnected", project_id=project)
        return True

    # --- Projects ---------------------------------------------------------------------------

    def _project(self, conn, root: Path) -> dict[str, Any]:
        path = str(root)
        row = conn.execute("SELECT * FROM project_profiles WHERE path=?", (path,)).fetchone()
        if row:
            if row["deleted_at"]:
                conn.execute("UPDATE project_profiles SET deleted_at=NULL WHERE id=?", (row["id"],))
            return dict(row)
        slug = self.free_slug(conn, root.name)
        owner = None if root == Path.home() else self.owner_for(root)
        # Id 1 belongs to the original "default" profile of earlier versions.
        conn.execute(
            "INSERT OR IGNORE INTO project_profiles(id,name,slug,max_attempts) "
            "VALUES(1,'Default','default',5)"
        )
        conn.execute(
            "INSERT INTO project_profiles(name,slug,path,owner,allow_paid,max_attempts) "
            "VALUES(?,?,?,?,1,5)",
            (
                COMPUTER if root == Path.home() else (clean(root.name) or path)[:100],
                slug,
                path,
                owner,
            ),
        )
        return dict(conn.execute("SELECT * FROM project_profiles WHERE path=?", (path,)).fetchone())

    def ensure_project(self, root: Path) -> dict[str, Any]:
        """The project of exactly this folder, listed now if it was not, also without any key."""
        remote = gitinfo.remote(root)
        with self.store.connection() as conn:
            self.store._begin_immediate(conn)
            project = self._project(conn, root)
            if remote and project["remote"] != remote:
                conn.execute(
                    "UPDATE project_profiles SET remote=? WHERE id=?", (remote, project["id"])
                )
        return self.project(project["id"])

    @staticmethod
    def free_slug(conn, name: str) -> str:
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:50] or "project"
        slug, number = base, 1
        while (
            slug == "default"
            or conn.execute("SELECT 1 FROM project_profiles WHERE slug=?", (slug,)).fetchone()
        ):
            number += 1
            slug = f"{base}-{number}"
        return slug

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
                conn.execute(
                    "UPDATE credentials SET owner=? WHERE deleted_at IS NULL AND owner IS ? "
                    "AND id IN (SELECT credential_id FROM sightings WHERE project_id=? "
                    "AND gone_at IS NULL)",
                    (values["owner"], project["owner"], identifier),
                )
                conn.execute(
                    "UPDATE credentials SET owner=? WHERE deleted_at IS NULL AND owner IS NULL "
                    "AND id IN (SELECT credential_id FROM sightings WHERE project_id=? "
                    "AND gone_at IS NULL)",
                    (values["owner"], identifier),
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
        if not scan.found and not scan.ids:
            raise LibraryError("No key was found in that text.")
        added, existing, logins = [], [], []
        with self.store.connection() as conn:
            self.store._begin_immediate(conn)
            for found in (*scan.found, *scan.ids):
                identifier, new = self._save_found(conn, found, clean(owner, 40), source="paste")
                (added if new else existing).append(identifier)
                logins += [identifier] if found.match.kind == "password" else []
            for identifier in logins:
                self._link_login(conn, identifier)
        self.announce(added)
        return {"added": added, "existing": existing, "left_out": scan.left_out}

    def announce(self, added: list[int]) -> None:
        """One line per new key, or a single one for many."""
        if len(added) > 5:
            self.event("imported", detail=f"{len(added)} entries added")
        else:
            for identifier in added:
                self.event("added", identifier)

    def add_secret(
        self,
        *,
        name: str,
        value: str,
        username: str | None,
        note: str | None,
        owner: str | None,
        site: str | None = None,
    ) -> int:
        """Save something typed in by hand, such as a website password or a team ID."""
        label = clean(name)
        if not label or not value.strip() or len(value) > MAX_VALUE:
            raise LibraryError("Enter a name and a value.")
        match, testable = recognize("API_KEY", value), True
        if not match or not match.certain:
            # Typed under the name of a variable, it is read as a scan reads that line.
            variable = re.fullmatch(r"[A-Z][A-Z0-9_]+", label)
            match = recognize(label, value) if variable else None
            match = match or identify(re.sub(r"\W+", "_", label), value)
            match = match or Match("password", "password", False)
            testable = not not_an_api_key(label, match)
        tags = tuple(tags_for("", value, match))
        user, place = clean(username, 200), website(site)
        found = Found(label, Secret(value), match, 1, False, label, user, tags=tags, site=place)
        found = replace(found, testable=testable)
        if found.username and EMAIL.fullmatch(found.username):
            found = replace(found, email=found.username)
        with self.store.connection() as conn:
            self.store._begin_immediate(conn)
            identifier, new = self._save_found(conn, found, clean(owner, 40), source="manual")
            if not new:
                raise LibraryError("This value is already saved.")
            conn.execute("UPDATE credentials SET note=? WHERE id=?", (clean(note, 500), identifier))
            self._event(conn, "added", identifier)
        return identifier

    def add_successor(self, old_id: int, value: str, username: str | None = None) -> int:
        """Save the new key that takes over from an old one, with what is known about that one."""
        old = self.key(old_id)
        value = value.strip().strip("\"'")
        if old["variable"]:
            value = value.removeprefix(old["variable"] + "=").strip("\"'")
        if not value or value.startswith(TOKEN_PREFIX) or len(value) > MAX_VALUE:
            raise LibraryError("Paste the new key here.")
        if value == self.reveal(old_id):
            raise LibraryError("This is the old key. Paste the new one.")
        found = recognize(old["variable"] or "", value)
        if found and found.certain and found.service != old["provider_id"]:
            raise LibraryError(f"This looks like a key of {service(found.service).name}.")
        entry = Found(
            old["variable"] or "in code",
            Secret(value),
            Match(old["provider_id"], old["kind"], False),
            1,
            False,
            old["label"],
            clean(username, 200) or old["username"],
            email=old["email"],
            site=old["site"],
            tags=tuple(json.loads(old["tags"])),
            testable=bool(old["testable"]),
            own_address=old["status_reason"] == OWN_ADDRESS,
        )
        with self.store.connection() as conn:
            identifier, new = self._save_found(conn, entry, old["owner"], source="manual")
            if new:
                kept = ("sign_in", "login_id", "plan_type", "base_url", "note")
                conn.execute(
                    f"UPDATE credentials SET {','.join(k + '=?' for k in kept)} WHERE id=?",
                    [*(old[k] for k in kept), identifier],
                )
            row = conn.execute("SELECT * FROM credentials WHERE id=?", (identifier,)).fetchone()
        if row["provider_id"] != old["provider_id"] or row["owner"] != old["owner"]:
            raise LibraryError("This key is saved already, for another service or another owner.")
        return identifier

    def retire(self, old_id: int, new_id: int) -> bool:
        """The new key takes over. True when no file here uses the old one any more."""
        old, new, now = self.key(old_id), self.key(new_id), utc_now()
        values = {"replaced_at": now, "renew_at": None}
        # Somebody may go back to an earlier key, which then is in use again.
        fresh = {"replaced_at": None} if new["replaced_at"] else {}
        if new["label"].startswith(old["label"] + " ("):
            # "Stripe" stays the name of the key that is in use.
            values["label"], fresh["label"] = f"{old['label'][:90]} (old)", old["label"]
        with self.store.connection() as conn:
            for key, changes in ((old, values), (new, fresh)):
                if not changes:
                    continue
                changes["edited_at"] = later(key["edited_at"], key["created_at"])
                changes["updated_at"] = now
                if key is old and old["next_check_at"]:
                    changes["next_check_at"] = now
                conn.execute(
                    "UPDATE credentials SET " + ",".join(k + "=?" for k in changes) + " WHERE id=?",
                    [*changes.values(), key["id"]],
                )
            return not conn.execute(
                "SELECT 1 FROM sightings WHERE credential_id=? AND gone_at IS NULL AND commented=0",
                (old_id,),
            ).fetchone()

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
        if "email" in changes:
            values["email"] = clean(changes["email"], 200)
        if "site" in changes:
            values["site"] = website(changes["site"])
            if changes["site"] and not values["site"]:
                raise LibraryError("Enter the website's address, such as example.com.")
        if "tags" in changes:
            values["tags"] = json.dumps(clean_tags(changes["tags"] or []))
        if "expires" in changes:
            ends = end_date(changes["expires"])
            values |= {"expires_at": ends, "expires_source": ends and "entered"}
        if "sign_in" in changes:
            values["sign_in"] = clean(changes["sign_in"], 60)
        if "renew" in changes:
            values["renew_at"] = end_date(changes["renew"])
        if "credit_ends" in changes:
            values["credit_ends_at"] = end_date(changes["credit_ends"])
        if "replaced" in changes:
            values["replaced_at"] = utc_now() if changes["replaced"] else None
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
                "kind": "id" if key["kind"] == "id" else chosen.category,
                "base_url": legacy.base_url if legacy else "",
                "plan_type": "FREE" if chosen.free_tier else suggested_plan(chosen.id),
                "status": "ACTIVE",
                "status_reason": None,
                "checked_at": None,
                "balance_json": None,
            }
            value = self.reveal(identifier)
            fits = chosen.check is None or chosen.check.fits(value)
            values["testable"] = int(fits and key["kind"] != "id")
            if key["status_reason"] == OWN_ADDRESS:  # whatever it is called, it stays at home
                values |= {"status_reason": OWN_ADDRESS, "testable": 0}
            values["next_check_at"] = utc_now() if chosen.check and values["testable"] else None
            if "label" not in values and key["provider_id"] == "unknown":
                values["label"] = f"{chosen.name} · {key['label']}"[:100]
        if "password" in changes:
            values["login_id"] = self._set_password(key, changes["password"], values.get("email"))
        if "value" in changes:
            values |= self._new_value(key, changes["value"])
        if not values:
            return
        values["updated_at"] = utc_now()
        values["edited_at"] = later(key["edited_at"], key["created_at"])
        with self.store.connection() as conn:
            self.store._begin_immediate(conn)
            conn.execute(
                "UPDATE credentials SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
                [*values.values(), identifier],
            )
            if {"username", "service", "site"} & changes.keys():
                self._refresh_identity(conn, identifier)

    def _refresh_identity(self, conn, identifier: int) -> None:
        """A login is its user name and password together, and an ID belongs to its service."""
        row = conn.execute("SELECT * FROM credentials WHERE id=?", (identifier,)).fetchone()
        value = self.reveal(identifier)
        same = identity(row["kind"], row["provider_id"], row["username"], value, row["site"])
        digest = self.store.vault.digest(same)
        if conn.execute(
            "SELECT 1 FROM credentials WHERE digest=? AND id!=? AND deleted_at IS NULL",
            (digest, identifier),
        ).fetchone():
            raise LibraryError("This is already saved as another entry.")
        conn.execute("UPDATE credentials SET digest=? WHERE id=?", (digest, identifier))

    def _new_value(self, key: dict[str, Any], value: str | None) -> dict[str, Any]:
        """Change a value typed in by hand. One that a file holds is changed in that file."""
        if not value or not value.strip() or len(value) > MAX_VALUE:
            raise LibraryError("Enter a value.")
        with self.store.connection() as conn:
            if conn.execute(
                "SELECT 1 FROM sightings WHERE credential_id=? AND gone_at IS NULL", (key["id"],)
            ).fetchone():
                raise LibraryError("Change it in the project's file. QuotaMesh notices by itself.")
            plain = self.store.vault.digest(value)
            same = identity(key["kind"], key["provider_id"], key["username"], value, key["site"])
            digest = self.store.vault.digest(same)
            if conn.execute(
                "SELECT 1 FROM credentials WHERE digest=? AND id!=? AND deleted_at IS NULL",
                (digest, key["id"]),
            ).fetchone():
                raise LibraryError("This value is already saved.")
            self.store._save_secret(conn, key["id"], value, None)
        known, ends = service(key["provider_id"]), expiry_of(value)
        testable = bool(key["testable"]) and (known.check is None or known.check.fits(value))
        return {
            "digest": digest,
            "fingerprint": plain[:12],
            "arrived_at": utc_now(),
            "hint": mask(value, key["kind"]),
            "status": "ACTIVE",
            "status_reason": OWN_ADDRESS if key["status_reason"] == OWN_ADDRESS else None,
            "checked_at": None,
            "balance_json": None,
            "account_json": None,
            "expires_at": ends,
            "expires_source": ends and "value",
            "next_check_at": utc_now() if known.check and testable else None,
        }

    def _set_password(self, key: dict[str, Any], password: str | None, email: str | None):
        """Save the password of the account a key belongs to, as an entry of its own."""
        if not password:
            return None
        if len(password) > MAX_VALUE:
            raise LibraryError("That password is too long.")
        email = email or key["email"] or (json.loads(key["account_json"] or "{}")).get("email")
        login = self._login(service(key["provider_id"]).name, Secret(password), email)
        with self.store.connection() as conn:
            identifier, _ = self._save_found(conn, login, key["owner"], source="manual")
        return identifier

    def update_keys(self, identifiers: list[int], changes: dict[str, Any]) -> None:
        """The same change for several keys. ``add_tags`` and ``remove_tags`` keep other tags."""
        add, remove = changes.pop("add_tags", []), changes.pop("remove_tags", [])
        gone = {tag.lower() for tag in clean_tags(remove)}
        with self.store.connection() as conn:
            self.store._begin_immediate(conn)
            for identifier in identifiers:
                tags = {}
                if add or remove:
                    now = json.loads(self.key(identifier)["tags"])
                    tags = {"tags": [t for t in now if t.lower() not in gone] + add}
                self.update_key(identifier, changes | tags)

    def as_env(self, identifiers: list[int]) -> str:
        """Saved keys as lines for a ``.env`` file, each under the name it already has."""
        lines, used = [], set()
        with self.store.connection():
            for identifier in identifiers:
                key, value = self.key(identifier), self.reveal(identifier)
                known, name = service(key["provider_id"]), key["variable"]
                if not name:
                    name = "_".join(known.names[0]) if known.names else key["label"]
                    name += "_API_KEY" if known.names and key["kind"] != "id" else ""
                    name = re.sub(r"\W+", "_", name).strip("_").upper() or "KEY"
                base, number = name, 1
                while name in used:
                    number += 1
                    name = f"{base}_{number}"
                pairs = [(name, value)]
                if known.username and key["username"] and known.username not in used:
                    pairs.insert(0, (known.username, key["username"]))
                for variable, text in pairs:
                    used.add(variable)
                    lines.append(f"{variable}={quoted(text)}")
        return "\n".join(lines) + "\n"

    def remove_key(self, identifier: int, at: str | None = None) -> None:
        """Forget a key. Its fingerprint stays, so the next scan does not bring it back.

        ``at`` is when another device forgot it.
        """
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
        self.store.delete_credential(identifier, at)
        with self.store.connection() as conn:
            conn.execute("DELETE FROM sightings WHERE credential_id=?", (identifier,))
            conn.execute("DELETE FROM remote_places WHERE credential_id=?", (identifier,))
            conn.execute("UPDATE credentials SET login_id=NULL WHERE login_id=?", (identifier,))

    def reveal(self, identifier: int) -> str:
        value = self.store.reveal(identifier)
        if value is None:
            raise NotFound("Key not found")
        return value

    # --- Checks -------------------------------------------------------------------------------

    def checks_on(self) -> bool:
        return self.store.setting("checks_enabled", "1") == "1"

    def due_checks(self, now: datetime | None = None) -> list[int]:
        """Keys whose next check has come, oldest first."""
        now = now or datetime.now(UTC)
        with self.store.connection() as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT id FROM credentials WHERE deleted_at IS NULL AND enabled=1 "
                    "AND testable=1 AND next_check_at IS NOT NULL AND next_check_at<=? ORDER BY next_check_at",
                    (now.isoformat(),),
                )
            ]

    def checkable(self) -> list[int]:
        """Every key that is turned on and that its service's check can judge."""
        known = [s.id for s in services().values() if s.check]
        with self.store.connection() as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT id FROM credentials WHERE deleted_at IS NULL AND enabled=1 "
                    f"AND testable=1 AND provider_id IN ({','.join('?' * len(known))})",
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
        if known.check is None or not key["testable"] or elsewhere or not secret:
            with self.store.connection() as conn:
                conn.execute("UPDATE credentials SET next_check_at=NULL WHERE id=?", (identifier,))
            return None
        # The paid one-token request is for new and empty keys, or a click on Check. The daily
        # look at a working key is free.
        generate = self.store.setting("paid_checks", "1") == "1" and (
            manual or not key["checked_at"] or key["status"] != "ACTIVE"
        )
        return known, secret, key["username"], generate, key["digest"]

    def just_paid(self, identifier: int) -> None:
        """The person added credit. Services need a while to notice, so look often for an hour."""
        self.key(identifier)
        with self.store.connection() as conn:
            conn.execute(
                "UPDATE credentials SET paid_at=?,next_check_at=? WHERE id=?",
                (utc_now(), utc_now(), identifier),
            )

    def record_check(self, identifier: int, revision: str, result) -> None:
        now = datetime.now(UTC)
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT paid_at FROM credentials WHERE id=? AND digest=?", (identifier, revision)
            ).fetchone()
            again = result.next_check(now)
            paid = row and row["paid_at"] and datetime.fromisoformat(row["paid_at"])
            if paid and now - paid < PAID_FOR and result.state != "working":
                again = (now + PAID_AGAIN).isoformat()
            conn.execute(
                "UPDATE credentials SET next_check_at=? WHERE id=? AND digest=?",
                (again, identifier, revision),
            )
            if result.state == "unknown":
                return
            values = {"checked_at": now.isoformat()}
            if result.balance:
                values["balance_json"] = json.dumps(result.balance)
            if result.account:
                values["account_json"] = json.dumps(
                    {**result.account, "at": now.isoformat()}, ensure_ascii=False
                )
            if result.expires:
                values |= {"expires_at": result.expires, "expires_source": "service"}
            conn.execute(
                "UPDATE credentials SET "
                + ",".join(k + "=?" for k in values)
                + " WHERE id=? AND digest=?",
                [*values.values(), identifier, revision],
            )
        if result.state != "limited":  # A listing limit says nothing about using the key.
            self.set_state(identifier, revision, result.state, result.reason)

    def set_state(self, identifier: int, revision: str, state: str, reason: str | None) -> bool:
        """Record working, no_credit, rejected or blocked. True when that is news."""
        status = {"working": "ACTIVE", "rejected": "INVALID"}.get(state, "UNUSABLE")
        with self.store.connection() as conn:
            self.store._begin_immediate(conn)
            row = conn.execute(
                "SELECT status,status_reason,checked_at,last_used_at,paid_at,replaced_at "
                "FROM credentials WHERE id=? AND digest=? AND deleted_at IS NULL",
                (identifier, revision),
            ).fetchone()
            if not row or row["status_reason"] == OWN_ADDRESS:
                return False  # also a check that was still running when the file changed
            if row["status"] == status and row["status_reason"] == reason:
                return False
            conn.execute(
                "UPDATE credentials SET status=?,status_reason=?,updated_at=? WHERE id=?",
                (status, reason, utc_now(), identifier),
            )
            event = {"no_credit": "empty", "rejected": "rejected", "blocked": "blocked"}.get(state)
            if state == "working":
                event = "recharged" if row["status"] == "UNUSABLE" else "working"
                if row["paid_at"]:
                    event = "paid"
                    conn.execute("UPDATE credentials SET paid_at=NULL WHERE id=?", (identifier,))
            elif state == "rejected" and row["replaced_at"]:
                event = "retired"  # just what the person wanted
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
                    WHERE c.deleted_at IS NULL AND c.enabled=1 AND c.testable=1 AND c.replaced_at IS NULL
                    AND c.provider_id=? AND c.owner=? AND (c.expires_at IS NULL OR c.expires_at>?)
                    ORDER BY EXISTS(SELECT 1 FROM sightings g WHERE g.credential_id=c.id
                    AND g.project_id=? AND g.gone_at IS NULL AND g.commented=0) DESC,
                    c.priority,c.id""",
                    (service_id, project["owner"], now.isoformat(), project["id"]),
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

    def note_endings(self, now: datetime | None = None) -> None:
        """Say once that a key in use ends within a week, and once that it has ended."""
        now = now or datetime.now(UTC)
        with self.store.connection() as conn:
            for row in conn.execute(
                "SELECT id,expires_at FROM credentials c WHERE deleted_at IS NULL AND enabled=1 "
                "AND expires_at IS NOT NULL AND EXISTS(SELECT 1 FROM sightings s "
                "WHERE s.credential_id=c.id AND s.gone_at IS NULL AND s.commented=0)"
            ).fetchall():
                ends = datetime.fromisoformat(row["expires_at"])
                if ends > now + timedelta(days=7):
                    continue
                kind = "expired" if ends <= now else "ending"
                if not conn.execute(
                    "SELECT 1 FROM events WHERE kind=? AND credential_id=? AND detail=?",
                    (kind, row["id"], row["expires_at"]),
                ).fetchone():
                    self._event(conn, kind, row["id"], detail=row["expires_at"])

    def news(self, after: int | None) -> tuple[int, str | None]:
        """What a person should hear about since event ``after``, as one short text."""
        kinds = NEWS | GOOD_NEWS
        with self.store.connection() as conn:
            last = conn.execute("SELECT coalesce(max(id),0) FROM events").fetchone()[0]
            rows = conn.execute(
                "SELECT e.kind,coalesce(c.label,p.name) AS label,c.id AS key FROM events e "
                "LEFT JOIN credentials c ON c.id=e.credential_id "
                "LEFT JOIN project_profiles p ON p.id=e.project_id "
                f"WHERE e.id>? AND e.id<=? AND e.kind IN ({','.join('?' * len(kinds))}) "
                "AND c.deleted_at IS NULL AND p.deleted_at IS NULL ORDER BY e.id",
                (last if after is None else after, last, *kinds),
            ).fetchall()
        found = {row["label"]: row["kind"] for row in rows}
        if len(found) == 1:
            label, kind = next(iter(found.items()))
            return last, f"{label} {kinds[kind]}."
        bad = [label for label, kind in found.items() if kind in NEWS]
        names = ", ".join(bad[:3] or list(found)[:3]) + (" and more" if len(bad) > 3 else "")
        if not bad:
            return last, f"{names}: credit again." if found else None
        what = "keys need" if all(row["key"] for row in rows) else "things need"
        return last, f"{len(bad)} {what} attention: {names}." if len(bad) > 1 else (
            f"{names} {kinds[found[names]]}."
        )

    # --- What the person said about a notice or a key ---------------------------------------------

    def wave_off(self, subject: str, off: bool = True) -> None:
        """Do not show a notice again. A subject names its cause, so a new cause shows again."""
        with self.store.connection() as conn:
            conn.execute("DELETE FROM waved_off WHERE subject=?", (subject,))
            if off:
                conn.execute("INSERT INTO waved_off VALUES(?,?)", (subject, utc_now()))

    def waved_off(self) -> list[str]:
        with self.store.connection() as conn:
            return [r[0] for r in conn.execute("SELECT subject FROM waved_off ORDER BY subject")]

    def show_all_again(self) -> None:
        with self.store.connection() as conn:
            conn.execute("DELETE FROM waved_off")

    def remember_given(self, identifiers: list[int], person: str | None) -> None:
        """Whom keys were shared with, so they can be changed when that person leaves."""
        if person := clean(person):
            with self.store.connection() as conn:
                conn.executemany(
                    "INSERT OR REPLACE INTO given VALUES(?,?,?)",
                    [(identifier, person, utc_now()) for identifier in identifiers],
                )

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
                        "file": self.short_name(r["file"], r["root"]),
                        "line": r["line"],
                        "name": r["name"],
                        "commented": bool(r["commented"]),
                        "gone": bool(r["gone_at"]),
                        "browser": in_browser(r["name"]),
                        "code": is_code(os.path.basename(r["file"])),
                        # Connect rewrites .env files only.
                        "env": file_kind(*os.path.split(r["file"])[::-1]) == "env",
                        "tracked": bool(r["tracked"]) and not r["gone_at"],
                        "connected": bool(r["linked"]) and not r["gone_at"],
                    }
                )
            elsewhere = defaultdict(list)
            for r in conn.execute(
                "SELECT r.*,d.name AS device FROM remote_places r JOIN devices d "
                "ON d.id=r.device_id ORDER BY d.name,r.project,r.file,r.line"
            ):
                elsewhere[r["credential_id"]].append(
                    {k: r[k] for k in ("device", "device_id", "file", "line", "name")}
                    | {"project": there(r["project"]), "commented": bool(r["commented"])}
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
            given = defaultdict(list)
            for r in conn.execute("SELECT * FROM given ORDER BY created_at"):
                given[r["credential_id"]].append({"person": r["person"], "at": r["created_at"]})
        labels = {row["id"]: row["label"] for row in rows}
        shared = Counter(row["fingerprint"] for row in rows if row["kind"] == "password")
        views = [
            self._key_view(
                row, places[row["id"]], limits[quota_key(row)], usage.get(row["id"]), now
            )
            | {
                "elsewhere": elsewhere[row["id"]],
                "login": row["login_id"] in labels
                and {"id": row["login_id"], "label": labels[row["login_id"]]}
                or None,
                "reused": shared[row["fingerprint"]] - 1 if row["kind"] == "password" else 0,
                "given": given[row["id"]],
            }
            for row in rows
        ]
        self._name_organizations(views)
        return views

    @staticmethod
    def _name_organizations(keys: list[dict[str, Any]]) -> None:
        """An email typed at one key holds for every key of the same organisation."""

        def organization(key):
            return (
                key["account"]
                and key["account"].get("id")
                and (key["service"], key["account"]["id"])
            )

        emails = {organization(key): key["email"] for key in keys if key["email"]}
        for key in keys:
            if (known := organization(key)) and not key["email"] and known in emails:
                key["account"]["email"] = emails[known]

    @staticmethod
    def _key_view(row, places, limits, usage, now) -> dict[str, Any]:
        known = service(row["provider_id"])
        ends = row["expires_at"]
        balance = json.loads(row["balance_json"]) if row["balance_json"] else None
        until = max((limit["until"] for limit in limits), default=None)
        if not row["enabled"]:
            state = "off"
        elif ends and datetime.fromisoformat(ends) <= now:
            state = "expired"
        elif row["status_reason"] == OWN_ADDRESS:
            state = "stored"
        elif row["status"] == "INVALID":
            state = "rejected"
        elif row["status"] == "UNUSABLE":
            state = "blocked" if row["status_reason"] in BLOCKED else "no_credit"
        elif limits:
            state = "limited"
        elif row["checked_at"] or row["last_used_at"]:
            state = "working"
        elif (
            row["kind"] in {"password", "app", "database", "id"}
            or known.id in {"private_key", "wallet"}
            or not row["testable"]
        ):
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
            "variable": row["variable"],
            "username": row["username"],
            "email": row["email"],
            "site": row["site"],
            "account": json.loads(row["account_json"]) if row["account_json"] else None,
            "tags": json.loads(row["tags"]),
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
            "checkable": known.check is not None and bool(row["testable"]),
            "own_address": row["status_reason"] == OWN_ADDRESS,
            "expires_at": ends,
            "expires_source": row["expires_source"],
            "credit_ends_at": row["credit_ends_at"],
            "renew_at": row["renew_at"],
            "replaced_at": row["replaced_at"],
            "paid_at": row["paid_at"],
            "sign_in": row["sign_in"],
            "checked_at": row["checked_at"],
            "next_check_at": row["next_check_at"],
            "last_used_at": row["last_used_at"],
            "created_at": row["created_at"],
            "credit": credit,
            "usage": usage and {k: v for k, v in usage.items() if k != "credential_id"},
            "manage_url": known.manage_url,
            "billing_url": known.billing_url,
            "limits_url": known.limits_url,
            "credit_days": known.credit_days,
            "notice": notice_for(known.id, row["hint"]),
            "places": places,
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
            files = defaultdict(list)
            for r in conn.execute(
                "SELECT id,project_id,file,saved_at,(SELECT count(*) FROM env_files o WHERE "
                "o.project_id=e.project_id AND o.file=e.file AND o.device_id IS NULL) AS versions "
                "FROM env_files e WHERE device_id IS NULL AND current=1 ORDER BY file"
            ):
                files[r["project_id"]].append(dict(r))
            in_use = {
                (r["profile_id"], r["provider_id"]): r["credential_id"]
                for r in conn.execute(
                    "SELECT profile_id,provider_id,credential_id,max(id) FROM attempts "
                    "WHERE outcome='OK' GROUP BY profile_id,provider_id"
                )
            }
        by_project, ids = defaultdict(dict), defaultdict(list)
        for key in keys:
            for place in key["places"]:
                if place["gone"]:
                    continue
                if key["kind"] == "id":
                    if key["id"] not in ids[place["project_id"]]:
                        ids[place["project_id"]].append(key["id"])
                else:
                    by_project[place["project_id"]].setdefault(key["id"], []).append(place)
            ending = defaultdict(list)
            for notice in (n for n in notices() if n.models and n.ends):
                for r in conn.execute(
                    "SELECT DISTINCT profile_id,model FROM usage_rollups WHERE day>? "
                    f"AND provider_id=? AND model IN ({','.join('?' * len(notice.models))})",
                    (month, notice.service, *notice.models),
                ):
                    ending[r["profile_id"]].append(
                        {"model": r["model"], "ends": notice.ends, "source": notice.source}
                    )
        home = os.path.normcase(Path.home())
        # What the shell or Windows sets for every program: name -> (key, file).
        shell = {
            place["name"]: (key["id"], place["file"])
            for key in keys
            for place in key["places"]
            if place["project"] == COMPUTER
            and tools.for_every_program(place["file"])
            and not (place["gone"] or place["commented"])
        }
        return [
            {
                "id": row["id"],
                "name": row["name"],
                "slug": row["slug"],
                "path": row["path"],
                "owner": row["owner"],
                "exists": os.path.isdir(row["path"]),
                "gone": self._is_gone(row["path"]),
                "computer": os.path.normcase(row["path"]) == home,
                "remote": row["remote"],
                "git_email": row["git_email"],
                "ids": ids[row["id"]],
                "files": [
                    {
                        "id": f["id"],
                        "file": f["file"],
                        "saved_at": f["saved_at"],
                        "versions": f["versions"],
                        "missing": self._is_there(os.path.join(row["path"], f["file"])) is False,
                    }
                    for f in files[row["id"]]
                ],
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
                "keys": [
                    {"id": key_id, "places": places}
                    for key_id, places in by_project[row["id"]].items()
                ],
                "usage": usage.get(row["id"])
                and {k: v for k, v in usage[row["id"]].items() if k != "profile_id"},
                "checkup": self._checkup(row, by_project[row["id"]], keys, shell),
                "ending_models": ending[row["id"]],
            }
            for row in rows
            # A deleted project stays for as long as its .env files can be put back.
            if by_project[row["id"]] or ids[row["id"]] or row["connected_at"] or files[row["id"]]
        ]

    @staticmethod
    def _checkup(row, own: dict[int, list], keys, shell) -> dict[str, Any] | None:
        """What was noticed about a project's files, with what only its keys can tell."""
        if not row["checkup"]:
            return None
        found = json.loads(row["checkup"])
        by_id = {key["id"]: key for key in keys}
        found["overridden"] = [
            {"name": name, "file": None} for name in found["overridden"] if name not in shell
        ]
        modes = {mode(file) for file in found["files"]}
        found["mixed"] = []
        for identifier, places in own.items():
            for place in places:
                if place["commented"] or not place["env"]:
                    continue
                other = shell.get(place["name"])
                if other and other[0] != identifier:
                    found["overridden"].append({"name": place["name"], "file": other[1]})
                tags, when = by_id[identifier]["tags"], mode(place["file"])
                # `.env` alone may well be the file that runs in production.
                wrong = "Test" in tags and when == "production"
                wrong = wrong or "Live" in tags and when == "local" and "production" in modes
                if wrong:
                    found["mixed"].append(
                        {"key": identifier, "name": place["name"], "file": place["file"]}
                    )
        return {name: value for name, value in found.items() if name != "folders"}

    def waiting(self) -> list[dict[str, Any]]:
        """Project folders without a ``.env`` file yet, such as a fresh clone or a worktree."""
        with self.store.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM project_profiles p WHERE deleted_at IS NULL AND checkup IS NOT NULL "
                "AND connected_at IS NULL AND NOT EXISTS(SELECT 1 FROM sightings s "
                "WHERE s.project_id=p.id) AND NOT EXISTS(SELECT 1 FROM env_files e "
                "WHERE e.project_id=p.id) ORDER BY name COLLATE NOCASE"
            ).fetchall()
        result = []
        for row in rows:
            found = json.loads(row["checkup"])
            if found["files"] or not (found["source"] or found["missing"]):
                continue
            if os.path.isdir(row["path"]):
                result.append(
                    {"id": row["id"], "name": row["name"], "path": row["path"]}
                    | {"source": found["source"], "missing": found["missing"]}
                )
        return result

    def elsewhere(self) -> list[dict[str, Any]]:
        """Projects on the person's other devices, with the files that can be created here."""
        found: dict[tuple, dict[str, Any]] = {}
        with self.store.connection() as conn:
            devices = {r["id"]: r for r in conn.execute("SELECT id,name,synced_at FROM devices")}
            rows = [
                {"project_id": None, **dict(row)}
                for query in (
                    "SELECT * FROM remote_places ORDER BY project",
                    "SELECT * FROM env_files WHERE device_id IS NOT NULL ORDER BY project,file",
                )
                for row in conn.execute(query)
            ]
            mine = {
                (r["project_id"], r["file"]): r["digest"]
                for r in conn.execute(
                    "SELECT * FROM env_files WHERE device_id IS NULL AND current=1"
                )
            }
        for row in rows:
            place = (row["device_id"], row["project"], row["remote"], row["origin"])
            if place not in found:
                local = self._local_project(row)
                found[place] = {
                    "device": devices[row["device_id"]]["name"],
                    "left": not devices[row["device_id"]]["synced_at"],  # it shares no longer
                    "device_id": row["device_id"],
                    "project": there(row["project"]),
                    "remote": row["remote"],
                    "local": local and local["name"],
                    "local_id": local and local["id"],
                    "keys": [],
                    "files": [],
                    "path": local and local["path"],
                }
            project = found[place]
            if "credential_id" in row:
                if row["credential_id"] not in project["keys"]:
                    project["keys"].append(row["credential_id"])
                continue
            here = project["path"] and os.path.join(project["path"], row["file"])
            state = "missing"
            if here and os.path.exists(here):
                same = mine.get((project["local_id"], row["file"])) == row["digest"]
                state = "same" if same else "different"
            project["files"].append(
                {"id": row["id"], "file": row["file"], "saved_at": row["saved_at"], "state": state}
            )
        return [{k: v for k, v in p.items() if k != "path"} for p in found.values()]

    def project_at(self, folder: Path) -> dict[str, Any] | None:
        """The nearest known project at or above a folder. The home folder is none."""
        around = {folder, *folder.parents} - {Path.home(), Path.home().resolve()}
        with self.store.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM project_profiles WHERE path IS NOT NULL AND deleted_at IS NULL"
            ).fetchall()
        known = [dict(row) for row in rows if Path(row["path"]) in around]
        return max(known, key=lambda row: len(row["path"])) if known else None

    # --- Who pays, by folder ------------------------------------------------------------------

    def owner_rules(self) -> list[dict[str, str]]:
        """``[{"folder": ..., "owner": ...}]``: everything under a folder is paid by one owner."""
        try:
            saved = json.loads(self.store.setting(OWNER_RULES) or "[]")
        except ValueError:
            return []
        return [
            rule
            for rule in (saved if isinstance(saved, list) else [])
            if isinstance(rule, dict) and rule.get("folder") and rule.get("owner")
        ]

    def owner_for(self, path: Path | str, rules: list[dict[str, str]] | None = None) -> str | None:
        """Who pays for a folder. The rule with the longest folder wins."""
        rules = self.owner_rules() if rules is None else rules
        around = [rule for rule in rules if self._within(str(path), rule["folder"])]
        return max(around, key=lambda rule: len(rule["folder"]))["owner"] if around else None

    def set_owner_rule(self, folder: str, owner: str | None) -> int:
        """Remember who pays under a folder, or forget it with no owner.

        Returns how many projects that had no owner got one.
        """
        text = folder.strip().strip('"')
        path = Path(text).expanduser()
        if not text or not path.is_absolute():
            raise LibraryError("Paste the full path of the folder.")
        path, name = path.resolve(), clean(owner, 40)
        if name and not path.is_dir():
            raise LibraryError("That folder does not exist.")
        wanted = os.path.normcase(str(path))
        rules = [r for r in self.owner_rules() if os.path.normcase(r["folder"]) != wanted]
        if name:
            rules.append({"folder": str(path), "owner": name})
        rules.sort(key=lambda rule: rule["folder"])
        self.store.set_setting(OWNER_RULES, json.dumps(rules))
        return self.apply_owner_rules()

    def apply_owner_rules(self) -> int:
        """Give an owner to projects that have none. An owner somebody chose stays."""
        rules = self.owner_rules()
        if not rules:
            return 0
        with self.store.connection() as conn:
            rows = conn.execute(
                "SELECT id,path FROM project_profiles WHERE owner IS NULL AND deleted_at IS NULL "
                "AND path IS NOT NULL"
            ).fetchall()
        changed = 0
        for row in rows:
            owner = self.owner_for(row["path"], rules)
            if owner and Path(row["path"]) != Path.home():
                self.update_project(row["id"], {"owner": owner})
                changed += 1
        return changed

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
