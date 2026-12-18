package org.fotothiki

import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context
import android.os.Handler
import android.os.Looper
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

private const val JOB = 1801
private val backgroundUploads = Executors.newSingleThreadExecutor()
internal val cameraBusy = AtomicBoolean()

internal fun Context.scheduleCamera(): Boolean {
    val jobs = getSystemService(JobScheduler::class.java)
    if (!cameraPrefs.getBoolean("auto", false)) {
        jobs.cancel(JOB)
        return true
    }
    val options = cameraOptions(true)
    val job = JobInfo.Builder(JOB, ComponentName(this, CameraJob::class.java))
        .setPersisted(true)
        .setPeriodic(15 * 60 * 1000L)
        .setRequiresCharging(options.charging)
        .setRequiredNetworkType(if (options.wifi) JobInfo.NETWORK_TYPE_UNMETERED else JobInfo.NETWORK_TYPE_ANY)
        .build()
    if (runCatching { jobs.schedule(job) }.getOrNull() == JobScheduler.RESULT_SUCCESS) return true
    cameraPrefs.edit().putBoolean("auto", false).apply()
    jobs.cancel(JOB)
    return false
}

/** Android runs only explicitly enabled scans. A stopped run never starts another file. */
class CameraJob : JobService() {
    private var current: AtomicBoolean? = null

    override fun onStartJob(params: JobParameters): Boolean {
        if (!cameraPrefs.getBoolean("auto", false) || !cameraBusy.compareAndSet(false, true)) return false
        val stopped = AtomicBoolean()
        current = stopped
        val app = applicationContext
        val options = app.cameraOptions(true)
        fun cancelled() = stopped.get() || !app.cameraPrefs.getBoolean("auto", false)
        fun finish() {
            cameraBusy.set(false)
            Handler(Looper.getMainLooper()).post {
                if (current === stopped) {
                    current = null
                    jobFinished(params, false)
                }
            }
        }
        // Serialise Python startup with MainActivity. Use an independent connection and
        // SQLite handles on the job thread so the user can still browse or disable uploads.
        worker.execute {
            try {
                Logins.init(app)
                if (!Python.isStarted()) Python.start(AndroidPlatform(app))
                val module = Python.getInstance().getModule("phone_camera")
                backgroundUploads.execute upload@{
                    try {
                        if (cancelled() || options.blocked(app) != null) return@upload
                        if (!options.allowed(app)) {
                            app.cameraPrefs.edit().putString("report", "Photo access missing. Check Android permissions.").apply()
                            return@upload
                        }
                        val batch = module.callAttr("CameraBatch", app)!!
                        try {
                            val report = app.uploadCamera(batch, options, null, ::cancelled) {}
                            if (!report.idle) app.cameraPrefs.edit().putString("report", report.summary).apply()
                        } finally { batch.callAttr("close") }
                    } catch (_: Exception) {
                        app.cameraPrefs.edit().putString("report", "Automatic scan interrupted. Will retry.").apply()
                    } finally { finish() }
                }
            } catch (_: Exception) {
                finish()
            }
        }
        return true
    }

    override fun onStopJob(params: JobParameters): Boolean {
        current?.set(true)
        current = null
        return false // The next periodic scan retries files without receipts.
    }
}
