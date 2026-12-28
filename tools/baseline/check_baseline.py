#!/usr/bin/env python3
"""Check the fips2go tree against the pinned baseline in baseline.json.

    python3 -I tools/baseline/check_baseline.py [--root DIR] [--json]

The baseline records what a reproducible build of this release is: the
upstream commit the fork was refreshed from, every pinned git revision the
build compiles, the toolchain versions, the ABI list, and the app identity.
This script reads the tree and fails on any drift, so a pin that was bumped
in one manifest and not another, or an ABI dropped from one of the three
places that list them, is caught before a build rather than after one.

Exit codes: 0 the tree matches the baseline; 1 drift (each difference is
printed as a ``DRIFT <field>: expected ... got ...`` line); 2 the baseline
itself is missing or unreadable.

It reads only; it never builds, installs, or contacts the network.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

BASELINE_NAME = "baseline.json"

# The three places that must agree on the ABI list (CLAUDE.md, *Constraints*).
ABI_SOURCES = {
    "build-native.sh": re.compile(r"^\s+[a-z0-9_]+-linux-android(?:eabi)?:(?P<abi>[a-z0-9_-]+)\s*$", re.M),
    "android/app/build.gradle.kts": re.compile(
        r"abiFilters \+= listOf\((?P<abis>[^)]+)\)"),
    "rust-toolchain.toml": re.compile(r'"(?P<target>[a-z0-9_]+-linux-android(?:eabi)?)"'),
}

TARGET_TO_ABI = {
    "aarch64-linux-android": "arm64-v8a",
    "armv7-linux-androideabi": "armeabi-v7a",
    "x86_64-linux-android": "x86_64",
}

# A tree this checker does not descend into. `target/` is build output.
# `vendor/`, `third_party/` and `node_modules/` are not part of this tree's
# Cargo build (nothing in the workspace points at them); a Cargo.toml there
# belongs to someone else's crates and is not a claim this baseline makes.
SKIP_DIRS = {"target", "vendor", "third_party", "node_modules", ".git"}


class UnreadableManifest(Exception):
    """A Cargo.toml the checker cannot parse: drift, not a pass."""


class Drift(Exception):
    """One field of the tree differs from the baseline."""

    def __init__(self, field: str, expected, got):
        super().__init__(f"{field}: expected {expected!r}, got {got!r}")
        self.field = field
        self.expected = expected
        self.got = got

    def line(self) -> str:
        return f"DRIFT {self.field}: expected {self.expected!r} got {self.got!r}"


def read(root: Path, rel: str) -> str:
    return (root / rel).read_text(encoding="utf-8")


def git_deps(root: Path, rel: str) -> dict[str, dict]:
    """Every git dependency in a Cargo.toml, keyed by its TABLE PATH.

    Parsed as TOML, so a `[dependencies.x]` sub-table, key order, an
    uppercase rev, and a `branch =`/`tag =` ref are all seen. Each entry is
    ``{"name", "table", "url", "rev", "ref", "package"}``; ``rev`` is None
    when the entry pins a branch or a tag instead of a commit.

    Keyed by table path (``dependencies.fips``, ``dev-dependencies.fips``),
    not by the bare dependency name: Cargo resolves one name per table, so
    the same name can legitimately appear under `[dependencies]` and
    `[dev-dependencies]` pointing at different revisions. Keying by name let
    a later table overwrite an earlier one, and the overwritten entry — the
    one the app actually builds — then read as pinned (see
    `duplicate_conflicts`).

    Every table in the document is walked, not the three that normally hold
    dependencies: a `git =` entry under `[patch.*]`, `[workspace.dependencies]`
    or a target-specific table names a repository the build can fetch just as
    well, and a table this reader skipped would be a dependency nobody checks.
    """
    try:
        manifest = tomllib.loads(read(root, rel))
    except tomllib.TOMLDecodeError as exc:
        raise UnreadableManifest(f"{rel}: {exc}") from exc
    found: dict[str, dict] = {}

    def walk(node: dict, path: tuple[str, ...]) -> None:
        for key, value in node.items():
            if not isinstance(value, dict):
                continue
            table = path + (key,)
            if isinstance(value.get("git"), str):
                # `branch`/`tag` are recorded when the KEY is present, not
                # when it is truthy: `branch = ""` is an entry that says it
                # pins a branch and names none, which is not a rev pin.
                if "branch" in value:
                    ref = value["branch"]
                elif "tag" in value:
                    ref = value["tag"]
                else:
                    ref = None
                found[".".join(table)] = {
                    "name": key,
                    "table": ".".join(table),
                    "url": value["git"],
                    "rev": value.get("rev"),
                    "ref": ref,
                    "package": value.get("package"),
                }
            else:
                walk(value, table)

    walk(manifest, ())
    return found


def duplicate_conflicts(deps: dict[str, dict]) -> dict[str, list[str]]:
    """Names defined in more than one table that do not agree.

    A name in two tables is only a problem when the tables disagree: the
    same crate listed as both a dependency and a dev-dependency at the same
    url, rev and package is one dependency. Two definitions that differ are
    drift, because which one the build resolves is no longer a property of
    the pin.
    """
    by_name: dict[str, list[dict]] = {}
    for spec in deps.values():
        by_name.setdefault(spec["name"], []).append(spec)
    conflicts = {}
    for name, specs in by_name.items():
        if len(specs) < 2:
            continue
        fingerprints = {(s["url"], s["rev"], s["ref"], s["package"]) for s in specs}
        if len(fingerprints) > 1:
            conflicts[name] = sorted(s["table"] for s in specs)
    return conflicts


def manifests_in(root: Path) -> list[str]:
    """Every Cargo.toml in the tree, relative and sorted, minus build output.

    Enumerated from the tree rather than from the baseline's pin list: a
    manifest the baseline has never heard of is exactly where an unpinned
    git dependency would hide.
    """
    found = []
    for path in root.rglob("Cargo.toml"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts[:-1]):
            continue
        found.append(rel.as_posix())
    return sorted(found)


def lock_source(text: str, package: str) -> str | None:
    """The ``source`` URL of the ``[[package]]`` block named ``package``.

    Scoped to the block rather than searched in the whole file: the same
    ``rev=<short>#<full>`` substring appears in every crate of a shared
    repository, so a whole-file substring test passes when the pin's own
    block was removed or resolved elsewhere.
    """
    for block in text.split("[[package]]")[1:]:
        name = re.search(r'^name\s*=\s*"(?P<name>[^"]+)"', block, re.M)
        if not name or name.group("name") != package:
            continue
        source = re.search(r'^source\s*=\s*"(?P<source>[^"]+)"', block, re.M)
        return source.group("source") if source else None
    return None


def dockerfile_revs(text: str) -> list[str]:
    """Every ``FIPS_REV`` value a Dockerfile sets, by ARG or ENV, in order.

    Dockerfile *instructions* are case-insensitive, so `arg` and `ARG` are
    the same instruction and were both honoured by the build; matching only
    the uppercase form left a lowercase second stage unread. That case-folding
    is scoped to the keyword alone: a variable NAME is case-sensitive, so
    `arg fips_rev=` declares a different variable and is not this pin
    (`re.I` over the whole pattern folded the name too and reported drift on
    a file that sets `FIPS_REV` correctly). `ENV FIPS_REV=`
    is read too: an ENV of the same name overrides an ARG at build time, so
    it decides which fips the image compiles.

    Continuations are folded first: `ENV FIPS_REV=\\\n  <sha>` is the same
    instruction as the one-line form, and a value split across lines would
    otherwise be read as absent. Every value found is returned — the caller
    decides that all of them must agree, and an empty list is never a pass.

    Only a SELF-REFERENTIAL pass-through is skipped: a value that is exactly
    `$FIPS_REV` or `${FIPS_REV}`, with nothing else on it. Skipping every
    `$`-prefixed value hid the LAST declaration of the variable —
    `ARG FIPS_REV=$OTHER`, the default the image actually builds — so the
    earlier literal passed and a Dockerfile whose FIPS_REV no longer defaults
    to the pin read as clean. Any other substitution is a value the build
    uses, and is compared like a literal.
    """
    folded = re.sub(r"\\\r?\n[ \t]*", " ", text)
    pattern = re.compile(
        r"^[ \t]*(?i:ARG|ENV)[ \t]+(?:FIPS_REV=(?P<inline>\S+)|\b"
        r"(?P<named>FIPS_REV\b)[ \t]+(?P<assigned>\S+))",
        re.M)
    pass_through = re.compile(r"\$(?:FIPS_REV|\{FIPS_REV\})")
    revs = []
    for match in pattern.finditer(folded):
        value = match.group("inline") or match.group("assigned")
        # `ENV FIPS_REV=$FIPS_REV` hands the ARG on unchanged and sets nothing
        # new; comparing it to the pin would report drift on a correct file.
        if pass_through.fullmatch(value):
            continue
        revs.append(value)
    return revs


def abis_from(root: Path, rel: str) -> list[str]:
    text = read(root, rel)
    pattern = ABI_SOURCES[rel]
    if rel == "android/app/build.gradle.kts":
        match = pattern.search(text)
        if not match:
            return []
        return sorted(a.strip().strip('"') for a in match.group("abis").split(",") if a.strip())
    if rel == "rust-toolchain.toml":
        # A target with no ABI mapping must NOT be dropped: dropping it made
        # "an ABI added to rust-toolchain.toml alone" invisible to the check.
        # An unmapped target is kept under its own name, which cannot equal a
        # baseline ABI, so it surfaces as drift instead of vanishing.
        return sorted(TARGET_TO_ABI[t] if t in TARGET_TO_ABI else t
                      for t in pattern.findall(text))
    return sorted({match.group("abi") for match in pattern.finditer(text)})


def check(root: Path, baseline: dict) -> list[Drift]:
    """Every difference between the tree at ``root`` and ``baseline``."""
    drifts: list[Drift] = []

    def expect(field: str, expected, got) -> None:
        if expected != got:
            drifts.append(Drift(field, expected, got))

    # --- the pinned git revisions the build compiles ---------------------
    for name, pin in baseline["pins"].items():
        for manifest in pin["manifests"]:
            deps = git_deps(root, manifest)
            # Entries are keyed by table path, so a pin is looked up by name
            # across the tables. Two entries that agree are one dependency
            # (a crate can be both a dependency and a dev-dependency); two
            # that disagree are reported once, as the ambiguity they are,
            # and not as four field differences against an entry the checker
            # cannot say the build resolves.
            matching = [spec for spec in deps.values() if spec["name"] == name]
            if name in duplicate_conflicts(deps):
                # Reported once, by the unlisted scan below, which covers
                # pinned and unpinned names alike. Here it is only a reason
                # not to compare the four fields: there is no single entry
                # to compare them against.
                continue
            entry = matching[0] if matching else None
            expect(f"{manifest}:{name}", pin["rev"], entry["rev"] if entry else None)
            # A `branch =` or `tag =` ref moves, so it is drift and said so as
            # drift: "pinned to a branch" and "not a git dependency" are
            # different facts and only the first is true here. A rev pin is
            # the entry whose ref is absent, compared as `None` and not
            # through `or`: an empty `branch = ""` used to read as the string
            # "rev" and pass while the entry no longer pinned a commit.
            expect(f"{manifest}:{name} ref", "rev",
                   "rev" if entry is not None and entry["ref"] is None
                   else (entry["ref"] if entry else None))
            # The revision alone does not say which repository it is in: a pin
            # repointed to another repo at the same sha reads as unchanged.
            expect(f"{manifest}:{name} url", pin.get("url"),
                   entry["url"] if entry else None)
            # Nor does the repository: `package =` renames the crate the entry
            # actually builds, so the same repo at the same rev can carry a
            # different crate. Compared with the dependency name as the
            # default, because that is what Cargo resolves when `package` is
            # absent. The lock check below only reaches pins that carry both
            # `locks` and `package`, so this is the only place the rename is
            # seen for the seven that carry neither.
            expect(f"{manifest}:{name} package", pin.get("package") or name,
                   (entry["package"] or name) if entry else None)

        # The same pin must appear in every lockfile that resolves it, and
        # must have resolved to the commit we expect: a bumped Cargo.toml
        # with a stale Cargo.lock builds the OLD revision. Scoped to the
        # pin's own [[package]] block: the same source line appears in every
        # crate of a shared repository, so a file-wide substring test passes
        # even when the pin's own block resolved elsewhere.
        for lock in pin.get("locks", []):
            # `package` is the crate name the lock resolves; it is not always
            # the dependency name (shim renames `fips-mesh` to `fips`), and a
            # pin without one cannot be located in a lock at all.
            package = pin.get("package")
            source = lock_source(read(root, lock), package) if package else None
            # Cargo writes the pin's source as
            #   git+<url>?rev=<short>#<full>
            # so with the full commit known the whole line is the check: the
            # repository (a repoint at the same rev is drift), the ref, and
            # the commit the lock resolved.
            prefix = f"git+{pin.get('url')}?rev={pin['rev']}#"
            if "full" in pin:
                expect(f"{lock}:{name}", f"{prefix}{pin['full']}", source)
            else:
                expect(f"{lock}:{name}", True,
                       bool(source) and source.startswith(prefix))

        # The exit node builds the fips daemon at the same revision, so the
        # exit speaks the fips the phone does. GitHub serves no fetch by a
        # short hash, so that file carries the full commit. EVERY stage that
        # sets FIPS_REV must carry it: a later stage at another revision
        # builds a second fips nobody pinned.
        if "dockerfile_arg" in pin:
            revs = dockerfile_revs(read(root, pin["dockerfile_arg"]))
            # `revs or None`: a Dockerfile that sets FIPS_REV nowhere is drift,
            # not a pass. An empty list must never compare equal to a
            # non-empty expectation, and it must never be reported as "no
            # drift" either — the value the check exists for is absent.
            expect(f"{pin['dockerfile_arg']} FIPS_REV", pin["full"],
                   revs[0] if len(revs) == 1 else revs or None)

    # --- no git dependency the baseline does not describe -----------------
    # Checking the pinned names only answers "did a pin move?". The other
    # direction is what a new dependency looks like: a `git = ...` crate the
    # baseline never recorded would build code nobody pinned, and every check
    # above would still pass.
    #
    # Every Cargo.toml in the tree is read, not just the ones a pin names:
    # deriving the list from the baseline means a new workspace member — the
    # likeliest home for a fresh, unpinned git dependency — is never opened.
    known = {m for pin in baseline["pins"].values() for m in pin["manifests"]}
    for manifest in manifests_in(root):
        if manifest not in known:
            expect(f"{manifest}:unlisted manifest", [], [manifest])
            continue
        listed = {name for name, pin in baseline["pins"].items() if manifest in pin["manifests"]}
        deps = git_deps(root, manifest)
        # Entries are keyed by table path, so the filter is on the entry's
        # name and the report names the entry by the path it was found at: a
        # dependency the baseline does not claim is unlisted wherever it is
        # declared, and a listed name under a second table is no longer
        # silently absorbed by the first.
        found = {table: spec for table, spec in deps.items() if spec["name"] not in listed}
        expect(f"{manifest}:unlisted git dependency", [], sorted(found))
        # The same name in two tables that disagree is drift even when the
        # name is pinned: without this, a decoy in a second table hid the
        # drifted entry the build actually resolves, and the tree passed.
        # Reported once per name, by table path — not as four bogus field
        # differences against an entry the checker cannot say is the one
        # the build resolves.
        for name, tables in duplicate_conflicts(deps).items():
            expect(f"{manifest}:{name} in more than one table", [], tables)

    # --- the ABI list in all three places, and only those ---------------
    for rel in baseline["abi_sources"]:
        expect(f"abis in {rel}", baseline["abis"], abis_from(root, rel))

    # --- toolchain and app identity --------------------------------------
    toolchain = read(root, "rust-toolchain.toml")
    match = re.search(r'channel\s*=\s*"(?P<channel>[^"]+)"', toolchain)
    expect("rust-toolchain.toml channel", baseline["rust"]["channel"],
           match.group("channel") if match else None)

    gradle = read(root, "android/app/build.gradle.kts")
    for field, pattern in (
        ("compileSdk", r"compileSdk\s*=\s*(\d+)"),
        ("minSdk", r"minSdk\s*=\s*(\d+)"),
        ("targetSdk", r"targetSdk\s*=\s*(\d+)"),
        ("versionCode", r"versionCode\s*=\s*(\d+)"),
    ):
        match = re.search(pattern, gradle)
        expect(f"android:{field}", baseline["android"][field],
               int(match.group(1)) if match else None)
    match = re.search(r'versionName\s*=\s*"([^"]+)"', gradle)
    expect("android:versionName", baseline["android"]["versionName"],
           match.group(1) if match else None)
    match = re.search(r'applicationId\s*=\s*"([^"]+)"', gradle)
    expect("android:applicationId", baseline["android"]["applicationId"],
           match.group(1) if match else None)
    match = re.search(r'namespace\s*=\s*"([^"]+)"', gradle)
    expect("android:namespace", baseline["android"]["namespace"],
           match.group(1) if match else None)

    # --- the NDK the cross-builders name ---------------------------------
    # Derived from the baseline: the file must name the NDK the baseline
    # pins. A hardcoded "r27c" would compare the baseline to itself and
    # report drift forever after a refresh to another NDK.
    ndk = read(root, "android-env.sh")
    expected_ndk = baseline["android"]["ndk"]
    found = re.search(r"android-ndk-(r[0-9]+[a-z]?)", ndk)
    expect("android-env.sh NDK", expected_ndk,
           found.group(1) if found else None)

    return drifts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check the fips2go tree against the pinned baseline in baseline.json.")
    parser.add_argument("--root", default=None,
                        help="repo root (default: the directory two levels above this file)")
    parser.add_argument("--json", action="store_true",
                        help="print the result as one JSON object instead of lines")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[2]
    baseline_path = root / "tools" / "baseline" / BASELINE_NAME
    if not baseline_path.is_file():
        print(f"no baseline at {baseline_path}", file=sys.stderr)
        return 2
    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"baseline unreadable: {exc}", file=sys.stderr)
        return 2

    try:
        drifts = check(root, baseline)
    except UnreadableManifest as exc:
        # A manifest this checker cannot parse is drift, not a pass: the
        # dependency it holds is unread, so nothing about it is verified.
        print(Drift("Cargo.toml unreadable", "a parseable manifest", str(exc)).line())
        return 1

    if args.json:
        print(json.dumps({
            "root": str(root),
            "baseline": baseline["name"],
            "ok": not drifts,
            "drift": [{"field": d.field, "expected": d.expected, "got": d.got} for d in drifts],
        }, indent=2))
    else:
        for drift in drifts:
            print(drift.line())
        if drifts:
            print(f"baseline check FAILED: {len(drifts)} drift(s)")
        else:
            print(f"baseline OK: {baseline['name']} "
                  f"({len(baseline['pins'])} pins, {len(baseline['abis'])} ABIs)")
    return 1 if drifts else 0


if __name__ == "__main__":
    sys.exit(main())
