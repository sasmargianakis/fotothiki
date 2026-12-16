package org.fotothiki

import java.time.LocalDateTime
typealias Action = () -> Unit

// Snapshot reads are immediate. Implementations schedule I/O and notify on the UI thread.
// Snake_case desktop fields map directly to camelCase. No credential fields in snapshots.
data class Status(val state: String = "off", val waiting: Int = 0, val questions: Int = 0,
    val problem: String = "", val message: String = "", val lastSync: LocalDateTime? = null,
    val automatic: Boolean = true, val joining: Boolean = false, val firstUpload: Boolean = false,
    val joinWaits: Boolean = false, val paused: Boolean = false, val compareNeeded: Boolean = false)
data class Run(val phase: String, val done: Int, val files: Int, val doneSize: Long = 0,
    val size: Long = 0, val path: String = "", val direction: String = "", val rate: Double = 0.0,
    val secondsLeft: Double? = null)
data class Side(val device: String, val note: String, val time: LocalDateTime? = null,
    val photo: String? = null, val edits: Map<String,Any>? = null, val face: List<Double>? = null)
data class Choice(val label: String, val answer: String, val danger: Boolean = false)
data class QuestionView(val id: String, val kind: String, val title: String, val path: String = "",
    val text: String = "", val mine: Side? = null, val theirs: Side? = null, val count: Int = 0,
    val some: List<String> = emptyList(), val choices: List<Choice>, val footer: String = "")
data class JoinSummary(val same: Int = 0, val upload: Int = 0, val uploadSize: Long = 0,
    val download: Int = 0, val downloadSize: Long = 0, val conflicts: Int = 0,
    val deletedElsewhere: Int = 0, val freeSpace: Long = -1) {
    val fits: Boolean get() = freeSpace < 0 || downloadSize <= freeSpace
}
data class FolderRow(val path: String, val files: Int, val size: Long, val kept: Boolean)
data class KeepInfo(val folders: List<FolderRow> = emptyList(), val totalFiles: Int = 0,
    val totalSize: Long = 0, val freeSpace: Long = -1, val hereSize: Long = 0,
    val allowed: Boolean = true, val reason: String = "", val error: String = "",
    val keeps: String = "everything")
data class FreedResult(val files: Int = 0, val size: Long = 0,
    val kept: List<Pair<String,String>> = emptyList())

// Normalise unchecked parents before counting bytes or handing exclusions to the manager.
fun KeepInfo.exclusions(unchecked: Set<String>): List<String> =
    folders.map { it.path }.filter { path ->
        path in unchecked && unchecked.none { path.startsWith("$it/") }
    }

fun KeepInfo.keptBytes(skipped: List<String>) =
    totalSize - folders.filter { it.path in skipped }.sumOf { it.size }

/** "7.4 GB", "205 GB", "412 MB", "32 KB": the desktop's sizes (sync_format.size_text), the same on every phone. */
fun sizeText(n: Long): String {
    var size = n.toDouble()
    for (unit in listOf("B","KB","MB","GB","TB")) {
        if (size < 1000 || unit == "TB") {
            return if (unit == "B" || unit == "KB" || size >= 100) "${Math.round(size)} $unit"
                else String.format(java.util.Locale.ROOT,"%.1f %s",size,unit)
        }
        size /= 1000
    }
    return "$n B"
}

data class TestLine(val level: String, val text: String, val detail: String = "")
data class Found(val kind: String, val devices: List<String> = emptyList(), val files: Int = 0,
    val size: Long = 0, val error: String = "")
/** [missingFolder]: SFTP set-up only; the library's folder that can be made now, empty when nothing is offered. */
data class TestResult(val ok: Boolean, val lines: List<TestLine>, val missingFolder: String = "")
data class HeldItem(val path: String, val detail: String)
/** The storage row: "S3 · s3.example.com · photos/library", never a login. */
data class StorageRow(val line: String, val heldFiles: Int = 0, val days: Int = 30)
data class DeviceRow(val name: String, val synced: LocalDateTime? = null, val me: Boolean = false)

/** "today, 14:32", "yesterday, 19:05", "12 Dec, 10:00"; "not yet" when never. */
fun whenText(t: LocalDateTime?, now: LocalDateTime = LocalDateTime.now()): String {
    if (t == null) return "not yet"
    val clock = String.format(java.util.Locale.ROOT,"%d:%02d",t.hour,t.minute)
    return when (t.toLocalDate()) {
        now.toLocalDate() -> "today, $clock"
        now.toLocalDate().minusDays(1) -> "yesterday, $clock"
        else -> "${t.dayOfMonth} ${t.month.getDisplayName(java.time.format.TextStyle.SHORT,java.util.Locale.ENGLISH)}, $clock"
    }
}
data class Preferences(val automatic: Boolean = true, val wifi: Boolean = true, val limit: Int = 50,
    val name: String = "Phone", val days: Int = 30)
