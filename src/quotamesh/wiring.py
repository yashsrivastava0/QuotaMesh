"""Connect a project once, undo it, and write a replacement key where one is needed.

Every change is planned first and shown line by line. Applying it needs the version of the plan
that was shown, so a file that changed in between is never edited blindly.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Collection, Iterable
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from dataclasses import replace as changed
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from quotamesh import checkup, destination, envwrite, formats
from quotamesh.envfile import Assignment, EnvFileError, assignments, contents, text_of
from quotamesh.envwrite import Edit
from quotamesh.library import Library, LibraryError
from quotamesh.recognize import TOKEN_PREFIX, service_for_url, username_for, words
from quotamesh.scan import file_kind
from quotamesh.services import Service, service
from quotamesh.store import OWN_ADDRESS, utc_now
from quotamesh.vault import mask

# Files that describe another machine: a local address would break them there.
DEPLOYED = frozenset(["production", "prod", "staging", "stage", "preview"])
# Gemini clients without a setting for the address. The newer google-genai has one.
FIXED_GEMINI = ("google-generativeai", '"@google/generative-ai"', '"@ai-sdk/google"')
# Kinds of files with one ``name = value`` per line, which "Use another key" may edit.
LINE_BY_LINE = frozenset(["env", "toml", "lines"])
MANIFESTS = ("package.json", "pyproject.toml", "requirements.txt")


@dataclass
class Change:
    """All edits of one file for one service."""

    file: str
    service: str
    edits: list[Edit] = field(default_factory=list)
    shown: list[dict[str, Any]] = field(default_factory=list)
    # Rows of ``connections`` with other lines for Undo. The file itself has a token there.
    behind: dict[int, list[Edit]] = field(default_factory=dict)


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)
    kept: list[dict[str, str]] = field(default_factory=list)
    keys: set[int] = field(default_factory=set)

    def version(self, library: Library) -> str:
        content = [
            [c.file, c.service, [asdict(e) for e in sum(c.behind.values(), c.edits)]]
            for c in self.changes
        ]
        return library.store.vault.digest(json.dumps(content))[:32]

    def view(self, library: Library, root: str | None = None) -> dict[str, Any]:
        """For the dashboard. Paths start at ``root``, or at each file's own project folder."""

        def short(file: str) -> str:
            path, base = Path(file), root
            if base is None and (project := library.project_of_file(file)) is not None:
                base = Path(library.project(project)["path"]).parent
            inside = base is not None and path.is_relative_to(base)
            return (path.relative_to(base) if inside else path).as_posix()

        return {
            "version": self.version(library),
            "changes": [
                {
                    "file": short(c.file),
                    "service": c.service,
                    "service_name": service(c.service).name,
                    "lines": c.shown,
                    # The file itself stays: only the lines that Undo puts back change.
                    "connected": bool(c.behind) and not c.edits,
                }
                for c in self.changes
            ],
            "kept": [row | {"file": short(row["file"])} for row in self.kept],
        }


def _active(lines: list[str]) -> dict[str, Assignment]:
    """The assignment that counts for every variable: the last one that is not a comment."""
    return {
        item.name: item
        for item in assignments("".join(lines))
        if item.value is not None and not item.commented
    }


def _prefix(line: str) -> str:
    """Indentation and ``export``, which a line added next to this one needs as well."""
    return re.match(r"\ufeff?(\s*(?:export\s+)?)", line).group(1)


def _show(line: int, old: str | None, new: str, secrets: Iterable[tuple[str, str]]) -> dict:
    def clean(text: str) -> str:
        """The line with short secrets. A comment behind the value may hold others."""
        text = text.lstrip(envwrite.BOM).rstrip("\r\n")
        name, sign, rest = text.partition("=")
        value = envwrite.pair(text)[1]
        value = next((secret for secret, _ in secrets if secret in rest), value)
        if value not in rest or not value and rest.strip(" \t\"'"):
            # Written with escapes, or not readable at all: nothing of it may be shown.
            return name + sign + dict(secrets).get(value, "…")
        before, value, after = rest.partition(value) if value else ("", "", rest)
        comment = re.search(r"\s*(?:#|;|//)\s*\S.*", after)
        after = after[: comment.start()] + "  # …" if comment else after
        text = name + sign + before + value + after
        for secret, hint in secrets:
            text = text.replace(secret, hint)
        return text

    return {"line": line, "old": None if old is None else clean(old), "new": clean(new)}


