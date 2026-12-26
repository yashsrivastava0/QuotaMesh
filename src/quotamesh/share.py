"""Keeps the same keys on a person's own computers.

A share file and two paired computers use the same payload and the same rules:

- A key is the same key when its value is the same, whatever its name.
- For each detail, the latest change a person made wins, and clearing it is a change too. A
  detail nobody changed is filled in from the other side.
- Removing a key removes it from paired computers, unless it was changed or added again later.
  What was removed before pairing stays as it is on both sides. A share file never removes.

Projects, folders, usage and credit stay out of it, because they differ per computer. Each
computer checks a key it receives by itself.
"""

from __future__ import annotations

import json
import socket
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from quotamesh.config import registry
from quotamesh.envfile import MAX_VALUE
from quotamesh.library import Library, LibraryError, clean
from quotamesh.services import CATEGORIES, service, services
from quotamesh.store import Store, utc_now
from quotamesh.vault import SHARE_FORMAT, mask, portable_digest, read_recovery, write_recovery

VERSION = 1
MAX_KEYS = 10_000
FIELDS = ("label", "owner", "username", "note", "enabled", "plan_type", "provider_id", "kind")
# What a person changes at once (the names used by Library.update_key), and its columns.
DETAILS = {
    "label": ("label",),
    "owner": ("owner",),
    "username": ("username",),
    "note": ("note",),
    "enabled": ("enabled",),
    "service": ("provider_id", "kind", "base_url"),
    "free": ("plan_type",),
}
LIMITS = {"label": 100, "owner": 40, "username": 200, "note": 500}
PLANS = {"FREE", "TRIAL", "PAID", "UNKNOWN"}
DAMAGED = "These shared keys are damaged or come from another version of QuotaMesh."


def device_name(store: Store) -> str:
    """What this computer is called on the person's other devices."""
    name = store.setting("device_name") or socket.gethostname().removesuffix(".local")
    return clean(name, 60) or "My computer"


def revision(library: Library) -> str:
    """Changes whenever a key is added, edited or removed, without opening any value."""
    with library.store.connection() as conn:
        row = conn.execute(
            "SELECT count(*),max(id),max(share_edited_at),max(deleted_at) FROM credentials"
        ).fetchone()
    return "|".join(str(value) for value in row)


def snapshot(
    library: Library, ids: list[int] | None = None, since: str | None = None
) -> dict[str, Any]:
    """The saved keys with their values, for a person's other computer only.

    ``ids`` picks some of them. ``since`` is when that computer was paired: keys removed after
    it are listed as well.
    """
    store, keys = library.store, []
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT c.*,s.secret_value FROM credentials c JOIN secrets s ON s.credential_id=c.id "
            "WHERE c.deleted_at IS NULL AND s.secret_value IS NOT NULL ORDER BY c.id"
        ).fetchall()
        gone = conn.execute(
            "SELECT id,share_id,deleted_at FROM credentials WHERE deleted_at IS NOT NULL "
            "AND share_id IS NOT NULL AND digest!='' AND deleted_at>? AND digest NOT IN "
            "(SELECT digest FROM credentials WHERE deleted_at IS NULL)",
            (since or "9999",),
        ).fetchall()
    for row in rows:
        if ids is not None and row["id"] not in ids:
            continue
        keys.append(
            {name: row[name] for name in FIELDS}
            | {
                "value": store.vault.open(row["secret_value"], f"credential:{row['id']}"),
                "base_url": row["base_url"],
                "created_at": row["share_first_seen_at"] or row["created_at"],
                "edits": json.loads(row["share_edits"]),
            }
        )
    removed = [
        {"id": store.vault.open(row["share_id"], f"share:{row['id']}"), "at": row["deleted_at"]}
        for row in gone
    ]
    return {
        "version": VERSION,
        "from": device_name(store),
        "created_at": utc_now(),
        "keys": keys,
        "removed": removed,
    }


def _moment(value: Any, now: str) -> str:
    """A valid time that is not in the future, so a wrong clock cannot win for ever."""
    moment = datetime.fromisoformat(value)
    return min((moment.replace(tzinfo=moment.tzinfo or UTC)).astimezone(UTC).isoformat(), now)


