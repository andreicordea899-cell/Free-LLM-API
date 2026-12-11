package ai.atlas.futures

import ai.atlas.futures.data.AtlasJson
import ai.atlas.futures.data.STRATEGY_MODULES
import ai.atlas.futures.data.Severity
import ai.atlas.futures.data.StrategiesLatestDto
import ai.atlas.futures.data.StrategyDirection
import ai.atlas.futures.data.decisionNote
import ai.atlas.futures.data.evaluated
import ai.atlas.futures.data.evidenceLines
import ai.atlas.futures.data.ordered
import ai.atlas.futures.data.scorePercent
import ai.atlas.futures.data.shownDirection
import ai.atlas.futures.data.signalsAllowed
import ai.atlas.futures.data.statusSeverity
import ai.atlas.futures.data.unavailableInputs
import ai.atlas.futures.ui.screens.shortUtc
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class StrategyModelTest {
    private fun decode(json: String) = AtlasJson.decodeFromString(StrategiesLatestDto.serializer(), json)

    private val real by lazy { decode(REAL_LATEST) }

    @Test
    fun `real response decodes with six strategies in fixed order`() {
        assertEquals(6, real.evaluations.size)
        assertEquals(STRATEGY_MODULES, real.ordered().map { it.module })
        assertNull(real.agreement?.combinedDecision)
        assertFalse(real.strengthIsProbability)
        assertTrue(real.evaluations.all { !it.confidenceCalibrated && !it.strengthIsProbability })
    }

    @Test
    fun `historical research never allows signals`() {
        assertEquals("historical", real.dataKind)
        assertFalse(real.signalGate.signalsEnabled)
        assertFalse(real.signalsAllowed())
    }

    @Test
    fun `a wrong payload claiming an open gate on historical data still allows no signals`() {
        val forged = real.copy(signalGate = real.signalGate.copy(signalsEnabled = true))
        assertFalse(forged.signalsAllowed())
        val forgedUsable = forged.copy(evaluations = forged.evaluations.map { it.copy(usableForSignals = true) })
        assertFalse(forgedUsable.signalsAllowed()) // still historical
        val live = forgedUsable.copy(evaluations = forgedUsable.evaluations.map { it.copy(dataKind = "live") })
        assertTrue(live.signalsAllowed())
        assertFalse(live.copy(evaluations = emptyList()).signalsAllowed())
    }

    @Test
    fun `liquidity lists the order-flow inputs it does not have`() {
        val liq = real.evaluations.first { it.module == "liquidity_order_flow" }
        assertEquals("partial", liq.status)
        assertTrue(liq.unavailableInputs().containsAll(listOf("delta", "cumulative_delta", "footprint", "dom_changes")))
        // unavailable inputs are not repeated as evidence lines
        assertTrue(liq.evidenceLines(50).none { it.first == "delta" })
    }

    @Test
    fun `macro is partial until phase 6 and never carries price levels`() {
        val macro = real.evaluations.first { it.module == "macro_intermarket" }
        assertEquals("partial", macro.status)
        assertNull(macro.setup)
        assertTrue(macro.unavailableInputs().isNotEmpty())
    }

    @Test
    fun `an unevaluated module is never shown with a direction`() {
        val e = real.evaluations.first().copy(status = "insufficient_data", direction = "bullish", strength = 0.9)
        assertFalse(e.evaluated())
        assertEquals(StrategyDirection.NEUTRAL, e.shownDirection())
        assertEquals(Severity.NEUTRAL, e.statusSeverity())
        assertEquals(Severity.ERROR, e.copy(status = "error").statusSeverity())
        assertEquals(StrategyDirection.BEARISH, e.copy(status = "ok", direction = "bearish").shownDirection())
    }

    @Test
    fun `score is clamped and shown as 0-100`() {
        val e = real.evaluations.first()
        assertEquals(78, e.copy(strength = 0.785).scorePercent())
        assertEquals(100, e.copy(strength = 1.7).scorePercent())
        assertEquals(0, e.copy(strength = -0.2).scorePercent())
    }

    @Test
    fun `decision note and timestamps are readable`() {
        assertTrue(real.evaluations.any { it.decisionNote() != null })
        assertTrue(real.evaluations.all { it.evidenceLines(50).none { (k, _) -> k == "decision" || k == "runtime_ms" } })
        assertEquals("2026-12-10 23:00 UTC", shortUtc("2026-12-10T23:00:00+00:00"))
        assertEquals("not a time", shortUtc("not a time"))
    }

    @Test
    fun `no run yet decodes to an empty state`() {
        val empty = decode(
            """{"instrument":"GC","label":"x","signal_gate":{"signals_enabled":false,"reason":"r"},
               "strength_is_probability":false,"run_id":null,"timestamp":null,"evaluations":[],
               "note":"no strategy evaluation has been run yet"}""",
        )
        assertTrue(empty.evaluations.isEmpty())
        assertNull(empty.agreement)
        assertFalse(empty.signalsAllowed())
    }

    @Test
    fun `real disagreement stays visible and is never combined`() {
        val d = decode(REAL_DISAGREEMENT)
        val dirs = d.ordered().associate { it.module to it.shownDirection() }
        assertEquals(STRATEGY_MODULES, d.ordered().map { it.module })
        assertEquals(StrategyDirection.BEARISH, dirs["trend_following"])
        assertEquals(StrategyDirection.BULLISH, dirs["liquidity_order_flow"])
        assertEquals(StrategyDirection.BEARISH, dirs["statistical_momentum"])
        assertNull(d.agreement) // the evaluations endpoint never combines either
        assertFalse(d.signalsAllowed())
        assertTrue(d.evaluations.all { !it.usableForSignals && it.dataKind == "historical" })
        assertEquals(3, d.evaluations.count { it.setup != null })
    }

    @Test
    fun `setups in the real responses are consistent with their side`() {
        val all = real.evaluations + decode(REAL_DISAGREEMENT).evaluations
        assertTrue(all.any { it.setup != null })
        all.mapNotNull { it.setup }.forEach { s ->
            val inv = s.invalidation.toBigDecimal()
            val lo = s.entryLow.toBigDecimal()
            val hi = s.entryHigh.toBigDecimal()
            assertTrue(lo <= hi)
            if (s.side == "long") {
                assertTrue(inv < lo && s.targets.all { it.toBigDecimal() > hi })
            } else {
                assertTrue(inv > hi && s.targets.all { it.toBigDecimal() < lo })
            }
        }
    }

    companion object {
        /** Real GET /api/v1/strategies/NQ/latest of the 12-month Massive replay (run 1, 2026-12-11 00:00 UTC):
         *  all six strategies neutral at that time. */
        const val REAL_LATEST = """{"instrument": "NQ", "label": "Cercetare pe date istorice: NU este performanță. Fără profit/pierdere, fără costuri, fără execuție simulată, nevalidat. Research on historical data: NOT performance.", "signal_gate": {"signals_enabled": false, "reason": "signal generation needs LIVE market data (Phase 7 gate); evaluations here are research only"}, "strength_is_probability": false, "run_id": 1, "timestamp": "2026-12-11T00:00:00+00:00", "contract": "NQH7", "data_kind": "historical", "agreement": {"bullish": 0, "bearish": 0, "neutral": 6, "combined_decision": null}, "evaluations": [{"id": 35605, "run_id": 1, "timestamp": "2026-12-11T00:00:00+00:00", "instrument": "NQ", "contract": "NQH7", "module": "trend_following", "strategy_version": "1.0", "params_hash": "9d141f78a8886989", "status": "ok", "direction": "neutral", "strength": 0.0, "strength_is_probability": false, "confidence_calibrated": false, "regime": "trending", "setup": null, "evidence": [{"name": "structure_1h", "note": "confirmed swing pivots, k=3", "value": "mixed"}, {"name": "ema_alignment_1h", "note": "", "value": "down"}, {"name": "adx_1h", "note": "trend needs >= 20.0", "value": 20.105792}, {"name": "di_1h", "note": "", "value": {"plus": 13.87, "minus": 27.61}}, {"name": "efficiency_ratio_1h", "note": "", "value": 0.386825}, {"name": "volatility_1h", "note": "", "value": "unknown"}, {"name": "alignment_5m", "note": "EMA20>EMA50 and close vs VWAP", "value": "down"}, {"name": "decision", "note": "1h structure mixed / EMA / DI do not agree", "value": "neutral"}, {"name": "runtime_ms", "note": "", "value": 5.38}], "invalidation": [], "data_kind": "historical", "usable_for_signals": false}, {"id": 35606, "run_id": 1, "timestamp": "2026-12-11T00:00:00+00:00", "instrument": "NQ", "contract": "NQH7", "module": "mean_reversion", "strategy_version": "1.0", "params_hash": "04d848a349b7cd59", "status": "ok", "direction": "neutral", "strength": 0.0, "strength_is_probability": false, "confidence_calibrated": false, "regime": "trending", "setup": null, "evidence": [{"name": "deviation_vwap_sd", "note": "close - session VWAP, in VWAP standard deviations", "value": -2.075869}, {"name": "bollinger_z", "note": "n=20", "value": -2.464285}, {"name": "adx_1h", "note": "reversion needs < 20.0", "value": 20.105792}, {"name": "variance_ratio_5m", "note": "> 1 with p < 0.05 = persistent returns (trend), against reversion", "value": {"p": 0.1689, "q": 6, "z": 1.38, "vr": 1.196}}, {"name": "half_life_bars", "note": "OU on close-VWAP, t=-2.51", "value": 16.415206}, {"name": "volume_z", "note": "", "value": -0.258367}, {"name": "decision", "note": "1h is trending", "value": "neutral"}, {"name": "runtime_ms", "note": "", "value": 3.45}], "invalidation": [], "data_kind": "historical", "usable_for_signals": false}, {"id": 35607, "run_id": 1, "timestamp": "2026-12-11T00:00:00+00:00", "instrument": "NQ", "contract": "NQH7", "module": "breakout", "strategy_version": "1.0", "params_hash": "6ef08c573a85c8a3", "status": "ok", "direction": "neutral", "strength": 0.0, "strength_is_probability": false, "confidence_calibrated": false, "regime": "no_range", "setup": null, "evidence": [{"name": "range_before_last_bar", "note": "no consolidation", "value": {"top": 26437.0, "bottom": 26132.5, "height_atr": 7.23, "atr14_atr100": 0.836, "width_percentile": 39.0}}, {"name": "decision", "note": "no confirmed breakout", "value": "neutral"}, {"name": "runtime_ms", "note": "", "value": 1.1}], "invalidation": [], "data_kind": "historical", "usable_for_signals": false}, {"id": 35608, "run_id": 1, "timestamp": "2026-12-11T00:00:00+00:00", "instrument": "NQ", "contract": "NQH7", "module": "liquidity_order_flow", "strategy_version": "1.0", "params_hash": "cea07f79364945c4", "status": "partial", "direction": "neutral", "strength": 0.0, "strength_is_probability": false, "confidence_calibrated": false, "regime": "imbalance", "setup": null, "evidence": [{"name": "delta", "note": "data_unavailable: the feed has no aggressor side / order book", "value": null}, {"name": "cumulative_delta", "note": "data_unavailable: the feed has no aggressor side / order book", "value": null}, {"name": "absorption", "note": "data_unavailable: the feed has no aggressor side / order book", "value": null}, {"name": "bid_ask_imbalance", "note": "data_unavailable: the feed has no aggressor side / order book", "value": null}, {"name": "footprint", "note": "data_unavailable: the feed has no aggressor side / order book", "value": null}, {"name": "dom_changes", "note": "data_unavailable: the feed has no aggressor side / order book", "value": null}, {"name": "previous_day", "note": "bar-built volume profile (volume spread evenly over each bar's range)", "value": {"low": 26171.0, "poc": 26944.25, "vah": 27265.75, "val": 26547.25, "high": 27347.0}}, {"name": "session_vwap", "note": "", "value": 26198.968864}, {"name": "auction", "note": "", "value": "outside the previous value area for a while"}, {"name": "decision", "note": "no fresh acceptance: price left value earlier", "value": "neutral"}, {"name": "runtime_ms", "note": "", "value": 7.01}], "invalidation": [], "data_kind": "historical", "usable_for_signals": false}, {"id": 35609, "run_id": 1, "timestamp": "2026-12-11T00:00:00+00:00", "instrument": "NQ", "contract": "NQH7", "module": "statistical_momentum", "strategy_version": "1.0", "params_hash": "4c29823cc355dd2f", "status": "ok", "direction": "neutral", "strength": 0.0, "strength_is_probability": false, "confidence_calibrated": false, "regime": "random_walk_like", "setup": null, "evidence": [{"name": "vol_adjusted_momentum_z", "note": "sum of 24 1h log returns / (sigma * sqrt(n))", "value": -2.299247}, {"name": "regression_t_log_price", "note": "48 hours", "value": -2.596047}, {"name": "variance_ratio_1h", "note": "q=4, last 480 hours", "value": {"p": 0.8139, "z": -0.24, "vr": 0.974}}, {"name": "variance_ratio_halves", "note": "stability of the persistence regime", "value": {"first": 1.062, "second": 0.854}}, {"name": "momentum_without_outliers_z", "note": "2 MAD outlier(s) removed", "value": -1.885077}, {"name": "acceleration_roc12", "note": "", "value": -2.053269}, {"name": "distribution", "note": "", "value": {"skew": 0.23, "excess_kurtosis": 6.634}}, {"name": "fourier_cycle", "note": "significant cycle", "value": {"p": 0.0, "period_h": 256.0}}, {"name": "haar_energy", "note": "share of variance per scale, finest first; descriptive only", "value": [0.51, 0.21, 0.151, 0.093, 0.012]}, {"name": "decision", "note": "the move depends on outlier bars", "value": "neutral"}, {"name": "runtime_ms", "note": "", "value": 1.3}], "invalidation": [], "data_kind": "historical", "usable_for_signals": false}, {"id": 35610, "run_id": 1, "timestamp": "2026-12-11T00:00:00+00:00", "instrument": "NQ", "contract": "NQH7", "module": "macro_intermarket", "strategy_version": "1.0", "params_hash": "775c876011ebeff1", "status": "partial", "direction": "neutral", "strength": 0.0, "strength_is_probability": false, "confidence_calibrated": false, "regime": "intermarket_uninformative", "setup": null, "evidence": [{"name": "fed_policy", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "rates", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "inflation_cpi_pce_ppi", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "employment_nfp", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "growth_gdp", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "dollar_index", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "vix", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "economic_calendar", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "economic_surprises", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "central_bank_communication", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "intermarket_ES", "note": "related market not trending: no vote", "value": {"ci95": [0.93, 0.989], "break_p": 0.1562, "trend_t": -1.91, "corr_prior": 0.941, "corr_recent": 0.973}}, {"name": "intermarket_GC", "note": "related market not trending: no vote", "value": {"ci95": [0.184, 0.813], "break_p": 0.1835, "trend_t": -0.8, "corr_prior": 0.286, "corr_recent": 0.579}}, {"name": "intermarket_ZN", "note": "related market not trending: no vote", "value": {"ci95": [-0.796, -0.136], "break_p": 0.1116, "trend_t": 1.9, "corr_prior": -0.171, "corr_recent": -0.546}}, {"name": "relative_strength_vs_ES", "note": "log return difference over 20 days", "value": -0.013446}, {"name": "decision", "note": "related markets do not give a consistent read", "value": "neutral"}, {"name": "runtime_ms", "note": "", "value": 1.67}], "invalidation": [], "data_kind": "historical", "usable_for_signals": false}]}"""

        /** Real GET /api/v1/strategies/NQ/evaluations?before=2026-10-15T14:00:01Z&limit=6 of the same run:
         *  strategies that disagree (liquidity bullish, trend and momentum bearish). */
        const val REAL_DISAGREEMENT = """{"instrument": "NQ", "run_id": 1, "label": "Cercetare pe date istorice: NU este performanță. Fără profit/pierdere, fără costuri, fără execuție simulată, nevalidat. Research on historical data: NOT performance.", "evaluations": [{"id": 30099, "run_id": 1, "timestamp": "2026-10-15T14:00:00+00:00", "instrument": "NQ", "contract": "NQZ6", "module": "breakout", "strategy_version": "1.0", "params_hash": "6ef08c573a85c8a3", "status": "ok", "direction": "neutral", "strength": 0.0, "strength_is_probability": false, "confidence_calibrated": false, "regime": "no_range", "setup": null, "evidence": [{"name": "range_before_last_bar", "note": "no consolidation", "value": {"top": 29885.0, "bottom": 29638.25, "height_atr": 3.94, "atr14_atr100": 1.676, "width_percentile": 87.4}}, {"name": "decision", "note": "no confirmed breakout", "value": "neutral"}, {"name": "runtime_ms", "note": "", "value": 1.13}], "invalidation": [], "data_kind": "historical", "usable_for_signals": false}, {"id": 30100, "run_id": 1, "timestamp": "2026-10-15T14:00:00+00:00", "instrument": "NQ", "contract": "NQZ6", "module": "liquidity_order_flow", "strategy_version": "1.0", "params_hash": "cea07f79364945c4", "status": "partial", "direction": "bullish", "strength": 0.8167, "strength_is_probability": false, "confidence_calibrated": false, "regime": "stop_run", "setup": {"side": "long", "targets": ["29834.75", "29867.25"], "entry_low": "29684.25", "timeframe": "5m", "entry_high": "29688.00", "horizon_bars": 24, "invalidation": "29606.50", "reward_risk_t1": 1.87}, "evidence": [{"name": "delta", "note": "data_unavailable: the feed has no aggressor side / order book", "value": null}, {"name": "cumulative_delta", "note": "data_unavailable: the feed has no aggressor side / order book", "value": null}, {"name": "absorption", "note": "data_unavailable: the feed has no aggressor side / order book", "value": null}, {"name": "bid_ask_imbalance", "note": "data_unavailable: the feed has no aggressor side / order book", "value": null}, {"name": "footprint", "note": "data_unavailable: the feed has no aggressor side / order book", "value": null}, {"name": "dom_changes", "note": "data_unavailable: the feed has no aggressor side / order book", "value": null}, {"name": "previous_day", "note": "bar-built volume profile (volume spread evenly over each bar's range)", "value": {"low": 30078.0, "poc": 30174.5, "vah": 30558.0, "val": 30078.0, "high": 30891.5}}, {"name": "session_vwap", "note": "", "value": 29834.688398}, {"name": "liquidity_sweep", "note": "traded beyond the level and closed back on above-average volume", "value": {"level": 29684.25, "extreme": 29622.5, "bars_ago": 0, "side_swept": "lows"}}, {"name": "sweep_volume_z", "note": "", "value": 1.978738}, {"name": "decision", "note": "stop run rejected", "value": "long"}, {"name": "runtime_ms", "note": "", "value": 6.94}], "invalidation": ["price below 29606.50 (beyond the sweep extreme)", "acceptance beyond the swept level 29684.25 (two closes)", "no move away from the level within 24 bars of 5m"], "data_kind": "historical", "usable_for_signals": false}, {"id": 30102, "run_id": 1, "timestamp": "2026-10-15T14:00:00+00:00", "instrument": "NQ", "contract": "NQZ6", "module": "macro_intermarket", "strategy_version": "1.0", "params_hash": "775c876011ebeff1", "status": "partial", "direction": "bullish", "strength": 0.9153, "strength_is_probability": false, "confidence_calibrated": false, "regime": "intermarket_aligned", "setup": null, "evidence": [{"name": "fed_policy", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "rates", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "inflation_cpi_pce_ppi", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "employment_nfp", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "growth_gdp", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "dollar_index", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "vix", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "economic_calendar", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "economic_surprises", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "central_bank_communication", "note": "data_unavailable: macro engines are phase 6", "value": null}, {"name": "intermarket_ES", "note": "counts: confirms up", "value": {"ci95": [0.795, 0.966], "break_p": 0.8226, "trend_t": 2.7, "corr_prior": 0.905, "corr_recent": 0.915}}, {"name": "intermarket_GC", "note": "correlation not significant: ignored", "value": {"ci95": [-0.006, 0.737], "break_p": 0.3629, "trend_t": -6.63, "corr_prior": 0.214, "corr_recent": 0.437}}, {"name": "intermarket_ZN", "note": "correlation not significant: ignored", "value": {"ci95": [-0.211, 0.627], "break_p": 0.8502, "trend_t": -3.77, "corr_prior": 0.303, "corr_recent": 0.255}}, {"name": "relative_strength_vs_ES", "note": "log return difference over 20 days", "value": 0.010833}, {"name": "decision", "note": "confirmed by ES; context only, no price levels", "value": "bullish"}, {"name": "runtime_ms", "note": "", "value": 1.49}], "invalidation": ["correlation with ES breaks or stops being significant", "the related markets' trends reverse (|t| < 2)", "macro engines (phase 6) contradict"], "data_kind": "historical", "usable_for_signals": false}, {"id": 30098, "run_id": 1, "timestamp": "2026-10-15T14:00:00+00:00", "instrument": "NQ", "contract": "NQZ6", "module": "mean_reversion", "strategy_version": "1.0", "params_hash": "04d848a349b7cd59", "status": "ok", "direction": "neutral", "strength": 0.0, "strength_is_probability": false, "confidence_calibrated": false, "regime": "trending", "setup": null, "evidence": [{"name": "deviation_vwap_sd", "note": "close - session VWAP, in VWAP standard deviations", "value": -1.556233}, {"name": "bollinger_z", "note": "n=20", "value": -1.862746}, {"name": "adx_1h", "note": "reversion needs < 20.0", "value": 53.411534}, {"name": "variance_ratio_5m", "note": "> 1 with p < 0.05 = persistent returns (trend), against reversion", "value": {"p": 0.087, "q": 6, "z": -1.71, "vr": 0.765}}, {"name": "half_life_bars", "note": "OU on close-VWAP, t=-2.93", "value": 12.588125}, {"name": "volume_z", "note": "", "value": 1.978738}, {"name": "decision", "note": "no significant deviation", "value": "neutral"}, {"name": "runtime_ms", "note": "", "value": 3.29}], "invalidation": [], "data_kind": "historical", "usable_for_signals": false}, {"id": 30101, "run_id": 1, "timestamp": "2026-10-15T14:00:00+00:00", "instrument": "NQ", "contract": "NQZ6", "module": "statistical_momentum", "strategy_version": "1.0", "params_hash": "4c29823cc355dd2f", "status": "ok", "direction": "bearish", "strength": 0.787, "strength_is_probability": false, "confidence_calibrated": false, "regime": "random_walk_like", "setup": {"side": "short", "targets": ["29432.75", "29177.75"], "entry_low": "29688.00", "timeframe": "1h", "entry_high": "29720.00", "horizon_bars": 24, "invalidation": "29943.25", "reward_risk_t1": 1.13}, "evidence": [{"name": "vol_adjusted_momentum_z", "note": "sum of 24 1h log returns / (sigma * sqrt(n))", "value": -3.448027}, {"name": "regression_t_log_price", "note": "48 hours", "value": -15.15725}, {"name": "variance_ratio_1h", "note": "q=4, last 480 hours", "value": {"p": 0.2471, "z": 1.16, "vr": 1.108}}, {"name": "variance_ratio_halves", "note": "stability of the persistence regime", "value": {"first": 1.036, "second": 1.106}}, {"name": "momentum_without_outliers_z", "note": "0 MAD outlier(s) removed", "value": -3.448027}, {"name": "acceleration_roc12", "note": "", "value": 1.477317}, {"name": "distribution", "note": "", "value": {"skew": -0.122, "excess_kurtosis": 3.033}}, {"name": "fourier_cycle", "note": "significant cycle", "value": {"p": 0.0, "period_h": 256.0}}, {"name": "haar_energy", "note": "share of variance per scale, finest first; descriptive only", "value": [0.466, 0.285, 0.114, 0.016, 0.047]}, {"name": "decision", "note": "significant, robust momentum in a non-anti-persistent regime", "value": "short"}, {"name": "runtime_ms", "note": "", "value": 1.39}], "invalidation": ["price above 29943.25 (2.0 ATR of 1h)", "vol-adjusted momentum back under |z| = 2.0", "variance ratio turns significantly below 1 (anti-persistent)", "setup older than 24 hours"], "data_kind": "historical", "usable_for_signals": false}, {"id": 30097, "run_id": 1, "timestamp": "2026-10-15T14:00:00+00:00", "instrument": "NQ", "contract": "NQZ6", "module": "trend_following", "strategy_version": "1.0", "params_hash": "9d141f78a8886989", "status": "ok", "direction": "bearish", "strength": 0.9779, "strength_is_probability": false, "confidence_calibrated": false, "regime": "trending", "setup": {"side": "short", "targets": ["29592.00", "29411.75"], "entry_low": "29756.50", "timeframe": "5m", "entry_high": "29788.25", "horizon_bars": 48, "invalidation": "29892.75", "reward_risk_t1": 1.5}, "evidence": [{"name": "structure_1h", "note": "confirmed swing pivots, k=3", "value": "LH_LL"}, {"name": "ema_alignment_1h", "note": "", "value": "down"}, {"name": "adx_1h", "note": "trend needs >= 20.0", "value": 53.411534}, {"name": "di_1h", "note": "", "value": {"plus": 6.36, "minus": 29.52}}, {"name": "efficiency_ratio_1h", "note": "", "value": 0.531394}, {"name": "volatility_1h", "note": "", "value": "unknown"}, {"name": "alignment_5m", "note": "EMA20>EMA50 and close vs VWAP", "value": "down"}, {"name": "stretch_atr_5m", "note": "", "value": 1.33121}, {"name": "rsi_5m", "note": "", "value": 38.812953}, {"name": "decision", "note": "1h trend confirmed by 5m", "value": "short"}, {"name": "runtime_ms", "note": "", "value": 9.78}], "invalidation": ["price above 29892.75", "1h structure stops being LH_LL (new confirmed higher high)", "ADX(1h) falls below 20.0", "setup older than 48 bars of 5m"], "data_kind": "historical", "usable_for_signals": false}]}"""
    }
}
