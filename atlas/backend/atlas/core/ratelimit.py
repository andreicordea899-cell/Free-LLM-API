from __future__ import annotations

import time
from collections import defaultdict, deque

from redis.asyncio import Redis


class RateLimiter:
    """Sliding-window limiter. Uses Redis when configured (shared across workers),
    otherwise an in-process window (correct for a single worker)."""

    def __init__(self, redis: Redis | None = None):
        self.redis = redis
        self._local: dict[str, deque[float]] = defaultdict(deque)

    async def hit(self, key: str, limit: int, window_s: float = 60.0) -> bool:
        """Record a hit; return True if allowed."""
        now = time.time()
        if self.redis is not None:
            rkey = f"rl:{key}"
            async with self.redis.pipeline(transaction=True) as p:
                p.zremrangebyscore(rkey, 0, now - window_s)
                p.zadd(rkey, {f"{now}:{id(p)}": now})
                p.zcard(rkey)
                p.expire(rkey, int(window_s) + 1)
                _, _, count, _ = await p.execute()
            return int(count) <= limit
        q = self._local[key]
        while q and q[0] <= now - window_s:
            q.popleft()
        q.append(now)
        return len(q) <= limit
