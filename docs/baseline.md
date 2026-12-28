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

### How dependencies are read

Git dependencies are parsed out of each `Cargo.toml` **as TOML** (`tomllib`,
stdlib), not matched with a regex over lines. The difference is not
cosmetic: a single-line regex only sees `name = { git = "...", rev = "abc123" }`
in that exact shape, so a `[dependencies.name]` sub-table, a `branch =`/`tag =`
ref, an uppercase rev, or the same keys in another order were invisible to
both the pin check and the unlisted-dependency scan — the checker exited 0 on
a tree carrying an unlisted git dependency. Every table in the document is
walked (`[dependencies]`, `[dev-dependencies]`, `[build-dependencies]`,
`[patch.*]`, `[workspace.dependencies]`, target-specific tables), so an entry
under any of them is seen. An entry pinned by `branch` or `tag` is reported as
drift (`<manifest>:<name> ref`) rather than dismissed as "not a git dep": a
moving ref is not a revision a build can be reproduced from. That includes an
empty ref — `branch = ""` is an entry that says it pins a branch and names
none, and it used to read as `rev` through `entry["ref"] or "rev"`.

Entries are keyed by **table path** (`dependencies.fips`,
`dev-dependencies.fips`), not by the bare dependency name. A name is not unique
across a manifest, and keying by it let a later table overwrite an earlier one:
a `[dev-dependencies.fips]` appended after a drifted `[dependencies] fips`
replaced the entry the app actually builds, the name still read as listed, and
the checker exited 0 while the build compiled the other revision. A name that
appears in more than one table is drift (`<manifest>:<name> in more than one
table`) unless every occurrence is identical — the same crate as both a
dependency and a dev-dependency at the same url, rev and package is one
dependency, and reporting that would be a false failure.

The `package =` key is compared too (`<manifest>:<name> package`, defaulting to
the dependency name, which is what Cargo resolves when the key is absent). The
repository alone does not say which crate an entry builds: `fips-exit-pay =
{ git = ..., rev = <pinned>, package = "fips-exit-coins" }` has the right url
at the right rev, and the lock check only reaches pins that carry both `locks`
and `package`, so the rename is seen nowhere else.

A manifest that does not parse is itself drift (exit 1, `DRIFT Cargo.toml
unreadable`), never a pass: the dependencies it holds are unread.

### Every manifest, and the repository URL

