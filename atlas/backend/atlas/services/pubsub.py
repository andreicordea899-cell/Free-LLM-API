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

    async def publish(self, event: dict) -> bool:
        """Best effort: a Redis outage must not turn an already-committed change into an HTTP error.
        Returns False when the event could not be published (clients resync on reconnect)."""
        if self.redis is None:
            self._deliver(event)
            return True
        try:
            await self.redis.publish(CHANNEL, json.dumps(event, default=str))
            return True
        except Exception:
            log.warning("pubsub_publish_failed", extra={"event_type": event.get("type")})
            return False

    async def start(self) -> None:
        if self.redis is None or self._task:
            return

        async def relay() -> None:
            # Reconnect forever: a dropped Redis connection must not silently stop live updates.
            delay = 0.1
            while True:
                ps = self.redis.pubsub()
                try:
                    await ps.subscribe(CHANNEL)
                    delay = 0.1
                    async for msg in ps.listen():
                        if msg.get("type") == "message":
                            try:
                                event = json.loads(msg["data"])
                            except (ValueError, TypeError):
                                log.warning("pubsub_bad_payload")
                                continue
                            if isinstance(event, dict):
                                self._deliver(event)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.warning("pubsub_relay_disconnected", extra={"retry_s": delay})
                finally:
                    with contextlib.suppress(Exception):
                        await ps.aclose()
                await asyncio.sleep(delay)
                delay = min(delay * 2, 5.0)

        self._task = asyncio.create_task(relay())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
