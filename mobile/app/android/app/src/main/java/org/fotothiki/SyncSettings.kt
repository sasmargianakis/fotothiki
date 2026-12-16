package org.fotothiki

import android.text.InputType
import android.widget.*

fun MainActivity.syncSettings() {
    fakePage("Settings",{demo()},2)
    val prefs = sync.preferences()
    val options = RadioGroup(this)
    body.addView(options)
    val automatic = RadioButton(this).apply {
        text = "Sync automatically\nA minute after you stop making changes, when the app opens and every few minutes"
        id = android.view.View.generateViewId()
    }
    options.addView(automatic)
    val manual = RadioButton(this).apply { text = "Only when I press Sync"; id = android.view.View.generateViewId() }
    options.addView(manual)
    options.check(if (prefs.automatic) automatic.id else manual.id)
    val wifi = Switch(this).apply { text = "Wi-Fi only"; isChecked = prefs.wifi }
    body.addView(wifi)
    val limit = field("Ask before one sync deletes more than",prefs.limit.toString())
    limit.inputType = InputType.TYPE_CLASS_NUMBER
    hint("photos")
    val name = field("Name of this phone",prefs.name)
    row("What this phone keeps",sync.kept().description()+"　›") { keep { syncSettings() } }
    row("Free up space…　›") { free() }
    row("Storage",(sync.storageRow()?.line ?: "")+"　›") { storage() }
    button("Turn off storage sync…",danger=true) { turnOff() }
    button("Done",top) {
        sync.configure(prefs.copy(automatic=automatic.isChecked,wifi=wifi.isChecked,
            limit=limit.text.toString().toIntOrNull() ?: prefs.limit,name=name.text.toString()))
        if (!wifi.isChecked && sync.status().problem == "wifi") sync.syncNow()
        status()
    }
}

fun MainActivity.storage() {
    fakePage("Storage",{syncSettings()})
    val line = if (sync.real) sync.storageRow()?.line.orEmpty() else STORE
    val kind = if (sync.real) line.substringBefore(" ·").takeIf { it in kinds } ?: "S3" else "S3"
    label(line)
    val days = field("Keep deleted and replaced files on the storage for",sync.preferences().days.toString())
    days.inputType = InputType.TYPE_CLASS_NUMBER
    hint("days")
    button("Change the login…") { login(kind) }
    button("Test connection") { test(if (sync.real) STORED else Draft("S3",STORE),true) }
    button("Check the storage…") {
        sync.checkStorage { row("Check the storage",it) }
    }
    hint("The check never deletes files.")
    button("Done",bottom,true) {
        sync.configure(sync.preferences().copy(days=days.text.toString().toIntOrNull() ?: 30))
        syncSettings()
    }
}

fun MainActivity.login(kind: String) {
    fakePage("Log in again",{storage()})
    heading(kind)
    val address = if (sync.real) sync.storageRow()?.line.orEmpty()
        else listOf(STORE,"files.example.com · photos/library","https://cloud.example.com/Photos")[kinds.indexOf(kind)]
    hint(address)
    val typed = loginFields(kind,true)
    val real = sync as? RealSync
    if (real != null) {
        button("Cancel",bottom) { storage() }
        button("Log in",bottom,true) {
            val (user, secret) = typed()
            fakePage("Log in again",{storage()})
            heading(kind)
            hint(address)
            val waiting = hint("Testing…")
            real.hostQuestion = { q -> hostAnswer(q, { storage() }) { login(kind) } }
            real.changeLogin(Draft(kind,"",port=real.sftpPort,user=user,secret=secret)) { result ->
                waiting.visibility = android.view.View.GONE
                result.lines.forEach { row((if (it.level=="ok") "✓　" else "")+it.text,it.detail) }
                if (result.ok) button("Done",bottom,true) { storage() }
                else button("Try again",bottom,true) { login(kind) }
            }
        }
        return
    }
    button("Cancel",bottom) { storage() }
    button("Log in",bottom,true) {
        if (kind=="SFTP") keyCheck { test(Draft(kind,address),true) }
        else test(Draft(kind,address),true)
    }
}

fun MainActivity.changedKey(host: String = "files.example.com", saved: String = "[Previous fingerprint]",
                             found: String = "[New fingerprint]", back: Action = { demo() },
                             forget: Action = { login("SFTP") }) {
    fakePage("The server’s key has changed",back)
    heading(host)
    label("The server was reinstalled or something else is answering at this address.")
    row("Saved key",saved)
    row("Server’s key",found)
    hint("No login was sent. Check the change and the new key with your provider. If you cannot verify both, stop here.")
    button("Forget the saved key…",danger=true,action=forget)
    hint("You will be asked to check the key again.")
    button("Back",bottom,action=back)
}

fun MainActivity.fakeDelete() {
    fakePage("Delete photo?",{original("preview")})
    art()
    heading("Delete Boat.ARW everywhere?")
    label("The next sync deletes it on the storage and your other devices. Deleted copies are held for 30 days.")
    hint("To remove just the full copy on this phone, use Free up space.")
    button("Free up space…") { free() }
    button("Delete it everywhere",danger=true) { sync.deletePhoto(BOAT); fakeHeld(false) }
    button("Cancel") { original("preview") }
}

