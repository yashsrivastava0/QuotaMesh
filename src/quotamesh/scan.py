"""Find secret files inside folders the user added, and read what they contain.

This module only reads. It never follows links out of a folder, never opens anything that is
not a settings file, a key file or code, and returns values wrapped in ``Secret`` so they cannot
be printed.
"""

from __future__ import annotations

import csv
import fnmatch
import io
import json
import os
import re
import stat
import tomllib
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePath
from urllib.parse import urlsplit

from quotamesh import formats
from quotamesh.envfile import (
    MAX_BYTES,
    MAX_VALUE,
    NOT_A_FILE,
    WINDOWS,
    EnvFileError,
    Secret,
    assignments,
    contents,
    decoded,
)
from quotamesh.recognize import (
    EMAIL,
    PASSWORD_WORDS,
    TOKEN_PREFIX,
    Match,
    addresses,
    email_for,
    has_card,
    holds_secret,
    identify,
    in_browser,
    label_for,
    looks_fake,
    not_an_api_key,
    own_address,
    recognize,
    tags_for,
    username_for,
    words,
)
from quotamesh.services import CATEGORIES, service, services

MAX_DEPTH = 10
UNREADABLE = "Could not be read"
NOT_UTF8 = (
    "Saved in {}. Its keys were read, but QuotaMesh keeps no copy and does not change it. "
    "Save it as UTF-8 in your editor"
)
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
HOME_SKIPPED = frozenset(  # only directly in the home
    {"appdata", "library", "application data", ".vscode", ".vscode-server"}
)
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
    # The name Google gives a downloaded key: <project>-<twelve hex digits>.json
    "*-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f].json",
)
# Settings files of common frameworks and tools. Each is read as text, one pair at a time.
SETTINGS = {
    "lines": (
        "docker-compose*.y*ml",
        "compose*.y*ml",
        "application*.y*ml",
        "bootstrap*.y*ml",
        "*secret*.y*ml",
        "credentials.y*ml",
        "config.y*ml",
        "config.*.y*ml",
        "settings.y*ml",
        "values*.y*ml",
        "database.yml",
        "serverless.y*ml",
        "render.yaml",
        "app.yaml",
        "*.properties",
        "*.tfvars",
        "*.ini",
        "*.xcconfig",
        ".npmrc",
        ".pypirc",
        ".yarnrc.yml",
        ".sentryclirc",
        "credentials.toml",
        "config.toml",
    ),
    "tree": (
        "appsettings*.json",
        "local.settings.json",
        "*secret*.json",
        "config.json",
        "config.*.json",
        "settings*.json",
        "mcp.json",
        ".mcp.json",
        "mcp_config.json",
        "nodemon.json",
        "launch.json",
        "launchsettings.json",
        "google-services.json",
        "auth.json",
        "eas.json",
        "*.tfvars.json",
    ),
    "plist": ("googleservice-info.plist", "secrets.plist", "config.plist", "keys.plist"),
    "pem": ("*.pem", "*.p8", "*.key"),
}
CODE = re.compile(
    r".+\.(?:py|ipynb|[mc]?[jt]s|[jt]sx|vue|svelte|astro|html|php|rb|go|rs|java|kts?|scala|swift|m"
    r"|cs|vb|dart|lua|r|jl|exs?|sh|bash|zsh|ps1|bat|cmd|sql|gradle|tf|http|rest)"
)
MAX_CODE = 1024 * 1024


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
    email: str | None = None  # the account it belongs to, when the file says so
    note: str | None = None  # the comment beside it
    login: Secret | None = None  # the account's password, when the comment holds it
    tags: tuple[str, ...] = ()
    testable: bool = True
    site: str | None = None  # the website of a login
    own_address: bool = False  # it goes to an address of its own, so it is sent nowhere else


@dataclass(frozen=True)
class FileScan:
    found: list[Found] = field(default_factory=list)
    ids: list[Found] = field(default_factory=list)  # project IDs, public keys: not secret
    tokens: list[tuple[str, str]] = field(default_factory=list)  # (variable, QuotaMesh token)
    problem: str | None = None
    text: Secret | None = None  # a whole .env file, which is kept encrypted
    warning: str | None = None  # it was read, but it cannot be kept or changed
    left_out: dict[str, int] | None = None  # rows, notes and codes of an export not taken over


def is_link(entry: os.DirEntry) -> bool:
    """Symbolic links and Windows junctions. Cloud-synced folders are not links."""
    if entry.is_symlink():
        return True
    if os.name != "nt":
        return False
    tag = entry.stat(follow_symlinks=False).st_reparse_tag
    return tag in {stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT}


