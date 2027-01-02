# Contract and receipt schema compatibility

This document defines how RunSpecimen versions JSON contracts and postflight
receipts (`certificate.json`). Unknown versions **fail closed**. HMAC
authentication remains a shared-secret MAC and is not a schema version by itself.

Evidence-layer sidecar documents (task manifests, evidence reports, freshness
reports, config bundles, decisions, snapshots, usage ledgers, coordination
plans, eval suites/results, fastpath configs, reproduction receipts,
human-presence receipts, MCP tool-pin receipts, hybrid signature receipts,
and Eval Integrity Mode `eval_integrity_contract` / `grader_spec` /
`eval_run_result` / `stability_report` / `benchmark_attestation`) use
`schema_kind` + `schema_version` + `artifact_digest` as defined in
`docs/ADR-005-evidence-expansion.md`, `docs/EVAL_INTEGRITY.md`, and
`docs/PQ_HYBRID_RECEIPTS.md`. Unsupported kinds/versions fail closed. They
do not replace `verify` and do not rewrite receipt `certificate.json` fields.

## Contract versions

| `version` | Status | Notes |
| --- | --- | --- |
| `1` | Current | Only supported contract schema. Required field. |

- Missing `version` → validation error (not assumed).
- Any integer other than a supported version → `ContractError` naming the
  unsupported value and pointing here.
- Forward compatibility: new optional fields may be added under the same
  version only when older engines that reject unknown fields are no longer
  required. Until then, unknown top-level or nested fields fail closed.
- Optional on version 1, accepted by `0.2.0` (and by `0.2.0rc15`+) and
  rejected by published `0.2.0rc12`: `isolation` (`backend` of `none`,
  `sandbox-exec`, `bwrap`, and — additively — `docker`, `podman`, or `microvm`,
  plus optional `network` and, for image backends, required `image`), optional
  `tripwire` (canary bait + allowed-host ledger; requires `sandbox-exec` or
  `bwrap`; see [TRIPWIRE.md](TRIPWIRE.md)), and `policy` (`id`, `path`,
  `sha256` of a workspace-local JSON file). Absent `isolation` means backend
  `none`. Image digests are recorded in the approval/event-log
  `isolation_image` object; they are not a new `certificate.json` top-level
  field. See [ISOLATION_IMAGE.md](ISOLATION_IMAGE.md).

## Receipt schema versions (`certificate.json`)

| `schema_version` | Status | Notes |
| --- | --- | --- |
| absent | Legacy v1 | Treated as `1`. Golden / pre-Phase-0 receipts. Verify fails closed unless a bound approval event or holder receipt is present. |
| `1` | Supported | Historical receipts. Same bound-approval rule: no silent `ok:true`. |
| `2` | Current | Written on every newly issued certificate. Binds `confirm_channel` into `certificate_id` when present. Unknown top-level certificate fields fail verify. |

- `schema_version`, when present, must be a JSON integer in the supported set.
- Unsupported or non-integer values → `CertificateError` with a migration hint.
- When `schema_version` is present on a certificate, it is included in the
  `certificate_id` hash material. Legacy certificates omit it from both the
  document and the hash material.
- New receipts may also include `isolation`, `policy`, `approver`, optional
  `evidence_attestation`, `confirm_channel`, and optional `tripwire` (exfiltration
  tripwire attestation; see [TRIPWIRE.md](TRIPWIRE.md)). Each key is part of
  `certificate_id` only when it is present. Historical receipts that omit them
  still recompute `certificate_id`, but verify refuses `ok:true` unless the
  chain has a bound approval event (or holder receipt) consistent with
  `approval.json` and the certificate. A bound approval event is a recorded
  local step, not cryptographic proof of a human. Do not rewrite an issued certificate to
  add them. Unknown top-level keys fail closed.
- `evidence_attestation` (when present) binds an evidence-report digest. It
  authenticates linked evidence bytes; it does not rewrite check outcomes or
  imply current applicability. Live `verify` semantics are unchanged.

### Issuance rules

New certificates always set `"schema_version": 2` and bind that value into
`certificate_id`. Verification still parses schema `1` and legacy certificates
without the field. Legacy receipts without a bound approval fail verify.

After the matching `certificate_issued` event, `verify_run_receipt` /
`_verify_issuance_ordering` accept **only** this trailing shape:

