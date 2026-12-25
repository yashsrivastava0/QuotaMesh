"""The commands made for coding agents, and for anyone who wants one command to do it all.

No command here prints a secret value. ``keys --json`` prints one object whose fields stay:

    version    1
    project    {name, path, owner, known}
    ok         true when every variable is ready and no problem was found
    variables  [{name, file, status, source, state, service, key, get_url, note}]
               status: ready, fill, missing or broken
               source: saved_key, new_secret, example, other_copy, shell, connected or null
    problems   [{file, line, name, text, hint}]
    added      [{name, file, source}], only what this run wrote
    failed     [{name, file}]
    gitignore  [file], the lines added to .gitignore
    next       [one-line suggestions]

Only light packages are loaded here, so that every command starts quickly.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from quotamesh.config import data_directory

Folder = Annotated[str | None, typer.Argument(help="The project. Without it, the current folder")]
Json = Annotated[bool, typer.Option("--json", help="Output for programs. It never asks")]


def say(text: str = "", *, error: bool = False) -> None:
    """One line as it is, whatever is in a file's name and whatever this terminal can show."""
    stream = sys.stderr if error else sys.stdout
    shown = "".join(char if char.isprintable() else "?" for char in text)
    encoding = stream.encoding or "utf-8"
    print(shown.encode(encoding, "replace").decode(encoding), file=stream)


def fail(message: str, code: int = 2):
    for line in message.split("\n"):
        say(line, error=True)
    raise typer.Exit(code)


def _interactive() -> bool:
    return sys.stdin is not None and sys.stdin.isatty()


def _quoted(path: str | Path) -> str:
    text = str(path)
    return f'"{text}"' if re.search(r"[\s'&()]", text) else text


def _saved() -> bool:
    return (data_directory() / "quotamesh.db").is_file()


@contextmanager
def opened() -> Iterator:
    """The library, with every expected failure turned into a plain message and exit code 2."""
    from quotamesh.assist import Problem
    from quotamesh.library import Library, LibraryError
    from quotamesh.store import Store
    from quotamesh.vault import VaultError

    try:
        library = Library(Store(data_directory()))
    except VaultError as exc:
        fail(str(exc))
    except (OSError, sqlite3.Error, RuntimeError):
        fail("QuotaMesh cannot open its saved data.")
    try:
        yield library
    except (Problem, LibraryError, VaultError) as exc:
        fail(str(exc))
    except (OSError, sqlite3.Error):
        fail("QuotaMesh could not read or write a file it needs.")
    finally:
        library.store.close()


def _table(rows: list[tuple[str, str, str]]) -> None:
    first = max(len(row[0]) for row in rows)
    second = max(len(row[1]) for row in rows)
    for name, file, text in rows:
        say(f"  {name:<{first}}  {file:<{second}}  {text}".rstrip())


# --- keys ---------------------------------------------------------------------------------------


def _source(row) -> str:
    return {
        "saved_key": f'your saved key "{row.key}"',
        "new_secret": "a new random secret",
        "example": "the value in the example file",
        "other_copy": "your other copy of this project",
    }.get(row.source, "")


def _state(row) -> str:
    from quotamesh.library import STATES

    if row.source == "shell":
        return "set in this shell"
    if row.source == "connected":
        return "goes through QuotaMesh"
    return STATES.get(row.state, "set").lower()


def _wants_owner(report) -> bool:
    """A saved key could fill something, once somebody says who pays."""
    return not report.owner and any("who pays" in (row.note or "") for row in report.of("missing"))


def _here(folder: Path) -> str:
    """``.`` for the folder the person is in, so there is no long path to copy."""
    return "." if Path(folder) == Path.cwd() else _quoted(folder)


def _someone_pays(library) -> bool:
    return bool(library.owner_rules() or library.owners())


def _ask_who_pays_by_default(library) -> None:
    name = typer.prompt(
        "Who pays for projects on this computer, unless you say otherwise", default="Me"
    )
    library.set_owner_rule(str(Path.home()), name)
    say(f"{name} pays. To change it for a folder: quotamesh owner <folder> <name>")


