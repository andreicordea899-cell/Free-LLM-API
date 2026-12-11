"""Strategy 5 - Statistical Momentum.

A move is treated as momentum only when it is statistically distinguishable from noise and the
recent history of the instrument says momentum persists:
  * volatility-adjusted momentum: the sum of the last `mom_n` 1h log returns divided by
    (realised volatility * sqrt(mom_n)) - a z-like statistic, |z| >= `z_min`;
  * the regression slope of log price over `reg_n` hours agrees in sign with t-stat |t| >= `t_min`;
  * persistence regime: variance ratio of 1h returns over `vr_lookback` hours. Significantly < 1
    (anti-persistent) blocks momentum; significantly > 1 strengthens it;
  * stability (out-of-sample check inside the window): the variance ratio on the first and second
    half of the lookback must not contradict each other significantly;
  * robustness: momentum recomputed without MAD outliers must stay significant (same sign,
    |z| >= z_min) - a move made of one outlier bar is not momentum;
  * acceleration (change of ROC) is reported, not required.
Fourier (Fisher's g test) and Haar wavelet energy are computed on the detrended 1h closes and
reported ONLY as evidence; they do not drive the direction (a cycle must also be significant at
p < 0.01 to be mentioned as one).

Setup on 1h volatility: entry near the price, invalid 2 ATR(1h) away, targets 2 and 4 ATR(1h).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from atlas.analysis import indicators as ind
from atlas.analysis import stats as st

from .common import clip01, finite, last, make_setup
from .contracts import BaseStrategy, Direction, MarketSnapshot, Status, ev


@dataclass(frozen=True)
class MomentumParams:
    mom_n: int = 24
    vol_n: int = 120
    reg_n: int = 48
    z_min: float = 2.0
    t_min: float = 2.0
    vr_q: int = 4
    vr_lookback: int = 480
    vr_alpha: float = 0.05
    cycle_alpha: float = 0.01
    stop_atr: float = 2.0
    horizon_bars: int = 24  # hours


class StatisticalMomentum(BaseStrategy):
    name = "statistical_momentum"
    version = "1.0"
    Params = MomentumParams
    needs = {"1h": 500, "5m": 50}

    def _evaluate(self, snap: MarketSnapshot):
        p: MomentumParams = self.params
        h1 = snap.bars["1h"]
        c = h1.close
        r = ind.log_returns(c)
        recent = r[-p.mom_n :]
        vol = float(np.nanstd(r[-p.vol_n - p.mom_n : -p.mom_n], ddof=1))
        z = float(np.nansum(recent) / (vol * math.sqrt(p.mom_n))) if vol > 0 else float("nan")
        reg = ind.rolling_regression(np.log(c), p.reg_n)
        t = last(reg.tstat)
        hist = r[-p.vr_lookback :]
        vr = st.variance_ratio(hist, p.vr_q)
        half = len(hist) // 2
        vr1, vr2 = st.variance_ratio(hist[:half], p.vr_q), st.variance_ratio(hist[half:], p.vr_q)
        mask = st.mad_outliers(recent)
        clean = np.where(mask, 0.0, recent)
        z_clean = float(np.nansum(clean) / (vol * math.sqrt(p.mom_n))) if vol > 0 else float("nan")
        roc = ind.roc(c, 12)
        accel = last(roc) - float(roc[-13]) if len(roc) > 13 else float("nan")
        sk, ku = st.skew_kurt(hist)
        detr = np.log(c[-256:])
        cyc = st.fisher_g_test(detr)
        haar = st.haar_energy(np.diff(np.log(c[-257:])), levels=5)
        a1 = last(ind.atr(h1.high, h1.low, h1.close, 14))
        evidence = [
            ev("vol_adjusted_momentum_z", z, f"sum of {p.mom_n} 1h log returns / (sigma * sqrt(n))"),
            ev("regression_t_log_price", t, f"{p.reg_n} hours"),
            ev(
                "variance_ratio_1h",
                {"vr": round(vr.vr, 3), "z": round(vr.z, 2), "p": round(vr.p, 4)},
                f"q={p.vr_q}, last {len(hist)} hours",
            ),
            ev(
                "variance_ratio_halves",
                {"first": round(vr1.vr, 3), "second": round(vr2.vr, 3)},
                "stability of the persistence regime",
            ),
            ev("momentum_without_outliers_z", z_clean, f"{int(mask.sum())} MAD outlier(s) removed"),
            ev("acceleration_roc12", accel),
            ev("distribution", {"skew": round(sk, 3), "excess_kurtosis": round(ku, 3)}),
            ev(
                "fourier_cycle",
                {"period_h": round(cyc.period_bars, 1), "p": round(cyc.p, 4)},
                "significant cycle" if cyc.p < p.cycle_alpha else "not distinguishable from noise: not used",
            ),
            ev(
                "haar_energy",
                [round(x, 3) for x in haar],
                "share of variance per scale, finest first; descriptive only",
            ),
        ]
        if not finite(z, t, a1, z_clean):
            return self.output(snap, Status.INSUFFICIENT_DATA, evidence=evidence + [ev("indicators", None, "warm-up")])

        anti = finite(vr.p) and vr.vr < 1 and vr.p < p.vr_alpha
        persistent = finite(vr.p) and vr.vr > 1 and vr.p < p.vr_alpha
        unstable = (
            finite(vr1.vr, vr2.vr, vr1.p, vr2.p) and (vr1.vr - 1) * (vr2.vr - 1) < 0 and min(vr1.p, vr2.p) < p.vr_alpha
        )
        regime = "anti_persistent" if anti else "persistent" if persistent else "random_walk_like"
        if unstable:
            regime += "_unstable"
        if abs(z) < p.z_min or abs(t) < p.t_min or np.sign(z) != np.sign(t):
            return self.output(
                snap,
                Status.OK,
                regime=regime,
                evidence=evidence + [ev("decision", "neutral", "momentum not significant")],
            )
        blockers = []
        if anti:
            blockers.append("returns are significantly anti-persistent")
        if unstable:
            blockers.append("persistence regime changed between the two halves of the window")
        if np.sign(z_clean) != np.sign(z) or abs(z_clean) < p.z_min:
            blockers.append("the move depends on outlier bars")
        if blockers:
            return self.output(
                snap, Status.OK, regime=regime, evidence=evidence + [ev("decision", "neutral", "; ".join(blockers))]
            )

        side = "long" if z > 0 else "short"
        strength = 0.5 * clip01((abs(z) - p.z_min) / 2.0 + 0.25) + 0.3 * clip01((abs(t) - p.t_min) / 4.0 + 0.25)
        strength += 0.2 if persistent else 0.0
        close = last(snap.bars["5m"].close)
        sign = 1 if side == "long" else -1
        lo_e, hi_e = sorted((close, close - sign * 0.25 * a1))
        inv = close - sign * p.stop_atr * a1
        setup = make_setup(
            side, snap.tick_size, lo_e, hi_e, inv, [close + sign * 2 * a1, close + sign * 4 * a1], "1h", p.horizon_bars
        )
        if setup is None:
            return self.output(
                snap, Status.OK, regime=regime, evidence=evidence + [ev("decision", "neutral", "no valid setup")]
            )
        invalid = [
            f"price {'below' if side == 'long' else 'above'} {setup.invalidation} ({p.stop_atr} ATR of 1h)",
            f"vol-adjusted momentum back under |z| = {p.z_min}",
            "variance ratio turns significantly below 1 (anti-persistent)",
            f"setup older than {p.horizon_bars} hours",
        ]
        evidence.append(ev("decision", side, "significant, robust momentum in a non-anti-persistent regime"))
        d = Direction.BULLISH if side == "long" else Direction.BEARISH
        return self.output(snap, Status.OK, d, strength, regime, setup, evidence, invalid)
