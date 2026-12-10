package ai.atlas.futures.data

import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.serialization.json.JsonObject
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

/** WebSocket to /api/v1/ws: authenticates with the access token, subscribes, emits events. */
fun liveChannel(client: OkHttpClient, url: String, token: String, channels: List<String>): Flow<LiveState> = callbackFlow {
    trySend(LiveState.Connecting)
    val ws = client.newWebSocket(
        Request.Builder().url(url).build(),
        object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                webSocket.send("""{"type":"auth","token":"$token"}""")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                val obj = runCatching { AtlasJson.parseToJsonElement(text).jsonObject }.getOrNull() ?: return
                when (val type = obj["type"]?.jsonPrimitive?.content) {
                    "hello" -> {
                        trySend(LiveState.Connected(obj))
                        val list = channels.joinToString(",") { "\"$it\"" }
                        webSocket.send("""{"type":"subscribe","channels":[$list]}""")
                    }
                    null, "pong", "subscribed" -> Unit
                    else -> trySend(LiveState.Event(type, obj))
                }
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
