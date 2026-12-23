"""Process and request lifecycle helpers.

The lock is held by the operating system, so a crash releases it without stale PID guesses.
"""

import asyncio
import os
from contextlib import contextmanager, suppress


@contextmanager
def process_lock(directory):
    directory.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(directory / "gateway.lock", os.O_RDWR | os.O_CREAT, 0o600)
    stream = os.fdopen(descriptor, "r+b")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt

            if not os.fstat(descriptor).st_size:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise RuntimeError(
                    "Another QuotaMesh gateway is using this data directory."
                ) from None
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise RuntimeError(
                    "Another QuotaMesh gateway is using this data directory."
                ) from None
        locked = True
        yield
    finally:
        if locked:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        stream.close()


async def until_disconnected(request, operation):
    """Run provider work, but stop it when the client hangs up. None means it did."""
    stopping = asyncio.Event()

    async def disconnected():
        while not stopping.is_set():
            if await request.is_disconnected():
                return
            if stopping.is_set():
                return
            await asyncio.sleep(0.1)

    task = asyncio.create_task(operation)
    watcher = asyncio.create_task(disconnected())
    try:
        done, _ = await asyncio.wait((task, watcher), return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            return await task
        return None
    finally:
        stopping.set()
        task.cancel()
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await task
        with suppress(asyncio.CancelledError):
            await watcher
