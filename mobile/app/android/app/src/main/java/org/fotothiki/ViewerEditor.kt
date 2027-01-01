package org.fotothiki

import android.content.Intent
import android.graphics.BitmapFactory
import android.view.Gravity
import android.view.MotionEvent
import android.widget.*
import com.chaquo.python.PyObject
import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale
import kotlin.math.roundToInt

internal fun MainActivity.openEditor(path: String, resume: Action, original: Boolean = false) {
    page("Edit",resume)
    hint("Preparing photo…")
    work({ viewer.callAttr("raw",path)!!.toBoolean() }) { raw ->
        work({
            val editor = viewer.callAttr("editor",path,original)!!
            editor to JSONObject(editor.callAttr("initial").toString())
        }, {
            hint("Could not open this version. Check the connection, space and any desktop changes.")
            if (raw && !original) button("Download RAW original") { openEditor(path,resume,true) }
            button("Back",bottom,action=resume)
        }) { (editor,state) -> PhotoEditor(this,path,resume,editor,state).light() }
    }
}

internal fun SeekBar.listen(change: (Int) -> Unit) {
    setOnSeekBarChangeListener(object: SeekBar.OnSeekBarChangeListener {
        override fun onProgressChanged(bar: SeekBar, value: Int, user: Boolean) { if (user) change(value) }
        override fun onStartTrackingTouch(bar: SeekBar) {}
        override fun onStopTrackingTouch(bar: SeekBar) {}
    })
}

internal class PhotoEditor(val host: MainActivity, val path: String, val resume: Action,
                           val editor: PyObject, val state: JSONObject) {
    @Volatile private var revision = 0

    fun render(image: ImageView, mode: String) {
        val token = ++revision
        val snapshot = state.toString()
        host.work({
            if (token != revision) null else {
                val bytes = editor.callAttr("render",snapshot,mode)!!.toJava(ByteArray::class.java)
                BitmapFactory.decodeByteArray(bytes,0,bytes.size)
            }
        }) { bitmap -> if (token == revision && bitmap != null) image.setImageBitmap(bitmap) }
    }

    private fun share() = with(host) {
        val snapshot = state.toString()
        message("Preparing JPEG…")
        work({
            val jpeg = editor.callAttr("render",snapshot,"share")!!.toJava(ByteArray::class.java)
            saveViewerCopy(path,true,jpeg)
        }) { uri ->
            val send = Intent(Intent.ACTION_SEND).setType("image/jpeg").putExtra(Intent.EXTRA_STREAM,uri)
            send.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            startActivity(Intent.createChooser(send,null))
        }
    }

    fun light(): Unit = with(host) {
        page("Edit",resume)
        val image = ImageView(host).apply {
            scaleType = ImageView.ScaleType.FIT_CENTER
            contentDescription = "Hold for before"
        }
        root.addView(image,1,LinearLayout.LayoutParams(-1,0,1.15f))
        val tools = panel(body,true)
        val light = state.getJSONArray("light")
        val bars = mutableListOf<SeekBar>()
        val labels = mutableListOf<TextView>()
        val names = listOf("Exposure","Contrast","Highlights","Shadows","Whites","Blacks")
        fun update(i: Int, p: Int) {
            val value = if (i == 0) (p-500)/100.0 else (p-100).toDouble()
            light.put(i,value)
            labels[i].text = names[i]+"    "+String.format(Locale.US,if (i==0) "%+.2f" else "%+.0f",value)
        }
        fun display(values: JSONArray) {
            bars.forEachIndexed { i,bar ->
                bar.progress = if (i==0) 500+(values.getDouble(i)*100).roundToInt() else 100+values.getInt(i)
                update(i,bar.progress)
            }
            render(image,"light")
        }
        button("Auto",tools) { work({ JSONArray(editor.callAttr("auto").toString()) },done=::display) }
        button("Reset Light",tools) { display(JSONArray("[0,0,0,0,0,0]")) }
        hint(if (state.getBoolean("preview")) "RAW preview · Hold for before" else "Hold for before")
        names.forEachIndexed { i,name ->
            labels.add(label(name,size=13))
            val bar = SeekBar(host)
            bar.contentDescription = name
            bar.max = if (i==0) 1000 else 200
            place(bar,body,dp(36),0)
            bars.add(bar)
            bar.listen { update(i,it); render(image,"light") }
        }
        val balance = state.getJSONArray("wb")
        val limit = state.getInt("wb_limit")
        val heading = panel(body,true)
        hint("White balance",heading)
        val asShot = label("As shot",heading).apply { gravity = Gravity.END; setPadding(0,dp(10),0,dp(10)) }
        val shifts = listOf("Temperature","Tint").mapIndexed { i,name ->
            val text = label(name,size=13)
            val bar = SeekBar(host)
            bar.contentDescription = name
            bar.max = 2*limit
            place(bar,body,dp(36),0)
            fun show() {
                text.text = name+"    "+String.format(Locale.US,"%+d",balance.getInt(i))
                val moved = (0..1).any { balance.getInt(it) != 0 }
                asShot.isEnabled = moved
                asShot.alpha = if (moved) 1f else .4f
            }
            fun set(value: Int) { balance.put(i,value); bar.progress = value+limit; show() }
            bar.listen { balance.put(i,it-limit); show(); render(image,"light") }
            ::set
        }
        shifts.forEachIndexed { i,set -> set(balance.getInt(i)) }
        asShot.setOnClickListener { shifts.forEach { it(0) }; render(image,"light") }
        display(light)
        image.setOnTouchListener { _,event ->
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> render(image,"before")
                MotionEvent.ACTION_UP,MotionEvent.ACTION_CANCEL -> render(image,"light")
            }
            true
        }
        button("Done",top,true) {
            val snapshot = state.toString()
            work({ editor.callAttr("save",snapshot) }, { message("Edit could not be saved.") }) {
                thumbnails.remove(path)
                sendEdits(path,resume)
            }
        }
        button("Crop",bottom) { cropPanel() }
        button("Share",bottom) { share() }
    }
}

internal fun MainActivity.sendEdits(path: String?, resume: Action) {
    page("Syncing edits",resume)
    hint("Saved on this phone. Checking for changes on storage…")
    fun finishSync(text: String) {
        thumbnails.evictAll()
        resume()
        message(text)
    }
    work({ viewer.callAttr("sync_edits",path)!!.toInt() }, {
        finishSync("Edit saved on phone. Retry in Storage.")
    }) { remaining ->
        finishSync(if (remaining == 0) "Edits synced." else "Photo changed or tags pending. Check Storage.")
    }
}
