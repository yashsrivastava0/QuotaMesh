"""Sharing keys between a person's own computers: one payload, one set of rules."""

from __future__ import annotations

import base64
import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from test_library import SERPER, write
from test_recognize import CLAUDE, GOOGLE

from quotamesh import share
from quotamesh.library import Library, LibraryError
from quotamesh.scan import read_pasted
from quotamesh.store import SCHEMA_VERSION, Store, utc_now
from quotamesh.vault import VaultError, portable_digest

LONG_AGO = "2020-01-01T00:00:00+00:00"


@pytest.fixture
def mac(tmp_path):
    return Library(Store(tmp_path / "mac"))


@pytest.fixture
def windows(tmp_path):
    return Library(Store(tmp_path / "windows"))


def paste(library, text, owner=None):
    return library.add_pasted(read_pasted(text), owner)["added"][0]


def send(source, target, since=LONG_AGO):
    return share.merge(target, share.snapshot(source, since=since))


def settle(one, other):
    send(one, other)
    send(other, one)


def names(library):
    return sorted((key["label"], key["owner"]) for key in library.all_keys())


def test_both_computers_end_up_with_every_key(mac, windows):
    paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}", "Mine")
    paste(windows, f"SERPER_API_KEY={SERPER}", "Company")
    assert send(mac, windows) == {"added": 1, "updated": 0, "removed": 0, "kept": 0}
    assert send(windows, mac)["added"] == 1
    assert names(mac) == names(windows) and len(names(mac)) == 2
    values = {windows.reveal(key["id"]) for key in windows.all_keys()}
    assert values == {CLAUDE, SERPER}
    # Nothing left to say, in either direction.
    quiet = {"added": 0, "updated": 0, "removed": 0, "kept": 0}
    assert send(mac, windows) == quiet and send(windows, mac) == quiet


def test_a_received_key_is_encrypted_here_and_checked_here(mac, windows):
    paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}")
    send(mac, windows)
    assert CLAUDE.encode() not in windows.store.path.read_bytes()
    assert windows.due_checks() == [windows.all_keys()[0]["id"]]


def test_the_latest_change_wins_and_blanks_are_filled(mac, windows):
    here = paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}")
    there = paste(windows, f"ANTHROPIC_API_KEY={CLAUDE}", "Company")
    assert send(windows, mac)["updated"] == 1  # The Mac had no owner, so it takes that one.
    assert mac.key(here)["owner"] == "Company"
    mac.update_key(here, {"label": "Old name"})
    windows.update_key(there, {"label": "Claude for work", "enabled": False})
    settle(mac, windows)
    for library, identifier in ((mac, here), (windows, there)):
        key = library.key(identifier)
        assert (key["label"], key["enabled"]) == ("Claude for work", 0)


def named(library):
    return {key["label"]: library.reveal(key["id"]) for key in library.all_keys()}


def test_one_name_means_the_same_key_on_every_computer(mac, windows, tmp_path):
    third = Library(Store(tmp_path / "third"))
    computers = (mac, windows, third)
    for library, letter in zip(computers, "abc", strict=True):
        library.add_secret(
            name="Mail", value=f"{letter}-made-up", username=None, note=None, owner=None
        )
    for _ in range(3):
        for one, other in ((mac, windows), (windows, third), (third, mac)):
            settle(one, other)
    assert named(mac) == named(windows) == named(third)
    assert sorted(named(mac).values()) == ["a-made-up", "b-made-up", "c-made-up"]
    assert not any(send(one, other)["updated"] for one in computers for other in computers)


def test_a_rename_does_not_erase_details_the_other_computer_has(mac, windows):
    here, there = (paste(library, f"ANTHROPIC_API_KEY={CLAUDE}") for library in (mac, windows))
    mac.update_key(here, {"username": "org-1", "note": "from finance"})
    windows.update_key(there, {"label": "Renamed"})
    settle(windows, mac)
    for library in (mac, windows):
        key = library.all_keys()[0]
        assert (key["label"], key["username"], key["note"]) == ("Renamed", "org-1", "from finance")


def test_clearing_a_detail_is_not_undone_by_a_late_computer(mac, windows, tmp_path):
    third = Library(Store(tmp_path / "third"))
    here = paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}", "Company")
    mac.update_key(here, {"note": "old note"})
    send(mac, windows)
    send(mac, third)
    mac.update_key(here, {"owner": None, "note": None})
    send(windows, mac)  # The one that was away speaks first.
    send(third, windows)
    settle(mac, windows)
    settle(windows, third)
    for library in (mac, windows, third):
        assert [(key["owner"], key["note"]) for key in library.all_keys()] == [(None, None)]


def test_a_key_nobody_renamed_gets_one_name(mac, windows):
    for library, name in ((mac, "Zoe"), (windows, "Mail")):
        library.add_secret(name=name, value="made-up", username=None, note=None, owner=None)
    settle(mac, windows)
    assert [name for name, _ in names(mac)] == [name for name, _ in names(windows)] == ["Mail"]