def _ask_who_pays(library, identifier: int) -> None:
    """One question. The first time it covers the whole computer, later only this project."""
    if not _someone_pays(library):
        _ask_who_pays_by_default(library)
    if not library.project(identifier)["owner"]:
        name = typer.prompt("Who pays for this project's keys (Me, Company...)", default="Me")
        library.update_project(identifier, {"owner": name})


def _make_recovery_file() -> bool:
    """Offer to write it here and now, so connecting does not send anybody elsewhere."""
    if not _interactive():
        return False
    say("Connecting moves the real key into QuotaMesh. A recovery file brings it back if needed.")
    if not typer.confirm("Make one now?", default=True):
        return False
    from quotamesh.cli import backup

    path, number = Path.home() / "quotamesh-recovery.qmr", 1
    while path.exists():
        number += 1
        path = Path.home() / f"quotamesh-recovery-{number}.qmr"
    backup(path)
    return True


def _show_report(report) -> None:
    about = report.about()
    say(f"{about['name']}  ({about['path']})")
    if about["owner"]:
        say(f"Paid by: {about['owner']}")
    else:
        say("Paid by: nobody yet")
    if not report.variables:
        say()
        say("No .env file and no example file asks for anything here.")
    ready = report.of("ready")
    plain = [row for row in ready if not row.service]
    named = [row for row in ready if row.service]
    if ready:
        say()
        say(f"Ready ({len(ready)})")
        if named:
            _table([(row.name, row.file, _state(row)) for row in named])
        if plain:
            names = ", ".join(row.name for row in plain[:8])
            more = f" and {len(plain) - 8} more" if len(plain) > 8 else ""
            say(f"  Also set: {names}{more}")
    for status, title in (("fill", "Can be filled"), ("missing", "Missing"), ("broken", "Broken")):
        rows = report.of(status)
        if not rows:
            continue
        say()
        say(f"{title} ({len(rows)})")
        table = []
        for row in rows:
            if status == "fill":
                text = f"from {_source(row)}" if row.source != "new_secret" else _source(row)
            else:
                page = f"Get it here: {row.get_url}" if row.get_url else ""
                text = " ".join(filter(None, [row.note, page]))
            table.append((row.name, row.file, text))
        _table(table)
    if report.problems:
        say()
        say("Also noticed")
        for note in report.problems:
            place = note["file"] or ""
            place += f":{note['line']}" if note["line"] else ""
            name = f"{note['name']}: " if note["name"] else ""
            say(f"  {place + '  ' if place else ''}{name}{note['text']}")


def _show_plan(rows, ignored: list[str]) -> None:
    say()
    say("These lines will be added or filled in. Lines that have a value stay as they are.")
    table = [(row.file, row.name, _source(row)) for row in rows]
    table += [(".gitignore", name, "so that keys never go into Git") for name in ignored]
    _table(table)


def _lines(count: int) -> str:
    return "1 line" if count == 1 else f"{count} lines"


def _suggestions(report, *, short: bool = False, nobody: bool = False) -> list[str]:
    result = []
    if fill := report.of("fill"):
        result.append(f"Run `quotamesh keys --yes` to add {_lines(len(fill))}.")
    missing = [row for row in report.of("missing") if not row.blocked]
    if any(row.blocked for row in report.variables):
        result.append(
            "Look at the addresses named above. A key is written only where it stays with its "
            "own service; if an address is right, add those lines by hand."
        )
    if _wants_owner(report):
        where = "~" if nobody else _here(report.root)
        result.append(f"Say who pays: quotamesh owner {where} <name>")
    if short and missing:
        result.append(
            f"Add a missing one: quotamesh add {missing[0].name}  "
            "(you paste the value, and it stays hidden)"
        )
    else:
        for name, url in list({row.name: row.get_url for row in missing}.items())[:5]:
            page = f"Get the value at {url}, then run" if url else "Run"
            result.append(f"{page} `quotamesh add {name}` and paste it.")
    if report.of("broken"):
        result.append("Run `quotamesh why` to see how to fix what is broken.")
    return result


