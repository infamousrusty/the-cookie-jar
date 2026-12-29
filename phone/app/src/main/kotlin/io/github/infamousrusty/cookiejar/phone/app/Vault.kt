package io.github.infamousrusty.cookiejar.phone.app

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.security.KeyStore
import javax.crypto.AEADBadTagException
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Encrypts what is kept on the phone, with a key that never leaves Android's keystore. What was
 * encrypted for one purpose opens for that purpose only.
 */
class Vault(private val key: () -> SecretKey = ::keyOfThisPhone) {
    fun close(text: String, purpose: String): ByteArray {
        val cipher = Cipher.getInstance(FORM)
        cipher.init(Cipher.ENCRYPT_MODE, key())
        cipher.updateAAD(purpose.toByteArray())
        return cipher.iv + cipher.doFinal(text.toByteArray())
    }

    /** The text, or null if this phone's key does not open it. Nothing is lost if there is no key now. */
    fun open(closed: ByteArray, purpose: String): String? {
        if (closed.size <= IV_BYTES) return null
        return try {
            val cipher = Cipher.getInstance(FORM)
            // nosemgrep - this only opens; the keystore makes a new nonce for each
            cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(TAG_BITS, closed, 0, IV_BYTES))
            cipher.updateAAD(purpose.toByteArray())
            String(cipher.doFinal(closed, IV_BYTES, closed.size - IV_BYTES))
        } catch (_: AEADBadTagException) {
            null
        }
    }

    private companion object {
        const val FORM = "AES/GCM/NoPadding"
        const val IV_BYTES = 12
        const val TAG_BITS = 128
    }
}

private const val STORE = "AndroidKeyStore"
private const val ALIAS = "cookie-jar"
private val making = Any()

private fun keyOfThisPhone(): SecretKey = synchronized(making) {
    val store = KeyStore.getInstance(STORE).apply { load(null) }
    (store.getKey(ALIAS, null) as? SecretKey)?.let { return it }
    val form = KeyGenParameterSpec
        .Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
        .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
        .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
        .setKeySize(256)
        .build()
    KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, STORE).apply { init(form) }.generateKey()
}
