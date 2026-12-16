package org.fotothiki

import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.drawable.Drawable
import android.widget.*

/** A tick box that is partly ticked: a filled box with a bar, the size of the normal box. */
private class PartlyTicked(val like: Drawable, val fill: Int, val bar: Int, val edge: Float) : Drawable() {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    override fun getIntrinsicWidth() = like.intrinsicWidth
    override fun getIntrinsicHeight() = like.intrinsicHeight
    override fun draw(canvas: Canvas) {
        val cx = bounds.exactCenterX()
        val cy = bounds.exactCenterY()
        val half = edge/2
        paint.color = fill
        canvas.drawRoundRect(cx-half,cy-half,cx+half,cy+half,edge/9,edge/9,paint)
        paint.color = bar
        canvas.drawRect(cx-half*0.6f,cy-edge*0.06f,cx+half*0.6f,cy+edge*0.06f,paint)
    }
    override fun setAlpha(alpha: Int) { paint.alpha = alpha }
    override fun setColorFilter(filter: android.graphics.ColorFilter?) { paint.colorFilter = filter }
    @Deprecated("Required by Drawable") override fun getOpacity() = PixelFormat.TRANSLUCENT
}

val kinds = listOf("S3","SFTP","WebDAV")
fun MainActivity.fakePage(title: String, previous: Action = { demo() }, menu: Int = -1) {
    page(title,previous,menu)
    if (!sync.real) hint("FAKE · No connection")
    if (menu >= 0) {
        bottom.getChildAt(0).setOnClickListener { home() }
        bottom.getChildAt(2).setOnClickListener { syncSettings() }
    }
}

/** The login fields of [kind]. Returns what was typed as (access key or user, secret key or password). The fake
 *  demo's fields are inert: it never accepts, displays or retains a login. */
fun MainActivity.loginFields(kind: String, again: Boolean = false, user: String = ""): () -> Pair<String,String> {
    fun box(title: String, secret: Boolean, start: String = "") = field(title, start).apply {
        importantForAutofill = android.view.View.IMPORTANT_FOR_AUTOFILL_NO
        if (secret) inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD
        if (!sync.real) isEnabled = false
    }
    val (first, second) = when (kind) {
        "S3" -> box("Access key",false) to box("Secret key",true)
        "SFTP" -> (if (again) null else box("User",false,user)) to
            box("Its password, once, to install this app’s key"+(if (again) " again" else "")+" (not kept)",true)
        else -> (if (again) null else box("User",false,user)) to box("Password",true)
    }
    return { (first?.text?.toString()?.trim() ?: user) to second.text.toString() }
}

/** "S3 · s3.example.com · photos/library", as the Sync page names a storage (never the login). */
fun Draft.line(): String {
    val host = address.substringAfter("://").substringBefore('/')
    return when (kind) {
        "S3" -> "S3 · $host · " + listOf(bucket, folder).filter { it.isNotBlank() }.joinToString("/")
        "SFTP" -> "SFTP · $address · $folder"
        else -> "WebDAV · " + address.substringAfter("://")
    }
}

/** A field whose [example] is a grey hint in the real app; the fake demo fills it in, as the mockup shows. */
fun MainActivity.entry(title: String, example: String): EditText =
    if (sync.real) field(title).apply { hint = example } else field(title, example)

