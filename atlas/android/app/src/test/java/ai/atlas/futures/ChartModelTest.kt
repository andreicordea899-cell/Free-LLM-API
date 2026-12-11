package ai.atlas.futures

import ai.atlas.futures.data.AtlasJson
import ai.atlas.futures.data.BarsDto
import ai.atlas.futures.data.ChartLabels
import ai.atlas.futures.data.SignalDto
import ai.atlas.futures.data.chartKind
import ai.atlas.futures.data.chartPayload
import ai.atlas.futures.data.chartWindow
import ai.atlas.futures.data.ema
import ai.atlas.futures.data.priceDecimals
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.double
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Duration
import java.time.Instant

class ChartModelTest {
    private val labels = ChartLabels(
        kind = mapOf("live" to "LIVE", "delayed" to "ÎNTÂRZIATE", "historical" to "ISTORICE", "simulated" to "SIMULATE"),
        note = { kind, age, usable -> listOfNotNull(age?.let { "${(it / 60).toLong()} min" }, if (!usable) "nu pentru semnale" else null, kind.takeIf { it == "simulated" }).joinToString(" · ").ifEmpty { null } },
        empty = "fără bare",
        entry = "Intrare",
        stop = "SL",
        target = "TP",
    )

    // Shape of a real /api/v1/market/ES/bars response (Massive Basic, 5m aggregated from 1m bars).
    private val realBars = """
        {"root":"ES","series":"contract","contract_symbol":"ESH7","executable":true,"provider":"massive",
         "timeframe":"5m","source_timeframe":"1m","data_kinds":["historical"],"bars":[
          {"ts":"2026-12-10T21:45:00+00:00","trading_date":"2026-12-11","open":"7101.50","high":"7104.00","low":"7100.75","close":"7103.00","volume":5321,"trade_count":0,"has_gaps":false,"complete":true,"data_kind":"historical","source_contract":null},
          {"ts":"2026-12-10T21:50:00+00:00","trading_date":"2026-12-11","open":"7103.00","high":"7103.75","low":"7101.25","close":"7102.25","volume":4410,"trade_count":0,"has_gaps":true,"complete":true,"data_kind":"historical","source_contract":null},
          {"ts":"2026-12-10T21:55:00+00:00","trading_date":"2026-12-11","open":"7102.25","high":"7104.50","low":"7102.00","close":"7103.25","volume":6120,"trade_count":0,"has_gaps":false,"complete":true,"data_kind":"historical","source_contract":null}
        ]}
    """.trimIndent()

    private fun bars() = AtlasJson.decodeFromString(BarsDto.serializer(), realBars)

    private fun signal(direction: String, created: String, status: String = "ACTIVE", contract: String = "ESH7") = SignalDto(
        id = "s1", root = "ES", contractSymbol = contract, direction = direction, timeframe = "5m",
        entryPrice = "7102.00", stopLoss = "7095.00", takeProfit1 = "7110.00", takeProfit2 = "7120.00",
        riskReward = "1.1", qualityScore = "70", probabilityCalibrated = false, createdAt = created,
        expiresAt = "2026-12-10T23:00:00+00:00", marketRegime = "trend", explanation = "", status = status,
        dataQuality = "historical", isSimulated = false,
    )

    private fun payload(signals: List<SignalDto> = emptyList(), kind: String = "historical", usable: Boolean = false): JsonObject =
        chartPayload(bars(), kind, usable, 29_400.0, "0.25", signals, labels, "ro-RO")

    @Test
    fun `bars become chart candles in epoch seconds with tick precision`() {
        val p = payload()
        val list = p["bars"]!!.jsonArray
        assertEquals(3, list.size)
        val first = list[0].jsonObject
        assertEquals(Instant.parse("2026-12-10T21:45:00Z").epochSecond, first["time"]!!.jsonPrimitive.long)
        assertEquals(7101.5, first["open"]!!.jsonPrimitive.double, 0.0)
        assertEquals(5321L, first["volume"]!!.jsonPrimitive.long)
        assertTrue(list[1].jsonObject["gap"]!!.jsonPrimitive.boolean) // gaps stay visible, never filled
        assertEquals(2, p["precision"]!!.jsonPrimitive.int)
        assertEquals(0.25, p["minMove"]!!.jsonPrimitive.double, 0.0)
        assertEquals(300L, p["tfSeconds"]!!.jsonPrimitive.long)
        assertEquals("ESH7", p["contract"]!!.jsonPrimitive.content)
        assertEquals("massive", p["provider"]!!.jsonPrimitive.content)
    }

