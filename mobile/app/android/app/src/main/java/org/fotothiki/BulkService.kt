package org.fotothiki

import android.app.*
import android.content.Intent
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import com.chaquo.python.PyException
import com.chaquo.python.PyObject
import java.util.concurrent.atomic.AtomicBoolean

/** One offline download of every thumbnail ([folder] null) or of one album; Python reports into it. */
internal class BulkDownload(val viewer: PyObject, val folder: String?) {
    val stopped = AtomicBoolean()
    var detached = false
    var missing = 0
    @Volatile var retrySeconds = 0
    @Volatile var done = 0
    /** 0 until Python has counted the photos. */
    @Volatile var total = 0
    /** Null while running; then a completion or pause reason. */
    @Volatile var outcome: String? = null
    /** Redraws the page; called on the main thread. */
    @Volatile var listener: (() -> Unit)? = null
    /** Updates the notification; set by the service. */
    @Volatile var notify: (() -> Unit)? = null
    private var lastUpdate = 0L
    private val main = Handler(Looper.getMainLooper())

    private fun tell() {
        main.post {
            listener?.invoke()
            notify?.invoke()
        }
    }

    // Called by Python on the worker thread.
    fun total(n: Int) {
        total = n
        tell()
    }

    fun retrying(seconds: Int): Boolean {
        retrySeconds = seconds
        tell()
        return !stopped.get()
    }

    fun advance(number: Int): Boolean {
        if (stopped.get()) return false
        done = number - 1
        val time = SystemClock.elapsedRealtime()
        // Android drops notification updates that come too fast, and photos already on the phone pass in no time.
        if (number == 1 || time - lastUpdate >= 500) {
            lastUpdate = time
            tell()
        }
        return true
    }
}

// Accessed only on the main thread. A recreated activity can reattach to this run.
internal var bulkDownload: BulkDownload? = null

class BulkService : Service() {
    private val channel = "bulk-downloads"
    private val notificationId = 1803
    private var running = false
    private val notifications by lazy { getSystemService(NotificationManager::class.java) }

    override fun onBind(intent: Intent?) = null

    private fun notification(run: BulkDownload): Notification {
        val open = Intent(this, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            .setAction("org.fotothiki.BULK_PROGRESS")
        val stop = Intent(this, BulkService::class.java).setAction("stop")
        val total = run.total
        val stopping = run.stopped.get()
        val status = when {
            stopping -> "Stopping after this photo…"
            run.retrySeconds > 0 -> "Reconnecting in ${run.retrySeconds}s…"
            total == 0 -> "Starting…"
            else -> "Photo ${minOf(run.done + 1, total)} of $total"
        }
        return Notification.Builder(this, channel)
            .setSmallIcon(android.R.drawable.stat_sys_download)
            .setContentTitle(if (run.folder == null) "All thumbnails" else "Saving ${run.folder} offline")
            .setContentText(status)
            .setContentIntent(PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE))
            .setOngoing(true).setOnlyAlertOnce(true).setShowWhen(false)
            .setProgress(total, run.done, total == 0)
            .apply {
                if (!stopping) addAction(Notification.Action.Builder(
                    android.graphics.drawable.Icon.createWithResource(this@BulkService, android.R.drawable.ic_media_pause),
                    "Stop", PendingIntent.getService(this@BulkService, 0, stop,
                        PendingIntent.FLAG_IMMUTABLE)).build())
            }
            .build()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val run = bulkDownload
        if (run == null) {
            stopSelf()
            return START_NOT_STICKY
        }
        if (intent?.action == "stop") {
            run.stopped.set(true)
            if (running && run.outcome == null) notifications.notify(notificationId, notification(run))
        }
        if (running) return START_NOT_STICKY
        running = true
        notifications.createNotificationChannel(NotificationChannel(channel, "Offline downloads",
            NotificationManager.IMPORTANCE_LOW))
        startForeground(notificationId, notification(run))
        run.notify = { if (running && run.outcome == null) notifications.notify(notificationId, notification(run)) }
        val lock = getSystemService(PowerManager::class.java)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "Fotothiki:Bulk")
        lock.acquire(6 * 60 * 60 * 1000L)
        // The viewer and its cache belong to the one worker thread.
        worker.execute {
            var outcome = "failed"
            try {
                run.missing = run.viewer.callAttr("bulk", run.folder, run)!!.toInt()
                outcome = if (run.missing == 0) "done" else "partial"
            } catch (e: Exception) {
                outcome = when {
                    run.stopped.get() || (e is PyException && e.message?.contains("InterruptedError") == true) -> "stopped"
                    e.message?.contains("Waiting for Wi-Fi") == true -> "wifi"
                    e.message?.contains("Connection interrupted.") == true -> "offline"
                    e.message?.contains("WrongLogin") == true -> "login"
                    e.message?.contains("No space left") == true -> "space"
                    else -> "failed"
                }
            } finally {
                if (lock.isHeld) lock.release()
                Handler(mainLooper).post {
                    run.outcome = outcome
                    running = false
                    run.notify = null
                    if (run.detached) worker.execute { run.viewer.callAttr("close") }
                    run.listener?.invoke()
                    // Nobody is showing it: a stopped or finished run has nothing left to tell.
                    if (run.listener == null && (outcome == "done" || outcome == "stopped") && bulkDownload === run)
                        bulkDownload = null
                    stopForeground(STOP_FOREGROUND_REMOVE)
                    stopSelf()
                }
            }
        }
        return START_NOT_STICKY
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        bulkDownload?.stopped?.set(true)
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }
}
