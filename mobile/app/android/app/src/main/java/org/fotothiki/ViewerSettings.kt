package org.fotothiki

import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.text.InputType
import android.widget.EditText
import android.widget.ProgressBar
import org.json.JSONObject

private const val GB = 1_000_000_000L

internal fun MainActivity.viewerBulk(folder: String?, resume: Action) {
    val title = if (folder == null) "All thumbnails" else "Save album offline"
    bulkDownload?.let { showBulk(it, resume); return }
    page(title,resume)
    heading(folder ?: "Download every thumbnail")
    hint("Keep copies outside the cache limit. Completed downloads survive interruptions. Repeat to finish.")
    if (folder != null) hint("Includes thumbnails and viewing copies in every subfolder.")
    button("Download",primary = true) { startBulk(folder, resume) }
}

private fun MainActivity.startBulk(folder: String?, resume: Action) {
    val run = BulkDownload(viewer,folder)
    bulkDownload = run
    try {
        startForegroundService(Intent(this, BulkService::class.java))
    } catch (_: RuntimeException) {
        bulkDownload = null
        message("Could not start the download. Try again.")
        return
    }
    showBulk(run,resume)
    if (android.os.Build.VERSION.SDK_INT >= 33 &&
        checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
        requestPermissions(arrayOf(android.Manifest.permission.POST_NOTIFICATIONS), 1803)
}

internal fun MainActivity.showBulk(run: BulkDownload, resume: Action) {
    val title = if (run.folder == null) "All thumbnails" else "Save album offline"
    fun leave() { bulkDownload = null; resume() }
    fun ended(outcome: String) {
        page(title,{ leave() })
        heading(when (outcome) {
            "wifi" -> "Waiting for Wi-Fi"
            "partial" -> "Some previews are unavailable"
            else -> "Download paused"
        })
        hint(when (outcome) {
            "wifi" -> "Connect to Wi-Fi or turn off Wi-Fi only for bulk downloads in Storage."
            "partial" -> "Skipped ${run.missing} missing, incomplete or unresolved previews. Retry after the desktop publishes them."
            "offline" -> "Could not reconnect. Check your connection and retry."
            "login" -> "Check your storage login."
            "space" -> "Free up space on the phone and retry."
            else -> "Check the connection and available storage."
        } + " Completed copies were kept.")
        button("Retry",primary = true) { bulkDownload = null; startBulk(run.folder,resume) }
    }
    run.outcome?.let { if (it != "done" && it != "stopped") { ended(it); return } }
    page(title,{ message("Stop the download to keep browsing.") })
    val count = heading("Starting…")
    val bar = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).also { place(it, body, dp(8), gap = 4) }
    val left = hint("")
    hint("You can turn the screen off or switch apps. The download continues.")
    val stop = button("Stop",bottom) {}
    fun render() {
        val total = run.total
        val done = run.done
        count.text = if (total == 0) "Starting…" else "Photo ${minOf(done + 1,total)} of $total"
        bar.max = maxOf(total,1)
        bar.progress = done
        bar.isIndeterminate = total == 0
        left.text = if (total == 0) "" else "%d%% · %,d photos left".format(done * 100L / total, total - done)
        if (run.retrySeconds > 0) left.text = "Reconnecting in ${run.retrySeconds}s…"
        if (run.stopped.get()) {
            stop.isEnabled = false
            stop.text = "Stopping…"
            left.text = "The current photo finishes first."
        }
    }
    stop.setOnClickListener {
        run.stopped.set(true)
        render()
        runCatching { startService(Intent(this, BulkService::class.java).setAction("stop")) }
    }
    render()
    run.listener = listener@{
        // Another page was drawn since, or the activity went: this one is no longer shown.
        if (isDestroyed || !count.isAttachedToWindow) {
            if (run.listener != null) run.listener = null
            return@listener
        }
        when (val outcome = run.outcome) {
            null -> render()
            "done" -> { leave(); message("Saved offline.") }
            "stopped" -> leave()
            else -> ended(outcome)
        }
    }
    if (run.outcome != null) run.listener?.invoke()
}

