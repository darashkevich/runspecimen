"""OnlyWhen budget proposal + rehearsal-on-copy (OW-M1-06).

Typed budget patch (€35→€40 subscriptions limit / €1200→€1205 planned
annual total), proposal card fields, and a rehearsal writer that mutates
only an app-owned rehearsal copy.

No model calls. No network. Never mutates the real before-file or user
sources from the rehearsal path. Does not weaken TTY ``APPROVE``, the
read-only dashboard, or protected-mode coverage refusals. Agents never
type ``APPROVE`` or pass ``--human-invoked``.

Opening a proposal card never marks Activity as verified (threat-model
T10). Green verified requires OW-M1-08 live Outcome Check sealing
(``onlywhen_activity.verify_and_seal_budget_activity``); bare
``OutcomeCheckSuccess`` construction is refused. Card findings are attached
only by ``build_proposal_card`` / ``proposal_card_from_dict`` after shared
validation + evidence binding (``finding_from_dict`` /
``finding_from_dict_bound``); direct ``ProposalCard`` construction with
findings is refused. Display prose is derived only from template-validated
Finding fields.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from typing import (
    Any,
    Callable,
    Collection,
    Mapping,
    Optional,
    Sequence,
    Union,
)

from runspecimen.atomic import atomic_write_bytes_via_dir_fd
from runspecimen.errors import PathEscapeError, RunSpecimenError
from runspecimen.onlywhen_csv import (
    DEFAULT_NOVEMBER_CHARGES_RELPATH,
    OnlyWhenCsvError,
    analyze_charges_csv_text,
    decode_csv_bytes,
)
from runspecimen.onlywhen_findings import (
    CERTAINTY_OBSERVED,
    FINDING_KIND_MERCHANT_OBSERVATION,
    FINDING_KIND_MONTHLY_TOTAL,
    Finding,
    KNOWN_ISO4217_CODES,
    OnlyWhenFindingError,
    evidence_index_from_charge_rows,
    finding_from_dict,
    finding_from_dict_bound,
    serialize_finding,
)
from runspecimen.onlywhen_policy import (
    DECISION_ALLOW,
    RESOURCE_KIND_BUDGET_FILE,
    RESOURCE_KIND_BUDGET_REHEARSAL_COPY,
    OnlyWhenPolicyError,
    PolicyResource,
    decision_allows_without_proposal,
    decision_is_propose_only,
    evaluate_operation,
)
from runspecimen.onlywhen_schemas import (
    CURRENT_CONTRACT_VERSION,
    Proposal,
    OnlyWhenSchemaError,
    parse_proposal,
    validate_onlywhen_relpath,
)
from runspecimen.onlywhen_snapshots import (
    DEFAULT_PER_FILE_BYTE_LIMIT,
    OnlyWhenSnapshotError,
    assert_proposal_target_path_safe,
    read_workspace_relpath_bytes,
)
from runspecimen.onlywhen_snapshots import (  # noqa: PLC2701 — reuse nofollow dir walks
    _held_dir_walk,
)
from runspecimen.paths import resolve_workspace

CURRENT_BUDGET_SCHEMA_VERSION = 1
SUPPORTED_BUDGET_SCHEMA_VERSIONS = frozenset({1})

# Match CPython's default int-string digit limit; enforce *before* int().
_MAX_JSON_INT_DIGITS = 4300
# Budget category ids are lowercase slugs (no controls / money / claim prose).
_CATEGORY_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
# Budget notes/labels reuse findings' full ISO currency↔amount gates
# (``_ALIAS_CURRENCY_CODE_AMOUNT_RE`` / symbol / explicit money) — not a
# ≤3-sep subset — so ``PAIDCad 999`` / ``999usdmonthly`` / ``12EURMonthly`` /
# ``xEUR12`` refuse like merchant aliases while period notes stay intact.
# Regexes stay linear-time (``(?<=\d)(?:[.,]\d{1,2})?…``; no nested
# ``\d+(?:[.,]\d+)*``) so 16 384-digit notes remain < 0.1 s.

SCHEMA_KIND_BUDGET_DOCUMENT = "onlywhen.budget.fixture.v1"
SCHEMA_KIND_TYPED_BUDGET_PATCH = "onlywhen.typed_budget_patch"
SCHEMA_KIND_PROPOSAL_CARD = "onlywhen.proposal_card"
SCHEMA_KIND_ACTIVITY_VIEW = "onlywhen.activity_view"
SCHEMA_KIND_REHEARSAL_RESULT = "onlywhen.budget_rehearsal_result"

# Handoff-authoritative first-flow patch (EUR major units).
HANDOFF_CATEGORY_ID = "subscriptions"
HANDOFF_LIMIT_EUR_BEFORE = Decimal("35.00")
HANDOFF_LIMIT_EUR_AFTER = Decimal("40.00")
HANDOFF_ANNUAL_EUR_BEFORE = Decimal("1200.00")
HANDOFF_ANNUAL_EUR_AFTER = Decimal("1205.00")
HANDOFF_CURRENCY = "EUR"

DEFAULT_BUDGET_BEFORE_RELPATH = "docs/onlywhen/fixtures/budget/budget-before.json"
DEFAULT_BUDGET_AFTER_RELPATH = "docs/onlywhen/fixtures/budget/budget-after.json"
DEFAULT_BUDGET_REHEARSAL_RELPATH = (
    "docs/onlywhen/fixtures/budget/budget-rehearsal-copy.json"
)

# Community approval method shown on proposal cards (display only — does not
# settle approval). Live approve binding is OW-M1-07.
APPROVAL_METHOD_LOCAL_TTY = "local_tty_approve"
KNOWN_APPROVAL_METHODS = frozenset({APPROVAL_METHOD_LOCAL_TTY})

# Activity vocabulary (OW-M1-06 card-open + OW-M1-08 authorize/execute/verify).
# Green verified requires a live Outcome Check seal (threat-model T10) — see
# ``onlywhen_activity.verify_and_seal_budget_activity``. Bare
# ``OutcomeCheckSuccess`` construction is refused.
ACTIVITY_STATE_PROPOSED = "proposed"
ACTIVITY_STATE_CARD_OPENED = "card_opened"
ACTIVITY_STATE_REHEARSED = "rehearsed"
ACTIVITY_STATE_AWAITING_AUTH = "awaiting_auth"
ACTIVITY_STATE_AUTHORIZED = "authorized"
ACTIVITY_STATE_EXECUTING = "executing"
ACTIVITY_STATE_EXECUTED = "executed"
ACTIVITY_STATE_VERIFIED = "verified"
ACTIVITY_STATE_FAILED = "failed"
ACTIVITY_STATE_OUTCOME_UNKNOWN = "outcome_unknown"
ACTIVITY_STATE_REJECTED = "rejected"
ACTIVITY_STATE_EXPIRED = "expired"
ACTIVITY_STATE_REVOKED = "revoked"
ACTIVITY_STATE_CONFLICTED = "conflicted"
ACTIVITY_STATES = frozenset(
    {
        ACTIVITY_STATE_PROPOSED,
        ACTIVITY_STATE_CARD_OPENED,
        ACTIVITY_STATE_REHEARSED,
        ACTIVITY_STATE_AWAITING_AUTH,
        ACTIVITY_STATE_AUTHORIZED,
        ACTIVITY_STATE_EXECUTING,
        ACTIVITY_STATE_EXECUTED,
        ACTIVITY_STATE_VERIFIED,
        ACTIVITY_STATE_FAILED,
        ACTIVITY_STATE_OUTCOME_UNKNOWN,
        ACTIVITY_STATE_REJECTED,
        ACTIVITY_STATE_EXPIRED,
        ACTIVITY_STATE_REVOKED,
        ACTIVITY_STATE_CONFLICTED,
    }
)
# Authorize vs execute vs verify (distinct; green only after live verify).
ACTIVITY_AUTHORIZE_STATES = frozenset(
    {
        ACTIVITY_STATE_AWAITING_AUTH,
        ACTIVITY_STATE_AUTHORIZED,
    }
)
ACTIVITY_EXECUTE_STATES = frozenset(
    {
        ACTIVITY_STATE_EXECUTING,
        ACTIVITY_STATE_EXECUTED,
    }
)
ACTIVITY_VERIFY_STATES = frozenset({ACTIVITY_STATE_VERIFIED})
# Terminal failures only. ``outcome_unknown`` is recoverable (promotion
# recovery may legally move to executed / failed / conflicted) and must not
# be classified as terminal (Astra run20 P3). ``expired`` and ``conflicted``
# describe current evidence and may legally return to ``authorized`` after
# an approval refresh or restored file, so they are not terminal.
ACTIVITY_TERMINAL_FAILURE_STATES = frozenset(
    {
        ACTIVITY_STATE_FAILED,
        ACTIVITY_STATE_REJECTED,
        ACTIVITY_STATE_REVOKED,
    }
)

REHEARSAL_LABEL_NON_AUTHORITATIVE = "non_authoritative_rehearsal"

# Read-only source / expected-after fixtures — never write destinations.
_PROTECTED_BUDGET_RELPATHS: frozenset[str] = frozenset(
    {
        DEFAULT_BUDGET_BEFORE_RELPATH,
        DEFAULT_BUDGET_AFTER_RELPATH,
    }
)

_MAX_STRING_CHARS = 16 * 1024
_MAX_CATEGORIES = 64
_MAX_CARD_FINDINGS = 64
# Bound JSON container nesting before json.loads so deep payloads fail closed
# on every interpreter (CPython 3.14 accepts ~80k levels before RecursionError).
# Legitimate budget documents are shallow (root → categories[] → category ≈ 3).
_MAX_JSON_NESTING_DEPTH = 64
_BUDGET_DOC_FIELDS = frozenset(
    {
        "schema",
        "currency",
        "planned_annual_total_eur",
        "categories",
        "notes",
    }
)
_CATEGORY_FIELDS = frozenset({"id", "label", "limit_eur"})
_PATCH_FIELDS = frozenset(
    {
        "schema_kind",
        "schema_version",
        "category_id",
        "currency",
        "limit_eur_before",
        "limit_eur_after",
        "planned_annual_total_eur_before",
        "planned_annual_total_eur_after",
        "contract_version",
    }
)

def _install_outcome_check_auth() -> tuple[
    Callable[[], object],
    Callable[[object], object],
    Callable[[object], bool],
    Callable[["OutcomeCheckSuccess"], object],
    Callable[..., bool],
]:
    """Mint/verify live Outcome Check tokens and verified-Activity seals (T10).

    Auth metadata lives in per-process closure registries keyed by token/seal
    identity. There are **no** importable shared markers: importing former
    names (``_OUTCOME_SEAL_MARKER``, ``_LIVE_OUTCOME_MARKER``, a seal
    dataclass) cannot forge a live ``OutcomeCheckSuccess`` or a sealed
    ``ActivityView``.

    Live tokens require a one-shot ``live verify grant``.
    ``issue_live_verify_grant`` refuses unless its immediate caller frame
    is the real ``verify_and_seal_budget_activity`` code object in
    ``onlywhen_activity`` (``f_code`` / ``f_globals`` identity — not
    forgeable name or filename strings). That public path places the grant
    call after engine verify + pre-mint dirfd re-check; this helper does
    not re-run verify. Mint helpers with invented digests or out-of-band
    grants cannot register a verified view.

    Same-process residual: a caller that can inspect this function's
    ``__closure__`` cells, forge frames, or otherwise mutate process memory
    can still plant a registry entry — accepted residual.
    """
    import weakref

    # One-shot grants; issuance is call-stack gated (see issue_live_verify_grant).
    live_grants: weakref.WeakKeyDictionary[object, bool] = (
        weakref.WeakKeyDictionary()
    )
    # Live-mint tokens for OutcomeCheckSuccess (OW-M1-08 gate).
    live_tokens: weakref.WeakKeyDictionary[object, bool] = (
        weakref.WeakKeyDictionary()
    )
    # Seal meta: proposal_id, verify_receipt_sha256, contract_version,
    # promote_completed_event_hash, contract_hash, campaign_id, run_id, live.
    SealMeta = tuple[str, str, int, str, str, str, str, bool]
    seal_registry: weakref.WeakKeyDictionary[object, SealMeta] = (
        weakref.WeakKeyDictionary()
    )

    class _LiveVerifyGrant:
        __slots__ = ("__weakref__",)

    class _LiveOutcomeToken:
        __slots__ = ("__weakref__",)

    class _OutcomeCheckSeal:
        __slots__ = ("__weakref__",)

    def issue_live_verify_grant() -> object:
        """Issue a one-shot grant under an unforgeable call-stack gate.

        Refuses unless the immediate caller frame is the real
        ``onlywhen_activity.verify_and_seal_budget_activity`` function:
        ``caller.f_code is expected.__code__`` and
        ``caller.f_globals is expected.__globals__``. Name or filename
        string matching is not used — a spoofed function with the same
        ``co_name`` / path suffix cannot mint a live grant.
        """
        try:
            caller = sys._getframe(1)
        except ValueError as exc:
            raise OnlyWhenBudgetError(
                "live verify grant may only be issued from "
                "verify_and_seal_budget_activity"
            ) from exc
        # Lazy import avoids the onlywhen_activity ↔ onlywhen_budget cycle
        # at module load; identity check is against the live function object.
        from runspecimen import onlywhen_activity as _activity_mod

        expected = _activity_mod.verify_and_seal_budget_activity
        if (
            caller.f_code is not expected.__code__
            or caller.f_globals is not expected.__globals__
        ):
            raise OnlyWhenBudgetError(
                "live verify grant may only be issued from "
                "verify_and_seal_budget_activity"
            )
        grant = _LiveVerifyGrant()
        live_grants[grant] = True
        return grant

    def mint_live_token(grant: object) -> object:
        """Consume a live verify grant into a live OutcomeCheckSuccess token."""
        if grant is None or not isinstance(grant, _LiveVerifyGrant):
            raise OnlyWhenBudgetError(
                "OutcomeCheckSuccess mint requires a live verify grant from "
                "verify_and_seal_budget_activity; invented digests refused"
            )
        try:
            granted = live_grants.pop(grant, None)
        except TypeError:
            granted = None
        if granted is not True:
            raise OnlyWhenBudgetError(
                "OutcomeCheckSuccess mint requires a live verify grant from "
                "verify_and_seal_budget_activity; invented digests refused"
            )
        token = _LiveOutcomeToken()
        live_tokens[token] = True
        return token

    def live_token_valid(token: object) -> bool:
        if token is None or not isinstance(token, _LiveOutcomeToken):
            return False
        try:
            return live_tokens.get(token) is True
        except TypeError:
            return False

    def mint_seal(result: OutcomeCheckSuccess) -> object:
        if not isinstance(result, OutcomeCheckSuccess):
            raise OnlyWhenBudgetError(
                "outcome seal requires an OutcomeCheckSuccess result object"
            )
        if not live_token_valid(getattr(result, "_live_token", None)):
            raise OnlyWhenBudgetError(
                "outcome seal requires a live Outcome Check mint "
                "(verify_and_seal_budget_activity); bare OutcomeCheckSuccess "
                "refused"
            )
        seal = _OutcomeCheckSeal()
        seal_registry[seal] = (
            result.proposal_id,
            result.verify_receipt_sha256,
            result.contract_version,
            result.promote_completed_event_hash,
            result.contract_hash,
            result.campaign_id,
            result.run_id,
            True,  # live mint (rehearsal never seals verified)
        )
        return seal

    def seal_matches(
        seal: object,
        *,
        proposal_id: str,
        contract_version: int,
        verify_receipt_sha256: Optional[str],
        promote_completed_event_hash: Optional[str],
        contract_hash: Optional[str],
        campaign_id: Optional[str],
        run_id: Optional[str],
        require_live: bool = True,
    ) -> bool:
        if seal is None or not isinstance(seal, _OutcomeCheckSeal):
            return False
        try:
            meta = seal_registry.get(seal)
        except TypeError:
            # Non-weakrefable impostors fail closed.
            return False
        if meta is None:
            return False
        (
            sealed_proposal_id,
            sealed_digest,
            sealed_contract_version,
            sealed_promote,
            sealed_contract_hash,
            sealed_campaign_id,
            sealed_run_id,
            sealed_live,
        ) = meta
        if require_live and not sealed_live:
            return False
        return (
            sealed_proposal_id == proposal_id
            and sealed_contract_version == contract_version
            and sealed_digest == verify_receipt_sha256
            and sealed_promote == promote_completed_event_hash
            and sealed_contract_hash == contract_hash
            and sealed_campaign_id == campaign_id
            and sealed_run_id == run_id
        )

    return (
        issue_live_verify_grant,
        mint_live_token,
        live_token_valid,
        mint_seal,
        seal_matches,
    )


(
    _issue_live_verify_grant,
    _mint_live_outcome_token,
    _live_outcome_token_valid,
    _seal_outcome_check_success,
    _outcome_seal_matches,
) = _install_outcome_check_auth()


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
    "APPROVAL_METHOD_LOCAL_TTY",
    "CURRENT_BUDGET_SCHEMA_VERSION",
    "DEFAULT_BUDGET_AFTER_RELPATH",
    "DEFAULT_BUDGET_BEFORE_RELPATH",
    "DEFAULT_BUDGET_REHEARSAL_RELPATH",
    "HANDOFF_ANNUAL_EUR_AFTER",
    "HANDOFF_ANNUAL_EUR_BEFORE",
    "HANDOFF_CATEGORY_ID",
    "HANDOFF_CURRENCY",
    "HANDOFF_LIMIT_EUR_AFTER",
    "HANDOFF_LIMIT_EUR_BEFORE",
    "KNOWN_APPROVAL_METHODS",
    "OnlyWhenBudgetError",
    "ProposalCard",
    "ProposalCardEvidence",
    "REHEARSAL_LABEL_NON_AUTHORITATIVE",
    "RehearsalResult",
    "SCHEMA_KIND_ACTIVITY_VIEW",
    "SCHEMA_KIND_BUDGET_DOCUMENT",
    "SCHEMA_KIND_PROPOSAL_CARD",
    "SCHEMA_KIND_REHEARSAL_RESULT",
    "SCHEMA_KIND_TYPED_BUDGET_PATCH",
    "SUPPORTED_BUDGET_SCHEMA_VERSIONS",
    "TypedBudgetPatch",
    "BudgetCategory",
    "BudgetDocument",
    "ActivityView",
    "activity_state_is_verified",
    "activity_view_from_dict",
    "apply_typed_budget_patch",
    "assert_proposal_matches_patch",
    "budget_documents_financially_equal",
    "build_proposal_card",
    "handoff_subscriptions_limit_patch",
    "load_budget_document_nofollow",
    "open_proposal_card",
    "parse_budget_document",
    "parse_typed_budget_patch",
    "patch_from_proposal",
    "proposal_card_from_dict",
    "rehearse_budget_patch_on_copy",
]


class OnlyWhenBudgetError(RunSpecimenError):
    """Budget proposal / rehearsal refused (fail closed)."""


# Budget notes/labels are a no-evidence surface: refuse money figures and
# forbidden claim skeletons without importing findings free-text scanners.
_BUDGET_CURRENCY_CODE_HINTS = tuple(
    sorted({code.casefold() for code in KNOWN_ISO4217_CODES})
)
_BUDGET_CURRENCY_SYMBOL_HINTS = frozenset("€$£¥₹₩")
_BUDGET_PREFIXED_DOLLAR_ALT = r"(?:US|CA|AU|HK|NZ|S|R|A)\$"
_BUDGET_WORD_CURRENCY_ALT = r"(?:Euros?|Dollars?|Pounds?)"
_BUDGET_PREFIXED_DOLLAR_AMOUNT_RE = re.compile(
    rf"(?:"
    rf"(?<![A-Za-z0-9]){_BUDGET_PREFIXED_DOLLAR_ALT}"
    rf"[^A-Za-z0-9]*\d|"
    rf"(?<=\d)(?:[.,]\d{{1,2}})?[^A-Za-z0-9]*{_BUDGET_PREFIXED_DOLLAR_ALT}"
    rf")",
    re.IGNORECASE,
)
_BUDGET_WORD_CURRENCY_AMOUNT_RE = re.compile(
    rf"(?:"
    rf"(?<![A-Za-z0-9]){_BUDGET_WORD_CURRENCY_ALT}"
    rf"[^A-Za-z0-9]*\d|"
    rf"(?<=\d)(?:[.,]\d{{1,2}})?[^A-Za-z0-9]+{_BUDGET_WORD_CURRENCY_ALT}"
    rf"(?![A-Za-z0-9])|"
    rf"(?<=\d)(?:[.,]\d{{1,2}})?{_BUDGET_WORD_CURRENCY_ALT}"
    rf"(?![A-Za-z0-9])"
    rf")",
    re.IGNORECASE,
)
_BUDGET_WORD_CURRENCY_HINTS = (
    "euro",
    "euros",
    "dollar",
    "dollars",
    "pound",
    "pounds",
)
_BUDGET_ISO_CODES_ALT = "(?:{})".format(
    "|".join(re.escape(code) for code in sorted(KNOWN_ISO4217_CODES))
)
_BUDGET_MONEY_AMOUNT_RE = re.compile(r"(?<=\d)[.,]\d{1,2}")
_BUDGET_CURRENCY_CODE_AMOUNT_RE = re.compile(
    rf"(?:"
    rf"(?<![A-Za-z0-9]){_BUDGET_ISO_CODES_ALT}[^A-Za-z0-9]*\d|"
    rf"(?<=\d)(?:[.,]\d{{1,2}})?[^A-Za-z0-9]*{_BUDGET_ISO_CODES_ALT}"
    rf"(?![A-Za-z0-9])|"
    rf"(?<=\d)(?:[.,]\d{{1,2}})?{_BUDGET_ISO_CODES_ALT}(?=[A-Za-z0-9])|"
    rf"(?<=\d)(?:[.,]\d{{1,2}})?{_BUDGET_ISO_CODES_ALT}(?=\d)|"
    # Letter-prefix + ISO + digit (``PAIDCad 999`` / ``paidusd12``) — notes
    # have no merchant-alias carve-outs, so fail closed on any such surface.
    rf"(?<![A-Za-z0-9])[A-Za-z]+{_BUDGET_ISO_CODES_ALT}[^A-Za-z0-9]*\d"
    rf")",
    re.IGNORECASE,
)
_BUDGET_CURRENCY_SYMBOL_AMOUNT_RE = re.compile(
    r"(?:[€$£¥₹₩][^A-Za-z0-9]{0,3}\d|"
    r"(?<=\d)(?:[.,]\d+)?[^A-Za-z0-9]{0,3}[€$£¥₹₩])"
)
_BUDGET_GLUED_CURRENCY_AMOUNT_RE = re.compile(
    rf"(?:{_BUDGET_ISO_CODES_ALT}\d|\d{_BUDGET_ISO_CODES_ALT})",
    re.IGNORECASE,
)
_BUDGET_BANNED_CLAIM_SKELETONS = (
    "verifiedsavings",
    "verifiedsaving",
    "guaranteedsavings",
    "guaranteedsaving",
    "guaranteesavings",
    "guaranteesaving",
)
_BUDGET_CONTROL_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})


def _budget_claim_skeleton(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    folded = "".join(
        ch for ch in decomposed if unicodedata.category(ch) not in {"Mn", "Me"}
    ).casefold()
    return "".join(ch for ch in folded if ch.isalnum())


def _budget_text_may_contain_money(text: str) -> bool:
    """O(n) prefilter: True only when a money regex could possibly match."""
    if not any(ch.isdigit() for ch in text):
        return False
    if any(ch in _BUDGET_CURRENCY_SYMBOL_HINTS for ch in text):
        return True
    if "." in text or "," in text:
        return True
    lowered = text.casefold()
    for code in _BUDGET_CURRENCY_CODE_HINTS:
        if code in lowered:
            return True
    for word in _BUDGET_WORD_CURRENCY_HINTS:
        if word in lowered:
            return True
    return False


def _budget_visible_text_has_money_surface(text: str) -> bool:
    """True when *text* carries an explicit / currency-adjacent money surface."""
    nfkc = unicodedata.normalize("NFKC", text)
    if any(ch in _BUDGET_CURRENCY_SYMBOL_HINTS for ch in nfkc):
        return True
    if not _budget_text_may_contain_money(nfkc):
        return False
    return (
        _BUDGET_MONEY_AMOUNT_RE.search(nfkc) is not None
        or _BUDGET_CURRENCY_CODE_AMOUNT_RE.search(nfkc) is not None
        or _BUDGET_CURRENCY_SYMBOL_AMOUNT_RE.search(nfkc) is not None
        or _BUDGET_GLUED_CURRENCY_AMOUNT_RE.search(nfkc) is not None
        or _BUDGET_PREFIXED_DOLLAR_AMOUNT_RE.search(nfkc) is not None
        or _BUDGET_WORD_CURRENCY_AMOUNT_RE.search(nfkc) is not None
    )


def _assert_budget_visible_text(text: Any, label: str) -> str:
    """Fail-closed gate for rehearsal document notes / category labels.

    Structural limits + money refusal + forbidden claim skeletons. Budget
    documents have no evidence index, so currency-adjacent / explicit money
    surfaces are refused. Space-separated digit groups without a currency
    marker (``Q4 2026 planning``) are not money. Plain labels such as
    ``Groceries`` / ``Cafés (Lisboa)`` remain accepted.
    """
    value = _require_str(text, label)
    for ch in value:
        if ch == "\x00" or unicodedata.category(ch) in _BUDGET_CONTROL_CATEGORIES:
            raise OnlyWhenBudgetError(
                f"{label} failed user-visible text validation"
            )
    skeleton = _budget_claim_skeleton(value)
    for banned in _BUDGET_BANNED_CLAIM_SKELETONS:
        if banned in skeleton:
            raise OnlyWhenBudgetError(
                f"{label} failed user-visible text validation"
            )
    if _budget_visible_text_has_money_surface(value):
        raise OnlyWhenBudgetError(f"{label} must not contain money figures")
    return value


@dataclass(frozen=True)
class BudgetCategory:
    """One budget category row (id + label + limit).

    ``limit_eur`` is a limit (not a delta): must be finite and >= 0.
    """

    category_id: str
    label: str
    limit_eur: Decimal

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "category_id",
            _require_category_id(self.category_id, "category_id"),
        )
        object.__setattr__(
            self,
            "label",
            _assert_budget_visible_text(self.label, "label"),
        )
        object.__setattr__(
            self,
            "limit_eur",
            _require_limit_or_total_money(self.limit_eur, "limit_eur"),
        )

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.category_id,
            "label": self.label,
            "limit_eur": _decimal_str(self.limit_eur),
        }


@dataclass(frozen=True)
class BudgetDocument:
    """Synthetic budget planning file (fixture schema v1).

    ``planned_annual_total_eur`` is a total (not a delta): must be finite
    and >= 0. Category limits are validated by ``BudgetCategory``.
    """

    schema: str
    currency: str
    planned_annual_total_eur: Decimal
    categories: tuple[BudgetCategory, ...]
    notes: str

    def __post_init__(self) -> None:
        # Same schema/currency gates as parse_budget_document: direct
        # construction must not skip the fixture schema kind check.
        schema = _require_str(self.schema, "schema")
        if schema != SCHEMA_KIND_BUDGET_DOCUMENT:
            raise OnlyWhenBudgetError(
                f"budget.schema must be {SCHEMA_KIND_BUDGET_DOCUMENT!r}; "
                f"got {schema!r}"
            )
        object.__setattr__(self, "schema", schema)
        currency = _require_str(self.currency, "currency")
        if currency != HANDOFF_CURRENCY:
            raise OnlyWhenBudgetError(
                f"first-pack budget currency must be {HANDOFF_CURRENCY!r}; "
                f"got {currency!r}"
            )
        object.__setattr__(self, "currency", currency)
        object.__setattr__(
            self,
            "planned_annual_total_eur",
            _require_limit_or_total_money(
                self.planned_annual_total_eur, "planned_annual_total_eur"
            ),
        )
        object.__setattr__(
            self,
            "notes",
            _assert_budget_visible_text(self.notes, "notes"),
        )
        if not isinstance(self.categories, tuple):
            raise OnlyWhenBudgetError("categories must be a tuple of BudgetCategory")
        if not self.categories:
            raise OnlyWhenBudgetError("budget.categories must be a non-empty array")
        if len(self.categories) > _MAX_CATEGORIES:
            raise OnlyWhenBudgetError("budget.categories exceeds max length")
        seen_ids: set[str] = set()
        for index, cat in enumerate(self.categories):
            if not isinstance(cat, BudgetCategory):
                raise OnlyWhenBudgetError(
                    f"categories[{index}] must be a BudgetCategory"
                )
            if cat.category_id in seen_ids:
                raise OnlyWhenBudgetError(
                    f"duplicate budget category id: {cat.category_id!r}"
                )
            seen_ids.add(cat.category_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "currency": self.currency,
            "planned_annual_total_eur": _decimal_str(self.planned_annual_total_eur),
            "categories": [c.to_dict() for c in self.categories],
            "notes": self.notes,
        }

    def category(self, category_id: str) -> BudgetCategory:
        for cat in self.categories:
            if cat.category_id == category_id:
                return cat
        raise OnlyWhenBudgetError(f"budget category not found: {category_id!r}")


@dataclass(frozen=True)
class TypedBudgetPatch:
    """Exact typed patch for subscriptions limit + planned annual total.

    All money fields are absolute limit / total amounts (not deltas): each
    must be finite and >= 0. There is no signed-delta money field in the
    first pack; if a future field is a genuine delta, document
    ``allow_negative`` at that entry point only.
    """

    schema_version: int
    category_id: str
    currency: str
    limit_eur_before: Decimal
    limit_eur_after: Decimal
    planned_annual_total_eur_before: Decimal
    planned_annual_total_eur_after: Decimal
    contract_version: int

    def __post_init__(self) -> None:
        # Same parser invariants as parse_typed_budget_patch: direct construction
        # must not skip schema / contract / category gates.
        object.__setattr__(
            self,
            "schema_version",
            _require_schema_version(self.schema_version),
        )
        object.__setattr__(
            self,
            "category_id",
            _require_category_id(self.category_id, "category_id"),
        )
        contract_version = _require_int(self.contract_version, "contract_version")
        if contract_version != CURRENT_CONTRACT_VERSION:
            raise OnlyWhenBudgetError(
                f"contract_version must be {CURRENT_CONTRACT_VERSION}"
            )
        object.__setattr__(self, "contract_version", contract_version)
        currency = _require_str(self.currency, "currency").upper()
        if currency != HANDOFF_CURRENCY:
            raise OnlyWhenBudgetError(
                f"first-pack typed patch currency must be {HANDOFF_CURRENCY!r}; "
                f"got {currency!r}"
            )
        object.__setattr__(self, "currency", currency)
        object.__setattr__(
            self,
            "limit_eur_before",
            _require_limit_or_total_money(self.limit_eur_before, "limit_eur_before"),
        )
        object.__setattr__(
            self,
            "limit_eur_after",
            _require_limit_or_total_money(self.limit_eur_after, "limit_eur_after"),
        )
        object.__setattr__(
            self,
            "planned_annual_total_eur_before",
            _require_limit_or_total_money(
                self.planned_annual_total_eur_before,
                "planned_annual_total_eur_before",
            ),
        )
        object.__setattr__(
            self,
            "planned_annual_total_eur_after",
            _require_limit_or_total_money(
                self.planned_annual_total_eur_after,
                "planned_annual_total_eur_after",
            ),
        )
        if (
            self.limit_eur_before == self.limit_eur_after
            and self.planned_annual_total_eur_before
            == self.planned_annual_total_eur_after
        ):
            raise OnlyWhenBudgetError(
                "typed budget patch must change at least one value"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": SCHEMA_KIND_TYPED_BUDGET_PATCH,
            "schema_version": self.schema_version,
            "category_id": self.category_id,
            "currency": self.currency,
            "limit_eur_before": _decimal_str(self.limit_eur_before),
            "limit_eur_after": _decimal_str(self.limit_eur_after),
            "planned_annual_total_eur_before": _decimal_str(
                self.planned_annual_total_eur_before
            ),
            "planned_annual_total_eur_after": _decimal_str(
                self.planned_annual_total_eur_after
            ),
            "contract_version": self.contract_version,
        }

    def canonical_arguments(self) -> dict[str, str]:
        """Proposal.canonical_arguments shape (agent prose cannot replace)."""
        return {
            "category_id": self.category_id,
            "currency": self.currency,
            "limit_eur_before": _decimal_str(self.limit_eur_before),
            "limit_eur_after": _decimal_str(self.limit_eur_after),
            "planned_annual_total_eur_before": _decimal_str(
                self.planned_annual_total_eur_before
            ),
            "planned_annual_total_eur_after": _decimal_str(
                self.planned_annual_total_eur_after
            ),
        }


@dataclass(frozen=True)
class ProposalCardEvidence:
    """Evidence link on a proposal card (finding id + optional digest)."""

    finding_id: str
    content_sha256: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"finding_id": self.finding_id}
        if self.content_sha256 is not None:
            out["content_sha256"] = self.content_sha256
        return out


@dataclass(frozen=True)
class ProposalCard:
    """Exact proposal card fields (F10 / A2). Agent prose cannot replace payload.

    Findings are carried as validated+bound ``Finding`` objects attached only
    by ``build_proposal_card`` / ``proposal_card_from_dict`` (those factories
    run ``finding_from_dict`` then ``finding_from_dict_bound`` /
    ``assert_evidence_bound`` against sealed workspace evidence). Direct
    ``ProposalCard(..., findings=non_empty)`` construction is refused so an
    evidence-unsafe card cannot be produced outside those paths. Display
    prose is **always** derived from template-validated Finding fields —
    never stored or accepted as raw split fields.
    """

    schema_version: int
    proposal_id: str
    proposal_revision: int
    target_path: str
    target_sha256: str
    patch: TypedBudgetPatch
    expires_at_unix: int
    approval_method: str
    operation: str
    rehearsal_authoritative: bool
    contract_version: int
    findings: tuple[Finding, ...] = ()
    # Sealed proposal identity beyond id/revision — open/reconstruction
    # refuse when these diverge from the sealed Proposal revision.
    session_id: str = ""
    input_hashes: tuple[tuple[str, str], ...] = ()
    expected_effects: tuple[str, ...] = ()
    idempotency_key: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "schema_version",
            _require_schema_version(self.schema_version),
        )
        proposal_id = _require_str(self.proposal_id, "proposal_id")
        revision = _require_int(self.proposal_revision, "proposal_revision")
        if revision < 1:
            raise OnlyWhenBudgetError("proposal_revision must be >= 1")
        target_path = _require_relpath(self.target_path, "target_path")
        target_sha = _require_str(self.target_sha256, "target_sha256")
        if len(target_sha) != 64 or any(
            ch not in "0123456789abcdef" for ch in target_sha.lower()
        ):
            raise OnlyWhenBudgetError("target_sha256 must be a 64-char hex digest")
        if not isinstance(self.patch, TypedBudgetPatch):
            raise OnlyWhenBudgetError("patch must be a TypedBudgetPatch")
        # Re-parse so replace()/direct construction cannot retain a patch that
        # skipped schema / contract / category invariants.
        object.__setattr__(
            self, "patch", parse_typed_budget_patch(self.patch.to_dict())
        )
        expires = _require_int(self.expires_at_unix, "expires_at_unix")
        if expires < 0:
            raise OnlyWhenBudgetError("expires_at_unix must be >= 0")
        method = _require_str(self.approval_method, "approval_method")
        if method not in KNOWN_APPROVAL_METHODS:
            raise OnlyWhenBudgetError(
                f"unknown approval_method {method!r}; "
                f"known: {sorted(KNOWN_APPROVAL_METHODS)}"
            )
        operation = _require_str(self.operation, "operation")
        if operation != "budget_limit_patch":
            raise OnlyWhenBudgetError(
                f"proposal card operation must be 'budget_limit_patch'; "
                f"got {operation!r}"
            )
        if type(self.rehearsal_authoritative) is not bool:
            raise OnlyWhenBudgetError("rehearsal_authoritative must be a bool")
        if self.rehearsal_authoritative:
            raise OnlyWhenBudgetError(
                "proposal card rehearsal_authoritative must be False"
            )
        contract_version = _require_int(self.contract_version, "contract_version")
        if contract_version != CURRENT_CONTRACT_VERSION:
            raise OnlyWhenBudgetError(
                f"contract_version must be {CURRENT_CONTRACT_VERSION}"
            )
        session_id = _require_str(self.session_id, "session_id") if self.session_id else ""
        idempotency_key = (
            _require_str(self.idempotency_key, "idempotency_key")
            if self.idempotency_key
            else ""
        )
        if not isinstance(self.input_hashes, tuple):
            raise OnlyWhenBudgetError(
                "input_hashes must be a tuple of (name, sha256) pairs"
            )
        input_hashes: list[tuple[str, str]] = []
        for index, item in enumerate(self.input_hashes):
            if (
                not isinstance(item, tuple)
                or len(item) != 2
                or not isinstance(item[0], str)
                or not isinstance(item[1], str)
            ):
                raise OnlyWhenBudgetError(
                    f"input_hashes[{index}] must be a (name, sha256) pair"
                )
            digest = item[1].lower()
            if len(digest) != 64 or any(
                ch not in "0123456789abcdef" for ch in digest
            ):
                raise OnlyWhenBudgetError(
                    f"input_hashes[{index}] digest must be a 64-char hex digest"
                )
            input_hashes.append((item[0], digest))
        if not isinstance(self.expected_effects, tuple):
            raise OnlyWhenBudgetError("expected_effects must be a tuple of strings")
        for index, effect in enumerate(self.expected_effects):
            if not isinstance(effect, str) or not effect:
                raise OnlyWhenBudgetError(
                    f"expected_effects[{index}] must be a non-empty string"
                )
        if not isinstance(self.findings, tuple):
            raise OnlyWhenBudgetError("findings must be a tuple of Finding objects")
        if len(self.findings) > _MAX_CARD_FINDINGS:
            raise OnlyWhenBudgetError(
                f"findings exceeds max {_MAX_CARD_FINDINGS}"
            )

        # Non-empty findings are factory-only (bound via workspace evidence).
        # Direct construction with findings is refused — use
        # ``build_proposal_card`` / ``proposal_card_from_dict``.
        for index, finding in enumerate(self.findings):
            if not isinstance(finding, Finding):
                raise OnlyWhenBudgetError(
                    f"findings[{index}] must be a Finding (got {type(finding).__name__})"
                )
        if self.findings:
            raise OnlyWhenBudgetError(
                "direct ProposalCard construction with findings is refused; "
                "use build_proposal_card or proposal_card_from_dict "
                "(workspace evidence binding required)"
            )

        object.__setattr__(self, "proposal_id", proposal_id)
        object.__setattr__(self, "proposal_revision", revision)
        object.__setattr__(self, "target_path", target_path)
        object.__setattr__(self, "target_sha256", target_sha.lower())
        object.__setattr__(self, "expires_at_unix", expires)
        object.__setattr__(self, "approval_method", method)
        object.__setattr__(self, "operation", operation)
        object.__setattr__(self, "contract_version", contract_version)
        object.__setattr__(self, "findings", ())
        object.__setattr__(self, "session_id", session_id)
        object.__setattr__(self, "input_hashes", tuple(input_hashes))
        object.__setattr__(self, "expected_effects", tuple(self.expected_effects))
        object.__setattr__(self, "idempotency_key", idempotency_key)

    def evidence(self) -> tuple[ProposalCardEvidence, ...]:
        """Evidence links derived from attached findings (not free-form)."""
        out: list[ProposalCardEvidence] = []
        for finding in self.findings:
            out.append(
                ProposalCardEvidence(
                    finding_id=finding.finding_id,
                    content_sha256=_finding_content_digest(finding),
                )
            )
        return tuple(out)

    def finding_prose_display_lines(self) -> tuple[tuple[str, str], ...]:
        """Display lines derived from template-validated Finding fields."""
        lines_out: list[tuple[str, str]] = []
        for finding in self.findings:
            lines_out.extend(_finding_display_lines(finding))
        return tuple(lines_out)

    def to_dict(self) -> dict[str, Any]:
        prose = self.finding_prose_display_lines()
        return {
            "schema_kind": SCHEMA_KIND_PROPOSAL_CARD,
            "schema_version": self.schema_version,
            "proposal_id": self.proposal_id,
            "proposal_revision": self.proposal_revision,
            "target": {"path": self.target_path, "sha256": self.target_sha256},
            "before_after": {
                "limit_eur": {
                    "before": _decimal_str(self.patch.limit_eur_before),
                    "after": _decimal_str(self.patch.limit_eur_after),
                },
                "planned_annual_total_eur": {
                    "before": _decimal_str(
                        self.patch.planned_annual_total_eur_before
                    ),
                    "after": _decimal_str(self.patch.planned_annual_total_eur_after),
                },
                "category_id": self.patch.category_id,
                "currency": self.patch.currency,
            },
            "evidence": [e.to_dict() for e in self.evidence()],
            "expires_at_unix": self.expires_at_unix,
            "approval_method": self.approval_method,
            "operation": self.operation,
            "rehearsal_authoritative": self.rehearsal_authoritative,
            "findings": [serialize_finding(f) for f in self.findings],
            # Derived only — never accepted as input (see proposal_card_from_dict).
            "finding_prose": [
                {"field": name, "text": text} for name, text in prose
            ],
            "contract_version": self.contract_version,
            "session_id": self.session_id,
            "input_hashes": {name: digest for name, digest in self.input_hashes},
            "expected_effects": list(self.expected_effects),
            "idempotency_key": self.idempotency_key,
        }


_ACTIVITY_VIEW_FIELDS = frozenset(
    {
        "schema_kind",
        "schema_version",
        "proposal_id",
        "state",
        "verified",
        "card_opened",
        "needs_reconciliation",
        "contract_version",
        "contract_hash",
        "campaign_id",
        "run_id",
        "verify_receipt_sha256",
        "promote_completed_event_hash",
    }
)


@dataclass(frozen=True)
class ActivityView:
    """Activity surface: authorize / execute / verify (and terminal failures).

    ``state=verified`` / ``verified=True`` is sealed: construction and
    ``dataclasses.replace`` require a seal minted only from a **live** Outcome
    Check (``onlywhen_activity.verify_and_seal_budget_activity``) via a
    per-process closure registry. Importing module-private names is not
    enough to forge; inventing an ``OutcomeCheckSuccess`` digest cannot
    either (threat-model T10).
    """

    schema_version: int
    proposal_id: str
    state: str
    verified: bool
    card_opened: bool
    contract_version: int
    # OW-M1-08 Outcome Check fields (keep #136; parent ActivityView is minimal).
    needs_reconciliation: bool = False
    contract_hash: Optional[str] = None
    campaign_id: Optional[str] = None
    run_id: Optional[str] = None
    verify_receipt_sha256: Optional[str] = None
    promote_completed_event_hash: Optional[str] = None
    _outcome_seal: Optional[object] = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "schema_version",
            _require_schema_version(self.schema_version),
        )
        proposal_id = _require_str(self.proposal_id, "proposal_id")
        state = _require_str(self.state, "state")
        if state not in ACTIVITY_STATES:
            raise OnlyWhenBudgetError(f"unknown activity state: {state!r}")
        if not isinstance(self.verified, bool):
            raise OnlyWhenBudgetError("verified must be a bool")
        if not isinstance(self.card_opened, bool):
            raise OnlyWhenBudgetError("card_opened must be a bool")
        if not isinstance(self.needs_reconciliation, bool):
            raise OnlyWhenBudgetError("needs_reconciliation must be a bool")
        # Non-verified states must never claim verified.
        if state != ACTIVITY_STATE_VERIFIED and self.verified:
            raise OnlyWhenBudgetError(
                f"activity state {state!r} must not set verified=True"
            )
        if state == ACTIVITY_STATE_VERIFIED and not self.verified:
            raise OnlyWhenBudgetError(
                "verified activity state requires verified=True"
            )
        if state == ACTIVITY_STATE_VERIFIED and self.needs_reconciliation:
            raise OnlyWhenBudgetError(
                "verified Activity must not set needs_reconciliation"
            )
        if (
            state == ACTIVITY_STATE_OUTCOME_UNKNOWN
            and not self.needs_reconciliation
        ):
            raise OnlyWhenBudgetError(
                "outcome_unknown Activity requires needs_reconciliation=True"
            )
        contract_version = _require_int(self.contract_version, "contract_version")
        if contract_version != CURRENT_CONTRACT_VERSION:
            raise OnlyWhenBudgetError(
                f"contract_version must be {CURRENT_CONTRACT_VERSION}"
            )

        contract_hash = self.contract_hash
        if contract_hash is not None:
            contract_hash = _require_sha256_hex(contract_hash, "contract_hash")
        campaign_id = self.campaign_id
        if campaign_id is not None:
            campaign_id = _require_str(campaign_id, "campaign_id")
        run_id = self.run_id
        if run_id is not None:
            run_id = _require_str(run_id, "run_id")
        verify_receipt = self.verify_receipt_sha256
        if verify_receipt is not None:
            verify_receipt = _require_sha256_hex(
                verify_receipt, "verify_receipt_sha256"
            )
        promote_hash = self.promote_completed_event_hash
        if promote_hash is not None:
            promote_hash = _require_sha256_hex(
                promote_hash, "promote_completed_event_hash"
            )

        seal = self._outcome_seal
        if state == ACTIVITY_STATE_VERIFIED:
            if not _outcome_seal_matches(
                seal,
                proposal_id=proposal_id,
                contract_version=contract_version,
                verify_receipt_sha256=verify_receipt,
                promote_completed_event_hash=promote_hash,
                contract_hash=contract_hash,
                campaign_id=campaign_id,
                run_id=run_id,
                require_live=True,
            ):
                raise OnlyWhenBudgetError(
                    "verified Activity requires a sealed live Outcome Check "
                    "from verify_and_seal_budget_activity"
                )
        elif seal is not None:
            raise OnlyWhenBudgetError(
                "non-verified Activity must not carry an outcome seal"
            )

        object.__setattr__(self, "proposal_id", proposal_id)
        object.__setattr__(self, "state", state)
        object.__setattr__(self, "contract_version", contract_version)
        object.__setattr__(self, "contract_hash", contract_hash)
        object.__setattr__(self, "campaign_id", campaign_id)
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "verify_receipt_sha256", verify_receipt)
        object.__setattr__(self, "promote_completed_event_hash", promote_hash)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_kind": SCHEMA_KIND_ACTIVITY_VIEW,
            "schema_version": self.schema_version,
            "proposal_id": self.proposal_id,
            "state": self.state,
            "verified": self.verified,
            "card_opened": self.card_opened,
            "needs_reconciliation": self.needs_reconciliation,
            "contract_version": self.contract_version,
        }
        if self.contract_hash is not None:
            payload["contract_hash"] = self.contract_hash
        if self.campaign_id is not None:
            payload["campaign_id"] = self.campaign_id
        if self.run_id is not None:
            payload["run_id"] = self.run_id
        if self.verify_receipt_sha256 is not None:
            payload["verify_receipt_sha256"] = self.verify_receipt_sha256
        if self.promote_completed_event_hash is not None:
            payload["promote_completed_event_hash"] = (
                self.promote_completed_event_hash
            )
        return payload


def activity_view_from_dict(raw: Mapping[str, Any]) -> ActivityView:
    """Deserialize a non-verified Activity view (exact key allowlist).

    Refuses unknown fields. Refuses ``state=verified`` / ``verified=True`` —
    verified Activity cannot be restored from JSON; only
    ``verify_and_seal_budget_activity`` can mint it.
    """
    if not isinstance(raw, Mapping):
        raise OnlyWhenBudgetError("activity view must be an object")
    unknown = set(raw.keys()) - _ACTIVITY_VIEW_FIELDS
    if unknown:
        raise OnlyWhenBudgetError(
            f"activity view unknown fields: {sorted(unknown)}"
        )
    schema_kind = raw.get("schema_kind")
    if schema_kind is not None and schema_kind != SCHEMA_KIND_ACTIVITY_VIEW:
        raise OnlyWhenBudgetError(
            f"activity view schema_kind must be {SCHEMA_KIND_ACTIVITY_VIEW!r}"
        )
    state = _require_str(raw.get("state"), "state")
    verified = raw.get("verified", False)
    if not isinstance(verified, bool):
        raise OnlyWhenBudgetError("verified must be a bool")
    if state == ACTIVITY_STATE_VERIFIED or verified is True:
        raise OnlyWhenBudgetError(
            "verified Activity cannot be deserialized; requires live Outcome "
            "Check seal from verify_and_seal_budget_activity"
        )
    needs = raw.get("needs_reconciliation", False)
    if not isinstance(needs, bool):
        raise OnlyWhenBudgetError("needs_reconciliation must be a bool")
    card_opened = raw.get("card_opened", False)
    if not isinstance(card_opened, bool):
        raise OnlyWhenBudgetError("card_opened must be a bool")
    return ActivityView(
        schema_version=_require_int(raw.get("schema_version"), "schema_version"),
        proposal_id=_require_str(raw.get("proposal_id"), "proposal_id"),
        state=state,
        verified=False,
        card_opened=card_opened,
        needs_reconciliation=needs,
        contract_version=_require_int(
            raw.get("contract_version"), "contract_version"
        ),
        contract_hash=raw.get("contract_hash"),
        campaign_id=raw.get("campaign_id"),
        run_id=raw.get("run_id"),
        verify_receipt_sha256=raw.get("verify_receipt_sha256"),
        promote_completed_event_hash=raw.get("promote_completed_event_hash"),
    )


@dataclass(frozen=True)
class OutcomeCheckSuccess:
    """Live Outcome Check success (cannot forge with a bare digest or bool).

    Construction requires a live token minted only after
    ``onlywhen_activity.verify_and_seal_budget_activity`` issues a one-shot
    live-verify grant (post engine ``verify`` + pre-mint dirfd re-check).
    Importing this type, calling activity mint helpers, or inventing digests
    cannot mint verified Activity (OW-M1-08 / T10 / Astra P2).
    """

    proposal_id: str
    verify_receipt_sha256: str
    promote_completed_event_hash: str
    contract_hash: str
    campaign_id: str
    run_id: str
    contract_version: int = CURRENT_CONTRACT_VERSION
    _live_token: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not _live_outcome_token_valid(self._live_token):
            raise OnlyWhenBudgetError(
                "OutcomeCheckSuccess can only be minted by a live Outcome "
                "Check (verify_and_seal_budget_activity); bare construction "
                "refused"
            )
        proposal_id = _require_str(self.proposal_id, "proposal_id")
        digest = _require_sha256_hex(
            self.verify_receipt_sha256, "verify_receipt_sha256"
        )
        promote_hash = _require_sha256_hex(
            self.promote_completed_event_hash, "promote_completed_event_hash"
        )
        contract_hash = _require_sha256_hex(self.contract_hash, "contract_hash")
        campaign_id = _require_str(self.campaign_id, "campaign_id")
        run_id = _require_str(self.run_id, "run_id")
        contract_version = _require_int(self.contract_version, "contract_version")
        if contract_version != CURRENT_CONTRACT_VERSION:
            raise OnlyWhenBudgetError(
                f"contract_version must be {CURRENT_CONTRACT_VERSION}"
            )
        object.__setattr__(self, "proposal_id", proposal_id)
        object.__setattr__(self, "verify_receipt_sha256", digest)
        object.__setattr__(self, "promote_completed_event_hash", promote_hash)
        object.__setattr__(self, "contract_hash", contract_hash)
        object.__setattr__(self, "campaign_id", campaign_id)
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "contract_version", contract_version)


@dataclass(frozen=True)
class RehearsalResult:
    """Result of applying a typed patch to an app-owned rehearsal copy only."""

    schema_version: int
    rehearsal_relpath: str
    before_relpath: str
    before_unchanged: bool
    before_sha256: str
    after_document: BudgetDocument
    matches_expected_after: bool
    authoritative: bool
    label: str
    policy_decision: str
    contract_version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": SCHEMA_KIND_REHEARSAL_RESULT,
            "schema_version": self.schema_version,
            "rehearsal_relpath": self.rehearsal_relpath,
            "before_relpath": self.before_relpath,
            "before_unchanged": self.before_unchanged,
            "before_sha256": self.before_sha256,
            "after_document": self.after_document.to_dict(),
            "matches_expected_after": self.matches_expected_after,
            "authoritative": self.authoritative,
            "label": self.label,
            "policy_decision": self.policy_decision,
            "contract_version": self.contract_version,
        }


def _require_sha256_hex(obj: Any, label: str) -> str:
    digest = _require_str(obj, label)
    if len(digest) != 64 or any(
        ch not in "0123456789abcdef" for ch in digest.lower()
    ):
        raise OnlyWhenBudgetError(f"{label} must be a 64-char hex digest")
    return digest.lower()


def _require_str(obj: Any, label: str) -> str:
    if not isinstance(obj, str) or not obj:
        raise OnlyWhenBudgetError(f"{label} must be a non-empty string")
    if "\x00" in obj:
        raise OnlyWhenBudgetError(f"{label} must not contain NUL bytes")
    if len(obj) > _MAX_STRING_CHARS:
        raise OnlyWhenBudgetError(
            f"{label} exceeds max length {_MAX_STRING_CHARS} characters"
        )
    return obj


def _require_category_id(obj: Any, label: str = "category_id") -> str:
    """Fail-closed slug for budget category ids (no controls / money / claims).

    Money surfaces match finding-id strictness: explicit ``\\d+[.,]\\d{2}``,
    currency-adjacent digits, and currency codes glued to digits even inside
    a longer token (``savedeur999`` / ``saved-999eurx``).
    """
    value = _require_str(obj, label)
    for ch in value:
        if unicodedata.category(ch).startswith("C"):
            raise OnlyWhenBudgetError(f"{label} contains disallowed characters")
    if not _CATEGORY_ID_RE.fullmatch(value):
        raise OnlyWhenBudgetError(
            f"{label} must be a lowercase slug "
            r"[a-z][a-z0-9_-]{0,63}"
        )
    if (
        _BUDGET_MONEY_AMOUNT_RE.search(value) is not None
        or _BUDGET_CURRENCY_CODE_AMOUNT_RE.search(value) is not None
        or _BUDGET_CURRENCY_SYMBOL_AMOUNT_RE.search(value) is not None
        or _BUDGET_GLUED_CURRENCY_AMOUNT_RE.search(value) is not None
        or _budget_visible_text_has_money_surface(value)
    ):
        raise OnlyWhenBudgetError(f"{label} must not contain money figures")
    # Category ids are slugs; reuse the notes/labels structural + claim gate
    # without allowing free-text finding prose helpers back into budget.
    skeleton = _budget_claim_skeleton(value)
    for banned in _BUDGET_BANNED_CLAIM_SKELETONS:
        if banned in skeleton:
            raise OnlyWhenBudgetError(
                f"{label} failed user-visible text validation"
            )
    return value


def _require_int(obj: Any, label: str) -> int:
    if isinstance(obj, bool) or not isinstance(obj, int):
        raise OnlyWhenBudgetError(f"{label} must be a JSON integer")
    return obj


# Unix time bounds: reject negatives and absurdly large clocks (fail closed).
_MIN_UNIX_CLOCK = 0
_MAX_UNIX_CLOCK = 4_102_444_800  # 2100-01-01 UTC


def _require_unix_clock(value: Any, label: str = "now_unix") -> int:
    """Require a finite non-negative unix clock integer (fail closed).

    Exact ``int`` only: ``bool`` and ``IntEnum`` are refused because
    ``type(value) is int`` is false for those subclasses.
    """
    if type(value) is not int:
        raise OnlyWhenBudgetError(
            f"{label} must be a finite non-negative JSON integer"
        )
    if value < _MIN_UNIX_CLOCK or value > _MAX_UNIX_CLOCK:
        raise OnlyWhenBudgetError(
            f"{label} out of accepted unix range "
            f"[{_MIN_UNIX_CLOCK}, {_MAX_UNIX_CLOCK}]: {value}"
        )
    return value


def _wall_clock_unix() -> int:
    """Wall-clock unix seconds for open_proposal_card default now."""
    import time

    return int(time.time())


def _require_schema_version(schema_version: int) -> int:
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise OnlyWhenBudgetError("schema_version must be a JSON integer")
    if schema_version not in SUPPORTED_BUDGET_SCHEMA_VERSIONS:
        raise OnlyWhenBudgetError(
            f"unsupported budget schema_version: {schema_version}"
        )
    return schema_version


def _reject_unknown(obj: Mapping[str, Any], allowed: set[str], label: str) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise OnlyWhenBudgetError(
            f"{label} contains unknown field(s): {', '.join(unknown)}"
        )


def _decimal_str(value: Decimal) -> str:
    quantized = _require_limit_or_total_money(value, "money")
    return f"{quantized:.2f}"


def _assert_finite_money(value: Decimal, label: str) -> Decimal:
    """Refuse every non-finite Decimal (NaN, sNaN, ±Infinity). Fail closed."""
    if not isinstance(value, Decimal):
        raise OnlyWhenBudgetError(f"{label} must be a Decimal money value")
    # is_finite() is False for NaN / sNaN / ±Infinity; check before quantize
    # because Decimal('NaN').quantize(...) quietly returns NaN.
    if not value.is_finite():
        raise OnlyWhenBudgetError(
            f"{label} must be a finite money amount (non-finite refused)"
        )
    return value


def _quantize_money(value: Decimal) -> Decimal:
    _assert_finite_money(value, "money")
    try:
        quantized = value.quantize(Decimal("0.01"))
    except (InvalidOperation, AttributeError) as exc:
        # Amount-free: do not echo the refused Decimal (may be huge).
        raise OnlyWhenBudgetError("invalid money value") from exc
    # Defense in depth: quantize must not reintroduce non-finites.
    quantized = _assert_finite_money(quantized, "money")
    # Exact-cent gate: refuse sub-cent inputs that would otherwise round
    # (e.g. 40.004 displaying as 40.00 while applying a different value).
    if value != quantized:
        raise OnlyWhenBudgetError(
            "money must be an exact cent amount (sub-cent refused)"
        )
    return quantized


def _require_limit_or_total_money(obj: Any, label: str) -> Decimal:
    """Validate a limit or total money amount: finite Decimal, quantized, >= 0.

    First-pack money fields are limits / totals, never signed deltas. Negatives
    are refused here. If a future field is a genuine delta, add a dedicated
    helper that documents ``allow_negative`` rather than widening this gate.
    """
    return _require_money(obj, label, allow_negative=False)


def _require_money(
    obj: Any, label: str, *, allow_negative: bool = False
) -> Decimal:
    """Parse/normalize money; refuse non-finite Decimals fail-closed.

    ``allow_negative`` defaults False (limits / totals). Pass True only for a
    field that genuinely represents a signed delta, and document that field.
    """
    if isinstance(obj, bool):
        raise OnlyWhenBudgetError(f"{label} must be a decimal money string")
    try:
        if isinstance(obj, Decimal):
            quantized = _quantize_money(obj)
        elif isinstance(obj, int):
            # Accept int majors (e.g. 35) but refuse bool (handled above).
            quantized = _quantize_money(Decimal(obj))
        elif isinstance(obj, str):
            text = _require_str(obj, label)
            try:
                quantized = _quantize_money(Decimal(text))
            except OnlyWhenBudgetError:
                # Preserve exact-cent / non-finite messages (do not wrap).
                raise
            except InvalidOperation as exc:
                # Amount-free: do not echo the refused money token.
                raise OnlyWhenBudgetError(f"invalid {label}") from exc
        else:
            raise OnlyWhenBudgetError(f"{label} must be a decimal money string")
    except OnlyWhenBudgetError:
        raise
    if not allow_negative and quantized < 0:
        raise OnlyWhenBudgetError(f"{label} must be >= 0 (limit/total)")
    # Match findings `_require_money_amount`: Decimal("-0.00") == 0 but is
    # signed; refuse and normalize unsigned zero to 0.00.
    if quantized == 0 and quantized.is_signed():
        raise OnlyWhenBudgetError(f"{label} must not be signed zero")
    if quantized == 0:
        return Decimal("0.00")
    return quantized


def _require_relpath(path_str: Any, label: str) -> str:
    try:
        return validate_onlywhen_relpath(
            _require_str(path_str, label), label=label
        )
    except (OnlyWhenSchemaError, PathEscapeError) as exc:
        # Amount-free: path validators may echo untrusted filenames that
        # embed monetary digit runs (``invoice_EUR999.00.csv``).
        safe = _redact_diagnostic_money_literals(str(exc))
        raise OnlyWhenBudgetError(f"invalid {label}: {safe}") from None


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _finding_content_digest(finding: Finding) -> str:
    payload = serialize_finding(finding)
    return _sha256_hex(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )


def _finding_display_lines(finding: Finding) -> tuple[tuple[str, str], ...]:
    """Derive card display lines from template-validated Finding fields only.

    Merchant aliases and other evidence free text stay on evidence rows and
    are never copied into these surfaces.
    """
    if not isinstance(finding, Finding):
        raise OnlyWhenBudgetError("finding must be a Finding")
    out: list[tuple[str, str]] = [
        ("finding_id", finding.finding_id),
        ("kind", finding.kind),
        ("certainty", finding.certainty),
        ("title", finding.title),
        ("summary", finding.summary),
        ("expression", finding.calculation.expression),
    ]
    for index, step in enumerate(finding.calculation.steps):
        out.append((f"steps[{index}].label", step.label))
    for label in finding.labels:
        out.append(("label", label))
    return tuple(out)


def _budget_json_bytes(payload: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(
            dict(payload), indent=2, sort_keys=False, separators=(",", ": ")
        )
        + "\n"
    ).encode("utf-8")


def _patch_from_before_after(
    before_after: Mapping[str, Any],
    *,
    contract_version: int,
) -> TypedBudgetPatch:
    """Build a typed patch from a card ``before_after`` object."""
    _reject_unknown(
        before_after,
        {
            "limit_eur",
            "planned_annual_total_eur",
            "category_id",
            "currency",
        },
        "before_after",
    )
    limit = before_after.get("limit_eur")
    annual = before_after.get("planned_annual_total_eur")
    if not isinstance(limit, Mapping) or not isinstance(annual, Mapping):
        raise OnlyWhenBudgetError("before_after limit/annual must be objects")
    _reject_unknown(limit, {"before", "after"}, "before_after.limit_eur")
    _reject_unknown(
        annual, {"before", "after"}, "before_after.planned_annual_total_eur"
    )
    if "currency" not in before_after:
        raise OnlyWhenBudgetError(
            "before_after.currency is required "
            f"(first pack requires {HANDOFF_CURRENCY!r}; no silent default)"
        )
    return parse_typed_budget_patch(
        {
            "schema_kind": SCHEMA_KIND_TYPED_BUDGET_PATCH,
            "schema_version": CURRENT_BUDGET_SCHEMA_VERSION,
            "category_id": before_after.get("category_id"),
            "currency": before_after.get("currency"),
            "limit_eur_before": limit.get("before"),
            "limit_eur_after": limit.get("after"),
            "planned_annual_total_eur_before": annual.get("before"),
            "planned_annual_total_eur_after": annual.get("after"),
            "contract_version": contract_version,
        }
    )


def _assert_card_evidence_digests(
    findings: Sequence[Finding],
    evidence_raw: Any,
) -> None:
    """Require card ``evidence`` digests to match attached findings."""
    if not isinstance(evidence_raw, list):
        raise OnlyWhenBudgetError("evidence must be an array")
    expected = [
        {
            "finding_id": finding.finding_id,
            "content_sha256": _finding_content_digest(finding),
        }
        for finding in findings
    ]
    if len(evidence_raw) != len(expected):
        raise OnlyWhenBudgetError(
            "evidence length must match attached findings "
            f"(got {len(evidence_raw)}, expected {len(expected)})"
        )
    actual: list[dict[str, str]] = []
    for index, item in enumerate(evidence_raw):
        if not isinstance(item, Mapping):
            raise OnlyWhenBudgetError(f"evidence[{index}] must be an object")
        _reject_unknown(item, {"finding_id", "content_sha256"}, f"evidence[{index}]")
        finding_id = _require_str(item.get("finding_id"), f"evidence[{index}].finding_id")
        digest = _require_str(
            item.get("content_sha256"), f"evidence[{index}].content_sha256"
        )
        if len(digest) != 64 or any(
            ch not in "0123456789abcdef" for ch in digest.lower()
        ):
            raise OnlyWhenBudgetError(
                f"evidence[{index}].content_sha256 must be a 64-char hex digest"
            )
        actual.append(
            {"finding_id": finding_id, "content_sha256": digest.lower()}
        )
    if actual != expected:
        raise OnlyWhenBudgetError(
            "evidence digests must match attached findings "
            "(stale or fabricated reconstruction refused)"
        )


_BIND_AMOUNT_LEAK = re.compile(
    r"cited\s+[+-]?(?:\d+(?:\.\d+)?|\.\d+)\s*!=\s*"
    r"actual\s+[+-]?(?:\d+(?:\.\d+)?|\.\d+)",
    re.IGNORECASE,
)
# Exact-cent / European comma-decimal literals including glued ISO codes
# (``12.00EUR`` / ``EUR12.00`` / ``12,00`` / ``12,00EUR`` / ``EUR12,00``).
_BIND_CENT_LITERAL = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z]{3})?[+-]?\d+[.,]\d{2}(?:[A-Za-z]{3})?(?!\d)"
)
# Untrusted row_id / key quotes in Finding bind errors (may embed money
# tokens such as ``item_EUR999,00`` that the cent-literal regex misses when
# an underscore abuts the ISO code). Support backslash-escaped quotes so
# ``row_id 'item_\'_EUR999,00'`` redacts through the closing quote.
_BIND_ROW_ID_QUOTED = re.compile(
    r"((?:row_id|key)\s+)(?P<q>['\"])(?P<val>(?:\\.|(?!(?P=q)).)*)(?P=q)",
    re.IGNORECASE,
)


# Path / header diagnostics: treat underscore as a boundary so
# ``invoice_EUR999.00.csv`` redacts (bind-error cent literal keeps ``_`` as
# non-boundary so quoted row_id redaction owns ``item_EUR999,00``).
# Also cover integer / single-fraction forms (``EUR999`` / ``EUR999.5``),
# letter-glued ISO+digits (``invoiceEUR999.00``), letter-glued integer +
# separator + ISO (``invoice_a999_USD.csv`` / ``invoice_Q999_EUR.csv`` /
# ``invoice_q999.USD.csv`` — separators include ``.``), and currency-symbol
# forms (``invoice_q999€_final.csv`` / ``€999``).
#
# Implemented as a strict O(n) scan — a prior multi-alternative
# ``\d+…[A-Za-z]{3}`` regex was quadratic on long unresolved keys such as
# ``a`` + digits (backtracking at every digit start when the ISO suffix
# never appears).
_DIAGNOSTIC_CURRENCY_SYMBOLS = frozenset("€$£¥₹₩")
_DIAGNOSTIC_CURRENCY_SYMBOL_CLASS = r"€$£¥₹₩"


def _diagnostic_is_ascii_alpha(ch: str) -> bool:
    return ("A" <= ch <= "Z") or ("a" <= ch <= "z")


def _diagnostic_is_ascii_alnum(ch: str) -> bool:
    return ch.isdigit() or _diagnostic_is_ascii_alpha(ch)


def _diagnostic_scan_digit_run(text: str, start: int) -> int:
    """Return end index of a digit run starting at *start* (start if none)."""
    i = start
    n = len(text)
    while i < n and text[i].isdigit():
        i += 1
    return i


def _diagnostic_scan_amount_number(text: str, start: int) -> int:
    """Scan ``digits`` / ``digits[.,]digits`` from *start*; return end index."""
    n = len(text)
    if start >= n or not text[start].isdigit():
        return start
    end = _diagnostic_scan_digit_run(text, start)
    if end < n and text[end] in ".,":
        frac = _diagnostic_scan_digit_run(text, end + 1)
        if frac > end + 1:
            return frac
    return end


def _diagnostic_scan_iso_prefix(text: str, pos: int) -> int:
    """If ``text[pos:pos+3]`` is an ASCII ISO-like code, return pos+3 else pos."""
    if pos + 3 > len(text):
        return pos
    a, b, c = text[pos], text[pos + 1], text[pos + 2]
    if (
        _diagnostic_is_ascii_alpha(a)
        and _diagnostic_is_ascii_alpha(b)
        and _diagnostic_is_ascii_alpha(c)
    ):
        return pos + 3
    return pos


def _redact_diagnostic_money_literals(text: str) -> str:
    """Replace cent / glued-ISO / currency-symbol money literals in diagnostics.

    Strictly linear in ``len(text)``: one left-to-right scan marks money
    spans, then a second pass emits ``<amount>`` replacements. Long
    unresolved evidence keys (``a`` + thousands of digits) must stay O(n).
    """
    original = str(text)
    n = len(original)
    if n == 0:
        return original

    redact = [False] * n

    def mark(lo: int, hi: int) -> None:
        if hi <= lo:
            return
        for j in range(lo, hi):
            redact[j] = True

    i = 0
    while i < n:
        ch = original[i]

        # Currency symbol + optional space + number.
        if ch in _DIAGNOSTIC_CURRENCY_SYMBOLS:
            j = i + 1
            while j < n and original[j] in " \t":
                j += 1
            num_end = _diagnostic_scan_amount_number(original, j)
            if num_end > j:
                mark(i, num_end)
                i = num_end
                continue
            # Bare currency alone must stay (``€total``).
            i += 1
            continue

        # Number + optional space + currency symbol.
        if ch.isdigit():
            num_end = _diagnostic_scan_amount_number(original, i)
            j = num_end
            while j < n and original[j] in " \t":
                j += 1
            if j < n and original[j] in _DIAGNOSTIC_CURRENCY_SYMBOLS:
                mark(i, j + 1)
                i = j + 1
                continue

            # Optional ISO suffix glued to the number (``999EUR`` / ``12.00EUR``).
            iso_end = _diagnostic_scan_iso_prefix(original, num_end)
            if iso_end > num_end and (
                iso_end >= n or not _diagnostic_is_ascii_alnum(original[iso_end])
            ):
                left_ok = i == 0 or not _diagnostic_is_ascii_alnum(original[i - 1])
                # Also allow letter-glued majors only when ISO owns the amount
                # (``invoiceEUR999`` handled via ISO-prefix path below).
                if left_ok:
                    mark(i, iso_end)
                    i = iso_end
                    continue

            # Boundary-isolated number (optional sign already consumed as
            # non-alnum left). Matches prior ``(?<![A-Za-z0-9])…\d+…`` alt so
            # ``amount-39.csv`` / ``…-2026.csv`` redact.
            left_boundary = i == 0 or not _diagnostic_is_ascii_alnum(
                original[i - 1]
            )
            right_boundary = num_end >= n or not original[num_end].isdigit()
            if left_boundary and right_boundary:
                # Optional leading ``+`` / ``-`` already outside the digit run.
                mark(i, num_end)
                i = num_end
                continue

            # No money span from this digit — advance past the whole run so
            # ``a``+digits never retries at each digit (O(n) not O(n²)).
            i = num_end if num_end > i else i + 1
            continue

        # ISO code + number (``EUR999`` / ``EUR999.00``), including letter-
        # glued hosts (``invoiceEUR999.00``).
        if _diagnostic_is_ascii_alpha(ch):
            iso_end = _diagnostic_scan_iso_prefix(original, i)
            if iso_end > i:
                num_end = _diagnostic_scan_amount_number(original, iso_end)
                if num_end > iso_end:
                    mark(i, num_end)
                    i = num_end
                    continue

            # Letter + digits + optional decimal + separators + ISO
            # (``a999_USD`` / ``q999.USD`` / ``q999€``).
            if i + 1 < n and original[i + 1].isdigit():
                left_ok = i == 0 or not _diagnostic_is_ascii_alnum(original[i - 1])
                if left_ok:
                    num_end = _diagnostic_scan_amount_number(original, i + 1)
                    # Currency symbol immediately / after spaces.
                    j = num_end
                    while j < n and original[j] in " \t":
                        j += 1
                    if j < n and original[j] in _DIAGNOSTIC_CURRENCY_SYMBOLS:
                        mark(i, j + 1)
                        i = j + 1
                        continue
                    # Any non-alnum separators then ISO3 (``q999.USD`` /
                    # ``q999(USD)`` / ``q999+USD`` / ``q999/USD`` /
                    # ``q999=USD`` / ``q999:USD``). Letter-glued majors
                    # without an ISO cue stay unmarked so ``a``+digits
                    # unresolved keys remain O(n) no-ops.
                    k = num_end
                    while k < n and not _diagnostic_is_ascii_alnum(original[k]):
                        k += 1
                    iso2 = _diagnostic_scan_iso_prefix(original, k)
                    if iso2 > k and (
                        iso2 >= n or not _diagnostic_is_ascii_alnum(original[iso2])
                    ):
                        mark(i, iso2)
                        i = iso2
                        continue
            i += 1
            continue

        # Optional signed amount: ``+`` / ``-`` before digits at a boundary.
        if ch in "+-" and i + 1 < n and original[i + 1].isdigit():
            left_ok = i == 0 or not _diagnostic_is_ascii_alnum(original[i - 1])
            if left_ok:
                num_end = _diagnostic_scan_amount_number(original, i + 1)
                iso_end = _diagnostic_scan_iso_prefix(original, num_end)
                if iso_end > num_end and (
                    iso_end >= n or not _diagnostic_is_ascii_alnum(original[iso_end])
                ):
                    mark(i, iso_end)
                    i = iso_end
                    continue
                mark(i, num_end)
                i = num_end
                continue

        i += 1

    if not any(redact):
        # Nothing marked. Bare currency cues alone must not rewrite the
        # string (``€total`` stays); only digit-bearing money spans redact.
        return original

    # Emit redacted text; consecutive marked spans collapse to one ``<amount>``.
    pieces: list[str] = []
    i = 0
    while i < n:
        if redact[i]:
            j = i
            while j < n and redact[j]:
                j += 1
            pieces.append("<amount>")
            i = j
            continue
        pieces.append(original[i])
        i += 1

    redacted = "".join(pieces)
    # Defense in depth: if digits remain after a money-shaped redaction,
    # collapse leftover digit runs and strip leftover currency symbols.
    if any(ch.isdigit() for ch in redacted):
        out: list[str] = []
        i = 0
        m = len(redacted)
        while i < m:
            ch = redacted[i]
            if ch in _DIAGNOSTIC_CURRENCY_SYMBOLS:
                i += 1
                continue
            if ch.isdigit():
                end = _diagnostic_scan_amount_number(redacted, i)
                out.append("<amount>")
                i = end
                continue
            out.append(ch)
            i += 1
        redacted = "".join(out)
    return redacted


def _sanitize_evidence_bind_error(message: str) -> str:
    """Omit concrete money amounts from evidence-bind errors (P2-A / P3-1).

    Also redacts quoted ``row_id`` / ``key`` payloads — untrusted citation ids
    must not disclose monetary literals in binding diagnostics.
    """
    text = str(message)
    text = _BIND_AMOUNT_LEAK.sub("cited amount != actual amount", text)
    # Defense in depth: strip cent / comma-decimal literals + glued ISO codes.
    text = _BIND_CENT_LITERAL.sub("<amount>", text)
    text = _BIND_ROW_ID_QUOTED.sub(r"\1\g<q><redacted>\g<q>", text)
    return text


def _amount_free_findings_validator_error(label: str) -> OnlyWhenBudgetError:
    """Budget wrapper for finding validators without echoing inner text.

    ``OnlyWhenFindingError`` messages may include arithmetic amounts
    (``got 12.00 != 1.00``). Callers must raise the returned error *outside*
    the ``except`` body so ``__cause__`` / ``__context__`` stay ``None``.
    """
    return OnlyWhenBudgetError(label)


def _budget_error_without_chain(message: str) -> OnlyWhenBudgetError:
    """Build a budget error that callers raise *outside* an ``except`` body.

    ``raise … from None`` suppresses display but still retains ``__context__``.
    Raising outside the handler keeps ``__cause__`` / ``__context__`` ``None``
    so absolute paths and amount-bearing inner messages cannot leak via the
    exception chain.
    """
    return OnlyWhenBudgetError(message)


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """``object_pairs_hook`` that refuses duplicate JSON object keys."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise OnlyWhenBudgetError(f"duplicate JSON field: {key!r}")
        result[key] = value
    return result


