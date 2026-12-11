"""The six strategies: one deterministic scenario per important decision, plus properties every
output must have (no look-ahead, determinism, tick grid, scores not probabilities, isolation, no
execution path)."""

import ast
import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest

from atlas.strategies import STRATEGY_CLASSES, STRATEGY_NAMES, Direction, Status, run_all
from atlas.strategies.breakout import Breakout
from atlas.strategies.contracts import Setup, StrategyOutput, on_grid
from atlas.strategies.liquidity import UNAVAILABLE, LiquidityOrderFlow
from atlas.strategies.macro_intermarket import MacroIntermarket
from atlas.strategies.mean_reversion import MeanReversion
from atlas.strategies.momentum import StatisticalMomentum
from atlas.strategies.trend import TrendFollowing

from .synth import T0, TICK, bars_from_path, ou_path, snapshot, trend_path

N = 8000


def decision(o) -> str:
    return next(e["note"] for e in o.evidence if e["name"] == "decision")


# --- scenarios ----------------------------------------------------------------------------------------
def s_up():
    return snapshot(bars_from_path(trend_path(N, 0.3, 1.5)))


def s_down():
    return snapshot(bars_from_path(trend_path(N, -0.3, 1.5)))


def s_range():
    return snapshot(bars_from_path(ou_path(N)))


def s_up_then_drop():
    up = trend_path(N, 0.3, 1.5)
    return snapshot(bars_from_path(np.r_[up[:-12], up[-13] - 2.5 * np.arange(1, 13)]))


def _ou_drop(volume_spike=False):
    ou = ou_path(N)
    path = np.r_[ou[:-3], ou[-4] - 8, ou[-4] - 16, ou[-4] - 26]
    vol = np.full(N, 1000.0)
    if volume_spike:
        vol[-1] = 9000
    return snapshot(bars_from_path(path, vol=vol))


def _breakout_path():
    base = ou_path(N, sigma=2.0, theta=0.1, seed=3)
    tight = ou_path(120, level=base[-1], sigma=0.4, theta=0.3, seed=4)
    path = np.r_[base, tight]
    top = float(bars_from_path(path, seed=9).high[-36:].max())
    return path, top


def s_breakout():
    path, top = _breakout_path()
    vol = np.full(len(path) + 1, 1000.0)
    vol[-1] = 4000
    return snapshot(bars_from_path(np.r_[path, top + 6], vol=vol, seed=9))


def s_failed_breakout():
    path, top = _breakout_path()
    wick = np.r_[np.full(len(path), 0.5), top - path[-1] + 3]
    return snapshot(bars_from_path(np.r_[path, path[-1]], wick=wick, seed=9))


def s_sweep_high():
    ou = ou_path(N, seed=21)
    b = bars_from_path(ou, seed=21)
    days = np.unique(b.trading_date)
    pdh = float(b.high[b.trading_date == days[-2]].max())
    path = np.minimum(ou, pdh - 3)
    wick = np.full(N + 1, 0.5)
    wick[-1] = 6.0  # high = pdh + 2 from a close at pdh - 4
    vol = np.full(N + 1, 1000.0)
    vol[-1] = 3000
    return snapshot(bars_from_path(np.r_[path, pdh - 4], wick=wick, vol=vol, seed=21)), pdh


def _macro_markets(seed=31, days=70):
    n = days * 288
    r = np.random.default_rng(seed)
    es_ret = r.normal(0.03, 0.6, n)
    es = 6000 + np.cumsum(es_ret)
    nq = 21000 + np.cumsum(es_ret * 3.5 + r.normal(0, 0.8, n))
    gc = 2900 + np.cumsum(r.normal(0, 0.5, n))
    return es_ret, es, nq, gc, r


SCENARIOS = {
    "up": s_up,
    "down": s_down,
    "range": s_range,
    "up_then_drop": s_up_then_drop,
    "ou_drop": _ou_drop,
    "breakout": s_breakout,
    "failed_breakout": s_failed_breakout,
    "sweep": lambda: s_sweep_high()[0],
}