internal fun MainActivity.viewerSettings() {
    val run = bulkDownload
    if (run != null && run.outcome == null) { showBulk(run) { viewerSettings() }; return }
    page("Storage & cache", { viewerHome() })
    hint("Checking usage…")
    work({ JSONObject(viewer.callAttr("storage_info").toString()) }) { info ->
        body.removeAllViews()
        val limit = info.getLong("limit")
        val wifi = info.getBoolean("wifi")
        button("Camera uploads") { cameraPage() }
        editingControls(info.getJSONArray("pending").strings())
        if (info.getInt("drafts") > 0) {
            hint("Pending edits · " + info.getInt("drafts") + " · " + sizeText(info.getLong("draft_bytes")) +
                "\n" + info.getJSONArray("draft_paths").strings().take(3).joinToString("\n"))
            if (viewerEditing) button("Retry edit sync") { sendEdits(null) { viewerSettings() } }
        }
        fun change(operation: String, vararg args: Any) {
            work({ viewer.callAttr(operation,*args) }) {
                thumbnails.evictAll()
                viewerSettings()
            }
        }
        fun confirm(title: String, action: Action) {
            AlertDialog.Builder(this).setTitle(title).setMessage(
                "Your catalogue and photos on storage will stay unchanged."
            ).setNegativeButton("Cancel",null).setPositiveButton("Continue") { _,_ -> action() }.show()
        }
        heading("${sizeText(info.getLong("cached"))} of ${limit/GB} GB")
        hint("Older previews are cleared first.")
        for ((key,name) in listOf("thumbs" to "Thumbnails","displays" to "Viewing copies","editing" to "Editing files"))
            row(name,sizeText(info.getLong(key)))
        button("Cache limit · ${limit/GB} GB") {
            val limits = listOf(1,5,10,25,50)
            val labels = limits.map { "$it GB" } + "Custom…"
            AlertDialog.Builder(this).setTitle("Cache limit").setItems(labels.toTypedArray()) { _, i ->
                if (i < limits.size) change("configure",limits[i]*GB,wifi)
                else {
                    val entry = EditText(this).apply { inputType = InputType.TYPE_CLASS_NUMBER }
                    AlertDialog.Builder(this).setTitle("Limit in GB").setView(entry)
                        .setNegativeButton("Cancel",null).setPositiveButton("Set") { _,_ ->
                            val n = entry.text.toString().toIntOrNull()
                            if (n == null || n < 1) message("Enter a positive whole number.")
                            else change("configure",n*GB,wifi)
                        }.show()
                }
            }.show()
        }
        button("Clear cache") { confirm("Clear temporary files?") { change("clear") } }
        heading("Offline · ${sizeText(info.getLong("offline"))}")
        hint("Offline copies are separate from the cache. Uninstalling the app removes them.")
        button("Wi-Fi only for bulk downloads · " + if (wifi) "On" else "Off") {
            change("configure",limit,!wifi)
        }
        button("Download all thumbnails") { viewerBulk(null) { viewerSettings() } }
        val groups = info.getJSONArray("groups").strings()
        if (groups.isNotEmpty()) button("Manage offline copies · ${groups.size}") {
            val names = groups.map { if (it == "all-thumbnails") "All thumbnails" else it.substringAfter(':') }
            AlertDialog.Builder(this).setTitle("Remove offline copies").setItems(names.toTypedArray()) { _, i ->
                confirm("Remove offline copies for ${names[i]}?") { change("remove",groups[i]) }
            }.show()
        }
        button("About and licences") { about() }
        hint("Fotothiki $version".trim())
        button("Storage connection",bottom) {
            work({ viewer.callAttr("editing",false) }) { viewerEditing = false; viewerSetup(saved = true) }
        }
    }
}