fun MainActivity.fakeHeld(remote: Boolean, load: Boolean = true, restored: Set<String> = emptySet()) {
    fakePage("Holding folder")
    // The real list arrives a moment later: the page draws again then, without asking for it again.
    if (load) sync.loadHeld(remote)
    if (load && restored.isEmpty()) (sync as? RealSync)?.restoreNotes = emptyList()  // a fresh visit
    sync.listen { fakeHeld(remote,false,restored) }
    val tabs = panel(body,true)
    button("This phone",tabs,!remote) { fakeHeld(false) }
    button("Storage",tabs,remote) { fakeHeld(true) }
    val chosen = mutableSetOf<String>()
    val items = sync.held(remote)
    items.forEach { file ->
        body.addView(CheckBox(this).apply {
            text = file.path+"\n"+file.detail
            setOnCheckedChangeListener { _,yes -> if (yes) chosen.add(file.path) else chosen.remove(file.path) }
        })
    }
    hint(if (remote) "Restore copies the photo to this phone. It never writes over a file that is here." else "Files stay here for ${sync.preferences().days} days.")
    val real = sync as? RealSync
    if (real != null) real.restoreNotes.forEach { (what,detail) -> row(what,detail) }
    else restored.forEach { row("$it restored","Will be uploaded at the next sync.") }
    button("Restore") {
        real?.restoreNotes = emptyList()
        sync.restore(remote,chosen)
        fakeHeld(remote,true,restored+chosen)
    }
    if (items.isEmpty()) return
    button("Empty now…",danger=true) {
        fakePage("Holding folder",{fakeHeld(remote)})
        heading(if (remote) "Empty the holding folder on the storage?" else "Empty the holding folder on this phone?")
        val days = sync.preferences().days
        // Every held file counts (older versions of a path too), not only the rows listed above.
        val totals = real?.heldTotals(remote)
        val what = totals?.let { if (it.files == 1) "1 file" else "${it.files} files" }
        if (totals != null) label("All $what · ${sizeText(totals.bytes)} will be removed for good, even those held for less than $days days.")
        else label("All 57 files · 2.1 GB will be removed for good, even those held for less than 30 days.")
        button(if (totals != null) "Remove $what for good" else "Remove 57 files for good",danger=true) { sync.empty(remote); fakeHeld(remote) }
        button("Cancel") { fakeHeld(remote) }
    }
}

fun MainActivity.free() {
    if (sync.real) return realFree()
    fakePage("Free up space")
    heading("Don’t keep Trips/Harbour on this phone?")
    sampleGrid(1)
    label("Each of its 42 photos is checked on the storage first, right now. A photo that is not safely there stays here.")
    hint("Frees up to 1.9 GB. Previews stay here.")
    button("Check and free the space",primary=true) {
        sync.freeSpace("Trips/Harbour") {
            fakePage("Free up space")
            heading("${sizeText(it.size)} freed")
            row("${it.files} full photos removed from this phone","Their previews are still here.")
            it.kept.groupBy { entry -> entry.second }.forEach { (reason,files) ->
                row("${files.size.photos()} stayed here",reason)
            }
            button("Sync now") { sync.syncNow(); status() }
            button("Try now") { free() }
        }
    }
    button("Cancel") { demo() }
}

/** The phone's folders that hold full photos; one is chosen, checked on the storage and freed. */
fun MainActivity.realFree() {
    fakePage("Free up space",{ syncSettings() })
    val rows = org.json.JSONArray(call("folders_here").toString())
    if (rows.length() == 0) {
        label("No full photos are on this phone. Only previews are here.")
        button("Done") { syncSettings() }
        return
    }
    label("Choose a folder. Its photos stay on the storage and their previews stay here.")
    for (i in 0 until rows.length()) {
        val r = rows.getJSONArray(i)
        val folder = r.getString(0); val count = r.getInt(1); val size = r.getLong(2); val other = r.optInt(3)
        row(folder,"${count.photos()}${others(other)} · ${sizeText(size)}　›") { freeOne(folder,count,size,other) }
    }
    button("Cancel") { syncSettings() }
}

/** Files in a folder that are not photos (notes, videos) leave with it, so they are counted too. */
private fun others(n: Int) = when (n) { 0 -> ""; 1 -> " and 1 other file"; else -> " and $n other files" }

fun MainActivity.freeOne(folder: String, count: Int, size: Long, other: Int = 0) {
    fakePage("Free up space",{ realFree() })
    heading("Don’t keep $folder on this phone?")
    label((if (count + other == 1) "Its file is" else "Each of its ${count.photos()}${others(other)} is") + " checked on the storage first, right now. A file that is not safely there stays here.")
    hint("Frees up to ${sizeText(size)}. Previews stay here.")
    button("Check and free the space",primary=true) {
        val waiting = hint("Syncing, then checking…")
        sync.freeSpace(folder) {
            fakePage("Free up space",{ syncSettings() })
            heading("${sizeText(it.size)} freed")
            // The engine's own count: every file that left, photos and any others.
            row("${it.files} ${if (it.files == 1) "file" else "files"} removed from this phone","The photos' previews are still here.")
            it.kept.groupBy { entry -> entry.second }.forEach { (reason,files) ->
                row("${files.size} ${if (files.size == 1) "file" else "files"} stayed here",reason)
            }
            button("Done") { syncSettings() }
        }
        waiting.visibility = android.view.View.VISIBLE
    }
    button("Cancel") { realFree() }
}

fun MainActivity.turnOff() {
    fakePage("Storage sync")
    heading("Turn off storage sync on this phone?")
    label("Nothing is deleted on this phone or on the storage. The other devices carry on syncing.")
    hint("Changes waiting here will not be sent. A preview needs a connection to the storage to open in full.")
    button("Cancel") { syncSettings() }
    button("Turn off",danger=true) { sync.turnOff(); home() }
}
