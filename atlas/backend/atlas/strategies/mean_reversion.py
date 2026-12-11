"""Strategy 2 - Mean Reversion.

Looks for a statistically large deviation of the 5-minute close from fair value (session VWAP,
measured in VWAP standard deviations, and the Bollinger z-score), and only acts on it when the market
is in a regime where reversion is plausible:
  * no trend on 1h (ADX below threshold);
  * 5m returns not significantly persistent (variance ratio not > 1 at p < 0.05);
  * the deviation from VWAP has a finite Ornstein-Uhlenbeck half-life (a measured pull to the mean).
A deviation that comes with a volume anomaly AND a close beyond the recent range is treated as a
possible structural breakout, not as a reversion opportunity: NEUTRAL, with the reason.

Setup: enter near the current price; invalid beyond the extreme of the deviation; first target the
VWAP (fair value), second the far side of VWAP by half the deviation.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from atlas.analysis import indicators as ind
from atlas.analysis import stats as st

from .common import clip01, finite, last, make_setup, volume_z
from .contracts import BaseStrategy, Direction, MarketSnapshot, Status, ev


@dataclass(frozen=True)
class MeanReversionParams:
    boll_n: int = 20
    z_entry: float = 2.0  # deviation in VWAP std and Bollinger z needed
    adx_max_1h: float = 20.0
    vr_q: int = 6
    vr_lookback: int = 600
    hl_lookback: int = 300
    hl_max_bars: float = 60.0
    range_n: int = 48
    volume_z_break: float = 3.0
    horizon_bars: int = 24


class MeanReversion(BaseStrategy):
    name = "mean_reversion"
    version = "1.0"
    Params = MeanReversionParams
    needs = {"5m": 400, "1h": 60}

    def _evaluate(self, snap: MarketSnapshot):
        p: MeanReversionParams = self.params
        m5, h1 = snap.bars["5m"], snap.bars["1h"]
        close = last(m5.close)
        vw = ind.session_vwap(m5.high, m5.low, m5.close, m5.volume, m5.trading_date)
        vwap, vsd = last(vw.vwap), last(vw.std)
        dev_vwap = (close - vwap) / vsd if vsd > 0 else float("nan")
        bz = last(ind.zscore(m5.close, p.boll_n))
        a5 = last(ind.atr(m5.high, m5.low, m5.close, 14))
        adx1h = last(ind.adx(h1.high, h1.low, h1.close, 14).adx)
        rets = ind.log_returns(m5.close)[-p.vr_lookback :]
        vr = st.variance_ratio(rets, p.vr_q)
        dev_series = (m5.close - vw.vwap)[-p.hl_lookback :]
        hl = st.ou_half_life(dev_series)
        vz = volume_z(m5)
        evidence = [
            ev("deviation_vwap_sd", dev_vwap, "close - session VWAP, in VWAP standard deviations"),
            ev("bollinger_z", bz, f"n={p.boll_n}"),
            ev("adx_1h", adx1h, f"reversion needs < {p.adx_max_1h}"),
            ev(
                "variance_ratio_5m",
                {"vr": round(vr.vr, 3), "z": round(vr.z, 2), "p": round(vr.p, 4), "q": vr.q},
                "> 1 with p < 0.05 = persistent returns (trend), against reversion",
            ),
            ev("half_life_bars", hl.half_life, f"OU on close-VWAP, t={hl.t:.2f}"),
            ev("volume_z", vz),
        ]
        if not finite(dev_vwap, bz, a5, adx1h):
            return self.output(snap, Status.INSUFFICIENT_DATA, evidence=evidence + [ev("indicators", None, "warm-up")])

        persistent = finite(vr.p) and vr.vr > 1 and vr.p < 0.05
        trending = adx1h >= p.adx_max_1h
        no_pull = not finite(hl.half_life) or hl.half_life > p.hl_max_bars or not (hl.t < -2)
        regime = "trending" if trending or persistent else "mean_reverting" if not no_pull else "undetermined"

        low_side = dev_vwap <= -p.z_entry and bz <= -p.z_entry
        high_side = dev_vwap >= p.z_entry and bz >= p.z_entry
        if not (low_side or high_side):
            return self.output(
                snap,
                Status.OK,
                regime=regime,
                evidence=evidence + [ev("decision", "neutral", "no significant deviation")],
            )
        blockers = []
        if trending:
            blockers.append("1h is trending")
        if persistent:
            blockers.append("5m returns are significantly persistent")
        if no_pull:
            blockers.append("no measured pull to VWAP (half-life missing, too long or not significant)")
        rng_hi = last(ind.prior_high(m5.high, p.range_n))
        rng_lo = last(ind.prior_low(m5.low, p.range_n))
        breaking = (close > rng_hi if high_side else close < rng_lo) and vz == vz and vz >= p.volume_z_break
        if breaking:
            blockers.append("volume anomaly with a close outside the recent range: possible structural breakout")
        if blockers:
            return self.output(
                snap, Status.OK, regime=regime, evidence=evidence + [ev("decision", "neutral", "; ".join(blockers))]
            )

        side = "long" if low_side else "short"
        k = min(abs(dev_vwap), abs(bz))
        strength = 0.6 * clip01((k - p.z_entry) / 2.0 + 0.3) + 0.4 * clip01(1.0 - hl.half_life / p.hl_max_bars)
        recent = m5.tail(3)
        if side == "long":
            inv = float(np.min(recent.low)) - 0.5 * a5
            targets = [vwap, vwap + 0.5 * (vwap - close)]
            lo, hi = close - 0.25 * a5, close
        else:
            inv = float(np.max(recent.high)) + 0.5 * a5
            targets = [vwap, vwap - 0.5 * (close - vwap)]
            lo, hi = close, close + 0.25 * a5
        setup = make_setup(side, snap.tick_size, lo, hi, inv, targets, "5m", p.horizon_bars)
        if setup is None:
            return self.output(
                snap,
                Status.OK,
                regime=regime,
                evidence=evidence + [ev("decision", "neutral", "levels too close to form a valid setup")],
            )
        if setup.reward_risk() < 1.0:
            strength *= 0.5
            evidence.append(ev("reward_risk_t1", setup.reward_risk(), "below 1: strength halved"))
        invalid = [
            f"price {'below' if side == 'long' else 'above'} {setup.invalidation}",
            "1h starts trending (ADX above threshold) or 5m returns become persistent",
            "the deviation extends with a volume anomaly beyond the recent range",
            f"not back to VWAP within {p.horizon_bars} bars of 5m",
        ]
        evidence.append(ev("decision", side, "significant deviation in a non-trending, mean-reverting regime"))
        return self.output(
            snap,
            Status.OK,
            Direction.BULLISH if side == "long" else Direction.BEARISH,
            strength,
            regime,
            setup,
            evidence,
            invalid,
        )
