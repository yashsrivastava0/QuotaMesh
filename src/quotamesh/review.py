"""Look at one project for ``quotamesh check``: what would leak, and what will not work.

Nothing is saved, the vault stays closed, and a result never holds a value.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath

from quotamesh import care, checkup, gitinfo
from quotamesh.envfile import text_of
from quotamesh.scan import MAX_CODE, Found, file_kind, is_code, read_content, read_file, walk
from quotamesh.services import service

REMOVE = "Take it out with `git rm --cached` and add it to .gitignore."
UNREADABLE = "This folder cannot be read."
STAGED = f"The next commit would put this file into Git. {REMOVE}"
IN_GIT = f"This file is in Git. {REMOVE} Older commits still have it, so change its keys."
OPEN = "The next `git add` would take this file along. Add it to .gitignore."


@dataclass(frozen=True)
class Note:
    file: str
    line: int | None
    text: str
    hint: bool = False  # worth knowing, but nothing leaks or fails because of it


class ReviewError(Exception):
    """There is nothing that could be looked at."""


# --- Files that others get to see -----------------------------------------------------------------


def is_env(path: PurePath) -> bool:
    """A file for one computer only. ``.envrc`` is a script that teams share on purpose."""
    return file_kind(path.name, path.parent.name) == "env" and path.name.lower() != ".envrc"


def _aside(path: PurePath) -> bool:
    return bool({part.lower() for part in path.parent.parts} & care.ASIDE)


def _elsewhere(address: str) -> bool:
    """Whether a database is on another computer. ``app:app@db:5432`` is a container's default."""
    server = r".*@([^@/:?,;]+)|.*?\b(?:server|host|data source)\s*=\s*(?:tcp:)?([^;,:]+)"
    found = re.match(server, address, re.IGNORECASE)
    host = (found[1] or found[2]).strip() if found else ""
    return not found or "." in host and not host.startswith(("127.", "0."))


def _real(found: Found) -> bool:
    """A key and not a stand-in: its format proves it, or its name does and it looks random."""
    value, match = found.value.reveal(), found.match
    if match.service == "database":
        return _elsewhere(value)
    named = match.service not in {"unknown", "app_secret", "password"}
    return match.certain or named and len(value) >= 20 and len(re.findall(r"\d", value)) >= 3


# Every visitor of a Firebase app gets its key, which only names the project.
# https://firebase.google.com/docs/projects/api-keys
FIREBASE = re.compile(rb"messagingSenderId|firebaseapp\.com|firebase_url|firebasestorage")


def _real_keys(path: PurePath, content: bytes) -> Iterator[tuple[int | None, str, str]]:
    """Line, service and value of every real key that is written in a file."""
    if b"\0" in content[:8000]:
        return  # not text
    kind = "" if checkup.is_template(path.name) else file_kind(path.name, path.parent.name)
    places, firebase = set(), FIREBASE.search(content)
    # The file's own kind first: it knows that a key file is Apple's, where code cannot.
    for reader in sorted({"code", kind} - {None}, key="code".__eq__):
        lines = {line for line, _ in places}
        with suppress(RecursionError):  # JSON that is nested on purpose
            for found in filter(_real, read_content(content, path, reader).found):
                if firebase and found.value.reveal().startswith("AIza"):
                    continue
                if (
                    reader == "code"
                    and found.match.service == "private_key"
                    and found.line in lines
                ):
                    continue
                places.add((found.line, service(found.match.service).name))
                yield found.line, service(found.match.service).name, found.value.reveal()


def _keys(path: PurePath, content: bytes) -> Iterator[Note]:
    for line, name in sorted({(line, name) for line, name, _ in _real_keys(path, content)}):
        yield Note(path.as_posix(), line, f"A real key is written here ({name}).")


def _secrets(path: PurePath, content: bytes) -> Iterator[tuple[int | None, str, str]]:
    """Line, variable and value of what a ``.env`` file holds. There the names tell a secret."""
    with suppress(RecursionError):
        for found in read_content(content, path, "env").found:
            value = found.value.reveal()
            if found.match.service != "database" or _elsewhere(value):
                yield found.line, found.name, value


def _leaks(path: PurePath, content: bytes, text: str) -> Iterator[Note]:
    """``text`` is what to say about a ``.env`` file. Those of tests and examples may be shared."""
    if is_env(path) and not _aside(path):
        yield Note(path.as_posix(), None, text)
    else:
        yield from _keys(path, content)


def _written(path: PurePath, content: bytes, before: bytes) -> list[Note]:
    """The secrets that a change writes into a file which is in Git already."""
    env = is_env(path) and not _aside(path)
    read = _secrets if env else _real_keys
    had = {value for _, _, value in read(path, before)}
    new = {
        (line, what)
        for line, what, value in read(path, content)
        if value not in had and value.encode("utf-8", "replace") not in before
    }
    about = "A new secret is written into this file, which is in Git"
    text = about if env else "A real key is written here"
    return [Note(path.as_posix(), line, f"{text} ({what}).") for line, what in sorted(new)]


