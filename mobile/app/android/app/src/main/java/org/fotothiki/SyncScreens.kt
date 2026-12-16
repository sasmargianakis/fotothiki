package org.fotothiki

import android.graphics.ColorMatrix
import android.graphics.ColorMatrixColorFilter
import android.graphics.Paint
import android.view.View
import android.widget.*

private data class Problem(val title: String, val detail: String, val action: String = "")
private val stops = linkedMapOf(
    "missing" to Problem("The library folder is not there","Pictures/Fotothiki · Check the folder and allow access. Nothing was synced and nothing was deleted.","Check again"),
    "empty" to Problem("The library folder is empty","It had 240 photos at the last sync. Check that the right folder is available. Nothing was changed.","Check again"),
    "gone" to Problem("The storage does not hold this library any more","The folder is empty or was replaced. Check the storage copy. Your photos here are untouched.","Check again"),
    "other" to Problem("The storage holds another library than this one","Nothing was changed. Check the address in Settings.","Settings…"),
    "login" to Problem("The storage did not accept the login","Was the key or password changed? Nothing was changed.","Log in again…"),
    "server" to Problem("The server is not the one this app knows","The server’s identity changed. No login was sent. Check the new key with your provider.","Settings…"),
    "full" to Problem("The storage is full","12 changes are waiting. Free space on the storage, then sync again.","Try now"),
    "older" to Problem("This phone’s sync data is older than what it already sent","Its data was restored or copied. Joining never deletes or replaces anything here.","Join again…"),
    "newer" to Problem("The library on the storage was written by a newer Fotothiki","Update Fotothiki on this phone to sync again. Nothing was changed.")
)

fun MainActivity.demo() {
    if (sync.real) {
        if (sync.status().state == "off") setup() else status()
        return
    }
    fakePage("Sync",{home()},1)
    fun example(key: String) { sync.example(key); status() }
    heading("Storage sync")
    button("Set up…") { setup() }
    button("Test connection · The storage did not accept the login") {
        sync.example("failed")
        test(Draft("S3",STORE))
    }
    button("The storage already holds a library") { sync.example("library"); phone(Draft("S3",STORE)) }
    button("Joining the library · Choose folders…") { sync.example("tooBig"); summary() }
    button("The storage is empty.") { sync.example("blank"); phone(Draft("WebDAV","Photos")) }
    button("That folder on the storage is not empty and is not a Fotothiki library.") { sync.example("unrelated"); phone(Draft("S3",STORE)) }
    button("What this phone keeps") { keep { demo() } }
    button("Library") { fakeLibrary() }
    button("Full size") { original("loading") }
    button("This photo is not on this phone.") { original("offline") }
    button("1 change waiting") { original("edited") }
    heading("Sync")
    listOf("ok" to "Everything is in sync","manual" to "Not synced · 12 changes waiting",
        "running" to "Syncing · 5 of 12","upload" to "First upload to the storage",
        "offline" to "The storage can’t be reached","wifi" to "Waiting for Wi-Fi",
        "questions" to "8 questions wait for your answer").forEach { (key,title) ->
        button(title) { example(key) }
    }
    button("A big deletion · Delete them everywhere") { sync.example("reverse"); question(5) }
    stops.forEach { (key,p) -> button(p.title) { example(key) } }
    button("Delete photo?") { fakeDelete() }
    button("Holding folder") { fakeHeld(false) }
    button("Settings") { syncSettings() }
    button("Free up space…") { free() }
    button("Turn off storage sync…") { turnOff() }
    kinds.forEach { kind -> button("Log in again… · $kind") { login(kind) } }
    button("The server’s key has changed") { changedKey() }
}

