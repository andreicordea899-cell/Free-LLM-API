from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from atlas.domain import calendar as cal
from atlas.domain.instruments import (
    SessionType,
    computed_day_schedule,
    contract_chain,
    front_contract_at,
    session_at,
    trading_day_schedule,
)

ET = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def _no_overrides():
    cal.set_overrides([])
    yield
    cal.set_overrides([])


def at(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=ET)


# --- daylight saving --------------------------------------------------------------------------------
def test_sunday_open_follows_dst():
    # Spring forward Sun 8 Mar 2026: 18:00 EDT = 22:00 UTC; the week before 18:00 EST = 23:00 UTC.
    assert trading_day_schedule("ES", date(2026, 3, 9)).opens_at == datetime(2026, 3, 8, 22, 0, tzinfo=UTC)
    assert trading_day_schedule("ES", date(2026, 3, 2)).opens_at == datetime(2026, 3, 1, 23, 0, tzinfo=UTC)
    # Fall back Sun 1 Nov 2026: back to 23:00 UTC.
    assert trading_day_schedule("ES", date(2026, 11, 2)).opens_at == datetime(2026, 11, 1, 23, 0, tzinfo=UTC)
    assert trading_day_schedule("ES", date(2026, 10, 26)).opens_at == datetime(2026, 10, 25, 22, 0, tzinfo=UTC)


def test_rth_in_utc_moves_with_dst():
    summer = session_at("ES", datetime(2026, 7, 7, 13, 30, tzinfo=UTC))  # 09:30 EDT
    winter = session_at("ES", datetime(2026, 12, 8, 13, 30, tzinfo=UTC))  # 08:30 EST
    assert summer.session == SessionType.RTH and winter.session == SessionType.ETH


def test_dst_night_is_continuous():
    # The 02:00 ET jump happens inside an open overnight session: still open before and after.
    assert session_at("NQ", datetime(2026, 3, 8, 6, 30, tzinfo=UTC)).session == SessionType.CLOSED  # Sunday 01:30
    s1 = session_at("NQ", datetime(2026, 11, 2, 6, 30, tzinfo=UTC))  # Monday 01:30 EST
    assert s1.is_open and s1.trading_date == date(2026, 11, 2)


# --- sessions ----------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "when,root,kind",
    [
        (at(2026, 12, 8, 10), "ES", SessionType.RTH),
        (at(2026, 12, 8, 9, 29), "ES", SessionType.ETH),
        (at(2026, 12, 8, 8, 20), "GC", SessionType.RTH),
        (at(2026, 12, 8, 13, 30), "GC", SessionType.ETH),
        (at(2026, 12, 8, 17, 30), "ES", SessionType.MAINTENANCE),
        (at(2026, 12, 12, 12), "ES", SessionType.CLOSED),  # Saturday
        (at(2026, 12, 13, 17, 59), "ES", SessionType.CLOSED),  # Sunday before open
        (at(2026, 12, 13, 18, 0), "ES", SessionType.ETH),  # Sunday open
        (at(2026, 12, 11, 17, 0), "ES", SessionType.CLOSED),  # Friday close
    ],
)
def test_globex_sessions(when, root, kind):
    assert session_at(root, when).session == kind


# --- holidays & early closes -------------------------------------------------------------------------
def test_full_closure_and_eve():
    assert not session_at("ES", at(2026, 12, 25, 12)).is_open  # Christmas (Friday)
    assert not session_at("ES", at(2026, 12, 24, 19)).is_open  # evening session would belong to Dec 25
    assert not session_at("NQ", at(2027, 3, 25, 19)).is_open  # Thursday before Good Friday 2027
    assert trading_day_schedule("ES", date(2026, 12, 25)).segments == ()


def test_abbreviated_holiday_halt_and_trade_date():
    s = session_at("ES", at(2027, 1, 18, 12, 59))  # MLK
    assert s.is_open and s.trading_date == date(2027, 1, 19)
    assert not session_at("ES", at(2027, 1, 18, 13, 0)).is_open
    segs = trading_day_schedule("ES", date(2027, 1, 19)).segments
    assert len(segs) == 4  # Sunday evening->Mon halt, Mon evening->RTH, RTH, post-RTH


