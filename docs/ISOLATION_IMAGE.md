# Container / microVM image digest recording

Opt-in isolation backends `docker`, `podman`, and `microvm` run the approved
payload through a container runtime or an operator-supplied microVM launcher,
and record the **local image digest** into a clearly-scoped
`isolation_image` record.

## What this attests

- Which image reference the contract declared (`isolation.image`).
- The sha256 digest resolved from a **local** OCI image inspect, or the sha256
  of a local microVM image file.
- That RunSpecimen approved, bounded, and launched the payload under the
  ordinary lease / approval / event-log controls, with that digest pinned at
  approve and re-checked at preflight and run.

## What this does not claim

- Perfect isolation, a verified sandbox, or a hardware TEE.
- Registry pull integrity or Sigstore/cosign-style supply-chain provenance.
- That the container or microVM runtime itself is trustworthy.
- A redesign of `certificate.json` / signing material. Digests are stored on
  the approval document and in the hash-chained event log as
  `isolation_image` (and summarized on `run_start`). The existing receipt
  `isolation` plan fields continue to describe the backend residual.

This is an enabler for Eval Integrity Mode: evals can require a recorded image
digest without pretending RunSpecimen invented a stronger sandbox.

## Contract shape

```json
{
  "isolation": {
    "backend": "docker",
    "network": false,
    "image": "example/app:1.2.3"
  }
}
```

| Backend | `isolation.image` | Runtime | Notes |
| --- | --- | --- | --- |
| `docker` | OCI reference or local id | `docker` on `PATH` | Inspect only; **never pulls** |
| `podman` | OCI reference or local id | `podman` on `PATH` | Same as docker |
| `microvm` | Path to a local image file | `runspecimen-microvm` on `PATH`, or `RS_MICROVM_LAUNCHER` | File is hashed; launcher protocol below |

Missing tool, missing local image, or a digest that changes after approval
fails closed. Default `isolation.backend` remains `none`.

## Event log

When an image-backed backend is used, `run` appends:

```text
isolation_image  → kind, backend, image, image_digest, runtime, pinned_ref, claim, residual
run_start        → includes isolation_image_digest
```

Approval stores `isolation_image` beside `isolation` in `approval.json` so the
approval document hash covers the digest without changing the receipt schema.

## microVM launcher protocol

RunSpecimen does not configure Firecracker or Cloud Hypervisor itself. The
launcher must accept:

```text
runspecimen-microvm \
  --image <path> \
  --digest sha256:<hex> \
  --workdir <cwd> \
  --network allow|deny \
  -- <approved argv...>
```

## Trust boundary

Trusted: the human who typed `APPROVE`, the local runtime binary that was
fingerprinted, and the local image bytes that were digested at approval time.

Untrusted / residual: container escape, a hostile image that was already
local, a compromised docker/podman/launcher binary substituted before
fingerprinting, host bind-mount side effects, and anything outside the
workspace lease.