def file_kind(name: str, parent: str = "") -> str | None:
    """How to read a file that may hold secrets: ``env``, ``json`` and so on, otherwise None."""
    lower, folder = name.lower(), parent.lower()
    if (folder, lower) in formats.LINKS or ("", lower) in formats.LINKS:
        return "link"
    if (folder, lower) == (".codex", "config.toml"):
        return "codex"
    pieces = set(re.split(r"[._-]", lower))
    if pieces & TEMPLATE_WORDS or lower.endswith((".vault", ".pub")):
        return None
    if lower in {".env", ".envrc", ".dev.vars"} or lower.startswith(
        (".env.", ".env-", ".dev.vars.")
    ):
        return "env"
    if lower.endswith(".env"):
        return "env"
    if lower == "secrets.toml":
        return "toml"
    if any(fnmatch.fnmatch(lower, pattern) for pattern in JSON_NAMES):
        return "json"
    if not lower.endswith(SETTINGS_ENDINGS):
        return None
    for kind, patterns in SETTINGS.items():
        if any(fnmatch.fnmatch(lower, pattern) for pattern in patterns):
            return kind
    return None


SETTINGS_ENDINGS = tuple(
    {"." + pattern.rsplit(".", 1)[-1] for group in SETTINGS.values() for pattern in group}
    - {".y*ml"}
    | {".yml", ".yaml"}
)


def is_code(name: str) -> bool:
    lower = name.lower()
    return bool(CODE.fullmatch(lower)) and not lower.endswith((".min.js", ".d.ts"))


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


def walk(
    root: Path,
    *,
    code_since: float | None = None,
    also: Callable[[str, str], None] | None = None,
    closed: Callable[[str, str], None] = lambda path, why: None,
) -> Iterator[Path]:
    """Yield secret files under ``root``. ``closed`` hears what could not be read: (path, why).

    With ``code_since``, code files that changed after that moment (seconds) are included too.
    ``also`` hears of everything else that has no code ending: (name, path).
    """
    pending, seen, home = [(str(root), 0)], 0, str(Path.home())
    while pending and seen < MAX_DIRECTORIES:
        directory, depth = pending.pop()
        seen += 1
        try:
            with os.scandir(directory) as entries:
                listed = list(entries)
        except OSError:
            closed(directory, "This folder could not be opened")
            continue
        if any(entry.name == "pyvenv.cfg" for entry in listed):
            continue  # a virtual environment under any name
        children = []
        for entry in listed:
            try:
                if is_link(entry):
                    continue
                if also and not is_code(entry.name):
                    also(entry.name, entry.path)
                if entry.is_dir(follow_symlinks=False):
                    name = entry.name.lower()
                    skipped = name in SKIPPED or (directory == home and name in HOME_SKIPPED)
                    if depth < MAX_DEPTH and not skipped:
                        children.append((entry.path, depth + 1))
                elif file_kind(entry.name, os.path.basename(directory)):
                    if entry.is_file(follow_symlinks=False):
                        yield Path(entry.path)
                    else:
                        closed(entry.path, NOT_A_FILE)
                elif code_since is not None and is_code(entry.name):
                    info = entry.stat(follow_symlinks=False)
                    # Windows keeps the old change time on a copy, but not the creation time.
                    if max(info.st_mtime, info.st_ctime) > code_since and info.st_size <= MAX_CODE:
                        yield Path(entry.path)
            except OSError:
                closed(entry.path, UNREADABLE)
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
    except (ValueError, RecursionError):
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


READERS = {
    "lines": formats.lines,
    "tree": formats.tree,
    "plist": formats.plist,
    "shell": formats.shell,
    "git": formats.git_credentials,
    "netrc": formats.netrc,
    "docker": formats.docker,
    "pgpass": formats.pgpass,
    "codex": formats.codex,
}


def read_file(path: Path, kind: str | None = None, prefix: str = "") -> FileScan:
    """Recognise every secret in one file. Problems never include file content.

    ``prefix`` names the tool whose file this is, for names that say too little: ``token``.
    """
    kind = kind or file_kind(path.name, path.parent.name) or ("code" if is_code(path.name) else "")
    try:
        content = contents(path, MAX_BYTES if kind in {"env", ""} else MAX_CODE)
    except EnvFileError as exc:
        return FileScan(problem=str(exc))
    except OSError:
        return FileScan(problem=UNREADABLE)
    return read_content(content, path, kind, prefix)


