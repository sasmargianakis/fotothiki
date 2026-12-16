package org.fotothiki

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.Settings
import android.widget.ProgressBar
import java.io.File

// Where the library lives (mockups/mobile.html, section 24): the shared folder Pictures/Fotothiki, which stays when
// the app is removed, once the owner allows All files access; or, if they choose, the app's private folder.
// The choice is the preference "place": SHARED or PRIVATE. Nothing opens the library (phone.start, storage sync)
// before it is made, and a library in Pictures/Fotothiki is not opened while access is turned off.

const val SHARED = "shared"
const val PRIVATE = "private"
const val SHARED_NAME = "Pictures/Fotothiki"

val MainActivity.privateLibrary get() = File(filesDir, "Pictures/Photos")
@Suppress("DEPRECATION")  // a real path is what the unchanged Python code needs; All files access allows it
val MainActivity.sharedLibrary get() = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_PICTURES), "Fotothiki")
val MainActivity.place: String? get() = prefs.getString("place", null)
fun MainActivity.libraryDir(): File = if (place == SHARED) sharedLibrary else privateLibrary
fun MainActivity.libraryName() = if (place == SHARED) SHARED_NAME else "Inside the app"

fun MainActivity.hasAccess(): Boolean =
    if (Build.VERSION.SDK_INT >= 30) Environment.isExternalStorageManager()
    else checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED

/** Opens Android's switch for All files access (on Android 10, its question). [MainActivity.onResume] carries on. */
fun MainActivity.askAccess() {
    waitingForAccess = true
    if (Build.VERSION.SDK_INT >= 30) {
        runCatching {
            startActivity(Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:$packageName")))
        }.onFailure { startActivity(Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION)) }
    } else requestPermissions(arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE), ACCESS_REQUEST)
}
const val ACCESS_REQUEST = 2

/** Tells Android's media index about photos put into Pictures/Fotothiki, so that the gallery shows them: files
 *  renamed into place (a move, an added photo on Android 10) are not indexed by themselves. Hidden folders (edits,
 *  the holding folder) are left out. */
fun MainActivity.index(paths: List<String>) {
    if (place != SHARED || paths.isEmpty()) return
    android.media.MediaScannerConnection.scanFile(applicationContext, paths.toTypedArray(), null, null)
}

fun MainActivity.indexAll() = Thread {
    index(sharedLibrary.walkTopDown().onEnter { it == sharedLibrary || !it.name.startsWith(".") }
        .filter { it.isFile && !it.name.startsWith(".") }.map { it.path }.toList())
}.start()

/** True when the library can be opened now; otherwise a place screen is showing. */
fun MainActivity.placeReady(): Boolean = when (place) {
    PRIVATE -> true
    SHARED -> if (hasAccess()) true else { paused(); false }
    else -> { if (hasAccess()) afterAccess() else wherePage(); false }
}

private fun MainActivity.choose(where: String, local: Boolean = false) {
    prefs.edit().putString("place", where).apply { if (local) putBoolean("local", true) }.commit()
    recreate()
}

fun MainActivity.wherePage() {
    page("Fotothiki")
    heading("Your library: $SHARED_NAME")
    label("A normal folder on this phone. It stays when Fotothiki is removed, and your gallery app shows its photos.")
    row("Fotothiki needs All files access", "To keep your edits, tags and the holding folder next to the photos. " +
        if (Build.VERSION.SDK_INT >= 30) "Android shows a switch; turn it on, then come back." else "Android asks you to allow it.")
    row("Fotothiki reads and changes only $SHARED_NAME", "Exports still go to Pictures/Exports.")
    button("Allow in Settings…", primary = true) { if (hasAccess()) afterAccess() else askAccess() }
    button("Keep the library inside the app") { choose(PRIVATE) }
    hint("Inside the app, removing Fotothiki also removes the library and its edits.")
}

