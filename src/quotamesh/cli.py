"""Commands: start the dashboard, scan and check folders, run programs, list keys, back up.

The server's packages take half a second to load, so only the commands that need them do it.
"""

from __future__ import annotations

import os
import signal
import socket
import sqlite3
import sys
import threading
import time
import webbrowser
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from typer.core import TyperGroup

from quotamesh import __version__, cli_agent
from quotamesh.config import data_directory
from quotamesh.envfile import EnvFileError, is_placeholder, parse_env, provider_for
from quotamesh.lifecycle import process_lock
from quotamesh.store import Store
from quotamesh.vault import MIN_PASSPHRASE, VaultError


class Commands(TyperGroup):
    def main(self, *args, **options):
        """On Windows ``*`` and ``$NAME`` are expanded here, but not for the program of ``run``."""
        options.setdefault("windows_expand_args", sys.argv[1:2] != ["run"])
        return super().main(*args, **options)


app = typer.Typer(
    cls=Commands,
    no_args_is_help=True,
    help="Finds the keys in your projects, checks them and keeps your apps on a working one.",
    pretty_exceptions_show_locals=False,  # older versions of Typer would print keys
)
console = Console()


@app.callback(invoke_without_command=True)
def version(version: bool = typer.Option(False, "--version", is_eager=True)):
    """Inspect the installed version without opening local storage."""
    for stream in (sys.stdout, sys.stderr):
        # Output saved to a file on Windows cannot hold every name. A "?" is better than a crash.
        if reconfigure := getattr(stream, "reconfigure", None):
            reconfigure(errors="replace")
    if version:
        print(__version__)
        raise typer.Exit()


def run_server(server, port, browser):
    """Open a browser only once Uvicorn is ready to accept the bootstrap request."""
    import uvicorn

    from quotamesh.security import mint_bootstrap_token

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


def local_client(port):
    import httpx

    path = data_directory() / "cli-key"
    if not path.exists():
        console.print("Start QuotaMesh first with `quotamesh start`.", markup=False)
        raise typer.Exit(1)
    return httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        trust_env=False,
        follow_redirects=False,
        headers={"Authorization": "Bearer " + path.read_text(encoding="utf-8").strip()},
        timeout=30,
    )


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


def require_port(port: int) -> None:
    if not port_available(port):
        hint = "quotamesh open" if port == 8787 else f"quotamesh open --port {port}"
        console.print(
            f"Port {port} is busy. If QuotaMesh is already running, use `{hint}`; "
            "otherwise choose another --port.",
            markup=False,
        )
        raise typer.Exit(1)


def load_env_file(path: Path) -> None:
    """Expose provider key variables from a .env file to this server process.

    Only recognised provider names are loaded, existing variables win, and values are
    never printed.
    """
    try:
        parsed = parse_env(path.read_bytes())
    except (OSError, EnvFileError) as exc:
        message = exc.strerror if isinstance(exc, OSError) else str(exc)
        console.print(f"Cannot read {path}: {message}", markup=False)
        raise typer.Exit(1) from None
    loaded = []
    for name, entry in parsed.entries.items():
        value = entry.value.reveal()
        if provider_for(name) and not is_placeholder(value) and name not in os.environ:
            os.environ[name] = value
            loaded.append(name)
    console.print(
        "Loaded from " + str(path) + ": " + (", ".join(loaded) or "no new provider keys"),
        markup=False,
    )