/** [user] is the S3 access key or the SFTP / WebDAV user; [secret] the S3 secret key or the password. Both stay
 *  in memory while the form is on screen, are sent once to Python, and never appear in [toString]. */
/** An SFTP server's key to be checked: [state] "new" (never seen) or "changed" ([saved] is the key kept here). */
data class HostQuestion(val state: String, val host: String, val saved: String, val found: String)

data class Draft(val kind: String, val address: String, val bucket: String = "", val folder: String = "",
    val region: String = "", val port: Int = 22, val pathStyle: Boolean = true,
    val user: String = "", val secret: String = "", val acceptHttp: Boolean = false) {
    override fun toString() = "Draft($kind, $address, $bucket, $folder)"
}

interface SyncBridge {
    /** True for the real sync; the fake demo shows "FAKE" on every page. */
    val real: Boolean get() = false
    /** The storage, as the Sync page shows it; null while sync is off. */
    fun storageRow(): StorageRow? = StorageRow(STORE,57)
    /** This phone first, then the other devices. */
    fun devices(): List<DeviceRow> = listOf(DeviceRow(preferences().name,me=true),
        DeviceRow("Studio PC",LocalDateTime.now().withHour(14).withMinute(10)),
        DeviceRow("Laptop",LocalDateTime.now().minusDays(1).withHour(19).withMinute(5)))
    /** Read current manager state and any reason for stopping. */
    fun status(): Status
    /** Read progress for the current comparison or transfer. */
    fun run(): Run?
    /** Get the unresolved questions in display order. */
    fun questions(): List<QuestionView>
    /** Return the complete file set for a group question. */
    fun files(id: String): List<String>
    /** Submit a choice token for one current question. */
    fun answer(id: String, answer: String)
    /** Test a destination without committing the setup. */
    fun testConnection(draft: Draft, result: (TestResult) -> Unit)
    /** Inspect the destination after the test, before enabling sync. */
    fun found(): Found
    /** Start comparison or the first upload for a tested destination. */
    fun setUp(draft: Draft, name: String, folder: String)
    /** Read counts and bytes after comparison. */
    fun joinSummary(): JoinSummary?
    /** Accept the comparison and start joining. */
    fun startJoin()
    /** Read the phone’s local copy policy. */
    fun kept(): KeepInfo
    fun loadKept(done: Action) = done()
    fun setPreviewsOnly(on: Boolean): Boolean
    /** Submit folders NOT kept, empty for everything. False means the manager declined. */
    fun setKept(skipFolders: List<String>): Boolean
    /** Return the local path on completion, or an empty string on failure. */
    fun fullSize(path: String, keep: Boolean, done: (String) -> Unit = {})
    /** Start or resume a sync. */
    fun syncNow()
    /** Pause the first upload or stop the current operation. */
    fun pause()
    /** Read held files on this device or on storage. */
    fun held(remote: Boolean): List<HeldItem>
    /** Reads the holding folder again; the listener hears when the list has arrived. */
    fun loadHeld(remote: Boolean) {}
    /** Move a synced photo into holding and queue its deletion. */
    fun deletePhoto(path: String)
    /** Restore selected entries without overwriting. */
    fun restore(remote: Boolean, paths: Set<String>)
    /** Empty the named holding folder after explicit confirmation. */
    fun empty(remote: Boolean)
    /** Check the storage and report the result. */
    fun checkStorage(result: (String) -> Unit)
    /** Verify full copies before freeing local space. */
    fun freeSpace(folder: String, result: (FreedResult) -> Unit)
    /** Read sync settings. */
    fun preferences(): Preferences
    /** Apply sync settings. */
    fun configure(value: Preferences)
    /** Disconnect without removing files. */
    fun turnOff()
    /** Replace the change listener, or clear it on leaving the screen. */
    fun listen(changed: Action?)
    /** Select a fake example for review. Production implementations leave this disabled. */
    fun example(key: String) {}
}

const val BOAT = "Trips/Harbour/Boat.ARW"
const val STORE = "S3 · s3.example.com · photos/library"

