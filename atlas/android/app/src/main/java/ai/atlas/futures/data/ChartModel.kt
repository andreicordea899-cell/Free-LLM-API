package ai.atlas.futures.data

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.addJsonObject
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import java.math.BigDecimal
import java.time.Instant
import java.time.OffsetDateTime

/* ---------------------------------------------------------------- /market/{root}/bars response */

@Serializable
data class BarDto(
    val ts: String,
    val open: String,
    val high: String,
    val low: String,
    val close: String,
    val volume: Long = 0,
    @SerialName("has_gaps") val hasGaps: Boolean = false,
    val complete: Boolean = true,
    @SerialName("data_kind") val dataKind: String? = null,
)

@Serializable
data class BarsDto(
    val root: String,
    @SerialName("contract_symbol") val contractSymbol: String? = null,
    val executable: Boolean = true,
    val provider: String? = null,
    val timeframe: String,
    @SerialName("source_timeframe") val sourceTimeframe: String? = null,
    @SerialName("data_kinds") val dataKinds: List<String> = emptyList(),
    val bars: List<BarDto> = emptyList(),
)

/** Timeframes the chart offers; the backend aggregates them from the finest stored bars. */
val CHART_TIMEFRAMES = linkedMapOf(
    "1m" to 60L, "5m" to 300L, "15m" to 900L, "30m" to 1_800L, "1h" to 3_600L, "4h" to 14_400L, "1d" to 86_400L,
)

const val CHART_MAX_BARS = 300
private const val MAX_RANGE_S = 119L * 86_400 // backend allows 120 days per request

/** Request window for [timeframe] ending [now]. Bars are only built from trades, so nights, weekends
 *  and maintenance breaks have none: the window looks back 4x further than [CHART_MAX_BARS] periods
 *  and the backend returns the newest [limit] bars in it. [dataAgeS] widens it for sources whose
 *  data is old by design (historical: hours), so their bars are not cut off by "now". */
data class ChartWindow(val start: Instant, val end: Instant, val limit: Int)

fun chartWindow(timeframe: String, now: Instant, dataAgeS: Double? = null): ChartWindow {
    val tf = CHART_TIMEFRAMES[timeframe] ?: error("unknown timeframe $timeframe")
    val age = (dataAgeS ?: 0.0).coerceIn(0.0, MAX_RANGE_S.toDouble()).toLong()
    val span = (tf * CHART_MAX_BARS * 4 + age).coerceAtMost(MAX_RANGE_S)
    val limit = if (tf >= 86_400) minOf(CHART_MAX_BARS, (MAX_RANGE_S / tf).toInt()) else CHART_MAX_BARS
    return ChartWindow(now.minusSeconds(span), now, limit)
}

/** The kind the chart badge names: the least real of what the bars are stored as and what the feed
 *  currently reports (a lagging live source is shown as delayed). Never better than either. */
fun chartKind(barKinds: List<String>, feedKind: String?): String {
    val rank = listOf("live", "delayed", "historical", "simulated")
    val all = (barKinds + listOfNotNull(feedKind)).map { it.lowercase() }
    if (all.isEmpty()) return "unknown"
    if (all.any { it !in rank }) return "unknown"
    return all.maxBy { rank.indexOf(it) }
}

/** Decimals needed to print prices on the tick grid: 0.25 -> 2, 0.10 -> 1, 1 -> 0. */
fun priceDecimals(tickSize: String?): Int =
    tickSize?.toBigDecimalOrNull()?.stripTrailingZeros()?.scale()?.coerceAtLeast(0) ?: 2

fun epochSeconds(iso: String): Long? = runCatching { OffsetDateTime.parse(iso).toEpochSecond() }.getOrNull()

/** Exponential moving average of closes, seeded with the simple average of the first [period] values. */
fun ema(closes: List<Double>, period: Int): List<Double?> {
    require(period > 0)
    val out = MutableList<Double?>(closes.size) { null }
    if (closes.size < period) return out
    val k = 2.0 / (period + 1)
    var prev = closes.subList(0, period).average()
    out[period - 1] = prev
    for (i in period until closes.size) {
        prev = closes[i] * k + prev * (1 - k)
        out[i] = prev
    }
    return out
}

/** What the chart shows for one signal: levels for live ones, a marker for every one. */
private val OPEN_SIGNAL_STATES = setOf("NEW", "ACTIVE", "MODIFIED")

data class ChartLabels(
    val kind: Map<String, String>,
    val note: (kind: String, ageS: Double?, usable: Boolean) -> String?,
    val empty: String,
    val entry: String,
    val stop: String,
    val target: String,
)

/** Builds the JSON the chart page renders. Bars of another data kind than the source reports are
 *  still drawn but the badge always names the kind ATLAS assigned: never "live" for anything else. */
