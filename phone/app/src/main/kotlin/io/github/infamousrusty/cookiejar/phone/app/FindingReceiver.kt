package io.github.infamousrusty.cookiejar.phone.app

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log
import io.github.infamousrusty.cookiejar.phone.Finding

/** Takes what Flock You tells, checks it, and puts it into the queue. */
class FindingReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext as PhoneApp
        val action = intent.action
        val said = said(intent) ?: return
        val pending = goAsync()
        app.work.execute {
            try {
                if (app.settings.isOn) {
                    val finding = Finding.of(action, said, app.settings.positions)
                    if (finding != null && !app.repeats.isOne(finding) && app.queue.add(finding.json)) {
                        UploadJob.schedule(app)
                    }
                }
            } catch (failure: Exception) {
                // The kind only: the text of a failure can hold what was being written.
                Log.w("CookieJar", "A finding was not kept: ${failure.javaClass.simpleName}")
            } finally {
                pending.finish()
            }
        }
    }

    /** The parts of the message that are known, by the type that they should have. */
    private fun said(intent: Intent): Map<String, Any?>? = try {
        intent.extras?.let { extras ->
            buildMap {
                fun <T> read(names: List<String>, get: (String) -> T) =
                    names.filter(extras::containsKey).forEach { put(it, get(it)) }
                read(Finding.TEXTS) { extras.getString(it) }
                read(Finding.WHOLES) { extras.getInt(it, Int.MIN_VALUE) }
                read(Finding.LONGS) { extras.getLong(it, Long.MIN_VALUE) }
                read(Finding.REALS) { extras.getDouble(it, Double.NaN) }
            }
        }
    } catch (_: RuntimeException) {
        // A message can hold an object that this app cannot read, to make it fall over.
        null
    }
}
