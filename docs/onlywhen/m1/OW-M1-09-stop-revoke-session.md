# OW-M1-09 — Stop / revoke session semantics

**Status:** Implemented (end session + gated snapshot read + trial/expiry hook)  
**Module:** `src/runspecimen/onlywhen_session.py`  
**Depends on:** OW-M1-03 (`onlywhen_snapshots` dirfd store + grants)  
**Related:** OW-M1-01 (`Session.revoked_at_unix`), threat-model property 7

## Purpose

End an OnlyWhen session so **new grants are revoked immediately**,
**post-revoke snapshot reads are denied**, and **in-flight executor work is
reported honestly**. Provide a **trial/expiry authority hook** that refuses
silent capability increases (for later trial work).

No model calls. No network. Never writes user sources. Does not weaken TTY
`APPROVE`, the read-only dashboard, or protected-mode coverage refusals.
Agents never type `APPROVE` or pass `--human-invoked`.

## Store layout

```text
<workspace>/.runspecimen/onlywhen/sessions/<session_id>/
  session.json              # Session document (grant_ids cleared on end)
  session_control.json      # grants_revoked / executor_started / in_flight /
                            # authority_ceiling
  snapshots/                # OW-M1-03 immutable copies (unchanged by stop)
```

Control-plane I/O and granted-snapshot reads reuse snapshot **dirfd**
patterns: held directory fds, `O_DIRECTORY|O_NOFOLLOW` component walks, leaf
`O_NOFOLLOW`, parent path/`fstat` confirm. Path-following resolve/unlink is
refused.

## Semantics

| Event | Behavior |
|---|---|
| `end_session` | Sets `revoked_at_unix`; clears `grant_ids`; marks `grants_revoked` |
| Executor already started | Sets `in_flight` (+ `in_flight_reported_at_unix`); never claims a clean stop |
| Post-revoke / post-expiry `read_session_snapshot` | Fail closed |
| Trial or session expired | `evaluate_authority_after_trial_or_expiry` refuses new capabilities |

Idempotent re-end preserves an existing `in_flight` flag (honesty bits are
never silently cleared).

## API

- `persist_session(workspace, session, …) → SessionControlState`
- `load_session` / `load_session_control` — dirfd JSON reads
- `mark_executor_started(workspace, session_id, *, now_unix)`
- `end_session(workspace, session_id, *, now_unix, executor_started=None) → EndSessionResult`
- `assert_snapshot_read_allowed` / `read_session_snapshot` — gated reads
- `evaluate_authority_after_trial_or_expiry` / `apply_authority_ceiling` —
  trial/expiry hook (no silent authority increase)

## Acceptance

- Post-revoke snapshot read denied
- In-flight flag set when executor already started
- No silent authority increase after trial/expiry (hook for later trial work)

## Tests

`tests/test_onlywhen_session.py` (no model calls) — happy path, in-flight,
trial/expiry hook, expiry deny, adversarial symlink / store-escape / parent
TOCTOU, coverage refusal regression.

## Non-goals (this ticket)

- CSV arithmetic (OW-M1-04) / findings (OW-M1-05)
- Live approve binding (OW-M1-07) or Activity UI state machine (OW-M1-08)
- Terminating a managed Docker runtime (later M2)
- Weakening coverage, Docker-proof refusals, TTY `APPROVE`, or the read-only
  dashboard