# --- Connect -------------------------------------------------------------------------------


def _fixed_gemini(root: Path, file: Path) -> str | None:
    """The Gemini package that ignores address settings, when the project uses only that one."""
    text = ""
    for folder in {root, file.parent}:
        for name in MANIFESTS:
            with suppress(OSError, EnvFileError):
                text += contents(folder / name, 1024 * 1024).decode("utf-8", "replace")
    if "google-genai" in text or "@google/genai" in text:
        return None
    return next((name.strip('"') for name in FIXED_GEMINI if name in text), None)


def _address(known: Service, active: dict[str, Assignment]) -> list[Assignment]:
    """Variables that already hold this service's own address, such as ``LLM_BASE_URL``."""
    return [
        item
        for name, item in active.items()
        if words(name)[-1:] in (("URL",), ("URI",), ("ENDPOINT",), ("HOST",), ("BASE",))
        and (found := service_for_url(item.value.reveal())) is not None
        and found.id == known.id
    ]


def plan_connect(library: Library, identifier: int, site: str) -> Plan:
    """Which lines would change so the project's calls go through QuotaMesh at ``site``."""
    project = library.project(identifier)
    if project["path"] == str(Path.home()):
        raise LibraryError("Connect works for project folders, not for this computer's tools.")
    if not project["owner"]:
        raise LibraryError("Say who pays for this project first.")
    token, root, plan = library.project_token(identifier), Path(project["path"]), Plan()
    for file in library.project_files(identifier):
        path = Path(file)
        scan = library.read(path)
        if scan.problem or not scan.found:
            continue
        lines, unfit = [], "Only .env files can be connected."
        if file_kind(path.name, path.parent.name) == "env":
            try:
                lines = envwrite.read(path)
            except EnvFileError as exc:
                unfit = str(exc)
        active = _active(lines)
        changes: dict[str, Change] = {}
        for found in scan.found:
            key = library.key_for_value(found.value.reveal())
            if found.commented or key is None:
                continue
            known = service(key["provider_id"])
            here = f"{site.rstrip('/')}/px/{known.id}"

            def keep(reason: str, found=found, key=key, file=file) -> None:
                plan.kept.append(
                    {"file": file, "name": found.name, "label": key["label"], "reason": reason}
                )

            if known.proxy is None:
                if known.category not in {"password", "app", "database"}:
                    keep(f"QuotaMesh cannot switch {known.name} keys automatically.")
                continue
            if not lines:
                keep(unfit)
                continue
            if found.browser:
                keep("Runs in the visitor's browser, which cannot reach this computer.")
                continue
            if DEPLOYED & set(re.split(r"[._-]", path.name.lower())):
                keep("This file is for a deployed version of the app.")
                continue
            if key["status_reason"] == OWN_ADDRESS:
                keep("Its address points somewhere else, so this key stays as it is.")
                continue
            if not library.keys_for(project, known.id):
                owner = key["owner"] or "nobody"
                keep(f"This key belongs to {owner}, and {project['owner']} has none.")
                continue
            item, old = active[found.name], lines[active[found.name].line - 1]
            value = found.value.reveal()
            if value not in old.partition("=")[2]:
                keep("The line has an unusual format.")
                continue
            change = changes.get(known.id) or Change(file, known.id)
            if known.id not in changes:
                reason = _plan_address(change, known, active, lines, item, here, found.name)
                if not reason and known.id == "gemini" and not _address(known, active):
                    package = _fixed_gemini(root, path)
                    reason = package and f"{package} has no setting for the address."
                if reason:
                    keep(reason)
                    continue
                changes[known.id] = change
            name, separator, rest = old.partition("=")
            new = name + separator + rest.replace(value, token, 1)
            change.edits.append(Edit(item.line, old, new))
            hints = [(value, key["hint"]), (token, mask(token, "ai"))]
            change.shown.append(_show(item.line, old, new, hints))
            plan.keys.add(key["id"])
        plan.changes.extend(changes.values())
    return plan


