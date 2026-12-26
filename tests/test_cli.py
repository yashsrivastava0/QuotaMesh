"""Commands that need no running server, and their messages when something is wrong."""

import json
import os
import signal
import socket
import threading
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from quotamesh import __version__
from quotamesh.app import create_app
from quotamesh.check import Result
from quotamesh.cli import app as cli
from quotamesh.cli import holds_key, load_env_file, port_available
from quotamesh.demo import made_up
from quotamesh.library import Library
from quotamesh.lifecycle import process_lock
from quotamesh.scan import read_pasted
from quotamesh.security import server_proof
from quotamesh.store import Store


def test_version_does_not_open_storage(tmp_path, monkeypatch):
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "absent"))
    result = CliRunner().invoke(cli, ["--version"])
    assert result.exit_code == 0 and result.stdout.strip() == __version__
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
    for name in ("start", "open", "demo", "scan", "add", "list", "check", "projects", "owner"):
        assert name in result.stdout
    for name in ("connect", "undo", "status", "doctor", "backup", "restore", "key"):
        assert name in result.stdout
    for name in ("profile", "import-env", "fake-upstream"):
        assert name not in result.stdout


def test_open_explains_a_server_that_is_not_running(tmp_path, monkeypatch):
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(cli, ["open"])
    assert result.exit_code == 1 and "quotamesh start" in result.stdout


def run(*arguments, **options):
    return CliRunner().invoke(cli, list(arguments), **options)


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def shop(tmp_path, monkeypatch):
    """One scanned project with a Claude key, which can be connected, and a Serper key."""
    data = tmp_path / "data"
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(data))
    claude = made_up("sk-ant-" + "api03-", 93) + "AA"
    serper = made_up("", 40, "abcdef0123456789")
    env = tmp_path / "work/shop/.env"
    env.parent.mkdir(parents=True)
    text = f"PORT=3000\nANTHROPIC_API_KEY={claude} # support\nSERPER_API_KEY={serper}\n"
    env.write_bytes(text.encode())
    assert run("scan", str(tmp_path / "work")).exit_code == 0
    return SimpleNamespace(data=data, env=env, secrets=(claude, serper), original=text.encode())


def assert_private(shop, *results):
    for result in results:
        for value in shop.secrets:
            assert value not in result.output


def test_reading_commands_create_nothing_before_the_first_scan(tmp_path, monkeypatch):
    data = tmp_path / "absent"
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(data))
    welcome = run()
    assert welcome.exit_code == 0
    assert __version__ in welcome.output and "quotamesh demo" in welcome.output
    assert "quotamesh start" in welcome.output
    facts = json.loads(run("status", "--json").output)
    assert facts["initialized"] is False and facts["running"] is False
    assert json.loads(run("list", "--json").output) == []
    assert json.loads(run("projects", "--json").output) == []
    for command in (["status"], ["list"], ["projects"], ["check"]):
        assert run(*command).exit_code == 0
    assert run("doctor", "--port", str(free_port())).exit_code == 0
    for command in (["scan"], ["backup", str(tmp_path / "x.qm")], ["owner", "a", "b"]):
        assert run(*command).exit_code == 1
    assert not data.exists()


def test_the_overview_counts_what_is_saved_and_says_what_needs_attention(shop):
    result = run()
    assert result.exit_code == 0, result.output
    assert "Not running" in result.output and "without an owner: shop" in result.output
    assert "No recovery file yet" in result.output
    facts = json.loads(run("status", "--json").output)
    assert facts["keys"] == {"total": 2, "states": {"unchecked": 2}}
    assert facts["projects"] == {"total": 1, "connected": 0, "without_owner": 1}
    assert_private(shop, result, run("status"))


def test_list_filters_by_state_and_owner_and_prints_json_without_values(shop):
    assert run("owner", "SHOP", "Mine").exit_code == 0
    result = run("list", "--json", "--owner", "mine", "--state", "Not checked")
    rows = json.loads(result.output)
    assert {row["service"] for row in rows} == {"anthropic", "serper"}
    assert rows[0]["used_in"] == ["shop"] and rows[0]["preview"]
    assert json.loads(run("list", "--json", "--owner", "none").output) == []
    assert json.loads(run("list", "--json", "--state", "rejected").output) == []
    assert run("list", "--state", "broken").exit_code == 1
    projects = run("projects", "--json")
    assert json.loads(projects.output)[0]["owner"] == "Mine"
    table = run("list")
    assert "\x1b" not in table.output and "Used in" in table.output
    assert_private(shop, result, projects, table)


