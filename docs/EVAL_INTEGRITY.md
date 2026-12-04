# Eval Integrity Mode: benchmark attestation

**Status:** Implemented as additive sidecar artifacts (does not change receipt
`certificate.json` schema fields).  
**Builds on:** ADR-005 `eval_suite` / `eval_result`, workspace lease, and
chained predecessor receipts.

## What it is

Eval Integrity Mode separates the **runner** (scored agent / model invocation)
from the **grader** into distinct human-approved RunSpecimen steps, binds model
id, config, dataset, and grader digests into a tamper-evident record, supports
N-repeat stability verdicts, refuses unbacked passes, and issues a
HMAC-authenticated benchmark attestation.

Artifacts live under:

```text
.runspecimen/runs/<campaign>/<run>/eval_integrity/
  run_result_NNNN.json
  graded_result_NNNN.json
  stability_report.json
  benchmark_attestation.json
  benchmark_attestation.signed.json
```

Schema kinds (ADR-005 style): `eval_integrity_contract`, `grader_spec`,
`eval_run_result`, `stability_report`, `benchmark_attestation`.

## Recommended workflow

1. **Approve + run the runner step** under a normal RunSpecimen contract (lease,
   TTY `APPROVE`, postflight → `certificate.json`). Keep grader paths
   out of the runner’s writable outputs when using isolation.
2. **Approve a separate grader step** whose contract names the runner as
   `predecessor`. Before grading, call `prepare_grader_step(...)` so that:
   - the predecessor receipt exists,
   - the grader file still matches the contract digest,
   - no graded results / stability / attestation files were planted by the runner.
3. **Grade N repeats**, each producing a graded result with
   `computation_trace`, `grader_output`, numeric `score`, and
   `run_result_digest`. `passed=true` without those fields is refused.
4. **Issue the attestation** with `issue_signed_benchmark_attestation(...)`
   (or build + `sign_benchmark_attestation` with a workspace HMAC key).

CLI helpers (stdlib HMAC; no network):

```bash
runspecimen eval integrity-verify-attestation --attestation path.json
runspecimen eval integrity-sign-attestation --workspace . --key-id team1 \
  --attestation path.json --output path.signed.json
runspecimen eval integrity-verify-signed --workspace . --key-id team1 \
  --signed path.signed.json
```

## Stability verdict

Deterministic from graded scores:

| Verdict | Rule |
| --- | --- |
| `insufficient_repeats` | `actual_repeats < expected_repeats` |
| `stable` | `pass_rate >= threshold` (default threshold `0.95` if omitted on contract) |
| `unstable` | otherwise |

## Honest positioning (do not overclaim)

A RunSpecimen receipt proves a run was **approved, bounded, and unmodified**
relative to the approved contract, source, and recorded outputs. A benchmark
attestation extends that with digest-bound model/dataset/grader identity,
earned-pass checks, and a stability summary.

It does **not** prove the model did not cheat inside an **unconfined** run
(for example by reading labels, rewriting the grader in memory, or calling an
external oracle). Competition-grade grader/results exclusion requires an
**independently configured** isolation layout (for example your own
container/microVM harness that mounts the workspace read-only for the model
and keeps grader/results out of that mount). The shipped OCI/microVM adapters
bind the workspace without that exclusion, so they do not by themselves provide
competition-grade separation.

HMAC authentication of the attestation is a **shared-secret MAC**, not a
digital signature and not non-repudiation. Soft keys on disk are only as strong
as filesystem custody. Optional Ed25519 receipt signing remains a separate
path for `certificate.json` and is unchanged by this mode.

## Non-goals

- Redesigning core receipt / signing schema fields
- Claiming OS-sandbox or scientific truth
- Network-dependent benchmarks inside unit tests
- Version bumps, publish, or release-identity changes
