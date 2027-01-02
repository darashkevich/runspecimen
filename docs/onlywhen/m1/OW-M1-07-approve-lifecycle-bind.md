# OW-M1-07 — Bind proposal to existing approve lifecycle (dry integration)

**Status:** Implemented (contract generation + TTY command + post-approval harness)  
**Module:** `src/runspecimen/onlywhen_approve.py`  
**Depends on:** OW-M1-06 (`onlywhen_budget`), existing `approve` / `preflight` / `run`  
**Also reuses:** OW-M1-01 (`AuthorizationReference`), OW-M1-02 (`onlywhen_policy`),
OW-M1-03 path safety / dirfd patterns, OW-M1-05 findings validators via proposal cards

## Purpose

Generate a pinned RunSpecimen **contract** for the handoff typed budget patch,
surface the exact `runspecimen approve --workspace … --contract …` command,
document the **human** Terminal step, and automate **only** `preflight` →
`run` → `postflight` (then a leased dirfd promote of validated applied bytes)
after a human-created approval. Promote-only resume is
`promote_authorized_budget_patch` (no new approval; idempotent).

Production approve still requires an interactive TTY and the exact phrase
`APPROVE` (threat-model **T1**). No web / API / non-interactive approve path.
Agents never type `APPROVE` and never pass `--human-invoked`. Tests use the
documented `tests.helpers.approve` seam only. Settled approvals must keep
`confirm_channel=local_tty_approve` matching prepare; `remote_human_confirm`
is refused on run and promote even when the engine would accept it (**T8**).

Live Outcome Check sealing is OW-M1-08 (`onlywhen_activity`). Does not weaken
protected-mode coverage refusals or the read-only dashboard.

**Card-path only (not promote preconditions):** monthly-total citation
completeness (typed kind + certainty + evidence dates; never id/title),
digest `finding_id` surfaces (`finding-` + 64 hex), template-only claim
prose (no merchant free text outside evidence rows), and sealed
`workspace` evidence binding via `finding_from_dict_bound` /
`assert_evidence_bound` (refuse index-only reconstruction) are enforced
on the OW-M1-06 proposal-card / findings path. Prepare → approve → run →
promote does **not** require those card gates; promote preconditions
remain approval TTL/chain + local-TTY `confirm_channel`, approval-bound
seal, applied/after financial validation, and the leased at-most-once
event log.

## Acceptance (handoff / ticket)

| Check | Expected |
|---|---|
| Production approve path | Still requires interactive TTY + `APPROVE` (**T1**) |
| Confirm channel pin | Run/promote require `confirm_channel=local_tty_approve` matching prepare; `remote_human_confirm` / missing / unknown refused (**T8**) |
| Dashboard | Remains read-only in regression |
| Planted approval | Without matching chained event cannot launch (**T8**) |
| At-most-once promote | Event-log consume before mutate; resume idempotent (**T14**) |
| Test plan | States agents must not type `APPROVE` |

## Human step (display only — does not settle)

1. Open a real Terminal or PTY on this Mac (not a pipe, script, or agent).
2. Run the exact command from `BudgetApproveBinding.tty_approve_command`.
3. Type `APPROVE` exactly when prompted. Agents must never type or pipe it.
4. After approval settles, OnlyWhen may automate `preflight` → `run` →
   `postflight`, then promote validated applied bytes onto the live target
   under lease.

`HUMAN_APPROVE_STEPS` in the module is fixed product prose, not agent text.

## Non-destructive prepare

`prepare_budget_approve_binding`:

1. Requires an existing live `budget.json` and the handoff patch amounts.
2. Refuses expired proposals (`now_unix` required). Expiry is inclusive: a
   clock value equal to `expires_at_unix` is expired (`now >= expires_at`).
3. Keeps `budget_limit_patch` **propose_only** in policy until TTY approve.
4. Completes **digest + financial validation before any capture / binding
   writes**.
5. **Copies** live bytes into pinned
   `onlywhen/bindings/live-budget-input.json` (never moves/unlinks live).
6. Capture is **idempotent**: an existing capture with different bytes is
   refused (never overwritten).
7. Writes pinned patch JSON + reviewed executor + contract.
8. Leaves live `budget.json` **byte-identical** on every success and failure
   path of prepare.
9. Returns `BudgetApproveBinding` with exact approve command +
   `AuthorizationReference` (does **not** settle approval; does **not** mark
   Activity verified).

Pinned writers (no caller-chosen destinations):

