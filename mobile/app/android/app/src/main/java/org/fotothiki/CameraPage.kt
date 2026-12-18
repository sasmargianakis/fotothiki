package org.fotothiki

import android.Manifest.permission.ACCESS_MEDIA_LOCATION
import android.app.AlertDialog
import android.app.DatePickerDialog
import java.util.Calendar
import java.text.DateFormat
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import java.util.concurrent.atomic.AtomicBoolean

internal const val CAMERA_ACCESS = 74
internal const val CAMERA_PICK = 75

internal fun MainActivity.cameraPage() {
    page("Camera uploads", { viewerSettings() })
    hint("DCIM/Camera → Mobile/dd-mm-YYYY")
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

private fun MainActivity.cameraAccess(action: String) {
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

internal fun MainActivity.cameraRun(picked: List<Uri>?) {
    val options = cameraOptions()
    options.blocked(this)?.let { message(it); return }
    val stopped = AtomicBoolean()
    val stop: Action = { stopped.set(true); cameraPage() }
    page("Camera uploads", stop)
    val status = heading("Checking camera photos…")
    val detail = hint("Keep Fotothiki open. Completed uploads stay on storage.")
    button("Stop after current file", bottom, action = stop)
    work({
        if (!cameraBusy.compareAndSet(false, true)) return@work "Another camera upload is running."
        try {
            val batch = module("phone_camera").callAttr("CameraBatch", applicationContext)!!
            try {
                val report = uploadCamera(batch, options, picked, { stopped.get() || isDestroyed }) {
                    runOnUiThread { if (!stopped.get() && !isDestroyed) status.text = it }
                }
                cameraPrefs.edit().putString("report", report.summary).apply()
                report.summary
            } finally { batch.callAttr("close") }
        } finally { cameraBusy.set(false) }
    }, { status.text = "Could not scan. Check file access and storage, then try again." }) {
        bottom.removeAllViews()
        status.text = it
        detail.text = "Only verified files were newly uploaded and checked. Review skipped or failed files before freeing space."
        button("View albums") { viewerHome(true) }
    }
}
