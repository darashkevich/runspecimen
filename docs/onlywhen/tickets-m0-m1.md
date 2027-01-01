# OnlyWhen ordered M0 / M1 build tickets

**Status:** M0 architecture / ADRs / docker runtime accepted 2026-12-09 (live
Docker proofs outstanding); OW-M0-04 schema landed; OW-M1-01 schemas landed;
OW-M1-02 deterministic policy engine landed; OW-M1-03 immutable snapshot
ingestion landed; OW-M1-04 financial CSV fixture pack automation landed;
OW-M1-05 evidence-backed finding objects landed; OW-M1-06 budget proposal +
rehearsal landed; OW-M1-07 approve lifecycle dry integration landed;
OW-M1-08 Outcome Check / Activity wiring landed;
OW-M1-10 Private Answers privacy defaults landed

**Engine baseline:** RunSpecimen `0.2.0` final  
**Rules:** Preserve TTY `APPROVE`, read-only dashboard, no agent approve, no live
banking/payments, no signing/publishing in these tickets. Agents never type
`APPROVE` or pass `--human-invoked`.

Effort notes use relative sizing (S/M/L), not calendar estimates.

Dependencies flow **top to bottom**. Do not start a ticket until its
predecessors’ acceptance tests pass.

---

## M0 — Inspect, decide, fail-closed coverage

Exit gate: architecture/ADRs accepted by Yahor; one managed-runtime choice
recorded; adversarial host-read/write/network attempts demonstrated blocked **or**
protected mode refuses the badge.

**M0 progress (2026-12-09):** Architecture + ADRs + docker runtime choice
**Accepted by Yahor 2026-12-09**. Live Docker proofs have **not** been run;
protected mode must refuse until they pass (no runtime proof claimed). Coverage
status schema (OW-M0-04) is in `src/runspecimen/coverage_status.py` with unit
tests. M0 exit is **not** complete until docker proofs land **or** refuse path
is demonstrated end-to-end on a docker host.

### OW-M0-01 — Freeze discovery artifacts in-repo

**Deliverable:** This `docs/onlywhen/` discovery pass merged (architecture,
invariants, threat model, ADRs, AgentGate comparison, fixtures, tickets).  
**Acceptance**

- [x] `docs/onlywhen/README.md` indexes all artifacts
- [x] Engine identity stated as `0.2.0` and Mac app as `0.2.0 (17)` (no
      pre-release-as-current claims)
- [x] Docs-only diff (no product code) — satisfied by discovery / spike merges;
      later M0 tickets may add scoped product code (e.g. OW-M0-04)

**Size:** S · **Depends on:** —

### OW-M0-02 — Confirm stable identifier checklist in CI docs gate

**Deliverable:** Rely on existing CI hooks rather than inventing a parallel gate:
CI job **`release-check`** runs `python scripts/release_check.py`, which
executes `python -m unittest discover -s tests` and therefore includes
`tests.test_stale_rc_identity` (no stale pre-release identity outside the
allowlist) and `tests.test_qafix10_p3` (qualified “cannot approve through the
app” wording). Package / `CONFIRM_PHRASE` / `STATE_DIRNAME` stability is also
covered by that discover suite and release_check identity pins.  
**Acceptance**

- [x] `release-check` stays green with `tests.test_stale_rc_identity` and
      `tests.test_qafix10_p3` included in discover
- [x] No renames of `runspecimen`, `.runspecimen`, `APPROVE`, or confirm channels

**Size:** S · **Depends on:** OW-M0-01

### OW-M0-03 — Choose one managed agent runtime for protected Mac sessions

**Deliverable:** Decision record (amend OW-001 or short M0 note) picking one of:
existing `docker`/`podman`/`microvm`/`sandbox-exec` path, or an external
sandbox product spiked under the comparison doc.  
**Acceptance**

- [x] Written mounts / egress / credential exclusions
      (`m0/OW-M0-03-managed-runtime.md`) — **Accepted by Yahor 2026-12-09**
- [ ] Proof: agent cannot read host home, `.runspecimen` trust state, or use
      unrestricted network in the managed profile — **outstanding** (no live
      docker host in the spike VM; do not claim runtime proof)
- [x] If proof fails → protected mode **refuses** with plain-language gaps —
      policy recorded; coverage schema (OW-M0-04) refuses badge while
      `runtime_isolation` stays unsupported until proofs pass

**Size:** M · **Depends on:** OW-M0-01, comparison doc