# --- 1. trend following ------------------------------------------------------------------------------
def test_trend_long_in_a_clear_uptrend_with_levels_on_the_grid():
    o = TrendFollowing().evaluate(s_up())
    assert (o.status, o.direction, o.regime) == (Status.OK, Direction.BULLISH, "trending")
    s = o.setup
    assert s.side == "long" and s.invalidation < s.entry_low <= s.entry_high < s.targets[0] < s.targets[1]
    assert all(on_grid(p, TICK) for p in (s.entry_low, s.entry_high, s.invalidation, *s.targets))
    assert s.reward_risk() == pytest.approx(1.5, abs=0.1)
    assert any("structure" in x for x in o.invalidation)


def test_trend_short_in_a_clear_downtrend():
    o = TrendFollowing().evaluate(s_down())
    assert o.direction == Direction.BEARISH and o.setup.side == "short"
    assert o.setup.invalidation > o.setup.entry_high and o.setup.targets[0] < o.setup.entry_low


def test_trend_neutral_without_trend():
    o = TrendFollowing().evaluate(s_range())
    assert o.direction == Direction.NEUTRAL and o.setup is None and o.regime == "range_or_transition"


def test_trend_neutral_when_5m_contradicts_1h():
    o = TrendFollowing().evaluate(s_up_then_drop())
    assert o.direction == Direction.NEUTRAL and decision(o) == "5m contradicts the 1h trend"


def test_trend_exhaustion_halves_the_strength():
    up = trend_path(N, 0.3, 1.5)
    spike = np.r_[up[:-6], up[-7] + 6 * np.arange(1, 7)]  # vertical run: far from EMA20, RSI extreme
    o = TrendFollowing().evaluate(snapshot(bars_from_path(spike)))
    assert o.direction == Direction.BULLISH
    assert any(e["name"] == "exhaustion" for e in o.evidence)
    assert o.strength <= 0.5


# --- 2. mean reversion -------------------------------------------------------------------------------
def test_mean_reversion_long_after_a_large_deviation_in_a_range():
    o = MeanReversion().evaluate(_ou_drop())
    assert (o.direction, o.regime) == (Direction.BULLISH, "mean_reverting")
    vw = next(e["value"] for e in o.evidence if e["name"] == "deviation_vwap_sd")
    assert vw <= -2
    assert o.setup.targets[0] > o.setup.entry_high  # first target = VWAP (fair value)


def test_mean_reversion_refuses_a_deviation_with_volume_breakout():
    o = MeanReversion().evaluate(_ou_drop(volume_spike=True))
    assert o.direction == Direction.NEUTRAL and "structural breakout" in decision(o)


def test_mean_reversion_refuses_to_fade_a_trend():
    up = trend_path(N, 0.3, 1.5)
    o = MeanReversion().evaluate(snapshot(bars_from_path(np.r_[up[:-3], up[-4] - 30, up[-4] - 60, up[-4] - 90])))
    assert o.direction == Direction.NEUTRAL and "1h is trending" in decision(o)


def test_mean_reversion_neutral_without_deviation():
    o = MeanReversion().evaluate(s_range())
    assert o.direction == Direction.NEUTRAL and decision(o) == "no significant deviation"


# --- 3. breakout -------------------------------------------------------------------------------------
def test_breakout_long_from_a_consolidation_with_expansion_and_volume():
    o = Breakout().evaluate(s_breakout())
    assert (o.direction, o.regime) == (Direction.BULLISH, "breakout")
    rng = next(e["value"] for e in o.evidence if e["name"] == "range")
    mid = (rng["top"] + rng["bottom"]) / 2
    assert float(o.setup.invalidation) <= mid  # invalid back in the middle of the range
    height = rng["top"] - rng["bottom"]
    assert float(o.setup.targets[0]) == pytest.approx(rng["top"] + height, abs=0.25)  # measured move


def test_failed_breakout_is_neutral():
    o = Breakout().evaluate(s_failed_breakout())
    assert o.direction == Direction.NEUTRAL and decision(o) == "failed breakout above the range"


def test_no_breakout_in_a_normal_range():
    o = Breakout().evaluate(s_range())
    assert o.direction == Direction.NEUTRAL and o.setup is None