fun chartPayload(
    bars: BarsDto,
    kind: String,
    usable: Boolean,
    dataAgeS: Double?,
    tickSize: String?,
    signals: List<SignalDto>,
    labels: ChartLabels,
    locale: String,
): JsonObject {
    val tfSeconds = CHART_TIMEFRAMES[bars.timeframe] ?: 60L
    val parsed = bars.bars.mapNotNull { b ->
        val t = epochSeconds(b.ts) ?: return@mapNotNull null
        val o = b.open.toDoubleOrNull(); val h = b.high.toDoubleOrNull()
        val l = b.low.toDoubleOrNull(); val c = b.close.toDoubleOrNull()
        if (o == null || h == null || l == null || c == null) null else Parsed(t, o, h, l, c, b.volume, b.hasGaps)
    }.distinctBy { it.t }.sortedBy { it.t }
    val closes = parsed.map { it.c }
    val contract = bars.contractSymbol

    return buildJsonObject {
        put("root", bars.root)
        contract?.let { put("contract", it) }
        put("timeframe", bars.timeframe)
        put("tfSeconds", tfSeconds)
        bars.provider?.let { put("provider", it) }
        put("kind", kind)
        put("kindLabel", labels.kind[kind] ?: kind.uppercase())
        labels.note(kind, dataAgeS, usable)?.let { put("note", it) }
        put("emptyText", labels.empty)
        put("precision", priceDecimals(tickSize))
        put("minMove", tickSize?.toBigDecimalOrNull()?.toDouble() ?: 0.01)
        put("locale", locale)
        putJsonArray("bars") {
            parsed.forEach { b ->
                addJsonObject {
                    put("time", b.t); put("open", b.o); put("high", b.h); put("low", b.l); put("close", b.c)
                    put("volume", b.v); put("gap", b.gap)
                }
            }
        }
        putJsonArray("overlays") {
            listOf(Triple("ema20", 20, "#3B82F6"), Triple("ema50", 50, "#F59E0B")).forEach { (id, period, color) ->
                val values = ema(closes, period)
                if (values.any { it != null }) {
                    addJsonObject {
                        put("id", id); put("title", "EMA $period"); put("color", color)
                        put("points", buildJsonArray {
                            values.forEachIndexed { i, v -> if (v != null) addJsonObject { put("time", parsed[i].t); put("value", v) } }
                        })
                    }
                }
            }
        }
        val mine = signals.filter { it.root == bars.root && contract != null && it.contractSymbol == contract }
        put("levels", signalLevels(mine, labels))
        put("markers", signalMarkers(mine, parsed.map { it.t }, tfSeconds))
    }
}

private data class Parsed(val t: Long, val o: Double, val h: Double, val l: Double, val c: Double, val v: Long, val gap: Boolean)

private fun signalLevels(signals: List<SignalDto>, labels: ChartLabels): JsonArray = buildJsonArray {
    signals.filter { it.status.uppercase() in OPEN_SIGNAL_STATES }.forEach { s ->
        val tag = if (s.isSimulated) " SIM" else ""
        fun level(price: String?, title: String, color: String, dashed: Boolean) {
            val p = price?.toDoubleOrNull() ?: return
            addJsonObject { put("price", p); put("title", title + tag); put("color", color); put("dashed", dashed) }
        }
        level(s.entryPrice, labels.entry, "#E5E9F0", false)
        level(s.entryZoneLow, labels.entry, "#8A94A8", true)
        level(s.entryZoneHigh, labels.entry, "#8A94A8", true)
        level(s.stopLoss, labels.stop, "#EF4444", true)
        level(s.takeProfit1, labels.target + "1", "#22C55E", true)
        level(s.takeProfit2, labels.target + "2", "#22C55E", true)
        level(s.takeProfit3, labels.target + "3", "#22C55E", true)
    }
}

/** One marker per signal, on the bar that contains its creation time; signals outside the loaded
 *  bars get no marker (never moved onto a bar where they did not happen). */
private fun signalMarkers(signals: List<SignalDto>, barTimes: List<Long>, tfSeconds: Long): JsonArray = buildJsonArray {
    val times = barTimes.sorted()
    signals.mapNotNull { s ->
        val created = epochSeconds(s.createdAt) ?: return@mapNotNull null
        // Bar times are period starts (daily bars start at the session open, not at midnight).
        val i = times.binarySearch(created).let { if (it >= 0) it else -it - 2 }
        val barTime = times.getOrNull(i) ?: return@mapNotNull null
        if (created >= barTime + tfSeconds) null else s to barTime
    }.sortedBy { it.second }.forEach { (s, t) ->
        val long = s.direction.uppercase() == "LONG"
        addJsonObject {
            put("time", t)
            put("position", if (long) "belowBar" else "aboveBar")
            put("shape", if (long) "arrowUp" else "arrowDown")
            put("color", if (long) "#22C55E" else "#EF4444")
            put("text", s.direction.uppercase() + if (s.isSimulated) " SIM" else "")
        }
    }
}

private fun String.toBigDecimalOrNull(): BigDecimal? = runCatching { BigDecimal(this) }.getOrNull()
