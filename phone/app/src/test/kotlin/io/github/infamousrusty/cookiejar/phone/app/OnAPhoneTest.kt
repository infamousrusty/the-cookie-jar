package io.github.infamousrusty.cookiejar.phone.app

import android.app.NotificationManager
import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.content.Intent
import android.net.NetworkCapabilities
import android.os.Build
import android.os.Looper
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.Switch
import android.widget.TextView
import io.github.infamousrusty.cookiejar.phone.Finding
import io.github.infamousrusty.cookiejar.phone.Place
import io.github.infamousrusty.cookiejar.phone.PositionRule
import java.io.File
import java.time.Duration
import java.util.concurrent.TimeUnit
import javax.crypto.KeyGenerator
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeNotNull
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowSystemClock
import org.robolectric.util.ReflectionHelpers

private val keys = KeyGenerator.getInstance("AES").apply { init(256) }

/** The app with a key that is made here, because Android's keystore is in a phone only. */
class AppForTests : PhoneApp() {
    private val key = keys.generateKey()
    override val vault = Vault { key }
}

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [29, 36], application = AppForTests::class)
class OnAPhoneTest {
    private lateinit var app: PhoneApp
    private val jobs get() = app.getSystemService(JobScheduler::class.java)

    @Before
    fun start() {
        app = RuntimeEnvironment.getApplication() as PhoneApp
        UploadJob.cancel(app)
        app.settings.isOn = true
    }

    /** Waits for the queue's thread and then for the screen's. */
    private fun settle() {
        app.work.submit {}.get(10, TimeUnit.SECONDS)
        shadowOf(Looper.getMainLooper()).idle()
    }

    private fun airtag(vararg more: Pair<String, String>) = Intent(Finding.ACTION_DEVICE).setPackage(app.packageName)
        .putExtra("device_type", "AIRTAG").putExtra("protocol", "BLUETOOTH_LE")
        .putExtra("threat_level", "HIGH").putExtra("timestamp", 1_798_480_000_000L)
        .putExtra("latitude", 54.512345).putExtra("longitude", -31.512345)
        .putExtra("rssi", -60)
        .apply { more.forEach { (name, value) -> putExtra(name, value) } }

    private fun tell(intent: Intent) {
        app.sendBroadcast(intent)
        shadowOf(Looper.getMainLooper()).idle()
        settle()
    }

    @Test
    fun `every message of the table arrives as the receiver expects it`() {
        val cases = JSONObject(File(System.getProperty("contract")!!).readText()).getJSONArray("cases")
        for (at in 0 until cases.length()) {
            val case = cases.getJSONObject(at)
            app.queue.empty()
            app.settings.positions = PositionRule(case.getBoolean("position"))
            val extras = case.getJSONObject("extras")
            val intent = Intent(case.getString("action")).setPackage(app.packageName)
            for (name in extras.keys()) {
                when {
                    extras.isNull(name) -> intent.putExtra(name, null as String?)
                    name in Finding.WHOLES -> intent.putExtra(name, extras.getInt(name))
                    name in Finding.LONGS -> intent.putExtra(name, extras.getLong(name))
                    name in Finding.REALS -> intent.putExtra(name, extras.getDouble(name))
                    else -> intent.putExtra(name, extras.getString(name))
                }
            }
            tell(intent)
            val kept = app.queue.next(10)
            if (case.isNull("sent")) {
                assertEquals(case.getString("name"), emptyList<String>(), kept)
            } else {
                val sent = case.getJSONObject("sent")
                val got = JSONObject(kept.single())
                assertEquals(sent.keys().asSequence().toSet(), got.keys().asSequence().toSet())
                sent.keys().forEach { assertEquals(case.getString("name"), "${sent[it]}", "${got[it]}") }
            }
        }
    }

