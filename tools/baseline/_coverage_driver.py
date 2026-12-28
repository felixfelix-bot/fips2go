#!/usr/bin/env python3
"""Measure line coverage of tools/baseline/check_baseline.py.

The checker's own tests drive it as a subprocess (`python3 -I`), so the
lines they exercise run in another interpreter and pytest-cov cannot see
them. This drives the module in-process over the same trees the tests
mutate, so the number is about the checker and not about the tests.

    python3 -m coverage run --include='tools/baseline/check_baseline.py' \
        tools/baseline/_coverage_driver.py
    python3 -m coverage report -m --fail-under=80
"""
from __future__ import annotations

import importlib.util
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "tools" / "baseline" / "check_baseline.py"

READ_FILES = [
    "rust-toolchain.toml", "android-env.sh", "build-native.sh",
    "android/app/build.gradle.kts", "shim/Cargo.toml", "smoke/Cargo.toml",
    "shim/Cargo.lock", "smoke/Cargo.lock", "exit-node/Dockerfile",
]

spec = importlib.util.spec_from_file_location("check_baseline", CHECKER)
check_baseline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_baseline)


def tree() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="cov-baseline-"))
    for rel in READ_FILES:
        dest = tmp / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, dest)
    (tmp / "tools" / "baseline").mkdir(parents=True)
    shutil.copy2(ROOT / "tools" / "baseline" / "baseline.json",
                 tmp / "tools" / "baseline" / "baseline.json")
    return tmp


def run(name: str, mutate=None, argv=()) -> None:
    tmp = tree()
    if mutate:
        mutate(tmp)
    rc = check_baseline.main(["--root", str(tmp), *argv])
    print(f"{name}: exit {rc}")
    shutil.rmtree(tmp, ignore_errors=True)


def edit(tmp: Path, rel: str, old: str, new: str) -> None:
    path = tmp / rel
    text = path.read_text(encoding="utf-8")
    assert old in text, (rel, old)
    path.write_text(text.replace(old, new), encoding="utf-8")


def append(tmp: Path, rel: str, extra: str) -> None:
    path = tmp / rel
    path.write_text(path.read_text(encoding="utf-8").rstrip("\n") + extra, encoding="utf-8")


run("ok")
run("ok json", argv=("--json",))
run("no baseline", lambda t: (t / "tools" / "baseline" / "baseline.json").unlink())
run("bad json", lambda t: (t / "tools" / "baseline" / "baseline.json").write_text("{"))
run("pin bumped", lambda t: edit(t, "shim/Cargo.toml", 'rev = "eb6b539"', 'rev = "deadbeef"'))
run("pin repointed", lambda t: edit(t, "shim/Cargo.toml",
                                    'git = "https://github.com/fr34aky/fips"',
                                    'git = "https://github.com/attacker/fips"'))
run("stale lock", lambda t: edit(t, "shim/Cargo.lock",
                                 "eb6b53963a7584ea4341eef70c0c5fcef9ba7a71", "0" * 40))
run("lock block renamed", lambda t: edit(t, "shim/Cargo.lock",
                                         'name = "fips-mesh"', 'name = "other"'))
run("table dep", lambda t: append(t, "shim/Cargo.toml",
                                  '\n[dependencies.unlisted]\ngit = "https://e.invalid/x"\nbranch = "main"\n'))
run("reordered dep", lambda t: append(t, "smoke/Cargo.toml",
                                      '\nu = { rev = "DEADBEEF", git = "https://e.invalid/z" }\n'))
run("branch on a pin", lambda t: append(t, "shim/Cargo.toml",
                                        '\n[patch."https://github.com/fr34aky/fips"]\np = { git = "https://x.invalid/p", tag = "v1" }\n'))
run("unparseable", lambda t: append(t, "smoke/Cargo.toml", "\nnot toml\n"))
run("new manifest", lambda t: ((t / "n").mkdir(),
                                (t / "n" / "Cargo.toml").write_text("[package]\nname='n'\n")))
run("dockerfile rev", lambda t: edit(t, "exit-node/Dockerfile", "ARG FIPS_REV=eb6b539",
                                     "ARG FIPS_REV=1111"))
run("dockerfile second stage", lambda t: append(t, "exit-node/Dockerfile",
                                                "\nFROM x AS y\nARG FIPS_REV=2222\n"))
