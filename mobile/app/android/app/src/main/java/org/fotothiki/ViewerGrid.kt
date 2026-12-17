package org.fotothiki

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.view.Gravity
import android.view.View
import android.widget.*

internal class ViewerCell(val activity: MainActivity) : FrameLayout(activity) {
    val image = ImageView(activity).apply { scaleType = ImageView.ScaleType.CENTER_CROP }
    val note = TextView(activity).apply {
        gravity = Gravity.CENTER
        setTextColor(Color.LTGRAY)
        textSize = 12f
    }
    val mark = TextView(activity).apply {
        text = "✓"
        textSize = 24f
        gravity = Gravity.CENTER
        setTextColor(Color.WHITE)
        setBackgroundColor(0x88103334.toInt())
    }
    init {
        setBackgroundColor(0xff303135.toInt())
        addView(image)
        addView(note)
        addView(mark)
    }
    fun display(bitmap: Bitmap?) {
        if (bitmap == null) image.setImageDrawable(null) else image.setImageBitmap(bitmap)
        note.text = if (bitmap == null) "Unavailable" else ""
    }
}

internal class ViewerRow(val activity: MainActivity, val columns: Int) : LinearLayout(activity) {
    val cells = List(columns) { ViewerCell(activity) }
    init {
        for (cell in cells) addView(cell, LayoutParams(0,-1,1f).apply { setMargins(2,2,2,2) })
    }
    override fun onMeasure(width: Int, height: Int) {
        super.onMeasure(width, MeasureSpec.makeMeasureSpec(MeasureSpec.getSize(width)/columns, MeasureSpec.EXACTLY))
    }
}

/** Only queue the current viewport. A recycled row can never receive an old request's pixels. */
internal class ViewerImages(private val host: MainActivity) {
    private val visible = mutableMapOf<String,ViewerCell>()
    private val waiting = ArrayDeque<String>()
    private val missing = mutableSetOf<String>()
    private var revision = 0
    private var loading: String? = null

    fun reset() {
        revision++
        waiting.clear()
        visible.clear()
        missing.clear()
        loading = null
    }

    fun viewport(list: ListView, ahead: List<AlbumItem>) {
        visible.clear()
        waiting.clear()
        for (index in 0 until list.childCount) {
            val row = list.getChildAt(index) as? ViewerRow ?: continue
            for (cell in row.cells) {
                val key = cell.tag as? String ?: continue
                visible[key] = cell
                if (cell.image.drawable == null) {
                    if (key in missing) cell.display(null)
                    else if (key != loading) waiting.addLast(key)
                }
            }
        }
        missing.retainAll(visible.keys)
        for (item in ahead) {
            if (!item.conflict && item.path != loading && host.thumbnails.get(item.path) == null)
                waiting.addLast(item.path)
        }
        next()
    }

    // Only one request goes onto the worker. A fling replaces the rest of the queue.
    private fun next() {
        if (loading != null) return
        val path = waiting.removeFirstOrNull() ?: return
        loading = path
        val epoch = revision
        fun complete(bitmap: Bitmap?) {
            if (epoch != revision) return
            loading = null
            if (bitmap != null) host.thumbnails.put(path,bitmap) else missing.add(path)
            val cell = visible[path]
            if (cell?.tag == path) cell.display(bitmap)
            next()
        }
        host.work({
            val file = host.viewer.callAttr("image",path,"thumb").toString()
            if (file.isBlank()) null else BitmapFactory.decodeFile(file)
        }, { complete(null) }) { complete(it) }
    }
}
