"""Help with a project's files: fill, bring back, repair, keep out of Git, make an example.

Like Connect, every change is prepared first, shown line by line with shortened values, and made
only while the files are still what was shown.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from quotamesh import care, checkup, envwrite
from quotamesh.envfile import Assignment, EnvFileError, assignments, decode, text_of
from quotamesh.envwrite import Edit
from quotamesh.library import Library, LibraryError
from quotamesh.recognize import TOKEN_PREFIX, recognize, service_for_name, words
from quotamesh.scan import file_kind, read_file
from quotamesh.services import service
from quotamesh.vault import WORDS, mask
from quotamesh.wiring import Change, _show, _write

BROKEN = frozenset(["rejected", "expired", "no_credit", "blocked", "off"])
# A setting that may be shown. The path of an address can be a secret, as with webhooks.
PLAIN = re.compile(rf"(?:https?://[^@?/]*{WORDS}|[\w .,-]{{1,24}})")
# Entries of one app. That another app of the same owner has one proves nothing.
OWN = frozenset(["database", "password", "app"])


@dataclass
class Prepared:
    """Changes to files that exist, and whole new files."""

    project: dict[str, Any]
    changes: list[Change] = field(default_factory=list)
    created: list[tuple[Path, str, list[dict]]] = field(default_factory=list)

    def version(self, library: Library) -> str:
        content = [[c.file, [asdict(edit) for edit in c.edits]] for c in self.changes]
        content += [[str(path), text] for path, text, _ in self.created]
        return library.store.vault.digest(json.dumps(content))[:32]

    def view(self, library: Library) -> dict[str, Any]:
        root = self.project["path"]
        return {
            "version": self.version(library),
            "changes": [
                {"file": library.short_name(c.file, root), "new": False, "lines": c.shown}
                for c in self.changes
            ]
            + [
                {"file": library.short_name(str(path), root), "new": True, "lines": shown}
                for path, _, shown in self.created
            ],
        }

    def apply(self, library: Library, version: str) -> int:
        if not self.changes and not self.created:
            raise LibraryError("There is nothing to change.")
        if self.version(library) != version:
            raise LibraryError("The files changed in the meantime. Look at the new lines first.")
        if there := next((path.name for path, *_ in self.created if os.path.lexists(path)), None):
            raise LibraryError(f"{there} already exists, so nothing was changed.")
        try:
            _write(self.changes)
        except EnvFileError as exc:
            raise LibraryError(str(exc)) from None
        for path, text, _ in self.created:
            _create(path, text)
        root = Path(self.project["path"])
        for path in [Path(c.file) for c in self.changes] + [path for path, *_ in self.created]:
            if file_kind(path.name, path.parent.name) == "env":
                library.record_file(path, root, read_file(path))
        library.look_again(self.project["id"])
        return len(self.changes) + len(self.created)


def _create(target: Path, text: str) -> None:
    """Write a file that does not exist yet. One with secrets is readable for its owner only."""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        secret = file_kind(target.name, target.parent.name) == "env"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        descriptor = os.open(target, flags, 0o600 if secret else 0o644)
    except FileExistsError:
        raise LibraryError(f"{target.name} already exists, so it was left as it is.") from None
    except OSError:
        raise LibraryError(f"{target.name} could not be created there.") from None
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(text.encode("utf-8"))


def _hint(name: str, value: str) -> str:
    match = recognize(name, value)
    if match is None and not checkup.is_secret_name(name) and PLAIN.fullmatch(value):
        return value  # an ordinary setting such as a port
    return mask(value, match.kind if match else "other")


def _inside(project: dict[str, Any], file: str) -> Path:
    root = Path(project["path"]).resolve()
    target = (root / file).resolve()
    if not target.is_relative_to(root):
        raise LibraryError("This file is outside the project.")
    return target


def _env(project: dict[str, Any], file: str) -> Path:
    target = _inside(project, file)
    if file_kind(target.name, target.parent.name) != "env":
        raise LibraryError("This file cannot be changed here.")
    return target


def candidates(name: str, keys: Iterable[dict[str, Any]], owner: str | None) -> list[dict]:
    """Saved entries that could be the value of a variable, the best one first.

    ``sure`` marks the one that may be chosen beforehand: paid by the same person as the project,
    not known to be broken, and not the database or password of another app.
    """
    upper, known, found = name.upper(), service_for_name(name), []
    for key in keys:
        used_as = {place["name"].upper() for place in key["places"] + key["elsewhere"]}
        same_name = upper in used_as or (key["variable"] or "").upper() == upper
        half = service(key["service"]).username.upper() == upper and key["username"]
        fits = (
            known is not None
            and known.id == key["service"]
            and checkup.is_secret_name(name)
            and key["kind"] not in {"id", "password"}
            # STRIPE_WEBHOOK_SECRET is not filled with a Stripe API key.
            and "WEBHOOK" not in words(name)
            and key["checkable"]
        )
        if not (same_name or half or fits) or key["replaced_at"]:
            continue
        works, mine = key["state"] not in BROKEN, key["owner"] == owner
        found.append(
            {
                "id": key["id"],
                "user": bool(half and not same_name),
                "sure": bool(
                    works
                    and mine
                    and (owner or key["kind"] == "id")
                    and key["kind"] not in OWN
                    and not key["own_address"]
                ),
                "rank": (not works, not mine, not (same_name or half), key["id"]),
            }
        )
    found.sort(key=lambda item: item["rank"])
    return [
        {"id": item["id"], "user": item["user"], "sure": item["sure"] and not index}
        for index, item in enumerate(found)
    ]


# --- What the dialog shows ------------------------------------------------------------------------


def report(library: Library, identifier: int) -> dict[str, Any]:
    """Everything about one project's files, read now, also what its code asks for."""
    project = library.project(identifier)
    root = Path(project["path"])
    if not root.is_dir():
        raise LibraryError("This folder is missing.")
    found = library.look_again(identifier)
    if found is None:
        raise LibraryError("This works for project folders, not for this computer's tools.")
    view = next((p["checkup"] for p in library.projects() if p["id"] == identifier), None)
    # A folder without any .env file is no project yet, so nothing is known about its keys.
    found = {"mixed": []} | {k: v for k, v in (view or found).items() if k != "folders"}
    files, templates = care.read(root, care.folders_of(root, _known(root, found)))
    keys, code = library.all_keys(), checkup.read_code(root)

    def with_keys(name: str) -> dict[str, Any]:
        return {"name": name, "keys": candidates(name, keys, project["owner"])}

    return found | {
        "id": identifier,
        "name": project["name"],
        "path": project["path"],
        "owner": project["owner"],
        "missing": [
            row | {part: [with_keys(name) for name in row[part]] for part in ("needed", "preset")}
            for row in found["missing"]
        ],
        "undefined": [
            row | with_keys(row["name"]) for row in checkup.undefined(code, files, templates)
        ],
        "unused": checkup.unused(code, files) if code.complete else [],
        "compare": checkup.compare(files),
        "complete": code.complete,
        "git": (root / ".git/HEAD").exists() or (root / ".git").is_file(),
    }


