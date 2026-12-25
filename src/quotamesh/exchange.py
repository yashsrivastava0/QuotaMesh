"""Saved keys as one package, and how a package joins what is already saved.

Three things use it: the shared folder between a person's devices, a one-time share with somebody
else, and the recovery file. A package holds plain values, so it only ever leaves encrypted.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from quotamesh.envfile import MAX_BYTES, MAX_VALUE, Secret
from quotamesh.library import Library, clean, clean_tags, end_date
from quotamesh.recognize import Match
from quotamesh.scan import Found, website
from quotamesh.services import service
from quotamesh.store import OWN_ADDRESS, SCHEMA_VERSION, identity, utc_now

# What a person decides about a key. The latest change wins on every device.
CHOSEN = (
    "label",
    "owner",
    "username",
    "email",
    "site",
    "note",
    "plan_type",
    "starting_credit_usd",
    "expires_at",
    "expires_source",
    "credit_ends_at",
    "renew_at",
    "replaced_at",
    "sign_in",
)
# Versions before 0.5 do not know these, so what comes from there says nothing about them.
RECENT = frozenset(["credit_ends_at", "renew_at", "replaced_at", "sign_in"])
DATES = ("expires_at", "credit_ends_at", "renew_at", "replaced_at")
# Files from a recovery file are shown like those of another device.
RECOVERED = {"id": "recovery", "name": "Recovery file", "system": ""}
FIELDS = (
    "uid",
    "provider_id",
    "kind",
    "variable",
    "account_json",
    "base_url",
    "testable",
    "created_at",
    "edited_at",
    *CHOSEN,
)


@dataclass
class Merged:
    added: list[int] = field(default_factory=list)
    changed: int = 0
    total: int = 0

    def __bool__(self) -> bool:
        return bool(self.added or self.changed)


# --- Writing a package ---------------------------------------------------------------------------


def collect(library: Library, identifiers: list[int] | None = None) -> dict[str, Any]:
    """Every saved key with what is known about it, or only the chosen ones."""
    store, keys = library.store, []
    with store.connection() as conn:
        rows = conn.execute(
            f"SELECT id,tags,login_id,status_reason,{','.join(FIELDS)} FROM credentials "
            "WHERE deleted_at IS NULL ORDER BY uid"
        ).fetchall()
        rows = [row for row in rows if identifiers is None or row["id"] in identifiers]
        uids = {row["id"]: row["uid"] for row in rows}
        for row in rows:
            value = store.reveal(row["id"])
            if value is None:
                continue
            key = {name: row[name] for name in FIELDS if row[name] is not None}
            key |= {"tags": json.loads(row["tags"]), "value": value}
            if row["status_reason"] == OWN_ADDRESS:
                key["own_address"] = True
            if row["login_id"] in uids:
                key["login"] = uids[row["login_id"]]
            keys.append(key)
    return {"keys": keys, "schema": SCHEMA_VERSION}


def collect_device(library: Library) -> dict[str, Any]:
    """Everything the person's other devices need: also places, projects and .env files."""
    store, package = library.store, collect(library)
    with store.connection() as conn:
        places = defaultdict(list)
        for row in conn.execute(
            "SELECT c.uid,s.file,s.line,s.name,s.commented,s.project_id,p.name AS project,p.path,"
            "p.remote "
            "FROM sightings s JOIN project_profiles p ON p.id=s.project_id "
            "JOIN credentials c ON c.id=s.credential_id "
            "WHERE s.gone_at IS NULL AND c.deleted_at IS NULL ORDER BY s.file,s.line,s.name"
        ):
            places[row["uid"]].append(
                {
                    "project": row["project"],
                    "remote": row["remote"],
                    "origin": str(row["project_id"]),
                    "file": library.short_name(row["file"], row["path"]),
                    "line": row["line"],
                    "name": row["name"],
                    "commented": row["commented"],
                }
            )
        for key in package["keys"]:
            key["places"] = places[key["uid"]]
        package["removed"] = [
            {"uid": row["uid"], "at": row["deleted_at"]}
            for row in conn.execute(
                "SELECT uid,deleted_at FROM credentials WHERE deleted_at IS NOT NULL ORDER BY uid"
            )
        ]
        package["projects"] = [
            dict(row)
            for row in conn.execute(
                "SELECT name,remote,owner FROM project_profiles WHERE deleted_at IS NULL "
                "AND path IS NOT NULL AND remote IS NOT NULL ORDER BY id"
            )
        ]
    package["files"] = collect_files(library)
    return package


