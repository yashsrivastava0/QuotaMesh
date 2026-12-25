"""Commands that need no running server, and their messages when something is wrong."""

import os
import signal
import socket
import subprocess
import sys
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from quotamesh.cli import app as cli
from quotamesh.cli import load_env_file, port_available
from quotamesh.demo import made_up


def test_version_does_not_open_storage(tmp_path, monkeypatch):
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "absent"))
    result = CliRunner().invoke(cli, ["--version"])
    assert result.exit_code == 0 and result.stdout.strip() == "0.5.0"
    assert not (tmp_path / "absent").exists()


def test_start_env_file_loads_only_provider_keys_without_printing_them(
    tmp_path, monkeypatch, capsys
):
    env = tmp_path / ".env"
    env.write_text(
        "GEMINI_API_KEY=gemini-private-value\nOTHER_SECRET=not-a-provider\n"
        "OPENAI_API_KEY=your_openai_api_key_here\nGROQ_API_KEY=groq-new-value\n",
        encoding="utf-8",
    )
    for name in ("GEMINI_API_KEY", "OTHER_SECRET", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "already-set")
    load_env_file(env)
    assert os.environ["GEMINI_API_KEY"] == "gemini-private-value"
    assert "OTHER_SECRET" not in os.environ and "OPENAI_API_KEY" not in os.environ
    assert os.environ["GROQ_API_KEY"] == "already-set"
    printed = capsys.readouterr().out
    assert "GEMINI_API_KEY" in printed and "private-value" not in printed


@pytest.mark.parametrize("command", ["start", "demo"])
def test_a_busy_port_is_refused_before_printing_a_link(command):
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        port = holder.getsockname()[1]
        assert not port_available(port)
        result = CliRunner().invoke(cli, [command, "--port", str(port), "--no-browser"])
    assert result.exit_code == 1
    assert "busy" in result.stdout and "bootstrap" not in result.stdout


def test_scan_counts_one_file_as_one_file_and_prints_no_value(tmp_path, monkeypatch):
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "data"))
    value = made_up("gsk_", 52)
    (tmp_path / "work").mkdir()
    (tmp_path / "work/.env").write_text(f"GROQ_API_KEY={value}\n", encoding="utf-8")
    result = CliRunner().invoke(cli, ["scan", str(tmp_path / "work")])
    assert result.exit_code == 0
    assert "1 key in 1 file, 1 new" in result.stdout and value not in result.stdout


def test_the_demo_deletes_its_folder_when_a_signal_stops_it(monkeypatch):
    seen = {}

    def create_demo(directory, port):
        seen["folder"] = directory
        state = SimpleNamespace(demo_folder=directory / "Projects", bootstrap_token="token")
        return SimpleNamespace(state=state)

    def unhandled(*_):
        raise AssertionError("the demo did not take over this signal")

    monkeypatch.setattr("quotamesh.demo.create_demo", create_demo)
    monkeypatch.setattr("quotamesh.cli.require_port", lambda port: None)
    # A server repeats the signal that stopped it, after it has shut down.
    monkeypatch.setattr("quotamesh.cli.run_server", lambda *_: signal.raise_signal(signal.SIGTERM))
    names = [name for name in ("SIGTERM", "SIGBREAK") if hasattr(signal, name)]
    before = {name: signal.signal(getattr(signal, name), unhandled) for name in names}
    try:
        result = CliRunner().invoke(cli, ["demo", "--no-browser"])
    finally:
        for name, handler in before.items():
            signal.signal(getattr(signal, name), handler)
    assert result.exit_code == 0, result.exception
    assert not seen["folder"].exists()


def test_help_lists_the_current_commands_only():
    result = CliRunner().invoke(cli, ["--help"])
    assert result.exit_code == 0
    names = ("start", "open", "scan", "list", "check", "run", "backup", "restore", "key", "demo")
    for name in names:
        assert name in result.stdout
    for name in ("doctor", "profile", "import-env", "fake-upstream"):
        assert name not in result.stdout


def test_open_explains_a_server_that_is_not_running(tmp_path, monkeypatch):
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(cli, ["open"])
    assert result.exit_code == 1 and "quotamesh start" in result.stdout


def test_the_commands_start_without_the_server():
    """Its packages take half a second to load, which is long before every commit."""
    heavy = "{'fastapi','httpx','uvicorn','keyring'}"
    code = f"import sys, quotamesh.cli; sys.exit(bool({heavy} & set(sys.modules)))"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_a_crash_never_prints_values():
    assert cli.pretty_exceptions_show_locals is False