fun MainActivity.setup(kind: String = "S3") {
    val back = { if (prefs.getBoolean("local",false)) home() else welcome() }
    fakePage("The storage",back)
    hint("1 of 2",top)
    val tabs = panel(body,true)
    kinds.forEach { button(it,tabs,it==kind) { setup(it) } }
    (sync as? RealSync)?.turnOnError?.takeIf { it.isNotEmpty() }?.let { label("!　$it") }
    // The test receives only the non-login fields. The fake never connects.
    val readDraft: () -> Draft = when (kind) {
        "S3" -> {
            val address = entry("Server address","https://s3.example.com")
            val bucket = entry("Bucket","photos")
            val folder = entry("Folder in the bucket (optional)","library")
            val login = loginFields(kind)
            val region = field("Region","us-east-1")
            hint("Address style")
            var inPath = true
            lateinit var style: Button
            style = button("Bucket in the path ▾") {
                inPath = !inPath
                style.text = if (inPath) "Bucket in the path ▾" else "Bucket in the host name ▾"
            }
            val read = {
                val (key, secret) = login()
                Draft(kind,address.text.toString().trim(),bucket.text.toString().trim(),folder.text.toString().trim(),
                    region.text.toString().trim(),pathStyle=inPath,user=key,secret=secret)
            }
            read
        }
        "SFTP" -> {
            val server = entry("Server","files.example.com")
            val port = field("Port","22")
            val folder = entry("Folder on the server","photos/library")
            val login = loginFields(kind)
            val read = {
                val (user, password) = login()
                Draft(kind,server.text.toString().trim(),folder=folder.text.toString().trim(),
                    port=port.text.toString().toIntOrNull() ?: 22,user=user,secret=password)
            }
            read
        }
        else -> {
            val address = entry("Address of the folder","https://cloud.example.com/Photos")
            // #32: an http:// address is tested only once the owner has ticked this, under the warning.
            val warning = hint("The address starts with http://, so the login travels unprotected. Use https:// if the server offers it.")
            val accept = android.widget.CheckBox(this).apply { text = "Send the login over http:// anyway (only on a network you trust)" }
            body.addView(accept)
            fun plain() = address.text.toString().trim().lowercase().startsWith("http://")
            fun shown() {
                val on = plain()
                warning.visibility = if (on) android.view.View.VISIBLE else android.view.View.GONE
                accept.visibility = if (on) android.view.View.VISIBLE else android.view.View.GONE
            }
            address.addTextChangedListener(object : android.text.TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun afterTextChanged(s: android.text.Editable?) = shown()
            })
            shown()
            val login = loginFields(kind)
            val read = {
                val (user, password) = login()
                Draft(kind,address.text.toString().trim(),user=user,secret=password,acceptHttp=plain() && accept.isChecked)
            }
            read
        }
    }
    hint(if (kind=="SFTP") "Check the server’s key before sending your password." else "Use https:// to protect the login.")
    button("Test connection",bottom) {
        val draft = readDraft()
        if (kind=="SFTP" && !sync.real) keyCheck { test(draft) } else test(draft)
    }
    button("Next",bottom) {}.isEnabled = false
    if (!sync.real) button("FAKE · Sync") { demo() }
}

fun MainActivity.keyCheck(host: String = "files.example.com", key: String = "[Fingerprint appears here]",
                         continueAction: Action) {
    val back = { setup("SFTP") }
    fakePage("Is this the right server?",back)
    heading(host)
    label("This phone has not connected to this server before. Check that the key below is your server’s, so the password goes to the right place.")
    row("The server’s key",key)
    label("Compare it with the key your storage provider shows for this server.")
    hint("If you cannot check it, go back.")
    button("Back",bottom,action=back)
    button("It matches, continue",bottom,true,action=continueAction)
}

/** The SFTP server's key, new or changed, as the set-up and Log in again ask about it; [then] tests again. A changed
 *  key is never accepted here: only forgotten, after which the server is checked as a new one (mockup, screen 202). */
fun MainActivity.hostAnswer(q: HostQuestion, back: Action, then: Action) {
    val real = sync as? RealSync ?: return
    if (q.state == "changed") changedKey(q.host, q.saved, q.found.ifEmpty { "(could not be read)" }, back) {
        real.forgetHost(); then()
    }
    else keyCheck(q.host, q.found) { real.trustHost(); then() }
}

fun MainActivity.test(draft: Draft, again: Boolean = false, make: Boolean = false) {
    val back = { if (again) storage() else setup(draft.kind) }
    fakePage("Test connection",back)
    label(if (sync.real && draft.kind.isEmpty()) sync.storageRow()?.line.orEmpty() else if (sync.real) draft.line() else when (draft.kind) {
        "WebDAV" -> "WebDAV · Photos"
        "SFTP" -> "SFTP · files.example.com · photos/library"
        else -> STORE
    })
    (sync as? RealSync)?.hostQuestion = { q -> hostAnswer(q, back) { test(draft,again) } }
    val testing = hint("Testing…")
    val finished: (TestResult) -> Unit = { result ->
        testing.visibility = android.view.View.GONE
        result.lines.forEach { row((if (it.level=="ok") "✓　" else "")+it.text,it.detail) }
        button("Back",bottom,action=back)
        if (!result.ok) {
            val folder = result.missingFolder
            if (folder.isNotEmpty() && sync is RealSync) {
                // SFTP set-up: the folder is missing and its parent is there. Making it is the owner's choice.
                val name = folder.trimEnd('/').substringAfterLast('/').ifEmpty { folder }
                button("Make the folder “$name” on the server") { test(draft,again,make = true) }
            } else hint("Check the server address and login, then test again.")
            button("Test connection",bottom,true) { test(draft,again) }
        } else button(if (again) "Done" else "Next",bottom,true) {
            if (again) storage() else phone(draft)
        }
    }
    if (make && sync is RealSync) (sync as RealSync).makeLibraryFolder(draft,finished) else sync.testConnection(draft,finished)
}

