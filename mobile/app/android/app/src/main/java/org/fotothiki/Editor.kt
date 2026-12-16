package org.fotothiki

import android.content.ContentValues
import android.content.Intent
import android.provider.MediaStore.Images.Media
import android.text.Editable
import android.text.TextWatcher
import android.view.MotionEvent
import android.view.View
import android.widget.*
import org.json.JSONArray
import java.io.File
import java.util.Locale
import kotlin.math.roundToInt

/** A preview-only album may have no directory here yet. The sidecar writer creates .fotothiki
 *  inside the album, so create its parent first using the same validated path as phone.save. */
private fun MainActivity.saveSidecar(photo: Photo, operation: String, data: String) {
    if (photo.cloud) File(call("path",photo.path).toString()).parentFile?.mkdirs()
    call(operation,photo.path,data)
}

/** [start] gives unsaved slider values to begin with, after Android closed and reopened the app. */
fun MainActivity.edit(photo: Photo, back: Action, start: String? = null) {
    page("Edit",back)
    val image = picture(photo,195)
    work({ JSONArray(start ?: call("edit",photo.path).toString()) }) { values ->
        val tools = panel(body,true)
        label("Light",tools)
        val bars = mutableListOf<SeekBar>()
        val names = listOf("Exposure","Contrast","Highlights","Shadows","Whites","Blacks")
        val labels = mutableListOf<TextView>()
        fun change(i: Int, progress: Int) {
            val value = if (i==0) (progress-500)/100.0 else (progress-100).toDouble()
            if (i==0) values.put(i,value) else values.put(i,value.toInt())
            labels[i].text = names[i]+"     "+String.format(Locale.US,if (i==0) "%+.2f" else "%+.0f",value)
            editing = photo.path to values.toString()
        }
        fun display(new: JSONArray) {
            bars.forEachIndexed { i, bar ->
                bar.progress = if (i==0) 500+(new.getDouble(i)*100).roundToInt() else 100+new.getInt(i)
                change(i,bar.progress)
            }
            drawPhoto(image,photo,1200,values.toString())
        }
        names.indices.forEach { i ->
            labels.add(label(names[i],size=13))
            val bar = SeekBar(this)
            bar.contentDescription = names[i]
            bar.max = if (i==0) 1000 else 200
            place(bar,body,dp(34),0)
            bars.add(bar)
            bar.setOnSeekBarChangeListener(object: SeekBar.OnSeekBarChangeListener {
                override fun onProgressChanged(b: SeekBar, p: Int, user: Boolean) {
                    if (user) {
                        change(i,p)
                        drawPhoto(image,photo,1200,values.toString())
                    }
                }
                override fun onStartTrackingTouch(b: SeekBar) {}
                override fun onStopTrackingTouch(b: SeekBar) {}
            })
        }
        display(values)
        button("Auto",tools) { work({ JSONArray(call("auto",photo.path).toString()) },done=::display) }
        val zero = "[0,0,0,0,0,0]"
        button("Reset",tools) { display(JSONArray(zero)) }
        hint("Hold to see before")
        image.setOnTouchListener { _, e ->
            when (e.actionMasked) {
                MotionEvent.ACTION_DOWN -> drawPhoto(image,photo,1200,zero)
                MotionEvent.ACTION_UP,MotionEvent.ACTION_CANCEL -> drawPhoto(image,photo,1200,values.toString())
            }
            true
        }
        button("Cancel",bottom,action=back)
        button("Done",bottom,true) {
            val snapshot = values.toString()
            work({ saveSidecar(photo,"save",snapshot) }) { thumbnails.remove(photo.path); back() }
        }
    }
}

fun MainActivity.tags(photo: Photo, back: Action) {
    page("Tags",back)
    picture(photo,190)
    val names = library.firstOrNull { it.path == photo.path }?.tags.orEmpty().toMutableList()
    val chips = panel(body)
    val input = field("Add a tag")
    val matches = panel(body)
    fun update() {
        chips.removeAllViews()
        matches.removeAllViews()
        names.forEach { name -> button("$name　×",chips) { names.remove(name); update() } }
        val query = input.text.toString().trim()
        if (query.isEmpty()) return
        val counts = library.flatMap { it.tags }.groupingBy { it }.eachCount()
        val suggestions = counts.keys.filter { it.contains(query,true) }.take(8).toMutableList()
        if (suggestions.none { it.equals(query,true) }) suggestions.add(query)
        suggestions.filter { tag -> names.none { it.equals(tag,true) } }.forEach { tag ->
            button("$tag　${counts[tag]?.photos() ?: "New tag"}　+",matches) {
                names.add(tag)
                input.setText("")
            }
        }
    }
    input.addTextChangedListener(object: TextWatcher {
        override fun afterTextChanged(e: Editable?) = update()
        override fun beforeTextChanged(s: CharSequence?,start: Int,count: Int,after: Int) {}
        override fun onTextChanged(s: CharSequence?,start: Int,before: Int,count: Int) {}
    })
    update()
    button("Done",bottom,true) {
        val json = JSONArray(names + input.text.toString()).toString()
        work({ saveSidecar(photo,"tags",json) }) { refresh(back) }
    }
}