def collect_files(library: Library) -> list[dict[str, Any]]:
    with library.store.connection() as conn:
        rows = conn.execute(
            "SELECT e.*,p.name,p.remote AS address FROM env_files e JOIN project_profiles p "
            "ON p.id=e.project_id WHERE e.device_id IS NULL AND e.current=1 "
            "AND p.deleted_at IS NULL ORDER BY e.id"
        ).fetchall()
    return [
        {
            "project": row["name"],
            "remote": row["address"],
            "origin": str(row["project_id"]),
            "file": row["file"],
            "saved_at": row["saved_at"],
            "content": library.store.vault.open(row["content"], f"envfile:{row['digest']}"),
        }
        for row in rows
    ]


# --- Joining one ---------------------------------------------------------------------------------


def _moment(value: Any) -> str | None:
    """When something happened, written the way it is written here, so that it can be compared."""
    try:
        found = datetime.fromisoformat(value) if isinstance(value, str) else None
        return found.astimezone(UTC).isoformat() if found and found.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _text(value: Any, limit: int = 200) -> str | None:
    return clean(value, limit) if isinstance(value, str) else None


def _file(value: Any) -> str | None:
    """A path inside a project. Some languages need invisible letters in a name, so they stay."""
    if not isinstance(value, str) or re.search(r"[\0-\x1f\x7f\u202a-\u202e\u2066-\u2069]", value):
        return _text(value, 400)
    return value[:400] or None


def _rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _plain(key: dict[str, Any]) -> dict[str, Any] | None:
    """A package is written by another device, so its fields are checked like typed ones."""
    value, kind = key.get("value"), _text(key.get("kind"), 20)
    if not isinstance(value, str) or not value or len(value) > MAX_VALUE or not kind:
        return None
    row = {name: _text(key.get(name), 500) for name in FIELDS}
    row |= {name: _moment(key.get(name)) for name in ("created_at", "edited_at")}
    row["provider_id"] = row["provider_id"] or "unknown"
    row["label"] = _text(key.get("label"), 100) or service(row["provider_id"]).name
    row["owner"] = _text(key.get("owner"), 40)
    credit = key.get("starting_credit_usd")
    row["starting_credit_usd"] = credit if isinstance(credit, (int, float)) else None
    row["plan_type"] = row["plan_type"] if row["plan_type"] in PLANS else "UNKNOWN"
    row["own_address"] = bool(key.get("own_address"))
    row["testable"] = bool(key.get("testable", True)) and not row["own_address"]
    for name in DATES:
        try:
            row[name] = end_date(row[name])
        except ValueError:
            row[name] = None
    try:
        account = json.loads(row["account_json"] or "null")
    except ValueError:
        account = None
    row["account_json"] = row["account_json"] if isinstance(account, dict) else None
    row["site"] = website(row["site"])  # it becomes a link
    tags = key.get("tags")
    row["tags"] = clean_tags([t for t in tags if isinstance(t, str)]) if tags else []
    held = bool(_rows(key.get("places")))  # a project on that device still uses this value
    return row | {"value": value, "chosen": CHOSEN, "login": _text(key.get("login")), "held": held}


PLANS = frozenset(["FREE", "PAID", "UNKNOWN", "TRIAL_CREDIT"])


SAME = ("kind", "provider_id", "username", "site")  # what identity() looks at besides the value


def _same_uid(conn: sqlite3.Connection, uid: str | None) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM credentials WHERE uid=? AND deleted_at IS NULL", (uid or "-",)
    ).fetchone()
    return dict(row) if row else None


def _in_use(conn: sqlite3.Connection, identifier: int):
    return conn.execute(
        "SELECT 1 FROM sightings WHERE credential_id=? AND gone_at IS NULL", (identifier,)
    ).fetchone()


def _update(conn: sqlite3.Connection, identifier: int, values: dict[str, Any]) -> None:
    conn.execute(
        "UPDATE credentials SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
        [*values.values(), identifier],
    )


