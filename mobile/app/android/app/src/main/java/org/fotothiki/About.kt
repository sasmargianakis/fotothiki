package org.fotothiki

import android.content.Intent
import android.net.Uri

// Settings › About and licences: the version, Fotothiki's own licence, where the source is, and the
// open-source software the app carries. The licence texts are assets (app/build.gradle.kts copies them from
// the repository's LICENSE and licenses/ at build time). The full list with versions and sources is
// THIRD-PARTY-NOTICES.md, "Android app"; keep the two in step.

private const val SOURCE_URL = "https://github.com/sasmargianakis/fotothiki"
private const val GURU_HOST_URL = "https://guru-host.co.uk"

/** A component, its licence in words, and the asset under licences/ that holds the text ("" when the app
 *  carries no text of its own for it). */
private class Part(val name: String, val licence: String, val text: String = "")

private val PARTS = listOf(
    Part("Python", "Python Software Foundation License 2", "CPython-LICENSE.txt"),
    Part("Chaquopy", "MIT · github.com/chaquo/chaquopy"),
    Part("NumPy", "BSD 3-Clause", "numpy-LICENSE.txt"),
    Part("OpenBLAS (in NumPy)", "BSD 3-Clause · github.com/OpenMathLib/OpenBLAS"),
    Part("libgfortran (in NumPy)", "GPL 3 or later with the GCC Runtime Library Exception", "GCC-Runtime-Library-Exception-3.1.txt"),
    Part("Pillow", "MIT-CMU, with libjpeg-turbo", "Pillow-LICENSE.txt"),
    Part("rawpy", "MIT", "rawpy-LICENSE.txt"),
    Part("LibRaw (in rawpy)", "GNU Lesser General Public License 2.1", "LGPL-2.1.txt"),
    Part("libjpeg-turbo (in Pillow and LibRaw)", "IJG and BSD 3-Clause · libjpeg-turbo.org"),
    Part("Paramiko", "GNU Lesser General Public License 2.1 or later", "LGPL-2.1.txt"),
    Part("cryptography", "Apache 2.0 or BSD 3-Clause; the Apache text is shown", "Apache-2.0.txt"),
    Part("OpenSSL (in Python and cryptography)", "Apache 2.0", "Apache-2.0.txt"),
    Part("bcrypt", "Apache 2.0", "Apache-2.0.txt"),
    Part("PyNaCl", "Apache 2.0", "Apache-2.0.txt"),
    Part("libsodium (in PyNaCl)", "ISC", "PyNaCl-LICENSE.libsodium.txt"),
    Part("invoke", "BSD 2-Clause", "invoke-LICENSE.txt"),
    Part("cffi", "MIT · github.com/python-cffi/cffi"),
    Part("pycparser", "BSD 3-Clause", "pycparser-LICENSE.txt"),
    Part("libffi", "MIT · github.com/libffi/libffi"),
    Part("LLVM libc++", "Apache 2.0 with LLVM Exceptions · libcxx.llvm.org", "Apache-2.0.txt"),
    Part("SQLite", "Public domain"),
    Part("Lensfun (its lens formulas; profiles made on the computer use its database, CC BY-SA 3.0)",
        "GNU Lesser General Public License 3", "LGPL-3.0.txt"),
    Part("Kotlin standard library", "Apache 2.0", "Apache-2.0.txt"),
)

private fun MainActivity.open(url: String) {
    runCatching { startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) }
        .onFailure { message("Could not open $url") }
}

fun MainActivity.about() {
    page("About and licences", { if (sync.real) viewerSettings() else settings() })
    heading("Fotothiki $version".trim())
    label("© 2026 Stylianos Asmargianakis, Guru-host")
    hint("Free software under the GNU General Public License, version 3 or later. It comes with no warranty.")
    row("GNU General Public License 3　›", "The licence of Fotothiki") { licenceText("GNU General Public License 3", "GPL-3.0.txt") }  // not "Fotothiki": that title has no back arrow
    row("Source code　›", SOURCE_URL.removePrefix("https://")) { open(SOURCE_URL) }
    row("Guru-host　›", GURU_HOST_URL.removePrefix("https://")) { open(GURU_HOST_URL) }
    heading("Open-source software in this app")
    for (part in PARTS) {
        if (part.text.isEmpty()) row(part.name, part.licence)
        else row("${part.name}　›", part.licence) { licenceText(part.name, part.text) }
    }
    hint("Versions and where each one comes from are in THIRD-PARTY-NOTICES.md, with the source code.")
}

private fun MainActivity.licenceText(name: String, asset: String) {
    page(name, { about() })
    val text = runCatching { assets.open("licences/$asset").bufferedReader().use { it.readText() } }.getOrNull()
    if (text == null) label("The licence text is missing from this build.")
    else label(text, size = 12).setTextIsSelectable(true)
}
