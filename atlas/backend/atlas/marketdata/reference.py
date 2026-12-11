"""Reference series: instruments ATLAS reads for context but never trades (Phase 3: ZN only).

A reference instrument is NOT in `atlas.domain.instruments.INSTRUMENTS`: it has no executable
contract in ATLAS, never appears in the instrument API, cannot carry a signal (the signals table
references `instruments`), and never enters the market data pipeline that validates tradable
instruments. Its bars are stored in `market_bars` under their own root, labelled HISTORICAL, and are
validated here (tick grid, OHLC consistency, volume) before they are written.

ZN (10-Year U.S. Treasury Note futures, CBOT):
  * quarterly cycle H M U Z; price tick 1/64 point (0.015625), as Massive reports `trade_tick_size`;
  * last trading day: 7th business day before the last business day of the contract month
    (Massive's contract definitions agree for ZNZ6 2026-12-21 and ZNH7 2027-03-19);
  * first notice day: last business day of the month before the contract month;
  * ATLAS switches the reference series 2 business days before first notice (deliverable futures:
    liquidity moves before notice). This is a choice for a CONTEXT series, not an execution rule.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from atlas.domain import calendar as cal

MONTH_CODES = {3: "H", 6: "M", 9: "U", 12: "Z"}


@dataclass(frozen=True)
class ReferenceSpec:
    root: str
    name: str
    exchange: str
    tick_size: Decimal
    months: tuple[int, ...]

    def is_valid_price(self, price: Decimal) -> bool:
        q = price / self.tick_size
        return q == q.to_integral_value()


REFERENCE = {
    "ZN": ReferenceSpec("ZN", "10-Year U.S. Treasury Note", "CBOT", Decimal("0.015625"), (3, 6, 9, 12)),
}


@dataclass(frozen=True)
class ReferenceContract:
    root: str
    symbol: str
    last_trade_date: date
    first_notice_date: date
    switch_date: date  # first day on which the NEXT contract is the reference contract


def reference_contract(root: str, year: int, month: int) -> ReferenceContract:
    spec = REFERENCE[root]
    if month not in spec.months:
        raise ValueError(f"{root} has no {month} contract")
    ltd = cal.subtract_business_days(cal.last_business_day_of_month(year, month), 7)
    py, pm = (year - 1, 12) if month == 1 else (year, month - 1)
    fnd = cal.last_business_day_of_month(py, pm)
    symbol = f"{root}{MONTH_CODES[month]}{year % 10}"
    return ReferenceContract(root, symbol, ltd, fnd, cal.subtract_business_days(fnd, 2))


def reference_front(root: str, on: date) -> ReferenceContract:
    spec = REFERENCE[root]
    y, m = on.year, on.month
    for _ in range(12):
        if m in spec.months:
            c = reference_contract(root, y, m)
            if c.switch_date > on:
                return c
        m += 1
        if m > 12:
            y, m = y + 1, 1
    raise ValueError(f"no {root} reference contract after {on}")  # pragma: no cover
