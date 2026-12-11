"""Quantitative helpers used by the strategies (statistical momentum, mean reversion, intermarket).

Every test statistic is returned WITH what it can and cannot say (sample size, p-value under the
stated null). None of these numbers is a probability that a trade wins. Functions take plain arrays
(oldest first) and look only at what they are given: callers pass closed bars up to "now".

Distributions are computed here (Student t via the regularised incomplete beta function, normal via
erf) so that no scipy dependency is needed; the tests check them against known values.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

# --- distributions ---------------------------------------------------------------------------------


def norm_sf(z: float) -> float:
    """P(Z > z) for a standard normal."""
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction of the incomplete beta function (modified Lentz)."""
    tiny, eps = 1e-300, 3e-16
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """Regularised incomplete beta I_x(a, b)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1.0 - math.exp(lbt) * _betacf(b, a, 1.0 - x) / b


def t_sf_two_sided(t: float, df: float) -> float:
    """Two-sided p-value of a Student t statistic."""
    if math.isnan(t) or df <= 0:
        return float("nan")
    if math.isinf(t):
        return 0.0
    return betainc(df / 2.0, 0.5, df / (df + t * t))


# --- descriptive -----------------------------------------------------------------------------------


def _clean(x) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    return x[~np.isnan(x)]


@dataclass(frozen=True)
class MeanTest:
    n: int
    mean: float
    std: float
    t: float
    p_two_sided: float  # H0: mean = 0 (i.i.d. assumption; autocorrelation makes it optimistic)


def mean_test(x) -> MeanTest:
    x = _clean(x)
    n = len(x)
    if n < 3:
        return MeanTest(n, float("nan"), float("nan"), float("nan"), float("nan"))
    m, s = float(x.mean()), float(x.std(ddof=1))
    t = m / (s / math.sqrt(n)) if s > 0 else (0.0 if m == 0 else math.copysign(math.inf, m))
    return MeanTest(n, m, s, t, t_sf_two_sided(t, n - 1))


def skew_kurt(x) -> tuple[float, float]:
    """Sample skewness and EXCESS kurtosis (0 for a normal distribution)."""
    x = _clean(x)
    if len(x) < 4:
        return float("nan"), float("nan")
    d = x - x.mean()
    s2 = float(np.mean(d * d))
    if s2 == 0:
        return 0.0, 0.0
    return float(np.mean(d**3) / s2**1.5), float(np.mean(d**4) / s2**2 - 3.0)


def mad_outliers(x, threshold: float = 3.5) -> np.ndarray:
    """Boolean mask of outliers by the modified z-score (Iglewicz & Hoaglin): 0.6745 |x - median| / MAD."""
    x = np.asarray(x, dtype=np.float64)
    c = _clean(x)
    if len(c) == 0:
        return np.zeros(x.shape, dtype=bool)
    med = float(np.median(c))
    mad = float(np.median(np.abs(c - med)))
    if mad == 0:
        return np.zeros(x.shape, dtype=bool)
    with np.errstate(invalid="ignore"):
        return np.nan_to_num(0.6745 * np.abs(x - med) / mad) > threshold


# --- dependence ------------------------------------------------------------------------------------


def corr(x, y) -> float:
    x, y = np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)
    ok = ~(np.isnan(x) | np.isnan(y))
    x, y = x[ok], y[ok]
    if len(x) < 3 or x.std() == 0 or y.std() == 0:
        return float("nan")
    return float(np.corrcoef(x, y)[0, 1])


@dataclass(frozen=True)
class CorrTest:
    n: int
    r: float
    ci95: tuple[float, float]  # Fisher z interval


def corr_test(x, y) -> CorrTest:
    x, y = np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)
    ok = ~(np.isnan(x) | np.isnan(y))
    n = int(ok.sum())
    r = corr(x, y)
    if n < 4 or math.isnan(r):
        return CorrTest(n, r, (float("nan"), float("nan")))
    rc = max(min(r, 0.999999), -0.999999)
    z, se = math.atanh(rc), 1.0 / math.sqrt(n - 3)
    return CorrTest(n, r, (math.tanh(z - 1.96 * se), math.tanh(z + 1.96 * se)))


def corr_break(x, y, split: int) -> dict:
    """Has the correlation of (x, y) changed between [0, split) and [split, end)? Fisher z test.
    Returns both correlations, z and the two-sided p-value (H0: equal correlations)."""
    a, b = corr_test(x[:split], y[:split]), corr_test(x[split:], y[split:])
    if a.n < 4 or b.n < 4 or math.isnan(a.r) or math.isnan(b.r):
        return {"before": a.r, "after": b.r, "z": float("nan"), "p": float("nan"), "n": (a.n, b.n)}
    za = math.atanh(max(min(a.r, 0.999999), -0.999999))
    zb = math.atanh(max(min(b.r, 0.999999), -0.999999))
    z = (zb - za) / math.sqrt(1.0 / (a.n - 3) + 1.0 / (b.n - 3))
    return {"before": a.r, "after": b.r, "z": z, "p": 2.0 * norm_sf(abs(z)), "n": (a.n, b.n)}


@dataclass(frozen=True)
class Autocorr:
    n: int
    lag: int
    rho: float
    band95: float  # ±1.96/sqrt(n): Bartlett band under H0 of no autocorrelation


def autocorr(x, lag: int = 1) -> Autocorr:
    x = _clean(x)
    n = len(x)
    if n <= lag + 2:
        return Autocorr(n, lag, float("nan"), float("nan"))
    d = x - x.mean()
    den = float(np.sum(d * d))
    rho = float(np.sum(d[lag:] * d[:-lag]) / den) if den > 0 else 0.0
    return Autocorr(n, lag, rho, 1.96 / math.sqrt(n))


@dataclass(frozen=True)
class VarianceRatio:
    n: int
    q: int
    vr: float  # > 1: trending (positive autocorrelation); < 1: mean reverting
    z: float  # heteroskedasticity-robust (Lo & MacKinlay 1988, z*)
    p: float  # two-sided, H0: random walk (vr = 1)


def variance_ratio(returns, q: int) -> VarianceRatio:
    r = _clean(returns)
    n = len(r)
    if q < 2 or n < 4 * q:
        return VarianceRatio(n, q, float("nan"), float("nan"), float("nan"))
    mu = r.mean()
    d = r - mu
    var1 = float(np.sum(d * d)) / (n - 1)
    rq = np.convolve(r, np.ones(q), mode="valid")
    m = q * (n - q + 1) * (1.0 - q / n)
    varq = float(np.sum((rq - q * mu) ** 2)) / m
    if var1 == 0:
        return VarianceRatio(n, q, float("nan"), float("nan"), float("nan"))
    vr = varq / var1
    d2 = d * d
    den = float(np.sum(d2)) ** 2
    theta = 0.0
    for j in range(1, q):
        delta = n * float(np.sum(d2[j:] * d2[:-j])) / den
        theta += (2.0 * (q - j) / q) ** 2 * delta
    # Lo & MacKinlay: sqrt(n) (VR - 1) / sqrt(theta) is asymptotically N(0, 1) under H0
    z = math.sqrt(n) * (vr - 1.0) / math.sqrt(theta) if theta > 0 else float("nan")
    return VarianceRatio(n, q, vr, z, 2.0 * norm_sf(abs(z)) if not math.isnan(z) else float("nan"))


@dataclass(frozen=True)
class HalfLife:
    n: int
    beta: float  # slope of Δx on x(t-1); < 0 means pull towards the mean
    t: float
    half_life: float  # bars; inf when there is no pull


def ou_half_life(x) -> HalfLife:
    """Ornstein-Uhlenbeck half-life from the regression Δx_t = a + b x_{t-1} + e."""
    x = _clean(x)
    n = len(x) - 1
    if n < 10:
        return HalfLife(n, float("nan"), float("nan"), float("nan"))
    xl, dx = x[:-1], np.diff(x)
    xc = xl - xl.mean()
    sxx = float(np.sum(xc * xc))
    if sxx == 0:
        return HalfLife(n, float("nan"), float("nan"), float("nan"))
    b = float(np.sum(xc * (dx - dx.mean())) / sxx)
    resid = dx - dx.mean() - b * xc
    se = math.sqrt(float(np.sum(resid * resid)) / (n - 2) / sxx)
    t = b / se if se > 0 else float("nan")
    hl = -math.log(2.0) / math.log1p(b) if -1.0 < b < 0 else math.inf
    return HalfLife(n, b, t, hl)


def hurst_aggvar(returns, scales=(2, 4, 8, 16, 32)) -> float:
    """Hurst exponent from aggregated variance: Var(sum of m returns) ~ m^(2H). 0.5 = random walk.
    A descriptive estimate; its sampling error is large on short series (use variance_ratio for a test)."""
    r = _clean(returns)
    pts = []
    for m in scales:
        k = len(r) // m
        if k < 8:
            continue
        agg = r[: k * m].reshape(k, m).sum(axis=1)
        v = float(agg.var(ddof=1))
        if v > 0:
            pts.append((math.log(m), math.log(v)))
    if len(pts) < 3:
        return float("nan")
    xs, ys = np.array([p[0] for p in pts]), np.array([p[1] for p in pts])
    slope = float(np.polyfit(xs, ys, 1)[0])
    return slope / 2.0


# --- spectral --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Periodicity:
    n: int
    period_bars: float  # period of the strongest frequency
    g: float  # Fisher's g: max periodogram ordinate / sum
    p: float  # Fisher's exact p-value under H0: white noise (no periodic component)


def fisher_g_test(x) -> Periodicity:
    """Strongest cycle in a (detrended) series and whether it is distinguishable from noise.
    Fisher (1929): P(g > g_obs) = sum_{j=1}^{floor(1/g)} (-1)^(j-1) C(m, j) (1 - j g)^(m-1)."""
    x = _clean(x)
    n = len(x)
    if n < 16:
        return Periodicity(n, float("nan"), float("nan"), float("nan"))
    t = np.arange(n, dtype=np.float64)
    x = x - np.polyval(np.polyfit(t, x, 1), t)
    spec = np.abs(np.fft.rfft(x)) ** 2
    ords = spec[1 : (n - 1) // 2 + 1]  # Fourier frequencies, excluding 0 and Nyquist
    m = len(ords)
    tot = float(ords.sum())
    if m < 2 or tot == 0:
        return Periodicity(n, float("nan"), float("nan"), float("nan"))
    k = int(np.argmax(ords))
    g = float(ords[k]) / tot
    p = 0.0
    for j in range(1, int(math.floor(1.0 / g)) + 1):
        term = math.comb(m, j) * (1.0 - j * g) ** (m - 1)
        p += term if j % 2 == 1 else -term
    return Periodicity(n, n / (k + 1), g, min(max(p, 0.0), 1.0))


def haar_energy(x, levels: int = 5) -> list[float]:
    """Share of variance per Haar wavelet scale (scale j covers ~2^j bars), finest first. A trend
    concentrates energy at coarse scales; noise spreads it evenly by halving per scale."""
    a = _clean(x)
    a = a - a.mean()
    out = []
    for _ in range(levels):
        if len(a) < 2:
            break
        if len(a) % 2:
            a = a[1:]  # drop the OLDEST sample so the newest bars always align
        ev, od = a[0::2], a[1::2]
        detail = (ev - od) / math.sqrt(2.0)
        a = (ev + od) / math.sqrt(2.0)
        out.append(float(np.sum(detail * detail)))
    tot = sum(out) + float(np.sum(a * a))
    return [e / tot for e in out] if tot > 0 else [float("nan")] * len(out)
