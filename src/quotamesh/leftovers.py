"""Copies of saved keys where people forget them: chats with AI assistants, command histories and
old commits.

Only values that are saved already are looked for, and only after a press. Nothing is changed,
kept or logged, and a result never holds a value or the text around it.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, BinaryIO

from quotamesh.library import Library, LibraryError
from quotamesh.recognize import TRIVIAL, looks_fake
from quotamesh.scan import is_link

SECONDS, GIT_SECONDS = 20, 60
MAX_FILE = 200 * 1024 * 1024
CHUNK = 1024 * 1024
LONG_LINE = 4 * CHUNK
MIN_LENGTH = 12  # shorter values also appear by chance
MAX_DEPTH = 20

# --- Where the tools keep them -------------------------------------------------------------------

# Paths from the home folder; ``*`` stands for any one name, and a folder for everything in it. Each
# comes from the tool's documentation or source, read on 24 December 2026. Left out: Windsurf (its
# chats are encrypted), Zed (compressed), and Terminal's .zsh_sessions (no source could be read).
CHATS = {
    # https://code.claude.com/docs/en/claude-directory#application-data
    "Claude Code": (
        ".claude/projects",
        ".claude/history.jsonl",
        ".claude/file-history",
        ".claude/session-env",
        ".claude/shell-snapshots",
        ".claude/paste-cache",
        ".claude/plans",
        ".claude/tasks",
        ".claude/todos",
        ".claude/uploads",
        ".claude/debug",
        ".claude/child-logs",
        ".claude/logs",
        ".claude/backups",
    ),
    # github.com/openai/codex: codex-rs/{message-history,rollout}/src/lib.rs, state/src/sqlite.rs;
    # the log folder is in https://developers.openai.com/codex/config-reference
    "Codex": (
        ".codex/history.jsonl",
        ".codex/sessions",
        ".codex/archived_sessions",
        ".codex/log",
        ".codex/*.sqlite*",
    ),
    # github.com/google-gemini/gemini-cli: packages/core/src/config/storage.ts
    "Gemini CLI": (".gemini/tmp",),
    # github.com/QwenLM/qwen-code: packages/core/src/config/storage.ts
    "Qwen Code": (".qwen/projects", ".qwen/tmp", ".qwen/debug"),
    # https://forum.cursor.com/t/77295 and /t/156422; the databases are among the editors below
    "Cursor": (".cursor/projects", ".cursor/chats"),
    # docs.github.com/en/copilot/reference/copilot-cli-reference/cli-config-dir-reference
    "Copilot CLI": (
        ".copilot/session-state",
        ".copilot/command-history-state",
        ".copilot/session-store.db*",
        ".copilot/logs",
    ),
    # github.com/continuedev/continue: core/util/paths.ts
    "Continue": (".continue/sessions", ".continue/dev_data", ".continue/logs"),
    # https://opencode.ai/v1/docs/troubleshooting and packages/util/src/global-roots.ts
    "OpenCode": (
        ".local/share/opencode/opencode*.db*",
        ".local/share/opencode/log",
        ".local/state/opencode/prompt-history.jsonl",
    ),
    # github.com/block/goose: documentation/docs/guides/logs.md
    "Goose": (
        ".config/goose/history.txt",
        ".local/share/goose/sessions",
        ".local/state/goose/logs",
        "AppData/Roaming/Block/goose/data",
    ),
}
COMMANDS = {
    "Bash": (".bash_history",),  # man bash, FILES
    # /etc/zshrc of macOS (apple-oss-distributions/zsh) and Functions/Newuser/zsh-newuser-install
    "Zsh": (".zsh_history", ".histfile"),
    "Fish": (".local/share/fish/*_history",),  # fishshell.com/docs/current/cmds/history.html
    # learn.microsoft.com, about_PSReadLine; elsewhere than on Windows in .local/share
    "PowerShell": (
        "AppData/Roaming/Microsoft/Windows/PowerShell/PSReadLine/*_history.txt",
        ".local/share/powershell/PSReadLine/*_history.txt",
    ),
    "Python": (".python_history",),  # docs.python.org/3/library/site.html
    "IPython": (".ipython/profile_*/history.sqlite*",),  # its reference, "Input caching system"
    "Node.js": (".node_repl_history",),  # nodejs.org/api/repl.html
    # postgresql.org/docs/current/app-psql.html, also with the database in its name
    "PostgreSQL": (".psql_history*", "AppData/Roaming/postgresql/psql_history*"),
    "MySQL": (".mysql_history", ".mariadb_history"),  # client/mysql.cc of both
    "Redis": (".rediscli_history",),  # src/redis-cli.c
    # github.com/mongodb-js/mongosh: packages/cli-repl/src/config-directory.ts
    "MongoDB": (
        ".mongodb/mongosh/mongosh_repl_history",
        "AppData/Roaming/mongodb/mongosh/mongosh_repl_history",
    ),
    # github.com/atuinsh/atuin: crates/atuin-client/src/settings.rs
    "Atuin": (".local/share/atuin/history.db*",),
}
# Editors built on VS Code, in one folder per system (src/vs/platform/environment/node).
EDITORS = {
    "Code": "Copilot Chat in VS Code",
    "Code - Insiders": "Copilot Chat in VS Code",
    "Cursor": "Cursor",
}
APPS = {"darwin": "Library/Application Support/", "win32": "AppData/Roaming/"}
IN_EDITOR = {
    # src/vs/workbench/contrib/chat: chatSessionStore.ts and chatEditingSessionStorage.ts
    "": (
        "workspaceStorage/*/chatSessions",
        "workspaceStorage/*/chatEditingSessions",
        "workspaceStorage/*/state.vscdb*",
        "globalStorage/emptyWindowChatSessions",
        "globalStorage/transferredChatSessions",
        "globalStorage/state.vscdb*",
    ),
    # github.com/cline/cline: apps/vscode/src/core/storage/disk.ts
    "Cline": ("globalStorage/saoudrizwan.claude-dev/tasks",),
    # github.com/RooCodeInc/Roo-Code: src/utils/storage.ts
    "Roo Code": ("globalStorage/rooveterinaryinc.roo-cline/tasks",),
}
# In the project itself. https://aider.chat/docs/config/options.html#history-files
IN_PROJECT = {"Aider": (".aider.chat.history.md", ".aider.input.history", ".aider.llm.history")}


def places(home: Path, projects: Iterable[Path] = ()) -> Iterator[tuple[str, str, Path, str]]:
    """(chat or commands, tool, folder, path inside it) for this system."""
    for kind, tools in (("chat", CHATS), ("commands", COMMANDS)):
        for tool, paths in tools.items():
            yield from ((kind, tool, home, path) for path in paths)
    for editor, own in EDITORS.items():
        user = f"{APPS.get(sys.platform, '.config/')}{editor}/User/"
        for tool, paths in IN_EDITOR.items():
            yield from (("chat", tool or own, home, user + path) for path in paths)
    for project in projects:
        for tool, paths in IN_PROJECT.items():
            yield from (("chat", tool, project, path) for path in paths)


def _files(folder: Path, path: str, ends: float) -> Iterator[Path | os.DirEntry]:
    """Regular files at one place. Links are not followed: one with the name itself is told."""
    pending = [(folder, path.split("/"), 0)]
    while pending and time.monotonic() < ends:
        directory, parts, depth = pending.pop()
        with suppress(OSError):
            if parts and "*" not in parts[0]:
                entries = [Path(directory, parts[0])]
            else:
                with os.scandir(directory) as listed:
                    entries = [e for e in listed if not parts or fnmatch(e.name, parts[0])]
            for entry in entries:
                with suppress(OSError):
                    if is_link(entry):
                        if isinstance(entry, Path):
                            yield entry
                    elif entry.is_dir():
                        if depth < MAX_DEPTH:
                            pending.append((entry, parts[1:], depth + 1))
                    elif len(parts) < 2 and entry.is_file():
                        yield entry


def _opened(path: str) -> BinaryIO:
    """A regular file, also when somebody exchanges it for a link or a pipe at this moment."""
    flags = os.O_RDONLY
    for name in ("O_BINARY", "O_NOFOLLOW", "O_NONBLOCK"):
        flags |= getattr(os, name, 0)
    stream = os.fdopen(os.open(path, flags), "rb", buffering=0)
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise OSError("Not a regular file")
    return stream


# --- Many known values at once -------------------------------------------------------------------

ORDINARY = re.compile(
    r"(?i)(?:[\W\d_]|super|secret|pass(?:word|wd|phrase)?|admin(?:istrator)?|root|user(?:name)?"
    r"|test(?:ing)?|dev(?:elopment)?|prod(?:uction)?|staging|local(?:host)?|default|change|please"
    r"|mysql|mariadb|mongo(?:db)?|postgres(?:ql)?|redis|database|db|server|client|session|auth"
    r"|my|the|your|app|api|key|token|jwt|welcome|hello|world|qwerty|letmein|guest|demo|this|me)++"
)


def telling(value: str) -> bool:
    """Whether finding this value means anything: long enough, and not just common words."""
    return (
        len(value) >= MIN_LENGTH
        and value.lower() not in TRIVIAL
        and not looks_fake(value)
        and not ORDINARY.fullmatch(value)
        and not re.fullmatch(r"[A-Za-z]?[a-z]{0,24}", value)
    )


def _forms(value: str) -> set[bytes]:
    """How a value looks in a file: as it is, and inside JSON, which may be inside JSON again."""
    lines = value.replace("\\n", "\n").split()
    encoded = [line for line in lines if re.fullmatch(r"[A-Za-z0-9+/=]{40,}", line)]
    if len(lines) > 1 and encoded:
        # Line numbers and quotes break up a private key, but never one of its lines.
        return {encoded[len(encoded) // 2].encode()}
    forms = {value}
    for _ in range(2):
        forms |= {json.dumps(f, ensure_ascii=a)[1:-1] for f in forms for a in (True, False)}
    return {form.encode("utf-8", "replace") for form in forms}


class Values:
    """The saved values to look for, by the ids of their keys."""

    PIECE = 5

    def __init__(self, known: dict[str, list[int]]):
        self.count = len({key for ids in known.values() for key in ids})
        self.keys: dict[bytes, set[int]] = defaultdict(set)
        for value, ids in known.items():
            for form in _forms(value):
                self.keys[form].update(ids)
        self.longest = max(map(len, self.keys), default=1)
        # One plain search per key takes long with many keys, and one expression for all of them
        # longer. So a few letters are chosen that appear in every value, and one expression for
        # each looks for it and what follows it: four times as fast with 150 keys.
        first = self._letters()
        self.pieces: dict[bytes, list[tuple[bytes, int]]] = defaultdict(list)
        for value in self.keys:
            at = max(i for i in range(len(value) - self.PIECE + 1) if value[i] in first)
            self.pieces[value[at : at + self.PIECE]].append((value, at))
        self.searches = []
        for letter in first:
            rest = sorted({piece[1:] for piece in self.pieces if piece[0] == letter})
            if rest:
                second = b"|".join(sorted({re.escape(piece[:1]) for piece in rest}))
                every = b"|".join(map(re.escape, rest))
                pattern = b"%b(?=%b)(?=%b)" % (re.escape(bytes([letter])), second, every)
                self.searches.append(re.compile(pattern, re.DOTALL))

    def _letters(self) -> list[int]:
        """A few bytes, rare in text and code, so that each value has one of them."""

        def rare(letter: int) -> float:
            return 1 if 65 <= letter <= 90 else 0.5 if 48 <= letter <= 57 else 0.12

        left = {value: set(value[: 1 - self.PIECE]) for value in self.keys}
        chosen = []
        while left:
            counts = Counter(letter for letters in left.values() for letter in letters)
            best = max(sorted(counts), key=lambda letter: counts[letter] * rare(letter))
            chosen.append(best)
            left = {value: letters for value, letters in left.items() if best not in letters}
        return chosen

    def find(self, data: bytes) -> Iterator[tuple[int, bytes]]:
        """(position, value) of each one in ``data``."""
        for search in self.searches:
            for found in search.finditer(data):
                at = found.start()
                for value, before in self.pieces[data[at : at + self.PIECE]]:
                    if at >= before and data.startswith(value, at - before):
                        yield at - before, value


def saved_values(library: Library) -> tuple[Values, int]:
    """The values worth looking for, and the number of keys whose values are too ordinary."""
    known = defaultdict(list)
    with library.store.connection() as conn:
        rows = conn.execute(
            "SELECT id FROM credentials WHERE deleted_at IS NULL AND kind!='id' ORDER BY id"
        ).fetchall()
        for row in rows:
            value = (library.store.reveal(row["id"]) or "").strip()
            if telling(value):
                known[value].append(row["id"])
    values = Values(known)
    return values, len(rows) - values.count


# --- Chats and command histories -----------------------------------------------------------------

BUSY = threading.Lock()


@contextmanager
def _alone() -> Iterator[None]:
    if not BUSY.acquire(blocking=False):
        raise LibraryError("QuotaMesh is already looking. Wait a moment.")
    try:
        yield
    finally:
        BUSY.release()


def _counted(stream: BinaryIO, values: Values, ends: float) -> Counter:
    """How often each key is in a file, as far as the time allows."""
    times, tail = Counter(), b""
    while time.monotonic() < ends and (chunk := stream.read(CHUNK)):
        data = tail + chunk
        for at, value in values.find(data):
            if at + len(value) > len(tail):  # otherwise it was counted with the last piece
                times.update(values.keys[value])
        tail = data[1 - values.longest :]
    return times


def search(library: Library, home: Path, seconds: float = SECONDS) -> dict[str, Any]:
    """Look for saved keys in the chats and command histories below ``home``, newest first."""
    with _alone():
        ends = time.monotonic() + seconds
        values, left_out = saved_values(library)
        result = {"complete": True, "keys": values.count, "left_out": left_out}
        result |= {"files": 0, "found": [], "skipped": []}
        if not values.count:
            return result
        with library.store.connection() as conn:
            projects = [
                Path(row["path"])
                for row in conn.execute(
                    "SELECT path FROM project_profiles "
                    "WHERE path IS NOT NULL AND deleted_at IS NULL"
                )
            ]
        files = {}
        for kind, tool, folder, path in places(home, [home, *projects]):
            for entry in _files(folder, path, ends):
                with suppress(OSError):
                    info = entry.stat(follow_symlinks=False)
                    files[os.fspath(entry)] = info, {"kind": kind, "tool": tool}
        for path, (info, place) in sorted(files.items(), key=lambda f: -f[1][0].st_mtime):
            if time.monotonic() >= ends:
                break
            changed = datetime.fromtimestamp(info.st_mtime, UTC).isoformat(timespec="seconds")
            place |= {"file": _short(path, home), "changed": changed}
            problem, times = None, Counter()
            if not stat.S_ISREG(info.st_mode):
                problem = "A link to another place"
            elif info.st_size > MAX_FILE:
                problem = "Too large"
            else:
                try:
                    with _opened(path) as stream:
                        times = _counted(stream, values, ends)
                    result["files"] += 1
                except OSError:
                    problem = "Could not be read"
            if problem:
                result["skipped"].append(place | {"reason": problem})
            if times:
                keys = [{"id": key, "times": count} for key, count in sorted(times.items())]
                result["found"].append(place | {"keys": keys})
        result["complete"] = time.monotonic() < ends
        return result


def _short(path: str, home: Path) -> str:
    """``~/.claude/history.jsonl``"""
    with suppress(ValueError):
        return "~/" + Path(path).relative_to(home).as_posix()
    return Path(path).as_posix()


# --- Old commits ---------------------------------------------------------------------------------

# A repository's own settings may name programs that Git starts for it. Everything that could is
# turned off here: https://git-scm.com/docs/git-config, https://git-scm.com/docs/git-log
SAFE = {
    "core.fsmonitor": "false",
    "core.hooksPath": os.devnull,
    "core.pager": "cat",
    "core.quotePath": "false",
    "diff.relative": "false",
    "gc.auto": "0",
    "log.follow": "false",
    "log.showRoot": "true",
    "log.showSignature": "false",
    "maintenance.auto": "false",
    "protocol.allow": "never",
    "safe.bareRepository": "explicit",
}
OPTIONS = [
    *["--all", "--patch", "--cc", "--full-history", "--unified=0", "--text", "--no-renames"],
    *["--no-ext-diff", "--no-textconv", "--no-show-signature", "--no-notes", "--no-color"],
    *["--submodule=short", "--src-prefix=a/", "--dst-prefix=b/", "--format=%x00%H %ct %cI"],
]
# ``--text`` also shows files that .gitattributes hides, so pictures and the like are left out.
MEDIA = "png jpg jpeg gif webp avif ico icns bmp tif tiff psd pdf mp3 mp4 m4a mov avi webm wav ogg "
MEDIA += "woff woff2 ttf otf eot zip gz tgz bz2 xz zst 7z rar jar whl dmg iso exe dll so dylib wasm"
WITHOUT_MEDIA = [":/", *(f":(top,exclude,icase)*.{ending}" for ending in MEDIA.split())]

# What tells the commit, the file and the start of the changed lines. Lines of a file always start
# with a space, a plus or a minus, so nothing in a file can look like the first two or the last.
MARK = re.compile(
    rb"\n(?:\x00(?P<commit>[0-9a-f]+) (?P<time>\d+) (?P<date>\S*)|(?P<diff>diff )"
    rb"|(?:---|\+\+\+) (?P<file>.+)|(?P<lines>@@+))"
)


MAC_TOOLS = (
    "/Library/Developer/CommandLineTools",
    "/Applications/Xcode.app",
    "/var/db/xcode_select_link",
)


def _git() -> str | None:
    """The program from the search path, never one that lies in the current folder."""
    name = "git.exe" if os.name == "nt" else "git"
    folders = os.environ.get("PATH", "").split(os.pathsep)
    if os.name != "nt":
        folders += ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"]  # an app starts without PATH
    for folder in folders:
        path = os.path.join(folder, name)
        if not os.path.isabs(folder) or not os.path.isfile(path) or not os.access(path, os.X_OK):
            continue
        # Without its developer tools, macOS has a stand-in that asks to install them.
        stand_in = sys.platform == "darwin" and path == "/usr/bin/git"
        if not stand_in or any(map(os.path.exists, MAC_TOOLS)):
            return path
    return None


def _command(git: str, root: Path) -> list[str]:
    settings = [part for name, value in SAFE.items() for part in ("-c", f"{name}={value}")]
    start = [git, "--no-pager", "--no-optional-locks", "--no-replace-objects", "-C", str(root)]
    return [*start, *settings, "log", *OPTIONS, "--", *WITHOUT_MEDIA]


def _environment(root: Path) -> dict[str, str]:
    kept = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    return kept | {
        "GIT_ALLOW_PROTOCOL": "",  # nothing is fetched, also not by Git before 2.45
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CEILING_DIRECTORIES": str(root.parent),
    }


def _file_name(text: bytes) -> str | None:
    text = text.rstrip(b"\t\r")
    if text[:1] == b'"':  # quoted like a string in C
        text = text[1:-1].decode("unicode_escape").encode("latin-1", "replace")
    return None if text == b"/dev/null" else text[2:].decode("utf-8", "replace")


def _read_log(stream: BinaryIO, values: Values) -> dict[tuple[int, str], dict[str, Any]]:
    """Where each key was added or taken out, from the output of ``git log``."""
    found: dict[tuple[int, str], dict[str, Any]] = {}
    commit, file, head, columns = (0, "", ""), "", False, 1
    data, more = b"\n", True
    while more:
        chunk = stream.read(CHUNK)
        more, data = bool(chunk), data + chunk
        end = data.rfind(b"\n") if more else len(data)
        if not end:  # one line without an end so far
            if len(data) < LONG_LINE:
                continue
            end = len(data) - values.longest
        hits = sorted(hit for hit in values.find(data) if hit[0] < end)
        marks = MARK.finditer(data, 0, end)
        mark = next(marks, None)
        for at, value in [*hits, (end, b"")]:
            while mark and mark.start() < at:
                if mark["commit"]:
                    commit = int(mark["time"]), mark["commit"].decode(), mark["date"].decode()
                elif mark["diff"]:
                    head, file = True, ""
                elif mark["lines"]:
                    head, columns = False, len(mark["lines"]) - 1
                elif head:
                    file = _file_name(mark["file"]) or file
                mark = next(marks, None)
            line = data.rfind(b"\n", 0, at) + 1
            gone = b"-" in data[line : line + columns]
            for key in values.keys[value] if value else ():
                _note(found, (key, file), commit, gone)
        # A line that is too long goes on with its first characters, which say what it is.
        data = (b"" if data[end : end + 1] == b"\n" else data[: columns + 1]) + data[end:]
    return found


def _note(found: dict, place: tuple[int, str], commit: tuple[int, str, str], gone: bool) -> None:
    row = found.setdefault(place, {"oldest": commit, "newest": commit, "removed": True})
    if commit[0] > row["newest"][0]:
        row |= {"newest": commit, "removed": True}
    if commit[0] <= row["oldest"][0]:  # Git tells the newest first
        row["oldest"] = commit
    if commit == row["newest"] and not gone:
        row["removed"] = False


def history(library: Library, identifier: int, seconds: float = GIT_SECONDS) -> dict[str, Any]:
    """Which saved keys are in the commits of a project, also in those of long ago."""
    root = Path(library.project(identifier)["path"])
    if not (root / ".git/HEAD").exists() and not (root / ".git").is_file():
        raise LibraryError("This project has no Git history on this computer.")
    git = _git()
    if git is None:
        raise LibraryError("Git is not installed, so old commits cannot be searched.")
    with _alone():
        values, left_out = saved_values(library)
        result = {"complete": True, "keys": values.count, "left_out": left_out, "found": []}
        if not values.count:
            return result
        found, status = _run(git, root, values, seconds)
    if status and not found and status != LATE:
        raise LibraryError("Git could not read the history of this project.")
    result["complete"] = not status
    for (key, file), row in sorted(found.items(), key=lambda item: -item[1]["newest"][0]):
        moments = {n: {"commit": row[n][1], "date": row[n][2]} for n in ("newest", "oldest")}
        result["found"].append({"key": key, "file": file, "removed": row["removed"]} | moments)
    return result


LATE = "late"


def _run(git: str, root: Path, values: Values, seconds: float) -> tuple[dict, int | str]:
    """What was found, and how Git ended: 0 when it told everything."""
    process = subprocess.Popen(
        _command(git, root),
        env=_environment(root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    late = threading.Event()
    timer = threading.Timer(seconds, lambda: (late.set(), process.kill()))
    timer.daemon = True
    timer.start()
    try:
        with process.stdout as stream:  # once it is closed, Git ends by itself
            found = _read_log(stream, values)
    finally:
        status = process.wait()
        timer.cancel()
    return found, LATE if late.is_set() else status
