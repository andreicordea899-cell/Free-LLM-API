"""Strategy 3 - Breakout.

1. A consolidation must exist BEFORE the breakout: over the last `range_n` closed 5m bars (current
   bar excluded) the range is narrow relative to volatility and volatility has contracted
   (ATR14 / ATR100 below a threshold, or Bollinger width in the low percentiles of its history).
2. A breakout is a CLOSE beyond the range boundary with expansion: the bar's true range above
   `expansion_atr` ATRs and volume above `volume_mult` times its average.
3. A failed breakout (traded beyond the boundary within the last bars but closed back inside) is
   reported and gives NEUTRAL here: reversals after stop runs belong to Liquidity & Order Flow.
4. A retest (breakout in the last bars, price back at the boundary and holding) keeps the idea alive.

Setup: entry between the boundary and the close; invalid at the middle of the range (a genuine
breakout should not fall back into the middle of its range); targets the measured move (1x and 2x
the range height from the boundary).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from atlas.analysis import indicators as ind

from .common import clip01, finite, make_setup
from .contracts import BaseStrategy, Direction, MarketSnapshot, Status, ev


@dataclass(frozen=True)
class BreakoutParams:
    range_n: int = 36  # 3 hours of 5m bars
    max_range_atr: float = 6.0  # range height / ATR14 must be below this
    contraction: float = 0.85  # ATR14 / ATR100 below this, or ...
    width_pct: float = 25.0  # ... Bollinger width below this percentile of the last `width_lookback` bars
    width_lookback: int = 500
    expansion_atr: float = 1.2
    volume_mult: float = 1.5
    retest_bars: int = 6
    horizon_bars: int = 36


class Breakout(BaseStrategy):
    name = "breakout"
    version = "1.0"
    Params = BreakoutParams
    needs = {"5m": 300}

    def _evaluate(self, snap: MarketSnapshot):
        p: BreakoutParams = self.params
        m5 = snap.bars["5m"]
        h, lo, c, v = m5.high, m5.low, m5.close, m5.volume
        a14 = ind.atr(h, lo, c, 14)
        a100 = ind.atr(h, lo, c, 100)
        width = ind.bollinger(c, 20).width
        evidence = []

        def consolidation_before(i: int) -> tuple[bool, float, float, dict]:
            """Range of the `range_n` bars before bar i, and whether it was a consolidation."""
            if i - p.range_n < 0:
                return False, float("nan"), float("nan"), {}
            top = float(np.max(h[i - p.range_n : i]))
            bot = float(np.min(lo[i - p.range_n : i]))
            atr_i = float(a14[i - 1])
            ratio = float(a14[i - 1] / a100[i - 1]) if a100[i - 1] > 0 else float("nan")
            hist = width[max(0, i - p.width_lookback) : i]
            hist = hist[~np.isnan(hist)]
            pct = (
                float(np.mean(hist <= width[i - 1]) * 100)
                if len(hist) > 50 and width[i - 1] == width[i - 1]
                else float("nan")
            )
            tight = atr_i > 0 and (top - bot) / atr_i <= p.max_range_atr
            contracted = (ratio == ratio and ratio < p.contraction) or (pct == pct and pct <= p.width_pct)
            info = {
                "top": top,
                "bottom": bot,
                "height_atr": round((top - bot) / atr_i, 2) if atr_i > 0 else None,
                "atr14_atr100": round(ratio, 3) if ratio == ratio else None,
                "width_percentile": round(pct, 1) if pct == pct else None,
            }
            return bool(tight and contracted), top, bot, info

        n = len(c)
        a_now = float(a14[-1])
        if not finite(a_now, float(a100[-1])):
            return self.output(snap, Status.INSUFFICIENT_DATA, evidence=[ev("indicators", None, "warm-up")])

        # most recent breakout among the last `retest_bars` bars (including the last closed bar)
        found = None
        for i in range(n - 1, max(n - 1 - p.retest_bars, p.range_n) - 1, -1):
            ok, top, bot, info = consolidation_before(i)
            if not ok:
                continue
            tr = max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1]))
            vavg = float(np.mean(v[i - 20 : i])) if i >= 20 else float("nan")
            expansion = a14[i - 1] > 0 and tr >= p.expansion_atr * a14[i - 1]
            vol_ok = vavg > 0 and v[i] >= p.volume_mult * vavg
            if c[i] > top and expansion and vol_ok:
                found = ("long", i, top, bot, info, tr / a14[i - 1], v[i] / vavg)
                break
            if c[i] < bot and expansion and vol_ok:
                found = ("short", i, top, bot, info, tr / a14[i - 1], v[i] / vavg)
                break

        ok_now, top_now, bot_now, info_now = consolidation_before(n - 1)
        evidence.append(ev("range_before_last_bar", info_now, "consolidation" if ok_now else "no consolidation"))
        if found is None:
            # failed breakout: the last bar traded beyond a consolidation boundary but closed inside
            if ok_now and (h[-1] > top_now or lo[-1] < bot_now) and bot_now <= c[-1] <= top_now:
                side = "above" if h[-1] > top_now else "below"
                evidence.append(ev("failed_breakout", side, "traded beyond the range and closed back inside"))
                return self.output(
                    snap,
                    Status.OK,
                    regime="range",
                    evidence=evidence + [ev("decision", "neutral", f"failed breakout {side} the range")],
                )
            regime = "compression" if ok_now else "no_range"
            return self.output(
                snap, Status.OK, regime=regime, evidence=evidence + [ev("decision", "neutral", "no confirmed breakout")]
            )

        side, i, top, bot, info, exp_ratio, vol_ratio = found
        age = n - 1 - i
        evidence += [
            ev("breakout", side, f"close beyond the range {age} bar(s) ago"),
            ev("range", info),
            ev("expansion_tr_atr", float(exp_ratio)),
            ev("volume_ratio", float(vol_ratio)),
        ]
        close = float(c[-1])
        mid = (top + bot) / 2
        height = top - bot
        if side == "long":
            if close <= top:  # back at / inside the boundary after the breakout
                if close < mid or lo[-1] < top - 0.5 * a_now:
                    return self.output(
                        snap,
                        Status.OK,
                        regime="range",
                        evidence=evidence + [ev("decision", "neutral", "breakout failed: back inside the range")],
                    )
                evidence.append(ev("retest", "holding", "price back at the boundary, above the range middle"))
            lo_e, hi_e = top, max(top, min(close, top + 0.5 * a_now))
            targets = [top + height, top + 2 * height]
        else:
            if close >= bot:
                if close > mid or h[-1] > bot + 0.5 * a_now:
                    return self.output(
                        snap,
                        Status.OK,
                        regime="range",
                        evidence=evidence + [ev("decision", "neutral", "breakout failed: back inside the range")],
                    )
                evidence.append(ev("retest", "holding", "price back at the boundary, below the range middle"))
            lo_e, hi_e = min(bot, max(close, bot - 0.5 * a_now)), bot
            targets = [bot - height, bot - 2 * height]
        setup = make_setup(side, snap.tick_size, lo_e, hi_e, mid, targets, "5m", p.horizon_bars)
        if setup is None:
            return self.output(
                snap,
                Status.OK,
                regime="breakout",
                evidence=evidence + [ev("decision", "neutral", "levels too close to form a valid setup")],
            )
        strength = (
            0.35 * clip01((exp_ratio - p.expansion_atr) / 1.5 + 0.3)
            + 0.35 * clip01((vol_ratio - p.volume_mult) / 2.0 + 0.3)
            + 0.3 * clip01(1.0 - age / (p.retest_bars + 1))
        )
        invalid = [
            f"price {'below' if side == 'long' else 'above'} {setup.invalidation} (middle of the range)",
            "a close back inside the range followed by a close beyond the opposite half",
            f"no follow-through within {p.horizon_bars} bars of 5m",
        ]
        evidence.append(ev("decision", side, "breakout from a measured consolidation, with expansion and volume"))
        return self.output(
            snap,
            Status.OK,
            Direction.BULLISH if side == "long" else Direction.BEARISH,
            strength,
            "breakout",
            setup,
            evidence,
            invalid,
        )
