"""OnlyWhen Private Answers privacy defaults (OW-M1-10).

Local minimization preview for Private Answers: field allowlist, stable
merchant aliases, preview ≠ transmitted, and cloud-mode disclosure that
fails closed without an explicit destination + disclosed fields.

No model calls. No network in the default local path. Never writes user
sources. Does not weaken TTY ``APPROVE``, the read-only dashboard, or
protected-mode coverage refusals. Agents never type ``APPROVE`` or pass
``--human-invoked``.

User-visible finding prose attached to a preview is re-validated through
``onlywhen_findings`` (``serialize_finding`` / ``finding_prose_display_lines``)
and rendered in threat-model T13 canonical order.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Sequence

from runspecimen.errors import RunSpecimenError
from runspecimen.onlywhen_csv import (
    ChargeRow,
    ChargesAnalysis,
    analyze_charges_csv_text,
    load_csv_text_nofollow,
)
from runspecimen.onlywhen_findings import (
    FINDING_PROSE_DISPLAY_ORDER,
    Finding,
    OnlyWhenFindingError,
    finding_prose_display_lines,
    serialize_finding,
)
from runspecimen.onlywhen_schemas import (
    MODEL_DESTINATION_KINDS,
    ModelDestination,
)
from runspecimen.onlywhen_snapshots import DEFAULT_PER_FILE_BYTE_LIMIT

CURRENT_PRIVATE_ANSWER_SCHEMA_VERSION = 1
SUPPORTED_PRIVATE_ANSWER_SCHEMA_VERSIONS = frozenset({1})

SCHEMA_KIND_PRIVATE_ANSWER_PREVIEW = "onlywhen.private_answer_preview"
SCHEMA_KIND_CLOUD_DISCLOSURE = "onlywhen.private_answer_cloud_disclosure"

TRANSMISSION_STATE_PREVIEW = "preview"
KNOWN_TRANSMISSION_STATES = frozenset({TRANSMISSION_STATE_PREVIEW})

# Fields that may appear on a minimized disclosure item (handoff Private
# Answers preview: alias letter, period kind, amount/currency only).
DISCLOSABLE_ITEM_FIELDS = frozenset(
    {
        "disclosure_alias",
        "period_kind",
        "amount",
        "currency",
    }
)

# Honest "kept on device" inventory shown with every local preview.
DEFAULT_KEPT_LOCAL = (
    "source_files",
    "account_identifiers",
    "merchant_names",
    "exact_dates",
    "raw_rows",
    "unrelated_purchases",
)

# Field / key names that never leave a minimized payload.
_ACCOUNT_IDENTIFIER_KEYS = frozenset(
    {
        "account",
        "account_id",
        "account_number",
        "account_no",
        "iban",
        "pan",
        "card",
        "card_number",
        "routing_number",
        "sort_code",
        "bic",
        "swift",
    }
)

# Conservative patterns for account-like values (IBAN / long digit runs /
# dotted card groups). Redaction is minimization, not anonymity (T7).
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b", re.IGNORECASE)
_LONG_DIGIT_RE = re.compile(r"\b\d{8,19}\b")
_CARD_GROUP_RE = re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b")

DEFAULT_RECURRING_QUERY = "What are my recurring charges?"
DEFAULT_PERIOD_KIND = "Monthly"
DEFAULT_NOVEMBER_PERIOD_LABEL = "2026-11"

_MAX_STRING_CHARS = 16 * 1024
_MAX_LIST_LEN = 256
_MAX_ITEMS = 64


class OnlyWhenPrivateAnswersError(RunSpecimenError):
    """Private Answers preview / disclosure failed (fail closed)."""


def _require_str(obj: Any, label: str) -> str:
    if not isinstance(obj, str) or not obj:
        raise OnlyWhenPrivateAnswersError(f"{label} must be a non-empty string")
    if "\x00" in obj:
        raise OnlyWhenPrivateAnswersError(f"{label} must not contain NUL bytes")
    if len(obj) > _MAX_STRING_CHARS:
        raise OnlyWhenPrivateAnswersError(
            f"{label} exceeds max length {_MAX_STRING_CHARS} characters"
        )
    return obj


def _require_bool(obj: Any, label: str) -> bool:
    if not isinstance(obj, bool):
        raise OnlyWhenPrivateAnswersError(f"{label} must be a JSON boolean")
    return obj


def _reject_unknown(obj: Mapping[str, Any], allowed: set[str], label: str) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise OnlyWhenPrivateAnswersError(
            f"{label} contains unknown field(s): {', '.join(unknown)}"
        )


def _decimal_str(value: Decimal) -> str:
    return format(value, "f")


def _quantize_money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"))


def disclosure_alias_for_index(index: int) -> str:
    """Stable Merchant A / B / C … alias for minimized disclosure."""
    if index < 0 or index > 25:
        raise OnlyWhenPrivateAnswersError(
            "disclosure alias index must be in 0..25 for first-pack previews"
        )
    return f"Merchant {chr(ord('A') + index)}"


def text_looks_like_account_identifier(text: str) -> bool:
    """True when ``text`` matches conservative account-id patterns."""
    if not isinstance(text, str) or not text:
        return False
    if _IBAN_RE.search(text):
        return True
    if _CARD_GROUP_RE.search(text):
        return True
    if _LONG_DIGIT_RE.search(text):
        return True
    return False


def assert_no_account_identifiers(
    payload: Mapping[str, Any] | Sequence[Any] | str,
    *,
    label: str = "payload",
) -> None:
    """Fail closed if account-like keys or values appear in a minimized tree."""
    if isinstance(payload, str):
        if text_looks_like_account_identifier(payload):
            raise OnlyWhenPrivateAnswersError(
                f"{label} must not contain account identifiers"
            )
        return
    if isinstance(payload, Mapping):
        for key, value in payload.items():
            key_s = str(key)
            key_norm = key_s.strip().lower().replace("-", "_").replace(" ", "_")
            if key_norm in _ACCOUNT_IDENTIFIER_KEYS:
                raise OnlyWhenPrivateAnswersError(
                    f"{label} must not include account identifier field {key_s!r}"
                )
            assert_no_account_identifiers(value, label=f"{label}.{key_s}")
        return
    if isinstance(payload, (list, tuple)):
        for i, item in enumerate(payload):
            assert_no_account_identifiers(item, label=f"{label}[{i}]")
        return
    # Numbers / bools / None are fine; other types fail closed.
    if payload is None or isinstance(payload, (int, float, bool, Decimal)):
        return
    raise OnlyWhenPrivateAnswersError(
        f"{label} has unsupported type {type(payload).__name__}"
    )


@dataclass(frozen=True)
class MinimizedDisclosureItem:
    """One allowlisted disclosure row (alias + amount; no raw merchant)."""

    disclosure_alias: str
    period_kind: str
    amount: Decimal
    currency: str

    def __post_init__(self) -> None:
        alias = _require_str(self.disclosure_alias, "disclosure_alias")
        period = _require_str(self.period_kind, "period_kind")
        currency = _require_str(self.currency, "currency").upper()
        if not isinstance(self.amount, Decimal):
            raise OnlyWhenPrivateAnswersError("amount must be a Decimal")
        amount = _quantize_money(self.amount)
        object.__setattr__(self, "disclosure_alias", alias)
        object.__setattr__(self, "period_kind", period)
        object.__setattr__(self, "currency", currency)
        object.__setattr__(self, "amount", amount)
        assert_no_account_identifiers(alias, label="disclosure_alias")
        assert_no_account_identifiers(period, label="period_kind")

    def to_dict(self) -> dict[str, str]:
        raw = {
            "disclosure_alias": self.disclosure_alias,
            "period_kind": self.period_kind,
            "amount": _decimal_str(self.amount),
            "currency": self.currency,
        }
        unknown = set(raw) - DISCLOSABLE_ITEM_FIELDS
        if unknown:
            raise OnlyWhenPrivateAnswersError(
                f"minimized item leaked non-allowlisted fields: {sorted(unknown)}"
            )
        assert_no_account_identifiers(raw, label="minimized_item")
        return raw


@dataclass(frozen=True)
class PrivateAnswerPreview:
    """Local Private Answers preview (never a transmission receipt)."""

    schema_version: int
    preview_id: str
    query: str
    period_label: str
    transmission_state: str
    transmitted: bool
    disclosed_fields: tuple[str, ...]
    kept_local: tuple[str, ...]
    items: tuple[MinimizedDisclosureItem, ...]
    model_destination: ModelDestination | None
    finding_prose_lines: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.schema_version not in SUPPORTED_PRIVATE_ANSWER_SCHEMA_VERSIONS:
            raise OnlyWhenPrivateAnswersError(
                f"unsupported private-answer schema_version: {self.schema_version}"
            )
        preview_id = _require_str(self.preview_id, "preview_id")
        query = _require_str(self.query, "query")
        period = _require_str(self.period_label, "period_label")
        state = _require_str(self.transmission_state, "transmission_state")
        if state not in KNOWN_TRANSMISSION_STATES:
            raise OnlyWhenPrivateAnswersError(
                f"unknown transmission_state {state!r}; "
                f"known: {sorted(KNOWN_TRANSMISSION_STATES)}"
            )
        transmitted = _require_bool(self.transmitted, "transmitted")
        # Local default path: preview is never a transmission.
        if state == TRANSMISSION_STATE_PREVIEW and transmitted:
            raise OnlyWhenPrivateAnswersError(
                "preview transmission_state must not set transmitted=true "
                "(preview ≠ transmitted)"
            )
        if not isinstance(self.disclosed_fields, tuple) or not self.disclosed_fields:
            raise OnlyWhenPrivateAnswersError(
                "disclosed_fields must be a non-empty tuple"
            )
        for i, field in enumerate(self.disclosed_fields):
            name = _require_str(field, f"disclosed_fields[{i}]")
            if name not in DISCLOSABLE_ITEM_FIELDS:
                raise OnlyWhenPrivateAnswersError(
                    f"disclosed field {name!r} is outside the Private Answers "
                    f"allowlist {sorted(DISCLOSABLE_ITEM_FIELDS)}"
                )
        if not isinstance(self.kept_local, tuple) or not self.kept_local:
            raise OnlyWhenPrivateAnswersError("kept_local must be a non-empty tuple")
        for i, name in enumerate(self.kept_local):
            _require_str(name, f"kept_local[{i}]")
        if not isinstance(self.items, tuple):
            raise OnlyWhenPrivateAnswersError("items must be a tuple")
        if len(self.items) > _MAX_ITEMS:
            raise OnlyWhenPrivateAnswersError(
                f"items exceeds max length {_MAX_ITEMS}"
            )
        for item in self.items:
            if not isinstance(item, MinimizedDisclosureItem):
                raise OnlyWhenPrivateAnswersError(
                    "items must be MinimizedDisclosureItem values"
                )
        if self.model_destination is not None and not isinstance(
            self.model_destination, ModelDestination
        ):
            raise OnlyWhenPrivateAnswersError(
                "model_destination must be ModelDestination or None"
            )
        if not isinstance(self.finding_prose_lines, tuple):
            raise OnlyWhenPrivateAnswersError(
                "finding_prose_lines must be a tuple of (key, text) pairs"
            )
        for i, pair in enumerate(self.finding_prose_lines):
            if (
                not isinstance(pair, tuple)
                or len(pair) != 2
                or not isinstance(pair[0], str)
                or not isinstance(pair[1], str)
            ):
                raise OnlyWhenPrivateAnswersError(
                    f"finding_prose_lines[{i}] must be a (str, str) pair"
                )
            if pair[0] not in FINDING_PROSE_DISPLAY_ORDER:
                raise OnlyWhenPrivateAnswersError(
                    f"finding_prose_lines[{i}] key {pair[0]!r} is outside "
                    f"canonical order {FINDING_PROSE_DISPLAY_ORDER}"
                )
        object.__setattr__(self, "preview_id", preview_id)
        object.__setattr__(self, "query", query)
        object.__setattr__(self, "period_label", period)
        object.__setattr__(self, "transmission_state", state)
        object.__setattr__(self, "transmitted", transmitted)

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "schema_kind": SCHEMA_KIND_PRIVATE_ANSWER_PREVIEW,
            "schema_version": self.schema_version,
            "preview_id": self.preview_id,
            "query": self.query,
            "period_label": self.period_label,
            "transmission_state": self.transmission_state,
            "transmitted": self.transmitted,
            "disclosed_fields": list(self.disclosed_fields),
            "kept_local": list(self.kept_local),
            "items": [item.to_dict() for item in self.items],
            "model_destination": (
                None
                if self.model_destination is None
                else self.model_destination.to_dict()
            ),
            "finding_prose_lines": [
                {"key": key, "text": text} for key, text in self.finding_prose_lines
            ],
        }
        assert_preview_not_transmitted(self)
        assert_no_account_identifiers(payload, label="private_answer_preview")
        return payload


@dataclass(frozen=True)
class CloudDisclosure:
    """Explicit cloud destination + field disclosure (T7 / OW-M1-10)."""

    schema_version: int
    destination: ModelDestination
    disclosed_fields: tuple[str, ...]
    preview_id: str

    def __post_init__(self) -> None:
        if self.schema_version not in SUPPORTED_PRIVATE_ANSWER_SCHEMA_VERSIONS:
            raise OnlyWhenPrivateAnswersError(
                f"unsupported cloud-disclosure schema_version: {self.schema_version}"
            )
        if not isinstance(self.destination, ModelDestination):
            raise OnlyWhenPrivateAnswersError(
                "cloud disclosure destination must be a ModelDestination"
            )
        if self.destination.kind != "cloud":
            raise OnlyWhenPrivateAnswersError(
                "cloud disclosure destination.kind must be 'cloud'"
            )
        _require_str(self.destination.label, "destination.label")
        if not isinstance(self.disclosed_fields, tuple) or not self.disclosed_fields:
            raise OnlyWhenPrivateAnswersError(
                "cloud disclosure requires explicit disclosed_fields"
            )
        for i, field in enumerate(self.disclosed_fields):
            name = _require_str(field, f"disclosed_fields[{i}]")
            if name not in DISCLOSABLE_ITEM_FIELDS:
                raise OnlyWhenPrivateAnswersError(
                    f"cloud disclosed field {name!r} is outside the allowlist "
                    f"{sorted(DISCLOSABLE_ITEM_FIELDS)}"
                )
        _require_str(self.preview_id, "preview_id")

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "schema_kind": SCHEMA_KIND_CLOUD_DISCLOSURE,
            "schema_version": self.schema_version,
            "preview_id": self.preview_id,
            "destination": self.destination.to_dict(),
            "disclosed_fields": list(self.disclosed_fields),
            # Disclosure is consent metadata — not a transmission receipt.
            "transmitted": False,
        }
        assert_no_account_identifiers(payload, label="cloud_disclosure")
        return payload


def _parse_optional_model_destination(raw: Any) -> ModelDestination | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise OnlyWhenPrivateAnswersError("model_destination must be an object")
    _reject_unknown(raw, {"kind", "label"}, "model_destination")
    kind = _require_str(raw.get("kind"), "model_destination.kind")
    if kind not in MODEL_DESTINATION_KINDS:
        raise OnlyWhenPrivateAnswersError(
            f"model_destination.kind must be one of "
            f"{sorted(MODEL_DESTINATION_KINDS)}; got {kind!r}"
        )
    return ModelDestination(
        kind=kind,
        label=_require_str(raw.get("label"), "model_destination.label"),
    )


def assert_preview_not_transmitted(preview: PrivateAnswerPreview) -> None:
    """Acceptance: preview ≠ transmitted mark."""
    if not isinstance(preview, PrivateAnswerPreview):
        raise OnlyWhenPrivateAnswersError(
            "assert_preview_not_transmitted requires a PrivateAnswerPreview"
        )
    if preview.transmission_state == TRANSMISSION_STATE_PREVIEW and preview.transmitted:
        raise OnlyWhenPrivateAnswersError(
            "preview must not be marked transmitted"
        )
    if preview.transmitted:
        raise OnlyWhenPrivateAnswersError(
            "Private Answers local/cloud disclosure objects never set "
            "transmitted=true in OW-M1-10 (no network send path)"
        )


def assert_cloud_mode_disclosed(
    *,
    destination: ModelDestination | None,
    disclosed_fields: Sequence[str] | None,
) -> ModelDestination:
    """Cloud mode fails closed without destination + field disclosure."""
    if destination is None:
        raise OnlyWhenPrivateAnswersError(
            "cloud mode requires an explicit model destination"
        )
    if not isinstance(destination, ModelDestination):
        raise OnlyWhenPrivateAnswersError(
            "cloud mode destination must be a ModelDestination"
        )
    if destination.kind != "cloud":
        raise OnlyWhenPrivateAnswersError(
            "cloud mode destination.kind must be 'cloud' "
            f"(got {destination.kind!r})"
        )
    if destination.kind not in MODEL_DESTINATION_KINDS:
        raise OnlyWhenPrivateAnswersError(
            f"unknown model destination kind {destination.kind!r}"
        )
    _require_str(destination.label, "destination.label")
    if disclosed_fields is None:
        raise OnlyWhenPrivateAnswersError(
            "cloud mode requires explicit disclosed_fields"
        )
    if not isinstance(disclosed_fields, (list, tuple)):
        raise OnlyWhenPrivateAnswersError("disclosed_fields must be a list or tuple")
    if len(disclosed_fields) > _MAX_LIST_LEN:
        raise OnlyWhenPrivateAnswersError(
            f"disclosed_fields exceeds max length {_MAX_LIST_LEN}"
        )
    if not disclosed_fields:
        raise OnlyWhenPrivateAnswersError(
            "cloud mode requires a non-empty disclosed_fields list"
        )
    for i, field in enumerate(disclosed_fields):
        name = _require_str(field, f"disclosed_fields[{i}]")
        if name not in DISCLOSABLE_ITEM_FIELDS:
            raise OnlyWhenPrivateAnswersError(
                f"cloud disclosed field {name!r} is outside the allowlist "
                f"{sorted(DISCLOSABLE_ITEM_FIELDS)}"
            )
    return destination


def render_finding_for_private_answers(
    finding: Finding,
) -> tuple[tuple[str, str], ...]:
    """Validate finding prose via findings gates; return T13 display lines."""
    if not isinstance(finding, Finding):
        raise OnlyWhenPrivateAnswersError(
            "render_finding_for_private_answers requires a Finding"
        )
    try:
        # Defence in depth: serializer gates before display.
        serialize_finding(finding)
        lines = finding_prose_display_lines(finding)
    except OnlyWhenFindingError as exc:
        raise OnlyWhenPrivateAnswersError(
            f"finding prose failed OnlyWhen findings validation: {exc}"
        ) from exc
    # Confirm order groups match the canonical constant.
    seen_keys = [key for key, _ in lines]
    allowed = set(FINDING_PROSE_DISPLAY_ORDER)
    if any(key not in allowed for key in seen_keys):
        raise OnlyWhenPrivateAnswersError(
            "finding renderer emitted keys outside canonical prose order"
        )
    # Relative order of first occurrences must follow FINDING_PROSE_DISPLAY_ORDER.
    first_index = {key: FINDING_PROSE_DISPLAY_ORDER.index(key) for key in allowed}
    last_rank = -1
    for key in seen_keys:
        rank = first_index[key]
        if rank < last_rank:
            raise OnlyWhenPrivateAnswersError(
                "finding renderer broke canonical prose order "
                f"{FINDING_PROSE_DISPLAY_ORDER}"
            )
        last_rank = rank
    return lines


def minimize_charge_rows(
    rows: Sequence[ChargeRow],
    *,
    period_kind: str = DEFAULT_PERIOD_KIND,
) -> tuple[MinimizedDisclosureItem, ...]:
    """Build allowlisted disclosure items with Merchant A/B/C aliases."""
    if not isinstance(rows, (list, tuple)):
        raise OnlyWhenPrivateAnswersError("rows must be a sequence of ChargeRow")
    if len(rows) > _MAX_ITEMS:
        raise OnlyWhenPrivateAnswersError(f"rows exceeds max length {_MAX_ITEMS}")
    items: list[MinimizedDisclosureItem] = []
    for index, row in enumerate(rows):
        if not isinstance(row, ChargeRow):
            raise OnlyWhenPrivateAnswersError("rows must be ChargeRow values")
        # Raw merchant names / dates / notes / account-bearing notes stay local.
        items.append(
            MinimizedDisclosureItem(
                disclosure_alias=disclosure_alias_for_index(index),
                period_kind=period_kind,
                amount=_quantize_money(row.amount),
                currency=row.currency.upper(),
            )
        )
    return tuple(items)


def build_local_preview(
    rows: Sequence[ChargeRow] | ChargesAnalysis,
    *,
    preview_id: str,
    period_label: str,
    query: str = DEFAULT_RECURRING_QUERY,
    period_kind: str = DEFAULT_PERIOD_KIND,
    model_destination: ModelDestination | None = None,
    finding: Finding | None = None,
    kept_local: Sequence[str] = DEFAULT_KEPT_LOCAL,
) -> PrivateAnswerPreview:
    """Construct a local-only Private Answers preview (no network).

    Default ``model_destination`` is local / none. Cloud destinations are
    allowed on the preview object only as disclosure intent; transmission
    still requires ``build_cloud_disclosure`` and never sets ``transmitted``.
    """
    if isinstance(rows, ChargesAnalysis):
        charge_rows = rows.rows
    else:
        charge_rows = rows
    items = minimize_charge_rows(charge_rows, period_kind=period_kind)
    disclosed_fields = tuple(sorted(DISCLOSABLE_ITEM_FIELDS))
    kept = tuple(_require_str(x, f"kept_local[{i}]") for i, x in enumerate(kept_local))
    if not kept:
        raise OnlyWhenPrivateAnswersError("kept_local must be non-empty")

    dest = model_destination
    if dest is None:
        dest = ModelDestination(kind="local", label="On this Mac")
    if dest.kind == "cloud":
        # Preview may name a cloud intent, but building it does not transmit.
        # Explicit disclosure is a separate object.
        pass
    elif dest.kind not in MODEL_DESTINATION_KINDS:
        raise OnlyWhenPrivateAnswersError(
            f"unknown model destination kind {dest.kind!r}"
        )

    finding_lines: tuple[tuple[str, str], ...] = ()
    if finding is not None:
        finding_lines = render_finding_for_private_answers(finding)

    preview = PrivateAnswerPreview(
        schema_version=CURRENT_PRIVATE_ANSWER_SCHEMA_VERSION,
        preview_id=preview_id,
        query=query,
        period_label=period_label,
        transmission_state=TRANSMISSION_STATE_PREVIEW,
        transmitted=False,
        disclosed_fields=disclosed_fields,
        kept_local=kept,
        items=items,
        model_destination=dest,
        finding_prose_lines=finding_lines,
    )
    assert_preview_not_transmitted(preview)
    assert_no_account_identifiers(preview.to_dict(), label="local_preview")
    return preview


def build_cloud_disclosure(
    preview: PrivateAnswerPreview,
    *,
    destination: ModelDestination | None,
    disclosed_fields: Sequence[str] | None = None,
) -> CloudDisclosure:
    """Bind explicit cloud destination + fields; never marks transmitted."""
    if not isinstance(preview, PrivateAnswerPreview):
        raise OnlyWhenPrivateAnswersError(
            "build_cloud_disclosure requires a PrivateAnswerPreview"
        )
    assert_preview_not_transmitted(preview)
    fields = (
        tuple(disclosed_fields)
        if disclosed_fields is not None
        else preview.disclosed_fields
    )
    dest = assert_cloud_mode_disclosed(
        destination=destination, disclosed_fields=fields
    )
    disclosure = CloudDisclosure(
        schema_version=CURRENT_PRIVATE_ANSWER_SCHEMA_VERSION,
        destination=dest,
        disclosed_fields=tuple(fields),
        preview_id=preview.preview_id,
    )
    # Still not transmitted — OW-M1-10 has no network send path.
    if disclosure.to_dict().get("transmitted") is not False:
        raise OnlyWhenPrivateAnswersError(
            "cloud disclosure must keep transmitted=false"
        )
    return disclosure


def build_november_recurring_preview(
    charges: ChargesAnalysis | Sequence[ChargeRow],
    *,
    finding: Finding | None = None,
    preview_id: str = "pa-november-recurring-2026",
) -> PrivateAnswerPreview:
    """Handoff Private Answers preview for November recurring charges."""
    return build_local_preview(
        charges,
        preview_id=preview_id,
        period_label=DEFAULT_NOVEMBER_PERIOD_LABEL,
        query=DEFAULT_RECURRING_QUERY,
        period_kind=DEFAULT_PERIOD_KIND,
        model_destination=ModelDestination(kind="local", label="On this Mac"),
        finding=finding,
    )


def november_preview_from_workspace(
    workspace: Path | str,
    *,
    charges_relpath: str = "docs/onlywhen/fixtures/statements/november-charges.csv",
    finding: Finding | None = None,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> PrivateAnswerPreview:
    """Load November charges via nofollow workspace read; build local preview."""
    text = load_csv_text_nofollow(
        workspace, charges_relpath, byte_limit=byte_limit
    )
    charges = analyze_charges_csv_text(text)
    return build_november_recurring_preview(charges, finding=finding)


def preview_to_json(preview: PrivateAnswerPreview, *, indent: int | None = 2) -> str:
    """JSON text of a local preview; re-checks preview ≠ transmitted."""
    return json.dumps(preview.to_dict(), indent=indent, sort_keys=True)


def preview_from_dict(obj: Mapping[str, Any]) -> PrivateAnswerPreview:
    """Parse a preview document; unknown fields fail closed."""
    if not isinstance(obj, Mapping):
        raise OnlyWhenPrivateAnswersError("preview payload must be an object")
    _reject_unknown(
        obj,
        {
            "schema_kind",
            "schema_version",
            "preview_id",
            "query",
            "period_label",
            "transmission_state",
            "transmitted",
            "disclosed_fields",
            "kept_local",
            "items",
            "model_destination",
            "finding_prose_lines",
        },
        "private_answer_preview",
    )
    kind = _require_str(obj.get("schema_kind"), "schema_kind")
    if kind != SCHEMA_KIND_PRIVATE_ANSWER_PREVIEW:
        raise OnlyWhenPrivateAnswersError(
            f"schema_kind must be {SCHEMA_KIND_PRIVATE_ANSWER_PREVIEW!r}"
        )
    version = obj.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise OnlyWhenPrivateAnswersError("schema_version must be a JSON integer")
    if version not in SUPPORTED_PRIVATE_ANSWER_SCHEMA_VERSIONS:
        raise OnlyWhenPrivateAnswersError(
            f"unsupported private-answer schema_version: {version}"
        )

    items_raw = obj.get("items")
    if not isinstance(items_raw, list):
        raise OnlyWhenPrivateAnswersError("items must be an array")
    if len(items_raw) > _MAX_ITEMS:
        raise OnlyWhenPrivateAnswersError(f"items exceeds max length {_MAX_ITEMS}")
    items: list[MinimizedDisclosureItem] = []
    for i, raw in enumerate(items_raw):
        if not isinstance(raw, Mapping):
            raise OnlyWhenPrivateAnswersError(f"items[{i}] must be an object")
        _reject_unknown(raw, set(DISCLOSABLE_ITEM_FIELDS), f"items[{i}]")
        amount_raw = raw.get("amount")
        try:
            amount = Decimal(str(amount_raw))
        except Exception as exc:  # noqa: BLE001 — fail closed on bad amount
            raise OnlyWhenPrivateAnswersError(
                f"items[{i}].amount is not a decimal"
            ) from exc
        items.append(
            MinimizedDisclosureItem(
                disclosure_alias=_require_str(
                    raw.get("disclosure_alias"), f"items[{i}].disclosure_alias"
                ),
                period_kind=_require_str(
                    raw.get("period_kind"), f"items[{i}].period_kind"
                ),
                amount=amount,
                currency=_require_str(raw.get("currency"), f"items[{i}].currency"),
            )
        )

    disclosed_raw = obj.get("disclosed_fields")
    if not isinstance(disclosed_raw, list):
        raise OnlyWhenPrivateAnswersError("disclosed_fields must be an array")
    disclosed = tuple(
        _require_str(x, f"disclosed_fields[{i}]") for i, x in enumerate(disclosed_raw)
    )
    kept_raw = obj.get("kept_local")
    if not isinstance(kept_raw, list):
        raise OnlyWhenPrivateAnswersError("kept_local must be an array")
    kept = tuple(
        _require_str(x, f"kept_local[{i}]") for i, x in enumerate(kept_raw)
    )

    finding_lines_raw = obj.get("finding_prose_lines", [])
    if not isinstance(finding_lines_raw, list):
        raise OnlyWhenPrivateAnswersError("finding_prose_lines must be an array")
    finding_lines: list[tuple[str, str]] = []
    for i, entry in enumerate(finding_lines_raw):
        if not isinstance(entry, Mapping):
            raise OnlyWhenPrivateAnswersError(
                f"finding_prose_lines[{i}] must be an object"
            )
        _reject_unknown(entry, {"key", "text"}, f"finding_prose_lines[{i}]")
        finding_lines.append(
            (
                _require_str(entry.get("key"), f"finding_prose_lines[{i}].key"),
                _require_str(entry.get("text"), f"finding_prose_lines[{i}].text"),
            )
        )

    dest = _parse_optional_model_destination(obj.get("model_destination"))

    preview = PrivateAnswerPreview(
        schema_version=version,
        preview_id=_require_str(obj.get("preview_id"), "preview_id"),
        query=_require_str(obj.get("query"), "query"),
        period_label=_require_str(obj.get("period_label"), "period_label"),
        transmission_state=_require_str(
            obj.get("transmission_state"), "transmission_state"
        ),
        transmitted=_require_bool(obj.get("transmitted"), "transmitted"),
        disclosed_fields=disclosed,
        kept_local=kept,
        items=tuple(items),
        model_destination=dest,
        finding_prose_lines=tuple(finding_lines),
    )
    assert_preview_not_transmitted(preview)
    assert_no_account_identifiers(preview.to_dict(), label="private_answer_preview")
    return preview
