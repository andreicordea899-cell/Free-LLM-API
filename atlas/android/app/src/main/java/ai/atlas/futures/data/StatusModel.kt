package ai.atlas.futures.data

/** UI-level interpretation of /system/status. Pure logic so it is unit-testable. */
enum class Severity { OK, WARNING, ERROR, NEUTRAL }

enum class FeedLabel { LIVE, DELAYED, SIMULATED, DISCONNECTED, NOT_CONFIGURED, UNKNOWN }
enum class BrokerLabel { CONNECTED, DISCONNECTED, NOT_CONFIGURED, UNKNOWN }

fun feedLabel(state: String): FeedLabel = when (state) {
    "live" -> FeedLabel.LIVE
    "delayed" -> FeedLabel.DELAYED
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
    FeedLabel.DELAYED, FeedLabel.SIMULATED -> Severity.WARNING // never shown as live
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
