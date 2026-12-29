# F2G-3: Hardened package-purchase safety gate in fips2go

PR: https://github.com/felixfelix-bot/fips2go/pull/4
Branch: pr/tollgate-policy-impl (stacked on PR #3, base pr/tollgate-policy-adr)
Repo: felixfelix-bot/fips2go (fork only; nothing opened to fr34aky or jmcorgan)

## What this implements

ADR-001 (`docs/adr/001-tollgate-policy.md`) at the shop/Purse.send seam:

- Immutable `Intent` (value type, no setters) constructed before any token is
  asked for.
- Protocol + identity namespace: claim ids are `Protocol:identity:mint:y`, so
  two npubs, and fips vs tollgate, never share a claim or a budget.
- Mint allowlist on canonical spellings (`canonical_mint`, `mint_set`).
- Durable per-proof claim keyed by `(canonical_mint, y)`. The app holds whole
  tokens, not individual proofs, so `y` is the token's sha256 digest
  (`crate::tokens::token_id`) as the durable surrogate for the Y values in it.
- Daily per-namespace budget with unresolved exposure counted as spent.
- Ambiguous outcome -> `Unknown` (quarantine). Never retried automatically;
  only `reconcile(claim_id, succeeded)` moves it.
- Terminal states (`Succeeded` / `Failed` / `Expired`) release or convert the
  reservation; `Unknown` never expires by itself.
- Clock rollback is refused, fail-closed.
- Channel purchases refused (`PolicyError::ChannelNotPermitted`): packages
  only, channels stay disabled until a separate approval.
- No second wallet store: policy state is kept inside the existing `Kept`
  record for the exit (`Kept::keep_policy` / `Kept::load_policy`), as a
  `policy` JSON string beside the wallet's orders, keys and reports.

## Where the gate sits

`Shop::buy_giving` builds a `Gate` for a token purchase after the terms are
read and the shown price checked, and before `plan()` asks the exit for
tokens / `buy_with_token()` sends the order. `Gate::reserve` calls
`TollgatePolicy::reserve`; the result of `buy_with_token` then drives
`settled` (answered), `ambiguous` (waiting) or `released` (refused, token
untouched). Invoice and on-chain purchases hold no claim.

The in-call retransmit loop in `buy_with_token` is unchanged: it resends the
same token within one purchase, which is idempotent on the exit. The policy
forbids a new purchase call for a proof whose outcome is unknown, not a retry
inside one purchase.

## Evidence

Full suite, from the worktree:

    cd /home/c08r4d0r/worktrees/f2g3-policy/shim && cargo test
    test result: FAILED. 391 passed; 1 failed; 22 ignored; 0 measured; 0 filtered out; finished in 83.08s

The single failure is `exit::tests::fips_carries_ipv4_in_ipv6_between_nodes`,
pre-existing on this host (Ansible-managed `/etc/fips/peers.deny` = ALL), and
reproduced alone on the untouched baseline worktree at 867a1cb:

    cargo test --lib exit::tests::fips_carries_ipv4_in_ipv6_between_nodes
    test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 measured; 377 filtered out

Targeted suites, all green:

    cargo test --lib tollgate::  -> 28 passed; 0 failed  (the whole F2G-2 RED set)
    cargo test --lib shop::      -> 31 passed; 0 failed  (includes 8 seam tests)

Coverage (`cargo llvm-cov --summary-only --ignore-run-fail`):

    tollgate.rs  90.29% lines
    shop.rs      95.48% lines
    crate TOTAL  80.90% lines  (baseline 80.43%)

Files: `evidence/f2g3/full-test.txt`, `evidence/f2g3/coverage-summary.txt`,
`evidence/f2g3/PROGRESS.md`.

## Regression coverage for the required crash/reopen/retry cases

- crash / reopen: `what_the_seam_decided_is_read_back_by_the_next_run` — a
  fresh `Shop` over the same directory loads the kept policy, still holds the
  claim as `Succeeded`, and an `Shown::Again` retransmit reopens and settles
  it. `state_json` / `load_state` round-trips are asserted in three seam
  tests and in the F2G-2 policy tests.
- concurrent: `a_key_is_asked_for_once_by_calls_at_once` (pre-existing) still
  passes with the gate in the path.
- retry: `a_quarantined_token_is_not_sent_again_by_the_seam` — after an
  ambiguous outcome the same token is refused and the exit is asked for
  nothing but its terms; the quarantine survives a reload and still counts
  against the day's budget.
- no automatic resend of an ambiguous proof:
  `tollgate::tests::no_automatic_retry_on_unknown`,
  `quarantined_claim_blocks_new_send_with_same_proof`, plus the seam test
  above and the reconciled branch of
  `what_is_kept_for_tokens_goes_where_the_token_is_untouched`.

## One pre-existing test was adjusted, not weakened

`what_is_kept_for_tokens_goes_where_the_token_is_untouched` reused a directory
in which a token had just been left unanswered to exercise an
`Shown::Again` retransmit. The gate now (correctly) refuses that before the
exit is asked. The test now asserts the refusal, reconciles the claim by
hand, and then asserts the original upstream expectation unchanged
(`the same again asks for new tokens`, nothing kept).

## Migration compatibility

The `policy` key is additive. A `Kept` file written before this change has no
`policy` key: `load_policy` returns false and the policy stays fresh, leaving
existing orders, keys, reports and the wallet's own `wallet-out.json`
untouched. Older code ignores the key. `load_state` returns false on
unparseable state and changes nothing, so a corrupt policy record cannot
silently empty the claim store.

## Deliberately not in this PR

- No merge (operator constraint: PR only).
- No reconciliation UI — F2G-4 (card t_cc8697ce). Until then a quarantined
  token stays quarantined, the fail-closed default.
- No configured mint allowlist in `engine.rs` — it constructs
  `MintPolicy::Any` today; the allowlist contract is implemented and tested
  at the seam. Wiring a configured list is an F2G-4 product decision.
- No QEMU / physical-router evidence — that is E2E-1 (card t_693d8f5d),
  blocked on the t440 venue, not on this card's code.

## Independent review

Cross-family cold review is requested on PR #4 (not yet obtained at the time
of this report; PR is marked ready for review, not merged).
