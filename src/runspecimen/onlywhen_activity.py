"""OnlyWhen OW-M1-08 — Outcome Check wiring in the Activity model.

State machine UI model:

  proposed → awaiting_auth → authorized → executing → executed → verified

plus terminal failures (failed / outcome_unknown / rejected / expired /
revoked / conflicted). Authorize, execute, and verify stay distinct.
Green ``verified`` appears **only** after a live engine ``verify_run_receipt``
with ``require_trailing_promote=True`` (exact bound trailing
``promote_started`` then ``promote_completed`` after ``certificate_issued``),
plus an immediate pre-mint dirfd live re-check.

Public ``OutcomeCheckSuccess`` minting without a live verify is closed
(threat-model T10). Opening a proposal card never marks Activity verified.

No model calls. No network. Never types ``APPROVE`` or passes
``--human-invoked``. Does not weaken TTY approve, the read-only dashboard, or
protected-mode coverage refusals. Disk writers (if any) stay pinned under the
run state dir; this module does not mutate the live budget.

Amount-free refusals: when wrapping budget / schema / approve parse failures,
raise outside ``except`` with fixed messages — never ``str(exc)`` / ``from exc``
so Decimal money and proposal literals cannot re-echo via ``__cause__``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Optional, Tuple, Union

import hashlib
import json

from runspecimen.certificate import load_certificate, verify_run_receipt
from runspecimen.contract import MAX_CONTRACT_BYTES, Contract, parse_contract
from runspecimen.approve import load_approval
from runspecimen.errors import (
    CertificateError,
    ContractError,
    LeaseError,
    PathEscapeError,
    ProvenanceError,
    RunSpecimenError,
)
from runspecimen.events import EventLog
from runspecimen.hashutil import sha256_bytes
from runspecimen.lease import hold_workspace_lease
from runspecimen.onlywhen_approve import (
    DEFAULT_CAMPAIGN_ID,
    DEFAULT_CONTRACT_RELPATH,
    DEFAULT_LIVE_BUDGET_RELPATH,
    DEFAULT_RUN_ID,
    PROMOTE_COMPLETED_EVENT,
    PROMOTE_STARTED_EVENT,
    PROMOTE_TRAIL_ORDERING_REFUSED,
    BudgetApproveBinding,
    OnlyWhenApproveError,
    lookup_promote_events_for_binding,
)
import runspecimen.onlywhen_approve as _approve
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
    OutcomeCheckSuccess,
    ProposalCard,
    activity_state_is_verified,
    budget_documents_financially_equal,
    load_budget_document_nofollow,
    open_proposal_card,
    parse_budget_document,
    _issue_live_verify_grant,
    _mint_live_outcome_token,
    _seal_outcome_check_success,
)
from runspecimen.onlywhen_schemas import (
    CURRENT_CONTRACT_VERSION,
    Proposal,
    OnlyWhenSchemaError,
    parse_proposal,
)
from runspecimen.onlywhen_snapshots import (
    DEFAULT_PER_FILE_BYTE_LIMIT,
    OnlyWhenSnapshotError,
)
from runspecimen.paths import resolve_workspace, run_state_dir
from runspecimen.state import load_state

CURRENT_ACTIVITY_SCHEMA_VERSION = CURRENT_BUDGET_SCHEMA_VERSION
SUPPORTED_ACTIVITY_SCHEMA_VERSIONS = frozenset({CURRENT_ACTIVITY_SCHEMA_VERSION})

SCHEMA_KIND_ACTIVITY_TRANSITION = "onlywhen.activity_transition"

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
    "ILLEGAL_ACTIVITY_TRANSITION_REFUSED",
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


def _parse_proposal_arg(proposal: Union[Proposal, Mapping[str, Any]]) -> Proposal:
    if isinstance(proposal, Mapping):
        parse_failure: Optional[OnlyWhenActivityError] = None
        try:
            return parse_proposal(proposal)
        except OnlyWhenSchemaError:
            # Amount-free: schema errors may echo money literals.
            parse_failure = OnlyWhenActivityError("invalid proposal")
        if parse_failure is not None:
            raise parse_failure
    if isinstance(proposal, Proposal):
        return proposal
    raise OnlyWhenActivityError("proposal must be a Proposal or mapping")


def _require_proposal_matches_approval_bound_seal(
    workspace: Path,
    binding: BudgetApproveBinding,
    parsed: Proposal,
) -> Tuple[Mapping[str, Any], str]:
    """Bind caller proposal to the approval-bound seal (amount-free).

    Same gate as ``onlywhen_approve._assert_proposal_matches_approval_bound_seal``
    so changed money / operation / target cannot mint verified under the
    original authorization (Astra P1).
    """
    seal_failure: Optional[OnlyWhenActivityError] = None
    seal_doc: Optional[Mapping[str, Any]] = None
    seal_bytes_sha256 = ""
    try:
        _raw, seal_doc, seal_bytes_sha256 = (
            _approve._read_approval_bound_proposal_seal(workspace)
        )
        _approve._assert_proposal_matches_approval_bound_seal(
            parsed, binding, seal_doc=seal_doc
        )
    except OnlyWhenApproveError:
        # Amount-free: seal/proposal asserts may echo money via str(exc)/cause.
        seal_failure = OnlyWhenActivityError(
            "proposal does not match approval-bound seal; refuse Outcome Check"
        )
    if seal_failure is not None:
        raise seal_failure
    assert seal_doc is not None
    return seal_doc, seal_bytes_sha256


def _mint_live_outcome_check_success(
    *,
    live_verify_grant: object,
    proposal_id: str,
    verify_receipt_sha256: str,
    promote_completed_event_hash: str,
    contract_hash: str,
    campaign_id: str,
    run_id: str,
    contract_version: int = CURRENT_CONTRACT_VERSION,
) -> OutcomeCheckSuccess:
    """Private: mint only after consuming a live verify grant (Astra P2).

    Invented digests without a grant from ``verify_and_seal_budget_activity``
    cannot register a verified Activity.
    """
    return OutcomeCheckSuccess(
        proposal_id=proposal_id,
        verify_receipt_sha256=verify_receipt_sha256,
        promote_completed_event_hash=promote_completed_event_hash,
        contract_hash=contract_hash,
        campaign_id=campaign_id,
        run_id=run_id,
        contract_version=contract_version,
        _live_token=_mint_live_outcome_token(live_verify_grant),
    )


def _activity_view_from_live_outcome_check(
    result: OutcomeCheckSuccess,
    *,
    card_opened: bool = True,
) -> ActivityView:
    """Private: seal verified Activity from a grant-backed live mint only."""
    seal = _seal_outcome_check_success(result)
    return ActivityView(
        schema_version=CURRENT_ACTIVITY_SCHEMA_VERSION,
        proposal_id=result.proposal_id,
        state=ACTIVITY_STATE_VERIFIED,
        verified=True,
        card_opened=card_opened,
        needs_reconciliation=False,
        contract_version=result.contract_version,
        contract_hash=result.contract_hash,
        campaign_id=result.campaign_id,
        run_id=result.run_id,
        verify_receipt_sha256=result.verify_receipt_sha256,
        promote_completed_event_hash=result.promote_completed_event_hash,
        _outcome_seal=seal,
    )


# Fixed path-/amount-free illegal transition (never echo from/to state names).
ILLEGAL_ACTIVITY_TRANSITION_REFUSED = "illegal Activity transition"


def assert_activity_transition_allowed(from_state: str, to_state: str) -> None:
    """Refuse illegal Activity state jumps (fail closed)."""
    if from_state not in ACTIVITY_STATES:
        raise OnlyWhenActivityError("unknown Activity from_state")
    if to_state not in ACTIVITY_STATES:
        raise OnlyWhenActivityError("unknown Activity to_state")
    allowed = _ALLOWED_TRANSITIONS.get(from_state, frozenset())
    if to_state not in allowed:
        # Fixed message: never interpolate from_state/to_state into the refusal.
        raise OnlyWhenActivityError(ILLEGAL_ACTIVITY_TRANSITION_REFUSED)


def transition_record(
    previous: Optional[ActivityView],
    nxt: ActivityView,
) -> ActivityTransition:
    """Build a transition record; refuses illegal jumps when previous is set.

    Same proposal_id alone is not enough: when both views carry a contract
    hash or promote-completion identity, those must match so two TTL-derived
    contracts cannot combine into ``marks_activity_verified=True`` (Astra P3).
    """
    if not isinstance(nxt, ActivityView):
        raise OnlyWhenActivityError("next view must be an ActivityView")
    if previous is None:
        from_state = ACTIVITY_STATE_PROPOSED
    else:
        if not isinstance(previous, ActivityView):
            raise OnlyWhenActivityError("previous view must be an ActivityView")
        if previous.proposal_id != nxt.proposal_id:
            raise OnlyWhenActivityError("proposal_id mismatch across transition")
        if (
            previous.contract_hash is not None
            and nxt.contract_hash is not None
            and previous.contract_hash.lower() != nxt.contract_hash.lower()
        ):
            raise OnlyWhenActivityError(
                "contract_hash mismatch across transition"
            )
        if (
            previous.promote_completed_event_hash is not None
            and nxt.promote_completed_event_hash is not None
            and previous.promote_completed_event_hash.lower()
            != nxt.promote_completed_event_hash.lower()
        ):
            raise OnlyWhenActivityError(
                "promote_completed_event_hash mismatch across transition"
            )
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
    contract_hash: Optional[str] = None,
    campaign_id: Optional[str] = None,
    run_id: Optional[str] = None,
) -> ActivityView:
    if state == ACTIVITY_STATE_VERIFIED:
        raise OnlyWhenActivityError(
            "verified Activity can only be minted by verify_and_seal_budget_activity"
        )
    view_failure: Optional[OnlyWhenActivityError] = None
    try:
        view = ActivityView(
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
    except OnlyWhenBudgetError:
        # Amount-free: ActivityView / budget invariants may echo Decimal money.
        view_failure = OnlyWhenActivityError(
            "Activity view construction refused"
        )
        view = None  # type: ignore[assignment]
    if view_failure is not None:
        raise view_failure
    return view


def activity_proposed(
    proposal: Union[Proposal, Mapping[str, Any], ProposalCard],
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
    previous: Optional[ActivityView] = None,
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
    previous: Optional[ActivityView] = None,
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
    previous: Optional[ActivityView] = None,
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
    previous: Optional[ActivityView] = None,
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
    executed_failure: Optional[OnlyWhenActivityError] = None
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
    except OnlyWhenBudgetError:
        # Amount-free: never echo budget/Decimal money via str(exc)/cause.
        executed_failure = OnlyWhenActivityError(
            "executed Activity view construction refused"
        )
        view = None  # type: ignore[assignment]
    if executed_failure is not None:
        raise executed_failure
    if previous is not None:
        transition_record(previous, view)
    return view


def activity_failed(
    proposal_id: str,
    *,
    previous: Optional[ActivityView] = None,
    card_opened: bool = True,
    contract_version: int = CURRENT_CONTRACT_VERSION,
    contract_hash: Optional[str] = None,
    campaign_id: Optional[str] = None,
    run_id: Optional[str] = None,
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
    previous: Optional[ActivityView] = None,
    card_opened: bool = True,
    contract_version: int = CURRENT_CONTRACT_VERSION,
    contract_hash: Optional[str] = None,
    campaign_id: Optional[str] = None,
    run_id: Optional[str] = None,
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


def _load_pinned_contract_nofollow(
    workspace: Path,
    *,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> Contract:
    """Load the pinned OnlyWhen contract via dirfd ``O_NOFOLLOW`` + fstat.

    Outcome Check / derive must not follow a parent or leaf symlink to an
    attacker-controlled contract path (threat-model T4).
    """
    parts = PurePosixPath(DEFAULT_CONTRACT_RELPATH).parts
    if not parts or any(p in {"", ".", ".."} for p in parts):
        raise OnlyWhenActivityError("invalid pinned contract relpath")
    dir_parts = parts[:-1]
    leaf = parts[-1]
    limit = min(byte_limit, MAX_CONTRACT_BYTES)
    read_failure: Optional[OnlyWhenActivityError] = None
    try:
        payload = _approve._read_leaf_bytes_dirfd(
            workspace,
            dir_parts,
            leaf,
            byte_limit=limit,
            label="outcome-check-contract",
        )
    except OnlyWhenApproveError:
        # Amount/path-free: never echo nested approve/budget text via cause.
        read_failure = OnlyWhenActivityError(
            "pinned contract missing or unreadable; prepare binding first"
        )
        payload = b""
    if read_failure is not None:
        raise read_failure
    if len(payload) > MAX_CONTRACT_BYTES:
        raise OnlyWhenActivityError("pinned contract exceeds max size")
    json_failure: Optional[OnlyWhenActivityError] = None
    try:
        text = payload.decode("utf-8")
        data = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError):
        json_failure = OnlyWhenActivityError(
            "pinned contract JSON invalid; refuse Outcome Check"
        )
        data = None  # type: ignore[assignment]
    if json_failure is not None:
        raise json_failure
    if not isinstance(data, dict):
        raise OnlyWhenActivityError("pinned contract must be a JSON object")
    contract_path = workspace.joinpath(*parts)
    parse_failure: Optional[OnlyWhenActivityError] = None
    try:
        parsed_contract = parse_contract(
            data, path=contract_path, contract_hash=sha256_bytes(payload)
        )
    except ContractError:
        # Amount-free: contract errors may echo expected_effects money.
        parse_failure = OnlyWhenActivityError(
            "pinned contract refused; refuse Outcome Check"
        )
        parsed_contract = None  # type: ignore[assignment]
    if parse_failure is not None:
        raise parse_failure
    return parsed_contract


def _live_matches_promote_after(
    workspace: Path,
    *,
    completed_body: Mapping[str, Any],
    byte_limit: int,
) -> bool:
    """True when live budget matches promote after_digest and after fixture.

    Prefers the promote event's ``after_digest`` via dirfd nofollow read of
    live ``budget.json``, then financial equality vs the after fixture.
    """
    after_digest_raw = completed_body.get("after_digest", "")
    # Exact-type: non-str after_digest must not soft-match via str() coerce.
    if type(after_digest_raw) is not str:
        return False
    after_digest = after_digest_raw
    # Strip only to classify blank input; comparison stays exact.
    if not after_digest.strip() or len(after_digest) != 64:
        return False
    try:
        live_bytes = _approve._read_leaf_bytes_dirfd(
            workspace,
            (),
            DEFAULT_LIVE_BUDGET_RELPATH,
            byte_limit=byte_limit,
            label="derive-live",
        )
    except OnlyWhenApproveError:
        return False
    if hashlib.sha256(live_bytes).hexdigest() != after_digest:
        return False
    try:
        live_doc = parse_budget_document(json.loads(live_bytes.decode("utf-8")))
        after_doc = load_budget_document_nofollow(
            workspace, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
        )
    except (
        OnlyWhenBudgetError,
        json.JSONDecodeError,
        UnicodeDecodeError,
    ):
        return False
    return budget_documents_financially_equal(live_doc, after_doc)


def _promotion_evidence_present(
    workspace: Path,
    *,
    campaign_id: str,
    run_id: str,
) -> bool:
    """True when run state suggests promote/completion already happened."""
    state_dir = run_state_dir(workspace, campaign_id, run_id)
    try:
        if (state_dir / "certificate.json").is_file():
            return True
        state_doc = load_state(state_dir)
        if isinstance(state_doc, dict):
            phase = state_doc.get("phase")
            if isinstance(phase, str) and phase in {
                "completed",
                "postflighted",
                "cleanup_pending",
            }:
                return True
    except Exception:  # noqa: BLE001 — unreadable state still may be post-promote
        if (state_dir / "events.jsonl").is_file():
            return True
    return False


def _binding_live_input_digest(binding: BudgetApproveBinding) -> Optional[str]:
    """Exact-str live_input_sha256 lowercased, or None when type-forged."""
    raw = binding.live_input_sha256
    if type(raw) is not str:
        return None
    return raw.lower()


def _require_activity_unix_clock(value: Any, label: str = "now_unix") -> int:
    """Exact-int unix clock (bool refused), matching public lookup."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise OnlyWhenActivityError(f"{label} must be a JSON integer")
    if value < 0:
        raise OnlyWhenActivityError(f"{label} must be >= 0")
    return value


