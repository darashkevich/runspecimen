# OW-M1-09 — Stop / revoke session semantics

**Status:** Implemented (terminal revoke + store-layer tombstone + trial/expiry hook)  
**Module:** `src/runspecimen/onlywhen_session.py`  
**Depends on:** OW-M1-03 (`onlywhen_snapshots` dirfd store + grants)  
**Related:** OW-M1-01 (`Session.revoked_at_unix`), threat-model property 7 / E2

## Purpose

End an OnlyWhen session so **new grants are revoked immediately**,
**post-revoke snapshot reads are denied**, and **in-flight executor work is
reported honestly**. Provide a **trial/expiry authority hook** that refuses
silent capability increases (for later trial work).

Revocation is **terminal and monotonic**: once ended, no code path may clear
`revoked_at_unix`, re-add grants, or raise the authority ceiling. Ceiling
changes without a fresh human-approved grant flow may **only shrink**.

No model calls. No network. Never writes user sources. Does not weaken TTY
`APPROVE`, the read-only dashboard, or protected-mode coverage refusals.
Agents never type `APPROVE` or pass `--human-invoked`.

## Store layout

```text
<workspace>/.runspecimen/onlywhen/sessions/<session_id>/
  session.json              # Session document (grant_ids cleared on end)
  session_control.json      # grants_revoked / executor_started / in_flight /
                            # authority_ceiling
  revoked.tombstone         # create-once (O_CREAT|O_EXCL); never unlinked by APIs
  snapshots/                # OW-M1-03 immutable copies (store closed after revoke)
```

Control-plane I/O and granted-snapshot reads reuse snapshot **dirfd**
patterns: held directory fds, `O_DIRECTORY|O_NOFOLLOW` component walks, leaf
`O_NOFOLLOW`, parent path/`fstat` confirm. Path-following resolve/unlink is
refused.

## Semantics

| Event | Behavior |
|---|---|
| `end_session` | Writes tombstone first; sets `revoked_at_unix`; clears `grant_ids`; marks `grants_revoked` |
| `persist_session` after revoke | Fail closed if clearing revoke, re-adding grants, or raising ceiling |
| Executor already started | Sets `in_flight` (+ `in_flight_reported_at_unix`); never claims a clean stop |
| Post-revoke store open / re-ingest | Fail closed (`assert_session_store_not_revoked` / `_open_source_fd`) |
| Post-revoke / post-expiry `read_session_snapshot` | Fail closed (inclusive expiry: `now >= expires`) |
| Authority ceiling without `read_snapshot` | Snapshot reads denied |
| Invalid `now_unix` (negative / non-int / non-finite) | Fail closed |
| Trial / session expired or revoked | `evaluate_authority_after_trial_or_expiry` refuses new capabilities (only shrink); flags derived from session/control when provided |

Idempotent re-end preserves an existing `in_flight` flag (honesty bits are
never silently cleared).

## Tamper / E2 residual

**Covered (detectable, fail closed):**

- `session.json` / `session_control.json` rewritten to look active while
  `revoked.tombstone` remains → load / read deny (`inconsistent_revocation_state`)
- Session/control revoke bits disagree → deny
- Revoked session still listing `grant_ids` → deny
- Direct store open or re-ingest after tombstone → `OnlyWhenSnapshotError`

**Not covered (engine threat-model E2 residual):**

- A same-user attacker who **deletes** `revoked.tombstone` **and** rewrites
  `session.json` + `session_control.json` to a consistent active state
  (clear revoke bits; restore `grant_ids` and a `read_snapshot` ceiling)
  can forge local reads again. Snapshot store blobs need **not** be
  rewritten. Signatures / isolation (later) detect authenticity;
  Community OnlyWhen does not claim to stop same-user rewrite of
  `.runspecimen/`. Documented in `threat-model.md` (E2 / T8b).

## API

- `persist_session(workspace, session, …) → SessionControlState`
- `load_session` / `load_session_control` — dirfd JSON reads + tombstone consistency
- `mark_executor_started(workspace, session_id, *, now_unix)`
- `end_session(workspace, session_id, *, now_unix, executor_started=None) → EndSessionResult`
- `assert_snapshot_read_allowed` / `read_session_snapshot` — gated reads
- `evaluate_authority_after_trial_or_expiry` / `apply_authority_ceiling` —
  trial/expiry hook (only shrink; derive flags from session when provided)
- Snapshot store: `assert_session_store_not_revoked` / `session_has_revoke_tombstone`

## Acceptance

- Post-revoke snapshot read denied
- In-flight flag set when executor already started
- No silent authority increase after trial/expiry (hook for later trial work)

## Tests

`tests/test_onlywhen_session.py` (no model calls) — happy path, in-flight,
trial/expiry hook, inclusive expiry, persist-cannot-undo, store-layer
open/re-ingest, authority ceiling, invalid clocks, detectable tamper,
adversarial symlink / store-escape / parent TOCTOU, coverage refusal
regression.

## Non-goals (this ticket)

- CSV arithmetic (OW-M1-04) / findings (OW-M1-05)
- Live approve binding (OW-M1-07) or Activity UI state machine (OW-M1-08)
- Terminating a managed Docker runtime (later M2)
- Closing engine threat-model E2 (same-user full evidence rewrite)
- Weakening coverage, Docker-proof refusals, TTY `APPROVE`, or the read-only
  dashboard
