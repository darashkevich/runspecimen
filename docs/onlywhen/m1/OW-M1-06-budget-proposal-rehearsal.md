# OW-M1-06 — Budget proposal + rehearsal-on-copy

**Status:** Implemented (typed patch + proposal card + rehearsal writer)  
**Module:** `src/runspecimen/onlywhen_budget.py`  
**Depends on:** OW-M1-02 (`onlywhen_policy`), OW-M1-05 (`onlywhen_findings`)  
**Also reuses:** OW-M1-01 (`onlywhen_schemas` Proposal), OW-M1-03
(`onlywhen_snapshots` nofollow reads / path safety)  
**Fixtures:** `docs/onlywhen/fixtures/budget/`, `fixtures/schemas/proposal.v1.json`

## Purpose

Typed **budget patch** object for the first-flow change
(subscriptions limit **€35 → €40**, planned annual total **€1200 → €1205**)
plus a **rehearsal writer** that applies the patch only to an app-owned
`budget-rehearsal-copy.json`. Proposal **card** fields expose target,
before/after, evidence, expiry, and approval method. Opening the card never
marks Activity as verified.

No model calls. No network. Never mutates the real before-file from the
rehearsal path. Does not weaken TTY `APPROVE`, the read-only dashboard, or
protected-mode coverage refusals. Agents never type `APPROVE` or pass
`--human-invoked`. Live approve binding: see
[`OW-M1-07-approve-lifecycle-bind.md`](OW-M1-07-approve-lifecycle-bind.md).

## Acceptance (handoff / ticket)

| Check | Expected |
|---|---|
| Rehearsal output | Financially equals `budget-after.json` (limit €40, annual €1205) |
| Real before-file | Unchanged (€35 / €1200) after rehearsal |
| Proposal card fields | target, before/after, evidence, expiry, approval method |
| Opening card | ≠ verified Activity state |

## Typed patch

`TypedBudgetPatch` / `handoff_subscriptions_limit_patch()`:

| Field | Before | After |
|---|---|---|
| `subscriptions.limit_eur` | `35.00` | `40.00` |
| `planned_annual_total_eur` | `1200.00` | `1205.00` |
| `currency` | `EUR` | `EUR` (first pack; no silent FX) |

`apply_typed_budget_patch` is pure and fail-closed when the document’s
before-values do not match the patch. Unknown JSON fields refuse.
`Proposal.canonical_arguments` must equal the typed patch payload —
including **`currency`** (first pack: `EUR` only; no silent FX) —
agent prose cannot replace before/after (`assert_proposal_matches_patch`).
Money amounts must be **exact cents** (sub-cent values refuse).

Fixture `notes` are commentary and may differ across before / after /
rehearsal copies. Acceptance equality for the typed patch is the **money
and category state** (`budget_documents_financially_equal`), not byte-identity
of notes.

## Rehearsal-on-copy

`rehearse_budget_patch_on_copy`:

1. Evaluates policy `rehearse_budget_patch` on a
   `budget_rehearsal_copy` resource — must be `allow`.
2. Path-safety via `assert_proposal_target_path_safe` (dirfd / `O_NOFOLLOW`).
3. Reads rehearsal + before via `read_workspace_relpath_bytes`.
4. Refuses when the rehearsal copy is **financially divergent** from the
   before-file (stale/divergent copy) before applying the patch.
5. Applies the typed patch; refuses if result does not financially match
   `budget-after.json`.
6. Pre-computes pretty-printed output bytes and refuses when over
   `byte_limit` **before** mutating.
7. Atomically writes **only** the rehearsal path relative to a held,
   `O_NOFOLLOW`-verified parent directory fd (`openat` / exclusive temp /
   `os.replace` with dir fds / directory fsync) so a parent-component
   symlink swap after the safe reads cannot redirect the write.
8. Re-reads the real before-file and fails closed if bytes changed.
9. Labels the result `non_authoritative_rehearsal` (`authoritative=False`).

Symlink rehearsal targets, path escape, and writing the before-path as the
rehearsal destination refuse. The private `_seed_rehearsal_copy_from_before`
helper uses the same dirfd write path.

## Proposal card

`build_proposal_card` surfaces:

- **target** — path + sha256 from the Proposal
- **before/after** — from the typed patch (not free agent text)
- **evidence** — finding ids (+ content digests) from OW-M1-05 `Finding`s
- **expiry** — `expires_at_unix`
- **approval method** — `local_tty_approve` (display only; does not settle)