def read_content(content: bytes, path: PurePath, kind: str, prefix: str = "") -> FileScan:
    """The same for content that is already here, such as what Git is about to save."""
    if kind == "code":
        return recognise_rows(list(formats.code(content)), certain=True)
    if path.name.lower() in {"google-services.json", "googleservice-info.plist"}:
        prefix = "firebase"
    try:
        original, encoding = decoded(content)
        text = original.lstrip("\ufeff")
        if kind in {"env", ""}:
            rows = [
                (item.name, item.value.reveal(), item.line, item.commented)
                for item in assignments(text)
                if item.value is not None
            ]
        elif kind == "json":
            account = _service_account(text)
            if account.found:
                return account
            rows = list(formats.tree(text))
        elif kind == "toml":
            pairs = list(_flatten(tomllib.loads(text)))
            rows = [(name, value, _line_of(text, value), False) for name, value in pairs]
        elif kind == "pem":
            if re.fullmatch(r"[0-9a-f]{32}", text.strip()) and (
                path.name == "master.key" or path.parent.name == "credentials"
            ):
                return recognise_rows([("RAILS_MASTER_KEY", text.strip(), 1, False)])
            return _private_key(path.name, text.strip())
        elif kind == "plain":  # a file that is nothing but one token
            rows = [("token", text.strip(), 1, False)]
        elif kind == "link":
            fields = formats.LINKS.get((path.parent.name.lower(), path.name.lower()))
            fields = fields or formats.LINKS["", path.name.lower()]
            rows = [*formats.link(text, fields), *_other_rows(path.name, text)]
        else:
            rows = list(READERS[kind](text))
    except (EnvFileError, tomllib.TOMLDecodeError, RecursionError) as exc:
        return FileScan(problem=str(exc) if isinstance(exc, EnvFileError) else "Not readable text")
    if prefix:
        rows = [(f"{prefix}_{name}", *rest) for name, *rest in rows]
    if encoding == WINDOWS:
        # Which letters such bytes stand for is a guess, so a value with them is left out.
        rows = [row for row in rows if row[1].isascii()]
    settings = kind in {"lines", "tree", "plist"}
    scan = recognise_rows(rows, text.splitlines(), settings=settings)
    if kind == "env" and encoding:
        return replace(scan, warning=NOT_UTF8.format(encoding))
    return replace(scan, text=Secret(original)) if kind == "env" and rows else scan


def _other_rows(name: str, text: str) -> list[formats.Row]:
    """``wrangler.toml`` may hold plain variables besides the account it is linked to."""
    return list(formats.lines(text)) if name.endswith(".toml") else []


def _private_key(name: str, text: str) -> FileScan:
    if not re.match(r"-----BEGIN [A-Z ]*PRIVATE KEY-----", text) or len(text) > MAX_VALUE:
        return FileScan()
    apple = name.lower().startswith(("authkey_", "subscriptionkey_", "apiclient_"))
    match = Match("apple" if apple else "private_key", "developer" if apple else "other", True)
    return FileScan([Found(name, Secret(text), match, 1, False, name[:100], testable=False)])


def _line_of(text: str, value: str) -> int:
    return text.count("\n", 0, max(text.find(value), 0)) + 1


PASSWORD_IN_COMMENT = re.compile(
    r"\b(?:password|passwd|pass|pwd|pw)\b(?:\s*(is\b|[:=-])\s*|\s+)(\S{4,200})", re.IGNORECASE
)
# "Questions? dev-team@example.com" names whom to ask, not whose account it is.
CONTACT = re.compile(r"\b(?:ask|questions?|contact|maintain\w*)\b", re.IGNORECASE)


def _password_in(comment: str) -> str | None:
    """The password a comment names. "password stored in 1Password" is only a sentence."""
    for found in PASSWORD_IN_COMMENT.finditer(comment):
        value = found[2].rstrip(",;.")
        if "://" in value or EMAIL.search(value):
            continue
        word = re.fullmatch(r"[(\"']*[A-Z]?[^\W\d_A-Z]*[:!?)\"']*", value)
        if not word or found[1] in {":", "="} and found.end() == len(comment):
            return value
    return None


