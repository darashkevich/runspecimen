"""Postflight assertions and certificate issuance."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from runspecimen.approve import load_approval, typed_phrase_fallback_refusal
from runspecimen.certificate import build_certificate, write_certificate
from runspecimen.contract import Contract, check_contract_paths, load_contract
from runspecimen.errors import LeaseError, PostflightError
from runspecimen.events import EventLog
from runspecimen.hashutil import hash_source, sha256_file
from runspecimen.isolation import plan_identity
from runspecimen.lease import hold_workspace_lease
from runspecimen.paths import ensure_within, resolve_workspace, run_state_dir
from runspecimen.state import load_state, update_state
from runspecimen.runtime import runtime_matches, runtime_provenance


def _dig_field(data: Any, dotted: str) -> Any:
    cur = data
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise KeyError(dotted)
        cur = cur[part]
    return cur


def _json_values_equal(actual: Any, expected: Any) -> bool:
    """Compare JSON values without Python's true == 1 / false == 0 coercion."""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _json_values_equal(actual[key], expected[key]) for key in actual
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _json_values_equal(left, right) for left, right in zip(actual, expected)
        )
    return actual == expected


def postflight(
    *,
    contract_path: Path,
    workspace: Path,
) -> dict:
    workspace = resolve_workspace(workspace)
    contract = load_contract(contract_path)
    check_contract_paths(contract, workspace)

    try:
        with hold_workspace_lease(workspace, holder="postflight"):
            return _postflight_under_lease(contract=contract, workspace=workspace)
    except LeaseError as exc:
        raise PostflightError(str(exc)) from exc


@dataclass(frozen=True)
class PostflightEvaluation:
    """Outcome of every postflight assertion against live evidence."""

    failures: list[str]
    output_digests: dict[str, str]
    source_hash: str
    runtime: dict[str, Any]


def evaluate_postflight(
    *,
    contract: Contract,
    workspace: Path,
    state: dict[str, Any],
    approval: Optional[dict[str, Any]],
) -> PostflightEvaluation:
    """Evaluate a finished run without certifying it.

    Read-only: appends no event, issues no certificate and does not move the
    run to ``failed``, so status views can ask whether postflight would pass.
    Raises ``PostflightError`` when the run is not eligible for assertions at
    all; assertion mismatches are returned in ``failures``.
    """
    phase = state.get("phase")
    if phase == "abandoned":
        raise PostflightError(
            "postflight refused: run was abandoned (permanently terminal)"
        )
    if phase not in {"completed", "failed"}:
        raise PostflightError(
            f"postflight requires completed/failed run; phase={phase!r}"
        )
    if "exit_code" not in state:
        raise PostflightError("run state missing exit_code")
    if state.get("run_result") != "completed":
        raise PostflightError(
            f"cannot certify orchestration result={state.get('run_result')!r}; "
            "only completed executions are eligible"
        )

    # Exact provenance gate before any outcome assertions.
    if contract.execution_approval is not None:
        raise PostflightError(typed_phrase_fallback_refusal(contract.execution_approval))
    if approval is None:
        raise PostflightError("no approval present; cannot verify contract provenance")
    if contract.contract_hash != approval.get("contract_hash"):
        raise PostflightError(
            "current contract hash differs from approval "
            f"(live={contract.contract_hash}, approval={approval.get('contract_hash')})"
        )
    if contract.contract_hash != state.get("contract_hash"):
        raise PostflightError(
            "current contract hash differs from run state "
            f"(live={contract.contract_hash}, state={state.get('contract_hash')})"
        )
    if state.get("campaign_id") != contract.campaign_id or state.get("run_id") != contract.run_id:
        raise PostflightError("run state identity differs from current contract")

    runtime = runtime_provenance(contract, workspace)
    runtime_ok, runtime_reason = runtime_matches(approval, runtime)
    if not runtime_ok:
        raise PostflightError(runtime_reason)
    if state.get("runtime", {}).get("runtime_id") != runtime["runtime_id"]:
        raise PostflightError("runtime provenance differs from run state")

    failures: list[str] = []
    pf = contract.postflight

    actual_exit = state.get("exit_code")
    # False == 0 and 0.0 == 0; require an exact int (reject bool/float).
    if type(actual_exit) is not int or actual_exit != pf.exit_code:
        failures.append(f"exit_code: expected {pf.exit_code}, got {actual_exit}")

    output_digests: dict[str, str] = {}
    if pf.require_outputs:
        for rel in contract.outputs_required:
            path = ensure_within(workspace, Path(rel), label=f"output {rel!r}")
            if not path.is_file():
                failures.append(f"required output missing: {rel}")
            else:
                output_digests[rel] = sha256_file(path)

    for rel, expected in pf.output_sha256.items():
        path = ensure_within(workspace, Path(rel), label=f"output_sha256 {rel!r}")
        if not path.is_file():
            failures.append(f"output_sha256 target missing: {rel}")
            continue
        digest = sha256_file(path)
        output_digests[rel] = digest
        if digest != expected:
            failures.append(f"output sha256 mismatch for {rel}: expected {expected}, got {digest}")

    for assertion in pf.json_equals:
        path = ensure_within(
            workspace, Path(assertion.path), label=f"json_equals {assertion.path!r}"
        )
        if not path.is_file():
            failures.append(f"json_equals target missing: {assertion.path}")
            continue
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            actual = _dig_field(data, assertion.field)
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            failures.append(f"json_equals {assertion.path}:{assertion.field}: {exc}")
            continue
        if not _json_values_equal(actual, assertion.equals):
            failures.append(
                f"json_equals {assertion.path}:{assertion.field}: "
                f"expected {assertion.equals!r}, got {actual!r}"
            )
        else:
            output_digests[assertion.path] = sha256_file(path)

    source_hash, _ = hash_source(
        workspace, list(contract.source.roots), list(contract.source.excludes)
    )
    # source_unchanged is required true by contract validation.
    expected_source = approval.get("source_hash")
    if expected_source is None:
        failures.append("source_unchanged: no baseline source_hash in approval")
    elif source_hash != expected_source:
        failures.append(
            f"source changed since approval: expected {expected_source}, got {source_hash}"
        )
    if source_hash != state.get("source_hash"):
        failures.append(
            f"source changed since run: expected {state.get('source_hash')}, got {source_hash}"
        )

    approved_isolation = approval.get("isolation") if isinstance(approval, dict) else None
    run_isolation = state.get("isolation")
    if approved_isolation is not None or run_isolation is not None:
        if not isinstance(approved_isolation, dict) or not isinstance(run_isolation, dict):
            failures.append("isolation record missing from approval or run state")
        elif plan_identity(approved_isolation) != plan_identity(run_isolation):
            failures.append("isolation applied at run does not match the approval")
    approved_policy = approval.get("policy") if isinstance(approval, dict) else None
    run_policy = state.get("policy")
    if approved_policy != run_policy:
        failures.append("shared policy applied at run does not match the approval")

    return PostflightEvaluation(
        failures=failures,
        output_digests=output_digests,
        source_hash=source_hash,
        runtime=runtime,
    )


