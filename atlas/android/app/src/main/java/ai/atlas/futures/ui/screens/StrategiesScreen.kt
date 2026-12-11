package ai.atlas.futures.ui.screens

import ai.atlas.futures.R
import ai.atlas.futures.UiState
import ai.atlas.futures.data.StrategyDirection
import ai.atlas.futures.data.StrategyEvalDto
import ai.atlas.futures.data.decisionNote
import ai.atlas.futures.data.evaluated
import ai.atlas.futures.data.evidenceLines
import ai.atlas.futures.data.ordered
import ai.atlas.futures.data.scorePercent
import ai.atlas.futures.data.shownDirection
import ai.atlas.futures.data.signalsAllowed
import ai.atlas.futures.data.statusSeverity
import ai.atlas.futures.data.unavailableInputs
import ai.atlas.futures.ui.components.Chip
import ai.atlas.futures.ui.components.KeyValue
import ai.atlas.futures.ui.components.Panel
import ai.atlas.futures.ui.components.color
import ai.atlas.futures.ui.theme.AtlasColors
import ai.atlas.futures.ui.theme.Mono
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/** The six strategies (Phase 3). Research only: every output here is an analytical opinion on
 *  historical (or otherwise non-live) data. No signal, no order, no combined decision (Phase 5). */
@Composable
fun StrategiesScreen(state: UiState, onSelect: (String) -> Unit, onReload: () -> Unit) {
    val st = state.strategies
    LaunchedEffect(st.root) { if (st.latest == null && !st.loading) onReload() }

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(14.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            listOf("NQ", "ES", "GC").forEach { r ->
                FilterChip(
                    selected = r == st.root,
                    onClick = { if (r != st.root) onSelect(r) },
                    label = { Text(r) },
                    colors = FilterChipDefaults.filterChipColors(
                        selectedContainerColor = AtlasColors.Accent,
                        selectedLabelColor = AtlasColors.Text,
                        labelColor = AtlasColors.Muted,
                    ),
                )
            }
        }
        if (st.loading) LinearProgressIndicator(Modifier.fillMaxWidth())
        st.error?.let { Text(stringResource(R.string.strat_error, it), color = AtlasColors.Short, style = MaterialTheme.typography.bodySmall) }

        val latest = st.latest?.takeIf { it.instrument == st.root }
        // Research banner: always shown, whatever the payload says.
        Panel {
            Chip(stringResource(R.string.strat_research), AtlasColors.Warning)
            Text(stringResource(R.string.strat_research_note), color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall)
            Text(
                stringResource(if (latest?.signalsAllowed() == true) R.string.strat_gate_open else R.string.strat_gate_closed),
                color = AtlasColors.Muted,
                style = MaterialTheme.typography.bodySmall,
            )
        }
        if (latest == null) return@Column
        if (latest.evaluations.isEmpty()) {
            Panel { Text(stringResource(R.string.strat_none), color = AtlasColors.Muted) }
            return@Column
        }

        Panel(title = stringResource(R.string.strat_agreement)) {
            val a = latest.agreement
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Chip(stringResource(R.string.strat_bullish_n, a?.bullish ?: 0), AtlasColors.Long)
                Chip(stringResource(R.string.strat_bearish_n, a?.bearish ?: 0), AtlasColors.Short)
                Chip(stringResource(R.string.strat_neutral_n, a?.neutral ?: 0), AtlasColors.Neutral)
            }
            Text(stringResource(R.string.strat_no_combined), color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall)
            KeyValue(stringResource(R.string.strat_contract), latest.contract ?: "—")
            KeyValue(stringResource(R.string.strat_data_kind), kindText(latest.dataKind))
            KeyValue(stringResource(R.string.strat_as_of), latest.timestamp?.let(::shortUtc) ?: "—")
        }
        latest.ordered().forEach { StrategyCard(it) }
    }
}

