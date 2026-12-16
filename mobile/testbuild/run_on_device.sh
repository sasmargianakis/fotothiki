#!/usr/bin/env bash
# Install the test app on the connected emulator or phone, run every test, fetch the results and compare
# them with the same test on this computer.
#
#   mobile/testbuild/run_on_device.sh <samples folder> [results folder]
#
# <samples folder> must hold sony_a7m3.ARW and what `compare.py prepare` makes from it. With more than one
# device connected, choose one with ANDROID_SERIAL=<serial>. Docker is used for a throwaway SFTP server
# (removed at the end); the device reaches it over adb (adb reverse), so nothing is opened on the network.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
SAMPLES="$(cd "$1" && pwd)"
RESULTS="${2:-$SAMPLES/results-$(date +%Y%m%d-%H%M%S)}"
ADB="${ADB:-$(command -v adb || echo "$HOME/Android/Sdk/platform-tools/adb")}"
PKG=org.fotothiki.testbuild
FILES=/sdcard/Android/data/$PKG/files
SFTP_NAME=fotothiki-sftp-test
SFTP_PORT=2222

ABI="$("$ADB" shell getprop ro.product.cpu.abi | tr -d '\r')"
MODEL="$("$ADB" shell getprop ro.product.model | tr -d '\r')"
echo "Device: $MODEL ($ABI)"
APK="$HERE/android/app/build/outputs/apk/debug/app-$ABI-debug.apk"
[ -f "$APK" ] || { echo "No $APK: run mobile/testbuild/build.sh first" >&2; exit 1; }
mkdir -p "$RESULTS"

# --- throwaway SFTP server ----------------------------------------------------------------------------------
PASS="$(head -c 18 /dev/urandom | base64 | tr -d '/+=')"
docker rm -f "$SFTP_NAME" >/dev/null 2>&1 || true
USERS="$(mktemp)"  # the test login goes in a mounted file, not on a command line
echo "tester:$PASS:::upload" > "$USERS"
chmod 644 "$USERS"
docker run -d --name "$SFTP_NAME" -p "127.0.0.1:$SFTP_PORT:22" -v "$USERS:/etc/sftp/users.conf:ro" atmoz/sftp:alpine >/dev/null
trap 'docker rm -f "$SFTP_NAME" >/dev/null 2>&1 || true; rm -f "$USERS"; "$ADB" shell rm -f "$FILES/sftp_test.json" >/dev/null 2>&1 || true; kill ${TLS_PID:-} 2>/dev/null || true; rm -rf "${TLS:-}"' EXIT
for _ in $(seq 30); do
  KEYS="$(ssh-keyscan -p "$SFTP_PORT" 127.0.0.1 2>/dev/null | awk '{print $2" "$3}')" && [ -n "$KEYS" ] && break
  sleep 1
done
# a local HTTPS server with a self-signed certificate, which the phone must refuse
TLS="$(mktemp -d)"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1 -keyout "$TLS/key.pem" -out "$TLS/cert.pem" 2>/dev/null
python3 -c '
import http.server, ssl, sys
srv = http.server.HTTPServer(("127.0.0.1", 8443), http.server.SimpleHTTPRequestHandler)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain(sys.argv[1], sys.argv[2])
srv.socket = ctx.wrap_socket(srv.socket, server_side=True); srv.serve_forever()' "$TLS/cert.pem" "$TLS/key.pem" >/dev/null 2>&1 &
TLS_PID=$!
"$ADB" reverse tcp:8443 tcp:8443 >/dev/null
CFG="$(mktemp)"
SFTP_TEST_PASS="$PASS" python3 - "$CFG" "$SFTP_PORT" <<EOF
import json, os, sys
keys = """$KEYS""".strip().splitlines()
json.dump({"host": "127.0.0.1", "port": int(sys.argv[2]), "user": "tester", "password": os.environ["SFTP_TEST_PASS"],
           "dir": "upload", "host_keys": keys, "self_signed_url": "https://127.0.0.1:8443/"}, open(sys.argv[1], "w"))
EOF
"$ADB" reverse "tcp:$SFTP_PORT" "tcp:$SFTP_PORT" >/dev/null

# --- install, push the inputs, run ---------------------------------------------------------------------------
"$ADB" install -r "$APK" >/dev/null
"$ADB" shell mkdir -p "$FILES"
"$ADB" shell rm -rf "$FILES/out"
for f in sony_a7m3.ARW sony_a7m3.jpg preview.npy preview.npz; do "$ADB" push -q "$SAMPLES/$f" "$FILES/$f"; done
"$ADB" push -q "$CFG" "$FILES/sftp_test.json"
rm -f "$CFG"
"$ADB" logcat -c
"$ADB" shell am force-stop "$PKG"
START=$(date +%s)
"$ADB" shell am start -n "$PKG/.MainActivity" --ez autorun true >/dev/null
echo "Running on the device..."
until "$ADB" shell test -f "$FILES/out/DONE"; do
  sleep 3
  [ $(( $(date +%s) - START )) -lt 900 ] || { echo "No result after 15 minutes" >&2; break; }
done
"$ADB" shell rm -f "$FILES/sftp_test.json"

# --- fetch and compare ---------------------------------------------------------------------------------------
"$ADB" pull -q "$FILES/out" "$RESULTS/phone"
"$ADB" pull -q "$FILES/device_results.json" "$RESULTS/phone/" || true
"$ADB" logcat -d -s FotothikiTest python.stdout python.stderr > "$RESULTS/logcat.txt" || true
"$ADB" shell dumpsys meminfo "$PKG" > "$RESULTS/meminfo.txt" || true
echo "DONE: $(cat "$RESULTS/phone/DONE")"
[ -d "$SAMPLES/desktop-out" ] || "$ROOT/.venv/bin/python" "$HERE/compare.py" desktop "$SAMPLES" "$SAMPLES/desktop-out" >/dev/null
"$ROOT/.venv/bin/python" "$HERE/compare.py" compare "$SAMPLES/desktop-out" "$RESULTS/phone" | tee "$RESULTS/compare.json"
echo "Results in $RESULTS"
