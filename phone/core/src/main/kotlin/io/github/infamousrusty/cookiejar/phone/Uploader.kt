package io.github.infamousrusty.cookiejar.phone

import java.io.IOException
import java.security.MessageDigest

/** Findings that wait for the receiver. They are kept until it has them, or for seven days. */
interface Waiting {
    /**
     * The findings of the next upload, oldest first, and empty when there are none. What was
     * given stays the next upload until it is told what became of it, also after a restart: so
     * a second try has the same bytes and the same key.
     */
    fun next(most: Int): List<String>

    fun wasStored()

    /** The receiver will never take it. */
    fun wasRefused()
}

/** What is to be done after a run. */
sealed interface Outcome {
    /** Nothing waits any more. */
    data class Done(val sent: Int, val refusal: String? = null) : Outcome

    /** The rest waits for another try, not before so long. */
    data class Later(val sent: Int, val afterMs: Long, val why: String) : Outcome

    /** Only a person can put this right. */
    data class Stopped(val sent: Int, val why: String) : Outcome
}

/** Sends what waits, a file at a time, and does what the receiver's documentation asks of a node. */
class Uploader(private val waiting: Waiting, private val receiver: Receiver) {
    /** [failures] is how often in a row it went wrong before, and [goesOn] whether there is time. */
    fun run(failures: Int, goesOn: () -> Boolean = { true }): Outcome {
        var sent = 0
        var refusal: String? = null
        repeat(MOST_FILES) { file ->
            if (!goesOn()) return Outcome.Later(sent, FIRST_WAIT_MS, "interrupted")
            val findings = waiting.next(MOST_FINDINGS)
            if (findings.isEmpty()) return Outcome.Done(sent, refusal)
            val body = file(findings)
            val digest = digest(body)
            var isSent = false
            val answer = try {
                val first = if (file == 0) receiver.ask() else null
                if (first != null && first.isWelcome && !first.readsFindings) return Outcome.Stopped(sent, TOO_OLD)
                isSent = first == null || first.isWelcome
                first?.takeUnless { isSent } ?: receiver.send(body, digest)
            } catch (_: NotTrusted) {
                return Outcome.Later(sent, wait(failures, sent, null), "not_trusted")
            } catch (_: IOException) {
                return Outcome.Later(sent, wait(failures, sent, null), "no_answer")
            }
            when {
                answer.isStored(digest) -> {
                    waiting.wasStored()
                    sent += findings.size
                }
                isSent && answer.status in REFUSED -> {
                    waiting.wasRefused()
                    refusal = answer.code
                }
                answer.status in WRONG_PLACE || answer.status in 300..399 ->
                    return Outcome.Stopped(sent, answer.code)
                else -> return Outcome.Later(sent, wait(failures, sent, answer.retryAfterSeconds), answer.code)
            }
        }
        // As many files as this in one go come near what a node may send in an hour.
        return Outcome.Later(sent, FIRST_WAIT_MS, "more_waits")
    }

    companion object {
        const val MOST_FINDINGS = 200
        const val MOST_FILES = 10
        const val TOO_OLD = "receiver_too_old"
        const val FIRST_WAIT_MS = 60_000L
        private const val LONGEST_WAIT_MS = 3_600_000L
        private const val LONGEST_ASKED_MS = 24 * 3_600_000L

        // By the table in docs/receiver-upload.md.
        private val REFUSED = setOf(400, 409, 413, 415, 417)
        private val WRONG_PLACE = setOf(401, 403, 404, 405)

        /** One, two, four minutes and so on up to an hour, or longer if the receiver asks for it. */
        fun wait(failures: Int, sent: Int, askedSeconds: Long?): Long {
            val doublings = if (sent > 0) 0 else failures.coerceIn(0, 6)
            val own = (FIRST_WAIT_MS shl doublings).coerceAtMost(LONGEST_WAIT_MS)
            val asked = (askedSeconds ?: 0).coerceIn(0, LONGEST_ASKED_MS / 1000) * 1000
            return maxOf(own, asked)
        }

        fun file(findings: List<String>): ByteArray =
            """{"format":"cookie-jar-phone","version":1,"detector":"${Finding.DETECTOR}","findings":[${
                findings.joinToString(",")
            }]}""".toByteArray()

        fun digest(body: ByteArray): String =
            MessageDigest.getInstance("SHA-256").digest(body).joinToString("") { "%02x".format(it) }
    }
}
