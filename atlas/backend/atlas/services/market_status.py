"""Feed status as the API reports it: per-instrument views (from the worker's registry) and the
single market data state shown in the system status (spec Part XV)."""

from __future__ import annotations

from datetime import UTC, datetime

from atlas.core.config import Settings
from atlas.marketdata.feed import Health, describe
from atlas.marketdata.providers.registry import KNOWN


async def feed_view(registry, settings: Settings, root: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    raw, age = (None, None) if registry is None else await registry.get(root)
    return describe(
        root,
        raw,
        now,
        settings.market_data_provider,
        stale_after_s=settings.feed_stale_after_s,
        delayed_after_ms=settings.feed_delayed_after_ms,
        registry_age_s=age,
    )


async def feed_views(registry, settings: Settings, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(UTC)
    return [await feed_view(registry, settings, r, now) for r in settings.market_data_roots]


def aggregate_state(provider: str, views: list[dict]) -> str:
    """One word for the whole feed. Order of precedence is deliberate: SIMULATED and HISTORICAL are
    never reported as live, and 'live' needs every instrument to be live and healthy (or closed)."""
    if provider == "none":
        return "not_configured"
    kinds = {v.get("data_kind") for v in views}
    if "simulated" in kinds:
        return "simulated"
    if "historical" in kinds:
        return "historical"
    healths = {v.get("health") for v in views}
    if (
        not views
        or healths & {Health.NOT_RUNNING.value, Health.DISCONNECTED.value, Health.ERROR.value}
        or None in kinds
    ):
        return "disconnected"
    if "delayed" in kinds or Health.LAGGING.value in healths:
        return "delayed"
    if healths & {Health.STALE.value}:
        return "stale"
    return "live"


def provider_info(settings: Settings) -> dict:
    name = settings.market_data_provider
    return {"name": name, **KNOWN.get(name, {"status": "unknown", "verified": False})}
