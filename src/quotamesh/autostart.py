"""Start QuotaMesh when the user signs in. Off until switched on in Settings.

Windows uses this user's Run entry, for the app and the command-line version alike. The Mac app
uses a launch agent in this user's Library. The command-line version on macOS and Linux has no
switch.
"""

from __future__ import annotations

import contextlib
import os
import plistlib
import sys
from pathlib import Path

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "QuotaMesh"
BUNDLE_ID = "io.github.yashsrivastava0.quotamesh"


def in_app() -> bool:
    """True inside a desktop app, not when the package runs from a terminal."""
    return bool(getattr(sys, "frozen", False))


def in_mac_app() -> bool:
    return sys.platform == "darwin" and in_app()


def supported() -> bool:
    return os.name == "nt" or in_mac_app()


def command(port: int = 8787) -> str:
    """Runs without a console window. Quoted, because paths often contain spaces."""
    if in_app():
        return f'"{Path(sys.executable).with_name("QuotaMesh.exe")}" --background'
    python = Path(sys.executable)
    quiet = python.with_name("pythonw.exe")
    program = quiet if quiet.exists() else python
    extra = "" if port == 8787 else f" --port {port}"
    return f'"{program}" -m quotamesh start --no-browser{extra}'


def agent_file() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{BUNDLE_ID}.plist"


def _switch_mac(on: bool) -> None:
    path = agent_file()
    if not on:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    # Opened by its identifier, so it still starts after the app was moved or updated.
    opener = ["/usr/bin/open", "-g", "-b", BUNDLE_ID, "--args", "--background"]
    path.write_bytes(
        plistlib.dumps({"Label": BUNDLE_ID, "ProgramArguments": opener, "RunAtLoad": True})
    )


def enabled() -> bool:
    if not supported():
        return False
    if in_mac_app():
        return agent_file().exists()
    import winreg

    with contextlib.suppress(OSError), winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        return bool(winreg.QueryValueEx(key, NAME)[0])
    return False


def switch(on: bool, port: int = 8787) -> None:
    """Add or remove this user's own start-up entry. Raises OSError when the system refuses."""
    if in_mac_app():
        _switch_mac(on)
        return
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        if on:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, command(port))
        else:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(key, NAME)
