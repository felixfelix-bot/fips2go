# The acceptance hook this repo does not have yet

Status: recorded 2026-12-26 on the v0.22.0 baseline. This is a gap note,
not a plan for this repo: the harness it describes belongs to
`felixfelix-bot/physical-router-test-automation` (PRTA), a different
repository with its own PR.

## What was asked for, and what is missing

A phone-exit acceptance lane has to do more than install an APK and look at
a screen. It has to stand up a router-side endpoint, drive a real client
request through the phone, and capture evidence **on the server side** that
the request arrived. The pieces for that exist in two places and do not yet
meet:

| Piece | Where it exists | State |
|---|---|---|
| QEMU Android VM; x86_64 AVD; APK build + install + launch | this repo's build (`build-native.sh`, `gradle assembleDebug`) and this PR's baseline | exists (see `docs/android-qemu-baseline.md`) |
| Router-side acceptance kit, labgrid, QEMU overlays, TollGate lab | PRTA, `Makefile` (`meshlink-lab-*`), `scripts/meshlink-lab.py` | exists for the virtual lab |
| An Android lane that drives the app's UI and asserts on what the app shows | PRTA branch `pr/phone-exit-apk-lane`: `lib/phone_exit_apk.py`, `tests/phone/test_phone_exit_apk.py`, `docs/phone-exit-apk-lane.md` | **not merged to fork `main`**; built for the demo package `org.fips.android.phoneexitdemo`, not for `org.fips.android` |
| A hook from the app under test to the harness: "a request was sent, here is its id" | **nowhere** | missing |

## The gap, stated exactly

`org.fips.android` (this repo, v0.22.0) has no test-facing surface. There
is no intent extra, no broadcast, no content provider, no debug-only
activity and no exported bound service that a harness can call to
say *drive this request now* or to read *what did you send, to where, and
did the server see it*. Everything the app does is behind the UI. That is
deliberate for a VPN app — an exported "make a request" surface is a
confused-deputy hazard and `SECURITY-REVIEW.md` is the context for why the
attack surface is kept small.

The consequence: a harness can only drive the app through
`uiautomator`/`adb shell input`, which is slow, geometry-dependent, and —
as the PRTA branch's own measurements record — unreliable on this emulator
image. The recorded failure is real and must be carried forward rather
than rediscovered: after a successful full run (6 passed in 174 s), a
repeat gave `3 passed, 3 errors in 49.91 s` because **`uiautomator dump`
returned `Killed`** on the setup for three tests. That is an adb/UI
reliability blocker on the Android 14 x86_64 guest, not a bug in the app.

## What a hook would have to be

If a request-count / server-visible evidence lane is wanted, the smallest
thing that would do it, and the constraints any design must respect:

- **Debug builds only**, gated on `BuildConfig.DEBUG` or an
  `am instrument`-only entry point — never present in a release APK. The
  release build already strips JNI symbols and signs with the release key;
  a test hook must not be reachable from a release install at all.
- **One direction of trust**: a bound service or an exported
  `Activity` in the `androidTest` variant that calls the same shim entry
  points the UI calls (`FipsNative.meshHttpGet`,
  `meshHttpRequest`, `findExits`, the sell start/stop intents), and writes
  a small JSON result to a path the harness can `adb pull`. It must not
  accept a destination the user did not configure (the app's own firewall
  and allow-list stay the gate).
- **The evidence stays on the server**: the harness starts a throwaway
  HTTP server on its own side, the request carries a nonce the harness
  generated, and the *server log* shows the nonce. The app never reports
  "I sent it"; only the arrival counts. This is what the PRTA lane's
  `PHONE_EXIT_ARTIFACT`/`PHONE_EXIT_UI` flags and its `request-count`
  idea were reaching for.
- **A fresh, installed qemu guest per run** (or an explicit `-wipe-data`),
  and a stated rule that an emulator-only claim is not radio evidence. The
  emulator has no BLE, no Wi-Fi radio, and no hotspot; anything touching
  those needs the physical phone.

None of that belongs in this repository's PR: it is an app API change with
a security review of its own. This note exists so the next lane
(`PRTA-1`, `LAB-1`) can point at the gap instead of assuming the app can
already be driven.

## What was verified for this baseline, and what was not

Verified: the x86_64 debug APK installs on the KVM-hosted Android 14
emulator and `MainActivity` becomes the resumed activity with a live pid,
with no `FATAL EXCEPTION` (see `docs/android-qemu-baseline.md` for the host,
the commands and the captured evidence). A "Pixel Launcher isn't responding"
dialog was present in that run, so this is **not** clean interactive-UI
evidence and the lane does not detect ANRs.

Not verified, and not claimed: any packet forwarding, any payment, any
peer authentication, any physical-radio or hotspot behaviour, any
battery/lifecycle behaviour, or the app's behaviour on a real phone. This
baseline is an install/launch baseline and nothing more.

## Pointers

- This repo: `docs/building.md` (build), `CLAUDE.md` (the invariants the
  build must keep), `docs/coverage-plan.md` (what tests exist)
- PRTA: `docs/phone-exit-apk-lane.md` and `lib/phone_exit_apk.py` on
  branch `pr/phone-exit-apk-lane`; `scripts/meshlink-lab.py` for the QEMU
  lab that already exists; `docs/android-phone-bringup.md` for the
  physical phone resource
- The demo PR on the fork: `felixfelix-bot/fips2go#1` — its base is old, but
  its distinct demo-exit change was not proven obsolete, so it is left open
  (see `REPORT.md`)