# --- Git ------------------------------------------------------------------------------------------


def _program() -> str | None:
    """Git from PATH. Windows would also start a ``git.exe`` that lies in the current folder."""
    name = "git.exe" if os.name == "nt" else "git"
    places = (os.path.join(place, name) for place in os.get_exec_path() if os.path.isabs(place))
    return next((p for p in places if os.path.isfile(p) and os.access(p, os.X_OK)), None)


WHERE = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")


def _git(folder: Path, *command: str, data: bytes = b"", ours: bool = False) -> tuple[int, bytes]:
    """Ask Git without letting the repository's own settings start a program or a connection.

    ``ours`` keeps what Git tells a hook about the commit that is being made.
    """
    program = _program()
    if program is None:
        raise ReviewError("Git was not found on this computer.")
    env = {name: value for name, value in os.environ.items() if name not in WHERE}
    if ours:  # they may be relative to the folder the hook runs in
        env |= {name: os.path.abspath(os.environ[name]) for name in WHERE if os.environ.get(name)}
    env |= {
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_ALLOW_PROTOCOL": "none",
        "GIT_TERMINAL_PROMPT": "0",
    }
    settings = ("-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}")
    try:
        done = subprocess.run(
            [program, "--no-pager", *settings, "-C", str(folder), *command],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ReviewError("Git did not answer.") from None
    return done.returncode, done.stdout


def _staged_files(folder: Path) -> dict[str, bytes]:
    """Path and content of every changed file, as the next commit would have it."""
    code, listed = _git(
        folder,
        *("-c", "diff.relative=false", "diff", "--cached", "--raw", "-z", "--no-abbrev"),
        *("--no-renames", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all"),
        "--diff-filter=d",
        ours=True,
    )
    if code:
        raise ReviewError("Git could not say what is staged here. Is this folder in a repository?")
    parts = listed.split(b"\0")
    # ":100644 100644 <old> <new> M" and the path take turns. Links and submodules hold no text.
    names = {
        path.decode("utf-8", "replace"): about.split()[3]
        for about, path in zip(parts[::2], parts[1::2], strict=False)
        if about.split()[1].startswith(b"100")
    }
    if not names:
        return {}
    ask = b"\n".join(dict.fromkeys(names.values())) + b"\n"
    code, listed = _git(folder, "cat-file", "--batch-check", data=ask, ours=True)
    rows = [row.split() for row in listed.splitlines()]
    if code or any(len(row) != 3 for row in rows):
        raise ReviewError("Git could not read what is staged here.")
    small = [row[0] for row in rows if int(row[2]) <= MAX_CODE]
    code, listed = _git(folder, "cat-file", "--batch", data=b"\n".join([*small, b""]), ours=True)
    content, at = {}, 0
    while at < len(listed):
        end = listed.index(b"\n", at)
        name, _, size = listed[at:end].split()
        content[name] = listed[end + 1 : end + 1 + int(size)]
        at = end + 2 + int(size)
    if code or len(content) != len(small):
        raise ReviewError("Git could not read what is staged here.")
    return {path: content.get(name, b"") for path, name in names.items()}


def leaking(
    folder: Path, name: str, content: bytes, text: str, new_only: bool, ours: bool = False
) -> list[Note]:
    """What a commit of this file would take along. ``name`` is from the top of the repository.

    With ``new_only``, as the commit hook asks, a file that the last commit has already counts only
    for the secrets that the change writes into it. ``ours`` is as for ``_git``.
    """
    notes = list(_leaks(PurePosixPath(name), content, text))
    if new_only and notes:
        code, before = _git(folder, "cat-file", "blob", f"HEAD:{name}", ours=ours)
        if not code:
            return _written(PurePosixPath(name), content, before)
    return notes


def staged(folder: Path, new_only: bool = False) -> list[Note]:
    """What the next commit would take along that should stay on this computer."""
    if not folder.is_dir():
        raise ReviewError(UNREADABLE)
    return [
        note
        for path, content in sorted(_staged_files(folder).items())
        for note in leaking(folder, path, content, STAGED, new_only, ours=True)
    ]


def _open(repository: Path, paths: list[str]) -> set[str]:
    """Those that no rule keeps out of Git. Git also knows the rules of the whole computer."""
    if not paths:
        return set()
    ask = "\0".join([*paths, ""]).encode("utf-8", "surrogateescape")
    with suppress(ReviewError):
        code, listed = _git(repository, "check-ignore", "-z", "--stdin", data=ask)
        if code in {0, 1}:
            return set(paths) - set(listed.decode("utf-8", "surrogateescape").split("\0"))
    return {path for path in paths if not checkup.ignored(repository, path)}


def _shared(root: Path, files: Iterable[Path]) -> dict[Path, str]:
    """Files under ``root`` that are in Git or would get there next, and what to say about them."""
    repositories: dict[Path, Path | None] = {}

    def repository(place: Path) -> Path | None:
        if place not in repositories:
            top = place == place.parent
            above = None if top else repository(place.parent)
            repositories[place] = place if (place / ".git").exists() else above
        return repositories[place]

    inside: dict[Path, list[str]] = {}
    for file in (root / ".env", *files):
        if found := repository(file.parent):
            inside.setdefault(found, []).append(file.relative_to(found).as_posix())
    result = {}
    for place, paths in inside.items():
        tracked = gitinfo.tracked(place)
        # A file that is gone from the folder may still be in Git.
        named = (p for p in tracked if "env" in p.lower() or "vars" in p.lower())
        named = (place / p for p in named if is_env(PurePosixPath(p)))
        result |= {file: IN_GIT for file in named if not file.is_symlink()}
        result |= {place / p: IN_GIT for p in paths if p in tracked}
        fresh = [p for p in paths if p not in tracked and (place / p).exists()]
        result |= {place / p: OPEN for p in _open(place, fresh)}
    return {file: text for file, text in result.items() if file.is_relative_to(root)}


# --- One folder -----------------------------------------------------------------------------------


def _listing(names: list[str]) -> str:
    if len(names) > 8:
        return ", ".join(names[:7]) + f" and {len(names) - 7} more"
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))


