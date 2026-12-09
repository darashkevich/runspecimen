# AgentGate / Docker isolation comparison

**Status:** Discovery (docs only)  
**Purpose:** Answer the handoff requirement: compare gateway-style tools with
isolation backends, and record that **a gateway alone does not isolate an
unrestricted host agent**.

This is a planning comparison from public documentation and this repository’s
isolation design. Products were not penetration-tested here. Documentation
claims are not security guarantees. Avoid exclusivity claims.

Primary references (handoff): [AgentGate docs](https://agentgate.org/docs),
[Peta](https://docs.peta.io/), [Docker MCP Gateway security](https://github.com/docker/mcp-gateway/blob/main/docs/security.md),
[Docker Sandboxes isolation](https://docs.docker.com/ai/sandboxes/security/isolation),
plus RunSpecimen `docs/THREAT_MODEL.md` and `docs/ISOLATION_IMAGE.md`.

---

## 1. Two different control planes

| Approach | What it typically governs | What it does not govern |
|---|---|---|
| **Gateway** (AgentGate, Docker MCP Gateway, Permit MCP, etc.) | Tool / MCP / HTTP calls **routed through** the gateway; optional write queues; credential injection; audit of proxied traffic | Shell, browser, direct APIs, local file tools, or any agent path that **bypasses** the gateway |
| **Isolation / sandbox** (Docker Sandboxes, containers, microVMs, Seatbelt, bwrap) | Process filesystem, network, and sometimes credential boundaries for a **managed** runtime | Supply-chain trust of the image/runtime; perfect escape resistance; actions taken *outside* the sandbox |

OnlyWhen needs **both** for a protected session: reviewed tool routing *and*
containment of the agent process. Either alone is insufficient for the
protected-session badge.

---

## 2. Comparable tools (planning table)

| Tool | Documented overlap | Fit for OnlyWhen | Caveat |
|---|---|---|---|
| AgentGate (agentgate.org) | Self-hosted gateway; reads pass; writes queue; credentials server-side; MCP clients | Strong **integration** candidate for brokered tools | Bypass if agent not forced through gateway |
| Peta Core / Desk | Gateway policy + desktop approval UI | UX reference for desktop review | Approval UI ≠ RunSpecimen TTY binding |
| Docker MCP Gateway | Tool access, credential handling, secret scanning, server isolation controls | Possible MCP transport / governance layer | “Tool governance ≠ host agent isolation” (their own security docs emphasize limits) |
| Docker Sandboxes | MicroVM-style FS / process / network / credential boundaries | Candidate **containment backend** | Verify mounts and egress; default workspace sharing may not match immutable-input mode |
| OpenClaw / Claude Code native permissions | Read-only modes, tool deny, working-directory controls | Integrate and verify; do not blindly duplicate | Single-agent switches are not RunSpecimen receipts |
| LangGraph HITL | Pause / approve / resume in cooperating code | Workflow plumbing only | Not a device boundary |
| useagentgate.com | Hosted approval queues | Shows approval queues are substitutable | Separate product from agentgate.org |
| RunSpecimen opt-in backends | `bwrap`, `sandbox-exec`, `docker`/`podman`, `microvm` | Already in-engine; digest pinning for images | Default is `none`; not a universal sandbox claim |

Distinguish unrelated projects that share the “AgentGate” name (e.g.
AgentGate-Database) when opening tickets.

---

## 3. Why gateway-only fails the protected session

Scenario: user installs an agent with shell, browser, and filesystem tools, then
adds a personal-service gateway for “approvals.”

1. Reads/writes that go through the gateway can be queued and audited.
2. The same agent can `cat ~/.ssh/id_*`, open a browser session, or call a bank
   API **without** entering the gateway.
3. A UI that only shows gateway queues will under-report risk.
4. Therefore OnlyWhen must:
   - show **coverage status** separately for data scope, runtime isolation, tool
     routing, egress, and approval channel;
   - offer a clearly labeled **integration-only** mode when containment is absent;
   - **refuse** the protected-session badge (and fail closed for protected
     financial sessions) when the managed runtime cannot be established.

This matches the handoff: “A gateway only covers routed calls.”

---

## 4. Build vs integrate (recommendation)

| Build in OnlyWhen / RunSpecimen | Prefer integrate / reuse |
|---|---|
| Proposal schema, human-readable review, lifecycle binding | Mature MCP transport libraries |
| Coverage indicator and fail-closed protected mode | Spike AgentGate as optional brokered-tool front |
| Typed local patch executor + receipts | Spike Docker / existing `docker`|`podman`|`microvm` backends for agent containment |
| Evidence viewer on existing certificates | Operator-supplied microVM launcher where needed |

Do **not** implement a generic authenticated HTTP tunnel for the agent. Do not
mount Docker socket, SSH agent, host home, keychain, or `.runspecimen` trust
state into an untrusted runtime as writable data.

Pin versions and check license, maintenance, enforcement path, and failure
behavior before any production dependency decision. This document does not
approve a dependency.

---

## 5. Mapping to RunSpecimen isolation backends

| Backend | Useful for | Residual (engine docs) |
|---|---|---|
| `none` | Dev / unprotected demos | No confinement |
| `sandbox-exec` | macOS Seatbelt experiments | Deprecated by Apple; host reads/Mach lookup remain; not complete OS sandbox |
| `bwrap` | Linux bubblewrap workspace bind | Mount authority remains |
| `docker` / `podman` | Local image digest pin + network none unless allowed | Runtime compromise / escape remain; never pulls |
| `microvm` | Stronger containment hypothesis | Operator launcher; not a TEE product |

OnlyWhen’s first protected Mac demo should pick **one** verified managed runtime,
document mounts/egress, and fail closed if the tool or image digest drifts after
approval.

---

## 6. Differentiation hypothesis (not exclusivity)

Combined workflow to validate with users — not a market claim:

1. Consumer onboarding with explicit file grants and cloud disclosure.
2. Exact proposal + Terminal authorization (existing RunSpecimen lifecycle).
3. Independent Outcome Check / receipts.
4. Honest coverage indicator (gateway ≠ isolation).

AgentGate already documents queued writes; Peta documents desktop reviews;
Mirantis documents masking. Treat overlap as expected. Differentiate on
setup clarity, bounded local runs, and evidence users understand — then
**test** willingness to pay.
