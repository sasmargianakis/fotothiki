package org.fotothiki

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.Matrix
import android.view.*
import android.widget.*
import kotlin.math.abs
import kotlin.math.min

private class ZoomPhoto(
    activity: MainActivity, val turn: (Int) -> Unit, val toggle: Action
) : ImageView(activity) {
    private var zoom = 1f
    private var dx = 0f
    private var dy = 0f
    private var multi = false
    init {
        scaleType = ScaleType.MATRIX
        setBackgroundColor(Color.BLACK)
        isClickable = true
    }
    fun show(bitmap: Bitmap?) {
        if (bitmap == null) setImageDrawable(null) else setImageBitmap(bitmap)
        update()
    }
    override fun onSizeChanged(w: Int,h: Int,oldW: Int,oldH: Int) {
        super.onSizeChanged(w,h,oldW,oldH)
        update()
    }
    private fun update() {
        val d = drawable ?: return
        val scale = zoom * min(width.toFloat()/d.intrinsicWidth, height.toFloat()/d.intrinsicHeight)
        val x = (width - scale*d.intrinsicWidth)/2
        val y = (height - scale*d.intrinsicHeight)/2
        dx = dx.coerceIn(min(x,0f),maxOf(-x,0f))
        dy = dy.coerceIn(min(y,0f),maxOf(-y,0f))
        imageMatrix = Matrix().apply { setScale(scale,scale); postTranslate(x+dx,y+dy) }
    }
    private fun magnify(value: Float, x: Float, y: Float) {
        val next = value.coerceIn(1f,8f)
        dx += (dx + width/2f - x)*(next/zoom - 1)
        dy += (dy + height/2f - y)*(next/zoom - 1)
        zoom = next
        update()
    }
    private val scale = ScaleGestureDetector(activity,object: ScaleGestureDetector.SimpleOnScaleGestureListener() {
        override fun onScale(d: ScaleGestureDetector): Boolean {
            magnify(zoom*d.scaleFactor,d.focusX,d.focusY)
            return true
        }
    })
    private val tap = GestureDetector(activity,object: GestureDetector.SimpleOnGestureListener() {
        override fun onDown(e: MotionEvent) = true
        override fun onSingleTapConfirmed(e: MotionEvent): Boolean { toggle(); return true }
        override fun onDoubleTap(e: MotionEvent): Boolean {
            magnify(if (zoom > 1f) 1f else 2.5f,e.x,e.y)
            return true
        }
        override fun onScroll(e: MotionEvent?, end: MotionEvent, x: Float, y: Float): Boolean {
            if (zoom > 1f && !scale.isInProgress) { dx -= x; dy -= y; update() }
            return true
        }
    })
    private var startX = 0f
    private var startY = 0f
    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (event.actionMasked == MotionEvent.ACTION_DOWN) {
            startX = event.x
            startY = event.y
            multi = zoom > 1f
        }
        if (event.pointerCount > 1) multi = true
        scale.onTouchEvent(event)
        tap.onTouchEvent(event)
        val delta = event.x - startX
        if (event.actionMasked == MotionEvent.ACTION_UP && !multi && zoom == 1f &&
            abs(delta) > width*.15f && abs(delta) > abs(event.y-startY)) turn(if (delta < 0) 1 else -1)
        return true
    }
}

internal fun MainActivity.openViewingCopy(items: List<AlbumItem>, initial: AlbumItem, resume: Action) {
    var index = items.indexOf(initial)
    var hidden = false
    fun render() {
        val item = items[index]
        page("${index+1} of ${items.size}", resume)
        val frame = FrameLayout(this)
        root.removeViewAt(1)
        root.addView(frame,1,LinearLayout.LayoutParams(-1,0,1f))
        fun controls() {
            top.visibility = if (hidden) View.GONE else View.VISIBLE
            bottom.visibility = top.visibility
        }
        val photo = ZoomPhoto(this, { direction ->
            if (index + direction in items.indices) { index += direction; render() }
        }, { hidden = !hidden; controls() })
        photo.contentDescription = item.name
        frame.addView(photo)
        val status = TextView(this).apply {
            setTextColor(Color.WHITE)
            gravity = Gravity.CENTER
            setPadding(8,12,8,12)
            text = "Loading…"
        }
        frame.addView(status,FrameLayout.LayoutParams(-1,-2,Gravity.BOTTOM))
        controls()
        photo.show(thumbnails.get(item.path))
        if (viewerEditing) button("Edit",top) { openEditor(item.path, { render() }) }
        if (viewerEditing) button("Tags",top) { viewerTags(listOf(item.path),resume) }
        button("Original",top) { downloadOriginal(item.path) }
        for (action in listOf("Share","Export","Offline")) {
            button(action,bottom) { viewerAction(action,listOf(item.path)) { render() } }
        }
        fun load(kind: String, done: (Bitmap?) -> Unit) {
            work({
                val file = viewer.callAttr("image",item.path,kind).toString()
                if (file.isBlank()) null else BitmapFactory.decodeFile(file)
            }, { done(null) },done)
        }
        fun preview() = load("display") { bitmap ->
            if (bitmap == null) status.text = "Preview unavailable"
            else {
                status.visibility = View.GONE
                photo.show(bitmap)
                for (i in listOf(index+1,index-1)) {
                    val adjacent = items.getOrNull(i) ?: continue
                    work({ viewer.callAttr("image",adjacent.path,"display") }, {}) {}
                }
            }
        }
        if (photo.drawable != null) preview() else load("thumb") { photo.show(it); preview() }
    }
    render()
}
