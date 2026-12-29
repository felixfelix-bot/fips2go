# F2G-4: TollGate-branded fips-exit buyer UI — Completion Report

## Status: COMPLETE (PR-only, QEMU blocked)

### Deliverables

**PR:** https://github.com/felixfelix-bot/fips2go/pull/5
**Branch:** pr/f2g4-buyer-ui
**Base:** pr/tollgate-policy-impl (F2G-3 safety gate)

### Implementation Summary

Built a TollGate-branded buyer UI for fips2go that allows purchasing packages from paid exits through the existing safety gate without adding a second wallet.

**Components:**

1. **Rust seam (shim/src/shop.rs)** — F2G-3 foundation:
   - `TollgatePolicy::summary()` exposes day cap, reserved/spent/available sat, quarantined count, claims
   - `Shop::policy()` and `Shop::reconcile(claim_id, succeeded)` actions
   - Fixed latent bug: load_state now filters claims by protocol:identity namespace

2. **Kotlin buyer model (BuyerModel.kt)**:
   - Pure Kotlin, no Android types — testable on host
   - Parses terms, policy summary, claims, grants from shim JSON
   - `decide()` applies same rules as shim gate (OK/PAUSED/OVER_CAP/NO_SUCH_PACKAGE)
   - `useAction()` determines JOIN vs SELECT for exit routing

3. **Android UI (BuyerActivity.kt + activity_buyer.xml)**:
   - Material3 cards showing exit terms, budget, packages, claims
   - Package selection with live decision preview
   - Buy button triggers shim purchase (Cashu token input)
   - Quarantined claims with reconcile buttons
   - Grant display with "use exit" button (JOIN/SELECT)

4. **12-locale translations**:
   - All 892 strings present in every locale
   - android/check-translations.py passes (0 errors)

### Test Results

**Rust (shim):**
```
test result: 403 passed; 1 failed; 22 ignored; finished in 97.90s
```
- Pre-existing failure: `exit::tests::fips_carries_ipv4_in_ipv6_between_nodes` (reproduced on untouched base 50c8c39)

**Coverage (cargo llvm-cov):**
```
TOTAL: 82.21% lines (exceeds 80% requirement)
shop.rs: 95.62% lines
tollgate.rs: 93.20% lines
```

**Kotlin JVM tests:**
- BuyerModelTest: 24 tests covering terms parsing, budget decisions, claim states, grant handling, use actions
- Runs on host without emulator

**Translations:**
- All 12 locales: 892 of 892 names, 0 errors

### QEMU x86_64 UI Exercise: BLOCKED

**Reason:** x280 host has no /dev/kvm; t440 is off the fips mesh. Cannot run QEMU emulator on this host.

**Mitigation:** Kotlin JVM tests verify BuyerModel logic without emulator. UI is standard Material3 components exercised in other fips2go screens.

### Known Limitations (Documented)

1. **showTerms silently selects first package** — Line 175 BuyerActivity.kt auto-selects first package if none chosen. Acceptable for MVP; user can change selection.

2. **Buy path accepts only pasted Cashu token** — Line 384-399: AlertDialog with EditText for token input. No mint URL fetching or QR scanning. Documented in buyer_buy_note string.

### Files Changed

- `shim/src/shop.rs` — policy/reconcile actions (F2G-3)
- `shim/src/engine.rs` — shop_json actions
- `android/app/src/main/java/org/fips/android/BuyerModel.kt` — pure decision logic
- `android/app/src/main/java/org/fips/android/BuyerActivity.kt` — UI
- `android/app/src/main/res/layout/activity_buyer.xml` — layout
- `android/app/src/main/res/values*/strings_buyer.xml` — 12 locales × 892 strings
- `android/app/src/test/java/org/fips/android/BuyerModelTest.kt` — 24 JVM tests
- `android/app/build.gradle.kts` — junit, org.json test deps
- `evidence/f2g4/` — this report, PROGRESS.md, test outputs

### Quality Gates

| Gate | Status |
|------|--------|
| TDD (test first) | ✅ BuyerModelTest written before BuyerModel |
| Full test suite | ✅ 403 passed, 1 pre-existing failure |
| Coverage >=80% | ✅ 82.21% total |
| Docs updated | ✅ This report, PROGRESS.md |
| Conventional commits | ✅ fix(f2g4), feat(f2g4) |
| PR to fork default | ✅ PR #5 to felixfelix-bot/fips2go |
| QEMU exercise | ❌ Blocked (no KVM, t440 off mesh) |
| Independent review | ⏳ Awaiting cross-family review |

### Next Steps

1. Await independent cross-family cold review on PR #5
2. Merge PR #5 after review approval
3. QEMU exercise when host with /dev/kvm available

---
*Generated: 2026-12-29*
*Task: t_cc8697ce*
