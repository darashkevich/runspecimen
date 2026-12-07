# ADR OW-002 — Windows support and engine port

**Status:** Proposed (discovery)  
**Date:** 2026-12-07  
**Deciders:** Yahor (wants a Windows `.exe` installer); engineering sizing below  
**Related:** `pyproject.toml` (POSIX classifier), `src/runspecimen/lease.py`,
`events.py`, `pubkey.py`, `run.py`, `run_supervisor.py`, `run_bind_exec.py`,
`holder_*.py`, `.github/workflows/ci.yml`

## Context

Yahor wants a Windows `.exe` installer for OnlyWhen. Today the RunSpecimen
engine is **POSIX-only**:

- `pyproject.toml` classifier: `Operating System :: POSIX` (no Windows classifier)
- README: “POSIX (`fcntl` leases)”
- CI: Ubuntu + macOS only — **no Windows jobs**
- Core concurrency and cleanup assume Unix primitives

Shipping a polished OnlyWhen Windows installer **before** the engine can hold a
lease, append events, and supervise a bounded run on Windows would be dishonest.

## Decision

1. **Mac-first OnlyWhen M0/M1 proceeds without a Windows engine.**
2. Document a **phased Windows port** of the Community engine (this ADR).
3. Treat a signed Windows installer as **blocked on** a green Windows CI matrix
   for lease / approve / run / verify, not merely on packaging tooling.
4. Do **not** claim Windows support in consumer copy until that gate passes.

### POSIX dependency inventory (Community engine + holder)

| Dependency | Where | Windows direction |
|---|---|---|
| `fcntl.flock` | `lease.py` (workspace exclusive lease), `events.py` (append lock), `pubkey.py` (`keys.op.lock`), holder lock paths | Replace with a lock abstraction: `msvcrt.locking` (limited), preferred **`portalocker`** / `pywin32` `LockFileEx` on a lock file; preserve fail-closed if lock unavailable; watch **inode vs path** unlink races (already documented for POSIX) |
| `signal.SIGINT` / `SIGTERM` / `SIGHUP` | `run.py`, supervisor paths | Map Console Ctrl handlers + explicit cancel; no SIGHUP equivalent |
| `os.killpg` / `os.setsid` / process groups | `run.py`, `run_supervisor.py`, `run_bind_exec.py` | **Windows Job Objects** to assign and terminate the payload tree; no `setsid` |
| Linux `PR_SET_PDEATHSIG` | `run_bind_exec.py` | Job Object + watcher process; document residual if watcher is killed |
| `O_NOFOLLOW` / symlink control-plane refusal | `paths.py`, `atomic.py`, `events.py`, keys | Use Windows open flags / reparse-point checks; refuse symlinks/junctions at control plane |
| `pwd` / `os.getuid` for approver identity | `approve.py` `local_approver()` | Already has non-POSIX `getpass.getuser()` fallback — harden against env spoofing with Win32 APIs |
| POSIX file modes `0600` / `0700` | keys, challenges, holder state | ACL APIs (`icacls` / `win32security`); document weaker semantics vs Unix modes |
| Darwin `chmod +a` ACLs | holder macOS path | N/A on Windows; separate DACL design for any holder port |
| `socket.AF_UNIX` + peer creds | `holder_adapter.py`, `holder_daemon.py`, `holder_io.py` | Named pipes (`\\.\pipe\…`) + Windows identity checks; large separate work (holder is already a distinct product) |
| PTY (`openpty` / `posix_spawn`) | Mac app approve sheet | Windows ConPTY for a future native UI; console `approve` works with real console TTY checks (`isatty`) |
| Isolation backends `bwrap`, `sandbox-exec` | `isolation.py` | Not available; prefer **Windows containers** or documented WSL2 *with honest labeling* (WSL2 ≠ native Windows confinement) |
| `docker`/`podman` backends | image digest pin | Feasible where Docker Desktop exists; still not a universal sandbox claim |
| Path conventions | workspace paths, `//` refusal tests | `pathlib` + careful drive/UNC handling; keep control-plane symlink/junction refusal |
| CI | `.github/workflows/ci.yml` | Add `windows-latest` matrix jobs once locks + supervisor land |

### Proposed port phases

| Phase | Scope | Honest sizing |
|---|---|---|
| W0 | Lock/path abstraction behind interfaces; feature-detect; keep POSIX default | **S–M** (focused PR series; high regression risk on lease/events) |
| W1 | Job Object process supervision + Console cancel; recovery parity tests | **M–L** (security-sensitive; mirrors GHSA cleanup work) |
| W2 | Approve / preflight / run / postflight / verify green on Windows CI | **M** after W0–W1 |
| W3 | Isolation story (containers and/or explicitly labeled WSL2 helper) | **L** |
| W4 | Windows UI shell (see below) + signed installer (OW-004) | **L** (parallelizable after W2) |
| W5 | Holder/daemon named-pipe port (optional; not required for Community TTY path) | **L** |

**Overall Community Windows engine + UI installer:** multi-milestone effort on the
order of a **substantial subsystem port** (locking, supervision, CI, isolation,
UI, signing) — **not** an M0/M1 OnlyWhen task and **not** a packaging-only week.
Re-estimate after a W0 spike that proves `Lease` + `EventLog` under concurrent
PowerShell workers.

### Windows UI stack (product shell)

| Option | Pros | Cons |
|---|---|---|
| **WinUI 3 / Windows App SDK** | Native look; modern packaging (MSIX) | Separate codebase from SwiftUI |
| **WPF** | Mature | Older UI stack |
| **Tauri / thin WebView2** hosting OnlyWhen UI | Faster visual parity with HTML prototype | Must still shell to CLI; Store/review and security boundary honesty |
| **WSL2 + reuse Mac-like flow** | Faster demo | Not a native `.exe` product; labeling risk |

**Recommendation for UI:** prefer a **thin native WinUI 3 shell** that invokes
`runspecimen.exe` (frozen), mirroring ADR OW-001 — after W2. Do not ship UI
that pretends Windows is supported while `fcntl` still fail-closes.

## Alternatives considered

| Option | Why rejected / deferred |
|---|---|
| Ship `.exe` installer wrapping WSL2 only | Misleads users expecting native Windows; OK only as explicitly labeled preview |
| Rewrite engine in Go/Rust for portability | Huge scope; abandons stdlib Python identity mid-product |
| Drop exclusive lease on Windows | Breaks core invariant; unacceptable |
| Block Yahor’s Windows ask forever | Product desire is real — sequence it after Mac vertical slice |

## Consequences

- Marketing and tickets: **Mac first**; Windows is a tracked port with gates.
- Any Windows spike lands behind abstractions without breaking POSIX CI.
- Installer choice (Inno Setup / NSIS / MSIX) is OW-004 and waits on W2+.

## Recommendation

**Defer full Windows support behind a phased engine port; size as a large
multi-milestone effort.** Do not gate OnlyWhen Mac M0/M1 on Windows. Prove
locks + Job Object supervision on CI before promising a signed `.exe` product.
