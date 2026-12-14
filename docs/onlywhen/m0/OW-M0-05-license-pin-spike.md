# OW-M0-05 — License / pin spike (AgentGate and Docker components)

**Status:** Spike memo only — **not approved for production unless Yahor signs off**  
**Ticket:** OW-M0-05  
**Engine baseline:** RunSpecimen `0.2.0`  
**Rule for this pass:** Docs only. **Do not add dependencies.** Do not merge
gateway or sandbox packages into `pyproject.toml`, Mac helpers, or CI images.

Primary planning context: [`../agentgate-docker-comparison.md`](../agentgate-docker-comparison.md).
Public docs consulted (not penetration-tested): AgentGate npm/GitHub,
Docker MCP Gateway GitHub LICENSE, Docker Sandboxes docs.

---

## 1. Scope

Evaluate optional **integration** candidates named in the comparison doc:

| Component | Role vs OnlyWhen |
|---|---|
| AgentGate (`agentgate.org` / `monteslu/agentgate`) | Optional brokered-tool / write-queue **gateway** |
| Docker MCP Gateway (`docker/mcp-gateway`) | Optional MCP transport / tool governance |
| Docker Engine / Desktop (runtime used by OW-M0-03) | **Containment host** for managed agent (separate from gateways) |
| Docker Sandboxes (`sbx` / docs.docker.com/ai/sandboxes) | External microVM-style sandbox product (not in-engine) |

Distinguish unrelated projects that share the “AgentGate” name (e.g.
AgentGate-Database). This memo covers **monteslu/agentgate** only.

---

## 2. AgentGate

| Field | Finding (public sources, 2026-12-09) |
|---|---|
| Upstream | https://github.com/monteslu/agentgate · https://agentgate.org/docs |
| npm package | `agentgate` |
| Pin considered for spike | **`0.16.0`** (npm `version` / `package.json` on `main`) |
| License | **ISC** (`package.json` `"license": "ISC"`; README License section) |
| Maintenance | Active small project (npm updated 2026-02; GitHub default branch `main`; Node `>=18`). Single primary maintainer posture — treat bus-factor as residual |
| Enforcement path | Agents call AgentGate over REST/MCP; **reads** proxy immediately; **writes** queue for human UI approval; credentials stay on the gateway host |
| Failure mode | If gateway is down, misconfigured, or agent is not forced through it → tool calls fail **or** (worse) agent uses non-gateway paths and the UI under-reports risk |
| Gateway-bypass residual | **Restated:** a cooperating agent with shell, browser, or direct HTTP **bypasses** the queue entirely. AgentGate’s own security notes warn that filesystem access to the gateway host can read its database. OnlyWhen must not treat AgentGate alone as protected-session containment |

**Production stance:** optional spike only. **Not approved for production unless Yahor signs off.**

---

## 3. Docker MCP Gateway

| Field | Finding (public sources, 2026-12-09) |
|---|---|
| Upstream | https://github.com/docker/mcp-gateway |
| Pin considered for spike | Track a **specific git tag / release** at sign-off time (project is active; do not float `main`). Desktop-bundled plugin versions may differ from standalone CLI — pin both if used |
| License | **MIT** (repo `LICENSE`, Copyright (c) 2025 Docker) |
| Maintenance | Docker-backed open source; active issues/PRs; also ships via Docker Desktop MCP Toolkit. Sandboxes docs note the **Sandboxes MCP gateway is separate** from Desktop Toolkit settings |
| Enforcement path | MCP servers run under gateway policy; credentials/secret scanning and server isolation controls as documented by Docker — applies to **routed MCP** traffic |
| Failure mode | Gateway crash / policy misconfig → MCP tools unavailable; agent may fall back to non-MCP tools if the host agent is unrestricted |
| Gateway-bypass residual | **Restated:** Docker’s own security framing: tool governance ≠ host agent isolation. Shell/filesystem/browser outside MCP still bypass the gateway |

**Production stance:** optional MCP transport spike. **Not approved for production unless Yahor signs off.**

---

## 4. Docker Engine / Desktop (managed runtime host)

Tied to OW-M0-03 recommendation (`docker` backend). This is the **runtime**, not a
gateway.

| Field | Finding |
|---|---|
| In-repo surface | `src/runspecimen/isolation.py` + `isolation_image.py` — invokes local `docker` with `--pull never`, digest pin, optional `--network none` |
| License (Engine CE) | Docker Engine Community is generally **Apache-2.0** upstream; **Docker Desktop** is a separate commercial product with Docker’s subscription terms — operator must accept Desktop EULA where used on Mac |
| Maintenance | Mature; Mac Developer ID path typically uses Docker Desktop |
| Enforcement path | OS process → `docker` CLI → Linux VM (Desktop) → container with declared mounts/network |
| Failure mode | Missing `docker`, missing local image, or digest drift → RunSpecimen **fails closed** (`PreflightError`). Escape / hostile local image / compromised docker binary remain operator residual (`docs/ISOLATION_IMAGE.md`) |
| Pin practice | Pin **image digest** in the contract (`isolation.image` → recorded `isolation_image`); fingerprint the `docker` binary into the isolation plan (`tool_sha256`). Do not rely on floating tags at run time |

**Production stance for OnlyWhen protected sessions:** runtime choice is
**Accepted by Yahor 2026-12-09** (OW-M0-03). Live Docker proofs have not been
run; protected mode must refuse until they pass. Shipping still requires Mac
docker proofs and mount exclusions. This memo does **not** approve bundling
Docker Desktop or adding container SDKs to the engine package.

---

## 5. Docker Sandboxes (external product)

| Field | Finding |
|---|---|
| Docs | https://docs.docker.com/ai/sandboxes/security/isolation (and MCP gateway pages) |
| License / terms | Productized CLI (`sbx`); treat as **Docker product terms** + whatever open components it vendors — **re-check LICENSE and Desktop entitlement before any production pin** |
| Maintenance | Docker-published docs and tooling; evolving surface (login, MCP modes) |
| Enforcement path | MicroVM-style FS / process / network / credential boundaries for a managed agent; host-managed MCP gateway optional |
| Failure mode | Unavailable hypervisor / entitlement / image → sandbox will not start; must map to OnlyWhen protected-mode **refuse** |
| Residual | Supply-chain of sandbox image; default workspace sharing may not match immutable-input mode (comparison doc); still not a TEE |

**Production stance:** follow-on candidate after in-engine `docker`. **Not
approved for production unless Yahor signs off.** No install in this pass.

---

## 6. Gateway-bypass residual (explicit)

From comparison §3 and this spike:

1. Gateways only see traffic **routed through** them.
2. An unrestricted host agent can read `~/.ssh`, open a browser, or call APIs
   without entering AgentGate or MCP Gateway.
3. Therefore OnlyWhen coverage must separate **tool routing** from **runtime
   isolation**, and **refuse** the protected-session badge when containment is
   missing — even if a gateway queue looks healthy.

---

## 7. Decision table (no merge)

| Component | Spike pin (planning) | Add to repo now? | Yahor sign-off needed for production? |
|---|---|---|---|
| AgentGate | npm `agentgate@0.16.0` | **No** | **Yes** |
| Docker MCP Gateway | concrete release tag TBD at sign-off | **No** | **Yes** |
| Docker Engine/Desktop | digest-pinned images + tool fingerprint | Already optional via CLI; no new dep | **Yes** (protected-mode ship) |
| Docker Sandboxes | product version TBD | **No** | **Yes** |

**Bottom line:** recorded for planning only.
**Not approved for production unless Yahor signs off.**
