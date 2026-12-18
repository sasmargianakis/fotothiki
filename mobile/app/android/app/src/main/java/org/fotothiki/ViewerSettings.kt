package org.fotothiki

import android.app.AlertDialog
import android.text.InputType
import android.widget.EditText
import org.json.JSONObject

private const val GB = 1_000_000_000L

internal class DownloadProgress(private val host: MainActivity, private val update: (Int) -> Unit) {
    @Volatile var stopped = false
    fun advance(number: Int): Boolean {
        if (stopped || host.isDestroyed) return false
        if (number == 1 || number % 5 == 0) host.runOnUiThread { if (!stopped) update(number) }
        return true
    }
}

internal fun MainActivity.viewerBulk(folder: String?, resume: Action) {
    val title = if (folder == null) "All thumbnails" else "Save album offline"
    page(title,resume)
    heading(folder ?: "Download every thumbnail")
    hint("Keep copies outside the cache limit. Completed downloads survive interruptions. Repeat to finish.")
    if (folder != null) hint("Includes thumbnails and viewing copies in every subfolder.")
    button("Download",primary = true) {
        lateinit var progress: DownloadProgress
        val stop: Action = { progress.stopped = true; resume() }
        page(title,stop)
        val count = heading("Starting…")
        progress = DownloadProgress(this) { count.text = "Photo $it" }
        button("Stop",bottom,action=stop)
        work({ viewer.callAttr("bulk",folder,progress) }, {
            count.text = "Download paused"
            hint("Check Wi-Fi, storage space and whether previews are ready. Completed copies were kept.")
            button("Retry") { viewerBulk(folder,resume) }
        }) { resume(); message("Saved offline.") }
    }
}

internal fun MainActivity.viewerSettings() {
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