def test_changes_at_the_same_moment_end_the_same(mac, windows):
    here, there = (paste(library, f"ANTHROPIC_API_KEY={CLAUDE}") for library in (mac, windows))
    mac.update_key(here, {"label": "One", "note": "hello"})
    windows.update_key(there, {"label": "Two"})
    for library in (mac, windows):
        with library.store.connection() as conn:
            conn.execute(
                "UPDATE credentials SET share_edits=json_set(share_edits,'$.label','2026-01-01T00:00:00+00:00')"
            )
    settle(mac, windows)
    settle(mac, windows)
    for library in (mac, windows):
        key = library.all_keys()[0]
        assert (key["label"], key["note"]) == ("Two", "hello")


def test_removing_a_key_removes_it_from_the_other_computer_too(mac, windows):
    here = paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}")
    settle(mac, windows)
    mac.remove_key(here)
    assert send(windows, mac)["added"] == 0  # The other side cannot bring it back.
    assert send(mac, windows)["removed"] == 1
    assert windows.all_keys() == mac.all_keys() == []
    # Adding it again on purpose is newer than the removal.
    paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}")
    assert send(windows, mac)["removed"] == 0
    assert send(mac, windows)["added"] == 1
    assert len(mac.all_keys()) == len(windows.all_keys()) == 1


def test_what_was_removed_before_pairing_stays_on_the_other_computer(mac, windows):
    paste(windows, f"ANTHROPIC_API_KEY={CLAUDE}")
    mac.remove_key(paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}"))
    paired = datetime.now(UTC).isoformat()
    assert send(mac, windows, since=paired)["removed"] == 0
    assert share.snapshot(mac)["removed"] == []  # A share file never removes anything.
    assert len(windows.all_keys()) == 1


def test_a_removed_key_that_a_late_computer_still_has_does_not_return(mac, windows, tmp_path):
    third = Library(Store(tmp_path / "third"))
    paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}")
    send(mac, windows)
    send(mac, third)
    mac.remove_key(mac.all_keys()[0]["id"])
    send(mac, windows)
    send(third, windows)
    send(windows, mac)
    assert windows.all_keys() == mac.all_keys() == []
    assert send(windows, third)["removed"] == 1


def test_a_connected_project_keeps_its_key(mac, windows, tmp_path):
    write(tmp_path / "work/shop/package.json", "{}")
    write(tmp_path / "work/shop/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    windows.scan_folder(windows.add_folder(str(tmp_path / "work"))["id"])
    settle(windows, mac)
    with windows.store.connection() as conn:
        project = conn.execute("SELECT project_id FROM sightings").fetchone()[0]
        conn.execute(
            "INSERT INTO connections(project_id,service,file,edits,created_at) "
            "VALUES(?,'anthropic','x','x','x')",
            (project,),
        )
    mac.remove_key(mac.all_keys()[0]["id"])
    result = send(mac, windows)
    assert (result["removed"], result["kept"]) == (0, 1) and len(windows.all_keys()) == 1
    assert send(windows, mac)["added"] == 0


def test_a_clock_in_the_future_does_not_win_for_ever(mac, windows):
    paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}")
    settle(mac, windows)
    payload = share.snapshot(mac)
    payload["keys"][0] |= {
        "label": "From the future",
        "edits": {"label": (datetime.now(UTC) + timedelta(days=900)).isoformat()},
    }
    share.merge(windows, payload)
    windows.update_key(windows.all_keys()[0]["id"], {"label": "Fixed"})
    assert windows.all_keys()[0]["label"] == "Fixed"
    with windows.store.connection() as conn:
        assert conn.execute("SELECT share_edited_at FROM credentials").fetchone()[0] <= (
            datetime.now(UTC).isoformat()
        )


def test_the_same_value_twice_in_one_payload_is_one_key(mac, windows):
    paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}")
    payload = share.snapshot(mac)
    payload["keys"] *= 2
    assert share.merge(windows, payload)["added"] == 1 == len(windows.all_keys())


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"keys": None},
        {"keys": [{}]},
        {"keys": [{"value": ""}]},
        {"removed": [{"id": 1}]},
        {"removed": [{"id": "x", "at": "yesterday"}]},
    ],
)
def test_a_damaged_payload_changes_nothing(mac, windows, change):
    paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}")
    with pytest.raises(LibraryError, match="damaged"):
        share.merge(windows, share.snapshot(mac) | change)
    with pytest.raises(LibraryError):
        share.merge(windows, "nonsense")
    assert windows.all_keys() == []


def test_a_key_cannot_arrive_with_an_unsafe_address(mac, windows):
    paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}")
    for address in ("http://evil.example/v1", "ftp://x.example", "https://u:p@x.example"):
        payload = share.snapshot(mac)
        payload["keys"][0]["base_url"] = address
        with pytest.raises(LibraryError):
            share.merge(windows, payload)
    assert windows.all_keys() == []


