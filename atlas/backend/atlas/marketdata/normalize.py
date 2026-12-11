"""ProviderEvent -> MarketEvent: UTC timestamps, contract mapping, Globex trade date, session.

The normalizer never alters prices or sizes. Anything it cannot map safely is rejected with a
QualityEvent; nothing is guessed."""

from __future__ import annotations

from dataclasses import dataclass

from atlas.domain.instruments import session_at

from .models import DataKind, EventKind, MarketEvent, ProviderEvent, QualityEvent, QualityIssue, Severity, utc
from .symbols import SymbolError, map_contract


@dataclass
class NormalizeResult:
    event: MarketEvent | None
    issues: list[QualityEvent]


class Normalizer:
    def __init__(self, provider: str, data_kind: DataKind, roots: set[str]):
        self.provider = provider
        self.data_kind = data_kind
        self.roots = roots  # instruments this stream is allowed to carry

    def _reject(self, ev: ProviderEvent, issue: QualityIssue, msg: str, sev=Severity.ERROR, root=None, sym=None):
        q = QualityEvent(
            ts=ev.ts_recv,
            provider=self.provider,
            issue=issue,
            severity=sev,
            root=root,
            contract_symbol=sym,
            message=msg,
            details={"provider_symbol": ev.provider_symbol, "kind": ev.kind.value, "seq": ev.seq},
        )
        return NormalizeResult(None, [q])

    def normalize(self, ev: ProviderEvent) -> NormalizeResult:
        try:
            ts_event, ts_recv = utc(ev.ts_event), utc(ev.ts_recv)
        except ValueError as e:
            return self._reject(ev, QualityIssue.TIMESTAMP_REGRESSION, str(e))
        try:
            mapped = map_contract(ev.provider_symbol, ts_event.date())
        except SymbolError as e:
            issue = QualityIssue.CONTINUOUS_NOT_EXECUTABLE if e.reason == "continuous" else QualityIssue.UNKNOWN_SYMBOL
            return self._reject(ev, issue, str(e))
        sym = mapped.contract.symbol
        if mapped.root not in self.roots:
            return self._reject(
                ev,
                QualityIssue.CONTRACT_MISMATCH,
                f"{sym} is not subscribed on this stream",
                Severity.CRITICAL,
                mapped.root,
                sym,
            )
        session = session_at(mapped.root, ts_event)
        if session.trading_date > mapped.contract.last_trade_date:
            return self._reject(
                ev,
                QualityIssue.EXPIRED_CONTRACT,
                f"{sym} expired on {mapped.contract.last_trade_date}, event trade date {session.trading_date}",
                Severity.CRITICAL,
                mapped.root,
                sym,
            )
        flags: set[QualityIssue] = set()
        if not session.is_open:
            if ev.kind in (EventKind.TRADE, EventKind.BAR):
                return self._reject(
                    ev,
                    QualityIssue.OUTSIDE_SESSION,
                    f"trade at {ts_event.isoformat()} while market {session.reason}",
                    Severity.ERROR,
                    mapped.root,
                    sym,
                )
            flags.add(QualityIssue.OUTSIDE_SESSION)  # pre-open / indicative quotes: kept, flagged
        return NormalizeResult(
            MarketEvent(
                provider=self.provider,
                data_kind=self.data_kind,
                kind=ev.kind,
                root=mapped.root,
                contract_symbol=sym,
                trading_date=session.trading_date,
                ts_event=ts_event,
                ts_recv=ts_recv,
                seq=ev.seq,
                price=ev.price,
                size=ev.size,
                aggressor=ev.aggressor,
                bid=ev.bid,
                ask=ev.ask,
                bid_size=ev.bid_size,
                ask_size=ev.ask_size,
                side=ev.side,
                level=ev.level,
                action=ev.action,
                open=ev.open,
                high=ev.high,
                low=ev.low,
                close=ev.close,
                volume=ev.volume,
                timeframe=ev.timeframe,
                flags=frozenset(flags),
            ),
            [],
        )
