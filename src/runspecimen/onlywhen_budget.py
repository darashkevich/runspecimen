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
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence

from runspecimen.atomic import atomic_write_json
from runspecimen.errors import PathEscapeError, RunSpecimenError
from runspecimen.onlywhen_findings import (
    Finding,
    OnlyWhenFindingError,
    assert_user_visible_finding_text,
    finding_prose_render_sequence,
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
from runspecimen.paths import resolve_workspace

CURRENT_BUDGET_SCHEMA_VERSION = 1
SUPPORTED_BUDGET_SCHEMA_VERSIONS = frozenset({1})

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

_MAX_STRING_CHARS = 16 * 1024
_MAX_CATEGORIES = 64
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


class OnlyWhenBudgetError(RunSpecimenError):
    """Budget proposal / rehearsal refused (fail closed)."""


@dataclass(frozen=True)
class BudgetCategory:
    """One budget category row (id + label + limit)."""

    category_id: str
    label: str
    limit_eur: Decimal

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.category_id,
            "label": self.label,
            "limit_eur": _decimal_str(self.limit_eur),
        }


@dataclass(frozen=True)
class BudgetDocument:
    """Synthetic budget planning file (fixture schema v1)."""

    schema: str
    currency: str
    planned_annual_total_eur: Decimal
    categories: tuple[BudgetCategory, ...]
    notes: str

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
    """Exact typed patch for subscriptions limit + planned annual total."""

    schema_version: int
    category_id: str
    currency: str
    limit_eur_before: Decimal
    limit_eur_after: Decimal
    planned_annual_total_eur_before: Decimal
    planned_annual_total_eur_after: Decimal
    contract_version: int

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
    content_sha256: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"finding_id": self.finding_id}
        if self.content_sha256 is not None:
            out["content_sha256"] = self.content_sha256
        return out


@dataclass(frozen=True)
class ProposalCard:
    """Exact proposal card fields (F10 / A2). Agent prose cannot replace payload."""

    schema_version: int
    proposal_id: str
    proposal_revision: int
    target_path: str
    target_sha256: str
    patch: TypedBudgetPatch
    evidence: tuple[ProposalCardEvidence, ...]
    expires_at_unix: int
    approval_method: str
    operation: str
    rehearsal_authoritative: bool
    contract_version: int
    finding_prose: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict[str, Any]:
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
            "evidence": [e.to_dict() for e in self.evidence],
            "expires_at_unix": self.expires_at_unix,
            "approval_method": self.approval_method,
            "operation": self.operation,
            "rehearsal_authoritative": self.rehearsal_authoritative,
            "finding_prose": [
                {"field": name, "text": text} for name, text in self.finding_prose
            ],
            "contract_version": self.contract_version,
        }


@dataclass(frozen=True)
class ActivityView:
    """Minimal Activity surface for proposal-card open semantics (not verified)."""

    schema_version: int
    proposal_id: str
    state: str
    verified: bool
    card_opened: bool
    contract_version: int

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


def _require_int(obj: Any, label: str) -> int:
    if isinstance(obj, bool) or not isinstance(obj, int):
        raise OnlyWhenBudgetError(f"{label} must be a JSON integer")
    return obj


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
    quantized = _quantize_money(value)
    return f"{quantized:.2f}"


def _quantize_money(value: Decimal) -> Decimal:
    try:
        return value.quantize(Decimal("0.01"))
    except (InvalidOperation, AttributeError) as exc:
        raise OnlyWhenBudgetError(f"invalid money value: {value!r}") from exc


def _require_money(obj: Any, label: str) -> Decimal:
    if isinstance(obj, bool):
        raise OnlyWhenBudgetError(f"{label} must be a decimal money string")
    if isinstance(obj, Decimal):
        return _quantize_money(obj)
    if isinstance(obj, int):
        # Accept int majors (e.g. 35) but refuse bool (handled above).
        return _quantize_money(Decimal(obj))
    if isinstance(obj, str):
        text = _require_str(obj, label)
        try:
            return _quantize_money(Decimal(text))
        except (InvalidOperation, OnlyWhenBudgetError) as exc:
            raise OnlyWhenBudgetError(f"invalid {label}: {text!r}") from exc
    raise OnlyWhenBudgetError(f"{label} must be a decimal money string")


def _require_relpath(path_str: Any, label: str) -> str:
    try:
        return validate_onlywhen_relpath(
            _require_str(path_str, label), label=label
        )
    except (OnlyWhenSchemaError, PathEscapeError) as exc:
        raise OnlyWhenBudgetError(f"invalid {label}: {exc}") from exc


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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


def parse_typed_budget_patch(raw: Mapping[str, Any] | dict[str, Any]) -> TypedBudgetPatch:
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
        category_id=_require_str(raw.get("category_id"), "category_id"),
        currency=currency,
        limit_eur_before=limit_before,
        limit_eur_after=limit_after,
        planned_annual_total_eur_before=annual_before,
        planned_annual_total_eur_after=annual_after,
        contract_version=contract_version,
    )