def _address(value: Any, provider: str) -> str:
    """The key's own service address: the built-in one, or a safe custom one."""
    known = registry().get(provider)
    if not value or (known and value == known.base_url):
        return known.base_url if known else ""
    url = urlsplit(str(value))
    local = url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost", "::1"}
    if url.username or url.password or not (url.scheme == "https" and url.hostname or local):
        raise ValueError("unsafe address")
    return str(value)


def _checked_key(key: dict[str, Any], now: str) -> dict[str, Any]:
    """One received key with every value checked, because it comes from outside."""
    value = key["value"]
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_VALUE:
        raise ValueError("bad value")
    provider = key["provider_id"] if key["provider_id"] in services() else "unknown"
    # A service this version does not know keeps the key usable, without sending it anywhere.
    address = _address(key.get("base_url"), provider) if provider == key["provider_id"] else ""
    edits = {name: _moment(at, now) for name, at in key["edits"].items() if name in DETAILS}
    if provider != key["provider_id"]:
        edits.pop("service", None)
    texts = {
        name: clean(None if key.get(name) is None else str(key[name]), limit)
        for name, limit in LIMITS.items()
    }
    return texts | {
        "value": value,
        "label": texts["label"] or "Shared key",
        "enabled": int(bool(key.get("enabled", 1))),
        "plan_type": key["plan_type"] if key.get("plan_type") in PLANS else "UNKNOWN",
        "provider_id": provider,
        "kind": key["kind"] if key.get("kind") in CATEGORIES else "password",
        "base_url": address,
        "created_at": _moment(key["created_at"], now),
        "edits": edits,
        "edited_at": max(edits.values(), default=None),
    }


def _checked(payload: Any, now: str) -> tuple[list[dict[str, Any]], dict[str, str]]:
    try:
        if payload["version"] != VERSION or len(payload["keys"]) > MAX_KEYS:
            raise ValueError("another version")
        keys = [_checked_key(key, now) for key in payload["keys"]]
        removed = {str(item["id"]): _moment(item["at"], now) for item in payload["removed"]}
    except (KeyError, TypeError, ValueError, AttributeError):
        raise LibraryError(DAMAGED) from None
    return keys, removed


def _free_label(conn, label: str) -> str:
    name, number = label, 1
    while conn.execute(
        "SELECT 1 FROM credentials WHERE label=? AND deleted_at IS NULL", (name,)
    ).fetchone():
        number += 1
        name = f"{label} ({number})"
    return name


def _add(library: Library, conn, key: dict[str, Any], now: str) -> None:
    store = library.store
    digest = store.vault.digest(key["value"])
    label, edits = _free_label(conn, key["label"]), dict(key["edits"])
    if label != key["label"]:
        # Two keys had one name. The new name has to reach the other computer, or the old one
        # would mean a different key there. One step newer is enough, and does not undo a removal.
        moment = datetime.fromisoformat(max(key["created_at"], edits.get("label", "")))
        edits["label"] = (moment + timedelta(microseconds=1)).isoformat()
    values = {name: key[name] for name in (*FIELDS, "base_url")} | {
        "label": label,
        "share_edits": json.dumps(edits),
        "share_edited_at": max(edits.values(), default=None),
        "fingerprint": digest[:12],
        "digest": digest,
        "hint": mask(key["value"], key["kind"]),
        "source": "shared",
        # New on this computer, so its recovery file does not have it yet.
        "created_at": now,
        "updated_at": now,
        "share_first_seen_at": key["created_at"],
        "next_check_at": now if service(key["provider_id"]).check else None,
    }
    identifier = conn.execute(
        f"INSERT INTO credentials({','.join(values)}) VALUES({','.join('?' for _ in values)})",
        list(values.values()),
    ).lastrowid
    store._save_secret(conn, identifier, key["value"], None)
    library._event(conn, "added", identifier)


def _wins(detail: str, new: list, old: list, theirs: str, ours: str) -> bool:
    """Whether a differing detail from the other side replaces ours. Both sides must agree."""
    if theirs != ours:
        return theirs > ours
    if theirs:  # Changed at the same moment.
        return [str(value or "") for value in new] > [str(value or "") for value in old]
    if detail == "label":  # Two names nobody chose. One of them has to win.
        return new < old
    if detail == "service":
        return old[0] == "unknown"
    return detail in {"owner", "username", "note"} and not old[0]


