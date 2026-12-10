from __future__ import annotations

import time
import uuid
from collections import deque

from redis.asyncio import Redis

MAX_LOCAL_KEYS = 50_000  # hard ceiling for the in-process fallback, whatever the traffic


class RateLimiter:
    """Sliding-window limiter. Uses Redis when configured (shared across workers),
    otherwise an in-process window (correct for a single worker).

    The in-process window forgets idle keys, so memory is bounded by the number of
    clients active within one window (and never exceeds MAX_LOCAL_KEYS)."""

    def __init__(self, redis: Redis | None = None):
        self.redis = redis
        self._local: dict[str, deque[float]] = {}
        self._next_sweep = 0.0

    async def hit(self, key: str, limit: int, window_s: float = 60.0) -> bool:
        """Record a hit; return True if allowed."""
        now = time.time()
        if self.redis is not None:
            rkey = f"rl:{key}"
            async with self.redis.pipeline(transaction=True) as p:
                p.zremrangebyscore(rkey, 0, now - window_s)
                p.zadd(rkey, {uuid.uuid4().hex: now})  # unique member: equal timestamps must not collapse
                p.zcard(rkey)
                p.expire(rkey, int(window_s) + 1)
                _, _, count, _ = await p.execute()
            return int(count) <= limit
        if now >= self._next_sweep or len(self._local) >= MAX_LOCAL_KEYS:
            self._sweep(now, window_s)
        q = self._local.get(key)
        if q is None:
            if len(self._local) >= MAX_LOCAL_KEYS:
                return False  # fail closed under a key-flooding attack
            q = self._local[key] = deque()
        while q and q[0] <= now - window_s:
            q.popleft()
        q.append(now)
        return len(q) <= limit

    def _sweep(self, now: float, window_s: float) -> None:
        cutoff = now - window_s
        for k in [k for k, q in self._local.items() if not q or q[-1] <= cutoff]:
            del self._local[k]
        self._next_sweep = now + window_s
