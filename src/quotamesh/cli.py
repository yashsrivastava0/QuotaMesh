"""Commands: the overview, the dashboard, keys, projects, checks, backup and restore.

A secret value is never printed and never read from the command line. While a QuotaMesh is
running, changes go through it, so an open dashboard follows along.
"""

from __future__ import annotations

import asyncio
import difflib
import errno
import json
import os
import secrets
import signal
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import webbrowser
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, NoReturn

import httpx
import typer
import uvicorn
from typer.core import TyperGroup

from quotamesh import __version__, wiring
from quotamesh.app import create_app
from quotamesh.check import run_check
from quotamesh.config import data_directory
from quotamesh.envfile import (
    MAX_BYTES,
    EnvFileError,
    assignments,
    decode,
    is_placeholder,
    parse_env,
    provider_for,
)
from quotamesh.envwrite import Edit
from quotamesh.envwrite import read as read_lines
from quotamesh.envwrite import undo as undo_edits
from quotamesh.library import STATES, Library, LibraryError, clean
from quotamesh.lifecycle import process_lock
from quotamesh.scan import read_pasted
from quotamesh.security import mint_bootstrap_token, secret_matches, server_proof
from quotamesh.store import Store
from quotamesh.terminal import (
    prepare_output,
    printable,
    progress,
    read_hidden,
    say,
    spinner,
    table,
)
from quotamesh.vault import MIN_PASSPHRASE, VaultError, mask

DEFAULT_PORT = 8787
ABOUT = "Finds the keys in your projects, checks them and keeps your apps on a working one."
STYLES = {
    "working": "green",
    "no_credit": "red",
    "rejected": "red",
    "blocked": "red",
    "limited": "yellow",
    "stored": "blue",
    "unchecked": "dim",
    "off": "dim",
}
LEVELS = {"PASS": "bold green", "WARN": "bold yellow", "FAIL": "bold red"}
DASHBOARD, KEYS, PROJECTS, SETUP = "Dashboard", "Keys", "Projects", "Setup and safety"

Port = Annotated[int, typer.Option("--port", min=1, max=65535, help="Port QuotaMesh runs on")]
AsJson = Annotated[
    bool, typer.Option("--json", help="Print JSON for scripts. Secret values are never included.")
]
Yes = Annotated[bool, typer.Option("--yes", "-y", help="Do not ask before changing files")]


def fail(message: str) -> NoReturn:
    say(message)
    raise typer.Exit(1)


class Commands(TyperGroup):
    """Expected failures end with one clear line instead of a traceback."""

    def invoke(self, ctx):
        try:
            return super().invoke(ctx)
        except (LibraryError, VaultError, EnvFileError, NotOurServer) as exc:
            fail(str(exc))
        except sqlite3.Error:
            fail("Cannot read or write local storage. Run `quotamesh doctor`.")
        except OSError as exc:
            if exc.errno in {errno.EPIPE, errno.EINVAL} and exc.filename is None:
                raise  # The program reading the output stopped early.
            where = f" ({exc.filename})" if exc.filename else ""
            fail(f"{exc.strerror or type(exc).__name__}{where}. Run `quotamesh doctor`.")


app = typer.Typer(cls=Commands, help=ABOUT)


@app.callback(invoke_without_command=True)
def root(
    ctx: typer.Context,
    version: bool = typer.Option(False, "--version", is_eager=True, help="Show the version."),
):
    """Without a command: what is saved, what needs attention and what to do next."""
    prepare_output()
    if version:
        print(__version__)
        raise typer.Exit()
    if ctx.invoked_subcommand is None:
        overview()


# --- Local storage and the running server --------------------------------------------------


def database() -> Path:
    return data_directory() / "quotamesh.db"


def open_store(directory: Path | None = None) -> Store:
    try:
        return Store(directory or data_directory())
    except VaultError as exc:
        fail(str(exc))
    except RuntimeError as exc:  # written by a newer version
        fail(f"{exc}. Upgrade QuotaMesh, for example with `pipx upgrade quotamesh`.")
    except (OSError, sqlite3.Error):
        fail("Cannot open local storage. Check its permissions, or run `quotamesh doctor`.")


def existing_library() -> Library | None:
    """What is saved, without creating a data folder, vault or keychain entry."""
    return Library(open_store()) if database().exists() else None


def server_running() -> bool:
    """True while a QuotaMesh holds this data folder."""
    directory = data_directory()
    if not directory.is_dir():
        return False
    try:
        with process_lock(directory):
            return False
    except RuntimeError:
        return True


@contextmanager
def owned_folder() -> Iterator[None]:
    """Hold the data folder as a server would, so nothing else writes its records meanwhile."""
    lock = process_lock(data_directory())
    try:
        lock.__enter__()
    except RuntimeError:
        fail("QuotaMesh is using this data folder. Run the command again.")
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


class NotOurServer(Exception):
    """Something answers on the port without proving it holds this data folder's key."""

    def __init__(self, port: int):
        super().__init__(
            f"What answers on port {port} did not prove it is your QuotaMesh, so nothing "
            "private was sent to it. Restart QuotaMesh if you have just upgraded it, or check "
            "--port and QUOTAMESH_DATA_DIR."
        )


def holds_key(port: int, key: str) -> bool:
    """Ask what answers on ``port`` to sign a random challenge. No secret is sent.

    Raises ``httpx.HTTPError`` when nothing answers.
    """
    challenge = secrets.token_hex(16)
    reply = httpx.get(
        f"http://127.0.0.1:{port}/health",
        params={"challenge": challenge},
        timeout=5,
        trust_env=False,
    )
    try:
        proof = reply.json()["proof"]
    except (ValueError, TypeError, KeyError):
        return False
    return isinstance(proof, str) and secret_matches(proof, server_proof(key, challenge, port))


