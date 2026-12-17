package org.fotothiki

import android.app.AlertDialog
import android.graphics.*
import android.view.MotionEvent
import android.widget.*
import org.json.JSONObject
import kotlin.math.*

/** The bitmap already includes the desktop quarter turns. The frame uses crop axes. */
private class CropFrame(host: MainActivity, var crop: JSONObject) : ImageView(host) {
    private val pen = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.WHITE; strokeWidth = host.dp(1).toFloat() }
    private val shade = Paint().apply { color = Color.argb(150,0,0,0) }
    private val reach = host.dp(22)
    private val bounds = RectF()
    private val box = RectF()
    private var handle = ""
    private var start = ""
    private var x0 = 0f
    private var y0 = 0f
    var drag: (String,String,Double,Double) -> Unit = { _,_,_,_ -> }
    init { scaleType = ScaleType.FIT_CENTER; contentDescription = "Drag crop edges or centre" }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val d = drawable ?: return
        bounds.set(d.bounds)
        imageMatrix.mapRect(bounds)
        val cx = bounds.left + bounds.width()*crop.getDouble("cx").toFloat()
        val cy = bounds.top + bounds.height()*crop.getDouble("cy").toFloat()
        val w = bounds.width()*crop.getDouble("w").toFloat()
        val h = bounds.height()*crop.getDouble("h").toFloat()
        box.set(cx-w/2,cy-h/2,cx+w/2,cy+h/2)
        canvas.save()
        canvas.clipRect(bounds)
        canvas.rotate(-crop.getDouble("angle").toFloat(),cx,cy)
        canvas.save()
        canvas.clipOutRect(box)
        canvas.drawPaint(shade)
        canvas.restore()
        pen.style = Paint.Style.STROKE
        canvas.drawRect(box,pen)
        pen.alpha = 120
        for (i in 1..2) {
            val x = box.left+w*i/3
            val y = box.top+h*i/3
            canvas.drawLine(x,box.top,x,box.bottom,pen)
            canvas.drawLine(box.left,y,box.right,y,pen)
        }
        pen.alpha = 255
        pen.style = Paint.Style.FILL
        for (x in listOf(box.left,box.right)) for (y in listOf(box.top,box.bottom))
            canvas.drawCircle(x,y,reach/4f,pen)
        canvas.restore()
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (bounds.isEmpty) return false
        val angle = Math.toRadians(crop.getDouble("angle"))
        val x = event.x-box.centerX()
        val y = event.y-box.centerY()
        if (event.actionMasked == MotionEvent.ACTION_DOWN) {
            val u = x*cos(angle)-y*sin(angle)
            val v = x*sin(angle)+y*cos(angle)
            val horizontal = if (abs(abs(u)-box.width()/2) > reach) "" else if (u < 0) "l" else "r"
            val vertical = if (abs(abs(v)-box.height()/2) > reach) "" else if (v < 0) "t" else "b"
            handle = (vertical+horizontal).ifEmpty { "move" }
            start = crop.toString()
            x0 = event.x
            y0 = event.y
        } else if (event.actionMasked == MotionEvent.ACTION_MOVE || event.actionMasked == MotionEvent.ACTION_UP) {
            val dx = event.x-x0
            val dy = event.y-y0
            drag(start,handle,(dx*cos(angle)-dy*sin(angle))/bounds.width(),
                (dx*sin(angle)+dy*cos(angle))/bounds.height())
        }
        return true
    }
}

internal fun PhotoEditor.cropPanel(): Unit = with(host) {
    val saved = state.getJSONObject("crop")
    page("Crop",{ state.put("crop",saved); light() })
    val frame = CropFrame(host,saved)
    root.addView(frame,1,LinearLayout.LayoutParams(-1,0,1.8f))
    val aspects = state.getJSONObject("aspects")
    val keys = aspects.keys().asSequence().toList()
    val shape = button("Shape") {}
    val angle = label("Straighten")
    val bar = SeekBar(host).apply { max = 900; contentDescription = "Straighten" }
    place(bar,body,dp(42))
    hint("Drag a corner to resize or the centre to move.")
    val apply = button("Apply",top,true) { light() }
    fun display(c: JSONObject) {
        val turn = frame.crop.getInt("turns") != c.getInt("turns") || frame.crop.getBoolean("flip") != c.getBoolean("flip")
        state.put("crop",c)
        frame.crop = c
        frame.invalidate()
        shape.text = aspects.getString(c.getString("aspect"))
        angle.text = "Straighten    "+c.getDouble("angle")+"°"
        bar.progress = 450+(c.getDouble("angle")*10).roundToInt()
        if (turn || frame.drawable == null) render(frame,"frame")
    }
    var revision = 0
    fun adjust(op: String, value: String = "", start: String = frame.crop.toString(), dx: Double = 0.0, dy: Double = 0.0) {
        val token = ++revision
        apply.isEnabled = false
        work({ JSONObject(editor.callAttr("geometry",start,op,value,dx,dy).toString()) }, {
            apply.isEnabled = true
            message("Could not adjust crop.")
        }) { crop ->
            if (token == revision) { apply.isEnabled = true; display(crop) }
        }
    }
    frame.drag = { start,handle,x,y -> adjust(handle,"",start,x,y) }
    shape.setOnClickListener {
        AlertDialog.Builder(host).setTitle("Crop shape")
            .setItems(keys.map { aspects.getString(it) }.toTypedArray()) { _,i -> adjust("aspect",keys[i]) }.show()
    }
    bar.listen { adjust("angle",((it-450)/10.0).toString()) }
    button("Rotate left",bottom) { adjust("turn","-1") }
    button("Reset",bottom) { adjust("reset") }
    button("Rotate right",bottom) { adjust("turn","1") }
    display(saved)
}
