"""Signal lifecycle maintenance."""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger("atlas.signals")
SWEEP_INTERVAL_S = 15


async def expire_stale_signals(session: AsyncSession) -> int:
    """Move every NEW signal whose expiry has passed to EXPIRED. The database trigger
    records the transition in signal_events. Returns the number of signals expired."""
    await session.execute(text("SET LOCAL atlas.status_reason = 'expired: entry window elapsed'"))
    result = await session.execute(
        text("UPDATE signals SET status = 'EXPIRED' WHERE status = 'NEW' AND expires_at <= now()")
    )
    await session.commit()
    return result.rowcount or 0


async def expiry_loop(sessionmaker, interval_s: float = SWEEP_INTERVAL_S) -> None:
    while True:
        try:
            async with sessionmaker() as s:
                n = await expire_stale_signals(s)
            if n:
                log.info("signals_expired", extra={"count": n})
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("signal_expiry_sweep_failed")
        await asyncio.sleep(interval_s)