def test_breakout_without_volume_is_not_confirmed():
    path, top = _breakout_path()
    o = Breakout().evaluate(snapshot(bars_from_path(np.r_[path, top + 6], vol=np.full(len(path) + 1, 1000.0), seed=9)))
    assert o.direction == Direction.NEUTRAL


# --- 4. liquidity & order flow -----------------------------------------------------------------------
def test_sweep_of_previous_day_high_rejected_is_bearish_and_partial():
    snap, _ = s_sweep_high()
    m5 = snap.bars["5m"]
    days = np.unique(m5.trading_date)
    pdh = float(m5.high[m5.trading_date == days[-2]].max())  # previous-day high as the snapshot sees it
    assert m5.high[-1] > pdh > m5.close[-1]
    o = LiquidityOrderFlow().evaluate(snap)
    assert (o.status, o.direction, o.regime) == (Status.PARTIAL, Direction.BEARISH, "stop_run")
    sw = next(e["value"] for e in o.evidence if e["name"] == "liquidity_sweep")
    assert sw["level"] == pdh and sw["side_swept"] == "highs"
    assert o.setup.invalidation > Decimal(str(sw["extreme"]))  # beyond the sweep extreme


def test_order_flow_inputs_are_reported_unavailable_not_estimated():
    o = LiquidityOrderFlow().evaluate(s_range())
    unavailable = {e["name"] for e in o.evidence if e["value"] is None and "data_unavailable" in e["note"]}
    assert unavailable == set(UNAVAILABLE)
    assert o.status == Status.PARTIAL


def test_balanced_auction_is_neutral():
    o = LiquidityOrderFlow().evaluate(s_range())
    assert o.direction == Direction.NEUTRAL and o.regime == "balance"


def test_extended_price_is_not_a_fresh_acceptance():
    o = LiquidityOrderFlow().evaluate(s_up())
    assert o.direction == Direction.NEUTRAL and "no fresh acceptance" in decision(o)


# --- 5. statistical momentum -------------------------------------------------------------------------
def test_momentum_long_when_significant_and_robust():
    o = StatisticalMomentum().evaluate(snapshot(bars_from_path(trend_path(N, 0.3, 1.5, ar=0.3, seed=11))))
    assert o.direction == Direction.BULLISH and o.setup.timeframe == "1h"
    z = next(e["value"] for e in o.evidence if e["name"] == "vol_adjusted_momentum_z")
    assert z >= 2


def test_momentum_made_of_one_outlier_bar_is_rejected():
    rw = trend_path(N, 0, 1.5, seed=12)
    rw[-200:] += 120
    o = StatisticalMomentum().evaluate(snapshot(bars_from_path(rw)))
    assert o.direction == Direction.NEUTRAL and decision(o) == "the move depends on outlier bars"


def test_momentum_neutral_on_a_random_walk():
    o = StatisticalMomentum().evaluate(snapshot(bars_from_path(trend_path(N, 0, 1.5, seed=13))))
    assert o.direction == Direction.NEUTRAL


def test_momentum_blocked_in_an_anti_persistent_market():
    o = StatisticalMomentum().evaluate(s_range())
    assert o.direction == Direction.NEUTRAL and o.regime.startswith("anti_persistent")


def test_fourier_and_wavelet_are_evidence_only():
    o = StatisticalMomentum().evaluate(s_range())
    names = {e["name"] for e in o.evidence}
    assert {"fourier_cycle", "haar_energy"} <= names


# --- 6. macro & intermarket --------------------------------------------------------------------------
def test_intermarket_confirmation_from_a_stable_correlation():
    _, es, nq, gc, _ = _macro_markets()
    snap = snapshot(bars_from_path(nq), root="NQ", references={"ES": bars_from_path(es), "GC": bars_from_path(gc)})
    o = MacroIntermarket().evaluate(snap)
    assert (o.status, o.direction) == (Status.PARTIAL, Direction.BULLISH)
    assert o.setup is None  # context only, no price levels
    ev = {e["name"]: e for e in o.evidence}
    assert ev["intermarket_ES"]["note"].startswith("counts")
    assert ev["intermarket_GC"]["note"] == "correlation not significant: ignored"
    assert ev["fed_policy"]["value"] is None and "phase 6" in ev["fed_policy"]["note"]


