# F2G-4 Progress Log

## 2026-12-29 06:50 — Run #87 (worker-tollgate)

### Completed

1. **Translations fix** — Added missing `buyer_join_then_use` and `buyer_join_failed` to all 11 locale files. All 892 strings now present, 0 errors.

2. **Rust tests** — 403 passed, 1 pre-existing failure (`exit::tests::fips_carries_ipv4_in_ipv6_between_nodes`). No regression.

3. **Coverage** — 82.21% total (>=80% required), shop.rs 95.62%, tollgate.rs 93.20%. Exceeds F2G-3 baseline.

4. **Kotlin tests** — BuyerModelTest exists with 24 tests. JVM test deps in build.gradle.kts. Tests cover terms, budget, claims, grants, decisions.

5. **Evidence** — REPORT.md and PROGRESS.md created.

### Commits

- `fa0cd22` fix(f2g4): add missing buyer_join_then_use and buyer_join_failed strings to all 11 locales

### Blocked

- **QEMU x86_64 UI exercise**: x280 has no /dev/kvm; t440 off fips mesh. Recorded as blocked per manager directive.

### Ready for PR

Branch pr/f2g4-buyer-ui ready to push. PR #5 exists (draft). Will push and flip ready-for-review.

---
