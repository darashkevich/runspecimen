# Spec — RunSpecimen Audit Pack (Evidence Pack PART B)

**Status:** Specified and implemented as `runspecimen audit-pack`.  
**Tier:** Paid / Team surface (local export; no billing gateway in-tree).  
**Depends on:** Community `bundle` / `retain`, and optionally PART A `attest`
(in-toto Statement v1 in DSSE).

## Honest positioning

The Audit Pack provides **verifiable evidence** of RunSpecimen's
human-approval, lease, allowlist, and audit controls.

It is **not**:

- a certification
- a claim of compliance (SOC 2, ISO 42001, EU AI Act, or otherwise)
- proof that the audited workload or agent output is correct

Control mappings are framed as **supporting evidence for** deployer-side
questionnaires — never **compliant with**.

If the same user/agent that ran the workload can reach signing keys and the
workspace control plane, pack contents remain **self-description**.

## Job

Produce one offline-verifiable archive a security / GRC reviewer can inspect:

1. Receipts, approvals, events, contract, and policy for one approved run
2. Optional in-toto/DSSE attestation (PART A)
3. Dependency-closure capture plus SBOM / AIBOM export
4. Control-mapping report (markdown + JSON)
5. Stdlib offline verifier

## CLI

```bash
runspecimen audit-pack build \
  --workspace . \
  --campaign-id <id> \
  --run-id <id> \
  --out /tmp/rs-audit-pack \
  [--contract path/to/contract.json] \
  [--chain] \
  [--no-attestation] \
  [--no-zip] \
  [--require-complete-controls]

runspecimen audit-pack verify --pack /tmp/rs-audit-pack
```

`--out` must be **outside** the workspace (same retention rule as `retain`).
`--require-complete-controls` fails closed when any mapped control lacks
backing evidence.

## Pack layout

```
pack_manifest.json         # digests of all other files; honesty notices
manifest.json              # incident bundle manifest
README.md
CONTROL_MAPPING.md
control_mapping.json
state.json / events.jsonl / approval.json / certificate.json
verify.json                # when the run is postflighted
contract.json              # when --contract is provided
policy.json                # when the contract binds a policy file
attestation.intoto.json    # when generated/copied from PART A
dependency_closure.json
sbom.cdx.json              # CycloneDX-shaped runtime SBOM
aibom.json                 # agent/run AIBOM-style export
offline_verify.py          # stdlib-only offline verifier
predecessors/...           # only with --chain
```

Never copy `remote_confirm_challenge.local` or pairing tokens.

## Control mapping

Machine-readable (`control_mapping.json`) and human (`CONTROL_MAPPING.md`):

| ID | Intent (supporting evidence for) |
| --- | --- |
| `OWASP-ASI01` | Human approval of elevated agent runs |
| `OWASP-ASI05` | Version-controlled auto-exec allowlist + audit of runs |
| `NIST-AGENT-ID-HITL` | Human-in-the-loop triggers |
| `NIST-AGENT-ID-MANDATE` | Signed / attenuated mandate (hash-bound contract) |
| `NIST-AGENT-ID-SHORT-LIVED` | Short-lived / revocable authorization (TTL) |
| `SOC2-CC-CHANGE-AUDIT` | Deployer questionnaire: change/execution audit trail |
| `ISO42001-HUMAN-OVERSIGHT` | Deployer questionnaire: human oversight |
| `EU-AIA-ART12-RECORDKEEPING` | Deployer-side Art. 12 record-keeping questionnaires |
| `EU-AIA-ART14-HUMAN-OVERSIGHT` | Deployer-side Art. 14 oversight questionnaires |

Statuses:

- `evidence_present` — backing artifacts are in the pack
- `evidence_missing` — fail closed; listed under `missing_evidence_ids`
- `evidence_optional_absent` — optional artifact not included

## SBOM / AIBOM

- **Dependency closure** — taken from certificate `runtime` provenance
  (executable, interpreter, optional linked libraries). No network.
- **SBOM** (`sbom.cdx.json`) — CycloneDX 1.5-shaped component list derived
  from that closure. Not a complete product SBOM or vulnerability scan.
- **AIBOM** (`aibom.json`) — RunSpecimen AIBOM 1.0 for one approved step
  (tooling, mandate/contract, runtime). Not a foundation-model card.

## Offline verify

`offline_verify.py` and `runspecimen audit-pack verify` check:

1. File digests in `pack_manifest.json`
2. `certificate_id` recomputation
3. Event hash chain
4. Control-mapping honesty fields (`supporting_evidence_for`,
   `not_a_compliance_claim`)

They do **not** recheck live workspace provenance. Use `runspecimen verify`
against the original workspace for that.

## Non-goals

- Generic observability product
- Shell firewall / invented OS sandbox
- Hosted remote execution
- Automatic compliance certification or auditor sign-off
