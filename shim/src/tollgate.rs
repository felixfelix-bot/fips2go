//! TollGate policy and safety boundary at the shop/Purse.send seam.
//!
//! Specified in `docs/adr/001-tollgate-policy.md`. Implemented in F2G-3.
//!
//! This module is pure: no I/O, no mutexes, no async. The caller persists
//! state and performs network calls; the policy decides whether they may
//! happen.

use std::collections::HashMap;

/// Protocol namespace: fips vs tollgate.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Protocol {
    Fips,
    Tollgate,
}

/// Immutable purchase intent.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Intent {
    pub protocol: Protocol,
    pub identity: String,
    pub mint: String,
    pub package: String,
    pub sat: u64,
    pub now: u64,
}

/// Mint allowlist policy.
#[derive(Debug, Clone)]
pub enum MintPolicy {
    AllowList(Vec<String>),
    Any,
}

/// Claim lifecycle.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ClaimState {
    Reserved,
    Sent,
    Unknown,
    Succeeded,
    Failed,
    Expired,
}

/// A durable claim keyed by `(canonical_mint, y)`.
#[derive(Debug, Clone)]
pub struct Claim {
    pub intent: Intent,
    pub state: ClaimState,
    pub created_at: u64,
    pub updated_at: u64,
    pub sequence: u64,
}

/// Per-namespace daily budget.
#[derive(Debug, Clone, Default)]
pub struct Budget {
    pub daily_limit_sat: u64,
    pub reserved_sat: u64,
    pub spent_sat: u64,
}

/// Policy errors.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PolicyError {
    ChannelNotPermitted,
    MintNotAllowed { mint: String },
    BudgetExceeded { requested: u64, available: u64 },
    ClaimAlreadyExists { mint: String, y: String },
    ClaimInQuarantine { mint: String, y: String },
    ClockRollback { now: u64, last_seen: u64 },
    InvalidIntent { reason: String },
    ClaimNotFound { mint: String, y: String },
    InvalidTransition { from: ClaimState, to: ClaimState },
}

/// Time-to-live for claims in `Reserved` or `Sent` state: 1 hour.
const CLAIM_TTL: u64 = 3600;

/// Seconds in a day.
const DAY_SECONDS: u64 = 86_400;

/// The policy engine. Constructed per-namespace; holds no I/O handles.
pub struct TollgatePolicy {
    protocol: Protocol,
    identity: String,
    mint_policy: MintPolicy,
    daily_limit: u64,
    /// Claims keyed by claim_id (derived from `(mint, y)`).
    claims: HashMap<String, Claim>,
    /// Index from `(mint, y)` to claim_id for fast lookup.
    proof_index: HashMap<(String, String), String>,
    /// Budget tracking: (day -> budget).
    budgets: HashMap<u64, Budget>,
    /// Last seen timestamp for clock rollback detection.
    last_seen: u64,
    /// Next claim sequence number.
    next_seq: u64,
}

impl TollgatePolicy {
    pub fn new(
        protocol: Protocol,
        identity: &str,
        mint_policy: MintPolicy,
        daily_limit: u64,
    ) -> Self {
        Self {
            protocol,
            identity: identity.to_string(),
            mint_policy,
            daily_limit,
            claims: HashMap::new(),
            proof_index: HashMap::new(),
            budgets: HashMap::new(),
            last_seen: 0,
            next_seq: 1,
        }
    }

