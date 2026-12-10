"""Fan-out of real-time events to WebSocket clients.

Single-process deployments use the in-memory hub. With Redis configured, events
are published on a Redis channel and every API worker relays them to its own
clients, so it scales to several workers."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable

from redis.asyncio import Redis

log = logging.getLogger("atlas.pubsub")
CHANNEL = "atlas:events"


class Hub:
    def __init__(self, redis: Redis | None = None):
        self.redis = redis
        self._subscribers: set[Callable[[dict], None]] = set()
        self._task: asyncio.Task | None = None

    def subscribe(self, callback: Callable[[dict], None]) -> Callable[[], None]:
        self._subscribers.add(callback)
        return lambda: self._subscribers.discard(callback)

    def _deliver(self, event: dict) -> None:
        for cb in list(self._subscribers):
            try:
                cb(event)
            except Exception:  # one bad client must not break the others
                log.exception("subscriber_failed")

    async def publish(self, event: dict) -> None:
        if self.redis is not None:
            await self.redis.publish(CHANNEL, json.dumps(event, default=str))
        else:
            self._deliver(event)

    async def start(self) -> None:
        if self.redis is None or self._task:
            return

        async def relay() -> None:
            ps = self.redis.pubsub()
            await ps.subscribe(CHANNEL)
            try:
                async for msg in ps.listen():
                    if msg.get("type") == "message":
                        self._deliver(json.loads(msg["data"]))
            finally:
                await ps.aclose()

        self._task = asyncio.create_task(relay())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
