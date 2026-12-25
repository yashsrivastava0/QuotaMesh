"""Keeps the library current while QuotaMesh runs.

Known files are compared by modification time every few seconds, which costs one ``stat`` each.
Whole folders are walked less often, to notice new projects. Keys are checked when their time
comes: see :mod:`quotamesh.check` for how often that is.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime

from starlette.concurrency import run_in_threadpool

from quotamesh.check import run_all

FILES_EVERY = 10
FOLDERS_EVERY = 600
CHECKS_EVERY = 5
DEVICES_EVERY = 10
NEWS_EVERY = 10
UNSEEN = object()
logger = logging.getLogger("quotamesh")


def scan(app, identifiers: list[int] | None = None, *, everything: bool = False) -> dict[str, int]:
    """Scan the given folders, or all of them, publishing progress for the dashboard."""
    library, feed = app.state.library, app.state.activity
    totals = {"files": 0, "keys": 0, "new": 0, "unread": 0, "ms": 0}
    with library.scan_lock:
        folders = [f for f in library.folders() if identifiers is None or f["id"] in identifiers]
        try:
            for folder in folders:
                app.state.scan = {"folder": folder["path"], "files": 0, "keys": 0}
                feed.changed()

                def progress(files: int, keys: int, path=folder["path"]) -> None:
                    app.state.scan = {"folder": path, "files": files, "keys": keys}

                found = library.scan_folder(folder["id"], progress, everything=everything)
                for name, value in found.items():
                    totals[name] += value
            if identifiers is None and not app.state.demo_folder:
                for name, value in library.scan_tools().items():
                    totals[name] += value
        finally:
            app.state.scan = None
            feed.changed()
    return totals


def fingerprint(path: str) -> tuple[int, int] | None:
    try:
        info = os.stat(path)
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size


def nanoseconds(moment: str) -> int:
    return int(datetime.fromisoformat(moment).timestamp() * 1e9)


class FileWatch:
    """Remembers what each known file looked like and re-reads the ones that changed."""

    def __init__(self, library):
        self.library = library
        self.seen: dict[str, tuple[int, int] | None] = {}
        self.near: dict[str, tuple[int, int] | None] = {}  # see Library.beside

    def check(self) -> int:
        return self.check_known() + self.check_beside()

    def check_beside(self) -> int:
        changed, looked = 0, {}
        for path, project in self.library.beside().items():
            looked[path] = fingerprint(path)
            if self.near.get(path, looked[path]) != looked[path]:
                changed += 1
                self.read(self.library.look_beside, path, project)
        self.near = looked
        return changed

    def read(self, how, *what) -> None:
        try:
            with self.library.scan_lock:
                how(*what)
        except Exception as exc:  # noqa: BLE001 - the other files are looked at anyway
            logger.warning("File check failed: %s", type(exc).__name__)

    def check_known(self) -> int:
        changed = 0
        known = self.library.watched()
        for path, read in known.items():
            current, before = fingerprint(path), self.seen.get(path, UNSEEN)
            if before is UNSEEN and current:
                # It may have changed since it was read, for instance during a long first scan.
                before = current if current[0] <= nanoseconds(read) else None
            self.seen[path] = current
            if before == current:
                continue
            changed += 1
            self.read(self.library.scan_file, path)
        for path in set(self.seen) - set(known):
            del self.seen[path]
        return changed


async def check_due(app) -> int:
    library = app.state.library
    if not await run_in_threadpool(library.checks_on):
        return 0
    due = await run_in_threadpool(library.due_checks)
    await run_all(app, due)
    return len(due)


async def watch_checks(app) -> None:
    while True:
        try:
            await check_due(app)
        except Exception as exc:  # noqa: BLE001 - one bad round must not end the checks
            logger.warning("Key check failed: %s", type(exc).__name__)
        await asyncio.sleep(CHECKS_EVERY)


async def watch_folders(app) -> None:
    """Background loop. One failure is logged by type and never stops the next round."""
    watch = FileWatch(app.state.library)
    scanned = None
    while True:
        try:
            if scanned is None or time.monotonic() - scanned > FOLDERS_EVERY:
                await run_in_threadpool(scan, app)
                scanned = time.monotonic()
            if await run_in_threadpool(watch.check):
                app.state.activity.changed()
        except Exception as exc:  # noqa: BLE001 - one bad round must not end the watcher
            logger.warning("Folder check failed: %s", type(exc).__name__)
        await asyncio.sleep(FILES_EVERY)


async def watch_devices(app) -> None:
    """Exchange with the person's other devices, when a shared folder is set."""
    while True:
        try:
            if await run_in_threadpool(app.state.sync.run):
                app.state.activity.changed()
        except Exception as exc:  # noqa: BLE001 - one bad round must not end the exchange
            logger.warning("Device sync failed: %s", type(exc).__name__)
        await asyncio.sleep(DEVICES_EVERY)


async def watch_news(app) -> None:
    """Notice end dates, and let the desktop app say when a key needs its owner."""
    library, last = app.state.library, None
    while True:
        try:
            await run_in_threadpool(library.note_endings)
            last, text = await run_in_threadpool(library.news, last)
            shell = app.state.desktop
            if text and shell and library.store.setting("notify", "1") == "1":
                await run_in_threadpool(shell.notify, text)
        except Exception as exc:  # noqa: BLE001 - one bad round must not end the news
            logger.warning("Notification failed: %s", type(exc).__name__)
        await asyncio.sleep(NEWS_EVERY)


async def run(app) -> None:
    await asyncio.gather(watch_folders(app), watch_checks(app), watch_devices(app), watch_news(app))
