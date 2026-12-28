package io.github.infamousrusty.cookiejar.phone

import java.math.RoundingMode
import kotlin.math.asin
import kotlin.math.cos
import kotlin.math.pow
import kotlin.math.sin
import kotlin.math.sqrt

/** A place on the ground, in degrees. */
data class Place(val latitude: Double, val longitude: Double) {
    val isOne: Boolean
        get() = latitude in -90.0..90.0 && longitude in -180.0..180.0

    /** To three decimals, which is about 110 metres from north to south. */
    fun rounded() = Place(round(latitude), round(longitude))

    fun metresTo(other: Place): Double {
        val north = Math.toRadians(other.latitude - latitude)
        val east = Math.toRadians(other.longitude - longitude)
        val part = sin(north / 2).pow(2) +
            cos(Math.toRadians(latitude)) * cos(Math.toRadians(other.latitude)) * sin(east / 2).pow(2)
        return 2 * EARTH_METRES * asin(sqrt(part.coerceIn(0.0, 1.0)))
    }

    private fun round(degrees: Double): Double {
        val rounded = degrees.toBigDecimal().setScale(DECIMALS, RoundingMode.HALF_UP).toDouble()
        return if (rounded == 0.0) 0.0 else rounded // which leaves out -0.0
    }

    private companion object {
        const val DECIMALS = 3
        const val EARTH_METRES = 6_371_000.0
    }
}

/** What of a position may leave the phone. Nothing does unless somebody says so. */
data class PositionRule(val isSent: Boolean = false, val home: Place? = null) {
    /** The position as it is sent, or null. Near home there is none, not even a rounded one. */
    fun apply(place: Place?): Place? = when {
        !isSent || place == null || !place.isOne -> null
        home != null && place.metresTo(home) <= HOME_METRES -> null
        else -> place.rounded()
    }

    companion object {
        const val HOME_METRES = 300.0
    }
}

/**
 * One finding of Flock You, with the fields that the receiver takes and no others.
 *
 * A message can come from any program on the phone, so each part of it is checked. A part that
 * is not what it should be is left out, and a message without one that is needed is no finding.
 * Free text that Flock You writes about a finding is never read: it can name a place or a person.
 */
class Finding private constructor(private val fields: Map<String, Any>) {
    val json: String get() = Json.write(fields)

    /** What two messages have in common that are about the same oddity. Null for a device. */
    val oddity: String?
        get() = if (fields["event"] == "device") {
            null
        } else {
            listOf("radio", "kind", "level", "address", "network").joinToString("|") { "${fields[it]}" }
        }

    companion object {
        const val DETECTOR = "com.flockyou"
        const val ACTION_DEVICE = "com.flockyou.DETECTION"

        /** The messages about something odd on a radio, and which radio that is. */
        val ODDITIES = mapOf(
            "com.flockyou.CELLULAR_ANOMALY" to "CELLULAR",
            "com.flockyou.SHANNON_SDM_ANOMALY" to "CELLULAR",
            "com.flockyou.SATELLITE_ANOMALY" to "SATELLITE",
            "com.flockyou.WIFI_ANOMALY" to "WIFI",
            "com.flockyou.RF_ANOMALY" to "RF",
            "com.flockyou.ULTRASONIC" to "AUDIO",
            "com.flockyou.GNSS_ANOMALY" to "GNSS",
        )

        /** What is read of a message, by the type that it has there. */
        val TEXTS = listOf(
            "detection_id", "device_type", "device_name", "mac_address", "ssid", "threat_level",
            "protocol", "detection_method", "manufacturer", "anomaly_type",
        )
        val WHOLES = listOf("threat_score", "rssi")
        val LONGS = listOf("timestamp")
        val REALS = listOf("latitude", "longitude")

        private val RADIOS = setOf("WIFI", "BLUETOOTH_LE", "CELLULAR", "SATELLITE", "GNSS", "AUDIO", "RF")
        private val LEVELS = setOf("INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL")
        private val NAME = Regex("[A-Z][A-Z0-9_]{0,63}")
        private val ID = Regex("[A-Za-z0-9_-]{1,64}")
        private val ADDRESS = Regex("[0-9A-F]{2}(:[0-9A-F]{2}){5}")
        private val NO_TEXT = Regex("[\\x00-\\x1f\\x7f-\\x9f\\u2028\\u2029]")
        private val TIMES = 1_577_836_800_000L..4_102_444_800_000L // 2020 to 2100

        fun of(action: String?, said: Map<String, Any?>, positions: PositionRule): Finding? {
            fun text(name: String) = said[name] as? String
            val isDevice = action == ACTION_DEVICE
            val radio = if (isDevice) text("protocol")?.takeIf(RADIOS::contains) else ODDITIES[action]
            val kind = text(if (isDevice) "device_type" else "anomaly_type")?.takeIf(NAME::matches)
            val level = text("threat_level")?.takeIf(LEVELS::contains)
            val time = (said["timestamp"] as? Long)?.takeIf(TIMES::contains)
            if (radio == null || kind == null || level == null || time == null) return null

            val fields = linkedMapOf<String, Any>(
                "event" to if (isDevice) "device" else "anomaly",
                "time" to time,
                "radio" to radio,
                "level" to level,
                "kind" to kind,
            )
            fun put(name: String, value: Any?) = value?.let { fields[name] = it }
            put("method", text("detection_method")?.takeIf(NAME::matches))
            put("id", text("detection_id")?.takeIf(ID::matches))
            put("score", (said["threat_score"] as? Int)?.takeIf { it in 0..100 })
            put("address", text("mac_address")?.trim()?.uppercase()?.replace('-', ':')?.takeIf(ADDRESS::matches))
            put("name", clean(text("device_name"), 128))
            put("network", clean(text("ssid"), 64))
            put("maker", clean(text("manufacturer"), 128))
            // 0 is what Flock You has where nothing was measured.
            put("rssi", (said["rssi"] as? Int)?.takeIf { it in -150..20 && it != 0 })
            val latitude = said["latitude"] as? Double
            val longitude = said["longitude"] as? Double
            if (latitude != null && longitude != null) {
                positions.apply(Place(latitude, longitude))?.let {
                    put("latitude", it.latitude)
                    put("longitude", it.longitude)
                }
            }
            return Finding(fields)
        }

        /** Text without what is none: control characters and halves of characters. */
        private fun clean(text: String?, longest: Int): String? {
            if (text == null) return null
            val whole = text.take(longest * 2).replace(NO_TEXT, "")
            var end = 0
            var letters = 0
            val kept = StringBuilder()
            while (end < whole.length && letters < longest) {
                val letter = whole.codePointAt(end)
                end += Character.charCount(letter)
                if (letter in 0xD800..0xDFFF) continue
                kept.appendCodePoint(letter)
                letters++
            }
            return kept.trim().toString().ifEmpty { null }
        }
    }
}

/**
 * Leaves out what was said a moment ago. Flock You tells of some oddities again for as long as
 * they last, and one record in ten minutes is enough.
 */
class Repeats(private val now: () -> Long) {
    private val heard = LinkedHashMap<String, Long>()

    @Synchronized
    fun isOne(finding: Finding): Boolean {
        val oddity = finding.oddity ?: return false
        val time = now()
        heard.values.removeIf { time - it !in 0 until WITHIN_MS }
        if (oddity in heard) return true
        if (heard.size >= MOST) heard.remove(heard.keys.first())
        heard[oddity] = time
        return false
    }

    private companion object {
        const val WITHIN_MS = 10 * 60 * 1000L
        const val MOST = 256
    }
}
