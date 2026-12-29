# ADR-001: TollgatePolicy at the shop/Purse.send seam

## Status

Implemented (F2G-3). Supersedes none. Amended by none.

## Context

fips2go buys packages from a paid exit over the mesh. The purchase seam is
`Shop::buy_with_token` in `shim/src/shop.rs`, which calls `Purse::send` in
`shim/src/wallet.rs` to create a Cashu token and hand it to the exit. That
token is money: once the exit redeems it, the wallet's proofs are spent.
Before that happens, the exit can refuse the token, fail to answer, or
answer ambiguously. The current code retries on some of those paths and
treats "the same token again is the same purchase" as the idempotency key.

TollGate (the downstream product that embeds fips2go) needs a stricter
safety boundary at this seam. The product must not silently duplicate the
wallet store, must not automatically resend a proof whose outcome is
unknown, and must make the policy contract testable without a live mint
or exit.

This ADR specifies the contract. It does not implement it. Implementation
is F2G-3.

## Decision

Introduce `TollgatePolicy` as a pure-Rust module in `shim/src/tollgate.rs`
(no new crate). The module exposes a single public struct and a set of
pure functions that decide whether a purchase may proceed. All state is
injected; the module performs no I/O and holds no mutexes. The caller
(`shop.rs` and `wallet.rs`) remains responsible for persistence, networking,
and timing.

### 1. Immutable purchase intent

A purchase intent is a value type, not a builder:

```rust
pub struct Intent {
    pub protocol: Protocol,   // Fips | Tollgate
    pub identity: String,     // fips npub or tollgate pubkey, canonical
    pub mint: String,         // canonical mint URL (https?://host[:port][/path])
    pub package: String,      // package id, bounded length
    pub sat: u64,             // price in sat
    pub now: u64,             // unix seconds, caller-provided
}
```

`Intent` is constructed once, before any network call. It is never mutated
after construction. The caller may clone it, but may not change its fields.

**Why:** A purchase that starts with one price and ends with another, or
that drifts between mints mid-flight, is a policy violation. The immutable
intent makes the violation impossible by construction.

### 2. Protocol + identity namespace

The `(protocol, identity)` pair is the namespace for all durable state.
Two different fips npubs do not share claim records, budget reservations,
or quarantine entries. Tollgate identities are a separate namespace from
fips identities, even when the underlying npub string is the same.

**Why:** A user with two fips identities (or a fips identity and a tollgate
identity) must not accidentally spend from the wrong budget or replay a
claim across namespaces.

### 3. Mint allowlist

The policy holds an allowlist of mints. A purchase whose `Intent.mint` is
not in the allowlist is refused before any network call. The allowlist is
per-namespace and is configured by the caller; the policy module does not
hardcode mints.

```rust
pub enum MintPolicy {
    AllowList(Vec<String>),  // canonical URLs
    Any,                     // testing only; never default in production
}
```

**Why:** An exit that advertises a mint the user has never heard of must
not be able to drain the wallet by tricking the app into sending tokens
there.

### 4. Per-proof claim

Before a token is sent, the policy records a claim keyed by
`(canonical_mint, y)` where `y` is the Cashu proof's Y value (the hash of
the secret). The claim record contains:

- the `Intent` that authorised it;
- the `ClaimState` (see §7);
- the timestamp of the last transition;
- a monotonically increasing claim sequence number.

A second send of the same `(canonical_mint, y)` pair returns the existing
claim record; it does not create a new one. The caller may then decide to
retransmit the same token (idempotent) or abort.

**Why:** The `(mint, y)` pair is the only globally unique identifier a
Cashu proof has before it is spent. Using it as the claim key makes
idempotency enforceable without trusting the exit's order id.

### 5. Budget reservation

Before a token is created, the policy reserves the price against a daily
budget for the namespace. The reservation is keyed by `(namespace, day)`
where `day = now / 86400`. Reserved funds are not available for other
purchases until the claim reaches a terminal state (see §7).

The daily budget is configurable per namespace. A purchase that would
exceed the budget is refused before any network call.

```rust
pub struct Budget {
    pub daily_limit_sat: u64,
    pub reserved_sat: u64,   // sum of non-terminal claims for this day
    pub spent_sat: u64,      // sum of succeeded claims for this day
}
```

Unresolved exposure (claims in `Sent` or `Unknown`) counts against the
budget as if it were spent. This prevents the "retry storm" attack where
an attacker forces the app to retry until the budget is exhausted.

