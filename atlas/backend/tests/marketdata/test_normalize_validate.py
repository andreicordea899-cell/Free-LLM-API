from datetime import UTC, date, datetime, timedelta

import pytest

from atlas.marketdata.models import DataKind, QualityIssue
from atlas.marketdata.normalize import Normalizer
from atlas.marketdata.symbols import SymbolError, map_contract
from atlas.marketdata.validation import SequenceScope, StreamValidator

from .helpers import T0, quote, trade

ROOTS = {"ES", "NQ", "GC"}


def pipeline(scope=SequenceScope.INSTRUMENT):
    n = Normalizer("test", DataKind.HISTORICAL, ROOTS)
    v = StreamValidator("test", scope)

    def run(ev):
        r = n.normalize(ev)
        if r.event is None:
            return None, r.issues
        vr = v.validate(r.event)
        return vr.event, r.issues + vr.issues

    return run, v


def issues_of(iss):
    return [i.issue for i in iss]


# --- symbol mapping ------------------------------------------------------------------------------
@pytest.mark.parametrize("sym,expected", [("ESH7", "ESH7"), ("ESH27", "ESH7"), ("ESH2027", "ESH7"), ("gcg7", "GCG7")])
def test_contract_symbols_map(sym, expected):
    assert map_contract(sym, date(2026, 12, 8)).contract.symbol == expected


@pytest.mark.parametrize("sym", ["ES.c.0", "ES.v.1", "ES.FUT", "@ES", "ES1!"])
def test_continuous_refs_are_never_executable(sym):
    with pytest.raises(SymbolError) as e:
        map_contract(sym, date(2026, 12, 8))
    assert e.value.reason == "continuous"


@pytest.mark.parametrize("sym", ["ZZH7", "ESH7-ESM7", "ES", ""])
def test_unknown_symbols_rejected(sym):
    with pytest.raises(SymbolError):
        map_contract(sym, date(2026, 12, 8))


# --- normalization -------------------------------------------------------------------------------
def test_normalized_event_carries_contract_and_trade_date():
    run, _ = pipeline()
    ev, iss = run(trade())
    assert ev is not None and not iss
    assert (ev.root, ev.contract_symbol, ev.trading_date) == ("ES", "ESZ6", date(2026, 12, 8))
    assert ev.ts_event.tzinfo is UTC


def test_evening_session_belongs_to_next_trade_date():
    run, _ = pipeline()
    ev, _ = run(trade(t=8 * 3600 + 30 * 60))  # 23:30 UTC = 18:30 ET
    assert ev.trading_date == date(2026, 12, 9)


def test_trade_outside_session_rejected():
    run, _ = pipeline()
    ev, iss = run(trade(t=7 * 3600 + 30 * 60))  # 22:30 UTC = 17:30 ET maintenance halt
    assert ev is None and issues_of(iss) == [QualityIssue.OUTSIDE_SESSION]


def test_expired_contract_rejected():
    run, _ = pipeline()
    ev, iss = run(trade(sym="ESU6"))  # Sep 2026 contract, expired
    assert ev is None and issues_of(iss) == [QualityIssue.EXPIRED_CONTRACT]


def test_unsubscribed_instrument_rejected():
    n = Normalizer("test", DataKind.HISTORICAL, {"ES"})
    r = n.normalize(trade(sym="NQZ6"))
    assert r.event is None and r.issues[0].issue == QualityIssue.CONTRACT_MISMATCH


def test_continuous_symbol_rejected_on_live_stream():
    run, _ = pipeline()
    ev, iss = run(trade(sym="ES.c.0"))
    assert ev is None and issues_of(iss) == [QualityIssue.CONTINUOUS_NOT_EXECUTABLE]


def test_naive_timestamp_rejected():
    run, _ = pipeline()
    bad = trade()
    object.__setattr__(bad, "ts_event", datetime(2026, 12, 8, 15, 0))
    ev, iss = run(bad)
    assert ev is None and iss


# --- validation: sequences --------------------------------------------------------------------------
def test_duplicate_seq_dropped():
    run, _ = pipeline()
    assert run(trade(seq=1))[0] is not None
    ev, iss = run(trade(seq=1))
    assert ev is None and issues_of(iss) == [QualityIssue.DUPLICATE]


def test_gap_detected_and_reported_not_filled():
    run, v = pipeline()
    run(trade(seq=1))
    ev, iss = run(trade(seq=5, t=1))
    assert ev is not None and QualityIssue.SEQUENCE_GAP in ev.flags
    gap = [i for i in iss if i.issue == QualityIssue.SEQUENCE_GAP][0]
    assert gap.details["missing"] == 3 and (gap.details["from_seq"], gap.details["to_seq"]) == (2, 4)
    assert v.missing_count("ESZ6") == 3


def test_late_event_fills_known_gap():
    run, v = pipeline()
    run(trade(seq=1))
    run(trade(seq=3, t=1))
    ev, iss = run(trade(seq=2, t=0.5))
    assert ev is not None and QualityIssue.OUT_OF_ORDER in ev.flags
    assert v.missing_count("ESZ6") == 0


def test_stale_out_of_order_event_rejected():
    run, _ = pipeline()
    run(trade(seq=10))
    run(trade(seq=11, t=1))
    ev, iss = run(trade(seq=9, t=0.1))
    assert ev is None and issues_of(iss) == [QualityIssue.OUT_OF_ORDER]


def test_content_dedupe_without_sequence():
    run, _ = pipeline(SequenceScope.NONE)
    assert run(trade())[0] is not None
    assert run(trade())[0] is None


