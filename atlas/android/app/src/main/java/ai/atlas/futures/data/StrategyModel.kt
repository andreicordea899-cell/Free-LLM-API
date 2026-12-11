package ai.atlas.futures.data

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive

/* --------------------------------------------------------- GET /strategies/{root}/latest (Phase 3) */

/** The six strategies, in the order ATLAS shows them. The backend refuses any other module name. */
val STRATEGY_MODULES = listOf(
    "trend_following", "mean_reversion", "breakout", "liquidity_order_flow", "statistical_momentum", "macro_intermarket",
)

@Serializable
data class SignalGateDto(
    @SerialName("signals_enabled") val signalsEnabled: Boolean = false,
    val reason: String? = null,
)

@Serializable
data class SetupDto(
    val side: String,
    @SerialName("entry_low") val entryLow: String,
    @SerialName("entry_high") val entryHigh: String,
    val invalidation: String,
    val targets: List<String> = emptyList(),
    val timeframe: String,
    @SerialName("horizon_bars") val horizonBars: Int = 0,
    @SerialName("reward_risk_t1") val rewardRiskT1: Double? = null,
)

@Serializable
data class EvidenceDto(val name: String, val value: JsonElement = JsonNull, val note: String = "")

@Serializable
data class StrategyEvalDto(
    val module: String,
    val timestamp: String,
    val contract: String? = null,
    val status: String,
    val direction: String,
    val strength: Double,
    @SerialName("strength_is_probability") val strengthIsProbability: Boolean = false,
    @SerialName("confidence_calibrated") val confidenceCalibrated: Boolean = false,
    val regime: String? = null,
    val setup: SetupDto? = null,
    val evidence: List<EvidenceDto> = emptyList(),
    val invalidation: List<String> = emptyList(),
    @SerialName("data_kind") val dataKind: String? = null,
    @SerialName("usable_for_signals") val usableForSignals: Boolean = false,
    @SerialName("strategy_version") val strategyVersion: String? = null,
)

@Serializable
data class AgreementDto(
    val bullish: Int = 0,
    val bearish: Int = 0,
    val neutral: Int = 0,
    @SerialName("combined_decision") val combinedDecision: String? = null,
)

@Serializable
data class StrategiesLatestDto(
    val instrument: String,
    @SerialName("run_id") val runId: Long? = null,
    val timestamp: String? = null,
    val contract: String? = null,
    @SerialName("data_kind") val dataKind: String? = null,
    val label: String? = null,
    @SerialName("signal_gate") val signalGate: SignalGateDto = SignalGateDto(),
    @SerialName("strength_is_probability") val strengthIsProbability: Boolean = false,
    val agreement: AgreementDto? = null,
    val evaluations: List<StrategyEvalDto> = emptyList(),
    val note: String? = null,
)

/* ---------------------------------------------------------------- pure display helpers */

enum class StrategyDirection { BULLISH, BEARISH, NEUTRAL }

/** Direction as shown. A module that was not evaluated (insufficient data, data unavailable, error) is
 *  never shown with a direction, whatever the payload says. */
fun StrategyEvalDto.shownDirection(): StrategyDirection = when {
    !evaluated() -> StrategyDirection.NEUTRAL
    direction == "bullish" -> StrategyDirection.BULLISH
    direction == "bearish" -> StrategyDirection.BEARISH
    else -> StrategyDirection.NEUTRAL
}

fun StrategyEvalDto.evaluated(): Boolean = status == "ok" || status == "partial"

fun StrategyEvalDto.statusSeverity(): Severity = when (status) {
    "ok" -> Severity.OK
    "partial" -> Severity.WARNING
    "insufficient_data", "data_unavailable" -> Severity.NEUTRAL
    else -> Severity.ERROR
}

/** Strength as a 0–100 score. It is a score, not a probability, and is labelled so wherever shown. */
fun StrategyEvalDto.scorePercent(): Int = (strength.coerceIn(0.0, 1.0) * 100).toInt()

/** The decision note the strategy wrote (evidence "decision"), if any. */
fun StrategyEvalDto.decisionNote(): String? =
    evidence.firstOrNull { it.name == "decision" }?.let { e -> e.note.ifBlank { e.value.plainText() } }?.takeIf { it.isNotBlank() }

/** Evidence items for display: names with a short plain value; the decision note is shown separately. */
fun StrategyEvalDto.evidenceLines(max: Int = 8): List<Pair<String, String>> = evidence
    .filter { it.name != "decision" && it.name != "runtime_ms" && !it.note.startsWith("data_unavailable") }
    .map { it.name to listOf(it.value.plainText(), it.note).filter { s -> s.isNotBlank() }.joinToString(" · ") }
    .filter { it.second.isNotBlank() }
    .take(max)

/** Evidence names whose input ATLAS does not have (e.g. order-flow delta without tick data). */
fun StrategyEvalDto.unavailableInputs(): List<String> =
    evidence.filter { it.note.startsWith("data_unavailable") || it.value.plainText() == "data_unavailable" }.map { it.name }

/** Evaluations ordered as the six strategies are, so the screen always lists them the same way. */
fun StrategiesLatestDto.ordered(): List<StrategyEvalDto> =
    evaluations.sortedBy { STRATEGY_MODULES.indexOf(it.module).let { i -> if (i < 0) Int.MAX_VALUE else i } }

/** Signals may only be offered when the gate is open AND every evaluation is on usable (LIVE) data.
 *  In Phase 3 the backend always keeps the gate closed; this guards the app against a wrong payload. */
fun StrategiesLatestDto.signalsAllowed(): Boolean =
    signalGate.signalsEnabled && evaluations.isNotEmpty() && evaluations.all { it.usableForSignals && it.dataKind == "live" }

private fun JsonElement.plainText(): String = when (this) {
    is JsonNull -> ""
    is JsonPrimitive -> content
    else -> toString().take(80)
}
