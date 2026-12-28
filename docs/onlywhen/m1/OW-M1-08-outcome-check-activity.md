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

Terminal failures: `failed`, `rejected`, `expired`, `revoked`,
`conflicted`. `outcome_unknown` is a recoverable unknown (may later move
to `executed` / `failed` / `conflicted` after promotion recovery) and is
**not** a terminal failure. Green **verified** appears only after a **live**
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
   authorization (`lookup_promote_events_for_binding`).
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

### Engine trailing promote rule

`certificate._verify_issuance_ordering` / `verify_run_receipt` accept, after
the matching `certificate_issued`, **only**:

- zero events (plain engine receipts; final event remains `certificate_issued`), or
- exactly `promote_started`, or
- exactly `promote_started` then `promote_completed`

Each promote event must bind `campaign_id`, `run_id`, approval event hash,
proposal id / revision, contract digest, `proposal_seal_sha256`
(lease-verified seal bytes digest), and before/after digests.
`promote_completed` must hash-chain-reference its `promote_started` with
identical bindings. Refuse: extras/duplicates, reordered trail, legacy
`onlywhen_budget_promoted`, foreign bindings, unknown fields, or any other
type. OnlyWhen does **not** fork this checker — it calls the engine.

Promotion recovery after `outcome_unknown` (for example an incomplete
promote trail that later completes) is a legal Activity history edge:
`outcome_unknown → executed`.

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
