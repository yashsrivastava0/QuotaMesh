"""One QuotaMesh for Windows at a time.

A second start only shows the window of the first, and the installer asks it to quit. Double-clicking
a share file is such a start too: its path is left in the data folder first, where the QuotaMesh that
runs, or is about to, picks it up. This part loads nothing else, so all answers are quick.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

from quotamesh.config import data_directory

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateEventW.argtypes = [
    ctypes.c_void_p,
    wintypes.BOOL,
    wintypes.BOOL,
    wintypes.LPCWSTR,
]
kernel32.CreateEventW.restype = wintypes.HANDLE
kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenEventW.restype = wintypes.HANDLE
kernel32.SetEvent.argtypes = kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.WaitForMultipleObjects.argtypes = [
    wintypes.DWORD,
    ctypes.POINTER(wintypes.HANDLE),
    wintypes.BOOL,
    wintypes.DWORD,
]

SHOW, QUIT = "Local\\QuotaMesh.show", "Local\\QuotaMesh.quit"
ALREADY_EXISTS, MAY_SIGNAL, FOREVER = 183, 2, 0xFFFFFFFF


def signal(name: str) -> bool:
    """Ask the QuotaMesh that is already running for something. False when there is none."""
    handle = kernel32.OpenEventW(MAY_SIGNAL, False, name)
    if not handle:
        return False
    kernel32.SetEvent(handle)
    kernel32.CloseHandle(handle)
    return True


def listen(show: Callable[[], None], leave: Callable[[], None]) -> bool:
    """Answer later starts and the installer. False when another QuotaMesh does so already."""
    handles = (wintypes.HANDLE * 2)()
    for position, name in enumerate((SHOW, QUIT)):
        ctypes.set_last_error(0)
        handles[position] = kernel32.CreateEventW(None, False, False, name)
        if ctypes.get_last_error() == ALREADY_EXISTS:
            return False

    def wait() -> None:
        while True:
            (show, leave)[kernel32.WaitForMultipleObjects(2, handles, False, FOREVER)]()

    threading.Thread(target=wait, daemon=True).start()
    return True


def hand_over(path: str) -> None:
    """Leave the path of a share file for the QuotaMesh that shows the window."""
    folder = data_directory()
    draft = folder / f"open-{os.getpid()}.new"  # A file per start, so that two never collide.
    try:
        folder.mkdir(parents=True, exist_ok=True)
        draft.write_text(os.path.abspath(path), encoding="utf-8")
        draft.replace(draft.with_suffix(".path"))  # Never seen half written.
    except (OSError, ValueError):
        pass  # The window opens without it.


def handed_over(folder: Path) -> str | None:
    """The path left by the latest start, once."""
    latest = None
    try:
        for note in sorted(folder.glob("open-*.path"), key=lambda note: note.stat().st_mtime):
            latest = note.read_text(encoding="utf-8")
            note.unlink()
    except (OSError, ValueError):
        pass
    return latest


def quit_running(seconds: float = 20) -> bool:
    """Stop the running QuotaMesh and wait until it is gone. The installer uses this."""
    if not signal(QUIT):
        return True
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        handle = kernel32.OpenEventW(MAY_SIGNAL, False, QUIT)
        if not handle:
            return True
        kernel32.CloseHandle(handle)
        time.sleep(0.1)
    return False


def main(arguments: list[str] | None = None) -> None:
    """Open the app, or a share file in it.

    ``--background``: without a window. ``--quit``: stop the running one.
    """
    arguments = sys.argv[1:] if arguments is None else arguments
    if "--quit" in arguments:
        sys.exit(0 if quit_running() else 1)
    background = "--background" in arguments
    for path in arguments:
        if not path.startswith("-"):
            hand_over(path)
    if not background:
        ctypes.WinDLL("user32").AllowSetForegroundWindow(-1)  # Let it come to the front.
        if signal(SHOW):
            return
    if sys.stdout is None or sys.stderr is None:
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    from quotamesh.windows import run

    run(background)
    os._exit(0)  # Everything is saved. .NET would take seconds to unload.
