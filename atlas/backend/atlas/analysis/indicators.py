"""Technical Analysis Engine (module 7): causal indicators on closed bars.

Every function is CAUSAL: element i of an output depends only on inputs 0..i (verified by tests that
change future bars and check that nothing earlier moves). Warm-up elements are NaN, never guessed.
Inputs are float64 arrays of equal length, oldest first. Prices are analysed as floats; anything a
strategy reports as a price is put back on the contract's tick grid by the strategy (Decimal).

Definitions follow the usual references:
  * EMA: alpha = 2/(n+1), seeded with the SMA of the first n values.
  * Wilder smoothing (RMA): alpha = 1/n, seeded with the SMA of the first n values; used by ATR, RSI,
    ADX/DI exactly as in Wilder (1978).
  * Bollinger: SMA ± k * population standard deviation (ddof = 0), as Bollinger defines it.
  * Session VWAP: cumulative sum(typical price * volume) / sum(volume) restarted at each session.
  * Swing pivots: a high is a pivot when it is the strict maximum of the 2k+1 bars around it; it is
    KNOWN only k bars later (confirmation index), and only then may a strategy use it.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

NAN = float("nan")


def _a(x) -> np.ndarray:
    return np.asarray(x, dtype=np.float64)


def _check_n(n: int) -> None:
    if n < 1:
        raise ValueError("period must be >= 1")


def sma(x, n: int) -> np.ndarray:
    _check_n(n)
    x = _a(x)
    out = np.full(x.shape, NAN)
    if len(x) >= n:
        c = np.cumsum(np.insert(x, 0, 0.0))
        out[n - 1 :] = (c[n:] - c[:-n]) / n
    return out


def _recursive(x: np.ndarray, n: int, alpha: float) -> np.ndarray:
    out = np.full(x.shape, NAN)
    if len(x) < n:
        return out
    v = float(np.mean(x[:n]))
    out[n - 1] = v
    for i in range(n, len(x)):
        v = v + alpha * (x[i] - v)
        out[i] = v
    return out


def ema(x, n: int) -> np.ndarray:
    _check_n(n)
    return _recursive(_a(x), n, 2.0 / (n + 1))


def wilder(x, n: int) -> np.ndarray:
    """Wilder's running average (RMA). NaN inputs before the first valid value are skipped."""
    _check_n(n)
    x = _a(x)
    out = np.full(x.shape, NAN)
    valid = np.flatnonzero(~np.isnan(x))
    if len(valid) == 0:
        return out
    s = valid[0]
    out[s:] = _recursive(x[s:], n, 1.0 / n)
    return out


def true_range(high, low, close) -> np.ndarray:
    h, lo, c = _a(high), _a(low), _a(close)
    prev = np.concatenate(([NAN], c[:-1]))
    tr = np.maximum(h - lo, np.maximum(np.abs(h - prev), np.abs(lo - prev)))
    if len(tr):
        tr[0] = h[0] - lo[0]
    return tr


def atr(high, low, close, n: int = 14) -> np.ndarray:
    return wilder(true_range(high, low, close), n)


