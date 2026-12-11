"""Source prioritization: several providers may feed the same instrument (e.g. an IBKR session for
live data and Massive for free historical bars). Per instrument ONE source is shown, chosen by:

    1. an authorized LIVE source whose feed is healthy (or the market is closed);
    2. a DELAYED source (or a live source running later than its licence allows) that is healthy;
    3. a HISTORICAL source that is running;

never SIMULATED next to real sources (the configuration refuses it; this module excludes it too).

Rules that keep this honest:
  * the view shown is the chosen source's own view: its data_kind, its prices, its age. A delayed or
    historical price is never relabelled as live;
  * `fallback` is true and a reason is given whenever a more live source is configured but not
    available, so a substitution is never silent;
  * `usable_for_signals` is computed on the chosen view by the unchanged data gate (`feed.assess`):
    only a healthy LIVE source passes, so a fallback can never feed signal generation.
"""

from __future__ import annotations

from datetime import datetime

from .feed import Health, assess

KIND_RANK = {"live": 0, "delayed": 1, "historical": 2, "simulated": 3}
AVAILABLE = {Health.OK.value, Health.LAGGING.value, Health.MARKET_CLOSED.value}
SOURCE_FIELDS = (
    "provider",
    "data_kind",
    "health",
    "connection",
    "freshness_s",
    "data_age_s",
    "latency_p50_ms",
    "expected_delay_s",
    "contract_symbol",
    "error",
)


def effective_kind(view: dict) -> str | None:
    """What the data behaves as: a LIVE source that runs later than live (health LAGGING) is
    treated as DELAYED for ranking and display. A label is only ever downgraded, never upgraded."""
    kind = view.get("data_kind")
    if kind == "live" and view.get("health") == Health.LAGGING.value:
        return "delayed"
    return kind


def _rank(view: dict, order: int) -> tuple:
    kind = effective_kind(view)
    return (KIND_RANK.get(kind, 9), 0 if view.get("health") == Health.OK.value else 1, order)


def combine(views: list[dict], now: datetime) -> dict:
    """`views`: feed.describe() of every configured source for ONE instrument, in configured order."""
    if not views:
        raise ValueError("no source views")
    real = [v for v in views if v.get("data_kind") != "simulated"] if len(views) > 1 else views
    candidates = [(v, i) for i, v in enumerate(real) if v.get("health") in AVAILABLE and v.get("data_kind")]
    active = min(candidates, key=lambda c: _rank(*c))[0] if candidates else None
    chosen = active or views[0]
    out = dict(chosen)
    out["active_source"] = active.get("provider") if active else None
    out["effective_kind"] = effective_kind(active) if active else None
    reasons = list(out.get("reasons") or [])
    fallback = False
    if active is not None:
        act_rank = KIND_RANK.get(effective_kind(active), 9)
        # A source that is down may not publish its kind at all (worker not running): it is counted
        # as possibly better, so the substitution is reported rather than assumed harmless.
        better = [
            v
            for v in real
            if v is not active
            and (KIND_RANK.get(v.get("data_kind") or "live") < act_rank)
            and not (v.get("data_kind") is None and v.get("health") in AVAILABLE)
        ]
        if better:
            fallback = True
            names = ", ".join(
                f"{v.get('provider')} ({v.get('data_kind') or 'kind unknown'}: {v.get('health')})" for v in better
            )
            reasons.append(
                f"showing {effective_kind(active)} data from {active.get('provider')}: "
                f"more live source(s) unavailable: {names}"
            )
        if effective_kind(active) != active.get("data_kind"):
            reasons.append(
                f"{active.get('provider')} is labelled live but runs late "
                f"(median {active.get('latency_p50_ms')} ms): treated as delayed"
            )
    elif len(views) > 1:
        reasons.append("no configured source is available")
    out["fallback"] = fallback
    out["sources"] = [{**{k: v.get(k) for k in SOURCE_FIELDS}, "active": v is active} for v in views]
    usable, gate_reasons = assess(out, now)
    out["usable_for_signals"] = usable
    out["reasons"] = list(dict.fromkeys(reasons + gate_reasons))
    return out