run("dockerfile no rev", lambda t: edit(t, "exit-node/Dockerfile", "ARG FIPS_REV=",
                                        "ARG OTHER="))
run("abi dropped", lambda t: edit(t, "android/app/build.gradle.kts",
                                  '"arm64-v8a", "armeabi-v7a", "x86_64"', '"arm64-v8a"'))
run("unknown target", lambda t: edit(t, "rust-toolchain.toml", '"aarch64-linux-android"',
                                     '"riscv64-linux-android"'))
run("channel moved", lambda t: edit(t, "rust-toolchain.toml", 'channel = "1.94.1"',
                                    'channel = "1.93.0"'))
run("sdk moved", lambda t: edit(t, "android/app/build.gradle.kts", "minSdk = 26", "minSdk = 24"))
run("ndk moved", lambda t: edit(t, "android-env.sh", "android-ndk-r27c", "android-ndk-r28c"))

# --- the second review round's holes ---------------------------------------
# Each of these is a tree the pre-fix checker called OK. They run here too so
# the coverage number covers the branches that close them.
def decoy_second_table(t: Path) -> None:
    edit(t, "shim/Cargo.toml",
         'rev = "eb6b539", package = "fips-mesh"', 'rev = "deadbeef", package = "fips-mesh"')
    append(t, "shim/Cargo.toml",
           '\n[dev-dependencies.fips]\ngit = "https://github.com/fr34aky/fips"\n'
           'rev = "eb6b539"\npackage = "fips-mesh"\n')


run("decoy in a second table", decoy_second_table)
run("identical entries in two tables", lambda t: append(
    t, "shim/Cargo.toml",
    '\n[dev-dependencies.fips]\ngit = "https://github.com/fr34aky/fips"\n'
    'rev = "eb6b539"\npackage = "fips-mesh"\n'))
run("lowercase arg, second stage", lambda t: append(
    t, "exit-node/Dockerfile", "\nFROM x AS y\narg FIPS_REV=2222\n"))
run("env fips rev", lambda t: append(
    t, "exit-node/Dockerfile", "\nFROM x AS y\nENV FIPS_REV=3333\n"))
run("env pass-through", lambda t: append(
    t, "exit-node/Dockerfile", "\nENV FIPS_REV=${FIPS_REV}\n"))
run("package renamed", lambda t: edit(
    t, "shim/Cargo.toml",
    'fips-exit-pay = { git = "https://github.com/fr34aky/fips-exit", rev = "05bfd87", '
    'default-features = false, features = ["headers"] }',
    'fips-exit-pay = { git = "https://github.com/fr34aky/fips-exit", rev = "05bfd87", '
    'package = "fips-exit-coins", default-features = false, features = ["headers"] }'))
run("empty branch on a rev pin", lambda t: edit(
    t, "shim/Cargo.toml",
    'fips = { git = "https://github.com/fr34aky/fips", rev = "eb6b539", '
    'package = "fips-mesh", default-features = false }',
    'fips = { git = "https://github.com/fr34aky/fips", rev = "eb6b539", branch = "", '
    'package = "fips-mesh", default-features = false }'))
run("tag only entry", lambda t: append(
    t, "smoke/Cargo.toml", '\n[dependencies.tagged]\ngit = "https://e.invalid/t"\ntag = "v1"\n'))
run("continuation join", lambda t: append(
    t, "exit-node/Dockerfile", "\nENV FIPS_REV=\\\n    4444\n"))

# --- the third review round's holes ---------------------------------------
# A substituted value is the last declaration of the variable and therefore
# the default the image builds; only a pass-through of the same variable may
# be skipped. The case-folding covers the instruction keyword only.
run("substituted fips rev", lambda t: append(
    t, "exit-node/Dockerfile",
    "\nARG DRIFT=1111\nARG FIPS_REV=$DRIFT\n"))
run("dollar pass-through", lambda t: append(
    t, "exit-node/Dockerfile", "\nENV FIPS_REV=$FIPS_REV\n"))
run("lowercase variable name", lambda t: append(
    t, "exit-node/Dockerfile", "\narg fips_rev=deadbeef\n"))

print("coverage driver done", file=sys.stderr)
