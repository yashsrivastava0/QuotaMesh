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

from quotamesh import care, checkup, destination, envwrite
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
# Another variable named in a value, which a program may put in.
REFERENCE = re.compile(r"\$\{?([A-Za-z_]\w*)")
# Entries of one app. That another app of the same owner has one proves nothing.
OWN = frozenset(["database", "password", "app"])


@dataclass
class Prepared:
    """Changes to files that exist, and whole new files."""

    project: dict[str, Any]
    changes: list[Change] = field(default_factory=list)
    created: list[tuple[Path, str, list[dict]]] = field(default_factory=list)
    # For the check of where keys would go: (value, host) pairs of the files that are copied
    # from, and variables whose value an example file said.
    trusted: set[tuple[str, str]] = field(default_factory=set)
    examples: set[str] = field(default_factory=set)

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

    missing = [_gap(library, root, files, row, keys, project["owner"]) for row in found["missing"]]
    return found | {
        "id": identifier,
        "name": project["name"],
        "path": project["path"],
        "owner": project["owner"],
        "missing": missing,
        "undefined": [
            row | with_keys(row["name"]) for row in checkup.undefined(code, files, templates)
        ],
        "unused": checkup.unused(code, files) if code.complete else [],
        "compare": checkup.compare(files),
        "complete": code.complete,
        "git": (root / ".git/HEAD").exists() or (root / ".git").is_file(),
    }


def _gap(
    library: Library,
    root: Path,
    files: dict[str, str],
    row: dict[str, Any],
    keys: list[dict[str, Any]],
    owner: str | None,
) -> dict[str, Any]:
    """What one example asks for, with the saved keys for each name. A key is not chosen
    beforehand where an address would send it away, and such an address is no preset."""
    try:
        template = checkup.values(text_of(root / row["template"]))
    except (OSError, EnvFileError):
        template = {}
    folder = row["target"].rpartition("/")[0]
    there = {
        name: value
        for file, text in files.items()
        if file.rpartition("/")[0] in {"", folder} and checkup.mode(file) == "local"
        for name, value in checkup.values(text).items()
        if value
    }
    lookup = template | there
    variables = [(n, v, False) for n, v in there.items()]
    variables += [(n, v, True) for n, v in template.items() if n not in there and v]
    by_id = {key["id"]: key for key in keys}
    held: set[str] = set()  # addresses that would send one of the offered keys away

    def offered(name: str) -> dict[str, Any]:
        found = candidates(name, keys, owner)
        for item in found:
            key = by_id[item["id"]]
            if item["sure"] and key["kind"] != "id" and not item["user"]:
                value = library.reveal(key["id"])
                about = (name, value, key["service"], key["kind"], variables, lookup)
                if stray := destination.away(library, *about, key=key):
                    item["sure"] = False
                    held.add(stray.variable)
        return {"name": name, "keys": found}

    needed = [offered(name) for name in row["needed"]]
    preset = [offered(name) for name in row["preset"]]
    held |= {
        item["name"]
        for item in preset
        if destination.unknown_api(item["name"], template.get(item["name"], ""), lookup)
    }
    return row | {
        "needed": needed + [item for item in preset if item["name"] in held],
        "preset": [item for item in preset if item["name"] not in held],
    }


def _known(root: Path, found: dict[str, Any]) -> list[Path]:
    return [root / file for file in found["files"] + found["examples"]]


# --- Preparing changes ----------------------------------------------------------------------------


def _copied_side(name: str, value: str, written: str, shell: bool) -> str:
    """The right-hand side of a file that has ``$`` in its value, to copy as it stands there.

    Other quotes would keep a program from putting the other variable in.
    """
    usable = checkup.values(f"{name}={written}").get(name) == value
    usable = usable and not re.search(r"\$\(|`", written)
    if usable and shell:
        usable = written[:1] in {'"', "'"} or bool(re.fullmatch(r"[\w./:@%+,=^${}-]+", written))
    if not usable:
        raise LibraryError(f"{name} has to be added by hand, because of the $ in its value.")
    return written


def _line(prefix: str, name: str, value: str, end: str, written: str | None = None) -> str:
    """``written`` is how the file that the value comes from has it, for a value with ``$``."""
    if written is not None:
        return f"{prefix}{name}={_copied_side(name, value, written, 'export' in prefix)}{end}"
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


def _pairs(name: str, value: str, written: str | None) -> list[tuple[str, str]]:
    """What is shortened in a line that is shown."""
    hint = _hint(name, value)
    if written is None:
        return [(value, hint)]
    return [(written, hint)] if hint != value else []


def referred_first(wanted: dict[str, str]) -> list[str]:
    """The names, those that others refer to first: some programs read from the top."""
    order: dict[str, None] = {}

    def place(name: str, behind: frozenset[str]) -> None:
        for other in REFERENCE.findall(wanted[name]):
            if other in wanted and other not in order and other not in behind:
                place(other, behind | {name})
        order.setdefault(name)

    for name in wanted:
        place(name, frozenset())
    return list(order)


