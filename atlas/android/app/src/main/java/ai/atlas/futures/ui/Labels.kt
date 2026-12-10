package ai.atlas.futures.ui

import ai.atlas.futures.R
import ai.atlas.futures.data.BrokerLabel
import ai.atlas.futures.data.DataKindLabel
import ai.atlas.futures.data.FeedLabel
import ai.atlas.futures.data.HealthLabel
import ai.atlas.futures.data.ServerUrlCheck
import ai.atlas.futures.UiError
import androidx.compose.runtime.Composable
import androidx.compose.ui.res.stringResource

@Composable
fun FeedLabel.text(): String = stringResource(
    when (this) {
        FeedLabel.LIVE -> R.string.feed_live
        FeedLabel.DELAYED -> R.string.feed_delayed
        FeedLabel.STALE -> R.string.feed_stale
        FeedLabel.HISTORICAL -> R.string.feed_historical
        FeedLabel.SIMULATED -> R.string.feed_simulated
        FeedLabel.DISCONNECTED -> R.string.feed_disconnected
        FeedLabel.NOT_CONFIGURED -> R.string.feed_not_configured
        FeedLabel.UNKNOWN -> R.string.unknown
    },
)

@Composable
fun BrokerLabel.text(): String = stringResource(
    when (this) {
        BrokerLabel.CONNECTED -> R.string.broker_connected
        BrokerLabel.DISCONNECTED -> R.string.broker_disconnected
        BrokerLabel.NOT_CONFIGURED -> R.string.feed_not_configured
        BrokerLabel.UNKNOWN -> R.string.unknown
    },
)

@Composable
fun modeText(mode: String): String = when (mode) {
    "SIGNAL_ONLY" -> stringResource(R.string.mode_signal_only)
    "CONFIRM_AND_EXECUTE" -> stringResource(R.string.mode_confirm_execute)
    else -> stringResource(R.string.unknown)
}

@Composable
fun sessionText(session: String): String = stringResource(
    when (session) {
        "rth" -> R.string.session_rth
        "eth" -> R.string.session_eth
        "maintenance" -> R.string.session_maintenance
        else -> R.string.session_closed
    },
)

@Composable
fun UiError.text(): String = when (this) {
    is UiError.Url -> stringResource(
        when (reason) {
            ServerUrlCheck.Reason.EMPTY -> R.string.url_empty
            ServerUrlCheck.Reason.MALFORMED -> R.string.url_malformed
            ServerUrlCheck.Reason.CLEARTEXT_NOT_ALLOWED -> R.string.url_cleartext
            ServerUrlCheck.Reason.HAS_CREDENTIALS -> R.string.url_credentials
        },
    )
    UiError.Network -> stringResource(R.string.error_network)
    UiError.Session -> stringResource(R.string.error_session)
    UiError.Storage -> stringResource(R.string.error_storage)
    is UiError.Server -> message
}

@Composable
fun DataKindLabel.text(): String = stringResource(
    when (this) {
        DataKindLabel.LIVE -> R.string.kind_live
        DataKindLabel.DELAYED -> R.string.kind_delayed
        DataKindLabel.HISTORICAL -> R.string.kind_historical
        DataKindLabel.SIMULATED -> R.string.kind_simulated
        DataKindLabel.NONE -> R.string.kind_none
    },
)

/** A sentence shown under every non-live price so it can never be mistaken for live data. */
@Composable
fun DataKindLabel.warning(): String? = when (this) {
    DataKindLabel.SIMULATED -> stringResource(R.string.kind_simulated_warning)
    DataKindLabel.HISTORICAL -> stringResource(R.string.kind_historical_warning)
    DataKindLabel.DELAYED -> stringResource(R.string.kind_delayed_warning)
    DataKindLabel.LIVE, DataKindLabel.NONE -> null
}

@Composable
fun HealthLabel.text(): String = stringResource(
    when (this) {
        HealthLabel.OK -> R.string.health_ok
        HealthLabel.LAGGING -> R.string.health_lagging
        HealthLabel.STALE -> R.string.health_stale
        HealthLabel.MARKET_CLOSED -> R.string.health_market_closed
        HealthLabel.DISCONNECTED -> R.string.health_disconnected
        HealthLabel.ERROR -> R.string.health_error
        HealthLabel.NOT_RUNNING -> R.string.health_not_running
        HealthLabel.NOT_CONFIGURED -> R.string.health_not_configured
        HealthLabel.REPLAY_FINISHED -> R.string.health_replay_finished
        HealthLabel.UNKNOWN -> R.string.unknown
    },
)
