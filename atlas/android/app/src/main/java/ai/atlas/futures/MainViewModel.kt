package ai.atlas.futures

import ai.atlas.futures.data.ApiException
import ai.atlas.futures.data.BarsDto
import ai.atlas.futures.data.chartWindow
import ai.atlas.futures.data.CLOSE_UNAUTHORIZED
import ai.atlas.futures.data.SecureStorageException
import ai.atlas.futures.data.AtlasApi
import ai.atlas.futures.data.ContractDto
import ai.atlas.futures.data.LiveState
import ai.atlas.futures.data.MarketStatusDto
import ai.atlas.futures.data.OverviewItemDto
import ai.atlas.futures.data.ServerUrlCheck
import ai.atlas.futures.data.SignalDto
import ai.atlas.futures.data.StrategiesLatestDto
import ai.atlas.futures.data.SystemStatusDto
import ai.atlas.futures.data.TokenStore
import ai.atlas.futures.data.checkServerUrl
import ai.atlas.futures.data.liveChannel
import ai.atlas.futures.data.decodeFeedEvent
import ai.atlas.futures.data.parseServerUrl
import ai.atlas.futures.data.withFeed
import ai.atlas.futures.data.withPrice
import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.time.Instant
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive

enum class LiveConn { CONNECTING, CONNECTED, DISCONNECTED }

data class UiState(
    val serverUrl: String = "",
    val email: String = "",
    val loggedIn: Boolean = false,
    val loading: Boolean = false,
    val error: UiError? = null,
    val overview: List<OverviewItemDto> = emptyList(),
    val status: SystemStatusDto? = null,
    val market: MarketStatusDto? = null,
    val signals: List<SignalDto> = emptyList(),
    val contracts: Map<String, List<ContractDto>> = emptyMap(),
    val live: LiveConn = LiveConn.DISCONNECTED,
    val chart: ChartState = ChartState(),
    val strategies: StrategiesState = StrategiesState(),
)

/** Latest research evaluations of the six strategies for [root] (Phase 3; never signals). */
data class StrategiesState(
    val root: String = "NQ",
    val loading: Boolean = false,
    val latest: StrategiesLatestDto? = null,
    val error: String? = null,
)

/** Bars shown by the chart screen. [bars] belong to [root]/[timeframe] only when [key] matches. */
data class ChartState(
    val root: String = "NQ",
    val timeframe: String = "5m",
    val loading: Boolean = false,
    val bars: BarsDto? = null,
    val error: String? = null,
) {
    val key get() = "$root|$timeframe"
}

sealed interface UiError {
    data class Url(val reason: ServerUrlCheck.Reason) : UiError
    data object Network : UiError
    data object Session : UiError
    data class Server(val message: String) : UiError
    data object Storage : UiError
}

class MainViewModel(app: Application) : AndroidViewModel(app) {
    private val tokens: TokenStore = (app as AtlasApplication).tokens
    private val _state = MutableStateFlow(
        UiState(
            serverUrl = tokens.serverUrl ?: BuildConfig.DEFAULT_SERVER_URL,
            email = tokens.email.orEmpty(),
            loggedIn = tokens.accessToken != null && tokens.serverUrl != null,
        ),
    )
    val state: StateFlow<UiState> = _state.asStateFlow()
    private var api: AtlasApi? = tokens.serverUrl?.let(::buildApi)
    private var liveJob: Job? = null
    private val wsClient = AtlasApi.defaultClient() // one client (one connection pool) for every reconnect

    init {
        if (_state.value.loggedIn) refresh()
    }

    private fun buildApi(url: String) = AtlasApi(parseServerUrl(url), { tokens.accessToken })

    fun login(serverUrl: String, email: String, password: String) {
        val check = checkServerUrl(serverUrl, allowLocalCleartext = BuildConfig.DEBUG)
        if (check is ServerUrlCheck.Invalid) {
            _state.update { it.copy(error = UiError.Url(check.reason)) }
            return
        }
        val url = (check as ServerUrlCheck.Ok).normalized
        val client = buildApi(url)
        _state.update { it.copy(loading = true, error = null, serverUrl = url, email = email) }
        viewModelScope.launch {
            try {
                val pair = client.login(email.trim(), password)
                tokens.serverUrl = url
                tokens.email = email.trim()
                tokens.accessToken = pair.accessToken
                tokens.refreshToken = pair.refreshToken
                api = client
                _state.update { it.copy(loggedIn = true, loading = false) }
                refresh()
            } catch (e: ApiException) {
                // On the login screen a 401 means wrong credentials, not an expired session.
                val err = if (e.isUnauthorized) UiError.Server(e.message) else e.toUiError()
                _state.update { it.copy(loading = false, error = err) }
            } catch (e: SecureStorageException) {
                tokens.clearSession()
                _state.update { it.copy(loading = false, error = UiError.Storage) }
            }
        }
    }

