package org.fotothiki

import android.content.Intent
import android.graphics.BitmapFactory
import android.provider.OpenableColumns
import android.view.View
import android.view.ViewGroup
import android.widget.*
import org.json.JSONArray
import java.io.File

open class PhotoImage(context: android.content.Context) : ImageView(context) {
    var cloud = false
    override fun onDraw(canvas: android.graphics.Canvas) {
        super.onDraw(canvas)
        if (cloud) drawCloud(canvas)
    }
}

/** A grid cell as tall as it is wide, at any screen width. */
class Square(context: android.content.Context) : PhotoImage(context) {
    override fun onMeasure(widthSpec: Int, heightSpec: Int) = super.onMeasure(widthSpec,widthSpec)
}

fun MainActivity.refresh(next: Action) = work({
    val entries = JSONArray(call("photos").toString())
    List(entries.length()) {
        val item = entries.getJSONArray(it)
        Photo(item.getString(0), item.getJSONArray(1).strings(), item.getBoolean(2))
    }
}) { library = it; next() }

/** Storage sync is on (the real one); the library pages then drop "This phone only" and "Set up…". */
fun MainActivity.syncOn() = sync.real && sync.status().state != "off"

fun MainActivity.home(byTag: Boolean = false) {
    page("Library",menu=0)
    redraw = { home(byTag) }
    val on = syncOn()
    val real = sync as? RealSync
    val version = real?.libraryVersion
    if (real != null) sync.listen { if (syncOn() != on || real.libraryVersion != version) home(byTag) }
    refresh {
        val tabs = panel(body,true)
        button("Folders",tabs,!byTag) { home() }
        button("Tags",tabs,byTag) { home(true) }
        if (!byTag) {
            if (!on) {
                if (library.none { it.cloud }) heading("This phone only")
                hint("Storage sync is off. Keep a separate backup.")
            }
            library.firstOrNull()?.let { photo ->
                val cover = PhotoImage(this)
                cover.cloud = photo.cloud
                cover.contentDescription = photo.description
                cover.scaleType = ImageView.ScaleType.CENTER_CROP
                place(cover,body,dp(168))
                cover.setOnClickListener { viewPhoto(library,0) { home() } }
                drawPhoto(cover,photo,1200)
            }
        }
        if (byTag) {
            library.flatMap { it.tags }.distinct().sorted().forEach { tag ->
                val items = library.filter { tag in it.tags }
                val mark = if (items.any { it.cloud }) "　☁" else ""
                row("$tag$mark　›",items.size.photos()) { album(tag,items,true) }
            }
        } else folderRows(library)
        if (library.any { it.cloud }) hint("☁　Only previews are here")
        button("Add camera photos…",primary=true) { addPhotos() }
        if (!on) button("Set up…") { setup() }
    }
}

/** [picked]: the photos (by path) chosen with Select when the album is drawn again after a sync; [picking]: Select
 *  was on. A sync that changed nothing in the album keeps the page as it is. */
