"""What a project needs, for the commands that coding agents run: keys, add, why and status.

Nothing here prints, and no result holds a secret value: only names of variables, files and keys.
"""

from __future__ import annotations

import os
import secrets
import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from quotamesh import care, checkup, destination, envwrite, fill, gitinfo, review, wiring
from quotamesh.envfile import EnvFileError, is_placeholder, text_of
from quotamesh.launch import FILES
from quotamesh.library import Library, LibraryError
from quotamesh.recognize import TOKEN_PREFIX, recognize, service_for_name
from quotamesh.scan import SKIPPED, file_kind, is_link, project_root, read_file, walk
from quotamesh.services import service

# Secrets an app only needs for itself, so a new random one is as good as any.
APP_SECRETS = frozenset(
    [
        "NEXTAUTH_SECRET",
        "AUTH_SECRET",
        "BETTER_AUTH_SECRET",
        "JWT_SECRET",
        "SESSION_SECRET",
        "SECRET_KEY",
        "DJANGO_SECRET_KEY",
        "COOKIE_SECRET",
    ]
)
BROKEN = fill.BROKEN | {"limited"}
MAX_DEPTH, MAX_DIRECTORIES = 5, 3000
SOON = timedelta(days=7)


class Problem(Exception):
    """The command cannot do anything here. The message is safe to show."""


# --- Which project -----------------------------------------------------------------------------


def folder_of(text: str | os.PathLike | None) -> Path:
    try:
        folder = Path(text or ".").expanduser().resolve()
        if folder.is_dir():
            return folder
    except (OSError, RuntimeError):
        pass
    raise Problem("That folder does not exist.")


def too_wide(folder: Path) -> bool:
    """The home folder, something around it, or a whole drive: never one project."""
    home = Path.home().resolve()
    return folder == Path(folder.anchor) or folder == home or folder in home.parents


def git_root(folder: Path) -> Path | None:
    """The repository (or worktree) around a folder. A home folder in Git does not count."""
    for place in (folder, *folder.parents):
        if too_wide(place):
            return None
        if (place / ".git").exists():
            return place
    return None


def locate(library: Library, folder: Path) -> tuple[Path, dict[str, Any] | None]:
    """The project's folder and its entry, which is None while QuotaMesh does not know it."""
    repository = git_root(folder)
    if project := library.project_at(folder):
        path = Path(project["path"])
        # Another repository inside a known project is a project of its own.
        if not (repository and path in repository.parents):
            return path, project
    return repository or folder, None


def _within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _of_this_repository(root: Path, file: Path, seen: dict[Path, bool]) -> bool:
    for place in file.parents:
        if place == root:
            return True
        if place not in seen:
            seen[place] = (place / ".git").exists()
        if seen[place]:
            return False
    return True


def scan_project(library: Library, root: Path) -> None:
    """Save the keys of one project folder, watching the folder when nothing around it is."""
    watched = [Path(row["path"]) for row in library.folders()]
    above = next((folder for folder in watched if _within(root, folder)), None)
    if above is None:
        library.scan_folder(library.add_folder(str(root))["id"])
        return
    with library.scan_lock:
        known = set(library.known_files())
        roots: dict[Path, int] = {}
        repositories: dict[Path, bool] = {}
        for file in walk(root, code_since=0.0):
            if not _of_this_repository(root, file, repositories):
                continue
            try:
                scan = read_file(file)
                code = file_kind(file.name, file.parent.name) is None
                if code and not scan.found and str(file) not in known:
                    continue
                library.record_file(file, project_root(file, above, roots), scan)
            except sqlite3.Error:
                raise
            except Exception:  # noqa: BLE001, S112 - one odd file must not end the scan
                continue
        for name in known:
            if _within(Path(name), root) and not os.path.exists(name):
                library.scan_file(name)


def open_project(library: Library, folder: Path) -> dict[str, Any]:
    """Find the project, list it when it is new, and read its files."""
    root, _ = locate(library, folder)
    if too_wide(root):
        raise Problem(
            "This is your home folder or a whole drive. Go into your project's folder first."
        )
    try:
        scan_project(library, root)
        project = library.ensure_project(root)
    except LibraryError as exc:
        raise Problem(str(exc)) from None
    # A folder rule named its owner when it was listed. An owner that was cleared stays cleared.
    return library.project(project["id"])


# --- What the project's files have ------------------------------------------------------------


def files_of(root: Path) -> tuple[list[Path], list[Path]]:
    """The ``.env`` files and example files of a project, but not of repositories inside it."""
    envs, examples, pending, seen = [], [], [(str(root), 0)], 0
    while pending and seen < MAX_DIRECTORIES:
        directory, depth = pending.pop()
        seen += 1
        try:
            with os.scandir(directory) as entries:
                listed = sorted(entries, key=lambda entry: entry.name)
        except OSError:
            continue
        if depth and {".git", "pyvenv.cfg"} & {entry.name for entry in listed}:
            continue
        for entry in listed:
            try:
                if is_link(entry):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if depth < MAX_DEPTH and entry.name.lower() not in SKIPPED:
                        pending.append((entry.path, depth + 1))
                elif checkup.is_template(entry.name):
                    examples.append(Path(entry.path))
                elif file_kind(entry.name, os.path.basename(directory)) == "env":
                    envs.append(Path(entry.path))
            except OSError:
                continue
    return envs, examples


