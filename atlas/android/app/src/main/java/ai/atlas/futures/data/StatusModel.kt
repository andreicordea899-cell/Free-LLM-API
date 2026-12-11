package ai.atlas.futures.data

import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.JsonObject

/** UI-level interpretation of /system/status. Pure logic so it is unit-testable. */
enum class Severity { OK, WARNING, ERROR, NEUTRAL }

enum class FeedLabel { LIVE, DELAYED, STALE, HISTORICAL, SIMULATED, DISCONNECTED, NOT_CONFIGURED, UNKNOWN }
enum class BrokerLabel { CONNECTED, DISCONNECTED, NOT_CONFIGURED, UNKNOWN }

fun feedLabel(state: String): FeedLabel = when (state) {
    "live" -> FeedLabel.LIVE
    "delayed" -> FeedLabel.DELAYED
    "stale" -> FeedLabel.STALE
    "historical" -> FeedLabel.HISTORICAL
    "simulated" -> FeedLabel.SIMULATED
    "disconnected" -> FeedLabel.DISCONNECTED
    "not_configured" -> FeedLabel.NOT_CONFIGURED
    else -> FeedLabel.UNKNOWN
}

fun brokerLabel(state: String): BrokerLabel = when (state) {
    "connected" -> BrokerLabel.CONNECTED
    "disconnected" -> BrokerLabel.DISCONNECTED
    "not_configured" -> BrokerLabel.NOT_CONFIGURED
    else -> BrokerLabel.UNKNOWN
}

fun FeedLabel.severity(): Severity = when (this) {
    FeedLabel.LIVE -> Severity.OK
    FeedLabel.DELAYED, FeedLabel.STALE, FeedLabel.HISTORICAL, FeedLabel.SIMULATED -> Severity.WARNING // never shown as live
    FeedLabel.DISCONNECTED, FeedLabel.UNKNOWN -> Severity.ERROR
    FeedLabel.NOT_CONFIGURED -> Severity.NEUTRAL
}

fun BrokerLabel.severity(): Severity = when (this) {
    BrokerLabel.CONNECTED -> Severity.OK
    BrokerLabel.DISCONNECTED, BrokerLabel.UNKNOWN -> Severity.ERROR
    BrokerLabel.NOT_CONFIGURED -> Severity.NEUTRAL
}

/** True only when the backend itself says execution is possible. The app never infers it. */
fun canOfferExecution(s: SystemStatusDto): Boolean =
    s.executionAvailable && s.tradingMode == "CONFIRM_AND_EXECUTE" && !s.emergencyStop && s.broker.state == "connected"

/* ------------------------------------------------------------ market data (Phase 2) */

/** What kind of data an instrument shows. NONE = no data at all (nothing configured / running). */
enum class DataKindLabel { LIVE, DELAYED, HISTORICAL, SIMULATED, NONE }

fun dataKindLabel(kind: String?): DataKindLabel = when (kind) {
    "live" -> DataKindLabel.LIVE
    "delayed" -> DataKindLabel.DELAYED
    "historical" -> DataKindLabel.HISTORICAL
    "simulated" -> DataKindLabel.SIMULATED
    else -> DataKindLabel.NONE
}

/** Only LIVE data may ever look "OK". */
fun DataKindLabel.severity(): Severity = when (this) {
    DataKindLabel.LIVE -> Severity.OK
    DataKindLabel.DELAYED, DataKindLabel.HISTORICAL, DataKindLabel.SIMULATED -> Severity.WARNING
    DataKindLabel.NONE -> Severity.NEUTRAL
}

enum class HealthLabel { OK, LAGGING, STALE, MARKET_CLOSED, DISCONNECTED, ERROR, NOT_RUNNING, NOT_CONFIGURED, REPLAY_FINISHED, UNKNOWN }

fun healthLabel(health: String): HealthLabel = when (health) {
    "ok" -> HealthLabel.OK
    "lagging" -> HealthLabel.LAGGING
    "stale" -> HealthLabel.STALE
    "market_closed" -> HealthLabel.MARKET_CLOSED
    "disconnected" -> HealthLabel.DISCONNECTED
    "error" -> HealthLabel.ERROR
    "not_running" -> HealthLabel.NOT_RUNNING
    "not_configured" -> HealthLabel.NOT_CONFIGURED
    "replay_finished" -> HealthLabel.REPLAY_FINISHED
    else -> HealthLabel.UNKNOWN
}