def _beside(lines: list[str], line: int) -> tuple[str | None, str | None, str | None]:
    """(email, password, note) from the comment on a line or right above it.

    People write whose key it is exactly there: ``# from rahul@example.com, recharged in May``.
    """
    texts = []
    if 0 < line <= len(lines):
        trailing = re.search(r"\s(?:#|//)\s*(.+)$", lines[line - 1])
        texts += [trailing[1]] if trailing else []
        above = line - 2
        while above >= 0 and line - above < 6:
            text = lines[above].strip()
            if not text.startswith(("#", "//")) or re.match(r"[#/\s]*(?:export\s+)?\w+\s*=", text):
                break
            texts.insert(0, text.lstrip("#/ "))
            above -= 1
    comment = " ".join(texts).strip(" -=#*")
    email = None if CONTACT.search(comment) else EMAIL.search(comment)
    password = _password_in(comment)
    # A note is stored as readable text, so a comment that may hold a password never becomes one.
    plain = (
        len(re.findall(r"[^\W\d_]{2,}", comment)) >= 2
        and not email
        and not password
        and not re.search(r"\bpass|\bpwd|\bpw\b", comment, re.IGNORECASE)
    )
    return (
        email.group() if email else None,
        password if email else None,
        comment[:200] if plain else None,
    )


BEARER = re.compile(r"\s*Bearer\s+", re.IGNORECASE)


def recognise_rows(
    rows: list[formats.Row],
    lines: list[str] | None = None,
    *,
    certain: bool = False,
    settings: bool = False,
) -> FileScan:
    """``certain`` accepts only values that prove their own service, for text such as code.

    ``settings`` leaves out sentences and names of secrets, which YAML and JSON are full of.
    """
    # A header holds the key behind a word: "Authorization": "Bearer …".
    rows = [(name, BEARER.sub("", value), line, commented) for name, value, line, commented in rows]
    active = {name: value for name, value, _, commented in rows if not commented}
    nearby = {} if certain else addresses(active.items())
    scan, seen = FileScan(), set()
    for name, value, line, commented in rows:
        value = value.strip()
        if value.startswith(TOKEN_PREFIX):
            if not commented:
                scan.tokens.append((name, value))
            continue
        if (name, value) in seen:
            continue
        # The last assignment wins in every loader, so earlier repeats are spare keys.
        spare = commented or (not certain and active.get(name, "").strip() != value)
        if value[:1] == "{" and (account := _service_account(value).found):
            seen.add((name, value))
            scan.found.append(replace(account[0], name=name, line=line, commented=spare))
            continue
        match = recognize(name, value, nearby, settings=settings)
        if match is None:
            named = None if commented else identify(name, value)
            if named and (named.certain or not certain):
                seen.add((name, value))
                tags = tuple(tags_for(name, value, named))
                label = label_for(name, named)
                scan.ids.append(Found(name, Secret(value), named, line, False, label, tags=tags))
            continue
        if (commented or certain) and not match.certain:
            continue  # a comment counts only when the value itself is unmistakable
        seen.add((name, value))
        away = own_address(name, match, nearby)
        email, password, note = _beside(lines or [], line)
        username = username_for(name, match, active)
        if username and EMAIL.fullmatch(username) and not email:
            email = username
        scan.found.append(
            Found(
                name,
                Secret(value),
                match,
                line,
                spare,
                label_for("" if name == "in code" else name, match),
                username,
                in_browser(name),
                email or email_for(name, match, active),
                note,
                Secret(password) if password else None,
                tuple(tags_for(name, value, match)),
                not away and not not_an_api_key(name, match),
                own_address=away,
            )
        )
    return scan


# --- Exports of browsers and password managers -------------------------------------------------

# Column names, without spaces and marks.
LOGIN_COLUMNS = {
    "password": ("password", "loginpassword"),
    "username": ("username", "loginusername", "loginname", "login", "user", "email"),
    "email": ("email",),
    "site": ("url", "loginuri", "website", "weburl", "address", "urls"),
    "name": ("name", "title", "account"),
    "note": ("note", "notes", "extra", "comments"),
    "type": ("type",),
    "fields": ("fields",),
    "code": ("totp", "logintotp", "otpauth"),
}
PERSONAL = re.compile(r"card|bank|identity|passport|driver|insurance|social", re.IGNORECASE)
# What signs a person in besides the password. Kept beside it, it would protect nothing.
CODES = re.compile(
    r"otp|\b[2m] ?fa\b|two.?factor|authenticator|\b(?:pin|cvv|cvc|seed)\b"
    r"|\brecovery (?:code|key|phrase)|\bbackup (?:code|phrase)",
    re.IGNORECASE,
)
PEM = re.compile(r"-----BEGIN ([A-Z ]*PRIVATE KEY)-----.{1,16000}?-----END \1-----", re.DOTALL)
MAX_NOTE = 500


