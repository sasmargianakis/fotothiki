package org.fotothiki

import android.app.*
import android.content.Intent
import android.net.Uri
import android.os.PowerManager
import android.os.SystemClock
import com.chaquo.python.Python
import java.util.concurrent.atomic.AtomicBoolean

internal class ManualUpload(val options: CameraOptions, val picked: List<Uri>?, val review: PhoneReview? = null) {
    val stopped = AtomicBoolean()
    /** Shown instead of the file count: before the first file, and while waiting for Wi-Fi or charging. */
    @Volatile var waiting: String? = "Checking camera photos…"
    @Volatile var view: UploadView? = null
    @Volatile var report: String? = null
}

// Accessed only on the main thread. A recreated activity can reattach to this run.
internal var manualUpload: ManualUpload? = null

class CameraService : Service() {
    private val channel = "camera-uploads"
    private val notificationId = 1802
    private var running = false
    private var lastUpdate = 0L
    private var speed: Double? = null  // the last one measured, so the line does not blink between steps
    private val notifications by lazy { getSystemService(NotificationManager::class.java) }

    override fun onBind(intent: Intent?) = null

    private fun notification(run: ManualUpload): Notification {
        val open = Intent(this, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            .setAction("org.fotothiki.UPLOAD_PROGRESS")
        val stop = Intent(this, CameraService::class.java).setAction("stop")
        val view = run.view
        val stopping = run.stopped.get()
        val status = when {
            stopping -> STOPPING
            run.waiting != null || view == null -> run.waiting.orEmpty()
            else -> (if (run.review != null) "Checking " else "Uploading ") + "${view.index + 1} of ${view.total}" + (speed?.let { " · " + speedText(it) } ?: "")
        }
        return Notification.Builder(this, channel)
            .setSmallIcon(android.R.drawable.stat_sys_upload)
            .setContentTitle(if (run.review == null) "Camera uploads" else "Verify originals").setContentText(status)
            .setContentIntent(PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE))
            .setOngoing(true).setOnlyAlertOnce(true).setShowWhen(false)
            .setProgress(view?.total ?: 0, view?.index ?: 0, view == null)
            .apply {
                if (!stopping) addAction(Notification.Action.Builder(
                    android.graphics.drawable.Icon.createWithResource(this@CameraService, android.R.drawable.ic_media_pause),
                    "Stop after current file", PendingIntent.getService(this@CameraService, 0, stop,
                        PendingIntent.FLAG_IMMUTABLE)).build())
            }
            .build()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val run = manualUpload
        if (run == null) {
            stopSelf()
            return START_NOT_STICKY
        }
        if (intent?.action == "stop") {
            run.stopped.set(true)
            // Answer at once, not at the next step of the file.
            if (running && run.report == null) notifications.notify(notificationId, notification(run))
        }
        if (running) return START_NOT_STICKY
        running = true
        speed = null
        notifications.createNotificationChannel(NotificationChannel(channel, "Camera uploads",
            NotificationManager.IMPORTANCE_LOW))
        startForeground(notificationId, notification(run))
        val lock = getSystemService(PowerManager::class.java)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "Fotothiki:Camera")
        lock.acquire(6 * 60 * 60 * 1000L)
        val app = applicationContext
        backgroundUploads.execute {
            var summary = "Could not scan. Check file access and storage, then try again."
            try {
                // Started only from the connected viewer, after Python and Logins are ready.
                val batch = Python.getInstance().getModule("phone_camera").callAttr("CameraBatch", app)!!
                try {
                    val main = android.os.Handler(mainLooper)
                    val later = AtomicBoolean()
                    fun tell(now: Boolean) {
                        val time = SystemClock.elapsedRealtime()
                        // Android drops updates that come too fast; the page reads the run for itself.
                        if (now || time - lastUpdate >= 1000) {
                            lastUpdate = time
                            notifications.notify(notificationId, notification(run))
                        } else if (later.compareAndSet(false, true)) {
                            // The last step before a long wait must not stay unshown: files already on
                            // storage pass in milliseconds, then one upload takes minutes.
                            main.postDelayed({
                                later.set(false)
                                if (running && run.report == null) {
                                    lastUpdate = SystemClock.elapsedRealtime()
                                    notifications.notify(notificationId, notification(run))
                                }
                            }, 1000 - (time - lastUpdate))
                        }
                    }
                    summary = app.uploadCamera(batch, run.options, run.picked, run.stopped::get, review = run.review, show = { view ->
                        run.view = view
                        run.waiting = null
                        view.speed?.let { speed = it }
                        tell(false)
                    }) { text ->
                        run.waiting = text
                        tell(true)
                    }.summary
                } finally { batch.callAttr("close") }
            } catch (_: Exception) {
                // Never expose transport exceptions.
            } finally {
                if (run.review == null) app.cameraPrefs.edit().putString("report", summary).apply()
                if (lock.isHeld) lock.release()
                android.os.Handler(mainLooper).post {
                    run.report = summary
                    running = false
                    manualUpload = null
                    cameraBusy.set(false)
                    stopForeground(STOP_FOREGROUND_REMOVE)
                    stopSelf()
                }
            }
        }
        return START_NOT_STICKY
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        manualUpload?.stopped?.set(true)
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }
}
