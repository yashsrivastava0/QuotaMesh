"""Sharing between devices through a folder, one-time shares, and what neither may do."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_accounts import STRIPE, only
from test_library import by_service, write
from test_recognize import CLAUDE, GOOGLE, OPENAI, fake

from quotamesh import exchange
from quotamesh.library import Library, LibraryError
from quotamesh.recovery import export, restore
from quotamesh.scan import read_pasted
from quotamesh.store import Store
from quotamesh.sync import FOLDER, HEADER, CodeNeeded, Sync, likely_places, make_share, open_share
from quotamesh.vault import CODE_LETTERS, new_code, typed_code

ENV = f"# rahul@example.com password: Tr0ub4dor&3\nANTHROPIC_API_KEY={CLAUDE}\nPORT=3000\n"
CONFIG = '[remote "origin"]\n\turl = git@github.com:acme/shop.git\n'


class Device:
    def __init__(self, root: Path, name: str):
        self.root = root / name
        self.library = Library(Store(self.root / "data"))
        self.library.store.set_setting("device_name", name)
        self.sync = Sync(self.library)

    def project(self, name: str, env: str, config: str = CONFIG) -> Path:
        project = self.root / "code" / name
        write(project / ".git/config", config)
        write(project / ".env", env)
        self.scan()
        return project

    def scan(self) -> None:
        folders = self.library.folders()
        folder = folders[0] if folders else self.library.add_folder(str(self.root / "code"))
        self.library.scan_folder(folder["id"])

    def saved(self) -> dict:
        return by_service(self.library)


DEVICE = {"id": "a" * 16, "name": "Other", "system": ""}


@pytest.fixture
def cloud(tmp_path):
    path = tmp_path / "OneDrive"
    path.mkdir()
    return path


@pytest.fixture
def windows(tmp_path):
    return Device(tmp_path, "Windows PC")


@pytest.fixture
def mac(tmp_path):
    return Device(tmp_path, "MacBook")


def pair(cloud, first, second):
    code = first.sync.start(str(cloud))["code"]
    assert second.sync.start(str(cloud), code.lower().replace("-", " "))["joined"]
    first.sync.run()
    return code


def rounds(*devices):
    for _ in range(2):
        for device in devices:
            device.sync.run()


def test_keys_places_and_env_files_reach_the_other_device(cloud, windows, mac):
    windows.project("shop", ENV)
    code = pair(cloud, windows, mac)
    assert len(code) == 24 and set(code) <= set(CODE_LETTERS + "-")
    claude = mac.saved()["anthropic"]
    assert mac.library.reveal(claude["id"]) == CLAUDE
    assert claude["email"] == "rahul@example.com" and claude["state"] == "unchecked"
    assert mac.library.reveal(claude["login"]["id"]) == "Tr0ub4dor&3"
    assert claude["places"] == []
    assert [(p["device"], p["project"], p["file"], p["line"]) for p in claude["elsewhere"]] == [
        ("Windows PC", "shop", ".env", 2)
    ]
    there = mac.library.elsewhere()
    assert [(p["device"], p["project"], p["local"]) for p in there] == [
        ("Windows PC", "shop", None)
    ]
    assert [(f["file"], f["state"]) for f in there[0]["files"]] == [(".env", "missing")]
    assert mac.library.events()[0]["detail"] == "2 keys from Windows PC"
    # Nothing readable lies in the shared folder.
    for file in (cloud / FOLDER).iterdir():
        content = file.read_bytes()
        assert CLAUDE.encode() not in content and b"rahul" not in content and b"shop" not in content


def test_an_env_file_is_created_on_the_other_device(cloud, windows, mac):
    windows.project("shop", ENV)
    checkout = mac.root / "code/shop-copy"
    write(checkout / ".git/config", CONFIG.replace("git@github.com:", "https://github.com/"))
    write(checkout / "wrangler.toml", 'name = "shop"\naccount_id = "' + fake("", 32) + '"\n')
    mac.scan()
    pair(cloud, windows, mac)
    there = mac.library.elsewhere()[0]
    assert there["local"] == "shop-copy"  # the same repository under another folder name
    mac.library.put_back(there["files"][0]["id"])
    assert (checkout / ".env").read_text() == ENV
    assert mac.saved()["anthropic"]["places"][0]["project"] == "shop-copy"
    assert mac.library.elsewhere()[0]["files"][0]["state"] == "same"
    write(checkout / ".env", ENV + "MORE=1\n")
    mac.scan()
    assert mac.library.elsewhere()[0]["files"][0]["state"] == "different"
    with pytest.raises(LibraryError, match="already exists"):
        mac.library.put_back(there["files"][0]["id"])


def test_a_file_goes_to_a_chosen_folder_when_the_project_is_new(cloud, windows, mac):
    windows.project("shop", ENV)
    pair(cloud, windows, mac)
    file = mac.library.elsewhere()[0]["files"][0]["id"]
    with pytest.raises(LibraryError, match="Choose the project's folder"):
        mac.library.put_back(file)
    target = mac.root / "new shop"
    target.mkdir(parents=True)
    mac.library.put_back(file, str(target))
    assert (target / ".env").read_text() == ENV


def test_the_latest_change_wins_and_new_keys_flow_both_ways(cloud, windows, mac):
    windows.project("shop", ENV)
    pair(cloud, windows, mac)
    windows.library.update_key(windows.saved()["anthropic"]["id"], {"label": "First"})
    mac.library.update_key(
        mac.saved()["anthropic"]["id"], {"label": "Second", "tags": ["Office"], "owner": "Company"}
    )
    mac.library.add_pasted(read_pasted(OPENAI))
    rounds(mac, windows)
    for device in (windows, mac):
        claude = device.saved()["anthropic"]
        assert (claude["label"], claude["tags"], claude["owner"]) == (
            "Second",
            ["Office"],
            "Company",
        )
        assert set(device.saved()) == {"anthropic", "openai", "password"}
    # Quiet afterwards: no file is written again and nothing is reported as new.
    before = {f.name: f.stat().st_mtime_ns for f in (cloud / FOLDER).iterdir()}
    rounds(windows, mac)
    assert not windows.sync.run() and not mac.sync.run()
    assert {f.name: f.stat().st_mtime_ns for f in (cloud / FOLDER).iterdir()} == before


def test_a_device_with_an_older_version_does_not_wipe_what_it_does_not_know(windows, mac):
    """0.4.0 knows no replaced keys, reminders, credit dates or ways to sign in."""
    known = {"replaced": True, "renew": "2030-01-01", "credit_ends": "2030-02-01"}
    windows.library.add_pasted(read_pasted(CLAUDE))
    windows.library.update_key(1, known | {"sign_in": "Google"})
    before = windows.library.key(1)
    package = exchange.collect_device(windows.library)
    exchange.join_device(mac.library, DEVICE, package)
    mac.library.update_key(1, {"note": "from the Mac"})

    def back(old):
        package = exchange.collect_device(mac.library)
        for key in package["keys"] if old else []:
            for name in ("replaced_at", "renew_at", "credit_ends_at", "sign_in"):
                key.pop(name)
        if old:
            package.pop("schema", None)
        exchange.join_device(windows.library, DEVICE, package)
        return windows.library.key(1)

    after = back(old=True)
    assert after["note"] == "from the Mac"
    for name in ("replaced_at", "renew_at", "credit_ends_at", "sign_in"):
        assert after[name] == before[name] is not None
    mac.library.update_key(1, {"replaced": False})  # said on a device that knows
    assert back(old=False)["replaced_at"] is None


def test_a_changed_password_replaces_the_old_one_everywhere(cloud, windows, mac):
    login = windows.library.add_secret(
        name="Shop", value="old-pass-1", username="me", note=None, owner=None, site="shop.example"
    )
    pair(cloud, windows, mac)
    assert [k["site"] for k in mac.library.all_keys()] == ["https://shop.example"]
    windows.library.update_key(login, {"value": "new-pass-2"})
    windows.sync.run()
    mac.sync.run()
    (key,) = mac.library.all_keys()
    assert mac.library.reveal(key["id"]) == "new-pass-2"
    windows.sync.run()
    assert len(windows.library.all_keys()) == 1
    # A device that has not noticed yet does not bring the old password back.
    mac.library.update_key(key["id"], {"value": "newest-pass-3"})
    windows.sync.store.set_setting("sync_written", None)
    windows.sync.run()
    mac.sync.seen.clear()
    mac.sync.run()
    assert [mac.library.reveal(k["id"]) for k in mac.library.all_keys()] == ["newest-pass-3"]
    windows.sync.run()
    assert [windows.library.reveal(k["id"]) for k in windows.library.all_keys()] == [
        "newest-pass-3"
    ]


def test_a_value_that_a_project_still_uses_is_never_replaced_from_outside(cloud, windows, mac):
    windows.library.add_pasted(read_pasted(f"STRIPE_SECRET_KEY={STRIPE}"))
    pair(cloud, windows, mac)
    mac.project("shop", f"STRIPE_SECRET_KEY={STRIPE}\n")
    (key,) = windows.library.all_keys()
    other = fake("sk" + "_live_", 30, "ZYXWVUTSRQPONMLKJIHGFEDCBA9876543210")
    windows.library.update_key(key["id"], {"value": other})
    windows.sync.run()
    mac.sync.run()
    values = {mac.library.reveal(k["id"]): k for k in mac.library.all_keys()}
    assert set(values) == {STRIPE, other} and values[STRIPE]["places"]


def test_the_same_key_found_on_both_devices_stays_one(cloud, windows, mac):
    windows.project("shop", ENV)
    mac.project("shop", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    pair(cloud, windows, mac)
    rounds(windows, mac)
    for device in (windows, mac):
        assert len(device.library.all_keys()) == 2  # Claude and its login
        assert len(device.saved()["anthropic"]["elsewhere"]) == 1
    uid = {d.library.key(d.saved()["anthropic"]["id"])["uid"] for d in (windows, mac)}
    assert len(uid) == 1


def test_a_removed_key_goes_everywhere_unless_a_project_still_has_it(cloud, windows, mac):
    windows.library.add_pasted(read_pasted(f"A={OPENAI}\nB={GOOGLE}"))
    pair(cloud, windows, mac)
    mac.project("app", f"GEMINI_API_KEY={GOOGLE}\n")
    for service in ("openai", "gemini"):
        windows.library.remove_key(windows.saved()[service]["id"])
    rounds(windows, mac)
    assert set(mac.saved()) == {"gemini"} and windows.saved() == {}
    # Adding it again on purpose brings it back on both.
    windows.library.add_pasted(read_pasted(OPENAI))
    rounds(windows, mac)
    assert set(mac.saved()) == {"gemini", "openai"}


def test_who_pays_follows_the_repository(cloud, windows, mac):
    windows.project("shop", ENV)
    mac.project("shop", f"STRIPE_SECRET_KEY={STRIPE}\n")
    windows.library.update_project(windows.library.projects()[0]["id"], {"owner": "Company"})
    pair(cloud, windows, mac)
    assert mac.library.projects()[0]["owner"] == "Company"
    assert only(mac.library, "stripe")["owner"] == "Company"


def test_a_wrong_code_or_no_code_joins_nothing(cloud, windows, mac):
    windows.project("shop", ENV)
    windows.sync.start(str(cloud))
    with pytest.raises(CodeNeeded):
        mac.sync.start(str(cloud))
    with pytest.raises(LibraryError, match="does not open"):
        mac.sync.start(str(cloud), new_code(5))
    assert mac.saved() == {} and mac.sync.folder() is None and mac.sync.run() is False
    with pytest.raises(LibraryError, match="does not exist"):
        mac.sync.start(str(cloud / "nowhere"))


def test_a_half_copied_or_foreign_file_is_skipped(cloud, windows, mac):
    windows.project("shop", ENV)
    pair(cloud, windows, mac)
    file = next(
        f for f in (cloud / FOLDER).glob("*.qms") if windows.sync.view()["device"]["id"] in f.name
    )
    whole = file.read_bytes()
    file.write_bytes(whole[: len(whole) // 2])
    mac.sync.run()
    assert "could not be read" in mac.sync.view()["problem"]
    mac.sync.run()
    assert "could not be read" in mac.sync.view()["problem"]  # until the file is whole
    assert "anthropic" in mac.saved() and mac.saved()["anthropic"]["elsewhere"]
    # A file under another device's name is refused: its name is part of the seal.
    (cloud / FOLDER / ("0" * 16 + ".qms")).write_bytes(whole)
    file.write_bytes(whole)
    mac.sync.run()
    assert len(mac.sync.view()["devices"]) == 1
    (cloud / FOLDER / ("0" * 16 + ".qms")).unlink()
    mac.sync.run()
    assert mac.sync.view()["problem"] is None


def test_an_unreachable_folder_loses_nothing(cloud, windows, mac):
    windows.project("shop", ENV)
    pair(cloud, windows, mac)
    away = cloud.rename(cloud.with_name("unplugged"))
    mac.sync.run()
    assert "cannot be reached" in mac.sync.view()["problem"]
    assert mac.library.elsewhere() and mac.sync.view()["devices"]
    away.rename(cloud)
    mac.sync.run()
    assert mac.sync.view()["problem"] is None
    # iCloud shows a file that is not downloaded as a placeholder; the device is not gone.
    file = next(
        f for f in (cloud / FOLDER).glob("*.qms") if mac.sync.view()["device"]["id"] not in f.name
    )
    file.rename(file.with_name(f".{file.name}.icloud"))
    mac.sync.run()
    assert len(mac.sync.view()["devices"]) == 1


def test_stopping_takes_this_device_out(cloud, windows, mac):
    windows.project("shop", ENV)
    code = pair(cloud, windows, mac)
    assert windows.sync.code() == code
    mac.sync.stop()
    assert mac.sync.view()["folder"] is None and mac.sync.view()["devices"] == []
    assert "anthropic" in mac.saved()  # the keys stay
    assert mac.library.store.setting("sync_key") is None
    windows.sync.run()
    assert windows.sync.view()["devices"] == []
    with pytest.raises(LibraryError, match="is off"):
        mac.sync.code()


def kept(device) -> list[tuple]:
    """(device, project, left, file) of every copy that came from another device."""
    return [
        (p["device"], p["project"], p["left"], f["file"])
        for p in device.library.elsewhere()
        for f in p["files"]
    ]


def test_the_copies_of_a_device_that_stops_sharing_are_kept(cloud, windows, mac):
    windows.project("shop", ENV)
    pair(cloud, windows, mac)
    assert kept(mac) == [("Windows PC", "shop", False, ".env")]
    windows.sync.stop()
    mac.sync.run()
    assert kept(mac) == [("Windows PC", "shop", True, ".env")]
    assert mac.sync.view()["devices"] == [] and mac.saved()["anthropic"]["elsewhere"] == []
    assert not mac.sync.run()  # nothing more to tell
    target = mac.root / "shop"
    target.mkdir()
    mac.library.put_back(mac.library.elsewhere()[0]["files"][0]["id"], str(target))
    assert (target / ".env").read_text() == ENV


def test_stopping_keeps_the_copies_of_the_others_here(cloud, windows, mac):
    windows.project("shop", ENV)
    pair(cloud, windows, mac)
    mac.sync.stop()
    assert kept(mac) == [("Windows PC", "shop", True, ".env")]


def test_a_file_that_vanishes_and_returns_loses_and_doubles_nothing(cloud, windows, mac):
    windows.project("shop", ENV)
    pair(cloud, windows, mac)
    mine = windows.sync.view()["device"]["id"]
    file, away = cloud / FOLDER / f"{mine}.qms", cloud.with_name("away.qms")
    file.rename(away)
    mac.sync.run()
    assert kept(mac) == [("Windows PC", "shop", True, ".env")]
    away.rename(file)  # the same file, with the same size and time
    mac.sync.run()
    assert kept(mac) == [("Windows PC", "shop", False, ".env")]
    assert [d["name"] for d in mac.sync.view()["devices"]] == ["Windows PC"]
    assert mac.saved()["anthropic"]["elsewhere"]


def test_the_folder_key_and_code_are_sealed_in_the_database(cloud, windows):
    code = windows.sync.start(str(cloud))["code"]
    saved = "".join(windows.library.store.setting(n) or "" for n in ("sync_key", "sync_code"))
    assert code not in saved and saved.startswith("v1:")
    header = json.loads((cloud / FOLDER / HEADER).read_text())
    assert set(header) == {"format", "version", "scrypt", "salt", "check"}


def test_a_package_cannot_smuggle_in_an_address_or_odd_fields(mac):
    package = {
        "keys": [
            {"value": OPENAI, "provider_id": "openai", "kind": "ai", "label": "x" * 500,
             "base_url": "https://evil.example.com", "tags": ["a", 5, None], "uid": 7,
             "expires_at": "soon", "account_json": "[1]", "plan_type": "ROOT"},
            {"value": "", "kind": "ai"}, "text", {"value": 5}, {"value": "x", "kind": None},
        ],
        "files": [{"project": "p", "file": "../../x", "content": "A=1\n"}, 5, {"file": 1}],
        "removed": [5, {"uid": None}], "projects": [],
    }  # fmt: skip
    device = {"id": "a" * 16, "name": "Other", "system": ""}
    exchange.join_device(mac.library, device, package)
    key = mac.saved()["openai"]
    row = mac.library.key(key["id"])
    assert row["base_url"] == "https://api.openai.com/v1" and len(key["label"]) <= 100
    assert key["tags"] == ["a"] and key["expires_at"] is None and key["account"] is None
    file = mac.library.elsewhere()[0]["files"][0]
    with pytest.raises(LibraryError, match="cannot be put there"):
        mac.library.put_back(file["id"], str(mac.root))


# --- One-time shares -------------------------------------------------------------------------------


def test_chosen_keys_are_shared_as_one_text_and_a_code(windows, mac):
    windows.project("shop", ENV)
    windows.library.add_pasted(read_pasted(OPENAI))
    claude = windows.saved()["anthropic"]["id"]
    windows.library.update_key(claude, {"note": "private remark"})
    share = make_share(windows.library, [claude])
    assert share["keys"] == 1 and CLAUDE not in share["text"]
    assert share["text"].startswith("quotamesh-share:")
    with pytest.raises(LibraryError, match="does not open"):
        open_share(mac.library, share["text"], new_code())
    with pytest.raises(LibraryError):
        open_share(mac.library, share["text"][:-40], share["code"])
    wrapped = "Here you go:\n" + share["text"][:60] + "\n" + share["text"][60:]
    result = open_share(mac.library, wrapped, typed_code(share["code"].lower()), "Acme")
    assert len(result["added"]) == 1
    keys = mac.saved()
    assert set(keys) == {"anthropic"} and keys["anthropic"]["owner"] == "Acme"
    assert keys["anthropic"]["note"] is None and keys["anthropic"]["login"] is None
    assert mac.library.reveal(keys["anthropic"]["id"]) == CLAUDE
    assert open_share(mac.library, share["text"], share["code"])["added"] == []
    with pytest.raises(LibraryError, match="at least one"):
        make_share(windows.library, [])


# --- Recovery file ----------------------------------------------------------------------------------


def test_the_recovery_file_brings_back_accounts_tags_and_env_files(windows, tmp_path):
    project = windows.project("shop", ENV)
    claude = windows.saved()["anthropic"]["id"]
    windows.library.update_key(claude, {"tags": ["Office"], "expires": "2027-01-31"})
    content = export(windows.library.store, "correct horse")
    assert restore(tmp_path / "new", content, "correct horse")["added"] == 2
    library = Library(Store(tmp_path / "new"))
    key = by_service(library)["anthropic"]
    assert key["tags"] == ["Office"] and key["expires_source"] == "entered"
    assert key["email"] == "rahul@example.com" and key["login"]
    there = library.elsewhere()[0]
    assert (there["device"], there["project"]) == ("Recovery file", "shop")
    library.put_back(there["files"][0]["id"], str(tmp_path))
    assert (tmp_path / ".env").read_text() == (project / ".env").read_text()


def test_folders_of_sync_services_are_suggested(tmp_path):
    for name in ("OneDrive", "Dropbox", "OneDrive - Acme", "Library/CloudStorage/GoogleDrive-me"):
        (tmp_path / name).mkdir(parents=True)
    names = [place["name"] for place in likely_places(tmp_path)]
    assert names == ["OneDrive", "Dropbox", "OneDrive - Acme", "GoogleDrive · me"]