fun MainActivity.album(name: String, items: List<Photo>, byTag: Boolean = false, copied: Int = 0, keeping: Boolean = false,
                       picked: Set<String> = emptySet(), picking: Boolean = false) {
    // A Keep of this folder that stopped at a photo while the page was not open: that photo's page, as it is
    // shown when the page is open (Try now carries on with the photos left).
    val keeper = sync as? RealSync
    keeper?.keepFailed?.takeIf { !byTag && it.name == name }?.let { run ->
        keeper.keepFailed = null
        val left = run.paths.drop(run.done).mapNotNull { p -> library.find { it.path == p } }
        val photo = left.firstOrNull { it.path == run.failed }
        if (photo != null) {
            unavailable(photo, { refresh { album(name, library.filter { it.folder == name }) } }) {
                album(name, left, keeping = true)
            }
            return
        }
    }
    page(name.substringAfterLast('/').ifEmpty { TOP },{ home(byTag) },0)
    val screen = body
    val back = { refresh { album(name, library.filter { if (byTag) name in it.tags else it.folder == name }, byTag) } }
    hint(name.ifEmpty { TOP }.replace("/","　/　")+"　 ·　"+items.size.photos())
    if (copied > 0 && syncOn()) row("${copied.photos()} copied","They are sent to your other devices at the next sync.")
    else if (copied > 0) {
        row("${copied.photos()} copied","This phone only. Turn on Storage sync to send them to your other devices.")
        button("Set up…") { setup() }
    }
    val cloud = items.filter { it.cloud }
    if (!byTag && name.isNotEmpty()) button("Add camera photos…") { folder = name; addPhotos() }
    // Keep only visible rows in memory.
    val header = root.getChildAt(1)
    header.layoutParams = LinearLayout.LayoutParams(-1,-2)
    val chosen = items.indices.filter { items[it].path in picked }.toMutableSet()
    var selecting = picking
    var keepShown: () -> Unit = {}  // the footer's Keep follows the selection (set below when it is there)
    val select = button(if (!selecting) "Select" else if (chosen.isEmpty()) "Cancel" else "Done · ${chosen.size}",top) {}
    val grid = GridView(this).apply {
        // As many columns as fit, at least 3 on a phone held upright; reflows by itself when the phone turns.
        numColumns = GridView.AUTO_FIT
        columnWidth = dp(116)
        horizontalSpacing = dp(3)
        verticalSpacing = dp(3)
        adapter = object : BaseAdapter() {
            override fun getCount() = items.size
            override fun getItem(position: Int) = items[position]
            override fun getItemId(position: Int) = position.toLong()
            override fun getView(position: Int, recycled: View?, parent: ViewGroup): View {
                val photo = items[position]
                val view = recycled as? Square ?: Square(this@album).apply {
                    layoutParams = AbsListView.LayoutParams(-1,-2)
                    scaleType = ImageView.ScaleType.CENTER_CROP
                }
                view.cloud = photo.cloud
                view.contentDescription = photo.description
                view.alpha = if (position in chosen) 0.45f else 1f
                view.isSelected = position in chosen
                view.setImageDrawable(null)
                drawPhoto(view,photo,360)
                return view
            }
        }
        setOnItemClickListener { _,view,index,_ ->
            if (!selecting) viewPhoto(items,index,back)
            else {
                if (!chosen.add(index)) chosen.remove(index)
                view.isSelected = index in chosen
                view.alpha = if (view.isSelected) 0.45f else 1f
                select.text = if (chosen.isEmpty()) "Cancel" else "Done · ${chosen.size}"
                keepShown()
            }
        }
    }
    select.isEnabled = items.isNotEmpty()
    select.setOnClickListener {
        if (selecting && chosen.isNotEmpty()) viewPhoto(chosen.sorted().map { items[it] },0,back)
        else {
            selecting = !selecting
            select.text = if (selecting) "Cancel" else "Select"
            keepShown()
        }
    }
    root.addView(grid,2,LinearLayout.LayoutParams(-1,0,1f))
    // A sync changed the library: read it again, and draw the album again only if what it shows changed, keeping
    // what was selected. A Keep started meanwhile (or another page) wins over a reading begun before it.
    (sync as? RealSync)?.let { real ->
        var seen = real.libraryVersion
        sync.listen {
            if (real.libraryVersion != seen) {
                seen = real.libraryVersion
                val runs = keepRuns
                refresh {
                    if (body !== screen || keepRuns != runs) return@refresh
                    val now = library.filter { if (byTag) name in it.tags else it.folder == name }
                    if (now == items) grid.invalidateViews()  // the same photos: only their tiles may be new
                    else album(name, now, byTag, picked = chosen.map { items[it].path }.toSet(), picking = selecting)
                }
            }
        }
    }
    if (cloud.isNotEmpty()) {
        val footer = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(14),0,dp(14),0)
        }
        root.addView(footer,3)
        hint("☁　Only a preview is here",footer)
        // A Keep of this folder still under way (the page was left and opened again): show it, do not start another.
        val running = (sync as? RealSync)?.keeping?.takeIf { !byTag && it.name == name && !it.over && !it.stopped }
        if (keeping || running != null) keepAlbum(name,cloud,footer,back)
        else if (!byTag) {
            // Selecting with photos chosen: Keep acts on the chosen previews only, and says how many.
            fun picked() = chosen.sorted().map { items[it] }.filter { it.cloud }
            val keep = button("Keep on this phone",footer) {
                val those = if (selecting && chosen.isNotEmpty()) picked() else cloud
                if (!syncOn()) message(PREVIEW_OFF) else if (those.isNotEmpty()) keepAlbum(name,those,footer,back)
            }
            keepShown = {
                val n = picked().size
                keep.text = if (selecting && chosen.isNotEmpty()) "Keep ${n.photos()} on this phone" else "Keep on this phone"
                keep.isEnabled = !(selecting && chosen.isNotEmpty() && n == 0)
            }
            keepShown()
        }
    }
}

