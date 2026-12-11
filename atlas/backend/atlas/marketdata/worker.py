"""Market data worker: `python -m atlas.marketdata.worker` (docker compose service `marketdata`).

Runs one real-time pipeline per configured provider (ATLAS_MARKET_DATA_PROVIDERS, or the single
ATLAS_MARKET_DATA_PROVIDER), publishes each source's feed status to Redis (read by every API process),
and through the SourceArbiter the chosen source per instrument to the WebSocket hub. With no provider
it exits. Exit code 2: every configured source has a configuration error.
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
from .multi import GatedHub, SourceArbiter, run_sources
from .pipeline import MarketDataPipeline
from .providers.registry import create_provider
from .repository import MarketDataWriter

log = logging.getLogger("atlas.marketdata.worker")


def build_pipeline(
    settings: Settings, db: Database, registry, hub, name: str | None = None
) -> MarketDataPipeline | None:
    provider = create_provider(settings, name)
    if provider is None:
        return None
    return MarketDataPipeline(
        provider,
        settings.market_data_roots,
        MarketDataWriter(db.sessionmaker, provider.name),
        registry,
        hub,
        stale_after_s=max(settings.feed_stale_after_s, provider.heartbeat_timeout_s),
        no_data_after_s=max(60.0, provider.heartbeat_timeout_s * 2),
        delayed_after_ms=settings.feed_delayed_after_ms,
        bar_timeframe=settings.market_data_bar_timeframe,
        depth=settings.market_data_depth,
    )


def build_sources(settings: Settings, db: Database, registry, hub) -> tuple[list[MarketDataPipeline], SourceArbiter]:
    """One pipeline per configured provider, all behind one SourceArbiter. A provider whose adapter
    cannot even be built (unknown name...) raises ProviderConfigError here: nothing starts."""
    arbiter = SourceArbiter(
        [],
        settings.market_data_roots,
        hub,
        stale_after_s=settings.feed_stale_after_s,
        delayed_after_ms=settings.feed_delayed_after_ms,
    )
    pipelines = []
    for name in settings.providers:
        p = build_pipeline(settings, db, registry, None, name)
        p.hub = GatedHub(hub, arbiter, p.provider.name)
        pipelines.append(p)
    arbiter.pipelines = pipelines
    return pipelines, arbiter


async def prepare(db: Database) -> None:
    today = datetime.now(UTC).date()
    async with db.sessionmaker() as s:
        await load_overrides(s)
        await sync_contract_calendar(s, today)
        await sync_trading_sessions(s, today - timedelta(days=7), today + timedelta(days=60))


async def run(settings: Settings) -> int:
    if not settings.providers:
        log.info("market_data_provider_none")
        return 0
    db = Database(settings.database_url)
    redis = Redis.from_url(settings.redis_url) if settings.redis_url else None
    registry = RedisFeedRegistry(redis) if redis else MemoryFeedRegistry()
    hub = Hub(redis)
    pipelines, arbiter = build_sources(settings, db, registry, hub)
    if redis is None:
        log.warning("no_redis: feed status is visible only inside this process")
    await prepare(db)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    log.info(
        "market_data_worker_start",
        extra={"providers": [p.provider.name for p in pipelines], "kinds": [p.data_kind.value for p in pipelines]},
    )
    try:
        stopper = asyncio.create_task(_failed_watch(pipelines, stop))
        await run_sources(pipelines, arbiter, stop)
        stopper.cancel()
        if all(p.failed for p in pipelines):
            return 2  # configuration problem on every source
    finally:
        if redis is not None:
            await redis.aclose()
        await db.dispose()
    return 0


async def _failed_watch(pipelines: list[MarketDataPipeline], stop: asyncio.Event) -> None:
    """A source with a configuration error keeps publishing its error (so the app shows WHY it has
    no data instead of "not running" once the status expires)."""
    while not stop.is_set():
        for p in pipelines:
            if p.failed:
                with contextlib.suppress(Exception):
                    await p.publish_status(p.clock())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=30)


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    raise SystemExit(asyncio.run(run(settings)))


if __name__ == "__main__":
    main()