def read_logins(text: str) -> FileScan | None:
    """Logins, and notes with keys, exported as CSV. None when it is something else.

    One-time codes, cards and identities are not taken over. ``left_out`` counts what was not.
    """
    head = text.partition("\n")[0].lower()
    if head.count(",") < 2 or "password" not in head or "=" in head:
        return None
    scan = FileScan(left_out={"rows": 0, "notes": 0, "codes": 0})
    try:
        rows = csv.DictReader(io.StringIO(text, newline=""))
        names = {re.sub(r"[^a-z]", "", name.lower()): name for name in rows.fieldnames or ()}
        columns = {
            field: next((names[name] for name in known if name in names), None)
            for field, known in LOGIN_COLUMNS.items()
        }
        if not columns["password"]:
            return None
        for line, row in enumerate(rows, 2):
            cell = {f: (row.get(c) or "") if c else "" for f, c in columns.items()}
            if any(cell.values()):
                _read_row(scan, line, cell)
    except csv.Error:
        return FileScan(problem="This CSV file could not be read.")
    if not scan.found and not scan.ids:
        return FileScan(problem="No password or key was found in this CSV file.")
    return scan


def _read_row(scan: FileScan, line: int, cell: dict[str, str]) -> None:
    """One row of an export: its login, and the keys that somebody wrote into its note."""
    value, note = cell.pop("password"), cell.pop("note")
    cell = {name: text.strip() for name, text in cell.items()}
    told = dict(row.rsplit(": ", 1) for row in cell["fields"].splitlines() if ": " in row)
    told = {name: text.replace(":\u00a0", ": ") for name, text in told.items()}
    own = _own(told)
    if own and not value:
        value, note = note, told.get("Note", "")
    note = (note if own else f"{note}\n{cell['fields']}").strip()
    user = (cell["username"] or told.get("User name") or cell["email"])[:200]
    site = website(re.split(r"[\s,]+", cell["site"] or told.get("Address", ""))[0])
    host = urlsplit(site).hostname.removeprefix("www.") if site else ""
    name = cell["name"] if "://" not in cell["name"] else ""
    label = (name or host or user or "Login")[:100]
    email = next(
        (e for e in (user, cell["email"], told.get("Email", "")) if EMAIL.fullmatch(e)), None
    )

    found = []
    if value.strip() and len(value) <= MAX_VALUE and not cell["site"].startswith("chrome:"):
        match = own or _match_login(label, value, user)
        key = match.kind != "password"
        variable = told.get("Variable") or "API_KEY"
        if not own and not key:
            variable = re.sub(r"\W+", "_", label).strip("_").upper() + "_PASSWORD"
        elif key and user == email and not service(match.service).username:
            user = told.get("User name", "")
        found.append(
            Found(
                variable,
                Secret(value if own or not key else value.strip()),
                match,
                line,
                False,
                label,
                user or None,
                email=email,
                tags=tuple(tags_for(variable, value, match)) if key else (),
                testable=not not_an_api_key(variable, match),
                site=site if not key or match.service == "unknown" else None,
            )
        )
    typed = re.match(r"NoteType:\s*(.+)", note)
    personal = PERSONAL.search(cell["type"] or (typed[1] if typed else ""))
    inside = [] if own or personal else _keys_in(label, note)
    rest = note
    for key in inside:
        rest = rest.replace(key.value.reveal(), "\0")
    if inside:
        rest = "\n".join(text for text in rest.splitlines() if text.strip() and "\0" not in text)
    if found or not has_card(rest):
        alone = len(inside) == 1 and not found
        for key in inside:
            named = label if alone or key.match.kind == "password" else key.label or label
            found.append(replace(key, line=line, label=named, email=key.email or email))

    left = scan.left_out
    left["codes"] += bool(cell["code"])
    left["rows"] += not found
    keep = rest[:MAX_NOTE] if rest and (own or not holds_secret(rest)) else None
    left["notes"] += bool(found and rest and keep != rest)
    for entry in found:
        (scan.ids if entry.match.kind == "id" else scan.found).append(replace(entry, note=keep))


def _own(told: dict[str, str]) -> Match | None:
    """What QuotaMesh's own export says about an entry, so that it comes back as the same one."""
    kind = next((id for id, name in CATEGORIES.items() if name == told.get("Kind")), None)
    known = next((s.id for s in services().values() if s.name == told.get("Service")), None)
    other = "password" if kind == "password" else "unknown"
    return Match(known or other, kind, False) if kind else None


