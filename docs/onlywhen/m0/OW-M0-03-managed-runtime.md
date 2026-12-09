# OW-M0-03 — Managed agent runtime decision memo

**Status:** Accepted by Yahor 2026-12-09  
**Ticket:** OW-M0-03  
**Engine baseline:** RunSpecimen `0.2.0`  
**Recommendation label:** **docker** — **Accepted by Yahor 2026-12-09**  
**Related:** [`../agentgate-docker-comparison.md`](../agentgate-docker-comparison.md),
[`../adrs/OW-001-mac-app-runtime.md`](../adrs/OW-001-mac-app-runtime.md),
`src/runspecimen/isolation.py`, `docs/ISOLATION_IMAGE.md`

**Caveat (unchanged):** live Docker proofs have **not** been run. Protected
mode must **refuse** the protected-session badge until those proofs pass. This
acceptance does **not** claim any runtime proof.

This memo picks **one** managed runtime for OnlyWhen protected Mac sessions.
It is not a dependency merge and not a security guarantee. RunSpecimen remains
an orchestration / evidence layer; opt-in isolation backends confine or
relocate an approved argv — they are not an OS sandbox product.

---

## 1. What the repo actually implements

Discovery via `host_capabilities()` / `discover_tool()` and
`confinement_argv()` in `src/runspecimen/isolation.py`:

| Backend | Location | Platform | Image digest | What it does today |
|---|---|---|---|---|
| `none` | default | all | no | No confinement |
| `sandbox-exec` | Seatbelt profile writer + `/usr/bin/sandbox-exec` | darwin | no | Write confinement to workspace; **allows host `file-read*`**; network allow/deny |
| `bwrap` | bubblewrap argv | linux | no | `--ro-bind / /` + workspace bind; optional `--unshare-net` |
| `docker` | `docker run --pull never` | posix | yes (local inspect) | Bind-mount **workspace only**; optional `--network none`; never pulls |
| `podman` | same OCI shape as docker | posix | yes | Same as docker |
| `microvm` | `runspecimen-microvm` or `RS_MICROVM_LAUNCHER` | posix | yes (local file hash) | Operator-supplied launcher; engine does not configure a hypervisor |

Apps tree: Mac / iOS / holder UIs invoke the CLI; they do **not** implement a
second isolation stack. There is no OnlyWhen-specific agent runtime yet —
existing backends wrap the **approved payload**, not a branded managed agent
session.

External candidates named in the comparison doc (not in-engine): **Docker
Sandboxes** (microVM-style containment + host-managed MCP gateway),
**AgentGate** / **Docker MCP Gateway** (gateway / tool routing — not process
isolation).

---

## 2. Evaluation against protected-session proofs

Protected Mac sessions need the managed agent to be unable to:

1. Read the **host home**
2. Read **`.runspecimen` trust state**
3. Use **unrestricted network**

| Option | Host home | `.runspecimen` trust | Unrestricted network | Fit for Mac M0 |
|---|---|---|---|---|
| `sandbox-exec` | **Fails by design** — profile allows host reads | Writable only under workspace; reads of trust under workspace still possible | Can deny | Reject for protected badge |
| `bwrap` (current) | **Fails** — full host root is ro-bound | Readable if under workspace bind | Can deny via `--unshare-net` | Linux-only; not Mac product path |
| `docker` / `podman` (current) | **Plausible** — only workspace mounted into container | **Gap** — whole workspace bind includes `.runspecimen/` if present | Can deny via `--network none` | Best **in-engine** foundation; needs OnlyWhen mount exclusions |
| `microvm` | Depends on operator launcher | Depends on launcher mounts | Launcher `--network deny` | Stronger hypothesis; **no shipped launcher** in-tree |
| Docker Sandboxes (external) | Documented FS/process/network/credential boundaries | Must verify defaults vs immutable-input mode | Documented | Attractive long-term; **not integrated**; license/product terms TBD |
| Gateway-only (AgentGate / MCP Gateway) | N/A — does not confine host agent | N/A | N/A | **Insufficient** alone (comparison §3) |

### Written mounts / egress / credential exclusions (OnlyWhen docker profile)

Accepted by Yahor 2026-12-09: the protected managed-agent profile on top of the
existing `docker` backend must document and enforce:

**Mounts (allow)**

- Session **snapshot / grant** directory only (immutable copies selected by the
  human), bind-mounted read-only unless a later typed rehearsal explicitly
  mounts an app-owned copy RW.
- Minimal image rootfs from a **locally present**, digest-pinned image
  (`--pull never`; digest rechecked at preflight / run).

**Mounts (deny / never mount)**

- Host home (`$HOME`, `/Users/…`, `/home/…`)
- Host `.runspecimen/` trust / lease / keys / `events.jsonl` / `approval.json`
- Docker / Podman socket
- SSH agent socket, macOS keychain paths, browser profile dirs
- Cloud credential files (`~/.aws`, `~/.config/gcloud`, etc.)
- Arbitrary host paths outside the grant list

