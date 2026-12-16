#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
lib="${FOTOTHIKI_GRADLE_DIR:-$HOME/Android/gradle-dist}/gradle-9.9.4/lib"
mkdir -p build
java -cp "$lib/*" org.jetbrains.kotlin.cli.jvm.K2JVMCompiler -no-reflect -no-stdlib \
    -cp "$lib/kotlin-stdlib-2.4.21.jar" -d build/bridge-check.jar \
    android/app/src/main/java/org/fotothiki/SyncBridge.kt check_bridge.kt
java -cp "build/bridge-check.jar:$lib/*" org.fotothiki.Check_bridgeKt
