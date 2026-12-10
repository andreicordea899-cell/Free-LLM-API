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
data class FeedDto(val state: String, val provider: String)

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