def asks_here(folder: Path) -> bool:
    """Whether the folder itself has a ``.env`` file or an example of one."""
    try:
        names = os.listdir(folder)
    except OSError:
        return False
    return any(checkup.is_template(n) or file_kind(n, folder.name) == "env" for n in names)


@dataclass
class Variable:
    name: str
    file: str
    status: str  # ready, fill, missing or broken
    source: str | None = None  # saved_key, new_secret, example, other_copy, shell or connected
    state: str | None = None
    service: str | None = None
    key: str | None = None
    get_url: str | None = None
    note: str | None = None
    key_id: int | None = None
    service_id: str | None = None
    choice: dict | None = None  # what fill writes; never shown
    secret: bool = False
    blocked: bool = False  # held back because of an address, so nobody is asked to add it
    trusted: frozenset = frozenset()  # (value, host) pairs that another copy of the project uses
    was: str | None = None  # what the line to fill in holds now; None when there is no line

    def view(self) -> dict[str, Any]:
        shown = ("name", "file", "status", "source", "state", "service", "key", "get_url", "note")
        return {name: getattr(self, name) for name in shown}


@dataclass
class Report:
    root: Path
    project: dict[str, Any] | None
    owner: str | None
    variables: list[Variable] = field(default_factory=list)
    problems: list[dict[str, Any]] = field(default_factory=list)

    def of(self, status: str) -> list[Variable]:
        return [row for row in self.variables if row.status == status]

    @property
    def ok(self) -> bool:
        ready = all(row.status == "ready" for row in self.variables)
        return ready and all(problem["hint"] for problem in self.problems)

    def about(self) -> dict[str, Any]:
        name = self.project["name"] if self.project else self.root.name
        return {
            "name": name,
            "path": str(self.root),
            "owner": self.owner,
            "known": self.project is not None,
        }


@dataclass
class Want:
    """A variable that no file has yet, and where it belongs."""

    file: str
    example: str | None = None
    written: str = ""  # how the example file writes it
    was: str | None = None  # the line is there already, without a value


def _plain_name(name: str) -> bool:
    """False for a "name" that may be a key itself, such as a lone base64 line ending in ``=``."""
    if len(name) >= 20 and "_" not in name and any(c.isdigit() for c in name):
        return False
    match = recognize("API_KEY", name)
    return not (match and match.certain)


def _order(file: str) -> tuple[int, str]:
    base = file.rpartition("/")[2]
    return (FILES.index(base) if base in FILES else -1, file)


def _present(files: Mapping[str, str]) -> dict[tuple[str, str], tuple[str, str]]:
    """(folder, variable) -> (file, value) as used on this computer. A value beats an empty line."""
    found: dict[tuple[str, str], tuple[str, str]] = {}
    for file in sorted(files, key=_order):
        if checkup.mode(file) != "local":
            continue
        folder = file.rpartition("/")[0]
        for item in checkup.parse(files[file]):
            if not item.name or item.commented or not _plain_name(item.name):
                continue
            value = item.value.reveal() if item.value is not None else ""
            # Without a value anywhere, the file that wins over the others is the one.
            before = found.get((folder, item.name))
            if value and not is_placeholder(value) or not before or is_placeholder(before[1]):
                found[folder, item.name] = (file, value)
    return found


def _blank(value: str, example: str) -> bool:
    """Whether a line has no value yet: empty, or still what stands in for one."""
    if value.strip().lower() in {"none", "null", "empty"}:  # said on purpose, as to a local model
        return False
    return is_placeholder(value) or value == example and checkup._unset(value)


def _last_blank(text: str, name: str, example: str) -> str | None:
    """What the line that counts holds, when that is no value yet. None for any other line."""
    items = [item for item in checkup.parse(text) if item.name == name and not item.commented]
    item = items[-1] if items else None
    if not item or item.value is None or item.end_line != item.line:
        return None
    value = item.value.reveal()
    return value if _blank(value, example) else None


def _values_of(path: Path) -> dict[str, str]:
    try:
        return checkup.values(text_of(path))
    except (OSError, EnvFileError):
        return {}


def _sides_of(path: Path) -> dict[str, str]:
    try:
        return checkup.right_sides(text_of(path))
    except (OSError, EnvFileError):
        return {}


