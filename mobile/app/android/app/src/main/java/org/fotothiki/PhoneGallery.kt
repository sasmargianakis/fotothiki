package org.fotothiki

import android.app.AlertDialog
import android.app.DatePickerDialog
import android.content.Intent
import android.net.Uri
import android.text.format.Formatter
import android.util.Size
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.*
import org.json.JSONObject
import java.text.DateFormat
import java.util.Calendar
import java.util.Date

private data class LocalPhoto(val item: CameraItem, val state: String, val at: Long, val review: String) {
    val verified get() = state == "verified"
    val recorded get() = state == "recorded" || state == "duplicate"
    val waiting get() = state == "waiting"
    val failed get() = !verified && !recorded && !waiting && state != "excluded"
    val mark get() = when {
        verified -> "✓"
        recorded -> "≈"
        waiting -> "•"
        failed -> "!"
        else -> "–"
    }
    fun explanation() = when (state) {
        "verified" -> "Matched the stored original"
        "recorded", "duplicate" -> "Upload or duplicate recorded. Recheck the original before removing this file."
        "waiting" -> "No upload recorded for this file."
        "excluded" -> "Uploads off for this folder or format."
        "unsupported" -> "Unsupported file format."
        "missing" -> "No matching original in the library."
        "mismatch" -> "Stored copy missing or different."
        "unreadable" -> "Could not read the phone original."
        "denied" -> "Access denied."
        "invalid" -> "Check the filename, format or library."
        else -> "Could not reach or verify storage."
    }
}

private fun MainActivity.phoneSize(items: List<LocalPhoto>) =
    Formatter.formatFileSize(this, items.sumOf { it.item.bytes.coerceAtLeast(0) })

internal fun MainActivity.phoneFolders(fromGallery: Boolean = false) {
    page("Phone folders", { if (fromGallery) phoneGallery() else cameraPage() })
    hint("Enabled folders are included in Scan and upload and in automatic scans. Changing this never removes files.")
    work({
        scanCamera(cameraOptions(), true).groupingBy { it.folder }.eachCount().toSortedMap()
    }) { folders ->
        if (folders.isEmpty()) hint("No accessible folders.")
        for ((path, count) in folders) {
            val check = CheckBox(this).apply {
                text = "${path.ifEmpty { "Other" }}  ·  $count"
                isChecked = folderEnabled(path)
                setOnCheckedChangeListener { _, enabled ->
                    cameraPrefs.edit().putBoolean("folder:$path", enabled).apply()
                }
            }
            place(check, body, dp(54))
        }
        button("Upload settings") { cameraPage() }
    }
}

private fun MainActivity.localPhotos(): List<LocalPhoto> {
    val options = cameraOptions()
    val batch = module("phone_camera").callAttr("CameraBatch", applicationContext)!!
    val rows = try { JSONObject(batch.callAttr("snapshot").toString()) } finally { batch.callAttr("close") }
    return scanCamera(options, true).sortedByDescending { it.fallback }.map { item ->
        val row = rows.optJSONArray(item.key)
        val ext = item.name.substringAfterLast('.', "").lowercase()
        val state = row?.getString(0) ?: when {
            !folderEnabled(item.folder) || (!options.raw && ext in rawTypes) -> "excluded"
            ext !in rawTypes && ext !in videoTypes && ext !in setOf("jpg","jpeg","png","tif","tiff","webp") -> "unsupported"
            else -> "waiting"
        }
        LocalPhoto(item, state, (row?.getLong(1) ?: 0L) * 1000, row?.getString(2).orEmpty())
    }
}

