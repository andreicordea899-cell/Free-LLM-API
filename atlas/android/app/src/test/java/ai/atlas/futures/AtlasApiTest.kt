package ai.atlas.futures

import ai.atlas.futures.data.ApiException
import ai.atlas.futures.data.AtlasApi
import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

/** Payloads below are verbatim shapes produced by the ATLAS backend (captured from the running API). */
class AtlasApiTest {
    private lateinit var server: MockWebServer
    private var token: String? = "tok-123"
    private lateinit var api: AtlasApi

    @Before fun setUp() {
        server = MockWebServer().apply { start() }
        api = AtlasApi(server.url("/"), { token })
    }

    @After fun tearDown() = server.shutdown()

    private fun json(body: String, code: Int = 200) =
        server.enqueue(MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body))

    @Test fun overviewParsesAndSendsBearer() = runTest {
        json(
            """[{"instrument":{"root":"ES","name":"E-mini S&P 500","exchange":"CME","asset_class":"equity_index",
            "currency":"USD","tick_size":"0.25000000","tick_value":"12.5000","multiplier":"50.0000",
            "listed_months":[3,6,9,12],"physically_delivered":false},
            "front_contract":{"root":"ES","symbol":"ESH7","long_symbol":"ESH2027","year":2027,"month":3,
            "last_trade_date":"2027-03-19","first_notice_date":null,"roll_date":"2027-03-11","source":"computed","executable":true},
            "session":{"root":"ES","at":"2026-12-10T18:57:21Z","session":"rth","is_open":true,"trading_date":"2026-12-10",
            "reason":"regular trading hours","source":"computed"}}]""",
        )
        val ov = api.overview()
        assertEquals("ESH7", ov[0].frontContract.symbol)
        assertNull(ov[0].frontContract.firstNoticeDate)
        assertEquals("0.25000000", ov[0].instrument.tickSize) // decimals stay exact strings
        val req = server.takeRequest()
        assertEquals("/api/v1/instruments/overview", req.path)
        assertEquals("Bearer tok-123", req.getHeader("Authorization"))
    }

    @Test fun statusParses() = runTest {
        json(
            """{"time":"2026-12-10T18:57:21.507943+00:00","market_data":{"state":"not_configured","provider":"none"},
            "broker":{"state":"not_configured","adapter":"none"},"trading_mode":"SIGNAL_ONLY","emergency_stop":false,
            "execution_available":false}""",
        )
        val s = api.systemStatus()
        assertEquals("SIGNAL_ONLY", s.tradingMode)
        assertEquals(false, s.executionAvailable)
    }

    @Test fun loginIsUnauthenticatedAndPostsJson() = runTest {
        json("""{"access_token":"a","refresh_token":"r","token_type":"bearer","access_expires_at":"x","refresh_expires_at":"y"}""")
        val pair = api.login("admin@example.com", "pw")
        assertEquals("a", pair.accessToken)
        val req = server.takeRequest()
        assertEquals("POST", req.method)
        assertNull(req.getHeader("Authorization"))
        assertTrue(req.body.readUtf8().contains("\"email\":\"admin@example.com\""))
    }

    @Test fun errorEnvelopeBecomesApiException() = runTest {
        json("""{"error":{"code":"unauthorized","message":"Invalid credentials","details":null,"request_id":"rid1"}}""", 401)
        try {
            api.login("a@example.com", "bad")
            fail("expected ApiException")
        } catch (e: ApiException) {
            assertEquals(401, e.httpStatus)
            assertEquals("unauthorized", e.code)
            assertEquals("Invalid credentials", e.message)
            assertEquals("rid1", e.requestId)
            assertTrue(e.isUnauthorized)
        }
    }

    @Test fun networkFailureIsReportedNotHidden() = runTest {
        server.shutdown()
        try {
            api.systemStatus()
            fail("expected ApiException")
        } catch (e: ApiException) {
            assertEquals(0, e.httpStatus)
            assertEquals("network_error", e.code)
        }
    }

    @Test fun signalsParseWithFullSpecFields() = runTest {
        json(
            """[{"id":"6f1c","root":"NQ","contract_symbol":"NQH7","direction":"LONG","timeframe":"15m","entry_price":"21000.000000",
            "entry_zone_low":null,"entry_zone_high":null,"stop_loss":"20950.000000","take_profit_1":"21050.000000",
            "take_profit_2":"21100.000000","take_profit_3":null,"risk_reward":"1.0000","quality_score":"72.000","probability":null,
            "probability_calibrated":false,"created_at":"2026-12-10T18:00:00Z","expires_at":"2026-12-10T19:00:00Z",
            "supporting_strategies":[],"contradicting_strategies":[],"market_regime":"trend","volatility":{},"macro_context":{},
            "news_context":{},"explanation":"test","invalidation":[],"status":"NEW","data_quality":"simulated","is_simulated":true,
            "supersedes_id":null}]""",
        )
        val s = api.signals().single()
        assertTrue(s.isSimulated)
        assertEquals("simulated", s.dataQuality)
        assertNull(s.probability)
    }

    @Test fun webSocketUrlFollowsScheme() {
        assertTrue(api.webSocketUrl().startsWith("ws://"))
        assertTrue(api.webSocketUrl().endsWith("/api/v1/ws"))
        val https = AtlasApi(okhttp3.HttpUrl.Builder().scheme("https").host("atlas.example.com").build(), { null })
        assertEquals("wss://atlas.example.com/api/v1/ws", https.webSocketUrl())
    }

    @Test fun nonJsonSuccessBodyBecomesApiExceptionNotACrash() = runTest {
        // e.g. a captive portal or misconfigured proxy answering 200 with HTML
        server.enqueue(MockResponse().setResponseCode(200).setBody("<html>login to wifi</html>"))
        try {
            api.systemStatus()
            fail("expected ApiException")
        } catch (e: ApiException) {
            assertEquals("bad_response", e.code)
        }
    }
}
