"""Strategy 4 - Liquidity & Order Flow.

What bars CAN show: where resting stops are likely (prior-day high/low, confirmed swing highs/lows),
whether price ran those stops and rejected them (a sweep: traded beyond the level, closed back,
on above-average volume), and where the market accepted value (bar-built volume profile: POC,
value area high/low of the previous trading date; session VWAP).

What bars CANNOT show, and is therefore reported as unavailable rather than estimated: aggressor-side
volume (delta, cumulative delta), absorption, bid/ask imbalances, footprint and DOM changes. The
current historical feed (Massive 1-minute aggregates) has no trade side and no book, so this strategy
always reports status PARTIAL. DOM liquidity, when a feed provides it, is displayed liquidity, never
treated as executable.

Decisions:
  * sweep of a liquidity HIGH rejected (close back below) -> bearish; of a LOW -> bullish;
  * otherwise acceptance outside the previous value area (two closes beyond VAH/VAL) -> in that
    direction (the auction is looking for new value);
  * inside value, or no level involved -> NEUTRAL (balanced auction).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from atlas.analysis import indicators as ind
from atlas.analysis.profile import volume_profile

from .common import clip01, finite, last, make_setup, r_targets, volume_z
from .contracts import BaseStrategy, Direction, MarketSnapshot, Status, ev

UNAVAILABLE = ("delta", "cumulative_delta", "absorption", "bid_ask_imbalance", "footprint", "dom_changes")


@dataclass(frozen=True)
class LiquidityParams:
    pivot_k: int = 3
    sweep_lookback: int = 2  # last N closed bars may hold the sweep
    min_sweep_volume_z: float = 1.0
    acceptance_closes: int = 2
    fresh_bars: int = 6  # acceptance counts only if a close inside value happened in the bars just before
    horizon_bars: int = 24


class LiquidityOrderFlow(BaseStrategy):
    name = "liquidity_order_flow"
    version = "1.0"
    Params = LiquidityParams
    needs = {"5m": 300}

    def _evaluate(self, snap: MarketSnapshot):
        p: LiquidityParams = self.params
        m5 = snap.bars["5m"]
        tick = float(snap.tick_size)
        evidence = [
            ev(name, None, "data_unavailable: the feed has no aggressor side / order book") for name in UNAVAILABLE
        ]
        if snap.orderflow is not None:
            evidence.append(ev("orderflow_inputs", "provided", "not used yet: the order-flow module is phase 4"))

        days = np.unique(m5.trading_date)
        if len(days) < 2:
            return self.output(
                snap,
                Status.INSUFFICIENT_DATA,
                evidence=evidence + [ev("sessions", len(days), "needs a previous trading date")],
            )
        today, prev = days[-1], days[-2]
        pm = m5.trading_date == prev
        prof = volume_profile(m5.high[pm], m5.low[pm], m5.volume[pm], tick)
        pdh, pdl = float(m5.high[pm].max()), float(m5.low[pm].min())
        a5 = last(ind.atr(m5.high, m5.low, m5.close, 14))
        vw = last(ind.session_vwap(m5.high, m5.low, m5.close, m5.volume, m5.trading_date).vwap)
        if prof is None or not finite(a5, vw):
            return self.output(
                snap,
                Status.INSUFFICIENT_DATA,
                evidence=evidence + [ev("profile", None, "no volume on the previous date")],
            )
        evidence += [
            ev(
                "previous_day",
                {"high": pdh, "low": pdl, "poc": prof.poc, "vah": prof.vah, "val": prof.val},
                "bar-built volume profile (volume spread evenly over each bar's range)",
            ),
            ev("session_vwap", vw),
        ]

        piv = ind.swing_pivots(m5.high, m5.low, p.pivot_k)
        swing_hi = [x.price for x in piv if x.kind == "high"][-3:]
        swing_lo = [x.price for x in piv if x.kind == "low"][-3:]
        highs = sorted({pdh, *swing_hi})
        lows = sorted({pdl, *swing_lo})

        n = len(m5)
        vz_all = [volume_z(m5.head(n - j)) for j in range(p.sweep_lookback)]
        sweep = None
        for j in range(p.sweep_lookback):  # newest first
            i = n - 1 - j
            if m5.trading_date[i] != today:
                break
            vz = vz_all[j]
            # levels must have existed before bar i: pivots confirmed before i, previous-day levels
            known_hi = [lv for lv in highs if lv == pdh or any(x.price == lv and x.confirmed_at < i for x in piv)]
            known_lo = [lv for lv in lows if lv == pdl or any(x.price == lv and x.confirmed_at < i for x in piv)]
            above = [lv for lv in known_hi if m5.high[i] >= lv + tick and m5.close[i] < lv]
            below = [lv for lv in known_lo if m5.low[i] <= lv - tick and m5.close[i] > lv]
            if vz == vz and vz >= p.min_sweep_volume_z:
                if above and not below:
                    sweep = ("short", max(above), i, vz)
                elif below and not above:
                    sweep = ("long", min(below), i, vz)
            if sweep:
                break

        close = last(m5.close)
        if sweep:
            side, level, i, vz = sweep
            extreme = float(m5.high[i]) if side == "short" else float(m5.low[i])
            evidence += [
                ev(
                    "liquidity_sweep",
                    {
                        "side_swept": "highs" if side == "short" else "lows",
                        "level": level,
                        "extreme": extreme,
                        "bars_ago": n - 1 - i,
                    },
                    "traded beyond the level and closed back on above-average volume",
                ),
                ev("sweep_volume_z", vz),
            ]
            if side == "short":
                lo_e, hi_e = close, max(close, min(level, close + 0.5 * a5))
                inv = extreme + 0.25 * a5
                cands = sorted({vw, prof.poc, *[lv for lv in lows]}, reverse=True)
                targets = [t for t in cands if t < lo_e - a5 * 0.25][:2]
            else:
                lo_e, hi_e = min(close, max(level, close - 0.5 * a5)), close
                inv = extreme - 0.25 * a5
                cands = sorted({vw, prof.poc, *[lv for lv in highs]})
                targets = [t for t in cands if t > hi_e + a5 * 0.25][:2]
            if not targets:
                targets = r_targets(side, (lo_e + hi_e) / 2, inv)
            setup = make_setup(side, snap.tick_size, lo_e, hi_e, inv, targets, "5m", p.horizon_bars)
            if setup is None:
                return self.output(
                    snap,
                    Status.PARTIAL,
                    regime="stop_run",
                    evidence=evidence
                    + [ev("decision", "neutral", "sweep found but levels too close for a valid setup")],
                )
            strength = 0.5 * clip01(vz / 3.0) + 0.5 * clip01(abs(extreme - level) / a5)
            invalid = [
                f"price {'above' if side == 'short' else 'below'} {setup.invalidation} (beyond the sweep extreme)",
                f"acceptance beyond the swept level {level} (two closes)",
                f"no move away from the level within {p.horizon_bars} bars of 5m",
            ]
            evidence.append(ev("decision", side, "stop run rejected"))
            d = Direction.BEARISH if side == "short" else Direction.BULLISH
            return self.output(snap, Status.PARTIAL, d, strength, "stop_run", setup, evidence, invalid)

        k = p.acceptance_closes
        closes = m5.close[-k:]
        same_day = bool(np.all(m5.trading_date[-k:] == today))
        above_va = same_day and bool(np.all(closes > prof.vah))
        below_va = same_day and bool(np.all(closes < prof.val))
        before = m5.close[-(k + p.fresh_bars) : -k]
        before_today = m5.trading_date[-(k + p.fresh_bars) : -k] == today
        fresh = bool(np.any(before_today & (before >= prof.val) & (before <= prof.vah)))
        if (above_va or below_va) and not fresh:
            evidence.append(ev("auction", "outside the previous value area for a while"))
            return self.output(
                snap,
                Status.PARTIAL,
                regime="imbalance",
                evidence=evidence + [ev("decision", "neutral", "no fresh acceptance: price left value earlier")],
            )
        if not (above_va or below_va):
            where = "inside" if prof.val <= close <= prof.vah else "probing outside"
            evidence.append(ev("auction", where + " the previous value area"))
            return self.output(
                snap,
                Status.PARTIAL,
                regime="balance",
                evidence=evidence + [ev("decision", "neutral", "no sweep and no acceptance outside value")],
            )
        side = "long" if above_va else "short"
        edge = prof.vah if above_va else prof.val
        # entry near the price (at most 0.5 ATR away, never back inside value); the idea is wrong once
        # the auction is back inside the previous value area (0.5 ATR beyond the edge)
        if side == "long":
            lo_e, hi_e, inv = max(edge, close - 0.5 * a5), close, edge - 0.5 * a5
        else:
            lo_e, hi_e, inv = close, min(edge, close + 0.5 * a5), edge + 0.5 * a5
        setup = make_setup(
            side,
            snap.tick_size,
            lo_e,
            hi_e,
            inv,
            r_targets(side, (lo_e + hi_e) / 2, inv, (1.0, 2.0)),
            "5m",
            p.horizon_bars,
        )
        evidence.append(ev("auction", f"accepted {'above VAH' if above_va else 'below VAL'} ({k} closes)"))
        if setup is None:
            return self.output(
                snap,
                Status.PARTIAL,
                regime="imbalance",
                evidence=evidence + [ev("decision", "neutral", "levels too close for a valid setup")],
            )
        dist = abs(close - edge) / a5
        strength = 0.4 * clip01(dist) + 0.3
        invalid = [
            f"back inside value: price {'below' if side == 'long' else 'above'} {setup.invalidation}",
            f"no continuation within {p.horizon_bars} bars of 5m",
        ]
        evidence.append(ev("decision", side, "auction accepted outside the previous value area"))
        d = Direction.BULLISH if side == "long" else Direction.BEARISH
        return self.output(snap, Status.PARTIAL, d, strength, "imbalance", setup, evidence, invalid)
