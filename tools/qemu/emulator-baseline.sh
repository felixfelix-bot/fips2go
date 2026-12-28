#!/usr/bin/env bash
# Build the x86_64 debug APK, install it in a headless Android emulator and
# record install/launch evidence. This is a BASELINE, not a test suite: it
# proves the APK is buildable, installable and launchable, and nothing about
# what the app then does.
#
#   tools/qemu/emulator-baseline.sh up      # start the AVD, wait for boot
#   tools/qemu/emulator-baseline.sh run     # install, launch, capture evidence
#   tools/qemu/emulator-baseline.sh down    # stop the AVD
#   tools/qemu/emulator-baseline.sh all     # up, run, down
#
# What it does NOT claim: no packet forwarding, no payment, no peer
# authentication, no physical radio, no hotspot, no battery behaviour. An
# emulator has no Wi-Fi radio and no BLE; anything touching those needs the
# physical phone. See docs/android-qemu-baseline.md.
#
# This must run on a host with /dev/kvm and a working Android SDK. It checks
# for both and exits 3 rather than starting an unusably slow software-
# emulated guest, because a boot that never completes looks like a failure
# of the app.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SDK=${ANDROID_SDK_ROOT:-$HOME/android-sdk}
ADB=$SDK/platform-tools/adb
EMULATOR=$SDK/emulator/emulator
AVD=${QEMU_AVD:-fips-phone-exit-demo}
SERIAL=${QEMU_SERIAL:-emulator-5554}
APK=${QEMU_APK:-$ROOT/android/app/build/outputs/apk/debug/app-debug.apk}
EVIDENCE=${QEMU_EVIDENCE:-$ROOT/evidence/qemu-baseline}
PACKAGE=org.fips.android
ACTIVITY=$PACKAGE/.MainActivity
BOOT_TIMEOUT=${QEMU_BOOT_TIMEOUT:-900}

log() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { printf 'FAIL %s\n' "$*" >&2; exit 1; }
# A host that cannot run the guest at all is a distinct outcome from a run
# that started and failed, so it gets its own exit code (3) — the one the
# header above promises. A caller can then tell "wrong host" from "the app
# did not come up".
refuse() { printf 'REFUSE %s\n' "$*" >&2; exit 3; }

preflight() {
    [ -x "$EMULATOR" ] || refuse "no emulator at $EMULATOR (set ANDROID_SDK_ROOT)"
    [ -x "$ADB" ] || refuse "no adb at $ADB"
    if [ ! -e /dev/kvm ]; then
        refuse "no /dev/kvm on $(hostname): the Android x86_64 guest cannot run \
accelerated here. Run this on a KVM host (see docs/android-qemu-baseline.md). \
A software-emulated boot takes hours and is not evidence."
    fi
    [ -r /dev/kvm ] || refuse "/dev/kvm is not readable by $(id -un); add the user to the kvm group"
    log "host=$(hostname) kvm=$(stat -c '%A %U %G' /dev/kvm)"
}

avd_exists() {
    "$EMULATOR" -list-avds 2>/dev/null | grep -qx "$AVD"
}

device_state() {
    "$ADB" -s "$SERIAL" get-state 2>/dev/null || true
}

