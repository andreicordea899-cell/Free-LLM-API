"""System state that the app must report truthfully (spec Part XV):
market data connected / delayed / live, broker connected or not, trading mode, emergency stop."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.config import Settings
from atlas.db.models import SystemSetting, TradingMode


class FeedState(StrEnum):
    NOT_CONFIGURED = "not_configured"
    DISCONNECTED = "disconnected"  # also: worker not running, provider error
    STALE = "stale"  # connected, market open, but no data within the freshness limit
    DELAYED = "delayed"  # delayed data or latency above the limit
    LIVE = "live"
    HISTORICAL = "historical"  # replay of recorded data
    SIMULATED = "simulated"  # generated data, never market data


class BrokerState(StrEnum):
    NOT_CONFIGURED = "not_configured"
    DISCONNECTED = "disconnected"
    CONNECTED = "connected"


async def get_setting(session: AsyncSession, key: str) -> dict:
    row = await session.get(SystemSetting, key)
    if row is None:
        raise RuntimeError(f"missing system setting '{key}' (did migrations run?)")
    return row.value


async def set_setting(session: AsyncSession, key: str, value: dict, actor=None) -> None:
    row = await session.get(SystemSetting, key)
    if row is None:
        session.add(SystemSetting(key=key, value=value, updated_by=actor))
    else:
        row.value = value
        row.updated_by = actor
        row.updated_at = datetime.now(UTC)


async def trading_mode(session: AsyncSession) -> TradingMode:
    return TradingMode((await get_setting(session, "trading_mode"))["mode"])


async def system_status(session: AsyncSession, settings: Settings, feed_registry=None) -> dict:
    from atlas.services.market_status import aggregate_state, configured_name, feed_views

    mode = await trading_mode(session)
    estop = (await get_setting(session, "emergency_stop"))["active"]
    views = await feed_views(feed_registry, settings)
    feed = FeedState(aggregate_state(configured_name(settings), views))
    broker = BrokerState.NOT_CONFIGURED if settings.broker_adapter == "none" else BrokerState.DISCONNECTED
    execution_available = mode is TradingMode.CONFIRM_AND_EXECUTE and broker is BrokerState.CONNECTED and not estop
    return {
        "time": datetime.now(UTC).isoformat(),
        "market_data": {
            "state": feed.value,
            "provider": configured_name(settings),
            "instruments": {v["root"]: v["health"] for v in views},
        },
        "broker": {"state": broker.value, "adapter": settings.broker_adapter},
        "trading_mode": mode.value,
        "emergency_stop": estop,
        "execution_available": execution_available,
    }


async def latest_bar_time(session: AsyncSession) -> datetime | None:
    from atlas.db.models import MarketBar

    return (await session.execute(select(MarketBar.ts).order_by(MarketBar.ts.desc()).limit(1))).scalar()
