package ai.atlas.futures.data

import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener

sealed interface LiveState {
    data object Connecting : LiveState
    data class Connected(val hello: JsonObject) : LiveState
    data class Event(val type: String, val payload: JsonObject) : LiveState
    data class Closed(val code: Int, val reason: String) : LiveState
    data class Failed(val message: String) : LiveState
}

/** Close code the server uses for a missing, invalid or expired access token. */
const val CLOSE_UNAUTHORIZED = 4401

/** WebSocket to /api/v1/ws: authenticates with the access token, subscribes, emits events. */
fun liveChannel(client: OkHttpClient, url: String, token: String, channels: List<String>): Flow<LiveState> = callbackFlow {
    trySend(LiveState.Connecting)
    val ws = client.newWebSocket(
        Request.Builder().url(url).build(),
        object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                webSocket.send(buildJsonObject { put("type", "auth"); put("token", token) }.toString())
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                val obj = runCatching { AtlasJson.parseToJsonElement(text).jsonObject }.getOrNull() ?: return
                when (val type = obj["type"]?.jsonPrimitive?.content) {
                    "hello" -> {
                        trySend(LiveState.Connected(obj))
                        webSocket.send(
                            buildJsonObject {
                                put("type", "subscribe")
                                put("channels", buildJsonArray { channels.forEach { add(JsonPrimitive(it)) } })
                            }.toString(),
                        )
                    }
                    null, "pong", "subscribed" -> Unit
                    else -> trySend(LiveState.Event(type, obj))
                }
            }

            // The server closes first (e.g. 4401 when the access token expires). OkHttp waits for us to
            // answer the close frame; without this the flow would hang forever looking "connected".
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
                trySend(LiveState.Closed(code, reason))
                close()
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                trySend(LiveState.Closed(code, reason))
                close()
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                trySend(LiveState.Failed(t.message ?: "connection failed"))
                close()
            }
        },
    )
    awaitClose { ws.close(1000, "client closed") }
}