def test_a_service_this_version_does_not_know_stays_unknown(mac, windows):
    paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}")
    payload = share.snapshot(mac)
    payload["keys"][0]["provider_id"] = "from-next-year"
    share.merge(windows, payload)
    assert windows.all_keys()[0]["service"] == "unknown"
    # It does not undo what the first computer knows.
    windows.update_key(windows.all_keys()[0]["id"], {"note": "hello"})
    send(windows, mac)
    assert (mac.all_keys()[0]["service"], mac.all_keys()[0]["note"]) == ("anthropic", "hello")


def test_the_share_file_needs_its_passphrase(mac, windows):
    first = paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}")
    paste(mac, f"GEMINI_API_KEY={GOOGLE}")
    content = share.write_file(mac, "correct horse", [first])
    assert json.loads(content)["format"] == "quotamesh-share"
    for secret in (CLAUDE, base64.b64encode(CLAUDE.encode()).decode(), "anthropic"):
        assert secret.encode() not in content
    with pytest.raises(VaultError, match="share file is damaged"):
        share.read_file(content, "wrong horse")
    with pytest.raises(VaultError, match="not a QuotaMesh share file"):
        share.read_file(b"{}", "correct horse")
    share.merge(windows, share.read_file(content, "correct horse"))
    assert [key["service"] for key in windows.all_keys()] == ["anthropic"]
    with pytest.raises(LibraryError, match="no key"):
        share.write_file(mac, "correct horse", [999])


def test_revision_changes_with_every_shareable_change(mac):
    seen = {share.revision(mac)}
    key = paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}")
    seen.add(share.revision(mac))
    mac.update_key(key, {"credit_usd": 5})  # Counted per computer.
    assert share.revision(mac) in seen
    mac.update_key(key, {"owner": "Mine"})
    seen.add(share.revision(mac))
    mac.remove_key(key)
    seen.add(share.revision(mac))
    assert len(seen) == 4


def test_a_removed_keys_fingerprint_is_not_readable_in_the_database(mac):
    mac.remove_key(paste(mac, f"ANTHROPIC_API_KEY={CLAUDE}"))
    with mac.store.connection() as conn:
        saved = conn.execute("SELECT share_id FROM credentials").fetchone()[0]
    assert saved.startswith("v1:") and portable_digest(CLAUDE) not in saved


SHARING = ("share_edited_at", "share_edits", "share_first_seen_at", "share_id")


def saved_by(tmp_path, *changes):
    """A database with one key, changed to look like another version of QuotaMesh wrote it."""
    store = Store(tmp_path)
    paste(Library(store), f"ANTHROPIC_API_KEY={CLAUDE}")
    store.close()
    with sqlite3.connect(tmp_path / "quotamesh.db") as conn:
        for change in changes:
            conn.execute(change)
    conn.close()


def test_databases_without_sharing_gain_it_and_older_versions_can_still_open_them(tmp_path):
    dropped = [f"ALTER TABLE credentials DROP COLUMN {name}" for name in SHARING]
    saved_by(tmp_path, *dropped, "DROP TABLE paired_computers", "DROP TABLE paired_phones")
    again = Library(Store(tmp_path))
    with again.store.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 6
    assert again.reveal(again.all_keys()[0]["id"]) == CLAUDE
    assert len(share.snapshot(again)["keys"]) == 1


def test_a_database_of_the_first_sharing_build_is_taken_over(tmp_path):
    renamed = [f"ALTER TABLE credentials RENAME COLUMN {n} TO {n[6:]}" for n in SHARING[:3]]
    row = "'%s','Mac','c','t',NULL,NULL,'2026-01-01',NULL,NULL" % ("a" * 32)
    saved_by(
        tmp_path,
        *renamed,
        "ALTER TABLE paired_computers RENAME TO devices",
        "DROP TABLE paired_phones",
        f"INSERT INTO devices VALUES(1,{row})",
        "INSERT INTO settings VALUES('device_id','mine')",
        "PRAGMA user_version=7",
    )
    again = Library(Store(tmp_path))
    assert again.store.setting("sharing_device_id") == "mine"
    with again.store.connection() as conn:
        assert conn.execute("SELECT name FROM paired_computers").fetchone()[0] == "Mac"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 6
    assert again.reveal(again.all_keys()[0]["id"]) == CLAUDE


def test_a_newer_database_is_left_alone(tmp_path):
    saved_by(tmp_path, "PRAGMA user_version=7")
    with pytest.raises(RuntimeError, match="newer"):
        Store(tmp_path)


def test_changes_keep_their_order_when_the_clock_stands_still(monkeypatch):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    readings = [start + timedelta(seconds=n) for n in (0, 0, 0, 5, -3600)]
    clock = type("Clock", (), {"now": staticmethod(lambda zone: readings.pop(0))})
    monkeypatch.setattr("quotamesh.store.datetime", clock)
    first, second, third, later, back = (utc_now() for _ in range(5))
    assert first < second < third < later
    assert back < first  # A clock that was set back is believed.
