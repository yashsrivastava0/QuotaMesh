"""Start at sign-in and in the background. No real systemctl, launchctl or server is started."""

from __future__ import annotations

import json
import os
import plistlib
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import agent_world
import pytest

from quotamesh import autostart
from quotamesh.lifecycle import process_lock

world = agent_world.world


@pytest.fixture
def system(world, monkeypatch):
    """A machine of the given kind whose system tools only write down what they were asked."""

    class System:
        def __init__(self):
            self.ran, self.spawned, self.code, self.tools = [], [], 0, True

        def kind(self, platform: str):
            monkeypatch.setattr(autostart.sys, "platform", platform)
            return self

    machine = System()
    monkeypatch.setattr(autostart, "_run", lambda args: machine.ran.append(args) or machine.code)
    monkeypatch.setattr(autostart.shutil, "which", lambda name: machine.tools and f"/bin/{name}")
    monkeypatch.setattr(autostart, "spawn", machine.spawned.append)
    monkeypatch.setattr(autostart, "_wait", lambda port, seconds: True)
    return machine.kind("linux")


linux_and_mac = pytest.mark.skipif(
    sys.platform == "win32", reason="writes files of macOS and Linux"
)


@linux_and_mac
def test_linux_uses_a_systemd_user_service(world, system):
    autostart.switch(True, 9100)
    unit = world.home / ".config/systemd/user/quotamesh.service"
    text = unit.read_text()
    assert f'ExecStart="{sys.executable}" "-P" "-m" "quotamesh" "start" "--no-browser"' in text
    assert '"--port" "9100"' in text and "Restart=on-failure" in text
    assert "StandardOutput=null" in text  # the sign-in link stays out of the journal
    assert f'Environment="QUOTAMESH_DATA_DIR={world.data}"' in text
    assert ["systemctl", "--user", "enable", "quotamesh.service"] in system.ran
    assert not any("start" in args or "--now" in args for args in system.ran)
    assert autostart.enabled() and autostart.how() == "a systemd user service"
    system.ran.clear()
    autostart.switch(False)
    assert ["systemctl", "--user", "disable", "quotamesh.service"] in system.ran
    assert not any("stop" in args for args in system.ran)  # a running one is left alone
    assert not unit.exists() and not autostart.enabled()


@linux_and_mac
@pytest.mark.parametrize("why", ["no systemctl", "no user session"])
def test_linux_without_systemd_uses_the_desktop_autostart(world, system, why):
    system.tools, system.code = why != "no systemctl", 1
    autostart.switch(True)
    entry = world.home / ".config/autostart/quotamesh.desktop"
    text = entry.read_text()
    assert "[Desktop Entry]" in text and "Type=Application" in text
    assert f"Exec=env QUOTAMESH_DATA_DIR={world.data}" in text
    assert "-P -m quotamesh service run --port 8787" in text
    assert not (world.home / ".config/systemd/user/quotamesh.service").exists()
    assert autostart.enabled() and autostart.how() == "your desktop's autostart"
    autostart.switch(False)
    autostart.switch(False)
    assert not entry.exists() and not autostart.enabled()


@linux_and_mac
def test_the_command_line_on_macos_uses_a_launch_agent_that_keeps_it_alive(world, system):
    system.kind("darwin")
    autostart.switch(True, 9100)
    path = world.home / "Library/LaunchAgents/io.github.yashsrivastava0.quotamesh.plist"
    entry = plistlib.loads(path.read_bytes())
    assert entry["ProgramArguments"][:4] == [sys.executable, "-P", "-m", "quotamesh"]
    assert entry["ProgramArguments"][-2:] == ["--port", "9100"]
    assert entry["RunAtLoad"] and entry["KeepAlive"] == {"SuccessfulExit": False}
    assert entry["EnvironmentVariables"]["QUOTAMESH_KEYCHAIN"] == "off"
    assert system.ran == []  # launchd reads it at the next sign-in
    assert autostart.enabled() and autostart.how() == "a launch agent"
    autostart.switch(False)
    assert not path.exists()


@linux_and_mac
def test_service_on_off_and_status(world, system):
    assert "Starts when you sign in: no" in world.run("service", "status").output
    result = world.run("service", "on", "--port", "9100")
    assert result.exit_code == 0 and "running on port 9100" in result.output
    assert ["systemctl", "--user", "start", "quotamesh.service"] in system.ran
    assert "yes, with a systemd user service" in world.run("service").output
    result = world.run("service", "off")
    assert "keeps running" in result.output and not autostart.enabled()
    assert world.run("service", "nonsense").exit_code == 2


@linux_and_mac
def test_service_on_starts_it_itself_where_the_system_cannot(world, system):
    system.tools = False
    assert world.run("service", "on").exit_code == 0
    assert system.spawned == [8787]


