package ai.atlas.futures.ui.screens

import ai.atlas.futures.BuildConfig
import ai.atlas.futures.LiveConn
import ai.atlas.futures.R
import ai.atlas.futures.UiState
import ai.atlas.futures.data.DataKindLabel
import ai.atlas.futures.data.InstrumentFeedDto
import ai.atlas.futures.data.OverviewItemDto
import ai.atlas.futures.data.dataKindLabel
import ai.atlas.futures.data.displayContract
import ai.atlas.futures.data.healthLabel
import ai.atlas.futures.data.overallSeverity
import ai.atlas.futures.data.showsDataKind
import ai.atlas.futures.data.shownKind
import ai.atlas.futures.data.dataAgeMinutes
import ai.atlas.futures.data.Severity
import ai.atlas.futures.data.SignalDto
import ai.atlas.futures.data.brokerLabel
import ai.atlas.futures.data.canOfferExecution
import ai.atlas.futures.data.feedLabel
import ai.atlas.futures.data.severity
import ai.atlas.futures.ui.Screen
import ai.atlas.futures.ui.components.Chip
import ai.atlas.futures.ui.components.KeyValue
import ai.atlas.futures.ui.components.Panel
import ai.atlas.futures.ui.components.StatusRow
import ai.atlas.futures.ui.components.color
import ai.atlas.futures.ui.modeText
import ai.atlas.futures.ui.sessionText
import ai.atlas.futures.ui.text
import ai.atlas.futures.ui.warning
import ai.atlas.futures.ui.theme.AtlasColors
import ai.atlas.futures.ui.theme.Mono
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import java.util.Locale

@Composable
private fun Page(content: @Composable ColumnScope.() -> Unit) {
    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
        content = content,
    )
}

/* -------------------------------------------------------------------------- Login */

@Composable
fun LoginScreen(state: UiState, onLogin: (String, String, String) -> Unit, onDismissError: () -> Unit) {
    var server by rememberSaveable { mutableStateOf(state.serverUrl) }
    var email by rememberSaveable { mutableStateOf(state.email) }
    var password by remember { mutableStateOf("") } // never persisted into the saved-state Bundle
    Column(
        Modifier
            .fillMaxSize()
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Spacer(Modifier.padding(top = 32.dp))
        Text(stringResource(R.string.app_name), style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Bold)
        Text(stringResource(R.string.login_title), color = AtlasColors.Muted)
        OutlinedTextField(server, { server = it; onDismissError() }, Modifier.fillMaxWidth(),
            label = { Text(stringResource(R.string.login_server)) }, singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri))
        OutlinedTextField(email, { email = it; onDismissError() }, Modifier.fillMaxWidth(),
            label = { Text(stringResource(R.string.login_email)) }, singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email))
        OutlinedTextField(password, { password = it; onDismissError() }, Modifier.fillMaxWidth(),
            label = { Text(stringResource(R.string.login_password)) }, singleLine = true,
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password))
        state.error?.let { Text(it.text(), color = AtlasColors.Short) }
        Button(
            onClick = { onLogin(server, email, password); password = "" },
            enabled = !state.loading && server.isNotBlank() && email.isNotBlank() && password.isNotBlank(),
            modifier = Modifier.fillMaxWidth(),
        ) { Text(if (state.loading) stringResource(R.string.loading) else stringResource(R.string.login_button)) }
        Text(stringResource(R.string.login_note), color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall)
        Text(stringResource(R.string.disclaimer), color = AtlasColors.Warning, style = MaterialTheme.typography.bodySmall)
    }
}

/* ---------------------------------------------------------------------- Dashboard */

@Composable
fun DashboardScreen(state: UiState, onOpen: (Screen) -> Unit) = Page {
    state.error?.let { Text(it.text(), color = AtlasColors.Short) }
    StatusPanel(state, Modifier.clickable { onOpen(Screen.Connection) })
    Panel(title = stringResource(R.string.dashboard_instruments)) {
        if (state.overview.isEmpty()) Text(stringResource(R.string.loading), color = AtlasColors.Muted)
        state.overview.forEach { item ->
            val screen = Screen.entries.firstOrNull { it.route == "instrument/${item.instrument.root}" }
            InstrumentRow(item, Modifier.clickable(enabled = screen != null) { screen?.let(onOpen) }, state.feedFor(item.instrument.root))
        }
    }
    Panel(title = stringResource(R.string.dashboard_active_signals), modifier = Modifier.clickable { onOpen(Screen.Signals) }) {
        val active = state.signals.filter { it.status == "NEW" || it.status == "ACTIVE" }
        Text(active.size.toString(), style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Bold)
    }
    Text(stringResource(R.string.disclaimer), color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall)
}