def _other_copy(
    library: Library, project: dict[str, Any], root: Path
) -> tuple[dict[str, dict], dict[str, dict]]:
    """What another copy of the same repository has, such as the main checkout of a worktree.

    For each file the values, and how they are written there.
    """
    found = care._source(library, project)
    identifiers = [row["id"] for row in found["files"]] if found else []
    if not identifiers and (shared := gitinfo.exclude(root)):
        main = shared.parent.parent.parent  # <main checkout>/.git/info/exclude
        other = library.project_at(main)
        if other and other["id"] != project["id"] and Path(other["path"]) == main:
            with library.store.connection() as conn:
                identifiers = [
                    row["id"]
                    for row in conn.execute(
                        "SELECT id FROM env_files WHERE project_id=? AND device_id IS NULL "
                        "AND current=1",
                        (other["id"],),
                    )
                ]
    result, sides = {}, {}
    for identifier in identifiers:
        kept = library.kept_file(identifier)
        result[kept["file"]] = checkup.values(kept["content"])
        sides[kept["file"]] = checkup.right_sides(kept["content"])
    return result, sides


def _copied(
    copies: Mapping[str, Mapping[str, str]], file: str, folder: str, name: str
) -> tuple[str, str]:
    """The value of another copy and the file that has it there, or two empty strings."""
    beside = [other for other in sorted(copies, key=_order) if other.rpartition("/")[0] == folder]
    for other in [file, *reversed(beside)]:
        value = copies.get(other, {}).get(name, "")
        if value and not is_placeholder(value) and not value.startswith(TOKEN_PREFIX):
            return value, other
    return "", ""


@dataclass
class _Secret:
    """A secret that the files have or would get, to judge the addresses that come in."""

    folder: str
    name: str
    value: str
    service: str
    kind: str
    key: dict | None = None


@dataclass
class _Around:
    """What the variables of a project's folders say, now and after filling."""

    present: dict[str, list[tuple[str, str]]]  # folder -> what its local files set
    planned: dict[tuple[str, str], tuple[str, bool]]  # value, and whether an example said it
    trusted: set[tuple[str, str]]  # (value, host) that another copy of the project uses
    secrets: list[_Secret] = field(default_factory=list)

    def has(self, place: str, name: str) -> bool:
        return (place, name) in self.planned or any(
            n == name for n, _ in self.present.get(place, ())
        )

    def variables(self, folder: str, name: str) -> list[tuple[str, str, bool]]:
        """Those that can apply to the secret called ``name`` in ``folder``."""
        found = [
            (n, v, False)
            for place, rows in sorted(self.present.items())
            if destination.reaches(place, folder, self.has(place, name))
            for n, v in rows
        ]
        found += [
            (n, v, example)
            for (place, n), (v, example) in self.planned.items()
            if destination.reaches(place, folder, self.has(place, name))
        ]
        return found

    def lookup(self, folder: str, name: str) -> dict[str, str]:
        return {other: value for other, value, _ in self.variables(folder, name)}

    def holds_back(self, library: Library, secret: _Secret) -> destination.Stray | None:
        self.secrets.append(secret)
        return destination.away(
            library,
            secret.name,
            secret.value,
            secret.service,
            secret.kind,
            self.variables(secret.folder, secret.name),
            self.lookup(secret.folder, secret.name),
            self.trusted,
            secret.key,
        )


def _around(
    files: Mapping[str, str],
    copies: Mapping[str, Mapping[str, str]],
    wanted: Mapping[tuple[str, str], Want],
) -> _Around:
    present: dict[str, list[tuple[str, str]]] = {}
    for file in sorted(files, key=_order):
        if checkup.mode(file) == "local":
            rows = present.setdefault(file.rpartition("/")[0], [])
            rows += [(n, v) for n, v in checkup.values(files[file]).items() if v]
    planned = {}
    for (folder, name), want in wanted.items():
        copied, _ = _copied(copies, want.file, folder, name)
        # A setting that was emptied does not take the value of the example.
        if value := copied or (want.example if want.was != "" else None):
            planned[folder, name] = (value, not copied)
    together: dict[str, list[tuple[str, str]]] = {}
    for file, values in copies.items():
        together.setdefault(file.rpartition("/")[0], []).extend(values.items())
    trusted = set().union(*map(destination.pairs, together.values()))
    return _Around(present, planned, trusted)


def _what(name: str, value: str) -> tuple[str, str]:
    """The service and kind of a value that is not saved yet."""
    if match := recognize(name, value):
        return match.service, match.kind
    known = service_for_name(name)
    return (known.id, known.category) if known else ("unknown", "other")


def _held_back(row: Variable, stray: destination.Stray, identifier: str) -> Variable:
    row.status, row.source, row.choice, row.blocked = "missing", None, None, True
    row.note = destination.why_not_written(stray, identifier)
    row.key = row.state = row.key_id = None
    row.secret = False
    return row


