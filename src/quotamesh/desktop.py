"""Runs QuotaMesh inside a desktop app: no terminal, no browser, one window.

This part knows nothing about a particular system. ``macos.py`` and ``windows.py`` each supply a
:class:`Shell` with the native file dialogs and clipboard, which ``routes/desktop.py`` lets the
app's own window use, and a :class:`DesktopApp` with the window itself.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
from typing import Protocol

import uvicorn

from quotamesh.app import create_app
from quotamesh.cli import port_available
from quotamesh.config import data_directory
from quotamesh.lifecycle import process_lock
from quotamesh.recovery import restore
from quotamesh.security import mint_bootstrap_token
from quotamesh.vault import VaultError

PORT = 8787  # Connected projects have this address in their files, so the app never picks another.
START_SECONDS = 30
STOP_SECONDS = 2  # How long calls that are still running may take when the app quits.
OPEN_SHARE = "QM.openShare({waiting: true})"  # Asks for the passphrase of the file that waits.
logger = logging.getLogger("quotamesh")


class DesktopError(RuntimeError):
    """QuotaMesh cannot start. The message is written for the person using the app."""


class VaultLocked(DesktopError):
    """The saved keys cannot be opened without a recovery file."""


class Shell(Protocol):
    """What a desktop app offers its own window. Called from worker threads."""

    system: str  # "mac" or "windows"

    def choose_folder(self) -> str | None: ...

    def choose_save_file(self, name: str) -> Path | None: ...

    def choose_share_file(self) -> Path | None: ...

    def copy(self, text: str) -> None: ...

    def restore(self) -> None:
        """Start asking for a recovery file, and return at once: QuotaMesh stops to use it."""

    def offer_share_file(self, path: str | Path) -> bool: ...

    def take_share_file(self) -> Path | None: ...

    def saved_share(self, path: Path) -> None: ...

    def send_share(self) -> bool: ...


class ShareFiles:
    """The part of a :class:`Shell` that remembers share files, the same on both systems.

    One may wait for its passphrase, because the person double-clicked it. Another is the one
    saved last, which can be sent. Only paths are kept, and only until QuotaMesh quits.
    """

    def __init__(self):
        self._waiting: deque[Path] = deque(maxlen=1)  # Safe from the main and the worker threads.
        self._saved: Path | None = None

    def offer_share_file(self, path: str | Path) -> bool:
        """Let a file wait for its passphrase. False when it is not a share file."""
        try:
            path = Path(path).absolute()  # It comes from outside, so nothing about it is certain.
            if path.suffix.lower() != ".qms" or not path.is_file():
                return False
        except (OSError, ValueError):
            return False
        self._waiting.append(path)
        return True

    def share_waits(self) -> bool:
        return bool(self._waiting)

    def take_share_file(self) -> Path | None:
        """The file that waits, once."""
        try:
            return self._waiting.pop()
        except IndexError:
            return None

    def saved_share(self, path: Path) -> None:
        self._saved = path

    def send_share(self) -> bool:
        """Help the person send the file saved last. False when there is no such file any more."""
        return self._saved is not None and self._saved.is_file() and self.send_file(self._saved)

    def send_file(self, path: Path) -> bool:
        raise NotImplementedError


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
            asked = (
                "If your Mac asked for permission, open QuotaMesh again and choose Always Allow. "
                "Otherwise restore your recovery file."
            )
            raise VaultLocked(
                "The key that unlocks your saved secrets could not be read. "
                + (asked if self.shell.system == "mac" else "Your recovery file can replace it.")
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
        self.app.state.activity.close()
        self._thread.join(timeout=STOP_SECONDS + 5)
        self.app = self._server = self._thread = None


class DesktopApp:
    """What the Mac and the Windows app share. Windows and dialogs live on the main thread."""

    def __init__(self, shell: Shell, background: bool):
        self.background = background  # Opened at login: no window until asked for.
        self.service = Service(shell)
        self.window = None
        self.waiting: str | None = None  # A menu command chosen before the page was ready.
        self.busy = threading.Lock()  # One start, stop or restore at a time.
        self.asking = False

    # --- Supplied by the system ------------------------------------------------------------

    def later(self, work: Callable[[], object]) -> None:
        """Run ``work`` on the main thread soon."""
        raise NotImplementedError

    def tell(self, title: str, text: str) -> None:
        raise NotImplementedError

    def offer_restore(self, text: str) -> bool:
        """Say why the keys are locked. True when the person has a recovery file."""
        raise NotImplementedError

    def ask_recovery_file(self) -> tuple[Path, str] | None:
        """The chosen recovery file and its passphrase, or None when cancelled."""
        raise NotImplementedError

    def show(self) -> None:
        raise NotImplementedError

    def reload(self) -> None:
        """Sign the window in again and load the dashboard."""
        raise NotImplementedError

    def loading(self) -> bool:
        raise NotImplementedError

    def execute(self, script: str) -> None:
        raise NotImplementedError

    def leave(self) -> None:
        """Quit the app."""
        raise NotImplementedError

    # --- Shared ----------------------------------------------------------------------------

    def on_main(self, work: Callable):
        """Run ``work`` on the main thread and wait for its result. Not for that thread itself."""
        future: Future = Future()

        def run() -> None:
            try:
                future.set_result(work())
            except Exception as exc:  # noqa: BLE001 - handed to the waiting thread
                future.set_exception(exc)

        self.later(run)
        return future.result()

    def in_background(self, work: Callable[[], None]) -> None:
        def run() -> None:
            with self.busy:
                work()

        threading.Thread(target=run, daemon=True).start()

    def start(self) -> None:
        try:
            self.service.start()
        except VaultLocked as exc:
            text = str(exc)
            self.later(lambda: self.locked(text))
        except DesktopError as exc:
            text = str(exc)
            self.later(lambda: self.failed(text))
        else:
            self.later(self.started)

    def started(self) -> None:
        if self.service.shell.share_waits():
            self.waiting = OPEN_SHARE
        if self.window is not None:
            self.reload()
        if self.waiting or (self.window is None and not self.background):
            self.show()

    def failed(self, text: str) -> None:
        self.tell("QuotaMesh cannot start", text)
        self.leave()

    def locked(self, text: str) -> None:
        if not self.offer_restore(text) or not self.restore():
            self.leave()

    def restore(self) -> bool:
        """Ask for a recovery file and use it. False when the person cancelled."""
        if self.asking:
            return False
        self.asking = True
        try:
            chosen = self.ask_recovery_file()
        finally:
            self.asking = False
        if chosen is None:
            return False
        self.in_background(lambda: self.restore_from(*chosen))
        return True

    def restore_from(self, path: Path, passphrase: str) -> None:
        self.service.stop()
        try:
            result = restore(self.service.data_dir, path.read_bytes(), passphrase)
            title = "Your keys are restored"
            text = f"Added {result['added']} of {result['total']} keys from the file."
            if result["unlocked"] and not result["added"]:
                text = "QuotaMesh can open all your saved keys again."
        except VaultError as exc:
            title, text = "Nothing was restored", str(exc)
        except OSError:
            title, text = "Nothing was restored", "The file could not be read."
        self.on_main(lambda: self.tell(title, text))
        self.start()

    def ours(self, address: str) -> bool:
        """True for the dashboard's own pages. Everything else opens in the person's browser."""
        origin = self.service.origin
        return address in {"about:blank", origin} or address.startswith(origin + "/")

    def page(self, script: str) -> None:
        """Run one of our own fixed commands in the dashboard."""
        if not self.service.running:
            return
        self.show()
        if self.loading():
            self.waiting = script
        else:
            self.execute(script)

    def open_share(self, path: str | Path) -> bool:
        """A share file was double-clicked. Ask for its passphrase. False when it is not one."""
        if not self.service.shell.offer_share_file(path):
            return False
        self.page(OPEN_SHARE)  # Does nothing while QuotaMesh starts: started() asks then.
        return True

    def loaded(self) -> None:
        script, self.waiting = self.waiting, None
        if script:
            self.execute(script)
