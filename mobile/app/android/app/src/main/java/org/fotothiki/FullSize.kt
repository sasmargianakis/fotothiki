package org.fotothiki

import android.graphics.BitmapFactory
import android.graphics.BitmapRegionDecoder
import android.graphics.Rect
import android.view.MotionEvent
import android.view.View
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import java.io.File

const val PREVIEW_OFF = "Storage sync is off. The full photo is on the storage."

/** The manager downloads into a temporary file. Only a verified original reaches [ready]. */
fun MainActivity.fetchPhoto(photo: Photo, keep: Boolean, preview: Action, ready: (String) -> Unit) {
    if (!syncOn()) { message(PREVIEW_OFF); return }
    page(photo.name,preview)
    val screen = body
    picture(photo,235,badge=true)
    heading("Getting the photo from the storage…")
    body.addView(ProgressBar(this,null,android.R.attr.progressBarStyleHorizontal).apply {
        isIndeterminate = true
    })
    button("Cancel",action=preview)
    sync.fullSize(photo.path,keep) { path ->
        // Cancel or Back leaves this page. A late download must not reopen it or start an export.
        if (body !== screen || isDestroyed) return@fullSize
        if (path.isEmpty()) {
            unavailable(photo,preview) { fetchPhoto(photo,keep,preview,ready) }
        } else if (keep) {
            thumbnails.remove(photo.path)
            refresh { ready(path) }
        } else ready(path)
    }
}

fun MainActivity.unavailable(photo: Photo, preview: Action, retry: Action) {
    page(photo.name,preview)
    picture(photo,235,badge=true)
    heading("This photo is not on this phone.")
    label("Connect to the storage to open it in full.")
    button("Try now",action=retry)
    button("View preview",action=preview)
    photoTools(photo,preview) { home() }
}

/** Use the edited original (also for RAW). phone.render would still read the small preview. */
fun MainActivity.fullPhoto(photo: Photo, path: String, preview: Action) {
    page(photo.name,preview)
    val image = picture(photo,460)
    body.removeView(image)
    root.removeViewAt(1)
    root.addView(image,1,LinearLayout.LayoutParams(-1,0,1f))
    val controls = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
    root.addView(controls,2)
    val line = panel(controls,true)
    val zoom = label("100%",line)
    hint("Full photo · ${sizeText(File(path).length())}",line)
    val fit = button("Fit",line) {}
    fit.isEnabled = false
    button("Keep on this phone",controls) { fetchPhoto(photo,true,preview) { preview() } }
    photoTools(photo,preview) { home() }
    image.setOnClickListener {
        val visibility = if (top.visibility == View.VISIBLE) View.GONE else View.VISIBLE
        listOf(top,controls,bottom).forEach { it.visibility = visibility }
    }
    work({
        val rendered = call("export",photo.path,false,false)!!.asList()
        val jpeg = rendered[0].toJava(ByteArray::class.java)
        BitmapRegionDecoder.newInstance(jpeg,0,jpeg.size,false)!!
    }, { message(COULD_NOT_FINISH); preview() }) { decoder ->
        // Avoid allocating an entire camera-sized Android bitmap to inspect a screen-sized area.
        var fitted = false
        var cx = decoder.width/2
        var cy = decoder.height/2
        var request = 0
        fun draw() {
            if (image.width == 0 || image.height == 0) return
            val w = if (fitted) decoder.width else minOf(image.width,decoder.width)
            val h = if (fitted) decoder.height else minOf(image.height,decoder.height)
            val x = (cx-w/2).coerceIn(0,decoder.width-w)
            val y = (cy-h/2).coerceIn(0,decoder.height-h)
            if (!fitted) { cx = x+w/2; cy = y+h/2 }
            val options = BitmapFactory.Options().apply {
                inSampleSize = 1
                while (w/inSampleSize > 2*image.width || h/inSampleSize > 2*image.height) inSampleSize *= 2
            }
            val token = ++request
            work({ if (token == request) decoder.decodeRegion(Rect(x,y,x+w,y+h),options) else null }) {
                if (token == request && it != null) {
                    image.scaleType = if (fitted) ImageView.ScaleType.FIT_CENTER else ImageView.ScaleType.CENTER
                    image.setImageBitmap(it)
                }
            }
        }
        fit.isEnabled = true
        fit.setOnClickListener {
            fitted = !fitted
            zoom.text = if (fitted) "Fit" else "100%"
            fit.text = if (fitted) "100%" else "Fit"
            draw()
        }
        var x = 0
        var y = 0
        var moved = false
        image.setOnTouchListener { v, e ->
            when (e.actionMasked) {
                MotionEvent.ACTION_DOWN -> { x = e.x.toInt(); y = e.y.toInt(); moved = false }
                MotionEvent.ACTION_MOVE -> if (!fitted) {
                    val dx = x-e.x.toInt()
                    val dy = y-e.y.toInt()
                    if (moved || kotlin.math.abs(dx)+kotlin.math.abs(dy) > dp(4)) {
                        moved = true
                        cx += dx; cy += dy
                        x -= dx; y -= dy
                        draw()
                    }
                }
                MotionEvent.ACTION_UP -> if (!moved) v.performClick()
            }
            true
        }
        image.addOnLayoutChangeListener { _,l,t,r,b,ol,ot,or,ob ->
            if (r-l != or-ol || b-t != ob-ot) draw()
        }
        draw()
    }
}