def _set(
    target: Path,
    wanted: dict[str, str],
    whole: dict[str, str] | None = None,
    written: dict[str, str] | None = None,
) -> list[Change]:
    """Set variables in a file: in their own line when there is one, else at the end.

    ``whole`` has the complete lines of variables that come back just as they were. ``written``
    is as for ``_line``.
    """
    try:
        lines = envwrite.read(target)
        items = list(assignments("".join(lines)))
    except EnvFileError as exc:
        raise LibraryError(str(exc)) from None
    change, added = Change(str(target), ""), []
    present = {item.name: item for item in items if item.name and not item.commented}
    script, whole = _is_script(target, lines, present.values()), whole or {}
    written = written or {}
    for name in referred_first(wanted):
        value, side = wanted[name], written.get(name)
        item, hints = present.get(name), _pairs(name, value, side)
        if item is None:
            line = whole.get(name) or _line("export " if script else "", name, value, "", side)
            added.append((line, _show(0, None, line, hints)))
            continue
        old = lines[item.line - 1]
        if item.end_line != item.line or TOKEN_PREFIX in old:
            raise LibraryError(f"{name} has to be changed by hand.")
        mark = envwrite.BOM if old.startswith(envwrite.BOM) else ""
        prefix = re.match(r"\ufeff?(\s*(?:export\s+)?)", old).group(1)
        before = item.value.reveal() if item.value is not None else ""
        end = (_comment(old, before) if item.value is not None else "") + envwrite.ending(old)
        new = mark + _line(prefix, name, value, end, side)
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


def _from_example(
    example: str,
    wanted: dict[str, str],
    blank: set[str] = frozenset(),
    sides: dict[str, str] | None = None,
) -> tuple[str, list[dict]]:
    """The text of a new file made from an example, and how its filled lines are shown.

    ``blank`` are variables of the example whose value is left out.
    """
    lines, shown, written = example.lstrip(envwrite.BOM).splitlines(keepends=True), [], set()
    sides = sides or {}
    end = next((envwrite.ending(line) for line in lines if envwrite.ending(line)), os.linesep)
    for item in assignments("".join(lines)):
        if item.commented or item.end_line != item.line or item.name not in {*wanted, *blank}:
            continue
        old = lines[item.line - 1]
        prefix = re.match(r"(\s*(?:export\s+)?)", old).group(1)
        if item.name not in wanted:
            lines[item.line - 1] = f"{prefix}{item.name}={envwrite.ending(old) or end}"
            continue
        value, side = wanted[item.name], sides.get(item.name)
        # A line that already says this stays as the example writes it.
        if side is None or item.value is None or item.value.reveal() != value:
            lines[item.line - 1] = _line(
                prefix, item.name, value, envwrite.ending(old) or end, side
            )
        hints = _pairs(item.name, value, side)
        shown.append(_show(item.line, None, lines[item.line - 1], hints))
        written.add(item.name)
    if lines and not envwrite.ending(lines[-1]):
        lines[-1] += end
    for name in referred_first(wanted):
        if name not in written:
            value, side = wanted[name], sides.get(name)
            lines.append(_line("", name, value, end, side))
            shown.append(_show(len(lines), None, lines[-1], _pairs(name, value, side)))
    return "".join(lines), shown


def _listing(text: str) -> list[dict]:
    """The variables of a whole file, with shortened values."""
    return [
        _show(item.line, None, f"{item.name}={_hint(item.name, item.value.reveal())}", ())
        for item in assignments(text)
        if item.value is not None and not item.commented
    ]


def _values(
    library: Library, choices: dict[str, dict], text: str
) -> tuple[dict[str, str], dict[str, str]]:
    """The value of each choice, and how it is written where one from a file has ``$``.

    ``text`` is the example file.
    """
    wanted, sides, example = {}, {}, checkup.values(text)
    for name, choice in choices.items():
        written = None
        if not re.fullmatch(r"[A-Za-z_]\w{0,199}", name):
            raise LibraryError("A name has letters, digits and _ only.")
        if choice.get("key"):
            key = library.key(choice["key"])
            value = key["username"] if choice.get("user") else library.reveal(key["id"])
        elif choice.get("example"):
            value, written = example.get(name), checkup.right_sides(text).get(name, "")
        else:
            value = (choice.get("text") or "").strip()
            written = choice.get("written")
        if value:
            wanted[name] = value
            if written is not None and "$" in value:
                sides[name] = written
    if not wanted:
        raise LibraryError("Choose or type at least one value.")
    return wanted, sides


def _not_from_example(library: Library, text: str, choices: dict[str, dict]) -> set[str]:
    """Addresses of an example that a new file does not take along with these keys."""
    example, blank = checkup.values(text), set()
    keys = [
        (name, library.key(choice["key"]))
        for name, choice in choices.items()
        if choice.get("key") and not choice.get("user")
    ]
    for address, value in example.items():
        if address in choices or not destination.is_address(address, value):
            continue
        if destination.unknown_api(address, value, example):
            blank.add(address)
        for name, key in keys:
            if key["kind"] != "id" and destination.away(
                library,
                name,
                library.reveal(key["id"]),
                key["provider_id"],
                key["kind"],
                [(address, value, True)],
                example,
                key=key,
            ):
                blank.add(address)
    return blank