def _changes(mine: dict[str, Any], key: dict[str, Any], now: str) -> tuple[dict, dict]:
    """What to take over for a key both sides have, and when each detail was last changed."""
    values: dict[str, Any] = {}
    edits = json.loads(mine["share_edits"])
    for detail, columns in DETAILS.items():
        theirs, ours = key["edits"].get(detail, ""), edits.get(detail, "")
        new, old = [key[name] for name in columns], [mine[name] for name in columns]
        follows = detail == "free" and "provider_id" in values and theirs == ours == ""
        if new != old and (follows or _wins(detail, new, old, theirs, ours)):
            values |= dict(zip(columns, new, strict=True))
        if theirs > ours:
            edits[detail] = theirs
    if "provider_id" in values:
        check = service(key["provider_id"]).check
        values |= {"status": "ACTIVE", "status_reason": None, "checked_at": None}
        values |= {"balance_json": None, "next_check_at": now if check else None}
    return values, edits


def merge(library: Library, payload: Any) -> dict[str, int]:
    """Bring the keys of another computer together with the ones saved here."""
    now, store = utc_now(), library.store
    keys, removed = _checked(payload, now)
    result = dict.fromkeys(("added", "updated", "removed", "kept"), 0)
    with store.connection() as conn:
        store._begin_immediate(conn)
        new: dict[str, dict[str, Any]] = {}
        for key in keys:
            digest = store.vault.digest(key["value"])
            row = conn.execute(
                "SELECT * FROM credentials WHERE digest=? "
                "ORDER BY deleted_at IS NOT NULL, deleted_at DESC, id LIMIT 1",
                (digest,),
            ).fetchone()
            if row and not row["deleted_at"]:
                values, edits = _changes(dict(row), key, now)
                result["updated"] += bool(values)
                if values or edits != json.loads(row["share_edits"]):
                    values |= {"share_edits": json.dumps(edits), "updated_at": now}
                    values["share_edited_at"] = max(edits.values(), default=None)
                    conn.execute(
                        f"UPDATE credentials SET {','.join(n + '=?' for n in values)} WHERE id=?",
                        [*values.values(), row["id"]],
                    )
                continue
            if row and row["deleted_at"] >= max(key["created_at"], key["edited_at"] or ""):
                continue  # Removed here after that; the other side hears about it.
            if row:
                conn.execute("UPDATE credentials SET digest='' WHERE digest=?", (digest,))
            new.setdefault(digest, key)
        for key in new.values():  # After the changes, because those may free or take a name.
            _add(library, conn, key, now)
            result["added"] += 1
        if removed:
            _remove(library, conn, removed, result)
    return result


def _remove(library: Library, conn, removed: dict[str, str], result: dict[str, int]) -> None:
    store = library.store
    for row in conn.execute(
        "SELECT c.*,s.secret_value FROM credentials c JOIN secrets s ON s.credential_id=c.id "
        "WHERE c.deleted_at IS NULL AND s.secret_value IS NOT NULL"
    ).fetchall():
        value = store.vault.open(row["secret_value"], f"credential:{row['id']}")
        at = removed.get(portable_digest(value))
        ours = max(row["share_first_seen_at"] or row["created_at"], row["share_edited_at"] or "")
        if not at or at <= ours:
            continue
        try:
            library.remove_key(row["id"])
        except LibraryError:  # A connected project here still depends on it.
            result["kept"] += 1
            continue
        # The original moment, so adding the key again elsewhere afterwards still wins.
        conn.execute("UPDATE credentials SET deleted_at=? WHERE id=?", (at, row["id"]))
        result["removed"] += 1


def write_file(library: Library, passphrase: str, ids: list[int] | None = None) -> bytes:
    """A share file: unreadable without its passphrase, whatever way it travels."""
    payload = snapshot(library, ids)
    if not payload["keys"]:
        raise LibraryError("There is no key to share.")
    return write_recovery(payload, passphrase, SHARE_FORMAT)


def read_file(content: bytes, passphrase: str) -> dict[str, Any]:
    return read_recovery(content, passphrase, SHARE_FORMAT)
