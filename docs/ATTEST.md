# Open attestation export (`runspecimen attest`)

`runspecimen attest` exports a verified RunSpecimen run as a standard
[in-toto Statement v1](https://github.com/in-toto/attestation) inside a
[DSSE](https://github.com/secure-systems-lab/dsse) envelope, using a
RunSpecimen-specific predicate. Optional anchoring (RFC 3161 timestamp and/or
Rekor) is network-gated and offline-friendly when omitted.

The paid [Audit Pack](SPEC_AUDIT_PACK.md) (`runspecimen audit-pack`) can include
this attestation alongside receipts, dependency closure, SBOM/AIBOM, and a
control-mapping report. Pack contents are supporting evidence for deployer-side
questionnaires — never a compliance claim or certification.

## Honest limits

| Proves | Does **not** prove |
| --- | --- |
| A verified run receipt was packaged as an in-toto/DSSE attestation under the recorded contract, lease, isolation residual, and output digests | Absolute non-repudiation |
| Optional anchors were requested and recorded when network flags succeed | That TSA / Rekor operators are trustworthy |
| | That the workload or agent output is correct |
| | That the signing key was unavailable to the same user/agent |

**Self-description:** if the agent and the signing key run on the same machine
under the same user, the attestation is self-description, not independent
proof. Treat it as evidence for audit trails, not as absolute non-repudiation.

RunSpecimen remains tamper-evident provenance / attestation infrastructure. It
is not an OS sandbox. Default `isolation.backend` is `none`.

## CLI

After `approve → preflight → run → postflight → verify` (optional `sign`):

```bash
runspecimen attest emit \
  --workspace . \
  --campaign-id CAMP \
  --run-id RUN \
  [--contract path/to/contract.json] \
  [--sign-key-id KEY] \
  [--sign-scheme hmac|ed25519] \
  [--rfc3161-tsa-url URL] \
  [--rekor] \
  [--output path]

runspecimen attest verify \
  --workspace . \
  --attestation path/to/attestation.intoto.json \
  [--public-key path] [--key-id KEY]

runspecimen attest show --attestation path/to/attestation.intoto.json
```

Default emit output is `attestation.intoto.json` under the run state directory
(plus optional `attestation.anchoring.json`).

## Audit Pack companion

```bash
runspecimen audit-pack build \
  --workspace . \
  --campaign-id CAMP \
  --run-id RUN \
  --out /tmp/rs-audit-pack \
  [--no-attestation] [--no-zip] [--require-complete-controls]

runspecimen audit-pack verify --pack /tmp/rs-audit-pack
```

`--out` must be outside the workspace (same retention rule as `retain`). See
[SPEC_AUDIT_PACK.md](SPEC_AUDIT_PACK.md) for pack layout and control-mapping
honesty language.

## Related

- [SPEC_AUDIT_PACK.md](SPEC_AUDIT_PACK.md) — Audit Pack archive + control mapping
- [EVAL_INTEGRITY.md](EVAL_INTEGRITY.md) — benchmark attestation (HMAC; separate surface)
- [ED25519_RECEIPTS.md](ED25519_RECEIPTS.md) — optional Ed25519 soft-key verify
- [THREAT_MODEL.md](THREAT_MODEL.md) — trusted boundary and residual risk