boot_completed() {
    [ "$("$ADB" -s "$SERIAL" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ]
}

up() {
    preflight
    avd_exists || die "no AVD named $AVD (create one on the android-34 google_apis x86_64 image)"
    if [ "$(device_state)" = "device" ] && boot_completed; then
        log "$SERIAL already up and booted"
        return 0
    fi
    log "starting $AVD (headless, KVM)"
    "$EMULATOR" -avd "$AVD" -no-window -no-audio -no-boot-anim \
        -no-snapshot -gpu swiftshader_indirect -port "${SERIAL##*-}" \
        >"$EVIDENCE/emulator.log" 2>&1 &
    echo $! >"$EVIDENCE/emulator.pid"
    "$ADB" start-server >/dev/null
    local waited=0
    until [ "$(device_state)" = "device" ]; do
        sleep 5; waited=$((waited + 5))
        [ "$waited" -lt "$BOOT_TIMEOUT" ] || die "no adb device after ${waited}s; see $EVIDENCE/emulator.log"
    done
    log "adb sees $SERIAL after ${waited}s; waiting for boot"
    until boot_completed; do
        sleep 5; waited=$((waited + 5))
        [ "$waited" -lt "$BOOT_TIMEOUT" ] || die "no boot_completed after ${waited}s"
    done
    log "boot completed after ${waited}s"
    "$ADB" -s "$SERIAL" shell getprop ro.build.version.release >"$EVIDENCE/android-release.txt"
    "$ADB" -s "$SERIAL" shell getprop ro.product.cpu.abi >"$EVIDENCE/abi.txt"
    log "guest: Android $("$ADB" -s "$SERIAL" shell getprop ro.build.version.release | tr -d '\r') \
$(cat "$EVIDENCE/abi.txt")"
}

run() {
    preflight
    [ "$(device_state)" = "device" ] || die "no device at $SERIAL; run '$0 up' first"
    [ -f "$APK" ] || die "no APK at $APK (run ./build-native.sh x86_64 && cd android && gradle assembleDebug)"

    mkdir -p "$EVIDENCE"
    local sha
    sha=$(sha256sum "$APK" | awk '{print $1}')
    log "APK $APK"
    log "APK sha256 $sha"
    echo "$sha  $(basename "$APK")" >"$EVIDENCE/apk.sha256"

    # The APK must carry the ABI of the guest, or the install is a silent
    # no-op for this host: check before, not after.
    #
    # `grep -q` cannot be used here: it exits at the first match and SIGPIPEs
    # unzip, and `pipefail` then fails the pipeline on a listing that was
    # perfectly good. Read the listing into a variable instead.
    local listing
    listing=$(unzip -l "$APK")
    case "$listing" in
        *"lib/x86_64/libfips_android.so"*) : ;;
        *) die "the APK carries no x86_64 libfips_android.so — build it with ./build-native.sh x86_64" ;;
    esac
    printf '%s\n' "$listing" \
        | awk '/lib\/(arm64-v8a|armeabi-v7a|x86_64)\/libfips_android\.so/ {print $NF}' \
        | sort >"$EVIDENCE/apk-abis.txt"
    log "APK ABIs: $(tr '\n' ' ' <"$EVIDENCE/apk-abis.txt")"

    log "installing"
    "$ADB" -s "$SERIAL" install -r -t "$APK" 2>&1 | tee "$EVIDENCE/install.log" | tail -1
    grep -q "Success" "$EVIDENCE/install.log" || die "install did not report Success"

    local installed
    installed=$("$ADB" -s "$SERIAL" shell dumpsys package "$PACKAGE" | grep -m1 versionName | tr -d '\r')
    log "installed: $installed"
    echo "$installed" >"$EVIDENCE/installed-version.txt"

    "$ADB" -s "$SERIAL" logcat -c
    log "launching $ACTIVITY"
    "$ADB" -s "$SERIAL" shell am start -W -n "$ACTIVITY" 2>&1 | tee "$EVIDENCE/launch.log"
    grep -q "Status: ok" "$EVIDENCE/launch.log" || die "am start did not report Status: ok"

    # The app must actually be on screen. `am start` reports Status: ok for
    # an activity that crashes straight back to the launcher, so check the
    # resumed activity — not `dumpsys window | grep -m1 mCurrentFocus`,
    # which on a multi-display emulator returns the launcher's window first
    # and reports a false failure for an app that is plainly running.
    local resumed=""
    for _ in $(seq 1 30); do
        resumed=$("$ADB" -s "$SERIAL" shell dumpsys activity activities 2>/dev/null \
            | grep -m1 -E 'topResumedActivity|ResumedActivity' | tr -d '\r' || true)
        case "$resumed" in *"$PACKAGE"*) break ;; esac
        sleep 1
    done
    printf '%s\n' "$resumed" | tee "$EVIDENCE/resumed-activity.txt"
    case "$resumed" in
        *"$PACKAGE"*) log "resumed activity is $PACKAGE" ;;
        *) die "the app never became the resumed activity (got: $resumed)" ;;
    esac
    # A pid is the plainest proof it is alive, and distinguishes "running but
    # backgrounded" from "crashed after launch".
    local pid
    pid=$("$ADB" -s "$SERIAL" shell pidof "$PACKAGE" 2>/dev/null | tr -d '\r' || true)
    [ -n "$pid" ] || die "the app has no process after launch"
    echo "$pid" >"$EVIDENCE/pid.txt"
    log "app pid $pid"

    "$ADB" -s "$SERIAL" exec-out screencap -p >"$EVIDENCE/launch.png"
    "$ADB" -s "$SERIAL" shell uiautomator dump /sdcard/window.xml >/dev/null 2>&1 || true
    "$ADB" -s "$SERIAL" pull /sdcard/window.xml "$EVIDENCE/window.xml" >/dev/null 2>&1 || true

    # A crash in the launch window is a failure even though focus looked
    # right: the app can be up and one screen away from a fatal.
    "$ADB" -s "$SERIAL" logcat -d -b crash >"$EVIDENCE/logcat-crash.txt" 2>/dev/null || true
    if grep -q "FATAL EXCEPTION" "$EVIDENCE/logcat-crash.txt" 2>/dev/null; then
        die "AndroidRuntime fatal exception in the launch window; see $EVIDENCE/logcat-crash.txt"
    fi
    log "no FATAL EXCEPTION in the crash buffer"

    "$ADB" -s "$SERIAL" shell dumpsys package "$PACKAGE" >"$EVIDENCE/dumpsys-package.txt" 2>/dev/null || true
    log "evidence in $EVIDENCE"
    log "BASELINE OK (emulator-only: install/launch; no radio, no forwarding)"
}

down() {
    if [ -f "$EVIDENCE/emulator.pid" ]; then
        kill "$(cat "$EVIDENCE/emulator.pid")" 2>/dev/null || true
        rm -f "$EVIDENCE/emulator.pid"
    fi
    "$ADB" -s "$SERIAL" emu kill 2>/dev/null || true
    log "stopped $SERIAL"
}

mkdir -p "$EVIDENCE"
case "${1:-all}" in
    up) up ;;
    run) run ;;
    down) down ;;
    all) up; run; down ;;
    *) die "usage: $0 {up|run|down|all}" ;;
esac
