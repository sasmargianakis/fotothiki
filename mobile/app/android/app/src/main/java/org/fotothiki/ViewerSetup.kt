package org.fotothiki

import android.text.InputType
import org.json.JSONObject

fun MainActivity.viewerSetup(kind: String = "s3", saved: Boolean = false) {
    page("Connect to storage", { if (saved) viewerHome() else finish() })
    heading("Open an existing library")
    hint("Read only. Photos load as you browse. The previous phone library stays on this device.")
    fun connect(data: JSONObject) {
        page("Opening library…", { message("Please wait for the connection to finish.") })
        hint("Checking the library and reading its catalogue…")
        work({ viewer.callAttr("connect", data.toString()) }, {
            viewerSetup(kind, saved)
            message("Could not open this library. Check the login, address and library identity.")
        }) { thumbnails.evictAll(); viewerHome() }
    }
    button("Use previous storage connection") { connect(JSONObject().put("existing", true)) }
    val tabs = panel(body, true)
    for (name in listOf("S3", "SFTP", "WebDAV")) {
        button(name, tabs, kind == name.lowercase()) { viewerSetup(name.lowercase(), saved) }
    }
    val fields = mutableMapOf<String, android.widget.EditText>()
    fun input(key: String, title: String, value: String = "") {
        fields[key] = field(title, value)
    }
    input("server", when(kind) {
        "sftp" -> "Host"
        "webdav" -> "Library URL (https://)"
        else -> "Endpoint (https://)"
    })
    if (kind == "s3") {
        input("bucket", "Bucket")
        input("region", "Region", "us-east-1")
    }
    if (kind == "sftp") {
        input("port", "Port", "22")
        input("fingerprint", "Trusted server fingerprint (SHA256:…)")
    }
    if (kind != "webdav") input("folder", "Library folder")
    input("user", if (kind == "s3") "Access key" else "User")
    input("password", if (kind == "s3") "Secret key" else "Password")
    fields.getValue("password").inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
    button("Open library", primary = true) {
        val data = JSONObject().put("kind", kind)
        fields.forEach { (key, field) ->
            val text = field.text.toString()
            data.put(key, if (key == "password") text else text.trim())
        }
        connect(data)
    }
    hint("Fotothiki $version".trim())
}
