"""OnlyWhen OW-M1-08 — Outcome Check wiring in the Activity model.

State machine UI model:

  proposed → awaiting_auth → authorized → executing → executed → verified

plus terminal failures (failed / rejected / expired / revoked /
conflicted). ``outcome_unknown`` is recoverable (not terminal). Authorize,
execute, and verify stay distinct.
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

from dataclasses import dataclass, field, replace as dataclass_replace
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Optional, Tuple, Union

import hashlib
import json
import os

from runspecimen.certificate import (
    certified_promoted_output_digest,
    load_certificate,
    verify_run_receipt,
)
from runspecimen.contract import (
    MAX_CONTRACT_BYTES,
    Contract,
    check_contract_paths,
    parse_contract,
)
from runspecimen.approve import latest_approval_event, load_approval
from runspecimen.errors import (
    ContractError,
    LeaseError,
    PathEscapeError,
    RunSpecimenError,
)
from runspecimen.events import EventLog
from runspecimen.hashutil import hash_source, sha256_bytes
from runspecimen.lease import hold_workspace_lease
from runspecimen.onlywhen_approve import (
    DEFAULT_APPLIED_OUTPUT_RELPATH,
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
import runspecimen.onlywhen_budget as _budget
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
    _require_str,
    _seal_outcome_check_success,
)
from runspecimen.onlywhen_schemas import (
    CURRENT_CONTRACT_VERSION,
    Proposal,
    OnlyWhenSchemaError,
    authorization_reference_valid,
    parse_proposal,
)
from runspecimen.onlywhen_snapshots import (
    DEFAULT_PER_FILE_BYTE_LIMIT,
    OnlyWhenSnapshotError,
)
from runspecimen.paths import STATE_FILENAME, resolve_workspace, run_state_dir
from runspecimen.postflight import evaluate_postflight
from runspecimen.preflight import check_launch_conditions, check_runtime_unchanged
from runspecimen.state import load_state

CURRENT_ACTIVITY_SCHEMA_VERSION = CURRENT_BUDGET_SCHEMA_VERSION
SUPPORTED_ACTIVITY_SCHEMA_VERSIONS = frozenset({CURRENT_ACTIVITY_SCHEMA_VERSION})

SCHEMA_KIND_ACTIVITY_TRANSITION = "onlywhen.activity_transition"

# Legal transitions (fail closed on illegal jumps).
#
# ``derive_budget_activity_state`` re-reads disk evidence on every call, so a
# history must be able to record each change that evidence can legitimately
# make (Astra run22 P2-5 / P2-9 / P3-1 / P3-2):
#   * evidence becomes unreadable            -> outcome_unknown / conflicted
#   * unreadable evidence is readable again  -> the state it now proves
#   * a human refreshes the approval         -> authorized
#   * a side effect becomes visible late     -> executed / outcome_unknown
#   * postflight rejects or a human abandons -> failed
# Two rules stay closed: only ``executed`` reaches ``verified``, and nothing
# returns to ``awaiting_auth``, because a reader that lost evidence cannot
# prove that no authorization settled.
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
            # Approved over evidence that execution would already refuse, or
            # run state unreadable before approval is visible.
            ACTIVITY_STATE_CONFLICTED,
            ACTIVITY_STATE_OUTCOME_UNKNOWN,
        }
    ),
    ACTIVITY_STATE_AUTHORIZED: frozenset(
        {
            ACTIVITY_STATE_EXECUTING,
            ACTIVITY_STATE_FAILED,
            ACTIVITY_STATE_REVOKED,
            ACTIVITY_STATE_EXPIRED,
            ACTIVITY_STATE_CONFLICTED,
            # Malformed state.json after approval (run22 P2-9).
            ACTIVITY_STATE_OUTCOME_UNKNOWN,
        }
    ),
    ACTIVITY_STATE_EXECUTING: frozenset(
        {
            ACTIVITY_STATE_EXECUTED,
            ACTIVITY_STATE_FAILED,
            ACTIVITY_STATE_OUTCOME_UNKNOWN,
            ACTIVITY_STATE_CONFLICTED,
            # Expiry during preflight/run/postflight is a legal terminal
            # classification for Activity history (Astra run20 P2).
            ACTIVITY_STATE_EXPIRED,
            # TTY approve may refresh the TTL while ``preflighted``, which
            # returns the run to ``approved`` (run22 P3-2).
            ACTIVITY_STATE_AUTHORIZED,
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
    # outcome_unknown stays a failure-class state, but promotion recovery
    # (incomplete trail later completed) must be representable in history
    # (Astra P3).
    ACTIVITY_STATE_OUTCOME_UNKNOWN: frozenset(
        {
            ACTIVITY_STATE_EXECUTED,
            ACTIVITY_STATE_FAILED,
            ACTIVITY_STATE_CONFLICTED,
            # An early Outcome Check reports outcome_unknown before promotion;
            # the run is still executing or may expire (run22 P3-1).
            ACTIVITY_STATE_EXECUTING,
            ACTIVITY_STATE_EXPIRED,
            # Repaired state.json after approval (run22 P2-9).
            ACTIVITY_STATE_AUTHORIZED,
        }
    ),
    ACTIVITY_STATE_REJECTED: frozenset(),
    # expired / conflicted describe current evidence, not the end of the
    # history: a human may refresh the approval or restore a file, and a
    # promoted side effect must stay recordable however late it is noticed
    # (run22 P2-5 / P3-2). An expired run executes again only via authorized.
    ACTIVITY_STATE_EXPIRED: frozenset(
        {
            ACTIVITY_STATE_AUTHORIZED,
            ACTIVITY_STATE_FAILED,
            ACTIVITY_STATE_CONFLICTED,
            ACTIVITY_STATE_OUTCOME_UNKNOWN,
        }
    ),
    ACTIVITY_STATE_REVOKED: frozenset(),
    ACTIVITY_STATE_CONFLICTED: frozenset(
        {
            ACTIVITY_STATE_AUTHORIZED,
            ACTIVITY_STATE_EXECUTING,
            ACTIVITY_STATE_FAILED,
            ACTIVITY_STATE_EXPIRED,
            ACTIVITY_STATE_EXECUTED,
            ACTIVITY_STATE_OUTCOME_UNKNOWN,
        }
    ),
}


class OnlyWhenActivityError(RunSpecimenError):
    """Activity state machine / Outcome Check refused (fail closed)."""


def _install_activity_transition_seal_auth() -> Tuple[
    Any,
    Any,
]:
    """Mint/verify unforgeable verified-transition seals (Astra residual P3).

    Auth metadata lives in a per-process closure registry keyed by seal
    identity. A plain ``True`` boolean, ``dataclasses.replace(...,
    _sealed_verified=True)``, or an invented seal instance cannot make
    ``marks_activity_verified=True`` — only ``transition_record`` after a
    live Outcome Check seal re-validation can mint a matching token
    (mirrors ``ActivityView`` / ``_outcome_seal`` gating).

    The mint callable requires a live verified ``ActivityView`` so ordinary
    module-attribute calls cannot mint a verified mark from caller-supplied
    metadata alone (Astra run20 P3).
    """
    import weakref

    # proposal_id, from_state, to_state, contract_version, schema_version
    SealMeta = Tuple[str, str, str, int, int]
    seal_registry: "weakref.WeakKeyDictionary[object, SealMeta]" = (
        weakref.WeakKeyDictionary()
    )

    class _VerifiedTransitionSeal:
        __slots__ = ("__weakref__",)

    def mint_verified_transition_seal(
        *,
        live_view: ActivityView,
        from_state: str,
    ) -> object:
        if not isinstance(live_view, ActivityView):
            raise OnlyWhenActivityError(
                "verified transition seal requires a live ActivityView"
            )
        if not activity_state_is_verified(live_view):
            raise OnlyWhenActivityError(
                "verified transition seal requires a sealed live Outcome Check"
            )
        if live_view.state != ACTIVITY_STATE_VERIFIED:
            raise OnlyWhenActivityError(
                "verified transition seal requires state=verified"
            )
        seal = _VerifiedTransitionSeal()
        seal_registry[seal] = (
            live_view.proposal_id,
            from_state,
            live_view.state,
            live_view.contract_version,
            live_view.schema_version,
        )
        return seal

    def verified_transition_seal_matches(
        seal: object,
        *,
        proposal_id: str,
        from_state: str,
        to_state: str,
        contract_version: int,
        schema_version: int,
    ) -> bool:
        if seal is None or not isinstance(seal, _VerifiedTransitionSeal):
            return False
        try:
            meta = seal_registry.get(seal)
        except TypeError:
            return False
        if meta is None:
            return False
        (
            sealed_proposal_id,
            sealed_from,
            sealed_to,
            sealed_contract_version,
            sealed_schema_version,
        ) = meta
        return (
            sealed_proposal_id == proposal_id
            and sealed_from == from_state
            and sealed_to == to_state
            and sealed_contract_version == contract_version
            and sealed_schema_version == schema_version
        )

    return mint_verified_transition_seal, verified_transition_seal_matches


(
    _mint_verified_transition_seal,
    _verified_transition_seal_matches,
) = _install_activity_transition_seal_auth()


@dataclass(frozen=True)
class ActivityTransition:
    """Record of one Activity state change (UI / tests; not authority).

    ``to_state=verified`` / ``marks_activity_verified`` is sealed: construction
    and ``dataclasses.replace`` require a module-private seal token minted
    only by ``transition_record`` after a live Outcome Check re-validation.
    A boolean ``_sealed_verified=True`` (or inventing a seal instance) cannot
    forge a verified transition.
    """

    schema_version: int
    proposal_id: str
    from_state: str
    to_state: str
    verified: bool
    needs_reconciliation: bool
    contract_version: int
    # Private: only transition_record may mint this after live seal check.
    _sealed_verified: Optional[object] = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        # Refuse inconsistent claims and illegal jumps at construction time
        # (Astra P3): serialization must not emit forbidden transitions or
        # verified/outcome_unknown flag combinations ActivityView rejects.
        # Verified claims also require a live Outcome Check seal proof so bare
        # construction / dataclasses.replace cannot emit
        # marks_activity_verified without a registry-backed seal token.
        # Unsupported / bool schema_version and contract_version are refused
        # (Astra run20 P3).
        if isinstance(self.schema_version, bool) or not isinstance(
            self.schema_version, int
        ):
            raise OnlyWhenActivityError(
                "schema_version must be a JSON integer"
            )
        if self.schema_version not in SUPPORTED_ACTIVITY_SCHEMA_VERSIONS:
            raise OnlyWhenActivityError(
                f"unsupported activity schema_version: {self.schema_version}"
            )
        if isinstance(self.contract_version, bool) or not isinstance(
            self.contract_version, int
        ):
            raise OnlyWhenActivityError(
                "contract_version must be a JSON integer"
            )
        if self.contract_version != CURRENT_CONTRACT_VERSION:
            raise OnlyWhenActivityError(
                f"contract_version must be {CURRENT_CONTRACT_VERSION}"
            )
        # Same identity rule as ActivityView (Astra run22 P3-4).
        # Amount-free: never echo budget validator text via str(exc).
        proposal_id_failure: Optional[OnlyWhenActivityError] = None
        try:
            _require_str(self.proposal_id, "proposal_id")
        except OnlyWhenBudgetError:
            proposal_id_failure = OnlyWhenActivityError(
                "proposal_id must be a non-empty string"
            )
        if proposal_id_failure is not None:
            raise proposal_id_failure
        if self.from_state not in ACTIVITY_STATES:
            raise OnlyWhenActivityError(f"unknown from_state: {self.from_state!r}")
        if self.to_state not in ACTIVITY_STATES:
            raise OnlyWhenActivityError(f"unknown to_state: {self.to_state!r}")
        if not isinstance(self.verified, bool):
            raise OnlyWhenActivityError("verified must be a bool")
        if not isinstance(self.needs_reconciliation, bool):
            raise OnlyWhenActivityError("needs_reconciliation must be a bool")
        seal = self._sealed_verified
        if self.to_state == ACTIVITY_STATE_VERIFIED:
            if not self.verified:
                raise OnlyWhenActivityError(
                    "verified transition requires verified=True"
                )
            if self.needs_reconciliation:
                raise OnlyWhenActivityError(
                    "verified transition must not set needs_reconciliation"
                )
            if not _verified_transition_seal_matches(
                seal,
                proposal_id=self.proposal_id,
                from_state=self.from_state,
                to_state=self.to_state,
                contract_version=self.contract_version,
                schema_version=self.schema_version,
            ):
                raise OnlyWhenActivityError(
                    "verified transition requires a sealed live Outcome Check"
                )
        elif self.verified:
            raise OnlyWhenActivityError(
                f"transition to {self.to_state!r} must not set verified=True"
            )
        elif seal is not None:
            raise OnlyWhenActivityError(
                "non-verified transition must not carry a sealed verified claim"
            )
        if (
            self.to_state == ACTIVITY_STATE_OUTCOME_UNKNOWN
            and not self.needs_reconciliation
        ):
            raise OnlyWhenActivityError(
                "outcome_unknown transition requires needs_reconciliation=True"
            )
        assert_activity_transition_allowed(self.from_state, self.to_state)

    def to_dict(self) -> dict:
        sealed = _verified_transition_seal_matches(
            self._sealed_verified,
            proposal_id=self.proposal_id,
            from_state=self.from_state,
            to_state=self.to_state,
            contract_version=self.contract_version,
            schema_version=self.schema_version,
        )
        return {
            "schema_kind": SCHEMA_KIND_ACTIVITY_TRANSITION,
            "schema_version": self.schema_version,
            "proposal_id": self.proposal_id,
            "from_state": self.from_state,
            "to_state": self.to_state,
            "verified": self.verified,
            "needs_reconciliation": self.needs_reconciliation,
            "contract_version": self.contract_version,
            "marks_activity_verified": bool(
                self.to_state == ACTIVITY_STATE_VERIFIED
                and self.verified
                and sealed
            ),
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


# Distinct refuse so Outcome Check can reconcile an unreadable / hardlinked /
# structurally invalid *stored* seal after promote without treating it as a
# caller proposal rewrite (Astra run22 P2-3 hardlink residual).
_SEAL_STORAGE_UNREADABLE_OR_INVALID = (
    "approval-bound proposal seal unreadable or invalid; refuse Outcome Check"
)
_SEAL_CALLER_MISMATCH = (
    "proposal does not match approval-bound seal; refuse Outcome Check"
)


class _SealStorageUnreadable(OnlyWhenActivityError):
    """Stored seal cannot be compared to the caller (hardlink / IO / parse)."""


def _require_proposal_matches_approval_bound_seal(
    workspace: Path,
    binding: BudgetApproveBinding,
    parsed: Proposal,
) -> Tuple[Mapping[str, Any], str]:
    """Bind caller proposal to the approval-bound seal (amount-free).

    Same gate as ``onlywhen_approve._assert_proposal_matches_approval_bound_seal``
    so changed money / operation / target cannot mint verified under the
    original authorization (Astra P1).

    Distinguishes stored-seal unreadability (hardlink / IO / parse /
    structurally invalid) from a readable seal that disagrees with the caller,
    so post-promote Outcome Check can reconcile the former without consulting
    ``seal_is_approved`` (``hash_source`` / ``sha256_file`` do not refuse
    hardlinks).
    """
    seal_failure: Optional[OnlyWhenActivityError] = None
    seal_doc: Optional[Mapping[str, Any]] = None
    seal_bytes_sha256 = ""
    try:
        _raw, seal_doc, seal_bytes_sha256 = (
            _approve._read_approval_bound_proposal_seal(workspace)
        )
    except OnlyWhenApproveError:
        # Amount-free: snapshot/approve text may name paths; raise outside.
        seal_failure = _SealStorageUnreadable(_SEAL_STORAGE_UNREADABLE_OR_INVALID)
    if seal_failure is not None:
        raise seal_failure
    assert seal_doc is not None
    try:
        _approve._assert_proposal_matches_approval_bound_seal(
            parsed, binding, seal_doc=seal_doc
        )
    except OnlyWhenApproveError:
        # Amount-free: seal/proposal asserts may echo money via str(exc)/cause.
        seal_failure = OnlyWhenActivityError(_SEAL_CALLER_MISMATCH)
    if seal_failure is not None:
        raise seal_failure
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


def _require_matching_optional_identity(
    previous: ActivityView,
    nxt: ActivityView,
    *,
    field: str,
    casefold: bool = False,
) -> None:
    """When both views supply an identity field, require equality."""
    left = getattr(previous, field)
    right = getattr(nxt, field)
    if left is None or right is None:
        return
    if casefold:
        if str(left).lower() != str(right).lower():
            raise OnlyWhenActivityError(f"{field} mismatch across transition")
    elif left != right:
        raise OnlyWhenActivityError(f"{field} mismatch across transition")


def _require_verification_identities(previous: ActivityView, nxt: ActivityView) -> None:
    """Transitions that claim verified must carry matching promotion identities.

    Contract / completion / campaign / run must be present on both views and
    equal so an executed view that omitted hashes cannot pair with a verified
    view from another TTL-derived contract (Astra P3).
    """
    required = (
        ("contract_hash", True),
        ("promote_completed_event_hash", True),
        ("campaign_id", False),
        ("run_id", False),
    )
    for field, casefold in required:
        left = getattr(previous, field)
        right = getattr(nxt, field)
        if left is None or right is None:
            raise OnlyWhenActivityError(
                f"{field} required on both views for verified transition"
            )
        if casefold:
            if str(left).lower() != str(right).lower():
                raise OnlyWhenActivityError(
                    f"{field} mismatch across transition"
                )
        elif left != right:
            raise OnlyWhenActivityError(f"{field} mismatch across transition")


def transition_record(
    previous: Optional[ActivityView],
    nxt: ActivityView,
) -> ActivityTransition:
    """Build a transition record; refuses illegal jumps and identity mismatches.

    Same proposal_id alone is not enough: when both views carry a contract
    hash, promote-completion, campaign, or run identity, those must match.
    Transitions that claim ``verified`` require all four identities present
    and equal so two TTL-derived contracts cannot combine into
    ``marks_activity_verified=True`` (Astra P3).

    When ``previous`` is ``None``, the record starts from ``proposed`` and
    still validates the jump (so ``proposed → verified`` cannot serialize).
    """
    if not isinstance(nxt, ActivityView):
        raise OnlyWhenActivityError("next view must be an ActivityView")
    if previous is None:
        # No prior view: treat as first recorded step from proposed, but do
        # not skip transition / invariant validation (Astra P3).
        if nxt.state == ACTIVITY_STATE_VERIFIED:
            raise OnlyWhenActivityError(
                "verified Activity requires a previous executed view; "
                "refusing proposed → verified"
            )
        from_state = ACTIVITY_STATE_PROPOSED
    else:
        if not isinstance(previous, ActivityView):
            raise OnlyWhenActivityError("previous view must be an ActivityView")
        if previous.proposal_id != nxt.proposal_id:
            raise OnlyWhenActivityError("proposal_id mismatch across transition")
        if nxt.state == ACTIVITY_STATE_VERIFIED:
            _require_verification_identities(previous, nxt)
        else:
            _require_matching_optional_identity(
                previous, nxt, field="contract_hash", casefold=True
            )
            _require_matching_optional_identity(
                previous,
                nxt,
                field="promote_completed_event_hash",
                casefold=True,
            )
            _require_matching_optional_identity(
                previous, nxt, field="campaign_id", casefold=False
            )
            _require_matching_optional_identity(
                previous, nxt, field="run_id", casefold=False
            )
        from_state = previous.state
    sealed_verified: Optional[object] = None
    if nxt.state == ACTIVITY_STATE_VERIFIED:
        # Public transition serialization may claim verified only when the
        # next view still carries a live Outcome Check seal (Astra P3).
        # Mint an unforgeable transition seal so direct construction /
        # dataclasses.replace cannot set marks_activity_verified with a
        # plain boolean (residual P3).
        if not activity_state_is_verified(nxt):
            raise OnlyWhenActivityError(
                "verified transition requires a sealed live Outcome Check"
            )
        # Mint only from the live verified view — never from caller metadata.
        sealed_verified = _mint_verified_transition_seal(
            live_view=nxt,
            from_state=from_state,
        )
    # ActivityTransition.__post_init__ re-checks the legal jump + flag invariants.
    return ActivityTransition(
        schema_version=CURRENT_ACTIVITY_SCHEMA_VERSION,
        proposal_id=nxt.proposal_id,
        from_state=from_state,
        to_state=nxt.state,
        verified=nxt.verified,
        needs_reconciliation=nxt.needs_reconciliation,
        contract_version=nxt.contract_version,
        _sealed_verified=sealed_verified,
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
    needs_reconciliation: bool = False,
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
        needs_reconciliation=needs_reconciliation,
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


def _loads_activity_json(text: str) -> Any:
    """Parse Activity JSON via the shared budget/approve JSON gates.

    Duplicate keys, signed-zero ints/floats, nesting depth, and int-digit
    limits match ``onlywhen_budget._loads_budget_json`` (and approve's copy).
    Refusals are fixed Activity messages raised outside ``except`` (no
    ``__cause__`` / ``__context__``, no path or amount echo).
    """
    if not isinstance(text, str):
        raise OnlyWhenActivityError("JSON payload must be a string")
    gate_failure: Optional[OnlyWhenActivityError] = None
    parsed: Any = None
    try:
        parsed = _budget._loads_budget_json(text)
    except OnlyWhenBudgetError as exc:
        # Remap known shared-gate messages; never re-raise with cause/context.
        lower = str(exc).lower()
        if "duplicate" in lower:
            gate_failure = OnlyWhenActivityError("duplicate JSON field")
        elif "signed zero" in lower:
            gate_failure = OnlyWhenActivityError(
                "JSON number must not be signed zero"
            )
        elif "nesting" in lower:
            gate_failure = OnlyWhenActivityError("JSON nesting too deep")
        elif "integer" in lower or "conversion" in lower:
            gate_failure = OnlyWhenActivityError(
                "JSON integer exceeds conversion limits"
            )
        elif "invalid json number" in lower:
            gate_failure = OnlyWhenActivityError("invalid JSON number token")
        elif "must be a string" in lower:
            gate_failure = OnlyWhenActivityError("JSON payload must be a string")
        else:
            gate_failure = OnlyWhenActivityError("JSON parse refused")
    except RecursionError:
        gate_failure = OnlyWhenActivityError("JSON nesting too deep")
    except json.JSONDecodeError:
        gate_failure = OnlyWhenActivityError("JSON parse refused")
    if gate_failure is not None:
        raise gate_failure
    return parsed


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
    except (OnlyWhenApproveError, OSError, PathEscapeError, RecursionError):
        # Amount-free: never echo nested approve/budget text via cause.
        # OSError covers FileNotFoundError / IsADirectoryError / PermissionError.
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
        data = _loads_activity_json(text)
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        OnlyWhenActivityError,
        ValueError,
    ):
        # ValueError: oversized int string conversion on some CPython builds
        # (Astra run20 P2) — treat as invalid pinned contract evidence.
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
    except (OnlyWhenApproveError, OSError, PathEscapeError, RecursionError):
        return False
    if hashlib.sha256(live_bytes).hexdigest() != after_digest:
        return False
    try:
        live_text = live_bytes.decode("utf-8")
        live_doc = parse_budget_document(_loads_activity_json(live_text))
        after_doc = load_budget_document_nofollow(
            workspace, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
        )
    except (
        OnlyWhenBudgetError,
        OnlyWhenActivityError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        RecursionError,
        OSError,
    ):
        return False
    return budget_documents_financially_equal(live_doc, after_doc)


# Everything a damaged workspace can raise while evidence is being read. Every
# engine and OnlyWhen refusal is a ``RunSpecimenError`` (includes
# ``CertificateError``, ``ProvenanceError``, ``ContractError``,
# ``PathEscapeError``, ``OnlyWhenApproveError``); JSON and UTF-8 decode
# errors are ``ValueError``; ``PermissionError`` is an ``OSError``.
# PathEscapeError is *not* an OSError — lock is_symlink EIO and control-plane
# symlink refusals must be caught here so public seal/derive map them to
# executed / outcome_unknown + reconciliation after a promote trail.
_EVIDENCE_READ_ERRORS = (
    RunSpecimenError,
    OSError,
    ValueError,
    TypeError,
    AttributeError,
    KeyError,
    OverflowError,
    RecursionError,
)


def _resolve_run_state_dir(
    workspace: Path,
    *,
    campaign_id: str,
    run_id: str,
) -> Optional[Path]:
    """Run state dir, or None when it cannot be resolved or inspected.

    None means "unknown", never "absent": a caller must not conclude that no
    promote happened (Astra run22 P2-4). The probe uses ``os.lstat`` because
    ``Path.exists`` reports an unsearchable directory as missing on newer
    Pythons, which would read as a run that never started.
    """
    try:
        state_dir = run_state_dir(workspace, campaign_id, run_id)
        try:
            os.lstat(state_dir / STATE_FILENAME)
        except FileNotFoundError:
            pass
    except _EVIDENCE_READ_ERRORS:
        return None
    return state_dir


def _promotion_evidence_present(
    workspace: Path,
    *,
    campaign_id: str,
    run_id: str,
) -> bool:
    """True when promote/completion happened or cannot be ruled out."""
    state_dir = _resolve_run_state_dir(
        workspace, campaign_id=campaign_id, run_id=run_id
    )
    if state_dir is None:
        return True
    try:
        if (state_dir / "certificate.json").is_file():
            return True
    except OSError:
        pass
    try:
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
        try:
            return (state_dir / "events.jsonl").is_file()
        except OSError:
            return True
    return False


def _promotion_evidence_anywhere(
    workspace: Path,
    *,
    campaign_id: str,
    run_id: str,
) -> bool:
    """True when promotion evidence exists under contract ids or defaults.

    Contract ``campaign_id`` / ``run_id`` drift must not hide a completed
    promote that still lives under the binding defaults (Astra P2).
    """
    pairs = (
        (campaign_id, run_id),
        (DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID),
    )
    seen = set()
    for cid, rid in pairs:
        key = (cid, rid)
        if key in seen:
            continue
        seen.add(key)
        if _promotion_evidence_present(workspace, campaign_id=cid, run_id=rid):
            return True
    return False


def _binding_live_input_digest(binding: BudgetApproveBinding) -> Optional[str]:
    """Exact-str live_input_sha256 lowercased, or None when type-forged."""
    raw = binding.live_input_sha256
    if type(raw) is not str:
        return None
    return raw.lower()


def _require_activity_unix_clock(value: Any, label: str = "now_unix") -> int:
    """Exact-int unix clock (bool / IntEnum refused; Astra final-main P3-4)."""
    # Exact int only — ``isinstance(..., int)`` admits IntEnum / bool subclasses.
    if type(value) is not int:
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
    except (OnlyWhenApproveError, OSError, PathEscapeError, RecursionError):
        return False
    return hashlib.sha256(live_bytes).hexdigest() == expected


def _engine_receipt_ok(
    workspace: Path,
    contract: Contract,
    *,
    require_trailing_promote: bool,
) -> bool:
    """True when the engine verifies this run's receipt with live provenance."""
    try:
        result = verify_run_receipt(
            workspace=workspace,
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
            contract=contract,
            require_live_provenance=True,
            require_trailing_promote=require_trailing_promote,
        )
    except _EVIDENCE_READ_ERRORS:
        return False
    return isinstance(result, dict) and result.get("ok") is True


def _authorization_settled_under_defaults(workspace: Path) -> bool:
    """True when default campaign/run shows a settled approval event/file."""
    state_dir = _resolve_run_state_dir(
        workspace, campaign_id=DEFAULT_CAMPAIGN_ID, run_id=DEFAULT_RUN_ID
    )
    if state_dir is None:
        return False
    try:
        if load_approval(state_dir) is not None:
            return True
    except _EVIDENCE_READ_ERRORS:
        try:
            if (state_dir / "approval.json").exists():
                return True
        except OSError:
            pass
    try:
        return latest_approval_event(state_dir) is not None
    except _EVIDENCE_READ_ERRORS:
        return False


_APPROVAL_VALID = "valid"
_APPROVAL_EXPIRED = "expired"
_APPROVAL_UNUSABLE = "unusable"


def _approval_status(
    workspace: Path,
    contract: Contract,
    binding: BudgetApproveBinding,
    *,
    now_unix: int,
) -> str:
    """Classify the settled approval: valid, merely expired, or unusable.

    The TTL is the approval's only clock-dependent check, so an approval that
    still validates at time zero has expired and nothing else is wrong with it.
    """

    def _validates_at(clock: int) -> bool:
        try:
            _approve._require_valid_approval(
                workspace,
                contract,
                now_unix=clock,
                expected_confirm_channel=binding.approval_method,
            )
        except _EVIDENCE_READ_ERRORS:
            return False
        return True

    if _validates_at(now_unix):
        return _APPROVAL_VALID
    return _APPROVAL_EXPIRED if _validates_at(0) else _APPROVAL_UNUSABLE


def _launch_would_refuse(
    workspace: Path,
    contract: Contract,
    state_dir: Path,
    *,
    phase: str,
) -> bool:
    """True when production would refuse to launch or finish this run.

    Asks preflight's own read-only checks, so Activity cannot show an active
    state that execution rejects (Astra run22 P2-7). Approval validity and the
    live target digest are judged separately by the caller.
    """
    try:
        check_contract_paths(contract, workspace)
        approval = load_approval(state_dir)
        if approval is None:
            return True
        if phase == "running":
            # The run may already have written its output, so only the
            # executable that postflight will re-check can disqualify it.
            check_runtime_unchanged(workspace, contract, approval)
        else:
            source_hash, _manifest = hash_source(
                workspace,
                list(contract.source.roots),
                list(contract.source.excludes),
            )
            check_launch_conditions(
                workspace, contract, approval, source_hash=source_hash
            )
    except _EVIDENCE_READ_ERRORS:
        return True
    return False


def _promote_would_refuse(
    workspace: Path,
    contract: Contract,
    binding: BudgetApproveBinding,
    state_dir: Path,
    state_doc: Mapping[str, Any],
    *,
    phase: str,
    seal_bytes_sha256: str,
    byte_limit: int,
) -> bool:
    """True when a finished run could not be postflighted and promoted.

    ``completed`` still needs postflight to pass; ``postflighted`` needs the
    receipt postflight issued to verify. Both then need the applied output to
    pass promote's own validation and digest bind (Astra run22 P2-8).
    """
    try:
        check_contract_paths(contract, workspace)
        if phase == "completed":
            evaluation = evaluate_postflight(
                contract=contract,
                workspace=workspace,
                state=dict(state_doc),
                approval=load_approval(state_dir),
            )
            if evaluation.failures:
                return True
        else:
            actual_exit = state_doc.get("exit_code")
            expected_exit = contract.postflight.exit_code
            # Exact int: False/0.0 must not equal 0 (Astra final-main P3).
            if (
                type(actual_exit) is not int
                or type(expected_exit) is not int
                or actual_exit != expected_exit
                or state_doc.get("run_result") != "completed"
            ):
                return True
            if not _engine_receipt_ok(
                workspace, contract, require_trailing_promote=False
            ):
                return True
        applied_digest = _approve._assert_applied_output_promotable(
            workspace,
            binding,
            verified_seal_bytes_sha256=seal_bytes_sha256,
            byte_limit=byte_limit,
        )
        if phase == "postflighted":
            _approve._require_certified_promote_digest(state_dir, applied_digest)
    except _EVIDENCE_READ_ERRORS:
        return True
    return False


def _promote_trail_for_activity(
    workspace: Path,
    binding: BudgetApproveBinding,
    contract: Contract,
) -> Tuple[Optional[Any], Optional[Any], bool]:
    """Return ``(started, completed, seal_relaxed)`` for this authorization.

    ``seal_relaxed`` is True when no event matches the seal file's digest and
    the trail was found only by ignoring that digest. Such a trail shows that
    a side effect may exist; it is never evidence of a clean one, so callers
    must reconcile (Astra run22 P2-2).
    """
    started, completed = _approve._promote_events_from_seal_and_log(
        workspace, binding, contract
    )
    if started is not None or completed is not None:
        return started, completed, False
    started, completed = _approve._promote_events_from_seal_and_log(
        workspace, binding, contract, allow_seal_bytes_relax=True
    )
    return started, completed, started is not None or completed is not None


def _live_matches_after_fixture(
    workspace: Path,
    *,
    byte_limit: int,
) -> bool:
    """True when live budget financially equals the expected after fixture."""
    try:
        live_doc = load_budget_document_nofollow(
            workspace, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
        )
        after_doc = load_budget_document_nofollow(
            workspace, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
        )
    except (
        OnlyWhenBudgetError,
        OnlyWhenActivityError,
        OSError,
        PathEscapeError,
        RecursionError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        ValueError,
        TypeError,
    ):
        return False
    return budget_documents_financially_equal(live_doc, after_doc)


def _live_holds_promoted_result(
    workspace: Path,
    state_dir: Path,
    *,
    byte_limit: int,
) -> bool:
    """True when live holds the result a promote would have written.

    Any one witness is enough: the after fixture, the applied output, or the
    certified digest. Requiring all of them would let one more piece of lost
    evidence turn a promoted side effect into ordinary drift.
    """
    if _live_matches_after_fixture(workspace, byte_limit=byte_limit):
        return True
    try:
        live_digest = sha256_bytes(
            _approve._read_leaf_bytes_dirfd(
                workspace,
                (),
                DEFAULT_LIVE_BUDGET_RELPATH,
                byte_limit=byte_limit,
                label="derive-live-result",
            )
        )
    except _EVIDENCE_READ_ERRORS:
        return False
    try:
        applied_bytes = _approve._read_leaf_bytes_dirfd(
            workspace,
            _approve._APPLIED_DIR_PARTS,
            _approve._APPLIED_OUTPUT_LEAF,
            byte_limit=byte_limit,
            label="derive-applied-output",
        )
        if live_digest == sha256_bytes(applied_bytes):
            return True
    except _EVIDENCE_READ_ERRORS:
        pass
    try:
        return live_digest == certified_promoted_output_digest(
            load_certificate(state_dir)
        )
    except _EVIDENCE_READ_ERRORS:
        return False


def _certified_applied_matches_promote_after(
    workspace: Path,
    *,
    campaign_id: str,
    run_id: str,
    after_digest: str,
) -> bool:
    """True when certificate applied digest equals the promote after digest.

    Verified Activity requires promoted live bytes (bound by promote
    ``after_digest``) to equal the certified applied output digest — financial
    equality alone is not enough (Astra run20 P2).
    """
    expected = str(after_digest).lower()
    if not expected or len(expected) != 64:
        return False
    try:
        state_dir = run_state_dir(workspace, campaign_id, run_id)
        return expected == certified_promoted_output_digest(
            load_certificate(state_dir)
        )
    except _EVIDENCE_READ_ERRORS:
        return False



def _unapproved_view(
    binding: BudgetApproveBinding,
    parsed: Proposal,
    *,
    now_unix: int,
) -> ActivityView:
    """View for a prepared binding that no approval has settled.

    Every such path goes through here so expiry always outranks
    ``awaiting_auth``: an expired proposal cannot be approved, whatever else is
    wrong with its contract or seal (Astra run22 P2-6).
    """
    # Inclusive expiry: now >= expires_at is expired (engine approval_is_valid).
    if now_unix >= binding.expires_at_unix or now_unix >= parsed.expires_at_unix:
        return _base_view(
            proposal_id=binding.proposal_id,
            state=ACTIVITY_STATE_EXPIRED,
            card_opened=True,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=DEFAULT_CAMPAIGN_ID,
            run_id=DEFAULT_RUN_ID,
        )
    return activity_awaiting_auth(binding)


def _reconciled_completed_or_unknown(
    binding: BudgetApproveBinding,
    *,
    campaign_id: str,
    run_id: str,
    completed_event_hash: Optional[str] = None,
) -> ActivityView:
    """Surface a completed promote as executed+recon, else outcome_unknown."""
    if (
        isinstance(completed_event_hash, str)
        and len(completed_event_hash) == 64
        and all(ch in "0123456789abcdef" for ch in completed_event_hash.lower())
    ):
        return activity_executed(
            binding,
            promote_completed_event_hash=completed_event_hash.lower(),
            needs_reconciliation=True,
        )
    return activity_outcome_unknown(
        binding.proposal_id,
        contract_version=binding.contract_version,
        contract_hash=binding.contract_hash.lower(),
        campaign_id=campaign_id,
        run_id=run_id,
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

    ``authorized`` / ``executing`` additionally require that preflight,
    postflight, and promote would accept the current evidence. Expiry turns an
    active view into ``expired`` but keeps ``needs_reconciliation`` when that
    evidence was already in conflict.
    """
    if not isinstance(binding, BudgetApproveBinding):
        raise OnlyWhenActivityError("binding must be a BudgetApproveBinding")
    clock = _require_activity_unix_clock(now_unix)
    parsed = _parse_proposal_arg(proposal)
    _binding_matches_parsed_proposal(binding, parsed)

    ws = resolve_workspace(workspace)
    auth_settled_defaults = _authorization_settled_under_defaults(ws)
    try:
        contract = _load_pinned_contract_nofollow(ws, byte_limit=byte_limit)
    except (OnlyWhenActivityError, OSError, PathEscapeError, RecursionError, ValueError):
        # After promotion or settled authorization, unreadable contract must
        # not look like clean awaiting_auth (Astra P2 / run20 P2).
        if _promotion_evidence_anywhere(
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
        if auth_settled_defaults:
            return _base_view(
                proposal_id=binding.proposal_id,
                state=ACTIVITY_STATE_CONFLICTED,
                card_opened=True,
                needs_reconciliation=True,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=DEFAULT_CAMPAIGN_ID,
                run_id=DEFAULT_RUN_ID,
            )
        return _unapproved_view(binding, parsed, now_unix=clock)

    # Prefer default identity paths when the pinned contract drifted away from
    # the approved campaign/run (Astra P2 identity drift).
    evidence_campaign_id = contract.campaign_id
    evidence_run_id = contract.run_id
    if (
        contract.campaign_id != DEFAULT_CAMPAIGN_ID
        or contract.run_id != DEFAULT_RUN_ID
    ):
        if _promotion_evidence_present(
            ws, campaign_id=DEFAULT_CAMPAIGN_ID, run_id=DEFAULT_RUN_ID
        ) or auth_settled_defaults:
            evidence_campaign_id = DEFAULT_CAMPAIGN_ID
            evidence_run_id = DEFAULT_RUN_ID

    state_dir = _resolve_run_state_dir(
        ws, campaign_id=evidence_campaign_id, run_id=evidence_run_id
    )
    if state_dir is None:
        # Unresolvable or unreadable run state must reconcile, not escape
        # (Astra run20 / run22 P2-4).
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=DEFAULT_CAMPAIGN_ID,
            run_id=DEFAULT_RUN_ID,
        )
    promotion_done = _promotion_evidence_anywhere(
        ws, campaign_id=contract.campaign_id, run_id=contract.run_id
    )
    identity_drift = (
        not _approve._exact_str_eq(
            binding.contract_hash,
            contract.contract_hash,
            casefold=True,
        )
        or contract.campaign_id != DEFAULT_CAMPAIGN_ID
        or contract.run_id != DEFAULT_RUN_ID
    )

    def _conflicted_after_settle() -> ActivityView:
        return _base_view(
            proposal_id=binding.proposal_id,
            state=ACTIVITY_STATE_CONFLICTED,
            card_opened=True,
            needs_reconciliation=True,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=evidence_campaign_id,
            run_id=evidence_run_id,
        )

    # Astra P2: Activity must bind to the exact approved contract (stale
    # prepare with a different TTL/hash must not show authorized). After a
    # completed promote, hash or campaign/run identity drift must keep the
    # completed outcome visible with reconciliation — never clean awaiting_auth.
    if identity_drift:
        if promotion_done:
            completed_hash: Optional[str] = None
            try:
                # Pin lookup to evidence identity so promote trail is still
                # found after campaign_id / run_id drift on the pinned file.
                lookup_contract = dataclass_replace(
                    contract,
                    campaign_id=evidence_campaign_id,
                    run_id=evidence_run_id,
                )
                _started, completed_ev, _relaxed = _promote_trail_for_activity(
                    ws, binding, lookup_contract
                )
                if completed_ev is not None:
                    completed_hash = str(getattr(completed_ev, "event_hash", ""))
            except _EVIDENCE_READ_ERRORS:
                completed_hash = None
            return _reconciled_completed_or_unknown(
                binding,
                campaign_id=evidence_campaign_id,
                run_id=evidence_run_id,
                completed_event_hash=completed_hash,
            )
        if auth_settled_defaults:
            # Settled authorization + lost/drifted contract evidence must not
            # move backward to awaiting_auth (Astra run20 P2).
            return _conflicted_after_settle()
        return _unapproved_view(binding, parsed, now_unix=clock)

    # Bind money/operation/target to the approval-bound seal (Astra P1).
    try:
        _seal_doc, seal_bytes_sha256 = _require_proposal_matches_approval_bound_seal(
            ws, binding, parsed
        )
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
        if auth_settled_defaults:
            return _conflicted_after_settle()
        return _unapproved_view(binding, parsed, now_unix=clock)

    # Distinguish not-yet-approved from settled-but-corrupt/expired (Astra P2).
    # Prefer event-log evidence so deleting approval.json cannot rewrite a
    # prior authorized state back to awaiting_auth (Astra P2).
    approval_settled = False
    try:
        approval_doc = load_approval(state_dir)
        approval_settled = approval_doc is not None
    except _EVIDENCE_READ_ERRORS:
        try:
            approval_settled = (state_dir / "approval.json").exists()
        except OSError:
            approval_settled = False
    if not approval_settled:
        try:
            approval_settled = latest_approval_event(state_dir) is not None
        except _EVIDENCE_READ_ERRORS:
            pass

    approval_status = _approval_status(ws, contract, binding, now_unix=clock)
    if approval_status == _APPROVAL_VALID:
        approval_settled = True

    started = None
    completed = None
    seal_relaxed = False
    trail_invalid = False
    trail_unavailable = False
    try:
        started, completed, seal_relaxed = _promote_trail_for_activity(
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
    except Exception:  # noqa: BLE001 — fail closed when unreadable
        # Both outcomes are legal from authorized (run22 P2-9): outcome_unknown
        # when a promote cannot be ruled out, conflicted when only the settled
        # authorization is known (Astra run20 P2).
        if promotion_done:
            return activity_outcome_unknown(
                binding.proposal_id,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=contract.campaign_id,
                run_id=contract.run_id,
            )
        if approval_settled or auth_settled_defaults:
            return _conflicted_after_settle()
        return activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
        )

    if trail_invalid or trail_unavailable:
        # After promote, keep outcome_unknown + recon. After settled auth
        # without a promote side effect, the evidence conflicts (Astra run20 P2).
        if promotion_done:
            return activity_outcome_unknown(
                binding.proposal_id,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=contract.campaign_id,
                run_id=contract.run_id,
            )
        if approval_settled or auth_settled_defaults:
            return _conflicted_after_settle()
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
        completed_after = completed_after_raw.lower()
        # Same authorization-reference consistency check as the pre-promote
        # path (Astra final-main P2): a completed trail must not look clean
        # when the reference no longer binds this proposal/contract.
        reference = binding.authorization_reference
        auth_ref_ok = authorization_reference_valid(
            reference,
            parsed,
            contract_hash=binding.contract_hash.lower(),
            now_unix=0,
        )
        if _live_matches_promote_after(
            ws, completed_body=completed_body, byte_limit=byte_limit
        ):
            # Align with verification: out-of-order / contradictory trails
            # (promote before certificate_issued, extras after the pair) must
            # not look like clean executed (Astra P2). Promoted live bytes
            # must also equal the certified applied output digest (run20 P2).
            certified_ok = _certified_applied_matches_promote_after(
                ws,
                campaign_id=evidence_campaign_id,
                run_id=evidence_run_id,
                after_digest=completed_after,
            )
            needs_recon = (
                seal_relaxed
                or approval_status != _APPROVAL_VALID
                or not auth_ref_ok
                or not _engine_receipt_ok(ws, contract, require_trailing_promote=True)
                or not certified_ok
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

    finished = phase in {"completed", "postflighted"}
    if finished or phase in {"approved", "preflighted", "running"}:
        live_drifted = not _live_input_matches_binding(
            ws, binding, byte_limit=byte_limit
        )
        if (
            finished
            and live_drifted
            and _live_holds_promoted_result(ws, state_dir, byte_limit=byte_limit)
        ):
            # The run finished and live already holds its result, but no
            # promote event says why. That stays an unknown side effect however
            # much time passes, exactly as Outcome Check reports it (run22 P2-5).
            return activity_outcome_unknown(
                binding.proposal_id,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=evidence_campaign_id,
                run_id=evidence_run_id,
            )

        reference = binding.authorization_reference
        # Inclusive expiry: now >= expires_at is expired (engine approval_is_valid).
        past_deadline = (
            clock >= binding.expires_at_unix
            or clock >= parsed.expires_at_unix
            or clock >= reference.expires_at_unix
        )
        if phase != "approved" and not approval_settled and not past_deadline:
            return activity_outcome_unknown(
                binding.proposal_id,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=evidence_campaign_id,
                run_id=evidence_run_id,
            )

        # Never display an active state that production would refuse to
        # continue (Astra P2, run20 P2, run22 P2-7 / P2-8).
        refused = (
            approval_status == _APPROVAL_UNUSABLE
            or not authorization_reference_valid(
                reference,
                parsed,
                contract_hash=binding.contract_hash.lower(),
                now_unix=0,
            )
            or live_drifted
        )
        if not refused:
            if finished:
                refused = _promote_would_refuse(
                    ws,
                    contract,
                    binding,
                    state_dir,
                    state_doc,
                    phase=phase,
                    seal_bytes_sha256=seal_bytes_sha256,
                    byte_limit=byte_limit,
                )
            else:
                refused = _launch_would_refuse(ws, contract, state_dir, phase=phase)
        if past_deadline or approval_status == _APPROVAL_EXPIRED:
            # Expiry changes the label, never the need to reconcile (run22 P2-5).
            return _base_view(
                proposal_id=binding.proposal_id,
                state=ACTIVITY_STATE_EXPIRED,
                card_opened=True,
                needs_reconciliation=refused,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=evidence_campaign_id,
                run_id=evidence_run_id,
            )
        if refused:
            # Settled evidence that no longer supports execution must not move
            # backward to awaiting_auth — conflicted is the legal state.
            return _conflicted_after_settle()
        if phase == "approved":
            return activity_authorized(binding)
        return activity_executing(binding)

    # Settled authorization with missing/unknown phase (e.g. deleted state.json
    # returning engine default phase "none") must not move backward to
    # awaiting_auth (Astra run20 P2).
    if approval_settled or auth_settled_defaults:
        return _conflicted_after_settle()

    # Prepared but not yet approved: expired proposals must not appear active.
    return _unapproved_view(binding, parsed, now_unix=clock)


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
                live_text = live_bytes.decode("utf-8")
                live_doc = parse_budget_document(_loads_activity_json(live_text))
                after_doc = load_budget_document_nofollow(
                    workspace, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
                )
            except (
                OnlyWhenBudgetError,
                OnlyWhenActivityError,
                json.JSONDecodeError,
                UnicodeDecodeError,
                OnlyWhenApproveError,
                RecursionError,
            ):
                # Amount-free: reason strings must not echo Decimal money.
                return False, "live re-check parse failed; refuse Outcome Check"
            if not budget_documents_financially_equal(live_doc, after_doc):
                return False, "live no longer financially equals after fixture"
            return True, None
    except (
        LeaseError,
        OnlyWhenApproveError,
        OnlyWhenSnapshotError,
        PathEscapeError,
        OSError,
        PermissionError,
        ValueError,
        TypeError,
        KeyError,
        json.JSONDecodeError,
        RecursionError,
    ):
        # Final lease acquire / lock I/O / malformed lease metadata must
        # reconcile, not escape (Astra P2/P3).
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
    except _EVIDENCE_READ_ERRORS:
        # Align with earlier trail/receipt readers: corrupt-log ValueError and
        # other evidence failures must reconcile, not escape seal (Astra
        # final-main P3-7).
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
    clock = _require_activity_unix_clock(now_unix)
    parsed = _parse_proposal_arg(proposal)
    _binding_matches_parsed_proposal(binding, parsed)

    ws = resolve_workspace(workspace)
    contract_failure: Optional[OnlyWhenActivityError] = None
    try:
        contract = _load_pinned_contract_nofollow(ws, byte_limit=byte_limit)
    except (
        OnlyWhenActivityError,
        OSError,
        PathEscapeError,
        RecursionError,
        ValueError,
    ):
        # Amount-free: raise outside except (loader messages are fixed too).
        # ValueError covers oversized JSON ints on some CPython builds.
        contract_failure = OnlyWhenActivityError(
            "pinned contract missing or unreadable; prepare binding first"
        )
        contract = None  # type: ignore[assignment]
    if contract_failure is not None:
        # After promotion, malformed/unreadable contract must not raise past
        # the visible side effect (Astra P2) — reconcile instead.
        if _promotion_evidence_anywhere(
            ws, campaign_id=DEFAULT_CAMPAIGN_ID, run_id=DEFAULT_RUN_ID
        ):
            return activity_outcome_unknown(
                binding.proposal_id,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=DEFAULT_CAMPAIGN_ID,
                run_id=DEFAULT_RUN_ID,
            )
        raise contract_failure

    evidence_campaign_id = contract.campaign_id
    evidence_run_id = contract.run_id
    if (
        contract.campaign_id != DEFAULT_CAMPAIGN_ID
        or contract.run_id != DEFAULT_RUN_ID
    ):
        if _promotion_evidence_present(
            ws, campaign_id=DEFAULT_CAMPAIGN_ID, run_id=DEFAULT_RUN_ID
        ):
            evidence_campaign_id = DEFAULT_CAMPAIGN_ID
            evidence_run_id = DEFAULT_RUN_ID

    identity_drift = (
        not _approve._exact_str_eq(
            binding.contract_hash,
            contract.contract_hash,
            casefold=True,
        )
        or contract.campaign_id != DEFAULT_CAMPAIGN_ID
        or contract.run_id != DEFAULT_RUN_ID
    )
    if identity_drift:
        # Hash / campaign_id / run_id drift after promote keeps completed
        # outcome visible with reconciliation — never raise (Astra P2).
        if _promotion_evidence_anywhere(
            ws, campaign_id=contract.campaign_id, run_id=contract.run_id
        ):
            completed_hash: Optional[str] = None
            try:
                lookup_contract = dataclass_replace(
                    contract,
                    campaign_id=evidence_campaign_id,
                    run_id=evidence_run_id,
                )
                _started, completed_ev, _relaxed = _promote_trail_for_activity(
                    ws, binding, lookup_contract
                )
                if completed_ev is not None:
                    completed_hash = str(getattr(completed_ev, "event_hash", ""))
            except _EVIDENCE_READ_ERRORS:
                completed_hash = None
            return _reconciled_completed_or_unknown(
                binding,
                campaign_id=evidence_campaign_id,
                run_id=evidence_run_id,
                completed_event_hash=completed_hash,
            )
        raise OnlyWhenActivityError(
            "contract hash changed since binding; refuse Outcome Check"
        )

    # Subsequent promote / certificate paths use evidence identity when the
    # pinned file drifted; otherwise these equal contract.campaign_id/run_id.
    if (
        evidence_campaign_id != contract.campaign_id
        or evidence_run_id != contract.run_id
    ):
        contract = dataclass_replace(
            contract,
            campaign_id=evidence_campaign_id,
            run_id=evidence_run_id,
        )

    # Astra P1: money/operation/target must match the approval-bound seal.
    # Decide who disagrees before deciding what to do about it (run22 P2-3):
    #   * caller digest disagrees with the binding -> the caller is wrong: raise
    #   * stored seal unreadable / hardlinked / structurally invalid -> after
    #     promote, reconcile (do NOT consult seal_is_approved: hash_source /
    #     sha256_file still accept hardlinked bytes that dirfd reads refuse)
    #   * readable structurally valid seal disagrees with the caller -> raise
    #     when approval still covers those bytes; otherwise reconcile after
    #     promote (damaged-but-parsable seal fields)
    seal_mismatch = OnlyWhenActivityError(_SEAL_CALLER_MISMATCH)
    # Exact-type: binding.proposal_seal_sha256 must be a str digest (not 1.0/True).
    if not _approve._exact_str_eq(
        binding.proposal_seal_sha256,
        _approve.proposal_seal_sha256(parsed),
        casefold=True,
    ):
        raise seal_mismatch
    seal_bytes_sha256 = ""
    seal_failed = False
    seal_storage_failed = False
    try:
        _seal_doc, seal_bytes_sha256 = _require_proposal_matches_approval_bound_seal(
            ws, binding, parsed
        )
    except _SealStorageUnreadable:
        seal_failed = True
        seal_storage_failed = True
    except OnlyWhenActivityError:
        seal_failed = True
    if seal_failed:
        promoted = _promotion_evidence_present(
            ws, campaign_id=contract.campaign_id, run_id=contract.run_id
        )
        if seal_storage_failed:
            # Hardlink / IO / parse / structurally invalid stored seal.
            if promoted:
                return activity_outcome_unknown(
                    binding.proposal_id,
                    contract_version=binding.contract_version,
                    contract_hash=binding.contract_hash.lower(),
                    campaign_id=contract.campaign_id,
                    run_id=contract.run_id,
                )
            raise seal_mismatch
        # Readable structurally valid seal vs caller: approval source_hash
        # still covering the seal proves the stored seal genuine -> caller wrong.
        seal_is_approved = (
            _approval_status(ws, contract, binding, now_unix=0) == _APPROVAL_VALID
        )
        if not seal_is_approved and promoted:
            return activity_outcome_unknown(
                binding.proposal_id,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=contract.campaign_id,
                run_id=contract.run_id,
            )
        raise seal_mismatch

    lookup_failure: Optional[OnlyWhenActivityError] = None
    trail_invalid = False
    approval_gate_failed = False
    seal_relaxed = False
    try:
        started, completed = lookup_promote_events_for_binding(
            ws, binding, now_unix=clock
        )
        if started is None and completed is None:
            # The public lookup is strict. A trail recorded under another seal
            # digest still means a side effect may exist (run22 P2-2).
            started, completed, seal_relaxed = _promote_trail_for_activity(
                ws, binding, contract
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
                started, completed, seal_relaxed = _promote_trail_for_activity(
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
        # Lost promote suffix with live after-state / certificate still present
        # is an ambiguous side effect — reconcile (Astra run20 P2).
        if _promotion_evidence_present(
            ws, campaign_id=contract.campaign_id, run_id=contract.run_id
        ) or _live_matches_after_fixture(ws, byte_limit=byte_limit):
            return activity_outcome_unknown(
                binding.proposal_id,
                contract_version=binding.contract_version,
                contract_hash=binding.contract_hash.lower(),
                campaign_id=contract.campaign_id,
                run_id=contract.run_id,
            )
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
    # seal swap / post-promote byte drift) and the authorized before digest.
    # Exact-type digests — never str()-coerce JSON numbers/bools.
    # Exact-type live_input: non-str must reconcile after completed promote,
    # never AttributeError on .lower().
    # Seal byte drift keeps the completed side effect visible with
    # reconciliation — never raise past it (Astra P2).
    expected_before = _binding_live_input_digest(binding)
    if expected_before is None:
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )
    seal_bytes_drift = seal_relaxed
    for label, body in (
        ("promote_started", started_body),
        ("promote_completed", completed_body),
    ):
        recorded_raw = body.get("proposal_seal_sha256")
        if not _approve._exact_str_eq(
            recorded_raw, seal_bytes_sha256, casefold=True
        ):
            seal_bytes_drift = True
        before_raw = body.get("before_digest")
        if not _approve._exact_str_eq(before_raw, expected_before, casefold=True):
            return activity_executed(
                binding,
                promote_completed_event_hash=str(completed.event_hash),
                needs_reconciliation=True,
            )
    if seal_bytes_drift:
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
    completed_after = completed_after_raw.lower()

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

    # Promoted live / promote after_digest must equal certified applied output
    # digest — financial equality alone must not seal verified (run20 P2).
    if not _certified_applied_matches_promote_after(
        ws,
        campaign_id=contract.campaign_id,
        run_id=contract.run_id,
        after_digest=completed_after,
    ):
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )

    state_dir = _resolve_run_state_dir(
        ws, campaign_id=contract.campaign_id, run_id=contract.run_id
    )
    if state_dir is None:
        return activity_executed(
            binding,
            promote_completed_event_hash=str(completed.event_hash),
            needs_reconciliation=True,
        )
    # Certificate presence uses engine load_certificate (path API) — accepted
    # T4 residual; authority remains event log + verify_run_receipt below.
    # Malformed / unreadable certificate must reconcile, not escape (Astra P2/P3).
    try:
        cert_path = state_dir / "certificate.json"
        if cert_path.is_file():
            cert_text = cert_path.read_text(encoding="utf-8")
            # Shared budget/approve nesting gate (OnlyWhenBudgetError ⊂
            # RunSpecimenError → caught by _EVIDENCE_READ_ERRORS below).
            _budget._assert_budget_json_nesting_within_limit(cert_text)
        cert = load_certificate(state_dir)
    except _EVIDENCE_READ_ERRORS:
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
    except _EVIDENCE_READ_ERRORS:
        # AttributeError: malformed state.json (e.g. JSON array) makes
        # load_state(...).get fail inside verify_run_receipt (Astra P3).
        # ProvenanceError / PermissionError / PathEscapeError / ContractError /
        # OverflowError: unavailable recorded executable, lock/path escape,
        # contract load EIO, or huge event seq tokens must reconcile (Astra P2).
        # PathEscapeError is not an OSError — must reconcile after a completed
        # promote (QA P2); covered via RunSpecimenError in _EVIDENCE_READ_ERRORS.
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
