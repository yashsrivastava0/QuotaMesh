"""Connect a project once, undo it, and write a replacement key where one is needed.

Every change is planned first and shown line by line. Applying it needs the version of the plan
that was shown, so a file that changed in between is never edited blindly.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from quotamesh import envwrite
from quotamesh.envfile import Assignment, EnvFileError, assignments
from quotamesh.envwrite import Edit
from quotamesh.library import Library, LibraryError
from quotamesh.recognize import service_for_url, words
from quotamesh.scan import file_kind
from quotamesh.services import Service, service
from quotamesh.store import utc_now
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


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)
    kept: list[dict[str, str]] = field(default_factory=list)
    keys: set[int] = field(default_factory=set)

    def version(self, library: Library) -> str:
        content = [[c.file, c.service, [asdict(e) for e in c.edits]] for c in self.changes]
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
        text = text.lstrip(envwrite.BOM).rstrip("\r\n")
        for value, hint in secrets:
            text = text.replace(value, hint)
        return text

    return {"line": line, "old": None if old is None else clean(old), "new": clean(new)}


# --- Connect -------------------------------------------------------------------------------


def _fixed_gemini(root: Path, file: Path) -> str | None:
    """The Gemini package that ignores address settings, when the project uses only that one."""
    text = ""
    for folder in {root, file.parent}:
        for name in MANIFESTS:
            try:
                text += (folder / name).read_text(encoding="utf-8", errors="replace")[:200_000]
            except OSError:
                continue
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
    saved = library.store.setting("recovery_saved_at")
    return not saved or any(library.key(key)["created_at"] > saved for key in keys)


def _write(changes: list[Change]) -> None:
    """Apply the edits to every file, or to none of them."""
    by_file: dict[str, list[Edit]] = {}
    for change in changes:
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


def disconnect(library: Library, identifier: int) -> dict[str, Any]:
    """Give every file its own lines back, newest change first."""
    library.project(identifier)
    context, missed, restored = f"connection:{identifier}", [], set()
    with library.scan_lock:
        with library.store.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM connections WHERE project_id=? ORDER BY id DESC", (identifier,)
            ).fetchall()
        for row in rows:
            path = Path(row["file"])
            edits = [Edit(**e) for e in json.loads(library.store.vault.open(row["edits"], context))]
            if path.is_file():
                try:
                    lines, absent = envwrite.undo(envwrite.read(path), edits)
                    envwrite.write(path, lines)
                except EnvFileError as exc:
                    raise LibraryError(str(exc)) from None
                restored.add(row["file"])
                if absent:
                    missed.append(path.name)
            else:
                missed.append(path.name)
            with library.store.connection() as conn:
                conn.execute("DELETE FROM connections WHERE id=?", (row["id"],))
        with library.store.connection() as conn:
            conn.execute("UPDATE project_profiles SET connected_at=NULL WHERE id=?", (identifier,))
        library.event("disconnected", project_id=identifier)
        for file in restored:
            library.scan_file(file)
    return {"files": len(restored), "missed": sorted(set(missed))}


# --- Replace -------------------------------------------------------------------------------


def plan_replace(library: Library, old_id: int, new_id: int) -> Plan:
    """Write one saved key over another in every file that uses it directly."""
    old_key, new_key, plan = library.key(old_id), library.key(new_id), Plan()
    if old_id == new_id or old_key["provider_id"] != new_key["provider_id"]:
        raise LibraryError("Choose another key of the same service.")
    if old_key["owner"] != new_key["owner"]:
        raise LibraryError("Both keys need the same owner.")
    old_value, new_value = library.reveal(old_id), library.reveal(new_id)
    pairs = [(old_value, new_value, old_key["hint"], new_key["hint"])]
    if old_key["username"] and new_key["username"] and old_key["username"] != new_key["username"]:
        pairs.append((old_key["username"], new_key["username"]) * 2)
    elif bool(old_key["username"]) != bool(new_key["username"]):
        raise LibraryError("One of these keys is missing its user name or ID. Add it first.")
    hints = [(old_value, old_key["hint"]), (new_value, new_key["hint"])]
    for file in library.key_files(old_id):
        path = Path(file)
        found = [
            f for f in library.read(path).found if not f.commented and f.value.reveal() == old_value
        ]
        if not found:
            continue
        row = {"file": file, "name": found[0].name, "label": old_key["label"]}
        row["reason"] = "This file has to be changed by hand."
        if file_kind(path.name, path.parent.name) not in LINE_BY_LINE or "\n" in old_value:
            plan.kept.append(row)
            continue
        try:
            lines, change = envwrite.read(path), Change(file, old_key["provider_id"])
        except EnvFileError as exc:
            plan.kept.append(row | {"reason": str(exc)})
            continue
        for number, line in enumerate(lines, start=1):
            if line.lstrip(envwrite.BOM).lstrip().startswith("#"):
                continue
            name, separator, rest = line.partition("=")
            for before, after, *_ in pairs:
                # The whole value, not a longer one that happens to contain it.
                if re.search(rf"(?<![\w-]){re.escape(before)}(?![\w-])", rest):
                    rest = rest.replace(before, after, 1)
            new = name + separator + rest
            if new != line:
                change.edits.append(Edit(number, line, new))
                change.shown.append(_show(number, line, new, hints))
        if change.edits:
            plan.changes.append(change)
        else:
            plan.kept.append(row)
    return plan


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
        for project in projects - {None}:
            library.event("replaced", new_id, project)
        for change in plan.changes:
            library.scan_file(change.file)
        retired = retire and library.retire(old_id, new_id)
    return {"files": len(plan.changes), "retired": retired}
