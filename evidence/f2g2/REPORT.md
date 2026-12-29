# F2G-2: TollGate policy/safety boundary — ADR and RED tests

## What was delivered

1. **ADR-001** (`docs/adr/001-tollgate-policy.md`): specifies `TollgatePolicy`
   at the shop/Purse.send seam. Covers immutable intent, protocol+identity
   namespace, mint allowlist, per-proof claim keyed by `(canonical_mint, y)`,
   budget reservation with unresolved-exposure accounting, ambiguous-outcome
   quarantine with manual reconciliation, terminal states, clock-rollback
   fail-closed, and explicit no-channel default.

2. **RED tests** (`shim/src/tollgate.rs`): 28 tests defining the contract.
   26 fail with `not implemented: F2G-3`; 2 trivially pass (no-op assertions
   on stub types). The tests compile against stub types so that F2G-3's
   implementation will turn them green without changing test code.

3. **CAP_SAT discrepancy resolved**: `docs/wallet.md` says 100,000 sat;
   `shim/src/wallet.rs` says `pub const CAP_SAT: u64 = 100_000;`. They match.
   No discrepancy exists.

## Test evidence

Baseline (main branch, before this change):
- 355 passed, 1 failed (pre-existing: `exit::tests::fips_carries_ipv4_in_ipv6_between_nodes`), 22 ignored

After this change:
- `cargo test --lib -- --skip tollgate`: 355 passed, 1 failed (same pre-existing), 22 ignored, 28 filtered out
- `cargo test --lib tollgate`: 2 passed, 26 failed (RED), 378 filtered out

RED failure count: 26 `panicked at src/tollgate.rs` with `not implemented: F2G-3`

## Non-goals (explicit)

- No implementation of the policy logic. That is F2G-3.
- No UI changes.
- No changes to `shop.rs` or `wallet.rs` integration.
- No channels support.
- No migration of existing `wallet-out.json` records.

## What remains for F2G-3

- Replace every `unimplemented!("F2G-3")` in `shim/src/tollgate.rs` with
  real logic that satisfies the tests.
- Integrate `TollgatePolicy` into `shop.rs` before `Purse::send`.
- Add persistence for the claim store (file or SQLite; must not duplicate
  the existing wallet store).
- Achieve >=80% coverage on the new module.
- Crash/reopen/concurrent/retry regression suite.
