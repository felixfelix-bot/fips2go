# F2G-2 progress log

Status: complete for specification phase. Implementation is F2G-3.

## Done (verified)

- **ADR-001** (`docs/adr/001-tollgate-policy.md`): full specification of
  `TollgatePolicy` at the shop/Purse.send seam. 10 sections covering
  immutable intent, namespace isolation, mint allowlist, per-proof claim
  keyed by `(canonical_mint, y)`, budget reservation with unresolved-
  exposure accounting, quarantine with manual reconciliation, terminal
  states, clock-rollback fail-closed, explicit no-channel default.
  CAP_SAT code-vs-doc discrepancy resolved: both say 100,000 sat.

- **RED tests** (`shim/src/tollgate.rs`): 28 tests defining the contract.
  26 fail with `not implemented: F2G-3`. 2 trivially pass (no-op
  assertions on stub types). Tests compile against stub types so F2G-3
  turns them green without test changes.

- **Test evidence**:
  - Baseline (main): 355 passed, 1 failed (pre-existing), 22 ignored
  - After change (skip tollgate): 355 passed, 1 failed, 22 ignored, 28 filtered
  - `cargo test --lib tollgate`: 2 passed, 26 failed, 378 filtered
  - RED failure count: 26 panics at `src/tollgate.rs` with `not implemented: F2G-3`

- **Non-goals documented**: no implementation, no UI, no shop/wallet
  integration, no channels, no migration of existing records.

## Remaining for F2G-3

- Implement `TollgatePolicy` logic (replace `unimplemented!("F2G-3")`).
- Integrate into `shop.rs` before `Purse::send`.
- Persistence for claim store (must not duplicate wallet store).
- >=80% coverage on new module.
- Crash/reopen/concurrent/retry regression suite.