def _plan_address(change, known, active, lines, key_item, here, key_name) -> str | None:
    """Point the address setting at QuotaMesh, adding it if needed. Returns why that fails."""
    if any((item.value.reveal() + "/").startswith(here + "/") for item in active.values()):
        return None  # connected earlier; only the key is new
    existing = _address(known, active)
    for item in existing:
        old, value = lines[item.line - 1], item.value.reveal()
        name, separator, rest = old.partition("=")
        if value not in rest:
            return "The address line has an unusual format."
        new = name + separator + rest.replace(value, here + urlsplit(value).path, 1)
        change.edits.append(Edit(item.line, old, new))
        change.shown.append(_show(item.line, old, new, ()))
    if existing:
        return None
    base = known.proxy.base_env
    if not base:
        return f"This file has no address setting for {known.name}."
    if key_name == "GOOGLE_GENERATIVE_AI_API_KEY":
        return "Vercel's AI SDK has no address setting for Gemini."
    address = here + known.proxy.base_path
    current = active.get(base)
    if current is not None and current.value.reveal():
        return f"{base} already points somewhere else."
    if current is not None:  # present but empty
        old = lines[current.line - 1]
        new = old.partition("=")[0] + "=" + address + envwrite.ending(old)
        change.edits.append(Edit(current.line, old, new))
        change.shown.append(_show(current.line, old, new, ()))
        return None
    line = lines[key_item.line - 1]
    end = envwrite.ending(line) or next(filter(None, map(envwrite.ending, lines)), "\n")
    new = f"{_prefix(line)}{base}={address}{end}"
    change.edits.append(Edit(key_item.line, None, new))
    change.shown.append(_show(key_item.line, None, new, ()))
    return None


def needs_recovery(library: Library, keys: Iterable[int]) -> bool:
    """True while a key would exist only in the vault, without a recovery file that has it."""
    saved, rows = library.store.setting("recovery_saved_at"), map(library.key, keys)
    return not saved or any(max(r["created_at"], r["arrived_at"] or "") > saved for r in rows)


def _write(changes: list[Change]) -> None:
    """Apply the edits to every file, or to none of them."""
    by_file: dict[str, list[Edit]] = {}
    for change in changes:
        if change.edits:
            by_file.setdefault(change.file, []).extend(change.edits)
    before = {file: envwrite.read(Path(file)) for file in by_file}
    after = {file: envwrite.apply(before[file], edits) for file, edits in by_file.items()}
    written = []
    try:
        for file, lines in after.items():
            envwrite.write(Path(file), lines)
            written.append(file)
    except EnvFileError:
        for file in written:
            envwrite.write(Path(file), before[file])
        raise


def _checked(library: Library, plan: Plan, version: str) -> None:
    if not plan.changes:
        raise LibraryError("There is nothing to change.")
    if plan.version(library) != version:
        raise LibraryError("The files changed in the meantime. Look at the new lines first.")


def connect(library: Library, identifier: int, site: str, version: str) -> dict[str, Any]:
    with library.scan_lock:
        plan = plan_connect(library, identifier, site)
        _checked(library, plan, version)
        if needs_recovery(library, plan.keys):
            raise LibraryError("Save a recovery file first.")
        vault, saved = library.store.vault, []
        with library.store.connection() as conn:
            # Saved before the files change: after a crash, Undo still knows the real lines.
            for change in plan.changes:
                edits = json.dumps([asdict(edit) for edit in change.edits])
                cursor = conn.execute(
                    "INSERT INTO connections(project_id,service,file,edits,created_at) "
                    "VALUES(?,?,?,?,?)",
                    (
                        identifier,
                        change.service,
                        change.file,
                        vault.seal(edits, f"connection:{identifier}"),
                        utc_now(),
                    ),
                )
                saved.append(cursor.lastrowid)
        try:
            _write(plan.changes)
        except EnvFileError as exc:
            with library.store.connection() as conn:
                conn.executemany("DELETE FROM connections WHERE id=?", [(row,) for row in saved])
            raise LibraryError(str(exc)) from None
        with library.store.connection() as conn:
            conn.execute(
                "UPDATE project_profiles SET connected_at=COALESCE(connected_at,?) WHERE id=?",
                (utc_now(), identifier),
            )
        library.event("connected", project_id=identifier)
        for file in {change.file for change in plan.changes}:
            library.scan_file(file)
    return {"files": len({change.file for change in plan.changes})}


