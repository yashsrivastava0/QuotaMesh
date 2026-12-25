"""The desktop app around the dashboard, apart from the native windows themselves.

``scripts/mac_app_smoke.py`` and ``scripts/windows_app_smoke.py`` drive the real apps.
"""

import os
import plistlib
import socket
import stat
import time

import httpx
import pytest
from test_library_api import client_for

from quotamesh import autostart
from quotamesh.app import create_app
from quotamesh.demo import made_up
from quotamesh.desktop import STOP_SECONDS, DesktopApp, DesktopError, Service, VaultLocked
from quotamesh.library import Library
from quotamesh.lifecycle import process_lock
from quotamesh.recovery import export, restore
from quotamesh.scan import likely_folders
from quotamesh.store import Store


class FakeShell:
    system = "windows"

    def __init__(self, folder=None, save=None):
        self.folder, self.save, self.copied, self.asked = folder, save, [], 0
        self.secret = []

    def choose_folder(self):
        return self.folder

    def choose_save_file(self, name):
        assert name.startswith("quotamesh-recovery-") and name.endswith(".qmr")
        return self.save

    def copy(self, text, *, secret=False):
        self.copied.append(text)
        self.secret.append(secret)

    def restore(self):
        self.asked += 1


class FakeApp(DesktopApp):
    """An app whose main thread is whichever thread asks."""

    def __init__(self, port, data_dir, chosen=None, background=False):
        super().__init__(FakeShell(), background)
        self.service = Service(FakeShell(), port, data_dir)
        self.chosen, self.told, self.events, self.ready = chosen, [], [], True

    def later(self, work):
        work()

    def in_background(self, work):
        work()

    def tell(self, title, text):
        self.told.append(title)
        self.last = text

    def offer_restore(self, text):
        return True

    def ask_recovery_file(self):
        return self.chosen

    def show(self):
        self.window = self.window or "window"
        self.events.append("show")

    def reload(self):
        self.events.append("reload")

    def loading(self):
        return not self.ready

    def execute(self, script):
        self.events.append(script)

    def leave(self):
        self.events.append("leave")


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    for name in (
        "Desktop/shop",
        "Developer/api",
        "Library/Secret",
        "Pictures/a",
        ".config/b",
        "go/c",
    ):
        (folder / name).mkdir(parents=True)
        (folder / name / ".env").write_text(f"APP_PASSWORD={made_up('', 20)}\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("USERPROFILE", str(folder))
    return folder


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_only_folders_that_may_hold_projects_are_chosen(home):
    assert [folder.name for folder in likely_folders(home)] == ["Desktop", "Developer"]
    assert likely_folders(home / "absent") == []


def test_folders_that_windows_keeps_in_onedrive_are_found(tmp_path):
    for name in ("AppData/x", "Videos", "OneDrive/Desktop", "OneDrive/Pictures", "Projects"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "OneDrive - Shop Ltd/Documents").mkdir(parents=True)
    assert [folder.relative_to(tmp_path).as_posix() for folder in likely_folders(tmp_path)] == [
        "OneDrive/Desktop",
        "OneDrive - Shop Ltd/Documents",
        "Projects",
    ]


def test_the_usual_folders_are_added_once(home, tmp_path):
    library = Library(Store(tmp_path / "data"))
    assert library.add_usual_folders(home) == 2
    for folder in library.folders():
        library.remove_folder(folder["id"])
    assert library.add_usual_folders(home) == 0 and not library.folders()


def test_folders_chosen_earlier_are_respected(home, tmp_path):
    library = Library(Store(tmp_path / "data"))
    library.add_folder(str(home / "Developer"))
    assert library.add_usual_folders(home) == 0
    assert [f["path"] for f in library.folders()] == [str((home / "Developer").resolve())]


def test_a_folder_that_may_not_be_opened_keeps_its_keys(home, tmp_path, monkeypatch):
    library = Library(Store(tmp_path / "data"))
    identifier = library.add_folder(str(home / "Desktop"))["id"]
    library.scan_folder(identifier)
    real = os.scandir

    def refuse(path):
        if str(path) == str((home / "Desktop").resolve()):
            raise PermissionError(1, "Operation not permitted")
        return real(path)

    with monkeypatch.context() as patch:
        patch.setattr("quotamesh.library.os.scandir", refuse)
        assert library.scan_folder(identifier)["files"] == 0
    folder = library.folders()[0]
    assert folder["exists"] and "may not open" in folder["problem"]
    assert not any(place["gone"] for key in library.all_keys() for place in key["places"])
    library.scan_folder(identifier)
    assert library.folders()[0]["problem"] is None


def test_the_service_starts_signs_in_finds_keys_and_stops(home, tmp_path):
    shell = FakeShell()
    service = Service(shell, free_port(), tmp_path / "data")
    service.start()
    try:
        with httpx.Client(follow_redirects=True, trust_env=False) as client:
            assert "QuotaMesh" in client.get(service.link()).text
            state = client.get(service.origin + "/api/state").json()
            assert state["desktop"] and len(state["folders"]) == 2
        with pytest.raises(DesktopError, match="already running"):
            Service(shell, free_port(), tmp_path / "data").start()
    finally:
        service.stop()
    assert not service.running
    with process_lock(tmp_path / "data"):  # released, so the next start works
        pass


def test_an_open_window_does_not_delay_quitting(tmp_path):
    service = Service(FakeShell(), free_port(), tmp_path)
    service.start()
    with httpx.Client(follow_redirects=True, trust_env=False) as client:
        client.get(service.link())
        with client.stream("GET", service.origin + "/events") as feed:
            lines = feed.iter_lines()
            assert next(lines) == "event: refresh"
            began = time.monotonic()
            service.stop()
            assert time.monotonic() - began < STOP_SECONDS
            assert not any("activity" in line for line in lines)  # it ended properly


def test_a_busy_port_is_explained_and_not_replaced(tmp_path):
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        port = holder.getsockname()[1]
        with pytest.raises(DesktopError, match=f"port {port}"):
            Service(FakeShell(), port, tmp_path).start()


def test_a_lost_vault_key_offers_the_recovery_file(tmp_path):
    Store(tmp_path).close()
    (tmp_path / "vault.key").unlink()
    with pytest.raises(VaultLocked, match="recovery file"):
        Service(FakeShell(), free_port(), tmp_path).start()


async def test_native_actions_need_the_app_and_its_signed_in_window(tmp_path):
    app = create_app(tmp_path, allow_test_host=True)
    async with client_for(app) as client:
        app.state.desktop = FakeShell(folder="/somewhere")
        key = {"Authorization": "Bearer " + app.state.cli_key}
        assert (await client.post("/api/desktop/folder", headers=key)).status_code == 401
        await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
        assert (await client.post("/api/desktop/folder")).json() == {"path": "/somewhere"}
        app.state.desktop = None
        assert (await client.post("/api/desktop/folder")).status_code == 404
        assert (await client.get("/api/state")).json()["desktop"] is False


async def test_the_window_can_ask_for_a_recovery_file(tmp_path):
    app = create_app(tmp_path, allow_test_host=True)
    shell = app.state.desktop = FakeShell()
    async with client_for(app) as client:
        await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
        assert (await client.get("/api/state")).json()["desktop"] == "windows"
        assert (await client.post("/api/desktop/restore")).json() == {"asking": True}
    assert shell.asked == 1


async def test_copy_uses_the_native_clipboard_and_never_returns_the_value(tmp_path):
    app = create_app(tmp_path, allow_test_host=True)
    value = made_up("", 24)
    shell = app.state.desktop = FakeShell()
    async with client_for(app) as client:
        await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
        saved = await client.post("/api/secrets", json={"name": "Mail", "value": value})
        reply = await client.post(f"/api/desktop/keys/{saved.json()['added'][0]}/copy")
        some = await client.post("/api/desktop/env", json={"ids": saved.json()["added"]})
        await client.post("/api/desktop/copy", json={"text": "a share"})
        await client.post("/api/desktop/copy", json={"text": "A=1", "secret": True})
    assert shell.copied == [value, f"MAIL={value}\n", "a share", "A=1"]
    assert shell.secret == [
        True,
        True,
        False,
        True,
    ]  # keys leave the clipboard again after a minute
    assert value not in reply.text + some.text


async def test_a_recovery_file_counts_only_once_it_is_on_disk(tmp_path):
    app = create_app(tmp_path / "data", allow_test_host=True)
    shell = app.state.desktop = FakeShell()
    value, body = made_up("", 24), {"passphrase": "correct horse"}
    url = "/api/desktop/recovery"

    async def saved_at():
        return (await client.get("/api/state")).json()["settings"]["recovery_saved_at"]

    async with client_for(app) as client:
        await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
        await client.post("/api/secrets", json={"name": "Mail", "value": value})
        assert (await client.post(url, json=body)).json() == {"saved": False}
        assert await saved_at() is None
        shell.save = tmp_path / "absent" / "file.qmr"
        assert (await client.post(url, json=body)).status_code == 400
        assert await saved_at() is None
        shell.save = tmp_path / "file.qmr"
        assert (await client.post(url, json={"passphrase": "short"})).status_code == 400
        assert (await client.post(url, json=body)).json() == {"saved": True}
        assert await saved_at()
    if os.name != "nt":
        assert stat.S_IMODE(shell.save.stat().st_mode) == 0o600
    content = shell.save.read_bytes()
    assert value.encode() not in content
    assert restore(tmp_path / "other", content, "correct horse")["added"] == 1


async def test_an_older_recovery_file_survives_a_save_that_fails(tmp_path, monkeypatch):
    app = create_app(tmp_path / "data", allow_test_host=True)
    shell = app.state.desktop = FakeShell(save=tmp_path / "file.qmr")
    shell.save.write_bytes(b"the older file")

    async with client_for(app) as client:
        await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
        monkeypatch.setattr(os, "fsync", lambda _: (_ for _ in ()).throw(OSError("disk is full")))
        url, body = "/api/desktop/recovery", {"passphrase": "correct horse"}
        assert (await client.post(url, json=body)).status_code == 400
        state = (await client.get("/api/state")).json()
    assert state["settings"]["recovery_saved_at"] is None
    assert shell.save.read_bytes() == b"the older file" and not list(tmp_path.glob("*.tmp"))


def test_open_at_login_in_the_mac_app(tmp_path, monkeypatch):
    monkeypatch.setattr(autostart, "in_mac_app", lambda: True)
    monkeypatch.setattr(autostart.Path, "home", lambda: tmp_path)
    assert autostart.supported() and not autostart.enabled()
    autostart.switch(True)
    entry = plistlib.loads(autostart.agent_file().read_bytes())
    assert entry["RunAtLoad"] and entry["ProgramArguments"][-1] == "--background"
    assert autostart.BUNDLE_ID in entry["ProgramArguments"] and autostart.enabled()
    autostart.switch(False)
    autostart.switch(False)
    assert not autostart.enabled()


def test_start_with_windows_opens_the_app_and_not_its_commands(tmp_path, monkeypatch):
    monkeypatch.setattr(autostart, "in_app", lambda: True)
    monkeypatch.setattr(autostart.sys, "executable", str(tmp_path / "quotamesh-cli.exe"))
    assert autostart.command() == f'"{tmp_path / "QuotaMesh.exe"}" --background'


def locked_vault(folder):
    """Data whose master key is lost, and a recovery file for it."""
    store = Store(folder)
    typed = {"username": None, "note": None, "owner": None}
    Library(store).add_secret(name="Mail", value=made_up("", 24), **typed)
    file = folder.parent / "keys.qmr"
    file.write_bytes(export(store, "correct horse"))
    store.close()
    (folder / "vault.key").unlink()
    return file


def test_the_app_restores_shows_its_window_and_runs_menu_commands(home, tmp_path):
    file = locked_vault(tmp_path / "data")
    app = FakeApp(free_port(), tmp_path / "data", (file, "correct horse"))
    app.start()
    try:
        assert app.told == ["Your keys are restored"] and app.events == ["show"]
        assert app.last == "QuotaMesh can open all your saved keys again."
        app.ready = False
        app.page("QM.addKey()")
        assert "QM.addKey()" not in app.events
        app.loaded()
        app.loaded()
        assert app.events == ["show", "show", "QM.addKey()"]
        assert app.ours(app.service.link()) and app.ours("about:blank")
        assert not app.ours(app.service.origin + ".example.com/")
        assert not app.ours("https://example.com/")
        app.chosen = (file, "wrong horse!")
        assert app.restore() and app.told[-1] == "Nothing was restored"
        assert app.service.running and app.events[-1] == "reload"
    finally:
        app.service.stop()


def test_a_locked_app_leaves_when_no_file_is_chosen(tmp_path):
    locked_vault(tmp_path / "data")
    app = FakeApp(free_port(), tmp_path / "data")
    app.start()
    assert app.events == ["leave"] and not app.service.running


def test_an_app_opened_at_login_has_no_window(home, tmp_path):
    app = FakeApp(free_port(), tmp_path / "data", background=True)
    app.start()
    app.service.stop()
    assert app.events == [] and app.window is None


def test_a_recovery_file_brings_a_locked_app_back(tmp_path):
    content = locked_vault(tmp_path / "data").read_bytes()
    service = Service(FakeShell(), free_port(), tmp_path / "data")
    with pytest.raises(VaultLocked):
        service.start()
    service.stop()  # as the app does before it restores
    assert restore(service.data_dir, content, "correct horse")["unlocked"]
    service.start()
    try:
        assert len(service.app.state.library.all_keys()) == 1
        service.stop()
        service.start()  # the same service can start again
        assert service.running
    finally:
        service.stop()
