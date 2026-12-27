# Test coverage: what exists, how it is measured, what is missing

Status: measured on the v0.22.0 baseline, 2026-12-26. This is a plan, not a
claim: the numbers below are what `cargo llvm-cov` reported on the host
suite, and the gaps are known-not-measured rather than covered.

## What the suite is

There is **no Kotlin test suite**. `CLAUDE.md` says so plainly: every Kotlin
path is verified by a human looking at a screen (a wiped emulator for
first-run and settings migration, a real device for anything touching
Wi-Fi, Doze, or the hotspot). The automated coverage of the app is
therefore:

| Layer | How it is tested | Count (v0.22.0) |
|---|---|---|
| Rust shim, default features (`sell`, `channels`) | `cd shim && cargo test --locked` | 378 tests: 355 pass, 1 fail, 22 ignored (x280, 2026-12-26) |
| Rust shim, `--no-default-features` | `cargo test --locked --no-default-features` | the pre-0.22 build shape still compiles and passes |
| Exit node Python | `python3 -I -m unittest discover -s exit-node -v` | 88 tests, 88 pass |
| Translations | `python3 -I android/check-translations.py` | 848 strings × every language, 0 errors |
| Pin/ABI invariants | `.github/workflows/build.yml` checks job | 5 shell guards |
| Baseline invariants | `tools/baseline/check_baseline.py` + its 22 tests | new in this PR |
| Kotlin UI | none automated in-repo | — |

The Rust tests are `#[cfg(test)]` modules inside `shim/src/*.rs`, 376 of
them across 34 files, plus the `exit-node` Python suite. They exercise the
engine lifecycle, DNS proxy, packet codecs, filter, config, wallet,
channels, selling, exit discovery, and the update path — everything except
the JNI surface itself and anything that needs a screen.

## The one host-suite failure (known, and not proven to be upstream's)

Run on x280 (Ubuntu 24.04, Rust 1.94.1) at tag `v0.22.0`, 2026-12-26:

1. `exit::tests::fips_carries_ipv4_in_ipv6_between_nodes` — the test
   generates a random peer that then cannot connect. This host has an
   Ansible-managed `/etc/fips/peers.deny` containing `ALL`, and pinned fips
   loads that default path, so the peer is rejected by the ACL
   (`Rejected peer by ACL ... denylist match`). That is **host-policy
   interference**, not a proven upstream code defect; the two are different
   claims and the stronger one was not established. Do not weaken the host
   ACL for a test. Adjudicate on a clean venue (CI's ubuntu-24.04 carries no
   such file) or behind a supported per-test ACL path.

The ICMP test (`sell::tests::a_buyers_pings_are_answered`) needs
`net.ipv4.ping_group_range` set the way CI sets it; with it set, the test
passes. A runner that does not set it sees a failure that is not a
regression.

Neither is a candidate for a "fix" in this PR: touching an upstream test to
make it green would hide a real difference. They are recorded so the next
person does not chase them.

## Measuring coverage

`cargo-llvm-cov` is installed (`~/.cargo/bin/cargo-llvm-cov`, llvm-tools
component present), so coverage is one command:

```bash
cd shim
cargo llvm-cov --locked --summary-only            # per-file table
cargo llvm-cov --locked --lcov --output-path coverage.lcov
cargo llvm-cov report --html                      # target/llvm-cov/html/index.html
```

Measured on v0.22.0 (default features, x280, 2026-12-26). The profiles came
from the run in which the exit ACL test failed, so read the totals as
indicative, not as a green-suite figure:

| Scope | Line coverage |
|---|---|
| `shim` (whole crate, default features) | **80.43%** lines, 81.52% regions, 77.69% functions — `evidence/host-tests/coverage-summary.txt` |
| `shim` without `sell`/`channels` | runs, is not what a release ships |
| `exit-node` (Python) | `coverage run -m unittest discover -s exit-node` — not yet wired |