private fun MainActivity.chooseReview(photos: List<LocalPhoto>) {
    fun confirm(before: Long) {
        val scope = photos.filter { it.item.fallback in 1 until before }
        if (scope.isEmpty()) return message("No dated files in this range.")
        AlertDialog.Builder(this).setTitle("Check ${scope.size} files?")
            .setMessage("Includes all visible folders, even those with uploads off. Reading back originals may use " +
                "${phoneSize(scope)} of data. Nothing will be uploaded or deleted.")
            .setPositiveButton("Check originals") { _, _ ->
                cameraRun(null, PhoneReview(before))
            }.setNegativeButton("Cancel", null).show()
    }
    AlertDialog.Builder(this).setTitle("Free up space · review files")
        .setItems(arrayOf("Older than 7 days", "Older than 30 days", "Older than 90 days", "Before a date…")) { _, choice ->
            val calendar = Calendar.getInstance()
            if (choice == 3) {
                DatePickerDialog(this, { _, y, m, d ->
                    calendar.clear()
                    calendar.set(y, m, d)
                    confirm(calendar.timeInMillis)
                }, calendar.get(Calendar.YEAR), calendar.get(Calendar.MONTH), calendar.get(Calendar.DAY_OF_MONTH)).show()
            } else {
                calendar.add(Calendar.DAY_OF_YEAR, -listOf(7, 30, 90)[choice])
                confirm(calendar.timeInMillis)
            }
        }.show()
}

internal fun MainActivity.phoneGallery(review: PhoneReview? = null) {
    var cancelSelection: (() -> Unit)? = null
    page(if (review == null) "Your albums" else "Free up space", {
        cancelSelection?.invoke() ?: if (review == null) viewerHome() else phoneGallery()
    })
    val list = ListView(this)
    (body.parent as ViewGroup).removeView(body)
    root.removeViewAt(1)
    root.addView(list, 1, LinearLayout.LayoutParams(-1, 0, 1f))
    list.addHeaderView(body, null, false)
    list.dividerHeight = 0
    val tabs = panel(body, true)
    for (tab in listOf("Folders", "Tags", "People", "Phone")) {
        button(tab, tabs, tab == "Phone") {
            if (tab == "Phone") cameraAccess("gallery") else AlbumBrowser(this, "", tab).show()
        }
    }
    val status = hint("Reading phone gallery…")
    list.adapter = ArrayAdapter<String>(this, android.R.layout.simple_list_item_1)
    work({ localPhotos() }, { status.text = "Could not read phone files. Check photo access and try again." }) { photos ->
        val day = DateFormat.getDateInstance(DateFormat.MEDIUM)
        val time = DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT)
        val verified = photos.filter { it.verified }
        val checked = photos.filter { it.verified || it.failed }.maxOfOrNull { it.at }?.takeIf { it > 0 }
        fun summary(title: String, items: List<LocalPhoto>) = "$title  ${items.size} · ${phoneSize(items)}"
        val selected = linkedSetOf<Uri>()
        val actions = panel(root, true)
        actions.visibility = View.GONE
        var currentRows: PhoneRows? = null
        fun clearSelection() {
            selected.clear()
            cancelSelection = null
            actions.visibility = View.GONE
            bottom.visibility = View.VISIBLE
            currentRows?.notifyDataSetChanged()
        }
        button("Cancel", actions) { clearSelection() }
        val remove = button("Delete", actions, danger = true) { deletePhoneFiles(selected.toList()) }
        fun toggle(uri: Uri) {
            if (!selected.remove(uri)) {
                if (selected.size >= 2000) return message("Select up to 2,000 files at once.")
                selected.add(uri)
            }
            if (selected.isEmpty()) return clearSelection()
            cancelSelection = { clearSelection() }
            actions.visibility = View.VISIBLE
            bottom.visibility = View.GONE
            remove.text = "Delete from phone (${selected.size})"
        }
        fun display(items: List<LocalPhoto>) {
            cancelSelection?.invoke()
            val groups = items.groupBy { if (it.item.fallback > 0) day.format(Date(it.item.fallback)) else "Unknown date" }
            val width = columns()
            val rows = groups.flatMap { (date, files) ->
                listOf(date to emptyList<LocalPhoto>()) + files.chunked(width).map { "" to it }
            }
            currentRows = PhoneRows(this, rows, width, selected, ::toggle)
            list.adapter = currentRows
            list.setSelection(0)
        }
        if (review != null) {
            val matches = verified.filter { it.review == review.id && it.item.fallback in 1 until review.before }
            status.text = "Checked files older than " + time.format(Date(review.before))
            heading(summary("Matched this time", matches))
            hint("Only these files matched when checked. Tap for the time. Recheck if storage changed. " +
                "Long-press a thumbnail to select multiple files.")
            display(matches)
            button("Check again", bottom) { chooseReview(photos) }
            button("Done", bottom) { phoneGallery() }
        } else {
            status.text = summary("On phone", photos)
            heading(summary("✓ Verified", verified))
            val waiting = photos.filter { it.waiting }
            val failures = photos.filter { it.failed }
            val missing = photos.filter { it.waiting || it.failed || it.state == "excluded" }
            hint(summary("• Waiting", waiting) + "     " + summary("! Failed", failures))
            hint(summary("≈ Recorded", photos.filter { it.recorded }) + "     " +
                summary("– Excluded", photos.filter { it.state == "excluded" }))
            hint("Saved results · " + (checked?.let { "Last check " + time.format(Date(it)) } ?: "No checks yet") +
                ". Long-press to select multiple files.")
            val filters = panel(body, true)
            val choices = listOf("All" to photos, "Not uploaded" to missing, "Verified" to verified)
            fun select(index: Int) {
                filters.removeAllViews()
                choices.forEachIndexed { i, pair ->
                    button(pair.first, filters, i == index) { select(i) }
                }
                display(choices[index].second)
                if (choices[index].second.isEmpty()) message("No files in this view.")
            }
            select(0)
            button("Upload missing", bottom, true) { cameraAccess("scan") }
            button("Free up space", bottom) { chooseReview(photos) }
            button("Folders", bottom) { phoneFolders(fromGallery = true) }
        }
    }
}

