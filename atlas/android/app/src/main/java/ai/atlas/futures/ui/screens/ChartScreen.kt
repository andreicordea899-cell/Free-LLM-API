package ai.atlas.futures.ui.screens

import ai.atlas.futures.R
import ai.atlas.futures.UiState
import ai.atlas.futures.data.CHART_TIMEFRAMES
import ai.atlas.futures.data.ChartLabels
import ai.atlas.futures.data.chartKind
import ai.atlas.futures.data.chartPayload
import ai.atlas.futures.data.epochSeconds
import ai.atlas.futures.data.shownKind
import ai.atlas.futures.ui.theme.AtlasColors
import android.annotation.SuppressLint
import android.content.Intent
import android.net.Uri
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.webkit.WebViewAssetLoader
import kotlinx.coroutines.delay
import java.io.ByteArrayInputStream
import java.util.Locale

private const val ASSET_HOST = "appassets.androidplatform.net"
private const val CHART_URL = "https://$ASSET_HOST/assets/charts/chart.html"

/**
 * Candlestick chart drawn by TradingView Lightweight Charts (bundled, Apache 2.0) inside a WebView.
 * Prices come only from the ATLAS backend; the page cannot reach the network and never sees the
 * session token. The badge always names the data kind ATLAS assigned (LIVE / ÎNTÂRZIATE / ISTORICE /
 * SIMULATE), so old or simulated bars are never mistaken for a live market.
 */
@Composable
fun ChartScreen(
    state: UiState,
    onSelect: (root: String, timeframe: String) -> Unit,
    onReload: () -> Unit,
) {
    val chart = state.chart
    val feed = state.market?.instruments?.firstOrNull { it.root == chart.root }
    val tick = state.overview.firstOrNull { it.instrument.root == chart.root }?.instrument?.tickSize
    val labels = chartLabels()

    // Keep the chart fresh while the screen is open: fast sources more often, historical rarely.
    val kindNow = feed?.shownKind()
    LaunchedEffect(chart.key, kindNow) {
        if (chart.bars == null && !chart.loading) onReload()
        while (true) {
            delay(if (kindNow == "live" || kindNow == "delayed") 15_000 else 60_000)
            onReload()
        }
    }

    val payload = remember(chart.bars, feed?.shownKind(), feed?.usableForSignals, feed?.dataAgeS, tick, state.signals) {
        chart.bars?.takeIf { it.root == chart.root && it.timeframe == chart.timeframe }?.let { bars ->
            chartPayload(
                bars = bars,
                kind = chartKind(bars.dataKinds, feed?.shownKind()),
                usable = feed?.usableForSignals == true,
                dataAgeS = feed?.dataAgeS,
                tickSize = tick,
                signals = state.signals,
                labels = labels,
                locale = Locale.getDefault().toLanguageTag(),
            ).toString()
        }
    }
    // Latest trade from the same source and contract as the bars: moves the last candle between fetches.
    val livePrice = feed?.takeIf {
        chart.bars != null && it.contractSymbol == chart.bars.contractSymbol &&
            (it.activeSource ?: it.provider) == chart.bars.provider
    }?.let { f -> f.lastTradePrice?.toDoubleOrNull()?.let { p -> f.lastTradeAt?.let(::epochSeconds)?.let { p to it } } }

    Column(Modifier.fillMaxSize()) {
        Selector(listOf("NQ", "ES", "GC"), chart.root) { onSelect(it, chart.timeframe) }
        Selector(CHART_TIMEFRAMES.keys.toList(), chart.timeframe) { onSelect(chart.root, it) }
        val err = chart.error
        if (err != null) {
            Text(
                stringResource(R.string.chart_error, err),
                color = AtlasColors.Short,
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.padding(horizontal = 12.dp),
            )
        }
        ChartWebView(payload, livePrice, Modifier.fillMaxWidth().weight(1f))
        Text(
            stringResource(R.string.chart_attribution),
            color = AtlasColors.Muted,
            style = MaterialTheme.typography.labelSmall,
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp),
        )
    }
}

