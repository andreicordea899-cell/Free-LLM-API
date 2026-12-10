package ai.atlas.futures.data

import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

sealed interface ServerUrlCheck {
    data class Ok(val normalized: String) : ServerUrlCheck
    data class Invalid(val reason: Reason) : ServerUrlCheck
    enum class Reason { EMPTY, MALFORMED, CLEARTEXT_NOT_ALLOWED, HAS_CREDENTIALS }
}

/**
 * Release builds accept only HTTPS. Debug builds additionally allow plain HTTP to local
 * development hosts (emulator 10.0.2.2, localhost, private LAN ranges).
 */
fun checkServerUrl(raw: String, allowLocalCleartext: Boolean): ServerUrlCheck {
    val s = raw.trim().trimEnd('/')
    if (s.isEmpty()) return ServerUrlCheck.Invalid(ServerUrlCheck.Reason.EMPTY)
    val url = s.toHttpUrlOrNull() ?: return ServerUrlCheck.Invalid(ServerUrlCheck.Reason.MALFORMED)
    if (url.username.isNotEmpty() || url.password.isNotEmpty()) {
        return ServerUrlCheck.Invalid(ServerUrlCheck.Reason.HAS_CREDENTIALS)
    }
    if (url.scheme == "http" && !(allowLocalCleartext && isLocalHost(url.host))) {
        return ServerUrlCheck.Invalid(ServerUrlCheck.Reason.CLEARTEXT_NOT_ALLOWED)
    }
    return ServerUrlCheck.Ok(url.toString().trimEnd('/'))
}

internal fun isLocalHost(host: String): Boolean {
    if (host == "localhost" || host == "10.0.2.2" || host == "127.0.0.1") return true
    val p = host.split('.').mapNotNull { it.toIntOrNull() }
    if (p.size != 4) return false
    return p[0] == 10 || (p[0] == 192 && p[1] == 168) || (p[0] == 172 && p[1] in 16..31)
}
