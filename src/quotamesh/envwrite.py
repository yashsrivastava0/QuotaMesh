"""Change single lines of a settings file, and put them back exactly.

Everything outside the edited lines keeps its bytes: comments, quotes, order and line endings.
Files are replaced in one step, so a crash leaves either the old or the new one.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from quotamesh.envfile import EnvFileError, assignments, contents

BOM = "\ufeff"


@dataclass(frozen=True)
class Edit:
    """Line ``line`` (from 1) becomes ``new``; without ``old``, ``new`` is inserted before it."""

    line: int
    old: str | None
    new: str


def ending(line: str) -> str:
    return line[len(line.rstrip("\r\n")) :]


def read(path: Path) -> list[str]:
    """Lines with their endings; the first one keeps a byte order mark."""
    if path.is_symlink():  # writing would put a file of its own in its place
        raise EnvFileError(f"{path.name} is a link to a file in another place.")
    try:
        return contents(path).decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        raise EnvFileError(
            f"{path.name} is not saved as UTF-8, so QuotaMesh does not change it. "
            "Save it as UTF-8 in your editor first."
        ) from None
    except EnvFileError as exc:
        raise EnvFileError(f"{path.name}: {exc}.") from None
    except OSError:
        raise EnvFileError(f"{path.name} could not be read") from None


def write(path: Path, lines: list[str]) -> None:
    # The name is one the scanner ignores, should a crash leave the file behind.
    temporary = path.with_name(f".quotamesh-{secrets.token_hex(6)}.tmp")
    try:
        descriptor = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600
        )
        with os.fdopen(descriptor, "wb") as stream:
            stream.write("".join(lines).encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        shutil.copymode(path, temporary)
        os.replace(temporary, path)
    except OSError:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise EnvFileError(
            f"{path.name} could not be changed. Close it in other programs and try again."
        ) from None


def apply(lines: list[str], edits: list[Edit]) -> list[str]:
    """The edited copy. Raises when a line is not what the edit expects."""
    result = list(lines)
    # From the bottom up, so earlier positions stay valid; an insert goes above its own line.
    for edit in sorted(edits, key=lambda e: (e.line, e.old is not None), reverse=True):
        index = edit.line - 1
        if edit.old is None:
            if index == 0 and result and result[0].startswith(BOM):
                result[0] = result[0][1:]
                result.insert(0, BOM + edit.new)
            else:
                result.insert(index, edit.new)
        elif index < len(result) and result[index] == edit.old:
            result[index] = edit.new
        else:
            raise EnvFileError("The file changed in the meantime. Look at it again.")
    return result


def pair(line: str) -> tuple[str, str]:
    """The variable and the value of one line, also of one that is a comment."""
    found = (i for i in assignments(line.lstrip(BOM)) if i.value is not None)
    return next(((item.name, item.value.reveal()) for item in found), ("", ""))


def names(edits: list[Edit]) -> set[str]:
    return {pair(edit.new)[0] for edit in edits}


def undo(
    lines: list[str], edits: list[Edit], others: Collection[str] = ()
) -> tuple[list[str], list[Edit]]:
    """Put the old lines back wherever the new ones still are. Returns (lines, edits not undone).

    A line is found by its content, otherwise by its variable and value, and at last by the value
    when only one line has it, so what else was changed since then survives. ``others`` are
    variables with the same value that these edits are not about.
    """
    result, missed = list(lines), []
    taken = {*others, *names(edits)}
    for edit in sorted(edits, key=lambda e: (e.line, e.old is not None)):
        wanted, (name, value) = edit.new.lstrip(BOM).rstrip("\r\n"), pair(edit.new)
        places = [i for i, line in enumerate(result) if line.lstrip(BOM).rstrip("\r\n") == wanted]
        same = bool(places)
        if not places:
            pairs = [pair(line) if value in line else ("", "") for line in result]
            places = [i for i, found in enumerate(pairs) if found == (name, value)]
            alone = [i for i, found in enumerate(pairs) if found[1] == value]
            alone = [i for i in alone if pairs[i][0] not in taken]
            places = places or (alone if len(alone) == 1 else [])
        if not places:
            missed.append(edit)
            continue
        index = min(places, key=lambda i: abs(i - (edit.line - 1)))
        line = result[index]
        mark = BOM if line.startswith(BOM) else ""
        if edit.old is None:
            del result[index]
            if mark and result:
                result[0] = mark + result[0]
            continue
        whole = mark + edit.old.lstrip(BOM).rstrip("\r\n") + ending(line)
        if not same:
            before, sign, rest = line.partition("=")
            old = pair(edit.old)[1]
            line = before + sign + rest.replace(value, old, 1)
        result[index] = whole if same or pair(line)[1] != old else line
    return result, missed


def holds(lines: list[str], edit: Edit, others: Collection[str] = ()) -> bool:
    """Whether a line still has the new value of this edit."""
    value = pair(edit.new)[1]
    return any(value in line and pair(line)[0] not in others for line in lines)
