# Human-presence receipts (opt-in)

A **human-presence receipt** is an additive sidecar attestation you may
capture **at approval time** after the ordinary ceremony has already written
a bound `approval.json` (real-terminal `APPROVE`, or remote-human confirm).

It records that a declared presence method completed a time-bound challenge
bound to that approval. It does **not** redesign `certificate.json`, HMAC /
Ed25519 receipt signing, or live `verify`. Concurrent work may extend those
cores separately; human-presence stays additive
(`schema_kind: human_presence_receipt`).

RunSpecimen is tamper-evident provenance / attestation infrastructure. It is
**not** an OS sandbox, identity provider, or coercion detector.

## Honest limits

| Proves | Does **not** prove |
| --- | --- |
| A human-presence attestation was produced and verified under approved, bounded conditions recorded in this receipt (challenge nonce, method, and verifying key material bound to the named approval) | The specific human's identity |
| | That the human understood what they approved |
| | That no human was coerced |

A program running as you that can edit RunSpecimen's files can still add a
fake approval to the record. Signing with a key the agent can't access lets
you check afterwards that a receipt is authentic, when a signature is
required and checked; it does not stop a program running as you from adding
a fake approval or running the job.

## Methods (pluggable)

| Method | What it is | Prerequisites |
| --- | --- | --- |
| `tty_challenge` (default) | Time-bound nonce the human must echo on an interactive TTY; signed with a local HMAC key whose `key_id` is recorded | Live `approval.json`; interactive stdin/stdout |
| `secure_enclave` | Documented macOS companion / Secure Enclave interface (Touch ID / LocalAuthentication-gated signature over the challenge) | A real helper binary that can perform hardware signing. **Missing helper → fail closed.** This tree never invents a passing hardware result. |
| `software_mock` | Test-only software HMAC attestor with `key_provenance: software-test` | Explicit `allow_software_mock` (Python API / `--allow-software-mock`). **Not** Secure Enclave. **Not** biometric completion. |

### Secure Enclave honesty

There is no Apple Secure Enclave in ordinary Linux CI. The Python
`SecureEnclaveAttestor` is a well-defined interface:

1. Without a configured, executable helper → `available()` is false; emit
   refuses.
2. With a helper path present → the in-tree Python path still **refuses to
   fake** a hardware signature. Wire a reviewed companion binary under human
   supervision before treating this method as exercised.
3. Verify of `secure_enclave` receipts fails closed until that companion
   verifier exists. Do not read a software signature as an enclave result.

See also `docs/BIOMETRIC_APPROVAL.md` and `docs/SECURE_ENCLAVE_ADMISSION.md`
for the separate biometric / holder prototypes (not this sidecar).

## Workflow

```bash
runspecimen approve --workspace . --contract contract.json   # real TTY
runspecimen human-presence challenge \
  --workspace . --campaign-id CAMP --run-id RUN \
  --method tty_challenge --ttl-sec 120
runspecimen human-presence emit \
  --workspace . --campaign-id CAMP --run-id RUN \
  --method tty_challenge --reuse-challenge
# or combine create+echo in one step:
runspecimen human-presence emit \
  --workspace . --campaign-id CAMP --run-id RUN \
  --method tty_challenge
runspecimen human-presence verify \
  --workspace . --campaign-id CAMP --run-id RUN
runspecimen human-presence show \
  --receipt .runspecimen/runs/CAMP/RUN/human_presence_receipt.json
```

`emit` / `challenge` fail closed when `approval.json` is missing, when a TTY
is required and absent, when the challenge expires, when the echoed nonce
mismatches, or when Secure Enclave prerequisites are missing.

## Sidecar shape

```json
{
  "schema_kind": "human_presence_receipt",
  "schema_version": 1,
  "artifact_digest": "…",
  "kind": "human_presence_receipt",
  "limits": {
    "proves": "A human-presence attestation was produced and verified…",
    "does_not_prove": [
      "The specific human's identity",
      "That the human understood what they approved",
      "That no human was coerced"
    ]
  },
  "binding": {
    "campaign_id": "…",
    "run_id": "…",
    "approval_document_hash": "…",
    "contract_hash": "…",
    "confirm_channel": "local_tty_approve"
  },
  "challenge": {
    "nonce": "…",
    "created_at_unix": 0,
    "expires_at_unix": 0,
    "method": "tty_challenge",
    "echoed": true
  },
  "attestation": {
    "method": "tty_challenge",
    "key_id": "…",
    "key_provenance": "hmac-local",
    "algorithm": "hmac-sha256-v1",
    "signature": "…",
    "public_key": null,
    "enclave_key_id": null
  }
}
```

Unknown `schema_kind` / unsupported `schema_version` fail closed. Digests use
the shared evidence-layer `artifact_digest` rules
([ADR-005](ADR-005-evidence-expansion.md),
[SCHEMA_COMPATIBILITY.md](SCHEMA_COMPATIBILITY.md)).

HMAC verifying material for `tty_challenge` / `software_mock` is written next
to the receipt as `human_presence_<key_id>.hmac.key`. HMAC is a shared-secret
MAC (custody matters), not a digital signature and not Secure Enclave.

## Related commands

| Command | Role |
| --- | --- |
| `approve` | Real-terminal approval (unchanged; still mandatory for launch) |
| `verify` | Live certificate + chain + outputs |
| `human-presence challenge\|emit\|verify\|show` | This feature |

## Non-goals

- Redesigning receipt or signing schemas / bumping certificate fields
- Claiming human identity, intent comprehension, or freedom from coercion
- Faking Secure Enclave success in CI or on non-Apple hosts
- Describing RunSpecimen as an OS sandbox
- Version bumps, publish, tag, or release-identity changes
