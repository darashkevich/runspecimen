# ADR OW-002 — Windows support and engine port

**Status:** Accepted by Yahor 2026-12-09  

**Date:** 2026-12-07  
**Deciders:** Yahor (wants a Windows `.exe` installer); engineering sizing below  
**Related:** `pyproject.toml` (POSIX classifier), `src/runspecimen/lease.py`,
`events.py`, `pubkey.py`, `run.py`, `run_supervisor.py`, `run_bind_exec.py`,
`holder_*.py`, `.github/workflows/ci.yml`

## Context

Yahor wants a Windows `.exe` installer for OnlyWhen. The Community engine remains
**POSIX-classified** for product claims, but **phase W0 is partly done** (PR #120):

- `pyproject.toml` classifier: still `Operating System :: POSIX` (no Windows claim yet)
- Cross-platform locks: `src/runspecimen/filelock.py` (`fcntl.flock` on POSIX;
  stdlib ctypes `LockFileEx` / `UnlockFileEx` on Windows — **not** portalocker/pywin32)
- Reparse-point / junction refusal on Windows; symlink/`O_NOFOLLOW` refusal on POSIX
- CI: Ubuntu + macOS `release-check`, plus non-required **`windows-engine`** on
  `windows-latest` (locking + platform-neutral subset)
- Process supervision (`killpg` / `setsid` / signals), AF_UNIX holder, and the
  approve→verify run path are still **gated** on Windows

Shipping a polished OnlyWhen Windows installer **before** Job Objects and a green
approve→verify path on Windows would be dishonest. See
`docs/onlywhen/windows-port-status.md`.

## Decision

1. **Mac-first OnlyWhen M0/M1 proceeds without a Windows engine.**
2. Document a **phased Windows port** of the Community engine (this ADR).
3. Treat a signed Windows installer as **blocked on** a green Windows CI matrix
   for lease / approve / run / verify, not merely on packaging tooling.
4. Do **not** claim Windows support in consumer copy until that gate passes.

### POSIX dependency inventory (Community engine + holder)

| Dependency | Where | Windows direction |
|---|---|---|
| Advisory file locks | `lease.py`, `events.py`, `pubkey.py`, holder `_transaction` via `filelock.py` | **Done in W0 (#120):** stdlib ctypes `LockFileEx`/`UnlockFileEx` on Windows; `fcntl.flock` on POSIX. Fail-closed symlink/reparse refusal. Note inode-vs-path unlink difference (POSIX can replace unlinked lock path; Windows keeps held path unlinkable) |
| `signal.SIGINT` / `SIGTERM` / `SIGHUP` | `run.py`, supervisor paths | Map Console Ctrl handlers + explicit cancel; no SIGHUP equivalent |
| `os.killpg` / `os.setsid` / process groups | `run.py`, `run_supervisor.py`, `run_bind_exec.py` | **Windows Job Objects** to assign and terminate the payload tree; no `setsid` |
| Linux `PR_SET_PDEATHSIG` | `run_bind_exec.py` | Job Object + watcher process; document residual if watcher is killed |
| `O_NOFOLLOW` / symlink control-plane refusal | `paths.py`, `atomic.py`, `events.py`, keys | **Partly done in W0:** Windows reparse-point/junction refusal via `filelock.assert_lock_target_safe`; keep fail-closed |
| `pwd` / `os.getuid` for approver identity | `approve.py` `local_approver()` | Already has non-POSIX `getpass.getuser()` fallback — harden against env spoofing with Win32 APIs |
| POSIX file modes `0600` / `0700` | keys, challenges, holder state | ACL APIs (`icacls` / `win32security`); document weaker semantics vs Unix modes |
| Darwin `chmod +a` ACLs | holder macOS path | N/A on Windows; separate DACL design for any holder port |
| `socket.AF_UNIX` + peer creds | `holder_adapter.py`, `holder_daemon.py`, `holder_io.py` | Named pipes (`\\.\pipe\…`) + Windows identity checks; large separate work (holder is already a distinct product) |
| PTY (`openpty` / `posix_spawn`) | Mac app approve sheet | Windows ConPTY for a future native UI; console `approve` works with real console TTY checks (`isatty`) |
| Isolation backends `bwrap`, `sandbox-exec` | `isolation.py` | Not available; prefer **Windows containers** or documented WSL2 *with honest labeling* (WSL2 ≠ native Windows confinement) |
| `docker`/`podman` backends | image digest pin | Feasible where Docker Desktop exists; still not a universal sandbox claim |
| Path conventions | workspace paths, `//` refusal tests | `pathlib` + careful drive/UNC handling; keep control-plane symlink/junction refusal |
| CI | `.github/workflows/ci.yml` | **`windows-engine` job exists** (#120, not required). Expand once Job Objects + approve→verify land |

### Proposed port phases

| Phase | Scope | Honest sizing |
|---|---|---|
| W0 | Lock/path abstraction; feature-detect; keep POSIX classifier | **Partly done (#120):** `filelock.py`, reparse refusal, `windows-engine` CI. Residual: broader path/ACL work |
| W1 | Job Object process supervision + Console cancel; recovery parity tests | **M–L** (still open; security-sensitive) |
| W2 | Approve / preflight / run / postflight / verify green on Windows CI | **M** after W1 (still open) |
| W3 | Isolation story (containers and/or explicitly labeled WSL2 helper) | **L** |
| W4 | Windows UI shell (see below) + signed installer (OW-004) | **L** (parallelizable after W2) |
| W5 | Holder/daemon named-pipe port (optional; not required for Community TTY path) | **L** |

**Overall Community Windows engine + UI installer:** still a **substantial
subsystem port** (supervision, full lifecycle CI, isolation, UI, signing) even
with W0 locks landed — **not** an M0/M1 OnlyWhen task and **not** packaging-only.
Next gate: Job Objects + approve→verify on `windows-engine`.

### Windows UI stack (product shell)

| Option | Pros | Cons |
|---|---|---|
| **WinUI 3 / Windows App SDK** | Native look; modern packaging (MSIX) | Separate codebase from SwiftUI |
| **WPF** | Mature | Older UI stack |
| **Tauri / thin WebView2** hosting OnlyWhen UI | Faster visual parity with HTML prototype | Must still shell to CLI; Store/review and security boundary honesty |
| **WSL2 + reuse Mac-like flow** | Faster demo | Not a native `.exe` product; labeling risk |

**Recommendation for UI:** prefer a **thin native WinUI 3 shell** that invokes
`runspecimen.exe` (frozen), mirroring ADR OW-001 — after W2. Do not ship UI
that pretends Windows is supported while process supervision and approve→verify
remain gated.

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

**Defer full Windows support behind the remaining phased port; size as a large
multi-milestone effort even with W0 locks landed.** Do not gate OnlyWhen Mac
M0/M1 on Windows. Prove Job Object supervision + approve→verify on
`windows-engine` before promising a signed `.exe` product.
