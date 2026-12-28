# F2G-1 — fork sync to v0.22.0 and a reproducible Android/QEMU baseline

Status: **incomplete; not merge-ready.** Recovery on 2026-12-26 found several
claims in an earlier draft of this report unsupported by the evidence on disk.
The corrections are marked **[corrected]** below. No PR has been published.

## What this branch does

Refreshes `felixfelix-bot/fips2go` onto upstream `fr34aky/fips2go` **v0.22.0**
and adds the machinery that makes "this tree builds and the app starts" a
check a machine runs rather than a claim a person makes.

1. **Sync.** The fork's `main` (`05fe475`) is an **ancestor** of upstream
   v0.22.0 `04063a52eb55ea46c54a1687d0e79afd684597ca` (verified with
   `git merge-base --is-ancestor`), so the sync is a fast-forward, not a
   rebase. **[corrected]** An earlier draft said PR #1 "is superseded by this
   PR". That is not established: PR #1 (`pr/phone-exit-demo`) carries a
   distinct demo-exit change whose obsolescence was never verified, so it is
   left open.

2. **`tools/baseline/`** — a drift check against a pinned baseline. Every
   `fips`, `fips-exit*` and `pubdom-*` git revision **and repository URL**,
   the toolchain versions the build needs, and the ABI list are recorded in
   `baseline.json`; `check_baseline.py` re-reads the tree and fails on any
   difference. Git dependencies are parsed as TOML, every `Cargo.toml` in the
   tree is checked, and the lock check is scoped to the pin's own package
   block (`docs/baseline.md`, *How dependencies are read*).

3. **`tools/qemu/`** — `emulator-baseline.sh` builds nothing, but installs
   the x86_64 debug APK in a headless Android emulator and records that it
   installed and launched. It refuses to run without `/dev/kvm`, and refuses
   an APK with no library for the guest's ABI. Its helper scripts
   (`build-debug-apk.sh`, `record-test-evidence.sh`) take the toolchain from
   the environment instead of baking in one machine's paths, and no longer
   mask the one host setting they touch. The lane's 15 tests include
   portability assertions that were written RED against the earlier helpers
   (baked-in paths, a masked `sysctl` failure).

4. **CI** — `build.yml`'s `checks` job now runs the baseline drift check, the
   baseline unit tests, and the QEMU lane unit tests, so the new invariants
   are enforced on every push and PR rather than by hand.

5. **Docs** — `docs/baseline.md`, `docs/android-qemu-baseline.md`,
   `docs/coverage-plan.md`, `docs/prta-test-hook-gap.md`.

No wallet or payment semantics are touched.

## Verification

| check | command | result |
|---|---|---|
| baseline drift | `python3 -I tools/baseline/check_baseline.py` | OK (0 differences) |
| baseline unit tests | `python3 -I -m unittest discover -s tools/baseline` | 28 passed |
| all tooling tests | `python3 -m pytest tools/ -q` | 37 passed |
| QEMU lane unit tests | `python3 -I -m unittest discover -s tools/qemu` | 15 passed |
| Rust host suite | `(cd shim && cargo test --locked)` | **355 passed, 1 failed** |
| coverage report | `cargo llvm-cov report --summary-only` | 80.43% lines (see caveat) |
| native build | `./build-native.sh x86_64 arm64-v8a` | prior run: OK, 0x4000 both |
| debug APK | `gradle assembleDebug` | prior run: OK, both ABIs packaged |
| emulator install/launch | `tools/qemu/emulator-baseline.sh run` | prior run: install+launch ok; **not clean UI** |

The QEMU tests are mostly source-string assertions, not executed device
behavior; the happy path needs a KVM host and a booted AVD. The native/APK
rows are prior-run evidence and were **not** rebuilt in the recovery run.

### QEMU evidence — host and how it was reached

The emulator ran on **`t440`** (reached by SSH alias from `x280`), **not** on
`x280`, which has **no `/dev/kvm`**. `t440` has `/dev/kvm`; its Android SDK
was staged from `x280` over the LAN by `rsync` and the AVD copied across. The
procedure is in `docs/android-qemu-baseline.md`.

Evidence in `evidence/qemu-baseline/`:

```
apk.sha256            aa33f9cd517bf7a89d00a74e15232a3d047af04f14ff5666ecc653b3dc000be3
apk-abis.txt          lib/arm64-v8a/libfips_android.so, lib/x86_64/libfips_android.so
installed-version.txt versionName=0.22.0
launch.log            am start -W: Status: ok, LaunchState: COLD, TotalTime: 4476
resumed-activity.txt  topResumedActivity=ActivityRecord{… org.fips.android/.MainActivity t8}
pid.txt               5154
logcat-crash.txt      empty (no FATAL EXCEPTION in the launch window)
launch.png            FIPS Overview "Disconnected" — BEHIND a system dialog
window.xml            the dialog, "Pixel Launcher isn't responding"
```

**[corrected]** An earlier draft described `launch.png` as cleanly showing the
Overview screen. It does not: a **"Pixel Launcher isn't responding"** dialog is
in front, confirmed in both the screenshot and `window.xml`. Install Success,
a resumed activity and an empty crash buffer do **not** detect an ANR dialog,
so the lane currently misses this failure. The "BASELINE OK" claim is reduced
to: the APK installed and `MainActivity` became the resumed activity with a
live pid; the UI was **not** cleanly usable.

This is emulator-only evidence. An emulator has no Wi-Fi radio, no BLE, no
modem and no hotspot, so it says nothing about physical-radio behaviour,
packet forwarding, peer authentication, payment, or the FIPS Hotspot.

### The one failing host test

`cargo test --locked` is **355 passed, 1 failed, 22 ignored**. The failure is
`exit::tests::fips_carries_ipv4_in_ipv6_between_nodes`: it generates a random
peer that then cannot connect.