def local_client(port):
    """A client that carries the local key, only for a server that proves it knows the key.

    The proof is asked for again just before each request, since another program can take the
    port while a command waits. A request raises :class:`NotOurServer` when the proof fails.
    """
    path = data_directory() / "gateway-key"
    if not path.exists():
        say("Start QuotaMesh first with `quotamesh start`.")
        raise typer.Exit(1)
    key = path.read_text(encoding="utf-8").strip()

    def prove(_: httpx.Request) -> None:
        if not holds_key(port, key):
            raise NotOurServer(port)

    return httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        trust_env=False,
        follow_redirects=False,
        headers={"Authorization": "Bearer " + key},
        timeout=30,
        event_hooks={"request": [prove]},
    )


def running_server(port: int):
    """A client for the QuotaMesh that holds this data folder, if it answers on ``port``.

    The local key and pasted secrets go only to a server that proves it holds the same key,
    so another program that happens to use the port receives neither.
    """
    if not server_running() or not (data_directory() / "gateway-key").exists():
        return None
    client = local_client(port)
    try:
        if client.get("/api/state").status_code == 200:
            return client
    except (httpx.HTTPError, NotOurServer):
        pass
    client.close()
    return None


def server_or_free(port: int):
    """The running server's client, or None when no server holds the data folder.

    While one runs, changes go through it, so its dashboard stays right.
    """
    client = running_server(port)
    if client is None and server_running():
        fail(
            f"QuotaMesh is running, but not on port {port}. Give its port with --port, "
            "or restart QuotaMesh if you have just upgraded it."
        )
    return client


def check_server(port: int) -> None:
    """Fail before a prompt, not after it, when a server holds the folder on another port."""
    if client := server_or_free(port):
        client.close()


def call(client, method: str, path: str, body: dict | None = None) -> dict:
    """One change through the running server; its refusals read like local ones."""
    try:
        response = client.request(method, path, json=body)
    except httpx.HTTPError:
        fail("QuotaMesh stopped answering. Try again.")
    if response.is_success:
        return response.json()
    try:
        message = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        message = f"QuotaMesh answered with status {response.status_code}."
    raise LibraryError(message)


def port_available(port: int) -> bool:
    """True when 127.0.0.1:port can be bound right now."""
    with socket.socket() as probe:
        if os.name != "nt":
            # Like uvicorn: a port in TIME_WAIT after a graceful restart is still free.
            # (On Windows SO_REUSEADDR would allow binding a port that is in use.)
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def answers_health(port: int) -> bool:
    try:
        reply = httpx.get(f"http://127.0.0.1:{port}/health", timeout=2, trust_env=False)
        return reply.status_code == 200 and reply.json() == {"status": "ok"}
    except (httpx.HTTPError, ValueError):
        return False


def require_port(port: int) -> None:
    if not port_available(port):
        hint = "quotamesh open" if port == DEFAULT_PORT else f"quotamesh open --port {port}"
        fail(
            f"Port {port} is busy. If QuotaMesh is already running, use `{hint}`; "
            "otherwise choose another --port."
        )


# --- What is saved -------------------------------------------------------------------------


def _count(number: int, word: str) -> str:
    return f"{number} {word}" + ("" if number == 1 else "s")


def _named(names: list[str]) -> str:
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    return ", ".join(names[:3]) + more


