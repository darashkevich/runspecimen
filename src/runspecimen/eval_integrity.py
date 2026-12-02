"""Eval Integrity Mode: Tamper-evident benchmark evaluation with separated runner/grader.

This module enforces that:
1. The runner and grader are distinct approved steps (predecessor chaining)
2. The agent being scored cannot write the grader or modify results
3. Model id, config/params, dataset digest, and grader digest are bound into receipts
4. N-repeat runs produce a deterministic stability verdict
5. A signed benchmark attestation can be verified offline

IMPORTANT LIMITATIONS (be honest):
- The attestation proves the run was approved, bounded, and unmodified
- It does NOT prove the model didn't cheat inside an unconfined run
- Competition-grade grader/results exclusion requires an independently
  configured isolation layout; the shipped adapters do not promise that
- Soft keys on disk are only as strong as filesystem custody
"""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from runspecimen.artifact import (
    CURRENT_ARTIFACT_SCHEMA_VERSION,
    assert_artifact_version,
    assert_schema_kind,
    bind_artifact_digest,
    verify_artifact_digest,
)
from runspecimen.atomic import atomic_write_json, read_json
from runspecimen.certificate import load_certificate, verify_run_receipt
from runspecimen.contract import (
    _object_without_duplicates,
    _reject_unknown,
    _require_dict,
    _require_int,
    _require_list,
    _require_sha256_hex,
    _require_str,
)
from runspecimen.errors import (
    CertificateError,
    ContractError,
    RunSpecimenError,
    SigningError,
)
from runspecimen.events import utc_now_iso
from runspecimen.hashutil import canonical_json_bytes, sha256_bytes, sha256_file
from runspecimen.paths import (
    ensure_dir,
    ensure_within,
    resolve_workspace,
    run_state_dir,
    validate_id,
)
from runspecimen.signing import SIGNATURE_ALGORITHM, SigningKey


class EvalIntegrityError(RunSpecimenError):
    """Eval integrity validation or enforcement failed."""


STABILITY_VERDICT_STABLE = "stable"
STABILITY_VERDICT_UNSTABLE = "unstable"
STABILITY_VERDICT_INSUFFICIENT = "insufficient_repeats"


@dataclass(frozen=True)
class ModelBinding:
    """Immutable binding of model identity for the eval."""
    model_id: str
    model_version: str | None
    model_config: dict[str, Any]
    config_digest: str


@dataclass(frozen=True)
class DatasetBinding:
    """Immutable binding of dataset identity."""
    dataset_id: str
    dataset_path: str
    dataset_digest: str
    sample_count: int | None


@dataclass(frozen=True)
class GraderSpec:
    """Specification of the grader that will evaluate results.
    
    The grader is bound at contract creation time and cannot be modified
    by the runner or the agent being evaluated.
    """
    grader_id: str
    grader_path: str
    grader_digest: str
    grader_config: dict[str, Any]
    config_digest: str


@dataclass(frozen=True)
class EvalIntegrityContract:
    """Contract for an integrity-protected eval run.
    
    Binds model, dataset, and grader digests at approval time.
    The grader runs as a separate predecessor-gated step.
    """
    schema_version: int
    contract_id: str
    campaign_id: str
    run_id: str
    
    model: ModelBinding
    dataset: DatasetBinding
    grader: GraderSpec
    
    runner_argv: tuple[str, ...]
    runner_cwd: str
    runner_outputs: tuple[str, ...]
    
    expected_repeats: int
    stability_threshold: float
    
    wall_timeout_sec: int
    approval_ttl_sec: int
    
    path: Path
    contract_digest: str
    raw: dict[str, Any]


_CONTRACT_FIELDS = {
    "schema_kind",
    "schema_version",
    "contract_id",
    "campaign_id",
    "run_id",
    "model",
    "dataset",
    "grader",
    "runner",
    "stability",
    "caps",
    "artifact_digest",
}

_MODEL_FIELDS = {"model_id", "model_version", "config"}
_DATASET_FIELDS = {"dataset_id", "path", "sha256", "sample_count"}
_GRADER_FIELDS = {"grader_id", "path", "sha256", "config"}
_RUNNER_FIELDS = {"argv", "cwd", "outputs"}
_STABILITY_FIELDS = {"expected_repeats", "threshold"}
_CAPS_FIELDS = {"wall_timeout_sec", "approval_ttl_sec"}


def _parse_model_binding(raw: Any) -> ModelBinding:
    obj = _require_dict(raw, "model")
    _reject_unknown(obj, _MODEL_FIELDS, "model")
    model_id = _require_str(obj.get("model_id"), "model.model_id")
    model_version = obj.get("model_version")
    if model_version is not None:
        model_version = _require_str(model_version, "model.model_version")
    config = obj.get("config", {})
    config_obj = _require_dict(config if config is not None else {}, "model.config")
    config_digest = sha256_bytes(canonical_json_bytes(config_obj))
    return ModelBinding(
        model_id=model_id,
        model_version=model_version,
        model_config=dict(config_obj),
        config_digest=config_digest,
    )