def _missing(root: Path, gaps: list[checkup.Missing]) -> Iterator[Note]:
    for gap in gaps:
        text = text_of(root / gap.template)
        lines = {item.name: item.line for item in checkup.parse(text)}
        # A variable that is already set reaches the program without a file.
        needed = [name for name in gap.needed if name not in os.environ]
        preset = [name for name in gap.preset if name not in os.environ]
        if gap.exists:
            for name in needed:
                yield Note(gap.template, lines[name], f"{name} is missing in {gap.target}.")
            if preset:
                text = f"{gap.target} does not have {_listing(preset)}. The example has a value."
                yield Note(gap.template, lines[preset[0]], text, hint=True)
        elif needed or preset:
            text = f"There is no {gap.target} yet. It is for {_listing(needed or preset)}."
            hint = not needed or checkup.mode(gap.template) != "local"
            yield Note(gap.template, None, text, hint)


def _content(file: Path) -> bytes:
    with suppress(OSError):
        if file.is_file() and file.stat().st_size <= MAX_CODE:
            return file.read_bytes()
    return b""  # its name may still say enough


def folder(root: Path, code: bool = False) -> list[Note]:
    """Everything worth telling about one project. With ``code``, also what its code reads."""
    try:
        root = root.resolve()
        os.scandir(root).close()
    except OSError:
        raise ReviewError(UNREADABLE) from None
    if root in {Path.home().resolve(), Path(root.anchor)}:
        raise ReviewError("Choose one project, not the folder that holds everything.")
    examples: list[Path] = []

    def also(name: str, path: str) -> None:
        if checkup.is_template(name) and os.path.isfile(path):
            examples.append(Path(path))

    # A named pipe, as password managers make them, would wait for somebody to write.
    found = [file for file in walk(root, code_since=0.0, also=also) if file.is_file()]
    envs = [file for file in found if is_env(file)]
    shared = _shared(root, [file for file in found if not is_code(file.name)])
    notes: list[Note] = []
    for file in {*found, *examples, *shared}:
        inside = file.relative_to(root)
        if file not in shared and not is_code(file.name) and file not in examples:
            continue  # it stays on this computer, which is where keys belong
        notes += _leaks(inside, _content(file), shared.get(file, ""))
    unread: dict[str, str] = {}
    files, templates = care.read(root, care.folders_of(root, [*envs, *examples]), unread)
    for file in envs:
        name = file.relative_to(root)
        if name.as_posix() not in files and not _aside(name):
            problem = read_file(file).problem or "Could not be read"
            notes.append(Note(name.as_posix(), None, f"{problem}.", hint="UTF-8" not in problem))
    for name, text in files.items():
        for odd in checkup.odd_values(text) if is_env(PurePosixPath(name)) else ():
            text = f"{odd.name}: {odd.text}." if odd.name else f"{odd.text}."
            notes.append(Note(name, odd.line, text, hint=odd.kind == "twice"))
    notes += _missing(root, care.missing(root, files, templates, unread))
    if code:
        read = checkup.read_code(root)
        for row in checkup.undefined(read, files, templates):
            if row["name"] not in os.environ:
                text = f"The code reads {row['name']}, which no .env file sets."
                notes.append(Note(row["file"], row["line"], text, hint=True))
        if not read.complete:
            notes.append(Note(".", None, "There is too much code to read all of it.", hint=True))
    return sorted(notes, key=lambda note: (note.hint, note.file, note.line or 0))
