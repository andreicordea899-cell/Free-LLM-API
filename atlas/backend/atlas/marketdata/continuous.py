"""Continuous historical series for ANALYSIS ONLY.

A continuous series stitches consecutive contracts at their roll dates. It is never executable:
its bars carry contract_symbol="" (enforced by a database constraint) and source_contract says
which real contract each bar came from. Two methods:
  * unadjusted      - prices exactly as traded; jumps at every roll;
  * back_adjusted   - every bar before a roll is shifted by the price difference between the new
                      and the old contract at the roll, so the latest segment shows real prices.
                      Differences are multiples of the tick, so the series stays on the tick grid.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal

from atlas.domain.instruments import front_contract

from .models import Bar


@dataclass(frozen=True)
class RollPoint:
    trading_date: date
    ts: datetime
    from_contract: str
    to_contract: str
    adjustment: Decimal  # new - old at the roll (0 for unadjusted)
    reference: str  # how the adjustment was measured


class ContinuousError(ValueError):
    pass


def active_contract(root: str, trading_date: date) -> str:
    return front_contract(root, trading_date).symbol


def build_continuous(root: str, bars: list[Bar], method: str = "back_adjusted") -> tuple[list[Bar], list[RollPoint]]:
    """`bars`: bars of several contracts of one root and one timeframe (any order)."""
    if method not in ("back_adjusted", "unadjusted"):
        raise ContinuousError(f"unknown method {method}")
    series = "continuous_back_adjusted" if method == "back_adjusted" else "continuous_unadjusted"
    by_contract: dict[str, dict[datetime, Bar]] = {}
    for b in bars:
        if b.root != root or b.series != "contract":
            raise ContinuousError("build_continuous takes contract bars of a single root")
        by_contract.setdefault(b.contract_symbol, {})[b.ts] = b
    timeline = sorted({b.ts for b in bars})
    selected: list[Bar] = []
    for ts in timeline:
        candidates = [c[ts] for c in by_contract.values() if ts in c]
        if not candidates:
            continue
        want = active_contract(root, candidates[0].trading_date)
        chosen = next((b for b in candidates if b.contract_symbol == want), None)
        if chosen is not None:
            selected.append(chosen)

    rolls: list[RollPoint] = []
    for prev, cur in zip(selected, selected[1:], strict=False):
        if cur.contract_symbol == prev.contract_symbol:
            continue
        new_at_prev = by_contract[cur.contract_symbol].get(prev.ts)
        if new_at_prev is not None:
            adj, ref = new_at_prev.close - prev.close, f"closes at {prev.ts.isoformat()}"
        else:
            adj, ref = cur.open - prev.close, "new open minus old close (no overlapping bar)"
        rolls.append(
            RollPoint(
                cur.trading_date,
                cur.ts,
                prev.contract_symbol,
                cur.contract_symbol,
                adj if method == "back_adjusted" else Decimal(0),
                ref,
            )
        )

    out: list[Bar] = []
    roll_idx = 0
    cumulative = sum((r.adjustment for r in rolls), Decimal(0))
    for b in selected:
        while roll_idx < len(rolls) and b.ts >= rolls[roll_idx].ts:
            cumulative -= rolls[roll_idx].adjustment
            roll_idx += 1
        shift = cumulative
        out.append(
            replace(
                b,
                series=series,
                contract_symbol="",
                source_contract=b.contract_symbol,
                open=b.open + shift,
                high=b.high + shift,
                low=b.low + shift,
                close=b.close + shift,
            )
        )
    return out, rolls