def _live_input_matches_binding(
    workspace: Path,
    binding: BudgetApproveBinding,
    *,
    byte_limit: int,
) -> bool:
    """True when live budget bytes still match the binding's authorized digest."""
    expected = _binding_live_input_digest(binding)
    if expected is None:
        return False
    try:
        live_bytes = _approve._read_leaf_bytes_dirfd(
            workspace,
            (),
            DEFAULT_LIVE_BUDGET_RELPATH,
            byte_limit=byte_limit,
            label="derive-live-input",
        )
    except OnlyWhenApproveError:
        return False
    return hashlib.sha256(live_bytes).hexdigest() == expected


def _engine_trailing_promote_ok(
    workspace: Path,
    contract: Contract,
) -> bool:
    """True when engine verify accepts the exact bound trailing promote trail."""
    try:
        result = verify_run_receipt(
            workspace=workspace,
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
            contract=contract,
            require_live_provenance=True,
            require_trailing_promote=True,
        )
    except (
        CertificateError,
        ProvenanceError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        TypeError,
        ValueError,
        AttributeError,
        KeyError,
        OSError,
        PermissionError,
        PathEscapeError,
    ):
        return False
    return isinstance(result, dict) and result.get("ok") is True


# PathEscapeError is *not* an OSError (RunSpecimenError); lock is_symlink EIO
# and control-plane symlink refusals must be caught here so public seal/derive
# map them to executed / outcome_unknown + reconciliation after a promote trail.
# ContractError: lookup/load_contract path-bearing refusals must not escape seal.
_EVIDENCE_READ_ERRORS = (
    OnlyWhenApproveError,
    ContractError,
    ValueError,
    TypeError,
    AttributeError,
    KeyError,
    OSError,
    PermissionError,
    PathEscapeError,
    json.JSONDecodeError,
    UnicodeDecodeError,
)