**Why:** A hot wallet on a phone is small by design (CAP_SAT = 100,000 sat),
but even 100,000 sat is meaningful. Daily caps limit blast radius.

### 6. Ambiguous outcome quarantine

When the exit does not respond, responds with an unrecognised status, or
the network fails after the token may have been sent, the claim transitions
to `Unknown`. An `Unknown` claim:

- counts against the daily budget as spent;
- blocks any new purchase with the same `(canonical_mint, y)`;
- does **not** trigger automatic retry;
- must be manually reconciled by the user (or by an operator action in
  TollGate) before it can leave quarantine.

The policy exposes `reconcile(claim_id, outcome)` which transitions an
`Unknown` claim to either `Succeeded` or `Failed` based on external
evidence (e.g. the user checked the exit's web UI, or the mint's spent
endpoint).

**Why:** Automatically resending a token whose outcome is unknown is how
double-spends happen. The exit may have received and redeemed the token;
a retry would send a second token for the same purchase.

### 7. Terminal states

```rust
pub enum ClaimState {
    Reserved,   // budget reserved, token not yet created
    Sent,       // token handed to exit, awaiting confirmation
    Unknown,    // ambiguous outcome; quarantined
    Succeeded,  // exit confirmed the purchase
    Failed,     // exit refused, or mint said proof already spent
    Expired,    // claim older than TTL without resolution
}
```

Terminal states: `Succeeded`, `Failed`, `Expired`. Once terminal, a claim
releases its budget reservation (except `Succeeded`, which converts
reservation to spent).

`Expired` is entered when `now - created_at > TTL` and the state is still
`Reserved` or `Sent`. `Unknown` does not expire automatically; it requires
manual reconciliation.

### 8. Explicit no-channel default

The policy module does not know about payment channels. Any purchase whose
method is `channel` is refused at the policy layer with a dedicated error:

```rust
pub enum PolicyError {
    ChannelNotPermitted,
    MintNotAllowed { mint: String },
    BudgetExceeded { requested: u64, available: u64 },
    ClaimAlreadyExists { mint: String, y: String },
    ClaimInQuarantine { mint: String, y: String },
    ClockRollback { now: u64, last_seen: u64 },
    // ...
}
```

**Why:** Channels are a separate protocol with different safety properties
(off-chain, bilateral, with revocation). Enabling them requires a separate
ADR and a separate test suite.

### 9. Clock rollback fail-closed

If the caller provides a `now` that is strictly less than the `last_seen`
timestamp for the namespace, the policy refuses the operation with
`ClockRollback`. The policy never silently adjusts its clock.

**Why:** An attacker who can set the clock back could replay old claims or
bypass daily budget limits.

### 10. No automatic resend

The policy module never instructs the caller to retry. It returns
`ClaimState` and `PolicyError`; the caller decides what to do. In
particular, `Unknown` is never resolved by retry.

## CAP_SAT code-vs-doc discrepancy

`docs/wallet.md` line 14 says "at most 100,000 sat (`wallet::CAP_SAT`)".
`shim/src/wallet.rs` line 51 says `pub const CAP_SAT: u64 = 100_000;`.
The release build (`release-build.sh`) compiles the same source. There is
no discrepancy: both say 100,000 sat.

## Consequences

- The policy module is pure and testable without mocks of the network or
  the wallet database.
- The caller (`shop.rs`) must be refactored to construct an `Intent` before
  calling `Purse::send`, and to consult `TollgatePolicy` before every
  send attempt.
- The wallet's existing `wallet-out.json` ledger is **not** replaced; the
  policy layer sits above it. The policy's claim store is a separate file
  (or in-memory for the initial implementation) that the caller persists.
- Channels are explicitly out of scope until a follow-up ADR.

## Non-goals

- UI changes. The policy returns errors; the screen decides what to show.
- Automatic retry logic. That remains in `shop.rs`, but it must consult
  the policy before each attempt.
- Replacing the existing wallet store. The policy is additive.
- Implementing channels. Explicitly refused by default.
- Migrating existing `wallet-out.json` records into the claim store. That
  is an implementation detail for F2G-3.

## Test plan

F2G-2 ships RED tests that define the contract. F2G-3 makes them pass.
The tests cover:

