"""Start QuotaMesh when the user signs in to Windows. Off until switched on in Settings."""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "QuotaMesh"


def supported() -> bool:
    return os.name == "nt"


def command(port: int = 8787) -> str:
    """Runs without a console window. Quoted, because paths often contain spaces."""
    python = Path(sys.executable)
    quiet = python.with_name("pythonw.exe")
    program = quiet if quiet.exists() else python
    extra = "" if port == 8787 else f" --port {port}"
    return f'"{program}" -m quotamesh start --no-browser{extra}'


def enabled() -> bool:
    if not supported():
        return False
    import winreg

    with contextlib.suppress(OSError), winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        return bool(winreg.QueryValueEx(key, NAME)[0])
    return False


def switch(on: bool, port: int = 8787) -> None:
    """Add or remove this user's own start-up entry. Raises OSError when Windows refuses."""
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        if on:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, command(port))
        else:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(key, NAME)