def _known(root: Path, found: dict[str, Any]) -> list[Path]:
    return [root / file for file in found["files"] + found["examples"]]


# --- Preparing changes ----------------------------------------------------------------------------


def _line(prefix: str, name: str, value: str, end: str) -> str:
    text = checkup.quoted(value, shell := "export" in prefix)
    if shell and text[0] == '"' and re.search("[$`]", text):
        # A shell would run or replace a part of it.
        raise LibraryError(f"{name} has to be entered by hand, because of the signs in its value.")
    return f"{prefix}{name}={text}{end}"


def _comment(line: str, value: str) -> str:
    """What stands behind the value on its line, such as ``  # ask Anna``."""
    rest = line.partition("=")[2].rstrip("\r\n")
    behind = re.search(r"\s+#.*$", rest.partition(value)[2] if value else rest)
    return behind[0] if behind else ""


def _is_script(target: Path, lines: list[str], items: Iterable[Assignment]) -> bool:
    """Whether variables need ``export`` there, as in a file for direnv."""
    exported = [bool(re.match(r"\ufeff?\s*export\s", lines[item.line - 1])) for item in items]
    return target.name.lower() == ".envrc" or bool(exported) and all(exported)


def _append(change: Change, lines: list[str], added: list[tuple[str, dict[str, Any]]]) -> None:
    """New lines at the end. The last line gets a line break first when it has none."""
    end = next((envwrite.ending(line) for line in lines if envwrite.ending(line)), os.linesep)
    last = len(lines)
    if lines and not envwrite.ending(lines[-1]):
        closed = next((e for e in change.edits if e.line == last), None)
        edit = Edit(last, lines[-1], (closed.new if closed else lines[-1]) + end)
        change.edits = [e for e in change.edits if e is not closed] + [edit]
    # Inserted one after another at the same place, so the last one goes first.
    text = "".join(line + end for line, _ in added)
    change.edits.append(Edit(last + 1, None, text))
    change.shown.extend(
        shown | {"line": last + number} for number, (_, shown) in enumerate(added, start=1)
    )


