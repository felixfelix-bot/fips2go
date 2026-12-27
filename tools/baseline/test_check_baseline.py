#!/usr/bin/env python3
"""Tests for the baseline drift checker (tools/baseline/check_baseline.py).

    python3 -I -m unittest discover -s tools/baseline -v

Each test copies the real tree into a temporary directory, edits one field,
and asserts the checker reports exactly that drift. The checker must read
only: a test that made it build anything would defeat its purpose.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "tools" / "baseline" / "check_baseline.py"
BASELINE = ROOT / "tools" / "baseline" / "baseline.json"

# The files the checker reads; a copy of only these is enough for a test.
READ_FILES = [
    "rust-toolchain.toml",
    "android-env.sh",
    "build-native.sh",
    "android/app/build.gradle.kts",
    "shim/Cargo.toml",
    "smoke/Cargo.toml",
    "shim/Cargo.lock",
    "smoke/Cargo.lock",
    "exit-node/Dockerfile",
]


class BaselineCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="baseline-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for rel in READ_FILES:
            dest = self.tmp / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, dest)
        baseline = self.tmp / "tools" / "baseline" / "baseline.json"
        baseline.parent.mkdir(parents=True, exist_ok=True)
        if BASELINE.is_file():
            shutil.copy2(BASELINE, baseline)

    def run_checker(self, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-I", str(CHECKER), "--root", str(self.tmp), *extra],
            capture_output=True, text=True, timeout=60)

    def edit(self, rel: str, old: str, new: str) -> None:
        path = self.tmp / rel
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text, f"{rel} does not contain {old!r} — fixture drifted")
        path.write_text(text.replace(old, new), encoding="utf-8")


class TestBaseline(BaselineCase):
    def test_the_unmodified_tree_matches_the_baseline(self) -> None:
        """The committed baseline describes the tree it ships with."""
        self.assertTrue(BASELINE.is_file(), "tools/baseline/baseline.json is missing")
        result = self.run_checker()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("baseline OK", result.stdout)

    def test_a_pin_bumped_in_one_manifest_only_is_drift(self) -> None:
        """The fips rev must match in shim/ and smoke/ (CI's own rule)."""
        self.edit("shim/Cargo.toml", 'rev = "eb6b539"', 'rev = "deadbeef"')
        result = self.run_checker()
        self.assertEqual(result.returncode, 1)
        self.assertIn("shim/Cargo.toml:fips", result.stdout)
        self.assertIn("deadbeef", result.stdout)

    def test_a_stale_lockfile_is_drift(self) -> None:
        """A manifest bumped with a stale lock builds the old fips."""
        self.edit("shim/Cargo.lock", "eb6b53963a7584ea4341eef70c0c5fcef9ba7a71",
                  "0000000000000000000000000000000000000000")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1)
        self.assertIn("shim/Cargo.lock:fips", result.stdout)

    def test_a_git_dependency_the_baseline_never_lists_is_drift(self) -> None:
        """The pins are a claim about every git revision the build compiles.

        Checking only the pinned names leaves the other direction open: a new
        ``git =`` dependency added to a manifest would build code the baseline
        never described, and the checker would still say OK.
        """
        path = self.tmp / "shim" / "Cargo.toml"
        path.write_text(
            path.read_text(encoding="utf-8").rstrip("\n")
            + '\nunlisted-dep = { git = "https://example.invalid/x", rev = "deadbeef" }\n',
            encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1)
        self.assertIn("unlisted git dependency", result.stdout)
        self.assertIn("unlisted-dep", result.stdout)

    def test_an_exit_node_on_a_different_fips_is_drift(self) -> None:
        """The exit must speak the fips the phone does."""
        self.edit("exit-node/Dockerfile", "ARG FIPS_REV=eb6b539",
                  "ARG FIPS_REV=1111111111111111111111111111111111111111")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1)
        self.assertIn("exit-node/Dockerfile FIPS_REV", result.stdout)

    def test_an_abi_dropped_from_one_place_is_drift(self) -> None:
        """build-native.sh, rust-toolchain.toml and the debug abiFilters agree."""
        self.edit("android/app/build.gradle.kts",
                  'abiFilters += listOf("arm64-v8a", "armeabi-v7a", "x86_64")',
                  'abiFilters += listOf("arm64-v8a", "x86_64")')
        result = self.run_checker()
        self.assertEqual(result.returncode, 1)
        self.assertIn("abis in android/app/build.gradle.kts", result.stdout)
        self.assertIn("armeabi-v7a", result.stdout)

    def test_a_version_code_bump_is_drift(self) -> None:
        """The baseline pins the release identity it was measured on."""
        self.edit("android/app/build.gradle.kts", "versionCode = 48", "versionCode = 49")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1)
        self.assertIn("android:versionCode", result.stdout)

    def test_a_missing_baseline_is_an_error_not_a_pass(self) -> None:
        """Absence of the baseline must never read as 'no drift'."""
        (self.tmp / "tools" / "baseline" / "baseline.json").unlink()
        result = self.run_checker()
        self.assertEqual(result.returncode, 2)
        self.assertIn("no baseline", result.stderr)

    def test_json_output_carries_every_drift(self) -> None:
        """A machine consumer gets each difference, not just a count."""
        self.edit("android/app/build.gradle.kts", "minSdk = 26", "minSdk = 24")
        self.edit("rust-toolchain.toml", 'channel = "1.94.1"', 'channel = "1.93.0"')
        result = self.run_checker("--json")
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"])
        fields = {d["field"] for d in payload["drift"]}
        self.assertIn("android:minSdk", fields)
        self.assertIn("rust-toolchain.toml channel", fields)

    def test_the_checker_reads_only(self) -> None:
        """It must not build, install or reach the network."""
        import ast

        tree = ast.parse(CHECKER.read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertEqual(
            imported - {"__future__", "argparse", "json", "re", "sys", "pathlib"},
            set(), "the checker imports something beyond reading and parsing")


class TestFalseOkGuards(BaselineCase):
    """A check that passes on a drifted tree is worse than no check.

    Each of these is a way the checker could report OK while the tree it is
    meant to guard has actually changed.
    """

    def test_an_abi_added_to_rust_toolchain_only_is_drift(self) -> None:
        """An unknown target must not be silently dropped from the ABI list.

        `abis_from` maps rust-toolchain targets through TARGET_TO_ABI; a
        target absent from that mapping was filtered out, so adding an ABI to
        rust-toolchain.toml alone left the computed list equal to the
        baseline and the check passed.
        """
        self.edit("rust-toolchain.toml", '    "x86_64-linux-android",',
                  '    "x86_64-linux-android",\n    "i686-linux-android",')
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "a target added to rust-toolchain.toml alone was not drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("rust-toolchain.toml", result.stdout)

    def test_an_unknown_target_in_rust_toolchain_is_not_ignored(self) -> None:
        """Even a target with no ABI mapping must show up as a difference."""
        self.edit("rust-toolchain.toml", '    "aarch64-linux-android",',
                  '    "riscv64-linux-android",')
        result = self.run_checker()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_the_ndk_check_is_driven_by_the_baseline(self) -> None:
        """The NDK check must read the baseline, not hardcode r27c.

        A hardcoded 'r27c' would report drift forever after a baseline
        refresh to another NDK, instead of comparing against it.
        """
        source = CHECKER.read_text(encoding="utf-8")
        # The value compared against must come from the baseline, so the
        # literal must not appear as the expected side of the comparison.
        self.assertNotIn('"r27c" if "android-ndk-r27c"', source,
                         "the NDK expectation is hardcoded rather than read "
                         "from the baseline")
        # And a tree that names a different NDK must be drift.
        self.edit("android-env.sh", "android-ndk-r27c", "android-ndk-r28c")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("NDK", result.stdout)


if __name__ == "__main__":
    unittest.main()
