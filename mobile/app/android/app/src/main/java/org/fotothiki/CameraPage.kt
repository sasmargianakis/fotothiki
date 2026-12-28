package org.fotothiki

import android.Manifest.permission.ACCESS_MEDIA_LOCATION
import android.app.AlertDialog
import android.app.DatePickerDialog
import java.util.Calendar
import java.text.DateFormat
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.graphics.drawable.ClipDrawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.LayerDrawable
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.ProgressBar

internal const val CAMERA_ACCESS = 74
internal const val CAMERA_PICK = 75
internal const val STOPPING = "Stopping after this file…"

// Colours of the upload page, as in mockups/camera-upload-progress.html.
private const val ACCENT = 0xff7fb2ff.toInt()
private const val TRACK = 0xff3a3a3a.toInt()
private const val OUTLINE = 0xff4a4a4a.toInt()
private const val OFF_TEXT = 0xff7a7a7a.toInt()
private const val OFF_LINE = 0xff383838.toInt()

internal fun speedText(bytesPerSecond: Double) = "%.1f MB/s".format(bytesPerSecond / 1e6)

private fun mb(bytes: Long) = "%.1f".format(bytes / 1e6)

/** Never to the second: whole minutes, and five-minute steps from an hour on. */
private fun timeLeft(seconds: Long): String {
    fun count(n: Long, unit: String) = "$n $unit" + if (n == 1L) "" else "s"
    val minutes = maxOf(1L, (seconds + 30) / 60)
    if (minutes < 60) return "About ${count(minutes, "minute")} left"
    val rounded = (minutes + 2) / 5 * 5
    val rest = if (rounded % 60 == 0L) "" else " " + count(rounded % 60, "minute")
    return "About ${count(rounded / 60, "hour")}$rest left"
}

/** A thin rounded bar; [max] is 1000. */
private fun MainActivity.uploadBar(parent: LinearLayout, height: Int) =
    ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
        fun shape(colour: Int) = GradientDrawable().apply {
            setColor(colour)
            cornerRadius = dp(height).toFloat() / 2
        }
        progressDrawable = LayerDrawable(arrayOf(shape(TRACK),
            ClipDrawable(shape(ACCENT), Gravity.START, ClipDrawable.HORIZONTAL))).apply {
            setId(0, android.R.id.background)
            setId(1, android.R.id.progress)
        }
        max = 1000
        place(this, parent, dp(height), gap = 4)
    }

internal fun MainActivity.cameraPage() {
    manualUpload?.let { showUpload(it); return }
    page("Camera uploads", { viewerSettings() })
    hint("Selected folders → Mobile/dd-mm-YYYY")
    button("Phone folders") { cameraAccess("folders") }
    hint("Upload originals to your connected library. Removing a camera photo never deletes an upload.")
    val options = cameraOptions()
    val auto = cameraPrefs.getBoolean("auto", false)
    button("Automatic scan · " + if (auto) "On" else "Off") {
        if (auto) {
            cameraPrefs.edit().putBoolean("auto", false).apply()
            scheduleCamera()
            cameraPage()
        } else cameraAccess("auto")
    }
    if (auto) {
        val since = cameraOptions(true).since
        val date = if (since == 0L) "all dates" else "from " + DateFormat.getDateTimeInstance().format(java.util.Date(since))
        hint("Automatic uploads · $date. Android schedules checks in the background.")
    }
    button("Scan and upload", primary = true) { cameraAccess("scan") }
    button("Choose photos") { cameraAccess("pick") }
    fun toggle(key: String, title: String, enabled: Boolean) {
        button("$title · " + if (enabled) "On" else "Off") {
            cameraPrefs.edit().putBoolean(key, !enabled).apply()
            if (auto && !cameraOptions().allowed(this)) {
                cameraPrefs.edit().putBoolean("auto", false).apply()
                message("Automatic scan paused. Turn it on again to allow the new media type.")
            }
            if (auto && !scheduleCamera()) message("Could not schedule automatic scans.")
            cameraPage()
        }
    }
    toggle("wifi", "Wi-Fi only", options.wifi)
    toggle("charging", "Charging only", options.charging)
    toggle("raw", "Include RAW / DNG", options.raw)
    toggle("videos", "Include videos", options.videos)
    heading("Last upload")
    hint(cameraPrefs.getString("report", null) ?: "No uploads yet.")
    hint("Verified means the original matched its copy on storage. Duplicates are skipped. Keep a separate backup.")
}