def _relative_time(value: str | None) -> str:
    if not value:
        return "-"
    minutes = int((datetime.now(UTC) - datetime.fromisoformat(value)).total_seconds() // 60)
    for size, unit in ((1440, "d"), (60, "h"), (1, "min")):
        if minutes >= size:
            return f"{minutes // size} {unit} ago"
    return "now"


def _amount(credit: dict | None) -> str:
    if not credit or credit["remaining"] is None:
        return "-"
    if credit["unit"] == "usd":
        return f"${credit['remaining']:.2f}"
    return f"{credit['remaining']:,.0f} {credit['unit']}"


def _places(key: dict) -> list[str]:
    return sorted({place["project"] for place in key["places"] if not place["gone"]})


def _attention(library: Library, keys: list, projects: list, folders: list) -> list[dict]:
    found: list[dict[str, str]] = []

    def note(names: list[str], one: str, many: str, command: str) -> None:
        if names:
            words = one if len(names) == 1 else many
            found.append({"problem": f"{len(names)} {words}: {_named(names)}", "command": command})

    for state, words in (
        ("no_credit", "with no credit"),
        ("rejected", "rejected"),
        ("blocked", "blocked"),
        ("limited", "rate limited"),
    ):
        labels = [key["label"] for key in keys if key["state"] == state]
        note(labels, f"key {words}", f"keys {words}", f"quotamesh list --state {state}")
    note(
        [project["name"] for project in projects if not project["owner"]],
        "project without an owner",
        "projects without an owner",
        "quotamesh owner PROJECT NAME",
    )
    note(
        [f["path"] for f in folders if not f["exists"] or f["problem"]],
        "folder cannot be read",
        "folders cannot be read",
        "quotamesh doctor",
    )
    if keys and not library.store.setting("recovery_saved_at"):
        found.append({"problem": "No recovery file yet", "command": "quotamesh backup FILE"})
    return found


def report(port: int) -> dict:
    """The facts behind the overview and `status`. Creates nothing."""
    library = existing_library()
    running = server_running()
    url = None
    if running and (client := running_server(port)):
        client.close()
        url = f"http://127.0.0.1:{port}"
    keys, projects, folders, saved, attention = [], [], [], None, []
    if library:
        keys = library.all_keys()
        projects, folders = library.projects(keys), library.folders()
        saved = library.store.setting("recovery_saved_at")
        attention = _attention(library, keys, projects, folders)
    states = Counter(key["state"] for key in keys)
    return {
        "version": __version__,
        "initialized": library is not None,
        "running": running,
        "port": port,
        "url": url,
        "data_dir": str(data_directory()),
        "keys": {"total": len(keys), "states": {s: states[s] for s in STATES if states[s]}},
        "projects": {
            "total": len(projects),
            "connected": sum(bool(p["connected_at"]) for p in projects),
            "without_owner": sum(not p["owner"] for p in projects),
        },
        "folders": {
            "total": len(folders),
            "missing": [f["path"] for f in folders if not f["exists"]],
        },
        "recovery_saved_at": saved,
        "attention": attention,
    }


def _commands(rows: list[tuple[str, str]]) -> None:
    width = max(len(command) for command, _ in rows)
    for command, description in rows:
        say("  ", (command.ljust(width), "cyan"), "   " + description)


def _print_report(facts: dict) -> None:
    def row(name: str, value: str, style: str = "") -> None:
        say((name.ljust(10), "dim"), (value, style))

    if facts["url"]:
        row("Status", f"Running at {facts['url']}", "green")
    elif facts["running"]:
        row("Status", f"Running, but not on port {facts['port']}", "green")
    else:
        row("Status", "Not running")
    states = ", ".join(
        f"{number} {STATES[state].lower()}" for state, number in facts["keys"]["states"].items()
    )
    total = facts["keys"]["total"]
    row("Keys", f"{total} ({states})" if total else "0")
    projects = facts["projects"]
    connected = f" ({projects['connected']} connected)" if projects["total"] else ""
    row("Projects", f"{projects['total']}{connected}")


def _print_attention(items: list[dict]) -> None:
    say()
    if not items:
        say(("Nothing needs attention.", "green"))
        return
    say(("Needs attention", "bold"))
    for item in items:
        say(("  ! ", "yellow"), item["problem"], (f"  ->  {item['command']}", "dim"))


def overview() -> None:
    say((f"QuotaMesh {__version__}", "bold"))
    say(ABOUT)
    say()
    if not database().exists():
        say("Nothing is saved on this computer yet. Start with one of these:")
        _commands(
            [
                ("quotamesh demo", "try it with sample projects and made-up keys"),
                ("quotamesh start", "open the dashboard and add your project folders"),
                ("quotamesh scan FOLDER", "find keys from the terminal"),
            ]
        )
        return
    facts = report(DEFAULT_PORT)
    _print_report(facts)
    _print_attention(facts["attention"])
    say()
    say(("Next", "bold"))
    first = (
        ("quotamesh open", "open the dashboard")
        if facts["running"]
        else ("quotamesh start", "start QuotaMesh and open the dashboard")
    )
    second = (
        ("quotamesh check", "test every key now")
        if facts["keys"]["total"]
        else ("quotamesh scan FOLDER", "find the keys in your projects")
    )
    _commands([first, second, ("quotamesh list", "see your keys"), ("quotamesh --help", "all")])


# --- Dashboard -----------------------------------------------------------------------------


def run_server(server, port, browser):
    """Open a browser only once Uvicorn is ready to accept the bootstrap request."""
    runner = uvicorn.Server(
        uvicorn.Config(
            server,
            host="127.0.0.1",
            port=port,
            workers=1,
            access_log=False,
        )
    )
    if browser:

        def open_when_ready():
            for _ in range(300):
                if runner.started:
                    # A separate expiring token keeps the printed link usable elsewhere.
                    token = mint_bootstrap_token(server)
                    webbrowser.open(f"http://127.0.0.1:{port}/bootstrap?token={token}")
                    return
                if runner.should_exit:
                    return
                time.sleep(0.1)

        threading.Thread(target=open_when_ready, daemon=True).start()
    runner.run()


def load_env_file(path: Path) -> None:
    """Expose provider key variables from a .env file to this server process.

    Only recognised provider names are loaded, existing variables win, and values are
    never printed.
    """
    try:
        parsed = parse_env(path.read_bytes())
    except (OSError, EnvFileError) as exc:
        message = exc.strerror if isinstance(exc, OSError) else str(exc)
        fail(f"Cannot read {path}: {message}")
    loaded = []
    for name, entry in parsed.entries.items():
        value = entry.value.reveal()
        if provider_for(name) and not is_placeholder(value) and name not in os.environ:
            os.environ[name] = value
            loaded.append(name)
    say("Loaded from " + str(path) + ": " + (", ".join(loaded) or "no new provider keys"))


@app.command(rich_help_panel=DASHBOARD)
def start(
    port: Port = DEFAULT_PORT,
    browser: bool = True,
    env_file: Annotated[
        Path | None,
        typer.Option(
            "--env-file",
            help="Only for keys saved as a variable name in version 0.2: read them from this file",
        ),
    ] = None,
) -> None:
    """Start QuotaMesh and open its dashboard."""
    if env_file is not None:
        load_env_file(env_file)
    require_port(port)
    try:
        with process_lock(data_directory()):
            pass
    except (RuntimeError, OSError):
        fail(
            "QuotaMesh is already running with this data directory. "
            "Run `quotamesh open` to get a fresh dashboard link."
        )
    try:
        server = create_app(background=True)
    except VaultError as exc:
        fail(str(exc))
    except (OSError, sqlite3.Error, RuntimeError):
        fail("Cannot open local storage. Check its permissions and supported schema version.")
    say("QuotaMesh is starting on 127.0.0.1")
    say("Open this one-time dashboard URL:")
    say(f"http://127.0.0.1:{port}/bootstrap?token={server.state.bootstrap_token}")
    say(("Press Ctrl+C to stop.", "dim"))
    run_server(server, port, browser)


@app.command("open", rich_help_panel=DASHBOARD)
def open_dashboard(
    port: Port = DEFAULT_PORT,
    print_url: Annotated[
        bool, typer.Option("--print", help="Print the one-time link instead of opening it")
    ] = False,
) -> None:
    """Open the running dashboard with a fresh one-time login link (valid for 2 minutes)."""
    try:
        with local_client(port) as client:
            response = client.post("/api/session/link")
    except httpx.HTTPError:
        fail(f"QuotaMesh is not running on port {port}. Start it with `quotamesh start`.")
    if response.status_code != 201:
        fail(
            f"The server on port {port} did not accept this data directory's local key. "
            "Check --port and QUOTAMESH_DATA_DIR."
        )
    url = response.json()["url"]
    if print_url:
        print(url)
    elif webbrowser.open(url):
        say("Opened the QuotaMesh dashboard in your browser.")
    else:
        say("Could not open a browser. Use this one-time link within 2 minutes:")
        say(url)


@app.command(rich_help_panel=DASHBOARD)
def demo(port: Port = 8788, browser: bool = True) -> None:
    """Try the dashboard with sample projects and made-up keys. No service is contacted."""
    from quotamesh.demo import create_demo

    require_port(port)
    # The demo's vault key must not end up in this computer's credential store.
    os.environ["QUOTAMESH_KEYCHAIN"] = "off"
    # Uvicorn repeats the signal that stopped it. Leave normally then, so the folder is deleted.
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: sys.exit(0))
    with TemporaryDirectory(prefix="quotamesh-demo-", ignore_cleanup_errors=True) as directory:
        server = create_demo(Path(directory).resolve(), port)
        say("QuotaMesh demo: sample projects and made-up keys, deleted when you stop it.")
        say(f"Sample projects: {server.state.demo_folder}")
        say(f"http://127.0.0.1:{port}/bootstrap?token={server.state.bootstrap_token}")
        say(("Press Ctrl+C to stop.", "dim"))
        run_server(server, port, browser)