@Composable
private fun StatusPanel(state: UiState, modifier: Modifier = Modifier) {
    val st = state.status
    Panel(modifier, title = stringResource(R.string.nav_connection)) {
        if (st == null) {
            Text(stringResource(R.string.loading), color = AtlasColors.Muted)
            return@Panel
        }
        val feed = feedLabel(st.marketData.state)
        val broker = brokerLabel(st.broker.state)
        StatusRow(stringResource(R.string.status_market_data), feed.text(), feed.severity())
        StatusRow(stringResource(R.string.status_broker), broker.text(), broker.severity())
        StatusRow(stringResource(R.string.status_mode), modeText(st.tradingMode),
            if (st.tradingMode == "SIGNAL_ONLY") Severity.NEUTRAL else Severity.WARNING)
        StatusRow(stringResource(R.string.status_estop),
            stringResource(if (st.emergencyStop) R.string.estop_active else R.string.estop_inactive),
            if (st.emergencyStop) Severity.ERROR else Severity.NEUTRAL)
        StatusRow(stringResource(R.string.status_live_channel), liveText(state.live), liveSeverity(state.live))
        if (!canOfferExecution(st)) {
            Text(stringResource(R.string.execution_unavailable), color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall)
        }
    }
}

@Composable
private fun liveText(l: LiveConn) = stringResource(
    when (l) {
        LiveConn.CONNECTED -> R.string.live_connected
        LiveConn.CONNECTING -> R.string.live_connecting
        LiveConn.DISCONNECTED -> R.string.live_disconnected
    },
)

private fun liveSeverity(l: LiveConn) = when (l) {
    LiveConn.CONNECTED -> Severity.OK
    LiveConn.CONNECTING -> Severity.WARNING
    LiveConn.DISCONNECTED -> Severity.ERROR
}

private fun UiState.feedFor(root: String): InstrumentFeedDto? = market?.instruments?.firstOrNull { it.root == root }

@Composable
private fun InstrumentRow(item: OverviewItemDto, modifier: Modifier = Modifier, feed: InstrumentFeedDto? = null) {
    Row(modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(item.instrument.root, fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium)
            Text(item.instrument.name, color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall)
            if (feed != null) {
                val kind = dataKindLabel(feed.shownKind())
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    Chip(if (feed.showsDataKind()) kind.text() else healthLabel(feed.health).text(), feed.overallSeverity().color())
                    feed.lastTradePrice?.let { Text(it, style = Mono) }
                }
            }
        }
        Column(horizontalAlignment = Alignment.End) {
            Text(item.frontContract.symbol, style = Mono)
            Text(sessionText(item.session.session),
                color = if (item.session.isOpen) AtlasColors.Long else AtlasColors.Muted,
                style = MaterialTheme.typography.bodySmall)
        }
        Spacer(Modifier.width(10.dp))
        Chip(stringResource(R.string.decision_none), AtlasColors.Neutral)
    }
}

/* ------------------------------------------------------------------------ Markets */

@Composable
fun MarketsScreen(state: UiState, onOpen: (Screen) -> Unit) = Page {
    state.overview.forEach { item ->
        val screen = Screen.entries.firstOrNull { it.route == "instrument/${item.instrument.root}" }
        Panel(Modifier.clickable(enabled = screen != null) { screen?.let(onOpen) }, title = item.instrument.exchange) {
            InstrumentRow(item)
            KeyValue(stringResource(R.string.front_contract), item.frontContract.longSymbol)
            KeyValue(stringResource(R.string.session), "${sessionText(item.session.session)} · ${item.session.tradingDate}")
        }
        FeedCard(state.feedFor(item.instrument.root), state)
    }
}

/** Live status of one instrument's market data. Every value says what kind of data it is; non-live
 *  data always carries a warning sentence, and nothing here is presented as a trading signal. */
