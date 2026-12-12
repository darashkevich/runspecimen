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

Terminal failures: `failed`, `outcome_unknown`, `rejected`, `expired`,
`revoked`, `conflicted`. Green **verified** appears only after a **live**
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
4. Runs OnlyWhen live Outcome Check over the certificate **plus** the
   allowlisted promote trail (live provenance, bound approval, output
   digests, event-chain integrity).
5. Mints a module-private live `OutcomeCheckSuccess` (private marker) and
   seals `ActivityView(state=verified, verified=True)`.

On verify failure after `promote_completed`: returns `executed` with
`needs_reconciliation=True` (side effect remains visible).  
`promote_started` without `promote_completed`: returns `outcome_unknown`
with reconciliation required.

### Engine verify vs OnlyWhen Outcome Check (known deviation)

Engine `verify_run_receipt` requires the **final** event to be
`certificate_issued`. M1-07 appends `promote_started` /
`promote_completed` **after** issuance. OnlyWhen Outcome Check therefore
verifies issuance ordering and then allows **only** that promote trail
after `certificate_issued`. Plain CLI `runspecimen verify` against a
promoted budget run still fails closed on the trailing promote events —
documented honestly; Activity sealing uses the OnlyWhen check.

## Closed public mint (T10)

- `OutcomeCheckSuccess` is **not** in `onlywhen_budget.__all__`.
- Bare construction raises (requires the live marker).
- `activity_view_from_outcome_check_success` removed from the public API.
- `ActivityView(state=verified)` / `dataclasses.replace` still cannot forge
  a seal.

## State helpers

- `activity_proposed` / `activity_awaiting_auth` / `activity_authorized`
- `activity_executing` / `activity_executed`
- `activity_failed` / `activity_outcome_unknown`
- `derive_budget_activity_state` — honest view from binding + events (never
  mints verified)
- `assert_activity_transition_allowed` / `transition_record`

`open_proposal_card` (OW-M1-06) still returns `card_opened` with
`verified=False`.

## Tests

`tests/test_onlywhen_activity.py` — module docstring is the test plan:

- Agents must not type `APPROVE`; happy path uses `tests.helpers.approve`
- Distinct authorize / execute / verify states; illegal transitions refuse
- Live verify seals verified after promote; bare OutcomeCheckSuccess refused
- `promote_started` without completed → `outcome_unknown` + reconciliation
- Verify failure after promote → `executed` + reconciliation; live intact
- Dashboard read-only + coverage refusal regressions

## Non-goals (this ticket)

- Stop / revoke session (OW-M1-09)
- Private Answers minimization (OW-M1-10)
- Changing engine `verify_run_receipt` final-event rule (OnlyWhen check
  documents the promote-trail allowance instead)
- Native non-TTY approve redesign
- Weakening coverage, Docker-proof refusals, TTY `APPROVE`, or the read-only
  dashboard