@dataclass
class Undone:
    """What Undo did for one file, and for copies of it under another name."""

    written: list[Path] = field(default_factory=list)
    done: list[int] = field(default_factory=list)  # rows of ``connections``
    left: list[tuple[Edit, int | None]] = field(default_factory=list)  # and the line it is on
    why: str = ""
    missed: bool = False  # a line was changed by hand


def _undo(path: Path, rows: dict[int, list[Edit]], connected: Collection[str]) -> Undone:
    """Take the edits of one file back. A key and its address go together or stay together."""
    result, texts = Undone(), {}
    try:
        texts[path] = envwrite.read(path)
    except EnvFileError as exc:
        result.why = str(exc) if os.path.lexists(path) else f"{path.name} is not there any more."
    with suppress(OSError):
        for other in sorted(path.parent.iterdir()):  # .env may be called .env.local now
            if file_kind(other.name, other.parent.name) == "env" and str(other) not in connected:
                with suppress(EnvFileError):
                    texts[other] = envwrite.read(other)
    before, names = dict(texts), set().union(*map(envwrite.names, rows.values()))
    for number, edits in rows.items():
        others = names - envwrite.names(edits)
        after, rest = dict(texts), edits
        for place, lines in texts.items():
            after[place], rest = envwrite.undo(lines, rest, others)
        stuck = [e for e in rest if any(envwrite.holds(t, e, others) for t in after.values())]
        lost = path not in texts and any(TOKEN_PREFIX in edit.new for edit in rest)
        if stuck or lost:
            # The whole pair stays, so the address is named as well.
            stay = [e for e in edits if any(envwrite.holds(t, e, others) for t in texts.values())]
            result.left += [(edit, _line_of(texts.get(path, []), edit)) for edit in stay or rest]
            result.why = result.why or "It is not clear which line is which."
            continue
        texts = after
        result.done.append(number)
        result.missed = result.missed or bool(rest)
    try:
        for place in [place for place in texts if texts[place] != before[place]]:
            envwrite.write(place, texts[place])
            result.written.append(place)
    except EnvFileError as exc:
        for place in result.written:
            envwrite.write(place, before[place])
        left = [
            (edit, _line_of(before.get(path, []), edit)) for row in rows.values() for edit in row
        ]
        return Undone(left=left, why=str(exc))
    return result


def _line_of(lines: list[str], edit: Edit) -> int | None:
    wanted = envwrite.pair(edit.new)
    return next((n for n, line in enumerate(lines, 1) if envwrite.pair(line) == wanted), None)


def disconnect(library: Library, identifier: int, *, leave: bool = False) -> dict[str, Any]:
    """Give every file its own lines back, newest change first.

    What cannot be given back stays saved, and the project stays connected, so Undo works again
    later. ``left`` names those lines and their keys. With ``leave`` it is given up.
    """
    project = library.project(identifier)
    missed, restored, left = set(), set(), []
    with library.scan_lock:
        connected = library.connected_edits(identifier)
        for file, rows in connected.items():
            path = Path(file)
            result = _undo(path, rows, connected)
            restored.update(map(str, result.written))
            if result.missed:
                missed.add(path.name)
            if result.left:
                left.append(
                    {
                        "file": library.short_name(file, project["path"]),
                        "why": result.why,
                        "lines": [_by_hand(library, edit, line) for edit, line in result.left],
                    }
                )
            with library.store.connection() as conn:
                gone = rows if leave else result.done
                conn.executemany("DELETE FROM connections WHERE id=?", [(row,) for row in gone])
        if leave or not left:
            with library.store.connection() as conn:
                conn.execute(
                    "UPDATE project_profiles SET connected_at=NULL WHERE id=?", (identifier,)
                )
            library.event("disconnected", project_id=identifier)
        for file in restored:
            library.scan_file(file)
    return {"files": len(restored), "missed": sorted(missed), "left": left}