fun MainActivity.phone(draft: Draft) {
    val back = { test(draft) }
    fakePage("This phone",back)
    hint("2 of 2",top)
    val name = field("Name of this phone",prefs.getString("phone","Phone")!!)
    val folder = field("Library folder",libraryName())
    if (sync.real) {
        folder.isEnabled = false  // the library is the folder chosen at first start (Place.kt)
        row("What this phone keeps","Previews only")
    } else row("What this phone keeps",sync.kept().description()+"　Change…") { keep { phone(draft) } }
    button("Back",bottom,action=back)
    val found = sync.found()
    if (found.kind == "other") {
        heading("That folder on the storage is not empty and is not a Fotothiki library.")
        label("Choose an empty folder, so that the sync never touches files that are not its own.")
        return
    }
    val empty = found.kind == "empty"
    if (empty) {
        heading("The storage is empty.")
        label("The whole library will be uploaded. ${found.files.photos()} · ${sizeText(found.size)}.")
        hint("You can keep working. Nothing on this phone is changed.")
    } else {
        heading("The storage already holds a library")
        label("From ${found.devices.joinToString(" and ")}.")
        hint("This phone’s photos will be compared with it. You see the result before anything is copied.")
    }
    if (found.error.isNotEmpty()) { label(found.error); return }
    button(if (empty) "Turn on and start the upload" else "Turn on and compare",bottom,true) {
        prefs.edit().putString("phone",name.text.toString().trim().ifBlank { "Phone" }).apply()
        thumbnails.evictAll()  // a different library may use the same photo names
        sync.setUp(draft,name.text.toString().trim().ifBlank { "Phone" },folder.text.toString())
        if (empty) status() else compare()
    }
}

fun MainActivity.progress(percent: Int) {
    val bar = ProgressBar(this,null,android.R.attr.progressBarStyleHorizontal)
    bar.progress = percent
    place(bar,body,dp(22))
}

fun MainActivity.compare() {
    val stop = { sync.pause(); demo() }
    fakePage("Joining the library",stop)
    if (sync.real) {
        sync.listen { if (sync.status().joinWaits) summary() else compare() }
        if (sync.status().joinWaits) { summary(); return }
    }
    val run = sync.run()
    if (run == null) {
        heading("Comparing…")
        hint("Reading the photos on this phone. Nothing has been copied.")
        button("Stop",bottom,action=stop)
        return
    }
    heading("Comparing · ${run.done} of ${run.files}")
    progress(if (run.files > 0) 100*run.done/run.files else 0)
    label(run.path)
    hint("Reading the photos on this phone. Nothing has been copied.")
    button("Stop",bottom,action=stop)
    if (sync.real) return
    val screen = body
    screen.postDelayed({ if (body === screen && !isDestroyed) summary() },2500)
}

fun MainActivity.summary() {
    fakePage("Joining the library")
    val counts = sync.joinSummary() ?: return
    row("The same here and on the storage　${counts.same}","Nothing to copy")
    row("Only on this phone　${counts.upload}","Will be uploaded · ${sizeText(counts.uploadSize)}")
    val download = if (sync.kept().keeps == "previews") "Will be downloaded as previews"
        else "Will be downloaded · ${sizeText(counts.downloadSize)}"
    row("Only on the storage　${counts.download}",download)
    row("Different here and on the storage　${counts.conflicts}","You are asked, photo by photo")
    row("Here, but deleted on another device　${counts.deletedElsewhere}","You are asked once")
    label("Nothing on this phone is deleted or replaced by joining.")
    if (!counts.fits) {
        hint("This phone has ${sizeText(counts.freeSpace)} free, and the photos to download need ${sizeText(counts.downloadSize)}. Choose which folders to keep here.")
        button("Choose folders…") { loadFolders { folders { if (sync.real) compare() else summary() } } }
    }
    button("Not now",bottom) { demo() }
    button("Start",bottom,true) { sync.startJoin(); status() }.apply {
        isEnabled = counts.fits
        if (!isEnabled) alpha = .45f
    }
}

fun KeepInfo.description() = when (keeps) {
    "previews" -> "Previews only"
    "chosen" -> "Keep chosen folders"
    else -> "Everything"
}

private fun MainActivity.loadFolders(done: Action) {
    val screen = body
    sync.loadKept { if (body === screen && !isDestroyed) done() }
}

