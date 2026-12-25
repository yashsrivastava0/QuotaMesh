"""Look after the ``.env`` files of a project between scans: what is missing, odd, gone or shared.

The result is saved with the project, so the dashboard shows it without reading files again. It
holds names of files and variables, never a value.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography import x509

from quotamesh import checkup, gitinfo
from quotamesh.envfile import NOT_A_FILE, EnvFileError, contents, decode, decoded
from quotamesh.scan import NOT_UTF8, UNREADABLE, file_kind, is_link

# Folders whose files show how something works rather than what the project needs.
ASIDE = frozenset(
    ["example", "examples", "docs", "doc", "test", "tests", "fixtures", "templates", "template"]
)
CERTIFICATES = (".crt", ".cer", ".pem")
MAX_FOLDERS = 60
LINK = "A link to a file in another place, so it was not followed"


def noticed(name: str) -> bool:
    """Whether a file matters here although it holds no secret."""
    return checkup.is_template(name) or name.lower().endswith(CERTIFICATES)


def _inside(file: str, folder: str) -> bool:
    return not folder or file.startswith(folder + "/")


def _aside(root: Path, file: Path) -> bool:
    return bool({part.lower() for part in file.parent.relative_to(root).parts} & ASIDE)


def folders_of(root: Path, files: Iterable[Path]) -> list[str]:
    """The folders of ``files`` inside a project, with ``/``; the project itself is ``""``."""
    found = {""}
    for file in files:
        if file.is_relative_to(root) and not _aside(root, file):
            inside = file.parent.relative_to(root).as_posix()
            found.add("" if inside == "." else inside)
    return sorted(found, key=lambda name: (name.count("/"), name))[:MAX_FOLDERS]


def read(
    root: Path, folders: Iterable[str], unread: dict[str, str] | None = None
) -> tuple[dict[str, str], list[Path]]:
    """The ``.env`` files in these folders with their text, and the example files.

    ``unread`` gets the files that could not be read or are not UTF-8, each with the reason.
    """
    files, templates, unread = {}, [], {} if unread is None else unread
    for folder in folders:
        try:
            entries = sorted(os.scandir(root / folder), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            name = f"{folder}/{entry.name}".lstrip("/")
            try:
                if checkup.is_template(entry.name) and entry.is_file(follow_symlinks=False):
                    templates.append(Path(entry.path))
                if file_kind(entry.name, os.path.basename(folder)) != "env":
                    continue
                if is_link(entry):
                    if not entry.is_dir():
                        unread[name] = LINK
                    continue
                if not entry.is_file(follow_symlinks=False):
                    if not entry.is_dir(follow_symlinks=False):
                        unread[name] = NOT_A_FILE
                    continue
                text, encoding = decoded(contents(Path(entry.path)))
                files[name] = decode(text)
                if encoding:
                    unread[name] = NOT_UTF8.format(encoding)
            except (OSError, EnvFileError) as exc:
                unread[name] = str(exc) if isinstance(exc, EnvFileError) else UNREADABLE
    return files, templates


def missing(
    root: Path, files: dict[str, str], templates: list[Path], unread: Iterable[str]
) -> list[checkup.Missing]:
    """What the example files ask for in vain, except where a file could not be read."""
    unknown = {file.rpartition("/")[0] for file in unread if file not in files}
    gaps = checkup.missing(root, files, templates)
    return [gap for gap in gaps if not any(_inside(gap.target, folder) for folder in unknown)]


def certificate(file: Path) -> str | None:
    """When a certificate ends. None for keys, for authorities and for bundles of them."""
    try:
        found = x509.load_pem_x509_certificates(contents(file))
    except (OSError, ValueError):
        return None
    try:
        rules = found[0].extensions.get_extension_for_class(x509.BasicConstraints)
        if rules.value.ca:
            return None
    except (x509.ExtensionNotFound, ValueError):
        pass
    return found[0].not_valid_after_utc.isoformat()


def _lost(library, project: dict[str, Any], files: dict[str, str]) -> list[dict[str, Any]]:
    """Variables that earlier versions of a file had, each with the version that has them."""
    vault, result = library.store.vault, []
    with library.store.connection() as conn:
        rows = conn.execute(
            "SELECT id,file,content,digest FROM env_files WHERE project_id=? AND device_id IS NULL "
            "ORDER BY id DESC",
            (project["id"],),
        ).fetchall()
    for file, text in files.items():
        names, versions, accident = set(), [], False
        siblings = [other for name, other in files.items() if name != file]
        for row in rows:
            if row["file"] != file:
                continue
            earlier = vault.open(row["content"], f"envfile:{row['digest']}")
            gone = checkup.lost(text, earlier, siblings)
            accident = accident or checkup.is_accident(gone, earlier)
            if fresh := [name for name in gone if name not in names]:
                names.update(fresh)
                versions.append({"id": row["id"], "names": fresh})
        if versions:
            changed = os.stat(Path(project["path"]) / file).st_mtime
            at = datetime.fromtimestamp(changed, UTC).isoformat()
            result.append({"file": file, "versions": versions, "accident": accident, "at": at})
    return result


def _names(lost: dict[str, Any]) -> list[str]:
    return [name for version in lost["versions"] for name in version["names"]]


def _newer(root: Path, template: str, target: str) -> bool:
    """Whether the example changed after the file, as it does when somebody adds a variable."""
    try:
        return os.stat(root / template).st_mtime > os.stat(root / target).st_mtime
    except OSError:
        return False


def _source(library, project: dict[str, Any]) -> dict[str, Any] | None:
    """Another copy of the same repository that has ``.env`` files, here or on another device."""
    if not project["remote"]:
        return None
    with library.store.connection() as conn:
        rows = conn.execute(
            "SELECT e.id,e.file,e.device_id,d.name AS device,p.path FROM env_files e "
            "LEFT JOIN project_profiles p ON p.id=e.project_id "
            "LEFT JOIN devices d ON d.id=e.device_id "
            "WHERE e.current=1 AND coalesce(p.remote,e.remote)=? AND e.project_id IS NOT ? "
            "ORDER BY e.device_id IS NOT NULL,e.saved_at DESC",
            (project["remote"], project["id"]),
        ).fetchall()
    if not rows:
        return None
    first = rows[0]
    same = [r for r in rows if (r["device_id"], r["path"]) == (first["device_id"], first["path"])]
    return {
        "device": first["device"],
        "path": first["path"],
        "files": sorted(
            ({"id": r["id"], "file": r["file"]} for r in same), key=lambda f: f["file"]
        ),
    }


def exposed(root: Path, files: Iterable[str]) -> list[str]:
    """Files that the next ``git add`` would take along. Those in Git already are no news here."""
    if not (root / ".git").exists():
        return []
    tracked = gitinfo.tracked(root)
    return [f for f in sorted(files) if f not in tracked and not checkup.ignored(root, f)]


def _touched(root: Path, files: Iterable[str]) -> str | None:
    """The last day somebody worked on the project, as its own files tell."""
    places = [root / ".git" / name for name in ("index", "HEAD", "logs/HEAD")]
    try:
        with os.scandir(root) as entries:
            places += [Path(entry.path) for entry in entries if entry.is_file()]
    except OSError:
        return None
    days = []
    for place in [*places, *(root / file for file in files)]:
        try:
            days.append(place.stat().st_mtime)
        except OSError:
            continue
    return datetime.fromtimestamp(max(days), UTC).date().isoformat() if days else None


def _elsewhere(files: dict[str, str], environment: Mapping[str, str]) -> list[str]:
    """Secrets that this computer's own environment sets to something else, and which so win."""
    own: dict[str, set[str]] = {}
    for text in files.values():
        for name, value in checkup.values(text).items():
            if value and checkup.is_secret_name(name):
                own.setdefault(name, set()).add(value)
    return sorted(name for name in own if environment.get(name) not in {None, "", *own[name]})


