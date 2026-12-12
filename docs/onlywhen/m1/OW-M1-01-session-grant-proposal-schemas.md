# OW-M1-01 — Session / DataGrant / Proposal schemas

**Status:** Implemented (validators + fixtures)  
**Module:** `src/runspecimen/onlywhen_schemas.py`  
**Contract binding:** `contract_version: 1` (`CURRENT_CONTRACT_VERSION`)  
**OnlyWhen schema version:** `schema_version: 1`

## Purpose

Introduce versioned OnlyWhen domain objects that map onto existing RunSpecimen
contract `version: 1` bindings without changing the engine contract schema,
approve path, or protected-mode coverage gates.

Live Docker proofs remain outstanding; callers must keep
`runtime_isolation` unsupported in `coverage_status` until those proofs pass.
This ticket does **not** claim protected-session coverage.

## Objects

| Kind (`schema_kind`) | Role |
|---|---|
| `onlywhen.session` | Session id, user, agent, mode, runtime, policy revision, model destination, grant ids, start/expiry/revocation |
| `onlywhen.data_grant` | Resource id, immutable snapshot hash, origin, permitted ops, sensitivity, row/byte limits, retention, destinations |
| `onlywhen.proposal` | Id + **revision**, session/agent, typed operation, exact target + canonical args, hashes, effects, expiry, idempotency key |
| `onlywhen.authorization_reference` | Binds contract hash, proposal revision, policy, executor, resources, expiry, and approval artifact — **not** `approved: true` |

Every document carries `contract_version: 1` so OnlyWhen objects stay explicitly
bound to the supported RunSpecimen contract generation.

## Unknown-field policy

**Fail closed.** Unknown top-level or nested fields raise
`OnlyWhenSchemaError`. Values are never stripped silently. This matches
contract `version: 1` behavior in `docs/SCHEMA_COMPATIBILITY.md`.

`contract_version` is pinned to `CURRENT_CONTRACT_VERSION` (1), not the
engine's broader `SUPPORTED_CONTRACT_VERSIONS` set, so a future contract v2
is not auto-accepted by OnlyWhen documents.

First-pack `operation` / `permitted_operations` values are a closed set
(`budget_limit_patch`, `read_snapshot`, `rehearse_budget_patch`); unknown
names fail closed. Broader allow / propose-only / deny policy is OW-M1-02.

`Proposal.target.path` is a clean relative POSIX path
(`validate_onlywhen_relpath` in `onlywhen_schemas.py`). Symlink / hardlink /
escape checks against a workspace are in OW-M1-03
(`assert_proposal_target_path_safe` in `onlywhen_snapshots.py`).

## Proposal revision → authorization invalidation

1. A human-reviewed proposal starts at `revision: 1`.
2. Any edit via `revise_proposal(...)` returns a new object with
   `revision = previous + 1` and a **fresh** revision-derived
   `idempotency_key` (or an explicit new key; reusing the prior key fails).
   If revision `N` already holds `{proposal_id}-r{N+1}`, the omit-key path
   picks `{proposal_id}-r{N+1}-n` instead of reusing the prior key (P3).
3. An `AuthorizationReference` records `proposal_revision` at bind time.
4. `authorization_reference_valid(auth, proposal, *, contract_hash, now_unix)`
   requires both `contract_hash` and `now_unix` (fail closed — no silent skip)
   and returns **False** when id / revision / contract hash / expiry mismatch.

Opening a proposal card or displaying Terminal approve instructions does
**not** create or refresh an authorization reference.

## Fixtures (round-trip)

| File | Object |
|---|---|
| [`../fixtures/schemas/session.v1.json`](../fixtures/schemas/session.v1.json) | Session |
| [`../fixtures/schemas/data-grant.v1.json`](../fixtures/schemas/data-grant.v1.json) | DataGrant |
| [`../fixtures/schemas/proposal.v1.json`](../fixtures/schemas/proposal.v1.json) | Proposal revision 1 |
| [`../fixtures/schemas/authorization-reference.v1.json`](../fixtures/schemas/authorization-reference.v1.json) | Auth ref bound to revision 1 |

Tests: `tests/test_onlywhen_schemas.py` (no model calls).

## Non-goals (this ticket)

- Deterministic allow / propose-only / deny policy pack (OW-M1-02) —
  see [`OW-M1-02-deterministic-policy-engine.md`](OW-M1-02-deterministic-policy-engine.md)
- Snapshot ingestion / FS path escape enforcement (OW-M1-03) —
  see [`OW-M1-03-immutable-snapshot-ingestion.md`](OW-M1-03-immutable-snapshot-ingestion.md)
- Binding into live `approve` / dashboard UI (later M1 tickets)
- Weakening coverage or Docker-proof refusals
