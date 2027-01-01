plugins {
    id("com.android.application")
    id("com.chaquo.python")
}

// rawpy has no Android build on any package index for Python 3.13: ../wheels/build_rawpy.sh makes one.
val wheels = rootDir.resolve("../wheels/dist")
// -Pabis=arm64-v8a builds for phones only, as a release would (Chaquopy keeps Python's native code in assets,
// so a per-ABI split alone does not drop the other ABI's libraries).
val abis = (findProperty("abis") as String?)?.split(",") ?: listOf("arm64-v8a", "x86_64")

android {
    namespace = "org.fotothiki"
    compileSdk = 36
    defaultConfig {
        applicationId = "org.fotothiki"
        manifestPlaceholders["appLabel"] = "Fotothiki"
        minSdk = 29
        targetSdk = 36
        versionCode = 20600  // major * 10000 + minor * 100 + patch, the desktop's version
        versionName = "2.6.0"
        ndk { abiFilters += abis }  // phones, and the emulator on this computer
    }
    // Release signing comes from the environment (build.sh reads ~/.android/fotothiki-release.env), never from
    // the repository. Without it a release build is left unsigned.
    val releaseKey = System.getenv("FOTOTHIKI_RELEASE_KEYSTORE")?.let { file(it) }?.takeIf { it.isFile }
    signingConfigs {
        if (releaseKey != null) {
            create("release") {
                storeFile = releaseKey
                storePassword = System.getenv("FOTOTHIKI_RELEASE_PASSWORD")
                keyAlias = System.getenv("FOTOTHIKI_RELEASE_ALIAS") ?: "fotothiki"
                keyPassword = System.getenv("FOTOTHIKI_RELEASE_PASSWORD")
            }
        }
    }
    buildTypes {
        getByName("debug") {
            if (providers.gradleProperty("sideBySide").orNull == "true") {
                applicationIdSuffix = ".dev"
                versionNameSuffix = "-dev"
                manifestPlaceholders["appLabel"] = "Fotothiki Dev"
            }
        }
        getByName("release") {
            isMinifyEnabled = false  // Kotlin is small; Python and its native code are not touched by R8 anyway
            if (releaseKey != null) signingConfig = signingConfigs.getByName("release")
        }
    }
    splits {
        abi {  // one APK per ABI as well as the universal one, to measure what a phone really downloads
            isEnable = true
            reset()
            include(*abis.toTypedArray())
            isUniversalApk = true
        }
    }
}

// The licence texts the About page shows (About.kt), copied from the repository so there is one copy of each.
val repo = rootDir.resolve("../../..")
val licenceAssets = layout.buildDirectory.dir("licence-assets").get().asFile  // a plain folder: AGP takes no provider here
val copyLicences = tasks.register<Sync>("copyLicences") {  // Sync: a text no longer listed leaves the folder
    from(repo.resolve("LICENSE")) { rename { "GPL-3.0.txt" } }
    from(repo.resolve("licenses")) {
        include("LGPL-2.1.txt", "LGPL-3.0.txt", "Apache-2.0.txt", "GCC-Runtime-Library-Exception-3.1.txt")
    }
    from(repo.resolve("licenses/python")) {
        include("CPython-LICENSE.txt", "Pillow-LICENSE.txt", "rawpy-LICENSE.txt",
            "PyNaCl-LICENSE.libsodium.txt", "invoke-LICENSE.txt", "pycparser-LICENSE.txt")
    }
    from(repo.resolve("licenses/numpy/LICENSE.txt")) { rename { "numpy-LICENSE.txt" } }
    into(licenceAssets.resolve("licences"))
}
android.sourceSets.getByName("main").assets.srcDir(licenceAssets)
tasks.named("preBuild") { dependsOn(copyLicences) }

chaquopy {
    defaultConfig {
        version = "3.13"
        buildPython("python3.13")
        pip {
            options("--find-links", wheels.absolutePath)
            install("numpy==2.6.0")       // PyPI Android wheels for both CPython 3.13 targets
            install("pillow==13.0.0+fotothiki.1")
            install("paramiko==5.1.0")
            install("rawpy==0.28.0")     // from ../wheels/dist
        }
    }
    sourceSets {
        getByName("main") {
            // The desktop app's own code, unchanged: core/ (images, connectors, the sync engine) and the storage
            // sync manager, which runs here on core/eventloop.py instead of Qt (phone_sync.py).
            srcDir("../../../../src")
            include("fotothiki/__init__.py", "phone.py", "phone_camera.py", "phone_viewer.py", "phone_tags.py", "phone_editor.py", "phone_place.py", "phone_sync.py",
                "fotothiki/storagesync.py", "fotothiki/relay_guard.py", "fotothiki/core/**/*.py",
                "fotothiki/data/__init__.py", "fotothiki/data/export_presets.json")
        }
    }
}
