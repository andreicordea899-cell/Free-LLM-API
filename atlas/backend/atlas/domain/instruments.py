"""Instrument registry and executable-contract mapping for CME futures.

Two concepts are kept strictly separate (spec Part IV):
  * InstrumentSpec  - the product (NQ, ES, GC): tick size, tick value, multiplier,
                      listing cycle, trading schedule.
  * Contract        - an actual executable contract (e.g. NQZ6) with its own
                      expiration, first notice and roll dates.
Continuous series used for historical analysis are never executable; the live
executable contract always comes from `front_contract()` (or a provider).

Specs below are CME-published contract terms (contract specs pages for E-mini
Nasdaq-100, E-mini S&P 500 and COMEX Gold). Dates are computed with the
fallback calendar in `calendar.py` and carry source="computed"; a market data
provider adapter may override them with exchange-published values.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from zoneinfo import ZoneInfo

from . import calendar as cal

ET = ZoneInfo("America/New_York")
MONTH_CODES = {1: "F", 2: "G", 3: "H", 4: "J", 5: "K", 6: "M", 7: "N", 8: "Q", 9: "U", 10: "V", 11: "X", 12: "Z"}
CODE_TO_MONTH = {v: k for k, v in MONTH_CODES.items()}


class ExpiryRule(StrEnum):
    THIRD_FRIDAY = "third_friday"  # equity index: trading terminates 9:30 ET on 3rd Friday of contract month
    THIRD_LAST_BUSINESS_DAY = "third_last_business_day"  # COMEX metals


HOLIDAY_HALT = time(13, 0)  # 12:00 CT early halt on abbreviated-session holidays


class SessionType(StrEnum):
    CLOSED = "closed"
    MAINTENANCE = "maintenance"  # daily 17:00-18:00 ET Globex halt
    ETH = "eth"  # electronic / overnight
    RTH = "rth"  # regular (primary) trading hours


@dataclass(frozen=True)
class InstrumentSpec:
    root: str
    name: str
    exchange: str
    asset_class: str
    currency: str
    tick_size: Decimal
    tick_value: Decimal
    multiplier: Decimal
    listed_months: tuple[int, ...]  # months the front/roll chain trades through
    expiry_rule: ExpiryRule
    physically_delivered: bool
    roll_offset_days: int  # calendar days before expiry (cash-settled) ...
    roll_offset_business_days_before_fnd: int  # ... or business days before first notice (physical)
    rth_start: time
    rth_end: time
    extra: dict = field(default_factory=dict)

    def round_to_tick(self, price: Decimal) -> Decimal:
        ticks = (price / self.tick_size).to_integral_value()
        return ticks * self.tick_size

    def is_valid_price(self, price: Decimal) -> bool:
        return (price / self.tick_size) == (price / self.tick_size).to_integral_value()

    def value_of_move(self, points: Decimal) -> Decimal:
        """USD P&L of a 1-contract move of `points` index points / $ per unit."""
        return points / self.tick_size * self.tick_value


INSTRUMENTS: dict[str, InstrumentSpec] = {
    "NQ": InstrumentSpec(
        root="NQ",
        name="E-mini Nasdaq-100",
        exchange="CME",
        asset_class="equity_index",
        currency="USD",
        tick_size=Decimal("0.25"),
        tick_value=Decimal("5.00"),
        multiplier=Decimal("20"),
        listed_months=(3, 6, 9, 12),
        expiry_rule=ExpiryRule.THIRD_FRIDAY,
        physically_delivered=False,
        roll_offset_days=8,
        roll_offset_business_days_before_fnd=0,
        rth_start=time(9, 30),
        rth_end=time(16, 0),
    ),
    "ES": InstrumentSpec(
        root="ES",
        name="E-mini S&P 500",
        exchange="CME",
        asset_class="equity_index",
        currency="USD",
        tick_size=Decimal("0.25"),
        tick_value=Decimal("12.50"),
        multiplier=Decimal("50"),
        listed_months=(3, 6, 9, 12),
        expiry_rule=ExpiryRule.THIRD_FRIDAY,
        physically_delivered=False,
        roll_offset_days=8,
        roll_offset_business_days_before_fnd=0,
        rth_start=time(9, 30),
        rth_end=time(16, 0),
    ),
    "GC": InstrumentSpec(
        root="GC",
        name="Gold (COMEX)",
        exchange="COMEX",
        asset_class="metal",
        currency="USD",
        tick_size=Decimal("0.10"),
        tick_value=Decimal("10.00"),
        multiplier=Decimal("100"),
        # Active (liquid) months; GC is listed monthly but volume concentrates here.
        listed_months=(2, 4, 6, 8, 10, 12),
        expiry_rule=ExpiryRule.THIRD_LAST_BUSINESS_DAY,
        physically_delivered=True,
        roll_offset_days=0,
        roll_offset_business_days_before_fnd=2,
        rth_start=time(8, 20),
        rth_end=time(13, 30),
    ),
}


def get_spec(root: str) -> InstrumentSpec:
    try:
        return INSTRUMENTS[root.upper()]
    except KeyError as e:
        raise KeyError(f"Unknown instrument root '{root}'. Supported: {', '.join(INSTRUMENTS)}") from e


@dataclass(frozen=True)
class Contract:
    root: str
    year: int
    month: int
    symbol: str  # short exchange-style code, e.g. NQZ6
    long_symbol: str  # unambiguous, e.g. NQZ2026
    last_trade_date: date
    first_notice_date: date | None
    roll_date: date  # first day on which the NEXT contract is the front contract
    source: str = "computed"


def contract_for(root: str, year: int, month: int) -> Contract:
    spec = get_spec(root)
    if month not in spec.listed_months:
        raise ValueError(f"{root} does not use month {month} in its active cycle {spec.listed_months}")
    code = MONTH_CODES[month]
    if spec.expiry_rule is ExpiryRule.THIRD_FRIDAY:
        ltd = cal.business_day_on_or_before(cal.third_friday(year, month))
        fnd = None
        roll = ltd - timedelta(days=spec.roll_offset_days)
    else:
        ltd = cal.nth_last_business_day_of_month(year, month, 3)
        prev_y, prev_m = (year - 1, 12) if month == 1 else (year, month - 1)
        fnd = cal.last_business_day_of_month(prev_y, prev_m)
        roll = cal.subtract_business_days(fnd, spec.roll_offset_business_days_before_fnd)
    return Contract(
        root=spec.root,
        year=year,
        month=month,
        symbol=f"{spec.root}{code}{year % 10}",
        long_symbol=f"{spec.root}{code}{year}",
        last_trade_date=ltd,
        first_notice_date=fnd,
        roll_date=roll,
    )


def contract_chain(root: str, on: date, count: int = 4) -> list[Contract]:
    """The front contract on `on` followed by the next `count-1` contracts in the cycle."""
    spec = get_spec(root)
    out: list[Contract] = []
    y, m = on.year, on.month
    # Start one cycle back so we never skip a contract that hasn't rolled yet.
    y, m = (y - 1, m + 12 - 3) if m <= 3 else (y, m - 3)
    while len(out) < count:
        if m in spec.listed_months:
            c = contract_for(root, y, m)
            if c.roll_date > on:
                out.append(c)
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def front_contract(root: str, on: date) -> Contract:
    """The executable contract to trade on `on` (before its roll date)."""
    return contract_chain(root, on, 1)[0]


def front_contract_at(root: str, at: datetime) -> Contract:
    """The executable contract at instant `at`. Uses the Globex trade date, so the evening session
    (from 18:00 ET) already trades the next day's front contract."""
    return front_contract(root, session_at(root, at).trading_date)


