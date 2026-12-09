# RunSpecimen: personal agent permissions and approval

Research and implementation brief for Grok Bot and Grok Build • 7 December 2026

## Decision

Proceed with a narrow prototype, not a claim of a new category. Read access plus human-approved writes already exists. The opportunity is an approachable, local-first experience that combines scoped access, understandable proposals, bounded execution, and verifiable receipts across supported agents.

Proposed promise: **Let your AI analyze. Decide exactly what it changes.**

First customer: a Mac user already running a supported AI agent who wants to inspect personal records without exposing the rest of their device or granting unrestricted account access. Start with financial CSV statements and a local budget-file update. Do not start with live payments or subscription cancellations.

This document is a proposed implementation plan, not a source-code audit or a certification of any competitor. Research used official documentation and project repositories. Products were not installed or penetration-tested; documentation claims do not establish effective security, adoption, or commercial success. “Grok Bot and Build” is interpreted as the user's research/planning and implementation collaborators, not as verified public integration APIs.

## Competitive research

| Tool | Documented overlap | Implication for RunSpecimen | Primary source |
|---|---|---|---|
| AgentGate, monteslu / agentgate.org | Self-hosted personal-service gateway; reads pass through, writes queue for approval; credentials retained server-side; MCP client support | Closest direct competitor. The basic pitch already exists. Evaluate as an integration candidate before building a generic service proxy | https://agentgate.org/docs and https://github.com/monteslu/agentgate |
| Peta Core and Peta Desk | Gateway policy enforcement, server-side credential injection, desktop approval application, audit capabilities | A desktop approval UI is also established. Differentiate through setup simplicity, bounded local runs, and evidence users understand | https://docs.peta.io/ |
| Permit MCP Gateway | Agent identities, delegated consent, policy checks outside the model, audit and approval capabilities | Identity and consent must be first-class; hiding tools alone is insufficient | https://agent.security/ |
| OpenClaw permission modes | Read-only sessions, omitted mutation tools, denied execution, approval-backed operations | Native agent controls compete with an add-on. Integrate with and verify native settings rather than duplicating them blindly | https://docs.openclaw.ai/gateway/permission-modes and https://docs.openclaw.ai/tools/multi-agent-sandbox-tools |
| Claude Code permissions | Fine-grained tool rules, working-directory controls, permission modes and sandbox interaction | A single-agent approval switch has limited differentiation. RunSpecimen must make a supported workflow clearer and more verifiable | https://code.claude.com/docs/en/permissions |
| Docker MCP Gateway | Tool access controls, credential handling, secret scanning, server isolation controls | Potential infrastructure component. Tool governance does not by itself isolate every action of a host agent | https://github.com/docker/mcp-gateway and https://github.com/docker/mcp-gateway/blob/main/docs/security.md |
| Docker Sandboxes | MicroVM isolation with filesystem, process, network and credential boundaries | Potential containment backend. Verify actual mount/egress settings; default workspace sharing is not our required immutable-input mode | https://docs.docker.com/ai/sandboxes/security/isolation |
| LangChain / LangGraph HITL | Pause tool calls, persist state, approve/edit/reject and resume | Useful workflow plumbing; an interrupt in cooperating application code is not a universal device boundary | https://docs.langchain.com/oss/python/langchain/human-in-the-loop |
| useagentgate.com | Hosted approval requests, Slack/Teams decisions, audit records and SDK integrations | Demonstrates that approval queues alone are easy to substitute. Separate product from agentgate.org despite the shared name | https://useagentgate.com/docs |
| Invariant Gateway | LLM traffic tracing, debugging and security inspection | Observability is adjacent; seeing a proposed call in model traffic is different from preventing execution at the resource boundary | https://invariantlabs.ai/blog/announcing-invariant-gateway |
| AgentGate-Database | Proposed Postgres changes, distinct approval and merge, revision conflicts, receipts | Useful design reference for stale-data checks and separating proposal, authorization and actual commit; another unrelated AgentGate project | https://github.com/AgentGate-Database/AgentGate |