def _is_promote_trail_ordering_refusal(exc: BaseException) -> bool:
    """True when *exc* is the fixed trail-ordering refusal (no str(exc) sniff)."""
    if not isinstance(exc, OnlyWhenApproveError):
        return False
    args = getattr(exc, "args", ())
    return bool(args) and args[0] == PROMOTE_TRAIL_ORDERING_REFUSED


def _binding_matches_parsed_proposal(
    binding: BudgetApproveBinding, parsed: Proposal
) -> None:
    """Refuse forged binding id/revision types (exact int/str; #134 contract)."""
    if not _approve._exact_str_eq(binding.proposal_id, parsed.proposal_id):
        raise OnlyWhenActivityError("binding proposal_id mismatch")
    if not _approve._exact_int_eq(binding.proposal_revision, parsed.revision):
        raise OnlyWhenActivityError(
            "binding proposal_revision mismatch; revision bump requires fresh review"
        )


def derive_budget_activity_state(
    workspace: Union[Path, str],
    binding: BudgetApproveBinding,
    proposal: Union[Proposal, Mapping[str, Any]],
    *,
    now_unix: int,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> ActivityView:
    """Honest Activity state from binding + promote events + live budget.

    Does not call approve. Does not mint verified (that requires
    ``verify_and_seal_budget_activity``). Unknown promote paths set
    ``needs_reconciliation``. Clean ``executed`` requires both
    ``promote_started`` and ``promote_completed`` plus live matching the
    promote after-state (digest + financial) **and** engine trailing-promote
    honesty; otherwise ``outcome_unknown`` or ``executed`` with reconciliation.
    """
    if not isinstance(binding, BudgetApproveBinding):
        raise OnlyWhenActivityError("binding must be a BudgetApproveBinding")
    now_unix = _require_activity_unix_clock(now_unix)
    parsed = _parse_proposal_arg(proposal)
    _binding_matches_parsed_proposal(binding, parsed)

    ws = resolve_workspace(workspace)
    try:
        contract = _load_pinned_contract_nofollow(ws, byte_limit=byte_limit)
    except OnlyWhenActivityError:
        # After promotion, unreadable contract must not look like clean
        # awaiting_auth (Astra P2) — surface reconciliation instead.
        if _promotion_evidence_present(
            ws, campaign_id=DEFAULT_CAMPAIGN_ID, run_id=DEFAULT_RUN_ID
        ):
            return activity_outcome_unknown(
                binding.proposal_id,
                contract_version=binding.contract_version,
                contract_hash=(
                    binding.contract_hash.lower()
                    if type(binding.contract_hash) is str
                    else None
                ),
                campaign_id=DEFAULT_CAMPAIGN_ID,
                run_id=DEFAULT_RUN_ID,
            )
        return activity_awaiting_auth(binding)

    # Astra P2: Activity must bind to the exact approved contract (stale
    # prepare with a different TTL/hash must not show authorized).
    if not _approve._exact_str_eq(
        binding.contract_hash,
        contract.contract_hash,
        casefold=True,
    ):
        return activity_awaiting_auth(binding)

    state_dir = run_state_dir(ws, contract.campaign_id, contract.run_id)
    promotion_done = _promotion_evidence_present(
        ws, campaign_id=contract.campaign_id, run_id=contract.run_id
    )

    # Bind money/operation/target to the approval-bound seal (Astra P1).
    try:
        _require_proposal_matches_approval_bound_seal(ws, binding, parsed)
    except OnlyWhenActivityError:
        # Changed proposal under same id/revision — not authorized for this bind.
        # After promotion, malformed seal must reconcile (Astra P2).
        if promotion_done:
            return activity_outcome_unknown(
                binding.proposal_id,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=contract.campaign_id,
                run_id=contract.run_id,
            )
        return activity_awaiting_auth(binding)

    # Distinguish not-yet-approved from settled-but-corrupt/expired (Astra P2).
    approval_settled = False
    try:
        approval_doc = load_approval(state_dir)
        approval_settled = approval_doc is not None
    except _EVIDENCE_READ_ERRORS:
        # Unreadable approval.json after prepare — treat as corrupt evidence.
        approval_settled = (state_dir / "approval.json").exists()

    approval_ok = False
    try:
        _approve._require_valid_approval(
            ws,
            contract,
            now_unix=now_unix,
            expected_confirm_channel=binding.approval_method,
        )
        approval_ok = True
        approval_settled = True
    except _EVIDENCE_READ_ERRORS:
        approval_ok = False

    started = None
    completed = None
    trail_invalid = False
    trail_unavailable = False
    try:
        started, completed = _approve._promote_events_from_seal_and_log(
            ws, binding, contract
        )
    except _EVIDENCE_READ_ERRORS as exc:
        if _is_promote_trail_ordering_refusal(exc):
            trail_invalid = True
        elif not approval_settled:
            # Fresh prepare: no approval event yet — empty trail is normal,
            # not unavailable evidence (Astra P2).
            started, completed = None, None
        else:
            # Seal/log corrupt after approval/promote — reconcile (Astra P2).
            trail_unavailable = True
            started, completed = None, None

    try:
        # load_state already uses read_json_nofollow + control-plane symlink refuse.
        state_doc = load_state(state_dir)
        if not isinstance(state_doc, dict):
            raise TypeError("state.json must be a JSON object")
        phase = state_doc.get("phase")
    except Exception:  # noqa: BLE001 — fail closed to unknown when unreadable
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )

    if trail_invalid or trail_unavailable:
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )

    if started is not None and completed is not None:
        completed_body = completed.body if isinstance(completed.body, dict) else {}
        started_body = started.body if isinstance(started.body, dict) else {}
        # Exact-type: non-str live_input_sha256 must not AttributeError on .lower().
        expected_before = _binding_live_input_digest(binding)
        if expected_before is None:
            return activity_executed(
                binding,
                promote_completed_event_hash=str(completed.event_hash),
                card_opened=True,
                needs_reconciliation=True,
            )
        before_ok = _approve._exact_str_eq(
            started_body.get("before_digest"),
            expected_before,
            casefold=True,
        ) and _approve._exact_str_eq(
            completed_body.get("before_digest"),
            expected_before,
            casefold=True,
        )
        started_after_raw = started_body.get("after_digest")
        completed_after_raw = completed_body.get("after_digest")
        after_pair_ok = (
            type(started_after_raw) is str
            and type(completed_after_raw) is str
            and bool(started_after_raw)
            and bool(completed_after_raw)
            and started_after_raw.lower() == completed_after_raw.lower()
        )
        if not before_ok or not after_pair_ok:
            # Mismatched before/after digests across the pair — engine would
            # refuse at certificate bind equality (Astra P2).
            return activity_executed(
                binding,
                promote_completed_event_hash=str(completed.event_hash),
                card_opened=True,
                needs_reconciliation=True,
            )
        if _live_matches_promote_after(
            ws, completed_body=completed_body, byte_limit=byte_limit
        ):
            # Align with verification: out-of-order / contradictory trails
            # (promote before certificate_issued, extras after the pair) must
            # not look like clean executed (Astra P2).
            needs_recon = (not approval_ok) or (
                not _engine_trailing_promote_ok(ws, contract)
            )
            return activity_executed(
                binding,
                promote_completed_event_hash=str(completed.event_hash),
                card_opened=True,
                needs_reconciliation=needs_recon,
            )
        # Both promote events exist but live no longer matches after — same
        # honesty as verify_and_seal_budget_activity on live mismatch.
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            card_opened=True,
            needs_reconciliation=True,
        )

    if started is not None and completed is None:
        # Incomplete promote trail — always reconcile (never clean executed).
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )

    if completed is not None and started is None:
        # Orphan promote_completed without promote_started — not clean executed.
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )

    # Non-string phase values must not raise (Astra P3).
    if not isinstance(phase, str):
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )

    if phase in {"failed", "abandoned"}:
        return activity_failed(
            binding.proposal_id,
            card_opened=True,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )
    if phase == "cleanup_pending":
        # Engine still holds the lease (run.py cleanup_pending) — never clean
        # awaiting_auth (Astra P3).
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
        # Run finished but promote trail not visible — require reconciliation
        # (unavailable log after promote must not look like clean executing).
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )
    if phase in {"approved"} and approval_ok:
        # Never display authorized when execution would refuse (Astra P2):
        # expired proposal/binding or changed live target digest.
        if now_unix > binding.expires_at_unix or now_unix > parsed.expires_at_unix:
            return _base_view(
                proposal_id=binding.proposal_id,
                state=ACTIVITY_STATE_EXPIRED,
                card_opened=True,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=contract.campaign_id,
                run_id=contract.run_id,
            )
        if not _live_input_matches_binding(
            ws, binding, byte_limit=byte_limit
        ):
            return _base_view(
                proposal_id=binding.proposal_id,
                state=ACTIVITY_STATE_CONFLICTED,
                card_opened=True,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=contract.campaign_id,
                run_id=contract.run_id,
            )
        return activity_authorized(binding)

    return activity_awaiting_auth(binding)