def test_early_close_after_thanksgiving_by_asset_class():
    assert computed_day_schedule("ES", date(2026, 11, 27)).halt_et == time(13, 15)
    # metals 14:45 ET: observed in Massive GC bars on 2025-11-28 and 2026-11-27 (last bar 14:44 ET)
    assert computed_day_schedule("GC", date(2026, 11, 27)).halt_et == time(14, 45)
    assert session_at("ES", at(2026, 11, 27, 13, 14)).session == SessionType.RTH
    assert not session_at("ES", at(2026, 11, 27, 13, 15)).is_open
    assert session_at("GC", at(2026, 11, 27, 13, 30)).session == SessionType.ETH  # RTH ended 13:30
    assert session_at("GC", at(2026, 11, 27, 14, 44)).is_open
    assert not session_at("GC", at(2026, 11, 27, 14, 45)).is_open


def test_holiday_halt_differs_for_metals():
    # MLK day 2026: equity index halts 13:00 ET; metals 14:30 ET (observed: last GC bar 14:29 ET on six
    # holidays in the Phase 3 import)
    assert computed_day_schedule("ES", date(2026, 1, 19)).halt_et == time(13, 0)
    assert computed_day_schedule("GC", date(2026, 1, 19)).halt_et == time(14, 30)
    assert session_at("GC", at(2026, 1, 19, 14, 29)).is_open
    assert not session_at("GC", at(2026, 1, 19, 14, 30)).is_open
    assert not session_at("ES", at(2026, 1, 19, 13, 0)).is_open
    gc = trading_day_schedule("GC", date(2026, 1, 20))  # MLK trades are booked to the next trade date
    assert gc.segments[0].start == datetime(2026, 1, 18, 23, 0, tzinfo=UTC)
    sched = trading_day_schedule("ES", date(2026, 11, 27))
    assert sched.kind == "early_close" and sched.closes_at == datetime(2026, 11, 27, 18, 15, tzinfo=UTC)


# --- authoritative overrides -------------------------------------------------------------------------
def test_override_wins_over_computed():
    # e.g. CME announces Christmas Eve 2026 early close at 13:15 ET for equity index
    cal.set_overrides(
        [
            cal.CalendarOverride(
                date(2026, 12, 24),
                "ES",
                cal.DayKind.EARLY_CLOSE,
                time(13, 15),
                "cme_official",
                "https://www.cmegroup.com/...",
            )
        ]
    )
    s = session_at("ES", at(2026, 12, 24, 13, 30))
    assert not s.is_open and s.source == "cme_official"
    assert session_at("NQ", at(2026, 12, 24, 13, 30)).is_open  # only ES overridden


def test_override_can_reopen_a_computed_holiday():
    gf = date(2026, 4, 3)  # Good Friday 2026, computed closed
    cal.set_overrides([cal.CalendarOverride(gf, "*", cal.DayKind.EARLY_CLOSE, time(10, 15), "cme_official")])
    assert session_at("ES", at(2026, 4, 3, 9)).is_open


def test_override_requires_halt_time():
    with pytest.raises(ValueError):
        cal.set_overrides([cal.CalendarOverride(date(2026, 12, 24), "*", cal.DayKind.EARLY_CLOSE)])


# --- rollover ------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "when,root,expected",
    [
        (at(2026, 12, 9, 17, 59), "ES", "ESZ6"),  # last minutes of the last pre-roll trade date
        (at(2026, 12, 9, 18, 0), "ES", "ESH7"),  # evening session = trade date Dec 10 = roll date
        (at(2026, 11, 24, 12), "GC", "GCZ6"),
        (at(2026, 11, 25, 12), "GC", "GCG7"),  # GCZ6 rolls 2 business days before FND (Nov 30)
        (at(2027, 3, 10, 12), "NQ", "NQH7"),
        (at(2027, 3, 11, 12), "NQ", "NQM7"),
    ],
)
def test_front_contract_rollover(when, root, expected):
    assert front_contract_at(root, when).symbol == expected


def test_contract_chain_is_ordered_and_unexpired():
    chain = contract_chain("GC", date(2026, 12, 10), 4)
    assert [c.symbol for c in chain] == ["GCG7", "GCJ7", "GCM7", "GCQ7"]
    assert all(c.roll_date > date(2026, 12, 10) for c in chain)