fun MainActivity.export(photo: Photo, back: Action) {
    page("Export",back)
    picture(photo,175,badge=true)
    heading("JPEG")
    val group = RadioGroup(this)
    body.addView(group)
    val full = RadioButton(this).apply { text = "Full size"; id = View.generateViewId() }
    group.addView(full)
    group.addView(RadioButton(this).apply { text = "Long edge     2048 px"; id = View.generateViewId() })
    group.check(full.id)
    val gps = Switch(this).apply { text = "Include location" }
    body.addView(gps)
    val download = if (photo.cloud) hint("The full photo will be downloaded.") else null
    work({ call("dimensions",photo.path).toString() to (photo.cloud && call("original",photo.path) != null) }) { (size,cached) ->
        if (size.isNotBlank()) full.text = "Full size     $size"
        if (cached) download?.visibility = View.GONE
    }
    button("Cancel",bottom,action=back)
    button("Export",bottom,true) {
        val limited = !full.isChecked
        val location = gps.isChecked
        if (photo.cloud) fetchPhoto(photo,false,back) { exportJpeg(photo,limited,location,back) }
        else exportJpeg(photo,limited,location,back)
    }
}

private fun MainActivity.exportJpeg(photo: Photo, limited: Boolean, location: Boolean, back: Action) {
    page("Export",back)
    picture(photo,200)
    heading("Exporting 1 photo")
    body.addView(ProgressBar(this))
    hint("Making a JPEG with your edits…")
    button("Cancel",action=back)
    val failed: Action = {
        page("Export",back)
        picture(photo,200)
        heading("Photo not exported")
        hint(COULD_NOT_FINISH)
        button("Done",bottom,true,action=back)
    }
    // Navigation invalidates the render callback before any shared MediaStore entry exists.
    work({ call("export",photo.path,limited,location)!!.asList() },failed) { result ->
        page("Export",back)
        heading("Exporting 1 photo")
        work({
            val jpeg = result[0].toJava(ByteArray::class.java)
            val values = ContentValues().apply {
                put(Media.DISPLAY_NAME,photo.name.substringBeforeLast('.')+".jpg")
                put(Media.MIME_TYPE,"image/jpeg")
                put(Media.RELATIVE_PATH,"Pictures/Exports")
                put(Media.IS_PENDING,1)
            }
            val uri = requireNotNull(contentResolver.insert(Media.EXTERNAL_CONTENT_URI,values))
            try {
                requireNotNull(contentResolver.openOutputStream(uri)).use { it.write(jpeg) }
                values.clear()
                values.put(Media.IS_PENDING,0)
                check(contentResolver.update(uri,values,null,null) == 1)
            } catch (e: Exception) {
                // Android 10 never removes a pending entry by itself; this one is only our unfinished copy.
                runCatching { contentResolver.delete(uri,null,null) }
                throw e
            }
            val name = contentResolver.query(uri,arrayOf(Media.DISPLAY_NAME),null,null,null)!!.use {
                check(it.moveToFirst())
                it.getString(0)
            }
            Triple(uri,name,jpeg.size.toLong())
        },failed) { (uri,name,size) ->
            page("Export",back)
            picture(photo,220)
            heading("Photo exported")
            label("Pictures/Exports/$name")
            hint("${result[1]} × ${result[2]} · ${sizeText(size)}" +
                if (result[3].toBoolean()) " · Include location" else " · No location")
            button("Share…",primary=true) {
                val send = Intent(Intent.ACTION_SEND).setType("image/jpeg")
                    .putExtra(Intent.EXTRA_STREAM,uri).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                startActivity(Intent.createChooser(send,null))
            }
            hint("Choose an app in Android to share this copy.")
            button("Done",bottom,action=back)
        }
    }
}
