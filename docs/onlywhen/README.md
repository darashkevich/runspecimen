# OnlyWhen

**OnlyWhen** (capital O and W) is a consumer product direction on top of the
**RunSpecimen** engine: agents may analyze selected immutable copies and form
typed proposals; only a human in a real Terminal authorizes a concrete run with
`APPROVE`; execution and Outcome Check stay separate. Tagline: **AI proposes.
You decide.**

This folder is the entry point for that work. Engine identity here is
**0.2.0**. OnlyWhen M1 library modules live under `src/runspecimen/onlywhen_*.py`
in this tree (not a separate package or CLI). Architecture and ADRs are
**Accepted by Yahor 2026-12-09** (live Docker proofs outstanding; protected mode
refuses until they pass). This documentation authorizes **no** approvals,
merges, releases, deployments, signing, provisioning, purchases, or outreach.

## M1 status

| Ticket | Status | Module |
|---|---|---|
| [OW-M1-01](m1/OW-M1-01-session-grant-proposal-schemas.md) | Implemented | `onlywhen_schemas.py` |
| [OW-M1-02](m1/OW-M1-02-deterministic-policy-engine.md) | Implemented | `onlywhen_policy.py` |
| [OW-M1-03](m1/OW-M1-03-immutable-snapshot-ingestion.md) | Implemented | `onlywhen_snapshots.py` |
| [OW-M1-04](m1/OW-M1-04-financial-csv-fixture-pack.md) | Implemented | `onlywhen_csv.py` |
| [OW-M1-05](m1/OW-M1-05-evidence-backed-findings.md) | Implemented | `onlywhen_findings.py` |
| [OW-M1-06](m1/OW-M1-06-budget-proposal-rehearsal.md) | Implemented | `onlywhen_budget.py` |
| [OW-M1-07](m1/OW-M1-07-approve-lifecycle-bind.md) | Implemented | `onlywhen_approve.py` |
| [OW-M1-08](m1/OW-M1-08-outcome-check-activity.md) | Implemented | `onlywhen_activity.py` |

M0 notes and ADRs remain under [`m0/`](m0/) and [`adrs/`](adrs/). Ordered
ticket list: [`tickets-m0-m1.md`](tickets-m0-m1.md).

## Quickstart (library against repo fixtures)

There is **no** `onlywhen` CLI. Use the Python library from a checkout of this
tree (`PYTHONPATH=src`). The published PyPI `runspecimen==0.2.0` wheel does not
include these modules.

From the repository root:

```bash
PYTHONPATH=src python3 <<'PY'
from pathlib import Path
from decimal import Decimal
import json

from runspecimen.onlywhen_csv import (
    analyze_fixture_pack,
    handoff_history_matches,
    handoff_november_sum_matches,
)
from runspecimen.onlywhen_findings import november_finding_from_workspace
from runspecimen.onlywhen_schemas import (
    authorization_reference_valid,
    load_json_object,
    parse_authorization_reference,
    parse_data_grant,
    parse_proposal,
    parse_session,
)
from runspecimen.onlywhen_policy import evaluate_operation
from runspecimen.onlywhen_budget import (
    apply_typed_budget_patch,
    budget_documents_financially_equal,
    build_proposal_card,
    handoff_subscriptions_limit_patch,
    open_proposal_card,
    parse_budget_document,
)
from runspecimen.onlywhen_activity import activity_proposed

ROOT = Path(".").resolve()
FX = ROOT / "docs" / "onlywhen" / "fixtures"

pack = analyze_fixture_pack(ROOT)
assert handoff_november_sum_matches(pack) and handoff_history_matches(pack)

finding = november_finding_from_workspace(ROOT)
assert finding.amount == Decimal("39.00")

session = parse_session(load_json_object(FX / "schemas" / "session.v1.json"))
grant = parse_data_grant(load_json_object(FX / "schemas" / "data-grant.v1.json"))
proposal = parse_proposal(load_json_object(FX / "schemas" / "proposal.v1.json"))
# Clock before proposal.v1.json expires_at_unix (refuse if expired)
NOW = proposal.expires_at_unix - 1
auth = parse_authorization_reference(
    load_json_object(FX / "schemas" / "authorization-reference.v1.json")
)
assert authorization_reference_valid(
    auth, proposal, now_unix=NOW, contract_hash=auth.contract_hash
)

assert (
    evaluate_operation(
        "read_snapshot", {"resource_id": "stmt-1", "kind": "snapshot"}
    ).decision
    == "allow"
)
assert (
    evaluate_operation(
        "budget_limit_patch", {"resource_id": "budget-1", "kind": "budget_file"}
    ).decision
    == "propose_only"
)

before = parse_budget_document(
    json.loads((FX / "budget" / "budget-before.json").read_text(encoding="utf-8"))
)
after = parse_budget_document(
    json.loads((FX / "budget" / "budget-after.json").read_text(encoding="utf-8"))
)
patched = apply_typed_budget_patch(before, handoff_subscriptions_limit_patch())
assert budget_documents_financially_equal(patched, after)

card = build_proposal_card(proposal)
opened = open_proposal_card(card, now_unix=NOW)
assert opened.state == "card_opened" and opened.verified is False
assert activity_proposed(proposal).state == "proposed"

print(session.session_id, grant.grant_id, finding.finding_id)
PY
```

That path is read-only against the fixtures (in-memory budget patch; no live
`budget.json` promote). TTY `approve` → `preflight` → `run` → `postflight` →
promote → Outcome Check is covered by
`tests/test_onlywhen_approve.py` and `tests/test_onlywhen_activity.py` (tests
use `tests.helpers.approve`; agents must never type `APPROVE`).

### Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_onlywhen_*.py' -v
```

Or the full suite: `python3 -m unittest discover -s tests -v`.

## Precedence

1. [`handoff/OnlyWhen-Handoff.md`](handoff/OnlyWhen-Handoff.md) — current product
   decisions and UX. **Takes precedence** over older briefs in `handoff/`.
2. This folder — architecture, ADRs, threat model, fixtures, and M0/M1 tickets
   grounded in the **0.2.0** tree and the implemented M1 library modules.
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
- OnlyWhen M1 is library code in this tree; it is not a separate release or CLI.
