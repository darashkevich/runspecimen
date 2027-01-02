"""Preflight checks before a bounded run."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from runspecimen.approve import (
    approval_is_valid,
    load_approval,
    typed_phrase_fallback_refusal,
)
from runspecimen.certificate import verify_run_receipt
from runspecimen.contract import (
    Contract,
    check_contract_paths,
    load_contract,
    validate_caps,
)
from runspecimen.errors import CertificateError, LeaseError, PreflightError
from runspecimen.events import EventLog
from runspecimen.hashutil import hash_source
from runspecimen.isolation import plans_match
from runspecimen.lease import hold_workspace_lease
from runspecimen.paths import ensure_within, resolve_workspace, run_state_dir
from runspecimen.state import load_state, update_state
from runspecimen.runtime import runtime_matches, runtime_provenance
from runspecimen.tripwire import assert_tripwire_feasible


def check_predecessor(workspace: Path, contract: Contract) -> None:
    pred = contract.predecessor
    if pred is None:
        return
    pred_dir = run_state_dir(workspace, pred.campaign_id, pred.run_id)
    if not (pred_dir / "state.json").exists():
        raise PreflightError(f"predecessor not found: {pred.campaign_id}/{pred.run_id}")
    state = load_state(pred_dir)
    phase = state.get("phase")
    if pred.refuse_if_failed and phase in {"failed", "abandoned"}:
        raise PreflightError(f"predecessor {phase}: {pred.campaign_id}/{pred.run_id}")
    if pred.refuse_if_failed and state.get("run_result") in {"failed", "timeout", "abandoned"}:
        raise PreflightError(
            f"predecessor run_result={state.get('run_result')!r}: "
            f"{pred.campaign_id}/{pred.run_id}"
        )
    if pred.require_postflight:
        if phase != "postflighted":
            raise PreflightError(
                f"predecessor not postflighted (phase={phase!r}): "
                f"{pred.campaign_id}/{pred.run_id}"
            )
        try:
            verify_run_receipt(
                workspace=workspace,
                campaign_id=pred.campaign_id,
                run_id=pred.run_id,
                require_live_provenance=False,
            )
        except CertificateError as exc:
            raise PreflightError(
                f"predecessor receipt verification failed "
                f"({pred.campaign_id}/{pred.run_id}): {exc}"
            ) from exc


def check_outputs_absent(workspace: Path, contract: Contract) -> None:
    for rel in contract.asserted_output_paths:
        path = ensure_within(workspace, Path(rel), label=f"output {rel!r}")
        if path.exists():
            raise PreflightError(f"asserted output already exists (refuse overwrite): {rel}")


@dataclass(frozen=True)
class LaunchConditions:
    """Live facts that ``check_launch_conditions`` matched to the approval."""

    runtime: dict[str, Any]
    isolation: dict[str, Any]
    isolation_image: Optional[dict[str, Any]]


def check_runtime_unchanged(
    workspace: Path, contract: Contract, approval: dict[str, Any]
) -> dict[str, Any]:
    """Refuse when the live executable provenance differs from the approval."""
    runtime = runtime_provenance(contract, workspace)
    ok, reason = runtime_matches(approval, runtime)
    if not ok:
        raise PreflightError(reason)
    return runtime


def check_launch_conditions(
    workspace: Path,
    contract: Contract,
    approval: dict[str, Any],
    *,
    source_hash: str,
) -> LaunchConditions:
    """Refuse when an approved contract could not launch right now.

    Read-only: writes no event and changes no state, so status views can ask
    the same question preflight asks. Approval validity (chain and TTL) is the
    caller's check, because only the caller knows which clock applies.
    """
    runtime = check_runtime_unchanged(workspace, contract, approval)

    if contract.contract_hash != approval["contract_hash"]:
        raise PreflightError("changed provenance: contract hash drift")
    if source_hash != approval["source_hash"]:
        raise PreflightError("changed provenance: source hash drift")

    check_outputs_absent(workspace, contract)
    check_predecessor(workspace, contract)

    from runspecimen.policy import execution_constraints_with_image
    from runspecimen.isolation_image import assert_image_unchanged

    isolation, policy, isolation_image = execution_constraints_with_image(
        contract, workspace
    )
    if not plans_match(approval.get("isolation"), isolation):
        raise PreflightError("isolation backend does not match the approval")
    assert_image_unchanged(approval.get("isolation_image"), isolation_image)
    if approval.get("policy") != policy:
        raise PreflightError("shared policy does not match the approval")
    assert_tripwire_feasible(contract)

    from runspecimen.mcp_pinning import assert_contract_pins_unchanged

    assert_contract_pins_unchanged(contract, workspace)
    return LaunchConditions(
        runtime=runtime, isolation=isolation, isolation_image=isolation_image
    )


def preflight(
    *,
    contract_path: Path,
    workspace: Path,
    now: Optional[float] = None,
) -> dict:
    """Refuse unsafe/stale conditions; record preflight_ok when clean."""
    workspace = resolve_workspace(workspace)
    contract = load_contract(contract_path)
    check_contract_paths(contract, workspace)
    validate_caps(contract.caps)

    try:
        with hold_workspace_lease(workspace, holder="preflight"):
            return _preflight_under_lease(contract=contract, workspace=workspace, now=now)
    except LeaseError as exc:
        raise PreflightError(str(exc)) from exc


def _preflight_under_lease(
    *,
    contract: Contract,
    workspace: Path,
    now: Optional[float],
) -> dict:
    state_dir = run_state_dir(workspace, contract.campaign_id, contract.run_id)
    state = load_state(state_dir)
    phase = state.get("phase")
    if phase in {"running", "completed", "failed", "postflighted", "abandoned"}:
        raise PreflightError(f"run already in phase={phase!r}; refuse re-entry")
    if contract.execution_approval is not None:
        raise PreflightError(typed_phrase_fallback_refusal(contract.execution_approval))
    approval = load_approval(state_dir)
    if approval is None:
        raise PreflightError("no approval present; run approve first")

    source_hash, _ = hash_source(
        workspace, list(contract.source.roots), list(contract.source.excludes)
    )
    ok, reason = approval_is_valid(
        approval, contract, source_hash, now=now, state_dir=state_dir
    )
    if not ok:
        raise PreflightError(reason)
    conditions = check_launch_conditions(
        workspace, contract, approval, source_hash=source_hash
    )
    runtime = conditions.runtime
    isolation = conditions.isolation
    isolation_image = conditions.isolation_image

    ts = time.time() if now is None else now
    ok, reason = approval_is_valid(
        approval, contract, source_hash, now=ts, state_dir=state_dir
    )
    if not ok:
        raise PreflightError(reason)

    result = {
        "ok": True,
        "campaign_id": contract.campaign_id,
        "run_id": contract.run_id,
        "contract_hash": contract.contract_hash,
        "source_hash": source_hash,
        "runtime": runtime,
        "approval_expires_at_unix": approval["expires_at_unix"],
        "isolation_backend": isolation.get("backend"),
        "isolation_enforced": isolation.get("enforced"),
    }
    if isolation_image is not None:
        result["isolation_image_digest"] = isolation_image.get("image_digest")
    log = EventLog.for_state_dir(state_dir)
    log.append("preflight_ok", result)
    update_state(
        state_dir,
        phase="preflighted",
        campaign_id=contract.campaign_id,
        run_id=contract.run_id,
        contract_hash=contract.contract_hash,
        source_hash=source_hash,
        runtime=runtime,
        preflight_at_unix=ts,
    )
    return result
