package ai.atlas.futures.data

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject

/** Wire models mirroring the ATLAS backend (/api/v1). Decimals arrive as strings and stay strings
 *  until display so prices are never silently rounded by floating point. */

@Serializable
data class TokenPair(
    @SerialName("access_token") val accessToken: String,
    @SerialName("refresh_token") val refreshToken: String,
    @SerialName("access_expires_at") val accessExpiresAt: String,
    @SerialName("refresh_expires_at") val refreshExpiresAt: String,
)

@Serializable
data class UserDto(val id: String, val email: String, val role: String, @SerialName("is_active") val isActive: Boolean)

@Serializable
data class InstrumentDto(
    val root: String,
    val name: String,
    val exchange: String,
    @SerialName("asset_class") val assetClass: String,
    val currency: String,
    @SerialName("tick_size") val tickSize: String,
    @SerialName("tick_value") val tickValue: String,
    val multiplier: String,
    @SerialName("listed_months") val listedMonths: List<Int>,
    @SerialName("physically_delivered") val physicallyDelivered: Boolean,
)

@Serializable
data class ContractDto(
    val root: String,
    val symbol: String,
    @SerialName("long_symbol") val longSymbol: String,
    @SerialName("last_trade_date") val lastTradeDate: String,
    @SerialName("first_notice_date") val firstNoticeDate: String? = null,
    @SerialName("roll_date") val rollDate: String,
    val source: String,
    val executable: Boolean,
)

@Serializable
data class SessionDto(
    val root: String,
    val session: String,
    @SerialName("is_open") val isOpen: Boolean,
    @SerialName("trading_date") val tradingDate: String,
    val reason: String,
    val source: String,
)

@Serializable
data class OverviewItemDto(
    val instrument: InstrumentDto,
    @SerialName("front_contract") val frontContract: ContractDto,
    val session: SessionDto,
)

@Serializable
data class FeedDto(
    val state: String,
    val provider: String,
    /** root -> feed health ("ok", "stale", "not_running", ...) */
    val instruments: Map<String, String> = emptyMap(),
)

/* ------------------------------------------------------------------ market data (Phase 2) */

@Serializable
data class FeedSessionDto(
    val session: String,
    @SerialName("is_open") val isOpen: Boolean,
    @SerialName("trading_date") val tradingDate: String,
    val reason: String = "",
    val source: String = "computed",
)

@Serializable
data class FeedCountsDto(
    val accepted: Long = 0,
    val rejected: Long = 0,
    val duplicates: Long = 0,
    val gaps: Long = 0,
    @SerialName("missing_events") val missingEvents: Long = 0,
    @SerialName("out_of_order") val outOfOrder: Long = 0,
    val delayed: Long = 0,
)

@Serializable
data class FeedIssueDto(val issue: String, val severity: String, val ts: String, val message: String)

/** One instrument's feed, as GET /market/{root}/status and the WebSocket "feed" event send it. */
@Serializable
data class InstrumentFeedDto(
    val root: String,
    @SerialName("front_contract") val frontContract: String,
    @SerialName("front_contract_executable") val frontContractExecutable: Boolean = true,
    val session: FeedSessionDto,
    val provider: String? = null,
    @SerialName("data_kind") val dataKind: String? = null,
    val health: String,
    val connection: String? = null,
    @SerialName("contract_symbol") val contractSymbol: String? = null,
    @SerialName("last_event_at") val lastEventAt: String? = null,
    @SerialName("last_trade_price") val lastTradePrice: String? = null,
    @SerialName("last_trade_at") val lastTradeAt: String? = null,
    val bid: String? = null,
    val ask: String? = null,
    @SerialName("latency_p50_ms") val latencyP50Ms: Double? = null,
    @SerialName("latency_p95_ms") val latencyP95Ms: Double? = null,
    @SerialName("freshness_s") val freshnessS: Double? = null,
    val counts: FeedCountsDto? = null,
    @SerialName("last_issue") val lastIssue: FeedIssueDto? = null,
    val error: String? = null,
    val reconnects: Int? = null,
    @SerialName("usable_for_signals") val usableForSignals: Boolean = false,
    val reasons: List<String> = emptyList(),
    // Several sources (live > delayed > historical): which one is shown and why.
    @SerialName("active_source") val activeSource: String? = null,
    @SerialName("effective_kind") val effectiveKind: String? = null,
    val fallback: Boolean = false,
    val sources: List<FeedSourceDto> = emptyList(),
    @SerialName("data_age_s") val dataAgeS: Double? = null,
    @SerialName("expected_delay_s") val expectedDelayS: Double? = null,
    @SerialName("last_bar_close") val lastBarClose: String? = null,
    @SerialName("last_bar_at") val lastBarAt: String? = null,
)