def _json_parse_int_refuse_signed_zero(token: str) -> int:
    """``json.loads`` parse_int hook: refuse ``-0`` and oversized integers.

    Digit length is checked **before** ``int()`` so raised
    ``sys.set_int_max_str_digits`` / unlimited conversion cannot accept a
    multi-thousand-digit token. Errors are amount-free (token not echoed).
    """
    if token == "-0":
        raise OnlyWhenBudgetError("JSON number must not be signed zero")
    body = token[1:] if token.startswith("-") else token
    if not body.isdigit() or len(body) > _MAX_JSON_INT_DIGITS:
        raise OnlyWhenBudgetError("JSON integer exceeds conversion limits")
    try:
        return int(token)
    except ValueError as exc:
        # Defense in depth if the runtime still refuses conversion.
        raise OnlyWhenBudgetError("JSON integer exceeds conversion limits") from exc


def _json_parse_float_refuse_signed_zero(token: str) -> float:
    """``json.loads`` parse_float hook: refuse signed-zero float tokens."""
    try:
        value = Decimal(token)
    except (InvalidOperation, ValueError) as exc:
        # Amount-free: do not echo the refused numeric token.
        raise OnlyWhenBudgetError("invalid JSON number token") from exc
    if value == 0 and (token.startswith("-") or value.is_signed()):
        raise OnlyWhenBudgetError("JSON number must not be signed zero")
    return float(token)