def keys(
    folder: Folder = None,
    check: Annotated[bool, typer.Option("--check", help="Only look. No file is changed")] = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Write the lines without asking")
    ] = False,
    as_json: Json = False,
) -> None:
    """Get a project's keys ready: add missing lines, fill empty ones, say what is broken.

    Exit code: 0 all is ready, 1 something is missing or broken, 2 it did not work.
    With --json it is 0 whenever there is an answer; read ``ok``.
    """
    from quotamesh import assist, checkup

    with opened() as library:
        project = assist.open_project(library, assist.folder_of(folder))
        root = Path(project["path"])
        code = checkup.read_code(root)
        report = assist.inspect(library, root, project, read=code)
        if _wants_owner(report) and not (check or yes or as_json) and _interactive():
            _ask_who_pays(library, project["id"])
            project = library.project(project["id"])
            report = assist.inspect(library, root, project, read=code)
        nobody = not _someone_pays(library)
        done = {"added": [], "failed": [], "gitignore": []}
        fill = report.of("fill")
        if not as_json:
            _show_report(report)
        if fill and not check:
            if not as_json:
                _show_plan(fill, assist.will_ignore(root, fill))
            agreed = yes
            if not agreed and not as_json and _interactive():
                agreed = typer.confirm(f"Add {_lines(len(fill))} now?", default=False)
            if agreed:
                done = assist.apply(library, project, fill)
                report = assist.inspect(library, root, project, read=code)
    if as_json:
        print(
            json.dumps(
                {
                    "version": 1,
                    "project": report.about(),
                    "ok": report.ok,
                    "variables": [row.view() for row in report.variables],
                    "problems": report.problems,
                    **done,
                    "next": _suggestions(report, nobody=nobody),
                }
            )
        )
    else:
        say()
        if done["added"]:
            files = ", ".join(sorted({row["file"] for row in done["added"]}))
            say(f"Added {_lines(len(done['added']))} to {files}.")
        if done["gitignore"]:
            say(f"Added {', '.join(done['gitignore'])} to .gitignore.")
        for row in done["failed"]:
            say(f"{row['name']} has to be added to {row['file']} by hand.")
        if report.ok:
            say("Everything this project needs is ready.")
        else:
            for line in _suggestions(report, short=True, nobody=nobody):
                say(line)
    # A program reads ``ok``: a non-zero exit would show in a coding agent as a failed command.
    raise typer.Exit(0 if report.ok or as_json else 1)


# --- add ----------------------------------------------------------------------------------------


def _typed(name: str, stdin: bool) -> str:
    from quotamesh.envfile import is_placeholder
    from quotamesh.recognize import TOKEN_PREFIX

    if stdin:
        value = sys.stdin.read()
    elif _interactive():
        value = typer.prompt(f"Paste the value of {name} (it stays hidden)", hide_input=True)
    else:
        fail(
            f"There is no terminal to type into. Run `quotamesh add {name}` in your own "
            "terminal, or pipe the value in with --stdin."
        )
    value = value.lstrip("\ufeff").strip()
    value = re.sub(rf"^(?:export\s+)?{re.escape(name)}\s*=\s*", "", value)
    if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    if is_placeholder(value):
        fail("That is empty or only a stand-in, so nothing was saved.")
    if value.startswith(TOKEN_PREFIX):
        fail("That is a QuotaMesh token of a connected project, not a key.")
    return value


def add(
    name: Annotated[str, typer.Argument(help="The variable, such as OPENAI_API_KEY")],
    folder: Folder = None,
    stdin: Annotated[bool, typer.Option("--stdin", help="Read the value from a pipe")] = False,
) -> None:
    """Save a key you paste, and put it into the project's .env. It is never shown."""
    if not re.fullmatch(r"[A-Za-z_]\w{0,199}", name):
        fail("A name has letters, digits and _ only, for example OPENAI_API_KEY.")
    from quotamesh import assist

    value = _typed(name, stdin)
    with opened() as library:
        place = assist.folder_of(folder)
        root, _ = assist.locate(library, place)
        project = None if assist.too_wide(root) else assist.open_project(library, place)
        result = assist.add(library, project, name, value)
    kind = result["service"]
    if result["saved"] == "new":
        say(f"Saved {name}" + (f" ({kind})." if kind != "Unknown" else "."))
    else:
        say("This value was saved already.")
    if result["wrote"]:
        say(f"Added it to {result['wrote']}.")
    if result.get("gitignore"):
        say(f"Added {', '.join(result['gitignore'])} to .gitignore.")
    for text in (result["note"], result["warning"]):
        if text:
            say(text)