    fun logout() {
        liveJob?.cancel()
        tokens.clearSession()
        _state.update { UiState(serverUrl = it.serverUrl, email = it.email) }
    }

    fun clearError() = _state.update { it.copy(error = null) }

    private val refreshLock = Mutex()

    /** Exchanges the refresh token for a new pair. Concurrent callers share one refresh: whoever waits
     *  on the lock and finds the access token already replaced simply reuses it. */
    private suspend fun refreshTokens(client: AtlasApi, staleAccess: String?) = refreshLock.withLock {
        if (tokens.accessToken != staleAccess) return@withLock
        val rt = tokens.refreshToken ?: throw ApiException(401, "unauthorized", "no refresh token")
        val pair = client.refresh(rt)
        try {
            tokens.accessToken = pair.accessToken
            tokens.refreshToken = pair.refreshToken
        } catch (e: SecureStorageException) {
            throw ApiException(401, "unauthorized", "secure storage unavailable")
        }
    }

    /** Runs [block]; on a 401 tries one token refresh, then retries once. */
    private suspend fun <T> authed(block: suspend (AtlasApi) -> T): T {
        val client = api ?: throw ApiException(401, "unauthorized", "no session")
        val used = tokens.accessToken
        return try {
            block(client)
        } catch (e: ApiException) {
            if (!e.isUnauthorized) throw e
            refreshTokens(client, used)
            block(client)
        }
    }

    fun refresh() {
        _state.update { it.copy(loading = true, error = null) }
        viewModelScope.launch {
            try {
                val ov = async { authed { it.overview() } }
                val st = async { authed { it.systemStatus() } }
                val sg = async { authed { it.signals() } }
                // Market status is shown where available; its absence never hides the rest of the app.
                val md = async {
                    try {
                        authed { it.marketStatus() }
                    } catch (e: ApiException) {
                        null
                    }
                }
                _state.update {
                    it.copy(overview = ov.await(), status = st.await(), signals = sg.await(), market = md.await(), loading = false)
                }
                ensureLive()
            } catch (e: ApiException) {
                if (e.isUnauthorized) logout()
                _state.update { it.copy(loading = false, error = e.toUiError()) }
            }
        }
    }

    fun selectChart(root: String, timeframe: String) {
        _state.update { it.copy(chart = it.chart.copy(root = root, timeframe = timeframe, bars = null, error = null)) }
        loadChart()
    }

    /** Fetches bars for the selected chart from the source ATLAS currently shows for that instrument
     *  (never mixing sources), over a window that reaches back far enough for old (historical) data. */
    fun loadChart() {
        val sel = _state.value.chart
        _state.update { it.copy(chart = it.chart.copy(loading = true)) }
        viewModelScope.launch {
            val feed = _state.value.market?.instruments?.firstOrNull { it.root == sel.root }
            val window = chartWindow(sel.timeframe, Instant.now(), feed?.dataAgeS)
            try {
                val bars = authed { it.bars(sel.root, sel.timeframe, window, feed?.activeSource ?: feed?.provider) }
                _state.update { s ->
                    if (s.chart.key != sel.key) s else s.copy(chart = s.chart.copy(loading = false, bars = bars, error = null))
                }
            } catch (e: ApiException) {
                if (e.isUnauthorized) logout()
                _state.update { s ->
                    if (s.chart.key != sel.key) s else s.copy(chart = s.chart.copy(loading = false, error = e.message))
                }
            }
        }
    }

    fun selectStrategies(root: String) {
        _state.update { it.copy(strategies = it.strategies.copy(root = root, latest = null, error = null)) }
        loadStrategies()
    }

