# OW-M1-07 — Bind proposal to existing approve lifecycle (dry integration)

**Status:** Implemented (contract generation + TTY command + post-approval harness)  
**Module:** `src/runspecimen/onlywhen_approve.py`  
**Depends on:** OW-M1-06 (`onlywhen_budget`), existing `approve` / `preflight` / `run`  
**Also reuses:** OW-M1-01 (`AuthorizationReference`), OW-M1-02 (`onlywhen_policy`),
OW-M1-03 path safety, OW-M1-05 findings validators via proposal cards

## Purpose

Generate a pinned RunSpecimen **contract** for the handoff typed budget patch,
surface the exact `runspecimen approve --workspace … --contract …` command,
document the **human** Terminal step, and automate **only** `preflight` → `run`
after a human-created approval.

Production approve still requires an interactive TTY and the exact phrase
`APPROVE`. No web / API / non-interactive approve path. Agents never type
`APPROVE` and never pass `--human-invoked`. Tests use the documented
`tests.helpers.approve` seam only.

Does not replace live Outcome Check sealing (OW-M1-08). Does not weaken
protected-mode coverage refusals or the read-only dashboard.

## Acceptance (handoff / ticket)

| Check | Expected |
|---|---|
| Production approve path | Still requires interactive TTY + `APPROVE` |
| Dashboard | Remains read-only in regression |
| Planted approval | Without matching chained event cannot launch |
| Test plan | States agents must not type `APPROVE` |

## Human step (display only — does not settle)

1. Open a real Terminal or PTY on this Mac (not a pipe, script, or agent).
2. Run the exact command from `BudgetApproveBinding.tty_approve_command`.
3. Type `APPROVE` exactly when prompted. Agents must never type or pipe it.
4. After approval settles, OnlyWhen may automate `preflight` then `run`.

`HUMAN_APPROVE_STEPS` in the module is fixed product prose, not agent text.

## Contract + pin surface

`prepare_budget_approve_binding`:

1. Requires proposal target `budget.json` and the handoff patch amounts.
2. Refuses expired proposals (`now_unix` required).
3. Keeps `budget_limit_patch` **propose_only** in policy until TTY approve.
4. Captures before-state into pinned
   `onlywhen/bindings/live-budget-input.json`.
5. Writes pinned patch JSON + reviewed executor script + contract.
6. Leaves `budget.json` **absent** so engine preflight can create the output
   (refuses overwrite of asserted outputs).
7. Returns `BudgetApproveBinding` with exact approve command +
   `AuthorizationReference` (does **not** settle approval; does **not** mark
   Activity verified).

Pinned writers (no caller-chosen destinations):

| Relpath | Role |
|---|---|
| `onlywhen/bindings/typed-budget-patch.json` | Immutable patch input |
| `onlywhen/bindings/live-budget-input.json` | Immutable before-state |
| `onlywhen/bindings/apply_typed_budget_patch.py` | Reviewed executor |
| `onlywhen/bindings/budget-limit-patch.contract.json` | Contract |
| `budget.json` | Authorized output (created only by `run`) |

## Post-approval harness

`run_budget_patch_after_approval`:

- Never calls `approve`.
- Requires a chained approval event matching `approval.json`
  (`PLANTED_OR_EDITED_APPROVAL` otherwise).
- Re-checks authorization reference + contract hash + expiry.
- Runs `preflight` then `run` only.
- Asserts live `budget.json` financially equals `budget-after.json`.
- Does not mint verified Activity (OW-M1-08 / Outcome Check).

## Tests

`tests/test_onlywhen_approve.py` — module docstring is the test plan:

- Agents must not type `APPROVE`; happy path uses `tests.helpers.approve` only
- Production TTY gate + wrong-phrase refusal
- Dashboard read-only regression
- Planted approval without chained event cannot launch
- Coverage refusal regression
- Expiry / pinned-path / non-handoff patch refusals

## Non-goals (this ticket)

- Full Activity authorize → execute → verify machine (OW-M1-08)
- Replacing public `OutcomeCheckSuccess` mint with live verify wiring (OW-M1-08)
- Stop / revoke session (OW-M1-09)
- Private Answers minimization (OW-M1-10)
- Native non-TTY approve redesign
- Weakening coverage, Docker-proof refusals, TTY `APPROVE`, or the read-only
  dashboard
