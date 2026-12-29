package io.github.infamousrusty.cookiejar.phone.app

import android.app.job.JobScheduler
import android.content.Intent
import android.os.SystemClock
import android.util.Base64
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import io.github.infamousrusty.cookiejar.phone.Finding
import io.github.infamousrusty.cookiejar.phone.HttpsReceiver
import io.github.infamousrusty.cookiejar.phone.NotTrusted
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeNotNull
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith

/** What only a phone has: its keystore, its scheduler and its own TLS. */
@RunWith(AndroidJUnit4::class)
class RealPhoneTest {
    private val app = InstrumentationRegistry.getInstrumentation().targetContext.applicationContext as PhoneApp
    private val said = InstrumentationRegistry.getArguments()

    @Before
    fun clear() {
        UploadJob.cancel(app)
        app.queue.empty()
        app.settings.run {
            stoppedBy = null
            lastProblem = null
            notBefore = 0
            failures = 0
            isOn = true
            isWifiOnly = false // An emulator may have a mobile network only.
        }
    }

    private fun waitFor(seconds: Int, isDone: () -> Boolean) {
        val end = SystemClock.elapsedRealtime() + seconds * 1000L
        while (!isDone() && SystemClock.elapsedRealtime() < end) SystemClock.sleep(100)
        assertTrue("after $seconds seconds: ${app.settings.lastProblem}", isDone())
    }

    private fun tell() = app.sendBroadcast(
        Intent(Finding.ACTION_DEVICE).setPackage(app.packageName)
            .putExtra("device_type", "AIRTAG").putExtra("protocol", "BLUETOOTH_LE")
            .putExtra("threat_level", "HIGH").putExtra("timestamp", System.currentTimeMillis())
            .putExtra("device_name", "SomebodysTag"),
    )

    @Test
    fun aFindingIsKeptAndCannotBeRead() {
        tell()
        waitFor(20) { app.queue.size() == 1L }
        assertTrue("SomebodysTag" in app.queue.next(1).single())
        val file = File(app.getDatabasePath("queue.db").path).readBytes()
        assertFalse("SomebodysTag" in String(file, Charsets.ISO_8859_1))
        assertEquals(1, app.getSystemService(JobScheduler::class.java).allPendingJobs.size)
    }

    @Test
    fun aFindingReachesARealReceiverByItself() {
        val address = said.getString("address")
        assumeNotNull(address)
        app.settings.address = address!!
        app.settings.token = said.getString("token")
        app.settings.authority = String(Base64.decode(said.getString("ca"), Base64.URL_SAFE))
        assertTrue(app.settings.receiver()!!.ask().isWelcome)

        tell()
        waitFor(20) { app.queue.size() == 1L }
        // Nobody starts it: Android does, a minute and a half after the finding.
        waitFor(240) { app.queue.size() == 0L }
        assertNull(app.settings.lastProblem)

        val byAnyAuthority: HttpsReceiver = app.settings.run {
            authority = ""
            receiver()!!
        }
        assertThrows(NotTrusted::class.java) { byAnyAuthority.ask() }
    }

    @Test
    fun aReceiverWithItsOwnCertificateIsKnownByThatAlone() {
        val address = said.getString("own_address")
        assumeNotNull(address)
        app.settings.address = address!!
        app.settings.token = said.getString("token")
        app.settings.authority = String(Base64.decode(said.getString("own"), Base64.URL_SAFE))
        // It does not know the token, which it could only say once it was trusted.
        assertEquals("unauthorized", app.settings.receiver()!!.ask().code)
        app.settings.authority = String(Base64.decode(said.getString("ca"), Base64.URL_SAFE))
        assertThrows(NotTrusted::class.java) { app.settings.receiver()!!.ask() }
    }
}
