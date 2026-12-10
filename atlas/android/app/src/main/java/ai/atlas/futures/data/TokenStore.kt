package ai.atlas.futures.data

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.GeneralSecurityException
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

class SecureStorageException(cause: Throwable) : Exception("secure storage unavailable", cause)

/**
 * Stores session tokens encrypted with an AES-256-GCM key that lives in the Android Keystore
 * (non-exportable). Passwords are never stored; broker credentials never reach the app.
 */
class TokenStore(context: Context) {
    private val prefs = context.getSharedPreferences("atlas_session", Context.MODE_PRIVATE)
    private val alias = "atlas_session_key"

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getEntry(alias, null) as? KeyStore.SecretKeyEntry)?.let { return it.secretKey }
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        gen.init(
            KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return gen.generateKey()
    }

    private fun encryptOnce(plain: String): String {
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.ENCRYPT_MODE, key())
        val out = c.iv + c.doFinal(plain.toByteArray(Charsets.UTF_8))
        return Base64.encodeToString(out, Base64.NO_WRAP)
    }

    /** A Keystore key can become unusable (OS upgrade, restored backup). Recreate it once, then give up
     *  with [SecureStorageException] rather than crashing or falling back to plaintext. */
    private fun encrypt(plain: String): String = try {
        encryptOnce(plain)
    } catch (e: GeneralSecurityException) {
        runCatching { KeyStore.getInstance("AndroidKeyStore").apply { load(null) }.deleteEntry(alias) }
        prefs.edit().remove("access").remove("refresh").apply()
        try {
            encryptOnce(plain)
        } catch (e2: GeneralSecurityException) {
            throw SecureStorageException(e2)
        }
    }

    private fun decrypt(enc: String): String? = runCatching {
        val bytes = Base64.decode(enc, Base64.NO_WRAP)
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, bytes, 0, 12))
        String(c.doFinal(bytes, 12, bytes.size - 12), Charsets.UTF_8)
    }.getOrNull()

    var accessToken: String?
        get() = prefs.getString("access", null)?.let(::decrypt)
        set(v) = prefs.edit().apply { if (v == null) remove("access") else putString("access", encrypt(v)) }.apply()

    var refreshToken: String?
        get() = prefs.getString("refresh", null)?.let(::decrypt)
        set(v) = prefs.edit().apply { if (v == null) remove("refresh") else putString("refresh", encrypt(v)) }.apply()

    var serverUrl: String?
        get() = prefs.getString("server", null)
        set(v) = prefs.edit().putString("server", v).apply()

    var email: String?
        get() = prefs.getString("email", null)
        set(v) = prefs.edit().putString("email", v).apply()

    fun clearSession() {
        prefs.edit().remove("access").remove("refresh").apply()
    }
}