# --- Keys ----------------------------------------------------------------------------------


@app.command(rich_help_panel=KEYS)
def scan(
    folder: Annotated[Path | None, typer.Argument(help="Add this folder, then scan it")] = None,
) -> None:
    """Find keys in your project folders. Values are encrypted and never printed."""
    first_time = "Give a folder the first time: quotamesh scan <folder>"
    if folder is not None:
        folder = folder.expanduser().resolve()
        if not folder.is_dir():
            fail(f"That folder does not exist: {folder}")
    elif not database().exists():
        fail(first_time)
    library = Library(open_store())
    try:
        chosen = [library.add_folder(str(folder))] if folder else library.folders()
    except LibraryError as exc:
        if "Already included" not in str(exc):
            raise
        chosen = library.folders()
    if not chosen:
        fail(first_time)
    for row in chosen:
        path = row["path"]
        with spinner(f"Scanning {path}") as update:
            result = library.scan_folder(
                row["id"],
                lambda files, keys, path=path, update=update: update(
                    f"Scanning {path}: {_count(files, 'file')}, {_count(keys, 'key')}"
                ),
            )
        say(
            f"{path}: {_count(result['keys'], 'key')} in {_count(result['files'], 'file')}, "
            f"{result['new']} new ({result['ms']} ms)"
        )
        for saved in library.folders():
            if saved["id"] == row["id"] and saved["problem"]:
                say((f"  {saved['problem']}", "yellow"))


@app.command(rich_help_panel=KEYS, context_settings={"ignore_unknown_options": True})
def add(
    extra: Annotated[list[str] | None, typer.Argument(hidden=True)] = None,
    owner: Annotated[str | None, typer.Option("--owner", help="Who pays for these keys")] = None,
    port: Port = DEFAULT_PORT,
) -> None:
    """Save a key, NAME=value line or .env text, typed hidden or piped in."""
    if extra:  # Never repeat it: it may be the key itself.
        fail(
            "Do not put a key on the command line, where the shell remembers it. "
            "Run `quotamesh add` and paste it when asked, or pipe a file into it."
        )
    check_server(port)  # Do not ask for a paste that could not be saved.
    if sys.stdin.isatty():
        say("Paste a key, a NAME=value line or .env text. It stays hidden.")
        say("Then press Enter on an empty line.")
        content = read_hidden(MAX_BYTES)
    else:
        content = sys.stdin.buffer.read(MAX_BYTES + 1)
    text = decode(content)
    if not text.strip():
        fail("Nothing was pasted.")
    found = read_pasted(text)
    if found.problem or not found.found:
        fail(found.problem or "No key was found in that text.")
    # Looked up again: a server may have started while the prompt waited.
    if client := server_or_free(port):
        result = call(client, "POST", "/api/keys", {"text": text, "owner": owner})
        library = Library(open_store())
    else:
        with owned_folder():
            library = Library(open_store())
            result = library.add_pasted(found, owner)
    for title, identifiers in (("Saved", result["added"]), ("Already saved", result["existing"])):
        identifiers = list(dict.fromkeys(identifiers))
        if not identifiers:
            continue
        say((f"{title} {_count(len(identifiers), 'key')}:", "bold"))
        for identifier in identifiers:
            key = library.key(identifier)
            say(f"  {key['label']}  ", (key["hint"], "dim"))


def _state_filter(value: str) -> str:
    def plain(text: str) -> str:
        return text.strip().lower().replace("-", "_").replace(" ", "_")

    names = {plain(name): state for state, name in STATES.items()} | {s: s for s in STATES}
    if plain(value) not in names:
        fail(f"Unknown state. Use one of: {', '.join(STATES)}")
    return names[plain(value)]