def test_service_on_says_when_the_computer_refuses(world, monkeypatch):
    def refuse(on, port):
        raise OSError

    monkeypatch.setattr(autostart, "switch", refuse)
    assert world.run("service", "on").exit_code == 2


class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"status": "ok"}, separators=(",", ":")).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def listening():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def test_running_means_our_data_is_held_and_the_port_answers(world, listening, monkeypatch):
    spawned = []
    monkeypatch.setattr(autostart, "spawn", spawned.append)
    assert autostart.answers(listening) and not autostart.running(listening)  # somebody else's
    with process_lock(world.data):
        assert autostart.running(listening)
        assert autostart.ensure_running(listening) and spawned == []
    assert not autostart.answers(1)


def test_it_is_started_once_and_waited_for(world, monkeypatch):
    spawned, answers = [], iter([False, True])
    monkeypatch.setattr(autostart, "spawn", spawned.append)
    monkeypatch.setattr(autostart, "running", lambda port: next(answers))
    assert autostart.ensure_running(9100) and spawned == [9100]
    monkeypatch.setattr(autostart, "running", lambda port: False)
    assert not autostart.ensure_running(9100, seconds=0)


def test_the_background_server_is_detached_and_silent(world, monkeypatch):
    calls = []
    monkeypatch.setattr(autostart.subprocess, "Popen", lambda args, **kw: calls.append((args, kw)))
    autostart.spawn(9100)
    [(arguments, options)] = calls
    assert arguments[1:4] == ["-P", "-m", "quotamesh"]
    assert arguments[4:] == ["start", "--no-browser", "--port", "9100"]
    assert options["stdout"] == options["stderr"] == autostart.subprocess.DEVNULL
    assert options["env"]["QUOTAMESH_DATA_DIR"] == str(world.data)
    assert Path(options["cwd"]) == world.home
    if sys.platform != "win32":
        assert options["start_new_session"]


def test_the_server_keeps_nothing_of_the_session_that_started_it(world, monkeypatch):
    calls = []
    monkeypatch.setattr(autostart.subprocess, "Popen", lambda args, **kw: calls.append(kw["env"]))
    gone = ["CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_ENV_FILE", "CODEX_SANDBOX"]
    gone += ["CODEX_THREAD_ID"]
    local = {"HTTP_PROXY": "http://127.0.0.1:5001", "https_proxy": "http://localhost:5002/"}
    local |= {"all_proxy": "socks5://[::1]:1080"}
    # Where the agents keep their settings, and what never goes through a proxy, stay.
    kept = ["CLAUDE_CONFIG_DIR", "CODEX_HOME", "NO_PROXY", "PATH", "MY_APP_SETTING"]
    for name in gone + kept:
        monkeypatch.setenv(name, "as-the-shell-has-it")
    for name, value in local.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.company.example:3128")
    autostart.spawn(9100)
    [env] = calls
    assert not set(env) & {*gone, *local}
    assert set(kept) <= set(env)
    assert env["HTTPS_PROXY"] == "http://proxy.company.example:3128"
    assert env["QUOTAMESH_DATA_DIR"] == str(world.data)


def test_a_person_without_a_coding_agent_keeps_a_local_proxy(world, monkeypatch):
    calls = []
    monkeypatch.setattr(autostart.subprocess, "Popen", lambda args, **kw: calls.append(kw["env"]))
    for name in list(os.environ):
        if name.upper().startswith(("CLAUDE", "CODEX")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:3128")
    autostart.spawn(9101)
    [env] = calls
    assert env["HTTP_PROXY"] == "http://127.0.0.1:3128"


def test_a_desktop_app_is_started_in_the_background_instead(world, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(autostart.subprocess, "Popen", lambda args, **kw: calls.append(args))
    monkeypatch.setattr(autostart, "in_app", lambda: True)
    monkeypatch.setattr(autostart, "in_mac_app", lambda: True)
    autostart.spawn(9100)
    assert calls[-1][:3] == ["/usr/bin/open", "-g", "-b"] and calls[-1][-1] == "--background"
    monkeypatch.setattr(autostart, "in_mac_app", lambda: False)
    monkeypatch.setattr(autostart.sys, "executable", str(tmp_path / "quotamesh-cli.exe"))
    if sys.platform != "win32":
        autostart.spawn(9100)
        assert calls[-1] == [str(tmp_path / "QuotaMesh.exe"), "--background"]
    assert autostart.saved_port(None) == 8787  # the apps always use it


def test_start_saves_its_port_for_the_other_commands(world, monkeypatch):
    monkeypatch.setattr("quotamesh.cli.run_server", lambda *_: None)
    monkeypatch.setattr("quotamesh.cli.require_port", lambda port: None)
    assert world.run("start", "--port", "9123", "--no-browser").exit_code == 0
    store = world.library().store
    assert autostart.saved_port(store) == 9123
    store.set_setting("port", "junk")
    assert autostart.saved_port(store) == 8787