fun MainActivity.status() {
    fakePage("Sync",{ if (sync.real) home() else demo() },1)
    button("Settings",top) { syncSettings() }
    sync.listen { status() }
    val state = sync.status()
    val run = sync.run()
    val stop = stops[state.problem]
    val real = sync as? RealSync
    if (real != null && state.state == "off") {
        if (real.turningOn) { heading("Turning on…"); hint("Nothing on this phone is changed."); return }
        setup(); return
    }
    if (sync.real && (state.joinWaits || (state.joining && !state.firstUpload && state.state == "comparing"))) {
        compare(); return
    }
    when {
        state.firstUpload && run != null -> {
            heading("First upload to the storage"+if (state.paused) " paused" else "")
            progress(if (run.size > 0) (100*run.doneSize/run.size).toInt() else 0)
            label("${sizeText(run.doneSize)} of ${sizeText(run.size)} · ${run.done} of ${run.files} photos")
            if (state.paused) {
                hint("It carries on where it stopped when you press Resume.")
                button("Resume",primary=true) { sync.syncNow() }
            } else {
                hint("↑ "+run.path)
                button("Pause") { sync.pause() }
                hint("It carries on where it stopped.")
            }
            return
        }
        stop != null -> {
            heading("!　"+stop.title)
            label(if (sync.real && state.message.isNotBlank()) state.message else stop.detail)
            if (stop.action.isNotEmpty()) button(stop.action) {
                when (state.problem) {
                    "login" -> login("S3")
                    "server" -> changedKey()
                    "other" -> storage()
                    "older" -> { sync.example("compare"); compare() }
                    else -> sync.syncNow()
                }
            }
        }
        sync.real && state.problem.isNotEmpty() && state.problem !in listOf("offline","wifi") -> {
            heading("!　Could not sync")
            label(state.message)
            button("Try now") { sync.syncNow() }
        }
        state.questions > 0 -> {
            heading(if (state.questions == 1) "1 question waits for your answer" else "${state.questions} questions wait for your answer")
            hint("Everything else is in sync. Those photos stay as they are on every device until you answer.")
            button("Answer…") { question(0) }
        }
        state.problem == "wifi" -> {
            heading("Waiting for Wi-Fi")
            val waiting = if (!sync.real) "12 changes waiting · " else if (state.waiting == 0) ""
                else if (state.waiting == 1) "1 change waiting · " else "${state.waiting} changes waiting · "
            hint("${waiting}Wi-Fi only is on. Connect to Wi-Fi or change it in Settings.")
            button("Settings…") { syncSettings() }
        }
        state.problem == "offline" -> {
            heading("The storage can’t be reached")
            val waiting = if (state.waiting == 1) "1 change" else "${state.waiting} changes"
            hint(if (sync.preferences().automatic) "$waiting waiting go up when it is back. Tries again every few minutes. You can keep working."
                else "$waiting waiting · You can keep working.")
            button("Try now") { sync.syncNow() }
        }
        run != null -> {
            heading(if (run.phase == "moving") "Syncing · ${run.done} of ${run.files}" else "Looking for changes…")
            progress(if (run.files > 0) 100*run.done/run.files else 0)
            hint("↓ "+run.path)
            button("Stop") { sync.pause() }
        }
        else -> {
            if (state.waiting == 0) {
                heading("✓　Everything is in sync")
                hint("Last synced ${whenText(state.lastSync)}"+if (state.automatic) " · syncs by itself a minute after you stop making changes" else "")
            } else {
                heading("Not synced · "+if (state.waiting == 1) "1 change waiting" else "${state.waiting} changes waiting")
                hint((if (state.automatic) "Syncs by itself shortly" else "Sync is set to “Only when I press Sync”")+" · last synced ${whenText(state.lastSync)}")
            }
            button("Sync now") { sync.syncNow() }
        }
    }
    heading("Storage")
    val store = sync.storageRow()
    if (store != null) row(if (!sync.real && state.problem=="server") "SFTP · files.example.com · photos/library" else store.line,
        "Held for ${store.days} days · ${store.heldFiles} ${if (store.heldFiles == 1) "file" else "files"}　View") { fakeHeld(true) }
    val devices = sync.devices()
    if (devices.isNotEmpty()) heading("Devices")  // known after the first contact with the storage
    for (device in devices) {
        if (device.me) row("This phone · "+device.name,sync.kept().description()+" · Held for ${store?.days ?: 30} days　View") { fakeHeld(false) }
        else row(device.name,"Last synced "+whenText(device.synced))
    }
}