def test_feed_scope_detects_duplicates_but_not_gaps():
    run, _ = pipeline(SequenceScope.FEED)
    assert run(trade(seq=100))[0] is not None
    ev, iss = run(trade(seq=250, t=1))
    assert ev is not None and not iss  # other symbols consume channel sequence numbers
    assert run(trade(seq=250, t=1))[0] is None


def test_timestamp_regression_without_seq():
    run, _ = pipeline(SequenceScope.NONE)
    run(trade(t=10))
    ev, iss = run(trade(t=9.5, price="6000.50"))  # 500 ms back: tolerated, flagged
    assert ev is not None and QualityIssue.TIMESTAMP_REGRESSION in ev.flags
    ev, iss = run(trade(t=5, price="6000.75"))  # 5 s back: rejected
    assert ev is None and issues_of(iss) == [QualityIssue.OUT_OF_ORDER]


# --- validation: content ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "price,issue",
    [("0", QualityIssue.INVALID_PRICE), ("-1", QualityIssue.INVALID_PRICE), ("6000.10", QualityIssue.OFF_TICK)],
)
def test_invalid_prices_rejected(price, issue):
    run, _ = pipeline()
    ev, iss = run(trade(price=price))
    assert ev is None and issues_of(iss) == [issue]


def test_gc_tick_grid():
    run, _ = pipeline()
    assert run(trade(sym="GCG7", price="2650.30"))[0] is not None
    assert run(trade(sym="GCG7", price="2650.35", t=1))[0] is None


def test_invalid_and_abnormal_size():
    run, _ = pipeline()
    assert run(trade(size=0))[0] is None
    ev, iss = run(trade(size=5000, t=1))
    assert ev is not None and QualityIssue.ABNORMAL_VOLUME in ev.flags


def test_single_bad_print_rejected_but_real_level_shift_accepted():
    run, _ = pipeline()
    run(trade(price="6000.00", seq=1))
    ev, iss = run(trade(price="6400.00", seq=2, t=1))  # +6.7% bad print
    assert ev is None and issues_of(iss) == [QualityIssue.PRICE_SPIKE]
    assert run(trade(price="6000.25", seq=3, t=2))[0] is not None  # back to normal
    # a genuine gap move: three consistent prints at the new level
    assert run(trade(price="6250.00", seq=4, t=3))[0] is None
    assert run(trade(price="6250.25", seq=5, t=4))[0] is None
    ev, _ = run(trade(price="6250.50", seq=6, t=5))
    assert ev is not None and QualityIssue.PRICE_LEVEL_SHIFT in ev.flags


def test_quotes():
    run, _ = pipeline()
    assert run(quote())[0] is not None
    ev, iss = run(quote(bid="6000.50", ask="6000.25", t=1))
    assert ev is None and issues_of(iss) == [QualityIssue.CROSSED_QUOTE]
    ev, _ = run(quote(bid="6000.25", ask="6000.25", t=2))
    assert QualityIssue.LOCKED_QUOTE in ev.flags
    ev, _ = run(quote(bid="5990.00", ask="6000.25", t=3))
    assert QualityIssue.WIDE_SPREAD in ev.flags
    assert run(quote(bid="6000.10", t=4))[0] is None


def test_delayed_and_future_timestamps():
    run, _ = pipeline()
    ev, _ = run(trade(recv_delay_ms=4000))
    assert ev is not None and QualityIssue.DELAYED_EVENT in ev.flags
    ev, iss = run(trade(recv_delay_ms=-5000, t=1, price="6000.50"))
    assert ev is None and issues_of(iss) == [QualityIssue.FUTURE_TIMESTAMP]


def test_reproducible_dataset_counts():
    """A fixed mixed stream with known defects: the outcome must be exactly reproducible."""
    run, _ = pipeline()
    stream = [
        trade(seq=1, t=0),
        trade(seq=2, t=1, price="6000.50"),
        trade(seq=2, t=1, price="6000.50"),  # dup
        trade(seq=6, t=2, price="6000.75"),  # gap of 3
        trade(seq=7, t=3, price="6000.30"),  # off tick
        trade(seq=8, t=4, price="7000.00"),  # spike
        trade(seq=9, t=5, price="6001.00"),
    ]
    accepted = [e for e in (run(x)[0] for x in stream) if e is not None]
    assert [e.seq for e in accepted] == [1, 2, 6, 9]
    assert T0 + timedelta(seconds=5) == accepted[-1].ts_event


# --- regressions found by the DB integration tests -------------------------------------------------
def test_rejected_event_is_received_so_next_event_reports_no_gap():
    run, v = pipeline()
    run(trade(seq=1))
    ev, iss = run(trade(price="6000.10", seq=2, t=1))  # off tick: rejected, but it did arrive
    assert ev is None and issues_of(iss) == [QualityIssue.OFF_TICK]
    ev, iss = run(trade(seq=3, t=2))
    assert ev is not None and QualityIssue.SEQUENCE_GAP not in issues_of(iss)
    assert v.missing_count("ESZ6") == 0


def test_instrument_sequence_is_shared_by_trades_and_quotes():
    run, v = pipeline()
    for i, ev in enumerate([quote(seq=1), trade(seq=2, t=0.1), quote(seq=3, t=0.2), trade(seq=4, t=0.3)]):
        out, iss = run(ev)
        assert out is not None and QualityIssue.SEQUENCE_GAP not in issues_of(iss), i
    out, iss = run(quote(seq=6, t=0.4))
    assert QualityIssue.SEQUENCE_GAP in issues_of(iss) and v.missing_count("ESZ6") == 1
    out, iss = run(trade(seq=5, t=0.35))  # late trade fills the gap left in the shared sequence
    assert out is not None and QualityIssue.OUT_OF_ORDER in out.flags and v.missing_count("ESZ6") == 0
