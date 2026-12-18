package org.fotothiki

import android.app.AlertDialog
import org.json.JSONArray
import android.content.ContentValues
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.provider.MediaStore.Images.Media

internal data class ExportOptions(val preset: String = "original", val webp: Boolean = false,
                                  val cached: Boolean = false, val border: Boolean = false)

/** MediaStore owns only independent copies. Never index the original or cache directories. */
internal fun MainActivity.saveViewerCopy(path: String, share: Boolean, edited: ByteArray? = null,
                                         options: ExportOptions = ExportOptions()): Uri {
    val bitmap = if (share && edited == null) requireNotNull(BitmapFactory.decodeFile(
        viewer.callAttr("image",path,"display").toString())) else null
    val encoded = edited ?: if (!share) viewer.callAttr("export",path,
        options.preset, options.webp, options.cached, options.border)!!.toJava(ByteArray::class.java) else null
    val values = ContentValues().apply {
        put(Media.DISPLAY_NAME, path.substringAfterLast('/').substringBeforeLast('.') + if (options.webp) ".webp" else ".jpg")
        put(Media.MIME_TYPE, if (options.webp) "image/webp" else "image/jpeg")
        put(Media.RELATIVE_PATH, "Pictures/Exports")
        put(Media.IS_PENDING, 1)
    }
    val uri = requireNotNull(contentResolver.insert(Media.EXTERNAL_CONTENT_URI,values))
    try {
        requireNotNull(contentResolver.openOutputStream(uri)).use { output ->
            if (bitmap != null) check(bitmap.compress(Bitmap.CompressFormat.JPEG, 95, output))
            else output.write(requireNotNull(encoded))
        }
        values.clear()
        values.put(Media.IS_PENDING, 0)
        check(contentResolver.update(uri,values,null,null) == 1)
        return uri
    } catch (e: Exception) {
        runCatching { contentResolver.delete(uri,null,null) }
        throw e
    } finally { bitmap?.recycle() }
}

internal fun MainActivity.viewerAction(action: String, paths: List<String>, resume: Action) {
    val offline = action == "Offline"
    val share = action == "Share"
    var options = ExportOptions()
    page(action, resume)
    heading(paths.size.photos())
    hint(when {
        offline -> "Save thumbnails and previews outside the automatic cache. Bulk downloads use Wi-Fi by default."
        share -> "Save viewing-size JPEGs to Pictures/Exports and open Android’s share menu."
        else -> "Save edited copies to Pictures/Exports. Original downloads missing files. Cached preview uses only saved viewing copies, up to 2048 px before resizing."
    })
    if (!offline && !share) {
        lateinit var fitButton: android.widget.Button
        lateinit var sizeButton: android.widget.Button
        sizeButton = button("Size · Full size") {
            work({ JSONArray(viewer.callAttr("export_options").toString()) }) { rows ->
                val labels = arrayOf(if (options.cached) "Preview size" else "Full size") +
                    Array(rows.length()) { rows.getJSONArray(it).getString(1) }
                AlertDialog.Builder(this).setTitle("Export size").setItems(labels) { _, i ->
                    val row = rows.optJSONArray(i - 1)
                    options = options.copy(preset = row?.getString(0) ?: "original")
                    sizeButton.text = "Size · " + labels[i]
                    fitButton.visibility = if (row?.getBoolean(2) == true) android.view.View.VISIBLE else android.view.View.GONE
                }.show()
            }
        }
        fitButton = button("Fit · Crop to fill") {
            options = options.copy(border = !options.border)
            fitButton.text = if (options.border) "Fit · Black border" else "Fit · Crop to fill"
        }
        fitButton.visibility = android.view.View.GONE
        lateinit var format: android.widget.Button
        format = button("Format · JPEG") {
            options = options.copy(webp = !options.webp)
            format.text = if (options.webp) "Format · WebP" else "Format · JPEG"
        }
        lateinit var source: android.widget.Button
        source = button("Source · Original") {
            options = options.copy(cached = !options.cached)
            source.text = if (options.cached) "Source · Cached preview" else "Source · Original"
            if (options.preset == "original") sizeButton.text = if (options.cached) "Size · Preview size" else "Size · Full size"
        }
    }
    button(if (offline) "Make available offline" else if (share) "Save and share" else "Export", primary=true) {
        page(action, resume)
        val progress = heading("")
        val uris = arrayListOf<Uri>()
        fun next(i: Int) {
            if (i == paths.size) {
                resume()
                if (share) {
                    val send = if (uris.size == 1) Intent(Intent.ACTION_SEND).putExtra(Intent.EXTRA_STREAM,uris[0])
                        else Intent(Intent.ACTION_SEND_MULTIPLE).putParcelableArrayListExtra(Intent.EXTRA_STREAM,uris)
                    send.type = "image/jpeg"
                    send.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    startActivity(Intent.createChooser(send,null))
                } else message(if (offline) "Saved offline." else "Saved to Pictures/Exports.")
                return
            }
            progress.text = "Photo ${i+1} of ${paths.size}"
            work({
                if (offline) { viewer.callAttr("pin",paths[i]); null }
                else saveViewerCopy(paths[i],share,options=options)
            }, {
                progress.text = "Completed $i of ${paths.size}"
                hint(if (options.cached) "Preview unavailable or insufficient space. Completed copies were kept." else "Check Wi-Fi, available space and the photo on storage. Completed copies were kept.")
                button("Back to album",action=resume)
            }) { uri ->
                if (uri != null) uris.add(uri)
                next(i+1)
            }
        }
        button("Stop after current photo", bottom, action=resume)
        next(0)
    }
}

internal const val ORIGINAL_REQUEST = 73

internal fun MainActivity.downloadOriginal(path: String) {
    message("Downloading original…")
    work({
        val source = viewer.callAttr("image",path,"original").toString()
        check(java.io.File(source).isFile)
        source
    }, { message("Original unavailable. Check the connection and available space.") }) { source ->
        pendingOriginal = source
        startActivityForResult(Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "application/octet-stream"
            putExtra(Intent.EXTRA_TITLE,path.substringAfterLast('/'))
        }, ORIGINAL_REQUEST)
    }
}

internal fun MainActivity.writeOriginal(source: String, destination: Uri) {
    work({
        java.io.File(source).inputStream().use { input ->
            requireNotNull(contentResolver.openOutputStream(destination)).use { output -> input.copyTo(output) }
        }
    }, { message("Download failed. Check the connection and available space.") }) {
        message("Original saved.")
    }
}