@app.command()
def start(
    port: int = typer.Option(8787, min=1, max=65535),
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
    from quotamesh.app import create_app

    if env_file is not None:
        load_env_file(env_file)
    require_port(port)
    try:
        with process_lock(data_directory()):
            pass
    except (RuntimeError, OSError):
        console.print(
            "QuotaMesh is already running with this data directory. "
            "Run `quotamesh open` to get a fresh dashboard link.",
            markup=False,
        )
        raise typer.Exit(1) from None
    try:
        server = create_app(background=True)
    except VaultError as exc:
        console.print(str(exc), markup=False)
        raise typer.Exit(1) from None
    except (OSError, sqlite3.Error, RuntimeError):
        console.print(
            "Cannot open local storage. Check its permissions and supported schema version.",
            markup=False,
        )
        raise typer.Exit(1) from None
    server.state.store.set_setting("port", str(port))  # where the other commands look for it
    url = f"http://127.0.0.1:{port}/bootstrap?token={server.state.bootstrap_token}"
    console.print("QuotaMesh is starting on 127.0.0.1")
    console.print("Open this one-time dashboard URL:")
    console.print(url, soft_wrap=True)
    run_server(server, port, browser)


@app.command("open")
def open_dashboard(
    port: int = typer.Option(8787, min=1, max=65535),
    print_url: Annotated[
        bool, typer.Option("--print", help="Print the one-time link instead of opening it")
    ] = False,
) -> None:
    """Open the running dashboard with a fresh one-time login link (valid for 2 minutes)."""
    import httpx

    try:
        with local_client(port) as client:
            response = client.post("/api/session/link")
    except httpx.HTTPError:
        console.print(
            f"QuotaMesh is not running on port {port}. Start it with `quotamesh start`.",
            markup=False,
        )
        raise typer.Exit(1) from None
    if response.status_code != 201:
        console.print(
            f"The server on port {port} did not accept this data directory's local key. "
            "Check --port and QUOTAMESH_DATA_DIR.",
            markup=False,
        )
        raise typer.Exit(1)
    url = response.json()["url"]
    if print_url:
        print(url)
    elif webbrowser.open(url):
        console.print("Opened the QuotaMesh dashboard in your browser.")
    else:
        console.print("Could not open a browser. Use this one-time link within 2 minutes:")
        console.print(url, soft_wrap=True, markup=False)


@app.command()
def key(data_dir: Path | None = None) -> None:
    """Show the local key that apps with a ``qm/<name>`` model use. Connected projects need none."""
    print(Store(data_dir or data_directory()).gateway_key())


def open_store() -> Store:
    try:
        return Store(data_directory())
    except VaultError as exc:
        console.print(str(exc), markup=False)
        raise typer.Exit(1) from None


@app.command()
def backup(file: Path) -> None:
    """Write a passphrase-protected recovery file with every saved key."""
    from quotamesh.recovery import export, mark_saved, write_private
    from quotamesh.store import utc_now

    if file.exists():
        console.print(f"{file} already exists. Choose a new file name.", markup=False)
        raise typer.Exit(1)
    passphrase = typer.prompt(
        f"Passphrase (at least {MIN_PASSPHRASE} characters)",
        hide_input=True,
        confirmation_prompt=True,
    )
    try:
        store, taken = open_store(), utc_now()
        write_private(file, export(store, passphrase))
        mark_saved(store, taken)
    except (ValueError, OSError) as exc:
        console.print(f"Could not write the recovery file: {exc}", markup=False)
        raise typer.Exit(1) from None
    console.print(
        f"Saved {file}. Keep it somewhere other than this computer. "
        "Without its passphrase nobody can open it, including you.",
        markup=False,
    )


@app.command()
def restore(file: Path) -> None:
    """Unlock this vault, or rebuild saved keys, from a recovery file."""
    from quotamesh.recovery import restore as restore_file

    try:
        with process_lock(data_directory()):
            result = restore_file(
                data_directory(), file.read_bytes(), typer.prompt("Passphrase", hide_input=True)
            )
    except (VaultError, OSError) as exc:
        console.print(f"Could not restore: {exc}", markup=False)
        raise typer.Exit(1) from None
    except RuntimeError:
        console.print("Stop QuotaMesh first, then run this again.", markup=False)
        raise typer.Exit(1) from None
    if result["unlocked"]:
        console.print("The vault is unlocked again.")
    console.print(f"Added {result['added']} of {result['total']} keys from the file.", markup=False)


def _count(number: int, word: str) -> str:
    return f"{number} {word}" + ("" if number == 1 else "s")


def _relative_time(value: str | None) -> str:
    if not value:
        return "-"
    minutes = int((datetime.now(UTC) - datetime.fromisoformat(value)).total_seconds() // 60)
    for size, unit in ((1440, "d"), (60, "h"), (1, "min")):
        if minutes >= size:
            return f"{minutes // size} {unit} ago"
    return "now"


@app.command()
def scan(
    folder: Annotated[Path | None, typer.Argument(help="Add this folder, then scan it")] = None,
) -> None:
    """Find keys in your project folders. Values are encrypted and never printed."""
    from quotamesh.library import Library, LibraryError

    library = Library(open_store())
    try:
        chosen = [library.add_folder(str(folder.resolve()))] if folder else library.folders()
    except LibraryError as exc:
        if "Already included" not in str(exc):
            console.print(str(exc), markup=False)
            raise typer.Exit(1) from None
        chosen = library.folders()
    if not chosen:
        console.print("Give a folder the first time: quotamesh scan <folder>", markup=False)
        raise typer.Exit(1)
    for row in chosen:
        result = library.scan_folder(row["id"])
        console.print(
            f"{row['path']}: {_count(result['keys'], 'key')} in {_count(result['files'], 'file')}, "
            f"{result['new']} new ({result['ms']} ms)",
            markup=False,
            soft_wrap=True,
        )


@app.command("list")
def list_keys(
    search: Annotated[str, typer.Argument(help="Only keys matching this text")] = "",
    ids: Annotated[bool, typer.Option("--ids", help="Also project IDs and public keys")] = False,
) -> None:
    """Show saved keys, their state and where they are used. Values are never shown."""
    from quotamesh.library import Library

    table = Table()
    for column in (
        "Key",
        "Preview",
        "Account",
        "Owner and tags",
        "State",
        "Credit",
        "Used in",
        "Checked",
    ):
        table.add_column(column)
    shown = 0
    for key in Library(open_store()).all_keys():
        places = {place["project"] for place in key["places"] if not place["gone"]}
        places |= {f"{place['project']} on {place['device']}" for place in key["elsewhere"]}
        about = [key["owner"], *key["tags"]]
        account = key["account"] or {}
        account = key["email"] or account.get("email") or key["username"] or account.get("name")
        text = [key["label"], key["service_name"], key["kind_name"], account, *about, *places]
        if search.lower() not in " ".join(filter(None, text)).lower():
            continue
        if key["kind"] == "id" and not ids and not search:
            continue
        credit = key["credit"]
        amount = "-"
        if credit and credit["remaining"] is not None:
            amount = (
                f"${credit['remaining']:.2f}"
                if credit["unit"] == "usd"
                else f"{credit['remaining']:,.0f} {credit['unit']}"
            )
        state = key["state_name"]
        if key["expires_at"] and key["state"] != "expired":
            state += f" until {key['expires_at'][:10]}"
        table.add_row(
            escape(key["label"]),
            escape(key["hint"]),
            escape(account or "-"),
            escape(", ".join(filter(None, about)) or "-"),
            state,
            amount,
            escape(", ".join(sorted(places)) or "-"),
            _relative_time(key["checked_at"]),
        )
        shown += 1
    if shown:
        console.print(table)
    else:
        console.print("No saved keys match. Run `quotamesh scan <folder>` to find some.")


def _say(text: str, *, error: bool = False) -> None:
    """One line as it is, whatever is in a file's name and whatever this terminal can show."""
    stream = sys.stderr if error else sys.stdout
    shown = "".join(char if char.isprintable() else "?" for char in text)
    encoding = stream.encoding or "utf-8"
    print(shown.encode(encoding, "replace").decode(encoding), file=stream)


@app.command()
def check(
    folder: Annotated[
        Path | None, typer.Argument(help="The project. Without it, the current folder")
    ] = None,
    staged: Annotated[
        bool, typer.Option("--staged", help="Only what the next commit would put into Git")
    ] = False,
    code: Annotated[
        bool, typer.Option("--code", help="Also variables the code reads and no .env file sets")
    ] = False,
) -> None:
    """Look for keys that would leak and .env values that will not work. Nothing is saved.

    Exit code: 0 all is fine, 1 something would leak or not work, 2 the folder cannot be read.
    """
    from quotamesh import review

    if staged and code:
        raise typer.BadParameter("--code looks at the whole folder. Leave out --staged.")
    try:
        place = folder or Path.cwd()
        notes = review.staged(place) if staged else review.folder(place, code)
    except (review.ReviewError, OSError) as exc:
        _say(str(exc) if isinstance(exc, review.ReviewError) else review.UNREADABLE, error=True)
        raise typer.Exit(2) from None
    for note in notes:
        line = f":{note.line}" if note.line else ""
        _say(f"{note.file}{line}: {'Hint: ' if note.hint else ''}{note.text}")
    problems = sum(not note.hint for note in notes)
    if not staged or problems:  # a hook that has nothing to say stays silent
        _say(_count(problems, "problem") + "." if problems else "No problems.")
    raise typer.Exit(1 if problems else 0)


@app.command(context_settings={"allow_interspersed_args": False})
def run(
    command: Annotated[
        list[str], typer.Argument(metavar="COMMAND", help="The program, written after --")
    ],
    folder: Annotated[
        Path | None, typer.Option("--folder", help="The project. Without it, the current folder")
    ] = None,
    file: Annotated[
        str | None,
        typer.Option(
            "--file",
            help="Only this file. Without it .env, .env.development, .env.local and "
            ".env.development.local, where later ones win",
        ),
    ] = None,
    override: Annotated[
        bool, typer.Option("--override", help="Win over variables that this shell already has")
    ] = False,
) -> None:
    """Start a program with a project's .env values, also when the file is not there.

    A file on the disk wins. Without one, the copy QuotaMesh keeps is used. Programs started this
    way can read the values.
    """
    from quotamesh import launch

    try:
        if not (data_directory() / "quotamesh.db").is_file():
            raise launch.LaunchError(launch.UNKNOWN)
        store = Store(data_directory())
        found = launch.values(store, (folder or Path.cwd()).expanduser().resolve(), file)
        store.close()
        code = launch.start(command, launch.environment(found, override))
    except launch.LaunchError as exc:
        _say(str(exc), error=True)
        raise typer.Exit(exc.code) from None
    except VaultError as exc:
        _say(str(exc), error=True)
        raise typer.Exit(1) from None
    except (OSError, sqlite3.Error, RuntimeError):
        _say("QuotaMesh cannot open its saved data.", error=True)
        raise typer.Exit(1) from None
    raise typer.Exit(code)


@app.command()
def demo(port: int = typer.Option(8788, min=1, max=65535), browser: bool = True) -> None:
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
        console.print("QuotaMesh demo: sample projects and made-up keys, deleted when you stop it.")
        console.print(f"Sample projects: {server.state.demo_folder}", markup=False, soft_wrap=True)
        console.print(
            f"http://127.0.0.1:{port}/bootstrap?token={server.state.bootstrap_token}",
            soft_wrap=True,
        )
        run_server(server, port, browser)


cli_agent.register(app)  # keys, add, why and the other commands for coding agents
