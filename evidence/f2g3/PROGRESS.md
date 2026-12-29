# F2G-3 progress log

Status: complete. Implementation of ADR-001 at the shop/Purse.send seam.

## Run history (what each run actually did)

- Run 75 (worker-base): reclaim backoff; no work.
- Run 77 (worker-base): wired the gate at the seam; died at iteration budget
  160/160 + host OOM. Manager salvaged 697 uncommitted lines into commit
  5558344 and opened draft PR #4.
- Run 78 (worker-tollgate, this run): fixed the one remaining seam test
  failure, cleared the compile warnings, added two seam tests, documented the
  implementation in the ADR, ran the full suite and coverage.

## Done in run 78 (verified, not asserted)

### 1. The one failing pre-existing test, root-caused and fixed

`shop::tests::what_is_kept_for_tokens_goes_where_the_token_is_untouched`
failed at `src/shop.rs:2916` with

    what became of this token is not known: it is not sent again by itself.
    Reconcile it before it is used

Cause: the test's third block leaves a token unanswered (all 4 TRIES return
`Failed::NotKnown`), which the gate now correctly quarantines. Its fourth
block then reuses the same directory for an `Shown::Again` retransmit of that
same token, which the gate refuses before the exit is asked. That is the
contract the card asks for, not a defect in the gate.

Fix (test adjusted, not weakened): the fourth block now (a) asserts the
quarantine refusal and that only `GET /v1/terms` was asked, then (b)
reconciles the claim by hand (`policy.reconcile(id, false)`), persists the
decision via `Kept::keep_policy`, and only then asserts the original
upstream expectation — `the same again asks for new tokens`, nothing kept.
The upstream assertion and its coverage are preserved behind the new gate.

### 2. Compile warnings cleared

- `shim/src/shop.rs:45` — `MintPolicy` moved into the test module's imports;
  `Protocol` likewise (it is used by the namespace test only).
- `shim/src/channel.rs:39` — the tollgate import was only used by the test
  `payer_at` helper; moved into `#[cfg(test)] mod tests`.

`cargo test --no-run` finishes with no warnings for the lib target.

### 3. Namespace bug fixed at the seam

`Gate::reserve` hardcoded `protocol: Protocol::Fips` in the intent. That
would have made a policy constructed for `Protocol::Tollgate` reserve claims
under a fips claim id, breaking ADR §2 namespace isolation at the seam even
though the policy-layer tests were green. Added `TollgatePolicy::protocol()`
and used it. Pinned by the new test
`shop::tests::a_claim_at_the_seam_is_held_in_the_policys_own_namespace`,
which buys through a `Protocol::Tollgate` policy and asserts the claim id
starts with `Tollgate:`.

### 4. Two seam tests added (both pass)

- `a_claim_at_the_seam_is_held_in_the_policys_own_namespace`
- `what_the_seam_decided_is_read_back_by_the_next_run` — a fresh `Shop` over
  the same directory reads the kept policy back (`Kept::load_policy`), still
  holds the claim as `Succeeded`, and an `Shown::Again` retransmit reopens
  the claim and settles it again. This is the crash/reopen regression at the
  seam and also exercises `TollgatePolicy::reopen`.

### 5. Misleading comment corrected

The seam comment said the gate runs "before anything is asked of the exit".
It does not: the terms are read first (the mint set to check is in them).
Rewritten to say exactly where it runs and what a refusal means: no order,
no token, nothing kept.

### 6. ADR updated in the same change

`docs/adr/001-tollgate-policy.md`: status Proposed -> Implemented (F2G-3);
new *Implementation (F2G-3)* section covering gate placement, the in-call
retransmit loop vs the no-automatic-resend rule, the token digest as Y
surrogate, namespaces, persistence reuse of `Kept`, migration compatibility,
and known limits (no reconcile UI yet; engine constructs `MintPolicy::Any`).

## Test evidence

Exact command, from the worktree:

    cd /home/c08r4d0r/worktrees/f2g3-policy/shim && cargo test

Result (full text: `evidence/f2g3/full-test.txt`):

    test result: FAILED. 391 passed; 1 failed; 22 ignored; 0 measured; 0 filtered out; finished in 83.08s

The one failure is `exit::tests::fips_carries_ipv4_in_ipv6_between_nodes`,
pre-existing and unrelated. Re-run alone on the untouched baseline worktree
(`/home/c08r4d0r/worktrees/t_40354552`, HEAD 867a1cb, no changes of mine):

    cargo test --lib exit::tests::fips_carries_ipv4_in_ipv6_between_nodes
    test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 measured; 377 filtered out; finished in 30.62s

It fails identically there (host ACL `peers.deny=ALL` -> "no transport
available"), so it is not introduced by this change. Per the manager's
standing instruction on this card, no turns were spent on it.

Targeted suites:

    cargo test --lib shop::      -> 31 passed; 0 failed (includes 8 seam tests)
    cargo test --lib tollgate::  -> 28 passed; 0 failed (the F2G-2 RED set, all green)

## Coverage

`cargo llvm-cov --summary-only --ignore-run-fail`, full output in
`evidence/f2g3/coverage-summary.txt`. `--ignore-run-fail` is used because the
pre-existing exit ACL test would otherwise abort the coverage run; the
per-module figures are the gate this repo uses (docs/coverage-plan.md §2:
a new module is accepted at >=80% line coverage on that module alone).

    tollgate.rs   618 lines,  60 missed -> 90.29% lines, 93.28% regions, 89.47% functions
    shop.rs      2564 lines, 116 missed -> 95.48% lines, 95.54% regions, 92.70% functions
    crate TOTAL 26783 lines, 5115 missed -> 80.90% lines, 81.97% regions

Both modules this change touches are above the >=80% line gate, and the crate
total (80.90%) is above the recorded baseline 80.43%.

## What is deliberately not in this PR

- No merge. The operator's constraint is PR only.
- No UI for reconciliation (F2G-4, card t_cc8697ce).
- No configured mint allowlist in `engine.rs` (product decision for F2G-4).
- No QEMU/physical-router evidence here: that is E2E-1 (card t_693d8f5d),
  which is blocked on the t440 venue being powered back onto the mesh, not on
  this card's code.
