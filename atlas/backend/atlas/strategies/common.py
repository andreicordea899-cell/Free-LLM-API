"""Helpers shared by the six strategies: market structure from confirmed pivots, regime labels and
setup construction on the tick grid."""

from __future__ import annotations

import math
from decimal import Decimal

import numpy as np

from atlas.analysis import indicators as ind

from .contracts import Setup, to_tick
from .series import BarSeries


def last(x) -> float:
    return float(x[-1]) if len(x) else float("nan")


def finite(*xs: float) -> bool:
    return all(x == x and not math.isinf(x) for x in xs)


def clip01(x: float) -> float:
    return 0.0 if x != x else max(0.0, min(1.0, x))


def structure(s: BarSeries, k: int = 3) -> tuple[str, dict]:
    """Market structure from the last two CONFIRMED swing highs and lows.
    HH_HL = higher highs and higher lows (up), LH_LL = lower highs and lower lows (down)."""
    piv = ind.swing_pivots(s.high, s.low, k)
    highs = [p for p in piv if p.kind == "high"][-2:]
    lows = [p for p in piv if p.kind == "low"][-2:]
    info = {
        "highs": [round(p.price, 6) for p in highs],
        "lows": [round(p.price, 6) for p in lows],
        "last_high": highs[-1].price if highs else None,
        "last_low": lows[-1].price if lows else None,
    }
    if len(highs) < 2 or len(lows) < 2:
        return "unknown", info
    hh, hl = highs[1].price > highs[0].price, lows[1].price > lows[0].price
    lh, ll = highs[1].price < highs[0].price, lows[1].price < lows[0].price
    if hh and hl:
        return "HH_HL", info
    if lh and ll:
        return "LH_LL", info
    return "mixed", info


def vol_regime(s: BarSeries, short: int = 14, long: int = 100) -> tuple[str, float]:
    """ATR(short) relative to its own long average: expansion / normal / contraction."""
    a = ind.atr(s.high, s.low, s.close, short)
    base = ind.sma(a, long)
    r = last(a) / last(base) if finite(last(base)) and last(base) > 0 else float("nan")
    if r != r:
        return "unknown", r
    return ("high" if r > 1.5 else "low" if r < 0.7 else "normal"), r


def make_setup(
    side: str,
    tick: Decimal,
    entry_a: float,
    entry_b: float,
    invalidation: float,
    targets: list[float],
    timeframe: str,
    horizon: int,
    min_risk_ticks: int = 4,
) -> Setup | None:
    """Round a setup onto the tick grid: entry to the nearest tick, the invalidation AWAY from the
    entry (never tighter than computed), targets to the nearest tick. Returns None when the levels do
    not make a consistent idea (target on the wrong side, risk under `min_risk_ticks`)."""
    if not finite(entry_a, entry_b, invalidation, *targets) or not targets:
        return None
    lo, hi = to_tick(min(entry_a, entry_b), tick), to_tick(max(entry_a, entry_b), tick)
    if side == "long":
        inv = to_tick(invalidation, tick, "down")
        tg = sorted({to_tick(t, tick) for t in targets})
    else:
        inv = to_tick(invalidation, tick, "up")
        tg = sorted({to_tick(t, tick) for t in targets}, reverse=True)
    mid = (lo + hi) / 2
    if abs(mid - inv) < min_risk_ticks * tick:
        return None
    s = Setup(side, lo, hi, inv, tuple(tg), timeframe, horizon)
    try:
        s.check(tick)
    except ValueError:
        return None
    return s


def r_targets(side: str, entry: float, invalidation: float, multiples=(1.5, 3.0)) -> list[float]:
    risk = abs(entry - invalidation)
    sign = 1.0 if side == "long" else -1.0
    return [entry + sign * m * risk for m in multiples]


def volume_z(s: BarSeries, n: int = 50) -> float:
    """Volume of the last bar in standard deviations of the previous n bars. With a constant history
    any difference is infinitely unusual (sign kept), no difference is 0."""
    v = s.volume[-n - 1 : -1] if len(s) > n else s.volume[:-1]
    if len(v) < 10:
        return float("nan")
    d = float(s.volume[-1] - np.mean(v))
    sd = float(np.std(v))
    if sd == 0:
        return 0.0 if d == 0 else math.copysign(math.inf, d)
    return d / sd
