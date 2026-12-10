from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from atlas.domain import calendar as cal
from atlas.domain.instruments import (
    SessionType,
    contract_chain,
    contract_for,
    front_contract,
    get_spec,
    parse_symbol,
    session_at,
)

ET = ZoneInfo("America/New_York")


@pytest.mark.parametrize(
    "year,expected", [(2024, date(2024, 3, 31)), (2025, date(2025, 4, 20)), (2026, date(2026, 4, 5))]
)
def test_easter(year, expected):
    assert cal.easter_sunday(year) == expected


def test_holidays_2026():
    full = cal.full_closure_holidays(2026)
    abbr = cal.abbreviated_session_holidays(2026)
    assert date(2026, 4, 3) in full  # Good Friday
    assert date(2026, 12, 25) in full
    assert date(2026, 1, 1) in full
    assert date(2026, 7, 3) in abbr  # July 4 is a Saturday -> observed Friday
    assert date(2026, 6, 19) in abbr  # Juneteenth
    assert date(2026, 11, 26) in abbr  # Thanksgiving
    assert date(2026, 1, 19) in abbr  # MLK
    assert date(2026, 11, 27) in cal.early_close_dates(2026)


def test_new_year_on_saturday_not_observed_on_friday():
    assert date(2021, 12, 31) not in cal.exchange_holidays(2021)
    assert date(2022, 1, 1) not in cal.exchange_holidays(2022)


def test_equity_index_expiry_third_friday():
    z26 = contract_for("ES", 2026, 12)
    assert z26.symbol == "ESZ6" and z26.long_symbol == "ESZ2026"
    assert z26.last_trade_date == date(2026, 12, 18)
    assert z26.roll_date == date(2026, 12, 10)
    assert z26.first_notice_date is None
    assert contract_for("NQ", 2027, 3).last_trade_date == date(2027, 3, 19)


def test_expiry_moves_back_when_third_friday_is_a_holiday():
    # June 18, 2027 is the observed Juneteenth holiday.
    assert contract_for("NQ", 2027, 6).last_trade_date == date(2027, 6, 17)


def test_gold_dates():
    g27 = contract_for("GC", 2027, 2)
    assert g27.last_trade_date == date(2027, 2, 24)  # third-last business day of Feb 2027
    assert g27.first_notice_date == date(2027, 1, 29)  # last business day of Jan 2027
    assert g27.roll_date == date(2027, 1, 27)  # 2 business days before FND
    z26 = contract_for("GC", 2026, 12)
    assert z26.last_trade_date == date(2026, 12, 29)
    assert z26.first_notice_date == date(2026, 11, 30)


def test_gold_rejects_inactive_month():
    with pytest.raises(ValueError):
        contract_for("GC", 2027, 1)


def test_front_contract_rolls_on_roll_date():
    assert front_contract("ES", date(2026, 12, 9)).symbol == "ESZ6"
    assert front_contract("ES", date(2026, 12, 10)).symbol == "ESH7"  # roll date itself belongs to the next contract
    # GCZ6 first notice is Mon Nov 30 2026; 2 business days earlier skips Thanksgiving (Nov 26) -> Nov 25.
    assert contract_for("GC", 2026, 12).roll_date == date(2026, 11, 25)
    assert front_contract("GC", date(2026, 11, 24)).symbol == "GCZ6"
    assert front_contract("GC", date(2026, 11, 25)).symbol == "GCG7"


def test_chain_is_ordered_and_unique():
    chain = contract_chain("NQ", date(2026, 12, 10), 5)
    assert [c.symbol for c in chain] == ["NQH7", "NQM7", "NQU7", "NQZ7", "NQH8"]
    assert all(a.last_trade_date < b.last_trade_date for a, b in zip(chain, chain[1:], strict=False))


def test_parse_symbol():
    assert parse_symbol("NQZ6", around=date(2026, 12, 1)).year == 2026
    assert parse_symbol("esh2027").long_symbol == "ESH2027"
    assert parse_symbol("GCG7", around=date(2026, 12, 1)).first_notice_date == date(2027, 1, 29)
    with pytest.raises(ValueError):
        parse_symbol("XYZ1")


def test_tick_math():
    nq = get_spec("NQ")
    assert nq.is_valid_price(Decimal("21000.25"))
    assert not nq.is_valid_price(Decimal("21000.10"))
    assert nq.round_to_tick(Decimal("21000.13")) == Decimal("21000.25")
    assert nq.value_of_move(Decimal("1")) == Decimal("20")  # 1 point = $20
    assert get_spec("ES").value_of_move(Decimal("1")) == Decimal("50")
    assert get_spec("GC").value_of_move(Decimal("1")) == Decimal("100")


def at(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=ET)


@pytest.mark.parametrize(
    "when,expected",
    [
        (at(2026, 12, 10, 10), SessionType.RTH),
        (at(2026, 12, 10, 8), SessionType.ETH),
        (at(2026, 12, 10, 17, 30), SessionType.MAINTENANCE),
        (at(2026, 12, 12, 12), SessionType.CLOSED),  # Saturday
        (at(2026, 12, 13, 17), SessionType.CLOSED),  # Sunday before open
        (at(2026, 12, 13, 18, 30), SessionType.ETH),  # Sunday open
        (at(2026, 12, 11, 17, 30), SessionType.CLOSED),  # Friday after close
        (at(2026, 12, 25, 10), SessionType.CLOSED),  # Christmas
        (at(2026, 12, 24, 19), SessionType.CLOSED),  # evening session for Christmas trade date
        (at(2026, 11, 26, 10), SessionType.ETH),  # Thanksgiving: abbreviated, no RTH
        (at(2026, 11, 26, 14), SessionType.CLOSED),  # after the holiday halt
        (at(2026, 11, 26, 18, 30), SessionType.ETH),  # reopens for next trade date
    ],
)
def test_sessions(when, expected):
    assert session_at("ES", when).session is expected


def test_gold_rth_differs_from_equities():
    assert session_at("GC", at(2026, 12, 10, 8, 30)).session is SessionType.RTH
    assert session_at("ES", at(2026, 12, 10, 8, 30)).session is SessionType.ETH


def test_evening_session_belongs_to_next_trade_date():
    s = session_at("NQ", at(2026, 12, 10, 19))
    assert s.trading_date == date(2026, 12, 11)
    assert session_at("NQ", at(2026, 12, 13, 19)).trading_date == date(2026, 12, 14)


def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        session_at("NQ", datetime(2026, 12, 10, 10))
