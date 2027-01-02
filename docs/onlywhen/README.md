# OnlyWhen — discovery / design pass

**OnlyWhen** (capital O and W) is the planned consumer product built on the
**RunSpecimen** engine (`0.2.0`, released 2026-12-07). This folder holds the
discovery / design pass plus M0 progress notes. Architecture and ADRs are
**Accepted by Yahor 2026-12-09** (live Docker proofs outstanding; protected
mode refuses until they pass). Scoped product code for tickets such as
OW-M0-04 lives in the engine (`src/runspecimen/coverage_status.py`). M1
schema validators (OW-M1-01) live in `src/runspecimen/onlywhen_schemas.py`;
the deterministic policy engine (OW-M1-02) lives in
`src/runspecimen/onlywhen_policy.py`; immutable snapshot ingestion (OW-M1-03)
lives in `src/runspecimen/onlywhen_snapshots.py`; financial CSV fixture pack
automation (OW-M1-04) lives in `src/runspecimen/onlywhen_csv.py`;
evidence-backed findings (OW-M1-05) live in
`src/runspecimen/onlywhen_findings.py`; budget proposal + rehearsal (OW-M1-06)
live in `src/runspecimen/onlywhen_budget.py`; approve-lifecycle dry integration
(OW-M1-07) lives in `src/runspecimen/onlywhen_approve.py`; Outcome Check /
Activity wiring (OW-M1-08) lives in `src/runspecimen/onlywhen_activity.py`;
Private Answers privacy defaults (OW-M1-10) live in
`src/runspecimen/onlywhen_private_answers.py`.
This pass still authorizes **no** approvals, merges, releases, deployments,
signing, provisioning, purchases, or outreach.

Tagline: **AI proposes. You decide.**

## Precedence

1. [`handoff/OnlyWhen-Handoff.md`](handoff/OnlyWhen-Handoff.md) — current product
   decisions and UX. **Takes precedence** over older briefs in `handoff/`.
2. This discovery pass — current-repo architecture, ADRs, threat model, fixtures,
   and M0/M1 tickets grounded in the **0.2.0 final** tree.