# --- why ----------------------------------------------------------------------------------------


def why(folder: Folder = None, as_json: Json = False) -> None:
    """Say why an AI or API call from this project fails, and what to do next.

    Exit code: 0 nothing is wrong with the keys, 1 something is, 2 it did not work.
    With --json it is 0 whenever there is an answer; read ``ok``.
    """
    from quotamesh import assist

    with opened() as library:
        root, project = assist.locate(library, assist.folder_of(folder))
        if assist.too_wide(root):
            fail("Go into your project's folder first.")
        result = assist.why(library, root, project)
    if as_json:
        print(json.dumps({"version": 1, **result}))
    else:
        say(f"{result['project']['name']}  ({result['project']['path']})")
        for found in result["problems"]:
            say(f'  {found["variable"] or found["service"]}: "{found["key"]}": {found["reason"]}')
        if result["missing"]:
            say(f"  Missing: {', '.join(result['missing'])}")
        if result["failures"]:
            say("Last failed calls")
            for call in result["failures"]:
                status = f"HTTP {call['http_status']}" if call["http_status"] else call["error"]
                say(f"  {call['at'][:19]}  {call['service']}  {call['model'] or ''}  {status}")
        say(f"Next: {result['next']}")
    raise typer.Exit(0 if result["ok"] or as_json else 1)


# --- connect and undo ---------------------------------------------------------------------------


def _show_changes(view: dict) -> None:
    for change in view["changes"]:
        say(change["file"])
        for line in change["lines"]:
            if line["old"] is not None:
                say(f"  - {line['old']}")
            say(f"  + {line['new']}")
    if view["kept"]:
        say("Left as they are")
        _table([(row["name"], row["file"], row["reason"]) for row in view["kept"]])


def connect(
    folder: Folder = None,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Change the lines without asking")
    ] = False,
) -> None:
    """Send this project's calls through QuotaMesh, so it moves to a working key by itself."""
    from quotamesh import assist, autostart, wiring

    with opened() as library:
        project = assist.open_project(library, assist.folder_of(folder))
        root, identifier = Path(project["path"]), project["id"]
        if not project["owner"]:
            fail(
                f"Say who pays for this project first:\n  quotamesh owner {_quoted(root)} <name>",
                1,
            )
        port = autostart.saved_port(library.store)
        site = f"http://127.0.0.1:{port}"
        plan = wiring.plan_connect(library, identifier, site)
        _show_changes(plan.view(library, str(root)))
        if plan.changes:
            if wiring.needs_recovery(library, plan.keys) and _make_recovery_file():
                plan = wiring.plan_connect(library, identifier, site)
            if wiring.needs_recovery(library, plan.keys):
                fail(
                    "Save a recovery file first, so that your keys cannot get lost:\n"
                    f"  quotamesh backup {_quoted(Path.home() / 'quotamesh-recovery.qmr')}",
                    1,
                )
            if not yes and not (_interactive() and typer.confirm("Connect now?", default=False)):
                say("Nothing was changed. To do it: quotamesh connect --yes")
                raise typer.Exit(1)
            done = wiring.connect(library, identifier, site, plan.version(library))
            say(f"Connected. {done['files']} file(s) changed. To go back: quotamesh undo")
        elif project["connected_at"]:
            say("This project is connected already.")
        else:
            say("There is nothing to connect in this project.")
            raise typer.Exit(1)
    if autostart.ensure_running(port):
        say(f"QuotaMesh is running on port {port}.")
        if not autostart.enabled():
            say("To start it each time you sign in: quotamesh service on")
    else:
        say(f"Start QuotaMesh, or the project's calls fail: quotamesh start --port {port}")