/** Access is there: move a library kept inside the app, offer one already in Pictures/Fotothiki, or start there. */
fun MainActivity.afterAccess() {
    page("Fotothiki")
    hint("Looking at $SHARED_NAME…")
    Thread {
        val result = runCatching {
            val place = module("phone_place")
            place.callAttr("drop_staging", sharedLibrary.path, filesDir.path)
            val here = place.callAttr("holds_files", privateLibrary.path).toBoolean()
            // A move creates its destination. On a fresh install it must exist before finish runs.
            if (!here && !sharedLibrary.isDirectory) check(sharedLibrary.mkdirs())
            Triple(here, place.callAttr("holds_files", sharedLibrary.path).toBoolean(),
                place.callAttr("count_photos", if (here) privateLibrary.path else sharedLibrary.path).toInt())
        }
        runOnUiThread {
            if (isDestroyed) return@runOnUiThread
            result.fold({ (here, there, count) ->
                when {
                    here && there -> bothPage()
                    here -> movePage(count)
                    there -> reusePage(count)
                    else -> choose(SHARED)
                }
            }) { message("Could not read $SHARED_NAME."); wherePage() }
        }
    }.start()
}

private fun MainActivity.bothPage() {
    page("Fotothiki")
    heading("$SHARED_NAME already holds files")
    label("Your library stays inside the app, as it is. Nothing was copied or changed.")
    hint("To move it there later, move or rename that folder with a file manager, then open Fotothiki again.")
    button("Keep the library inside the app", primary = true) { choose(PRIVATE) }
}

private fun MainActivity.reusePage(count: Int) {
    page("Fotothiki")
    heading("A library is already in $SHARED_NAME")
    label("${count.photos()}, with ${if (count == 1) "its" else "their"} edits and tags.")
    row("Use it", "Fotothiki opens it as it is. Nothing is copied or changed.")
    row("Storage sync starts off", "Set it up again to carry on with the same storage. Nothing is sent until you start.")
    button("Use this library", primary = true) { choose(SHARED, local = true); indexAll() }
    button("Start a new library inside the app") { choose(PRIVATE) }
}

/** Called by phone_place.move from its own thread. */
class MoveProgress(private val shown: (Int, Int, Long, Long) -> Unit) {
    @Volatile var stop = false
    fun step(done: Int, total: Int, bytesDone: Long, bytesTotal: Long) = shown(done, total, bytesDone, bytesTotal)
    fun cancelled() = stop
}

private fun gb(bytes: Long) = "%.1f".format(bytes / 1e9)

private fun MainActivity.movePage(count: Int) {
    page("Moving the library", previous = {})
    heading("Moving ${count.photos()} to $SHARED_NAME")
    val bar = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply { max = 1000 }
    place(bar, body)
    val counts = label("")
    row("Each photo and its edits are copied, then read back and checked.", "The copy inside the app is removed only after every file is checked.")
    row("Stop at any time", "The library stays inside the app until the move is complete.")
    val progress = MoveProgress { done, total, bytesDone, bytesTotal ->
        runOnUiThread {
            bar.progress = if (bytesTotal > 0) (bytesDone * 1000 / bytesTotal).toInt() else 0
            counts.text = "$done of $total · ${gb(bytesDone)} of ${gb(bytesTotal)} GB"
        }
    }
    val stop = button("Stop") { progress.stop = true; stopping() }
    stopButton = stop
    Thread {
        val result = runCatching {
            val place = module("phone_place")
            place.callAttr("move", privateLibrary.path, sharedLibrary.path, progress, filesDir.path).toString()
        }
        runOnUiThread {
            stopButton = null
            when (result.getOrNull()) {
                "moved" -> {
                    prefs.edit().putString("place", SHARED).commit()  // first: the copy is whole and checked
                    indexAll()
                    Thread {
                        val done = runCatching { module("phone_place").callAttr("finish", privateLibrary.path, sharedLibrary.path, filesDir.path) }
                        runOnUiThread { if (done.getOrNull()?.toBoolean() != true) message("The copy inside the app is removed at the next start."); recreate() }
                    }.start()
                }
                "stopped" -> { message("Stopped. The library is still inside the app."); wherePage() }
                else -> { message("Could not move the library. It is still inside the app."); wherePage() }
            }
        }
    }.start()
}

private fun MainActivity.stopping() {
    stopButton?.apply { isEnabled = false; text = "Stopping…" }
}

/** Pictures/Fotothiki is the library, but All files access was turned off: nothing opens until it is back. */
fun MainActivity.paused() {
    page("Library")
    row("Fotothiki cannot reach $SHARED_NAME",
        "All files access was turned off. Nothing was deleted. Photos, edits and sync wait until it is allowed again.")
    button("Allow in Settings…", primary = true) { askAccess() }
    hint(if (Build.VERSION.SDK_INT >= 30) "Android → Settings → Apps → Fotothiki → All files access"
         else "Android → Settings → Apps → Fotothiki → Permissions → Storage")
    waitingForAccess = true
}
