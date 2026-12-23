"""Commands that need no running server, and their messages when something is wrong."""

import os
import socket

import pytest
from typer.testing import CliRunner

from quotamesh.cli import app as cli
from quotamesh.cli import load_env_file, port_available


def test_version_does_not_open_storage(tmp_path, monkeypatch):
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "absent"))
    result = CliRunner().invoke(cli, ["--version"])
    assert result.exit_code == 0 and result.stdout.strip() == "0.2.0"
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


def test_help_lists_the_current_commands_only():
    result = CliRunner().invoke(cli, ["--help"])
    assert result.exit_code == 0
    for name in ("start", "open", "scan", "list", "backup", "restore", "key", "demo"):
        assert name in result.stdout
    for name in ("doctor", "profile", "import-env", "fake-upstream"):
        assert name not in result.stdout


def test_open_explains_a_server_that_is_not_running(tmp_path, monkeypatch):
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(cli, ["open"])
    assert result.exit_code == 1 and "quotamesh start" in result.stdout
