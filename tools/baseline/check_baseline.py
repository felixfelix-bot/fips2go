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

GIT_DEP = re.compile(
    r'^(?P<name>[A-Za-z0-9_-]+)\s*=\s*\{[^}]*git\s*=\s*"(?P<url>[^"]+)"[^}]*rev\s*=\s*"(?P<rev>[0-9a-f]+)"')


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


def git_deps(root: Path, rel: str) -> dict[str, str]:
    """Every ``name = { git = ..., rev = ... }`` in a Cargo.toml, by crate name."""
    found: dict[str, str] = {}
    for line in read(root, rel).splitlines():
        match = GIT_DEP.match(line.strip())
        if match:
            found[match.group("name")] = match.group("rev")
    return found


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
            expect(f"{manifest}:{name}", pin["rev"], deps.get(name))

        # The same pin must appear in every lockfile that resolves it, and
        # must have resolved to the commit we expect: a bumped Cargo.toml
        # with a stale Cargo.lock builds the OLD revision.
        for lock in pin.get("locks", []):
            text = read(root, lock)
            # Cargo writes `rev=<short>#<full>`; with the full commit known
            # the check is that the lock resolved the pin to that commit.
            if "full" in pin:
                expect(f"{lock}:{name}", True, f"rev={pin['rev']}#{pin['full']}" in text)
            else:
                expect(f"{lock}:{name}", True, f"rev={pin['rev']}#" in text)

        # The exit node builds the fips daemon at the same revision, so the
        # exit speaks the fips the phone does. GitHub serves no fetch by a
        # short hash, so that file carries the full commit.
        if "dockerfile_arg" in pin:
            dockerfile = read(root, pin["dockerfile_arg"])
            match = re.search(r"^ARG FIPS_REV=(?P<rev>\S+)", dockerfile, re.M)
            expect(f"{pin['dockerfile_arg']} FIPS_REV", pin["full"],
                   match.group("rev") if match else None)

    # --- no git dependency the baseline does not describe -----------------
    # Checking the pinned names only answers "did a pin move?". The other
    # direction is what a new dependency looks like: a `git = ...` crate the
    # baseline never recorded would build code nobody pinned, and every check
    # above would still pass.
    manifests = sorted({m for pin in baseline["pins"].values() for m in pin["manifests"]})
    for manifest in manifests:
        listed = {name for name, pin in baseline["pins"].items() if manifest in pin["manifests"]}
        unlisted = sorted(set(git_deps(root, manifest)) - listed)
        expect(f"{manifest}:unlisted git dependency", [], unlisted)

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

    drifts = check(root, baseline)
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
