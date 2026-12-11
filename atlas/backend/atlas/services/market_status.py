"""Feed status as the API reports it: per-instrument views (from the workers' registry), the source
chosen per instrument when several providers are configured, and the single market data state shown
in the system status (spec Part XV)."""

from __future__ import annotations

from datetime import UTC, datetime

from atlas.core.config import Settings
from atlas.marketdata.feed import Health, describe
from atlas.marketdata.providers.registry import KNOWN, describe_known, runtime_name
from atlas.marketdata.sources import combine


def _describe(settings: Settings, root: str, provider: str, raw, age, now) -> dict:
    return describe(
        root,
        raw,
        now,
        provider,
        stale_after_s=settings.feed_stale_after_s,
        delayed_after_ms=settings.feed_delayed_after_ms,
        registry_age_s=age,
    )


async def feed_view(registry, settings: Settings, root: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    providers = settings.providers
    if not providers:
        return _describe(settings, root, "none", None, None, now)
    views = []
    for p in providers:
        name = runtime_name(p)
        raw, age = (None, None) if registry is None else await registry.get(root, name)
        views.append(_describe(settings, root, name, raw, age, now))
    return combine(views, now)


async def feed_views(registry, settings: Settings, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(UTC)
    return [await feed_view(registry, settings, r, now) for r in settings.market_data_roots]


def aggregate_state(provider: str, views: list[dict]) -> str:
    """One word for the whole feed. Precedence is deliberate: a dead feed is reported as disconnected
    whatever it carried; SIMULATED and HISTORICAL are never reported as live; 'live' needs every
    instrument to carry live data from a healthy (or closed-market) feed. With several sources the
    views are the chosen ones: a fallback to delayed/historical data shows up here as such."""
    if provider == "none":
        return "not_configured"
    kinds = {v.get("effective_kind") or v.get("data_kind") for v in views}
    healths = {v.get("health") for v in views}
    dead = {Health.NOT_RUNNING.value, Health.DISCONNECTED.value, Health.ERROR.value}
    if not views or healths & dead or None in kinds:
        return "disconnected"
    if "simulated" in kinds:
        return "simulated"
    if "historical" in kinds:
        return "historical"
    if "delayed" in kinds or Health.LAGGING.value in healths:
        return "delayed"
    if Health.STALE.value in healths:
        return "stale"
    return "live"


def configured_name(settings: Settings) -> str:
    return "+".join(settings.providers) or "none"


def provider_info(settings: Settings) -> dict:
    names = settings.providers
    if not names:
        return {"name": "none", "names": [], **KNOWN["none"], "sources": []}
    sources = [{"name": n, **describe_known(n, settings)} for n in names]
    info = {**sources[0], "name": configured_name(settings), "names": names}
    # Verified only if every configured source was verified.
    info["verified"] = all(s["verified"] for s in sources)
    info["sources"] = sources
    return info
