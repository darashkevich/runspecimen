# OnlyWhen architecture map (current repository)

**Status:** Accepted by Yahor 2026-12-09  
**Caveat:** live Docker proofs have not been run, and protected mode refuses
the badge until they pass.

**Engine identity:** RunSpecimen `0.2.0` (final, published 2026-12-07)  
**Mac app candidate:** marketing **0.2.0**, build **(17)** (PR #122; matches engine)  
**Sources:** live tree under `src/runspecimen/`, `apps/`, `pyproject.toml`, `docs/RELEASE_IDENTITY.md`

Older handoff notes that treated a pre-release cut as “current” are stale for
version identity; use engine **0.2.0** and Mac app **0.2.0 (17)**.

---

## 1. Layered picture

```text
┌─────────────────────────────────────────────────────────────┐
│  OnlyWhen consumer UX (planned brand on existing shells)    │
│  Mac: apps/macos (SwiftUI)  ·  Phone: apps/ios (Observe)    │
└────────────────────────────┬────────────────────────────────┘
                             │ invoke / observe (no authority move)
┌────────────────────────────▼────────────────────────────────┐
│  RunSpecimen engine (trusted boundary)                      │
│  CLI binary: runspecimen  ·  package: runspecimen 0.2.0     │
│  Lifecycle: approve → preflight → run → postflight → verify │
│  State: .runspecimen/  ·  lease · events.jsonl · receipts   │
└────────────────────────────┬────────────────────────────────┘
                             │ optional opt-in isolation backend
┌────────────────────────────▼────────────────────────────────┐
│  Payload under test (NOT claimed OS-sandboxed by default)   │
└─────────────────────────────────────────────────────────────┘
```

Enforcement stays in the Python CLI. Swift UIs discover and invoke the engine;
they must not reimplement lease, approval, hashing, or certificate logic.

---

## 2. Engine — `src/runspecimen/`

| Area | Modules (representative) | Role |
|---|---|---|
| Entry / CLI | `cli.py`, `cli_expansion.py`, `__main__.py`, `present.py` | `runspecimen` argparse surface |
| Lifecycle | `approve.py`, `preflight.py`, `run.py`, `postflight.py`, `certificate.py`, `contract.py`, `state.py`, `recovery.py` | Authorize → recheck → execute → certify → verify |
| Trust substrate | `lease.py`, `events.py`, `paths.py`, `atomic.py`, `schema.py`, `hashutil.py` | Exclusive lease, hash-chained log, control-plane layout |
| Isolation (opt-in) | `isolation.py`, `isolation_image.py`, `tripwire.py`, `run_supervisor.py`, `run_bind_exec.py` | Backends `none` (default), `sandbox-exec`, `bwrap`, `docker`/`podman`, `microvm` |
| AuthN of receipts | `signing.py`, `pubkey.py`, `hybrid_pq.py`, `attest.py` | HMAC / Ed25519 / PQ hybrid / in-toto |
| Surfaces | `dashboard.py`, `companion.py`, `remote_confirm.py` | Read-only loopback dashboard; observe + Mac-armed remote confirm |
| Holder path | `execution_holder/`, `holder_*.py`, `native_bridge.py` | Separate Developer ID privilege product (not Community TTY approve) |

Package metadata (`pyproject.toml`): name `runspecimen`, version `0.2.0`,
`Operating System :: POSIX`, stdlib-only default install, script entry
`runspecimen = "runspecimen.cli:main"`.

### Core CLI commands (stable names)

`about`, `quickstart`, `init-demo`, `approve`, `preflight`, `run`, `postflight`,
`verify`, `status`, `validate`, `doctor`, `isolation`, `dashboard`, `companion`,
`remote-confirm`, `bundle`, `retain`, `digest`, `diff`, `abandon`,
`recovery-status`, plus evidence-expansion commands from `cli_expansion.py`
(`requirements`, `freshness`, `config`, `decisions`, `snapshot`, `usage`,
`coordination`, `eval`, `reproduce`, `human-presence`, `mcp-pin`, `attest`,
`audit-pack`, `hybrid-sign`, `scenes`).

---

## 3. Mac app — `apps/macos/`

| Piece | Path | Role |
|---|---|---|
| SwiftUI shell | `Sources/RunSpecimenApp/` | Workspace pick, lifecycle buttons, status / evidence screens |
| CLI bridge | `Services/CLIService.swift` | Spawns selected / bundled `runspecimen` |
| Approval UX | `Services/PTYApprovalSession.swift`, `Views/Sheets/ApproveSheet.swift` | Real PTY; **human types `APPROVE`**; app never injects the phrase |
| Core policy | `Sources/RunSpecimenCore/` | Channel policy, helper policy, process capture, biometrics helpers |
| Helper | `Helpers/`, `Scripts/freeze_helper.sh` | PyInstaller **onedir** engine for MAS / bundled builds |
| Docs | `README.md`, `APP_STORE.md`, `NOTARIZATION.md`, `docs/ADR-001`, `docs/ADR-002` | MAS primary docs; Developer ID notarized **zip** today (no checked-in DMG pipeline) |
| XcodeGen sync | `project.yml`, `Scripts/check_xcodeproj_sync.sh`, CI job `macos-xcodegen-sync` (PR #121) | Committed `project.pbxproj` must match XcodeGen 2.46.0 output |

Distribution channels (`DistributionChannel.swift`): `mas` (bundled helper
required, no PATH), `developer-id`, `local`. Local candidate marketing version
is **0.2.0 (17)** per PR #122 (not an App Store upload by itself).

**Related but separate Mac products**

| Tree | Role |
|---|---|
| `apps/macos-companion/` | Thin Mac helper UI for companion / remote-confirm challenge display |
| `apps/holder/` | Developer ID SMAppService daemon + AF_UNIX protocol; privilege path distinct from Store app |
| `apps/shared/` | Shared test fixtures (pairing golden JSON) |

---

## 4. iPhone Observe — `apps/ios/`

Bundle ID: `com.darashkevich.runspecimen.observe`.

**Observe-only product shape** (ADR-003 / ADR-004):

- **Can:** authenticated status / capabilities / health; refresh; request Mac
  attention; optional open-dashboard; Mac-armed remote human confirm (challenge
  + `APPROVE`) or refuse.
- **Cannot:** plugin-style approve/run/preflight/postflight; inject `APPROVE`
  unattended; advertise `can_approve`. Client rejects pairing if the Mac
  advertises approve/execute capabilities.

Shipping channel documented as **TestFlight / later**. Portal create/upload
remain operator-owned (`apps/ios/ASC_STATUS.md`).

---

## 5. Identifiers that must stay stable

OnlyWhen branding is a consumer layer. These RunSpecimen identifiers remain
stable during the design phase and should not be renamed casually:

| Kind | Stable value |
|---|---|
| Package / CLI | `runspecimen` |
| Product display (engine) | `RunSpecimen` |
| Engine version (current) | `0.2.0` |
| State directory | `.runspecimen/` |
| Lease files | `execution.lock`, `execution.meta.json` |
| Event log | `events.jsonl`, `events.append.lock` |
| Run artifacts | `approval.json`, `certificate.json`, `state.json`, captures |
| Keys dir | `.runspecimen/keys/` (+ `keys.op.lock`) |
| Contract schema | `version: 1` (`CURRENT_CONTRACT_VERSION`) |
| Receipt schema | current `2` (supported `{1,2}`) |
| Confirm channels | `local_tty_approve`, `remote_human_confirm` |
| Confirm phrase | exact `APPROVE` |
| HMAC algo id | `hmac-sha256-v1` |
| Ed25519 algo id | `ed25519-v1` |
| Workspace env | `RUNSPECIMEN_WORKSPACE` |
| Mac Store bundle | `com.darashkevich.runspecimen` |
| iOS Observe bundle | `com.darashkevich.runspecimen.observe` |
| Mac companion bundle | `com.darashkevich.runspecimen.companion` |
| Holder bundle / daemon | `com.darashkevich.runspecimen.holder` (+ `.daemon`) |
| Attest predicate | `https://runspecimen.dev/attestation/v1` |

Certificate known keys and event `type` vocabulary are defined in
`src/runspecimen/schema.py` and lifecycle modules; treat them as
compatibility-sensitive.

---

## 6. Existing vs new for OnlyWhen

| Capability | Status for OnlyWhen first flow |
|---|---|
| TTY approve → preflight → run → postflight → verify | **Existing** — reuse |
| Read-only dashboard | **Existing** — reuse; keep read-only |
| Companion observe + remote confirm | **Existing** — reuse as phone surface |
| Mac SwiftUI shell + PTY approve | **Existing** — evolve branding / UX |
| Financial CSV analysis, Private Answers, proposal cards | **Partial (OW-M1-04/05/06/10):** CSV fixture arithmetic + warning hooks in `onlywhen_csv.py`; evidence-backed findings in `onlywhen_findings.py`; proposal card + typed patch + rehearsal in `onlywhen_budget.py`; Private Answers local minimization preview in `onlywhen_private_answers.py` |
| Typed budget-file patch executor + rehearsal copies | **Partial (OW-M1-06/07/08):** typed patch + non-authoritative rehearsal-on-copy; dry approve binding with non-destructive prepare + postflight-gated leased dirfd promote (validated applied bytes + promote-only resume) in `onlywhen_approve.py`; Activity authorize→execute→verify + live Outcome Check seal in `onlywhen_activity.py` |
| Session / DataGrant / Proposal domain objects | **New (OW-M1-01)** — `src/runspecimen/onlywhen_schemas.py`; map onto contract `version: 1` |
| Managed restricted agent runtime with coverage badge | **New** — fail closed if containment missing |
| Windows engine + `.exe` installer | **Partial (W0):** stdlib `filelock.py` + `windows-engine` CI; approve→verify / Job Objects / installer still open — see ADR OW-002 / OW-004 and `windows-port-status.md` |
| OnlyWhen `.dmg` pipeline | **Not present** (Developer ID ships zip today) |

---

## 7. CI / platform matrix (today)

`.github/workflows/ci.yml`:

- Engine `release-check`: Ubuntu (Py 3.9–3.14) + macOS (Py 3.11, 3.14) — runs full `unittest discover` (includes `tests.test_stale_rc_identity`, `tests.test_qafix10_p3`)
- `macos-app`, `holder-swift`, `ios-observe` on macOS runners
- `macos-xcodegen-sync` (PR #121): `apps/macos/Scripts/check_xcodeproj_sync.sh`
- `windows-engine` (PR #120): `windows-latest` / Python 3.12 — locking + platform-neutral subset; **not** required for merge; process supervision still gated

`pyproject.toml` still classifies `Operating System :: POSIX`. Lease/event/key
locks use `src/runspecimen/filelock.py` (`fcntl.flock` on POSIX; ctypes
`LockFileEx` on Windows).
