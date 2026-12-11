"""Runs the six strategies on one snapshot, each isolated: an exception in one strategy becomes that
strategy's ERROR output and never stops the others. The runner only collects outputs; combining them
is the Global Decision Engine's job (phase 5)."""

from __future__ import annotations

import logging
import time

from .breakout import Breakout
from .contracts import STRATEGY_NAMES, Direction, MarketSnapshot, Status, StrategyOutput, ev, params_hash
from .liquidity import LiquidityOrderFlow
from .macro_intermarket import MacroIntermarket
from .mean_reversion import MeanReversion
from .momentum import StatisticalMomentum
from .trend import TrendFollowing

log = logging.getLogger("atlas.strategies")

STRATEGY_CLASSES = (
    TrendFollowing,
    MeanReversion,
    Breakout,
    LiquidityOrderFlow,
    StatisticalMomentum,
    MacroIntermarket,
)
assert tuple(c.name for c in STRATEGY_CLASSES) == STRATEGY_NAMES  # exactly the six approved strategies


def default_strategies() -> list:
    return [cls() for cls in STRATEGY_CLASSES]


def run_all(snap: MarketSnapshot, strategies=None) -> list[StrategyOutput]:
    strategies = strategies if strategies is not None else default_strategies()
    out = []
    for s in strategies:
        t0 = time.perf_counter()
        try:
            res = s.evaluate(snap)
        except Exception as e:  # isolate: one broken strategy must not hide the others
            log.exception("strategy_failed", extra={"strategy": s.name, "root": snap.root})
            res = StrategyOutput(
                module=s.name,
                instrument=snap.root,
                contract=snap.contract,
                timestamp=snap.as_of,
                status=Status.ERROR,
                direction=Direction.NEUTRAL,
                strength=0.0,
                regime=None,
                setup=None,
                evidence=[ev("error", type(e).__name__, str(e)[:300])],
                invalidation=[],
                data_kind=snap.data_kind,
                usable_for_signals=False,
                strategy_version=s.version,
                params_hash=params_hash(s.params),
            )
        res.evidence.append(ev("runtime_ms", round((time.perf_counter() - t0) * 1000, 2)))
        out.append(res)
    return out
