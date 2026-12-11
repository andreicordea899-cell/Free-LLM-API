"""Indicators and statistics: published reference values, independent loop implementations,
causality (no look-ahead) and edge cases."""

import math

import numpy as np
import pytest

from atlas.analysis import indicators as ind
from atlas.analysis import stats as st

# Wilder RSI example data (14 periods) as reproduced by StockCharts' "RSI" ChartSchool article.
RSI_CLOSES = [
    44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28,
    46.00, 46.03, 46.41, 46.22, 45.64,
]  # fmt: skip


def _rng(seed=7):
    return np.random.default_rng(seed)


def _ohlc(n=300, seed=7):
    r = _rng(seed)
    c = 100 + np.cumsum(r.normal(0, 1, n))
    h = c + np.abs(r.normal(0, 0.6, n))
    lo = c - np.abs(r.normal(0, 0.6, n))
    o = np.concatenate(([c[0]], c[:-1]))
    h, lo = np.maximum.reduce([h, o, c]), np.minimum.reduce([lo, o, c])
    v = r.integers(100, 1000, n).astype(float)
    return o, h, lo, c, v


# --- reference values -----------------------------------------------------------------------------
def test_rsi_matches_wilders_published_example():
    # first RSI (bar 15) by hand: avg gain 0.2385714, avg loss 0.0995714 -> 70.4641 (StockCharts 70.53
    # rounds the averages to 2 decimals); then Wilder smoothing.
    r = ind.rsi(RSI_CLOSES, 14)
    assert np.all(np.isnan(r[:14]))
    assert r[14] == pytest.approx(70.4641, abs=1e-3)
    d = np.diff(RSI_CLOSES)
    ag, al = np.mean(np.clip(d[:14], 0, None)), np.mean(np.clip(-d[:14], 0, None))
    for i in range(14, len(d)):
        ag, al = (ag * 13 + max(d[i], 0)) / 14, (al * 13 + max(-d[i], 0)) / 14
        assert r[i + 1] == pytest.approx(100 - 100 / (1 + ag / al), abs=1e-9)


def test_rsi_extremes():
    assert ind.rsi(np.arange(30.0), 14)[-1] == 100.0
    assert ind.rsi(np.full(30, 5.0), 14)[-1] == 50.0


def test_sma_ema_against_loops():
    x = _rng().normal(size=60).cumsum()
    s, e = ind.sma(x, 10), ind.ema(x, 10)
    for i in range(9, 60):
        assert s[i] == pytest.approx(x[i - 9 : i + 1].mean())
    v = x[:10].mean()
    assert e[9] == pytest.approx(v)
    for i in range(10, 60):
        v = v + 2 / 11 * (x[i] - v)
        assert e[i] == pytest.approx(v)
    assert np.isnan(s[8]) and np.isnan(e[8])


def test_atr_and_adx_against_wilder_loops():
    _, h, lo, c, _ = _ohlc(120)
    n = 14
    tr = [h[0] - lo[0]] + [max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])) for i in range(1, 120)]
    a = ind.atr(h, lo, c, n)
    v = np.mean(tr[:n])
    assert a[n - 1] == pytest.approx(v)
    for i in range(n, 120):
        v = (v * (n - 1) + tr[i]) / n
        assert a[i] == pytest.approx(v)

    # ADX, Wilder's original formulation with running SUMS
    pdm, mdm, trs = [], [], []
    for i in range(1, 120):
        up, dn = h[i] - h[i - 1], lo[i - 1] - lo[i]
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
        trs.append(tr[i])
    s_tr, s_p, s_m = sum(trs[:n]), sum(pdm[:n]), sum(mdm[:n])
    dxs, pdis = [], []
    for i in range(n - 1, len(trs)):
        if i >= n:
            s_tr, s_p, s_m = s_tr - s_tr / n + trs[i], s_p - s_p / n + pdm[i], s_m - s_m / n + mdm[i]
        pdi, mdi = 100 * s_p / s_tr, 100 * s_m / s_tr
        pdis.append(pdi)
        dxs.append(100 * abs(pdi - mdi) / (pdi + mdi))
    res = ind.adx(h, lo, c, n)
    assert res.plus_di[n] == pytest.approx(pdis[0])
    adx_v = np.mean(dxs[:n])
    assert res.adx[2 * n - 1] == pytest.approx(adx_v)
    for k in range(n, len(dxs)):
        adx_v = (adx_v * (n - 1) + dxs[k]) / n
        assert res.adx[n + k] == pytest.approx(adx_v)
    assert np.isnan(res.adx[2 * n - 2])


