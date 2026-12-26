#!/usr/bin/env bash
# Build the debug APK from the pinned tree.
#
# Toolchain paths come from the environment so the file needs no editing off
# one machine:
#   JAVA_HOME          JDK 17
#   ANDROID_SDK_ROOT   Android SDK (ANDROID_HOME is set from it for Gradle)
#   GRADLE_BIN         the gradle launcher (default: gradle on PATH)
#
#   tools/qemu/build-debug-apk.sh
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)

: "${JAVA_HOME:?set JAVA_HOME to a JDK 17}"
: "${ANDROID_SDK_ROOT:?set ANDROID_SDK_ROOT to the Android SDK}"
export ANDROID_HOME=$ANDROID_SDK_ROOT
GRADLE_BIN=${GRADLE_BIN:-gradle}
export PATH="$JAVA_HOME/bin:$PATH"

echo "java:   $(java -version 2>&1 | head -1)"
echo "gradle: $("$GRADLE_BIN" --version | grep -m1 Gradle)"

cd "$ROOT/android"
"$GRADLE_BIN" --no-daemon assembleDebug
ls -la app/build/outputs/apk/debug/