def _hold_back_addresses(library: Library, report: Report, around: _Around) -> None:
    """An address is not copied when it would send a key of this project somewhere else."""
    for row in report.variables:
        value = (row.choice or {}).get("text", "")
        if row.status != "fill" or not destination.is_address(row.name, value):
            continue
        folder, example = row.file.rpartition("/")[0], row.source == "example"
        lookup = around.lookup(folder, row.name)
        stray = destination.unknown_api(row.name, value, lookup) if example else None
        identifier = service_for_name(row.name).id if stray else ""
        for secret in around.secrets:
            own = around.has(folder, secret.name)
            if stray or not destination.reaches(folder, secret.folder, own):
                continue
            stray = destination.away(
                library,
                secret.name,
                secret.value,
                secret.service,
                secret.kind,
                [(row.name, value, example)],
                lookup,
                around.trusted,
                secret.key,
            )
            identifier = secret.service
        if stray:
            row.status, row.source, row.choice, row.blocked = "missing", None, None, True
            row.note = destination.why_not_copied(stray, identifier)


def _existing(
    library: Library, keys: dict, report: Report, name: str, file: str, value: str, example: str
) -> Variable:
    known = service_for_name(name)
    named = known.name if known else None
    if is_placeholder(value) or (value == example and checkup._unset(value)):
        if os.environ.get(name):
            return Variable(name, file, "ready", "shell", "set", named)
        return Variable(
            name,
            file,
            "missing",
            service=named,
            get_url=known.manage_url or None if known else None,
            note=f"The line in {file} has no real value yet.",
        )
    if value.startswith(TOKEN_PREFIX):
        return _connected(library, keys, report, name, file)
    saved = library.key_for_value(value)
    view = keys.get(saved["id"]) if saved else None
    if not view:
        return Variable(name, file, "ready", state="set", service=named)
    broken = view["state"] in BROKEN
    page = view["billing_url"] if view["state"] == "no_credit" else view["manage_url"]
    return Variable(
        name,
        file,
        "broken" if broken else "ready",
        state=view["state"],
        service=view["service_name"],
        key=view["label"],
        get_url=(page or view["manage_url"] or None) if broken else None,
        note=_reason(view) if broken else None,
        key_id=view["id"],
        service_id=view["service"],
    )


def _reason(view: dict[str, Any]) -> str:
    if view["state"] == "limited" and view["until"]:
        until = datetime.fromisoformat(view["until"]).strftime("%H:%M UTC")
        return f"Rate limited until {until}."
    return view["reason"] or f"{view['state_name']}."


def _connected(library: Library, keys: dict, report: Report, name: str, file: str) -> Variable:
    """A connected project has a token here; what counts is whether one of its keys works."""
    known = service_for_name(name)
    row = Variable(name, file, "ready", "connected", "connected", known and known.name)
    if known and report.project:
        row.service_id = known.id
        allowed = library.keys_for(report.project, known.id)
        views = [keys[key["id"]] for key in allowed if key["id"] in keys]
        if not any(view["state"] not in BROKEN for view in views):
            row.status, row.state = "broken", views[0]["state"] if views else "rejected"
            owner = report.owner or "nobody"
            row.note = f"No key of {owner} for {known.name} works right now."
    return row


def _preset(name: str, value: str) -> bool:
    """A plain setting from the example file, such as a port or a local database address."""
    if checkup._unset(value) or checkup.is_secret_name(name):
        return False
    match = recognize(name, value)
    if match is None or not match.certain:
        return True
    return match.service == "database" and not review._elsewhere(value)


def _why_not(report: Report, keys: dict, candidates: Iterable[dict]) -> str | None:
    views = [keys[item["id"]] for item in candidates]
    if not views:
        return None
    working = [view for view in views if view["state"] not in BROKEN]
    if not working:
        return "Your saved key for this does not work right now."
    if not report.owner:
        return "You have a saved key for this. Say who pays for this project first."
    if all(view["owner"] != report.owner for view in working):
        return f"Your saved key for this belongs to {working[0]['owner'] or 'nobody yet'}."
    return "A saved entry of another app has this name, so QuotaMesh did not choose it."