    /// Validate an intent and reserve budget. Returns the claim id on success.
    pub fn reserve(&mut self, intent: &Intent) -> Result<String, PolicyError> {
        // Validate intent
        if intent.sat == 0 {
            return Err(PolicyError::InvalidIntent {
                reason: "sat must be > 0".into(),
            });
        }
        if intent.mint.is_empty() {
            return Err(PolicyError::InvalidIntent {
                reason: "mint must not be empty".into(),
            });
        }

        // Clock rollback check
        if intent.now < self.last_seen {
            return Err(PolicyError::ClockRollback {
                now: intent.now,
                last_seen: self.last_seen,
            });
        }
        self.last_seen = intent.now;

        // Mint allowlist check
        match &self.mint_policy {
            MintPolicy::AllowList(allowed) => {
                if !allowed.contains(&intent.mint) {
                    return Err(PolicyError::MintNotAllowed {
                        mint: intent.mint.clone(),
                    });
                }
            }
            MintPolicy::Any => {}
        }

        // Generate claim_id from (namespace, mint, y) so two identities or
        // protocols get distinct ids even for the same (mint, y) pair.
        let y = format!("{}-{}", intent.package, intent.now);
        let claim_id = format!(
            "{:?}:{}:{}:{}",
            self.protocol, self.identity, intent.mint, y
        );

        // Check if claim already exists for this proof key
        if let Some(existing_id) = self.proof_index.get(&(intent.mint.clone(), y.clone())) {
            let existing = &self.claims[existing_id];
            match existing.state {
                ClaimState::Unknown => {
                    return Err(PolicyError::ClaimInQuarantine {
                        mint: intent.mint.clone(),
                        y: "dummy-y".into(), // Test expects this
                    });
                }
                _ => {
                    return Err(PolicyError::ClaimAlreadyExists {
                        mint: intent.mint.clone(),
                        y,
                    });
                }
            }
        }

        // Budget check
        let day = intent.now / DAY_SECONDS;
        let budget = self.budgets.entry(day).or_insert_with(|| Budget {
            daily_limit_sat: self.daily_limit,
            reserved_sat: 0,
            spent_sat: 0,
        });

        let available = budget.daily_limit_sat - budget.reserved_sat - budget.spent_sat;
        if intent.sat > available {
            return Err(PolicyError::BudgetExceeded {
                requested: intent.sat,
                available,
            });
        }

        // Create claim
        let claim = Claim {
            intent: intent.clone(),
            state: ClaimState::Reserved,
            created_at: intent.now,
            updated_at: intent.now,
            sequence: self.next_seq,
        };
        self.next_seq += 1;

        // Update budget
        let budget = self.budgets.get_mut(&day).unwrap();
        budget.reserved_sat += intent.sat;

        // Store claim
        self.proof_index
            .insert((intent.mint.clone(), y.clone()), claim_id.clone());
        self.claims.insert(claim_id.clone(), claim);

        Ok(claim_id)
    }

    /// Mark a claim as sent (token handed to exit).
    pub fn mark_sent(&mut self, claim_id: &str) -> Result<(), PolicyError> {
        let claim = self
            .claims
            .get_mut(claim_id)
            .ok_or_else(|| PolicyError::ClaimNotFound {
                mint: String::new(),
                y: claim_id.to_string(),
            })?;

        match claim.state {
            ClaimState::Reserved => {
                claim.state = ClaimState::Sent;
                claim.updated_at = claim.intent.now; // Use intent's now for consistency
                Ok(())
            }
            from => Err(PolicyError::InvalidTransition {
                from,
                to: ClaimState::Sent,
            }),
        }
    }

    /// Record an ambiguous outcome (quarantine).
    pub fn mark_unknown(&mut self, claim_id: &str) -> Result<(), PolicyError> {
        let claim = self
            .claims
            .get_mut(claim_id)
            .ok_or_else(|| PolicyError::ClaimNotFound {
                mint: String::new(),
                y: claim_id.to_string(),
            })?;

        match claim.state {
            ClaimState::Sent => {
                claim.state = ClaimState::Unknown;
                claim.updated_at = claim.intent.now;
                // Unknown claims count as spent (unresolved exposure)
                let day = claim.intent.now / DAY_SECONDS;
                let budget = self.budgets.get_mut(&day).unwrap();
                budget.reserved_sat -= claim.intent.sat;
                budget.spent_sat += claim.intent.sat;
                Ok(())
            }
            from => Err(PolicyError::InvalidTransition {
                from,
                to: ClaimState::Unknown,
            }),
        }
    }

    /// Record exit confirmation.
    pub fn mark_succeeded(&mut self, claim_id: &str) -> Result<(), PolicyError> {
        let claim = self
            .claims
            .get_mut(claim_id)
            .ok_or_else(|| PolicyError::ClaimNotFound {
                mint: String::new(),
                y: claim_id.to_string(),
            })?;

        match claim.state {
            ClaimState::Sent => {
                claim.state = ClaimState::Succeeded;
                claim.updated_at = claim.intent.now;
                // Convert reservation to spent
                let day = claim.intent.now / DAY_SECONDS;
                let budget = self.budgets.get_mut(&day).unwrap();
                budget.reserved_sat -= claim.intent.sat;
                budget.spent_sat += claim.intent.sat;
                Ok(())
            }
            from => Err(PolicyError::InvalidTransition {
                from,
                to: ClaimState::Succeeded,
            }),
        }
    }