def _recheck_live_after_under_lease(
    workspace: Path,
    *,
    completed_body: Mapping[str, Any],
    byte_limit: int,
) -> Tuple[bool, Optional[str]]:
    """Re-read live budget via dirfd + fstat under lease; check after binding.

    Returns ``(ok, reason)``. On failure the caller must not mint verified.
    Empty or missing ``after_digest`` fails closed (no soft-skip).
    """
    try:
        with hold_workspace_lease(workspace, holder="onlywhen-outcome-check"):
            live_bytes = _approve._read_leaf_bytes_dirfd(
                workspace,
                (),
                DEFAULT_LIVE_BUDGET_RELPATH,
                byte_limit=byte_limit,
                label="outcome-check-live",
            )
            live_digest = hashlib.sha256(live_bytes).hexdigest()
            raw_after = completed_body.get("after_digest", "")
            # Exact-type: non-str after_digest must not soft-match via str() coerce.
            if raw_after is None or raw_after == "":
                return (
                    False,
                    "promote after_digest missing or empty; refuse Outcome Check",
                )
            if type(raw_after) is not str:
                return (
                    False,
                    "promote after_digest type mismatch; refuse Outcome Check",
                )
            after_digest = raw_after
            # Strip only to classify blank/whitespace input; comparison stays exact
            # (whitespace-padded digests must not soft-match the live digest).
            if not after_digest.strip():
                return False, "promote after_digest missing or empty; refuse Outcome Check"
            if live_digest != after_digest:
                return False, "live digest does not match promote after_digest"
            try:
                live_doc = parse_budget_document(
                    json.loads(live_bytes.decode("utf-8"))
                )
                after_doc = load_budget_document_nofollow(
                    workspace, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
                )
            except (
                OnlyWhenBudgetError,
                json.JSONDecodeError,
                UnicodeDecodeError,
                OnlyWhenApproveError,
            ):
                # Amount-free: reason strings must not echo Decimal money.
                return False, "live re-check parse failed; refuse Outcome Check"
            if not budget_documents_financially_equal(live_doc, after_doc):
                return False, "live no longer financially equals after fixture"
            return True, None
    except (LeaseError, OnlyWhenApproveError, OnlyWhenSnapshotError):
        return False, "Outcome Check live re-check refused"