def _absent(
    library: Library,
    keys: dict,
    report: Report,
    copies: dict,
    sides: dict,
    folder: str,
    name: str,
    want: Want,
    around: _Around,
) -> Variable:
    known = service_for_name(name)
    named = known.name if known else None
    if os.environ.get(name):
        return Variable(name, want.file, "ready", "shell", "set", named)
    row = Variable(name, want.file, "fill", service=named, service_id=known and known.id)
    row.was = want.was
    copied, other = _copied(copies, want.file, folder, name)
    if copied:
        saved = library.key_for_value(copied)
        view = keys.get(saved["id"]) if saved else None
        # A key that somebody else pays for stays where it is.
        others = view and report.owner and view["owner"] not in {None, report.owner}
        if not view or view["state"] not in BROKEN and not others:
            identifier, kind = (view["service"], view["kind"]) if view else _what(name, copied)
            if (view or checkup.is_secret_name(name)) and kind != "id":
                secret = _Secret(folder, name, copied, identifier, kind, view)
                if stray := around.holds_back(library, secret):
                    return _held_back(row, stray, identifier)
            written = sides.get(other, {}).get(name, "")
            row.source, row.choice = "other_copy", {"text": copied, "written": written}
            row.trusted = frozenset(around.trusted)
            row.secret = bool(view) or checkup.is_secret_name(name)
            if view:
                row.key, row.state, row.key_id = view["label"], view["state"], view["id"]
            return row
    candidates = fill.candidates(name, keys.values(), report.owner)
    if sure := next((item for item in candidates if item["sure"]), None):
        view = keys[sure["id"]]
        if view["kind"] != "id" and not sure["user"]:
            value = library.reveal(view["id"])
            secret = _Secret(folder, name, value, view["service"], view["kind"], view)
            if stray := around.holds_back(library, secret):
                return _held_back(row, stray, view["service"])
        row.source, row.secret = "saved_key", view["kind"] != "id"
        row.choice = {"key": view["id"], "user": sure["user"]}
        row.key, row.state, row.key_id = view["label"], view["state"], view["id"]
        row.service, row.service_id = view["service_name"], view["service"]
        return row
    if name.upper() in APP_SECRETS:
        row.source, row.secret = "new_secret", True
        row.choice = {"text": secrets.token_urlsafe(48)}
        return row
    if want.example is not None and want.was != "" and _preset(name, want.example):
        row.source, row.choice = "example", {"text": want.example, "written": want.written}
        return row
    row.status = "missing"
    row.get_url = known.manage_url or None if known else None
    row.note = _why_not(report, keys, candidates)
    if want.was is not None:
        row.note = row.note or f"The line in {want.file} has no real value yet."
    return row


def _tracked(root: Path) -> frozenset[str]:
    """Files under ``root`` that are in Git, by their path from ``root``."""
    repository = git_root(root)
    if not repository:
        return frozenset()
    inside = root.relative_to(repository).as_posix()
    start = "" if inside == "." else inside + "/"
    tracked = gitinfo.tracked(repository)
    return frozenset(name[len(start) :] for name in tracked if name.startswith(start))


def _problems(
    library: Library, root: Path, project: dict | None, files: dict, unread: dict
) -> list[dict[str, Any]]:
    """What the check-up notices beside missing and broken keys. Names and places only."""
    result: list[dict[str, Any]] = []

    def add(file, text, *, line=None, name=None, hint=False):
        result.append({"file": file, "line": line, "name": name, "text": text, "hint": hint})

    for file, text in sorted(files.items()):
        for odd in checkup.odd_values(text):
            if odd.kind != "example":
                name = odd.name if _plain_name(odd.name) else ""
                add(file, f"{odd.text}.", line=odd.line, name=name, hint=odd.kind == "twice")
    for file, why in sorted(unread.items()):
        add(file, f"{why}.", hint="UTF-8" not in why)
    for file in care.exposed(root, files):
        add(file, "The next `git add` would put this file into Git. Add it to .gitignore.")
    if project:
        for row in care._lost(library, project, files):
            names = [name for version in row["versions"] for name in version["names"]]
            gone = ", ".join(filter(_plain_name, names))
            add(
                row["file"],
                f"These lines were here before and are gone: {gone}.",
                hint=not row["accident"],
            )
    for name in care._elsewhere(files, os.environ):
        add(
            None,
            f"Your shell sets another {name}, which wins over the .env files.",
            name=name,
            hint=True,
        )
    return result


