package io.github.infamousrusty.cookiejar.phone

import java.io.IOException
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** A queue in memory that keeps the promise of [Waiting]. */
class Memory(findings: List<String>) : Waiting {
    val left = ArrayDeque(findings)
    var refused = 0
    private var given = 0

    override fun next(most: Int): List<String> {
        if (given == 0) given = minOf(most, left.size)
        return left.take(given)
    }

    override fun wasStored() = drop()

    override fun wasRefused() {
        refused += given
        drop()
    }

    private fun drop() {
        repeat(given) { left.removeFirst() }
        given = 0
    }
}

class UploaderTest {
    private class Scripted(private vararg val answers: (String) -> Answer) : Receiver {
        val keys = mutableListOf<String>()

        var welcome = Answer(200, null, """{"status": "ok", "phone_versions": [1]}""")

        override fun ask() = welcome

        override fun send(body: ByteArray, key: String): Answer {
            assertEquals(Uploader.digest(body), key)
            keys += key
            return answers[minOf(keys.size, answers.size) - 1](key)
        }
    }

    private val stored = { key: String -> Answer(200, null, """{"status": "accepted", "sha256": "$key"}""") }

    private fun says(status: Int, retry: Long? = null, code: String = "x") =
        { _: String -> Answer(status, retry, """{"error": "$code"}""") }

    private fun findings(count: Int) = List(count) { """{"n":$it}""" }

    @Test
    fun `everything that waits is sent and then gone`() {
        val memory = Memory(findings(450))
        val receiver = Scripted(stored)
        assertEquals(Outcome.Done(450), Uploader(memory, receiver).run(0))
        assertEquals(3, receiver.keys.toSet().size)
        assertTrue(memory.left.isEmpty())
    }

    @Test
    fun `a second try has the same key, also when more has come in between`() {
        val memory = Memory(findings(3))
        val receiver = Scripted(says(503, 120), stored)
        val uploader = Uploader(memory, receiver)
        assertEquals(Outcome.Later(0, 120_000, "x"), uploader.run(0))
        memory.left += """{"n":99}"""
        assertEquals(Outcome.Done(4), uploader.run(1))
        assertEquals(receiver.keys[0], receiver.keys[1])
        assertEquals(3, receiver.keys.size)
    }

    @Test
    fun `an answer without the digest of what was sent does not count`() {
        for (body in listOf("", "<html>Sign in</html>", """{"status": "accepted", "sha256": "${"0".repeat(64)}"}""")) {
            val memory = Memory(findings(1))
            assertIs<Outcome.Later>(Uploader(memory, Scripted({ _ -> Answer(200, null, body) })).run(0))
            assertEquals(1, memory.left.size)
        }
    }

    @Test
    fun `a file that will never be taken does not hold up the others`() {
        for (status in listOf(400, 409, 413, 415, 417)) {
            val memory = Memory(findings(201))
            val outcome = Uploader(memory, Scripted(says(status, code = "invalid_phone_finding"), stored)).run(0)
            assertEquals(Outcome.Done(1, "invalid_phone_finding"), outcome)
            assertEquals(200, memory.refused)
        }
    }

    @Test
    fun `a wrong token or address stops, and nothing is lost`() {
        for (status in listOf(301, 307, 401, 403, 404, 405)) {
            val memory = Memory(findings(1))
            assertEquals(Outcome.Stopped(0, "x"), Uploader(memory, Scripted(says(status))).run(0))
            assertEquals(1, memory.left.size)
        }
    }

    @Test
    fun `a receiver that does not say that it reads findings gets none`() {
        for (more in listOf("", """, "phone_versions": []""", """, "phone_versions": [2, 11]""")) {
            val memory = Memory(findings(1))
            val receiver = Scripted(stored).apply { welcome = Answer(200, null, """{"status": "ok"$more}""") }
            assertEquals(Outcome.Stopped(0, "receiver_too_old"), Uploader(memory, receiver).run(0))
            assertEquals(1, memory.left.size)
            assertTrue(receiver.keys.isEmpty())
        }
        assertTrue(Answer(200, null, """{"status": "ok", "phone_versions": [1, 2]}""").readsFindings)
    }

    @Test
    fun `a question that is refused is no refusal of the findings`() {
        for ((status, isStopped) in listOf(401 to true, 429 to false, 400 to false)) {
            val memory = Memory(findings(1))
            val receiver = Scripted(stored).apply { welcome = Answer(status, null, "{}") }
            val outcome = Uploader(memory, receiver).run(0)
            assertEquals(isStopped, outcome is Outcome.Stopped, "$status")
            assertEquals(1, memory.left.size)
            assertEquals(0, memory.refused)
        }
    }

    @Test
    fun `no answer and an end that is not trusted are tried again`() {
        for ((failure, why) in listOf(IOException() to "no_answer", NotTrusted(IOException()) to "not_trusted")) {
            val memory = Memory(findings(1))
            assertEquals(Outcome.Later(0, 60_000, why), Uploader(memory, Scripted({ _ -> throw failure })).run(0))
            assertEquals(1, memory.left.size)
        }
    }

    @Test
    fun `waits grow to an hour, and longer when the receiver asks for it`() {
        assertEquals(listOf(1L, 2L, 4L, 8L, 16L, 32L, 60L, 60L), (0..7).map { Uploader.wait(it, 0, null) / 60_000 })
        assertEquals(60_000, Uploader.wait(5, sent = 1, askedSeconds = 5))
        assertEquals(7_200_000, Uploader.wait(0, 0, 7200))
        assertEquals(86_400_000, Uploader.wait(0, 0, Long.MAX_VALUE))
        assertEquals(60_000, Uploader.wait(-1, 0, -5))
    }

    @Test
    fun `a run ends when its time does, and after ten files`() {
        val memory = Memory(findings(2_500))
        assertEquals(Outcome.Later(0, 60_000, "interrupted"), Uploader(memory, Scripted(stored)).run(0) { false })
        assertEquals(Outcome.Later(2_000, 60_000, "more_waits"), Uploader(memory, Scripted(stored)).run(0))
        assertEquals(500, memory.left.size)
    }

    @Test
    fun `an address is one of a receiver and nothing else`() {
        for (good in listOf(
            "https://ha.example:8443", "ha.example", " https://ha.example/ ",
            "https://ha.example:8443/api/biscuit_wardrive/v1/ingest",
        )) {
            assertEquals("https://ha.example:8443/api/biscuit_wardrive/v1/ingest", Address.of(good)?.url.toString())
        }
        assertEquals("https://[2001:db8::1]:9000", Address.of("[2001:db8::1]:9000").toString())
        for (bad in listOf(
            "", "http://ha.example", "https://me:x@ha.example", "https://ha.example?token=1", "https://ha.example#a",
            "https://ha.example/other", "ftp://ha.example", "https://ha.example:99999", "https://", "a b",
        )) {
            assertNull(Address.of(bad), bad)
        }
    }

    @Test
    fun `a token has the form that the receiver gives it`() {
        assertTrue(HttpsReceiver.isToken("Ab0-_".repeat(8)))
        for (bad in listOf("", "short", "a".repeat(40) + "\r\nX: 1", "a b".repeat(20), "é".repeat(40))) {
            assertFalse(HttpsReceiver.isToken(bad))
        }
        assertNull(HttpsReceiver.authority("nothing".toByteArray()))
    }
}
