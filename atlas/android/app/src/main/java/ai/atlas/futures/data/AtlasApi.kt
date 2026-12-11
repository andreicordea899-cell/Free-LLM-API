package ai.atlas.futures.data

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.KSerializer
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import kotlinx.serialization.SerializationException
import java.io.IOException
import java.util.concurrent.TimeUnit

class ApiException(val httpStatus: Int, val code: String, override val message: String, val requestId: String? = null) :
    Exception(message) {
    val isUnauthorized get() = httpStatus == 401
}

val AtlasJson = Json {
    ignoreUnknownKeys = true
    explicitNulls = false
}

/** Thin, typed client for the ATLAS REST API. All calls run on Dispatchers.IO. */
class AtlasApi(
    private val baseUrl: HttpUrl,
    private val accessToken: () -> String?,
    private val client: OkHttpClient = defaultClient(),
) {
    companion object {
        private val JSON = "application/json".toMediaType()

        fun defaultClient(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(10, TimeUnit.SECONDS)
            .readTimeout(20, TimeUnit.SECONDS)
            .pingInterval(20, TimeUnit.SECONDS)
            .build()
    }

    private fun url(path: String, query: Map<String, String> = emptyMap()): HttpUrl {
        val b = baseUrl.newBuilder()
        "api/v1/$path".split('/').filter { it.isNotEmpty() }.forEach { b.addPathSegment(it) }
        query.forEach { (k, v) -> b.addQueryParameter(k, v) }
        return b.build()
    }

    private suspend fun <T> call(
        method: String,
        path: String,
        serializer: KSerializer<T>,
        body: RequestBody? = null,
        query: Map<String, String> = emptyMap(),
        auth: Boolean = true,
    ): T = withContext(Dispatchers.IO) {
        val req = Request.Builder().url(url(path, query)).method(method, body).header("Accept", "application/json")
        if (auth) accessToken()?.let { req.header("Authorization", "Bearer $it") }
        try {
            client.newCall(req.build()).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    val env = runCatching { AtlasJson.decodeFromString(ErrorEnvelope.serializer(), text).error }.getOrNull()
                    throw ApiException(resp.code, env?.code ?: "http_${resp.code}", env?.message ?: resp.message, env?.requestId)
                }
                try {
                    AtlasJson.decodeFromString(serializer, text)
                } catch (e: SerializationException) {
                    throw ApiException(resp.code, "bad_response", "Unexpected response from server")
                } catch (e: IllegalArgumentException) {
                    throw ApiException(resp.code, "bad_response", "Unexpected response from server")
                }
            }
        } catch (e: IOException) {
            throw ApiException(0, "network_error", e.message ?: "Network error")
        }
    }

    suspend fun login(email: String, password: String): TokenPair {
        val body = buildJsonObject {
            put("email", email)
            put("password", password)
        }.toString().toRequestBody(JSON)
        return call("POST", "auth/login", TokenPair.serializer(), body, auth = false)
    }

    suspend fun refresh(refreshToken: String): TokenPair {
        val body = buildJsonObject { put("refresh_token", refreshToken) }.toString().toRequestBody(JSON)
        return call("POST", "auth/refresh", TokenPair.serializer(), body, auth = false)
    }

    suspend fun me(): UserDto = call("GET", "auth/me", UserDto.serializer())
    suspend fun overview(): List<OverviewItemDto> = call("GET", "instruments/overview", ListSerializer(OverviewItemDto.serializer()))
    suspend fun contracts(root: String, count: Int = 4): List<ContractDto> =
        call("GET", "instruments/$root/contracts", ListSerializer(ContractDto.serializer()), query = mapOf("count" to "$count"))
    suspend fun systemStatus(): SystemStatusDto = call("GET", "system/status", SystemStatusDto.serializer())
    suspend fun marketStatus(): MarketStatusDto = call("GET", "market/status", MarketStatusDto.serializer())
    suspend fun bars(root: String, timeframe: String, window: ChartWindow, provider: String? = null): BarsDto =
        call(
            "GET", "market/$root/bars", BarsDto.serializer(),
            query = buildMap {
                put("timeframe", timeframe)
                put("start", window.start.toString())
                put("end", window.end.toString())
                put("limit", "${window.limit}")
                provider?.let { put("provider", it) }
            },
        )
    suspend fun strategiesLatest(root: String): StrategiesLatestDto =
        call("GET", "strategies/$root/latest", StrategiesLatestDto.serializer())
    suspend fun signals(limit: Int = 50): List<SignalDto> =
        call("GET", "signals", ListSerializer(SignalDto.serializer()), query = mapOf("limit" to "$limit"))

    /** ws(s)://host/api/v1/ws for the live channel. */
    fun webSocketUrl(): String {
        val http = url("ws").toString()
        return if (http.startsWith("https://")) "wss://" + http.removePrefix("https://") else "ws://" + http.removePrefix("http://")
    }
}

fun parseServerUrl(raw: String): HttpUrl = raw.trim().trimEnd('/').toHttpUrl()
