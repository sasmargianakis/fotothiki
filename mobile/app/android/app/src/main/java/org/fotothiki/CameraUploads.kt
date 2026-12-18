package org.fotothiki

import android.Manifest.permission.*
import android.content.ContentUris
import android.content.Context
import android.content.pm.PackageManager
import android.media.ExifInterface
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.BatteryManager
import android.os.Build
import android.provider.MediaStore
import android.provider.MediaStore.MediaColumns as Columns
import com.chaquo.python.PyObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Locale

internal val Context.cameraPrefs get() = getSharedPreferences("camera-uploads", Context.MODE_PRIVATE)

internal data class CameraOptions(val wifi: Boolean, val charging: Boolean, val videos: Boolean,
                                  val raw: Boolean, val since: Long = 0) {
    fun permissions() = buildList {
        if (Build.VERSION.SDK_INT >= 33) {
            add(READ_MEDIA_IMAGES)
            if (videos) add(READ_MEDIA_VIDEO)
        } else add(READ_EXTERNAL_STORAGE)
        add(ACCESS_MEDIA_LOCATION)
    }

    fun allowed(context: Context) = permissions().all {
        context.checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED
    }

    fun blocked(context: Context): String? {
        val cm = context.getSystemService(ConnectivityManager::class.java)
        val caps = cm.getNetworkCapabilities(cm.activeNetwork) ?: return "Waiting for a connection."
        if (wifi && !caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) return "Waiting for Wi-Fi."
        if (charging && !context.getSystemService(BatteryManager::class.java).isCharging)
            return "Waiting for charging."
        return null
    }
}

internal fun Context.cameraOptions(auto: Boolean = false) = with(cameraPrefs) {
    CameraOptions(getBoolean("wifi", true), getBoolean("charging", false),
        getBoolean("videos", false), getBoolean("raw", false),
        if (auto) getLong("since", Long.MAX_VALUE) else 0L)
}

private data class CameraItem(val uri: Uri, val name: String, val date: Long,
                              val bytes: Long, val key: String, val fallback: Long) {
    fun captured(file: File): Long {
        if (date > 0) return date
        val exif = runCatching {
            val value = ExifInterface(file).getAttribute(ExifInterface.TAG_DATETIME_ORIGINAL)
            value?.let { SimpleDateFormat("yyyy:MM:dd HH:mm:ss", Locale.US).apply {
                isLenient = false
            }.parse(it)?.time }
        }.getOrNull()
        return exif ?: fallback.takeIf { it > 0 } ?: System.currentTimeMillis()
    }
}

private fun Context.scanCamera(options: CameraOptions): List<CameraItem> {
    val items = mutableListOf<CameraItem>()
    val tables = mutableListOf(MediaStore.Images.Media.EXTERNAL_CONTENT_URI)
    if (options.videos) tables.add(MediaStore.Video.Media.EXTERNAL_CONTENT_URI)
    val version = MediaStore.getVersion(this)
    val fields = mutableListOf(Columns._ID, Columns.DISPLAY_NAME, Columns.DATE_TAKEN,
        Columns.DATE_ADDED, Columns.SIZE, Columns.DATE_MODIFIED)
    if (Build.VERSION.SDK_INT >= 30) fields.add(Columns.GENERATION_MODIFIED)
    for (table in tables) {
        val where = "${Columns.RELATIVE_PATH} LIKE ? AND ${Columns.IS_PENDING}=0" +
            if (Build.VERSION.SDK_INT >= 30) " AND ${Columns.IS_TRASHED}=0" else ""
        requireNotNull(contentResolver.query(table, fields.toTypedArray(), where,
            arrayOf("DCIM/Camera/%"), "${Columns.DATE_ADDED} ASC")).use { cursor ->
            while (cursor.moveToNext()) {
                val taken = cursor.getLong(2).takeIf { it > 0 } ?: cursor.getLong(3) * 1000
                if (taken < options.since) continue
                val uri = ContentUris.withAppendedId(table, cursor.getLong(0))
                val size = cursor.getLong(4)
                val generation = if (Build.VERSION.SDK_INT >= 30) cursor.getLong(6) else 0
                val key = "$version|$uri|$generation|$size|${cursor.getLong(5)}|$taken"
                items += CameraItem(uri, cursor.getString(1).orEmpty(), cursor.getLong(2), size, key, taken)
            }
        }
    }
    return items
}

