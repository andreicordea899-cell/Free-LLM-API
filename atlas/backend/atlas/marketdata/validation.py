"""Stream validation: duplicates, sequence gaps (missing ticks), out-of-order events, invalid
prices/sizes, spikes, crossed quotes, abnormal volume, delayed and future timestamps.

Policy: an event is either ACCEPTED (possibly with warning flags) or REJECTED. Rejected events
never reach candles, signals or the normalized tables; every decision produces a QualityEvent.
Missing data is reported, never filled in.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from atlas.domain.instruments import get_spec

from .models import EventKind, MarketEvent, QualityEvent, QualityIssue, Severity


class SequenceScope(StrEnum):
    INSTRUMENT = "instrument"  # one contiguous sequence per contract: gaps, duplicates and reordering detectable
    FEED = "feed"  # sequence shared by a whole channel: duplicates detectable, gaps are not (other symbols)
    NONE = "none"  # no sequence: duplicates detected by content


@dataclass(frozen=True)
class ValidationConfig:
    max_jump_pct: Decimal = Decimal("0.03")  # between consecutive accepted trades
    level_shift_confirmations: int = 3  # consistent "spikes" needed to accept a genuine new level
    max_trade_size: int = 2000  # flag above this (accepted, ABNORMAL_VOLUME)
    max_spread_ticks: int = 20  # flag above this (WIDE_SPREAD)
    delay_threshold_ms: float = 2000.0  # ts_recv - ts_event above this: DELAYED_EVENT flag
    future_skew_ms: float = 2000.0  # ts_event after ts_recv by more than this: rejected
    timestamp_tolerance_ms: float = 1000.0  # regression tolerated (flagged) without sequence numbers
    dedupe_window: int = 5000
    max_tracked_gaps: int = 10000


DEFAULT_CONFIG: dict[str, ValidationConfig] = {
    "ES": ValidationConfig(max_trade_size=3000),
    "NQ": ValidationConfig(max_trade_size=1500),
    "GC": ValidationConfig(max_trade_size=1000),
}


@dataclass
class ValidationResult:
    event: MarketEvent | None  # None => rejected
    issues: list[QualityEvent] = field(default_factory=list)

    @property
    def accepted(self) -> bool:
        return self.event is not None


@dataclass
class _State:
    last_seq: int | None = None
    last_ts: datetime | None = None
    last_trade_price: Decimal | None = None
    spike_prices: list[Decimal] = field(default_factory=list)
    missing: OrderedDict = field(default_factory=OrderedDict)  # seq -> detected-at
    seen: OrderedDict = field(default_factory=OrderedDict)  # dedupe keys


class StreamValidator:
    """Stateful validator for one provider stream. Thread-unsafe by design (one per pipeline)."""

    def __init__(
        self,
        provider: str,
        scope: SequenceScope,
        configs: dict[str, ValidationConfig] | None = None,
        expected_delay_ms: float | None = 0.0,
    ):
        self.provider = provider
        self.scope = scope
        self.configs = configs or DEFAULT_CONFIG
        # Delay that the source's licence implies (e.g. 600 000 ms for 10-minute delayed data). Only
        # delay BEYOND it is flagged as DELAYED_EVENT. None: no wall-clock expectation (historical).
        self.expected_delay_ms = expected_delay_ms
        self._states: dict[tuple[str, str], _State] = {}
        self._feed_seen: OrderedDict = OrderedDict()

    def reset_sequence(self, contract_symbol: str | None = None) -> None:
        """After a reconnect a provider may restart sequences; gaps are then measured afresh."""
        for (sym, _kind), st in self._states.items():  # only the "_seq" states carry a sequence
            if contract_symbol is None or sym == contract_symbol:
                st.last_seq = None

    def missing_count(self, contract_symbol: str) -> int:
        return sum(len(st.missing) for (sym, _), st in self._states.items() if sym == contract_symbol)

    # -- helpers -------------------------------------------------------------------------------
    def _q(self, ev: MarketEvent, issue: QualityIssue, sev: Severity, msg: str, **details) -> QualityEvent:
        return QualityEvent(
            ts=ev.ts_recv,
            provider=self.provider,
            issue=issue,
            severity=sev,
            root=ev.root,
            contract_symbol=ev.contract_symbol,
            message=msg,
            details={"seq": ev.seq, "kind": ev.kind.value, "ts_event": ev.ts_event.isoformat(), **details},
        )

    @staticmethod
    def _remember(od: OrderedDict, key, limit: int) -> None:
        od[key] = True
        if len(od) > limit:
            od.popitem(last=False)

    @staticmethod
    def _content_key(ev: MarketEvent):
        return (
            ev.kind,
            ev.ts_event,
            ev.price,
            ev.size,
            ev.aggressor,
            ev.bid,
            ev.ask,
            ev.bid_size,
            ev.ask_size,
            ev.side,
            ev.level,
            ev.action,
            ev.open,
            ev.high,
            ev.low,
            ev.close,
            ev.volume,
            ev.timeframe,
        )

    # -- main entry ----------------------------------------------------------------------------
    def validate(self, ev: MarketEvent) -> ValidationResult:
        cfg = self.configs.get(ev.root, ValidationConfig())
        spec = get_spec(ev.root)
        # Content state (last price, last timestamp) is per contract and event kind; the INSTRUMENT
        # sequence is one counter per contract shared by all event kinds.
        st = self._states.setdefault((ev.contract_symbol, ev.kind.value), _State())
        sq = self._states.setdefault((ev.contract_symbol, "_seq"), _State())
        issues: list[QualityEvent] = []
        flags = set(ev.flags)

        def reject(issue: QualityIssue, msg: str, sev: Severity = Severity.ERROR, **d) -> ValidationResult:
            issues.append(self._q(ev, issue, sev, msg, **d))
            return ValidationResult(None, issues)

        def flag(issue: QualityIssue, msg: str, sev: Severity = Severity.WARNING, **d) -> None:
            flags.add(issue)
            issues.append(self._q(ev, issue, sev, msg, **d))

        # 1. duplicates / ordering / gaps. Sequence state is committed as soon as the event has
        # arrived: an event later rejected for its content was received, so it is not "missing".
        fills_gap = False
        if ev.seq is not None and self.scope == SequenceScope.INSTRUMENT:
            if sq.last_seq is not None and ev.seq <= sq.last_seq:
                if ev.seq in sq.missing:
                    del sq.missing[ev.seq]
                    fills_gap = True
                    flag(QualityIssue.OUT_OF_ORDER, f"late event seq {ev.seq} filled a gap", Severity.INFO)
                elif ev.seq == sq.last_seq or ev.seq in sq.seen:
                    return reject(QualityIssue.DUPLICATE, f"duplicate seq {ev.seq}", Severity.WARNING)
                else:
                    return reject(QualityIssue.OUT_OF_ORDER, f"seq {ev.seq} older than last {sq.last_seq}")
            elif sq.last_seq is not None and ev.seq > sq.last_seq + 1:
                n = ev.seq - sq.last_seq - 1
                for s in range(sq.last_seq + 1, min(ev.seq, sq.last_seq + 1 + cfg.max_tracked_gaps)):
                    self._remember(sq.missing, s, cfg.max_tracked_gaps)
                issues.append(
                    self._q(
                        ev,
                        QualityIssue.SEQUENCE_GAP,
                        Severity.WARNING,
                        f"{n} event(s) missing before seq {ev.seq}",
                        missing=n,
                        from_seq=sq.last_seq + 1,
                        to_seq=ev.seq - 1,
                    )
                )
                flags.add(QualityIssue.SEQUENCE_GAP)
            self._remember(sq.seen, ev.seq, cfg.dedupe_window)
            if not fills_gap:
                sq.last_seq = ev.seq
        elif ev.seq is not None and self.scope == SequenceScope.FEED:
            key = (ev.contract_symbol, ev.kind, ev.seq)
            if key in self._feed_seen:
                return reject(QualityIssue.DUPLICATE, f"duplicate seq {ev.seq}", Severity.WARNING)
            self._remember(self._feed_seen, key, cfg.dedupe_window)
        else:
            key = self._content_key(ev)
            if key in st.seen:
                return reject(QualityIssue.DUPLICATE, "identical event already received", Severity.WARNING)
            self._remember(st.seen, key, cfg.dedupe_window)

        # 2. timestamps
        skew_ms = (ev.ts_event - ev.ts_recv).total_seconds() * 1000
        if skew_ms > cfg.future_skew_ms:
            return reject(QualityIssue.FUTURE_TIMESTAMP, f"event time {skew_ms:.0f} ms after receive time")
        if self.expected_delay_ms is not None and ev.latency_ms > cfg.delay_threshold_ms + self.expected_delay_ms:
            flag(QualityIssue.DELAYED_EVENT, f"event arrived {ev.latency_ms:.0f} ms late", latency_ms=ev.latency_ms)
        if not fills_gap and st.last_ts is not None and ev.ts_event < st.last_ts:
            back_ms = (st.last_ts - ev.ts_event).total_seconds() * 1000
            if ev.seq is not None and self.scope == SequenceScope.INSTRUMENT:
                flag(QualityIssue.TIMESTAMP_REGRESSION, f"timestamp {back_ms:.0f} ms earlier than previous event")
            elif back_ms > cfg.timestamp_tolerance_ms:
                return reject(QualityIssue.OUT_OF_ORDER, f"event {back_ms:.0f} ms older than the previous one")
            else:
                flag(QualityIssue.TIMESTAMP_REGRESSION, f"timestamp {back_ms:.0f} ms earlier than previous event")

        # 3. content
        if ev.kind == EventKind.TRADE:
            res = self._check_trade(ev, st, cfg, spec, reject, flag)
            if res is not None:
                return res
        elif ev.kind == EventKind.QUOTE:
            res = self._check_quote(ev, cfg, spec, reject, flag)
            if res is not None:
                return res
        elif ev.kind == EventKind.BAR:
            res = self._check_bar(ev, cfg, spec, reject, flag)
            if res is not None:
                return res
        elif ev.kind == EventKind.BOOK:
            if ev.price is not None and (ev.price <= 0 or not spec.is_valid_price(ev.price)):
                return reject(QualityIssue.OFF_TICK, f"book price {ev.price} not on the {spec.tick_size} grid")
            if ev.size is not None and ev.size < 0:
                return reject(QualityIssue.INVALID_SIZE, f"negative book size {ev.size}")

        # 4. commit state
        if not fills_gap and (st.last_ts is None or ev.ts_event > st.last_ts):
            st.last_ts = ev.ts_event
        return ValidationResult(replace(ev, flags=frozenset(flags)), issues)

    def _check_bar(self, ev, cfg, spec, reject, flag):
        from .candles import TIMEFRAME_SECONDS  # noqa: PLC0415

        o, h, lo, c = ev.open, ev.high, ev.low, ev.close
        if ev.timeframe not in TIMEFRAME_SECONDS:
            return reject(QualityIssue.INVALID_PRICE, f"bar with unsupported timeframe {ev.timeframe!r}")
        if None in (o, h, lo, c) or min(o, h, lo, c) <= 0:
            return reject(QualityIssue.INVALID_PRICE, f"bar with missing/invalid prices o={o} h={h} l={lo} c={c}")
        for name, v in (("open", o), ("high", h), ("low", lo), ("close", c)):
            if not spec.is_valid_price(v):
                return reject(QualityIssue.OFF_TICK, f"bar {name} {v} not on the {spec.tick_size} tick grid")
        if h < max(o, c, lo) or lo > min(o, c, h):
            return reject(QualityIssue.INVALID_PRICE, f"inconsistent bar o={o} h={h} l={lo} c={c}")
        if ev.volume is None or ev.volume < 0:
            return reject(QualityIssue.INVALID_SIZE, f"invalid bar volume {ev.volume}")
        return None

    def _check_trade(self, ev, st: _State, cfg, spec, reject, flag):
        if ev.price is None or ev.price <= 0:
            return reject(QualityIssue.INVALID_PRICE, f"invalid trade price {ev.price}")
        if not spec.is_valid_price(ev.price):
            return reject(QualityIssue.OFF_TICK, f"trade price {ev.price} not on the {spec.tick_size} tick grid")
        if ev.size is None or ev.size <= 0:
            return reject(QualityIssue.INVALID_SIZE, f"invalid trade size {ev.size}")
        if ev.size > cfg.max_trade_size:
            flag(QualityIssue.ABNORMAL_VOLUME, f"trade size {ev.size} above {cfg.max_trade_size}", size=ev.size)
        ref = st.last_trade_price
        if ref is not None and abs(ev.price - ref) / ref > cfg.max_jump_pct:
            # A genuine fast move is confirmed by consecutive prints at the new level; a bad print is not.
            st.spike_prices.append(ev.price)
            recent = st.spike_prices[-cfg.level_shift_confirmations :]
            consistent = len(recent) == cfg.level_shift_confirmations and (max(recent) - min(recent)) / ref <= (
                cfg.max_jump_pct / 6
            )
            if not consistent:
                return reject(
                    QualityIssue.PRICE_SPIKE,
                    f"price {ev.price} jumps {abs(ev.price - ref) / ref:.2%} from {ref}",
                    reference=str(ref),
                )
            flag(
                QualityIssue.PRICE_LEVEL_SHIFT, f"new price level {ev.price} confirmed (was {ref})", reference=str(ref)
            )
        st.spike_prices.clear()
        st.last_trade_price = ev.price
        return None

    def _check_quote(self, ev, cfg, spec, reject, flag):
        for name, px in (("bid", ev.bid), ("ask", ev.ask)):
            if px is not None and (px <= 0 or not spec.is_valid_price(px)):
                return reject(QualityIssue.OFF_TICK, f"{name} {px} not on the {spec.tick_size} grid")
        for name, sz in (("bid_size", ev.bid_size), ("ask_size", ev.ask_size)):
            if sz is not None and sz < 0:
                return reject(QualityIssue.INVALID_SIZE, f"negative {name} {sz}")
        if ev.bid is not None and ev.ask is not None:
            if ev.bid > ev.ask:
                return reject(QualityIssue.CROSSED_QUOTE, f"crossed quote bid {ev.bid} > ask {ev.ask}")
            if ev.bid == ev.ask:
                flag(QualityIssue.LOCKED_QUOTE, f"locked quote at {ev.bid}")
            elif (ev.ask - ev.bid) / spec.tick_size > cfg.max_spread_ticks:
                flag(QualityIssue.WIDE_SPREAD, f"spread {(ev.ask - ev.bid) / spec.tick_size:.0f} ticks")
        return None


def gap_since(last: datetime | None, now: datetime, timeout_s: float) -> timedelta | None:
    if last is None:
        return None
    gap = now - last
    return gap if gap.total_seconds() > timeout_s else None