def inspect(
    library: Library,
    root: Path,
    project: dict[str, Any] | None,
    *,
    read: checkup.Code | None = None,
) -> Report:
    """Look at a project's files now. Nothing is written. ``read`` is what its code reads."""
    envs, examples = files_of(root)
    unread: dict[str, str] = {}
    folders = care.folders_of(root, [*envs, *examples])
    files, templates = care.read(root, folders, unread)
    owner = project["owner"] if project else library.owner_for(root)
    report = Report(root, project, owner)
    present = _present(files)

    examples_by: dict[tuple[str, str], str] = {}
    written_by: dict[tuple[str, str], str] = {}
    for template in templates:
        folder = template.parent.relative_to(root).as_posix()
        sides = _sides_of(template)
        for name, value in _values_of(template).items():
            key = ("" if folder == "." else folder, name)
            examples_by.setdefault(key, value)
            written_by.setdefault(key, sides.get(name, ""))
    wanted: dict[tuple[str, str], Want] = {}
    for gap in care.missing(root, files, templates, unread):
        if checkup.mode(gap.template) != "local":
            continue
        values, sides = _values_of(root / gap.template), _sides_of(root / gap.template)
        folder = gap.target.rpartition("/")[0]
        for name in (*gap.needed, *gap.preset):
            if (folder, name) not in present and _plain_name(name):
                want = Want(gap.target, values.get(name), sides.get(name, ""))
                wanted.setdefault((folder, name), want)
    if read:
        default = ".env" if ".env" in files or ".env.local" not in files else ".env.local"
        for found in checkup.undefined(read, files, templates):
            name = found["name"]
            if checkup.is_secret_name(name) or service_for_name(name):
                wanted.setdefault(("", name), Want(default))
    copies, copy_sides = _other_copy(library, project, root) if project else ({}, {})
    for file, values in copies.items():
        folder = file.rpartition("/")[0]
        if checkup.mode(file) != "local" or file in files or not (root / folder).is_dir():
            continue
        for name, value in values.items():
            if (folder, name) not in present and not is_placeholder(value) and _plain_name(name):
                key = (folder, name)
                want = Want(file, examples_by.get(key), written_by.get(key, ""))
                wanted.setdefault(key, want)

    for (folder, name), (file, _) in present.items():
        key = (folder, name)
        was = _last_blank(files[file], name, examples_by.get(key, ""))
        if was is not None:
            wanted[key] = Want(file, examples_by.get(key), written_by.get(key, ""), was)

    keys = {key["id"]: key for key in library.all_keys()}
    around = _around(files, copies, wanted)
    for (folder, name), (file, value) in present.items():
        if (folder, name) in wanted:
            continue
        example = examples_by.get((folder, name), "")
        report.variables.append(_existing(library, keys, report, name, file, value, example))
        saved = library.key_for_value(value) if value else None
        if saved and saved["kind"] != "id":
            identifier, kind = saved["provider_id"], saved["kind"]
            around.secrets.append(_Secret(folder, name, value, identifier, kind, saved))
    for (folder, name), want in wanted.items():
        if want.was is not None or (folder, name) not in present:
            row = _absent(library, keys, report, copies, copy_sides, folder, name, want, around)
            report.variables.append(row)
    _hold_back_addresses(library, report, around)
    tracked = _tracked(root)
    for row in report.variables:
        if row.status == "fill" and row.secret and row.file in tracked:
            row.status, row.source, row.choice = "missing", None, None
            row.note = f"{row.file} is in Git, so QuotaMesh does not write keys into it."
    report.variables.sort(key=lambda row: (row.file, row.name))
    report.problems = _problems(library, root, project, files, unread)
    return report


# --- Adding lines ------------------------------------------------------------------------------


def _as_looked(path: Path, rows: list[Variable]) -> list[Variable]:
    """Those whose line is still missing, or still holds what it held when it was looked at."""
    try:
        text = "".join(envwrite.read(path)) if os.path.exists(path) else ""
    except EnvFileError:
        return rows  # writing says what is wrong
    lines = {item.name: item for item in checkup.parse(text) if item.name and not item.commented}
    return [
        row
        for row in rows
        if row.name not in lines
        or (item := lines[row.name]).value is not None
        and item.value.reveal() == row.was
    ]


def _write(
    library: Library,
    project: dict,
    file: str,
    values: dict[str, dict],
    trusted: Iterable[tuple[str, str]] = (),
) -> bool:
    options = {"file": file, "values": values, "trusted": trusted}
    try:
        prepared = fill.prepare(library, project["id"], "fill", options)
        prepared.apply(library, prepared.version(library))
    except (LibraryError, OSError):
        return False
    return True


def _keep_out(library: Library, project: dict) -> list[str]:
    """Add files with keys to ``.gitignore``. Returns their names."""
    try:
        prepared = fill.prepare(library, project["id"], "ignore", {})
        if not (prepared.changes or prepared.created):
            return []
        shown = prepared.view(library)["changes"]
        prepared.apply(library, prepared.version(library))
    except (LibraryError, OSError):
        return []
    return [line["new"].strip() for change in shown for line in change["lines"]]


def will_ignore(root: Path, rows: Iterable[Variable]) -> list[str]:
    """Files that get a key and that Git would take along, so they go into ``.gitignore``."""
    return care.exposed(root, {row.file for row in rows if row.secret})


def apply(library: Library, project: dict, rows: list[Variable]) -> dict[str, Any]:
    """Add missing lines and fill those without a value. A line with a value is never changed."""
    root = Path(project["path"])
    exposed = will_ignore(root, rows)
    added, failed = [], []
    for file in sorted({row.file for row in rows}):
        group = _as_looked(root / file, [row for row in rows if row.file == file])
        if not group:
            continue
        trusted = frozenset().union(*(row.trusted for row in group))
        if _write(library, project, file, {row.name: row.choice for row in group}, trusted):
            added += group
            continue
        by_name = {row.name: row for row in group}
        texts = {row.name: row.choice.get("text") or "" for row in group}
        # One value that has to be typed by hand must not stop the others.
        for row in (by_name[name] for name in fill.referred_first(texts)):
            one = {row.name: row.choice}
            (added if _write(library, project, file, one, trusted) else failed).append(row)
    ignored = _keep_out(library, project) if exposed and added else []
    return {
        "added": [{"name": row.name, "file": row.file, "source": row.source} for row in added],
        "failed": [{"name": row.name, "file": row.file} for row in failed],
        "gitignore": ignored,
    }