fun HealthLabel.severity(): Severity = when (this) {
    HealthLabel.OK -> Severity.OK
    HealthLabel.LAGGING, HealthLabel.STALE, HealthLabel.REPLAY_FINISHED -> Severity.WARNING
    HealthLabel.DISCONNECTED, HealthLabel.ERROR, HealthLabel.NOT_RUNNING, HealthLabel.UNKNOWN -> Severity.ERROR
    HealthLabel.MARKET_CLOSED, HealthLabel.NOT_CONFIGURED -> Severity.NEUTRAL
}

/** A feed is shown as healthy only if the data is LIVE *and* the feed is OK: simulated data from a
 *  perfectly running simulator is still a warning. */
fun InstrumentFeedDto.overallSeverity(): Severity {
    val kind = dataKindLabel(shownKind()).severity()
    val health = healthLabel(health).severity()
    return when {
        health == Severity.ERROR -> Severity.ERROR
        kind == Severity.WARNING || health == Severity.WARNING -> Severity.WARNING
        kind == Severity.OK && health == Severity.OK -> Severity.OK
        else -> Severity.NEUTRAL
    }
}

/** The badge shows the data kind only while the feed is alive. A dead feed (error, disconnected,
 *  worker not running) shows its health instead, so "LIVE" is never displayed on a feed that is down. */
fun InstrumentFeedDto.showsDataKind(): Boolean = healthLabel(health).severity() != Severity.ERROR

/** The kind of data shown: a "live" source running later than live is shown as DELAYED (the backend
 *  only ever downgrades a label). */
fun InstrumentFeedDto.shownKind(): String? = effectiveKind ?: dataKind

/** Age of the shown data in whole minutes when it matters (delayed / historical), else null. */
fun InstrumentFeedDto.dataAgeMinutes(): Long? =
    dataAgeS?.takeIf { dataKindLabel(shownKind()) != DataKindLabel.LIVE && it >= 60 }?.let { (it / 60).toLong() }

/** The contract whose prices are shown (the tracked one), falling back to the executable front. */
fun InstrumentFeedDto.displayContract(): String = contractSymbol ?: frontContract

/** Replaces one instrument with a fresher view (WebSocket "feed" event: same shape as the REST view). */
fun MarketStatusDto.withFeed(feed: InstrumentFeedDto): MarketStatusDto {
    val replaced = instruments.map { if (it.root == feed.root) feed else it }
    return copy(instruments = if (instruments.any { it.root == feed.root }) replaced else instruments + feed)
}

/** Applies a WebSocket "market" price event. Ignored unless it is for the contract being displayed and
 *  comes from the instrument's ACTIVE source with the same data kind, so prices of two contracts or
 *  two sources (e.g. live and historical) are never mixed. */
fun MarketStatusDto.withPrice(
    root: String, contract: String, dataKind: String?, last: String?, bid: String?, ask: String?, ts: String?,
    provider: String? = null, barClose: String? = null, barAt: String? = null,
): MarketStatusDto = copy(
    instruments = instruments.map { f ->
        val otherSource = provider != null && f.activeSource != null && provider != f.activeSource
        val otherKind = dataKind != null && f.dataKind != null && dataKind != f.dataKind
        if (f.root != root || f.displayContract() != contract || otherKind || otherSource) f
        else f.copy(
            lastTradePrice = last ?: f.lastTradePrice,
            bid = bid ?: f.bid,
            ask = ask ?: f.ask,
            lastBarClose = barClose ?: f.lastBarClose,
            lastBarAt = barAt ?: f.lastBarAt,
            lastEventAt = ts ?: f.lastEventAt,
        )
    },
)

/** WebSocket "feed" payload -> instrument view; null if the payload is not a valid feed view. */
fun decodeFeedEvent(payload: JsonObject): InstrumentFeedDto? = try {
    AtlasJson.decodeFromJsonElement(InstrumentFeedDto.serializer(), payload)
} catch (e: SerializationException) {
    null
} catch (e: IllegalArgumentException) {
    null
}