def _by_hand(library: Library, edit: Edit, line: int | None) -> dict[str, Any]:
    """A line somebody has to change: its variable, and the saved key that belongs there."""
    key = library.key_for_value(envwrite.pair(edit.old)[1]) if edit.old else None
    return {
        "name": envwrite.pair(edit.new)[0],
        "line": line,
        "remove": edit.old is None,
        "key": key and key["id"],
        "label": key and key["label"],
    }


# --- Replace -------------------------------------------------------------------------------


def _sends_away(library: Library, path: Path, name: str, value: str, key: dict) -> str | None:
    """Why a saved key may not be written beside the addresses in a file's folder."""
    variables = {}
    with suppress(OSError):
        for other in sorted(path.parent.iterdir(), key=lambda other: other == path):
            if file_kind(other.name, other.parent.name) == "env":
                with suppress(OSError, EnvFileError):
                    variables |= checkup.values(text_of(other))
    rows = [(variable, text, False) for variable, text in variables.items()]
    about = (name, value, key["provider_id"], key["kind"], rows, variables)
    if stray := destination.away(library, *about, key=key):
        return destination.why_not_written(stray, key["provider_id"])
    return None


def plan_replace(library: Library, old_id: int, new_id: int) -> Plan:
    """Write one saved key over another in every file that uses it.

    A connected file holds a token, so there the key changes in the lines that Undo puts back.
    """
    old_key, new_key, plan = library.key(old_id), library.key(new_id), Plan()
    if old_id == new_id or old_key["provider_id"] != new_key["provider_id"]:
        raise LibraryError("Choose another key of the same service.")
    if old_key["owner"] != new_key["owner"]:
        raise LibraryError("Both keys need the same owner.")
    if new_key["status_reason"] == OWN_ADDRESS != old_key["status_reason"]:
        raise LibraryError("That key goes with an address of its own, so it cannot take over here.")
    old_value, new_value = library.reveal(old_id), library.reveal(new_id)
    before, after = old_key["username"], new_key["username"]
    if bool(before) != bool(after):
        raise LibraryError("One of these keys is missing its user name or ID. Add it first.")
    hints = [(old_value, old_key["hint"]), (new_value, new_key["hint"])]
    for file in library.key_files(old_id):
        path = Path(file)
        if behind := _behind(library, file, old_value, new_value, hints):
            behind.service = old_key["provider_id"]
            plan.changes.append(behind)
        scan = library.read(path)
        found = [f for f in scan.found if not f.commented and f.value.reveal() == old_value]
        if scan.problem and os.path.lexists(path):
            name = old_key["variable"] or old_key["label"]
            row = {"file": file, "name": name, "label": old_key["label"]}
            plan.kept.append(row | {"reason": f"{scan.problem}, so change it by hand."})
        if not found:
            continue
        row = {"file": file, "name": found[0].name, "label": old_key["label"]}
        if reason := _sends_away(library, path, found[0].name, new_value, new_key):
            plan.kept.append(row | {"reason": reason})
            continue
        row["reason"] = "This file has to be changed by hand."
        kind = file_kind(path.name, path.parent.name)
        if kind not in LINE_BY_LINE or library.is_tool(file) or "\n" in old_value:
            plan.kept.append(row)
            continue
        try:
            lines, change = envwrite.read(path), Change(file, old_key["provider_id"])
        except EnvFileError as exc:
            plan.kept.append(row | {"reason": str(exc)})
            continue
        names, users, others = {f.name for f in found}, [], []
        for name, value, number in _rows(kind, lines):
            if value == old_value and any(n == name or n.endswith("_" + name) for n in names):
                users.append((number, name, old_value, new_value))
            elif before and before != after and value == before:
                # ADMIN_USER belongs to ADMIN_PASSWORD, while APP_ROLE=admin is something else.
                own = any(username_for(f.name, f.match, {name: value}) for f in found)
                (users if own else others).append((number, name, before, after))
        for number, name, was, will in users:
            line = lines[number - 1]
            new = _with_value(kind, line, name, was, will)
            if new is None:
                change.edits.clear()  # half a pair would lock the project out
                break
            change.edits.append(Edit(number, line, new))
            change.shown.append(_show(number, line, new, hints))
        if not change.edits:
            plan.kept.append(row)
            continue
        plan.changes.append(change)
        if before != after and not any(was == before for _, _, was, _ in users):
            reason = f"It says {before} as well. Change it by hand if it belongs to this key."
            plan.kept += [row | {"name": name, "reason": reason} for _, name, *_ in others]
    return plan