def test_intermarket_ignores_a_broken_relationship():
    es_ret, es, nq, _, r = _macro_markets()
    k = 20 * 288
    nq2 = nq.copy()
    nq2[-k:] = nq[-k - 1] + np.cumsum(-es_ret[-k:] * 3.5 + r.normal(0, 0.8, k))
    o = MacroIntermarket().evaluate(snapshot(bars_from_path(nq2), root="NQ", references={"ES": bars_from_path(es)}))
    assert o.direction == Direction.NEUTRAL
    es_ev = next(e for e in o.evidence if e["name"] == "intermarket_ES")
    assert "relationship changed" in es_ev["note"] and es_ev["value"]["break_p"] < 0.05


def test_intermarket_without_related_markets_is_data_unavailable():
    _, _, nq, _, _ = _macro_markets()
    o = MacroIntermarket().evaluate(snapshot(bars_from_path(nq), root="NQ"))
    assert o.status == Status.DATA_UNAVAILABLE and o.direction == Direction.NEUTRAL


# --- properties of every output ---------------------------------------------------------------------
@pytest.fixture(scope="module")
def all_outputs():
    return {name: (f(), run_all(f())) for name, f in SCENARIOS.items()}


def test_every_output_is_a_score_not_a_probability_and_strict_json(all_outputs):
    for _, outs in all_outputs.values():
        assert [o.module for o in outs] == list(STRATEGY_NAMES)
        for o in outs:
            d = o.as_dict()
            assert d["confidence_calibrated"] is False and "probability" not in json.dumps(d)
            assert 0.0 <= o.strength <= 1.0
            json.dumps(d, allow_nan=False)
            assert o.data_kind == "historical" and o.usable_for_signals is False
            for k in ("quantity", "qty", "order", "account", "contracts"):
                assert k not in d and (d["setup"] is None or k not in d["setup"])
            if o.direction == Direction.NEUTRAL:
                assert o.setup is None
            if o.setup is not None:
                assert all(on_grid(p, TICK) for p in (o.setup.entry_low, o.setup.entry_high, o.setup.invalidation))
                assert o.invalidation, f"{o.module} has a setup without invalidation conditions"


def test_scenarios_produce_both_directions_and_no_trade():
    seen = {o.direction for f in SCENARIOS.values() for o in run_all(f())}
    assert seen == {Direction.BULLISH, Direction.BEARISH, Direction.NEUTRAL}


def _strip(d):
    d = dict(d)
    d["evidence"] = [e for e in d["evidence"] if e["name"] != "runtime_ms"]
    return d


def test_deterministic():
    a = [_strip(o.as_dict()) for o in run_all(s_up())]
    b = [_strip(o.as_dict()) for o in run_all(s_up())]
    assert a == b


@pytest.mark.parametrize("name", ["up", "ou_drop", "breakout", "sweep"])
def test_no_look_ahead_future_bars_change_nothing(name):
    snap = SCENARIOS[name]()
    m5 = snap.bars["5m"]
    rng = np.random.default_rng(5)
    future = bars_from_path(
        np.r_[m5.close, m5.close[-1] + np.cumsum(rng.normal(0, 25, 400))],
        vol=np.r_[m5.volume, np.full(400, 50_000.0)],
        seed=77,
    )
    # same past bars (recomputed path is identical up to the last closed bar), wild future
    np.testing.assert_array_equal(future.close[: len(m5)], m5.close)
    with_future = snapshot(future.head(len(m5)), root=snap.root, as_of=snap.as_of)
    later = snapshot(future, root=snap.root, as_of=snap.as_of)  # future exists but is after as_of
    a = [_strip(o.as_dict()) for o in run_all(with_future)]
    b = [_strip(o.as_dict()) for o in run_all(later)]
    assert a == b


def test_forming_bars_are_not_visible():
    m5 = bars_from_path(trend_path(600, 0.3, 1.5))
    as_of = m5.last_close_time() - timedelta(minutes=20)  # inside the last hour
    snap = snapshot(m5, as_of=as_of)
    assert snap.bars["1h"].last_close_time() <= as_of
    assert snap.bars["5m"].last_close_time() == as_of
    assert snap.bars["1d"].last_close_time() is None or snap.bars["1d"].last_close_time() <= as_of