internal fun MainActivity.cameraAccess(action: String) {
    val permissions = if (action == "pick") listOf(ACCESS_MEDIA_LOCATION) else cameraOptions().permissions()
    val missing = permissions.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
    if (missing.isEmpty()) cameraReady(action)
    else AlertDialog.Builder(this).setTitle("Access camera originals")
        .setMessage("Scanning needs access to all photos. Original files may include location metadata. " +
            "Allow media location to keep the exact original. Fotothiki never removes camera files.")
        .setPositiveButton("Continue") { _, _ ->
            cameraRequest = action
            requestPermissions(missing.toTypedArray(), CAMERA_ACCESS)
        }.setNegativeButton("Cancel", null).show()
}

internal fun MainActivity.cameraPermissionResult() {
    val action = cameraRequest ?: return
    cameraRequest = null
    if (cameraOptions().allowed(this) || (action == "pick" &&
        checkSelfPermission(ACCESS_MEDIA_LOCATION) == PackageManager.PERMISSION_GRANTED)) cameraReady(action)
    else message("Access missing. Check photo and media location permissions in Android settings.")
}

private fun MainActivity.cameraReady(action: String) {
    if (action == "gallery") return phoneGallery()
    if (action == "folders") return phoneFolders()
    if (action == "auto") {
        fun enable(since: Long) {
            cameraPrefs.edit().putLong("since", since).putBoolean("auto", true).apply()
            if (!scheduleCamera()) message("Could not schedule automatic scans.")
            cameraPage()
        }
        AlertDialog.Builder(this).setTitle("Automatically upload camera files")
            .setItems(arrayOf("From now on", "All existing and new", "Choose start date…")) { _, choice ->
                when (choice) {
                    0 -> enable(System.currentTimeMillis())
                    1 -> enable(0)
                    else -> {
                        val today = Calendar.getInstance()
                        DatePickerDialog(this, { _, year, month, day ->
                            enable(Calendar.getInstance().apply {
                                clear()
                                set(year, month, day)
                            }.timeInMillis)
                        }, today.get(Calendar.YEAR), today.get(Calendar.MONTH), today.get(Calendar.DAY_OF_MONTH)).show()
                    }
                }
            }.setNegativeButton("Cancel", null).show()
    } else if (action == "pick") {
        startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = if (cameraOptions().videos) "*/*" else "image/*"
            if (cameraOptions().videos) putExtra(Intent.EXTRA_MIME_TYPES, arrayOf("image/*", "video/*"))
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
        }, CAMERA_PICK)
    } else if (cameraPrefs.getBoolean("auto", false) && cameraOptions(true).since > 0) {
        AlertDialog.Builder(this).setTitle("Scan all camera dates?")
            .setMessage("A manual scan includes older files outside your automatic date range.")
            .setPositiveButton("Scan all dates") { _, _ -> cameraRun(null) }
            .setNegativeButton("Cancel", null).show()
    } else cameraRun(null)
}