def test_bollinger_uses_population_std_and_zscore():
    x = _rng().normal(size=50)
    b = ind.bollinger(x, 20, 2.0)
    w = x[30:50]
    assert b.upper[-1] == pytest.approx(w.mean() + 2 * w.std(ddof=0))
    assert ind.zscore(x, 20)[-1] == pytest.approx((x[-1] - w.mean()) / w.std(ddof=0))


def test_session_vwap_restarts_each_session():
    h = np.array([10, 11, 12, 20, 21.0])
    lo = np.array([9, 10, 11, 19, 20.0])
    c = np.array([9.5, 10.5, 11.5, 19.5, 20.5])
    v = np.array([1, 2, 3, 4, 0.0])
    s = np.array([1, 1, 1, 2, 2])
    r = ind.session_vwap(h, lo, c, v, s)
    tp = (h + lo + c) / 3
    assert r.vwap[2] == pytest.approx(np.sum(tp[:3] * v[:3]) / 6)
    assert r.vwap[3] == pytest.approx(tp[3]) and r.std[3] == 0
    assert r.vwap[4] == pytest.approx(tp[3])  # zero volume bar does not move VWAP


def test_regression_slope_and_t():
    y = 3.0 + 0.5 * np.arange(30)
    reg = ind.rolling_regression(y, 20)
    assert reg.slope[-1] == pytest.approx(0.5) and math.isinf(reg.tstat[-1]) and reg.r2[-1] == pytest.approx(1)
    noisy = y + _rng().normal(0, 1, 30)
    reg2 = ind.rolling_regression(noisy, 20)
    xs = np.arange(20)
    b, a = np.polyfit(xs, noisy[10:], 1)
    resid = noisy[10:] - (a + b * xs)
    se = math.sqrt(np.sum(resid**2) / 18 / np.sum((xs - xs.mean()) ** 2))
    assert reg2.slope[-1] == pytest.approx(b) and reg2.tstat[-1] == pytest.approx(b / se)


def test_prior_range_excludes_current_bar():
    h = np.array([1, 5, 3, 2, 9.0])
    assert np.isnan(ind.prior_high(h, 3)[2])
    assert ind.prior_high(h, 3)[3] == 5 and ind.prior_high(h, 3)[4] == 5
    assert ind.prior_low(h, 2)[4] == 2


def test_swing_pivots_are_known_only_after_confirmation():
    h = np.array([1, 2, 3, 9, 3, 2, 1, 1, 1.0])
    lo = h - 0.5
    assert [p for p in ind.swing_pivots(h, lo, 3, upto=5) if p.kind == "high"] == []
    piv = [p for p in ind.swing_pivots(h, lo, 3, upto=6) if p.kind == "high"]
    assert len(piv) == 1 and piv[0].index == 3 and piv[0].confirmed_at == 6 and piv[0].price == 9
    flat = np.ones(9)
    assert ind.swing_pivots(flat, flat, 2) == []  # ties are not pivots


def test_efficiency_ratio_bounds():
    assert ind.efficiency_ratio(np.arange(20.0), 10)[-1] == pytest.approx(1.0)
    zigzag = np.array([0, 1] * 10, dtype=float)
    assert ind.efficiency_ratio(zigzag, 10)[-1] == 0.0  # back where it started after 10 bars
    assert ind.efficiency_ratio(zigzag, 9)[-1] == pytest.approx(1 / 9)


