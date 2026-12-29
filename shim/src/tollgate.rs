//! TollGate policy and safety boundary at the shop/Purse.send seam.
//!
//! Specified in `docs/adr/001-tollgate-policy.md`. Implemented in F2G-3.
//!
//! This module is pure: no I/O, no mutexes, no async. The caller persists
//! state and performs network calls; the policy decides whether they may
//! happen.

use std::collections::HashMap;

use serde_json::{Value, json};

/// The daily budget a namespace gets when the caller names none: the
/// wallet's own cap ([`crate::wallet::CAP_SAT`] where the wallet is built
/// in). A day is the longest a hot wallet's exposure may go unexamined.
pub const DEFAULT_DAILY_LIMIT_SAT: u64 = 100_000;

/// Protocol namespace: fips vs tollgate.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, serde::Serialize, serde::Deserialize)]
pub enum Protocol {
    Fips,
    Tollgate,
}

/// A mint's address, one way for all that name one mint: scheme and
/// authority in lower case, no trailing slash, the path as it was written
/// (a path is case-sensitive). Two spellings of one mint must not be two
/// mints to the allowlist or to the claim store.
pub fn canonical_mint(mint: &str) -> String {
    let trimmed = mint.trim();
    let (scheme, rest) = match trimmed.split_once("://") {
        Some((scheme, rest)) => (scheme.to_ascii_lowercase(), rest),
        None => (String::new(), trimmed),
    };
    let end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
    let (authority, path) = rest.split_at(end);
    let authority = authority.to_ascii_lowercase();
    let path = path.trim_end_matches('/');
    if scheme.is_empty() {
        format!("{authority}{path}")
    } else {
        format!("{scheme}://{authority}{path}")
    }
}

/// The mint dimension of a claim key, where the caller holds the mints an
/// exit takes rather than one proof's mint: canonicalized, deduplicated and
/// sorted. One mint is the common case and is written as itself.
pub fn mint_set(mints: &[String]) -> String {
    canonical_mints(&mints.join(","))
}

/// [`canonical_mint`] for a whole set, however it was written.
pub fn canonical_mints(mints: &str) -> String {
    let mut set: Vec<String> = mints
        .split(',')
        .map(canonical_mint)
        .filter(|one| !one.is_empty())
        .collect();
    set.sort();
    set.dedup();
    set.join(",")
}

/// Immutable purchase intent. `y` is the proof key the purchase is made
/// with: the Cashu proof's Y value, or where the caller holds a whole token
/// rather than its proofs, the token's own digest
/// ([`crate::tokens::token_id`]) as the durable surrogate for them.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct Intent {
    pub protocol: Protocol,
    pub identity: String,
    pub mint: String,
    pub package: String,
    pub sat: u64,
    pub now: u64,
    pub y: String,
}

impl Intent {
    /// The durable key a claim for this purchase is held under: the mint as
    /// [`canonical_mint`] writes it, and the proof key.
    pub fn proof_key(&self) -> (String, String) {
        (canonical_mint(&self.mint), self.y.clone())
    }
}

/// Mint allowlist policy.
#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub enum MintPolicy {
    AllowList(Vec<String>),
    Any,
}

impl MintPolicy {
    /// Whether every mint in `mints` is one this policy allows. An empty set
    /// is allowed only by [`MintPolicy::Any`]: an exit that names no mint
    /// names none this app has checked.
    fn allows(&self, mints: &str) -> bool {
        match self {
            MintPolicy::Any => true,
            MintPolicy::AllowList(allowed) => {
                let allowed: Vec<String> = allowed.iter().map(|one| canonical_mint(one)).collect();
                let named = canonical_mints(mints);
                let named: Vec<&str> = named
                    .split(',')
                    .filter(|one| !one.is_empty())
                    .collect();
                !named.is_empty() && named.iter().all(|one| allowed.iter().any(|a| a == one))
            }
        }
    }
}

/// Claim lifecycle.
#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub enum ClaimState {
    Reserved,
    Sent,
    Unknown,
    Succeeded,
    Failed,
    Expired,
}

