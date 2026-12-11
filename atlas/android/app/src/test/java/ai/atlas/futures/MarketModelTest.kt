package ai.atlas.futures

import ai.atlas.futures.data.AtlasJson
import ai.atlas.futures.data.DataKindLabel
import ai.atlas.futures.data.FeedLabel
import ai.atlas.futures.data.HealthLabel
import ai.atlas.futures.data.MarketStatusDto
import ai.atlas.futures.data.Severity
import ai.atlas.futures.data.SystemStatusDto
import ai.atlas.futures.data.dataKindLabel
import ai.atlas.futures.data.decodeFeedEvent
import ai.atlas.futures.data.displayContract
import ai.atlas.futures.data.feedLabel
import ai.atlas.futures.data.healthLabel
import ai.atlas.futures.data.overallSeverity
import ai.atlas.futures.data.severity
import ai.atlas.futures.data.showsDataKind
import ai.atlas.futures.data.shownKind
import ai.atlas.futures.data.dataAgeMinutes
import ai.atlas.futures.data.withFeed
import ai.atlas.futures.data.withPrice
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** JSON below is copied from real backend responses (GET /market/status, WebSocket "feed"). */
class MarketModelTest {
    private val simulatedEs = """
        {"root":"ES","front_contract":"ESZ6","front_contract_executable":true,
         "session":{"session":"rth","is_open":true,"trading_date":"2026-12-08","reason":"regular trading hours","source":"computed"},
         "provider":"simulator","data_kind":"simulated","connection":"connected","contract_symbol":"ESZ6",
         "last_event_at":"2026-12-08T15:00:01.013307+00:00","last_trade_price":"5997.00",
         "last_trade_at":"2026-12-08T15:00:01.011307+00:00","bid":"6000.00","ask":"6000.25",
         "quote_at":"2026-12-08T15:00:00.999957+00:00","latency_p50_ms":2.0,"latency_p95_ms":2.0,"latency_samples":365,
         "counts":{"accepted":365,"rejected":0,"duplicates":0,"gaps":0,"missing_events":0,"out_of_order":0,"delayed":0},
         "last_issue":null,"error":null,"connected_since":"2026-12-08T15:00:00.000317+00:00","reconnects":0,
         "last_unrecovered_gap_at":null,"health":"ok","freshness_s":-0.001,"usable_for_signals":false,
         "reasons":["data is simulated, not live"]}
    """.trimIndent()

    private val notConfiguredNq = """
        {"root":"NQ","front_contract":"NQH7","front_contract_executable":true,
         "session":{"session":"closed","is_open":false,"trading_date":"2026-12-11","reason":"daily maintenance","source":"computed"},
         "provider":null,"data_kind":null,"health":"not_configured","connection":null,"freshness_s":null,
         "usable_for_signals":false,"reasons":["no market data provider configured"]}
    """.trimIndent()

    private fun market(vararg feeds: String) = AtlasJson.decodeFromString(
        MarketStatusDto.serializer(),
        """{"time":"2026-12-08T15:00:01Z","state":"simulated",
            "provider":{"name":"simulated","status":"available","data_kind":"simulated","verified":true},
            "instruments":[${feeds.joinToString(",")}]}""",
    )

    @Test fun decodesRealBackendViews() {
        val m = market(simulatedEs, notConfiguredNq)
        val es = m.instruments[0]
        assertEquals("5997.00", es.lastTradePrice)
        assertEquals(365L, es.counts!!.accepted)
        assertEquals(DataKindLabel.SIMULATED, dataKindLabel(es.dataKind))
        val nq = m.instruments[1]
        assertNull(nq.dataKind)
        assertEquals(HealthLabel.NOT_CONFIGURED, healthLabel(nq.health))
        assertEquals("NQH7", nq.displayContract())
    }