internal fun MainActivity.cameraRun(picked: List<Uri>?, review: PhoneReview? = null) {
    if (!cameraBusy.compareAndSet(false, true)) {
        message("Another camera upload is running.")
        return
    }
    val run = ManualUpload(cameraOptions(), picked, review)
    manualUpload = run
    try {
        startForegroundService(Intent(this, CameraService::class.java))
    } catch (_: RuntimeException) {
        manualUpload = null
        cameraBusy.set(false)
        message("Could not start camera uploads. Try again.")
        return
    }
    showUpload(run)
    if (android.os.Build.VERSION.SDK_INT >= 33 &&
        checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
        requestPermissions(arrayOf(android.Manifest.permission.POST_NOTIFICATIONS), 1802)
}

internal fun MainActivity.showUpload(run: ManualUpload) {
    val review = run.review
    page(if (review == null) "Camera uploads" else "Verify originals", { if (run.report == null) viewerSettings() else cameraPage() })
    val status = heading("")
    // Everything that only shows while the upload runs; the end screen hides it.
    val live = panel(body)
    val overall = uploadBar(live, 8)
    val counts = label("", live, 14)
    val left = hint("", live)
    val box = panel(live).apply {
        setPadding(dp(12), dp(9), dp(12), dp(12))
        background = GradientDrawable().apply {
            cornerRadius = dp(10).toFloat()
            setStroke(dp(1), OUTLINE)
        }
        (layoutParams as LinearLayout.LayoutParams).setMargins(dp(2), dp(12), dp(2), dp(10))
    }
    val name = label("", box, 14).apply {
        isSingleLine = true
        ellipsize = TextUtils.TruncateAt.END
    }
    val line = panel(box, true)
    val what = hint("", line)
    val speed = hint("", line).apply { layoutParams = LinearLayout.LayoutParams(-2, -2) }
    val file = uploadBar(box, 4)
    val detail = hint("")
    val stop = button("Stop after current file", bottom) {}

    fun render() {
        val stopping = run.stopped.get()
        val view = run.view
        val waiting = run.waiting
        status.text = when {
            stopping -> STOPPING
            waiting != null || view == null -> waiting.orEmpty()
            else -> (if (review != null) "Checking " else "Uploading ") + "${view.index + 1} of ${view.total}"
        }
        detail.text = if (review != null) "Reading back originals. No files are uploaded or deleted." else if (stopping) "The file being uploaded is finished and checked first, so nothing is left " +
            "half-uploaded. The rest stays on the phone for the next upload."
        else "You can turn off the screen or leave Fotothiki. Completed uploads stay on storage."
        if (stopping && stop.isEnabled) {
            stop.isEnabled = false
            stop.text = "Stopping…"
            stop.setTextColor(OFF_TEXT)
            (stop.background as GradientDrawable).setStroke(dp(1), OFF_LINE)
        }
        live.visibility = if (view == null) View.GONE else View.VISIBLE
        if (view == null) return
        overall.progress = if (view.total > 0) (view.index * 1000L / view.total).toInt() else 0
        counts.text = "${view.verified} verified · ${view.duplicates} duplicates · ${view.failed} failed"
        left.text = if (stopping) "No new file will be started" else view.secondsLeft?.let(::timeLeft).orEmpty()
        box.visibility = if (view.name.isEmpty() || waiting != null) View.GONE else View.VISIBLE
        name.text = view.name
        val bytes = " · ${mb(view.done)} of ${mb(view.size)} MB"
        what.text = when (view.step) {
            "sending" -> "Sending$bytes"
            "checking" -> "Checking storage$bytes"
            else -> "Preparing"
        }
        speed.text = view.speed?.let(::speedText).orEmpty()
        file.progress = if (view.step != "preparing" && view.size > 0) (view.done * 1000 / view.size).toInt() else 0
    }
    stop.setOnClickListener {
        run.stopped.set(true)
        render()
        // The service updates its notification at once.
        runCatching { startService(Intent(this, CameraService::class.java).setAction("stop")) }
    }
    render()
    status.post(object : Runnable {
        override fun run() {
            if (isDestroyed || !status.isAttachedToWindow) return
            val result = run.report
            if (result == null) {
                render()
                status.postDelayed(this, 250)
                return
            }
            live.visibility = View.GONE
            bottom.removeAllViews()
            status.text = result
            if (review != null) {
                detail.text = "Only matches from this check will count. Nothing was deleted."
                button("Review checked photos", primary = true) { phoneGallery(review) }
                return
            }
            button("View phone photos") { cameraAccess("gallery") }
            detail.text = "Only verified files were newly uploaded and checked. Review skipped or failed files before freeing space."
            button("View albums") { viewerHome(true) }
        }
    })
}
