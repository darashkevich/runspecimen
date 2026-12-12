"""OnlyWhen OW-M1-08 — Outcome Check wiring in the Activity model.

State machine UI model:

  proposed → awaiting_auth → authorized → executing → executed → verified

plus terminal failures (failed / outcome_unknown / rejected / expired /
revoked / conflicted). Authorize, execute, and verify stay distinct.
Green ``verified`` appears **only** after a live engine ``verify`` bound to
the authorized run and the M1-07 ``promote_started`` / ``promote_completed``
chained events.

Public ``OutcomeCheckSuccess`` minting without a live verify is closed
(threat-model T10). Opening a proposal card never marks Activity verified.

No model calls. No network. Never types ``APPROVE`` or passes
``--human-invoked``. Does not weaken TTY approve, the read-only dashboard, or
protected-mode coverage refusals. Disk writers (if any) stay pinned under the
run state dir; this module does not mutate the live budget.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from runspecimen.approve import latest_approval_event
from runspecimen.certificate import (
    _require_bound_approval_or_holder,
    _verify_live_outputs,
    load_certificate,
)
from runspecimen.certificate import _recompute_certificate_id
from runspecimen.contract import Contract, load_contract
from runspecimen.errors import CertificateError, RunSpecimenError
from runspecimen.events import EventLog
from runspecimen.hashutil import hash_source
from runspecimen.onlywhen_approve import (
    DEFAULT_CAMPAIGN_ID,
    DEFAULT_CONTRACT_RELPATH,
    DEFAULT_LIVE_BUDGET_RELPATH,
    DEFAULT_RUN_ID,
    PROMOTE_COMPLETED_EVENT,
    PROMOTE_STARTED_EVENT,
    BudgetApproveBinding,
    OnlyWhenApproveError,
    lookup_promote_events_for_binding,
)
from runspecimen.onlywhen_approve import PROMOTE_LEGACY_EVENT
from runspecimen.runtime import runtime_provenance
from runspecimen.schema import (
    assert_certificate_known_keys,
    assert_supported_receipt_schema,
)
from runspecimen.onlywhen_budget import (
    ACTIVITY_AUTHORIZE_STATES,
    ACTIVITY_EXECUTE_STATES,
    ACTIVITY_STATE_AUTHORIZED,
    ACTIVITY_STATE_AWAITING_AUTH,
    ACTIVITY_STATE_CARD_OPENED,
    ACTIVITY_STATE_CONFLICTED,
    ACTIVITY_STATE_EXECUTED,
    ACTIVITY_STATE_EXECUTING,
    ACTIVITY_STATE_EXPIRED,
    ACTIVITY_STATE_FAILED,
    ACTIVITY_STATE_OUTCOME_UNKNOWN,
    ACTIVITY_STATE_PROPOSED,
    ACTIVITY_STATE_REHEARSED,
    ACTIVITY_STATE_REJECTED,
    ACTIVITY_STATE_REVOKED,
    ACTIVITY_STATE_VERIFIED,
    ACTIVITY_STATES,
    ACTIVITY_TERMINAL_FAILURE_STATES,
    ACTIVITY_VERIFY_STATES,
    CURRENT_BUDGET_SCHEMA_VERSION,
    DEFAULT_BUDGET_AFTER_RELPATH,
    ActivityView,
    OnlyWhenBudgetError,
    ProposalCard,
    activity_state_is_verified,
    budget_documents_financially_equal,
    load_budget_document_nofollow,
    open_proposal_card,
    _activity_view_from_live_outcome_check,
    _mint_live_outcome_check_success,
)
from runspecimen.onlywhen_schemas import (
    CURRENT_CONTRACT_VERSION,
    Proposal,
    OnlyWhenSchemaError,
    parse_proposal,
)
from runspecimen.onlywhen_snapshots import DEFAULT_PER_FILE_BYTE_LIMIT
from runspecimen.paths import STATE_FILENAME, resolve_workspace, run_state_dir
from runspecimen.state import load_state

CURRENT_ACTIVITY_SCHEMA_VERSION = CURRENT_BUDGET_SCHEMA_VERSION
SUPPORTED_ACTIVITY_SCHEMA_VERSIONS = frozenset({CURRENT_ACTIVITY_SCHEMA_VERSION})

SCHEMA_KIND_ACTIVITY_TRANSITION = "onlywhen.activity_transition"

# Post-certificate trailing events allowed by OnlyWhen Outcome Check (M1-07
# promote chain). Engine ``verify_run_receipt`` still requires
# ``certificate_issued`` as the final event; OnlyWhen seals after promote.
_TRAILING_PROMOTE_EVENT_TYPES = frozenset(
    {
        PROMOTE_STARTED_EVENT,
        PROMOTE_COMPLETED_EVENT,
        PROMOTE_LEGACY_EVENT,
    }
)

# Legal forward transitions (fail closed on illegal jumps).
_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    ACTIVITY_STATE_PROPOSED: frozenset(
        {
            ACTIVITY_STATE_CARD_OPENED,
            ACTIVITY_STATE_REHEARSED,
            ACTIVITY_STATE_AWAITING_AUTH,
            ACTIVITY_STATE_EXPIRED,
            ACTIVITY_STATE_REJECTED,
        }
    ),
    ACTIVITY_STATE_CARD_OPENED: frozenset(
        {
            ACTIVITY_STATE_REHEARSED,
            ACTIVITY_STATE_AWAITING_AUTH,
            ACTIVITY_STATE_EXPIRED,
            ACTIVITY_STATE_REJECTED,
        }
    ),
    ACTIVITY_STATE_REHEARSED: frozenset(
        {
            ACTIVITY_STATE_AWAITING_AUTH,
            ACTIVITY_STATE_EXPIRED,
            ACTIVITY_STATE_REJECTED,
        }
    ),
    ACTIVITY_STATE_AWAITING_AUTH: frozenset(
        {
            ACTIVITY_STATE_AUTHORIZED,
            ACTIVITY_STATE_EXPIRED,
            ACTIVITY_STATE_REJECTED,
            ACTIVITY_STATE_REVOKED,
        }
    ),
    ACTIVITY_STATE_AUTHORIZED: frozenset(
        {
            ACTIVITY_STATE_EXECUTING,
            ACTIVITY_STATE_FAILED,
            ACTIVITY_STATE_REVOKED,
            ACTIVITY_STATE_EXPIRED,
            ACTIVITY_STATE_CONFLICTED,
        }
    ),
    ACTIVITY_STATE_EXECUTING: frozenset(
        {
            ACTIVITY_STATE_EXECUTED,
            ACTIVITY_STATE_FAILED,
            ACTIVITY_STATE_OUTCOME_UNKNOWN,
            ACTIVITY_STATE_CONFLICTED,
        }
    ),
    ACTIVITY_STATE_EXECUTED: frozenset(
        {
            ACTIVITY_STATE_VERIFIED,
            ACTIVITY_STATE_OUTCOME_UNKNOWN,
            ACTIVITY_STATE_FAILED,
            ACTIVITY_STATE_CONFLICTED,
        }
    ),
    ACTIVITY_STATE_VERIFIED: frozenset(),
    ACTIVITY_STATE_FAILED: frozenset(),
    ACTIVITY_STATE_OUTCOME_UNKNOWN: frozenset(),
    ACTIVITY_STATE_REJECTED: frozenset(),
    ACTIVITY_STATE_EXPIRED: frozenset(),
    ACTIVITY_STATE_REVOKED: frozenset(),
    ACTIVITY_STATE_CONFLICTED: frozenset(),
}


class OnlyWhenActivityError(RunSpecimenError):
    """Activity state machine / Outcome Check refused (fail closed)."""


@dataclass(frozen=True)
class ActivityTransition:
    """Record of one Activity state change (UI / tests; not authority)."""

    schema_version: int
    proposal_id: str
    from_state: str
    to_state: str
    verified: bool
    needs_reconciliation: bool
    contract_version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": SCHEMA_KIND_ACTIVITY_TRANSITION,
            "schema_version": self.schema_version,
            "proposal_id": self.proposal_id,
            "from_state": self.from_state,
            "to_state": self.to_state,
            "verified": self.verified,
            "needs_reconciliation": self.needs_reconciliation,
            "contract_version": self.contract_version,
            "marks_activity_verified": self.to_state == ACTIVITY_STATE_VERIFIED
            and self.verified,
        }


__all__ = [
    "ACTIVITY_AUTHORIZE_STATES",
    "ACTIVITY_EXECUTE_STATES",
    "ACTIVITY_STATE_AUTHORIZED",
    "ACTIVITY_STATE_AWAITING_AUTH",
    "ACTIVITY_STATE_CARD_OPENED",
    "ACTIVITY_STATE_CONFLICTED",
    "ACTIVITY_STATE_EXECUTED",
    "ACTIVITY_STATE_EXECUTING",
    "ACTIVITY_STATE_EXPIRED",
    "ACTIVITY_STATE_FAILED",
    "ACTIVITY_STATE_OUTCOME_UNKNOWN",
    "ACTIVITY_STATE_PROPOSED",
    "ACTIVITY_STATE_REHEARSED",
    "ACTIVITY_STATE_REJECTED",
    "ACTIVITY_STATE_REVOKED",
    "ACTIVITY_STATE_VERIFIED",
    "ACTIVITY_STATES",
    "ACTIVITY_TERMINAL_FAILURE_STATES",
    "ACTIVITY_VERIFY_STATES",
    "ActivityTransition",
    "ActivityView",
    "CURRENT_ACTIVITY_SCHEMA_VERSION",
    "OnlyWhenActivityError",
    "SCHEMA_KIND_ACTIVITY_TRANSITION",
    "SUPPORTED_ACTIVITY_SCHEMA_VERSIONS",
    "activity_authorized",
    "activity_awaiting_auth",
    "activity_executed",
    "activity_executing",
    "activity_failed",
    "activity_outcome_unknown",
    "activity_proposed",
    "activity_state_is_verified",
    "assert_activity_transition_allowed",
    "derive_budget_activity_state",
    "open_proposal_card",
    "transition_record",
    "verify_and_seal_budget_activity",
]


def _parse_proposal_arg(proposal: Proposal | Mapping[str, Any]) -> Proposal:
    if isinstance(proposal, Mapping):
        try:
            return parse_proposal(proposal)
        except OnlyWhenSchemaError as exc:
            raise OnlyWhenActivityError(f"invalid proposal: {exc}") from exc
    if isinstance(proposal, Proposal):
        return proposal
    raise OnlyWhenActivityError("proposal must be a Proposal or mapping")


def assert_activity_transition_allowed(from_state: str, to_state: str) -> None:
    """Refuse illegal Activity state jumps (fail closed)."""
    if from_state not in ACTIVITY_STATES:
        raise OnlyWhenActivityError(f"unknown from_state: {from_state!r}")
    if to_state not in ACTIVITY_STATES:
        raise OnlyWhenActivityError(f"unknown to_state: {to_state!r}")
    allowed = _ALLOWED_TRANSITIONS.get(from_state, frozenset())
    if to_state not in allowed:
        raise OnlyWhenActivityError(
            f"illegal Activity transition {from_state!r} → {to_state!r}"
        )


def transition_record(
    previous: ActivityView | None,
    nxt: ActivityView,
) -> ActivityTransition:
    """Build a transition record; refuses illegal jumps when previous is set."""
    if not isinstance(nxt, ActivityView):
        raise OnlyWhenActivityError("next view must be an ActivityView")
    if previous is None:
        from_state = ACTIVITY_STATE_PROPOSED
    else:
        if not isinstance(previous, ActivityView):
            raise OnlyWhenActivityError("previous view must be an ActivityView")
        if previous.proposal_id != nxt.proposal_id:
            raise OnlyWhenActivityError("proposal_id mismatch across transition")
        from_state = previous.state
        assert_activity_transition_allowed(from_state, nxt.state)
    return ActivityTransition(
        schema_version=CURRENT_ACTIVITY_SCHEMA_VERSION,
        proposal_id=nxt.proposal_id,
        from_state=from_state,
        to_state=nxt.state,
        verified=nxt.verified,
        needs_reconciliation=nxt.needs_reconciliation,
        contract_version=nxt.contract_version,
    )


def _base_view(
    *,
    proposal_id: str,
    state: str,
    card_opened: bool,
    contract_version: int = CURRENT_CONTRACT_VERSION,
    needs_reconciliation: bool = False,
    contract_hash: str | None = None,
    campaign_id: str | None = None,
    run_id: str | None = None,
) -> ActivityView:
    if state == ACTIVITY_STATE_VERIFIED:
        raise OnlyWhenActivityError(
            "verified Activity can only be minted by verify_and_seal_budget_activity"
        )
    try:
        return ActivityView(
            schema_version=CURRENT_ACTIVITY_SCHEMA_VERSION,
            proposal_id=proposal_id,
            state=state,
            verified=False,
            card_opened=card_opened,
            needs_reconciliation=needs_reconciliation,
            contract_version=contract_version,
            contract_hash=contract_hash,
            campaign_id=campaign_id,
            run_id=run_id,
        )
    except OnlyWhenBudgetError as exc:
        raise OnlyWhenActivityError(str(exc)) from exc


def activity_proposed(
    proposal: Proposal | Mapping[str, Any] | ProposalCard,
) -> ActivityView:
    """Initial proposed Activity (not verified)."""
    if isinstance(proposal, ProposalCard):
        return _base_view(
            proposal_id=proposal.proposal_id,
            state=ACTIVITY_STATE_PROPOSED,
            card_opened=False,
            contract_version=proposal.contract_version,
        )
    parsed = _parse_proposal_arg(proposal)
    return _base_view(
        proposal_id=parsed.proposal_id,
        state=ACTIVITY_STATE_PROPOSED,
        card_opened=False,
        contract_version=parsed.contract_version,
    )


def activity_awaiting_auth(
    binding: BudgetApproveBinding,
    *,
    previous: ActivityView | None = None,
    card_opened: bool = True,
) -> ActivityView:
    """Authorize phase: binding prepared; human TTY approve not yet settled."""
    if not isinstance(binding, BudgetApproveBinding):
        raise OnlyWhenActivityError("binding must be a BudgetApproveBinding")
    view = _base_view(
        proposal_id=binding.proposal_id,
        state=ACTIVITY_STATE_AWAITING_AUTH,
        card_opened=card_opened,
        contract_version=binding.contract_version,
        contract_hash=binding.contract_hash.lower(),
        campaign_id=DEFAULT_CAMPAIGN_ID,
        run_id=DEFAULT_RUN_ID,
    )
    if previous is not None:
        transition_record(previous, view)
    return view


def activity_authorized(
    binding: BudgetApproveBinding,
    *,
    previous: ActivityView | None = None,
    card_opened: bool = True,
) -> ActivityView:
    """Authorize phase settled (human APPROVE already happened elsewhere)."""
    if not isinstance(binding, BudgetApproveBinding):
        raise OnlyWhenActivityError("binding must be a BudgetApproveBinding")
    view = _base_view(
        proposal_id=binding.proposal_id,
        state=ACTIVITY_STATE_AUTHORIZED,
        card_opened=card_opened,
        contract_version=binding.contract_version,
        contract_hash=binding.contract_hash.lower(),
        campaign_id=DEFAULT_CAMPAIGN_ID,
        run_id=DEFAULT_RUN_ID,
    )
    if previous is not None:
        transition_record(previous, view)
    return view


def activity_executing(
    binding: BudgetApproveBinding,
    *,
    previous: ActivityView | None = None,
    card_opened: bool = True,
) -> ActivityView:
    """Execute phase in flight (preflight/run/promote not yet completed)."""
    if not isinstance(binding, BudgetApproveBinding):
        raise OnlyWhenActivityError("binding must be a BudgetApproveBinding")
    view = _base_view(
        proposal_id=binding.proposal_id,
        state=ACTIVITY_STATE_EXECUTING,
        card_opened=card_opened,
        contract_version=binding.contract_version,
        contract_hash=binding.contract_hash.lower(),
        campaign_id=DEFAULT_CAMPAIGN_ID,
        run_id=DEFAULT_RUN_ID,
    )
    if previous is not None:
        transition_record(previous, view)
    return view


def activity_executed(
    binding: BudgetApproveBinding,
    *,
    promote_completed_event_hash: str,
    previous: ActivityView | None = None,
    card_opened: bool = True,
    needs_reconciliation: bool = False,
) -> ActivityView:
    """Execute phase complete (promote_completed observed). Not verified."""
    if not isinstance(binding, BudgetApproveBinding):
        raise OnlyWhenActivityError("binding must be a BudgetApproveBinding")
    if (
        not isinstance(promote_completed_event_hash, str)
        or len(promote_completed_event_hash) != 64
    ):
        raise OnlyWhenActivityError(
            "promote_completed_event_hash must be a 64-char hex digest"
        )
    view = _base_view(
        proposal_id=binding.proposal_id,
        state=ACTIVITY_STATE_EXECUTED,
        card_opened=card_opened,
        contract_version=binding.contract_version,
        needs_reconciliation=needs_reconciliation,
        contract_hash=binding.contract_hash.lower(),
        campaign_id=DEFAULT_CAMPAIGN_ID,
        run_id=DEFAULT_RUN_ID,
    )
    # Attach promote hash via replace-safe construction fields.
    try:
        view = ActivityView(
            schema_version=view.schema_version,
            proposal_id=view.proposal_id,
            state=ACTIVITY_STATE_EXECUTED,
            verified=False,
            card_opened=card_opened,
            needs_reconciliation=needs_reconciliation,
            contract_version=view.contract_version,
            contract_hash=view.contract_hash,
            campaign_id=view.campaign_id,
            run_id=view.run_id,
            promote_completed_event_hash=promote_completed_event_hash.lower(),
        )
    except OnlyWhenBudgetError as exc:
        raise OnlyWhenActivityError(str(exc)) from exc
    if previous is not None:
        transition_record(previous, view)
    return view


def activity_failed(
    proposal_id: str,
    *,
    previous: ActivityView | None = None,
    card_opened: bool = True,
    contract_version: int = CURRENT_CONTRACT_VERSION,
    contract_hash: str | None = None,
    campaign_id: str | None = None,
    run_id: str | None = None,
) -> ActivityView:
    """Terminal failure (executed side effect may or may not exist)."""
    view = _base_view(
        proposal_id=proposal_id,
        state=ACTIVITY_STATE_FAILED,
        card_opened=card_opened,
        contract_version=contract_version,
        needs_reconciliation=False,
        contract_hash=contract_hash,
        campaign_id=campaign_id,
        run_id=run_id,
    )
    if previous is not None:
        transition_record(previous, view)
    return view


def activity_outcome_unknown(
    proposal_id: str,
    *,
    previous: ActivityView | None = None,
    card_opened: bool = True,
    contract_version: int = CURRENT_CONTRACT_VERSION,
    contract_hash: str | None = None,
    campaign_id: str | None = None,
    run_id: str | None = None,
) -> ActivityView:
    """Unknown outcome — always requires reconciliation (acceptance A6)."""
    view = _base_view(
        proposal_id=proposal_id,
        state=ACTIVITY_STATE_OUTCOME_UNKNOWN,
        card_opened=card_opened,
        contract_version=contract_version,
        needs_reconciliation=True,
        contract_hash=contract_hash,
        campaign_id=campaign_id,
        run_id=run_id,
    )
    if previous is not None:
        transition_record(previous, view)
    return view


def derive_budget_activity_state(
    workspace: Path | str,
    binding: BudgetApproveBinding,
    proposal: Proposal | Mapping[str, Any],
    *,
    now_unix: int,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> ActivityView:
    """Honest Activity state from binding + promote events + live budget.

    Does not call approve. Does not mint verified (that requires
    ``verify_and_seal_budget_activity``). Unknown promote paths set
    ``needs_reconciliation``.
    """
    if not isinstance(binding, BudgetApproveBinding):
        raise OnlyWhenActivityError("binding must be a BudgetApproveBinding")
    parsed = _parse_proposal_arg(proposal)
    if binding.proposal_id != parsed.proposal_id:
        raise OnlyWhenActivityError("binding proposal_id mismatch")
    if binding.proposal_revision != parsed.revision:
        raise OnlyWhenActivityError(
            "binding proposal_revision mismatch; revision bump requires fresh review"
        )

    ws = resolve_workspace(workspace)
    contract_path = ws / DEFAULT_CONTRACT_RELPATH
    if not contract_path.is_file():
        return activity_awaiting_auth(binding)

    try:
        started, completed = lookup_promote_events_for_binding(
            ws, binding, now_unix=now_unix
        )
    except OnlyWhenApproveError:
        # Approval not settled / planted — still awaiting auth.
        return activity_awaiting_auth(binding)

    contract = load_contract(contract_path)
    state_dir = run_state_dir(ws, contract.campaign_id, contract.run_id)
    try:
        phase = load_state(state_dir).get("phase")
    except Exception:  # noqa: BLE001 — fail closed to unknown when unreadable
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )

    if completed is not None:
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            card_opened=True,
            needs_reconciliation=False,
        )

    if started is not None and completed is None:
        # promote_started without completed — reconcile unless live already
        # matches after (recovery path may still be pending).
        try:
            live_doc = load_budget_document_nofollow(
                ws, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
            )
            after_doc = load_budget_document_nofollow(
                ws, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
            )
            if budget_documents_financially_equal(live_doc, after_doc):
                # Live matches after but completed event missing → unknown.
                return activity_outcome_unknown(
                    binding.proposal_id,
                    contract_version=binding.contract_version,
                    contract_hash=binding.contract_hash.lower(),
                    campaign_id=contract.campaign_id,
                    run_id=contract.run_id,
                )
        except OnlyWhenBudgetError:
            pass
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )

    if phase in {"running", "preflighted"}:
        return activity_executing(binding)
    if phase in {"completed", "postflighted"}:
        # Run finished but promote not started — still executing toward live.
        return activity_executing(binding)
    if phase in {"approved"}:
        return activity_authorized(binding)

    return activity_awaiting_auth(binding)


def _verify_issuance_ordering_with_promote_trail(
    log: EventLog,
    cert: dict[str, Any],
) -> None:
    """Like engine issuance ordering, but allow trailing promote_* events.

    M1-07 appends ``promote_started`` / ``promote_completed`` after
    ``certificate_issued``. Engine ``verify_run_receipt`` still requires the
    final event to be ``certificate_issued``; OnlyWhen Outcome Check allows
    only the promote trail after the matching issued event.
    """
    records = log.read_all()
    if not records:
        raise CertificateError("event log empty; missing certificate issuance events")

    assertions_idx = None
    for i, rec in enumerate(records):
        if (
            rec.type == "postflight_assertions_ok"
            and rec.event_hash == cert["event_head"]
        ):
            assertions_idx = i
            break
    if assertions_idx is None:
        raise CertificateError(
            "certificate event_head does not match a postflight_assertions_ok event"
        )
    if assertions_idx + 1 >= len(records):
        raise CertificateError(
            "missing certificate_issued event after postflight_assertions_ok"
        )

    issued = records[assertions_idx + 1]
    if issued.type != "certificate_issued":
        raise CertificateError(
            f"expected certificate_issued immediately after assertions_ok, "
            f"got {issued.type!r}"
        )
    if issued.body.get("certificate_id") != cert["certificate_id"]:
        raise CertificateError("certificate_issued event certificate_id mismatch")
    if issued.body.get("event_head") != cert["event_head"]:
        raise CertificateError("certificate_issued event event_head mismatch")

    # Everything after certificate_issued must be the promote trail only.
    for rec in records[assertions_idx + 2 :]:
        if rec.type not in _TRAILING_PROMOTE_EVENT_TYPES:
            raise CertificateError(
                f"unexpected event after certificate_issued: {rec.type!r} "
                "(OnlyWhen Outcome Check allows only promote trail)"
            )


def _verify_budget_outcome_receipt(
    *,
    workspace: Path,
    contract: Contract,
    binding: BudgetApproveBinding,
) -> dict[str, Any]:
    """Live Outcome Check over cert + promote trail (require live provenance)."""
    campaign_id = contract.campaign_id
    run_id = contract.run_id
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
        raise CertificateError(
            "certificate campaign_id/run_id does not match requested identity"
        )

    state = load_state(state_dir)
    if state.get("phase") != "postflighted":
        raise CertificateError(
            f"state phase must be postflighted, got {state.get('phase')!r}"
        )

    for field in (
        "campaign_id",
        "run_id",
        "contract_hash",
        "source_hash",
        "certificate_id",
    ):
        if state.get(field) != cert[field]:
            raise CertificateError(f"state {field} does not match certificate")

    log = EventLog.for_state_dir(state_dir)
    ok, msg = log.verify_chain()
    if not ok:
        raise CertificateError(f"event log chain invalid: {msg}")

    _verify_issuance_ordering_with_promote_trail(log, cert)
    _verify_live_outputs(workspace, cert)

    confirm_channel = _require_bound_approval_or_holder(
        state_dir=state_dir,
        cert=cert,
        state=state,
        log=log,
    )

    # Live provenance (same gate as CLI verify).
    if contract.campaign_id != campaign_id or contract.run_id != run_id:
        raise CertificateError("contract identity does not match campaign_id/run_id")
    if contract.contract_hash != cert["contract_hash"]:
        raise CertificateError(
            f"current contract hash mismatch: live={contract.contract_hash} "
            f"cert={cert['contract_hash']}"
        )
    if binding.contract_hash.lower() != str(cert["contract_hash"]).lower():
        raise CertificateError(
            "binding contract_hash does not match certificate contract_hash"
        )
    live_source, _ = hash_source(
        workspace, list(contract.source.roots), list(contract.source.excludes)
    )
    if live_source != cert["source_hash"]:
        raise CertificateError(
            f"current source hash mismatch: live={live_source} "
            f"cert={cert['source_hash']}"
        )
    live_runtime = runtime_provenance(contract, workspace)
    if live_runtime.get("runtime_id") != cert["runtime"].get("runtime_id"):
        raise CertificateError(
            "current runtime provenance does not match certificate"
        )

    # Promote trail must include completed for this authorization.
    approval_rec = latest_approval_event(state_dir)
    if approval_rec is None:
        raise CertificateError("missing chained approval event for Outcome Check")

    from runspecimen.onlywhen_approve import _find_promote_events_for_auth

    started, completed = _find_promote_events_for_auth(
        state_dir,
        binding=binding,
        contract=contract,
        approval_event_hash=str(approval_rec.event_hash),
    )
    if started is None or completed is None:
        raise CertificateError(
            "Outcome Check requires chained promote_started and "
            "promote_completed after certificate_issued"
        )

    # Promote events must appear after certificate_issued in the log.
    cert_issued_seen = False
    promote_after_cert = False
    for rec in log.read_all():
        if (
            rec.type == "certificate_issued"
            and rec.body.get("certificate_id") == cert["certificate_id"]
        ):
            cert_issued_seen = True
            continue
        if (
            cert_issued_seen
            and rec.event_hash == completed.event_hash
            and rec.type
            in {PROMOTE_COMPLETED_EVENT, PROMOTE_LEGACY_EVENT}
        ):
            promote_after_cert = True
            break
    if not promote_after_cert:
        raise CertificateError(
            "promote_completed must follow certificate_issued in the event log"
        )

    return {
        "ok": True,
        "certificate_id": cert["certificate_id"],
        "event_chain": msg,
        "event_head": cert["event_head"],
        "campaign_id": campaign_id,
        "run_id": run_id,
        "confirm_channel": confirm_channel,
        "promote_completed_event_hash": str(completed.event_hash),
        "promote_started_event_hash": str(started.event_hash),
        "outcome_check": "onlywhen_budget_live_verify",
    }


def verify_and_seal_budget_activity(
    workspace: Path | str,
    binding: BudgetApproveBinding,
    proposal: Proposal | Mapping[str, Any],
    *,
    now_unix: int,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> ActivityView:
    """Live Outcome Check: sole public path to ``state=verified``.

    Requires:
    1. Valid authorization binding + non-expired chained approval
    2. Chained ``promote_started`` **and** ``promote_completed`` for this auth
    3. Live budget financially equals the expected after fixture
    4. Live Outcome Check over certificate + promote trail (live provenance)

    On verify failure after a completed promote, returns ``executed`` with
    ``needs_reconciliation=True`` (side effect remains visible). Unknown
    promote paths return ``outcome_unknown`` with reconciliation required.
    Never types ``APPROVE``. Never mutates the live budget.
    """
    if not isinstance(binding, BudgetApproveBinding):
        raise OnlyWhenActivityError("binding must be a BudgetApproveBinding")
    parsed = _parse_proposal_arg(proposal)
    if binding.proposal_id != parsed.proposal_id:
        raise OnlyWhenActivityError("binding proposal_id mismatch")
    if binding.proposal_revision != parsed.revision:
        raise OnlyWhenActivityError(
            "binding proposal_revision mismatch; revision bump requires fresh review"
        )

    ws = resolve_workspace(workspace)
    contract_path = ws / DEFAULT_CONTRACT_RELPATH
    if not contract_path.is_file():
        raise OnlyWhenActivityError("pinned contract missing; prepare binding first")
    contract = load_contract(contract_path)
    if contract.contract_hash != binding.contract_hash:
        raise OnlyWhenActivityError(
            "contract hash changed since binding; refuse Outcome Check"
        )

    try:
        started, completed = lookup_promote_events_for_binding(
            ws, binding, now_unix=now_unix
        )
    except OnlyWhenApproveError as exc:
        raise OnlyWhenActivityError(str(exc)) from exc

    if started is None and completed is None:
        raise OnlyWhenActivityError(
            "Outcome Check requires promote_started/promote_completed for "
            "this authorization; nothing to verify yet"
        )

    if started is not None and completed is None:
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )

    if completed is None:
        raise OnlyWhenActivityError(
            "Outcome Check requires chained promote_completed "
            "(promote_started alone is not enough)"
        )

    # Live after-state must match the expected fixture (executed side effect).
    try:
        live_doc = load_budget_document_nofollow(
            ws, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
        )
        after_doc = load_budget_document_nofollow(
            ws, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
        )
    except OnlyWhenBudgetError as exc:
        raise OnlyWhenActivityError(str(exc)) from exc
    if not budget_documents_financially_equal(live_doc, after_doc):
        # Promote claimed complete but live does not match — reconcile.
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )

    state_dir = run_state_dir(ws, contract.campaign_id, contract.run_id)
    cert = load_certificate(state_dir)
    if cert is None:
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )

    try:
        result = _verify_budget_outcome_receipt(
            workspace=ws,
            contract=contract,
            binding=binding,
        )
    except CertificateError:
        # Verify failure leaves executed side effect needing reconciliation.
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )

    if not isinstance(result, dict) or result.get("ok") is not True:
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )

    certificate_id = result.get("certificate_id")
    promote_hash = result.get("promote_completed_event_hash")
    if not isinstance(certificate_id, str) or len(certificate_id) != 64:
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )
    if not isinstance(promote_hash, str) or len(promote_hash) != 64:
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )
    if promote_hash.lower() != str(completed.event_hash).lower():
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )

    # Bind verify receipt to certificate_id + promote_completed event hash.
    live_success = _mint_live_outcome_check_success(
        proposal_id=binding.proposal_id,
        verify_receipt_sha256=certificate_id.lower(),
        promote_completed_event_hash=promote_hash.lower(),
        contract_hash=binding.contract_hash.lower(),
        campaign_id=contract.campaign_id,
        run_id=contract.run_id,
        contract_version=binding.contract_version,
    )
    try:
        sealed = _activity_view_from_live_outcome_check(live_success)
    except OnlyWhenBudgetError as exc:
        raise OnlyWhenActivityError(str(exc)) from exc

    if not activity_state_is_verified(sealed):
        raise OnlyWhenActivityError(
            "live Outcome Check succeeded but Activity failed to seal verified"
        )
    return sealed