    fun loadStrategies() {
        val root = _state.value.strategies.root
        _state.update { it.copy(strategies = it.strategies.copy(loading = true)) }
        viewModelScope.launch {
            try {
                val latest = authed { it.strategiesLatest(root) }
                _state.update { s ->
                    if (s.strategies.root != root) s else s.copy(strategies = s.strategies.copy(loading = false, latest = latest, error = null))
                }
            } catch (e: ApiException) {
                if (e.isUnauthorized) logout()
                _state.update { s ->
                    if (s.strategies.root != root) s else s.copy(strategies = s.strategies.copy(loading = false, error = e.message))
                }
            }
        }
    }

    fun loadContracts(root: String) {
        viewModelScope.launch {
            runCatching { authed { it.contracts(root, 4) } }
                .onSuccess { list -> _state.update { it.copy(contracts = it.contracts + (root to list)) } }
        }
    }

    /** Keeps a WebSocket open while logged in; reconnects with backoff. The server closes with 4401
     *  when the access token expires: then the token is refreshed first, so the app never loops on a
     *  dead token. A refused refresh ends the session. */
    private fun ensureLive() {
        if (liveJob?.isActive == true) return
        liveJob = viewModelScope.launch {
            var backoff = 2_000L
            while (_state.value.loggedIn) {
                val client = api ?: break
                val token = tokens.accessToken ?: break
                var unauthorized = false
                liveChannel(wsClient, client.webSocketUrl(), token, LIVE_CHANNELS)
                    .collect { ev ->
                        when (ev) {
                            LiveState.Connecting -> _state.update { it.copy(live = LiveConn.CONNECTING) }
                            is LiveState.Connected -> {
                                backoff = 2_000L
                                _state.update { it.copy(live = LiveConn.CONNECTED) }
                            }
                            is LiveState.Event -> onLiveEvent(ev)
                            is LiveState.Closed -> {
                                unauthorized = ev.code == CLOSE_UNAUTHORIZED
                                _state.update { it.copy(live = LiveConn.DISCONNECTED) }
                            }
                            is LiveState.Failed -> _state.update { it.copy(live = LiveConn.DISCONNECTED) }
                        }
                    }
                if (unauthorized) {
                    try {
                        refreshTokens(client, token)
                        continue // fresh token: reconnect at once
                    } catch (e: ApiException) {
                        if (e.isUnauthorized) {
                            logout()
                            _state.update { it.copy(error = UiError.Session) }
                            break
                        } // network problem: fall through to the backoff
                    }
                }
                delay(backoff)
                backoff = (backoff * 2).coerceAtMost(60_000L)
            }
        }
    }

    private fun onLiveEvent(ev: LiveState.Event) {
        when (ev.type) {
            "status" -> {
                val estop = ev.payload["emergency_stop"]?.jsonPrimitive?.booleanOrNull
                val mode = ev.payload["trading_mode"]?.jsonPrimitive?.content
                _state.update { s ->
                    val st = s.status ?: return@update s
                    s.copy(status = st.copy(emergencyStop = estop ?: st.emergencyStop, tradingMode = mode ?: st.tradingMode))
                }
                refresh() // authoritative state comes from the REST endpoint
            }
            "signals" -> refresh()
            "feed" -> decodeFeedEvent(ev.payload)?.let { feed -> _state.update { s -> s.copy(market = s.market?.withFeed(feed)) } }
            "market" -> {
                val p = ev.payload
                val root = p.str("root") ?: return
                val contract = p.str("contract_symbol") ?: return
                _state.update { s ->
                    s.copy(
                        market = s.market?.withPrice(
                            root, contract, p.str("data_kind"), p.str("last"), p.str("bid"), p.str("ask"), p.str("ts"),
                            provider = p.str("provider"), barClose = p.str("bar_close"), barAt = p.str("bar_at"),
                        ),
                    )
                }
            }
        }
    }

    companion object {
        val LIVE_CHANNELS = listOf("status", "signals", "feed", "market")

        private fun JsonObject.str(key: String): String? =
            this[key]?.takeUnless { it is JsonNull }?.let { runCatching { it.jsonPrimitive.contentOrNull }.getOrNull() }
    }

    private fun ApiException.toUiError(): UiError = when {
        httpStatus == 0 -> UiError.Network
        isUnauthorized && code == "unauthorized" -> UiError.Session
        else -> UiError.Server(message)
    }
}