def parse_symbol(symbol: str, around: date | None = None) -> Contract:
    """Parse NQZ6 / NQZ2026. One-digit years resolve to the decade closest to `around`."""
    s = symbol.strip().upper()
    for root in sorted(INSTRUMENTS, key=len, reverse=True):
        if s.startswith(root):
            rest = s[len(root) :]
            if len(rest) < 2 or rest[0] not in CODE_TO_MONTH or not rest[1:].isdigit():
                break
            month = CODE_TO_MONTH[rest[0]]
            digits = rest[1:]
            if len(digits) == 4:
                year = int(digits)
            elif len(digits) == 1:
                ref = (around or date.today()).year
                candidates = [ref - ref % 10 + int(digits) + k for k in (-10, 0, 10)]
                year = min(candidates, key=lambda y: abs(y - ref))
            else:
                break
            return contract_for(root, year, month)
    raise ValueError(f"Cannot parse futures symbol '{symbol}'")


@dataclass(frozen=True)
class SessionStatus:
    session: SessionType
    is_open: bool
    trading_date: date  # Globex trade date (session starting 18:00 ET belongs to next day)
    reason: str
    source: str = "computed"


def session_at(root: str, at: datetime) -> SessionStatus:
    """CME Globex schedule: Sun 18:00 ET -> Fri 17:00 ET with a daily 17:00-18:00 halt.
    Holidays come from the computed fallback calendar (see calendar.py)."""
    if at.tzinfo is None:
        raise ValueError("`at` must be timezone-aware")
    spec = get_spec(root)
    et = at.astimezone(ET)
    t = et.time()
    wd = et.weekday()
    # The session that opens at 18:00 ET belongs to the next calendar day...
    session_date = et.date() + timedelta(days=1) if t >= time(18, 0) else et.date()
    while session_date.weekday() >= 5:
        session_date += timedelta(days=1)
    # ...and since nothing settles on an exchange holiday (full or abbreviated), trades are booked to
    # the next business day: the Globex trade date.
    trading_date = session_date
    while not cal.is_business_day(trading_date):
        trading_date += timedelta(days=1)

    if wd == 5 or (wd == 6 and t < time(18, 0)) or (wd == 4 and t >= time(17, 0)):
        return SessionStatus(SessionType.CLOSED, False, trading_date, "weekend")
    if time(17, 0) <= t < time(18, 0):
        return SessionStatus(SessionType.MAINTENANCE, False, trading_date, "daily maintenance halt")
    if session_date in cal.full_closure_holidays(session_date.year):
        return SessionStatus(SessionType.CLOSED, False, trading_date, "exchange holiday (computed calendar)")
    if et.date() in cal.full_closure_holidays(et.date().year) and t < time(18, 0):
        return SessionStatus(SessionType.CLOSED, False, trading_date, "exchange holiday (computed calendar)")
    if et.date() in cal.abbreviated_session_holidays(et.date().year):
        if HOLIDAY_HALT <= t < time(18, 0):
            return SessionStatus(SessionType.CLOSED, False, trading_date, "holiday early halt (computed calendar)")
        if t < HOLIDAY_HALT:
            return SessionStatus(SessionType.ETH, True, trading_date, "abbreviated holiday session (computed calendar)")
    note = "early close day (computed calendar)" if trading_date in cal.early_close_dates(trading_date.year) else ""
    if et.date() == trading_date and spec.rth_start <= t < spec.rth_end:
        return SessionStatus(SessionType.RTH, True, trading_date, note or "regular trading hours")
    return SessionStatus(SessionType.ETH, True, trading_date, note or "electronic trading hours")
