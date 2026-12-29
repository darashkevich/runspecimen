"""OnlyWhen budget proposal + rehearsal-on-copy (OW-M1-06).

Typed budget patch (€35→€40 subscriptions limit / €1200→€1205 planned
annual total), proposal card fields, and a rehearsal writer that mutates
only an app-owned rehearsal copy.

No model calls. No network. Never mutates the real before-file or user
sources from the rehearsal path. Does not weaken TTY ``APPROVE``, the
read-only dashboard, or protected-mode coverage refusals. Agents never
type ``APPROVE`` or pass ``--human-invoked``.

Opening a proposal card never marks Activity as verified (threat-model
T10). User-visible finding text on cards goes through
``onlywhen_findings`` validators and canonical prose order (T13).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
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
    Finding,
    KNOWN_ISO4217_CODES,
    OnlyWhenFindingError,
    assert_evidence_bound,
    assert_user_visible_finding_text,
    evidence_index_from_charge_rows,
    finding_from_dict,
    finding_prose_display_lines as _finding_prose_display_lines,
    serialize_finding,
)
from runspecimen.onlywhen_findings import (  # noqa: PLC2701 — shared T13 helpers; semantics unchanged
    _ALIAS_CURRENCY_CODE_AMOUNT_RE as _BUDGET_ALIAS_CURRENCY_CODE_AMOUNT_RE,
    _alias_has_disallowed_currency_code_amount as _budget_alias_has_disallowed_currency_code_amount,
    _ALIAS_CURRENCY_SYMBOL_AMOUNT_RE as _BUDGET_ALIAS_CURRENCY_SYMBOL_AMOUNT_RE,
    _ALIAS_MONEY_AMOUNT_RE as _BUDGET_ALIAS_MONEY_AMOUNT_RE,
    _FINDING_ID_GLUED_CURRENCY_AMOUNT_RE as _BUDGET_ID_GLUED_CURRENCY_AMOUNT_RE,
    _contiguous_window_forbidden_hit as _finding_contiguous_window_forbidden_hit,
    _ordered_pairs_forbidden_hit as _finding_ordered_pairs_forbidden_hit,
    _require_finding_id as _finding_require_finding_id,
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

# Minimal Activity vocabulary for this ticket. Full authorize→execute→verify
# machine is OW-M1-08; here we only need "opened card ≠ verified".
ACTIVITY_STATE_PROPOSED = "proposed"
ACTIVITY_STATE_CARD_OPENED = "card_opened"
ACTIVITY_STATE_REHEARSED = "rehearsed"
ACTIVITY_STATE_AWAITING_AUTH = "awaiting_auth"
ACTIVITY_STATE_VERIFIED = "verified"
ACTIVITY_STATES = frozenset(
    {
        ACTIVITY_STATE_PROPOSED,
        ACTIVITY_STATE_CARD_OPENED,
        ACTIVITY_STATE_REHEARSED,
        ACTIVITY_STATE_AWAITING_AUTH,
        ACTIVITY_STATE_VERIFIED,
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

def _install_outcome_check_seal() -> tuple[
    Callable[["OutcomeCheckSuccess"], object],
    Callable[[object, str, int], bool],
]:
    """Mint/verify verified-Activity seals without an importable marker (T10).

    Auth metadata lives in a per-process closure registry keyed by seal
    identity. Importing module-private names is not enough to forge
    ``state=verified``. Same-process residual: a caller that can inspect
    this function's ``__closure__`` cells (or otherwise mutate process
    memory) can still plant a registry entry — accepted residual. The
    public ``OutcomeCheckSuccess`` mint remains the M1-07/08 residual.
    """
    import weakref

    registry: weakref.WeakKeyDictionary[object, tuple[str, str, int]] = (
        weakref.WeakKeyDictionary()
    )

    class _OutcomeCheckSeal:
        __slots__ = ("__weakref__",)

    def mint(result: OutcomeCheckSuccess) -> object:
        if not isinstance(result, OutcomeCheckSuccess):
            raise OnlyWhenBudgetError(
                "outcome seal requires an OutcomeCheckSuccess result object"
            )
        seal = _OutcomeCheckSeal()
        registry[seal] = (
            result.proposal_id,
            result.verify_receipt_sha256,
            result.contract_version,
        )
        return seal

    def matches(seal: object, proposal_id: str, contract_version: int) -> bool:
        if seal is None or not isinstance(seal, _OutcomeCheckSeal):
            return False
        try:
            meta = registry.get(seal)
        except TypeError:
            # Non-weakrefable impostors fail closed.
            return False
        if meta is None:
            return False
        sealed_proposal_id, _digest, sealed_contract_version = meta
        return (
            sealed_proposal_id == proposal_id
            and sealed_contract_version == contract_version
        )

    return mint, matches


_seal_outcome_check_success, _outcome_seal_matches = _install_outcome_check_seal()


__all__ = [
    "ACTIVITY_STATE_AWAITING_AUTH",
    "ACTIVITY_STATE_CARD_OPENED",
    "ACTIVITY_STATE_PROPOSED",
    "ACTIVITY_STATE_REHEARSED",
    "ACTIVITY_STATE_VERIFIED",
    "ACTIVITY_STATES",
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
    "OutcomeCheckSuccess",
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
    "activity_view_from_outcome_check_success",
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


# Same ISO 4217 set the shared currency↔amount detector covers (not a
# 6-code subset that lets ``12 CAD`` / ``AUD 12`` skip the regex path).
_BUDGET_CURRENCY_CODE_HINTS = tuple(
    sorted({code.casefold() for code in KNOWN_ISO4217_CODES})
)
_BUDGET_CURRENCY_SYMBOL_HINTS = frozenset("€$£¥₹₩")
# Budget notes/labels are a no-evidence surface: do **not** inherit the
# merchant-alias ordinary-word allowlist (``Euro`` / ``Euros`` / ``Eurostore`` /
# ``Euronics``). Also catch prefixed dollars and word currency names that the
# shared ISO/symbol gates miss (``12 US$``, ``Paid 40 Euro``, ``12 Dollars``).
# Include ``A$`` (AUD) with the other prefixed dollars; case-insensitive so
# ``us$`` / ``a$`` / ``Au$`` match the same as ``US$`` / ``A$`` / ``AU$``.
_BUDGET_PREFIXED_DOLLAR_ALT = r"(?:US|CA|AU|HK|NZ|S|R|A)\$"
_BUDGET_WORD_CURRENCY_ALT = r"(?:Euros?|Dollars?|Pounds?)"
# Trailing alnum after ``$`` is allowed so billing suffixes
# (``12 US$monthly`` / ``12CA$monthly`` / ``A$per``) still refuse.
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


def _budget_text_may_contain_money(text: str) -> bool:
    """O(n) prefilter: True only when a money regex could possibly match.

    Digit-only / plain-label strings (``\"1\"*n``, ``Groceries``) return False
    without running currency regexes. Code hints cover every
    ``KNOWN_ISO4217_CODES`` entry so CAD/AUD/CHF/… cannot bypass the shared
    detector. Word-currency / prefixed-dollar hints cover budget-only arms.

    All budget money-amount detectors require at least one digit, so
    digitless strings (``\"EUR \" + \"A\"*n``) return False after a linear
    scan and never enter the ISO letter-prefix matcher.
    """
    if not any(ch.isdigit() for ch in text):
        return False
    if any(ch in _BUDGET_CURRENCY_SYMBOL_HINTS for ch in text):
        return True
    if "." in text or "," in text:
        # Decimal money form ``\\d+[.,]\\d{2}`` needs a separator + digit
        # (digit presence already confirmed above).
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
    """True when *text* carries an explicit / currency-adjacent money surface.

    Reuses findings' full ISO currency↔amount gates (any-non-alnum sep, letter+
    ISO-with-uppercase, glued digit+ISO+letters) so budget notes/labels match
    #130 merchant-alias refusals for ISO/symbol forms. Adds budget-only arms
    for word currencies (``Euro`` / ``Euros`` / ``Dollars`` / ``Pounds``) and
    prefixed dollars (``US$`` / ``CA$`` / ``AU$`` / ``HK$`` / ``NZ$`` / ``S$`` /
    ``R$``) that merchant aliases intentionally allow as ordinary words.
    Identifier-safe code bounds still catch ``12 EUR_monthly``. Does **not**
    join space-separated digit groups without a currency marker, so
    ``Q4 2026 planning`` is not treated as money. Findings-prose money
    extraction is intentionally not used here (it space-groups).

    Any currency symbol (``$`` / ``€`` / ``£`` / …) refuses on this no-evidence
    surface even when digits are separated by words (``$ amount 12``) or absent
    (``Subscriptions $``). Prefilter is linear-time so large digit-only notes
    stay O(n). The shared detector covers every known ISO code (not a
    EUR/USD-only subset).
    """
    nfkc = unicodedata.normalize("NFKC", text)
    if any(ch in _BUDGET_CURRENCY_SYMBOL_HINTS for ch in nfkc):
        return True
    if not _budget_text_may_contain_money(nfkc):
        return False
    return (
        _BUDGET_ALIAS_MONEY_AMOUNT_RE.search(nfkc) is not None
        # Use the #130 filter (not raw search) so ordinary merchant stems
        # like ``Area 51 Eurostore`` stay intact while digit-surrounded ISO
        # (``12EUR34``) and billing suffixes still refuse.
        or _budget_alias_has_disallowed_currency_code_amount(nfkc)
        or _BUDGET_ALIAS_CURRENCY_SYMBOL_AMOUNT_RE.search(nfkc) is not None
        or _BUDGET_PREFIXED_DOLLAR_AMOUNT_RE.search(nfkc) is not None
        or _BUDGET_WORD_CURRENCY_AMOUNT_RE.search(nfkc) is not None
    )


def _assert_budget_visible_text(text: Any, label: str) -> str:
    """Fail-closed gate for rehearsal document notes / category labels.

    Reuses finding user-visible allowlist + claim-skeleton checks. Budget
    documents have no evidence index, so currency-adjacent / explicit money
    surfaces are refused (cannot be bound). Space-separated digit groups
    without a currency marker (``Q4 2026 planning``) are not money. Plain
    labels such as ``Groceries`` / ``Cafés (Lisboa)`` remain accepted.
    """
    value = _require_str(text, label)
    try:
        cleaned = assert_user_visible_finding_text(value, label=label)
    except OnlyWhenFindingError:
        # Amount-free wrapper: Finding messages may name money figures.
        raise OnlyWhenBudgetError(
            f"{label} failed user-visible text validation"
        ) from None
    if _budget_visible_text_has_money_surface(cleaned):
        raise OnlyWhenBudgetError(f"{label} must not contain money figures")
    return cleaned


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
        currency = _require_str(self.currency, "currency").upper()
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

    Findings are carried as validated ``Finding`` objects (rebuilt via
    ``finding_from_dict`` in ``__post_init__``). Display prose is **always**
    derived with ``finding_prose_display_lines`` (T13) — never stored or
    accepted as raw split fields.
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

        rebuilt: list[Finding] = []
        # Raise outside except so amount-bearing Finding errors are not chained.
        rebuild_failure: Optional[OnlyWhenBudgetError] = None
        for index, finding in enumerate(self.findings):
            if not isinstance(finding, Finding):
                raise OnlyWhenBudgetError(
                    f"findings[{index}] must be a Finding (got {type(finding).__name__})"
                )
            try:
                # Round-trip through findings validators (same structural gate as
                # sibling OW-M1-10): serialize → finding_from_dict rebuilds and
                # re-runs allowlist / joint skeleton checks.
                payload = serialize_finding(finding)
                rebuilt.append(finding_from_dict(payload))
                # Derive T13 lines now so construction fails closed on gate bugs.
                _finding_prose_display_lines(rebuilt[-1])
            except OnlyWhenFindingError:
                rebuild_failure = _amount_free_findings_validator_error(
                    f"findings[{index}] failed findings validators"
                )
                break
        if rebuild_failure is not None:
            raise rebuild_failure

        # Cross-finding T13: joint skeleton over the card's rendered line
        # sequence (adjacent findings can otherwise form banned claims).
        card_lines: list[tuple[str, str]] = []
        prose_failure: Optional[OnlyWhenBudgetError] = None
        for finding in rebuilt:
            try:
                card_lines.extend(_finding_prose_display_lines(finding))
            except OnlyWhenFindingError:
                prose_failure = _amount_free_findings_validator_error(
                    "finding prose display failed"
                )
                break
        if prose_failure is not None:
            raise prose_failure
        _assert_card_rendered_claim_skeleton(card_lines)

        object.__setattr__(self, "proposal_id", proposal_id)
        object.__setattr__(self, "proposal_revision", revision)
        object.__setattr__(self, "target_path", target_path)
        object.__setattr__(self, "target_sha256", target_sha.lower())
        object.__setattr__(self, "expires_at_unix", expires)
        object.__setattr__(self, "approval_method", method)
        object.__setattr__(self, "operation", operation)
        object.__setattr__(self, "contract_version", contract_version)
        object.__setattr__(self, "findings", tuple(rebuilt))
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
        """T13 display lines derived from attached Findings (never stored)."""
        lines: list[tuple[str, str]] = []
        prose_failure: Optional[OnlyWhenBudgetError] = None
        for finding in self.findings:
            try:
                lines.extend(_finding_prose_display_lines(finding))
            except OnlyWhenFindingError:
                prose_failure = _amount_free_findings_validator_error(
                    "finding prose display failed"
                )
                break
        if prose_failure is not None:
            raise prose_failure
        _assert_card_rendered_claim_skeleton(lines)
        return tuple(lines)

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


@dataclass(frozen=True)
class ActivityView:
    """Minimal Activity surface for proposal-card open semantics (not verified).

    ``state=verified`` / ``verified=True`` is sealed: construction and
    ``dataclasses.replace`` require a seal minted only by
    ``activity_view_from_outcome_check_success`` (closure registry; importing
    module-private names is not enough to forge).
    """

    schema_version: int
    proposal_id: str
    state: str
    verified: bool
    card_opened: bool
    contract_version: int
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
        # Card-open / proposed / rehearsed states must never claim verified.
        if state != ACTIVITY_STATE_VERIFIED and self.verified:
            raise OnlyWhenBudgetError(
                f"activity state {state!r} must not set verified=True"
            )
        if state == ACTIVITY_STATE_VERIFIED and not self.verified:
            raise OnlyWhenBudgetError(
                "verified activity state requires verified=True"
            )
        contract_version = _require_int(self.contract_version, "contract_version")
        if contract_version != CURRENT_CONTRACT_VERSION:
            raise OnlyWhenBudgetError(
                f"contract_version must be {CURRENT_CONTRACT_VERSION}"
            )

        seal = self._outcome_seal
        if state == ACTIVITY_STATE_VERIFIED:
            if not _outcome_seal_matches(seal, proposal_id, contract_version):
                raise OnlyWhenBudgetError(
                    "verified Activity requires a sealed OutcomeCheckSuccess "
                    "from activity_view_from_outcome_check_success"
                )
        elif seal is not None:
            raise OnlyWhenBudgetError(
                "non-verified Activity must not carry an outcome seal"
            )

        object.__setattr__(self, "proposal_id", proposal_id)
        object.__setattr__(self, "state", state)
        object.__setattr__(self, "contract_version", contract_version)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": SCHEMA_KIND_ACTIVITY_VIEW,
            "schema_version": self.schema_version,
            "proposal_id": self.proposal_id,
            "state": self.state,
            "verified": self.verified,
            "card_opened": self.card_opened,
            "contract_version": self.contract_version,
        }


@dataclass(frozen=True)
class OutcomeCheckSuccess:
    """Successful Outcome Check / verify receipt (cannot forge with a bare bool).

    Public Activity verified transitions require this typed result. A caller
    cannot pass ``outcome_check_passed=True`` alone.
    """

    proposal_id: str
    verify_receipt_sha256: str
    contract_version: int = CURRENT_CONTRACT_VERSION

    def __post_init__(self) -> None:
        proposal_id = _require_str(self.proposal_id, "proposal_id")
        digest = _require_str(self.verify_receipt_sha256, "verify_receipt_sha256")
        if len(digest) != 64 or any(
            ch not in "0123456789abcdef" for ch in digest.lower()
        ):
            raise OnlyWhenBudgetError(
                "verify_receipt_sha256 must be a 64-char hex digest"
            )
        contract_version = _require_int(self.contract_version, "contract_version")
        if contract_version != CURRENT_CONTRACT_VERSION:
            raise OnlyWhenBudgetError(
                f"contract_version must be {CURRENT_CONTRACT_VERSION}"
            )
        object.__setattr__(self, "proposal_id", proposal_id)
        object.__setattr__(self, "verify_receipt_sha256", digest.lower())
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
        _BUDGET_ALIAS_MONEY_AMOUNT_RE.search(value) is not None
        or _BUDGET_ALIAS_CURRENCY_CODE_AMOUNT_RE.search(value) is not None
        or _BUDGET_ALIAS_CURRENCY_SYMBOL_AMOUNT_RE.search(value) is not None
        or _BUDGET_ID_GLUED_CURRENCY_AMOUNT_RE.search(value) is not None
        or _budget_visible_text_has_money_surface(value)
    ):
        raise OnlyWhenBudgetError(f"{label} must not contain money figures")
    try:
        assert_user_visible_finding_text(value, label=label)
    except OnlyWhenFindingError:
        raise OnlyWhenBudgetError(
            f"{label} failed user-visible text validation"
        ) from None
    return value


def _require_int(obj: Any, label: str) -> int:
    if isinstance(obj, bool) or not isinstance(obj, int):
        raise OnlyWhenBudgetError(f"{label} must be a JSON integer")
    return obj


# Unix time bounds: reject negatives and absurdly large clocks (fail closed).
_MIN_UNIX_CLOCK = 0
_MAX_UNIX_CLOCK = 4_102_444_800  # 2100-01-01 UTC


def _require_unix_clock(value: Any, label: str = "now_unix") -> int:
    """Require a finite non-negative unix clock integer (fail closed)."""
    if isinstance(value, bool) or not isinstance(value, int):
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


def _map_card_prose_finding_error(exc: BaseException) -> OnlyWhenBudgetError:
    """Map Finding prose errors to amount-free card messages by class.

    Do not echo inner Finding text (may contain arithmetic amounts). Allowlist
    and length failures must not be labeled as forbidden-claim hits.
    """
    msg = str(exc).lower()
    if "disallowed character" in msg:
        return OnlyWhenBudgetError("card finding prose failed allowlist")
    if "exceeds max length" in msg:
        return OnlyWhenBudgetError("card finding prose exceeds max length")
    if "forbidden claim" in msg:
        return OnlyWhenBudgetError(
            "card finding prose jointly contains forbidden claim language"
        )
    return OnlyWhenBudgetError("card finding prose failed findings validators")


def _assert_card_rendered_claim_skeleton(
    lines: Sequence[tuple[str, str]],
) -> None:
    """Joint T13 check over the card's actual rendered line sequence.

    Per-finding gates already cover one Finding. Proposal cards concatenate
    multiple findings' display lines; banned claims must not form across
    findings. Coverage matches onlywhen_findings joint prose: full concat /
    contiguous windows (near-linear via ``_contiguous_window_forbidden_hit``)
    **and** ordered pairs in **both concat directions**, so an intervening
    alphanumeric field cannot bypass the gate (e.g. step label \"Verified\" +
    later title \"savings\" with ``fb-x`` between them, or the reverse order).

    ``finding_id`` lines additionally refuse currency-adjacent / explicit money
    surfaces via the same gates as ``_require_finding_id`` (including glued
    ``savedeur999`` / ``saved-999eurx``) — claim templates may contain bound
    money, but ids must not.
    """
    texts = [text for _field, text in lines]
    # Per-line allowlist / length / claim (amount-free mapped errors).
    line_failure: Optional[OnlyWhenBudgetError] = None
    for field, text in lines:
        if field == "finding_id":
            # Align with findings ``_require_finding_id`` money/format gates so
            # the card precheck is not a weaker layer than Finding construction.
            try:
                _finding_require_finding_id(text, "finding_id")
            except OnlyWhenFindingError as exc:
                err = str(exc).lower()
                if "money" in err:
                    line_failure = OnlyWhenBudgetError(
                        "card finding_id must not contain money figures"
                    )
                else:
                    line_failure = _map_card_prose_finding_error(exc)
                break
        try:
            assert_user_visible_finding_text(text, label="card.finding_prose")
        except OnlyWhenFindingError as exc:
            line_failure = _map_card_prose_finding_error(exc)
            break
    if line_failure is not None:
        raise line_failure
    # Near-linear joint claim surface (replaces cubic window loop).
    window_hit = _finding_contiguous_window_forbidden_hit(texts)
    if window_hit is not None:
        # window_hit is a claim token (not arithmetic); keep for diagnostics.
        raise OnlyWhenBudgetError(
            "card finding prose jointly contains forbidden claim language "
            f"{window_hit!r}"
        )
    pair_hit = _finding_ordered_pairs_forbidden_hit(texts)
    if pair_hit is not None:
        raise OnlyWhenBudgetError(
            "card finding prose jointly contains forbidden claim language "
            f"{pair_hit!r} (ordered pair across render sequence)"
        )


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


def _collapse_title_whitespace(title: str) -> str:
    """NFKC + combining-mark fold + whitespace collapse for seal matching.

    Starts from the same NFKC surface as
    ``onlywhen_findings._normalize_claim_template_surface`` (so fullwidth
    Latin matches), then strips Mn/Me marks after NFKD so acute / accent
    evasions such as ``t\\u00f3tal`` still compare as ``total``.
    """
    nfkc = unicodedata.normalize("NFKC", str(title))
    nfkd = unicodedata.normalize("NFKD", nfkc)
    folded = "".join(
        ch for ch in nfkd if unicodedata.category(ch) not in {"Mn", "Me"}
    )
    return " ".join(folded.split())


# English month names (full + common abbreviations) + ``monthly`` for
# monthly-total claim surfaces. Longest-first so ``september`` wins over
# ``sep`` / ``sept``. Abbreviations catch ``nov-total-2026``.
_MONTH_NAME_TO_NUM: Mapping[str, str] = {
    "january": "01",
    "jan": "01",
    "february": "02",
    "feb": "02",
    "march": "03",
    "mar": "03",
    "april": "04",
    "apr": "04",
    "may": "05",
    "june": "06",
    "jun": "06",
    "july": "07",
    "jul": "07",
    "august": "08",
    "aug": "08",
    "september": "09",
    "sept": "09",
    "sep": "09",
    "october": "10",
    "oct": "10",
    "november": "11",
    "nov": "11",
    "december": "12",
    "dec": "12",
}
_MONTH_NAMES_ALT = "|".join(
    sorted(_MONTH_NAME_TO_NUM, key=len, reverse=True)
)
_MONTH_OR_MONTHLY_ALT = rf"(?:{_MONTH_NAMES_ALT}|monthly)"
# Non-empty separators between intervening tokens keep matching linear
# (empty-capable ``[\s\-_.]*`` before ``[a-z0-9]+`` caused catastrophic
# backtracking on long ids like ``november-household-subscriptions-2026``).
# Final ``(?:SEP+|ε)`` still allows glued ``novembertotal`` / ``observedtotal``.
_CLAIM_SEP_PLUS = r"[\s\-_.]+"
# ``total`` / ``totals`` with optional glued year suffix (``november-total2026``).
_TOTAL_WORD = r"totals?(?:\d{4})?"
# ``Observed total(s)`` / ``Observed {Month} total(s)`` / glued equivalents
# across claim surfaces (title, summary, step labels, finding_id). Allow
# multiple intervening alnum tokens (including year digits) so
# ``observed-november-2026-total`` cannot skip the completeness seal.
# Word-bounded so ``observation only`` does not false-trigger.
_OBSERVED_TOTAL_CLAIM_RE = re.compile(
    rf"(?<![a-z0-9])observed(?:{_CLAIM_SEP_PLUS}[a-z0-9]+)*"
    rf"(?:{_CLAIM_SEP_PLUS}|){_TOTAL_WORD}(?![a-z0-9])",
    re.IGNORECASE,
)
# Equivalent monthly-total claims without the word ``observed``:
# ``{Month} total(s)`` / ``monthly total(s)`` / ``novembertotal`` /
# ``november total 2026`` / ``nov-total-2026``.
_MONTHLY_TOTAL_CLAIM_RE = re.compile(
    rf"(?<![a-z0-9])(?:{_MONTH_OR_MONTHLY_ALT})"
    rf"(?:{_CLAIM_SEP_PLUS}[a-z0-9]+)*(?:{_CLAIM_SEP_PLUS}|)"
    rf"{_TOTAL_WORD}(?![a-z0-9])",
    re.IGNORECASE,
)
# ``total-for-november-2026`` / ``total november`` (total before month).
_TOTAL_THEN_MONTH_CLAIM_RE = re.compile(
    rf"(?<![a-z0-9]){_TOTAL_WORD}"
    rf"(?:{_CLAIM_SEP_PLUS}[a-z0-9]+)*(?:{_CLAIM_SEP_PLUS}|)"
    rf"(?:{_MONTH_OR_MONTHLY_ALT})(?![a-z0-9])",
    re.IGNORECASE,
)
# ``2026-11-total`` / ``2026.11.total`` numeric calendar period + total.
_NUMERIC_PERIOD_TOTAL_CLAIM_RE = re.compile(
    rf"(?<![a-z0-9])\d{{4}}{_CLAIM_SEP_PLUS}\d{{1,2}}"
    rf"(?:{_CLAIM_SEP_PLUS}[a-z0-9]+)*(?:{_CLAIM_SEP_PLUS}|)"
    rf"{_TOTAL_WORD}(?![a-z0-9])",
    re.IGNORECASE,
)
# ``total-2026-11`` / ``total-for-2026-11`` (total before numeric period).
_TOTAL_THEN_NUMERIC_PERIOD_CLAIM_RE = re.compile(
    rf"(?<![a-z0-9]){_TOTAL_WORD}"
    rf"(?:{_CLAIM_SEP_PLUS}[a-z0-9]+)*(?:{_CLAIM_SEP_PLUS}|)"
    rf"\d{{4}}{_CLAIM_SEP_PLUS}\d{{1,2}}(?![a-z0-9])",
    re.IGNORECASE,
)
# ``11-2026-total`` / ``11_2026_total`` month-before-year numeric period.
_NUMERIC_MY_PERIOD_TOTAL_CLAIM_RE = re.compile(
    rf"(?<![a-z0-9])\d{{1,2}}{_CLAIM_SEP_PLUS}\d{{4}}"
    rf"(?:{_CLAIM_SEP_PLUS}[a-z0-9]+)*(?:{_CLAIM_SEP_PLUS}|)"
    rf"{_TOTAL_WORD}(?![a-z0-9])",
    re.IGNORECASE,
)
# ``total-11-2026`` / ``total_11_2026`` (total before month-year).
_TOTAL_THEN_NUMERIC_MY_PERIOD_CLAIM_RE = re.compile(
    rf"(?<![a-z0-9]){_TOTAL_WORD}"
    rf"(?:{_CLAIM_SEP_PLUS}[a-z0-9]+)*(?:{_CLAIM_SEP_PLUS}|)"
    rf"\d{{1,2}}{_CLAIM_SEP_PLUS}\d{{4}}(?![a-z0-9])",
    re.IGNORECASE,
)
# After a glued YYYYMM/MMYYYY token, optional intervening alnum + ``total``.
# Used while scanning *every* six-digit token so a preceding reference
# (``ref-123456-202611-total``) cannot hide the valid period.
_AFTER_GLUED_PERIOD_TOTAL_RE = re.compile(
    rf"^(?:{_CLAIM_SEP_PLUS}[a-z0-9]+)*(?:{_CLAIM_SEP_PLUS}|)"
    rf"{_TOTAL_WORD}(?![a-z0-9])",
    re.IGNORECASE,
)
# ``total202611`` / ``total_202611`` / ``total-112026`` (total before glued).
# Note: do not use a single greedy ``(SEP alnum)* SEP? (dddddd)`` matcher —
# it would skip a valid ``YYYYMM`` / ``MMYYYY`` to capture a later reference
# number (``total-202611-ref-123456``). Callers scan six-digit tokens after
# each ``total`` word instead (see ``_surface_claims_observed_total``).
_TOTAL_WORD_BOUNDARY_RE = re.compile(
    rf"(?<![a-z0-9]){_TOTAL_WORD}(?![a-z0-9])",
    re.IGNORECASE,
)
# Fully glued ``observednovembertotal`` / ``observedtotal`` (no separators).
_GLUED_OBSERVED_MONTH_TOTAL_RE = re.compile(
    rf"(?<![a-z0-9])observed(?:{_MONTH_OR_MONTHLY_ALT})?{_TOTAL_WORD}"
    rf"(?![a-z0-9])",
    re.IGNORECASE,
)
# Claim calendar years must look like real planning years so money majors
# (``€1026.00`` / ``€1000.03``) cannot invent ``1026-11`` / ``1000-03``.
_CLAIM_YEAR_MIN = 2000
_CLAIM_YEAR_MAX = 2100
_CLAIM_YEAR_TOKEN_RE = re.compile(r"(?<![a-z0-9])(\d{4})(?![a-z0-9])")
_CLAIM_MONTH_TOKEN_RE = re.compile(
    rf"(?<![a-z0-9])({_MONTH_NAMES_ALT})(?![a-z0-9])",
    re.IGNORECASE,
)
_CLAIM_NUMERIC_YM_RE = re.compile(
    rf"(?<![a-z0-9])(\d{{4}}){_CLAIM_SEP_PLUS}(\d{{1,2}})(?![a-z0-9])"
)
_CLAIM_NUMERIC_MY_RE = re.compile(
    rf"(?<![a-z0-9])(\d{{1,2}}){_CLAIM_SEP_PLUS}(\d{{4}})(?![a-z0-9])"
)
# Glued ``YYYYMM`` / ``MMYYYY`` (``202611`` / ``112026``); month/year validated.
_CLAIM_GLUED_SIX_DIGIT_RE = re.compile(r"(?<![a-z0-9])(\d{6})(?![a-z0-9])")
_CLAIM_LETTER_DIGIT_SPLIT_RE = re.compile(r"([A-Za-z])(\d)|(\d)([A-Za-z])")
# Core claim tokens always expanded when glued (``observednovember`` /
# ``novembertotal``). Month names (full + abbrev) use a separate pass that
# only splits at left token boundaries when the right side is a claim stem
# (``novcharges`` / ``novembertotal``) — not inside ordinary merchants
# (``Juneberry`` / ``Marchesa`` / ``Walmart`` / ``Decathlon``).
_CLAIM_CORE_BOUNDARY_RE = re.compile(
    r"(?:observed|monthly|totals?)",
    re.IGNORECASE,
)
_CLAIM_MONTH_BOUNDARY_RE = re.compile(
    rf"(?:{_MONTH_NAMES_ALT})",
    re.IGNORECASE,
)
# After a *full* month name, optional glued alnum + sep-tokens then
# ``total`` — closes ``novembersubscriptions-total`` / ``novemberfoo-total``
# / ``mayxyz-total`` without enumerating stems. Ordinary merchants
# (``Juneberry`` / ``Marchesa``) lack a trailing total.
_AFTER_MONTH_TOTAL_CLAIM_RE = re.compile(
    rf"^(?:[a-z0-9]+)?(?:{_CLAIM_SEP_PLUS}[a-z0-9]+)*(?:{_CLAIM_SEP_PLUS}|)"
    rf"{_TOTAL_WORD}(?![a-z0-9])",
    re.IGNORECASE,
)
# ``total-novembersubscriptions`` / ``total novembersubscriptions``: total
# leads the month so the glued month compound still expands.
_BEFORE_MONTH_TOTAL_CLAIM_RE = re.compile(
    rf"(?<![a-z0-9]){_TOTAL_WORD}"
    rf"(?:{_CLAIM_SEP_PLUS}[a-z0-9]+)*(?:{_CLAIM_SEP_PLUS}|)$",
    re.IGNORECASE,
)
# Prefix abbreviations that can sit at the start of ordinary words
# (``mar``/``market``, ``dec``/``decathlon``, ``nov``/``novelty``). These
# still need an explicit claim-stem check so ``novcharges-total`` expands
# while ``market`` does not invent March. Full month names use the
# generic anything→total rule above (no stem list).
_MONTH_PREFIX_ABBREVS: frozenset[str] = frozenset(
    {
        "jan",
        "feb",
        "mar",
        "apr",
        "jun",
        "jul",
        "aug",
        "sep",
        "sept",
        "oct",
        "nov",
        "dec",
    }
)
_CLAIM_MONTH_ABBREV_RIGHT_STEMS: frozenset[str] = frozenset(
    {
        "total",
        "totals",
        "charges",
        "charge",
        "spending",
        "spend",
        "observed",
        "monthly",
        "bills",
        "bill",
        "payments",
        "payment",
        "fees",
        "fee",
        "expenses",
        "expense",
        "costs",
        "cost",
        "debits",
        "debit",
        "receipts",
        "receipt",
        "outlays",
        "outlay",
        "purchases",
        "purchase",
    }
)


def _plausible_claim_year(year: str) -> bool:
    """True when *year* is a plausible budget/planning calendar year."""
    try:
        value = int(year)
    except (TypeError, ValueError):
        return False
    return _CLAIM_YEAR_MIN <= value <= _CLAIM_YEAR_MAX


def _parse_glued_six_digit_period(six: str) -> Optional[str]:
    """Return ``YYYY-MM`` when *six* is valid glued ``YYYYMM`` or ``MMYYYY``.

    Prefers ``YYYYMM`` when that interpretation is valid; otherwise tries
    ``MMYYYY``. Unrelated 6-digit runs (invalid month/year) return ``None``.
    """
    if len(six) != 6 or not six.isdigit():
        return None
    year_ym, month_ym = six[:4], six[4:]
    if _plausible_claim_year(year_ym):
        month_num = int(month_ym)
        if 1 <= month_num <= 12:
            return f"{year_ym}-{month_num:02d}"
    month_my, year_my = six[:2], six[2:]
    if _plausible_claim_year(year_my):
        month_num = int(month_my)
        if 1 <= month_num <= 12:
            return f"{year_my}-{month_num:02d}"
    return None


# Broad year band used only to detect period-*shaped* (incl. invalid/OOR)
# compact tokens so ``202613`` / ``199912`` / ``194912`` / ``220012`` /
# ``122200`` fail closed instead of vanishing. Cover 19xx–22xx planning-era
# years (incl. ``22xx`` YYYYMM and ``12yyyy`` MMYYYY shapes).
_PERIOD_SHAPE_YEAR_MIN = 1900
_PERIOD_SHAPE_YEAR_MAX = 2299


def _glued_six_digit_looks_like_calendar_period(six: str) -> bool:
    """True when *six* is shaped like YYYYMM/MMYYYY (valid or invalid).

    Reference-like runs (``123456`` / ``000123``) stay False so they do not
    invent period defects beside a real ``202611`` claim. Out-of-range but
    period-shaped years (``194912`` / ``215013``) return True so the defect
    gate can refuse them.
    """
    if len(six) != 6 or not six.isdigit():
        return False
    year_ym = int(six[:4])
    month_ym = int(six[4:])
    if (
        _PERIOD_SHAPE_YEAR_MIN <= year_ym <= _PERIOD_SHAPE_YEAR_MAX
        and 0 <= month_ym <= 99
    ):
        return True
    month_my = int(six[:2])
    year_my = int(six[2:])
    if (
        0 <= month_my <= 99
        and _PERIOD_SHAPE_YEAR_MIN <= year_my <= _PERIOD_SHAPE_YEAR_MAX
    ):
        return True
    return False


_CURRENCY_SYMBOLS_FOR_PERIOD = frozenset("€$£¥₹₩")


def _digit_run_is_monetary_amount(folded: str, start: int, end: int) -> bool:
    """True when digits ``folded[start:end]`` are a money major / amount.

    Covers any digit length with ``.dd`` / ``,ddd.dd`` / a leading currency
    symbol so ``€202612.00`` / ``202585.00`` / ``€202,612.00`` cannot invent
    calendar periods.
    """
    if start < 0 or end <= start or end > len(folded):
        return False
    # Currency symbol immediately before the digit run (optional space).
    probe = start - 1
    while probe >= 0 and folded[probe] in " \t":
        probe -= 1
    if probe >= 0 and folded[probe] in _CURRENCY_SYMBOLS_FOR_PERIOD:
        return True
    if end >= len(folded):
        return False
    ch = folded[end]
    # ``NNNN.CC`` / ``NNNNNN.CC`` money majors (any digit length).
    if ch == ".":
        frac = folded[end + 1 : end + 3]
        if len(frac) == 2 and frac.isdigit():
            if end + 3 >= len(folded) or not folded[end + 3].isdigit():
                return True
        return False
    # Thousands grouping ``202,612.00`` / ``1,234``.
    if ch == ",":
        rest = folded[end + 1 :]
        if re.match(r"\d{3}(?:,\d{3})*(?:\.\d{2})?(?!\d)", rest):
            return True
    return False


def _year_token_looks_like_money_major(folded: str, end: int) -> bool:
    """True when a 4-digit token is the major of a ``NNNN.CC`` money amount."""
    # Prefer the shared any-length money detector (start unknown → scan back).
    start = end - 4
    if start >= 0 and folded[start:end].isdigit():
        return _digit_run_is_monetary_amount(folded, start, end)
    if end >= len(folded) or folded[end] != ".":
        return False
    frac = folded[end + 1 : end + 3]
    if len(frac) != 2 or not frac.isdigit():
        return False
    return end + 3 >= len(folded) or not folded[end + 3].isdigit()


def _expand_glued_letter_digit_boundaries(text: str) -> str:
    """Insert spaces at letter↔digit edges (``total2026`` → ``total 2026``)."""

    def _split(match: Any) -> str:
        if match.group(1) is not None:
            return f"{match.group(1)} {match.group(2)}"
        return f"{match.group(3)} {match.group(4)}"

    return _CLAIM_LETTER_DIGIT_SPLIT_RE.sub(_split, text)


def _after_month_has_total_claim(text: str, end: int) -> bool:
    """True when text at *end* continues into a month→total claim tail.

    Generic over any intervening alnum (``subscriptions`` / ``foo`` /
    ``expenses``) so compound ``<month><anything>-total`` forms trigger
    the completeness seal without an enumerated stem list on full names.
    """
    if end > len(text):
        return False
    return _AFTER_MONTH_TOTAL_CLAIM_RE.match(text[end:]) is not None


def _before_month_has_total_claim(text: str, start: int) -> bool:
    """True when text before *start* is a ``total``… lead-in to the month."""
    if start <= 0:
        return False
    return _BEFORE_MONTH_TOTAL_CLAIM_RE.search(text[:start]) is not None


def _abbrev_month_right_is_claim_stem(text: str, end: int) -> bool:
    """True when an abbreviated month is glued to a claim stem chain.

    Keeps ``novcharges-total`` / ``novspendingtotal`` working while
    ``market`` / ``decathlon`` stay unsplit (``mar``/``dec`` prefixes).
    """
    if end >= len(text):
        return False
    rest = text[end:].casefold()
    for stem in sorted(_CLAIM_MONTH_ABBREV_RIGHT_STEMS, key=len, reverse=True):
        if not rest.startswith(stem):
            continue
        after = end + len(stem)
        if after >= len(text) or not text[after].isalpha():
            return True
        if _abbrev_month_right_is_claim_stem(text, after):
            return True
    return False


def _month_glue_right_is_claim_stem(text: str, start: int, end: int) -> bool:
    """True when text at *end* is a year digit run or a total-claim edge.

    Full month names (``novembersubscriptions-total`` /
    ``total-novembersubscriptions``) use the generic anything→total rule.
    Prefix abbreviations use claim stems so ``market`` does not invent
    March.
    """
    if end >= len(text):
        return False
    if text[end].isdigit():
        return True
    matched = text[start:end].casefold()
    if matched in _MONTH_PREFIX_ABBREVS:
        if text[end].isupper():
            return _after_month_has_total_claim(text, end)
        return _abbrev_month_right_is_claim_stem(text, end)
    if _after_month_has_total_claim(text, end):
        return True
    # ``total-novembersubscriptions``: total leads, month glued on the right.
    return _before_month_has_total_claim(text, start)


def _month_glue_left_is_claim_stem(text: str, start: int, end: int) -> bool:
    """True when a left-glued month still participates in a total claim.

    Allows ``chargesnovember-total`` / ``subscriptionsnovember-total`` to
    expand when the right side leads to ``total``, without splitting
    ordinary merchants (``Juneberry`` / ``Marchesa``).
    """
    if start <= 0:
        return False
    if not text[start - 1].isalpha():
        return False
    matched = text[start:end].casefold()
    if matched in _MONTH_PREFIX_ABBREVS:
        # Left-glued abbrevs only when a claim stem precedes
        # (``chargesnov``) and total follows.
        prefix = text[:start].casefold()
        stem_ok = False
        for stem in sorted(
            _CLAIM_MONTH_ABBREV_RIGHT_STEMS, key=len, reverse=True
        ):
            if prefix.endswith(stem):
                before = start - len(stem)
                if before == 0 or not text[before - 1].isalpha():
                    stem_ok = True
                    break
        return stem_ok and (
            _after_month_has_total_claim(text, end)
            or end >= len(text)
            or not text[end].isalnum()
        )
    # Full month: left glue is a claim edge when the month still reaches
    # total (right-bounded ``-total`` / glued ``…total`` / sep compounds).
    return _after_month_has_total_claim(text, end)


def _numeric_ym_match_is_money_fraction(folded: str, match: Any) -> bool:
    """True when a ``YYYY.MM`` match is a ``NNNN.CC`` money amount.

    Dot-separated calendar periods continue into claim tokens
    (``2026.11-total`` / ``2026.11.total``). A terminal ``2000.03`` /
    ``2025.00`` money major must not invent March / year periods.
    """
    year_end = match.end(1)
    if year_end >= len(folded) or folded[year_end] != ".":
        return False
    month_end = match.end(2)
    if match.end(2) - match.start(2) != 2:
        return False
    if month_end >= len(folded):
        return True
    if folded[month_end] not in ".-_ \t":
        return True
    rest = folded[month_end:].lstrip(".-_ \t")
    if not rest:
        return True
    if rest.startswith(("total", "totals", "observed", "monthly")):
        return False
    if rest[0].isdigit():
        return False
    return True


def _expand_glued_claim_token_boundaries(text: str) -> str:
    """Insert spaces at glued observed/month/total token edges.

    Uses finditer + explicit alnum checks (not variable-width lookbehind) so
    ``observednovember-total`` / ``novembertotal`` / ``novcharges-total``
    participate in both claim recognition and period extraction. Month
    names (including abbreviations) only split when left-bounded and either
    already right-bounded or glued to a claim stem / digit — so ordinary
    merchants (``Juneberry`` / ``Marchesa`` / ``Walmart`` / ``Decathlon``)
    stay intact.
    """
    spans: list[tuple[int, int]] = []
    for match in _CLAIM_CORE_BOUNDARY_RE.finditer(text):
        spans.append(match.span())
    for match in _CLAIM_MONTH_BOUNDARY_RE.finditer(text):
        start, end = match.span()
        if start > 0 and text[start - 1].isalnum():
            if not _month_glue_left_is_claim_stem(text, start, end):
                continue
        if end < len(text) and text[end].isalnum():
            if not _month_glue_right_is_claim_stem(text, start, end):
                continue
        spans.append((start, end))
    if not spans:
        return text
    spans.sort(key=lambda item: (item[0], item[1]))
    pieces: list[str] = []
    last = 0
    for start, end in spans:
        if start < last:
            # Overlap with a prior longer match (e.g. ``sept`` inside
            # ``september`` already emitted) — skip.
            continue
        if start > last:
            pieces.append(text[last:start])
        if pieces and pieces[-1] and pieces[-1][-1].isalnum():
            pieces.append(" ")
        pieces.append(text[start:end])
        last = end
        if last < len(text) and text[last].isalnum():
            pieces.append(" ")
    if last < len(text):
        pieces.append(text[last:])
    return "".join(pieces)


def _claim_recognition_surfaces(text: str) -> tuple[str, ...]:
    """Candidate surfaces for total-claim recognition and period binding."""
    collapsed = _collapse_title_whitespace(text)
    if not collapsed:
        return ()
    normalized = _normalize_id_separators_for_claim(collapsed)
    letter_digit = _expand_glued_letter_digit_boundaries(collapsed)
    letter_digit_norm = _expand_glued_letter_digit_boundaries(normalized)
    tokenized = _expand_glued_claim_token_boundaries(collapsed)
    tokenized_norm = _expand_glued_claim_token_boundaries(normalized)
    tokenized_ld = _expand_glued_claim_token_boundaries(letter_digit)
    tokenized_ld_norm = _expand_glued_claim_token_boundaries(letter_digit_norm)
    # Preserve order; callers iterate — duplicates are cheap to re-check.
    return (
        collapsed,
        normalized,
        letter_digit,
        letter_digit_norm,
        tokenized,
        tokenized_norm,
        tokenized_ld,
        tokenized_ld_norm,
    )


def _surface_claims_observed_total(collapsed: str) -> bool:
    """True when one already-collapsed claim surface asserts a monthly total."""
    folded = collapsed.casefold()
    if folded in {"observed total", "observed totals"}:
        return True
    if folded.endswith(" observed total") or folded.endswith(" observed totals"):
        return True
    if _OBSERVED_TOTAL_CLAIM_RE.search(collapsed) is not None:
        return True
    if _GLUED_OBSERVED_MONTH_TOTAL_RE.search(collapsed) is not None:
        return True
    if _MONTHLY_TOTAL_CLAIM_RE.search(collapsed) is not None:
        return True
    if _TOTAL_THEN_MONTH_CLAIM_RE.search(collapsed) is not None:
        return True
    if _NUMERIC_PERIOD_TOTAL_CLAIM_RE.search(collapsed) is not None:
        return True
    if _TOTAL_THEN_NUMERIC_PERIOD_CLAIM_RE.search(collapsed) is not None:
        return True
    if _NUMERIC_MY_PERIOD_TOTAL_CLAIM_RE.search(collapsed) is not None:
        return True
    if _TOTAL_THEN_NUMERIC_MY_PERIOD_CLAIM_RE.search(collapsed) is not None:
        return True
    # Glued YYYYMM / MMYYYY beside total — scan *every* six-digit token so a
    # preceding reference (``ref-123456-202611-total`` / ``000123-202611-total``)
    # cannot hide the valid calendar period (greedy period+total matchers
    # would capture the reference first and skip past ``202611``).
    # Period-*shaped* but invalid/OOR tokens (``194912-total`` / ``202613``)
    # must also claim so the defect gate can refuse them.
    for six in _CLAIM_GLUED_SIX_DIGIT_RE.finditer(collapsed):
        token = six.group(1)
        if (
            _parse_glued_six_digit_period(token) is None
            and not _glued_six_digit_looks_like_calendar_period(token)
        ):
            continue
        if _AFTER_GLUED_PERIOD_TOTAL_RE.match(collapsed[six.end() :]) is not None:
            return True
    # Total-then-glued: scan every six-digit token after each ``total`` word
    # so a later reference number (``total-202611-ref-123456``) cannot hide
    # the valid calendar period. Invalid/OOR shaped tokens (``total-194912``)
    # likewise claim so the period defect gate runs.
    for total_match in _TOTAL_WORD_BOUNDARY_RE.finditer(collapsed):
        rest = collapsed[total_match.end() :]
        for six in _CLAIM_GLUED_SIX_DIGIT_RE.finditer(rest):
            token = six.group(1)
            if _parse_glued_six_digit_period(token) is not None:
                return True
            if _glued_six_digit_looks_like_calendar_period(token):
                return True
    return False


def _text_claims_observed_total(text: str) -> bool:
    """True when *text* claims an observed / monthly total (NFKC-safe)."""
    for surface in _claim_recognition_surfaces(text):
        if _surface_claims_observed_total(surface):
            return True
    return False


def _extract_claimed_month_numbers(text: str) -> set[str]:
    """Return ``MM`` month numbers named on a claim surface (may be empty)."""
    claimed: set[str] = set()
    for surface in _claim_recognition_surfaces(text):
        folded = surface.casefold()
        for match in _CLAIM_NUMERIC_YM_RE.finditer(folded):
            if _numeric_ym_match_is_money_fraction(folded, match):
                continue
            if _digit_run_is_monetary_amount(
                folded, match.start(1), match.end(2)
            ):
                continue
            year = match.group(1)
            month_num = int(match.group(2))
            if _plausible_claim_year(year) and 1 <= month_num <= 12:
                claimed.add(f"{month_num:02d}")
        for match in _CLAIM_NUMERIC_MY_RE.finditer(folded):
            if _digit_run_is_monetary_amount(
                folded, match.start(1), match.end(2)
            ):
                continue
            month_num = int(match.group(1))
            year = match.group(2)
            if _plausible_claim_year(year) and 1 <= month_num <= 12:
                claimed.add(f"{month_num:02d}")
        for match in _CLAIM_GLUED_SIX_DIGIT_RE.finditer(folded):
            if _digit_run_is_monetary_amount(
                folded, match.start(1), match.end(1)
            ):
                continue
            period = _parse_glued_six_digit_period(match.group(1))
            if period is not None:
                claimed.add(period.split("-", 1)[1])
        for match in _CLAIM_MONTH_TOKEN_RE.finditer(folded):
            key = match.group(1).casefold()
            if key in _MONTH_NAME_TO_NUM:
                claimed.add(_MONTH_NAME_TO_NUM[key])
    return claimed


def _extract_claimed_year_months(text: str) -> set[str]:
    """Return ``YYYY-MM`` periods named on a claim surface (may be empty)."""
    claimed: set[str] = set()
    for surface in _claim_recognition_surfaces(text):
        folded = surface.casefold()
        years: set[str] = set()
        months: set[str] = set()
        for match in _CLAIM_NUMERIC_YM_RE.finditer(folded):
            if _numeric_ym_match_is_money_fraction(folded, match):
                continue
            if _digit_run_is_monetary_amount(
                folded, match.start(1), match.end(2)
            ):
                continue
            year = match.group(1)
            month_num = int(match.group(2))
            if _plausible_claim_year(year) and 1 <= month_num <= 12:
                month = f"{month_num:02d}"
                claimed.add(f"{year}-{month}")
                years.add(year)
                months.add(month)
        for match in _CLAIM_NUMERIC_MY_RE.finditer(folded):
            if _digit_run_is_monetary_amount(
                folded, match.start(1), match.end(2)
            ):
                continue
            month_num = int(match.group(1))
            year = match.group(2)
            if _plausible_claim_year(year) and 1 <= month_num <= 12:
                month = f"{month_num:02d}"
                claimed.add(f"{year}-{month}")
                years.add(year)
                months.add(month)
        for match in _CLAIM_GLUED_SIX_DIGIT_RE.finditer(folded):
            if _digit_run_is_monetary_amount(
                folded, match.start(1), match.end(1)
            ):
                continue
            period = _parse_glued_six_digit_period(match.group(1))
            if period is not None:
                year, month = period.split("-", 1)
                claimed.add(period)
                years.add(year)
                months.add(month)
        for match in _CLAIM_YEAR_TOKEN_RE.finditer(folded):
            year = match.group(1)
            if _digit_run_is_monetary_amount(
                folded, match.start(1), match.end(1)
            ):
                continue
            if _year_token_looks_like_money_major(folded, match.end(1)):
                continue
            if _plausible_claim_year(year):
                years.add(year)
        for match in _CLAIM_MONTH_TOKEN_RE.finditer(folded):
            key = match.group(1).casefold()
            if key in _MONTH_NAME_TO_NUM:
                months.add(_MONTH_NAME_TO_NUM[key])
        # Cartesian product so contradictory bare years (``2025-2026-11-total``)
        # or unbound extra years (``2026-11-and-2025-total``) cannot bind only
        # to the matching evidence month.
        if years and months:
            for year in years:
                for month in months:
                    claimed.add(f"{year}-{month}")
    return claimed


def _mask_merchant_alias_spans(text: str, aliases: Collection[str]) -> str:
    """Blank verified merchant alias spans so they cannot invent calendar claims.

    Longest aliases first so ``March of Dimes`` masks before a lone ``March``.
    Whitespace inside an alias is matched flexibly (``May  Mobility`` vs
    ``May Mobility``) so template-normalized summaries stay consistent with
    evidence aliases.
    """
    if not text or not aliases:
        return text
    result = text
    for alias in sorted({a for a in aliases if a}, key=len, reverse=True):
        parts = alias.split()
        if not parts:
            continue
        if len(parts) == 1 and alias in result:
            result = result.replace(alias, " " * len(alias))
            continue
        # Flexible whitespace between tokens; keep total masked width equal
        # to the matched span so offsets stay stable for later scans.
        pattern = re.compile(
            r"(?<![A-Za-z0-9])"
            + r"\s+".join(re.escape(part) for part in parts)
            + r"(?![A-Za-z0-9])"
        )

        def _blank(match: Any) -> str:
            return " " * (match.end() - match.start())

        result = pattern.sub(_blank, result)
    return result


def _finding_evidence_merchant_aliases(finding: Finding) -> tuple[str, ...]:
    """Unique merchant aliases cited on *finding* (preserve first-seen order)."""
    seen: set[str] = set()
    out: list[str] = []
    for cite in getattr(finding, "evidence", ()) or ():
        alias = str(getattr(cite, "merchant_alias", "") or "")
        if alias and alias not in seen:
            seen.add(alias)
            out.append(alias)
    return tuple(out)


def _finding_period_claim_surfaces(finding: Finding) -> tuple[str, ...]:
    """Surfaces that may name the claimed calendar period for a total.

    Uses finding_id / title / summary / labels only. Expression and step
    labels often embed cited ISO dates (``Cafe Alba on 2026-11-03``) and must
    not widen the claimed period to whatever evidence was attached.

    Verified evidence merchant aliases are masked on title/summary/labels so
    ordinary names (``May Mobility`` / ``March of Dimes`` / ``Studio 2000``)
    cannot invent calendar month/year claims when rendered as top merchant.
    ``finding_id`` stays unmasked and is strictly checked.
    """
    surfaces: list[str] = []
    finding_id = str(getattr(finding, "finding_id", "") or "")
    if finding_id:
        surfaces.append(finding_id)
        surfaces.append(_normalize_id_separators_for_claim(finding_id))
    aliases = _finding_evidence_merchant_aliases(finding)
    title = str(getattr(finding, "title", "") or "")
    summary = str(getattr(finding, "summary", "") or "")
    surfaces.append(_mask_merchant_alias_spans(title, aliases))
    surfaces.append(_mask_merchant_alias_spans(summary, aliases))
    for lab in getattr(finding, "labels", ()) or ():
        surfaces.append(_mask_merchant_alias_spans(str(lab), aliases))
    return tuple(surfaces)


def _finding_claimed_year_months(finding: Finding) -> set[str]:
    """Union of explicit calendar periods named on period-claim surfaces."""
    claimed: set[str] = set()
    for surface in _finding_period_claim_surfaces(finding):
        claimed |= _extract_claimed_year_months(surface)
    return claimed


def _finding_claimed_month_numbers(finding: Finding) -> set[str]:
    """Union of month numbers (``MM``) named on period-claim surfaces."""
    claimed: set[str] = set()
    for surface in _finding_period_claim_surfaces(finding):
        claimed |= _extract_claimed_month_numbers(surface)
    return claimed


def _surface_has_period_claim_defect(text: str) -> bool:
    """True when *text* names an invalid / bare / out-of-range period token.

    Observed-total claims must refuse (not silently discard) standalone
    years without a month, invalid months (``00`` / ``13``), years outside
    ``2000..2100`` (e.g. ``1999``), and invalid/out-of-range compact
    ``YYYYMM`` / ``MMYYYY`` tokens (``202613`` / ``132026`` / ``199912`` /
    ``194912`` / ``220012`` / other 19xx–22xx period-shaped years).

    Bare-year defects are evaluated against the **union** of valid period
    bindings across claim-recognition surfaces so letter↔digit expansion
    (``2026-11aggregate-total`` → ``2026-11 aggregate-total``) does not
    false-refuse a period that another surface already binds.
    """
    surfaces = _claim_recognition_surfaces(text)
    years_in_valid_periods: set[str] = set()
    bare_years: set[str] = set()
    for surface in surfaces:
        folded = surface.casefold()
        surface_years: set[str] = set()
        for match in _CLAIM_NUMERIC_YM_RE.finditer(folded):
            if _numeric_ym_match_is_money_fraction(folded, match):
                continue
            if _digit_run_is_monetary_amount(
                folded, match.start(1), match.end(2)
            ):
                continue
            year = match.group(1)
            month_num = int(match.group(2))
            if not _plausible_claim_year(year) or not (1 <= month_num <= 12):
                return True
            surface_years.add(year)
        for match in _CLAIM_NUMERIC_MY_RE.finditer(folded):
            if _digit_run_is_monetary_amount(
                folded, match.start(1), match.end(2)
            ):
                continue
            month_num = int(match.group(1))
            year = match.group(2)
            if not _plausible_claim_year(year) or not (1 <= month_num <= 12):
                return True
            surface_years.add(year)
        for match in _CLAIM_GLUED_SIX_DIGIT_RE.finditer(folded):
            if _digit_run_is_monetary_amount(
                folded, match.start(1), match.end(1)
            ):
                continue
            six = match.group(1)
            period = _parse_glued_six_digit_period(six)
            if period is not None:
                surface_years.add(period.split("-", 1)[0])
            elif _glued_six_digit_looks_like_calendar_period(six):
                # Invalid / out-of-range compact period in a claim surface —
                # fail closed (do not silently discard).
                return True
        # Cartesian valid periods from named months + years also bind years.
        named_months: set[str] = set()
        for match in _CLAIM_MONTH_TOKEN_RE.finditer(folded):
            key = match.group(1).casefold()
            if key in _MONTH_NAME_TO_NUM:
                named_months.add(_MONTH_NAME_TO_NUM[key])
        surface_bare: set[str] = set()
        for match in _CLAIM_YEAR_TOKEN_RE.finditer(folded):
            year = match.group(1)
            if _digit_run_is_monetary_amount(
                folded, match.start(1), match.end(1)
            ):
                continue
            if _year_token_looks_like_money_major(folded, match.end(1)):
                continue
            if not _plausible_claim_year(year):
                return True
            surface_bare.add(year)
        if named_months:
            surface_years |= surface_bare
        years_in_valid_periods |= surface_years
        bare_years |= surface_bare
    # Standalone in-range year with no month binding on *any* recognition
    # surface is a defect.
    for year in bare_years:
        if year not in years_in_valid_periods:
            return True
    return False


def _finding_has_period_claim_defect(finding: Finding) -> bool:
    """True when any period-claim surface has an invalid/bare year or month."""
    return any(
        _surface_has_period_claim_defect(surface)
        for surface in _finding_period_claim_surfaces(finding)
    )


def _title_claims_observed_total(title: str) -> bool:
    """True for ``Observed total`` / ``{Month} observed total`` (NFKC-safe).

    Compatibility titles (``t\\u00f3tal``, fullwidth Latin) must not skip the
    monthly completeness seal after findings template admission.
    """
    return _text_claims_observed_total(title)


def _normalize_id_separators_for_claim(text: str) -> str:
    """Turn id separators into spaces so ``november-observed-total`` claims.

    Hyphen and underscore are separators. Decimal points are preserved so
    money majors (``2025.00`` / ``2000.03``) are not rewritten into bare
    years / month numbers; numeric periods still match via ``.`` in
    ``_CLAIM_SEP_PLUS`` on the collapsed surface.
    """
    collapsed = _collapse_title_whitespace(text)
    separated = collapsed.replace("-", " ").replace("_", " ")
    return " ".join(separated.split())


def _finding_claim_surfaces(finding: Finding) -> tuple[str, ...]:
    """Claim / label / row-prose surfaces that can assert an observed total.

    Mirrors T13 display order fields, including ``finding_id`` (raw and with
    ``-``/``_``/``.`` normalized to spaces) so a displayed id like
    ``november-observed-total`` cannot skip the monthly completeness seal.
    Also covers title, summary, labels, expression, and step labels.

    Verified evidence merchant aliases are masked on title / summary /
    labels / expression / step labels so ordinary names that begin with
    ``Total`` (``Total Wine`` / ``Total Fitness`` / ``TotalEnergies``)
    cannot invent an observed-total claim from a step label like
    ``Total Wine on 2026-11-14``. ``finding_id`` stays unmasked.
    """
    surfaces: list[str] = []
    finding_id = str(getattr(finding, "finding_id", "") or "")
    if finding_id:
        surfaces.append(finding_id)
        surfaces.append(_normalize_id_separators_for_claim(finding_id))
    aliases = _finding_evidence_merchant_aliases(finding)
    surfaces.append(
        _mask_merchant_alias_spans(
            str(getattr(finding, "title", "") or ""), aliases
        )
    )
    surfaces.append(
        _mask_merchant_alias_spans(
            str(getattr(finding, "summary", "") or ""), aliases
        )
    )
    for lab in getattr(finding, "labels", ()) or ():
        surfaces.append(_mask_merchant_alias_spans(str(lab), aliases))
    calc = getattr(finding, "calculation", None)
    if calc is not None:
        surfaces.append(
            _mask_merchant_alias_spans(
                str(getattr(calc, "expression", "") or ""), aliases
            )
        )
        for step in getattr(calc, "steps", ()) or ():
            surfaces.append(
                _mask_merchant_alias_spans(
                    str(getattr(step, "label", "") or ""), aliases
                )
            )
    return tuple(surfaces)


def _finding_claims_observed_total(finding: Finding) -> bool:
    """True when any claim surface (not only title) asserts an observed total."""
    return any(_text_claims_observed_total(text) for text in _finding_claim_surfaces(finding))


def _assert_monthly_observed_total_cites_complete_month(
    finding: Finding,
    evidence_index: Mapping[str, Any],
    *,
    finding_index: int,
) -> None:
    """Refuse observed-total claims that omit same-month index rows.

    Gates on every claim surface — finding_id (separator-normalized), title,
    summary, labels, expression, and step labels — so a
    ``merchant_observation`` title or ``november-observed-total`` id cannot
    hide a partial-month total. Partial subsets (e.g. drop ``charge-3``)
    fail closed.
    """
    if not _finding_claims_observed_total(finding):
        return
    if _finding_has_period_claim_defect(finding):
        raise OnlyWhenBudgetError(
            f"findings[{finding_index}] observed total claimed period "
            "does not match cited evidence year-month"
        )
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
    claimed_periods = _finding_claimed_year_months(finding)
    if claimed_periods and claimed_periods != {month}:
        raise OnlyWhenBudgetError(
            f"findings[{finding_index}] observed total claimed period "
            "does not match cited evidence year-month"
        )
    # Month-name / numeric claims (including unbound ``december-total``) must
    # name exactly the cited evidence month. A contradictory month on any
    # surface fails closed even when another surface also names the evidence
    # month (``finding_id=december-total`` + November title).
    claimed_months = _finding_claimed_month_numbers(finding)
    if claimed_months and claimed_months != {month[5:7]}:
        raise OnlyWhenBudgetError(
            f"findings[{finding_index}] observed total claimed period "
            "does not match cited evidence year-month"
        )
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
            if row_id in merged and merged[row_id] != citation:
                raise OnlyWhenBudgetError(
                    f"conflicting evidence index entries for row_id {row_id!r}"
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
    bind_failure: Optional[OnlyWhenBudgetError] = None
    for index_i, finding in enumerate(findings):
        try:
            assert_evidence_bound(finding, index)
        except OnlyWhenFindingError as exc:
            bind_failure = OnlyWhenBudgetError(
                "findings["
                f"{index_i}] evidence binding failed: "
                f"{_sanitize_evidence_bind_error(str(exc))}"
            )
            break
        try:
            _assert_monthly_observed_total_cites_complete_month(
                finding, index, finding_index=index_i
            )
        except OnlyWhenBudgetError as exc:
            bind_failure = exc
            break
    if bind_failure is not None:
        raise bind_failure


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
    currency = _require_str(raw.get("currency"), "currency").upper()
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
        try:
            parsed = parse_proposal(proposal)
        except OnlyWhenSchemaError as exc:
            safe = _redact_diagnostic_money_literals(str(exc))
            raise OnlyWhenBudgetError(f"invalid proposal: {safe}") from None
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

    return ProposalCard(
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
        findings=tuple(validated_findings),
        session_id=parsed.session_id,
        input_hashes=_sealed_input_hashes_pairs(parsed),
        expected_effects=tuple(parsed.expected_effects),
        idempotency_key=parsed.idempotency_key,
    )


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
        try:
            sealed = parse_proposal(proposal)
        except OnlyWhenSchemaError as exc:
            safe = _redact_diagnostic_money_literals(str(exc))
            raise OnlyWhenBudgetError(f"invalid proposal: {safe}") from None
    elif isinstance(proposal, Proposal):
        sealed = proposal
    else:
        raise OnlyWhenBudgetError("proposal must be a Proposal or mapping")
    if "finding_prose" in raw:
        raise OnlyWhenBudgetError(
            "finding_prose is not accepted on input; carry serialized Findings "
            "under 'findings' and derive display via finding_prose_display_lines "
            "(T13 order)"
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

    findings_raw = raw.get("findings", [])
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

    return ProposalCard(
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
        findings=tuple(findings),
        session_id=session_id,
        input_hashes=tuple(input_hash_pairs),
        expected_effects=expected_effects,
        idempotency_key=idempotency_key,
    )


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
    ``finding_prose_display_lines`` and compared; raw prose fields are never
    accepted.

    Cards with findings require *workspace* + sealed *proposal* so evidence
    binding and the monthly observed-total completeness seal re-run on open
    (tampered / partial / contradictory period findings refuse even when
    ``ProposalCard`` construction was bypassed). When *proposal* is supplied,
    the card's proposal id/revision/target/canonical-limit/expiry/operation
    must match that sealed revision (``_assert_card_matches_sealed_proposal``).
    """
    if not isinstance(card, ProposalCard):
        raise OnlyWhenBudgetError("card must be a ProposalCard")
    # Defence in depth: dataclasses.replace cannot inject finding_prose, but
    # re-run findings round-trip + T13 derive/compare on open.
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
    open_prose_failure: Optional[OnlyWhenBudgetError] = None
    for finding in rebuilt:
        try:
            derived_lines.extend(_finding_prose_display_lines(finding))
        except OnlyWhenFindingError:
            open_prose_failure = _amount_free_findings_validator_error(
                "open finding prose derivation failed"
            )
            break
    if open_prose_failure is not None:
        raise open_prose_failure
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
        contract_version=card.contract_version,
    )


def activity_state_is_verified(view: ActivityView) -> bool:
    """True only for an explicit verified Activity state (not card-opened)."""
    if not isinstance(view, ActivityView):
        raise OnlyWhenBudgetError("view must be an ActivityView")
    if view.state not in ACTIVITY_STATES:
        raise OnlyWhenBudgetError(f"unknown activity state: {view.state!r}")
    return view.state == ACTIVITY_STATE_VERIFIED and view.verified is True


def activity_view_from_outcome_check_success(
    result: OutcomeCheckSuccess,
) -> ActivityView:
    """Create a verified Activity view from a typed Outcome Check success.

    Public API — requires ``OutcomeCheckSuccess`` (receipt digest), not a
    caller-supplied boolean. Mints a module-private seal so direct
    ``ActivityView`` / ``dataclasses.replace`` cannot forge verified.
    Live verify wiring remains OW-M1-07 / OW-M1-08.
    """
    seal = _seal_outcome_check_success(result)
    return ActivityView(
        schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
        proposal_id=result.proposal_id,
        state=ACTIVITY_STATE_VERIFIED,
        verified=True,
        card_opened=True,
        contract_version=result.contract_version,
        _outcome_seal=seal,
    )


def _activity_view_from_outcome_check_success_for_tests(
    result: OutcomeCheckSuccess,
) -> ActivityView:
    """Test-only alias of ``activity_view_from_outcome_check_success``."""
    return activity_view_from_outcome_check_success(result)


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
    try:
        with _held_dir_walk(
            workspace, dir_parts, create=False, label=rel
        ) as (parent_fd, _parent_path):
            try:
                atomic_write_bytes_via_dir_fd(parent_fd, leaf, data)
            except PathEscapeError as exc:
                raise OnlyWhenBudgetError(f"rehearsal write refused: {exc}") from exc
            except OSError as exc:
                raise OnlyWhenBudgetError(
                    f"rehearsal write refused: {exc}"
                ) from exc
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenBudgetError(f"rehearsal write path refused: {exc}") from exc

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