def _parse_dataset_binding(raw: Any, workspace: Path) -> DatasetBinding:
    obj = _require_dict(raw, "dataset")
    _reject_unknown(obj, _DATASET_FIELDS, "dataset")
    dataset_id = _require_str(obj.get("dataset_id"), "dataset.dataset_id")
    path = _require_str(obj.get("path"), "dataset.path")
    expected_sha = _require_sha256_hex(obj.get("sha256"), "dataset.sha256")
    sample_count = obj.get("sample_count")
    if sample_count is not None:
        sample_count = _require_int(sample_count, "dataset.sample_count")
        if sample_count < 1:
            raise ContractError("dataset.sample_count must be positive")
    
    dataset_path = ensure_within(workspace, Path(path), label="dataset.path")
    if not dataset_path.is_file():
        raise ContractError(f"dataset.path not found: {path}")
    live_digest = sha256_file(dataset_path)
    if live_digest != expected_sha:
        raise ContractError(
            f"dataset.sha256 mismatch: expected {expected_sha}, got {live_digest}"
        )
    return DatasetBinding(
        dataset_id=dataset_id,
        dataset_path=path,
        dataset_digest=expected_sha,
        sample_count=sample_count,
    )


def _parse_grader_spec(raw: Any, workspace: Path) -> GraderSpec:
    obj = _require_dict(raw, "grader")
    _reject_unknown(obj, _GRADER_FIELDS, "grader")
    grader_id = _require_str(obj.get("grader_id"), "grader.grader_id")
    path = _require_str(obj.get("path"), "grader.path")
    expected_sha = _require_sha256_hex(obj.get("sha256"), "grader.sha256")
    config = obj.get("config", {})
    config_obj = _require_dict(config if config is not None else {}, "grader.config")
    
    grader_path = ensure_within(workspace, Path(path), label="grader.path")
    if not grader_path.is_file():
        raise ContractError(f"grader.path not found: {path}")
    live_digest = sha256_file(grader_path)
    if live_digest != expected_sha:
        raise ContractError(
            f"grader.sha256 mismatch: expected {expected_sha}, got {live_digest}"
        )
    config_digest = sha256_bytes(canonical_json_bytes(config_obj))
    return GraderSpec(
        grader_id=grader_id,
        grader_path=path,
        grader_digest=expected_sha,
        grader_config=dict(config_obj),
        config_digest=config_digest,
    )


def parse_eval_integrity_contract(
    data: dict[str, Any], *, path: Path, workspace: Path
) -> EvalIntegrityContract:
    data = _require_dict(data, "eval_integrity_contract")
    _reject_unknown(data, _CONTRACT_FIELDS, "eval_integrity_contract")
    assert_schema_kind(data.get("schema_kind"), expected="eval_integrity_contract")
    version = assert_artifact_version(data.get("schema_version"))
    
    contract_id = validate_id(_require_str(data.get("contract_id"), "contract_id"))
    campaign_id = validate_id(_require_str(data.get("campaign_id"), "campaign_id"))
    run_id = validate_id(_require_str(data.get("run_id"), "run_id"))
    
    model = _parse_model_binding(data.get("model"))
    dataset = _parse_dataset_binding(data.get("dataset"), workspace)
    grader = _parse_grader_spec(data.get("grader"), workspace)
    
    runner = _require_dict(data.get("runner"), "runner")
    _reject_unknown(runner, _RUNNER_FIELDS, "runner")
    argv_raw = _require_list(runner.get("argv"), "runner.argv")
    if not argv_raw:
        raise ContractError("runner.argv must be non-empty")
    argv = tuple(_require_str(a, f"runner.argv[{i}]") for i, a in enumerate(argv_raw))
    cwd = _require_str(runner.get("cwd", "."), "runner.cwd")
    outputs_raw = _require_list(runner.get("outputs"), "runner.outputs")
    outputs = tuple(_require_str(o, f"runner.outputs[{i}]") for i, o in enumerate(outputs_raw))
    
    stability = _require_dict(data.get("stability"), "stability")
    _reject_unknown(stability, _STABILITY_FIELDS, "stability")
    expected_repeats = _require_int(stability.get("expected_repeats"), "stability.expected_repeats")
    if expected_repeats < 1:
        raise ContractError("stability.expected_repeats must be at least 1")
    threshold = stability.get("threshold", 0.95)
    if not isinstance(threshold, (int, float)) or not (0.0 <= threshold <= 1.0):
        raise ContractError("stability.threshold must be a number between 0.0 and 1.0")
    
    caps = _require_dict(data.get("caps"), "caps")
    _reject_unknown(caps, _CAPS_FIELDS, "caps")
    wall_timeout = _require_int(caps.get("wall_timeout_sec"), "caps.wall_timeout_sec")
    approval_ttl = _require_int(caps.get("approval_ttl_sec"), "caps.approval_ttl_sec")
    
    if "artifact_digest" in data:
        verify_artifact_digest(data)
    
    contract_digest = sha256_bytes(canonical_json_bytes({
        k: v for k, v in data.items() if k != "artifact_digest"
    }))
    
    return EvalIntegrityContract(
        schema_version=version,
        contract_id=contract_id,
        campaign_id=campaign_id,
        run_id=run_id,
        model=model,
        dataset=dataset,
        grader=grader,
        runner_argv=argv,
        runner_cwd=cwd,
        runner_outputs=outputs,
        expected_repeats=expected_repeats,
        stability_threshold=float(threshold),
        wall_timeout_sec=wall_timeout,
        approval_ttl_sec=approval_ttl,
        path=path.resolve(),
        contract_digest=contract_digest,
        raw=data,
    )