def fill(
    library: Library,
    project: dict,
    *,
    file: str,
    values: dict[str, dict],
    template: str = "",
    trusted: Iterable[tuple[str, str]] = (),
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
    wanted, sides = _values(library, values, text)
    examples = {name for name, choice in values.items() if choice.get("example")}
    prepared = Prepared(project, trusted=set(trusted), examples=examples)
    if target.exists():
        prepared.changes = _set(target, wanted, written=sides)
    else:
        blank = _not_from_example(library, text, values) if text else set()
        prepared.created = [(target, *_from_example(text, wanted, blank, sides))]
    return prepared


def restore(library: Library, project: dict, *, file: str, names: list[str]) -> Prepared:
    """Bring lines back that an earlier version of a file had."""
    found = care.look(library, project)
    rows = next((row["versions"] for row in found["lost"] if row["file"] == file), [])
    wanted, whole, names, trusted = {}, {}, set(names), set()
    for row in rows:
        text = library.kept_file(row["id"])["content"]
        trusted |= destination.pairs(checkup.values(text).items())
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
    return Prepared(project, _set(_env(project, file), wanted, whole), trusted=trusted)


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
    # Mending a line sends its value nowhere new.
    trusted = destination.pairs([*values.items(), *wanted.items()])
    return Prepared(project, _set(target, wanted), trusted=trusted)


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
    together: dict[Path, list[tuple[str, str]]] = {}
    for path, text, _ in prepared.created:
        together.setdefault(path.parent, []).extend(checkup.values(text).items())
    prepared.trusted = set().union(*map(destination.pairs, together.values()))
    return prepared


def _set_in(text: str) -> set[tuple[str, str]]:
    return {
        (item.name, value)
        for item in checkup.parse(text)
        if not item.commented and item.value is not None and (value := item.value.reveal())
    }


def _guard(library: Library, prepared: Prepared) -> None:
    """No change may leave a saved key where an address beside it sends it somewhere else."""
    root = Path(prepared.project["path"]).resolve()
    before, after = {}, {}
    try:
        for change in prepared.changes:
            path = Path(change.file)
            lines = envwrite.read(path)
            before[path] = "".join(lines)
            after[path] = "".join(envwrite.apply(lines, change.edits))
    except EnvFileError as exc:
        raise LibraryError(str(exc)) from None
    after |= {path: text for path, text, _ in prepared.created}
    after = {p: t for p, t in after.items() if file_kind(p.name, p.parent.name) == "env"}
    if not after:
        return
    written = {
        (path.relative_to(root).as_posix(), name, value)
        for path, text in after.items()
        for name, value in _set_in(text) - _set_in(before.get(path, ""))
    }
    found = care.look(library, prepared.project) or {}
    folders = {*found.get("folders", ()), *care.folders_of(root, after)}
    for path in after:
        inside = [above for above in path.parents if above.is_relative_to(root)]
        folders |= {above.relative_to(root).as_posix() for above in inside}
    files = care.read(root, sorted("" if f == "." else f for f in folders))[0]
    files |= {path.relative_to(root).as_posix(): text for path, text in after.items()}
    present: dict[str, list[tuple[str, str]]] = {}
    for file, text in sorted(files.items()):
        if checkup.mode(file) == "local":
            present.setdefault(file.rpartition("/")[0], []).extend(_set_in(text))

    def has(place: str, name: str) -> bool:
        return any(other == name for other, _ in present.get(place, ()))

    def around(folder: str, name: str) -> list[tuple[str, str]]:
        return [
            pair
            for place, rows in sorted(present.items())
            if destination.reaches(place, folder, has(place, name))
            for pair in rows
        ]

    def check(folder: str, name: str, value: str, address: tuple | None = None) -> None:
        saved = library.key_for_value(value)
        if not saved or saved["kind"] == "id":
            return
        rows = around(folder, name)
        variables = [(n, v, n in prepared.examples) for n, v in rows]
        if stray := destination.away(
            library,
            name,
            value,
            saved["provider_id"],
            saved["kind"],
            [address] if address else variables,
            dict(rows),
            prepared.trusted,
            saved,
        ):
            reason = destination.why_not_written(stray, saved["provider_id"])
            raise LibraryError(f"{reason} Nothing was changed.")

    for file, name, value in sorted(written):
        folder, example = file.rpartition("/")[0], name in prepared.examples
        check(folder, name, value)
        if not destination.is_address(name, value):
            continue
        if example and (stray := destination.unknown_api(name, value, dict(around(folder, name)))):
            reason = destination.why_not_copied(stray, service_for_name(name).id)
            raise LibraryError(f"{name}: {reason} Nothing was changed.")
        for place, rows in present.items():
            for other, secret in rows:
                if destination.reaches(folder, place, has(folder, other)):
                    check(place, other, secret, (name, value, example))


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
        prepared = ACTIONS[action](library, project, **options)
    except TypeError:
        raise LibraryError("Something is missing in this request.") from None
    _guard(library, prepared)
    return prepared