def _set(target: Path, wanted: dict[str, str], whole: dict[str, str] | None = None) -> list[Change]:
    """Set variables in a file: in their own line when there is one, else at the end.

    ``whole`` has the complete lines of variables that come back just as they were.
    """
    try:
        lines = envwrite.read(target)
        items = list(assignments("".join(lines)))
    except EnvFileError as exc:
        raise LibraryError(str(exc)) from None
    change, added = Change(str(target), ""), []
    present = {item.name: item for item in items if item.name and not item.commented}
    script, whole = _is_script(target, lines, present.values()), whole or {}
    for name, value in wanted.items():
        item, hints = present.get(name), [(value, _hint(name, value))]
        if item is None:
            line = whole.get(name) or _line("export " if script else "", name, value, "")
            added.append((line, _show(0, None, line, hints)))
            continue
        old = lines[item.line - 1]
        if item.end_line != item.line or TOKEN_PREFIX in old:
            raise LibraryError(f"{name} has to be changed by hand.")
        mark = envwrite.BOM if old.startswith(envwrite.BOM) else ""
        prefix = re.match(r"\ufeff?(\s*(?:export\s+)?)", old).group(1)
        before = item.value.reveal() if item.value is not None else ""
        end = (_comment(old, before) if item.value is not None else "") + envwrite.ending(old)
        new = mark + _line(prefix, name, value, end)
        if name in whole:
            new = mark + whole[name] + envwrite.ending(old)
        if new == old:
            continue
        if before:
            hints.append((before, _hint(name, before)))
        # The longest text first, so a value inside another one is shortened as a whole.
        hints.sort(key=lambda pair: -len(pair[0]))
        change.edits.append(Edit(item.line, old, new))
        change.shown.append(_show(item.line, old, new, hints))
    if added:
        _append(change, lines, added)
    return [change] if change.edits else []


def _from_example(example: str, wanted: dict[str, str]) -> tuple[str, list[dict]]:
    """The text of a new file made from an example, and how its filled lines are shown."""
    lines, shown, written = example.lstrip(envwrite.BOM).splitlines(keepends=True), [], set()
    end = next((envwrite.ending(line) for line in lines if envwrite.ending(line)), os.linesep)
    for item in assignments("".join(lines)):
        if item.commented or item.name not in wanted or item.end_line != item.line:
            continue
        old, value = lines[item.line - 1], wanted[item.name]
        prefix = re.match(r"(\s*(?:export\s+)?)", old).group(1)
        lines[item.line - 1] = _line(prefix, item.name, value, envwrite.ending(old) or end)
        hints = [(value, _hint(item.name, value))]
        shown.append(_show(item.line, None, lines[item.line - 1], hints))
        written.add(item.name)
    if lines and not envwrite.ending(lines[-1]):
        lines[-1] += end
    for name, value in wanted.items():
        if name not in written:
            lines.append(_line("", name, value, end))
            shown.append(_show(len(lines), None, lines[-1], [(value, _hint(name, value))]))
    return "".join(lines), shown


def _listing(text: str) -> list[dict]:
    """The variables of a whole file, with shortened values."""
    return [
        _show(item.line, None, f"{item.name}={_hint(item.name, item.value.reveal())}", ())
        for item in assignments(text)
        if item.value is not None and not item.commented
    ]


def _values(library: Library, choices: dict[str, dict], example: dict[str, str]) -> dict[str, str]:
    wanted = {}
    for name, choice in choices.items():
        if not re.fullmatch(r"[A-Za-z_]\w{0,199}", name):
            raise LibraryError("A name has letters, digits and _ only.")
        if choice.get("key"):
            key = library.key(choice["key"])
            value = key["username"] if choice.get("user") else library.reveal(key["id"])
        elif choice.get("example"):
            value = example.get(name)
        else:
            value = (choice.get("text") or "").strip()
        if value:
            wanted[name] = value
    if not wanted:
        raise LibraryError("Choose or type at least one value.")
    return wanted


def fill(
    library: Library, project: dict, *, file: str, values: dict[str, dict], template: str = ""
) -> Prepared:
    """Set missing variables, in a new file made from the example when there is none yet."""
    target, text = _env(project, file), ""
    if template:
        path = _inside(project, template)
        if not checkup.is_template(path.name):
            raise LibraryError("This is not an example file.")
        try:
            text = text_of(path)
        except (OSError, EnvFileError):
            raise LibraryError(f"{path.name} could not be read.") from None
    wanted = _values(library, values, checkup.values(text))
    if target.exists():
        return Prepared(project, _set(target, wanted))
    return Prepared(project, created=[(target, *_from_example(text, wanted))])