def test_add_reads_a_pasted_key_and_refuses_one_on_the_command_line(tmp_path, monkeypatch):
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "data"))
    value = made_up("gsk_", 52)
    for arguments in (["add", value], ["add", "--value=" + value]):
        refused = run(*arguments)
        assert refused.exit_code == 1 and value not in refused.output
    assert run("add", input="\n").exit_code == 1
    assert not (tmp_path / "data").exists()
    result = run("add", "--owner", "Mine", input=f"GROQ_API_KEY={value}\n")
    assert result.exit_code == 0 and "Saved 1 key" in result.output, result.output
    assert value not in result.output
    again = run("add", input=value)
    assert "Already saved 1 key" in again.output
    [key] = json.loads(run("list", "--json").output)
    assert key["owner"] == "Mine"


def test_connect_shows_masked_lines_asks_first_and_undo_restores_the_file(shop, tmp_path):
    ownerless = run("connect", "shop")
    assert ownerless.exit_code == 1 and "quotamesh owner" in ownerless.output
    run("owner", "shop", "Mine")
    unsaved = run("connect", "shop", "--yes")
    assert unsaved.exit_code == 1 and "quotamesh backup" in unsaved.output
    assert shop.env.read_bytes() == shop.original
    assert run("backup", str(tmp_path / "r.qm"), input="passphrase\npassphrase\n").exit_code == 0

    declined = run("connect", "shop", input="n\n")
    assert declined.exit_code == 1 and "Nothing was changed" in declined.output
    assert "http://127.0.0.1:8787/px/anthropic" in declined.output
    assert shop.env.read_bytes() == shop.original

    connected = run("connect", "shop", "--yes")
    assert connected.exit_code == 0, connected.output
    changed = shop.env.read_text(encoding="utf-8")
    token = changed.split("ANTHROPIC_API_KEY=")[1].split()[0]
    assert token != shop.secrets[0] and token not in connected.output
    assert "already connected" in run("connect", "shop").output

    kept = run("undo", "shop", input="n\n")
    assert kept.exit_code == 1 and shop.env.read_text(encoding="utf-8") == changed
    undone = run("undo", "shop", "--yes")
    assert undone.exit_code == 0, undone.output
    assert shop.env.read_bytes() == shop.original
    assert token not in kept.output + undone.output
    assert "nothing to undo" in run("undo", "shop").output
    assert_private(shop, unsaved, declined, connected, kept, undone)


def test_an_unknown_project_or_key_gets_one_clear_line(shop):
    for command in (["connect", "nowhere"], ["undo", "nowhere"], ["owner", "nowhere", "x"]):
        result = run(*command)
        assert result.exit_code == 1 and "quotamesh projects" in result.output
        assert isinstance(result.exception, SystemExit)
    assert run("check", "nothing").exit_code == 1
    serper = run("check", "serper")
    assert serper.exit_code == 1 and "cannot be checked" in serper.output


def answer(monkeypatch, state, reason=None):
    async def check_key(client, service, secret, username=None, **options):
        return Result(state, reason)

    monkeypatch.setattr("quotamesh.check.check_key", check_key)


def test_check_runs_here_when_nothing_else_holds_the_data_folder(shop, monkeypatch):
    answer(monkeypatch, "rejected", "auth")
    result = run("check")
    assert result.exit_code == 0, result.output
    assert "Rejected" in result.output and "1 to look at" in result.output
    [key] = json.loads(run("list", "--json", "--state", "rejected").output)
    assert key["service"] == "anthropic"
    assert "quotamesh list --state rejected" in run().output
    assert_private(shop, result)


def serve(monkeypatch, shop):
    """The app a running `quotamesh start` would have, reached without a socket."""
    server = create_app(shop.data)
    server.state.lock_held = True
    auth = {"Authorization": "Bearer " + server.state.local_key}
    monkeypatch.setattr(
        "quotamesh.cli.local_client",
        lambda port: TestClient(server, base_url=f"http://127.0.0.1:{port}", headers=auth),
    )
    return server