// FAKE ONLY. No filesystem, network, credentials or persistence. Never receives local library paths.
class FakeSync : SyncBridge {
    private var current = Status()
    private var observer: Action? = null
    private var prefs = Preferences()
    private val tree = listOf(
        FolderRow("Archives",180,7_000_000_000,true),
        FolderRow("Family",218,5_000_000_000,true),
        FolderRow("Trips",162,6_000_000_000,true),
        FolderRow("Trips/Coast",120,4_100_000_000,true),
        FolderRow("Trips/Harbour",42,1_900_000_000,true))
    private var policy = KeepInfo(tree,560,18_000_000_000,12_000_000_000,13_200_000_000,keeps="previews")
    private val individual = mutableSetOf<String>()
    private var pending = fixtures(false)
    private var held = listOf(HeldItem("Boat.ARW","Trips/Harbour · 46 MB\nHeld since 6 Dec · Goes on 5 Jan"),
        HeldItem("Pier.JPG","Trips/Coast · 8 MB\nHeld since 7 Dec · Goes on 6 Jan"))
    private var phoneHeld = held.toList()
    private var failure = false
    private var destination = Found("library",listOf("Studio PC","Laptop"))
    override fun found() = destination
    private fun update(value: Status) { current = value; observer?.invoke() }
    override fun status() = current
    override fun listen(changed: Action?) { observer = changed }
    override fun run() = when {
        current.firstUpload -> Run("moving",76,240,580000000,1800000000,BOAT,"up")
        current.state == "comparing" -> Run("comparing",180,240,path=BOAT)
        current.state == "syncing" -> Run("moving",5,12,path=BOAT,direction="down")
        else -> null
    }
    override fun questions() = pending
    override fun files(id: String): List<String> {
        val q = pending.first { it.id == id }
        return q.some + (3..q.count).map { "Trips/Coast/Photo $it.JPG" }
    }
    override fun answer(id: String, answer: String) {
        pending = pending.filterNot { it.id == id && it.choices.any { c -> c.answer == answer } }
        update(current.copy(questions=pending.size))
    }
    override fun testConnection(draft: Draft, result: (TestResult) -> Unit) {
        destination = if (draft.kind == "WebDAV") Found("empty",files=240,size=1800000000)
            else Found("library",listOf("Studio PC","Laptop"))
        val common = listOf(TestLine("ok","The server answers, and the login is accepted"),
            TestLine("ok","A test file can be written, read back and removed"))
        result(when {
            failure -> TestResult(false,listOf(TestLine("bad","The storage did not accept the login","Was the key or password changed?")))
            draft.kind == "WebDAV" -> TestResult(true,common + listOf(
                TestLine("warn","This server lets two devices write a new file of the same name at the same moment.",
                    "The app looks first. Take care when adding photos with the same name at the same time."),
                TestLine("info","A large upload that is interrupted starts again from the beginning")))
            else -> TestResult(true,common + listOf(TestLine("ok","Two devices cannot write over each other’s file"),
                TestLine("ok","A large upload that is interrupted continues where it stopped")))
        })
        failure = false
    }
    override fun setUp(draft: Draft, name: String, folder: String) {
        prefs = prefs.copy(name=name)
        example(if (destination.kind == "empty") "upload" else "compare")
    }
    override fun joinSummary(): JoinSummary {
        // Only a subset of the files in these folders is missing on the joining phone.
        val missing = listOf(Triple("Archives",100,1_500_000_000L),
            Triple("Family",100,1_500_000_000L),Triple("Trips/Coast",120,1_800_000_000L))
            .filter { (path,_,_) -> policy.folders.any { it.path == path && it.kept } }
        return JoinSummary(220,15,92000000,missing.sumOf { it.second },missing.sumOf { it.third },
            2,3,policy.freeSpace)
    }
    override fun startJoin() {
        if (joinSummary().fits) example("running")
    }
    override fun kept() = policy
    override fun setPreviewsOnly(on: Boolean): Boolean {
        policy = policy.copy(keeps=if (on) "previews" else if (policy.folders.all { it.kept }) "everything" else "chosen")
        observer?.invoke()
        return true
    }
    override fun setKept(skipFolders: List<String>): Boolean {
        if (!policy.allowed && skipFolders.isNotEmpty()) return false
        if (skipFolders.any { path -> tree.none { it.path == path } }) return false
        policy = policy.copy(keeps=if (skipFolders.isEmpty()) "everything" else "chosen", folders=tree.map { row ->
            row.copy(kept=skipFolders.none { row.path == it || row.path.startsWith("$it/") })
        })
        observer?.invoke()
        return true
    }
    override fun fullSize(path: String, keep: Boolean, done: (String) -> Unit) {
        if (keep) individual.add(path)
        done(path)
    }
    override fun syncNow() = update(if (current.firstUpload) current.copy(paused=false,state="syncing")
        else Status("syncing",waiting=12))
    override fun pause() = update(if (current.firstUpload) current.copy(paused=true,state="idle") else Status("idle"))
    override fun held(remote: Boolean) = if (remote) held else phoneHeld
    override fun deletePhoto(path: String) {
        val file = HeldItem(path.substringAfterLast('/'),"Trips/Harbour · 46 MB\nHeld since 6 Dec · Goes on 5 Jan")
        phoneHeld = (listOf(file) + phoneHeld).distinctBy { it.path }
    }
    override fun restore(remote: Boolean, paths: Set<String>) {
        if (!remote) phoneHeld = phoneHeld.filterNot { it.path in paths }
        observer?.invoke()
    }
    override fun empty(remote: Boolean) {
        if (remote) held = emptyList() else phoneHeld = emptyList()
    }
    override fun checkStorage(result: (String) -> Unit) =
        result("558 photos are where they should be. 2 were put back from the storage’s holding folder.")
    override fun freeSpace(folder: String, result: (FreedResult) -> Unit) {
        val reason = "Changes are waiting. Sync before trying again."
        result(FreedResult(40,1_800_000_000,listOf("$folder/Boat.ARW" to reason,"$folder/Pier.JPG" to reason)))
    }
    override fun preferences() = prefs
    override fun configure(value: Preferences) { prefs = value }
    override fun turnOff() = update(Status())
    override fun example(key: String) {
        failure = key == "failed"
        if (key == "tooBig") policy = policy.copy(folders=tree,freeSpace=3_000_000_000)
        if (key == "library" || key == "compare") policy = policy.copy(freeSpace=12_000_000_000)
        when (key) {
            "library" -> destination = Found("library",listOf("Studio PC","Laptop"))
            "blank" -> destination = Found("empty",files=240,size=1800000000)
            "unrelated" -> destination = Found("other")
        }
        update(when (key) {
            "tooBig" -> Status("idle",joinWaits=true)
            "compare" -> Status("comparing",joining=true)
            "upload" -> Status("syncing",joining=true,firstUpload=true)
            "running" -> Status("syncing",waiting=12)
            "manual" -> Status("idle",waiting=12,automatic=false)
            "questions","reverse" -> {
                pending = fixtures(key == "reverse")
                Status("idle",questions=pending.size)
            }
            "ok" -> Status("idle")
            else -> Status("idle",waiting=12,problem=key)
        })
    }
}

