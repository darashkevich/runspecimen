# Reproduction receipts for AI-found vulnerability PoCs

A **reproduction receipt** is a scoped sidecar attestation that wraps an
already-issued RunSpecimen certificate after the normal ceremony:

`approve → preflight → run → postflight → verify` (optional `sign` /
`verify-signature`).

It lets a security researcher produce a tamper-evident, independently
verifiable record that a specific proof-of-concept (PoC) ran under approved,
bounded, unmodified conditions — suitable to hand to a bounty platform, PSIRT,
or OSS maintainer.

This feature does **not** redesign `certificate.json`, HMAC/Ed25519 signing, or
the live `verify` schema. Concurrent work may extend those cores separately;
reproduction receipts stay additive (`schema_kind: reproduction_receipt`).

## Honest limits

| Proves | Does **not** prove |
| --- | --- |
| A specific PoC was run under approved, bounded, unmodified conditions recorded by the underlying certificate and hash-chained event log | The vulnerability is real |
| The run identity, contract/source hashes, isolation residual, outputs, and (when signed) signature custody assumptions of that receipt | The vulnerability is exploitable in production |
| | The code under test is safe |

Exploit PoCs are dual-use. TTY `APPROVE` stays mandatory. RunSpecimen is an
orchestration and evidence layer, not an OS sandbox and not a vulnerability
oracle.

## Workflow

### 1. Researcher: run the PoC under the ceremony

Author a contract whose `argv` runs the PoC, `source.roots` pin the PoC and
fixtures, `postflight` asserts the observable outcome (exit code, crash
artifact, JSON field, …), and optional `isolation` records the backend in use.

```bash
runspecimen validate --workspace . --contract poc-contract.json
runspecimen approve --workspace . --contract poc-contract.json   # real TTY
runspecimen preflight --workspace . --contract poc-contract.json
runspecimen run --workspace . --contract poc-contract.json
runspecimen postflight --workspace . --contract poc-contract.json
runspecimen verify --workspace . --contract poc-contract.json \
  --campaign-id CAMP --run-id RUN
# optional offline public-key story:
runspecimen sign --workspace . --scheme ed25519 --key-id researcher \
  --certificate .runspecimen/runs/CAMP/RUN/certificate.json \
  --contract poc-contract.json
```

### 2. Emit the reproduction receipt

```bash
runspecimen reproduce emit \
  --workspace . \
  --campaign-id CAMP --run-id RUN \
  --contract poc-contract.json \
  --title "Example overflow PoC against pinned target" \
  --target-digest sha256:0123…cdef \
  --target-label "example-lib 1.2.3 @ git abcdef" \
  --advisory-id CVE-YYYY-NNNN \
  --assert-exit-code 0 \
  --notes "Crash signature asserted via postflight json_equals"
```

`emit` calls the existing `verify_run_receipt` path first and refuses unless
`ok: true`. Claim fields that disagree with the certificate (for example
`--assert-exit-code`) fail closed. The sidecar is written to
`.runspecimen/runs/CAMP/RUN/reproduction_receipt.json` by default.

### 3. Pack for a third party

```bash
runspecimen reproduce pack \
  --workspace . \
  --campaign-id CAMP --run-id RUN \
  --contract poc-contract.json \
  --out /tmp/repro-pack
```

The pack is a mini-workspace: nested `.runspecimen/runs/…` files (same contents
as an incident bundle), a root `reproduction_receipt.json`, optional
`contract.json`, and copies of recorded outputs so live digest checks work.

### 4. Third party: offline verify

```bash
runspecimen reproduce verify-pack --pack /tmp/repro-pack
# Cross-host packs often need:
#   runspecimen reproduce verify-pack --pack /tmp/repro-pack --skip-live-provenance
# because live runtime provenance binds the researcher's interpreter path.
# or against the researcher's workspace:
runspecimen reproduce verify \
  --workspace . --campaign-id CAMP --run-id RUN --contract poc-contract.json
runspecimen reproduce show --receipt /tmp/repro-pack/reproduction_receipt.json
```

`pack` copies declared source roots and recorded outputs into the pack so digest
checks can run without the original workspace. `--skip-live-provenance` still
rechecks the certificate, event chain, outputs, and reproduction sidecar; it
skips rehashing contract/source/runtime against the verifier's host.

If the researcher also signed the certificate, the verifier still uses the
existing `verify-signature` command with their trust anchor. Reproduction
receipts reference a signed blob path when provided; they do not invent a new
signing scheme.

## Sidecar shape

```json
{
  "schema_kind": "reproduction_receipt",
  "schema_version": 1,
  "artifact_digest": "…",
  "kind": "reproduction_receipt",
  "limits": {
    "proves": "A specific PoC was run under approved, bounded, unmodified conditions …",
    "does_not_prove": [
      "The vulnerability is real",
      "The vulnerability is exploitable in production",
      "The code under test is safe"
    ]
  },
  "claim": {
    "title": "…",
    "target_digest": "64-hex",
    "target_label": "optional",
    "advisory_id": "optional",
    "asserted_outcome": { "exit_code": 0 }
  },
  "run": { "certificate_id": "…", "contract_hash": "…", "source_hash": "…" },
  "verify": { "ok": true, "event_chain": "…" }
}
```

Unknown `schema_kind` / unsupported `schema_version` fail closed. Digests use
the shared evidence-layer `artifact_digest` rules
([ADR-005](ADR-005-evidence-expansion.md), [SCHEMA_COMPATIBILITY.md](SCHEMA_COMPATIBILITY.md)).

## Maintainer replay

A maintainer who wants to reproduce under **their** approval should:

1. Import the PoC sources and contract into a fresh workspace.
2. Confirm the pinned `--target-digest` matches the artifact they are testing.
3. Run the same ceremony themselves (their TTY `APPROVE`, their lease).
4. Compare digests with `runspecimen digest` / `diff`, or emit their own
   reproduction receipt.

The researcher's pack proves what **they** ran. It is not a remote-exec grant
and not an automatic re-run.

## Related commands

| Command | Role |
| --- | --- |
| `verify` | Live certificate + chain + outputs (+ optional provenance) |
| `verify-signature` | HMAC / Ed25519 authentication of a certificate blob |
| `digest` / `diff` | Recorded field views (not live verify) |
| `bundle` / `retain` | Incident evidence packs |
| `reproduce emit\|verify\|pack\|verify-pack\|show` | This feature |

## Non-goals

- Redesigning receipt or signing schemas
- Claiming vulnerability existence, severity, or production exploitability
- Shipping exploit payloads or bypassing TTY approval
- Replacing bounty-platform triage products