def test_commands_go_through_a_running_server(shop, monkeypatch):
    server = serve(monkeypatch, shop)
    answer(monkeypatch, "working")

    def not_here(*_, **__):
        raise AssertionError("a running server must do this itself")

    monkeypatch.setattr("quotamesh.cli.create_app", not_here)
    monkeypatch.setattr("quotamesh.wiring.plan_replace", not_here)
    with process_lock(shop.data):
        assert "Running at http://127.0.0.1:8787" in run("status").output
        assert run("owner", "shop", "Mine").exit_code == 0
        checked = run("check", "claude")
        assert checked.exit_code == 0 and "1 working" in checked.output, checked.output
        value = made_up("gsk_", 52)
        added = run("add", "--owner", "Mine", input=value)
        assert added.exit_code == 0 and "Saved 1 key" in added.output, added.output
        server.state.store.set_setting("recovery_saved_at", "2999-01-01T00:00:00+00:00")
        connected = run("connect", "shop", "--yes")
        assert connected.exit_code == 0, connected.output
        assert shop.env.read_bytes() != shop.original
        assert run("undo", "shop", "--yes").exit_code == 0
        assert shop.env.read_bytes() == shop.original
    assert value not in added.output
    assert_private(shop, checked, added, connected)


def test_nothing_is_written_for_a_server_on_another_port(shop, monkeypatch):
    Library(Store(shop.data)).update_project(2, {"owner": "Mine"})

    class Silent:
        def get(self, path):
            return SimpleNamespace(status_code=404)

        def close(self):
            pass

    monkeypatch.setattr("quotamesh.cli.local_client", lambda port: Silent())
    with process_lock(shop.data):
        for command in (["connect", "shop", "--yes"], ["check"]):
            result = run(*command)
            assert result.exit_code == 1 and "--port" in result.output, result.output
        assert "not on port 8787" in run("status").output
    assert shop.env.read_bytes() == shop.original


def test_doctor_warns_without_failing_and_fails_on_a_taken_port(shop):
    result = run("doctor", "--port", str(free_port()))
    assert result.exit_code == 0, result.output
    assert "Vault opens" in result.output and "WARN  No recovery file yet" in result.output
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        taken = run("doctor", "--port", str(holder.getsockname()[1]))
    assert taken.exit_code == 1 and "FAIL" in taken.output
    (shop.data / "vault.key").unlink()
    locked = run("doctor", "--port", str(free_port()))
    assert locked.exit_code == 1 and "quotamesh restore" in locked.output


def test_expected_failures_have_no_traceback(shop, tmp_path):
    missing = run("scan", str(tmp_path / "nowhere"))
    assert missing.exit_code == 1 and "does not exist" in missing.output
    (shop.data / "vault.key").unlink()
    for command in (["list"], ["status"], [], ["check"]):
        result = run(*command)
        assert result.exit_code == 1 and isinstance(result.exception, SystemExit)
        assert "quotamesh restore" in result.output


def test_the_local_key_goes_only_to_a_server_that_proves_it_holds_it(shop, monkeypatch):
    server = create_app(shop.data)
    web = TestClient(server, base_url="http://127.0.0.1:8787")
    key = server.state.local_key
    challenge = "0123456789abcdef" * 2
    assert web.get("/health").json() == {"status": "ok"}
    assert web.get("/health", params={"challenge": "not hex"}).json() == {"status": "ok"}
    proof = web.get("/health", params={"challenge": challenge}).json()["proof"]
    assert proof == server_proof(key, challenge, 8787)
    # A program on another port cannot pass the real server's answer off as its own.
    assert proof != server_proof(key, challenge, 9000)
    monkeypatch.setattr(
        "quotamesh.cli.httpx.get", lambda url, params, **_: web.get(url, params=params)
    )
    assert holds_key(8787, key)
    assert not holds_key(8787, "another-key")