def undo(folder: Folder = None) -> None:
    """Give a connected project its own lines back."""
    from quotamesh import assist, envwrite, wiring

    with opened() as library:
        _, project = assist.locate(library, assist.folder_of(folder))
        if not project or not project["connected_at"]:
            say("This project is not connected, so there is nothing to undo.")
            return
        for file, rows in library.connected_edits(project["id"]).items():
            say(library.short_name(file, project["path"]))
            for edits in rows.values():
                for edit in edits:
                    name = envwrite.pair(edit.new)[0]
                    after = "is removed" if edit.old is None else "gets its own value back"
                    say(f"  {name} {after}")
        result = wiring.disconnect(library, project["id"])
    say(f"Done. {result['files']} file(s) changed.")
    for entry in result["left"]:
        say(f"Not changed, {entry['file']}: {entry['why']} Change these lines by hand:")
        for line in entry["lines"]:
            key = f' (your key "{line["label"]}")' if line["label"] else ""
            what = "remove it" if line["remove"] else f"put the real value back{key}"
            say(f"  line {line['line'] or '?'}  {line['name']}: {what}")
    for name in result["missed"]:
        say(f"Some lines of {name} were changed by hand, so they stay as they are.")
    if result["left"]:
        raise typer.Exit(1)


# --- status and owner ---------------------------------------------------------------------------


def _show_status(result: dict) -> None:
    from quotamesh.library import STATES

    port = result["port"]
    if result["running"]:
        say(f"QuotaMesh is running on port {port}.")
    else:
        say("QuotaMesh is not running. To keep it running: quotamesh service on")
    counts = result["keys"]
    parts = [f"{counts[state]} {STATES[state].lower()}" for state in STATES if state in counts]
    say(f"Keys: {sum(counts.values())}" + (f" ({', '.join(parts)})" if parts else ""))
    if attention := result["attention"]:
        say(f"Needs attention ({len(attention)})")
        for entry in attention[:8]:
            used = entry["projects"] if entry["kind"] == "key" else []
            places = f" Used in: {', '.join(used)}." if used else ""
            say(f"  {entry['name']}: {entry['text']}{places}")
        if len(attention) > 8:
            say(f"  and {len(attention) - 8} more in the dashboard")
    if without := result["projects_without_owner"]:
        names = ", ".join(project["name"] for project in without[:6])
        more = f" and {len(without) - 6} more" if len(without) > 6 else ""
        say(f"Projects without an owner: {names}{more}")
        say("  Say who pays: quotamesh owner <folder> <name>")
    recovery = result["recovery"]
    if not recovery["saved_at"]:
        say("Recovery file: none yet. Save one: quotamesh backup <file>")
    elif recovery["up_to_date"]:
        say(f"Recovery file: saved on {recovery['saved_at'][:10]}.")
    else:
        say(f"Recovery file: from {recovery['saved_at'][:10]}, older than your newest keys.")


def status(as_json: Json = False) -> None:
    """Is QuotaMesh running, how are the keys, and what needs you."""
    from quotamesh import assist, autostart

    result = {
        "keys": {},
        "attention": [],
        "projects_without_owner": [],
        "recovery": {"saved_at": None, "up_to_date": False},
    }
    port = autostart.saved_port(None)
    if _saved():
        with opened() as library:
            result = assist.status(library)
            port = autostart.saved_port(library.store)
    result = {
        "version": 1,
        "running": autostart.running(port),
        "port": port,
        "starts_at_sign_in": autostart.enabled(),
        **result,
    }
    if as_json:
        print(json.dumps(result))
    elif not _saved():
        say("QuotaMesh has nothing saved yet. Run `quotamesh keys` in a project.")
    else:
        _show_status(result)


def owner(
    folder: Annotated[str | None, typer.Argument(help="Everything under this folder")] = None,
    name: Annotated[str | None, typer.Argument(help="Who pays for it")] = None,
    clear: Annotated[bool, typer.Option("--clear", help="Forget the rule of this folder")] = False,
) -> None:
    """Say who pays for every project under a folder. Without arguments, list the rules."""
    if clear and (name or not folder):
        fail("Give the folder and --clear, without a name.")
    with opened() as library:
        if folder is None:
            rules = library.owner_rules()
            for rule in rules:
                say(f"{rule['folder']}  {rule['owner']}")
            if not rules:
                say("No rules yet. Example: quotamesh owner ~/work Company")
            return
        path = str(Path(folder).expanduser().resolve())
        if name is None and not clear:
            found = library.owner_for(path)
            say(f"Paid by {found}." if found else "No rule covers this folder.")
            return
        changed = library.set_owner_rule(path, None if clear else name)
        if clear:
            say(f"Forgot the rule of {path}.")
            return
        say(f"Projects under {path} are paid by {library.owner_for(path)}.")
        if changed:
            say(f"{changed} project(s) without an owner got it now.")
        here = library.project_at(Path(path))
        if here and here["path"] == path and here["owner"] != library.owner_for(path):
            say(f"{here['name']} keeps the owner chosen before: {here['owner']}.")


