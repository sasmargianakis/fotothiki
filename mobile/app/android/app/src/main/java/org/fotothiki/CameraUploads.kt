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

internal data class CameraItem(val uri: Uri, val name: String, val date: Long,
                              val bytes: Long, val key: String, val fallback: Long, val folder: String = "") {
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

internal fun Context.folderEnabled(folder: String) =
    cameraPrefs.getBoolean("folder:$folder", folder.startsWith("DCIM/Camera/", ignoreCase = true))

internal data class PhoneReview(val before: Long, val id: String = java.util.UUID.randomUUID().toString())

internal fun Context.scanCamera(options: CameraOptions, allFolders: Boolean = false): List<CameraItem> {
    val items = mutableListOf<CameraItem>()
    val tables = mutableListOf(MediaStore.Images.Media.EXTERNAL_CONTENT_URI)
    if (options.videos) tables.add(MediaStore.Video.Media.EXTERNAL_CONTENT_URI)
    val version = MediaStore.getVersion(this)
    val fields = mutableListOf(Columns._ID, Columns.DISPLAY_NAME, Columns.DATE_TAKEN,
        Columns.DATE_ADDED, Columns.SIZE, Columns.DATE_MODIFIED)
    if (Build.VERSION.SDK_INT >= 30) fields.add(Columns.GENERATION_MODIFIED)
    fields.add(Columns.RELATIVE_PATH)
    for (table in tables) {
        val where = "${Columns.IS_PENDING}=0" +
            if (Build.VERSION.SDK_INT >= 30) " AND ${Columns.IS_TRASHED}=0" else ""
        requireNotNull(contentResolver.query(table, fields.toTypedArray(), where,
            null, "${Columns.DATE_ADDED} ASC")).use { cursor ->
            while (cursor.moveToNext()) {
                val folder = cursor.getString(fields.lastIndex).orEmpty()
                if (!allFolders && !folderEnabled(folder)) continue
                val taken = cursor.getLong(2).takeIf { it > 0 } ?: cursor.getLong(3) * 1000
                if (taken < options.since) continue
                val uri = ContentUris.withAppendedId(table, cursor.getLong(0))
                val size = cursor.getLong(4)
                val generation = if (Build.VERSION.SDK_INT >= 30) cursor.getLong(6) else 0
                val key = "$version|$uri|$generation|$size|${cursor.getLong(5)}|$taken"
                items += CameraItem(uri, cursor.getString(1).orEmpty(), cursor.getLong(2), size, key, taken, folder)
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

internal val rawTypes = setOf("dng","arw","cr2","cr3","nef","raf","orf","rw2","pef","srw")
internal val videoTypes = setOf("mp4","mov","m4v","webm","3gp","mkv")

internal data class UploadReport(val verified: Int, val duplicates: Int, val failed: Int,
                                 val excluded: Int, val remaining: Int, val paused: String, val errors: List<String>) {
    val idle get() = verified == 0 && failed == 0 && remaining == 0 && paused.isEmpty()
    val summary get() = listOf(paused, "$verified verified · $duplicates duplicates · $failed failed",
        "$excluded excluded · $remaining remaining").plus(errors).filter(String::isNotEmpty).joinToString("\n")
}

/** Where a manual upload is: files before [index] are done, [name] is the file in hand and [step] what
 *  is happening to it ("preparing", "sending" or "checking"), [done] of [size] bytes, [speed] in bytes a second. */
internal data class UploadView(val index: Int, val total: Int, val verified: Int = 0, val duplicates: Int = 0,
                               val failed: Int = 0, val secondsLeft: Long? = null, val name: String = "",
                               val step: String = "", val done: Long = 0, val size: Long = 0,
                               val speed: Double? = null)

/** Python calls [step] from the upload thread, about once per MiB. The speed is the average of the step. */
internal class UploadSteps(private val changed: (String, Long, Long, Double?) -> Unit) {
    private var current = ""
    private var base = 0L
    private var start = 0L

    fun step(name: String, done: Long, total: Long) {
        val now = android.os.SystemClock.elapsedRealtime()
        if (name != current) {
            current = name
            base = done
            start = now
        }
        val time = now - start
        changed(name, done, total, if (time >= 300 && done > base) (done - base) * 1000.0 / time else null)
    }
}

/** Never write to a content URI. Keep only one staged original, separate from the viewer cache. */
internal fun Context.uploadCamera(batch: PyObject, options: CameraOptions, picked: List<Uri>?,
                                  stop: () -> Boolean, review: PhoneReview? = null, show: ((UploadView) -> Unit)? = null,
                                  progress: (String) -> Unit): UploadReport {
    val items = when {
        review != null -> scanCamera(options, true).filter { it.fallback in 1 until review.before }
        picked == null -> scanCamera(options)
        else -> emptyList()
    }
    val total = picked?.size ?: items.size
    var verified = 0
    var duplicates = 0
    var failed = 0
    var excluded = 0
    var paused = ""
    val scratch = File(cacheDir, "camera-staging")
    scratch.mkdirs()
    scratch.listFiles()?.forEach { it.delete() }
    val errors = mutableListOf<String>()
    fun leftOut(name: String): Boolean {
        val ext = name.substringAfterLast('.', "").lowercase()
        return (!options.raw && ext in rawTypes) || (!options.videos && ext in videoTypes)
    }
    var view = UploadView(0, total)
    fun update(next: UploadView) {
        view = next
        show?.invoke(next)
    }
    val steps = show?.let {
        UploadSteps { step, done, size, speed -> update(view.copy(step = step, done = done, size = size, speed = speed)) }
    }
    // For the time left: bytes still to send from each file on, and how long the uploaded ones took.
    val toSend = if (show == null || picked != null || review != null) null else LongArray(total + 1).also {
        for (i in total - 1 downTo 0) {
            val item = items[i]
            val skipped = leftOut(item.name) || (item.key.isNotEmpty() &&
                runCatching { batch.callAttr("known", item.key)!!.toBoolean() }.getOrDefault(false))
            it[i] = it[i+1] + if (skipped) 0L else item.bytes
        }
    }
    var timed = 0
    var timedBytes = 0L
    var timedMillis = 0L
    fun secondsLeft(from: Int): Long? {
        if (timed < 3 || timedBytes <= 0) return null
        // Picked files have no size until they are opened: take them as the average so far.
        val bytes = toSend?.get(from) ?: (total - from) * (timedBytes / timed)
        return (bytes.toDouble() * timedMillis / timedBytes / 1000).toLong()
    }
    fun ready(): Boolean {
        val deadline = android.os.SystemClock.elapsedRealtime() + 120_000
        var waiting = false
        while (!stop()) {
            val reason = options.blocked(this) ?: return true
            if (reason == "Waiting for charging." || android.os.SystemClock.elapsedRealtime() >= deadline) {
                paused = reason
                return false
            }
            if (!waiting) {
                progress("${reason.removeSuffix(".")} · Retrying for up to 2 minutes")
                batch.callAttr("disconnect")
                waiting = true
            }
            Thread.sleep(1000)
        }
        paused = "Stopped."
        return false
    }
    for (i in 0 until total) {
        if (!ready()) break
        update(view.copy(index = i, verified = verified, duplicates = duplicates, failed = failed,
            secondsLeft = secondsLeft(i)))
        var label = "File ${i+1}"
        var reason = "Couldn’t read the original."
        val mediaKey = items.getOrNull(i)?.key.orEmpty()
        try {
            val item = if (picked == null) items[i] else pickedItem(picked[i])
            label = item.name.replace(Regex("[\\p{Cntrl}]"), " ").take(120)
            val ext = item.name.substringAfterLast('.', "").lowercase()
            if (review == null && leftOut(item.name)) {
                excluded++
                continue
            }
            if (review == null && item.key.isNotEmpty() && batch.callAttr("known", item.key)!!.toBoolean()) {
                duplicates++
                continue
            }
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
                if (!ready()) break
                val length = local.length()
                var spent = 0L
                fun attempt(): String {
                    update(view.copy(name = label, step = "preparing", done = 0, size = length, speed = null))
                    val start = android.os.SystemClock.elapsedRealtime()
                    val answer = if (review != null)
                        batch.callAttr("check_original", local.path, item.key, review.id, steps).toString()
                    else batch.callAttr("attempt", local.path, item.name, date / 1000.0, item.key, steps).toString()
                    spent += android.os.SystemClock.elapsedRealtime() - start
                    return answer
                }
                reason = if (review != null) "Couldn’t check storage." else "Couldn’t upload to storage."
                var result = attempt()
                if (result == "storage" || result == "timeout") {
                    Thread.sleep(1000)
                    if (!ready()) break
                    result = attempt()
                }
                when (result) {
                    "verified" -> {
                        verified++
                        timed++
                        timedBytes += length
                        timedMillis += spent
                    }
                    "duplicate" -> duplicates++
                    else -> {
                        failed++
                        if (review == null) batch.callAttr("remember", item.key, result)
                        val failure = when (result) {
                            "missing" -> "No matching original in the library."
                            "mismatch" -> "Couldn’t verify the stored copy."
                            "timeout" -> "Storage timed out."
                            "denied" -> "Access denied."
                            "invalid" -> "Check file name, destination or library setup."
                            else -> reason
                        }
                        if (errors.size < 8) errors += "$label — $failure"
                        if (review != null && result == "storage") {
                            paused = "Storage unavailable. Check your connection and try again."
                            break
                        }
                    }
                }
            } finally { local.delete() }
        } catch (_: Exception) {
            failed++
            runCatching { batch.callAttr("remember", mediaKey, "unreadable") }
            if (errors.size < 8) errors += "$label — $reason"
        }
    }
    val remaining = total - verified - duplicates - failed - excluded
    return UploadReport(verified, duplicates, failed, excluded, remaining, paused, errors)
}