def _public(key: dict) -> dict:
    """The fields of a key that scripts may see. Nothing here can unlock anything."""
    fields = (
        "id label service service_name kind owner state state_name reason enabled free credit "
        "checked_at last_used_at"
    )
    return {name: key[name] for name in fields.split()} | {
        "preview": key["hint"],
        "used_in": _places(key),
    }


@app.command("list", rich_help_panel=KEYS)
def list_keys(
    search: Annotated[str, typer.Argument(help="Only keys matching this text")] = "",
    state: Annotated[
        str | None, typer.Option("--state", help="Only this state, such as no_credit")
    ] = None,
    owner: Annotated[
        str | None, typer.Option("--owner", help="Only this owner's keys (none: without one)")
    ] = None,
    as_json: AsJson = False,
) -> None:
    """Show saved keys, their state and where they are used. Values are never shown."""
    wanted_state = _state_filter(state) if state is not None else None
    library = existing_library()
    keys = library.all_keys() if library else []
    shown = []
    for key in keys:
        text = " ".join(
            [key["label"], key["service_name"], key["owner"] or "", key["kind_name"], *_places(key)]
        )
        holder = (key["owner"] or "none").casefold()
        if (
            search.lower() in text.lower()
            and wanted_state in (None, key["state"])
            and (owner is None or owner.strip().casefold() == holder)
        ):
            shown.append(key)
    if as_json:
        print(json.dumps([_public(key) for key in shown], indent=2))
        return
    if not shown:
        say("No saved keys match. Run `quotamesh scan <folder>` to find some.")
        return
    table(
        ("Key", "Preview", "Owner", "State", "Credit", "Used in", "Checked"),
        [
            (
                key["label"],
                key["hint"],
                key["owner"] or "-",
                (key["state_name"], STYLES[key["state"]]),
                _amount(key["credit"]),
                ", ".join(_places(key)) or "-",
                _relative_time(key["checked_at"]),
            )
            for key in shown
        ],
    )


def find_key(keys: list[dict], text: str) -> dict:
    """By label, number or part of a label or service. The text is not repeated."""
    wanted = text.strip().casefold()
    matches = (
        [k for k in keys if k["label"].casefold() == wanted]
        or [k for k in keys if str(k["id"]) == wanted]
        or [
            k
            for k in keys
            if wanted
            and (wanted in k["label"].casefold() or wanted in k["service_name"].casefold())
        ]
    )
    if len(matches) == 1:
        return matches[0]
    if not matches:
        fail("No saved key matches that. See `quotamesh list`.")
    choices = ", ".join(f"{k['id']} ({k['label']})" for k in matches)
    fail(f"Several keys match. Use one of these numbers: {choices}")


async def _check_here(identifiers: list[int], advance: Callable[[], None]) -> dict:
    server = create_app()

    async def one(identifier: int):
        try:
            result = await run_check(server, identifier, manual=True)
        except Exception:  # noqa: BLE001 - one bad check must not end the others
            result = None
        advance()
        return identifier, result and (result.state, result.reason)

    try:
        return dict(await asyncio.gather(*map(one, identifiers)))
    finally:
        await server.state.client.aclose()
        server.state.store.close()


def _check_through(client, identifiers: list[int], advance: Callable[[], None]) -> dict:
    client.timeout = 150  # A check may try several models, one after another.

    def one(identifier: int):
        try:
            response = client.post(f"/api/keys/{identifier}/check")
        except httpx.HTTPError:
            response = None
        advance()
        if response is None or not response.is_success:
            return identifier, None
        body = response.json()
        return identifier, (body["state"], body["reason"])

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(one, identifiers))


def _outcome(key: dict, outcome: tuple[str, str | None] | None) -> tuple:
    """One row of the result table, after a check."""
    if outcome is None:
        result, note = ("Skipped", "dim"), "It is already being checked, or nothing answered."
    elif outcome[0] == "unknown":
        result = ("Could not check", "yellow")
        cause = "could not be reached" if outcome[1] == "network" else "gave an unclear answer"
        note = f"The service {cause}. Nothing changed."
    else:
        result = (STATES[outcome[0]], STYLES[outcome[0]])
        note = key["reason"] or "-"
    return key["label"], key["service_name"], result, _amount(key["credit"]), note


@app.command(rich_help_panel=KEYS)
def check(
    key: Annotated[
        str | None, typer.Argument(help="Name or number of one key; every key without it")
    ] = None,
    port: Port = DEFAULT_PORT,
) -> None:
    """Test keys with their services, now."""
    library = existing_library()
    keys = library.all_keys() if library else []
    if not keys:
        say("No saved keys yet. Run `quotamesh scan <folder>` first.")
        return
    if key is None:
        checkable = set(library.checkable())
        chosen = [k for k in keys if k["id"] in checkable]
    else:
        chosen = [find_key(keys, key)]
        if not chosen[0]["checkable"]:
            fail(
                f"{chosen[0]['label']} cannot be checked: QuotaMesh has no test for "
                f"{chosen[0]['service_name']}."
            )
    if not chosen:
        say("None of the saved keys can be checked.")
        return
    identifiers = [k["id"] for k in chosen]
    client = server_or_free(port)
    with progress("Checking keys", len(identifiers)) as advance:
        if client:
            outcomes = _check_through(client, identifiers, advance)
        else:
            with owned_folder():
                outcomes = asyncio.run(_check_here(identifiers, advance))
    after = {k["id"]: k for k in library.all_keys()}
    checked = [k for k in identifiers if k in after]
    table(
        ("Key", "Service", "Result", "Credit", "Note"),
        [_outcome(after[k], outcomes.get(k)) for k in checked],
    )
    results = Counter((outcomes.get(k) or ("unknown",))[0] for k in checked)
    attention = len(checked) - results["working"] - results["unknown"]
    say(
        f"{_count(len(checked), 'key')}: {results['working']} working, "
        f"{attention} to look at, {results['unknown']} not checked."
    )