def parse_budget_document(raw: Mapping[str, Any] | dict[str, Any]) -> BudgetDocument:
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
        cat_id = _require_str(item.get("id"), f"categories[{index}].id")
        if cat_id in seen_ids:
            raise OnlyWhenBudgetError(f"duplicate budget category id: {cat_id!r}")
        seen_ids.add(cat_id)
        categories.append(
            BudgetCategory(
                category_id=cat_id,
                label=_require_str(item.get("label"), f"categories[{index}].label"),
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
        notes=_require_str(raw.get("notes"), "notes"),
    )


def load_budget_document_nofollow(
    workspace: Path | str,
    relpath: str,
    *,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> BudgetDocument:
    """Load a workspace-relative budget JSON via snapshot nofollow reads."""
    rel = _require_relpath(relpath, "relpath")
    try:
        raw_bytes = read_workspace_relpath_bytes(
            workspace, rel, byte_limit=byte_limit
        )
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenBudgetError(f"budget read refused: {exc}") from exc
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise OnlyWhenBudgetError("budget document is not valid UTF-8") from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise OnlyWhenBudgetError(f"budget JSON parse failed: {exc}") from exc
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
    if document.currency != patch.currency:
        raise OnlyWhenBudgetError(
            f"currency mismatch: document {document.currency!r} vs "
            f"patch {patch.currency!r}"
        )
    if document.planned_annual_total_eur != patch.planned_annual_total_eur_before:
        raise OnlyWhenBudgetError(
            "planned_annual_total_eur_before does not match document "
            f"(document={_decimal_str(document.planned_annual_total_eur)}, "
            f"patch={_decimal_str(patch.planned_annual_total_eur_before)})"
        )
    cat = document.category(patch.category_id)
    if cat.limit_eur != patch.limit_eur_before:
        raise OnlyWhenBudgetError(
            "limit_eur_before does not match document category "
            f"(document={_decimal_str(cat.limit_eur)}, "
            f"patch={_decimal_str(patch.limit_eur_before)})"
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
    args.setdefault("schema_kind", SCHEMA_KIND_TYPED_BUDGET_PATCH)
    args.setdefault("schema_version", CURRENT_BUDGET_SCHEMA_VERSION)
    args.setdefault("contract_version", proposal.contract_version)
    if "currency" not in args:
        args["currency"] = HANDOFF_CURRENCY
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
    proposal: Proposal | Mapping[str, Any],
    patch: TypedBudgetPatch | None = None,
    *,
    findings: Sequence[Finding] = (),
    approval_method: str = APPROVAL_METHOD_LOCAL_TTY,
) -> ProposalCard:
    """Build an exact proposal card; findings go through findings validators."""
    if isinstance(proposal, Mapping):
        try:
            parsed = parse_proposal(proposal)
        except OnlyWhenSchemaError as exc:
            raise OnlyWhenBudgetError(f"invalid proposal: {exc}") from exc
    elif isinstance(proposal, Proposal):
        parsed = proposal
    else:
        raise OnlyWhenBudgetError("proposal must be a Proposal or mapping")

    typed = patch if patch is not None else patch_from_proposal(parsed)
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

    evidence: list[ProposalCardEvidence] = []
    prose: list[tuple[str, str]] = []
    for finding in findings:
        if not isinstance(finding, Finding):
            raise OnlyWhenBudgetError("findings must be Finding objects")
        try:
            payload = serialize_finding(finding)
            sequence = finding_prose_render_sequence(finding)
        except OnlyWhenFindingError as exc:
            raise OnlyWhenBudgetError(
                f"finding text failed findings validators: {exc}"
            ) from exc
        digest = _sha256_hex(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        )
        evidence.append(
            ProposalCardEvidence(
                finding_id=finding.finding_id,
                content_sha256=digest,
            )
        )
        prose.extend(sequence)

    return ProposalCard(
        schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
        proposal_id=parsed.proposal_id,
        proposal_revision=parsed.revision,
        target_path=parsed.target.path,
        target_sha256=parsed.target.sha256,
        patch=typed,
        evidence=tuple(evidence),
        expires_at_unix=parsed.expires_at_unix,
        approval_method=method,
        operation=parsed.operation,
        rehearsal_authoritative=False,
        contract_version=parsed.contract_version,
        finding_prose=tuple(prose),
    )


def open_proposal_card(card: ProposalCard) -> ActivityView:
    """Open a proposal card for review.

    Returns an Activity view that is **not** verified. Opening the card
    (or showing Terminal approve instructions) never settles Outcome Check
    (threat-model T10 / acceptance A2).
    """
    if not isinstance(card, ProposalCard):
        raise OnlyWhenBudgetError("card must be a ProposalCard")
    # Touch finding prose through the findings gate again (display path).
    for field_name, text in card.finding_prose:
        try:
            assert_user_visible_finding_text(text, label=field_name)
        except OnlyWhenFindingError as exc:
            raise OnlyWhenBudgetError(
                f"card finding prose failed validators: {exc}"
            ) from exc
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


def mark_activity_verified_after_outcome_check(
    proposal_id: str,
    *,
    outcome_check_passed: bool,
    contract_version: int = CURRENT_CONTRACT_VERSION,
) -> ActivityView:
    """Create a verified Activity view only when Outcome Check passed.

    Provided so tests can prove card-open ≠ verified. Live verify wiring
    remains OW-M1-07 / OW-M1-08.
    """
    pid = _require_str(proposal_id, "proposal_id")
    if not outcome_check_passed:
        raise OnlyWhenBudgetError(
            "refusing verified Activity without successful Outcome Check"
        )
    return ActivityView(
        schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
        proposal_id=pid,
        state=ACTIVITY_STATE_VERIFIED,
        verified=True,
        card_opened=True,
        contract_version=_require_int(contract_version, "contract_version"),
    )


def _assert_distinct_paths(left: str, right: str, *, label: str) -> None:
    if left == right:
        raise OnlyWhenBudgetError(label)


def rehearse_budget_patch_on_copy(
    workspace: Path | str,
    *,
    patch: TypedBudgetPatch | None = None,
    rehearsal_relpath: str = DEFAULT_BUDGET_REHEARSAL_RELPATH,
    before_relpath: str = DEFAULT_BUDGET_BEFORE_RELPATH,
    expected_after_relpath: str = DEFAULT_BUDGET_AFTER_RELPATH,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> RehearsalResult:
    """Apply the typed patch to the rehearsal copy only.

    Policy ``rehearse_budget_patch`` must evaluate to ``allow``. The real
    before-file is read for an integrity digest and must remain byte-identical
    after the write. Rehearsal is labeled non-authoritative.
    """
    typed = patch if patch is not None else handoff_subscriptions_limit_patch()
    if not isinstance(typed, TypedBudgetPatch):
        raise OnlyWhenBudgetError("patch must be a TypedBudgetPatch")

    rehearsal = _require_relpath(rehearsal_relpath, "rehearsal_relpath")
    before = _require_relpath(before_relpath, "before_relpath")
    expected_after = _require_relpath(
        expected_after_relpath, "expected_after_relpath"
    )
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
    try:
        assert_proposal_target_path_safe(ws, rehearsal, must_exist=True)
        assert_proposal_target_path_safe(ws, before, must_exist=True)
        assert_proposal_target_path_safe(ws, expected_after, must_exist=True)
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenBudgetError(f"path safety refused: {exc}") from exc

    before_bytes = read_workspace_relpath_bytes(
        ws, before, byte_limit=byte_limit
    )
    before_digest = _sha256_hex(before_bytes)

    current = load_budget_document_nofollow(
        ws, rehearsal, byte_limit=byte_limit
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

    # Write only the rehearsal path (atomic replace; symlink refused).
    dest = ws.joinpath(*Path(rehearsal).parts)
    try:
        atomic_write_json(dest, updated.to_dict(), sort_keys=False)
    except PathEscapeError as exc:
        raise OnlyWhenBudgetError(f"rehearsal write refused: {exc}") from exc

    # Re-read before-file; must be unchanged.
    after_before_bytes = read_workspace_relpath_bytes(
        ws, before, byte_limit=byte_limit
    )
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


def seed_rehearsal_copy_from_before(
    workspace: Path | str,
    *,
    before_relpath: str = DEFAULT_BUDGET_BEFORE_RELPATH,
    rehearsal_relpath: str = DEFAULT_BUDGET_REHEARSAL_RELPATH,
    notes: str | None = None,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> BudgetDocument:
    """Reset a rehearsal copy from the before document (test / fixture helper).

    Does not apply the patch. Notes default to the before-file notes unless
    overridden (checked-in fixture commentary may differ).
    """
    before_rel = _require_relpath(before_relpath, "before_relpath")
    rehearsal_rel = _require_relpath(rehearsal_relpath, "rehearsal_relpath")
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
        raise OnlyWhenBudgetError(f"path safety refused: {exc}") from exc

    source = load_budget_document_nofollow(
        ws, before_rel, byte_limit=byte_limit
    )
    seeded = BudgetDocument(
        schema=source.schema,
        currency=source.currency,
        planned_annual_total_eur=source.planned_annual_total_eur,
        categories=source.categories,
        notes=_require_str(notes, "notes") if notes is not None else source.notes,
    )
    dest = ws.joinpath(*Path(rehearsal_rel).parts)
    try:
        atomic_write_json(dest, seeded.to_dict(), sort_keys=False)
    except PathEscapeError as exc:
        raise OnlyWhenBudgetError(f"rehearsal seed write refused: {exc}") from exc
    return seeded
