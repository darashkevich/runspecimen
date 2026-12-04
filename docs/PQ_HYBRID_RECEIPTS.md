# PQ-agile hybrid signature receipts (opt-in)

A **hybrid signature receipt** is an additive sidecar
(`schema_kind: hybrid_signature_receipt`) that can carry a classical signature
(HMAC-SHA256 or optional Ed25519) **and** an optional post-quantum signature
(ML-DSA-65) under a **named, versioned algorithm suite**.

It does **not** redesign `certificate.json`, live `verify`, or the existing
HMAC / Ed25519 signed-document formats. Classical-only receipts continue to
verify on classical verifiers. Classical-only verify of a hybrid
(PQ-including) suite receipt is **refused** — it would report success without
checking the PQ block. Use `--mode hybrid` or `--mode pq` instead. Those modes
also **fail closed** if the PQ backend is missing (no silent downgrade, no
pretending a PQ signature was checked).

RunSpecimen is tamper-evident provenance / attestation infrastructure. It is
**not** an OS sandbox, a KMS, or a claim that any PQ algorithm is unbreakable.

## Honest limits

| Proves | Does **not** prove |
| --- | --- |
| Crypto-agility and optional hybrid PQ signatures under approved, bounded conditions recorded in this receipt (named algorithm suite, classical and/or PQ signature blocks bound to the named certificate) | That the chosen post-quantum algorithm is unbreakable |
| | That key management or soft-key custody is sound |
| | That a scientific or engineering claim in the run is true |

Security depends on **key management** and the **algorithms selected**. A
program running as you that can edit RunSpecimen's files can still add a fake
approval to the record. Signing with a key the agent can't access lets you
check afterwards that a receipt is authentic, when a signature is required and
checked; it does not stop a program running as you from adding a fake approval
or running the job.

## Algorithm suites (crypto-agility)

| Suite | Classical | PQ | Notes |
| --- | --- | --- | --- |
| `classical-hmac-v1` | HMAC-SHA256 | — | Stdlib |
| `classical-ed25519-v1` | Ed25519 | — | Optional `runspecimen[ed25519]` |
| `hybrid-hmac-mldsa65-v1` | HMAC-SHA256 | ML-DSA-65 | Optional `runspecimen[pq]` |
| `hybrid-ed25519-mldsa65-v1` | Ed25519 | ML-DSA-65 | Needs both optional extras |
| `pq-mldsa65-v1` | — | ML-DSA-65 | PQ-only |
| `hybrid-hmac-slhdsa128f-v1` | HMAC-SHA256 | SLH-DSA-SHA2-128f | **Reserved name** for agility; no in-tree provider yet → **fail closed** |

Unknown suites fail closed. New suites can be added without breaking old
receipts.

## PQ provider

| Provider | When | Honesty |
| --- | --- | --- |
| `dilithium-py` ML-DSA-65 (`runspecimen[pq]`) | Optional extra installed | Soft-key custody; not a hardware root of trust |
| Software mock (`software-mock-pq-v1`) | Tests only (`--allow-software-mock`) | **Not** ML-DSA / SLH-DSA; provenance `software-test` |
| Missing / reserved (e.g. SLH-DSA) | — | **Fail closed** on PQ sign/verify requests |

CI must not report a software mock as a real PQ verification result.

## Install

```bash
# Default Community install stays stdlib-only (HMAC classical path).
python3 -m pip install 'runspecimen[pq]'          # ML-DSA-65
python3 -m pip install 'runspecimen[ed25519,pq]'  # Ed25519 + ML-DSA hybrid
```

## Workflow

```bash
runspecimen hybrid-sign suites

runspecimen hybrid-sign keygen --workspace . \
  --suite hybrid-hmac-mldsa65-v1 \
  --classical-key-id team-hmac --pq-key-id team-pq

# After a verified postflight certificate exists:
runspecimen hybrid-sign sign --workspace . \
  --certificate .runspecimen/runs/CAMP/RUN/certificate.json \
  --suite hybrid-hmac-mldsa65-v1 --mode hybrid \
  --classical-key-id team-hmac --pq-key-id team-pq

# Hybrid suite receipts refuse classical-only verify (expected error):
# runspecimen hybrid-sign verify ... --mode classical  → HybridPQError
# Use hybrid (or pq) mode instead:
runspecimen hybrid-sign verify --workspace . \
  --receipt .runspecimen/runs/CAMP/RUN/hybrid_signature_receipt.json \
  --mode hybrid --classical-key-id team-hmac \
  --pq-public-key .runspecimen/keys/team-pq.pq.pub

runspecimen hybrid-sign show \
  --receipt .runspecimen/runs/CAMP/RUN/hybrid_signature_receipt.json
```

`--mode classical` on a hybrid (PQ-including) suite receipt is refused:
classical-only verification would report success without checking the PQ
block. Use `--mode hybrid` or `--mode pq`. `--mode classical` remains valid
only for classical-only suites. `--mode pq` or `--mode hybrid` (or
`--require-pq`) also fails closed when the PQ library is absent.

## Sidecar shape

```json
{
  "schema_kind": "hybrid_signature_receipt",
  "schema_version": 1,
  "artifact_digest": "…",
  "algorithm_suite": "hybrid-hmac-mldsa65-v1",
  "sign_mode": "hybrid",
  "limits": {
    "proves": "Crypto-agility and optional hybrid PQ signatures…",
    "does_not_prove": [
      "That the chosen post-quantum algorithm is unbreakable",
      "That key management or soft-key custody is sound",
      "That a scientific or engineering claim in the run is true"
    ]
  },
  "certificate": { "…": "canonical certificate object" },
  "classical_signature": {
    "scheme": "hmac",
    "algorithm": "hmac-sha256-v1",
    "key_id": "…",
    "signature": "…"
  },
  "pq_signature": {
    "scheme": "pq",
    "family": "ml-dsa-65",
    "algorithm": "ml-dsa-65-v1",
    "key_id": "…",
    "key_provenance": "ml-dsa-65-soft-key",
    "public_key": "…",
    "signature": "…"
  }
}
```

Unknown `schema_kind` / unsupported `schema_version` fail closed. Digests use
the shared evidence-layer `artifact_digest` rules
([ADR-005](ADR-005-evidence-expansion.md),
[SCHEMA_COMPATIBILITY.md](SCHEMA_COMPATIBILITY.md)).

## Related commands

| Command | Role |
| --- | --- |
| `sign` / `verify-signature` | Existing HMAC / Ed25519 certificate authentication |
| `verify` | Live certificate + chain + outputs (unchanged; does not check hybrid PQ) |
| `hybrid-sign suites\|keygen\|sign\|verify\|show` | This feature |

## Non-goals

- Redesigning receipt or signing schemas / bumping certificate fields
- Claiming PQ algorithms are unbreakable or that soft keys equal HSM custody
- Silent downgrade when a PQ backend is missing
- Describing RunSpecimen as an OS sandbox
- Version bumps, publish, tag, or release-identity changes