# --- service and agent --------------------------------------------------------------------------


def _saved_port() -> int:
    from quotamesh import autostart

    if not _saved():
        return autostart.saved_port(None)
    with opened() as library:
        return autostart.saved_port(library.store)


def service(
    action: Annotated[str, typer.Argument(help="on, off or status")] = "status",
    port: Annotated[int | None, typer.Option(min=1, max=65535)] = None,
) -> None:
    """Start QuotaMesh when you sign in and keep it running."""
    from quotamesh import autostart

    if action == "run":  # what the desktop's autostart entry does, without printing a link
        raise typer.Exit(0 if autostart.ensure_running(port or autostart.PORT) else 1)
    if action not in {"on", "off", "status"}:
        fail("Use: quotamesh service on, off or status")
    if not autostart.supported():
        fail("QuotaMesh cannot start by itself on this system.")
    port = port or _saved_port()
    if action == "status":
        how = autostart.how()
        say(f"Starts when you sign in: {f'yes, with {how}' if how else 'no'}")
        say(f"Running now: {f'yes, on port {port}' if autostart.running(port) else 'no'}")
        return
    try:
        autostart.switch(action == "on", port)
    except OSError:
        fail("Your computer did not allow this change.")
    if action == "off":
        say("QuotaMesh no longer starts when you sign in. A running one keeps running.")
        return
    say(f"QuotaMesh now starts when you sign in, with {autostart.how()}.")
    if autostart.start_now(port):
        say(f"It is running on port {port}.")
    else:
        say(f"It did not come up yet. Start it once with: quotamesh start --port {port}")


def agent(
    action: Annotated[str, typer.Argument(help="on, off or status")] = "status",
    claude: Annotated[bool, typer.Option("--claude", help="Only Claude Code")] = False,
    codex: Annotated[bool, typer.Option("--codex", help="Only Codex")] = False,
) -> None:
    """Teach Claude Code and Codex to use QuotaMesh: a keys command and safety hooks."""
    from quotamesh import agents

    if action not in {"on", "off", "status"}:
        fail("Use: quotamesh agent on, off or status")
    chosen = [name for name, wanted in (("claude", claude), ("codex", codex)) if wanted]
    if action == "status":
        for name in chosen or agents.AGENTS:
            label, typed = agents.AGENTS[name]
            on = "on" if agents.installed(name) else "off"
            here = "" if agents.found(name) else " (not found on this computer)"
            say(f"{label}: {on}{here}" + (f". Type {typed} in a project." if on == "on" else ""))
        return
    if action == "on" and _interactive():
        with opened() as library:
            if not _someone_pays(library):
                _ask_who_pays_by_default(library)
    refused = False
    for name in chosen or agents.default_agents(action == "on"):
        try:
            for message in agents.switch(name, action == "on"):
                say(message)
        except agents.Refused as exc:
            refused = True
            say(str(exc), error=True)
        except OSError:
            refused = True
            say(f"{agents.AGENTS[name][0]}: your computer did not allow this change.", error=True)
    if action == "on" and not refused:
        from quotamesh import autostart

        if not autostart.enabled():
            say("Keys are tested while QuotaMesh runs. To keep it running: quotamesh service on")
    if action == "off" and not chosen and not refused:
        say("QuotaMesh is removed from your coding agents.")
    if refused:
        raise typer.Exit(2)


def hook(event: Annotated[str, typer.Argument()] = "") -> None:
    """What Claude Code and Codex call. Reads the hook's JSON from stdin."""
    from quotamesh import hooks

    hooks.run(event)


def register(app: typer.Typer) -> None:
    for command in (keys, add, why, connect, undo, status, owner, service, agent):
        app.command()(command)
    lenient = {"ignore_unknown_options": True, "allow_extra_args": True}
    app.command(hidden=True, context_settings=lenient)(hook)
