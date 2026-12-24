"""Find secret files inside folders the user added, and read what they contain.

This module only reads. It never follows links out of a folder, never opens anything that is
not a known secret file, and returns values wrapped in ``Secret`` so they cannot be printed.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import stat
import tomllib
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from quotamesh.envfile import MAX_BYTES, MAX_VALUE, EnvFileError, Secret, assignments
from quotamesh.recognize import (
    TOKEN_PREFIX,
    Match,
    addresses,
    in_browser,
    label_for,
    looks_fake,
    recognize,
    username_for,
)

MAX_DEPTH = 10
MAX_DIRECTORIES = 200_000

SKIPPED = frozenset(
    [
        "node_modules",
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "__pycache__",
        "site-packages",
        "dist",
        "build",
        "out",
        "target",
        ".next",
        ".nuxt",
        ".output",
        ".svelte-kit",
        ".turbo",
        ".cache",
        ".parcel-cache",
        ".gradle",
        ".idea",
        ".vscode",
        ".tox",
        ".nox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "coverage",
        "htmlcov",
        "vendor",
        "bower_components",
        ".terraform",
        ".serverless",
        ".aws-sam",
        ".yarn",
        ".pnpm-store",
        ".expo",
        "pods",
        "deriveddata",
        ".dart_tool",
        "$recycle.bin",
    ]
)
HOME_SKIPPED = frozenset({"appdata", "library", "application data"})  # only directly in the home
# Folders in the home that hold media, downloads or installed tools rather than your projects.
NOT_PROJECTS = frozenset(
    [
        "library",
        "applications",
        "downloads",
        "movies",
        "music",
        "pictures",
        "public",
        "go",
        "anaconda3",
        "miniconda3",
        "miniforge3",
        "google-cloud-sdk",
        "homebrew",
        # Windows
        "3d objects",
        "contacts",
        "favorites",
        "links",
        "saved games",
        "scoop",
        "searches",
        "videos",
    ]
)
TEMPLATE_WORDS = frozenset(
    ["example", "examples", "sample", "template", "tmpl", "dist", "defaults", "default", "schema"]
)
MARKERS = frozenset(
    [
        "package.json",
        "pyproject.toml",
        "requirements.txt",
        "setup.py",
        "pipfile",
        "go.mod",
        "cargo.toml",
        "composer.json",
        "gemfile",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "docker-compose.yml",
        "docker-compose.yaml",
        "compose.yml",
        "compose.yaml",
        "dockerfile",
        "makefile",
        "deno.json",
        "pubspec.yaml",
        "mix.exs",
    ]
)
PARTS = frozenset(
    [
        "frontend",
        "front-end",
        "backend",
        "back-end",
        "client",
        "server",
        "api",
        "web",
        "webapp",
        "app",
        "ui",
        "mobile",
        "admin",
        "worker",
        "workers",
        "services",
        "functions",
        "packages",
        "apps",
        "infra",
        "docker",
    ]
)
JSON_NAMES = (
    "*service*account*.json",
    "*credential*.json",
    "*adminsdk*.json",
    "*-key.json",
    "key.json",
)


@dataclass(frozen=True)
class Found:
    """One secret in one file."""

    name: str
    value: Secret
    match: Match
    line: int
    commented: bool
    label: str
    username: str | None = None
    browser: bool = False


@dataclass(frozen=True)
class FileScan:
    found: list[Found] = field(default_factory=list)
    tokens: list[tuple[str, str]] = field(default_factory=list)  # (variable, QuotaMesh token)
    problem: str | None = None


def is_link(entry: os.DirEntry) -> bool:
    """Symbolic links and Windows junctions. Cloud-synced folders are not links."""
    if entry.is_symlink():
        return True
    if os.name != "nt":
        return False
    tag = entry.stat(follow_symlinks=False).st_reparse_tag
    return tag in {stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT}


def file_kind(name: str, parent: str = "") -> str | None:
    """``env``, ``toml`` or ``json`` for a secret file, otherwise None."""
    lower = name.lower()
    pieces = set(re.split(r"[._-]", lower))
    if pieces & TEMPLATE_WORDS or lower.endswith(".vault"):
        return None
    if lower in {".env", ".envrc", ".dev.vars"} or lower.startswith(
        (".env.", ".env-", ".dev.vars.")
    ):
        return "env"
    if lower.endswith(".env"):
        return "env"
    if lower == "secrets.toml" and parent.lower() == ".streamlit":
        return "toml"
    if any(fnmatch.fnmatch(lower, pattern) for pattern in JSON_NAMES):
        return "json"
    return None


def likely_folders(home: Path) -> list[Path]:
    """Folders directly in the home that may hold projects, such as Desktop or Developer.

    Only their names are read here. macOS asks before the first look inside Desktop or Documents.
    Windows often keeps those two inside OneDrive, so its folders are judged the same way.
    """
    left_out = NOT_PROJECTS | HOME_SKIPPED | SKIPPED
    found = []
    try:
        with os.scandir(home) as entries:
            for entry in entries:
                name = entry.name.lower()
                if name.startswith(".") or name in left_out:
                    continue
                with suppress(OSError):
                    if is_link(entry) or not entry.is_dir(follow_symlinks=False):
                        continue
                    if name == "onedrive" or name.startswith("onedrive - "):
                        found.extend(likely_folders(Path(entry.path)))
                    else:
                        found.append(Path(entry.path))
    except OSError:
        return []
    return sorted(found)


def walk(root: Path) -> Iterator[Path]:
    """Yield secret files under ``root``. Unreadable directories are skipped."""
    pending, seen, home = [(str(root), 0)], 0, str(Path.home())
    while pending and seen < MAX_DIRECTORIES:
        directory, depth = pending.pop()
        seen += 1
        try:
            with os.scandir(directory) as entries:
                listed = list(entries)
        except OSError:
            continue
        if any(entry.name == "pyvenv.cfg" for entry in listed):
            continue  # a virtual environment under any name
        children = []
        for entry in listed:
            try:
                if is_link(entry):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    name = entry.name.lower()
                    skipped = name in SKIPPED or (directory == home and name in HOME_SKIPPED)
                    if depth < MAX_DEPTH and not skipped:
                        children.append((entry.path, depth + 1))
                elif file_kind(entry.name, os.path.basename(directory)):
                    yield Path(entry.path)
            except OSError:
                continue
        pending.extend(sorted(children, reverse=True))


def _project_signs(directory: Path) -> int:
    """How strongly a folder looks like one project; its parts (frontend, api) count singly."""
    signs = 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                name = entry.name.lower()
                if name in MARKERS or file_kind(entry.name) == "env":
                    return 2
                signs += name in PARTS and entry.is_dir(follow_symlinks=False)
    except OSError:
        return 0
    return signs


def project_root(file: Path, folder: Path, cache: dict[Path, int] | None = None) -> Path:
    """The project a file belongs to: its Git repository, or the topmost project-like folder.

    ``frontend/.env`` and ``backend/.env`` therefore share one project, while two apps that merely
    sit in the same parent folder do not.
    """
    cache = {} if cache is None else cache
    chain = [file.parent, *file.parent.parents]
    chain = chain[: chain.index(folder) + 1] if folder in chain else [file.parent]
    for directory in chain:
        if (directory / ".git").exists():
            return directory
    for directory in reversed(chain):
        if directory not in cache:
            cache[directory] = _project_signs(directory)
        # The added folder often just collects projects, so it needs clearer signs than the rest.
        if directory == folder and len(chain) > 1:
            if cache[directory] >= 2 and not _holds_repositories(folder, cache):
                return directory
        elif cache[directory]:
            return directory
    return file.parent


def _holds_repositories(folder: Path, cache: dict[Path, int]) -> bool:
    key = folder / "\0repositories"
    if key not in cache:
        try:
            with os.scandir(folder) as entries:
                cache[key] = any(
                    entry.is_dir(follow_symlinks=False) and os.path.exists(entry.path + "/.git")
                    for entry in entries
                )
        except OSError:
            cache[key] = False
    return cache[key]


def _flatten(table: dict, prefix: str = "") -> Iterator[tuple[str, str]]:
    for key, value in table.items():
        name = f"{prefix}_{key}" if prefix else str(key)
        if isinstance(value, dict):
            yield from _flatten(value, name)
        elif isinstance(value, str):
            yield re.sub(r"\W", "_", name), value


def _service_account(content: str) -> FileScan:
    try:
        data = json.loads(content)
    except ValueError:
        return FileScan()
    if (
        not isinstance(data, dict)
        or data.get("type") != "service_account"
        or not str(data.get("private_key", "")).startswith("-----BEGIN")
        or len(content) > MAX_VALUE
    ):
        return FileScan()
    account = str(data.get("client_email", ""))[:200]
    match = Match("google_cloud", "cloud", True)
    label = "Google Cloud · " + (str(data.get("project_id", "")) or "service account")[:60]
    return FileScan([Found("service account", Secret(content), match, 1, False, label, account)])


def read_file(path: Path) -> FileScan:
    """Recognise every secret in one file. Problems never include file content."""
    kind = file_kind(path.name, path.parent.name)
    try:
        if path.stat().st_size > MAX_BYTES:
            return FileScan(problem="Larger than 64 KiB, so it was skipped")
        content = path.read_bytes()
    except OSError:
        return FileScan(problem="Could not be read")
    try:
        if kind == "json":
            return _service_account(content.decode("utf-8-sig"))
        if kind == "toml":
            pairs = list(_flatten(tomllib.loads(content.decode("utf-8-sig"))))
            rows = [(name, value, _line_of(content, value), False) for name, value in pairs]
        else:
            rows = [
                (item.name, item.value.reveal(), item.line, item.commented)
                for item in assignments(content)
                if item.value is not None
            ]
    except (EnvFileError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return FileScan(problem=str(exc) if isinstance(exc, EnvFileError) else "Not readable text")
    return _recognise_rows(rows)


def _line_of(content: bytes, value: str) -> int:
    position = content.find(value.encode("utf-8"))
    return content.count(b"\n", 0, max(position, 0)) + 1


def _recognise_rows(rows: list[tuple[str, str, int, bool]]) -> FileScan:
    active = {name: value for name, value, _, commented in rows if not commented}
    nearby = addresses(active.items())
    scan, seen = FileScan(), set()
    for name, value, line, commented in rows:
        value = value.strip()
        if value.startswith(TOKEN_PREFIX):
            if not commented:
                scan.tokens.append((name, value))
            continue
        match = recognize(name, value, nearby)
        if match is None or (commented and not match.certain):
            continue  # a comment counts only when the value itself is unmistakable
        # The last assignment wins in every loader, so earlier repeats are spare keys.
        spare = commented or active.get(name, "").strip() != value
        if (name, value) in seen:
            continue
        seen.add((name, value))
        username = username_for(name, match, active)
        scan.found.append(
            Found(
                name,
                Secret(value),
                match,
                line,
                spare,
                label_for(name, match),
                username,
                in_browser(name),
            )
        )
    return scan


def read_pasted(text: str) -> FileScan:
    """Recognise a pasted key, ``NAME=value`` line, or whole file."""
    text = text.strip()
    single = "\n" not in text or text.startswith("-----BEGIN")
    if single and not re.match(r"(?:export\s+)?[A-Za-z_]\w*\s*=", text):
        if looks_fake(text):
            return FileScan(problem="That looks like a placeholder, not a real key.")
        match = recognize("API_KEY", text) or Match("unknown", "other", False)
        return FileScan([Found("API_KEY", Secret(text), match, 1, False, label_for("Key", match))])
    if text.startswith("{"):
        return _service_account(text)
    try:
        rows = [
            (item.name, item.value.reveal(), item.line, item.commented)
            for item in assignments(text)
            if item.value is not None
        ]
    except EnvFileError as exc:
        return FileScan(problem=str(exc))
    scan = _recognise_rows(rows)
    if not scan.found and len(rows) == 1 and not looks_fake(rows[0][1]):
        # A single explicit line is saved even when the name gives no hint.
        name, value, line, _ = rows[0]
        match = Match("unknown", "other", False)
        return FileScan([Found(name, Secret(value), match, line, False, name[:100])])
    return scan
