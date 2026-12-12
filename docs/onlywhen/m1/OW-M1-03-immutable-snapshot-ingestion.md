# OW-M1-03 — Immutable snapshot ingestion

**Status:** Implemented (nofollow copy + hash + grants + escape tests)  
**Module:** `src/runspecimen/onlywhen_snapshots.py`  
**Depends on:** OW-M1-01 (`DataGrant`, `validate_onlywhen_relpath`)  
**Related:** OW-M1-02 policy pack (`read_snapshot` allow)

## Purpose

Copy user-selected files into an **app-owned** session snapshot store, hash
each copy, enforce size bounds, and emit `DataGrant` objects that list **only**
the selected origins. Source paths are never written. No model calls. No
network.

Also closes the OW-M1-01 deferral for `Proposal.target.path`: string traversal
rules live in `validate_onlywhen_relpath`; workspace symlink / hardlink checks
are `assert_proposal_target_path_safe`.

## Store layout

```text
<workspace>/.runspecimen/onlywhen/sessions/<session_id>/snapshots/
  <resource_id>/<basename>     # regular-file copy (O_CREAT|O_EXCL|O_NOFOLLOW)
  snapshot_manifest.json       # entries + grants (selected origins only)
```

## Fail closed

| Check | Behavior |
|---|---|
| Absolute / `..` / `.` / backslash / unclean path | refuse |
| Symlink source or path component | refuse (`lstat` / `O_NOFOLLOW`) |
| Directory / fifo / device / socket | refuse |
| Hardlinked source (`st_nlink > 1`) | refuse |
| Per-file or total byte limit exceeded | refuse |
| Destination escapes store root | refuse |
| Source digest changes during ingest | refuse |

Copies are content clones (new inode). Destinations must not share an inode
with the source.

## API

- `ingest_selected_snapshots(workspace, session_id, selections, …) → SnapshotIngestResult`
- `assert_proposal_target_path_safe(workspace, path_str, …) → Path`
- `list_granted_origins(result)` — only selected paths
- Defaults: 1 MiB per file, 8 MiB total (`DEFAULT_*_BYTE_LIMIT`)

## Acceptance

- Source file unchanged after import
- Escape / symlink fixtures fail closed
- Grant lists only selected paths

## Tests

`tests/test_onlywhen_snapshots.py` (no model calls). Policy op-variant deny
tests live in `tests/test_onlywhen_policy.py` (PR #126 P3).

## Non-goals (this ticket)

- CSV arithmetic automation (OW-M1-04)
- Binding proposals into live `approve` (OW-M1-07)
- Weakening coverage, Docker-proof refusals, TTY `APPROVE`, or the read-only
  dashboard. Agents never type `APPROVE` or pass `--human-invoked`.
