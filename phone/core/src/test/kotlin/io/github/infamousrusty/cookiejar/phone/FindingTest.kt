package io.github.infamousrusty.cookiejar.phone

import java.io.File
import org.json.JSONObject
import org.junit.jupiter.api.DynamicTest
import org.junit.jupiter.api.TestFactory
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** The app's half of `tests/fixtures/phone_findings.v1.json`. */
class FindingTest {
    private val contract = JSONObject(File(System.getProperty("contract")).readText())
    private val cases = contract.getJSONArray("cases").map { it as JSONObject }

    /** As Android hands the parts of a message over: each has the type that Flock You gave it. */
    private fun extras(of: JSONObject): Map<String, Any?> = of.keySet().associateWith { name ->
        when (val value = of.get(name)) {
            JSONObject.NULL -> null
            is Number -> when (name) {
                in Finding.LONGS -> value.toLong()
                in Finding.REALS -> value.toDouble()
                else -> value.toInt()
            }
            else -> value
        }
    }

    @TestFactory
    fun `each message becomes what the receiver expects`() = cases.map { case ->
        DynamicTest.dynamicTest(case.getString("name")) {
            val rule = PositionRule(isSent = case.getBoolean("position"))
            val found = Finding.of(case.getString("action"), extras(case.getJSONObject("extras")), rule)
            if (case.isNull("sent")) {
                assertNull(found)
            } else {
                val sent = JSONObject(assertNotNull(found).json)
                assertTrue(case.getJSONObject("sent").similar(sent), "$sent")
            }
        }
    }

    @Test
    fun `the file has the envelope that the receiver knows`() {
        val file = JSONObject(String(Uploader.file(listOf("""{"a":1}""", "{}"))))
        val expected = contract.getJSONObject("file")
        expected.keySet().forEach { assertEquals(expected[it], file[it]) }
        assertEquals(expected.keySet() + "findings", file.keySet())
        assertEquals(2, file.getJSONArray("findings").length())
    }

    private fun device(vararg changes: Pair<String, Any?>) = mapOf(
        "device_type" to "AIRTAG", "protocol" to "BLUETOOTH_LE", "threat_level" to "LOW",
        "timestamp" to 1_798_480_000_000L, "latitude" to 54.5, "longitude" to -31.5,
    ) + changes

    private fun json(rule: PositionRule = PositionRule(), vararg changes: Pair<String, Any?>) =
        JSONObject(assertNotNull(Finding.of(Finding.ACTION_DEVICE, device(*changes), rule)).json)

    @Test
    fun `no position leaves the phone unless somebody says so`() {
        assertFalse(json().has("latitude"))
        assertTrue(json(PositionRule(isSent = true)).has("latitude"))
    }

    @Test
    fun `near home there is no position at all`() {
        val rule = PositionRule(isSent = true, home = Place(54.5, -31.5))
        val degreesOf300Metres = 0.0026979
        assertFalse(json(rule, "latitude" to 54.5 + degreesOf300Metres * 0.99).has("latitude"))
        assertTrue(json(rule, "latitude" to 54.5 + degreesOf300Metres * 1.01).has("latitude"))
        // On the other side of the date line it is as near.
        assertTrue(Place(0.0, 179.9999).metresTo(Place(0.0, -179.9999)) < 30)
    }

    @Test
    fun `a position that is none is not sent`() {
        val rule = PositionRule(isSent = true)
        for (bad in listOf(Double.NaN, Double.POSITIVE_INFINITY, 90.1)) {
            assertFalse(json(rule, "latitude" to bad).has("latitude"))
        }
        assertFalse(json(rule, "longitude" to null).has("latitude"))
        assertEquals("0", json(rule, "latitude" to -0.0001).get("latitude").toString())
    }

    @Test
    fun `a part of another type is left out, and one that is needed makes it no finding`() {
        assertFalse(json(changes = arrayOf("rssi" to "loud", "device_name" to 7, "mac_address" to 1L)).has("rssi"))
        assertNull(Finding.of(Finding.ACTION_DEVICE, device("timestamp" to "now"), PositionRule()))
        assertNull(Finding.of(null, device(), PositionRule()))
    }

    @Test
    fun `a long name is cut between characters`() {
        val name = json(changes = arrayOf("device_name" to "\uD83C\uDF6A".repeat(200))).getString("name")
        assertEquals(128, name.codePointCount(0, name.length))
        assertFalse(json(changes = arrayOf("device_name" to "\uD83C")).has("name"))
        assertEquals("ab\\\"c", json(changes = arrayOf("device_name" to "ab\\\"c")).getString("name"))
    }

    @Test
    fun `an oddity that goes on is one finding in ten minutes, and a device is always one`() {
        var time = 0L
        val repeats = Repeats { time }
        fun odd(kind: String) = assertNotNull(
            Finding.of(
                "com.flockyou.WIFI_ANOMALY",
                mapOf("anomaly_type" to kind, "threat_level" to "LOW", "timestamp" to 1_798_480_000_000L + time),
                PositionRule(),
            ),
        )
        assertFalse(repeats.isOne(odd("A")))
        time = 599_999
        assertTrue(repeats.isOne(odd("A")))
        assertFalse(repeats.isOne(odd("B")))
        time = 600_000
        assertFalse(repeats.isOne(odd("A")))
        time = 0 // the clock was set back
        assertFalse(repeats.isOne(odd("A")))
        val one = assertNotNull(Finding.of(Finding.ACTION_DEVICE, device(), PositionRule()))
        repeat(2) { assertFalse(repeats.isOne(one)) }
    }
}
