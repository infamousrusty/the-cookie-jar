package io.github.infamousrusty.cookiejar.phone.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.os.SystemClock
import android.util.Log
import io.github.infamousrusty.cookiejar.phone.Outcome
import io.github.infamousrusty.cookiejar.phone.Uploader
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread

/** Sends what waits, when there is a network for it. Android starts it, also after a restart. */
class UploadJob : JobService() {
    // Android can use one service for several runs, so each has its own.
    private var stopped = AtomicBoolean()

    override fun onStartJob(parameters: JobParameters): Boolean {
        val app = application as PhoneApp
        val isStopped = AtomicBoolean().also { stopped = it }
        started()
        thread(name = "upload") {
            val again = try {
                run(app, isStopped)
            } catch (failure: Exception) {
                Log.w("CookieJar", "The upload broke off: ${failure.javaClass.simpleName}")
                Uploader.wait(app.settings.failures++, 0, null)
            }
            app.settings.notBefore = if (again == null) 0 else System.currentTimeMillis() + again
            if (!isStopped.get()) jobFinished(parameters, false)
            ended()
            // Also for what came after the queue was looked at for the last time.
            if (app.queue.size() > 0) schedule(app)
        }
        return true
    }

    /** How long to wait before the next one, or null if there is no need of it. */
    private fun run(app: PhoneApp, isStopped: AtomicBoolean): Long? {
        val settings = app.settings
        if (!settings.isOn || settings.stoppedBy != null) return null
        val receiver = settings.receiver()
        if (receiver == null) {
            settings.stoppedBy = "settings"
            tell(app)
            return null
        }
        val outcome = Uploader(app.queue, receiver).run(settings.failures) { !isStopped.get() }
        val sent = when (outcome) {
            is Outcome.Done -> outcome.sent
            is Outcome.Later -> outcome.sent
            is Outcome.Stopped -> outcome.sent
        }
        if (sent > 0) settings.lastSent = System.currentTimeMillis()
        return when (outcome) {
            is Outcome.Done -> {
                settings.failures = 0
                settings.lastProblem = outcome.refusal
                null
            }
            is Outcome.Later -> {
                settings.failures = if (sent > 0) 0 else settings.failures + 1
                settings.lastProblem = outcome.why
                outcome.afterMs
            }
            is Outcome.Stopped -> {
                settings.stoppedBy = outcome.why
                settings.lastProblem = outcome.why
                tell(app)
                null
            }
        }
    }

    override fun onStopJob(parameters: JobParameters): Boolean {
        stopped.set(true)
        return false // it plans the next one itself
    }

    /** Only a person can put it right, so somebody has to be told. */
    private fun tell(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java)
        if (!manager.areNotificationsEnabled()) return
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL, context.getString(R.string.channel), NotificationManager.IMPORTANCE_DEFAULT),
        )
        val open = PendingIntent.getActivity(
            context, 0, Intent(context, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
        )
        manager.notify(
            1,
            Notification.Builder(context, CHANNEL)
                .setSmallIcon(R.drawable.mark)
                .setContentTitle(context.getString(R.string.stopped_title))
                .setContentText(context.getString(R.string.stopped_text))
                .setContentIntent(open)
                .setAutoCancel(true)
                .build(),
        )
    }

    companion object {
        private const val JOB = 1
        private const val CHANNEL = "stopped"

        // So long after a finding, so that those that come together go together.
        private const val GATHER_MS = 90_000L

        private var isRunning = false
        private var plannedFor = 0L // since the phone was started

        @Synchronized
        private fun started() {
            isRunning = true
        }

        @Synchronized
        private fun ended() {
            isRunning = false
            plannedFor = 0
        }

        /**
         * Sees to it that what waits is sent. A run that goes on looks at the queue once more
         * when it ends, and one that is still ahead stays as it is: else each finding would put
         * it off again.
         */
        @Synchronized
        fun schedule(context: Context, isAtOnce: Boolean = false) {
            val settings = (context.applicationContext as PhoneApp).settings
            if (isRunning || !settings.isOn || settings.stoppedBy != null) return
            val scheduler = context.getSystemService(JobScheduler::class.java)
            val now = SystemClock.elapsedRealtime()
            if (!isAtOnce && plannedFor > now && scheduler.getPendingJob(JOB) != null) return
            val asked = (settings.notBefore - System.currentTimeMillis()).coerceIn(0, LONGEST_MS)
            val after = maxOf(if (isAtOnce) 0 else GATHER_MS, asked)
            val network = NetworkRequest.Builder()
                // Also a network at home without a way to the internet, and a VPN to it.
                .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                .removeCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN)
                .apply { if (settings.isWifiOnly) addTransportType(NetworkCapabilities.TRANSPORT_WIFI) }
                .build()
            scheduler.schedule(
                JobInfo.Builder(JOB, ComponentName(context, UploadJob::class.java))
                    .setRequiredNetwork(network)
                    .setMinimumLatency(after)
                    .setPersisted(true)
                    .build(),
            )
            plannedFor = now + after
        }

        /** Forgets what was planned, as what was set for it has changed. */
        @Synchronized
        fun cancel(context: Context) {
            context.getSystemService(JobScheduler::class.java).cancel(JOB)
            plannedFor = 0
        }

        private const val LONGEST_MS = 24 * 3_600_000L
    }
}