private fun MainActivity.question(index: Int) {
    val items = sync.questions()
    if (items.isEmpty()) { status(); return }
    val i = index.coerceIn(items.indices)
    val q = items[i]
    fakePage("Question ${i+1} of ${items.size}",{status()})
    button("‹",top) { question(i-1) }.isEnabled = i>0
    button("›",top) { question(i+1) }.isEnabled = i<items.lastIndex
    heading(q.title)
    // A settings file stands for its photo: "Grid/.fotothiki/Grid05.jpg.json" is "Grid/Grid05.jpg".
    if (q.path.isNotEmpty()) hint(Regex("(^|/)\\.fotothiki/(.+)\\.json$").replace(q.path) { it.groupValues[1]+it.groupValues[2] })
    if (q.text.isNotEmpty()) label(q.text)
    fun choose(choice: Choice) {
        sync.answer(q.id,choice.answer)
        question(i)
    }
    if (q.kind=="edits") {
        val pair = panel(body,true)
        listOfNotNull(q.theirs,q.mine).forEachIndexed { n,side ->
            val column = panel(pair)
            column.layoutParams = LinearLayout.LayoutParams(0,-2,1f)
            fun image(parent: LinearLayout,height: Int): View {
                if (sync.real) {
                    val v = ImageView(this)
                    v.scaleType = ImageView.ScaleType.FIT_CENTER
                    v.contentDescription = side.device
                    parent.addView(v, LinearLayout.LayoutParams(-1,dp(height)))
                    val photo = side.photo
                    if (photo != null) {
                        val edits = side.edits?.let { org.json.JSONObject(it).toString() }
                        work({ call("render_side",photo,edits,if (height > 200) 1200 else 500)!!.toJava(ByteArray::class.java) }) {
                            v.setImageBitmap(android.graphics.BitmapFactory.decodeByteArray(it,0,it.size))
                        }
                    }
                    return v
                }
                val v = art(height,parent,0)
                if (n==1) v.setLayerType(View.LAYER_TYPE_SOFTWARE,Paint().apply {
                    colorFilter = ColorMatrixColorFilter(ColorMatrix().apply { setSaturation(0f) })
                })
                return v
            }
            image(column,180).setOnClickListener {
                fakePage(side.device,{question(i)})
                image(body,400).setOnClickListener { question(i) }
                hint(side.note)
                button("Back") { question(i) }
            }
            label(side.device,column)
            hint(side.note,column)
            button(q.choices[n].label,column) { choose(q.choices[n]) }
        }
    } else {
        when (q.kind) {
            "deleted","two_places" -> art()
            "face" -> label("🙂",size=72).gravity = android.view.Gravity.CENTER
        }
        listOfNotNull(q.theirs,q.mine).forEach { row(it.device,it.note) }
        q.some.forEachIndexed { n,path -> if (sync.real) label(path) else row(path,if (n==0) "46 MB" else "8 MB") }
        if (q.count>0) button("Show all photos　›") {
            fakePage(q.title,{question(i)})
            sync.files(q.id).forEach { label(it) }
            button("Back",bottom) { question(i) }
        }
        q.choices.forEach { choice -> button(choice.label,danger=choice.danger) { choose(choice) } }
    }
    if (q.footer.isNotEmpty()) hint(q.footer)
    button("Later",bottom) { status() }
}

fun MainActivity.fakeLibrary() {
    fakePage("Library",{demo()},0)
    art(168)
    row("▾　Trips","162 photos")
    listOf("　　Harbour" to 42,"　　Coast" to 120,"Family" to 218,"Archives" to 180).forEach { (name,n) ->
        row(name,n.photos()+if (n==218) "　›" else "　☁　›") { fakeAlbum(false) }
    }
    hint("☁　Only previews are here")
    button("Add camera photos…") { home() }
}

fun MainActivity.sampleGrid(rows: Int) {
    repeat(rows) { r ->
        val line = panel(body,true)
        repeat(3) { c ->
            val index = r*3+c
            art(114,line,index).apply {
                cloud = index%4 != 2
                setOnClickListener { original(if (cloud) "preview" else "full") }
            }
        }
    }
}

fun MainActivity.fakeAlbum(keeping: Boolean) {
    fakePage("Harbour",{fakeLibrary()},0)
    hint("Trips　/　Harbour　 ·　42 photos")
    sampleGrid(if (keeping) 2 else 4)
    if (keeping) {
        heading("Keep on this phone")
        label("42 photos · 1.9 GB")
        progress(50)
        hint("21 of 42 · Getting the full photos from the storage…")
        button("Stop") { sync.pause(); fakeAlbum(false) }
    } else {
        hint("☁　Only a preview is here")
        button("Keep on this phone") { keep { fakeAlbum(false) } }
    }
}