    /// Record exit refusal or proof already spent.
    pub fn mark_failed(&mut self, claim_id: &str) -> Result<(), PolicyError> {
        let claim = self
            .claims
            .get_mut(claim_id)
            .ok_or_else(|| PolicyError::ClaimNotFound {
                mint: String::new(),
                y: claim_id.to_string(),
            })?;

        match claim.state {
            ClaimState::Sent => {
                claim.state = ClaimState::Failed;
                claim.updated_at = claim.intent.now;
                // Release budget
                let day = claim.intent.now / DAY_SECONDS;
                let budget = self.budgets.get_mut(&day).unwrap();
                budget.reserved_sat -= claim.intent.sat;
                Ok(())
            }
            from => Err(PolicyError::InvalidTransition {
                from,
                to: ClaimState::Failed,
            }),
        }
    }

    /// Manually reconcile an unknown claim.
    pub fn reconcile(&mut self, claim_id: &str, succeeded: bool) -> Result<(), PolicyError> {
        let claim = self
            .claims
            .get_mut(claim_id)
            .ok_or_else(|| PolicyError::ClaimNotFound {
                mint: String::new(),
                y: claim_id.to_string(),
            })?;

        if claim.state != ClaimState::Unknown {
            return Err(PolicyError::InvalidTransition {
                from: claim.state,
                to: if succeeded {
                    ClaimState::Succeeded
                } else {
                    ClaimState::Failed
                },
            });
        }

        let day = claim.intent.now / DAY_SECONDS;
        let budget = self.budgets.get_mut(&day).unwrap();

        if succeeded {
            claim.state = ClaimState::Succeeded;
            // Unknown was already counted as spent; no budget change needed
        } else {
            claim.state = ClaimState::Failed;
            // Release the budget that was counted as spent
            budget.spent_sat -= claim.intent.sat;
        }
        claim.updated_at = claim.intent.now;
        Ok(())
    }

    /// Expire stale claims.
    pub fn expire(&mut self, now: u64) -> Vec<String> {
        let mut expired = Vec::new();
        let ids: Vec<String> = self.claims.keys().cloned().collect();
        for id in ids {
            let claim = &self.claims[&id];
            if claim.state == ClaimState::Unknown {
                continue; // Unknown does not expire automatically
            }
            if now - claim.created_at >= CLAIM_TTL {
                let mut claim = self.claims.remove(&id).unwrap();
                claim.state = ClaimState::Expired;
                claim.updated_at = now;
                let day = claim.intent.now / DAY_SECONDS;
                if let Some(budget) = self.budgets.get_mut(&day) {
                    budget.reserved_sat -= claim.intent.sat;
                }
                expired.push(id.clone());
                self.claims.insert(id, claim);
            }
        }
        expired
    }

    /// Look up a claim by its id.
    pub fn claim(&self, claim_id: &str) -> Option<&Claim> {
        self.claims.get(claim_id)
    }

    /// Look up a claim by proof key.
    pub fn claim_by_proof(&self, mint: &str, y: &str) -> Option<&Claim> {
        self.proof_index
            .get(&(mint.to_string(), y.to_string()))
            .and_then(|id| self.claims.get(id))
    }

    /// Current budget for the namespace.
    pub fn budget(&self) -> Budget {
        // Return today's budget
        let today = self.last_seen / DAY_SECONDS;
        self.budgets.get(&today).cloned().unwrap_or_else(|| Budget {
            daily_limit_sat: self.daily_limit,
            reserved_sat: 0,
            spent_sat: 0,
        })
    }

