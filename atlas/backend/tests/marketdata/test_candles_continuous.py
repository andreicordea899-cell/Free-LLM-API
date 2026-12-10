from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.domain.instruments import get_spec
from atlas.marketdata.candles import CandleBuilder, abnormal_volume, bars_from_trades, resample
from atlas.marketdata.continuous import ContinuousError, build_continuous
from atlas.marketdata.models import Bar, DataKind, QualityIssue
from atlas.marketdata.normalize import Normalizer
from atlas.marketdata.validation import SequenceScope, StreamValidator

from .helpers import T0, trade


def accepted(events):
    n = Normalizer("test", DataKind.HISTORICAL, {"ES", "NQ", "GC"})
    v = StreamValidator("test", SequenceScope.INSTRUMENT)
    out = []
    for e in events:
        r = n.normalize(e)
        if r.event:
            vr = v.validate(r.event)
            if vr.event:
                out.append(vr.event)
    return out


def test_one_minute_bars_ohlcv():
    evs = accepted(
        [
            trade(price="6000.00", size=2, seq=1, t=0),
            trade(price="6001.00", size=1, seq=2, t=10),
            trade(price="5999.50", size=3, seq=3, t=30),
            trade(price="6000.25", size=1, seq=4, t=59.9),
            trade(price="6002.00", size=5, seq=5, t=61),
        ]
    )
    bars = bars_from_trades(evs, "test", DataKind.HISTORICAL)
    assert len(bars) == 2
    b = bars[0]
    assert b.ts == T0 and (b.open, b.high, b.low, b.close) == (
        Decimal("6000.00"),
        Decimal("6001.00"),
        Decimal("5999.50"),
        Decimal("6000.25"),
    )
    assert (b.volume, b.trade_count, b.trading_date) == (7, 4, date(2026, 12, 8))
    assert bars[1].ts == T0 + timedelta(minutes=1) and bars[1].volume == 5


def test_no_trades_means_no_bar():
    evs = accepted([trade(seq=1, t=0), trade(seq=2, t=300, price="6000.50")])  # 5 quiet minutes
    bars = bars_from_trades(evs, "test", DataKind.HISTORICAL)
    assert [b.ts for b in bars] == [T0, T0 + timedelta(minutes=5)]  # nothing invented in between


def test_gap_marks_bar_and_late_trade_does_not_rewrite():
    b = CandleBuilder("test", DataKind.HISTORICAL)
    evs = accepted([trade(seq=1, t=0), trade(seq=4, t=5), trade(seq=5, t=65)])
    done = []
    for e in evs:
        d, _ = b.on_trade(e)
        done += d
    assert done[0].has_gaps is True
    late = accepted([trade(seq=1, t=0)])[0]  # fresh validator: valid trade, but its minute is closed
    d, issues = b.on_trade(late)
    assert d == [] and issues[0].issue == QualityIssue.LATE_TRADE
    assert done[0].volume == 2  # two trades (t=0, t=5); the late one was not added


def test_flush_closes_bars_after_grace():
    b = CandleBuilder("test", DataKind.HISTORICAL, grace_s=2)
    b.on_trade(accepted([trade(seq=1, t=0)])[0])
    assert b.flush(T0 + timedelta(seconds=61)) == []
    assert len(b.flush(T0 + timedelta(seconds=62))) == 1


def test_feed_interruption_marks_open_bar():
    b = CandleBuilder("test", DataKind.HISTORICAL)
    b.on_trade(accepted([trade(seq=1, t=0)])[0])
    b.mark_gap()
    assert b.flush_all()[0].has_gaps


def _bar(ts, sym="ESZ6", o="6000", h="6001", lo="5999", c="6000.5", v=10, td=None, gaps=False):
    return Bar(
        ts=ts,
        timeframe="1m",
        root="ES",
        contract_symbol=sym,
        provider="t",
        data_kind=DataKind.HISTORICAL,
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(lo),
        close=Decimal(c),
        volume=v,
        trade_count=1,
        trading_date=td or date(2026, 12, 8),
        has_gaps=gaps,
    )