private class PhoneRows(val host: MainActivity, val rows: List<Pair<String,List<LocalPhoto>>>, val columns: Int,
                        val selected: Set<Uri>, val toggle: (Uri) -> Unit) : BaseAdapter() {
    override fun getCount() = rows.size
    override fun getItem(i: Int) = rows[i]
    override fun getItemId(i: Int) = i.toLong()
    override fun isEnabled(position: Int) = false
    override fun getView(i: Int, recycled: View?, parent: ViewGroup): View = with(host) {
        val (date, photos) = rows[i]
        val row = LinearLayout(host)
        if (photos.isEmpty()) {
            label(date, row).setPadding(dp(14), dp(12), 0, dp(6))
        } else {
            val side = resources.displayMetrics.widthPixels / columns
            repeat(columns) { n ->
                val cell = FrameLayout(host)
                place(cell, row, side, 1)
                val photo = photos.getOrNull(n) ?: return@repeat
                val item = photo.item
                val image = ImageView(host).apply {
                    scaleType = ImageView.ScaleType.CENTER_CROP
                    setBackgroundColor(0xff303030.toInt())
                }
                cell.addView(image, FrameLayout.LayoutParams(-1,-1))
                cell.addView(TextView(host).apply {
                    text = " ${photo.mark} "
                    textSize = 17f
                    setTextColor(if (photo.verified) 0xff8fe4bf.toInt() else if (photo.failed) 0xffffb083.toInt() else -1)
                    setBackgroundColor(0xbb161616.toInt())
                }, FrameLayout.LayoutParams(-2,-2,Gravity.TOP or Gravity.END))
                cell.contentDescription = item.name + ". " + photo.explanation()
                val check = TextView(host).apply {
                    text = "✓"
                    gravity = Gravity.CENTER
                    textSize = 25f
                    setTextColor(-1)
                    setBackgroundColor(0x99116c58.toInt())
                }
                cell.addView(check, FrameLayout.LayoutParams(-1, -1))
                fun update() {
                    cell.isSelected = item.uri in selected
                    check.visibility = if (cell.isSelected) View.VISIBLE else View.GONE
                }
                update()
                cell.setOnLongClickListener { toggle(item.uri); update(); true }
                cell.setOnClickListener {
                    if (selected.isEmpty()) showLocal(photo) else { toggle(item.uri); update() }
                }
                val signal = android.os.CancellationSignal()
                image.addOnAttachStateChangeListener(object : View.OnAttachStateChangeListener {
                    override fun onViewDetachedFromWindow(v: View) = signal.cancel()
                    override fun onViewAttachedToWindow(v: View) {
                        work({
                            signal.throwIfCanceled()
                            contentResolver.loadThumbnail(item.uri, Size(side,side), signal)
                        }, { image.setImageResource(android.R.drawable.ic_menu_gallery) }) { bitmap ->
                            image.setImageBitmap(bitmap)
                        }
                    }
                })
            }
        }
        row
    }
}

