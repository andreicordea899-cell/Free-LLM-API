"""Source prioritization (live > delayed > historical), honest fallback, per-kind lag thresholds."""

from datetime import timedelta

from atlas.marketdata.feed import FeedState, describe
from atlas.marketdata.models import DataKind
from atlas.marketdata.sources import combine, effective_kind
from atlas.services.market_status import aggregate_state

from .helpers import T0

NOW = T0  # Tuesday 10:00 ET: ES open


def raw(provider, kind, conn="connected", age_s=0.5, p50=None, expected=0.0, price="6000.25", bar_close=None):
    st = FeedState("ES", provider, DataKind(kind), expected_delay_s=expected)
    d = st.to_dict()
    d["connection"] = conn
    d["contract_symbol"] = "ESZ6"
    d["last_event_at"] = (NOW - timedelta(seconds=age_s)).isoformat()
    lag = timedelta(milliseconds=p50 or 0)
    if price:
        d["last_trade_price"] = price
        d["last_trade_at"] = (NOW - timedelta(seconds=age_s) - lag).isoformat()
    if bar_close:
        d["last_bar_close"] = bar_close
        d["last_bar_at"] = (NOW - timedelta(hours=8)).isoformat()
    d["latency_p50_ms"] = p50
    return d


def view(provider, kind, **kw):
    return describe("ES", raw(provider, kind, **kw), NOW, provider, stale_after_s=10, delayed_after_ms=2000)


def dead(provider, kind="live"):
    return describe("ES", None, NOW, provider, stale_after_s=10, delayed_after_ms=2000)  # not running


def test_live_preferred_when_healthy():
    out = combine([view("ibkr", "live", p50=40), view("massive", "delayed", p50=600_100, expected=600)], NOW)
    assert out["active_source"] == "ibkr" and out["data_kind"] == "live" and out["fallback"] is False
    assert out["usable_for_signals"] is True
    assert [s["active"] for s in out["sources"]] == [True, False]


def test_delayed_fallback_is_labelled_and_never_usable():
    out = combine([dead("ibkr"), view("massive", "delayed", p50=600_100, expected=600)], NOW)
    assert out["active_source"] == "massive"
    assert out["data_kind"] == "delayed" and out["effective_kind"] == "delayed"  # not relabelled
    assert out["fallback"] is True and out["usable_for_signals"] is False
    assert any("more live source" in r and "ibkr" in r for r in out["reasons"])
    assert out["health"] == "ok"  # 10-minute delay is what the licence implies: not "lagging"


def test_delayed_source_later_than_its_licence_is_lagging():
    v = view("massive", "delayed", p50=900_000, expected=600)
    assert v["health"] == "lagging"


def test_live_source_running_late_is_treated_as_delayed():
    late = view("tradovate", "live", p50=600_000)  # "live" label, 10 minutes late
    assert late["health"] == "lagging" and effective_kind(late) == "delayed"
    out = combine([late], NOW)
    assert out["effective_kind"] == "delayed" and out["usable_for_signals"] is False
    assert any("treated as delayed" in r for r in out["reasons"])
    # A genuinely delayed, healthy source ranks above a live source that misbehaves.
    out2 = combine([late, view("massive", "delayed", p50=600_100, expected=600)], NOW)
    assert out2["active_source"] == "massive"


def test_historical_is_last_resort_and_shows_its_age():
    hist = view("massive", "historical", expected=None, price=None, bar_close="6001.50")
    assert hist["health"] == "ok" and hist["data_age_s"] >= 8 * 3600
    out = combine([dead("ibkr"), hist], NOW)
    assert out["active_source"] == "massive" and out["data_kind"] == "historical"
    assert out["last_bar_close"] == "6001.50" and out["last_trade_price"] is None
    assert out["fallback"] is True and out["usable_for_signals"] is False
    assert aggregate_state("ibkr+massive", [out]) == "historical"


def test_historical_never_wins_over_available_delayed():
    hist = view("massive", "historical", expected=None, price=None, bar_close="6001.50")
    out = combine([hist, view("ibkr", "delayed", p50=600_100, expected=600)], NOW)
    assert out["active_source"] == "ibkr"


def test_no_source_available():
    out = combine([dead("ibkr"), dead("massive")], NOW)
    assert out["active_source"] is None and out["usable_for_signals"] is False
    assert any("no configured source is available" in r for r in out["reasons"])
    assert aggregate_state("ibkr+massive", [out]) == "disconnected"


def test_stale_live_source_falls_back():
    stale = view("ibkr", "live", age_s=60, p50=40)
    assert stale["health"] == "stale"
    out = combine([stale, view("massive", "delayed", p50=600_100, expected=600)], NOW)
    assert out["active_source"] == "massive" and out["fallback"] is True


def test_simulated_never_selected_next_to_real_sources():
    out = combine([view("simulator", "simulated"), dead("ibkr")], NOW)
    assert out["active_source"] is None


def test_market_closed_prefers_live_source():
    sat = NOW + timedelta(days=4)  # Saturday: market closed
    a = describe("ES", raw("ibkr", "live"), sat, "ibkr", stale_after_s=10, delayed_after_ms=2000)
    b = describe("ES", raw("massive", "delayed", expected=600), sat, "massive", stale_after_s=10, delayed_after_ms=2000)
    assert a["health"] == b["health"] == "market_closed"
    assert combine([b, a], sat)["active_source"] == "ibkr"


def test_aggregate_reports_fallback_kind():
    out = combine([dead("ibkr"), view("massive", "delayed", p50=600_100, expected=600)], NOW)
    assert aggregate_state("ibkr+massive", [out]) == "delayed"
    live = combine([view("ibkr", "live", p50=40)], NOW)
    assert aggregate_state("ibkr", [live]) == "live"


def test_dead_secondary_source_is_no_fallback_when_live_is_active():
    out = combine([view("ibkr", "live", p50=40), dead("massive")], NOW)
    assert out["active_source"] == "ibkr" and out["fallback"] is False and out["usable_for_signals"] is True


def test_source_own_stale_limit_and_historical_liveness():
    # A REST poller publishes its own silence limit (3 polls): 30 s without new bars is not stale.
    d = raw("massive", "historical", age_s=30, expected=None, price=None, bar_close="6001.50")
    d["stale_after_s"] = 180.0
    assert describe("ES", d, NOW, "massive", stale_after_s=10, delayed_after_ms=2000)["health"] == "ok"
    # Historical source: liveness comes from its heartbeats even when no new bar arrived for long.
    d2 = raw("massive", "historical", age_s=900, expected=None, price=None, bar_close="6001.50")
    d2["stale_after_s"] = 180.0
    d2["last_heartbeat_at"] = (NOW - timedelta(seconds=20)).isoformat()
    assert describe("ES", d2, NOW, "massive", stale_after_s=10, delayed_after_ms=2000)["health"] == "ok"
    d2["last_heartbeat_at"] = (NOW - timedelta(seconds=400)).isoformat()
    assert describe("ES", d2, NOW, "massive", stale_after_s=10, delayed_after_ms=2000)["health"] == "stale"
    # ...but a dead worker is still detected from the registry age, not after 180 s.
    v = describe("ES", d, NOW, "massive", stale_after_s=10, delayed_after_ms=2000, registry_age_s=12)
    assert v["health"] == "not_running"
