#!/usr/bin/env bash
# Start a dedicated API 29 AVD. This script never installs an APK or addresses an adb device.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p build
cd build
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/Sdk}"
export ANDROID_AVD_HOME="$PWD/avd"
image="$ANDROID_HOME/system-images/android-29/google_apis/x86_64"
emulator="$ANDROID_HOME/emulator/emulator"
if [[ -x sdk/emulator/emulator ]]; then
    emulator="$PWD/sdk/emulator/emulator"
fi
if [[ -f api29/images/x86_64/system.img ]]; then
    image="$PWD/api29/images/x86_64"
fi
[[ -x "$emulator" && -f "$image/system.img" ]] || {
    echo 'Install the Android emulator and system-images;android-29;google_apis;x86_64 first.' >&2
    exit 1
}
avd="$ANDROID_AVD_HOME/Foto29.avd"
mkdir -p "$avd"
cat >"$ANDROID_AVD_HOME/Foto29.ini" <<EOF
avd.ini.encoding=UTF-8
path=$avd
target=android-29
EOF
cat >"$avd/config.ini" <<EOF
AvdId=Foto29
avd.ini.displayname=Foto29
abi.type=x86_64
hw.cpu.arch=x86_64
hw.cpu.ncore=2
hw.ramSize=2560
hw.gpu.enabled=yes
hw.gpu.mode=software
hw.lcd.width=1080
hw.lcd.height=2340
hw.lcd.density=440
hw.keyboard=yes
hw.mainKeys=no
hw.camera.back=none
hw.camera.front=none
disk.dataPartition.size=4G
image.sysdir.1=$image/
tag.id=google_apis
tag.display=Google APIs
vm.heapSize=384
EOF
exec "$emulator" -avd Foto29 -no-window -no-audio -no-snapshot -no-boot-anim -no-metrics -gpu software -port 5584
