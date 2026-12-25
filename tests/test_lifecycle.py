"""One process per data folder, work that stops with its client, and a bounded live feed."""

import asyncio
import json

import pytest

from quotamesh.activity import ActivityFeed
from quotamesh.app import create_app
from quotamesh.lifecycle import process_lock, until_disconnected


def test_process_lock_excludes_other_owner_and_releases(tmp_path):
    with (
        process_lock(tmp_path),
        pytest.raises(RuntimeError, match="Another QuotaMesh"),
        process_lock(tmp_path),
    ):
        pytest.fail("Second owner")
    with process_lock(tmp_path):
        pass


async def test_lifespan_closes_client_when_lock_is_unavailable(tmp_path):
    app = create_app(tmp_path)
    with process_lock(tmp_path), pytest.raises(RuntimeError):
        async with app.router.lifespan_context(app):
            pass
    assert app.state.client.is_closed


async def test_a_client_that_hangs_up_stops_the_work_done_for_it():
    started, disconnected, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Client:
        async def receive(self):
            await disconnected.wait()
            return {"type": "http.disconnect"}

    async def operation():
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    task = asyncio.create_task(until_disconnected(Client(), operation()))
    await started.wait()
    disconnected.set()
    assert await asyncio.wait_for(task, 1) is None
    assert closed.is_set()


def test_feed_limits_overflow_and_metadata_only():
    feed = ActivityFeed()
    queues = [feed.subscribe() for _ in range(64)]
    assert feed.subscribe() is None
    for _ in range(65):
        feed.publish(
            {"request_id": "id", "profile_slug": "default", "outcome": "OK", "prompt": "private"}
        )
    event = queues[0].get_nowait()
    assert event["refresh"] and "private" not in json.dumps(event)