### What the research changes

Do not position this as the first read-only agent gateway, the first human approval platform, or universal protection for installed agents. The promising combination is consumer onboarding, explicit data-sharing controls, an honest coverage indicator, and RunSpecimen's existing provenance/receipt model. This is a positioning hypothesis requiring user validation, not proof of an unoccupied market.

Do not classify operations solely by HTTP method or an MCP read-only annotation. Some POSTs are queries; some nominal reads trigger exports, paid work, tracking, or side effects. Use reviewed operation schemas and resource scopes. Treat tool descriptions and agent-supplied risk labels as untrusted input.

### Build versus integrate

Build the proposal schema, human-readable review, policy decisions, lifecycle binding, evidence viewer, and integration coverage checks. Reuse mature MCP transport libraries and an isolation backend. Spike AgentGate and Docker integration before implementing an account proxy. Choose dependencies only after checking license, maintenance, actual enforcement paths, and failure behavior at pinned versions; this research does not approve a dependency for production.

## Current RunSpecimen baseline

Current published identities (rechecked against the live tree): engine **0.2.0** final and Mac app candidate **0.2.0 (17)** (PR #122). Older planning notes that cited a pre-release cut as “current” are historical only.

The installed CLI describes one human-approved bounded local run, provenance binding, a workspace lease, hash-chained events, and certificates. Its lifecycle is approve → preflight → run → postflight → verify. It explicitly says it is not an OS sandbox. The dashboard is read-only; plugins and agents cannot approve through the app. Local TTY approval is primary; optional paired remote human confirmation is not TTY-equivalent.

The CLI also explicitly warns that a program running as the same user and able to edit RunSpecimen files can forge an approval record or run a job independently. Signing receipts can help detect authenticity problems afterward; it does not prevent that execution. This limitation must be addressed through isolation and protected authority, not marketing or extra log fields.

Preserve the current approval boundary. In the first release, review cards show the exact human terminal approval command. They do not introduce a web `/approve` endpoint or let an agent settle approval. A future native approval application requires a separate security design and a protected human authorization channel.

## Product modes and scope

| Mode | Allowed | Disallowed | Release |
|---|---|---|---|
| Analyze only | Read explicitly selected input snapshots; compute in disposable scratch; produce recommendations in the session UI | Change source records, access unrelated files, send messages, execute account actions | First usable slice |
| Approve one change | Prepare an exact local file patch; execute once after real human approval and successful preflight | Broad permission grants, changed payloads, arbitrary commands, approval reuse | Second usable slice |
| Connected accounts | Read selected resources via reviewed connectors; later propose specific external writes | Raw credentials in the agent; generic authenticated HTTP tunneling | Later, connector by connector |

“Analyze only” means no mutation of the user's source records or external services. Session scratch, bounded app-owned state, and audit events are necessary internal writes. Explain this once in onboarding. Saving a report outside the app-owned session area requires a distinct approved export.

Initial platform: macOS; select one agent during a compatibility spike based on its ability to run with genuinely restricted host/file/network access. Do not claim Grok Bot or Grok Build runtime support until verified. They can develop this feature independently of being supported consumer runtimes.

## Feature set

| Priority / ID | Feature | Acceptance condition |
|---|---|---|
| P0 / F01 | Guided session creation | User picks agent, selected files, model destination and mode; sees a plain-language permission summary before starting |
| P0 / F02 | Data grants | Only explicitly selected, size-bounded, hashed snapshots are exposed; path escape and symlink tests fail closed |
| P0 / F03 | Runtime containment | Agent cannot read host home, approval state, credentials or unrelated files, and cannot use unrestricted network, host sockets or GUI automation |
| P0 / F04 | Deterministic policy | Each known operation resolves to allow, propose-only or deny; unknown operations deny; LLM output never grants authority |
| P0 / F05 | Financial CSV demonstration | Imports show mapping, date/currency conventions, duplicates and parsing warnings; totals reconcile to imported rows |
| P0 / F06 | Evidence-backed findings | Each finding cites source rows and calculation details; estimates and uncertain merchant matches are visibly labeled |
| P0 / F07 | Coverage status | UI shows separately: selected-data scope, runtime isolation, tool routing, egress policy and approval channel; unsupported paths prevent a protected-session badge |
| P0 / F08 | Activity and stop | User sees reads, blocks and proposals; Stop revokes new work and terminates managed runtime where possible, accurately reporting anything already in flight |
| P0 / F09 | Privacy controls | No content telemetry by default; model destination disclosed; redacted logs; delete session and retention controls |
| P1 / F10 | Exact proposal cards | Show agent, target, before/after diff, reason, evidence, risks, expiry and approval method; agent prose cannot replace the actual payload |
| P1 / F11 | One bounded file change | Human approves an immutable contract; changed file, payload, policy or executor invalidates authorization; execution is serialized and verified |
| P1 / F12 | Durable receipts | States distinguish approved, executed and verified; record hashes, outcome, bounded output and verification result; tampering is detected within stated trust assumptions |
| P1 / F13 | Recovery | Crash/restart never silently repeats a committed change; uncertain outcomes require reconciliation |
| P2 / F14 | Read-only account connector | Add one provider only after scoped OAuth, credential isolation, revocation and operation semantics pass review |
| P2 / F15 | External action connector | Introduce one low-impact action with exact content/destination, provider idempotency if supported and an execution receipt |

Exclude payments, trades, tax filing, arbitrary shell approval, system administration, autonomous subscription cancellation, browser-wide control, blanket approve-all and remote approval redesign from the initial release. PDF/OCR and broad bank-format support follow the deterministic CSV slice.

## Architecture and enforcement

Separate the agent from authority:

1. A human-owned control surface creates data grants and reviews evidence. The existing dashboard remains read-only.
2. A trusted supervisor creates immutable input snapshots, starts a constrained runtime and owns policy state outside that runtime.
3. The agent receives only a restricted session identity, approved input access, bounded scratch and reviewed tool interfaces.
4. A proposal broker validates structured proposals and creates contracts. It cannot approve them through the app on the agent's behalf.
5. The existing human approval/lifecycle authorizes one exact run. A trusted executor performs the permitted change and emits evidence.

For the first file-change adapter, restrict execution to a typed patch operation on a user-selected output file, not a general shell string. If the current lifecycle requires a command, bind a fixed reviewed executor binary and immutable patch input in the contract. Confirm that this fits the real contract schema before implementation.

Managed runtime requirements: no host home/keychain/browser profiles; no mounted Docker socket, SSH agent or approval directory; read-only snapshots; bounded scratch; process/resource limits; denied arbitrary host loopback and network; only deliberately brokered model and tool traffic. Do not mount the project repository containing trust configuration into an untrusted runtime as writable data.

Cloud model consent is explicit: scoped financial data sent to an approved model endpoint still leaves the device. Domain allowlisting alone cannot stop exfiltration inside an allowed model request. A local-only mode must disable cloud model traffic; a cloud mode must specify what data the broker can forward and disclose the remaining exposure. Redaction is a data-minimization aid, not an anonymity guarantee.

An MCP gateway protects traffic routed through it. An unrestricted host agent can bypass it using shell, browser, direct APIs or other tools. Offer a clearly labeled integration-only mode for such clients, but never describe it as enforced device protection. If containment cannot be established, refuse the protected session and explain the missing control.

## Proposed data contract

These are new domain objects to map to the existing versioned contract, not claims about current APIs:

- Session: ID, user, agent identity/version, mode, runtime identity, policy revision, model destination, grants, start/expiry and revocation.
- DataGrant: resource ID, immutable snapshot hash, origin, permitted operations, sensitivity, row/byte limits, retention and allowed destinations.
- ToolDefinition: reviewed connector/executor identity and hash, operation schema/version, effect class, resource scope and result limits.
- Proposal: ID/revision, session/agent, typed operation, exact target and canonical arguments, preconditions, input/evidence hashes, expected effects, expiry and idempotency key.
- Authorization reference: binds contract hash, proposal revision, policy, executor identity, resources and expiry to the existing genuine human approval artifact. It is not a client-supplied `approved: true` field.
- Receipt: proposal/contract hashes, preflight/run/postflight/verify references, before/after hashes, timestamps, result and failure classification. Add authenticity signing only with a key unavailable to the agent and an independently trusted verifier.

Edits produce a new proposal revision and invalidate earlier authorization. On execution revalidate policy, expiry, revocation, source state and executable identity. Consume authorization atomically under the exclusive lease. Use safe filesystem operations against the validated object to avoid path/symlink races. Do not promise exactly-once behavior for external services that lack idempotency or a reliable reconciliation API.

Lifecycle: proposed → awaiting human authorization → authorized → preflight → executing → executed → verified. Terminal alternatives: rejected, expired, revoked, conflicted, failed or outcome unknown. Verification failure does not erase an already executed side effect. Recovery never treats silence or a crashed process as approval or success.

## First end-to-end demonstration

Use synthetic data initially. The human selects two bank CSVs, chooses local or disclosed cloud processing, and starts an Analyze-only session. The agent identifies recurring charges and explains annualized amounts, without claiming a recurring charge is definitely a cancellable subscription. The user opens a finding and sees the source rows and arithmetic.

The agent proposes updating one category limit in a separate local budget JSON file. The review card displays the exact diff. Nothing changes until the human completes existing terminal approval. The supervisor rechecks the file hash and applies the approved patch through the bounded executor. The user sees a verified receipt. A follow-up attempt to reuse approval, change the amount, read another file or call a payment API is denied.

Use decimal or integer-minor-unit arithmetic; preserve original currency and source values. Never aggregate different currencies without an explicit exchange-rate source and timestamp. Represent missing data as missing. Findings are observations and user-reviewable suggestions, not guaranteed savings.

## Delivery backlog

Effort estimates are provisional engineering days, not a release commitment; revise after repository discovery. Work sequentially where dependencies overlap. Grok Bot and Build should use separate owned files/branches if working concurrently.

| Milestone | Owner | Deliverables | Dependency / exit gate | Estimate |
|---|---|---|---|---|
| M0: inspect and decide | Grok Bot + Build | Repository/version map, current invariants, threat model, one supported runtime choice, reuse/license assessment | Locate real repo; demonstrate blocked host read/write/network attempts; record architecture decisions | 2–4 days |
| M1: policy and snapshots | Build | Session/grant/proposal schemas, deterministic policy, safe snapshot ingestion, migrations | M0; negative tests pass without model calls | 3–5 days |
| M2: useful read-only slice | Build; Grok Bot validates UX | Restricted runtime, CSV parsing, synthetic fixtures, findings with evidence, coverage display, stop/delete | M1; no unauthorized source mutation or data access in adversarial fixtures | 4–7 days |
| M3: bounded change | Build | Proposal cards, current TTY lifecycle integration, typed patch executor, stale-state checks and receipts | M2; all existing approval invariants retained | 4–7 days |
| M4: harden and pilot | Both | Recovery tests, privacy review, independent security review, installation instructions, usability study | M3; critical findings fixed before real financial data pilot | 4–8 days plus review availability |
| M5: expand | Decide after pilot | One reviewed read-only account connector; evaluate one external write later | Demonstrated user value and credible isolation | Re-estimate |

Do not advertise a generally secure public release merely because these estimates elapse.

## Security and correctness release gates

1. Agent cannot call approval, forge a usable authorization or read signing/connector credentials. Human chat saying “approved” does not settle local TTY approval.
2. Modified proposal, executable, input file, policy, destination or expired/revoked session blocks execution. Include mutation between check and use.
3. Replayed approval, concurrent execution, cross-session token reuse and restart retries cannot create an extra local commit.
4. Prompt injection in CSV cells, filenames, tool metadata and findings cannot expand grants or trigger an external action.
5. Traversal, symlink replacement, hardlink aliases and hostile CSV/formula content cannot escape scope. Exported spreadsheet-compatible values cannot become executable formulas accidentally.
6. Denied outbound traffic includes DNS, redirects, IPv6 and local endpoints as appropriate to the selected backend. No fallback to unsandboxed execution.
7. Model/provider outages, malformed responses, policy-store failures, receipt-write failures and disconnected approval surfaces fail closed; already-started effects are reported honestly.
8. Audit exports exclude credentials and raw financial content by default; altered receipt chains are detected. Document same-user tampering limitations and test the protected-state boundary.
9. CSV calculations reconcile on synthetic fixtures with refunds, duplicate rows, locale differences and mixed currencies. Unsupported formats produce visible warnings rather than confident totals.
10. Existing RunSpecimen regression checks pass; dashboard remains read-only, agents cannot approve through the app, and one approval does not authorize a swarm or multiple workspace runs.

## Pilot and product decision

Recruit 5–10 users who already use local agents. Test with synthetic data first, then opt-in minimized real data after security review. Observe time to first useful finding, setup completion, correct understanding of source scope/cloud disclosure, ability to explain an approval's exact effect, and number of unnecessary prompts. Track all unauthorized-effects test failures as release blockers, not as an average success rate.

Provisional pilot targets: 4/5 users finish supported setup without developer intervention, 4/5 can accurately explain what is shared and what can change, and 4/5 find at least one useful evidence-backed result. Validate willingness to pay after value is demonstrated. Pricing and adoption were not researched sufficiently to prescribe a subscription price.

Stop or narrow the product if isolation requires broad permanent host access, users cannot understand the consent surface, or an existing gateway plus a small RunSpecimen integration meets the need more cheaply. Consumer usability and evidence must earn the additional product layer.

## Handoff: Grok Bot

Read this brief and inspect the actual RunSpecimen repository before proposing code changes. Confirm engine **0.2.0** and Mac app **0.2.0 (17)** against the live tree (do not treat older pre-release notes as current). Produce: a current architecture map; preserved approval invariants; a threat model covering same-user tampering and gateway bypass; a decision on one supported managed runtime; a pinned-version integration/license comparison for AgentGate and Docker components; and acceptance fixtures for the first CSV-to-budget-file journey. Mark each item existing, reusable, new or unverified. Own the product/research/ADR documents. Do not create a new remote approval path or assume a named agent has an API. Hand Build small dependency-ordered tickets with measurable exits from this brief.

## Handoff: Grok Build

Inspect repository instructions, tests, lifecycle implementation and schemas. Begin on an isolated branch with M0/M1; preserve the current local TTY human approval and read-only dashboard. Implement a synthetic-data vertical slice: selected snapshots → constrained agent → evidence-backed findings → immutable budget-file proposal → existing genuine human authorization → bounded patch executor → verification receipt. Keep agent-controlled input separate from trusted policy and approval state. Prefer a reviewed existing isolation backend; refuse protected mode if it is unavailable. Do not add arbitrary shell execution, live financial actions, blanket grants or agent-callable approval. First deliver schemas, pure deterministic policy tests and scope-escape tests; then connect UI and runtime. Report code changes, actual tests, demonstrated enforcement boundaries and unresolved limitations. Do not claim the feature is production-ready based on a successful happy-path demo.

## Evidence notes

The linked sources are primary documentation/repositories retrieved on 7 December 2026. The installed CLI output supplied the current RunSpecimen summary and version. No repository checkout was inspected in preparing this brief, so file names, architectural fit, backward compatibility and implementation estimates remain provisional. The competitor table records documented capabilities, not independently verified security guarantees. Distinguish the unrelated products sharing the AgentGate name when opening tickets or evaluating dependencies.
