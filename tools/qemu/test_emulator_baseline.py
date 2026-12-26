#!/usr/bin/env python3
"""Tests for the QEMU baseline runner (tools/qemu/emulator-baseline.sh).

    python3 -I -m unittest discover -s tools/qemu -v

These test the script's *refusals*, which is where its value is: a baseline
lane that starts a software-emulated guest, or that installs an APK with no
library for the guest's ABI and then reports success, is worse than no lane
at all. The happy path needs a KVM host and a booted AVD and is exercised by
running the lane itself (docs/android-qemu-baseline.md records a run).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "qemu" / "emulator-baseline.sh"


def run(args, **env_over) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update(env_over)
    return subprocess.run(["/usr/bin/env", "bash", str(SCRIPT), *args],
                          capture_output=True, text=True, timeout=120, env=env)


class TestRunnerRefusals(unittest.TestCase):
    def test_script_is_executable_and_parses(self) -> None:
        self.assertTrue(os.access(SCRIPT, os.X_OK), "the runner is not executable")
        self.assertEqual(subprocess.run(["/usr/bin/env", "bash", "-n", str(SCRIPT)],
                                        capture_output=True).returncode, 0)

    def test_shellcheck_is_clean(self) -> None:
        """A lane script full of quoting bugs fails in the field, not in review."""
        if not shutil.which("shellcheck"):
            self.skipTest("shellcheck not installed")
        result = subprocess.run(["shellcheck", "-S", "warning", str(SCRIPT)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_it_refuses_a_host_with_no_kvm(self) -> None:
        """No /dev/kvm: refuse loudly rather than emulate in software."""
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("/dev/kvm", source)
        self.assertIn("cannot run", source)
        # On this host the preflight must actually fail (x280 has no kvm).
        if Path("/dev/kvm").exists():
            self.skipTest("this host has /dev/kvm; the refusal cannot be observed here")
        # Point at the real SDK so the failure observed is the KVM one and
        # not the missing-emulator one that comes first.
        sdk = os.environ.get("ANDROID_SDK_ROOT") or str(Path.home() / "android-sdk")
        if not (Path(sdk) / "emulator" / "emulator").exists():
            self.skipTest(f"no Android SDK at {sdk}")
        result = run(["run"], ANDROID_SDK_ROOT=sdk)
        self.assertEqual(result.returncode, 3,
                         "a host that cannot run the guest must exit 3, not a "
                         "generic failure\n" + result.stdout + result.stderr)
        self.assertIn("no /dev/kvm", result.stderr)

    def test_it_refuses_an_unknown_subcommand(self) -> None:
        result = run(["frobnicate"], ANDROID_SDK_ROOT=str(ROOT))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("usage:", result.stderr)

    def test_it_refuses_a_missing_apk_before_installing(self) -> None:
        """The APK is checked to exist before anything is installed."""
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("no APK at", source)
        self.assertIn("[ -f \"$APK\" ]", source)

    def test_it_requires_the_guest_abi_in_the_apk(self) -> None:
        """An APK with no x86_64 .so installs and then cannot load the shim."""
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("lib/x86_64/libfips_android.so", source)
        self.assertIn("build it with ./build-native.sh x86_64", source)

    def test_it_checks_the_resumed_activity_and_the_crash_buffer(self) -> None:
        """am start reports ok for an activity that crashed straight back."""
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("topResumedActivity", source)
        self.assertIn("never became the resumed activity", source)
        self.assertIn("FATAL EXCEPTION", source)

    def test_it_confirms_the_process_is_alive(self) -> None:
        """'resumed' and 'crashed after launch' must be distinguishable."""
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("pidof", source)
        self.assertIn("no process after launch", source)

    def test_it_records_the_apk_hash_and_the_guest_abi(self) -> None:
        """Evidence a reviewer can re-check without the machine."""
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("sha256sum", source)
        self.assertIn("ro.product.cpu.abi", source)

    def test_it_says_what_it_does_not_claim(self) -> None:
        """An emulator result must never read as radio or forwarding evidence."""
        source = SCRIPT.read_text(encoding="utf-8")
        for phrase in ("no physical radio", "no packet forwarding", "emulator-only"):
            self.assertIn(phrase, source)

    def test_it_never_writes_outside_the_evidence_dir(self) -> None:
        """A baseline run must not mutate the tree or a router."""
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("rm -rf", source)
        self.assertNotIn("git checkout", source)
        self.assertNotIn("git reset", source)


class TestHelperPortability(unittest.TestCase):
    """The helper scripts must not be one machine's automation.

    These are the two things that made an earlier revision of them unusable
    off x280: an absolute home path baked in, and an error masked with
    `|| true` around the one host setting they change.
    """

    def scripts(self):
        return sorted((ROOT / "tools" / "qemu").glob("*.sh"))

    def test_no_hardcoded_home_path(self) -> None:
        for path in self.scripts():
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("/home/c08r4d0r", text, f"{path.name} bakes in a home path")
            self.assertNotIn("worktrees/t_", text, f"{path.name} bakes in a worktree path")

    def test_build_script_takes_toolchain_from_the_environment(self) -> None:
        text = (ROOT / "tools" / "qemu" / "build-debug-apk.sh").read_text(encoding="utf-8")
        for var in ("JAVA_HOME", "ANDROID_SDK_ROOT", "GRADLE_BIN"):
            self.assertIn(var, text)

    def test_evidence_script_does_not_mask_the_sysctl_failure(self) -> None:
        text = (ROOT / "tools" / "qemu" / "record-test-evidence.sh").read_text(encoding="utf-8")
        self.assertIn("ping_group_range", text)
        # The sysctl line must report failure, not `|| true` it away.
        sysctl_lines = [l for l in text.splitlines() if "sysctl -w" in l]
        self.assertTrue(sysctl_lines, "the sysctl line vanished")
        for line in sysctl_lines:
            self.assertNotIn("|| true", line, "the sysctl failure is masked")
        # And it must not block on a password prompt.
        self.assertIn("sudo -n", text)

    def test_all_scripts_parse(self) -> None:
        for path in self.scripts():
            result = subprocess.run(["/usr/bin/env", "bash", "-n", str(path)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, f"{path.name}: {result.stderr}")


if __name__ == "__main__":
    unittest.main()
