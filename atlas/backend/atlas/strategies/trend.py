"""Strategy 1 - Trend Following.

Higher timeframe (1h) decides whether there IS a trend: confirmed swing structure (HH/HL or LH/LL),
EMA 20/50 alignment and slope, ADX/DI strength and the efficiency ratio. The 5-minute timeframe
must agree (EMA alignment, side of the session VWAP). Contradictions between timeframes or an
unclear structure give NEUTRAL. Exhaustion (price stretched far from its EMA, RSI extreme) lowers
the strength and is reported, because late entries in a trend are a known failure mode.

Setup: buy/sell a pullback towards the 5m EMA20; invalid beyond the last confirmed 5m swing (or a
volatility stop when no swing is confirmed); targets at 1.5R and 3R.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from atlas.analysis import indicators as ind

from .common import clip01, finite, last, make_setup, r_targets, structure, vol_regime
from .contracts import BaseStrategy, Direction, MarketSnapshot, Status, ev


@dataclass(frozen=True)
class TrendParams:
    ema_fast: int = 20
    ema_slow: int = 50
    adx_n: int = 14
    adx_trend: float = 20.0  # ADX below this: no trend
    er_n: int = 20
    pivot_k: int = 3
    stretch_atr: float = 3.0  # |close - EMA20| above this many ATRs: extended
    rsi_extreme: float = 80.0
    pullback_atr: float = 0.25
    horizon_bars: int = 48


class TrendFollowing(BaseStrategy):
    name = "trend_following"
    version = "1.0"
    Params = TrendParams
    needs = {"1h": 120, "5m": 120}

    def _evaluate(self, snap: MarketSnapshot):
        p: TrendParams = self.params
        h1, m5 = snap.bars["1h"], snap.bars["5m"]
        evidence, invalid = [], []

        # higher timeframe
        st, sinfo = structure(h1, p.pivot_k)
        e_f, e_s = ind.ema(h1.close, p.ema_fast), ind.ema(h1.close, p.ema_slow)
        dmi = ind.adx(h1.high, h1.low, h1.close, p.adx_n)
        adx_v, pdi, mdi = last(dmi.adx), last(dmi.plus_di), last(dmi.minus_di)
        er = last(ind.efficiency_ratio(h1.close, p.er_n))
        slope_up = last(e_f) > float(e_f[-6]) if len(e_f) > 6 else False
        slope_dn = last(e_f) < float(e_f[-6]) if len(e_f) > 6 else False
        h_up = last(e_f) > last(e_s) and slope_up
        h_dn = last(e_f) < last(e_s) and slope_dn
        evidence += [
            ev("structure_1h", st, f"confirmed swing pivots, k={p.pivot_k}"),
            ev("ema_alignment_1h", "up" if h_up else "down" if h_dn else "flat"),
            ev("adx_1h", adx_v, f"trend needs >= {p.adx_trend}"),
            ev("di_1h", {"plus": round(pdi, 2), "minus": round(mdi, 2)}),
            ev("efficiency_ratio_1h", er),
        ]
        vreg, vratio = vol_regime(h1)
        evidence.append(ev("volatility_1h", vreg, f"ATR14/ATR14-avg100 = {vratio:.2f}" if vratio == vratio else ""))

        # entry timeframe
        f5, s5 = ind.ema(m5.close, p.ema_fast), ind.ema(m5.close, p.ema_slow)
        vw = ind.session_vwap(m5.high, m5.low, m5.close, m5.volume, m5.trading_date).vwap
        a5 = last(ind.atr(m5.high, m5.low, m5.close, 14))
        close = last(m5.close)
        l_up = last(f5) > last(s5) and close > last(vw)
        l_dn = last(f5) < last(s5) and close < last(vw)
        evidence.append(
            ev("alignment_5m", "up" if l_up else "down" if l_dn else "mixed", "EMA20>EMA50 and close vs VWAP")
        )
        if not finite(adx_v, er, a5, last(f5), last(vw)):
            return self.output(snap, Status.INSUFFICIENT_DATA, evidence=evidence + [ev("indicators", None, "warm-up")])

        trending = adx_v >= p.adx_trend
        regime = "trending" if trending else "range_or_transition"
        up = trending and st == "HH_HL" and h_up and pdi > mdi
        dn = trending and st == "LH_LL" and h_dn and mdi > pdi
        if not (up or dn):
            why = "no trend on 1h" if not trending else f"1h structure {st} / EMA / DI do not agree"
            return self.output(snap, Status.OK, regime=regime, evidence=evidence + [ev("decision", "neutral", why)])
        if (up and not l_up) or (dn and not l_dn):
            return self.output(
                snap,
                Status.OK,
                regime=regime,
                evidence=evidence + [ev("decision", "neutral", "5m contradicts the 1h trend")],
            )

        side = "long" if up else "short"
        stretch = abs(close - last(f5)) / a5 if a5 > 0 else float("nan")
        rsi5 = last(ind.rsi(m5.close, 14))
        exhausted = stretch > p.stretch_atr or (rsi5 > p.rsi_extreme if up else rsi5 < 100 - p.rsi_extreme)
        evidence += [ev("stretch_atr_5m", stretch), ev("rsi_5m", rsi5)]
        strength = (
            0.4 * clip01((adx_v - p.adx_trend) / 20.0) + 0.3 * clip01(er / 0.5) + 0.3 * clip01(abs(pdi - mdi) / 25.0)
        )
        if exhausted:
            strength *= 0.5
            evidence.append(ev("exhaustion", True, "stretched from EMA20 or RSI extreme: strength halved"))

        # setup: pullback to the 5m EMA20, invalid beyond the last confirmed 5m swing
        st5, info5 = structure(m5, p.pivot_k)
        ema20 = last(f5)
        if up:
            swing = info5["last_low"]
            inv = swing - 0.25 * a5 if swing is not None and swing < ema20 - 0.5 * a5 else ema20 - 2.0 * a5
            lo, hi = ema20 - p.pullback_atr * a5, min(close, ema20 + p.pullback_atr * a5)
        else:
            swing = info5["last_high"]
            inv = swing + 0.25 * a5 if swing is not None and swing > ema20 + 0.5 * a5 else ema20 + 2.0 * a5
            lo, hi = max(close, ema20 - p.pullback_atr * a5), ema20 + p.pullback_atr * a5
        mid = (lo + hi) / 2
        setup = make_setup(side, snap.tick_size, lo, hi, inv, r_targets(side, mid, inv), "5m", p.horizon_bars)
        invalid += [
            f"price {'below' if up else 'above'} {setup.invalidation if setup else round(inv, 4)}",
            f"1h structure stops being {'HH_HL' if up else 'LH_LL'}"
            f" (new confirmed {'lower low' if up else 'higher high'})",
            f"ADX(1h) falls below {p.adx_trend}",
            f"setup older than {p.horizon_bars} bars of 5m",
        ]
        if setup is None:
            evidence.append(ev("setup", None, "levels too close for a valid setup: direction only"))
        evidence.append(ev("decision", side, "1h trend confirmed by 5m"))
        return self.output(
            snap,
            Status.OK,
            Direction.BULLISH if up else Direction.BEARISH,
            float(np.round(strength, 4)),
            regime,
            setup,
            evidence,
            invalid,
        )