def _join_key(library: Library, conn: sqlite3.Connection, key: dict, source: str, merged: Merged):
    """Add one key or bring it up to date. Returns its id here, or None when it stays removed."""
    vault = library.store.vault
    same = identity(key["kind"], key["provider_id"], key["username"], key["value"], key["site"])
    mine = library._saved(conn, vault.digest(same))
    gone = mine["deleted_at"] if mine and source == "device" else None
    if gone and (key["created_at"] or "") <= gone:
        return None  # removed here; the other device has not noticed yet
    known = mine is None and source == "device" and _same_uid(conn, key["uid"])
    if known and _in_use(conn, known["id"]) is None:
        if (key["edited_at"] or "") > (known["edited_at"] or ""):
            # Its value was changed there, so it is replaced here as well.
            values = library._new_value({**known, **{n: key[n] for n in SAME}}, key["value"])
            _update(conn, known["id"], values)
        elif not key["held"]:
            return known["id"]  # changed here; the other device still has the old value
    match = Match(key["provider_id"], key["kind"], False)
    found = Found(
        key["variable"] or "in code",
        Secret(key["value"]),
        match,
        1,
        False,
        key["label"],
        key["username"],
        email=key["email"],
        site=key["site"],
        note=key["note"],
        tags=tuple(key["tags"]),
        testable=key["testable"],
        own_address=key["own_address"],
    )
    identifier, new = library._save_found(conn, found, key["owner"], source=source)
    row = conn.execute("SELECT * FROM credentials WHERE id=?", (identifier,)).fetchone()
    newer = (key["edited_at"] or "") > (row["edited_at"] or "")
    values = {}
    if new or newer:
        values = {n: key[n] for n in key["chosen"] if n != "label" or newer or not new}
        values |= {"tags": json.dumps(key["tags"]), "edited_at": key["edited_at"]}
        if key["provider_id"] != row["provider_id"]:
            known = service(key["provider_id"])
            values |= {"provider_id": known.id, "kind": key["kind"]}
            if row["status_reason"] != OWN_ADDRESS:  # which only files here can lift
                checked = known.check is not None and key["testable"]
                values |= {"testable": int(key["testable"])}
                values |= {"next_check_at": utc_now() if checked else None}
    if new:
        values["arrived_at"] = utc_now()
        values["created_at"] = key["created_at"] or row["created_at"]
    if new and source == "recovery" and key["base_url"]:
        # Addresses are taken only from the person's own backup, never from a share.
        values["base_url"] = key["base_url"]
    if key["account_json"] and not row["account_json"]:
        values["account_json"] = key["account_json"]
    if key["uid"] and (new or key["uid"] < row["uid"]) and not _same_uid(conn, key["uid"]):
        values["uid"] = key["uid"]  # both devices settle on the same one
    values = {k: v for k, v in values.items() if v != row[k]}
    if values:
        _update(conn, identifier, values)
    if new:
        merged.added.append(identifier)
    elif values:
        merged.changed += 1
    return identifier


def join(library: Library, package: dict[str, Any], source: str) -> tuple[Merged, dict[str, int]]:
    """Add the keys of a package. Returns what changed, and the id here for every uid in it."""
    merged, ids, logins = Merged(), {}, []
    with library.store.connection() as conn:
        library.store._begin_immediate(conn)
        for raw in _rows(package.get("keys")):
            if (key := _plain(raw)) is None:
                continue
            if not package.get("schema"):
                key["chosen"] = [name for name in CHOSEN if name not in RECENT]
            merged.total += 1
            identifier = _join_key(library, conn, key, source, merged)
            if identifier is not None and key["uid"]:
                ids[key["uid"]] = identifier
                logins.append((identifier, key["login"]))
        for identifier, login in logins:
            if login in ids:
                conn.execute(
                    "UPDATE credentials SET login_id=? WHERE id=? AND login_id IS NULL",
                    (ids[login], identifier),
                )
    return merged, ids


def _remove(library: Library, conn: sqlite3.Connection, removed: Any) -> int:
    """Forget keys that another device forgot, unless a project here still holds them."""
    count = 0
    for entry in _rows(removed):
        uid, at = _text(entry.get("uid")), _moment(entry.get("at"))
        if not uid or not at:
            continue
        row = conn.execute(
            "SELECT id FROM credentials WHERE uid=? AND deleted_at IS NULL AND created_at<? "
            "AND NOT EXISTS(SELECT 1 FROM sightings s WHERE s.credential_id=credentials.id "
            "AND s.gone_at IS NULL)",
            (uid, at),
        ).fetchone()
        if row:
            library.remove_key(row["id"], at)
            count += 1
    return count