def test_insufficient_data_is_neutral_with_reason():
    snap = snapshot(bars_from_path(trend_path(200, 0.3, 1.5)))
    for o in run_all(snap):
        assert o.status in (Status.INSUFFICIENT_DATA, Status.OK, Status.PARTIAL, Status.DATA_UNAVAILABLE)
        if o.status == Status.INSUFFICIENT_DATA:
            assert o.direction == Direction.NEUTRAL and o.strength == 0 and o.setup is None
            assert any("closed bars" in e["note"] or e["name"] == "indicators" for e in o.evidence)
    assert sum(o.status == Status.INSUFFICIENT_DATA for o in run_all(snap)) >= 4


def test_one_failing_strategy_does_not_stop_the_others():
    class Broken(TrendFollowing):
        def _evaluate(self, snap):
            raise RuntimeError("boom")

    outs = run_all(s_up(), [Broken(), *[c() for c in STRATEGY_CLASSES[1:]]])
    assert outs[0].status == Status.ERROR and outs[0].direction == Direction.NEUTRAL
    assert outs[0].evidence[0]["value"] == "RuntimeError"
    assert all(o.status != Status.ERROR for o in outs[1:])


def test_live_label_alone_does_not_make_historical_bars_usable():
    snap = replace(s_up(), data_kind="historical", usable_for_signals=True)
    assert all(o.usable_for_signals is False for o in run_all(snap))
    live = replace(s_up(), data_kind="live", usable_for_signals=True)
    assert all(o.usable_for_signals for o in run_all(live) if o.status != Status.ERROR)


# --- contract --------------------------------------------------------------------------------------
def test_exactly_six_strategies():
    assert len(STRATEGY_CLASSES) == 6 and len(set(STRATEGY_NAMES)) == 6
    assert STRATEGY_NAMES == (
        "trend_following",
        "mean_reversion",
        "breakout",
        "liquidity_order_flow",
        "statistical_momentum",
        "macro_intermarket",
    )


def test_output_contract_rejects_calibration_claims_and_bad_states():
    base = run_all(s_up())[0]
    with pytest.raises(ValueError, match="calibrated"):
        replace(base, confidence_calibrated=True)
    with pytest.raises(ValueError, match="strength"):
        replace(base, strength=1.5)
    with pytest.raises(ValueError, match="neutral"):
        replace(base, status=Status.INSUFFICIENT_DATA)
    with pytest.raises(ValueError, match="LIVE"):
        replace(base, usable_for_signals=True)
    with pytest.raises(ValueError, match="unknown strategy"):
        replace(base, module="seventh_strategy")
    assert isinstance(base, StrategyOutput)


def test_setup_validation():
    ok = Setup("long", Decimal("100"), Decimal("100.5"), Decimal("99"), (Decimal("102"),), "5m", 10)
    ok.check(TICK)
    for bad in (
        replace(ok, invalidation=Decimal("100.25")),  # stop inside the entry zone
        replace(ok, targets=(Decimal("99.5"),)),  # target on the wrong side
        replace(ok, entry_low=Decimal("100.1")),  # off the 0.25 grid
        replace(ok, targets=(Decimal("103"), Decimal("102"))),  # targets not moving away
        replace(ok, horizon_bars=0),
    ):
        with pytest.raises(ValueError):
            bad.check(TICK)


FORBIDDEN = (
    "atlas.db",
    "atlas.api",
    "atlas.services",
    "atlas.marketdata",
    "sqlalchemy",
    "httpx",
    "redis",
    "websockets",
    "asyncpg",
    "requests",
    "socket",
    "subprocess",
)


def test_strategies_cannot_reach_db_network_or_execution():
    pkg = Path(__file__).parents[2] / "atlas" / "strategies"
    for f in pkg.glob("*.py"):
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for n in names:
                assert not n.startswith(FORBIDDEN), f"{f.name} imports {n}"
        src = f.read_text().lower()
        for word in ("submit_order", "place_order", "broker", "execute("):
            assert word not in src, f"{f.name} mentions {word}"


def test_synthetic_clock_starts_on_a_monday():
    assert T0.weekday() == 0