@app.command(rich_help_panel=KEYS)
def share(
    file: Path,
    search: Annotated[str, typer.Argument(help="Only keys whose name has this text")] = "",
) -> None:
    """Write a passphrase-protected file with your keys, for another computer of yours."""
    from quotamesh.share import write_file

    if file.exists():
        fail(f"{file} already exists. Choose a new file name.")
    if not database().exists():
        fail("There is nothing to share yet. Run `quotamesh scan <folder>` first.")
    library = Library(open_store())
    chosen = [k["id"] for k in library.all_keys() if search.lower() in k["label"].lower()]
    passphrase = typer.prompt(
        f"Passphrase (at least {MIN_PASSPHRASE} characters)",
        hide_input=True,
        confirmation_prompt=True,
    )
    try:
        file.write_bytes(write_file(library, passphrase, chosen if search else None))
    except (LibraryError, ValueError, OSError) as exc:
        fail(f"Could not write the share file: {exc}")
    say(
        f"Saved {file}. Send it with AirDrop, Bluetooth, a USB stick or anything else, then run "
        "`quotamesh receive <file>` there or open it on the Devices page."
    )


@app.command(rich_help_panel=KEYS)
def receive(file: Path) -> None:
    """Add the keys of a share file from another computer of yours."""
    from quotamesh.share import merge, read_file

    try:
        payload = read_file(file.read_bytes(), typer.prompt("Passphrase", hide_input=True))
        result = merge(Library(open_store()), payload)
    except (LibraryError, VaultError, OSError) as exc:
        fail(f"Could not open the share file: {exc}")
    say(f"Added {_count(result['added'], 'key')}, updated {result['updated']}.")


# --- Projects ------------------------------------------------------------------------------


def find_project(library: Library, text: str) -> dict:
    """By name, number or folder."""
    projects = library.projects()
    wanted = text.strip().casefold()
    matches = [p for p in projects if wanted in (p["name"].casefold(), p["slug"].casefold())]
    matches = matches or [p for p in projects if wanted == str(p["id"])]
    if not matches:
        folder = os.path.normcase(os.path.realpath(os.path.expanduser(text)))
        matches = [p for p in projects if os.path.normcase(p["path"]) == folder]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        fail("No project matches that. See `quotamesh projects`.")
    choices = ", ".join(f"{p['id']} ({p['path']})" for p in matches)
    fail(f"Several projects have that name. Use one of these numbers: {choices}")


def saved_project(text: str) -> tuple[Library, dict]:
    library = existing_library()
    if library is None:
        fail("No projects yet. Run `quotamesh scan <folder>` first.")
    return library, find_project(library, text)


@app.command("projects", rich_help_panel=PROJECTS)
def list_projects(as_json: AsJson = False) -> None:
    """Show your projects, who pays for them and whether they are connected."""
    library = existing_library()
    keys = library.all_keys() if library else []
    projects = library.projects(keys) if library else []
    if as_json:
        by_id = {k["id"]: k for k in keys}
        rows = [
            {
                name: project[name]
                for name in ("id", "name", "path", "owner", "exists", "connected_at")
            }
            | {
                "last_request_at": project["last_request_at"],
                "connected": bool(project["connected_at"]),
                "connected_services": sorted({c["service"] for c in project["connections"]}),
                "keys": [
                    {name: by_id[k["id"]][name] for name in ("id", "label", "state")}
                    for k in project["keys"]
                ],
            }
            for project in projects
        ]
        print(json.dumps(rows, indent=2))
        return
    if not projects:
        say("No projects yet. Run `quotamesh scan <folder>` to find them.")
        return
    rows = []
    for project in projects:
        services = sorted({c["service_name"] for c in project["connections"]})
        connected = ", ".join(services) or ("yes" if project["connected_at"] else "-")
        folder = project["path"] + ("" if project["exists"] else " (missing)")
        rows.append(
            (
                project["name"],
                project["owner"] or ("not set", "yellow"),
                str(len(project["keys"])),
                (connected, "green" if project["connected_at"] else ""),
                folder,
            )
        )
    table(("Project", "Owner", "Keys", "Connected", "Folder"), rows)


@app.command(rich_help_panel=PROJECTS)
def owner(
    project: Annotated[str, typer.Argument(help="Name, number or folder of the project")],
    name: Annotated[str, typer.Argument(help='Who pays, such as Mine; "" to clear')],
    port: Port = DEFAULT_PORT,
) -> None:
    """Say who pays for a project. It only ever uses that owner's keys."""
    library, chosen = saved_project(project)
    holder = clean(name, 40)
    if client := server_or_free(port):
        call(client, "PATCH", f"/api/projects/{chosen['id']}", {"owner": holder})
    else:
        library.update_project(chosen["id"], {"owner": holder})
    if holder:
        say(f"{chosen['name']} is paid by {holder}.")
    else:
        say(f"{chosen['name']} has no owner now. A project without an owner gets no key.")


def _confirm(question: str, yes: bool) -> None:
    if not yes and not typer.confirm(question, default=False):
        say("Nothing was changed.")
        raise typer.Exit(1)