Attached findings are **carried as `Finding` objects** attached only by
`build_proposal_card` / `proposal_card_from_dict` (validate via
`finding_from_dict`, then bind via `finding_from_dict_bound` /
`assert_evidence_bound` against sealed workspace evidence). Direct
`ProposalCard(..., findings=non_empty)` construction is refused so an
evidence-unsafe card cannot bypass the factory. Display prose is
**always derived** from template-validated Finding fields (title, summary,
expression, step labels, kind, certainty, digest id) — never stored or
accepted as raw split fields (`proposal_card_from_dict` refuses
`finding_prose` input). Merchant aliases stay only on evidence rows.
`proposal_card_from_dict` requires an explicit `findings` key (empty array
allowed only when present and otherwise valid). Completeness for observed
amount-bearing `monthly_total` / `merchant_observation` findings uses typed
kind + certainty + evidence dates (never parses the finding id).
Reconstruction requires card `evidence` digests to match attached findings
and sealed `workspace` CSV loads (an `evidence_index` alone is refused).
Monthly observed-total citation completeness and digest `finding_id`
surfaces are **card-path gates** (findings + `build_proposal_card` /
`proposal_card_from_dict`); they are not preconditions of OW-M1-07
prepare/promote. When both `patch` and `before_after` are present they must
agree. Policy `budget_limit_patch` remains `propose_only`.

## Activity (card open ≠ verified)

`open_proposal_card(card, *, now_unix=…, workspace=…, proposal=…)` returns
`ActivityView` with `state=card_opened`, `verified=False`, and refuses
expired cards (`expires_at_unix <= now_unix`, i.e. `now >= expires_at`).
Expiry is inclusive: a clock value equal to `expires_at_unix` is expired.
Cards with findings require
`workspace` plus the sealed `proposal` so evidence binding, monthly
observed-total completeness, and proposal-card identity/money/target/expiry
binding re-run on open. Green verified requires a **live** Outcome Check
seal from OW-M1-08 `verify_and_seal_budget_activity` (public
`OutcomeCheckSuccess` mint is closed). The live token and verified seal are
registered in a per-process closure (importing former marker names is not
enough to forge). Direct `ActivityView` / `dataclasses.replace` cannot forge
verified. Money fields (limits / totals) refuse non-finite and negative
`Decimal` values at parse, dataclass `__post_init__`, and
`apply_typed_budget_patch`. Threat-model **T10**.

## Rehearsal pin / write surface

Public disk writers are only `rehearse_budget_patch_on_copy` (and the
private `_seed_rehearsal_copy_from_before` test helper). Both:

- treat before / after fixtures as **read-only**
- write **only** the pinned rehearsal-copy path
- refuse destination aliasing of before/after via realpath / inode / hardlink
- refuse caller-chosen relpaths and free-text notes overrides

`rehearse_budget_patch_on_copy` is further pinned to the handoff patch
amounts. Policy still decides by **operation table only** (open M1-02 P3)
— see threat-model **T14**.

## API

- `TypedBudgetPatch` / `BudgetDocument` / `BudgetCategory`
- `handoff_subscriptions_limit_patch` / `parse_typed_budget_patch`
- `parse_budget_document` / `load_budget_document_nofollow`
- `apply_typed_budget_patch` / `budget_documents_financially_equal`
- `patch_from_proposal` / `assert_proposal_matches_patch`
- `build_proposal_card` / `ProposalCard` / `proposal_card_from_dict`
- `open_proposal_card` / `ActivityView` / `activity_state_is_verified`
- Live verified seal: see OW-M1-08 `verify_and_seal_budget_activity`
  (public `OutcomeCheckSuccess` mint closed)
- `rehearse_budget_patch_on_copy` / `RehearsalResult`
- `_seed_rehearsal_copy_from_before` (private test helper; not in `__all__`)

Findings helpers used: `finding_from_dict`, `finding_from_dict_bound`,
`serialize_finding`.

## Tests

`tests/test_onlywhen_budget.py` (no model calls) — handoff amounts,
rehearsal matches after + before unchanged, symlink refusal, card fields,
canonical-args tamper refusal, card-open ≠ verified, coverage refusal
regression.

## Non-goals (this ticket)

- Binding proposals into live `approve` (done in OW-M1-07)
- Full Activity authorize → execute → verify machine (done in OW-M1-08)
- Stop / revoke session (OW-M1-09)
- Private Answers minimization (OW-M1-10)
- Policy `resource.kind` / path binding for authority (open P3 from OW-M1-02;
  this ticket evaluates known ops but does not close that P3)
- Weakening coverage, Docker-proof refusals, TTY `APPROVE`, or the read-only
  dashboard