def join_files(library: Library, conn, device: str, files: Any) -> int:
    """The .env files of another device, sealed again with this computer's own key."""
    vault, keep, changed = library.store.vault, set(), 0
    known = conn.execute("SELECT * FROM env_files WHERE device_id=?", (device,)).fetchall()
    parts = ("project", "remote", "origin", "file", "digest")
    here = {tuple(row[part] for part in parts): row["id"] for row in known}
    for entry in _rows(files):
        content, project = entry.get("content"), _text(entry.get("project"))
        file, remote = _file(entry.get("file")), _text(entry.get("remote"), 300)
        if not isinstance(content, str) or not project or not file or len(content) > MAX_BYTES:
            continue
        digest = vault.digest(content)
        place = (project, remote, _text(entry.get("origin"), 20), file, digest)
        if place in here:
            keep.add(here[place])
            continue
        here[place] = conn.execute(
            "INSERT INTO env_files(device_id,project,remote,origin,file,digest,content,saved_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                device,
                *place,
                vault.seal(content, f"envfile:{digest}"),
                _text(entry.get("saved_at")) or utc_now(),
            ),
        ).lastrowid
        keep.add(here[place])
        changed += 1
    for row in known:
        if row["id"] not in keep:
            conn.execute("DELETE FROM env_files WHERE id=?", (row["id"],))
            changed += 1
    return changed


def join_device(library: Library, device: dict[str, str], package: dict[str, Any]) -> Merged:
    """Bring this computer up to date with one other device."""
    with library.store.connection() as conn:
        library.store._begin_immediate(conn)
        conn.execute(
            "INSERT INTO devices(id,name,system,synced_at) VALUES(?,?,?,?) ON CONFLICT(id) "
            "DO UPDATE SET name=excluded.name,system=excluded.system,synced_at=excluded.synced_at",
            (device["id"], device["name"], device["system"], utc_now()),
        )
        merged, ids = join(library, package, "device")
        merged.changed += _remove(library, conn, package.get("removed"))
        before = conn.execute(
            "SELECT count(*) FROM remote_places WHERE device_id=?", (device["id"],)
        ).fetchone()[0]
        conn.execute("DELETE FROM remote_places WHERE device_id=?", (device["id"],))
        after = 0
        for key in _rows(package.get("keys")):
            identifier = ids.get(_text(key.get("uid"), 500))
            for place in _rows(key.get("places")) if identifier else []:
                line = place.get("line")
                conn.execute(
                    "INSERT INTO remote_places VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        device["id"],
                        identifier,
                        _text(place.get("project")) or "?",
                        _text(place.get("remote"), 300),
                        _file(place.get("file")) or "?",
                        line if isinstance(line, int) else 0,
                        _text(place.get("name")) or "?",
                        int(bool(place.get("commented"))),
                        _text(place.get("origin"), 20),
                    ),
                )
                after += 1
        merged.changed += after != before
        merged.changed += join_files(library, conn, device["id"], package.get("files"))
        for project in _rows(package.get("projects")):
            # Who pays for a repository is the same on every device, until somebody says otherwise.
            address, owner = _text(project.get("remote"), 300), _text(project.get("owner"), 40)
            if address and owner:
                for row in conn.execute(
                    "SELECT id FROM project_profiles WHERE remote=? AND owner IS NULL "
                    "AND deleted_at IS NULL AND path IS NOT NULL",
                    (address,),
                ).fetchall():
                    library.update_project(row["id"], {"owner": owner})
                    merged.changed += 1
        if count := len(merged.added):
            keys = "1 key" if count == 1 else f"{count} keys"
            library._event(conn, "synced", detail=f"{keys} from {device['name']}")
    return merged


def leave_device(library: Library, device: str) -> None:
    """Forget where another device uses keys. The keys and its copies of ``.env`` files stay.

    A device with copies keeps its row, which they belong to, and an empty ``synced_at`` says
    that it no longer shares. These copies may be the only ones left.
    """
    with library.store.connection() as conn:
        conn.execute("DELETE FROM remote_places WHERE device_id=?", (device,))
        if conn.execute("SELECT 1 FROM env_files WHERE device_id=?", (device,)).fetchone():
            conn.execute("UPDATE devices SET synced_at='' WHERE id=?", (device,))
        else:
            conn.execute("DELETE FROM devices WHERE id=?", (device,))