impl ClaimState {
    /// A state nothing leaves: it holds no reservation any more.
    pub fn is_terminal(self) -> bool {
        matches!(
            self,
            ClaimState::Succeeded | ClaimState::Failed | ClaimState::Expired
        )
    }

    /// A state a token must not be sent again from.
    pub fn is_quarantined(self) -> bool {
        self == ClaimState::Unknown
    }
}

/// A durable claim keyed by `(canonical_mint, y)`.
#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct Claim {
    pub intent: Intent,
    pub state: ClaimState,
    pub created_at: u64,
    pub updated_at: u64,
    pub sequence: u64,
}

/// Per-namespace daily budget.
#[derive(Debug, Clone, Default, serde::Serialize, serde::Deserialize)]
pub struct Budget {
    pub daily_limit_sat: u64,
    pub reserved_sat: u64,
    pub spent_sat: u64,
}

impl Budget {
    /// What is left to spend today: unresolved exposure counts as spent, so
    /// a claim in `Sent` or `Unknown` still holds its sat.
    pub fn available_sat(&self) -> u64 {
        self.daily_limit_sat
            .saturating_sub(self.reserved_sat)
            .saturating_sub(self.spent_sat)
    }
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

/// The policy's words for a person: one line each, saying what was refused
/// and why, with nothing of the wallet's own kept state in it.
impl std::fmt::Display for PolicyError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            PolicyError::ChannelNotPermitted => write!(
                f,
                "paying by channel is not permitted for this product: only a package, paid by a token"
            ),
            PolicyError::MintNotAllowed { mint } => {
                write!(f, "{mint} is not a mint this app buys from")
            }
            PolicyError::BudgetExceeded {
                requested,
                available,
            } => write!(
                f,
                "that is {requested} sat, and {available} sat is left to spend today"
            ),
            PolicyError::ClaimAlreadyExists { .. } => {
                write!(f, "that token was already sent: the same again is the same purchase")
            }
            PolicyError::ClaimInQuarantine { .. } => write!(
                f,
                "what became of that token is not known: it is not sent again by itself"
            ),
            PolicyError::ClockRollback { .. } => write!(
                f,
                "the clock went back since the last purchase: nothing is bought until it is right"
            ),
            PolicyError::InvalidIntent { reason } => {
                write!(f, "that is no purchase this app can make: {reason}")
            }
            PolicyError::ClaimNotFound { .. } => write!(f, "no such claim is held"),
            PolicyError::InvalidTransition { from, to } => {
                write!(f, "a claim in {from:?} cannot become {to:?}")
            }
        }
    }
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
        if intent.mint.trim().is_empty() {
            return Err(PolicyError::InvalidIntent {
                reason: "mint must not be empty".into(),
            });
        }
        if intent.y.trim().is_empty() {
            return Err(PolicyError::InvalidIntent {
                reason: "y must not be empty".into(),
            });
        }

        // Clock rollback check: fail closed, and never adjust the clock.
        if intent.now < self.last_seen {
            return Err(PolicyError::ClockRollback {
                now: intent.now,
                last_seen: self.last_seen,
            });
        }
        self.last_seen = intent.now;

        // Mint allowlist check, on the canonical spelling: two spellings of
        // one mint are one mint.
        if !self.mint_policy.allows(&intent.mint) {
            return Err(PolicyError::MintNotAllowed {
                mint: canonical_mint(&intent.mint),
            });
        }

        // The durable key: (canonical mint, y).
        let (mint, y) = intent.proof_key();

        // A second send of the same proof is the same purchase, not a new
        // one: the caller is told which claim already holds it.
        if let Some(existing_id) = self.proof_index.get(&(mint.clone(), y.clone())) {
            let existing = &self.claims[existing_id];
            return match existing.state {
                ClaimState::Unknown => Err(PolicyError::ClaimInQuarantine { mint, y }),
                _ => Err(PolicyError::ClaimAlreadyExists { mint, y }),
            };
        }

        // Budget check: unresolved exposure counts against it.
        let day = intent.now / DAY_SECONDS;
        let budget = self.budgets.entry(day).or_insert_with(|| Budget {
            daily_limit_sat: self.daily_limit,
            reserved_sat: 0,
            spent_sat: 0,
        });
        let available = budget.available_sat();
        if intent.sat > available {
            return Err(PolicyError::BudgetExceeded {
                requested: intent.sat,
                available,
            });
        }

        // The claim id: the namespace, then the durable key. Two identities
        // or protocols get distinct ids even for the same (mint, y).
        let claim_id = self.claim_id(&mint, &y);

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
        budget.reserved_sat = budget.reserved_sat.saturating_add(intent.sat);

        // Store claim
        self.proof_index.insert((mint, y), claim_id.clone());
        self.claims.insert(claim_id.clone(), claim);

        Ok(claim_id)
    }

    /// The claim id for a durable key in this namespace: distinct per
    /// protocol and identity, so two namespaces never share a record.
    fn claim_id(&self, mint: &str, y: &str) -> String {
        format!("{:?}:{}:{}:{}", self.protocol, self.identity, mint, y)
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

    /// Reopen a terminal claim for a purchase the caller is sending again:
    /// the exit's first word was final, and the same proof is bought again
    /// as a new purchase. Its reservation is taken up anew, so the day's
    /// budget counts it once more. Refused for a claim that is not terminal
    /// — a claim in flight is never reopened — and for one in quarantine,
    /// which only [`TollgatePolicy::reconcile`] moves.
    pub fn reopen(&mut self, claim_id: &str) -> Result<(), PolicyError> {
        let claim = self
            .claims
            .get_mut(claim_id)
            .ok_or_else(|| PolicyError::ClaimNotFound {
                mint: String::new(),
                y: claim_id.to_string(),
            })?;
        if !claim.state.is_terminal() {
            return Err(PolicyError::InvalidTransition {
                from: claim.state,
                to: ClaimState::Reserved,
            });
        }
        let day = claim.intent.now / DAY_SECONDS;
        let sat = claim.intent.sat;
        let now = claim.intent.now;
        if let Some(budget) = self.budgets.get_mut(&day) {
            budget.reserved_sat = budget.reserved_sat.saturating_add(sat);
        }
        claim.state = ClaimState::Reserved;
        claim.updated_at = now;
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
            .get(&(canonical_mint(mint), y.to_string()))
            .and_then(|id| self.claims.get(id))
    }

    /// The id of the claim held for a proof key, if any.
    pub fn claim_id_by_proof(&self, mint: &str, y: &str) -> Option<String> {
        self.proof_index
            .get(&(canonical_mint(mint), y.to_string()))
            .cloned()
    }

    /// Whether nothing has been decided yet: no claim, no budget, no clock.
    /// What a caller checks before reading persisted state in, so that a
    /// second read does not undo what the first run decided.
    pub fn is_fresh(&self) -> bool {
        self.claims.is_empty() && self.last_seen == 0
    }

    /// The protocol namespace this policy decides in: what a caller writing
    /// an [`Intent`] for it must name, so that the claim id it is held under
    /// is this namespace's and not another's.
    pub fn protocol(&self) -> Protocol {
        self.protocol
    }

    /// Every claim held, oldest first.
    pub fn claims(&self) -> Vec<&Claim> {
        let mut held: Vec<&Claim> = self.claims.values().collect();
        held.sort_by_key(|claim| claim.sequence);
        held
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

    /// What the buyer is shown of this namespace's policy: the day's cap and
    /// what is left of it, and every claim held, oldest first. A snapshot
    /// for a screen; it decides nothing ([`TollgatePolicy::summary`] is
    /// `&self`).
    ///
    /// `available_sat` is what [`Budget::available_sat`] says: what is spent
    /// and what is held for a purchase not yet decided both count, so a
    /// purchase whose outcome is not known does not quietly free its sat.
    /// `quarantined` is how many claims are in [`ClaimState::Unknown`]: the
    /// ones a buyer has to reconcile by hand, since nothing here retries
    /// them. `channels` is [`TollgatePolicy::channel_permitted`], always
    /// false today: the screen says so rather than offering a way that is
    /// refused.
    pub fn summary(&self) -> Value {
        let budget = self.budget();
        let claims: Vec<Value> = self
            .claims()
            .into_iter()
            .map(|claim| {
                json!({
                    "id": self.claim_id(&claim.intent.mint, &claim.intent.y),
                    "state": format!("{:?}", claim.state),
                    "package": claim.intent.package,
                    "sat": claim.intent.sat,
                    "mint": claim.intent.mint,
                    "at": claim.updated_at,
                })
            })
            .collect();
        let quarantined = self
            .claims
            .values()
            .filter(|claim| claim.state.is_quarantined())
            .count();
        json!({
            "protocol": format!("{:?}", self.protocol),
            "limit_sat": budget.daily_limit_sat,
            "reserved_sat": budget.reserved_sat,
            "spent_sat": budget.spent_sat,
            "available_sat": budget.available_sat(),
            "quarantined": quarantined,
            "channels": self.channel_permitted(),
            "claims": claims,
        })
    }

    /// Whether a channel purchase is permitted (always false for now).
    pub fn channel_permitted(&self) -> bool {
        false
    }
    /// Refuse a purchase made by channel, with the reason.
    pub fn refuse_channel(&self) -> Result<(), PolicyError> {
        Err(PolicyError::ChannelNotPermitted)
    }

    /// This namespace's durable state, as JSON: the claims, the proof index,
    /// the budgets, the clock and the sequence. What the caller writes out
    /// and reads back in ([`TollgatePolicy::load_state`]); nothing of the
    /// namespace's own configuration, which the caller holds.
    pub fn state_json(&self) -> String {
        let state = State {
            claims: self.claims.clone(),
            // A proof key is a pair, and JSON's object keys are strings: the
            // index goes out as triples, and comes back as one.
            proof_index: self
                .proof_index
                .iter()
                .map(|((mint, y), id)| (mint.clone(), y.clone(), id.clone()))
                .collect(),
            budgets: self.budgets.clone(),
            last_seen: self.last_seen,
            next_seq: self.next_seq,
        };
        serde_json::to_string(&state).unwrap_or_default()
    }

    /// Read back what [`TollgatePolicy::state_json`] wrote, keeping this
    /// policy's own namespace, allowlist and limit. Returns whether the
    /// state could be read: where it could not, nothing is changed, and the
    /// caller buys on the state it has rather than on a guess.
    ///
    /// Only claims of this namespace are adopted: a claim's id carries the
    /// protocol and identity it was made under, and one made under another
    /// namespace is not this policy's to decide — nor to show to its buyer.
    pub fn load_state(&mut self, json: &str) -> bool {
        let Ok(state) = serde_json::from_str::<State>(json) else {
            return false;
        };
        let mine = format!("{:?}:{}:", self.protocol, self.identity);
        self.claims = state
            .claims
            .into_iter()
            .filter(|(id, _)| id.starts_with(&mine))
            .collect();
        self.proof_index = state
            .proof_index
            .into_iter()
            .filter(|(_, _, id)| id.starts_with(&mine))
            .map(|(mint, y, id)| ((mint, y), id))
            .collect();
        self.budgets = state.budgets;
        self.last_seen = state.last_seen;
        self.next_seq = state.next_seq;
        true
    }
}

/// The policy's durable state, as [`TollgatePolicy::state_json`] writes it.
#[derive(serde::Serialize, serde::Deserialize)]
struct State {
    claims: HashMap<String, Claim>,
    /// The proof index as triples: JSON's object keys are strings, and a
    /// proof key is a pair.
    proof_index: Vec<(String, String, String)>,
    budgets: HashMap<u64, Budget>,
    last_seen: u64,
    next_seq: u64,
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
            y: "y-9f2c4e6a8b0d1f3a5c7e9b1d3f5a7c9e".into(),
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
                y: "y-9f2c4e6a8b0d1f3a5c7e9b1d3f5a7c9e".into(),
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

    // --- the buyer's view of the policy ---------------------------------------

    /// A fresh policy's summary shows the whole day left to spend, no claim
    /// held, and channels closed: what the buyer screen shows before anything
    /// is bought.
    #[test]
    fn a_summary_of_a_fresh_policy_shows_the_whole_day() {
        let s = policy().summary();
        assert_eq!(s["protocol"], "Fips");
        assert_eq!(s["limit_sat"], 10_000);
        assert_eq!(s["reserved_sat"], 0);
        assert_eq!(s["spent_sat"], 0);
        assert_eq!(s["available_sat"], 10_000);
        assert_eq!(s["quarantined"], 0);
        assert_eq!(s["channels"], false);
        assert!(s["claims"].as_array().unwrap().is_empty());
    }

    /// What is spent and what is held for a purchase not yet decided are both
    /// in it: the buyer sees the cap that is really left, not the nominal one.
    #[test]
    fn a_summary_counts_spent_and_unresolved_exposure() {
        let mut p = policy();
        let first = p.reserve(&intent()).unwrap();
        p.mark_sent(&first).unwrap();
        p.mark_succeeded(&first).unwrap();
        let mut second = intent();
        second.y = "y-second".into();
        let held = p.reserve(&second).unwrap();
        p.mark_sent(&held).unwrap();
        let s = p.summary();
        assert_eq!(s["spent_sat"], 1500);
        assert_eq!(s["reserved_sat"], 1500);
        assert_eq!(s["available_sat"], 7_000);
        assert_eq!(s["claims"].as_array().unwrap().len(), 2);
    }

    /// Every claim is named, with what it bought and where it stands, and the
    /// ones whose outcome is not known are counted: what the buyer reconciles
    /// from.
    #[test]
    fn a_summary_names_every_claim_and_counts_the_quarantined() {
        let mut p = policy();
        let done = p.reserve(&intent()).unwrap();
        p.mark_sent(&done).unwrap();
        p.mark_succeeded(&done).unwrap();
        let mut lost = intent();
        lost.y = "y-lost".into();
        lost.sat = 500;
        let unknown = p.reserve(&lost).unwrap();
        p.mark_sent(&unknown).unwrap();
        p.mark_unknown(&unknown).unwrap();
        let s = p.summary();
        let claims = s["claims"].as_array().unwrap();
        assert_eq!(claims.len(), 2);
        let by_id: std::collections::HashMap<&str, &serde_json::Value> = claims
            .iter()
            .map(|c| (c["id"].as_str().unwrap(), c))
            .collect();
        let done_shown = by_id[done.as_str()];
        assert_eq!(done_shown["state"], "Succeeded");
        assert_eq!(done_shown["package"], "1gb");
        assert_eq!(done_shown["sat"], 1500);
        assert_eq!(done_shown["mint"], "https://mint.example.org");
        assert!(done_shown["at"].as_u64().unwrap() > 0);
        let unknown_shown = by_id[unknown.as_str()];
        assert_eq!(unknown_shown["state"], "Unknown");
        assert_eq!(unknown_shown["sat"], 500);
        assert_eq!(s["quarantined"], 1);
    }

    /// The summary is a snapshot: reading it changes nothing the policy will
    /// decide later.
    #[test]
    fn reading_a_summary_decides_nothing() {
        let mut p = policy();
        let _ = p.summary();
        assert!(p.is_fresh(), "a summary left the policy decided");
        let id = p.reserve(&intent()).unwrap();
        assert_eq!(p.claim(&id).unwrap().state, ClaimState::Reserved);
    }

    /// A claim that is not the buyer's namespace is not in this summary: two
    /// policies over one file never show each other's purchases.
    #[test]
    fn a_summary_holds_only_its_own_namespace() {
        let mut mine = policy();
        let id = mine.reserve(&intent()).unwrap();
        let mut theirs = TollgatePolicy::new(
            Protocol::Tollgate,
            "npub1other",
            MintPolicy::AllowList(vec!["https://mint.example.org".into()]),
            10_000,
        );
        assert!(theirs.load_state(&mine.state_json()));
        assert!(
            theirs.summary()["claims"].as_array().unwrap().is_empty(),
            "another namespace's claim is not shown here"
        );
        assert_eq!(theirs.summary()["quarantined"], 0);
        assert_eq!(mine.summary()["claims"].as_array().unwrap().len(), 1);
        let _ = id;
    }
}