def test_resample_5m_and_completeness():
    bars = [_bar(T0 + timedelta(minutes=i), h=str(6001 + i), c=str(6000 + i)) for i in range(7)]
    out = resample(bars, "5m", as_of=T0 + timedelta(minutes=7))
    assert [b.ts for b in out] == [T0, T0 + timedelta(minutes=5)]
    assert out[0].high == Decimal("6005") and out[0].close == Decimal("6004") and out[0].volume == 50
    assert out[0].complete and not out[1].complete


def test_daily_bar_is_globex_trade_date():
    # 23:00 UTC Dec 8 (18:00 ET) belongs to trade date Dec 9, together with Dec 9 daytime.
    a = _bar(datetime(2026, 12, 8, 23, 0, tzinfo=UTC), td=date(2026, 12, 9), o="6010")
    b = _bar(datetime(2026, 12, 9, 15, 0, tzinfo=UTC), td=date(2026, 12, 9), c="6020", h="6021")
    c = _bar(datetime(2026, 12, 8, 15, 0, tzinfo=UTC), td=date(2026, 12, 8))
    out = resample([a, b, c], "1d")
    assert len(out) == 2
    d9 = [x for x in out if x.trading_date == date(2026, 12, 9)][0]
    assert d9.ts == datetime(2026, 12, 8, 23, 0, tzinfo=UTC)  # session open, 18:00 ET
    assert (d9.open, d9.close, d9.volume) == (Decimal("6010"), Decimal("6020"), 20)


def test_resample_propagates_gaps():
    bars = [_bar(T0), _bar(T0 + timedelta(minutes=1), gaps=True)]
    assert resample(bars, "5m")[0].has_gaps


def test_abnormal_volume_uses_only_past_bars():
    bars = [_bar(T0 + timedelta(minutes=i), v=100 + (i % 5)) for i in range(70)]
    bars[65].volume = 5000
    assert abnormal_volume(bars) == [65]


# --- continuous series ------------------------------------------------------------------------------
def roll_dataset():
    """ESZ6 rolls into ESH7 on trade date 2026-12-10. Hourly bars on Dec 9 and Dec 10, both contracts,
    H7 trading 50 points above Z6."""
    bars = []
    for td, hours in ((date(2026, 12, 9), (15, 16)), (date(2026, 12, 10), (15, 16))):
        for h in hours:
            ts = datetime(td.year, td.month, td.day, h, 0, tzinfo=UTC)
            base = Decimal("6000") + h
            for sym, add in (("ESZ6", 0), ("ESH7", 50)):
                p = base + add
                bars.append(
                    Bar(
                        ts=ts,
                        timeframe="1h",
                        root="ES",
                        contract_symbol=sym,
                        provider="t",
                        data_kind=DataKind.HISTORICAL,
                        open=p,
                        high=p + 1,
                        low=p - 1,
                        close=p,
                        volume=1,
                        trade_count=1,
                        trading_date=td,
                    )
                )
    return bars


def test_back_adjusted_continuous():
    out, rolls = build_continuous("ES", roll_dataset(), "back_adjusted")
    assert [b.source_contract for b in out] == ["ESZ6", "ESZ6", "ESH7", "ESH7"]
    assert all(b.contract_symbol == "" and b.series == "continuous_back_adjusted" for b in out)
    assert len(rolls) == 1 and rolls[0].adjustment == Decimal("50") and rolls[0].trading_date == date(2026, 12, 10)
    assert [b.close for b in out] == [Decimal("6065"), Decimal("6066"), Decimal("6065"), Decimal("6066")]
    spec = get_spec("ES")
    assert all(spec.is_valid_price(b.close) for b in out)


def test_unadjusted_continuous_keeps_real_prices():
    out, rolls = build_continuous("ES", roll_dataset(), "unadjusted")
    assert [b.close for b in out] == [Decimal("6015"), Decimal("6016"), Decimal("6065"), Decimal("6066")]
    assert rolls[0].adjustment == 0


def test_continuous_rejects_mixed_input():
    bars = roll_dataset()
    bars[0].root = "NQ"
    with pytest.raises(ContinuousError):
        build_continuous("ES", bars)
