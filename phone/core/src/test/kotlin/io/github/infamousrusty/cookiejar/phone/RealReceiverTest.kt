package io.github.infamousrusty.cookiejar.phone

import java.io.File
import org.json.JSONObject
import org.junit.jupiter.api.condition.EnabledIfSystemProperty
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** Against a receiver that runs: `tools/test_with_receiver.py` starts one and sets the properties. */
@EnabledIfSystemProperty(named = "receiver.address", matches = ".+")
class RealReceiverTest {
    private val address = assertNotNull(Address.of(System.getProperty("receiver.address")))
    private val token = System.getProperty("receiver.token")
    private val authority = assertNotNull(HttpsReceiver.authority(File(System.getProperty("receiver.ca")).readBytes()))
    private val receiver = HttpsReceiver(address, token, authority)

    private val findings = JSONObject(File(System.getProperty("contract")).readText())
        .getJSONArray("cases").map { it as JSONObject }.filterNot { it.isNull("sent") }
        .map { it.getJSONObject("sent").toString() }

    @Test
    fun `the phone is welcome, its findings arrive, and once`() {
        assertTrue(receiver.ask().readsFindings)
        val body = Uploader.file(findings)
        assertEquals(Outcome.Done(findings.size), Uploader(Memory(findings), receiver).run(0))
        val again = receiver.send(body, Uploader.digest(body))
        assertTrue(again.isStored(Uploader.digest(body)))
        assertEquals("duplicate", JSONObject(again.body).getString("status"))
    }

    @Test
    fun `a finding that is none is refused, and the rest goes on`() {
        val memory = Memory(List(Uploader.MOST_FINDINGS) { """{"event":"device"}""" } + findings.first())
        assertEquals(Outcome.Done(1, "invalid_phone_finding"), Uploader(memory, receiver).run(0))
    }

    @Test
    fun `another token stops`() {
        val other = HttpsReceiver(address, token.reversed(), authority)
        assertEquals(Outcome.Stopped(0, "unauthorized"), Uploader(Memory(findings), other).run(0))
    }

    @Test
    fun `an end that the phone cannot check never gets the token`() {
        assertFailsWith<NotTrusted> { HttpsReceiver(address, token, null).ask() }
        // The certificate is for "localhost" only.
        val byNumber = assertNotNull(Address.of("https://127.0.0.1:${address.port}"))
        assertFailsWith<NotTrusted> { HttpsReceiver(byNumber, token, authority).ask() }
    }

    @Test
    fun `a receiver with a certificate of its own is known by that alone`() {
        val own = assertNotNull(HttpsReceiver.authority(File(System.getProperty("receiver.own")).readBytes()))
        val byNumber = assertNotNull(Address.of(System.getProperty("receiver.own_address")))
        // It does not know the token, which it could only say once it was trusted.
        assertEquals("unauthorized", HttpsReceiver(byNumber, token, own).ask().code)
        assertFailsWith<NotTrusted> { HttpsReceiver(byNumber, token, authority).ask() }
        assertFailsWith<NotTrusted> { HttpsReceiver(byNumber, token, null).ask() }
        assertFailsWith<NotTrusted> { HttpsReceiver(address, token, own).ask() }
        // One that somebody else signed is not taken: it would be another one soon.
        assertNull(HttpsReceiver.authority(File(System.getProperty("receiver.leaf")).readBytes()))
    }
}