private fun fixtures(reverse: Boolean): List<QuestionView> {
    val note = "The other version goes to the holding folder for 30 days."
    val examples = listOf("Trips/Coast/Boat.ARW","Trips/Coast/Pier.JPG")
    val versions = listOf(Choice("Keep Laptop’s","theirs"),Choice("Keep this phone’s","mine"))
    return listOf(
        QuestionView("1","edits","Edited on two devices",BOAT,mine=Side("This phone","Black & white"),
            theirs=Side("Laptop","Exposure +0.40"),choices=versions,footer=note),
        QuestionView("2","deleted","Deleted on one, edited on the other",BOAT,
            mine=Side("Edited on this phone","5 Dec, 18:40"),theirs=Side("Deleted on Laptop","4 Dec"),
            choices=listOf(Choice("Keep the photo","mine"),Choice("Delete it everywhere","theirs",true)),
            footer="Until you answer, the photo stays."),
        QuestionView("3","two_places","Moved to two places","Boat.ARW",mine=Side("This phone moved it to Family",""),
            theirs=Side("Laptop moved it to Trips/Coast",""),
            choices=listOf(Choice("Keep it in Trips/Coast","theirs"),Choice("Keep it in Family","mine"))),
        QuestionView("4","face","One face, two names","Family/Picnic.JPG",mine=Side("This phone named it Sunshine",""),
            theirs=Side("Laptop named this face Sunny",""),
            choices=listOf(Choice("Sunny","theirs"),Choice("Sunshine","mine")),footer=note),
        QuestionView("5","file","Another kind of file changed on both","Trips/Coast/route.gpx",
            mine=Side("This phone","5 Dec, 09:02 · 51 KB"),theirs=Side("Laptop","3 Dec, 21:14 · 48 KB"),
            choices=versions,footer=note),
        QuestionView("6","big_delete","A big deletion",count=120,some=examples,
            text=if (reverse) "You deleted 120 photos here. Delete them on the storage and every device too?"
                else "120 photos were deleted on another device. Delete them on this phone too?",
            choices=listOf(Choice(if (reverse) "Delete them everywhere" else "Delete them here too","yes",true),
                Choice("No, put them back","no")),
            footer=if (reverse) "“No, put them back” returns them to this phone."
                else "They would go to the holding folder here for 30 days. “No, put them back” returns them to every other device."),
        QuestionView("7","went_back","This library looks restored from an older copy",count=92,some=examples,
            text="92 photos on this phone are older than they were at the last sync. Sending them would replace newer edits on every device.",
            choices=listOf(Choice("Get the newer ones back","no"),Choice("Send the older ones","yes",true)),
            footer="Whatever is replaced goes to a holding folder for 30 days."),
        QuestionView("8","deleted_elsewhere","Deleted on another device",count=3,some=examples,
            text="3 photos on this phone were deleted on another device.",
            choices=listOf(Choice("Put them back","mine"),Choice("Remove them here too","theirs",true)),
            footer="“Put them back” returns them to every device. “Remove them here too” moves them to this phone’s holding folder for 30 days.")
    )
}
