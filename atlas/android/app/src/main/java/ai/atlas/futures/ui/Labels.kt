package ai.atlas.futures.ui

import ai.atlas.futures.R
import ai.atlas.futures.data.BrokerLabel
import ai.atlas.futures.data.FeedLabel
import ai.atlas.futures.data.ServerUrlCheck
import ai.atlas.futures.UiError
import androidx.compose.runtime.Composable
import androidx.compose.ui.res.stringResource

@Composable
fun FeedLabel.text(): String = stringResource(
    when (this) {
        FeedLabel.LIVE -> R.string.feed_live
        FeedLabel.DELAYED -> R.string.feed_delayed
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