Per-module spread is wide and is the number that matters: `filter.rs` 99.7%,
`packet.rs` 98.1%, `meshout.rs` 100% against `jni_api.rs` 0%, `names.rs`
8.3%, `engine.rs` 59.5%, `meshtcp.rs` 62.9%. A single crate total hides
that: line coverage is high where the code is pure (packet codecs, filter,
DNS names) and low in the sections that need a live node, a mint, or a
screen.

## What is not measured, and why

These are the honest gaps. Each is a place where a passing suite says
nothing:

- **Kotlin/UI.** No JVM tests, no instrumentation tests. Every activity,
  fragment, store, and service path is human-verified only. A regression in
  `ConfigStore`, `FipsVpnService.establishTunnel`, or the update prompt is
  invisible to `cargo test`.
- **The JNI boundary** (`jni_api.rs`, 886 lines). The Rust tests cover the
  functions it calls, not the 33 `Java_org_fips_android_FipsNative_*`
  exports or the JSON marshalling between them.
- **Live-network behaviour** in the default suite: relays, STUN, mDNS on a
  real interface, a real mint, a real exit. Some tests stand up loopback
  servers (the engine test's websocket relay, the meshudp echo peer), which
  is the right shape but is not the same as the pinned fips peer.
- **The Android emulator and the physical phone.** The QEMU lane in this
  PR is an install/launch baseline; it is not a test suite and does not
  cover behaviour.
- **`exit-node` Python coverage** is not measured at all yet.

## The plan

Ordered by what would catch the most expensive mistakes first.

1. **Wire a coverage run into CI, as a report not a gate.**
   `cargo llvm-cov --locked --summary-only` in the `checks` job, uploaded
   as an artifact. Do not fail the build on a percentage: at this size a
   single number would either be gamed or would block unrelated work. Read
   it per file.

2. **Set the repo's threshold from the measurement, not from a target.**
   Run the report once on `v0.22.0`, take the crate total and the
   per-module floor, and write both into this doc with the date. A later PR
   that drops a module below its recorded floor is the signal. The
   acceptance gate for any new module is **≥80% line coverage on that
   module alone** — measured with `cargo llvm-cov --locked --summary-only
   -- shim::<module>` — because a new module can hide inside a big crate
   total.

3. **Kotlin: add JVM unit tests for the pure layer first.** `ConfigStore`,
   `HostsStore`, `SellStore`, `Ui.sentences`, `ConfigStore.normalizeRelay`
   and `applyDefaults`/`RETIRED_KEYS` are pure state and string logic with
   no Android runtime dependency; they are the highest-value first target
   and can run on the host JVM with the existing Gradle build. Instrumented
   tests come later and need a device or an emulator with a stable UI
   driver (see the uiautomator reliability note in the PRTA lane).

4. **Cover the JNI surface with one smoke call per export**, driven from an
   instrumentation test or from the emulator lane's adb shell. The existing
   Rust tests already cover the callees; this only needs the marshalling.

5. **`exit-node` coverage**: `coverage run -m unittest discover -s
   exit-node`, reported alongside the Rust number. It is 88 tests over
   `exitctl.py` / `advert.py` and is the cheapest remaining win.

6. **The emulator lane in PRTA** (separate card, `PRTA-1`): the QEMU
   baseline here tells you the APK installs and launches; the reusable lane
   there should drive a real request and capture server-side evidence, and
   must keep saying plainly which claims are emulator-only and which need
   the physical radio.

## What this PR adds, and what it does not

Added: `tools/baseline/check_baseline.py` and its 22 tests (TDD: the tests
failed before `baseline.json` existed), `docs/baseline.md`, this plan, and
the measured numbers from the v0.22.0 host suite. The Baseline check is
the only new automated check in this PR; it does not touch the Rust code,
the Kotlin code, wallet/payment semantics, or any test in the upstream
suite.
