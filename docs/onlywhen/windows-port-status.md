# Windows engine port status

Tracking document for porting the RunSpecimen Community engine so OnlyWhen can
ship a honest Windows `.exe`. See ADR OW-002 (`docs/onlywhen/adrs/OW-002-windows-support.md`
on the discovery branch) for the full inventory and phase plan.

## Phase 1 (this change) — done

- Cross-platform advisory file locking in `src/runspecimen/filelock.py`
  (`fcntl.flock` on POSIX; `LockFileEx` / `UnlockFileEx` via ctypes on Windows).
- Lease (`lease.py`), event-log append lock (`events.py`), Ed25519 keys lock
  (`pubkey.py`), and holder transaction lock (`execution_holder/_holder.py`)
  all route through `filelock`.
- Symlink refusal preserved on POSIX (`O_NOFOLLOW` / `lstat`); Windows also
  refuses reparse points/junctions (fail closed).
- **Lease unlink semantics differ:** POSIX `fcntl` locks the inode, so
  unlinking a held `execution.lock` lets another process create and lock a new
  inode at the same path (documented in `test_same_user_unlink_replaces_the_held_lease`).
  Windows `LockFileEx` keeps the open file unlinkable (`PermissionError` /
  WinError 32) until release — stricter path retention, not weaker exclusivity.
- POSIX-only features fail at **use** time with a clear
  `… is not yet supported on Windows` error instead of failing at import:
  signal/`killpg`/`setsid` process supervision, AF_UNIX holder sockets, and
  POSIX uid/mode permission checks. The `run` path (including digest/status
  flows that call `run_contract`) stays gated until Job Object supervision
  (phase 2).
- Non-required `windows-engine` CI job on `windows-latest` (Python 3.12) runs
  locking tests plus a platform-neutral subset; POSIX-only tests carry a skip
  marker. Existing Ubuntu/macOS jobs are unchanged.
- `pyproject.toml` classifiers stay `Operating System :: POSIX` until a later
  phase claims Windows support.

## Still left (later phases)

| Area | Notes |
|---|---|
| **Job Objects** | Replace process-group supervision (`killpg` / `setsid` / `PR_SET_PDEATHSIG`) with Windows Job Objects + Console cancel. |
| **Named pipes** | Port AF_UNIX holder adapter/daemon to `\\.\pipe\…` with Windows identity checks. |
| **ACLs** | Replace POSIX `0600`/`0700` (and Darwin `chmod +a`) with explicit DACLs. |
| **Isolation backends** | No `bwrap` / `sandbox-exec`; containers and/or explicitly labeled WSL2. |
| **UI** | Native WinUI 3 (or chosen shell) invoking frozen `runspecimen.exe`. |
| **Installer** | Signed `.exe` / MSIX (OW-004) only after lease/approve/run/verify is green on Windows CI. |

Windows is **not** supported for end users until those gates pass. Phase 1 only
proves locks + importable pure-logic paths.