def _bound_promote_is_engine_trailing_trail(
    state_dir: Path,
    cert: Mapping[str, Any],
    *,
    started: Any,
    completed: Any,
) -> bool:
    """True iff bound promote pair is exactly the trailing trail after issuance.

    Engine ``verify_run_receipt`` validates only the trailing trail after
    ``certificate_issued``. Seal must not trust promote events looked up
    elsewhere in the log (e.g. appended before postflight/issuance).
    Requires a non-empty trail of exactly ``promote_started`` then
    ``promote_completed`` whose event hashes match ``started`` / ``completed``.
    """
    certificate_id = cert.get("certificate_id")
    if type(certificate_id) is not str or not certificate_id:
        return False
    started_hash_raw = getattr(started, "event_hash", None)
    completed_hash_raw = getattr(completed, "event_hash", None)
    if type(started_hash_raw) is not str or type(completed_hash_raw) is not str:
        return False
    started_hash = started_hash_raw.lower()
    completed_hash = completed_hash_raw.lower()
    if not started_hash or not completed_hash:
        return False

    log = EventLog.for_state_dir(state_dir)
    # I/O errors after a completed promote must not escape seal — caller maps
    # False → executed + needs_reconciliation (OW-M1-08). Event-log lock
    # validation wraps OSError from is_symlink/stat as PathEscapeError
    # (filelock.assert_lock_target_safe); catch both here.
    try:
        if not log.path.exists():
            return False
        ok, _msg = log.verify_chain()
        if not ok:
            return False
        records = log.read_all()
    except (OSError, PathEscapeError):
        return False
    issued_idx: Optional[int] = None
    for i, rec in enumerate(records):
        body = rec.body if isinstance(rec.body, dict) else {}
        if rec.type == "certificate_issued" and _approve._exact_str_eq(
            body.get("certificate_id"), certificate_id
        ):
            issued_idx = i
            break
    if issued_idx is None:
        return False
    trail = records[issued_idx + 1 :]
    if len(trail) != 2:
        return False
    trail_started, trail_completed = trail[0], trail[1]
    if trail_started.type != PROMOTE_STARTED_EVENT:
        return False
    if trail_completed.type != PROMOTE_COMPLETED_EVENT:
        return False
    if not _approve._exact_str_eq(
        getattr(trail_started, "event_hash", None), started_hash, casefold=True
    ):
        return False
    if not _approve._exact_str_eq(
        getattr(trail_completed, "event_hash", None), completed_hash, casefold=True
    ):
        return False
    return True


