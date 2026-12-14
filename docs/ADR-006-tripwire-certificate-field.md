# ADR-006: Tripwire evidence as a core certificate field

## Status

Accepted (integration branch; documents existing schema choice).

## Context

Most additive features (reproduction, human presence, MCP pinning, hybrid PQ,
eval integrity, attest) keep their evidence in **sidecar** files and do not
extend `certificate.json`. Tripwire instead adds an optional top-level
`tripwire` object that is included in `certificate_id` material when present.

Moving tripwire to a pure sidecar would avoid extending the core certificate,
but would also mean a verifier that only checks `certificate.json` could miss
tampering of the canary/ledger claim unless every consumer learned a new
sidecar digest binding.

## Decision

Keep tripwire as an **optional, additive certificate field**:

1. Absent on legacy / non-tripwire receipts (backward compatible).
2. When present, bound into `certificate_id` via `certificate_id_material`
   (installed verifier and the audit-pack offline script must agree).
3. Full attestation also written under the run state directory as
   `tripwire_attestation.json` for inspection; the security-relevant claim for
   ordinary `verify` is the certificate-bound subset.

## Consequences

- Schema `CERTIFICATE_KNOWN_KEYS` includes `tripwire`.
- Offline / bundled verifiers must include `tripwire` in id material or they
  will false-accept tripwire tampering (parity tests required).
- Other features should continue to prefer sidecars unless the claim must be
  inseparable from the core receipt in the same way.
