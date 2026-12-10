package ai.atlas.futures

import ai.atlas.futures.data.BrokerDto
import ai.atlas.futures.data.BrokerLabel
import ai.atlas.futures.data.FeedDto
import ai.atlas.futures.data.FeedLabel
import ai.atlas.futures.data.Severity
import ai.atlas.futures.data.SystemStatusDto
import ai.atlas.futures.data.brokerLabel
import ai.atlas.futures.data.canOfferExecution
import ai.atlas.futures.data.feedLabel
import ai.atlas.futures.data.severity
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class StatusModelTest {
    private fun status(mode: String = "SIGNAL_ONLY", broker: String = "not_configured", estop: Boolean = false, avail: Boolean = false) =
        SystemStatusDto("t", FeedDto("not_configured", "none"), BrokerDto(broker, "none"), mode, estop, avail)

    @Test fun onlyLiveFeedIsGreen() {
        assertEquals(Severity.OK, feedLabel("live").severity())
        assertEquals(Severity.WARNING, feedLabel("delayed").severity())
        assertEquals(Severity.WARNING, feedLabel("simulated").severity())
        assertEquals(Severity.ERROR, feedLabel("disconnected").severity())
        assertEquals(FeedLabel.UNKNOWN, feedLabel("weird"))
        assertEquals(Severity.ERROR, FeedLabel.UNKNOWN.severity())
        assertEquals(BrokerLabel.NOT_CONFIGURED, brokerLabel("not_configured"))
    }

    @Test fun executionNeverOfferedUnlessBackendAgreesAndAllConditionsHold() {
        assertFalse(canOfferExecution(status()))
        assertFalse(canOfferExecution(status(mode = "CONFIRM_AND_EXECUTE", broker = "connected", avail = false)))
        assertFalse(canOfferExecution(status(mode = "CONFIRM_AND_EXECUTE", broker = "connected", estop = true, avail = true)))
        assertFalse(canOfferExecution(status(mode = "SIGNAL_ONLY", broker = "connected", avail = true)))
        assertTrue(canOfferExecution(status(mode = "CONFIRM_AND_EXECUTE", broker = "connected", avail = true)))
    }
}