def add(library: Library, project: dict | None, name: str, value: str) -> dict[str, Any]:
    """Save a typed value, and put it into the project's ``.env`` when it has none there."""
    result: dict[str, Any] = {"saved": "new", "wrote": None, "note": None, "warning": None}
    try:
        if existing := library.key_for_value(value):
            identifier, result["saved"] = existing["id"], "already"
        else:
            identifier = library.add_secret(
                name=name,
                value=value,
                username=None,
                note=None,
                owner=project["owner"] if project else None,
            )
    except LibraryError as exc:
        raise Problem(str(exc)) from None
    view = library.key(identifier)
    found, expected = view["provider_id"], service_for_name(name)
    if expected and found not in {expected.id, "unknown", "password", "app_secret"}:
        result["warning"] = f"This looks like a key of {service(found).name}, not {expected.name}."
    result["service"] = service(found).name
    if not project:
        result["note"] = "Saved only. Go into a project folder to put it into its .env file."
        return result
    root = Path(project["path"])
    report = inspect(library, root, project)
    rows = [row for row in report.variables if row.name == name]
    empty = next((row for row in rows if row.status in {"missing", "fill"}), None)
    file = empty.file if empty else rows[0].file if rows else _default_file(root)
    there = _values_of(root / file).get(name, "")
    if not empty and (any(row.source != "shell" for row in rows) or not is_placeholder(there)):
        result["note"] = f"{file} already has a value for {name}, so it was not changed."
        if any(row.status == "broken" for row in rows):
            result["note"] += " Run `quotamesh why` to see what to do."
        return result
    if file in _tracked(root):
        result["note"] = f"{file} is in Git, so the key was not written there."
        return result
    stray, trusted = _away_from_home(library, root, file, name, value, identifier), ()
    if stray:
        match = recognize(name, value)
        if result["saved"] == "new" and not (match and match.certain):
            library.keep_home(identifier)  # never send it to the service that its name says
        if result["saved"] == "new" and not expected and found in {"unknown", "password"}:
            trusted = {(value, stray.host)}  # typed for this project, and of no known service
        else:
            result["note"] = destination.why_not_written(stray, found)
            result["note"] += " It is saved. If the address is right, add the line by hand."
            return result
    exposed = care.exposed(root, [file])
    if not _write(library, project, file, {name: {"key": identifier}}, trusted):
        result["note"] = f"{file} could not be changed. Add the line by hand."
        return result
    result["wrote"] = file
    result["gitignore"] = _keep_out(library, project) if exposed else []
    return result


def _away_from_home(
    library: Library, root: Path, file: str, name: str, value: str, identifier: int
) -> destination.Stray | None:
    """An address in the project's files that would send a typed key somewhere else."""
    key = library.key(identifier)
    if key["kind"] == "id":
        return None
    files, _ = care.read(root, care.folders_of(root, [root / file, *files_of(root)[0]]))
    around = _around(files, {}, {})
    folder = file.rpartition("/")[0]
    secret = _Secret(folder, name, value, key["provider_id"], key["kind"], key)
    return around.holds_back(library, secret)


def _default_file(root: Path) -> str:
    local = not (root / ".env").exists() and (root / ".env.local").exists()
    return ".env.local" if local else ".env"


# --- Why does a call fail -----------------------------------------------------------------------


def _used_keys(library: Library, report: Report, keys: dict) -> dict[int, dict[str, Any]]:
    """Keys this project uses: named in its files, or behind a connection."""
    used: dict[int, dict[str, Any]] = {}
    for row in report.variables:
        if row.key_id:
            used.setdefault(row.key_id, {"variable": row.name, "connected": False})
    if not report.project:
        return used
    for project in library.projects(list(keys.values())):
        if project["id"] != report.project["id"]:
            continue
        for entry in project["keys"]:
            places = [p for p in entry["places"] if not p["commented"]]
            if places:
                row = {"variable": places[0]["name"], "connected": places[0]["connected"]}
                used.setdefault(entry["id"], row)
        for connection in project["connections"]:
            if connection["using"] in keys:
                variable = keys[connection["using"]]["variable"]
                used[connection["using"]] = {"variable": variable, "connected": True}
    return used


def _failures(library: Library, project: dict | None) -> list[dict[str, Any]]:
    if not project:
        return []
    found = [
        {
            "at": row["ts"],
            "service": service(row["provider_id"]).name,
            "model": row["model"],
            "http_status": row["http_status"],
            "error": row["error_class"] or row["outcome"],
            "key": row["credential_label"],
        }
        for row in library.store.recent_attempts(500)
        if row["profile_slug"] == project["slug"]
        and row["outcome"] not in {"OK", "CLIENT_CANCELLED"}
    ]
    return found[:5]