    @Test
    fun `badge names the assigned kind and says historical data is not for signals`() {
        val p = payload()
        assertEquals("historical", p["kind"]!!.jsonPrimitive.content)
        assertEquals("ISTORICE", p["kindLabel"]!!.jsonPrimitive.content)
        assertTrue(p["note"]!!.jsonPrimitive.content.contains("nu pentru semnale"))
        assertTrue(p["note"]!!.jsonPrimitive.content.contains("490 min"))
    }

    @Test
    fun `chart kind is never better than the bars or the feed`() {
        assertEquals("historical", chartKind(listOf("historical"), "live"))
        assertEquals("delayed", chartKind(listOf("live"), "delayed")) // lagging live source
        assertEquals("simulated", chartKind(listOf("live", "simulated"), "live"))
        assertEquals("live", chartKind(listOf("live"), "live"))
        assertEquals("unknown", chartKind(emptyList(), null))
        assertEquals("unknown", chartKind(listOf("live"), "something-else"))
    }

    @Test
    fun `price decimals follow the tick grid`() {
        assertEquals(2, priceDecimals("0.25"))
        assertEquals(1, priceDecimals("0.10"))
        assertEquals(0, priceDecimals("1"))
        assertEquals(2, priceDecimals(null))
    }

    @Test
    fun `ema is seeded with the simple average and has no value before the period`() {
        val e = ema(listOf(1.0, 2.0, 3.0, 4.0), 3)
        assertNull(e[0]); assertNull(e[1])
        assertEquals(2.0, e[2]!!, 1e-12)
        assertEquals(4.0 * 0.5 + 2.0 * 0.5, e[3]!!, 1e-12)
        assertTrue(ema(listOf(1.0), 3).all { it == null })
    }

    @Test
    fun `window reaches back past the data age so old bars are not cut off`() {
        val now = Instant.parse("2026-12-11T06:10:00Z")
        val plain = chartWindow("5m", now)
        assertEquals(now, plain.end)
        assertEquals(Duration.ofSeconds(300L * 300 * 4), Duration.between(plain.start, now))
        val old = chartWindow("5m", now, dataAgeS = 29_400.0)
        assertEquals(Duration.ofSeconds(300L * 300 * 4 + 29_400), Duration.between(old.start, now))
        // The backend accepts at most 120 days per request.
        val daily = chartWindow("1d", now, dataAgeS = 1e9)
        assertTrue(Duration.between(daily.start, now) <= Duration.ofDays(120))
        assertTrue(daily.limit in 1..119)
    }

    @Test
    fun `signal levels and marker sit on the bar that contains the signal`() {
        val p = payload(listOf(signal("LONG", "2026-12-10T21:52:30+00:00")))
        val markers = p["markers"]!!.jsonArray
        assertEquals(1, markers.size)
        assertEquals(Instant.parse("2026-12-10T21:50:00Z").epochSecond, markers[0].jsonObject["time"]!!.jsonPrimitive.long)
        assertEquals("belowBar", markers[0].jsonObject["position"]!!.jsonPrimitive.content)
        val titles = p["levels"]!!.jsonArray.map { it.jsonObject["title"]!!.jsonPrimitive.content }
        assertEquals(listOf("Intrare", "SL", "TP1", "TP2"), titles)
    }

    @Test
    fun `signals outside the bars, closed or on another contract are not drawn as live levels`() {
        val outside = payload(listOf(signal("SHORT", "2026-12-10T20:00:00+00:00")))
        assertEquals(0, outside["markers"]!!.jsonArray.size)
        val closed = payload(listOf(signal("SHORT", "2026-12-10T21:56:00+00:00", status = "CLOSED")))
        assertEquals(0, closed["levels"]!!.jsonArray.size)
        assertEquals(1, closed["markers"]!!.jsonArray.size) // history stays visible as a marker
        val other = payload(listOf(signal("LONG", "2026-12-10T21:52:00+00:00", contract = "ESM7")))
        assertEquals(0, other["markers"]!!.jsonArray.size)
        assertEquals(0, other["levels"]!!.jsonArray.size)
    }

    @Test
    fun `overlays appear only when there are enough bars`() {
        assertEquals(0, payload()["overlays"]!!.jsonArray.size) // 3 bars < EMA 20
    }
}
