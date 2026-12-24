"""Bounded local activity notifications. Payloads contain no request/response bodies."""

import asyncio


class ActivityFeed:
    def __init__(self):
        self.sequence = 0
        self.subscribers = set()
        self.loop = None

    def subscribe(self, loop=None):
        if len(self.subscribers) >= 64:
            return None
        queue = asyncio.Queue(maxsize=64)
        self.subscribers.add(queue)
        self.loop = loop or self.loop
        return queue

    def changed(self):
        """Tell open dashboards that saved data changed. Safe to call from any thread."""
        if self.subscribers and self.loop and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._send, {"changed": True})

    def close(self):
        """End the open dashboards' streams, so stopping does not wait for them."""
        if self.subscribers and self.loop and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._end)

    def _end(self):
        for queue in tuple(self.subscribers):
            while queue.full():
                queue.get_nowait()
            queue.put_nowait(None)

    def publish(self, values):
        self._send(
            {
                "request_id": values["request_id"],
                "profile": values.get("profile_slug"),
                "outcome": values["outcome"],
            }
        )

    def _send(self, values):
        self.sequence += 1
        event = {"id": self.sequence} | values
        for queue in tuple(self.subscribers):
            if queue.full():
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait({"id": self.sequence, "refresh": True})
            else:
                queue.put_nowait(event)