    @Test fun simulatedDataIsNeverShownAsHealthy() {
        val es = market(simulatedEs).instruments[0]
        assertEquals(HealthLabel.OK, healthLabel(es.health)) // the simulator itself runs fine...
        assertEquals(Severity.WARNING, es.overallSeverity()) // ...but its data is not live
        assertFalse(es.usableForSignals)
        val live = es.copy(dataKind = "live", usableForSignals = true)
        assertEquals(Severity.OK, live.overallSeverity())
        assertEquals(Severity.ERROR, live.copy(health = "not_running").overallSeverity())
        assertEquals(Severity.WARNING, live.copy(health = "stale").overallSeverity())
        assertEquals(Severity.WARNING, es.copy(dataKind = "historical").overallSeverity())
        assertEquals(Severity.WARNING, es.copy(dataKind = "delayed").overallSeverity())
        assertEquals(Severity.NEUTRAL, market(notConfiguredNq).instruments[0].overallSeverity())
        assertEquals(Severity.OK, DataKindLabel.LIVE.severity())
        assertEquals(Severity.ERROR, healthLabel("something new").severity())
    }

    @Test fun deadLiveFeedNeverShowsLiveBadge() {
        val es = market(simulatedEs).instruments[0].copy(dataKind = "live")
        assertTrue(es.showsDataKind())
        for (h in listOf("error", "disconnected", "not_running")) {
            val dead = es.copy(health = h, connection = "error")
            assertFalse(h, dead.showsDataKind())
            assertEquals(Severity.ERROR, dead.overallSeverity())
        }
    }

    @Test fun feedEventFromWebSocketReplacesInstrument() {
        val m = market(simulatedEs, notConfiguredNq)
        val ws = AtlasJson.parseToJsonElement(
            simulatedEs.replaceFirst("{", "{\"type\":\"feed\",").replace("\"health\":\"ok\"", "\"health\":\"stale\""),
        ).jsonObject
        val ev = decodeFeedEvent(ws)!!
        val updated = m.withFeed(ev)
        assertEquals("stale", updated.instruments[0].health)
        assertEquals(2, updated.instruments.size)
        assertNull(decodeFeedEvent(AtlasJson.parseToJsonElement("""{"type":"feed","root":"ES"}""").jsonObject))
    }

    @Test fun priceEventOnlyAppliesToTheDisplayedContract() {
        val m = market(simulatedEs)
        val ok = m.withPrice("ES", "ESZ6", "simulated", "6001.25", "6001.00", "6001.25", "t")
        assertEquals("6001.25", ok.instruments[0].lastTradePrice)
        // a print of the next contract must not appear as the front contract's price
        val other = m.withPrice("ES", "ESH7", "simulated", "6050.00", null, null, "t")
        assertEquals("5997.00", other.instruments[0].lastTradePrice)
        // nor may data of a different kind overwrite it
        val kind = m.withPrice("ES", "ESZ6", "live", "1.00", null, null, "t")
        assertEquals("5997.00", kind.instruments[0].lastTradePrice)
    }

    @Test fun systemStatusAcceptsPhase2Fields() {
        val s = AtlasJson.decodeFromString(
            SystemStatusDto.serializer(),
            """{"time":"t","market_data":{"state":"historical","provider":"file","instruments":{"ES":"replay_finished"}},
                "broker":{"state":"not_configured","adapter":"none"},"trading_mode":"SIGNAL_ONLY",
                "emergency_stop":false,"execution_available":false}""",
        )
        assertEquals(FeedLabel.HISTORICAL, feedLabel(s.marketData.state))
        assertEquals(Severity.WARNING, FeedLabel.HISTORICAL.severity())
        assertEquals(Severity.WARNING, feedLabel("stale").severity())
        assertEquals("replay_finished", s.marketData.instruments["ES"])
    }

    /** Backend response captured from a real run (ibkr configured but no gateway, Massive free plan
     *  connected): the app must show Massive's HISTORICAL data as a fallback, never as live. */
    @Test fun realTwoSourceFallbackIsShownAsHistorical() {
        val m = AtlasJson.decodeFromString(MarketStatusDto.serializer(), REAL_FALLBACK)
        val es = m.instruments.single()
        assertEquals("massive", es.activeSource)
        assertTrue(es.fallback)
        assertEquals(DataKindLabel.HISTORICAL, dataKindLabel(es.shownKind()))
        assertEquals(Severity.WARNING, es.overallSeverity())
        assertFalse(es.usableForSignals)
        assertEquals(listOf("ibkr", "massive"), es.sources.map { it.provider })
        assertTrue(es.sources.single { it.provider == "massive" }.active)
        assertEquals("7103.25", es.lastBarClose)
        assertTrue((es.dataAgeMinutes() ?: 0) >= 480)
        // a price from the inactive source (or of another kind) never replaces the shown one
        val other = m.withPrice("ES", "ESH7", "historical", null, "1.0", "1.25", "t", provider = "ibkr")
        assertNull(other.instruments[0].bid)
        val same = m.withPrice("ES", "ESH7", "historical", null, null, null, "t", provider = "massive", barClose = "7104.00")
        assertEquals("7104.00", same.instruments[0].lastBarClose)
    }