fun MainActivity.keep(back: Action) {
    fakePage("Storage sync",back)
    heading("What this phone keeps")
    button("Cancel",bottom,action=back)
    val waiting = ProgressBar(this)
    body.addView(waiting)
    loadFolders {
        body.removeView(waiting)
        val info = sync.kept()
        if (info.error.isNotEmpty()) { label(info.error); return@loadFolders }
        val choices = RadioGroup(this)
        body.addView(choices)
        fun choice(title: String, detail: String) = RadioButton(this).apply {
            id = android.view.View.generateViewId()
            text = "$title\n$detail"
            setPadding(0,dp(8),0,dp(8))
            choices.addView(this)
        }
        val previews = choice("Previews only","Browse and edit without the full photos.")
        val some = choice("Keep chosen folders","Originals in the folders you pick. Previews elsewhere.")
        val all = choice("Everything","Every photo in full · ${sizeText(info.totalSize)}")
        some.isEnabled = info.allowed
        choices.check(when (info.keeps) {
            "previews" -> previews.id
            "chosen" -> some.id
            else -> all.id
        })
        if (!info.allowed) hint(info.reason)
        hint("This phone shows photos only. Videos and other files stay on the storage.")
        button("Apply",bottom,true) {
            when {
                some.isChecked -> folders(back)
                previews.isChecked -> if (sync.setPreviewsOnly(true)) back() else message("Busy.")
                sync.setKept(emptyList()) -> back()
                else -> message("Busy.")
            }
        }
    }
}

private fun MainActivity.folders(back: Action) {
    fakePage("Keep chosen folders",back)
    val info = sync.kept()
    button("Cancel",bottom,action=back)
    if (info.error.isNotEmpty() || !info.allowed) {
        label(info.error.ifEmpty { info.reason })
        return
    }
    val unchecked = info.folders.filterNot { it.kept && info.keeps != "previews" }.map { it.path }.toMutableSet()
    val children = info.folders.groupBy { it.path.substringBeforeLast('/',"") }
    val accent = theme.obtainStyledAttributes(intArrayOf(android.R.attr.colorAccent)).run {
        getColor(0,0).also { recycle() }
    }
    val boxes = info.folders.associateWith { row ->
        CheckBox(this).apply {
            setPadding(0,dp(6),0,dp(6))
            body.addView(this)
            (layoutParams as LinearLayout.LayoutParams).marginStart = dp(18*row.path.count { it=='/' })
        }
    }
    val normals = boxes.values.associateWith { checkNotNull(it.buttonDrawable) }
    val partly = mutableSetOf<String>()
    val total = heading("")
    val note = hint("")
    button("Apply",bottom,true) {
        val skip = info.exclusions(unchecked)
        if (!sync.setKept(skip)) message("Busy.") else back()
    }
    fun update() {
        // The parent is unticked when its last child is unticked, including its loose files.
        info.folders.asReversed().forEach { row ->
            val sub = children[row.path].orEmpty()
            if (sub.isNotEmpty()) {
                if (sub.all { it.path in unchecked }) unchecked.add(row.path) else unchecked.remove(row.path)
            }
        }
        boxes.forEach { (row,box) ->
            box.isChecked = row.path !in unchecked
            val partial = box.isChecked && unchecked.any { it.startsWith(row.path+"/") }
            if (partial) partly.add(row.path) else partly.remove(row.path)
            val name = row.path.substringAfterLast('/')
            box.text = "$name　${row.files.photos()} · ${sizeText(row.size)}"
            val normal = normals.getValue(box)
            box.buttonDrawable = if (partial) PartlyTicked(normal,accent,dark,dp(18).toFloat()) else normal
            if (android.os.Build.VERSION.SDK_INT >= 30) box.stateDescription = if (partial) "Partly kept" else null
        }
        val skip = info.exclusions(unchecked)
        val size = info.keptBytes(skip)
        total.text = "${sizeText(size)} in full"
        val warnings = mutableListOf<String>()
        if (info.freeSpace >= 0) warnings.add("${sizeText(info.freeSpace)} free on this phone.")
        if (info.freeSpace >= 0 && size > info.freeSpace + info.hereSize)
            warnings.add("That is more than fits on this phone.")
        for (row in info.folders.filter { it.path in skip }) {
            val sub = children[row.path].orEmpty()
            val loose = row.files - sub.sumOf { it.files }
            if (sub.isNotEmpty() && loose > 0)
                warnings.add("Files directly in “${row.path}” are not kept here either.")
        }
        warnings.add("Other folders keep previews.")
        note.text = warnings.joinToString("\n")
    }
    boxes.forEach { (row,box) ->
        box.setOnClickListener {
            // As on the desktop, tapping a partly kept folder keeps all of it.
            val keep = box.isChecked || row.path in partly
            for (f in info.folders) {
                if (f.path == row.path || f.path.startsWith(row.path+"/")) {
                    if (keep) unchecked.remove(f.path) else unchecked.add(f.path)
                }
            }
            update()
        }
    }
    update()
}