def overview(library, project: dict[str, Any], found: Iterable[Path]) -> dict[str, Any]:
    root, found = Path(project["path"]), list(found)
    folders = folders_of(root, (file for file in found if not file.name.endswith(CERTIFICATES)))
    unread: dict[str, str] = {}
    files, templates = read(root, folders, unread)
    ends = {
        file.relative_to(root).as_posix(): certificate(file)
        for file in found
        if file.name.lower().endswith(CERTIFICATES) and not _aside(root, file)
    }
    return {
        "folders": folders,
        "files": sorted(files),
        "examples": sorted(path.relative_to(root).as_posix() for path in templates),
        "missing": [
            asdict(gap) | {"newer": gap.exists and _newer(root, gap.template, gap.target)}
            for gap in missing(root, files, templates, unread)
        ],
        "unread": [{"file": file, "why": why} for file, why in sorted(unread.items())],
        "odd": [
            {"file": file, "line": odd.line, "name": odd.name, "kind": odd.kind, "text": odd.text}
            for file, text in sorted(files.items())
            for odd in checkup.odd_values(text)
        ],
        "lost": _lost(library, project, files),
        "overridden": _elsewhere(files, library.environment),
        "open": exposed(root, files),
        "baked": checkup.baked(root, files),
        "deployed": checkup.deployed(root),
        "certificates": [
            {"file": file, "ends": end} for file, end in sorted(ends.items()) if end is not None
        ],
        "touched": _touched(root, files),
        "source": None if files or unread else _source(library, project),
    }


def look(library, project: dict[str, Any], found: Iterable[Path] = ()) -> dict[str, Any] | None:
    """Look at one project again and save the result. ``found`` are files a walk has met."""
    root = Path(project["path"])
    if os.path.normcase(root) == os.path.normcase(Path.home()) or not os.path.isdir(root):
        return None  # the tools of this computer are no project
    with library.store.connection() as conn:
        rows = conn.execute(
            "SELECT DISTINCT file FROM env_files WHERE project_id=? AND device_id IS NULL",
            (project["id"],),
        ).fetchall()
    before = json.loads(project["checkup"]) if project["checkup"] else None
    known = {root / row["file"] for row in rows} | set(found)
    if before:
        known |= {root / name / ".env" for name in before["folders"]}
        known |= {root / row["file"] for row in before["certificates"]}
    result = overview(library, project, known)
    if result != before:
        told = (
            {(row["file"], n) for row in before["lost"] for n in _names(row)} if before else set()
        )
        for row in result["lost"]:
            if row["accident"] and {(row["file"], name) for name in _names(row)} - told:
                library.event("lost", project_id=project["id"], detail=row["file"])
        with library.store.connection() as conn:
            conn.execute(
                "UPDATE project_profiles SET checkup=? WHERE id=?",
                (json.dumps(result, ensure_ascii=False), project["id"]),
            )
    return result