# --- causality --------------------------------------------------------------------------------
CAUSAL = {
    "sma": lambda o, h, lo, c, v: ind.sma(c, 20),
    "ema": lambda o, h, lo, c, v: ind.ema(c, 20),
    "atr": lambda o, h, lo, c, v: ind.atr(h, lo, c, 14),
    "rsi": lambda o, h, lo, c, v: ind.rsi(c, 14),
    "adx": lambda o, h, lo, c, v: ind.adx(h, lo, c, 14).adx,
    "pdi": lambda o, h, lo, c, v: ind.adx(h, lo, c, 14).plus_di,
    "boll": lambda o, h, lo, c, v: ind.bollinger(c, 20).upper,
    "z": lambda o, h, lo, c, v: ind.zscore(c, 20),
    "roc": lambda o, h, lo, c, v: ind.roc(c, 10),
    "rv": lambda o, h, lo, c, v: ind.realized_vol(c, 20),
    "vwap": lambda o, h, lo, c, v: ind.session_vwap(h, lo, c, v, np.arange(len(c)) // 50).vwap,
    "reg": lambda o, h, lo, c, v: ind.rolling_regression(c, 20).tstat,
    "ph": lambda o, h, lo, c, v: ind.prior_high(h, 20),
    "er": lambda o, h, lo, c, v: ind.efficiency_ratio(c, 10),
}


@pytest.mark.parametrize("name", sorted(CAUSAL))
def test_indicator_does_not_look_ahead(name):
    o, h, lo, c, v = _ohlc(200)
    base = CAUSAL[name](o, h, lo, c, v)
    cut = 120
    r = _rng(99)
    h2, lo2, c2, v2 = h.copy(), lo.copy(), c.copy(), v.copy()
    c2[cut:] += r.normal(0, 20, 200 - cut)
    h2[cut:] = np.maximum(h2[cut:], c2[cut:]) + 5
    lo2[cut:] = np.minimum(lo2[cut:], c2[cut:]) - 5
    v2[cut:] *= 7
    changed = CAUSAL[name](o, h2, lo2, c2, v2)
    np.testing.assert_array_equal(base[:cut], changed[:cut])


def test_pivots_do_not_look_ahead():
    _, h, lo, _, _ = _ohlc(200)
    known = ind.swing_pivots(h, lo, 3, upto=120)
    h2 = h.copy()
    h2[121:] += 100
    assert ind.swing_pivots(h2, lo, 3, upto=120) == known
    assert all(p.confirmed_at <= 120 for p in known)


def test_short_inputs_give_nan_not_errors():
    for f in (lambda x: ind.sma(x, 5), lambda x: ind.ema(x, 5), lambda x: ind.rsi(x, 5), lambda x: ind.zscore(x, 5)):
        assert np.all(np.isnan(f(np.array([1.0, 2.0]))))
    assert np.all(np.isnan(ind.adx([1, 2], [0, 1], [0.5, 1.5], 14).adx))
    with pytest.raises(ValueError):
        ind.sma([1.0], 0)


# --- statistics -----------------------------------------------------------------------------
def test_t_distribution_against_known_quantiles():
    assert st.t_sf_two_sided(2.228, 10) == pytest.approx(0.05, abs=2e-4)  # t(0.975, 10)
    assert st.t_sf_two_sided(1.96, 1e6) == pytest.approx(0.05, abs=1e-4)
    assert st.t_sf_two_sided(0.0, 5) == pytest.approx(1.0)
    assert st.norm_sf(1.6448536) == pytest.approx(0.05, abs=1e-7)


def test_mean_test_detects_drift_but_not_noise():
    r = _rng(1)
    assert st.mean_test(r.normal(0, 1, 2000)).p_two_sided > 0.01
    assert st.mean_test(r.normal(0.2, 1, 2000)).p_two_sided < 1e-6


def test_skew_kurt_of_normal_sample():
    s, k = st.skew_kurt(_rng(2).normal(size=200_000))
    assert abs(s) < 0.02 and abs(k) < 0.05


def test_mad_outliers():
    x = np.r_[_rng(3).normal(0, 1, 200), 25.0]
    m = st.mad_outliers(x)
    assert m[-1] and m.sum() <= 3
    assert not st.mad_outliers(np.ones(10)).any()


def test_autocorr_band_and_ar1():
    r = _rng(4)
    noise = r.normal(size=5000)
    a = st.autocorr(noise, 1)
    assert abs(a.rho) < a.band95
    ar = np.zeros(5000)
    for i in range(1, 5000):
        ar[i] = 0.5 * ar[i - 1] + noise[i]
    assert st.autocorr(ar, 1).rho == pytest.approx(0.5, abs=0.05)


def test_variance_ratio_random_walk_vs_trending():
    r = _rng(5)
    rw = st.variance_ratio(r.normal(size=4000), 8)
    assert rw.vr == pytest.approx(1.0, abs=0.12) and rw.p > 0.01
    # under H0 the asymptotic variance of VR is 2(2q-1)(q-1)/(3q n): z must match it for i.i.d. data
    q, n = 8, 4000
    assert rw.z == pytest.approx((rw.vr - 1) / math.sqrt(2 * (2 * q - 1) * (q - 1) / (3 * q * n)), rel=0.15)
    hits = sum(st.variance_ratio(r.normal(size=1000), 4).p < 0.05 for _ in range(400))
    assert 8 <= hits <= 35  # about 5 % false rejections of a true random walk
    e = r.normal(size=4000)
    ar = np.zeros(4000)
    for i in range(1, 4000):
        ar[i] = 0.3 * ar[i - 1] + e[i]
    tr = st.variance_ratio(ar, 8)
    assert tr.vr > 1.3 and tr.p < 1e-6
    neg = st.variance_ratio(np.diff(e), 8)  # over-differenced noise: strongly mean reverting
    assert neg.vr < 0.5 and neg.p < 1e-6


def test_ou_half_life():
    r = _rng(6)
    x = np.zeros(5000)
    b = -0.1
    for i in range(1, 5000):
        x[i] = x[i - 1] + b * x[i - 1] + r.normal()
    hl = st.ou_half_life(x)
    assert hl.half_life == pytest.approx(-math.log(2) / math.log(1 + b), rel=0.2) and hl.t < -10
    assert math.isinf(st.ou_half_life(np.cumsum(np.ones(50))).half_life)


def test_hurst_aggregated_variance():
    r = _rng(8)
    assert st.hurst_aggvar(r.normal(size=8192)) == pytest.approx(0.5, abs=0.08)


def test_correlation_ci_and_break():
    r = _rng(9)
    x = r.normal(size=600)
    y = np.r_[x[:300] * 0.9 + r.normal(0, 0.3, 300), -x[300:] * 0.9 + r.normal(0, 0.3, 300)]
    ct = st.corr_test(x[:300], y[:300])
    assert ct.ci95[0] < ct.r < ct.ci95[1] and ct.r > 0.9
    br = st.corr_break(x, y, 300)
    assert br["before"] > 0.9 and br["after"] < -0.9 and br["p"] < 1e-10
    same = st.corr_break(x[:300], y[:300], 150)
    assert same["p"] > 0.01


def test_fisher_g_finds_a_real_cycle_and_not_noise():
    r = _rng(10)
    t = np.arange(512)
    cyc = st.fisher_g_test(np.sin(2 * np.pi * t / 32) * 2 + r.normal(0, 1, 512))
    assert cyc.period_bars == pytest.approx(32, rel=0.05) and cyc.p < 1e-10
    assert st.fisher_g_test(r.normal(size=512)).p > 0.01


def test_haar_energy_shares():
    r = _rng(11)
    e = st.haar_energy(r.normal(size=4096), levels=5)
    assert e[0] == pytest.approx(0.5, abs=0.05) and e[1] == pytest.approx(0.25, abs=0.04)
    trend = st.haar_energy(np.arange(4096.0), levels=5)
    assert trend[0] < 0.001 and sum(trend) < 0.01  # almost all energy beyond the finest scales