3. Older planning notes inside `handoff/RunSpecimen-Public-Agent-Research-and-Build-Plan.md`
   and `handoff/agent-permissions-brief.md` that treated a pre-release cut as
   current are **stale** for version identity. Treat engine identity as **0.2.0**
   and the Mac app candidate as **0.2.0 (17)** (PR #122).

## Document index

| Document | Purpose |
|---|---|
| [`architecture.md`](architecture.md) | Current repo map: engine, Mac app + helper, iOS Observe, stable CLI/trust/receipt identifiers |
| [`approval-invariants.md`](approval-invariants.md) | Human-only Terminal authorization; dashboard read-only; separate authorize / execute / Outcome Check |
| [`threat-model.md`](threat-model.md) | OnlyWhen-scoped threat model on top of `docs/THREAT_MODEL.md` |
| [`agentgate-docker-comparison.md`](agentgate-docker-comparison.md) | Gateway vs isolation: a gateway alone does not isolate an unrestricted host agent |
| [`acceptance-fixtures.md`](acceptance-fixtures.md) | Synthetic CSV → budget edit → rehearsal → approval → bounded run → Outcome Check |
| [`tickets-m0-m1.md`](tickets-m0-m1.md) | Ordered M0/M1 build tickets with acceptance tests |
| [`m0/OW-M0-03-managed-runtime.md`](m0/OW-M0-03-managed-runtime.md) | Managed runtime decision: **docker** — Accepted by Yahor 2026-12-09 (live Docker proofs outstanding; protected mode refuses until they pass) |
| [`m0/OW-M0-05-license-pin-spike.md`](m0/OW-M0-05-license-pin-spike.md) | AgentGate / Docker license-pin spike (not approved for production without sign-off) |
| [`m0/OW-M0-06-mac-shell-brand-spike.md`](m0/OW-M0-06-mac-shell-brand-spike.md) | Mac shell brand spike plan on `apps/macos` (OW-001; plan only) |
| [`m1/OW-M1-01-session-grant-proposal-schemas.md`](m1/OW-M1-01-session-grant-proposal-schemas.md) | Session / DataGrant / Proposal / AuthorizationReference schemas (`onlywhen_schemas.py`; contract `version: 1` binding) |
| [`m1/OW-M1-02-deterministic-policy-engine.md`](m1/OW-M1-02-deterministic-policy-engine.md) | Deterministic allow / propose-only / deny policy pack (`onlywhen_policy.py`; no model authority) |
| [`m1/OW-M1-03-immutable-snapshot-ingestion.md`](m1/OW-M1-03-immutable-snapshot-ingestion.md) | Immutable snapshot ingestion (`onlywhen_snapshots.py`; hash, size bounds, escape/symlink fail-closed) |
| [`m1/OW-M1-04-financial-csv-fixture-pack.md`](m1/OW-M1-04-financial-csv-fixture-pack.md) | Financial CSV fixture pack automation (`onlywhen_csv.py`; €39 / history vector / warning hooks) |
| [`m1/OW-M1-05-evidence-backed-findings.md`](m1/OW-M1-05-evidence-backed-findings.md) | Evidence-backed finding objects (`onlywhen_findings.py`; cited rows + calculation trace; no “verified savings”) |
| [`m1/OW-M1-06-budget-proposal-rehearsal.md`](m1/OW-M1-06-budget-proposal-rehearsal.md) | Typed budget patch + proposal card + non-authoritative rehearsal (`onlywhen_budget.py`) |
| [`m1/OW-M1-07-approve-lifecycle-bind.md`](m1/OW-M1-07-approve-lifecycle-bind.md) | Bind proposal to TTY approve lifecycle; exact command + post-approval preflight/run/postflight + leased promote resume (`onlywhen_approve.py`) |
| [`m1/OW-M1-08-outcome-check-activity.md`](m1/OW-M1-08-outcome-check-activity.md) | Activity authorize→execute→verify state machine + live Outcome Check seal (`onlywhen_activity.py`); public OutcomeCheckSuccess mint closed |
| [`m1/OW-M1-10-private-answers-privacy.md`](m1/OW-M1-10-private-answers-privacy.md) | Private Answers privacy defaults (`onlywhen_private_answers.py`; local preview ≠ transmitted; cloud disclosure fail-closed) |
| [`windows-port-status.md`](windows-port-status.md) | Live W0 status from #120 (`filelock.py`, `windows-engine` CI); complements OW-002 |
| [`adrs/`](adrs/) | Architecture Decision Records OW-001 … OW-004 |
| [`fixtures/`](fixtures/) | Synthetic statement / budget sample files for the first flow |
| [`handoff/`](handoff/) | Original design handoff pack (planning context only) |

## ADR recommendations (summary)

| ADR | Recommendation |
|---|---|
| [OW-001 Mac app runtime](adrs/OW-001-mac-app-runtime.md) | **Evolve `apps/macos`** into the OnlyWhen Mac shell; keep the RunSpecimen engine and CLI boundary |
| [OW-002 Windows support](adrs/OW-002-windows-support.md) | **Defer full Windows support** behind Mac M0–M1; **W0 partly done** (#120: `filelock.py` + `windows-engine` CI). Job Objects / approve→verify still open |
| [OW-003 iPhone app](adrs/OW-003-iphone-companion.md) | **Extend `apps/ios` Observe** into an OnlyWhen-branded companion; stay observe / optional Mac-armed confirm only; ship via TestFlight then App Store |
| [OW-004 Installers](adrs/OW-004-installers.md) | Plan **Developer ID–signed notarized `.dmg`** (Mac), **signed `.exe` installer** (Windows, after port), **TestFlight** (iPhone). No signing or publishing in this pass |

## Non-claims

- No universal device-security, market-exclusivity, or “first of its kind” claims.
- No live banking, payments, trades, or real subscription cancellations in the first flow.
- Agents never type `APPROVE` and never pass `--human-invoked`.
- RunSpecimen remains an orchestration / evidence layer, not an OS sandbox.
