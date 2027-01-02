# OW-M1-08 — Outcome Check wiring in Activity model

**Status:** Implemented (Activity state machine + live Outcome Check seal)  
**Module:** `src/runspecimen/onlywhen_activity.py`  
**Depends on:** OW-M1-07 (`onlywhen_approve` promote trail), OW-M1-06 (`ActivityView`)  
**Also reuses:** engine certificate / event-log checks; M1-03 path safety patterns
(via approve promote; this ticket does not mutate the live budget)

## Purpose

Wire the Activity UI model so authorize, execute, and verify stay **distinct**:

```text
proposed → awaiting_auth → authorized → executing → executed → verified
```

Failure states: `failed`, `rejected`, `expired`, `revoked`, `conflicted`.
`outcome_unknown` is a recoverable unknown and is **not** a failure state.
`expired` and `conflicted` describe the evidence on disk now, so a history can
leave them; see [Transitions](#transitions). `ACTIVITY_TERMINAL_FAILURE_STATES`
is `failed`, `rejected`, and `revoked` only — `expired` and `conflicted` are
not terminal because a later history step may leave them. Green **verified** appears only after a **live**
Outcome Check bound to the authorized run and the M1-07 chained
`promote_started` / `promote_completed` events.

Closes the public `OutcomeCheckSuccess` mint from OW-M1-06: inventing a
digest can no longer seal verified Activity (threat-model **T10**).

No model calls. No network. Never types `APPROVE` or passes
`--human-invoked`. Does not weaken TTY approve, the read-only dashboard, or
protected-mode / Docker-proof refusals.

## Acceptance (handoff / ticket)

| Check | Expected |
|---|---|
| Distinct states | Authorize (`awaiting_auth` / `authorized`) ≠ execute (`executing` / `executed`) ≠ verify (`verified`) |
| Green verified | Only after live Outcome Check success fixture |
| Unknown outcome | `outcome_unknown` requires `needs_reconciliation=True` |

## Live Outcome Check

`verify_and_seal_budget_activity(workspace, binding, proposal, *, now_unix)`:

1. Re-checks binding / proposal identity (revision bump refuses).
2. Requires chained `promote_started` **and** `promote_completed` for this
   authorization (`lookup_promote_events_for_binding`), recorded with the
   digest of the proposal seal file's exact bytes.
3. Requires live `budget.json` financially equals `budget-after.json`.
4. Calls engine ``verify_run_receipt`` with
   ``require_trailing_promote=True`` (live provenance). That flag requires
   the **exact** bound trailing trail after ``certificate_issued``:
   ``promote_started`` then ``promote_completed`` (each bound to run /
   approval / proposal / contract / before+after digests). Zero events or
   started-only trails are refused for Outcome Check (they remain valid
   only for plain engine receipts when the flag is false — see engine
   trailing promote rule below).
5. Re-reads live `budget.json` under the workspace lease via dirfd
   `O_NOFOLLOW` + fstat and re-checks financial equality + after-digest
   binding **immediately before** minting (TOCTOU close).
6. Mints a live `OutcomeCheckSuccess` via the closure live-token registry
   (no importable marker) and seals `ActivityView(state=verified,
   verified=True)` with closure-registered seal meta binding proposal /
   verify receipt / contract_version / promote_completed hash /
   contract_hash / campaign_id / run_id / live flag.

On verify failure after a complete promote trail: returns `executed` with
`needs_reconciliation=True` (side effect remains visible). Incomplete
promote trails return `outcome_unknown` with reconciliation required —
both `promote_started` without `promote_completed` and orphan
`promote_completed` without `promote_started` (parity with
`derive_budget_activity_state`; never seals verified). A mid-verify live
swap also returns `executed` + reconciliation (never seals verified).

A trail recorded under any other seal digest is not returned by the public
lookup. Activity still finds it, because a side effect may exist, but always
reports it with `needs_reconciliation=True`.

Activity uses the same OW-M1-07 approval-bound seal reader/assert: seal
`schema_version` must be **2**, and the seal must carry
`proposal_canonical_sha256` over the full `Proposal.to_dict()` (plus the
other prepare-written digest fields). A v1 seal, a missing/null/bad-hex
`proposal_canonical_sha256`, or other structurally invalid seal fields are
treated as damaged stored evidence.

When the stored proposal seal does not match, the check decides which side
changed. It raises if the caller's proposal is not the one the binding was
prepared for, or if the approval still covers the stored seal. Otherwise the
stored seal is damaged (missing, null, or malformed fields included) and the
result is `outcome_unknown` once a promote may have happened.

Run state that cannot be resolved or read (symlink, permission, I/O error) is
"unknown", never "nothing happened": both the check and
`derive_budget_activity_state` return a view that needs reconciliation.

### Engine trailing promote rule

`certificate._verify_issuance_ordering` / `verify_run_receipt` accept, after
the matching `certificate_issued`, **only**:

- zero events (plain engine receipts; final event remains `certificate_issued`), or
- exactly `promote_started`, or
- exactly `promote_started` then `promote_completed`

Each promote event must bind `campaign_id`, `run_id`, approval event hash,
proposal id / revision, contract digest, `proposal_seal_sha256`
(lease-verified seal bytes digest), and before/after digests.
`after_digest` must equal the certified digest of the applied output, so
promoted bytes that postflight did not certify never verify. M1-07 promote
checks the same digest before it writes the bind file or `promote_started`.
`promote_completed` must hash-chain-reference its `promote_started` with
identical bindings. Refuse: extras/duplicates, reordered trail, legacy
`onlywhen_budget_promoted`, foreign bindings, unknown fields, or any other
type. OnlyWhen does **not** fork this checker — it calls the engine.

## Transitions

Every call re-reads disk evidence, so a history must be able to record each
change that evidence can legitimately make. `transition_record` accepts:

| From | To |
|---|---|
| `awaiting_auth` | `authorized`, `expired`, `rejected`, `revoked`, `conflicted`, `outcome_unknown` |
| `authorized` | `executing`, `failed`, `revoked`, `expired`, `conflicted`, `outcome_unknown` |
| `executing` | `executed`, `failed`, `outcome_unknown`, `conflicted`, `expired`, `authorized` (approval refreshed while preflighted) |
| `executed` | `verified`, `outcome_unknown`, `failed`, `conflicted` |
| `outcome_unknown` | `executed`, `failed`, `conflicted`, `executing`, `expired`, `authorized` |
| `expired` | `authorized` (approval refreshed), `failed`, `conflicted`, `outcome_unknown` |
| `conflicted` | `authorized`, `executing`, `executed`, `failed`, `expired`, `outcome_unknown` |

Two rules stay closed: only `executed` reaches `verified`, and no state in this
table returns to `awaiting_auth`. `verified`, `failed`, `rejected`, and
`revoked` have no way out.

## Active, conflicted, and expired

`authorized` and `executing` mean production would accept the current evidence.
`derive_budget_activity_state` runs the same read-only checks as the next step:

| Phase | Checked with |
|---|---|
| `approved`, `preflighted` | preflight's launch conditions: executable, source, policy, and no existing asserted output |
| `running` | executable provenance only (the run may already have written its output) |
| `completed` | postflight's assertions, then promote's checks on the applied output and its digest bind |
| `postflighted` | recorded exit code and result, engine receipt, certified digest, then the same promote checks |

If a check refuses, the state is `conflicted`. After expiry it is `expired`,
and `needs_reconciliation` stays `True` if the evidence was already in conflict.
A finished run whose live budget already holds the promoted result, but whose
promote events are gone, is `outcome_unknown` both before and after expiry.

A prepared proposal that was never approved becomes `expired` at its deadline
even if its contract or seal is damaged; it does not stay `awaiting_auth`.
Expiry is inclusive: a clock value equal to `expires_at_unix` is expired
(`now >= expires_at`).

## Closed public mint (T10)

- `OutcomeCheckSuccess` is **not** in `onlywhen_budget.__all__`.
- Bare construction raises (requires a closure-registered live token from
  `_mint_live_outcome_check_success`; former `_LIVE_OUTCOME_MARKER` /
  `_OUTCOME_SEAL_MARKER` names are not forge vectors).
- `activity_view_from_outcome_check_success` removed from the public API.
- `ActivityView(state=verified)` / `dataclasses.replace` still cannot forge
  a seal (seal identity + meta live only in the closure registry).

## State helpers

- `activity_proposed` / `activity_awaiting_auth` / `activity_authorized`
- `activity_executing` / `activity_executed`
- `activity_failed` / `activity_outcome_unknown`
- `derive_budget_activity_state` — honest view from binding + events + live
  after-state (never mints verified). Clean `executed` only when both
  promote events exist and live matches promote `after_digest` + after
  fixture; orphan completed or live mismatch → `outcome_unknown` or
  `executed` with `needs_reconciliation=True`
- `assert_activity_transition_allowed` / `transition_record`

`open_proposal_card` (OW-M1-06) still returns `card_opened` with
`verified=False`.

## Tests

`tests/test_onlywhen_activity.py` — module docstring is the test plan:

- Agents must not type `APPROVE`; happy path uses `tests.helpers.approve`
- Distinct authorize / execute / verify states; illegal transitions refuse
- Live verify seals verified after promote; bare OutcomeCheckSuccess refused
- `promote_started` without completed → `outcome_unknown` + reconciliation
- Orphan `promote_completed` without started → `outcome_unknown` +
  reconciliation (`test_verify_orphan_promote_completed_is_outcome_unknown`;
  never verified)
- Verify failure after promote → `executed` + reconciliation; live intact
- Mid-verify live swap → never seals verified (`executed` + reconciliation)
- Activity and production agree: when preflight, postflight, or promote refuses
  the evidence, Activity is not `authorized` / `executing`
- Histories built from real evidence changes (refresh, early check, damaged and
  restored files, expiry) pass `transition_record`
- Dashboard read-only + coverage refusal regressions
- Engine certificate trailing-promote tests: plain / started / started+completed
  / refuse reorder·duplicate·legacy·foreign·extra

## Residuals

- **E2 / in-process:** `activity_state_is_verified` re-validates the private
  `_outcome_seal`, but a same-user process that can rewrite Python objects
  in memory can still forge views. Disk evidence still requires the live
  Outcome Check path. Same class as rewriting `.runspecimen/` evidence.

## Non-goals (this ticket)

- Stop / revoke session (OW-M1-09)
- Private Answers minimization (OW-M1-10)
- Native non-TTY approve redesign
- Weakening coverage, Docker-proof refusals, TTY `APPROVE`, or the read-only
  dashboard
