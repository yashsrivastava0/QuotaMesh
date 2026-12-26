"""Commands: start the dashboard, scan folders, list keys, back up and restore."""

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

import httpx
import typer
import uvicorn
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from quotamesh import __version__
from quotamesh.app import create_app
from quotamesh.config import data_directory
from quotamesh.envfile import EnvFileError, is_placeholder, parse_env, provider_for
from quotamesh.lifecycle import process_lock
from quotamesh.security import mint_bootstrap_token
from quotamesh.store import Store
from quotamesh.vault import MIN_PASSPHRASE, VaultError

app = typer.Typer(
    no_args_is_help=True,
    help="Finds the keys in your projects, checks them and keeps your apps on a working one.",
)
console = Console()


@app.callback(invoke_without_command=True)
def version(version: bool = typer.Option(False, "--version", is_eager=True)):
    """Inspect the installed version without opening local storage."""
    if version:
        print(__version__)
        raise typer.Exit()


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


def local_client(port):
    path = data_directory() / "gateway-key"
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
    from quotamesh.recovery import export

    if file.exists():
        console.print(f"{file} already exists. Choose a new file name.", markup=False)
        raise typer.Exit(1)
    passphrase = typer.prompt(
        f"Passphrase (at least {MIN_PASSPHRASE} characters)",
        hide_input=True,
        confirmation_prompt=True,
    )
    try:
        content = export(open_store(), passphrase)
        file.write_bytes(content)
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


@app.command()
def share(
    file: Path,
    search: Annotated[str, typer.Argument(help="Only keys whose name has this text")] = "",
) -> None:
    """Write a passphrase-protected file with your keys, for another computer of yours."""
    from quotamesh.library import Library, LibraryError
    from quotamesh.share import write_file

    if file.exists():
        console.print(f"{file} already exists. Choose a new file name.", markup=False)
        raise typer.Exit(1)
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
        console.print(f"Could not write the share file: {exc}", markup=False)
        raise typer.Exit(1) from None
    console.print(
        f"Saved {file}. Send it with AirDrop, Bluetooth, a USB stick or anything else, then run "
        "`quotamesh receive <file>` there or open it on the Devices page.",
        markup=False,
    )


@app.command()
def receive(file: Path) -> None:
    """Add the keys of a share file from another computer of yours."""
    from quotamesh.library import Library, LibraryError
    from quotamesh.share import merge, read_file

    try:
        payload = read_file(file.read_bytes(), typer.prompt("Passphrase", hide_input=True))
        result = merge(Library(open_store()), payload)
    except (LibraryError, VaultError, OSError) as exc:
        console.print(f"Could not open the share file: {exc}", markup=False)
        raise typer.Exit(1) from None
    console.print(
        f"Added {_count(result['added'], 'key')}, updated {result['updated']}.", markup=False
    )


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
) -> None:
    """Show saved keys, their state and where they are used. Values are never shown."""
    from quotamesh.library import Library

    table = Table()
    for column in ("Key", "Preview", "Owner", "State", "Credit", "Used in", "Checked"):
        table.add_column(column)
    shown = 0
    for key in Library(open_store()).all_keys():
        places = {place["project"] for place in key["places"] if not place["gone"]}
        text = " ".join(
            [key["label"], key["service_name"], key["owner"] or "", key["kind_name"], *places]
        )
        if search.lower() not in text.lower():
            continue
        credit = key["credit"]
        amount = "-"
        if credit and credit["remaining"] is not None:
            amount = (
                f"${credit['remaining']:.2f}"
                if credit["unit"] == "usd"
                else f"{credit['remaining']:,.0f} {credit['unit']}"
            )
        table.add_row(
            escape(key["label"]),
            escape(key["hint"]),
            escape(key["owner"] or "-"),
            key["state_name"],
            amount,
            escape(", ".join(sorted(places)) or "-"),
            _relative_time(key["checked_at"]),
        )
        shown += 1
    if shown:
        console.print(table)
    else:
        console.print("No saved keys match. Run `quotamesh scan <folder>` to find some.")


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
