"""Market data worker: `python -m atlas.marketdata.worker` (docker compose service `marketdata`).

Runs the configured provider's real-time pipeline, publishes feed status to Redis (read by every
API process) and events to the WebSocket hub. With ATLAS_MARKET_DATA_PROVIDER=none it exits.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis

from atlas.core.config import Settings, get_settings
from atlas.core.logging import configure_logging
from atlas.db.session import Database
from atlas.services.contracts import sync_contract_calendar
from atlas.services.market_calendar import load_overrides, sync_trading_sessions
from atlas.services.pubsub import Hub

from .feed import MemoryFeedRegistry, RedisFeedRegistry
from .pipeline import MarketDataPipeline
from .providers.registry import create_provider
from .repository import MarketDataWriter

log = logging.getLogger("atlas.marketdata.worker")


def build_pipeline(settings: Settings, db: Database, registry, hub) -> MarketDataPipeline | None:
    provider = create_provider(settings)
    if provider is None:
        return None
    return MarketDataPipeline(
        provider,
        settings.market_data_roots,
        MarketDataWriter(db.sessionmaker, provider.name),
        registry,
        hub,
        stale_after_s=max(settings.feed_stale_after_s, provider.heartbeat_timeout_s),
        delayed_after_ms=settings.feed_delayed_after_ms,
        bar_timeframe=settings.market_data_bar_timeframe,
        depth=settings.market_data_depth,
    )


async def prepare(db: Database) -> None:
    today = datetime.now(UTC).date()
    async with db.sessionmaker() as s:
        await load_overrides(s)
        await sync_contract_calendar(s, today)
        await sync_trading_sessions(s, today - timedelta(days=7), today + timedelta(days=60))


async def run(settings: Settings) -> int:
    db = Database(settings.database_url)
    redis = Redis.from_url(settings.redis_url) if settings.redis_url else None
    registry = RedisFeedRegistry(redis) if redis else MemoryFeedRegistry()
    hub = Hub(redis)
    pipeline = build_pipeline(settings, db, registry, hub)
    if pipeline is None:
        log.info("market_data_provider_none")
        await db.dispose()
        return 0
    if redis is None:
        log.warning("no_redis: feed status is visible only inside this process")
    await prepare(db)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    log.info(
        "market_data_worker_start", extra={"provider": pipeline.provider.name, "data_kind": pipeline.data_kind.value}
    )
    try:
        await pipeline.run(stop)
        if pipeline.failed:
            # Keep publishing the error so the app shows WHY there is no data (instead of "not
            # running" once the status expires). Exit code 2 when stopped: configuration problem.
            while not stop.is_set():
                await pipeline.publish_status(pipeline.clock())
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=30)
            return 2
    finally:
        if redis is not None:
            await redis.aclose()
        await db.dispose()
    return 0


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    raise SystemExit(asyncio.run(run(settings)))


if __name__ == "__main__":
    main()