### OW-M0-04 — Coverage status schema (UI + policy)

**Deliverable:** Schema for five coverage dimensions: data scope, runtime
isolation, tool routing, egress policy, approval channel.  
**Module:** `src/runspecimen/coverage_status.py`  
**Acceptance**

- [x] Unsupported dimension blocks protected-session badge
- [x] Integration-only mode label exists when gateway routing present without isolation
- [x] Unit tests for badge allow/deny matrix (no model calls)
      (`tests/test_coverage_status.py`)

**Size:** S–M · **Depends on:** OW-M0-03

### OW-M0-05 — License / pin spike notes for AgentGate and Docker components

**Deliverable:** Pinned-version evaluation memo (not a dependency merge).  
**Acceptance**

- [x] License, maintenance, enforcement path, failure mode recorded
- [x] Explicit “not approved for production” unless Yahor signs off
- [x] Gateway-bypass residual restated

**Size:** S · **Depends on:** OW-M0-01

### OW-M0-06 — Mac shell brand spike plan (OnlyWhen on `apps/macos`)

**Deliverable:** Implementation outline for navigation + empty states per handoff
visual system; no Store submit.  
**Acceptance**

- [x] Maps Overview / Data access / Private Answers / Proposals / Activity / Settings
- [x] States PTY approve sheet retained
- [x] References OW-001

**Size:** S · **Depends on:** OW-M0-01, OW-001

---

## M1 — Policy, snapshots, proposal schema (no unprotected mutations)

Exit gate: session/grant/proposal schemas + deterministic policy + safe snapshot
ingestion tests pass **without** model calls; synthetic CSV arithmetic fixtures
green; still **Analyze-only** toward sources (rehearsal may write app-owned copies).

### OW-M1-01 — Session / DataGrant / Proposal schemas

**Deliverable:** Versioned schema docs + JSON Schema or dataclass validators
mapped onto contract `version: 1` bindings.  
**Module:** `src/runspecimen/onlywhen_schemas.py`  
**Doc:** `m1/OW-M1-01-session-grant-proposal-schemas.md`  
**Acceptance**

- [x] Round-trip fixtures validate (`docs/onlywhen/fixtures/schemas/*.v1.json`,
      `tests/test_onlywhen_schemas.py`)
- [x] Unknown fields fail closed (documented; no silent strip)
- [x] Proposal revision invalidates prior authorization reference

**Size:** M · **Depends on:** M0 exit

### OW-M1-02 — Deterministic policy engine (allow / propose-only / deny)

**Deliverable:** Pure functions: operation + resource → decision; LLM output never
grants authority.  
**Module:** `src/runspecimen/onlywhen_policy.py`  
**Doc:** `m1/OW-M1-02-deterministic-policy-engine.md`  
**Acceptance**

- [x] Table-driven tests for known ops
- [x] Unknown ops → deny
- [x] Payment / shell / unrestricted network ops → deny in first policy pack

**Size:** M · **Depends on:** OW-M1-01

### OW-M1-03 — Immutable snapshot ingestion

**Deliverable:** Copy selected files into session snapshot store; hash; size bounds;
symlink/path escape tests.  
**Module:** `src/runspecimen/onlywhen_snapshots.py`  
**Doc:** `m1/OW-M1-03-immutable-snapshot-ingestion.md`  
**Acceptance**

- [x] Source file unchanged after import
- [x] Escape / symlink fixtures fail closed
- [x] Grant lists only selected paths

**Size:** M · **Depends on:** OW-M1-01

### OW-M1-04 — Financial CSV fixture pack automation

**Deliverable:** Tests over `docs/onlywhen/fixtures/` arithmetic.  
**Module:** `src/runspecimen/onlywhen_csv.py`  
**Doc:** `m1/OW-M1-04-financial-csv-fixture-pack.md`  
**Acceptance**

- [x] Nov rows sum to €39.00
- [x] History vector matches handoff
- [x] Duplicate / locale / refund warning hooks defined (even if parsers stubbed)
- [x] Mixed-currency without FX → visible warning, not confident total

**Size:** S · **Depends on:** OW-M1-03

### OW-M1-05 — Evidence-backed finding objects

**Deliverable:** Finding type with cited row ids + calculation trace.  
**Module:** `src/runspecimen/onlywhen_findings.py`  
**Doc:** `m1/OW-M1-05-evidence-backed-findings.md`  
**Acceptance**

