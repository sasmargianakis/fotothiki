// Fotothiki's Android test build (issue #12): Chaquopy runs the project's own src/fotothiki/core/ unchanged.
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
    namespace = "org.fotothiki.testbuild"
    compileSdk = 36
    defaultConfig {
        applicationId = "org.fotothiki.testbuild"
        minSdk = 24
        targetSdk = 36
        versionCode = 1
        versionName = "0.1"
        ndk { abiFilters += abis }  // phones, and the emulator on this computer
    }
    buildTypes {
        getByName("release") { signingConfig = signingConfigs.getByName("debug") }  // a test build only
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

chaquopy {
    defaultConfig {
        version = "3.13"
        buildPython("python3.13")
        pip {
            options("--find-links", wheels.absolutePath)
            install("numpy==1.26.2")     // the newest NumPy Chaquopy builds for 3.13; desktop has 2.x
            install("pillow==11.0.0")
            install("rawpy==0.28.0")     // from ../wheels/dist
            install("paramiko")
            install("asyncssh")
        }
    }
    sourceSets {
        getByName("main") {
            // The desktop app's own image code, unchanged: only the package marker and core/.
            srcDir("../../../../src")
            include("fotothiki/__init__.py", "fotothiki/core/**", "*.py")
        }
    }
}