| Relpath | Role |
|---|---|
| `onlywhen/bindings/typed-budget-patch.json` | Immutable patch input |
| `onlywhen/bindings/live-budget-input.json` | Immutable before-state copy |
| `onlywhen/bindings/apply_typed_budget_patch.py` | Reviewed executor |
| `onlywhen/bindings/proposal-seal.v1.json` | Approval-bound proposal seal (full canonical proposal digest covering every Proposal field including expiry, plus operation / target / money digests; covered by approval `source_hash`) |
| `onlywhen/bindings/budget-limit-patch.contract.json` | Contract |
| `onlywhen/applied/budget-applied.json` | Engine asserted output (created by `run`) |
| `onlywhen/applied/budget-applied.bound-sha256` | Bound applied digest + proposal/contract/before digests (written under promote lease before replace) |
| `budget.json` | Live target — **untouched by prepare**; replaced only by post-approval promote |

## Post-approval harness

`run_budget_patch_after_approval`:

- Never calls `approve`.
- Requires a chained approval event matching `approval.json`
  (`PLANTED_OR_EDITED_APPROVAL` otherwise).
- Re-checks authorization reference + contract hash + expiry + live digest.
- Recomputes the proposal seal (full canonical proposal digest of every
  Proposal field including expiry, plus operation / target / money digests)
  and compares to the approval-bound seal under source roots (not just the
  caller binding object).
- Runs `preflight` then `run` (writes pinned applied output only).
- Runs (or honors) contract **postflight** (`json_equals` /
  `source_unchanged`) **before** any live replace.
- Re-checks engine ``approval_is_valid`` (TTL + chained event) on every
  promote path and pins ``confirm_channel`` to prepare-recorded local TTY
  (**T1** / **T8**); expired/stale or remote-channel approval refuses with
  live intact (human must re-approve on a real TTY).
- **At-most-once promote** (**T14**) with the hash-chained event log as the
  trust anchor (same model as approvals), under workspace lease:
  1. dirfd `O_NOFOLLOW` + fstat read of applied bytes once; validate
     financial after-state, require the digest postflight certified, and
     bind to proposal/contract/before digests;
  2. durably append chained `promote_started` (fsync'd) bound to `run_id`,
     approval event hash, proposal/contract digests, and before/after digests
     **before any live mutation**;
  3. write those exact validated bytes via exclusive-create + write-loop +
     fsync + `rename` + parent dir fsync (parent fsync failures raise);
  4. append chained `promote_completed`.
  A `budget-promote.receipt.json` under the run state dir is only a derived
  convenience; its absence or presence never authorizes anything. Orphan
  receipts are ignored.
- If `promote_started` exists without `promote_completed` and live already
  equals the bound after-state, recovery appends `promote_completed` only
  (no mutation). If live still equals before (or anything else) after
  `promote_started`, refuse and require a fresh human approval — never
  re-apply.
- On any promote failure before `promote_started`, live stays byte-identical
  to the authorized before-state.
- Asserts live `budget.json` financially equals `budget-after.json`.
- Does not mint verified Activity (OW-M1-08
  `verify_and_seal_budget_activity` / Outcome Check).

`promote_authorized_budget_patch` (promote-only resume):

- Needs **no new approval document**, but the existing approval must still
  pass ``approval_is_valid`` (TTL / chain); requires phase `completed` or
  `postflighted`.
- Re-runs/honors postflight, then re-verifies under lease using the event-log
  consume protocol above (including recovery when live already matches the
  bound after-state).

## Tests

`tests/test_onlywhen_approve.py` — module docstring is the test plan:

- Agents must not type `APPROVE`; happy path uses `tests.helpers.approve` only
- Production TTY gate + wrong-phrase refusal
- Dashboard read-only regression
- Planted approval without chained event cannot launch
- Coverage refusal regression
- Non-destructive prepare: wrong digest / policy deny / expiry / abandon /
  mid-prepare interrupt each leave live intact
- Double prepare after failure never loses a unique input capture marker
- Promote safety: live edit between approval and promote refused; tampered
  applied refused with live intact; crash after `promote_started` before
  rename refused on retry; crash/fsync after rename recovers via
  `promote_completed` only then revert-replay refused; deleted/forged/orphan
  receipts never authorize; expired approval on resume refused

## Non-goals (this ticket)

- Full Activity authorize → execute → verify machine (done in OW-M1-08)
- Replacing public `OutcomeCheckSuccess` mint with live verify wiring
  (done in OW-M1-08)
- Stop / revoke session (OW-M1-09)
- Private Answers minimization (OW-M1-10)
- Native non-TTY approve redesign
- Weakening coverage, Docker-proof refusals, TTY `APPROVE`, or the read-only
  dashboard
