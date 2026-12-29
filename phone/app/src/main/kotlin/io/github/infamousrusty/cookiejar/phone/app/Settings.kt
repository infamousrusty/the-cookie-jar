package io.github.infamousrusty.cookiejar.phone.app

import android.content.Context
import android.util.Base64
import io.github.infamousrusty.cookiejar.phone.Address
import io.github.infamousrusty.cookiejar.phone.HttpsReceiver
import io.github.infamousrusty.cookiejar.phone.Place
import io.github.infamousrusty.cookiejar.phone.PositionRule

/** What somebody set, and how the last upload went. */
class Settings(context: Context, private val vault: Vault) {
    private val kept = context.getSharedPreferences("settings", Context.MODE_PRIVATE)

    var isOn: Boolean
        get() = kept.getBoolean("on", false)
        set(value) = kept.edit().putBoolean("on", value).apply()

    var address: String
        get() = kept.getString("address", null).orEmpty()
        set(value) = kept.edit().putString("address", value).apply()

    /** A certificate authority of one's own, as PEM, or empty for those that Android trusts. */
    var authority: String
        get() = kept.getString("authority", null).orEmpty()
        set(value) = kept.edit().putString("authority", value).apply()

    var isWifiOnly: Boolean
        get() = kept.getBoolean("wifi_only", true)
        set(value) = kept.edit().putBoolean("wifi_only", value).apply()

    var token: String?
        get() = kept.getString("token", null)
            ?.let { vault.open(Base64.decode(it, Base64.NO_WRAP), TOKEN) }
        set(value) = kept.edit().putString(
            "token",
            value?.let { Base64.encodeToString(vault.close(it, TOKEN), Base64.NO_WRAP) },
        ).apply()

    var positions: PositionRule
        get() {
            val home = kept.getString("home", null)
                ?.let { vault.open(Base64.decode(it, Base64.NO_WRAP), HOME) }
                ?.split(' ')?.mapNotNull(String::toDoubleOrNull)
            return PositionRule(
                kept.getBoolean("positions", false),
                home?.takeIf { it.size == 2 }?.let { (latitude, longitude) -> Place(latitude, longitude) },
            )
        }
        set(value) = kept.edit()
            .putBoolean("positions", value.isSent)
            .putString(
                "home",
                value.home?.let {
                    Base64.encodeToString(vault.close("${it.latitude} ${it.longitude}", HOME), Base64.NO_WRAP)
                },
            ).apply()

    /** Why nothing is sent until somebody looks at it: the receiver's code, or null. */
    var stoppedBy: String?
        get() = kept.getString("stopped_by", null)
        set(value) = kept.edit().putString("stopped_by", value).apply()

    var lastProblem: String?
        get() = kept.getString("last_problem", null)
        set(value) = kept.edit().putString("last_problem", value).apply()

    var lastSent: Long
        get() = kept.getLong("last_sent", 0)
        set(value) = kept.edit().putLong("last_sent", value).apply()

    var failures: Int
        get() = kept.getInt("failures", 0)
        set(value) = kept.edit().putInt("failures", value).apply()

    /** When the next try may be, as the clock on the wall has it. The receiver can ask for that. */
    var notBefore: Long
        get() = kept.getLong("not_before", 0)
        set(value) = kept.edit().putLong("not_before", value).apply()

    /** The receiver, once all that is needed for one is there and good. */
    fun receiver(): HttpsReceiver? {
        val address = Address.of(address) ?: return null
        val token = token?.takeIf(HttpsReceiver::isToken) ?: return null
        val pem = authority
        val own = if (pem.isEmpty()) null else HttpsReceiver.authority(pem.toByteArray()) ?: return null
        return HttpsReceiver(address, token, own)
    }

    private companion object {
        const val TOKEN = "token"
        const val HOME = "home"
    }
}
