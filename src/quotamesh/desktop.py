"""Runs QuotaMesh inside a desktop app: no terminal, no browser, one window.

This part knows nothing about a particular system. The app supplies a :class:`Shell` with its
native file dialogs and clipboard; ``routes/desktop.py`` lets the app's own window use it.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Protocol

import uvicorn

from quotamesh.app import create_app
from quotamesh.cli import port_available
from quotamesh.config import data_directory
from quotamesh.lifecycle import process_lock
from quotamesh.security import mint_bootstrap_token
from quotamesh.vault import VaultError

PORT = 8787  # Connected projects have this address in their files, so the app never picks another.
START_SECONDS = 30
STOP_SECONDS = 2  # How long calls that are still running may take when the app quits.
logger = logging.getLogger("quotamesh")


class DesktopError(RuntimeError):
    """QuotaMesh cannot start. The message is written for the person using the app."""


class VaultLocked(DesktopError):
    """The saved keys cannot be opened without a recovery file."""


class Shell(Protocol):
    """What a desktop app offers its own window. Called from worker threads."""

    def choose_folder(self) -> str | None: ...

    def choose_save_file(self, name: str) -> Path | None: ...

    def copy(self, text: str) -> None: ...


class Service:
    """The local server, on a thread of its own because the window needs the main one."""

    def __init__(self, shell: Shell, port: int = PORT, data_dir: Path | None = None):
        self.shell, self.port = shell, port
        self.data_dir = data_dir or data_directory()
        self.app = self._server = self._thread = None

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        try:
            with process_lock(self.data_dir):
                pass
        except RuntimeError:
            raise DesktopError(
                "QuotaMesh is already running, perhaps in a terminal. Stop it there, "
                "then open this app again."
            ) from None
        except OSError:
            raise DesktopError(f"QuotaMesh cannot write to its folder {self.data_dir}.") from None
        if not port_available(self.port):
            raise DesktopError(
                f"Another program is using port {self.port}, which your connected projects need. "
                "Quit that program, then open QuotaMesh again."
            )
        try:
            app = create_app(self.data_dir, background=True)
        except VaultError as exc:
            logger.warning("Vault not opened: %s", type(exc).__name__)
            raise VaultLocked(
                "The key that unlocks your saved secrets could not be read. If your computer "
                "asked for permission, open QuotaMesh again and choose Always Allow. "
                "Otherwise restore your recovery file."
            ) from None
        except (OSError, sqlite3.Error, RuntimeError):
            raise DesktopError(
                "QuotaMesh cannot open its saved data. It may come from a newer version."
            ) from None
        app.state.desktop = self.shell
        app.state.library.add_usual_folders()
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=self.port,
            access_log=False,
            log_config=None,
            timeout_graceful_shutdown=STOP_SECONDS,
        )
        self.app, self._server = app, uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, name="server", daemon=True)
        self._thread.start()
        deadline = time.monotonic() + START_SECONDS
        while not self._server.started:
            if not self.running or time.monotonic() > deadline:
                self.stop()
                raise DesktopError("QuotaMesh could not start. Please try again.")
            time.sleep(0.02)

    def link(self) -> str:
        """A one-time address that signs the app's window in."""
        return f"{self.origin}/bootstrap?token={mint_bootstrap_token(self.app)}"

    def stop(self) -> None:
        if self._server is None:
            return
        self._server.should_exit = True
        self._thread.join(timeout=STOP_SECONDS + 5)
        self.app = self._server = self._thread = None