@app.command(rich_help_panel=PROJECTS)
def connect(
    project: Annotated[str, typer.Argument(help="Name, number or folder of the project")],
    yes: Yes = False,
    port: Port = DEFAULT_PORT,
) -> None:
    """Point a project at QuotaMesh, so it keeps working when a key runs out."""
    library, chosen = saved_project(project)
    name, identifier = chosen["name"], chosen["id"]
    if not chosen["owner"]:
        fail(f'Say who pays for {name} first: quotamesh owner "{name}" Mine')
    # The address is written into the project's files, so a running server's port must be right.
    check_server(port)
    site = f"http://127.0.0.1:{port}"
    plan = wiring.plan_connect(library, identifier, site)
    view = plan.view(library, library.project(identifier)["path"])
    for change in view["changes"]:
        say((change["file"], "bold"), (f"  ({change['service_name']})", "dim"))
        for row in sorted(change["lines"], key=lambda r: r["line"]):
            if row["old"] is not None:
                say((f"  - {row['line']:>3}  {row['old']}", "red"))
            say((f"  + {row['line']:>3}  {row['new']}", "green"))
    for kept in view["kept"]:
        where = f"{kept['name']} in {kept['file']} ({kept['label']})"
        say(("Left as it is: ", "yellow"), f"{where}. {kept['reason']}")
    if not plan.changes:
        if chosen["connected_at"]:
            say(f"{name} is already connected.")
            return
        fail("There is nothing to change.")
    if wiring.needs_recovery(library, plan.keys):
        fail(
            "Nothing was changed. Save a recovery file first, so these keys cannot be lost: "
            "quotamesh backup FILE"
        )
    _confirm("Change these lines?", yes)
    if client := server_or_free(port):
        call(client, "POST", f"/api/projects/{identifier}/connect", {"version": view["version"]})
    else:
        with owned_folder():
            wiring.connect(library, identifier, site, view["version"])
    say((f'Connected {name}. Undo any time with: quotamesh undo "{name}"', "green"))
    if not client:
        flag = "" if port == DEFAULT_PORT else f" --port {port}"
        say(f"Its apps work while QuotaMesh is running: quotamesh start{flag}")


def _masked(line: str) -> str:
    """One settings line with its value shortened, and without comments, which may hold keys."""
    item = next((a for a in assignments(line.lstrip("\ufeff")) if a.value is not None), None)
    if item is None:
        return "(another line)"
    value = item.value.reveal()
    local = value.startswith("http://127.0.0.1:") and "@" not in value and "?" not in value
    return f"{item.name}={value if local else mask(value, 'ai')}"


def _undo_preview(library: Library, identifier: int, root: str) -> tuple[int, list]:
    """(saved changes, [(file, lines now, lines after)]) without writing anything."""
    with library.store.connection() as conn:
        rows = conn.execute(
            "SELECT file,edits FROM connections WHERE project_id=? ORDER BY id DESC", (identifier,)
        ).fetchall()
    now: dict[str, list[str]] = {}
    after: dict[str, list[str]] = {}
    for row in rows:
        path = Path(row["file"])
        if not path.is_file():
            continue
        edits = library.store.vault.open(row["edits"], f"connection:{identifier}")
        if row["file"] not in now:
            now[row["file"]] = after[row["file"]] = read_lines(path)
        after[row["file"]], _ = undo_edits(
            after[row["file"]], [Edit(**edit) for edit in json.loads(edits)]
        )
    changes = []
    for file, lines in now.items():
        matcher = difflib.SequenceMatcher(a=lines, b=after[file], autojunk=False)
        removed, added = [], []
        for tag, first, last, begin, end in matcher.get_opcodes():
            if tag != "equal":
                removed += [(n + 1, _masked(lines[n])) for n in range(first, last)]
                added += [(n + 1, _masked(after[file][n])) for n in range(begin, end)]
        if removed or added:
            path = Path(file)
            short = path.relative_to(root) if path.is_relative_to(root) else path
            changes.append((short.as_posix(), removed, added))
    return len(rows), changes


@app.command(rich_help_panel=PROJECTS)
def undo(
    project: Annotated[str, typer.Argument(help="Name, number or folder of the project")],
    yes: Yes = False,
    port: Port = DEFAULT_PORT,
) -> None:
    """Undo Connect: give the project's files their own lines back."""
    library, chosen = saved_project(project)
    name, identifier = chosen["name"], chosen["id"]
    saved, changes = _undo_preview(library, identifier, chosen["path"])
    if not saved and not chosen["connected_at"]:
        say(f"{name} is not connected; there is nothing to undo.")
        return
    for file, removed, added in changes:
        say((file, "bold"))
        for number, text in removed:
            say((f"  - {number:>3}  {text}", "red"))
        for number, text in added:
            say((f"  + {number:>3}  {text}", "green"))
    if not changes:
        say("The connected lines are no longer in the files. Undo only forgets the connection.")
    check_server(port)
    _confirm(f"Undo Connect for {printable(name)}?", yes)
    if client := server_or_free(port):
        result = call(client, "POST", f"/api/projects/{identifier}/disconnect")
    else:
        with owned_folder():
            result = wiring.disconnect(library, identifier)
    say((f"{name} is no longer connected. Restored {_count(result['files'], 'file')}.", "green"))
    if result["missed"]:
        say(("Check by hand, these had changed: " + ", ".join(result["missed"]), "yellow"))


# --- Setup and safety ----------------------------------------------------------------------


@app.command(rich_help_panel=SETUP)
def status(as_json: AsJson = False, port: Port = DEFAULT_PORT) -> None:
    """Show whether QuotaMesh is running, what it holds and what needs attention."""
    facts = report(port)
    if as_json:
        print(json.dumps(facts, indent=2))
        return
    say((f"QuotaMesh {__version__}", "bold"))
    _print_report(facts)
    say(("Data".ljust(10), "dim"), facts["data_dir"])
    if not facts["initialized"]:
        say()
        say("Nothing is saved yet. Try `quotamesh demo`, or run `quotamesh start`.")
        return
    saved = facts["recovery_saved_at"]
    say(("Recovery".ljust(10), "dim"), f"file saved {saved[:10]}" if saved else "no file yet")
    _print_attention(facts["attention"])


