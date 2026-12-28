package org.fotothiki

import android.app.Activity
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Bundle
import android.view.*
import android.widget.*
import com.chaquo.python.Python
import com.chaquo.python.PyObject
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONArray
import java.io.File
import java.util.concurrent.Executors

internal val worker = Executors.newSingleThreadExecutor()
const val COULD_NOT_FINISH = "Could not finish. Check the photo and available space."
const val REMOVAL_WARNING = "Removing the app removes photos and edits kept only in it."
private const val white = 0xffe6e6e6.toInt()
internal const val dark = 0xff1a1a1a.toInt()
private const val grey = 0xffaaaaaa.toInt()
private const val orange = 0xffe8a45c.toInt()
data class Photo(val path: String, val tags: List<String>, val cloud: Boolean) {
    val name get() = path.substringAfterLast('/')
    /** "" for a photo directly in the library folder: its own name is never taken for a folder. */
    val folder get() = if ('/' in path) path.substringBeforeLast('/') else ""
}

fun JSONArray.strings() = List(length()) { getString(it) }
fun Int.photos() = "$this " + if (this == 1) "photo" else "photos"

class MainActivity : Activity() {
    // The real storage sync. Debug builds show the fake demo instead with `am start ... --ez fake true`.
    var sync: SyncBridge = RealSync({ prefs.getBoolean("wifi", true) }, { prefs.edit().putBoolean("wifi", it).apply() },
        { (getSystemService(CONNECTIVITY_SERVICE) as android.net.ConnectivityManager).isActiveNetworkMetered }, ::index)
    /** Starts a sync that waits for Wi-Fi as soon as a network that costs nothing is there. */
    private val network = object : android.net.ConnectivityManager.NetworkCallback() {
        override fun onCapabilitiesChanged(net: android.net.Network, caps: android.net.NetworkCapabilities) {
            if (caps.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_NOT_METERED) &&
                sync.real && sync.status().problem == "wifi") sync.syncNow()
        }
    }
    lateinit var viewer: PyObject
    var viewerEditing = false
    internal val version by lazy {
        runCatching { packageManager.getPackageInfo(packageName, 0).versionName }.getOrNull().orEmpty()
    }
    private var viewing = false
    var pendingOriginal: String? = null
    internal var cameraRequest: String? = null
    lateinit var root: LinearLayout
    lateinit var body: LinearLayout
    lateinit var top: LinearLayout
    lateinit var bottom: LinearLayout
    private lateinit var python: PyObject
    private var back: Action = { finish() }
    @Volatile private var generation = 0
    var library = listOf<Photo>()
    /** The sync library version [thumbnails] was drawn for. */
    var thumbnailsVersion = 0
    val thumbnails = object : android.util.LruCache<String,Bitmap>(16*1024*1024) {
        override fun sizeOf(key: String, bitmap: Bitmap) = bitmap.byteCount
    }
    var selection = listOf<Uri>()
    /** The photo open in the editor and its slider values not yet saved, kept if Android closes the app. */
    var editing: Pair<String,String>? = null
    /** Rebuilds the open screen when the width changes (the phone turned); set by screens that need it. */
    var redraw: Action? = null
    private var width = 0
    var folder = "Photos"
    /** Android's switch for All files access is open: onResume carries on (Place.kt). */
    var waitingForAccess = false
    var stopButton: Button? = null
    /** Counts each Keep on this phone started on an album page (Library.kt). */
    var keepRuns = 0
    val prefs by lazy { getSharedPreferences("library", MODE_PRIVATE) }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        if (android.os.Build.VERSION.SDK_INT >= 33) {
            onBackInvokedDispatcher.registerOnBackInvokedCallback(
                android.window.OnBackInvokedDispatcher.PRIORITY_DEFAULT
            ) { back() }
        }
        window.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE)
        root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(0xff1e1e1e.toInt())
            setOnApplyWindowInsetsListener { v, i ->
                v.setPadding(i.systemWindowInsetLeft, i.systemWindowInsetTop,
                    i.systemWindowInsetRight, i.systemWindowInsetBottom)
                i
            }
        }
        setContentView(root)
        folder = state?.getString("folder") ?: folder
        selection = state?.getStringArrayList("uris")?.map { Uri.parse(it) }.orEmpty()
        // Kept aside: the first page() below clears editing.
        val path = state?.getString("editPath")
        val values = state?.getString("editValues")
        val reopen = if (path != null && values != null) path to values else null
        if (intent.getBooleanExtra("fake", false) && applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE != 0)
            sync = FakeSync()
        // Choose the read-only path before placeReady, phone.start or RealSync.open.
        // Old local libraries, pending changes and saved sync configuration stay untouched.
        if (sync.real) {
            viewing = true
            bulkDownload?.takeIf { it.outcome == null }?.let {
                it.detached = false
                viewer = it.viewer
                showBulk(it) { viewerHome() }
                return
            }
            page("Fotothiki")
            hint("Opening albums…")
            worker.execute {
                if (isDestroyed) return@execute
                try {
                    Logins.init(applicationContext)
                    viewer = module("phone_viewer").callAttr("start", applicationContext)!!
                    val saved = viewer.callAttr("connected_before")!!.toBoolean()
                    val warn = !prefs.getBoolean("storageWarningSeen", false) &&
                        (prefs.getBoolean("local", false) || privateLibrary.list()?.isNotEmpty() == true)
                    runOnUiThread {
                        if (!isDestroyed) {
                            if (saved && manualUpload != null) showUpload(requireNotNull(manualUpload))
                            else if (saved) viewerHome(true) else viewerSetup()
                            if (warn) android.app.AlertDialog.Builder(this)
                                .setTitle("Fotothiki now requires storage")
                                .setMessage("This version only shows photos on connected storage. " +
                                    "It cannot open your previous phone library or upload pending changes. " +
                                    "Your local files are still on this device. Do not uninstall Fotothiki " +
                                    "or clear app data if you need those files.")
                                .setPositiveButton("Understood") { _, _ ->
                                    prefs.edit().putBoolean("storageWarningSeen", true).apply()
                                }.show()
                        }
                    }
                } catch (_: Exception) {
                    runOnUiThread { if (!isDestroyed) message("Could not open the viewer.") }
                }
            }
            return
        }
        if (!placeReady()) return  // Place.kt: where the library lives is chosen first
        if (prefs.getBoolean("local", false)) page("Library") else welcome()
        worker.execute {
            try {
                Logins.init(applicationContext)
                if (!Python.isStarted()) Python.start(AndroidPlatform(applicationContext))
                python = Python.getInstance().getModule("phone")
                // After a move to Pictures/Fotothiki: sync's settings name it, and the copy inside the app is gone.
                if (place == SHARED)
                    module("phone_place").callAttr("finish", privateLibrary.path, sharedLibrary.path, filesDir.path)
                call("start", libraryDir().path, filesDir.path)
                (sync as? RealSync)?.open(Python.getInstance().getModule("phone_sync"), python, libraryDir().path)
                if (sync.real) (getSystemService(CONNECTIVITY_SERVICE) as android.net.ConnectivityManager)
                    .registerDefaultNetworkCallback(network)
                // Debug builds only: `am start ... --es check <name>` runs phone.check_<name> and logs its JSON.
                val check = intent.getStringExtra("check")
                if (check != null && applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE != 0)
                    android.util.Log.i("FotothikiCheck", call("check_$check").toString())
                // Setup can go straight to Turn off before the first restart. A library of previews still counts.
                if (!prefs.getBoolean("local", false) && (sync as? RealSync)?.awaitLoaded() == true
                    && (sync.status().state != "off" || JSONArray(call("photos").toString()).length() > 0))
                    prefs.edit().putBoolean("local", true).apply()
                if (prefs.getBoolean("local", false)) runOnUiThread {
                    if (generation == 1) {
                        val open = reopen
                        when {
                            open != null -> refresh {
                                val photo = library.firstOrNull { it.path == open.first }
                                if (photo == null) home() else edit(photo,{ home() },open.second)
                            }
                            selection.isEmpty() -> home()
                            else -> addPhotos()
                        }
                    }
                }
            } catch (e: Exception) {
                if (applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE != 0)
                    android.util.Log.w("FotothikiCheck", "start failed", e)
                runOnUiThread { message("Could not open the library.") }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        if (intent.action == "org.fotothiki.UPLOAD_PROGRESS" && ::viewer.isInitialized)
            manualUpload?.let { showUpload(it) }
        if (intent.action == "org.fotothiki.BULK_PROGRESS" && ::viewer.isInitialized)
            bulkDownload?.let { showBulk(it) { viewerSettings() } }
    }

    override fun onResume() {
        super.onResume()
        if (waitingForAccess && hasAccess()) {
            waitingForAccess = false
            if (place == SHARED) recreate() else afterAccess()
        }
    }

    override fun onRequestPermissionsResult(request: Int, permissions: Array<String>, results: IntArray) {
        super.onRequestPermissionsResult(request, permissions, results)
        if (request == CAMERA_ACCESS) cameraPermissionResult()
        if (request == ACCESS_REQUEST) onResume()
    }

    /** A Python module; starts Python first if needed. Not on the main thread: starting takes seconds. */
    fun module(name: String): PyObject {
        if (!Python.isStarted()) Python.start(AndroidPlatform(applicationContext))
        return Python.getInstance().getModule(name)
    }

    override fun onDestroy() {
        generation++
        val run = bulkDownload
        if (run != null && ::viewer.isInitialized && run.viewer == viewer && run.outcome == null) {
            // The foreground service owns this session until completion or reattachment.
            run.listener = null
            run.detached = true
        } else if (viewing) worker.execute { if (::viewer.isInitialized) viewer.callAttr("close") }
        sync.listen(null)
        runCatching { (getSystemService(CONNECTIVITY_SERVICE) as android.net.ConnectivityManager).unregisterNetworkCallback(network) }
        super.onDestroy()
    }

    override fun onSaveInstanceState(out: Bundle) {
        out.putString("folder", folder)
        out.putStringArrayList("uris", ArrayList(selection.map { it.toString() }))
        editing?.let { out.putString("editPath", it.first); out.putString("editValues", it.second) }
        super.onSaveInstanceState(out)
    }

    internal var pendingPhoneDelete: List<android.net.Uri>? = null

    override fun onActivityResult(request: Int, result: Int, data: Intent?) {
        super.onActivityResult(request, result, data)
        if (request == PHONE_DELETE) {
            val pending = pendingPhoneDelete
            pendingPhoneDelete = null
            if (viewing && (result == RESULT_OK || pending != null)) {
                if (pending != null && result == RESULT_OK) deleteLegacyFiles(pending, retry = true)
                else phoneGallery()
            }
            return
        }
        if (viewing && request == CAMERA_PICK) {
            if (result == RESULT_OK && data != null) {
                val picked = data.clipData?.let { clip -> List(clip.itemCount) { clip.getItemAt(it).uri } }
                    ?: listOfNotNull(data.data)
                if (picked.isNotEmpty()) cameraRun(picked.distinct())
            }
            return
        }
        if (viewing && request == ORIGINAL_REQUEST) {
            val path = pendingOriginal
            pendingOriginal = null
            if (path != null && result == RESULT_OK) data?.data?.let { writeOriginal(path,it) }
            return
        }
        if (viewing) return
        if (request != 1 || result != RESULT_OK || data == null) return
        selection = data.clipData?.let { clip -> List(clip.itemCount) { clip.getItemAt(it).uri } }
            ?: listOfNotNull(data.data)
        selection = selection.distinct().filter { it.scheme == "content" }
        addPhotos()
    }

    // API 29–32 use the legacy callback. Newer systems dispatch gestures in onCreate.
    @android.annotation.SuppressLint("GestureBackNavigation")
    @Deprecated("Activity back handling")
    override fun onBackPressed() = back()

    fun call(name: String, vararg args: Any?): PyObject? = python.callAttr(name, *args)
    fun message(text: String) = Toast.makeText(this, text, Toast.LENGTH_LONG).show()
    /** Run task off the main thread. On failure show [failed] if given, otherwise a short message. */
    fun <T> work(task: () -> T, failed: Action? = null, done: (T) -> Unit) {
        val token = generation
        worker.execute {
            if (token != generation || isDestroyed) return@execute
            val result = runCatching(task)
            runOnUiThread {
                if (token == generation && !isDestroyed)
                    result.fold(done) { failed?.invoke() ?: message(COULD_NOT_FINISH) }
            }
        }
    }

    fun dp(value: Int) = (value * resources.displayMetrics.density).toInt()
    fun panel(parent: LinearLayout, horizontal: Boolean = false, height: Int = -2) =
        LinearLayout(this).apply {
            orientation = if (horizontal) LinearLayout.HORIZONTAL else LinearLayout.VERTICAL
            gravity = Gravity.CENTER_VERTICAL
            parent.addView(this, LinearLayout.LayoutParams(-1, height))
        }
    /** Photo grid columns: 3 on a phone held upright, more on wide screens. */
    fun columns() = maxOf(3, resources.configuration.screenWidthDp / 140)
    override fun onConfigurationChanged(c: android.content.res.Configuration) {
        super.onConfigurationChanged(c)
        if (c.screenWidthDp != width) { width = c.screenWidthDp; redraw?.invoke() }
    }
    fun place(v: View, parent: LinearLayout, height: Int = -2, gap: Int = 3) {
        val horizontal = parent.orientation == LinearLayout.HORIZONTAL
        parent.addView(v, LinearLayout.LayoutParams(if (horizontal) 0 else -1, height,
            if (horizontal) 1f else 0f).apply { setMargins(dp(2),dp(gap),dp(2),dp(gap)) })
    }
    fun label(s: String, parent: LinearLayout = body, size: Int = 15, colour: Int = white) =
        TextView(this).apply {
            text = s
            textSize = size.toFloat()
            setTextColor(colour)
            setPadding(0, dp(3), 0, dp(3))
            place(this, parent)
        }
    fun hint(s: String, parent: LinearLayout = body) = label(s, parent, 13, grey)
    fun heading(s: String) = label(s, body, 18).apply { setTypeface(null, Typeface.BOLD) }
    fun button(s: String, parent: LinearLayout = body, primary: Boolean = false,
               danger: Boolean = false, action: Action) = Button(this).apply {
        isAllCaps = false
        text = s
        textSize = 14f
        minHeight = dp(45)
        minWidth = 0
        setPadding(dp(6),dp(8),dp(6),dp(8))
        setTextColor(if (danger) orange else if (primary) dark else white)
        background = GradientDrawable().apply {
            setColor(if (primary) white else dark)
            cornerRadius = dp(7).toFloat()
            setStroke(dp(1), if (danger) orange else 0xff505050.toInt())
        }
        setOnClickListener { action() }
        place(this, parent, gap = 4)
    }
    fun row(s: String, detail: String = "", action: Action? = null) {
        val box = panel(body)
        box.setPadding(dp(12),dp(4),dp(12),dp(4))
        box.setBackgroundColor(dark)
        label(s,box)
        if (detail.isNotEmpty()) hint(detail,box)
        if (action != null) box.setOnClickListener { action() }
    }
    fun field(title: String, value: String = ""): EditText {
        hint(title)
        return EditText(this).apply {
            setSingleLine()
            textSize = 15f
            setText(value)
            isSaveEnabled = false
            place(this,body)
        }
    }
    fun page(title: String, previous: Action = { finish() }, menu: Int = -1) {
        generation++
        editing = null
        redraw = null
        width = resources.configuration.screenWidthDp
        if (android.os.Build.VERSION.SDK_INT >= 30) window.insetsController?.show(WindowInsets.Type.systemBars())
        back = previous
        sync.listen(null)
        root.removeAllViews()
        top = panel(root,true)
        top.setPadding(dp(12),dp(6),dp(12),dp(6))
        if (menu < 0 && title != "Fotothiki") {
            val arrow = label("‹",top,26)
            arrow.layoutParams = LinearLayout.LayoutParams(dp(42),dp(46))
            arrow.contentDescription = "Back"
            arrow.setOnClickListener { back() }
        }
        label(title,top,18).apply {
            maxLines = 2
            ellipsize = android.text.TextUtils.TruncateAt.END
            (layoutParams as LinearLayout.LayoutParams).weight = 2f
        }
        val scroll = ScrollView(this)
        root.addView(scroll, LinearLayout.LayoutParams(-1,0,1f))
        body = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(14),dp(10),dp(14),dp(12))
        }
        scroll.addView(body)
        bottom = panel(root,true)
        bottom.setBackgroundColor(dark)
        bottom.setPadding(dp(10),dp(4),dp(10),dp(4))
        if (menu >= 0) {
            button("Library",bottom,menu == 0) { home() }
            button("Sync",bottom,menu == 1) { demo() }
            button("Settings",bottom,menu == 2) { settings() }
        }
    }
    fun art(height: Int = 220, parent: LinearLayout = body, index: Int = 2) =
        Harbour(this,index).also { place(it,parent,dp(height)) }

    fun welcome() {
        page("Fotothiki")
        art()
        heading("Storage sync is off")
        label("Keep one library the same on your phone and computers through storage of your own.")
        hint("No Fotothiki account and no Fotothiki server.")
        if (place != SHARED) hint(REMOVAL_WARNING)
        row("The storage holds your photos as plain files, not encrypted.","Choose one only you can reach.")
        row("It is not a backup.","A photo you delete is deleted on every device.")
        button("Set up…",primary=true) { setup() }
        button("Use this phone only") {
            prefs.edit().putBoolean("local",true).apply()
            home()
        }
    }
}
