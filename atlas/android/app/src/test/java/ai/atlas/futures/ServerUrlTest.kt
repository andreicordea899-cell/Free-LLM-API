package ai.atlas.futures

import ai.atlas.futures.data.ServerUrlCheck
import ai.atlas.futures.data.checkServerUrl
import org.junit.Assert.assertEquals
import org.junit.Test

class ServerUrlTest {
    private fun reason(url: String, local: Boolean) = (checkServerUrl(url, local) as? ServerUrlCheck.Invalid)?.reason

    @Test fun httpsAlwaysAccepted() {
        assertEquals(ServerUrlCheck.Ok("https://atlas.example.com"), checkServerUrl(" https://atlas.example.com/ ", false))
    }

    @Test fun cleartextRejectedInRelease() {
        assertEquals(ServerUrlCheck.Reason.CLEARTEXT_NOT_ALLOWED, reason("http://10.0.2.2:8000", false))
    }

    @Test fun cleartextOnlyToLocalHostsInDebug() {
        assertEquals(ServerUrlCheck.Ok("http://10.0.2.2:8000"), checkServerUrl("http://10.0.2.2:8000", true))
        assertEquals(ServerUrlCheck.Ok("http://192.168.1.20:8000"), checkServerUrl("http://192.168.1.20:8000", true))
        assertEquals(ServerUrlCheck.Reason.CLEARTEXT_NOT_ALLOWED, reason("http://atlas.example.com", true))
        assertEquals(ServerUrlCheck.Reason.CLEARTEXT_NOT_ALLOWED, reason("http://172.32.0.1", true))
    }

    @Test fun malformedAndEmptyAndCredentials() {
        assertEquals(ServerUrlCheck.Reason.EMPTY, reason("   ", true))
        assertEquals(ServerUrlCheck.Reason.MALFORMED, reason("atlas server", true))
        assertEquals(ServerUrlCheck.Reason.HAS_CREDENTIALS, reason("https://user:pw@atlas.example.com", true))
    }
}