def _assert_budget_json_nesting_within_limit(text: str) -> None:
    """Refuse JSON whose ``{`` / ``[`` container nesting exceeds the max depth.

    Linear scan over ``text``. Characters inside JSON string literals (with
    standard ``\\`` / ``\"`` escapes) do not affect depth, so notes that
    contain many ``[`` / ``{`` glyphs stay accepted.
    """
    if not isinstance(text, str):
        raise OnlyWhenBudgetError("budget JSON must be a string")
    depth = 0
    in_string = False
    escape = False
    for ch in text:
        if in_string:
            if escape:
                escape = False
                continue
            if ch == "\\":
                escape = True
                continue
            if ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
            continue
        if ch == "{" or ch == "[":
            depth += 1
            if depth > _MAX_JSON_NESTING_DEPTH:
                raise OnlyWhenBudgetError(
                    "budget JSON parse failed: nesting too deep"
                )
        elif ch == "}" or ch == "]":
            if depth > 0:
                depth -= 1


def _loads_budget_json(text: str) -> Any:
    """Parse budget JSON; refuse duplicate keys and signed-zero number tokens.

    Enforce an interpreter-independent container nesting limit before
    ``json.loads``. Deeply nested payloads can still raise ``RecursionError``
    from the decoder on some runtimes; map that to a typed budget error so
    callers never see a raw traceback.
    """
    _assert_budget_json_nesting_within_limit(text)
    try:
        return json.loads(
            text,
            object_pairs_hook=_object_without_duplicate_keys,
            parse_int=_json_parse_int_refuse_signed_zero,
            parse_float=_json_parse_float_refuse_signed_zero,
        )
    except RecursionError as exc:
        raise OnlyWhenBudgetError(
            "budget JSON parse failed: nesting too deep"
        ) from exc