    @Test fun liveSourceRunningLateIsShownAsDelayed() {
        val late = AtlasJson.decodeFromString(MarketStatusDto.serializer(), REAL_FALLBACK).instruments.single()
            .copy(dataKind = "live", effectiveKind = "delayed", health = "lagging", fallback = false)
        assertEquals(DataKindLabel.DELAYED, dataKindLabel(late.shownKind()))
        assertEquals(Severity.WARNING, late.overallSeverity())
    }
}

private const val REAL_FALLBACK = """{"time":"2026-12-11T06:10:12.819131+00:00","state":"historical","provider":{"name":"ibkr+massive","names":["ibkr","massive"],"status":"implemented_unverified","data_kind":"reported by IBKR per request: live if subscribed, otherwise delayed (CME: 10 min)","verified":false,"cost":"delayed free; live CME needs a funded account + subscription (non-pro ~${'$'}1.55-${'$'}15/month)","note":"needs TWS / IB Gateway running and logged in on the user's machine","sources":[{"name":"ibkr","status":"implemented_unverified","data_kind":"reported by IBKR per request: live if subscribed, otherwise delayed (CME: 10 min)","verified":false,"cost":"delayed free; live CME needs a funded account + subscription (non-pro ~${'$'}1.55-${'$'}15/month)","note":"needs TWS / IB Gateway running and logged in on the user's machine"},{"name":"massive","status":"implemented_unverified","data_kind":"per plan: basic=historical (8 h old), starter/developer=delayed (10 min), advanced=live","verified":false,"cost":"Futures Basic ${'$'}0 (historical only); delayed from ${'$'}29/month; real time ${'$'}199/month","note":"REST poller and WebSocket client written against massive.com docs"}]},"instruments":[{"root":"ES","front_contract":"ESH7","front_contract_executable":true,"session":{"session":"eth","is_open":true,"trading_date":"2026-12-11","reason":"electronic trading hours","source":"computed"},"provider":"massive","data_kind":"historical","connection":"connected","contract_symbol":"ESH7","last_event_at":"2026-12-11T06:08:59.170160+00:00","last_trade_price":null,"last_trade_at":null,"bid":null,"ask":null,"quote_at":null,"latency_p50_ms":32909170.2,"latency_p95_ms":36119170.2,"latency_samples":120,"counts":{"accepted":120,"rejected":0,"duplicates":0,"gaps":0,"missing_events":0,"out_of_order":0,"delayed":0},"last_issue":null,"error":null,"connected_since":"2026-12-11T06:08:58.538613+00:00","reconnects":0,"last_unrecovered_gap_at":null,"expected_delay_s":null,"last_bar_close":"7103.25","last_bar_at":"2026-12-10T22:00:00+00:00","last_bar_timeframe":"1m","health":"ok","freshness_s":12.769,"data_age_s":29412.8,"usable_for_signals":false,"reasons":["data is historical, not live","showing historical data from massive: more live source(s) unavailable: ibkr (delayed: disconnected)"],"active_source":"massive","effective_kind":"historical","fallback":true,"sources":[{"provider":"ibkr","data_kind":"delayed","health":"disconnected","connection":"disconnected","freshness_s":null,"data_age_s":null,"latency_p50_ms":null,"expected_delay_s":600.0,"contract_symbol":null,"error":"IBKR: no TWS/IB Gateway answering at 127.0.0.1:4002 (ConnectionRefusedError). Start TWS or IB Gateway, log in, and enable API connections.","active":false},{"provider":"massive","data_kind":"historical","health":"ok","connection":"connected","freshness_s":12.769,"data_age_s":29412.8,"latency_p50_ms":32909170.2,"expected_delay_s":null,"contract_symbol":"ESH7","error":null,"active":true}]}]}"""