def _behind(library: Library, file: str, old: str, new: str, hints) -> Change | None:
    """The same key in the lines that a connected file had before."""
    project, change = library.project_of_file(file), None
    rows = library.connected_edits(project).get(file, {}) if project else {}
    for number, edits in rows.items():
        for place, edit in enumerate(edits):
            name, value = envwrite.pair(edit.old or "")
            line = value == old and _with_value("env", edit.old, name, old, new)
            if line:
                change = change or Change(file, "")
                after = change.behind.setdefault(number, list(edits))
                after[place] = changed(edit, old=line)
                change.shown.append(_show(edit.line, edit.old, line, hints))
    return change


def _rows(kind: str, lines: list[str]) -> list[tuple[str, str, int]]:
    """(variable, value, line) of every setting that counts."""
    text = "".join(lines).lstrip(envwrite.BOM)
    if kind == "env":
        return [(name, item.value.reveal(), item.line) for name, item in _active(lines).items()]
    return [(name, value, line) for name, value, line, _ in formats.lines(text)]


def _with_value(kind: str, line: str, name: str, before: str, after: str) -> str | None:
    """The line with another value, in quotes when it needs them. None when that is unclear."""
    start, separator, rest = line.partition("=")
    if before not in rest:
        return None
    plain = rest.replace(before, after, 1)
    quoted = rest.replace(before, f"'{after}'", 1)
    bare = rest.lstrip()[:1] not in {'"', "'", "`"}
    special = r"[^\w./:@%+,=^-]" if _prefix(line).strip() else r"[\s#'\"\\$`]"
    if kind == "env" and bare and re.search(special, after):
        plain = quoted
    for new in (plain, quoted):
        found = _rows(kind, [start + separator + new])
        if [value for _, value, _ in found] == [after]:
            return start + separator + new
    return None


def replace(
    library: Library, old_id: int, new_id: int, version: str, *, retire: bool = False
) -> dict[str, Any]:
    """Write the new key. ``retire`` means the old one shall not be used again anywhere."""
    with library.scan_lock:
        plan = plan_replace(library, old_id, new_id)
        _checked(library, plan, version)
        try:
            _write(plan.changes)
        except EnvFileError as exc:
            raise LibraryError(str(exc)) from None
        projects = {library.project_of_file(change.file) for change in plan.changes}
        for change in plan.changes:
            if change.behind:
                _change_behind(library, change, old_id, new_id)
        for project in projects - {None}:
            library.event("replaced", new_id, project)
        files = {change.file for change in plan.changes}
        for file in files:
            library.scan_file(file)
        retired = retire and library.retire(old_id, new_id)
    return {"files": len(files), "retired": retired}


def _change_behind(library: Library, change: Change, old_id: int, new_id: int) -> None:
    project, vault = library.project_of_file(change.file), library.store.vault
    with library.store.connection() as conn:
        for row, edits in change.behind.items():
            text = json.dumps([asdict(edit) for edit in edits])
            conn.execute(
                "UPDATE connections SET edits=? WHERE id=?",
                (vault.seal(text, f"connection:{project}"), row),
            )
        # The key behind the token in this file is the new one now.
        conn.execute(
            "UPDATE OR REPLACE sightings SET credential_id=? "
            "WHERE credential_id=? AND file=? AND linked=1",
            (new_id, old_id, change.file),
        )