def rsi(close, n: int = 14) -> np.ndarray:
    c = _a(close)
    out = np.full(c.shape, NAN)
    if len(c) <= n:
        return out
    d = np.diff(c)
    g, ls = np.clip(d, 0, None), np.clip(-d, 0, None)
    ag, al = wilder(g, n), wilder(ls, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.where(al == 0, np.where(ag == 0, 50.0, 100.0), 100.0 - 100.0 / (1.0 + ag / al))
    out[1:] = np.where(np.isnan(ag), NAN, r)
    return out


@dataclass(frozen=True)
class ADX:
    plus_di: np.ndarray
    minus_di: np.ndarray
    adx: np.ndarray


def adx(high, low, close, n: int = 14) -> ADX:
    """Wilder's directional movement system."""
    h, lo, c = _a(high), _a(low), _a(close)
    m = len(h)
    nan = np.full(m, NAN)
    if m <= n:
        return ADX(nan, nan.copy(), nan.copy())
    up = h[1:] - h[:-1]
    dn = lo[:-1] - lo[1:]
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = true_range(h, lo, c)[1:]
    # Wilder sums (not averages) the first n values; the ratio DI is the same with averages.
    s_tr, s_p, s_m = wilder(tr, n), wilder(pdm, n), wilder(mdm, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi = np.where(s_tr > 0, 100.0 * s_p / s_tr, 0.0)
        mdi = np.where(s_tr > 0, 100.0 * s_m / s_tr, 0.0)
        tot = pdi + mdi
        dx = np.where(tot > 0, 100.0 * np.abs(pdi - mdi) / tot, 0.0)
    pdi[np.isnan(s_tr)] = NAN
    mdi[np.isnan(s_tr)] = NAN
    dx[np.isnan(s_tr)] = NAN
    a = wilder(dx, n)
    pad = np.array([NAN])
    return ADX(np.concatenate((pad, pdi)), np.concatenate((pad, mdi)), np.concatenate((pad, a)))


def rolling_std(x, n: int, ddof: int = 0) -> np.ndarray:
    _check_n(n)
    x = _a(x)
    out = np.full(x.shape, NAN)
    if len(x) < n or n - ddof <= 0:
        return out
    w = np.lib.stride_tricks.sliding_window_view(x, n)
    out[n - 1 :] = w.std(axis=1, ddof=ddof)
    return out


@dataclass(frozen=True)
class Bands:
    mid: np.ndarray
    upper: np.ndarray
    lower: np.ndarray
    width: np.ndarray  # (upper - lower) / mid


def bollinger(close, n: int = 20, k: float = 2.0) -> Bands:
    mid = sma(close, n)
    sd = rolling_std(close, n)
    up, lo = mid + k * sd, mid - k * sd
    with np.errstate(divide="ignore", invalid="ignore"):
        width = (up - lo) / mid
    return Bands(mid, up, lo, width)


def zscore(x, n: int) -> np.ndarray:
    x = _a(x)
    m, s = sma(x, n), rolling_std(x, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(s > 0, (x - m) / s, NAN)


def roc(x, n: int) -> np.ndarray:
    """Rate of change in percent over n bars."""
    _check_n(n)
    x = _a(x)
    out = np.full(x.shape, NAN)
    if len(x) > n:
        out[n:] = 100.0 * (x[n:] / x[:-n] - 1.0)
    return out


def log_returns(close) -> np.ndarray:
    c = _a(close)
    out = np.full(c.shape, NAN)
    if len(c) > 1:
        out[1:] = np.diff(np.log(c))
    return out


def realized_vol(close, n: int) -> np.ndarray:
    """Rolling standard deviation of log returns (per bar, not annualised)."""
    return rolling_std(log_returns(close), n, ddof=1)


@dataclass(frozen=True)
class VWAP:
    vwap: np.ndarray
    std: np.ndarray  # volume-weighted standard deviation of typical price around the VWAP


def session_vwap(high, low, close, volume, session) -> VWAP:
    """VWAP restarted whenever `session` (e.g. the trading date as an int) changes."""
    h, lo, c, v = _a(high), _a(low), _a(close), _a(volume)
    s = np.asarray(session)
    tp = (h + lo + c) / 3.0
    vw, sd = np.full(c.shape, NAN), np.full(c.shape, NAN)
    pv = pv2 = vol = 0.0
    for i in range(len(c)):
        if i == 0 or s[i] != s[i - 1]:
            pv = pv2 = vol = 0.0
        pv += tp[i] * v[i]
        pv2 += tp[i] * tp[i] * v[i]
        vol += v[i]
        if vol > 0:
            m = pv / vol
            vw[i] = m
            sd[i] = np.sqrt(max(pv2 / vol - m * m, 0.0))
    return VWAP(vw, sd)


@dataclass(frozen=True)
class Regression:
    slope: np.ndarray  # per bar
    tstat: np.ndarray  # slope / standard error (OLS, n-2 degrees of freedom)
    r2: np.ndarray


def rolling_regression(y, n: int) -> Regression:
    """OLS of y on time over the last n bars, at every bar."""
    if n < 3:
        raise ValueError("regression needs n >= 3")
    y = _a(y)
    m = len(y)
    slope, t, r2 = np.full(m, NAN), np.full(m, NAN), np.full(m, NAN)
    if m < n:
        return Regression(slope, t, r2)
    x = np.arange(n, dtype=np.float64)
    xc = x - x.mean()
    sxx = float(np.sum(xc * xc))
    w = np.lib.stride_tricks.sliding_window_view(y, n)
    yc = w - w.mean(axis=1, keepdims=True)
    b = (yc @ xc) / sxx
    sst = np.sum(yc * yc, axis=1)
    sse = np.maximum(sst - b * b * sxx, 0.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        se = np.sqrt(sse / (n - 2) / sxx)
        tt = np.where(se > 0, b / se, np.where(b == 0, 0.0, np.sign(b) * np.inf))
        rr = np.where(sst > 0, 1.0 - sse / sst, 0.0)
    slope[n - 1 :], t[n - 1 :], r2[n - 1 :] = b, tt, rr
    return Regression(slope, t, r2)


def prior_high(high, n: int) -> np.ndarray:
    """Highest high of the n bars BEFORE bar i (the current bar excluded): a range boundary."""
    _check_n(n)
    h = _a(high)
    out = np.full(h.shape, NAN)
    if len(h) > n:
        out[n:] = np.lib.stride_tricks.sliding_window_view(h, n).max(axis=1)[:-1]
    return out


def prior_low(low, n: int) -> np.ndarray:
    _check_n(n)
    lo = _a(low)
    out = np.full(lo.shape, NAN)
    if len(lo) > n:
        out[n:] = np.lib.stride_tricks.sliding_window_view(lo, n).min(axis=1)[:-1]
    return out


@dataclass(frozen=True)
class Pivot:
    index: int  # bar of the extreme
    confirmed_at: int  # first bar at which it is known (index + k)
    price: float
    kind: str  # "high" | "low"


def swing_pivots(high, low, k: int = 3, upto: int | None = None) -> list[Pivot]:
    """Confirmed swing pivots known at bar `upto` (default: the last bar). A pivot needs k bars on
    each side; ties are not pivots (strict extreme)."""
    _check_n(k)
    h, lo = _a(high), _a(low)
    last = len(h) - 1 if upto is None else upto
    out: list[Pivot] = []
    for i in range(k, last - k + 1):
        win_h = h[i - k : i + k + 1]
        win_l = lo[i - k : i + k + 1]
        if h[i] == win_h.max() and np.sum(win_h == h[i]) == 1:
            out.append(Pivot(i, i + k, float(h[i]), "high"))
        if lo[i] == win_l.min() and np.sum(win_l == lo[i]) == 1:
            out.append(Pivot(i, i + k, float(lo[i]), "low"))
    return out


def efficiency_ratio(close, n: int) -> np.ndarray:
    """Kaufman efficiency ratio: |net change| / sum of |changes| over n bars, in [0, 1]."""
    _check_n(n)
    c = _a(close)
    out = np.full(c.shape, NAN)
    if len(c) > n:
        net = np.abs(c[n:] - c[:-n])
        path = np.convolve(np.abs(np.diff(c)), np.ones(n), mode="valid")
        with np.errstate(divide="ignore", invalid="ignore"):
            out[n:] = np.where(path > 0, net / path, 0.0)
    return out
