"""The contract between the six strategies and everything else (module 11 -> Global Decision Engine).

A strategy is an ANALYTICAL module: it reads a `MarketSnapshot` and returns a `StrategyOutput`. It has
no access to the database, the network, orders or other strategies, and its output carries no
quantity, no order type and no account: nothing in it can be executed. The Global Decision Engine
(phase 5) is the only consumer that may combine outputs, and signals (phase 7) stay behind the LIVE
data gate.

`strength` is a score in [0, 1], not a probability; `confidence_calibrated` is always False.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Protocol

from .series import BarSeries

STRATEGY_NAMES = (
    "trend_following",
    "mean_reversion",
    "breakout",
    "liquidity_order_flow",
    "statistical_momentum",
    "macro_intermarket",
)


class Direction(StrEnum):
    BULLISH = "bullish"
    BEARISH = "bearish"
    NEUTRAL = "neutral"


class Status(StrEnum):
    OK = "ok"  # evaluated on everything the strategy needs
    PARTIAL = "partial"  # evaluated, but some inputs are missing (listed in evidence)
    INSUFFICIENT_DATA = "insufficient_data"  # not enough closed bars
    DATA_UNAVAILABLE = "data_unavailable"  # the data the strategy needs does not exist in this feed
    ERROR = "error"  # the strategy raised; isolated by the runner


NON_EVALUATED = {Status.INSUFFICIENT_DATA, Status.DATA_UNAVAILABLE, Status.ERROR}


@dataclass(frozen=True)
class MacroContext:
    """Macro and event inputs. Filled by the Macro / News / Economic Surprise engines (phase 6).
    Until then the snapshot carries None and Macro & Intermarket reports status PARTIAL."""

    as_of: datetime
    events: tuple[dict, ...] = ()
    surprises: tuple[dict, ...] = ()
    regime: str | None = None


@dataclass(frozen=True)
class MarketSnapshot:
    """Everything a strategy may see at `as_of`: CLOSED bars only (each series ends with the last bar
    whose close time is <= as_of), the executable contract, and the source labels."""

    root: str
    contract: str  # executable contract, e.g. ESH7 (never a continuous series)
    as_of: datetime
    tick_size: Decimal
    data_kind: str  # live | delayed | historical | simulated
    usable_for_signals: bool
    bars: dict[str, BarSeries]  # timeframe -> series ("5m", "15m", "1h", "1d")
    references: dict[str, dict[str, BarSeries]] = field(default_factory=dict)  # root -> timeframe -> series
    macro: MacroContext | None = None
    # order-flow inputs (aggressor-side volume, book) - None when the feed has none (bars-only history)
    orderflow: dict | None = None


# --- tick grid -------------------------------------------------------------------------------------
def to_tick(price: float | Decimal, tick: Decimal, mode: str = "nearest") -> Decimal:
    q = Decimal(str(price)) / tick
    rounding = {"nearest": ROUND_HALF_UP, "down": ROUND_FLOOR, "up": ROUND_CEILING}[mode]
    return q.to_integral_value(rounding=rounding) * tick


def on_grid(price: Decimal, tick: Decimal) -> bool:
    q = price / tick
    return q == q.to_integral_value()


@dataclass(frozen=True)
class Setup:
    """Where the idea would be right and where it is wrong. Prices are on the contract's tick grid.
    It is not an order: there is no quantity, no order type, no time in force."""

    side: str  # "long" | "short"
    entry_low: Decimal
    entry_high: Decimal
    invalidation: Decimal  # price at which the idea is wrong
    targets: tuple[Decimal, ...]
    timeframe: str
    horizon_bars: int  # how long the idea stays meaningful, in bars of `timeframe`

    def check(self, tick: Decimal) -> None:
        prices = (self.entry_low, self.entry_high, self.invalidation, *self.targets)
        if not all(on_grid(p, tick) for p in prices):
            raise ValueError(f"setup price off the {tick} tick grid: {prices}")
        if self.entry_low > self.entry_high:
            raise ValueError("entry_low above entry_high")
        if not self.targets:
            raise ValueError("a setup needs at least one target")
        if self.side == "long":
            ok = self.invalidation < self.entry_low and all(t > self.entry_high for t in self.targets)
        elif self.side == "short":
            ok = self.invalidation > self.entry_high and all(t < self.entry_low for t in self.targets)
        else:
            raise ValueError(f"unknown side {self.side}")
        if not ok:
            raise ValueError(f"inconsistent {self.side} setup: {prices}")
        if list(self.targets) != sorted(self.targets, reverse=self.side == "short"):
            raise ValueError("targets must move away from the entry")
        if self.horizon_bars <= 0:
            raise ValueError("horizon_bars must be positive")

    def reward_risk(self) -> float:
        """Reward/risk of the first target measured from the middle of the entry zone."""
        mid = (self.entry_low + self.entry_high) / 2
        risk = abs(mid - self.invalidation)
        return float(abs(self.targets[0] - mid) / risk) if risk > 0 else 0.0

    def as_dict(self) -> dict:
        return {
            "side": self.side,
            "entry_low": str(self.entry_low),
            "entry_high": str(self.entry_high),
            "invalidation": str(self.invalidation),
            "targets": [str(t) for t in self.targets],
            "timeframe": self.timeframe,
            "horizon_bars": self.horizon_bars,
            "reward_risk_t1": round(self.reward_risk(), 2),
        }


def json_safe(x):
    """Strict-JSON value: NaN -> None, +-inf -> "inf"/"-inf", numpy scalars -> Python, floats rounded."""
    if isinstance(x, dict):
        return {str(k): json_safe(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [json_safe(v) for v in x]
    if hasattr(x, "item") and not isinstance(x, (str, bytes)):  # numpy scalar
        x = x.item()
    if isinstance(x, float):
        if x != x:
            return None
        if x in (float("inf"), float("-inf")):
            return "inf" if x > 0 else "-inf"
        return round(x, 6)
    if isinstance(x, Decimal):
        return str(x)
    return x


def ev(name: str, value, note: str = "") -> dict:
    """One piece of evidence, already strict-JSON safe."""
    return {"name": name, "value": json_safe(value), "note": note}


@dataclass
class StrategyOutput:
    module: str
    instrument: str
    contract: str
    timestamp: datetime  # = snapshot.as_of
    status: Status
    direction: Direction
    strength: float
    regime: str | None
    setup: Setup | None
    evidence: list[dict]
    invalidation: list[str]
    data_kind: str
    usable_for_signals: bool
    strategy_version: str
    params_hash: str
    confidence_calibrated: bool = False

    def __post_init__(self) -> None:
        if self.module not in STRATEGY_NAMES:
            raise ValueError(f"unknown strategy {self.module}")
        if self.confidence_calibrated:
            raise ValueError("strategy scores are never calibrated probabilities")
        if not 0.0 <= self.strength <= 1.0 or self.strength != self.strength:
            raise ValueError(f"strength must be in [0, 1], got {self.strength}")
        if self.status in NON_EVALUATED and (
            self.direction != Direction.NEUTRAL or self.strength != 0.0 or self.setup is not None
        ):
            raise ValueError(f"a {self.status} output must be neutral, with strength 0 and no setup")
        if self.setup is not None:
            want = {Direction.BULLISH: "long", Direction.BEARISH: "short"}.get(self.direction)
            if want != self.setup.side:
                raise ValueError("setup side must match the direction (no setup when neutral)")
        if self.data_kind != "live" and self.usable_for_signals:
            raise ValueError("only LIVE data can be usable for signals")

    def as_dict(self) -> dict:
        return {
            "module": self.module,
            "instrument": self.instrument,
            "contract": self.contract,
            "timestamp": self.timestamp.isoformat(),
            "status": self.status.value,
            "direction": self.direction.value,
            "strength": round(self.strength, 4),
            "confidence_calibrated": False,
            "regime": self.regime,
            "setup": self.setup.as_dict() if self.setup else None,
            "evidence": json_safe(self.evidence),
            "invalidation": self.invalidation,
            "data_kind": self.data_kind,
            "usable_for_signals": self.usable_for_signals,
            "strategy_version": self.strategy_version,
            "params_hash": self.params_hash,
        }


def params_hash(params) -> str:
    data = asdict(params) if is_dataclass(params) else dict(params)
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()[:16]


class Strategy(Protocol):
    name: str
    version: str
    params: object

    def evaluate(self, snap: MarketSnapshot) -> StrategyOutput: ...


class BaseStrategy:
    """Shared output construction. Subclasses implement `_evaluate` and return (status, direction,
    strength, regime, setup, evidence, invalidation)."""

    name = ""
    version = "1"
    Params: type = object
    needs: dict[str, int] = {}  # timeframe -> minimum closed bars

    def __init__(self, params=None):
        self.params = params if params is not None else self.Params()

    def describe(self) -> dict:
        return {
            "name": self.name,
            "version": self.version,
            "params": {f.name: getattr(self.params, f.name) for f in fields(self.params)},
            "params_hash": params_hash(self.params),
            "needs": self.needs,
        }

    def output(
        self,
        snap: MarketSnapshot,
        status: Status,
        direction=Direction.NEUTRAL,
        strength=0.0,
        regime=None,
        setup=None,
        evidence=None,
        invalidation=None,
    ) -> StrategyOutput:
        if setup is not None:
            setup.check(snap.tick_size)
        return StrategyOutput(
            module=self.name,
            instrument=snap.root,
            contract=snap.contract,
            timestamp=snap.as_of,
            status=status,
            direction=direction,
            strength=float(min(max(strength, 0.0), 1.0)),
            regime=regime,
            setup=setup,
            evidence=evidence or [],
            invalidation=invalidation or [],
            data_kind=snap.data_kind,
            usable_for_signals=snap.usable_for_signals and snap.data_kind == "live",
            strategy_version=self.version,
            params_hash=params_hash(self.params),
        )

    def missing(self, snap: MarketSnapshot) -> list[str]:
        out = []
        for tf, n in self.needs.items():
            s = snap.bars.get(tf)
            have = 0 if s is None else len(s)
            if have < n:
                out.append(f"{tf}: {have} closed bars, needs {n}")
        return out

    def evaluate(self, snap: MarketSnapshot) -> StrategyOutput:
        short = self.missing(snap)
        if short:
            return self.output(snap, Status.INSUFFICIENT_DATA, evidence=[ev("bars", None, s) for s in short])
        return self._evaluate(snap)

    def _evaluate(self, snap: MarketSnapshot) -> StrategyOutput:  # pragma: no cover - abstract
        raise NotImplementedError