/** Keep the album's preview-only photos, one at a time. The run itself is RealSync's (#58): this page only shows
 *  it, so neither a redraw nor a refresh queued before it began ends it. Stop leaves completed originals in place. */
private fun MainActivity.keepAlbum(name: String, photos: List<Photo>, footer: LinearLayout, back: Action) {
    val real = sync as? RealSync ?: run { message(PREVIEW_OFF); return }
    val screen = body
    // Each kept original changes the library, and the folder's listener would redraw the page after every photo
    // (and lose its scroll position). The back() at the end draws the folder again with its listener. keepRuns tells a
    // reading the listener began before this not to draw the page again either.
    sync.listen(null)
    keepRuns++
    val run = real.keeping?.takeIf { it.name == name && !it.over && !it.stopped }
        ?: real.keepPhotos(name, photos.map { it.path })
    val size = run.paths.size
    footer.removeAllViews()
    label("Keep on this phone",footer,18)
    val total = label(size.photos(),footer)
    sync.loadKept {
        val folder = sync.kept().folders.find { it.path == name }
        if (body === screen && folder != null && folder.files == size)
            total.text = "${size.photos()} · ${sizeText(folder.size)}"
    }
    val bar = ProgressBar(this,null,android.R.attr.progressBarStyleHorizontal).apply { max = size }
    place(bar,footer,dp(22))
    val count = hint("",footer)
    button("Stop",footer) { run.stop(); back() }
    fun show() {
        bar.progress = run.done
        count.text = "${run.done} of $size · Getting the full photos from the storage…"
    }
    run.shown = shown@{ kept ->
        if (isDestroyed) return@shown
        if (kept.isNotEmpty()) thumbnails.remove(kept)  // whatever page is open: the tile is the original's now
        if (body !== screen) return@shown              // another page; the run goes on without this one
        if (!run.over) show()
        else if (run.failed.isNotEmpty()) {
            val left = run.paths.drop(run.done).mapNotNull { p -> photos.find { it.path == p } ?: library.find { it.path == p } }
            val photo = left.firstOrNull { it.path == run.failed } ?: return@shown
            if (real.keepFailed === run) real.keepFailed = null
            unavailable(photo,back) { album(name,left,keeping=true) }
        } else if (!run.stopped) back()
    }
    show()
}

fun MainActivity.addPhotos() {
    val cancel = { selection = emptyList<android.net.Uri>(); home() }
    page("Add camera photos",cancel)
    heading("Choose photos")
    hint("Open Android’s file picker to choose which camera photos to copy. They keep their names.")
    button("Choose photos…") {
        // Not the photo picker: from Android 13 on it gives the app a number instead of the file name
        // (Mosaic.dng arrived as 11478.dng). The owner chose real names over the photo grid, 2026-12-13.
        val picker = Intent(Intent.ACTION_OPEN_DOCUMENT).setType("image/*")
            .addCategory(Intent.CATEGORY_OPENABLE).putExtra(Intent.EXTRA_ALLOW_MULTIPLE,true)
            .putExtra(Intent.EXTRA_LOCAL_ONLY,true)
        try {
            startActivityForResult(picker,1)
        } catch (_: android.content.ActivityNotFoundException) {
            message("This phone has no file picker.")
        }
    }
    selection.chunked(3).forEach { group ->
        val line = panel(body,true)
        group.forEach { uri ->
            val image = ImageView(this)
            image.scaleType = ImageView.ScaleType.CENTER_CROP
            place(image,line,dp(100))
            work({ contentResolver.loadThumbnail(uri,android.util.Size(320,320),null) }) {
                image.setImageBitmap(it)
            }
        }
    }
    val count = selection.size
    val input = field("Copy ${count.photos()} to",folder)
    val folders = library.map { it.folder }.filter { it.isNotEmpty() }.distinct().toTypedArray()
    if (folders.isNotEmpty()) button("Change…") {
        android.app.AlertDialog.Builder(this).setItems(folders) { _, i -> input.setText(folders[i]) }.show()
    }
    hint("The photos in Camera stay where they are.")
    button("Cancel",bottom,action=cancel)
    button("Copy ${count.photos()}",bottom,true) {
        folder = input.text.toString().trim()
        if (folder.split('/').any { it.isBlank() || it.startsWith(".") }) {
            message("Choose a folder in the library.")
            return@button
        }
        val chosen = selection
        val destination = folder
        page("Add camera photos",{})
        label("Copy ${count.photos()}")
        body.addView(ProgressBar(this))
        work({
            chosen.count { uri ->
                runCatching {
                    val column = OpenableColumns.DISPLAY_NAME
                    val name = contentResolver.query(uri,arrayOf(column),null,null,null)?.use {
                        if (it.moveToFirst()) it.getString(0) else null
                    } ?: "Photo.jpg"
                    val tmp = File.createTempFile("picked",".tmp",cacheDir)
                    requireNotNull(contentResolver.openInputStream(uri)).use { source ->
                        tmp.outputStream().use { source.copyTo(it) }
                    }
                    index(listOf(call("import_file",tmp.path,destination,name).toString()))
                }.isSuccess
            }
        }) { copied ->
            selection = emptyList()
            if (copied != count) message("${copied.photos()} copied. Some photos could not be opened.")
            refresh { album(destination,library.filter { it.folder == destination },copied=copied) }
        }
    }.isEnabled = count > 0
}