def restore(library: Library, project: dict, *, file: str, names: list[str]) -> Prepared:
    """Bring lines back that an earlier version of a file had."""
    found = care.look(library, project)
    rows = next((row["versions"] for row in found["lost"] if row["file"] == file), [])
    wanted, whole, names = {}, {}, set(names)
    for row in rows:
        text = library.kept_file(row["id"])["content"]
        lines = text.splitlines(keepends=True)
        for item in checkup.parse(text):
            if item.value is None or item.commented or item.name not in names & set(row["names"]):
                continue
            wanted[item.name] = item.value.reveal()
            # With its quotes, as they decide what a program reads, and its comment.
            line = "".join(lines[item.line - 1 : item.end_line])
            whole[item.name] = line.lstrip(envwrite.BOM).rstrip("\r\n")
    if not wanted:
        raise LibraryError("These lines are there again.")
    return Prepared(project, _set(_env(project, file), wanted, whole))


def repair(library: Library, project: dict, *, file: str) -> Prepared:
    """Take out the spaces, hidden characters and curly quotes that crept into values."""
    target = _env(project, file)
    try:
        text = "".join(envwrite.read(target))
    except EnvFileError as exc:
        raise LibraryError(str(exc)) from None
    values = checkup.values(text)
    odd = {row.name for row in checkup.odd_values(text) if row.kind in checkup.FIXABLE}
    wanted = {name: checkup.mended(name, values[name]) for name in values if name in odd}
    return Prepared(project, _set(target, wanted))


def ignore(library: Library, project: dict, *, docker: bool = False) -> Prepared:
    """Keep the project's ``.env`` files out of Git, or out of its Docker image."""
    found = care.look(library, project)
    wanted = found["baked"]
    if not docker:
        # The plain name also covers the same file in other folders.
        names = {file: file.rpartition("/")[2] for file in found["open"]}
        names = [n if n.startswith(".") else f"/{file}" for file, n in names.items()]
        wanted = list(dict.fromkeys(names))
    target = Path(project["path"]) / (".dockerignore" if docker else ".gitignore")
    shown = [{"line": n, "old": None, "new": name} for n, name in enumerate(wanted, start=1)]
    if not wanted:
        return Prepared(project)
    if not target.exists():
        text = "".join(name + os.linesep for name in wanted)
        return Prepared(project, created=[(target, text, shown)])
    try:
        lines = envwrite.read(target)
    except EnvFileError as exc:
        raise LibraryError(str(exc)) from None
    change = Change(str(target), "")
    _append(change, lines, list(zip(wanted, shown, strict=True)))
    return Prepared(project, [change])


def example(library: Library, project: dict, *, file: str) -> Prepared:
    """Make an example file with the names only, or add the names that it lacks."""
    source = _env(project, file)
    try:
        text = decode(text_of(source))
    except (OSError, EnvFileError):
        raise LibraryError(f"{source.name} could not be read.") from None
    found, folder = care.look(library, project), file.rpartition("/")[0]
    beside = [name for name in found["examples"] if name.rpartition("/")[0] == folder]
    target = _inside(project, beside[0] if beside else f"{folder}/.env.example".lstrip("/"))
    new = checkup.example(text)
    if not target.exists():
        rows = enumerate(new.splitlines(), start=1)
        shown = [{"line": n, "old": None, "new": line} for n, line in rows]
        return Prepared(project, created=[(target, new, shown)])
    try:
        lines = envwrite.read(target)
    except EnvFileError as exc:
        raise LibraryError(str(exc)) from None
    known = {item.name for item in checkup.parse("".join(lines))}
    names = [item for item in checkup.parse(new) if item.name not in known]
    if not names:
        raise LibraryError(f"{target.name} has every name already.")
    kept = checkup.values(new)
    added = [f"{item.name}={kept.get(item.name, '')}" for item in names]
    change = Change(str(target), "")
    _append(change, lines, [(line, {"line": 0, "old": None, "new": line}) for line in added])
    return Prepared(project, [change])


def copy(library: Library, project: dict, *, files: list[int]) -> Prepared:
    """Create the ``.env`` files that another copy of the same repository has."""
    found = care.look(library, project)
    known = {row["id"] for row in (found["source"] or {"files": []})["files"]}
    prepared = Prepared(project)
    for identifier in files:
        if identifier not in known:
            raise LibraryError("That file belongs to another project.")
        kept = library.kept_file(identifier)
        target = _env(project, kept["file"])
        if target.exists():
            continue  # it stays as it is, and the others are still wanted
        prepared.created.append((target, kept["content"], _listing(kept["content"])))
    return prepared


ACTIONS = {
    "fill": fill,
    "restore": restore,
    "repair": repair,
    "ignore": ignore,
    "example": example,
    "copy": copy,
}


def prepare(library: Library, identifier: int, action: str, options: dict[str, Any]) -> Prepared:
    project = library.project(identifier)
    if not os.path.isdir(project["path"]):
        raise LibraryError("This folder is missing.")
    try:
        return ACTIONS[action](library, project, **options)
    except TypeError:
        raise LibraryError("Something is missing in this request.") from None
