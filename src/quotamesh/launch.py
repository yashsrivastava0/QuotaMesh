"""Start a program with the values of a project's kept ``.env`` files, for ``quotamesh run``."""

from __future__ import annotations

import json
import os
import posixpath
import shutil
import signal
import subprocess
from pathlib import Path

from quotamesh.envfile import loaded
from quotamesh.store import Store

# What programs read while developing. Later files win.
FILES = (".env", ".env.development", ".env.local", ".env.development.local")

UNKNOWN = "QuotaMesh does not know this project yet. Run `quotamesh scan <folder>` first."


class LaunchError(Exception):
    def __init__(self, text: str, code: int = 1):
        super().__init__(text)
        self.code = code


def _project(conn, folder: Path) -> dict:
    """The nearest known project around a folder. The home folder is none: it holds the tools."""
    around = {folder, *folder.parents} - {Path.home(), Path.home().resolve()}
    rows = conn.execute(
        "SELECT id,name,path FROM project_profiles WHERE path IS NOT NULL AND deleted_at IS NULL"
    )
    known = [dict(row) for row in rows if Path(row["path"]) in around]
    if not known:
        raise LaunchError(UNKNOWN)
    return max(known, key=lambda row: len(row["path"]))


def values(store: Store, folder: Path, file: str | None = None) -> dict[str, str]:
    """What the project's files set, from the folder itself or the nearest one above it."""
    with store.connection() as conn:
        project = _project(conn, folder)
        kept = {
            row["file"]: row
            for row in conn.execute(
                "SELECT file,content,digest FROM env_files "
                "WHERE project_id=? AND device_id IS NULL AND current=1 ORDER BY file",
                (project["id"],),
            )
        }
        connections = conn.execute(
            "SELECT file,edits FROM connections WHERE project_id=? ORDER BY id", (project["id"],)
        ).fetchall()
    root = Path(project["path"])
    place, names = (
        folder.relative_to(root).as_posix(),
        (file.replace("\\", "/"),) if file else FILES,
    )
    while True:
        paths = [posixpath.normpath(posixpath.join(place, name)) for name in names]
        chosen = [path for path in paths if path in kept]
        if chosen or place in {"", "."}:
            break
        place = posixpath.dirname(place)
    if not kept:
        raise LaunchError(f"QuotaMesh has no copy of a .env file of {project['name']}.")
    if not chosen:
        raise LaunchError(
            f"QuotaMesh has no copy of {file or 'a .env file for this folder'}. "
            f"It has {', '.join(kept)}. Choose with --folder or --file."
        )
    result = {}
    for path in chosen:
        row = kept[path]
        found = loaded(store.vault.open(row["content"], f"envfile:{row['digest']}"))
        for connection in connections:
            if Path(connection["file"]) == root / path:
                sealed = store.vault.open(connection["edits"], f"connection:{project['id']}")
                found |= _connected(found, json.loads(sealed))
        result |= found
    return result


def _connected(found: dict[str, str], edits: list[dict]) -> dict[str, str]:
    """The copy has the real key, but calls of a connected project go through QuotaMesh."""
    before = loaded("\n".join(edit["old"] for edit in edits if edit["old"]))
    after = loaded("\n".join(edit["new"] for edit in edits))
    return after if before.items() <= found.items() else {}


def environment(found: dict[str, str], override: bool = False) -> dict[str, str]:
    """This shell's variables and the project's. The shell wins, as with dotenv."""
    if os.name == "nt":
        found = {name.upper(): value for name, value in found.items()}
    return os.environ | found if override else found | os.environ


def start(command: list[str], env: dict[str, str]) -> int:
    """Become the program. Only on Windows does this return, with the program's exit code."""
    try:
        if os.name == "nt":
            return wait_for(command, env)
        for name in ("SIGPIPE", "SIGXFSZ"):  # Python ignores them, and the program would too
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), signal.SIG_DFL)
        os.execvpe(command[0], command, env)
    except (FileNotFoundError, NotADirectoryError):
        raise LaunchError(f"{command[0]} was not found.", 127) from None
    except (OSError, ValueError):
        raise LaunchError(f"{command[0]} could not be started.", 126) from None


def wait_for(command: list[str], env: dict[str, str]) -> int:
    """Windows cannot replace a process. Ctrl+C reaches the program without help."""
    program = shutil.which(command[0], path=env.get("PATH"))  # npm is npm.cmd
    if program is None:
        raise FileNotFoundError
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    code = subprocess.run([program, *command[1:]], env=env, check=False).returncode
    return code - 2**32 if code >= 2**31 else code
