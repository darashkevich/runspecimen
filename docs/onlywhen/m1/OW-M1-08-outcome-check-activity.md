# OW-M1-08 — Outcome Check wiring in Activity model

**Status:** Implemented (Activity state machine + live Outcome Check seal)  
**Module:** `src/runspecimen/onlywhen_activity.py`  
**Depends on:** OW-M1-07 (`onlywhen_approve` promote trail), OW-M1-06 (`ActivityView`)  
**Also reuses:** engine certificate / event-log checks; M1-03 path safety patterns
(via approve promote; this ticket does not mutate the live budget)

## Purpose

Wire the Activity UI model so authorize, execute, and verify stay **distinct**.
Legal forward transitions match `_ALLOWED_TRANSITIONS` in
`onlywhen_activity.py` (illegal jumps refuse):

| From | Allowed next states |
|---|---|
| `proposed` | `card_opened`, `rehearsed`, `awaiting_auth`, `expired`, `rejected` |
| `card_opened` | `rehearsed`, `awaiting_auth`, `expired`, `rejected` |
| `rehearsed` | `awaiting_auth`, `expired`, `rejected` |
| `awaiting_auth` | `authorized`, `expired`, `rejected`, `revoked` |
| `authorized` | `executing`, `failed`, `revoked`, `expired`, `conflicted` |
| `executing` | `executed`, `failed`, `outcome_unknown`, `conflicted` |
| `executed` | `verified`, `outcome_unknown`, `failed`, `conflicted` |
| `verified`, `failed`, `outcome_unknown`, `rejected`, `expired`, `revoked`, `conflicted` | _(none — terminal)_ |

Primary happy path: `proposed` → `card_opened` → `rehearsed` →
`awaiting_auth` → `authorized` → `executing` → `executed` → `verified`
(early states may skip ahead to `awaiting_auth` when the transition is
allowed).

Green **verified** appears only after a **live** Outcome Check
(`verify_and_seal_budget_activity`) bound to the authorized run and the M1-07
chained `promote_started` / `promote_completed` events that form the engine
trailing promote trail after `certificate_issued`.

Closes the public `OutcomeCheckSuccess` mint from OW-M1-06: inventing a
digest can no longer seal verified Activity (threat-model **T10**).

No model calls. No network. Never types `APPROVE` or passes
`--human-invoked`. Does not weaken TTY approve, the read-only dashboard, or
protected-mode / Docker-proof refusals.

## Acceptance (handoff / ticket)

| Check | Expected |
|---|---|
| Distinct states | Authorize (`awaiting_auth` / `authorized`) ≠ execute (`executing` / `executed`) ≠ verify (`verified`); early UI states `proposed` / `card_opened` / `rehearsed` are separate and never verified |
| Green verified | Only via `verify_and_seal_budget_activity` after live `verify_run_receipt` + trailing promote pair + pre-mint live re-check (not a synthetic success fixture) |
| Unknown outcome | `activity_outcome_unknown` / `outcome_unknown` always sets `needs_reconciliation=True` |

## Live Outcome Check

`verify_and_seal_budget_activity(workspace, binding, proposal, *, now_unix)`:

1. Re-checks binding / proposal identity (revision bump refuses).
2. Requires chained `promote_started` **and** `promote_completed` for this
   authorization (`lookup_promote_events_for_binding`).
3. Requires live `budget.json` financially equals `budget-after.json`.
4. Calls engine ``verify_run_receipt`` (live provenance) — the engine's
   issuance ordering accepts the **exact** bound trailing promote rule
   (zero events, or `promote_started`, or `promote_started` then
   `promote_completed`, each bound to run / approval / proposal / contract /
   before+after digests).
5. Re-reads live `budget.json` under the workspace lease via dirfd
   `O_NOFOLLOW` + fstat and re-checks financial equality + after-digest
   binding **immediately before** minting (TOCTOU close).
6. Mints a module-private live `OutcomeCheckSuccess` (private marker) and
   seals `ActivityView(state=verified, verified=True)`.

On verify failure after `promote_completed`: returns `executed` with
`needs_reconciliation=True` (side effect remains visible).  
`promote_started` without `promote_completed`: returns `outcome_unknown`
with reconciliation required. A mid-verify live swap also returns
`executed` + reconciliation (never seals verified).

### Engine trailing promote rule

`certificate._verify_issuance_ordering` / `verify_run_receipt` accept, after
the matching `certificate_issued`, **only**:

- zero events (plain engine receipts; final event remains `certificate_issued`), or
- exactly `promote_started`, or
- exactly `promote_started` then `promote_completed`

Each promote event must bind `run_id`, approval event hash, proposal id /
revision, contract digest, and before/after digests. `promote_completed`
must hash-chain-reference its `promote_started` with identical bindings.
Refuse: extras/duplicates, reordered trail, legacy
`onlywhen_budget_promoted`, foreign bindings, unknown fields, or any other
type. OnlyWhen does **not** fork this checker — it calls the engine.

## Closed public mint (T10)

- `OutcomeCheckSuccess` is **not** in `onlywhen_budget.__all__`.
- Bare construction raises (requires the live marker).
- `activity_view_from_outcome_check_success` removed from the public API.
- `ActivityView(state=verified)` / `dataclasses.replace` still cannot forge
  a seal.

## State helpers

Public constructors in `onlywhen_activity.py`:

- `activity_proposed` / `activity_awaiting_auth` / `activity_authorized`
- `activity_executing` / `activity_executed`
- `activity_failed` / `activity_outcome_unknown`
- `derive_budget_activity_state` — honest view from binding + events + phase
  (never mints verified; `promote_started` without `promote_completed` →
  `outcome_unknown`)
- `assert_activity_transition_allowed` / `transition_record`
- `verify_and_seal_budget_activity` — sole public path to `state=verified`

There is no `activity_card_opened` / `activity_rehearsed` helper in this
module: `open_proposal_card` (OW-M1-06) returns `card_opened` with
`verified=False`. `activity_state_is_verified` re-validates a sealed view.

## Tests

`tests/test_onlywhen_activity.py` — module docstring is the test plan:

- Agents must not type `APPROVE`; happy path uses `tests.helpers.approve`
- Distinct authorize / execute / verify states; illegal transitions refuse
- Live verify seals verified after promote; bare OutcomeCheckSuccess refused
- `promote_started` without completed → `outcome_unknown` + reconciliation
- Verify failure after promote → `executed` + reconciliation; live intact
- Mid-verify live swap → never seals verified (`executed` + reconciliation)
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
