#!/usr/bin/env bash
# Record the host test suite for the baseline. Output goes to evidence/host-tests/.
#
#   tools/qemu/record-test-evidence.sh
#
# The suite's ICMP test needs ping sockets, which unprivileged processes may
# only open inside net.ipv4.ping_group_range — the same setting CI applies.
# Without it that test fails for a reason that has nothing to do with the
# code. This is the one host setting the script touches, it is reported, and
# a failure to set it is not swallowed.
set -uo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
OUT=$ROOT/evidence/host-tests
mkdir -p "$OUT"

export FIPS_LIBCLANG_PATH=${FIPS_LIBCLANG_PATH:-/usr/lib/llvm-18/lib}
# shellcheck disable=SC1091
source "$ROOT/android-env.sh" >/dev/null 2>&1 || true

# ping sockets. `sudo -n` so this never blocks on a password prompt; a failure
# is reported rather than hidden.
if [ "$(sysctl -n net.ipv4.ping_group_range 2>/dev/null)" != "0	2147483647" ]; then
    if sudo -n sysctl -w net.ipv4.ping_group_range="0 2147483647" >/dev/null 2>&1; then
        echo "set net.ipv4.ping_group_range=$(sysctl -n net.ipv4.ping_group_range)"
    else
        echo "WARNING: could not set net.ipv4.ping_group_range; the ICMP test will fail" >&2
    fi
fi

cd "$ROOT/shim" || exit 1
cargo test --locked 2>&1 | tee "$OUT/host-tests.txt"
rc=${PIPESTATUS[0]}
echo "HOST-TESTS-EXIT=$rc" | tee -a "$OUT/host-tests.txt"

if command -v cargo-llvm-cov >/dev/null 2>&1; then
    cargo llvm-cov --locked --summary-only 2>&1 | tee "$OUT/coverage.txt"
    echo "COVERAGE-EXIT=${PIPESTATUS[0]}" | tee -a "$OUT/coverage.txt"
else
    echo "cargo-llvm-cov is not installed; no coverage measured" | tee "$OUT/coverage.txt"
fi
exit "$rc"