Every `Cargo.toml` in the tree is enumerated (`**/Cargo.toml`, skipping
`target/`, `vendor/`, `third_party/`, `node_modules/` and `.git` — build
output and other people's crates, not claims this baseline makes). A manifest
the baseline does not name in any pin's `manifests` is drift (`<manifest>:unlisted
manifest`), and within a known manifest an unclaimed git dependency is drift.
Deriving the manifest list from the pins instead means a new workspace member —
the likeliest home for a fresh, unpinned git dependency — is never opened.

Each pin also records the repository **`url`** it comes from, and the check
compares it. The revision alone does not say which repository it is in: a pin
repointed to `github.com/attacker/fips` at the same commit satisfied the old
manifest and lock checks. The lock check is block-scoped the same way: it
locates the `[[package]]` block whose `name` is the pin's `package` and
compares that block's `source` against `git+<url>?rev=<short>#<full>`. A
whole-file substring test of `rev=<short>#<full>` is satisfied by any crate of
a shared repository (`fips-exit` resolves six), so it passed even when the
pin's own block was gone.

`ARG FIPS_REV=` is read at every match, not only the first: every stage
that sets it must carry the pin's full commit, because a later stage at
another revision builds a second fips nobody pinned. It covers **`ENV
FIPS_REV=` as well as `ARG`**: an ENV of the same name overrides an ARG at
build time, so it decides which fips the image compiles. The **instruction
keyword alone is case-insensitive** — Dockerfile instructions are, so `arg
FIPS_REV=` in a second stage was honoured by the build and invisible to the
check — while the **variable name is case-sensitive**: `arg fips_rev=` is a
different variable, and reading it as this pin failed a file that sets
`FIPS_REV` correctly. Line continuations are folded first, so a value split
across lines is read rather than seen as absent.

**Every value found is compared with the pin, except a self-referential
pass-through of the same variable** (`ENV FIPS_REV=$FIPS_REV`, or
`${FIPS_REV}`), which sets nothing new. Skipping every `$`-prefixed value
instead hid the *last* declaration of the variable — `ARG FIPS_REV=$OTHER`,
the default the image actually builds — so the earlier literal passed and a
Dockerfile whose `FIPS_REV` no longer defaults to the pin read as clean. **A
substituted value at another sha is drift** like a literal one, and a
Dockerfile that sets `FIPS_REV` nowhere is drift, never a pass.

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
| `fips` rev | `shim/Cargo.toml`, `smoke/Cargo.toml` | the two manifests disagree, or the entry is pinned to a branch/tag (an empty `branch = ""` counts) |
| pin URL | every manifest that names the pin | a pin points at another repository at the same revision |
| `fips` locked | `shim/Cargo.lock`, `smoke/Cargo.lock` | the pin's own `[[package]]` block is missing, or its `source` is not `git+<url>?rev=<short>#<full>` (a manifest was bumped and the lock was not: `cargo update -p fips-mesh`) |
| `FIPS_REV` | `exit-node/Dockerfile` | **any** stage's `ARG FIPS_REV=` **or `ENV FIPS_REV=`** is not the full commit the lock resolved (GitHub serves no fetch by short hash), or the file sets it nowhere. The instruction keyword is case-insensitive, the variable name is not; every value is compared except a self-referential pass-through of the same variable, so a substituted value is drift |
| `package` rename | every manifest that names the pin | a dependency is repointed at another crate of the same repository at the same revision |
| Duplicate name across tables | every manifest the tree contains | the same dependency name is declared in two tables with different url, rev, ref or package — the later table used to overwrite the earlier, hiding the entry the build resolves |
| `fips-exit-*`, `pubdom-*` revs | `shim/Cargo.toml` (+ lock for the ones that resolve there) | a pin moved on one crate of a shared revision |
| Unlisted manifest | every `Cargo.toml` in the tree | a manifest appears that no pin names — a new workspace member is never assumed clean |
| Unlisted git dependency | every manifest the tree contains | a `git = ...` crate appears that no pin claims — a new dependency would otherwise build unpinned code and read as "no drift" |
| Unparseable manifest | every `Cargo.toml` in the tree | a manifest will not parse, so its dependencies cannot be read |
| ABI list | `build-native.sh`, `android/app/build.gradle.kts`, `rust-toolchain.toml` | the three disagree, or an ABI was added to one only |
| Rust channel | `rust-toolchain.toml` | the toolchain moved |
| App identity | `android/app/build.gradle.kts` | `applicationId`, `namespace`, `versionCode`, `versionName`, or any SDK level moved |
| NDK | `android-env.sh` | the NDK the cross-builders name changed |

## Refreshing it

Change the value in the tree and in `baseline.json` **in the same commit**,
so the baseline never describes a tree that no other commit contains. A
release bump moves `versionCode` and `versionName`; a fips pin bump moves
the rev in both manifests, both lockfiles, and the Dockerfile, and then
`baseline.json`'s `pins.fips` — including its `url`, which is compared too.
A pin's `package` is the crate name the lock resolves, which is not always the
dependency name (`shim` renames `fips-mesh` to `fips`); a pin with `locks` and
no `package` cannot be located in a lockfile and is drift. The same key is
compared in the manifest, where an absent `package` means the dependency name:
bumping it is a change to *which crate* the build compiles, not to which
revision, so it belongs in the same commit as the entry that moved. Run the
checker after: a refresh that missed a place shows up as a drift against the
value you just wrote.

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