def _match_login(label: str, value: str, user: str) -> Match:
    """People keep keys in password managers too: "OpenWeather API key", without a user name."""
    match = recognize("API_KEY", value)
    if match and match.certain:
        return match
    named = None if user else recognize(formats.spoken(label), value)
    return named if named and named.service != "unknown" else Match("password", "password", False)


def _is_code(name: str, value: str) -> bool:
    """One-time password seeds and recovery codes, by their name or by how they look."""
    looks = re.fullmatch(r"(?i:otpauth:.*)|[A-Z2-7]{16,}=*", value)
    return bool(looks or CODES.search(name.replace("_", " ")))


def _keys_in(title: str, text: str) -> list[Found]:
    """Keys and passwords in a note. Codes for signing in are left alone."""
    if _is_code(title, ""):
        return []
    if text.startswith("{") and (account := _service_account(text)).found:
        return account.found
    name = formats.spoken(title)
    rows = [(name, pem.group(), 1, False) for pem in PEM.finditer(text)]
    text = PEM.sub("", text).strip()
    parts = text.split()
    rows += formats.tree(text) if text.startswith("{") else formats.note(text)
    rows += [("in code", part, 1, False) for part in parts if "://" in part and "@" in part]
    rows += [("in code", row[1], 1, False) for row in formats.code(text.encode())]
    keys = recognise_rows([row for row in rows if not _is_code(*row[:2])]).found
    if not keys and len(parts) == 1 and not _is_code(name, text):
        keys = recognise_rows([(name, text, 1, False)]).found
    found = {}
    for key in keys:
        value = key.value.reveal()
        # "Password reset: ask Anna" is no password.
        password = " " not in value and words(key.name)[-1] in PASSWORD_WORDS
        if key.match.kind != "password" or password:
            found.setdefault(value, key if key.name.isupper() else replace(key, name="API_KEY"))
    return list(found.values())


def website(text: str | None) -> str | None:
    """The address of a site without its path: the same for every page of it."""
    text = (text or "").strip()
    if not text or any(ch.isspace() for ch in text):
        return None
    try:
        url = urlsplit(text if "://" in text else "https://" + text)
        if url.scheme not in ("http", "https") or "." not in (url.hostname or ""):
            return None
        port = f":{url.port}" if url.port else ""
    except ValueError:
        return None
    return f"{url.scheme}://{url.hostname}{port}"[:300]


def read_pasted(text: str) -> FileScan:
    """Recognise a pasted key, ``NAME=value`` line, exported logins, or whole file."""
    if logins := read_logins(text.lstrip("\ufeff \t\r\n")):
        return logins
    text = text.strip().removeprefix("\ufeff")
    if len(text) > MAX_BYTES:
        return FileScan(problem="That is too long. Add the project's folder instead.")
    if re.match(r"\{\s*\"", text):
        account = _service_account(text)
        return account if account.found else recognise_rows(list(formats.tree(text)))
    single = "\n" not in text or text.startswith("-----BEGIN")
    if single and not re.match(r"(?:export\s+)?[A-Za-z_]\w*\s*=", text):
        if looks_fake(text):
            return FileScan(problem="That looks like a placeholder, not a real key.")
        if public := identify("KEY", text):
            found = Found("ID", Secret(text), public, 1, False, label_for("KEY", public))
            return FileScan(ids=[found])
        match = recognize("API_KEY", text)
        if not match and " " in text and not text.startswith("-----BEGIN"):
            return FileScan(problem="No key was found in that text. Paste only the key itself.")
        match = match or Match("unknown", "other", False)
        tags = tuple(tags_for("API_KEY", text, match))
        label = label_for("Key", match)
        return FileScan([Found("API_KEY", Secret(text), match, 1, False, label, tags=tags)])
    try:
        rows = [
            (item.name, item.value.reveal(), item.line, item.commented)
            for item in assignments(text)
            if item.value is not None
        ]
    except EnvFileError as exc:
        return FileScan(problem=str(exc))
    scan = recognise_rows(rows, text.splitlines())
    if not scan.found and not scan.ids and len(rows) == 1 and not looks_fake(rows[0][1]):
        # A single explicit line is saved even when the name gives no hint.
        name, value, line, _ = rows[0]
        match = Match("unknown", "other", False)
        return FileScan([Found(name, Secret(value), match, line, False, name[:100])])
    return scan
