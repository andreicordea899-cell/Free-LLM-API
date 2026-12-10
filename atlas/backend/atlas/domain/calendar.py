"""US exchange holiday calendar for CME Globex, computed.

This is a *fallback* calendar used when no provider supplies the official
schedule. Two kinds of holidays are distinguished:
  * full closures (New Year, Good Friday, Christmas): Globex closed all day;
  * abbreviated sessions (MLK, Presidents, Memorial, Juneteenth, July 4, Labor,
    Thanksgiving): Globex trades but halts early (12:00 CT = 13:00 ET) and there
    is no regular session / settlement on that date.
Both kinds are non-business days for expiry / notice-date arithmetic.
The day after Thanksgiving is an early-close day (halt time per asset class in
instruments.py, unverified against the current-year CME notice).
CME occasionally changes these (e.g. a Good Friday session when payrolls are
released), so provider-published schedules must override this calendar.
Anything derived from this module is marked source="computed" so it is never
confused with exchange-published data.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import date, time, timedelta
from enum import StrEnum
from functools import lru_cache


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """n-th (1-based) given weekday (Mon=0) of a month."""
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm (Meeus/Jones/Butcher)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month, day = divmod(h + l_ - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _observed(d: date) -> date:
    """Saturday holidays observed Friday, Sunday holidays observed Monday."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@lru_cache(maxsize=64)
def full_closure_holidays(year: int) -> frozenset[date]:
    days = {
        easter_sunday(year) - timedelta(days=2),  # Good Friday
        _observed(date(year, 12, 25)),  # Christmas
    }
    # New Year's Day: when Jan 1 is a Saturday it is not observed on Dec 31.
    ny = date(year, 1, 1)
    if ny.weekday() != 5:
        days.add(_observed(ny))
    return frozenset(days)


@lru_cache(maxsize=64)
def abbreviated_session_holidays(year: int) -> frozenset[date]:
    days = {
        _nth_weekday(year, 1, 0, 3),  # Martin Luther King Jr. Day
        _nth_weekday(year, 2, 0, 3),  # Presidents' Day
        _last_weekday(year, 5, 0),  # Memorial Day
        _observed(date(year, 7, 4)),  # Independence Day
        _nth_weekday(year, 9, 0, 1),  # Labor Day
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving
    }
    if year >= 2022:
        days.add(_observed(date(year, 6, 19)))  # Juneteenth
    return frozenset(days)


@lru_cache(maxsize=64)
def exchange_holidays(year: int) -> frozenset[date]:
    """All non-settlement days (full closures + abbreviated-session holidays)."""
    return full_closure_holidays(year) | abbreviated_session_holidays(year)


@lru_cache(maxsize=64)
def early_close_dates(year: int) -> frozenset[date]:
    return frozenset({_nth_weekday(year, 11, 3, 4) + timedelta(days=1)})


def is_business_day(d: date) -> bool:
    return d.weekday() < 5 and d not in exchange_holidays(d.year)


def previous_business_day(d: date) -> date:
    d -= timedelta(days=1)
    while not is_business_day(d):
        d -= timedelta(days=1)
    return d


def business_day_on_or_before(d: date) -> date:
    while not is_business_day(d):
        d -= timedelta(days=1)
    return d


def last_business_day_of_month(year: int, month: int) -> date:
    end = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return business_day_on_or_before(end)


def nth_last_business_day_of_month(year: int, month: int, n: int) -> date:
    d = last_business_day_of_month(year, month)
    for _ in range(n - 1):
        d = previous_business_day(d)
    return d


def subtract_business_days(d: date, n: int) -> date:
    for _ in range(n):
        d = previous_business_day(d)
    return d


def third_friday(year: int, month: int) -> date:
    return _nth_weekday(year, month, 4, 3)


# --- Authoritative overrides -------------------------------------------------------------------
# The computed calendar above is a fallback. Exchange-published schedules (CME holiday notices,
# provider calendars) are loaded as overrides and always win over the computed rules.


class DayKind(StrEnum):
    NORMAL = "normal"
    CLOSED = "closed"  # no trading at all on this calendar day
    ABBREVIATED = "abbreviated"  # holiday: trades until an early halt, no settlement that day
    EARLY_CLOSE = "early_close"  # business day (settles) with an early halt


@dataclass(frozen=True)
class CalendarOverride:
    day: date
    root: str  # instrument root, or "*" for every instrument
    kind: DayKind
    halt_et: time | None = None  # for ABBREVIATED / EARLY_CLOSE (US Eastern time)
    source: str = "cme_official"
    reference: str = ""  # URL / notice id the entry was taken from


_overrides: dict[tuple[date, str], CalendarOverride] = {}
_lock = threading.Lock()


def set_overrides(items: list[CalendarOverride]) -> None:
    """Replace the active override set (loaded from the database at startup / on change)."""
    for o in items:
        if o.kind in (DayKind.ABBREVIATED, DayKind.EARLY_CLOSE) and o.halt_et is None:
            raise ValueError(f"override {o.day} {o.root}: {o.kind} needs halt_et")
    with _lock:
        _overrides.clear()
        _overrides.update({(o.day, o.root): o for o in items})


def get_override(root: str, d: date) -> CalendarOverride | None:
    with _lock:
        return _overrides.get((d, root)) or _overrides.get((d, "*"))


def active_overrides() -> list[CalendarOverride]:
    with _lock:
        return sorted(_overrides.values(), key=lambda o: (o.day, o.root))
