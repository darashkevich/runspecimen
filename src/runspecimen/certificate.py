"""Tamper-evident run certificates and strict verification."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional, Union

from runspecimen.atomic import atomic_write_json, read_json
from runspecimen.contract import Contract
from runspecimen.errors import CertificateError
from runspecimen.events import EventLog, EventRecord, utc_now_iso
from runspecimen.hashutil import canonical_json_bytes, hash_source, sha256_bytes, sha256_file
from runspecimen.paths import CERTIFICATE_FILENAME, STATE_FILENAME, ensure_within, run_state_dir
from runspecimen.runtime import runtime_provenance
from runspecimen.schema import (
    CURRENT_RECEIPT_SCHEMA_VERSION,
    assert_certificate_known_keys,
    assert_supported_receipt_schema,
    certificate_id_material,
)
from runspecimen.state import load_state

# Bound trailing promote trail after certificate_issued (OnlyWhen M1-07/M1-08).
# Exact rule: zero events, OR promote_started, OR promote_started then
# promote_completed. Legacy onlywhen_budget_promoted and any other type refuse.
# ``require_trailing_promote=True`` (OnlyWhen Outcome Check) refuses zero /
# started-only and refuses promote events anywhere except that trailing slot.
PROMOTE_STARTED_EVENT = "promote_started"
PROMOTE_COMPLETED_EVENT = "promote_completed"
PROMOTE_LEGACY_EVENT = "onlywhen_budget_promoted"
_PROMOTE_EVENT_TYPES = frozenset(
    {
        PROMOTE_STARTED_EVENT,
        PROMOTE_COMPLETED_EVENT,
        PROMOTE_LEGACY_EVENT,
    }
)

# Certified output that promotion copies onto the live target. Defined here so
# the engine and ``onlywhen_approve`` (which imports this module) share one path.
PROMOTED_OUTPUT_RELPATH = "onlywhen/applied/budget-applied.json"

_PROMOTE_BODY_REQUIRED_KEYS = frozenset(
    {
        "campaign_id",
        "run_id",
        "approval_event_hash",
        "proposal_id",
        "proposal_revision",
        "contract_hash",
        "proposal_seal_sha256",
        "before_digest",
        "after_digest",
    }
)


def certificate_path(state_dir: Path) -> Path:
    return state_dir / CERTIFICATE_FILENAME


def load_certificate(state_dir: Path) -> Optional[dict[str, Any]]:
    path = certificate_path(state_dir)
    if not path.exists():
        return None
    return read_json(path)


def write_certificate(state_dir: Path, cert: dict[str, Any]) -> None:
    atomic_write_json(certificate_path(state_dir), cert)


def build_certificate(
    *,
    contract: Contract,
    state: dict[str, Any],
    source_hash: str,
    output_digests: dict[str, str],
    event_head: str,
    approval: Optional[dict[str, Any]],
    runtime: dict[str, Any],
    evidence_attestation: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    body = {
        "approval_expires_at_unix": (approval or {}).get("expires_at_unix"),
        "campaign_id": contract.campaign_id,
        "contract_hash": contract.contract_hash,
        "event_head": event_head,
        "exit_code": state.get("exit_code"),
        "issued_at": utc_now_iso(),
        "output_digests": dict(sorted(output_digests.items())),
        "run_id": contract.run_id,
        "run_result": state.get("run_result"),
        "runtime": runtime,
        "schema_version": CURRENT_RECEIPT_SCHEMA_VERSION,
        "source_hash": source_hash,
    }
    isolation = state.get("isolation")
    if isolation is None and approval is not None:
        isolation = approval.get("isolation")
    if isolation is not None:
        body["isolation"] = isolation
    policy = state.get("policy")
    if policy is None and approval is not None:
        policy = approval.get("policy")
    if policy is not None:
        body["policy"] = policy
    approver = (approval or {}).get("approver")
    if approver is not None:
        body["approver"] = approver
    if evidence_attestation is not None:
        body["evidence_attestation"] = {
            "evidence_report_digest": evidence_attestation.get("evidence_report_digest"),
            "attestation_digest": evidence_attestation.get("artifact_digest"),
            "aggregate_outcome": evidence_attestation.get("aggregate_outcome"),
            "manifest_hash": evidence_attestation.get("manifest_hash"),
        }
    confirm_channel = (approval or {}).get("confirm_channel")
    if confirm_channel is not None:
        body["confirm_channel"] = confirm_channel
    tripwire = state.get("tripwire")
    if tripwire is None and approval is not None:
        tripwire = approval.get("tripwire")
    if tripwire is not None:
        from runspecimen.tripwire import tripwire_receipt_fields

        receipt_tripwire = tripwire_receipt_fields(tripwire)
        if receipt_tripwire is not None:
            body["tripwire"] = receipt_tripwire
    certificate_id = sha256_bytes(canonical_json_bytes(certificate_id_material(body)))
    return {"certificate_id": certificate_id, **body}


def _recompute_certificate_id(cert: dict[str, Any]) -> str:
    return sha256_bytes(canonical_json_bytes(certificate_id_material(cert)))


def _require_sha256_hex_field(value: Any, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise CertificateError(f"promote event {label} must be a 64-char hex digest")
    if any(ch not in "0123456789abcdef" for ch in value.lower()):
        raise CertificateError(f"promote event {label} must be a 64-char hex digest")
    return value.lower()


def certified_promoted_output_digest(cert: Any) -> str:
    """Digest postflight certified for the output that promotion makes live.

    Prefers the pinned applied output. A receipt with exactly one certified
    output is unambiguous, so its digest is used. Anything else refuses:
    promoted bytes must never be accepted without a certified counterpart.
    """
    digests = cert.get("output_digests") if isinstance(cert, dict) else None
    if not isinstance(digests, dict):
        raise CertificateError("certificate output_digests missing or invalid")
    if PROMOTED_OUTPUT_RELPATH in digests:
        certified = digests[PROMOTED_OUTPUT_RELPATH]
    elif len(digests) == 1:
        certified = next(iter(digests.values()))
    else:
        raise CertificateError(
            "certificate does not identify the certified output a promote "
            "trail must match"
        )
    if (
        not isinstance(certified, str)
        or len(certified) != 64
        or any(ch not in "0123456789abcdef" for ch in certified.lower())
    ):
        raise CertificateError("certified output digest must be a 64-char hex digest")
    return certified.lower()


def _latest_approval_event_hash(records: list[EventRecord], *, before_idx: int) -> str:
    """Latest ``approval`` event hash strictly before ``before_idx``."""
    for rec in reversed(records[:before_idx]):
        if rec.type == "approval":
            return str(rec.event_hash)
    raise CertificateError(
        "promote trail requires a chained approval event before certificate_issued"
    )


def _validate_bound_promote_body(
    body: Any,
    *,
    cert: dict[str, Any],
    approval_event_hash: str,
    label: str,
) -> dict[str, Any]:
    """Validate one promote event body against cert + approval binding."""
    if not isinstance(body, dict):
        raise CertificateError(f"{label} body must be an object")
    unknown = set(body.keys()) - _PROMOTE_BODY_REQUIRED_KEYS
    if unknown:
        raise CertificateError(
            f"{label} unknown fields refused: {sorted(unknown)}"
        )
    missing = _PROMOTE_BODY_REQUIRED_KEYS - set(body.keys())
    if missing:
        raise CertificateError(
            f"{label} missing required fields: {sorted(missing)}"
        )

    if body.get("campaign_id") != cert["campaign_id"]:
        raise CertificateError(f"{label} campaign_id does not match certificate")
    if body.get("run_id") != cert["run_id"]:
        raise CertificateError(f"{label} run_id does not match certificate")
    contract_hash = _require_sha256_hex_field(body.get("contract_hash"), "contract_hash")
    if contract_hash != str(cert["contract_hash"]).lower():
        raise CertificateError(f"{label} contract_hash does not match certificate")
    approval_hash = _require_sha256_hex_field(
        body.get("approval_event_hash"), "approval_event_hash"
    )
    if approval_hash != approval_event_hash.lower():
        raise CertificateError(
            f"{label} approval_event_hash does not match chained approval"
        )
    proposal_id = body.get("proposal_id")
    if not isinstance(proposal_id, str) or not proposal_id or "\x00" in proposal_id:
        raise CertificateError(f"{label} proposal_id must be a non-empty string")
    proposal_revision = body.get("proposal_revision")
    if isinstance(proposal_revision, bool) or not isinstance(proposal_revision, int):
        raise CertificateError(f"{label} proposal_revision must be an integer")
    if proposal_revision < 1:
        raise CertificateError(f"{label} proposal_revision must be >= 1")
    proposal_seal = _require_sha256_hex_field(
        body.get("proposal_seal_sha256"), "proposal_seal_sha256"
    )
    _require_sha256_hex_field(body.get("before_digest"), "before_digest")
    after_digest = _require_sha256_hex_field(body.get("after_digest"), "after_digest")
    if after_digest != certified_promoted_output_digest(cert):
        raise CertificateError(
            f"{label} after_digest does not match the certified output digest"
        )
    return {
        "campaign_id": body["campaign_id"],
        "run_id": body["run_id"],
        "approval_event_hash": approval_hash,
        "proposal_id": proposal_id,
        "proposal_revision": proposal_revision,
        "contract_hash": contract_hash,
        "proposal_seal_sha256": proposal_seal,
        "before_digest": str(body["before_digest"]).lower(),
        "after_digest": after_digest,
    }


def _verify_bound_promote_trail(
    trail: list[EventRecord],
    *,
    cert: dict[str, Any],
    approval_event_hash: str,
    issued: EventRecord,
    require: bool = False,
) -> None:
    """Exact trailing rule after ``certificate_issued``.

    Permit only:
    - zero events (final event remains ``certificate_issued``), or
    - exactly ``promote_started``, or
    - exactly ``promote_started`` then ``promote_completed``.

    When ``require`` is True (OnlyWhen Outcome Check), zero and started-only
    trails refuse; the trail must be exactly ``promote_started`` then
    ``promote_completed``.

    Each promote event must bind run_id, approval event hash, proposal id /
    revision, contract digest, approval-bound ``proposal_seal_sha256``, and
    before/after digests. ``after_digest`` must equal the certified output
    digest: a receipt never vouches for promoted bytes that postflight did not
    certify (Astra run22 P2-1). ``promote_completed`` must reference its
    ``promote_started`` (same bindings + hash-chain link). Refuse duplicates,
    reorders, legacy ``onlywhen_budget_promoted``, foreign bindings, and any
    other event type.
    """
    if not trail:
        if require:
            raise CertificateError(
                "exact bound trailing promote trail required "
                f"({PROMOTE_STARTED_EVENT!r} then {PROMOTE_COMPLETED_EVENT!r} "
                "after certificate_issued)"
            )
        return

    if any(rec.type == PROMOTE_LEGACY_EVENT for rec in trail):
        raise CertificateError(
            f"legacy {PROMOTE_LEGACY_EVENT!r} after certificate_issued is refused"
        )

    if len(trail) == 1:
        started = trail[0]
        if require:
            raise CertificateError(
                "exact bound trailing promote trail required "
                f"(got {started.type!r} only; need "
                f"{PROMOTE_STARTED_EVENT!r}+{PROMOTE_COMPLETED_EVENT!r})"
            )
        if started.type != PROMOTE_STARTED_EVENT:
            raise CertificateError(
                f"unexpected event after certificate_issued: {started.type!r} "
                f"(only {PROMOTE_STARTED_EVENT!r} or "
                f"{PROMOTE_STARTED_EVENT!r}+{PROMOTE_COMPLETED_EVENT!r} allowed)"
            )
        if started.prev_hash != issued.event_hash:
            raise CertificateError(
                "promote_started must chain directly from certificate_issued"
            )
        _validate_bound_promote_body(
            started.body,
            cert=cert,
            approval_event_hash=approval_event_hash,
            label="promote_started",
        )
        return

    if len(trail) == 2:
        started, completed = trail[0], trail[1]
        if started.type != PROMOTE_STARTED_EVENT:
            raise CertificateError(
                f"promote trail must begin with {PROMOTE_STARTED_EVENT!r}, "
                f"got {started.type!r}"
            )
        if completed.type != PROMOTE_COMPLETED_EVENT:
            raise CertificateError(
                f"promote trail second event must be {PROMOTE_COMPLETED_EVENT!r}, "
                f"got {completed.type!r}"
            )
        if started.prev_hash != issued.event_hash:
            raise CertificateError(
                "promote_started must chain directly from certificate_issued"
            )
        if completed.prev_hash != started.event_hash:
            raise CertificateError(
                "promote_completed must reference its promote_started "
                "(hash-chain prev_hash mismatch)"
            )
        started_bind = _validate_bound_promote_body(
            started.body,
            cert=cert,
            approval_event_hash=approval_event_hash,
            label="promote_started",
        )
        completed_bind = _validate_bound_promote_body(
            completed.body,
            cert=cert,
            approval_event_hash=approval_event_hash,
            label="promote_completed",
        )
        if started_bind != completed_bind:
            raise CertificateError(
                "promote_completed bindings must match promote_started "
                "(foreign or mutated promote trail refused)"
            )
        return

    # Extra / duplicate promote events or anything longer.
    types = [rec.type for rec in trail]
    raise CertificateError(
        f"refuse extra or duplicate events after certificate_issued: {types!r} "
        f"(only zero, {PROMOTE_STARTED_EVENT!r}, or "
        f"{PROMOTE_STARTED_EVENT!r}+{PROMOTE_COMPLETED_EVENT!r} allowed)"
    )


def _verify_issuance_ordering(
    log: EventLog,
    cert: dict[str, Any],
    *,
    require_trailing_promote: bool = False,
) -> None:
    records = log.read_all()
    if not records:
        raise CertificateError("event log empty; missing certificate issuance events")

    assertions_idx = None
    for i, rec in enumerate(records):
        if rec.type == "postflight_assertions_ok" and rec.event_hash == cert["event_head"]:
            assertions_idx = i
            break
    if assertions_idx is None:
        raise CertificateError(
            "certificate event_head does not match a postflight_assertions_ok event"
        )

    if assertions_idx + 1 >= len(records):
        raise CertificateError("missing certificate_issued event after postflight_assertions_ok")

    issued = records[assertions_idx + 1]
    if issued.type != "certificate_issued":
        raise CertificateError(
            f"expected certificate_issued immediately after assertions_ok, got {issued.type!r}"
        )
    if issued.body.get("certificate_id") != cert["certificate_id"]:
        raise CertificateError("certificate_issued event certificate_id mismatch")
    if issued.body.get("event_head") != cert["event_head"]:
        raise CertificateError("certificate_issued event event_head mismatch")

    matching_issued = [
        rec
        for rec in records
        if (
            rec.type == "certificate_issued"
            and rec.body.get("certificate_id") == cert["certificate_id"]
        )
    ]
    if not matching_issued:
        raise CertificateError("no matching certificate_issued event")
    if matching_issued[0].event_hash != issued.event_hash:
        raise CertificateError("certificate issuance ordering fork detected")
    if len(matching_issued) != 1:
        raise CertificateError("duplicate certificate_issued events refused")

    if require_trailing_promote:
        # Promote events may appear only in the exact trailing slot.
        for rec in records[: assertions_idx + 2]:
            if rec.type in _PROMOTE_EVENT_TYPES:
                raise CertificateError(
                    f"promote event {rec.type!r} must appear only after "
                    "certificate_issued in the exact trailing position"
                )

    trail = records[assertions_idx + 2 :]
    if not trail:
        if require_trailing_promote:
            raise CertificateError(
                "exact bound trailing promote trail required "
                f"({PROMOTE_STARTED_EVENT!r} then {PROMOTE_COMPLETED_EVENT!r} "
                "after certificate_issued)"
            )
        # Plain engine receipts: final event remains certificate_issued.
        if records[-1].event_hash != issued.event_hash:
            raise CertificateError(
                "final event is not the matching certificate_issued event"
            )
        return

    # Bound promote trail only (exact shapes). Requires chained approval.
    approval_event_hash = _latest_approval_event_hash(
        records, before_idx=assertions_idx + 1
    )
    _verify_bound_promote_trail(
        trail,
        cert=cert,
        approval_event_hash=approval_event_hash,
        issued=issued,
        require=require_trailing_promote,
    )


def _verify_live_outputs(workspace: Path, cert: dict[str, Any]) -> None:
    digests = cert.get("output_digests")
    if not isinstance(digests, dict):
        raise CertificateError("certificate output_digests missing or invalid")
    for rel, expected in digests.items():
        if not isinstance(rel, str) or not isinstance(expected, str):
            raise CertificateError("invalid output_digests entry")
        path = ensure_within(workspace, Path(rel), label=f"output {rel!r}")
        if not path.is_file():
            raise CertificateError(f"recorded output missing on disk: {rel}")
        live = sha256_file(path)
        if live != expected:
            raise CertificateError(
                f"live output digest mismatch for {rel}: expected {expected}, got {live}"
            )


MISSING_BOUND_APPROVAL = (
    "This receipt has no bound approval event matching approval.json. "
    "Inconsistent edits to local records can be detected, but a program that can rewrite those files can fabricate consistent evidence. "
    "A bound approval event is a recorded local step, not cryptographic proof of a human."
)
HOLDER_RECEIPT_INCONSISTENT = (
    "This receipt's holder record is not consistent with the certificate."
)


def _require_bound_approval_or_holder(
    *,
    state_dir: Path,
    cert: dict[str, Any],
    state: dict[str, Any],
    log: EventLog,
) -> Optional[str]:
    """ok:true only with a chained approval event or a consistent holder receipt.

    confirm_channel is taken from the certificate (bound into certificate_id)
    and cross-checked against the latest approval event. It is never displayed
    from an unbound approval.json side file.
    """
    from runspecimen.approve import (
        ALLOWED_CONFIRM_CHANNELS,
        UNKNOWN_CONFIRM_CHANNEL,
        approval_matches_latest_event,
        latest_approval_event,
        load_approval,
    )

    approval = load_approval(state_dir)
    holder = state.get("execution_holder")
    rec = latest_approval_event(state_dir)

    if rec is not None:
        if not isinstance(approval, dict):
            raise CertificateError(MISSING_BOUND_APPROVAL)
        bound_ok, bound_reason = approval_matches_latest_event(approval, state_dir)
        if not bound_ok:
            raise CertificateError(bound_reason)
        event_channel = rec.body.get("confirm_channel")
        if event_channel not in ALLOWED_CONFIRM_CHANNELS:
            raise CertificateError(UNKNOWN_CONFIRM_CHANNEL)
        cert_channel = cert.get("confirm_channel")
        if cert_channel != event_channel:
            raise CertificateError(
                "certificate confirm_channel does not match the chained approval event"
            )
        if cert.get("approval_expires_at_unix") != rec.body.get("expires_at_unix"):
            raise CertificateError(
                "certificate approval expiry does not match the chained approval event"
            )
        return str(event_channel)

    if isinstance(holder, dict) and holder.get("holder_id"):
        if isinstance(approval, dict):
            raise CertificateError(
                "a workspace approval cannot replace the execution holder"
            )
        if cert.get("confirm_channel") not in (None,):
            raise CertificateError(HOLDER_RECEIPT_INCONSISTENT)
        return None

    raise CertificateError(MISSING_BOUND_APPROVAL)


def verify_run_receipt(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    contract: Optional[Contract] = None,
    require_live_provenance: bool = False,
    require_trailing_promote: bool = False,
) -> dict[str, Any]:
    """Strict verification of a postflighted run receipt.

    Always checks: certificate integrity, state identity/phase, event chain,
    assertions_ok→certificate_issued ordering (with the exact bound trailing
    promote rule: zero events, or ``promote_started``, or
    ``promote_started`` then ``promote_completed``), and live output digests.

    When require_live_provenance is True, contract must be provided and current
    contract/source hashes are rehashed and compared to the certificate/state.

    When require_trailing_promote is True (OnlyWhen Outcome Check), the trail
    must be exactly ``promote_started`` then ``promote_completed`` after
    ``certificate_issued``, bound to this run/approval/digests; promote events
    anywhere else refuse. In both modes any trailing promote event must carry
    the certified output digest as its ``after_digest``. Plain receipts without a promote trail remain valid
    when this flag is False (default).
    """
    workspace = workspace.resolve()
    state_dir = run_state_dir(workspace, campaign_id, run_id)

    if not (state_dir / STATE_FILENAME).exists():
        raise CertificateError("state.json missing (deleted or never written)")

    cert = load_certificate(state_dir)
    if cert is None:
        raise CertificateError("certificate not found")

    assert_certificate_known_keys(cert)
    assert_supported_receipt_schema(cert)

    required = [
        "certificate_id",
        "campaign_id",
        "run_id",
        "contract_hash",
        "source_hash",
        "event_head",
        "output_digests",
        "issued_at",
        "runtime",
    ]
    for key in required:
        if key not in cert:
            raise CertificateError(f"certificate missing field: {key}")

    if _recompute_certificate_id(cert) != cert["certificate_id"]:
        raise CertificateError("certificate_id mismatch (tampered certificate body)")

    if cert["campaign_id"] != campaign_id or cert["run_id"] != run_id:
        raise CertificateError("certificate campaign_id/run_id does not match requested identity")

    state = load_state(state_dir)
    if not isinstance(state, dict):
        raise CertificateError("state.json must be a JSON object")
    if state.get("phase") != "postflighted":
        raise CertificateError(f"state phase must be postflighted, got {state.get('phase')!r}")

    for field in ("campaign_id", "run_id", "contract_hash", "source_hash", "certificate_id"):
        if state.get(field) != cert[field]:
            raise CertificateError(f"state {field} does not match certificate")

    if state.get("campaign_id") != campaign_id or state.get("run_id") != run_id:
        raise CertificateError("state campaign_id/run_id does not match requested identity")

    log = EventLog.for_state_dir(state_dir)
    ok, msg = log.verify_chain()
    if not ok:
        raise CertificateError(f"event log chain invalid: {msg}")

    _verify_issuance_ordering(
        log, cert, require_trailing_promote=require_trailing_promote
    )
    _verify_live_outputs(workspace, cert)

    confirm_channel = _require_bound_approval_or_holder(
        state_dir=state_dir,
        cert=cert,
        state=state,
        log=log,
    )

    # When a receipt binds evidence_attestation, verify the associated report digest.
    evidence_binding = None
    ea = cert.get("evidence_attestation")
    if isinstance(ea, dict) and ea.get("evidence_report_digest"):
        from runspecimen.requirements import (
            annotate_evidence_authenticity,
            load_evidence_report,
        )

        try:
            report = load_evidence_report(workspace, campaign_id, run_id)
        except Exception as exc:  # noqa: BLE001
            raise CertificateError(
                f"certificate binds evidence_attestation but evidence report missing/invalid: {exc}"
            ) from exc
        if report.get("artifact_digest") != ea.get("evidence_report_digest"):
            raise CertificateError(
                "evidence report digest does not match certificate evidence_attestation"
            )
        report = annotate_evidence_authenticity(workspace, campaign_id, run_id, report)
        if report.get("authenticity") != "receipt_bound":
            raise CertificateError(
                "evidence report is not receipt-bound despite certificate attestation field"
            )
        evidence_binding = {
            "evidence_report_digest": report.get("artifact_digest"),
            "authenticity": report.get("authenticity"),
            "aggregate_outcome": report.get("aggregate_outcome"),
        }

    if require_live_provenance:
        if contract is None:
            raise CertificateError("live provenance verification requires a contract")
        if contract.campaign_id != campaign_id or contract.run_id != run_id:
            raise CertificateError("contract identity does not match campaign_id/run_id")
        if contract.contract_hash != cert["contract_hash"]:
            raise CertificateError(
                f"current contract hash mismatch: live={contract.contract_hash} "
                f"cert={cert['contract_hash']}"
            )
        if state.get("contract_hash") != contract.contract_hash:
            raise CertificateError("state contract_hash does not match live contract")
        live_source, _ = hash_source(
            workspace, list(contract.source.roots), list(contract.source.excludes)
        )
        if live_source != cert["source_hash"]:
            raise CertificateError(
                f"current source hash mismatch: live={live_source} cert={cert['source_hash']}"
            )
        if state.get("source_hash") != live_source:
            raise CertificateError("state source_hash does not match live source")
        live_runtime = runtime_provenance(contract, workspace)
        if live_runtime.get("runtime_id") != cert["runtime"].get("runtime_id"):
            raise CertificateError("current runtime provenance does not match certificate")
        if state.get("runtime", {}).get("runtime_id") != live_runtime.get("runtime_id"):
            raise CertificateError("state runtime provenance does not match live runtime")

    # Ordinary lifecycle gate: policy.required_verification must hold at verify.
    if contract is not None:
        from runspecimen.policy import enforce_required_verification

        enforce_required_verification(workspace=workspace, contract=contract)

    return {
        "ok": True,
        "certificate_id": cert["certificate_id"],
        "event_chain": msg,
        "event_head": cert["event_head"],
        "campaign_id": campaign_id,
        "run_id": run_id,
        "confirm_channel": confirm_channel,
        "confirm_channel_note": (
            "Remote human confirm is not equivalent to local TTY APPROVE."
            if confirm_channel == "remote_human_confirm"
            else None
        ),
        "evidence_binding": evidence_binding,
    }


def verify_certificate(
    state_dir: Path,
    *,
    workspace: Optional[Path] = None,
    contract: Optional[Contract] = None,
    require_live_provenance: bool = False,
    campaign_id: Optional[str] = None,
    run_id: Optional[str] = None,
) -> dict[str, Any]:
    """Wrapper around verify_run_receipt; infers workspace from state_dir when omitted."""
    state_dir = state_dir.resolve()
    if workspace is None:
        # state_dir = ws/.runspecimen/runs/{camp}/{run}
        if len(state_dir.parents) < 4 or state_dir.parents[2].name != ".runspecimen":
            raise CertificateError("cannot infer workspace from state_dir")
        workspace = state_dir.parents[3]

    state = load_state(state_dir)
    camp = campaign_id or state.get("campaign_id")
    rid = run_id or state.get("run_id")
    if not camp or not rid:
        cert = load_certificate(state_dir)
        if cert is None:
            raise CertificateError("certificate not found and state lacks identity")
        camp = camp or cert["campaign_id"]
        rid = rid or cert["run_id"]
    return verify_run_receipt(
        workspace=workspace,
        campaign_id=str(camp),
        run_id=str(rid),
        contract=contract,
        require_live_provenance=require_live_provenance,
    )
