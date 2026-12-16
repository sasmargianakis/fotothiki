# Android test build (issue #12)

A small Android app that runs Fotothiki's own image code (`src/fotothiki/core/`, unchanged) on a phone, to
prove it works there and to measure it. The result is in `docs/design/android-test-build.md`.

## Build

```bash
mobile/testbuild/build.sh
```

This builds rawpy for Android (`wheels/build_rawpy.sh`, a few minutes the first time) and then the debug APKs
in `android/app/build/outputs/apk/debug/`. It needs the Android SDK (`ANDROID_HOME`, default `~/Android/Sdk`)
with NDK 27.3.13750724 (`sdkmanager "ndk;27.3.13750724"`), Java 17 or newer, `python3.13`, `cmake` and `make`.
Downloads (Gradle 9.9.4, checked against its SHA-256, the NDK build inputs, Python packages) go under `~/Android`,
never into the repository.

For the size a phone would download, build for phones only: `mobile/testbuild/build.sh assembleRelease -Pabis=arm64-v8a`.

## Run the tests on an emulator or a phone

```bash
.venv/bin/python mobile/testbuild/compare.py prepare <samples>
mobile/testbuild/run_on_device.sh <samples>
```

`<samples>` is a folder outside the repository holding `sony_a7m3.ARW`, the CC0 Sony A7 III sample from
raw.pixls.us ("Sony - ILCE-7M3 - 14bit 14bit compressed (3:2).ARW", SHA-256 `250784580ea5…0d0f`). `prepare`
makes the JPEG and the 2000 px preview from it. `run_on_device.sh` installs the app on the one connected device
(or `ANDROID_SERIAL`), starts a throwaway SFTP server and a self-signed HTTPS server in Docker and on this
computer, reaches them from the device over `adb reverse`, runs every test, pulls the results and compares them
with the same test run here. Nothing touches a real photo folder or a real storage.

## What is where

| File | What it does |
|---|---|
| `wheels/build_rawpy.sh` | Cross-builds LibRaw 0.22.2, libjpeg-turbo and rawpy 0.28.0 for arm64-v8a and x86_64, as wheels |
| `android/` | The Gradle project: Chaquopy 17.2, Python 3.13, a plain Android screen with a picture and two sliders |
| `android/app/src/main/python/fotobench.py` | The image test, the same file on the phone and on the desktop |
| `android/app/src/main/python/devicechecks.py` | HTTPS, SFTP (paramiko and asyncssh), SHA-256 / BLAKE2 timing, Android Keystore |
| `compare.py` | Desktop side: make the inputs, run the test here, compare pixel by pixel |
| `run_on_device.sh` | Install, run, fetch and compare on an emulator or phone |