fun MainActivity.drawPhoto(image: ImageView, photo: Photo, edge: Int, values: String? = null) {
    val version = Any()
    image.tag = version
    // A sync may have brought new edits or a new thumbnail for a photo whose path did not change.
    (sync as? RealSync)?.libraryVersion?.let { if (it != thumbnailsVersion) { thumbnails.evictAll(); thumbnailsVersion = it } }
    if (edge == 360) thumbnails.get(photo.path)?.let { image.setImageBitmap(it); return }
    work({
        if (image.tag !== version) null else {
            val data = call("render",photo.path,edge,values)!!.toJava(ByteArray::class.java)
            BitmapFactory.decodeByteArray(data,0,data.size)
        }
    }) {
        if (image.tag === version && it != null) {
            if (edge == 360) thumbnails.put(photo.path,it)
            image.setImageBitmap(it)
        }
    }
}

fun MainActivity.picture(photo: Photo, height: Int, badge: Boolean = false): ImageView {
    val image = PhotoImage(this)
    image.cloud = badge && photo.cloud
    image.contentDescription = photo.description
    thumbnails.get(photo.path)?.let { image.setImageBitmap(it) }
    image.setBackgroundColor(0xff101010.toInt())
    place(image,body,dp(height))
    drawPhoto(image,photo,1200)
    return image
}

/** Show a folder's own photos as well as any nested albums. */
private fun MainActivity.folderRows(photos: List<Photo>, prefix: String = "", indent: String = "") {
    photos.groupBy { it.folder.removePrefix(prefix).substringBefore('/') }.toSortedMap().forEach { (name,items) ->
        val path = prefix+name
        val (here,below) = items.partition { it.folder == path }
        val mark = if (items.any { it.cloud }) "　☁" else ""
        val start = if (below.isEmpty()) "" else "▾　"
        val end = if (here.isEmpty()) "" else "　›"
        val open: Action? = if (here.isEmpty()) null else ({ album(path,here) })
        row("$indent$start${name.ifEmpty { TOP }}$mark$end",items.size.photos(),open)
        if (below.isNotEmpty()) folderRows(below,"$path/","$indent　　")
    }
}

/** Photos directly in the library folder, shown as one album; nothing can be added there. */
private const val TOP = "Library"

private val Photo.description get() = if (cloud) "$name · Only a preview is here" else name

fun MainActivity.viewPhoto(list: List<Photo>, index: Int, back: Action) {
    val photo = library.firstOrNull { it.path == list[index].path } ?: list[index]
    val reopen = { viewPhoto(list,index,back) }
    page(photo.name,back)
    hint(photo.folder,top)
    val image = ImageView(this)
    image.contentDescription = photo.name
    image.setBackgroundColor(0xff101010.toInt())
    root.removeViewAt(1)
    root.addView(image,1,LinearLayout.LayoutParams(-1,0,1f))
    thumbnails.get(photo.path)?.let { image.setImageBitmap(it) }
    drawPhoto(image,photo,2000)
    val controls = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
    root.addView(controls,2)
    val navigation = panel(controls,true)
    if (index>0) button("‹",navigation) { viewPhoto(list,index-1,back) }
    label((if (photo.cloud) "☁　Preview\n" else "")+"${index+1} of ${list.size}",navigation).gravity = android.view.Gravity.CENTER
    if (photo.cloud) button("Full size　↗",navigation) {
        fetchPhoto(photo,false,reopen) { path -> fullPhoto(photo,path,reopen) }
    }
    if (index<list.lastIndex) button("›",navigation) { viewPhoto(list,index+1,back) }
    image.setOnClickListener {
        val show = top.visibility != View.VISIBLE
        listOf(top,controls,bottom).forEach { it.visibility = if (show) View.VISIBLE else View.GONE }
        if (android.os.Build.VERSION.SDK_INT >= 30) {
            if (show) window.insetsController?.show(android.view.WindowInsets.Type.systemBars())
            else window.insetsController?.hide(android.view.WindowInsets.Type.systemBars())
        }
    }
    photoTools(photo,reopen,back)
}

