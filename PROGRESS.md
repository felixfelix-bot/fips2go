# F2G-1 progress log

Status: incomplete. Recovery run 2026-12-26 corrected several unsupported
claims from an earlier draft (marked **[corrected]** in REPORT.md).

## Done (verified)

- **Recon.** Upstream `fr34aky/fips2go` v0.22.0
  `04063a52eb55ea46c54a1687d0e79afd684597ca`; fork `felixfelix-bot/fips2go`
  main `05fe47549dedf9480edfbc4871db00d0d2e92529` is an **ancestor** →
  fast-forward sync, no rebase.
- **Worktree.** `/home/c08r4d0r/worktrees/t_40354552`, branch
  `pr/sync-v0.22.0-baseline`, based on tag `v0.22.0`. `~/repos/fips2go-src`
  untouched. No PR published.
- **Toolchain (prior run).** NDK r27c, Gradle 8.7, JDK 17.
  `FIPS_LIBCLANG_PATH=/usr/lib/llvm-18/lib`.
- **Native build + debug APK (prior run).** x86_64 + arm64-v8a, 0x4000
  alignment; APK 98 MB, sha256 `aa33f9cd…`. Not rebuilt in recovery.
- **`tools/baseline/`** — drift check + 9 tests (RED first: all 9 failed
  before `baseline.json` existed). `check_baseline.py` passes now.
- **`tools/qemu/`** — emulator lane + 11 tests. Most tests are source-string
  assertions; the happy path needs a KVM host.
- **Docs** — `docs/baseline.md`, `docs/android-qemu-baseline.md`,
  `docs/coverage-plan.md`, `docs/prta-test-hook-gap.md`.
- **Helper portability (recovery).** `build-debug-apk.sh` and
  `record-test-evidence.sh` no longer bake in one machine's paths or mask the
  `sysctl` failure; 4 new assertions in `tools/qemu/test_emulator_baseline.py`
  (15 tests total) were written RED against the pre-fix revisions.
- **CI wiring (recovery).** `build.yml`'s `checks` job runs the baseline
  drift check + tests and the QEMU lane tests.
- **Hygiene.** Removed a tracked `.pyc`; added `__pycache__/` and `*.pyc`
  to `.gitignore`.

## Recovery findings

- Quota gate: exit 0 (ALLOW).
- Re-ran the full Rust host suite: **355 passed, 1 failed, 22 ignored**
  (`evidence/host-tests/retry-host-tests.txt`).
- **[corrected]** The failing test
  `exit::tests::fips_carries_ipv4_in_ipv6_between_nodes` is blocked by this
  host's Ansible-managed `/etc/fips/peers.deny` (`ALL`), which pinned fips
  loads by default. Host-policy interference, **not** a proven upstream
  defect. Did not modify `/etc/fips`. Adjudicate on a clean venue.
- **[corrected]** Recovered `cargo llvm-cov report --summary-only`: **80.43%
  lines** — but from the *failing* test run, not a fresh green one.
- **[corrected]** The saved screenshot and `window.xml` show a **"Pixel
  Launcher isn't responding"** dialog over FIPS Overview. The earlier
  "clean baseline" claim is withdrawn; the lane does not detect ANRs.
- Read-only adb over SSH to `t440` initially showed `emulator-5554`, then
  reported it absent. No reinstall, force-stop, or host change performed.
- PR #1 (`pr/phone-exit-demo`) left open: its distinct demo-exit change was
  not proven obsolete.

## Not done

- Green isolated host suite and a fresh coverage run.
- Behavioral/ANR-detecting QEMU lane.
- Fork-only PR; exact-head CI; independent cross-family review and merge.
- Physical-venue evidence (belongs to the existing task graph).
- No wallet/payment changes. No acceptance gate waived.

## 2026-12-27 03:0x — cold-review finding closed: unlisted git dependency

checker walked only the pins, so a NEW `git = ...` crate in a manifest read as "no drift";
reproduced with `unpinned_extra` in shim/Cargo.toml (exit 0), test observed RED, now exit 1.
28 tooling tests pass; docs/baseline.md row added; coverage-plan test count corrected 9 -> 14.
