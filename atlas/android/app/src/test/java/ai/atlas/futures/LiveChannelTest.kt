package ai.atlas.futures

import ai.atlas.futures.data.AtlasApi
import ai.atlas.futures.data.CLOSE_UNAUTHORIZED
import ai.atlas.futures.data.LiveState
import ai.atlas.futures.data.liveChannel
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList

/** Drives the real OkHttp WebSocket against a local server that speaks the ATLAS /ws protocol. */
class LiveChannelTest {
    private lateinit var server: MockWebServer
    private val received = CopyOnWriteArrayList<String>()

    @Before fun setUp() {
        server = MockWebServer().apply { start() }
    }

    @After fun tearDown() = server.shutdown()

    private fun serverThat(onSubscribe: (WebSocket) -> Unit = {}, onAuth: (WebSocket) -> Unit) = server.enqueue(
        MockResponse().withWebSocketUpgrade(
            object : WebSocketListener() {
                override fun onMessage(webSocket: WebSocket, text: String) {
                    received += text
                    if (text.contains("\"auth\"")) onAuth(webSocket)
                    if (text.contains("\"subscribe\"")) onSubscribe(webSocket)
                }

                override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                    webSocket.close(1000, null)
                }
            },
        ),
    )

    private fun url() = server.url("/api/v1/ws").toString().replaceFirst("http", "ws")

    @Test fun serverInitiatedCloseEndsTheFlowWithItsCode() = runBlocking {
        serverThat { ws ->
            ws.send("""{"type":"hello","user":"a@example.com","status":{}}""")
            ws.close(CLOSE_UNAUTHORIZED, "token expired")
        }
        // Before the audit fix the flow never completed here: OkHttp waited for the client's close reply.
        val states = withTimeout(10_000) { liveChannel(AtlasApi.defaultClient(), url(), "tok", listOf("status")).toList() }
        assertTrue(states.first() is LiveState.Connecting)
        assertTrue(states.any { it is LiveState.Connected })
        val closed = states.last() as LiveState.Closed
        assertEquals(CLOSE_UNAUTHORIZED, closed.code)
    }

    @Test fun authAndSubscribeAreValidJsonEvenWithOddTokens() = runBlocking {
        serverThat(onSubscribe = { ws ->
            ws.send("""{"type":"signals","id":"s1"}""")
            ws.close(1000, "bye")
        }) { ws -> ws.send("""{"type":"hello","status":{}}""") }
        val odd = "a\"b\\c"
        val states = withTimeout(10_000) { liveChannel(AtlasApi.defaultClient(), url(), odd, listOf("status", "signals")).toList() }
        val auth = kotlinx.serialization.json.Json.parseToJsonElement(received.first())
        assertEquals(odd, (auth as kotlinx.serialization.json.JsonObject)["token"].toString().let {
            kotlinx.serialization.json.Json.decodeFromString<String>(it)
        })
        assertTrue(received.any { it.contains("\"subscribe\"") && it.contains("\"signals\"") })
        assertTrue(states.any { it is LiveState.Event && it.type == "signals" })
    }
}