def verify_and_seal_budget_activity(
    workspace: Union[Path, str],
    binding: BudgetApproveBinding,
    proposal: Union[Proposal, Mapping[str, Any]],
    *,
    now_unix: int,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> ActivityView:
    """Live Outcome Check: sole public path to ``state=verified``.

    Requires:
    1. Valid authorization binding + non-expired chained approval
    2. Chained ``promote_started`` **and** ``promote_completed`` for this auth
    3. Live budget financially equals the expected after fixture
    4. Engine ``verify_run_receipt`` with ``require_trailing_promote=True``
       (exact bound trailing promote after ``certificate_issued``; promote
       events anywhere else refuse) plus live provenance
    5. Bound promote pair from lookup matches that engine trailing trail
       (refuse when lookup events are not the trailing pair)
    6. Immediate pre-mint dirfd re-check of live vs after (TOCTOU close;
       missing/empty ``after_digest`` fails closed)

    On verify failure after a completed promote, or when looked-up promote
    events are not the trailing trail, returns ``executed`` with
    ``needs_reconciliation=True`` (side effect remains visible). Incomplete
    promote trails (``promote_started`` alone, or orphan ``promote_completed``
    without ``promote_started``) return ``outcome_unknown`` with
    reconciliation required — same parity as ``derive_budget_activity_state``.
    Never types the confirm phrase. Never mutates the live budget. Never
    seals verified on an incomplete or orphan promote trail.
    """
    if not isinstance(binding, BudgetApproveBinding):
        raise OnlyWhenActivityError("binding must be a BudgetApproveBinding")
    now_unix = _require_activity_unix_clock(now_unix)
    parsed = _parse_proposal_arg(proposal)
    _binding_matches_parsed_proposal(binding, parsed)

    ws = resolve_workspace(workspace)
    contract_failure: Optional[OnlyWhenActivityError] = None
    try:
        contract = _load_pinned_contract_nofollow(ws, byte_limit=byte_limit)
    except OnlyWhenActivityError:
        # Amount-free: raise outside except (loader messages are fixed too).
        contract_failure = OnlyWhenActivityError(
            "pinned contract missing or unreadable; prepare binding first"
        )
        contract = None  # type: ignore[assignment]
    if contract_failure is not None:
        raise contract_failure
    if not _approve._exact_str_eq(
        binding.contract_hash,
        contract.contract_hash,
        casefold=True,
    ):
        raise OnlyWhenActivityError(
            "contract hash changed since binding; refuse Outcome Check"
        )

    # Astra P1: money/operation/target must match the approval-bound seal.
    _seal_doc, seal_bytes_sha256 = _require_proposal_matches_approval_bound_seal(
        ws, binding, parsed
    )

    lookup_failure: Optional[OnlyWhenActivityError] = None
    trail_invalid = False
    approval_gate_failed = False
    try:
        started, completed = lookup_promote_events_for_binding(
            ws, binding, now_unix=now_unix
        )
    except _EVIDENCE_READ_ERRORS as exc:
        if _is_promote_trail_ordering_refusal(exc):
            # Malformed trail — never seal verified (Astra P2).
            trail_invalid = True
            started = None  # type: ignore[assignment]
            completed = None  # type: ignore[assignment]
        else:
            # Approval TTL / corrupt approval/log must not hide a completed
            # promote side effect (acceptance A6 / Astra P2): fall back to the
            # TTL-free trail reader, then reconcile.
            approval_gate_failed = True
            try:
                started, completed = _approve._promote_events_from_seal_and_log(
                    ws, binding, contract
                )
            except _EVIDENCE_READ_ERRORS as trail_exc:
                if _is_promote_trail_ordering_refusal(trail_exc):
                    trail_invalid = True
                    started = None  # type: ignore[assignment]
                    completed = None  # type: ignore[assignment]
                else:
                    # Corrupt evidence with no recoverable trail.
                    started = None  # type: ignore[assignment]
                    completed = None  # type: ignore[assignment]
                    if _promotion_evidence_present(
                        ws,
                        campaign_id=contract.campaign_id,
                        run_id=contract.run_id,
                    ):
                        return activity_outcome_unknown(
                            binding.proposal_id,
                            contract_version=binding.contract_version,
                            contract_hash=binding.contract_hash.lower(),
                            campaign_id=contract.campaign_id,
                            run_id=contract.run_id,
                        )
                    # Amount/path-free: never echo nested approve text / cause.
                    lookup_failure = OnlyWhenActivityError(
                        "Outcome Check approval/promote lookup refused; "
                        "require local tty approval and promote trail"
                    )

    if lookup_failure is not None:
        raise lookup_failure

    if trail_invalid:
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )

    if started is None and completed is None:
        # No promote side effect to surface: keep the approval-gate refusal
        # (local-TTY channel pin / missing approval) rather than rewriting it
        # as a generic empty-trail message.
        if approval_gate_failed:
            raise OnlyWhenActivityError(
                "Outcome Check approval/promote lookup refused; "
                "require local tty approval and promote trail"
            )
        raise OnlyWhenActivityError(
            "Outcome Check requires promote_started/promote_completed for "
            "this authorization; nothing to verify yet"
        )

    # Expired/corrupt approval after a visible promote trail: never seal
    # verified — return executed / outcome_unknown with reconciliation (A6).
    if approval_gate_failed:
        if started is not None and completed is None:
            return activity_outcome_unknown(
                binding.proposal_id,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=contract.campaign_id,
                run_id=contract.run_id,
            )
        if completed is not None and started is None:
            return activity_outcome_unknown(
                binding.proposal_id,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=contract.campaign_id,
                run_id=contract.run_id,
            )
        if started is not None and completed is not None:
            return activity_executed(
                binding,
                promote_completed_event_hash=str(completed.event_hash),
                needs_reconciliation=True,
            )

    if started is not None and completed is None:
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )

    if completed is not None and started is None:
        # Orphan promote_completed without promote_started — never seal
        # verified (parity with derive_budget_activity_state).
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )

    if completed is None or started is None:
        # Defensive: both incomplete-trail branches handled above.
        raise OnlyWhenActivityError(
            "Outcome Check requires chained promote_started and "
            "promote_completed; incomplete promote trail cannot seal"
        )

    completed_body = completed.body if isinstance(completed.body, dict) else {}
    started_body = started.body if isinstance(started.body, dict) else {}

    # Promote trail must carry lease-verified seal bytes digest (mid-verify
    # seal swap refuse) and the authorized before digest (Astra P2).
    # Exact-type digests — never str()-coerce JSON numbers/bools.
    # Exact-type live_input: non-str must reconcile after completed promote,
    # never AttributeError on .lower().
    expected_before = _binding_live_input_digest(binding)
    if expected_before is None:
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )
    for label, body, mismatch_msg in (
        (
            "promote_started",
            started_body,
            "promote_started proposal_seal_sha256 does not match lease-verified "
            "proposal seal bytes digest; refuse Outcome Check",
        ),
        (
            "promote_completed",
            completed_body,
            "promote_completed proposal_seal_sha256 does not match lease-verified "
            "proposal seal bytes digest; refuse Outcome Check",
        ),
    ):
        recorded_raw = body.get("proposal_seal_sha256")
        if not _approve._exact_str_eq(
            recorded_raw, seal_bytes_sha256, casefold=True
        ):
            raise OnlyWhenActivityError(mismatch_msg)
        before_raw = body.get("before_digest")
        if not _approve._exact_str_eq(before_raw, expected_before, casefold=True):
            return activity_executed(
                binding,
                promote_completed_event_hash=str(completed.event_hash),
                needs_reconciliation=True,
            )

    # Astra P2: started/completed after_digest must match (engine bind equality).
    started_after_raw = started_body.get("after_digest")
    completed_after_raw = completed_body.get("after_digest")
    if (
        type(started_after_raw) is not str
        or type(completed_after_raw) is not str
        or not started_after_raw
        or not completed_after_raw
        or started_after_raw.lower() != completed_after_raw.lower()
    ):
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )

    # Live after-state must match the expected fixture (executed side effect).
    # Malformed/unreadable live after promote stays executed + reconciliation
    # (acceptance A6) — never raise past the visible side effect (Astra P2).
    try:
        live_doc = load_budget_document_nofollow(
            ws, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
        )
        after_doc = load_budget_document_nofollow(
            ws, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
        )
    except OnlyWhenBudgetError:
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )
    if not budget_documents_financially_equal(live_doc, after_doc):
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )

    state_dir = run_state_dir(ws, contract.campaign_id, contract.run_id)
    # Certificate presence uses engine load_certificate (path API) — accepted
    # T4 residual; authority remains event log + verify_run_receipt below.
    # Malformed / unreadable certificate must reconcile, not escape (Astra P2/P3).
    try:
        cert = load_certificate(state_dir)
    except (
        json.JSONDecodeError,
        UnicodeDecodeError,
        TypeError,
        ValueError,
        OSError,
        PermissionError,
        PathEscapeError,
    ):
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )
    if cert is None:
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )

    try:
        result = verify_run_receipt(
            workspace=ws,
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
            contract=contract,
            require_live_provenance=True,
            require_trailing_promote=True,
        )
    except (
        CertificateError,
        ProvenanceError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        TypeError,
        ValueError,
        AttributeError,
        KeyError,
        OSError,
        PermissionError,
        PathEscapeError,
    ):
        # AttributeError: malformed state.json (e.g. JSON array) makes
        # load_state(...).get fail inside verify_run_receipt (Astra P3).
        # ProvenanceError / PermissionError: unavailable recorded executable
        # or unreadable certificate I/O must reconcile (Astra P2).
        # PathEscapeError: lock is_symlink EIO / control-plane symlink refuse
        # is not an OSError — must reconcile after a completed promote (QA P2).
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
    # Exact-type + strict lowercase hex (not merely length 64) — non-hex /
    # non-str IDs must reconcile rather than escape into OnlyWhenBudgetError
    # during mint (Astra P3 / #134 exact-type).
    if (
        type(certificate_id) is not str
        or len(certificate_id) != 64
        or any(ch not in "0123456789abcdef" for ch in certificate_id.lower())
    ):
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )

    # Bound promote must be the engine-validated trailing trail (non-empty).
    # Lookup alone accepts promote events anywhere in the log; seal must not.
    if not _bound_promote_is_engine_trailing_trail(
        state_dir, cert, started=started, completed=completed
    ):
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )

    # TOCTOU close: re-read live under lease immediately before mint.
    ok_recheck, _reason = _recheck_live_after_under_lease(
        ws, completed_body=completed_body, byte_limit=byte_limit
    )
    if not ok_recheck:
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )

    # Grant is issued only after live verify + pre-mint re-check succeed.
    # OnlyWhenBudgetError during live mint must reconcile, not escape (Astra P3).
    try:
        live_success = _mint_live_outcome_check_success(
            live_verify_grant=_issue_live_verify_grant(),
            proposal_id=binding.proposal_id,
            verify_receipt_sha256=certificate_id.lower(),
            promote_completed_event_hash=str(completed.event_hash).lower(),
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
            contract_version=binding.contract_version,
        )
        sealed = _activity_view_from_live_outcome_check(live_success)
    except OnlyWhenBudgetError:
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )

    if not activity_state_is_verified(sealed):
        raise OnlyWhenActivityError(
            "live Outcome Check succeeded but Activity failed to seal verified"
        )
    return sealed