fun MainActivity.original(mode: String) {
    fakePage("Boat.ARW",{fakeAlbum(false)})
    val picture = art(if (mode=="full") 400 else 240,index=0)
    picture.cloud = mode != "full"
    picture.setOnClickListener {
        val visibility = if (top.visibility == View.VISIBLE) View.GONE else View.VISIBLE
        top.visibility = visibility
        bottom.visibility = visibility
        repeat(body.childCount) { if (body.getChildAt(it) !== picture) body.getChildAt(it).visibility = visibility }
    }
    fun load() { sync.fullSize(BOAT,false); original("loading") }
    when (mode) {
        "loading" -> {
            heading("Getting the photo from the storage…")
            progress(40)
            label("18 of 46 MB")
            button("Cancel") { sync.pause(); original("preview") }
            picture.postDelayed({ if (picture.isAttachedToWindow) original("full") },2400)
            return
        }
        "offline" -> {
            heading("This photo is not on this phone.")
            label("Connect to the storage to open it in full.")
            button("Try now") { load() }
            button("View preview") { original("preview") }
        }
        "edited" -> {
            row("1 change waiting","Your edit goes up with the next sync. Studio PC picks it up when it syncs.")
            button("Sync now") { sync.syncNow(); status() }
        }
        "full" -> {
            picture.zoom = true
            row("100%","Full photo · 46 MB　Fit") { picture.zoom = !picture.zoom; picture.invalidate() }
            button("Keep on this phone") { sync.fullSize(BOAT,true); fakeAlbum(true) }
        }
        else -> row("☁　Preview","1 of 42　Full size　↗") { load() }
    }
    button("Tags",bottom) {
        fakePage("Tags",{original(mode)})
        art(190)
        row("Harbour　×　　 Sunset　×")
        field("Add a tag","sea")
        row("sea kayak","12 photos　+") { original("edited") }
        row("sea","New tag　+") { original("edited") }
        hint("Tags added on either device are kept.")
        button("Done",bottom,true) { original("edited") }
    }
    button("Edit",bottom) {
        fakePage("Edit",{original(mode)})
        val image = art(195,index=0)
        val tools = panel(body,true)
        label("Light",tools)
        val bars = mutableListOf<SeekBar>()
        val auto = listOf(54,56,32,65,54,47)
        button("Auto",tools) { bars.forEachIndexed { i,b -> b.progress = auto[i] } }
        button("Reset",tools) { bars.forEach { it.progress = 50 } }
        listOf("Exposure","Contrast","Highlights","Shadows","Whites","Blacks").forEachIndexed { i,name ->
            val title = hint(name+"　"+listOf("+0.40","+12","−35","+30","+8","−5")[i])
            val bar = SeekBar(this).apply {
                progress = auto[i]
                setOnSeekBarChangeListener(object: SeekBar.OnSeekBarChangeListener {
                    override fun onProgressChanged(b: SeekBar, p: Int, user: Boolean) {
                        title.text = name+"　"+if (i==0) "%+.2f".format((p-50)/10.0) else "%+d".format((p-50)*2)
                        image.alpha = .5f+p/200f
                    }
                    override fun onStartTrackingTouch(b: SeekBar) {}
                    override fun onStopTrackingTouch(b: SeekBar) {}
                })
            }
            bars.add(bar)
            body.addView(bar)
        }
        hint("Editing the preview · Hold to see before")
        button("Cancel",bottom) { original(mode) }
        button("Done",bottom,true) { original("edited") }
    }
    button("Export",bottom) {
        fakePage("Export",{original(mode)})
        art(175)
        heading("JPEG")
        val sizes = RadioGroup(this)
        body.addView(sizes)
        val full = RadioButton(this).apply { id = View.generateViewId(); text = "Full size　6000 × 4000" }
        sizes.addView(full)
        sizes.addView(RadioButton(this).apply { id = View.generateViewId(); text = "Long edge　2048 px" })
        sizes.check(full.id)
        body.addView(Switch(this).apply { text = "Include location" })
        hint("The full photo will be downloaded · 46 MB.")
        button("Cancel",bottom) { original(mode) }
        button("Export",bottom,true) {
            sync.fullSize(BOAT,false)
            fakePage("Export",{original(mode)})
            art()
            heading("Exporting 1 photo")
            progress(59)
            hint("Making a JPEG with your edits…")
            button("Cancel") { original(mode) }
            val screen = body
            screen.postDelayed({
                if (body === screen && !isDestroyed) {
                    fakePage("Export",{original(mode)})
                    art()
                    heading("Photo exported")
                    label("Pictures/Exports/Boat.jpg")
                    hint(if (full.isChecked) "6000 × 4000 · 6.2 MB · No location" else "2048 × 1365 · No location")
                    button("Share…",primary=true) { message("FAKE · No connection") }
                    hint("Choose an app in Android to share this copy.")
                    button("Done",bottom) { original(mode) }
                }
            },1600)
        }
    }
    button("Delete",bottom) { fakeDelete() }
}
