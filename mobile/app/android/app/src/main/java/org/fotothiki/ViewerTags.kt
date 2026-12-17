package org.fotothiki

import android.app.AlertDialog
import org.json.JSONArray

internal fun MainActivity.editingControls(pending: List<String>) {
    fun mode(enable: Boolean) {
        work({ viewer.callAttr("editing",enable) }) {
            viewerEditing = enable
            viewerSettings()
        }
    }
    button(if (viewerEditing) "Return to read only" else "Enable editing") {
        if (viewerEditing) mode(false)
        else AlertDialog.Builder(this).setTitle("Enable editing for this session?")
            .setMessage("Saving tags and edits syncs them to your other devices. Originals stay unchanged. Restarting returns to read only.")
            .setNegativeButton("Cancel",null).setPositiveButton("Enable") { _,_ -> mode(true) }.show()
    }
    if (pending.isNotEmpty()) {
        hint("Pending tags · ${pending.size}\n" + pending.take(3).joinToString("\n"))
        if (viewerEditing) button("Retry tag sync") { sendTags { viewerSettings() } }
    }
}

private fun MainActivity.sendTags(resume: Action) {
    page("Syncing tags",resume)
    hint("Saved on this phone. Checking for changes on storage…")
    work({ viewer.callAttr("sync_tags")!!.toInt() }, {
        resume()
        message("Tags saved on phone. Retry in Storage.")
    }) { remaining ->
        thumbnails.evictAll()
        resume()
        message(if (remaining == 0) "Tags synced." else "Photo or settings changed. $remaining pending in Storage.")
    }
}

internal fun MainActivity.viewerTags(paths: List<String>, resume: Action) {
    page("Tags",resume)
    val selection = JSONArray(paths).toString()
    heading(paths.size.photos())
    work({ JSONArray(viewer.callAttr("tag_names",selection).toString()).strings() }, {
        hint("Settings unavailable or changed. Check pending tags in Storage.")
    }) { names ->
        val removed = mutableSetOf<String>()
        val added = mutableSetOf<String>()
        if (paths.size > 1) hint("New tags apply to all selected photos. Tap an existing tag to remove it from all.")
        val chips = panel(body)
        val input = field("Add a tag")
        fun update() {
            chips.removeAllViews()
            for (name in names) button(if (name in removed) "Undo removal · $name" else "$name   ×",chips) {
                if (!removed.add(name)) removed.remove(name)
                update()
            }
            for (name in added) button("+ $name   ×",chips) { added.remove(name); update() }
        }
        fun add() {
            val value = input.text.toString().trim()
            if (value.isNotEmpty()) added.add(value)
            input.setText("")
            update()
        }
        update()
        button("Add",action=::add)
        button("Cancel",bottom,action=resume)
        button("Done",bottom,true) {
            add()
            val plus = JSONArray(added).toString()
            val minus = JSONArray(removed).toString()
            work({ viewer.callAttr("save_tags",selection,plus,minus) },
                { message("Could not save tags. Check storage and pending changes.") }) { sendTags(resume) }
        }
    }
}