def _operator_selected_evidence_bindings(proposal: Proposal) -> dict[str, str]:
    """Resolve sealed ``evidence_hashes`` to loadable relpath → digest map."""
    if not isinstance(proposal, Proposal):
        raise OnlyWhenBudgetError("proposal must be a Proposal")
    default_name = PurePosixPath(DEFAULT_NOVEMBER_CHARGES_RELPATH).name
    bindings: dict[str, str] = {}
    for key, digest in proposal.evidence_hashes.items():
        if not isinstance(key, str) or not key:
            raise OnlyWhenBudgetError(
                "evidence_hashes keys must be non-empty strings"
            )
        if not isinstance(digest, str) or not digest:
            safe_key = _redact_diagnostic_money_literals(key)
            raise OnlyWhenBudgetError(
                f"evidence_hashes[{safe_key!r}] must be a non-empty "
                "sha256 hex digest"
            )
        digest_l = digest.lower()
        if len(digest_l) != 64 or any(
            ch not in "0123456789abcdef" for ch in digest_l
        ):
            safe_key = _redact_diagnostic_money_literals(key)
            raise OnlyWhenBudgetError(
                f"evidence_hashes[{safe_key!r}] must be a 64-char hex digest"
            )
        if "/" in key:
            source = _require_relpath(key, "evidence_hashes")
        elif key == default_name:
            source = DEFAULT_NOVEMBER_CHARGES_RELPATH
        else:
            safe_key = _redact_diagnostic_money_literals(key)
            raise OnlyWhenBudgetError(
                f"evidence_hashes key {safe_key!r} is not a resolvable "
                "operator-selected evidence source"
            )
        prior = bindings.get(source)
        if prior is not None and prior != digest_l:
            safe_source = _redact_diagnostic_money_literals(source)
            raise OnlyWhenBudgetError(
                "conflicting evidence_hashes digests for source "
                f"{safe_source!r}"
            )
        bindings[source] = digest_l
    return bindings


