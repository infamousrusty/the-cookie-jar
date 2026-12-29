package io.github.infamousrusty.cookiejar.phone

import java.io.ByteArrayInputStream
import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URI
import java.net.URISyntaxException
import java.security.KeyStore
import java.security.cert.CertificateException
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLException
import javax.net.ssl.TrustManagerFactory

/** Where the findings go. Only HTTPS, and only to the one path that a receiver has. */
class Address private constructor(val host: String, val port: Int) {
    val url: URI = URI("https", null, host, port, PATH, null, null)

    override fun toString(): String = "https://$host:$port"

    companion object {
        const val PATH = "/api/biscuit_wardrive/v1/ingest"
        const val PORT = 8443

        /** What somebody typed, as an address, or null. The path may be there or not. */
        fun of(typed: String): Address? {
            val text = typed.trim().let { if ("://" in it) it else "https://$it" }
            val uri = try {
                URI(text)
            } catch (_: URISyntaxException) {
                return null
            }
            val isOne = uri.scheme.equals("https", ignoreCase = true) && !uri.host.isNullOrEmpty() &&
                uri.rawUserInfo == null && uri.rawQuery == null && uri.rawFragment == null &&
                uri.rawPath.orEmpty().trimEnd('/') in setOf("", PATH) &&
                (uri.port == -1 || uri.port in 1..65535)
            return if (isOne) Address(uri.host, if (uri.port == -1) PORT else uri.port) else null
        }
    }
}

/** A receiver's word: how it answered, and what it said. */
class Answer(val status: Int, val retryAfterSeconds: Long?, val body: String) {
    private fun said(name: String, form: String) =
        Regex("\"$name\"\\s*:\\s*\"($form)\"").find(body)?.groupValues?.get(1)

    /** Whether it says that it has these very bytes. */
    fun isStored(digest: String): Boolean =
        status == HttpURLConnection.HTTP_OK && said("status", "accepted|duplicate") != null &&
            said("sha256", "[0-9a-f]{64}") == digest

    val isWelcome: Boolean
        get() = status == HttpURLConnection.HTTP_OK && said("status", "ok") != null

    /** An older receiver would say that it has the findings, and keep nothing of them. */
    val readsFindings: Boolean
        get() = isWelcome && Regex(""""phone_versions"\s*:\s*\[(\d+\s*,\s*)*1\s*[,\]]""").containsMatchIn(body)

    /** The code of a refusal. It is the receiver's, so it is shown and nothing is made of it. */
    val code: String get() = said("error", "[A-Za-z0-9_]{1,80}") ?: "http_$status"
}

/** That the other end is not the one that it should be, or cannot show it. */
class NotTrusted(cause: Throwable) : IOException(cause)

interface Receiver {
    /** Asks whether this phone may send, which counts as no upload. */
    fun ask(): Answer

    fun send(body: ByteArray, key: String): Answer
}

/** A receiver over HTTPS. Its token goes to that address only: no redirect is followed. */
class HttpsReceiver(
    private val address: Address,
    private val token: String,
    private val authority: X509Certificate?,
) : Receiver {
    private val sockets = authority?.let(::trustingOnly)?.socketFactory

    override fun ask(): Answer = exchange("GET") {}

    override fun send(body: ByteArray, key: String): Answer = exchange("POST") {
        doOutput = true
        setRequestProperty("Content-Type", "application/json")
        setRequestProperty("Idempotency-Key", key)
        outputStream.use { it.write(body) }
    }

    private fun exchange(method: String, request: HttpsURLConnection.() -> Unit): Answer {
        val connection = address.url.toURL().openConnection() as HttpsURLConnection
        try {
            sockets?.let { connection.sslSocketFactory = it }
            if (authority != null && authority.basicConstraints < 0) {
                // The receiver's own certificate says more than any name in it could.
                connection.hostnameVerifier = HostnameVerifier { _, session ->
                    session.peerCertificates.firstOrNull() == authority
                }
            }
            connection.requestMethod = method
            connection.instanceFollowRedirects = false
            connection.useCaches = false
            connection.connectTimeout = CONNECT_MS
            connection.readTimeout = READ_MS
            connection.setRequestProperty("Authorization", "Bearer $token")
            connection.setRequestProperty("Accept", "application/json")
            connection.setRequestProperty("Accept-Encoding", "identity")
            connection.setRequestProperty("User-Agent", "cookie-jar-phone")
            try {
                connection.request()
            } catch (failure: SSLException) {
                throw failure
            } catch (_: IOException) {
                // A receiver that refuses early closes its end. Its answer may still be there.
            }
            val status = connection.responseCode
            if (status < 0) throw IOException("no answer that can be read")
            val stream = if (status < HttpURLConnection.HTTP_BAD_REQUEST) {
                connection.inputStream
            } else {
                connection.errorStream
            }
            val body = stream?.use { it.readUpTo(MOST_BYTES) } ?: ByteArray(0)
            val wait = connection.getHeaderField("Retry-After")?.trim()?.toLongOrNull()?.takeIf { it >= 0 }
            return Answer(status, wait, String(body, Charsets.UTF_8))
        } catch (failure: SSLException) {
            throw if (isAboutTrust(failure)) NotTrusted(failure) else failure
        } finally {
            connection.disconnect()
        }
    }

    private fun isAboutTrust(failure: Throwable): Boolean =
        failure is javax.net.ssl.SSLPeerUnverifiedException ||
            generateSequence(failure) { it.cause }.any { it is CertificateException }

    companion object {
        private const val CONNECT_MS = 20_000
        private const val READ_MS = 150_000 // the receiver waits 120 seconds for a body
        private const val MOST_BYTES = 16 * 1024

        // As the receiver makes and takes them.
        private val TOKEN = Regex("[A-Za-z0-9._~+/-]{32,512}=*")

        fun isToken(text: String): Boolean = TOKEN.matches(text)

        /**
         * The one certificate in a PEM file, if it is valid now and is an authority's, or one that a
         * receiver made for itself. Any other is replaced sooner or later, and then nothing is sent.
         */
        fun authority(pem: ByteArray): X509Certificate? = try {
            val all = CertificateFactory.getInstance("X.509").generateCertificates(ByteArrayInputStream(pem))
            (all.singleOrNull() as? X509Certificate)
                ?.takeIf { it.basicConstraints >= 0 || it.subjectX500Principal == it.issuerX500Principal }
                ?.also { it.checkValidity() }
        } catch (_: CertificateException) {
            null
        }

        /** Trusts this certificate and what it signed, and nothing that the phone trusts otherwise. */
        private fun trustingOnly(authority: X509Certificate): SSLContext {
            val store = KeyStore.getInstance(KeyStore.getDefaultType()).apply {
                load(null, null)
                setCertificateEntry("receiver", authority)
            }
            val trust = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm()).apply { init(store) }
            return SSLContext.getInstance("TLS").apply { init(null, trust.trustManagers, null) }
        }
    }
}

/** As much of it as there is, and no more than this. Android has its own only since version 13. */
fun InputStream.readUpTo(most: Int): ByteArray {
    val room = ByteArray(most)
    var filled = 0
    while (filled < most) {
        val more = read(room, filled, most - filled)
        if (more < 0) break
        filled += more
    }
    return room.copyOf(filled)
}
