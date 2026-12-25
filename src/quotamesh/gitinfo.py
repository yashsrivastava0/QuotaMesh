"""What a project's own ``.git`` folder says: its address, its author and its tracked files.

Only ``config`` and ``index`` are read. Git itself is never started.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

MAX_INDEX = 64 * 1024 * 1024


@dataclass(frozen=True)
class Repository:
    remote: str | None = None
    email: str | None = None
    tracked: frozenset[str] = frozenset()


def read(root: Path) -> Repository:
    return Repository(remote(root), email(root), tracked(root))


def _folder(root: Path) -> Path | None:
    """The repository's data. Worktrees and submodules have a file that points to it."""
    git = root / ".git"
    try:
        if git.is_dir():
            return git
        found = re.match(r"gitdir:\s*(.+)", git.read_text(encoding="utf-8")[:2000])
        return (root / found[1].strip()).resolve() if found else None
    except (OSError, UnicodeDecodeError):
        return None


def exclude(root: Path) -> Path | None:
    """The repository's own list of files to ignore, which all of its worktrees share."""
    folder = _folder(root)
    if folder and (folder / "commondir").is_file():
        folder = folder.parent.parent
    return folder and folder / "info" / "exclude"


def _setting(root: Path, section: str, name: str) -> str | None:
    folder = _folder(root)
    if folder is None:
        return None
    for place in (folder / "config", folder.parent.parent / "config"):  # a worktree shares one
        try:
            text = place.read_text(encoding="utf-8", errors="replace")[:100_000]
        except OSError:
            continue
        part = re.search(rf"^\[{section}\]([^\[]*)", text, re.MULTILINE)
        found = part and re.search(rf"^\s*{name}\s*=\s*(.+?)\s*$", part[1], re.MULTILINE)
        if found:
            return found[1].strip('"')
    return None


def remote(root: Path) -> str | None:
    """``github.com/acme/shop``: the same for HTTPS and SSH, and without a token inside."""
    address = _setting(root, 'remote "origin"', "url") or ""
    found = re.fullmatch(
        r"(?:\w+://)?(?:[^@/\s]+@)?([\w-]+(?:\.[\w-]+)+)(?::\d+(?=/))?[:/]+([^\s?#]+?)(?:\.git)?/?",
        address,
    )
    if not found:
        return None
    # "github.com-work" is a name from ~/.ssh/config that tells two accounts apart.
    host = re.sub(r"^(github\.com|gitlab\.com|bitbucket\.org)-[\w-]+$", r"\1", found[1].lower())
    return f"{host}/{found[2]}".lower()[:300]


def email(root: Path) -> str | None:
    found = _setting(root, "user", "email")
    return found if found and re.fullmatch(r"[^@\s]+@[^@\s]+", found) else None


def _number(data: bytes, at: int) -> tuple[int, int]:
    """A number of one or more bytes, and where the next part starts."""
    value, more = data[at] & 127, data[at] & 128
    while more:
        at += 1
        value, more = (value + 1) << 7 | data[at] & 127, data[at] & 128
    return value, at + 1


def tracked(root: Path) -> frozenset[str]:
    """Paths in the index, with ``/``. Everybody who has the repository can read these files.

    https://git-scm.com/docs/index-format
    """
    folder = _folder(root)
    try:
        path = folder / "index" if folder else None
        if path is None or path.stat().st_size > MAX_INDEX:
            return frozenset()
        data = path.read_bytes()
    except OSError:
        return frozenset()
    version, count = int.from_bytes(data[4:8], "big"), int.from_bytes(data[8:12], "big")
    if data[:4] != b"DIRC" or version not in {2, 3, 4}:
        return frozenset()
    names, at, previous = set(), 12, b""
    for _ in range(count):
        if at + 64 > len(data):
            break
        flags = int.from_bytes(data[at + 60 : at + 62], "big")
        start = at + 62 + (2 if version > 2 and flags & 0x4000 else 0)
        if version == 4:  # each name continues the previous one
            strip, start = _number(data, start)
            end = data.find(b"\0", start)
            name = previous[: len(previous) - strip] + data[start:end]
            at = end + 1
        else:
            end = data.find(b"\0", start)
            name = data[start:end]
            at += (end - at + 8) // 8 * 8  # padded to eight bytes, with at least one zero
        if end < 0:
            break
        names.add(name.decode("utf-8", "replace"))
        previous = name
    return frozenset(names)