@Composable
fun FeedCard(feed: InstrumentFeedDto?, state: UiState) {
    Panel(title = stringResource(R.string.md_title)) {
        if (feed == null) {
            Text(stringResource(R.string.md_unavailable), color = AtlasColors.Muted)
            return@Panel
        }
        val kind = dataKindLabel(feed.shownKind())
        val health = healthLabel(feed.health)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(feed.root, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
            Chip(if (feed.showsDataKind()) kind.text() else health.text(), feed.overallSeverity().color())
        }
        kind.warning()?.let { Text(it, color = AtlasColors.Warning, style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.Bold) }
        if (feed.fallback) {
            Text(stringResource(R.string.md_fallback, kind.text()), color = AtlasColors.Warning, style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.Bold)
        }
        feed.dataAgeMinutes()?.let {
            Text(stringResource(R.string.md_data_age, it), color = AtlasColors.Warning, style = MaterialTheme.typography.bodySmall)
        }
        StatusRow(stringResource(R.string.md_connection), health.text(), health.severity())
        val providerName = feed.activeSource ?: feed.provider ?: state.market?.provider?.name ?: "—"
        val verified = state.market?.provider?.verified ?: true
        KeyValue(stringResource(R.string.md_provider), if (verified) providerName else "$providerName (${stringResource(R.string.md_provider_unverified)})")
        KeyValue(stringResource(R.string.md_contract), feed.displayContract())
        KeyValue(stringResource(R.string.session), "${sessionText(feed.session.session)} · ${feed.session.tradingDate}")
        feed.error?.let { Text(it, color = AtlasColors.Short, style = MaterialTheme.typography.bodySmall) }
        if (kind != DataKindLabel.NONE && feed.showsDataKind()) {
            if (feed.lastTradePrice == null && feed.lastBarClose != null) {
                KeyValue(stringResource(R.string.md_bar_close), "${feed.lastBarClose} · ${feed.lastBarAt?.take(16)?.replace('T', ' ') ?: ""} UTC")
            } else {
                KeyValue(stringResource(R.string.md_last), feed.lastTradePrice ?: "—")
            }
            KeyValue(stringResource(R.string.md_bid_ask), "${feed.bid ?: "—"} / ${feed.ask ?: "—"}")
            KeyValue(stringResource(R.string.md_latency), "${feed.latencyP50Ms?.ms() ?: "—"} / ${feed.latencyP95Ms?.ms() ?: "—"}")
            KeyValue(
                stringResource(R.string.md_freshness),
                feed.freshnessS?.let { stringResource(R.string.md_freshness_value, String.format(Locale.ROOT, "%.1f", it.coerceAtLeast(0.0))) } ?: "—",
            )
            feed.counts?.let {
                KeyValue(stringResource(R.string.md_quality), stringResource(R.string.md_quality_value, it.accepted.toInt(), it.rejected.toInt(), it.missingEvents.toInt()))
            }
            feed.lastIssue?.let { KeyValue(stringResource(R.string.md_last_issue), it.issue) }
        }
        if (feed.sources.size > 1) {
            Text(stringResource(R.string.md_sources), color = AtlasColors.Muted, style = MaterialTheme.typography.labelMedium)
            feed.sources.forEach { src ->
                val h = healthLabel(src.health)
                val k = dataKindLabel(src.dataKind)
                val label = (if (src.active) "▶ " else "   ") + (src.provider ?: "—")
                StatusRow(label, "${if (h.severity() == Severity.ERROR) "—" else k.text()} · ${h.text()}", if (src.active) feed.overallSeverity() else h.severity())
            }
        }
        StatusRow(
            stringResource(R.string.md_signals_allowed),
            stringResource(if (feed.usableForSignals) R.string.md_yes else R.string.md_no),
            if (feed.usableForSignals) Severity.OK else Severity.NEUTRAL,
        )
        feed.reasons.forEach { Text("• $it", color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall) }
        if (state.live != LiveConn.CONNECTED) {
            Text(stringResource(R.string.md_stale_channel), color = AtlasColors.Warning, style = MaterialTheme.typography.bodySmall)
        }
    }
}

private fun Double.ms(): String = String.format(Locale.ROOT, if (this < 10) "%.1f ms" else "%.0f ms", this)

/* --------------------------------------------------------------------- Instrument */

