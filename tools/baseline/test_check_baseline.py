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
            imported - {"__future__", "argparse", "json", "re", "sys", "pathlib", "tomllib"},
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


class TestDependencyParsingHoles(BaselineCase):
    """Ways a git dependency could be present and still read as 'no drift'.

    Each of these was an independent review finding: the checker exited 0 on
    a tree that carried a git dependency it never looked at, or that pointed
    somewhere else under the same revision string.
    """

    def test_a_git_dependency_in_table_form_is_drift(self) -> None:
        """A `[dependencies.x]` table with a branch ref is still a git dep.

        The old read was a regex over single-line inline tables with a
        lowercase `rev`, so a sub-table, or an entry pinned by `branch`, was
        not seen as a git dependency at all — not by the pin check and not by
        the unlisted-dependency scan.
        """
        path = self.tmp / "shim" / "Cargo.toml"
        path.write_text(
            path.read_text(encoding="utf-8").rstrip("\n")
            + '\n[dependencies.unlisted-tbl]\n'
              'git = "https://example.invalid/y"\n'
              'branch = "main"\n',
            encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "a table-form git dependency was not drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("unlisted git dependency", result.stdout)
        self.assertIn("unlisted-tbl", result.stdout)

    def test_a_git_dependency_with_keys_out_of_order_is_drift(self) -> None:
        """Key order and rev case must not hide a dependency.

        `{ rev = "...", git = "..." }` puts the url after the rev and an
        uppercase rev is valid hex in git; neither form matched the old
        regex, so the crate was invisible.
        """
        path = self.tmp / "smoke" / "Cargo.toml"
        path.write_text(
            path.read_text(encoding="utf-8").rstrip("\n")
            + '\nunlisted-reordered = { rev = "DEADBEEF", git = "https://example.invalid/z" }\n',
            encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "a git dependency with reordered keys was not drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("unlisted-reordered", result.stdout)

    def test_a_pin_repointed_to_another_repository_is_drift(self) -> None:
        """Same rev, different repository: the rev check alone passes.

        Without the repository URL in the baseline, a pin rewritten to
        `github.com/attacker/fips` at the same commit satisfied both the
        manifest and the lock check.
        """
        self.edit("shim/Cargo.toml", 'git = "https://github.com/fr34aky/fips"',
                  'git = "https://github.com/attacker/fips"')
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "a pin pointing at another repository was not drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("url", result.stdout)
        self.assertIn("shim/Cargo.toml:fips", result.stdout)

    def test_a_manifest_the_baseline_does_not_know_is_drift(self) -> None:
        """The unlisted scan must read every manifest in the tree.

        Deriving the manifest list from the pins means a new workspace
        member with a `git =` dependency is never opened.
        """
        (self.tmp / "newcrate").mkdir()
        (self.tmp / "newcrate" / "Cargo.toml").write_text(
            '[package]\nname = "newcrate"\nversion = "0.1.0"\n\n'
            '[dependencies]\n'
            'sneaky = { git = "https://example.invalid/sneaky", rev = "feedface" }\n',
            encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "a git dependency in an unknown manifest was not drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("newcrate/Cargo.toml", result.stdout)

    def test_a_lock_entry_under_another_package_name_is_drift(self) -> None:
        """The lock check must be scoped to the pin's own package block.

        A bare substring test of `rev=<short>#<full>` was satisfied by any
        block carrying that source line, so a lockfile whose pin block
        disappeared — or resolved another crate at that commit — still read
        as locked at the right revision.
        """
        self.edit("shim/Cargo.lock", 'name = "fips-mesh"', 'name = "fips-mesh-renamed"')
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "a lockfile without the pin's package block was not drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("shim/Cargo.lock:fips", result.stdout)

    def test_a_second_stage_at_another_fips_rev_is_drift(self) -> None:
        """Every `ARG FIPS_REV=` in a multi-stage Dockerfile must agree.

        Only the first match was inspected, so a later stage building a
        different fips revision passed.
        """
        path = self.tmp / "exit-node" / "Dockerfile"
        path.write_text(
            path.read_text(encoding="utf-8").rstrip("\n")
            + "\nFROM rust:1.94.1-bookworm AS build-other\n"
              "ARG FIPS_REV=1111111111111111111111111111111111111111\n",
            encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "a second stage at another fips rev was not drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("exit-node/Dockerfile FIPS_REV", result.stdout)


    def test_a_pinned_dependency_on_a_branch_is_drift_not_absence(self) -> None:
        """A branch ref is drift, and reported as a ref, not as a missing dep.

        Reading only a lowercase `rev` made an entry pinned by `branch` look
        like a crate that is not a git dependency at all, so the report said
        "no such pin" instead of "this pin moves".
        """
        path = self.tmp / "shim" / "Cargo.toml"
        text = path.read_text(encoding="utf-8")
        old = ('fips = { git = "https://github.com/fr34aky/fips", rev = "eb6b539", '
               'package = "fips-mesh", default-features = false }')
        self.assertIn(old, text, "fixture drifted")
        path.write_text(text.replace(old, '[dependencies.fips]\n'
                                          'git = "https://github.com/fr34aky/fips"\n'
                                          'branch = "android-hooks"\n'
                                          'package = "fips-mesh"\n'), encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("shim/Cargo.toml:fips ref", result.stdout)
        self.assertIn("android-hooks", result.stdout)

    def test_a_manifest_that_does_not_parse_is_drift_not_a_pass(self) -> None:
        """An unparseable manifest hides its dependencies: fail closed."""
        path = self.tmp / "smoke" / "Cargo.toml"
        path.write_text(path.read_text(encoding="utf-8") + "\nthis is not toml\n",
                        encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "an unparseable manifest was not drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("Cargo.toml unreadable", result.stdout)

    def test_a_vendored_manifest_is_not_the_trees_dependency(self) -> None:
        """A check that scans every Cargo.toml still ignores other people's.

        `vendor/` and `target/` hold build output and vendored crates, not
        claims this baseline makes; descending into them would report drift
        on a tree nobody changed.
        """
        (self.tmp / "vendor" / "other").mkdir(parents=True)
        (self.tmp / "vendor" / "other" / "Cargo.toml").write_text(
            '[dependencies]\nother = { git = "https://example.invalid/o", rev = "aa" }\n',
            encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 0,
                         "a vendored manifest was read as the tree's own\n"
                         + result.stdout + result.stderr)


    def test_a_decoy_in_a_second_table_must_not_cover_a_drifted_entry(self) -> None:
        """A dependency name is not a unique key: two tables can both hold it.

        `git_deps` keyed entries by the bare dependency name, so a
        `[dev-dependencies.fips]` table appended after `[dependencies]`
        overwrote the drifted entry. The unlisted scan read the same collapsed
        dict, the name still looked listed, and the checker exited 0 while the
        app built `deadbeef`.
        """
        path = self.tmp / "shim" / "Cargo.toml"
        text = path.read_text(encoding="utf-8")
        old = 'fips = { git = "https://github.com/fr34aky/fips", rev = "eb6b539", package = "fips-mesh", default-features = false }'
        self.assertIn(old, text, "fixture drifted")
        path.write_text(
            text.replace(old, 'fips = { git = "https://github.com/fr34aky/fips", '
                               'rev = "deadbeef", package = "fips-mesh", default-features = false }')
            .rstrip("\n")
            + '\n[dev-dependencies.fips]\n'
              'git = "https://github.com/fr34aky/fips"\n'
              'rev = "eb6b539"\n'
              'package = "fips-mesh"\n',
            encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "a decoy in a second table concealed a drifted entry\n"
                         + result.stdout + result.stderr)
        self.assertIn("in more than one table", result.stdout)
        self.assertIn("dev-dependencies.fips", result.stdout)

    def test_two_identical_entries_in_different_tables_are_not_drift(self) -> None:
        """The duplicate-name rule must not invent a failure.

        A crate can legitimately be both a dependency and a dev-dependency.
        Only a *disagreeing* duplicate is drift; the same url, rev and
        package under two tables describes one dependency.
        """
        path = self.tmp / "shim" / "Cargo.toml"
        path.write_text(
            path.read_text(encoding="utf-8").rstrip("\n")
            + '\n[dev-dependencies.fips]\n'
              'git = "https://github.com/fr34aky/fips"\n'
              'rev = "eb6b539"\n'
              'package = "fips-mesh"\n',
            encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 0,
                         "two identical entries under different tables were drift\n"
                         + result.stdout + result.stderr)

    def test_a_lowercase_arg_in_a_second_stage_is_drift(self) -> None:
        """Dockerfile instructions are case-insensitive.

        `dockerfile_revs` matched only an uppercase `ARG`, so `arg FIPS_REV=`
        in a second stage — which Docker honours exactly like `ARG` — built a
        second fips at a revision nobody pinned and the check passed.
        """
        path = self.tmp / "exit-node" / "Dockerfile"
        path.write_text(
            path.read_text(encoding="utf-8").rstrip("\n")
            + "\nFROM rust:1.94.1-bookworm AS build-other\n"
              "arg FIPS_REV=2222222222222222222222222222222222222222\n",
            encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "a lowercase `arg FIPS_REV=` at another sha was not drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("exit-node/Dockerfile FIPS_REV", result.stdout)

    def test_an_env_fips_rev_at_another_sha_is_drift(self) -> None:
        """`ENV FIPS_REV=` overrides an ARG of the same name at build time.

        The only ARG still carries the pinned full commit, so a checker that
        reads ARG alone sees one value, the right one, and exits 0 — while the
        image builds the ENV revision.
        """
        path = self.tmp / "exit-node" / "Dockerfile"
        path.write_text(
            path.read_text(encoding="utf-8").rstrip("\n")
            + "\nFROM rust:1.94.1-bookworm AS build-other\n"
              "ENV FIPS_REV=3333333333333333333333333333333333333333\n",
            encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "an `ENV FIPS_REV=` at another sha was not drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("exit-node/Dockerfile FIPS_REV", result.stdout)

    def test_a_package_rename_at_the_same_rev_is_drift(self) -> None:
        """A `package =` rename points at another crate of the same repo.

        `fips-exit-pay = { git = ..., rev = <pinned>, package =
        "fips-exit-coins" }` has the right url and the right rev in the right
        repository, so only a comparison of `package` catches it — and the
        lock lookup exists only for pins that carry both `locks` and
        `package`.
        """
        self.edit("shim/Cargo.toml",
                  'fips-exit-pay = { git = "https://github.com/fr34aky/fips-exit", '
                  'rev = "05bfd87", default-features = false, features = ["headers"] }',
                  'fips-exit-pay = { git = "https://github.com/fr34aky/fips-exit", '
                  'rev = "05bfd87", package = "fips-exit-coins", '
                  'default-features = false, features = ["headers"] }')
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "a `package =` rename at the pinned rev was not drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("shim/Cargo.toml:fips-exit-pay package", result.stdout)
        self.assertIn("fips-exit-coins", result.stdout)

    def test_an_empty_branch_on_a_rev_pinned_entry_is_drift(self) -> None:
        """`branch = ""` must not read as 'pinned to a rev'.

        `(entry["ref"] or "rev")` maps an empty ref to the string `"rev"`, so
        a rev-pinned entry carrying an empty `branch` read as clean while the
        entry no longer says what it pins.
        """
        self.edit("shim/Cargo.toml",
                  'fips = { git = "https://github.com/fr34aky/fips", rev = "eb6b539", '
                  'package = "fips-mesh", default-features = false }',
                  'fips = { git = "https://github.com/fr34aky/fips", rev = "eb6b539", '
                  'branch = "", package = "fips-mesh", default-features = false }')
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "an empty `branch =` on a rev-pinned entry was not drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("shim/Cargo.toml:fips ref", result.stdout)


class TestDockerfileRevs(BaselineCase):
    """The `FIPS_REV` reader: pass-throughs, substitutions and letter case.

    Dockerfile *instructions* are case-insensitive but a variable NAME is
    not, and a value that substitutes another variable is a value the image
    builds — so only a self-referential pass-through may be skipped.
    """

    def test_a_substituted_fips_rev_in_a_later_arg_is_drift(self) -> None:
        """The last declaration of FIPS_REV is the default the image builds.

        `ARG FIPS_REV=$DRIFT` appends no literal sha, so a checker that skips
        every `$`-prefixed value kept only the earlier pinned ARG and exited
        0 while the image built whatever `DRIFT` held.
        """
        path = self.tmp / "exit-node" / "Dockerfile"
        path.write_text(
            path.read_text(encoding="utf-8").rstrip("\n")
            + "\nARG DRIFT=1111111111111111111111111111111111111111\n"
              "ARG FIPS_REV=$DRIFT\n",
            encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 1,
                         "a substituted FIPS_REV in a later ARG was not drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("DRIFT exit-node/Dockerfile FIPS_REV", result.stdout)
        self.assertIn("$DRIFT", result.stdout)

    def test_a_lone_pass_through_of_the_same_variable_is_not_drift(self) -> None:
        """A self-referential pass-through sets nothing new: no false failure.

        Both Dockerfile spellings of the same variable — `$FIPS_REV` and
        `${FIPS_REV}` — are the ARG handed on unchanged, so neither is a
        value to compare with the pin.
        """
        path = self.tmp / "exit-node" / "Dockerfile"
        path.write_text(
            path.read_text(encoding="utf-8").rstrip("\n")
            + "\nENV FIPS_REV=$FIPS_REV\n"
              "ENV FIPS_REV=${FIPS_REV}\n",
            encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 0,
                         "a pass-through of the same variable was drift\n"
                         + result.stdout + result.stderr)
        self.assertIn("baseline OK", result.stdout)

    def test_a_lowercase_variable_name_is_a_different_variable(self) -> None:
        """`arg fips_rev=` is not `ARG FIPS_REV=`.

        The case-insensitive flag covered the whole pattern, so it folded the
        variable name too and a lowercase `fips_rev` at any value was read as
        the pin and reported as drift. Only the instruction keyword is
        case-insensitive.
        """
        path = self.tmp / "exit-node" / "Dockerfile"
        path.write_text(
            path.read_text(encoding="utf-8").rstrip("\n")
            + "\narg fips_rev=deadbeef\n",
            encoding="utf-8")
        result = self.run_checker()
        self.assertEqual(result.returncode, 0,
                         "a lowercase `fips_rev` was read as FIPS_REV\n"
                         + result.stdout + result.stderr)
        self.assertIn("baseline OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