def test_another_program_on_the_port_receives_no_key_and_no_paste(shop):
    """It answers every request with 200, as an imitation would."""
    seen: list[str] = []

    class Imitation(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(f"{self.requestline}\n{self.headers}")
            body = b'{"status": "ok", "proof": "0"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            seen.append(f"{self.requestline}\n{self.headers}")
            self.do_GET()

        def log_message(self, *_):
            pass

    Store(shop.data).gateway_key()
    secret = (shop.data / "gateway-key").read_text(encoding="utf-8").strip()
    value = made_up("gsk_", 52)
    with TCPServer(("127.0.0.1", 0), Imitation) as imitation:
        thread = threading.Thread(target=imitation.serve_forever, daemon=True)
        thread.start()
        port = str(imitation.server_address[1])
        try:
            with process_lock(shop.data):
                added = run("add", "--port", port, input=value)
                status = run("status", "--port", port)
            opened = run("open", "--port", port)
        finally:
            imitation.shutdown()
    assert added.exit_code == 1 and "--port" in added.output, added.output
    assert "not on port" in status.output
    assert opened.exit_code == 1 and "did not prove" in opened.output, opened.output
    assert seen, "the imitation was asked to prove itself"
    assert all(secret not in request and value not in request for request in seen)
    assert all("Authorization" not in request for request in seen)


def test_a_server_replaced_just_before_the_send_receives_no_key_and_no_paste(shop):
    """It proves itself twice, before and after the paste, then another program answers."""
    Store(shop.data).gateway_key()
    secret = (shop.data / "gateway-key").read_text(encoding="utf-8").strip()
    value = made_up("gsk_", 52)
    states: list[str] = []
    seen: list[str] = []  # what reached the imitation

    class Replaced(BaseHTTPRequestHandler):
        def reply(self, body):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path, _, challenge = self.path.partition("?challenge=")
            if len(states) == 2:
                seen.append(f"{self.requestline}\n{self.headers}")
                self.reply(b'{"status": "ok", "proof": "0"}')
            elif path == "/health":
                proof = server_proof(secret, challenge, self.server.server_address[1])
                self.reply(json.dumps({"status": "ok", "proof": proof}).encode())
            else:
                states.append(path)  # set before replying: the next request meets the imitation
                self.reply(b"{}")

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append(f"{self.requestline}\n{self.headers}{body.decode()}")
            self.reply(b"{}")

        def log_message(self, *_):
            pass

    with TCPServer(("127.0.0.1", 0), Replaced) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with process_lock(shop.data):
                added = run("add", "--port", str(server.server_address[1]), input=value)
        finally:
            server.shutdown()
    assert states == ["/api/state", "/api/state"]
    assert added.exit_code == 1 and "did not prove" in added.output, added.output
    assert isinstance(added.exception, SystemExit) and value not in added.output
    assert len(seen) == 1 and seen[0].startswith("GET /health?challenge="), len(seen)
    assert secret not in seen[0] and value not in seen[0] and "Authorization" not in seen[0]


@pytest.mark.parametrize("command", ["add", "connect", "undo"])
def test_a_server_started_during_the_prompt_is_not_written_behind(shop, monkeypatch, command):
    assert run("owner", "shop", "Mine").exit_code == 0
    assert run("backup", str(shop.data / "r.qm"), input="passphrase\npassphrase\n").exit_code == 0
    if command == "undo":
        assert run("connect", "shop", "--yes").exit_code == 0
    before = shop.env.read_bytes(), json.loads(run("list", "--json").output)
    started = []

    def start_meanwhile():
        lock = process_lock(shop.data)
        lock.__enter__()
        started.append(lock)

    if command == "add":

        def paste_then_start(text):
            start_meanwhile()
            return read_pasted(text)

        monkeypatch.setattr("quotamesh.cli.read_pasted", paste_then_start)
        arguments, options = ["add"], {"input": made_up("gsk_", 52)}
    else:
        monkeypatch.setattr("quotamesh.cli._confirm", lambda *_: start_meanwhile())
        arguments, options = [command, "shop"], {}
    try:
        result = run(*arguments, "--port", str(free_port()), **options)
    finally:
        for lock in started:
            lock.__exit__(None, None, None)
    assert started and result.exit_code == 1 and "--port" in result.output, result.output
    assert (shop.env.read_bytes(), json.loads(run("list", "--json").output)) == before