private fun MainActivity.showLocal(photo: LocalPhoto) {
    val item = photo.item
    val uri = item.uri
    val type = contentResolver.getType(uri) ?: "image/*"
    val stamp = if (photo.at > 0) "\n" + DateFormat.getDateTimeInstance().format(Date(photo.at)) else ""
    fun send(action: String) {
        val intent = Intent(action).apply {
            if (action == Intent.ACTION_SEND) {
                this.type = type
                putExtra(Intent.EXTRA_STREAM, uri)
            } else setDataAndType(uri, type)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        runCatching { startActivity(Intent.createChooser(intent, item.name)) }.onFailure { message("No app available.") }
    }
    AlertDialog.Builder(this)
        .setTitle(item.name + "\n" + item.folder + "\n" + photo.explanation() + stamp)
        .setItems(arrayOf("Open", "Share", "Delete from phone…")) { _, action ->
            when (action) {
                0 -> send(Intent.ACTION_VIEW)
                1 -> send(Intent.ACTION_SEND)
                2 -> deletePhoneFiles(listOf(uri))
            }
        }.setNegativeButton("Close", null).show()
}

internal const val PHONE_DELETE = 76

private fun MainActivity.deletePhoneFiles(files: List<Uri>) {
    if (files.isEmpty()) return
    if (android.os.Build.VERSION.SDK_INT >= 30) {
        try {
            val consent = android.provider.MediaStore.createDeleteRequest(contentResolver, files)
            startIntentSenderForResult(consent.intentSender, PHONE_DELETE, null, 0, 0, 0)
        } catch (e: Exception) {
            message("Could not request deletion. Check photo access and try again.")
        }
    } else {
        AlertDialog.Builder(this).setTitle("Delete from phone?")
            .setMessage("Permanently remove ${files.size} selected file(s) from all gallery apps? These may be your only copies.")
            .setPositiveButton("Delete") { _, _ -> deleteLegacyFiles(files) }
            .setNegativeButton("Cancel", null).show()
    }
}

// Android 10 can grant write access only one item at a time.
internal fun MainActivity.deleteLegacyFiles(files: List<Uri>, retry: Boolean = false) {
    work({
        var consent: Pair<List<Uri>, android.app.PendingIntent>? = null
        for ((index, uri) in files.withIndex()) {
            try {
                contentResolver.delete(uri, null, null)
            } catch (e: android.app.RecoverableSecurityException) {
                if (retry && index == 0) throw e
                consent = files.drop(index) to e.userAction.actionIntent
                break
            }
        }
        consent
    }, {
        phoneGallery()
        message("Deletion stopped. Check photo access and try again.")
    }) { consent ->
        if (consent == null) phoneGallery()
        else try {
            pendingPhoneDelete = consent.first
            startIntentSenderForResult(consent.second.intentSender, PHONE_DELETE, null, 0, 0, 0)
        } catch (e: Exception) {
            pendingPhoneDelete = null
            phoneGallery()
            message("Could not request deletion.")
        }
    }
}
