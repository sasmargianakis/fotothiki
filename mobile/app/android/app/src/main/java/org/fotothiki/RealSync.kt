package org.fotothiki

import android.os.Handler
import android.os.Looper
import com.chaquo.python.PyObject
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.time.LocalDateTime
import java.util.concurrent.Executors

/**
 * Storage sync for real: phone_sync.py runs the desktop's own manager. Every signal of the manager arrives in
 * [event] (on the manager's loop thread); a worker then reads the new state into [snap], and the screen's
 * listener runs on the UI thread. The screens only ever read [snap], so they never wait for Python.
 *
 * A login is in a [Draft] only while set-up or "Log in again" is on screen; it is sent to Python once and is
 * never kept here, logged or put into a snapshot.
 */
class RealSync(private val wifi: () -> Boolean, private val saveWifi: (Boolean) -> Unit,
    private val metered: () -> Boolean, private val index: (List<String>) -> Unit) : SyncBridge {
    private lateinit var py: PyObject
    private lateinit var phone: PyObject
    @Volatile private var ready = false
    private val worker = Executors.newSingleThreadExecutor()
    private val ui = Handler(Looper.getMainLooper())
    @Volatile private var observer: Action? = null

    override val real get() = true

    private data class Snap(val status: Status = Status(), val run: Run? = null,
        val storage: StorageRow? = null, val devices: List<DeviceRow> = emptyList(),
        val questions: List<QuestionView> = emptyList(), val join: JoinSummary? = null,
        val keep: KeepInfo = KeepInfo(), val found: Found = Found("empty"),
        val remoteHeld: List<HeldItem> = emptyList(), val localHeld: List<HeldItem> = emptyList(),
        val prefs: Preferences = Preferences(), val sftpPort: Int = 22)
    @Volatile private var snap = Snap()
    val sftpPort get() = snap.sftpPort
    @Volatile var libraryVersion = 0
        private set
    // Where each held file shown on screen is: (batch, path inside the batch).
    @Volatile private var remoteBatches = mapOf<String,Pair<String,String>>()
    @Volatile private var localBatches = mapOf<String,Pair<String,String>>()
    /** Every held file (settings and older versions too), its bytes, and the batches shown: what Empty now removes. */
    data class HeldTotals(val files: Int = 0, val bytes: Long = 0, val batches: String = "[]")
    @Volatile private var remoteTotals = HeldTotals()
    @Volatile private var localTotals = HeldTotals()
    fun heldTotals(remote: Boolean) = if (remote) remoteTotals else localTotals

    // What a screen is waiting for. Touched on the worker only.
    private var testing: ((TestResult) -> Unit)? = null
    private var testDraft: String? = null
    private var checking: ((String) -> Unit)? = null
    private var loadingKeep: Action? = null
    private var fetching: Pair<File, (String) -> Unit>? = null
    private var freeing: ((FreedResult) -> Unit)? = null
    var hostQuestion: ((HostQuestion) -> Unit)? = null  // the SFTP server is new, or its key changed
    /** Set from "Turn on" until the manager says how it went; the Sync page waits meanwhile. */
    @Volatile var turningOn = false
    /** Why the last "Turn on" failed, in one sentence; "" when it did not. */
    @Volatile var turnOnError = ""
    /** What the last Restore did, one (path, what happened) per file, for the holding page. */
    @Volatile var restoreNotes: List<Pair<String,String>> = emptyList()

    private fun restored(r: JSONObject?, asked: String): List<Pair<String,String>> {
        if (r == null) return listOf((asked.ifEmpty { "The files" }) to COULD_NOT_FINISH)
        fun list(key: String) = r.optJSONArray(key)?.let { a -> List(a.length()) { a.get(it).let { v -> if (v is JSONArray) v.getString(0) else v.toString() } } }.orEmpty()
        return list("restored").map { "$it restored" to "Will be uploaded at the next sync." } +
            list("clashes").map { it to "Not restored: a file is here already. It stays in the holding folder." } +
            list("failed").map { it to "Could not be restored. It stays in the holding folder." }
    }

    /** Called by phone_sync on its loop thread, in order. [payload] is that signal's own result (JSON), so a
     *  later result of the same kind never stands in for an earlier one. */
    fun event(name: String, payload: String?) = act { handle(name, payload) }

    /** Each notification carries its own paths, including old names and deleted photos. */
    fun indexPhotos(paths: String) = act {
        val files = JSONArray(paths)
        index(List(files.length()) { files.getString(it) })
    }

    /** Start the manager for [library] (phone_sync.open). Before this every read is "off" and every action waits. */
    fun open(sync: PyObject, phoneModule: PyObject, library: String) = worker.execute {
        py = sync
        phone = phoneModule
        py.callAttr("open", library, this)
        ready = true
        opened.countDown()
        try { refresh() } finally { loaded.countDown() }
    }

    private val opened = java.util.concurrent.CountDownLatch(1)
    private val loaded = java.util.concurrent.CountDownLatch(1)

    /** Wait (off the UI thread) until the first status after open has been read. */
    fun awaitLoaded(): Boolean = loaded.await(60, java.util.concurrent.TimeUnit.SECONDS)

    /** Run [block] on the worker once the manager is open. A failure is logged in debug builds; the screen
     *  then shows what the manager's state says. */
    private fun act(block: () -> Unit) = worker.execute {
        if (!opened.await(60, java.util.concurrent.TimeUnit.SECONDS)) return@execute
        try { block() } catch (e: Exception) {
            android.util.Log.w("FotothikiSync", "a sync action failed: ${e.javaClass.simpleName}")
            runCatching { refresh() }
        }
    }

    private fun handle(name: String, payload: String?) {
        // Results are a JSON list of the signal's values; the host key question is one object.
        val own: JSONArray? = if (name == "hostKeyQuestion") null else payload?.let { JSONArray(it) }
        when (name) {
            "syncFinished", "pathsChanged" -> libraryVersion++
            "testFinished" -> {
                val result = testResult(own?.getJSONObject(0))
                val draft = testDraft
                if (result.ok && draft != null && snap.status.state == "off") {
                    // Set-up goes on to step 2 with what the storage holds already known.
                    testing?.let { pendingAfterFound = it to result }
                    testing = null
                    py.callAttr("look_at_storage", draft)
                } else {
                    testDraft = null
                    deliver(testing, result); testing = null
                }
            }
            "foundReady" -> {
                val found = found(own?.getJSONObject(0))
                snap = snap.copy(found=found)
                pendingAfterFound?.let { (callback, result) -> deliver(callback, result) }
                pendingAfterFound = null
                testDraft = null
            }
            "hostKeyQuestion" -> {
                // This one is an object, not a list of signal values like the others.
                val q = payload?.let { JSONObject(it) }
                val callback = hostQuestion
                if (q != null && callback != null) ui.post {
                    callback(HostQuestion(q.optString("state"),q.optString("host"),q.optString("saved"),q.optString("found")))
                }
            }
            "setupFinished" -> {
                val result = own
                turnOnError = if (result != null && !result.optBoolean(0, false)) result.optString(1) else ""
                turningOn = false
            }
            "keepLoaded" -> {
                val info = keep(own?.getJSONObject(0))
                snap = snap.copy(keep=info.copy(keeps=snap.keep.keeps))
                loadingKeep?.let { done -> ui.post { done() } }
                loadingKeep = null
            }
            "heldLoaded" -> loadRemoteHeld(own)
            "heldRestored" -> {
                restoreNotes = restored(own?.optJSONObject(1), "")
                py.callAttr("load_held")
            }
            "heldEmptied" -> py.callAttr("load_held")
            "taskFinished" -> {
                val r = own  // [kind, ok, message]
                val kind = r?.optString(0).orEmpty()
                val ok = r?.optBoolean(1, false) ?: false
                val message = r?.optString(2).orEmpty()
                when (kind) {
                    "fetch" -> {
                        val pending = fetching
                        fetching = null
                        pending?.let { (file, done) ->
                            val path = if (ok && file.isFile) file.path else ""
                            ui.post { done(path) }
                        }
                    }
                    "login" -> {
                        val callback = testing
                        testing = null
                        deliver(callback, TestResult(ok, listOf(TestLine(if (ok) "ok" else "bad",
                            message.ifEmpty { if (ok) "The new login works and is stored" else COULD_NOT_FINISH }))))
                    }
                    "restore", "empty" -> if (!ok) restoreNotes = listOf("Holding folder" to message.ifEmpty { COULD_NOT_FINISH })
                }
            }
            "checkFinished" -> {
                val check = own?.getJSONObject(0)
                val text = when {
                    check == null -> COULD_NOT_FINISH
                    !check.optBoolean("ok",true) -> check.optString("error")
                    else -> check.optJSONArray("lines")?.let { lines ->
                        List(lines.length()) { lines.getJSONObject(it).optString("text") }.joinToString("\n")
                    }.orEmpty()
                }
                val callback = checking
                checking = null
                if (callback != null) ui.post { callback(text) }
            }
            "freedFinished" -> {
                val f = own?.getJSONObject(0)
                val result = FreedResult(f?.optInt("files") ?: 0, f?.optLong("size") ?: 0,
                    f?.optJSONArray("kept")?.let { k -> List(k.length()) { k.getJSONArray(it).let { p -> p.getString(0) to p.getString(1) } } }.orEmpty())
                val callback = freeing
                freeing = null
                // The manager writes the preview index before it frees originals. Include the
                // newly absent files now, even when automatic sync is off.
                if (result.files > 0) py.callAttr("sync_now")
                if (callback != null) ui.post { callback(result) }
            }
        }
        refresh()
    }

    private var pendingAfterFound: Pair<(TestResult) -> Unit, TestResult>? = null

    private fun deliver(callback: ((TestResult) -> Unit)?, result: TestResult) {
        if (callback != null) ui.post { callback(result) }
    }

    private fun refresh() {
        val status = status(JSONObject(py.callAttr("status").toString()))
        val run = py.callAttr("run")?.toString()?.let { run(JSONObject(it)) }
        val questions = JSONArray(py.callAttr("questions").toString()).let { a -> List(a.length()) { question(a.getJSONObject(it)) } }
        val join = py.callAttr("join_summary")?.toString()?.let { join(JSONObject(it)) }
        val keeps = JSONObject(py.callAttr("library").toString()).optString("keeps","everything")
        val s = JSONObject(py.callAttr("settings").toString())
        val prefs = Preferences(s.optBoolean("automatic",true), wifi(), s.optInt("limit",50),
            s.optString("name").ifBlank { "Phone" }, s.optInt("days",30))
        val storage = py.callAttr("storage")?.toString()?.let { JSONObject(it) }?.let { o ->
            StorageRow(listOf(o.optString("label"),o.optString("display")).filter { it.isNotBlank() }.joinToString(" · "),
                o.optJSONObject("held")?.optInt("files") ?: 0, o.optInt("hold_days",30))
        }
        val devices = JSONArray(py.callAttr("devices").toString()).let { a -> List(a.length()) { i ->
            a.getJSONObject(i).let { DeviceRow(it.optString("name").ifBlank { "A device that has not synced yet" },
                time(it,"synced"), it.optBoolean("this")) } } }
        snap = snap.copy(status=status, run=run, questions=questions, join=join, prefs=prefs, storage=storage,
            devices=devices, sftpPort=s.optInt("sftp_port",22), keep=snap.keep.copy(keeps=keeps))
        ui.post { observer?.invoke() }
    }

    // ---- SyncBridge ----------------------------------------------------------------------------
    override fun status() = snap.status
    override fun run() = snap.run
    override fun questions() = snap.questions
    override fun files(id: String) = snap.questions.firstOrNull { it.id == id }?.some.orEmpty()
    override fun answer(id: String, answer: String) {
        // The page moves on at once; the manager's own list follows when the answer has been applied.
        snap = snap.copy(questions = snap.questions.filter { it.id != id })
        act { py.callAttr("answer", id, answer); refresh() }
    }
    override fun found() = snap.found
    override fun joinSummary() = snap.join
    override fun kept() = snap.keep
    override fun preferences() = snap.prefs
    override fun storageRow() = snap.storage
    override fun devices() = snap.devices
    override fun listen(changed: Action?) { observer = changed }

    override fun testConnection(draft: Draft, result: (TestResult) -> Unit) {
        val json = draft.json()
        act {
            testing = result
            testDraft = json
            pendingAfterFound = null
            if (!py.callAttr("test_connection", json).toBoolean()) {
                testing = null; testDraft = null
                deliver(result, TestResult(false, listOf(TestLine("bad","The app is busy. Try again in a moment."))))
            }
        }
    }

    /** SFTP set-up: make the folder a test found missing (one level, in a parent that exists), then test again. */
    fun makeLibraryFolder(draft: Draft, result: (TestResult) -> Unit) {
        val json = draft.json()
        act {
            testing = result
            testDraft = json
            pendingAfterFound = null
            if (!py.callAttr("make_library_folder", json).toBoolean()) {
                testing = null; testDraft = null
                deliver(result, TestResult(false, listOf(TestLine("bad","The app is busy. Try again in a moment."))))
            }
        }
    }

    /** The owner compared the SFTP server's key and it matches: keep it, then test again. */
    fun trustHost() = act { py.callAttr("trust_host") }
    /** "Forget the saved key…": the next test asks about the server's key as for a new server. */
    fun forgetHost() = act { py.callAttr("forget_host") }

    override fun setUp(draft: Draft, name: String, folder: String) {
        turningOn = true
        turnOnError = ""
        val json = draft.json()
        act { py.callAttr("turn_on", json, name); refresh() }
    }

    fun changeLogin(draft: Draft, result: (TestResult) -> Unit) {
        val json = draft.json()
        act {
            testing = result
            testDraft = null  // no step 2 after a new login
            py.callAttr("change_login", json)
        }
    }

    override fun startJoin() {
        // The page moves on at once, as the manager will; its own status follows.
        snap = snap.copy(status = snap.status.copy(joinWaits = false, joining = true))
        act { py.callAttr("start_join"); refresh() }
    }

    override fun loadKept(done: Action) = act {
        if (loadingKeep != null || runCatching { py.callAttr("load_keep").toBoolean() }.getOrDefault(false)) {
            loadingKeep = done
        } else {
            snap = snap.copy(keep=snap.keep.copy(error="Busy."))
            ui.post { done() }
        }
    }

    override fun setPreviewsOnly(on: Boolean): Boolean {
        if (!ready || !py.callAttr("set_previews_only", on).toBoolean()) return false
        snap = snap.copy(keep=snap.keep.copy(keeps=if (on) "previews" else "everything"))
        return true
    }

    override fun setKept(skipFolders: List<String>): Boolean {
        if (!ready) return false
        // Save the exclusions first so leaving previews never starts downloading unwanted folders.
        val previews = snap.keep.keeps == "previews"
        if (!py.callAttr("set_kept", JSONArray(skipFolders).toString()).toBoolean()) return false
        if (previews && !setPreviewsOnly(false)) return false
        snap = snap.copy(keep=snap.keep.copy(keeps=if (skipFolders.isEmpty()) "everything" else "chosen"))
        return true
    }

    override fun fullSize(path: String, keep: Boolean, done: (String) -> Unit) = act {
        // taskFinished identifies the task but not the photo. Never replace an outstanding request.
        val dest = if (fetching != null) "" else runCatching {
            py.callAttr("fetch", path, keep).toString()
        }.getOrDefault("")
        val file = File(dest)
        // A cache hit returns immediately without a taskFinished event.
        if (dest.isEmpty() || file.isFile) ui.post { done(dest) }
        else fetching = file to done
    }

    /** "Keep on this phone" for several photos of album [name] (#58). The run belongs to this object, not to a
     *  page: a redraw of the album, a refresh queued before it started or another page does not end it. Only
     *  [stop], a photo that cannot be fetched or the last photo does. Read on the UI thread, written on the worker. */
    class KeepRun(val name: String, val paths: List<String>) {
        @Volatile var done = 0                 // photos kept so far, paths[0 until done]
        @Volatile var failed = ""              // the photo that could not be fetched; the run ends there
        @Volatile var stopped = false
        @Volatile var over = false
        /** Set by the page showing the run; called on the UI thread with each photo kept ("" when the run ends). */
        @Volatile var shown: ((String) -> Unit)? = null
        fun stop() { stopped = true }
    }
    /** The run under way, if any. */
    @Volatile var keeping: KeepRun? = null
        private set
    private var keepBusy = false  // worker only: one photo of a run is on its way
    /** A run that ended at a photo it could not fetch, until a page has shown that photo. */
    @Volatile var keepFailed: KeepRun? = null

    /** Start keeping [paths]; a run already under way stops after its current photo. */
    fun keepPhotos(name: String, paths: List<String>): KeepRun {
        val run = KeepRun(name, paths)
        keepFailed = null
        keeping?.stop()
        keeping = run
        act { keepStep() }
        return run
    }

    // On the worker. One photo at a time through fullSize, so its taskFinished matching (#49) is unchanged.
    private fun keepStep() {
        val run = keeping ?: return
        if (keepBusy) return  // the photo on its way calls keepStep again when it is in
        if (run.stopped || run.done == run.paths.size) { keepEnded(run); return }
        keepBusy = true
        val path = run.paths[run.done]
        fullSize(path, true) { dest ->
            act {
                keepBusy = false
                if (dest.isEmpty()) run.failed = path else run.done++
                if (dest.isNotEmpty()) ui.post { run.shown?.invoke(path) }
                if (dest.isEmpty() || run.stopped || run.done == run.paths.size) keepEnded(run)
                keepStep()  // the next photo, or the run that replaced this one
            }
        }
    }

    private fun keepEnded(run: KeepRun) {
        if (run.over) return
        run.over = true
        if (keeping === run) keeping = null
        if (run.failed.isNotEmpty()) keepFailed = run
        ui.post { run.shown?.invoke("") }
    }

    override fun syncNow() = act { py.callAttr("sync_now"); refresh() }
    override fun pause() = act { py.callAttr("pause"); refresh() }
    fun noteChange() = act { py.callAttr("note_change") }

    override fun held(remote: Boolean): List<HeldItem> = if (remote) snap.remoteHeld else snap.localHeld

    override fun loadHeld(remote: Boolean) = act {
        if (remote) py.callAttr("load_held")
        else { snap = snap.copy(localHeld=loadLocalHeld()); ui.post { observer?.invoke() } }
    }

    override fun deletePhoto(path: String) {}  // the library's own Delete moves it to this phone's holding folder

    override fun restore(remote: Boolean, paths: Set<String>) = act {
        if (remote) {
            paths.mapNotNull { remoteBatches[it] }.groupBy({ it.first }, { it.second }).forEach { (batch, rels) ->
                py.callAttr("restore_held", batch, JSONArray(rels).toString())
            }
        } else {
            val notes = mutableListOf<Pair<String,String>>()
            paths.mapNotNull { localBatches[it] }.forEach { (batch, rel) ->
                notes += restored(runCatching { JSONObject(phone.callAttr("restore_file", batch, rel).toString()) }.getOrNull(), rel)
            }
            restoreNotes = notes
            snap = snap.copy(localHeld=loadLocalHeld())
        }
        refresh()
    }

    override fun empty(remote: Boolean) = act {
        // Only the batches the owner was shown: one held after that look stays.
        if (remote) py.callAttr("empty_held", remoteTotals.batches)
        else { phone.callAttr("empty", localTotals.batches); snap = snap.copy(localHeld=loadLocalHeld()) }
        refresh()
    }

    override fun checkStorage(result: (String) -> Unit) = act {
        checking = result
        if (!py.callAttr("check_storage").toBoolean()) {
            checking = null
            ui.post { result("The app is busy. Try again in a moment.") }
        }
    }

    override fun freeSpace(folder: String, result: (FreedResult) -> Unit) = act {
        freeing = result
        if (!py.callAttr("free_folder", folder).toBoolean()) {
            freeing = null
            ui.post { result(FreedResult()) }
        }
    }

    /** Asked by the manager before each sync: "wifi" while "Wi-Fi only" is on and the network costs data. */
    fun mustWait(): String = if (wifi() && metered()) "wifi" else ""

    override fun configure(value: Preferences) = act {
        saveWifi(value.wifi)
        py.callAttr("set_automatic", value.automatic)
        py.callAttr("set_delete_limit", value.limit)
        py.callAttr("set_hold_days", value.days)
        py.callAttr("set_device_name", value.name)
        refresh()
    }

    override fun turnOff() = act { py.callAttr("turn_off"); refresh() }

    // ---- JSON from phone_sync -----------------------------------------------------------------
    private fun time(o: JSONObject, key: String) =
        if (o.isNull(key) || !o.has(key)) null else runCatching { LocalDateTime.parse(o.getString(key)) }.getOrNull()

    /** The manager's reasons, as the phone's screens name them (SyncScreens.kt, stops). */
    private val problems = mapOf("no_library" to "gone", "other_library" to "other", "not_empty" to "other",
        "host" to "server", "copied" to "older", "outdated" to "older")

    private fun status(o: JSONObject) = Status(o.optString("state","off"), o.optInt("waiting"), o.optInt("questions"),
        o.optString("problem").let { problems[it] ?: it }, o.optString("message"), time(o,"last_sync"), o.optBoolean("automatic",true),
        o.optBoolean("joining"), o.optBoolean("first_upload"), o.optBoolean("join_waits"), o.optBoolean("paused"),
        o.optBoolean("compare_needed"))

    private fun run(o: JSONObject) = Run(o.optString("phase"), o.optInt("done"), o.optInt("files"),
        o.optLong("done_size"), o.optLong("size"), o.optString("path"), o.optString("direction"), o.optDouble("rate",0.0),
        if (o.isNull("seconds_left")) null else o.optDouble("seconds_left"))

    private fun side(o: JSONObject?): Side? = o?.let {
        Side(it.optString("device"), it.optString("note"), time(it,"when"),
            if (it.isNull("photo")) null else it.optString("photo"),
            it.optJSONObject("edits")?.let { e -> e.keys().asSequence().associateWith { k -> e.get(k) } },
            it.optJSONArray("face")?.let { f -> List(f.length()) { i -> f.getDouble(i) } })
    }

    private fun question(o: JSONObject) = QuestionView(o.getString("id"), o.optString("kind"), o.optString("title"),
        o.optString("path"), o.optString("text"), side(o.optJSONObject("mine")), side(o.optJSONObject("theirs")),
        o.optInt("count"), o.optJSONArray("some")?.strings().orEmpty(),
        o.optJSONArray("choices")?.let { c -> List(c.length()) { i -> c.getJSONObject(i).let {
            Choice(it.optString("label"), it.optString("answer"), it.optBoolean("danger")) } } }.orEmpty(),
        o.optString("footer"))

    private fun join(o: JSONObject) = JoinSummary(o.optInt("same"), o.optInt("upload"), o.optLong("upload_size"),
        o.optInt("download"), o.optLong("download_size"), o.optInt("conflicts"), o.optInt("deleted_elsewhere"),
        o.optLong("free_space",-1))

    private fun keep(o: JSONObject?): KeepInfo = if (o == null) KeepInfo() else KeepInfo(
        o.optJSONArray("folders")?.let { a -> List(a.length()) { i -> a.getJSONObject(i).let {
            FolderRow(it.getString("path"), it.optInt("files"), it.optLong("size"), it.optBoolean("kept",true)) } } }.orEmpty(),
        o.optInt("total_files"), o.optLong("total_size"), o.optLong("free_space",-1), o.optLong("here_size"),
        o.optBoolean("allowed",true), o.optString("reason"), o.optString("error"))

    private fun found(o: JSONObject?) = if (o == null) Found("empty", error=COULD_NOT_FINISH) else Found(
        o.optString("kind","empty"), o.optJSONArray("devices")?.strings().orEmpty(), o.optInt("files"),
        o.optLong("size"), o.optString("error"))

    private fun testResult(o: JSONObject?) = if (o == null) TestResult(false, listOf(TestLine("bad",COULD_NOT_FINISH)))
        else TestResult(o.optBoolean("ok"), o.optJSONArray("lines")?.let { a -> List(a.length()) { i ->
            a.getJSONObject(i).let { TestLine(it.optString("level"), it.optString("text"), it.optString("detail")) } } }.orEmpty(), o.optString("missing_folder"))

    private fun loadRemoteHeld(payload: JSONArray?) {
        // [HELD_STORAGE, [{name, held_on, files: [{rel, size}]}], error]
        val batches = payload?.optJSONArray(1) ?: JSONArray()
        val items = mutableListOf<HeldItem>()
        val where = mutableMapOf<String,Pair<String,String>>()
        var count = 0; var bytes = 0L
        val names = JSONArray()
        for (i in 0 until batches.length()) {
            val b = batches.getJSONObject(i)
            names.put(b.getString("name"))
            // "13 Dec · Goes on 12 Jan", as the phone's own holding folder says it
            val on = runCatching { java.time.LocalDate.parse(b.optString("held_on").take(10)) }.getOrNull()
            val days = snap.prefs.days.toLong()
            val day = java.time.format.DateTimeFormatter.ofPattern("d MMM", java.util.Locale.ENGLISH)
            val since = on?.let { it.format(day) + " · Goes on " + it.plusDays(days).format(day) } ?: ""
            val files = b.optJSONArray("files") ?: continue
            for (j in 0 until files.length()) {
                val f = files.getJSONObject(j)
                val rel = f.getString("rel")
                count++; bytes += f.optLong("size")
                if (rel in where) continue  // the newest batch first: that version is the one shown
                where[rel] = b.getString("name") to rel
                items.add(HeldItem(rel, sizeText(f.optLong("size")) + "\nHeld since " + since))
            }
        }
        remoteBatches = where
        remoteTotals = HeldTotals(count, bytes, names.toString())
        snap = snap.copy(remoteHeld=items)
    }

    private fun loadLocalHeld(): List<HeldItem> {
        val rows = runCatching { JSONArray(phone.callAttr("holding_all").toString()) }.getOrNull() ?: return emptyList()
        val where = mutableMapOf<String,Pair<String,String>>()
        val items = mutableListOf<HeldItem>()
        var bytes = 0L
        val names = linkedSetOf<String>()
        for (i in 0 until rows.length()) {
            val r = rows.getJSONArray(i)  // batch, rel, size, since, until
            val rel = r.getString(1)
            bytes += r.getLong(2); names += r.getString(0)
            if (rel in where) continue
            where[rel] = r.getString(0) to rel
            items.add(HeldItem(rel, sizeText(r.getLong(2)) + "\nHeld since " + r.getString(3) + " · Goes on " + r.getString(4)))
        }
        localBatches = where
        localTotals = HeldTotals(rows.length(), bytes, JSONArray(names.toList()).toString())
        return items
    }
}

/** What phone_sync's draft_of reads. The login fields go only here. */
/** The storage this phone syncs with, with its stored login: the empty draft. */
val STORED = Draft("", "")

fun Draft.json(): String = if (kind.isEmpty()) "" else JSONObject().apply {
    when (kind) {
        "S3" -> {
            put("kind","s3"); put("endpoint",address); put("bucket",bucket); put("prefix",folder)
            put("region",region.ifBlank { "us-east-1" }); put("path_style",pathStyle)
            put("access_key",user); put("secret_key",secret)
        }
        "SFTP" -> {
            put("kind","sftp"); put("host",address); put("port",port); put("user",user); put("folder",folder)
            put("password",secret)
        }
        else -> {
            put("kind","webdav"); put("url",address); put("dav_user",user); put("dav_password",secret)
            put("accept_http",acceptHttp)
        }
    }
}.toString()