@Serializable
data class FeedSourceDto(
    val provider: String? = null,
    @SerialName("data_kind") val dataKind: String? = null,
    val health: String = "unknown",
    @SerialName("freshness_s") val freshnessS: Double? = null,
    @SerialName("data_age_s") val dataAgeS: Double? = null,
    @SerialName("latency_p50_ms") val latencyP50Ms: Double? = null,
    val error: String? = null,
    val active: Boolean = false,
)

@Serializable
data class ProviderInfoDto(
    val name: String,
    val status: String,
    val verified: Boolean = false,
    val note: String? = null,
    val names: List<String> = emptyList(),
)

@Serializable
data class MarketStatusDto(
    val time: String,
    val state: String,
    val provider: ProviderInfoDto,
    val instruments: List<InstrumentFeedDto>,
)

@Serializable
data class BrokerDto(val state: String, val adapter: String)

@Serializable
data class SystemStatusDto(
    val time: String,
    @SerialName("market_data") val marketData: FeedDto,
    val broker: BrokerDto,
    @SerialName("trading_mode") val tradingMode: String,
    @SerialName("emergency_stop") val emergencyStop: Boolean,
    @SerialName("execution_available") val executionAvailable: Boolean,
)

@Serializable
data class SignalDto(
    val id: String,
    val root: String,
    @SerialName("contract_symbol") val contractSymbol: String,
    val direction: String,
    val timeframe: String,
    @SerialName("entry_price") val entryPrice: String? = null,
    @SerialName("entry_zone_low") val entryZoneLow: String? = null,
    @SerialName("entry_zone_high") val entryZoneHigh: String? = null,
    @SerialName("stop_loss") val stopLoss: String,
    @SerialName("take_profit_1") val takeProfit1: String,
    @SerialName("take_profit_2") val takeProfit2: String,
    @SerialName("take_profit_3") val takeProfit3: String? = null,
    @SerialName("risk_reward") val riskReward: String,
    @SerialName("quality_score") val qualityScore: String,
    val probability: String? = null,
    @SerialName("probability_calibrated") val probabilityCalibrated: Boolean,
    @SerialName("created_at") val createdAt: String,
    @SerialName("expires_at") val expiresAt: String,
    @SerialName("supporting_strategies") val supportingStrategies: List<JsonElement> = emptyList(),
    @SerialName("contradicting_strategies") val contradictingStrategies: List<JsonElement> = emptyList(),
    @SerialName("market_regime") val marketRegime: String,
    val explanation: String,
    val invalidation: List<JsonElement> = emptyList(),
    val status: String,
    @SerialName("data_quality") val dataQuality: String,
    @SerialName("is_simulated") val isSimulated: Boolean,
)

@Serializable
data class ErrorEnvelope(val error: ErrorBody)

@Serializable
data class ErrorBody(
    val code: String,
    val message: String,
    @SerialName("request_id") val requestId: String? = null,
    val details: JsonElement? = null,
)

/** A message pushed over the WebSocket. Only `type` is guaranteed. */
@Serializable
data class LiveEvent(val type: String, val raw: JsonObject)
