package org.fotothiki

import android.graphics.Canvas
import android.graphics.Paint
import android.text.Editable
import android.text.TextWatcher
import android.view.Gravity
import android.view.MotionEvent
import android.view.ScaleGestureDetector
import android.view.View
import android.view.ViewGroup
import android.widget.*
import org.json.JSONArray

internal data class AlbumItem(val path: String, val count: Int) {
    val name get() = path.substringAfterLast('/')
    val folder get() = count >= 0
    val conflict get() = count == -2
}

fun MainActivity.viewerHome(refresh: Boolean = false) {
    val run = bulkDownload
    if (run != null && run.outcome == null) showBulk(run) { viewerHome() }
    else AlbumBrowser(this, "").show(refresh)
}

private class FolderMark(val host: MainActivity) : View(host) {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xff777b80.toInt() }
    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        canvas.drawRoundRect(0f,0f,w*.46f,h*.48f,6f,6f,paint)
        canvas.drawRoundRect(0f,h*.15f,w,h,7f,7f,paint)
    }
}

internal class AlbumBrowser(val host: MainActivity, val path: String, private val section: String = "Folders") {
    private val grouped = section != "Folders"
    private val index = grouped && path.isEmpty()
    private fun title(item: AlbumItem) = if (index) item.path else item.name
    private var byDate = host.prefs.getBoolean("viewerDate", false)
    private var all = emptyList<AlbumItem>()
    private var shown = emptyList<AlbumItem>()
    private lateinit var list: ListView
    private lateinit var status: TextView
    private var query = ""
    private val images = ViewerImages(host)
    private var folders = 0
    private var columns = host.prefs.getInt("viewerColumns", host.columns()).coerceIn(2,7)
    private val selected = linkedSetOf<String>()
    private var connection = if (host.viewerEditing) "Editing on" else "Read only"
    private lateinit var connectionLabel: TextView
    private val scrollKey = "viewerScroll:$section:$path"

    private fun remember() {
        if (query.isBlank() && list.childCount > 0) {
            val first = list.firstVisiblePosition
            val index = if (first < folders) first else folders + (first - folders) * columns
            host.prefs.edit().putInt(scrollKey, index).apply()
        }
    }

    private fun restore(index: Int) {
        list.setSelection(if (index < folders) index else folders + (index - folders) / columns)
    }

    private fun toolbar(): Unit = with(host) {
        bottom.removeAllViews()
        if (selected.isEmpty()) {
            connectionLabel = hint(connection, bottom)
            button("Refresh", bottom) { remember(); show(true) }
        } else {
            button("× " + selected.size, bottom) { selected.clear(); toolbar(); filter() }
            if (viewerEditing) button("Tags",bottom) {
                remember(); images.reset(); viewerTags(selected.toList()) { show() }
            }
            for (action in listOf("Share", "Export", "Offline")) {
                button(action, bottom) {
                    remember()
                    images.reset()
                    val batch = selected.toList()
                    viewerAction(action, batch) { show() }
                }
            }
        }
    }

    private fun toggle(item: AlbumItem) {
        if (item.conflict) return
        if (!selected.add(item.path)) selected.remove(item.path)
        toolbar()
        (list.adapter as Rows).notifyDataSetChanged()
        list.post { loadVisible(true) }
    }

    private fun resize(factor: Float) {
        val count = (columns + if (factor > 1f) -1 else 1).coerceIn(2,7)
        if (count == columns) return
        val first = list.firstVisiblePosition
        val anchor = if (first < folders) first else folders + (first - folders) * columns
        columns = count
        host.prefs.edit().putInt("viewerColumns", columns).apply()
        images.reset()
        (list.adapter as Rows).notifyDataSetChanged()
        restore(anchor)
        list.post { loadVisible(true) }
    }

    private var reloadAfterLayout = false
    private var firstLoaded = -1
    private var lastLoaded = -1

    private fun loadVisible(force: Boolean = false) {
        if (!force && firstLoaded == list.firstVisiblePosition && lastLoaded == list.lastVisiblePosition) return
        firstLoaded = list.firstVisiblePosition
        lastLoaded = list.lastVisiblePosition
        val next = ((list.lastVisiblePosition + 1 - folders) * columns).coerceAtLeast(0)
        val start = (folders + next).coerceAtMost(shown.size)
        val ahead = if (list.lastVisiblePosition < folders - 1) emptyList()
            else shown.subList(start, minOf(shown.size, start + columns * 2))
        images.viewport(list, ahead)
    }

