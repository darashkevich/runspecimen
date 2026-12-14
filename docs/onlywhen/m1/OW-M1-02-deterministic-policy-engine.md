# OW-M1-02 — Deterministic policy engine (allow / propose-only / deny)

**Status:** Implemented (pure evaluators + table-driven tests)  
**Module:** `src/runspecimen/onlywhen_policy.py`  
**Depends on:** OW-M1-01 (`FIRST_PACK_OPERATIONS` in `onlywhen_schemas.py`)  
**Policy pack:** `first-pack-v1` / revision `1`

## Purpose

Map an operation (with a parsed resource identity) to allow / propose_only /
deny with **no model calls**. LLM or agent suggestions never grant or escalate
authority. Unknown operations deny. Payment, shell, and unrestricted-network
operations deny in the first pack.

**Current behaviour:** `evaluate_operation` decisions are keyed by **operation
name only**. `resource` is required, parsed, and recorded on
`PolicyDecisionResult` for audits, but `resource.kind` does **not** change the
decision (e.g. `budget_limit_patch` stays `propose_only` whether `kind` is
`budget_file` or `snapshot`). Unknown `resource.kind` values still fail closed
at parse time. Binding decisions to `resource.kind` is a known follow-up.

This ticket does **not** wire approve, dashboard, or protected-mode coverage.
Live Docker proofs remain outstanding; callers must keep
`runtime_isolation` unsupported until those proofs pass.

## Decisions

| Decision | Meaning |
|---|---|
| `allow` | May proceed under an existing grant without a new mutation authorization |
| `propose_only` | Agent may form a typed proposal; execution still needs TTY `APPROVE` |
| `deny` | Refused |

Agents never type `APPROVE` and never pass `--human-invoked`. The dashboard
stays read-only.

## First policy pack

| Operation | Decision | Notes |
|---|---|---|
| `read_snapshot` | `allow` | Read of a granted immutable snapshot |
| `rehearse_budget_patch` | `allow` | Write only to an app-owned rehearsal copy |
| `budget_limit_patch` | `propose_only` | Real budget mutation requires human authorize |
| unknown operation | `deny` | Fail closed |
| `payment_*` | `deny` | No live payments in first pack |
| `shell_*` | `deny` | No unrestricted shell |
| `unrestricted_network` / `network_unrestricted` | `deny` | No unrestricted egress |

`FIRST_PACK_OPERATION_DECISIONS` must cover every name in
`FIRST_PACK_OPERATIONS` (import-time assert).

## API

- `evaluate_operation(operation, resource, *, model_suggestion=None) → PolicyDecisionResult`
- `resource` may be a `PolicyResource`, `{resource_id, kind}` mapping, or id string
  (parsed into `PolicyResource`; kind validated against `KNOWN_RESOURCE_KINDS`,
  then ignored for the pack decision table)
- `model_suggestion`, when provided, is recorded as ignored and **cannot**
  upgrade `deny` → `propose_only` / `allow`, or `propose_only` → `allow`

## Tests

`tests/test_onlywhen_policy.py` — table-driven known ops, unknown → deny,
payment / shell / network → deny, model-suggestion non-escalation, invalid
inputs fail closed, coverage refusal regression (no model calls).

## Non-goals (this ticket)

- Snapshot ingestion / path escape (OW-M1-03) —
  see [`OW-M1-03-immutable-snapshot-ingestion.md`](OW-M1-03-immutable-snapshot-ingestion.md)
- Binding proposals into live `approve` (OW-M1-07)
- Weakening coverage or Docker-proof refusals