**[corrected]** An earlier draft asserted this "fails identically at a clean
upstream v0.22.0 checkout" and is "pre-existing". The observed cause is host
policy: this host has an Ansible-managed `/etc/fips/peers.deny` containing
`ALL`, and pinned fips loads that default path, so the generated peer is
rejected by the ACL. That establishes **host-policy interference**, not an
upstream code defect — those are different claims, and the stronger one was
not proven. The host ACL must not be weakened to make the test pass;
adjudication belongs on a clean venue (CI's ubuntu-24.04 has no such file),
or behind a supported per-test ACL path. Full output:
`evidence/host-tests/retry-host-tests.txt`.

### Five false-OK holes in the checker, closed

An independent cross-family review (glm-5.3, PR #2 comment 8111698503) found
five ways the checker exited 0 on a drifted tree. Each was reproduced, given a
test that fails against the pre-fix checker, then fixed:

| # | Hole | Now |
|---|---|---|
| 1 | git deps matched by a one-line regex, so a `[dependencies.x]` table, a `branch`/`tag` ref, an uppercase rev or another key order was invisible to both the pin check and the unlisted scan | parsed with `tomllib`, every table walked; a branch/tag ref is `<manifest>:<name> ref` drift |
| 2 | pins carried no repository URL, so a repoint at the same rev passed | `url` per pin in `baseline.json`, compared |
| 3 | the unlisted scan only read the manifests the pins named | every `Cargo.toml` in the tree; an unknown manifest, and an unparseable one, are drift |
| 4 | the lock check was a whole-file substring of `rev=<short>#<full>` | the pin's own `[[package]]` block's `source` is compared |
| 5 | only the first `ARG FIPS_REV=` in the Dockerfile was read | `re.findall`; every stage must carry the full sha |

RED and green output: `evidence/baseline/review-fixes-{red,green}.txt`
(8 failed / 14 passed before, 22 passed after). Line coverage of
`check_baseline.py` is **97%**, measured by `tools/baseline/_coverage_driver.py`
— the checker's tests drive it as a subprocess, so pytest-cov sees no data.
Docs updated in the same commit.

### Four more false-OK holes, closed (review round 2)

A second cross-family review (glm-5.3, published at PR #2) found four more.
Each was re-derived against the live source before any fix; six tests were
written first, and five of them fail on the pre-fix checker.

| # | Hole | Now |
|---|---|---|
| 6 | `git_deps` keyed entries by the bare dependency name, so a `[dev-dependencies.fips]` decoy overwrote a drifted `[dependencies] fips` — and the unlisted scan read the same collapsed dict | entries keyed by **table path**; `duplicate_conflicts()` reports a name in more than one table unless every occurrence is identical |
| 7 | `dockerfile_revs` matched only uppercase `ARG FIPS_REV=`, so a lowercase second stage and an `ENV FIPS_REV=` that overrides the ARG were invisible | case-insensitive, covers `ENV` as well as `ARG`, folds continuations, skips a `$FIPS_REV` pass-through; an empty result is drift, not a pass |
| 8 | `package =` was never compared: a repoint to another crate of the same repo at the same rev passed, and the lock lookup only covers pins carrying both `locks` and `package` (two of nine) | `package` recorded in each entry and compared, defaulting to the dependency name |
| 9 | `(entry["ref"] or "rev")` mapped `branch = ""` to the string `"rev"`, so an empty ref read as a rev pin | `branch`/`tag` recorded when the key is present; `None` compared explicitly |

RED `5 failed, 23 passed` (the sixth new test is a negative guard: two
identical entries must stay exit 0); green `tools/baseline/` 28 passed,
`tools/` 43 passed, coverage 97% (181 statements, 5 missed).
`evidence/baseline/review-round2-{red,green}.txt`. Docs updated in the same
commit.

### Two Dockerfile-reader defects, closed (review round 3)

A third cross-family review (glm-5.3) found two defects in `dockerfile_revs()`;
the manager re-derived both against the live source. One was a regression
round 2 introduced.

| # | Hole | Now |
|---|---|---|
| 10 | the round-2 fix skipped **every** `$`-prefixed value, so a later `ARG FIPS_REV=$OTHER` — the last declaration, the default the image builds — was dropped and the earlier literal passed: exit 0 with `FIPS_REV` no longer defaulting to the pin | only a **self-referential pass-through** (`$FIPS_REV`, `${FIPS_REV}` exactly) is skipped; any other substitution is compared to the pin and mismatches |
| 11 | `re.M \| re.I` case-folded the whole pattern, so a lowercase `arg fips_rev=deadbeef` was read as this pin and forced a false failure | case-insensitivity scoped to the instruction keyword (`(?i:ARG\|ENV)`); the variable name is case-sensitive |

RED `2 failed, 1 passed` (the third test is a negative guard: a lone
pass-through must stay exit 0); green `tools/baseline/` 31 passed, `tools/`
46 passed, coverage 97% (182 statements, 5 missed).
`evidence/baseline/review-round3-{red,green}.txt`. `duplicate_conflicts()` was
not changed. Docs updated in the same commit.

## Coverage

**[corrected]** An earlier draft said the suite "does not instrument at 80%".
A recovered `cargo llvm-cov report --summary-only` run measured **80.43% line
coverage, 81.52% regions, 77.69% functions** (report in
`evidence/host-tests/coverage-summary.txt`). Two caveats: the profiles come
from the *failing* test run, not a fresh green one, and per-module coverage
varies widely (`jni_api.rs` 0%, `names.rs` 8.3%, `engine.rs` 59.5% against
`filter.rs` 99.7%). `docs/coverage-plan.md` records the per-module picture and
a plan; it is a plan, not a claim, and cannot waive the task's acceptance gate.

## Known tooling gaps (do not treat as portable automation yet)

- The QEMU lane does not detect an ANR dialog, does not guard a reinstall while
  the VPN is connected, and does not verify evidence freshness or own/clean up
  emulator processes. (The helper scripts' baked-in paths and masked `sysctl`
  failure were fixed in this PR; the portability tests fail against the old
  revisions, which is the RED evidence.)

## Follow-ups (not in this PR)

- Green, isolated host suite, then a fresh coverage measurement.
- QEMU lane: ANR detection, behavioral tests, connected-VPN reinstall guard.
- `docs/prta-test-hook-gap.md` records the acceptance hook this repo lacks; the
  harness belongs to `felixfelix-bot/physical-router-test-automation`
  (`lib/phone_exit_apk.py` on `pr/phone-exit-apk-lane`, including a real
  uiautomator "Killed" reliability blocker to carry forward).
- Upstreamable cleanups are documented locally and **not** submitted to
  `fr34aky/fips2go` (per operator direction).