**Egress**

- Default: `--network none`
- Any exception requires an explicit allowlist recorded in coverage status
  (OW-M0-04); missing allowlist → no protected-session badge

**Credentials**

- No host secrets injected into the agent environment
- Brokered tools (if any) keep credentials **server-side** (gateway); agent sees
  tokens for the gateway only, never upstream passwords
- Engines keys under `.runspecimen/keys/` stay outside the agent mount

**Gap vs today’s OCI argv:** current `confinement_argv` mounts the full
workspace. That is acceptable for some payload demos; it is **not** sufficient
for the OnlyWhen agent proof until `.runspecimen` and non-grant paths are
excluded (or the agent root is a dedicated grant tree).

---

## 3. Recommendation

**Choose `docker` (existing RunSpecimen OCI backend) as the single managed
runtime for OnlyWhen protected Mac sessions — Accepted by Yahor 2026-12-09.**

Live Docker proofs remain outstanding; protected mode must refuse until they
pass. Do not claim containment from this acceptance alone.

Why this one:

1. Already implemented with digest pinning, `--pull never`, `--network none`,
   and fail-closed when the tool or local image is missing.
2. Mount shape can exclude host home (unlike `sandbox-exec` / current `bwrap`).
3. Docker Desktop is the practical Mac operator path; `podman` stays a compatible
   twin for Linux CI, not the Mac product choice.
4. `microvm` / Docker Sandboxes remain **follow-on** options once a launcher or
   product integration is proven — not the first recorded choice.
5. Gateways (AgentGate, Docker MCP Gateway) remain optional **tool-routing**
   layers only; they do not replace this runtime.

**Protected-mode rule:** if the docker tool is absent, the image digest drifts,
or mount/egress exclusions cannot be established, protected mode **refuses** the
protected-session badge and shows plain-language gaps (integration-only or
unprotected). Do not claim containment from source reading alone.

---

## 4. Proofs run in this Cloud Agent VM (2026-12-09)

Host: Linux Cloud Agent VM. Tools present: `bwrap` only.
`docker`, `podman`, `sandbox-exec`, and `runspecimen-microvm` were **absent**.

| Proof | Result | Notes |
|---|---|---|
| `host_capabilities()` discovery | **Ran** | `bwrap.available=true`; docker/podman/sandbox-exec/microvm `available=false` |
| Declared `docker` with tool missing | **Ran** | `effective_plan` → `PreflightError: isolation backend 'docker' was declared but is not available on this host` (fail-closed) |
| Current engine `bwrap` profile: host home | **Ran — FAIL** | With `--ro-bind / /`, process read `$HOME` (`.bashrc`) and paths outside workspace |
| Current engine `bwrap` profile: `.runspecimen` | **Ran — FAIL** | Workspace bind exposed `workspace/.runspecimen/trust.secret` |
| Current engine `bwrap` profile: network | **Ran — PASS (analogue)** | `--unshare-net`: TCP connect to `1.1.1.1:53` → `101` (unreachable) |
| Restrictive workspace-only analogue (tmpfs root, bind grant tree, tmpfs over `.runspecimen`, `--unshare-net`) | **Ran — PASS (analogue only)** | Host home missing; trust secret missing; network denied. **Not** the shipped docker backend |
| Real `docker` host-home / trust / network proofs | **Not ran** | No `docker` binary on this VM |
| Real `sandbox-exec` proofs | **Not ran** | Darwin-only; unavailable here |
| Real `microvm` / Docker Sandboxes proofs | **Not ran** | No launcher / product install here |
| AgentGate / MCP Gateway isolation proofs | **Not ran** | Gateways are out of scope for process isolation proofs |

**Honesty:** No docker runtime proof was claimed from reading `isolation.py`.
Because the recommended runtime’s adversarial proofs were **not** executed on a
live docker host, **protected mode must refuse** the protected-session badge
until those proofs are repeated on a Mac (or CI) with docker present and the
OnlyWhen mount exclusions applied.

Artifact log: Cloud Agent run notes under
`/opt/cursor/artifacts/ow-m0-03-runtime-proofs.log` (not committed).

---

## 5. Acceptance mapping (ticket checklist)

| Acceptance item | Memo disposition |
|---|---|
| Written mounts / egress / credential exclusions | §2 |
| Proof: no host home / no trust state / no unrestricted network | Partial: fail-closed + bwrap negatives + restrictive analogue; **docker proofs outstanding** |
| If proof fails → protected mode refuses | Explicit in §3–§4 |

## 6. Next engineering (out of scope for this docs spike)

- Implement OnlyWhen agent mount profile (grant-only; exclude `.runspecimen`)
- Repeat docker proofs on Developer ID Mac with Docker Desktop
- Wire coverage badge (OW-M0-04) to refuse when proofs / tool / digest fail
