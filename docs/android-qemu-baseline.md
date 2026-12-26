# The Android QEMU baseline: what it proves, and what it does not

`tools/qemu/emulator-baseline.sh` builds nothing by itself — it takes the
x86_64 debug APK, installs it in a headless Android emulator and records
that it installed and launched. It exists so that "the APK builds and
starts" is a check a machine runs, not a claim a person makes.

## Where it can run, and why

The Android x86_64 guest is virtualised: it needs `/dev/kvm`. On a host
without KVM (VT disabled in firmware, or a cloud VM that does not expose
nested virtualisation) the emulator falls back to QEMU's TCG, which
software-emulates x86 on x86 — the guest takes hours to boot and every
timing-dependent result is meaningless. The script therefore **refuses** to
run without `/dev/kvm` rather than produce a result nobody should trust.

Measured 2026-12-26:

| host | `/dev/kvm` | role |
|---|---|---|
| `x280` (the fleet's main host) | **no** — no `vmx`/`svm` in `/proc/cpuinfo`, `modprobe kvm_intel` yields nothing | development, native builds, host tests |
| `t440` | **yes** — `/dev/kvm` present, `emulator -accel-check` reports "KVM (version 12) is installed and usable", the user is in the `kvm` group | the QEMU/emulator lane |

`ai-legion` (named in `physical-router-test-automation`'s
`lib/clients/cuttlefish.py` and `docs/android-phone-bringup.md`) does not
resolve from `x280`; `dq05`, `x240` and `cobrador` are network-unreachable
from here. They are treated as unavailable.

## Running it on t440

t440 has no outbound internet, so its Android SDK is staged from x280 over
the LAN (rsync, ~4.5 MB/s):

```sh
# once, from x280
rsync -a ~/android-sdk/emulator/               t440:~/android-sdk/emulator/
rsync -a ~/android-sdk/platform-tools/         t440:~/android-sdk/platform-tools/
rsync -a ~/android-sdk/system-images/android-34/google_apis/x86_64/ \
         t440:~/android-sdk/system-images/android-34/google_apis/x86_64/
rsync -a ~/.android/avd/fips-phone-exit-demo.avd/ \
         t440:~/.android/avd/fips-phone-exit-demo.avd/
# the .ini names an absolute path, so write t440's copy explicitly
scp ~/.android/avd/fips-phone-exit-demo.ini t440:~/.android/avd/
```

Then, on t440:

```sh
export ANDROID_SDK_ROOT=$HOME/android-sdk ANDROID_HOME=$HOME/android-sdk
$ANDROID_SDK_ROOT/emulator/emulator -avd fips-phone-exit-demo \
    -no-window -no-audio -no-boot-anim -no-snapshot \
    -gpu swiftshader_indirect -port 5554 &
$ANDROID_SDK_ROOT/platform-tools/adb wait-for-device
until [ "$(adb shell getprop sys.boot_completed | tr -d '\r')" = 1 ]; do sleep 5; done
```

`avdmanager` needs a JDK, which t440 does not have; the AVD is therefore
created on x280 (or copied) and only *run* on t440. The emulator binary
itself needs no Java.

## What a green run means

Exactly this, and no more:

- the debug APK builds from the pinned tree;
- it carries `lib/x86_64/libfips_android.so` (checked before install — an
  APK with no library for the guest's ABI installs "successfully" and then
  cannot load the shim);
- the package installs (`adb install` reports `Success`);
- `MainActivity` becomes the **resumed activity** with a live pid (`am start`
  reports `Status: ok` for an activity that then crashes back to the launcher,
  so the resumed activity and `pidof` are checked separately);
- the crash buffer holds no `FATAL EXCEPTION` in the launch window.

**Known gap:** the lane does **not** detect an ANR dialog. A run on 2026-12-26
recorded install Success, a resumed `MainActivity` and an empty crash buffer
while the screenshot and `window.xml` showed a "Pixel Launcher isn't
responding" dialog in front of the app. Treat a green run as "installed and
started", never as "usable UI".

Evidence lands in `evidence/qemu-baseline/`: `apk.sha256`, `apk-abis.txt`,
`installed-version.txt`, `launch.log`, `resumed-activity.txt`, `pid.txt`,
`launch.png`, `window.xml`, `logcat-crash.txt`, `emulator.log`.

## What a green run does NOT mean

An emulator has **no Wi-Fi radio, no BLE radio, no cellular modem and no
hotspot**. So it cannot exercise, and must never be cited as evidence for:

- anything involving the physical radio: Wi-Fi/Doze interaction, the FIPS
  Hotspot, real mesh peers, link MTU on a real path;
- packet forwarding: the clearnet forwarder, the DNS proxy, split tunnel
  against a real network;
- peer authentication, payment, or an exit node;
- battery or wakeup behaviour.

Those need the physical phone (a Pixel 9 Pro for Wi-Fi/Doze/hotspot, per
`CLAUDE.md`), and an emulator-only result must never be presented as
physical-radio evidence. This is the same distinction
`physical-router-test-automation` draws between a virtual and a real
device; see `docs/prta-test-hook-gap.md` for how the two rails relate.
