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

## 2026-12-27 — five false-OK holes closed in the baseline checker

An independent cross-family review (glm-5.3, PR #2 comment 8111698503) found
five ways `tools/baseline/check_baseline.py` could exit 0 on a drifted tree.
All five re-derived and reproduced here before any fix; nine new tests
written first, run against the pre-fix checker (`8 failed, 14 passed`), saved
to `evidence/baseline/review-fixes-red.txt`.

1. **[BLOCKER] git deps read by regex.** `GIT_DEP` matched only a one-line
   inline table with a lowercase `rev`, so a `[dependencies.x]` sub-table, a
   `branch =`/`tag =` ref, an uppercase rev, or another key order was
   invisible to the pin check *and* the unlisted scan. Now parsed with
   `tomllib`, walking every table in the document. A branch/tag ref is
   reported as `<manifest>:<name> ref` drift, not as "not a git dep".
   `test_the_checker_reads_only`'s allowlist gains `tomllib` (stdlib).
2. **[HIGH] no repository URL in a pin.** Same rev, different repo passed
   both the manifest and lock checks. Every pin in `baseline.json` now
   carries the real `url` read out of the manifests (fr34aky/fips,
   fr34aky/fips-exit, fr34aky/fips-pub-domains) and it is compared.
3. **[MEDIUM] manifest list derived from the pins.** A git dep in any other
   `Cargo.toml` was never read. The tree's manifests are now enumerated
   (`**/Cargo.toml`, skipping `target/`, `vendor/`, `third_party/`,
   `node_modules/`, `.git`) and an unknown manifest is drift. An unparseable
   manifest is drift too (was an uncaught traceback).
4. **[MEDIUM] lock check was a whole-file substring.** Now `lock_source()`
   finds the `[[package]]` block whose `name` is the pin's `package` (new
   `package` key: `fips-mesh` for the renamed `fips` dep) and compares that
   block's `source` against `git+<url>?rev=<short>#<full>`.
5. **[LOW] only the first `ARG FIPS_REV=` was read.** Now `re.findall`; every
   stage's value must be the pin's full sha.

Green: `tools/baseline/` 22 passed, `tools/` 37 passed, `python3 -I
tools/baseline/check_baseline.py` exit 0. Line coverage of
`check_baseline.py` 97% (`tools/baseline/_coverage_driver.py`, since the
tests drive the checker as a subprocess and pytest-cov sees nothing).
Evidence: `evidence/baseline/review-fixes-{red,green}.txt`. Docs updated in
the same commit: `docs/baseline.md` (TOML parsing, per-pin URL, every
manifest known, block-scoped lock check), `docs/coverage-plan.md` (test
count 14 -> 22).

## Review round 2 (second cross-family review, PR #2)

A second independent review (glm-5.3, at PR #2) found four more false-OK holes;
each was re-derived against the live source by the manager before any fix. Six
tests written first (five drift cases plus one negative guard that must stay
exit 0), run against the pre-fix checker: `5 failed, 23 passed` — saved to
`evidence/baseline/review-round2-red.txt`.

1. **[BLOCKER] duplicate dependency name collapsed across tables.**
   `git_deps` keyed entries by the bare dependency name, so a later table
   overwrote an earlier one: `[dependencies] fips` at `deadbeef` plus a
   `[dev-dependencies.fips]` decoy at `eb6b539` read as pinned, and the
   unlisted scan read the same collapsed dict. Entries are now keyed by
   **table path** (`dependencies.fips`), and `duplicate_conflicts()` reports a
   name declared in more than one table as drift **unless every occurrence is
   identical** — two identical entries must stay exit 0, so the rule cannot
   invent a failure.
2. **[HIGH] Dockerfile check missed case and ENV.** `dockerfile_revs` matched
   only uppercase `ARG`. Now case-insensitive, covers `ENV FIPS_REV=` (which
   overrides an ARG at build time), folds line continuations, skips a
   pass-through `$FIPS_REV`, and an empty result is drift rather than a pass.
3. **[MEDIUM] `package =` not compared.** `git_deps` now records `package` and
   the pin loop compares `<manifest>:<name> package`, defaulting to the
   dependency name (what Cargo resolves when the key is absent), so a repoint
   to another crate of the same repo at the same rev is drift.
4. **[LOW] `(entry["ref"] or "rev")` hid an empty ref.** `branch = ""` read as
   the string `"rev"`. `git_deps` now records `branch`/`tag` when the key is
   present (not when truthy) and the loop compares `None` explicitly.

Green: `tools/baseline/` 28 passed, `tools/` 43 passed, `python3 -I
tools/baseline/check_baseline.py` exit 0. Coverage of `check_baseline.py` 97%
(181 stmts, 5 miss). Evidence: `evidence/baseline/review-round2-{red,green}.txt`.
Docs updated in the same commit: `docs/baseline.md`.

## Review round 3 (third cross-family review, PR #2)

A third independent review of `dockerfile_revs()` (glm-5.3) found two defects in
exactly that function; both were re-derived against the live source by the
manager before any fix. Three tests written first, run against the pre-fix
checker: `2 failed, 1 passed` — saved to
`evidence/baseline/review-round3-red.txt`.

1. **[BLOCKER, a regression from round 2] every `$` value was skipped.**
   `if value.startswith("$"): continue` swallowed every substitution,
   including a later `ARG FIPS_REV=$OTHER` — the *last* declaration of
   `FIPS_REV` and therefore the default the image builds. The earlier literal
   passed and the checker exited 0 on a Dockerfile whose `FIPS_REV` no longer
   defaults to the pin. Only a **self-referential pass-through** — a value that
   is exactly `$FIPS_REV` or `${FIPS_REV}`, nothing else — is now skipped;
   any other substitution is returned and compared to the pin like a literal.
   Test: pristine Dockerfile plus `ARG DRIFT=<sha>` and `ARG FIPS_REV=$DRIFT`
   must exit 1 with a DRIFT line (`$DRIFT` in `got`); before the fix it exited
   0. Companion: a lone `ENV FIPS_REV=$FIPS_REV` — and the `${FIPS_REV}`
   spelling — still exits 0 on the pristine tree.
2. **[LOW] `re.I` folded the variable name, not just the keyword.**
   `re.M | re.I` over the whole pattern made a lowercase `arg
   fips_rev=deadbeef` line contribute a value and force a false failure; a
   variable name is case-sensitive. Case-insensitivity is now scoped to the
   instruction keyword with an inline group, `(?i:ARG|ENV)`. Test: a
   lowercase `arg fips_rev=deadbeef` alongside the correct uppercase ARG is
   not drift (exited 1 before), while the existing lowercase `arg
   FIPS_REV=<other sha>` test still reports drift.

`duplicate_conflicts()` was not touched: the manager has accepted that rule
(identical duplicates exit 0, a disagreeing same-name cross-table pair is
drift). Exit-code semantics, the `DRIFT <field>: expected ... got ...` line
format, stdlib-only imports and `python3 -I` isolation are unchanged.

Green: `tools/baseline/` 31 passed, `tools/` 46 passed, `python3 -I
tools/baseline/check_baseline.py` exit 0 on the pristine tree. Coverage of
`check_baseline.py` 97% (182 stmts, 5 miss) via
`tools/baseline/_coverage_driver.py` run under
`python3 -m coverage run --include='tools/baseline/check_baseline.py'`.
Evidence: `evidence/baseline/review-round3-{red,green}.txt`. Docs updated in
the same commit: `docs/baseline.md`.
