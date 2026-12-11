"""Bar series: resampling, causal slicing, daily bars known at the session close, roll stitching."""

from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest

from atlas.strategies.series import BarSeries, daily, from_minute_rows, resample, stitch

T = datetime(2026, 3, 2, 14, 30, tzinfo=UTC)


def minutes(start, n, price0=100.0, step=0.25, td=date(2026, 3, 2), skip=()):
    rows = []
    for i in range(n):
        if i in skip:
            continue
        p = price0 + step * i
        rows.append((start + timedelta(minutes=i), td, p, p + 0.5, p - 0.5, p + step, 10))
    return from_minute_rows(rows)


def test_resample_ohlcv_and_close_time():
    m = minutes(T, 10)
    r = resample(m, "5m")
    assert len(r) == 2
    assert r.open[0] == m.open[0] and r.close[0] == m.close[4]
    assert r.high[0] == m.high[:5].max() and r.low[0] == m.low[:5].min()
    assert r.volume[0] == 50 and list(r.minutes) == [5, 5]
    assert r.last_close_time() == T + timedelta(minutes=10)


def test_missing_minutes_are_not_invented():
    r = resample(minutes(T, 10, skip={2, 3}), "5m")
    assert list(r.minutes) == [3, 5] and r.volume[0] == 30


def test_upto_hides_the_forming_bar():
    r = resample(minutes(T, 10), "5m")
    assert len(r.upto(T + timedelta(minutes=9, seconds=59))) == 1
    assert len(r.upto(T + timedelta(minutes=10))) == 2


def test_windows_never_mix_trading_dates():
    a = minutes(T, 3, td=date(2026, 3, 2))
    b = minutes(T + timedelta(minutes=3), 2, td=date(2026, 3, 3))
    m = BarSeries(
        "1m",
        *(
            np.r_[getattr(a, f), getattr(b, f)]
            for f in ("open_time", "close_time", "trading_date", "open", "high", "low", "close", "volume", "minutes")
        ),
    )
    assert len(resample(m, "5m")) == 2


def test_daily_bar_is_known_at_the_session_close_not_earlier():
    m = minutes(T, 30)
    close = datetime(2026, 3, 2, 21, 0, tzinfo=UTC)
    d = daily(m, lambda _d: close)
    assert len(d) == 1 and d.last_close_time() == close
    assert len(d.upto(T + timedelta(minutes=31))) == 0  # data ended, but the session had not closed


def test_stitch_back_adjusts_older_contracts_and_keeps_the_executable_prices():
    old = minutes(T, 60, price0=100, td=date(2026, 3, 11))
    new_warm = minutes(T, 60, price0=105, td=date(2026, 3, 11))  # trades 5.0 above the old contract
    new_front = minutes(T + timedelta(days=1), 60, price0=110, td=date(2026, 3, 12))
    new = BarSeries(
        "1m",
        *(
            np.r_[getattr(new_warm, f), getattr(new_front, f)]
            for f in ("open_time", "close_time", "trading_date", "open", "high", "low", "close", "volume", "minutes")
        ),
    )
    s, rolls = stitch(
        [("ESH6", old, date(2026, 3, 1), date(2026, 3, 11)), ("ESM6", new, date(2026, 3, 12), date(2026, 6, 1))]
    )
    assert rolls == [{"from": "ESH6", "to": "ESM6", "at": rolls[0]["at"], "spread": 5.0}]
    assert len(s) == 120
    np.testing.assert_array_equal(s.close[60:], new_front.close)  # executable contract unchanged
    np.testing.assert_array_equal(s.close[:60], old.close + 5.0)  # history shifted onto it
    assert np.all(np.diff(s.open_time.astype("int64")) > 0)


def test_stitch_without_overlap_cuts_history_instead_of_guessing():
    old = minutes(T, 30, td=date(2026, 3, 11))
    new = minutes(T + timedelta(days=1), 30, price0=110, td=date(2026, 3, 12))
    s, rolls = stitch(
        [("ESH6", old, date(2026, 3, 1), date(2026, 3, 11)), ("ESM6", new, date(2026, 3, 12), date(2026, 6, 1))]
    )
    assert len(s) == 30 and rolls[0]["spread"] is None


def test_tick_grid_survives_adjustment():
    old = minutes(T, 10, price0=100.25, td=date(2026, 3, 11))
    new = minutes(T, 10, price0=101.75, td=date(2026, 3, 11))
    s, rolls = stitch(
        [("A", old, date(2026, 3, 1), date(2026, 3, 11)), ("B", new, date(2026, 3, 12), date(2026, 4, 1))]
    )
    assert rolls[0]["spread"] == pytest.approx(1.5)
    np.testing.assert_array_equal(s.close, old.close + 1.5)
    assert np.all(np.mod(np.r_[s.open, s.high, s.low, s.close], 0.25) == 0)