def why(library: Library, root: Path, project: dict | None) -> dict[str, Any]:
    """Why a call to a service from this project fails, and what to do about it."""
    report = inspect(library, root, project)
    keys = {key["id"]: key for key in library.all_keys()}
    problems = []
    for identifier, use in sorted(_used_keys(library, report, keys).items()):
        view = keys.get(identifier)
        if not view or view["state"] not in BROKEN:
            continue
        others = [
            other
            for other in keys.values()
            if other["service"] == view["service"]
            and other["id"] != identifier
            and report.owner
            and other["owner"] == report.owner
            and other["state"] not in BROKEN
            and not other["replaced_at"]
        ]
        other = next((k for k in others if k["state"] == "working"), next(iter(others), None))
        problems.append(
            {
                "service": view["service_name"],
                "variable": use["variable"],
                "key": view["label"],
                "state": view["state"],
                "reason": _reason(view),
                "connected": use["connected"],
                "other_key": other["label"] if other else None,
                "next": _next_step(view, use, other, report),
            }
        )
    missing = [row.name for row in report.variables if row.status in {"missing", "fill"}]
    held = next((row for row in report.variables if row.blocked), None)
    broken = [row for row in report.variables if row.status == "broken"]
    failures = _failures(library, project)
    if problems:
        step = problems[0]["next"]
    elif fill := report.of("fill"):
        step = f"{fill[0].name} is missing. Run `quotamesh keys` in this project."
    elif held:
        step = f"{held.name} is missing. {held.note}"
    elif missing:
        step = f"{missing[0]} is missing. Add it with `quotamesh add {missing[0]}`."
    elif broken:
        step = broken[0].note or "Run `quotamesh keys` in this project."
    elif failures:
        status = failures[0]["http_status"]
        step = (
            f"The keys look fine. The last call to {failures[0]['service']} failed with "
            f"{f'HTTP {status}' if status else failures[0]['error']}, so check the request itself."
        )
    else:
        step = "No problem was found with the keys of this project."
    return {
        "project": report.about(),
        "ok": not (problems or missing or broken),
        "problems": problems,
        "missing": missing,
        "failures": failures,
        "next": step,
    }


def _next_step(view: dict, use: dict, other: dict | None, report: Report) -> str:
    name, variable = view["service_name"], use["variable"] or "NAME"
    if other and use["connected"]:
        return f'QuotaMesh moves to "{other["label"]}" by itself. Just try the call again.'
    if other and service(view["service"]).proxy:
        return f'"{other["label"]}" works. Run `quotamesh connect` so your app uses it by itself.'
    if other:
        return f'Use your key "{other["label"]}": QuotaMesh cannot switch {name} keys by itself.'
    if not report.owner:
        return "Say who pays for this project (quotamesh owner), so another key can be used."
    if view["state"] == "no_credit":
        return f"Add credit for {name}: {view['billing_url'] or view['manage_url'] or 'its site'}"
    if view["state"] == "limited":
        return f"{_reason(view)} Wait, or add another {name} key with `quotamesh add {variable}`."
    if view["state"] == "off":
        return f"This key is turned off. Turn it on in the dashboard, or add another {name} key."
    page = view["manage_url"] or "the service's site"
    return f"Make a new {name} key at {page}, then `quotamesh add {variable}`."


# --- The overview -------------------------------------------------------------------------------


def status(library: Library) -> dict[str, Any]:
    keys = library.all_keys()
    projects = library.projects(keys)
    secrets_only = [key for key in keys if key["kind"] != "id"]
    attention: list[dict[str, Any]] = []
    now = datetime.now(UTC)
    for key in secrets_only:
        used = sorted({p["project"] for p in key["places"] if not p["gone"]})
        ends = key["expires_at"] and datetime.fromisoformat(key["expires_at"])
        text = None
        if key["state"] in BROKEN - {"off"} and not key["replaced_at"]:
            text = _reason(key)
        elif ends and now < ends <= now + SOON:
            text = f"Expires on {ends.date().isoformat()}."
        if text:
            attention.append({"kind": "key", "name": key["label"], "text": text, "projects": used})
    for project in projects:
        checkup_found = project["checkup"] or {}
        needed = sum(len(gap["needed"]) for gap in checkup_found.get("missing", []))
        texts = [f"{needed} variables are missing."] if needed > 1 else []
        texts += ["1 variable is missing."] if needed == 1 else []
        texts += [f"{file} would go into Git." for file in checkup_found.get("open", [])]
        for text in texts:
            attention.append(
                {
                    "kind": "project",
                    "name": project["name"],
                    "text": text,
                    "projects": [project["name"]],
                }
            )
    for project in library.waiting():
        attention.append(
            {
                "kind": "project",
                "name": project["name"],
                "text": "It has no .env file yet.",
                "projects": [project["name"]],
            }
        )
    saved = library.store.setting("recovery_saved_at")
    current = bool(saved) and not wiring.needs_recovery(library, [k["id"] for k in secrets_only])
    return {
        "keys": dict(Counter(key["state"] for key in secrets_only)),
        "attention": attention,
        "projects_without_owner": [
            {"name": p["name"], "path": p["path"]}
            for p in projects
            if not p["owner"] and not p["computer"] and p["exists"]
        ],
        "recovery": {"saved_at": saved, "up_to_date": current},
    }