def _operator_selected_evidence_sources(proposal: Proposal) -> frozenset[str]:
    """Resolve sealed proposal ``evidence_hashes`` keys to loadable relpaths."""
    return frozenset(_operator_selected_evidence_bindings(proposal))


def _assert_finding_sources_operator_selected(
    findings: Sequence[Finding],
    allowed_sources: Collection[str],
) -> None:
    """Refuse citations that name a source outside the operator allowlist."""
    allowed = frozenset(allowed_sources)
    for index, finding in enumerate(findings):
        for cite in finding.evidence:
            if cite.source_relpath not in allowed:
                # Amount-free: redact money literals that may appear in the
                # untrusted source_relpath (e.g. ``invoice_EUR999.00.csv``).
                safe_path = _redact_diagnostic_money_literals(
                    cite.source_relpath
                )
                raise OnlyWhenBudgetError(
                    f"findings[{index}] evidence source "
                    f"{safe_path!r} is not operator-selected"
                )


def _evidence_year_month(date_str: str) -> Optional[str]:
    """Return ``YYYY-MM`` when *date_str* is an ISO calendar date, else None."""
    text = str(date_str)
    if len(text) < 7 or text[4] != "-":
        return None
    year = text[0:4]
    month = text[5:7]
    if not (year.isdigit() and month.isdigit()):
        return None
    return f"{year}-{month}"


def _finding_requires_complete_month(finding: Finding) -> bool:
    """True for observed amount-bearing totals (typed kind+certainty only).

    Never parses finding_id / title / summary free text for this decision.
    """
    if finding.amount is None:
        return False
    if finding.certainty != CERTAINTY_OBSERVED:
        return False
    return finding.kind in {
        FINDING_KIND_MONTHLY_TOTAL,
        FINDING_KIND_MERCHANT_OBSERVATION,
    }


def _assert_monthly_observed_total_cites_complete_month(
    finding: Finding,
    evidence_index: Mapping[str, Any],
    *,
    finding_index: int,
) -> None:
    """Refuse observed totals that omit same-month index rows.

    Gates on typed ``kind`` / ``certainty`` / ``amount`` only. The claimed
    period is the single shared evidence year-month — never parsed from the
    finding ID or rendered prose.
    """
    if not _finding_requires_complete_month(finding):
        return
    cited_months: set[str] = set()
    cited_sources: set[str] = set()
    cited_ids: set[str] = set()
    for cite in finding.evidence:
        month = _evidence_year_month(cite.date)
        if month is None:
            raise OnlyWhenBudgetError(
                f"findings[{finding_index}] observed total requires "
                "ISO calendar evidence dates"
            )
        cited_months.add(month)
        cited_sources.add(cite.source_relpath)
        cited_ids.add(cite.row_id)
    if len(cited_months) != 1:
        raise OnlyWhenBudgetError(
            f"findings[{finding_index}] observed total requires one "
            "shared evidence year-month"
        )
    month = next(iter(cited_months))
    expected_ids: set[str] = set()
    for row_id, raw in evidence_index.items():
        date = getattr(raw, "date", None)
        source = getattr(raw, "source_relpath", None)
        if source not in cited_sources:
            continue
        if _evidence_year_month(str(date) if date is not None else "") != month:
            continue
        expected_ids.add(str(row_id))
    if cited_ids != expected_ids:
        raise OnlyWhenBudgetError(
            f"findings[{finding_index}] observed total must cite every "
            "evidence row for that month"
        )