@Composable
private fun Selector(options: List<String>, selected: String, onPick: (String) -> Unit) {
    Row(
        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        options.forEach { o ->
            FilterChip(
                selected = o == selected,
                onClick = { if (o != selected) onPick(o) },
                label = { Text(o) },
                colors = FilterChipDefaults.filterChipColors(
                    selectedContainerColor = AtlasColors.Accent,
                    selectedLabelColor = AtlasColors.Text,
                    labelColor = AtlasColors.Muted,
                ),
            )
        }
    }
}

@Composable
private fun chartLabels(): ChartLabels {
    val kinds = mapOf(
        "live" to stringResource(R.string.kind_live),
        "delayed" to stringResource(R.string.kind_delayed),
        "historical" to stringResource(R.string.kind_historical),
        "simulated" to stringResource(R.string.kind_simulated),
    )
    val notSignals = stringResource(R.string.chart_not_for_signals)
    val ageFmt = stringResource(R.string.chart_data_age)
    val simulated = stringResource(R.string.kind_simulated_warning)
    val unknown = stringResource(R.string.chart_kind_unknown)
    return ChartLabels(
        kind = kinds,
        note = { kind, age, usable ->
            val parts = buildList {
                if (kind == "simulated") add(simulated)
                if (kind == "unknown") add(unknown)
                if (kind != "live" && age != null && age >= 60) add(String.format(Locale.getDefault(), ageFmt, (age / 60).toLong()))
                if (!usable) add(notSignals)
            }
            parts.joinToString(" · ").ifEmpty { null }
        },
        empty = stringResource(R.string.chart_empty),
        entry = stringResource(R.string.chart_entry),
        stop = stringResource(R.string.chart_stop),
        target = stringResource(R.string.chart_target),
    )
}

@SuppressLint("SetJavaScriptEnabled")
@Composable
private fun ChartWebView(payload: String?, livePrice: Pair<Double, Long>?, modifier: Modifier) {
    val context = LocalContext.current
    var ready by remember { mutableStateOf(false) }
    val webView = remember {
        val loader = WebViewAssetLoader.Builder()
            .setDomain(ASSET_HOST)
            .addPathHandler("/assets/", WebViewAssetLoader.AssetsPathHandler(context))
            .build()
        WebView(context).apply {
            setBackgroundColor(android.graphics.Color.parseColor("#0A0E15"))
            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = false
                allowFileAccess = false
                allowContentAccess = false
                cacheMode = WebSettings.LOAD_NO_CACHE
                setSupportZoom(false)
            }
            webViewClient = object : WebViewClient() {
                // Only the bundled assets load; every other request is refused, so the page has no network.
                override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse =
                    loader.shouldInterceptRequest(request.url)
                        ?: WebResourceResponse("text/plain", "utf-8", 403, "Forbidden", emptyMap(), ByteArrayInputStream(ByteArray(0)))

                // The TradingView attribution link opens in the browser; nothing navigates inside the chart.
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                    val url = request.url
                    if (url.scheme == "https" && url.host?.endsWith("tradingview.com") == true) {
                        runCatching { view.context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url.toString()))) }
                    }
                    return true
                }

                override fun onPageFinished(view: WebView, url: String) {
                    ready = true
                }
            }
            loadUrl(CHART_URL)
        }
    }
    DisposableEffect(webView) { onDispose { webView.destroy() } }

    LaunchedEffect(ready, payload) {
        if (ready && payload != null) webView.evaluateJavascript("window.atlas && atlas.render($payload);", null)
    }
    LaunchedEffect(ready, livePrice) {
        if (ready && livePrice != null) {
            webView.evaluateJavascript("window.atlas && atlas.tick(${livePrice.first}, ${livePrice.second});", null)
        }
    }
    AndroidView(factory = { webView }, modifier = modifier)
}