private fun Context.pickedItem(uri: Uri): CameraItem {
    require(uri.scheme == "content")
    val media = if (uri.authority == MediaStore.AUTHORITY) uri else
        runCatching { MediaStore.getMediaUri(this, uri) }.getOrNull()
    val fields = mutableListOf(Columns.DISPLAY_NAME, Columns.SIZE)
    if (media != null) fields.addAll(listOf(Columns.DATE_TAKEN, Columns.DATE_ADDED))
    requireNotNull(contentResolver.query(media ?: uri, fields.toTypedArray(), null, null, null)).use {
        check(it.moveToFirst())
        val taken = if (media != null) it.getLong(2) else 0
        return CameraItem(media ?: uri, requireNotNull(it.getString(0)), taken, it.getLong(1), "",
            if (media != null) it.getLong(3)*1000 else 0)
    }
}

private val rawTypes = setOf("dng","arw","cr2","cr3","nef","raf","orf","rw2","pef","srw")
private val videoTypes = setOf("mp4","mov","m4v","webm","3gp","mkv")

internal data class UploadReport(val verified: Int, val duplicates: Int, val failed: Int,
                                 val excluded: Int, val remaining: Int, val paused: String) {
    val idle get() = verified == 0 && failed == 0 && remaining == 0 && paused.isEmpty()
    val summary get() = listOf(paused, "$verified verified · $duplicates duplicates · $failed failed",
        "$excluded excluded · $remaining remaining").filter(String::isNotEmpty).joinToString("\n")
}

/** Never write to a content URI. Keep only one staged original, separate from the viewer cache. */
internal fun Context.uploadCamera(batch: PyObject, options: CameraOptions, picked: List<Uri>?,
                                  stop: () -> Boolean, progress: (String) -> Unit): UploadReport {
    val items = if (picked == null) scanCamera(options) else emptyList()
    val total = picked?.size ?: items.size
    var verified = 0
    var duplicates = 0
    var failed = 0
    var excluded = 0
    var paused = ""
    val scratch = File(cacheDir, "camera-staging")
    scratch.mkdirs()
    scratch.listFiles()?.forEach { it.delete() }
    for (i in 0 until total) {
        if (stop()) { paused = "Stopped."; break }
        val blocked = options.blocked(this)
        if (blocked != null) { paused = blocked; break }
        try {
            val item = if (picked == null) items[i] else pickedItem(picked[i])
            val ext = item.name.substringAfterLast('.', "").lowercase()
            if ((!options.raw && ext in rawTypes) || (!options.videos && ext in videoTypes)) {
                excluded++
                continue
            }
            if (item.key.isNotEmpty() && batch.callAttr("known", item.key)!!.toBoolean()) {
                duplicates++
                continue
            }
            progress("Uploading ${i+1} of $total · $verified verified")
            require(ext.matches(Regex("[a-z0-9]{2,5}")))
            val local = File(scratch, "original.$ext")
            try {
                val uri = if (item.uri.authority == MediaStore.AUTHORITY)
                    MediaStore.setRequireOriginal(item.uri) else item.uri
                requireNotNull(contentResolver.openInputStream(uri)).use { input ->
                    local.outputStream().use { output -> input.copyTo(output) }
                }
                check(local.length() > 0 && (item.bytes <= 0 || local.length() == item.bytes))
                val date = item.captured(local)
                if (date < options.since) { excluded++; continue }
                if (stop() || options.blocked(this) != null) { paused = "Paused."; break }
                val result = batch.callAttr("upload", local.path, item.name, date / 1000.0, item.key)
                if (result.toString() == "verified") verified++ else duplicates++
            } finally { local.delete() }
        } catch (_: Exception) {
            failed++
        }
    }
    val remaining = total - verified - duplicates - failed - excluded
    return UploadReport(verified, duplicates, failed, excluded, remaining, paused)
}