- [x] November €39 finding cites three rows (€12, €18, €9)
- [x] Uncertain merchant match visibly labeled; candidate alias never rendered
- [x] No “verified savings” language in finding serializer
- [x] Template-only claim fields (no merchant free text in prose); digest finding IDs

**Size:** M · **Depends on:** OW-M1-04

### OW-M1-06 — Budget proposal + rehearsal-on-copy

**Deliverable:** Typed patch object €35→€40 / €1200→€1205; rehearsal writer for
`budget-rehearsal-copy.json`.  
**Module:** `src/runspecimen/onlywhen_budget.py`  
**Doc:** `m1/OW-M1-06-budget-proposal-rehearsal.md`  
**Acceptance**

- [x] Rehearsal output equals `budget-after.json` (financial / category state)
- [x] Real before-file unchanged
- [x] Proposal card fields: target, before/after, evidence, expiry, approval method
- [x] Opening card ≠ verified Activity state

**Size:** M · **Depends on:** OW-M1-02, OW-M1-05

### OW-M1-07 — Bind proposal to existing approve lifecycle (dry integration)

**Deliverable:** Generate contract + show exact `runspecimen approve …` command;
document human step; automate only preflight/run **after** a human-created
approval in test harness that uses the real TTY gate or documented test doubles
**without** weakening production gates.  
**Module:** `src/runspecimen/onlywhen_approve.py`  
**Doc:** `m1/OW-M1-07-approve-lifecycle-bind.md`  
**Acceptance**

- [x] Production approve path still requires interactive TTY + `APPROVE`
- [x] Dashboard remains read-only in regression
- [x] Planted approval without chained event cannot launch
- [x] Test plan states agents must not type `APPROVE`

**Size:** M–L · **Depends on:** OW-M1-06

### OW-M1-08 — Outcome Check wiring in Activity model

**Deliverable:** State machine UI model: proposed → awaiting auth → authorized →
executing → executed → verified (+ terminal failures).  
**Module:** `src/runspecimen/onlywhen_activity.py`  
**Doc:** `m1/OW-M1-08-outcome-check-activity.md`  
**Acceptance**

- [x] Distinct states for authorize vs execute vs verify
- [x] Green verified only after verify success fixture
- [x] Unknown outcome path requires reconciliation flag

**Size:** S–M · **Depends on:** OW-M1-07

### OW-M1-09 — Stop / revoke session semantics

**Deliverable:** End session revokes new grants; reports in-flight honestly.  
**Acceptance**

- [ ] Post-revoke snapshot read denied
- [ ] In-flight flag set when executor already started
- [ ] No silent authority increase after trial/expiry (hook for later trial work)

**Size:** S–M · **Depends on:** OW-M1-03

### OW-M1-10 — Privacy defaults for Private Answers (local preview)

**Deliverable:** Local minimization preview (aliases, field allowlist) without
sending network in default tests.  
**Module:** `src/runspecimen/onlywhen_private_answers.py`  
**Doc:** [`m1/OW-M1-10-private-answers-privacy.md`](m1/OW-M1-10-private-answers-privacy.md)  
**Acceptance**

- [x] Preview ≠ transmitted mark
- [x] Account identifiers absent from minimized fixture
- [x] Cloud mode requires explicit destination + field disclosure (fail if missing)

**Size:** M · **Depends on:** OW-M1-05

---

## Explicitly deferred past M1

| Item | Why |
|---|---|
| Windows engine port / `.exe` installer | OW-002 / OW-004 — large; after Mac slice |
| Mac notarized `.dmg` scripting + signing | Operator-owned signing; packaging after UX spike |
| Live connectors / payments | Out of scope |
| Native non-TTY approve redesign | Separate security design |
| Advisor Rooms / Decision Packs / Update Watch | Handoff later phases |
| App Store / TestFlight publish | Operator portal; OW-003/004 |

---

## Ordered checklist (execution sequence)

1. OW-M0-01  
2. OW-M0-02  
3. OW-M0-03  
4. OW-M0-04  
5. OW-M0-05  
6. OW-M0-06  
7. **M0 exit review**  
8. OW-M1-01  
9. OW-M1-02  
10. OW-M1-03  
11. OW-M1-04  
12. OW-M1-05  
13. OW-M1-06  
14. OW-M1-07  
15. OW-M1-08  
16. OW-M1-09  
17. OW-M1-10  
18. **M1 exit review** → schedule M2 (restricted runtime UI + synthetic E2E) per handoff backlog