1. Immutable intent construction and field validation.
2. Namespace isolation (two npubs, same mint, no shared state).
3. Mint allowlist acceptance and rejection.
4. Claim idempotency (same `(mint, y)` returns existing claim).
5. Budget reservation, exhaustion, and release on terminal state.
6. Unresolved exposure counting against budget.
7. Quarantine on ambiguous outcome; no automatic retry.
8. Manual reconciliation of `Unknown` claims.
9. Clock rollback refusal.
10. Channel method refusal.
11. Terminal state transitions.
12. Expiry of stale claims.

The tests live in `shim/src/tollgate.rs` under `#[cfg(test)]` and use only
in-memory state. No network, no filesystem, no async runtime required.

## Implementation (F2G-3)

### Where the gate sits

`Shop::buy_giving` in `shim/src/shop.rs` constructs a `Gate` for a token
purchase **after** the exit's terms are read and the shown price is checked,
and **before** `plan()` asks the exit for tokens and before
`buy_with_token()` sends the order. `Gate::reserve` calls
`TollgatePolicy::reserve`; the outcome of `buy_with_token` then drives
`Gate::settled` (success), `Gate::ambiguous` (waiting / unknown) or
`Gate::released` (refused, token untouched). Invoice and on-chain purchases
hold no claim: the gate is for tokens.

Two consequences of this placement, both deliberate:

- The terms are read before the gate is consulted, because the mint set to
  check is in the terms. What the gate refuses is never *sent*: no order,
  no token, nothing kept. The over-cap and disallowed-mint seam tests assert
  the only request made is `GET /v1/terms`.
- The existing in-call retransmit loop in `buy_with_token` is unchanged. It
  resends the **same** token within one `buy` call, which is idempotent on
  the exit's side (the exit's `under-way` answer). The policy does not
  prohibit that: a retry inside one purchase is not a new claim. What it
  prohibits is a **new** purchase call for a proof whose outcome is unknown.

### Proof key: the token digest as surrogate for Y

The app holds a whole token, not its individual proofs, so it cannot name
one proof's Y value. `Gate` therefore keys claims by
`(canonical_mint_set, sha256(token))` via `crate::tokens::token_id`. The
token digest is the durable surrogate for the Y values inside the token;
`Intent.y` carries it. `canonical_mint` lower-cases scheme and authority and
strips trailing slashes, so two spellings of one mint are one mint to both
the allowlist and the claim store; `mint_set` canonicalizes, sorts and
deduplicates a set of mints.

### Namespaces

`Gate::reserve` writes the intent with `policy.protocol()`, not a constant,
so a policy built for `Protocol::Tollgate` holds its claims under a
tollgate claim id. Claim ids are `Protocol:identity:mint:y`. The proof index
is keyed by `(mint, y)` alone; namespace separation is enforced by the claim
id, which the F2G-2 tests pin.

### Persistence: reuse of the wallet's kept store

The policy does not open a second store. Its state is serialized by
`TollgatePolicy::state_json` and kept inside the **existing** `Kept` record
for the exit (`Kept::keep_policy` / `Kept::load_policy`, `shim/src/shop.rs`),
as a `policy` JSON string next to the wallet's `orders`, `keys` and
`reports`. A screen's call is a process of its own, so a fresh `Shop` loads
the kept policy once when it is still `is_fresh()` (no claims and no clock),
and writes it back after each purchase.

### Migration compatibility

The `policy` key is additive. Reading a `Kept` file written before this
change yields no `policy` key, `load_policy` returns `false`, and the policy
stays fresh — an upgrade does not disturb any existing orders, keys, reports
or the wallet's own `wallet-out.json`. Conversely a `policy` key is ignored
by older code, which reads only the keys it knows. `load_state` returns
`false` on unparseable state and changes nothing, so a corrupt policy record
does not silently empty the claim store: the caller buys on the state it has
rather than on a guess.

### Known limits

- `reconcile()` is a pure-Rust API on `TollgatePolicy`; there is no user
  screen for it yet (F2G-4). Until then a quarantined token stays
  quarantined, which is the fail-closed default.
- `MintPolicy::Any` is what `engine.rs` constructs today. The allowlist
  contract is implemented and tested at the seam (`policy_for` in
  `shop.rs` tests); wiring a configured allowlist into the engine is a
  product decision for F2G-4.
- The daily budget is per `(namespace, day)` with
  `DEFAULT_DAILY_LIMIT_SAT = 100_000`, the wallet's own `CAP_SAT`.