def _load_evidence_index_for_sources(
    workspace: Union[Path, str],
    sources: Collection[str],
    *,
    byte_limit: int,
    evidence_bindings: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    """Load CSV evidence indexes for operator-selected sources only.

    When ``evidence_bindings`` is provided, each source's raw bytes must match
    the sealed sha256 before the CSV is parsed into an evidence index.
    The same ``row_id`` from more than one source refuses, even if citations
    compare equal. A single source keeps ``charge-N`` ids unchanged.
    """
    bindings = dict(evidence_bindings) if evidence_bindings is not None else None
    if bindings is not None:
        missing = set(sources) - set(bindings)
        if missing:
            safe_missing = [
                _redact_diagnostic_money_literals(path)
                for path in sorted(missing)
            ]
            raise OnlyWhenBudgetError(
                "evidence_hashes missing sealed digest for source(s): "
                f"{safe_missing!r}"
            )
    merged: dict[str, Any] = {}
    for source in sorted(set(sources)):
        safe_source = _redact_diagnostic_money_literals(source)
        read_failure: Optional[OnlyWhenBudgetError] = None
        try:
            raw = read_workspace_relpath_bytes(
                workspace, source, byte_limit=byte_limit
            )
        except OnlyWhenSnapshotError as exc:
            detail = _budget_snapshot_refusal_detail(
                exc, relpath=source, byte_limit=byte_limit
            )
            read_failure = _budget_error_without_chain(
                f"evidence source read refused for {safe_source!r}: {detail}"
            )
        if read_failure is not None:
            raise read_failure
        if bindings is not None:
            expected = bindings[source].lower()
            actual = _sha256_hex(raw)
            if actual != expected:
                raise OnlyWhenBudgetError(
                    f"evidence source {safe_source!r} does not match sealed "
                    "evidence_hashes"
                )
        csv_failure: Optional[OnlyWhenBudgetError] = None
        try:
            text = decode_csv_bytes(raw)
            analysis = analyze_charges_csv_text(text)
        except OnlyWhenCsvError:
            # Amount-free: malformed CSV / unclosed quotes / duplicate headers
            # must not echo cell payloads that may name money tokens.
            csv_failure = _budget_error_without_chain(
                f"evidence source {safe_source!r} refused: "
                "malformed or invalid CSV"
            )
        if csv_failure is not None:
            raise csv_failure
        # Dropped / unparsed rows (e.g. unsupported_amount_form) must not let a
        # partial CSV look like a complete month total. Amount-free: do not echo
        # warning payloads (they may name refused money tokens).
        if analysis.warnings:
            raise OnlyWhenBudgetError(
                f"evidence source {safe_source!r} has dropped or "
                "unparsed charge rows"
            )
        index_failure: Optional[OnlyWhenBudgetError] = None
        try:
            index = evidence_index_from_charge_rows(
                analysis.rows, source_relpath=source
            )
        except OnlyWhenFindingError:
            # Amount-free: Finding messages may name merchant / money tokens
            # (e.g. NUL merchant alias). Callers expect OnlyWhenBudgetError.
            index_failure = _budget_error_without_chain(
                f"evidence source {safe_source!r} refused: invalid evidence rows"
            )
        if index_failure is not None:
            raise index_failure
        for row_id, citation in index.items():
            if row_id in merged:
                # Same row_id from more than one source is ambiguous even
                # when the citation payloads compare equal. Single-source
                # charge-N ids stay unchanged.
                raise OnlyWhenBudgetError(
                    f"duplicate evidence row_id {row_id!r} across sources"
                )
            merged[row_id] = citation
    return merged


def _bind_card_findings(
    findings: Sequence[Finding],
    *,
    evidence_index: Optional[Mapping[str, Any]],
    workspace: Optional[Union[Path, str]],
    byte_limit: int,
    allowed_sources: Collection[str],
    evidence_bindings: Optional[Mapping[str, str]] = None,
) -> None:
    """Require onlywhen_findings evidence binding for card findings.

    The evidence index must be derived from (or verified equal to an index
    derived from) workspace CSV bytes whose sealed digests matched. A
    caller-supplied index alone skips digest verification and is refused.
    """
    if not findings:
        return
    if not allowed_sources:
        raise OnlyWhenBudgetError(
            "proposal card findings require operator-selected evidence sources"
        )
    _assert_finding_sources_operator_selected(findings, allowed_sources)
    bindings = dict(evidence_bindings) if evidence_bindings is not None else None
    if bindings is not None and set(bindings) != set(allowed_sources):
        raise OnlyWhenBudgetError(
            "evidence_bindings keys must match operator-selected evidence sources"
        )
    # Fail closed: without workspace bytes, sealed digests cannot be checked
    # and a stale/cached index must not bind citations on its own.
    if workspace is None:
        raise OnlyWhenBudgetError(
            "proposal card with findings requires workspace for evidence binding"
        )
    derived = _load_evidence_index_for_sources(
        workspace,
        allowed_sources,
        byte_limit=byte_limit,
        evidence_bindings=bindings,
    )
    if evidence_index is not None and dict(evidence_index) != derived:
        raise OnlyWhenBudgetError(
            "evidence_index does not match sealed workspace evidence"
        )
    index: Mapping[str, Any] = derived
    # Raise outside the except body so sanitized bind failures do not retain
    # amount-bearing Finding errors on __cause__ / __context__ (P2-A).
    # Consumers use finding_from_dict_bound (shared validate + bind).
    bind_failure: Optional[OnlyWhenBudgetError] = None
    bound_findings: list[Finding] = []
    for index_i, finding in enumerate(findings):
        try:
            bound = finding_from_dict_bound(serialize_finding(finding), index)
        except OnlyWhenFindingError as exc:
            bind_failure = OnlyWhenBudgetError(
                "findings["
                f"{index_i}] evidence binding failed: "
                f"{_sanitize_evidence_bind_error(str(exc))}"
            )
            break
        try:
            _assert_monthly_observed_total_cites_complete_month(
                bound, index, finding_index=index_i
            )
        except OnlyWhenBudgetError as exc:
            bind_failure = exc
            break
        bound_findings.append(bound)
    if bind_failure is not None:
        raise bind_failure
    if isinstance(findings, list):
        findings[:] = bound_findings


def _sealed_input_hashes_pairs(
    proposal: Proposal,
) -> tuple[tuple[str, str], ...]:
    """Stable (name, sha256) pairs from a sealed proposal's input_hashes."""
    items = [
        (str(name), str(digest).lower())
        for name, digest in sorted(proposal.input_hashes.items())
    ]
    return tuple(items)


def _assert_card_matches_sealed_proposal(
    *,
    proposal: Proposal,
    proposal_id: str,
    proposal_revision: int,
    target_path: str,
    target_sha256: str,
    typed: TypedBudgetPatch,
    expires_at_unix: int,
    operation: str,
    contract_version: int,
    session_id: str = "",
    input_hashes: tuple[tuple[str, str], ...] = (),
    expected_effects: tuple[str, ...] = (),
    idempotency_key: str = "",
) -> None:
    """Bind reconstructed money/expiry/target to the sealed proposal revision."""
    if not isinstance(proposal, Proposal):
        raise OnlyWhenBudgetError("proposal must be a Proposal")
    if proposal_id != proposal.proposal_id:
        raise OnlyWhenBudgetError(
            "proposal_id must match sealed proposal revision"
        )
    if proposal_revision != proposal.revision:
        raise OnlyWhenBudgetError(
            "proposal_revision must match sealed proposal revision"
        )
    if expires_at_unix != proposal.expires_at_unix:
        raise OnlyWhenBudgetError(
            "expires_at_unix must match sealed proposal revision"
        )
    if target_path != proposal.target.path:
        raise OnlyWhenBudgetError(
            "target.path must match sealed proposal revision"
        )
    if target_sha256.lower() != proposal.target.sha256.lower():
        raise OnlyWhenBudgetError(
            "target.sha256 must match sealed proposal revision"
        )
    if operation != proposal.operation:
        raise OnlyWhenBudgetError(
            "operation must match sealed proposal revision"
        )
    if contract_version != proposal.contract_version:
        raise OnlyWhenBudgetError(
            "contract_version must match sealed proposal revision"
        )
    if session_id != proposal.session_id:
        raise OnlyWhenBudgetError(
            "session_id must match sealed proposal revision"
        )
    if input_hashes != _sealed_input_hashes_pairs(proposal):
        raise OnlyWhenBudgetError(
            "input_hashes must match sealed proposal revision"
        )
    if expected_effects != tuple(proposal.expected_effects):
        raise OnlyWhenBudgetError(
            "expected_effects must match sealed proposal revision"
        )
    if idempotency_key != proposal.idempotency_key:
        raise OnlyWhenBudgetError(
            "idempotency_key must match sealed proposal revision"
        )
    # Same strict canonical-string check as build_proposal_card /
    # assert_proposal_matches_patch — Decimal equality would accept '4E1'
    # against '40.00' while construction refuses.
    match_failure: Optional[OnlyWhenBudgetError] = None
    try:
        assert_proposal_matches_patch(proposal, typed)
    except OnlyWhenBudgetError:
        match_failure = OnlyWhenBudgetError(
            "card money/category/currency must match sealed proposal revision"
        )
    if match_failure is not None:
        raise match_failure


def _after_rehearsal_sources_loaded(workspace: Path) -> None:
    """Test seam after safe reads / before the dir_fd atomic write.

    Production is a no-op. Tests monkeypatch this to swap ``fixtures/`` for an
    outside symlink between read and write (P1 TOCTOU).
    """
    return None


def handoff_subscriptions_limit_patch() -> TypedBudgetPatch:
    """Canonical first-flow patch: €35→€40 / €1200→€1205."""
    return TypedBudgetPatch(
        schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
        category_id=HANDOFF_CATEGORY_ID,
        currency=HANDOFF_CURRENCY,
        limit_eur_before=HANDOFF_LIMIT_EUR_BEFORE,
        limit_eur_after=HANDOFF_LIMIT_EUR_AFTER,
        planned_annual_total_eur_before=HANDOFF_ANNUAL_EUR_BEFORE,
        planned_annual_total_eur_after=HANDOFF_ANNUAL_EUR_AFTER,
        contract_version=CURRENT_CONTRACT_VERSION,
    )


def parse_typed_budget_patch(raw: Mapping[str, Any]) -> TypedBudgetPatch:
    """Parse a typed budget patch; unknown fields fail closed."""
    if not isinstance(raw, Mapping):
        raise OnlyWhenBudgetError("typed budget patch must be an object")
    _reject_unknown(raw, _PATCH_FIELDS, "typed_budget_patch")
    kind = _require_str(raw.get("schema_kind"), "schema_kind")
    if kind != SCHEMA_KIND_TYPED_BUDGET_PATCH:
        raise OnlyWhenBudgetError(
            f"schema_kind must be {SCHEMA_KIND_TYPED_BUDGET_PATCH!r}; got {kind!r}"
        )
    currency = _require_str(raw.get("currency"), "currency").upper()
    if currency != HANDOFF_CURRENCY:
        # First pack is EUR-only; refuse silent FX (T12).
        raise OnlyWhenBudgetError(
            f"first-pack typed patch currency must be {HANDOFF_CURRENCY!r}; "
            f"got {currency!r}"
        )
    limit_before = _require_money(raw.get("limit_eur_before"), "limit_eur_before")
    limit_after = _require_money(raw.get("limit_eur_after"), "limit_eur_after")
    annual_before = _require_money(
        raw.get("planned_annual_total_eur_before"),
        "planned_annual_total_eur_before",
    )
    annual_after = _require_money(
        raw.get("planned_annual_total_eur_after"),
        "planned_annual_total_eur_after",
    )
    if limit_before == limit_after and annual_before == annual_after:
        raise OnlyWhenBudgetError("typed budget patch must change at least one value")
    contract_version = _require_int(raw.get("contract_version"), "contract_version")
    if contract_version != CURRENT_CONTRACT_VERSION:
        raise OnlyWhenBudgetError(
            f"contract_version must be {CURRENT_CONTRACT_VERSION}"
        )
    return TypedBudgetPatch(
        schema_version=_require_schema_version(
            _require_int(raw.get("schema_version"), "schema_version")
        ),
        category_id=_require_category_id(raw.get("category_id"), "category_id"),
        currency=currency,
        limit_eur_before=limit_before,
        limit_eur_after=limit_after,
        planned_annual_total_eur_before=annual_before,
        planned_annual_total_eur_after=annual_after,
        contract_version=contract_version,
    )


def parse_budget_document(raw: Mapping[str, Any]) -> BudgetDocument:
    """Parse a budget fixture document; unknown fields fail closed."""
    if not isinstance(raw, Mapping):
        raise OnlyWhenBudgetError("budget document must be an object")
    _reject_unknown(raw, _BUDGET_DOC_FIELDS, "budget")
    schema = _require_str(raw.get("schema"), "schema")
    if schema != SCHEMA_KIND_BUDGET_DOCUMENT:
        raise OnlyWhenBudgetError(
            f"budget.schema must be {SCHEMA_KIND_BUDGET_DOCUMENT!r}; got {schema!r}"
        )
    currency = _require_str(raw.get("currency"), "currency")
    if currency != HANDOFF_CURRENCY:
        raise OnlyWhenBudgetError(
            f"first-pack budget currency must be {HANDOFF_CURRENCY!r}; got {currency!r}"
        )
    categories_raw = raw.get("categories")
    if not isinstance(categories_raw, list) or not categories_raw:
        raise OnlyWhenBudgetError("budget.categories must be a non-empty array")
    if len(categories_raw) > _MAX_CATEGORIES:
        raise OnlyWhenBudgetError("budget.categories exceeds max length")
    categories: list[BudgetCategory] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(categories_raw):
        if not isinstance(item, Mapping):
            raise OnlyWhenBudgetError(f"categories[{index}] must be an object")
        _reject_unknown(item, _CATEGORY_FIELDS, f"categories[{index}]")
        cat_id = _require_category_id(
            item.get("id"), f"categories[{index}].id"
        )
        if cat_id in seen_ids:
            raise OnlyWhenBudgetError(f"duplicate budget category id: {cat_id!r}")
        seen_ids.add(cat_id)
        categories.append(
            BudgetCategory(
                category_id=cat_id,
                label=_assert_budget_visible_text(
                    item.get("label"), f"categories[{index}].label"
                ),
                limit_eur=_require_money(
                    item.get("limit_eur"), f"categories[{index}].limit_eur"
                ),
            )
        )
    return BudgetDocument(
        schema=schema,
        currency=currency,
        planned_annual_total_eur=_require_money(
            raw.get("planned_annual_total_eur"), "planned_annual_total_eur"
        ),
        categories=tuple(categories),
        notes=_assert_budget_visible_text(raw.get("notes"), "notes"),
    )


def _budget_snapshot_refusal_detail(
    exc: BaseException,
    *,
    relpath: str,
    byte_limit: Optional[int] = None,
) -> str:
    """Map snapshot refusals to path-safe budget error detail (no abs paths)."""
    text = str(exc)
    lowered = text.lower()
    safe_path = _redact_diagnostic_money_literals(relpath)
    if "byte_limit" in lowered:
        limit = byte_limit
        if limit is None:
            match = re.search(r"byte_limit\s*\((\d+)\)", text, flags=re.I)
            if match is not None:
                limit = int(match.group(1))
        if limit is not None:
            return f"source exceeds per-file byte_limit ({limit})"
        return "source exceeds per-file byte_limit"
    if "hardlink" in lowered or "st_nlink" in lowered:
        return f"refusing hardlinked inode alias for {safe_path!r}"
    if "symlink" in lowered or "symbolic link" in lowered:
        return f"refusing symlink for {safe_path!r}"
    # Workspace-relative label only — never echo snapshot abs path_label.
    # Also redact money-shaped filename segments (``invoice_EUR999.00.csv``).
    return f"path refused for {safe_path!r}"


def load_budget_document_nofollow(
    workspace: Union[Path, str],
    relpath: str,
    *,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> BudgetDocument:
    """Load a workspace-relative budget JSON via snapshot nofollow reads."""
    rel = _require_relpath(relpath, "relpath")
    read_failure: Optional[OnlyWhenBudgetError] = None
    try:
        raw_bytes = read_workspace_relpath_bytes(
            workspace, rel, byte_limit=byte_limit
        )
    except OnlyWhenSnapshotError as exc:
        detail = _budget_snapshot_refusal_detail(
            exc, relpath=rel, byte_limit=byte_limit
        )
        read_failure = _budget_error_without_chain(
            f"budget read refused: {detail}"
        )
    if read_failure is not None:
        raise read_failure
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise OnlyWhenBudgetError("budget document is not valid UTF-8") from exc
    try:
        payload = _loads_budget_json(text)
    except json.JSONDecodeError as exc:
        raise OnlyWhenBudgetError(f"budget JSON parse failed: {exc}") from exc
    except RecursionError as exc:
        # Defense in depth if a future loader path re-raises RecursionError.
        raise OnlyWhenBudgetError(
            "budget JSON parse failed: nesting too deep"
        ) from exc
    except OnlyWhenBudgetError:
        raise
    if not isinstance(payload, dict):
        raise OnlyWhenBudgetError("budget document must be a JSON object")
    return parse_budget_document(payload)


def budget_documents_financially_equal(
    left: BudgetDocument, right: BudgetDocument
) -> bool:
    """Compare schema / currency / annual total / category limits (not notes).

    Fixture ``notes`` are commentary and may differ between before / after /
    rehearsal copies; acceptance equality for the typed patch is the money
    and category state.
    """
    if left.schema != right.schema:
        return False
    if left.currency != right.currency:
        return False
    if left.planned_annual_total_eur != right.planned_annual_total_eur:
        return False
    if len(left.categories) != len(right.categories):
        return False
    for a, b in zip(left.categories, right.categories):
        if (
            a.category_id != b.category_id
            or a.label != b.label
            or a.limit_eur != b.limit_eur
        ):
            return False
    return True


def apply_typed_budget_patch(
    document: BudgetDocument, patch: TypedBudgetPatch
) -> BudgetDocument:
    """Return a new document with the typed patch applied (pure; fail closed)."""
    if not isinstance(document, BudgetDocument):
        raise OnlyWhenBudgetError("document must be a BudgetDocument")
    if not isinstance(patch, TypedBudgetPatch):
        raise OnlyWhenBudgetError("patch must be a TypedBudgetPatch")
    # Re-validate money at apply: limits/totals must stay finite and >= 0
    # even if a TypedBudgetPatch was built via object.__new__ bypass.
    _require_limit_or_total_money(patch.limit_eur_before, "limit_eur_before")
    _require_limit_or_total_money(patch.limit_eur_after, "limit_eur_after")
    _require_limit_or_total_money(
        patch.planned_annual_total_eur_before, "planned_annual_total_eur_before"
    )
    _require_limit_or_total_money(
        patch.planned_annual_total_eur_after, "planned_annual_total_eur_after"
    )
    _require_limit_or_total_money(
        document.planned_annual_total_eur, "planned_annual_total_eur"
    )
    if document.currency != patch.currency:
        raise OnlyWhenBudgetError(
            f"currency mismatch: document {document.currency!r} vs "
            f"patch {patch.currency!r}"
        )
    if document.planned_annual_total_eur != patch.planned_annual_total_eur_before:
        # Amount-free: do not echo document=/patch= money literals.
        raise OnlyWhenBudgetError(
            "planned_annual_total_eur_before does not match document"
        )
    cat = document.category(patch.category_id)
    _require_limit_or_total_money(cat.limit_eur, "limit_eur")
    if cat.limit_eur != patch.limit_eur_before:
        raise OnlyWhenBudgetError(
            "limit_eur_before does not match document category"
        )
    new_categories: list[BudgetCategory] = []
    for item in document.categories:
        if item.category_id == patch.category_id:
            new_categories.append(
                BudgetCategory(
                    category_id=item.category_id,
                    label=item.label,
                    limit_eur=patch.limit_eur_after,
                )
            )
        else:
            new_categories.append(item)
    return BudgetDocument(
        schema=document.schema,
        currency=document.currency,
        planned_annual_total_eur=patch.planned_annual_total_eur_after,
        categories=tuple(new_categories),
        notes=document.notes,
    )


def patch_from_proposal(proposal: Proposal) -> TypedBudgetPatch:
    """Extract a typed patch from a Proposal's canonical_arguments."""
    if not isinstance(proposal, Proposal):
        raise OnlyWhenBudgetError("proposal must be a Proposal")
    if proposal.operation != "budget_limit_patch":
        raise OnlyWhenBudgetError(
            f"proposal.operation must be 'budget_limit_patch'; "
            f"got {proposal.operation!r}"
        )
    args = dict(proposal.canonical_arguments)
    if "currency" not in args:
        raise OnlyWhenBudgetError(
            "proposal.canonical_arguments must include currency "
            f"(first pack requires {HANDOFF_CURRENCY!r})"
        )
    args.setdefault("schema_kind", SCHEMA_KIND_TYPED_BUDGET_PATCH)
    args.setdefault("schema_version", CURRENT_BUDGET_SCHEMA_VERSION)
    args.setdefault("contract_version", proposal.contract_version)
    return parse_typed_budget_patch(args)


def assert_proposal_matches_patch(proposal: Proposal, patch: TypedBudgetPatch) -> None:
    """Fail closed when agent-facing args diverge from the typed patch."""
    if proposal.operation != "budget_limit_patch":
        raise OnlyWhenBudgetError(
            f"proposal.operation must be 'budget_limit_patch'; "
            f"got {proposal.operation!r}"
        )
    expected = patch.canonical_arguments()
    actual = dict(proposal.canonical_arguments)
    if actual != expected:
        raise OnlyWhenBudgetError(
            "proposal.canonical_arguments must equal typed patch payload; "
            "agent prose cannot replace the canonical before/after values"
        )


def build_proposal_card(
    proposal: Union[Proposal, Mapping[str, Any]],
    patch: Optional[TypedBudgetPatch] = None,
    *,
    findings: Sequence[Finding] = (),
    approval_method: str = APPROVAL_METHOD_LOCAL_TTY,
    evidence_index: Optional[Mapping[str, Any]] = None,
    workspace: Optional[Union[Path, str]] = None,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> ProposalCard:
    """Build an exact proposal card; findings go through findings validators."""
    if isinstance(proposal, Mapping):
        parse_failure: Optional[OnlyWhenBudgetError] = None
        try:
            parsed = parse_proposal(proposal)
        except OnlyWhenSchemaError:
            parse_failure = _budget_error_without_chain("invalid proposal")
        if parse_failure is not None:
            raise parse_failure
    elif isinstance(proposal, Proposal):
        parsed = proposal
    else:
        raise OnlyWhenBudgetError("proposal must be a Proposal or mapping")

    typed = patch if patch is not None else patch_from_proposal(parsed)
    # Re-parse so a directly constructed TypedBudgetPatch cannot skip parser
    # invariants (schema / contract / category / money) at the card boundary.
    typed = parse_typed_budget_patch(typed.to_dict())
    assert_proposal_matches_patch(parsed, typed)

    method = _require_str(approval_method, "approval_method")
    if method not in KNOWN_APPROVAL_METHODS:
        raise OnlyWhenBudgetError(
            f"unknown approval_method {method!r}; "
            f"known: {sorted(KNOWN_APPROVAL_METHODS)}"
        )

    # Policy: real budget mutation is propose_only (never agent-settled).
    try:
        decision = evaluate_operation(
            "budget_limit_patch",
            PolicyResource(
                resource_id="budget-json",
                kind=RESOURCE_KIND_BUDGET_FILE,
            ),
        )
    except OnlyWhenPolicyError as exc:
        raise OnlyWhenBudgetError(f"policy evaluation failed: {exc}") from exc
    if not decision_is_propose_only(decision):
        raise OnlyWhenBudgetError(
            "budget_limit_patch must remain propose_only for proposal cards"
        )

    if len(findings) > _MAX_CARD_FINDINGS:
        raise OnlyWhenBudgetError(
            f"findings exceeds max {_MAX_CARD_FINDINGS}"
        )
    validated_findings: list[Finding] = []
    validate_failure: Optional[OnlyWhenBudgetError] = None
    for finding in findings:
        if not isinstance(finding, Finding):
            raise OnlyWhenBudgetError("findings must be Finding objects")
        try:
            # Rebuild via findings gates so the card never holds raw prose.
            validated_findings.append(finding_from_dict(serialize_finding(finding)))
        except OnlyWhenFindingError:
            validate_failure = _amount_free_findings_validator_error(
                "finding text failed findings validators"
            )
            break
    if validate_failure is not None:
        raise validate_failure

    if validated_findings:
        # P2-B: bind at build time so fabricated citations never enter the card.
        evidence_bindings = _operator_selected_evidence_bindings(parsed)
        _bind_card_findings(
            validated_findings,
            evidence_index=evidence_index,
            workspace=workspace,
            byte_limit=byte_limit,
            allowed_sources=frozenset(evidence_bindings),
            evidence_bindings=evidence_bindings,
        )

    # Construct with findings=() (direct non-empty findings are refused), then
    # attach factory-bound findings.
    card = ProposalCard(
        schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
        proposal_id=parsed.proposal_id,
        proposal_revision=parsed.revision,
        target_path=parsed.target.path,
        target_sha256=parsed.target.sha256,
        patch=typed,
        expires_at_unix=parsed.expires_at_unix,
        approval_method=method,
        operation=parsed.operation,
        rehearsal_authoritative=False,
        contract_version=parsed.contract_version,
        findings=(),
        session_id=parsed.session_id,
        input_hashes=_sealed_input_hashes_pairs(parsed),
        expected_effects=tuple(parsed.expected_effects),
        idempotency_key=parsed.idempotency_key,
    )
    if validated_findings:
        object.__setattr__(card, "findings", tuple(validated_findings))
    return card


def proposal_card_from_dict(
    raw: Mapping[str, Any],
    *,
    proposal: Optional[Union[Proposal, Mapping[str, Any]]] = None,
    evidence_index: Optional[Mapping[str, Any]] = None,
    workspace: Optional[Union[Path, str]] = None,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> ProposalCard:
    """Rebuild a proposal card; raw ``finding_prose`` input is refused.

    Reconstruction requires a sealed ``proposal`` so money and expiry cannot
    drift under the same ``proposal_id`` / revision. When findings are present,
    evidence binding requires ``workspace`` CSV bytes whose sealed digests
    match (a caller-supplied ``evidence_index`` is verified against that
    derived index) and verifying the card ``evidence`` digests match the
    attached findings.
    """
    if not isinstance(raw, Mapping):
        raise OnlyWhenBudgetError("proposal card must be an object")
    if proposal is None:
        raise OnlyWhenBudgetError(
            "proposal card reconstruction requires sealed proposal"
        )
    if isinstance(proposal, Mapping):
        parse_failure: Optional[OnlyWhenBudgetError] = None
        try:
            sealed = parse_proposal(proposal)
        except OnlyWhenSchemaError:
            parse_failure = _budget_error_without_chain("invalid proposal")
        if parse_failure is not None:
            raise parse_failure
    elif isinstance(proposal, Proposal):
        sealed = proposal
    else:
        raise OnlyWhenBudgetError("proposal must be a Proposal or mapping")
    if "finding_prose" in raw:
        raise OnlyWhenBudgetError(
            "finding_prose is not accepted on input; carry serialized Findings "
            "under 'findings' and derive display from template-validated fields"
        )
    allowed = {
        "schema_kind",
        "schema_version",
        "proposal_id",
        "proposal_revision",
        "target",
        "before_after",
        "evidence",
        "expires_at_unix",
        "approval_method",
        "operation",
        "rehearsal_authoritative",
        "findings",
        "contract_version",
        "patch",
        "session_id",
        "input_hashes",
        "expected_effects",
        "idempotency_key",
    }
    _reject_unknown(raw, allowed, "proposal_card")
    kind = _require_str(raw.get("schema_kind"), "schema_kind")
    if kind != SCHEMA_KIND_PROPOSAL_CARD:
        raise OnlyWhenBudgetError(
            f"schema_kind must be {SCHEMA_KIND_PROPOSAL_CARD!r}; got {kind!r}"
        )
    target = raw.get("target")
    if not isinstance(target, Mapping):
        raise OnlyWhenBudgetError("target must be an object")
    _reject_unknown(target, {"path", "sha256"}, "target")

    contract_version = _require_int(raw.get("contract_version"), "contract_version")
    patch_raw = raw.get("patch")
    before_after = raw.get("before_after")
    # before_after is required on reconstruction so a lone patch cannot diverge
    # from the card's displayed money (e.g. omit before_after, set after=999).
    if not isinstance(before_after, Mapping):
        raise OnlyWhenBudgetError(
            "before_after is required on proposal card reconstruction"
        )
    typed_from_before_after = _patch_from_before_after(
        before_after, contract_version=contract_version
    )
    if patch_raw is None:
        typed = typed_from_before_after
    else:
        if not isinstance(patch_raw, Mapping):
            raise OnlyWhenBudgetError("patch must be an object")
        typed = parse_typed_budget_patch(patch_raw)
        if typed != typed_from_before_after:
            raise OnlyWhenBudgetError(
                "before_after must match patch money/category/currency "
                "(conflicting card representations refused)"
            )

    proposal_id = _require_str(raw.get("proposal_id"), "proposal_id")
    proposal_revision = _require_int(
        raw.get("proposal_revision"), "proposal_revision"
    )
    target_path = _require_relpath(target.get("path"), "target.path")
    target_sha256 = _require_str(target.get("sha256"), "target.sha256")
    expires_at_unix = _require_int(raw.get("expires_at_unix"), "expires_at_unix")
    operation = _require_str(raw.get("operation"), "operation")
    session_id = _require_str(raw.get("session_id"), "session_id")
    idempotency_key = _require_str(raw.get("idempotency_key"), "idempotency_key")
    input_hashes_raw = raw.get("input_hashes")
    if not isinstance(input_hashes_raw, Mapping):
        raise OnlyWhenBudgetError("input_hashes must be an object")
    input_hash_pairs: list[tuple[str, str]] = []
    for name in sorted(input_hashes_raw):
        digest = input_hashes_raw[name]
        if not isinstance(name, str) or not name:
            raise OnlyWhenBudgetError(
                "input_hashes keys must be non-empty strings"
            )
        if not isinstance(digest, str) or not digest:
            raise OnlyWhenBudgetError(
                f"input_hashes[{name!r}] must be a non-empty sha256 hex digest"
            )
        digest_l = digest.lower()
        if len(digest_l) != 64 or any(
            ch not in "0123456789abcdef" for ch in digest_l
        ):
            raise OnlyWhenBudgetError(
                f"input_hashes[{name!r}] must be a 64-char hex digest"
            )
        input_hash_pairs.append((name, digest_l))
    effects_raw = raw.get("expected_effects")
    if not isinstance(effects_raw, list):
        raise OnlyWhenBudgetError("expected_effects must be an array")
    expected_effects = tuple(
        _require_str(item, f"expected_effects[{i}]")
        for i, item in enumerate(effects_raw)
    )
    _assert_card_matches_sealed_proposal(
        proposal=sealed,
        proposal_id=proposal_id,
        proposal_revision=proposal_revision,
        target_path=target_path,
        target_sha256=target_sha256,
        typed=typed,
        expires_at_unix=expires_at_unix,
        operation=operation,
        contract_version=contract_version,
        session_id=session_id,
        input_hashes=tuple(input_hash_pairs),
        expected_effects=expected_effects,
        idempotency_key=idempotency_key,
    )

    if "findings" not in raw:
        raise OnlyWhenBudgetError(
            "findings is required on proposal card reconstruction "
            "(pass an explicit empty array when there are no findings)"
        )
    findings_raw = raw.get("findings")
    if not isinstance(findings_raw, list):
        raise OnlyWhenBudgetError("findings must be an array")
    if len(findings_raw) > _MAX_CARD_FINDINGS:
        raise OnlyWhenBudgetError(
            f"findings exceeds max {_MAX_CARD_FINDINGS}"
        )
    findings: list[Finding] = []
    findings_failure: Optional[OnlyWhenBudgetError] = None
    for index, item in enumerate(findings_raw):
        if not isinstance(item, Mapping):
            raise OnlyWhenBudgetError(f"findings[{index}] must be an object")
        try:
            findings.append(finding_from_dict(item))
        except RecursionError:
            findings_failure = OnlyWhenBudgetError(
                f"findings[{index}] nesting exceeds max depth"
            )
            break
        except OnlyWhenFindingError:
            findings_failure = _amount_free_findings_validator_error(
                f"findings[{index}] failed findings validators"
            )
            break
    if findings_failure is not None:
        raise findings_failure

    if findings:
        if "evidence" not in raw:
            raise OnlyWhenBudgetError(
                "proposal card with findings requires evidence digests "
                "for reconstruction binding"
            )
        _assert_card_evidence_digests(findings, raw.get("evidence"))
        evidence_bindings = _operator_selected_evidence_bindings(sealed)
        _bind_card_findings(
            findings,
            evidence_index=evidence_index,
            workspace=workspace,
            byte_limit=byte_limit,
            allowed_sources=frozenset(evidence_bindings),
            evidence_bindings=evidence_bindings,
        )
    elif "evidence" in raw:
        evidence_raw = raw.get("evidence")
        if not isinstance(evidence_raw, list) or evidence_raw:
            raise OnlyWhenBudgetError(
                "evidence must be an empty array when findings are absent"
            )

    rehearsal_raw = raw.get("rehearsal_authoritative", False)
    if type(rehearsal_raw) is not bool:
        raise OnlyWhenBudgetError("rehearsal_authoritative must be a bool")

    # Construct with findings=() (direct non-empty findings are refused), then
    # attach factory-bound findings.
    card = ProposalCard(
        schema_version=_require_schema_version(
            _require_int(raw.get("schema_version"), "schema_version")
        ),
        proposal_id=proposal_id,
        proposal_revision=proposal_revision,
        target_path=target_path,
        target_sha256=target_sha256,
        patch=typed,
        expires_at_unix=expires_at_unix,
        approval_method=_require_str(raw.get("approval_method"), "approval_method"),
        operation=operation,
        rehearsal_authoritative=rehearsal_raw,
        contract_version=contract_version,
        findings=(),
        session_id=session_id,
        input_hashes=tuple(input_hash_pairs),
        expected_effects=expected_effects,
        idempotency_key=idempotency_key,
    )
    if findings:
        object.__setattr__(card, "findings", tuple(findings))
    return card


def open_proposal_card(
    card: ProposalCard,
    *,
    now_unix: Optional[int] = None,
    workspace: Optional[Union[Path, str]] = None,
    proposal: Optional[Proposal] = None,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> ActivityView:
    """Open a proposal card for review.

    Returns an Activity view that is **not** verified. Opening the card
    (or showing Terminal approve instructions) never settles Outcome Check
    (threat-model T10 / acceptance A2). Expired cards refuse
    (``expires_at_unix <= now_unix``). Finding prose is re-derived via
    template-validated Finding fields and compared; raw prose fields are
    never accepted.

    Cards with findings require *workspace* + sealed *proposal* so evidence
    binding and the monthly observed-total completeness seal re-run on open
    (tampered / partial findings refuse even when ``ProposalCard``
    construction was bypassed). When *proposal* is supplied, the card's
    proposal id/revision/target/canonical-limit/expiry/operation must match
    that sealed revision (``_assert_card_matches_sealed_proposal``).
    """
    if not isinstance(card, ProposalCard):
        raise OnlyWhenBudgetError("card must be a ProposalCard")
    # Defence in depth: dataclasses.replace cannot inject finding_prose, but
    # re-run findings round-trip + display derive/compare on open.
    rebuilt: list[Finding] = []
    open_rebuild_failure: Optional[OnlyWhenBudgetError] = None
    for index, finding in enumerate(card.findings):
        try:
            payload = serialize_finding(finding)
            rebuilt.append(finding_from_dict(payload))
        except OnlyWhenFindingError:
            open_rebuild_failure = _amount_free_findings_validator_error(
                f"open finding[{index}] failed findings validators"
            )
            break
    if open_rebuild_failure is not None:
        raise open_rebuild_failure
    if len(rebuilt) > _MAX_CARD_FINDINGS:
        raise OnlyWhenBudgetError(
            f"findings exceeds max {_MAX_CARD_FINDINGS}"
        )
    if proposal is not None:
        if not isinstance(proposal, Proposal):
            raise OnlyWhenBudgetError("proposal must be a Proposal")
        # Bind card identity / money / target / expiry to the sealed proposal
        # so a card forged against a different revision cannot open.
        _assert_card_matches_sealed_proposal(
            proposal=proposal,
            proposal_id=card.proposal_id,
            proposal_revision=card.proposal_revision,
            target_path=card.target_path,
            target_sha256=card.target_sha256,
            typed=card.patch,
            expires_at_unix=card.expires_at_unix,
            operation=card.operation,
            contract_version=card.contract_version,
            session_id=card.session_id,
            input_hashes=card.input_hashes,
            expected_effects=card.expected_effects,
            idempotency_key=card.idempotency_key,
        )
    if rebuilt:
        if workspace is None or proposal is None:
            raise OnlyWhenBudgetError(
                "opening a proposal card with findings requires workspace "
                "and sealed proposal for evidence binding"
            )
        evidence_bindings = _operator_selected_evidence_bindings(proposal)
        _bind_card_findings(
            rebuilt,
            evidence_index=None,
            workspace=workspace,
            byte_limit=byte_limit,
            allowed_sources=frozenset(evidence_bindings),
            evidence_bindings=evidence_bindings,
        )
    derived_lines: list[tuple[str, str]] = []
    for finding in rebuilt:
        derived_lines.extend(_finding_display_lines(finding))
    derived = tuple(derived_lines)
    expected = card.finding_prose_display_lines()
    if derived != expected:
        raise OnlyWhenBudgetError(
            "finding prose derivation mismatch on open (fail closed)"
        )

    clock = _require_unix_clock(
        now_unix if now_unix is not None else _wall_clock_unix(),
        "now_unix",
    )
    if card.expires_at_unix <= clock:
        raise OnlyWhenBudgetError(
            f"proposal card expired at {card.expires_at_unix} "
            f"(now_unix={clock})"
        )

    return ActivityView(
        schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
        proposal_id=card.proposal_id,
        state=ACTIVITY_STATE_CARD_OPENED,
        verified=False,
        card_opened=True,
        needs_reconciliation=False,
        contract_version=card.contract_version,
    )


def activity_state_is_verified(view: ActivityView) -> bool:
    """True only for a seal-backed verified Activity (not card-opened).

    Re-validates the module-private ``_outcome_seal`` against the view fields
    so a same-process ``object.__setattr__`` / ``__new__`` flag flip is not
    trusted (threat-model T10 / E2-class residual: a same-user process that can
    rewrite Python objects can still forge in-memory views; disk evidence still
    requires the live Outcome Check path).
    """
    if not isinstance(view, ActivityView):
        raise OnlyWhenBudgetError("view must be an ActivityView")
    if view.state not in ACTIVITY_STATES:
        raise OnlyWhenBudgetError(f"unknown activity state: {view.state!r}")
    if view.state != ACTIVITY_STATE_VERIFIED:
        return False
    if view.verified is not True or view.needs_reconciliation is not False:
        return False
    seal = getattr(view, "_outcome_seal", None)
    return _outcome_seal_matches(
        seal,
        proposal_id=view.proposal_id,
        contract_version=view.contract_version,
        verify_receipt_sha256=view.verify_receipt_sha256,
        promote_completed_event_hash=view.promote_completed_event_hash,
        contract_hash=view.contract_hash,
        campaign_id=view.campaign_id,
        run_id=view.run_id,
        require_live=True,
    )


def _assert_distinct_paths(left: str, right: str, *, label: str) -> None:
    if left == right:
        raise OnlyWhenBudgetError(label)


def _workspace_join(workspace: Path, relpath: str) -> Path:
    return workspace.joinpath(*Path(relpath).parts)


def _assert_rehearsal_write_destination_safe(
    workspace: Path,
    dest_relpath: str,
) -> Path:
    """Refuse writes except to the pinned rehearsal copy path.

    Sources (before / after) are read-only. Destination must not equal or
    alias those paths by relpath, realpath, inode, or hardlink.
    """
    if dest_relpath != DEFAULT_BUDGET_REHEARSAL_RELPATH:
        raise OnlyWhenBudgetError(
            "write destination is pinned to the rehearsal fixture path "
            f"{DEFAULT_BUDGET_REHEARSAL_RELPATH!r}; attacker-chosen paths refused"
        )
    if dest_relpath in _PROTECTED_BUDGET_RELPATHS:
        raise OnlyWhenBudgetError(
            f"refusing write to protected budget path: {dest_relpath!r}"
        )

    dest = _workspace_join(workspace, dest_relpath)
    if dest.is_symlink():
        raise OnlyWhenBudgetError(
            f"refusing symlink rehearsal destination: {dest_relpath}"
        )

    dest_stat: Optional[os.stat_result] = None
    if dest.exists():
        try:
            dest_stat = os.lstat(dest)
        except OSError as exc:
            raise OnlyWhenBudgetError(
                f"cannot lstat rehearsal destination: {dest_relpath}"
            ) from exc
        if stat.S_ISLNK(dest_stat.st_mode):
            raise OnlyWhenBudgetError(
                f"refusing symlink rehearsal destination: {dest_relpath}"
            )
        if not stat.S_ISREG(dest_stat.st_mode):
            raise OnlyWhenBudgetError(
                f"rehearsal destination is not a regular file: {dest_relpath}"
            )

    for protected_rel in sorted(_PROTECTED_BUDGET_RELPATHS):
        protected = _workspace_join(workspace, protected_rel)
        if dest == protected:
            raise OnlyWhenBudgetError(
                f"rehearsal destination aliases protected path {protected_rel!r}"
            )
        # realpath alias (follows symlinks on both sides when present)
        try:
            if dest.exists() and protected.exists():
                if dest.resolve() == protected.resolve():
                    raise OnlyWhenBudgetError(
                        "rehearsal destination realpath aliases protected "
                        f"path {protected_rel!r}"
                    )
        except OnlyWhenBudgetError:
            raise
        except OSError:
            pass
        # inode / hardlink identity via lstat (do not follow)
        if dest_stat is not None and protected.exists() and not protected.is_symlink():
            try:
                prot_stat = os.lstat(protected)
            except OSError:
                continue
            if stat.S_ISREG(prot_stat.st_mode) and (
                dest_stat.st_dev,
                dest_stat.st_ino,
            ) == (prot_stat.st_dev, prot_stat.st_ino):
                raise OnlyWhenBudgetError(
                    "rehearsal destination is a hardlink/inode alias of "
                    f"protected path {protected_rel!r}"
                )
    return dest


def _atomic_write_rehearsal_json(
    workspace: Path,
    payload: Mapping[str, Any],
    *,
    byte_limit: Optional[int] = None,
) -> Path:
    """Atomically write JSON only to the pinned rehearsal copy path.

    Writes relative to a held, ``O_NOFOLLOW``-verified parent directory fd
    (openat / exclusive temp leaf / ``os.replace`` with dir fds / dir fsync)
    so a parent-component symlink swap after the safe reads cannot redirect
    the write outside the workspace.
    """
    dest = _assert_rehearsal_write_destination_safe(
        workspace, DEFAULT_BUDGET_REHEARSAL_RELPATH
    )
    data = _budget_json_bytes(payload)
    if byte_limit is not None and len(data) > byte_limit:
        raise OnlyWhenBudgetError(
            f"rehearsal output exceeds per-file byte_limit ({byte_limit}); "
            "refusing before mutation"
        )

    rel = DEFAULT_BUDGET_REHEARSAL_RELPATH
    parts = PurePosixPath(rel).parts
    *dir_parts, leaf = parts
    write_failure: Optional[OnlyWhenBudgetError] = None
    try:
        with _held_dir_walk(
            workspace, dir_parts, create=False, label=rel
        ) as (parent_fd, _parent_path):
            inner_failure: Optional[OnlyWhenBudgetError] = None
            try:
                atomic_write_bytes_via_dir_fd(parent_fd, leaf, data)
            except PathEscapeError:
                inner_failure = _budget_error_without_chain(
                    "rehearsal write refused"
                )
            except OSError:
                inner_failure = _budget_error_without_chain(
                    "rehearsal write refused"
                )
            if inner_failure is not None:
                raise inner_failure
    except OnlyWhenSnapshotError:
        write_failure = _budget_error_without_chain(
            "rehearsal write path refused"
        )
    if write_failure is not None:
        raise write_failure

    # Re-check after write (TOCTOU: refuse if dest now aliases a protected file).
    _assert_rehearsal_write_destination_safe(
        workspace, DEFAULT_BUDGET_REHEARSAL_RELPATH
    )
    return dest


def rehearse_budget_patch_on_copy(
    workspace: Union[Path, str],
    *,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
    patch: Optional[TypedBudgetPatch] = None,
    rehearsal_relpath: str = DEFAULT_BUDGET_REHEARSAL_RELPATH,
    before_relpath: str = DEFAULT_BUDGET_BEFORE_RELPATH,
    expected_after_relpath: str = DEFAULT_BUDGET_AFTER_RELPATH,
) -> RehearsalResult:
    """Apply the handoff typed patch to the pinned rehearsal fixture copy.

    Pinned (attacker-chosen values refuse):
    * patch must be omitted or equal ``handoff_subscriptions_limit_patch()``
    * ``rehearsal_relpath`` / ``before_relpath`` / ``expected_after_relpath``
      must stay the default fixture paths under the workspace

    Policy ``rehearse_budget_patch`` must evaluate to ``allow``. The real
    before-file is read for an integrity digest and must remain byte-identical
    after the write. Rehearsal is labeled non-authoritative.
    """
    handoff = handoff_subscriptions_limit_patch()
    if patch is not None:
        if not isinstance(patch, TypedBudgetPatch):
            raise OnlyWhenBudgetError("patch must be a TypedBudgetPatch")
        if patch != handoff:
            raise OnlyWhenBudgetError(
                "rehearsal is pinned to the handoff subscriptions patch "
                "(€35→€40 / €1200→€1205); arbitrary TypedBudgetPatch refused"
            )
    typed = handoff

    if rehearsal_relpath != DEFAULT_BUDGET_REHEARSAL_RELPATH:
        raise OnlyWhenBudgetError(
            "rehearsal_relpath is pinned to the fixture path "
            f"{DEFAULT_BUDGET_REHEARSAL_RELPATH!r}; attacker-chosen paths refused"
        )
    if before_relpath != DEFAULT_BUDGET_BEFORE_RELPATH:
        raise OnlyWhenBudgetError(
            "before_relpath is pinned to the fixture path "
            f"{DEFAULT_BUDGET_BEFORE_RELPATH!r}; attacker-chosen paths refused"
        )
    if expected_after_relpath != DEFAULT_BUDGET_AFTER_RELPATH:
        raise OnlyWhenBudgetError(
            "expected_after_relpath is pinned to the fixture path "
            f"{DEFAULT_BUDGET_AFTER_RELPATH!r}; attacker-chosen paths refused"
        )

    rehearsal = DEFAULT_BUDGET_REHEARSAL_RELPATH
    before = DEFAULT_BUDGET_BEFORE_RELPATH
    expected_after = DEFAULT_BUDGET_AFTER_RELPATH
    _assert_distinct_paths(
        rehearsal,
        before,
        label="rehearsal_relpath must differ from before_relpath",
    )
    _assert_distinct_paths(
        rehearsal,
        expected_after,
        label="rehearsal_relpath must differ from expected_after_relpath",
    )

    try:
        decision = evaluate_operation(
            "rehearse_budget_patch",
            PolicyResource(
                resource_id="budget-rehearsal-copy",
                kind=RESOURCE_KIND_BUDGET_REHEARSAL_COPY,
            ),
        )
    except OnlyWhenPolicyError as exc:
        raise OnlyWhenBudgetError(f"policy evaluation failed: {exc}") from exc
    if not decision_allows_without_proposal(decision):
        raise OnlyWhenBudgetError(
            "rehearse_budget_patch refused by policy "
            f"(decision={decision.decision!r})"
        )
    if decision.decision != DECISION_ALLOW:
        raise OnlyWhenBudgetError(
            f"rehearse_budget_patch must be allow; got {decision.decision!r}"
        )

    ws = resolve_workspace(workspace)
    path_failure: Optional[OnlyWhenBudgetError] = None
    for target_rel in (rehearsal, before, expected_after):
        try:
            assert_proposal_target_path_safe(
                ws, target_rel, must_exist=True
            )
        except OnlyWhenSnapshotError as exc:
            # Path-safe: keep hardlink/symlink keywords, never echo abs paths.
            detail = _budget_snapshot_refusal_detail(
                exc, relpath=target_rel, byte_limit=byte_limit
            )
            path_failure = _budget_error_without_chain(
                f"path safety refused: {detail}"
            )
            break
    if path_failure is not None:
        raise path_failure

    read_failure: Optional[OnlyWhenBudgetError] = None
    try:
        before_bytes = read_workspace_relpath_bytes(
            ws, before, byte_limit=byte_limit
        )
    except OnlyWhenSnapshotError as exc:
        detail = _budget_snapshot_refusal_detail(
            exc, relpath=before, byte_limit=byte_limit
        )
        read_failure = _budget_error_without_chain(
            f"rehearsal input refused: {detail}"
        )
    if read_failure is not None:
        raise read_failure
    before_digest = _sha256_hex(before_bytes)

    before_doc = load_budget_document_nofollow(
        ws, before, byte_limit=byte_limit
    )
    current = load_budget_document_nofollow(
        ws, rehearsal, byte_limit=byte_limit
    )
    if not budget_documents_financially_equal(current, before_doc):
        raise OnlyWhenBudgetError(
            "rehearsal copy must financially match before-file before patch "
            "(stale or divergent copy refused)"
        )
    updated = apply_typed_budget_patch(current, typed)
    expected = load_budget_document_nofollow(
        ws, expected_after, byte_limit=byte_limit
    )
    matches = budget_documents_financially_equal(updated, expected)
    if not matches:
        raise OnlyWhenBudgetError(
            "rehearsal result does not financially match expected after document"
        )

    # Pre-compute output bytes and refuse before mutating when over limit.
    out_payload = updated.to_dict()
    out_bytes = _budget_json_bytes(out_payload)
    if len(out_bytes) > byte_limit:
        raise OnlyWhenBudgetError(
            f"rehearsal output exceeds per-file byte_limit ({byte_limit}); "
            "refusing before mutation"
        )

    # Test seam: swap fixtures/ → outside symlink between read and write.
    _after_rehearsal_sources_loaded(ws)

    # Write only the pinned rehearsal path via held dir fd (alias / symlink refuse).
    _atomic_write_rehearsal_json(ws, out_payload, byte_limit=byte_limit)

    # Re-read before-file; must be unchanged.
    reread_failure: Optional[OnlyWhenBudgetError] = None
    try:
        after_before_bytes = read_workspace_relpath_bytes(
            ws, before, byte_limit=byte_limit
        )
    except OnlyWhenSnapshotError as exc:
        detail = _budget_snapshot_refusal_detail(
            exc, relpath=before, byte_limit=byte_limit
        )
        reread_failure = _budget_error_without_chain(
            f"rehearsal input refused: {detail}"
        )
    if reread_failure is not None:
        raise reread_failure
    if after_before_bytes != before_bytes:
        raise OnlyWhenBudgetError(
            "real before-file changed during rehearsal (fail closed)"
        )

    # Confirm written rehearsal matches what we intended.
    written = load_budget_document_nofollow(
        ws, rehearsal, byte_limit=byte_limit
    )
    if not budget_documents_financially_equal(written, expected):
        raise OnlyWhenBudgetError(
            "written rehearsal copy does not match expected after document"
        )
    return RehearsalResult(
        schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
        rehearsal_relpath=rehearsal,
        before_relpath=before,
        before_unchanged=True,
        before_sha256=before_digest,
        after_document=written,
        matches_expected_after=True,
        authoritative=False,
        label=REHEARSAL_LABEL_NON_AUTHORITATIVE,
        policy_decision=decision.decision,
        contract_version=CURRENT_CONTRACT_VERSION,
    )


def _seed_rehearsal_copy_from_before(
    workspace: Union[Path, str],
    *,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> BudgetDocument:
    """Private helper: reset the pinned rehearsal copy from the before fixture.

    Not part of the public API (leading underscore; omitted from ``__all__``).
    Sources are read-only. Writes only ``DEFAULT_BUDGET_REHEARSAL_RELPATH``.
    No caller-chosen relpaths and no free-text notes overrides.
    """
    before_rel = DEFAULT_BUDGET_BEFORE_RELPATH
    rehearsal_rel = DEFAULT_BUDGET_REHEARSAL_RELPATH
    _assert_distinct_paths(
        before_rel,
        rehearsal_rel,
        label="before_relpath must differ from rehearsal_relpath",
    )
    ws = resolve_workspace(workspace)
    try:
        assert_proposal_target_path_safe(ws, before_rel, must_exist=True)
        assert_proposal_target_path_safe(ws, rehearsal_rel, must_exist=False)
    except OnlyWhenSnapshotError as exc:
        detail = _budget_snapshot_refusal_detail(
            exc, relpath=rehearsal_rel, byte_limit=byte_limit
        )
        seed_path_failure: Optional[OnlyWhenBudgetError] = (
            _budget_error_without_chain(f"path safety refused: {detail}")
        )
    else:
        seed_path_failure = None
    if seed_path_failure is not None:
        raise seed_path_failure

    source = load_budget_document_nofollow(
        ws, before_rel, byte_limit=byte_limit
    )
    # Preserve source notes exactly — no free-text override surface.
    seeded = BudgetDocument(
        schema=source.schema,
        currency=source.currency,
        planned_annual_total_eur=source.planned_annual_total_eur,
        categories=source.categories,
        notes=source.notes,
    )
    out_payload = seeded.to_dict()
    out_bytes = _budget_json_bytes(out_payload)
    if len(out_bytes) > byte_limit:
        raise OnlyWhenBudgetError(
            f"rehearsal seed output exceeds per-file byte_limit ({byte_limit}); "
            "refusing before mutation"
        )
    _after_rehearsal_sources_loaded(ws)
    _atomic_write_rehearsal_json(ws, out_payload, byte_limit=byte_limit)
    return seeded