fun MainActivity.photoTools(photo: Photo, reopen: Action, back: Action) {
    button("Tags",bottom) { tags(photo,reopen) }
    button("Edit",bottom) { edit(photo,reopen) }
    button("Export",bottom) {
        if (photo.cloud && !syncOn()) message(PREVIEW_OFF) else export(photo,reopen)
    }
    button("Delete",bottom) {
        if (photo.cloud) {
            message("This photo is not on this phone. Only its preview is here.")
            return@button
        }
        page("Delete photo?",reopen)
        picture(photo,220)
        heading("Delete ${photo.name}?")
        label("Deleted copies are held for 30 days.")
        button("Delete",danger=true) { work({ call("delete",photo.path) }) { thumbnails.remove(photo.path); back() } }
        button("Cancel",action=reopen)
    }
}

fun MainActivity.settings() {
    page("Settings",{home()},2)
    if (place != SHARED) hint(REMOVAL_WARNING)
    val name = field("Name of this phone",prefs.getString("phone","Phone")!!)
    button("Done",top) {
        prefs.edit().putString("phone",name.text.toString().trim().ifBlank { "Phone" }).apply()
        home()
    }
    row("Holding folder　›","This phone") { holding() }
    if (syncOn()) row("Storage sync　›",sync.storageRow()?.line.orEmpty()) { status() }
    else row("Storage sync is off","Set up…") { setup() }
    row("About and licences　›","Version, licence and open-source software") { about() }
}

fun MainActivity.holding() {
    page("Holding folder",{settings()})
    heading("This phone")
    work({ JSONArray(call("holding").toString()) to org.json.JSONObject(call("holding_summary").toString()) }) { (files,all) ->
        val selected = mutableSetOf<Int>()
        repeat(files.length()) { i ->
            val f = files.getJSONArray(i)
            val rel = f.getString(1)
            body.addView(CheckBox(this).apply {
                text = "${rel.substringAfterLast('/')}\n${rel.substringBeforeLast('/')} · ${sizeText(f.getLong(2))}\nHeld since ${f.getString(3)} · Goes on ${f.getString(4)}"
                setOnCheckedChangeListener { _, on -> if (on) selected.add(i) else selected.remove(i) }
            })
        }
        if (files.length() == 0) label("Nothing is held.")
        hint("Files stay here for 30 days.")
        if (files.length() == 0) return@work
        button("Restore") {
            val chosen = selected.toList()
            work({ chosen.count { i ->
                val f = files.getJSONArray(i)
                runCatching { call("restore",f.getString(0),f.getString(1)) }.isSuccess
            } }) {
                if (it < chosen.size) message("Some files stayed in the holding folder. Check for matching names.")
                holding()
            }
        }
        button("Empty now…",danger=true) {
            page("Holding folder",{holding()})
            heading("Empty the holding folder on this phone?")
            // Every held file counts, settings files and older versions of a photo too; only these batches go.
            val count = all.optInt("files"); val total = all.optLong("bytes"); val photos = all.optInt("photos")
            val shown = all.optJSONArray("batches")?.toString() ?: "[]"
            val what = if (count == 1) "1 file" else "$count files"
            val detail = if (photos == count) "" else " (${photos.photos()}, the rest settings and other files)"
            label(if (count == 1) "1 file$detail · ${sizeText(total)} will be removed for good."
                else "All $what$detail · ${sizeText(total)} will be removed for good, even those held for less than 30 days.")
            button("Remove $what for good",danger=true) {
                work({ call("empty",shown) }) { holding() }
            }
            button("Cancel") { holding() }
        }
    }
}