    @Test
    fun `a finding plans an upload, and the next one does not put it off`() {
        tell(airtag())
        val planned = jobs.allPendingJobs.single()
        assertTrue(planned.isPersisted)
        assertEquals(90_000, planned.minLatencyMillis)
        assertTrue(planned.requiredNetwork!!.hasTransport(NetworkCapabilities.TRANSPORT_WIFI))
        assertFalse(planned.requiredNetwork!!.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN))
        ShadowSystemClock.advanceBy(Duration.ofSeconds(60))
        tell(airtag())
        assertTrue(planned === jobs.allPendingJobs.single())
        ShadowSystemClock.advanceBy(Duration.ofSeconds(60))
        tell(airtag())
        assertFalse(planned === jobs.allPendingJobs.single())
        assertEquals(3, app.queue.size())
    }

    @Test
    fun `the receiver's wait is kept to, whatever comes in`() {
        app.settings.notBefore = System.currentTimeMillis() + 3_600_000
        tell(airtag())
        assertTrue(jobs.allPendingJobs.single().minLatencyMillis in 3_590_000..3_600_000)
        app.settings.notBefore = Long.MAX_VALUE // written with a clock that was wrong
        UploadJob.schedule(app, isAtOnce = true)
        assertEquals(24 * 3_600_000L, jobs.allPendingJobs.single().minLatencyMillis)
    }

    @Test
    fun `nothing is kept while it is off, and nothing planned while it is stopped`() {
        app.settings.isOn = false
        tell(airtag())
        assertEquals(0, app.queue.size())
        app.settings.isOn = true
        app.settings.stoppedBy = "unauthorized"
        tell(airtag())
        assertEquals(1, app.queue.size())
        assertEquals(emptyList<JobInfo>(), jobs.allPendingJobs)
    }

    @Test
    fun `a flood of messages is cut off and counted`() {
        repeat(130) { tell(airtag()) }
        assertEquals(120, app.queue.size())
        assertEquals(mapOf("too_many_at_once" to 10L), app.queue.lost())
    }

    @Test
    fun `what was given stays the next upload, also for another start of the app`() {
        repeat(3) { app.queue.add("$it") }
        assertEquals(listOf("0", "1"), app.queue.next(2))
        app.queue.add("3")
        app.queue.close()
        val again = Queue(app, app.vault)
        assertEquals(listOf("0", "1"), again.next(5))
        again.wasStored()
        assertEquals(listOf("2", "3"), again.next(5))
        again.wasRefused()
        assertEquals(emptyList<String>(), again.next(5))
        assertEquals(mapOf("refused" to 2L), again.lost())
        again.close()
    }

    @Test
    fun `what another key closed is counted and holds up nothing`() {
        val other = keys.generateKey()
        val before = Queue(app, Vault { other })
        repeat(3) { before.add("$it") }
        before.close()
        app.queue.add("mine")
        assertEquals(listOf("mine"), app.queue.next(3))
        assertEquals(mapOf("unreadable" to 3L), app.queue.lost())
    }

    @Test
    fun `what is a week old goes, and the oldest of too many`() {
        app.queue.add("old")
        app.queue.writableDatabase.execSQL("UPDATE waiting SET came = came - 8 * 86400000")
        app.queue.add("new")
        assertEquals(listOf("new"), app.queue.next(5))
        app.queue.writableDatabase.execSQL(
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 5000) " +
                "INSERT INTO waiting (came, finding) SELECT ${System.currentTimeMillis() - 120_000}, x'00' FROM n",
        )
        app.queue.add("last")
        assertEquals(5_000, app.queue.size())
        assertEquals(mapOf("too_old" to 1L, "too_many" to 2L), app.queue.lost())
    }

    @Test
    fun `neither a finding, the token nor where home is can be read in the app's files`() {
        app.settings.token = "SECRET-".repeat(6)
        app.settings.positions = PositionRule(true, Place(54.123456, -31.654321))
        tell(airtag("mac_address" to "02:00:5E:00:53:01", "device_name" to "SomebodysTag"))
        app.queue.writableDatabase.close()
        val files = File(app.applicationInfo.dataDir).walk().filter(File::isFile).toList()
        assertTrue("${files.map { it.name }}", files.map { it.name }.containsAll(listOf("queue.db", "settings.xml")))
        val all = files.joinToString("\n") { String(it.readBytes(), Charsets.ISO_8859_1) }
        for (secret in listOf("SECRET-", "54.123456", "31.654321", "SomebodysTag", "5E:00:53")) assertFalse(secret, secret in all)
        assertEquals("SECRET-".repeat(6), app.settings.token)
        assertEquals(Place(54.123456, -31.654321), app.settings.positions.home)
    }

    @Test
    fun `the page keeps nothing that is wrong, and another address needs its own token`() {
        app.settings.token = "a1B2".repeat(10)
        app.settings.address = "https://one.example:8443"
        app.settings.isOn = false
        val page = Robolectric.buildActivity(MainActivity::class.java).setup().get()
        settle()
        val answer = page.findViewById<TextView>(R.id.answer)
        fun save() = page.findViewById<Button>(R.id.save).performClick()
        val address = page.findViewById<EditText>(R.id.address)
        assertTrue(page.window.attributes.flags and WindowManager.LayoutParams.FLAG_SECURE != 0)

        address.setText("http://one.example")
        save()
        assertEquals(page.getString(R.string.bad_address), "${answer.text}")
        address.setText("two.example")
        page.findViewById<EditText>(R.id.home).setText("91, 0")
        save()
        assertEquals(page.getString(R.string.bad_home), "${answer.text}")
        assertEquals("https://one.example:8443", app.settings.address)

        page.findViewById<EditText>(R.id.home).setText("54.5, -31.5")
        page.findViewById<Switch>(R.id.positions).isChecked = true
        save()
        settle()
        assertEquals("https://two.example:8443", app.settings.address)
        assertNull(app.settings.token)
        assertEquals(PositionRule(true, Place(54.5, -31.5)), app.settings.positions)
        assertNull(app.settings.receiver())
        app.settings.token = "a1B2".repeat(10)
        assertNotNull(app.settings.receiver())
    }

    /** Run by `tools/test_with_receiver.py`. */
    @Test
    fun `an upload goes to a real receiver, and one that it refuses stops and tells somebody`() {
        val address = System.getProperty("receiver.address")
        assumeNotNull(address)
        app.settings.address = address!!
        app.settings.token = System.getProperty("receiver.token")
        app.settings.authority = File(System.getProperty("receiver.ca")!!).readText()
        val times = 1_798_480_000_000L + Build.VERSION.SDK_INT
        tell(airtag().putExtra("timestamp", times))
        runJob { app.queue.size() == 0L }
        assertTrue(app.settings.lastSent > 0)
        assertNull(app.settings.lastProblem)

        app.settings.token = System.getProperty("receiver.token")!!.reversed()
        tell(airtag())
        runJob { app.settings.stoppedBy != null }
        assertEquals("unauthorized", app.settings.stoppedBy)
        assertEquals(1, app.queue.size())
        assertEquals(1, shadowOf(app.getSystemService(NotificationManager::class.java)).size())
    }

    private fun runJob(isDone: () -> Boolean) {
        val job = Robolectric.buildService(UploadJob::class.java).create().get()
        job.onStartJob(ReflectionHelpers.newInstance(JobParameters::class.java))
        val end = System.nanoTime() + 20_000_000_000
        while (!isDone() && System.nanoTime() < end) Thread.sleep(20)
        assertTrue(isDone())
        Thread.sleep(200) // the end of the run, after what was waited for
    }

    @Test
    fun `the same text is never closed to the same bytes, and for its purpose only`() {
        val one = app.vault.close("x", "token")
        assertFalse(one.contentEquals(app.vault.close("x", "token")))
        assertEquals("x", app.vault.open(one, "token"))
        assertNull(app.vault.open(one, "home"))
        assertNull(app.vault.open(ByteArray(3), "token"))
    }
}