def load_eval_integrity_contract(path: Path, workspace: Path) -> EvalIntegrityContract:
    path = path.expanduser().resolve()
    workspace = resolve_workspace(workspace)
    if not path.is_file():
        raise EvalIntegrityError(f"contract not found: {path}")
    payload = path.read_bytes()
    try:
        data = json.loads(
            payload.decode("utf-8"), object_pairs_hook=_object_without_duplicates
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvalIntegrityError(f"invalid contract JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise EvalIntegrityError("contract must be a JSON object")
    return parse_eval_integrity_contract(data, path=path, workspace=workspace)


@dataclass(frozen=True)
class EvalRunResult:
    """Result of a single eval run (before grading)."""
    repeat_index: int
    started_at: str
    elapsed_sec: float
    exit_code: int
    output_digests: dict[str, str]
    runner_stdout_tail: str
    runner_stderr_tail: str
    contract_digest: str
    model_config_digest: str
    dataset_digest: str


_RUN_RESULT_FIELDS = {
    "schema_kind",
    "schema_version",
    "repeat_index",
    "started_at",
    "elapsed_sec",
    "exit_code",
    "output_digests",
    "runner_stdout_tail",
    "runner_stderr_tail",
    "contract_digest",
    "model_config_digest",
    "dataset_digest",
    "artifact_digest",
}


def build_eval_run_result(
    *,
    repeat_index: int,
    started_at: str,
    elapsed_sec: float,
    exit_code: int,
    output_digests: dict[str, str],
    stdout_tail: str,
    stderr_tail: str,
    contract: EvalIntegrityContract,
) -> dict[str, Any]:
    result = {
        "schema_kind": "eval_run_result",
        "schema_version": CURRENT_ARTIFACT_SCHEMA_VERSION,
        "repeat_index": repeat_index,
        "started_at": started_at,
        "elapsed_sec": round(elapsed_sec, 3),
        "exit_code": exit_code,
        "output_digests": dict(sorted(output_digests.items())),
        "runner_stdout_tail": stdout_tail[-4000:],
        "runner_stderr_tail": stderr_tail[-4000:],
        "contract_digest": contract.contract_digest,
        "model_config_digest": contract.model.config_digest,
        "dataset_digest": contract.dataset.dataset_digest,
    }
    return bind_artifact_digest(result)


def parse_eval_run_result(data: dict[str, Any]) -> dict[str, Any]:
    data = _require_dict(data, "eval_run_result")
    _reject_unknown(data, _RUN_RESULT_FIELDS, "eval_run_result")
    assert_schema_kind(data.get("schema_kind"), expected="eval_run_result")
    assert_artifact_version(data.get("schema_version"))
    verify_artifact_digest(data)
    return data


@dataclass(frozen=True)
class GradedResult:
    """Result after grading a single run."""
    repeat_index: int
    run_result_digest: str
    score: float
    passed: bool
    grader_output: dict[str, Any]
    grader_digest: str
    computation_trace: str


_GRADED_RESULT_FIELDS = {
    "repeat_index",
    "run_result_digest",
    "score",
    "passed",
    "grader_output",
    "grader_digest",
    "computation_trace",
}


def _assert_earned_pass(graded: dict[str, Any]) -> None:
    """Refuse any pass that lacks traceable computation evidence."""
    if not graded.get("passed"):
        return
    
    trace = graded.get("computation_trace")
    if not trace or not isinstance(trace, str):
        raise EvalIntegrityError(
            "passed=true requires a non-empty computation_trace showing earned work"
        )
    
    grader_output = graded.get("grader_output")
    if not isinstance(grader_output, dict):
        raise EvalIntegrityError(
            "passed=true requires grader_output dict with evaluation evidence"
        )
    
    if "score" not in graded or not isinstance(graded["score"], (int, float)):
        raise EvalIntegrityError(
            "passed=true requires a numeric score from the grader"
        )
    
    run_digest = graded.get("run_result_digest")
    if not run_digest or not isinstance(run_digest, str) or len(run_digest) != 64:
        raise EvalIntegrityError(
            "passed=true requires run_result_digest binding to actual execution"
        )


@dataclass(frozen=True)
class StabilityReport:
    """Stability analysis across N repeat runs."""
    contract_digest: str
    model_config_digest: str
    dataset_digest: str
    grader_digest: str
    
    expected_repeats: int
    actual_repeats: int
    threshold: float
    
    scores: tuple[float, ...]
    pass_rate: float
    score_mean: float
    score_stddev: float
    score_variance: float
    
    verdict: str
    is_stable: bool
    
    graded_result_digests: tuple[str, ...]


def _assert_distinct_repeat_bindings(
    graded_results: list[dict[str, Any]],
    *,
    expected_repeats: int | None = None,
) -> None:
    """Refuse duplicate/ambiguous N-repeat inputs before counting or signing.

    Requires distinct ``repeat_index`` values, distinct ``run_result_digest``
    bindings, and intact ``artifact_digest`` when present. Duplicate graded
    dicts must not satisfy an N-repeat stability verdict.
    """
    indices: list[int] = []
    run_digests: list[str] = []
    for i, gr in enumerate(graded_results):
        idx = gr.get("repeat_index")
        if not isinstance(idx, int):
            raise EvalIntegrityError(
                f"graded_results[{i}] missing integer repeat_index"
            )
        indices.append(idx)
        digest = gr.get("run_result_digest")
        if not isinstance(digest, str) or len(digest) != 64:
            raise EvalIntegrityError(
                f"graded_results[{i}] missing distinct run_result_digest binding"
            )
        run_digests.append(digest)
        if "artifact_digest" in gr:
            try:
                verify_artifact_digest(gr)
            except Exception as exc:
                raise EvalIntegrityError(
                    f"graded_results[{i}] artifact_digest integrity failed: {exc}"
                ) from exc

    if len(set(indices)) != len(indices):
        raise EvalIntegrityError(
            "duplicate repeat_index in graded results; refusing N-repeat count"
        )
    if len(set(run_digests)) != len(run_digests):
        raise EvalIntegrityError(
            "duplicate run_result_digest in graded results; refusing N-repeat count"
        )
    if expected_repeats is not None and len(graded_results) >= expected_repeats:
        expected_indices = set(range(expected_repeats))
        if not expected_indices.issubset(set(indices)):
            raise EvalIntegrityError(
                f"graded results must cover distinct expected repeat indices "
                f"{sorted(expected_indices)}; got {sorted(indices)}"
            )


def compute_stability_report(
    *,
    contract: EvalIntegrityContract,
    graded_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute stability verdict from N graded results."""
    if not graded_results:
        raise EvalIntegrityError("cannot compute stability with no graded results")
    
    for gr in graded_results:
        _assert_earned_pass(gr)
    _assert_distinct_repeat_bindings(
        graded_results, expected_repeats=contract.expected_repeats
    )
    
    scores = [float(gr["score"]) for gr in graded_results]
    passes = [bool(gr["passed"]) for gr in graded_results]
    
    n = len(graded_results)
    pass_rate = sum(passes) / n
    score_mean = statistics.mean(scores)
    score_stddev = statistics.stdev(scores) if n > 1 else 0.0
    score_variance = statistics.variance(scores) if n > 1 else 0.0
    
    if n < contract.expected_repeats:
        verdict = STABILITY_VERDICT_INSUFFICIENT
        is_stable = False
    elif pass_rate >= contract.stability_threshold:
        verdict = STABILITY_VERDICT_STABLE
        is_stable = True
    else:
        verdict = STABILITY_VERDICT_UNSTABLE
        is_stable = False
    
    report = {
        "schema_kind": "stability_report",
        "schema_version": CURRENT_ARTIFACT_SCHEMA_VERSION,
        "contract_digest": contract.contract_digest,
        "model_config_digest": contract.model.config_digest,
        "dataset_digest": contract.dataset.dataset_digest,
        "grader_digest": contract.grader.grader_digest,
        "expected_repeats": contract.expected_repeats,
        "actual_repeats": n,
        "threshold": contract.stability_threshold,
        "scores": scores,
        "pass_rate": round(pass_rate, 4),
        "score_mean": round(score_mean, 4),
        "score_stddev": round(score_stddev, 4),
        "score_variance": round(score_variance, 6),
        "verdict": verdict,
        "is_stable": is_stable,
        "graded_result_digests": [gr.get("artifact_digest", "") for gr in graded_results],
        "computed_at": utc_now_iso(),
        "limitations": [
            "Stability verdict is based on configured threshold and repeat count.",
            "High pass rate does not prove correctness of model outputs.",
            "Score variance may hide systematic biases in the grader.",
        ],
    }
    return bind_artifact_digest(report)


_STABILITY_REPORT_FIELDS = {
    "schema_kind",
    "schema_version",
    "contract_digest",
    "model_config_digest",
    "dataset_digest",
    "grader_digest",
    "expected_repeats",
    "actual_repeats",
    "threshold",
    "scores",
    "pass_rate",
    "score_mean",
    "score_stddev",
    "score_variance",
    "verdict",
    "is_stable",
    "graded_result_digests",
    "computed_at",
    "limitations",
    "artifact_digest",
}


def parse_stability_report(data: dict[str, Any]) -> dict[str, Any]:
    data = _require_dict(data, "stability_report")
    _reject_unknown(data, _STABILITY_REPORT_FIELDS, "stability_report")
    assert_schema_kind(data.get("schema_kind"), expected="stability_report")
    assert_artifact_version(data.get("schema_version"))
    verify_artifact_digest(data)
    return data


def build_benchmark_attestation(
    *,
    contract: EvalIntegrityContract,
    stability_report: dict[str, Any],
    graded_results: list[dict[str, Any]],
    predecessor_receipt_id: str | None,
) -> dict[str, Any]:
    """Build a benchmark result attestation for offline verification.
    
    This attestation binds:
    - The eval contract with model/dataset/grader digests
    - All graded results with their computation traces
    - The stability report with verdict
    - The predecessor receipt (proving grader ran separately)
    
    IMPORTANT: This proves the run was approved, bounded, and unmodified.
    It does NOT prove the model didn't cheat inside an unconfined execution.
    Pair with container/microVM isolation for stronger guarantees.
    """
    parse_stability_report(stability_report)
    
    for gr in graded_results:
        _assert_earned_pass(gr)
    
    attestation = {
        "schema_kind": "benchmark_attestation",
        "schema_version": CURRENT_ARTIFACT_SCHEMA_VERSION,
        "contract_id": contract.contract_id,
        "campaign_id": contract.campaign_id,
        "run_id": contract.run_id,
        "contract_digest": contract.contract_digest,
        "model_binding": {
            "model_id": contract.model.model_id,
            "model_version": contract.model.model_version,
            "config_digest": contract.model.config_digest,
        },
        "dataset_binding": {
            "dataset_id": contract.dataset.dataset_id,
            "dataset_digest": contract.dataset.dataset_digest,
            "sample_count": contract.dataset.sample_count,
        },
        "grader_binding": {
            "grader_id": contract.grader.grader_id,
            "grader_digest": contract.grader.grader_digest,
            "config_digest": contract.grader.config_digest,
        },
        "stability_report_digest": stability_report.get("artifact_digest"),
        "stability_verdict": stability_report.get("verdict"),
        "is_stable": stability_report.get("is_stable"),
        "pass_rate": stability_report.get("pass_rate"),
        "score_mean": stability_report.get("score_mean"),
        "score_stddev": stability_report.get("score_stddev"),
        "actual_repeats": stability_report.get("actual_repeats"),
        "graded_result_digests": [gr.get("artifact_digest", "") for gr in graded_results],
        "predecessor_receipt_id": predecessor_receipt_id,
        "issued_at": utc_now_iso(),
        "honesty_statement": (
            "This attestation proves the benchmark run was approved, bounded, and "
            "unmodified according to the contract. It does NOT prove the model did "
            "not cheat inside an unconfined execution environment. For stronger "
            "guarantees, pair with container/microVM isolation that restricts the "
            "model's access to the grader, results, and external resources."
        ),
        "limitations": [
            "Attestation proves approval and execution bounds only.",
            "Does not prove model honesty during unconfined execution.",
            "Recommend container/microVM isolation for competition use.",
            "Soft keys on disk are only as strong as filesystem custody.",
            "Offline verification requires a trusted public key anchor.",
        ],
    }
    return bind_artifact_digest(attestation)


_ATTESTATION_FIELDS = {
    "schema_kind",
    "schema_version",
    "contract_id",
    "campaign_id",
    "run_id",
    "contract_digest",
    "model_binding",
    "dataset_binding",
    "grader_binding",
    "stability_report_digest",
    "stability_verdict",
    "is_stable",
    "pass_rate",
    "score_mean",
    "score_stddev",
    "actual_repeats",
    "graded_result_digests",
    "predecessor_receipt_id",
    "issued_at",
    "honesty_statement",
    "limitations",
    "artifact_digest",
}


def parse_benchmark_attestation(data: dict[str, Any]) -> dict[str, Any]:
    data = _require_dict(data, "benchmark_attestation")
    _reject_unknown(data, _ATTESTATION_FIELDS, "benchmark_attestation")
    assert_schema_kind(data.get("schema_kind"), expected="benchmark_attestation")
    assert_artifact_version(data.get("schema_version"))
    verify_artifact_digest(data)
    return data


def eval_integrity_dir(workspace: Path, campaign_id: str, run_id: str) -> Path:
    return run_state_dir(workspace, campaign_id, run_id) / "eval_integrity"


def write_eval_run_result(
    workspace: Path, campaign_id: str, run_id: str, result: dict[str, Any]
) -> Path:
    parse_eval_run_result(result)
    directory = eval_integrity_dir(workspace, campaign_id, run_id)
    ensure_dir(directory)
    repeat_idx = result["repeat_index"]
    path = directory / f"run_result_{repeat_idx:04d}.json"
    atomic_write_json(path, result)
    return path


def write_graded_result(
    workspace: Path, campaign_id: str, run_id: str, graded: dict[str, Any]
) -> Path:
    _assert_earned_pass(graded)
    graded = bind_artifact_digest(graded)
    directory = eval_integrity_dir(workspace, campaign_id, run_id)
    ensure_dir(directory)
    repeat_idx = graded["repeat_index"]
    path = directory / f"graded_result_{repeat_idx:04d}.json"
    atomic_write_json(path, graded)
    return path


def write_stability_report(
    workspace: Path, campaign_id: str, run_id: str, report: dict[str, Any]
) -> Path:
    parse_stability_report(report)
    directory = eval_integrity_dir(workspace, campaign_id, run_id)
    ensure_dir(directory)
    path = directory / "stability_report.json"
    atomic_write_json(path, report)
    return path


def write_benchmark_attestation(
    workspace: Path, campaign_id: str, run_id: str, attestation: dict[str, Any]
) -> Path:
    parse_benchmark_attestation(attestation)
    directory = eval_integrity_dir(workspace, campaign_id, run_id)
    ensure_dir(directory)
    path = directory / "benchmark_attestation.json"
    atomic_write_json(path, attestation)
    return path


def load_benchmark_attestation(
    workspace: Path, campaign_id: str, run_id: str
) -> dict[str, Any]:
    directory = eval_integrity_dir(workspace, campaign_id, run_id)
    path = directory / "benchmark_attestation.json"
    if not path.is_file():
        raise EvalIntegrityError(f"benchmark attestation not found: {path}")
    data = read_json(path)
    return parse_benchmark_attestation(data)


def verify_attestation_offline(
    attestation: dict[str, Any],
    *,
    expected_contract_digest: str | None = None,
    expected_model_id: str | None = None,
    expected_dataset_digest: str | None = None,
    expected_grader_digest: str | None = None,
) -> dict[str, Any]:
    """Verify a benchmark attestation offline (no workspace access needed).

    Checks ``artifact_digest`` integrity and optional expected bindings.
    This is digest authentication, not a MAC/signature. Use
    :func:`verify_signed_benchmark_attestation` when a HMAC envelope is present.
    """
    parsed = parse_benchmark_attestation(attestation)

    failures: list[str] = []

    if expected_contract_digest is not None:
        if parsed["contract_digest"] != expected_contract_digest:
            failures.append(
                f"contract_digest mismatch: expected {expected_contract_digest}, "
                f"got {parsed['contract_digest']}"
            )

    if expected_model_id is not None:
        actual_model = parsed["model_binding"]["model_id"]
        if actual_model != expected_model_id:
            failures.append(
                f"model_id mismatch: expected {expected_model_id}, got {actual_model}"
            )

    if expected_dataset_digest is not None:
        actual_dataset = parsed["dataset_binding"]["dataset_digest"]
        if actual_dataset != expected_dataset_digest:
            failures.append(
                f"dataset_digest mismatch: expected {expected_dataset_digest}, "
                f"got {actual_dataset}"
            )

    if expected_grader_digest is not None:
        actual_grader = parsed["grader_binding"]["grader_digest"]
        if actual_grader != expected_grader_digest:
            failures.append(
                f"grader_digest mismatch: expected {expected_grader_digest}, "
                f"got {actual_grader}"
            )

    return {
        "ok": len(failures) == 0,
        "artifact_digest_valid": True,
        "failures": failures,
        "contract_id": parsed["contract_id"],
        "campaign_id": parsed["campaign_id"],
        "run_id": parsed["run_id"],
        "stability_verdict": parsed["stability_verdict"],
        "is_stable": parsed["is_stable"],
        "pass_rate": parsed["pass_rate"],
        "score_mean": parsed["score_mean"],
        "actual_repeats": parsed["actual_repeats"],
        "honesty_note": parsed.get("honesty_statement"),
    }


def assert_runner_cannot_write_grader(
    workspace: Path, grader_path: str, grader_digest: str
) -> None:
    """Verify grader file matches expected digest (tamper detection).

    This is called before grading to ensure the runner did not modify
    the grader. If the digest doesn't match, refuse to grade.
    """
    workspace = resolve_workspace(workspace)
    gpath = ensure_within(workspace, Path(grader_path), label="grader_path")
    if not gpath.is_file():
        raise EvalIntegrityError(f"grader file missing: {grader_path}")
    live_digest = sha256_file(gpath)
    if live_digest != grader_digest:
        raise EvalIntegrityError(
            f"TAMPER DETECTED: grader file modified since contract approval. "
            f"Expected {grader_digest}, got {live_digest}. "
            f"The runner or agent may have attempted to modify the grader."
        )


def assert_results_not_written_by_runner(
    workspace: Path, campaign_id: str, run_id: str, expected_outputs: tuple[str, ...]
) -> None:
    """Verify graded/attestation artifacts do not yet exist at grading start.

    Called at grading time to ensure the runner only produced raw outputs,
    not graded/scored results. ``expected_outputs`` is accepted for API
    symmetry with the contract runner block; existence of those outputs is
    the caller's responsibility (postflight of the runner step).
    """
    del expected_outputs  # reserved for callers that pre-check runner outputs
    directory = eval_integrity_dir(workspace, campaign_id, run_id)

    for graded_file in directory.glob("graded_result_*.json"):
        raise EvalIntegrityError(
            f"INTEGRITY VIOLATION: graded result exists before grading step: {graded_file}. "
            f"The runner or agent may have attempted to write results directly."
        )

    if (directory / "stability_report.json").exists():
        raise EvalIntegrityError(
            "INTEGRITY VIOLATION: stability report exists before grading step. "
            "The runner or agent may have attempted to write the stability report."
        )

    if (directory / "benchmark_attestation.json").exists():
        raise EvalIntegrityError(
            "INTEGRITY VIOLATION: attestation exists before grading step. "
            "The runner or agent may have attempted to write the attestation."
        )

    if (directory / "benchmark_attestation.signed.json").exists():
        raise EvalIntegrityError(
            "INTEGRITY VIOLATION: signed attestation exists before grading step. "
            "The runner or agent may have attempted to write the attestation."
        )


def load_predecessor_receipt(
    workspace: Path, *, campaign_id: str, run_id: str
) -> dict[str, Any]:
    """Load and verify a predecessor run's certificate (chained approval receipt).

    Eval Integrity Mode expects the runner and grader to be separate approved
    RunSpecimen steps linked by predecessor. Uses the real receipt verification
    path (certificate_id recompute, event chain, approval binding, postflight
    outcome). A stub certificate_id alone is refused.
    """
    workspace = resolve_workspace(workspace)
    validate_id(campaign_id)
    validate_id(run_id)
    state_dir = run_state_dir(workspace, campaign_id, run_id)
    cert = load_certificate(state_dir)
    if cert is None:
        raise EvalIntegrityError(
            f"predecessor receipt missing for {campaign_id}/{run_id}; "
            f"approve+postflight the runner step before grading"
        )
    try:
        verified = verify_run_receipt(
            workspace=workspace,
            campaign_id=campaign_id,
            run_id=run_id,
            require_live_provenance=False,
        )
    except CertificateError as exc:
        raise EvalIntegrityError(
            f"predecessor receipt for {campaign_id}/{run_id} failed verification: {exc}"
        ) from exc
    certificate_id = cert.get("certificate_id")
    if not isinstance(certificate_id, str) or not certificate_id:
        raise EvalIntegrityError(
            f"predecessor receipt for {campaign_id}/{run_id} lacks certificate_id"
        )
    if verified.get("certificate_id") not in (None, certificate_id):
        raise EvalIntegrityError(
            f"predecessor verify result certificate_id mismatch for {campaign_id}/{run_id}"
        )
    return {
        "campaign_id": cert.get("campaign_id", campaign_id),
        "run_id": cert.get("run_id", run_id),
        "certificate_id": certificate_id,
        "contract_hash": cert.get("contract_hash"),
        "schema_version": cert.get("schema_version"),
        "run_result": cert.get("run_result"),
        "verified": True,
    }


def prepare_grader_step(
    *,
    workspace: Path,
    contract: EvalIntegrityContract,
    predecessor_campaign_id: str,
    predecessor_run_id: str,
) -> dict[str, Any]:
    """Gate the grader step: predecessor receipt + grader digests + no pre-written results.

    Call this at the start of the separately approved grader run so the scored
    agent cannot have rewritten the grader or planted graded results during the
    runner step.
    """
    if (
        predecessor_campaign_id == contract.campaign_id
        and predecessor_run_id == contract.run_id
    ):
        raise EvalIntegrityError(
            "predecessor must be a distinct runner step "
            "(campaign_id/run_id cannot match the grader contract identity)"
        )
    predecessor = load_predecessor_receipt(
        workspace,
        campaign_id=predecessor_campaign_id,
        run_id=predecessor_run_id,
    )
    assert_runner_cannot_write_grader(
        workspace, contract.grader.grader_path, contract.grader.grader_digest
    )
    assert_results_not_written_by_runner(
        workspace,
        contract.campaign_id,
        contract.run_id,
        contract.runner_outputs,
    )
    return {
        "ok": True,
        "predecessor_receipt_id": predecessor["certificate_id"],
        "predecessor": predecessor,
        "grader_digest": contract.grader.grader_digest,
        "dataset_digest": contract.dataset.dataset_digest,
        "model_config_digest": contract.model.config_digest,
    }


def sign_benchmark_attestation(
    attestation: dict[str, Any],
    key: SigningKey,
) -> dict[str, Any]:
    """HMAC-authenticate a benchmark attestation (stdlib shared-secret MAC).

    Produces a sidecar envelope; does not modify certificate.json schema.
    HMAC is not a digital signature: anyone with the key can forge. Soft keys
    on disk are only as strong as filesystem custody.
    """
    parsed = parse_benchmark_attestation(attestation)
    material = canonical_json_bytes(parsed)
    signature = key.sign(material)
    return {
        "attestation": parsed,
        "signature": {
            "value": signature,
            "key_id": key.key_id,
            "algorithm": key.algorithm,
        },
        "honesty_statement": (
            "HMAC authenticates this attestation under a shared secret. "
            "It does not prove the model did not cheat inside an unconfined run, "
            "and it is not a non-repudiable digital signature."
        ),
    }


def verify_signed_benchmark_attestation(
    signed: dict[str, Any],
    key: SigningKey,
    *,
    expected_contract_digest: str | None = None,
    expected_model_id: str | None = None,
    expected_dataset_digest: str | None = None,
    expected_grader_digest: str | None = None,
) -> dict[str, Any]:
    """Verify HMAC envelope + offline attestation bindings."""
    if not isinstance(signed, dict):
        raise EvalIntegrityError("signed attestation must be a JSON object")
    if "attestation" not in signed or "signature" not in signed:
        raise EvalIntegrityError("signed attestation missing attestation or signature")
    sig = signed["signature"]
    if not isinstance(sig, dict) or "value" not in sig:
        raise EvalIntegrityError("invalid signature format")
    if sig.get("key_id") != key.key_id:
        raise EvalIntegrityError(
            f"key_id mismatch: expected {key.key_id}, got {sig.get('key_id')}"
        )
    algorithm = sig.get("algorithm", SIGNATURE_ALGORITHM)
    if algorithm != key.algorithm:
        raise EvalIntegrityError(
            f"algorithm mismatch: expected {key.algorithm}, got {algorithm}"
        )

    attestation = signed["attestation"]
    if not isinstance(attestation, dict):
        raise EvalIntegrityError("attestation must be a JSON object")
    material = canonical_json_bytes(parse_benchmark_attestation(attestation))
    mac_valid = key.verify(material, str(sig["value"]))
    offline = verify_attestation_offline(
        attestation,
        expected_contract_digest=expected_contract_digest,
        expected_model_id=expected_model_id,
        expected_dataset_digest=expected_dataset_digest,
        expected_grader_digest=expected_grader_digest,
    )
    ok = bool(mac_valid) and bool(offline.get("ok"))
    failures = list(offline.get("failures") or [])
    if not mac_valid:
        failures.append("HMAC verification failed (signature invalid or content tampered)")
    return {
        "ok": ok,
        "mac_valid": bool(mac_valid),
        "artifact_digest_valid": bool(offline.get("artifact_digest_valid")),
        "failures": failures,
        "key_id": key.key_id,
        "algorithm": key.algorithm,
        "contract_id": offline.get("contract_id"),
        "campaign_id": offline.get("campaign_id"),
        "run_id": offline.get("run_id"),
        "stability_verdict": offline.get("stability_verdict"),
        "is_stable": offline.get("is_stable"),
        "pass_rate": offline.get("pass_rate"),
        "score_mean": offline.get("score_mean"),
        "actual_repeats": offline.get("actual_repeats"),
        "honesty_note": offline.get("honesty_note"),
        "mac_note": (
            "HMAC shared-secret MAC only; not a digital signature. "
            "Does not prove model honesty in an unconfined execution."
        ),
    }


def write_signed_benchmark_attestation(
    workspace: Path, campaign_id: str, run_id: str, signed: dict[str, Any]
) -> Path:
    if "attestation" not in signed or "signature" not in signed:
        raise EvalIntegrityError("signed attestation missing attestation or signature")
    parse_benchmark_attestation(signed["attestation"])
    directory = eval_integrity_dir(workspace, campaign_id, run_id)
    ensure_dir(directory)
    path = directory / "benchmark_attestation.signed.json"
    atomic_write_json(path, signed)
    return path


def load_signed_benchmark_attestation(
    workspace: Path, campaign_id: str, run_id: str
) -> dict[str, Any]:
    directory = eval_integrity_dir(workspace, campaign_id, run_id)
    path = directory / "benchmark_attestation.signed.json"
    if not path.is_file():
        raise EvalIntegrityError(f"signed benchmark attestation not found: {path}")
    data = read_json(path)
    if not isinstance(data, dict) or "attestation" not in data:
        raise EvalIntegrityError("invalid signed attestation document")
    parse_benchmark_attestation(data["attestation"])
    return data


def issue_signed_benchmark_attestation(
    *,
    workspace: Path,
    contract: EvalIntegrityContract,
    graded_results: list[dict[str, Any]],
    key: SigningKey,
    predecessor_campaign_id: str,
    predecessor_run_id: str,
) -> dict[str, Any]:
    """After grading: bind predecessor receipt, stability, attestation, HMAC sign.

    Call :func:`prepare_grader_step` at the *start* of the grader approved step
    (before writing graded results). Call this helper only after graded results
    exist. Does not execute the model or grader process.
    """
    if (
        predecessor_campaign_id == contract.campaign_id
        and predecessor_run_id == contract.run_id
    ):
        raise EvalIntegrityError(
            "predecessor must be a distinct runner step "
            "(campaign_id/run_id cannot match the grader contract identity)"
        )
    predecessor = load_predecessor_receipt(
        workspace,
        campaign_id=predecessor_campaign_id,
        run_id=predecessor_run_id,
    )
    assert_runner_cannot_write_grader(
        workspace, contract.grader.grader_path, contract.grader.grader_digest
    )
    if not graded_results:
        raise EvalIntegrityError("cannot issue attestation with no graded results")
    for gr in graded_results:
        _assert_earned_pass(gr)
    _assert_distinct_repeat_bindings(
        graded_results, expected_repeats=contract.expected_repeats
    )

    report = compute_stability_report(contract=contract, graded_results=graded_results)
    write_stability_report(workspace, contract.campaign_id, contract.run_id, report)
    attestation = build_benchmark_attestation(
        contract=contract,
        stability_report=report,
        graded_results=graded_results,
        predecessor_receipt_id=predecessor["certificate_id"],
    )
    write_benchmark_attestation(
        workspace, contract.campaign_id, contract.run_id, attestation
    )
    try:
        signed = sign_benchmark_attestation(attestation, key)
    except SigningError as exc:
        raise EvalIntegrityError(f"attestation signing failed: {exc}") from exc
    signed_path = write_signed_benchmark_attestation(
        workspace, contract.campaign_id, contract.run_id, signed
    )
    return {
        "attestation": attestation,
        "signed": signed,
        "signed_path": str(signed_path),
        "stability_report": report,
        "predecessor_receipt_id": predecessor["certificate_id"],
    }