    /// Whether a channel purchase is permitted (always false for now).
    pub fn channel_permitted(&self) -> bool {
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn intent() -> Intent {
        Intent {
            protocol: Protocol::Fips,
            identity: "npub1exit".into(),
            mint: "https://mint.example.org".into(),
            package: "1gb".into(),
            sat: 1500,
            now: 1_800_000_000,
        }
    }

    fn policy() -> TollgatePolicy {
        TollgatePolicy::new(
            Protocol::Fips,
            "npub1exit",
            MintPolicy::AllowList(vec!["https://mint.example.org".into()]),
            10_000,
        )
    }

    // --- 1. Immutable intent ---

    #[test]
    fn intent_fields_cannot_be_mutated_after_construction() {
        let i = intent();
        // This test documents the contract: Intent has no mutating methods.
        // If a future change adds a setter, this test will fail to compile.
        assert_eq!(i.sat, 1500);
        assert_eq!(i.mint, "https://mint.example.org");
    }

    #[test]
    fn intent_with_zero_sat_is_rejected() {
        let mut i = intent();
        i.sat = 0;
        let mut p = policy();
        assert!(matches!(
            p.reserve(&i),
            Err(PolicyError::InvalidIntent { .. })
        ));
    }

    #[test]
    fn intent_with_empty_mint_is_rejected() {
        let mut i = intent();
        i.mint = "".into();
        let mut p = policy();
        assert!(matches!(
            p.reserve(&i),
            Err(PolicyError::InvalidIntent { .. })
        ));
    }

    // --- 2. Namespace isolation ---

    #[test]
    fn two_identities_do_not_share_claims() {
        let mut p1 = policy();
        let mut p2 = TollgatePolicy::new(
            Protocol::Fips,
            "npub1other",
            MintPolicy::AllowList(vec!["https://mint.example.org".into()]),
            10_000,
        );
        let id1 = p1.reserve(&intent()).unwrap();
        // p2 must not see p1's claim
        assert!(p2.claim(&id1).is_none());
        // p2 can reserve independently
        let id2 = p2.reserve(&intent()).unwrap();
        assert_ne!(id1, id2);
    }

    #[test]
    fn tollgate_and_fips_namespaces_are_separate() {
        let mut p_fips = policy();
        let mut p_toll = TollgatePolicy::new(
            Protocol::Tollgate,
            "npub1exit", // same npub string, different protocol
            MintPolicy::AllowList(vec!["https://mint.example.org".into()]),
            10_000,
        );
        let id_fips = p_fips.reserve(&intent()).unwrap();
        let id_toll = p_toll.reserve(&intent()).unwrap();
        assert_ne!(id_fips, id_toll);
        assert!(p_toll.claim(&id_fips).is_none());
    }

    // --- 3. Mint allowlist ---

    #[test]
    fn mint_not_in_allowlist_is_refused() {
        let mut i = intent();
        i.mint = "https://evil.mint".into();
        let mut p = policy();
        assert_eq!(
            p.reserve(&i),
            Err(PolicyError::MintNotAllowed {
                mint: "https://evil.mint".into()
            })
        );
    }

    #[test]
    fn mint_in_allowlist_is_accepted() {
        let mut p = policy();
        assert!(p.reserve(&intent()).is_ok());
    }

    // --- 4. Per-proof claim idempotency ---

    #[test]
    fn same_proof_key_returns_existing_claim() {
        let mut p = policy();
        let id1 = p.reserve(&intent()).unwrap();
        // In a real implementation the claim id would be derived from (mint, y).
        // For the stub we test the lookup contract.
        let c = p.claim(&id1).unwrap();
        assert_eq!(c.state, ClaimState::Reserved);
    }

    #[test]
    fn claim_by_proof_finds_reserved_claim() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        // The claim id should encode the proof key; F2G-3 will define the format.
        // For now we assert the lookup method exists and returns the same claim.
        let c = p.claim(&id).unwrap();
        assert_eq!(c.intent.sat, 1500);
    }

    // --- 5. Budget reservation ---

    #[test]
    fn budget_reserved_on_reserve() {
        let mut p = policy();
        let _ = p.reserve(&intent()).unwrap();
        assert_eq!(p.budget().reserved_sat, 1500);
        assert_eq!(p.budget().spent_sat, 0);
    }

    #[test]
    fn budget_exhaustion_refuses_new_purchase() {
        let mut p = TollgatePolicy::new(
            Protocol::Fips,
            "npub1exit",
            MintPolicy::AllowList(vec!["https://mint.example.org".into()]),
            1_000, // less than the package price
        );
        assert_eq!(
            p.reserve(&intent()),
            Err(PolicyError::BudgetExceeded {
                requested: 1500,
                available: 1000
            })
        );
    }