def _storage_checks(add: Callable[[str, str], None]) -> Library | None:
    directory = data_directory()
    if not directory.exists():
        add("WARN", f"No data folder yet at {directory}. `quotamesh start` creates it.")
        return None
    try:
        with tempfile.NamedTemporaryFile(dir=directory):
            pass
    except OSError:
        add("FAIL", f"The data folder cannot be written: {directory}")
        return None
    add("PASS", f"Data folder can be written: {directory}")
    if not database().exists():
        add("WARN", "No vault yet. `quotamesh start` or `quotamesh scan` creates it.")
        return None
    try:
        store = Store(directory)
    except VaultError as exc:
        add("FAIL", f"The vault does not open. {exc}")
    except (RuntimeError, OSError, sqlite3.Error) as exc:
        cause = str(exc) if isinstance(exc, RuntimeError) else "Check the file's permissions."
        add("FAIL", f"Local storage cannot be opened. {cause}")
    else:
        where = store.setting("vault_location")
        place = "the computer's credential store" if where == "keychain" else "the data folder"
        add("PASS", f"Vault opens (its key is in {place})")
        return Library(store)
    return None


def _port_check(add: Callable[[str, str], None], port: int) -> None:
    try:
        running = server_running()
        client = running_server(port) if running else None
    except (OSError, typer.Exit):
        running, client = False, None
    if client:
        client.close()
        add("PASS", f"QuotaMesh is running and answers on port {port}")
    elif port_available(port):
        if running:
            add("WARN", f"QuotaMesh is running, but not on port {port}. Try --port.")
        else:
            add("PASS", f"Port {port} is free")
    elif answers_health(port):
        if running:
            add("WARN", f"The QuotaMesh on port {port} could not be confirmed. Restart it.")
        else:
            add("PASS", f"A QuotaMesh answers /health on port {port}, with another data folder")
    else:
        add("FAIL", f"Port {port} is used by another program. Use `quotamesh start --port`.")


@app.command(rich_help_panel=SETUP)
def doctor(port: Port = DEFAULT_PORT) -> None:
    """Check that this computer is set up well. Exit code 1 only when something fails."""
    levels: list[str] = []

    def add(level: str, text: str) -> None:
        levels.append(level)
        say((level, LEVELS[level]), "  " + text)

    python = ".".join(map(str, sys.version_info[:3]))
    add("PASS" if sys.version_info >= (3, 11) else "FAIL", f"Python {python} (3.11 or newer)")
    add("PASS", f"QuotaMesh {__version__}")
    library = _storage_checks(add)
    _port_check(add, port)
    if library:
        keys = [k["id"] for k in library.all_keys()]
        saved = library.store.setting("recovery_saved_at")
        if not keys:
            add("PASS", "No keys saved yet, so no recovery file is needed")
        elif not saved:
            add("WARN", "No recovery file yet: quotamesh backup FILE")
        elif wiring.needs_recovery(library, keys):
            add("WARN", "Some keys are newer than the recovery file: quotamesh backup FILE")
        else:
            add("PASS", f"Recovery file saved on {saved[:10]}")
        folders = library.folders()
        if not folders:
            add("WARN", "No project folder is watched: quotamesh scan FOLDER")
        for folder in folders:
            if not folder["exists"]:
                add("WARN", f"Watched folder is missing: {folder['path']}")
            elif folder["problem"]:
                add("WARN", f"{folder['path']}: {folder['problem']}")
            else:
                add("PASS", f"Watched folder exists: {folder['path']}")
    if "FAIL" in levels:
        raise typer.Exit(1)


@app.command(rich_help_panel=SETUP)
def backup(file: Path) -> None:
    """Write a passphrase-protected recovery file with every saved key."""
    from quotamesh.recovery import export

    if file.exists():
        fail(f"{file} already exists. Choose a new file name.")
    if not database().exists():
        fail("There is nothing to back up yet. Run `quotamesh scan <folder>` first.")
    store = open_store()
    passphrase = typer.prompt(
        f"Passphrase (at least {MIN_PASSPHRASE} characters)",
        hide_input=True,
        confirmation_prompt=True,
    )
    try:
        content = export(store, passphrase)
        file.write_bytes(content)
    except (ValueError, OSError) as exc:
        fail(f"Could not write the recovery file: {exc}")
    say(
        f"Saved {file}. Keep it somewhere other than this computer. "
        "Without its passphrase nobody can open it, including you."
    )


@app.command(rich_help_panel=SETUP)
def restore(file: Path) -> None:
    """Unlock this vault, or rebuild saved keys, from a recovery file."""
    from quotamesh.recovery import restore as restore_file

    try:
        with process_lock(data_directory()):
            result = restore_file(
                data_directory(), file.read_bytes(), typer.prompt("Passphrase", hide_input=True)
            )
    except (VaultError, OSError) as exc:
        fail(f"Could not restore: {exc}")
    except (typer.Abort, typer.Exit):
        raise
    except RuntimeError:
        fail("Stop QuotaMesh first, then run this again.")
    if result["unlocked"]:
        say("The vault is unlocked again.")
    say(f"Added {result['added']} of {result['total']} keys from the file.")


@app.command(rich_help_panel=SETUP)
def key(data_dir: Path | None = None) -> None:
    """Show the local key that apps with a qm/<name> model use. Connected projects need none."""
    print(open_store(data_dir).gateway_key())
