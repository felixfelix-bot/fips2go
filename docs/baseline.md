# The pinned baseline, and the check that holds it

`tools/baseline/baseline.json` records what a reproducible build of a
release *is*: the upstream commit the fork was refreshed from, every pinned
git revision the build compiles, the toolchain, the ABI list, and the app
identity. `tools/baseline/check_baseline.py` reads the tree and fails on any
difference.

```bash
python3 -I tools/baseline/check_baseline.py            # 0 ok, 1 drift, 2 no baseline
python3 -I tools/baseline/check_baseline.py --json     # one JSON object, every drift
python3 -I -m unittest discover -s tools/baseline -v   # the checker's own tests
```

It reads files and nothing else — no build, no install, no network. That is
asserted by a test (`test_the_checker_reads_only`), so the check stays cheap
enough to run before every build and in CI beside the existing guards.

## Why it exists

`build.yml` already enforces the fips pin sync between the two manifests and
the two lockfiles, the exit node's `FIPS_REV`, the ABI list, and page
alignment. Those checks live in shell inside a workflow: they cannot be run
on a workstation without pushing, they cannot be pointed at another
checkout, and their failure output is a workflow log. This is the same
information as data, checked by a script with tests, so the rules can be
verified *before* a build and a drift report names every field at once
rather than the first one to fail.

It is deliberately not a replacement for `build.yml`: the workflow still
cross-compiles all three ABIs, which is the only real check on a pin bump.
This catches the class of mistake that costs a build cycle — a pin bumped in
`shim/` and not in `smoke/`, an ABI dropped from one of the three places
that list them, a version code that moved without the baseline being
refreshed.

## What it checks

| Field | Read from | Fails when |
|---|---|---|
| `fips` rev | `shim/Cargo.toml`, `smoke/Cargo.toml` | the two manifests disagree |
| `fips` locked | `shim/Cargo.lock`, `smoke/Cargo.lock` | a manifest was bumped and the lock was not (`cargo update -p fips-mesh`) |
| `FIPS_REV` | `exit-node/Dockerfile` | the exit is not the full commit the lock resolved (GitHub serves no fetch by short hash) |
| `fips-exit-*`, `pubdom-*` revs | `shim/Cargo.toml` (+ lock for the ones that resolve there) | a pin moved on one crate of a shared revision |
| Unlisted git dependency | every manifest a pin names | a `git = ...` crate appears that no pin claims — a new dependency would otherwise build unpinned code and read as "no drift" |
| ABI list | `build-native.sh`, `android/app/build.gradle.kts`, `rust-toolchain.toml` | the three disagree, or an ABI was added to one only |
| Rust channel | `rust-toolchain.toml` | the toolchain moved |
| App identity | `android/app/build.gradle.kts` | `applicationId`, `namespace`, `versionCode`, `versionName`, or any SDK level moved |
| NDK | `android-env.sh` | the NDK the cross-builders name changed |

## Refreshing it

Change the value in the tree and in `baseline.json` **in the same commit**,
so the baseline never describes a tree that no other commit contains. A
release bump moves `versionCode` and `versionName`; a fips pin bump moves
the rev in both manifests, both lockfiles, and the Dockerfile, and then
`baseline.json`'s `pins.fips`. Run the checker after: a refresh that missed
a place shows up as a drift against the value you just wrote.

The measured values carry the date and the machine they were measured on,
because the toolchain half of a baseline is a property of a machine as much
as of the tree.

## The v0.22.0 baseline

| | |
|---|---|
| Upstream | `fr34aky/fips2go` @ `04063a52eb55ea46c54a1687d0e79afd684597ca` (= tag `v0.22.0`, = `main`) |
| Fork | `felixfelix-bot/fips2go`, default branch `main` |
| Fork before the sync | `05fe475` (`v0.16.0-3-g05fe475`) — an ancestor of upstream `main`, so the refresh is a fast-forward with no fork-only commits to reconcile |
| `fips` | `eb6b539` (`eb6b53963a7584ea4341eef70c0c5fcef9ba7a71`) on `fr34aky/fips` branch `android-hooks-2026-12` |
| `fips-exit*` | `05bfd87` (`05bfd87cb8a4cde3a7071ef74ee72a025db3d2c9`) on `fr34aky/fips-exit` |
| `pubdom-*` | `8a64884` on `fr34aky/fips-pub-domains` |
| Toolchain | Rust `1.94.1`, NDK `r27c` (`27.2.12479018`), Gradle `8.7`, JDK `17`, SDK `platform-34` / `build-tools 34.0.0` |
| ABIs | `arm64-v8a`, `armeabi-v7a`, `x86_64` |
| App | `org.fips.android`, versionCode `48`, versionName `0.22.0`, minSdk `26`, target/compile `34` |

The `fips` pin is the whole reason the pin check exists: it is the one
revision that decides whether the phone and the exit speak the same mesh,
and it is written down in four places.