@Composable
fun InstrumentScreen(root: String, state: UiState, onLoadContracts: (String) -> Unit) {
    LaunchedEffect(root) { onLoadContracts(root) }
    val item = state.overview.firstOrNull { it.instrument.root == root }
    Page {
        if (item == null) {
            Text(stringResource(R.string.loading), color = AtlasColors.Muted)
            return@Page
        }
        val i = item.instrument
        Panel(title = "${i.exchange} · ${i.root}") {
            Text(i.name, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
            KeyValue("", stringResource(R.string.tick, i.tickSize.trimZeros(), i.tickValue.trimZeros()))
            KeyValue("", stringResource(R.string.multiplier, i.multiplier.trimZeros()))
            KeyValue(stringResource(R.string.session), sessionText(item.session.session))
        }
        FeedCard(state.feedFor(root), state)
        Panel(title = stringResource(R.string.front_contract)) {
            val c = item.frontContract
            Text(c.longSymbol, style = Mono.copy(fontWeight = FontWeight.Bold))
            KeyValue(stringResource(R.string.last_trade), c.lastTradeDate)
            c.firstNoticeDate?.let { KeyValue(stringResource(R.string.first_notice), it) }
            KeyValue(stringResource(R.string.roll_date), c.rollDate)
            if (c.source == "computed") {
                Text(stringResource(R.string.computed_note), color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall)
            }
        }
        state.contracts[root]?.let { chain ->
            Panel(title = stringResource(R.string.contract_chain)) {
                chain.forEach { KeyValue(it.longSymbol, it.lastTradeDate) }
            }
        }
        Panel {
            Chip(stringResource(R.string.decision_none), AtlasColors.Neutral)
            Text(stringResource(R.string.decision_none_note), color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall)
        }
    }
}

private fun String.trimZeros(): String = if (contains('.')) trimEnd('0').trimEnd('.') else this

/* ------------------------------------------------------------------------ Signals */

@Composable
fun SignalsScreen(state: UiState) = Page {
    if (state.signals.isEmpty()) {
        Panel { Text(stringResource(R.string.signals_empty), color = AtlasColors.Muted) }
    }
    state.signals.forEach { SignalCard(it) }
}

@Composable
private fun SignalCard(s: SignalDto) {
    val color = if (s.direction == "LONG") AtlasColors.Long else AtlasColors.Short
    Panel {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(s.contractSymbol, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
            if (s.isSimulated) Chip(stringResource(R.string.signal_simulated), AtlasColors.Warning)
            Chip(s.direction, color)
            Chip(s.status, AtlasColors.Neutral)
        }
        KeyValue("Entry", s.entryPrice ?: "${s.entryZoneLow} – ${s.entryZoneHigh}")
        KeyValue("SL", s.stopLoss)
        KeyValue("TP1 / TP2", "${s.takeProfit1} / ${s.takeProfit2}")
        s.takeProfit3?.let { KeyValue("TP3", it) }
        KeyValue("R:R", s.riskReward)
        KeyValue("Score", s.qualityScore)
        // A probability is shown only when the backend marks it calibrated.
        if (s.probabilityCalibrated && s.probability != null) KeyValue("P", s.probability)
        Text(s.explanation, color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall)
    }
}

/* ------------------------------------------------------------- Settings / status */

@Composable
fun SettingsScreen(state: UiState, onLogout: () -> Unit) = Page {
    Panel(title = stringResource(R.string.settings_server)) {
        Text(state.serverUrl, style = Mono)
        Text(stringResource(R.string.signed_in_as, state.email), color = AtlasColors.Muted)
    }
    Panel(title = stringResource(R.string.status_mode)) {
        Text(state.status?.let { modeText(it.tradingMode) } ?: "—", fontWeight = FontWeight.Bold)
        Text(stringResource(R.string.settings_mode_note), color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall)
    }
    Panel { Text(stringResource(R.string.settings_language), color = AtlasColors.Muted) }
    Panel(title = stringResource(R.string.settings_licenses)) {
        Text(stringResource(R.string.settings_licenses_body), color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall)
    }
    OutlinedButton(onClick = onLogout, modifier = Modifier.fillMaxWidth()) { Text(stringResource(R.string.logout)) }
    Text("v${BuildConfig.VERSION_NAME}", color = AtlasColors.Muted, style = MaterialTheme.typography.bodySmall)
}

@Composable
fun ConnectionScreen(state: UiState) = Page {
    StatusPanel(state)
    state.status?.let { st ->
        Panel {
            KeyValue("market_data.provider", st.marketData.provider)
            KeyValue("broker.adapter", st.broker.adapter)
            KeyValue("server time", st.time.take(19).replace('T', ' ') + " UTC")
        }
    }
    val market = state.market
    if (market == null) {
        Panel { Text(stringResource(R.string.md_unavailable), color = AtlasColors.Muted) }
    } else {
        market.instruments.forEach { FeedCard(it, state) }
    }
}

@Composable
fun PlannedScreen(screen: Screen) = Page {
    Panel(title = stringResource(R.string.planned_title)) {
        Text(stringResource(screen.title), style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
        Text(stringResource(R.string.planned_body, screen.phase), color = AtlasColors.Muted)
    }
}
