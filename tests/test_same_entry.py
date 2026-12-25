"""One key, login, file or project stays one: across edits, clocks, names and devices.

Synthetic keys only.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest
from test_accounts import STRIPE
from test_library import SERPER, write
from test_recognize import OPENAI, fake
from test_sync import Device, pair, rounds

from quotamesh import exchange, gitinfo, store, wiring
from quotamesh.library import LibraryError
from quotamesh.recovery import mark_saved
from quotamesh.scan import read_pasted
from quotamesh.sync import FOLDER, HEADER, this_device


@pytest.fixture
def one(tmp_path):
    return Device(tmp_path, "One")


@pytest.fixture
def two(tmp_path):
    return Device(tmp_path, "Two")


@pytest.fixture
def cloud(tmp_path):
    (tmp_path / "Drive").mkdir()
    return tmp_path / "Drive"


@pytest.fixture
def ahead(monkeypatch):
    """Call it to say how far the clock of the device in use is ahead."""

    def set_clock(**difference):
        moment = timedelta(**difference)
        for module in ("store", "library", "exchange", "sync"):
            monkeypatch.setattr(
                f"quotamesh.{module}.utc_now", lambda: (datetime.now(UTC) + moment).isoformat()
            )

    return set_clock


# --- Corrections of what a file says ---------------------------------------------------------------


@pytest.mark.parametrize(
    "text,changes",
    [
        ("ADMIN_USER=admin\nADMIN_PASSWORD=Tr0ub4dor&3\n", {"site": "example.com"}),
        ("ADMIN_USER=admin\nADMIN_PASSWORD=Tr0ub4dor&3\n", {"username": "root"}),
        ("MAIL_PASSWORD=Tr0ub4dor&3\n", {"service": "sendgrid"}),
        ("PROJECT_ID=acme-shop-7\nX_TOKEN=" + SERPER, {"service": "supabase"}),
    ],
)
def test_a_corrected_entry_stays_with_its_place(one, text, changes):
    path = write(one.root / "code/shop/.env", text)
    one.scan()
    count = len(one.library.all_keys())
    key = next(k for k in one.library.all_keys() if k["service"] in {"password", "identifier"})
    one.library.update_key(key["id"], changes | {"note": "mine"})
    for _ in range(2):
        one.scan()
        assert len(one.library.all_keys()) == count
    now = next(k for k in one.library.all_keys() if k["id"] == key["id"])
    assert now["note"] == "mine" and [p["gone"] for p in now["places"]] == [False]
    # Another value in the file is another entry, and the old one is gone.
    path.write_text(text.replace("Tr0ub4dor&3", "c0rrect-horse").replace("shop-7", "shop-8"))
    one.scan()
    assert len(one.library.all_keys()) == count + 1


def test_another_user_name_in_the_file_is_another_login(one):
    path = write(one.root / "code/shop/.env", "ADMIN_USER=admin\nADMIN_PASSWORD=Tr0ub4dor&3\n")
    one.scan()
    path.write_text("ADMIN_USER=root\nADMIN_PASSWORD=Tr0ub4dor&3\n")
    one.scan()
    assert sorted(k["username"] for k in one.library.all_keys()) == ["admin", "root"]


# --- Clocks that differ ---------------------------------------------------------------------------


@pytest.mark.parametrize("difference", [{"days": 1}, {"minutes": 5}, {"days": -1}, {}])
def test_the_last_change_wins_whatever_the_clocks_say(cloud, one, two, ahead, difference):
    pair(cloud, one, two)

    def settle():
        for _ in range(3):
            ahead()
            one.sync.run()
            ahead(**difference)
            two.sync.run()

    ahead(**difference)
    two.library.add_pasted(read_pasted(f"STRIPE_SECRET_KEY={STRIPE}"))
    settle()
    for label, device in (("From two", two), ("From one", one), ("Two again", two)):
        ahead(**(difference if device is two else {}))
        device.library.update_key(device.saved()["stripe"]["id"], {"label": label})
        settle()
        assert one.saved()["stripe"]["label"] == two.saved()["stripe"]["label"] == label
    # Removed on one, it stays removed on both, also when something else changes there.
    ahead()
    one.library.remove_key(one.saved()["stripe"]["id"])
    settle()
    ahead(**difference)
    two.library.add_pasted(read_pasted(f"SERPER_API_KEY={SERPER}"))
    settle()
    assert set(one.saved()) == set(two.saved()) == {"serper"}
    # Added again on two, it is back on both.
    ahead(**difference)
    two.library.add_pasted(read_pasted(f"STRIPE_SECRET_KEY={STRIPE}"))
    settle()
    assert set(one.saved()) == set(two.saved()) == {"serper", "stripe"}


def test_moments_of_another_device_are_checked(one):
    key = {"kind": "ai", "provider_id": "openai", "value": OPENAI, "uid": "a"}
    odd = key | {"edited_at": "zzzz", "created_at": "2024-01-01T00:00:00"}
    exchange.join(one.library, {"keys": [odd]}, "device")
    row = one.library.key(one.saved()["openai"]["id"])
    assert row["edited_at"] is None and row["created_at"] > "2025"
    exchange.join_device(
        one.library,
        {"id": "x", "name": "X", "system": ""},
        {"removed": [{"uid": "a", "at": "zzzz"}]},
    )
    assert one.saved()


def test_a_key_that_just_arrived_is_not_in_an_older_recovery_file(cloud, one, two, ahead):
    ahead(days=-3)
    one.library.add_pasted(read_pasted(f"OPENAI_API_KEY={OPENAI}"))
    ahead()
    mark_saved(two.library.store, store.utc_now())
    pair(cloud, one, two)
    rounds(one, two)
    two.project("app", f"OPENAI_API_KEY={OPENAI}\n")
    key = two.saved()["openai"]
    assert key["id"] and wiring.needs_recovery(two.library, [key["id"]])
    mark_saved(two.library.store, store.utc_now())
    assert not wiring.needs_recovery(two.library, [key["id"]])


def test_later_is_after_every_known_moment():
    assert store.later() == store.later(None) or store.later() < store.later(None)
    assert store.later("2999-01-01T00:00:00+00:00") == "2999-01-01T00:00:00.000001+00:00"


# --- Projects with the same name --------------------------------------------------------------------


def kept(device) -> int:
    with device.library.store.connection() as conn:
        query = "SELECT count(*) FROM env_files WHERE device_id IS NOT NULL"
        return conn.execute(query).fetchone()[0]


def test_projects_with_one_name_stay_apart_on_the_other_device(cloud, one, two):
    keys = {name: fake("sk" + "_live_", 24 + n) for n, name in enumerate(("acme", "globex"))}
    for name, key in keys.items():
        write(one.root / f"code/{name}/site/.env", f"STRIPE_SECRET_KEY={key}\n")
    write(one.root / "code/globex/site/.env.local", "SECOND=1\n")
    one.scan()
    # Here is only one of the two, and it is not the one with .env.local.
    write(two.root / "code/acme/site/.env", f"STRIPE_SECRET_KEY={keys['acme']}\n")
    two.scan()
    pair(cloud, one, two)
    rounds(one, two)
    assert kept(two) == 3
    for number in range(3):
        one.library.update_key(one.library.all_keys()[0]["id"], {"note": f"note {number}"})
        rounds(one, two)
    assert kept(two) == 3
    there = {
        two.library.kept_file(p["files"][0]["id"])["content"].strip()[-4:]: p
        for p in two.library.elsewhere()
    }
    acme, globex = there[keys["acme"][-4:]], there[keys["globex"][-4:]]
    assert acme["local"] == "site" and acme["files"][0]["state"] == "same"
    assert globex["local"] is None
    for file in globex["files"]:
        with pytest.raises(LibraryError, match="Choose the project's folder"):
            two.library.put_back(file["id"])
    folder = two.root / "code/globex"
    folder.mkdir()
    two.library.put_back(globex["files"][1]["id"], str(folder))
    assert not (two.root / "code/acme/site/.env.local").exists()


def test_versions_survive_another_name(one):
    path = write(one.root / "code/shop/.env", f"OPENAI_API_KEY={OPENAI}\n")
    one.scan()
    one.library.update_project(one.library.projects()[0]["id"], {"name": "Shop of Acme"})
    path.write_text(f"OPENAI_API_KEY={OPENAI}\nA=2\n")
    one.scan()
    file = one.library.projects()[0]["files"][0]
    assert file["versions"] == len(one.library.file_versions(file["id"])) == 2


def test_file_names_keep_every_letter(cloud, one, two):
    folder = "نامه\u200cها"  # the letter between the two words is invisible, and it belongs there
    write(one.root / "code/shop/package.json", "{}")
    write(one.root / f"code/shop/{folder}/.env", f"OPENAI_API_KEY={OPENAI}\n")
    one.scan()
    pair(cloud, one, two)
    rounds(one, two)
    file = two.library.elsewhere()[0]["files"][0]
    (two.root / "code").mkdir()
    created, _ = two.library.put_back(file["id"], str(two.root / "code"))
    assert created == str(two.root / "code" / folder / ".env")


# --- The shared folder ------------------------------------------------------------------------------


def test_a_lost_header_is_written_again(cloud, one, two):
    pair(cloud, one, two)
    rounds(one, two)
    header = cloud / FOLDER / HEADER
    text = header.read_bytes()
    header.unlink()
    one.library.add_pasted(read_pasted(f"SERPER_API_KEY={SERPER}"))
    rounds(one, two)
    assert header.read_bytes() == text and "serper" in two.saved()
    assert one.sync.view()["problem"] is None
    # An emptied folder is something else: it may only not be here yet.
    for file in header.parent.iterdir():
        file.unlink()
    one.sync.run()
    assert one.sync.view()["problem"] and not header.exists()


def test_a_file_that_was_still_being_copied_is_read_again(cloud, one, two):
    pair(cloud, one, two)
    one.library.add_pasted(read_pasted(f"SERPER_API_KEY={SERPER}"))
    one.sync.run()
    file = next(
        f for f in (cloud / FOLDER).glob("*.qms") if f.stem == this_device(one.library.store)["id"]
    )
    content, times = file.read_bytes(), (1_700_000_000, 1_700_000_000)
    file.write_bytes(bytes(len(content)))  # the final size and time, but nothing in it yet
    os.utime(file, times)
    two.sync.run()
    assert two.sync.view()["problem"] and "serper" not in two.saved()
    file.write_bytes(content)
    os.utime(file, times)
    two.sync.run()
    assert two.sync.view()["problem"] is None and "serper" in two.saved()


@pytest.mark.parametrize(
    "address,expected",
    [
        ("git@github.com-work:acme/shop.git", "github.com/acme/shop"),
        ("ssh://git@gitlab.com-me/acme/shop", "gitlab.com/acme/shop"),
        ("git@git.example-work.com:acme/shop.git", "git.example-work.com/acme/shop"),
        ("https://github.com-evil.example/acme/shop", "github.com-evil.example/acme/shop"),
    ],
)
def test_a_name_for_a_second_account_is_the_same_address(tmp_path, address, expected):
    write(tmp_path / ".git/config", f'[remote "origin"]\n\turl = {address}\n')
    assert gitinfo.remote(tmp_path) == expected