@Composable
private fun StrategyCard(e: StrategyEvalDto) {
    var open by rememberSaveable(e.module, e.timestamp) { mutableStateOf(false) }
    Panel(modifier = Modifier.clickable { open = !open }) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(moduleName(e.module), Modifier.weight(1f), fontWeight = FontWeight.SemiBold)
            Chip(statusText(e.status), e.statusSeverity().color())
        }
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            val d = e.shownDirection()
            Chip(directionText(d), directionColor(d))
            if (e.evaluated()) {
                Text(
                    stringResource(R.string.strat_score, e.scorePercent()),
                    color = AtlasColors.Muted,
                    style = MaterialTheme.typography.bodySmall,
                )
            }
        }
        e.regime?.let { KeyValue(stringResource(R.string.strat_regime), it) }
        e.decisionNote()?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
        e.setup?.let { s ->
            Text(stringResource(R.string.strat_setup_title), color = AtlasColors.Muted, style = MaterialTheme.typography.labelMedium)
            KeyValue(stringResource(R.string.strat_side), if (s.side == "long") "LONG" else "SHORT")
            KeyValue(stringResource(R.string.strat_entry), if (s.entryLow == s.entryHigh) s.entryLow else "${s.entryLow} – ${s.entryHigh}")
            KeyValue(stringResource(R.string.strat_invalidation_level), s.invalidation)
            KeyValue(stringResource(R.string.strat_targets), s.targets.joinToString(" / "))
            s.rewardRiskT1?.let { KeyValue("R:R (T1)", String.format(java.util.Locale.US, "%.2f", it)) }
            KeyValue(stringResource(R.string.strat_horizon), "${s.horizonBars} × ${s.timeframe}")
            Text(stringResource(R.string.strat_setup_note), color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall)
        }
        val missing = e.unavailableInputs()
        if (missing.isNotEmpty()) {
            Text(stringResource(R.string.strat_unavailable, missing.joinToString(", ")), color = AtlasColors.Warning, style = MaterialTheme.typography.bodySmall)
        }
        if (open) {
            if (e.invalidation.isNotEmpty()) {
                Text(stringResource(R.string.strat_invalidation), color = AtlasColors.Muted, style = MaterialTheme.typography.labelMedium)
                e.invalidation.forEach { Text("• $it", style = MaterialTheme.typography.bodySmall) }
            }
            Text(stringResource(R.string.strat_evidence), color = AtlasColors.Muted, style = MaterialTheme.typography.labelMedium)
            e.evidenceLines(20).forEach { (k, v) ->
                Text("$k: $v", style = Mono.copy(fontSize = 12.sp))
            }
            e.strategyVersion?.let { Text("v$it", color = AtlasColors.Muted, style = MaterialTheme.typography.labelSmall) }
        } else {
            Text(stringResource(R.string.strat_tap_details), color = AtlasColors.Muted, style = MaterialTheme.typography.labelSmall)
        }
    }
}

@Composable
private fun moduleName(m: String): String = stringResource(
    when (m) {
        "trend_following" -> R.string.strat_trend
        "mean_reversion" -> R.string.strat_mean_reversion
        "breakout" -> R.string.strat_breakout
        "liquidity_order_flow" -> R.string.strat_liquidity
        "statistical_momentum" -> R.string.strat_momentum
        "macro_intermarket" -> R.string.strat_macro
        else -> R.string.unknown
    },
)

@Composable
private fun statusText(s: String): String = stringResource(
    when (s) {
        "ok" -> R.string.strat_status_ok
        "partial" -> R.string.strat_status_partial
        "insufficient_data" -> R.string.strat_status_insufficient
        "data_unavailable" -> R.string.strat_status_unavailable
        else -> R.string.strat_status_error
    },
)

@Composable
private fun directionText(d: StrategyDirection): String = stringResource(
    when (d) {
        StrategyDirection.BULLISH -> R.string.strat_dir_bullish
        StrategyDirection.BEARISH -> R.string.strat_dir_bearish
        StrategyDirection.NEUTRAL -> R.string.strat_dir_neutral
    },
)

private fun directionColor(d: StrategyDirection): Color = when (d) {
    StrategyDirection.BULLISH -> AtlasColors.Long
    StrategyDirection.BEARISH -> AtlasColors.Short
    StrategyDirection.NEUTRAL -> AtlasColors.Neutral
}

@Composable
private fun kindText(k: String?): String = stringResource(
    when (k) {
        "live" -> R.string.kind_live
        "delayed" -> R.string.kind_delayed
        "historical" -> R.string.kind_historical
        "simulated" -> R.string.kind_simulated
        else -> R.string.unknown
    },
)

/** "2026-12-10 20:00 UTC" from an ISO-8601 timestamp; the raw text if it does not parse. */
internal fun shortUtc(iso: String): String = runCatching {
    val t = java.time.OffsetDateTime.parse(iso).withOffsetSameInstant(java.time.ZoneOffset.UTC)
    String.format(java.util.Locale.US, "%tF %<tR UTC", t)
}.getOrDefault(iso)