def _postflight_under_lease(*, contract: Contract, workspace: Path) -> dict:
    state_dir = run_state_dir(workspace, contract.campaign_id, contract.run_id)
    state = load_state(state_dir)
    approval = load_approval(state_dir)
    evaluation = evaluate_postflight(
        contract=contract, workspace=workspace, state=state, approval=approval
    )
    failures = evaluation.failures
    output_digests = evaluation.output_digests
    source_hash = evaluation.source_hash
    runtime = evaluation.runtime

    log = EventLog.for_state_dir(state_dir)
    if failures:
        log.append("postflight_failed", {"failures": failures})
        update_state(state_dir, phase="failed", postflight_ok=False, postflight_failures=failures)
        raise PostflightError("; ".join(failures))

    chain_ok, chain_msg = log.verify_chain()
    if not chain_ok:
        raise PostflightError(f"event log chain invalid before certificate: {chain_msg}")

    assertions_body = {
        "contract_hash": contract.contract_hash,
        "exit_code": state.get("exit_code"),
        "output_digests": dict(sorted(output_digests.items())),
        "source_hash": source_hash,
        "runtime": runtime,
    }
    assertions_rec = log.append("postflight_assertions_ok", assertions_body)
    evidence_attestation = None
    from runspecimen.requirements import attestation_path
    from runspecimen.atomic import read_json as _read_json
    from runspecimen.artifact import verify_artifact_digest as _verify_att

    att_file = attestation_path(workspace, contract.campaign_id, contract.run_id)
    if att_file.is_file():
        try:
            loaded_att = _read_json(att_file)
            _verify_att(loaded_att)
            from runspecimen.requirements import load_evidence_report

            current = load_evidence_report(
                workspace, contract.campaign_id, contract.run_id
            )
            # A digest-valid sidecar is not the current capture. Omit it
            # rather than bind a stale evidence_report_digest.
            if (
                isinstance(loaded_att, dict)
                and loaded_att.get("evidence_report_digest") == current.get("artifact_digest")
            ):
                evidence_attestation = loaded_att
        except Exception:  # noqa: BLE001
            evidence_attestation = None
    cert = build_certificate(
        contract=contract,
        state=state,
        source_hash=source_hash,
        output_digests=output_digests,
        event_head=assertions_rec.event_hash,
        approval=approval,
        runtime=runtime,
        evidence_attestation=evidence_attestation if isinstance(evidence_attestation, dict) else None,
    )
    write_certificate(state_dir, cert)
    log.append(
        "certificate_issued",
        {
            "certificate_id": cert["certificate_id"],
            "event_head": cert["event_head"],
            "output_digests": output_digests,
        },
    )
    update_state(
        state_dir,
        phase="postflighted",
        postflight_ok=True,
        campaign_id=contract.campaign_id,
        run_id=contract.run_id,
        contract_hash=contract.contract_hash,
        source_hash=source_hash,
        certificate_id=cert["certificate_id"],
        output_digests=output_digests,
        runtime=runtime,
    )
    return cert
