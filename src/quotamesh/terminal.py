"""How the commands write to a terminal: colour when there is one, plain lines when piped.

Text that came from a file or a person (labels, owners, paths) is written as plain text, never
as rich markup, and without control characters.
"""

from __future__ import annotations

import getpass
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress

from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn
from rich.table import Table
from rich.text import Text

Cell = str | tuple[str, str]  # text, or text with a style


def prepare_output() -> None:
    """A console that cannot show a character prints "?" instead of failing (Windows, cp1252)."""
    for stream in (sys.stdout, sys.stderr):
        if not (getattr(stream, "encoding", None) or "").lower().startswith("utf"):
            with suppress(AttributeError, OSError, ValueError):
                stream.reconfigure(errors="replace")


def printable(value: object) -> str:
    return "".join(ch if ch.isprintable() else " " for ch in str(value))


def _text(cell: Cell) -> Text:
    value, style = cell if isinstance(cell, tuple) else (cell, "")
    return Text(printable(value), style=style)


def say(*parts: Cell) -> None:
    """One line, never wrapped. Several parts are joined, each with its own style."""
    Console().print(Text.assemble(*map(_text, parts)), soft_wrap=True)


def table(columns: Sequence[str], rows: Sequence[Sequence[Cell]]) -> None:
    """A drawn table in a terminal; when piped, aligned columns with one row per line."""
    console = Console()
    if console.is_terminal:
        grid = Table()
        for column in columns:
            grid.add_column(column)
        for row in rows:
            grid.add_row(*map(_text, row))
        console.print(grid)
        return
    plain = [list(columns)] + [[_text(cell).plain for cell in row] for row in rows]
    widths = [max(len(row[index]) for row in plain) for index in range(len(columns))]
    for row in plain:
        print(
            "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        )


def _spinner(console: Console) -> str:
    return "dots" if console.encoding.startswith("utf") else "line"


@contextmanager
def spinner(message: str) -> Iterator:
    """Yields ``update(message)``. Nothing is drawn when the output is not a terminal."""
    console = Console()
    if not console.is_terminal:
        yield lambda message: None
        return
    with console.status(_text(message), spinner=_spinner(console)) as status:
        yield lambda message: status.update(_text(message))


@contextmanager
def progress(message: str, total: int) -> Iterator:
    """Yields ``advance()``. Nothing is drawn when the output is not a terminal."""
    console = Console()
    if not console.is_terminal:
        yield lambda: None
        return
    columns = (
        SpinnerColumn(_spinner(console)),
        TextColumn("{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
    )
    with Progress(*columns, console=console, transient=True) as bar:
        task = bar.add_task(message, total=total)
        yield lambda: bar.advance(task)


def read_hidden(limit: int) -> bytes:
    """Read typed or pasted lines without showing them, up to an empty line.

    A pasted file may hold empty lines of its own, so an empty line only ends the input when
    nothing more is waiting. Whatever is left over would otherwise reach the shell.
    """
    try:
        import termios
    except ImportError:
        return _read_hidden_windows(limit)
    import select

    descriptor = sys.stdin.fileno()
    before, hidden = termios.tcgetattr(descriptor), termios.tcgetattr(descriptor)
    hidden[3] &= ~termios.ECHO
    content = b""
    try:
        termios.tcsetattr(descriptor, termios.TCSADRAIN, hidden)
        while len(content) <= limit:
            line = os.read(descriptor, 8192)
            content += line
            if not line or not line.strip() and not select.select([descriptor], [], [], 0.2)[0]:
                break
    finally:
        termios.tcflush(descriptor, termios.TCIFLUSH)
        termios.tcsetattr(descriptor, termios.TCSADRAIN, before)
    return content


def _read_hidden_windows(limit: int) -> bytes:
    import msvcrt

    lines, size = [], 0
    while size <= limit:
        line = getpass.getpass("")
        lines.append(line)
        size += len(line) + 1
        if not line.strip() and not msvcrt.kbhit():
            break
    return "\n".join(lines).encode("utf-8", "replace")
