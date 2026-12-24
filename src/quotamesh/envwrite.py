"""Change single lines of a settings file, and put them back exactly.

Everything outside the edited lines keeps its bytes: comments, quotes, order and line endings.
Files are replaced in one step, so a crash leaves either the old or the new one.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path

from quotamesh.envfile import EnvFileError, contents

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


def undo(lines: list[str], edits: list[Edit]) -> tuple[list[str], int]:
    """Put the old lines back wherever the new ones still are. Returns (lines, not found).

    Lines are found by content, so changes made elsewhere in the file since then survive.
    """
    result, missed = list(lines), 0
    for edit in sorted(edits, key=lambda e: (e.line, e.old is not None)):
        wanted = edit.new.lstrip(BOM).rstrip("\r\n")
        places = [i for i, line in enumerate(result) if line.lstrip(BOM).rstrip("\r\n") == wanted]
        if not places:
            missed += 1
            continue
        index = min(places, key=lambda i: abs(i - (edit.line - 1)))
        mark = BOM if result[index].startswith(BOM) else ""
        if edit.old is None:
            del result[index]
            if mark and result:
                result[0] = mark + result[0]
        else:
            result[index] = mark + edit.old.lstrip(BOM).rstrip("\r\n") + ending(result[index])
    return result, missed