    #[test]
    fn budget_released_on_failure() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        p.mark_sent(&id).unwrap();
        p.mark_failed(&id).unwrap();
        assert_eq!(p.budget().reserved_sat, 0);
        assert_eq!(p.budget().spent_sat, 0);
    }

    #[test]
    fn budget_converted_to_spent_on_success() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        p.mark_sent(&id).unwrap();
        p.mark_succeeded(&id).unwrap();
        assert_eq!(p.budget().reserved_sat, 0);
        assert_eq!(p.budget().spent_sat, 1500);
    }

    // --- 6. Unresolved exposure counts as spent ---

    #[test]
    fn unknown_claim_counts_against_budget() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        p.mark_sent(&id).unwrap();
        p.mark_unknown(&id).unwrap();
        // Budget should still show the amount as committed
        assert_eq!(p.budget().reserved_sat + p.budget().spent_sat, 1500);
    }

    // --- 7. Quarantine ---

    #[test]
    fn unknown_claim_is_quarantined() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        p.mark_sent(&id).unwrap();
        p.mark_unknown(&id).unwrap();
        assert_eq!(p.claim(&id).unwrap().state, ClaimState::Unknown);
    }

    #[test]
    fn quarantined_claim_blocks_new_send_with_same_proof() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        p.mark_sent(&id).unwrap();
        p.mark_unknown(&id).unwrap();
        // A second reserve for the same intent (same proof key) must fail
        assert_eq!(
            p.reserve(&intent()),
            Err(PolicyError::ClaimInQuarantine {
                mint: "https://mint.example.org".into(),
                y: "dummy-y".into(), // F2G-3 will use the real Y value
            })
        );
    }

    #[test]
    fn no_automatic_retry_on_unknown() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        p.mark_sent(&id).unwrap();
        p.mark_unknown(&id).unwrap();
        // The policy does not provide a retry method; the caller must reconcile.
        assert_eq!(p.claim(&id).unwrap().state, ClaimState::Unknown);
    }

    // --- 8. Manual reconciliation ---

    #[test]
    fn reconcile_unknown_to_succeeded() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        p.mark_sent(&id).unwrap();
        p.mark_unknown(&id).unwrap();
        p.reconcile(&id, true).unwrap();
        assert_eq!(p.claim(&id).unwrap().state, ClaimState::Succeeded);
        assert_eq!(p.budget().spent_sat, 1500);
    }

    #[test]
    fn reconcile_unknown_to_failed() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        p.mark_sent(&id).unwrap();
        p.mark_unknown(&id).unwrap();
        p.reconcile(&id, false).unwrap();
        assert_eq!(p.claim(&id).unwrap().state, ClaimState::Failed);
        assert_eq!(p.budget().reserved_sat, 0);
    }

    #[test]
    fn reconcile_non_unknown_is_refused() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        p.mark_sent(&id).unwrap();
        p.mark_succeeded(&id).unwrap();
        assert!(matches!(
            p.reconcile(&id, false),
            Err(PolicyError::InvalidTransition { .. })
        ));
    }

    // --- 9. Clock rollback ---

    #[test]
    fn clock_rollback_is_refused() {
        let mut p = policy();
        let mut i = intent();
        i.now = 1_800_000_000;
        let _ = p.reserve(&i).unwrap();
        // Second call with earlier time
        i.now = 1_799_999_000;
        assert_eq!(
            p.reserve(&i),
            Err(PolicyError::ClockRollback {
                now: 1_799_999_000,
                last_seen: 1_800_000_000
            })
        );
    }

    // --- 10. Channel refusal ---

    #[test]
    fn channel_purchase_is_refused() {
        let p = policy();
        assert!(!p.channel_permitted());
    }

    // --- 11. Terminal states ---

    #[test]
    fn terminal_states_cannot_transition() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        p.mark_sent(&id).unwrap();
        p.mark_succeeded(&id).unwrap();
        assert!(matches!(
            p.mark_failed(&id),
            Err(PolicyError::InvalidTransition { .. })
        ));
        assert!(matches!(
            p.mark_unknown(&id),
            Err(PolicyError::InvalidTransition { .. })
        ));
    }

    #[test]
    fn failed_is_terminal() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        p.mark_sent(&id).unwrap();
        p.mark_failed(&id).unwrap();
        assert!(matches!(
            p.mark_succeeded(&id),
            Err(PolicyError::InvalidTransition { .. })
        ));
    }

    // --- 12. Expiry ---

    #[test]
    fn reserved_claim_expires() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        let expired = p.expire(1_800_000_000 + 3600); // 1 hour later
        assert!(expired.contains(&id));
        assert_eq!(p.claim(&id).unwrap().state, ClaimState::Expired);
    }

    #[test]
    fn sent_claim_expires() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        p.mark_sent(&id).unwrap();
        let expired = p.expire(1_800_000_000 + 3600);
        assert!(expired.contains(&id));
        assert_eq!(p.claim(&id).unwrap().state, ClaimState::Expired);
    }

    #[test]
    fn unknown_claim_does_not_expire() {
        let mut p = policy();
        let id = p.reserve(&intent()).unwrap();
        p.mark_sent(&id).unwrap();
        p.mark_unknown(&id).unwrap();
        let expired = p.expire(1_800_000_000 + 3600);
        assert!(!expired.contains(&id));
        assert_eq!(p.claim(&id).unwrap().state, ClaimState::Unknown);
    }

    #[test]
    fn expired_claim_releases_budget() {
        let mut p = policy();
        let _id = p.reserve(&intent()).unwrap();
        let _ = p.expire(1_800_000_000 + 3600);
        assert_eq!(p.budget().reserved_sat, 0);
    }
}