    fun show(refresh: Boolean = false): Unit = with(host) {
        page(when {
            index -> section
            grouped -> path
            path.isEmpty() -> "Your albums"
            else -> path.substringAfterLast('/')
        }, {
            if (selected.isNotEmpty()) { selected.clear(); toolbar(); filter() }
            else {
                remember()
                when {
                    index -> viewerHome()
                    grouped -> AlbumBrowser(host, "", section).show()
                    path.isEmpty() -> finish()
                    else -> AlbumBrowser(host, path.substringBeforeLast('/', "")).show()
                }
            }
        })
        if (path.isEmpty()) top.removeViewAt(0)
        images.reset()
        val sort = button(if (byDate) "Date ↓" else "Name ↑", top) {
            prefs.edit().putBoolean("viewerDate", !byDate).apply()
            AlbumBrowser(host, path, section).show()
        }
        sort.contentDescription = "Sort by " + if (byDate) "name" else "file date"
        if (index) sort.visibility = View.GONE
        if (path.isEmpty()) button("Storage", top) { viewerSettings() }
        else if (!grouped) button("Offline", top) { remember(); viewerBulk(path) { show() } }
        val pane = LinearLayout(host).apply { orientation = LinearLayout.VERTICAL }
        root.removeViewAt(1)
        root.addView(pane, 1, LinearLayout.LayoutParams(-1,0,1f))
        val tools = panel(pane)
        tools.setPadding(dp(12),0,dp(12),0)
        if (path.isEmpty()) {
            val tabs = panel(tools, true)
            for (tab in listOf("Folders", "Tags", "People", "Phone")) {
                button(tab, tabs, section == tab) {
                    if (tab != section) {
                        remember()
                        images.reset()
                        if (tab == "Phone") cameraAccess("gallery") else AlbumBrowser(host, "", tab).show()
                    }
                }
            }
        }
        val search = EditText(host).apply {
            hint = if (index) "Search " + section.lowercase() else if (grouped) "Search photos" else "Search this folder"
            setSingleLine()
            textSize = 15f
            isSaveEnabled = false
        }
        place(search, tools)
        status = hint("",tools)
        val pinch = ScaleGestureDetector(host, object: ScaleGestureDetector.SimpleOnScaleGestureListener() {
            override fun onScale(detector: ScaleGestureDetector): Boolean {
                if (detector.scaleFactor in 0.79f..1.24f) return false
                resize(detector.scaleFactor)
                return true
            }
        })
        list = object : ListView(host) {
            private var scaling = false
            override fun onLayout(changed: Boolean, l: Int, t: Int, r: Int, b: Int) {
                super.onLayout(changed,l,t,r,b)
                // A replacement adapter can have exactly the old viewport bounds.
                if (reloadAfterLayout && this === list && childCount > 0) {
                    reloadAfterLayout = false
                    loadVisible(true)
                }
            }
            override fun dispatchTouchEvent(event: MotionEvent): Boolean {
                if (event.actionMasked == MotionEvent.ACTION_DOWN) scaling = false
                pinch.onTouchEvent(event)
                if (event.pointerCount > 1 && !scaling) {
                    scaling = true
                    val cancel = MotionEvent.obtain(event)
                    cancel.action = MotionEvent.ACTION_CANCEL
                    super.dispatchTouchEvent(cancel)
                    cancel.recycle()
                }
                return scaling || super.dispatchTouchEvent(event)
            }
        }.apply {
            divider = null
            adapter = Rows()
            isFastScrollEnabled = true
        }
        list.setOnScrollListener(object: AbsListView.OnScrollListener {
            override fun onScrollStateChanged(view: AbsListView, state: Int) {
                if (state == AbsListView.OnScrollListener.SCROLL_STATE_IDLE) loadVisible(true)
            }
            override fun onScroll(view: AbsListView, first: Int, count: Int, total: Int) {
                if (count > 0) loadVisible()
            }
        })
        pane.addView(list, LinearLayout.LayoutParams(-1,0,1f))
        search.addTextChangedListener(object: TextWatcher {
            override fun afterTextChanged(text: Editable?) { query = text.toString(); filter() }
            override fun beforeTextChanged(t: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(t: CharSequence?, start: Int, before: Int, count: Int) {}
        })
        search.setText(query)
        if (all.isEmpty()) status.text = "Loading…"
        toolbar()
        fun read() = work({
            val data = if (grouped) viewer.callAttr("browse_group", section, path, byDate)
                else viewer.callAttr("browse", path, byDate)
            val rows = JSONArray(data.toString())
            List(rows.length()) { i ->
                val row = rows.getJSONArray(i)
                AlbumItem(row.getString(0), row.getInt(1))
            }
        }) { items ->
            all = items
            selected.retainAll(items.filterNot { it.conflict }.map { it.path }.toSet())
            toolbar()
            filter()
            if (query.isBlank()) restore(prefs.getInt(scrollKey, 0))
        }
        read()
        if (refresh && getSystemService(android.net.ConnectivityManager::class.java).activeNetwork == null) {
            connection = "Offline · saved catalogue"
        } else if (refresh) {
            connectionLabel.text = "Refreshing…"
            work({ viewer.callAttr("connect") }, { connection = "Offline · saved catalogue"; connectionLabel.text = connection }) {
                thumbnails.evictAll()
                connection = "Up to date"; connectionLabel.text = connection
                read()
            }
        }
    }

    private fun filter() {
        shown = all.filter { title(it).contains(query.trim(), ignoreCase = true) }
        status.text = when {
            shown.isEmpty() && grouped && query.isBlank() -> if (index) "No synced " + section.lowercase() else "No photos"
            shown.isEmpty() -> if (query.isBlank()) "Empty folder" else "No matches"
            index && shown.size == 1 -> if (section == "Tags") "1 tag" else "1 person"
            index -> "${shown.size} " + section.lowercase()
            else -> shown.sumOf { if (it.folder) it.count else 1 }.photos()
        }
        if (path.isEmpty() && host.packageName.endsWith(".dev")) status.append("  ·  Fotothiki ${host.version}")
        folders = shown.takeWhile { it.folder }.size
        images.reset()
        (list.adapter as Rows).notifyDataSetChanged()
        reloadAfterLayout = true
    }

    private inner class Rows : BaseAdapter() {
        override fun getViewTypeCount() = 2
        override fun getItemViewType(i: Int) = if (i < folders) 0 else 1
        override fun getCount() = folders + (shown.size - folders + columns - 1) / columns
        override fun getItem(i: Int) = shown[if (i < folders) i else folders + (i - folders) * columns]
        override fun getItemId(i: Int) = i.toLong()
        override fun getView(i: Int, recycled: View?, parent: ViewGroup): View = with(host) {
            if (i >= folders) {
                val grid = (recycled as? ViewerRow)?.takeIf { it.columns == columns } ?: ViewerRow(host, columns)
                grid.cells.forEachIndexed { column, cell ->
                    val photo = shown.getOrNull(folders + (i - folders) * columns + column)
                    cell.visibility = if (photo == null) View.INVISIBLE else View.VISIBLE
                    cell.tag = photo?.takeUnless { it.conflict }?.path
                    cell.contentDescription = photo?.name
                    cell.image.setImageDrawable(null)
                    if (photo != null) {
                        cell.mark.visibility = if (photo.path in selected) View.VISIBLE else View.GONE
                        cell.isSelected = photo.path in selected
                        cell.setOnLongClickListener { toggle(photo); true }
                        cell.note.text = if (photo.conflict) "Conflict" else "…"
                        if (!photo.conflict) thumbnails.get(photo.path)?.let { cell.display(it) }
                        cell.setOnClickListener {
                            if (photo.conflict) message("Resolve the conflict on your computer.")
                            else if (selected.isNotEmpty()) toggle(photo)
                            else { remember(); images.reset(); openViewingCopy(shown.filterNot { it.folder || it.conflict }, photo) { show() } }
                        }
                    }
                }
                return@with grid
            }
            val item = shown[i]
            val row = LinearLayout(host).apply {
                gravity = Gravity.CENTER_VERTICAL
                setPadding(dp(18), dp(7), dp(18), dp(7))
            }
            if (item.folder) row.addView(FolderMark(host), dp(34), dp(27))
            val text = LinearLayout(host).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dp(14),0,0,0)
            }
            row.addView(text, LinearLayout.LayoutParams(0,-2,1f))
            label(title(item), text, 16).apply { setSingleLine() }
            if (item.folder) {
                hint(item.count.photos(), text)
                row.setOnClickListener { remember(); images.reset(); AlbumBrowser(host, item.path, section).show() }
            } else if (item.conflict) hint("Conflicting versions",text)
            row
        }
    }
}