1. **zero** further events (plain engine receipts; final event remains
   `certificate_issued`), or
2. exactly one `promote_started`, or
3. exactly `promote_started` followed by `promote_completed`.

Each promote event must bind `campaign_id`, `run_id`, the chained approval
event hash, proposal id/revision, contract digest, `proposal_seal_sha256`
(lease-verified seal bytes digest), and before/after digests (exact key
allowlist). `after_digest` must equal the certified digest of the promoted
output: the certificate's `onlywhen/applied/budget-applied.json` entry, or its
only `output_digests` entry when that path is absent. `promote_completed` must
hash-chain-reference its `promote_started` with identical bindings. Refuse
uncertified promoted bytes, extras/duplicates,
reordered trails, legacy `onlywhen_budget_promoted`, foreign bindings,
unknown fields, or any other event type. Plain receipts without a promote
trail verify exactly as before.

### Migration rules

1. **Verify old receipts:** keep the workspace, outputs, and contract bytes that
   match the certificate; use a RunSpecimen build that lists the receipt’s
   schema in the supported set (legacy absent ≡ 1).
2. **Cannot “upgrade” an issued receipt:** do not rewrite `certificate.json` to
   add fields that change `certificate_id`. Issue a new run if you need a new
   schema.
3. **Future versions:** a new `schema_version` requires an explicit engine bump,
   golden fixtures, and a changelog entry. Engines that do not understand the
   version must refuse verification rather than skip fields.
4. **Evidence sidecars:** preserve historical evidence/freshness reports; mark
   applicability stale rather than rewriting outcomes. Requirement edits and
   source/runtime/policy changes invalidate applicability (`runspecimen freshness`).

## What versioning is not

- Package/`runspecimen --version` (engine release) is independent of contract
  and receipt schema versions.
- HMAC `sign` / `verify-signature` authenticates a certificate blob; it does not
  replace schema validation and does not provide non-repudiation.
- Live `verify` still rehashes contract, source, runtime, and outputs when
  requested; a matching `schema_version` alone never means “green verified.”
- `requirements`, `freshness`, `digest`, `diff`, `reproduce`,
  `human-presence`, `mcp-pin`, and `hybrid-sign` are separate from `verify`. A
  `reproduction_receipt` sidecar wraps an issued certificate; a
  `human_presence_receipt` sidecar binds a presence challenge to an existing
  approval; a `mcp_tool_pin_receipt` sidecar records pinned MCP tool-definition
  hashes and call match/mismatch; a `hybrid_signature_receipt` sidecar binds
  classical and/or optional PQ signatures to an existing certificate under a
  named algorithm suite. None of these add top-level certificate fields. See
  [REPRODUCTION_RECEIPTS.md](REPRODUCTION_RECEIPTS.md),
  [HUMAN_PRESENCE.md](HUMAN_PRESENCE.md), [MCP_PINNING.md](MCP_PINNING.md),
  and [PQ_HYBRID_RECEIPTS.md](PQ_HYBRID_RECEIPTS.md).
- **Tripwire is the intentional certificate-field exception** (not a sidecar):
  when enabled, a `tripwire` object is bound into `certificate.json` /
  `certificate_id` so the canary/ledger claim is tamper-evident with the core
  receipt. Historical non-tripwire receipts omit the field and still verify.
  Full attestation also lives at `tripwire_attestation.json` under the run
  state directory. See [TRIPWIRE.md](TRIPWIRE.md) and
  [ADR-006-tripwire-certificate-field.md](ADR-006-tripwire-certificate-field.md).

## Compatibility matrix (engine ↔ schemas)

| Engine release family | Contracts | Receipts |
| --- | --- | --- |
| 0.2.0-rc.10 and earlier | `version: 1` | Legacy (no `schema_version`) |
| Phase 0+ (this roadmap) | `version: 1` | Legacy **or** `schema_version: 1` |
| Evidence expansion (ADR-005) | `version: 1` + sidecar kinds | Receipt optional `evidence_attestation` |
| Eval Integrity Mode | `version: 1` + integrity sidecars | Unchanged receipts; HMAC envelope is a separate signed attestation file |
| 0.2.0rc15 approval binding | `version: 1` | `schema_version: 2` (current). Schema `1` and legacy still parse, then fail closed without a bound approval. |
