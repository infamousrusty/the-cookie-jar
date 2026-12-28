package io.github.infamousrusty.cookiejar.phone.app

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.Switch
import android.widget.TextView
import io.github.infamousrusty.cookiejar.phone.Address
import io.github.infamousrusty.cookiejar.phone.HttpsReceiver
import io.github.infamousrusty.cookiejar.phone.NotTrusted
import io.github.infamousrusty.cookiejar.phone.Place
import io.github.infamousrusty.cookiejar.phone.PositionRule
import io.github.infamousrusty.cookiejar.phone.readUpTo
import java.io.IOException
import java.text.DateFormat
import java.util.Date
import kotlin.concurrent.thread

/** The one page: the receiver, what is sent, and how it goes. */
class MainActivity : Activity() {
    private val app get() = application as PhoneApp
    private val settings get() = app.settings

    /** The authority as it was chosen, until it is saved. */
    private var authority = ""

    private fun text(id: Int): TextView = findViewById(id)
    private fun field(id: Int): EditText = findViewById(id)
    private fun switch(id: Int): Switch = findViewById(id)
    private fun press(id: Int, what: () -> Unit) = findViewById<Button>(id).setOnClickListener { what() }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        // The token and where home is are on this page: no picture of it is taken.
        window.setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE)
        setContentView(R.layout.main)
        text(R.id.package_name).text = packageName
        if (state == null) {
            field(R.id.address).setText(settings.address)
            settings.positions.home?.let { field(R.id.home).setText(getString(R.string.place, "${it.latitude}", "${it.longitude}")) }
        }
        authority = state?.getString(AUTHORITY) ?: settings.authority
        switch(R.id.on).isChecked = settings.isOn
        switch(R.id.wifi_only).isChecked = settings.isWifiOnly
        switch(R.id.positions).isChecked = settings.positions.isSent
        showAuthority()

        press(R.id.save, ::save)
        press(R.id.send_now) {
            UploadJob.schedule(this, isAtOnce = true)
            show()
        }
        press(R.id.empty, ::askToEmpty)
        press(R.id.authority_choose) {
            // Many phones have no type of their own for a PEM file.
            val choose = Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
            startActivityForResult(choose, CHOOSE)
        }
        press(R.id.authority_remove) {
            authority = ""
            showAuthority()
        }
        press(R.id.flock_copy) {
            getSystemService(ClipboardManager::class.java)
                .setPrimaryClip(ClipData.newPlainText(getString(R.string.app_name), packageName))
        }
    }

    override fun onResume() {
        super.onResume()
        show()
    }

    override fun onSaveInstanceState(state: Bundle) {
        super.onSaveInstanceState(state)
        state.putString(AUTHORITY, authority)
    }

    @Deprecated("Android's newer way needs a library that this app does without")
    override fun onActivityResult(request: Int, result: Int, data: Intent?) {
        val from = data?.data
        if (request != CHOOSE || result != RESULT_OK || from == null) return
        app.work.execute {
            val pem = try {
                contentResolver.openInputStream(from)?.use { it.readUpTo(MOST_BYTES) }
            } catch (_: IOException) {
                null
            } catch (_: SecurityException) {
                null
            }
            val isOne = pem != null && HttpsReceiver.authority(pem) != null
            runOnUiThread {
                if (isOne) {
                    authority = String(pem!!)
                    showAuthority()
                }
                answer(if (pem == null) R.string.no_authority else if (isOne) null else R.string.bad_authority)
            }
        }
    }

    private fun showAuthority() {
        text(R.id.authority).setText(if (authority.isEmpty()) R.string.authority_none else R.string.authority_own)
        findViewById<View>(R.id.authority_remove).visibility = if (authority.isEmpty()) View.GONE else View.VISIBLE
    }

    private fun answer(what: Int?, vararg with: String) {
        text(R.id.answer).text = what?.let { getString(it, *with) }.orEmpty()
    }

    private fun save() {
        val address = Address.of(field(R.id.address).text.toString()) ?: return answer(R.string.bad_address)
        val typed = field(R.id.token).text.toString().trim()
        if (typed.isNotEmpty() && !HttpsReceiver.isToken(typed)) return answer(R.string.bad_token)
        val home = field(R.id.home).text.toString().trim()
        val place = home.ifEmpty { null }?.let { place(it) ?: return answer(R.string.bad_home) }
        val isOn = switch(R.id.on).isChecked
        val isWifiOnly = switch(R.id.wifi_only).isChecked
        val positions = PositionRule(switch(R.id.positions).isChecked, place)
        val chosen = authority

        answer(R.string.testing)
        app.work.execute {
            // A token was given to one receiver. It does not go to another because an address changed.
            val isElsewhere = settings.address.isNotEmpty() && settings.address != "$address"
            if (typed.isNotEmpty()) settings.token = typed else if (isElsewhere) settings.token = null
            settings.address = "$address"
            settings.authority = chosen
            settings.isWifiOnly = isWifiOnly
            settings.positions = positions
            settings.isOn = isOn
            settings.stoppedBy = null
            settings.failures = 0
            settings.notBefore = 0
            UploadJob.cancel(this)
            val receiver = settings.receiver()
            // Not in the way of findings that come in while the receiver does not answer.
            thread(name = "test") { showTest(receiver, isOn) }
        }
    }

    private fun showTest(receiver: HttpsReceiver?, isOn: Boolean) {
        val (what, code) = if (receiver == null) R.string.bad_token to null else test(receiver)
        if (what == R.string.test_good) settings.lastProblem = null
        if (receiver != null && app.queue.size() > 0) UploadJob.schedule(this)
        runOnUiThread {
            if (isDestroyed) return@runOnUiThread
            field(R.id.token).text.clear()
            answer(what, *listOfNotNull(code).toTypedArray())
            show()
            if (isOn) askForNotifications()
        }
    }

    private fun test(receiver: HttpsReceiver): Pair<Int, String?> = try {
        val said = receiver.ask()
        when {
            said.readsFindings -> R.string.test_good to null
            said.isWelcome -> R.string.test_too_old to null
            else -> R.string.test_refused to said.code
        }
    } catch (_: NotTrusted) {
        R.string.test_not_trusted to null
    } catch (_: IOException) {
        R.string.test_no_answer to null
    }

    private fun place(typed: String): Place? {
        val parts = typed.split(',', ' ', ';').filter(String::isNotEmpty).map(String::toDoubleOrNull)
        val (latitude, longitude) = if (parts.size == 2) parts else return null
        return if (latitude == null || longitude == null) null else Place(latitude, longitude).takeIf { it.isOne }
    }

    private fun askForNotifications() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), NOTIFY)
        }
    }

    private fun askToEmpty() {
        AlertDialog.Builder(this)
            .setMessage(R.string.empty_sure)
            .setNegativeButton(R.string.no, null)
            .setPositiveButton(R.string.yes_delete) { _, _ ->
                app.work.execute {
                    app.queue.empty()
                    runOnUiThread(::show)
                }
            }
            .show()
    }

    private fun show() {
        app.work.execute {
            val waiting = app.queue.size()
            val hasToken = settings.token != null
            val lost = app.queue.lost().entries.joinToString { "${it.key} ${it.value}" }
            val lines = buildList {
                if (!settings.isOn) add(getString(R.string.state_off))
                add(getString(R.string.state_waiting, waiting))
                val sent = settings.lastSent
                add(
                    if (sent == 0L) {
                        getString(R.string.state_never)
                    } else {
                        getString(R.string.state_sent, DateFormat.getDateTimeInstance().format(Date(sent)))
                    },
                )
                val stopped = settings.stoppedBy
                val problem = settings.lastProblem
                if (stopped != null) {
                    add(getString(R.string.state_stopped, stopped))
                } else if (problem != null) {
                    add(getString(R.string.state_problem, problem))
                }
                if (lost.isNotEmpty()) add(getString(R.string.state_lost, lost))
            }
            runOnUiThread {
                text(R.id.token_label).setText(if (hasToken) R.string.token_kept else R.string.token)
                text(R.id.state).text = lines.joinToString("\n")
            }
        }
    }

    private companion object {
        const val AUTHORITY = "authority"
        const val CHOOSE = 1
        const val NOTIFY = 2
        const val MOST_BYTES = 64 * 1024
    }
}
