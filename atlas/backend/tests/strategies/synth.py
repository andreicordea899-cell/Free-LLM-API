"""Deterministic synthetic markets for strategy tests (no vendor data)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import numpy as np

from atlas.strategies.contracts import MarketSnapshot
from atlas.strategies.series import BarSeries, daily, resample

T0 = datetime(2026, 1, 5, tzinfo=UTC)  # a Monday
TICK = Decimal("0.25")


def _td(t: np.ndarray) -> np.ndarray:
    # trading date: sessions start 22:00 UTC (like CME at 17:00 CT in winter)
    return np.array([(x.astype("datetime64[s]").astype(datetime) + timedelta(hours=2)).date().toordinal() for x in t])


def bars_from_path(path, vol=None, wick=None, tf_min=5, start=T0, tick=0.25, seed=0) -> BarSeries:
    """Closes `path` (one per bar) -> OHLCV bars on the tick grid."""
    r = np.random.default_rng(seed)
    c = np.round(np.asarray(path, dtype=float) / tick) * tick
    n = len(c)
    o = np.r_[c[0], c[:-1]]
    w = np.abs(r.normal(0, 1.0, n)) * tick * 2 if wick is None else np.asarray(wick, dtype=float)
    h = np.ceil((np.maximum(o, c) + w) / tick) * tick
    lo = np.floor((np.minimum(o, c) - w) / tick) * tick
    v = r.integers(800, 1200, n).astype(float) if vol is None else np.asarray(vol, dtype=float)
    ot = np.datetime64(start.replace(tzinfo=None), "s") + np.arange(n) * np.timedelta64(tf_min * 60, "s")
    return BarSeries(
        f"{tf_min}m", ot, ot + np.timedelta64(tf_min * 60, "s"), _td(ot), o, h, lo, c, v, np.full(n, tf_min)
    )


def session_close(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)


def snapshot(m5: BarSeries, root="ES", references=None, as_of=None, data_kind="historical", tick=TICK, **kw):
    tfs = {"5m": m5, "15m": resample(m5, "15m"), "1h": resample(m5, "1h"), "1d": daily(m5, session_close)}
    as_of = as_of or m5.last_close_time()
    tfs = {k: v.upto(as_of) for k, v in tfs.items()}
    refs = {}
    for r, s in (references or {}).items():
        refs[r] = {k: v.upto(as_of) for k, v in {"1h": resample(s, "1h"), "1d": daily(s, session_close)}.items()}
    return MarketSnapshot(
        root=root,
        contract=f"{root}H6",
        as_of=as_of,
        tick_size=tick,
        data_kind=data_kind,
        usable_for_signals=data_kind == "live",
        bars=tfs,
        references=refs,
        **kw,
    )


def trend_path(n, drift, noise, seed=1, start=6000.0, ar=0.0):
    r = np.random.default_rng(seed)
    e = r.normal(0, noise, n)
    x = np.zeros(n)
    for i in range(1, n):
        x[i] = ar * x[i - 1] + e[i]
    return start + np.cumsum(drift + x)


def ou_path(n, level=6000.0, theta=0.08, sigma=2.0, seed=2):
    r = np.random.default_rng(seed)
    x = np.zeros(n)
    for i in range(1, n):
        x[i] = x[i - 1] - theta * x[i - 1] + r.normal(0, sigma)
    return level + x
