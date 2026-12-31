"""OnlyWhen Private Answers privacy defaults (OW-M1-10).

Local minimization preview for Private Answers: typed field allowlist, stable
merchant aliases, preview ≠ transmitted, and cloud-mode disclosure that
fails closed without an explicit destination + disclosed fields.

Structural privacy (review fix): allowlist by type — do not rely on
detecting bad free-form values. Minimized item fields are closed/typed;
payload keys must exactly match the allowlist at each nesting level.

No model calls. No network in the default local path. Never writes user
sources. Does not weaken TTY ``APPROVE``, the read-only dashboard, or
protected-mode coverage refusals. Agents never type ``APPROVE`` or pass
``--human-invoked``.

Attached findings stay process-local: the preview JSON carries only a
local ``finding_id`` reference (never evidence / merchants / dates). The
id string round-trips on the preview; the in-memory ``Finding`` body is
attached only in-process and validated via ``serialize_finding`` (full
prose / joint gates). Display lines are always derived with
``finding_prose_display_lines`` in T13 order — never deserialized from the
preview document. Finding × cloud stays refused. Refusal messages never
echo rejected free-text values (merchant / email / path).
"""

from __future__ import annotations

import datetime
import json
import re
import unicodedata
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence, Union

from runspecimen.errors import RunSpecimenError
from runspecimen.onlywhen_csv import (
    ChargeRow,
    ChargesAnalysis,
    analyze_charges_csv_text,
    load_csv_text_nofollow,
)
from runspecimen.onlywhen_findings import (
    FINDING_KIND_MERCHANT_OBSERVATION,
    FINDING_KIND_MONTHLY_TOTAL,
    FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
    Finding,
    KNOWN_FINDING_KINDS,
    OnlyWhenFindingError,
    _require_currency_code,
    _require_finding_id_format,
    _require_money_amount,
    assert_evidence_bound,
    evidence_index_from_charge_rows,
    serialize_finding,
)

# Canonical Private Answers display order (T13); derived from serialize_finding.
FINDING_PROSE_DISPLAY_ORDER: tuple[str, ...] = (
    "finding_id",
    "title",
    "summary",
    "labels",
    "expression",
    "step_labels",
)

_PRIVATE_ANSWERS_ALLOWED_FINDING_KINDS = frozenset(
    {
        FINDING_KIND_MONTHLY_TOTAL,
        FINDING_KIND_MERCHANT_OBSERVATION,
        FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
    }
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

# Typed disclosable item fields (closed shapes; no free-form strings).
DISCLOSABLE_ITEM_FIELDS = frozenset(
    {
        "disclosure_alias",
        "period_kind",
        "amount",
        "currency",
    }
)

PERIOD_KIND_MONTHLY = "Monthly"
KNOWN_PERIOD_KINDS = frozenset({PERIOD_KIND_MONTHLY})

# Generator emits Merchant A … Merchant Z; deserialize accepts A–ZZ.
DISCLOSURE_ALIAS_RE = re.compile(r"^Merchant [A-Z]{1,2}$")

# Honest "kept on device" inventory shown with every local preview.
DEFAULT_KEPT_LOCAL = (
    "source_files",
    "account_identifiers",
    "merchant_names",
    "exact_dates",
    "raw_rows",
    "unrelated_purchases",
)
# Closed inventory: kept_local must declare exactly this set (no under-claim).
KEPT_LOCAL_INVENTORY = frozenset(DEFAULT_KEPT_LOCAL)

# Preview wire form for an attached Finding: local reference only.
_FINDING_LOCAL_REF_ALLOWED_KEYS = frozenset({"finding_id"})

_PREVIEW_ALLOWED_KEYS = frozenset(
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
        "finding",
    }
)

_CLOUD_DISCLOSURE_ALLOWED_KEYS = frozenset(
    {
        "schema_kind",
        "schema_version",
        "preview_id",
        "destination",
        "disclosed_fields",
        "transmitted",
    }
)

_MODEL_DESTINATION_ALLOWED_KEYS = frozenset({"kind", "label"})

# Exact banned account-key names (defence in depth on value trees).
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

# Labeled IBAN body (``IBAN RO77…`` / ``IBANRO77…`` / ``Show IBAN RO77…``).
# BBAN must contain a digit so letter-only tails (``My10subscriptionsin``) after
# calendar stripping cannot false-positive as IBANs.
_IBAN_LABELED_RE = re.compile(
    r"IBAN([A-Z]{2}\d{2}(?=[A-Z0-9]*\d)[A-Z0-9]{11,30})",
    re.IGNORECASE,
)
# Standalone IBAN body: not embedded in surrounding alphanumerics (avoids
# false hits like ``my2026recurringcharges``). BBAN requires a digit.
_IBAN_STANDALONE_RE = re.compile(
    r"(?<![A-Z0-9])([A-Z]{2}\d{2}(?=[A-Z0-9]*\d)[A-Z0-9]{11,30})(?![A-Z0-9])",
    re.IGNORECASE,
)
# Ordinary calendar years / year-months glued into prose must not become false
# IBANs after separator fold (``In 2026, …`` / ``In 2026-11, …``).
_CALENDAR_YYYYMM_RE = re.compile(r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])")
_CALENDAR_YEAR_RE = re.compile(r"(?:19|20)\d{2}")
# Grouped / spaced IBAN candidates on hyphen-normalized text. Group widths are
# unconstrained here; ``_compact_grouped_iban_hyphens`` takes the shortest
# prefix that compacts to a valid IBAN length so trailing English
# (``… GH78 in the past year``) and uneven groups (``AB12CD34``) both work.
_IBAN_GROUPED_CANDIDATE_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Z]{2}\d{2}(?:-[A-Z0-9]+)*)",
    re.IGNORECASE,
)
# Exact calendar tokens on hyphen-normalized scan text (prose date exclusion).
_EXACT_DATE_TOKEN_RE = re.compile(
    r"(?<![0-9])(?:19|20)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])(?![0-9])"
)
_EXACT_YEAR_MONTH_TOKEN_RE = re.compile(
    r"(?<![0-9])(?:19|20)\d{2}-(?:0[1-9]|1[0-2])(?![0-9])"
)
_EXACT_YEAR_TOKEN_RE = re.compile(r"(?<![0-9])(?:19|20)\d{2}(?![0-9])")
# Structural year segments in default finding / preview ids (not merchant content).
_FIXED_YEAR_SEGMENT_RE = re.compile(r"^(?:19|20)\d{2}$")
# Trailing sentence punctuation that can defeat the email TLD boundary.
_EMAIL_TRAILING_SENTENCE_PUNCT_RE = re.compile(r"[.,;:!?]+(?=\s|$)|[.,;:!?]+$")
# Defence-in-depth for free-text envelope fields (preview_id / query / …).
_EMAIL_RE = re.compile(
    r"(?<![A-Z0-9._%+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}(?![A-Z0-9._%+-])",
    re.IGNORECASE,
)

DEFAULT_RECURRING_QUERY = "What are my recurring charges?"
DEFAULT_PERIOD_KIND = PERIOD_KIND_MONTHLY
DEFAULT_NOVEMBER_PERIOD_LABEL = "2026-11"
DEFAULT_NOVEMBER_PREVIEW_ID = "pa-november-recurring-2026"

# Categories kept local as unrelated purchases (not disclosed as Monthly).
# Matched after ``_normalize_category_token`` (NFKC / Cf·Cc→``-`` / Pd→``-``).
_UNRELATED_PURCHASE_CATEGORIES = frozenset(
    {
        "one-off",
        "oneoff",
        "one-time",
        "onetime",
        "gift",
        "unrelated",
        "non-recurring",
        "nonrecurring",
        "not-recurring",
        "notrecurring",
    }
)
# Explicit negative assignments must NOT treat the row as unrelated
# (``one-off=no``, ``gift=false``, ``non-recurring=false``). Soft-hyphen-aware
# scrub lives in ``_SOFT_HYPHEN_NEGATIVE_ASSIGNMENT_RE`` (compiled below).
# Fail-closed allowlist: only these normalized tokens may become Monthly items.
# Unknown / novel categories stay local as unrelated purchases.
_RECURRING_PURCHASE_CATEGORIES = frozenset(
    {
        "dining",
        "transit",
        "subscriptions",
        "subscription",
        "recurring",
        "monthly",
    }
)

# Cloud-intent envelope strings (T7 residual): closed forms only — no free-text
# merchant / email / path leaking into serialized preview JSON. Local-only
# previews still accept free text subject to account-id scanning.
CLOUD_ALLOWED_QUERIES = frozenset({DEFAULT_RECURRING_QUERY})
# ASCII digits only — Unicode / full-width digits must not fullmatch.
CLOUD_PERIOD_LABEL_RE = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])$")
# Opaque cloud preview ids only: allowlisted handoff id, or ``pa-<hex>`` with
# at least one digit 0-9 and at least one hex letter a-f. Letter-only hex words
# (``pa-decafcafe``) are refused so merchant-derived tokens cannot survive
# fresh construction or reconstruction. Digit-bearing bodies that embed
# high-risk merchant roots (``pa-deadcafe01``), unsafe alphabetic runs
# (``pa-decaf2026``), short low-entropy merchant-code shapes (``pa-ab12cd34``),
# or short merchant-code paddings of length 9–11 (``pa-ab12cd34f``) are refused
# by ``_require_cloud_preview_id`` on every path, including reconstruction
# without source rows. Classic / longer opaque hex (``pa-1be2fc390d27`` /
# ``pa-09a6dcefb3972b14`` / ``pa-deadbeef01``) stays accepted unless it
# actually embeds merchant tokens. Hyphenated dictionary words
# (``pa-cafe-alba``, ``pa-alba``) are also refused.
CLOUD_PREVIEW_ID_RE = re.compile(
    r"^pa-(?=[a-f0-9]*[0-9])(?=[a-f0-9]*[a-f])[a-f0-9]{8,64}$"
)
CLOUD_ALLOWED_PREVIEW_IDS = frozenset({DEFAULT_NOVEMBER_PREVIEW_ID})
DEFAULT_CLOUD_DESTINATION_LABEL = "Example Cloud Model"
# Wire finding ids use the OW-M1-05 digest shape only (``finding-`` + 64 hex).
# Merchant tokens include short names (``bp``); length-1 noise stays out.
_MERCHANT_TOKEN_RE = re.compile(r"[a-z0-9]{2,}", re.IGNORECASE)
# Wire finding_id whose suffix is a single alphabetic merchant name, optionally
# with trailing digits (``finding-alba`` / ``finding-bp`` / ``finding-bp0``) —
# refuse without needing charge-row merchant context.
_FINDING_ID_MERCHANT_SHAPED_SUFFIX_RE = re.compile(
    r"^[a-z]+[0-9]*$", re.IGNORECASE
)
# Opaque hex segment body (same charset/digit rule as cloud ``pa-<hex>``): short
# merchant tokens must not false-positive inside these (``ab`` in ``ab12cd…``).
_OPAQUE_HEX_SEGMENT_RE = re.compile(
    r"^(?=[a-f0-9]*[0-9])(?=[a-f0-9]*[a-f])[a-f0-9]{8,64}$", re.IGNORECASE
)
# Contiguous alphabetic runs inside a segment (for short merchant glue checks).
_ALPHA_RUN_RE = re.compile(r"[a-z]+", re.IGNORECASE)
# Built-in uncertain-merchant-match finding id: exemption is exact-id only so
# caller-selected ``finding-max-…`` / ``finding-match-…`` cannot inherit it.
_BUILTIN_UNCERTAIN_MATCH_FINDING_ID = "finding-uncertain-merchant-match"
# Structural id prefixes / period words / month numbers are not merchant
# content (``pa-…`` / ``finding-…`` / ``november`` / ``total`` / ``11``).
# ``max`` / ``match`` are intentionally absent — they are not global exemptions.
_FIXED_ID_COMPONENT_SEGMENTS = frozenset(
    {
        "pa",
        "finding",
        "november",
        "total",
        "recurring",
        "monthly",
        # Tokens that appear inside the built-in uncertain-match id only; the
        # exemption itself is gated on the exact full finding_id string.
        "uncertain",
        "merchant",
        # Descriptive / aggregate finding-id words (non-merchant vocabulary).
        "sum",
        "top",
        "row",
        "agg",
        "min",
        "avg",
        "count",
        # Month abbreviations (``finding-nov-total-2026-11``).
        "jan",
        "feb",
        "mar",
        "apr",
        "may",
        "jun",
        "jul",
        "aug",
        "sep",
        "oct",
        "nov",
        "dec",
        *(f"{month:02d}" for month in range(1, 13)),
        *(str(month) for month in range(1, 13)),
    }
)
# Known non-merchant descriptive vocabulary for reconstructed multi-segment
# finding ids. Unknown alphabetic segments fail closed as merchant-shaped.
_DESCRIPTIVE_FINDING_ID_SEGMENTS = frozenset(
    _FIXED_ID_COMPONENT_SEGMENTS
    | {
        "astra",
        "note",
        "ok",
        "codex",
        "qa",
        "base",
        "net",
        # November aggregate / observation vocabulary (non-merchant).
        "charges",
        "observation",
        "average",
        "subscriptions",
    }
)
# High-risk merchant roots that must not survive inside opaque hex ids on any
# path (``deadcafe01`` / ``decafcafe01``), including reconstruction without
# source rows. Classic opaque hexspeak (``deadbeef`` / ``abcdef``) stays OK.
_HEX_MERCHANT_RISK_ROOTS = frozenset({"cafe", "alba"})
# Alphabetic runs (≥4 letters) that are merchant-shaped hex words even when
# they do not embed a risk root as a substring (``decaf`` in ``pa-decaf2026``).
# Other ≥4 hex letter runs (``dcef`` / ``beef`` / ``face``) stay accepted so
# opaque ids like ``pa-09a6dcefb3972b14`` are not false-refused.
_UNSAFE_OPAQUE_HEX_RUNS = frozenset({"decaf"})
# Allowlisted classic opaque hexspeak (≥4 letters). Kept for documentation /
# callers; refusal uses risk roots + ``_UNSAFE_OPAQUE_HEX_RUNS`` instead of
# fail-closed unknown runs so mixed opaque hex is not over-refused.
_SAFE_OPAQUE_HEXSPEAK_RUNS = frozenset(
    {
        "deadbeef",
        "abcdef",
        "cafebabe",
        "feedface",
    }
)
# Standalone / calendar-stripped IBAN bodies need enough digits so English
# spending prose (``My10subscriptionsinQ1`` / ``…over12monthsin``) cannot
# false-positive after year stripping. Real IBAN fixtures carry ≥6 digits.
_IBAN_MIN_BODY_DIGITS = 6
# Long alphabetic merchant slug glued to trailing digits (``alba2026``).
_FINDING_ID_ALPHA_DIGIT_GLUE_RE = re.compile(r"^[a-z]{4,}[0-9]+$", re.IGNORECASE)
# Structural word glued to a calendar year (``november2026`` / ``total2026``).
_FINDING_ID_STRUCTURAL_YEAR_GLUE_RE = re.compile(
    r"^([a-z]+)((?:19|20)\d{2})$", re.IGNORECASE
)
# Closed destination labels for cloud intent (no merchant/email free text).
CLOUD_ALLOWED_DESTINATION_LABELS = frozenset(
    {
        DEFAULT_CLOUD_DESTINATION_LABEL,
        "Provider X",
    }
)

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


def _strip_format_controls(text: str) -> str:
    """Drop Cf / Cc / soft hyphen after the caller applies NFKC."""
    out: list[str] = []
    for ch in text:
        if ch == "\u00ad":  # soft hyphen
            continue
        if unicodedata.category(ch) in {"Cf", "Cc"}:
            continue
        out.append(ch)
    return "".join(out)


def _key_noise_stripped(key: str) -> str:
    """NFKC + strip format controls / soft hyphen (for exact-key defence)."""
    return _strip_format_controls(unicodedata.normalize("NFKC", key))


def _reject_unknown(obj: Mapping[str, Any], allowed: set[str], label: str) -> None:
    """Require keys to exactly equal the allowlist (no soft matching).

    Homoglyph / ZWSP / soft-hyphen key variants fail closed: they are not
    exact allowlist members, and any key whose noise-stripped form differs
    from the literal key is refused even if somehow listed.
    """
    if not isinstance(obj, Mapping):
        raise OnlyWhenPrivateAnswersError(f"{label} must be an object")
    unknown: list[str] = []
    noisy: list[str] = []
    for key in obj:
        if not isinstance(key, str):
            raise OnlyWhenPrivateAnswersError(
                f"{label} keys must be strings (got {type(key).__name__})"
            )
        stripped = _key_noise_stripped(key)
        if key not in allowed:
            unknown.append(key)
            continue
        if stripped != key:
            noisy.append(key)
    if unknown:
        raise OnlyWhenPrivateAnswersError(
            f"{label} contains unknown field(s); value refused"
        )
    if noisy:
        raise OnlyWhenPrivateAnswersError(
            f"{label} contains format/zero-width noise in key(s); value refused"
        )


def _decimal_str(value: Decimal) -> str:
    return format(value, "f")


def _require_nonneg_money(value: Decimal, label: str = "amount") -> Decimal:
    """Finite non-negative cent-aligned money via findings gate (sanitized)."""
    failed = False
    try:
        return _require_money_amount(value, label)
    except OnlyWhenFindingError:
        # Capture only; raise outside so __context__ cannot carry findings text.
        failed = True
    if failed:
        raise OnlyWhenPrivateAnswersError(
            f"{label} must be a finite non-negative money amount; value refused"
        )
    raise AssertionError("unreachable")  # pragma: no cover


def _quantize_money(value: Decimal) -> Decimal:
    """Quantize; refuse non-finite / negative / sub-cent / signed-zero amounts."""
    return _require_nonneg_money(value, "amount")


def _require_period_kind(obj: Any, label: str = "period_kind") -> str:
    value = _require_str(obj, label)
    if value not in KNOWN_PERIOD_KINDS:
        raise OnlyWhenPrivateAnswersError(
            f"{label} must be one of {sorted(KNOWN_PERIOD_KINDS)}; value refused"
        )
    return value


def _require_disclosure_alias(obj: Any, label: str = "disclosure_alias") -> str:
    value = _require_str(obj, label)
    if DISCLOSURE_ALIAS_RE.fullmatch(value) is None:
        raise OnlyWhenPrivateAnswersError(
            f"{label} must match {DISCLOSURE_ALIAS_RE.pattern}; value refused"
        )
    return value


def _require_iso_currency(obj: Any, label: str = "currency") -> str:
    """ISO 4217 via onlywhen_findings' currency validator."""
    failed = False
    try:
        return _require_currency_code(obj, label)
    except OnlyWhenFindingError:
        # Capture only; raise outside so __context__/__cause__ stay empty and
        # findings messages (e.g. unknown code 'ZZZ') cannot leak via
        # traceback.format_exception.
        failed = True
    if failed:
        raise OnlyWhenPrivateAnswersError(
            f"{label} must be a known ISO 4217 alphabetic code; value refused"
        )
    raise AssertionError("unreachable")  # pragma: no cover


def _require_cloud_destination_label(
    destination_label: str,
    *,
    label: str = "destination.label",
) -> str:
    """Cloud destination.label must be an allowlisted closed form."""
    value = _require_str(destination_label, label)
    if value not in CLOUD_ALLOWED_DESTINATION_LABELS:
        raise OnlyWhenPrivateAnswersError(
            f"{label} must be an allowlisted cloud destination label; "
            "value refused"
        )
    return value


def _require_cloud_safe_envelope_strings(
    query: str,
    period_label: str,
    *,
    destination_label: Optional[str] = None,
    preview_id: Optional[str] = None,
    label: str = "private_answer_preview",
) -> None:
    """Cloud-intent query/period_label/destination.label/preview_id: closed forms."""
    if query not in CLOUD_ALLOWED_QUERIES:
        raise OnlyWhenPrivateAnswersError(
            f"{label}.query must be an allowlisted cloud query; value refused"
        )
    if CLOUD_PERIOD_LABEL_RE.fullmatch(period_label) is None:
        raise OnlyWhenPrivateAnswersError(
            f"{label}.period_label must match YYYY-MM for cloud intent; "
            "value refused"
        )
    if destination_label is not None:
        _require_cloud_destination_label(
            destination_label, label=f"{label}.destination.label"
        )
    if preview_id is not None:
        _require_cloud_preview_id(preview_id, label=f"{label}.preview_id")


# ISO/IEC 7812 PANs are 8–19 digits. Money amounts with 8–12 integer digits
# (e.g. 10000000.00) are legitimate; OW-M1-10 defines no general amount cap
# beyond finite Decimal quantization. Refuse only PAN-sized integer magnitudes.
_PAN_AMOUNT_INTEGER_DIGITS_MIN = 13


def _integer_digit_count(value: Decimal) -> int:
    """Count digits in the absolute integer part (fractional cents ignored)."""
    intact = abs(value).to_integral_value(rounding=ROUND_DOWN)
    text = format(intact, "f")
    if "." in text:
        text = text.split(".", 1)[0]
    return len(text.lstrip("+-"))


def amount_looks_like_pan_magnitude(value: Decimal) -> bool:
    """True when a money Decimal's integer magnitude looks like a stuffed PAN.

    Uses digit-count magnitude (≥13 integer digits), not a text digit-run scan
    of the serialized amount (which would false-positive 10000000.00).
    """
    if not isinstance(value, Decimal) or not value.is_finite():
        return False
    return _integer_digit_count(value) >= _PAN_AMOUNT_INTEGER_DIGITS_MIN


def _assert_amount_not_pan_magnitude(value: Decimal, label: str = "amount") -> None:
    if amount_looks_like_pan_magnitude(value):
        raise OnlyWhenPrivateAnswersError(
            f"{label} integer magnitude looks like a PAN "
            f"(≥{_PAN_AMOUNT_INTEGER_DIGITS_MIN} digits); "
            "OW-M1-10 has no general amount cap, but PAN-sized amounts are refused"
        )


def _parse_amount_for_pan_magnitude(value: Any, label: str) -> Optional[Decimal]:
    """Parse a serialized/typed amount for magnitude checks; None if not money."""
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        try:
            parsed = Decimal(value)
        except (InvalidOperation, ValueError):
            return None
        return parsed if parsed.is_finite() else None
    return None


def _require_money_decimal(obj: Any, label: str = "amount") -> Decimal:
    if isinstance(obj, bool) or not isinstance(obj, (Decimal, int, str)):
        # Reject float (binary rounding) and bool (subclass of int).
        if isinstance(obj, float):
            raise OnlyWhenPrivateAnswersError(f"{label} must not be a float")
        raise OnlyWhenPrivateAnswersError(
            f"{label} must be a Decimal, int, or decimal string"
        )
    parse_failed = False
    try:
        value = obj if isinstance(obj, Decimal) else Decimal(str(obj))
    except (InvalidOperation, ValueError):
        # Capture only; raise outside so Decimal details cannot leak via
        # __context__ (InvalidOperation messages can include the bad text).
        parse_failed = True
    if parse_failed:
        raise OnlyWhenPrivateAnswersError(f"{label} is not a decimal")
    if not value.is_finite():
        raise OnlyWhenPrivateAnswersError(f"{label} must be finite")
    quantized = _require_nonneg_money(value, label)
    # Magnitude rule (not text digit-run): refuse PAN-sized amounts at validate.
    _assert_amount_not_pan_magnitude(quantized, label=label)
    return quantized


def disclosure_alias_for_index(index: int) -> str:
    """Stable Merchant A / B / C … alias for minimized disclosure."""
    if index < 0 or index > 25:
        raise OnlyWhenPrivateAnswersError(
            "disclosure alias index must be in 0..25 for first-pack previews"
        )
    return f"Merchant {chr(ord('A') + index)}"


def _normalize_for_account_scan(text: str) -> str:
    """NFKC, then map every non-alphanumeric character to ``-``.

    After NFKC, Unicode punctuation/symbol/separator/format characters
    (P* / S* / Z* / Cf) and every other non-alnum — including ASCII ``.`` /
    ``/`` / ``_`` and NFKC products of U+2024 / U+FF0E — become separators so
    digit groups rejoin for the 8+ run check. A lookalike allowlist is not
    used; compatibility folding must not leave residual separators unmapped.
    """
    text = unicodedata.normalize("NFKC", text)
    out: list[str] = []
    for ch in text:
        if ch.isalnum():
            out.append(ch)
        else:
            out.append("-")
    return "".join(out)


def _strip_edge_unicode_punct(token: str) -> str:
    """Strip Unicode punctuation (category ``P*``) from token edges only.

    Keeps mid-token characters such as ``@`` / ``.`` so emails stay intact
    while guillemets / quotes / brackets unwrap (``«user@example.org.»``).
    """
    if not isinstance(token, str) or not token:
        return ""
    start = 0
    end = len(token)
    while start < end and unicodedata.category(token[start]).startswith("P"):
        start += 1
    while end > start and unicodedata.category(token[end - 1]).startswith("P"):
        end -= 1
    return token[start:end]


def _email_scan_text(text: str) -> str:
    """Normalize wrappers / trailing punct so emails still match.

    Strips every Unicode punctuation/quote/bracket character (category
    ``P*``) from token edges so ``«user@example.org.»`` /
    ``“user@example.org.”`` / ``(contact user@example.org.)`` surface, then
    removes trailing sentence punctuation that defeats the TLD boundary.
    """
    parts: list[str] = []
    for token in re.split(r"(\s+)", text):
        if not token:
            continue
        if token.isspace():
            parts.append(token)
            continue
        parts.append(_strip_edge_unicode_punct(token))
    unwrapped = "".join(parts)
    return _EMAIL_TRAILING_SENTENCE_PUNCT_RE.sub("", unwrapped)


def _strip_calendar_periods_for_iban_scan(no_seps: str) -> str:
    """Remove YYYYMM then YYYY so year-month prose is not a false IBAN."""
    stripped = _CALENDAR_YYYYMM_RE.sub("", no_seps)
    return _CALENDAR_YEAR_RE.sub("", stripped)


def _iban_body_digit_count(body: str) -> int:
    """Count ASCII digits in a candidate IBAN body."""
    if not isinstance(body, str) or not body:
        return 0
    return sum(1 for ch in body if ch.isdigit())


def _iban_body_looks_plausible(body: str) -> bool:
    """True when an IBAN-shaped body has enough digits to be a real account id."""
    return _iban_body_digit_count(body) >= _IBAN_MIN_BODY_DIGITS


def _standalone_iban_match(text: str) -> Optional[re.Match[str]]:
    """Return a digit-dense standalone IBAN match, or None."""
    if not isinstance(text, str) or not text:
        return None
    match = _IBAN_STANDALONE_RE.search(text)
    if match is None:
        return None
    if not _iban_body_looks_plausible(match.group(1)):
        return None
    return match


def _year_token_adjacent_to_digit_group(text: str, start: int, end: int) -> bool:
    """True when a YYYY span sits next to another digit group via separators."""
    i = start - 1
    while i >= 0 and text[i] == "-":
        i -= 1
    if i >= 0 and text[i].isdigit():
        return True
    j = end
    while j < len(text) and text[j] == "-":
        j += 1
    if j < len(text) and text[j].isdigit():
        return True
    return False


def _strip_exact_calendar_tokens(normalized: str) -> str:
    """Remove exact ``YYYY-MM-DD`` / ``YYYY-MM`` / ``YYYY`` tokens from prose.

    Used for the eight-digit gate so ordinary dated spending questions stay
    clean, while compact eight-digit identifiers (``20261103``, ``pa-20261103``)
    are not calendar-exempted via partial YYYYMM stripping. Standalone years
    adjacent to another digit group (``1234-2026`` / ``2026-5678``) are kept
    so account fragments cannot bypass the eight-digit envelope rule.
    """
    text = _EXACT_DATE_TOKEN_RE.sub("-", normalized)
    text = _EXACT_YEAR_MONTH_TOKEN_RE.sub("-", text)

    def _year_repl(match: re.Match[str]) -> str:
        if _year_token_adjacent_to_digit_group(text, match.start(), match.end()):
            return match.group(0)
        return "-"

    return _EXACT_YEAR_TOKEN_RE.sub(_year_repl, text)


def _looks_like_envelope_identifier(text: str) -> bool:
    """True for preview / finding id shapes (no calendar exemption on 8+ digits).

    Local preview ids without a ``pa-`` / ``finding-`` prefix still skip calendar
    exemption when they are identifier-shaped (no whitespace), so date leaks
    like ``november-2026-11-03`` refuse the same way as ``pa-2026-11-03``.
    Leading/trailing whitespace does not unlock calendar exemption.
    """
    if not isinstance(text, str) or not text:
        return False
    compact = text.strip()
    if not compact:
        return False
    folded = compact.casefold()
    if (
        folded.startswith("pa-")
        or folded.startswith("finding-")
        or compact in CLOUD_ALLOWED_PREVIEW_IDS
    ):
        return True
    # Identifier-shaped (no internal whitespace): never calendar-exempt.
    return not any(ch.isspace() for ch in compact)


def _iban_body_from_grouped_parts(raw: str) -> Optional[str]:
    """Compact the shortest grouped prefix that forms a valid IBAN body.

    Stops before trailing English words (``in-the-past-year``) can push the
    candidate past the IBAN maximum length, and accepts uneven group widths
    (``AB12CD34``) that fixed 1–4 char group regexes miss.
    """
    parts = [part for part in raw.split("-") if part]
    if not parts:
        return None
    acc = ""
    for part in parts:
        acc += part
        if len(acc) > 34:
            break
        if 15 <= len(acc) <= 34 and _IBAN_STANDALONE_RE.fullmatch(acc) is not None:
            return acc
    return None


def _compact_grouped_iban_hyphens(normalized: str) -> str:
    """Join hyphen-grouped IBAN bodies (``RO77-AAAA-AB12-…`` → contiguous).

    Collapses repeated hyphen separators first so multi-whitespace / CRLF folds
    (``AB12--CD34``) still form a single grouped IBAN match. Takes the shortest
    valid IBAN-length prefix so trailing prose is not swallowed.
    """
    collapsed = re.sub(r"-{2,}", "-", normalized)

    def _replacer(match: re.Match[str]) -> str:
        body = _iban_body_from_grouped_parts(match.group(1))
        return body if body is not None else match.group(0)

    return _IBAN_GROUPED_CANDIDATE_RE.sub(_replacer, collapsed)


def _opaque_hex_finding_id(text: str) -> bool:
    """True when text is ``finding-<opaque-hex>`` (digit-bearing, length ≥ 8)."""
    if not isinstance(text, str) or not text:
        return False
    folded = text.casefold()
    if not folded.startswith("finding-"):
        return False
    return _segment_looks_opaque_hex(folded[len("finding-") :])


def text_looks_like_account_identifier(
    text: str, *, calendar_exempt: bool = True
) -> bool:
    """Defence-in-depth account-id detector (typed fields are the primary gate).

    ``calendar_exempt=False`` (preview_id paths) never strips date / year tokens
    before the eight-digit gate, including whitespace variants such as
    ``november 2026-11-03`` / ``november-2026-11-03 ``.
    """
    if not isinstance(text, str) or not text:
        return False
    # Opaque / allowlisted cloud preview ids and opaque hex finding ids are
    # hex (or handoff) shapes that can look IBAN-like after fold. They still
    # face the eight-digit check — the opaque exception must not weaken that
    # documented gate (``pa-12345678`` / ``pa-20261103``).
    opaque_preview_id = (
        text.strip() in CLOUD_ALLOWED_PREVIEW_IDS
        or CLOUD_PREVIEW_ID_RE.fullmatch(text.strip()) is not None
    )
    opaque_finding_hex = _opaque_hex_finding_id(text.strip())
    if _EMAIL_RE.search(text) or _EMAIL_RE.search(_email_scan_text(text)):
        return True
    normalized = _normalize_for_account_scan(text)
    no_seps = normalized.replace("-", "")
    # Eight-digit envelope rule: identifiers (preview / finding ids and
    # standalone digit runs) never get calendar exemption. Ordinary prose
    # strips exact date / year-month / year tokens first so ``2024-01-15``
    # spending questions stay clean. Preview ids never calendar-exempt.
    skip_calendar = (not calendar_exempt) or _looks_like_envelope_identifier(
        text
    ) or (no_seps and re.fullmatch(r"\d{8,}", no_seps) is not None)
    if skip_calendar:
        if re.search(r"\d{8,}", no_seps):
            return True
    else:
        date_stripped = _strip_exact_calendar_tokens(normalized).replace("-", "")
        if date_stripped and re.search(r"\d{8,}", date_stripped):
            return True
    # Opaque hex / handoff ids: eight-digit check above still applies; skip
    # only IBAN body matching (hex letter+digit pairs look IBAN-shaped).
    if opaque_preview_id or opaque_finding_hex:
        return False
    # Labeled IBAN after separator fold (``Show IBAN RO77…``).
    labeled = _IBAN_LABELED_RE.search(no_seps)
    if labeled is not None and _iban_body_looks_plausible(labeled.group(1)):
        return True
    # Standalone IBAN with separator boundaries preserved so prose like
    # ``Show RO77AAAA…`` still matches (``Show-`` bounds the body) while
    # year queries do not glue into a false IBAN on this form. Digit-density
    # keeps ``My 10 subscriptions in Q1 2026`` from matching after strip.
    if _standalone_iban_match(normalized) is not None:
        return True
    # Spaced / grouped IBANs (``RO77 AAAA AB12 …``): compact hyphen groups on
    # the normalized form, then reuse the bounded standalone matcher. Avoid a
    # boundary-free body scan on fully compacted text — that false-positives
    # ordinary spending questions (``top 10 subscriptions``, ``my 12 …``).
    iban_grouped = _compact_grouped_iban_hyphens(normalized)
    if iban_grouped != normalized and _standalone_iban_match(iban_grouped) is not None:
        return True
    # Calendar-stripped compacted form: only when stripping removed a year /
    # year-month (so ``2026RO77…`` still matches) — never on unchanged prose
    # that false-positives ``My12recurringcharges`` as an IBAN body. Digit
    # density keeps ``My10…Q1`` / ``…over12months`` from matching.
    calendar_stripped = _strip_calendar_periods_for_iban_scan(no_seps)
    if (
        calendar_stripped
        and calendar_stripped != no_seps
        and _standalone_iban_match(calendar_stripped) is not None
    ):
        return True
    return False


def _hex_embeds_merchant_risk_root(hex_body: str) -> bool:
    """True when an opaque hex body embeds a high-risk merchant root.

    Catches ``deadcafe01`` / ``decafcafe01`` on every path (including
    reconstruction without source rows) while classic opaque hexspeak
    (``deadbeef01`` / ``abcdef12``) stays accepted.
    """
    if not isinstance(hex_body, str) or not hex_body:
        return False
    folded = hex_body.casefold()
    for match in _ALPHA_RUN_RE.finditer(folded):
        run = match.group(0)
        if len(run) < 4:
            continue
        for root in _HEX_MERCHANT_RISK_ROOTS:
            if root in run:
                return True
    return False


def _hex_body_looks_merchant_derived(hex_body: str) -> bool:
    """True when a hex body looks merchant-derived without row context.

    Shared by ``pa-<hex>`` cloud ids and ``finding-<hex>`` refs. Refuses:
    - high-risk merchant roots inside letter runs (``deadcafe01``)
    - unsafe alphabetic runs ≥ 4 (``decaf`` in ``decaf2026``)
    - short low-entropy bodies with 2–3 letter runs (``ab12cd34``)
    - short merchant-code paddings of length 9–11 with only short runs
      (``ab12cd34f``)

    Accepts longer / classic opaque hex (``1be2fc390d27`` /
    ``09a6dcefb3972b14`` / ``deadbeef01`` / ``ab12cd34ef56ab78…``) unless
    they actually embed merchant tokens.
    """
    if not isinstance(hex_body, str) or not hex_body:
        return False
    folded = hex_body.casefold()
    if _hex_embeds_merchant_risk_root(folded):
        return True
    max_run = 0
    for match in _ALPHA_RUN_RE.finditer(folded):
        run = match.group(0)
        max_run = max(max_run, len(run))
        if len(run) >= 4 and run in _UNSAFE_OPAQUE_HEX_RUNS:
            return True
    # Short merchant-code shaped bodies with 2–3 letter runs (``pa-ab12cd34``)
    # fail closed on every path, including CloudDisclosure / reconstruction.
    if len(folded) <= 8 and 1 < max_run < 4:
        return True
    # Merchant-code paddings just above short opaque (``pa-ab12cd34f``).
    # Length ≥ 12 opaque fragments (``1be2fc390d27``) stay accepted.
    if max_run < 4 and 8 < len(folded) < 12:
        return True
    return False


def _cloud_preview_hex_looks_merchant_derived(hex_body: str) -> bool:
    """True when a ``pa-<hex>`` body looks merchant-derived without row context."""
    return _hex_body_looks_merchant_derived(hex_body)


def _require_cloud_preview_id(preview_id: str, *, label: str = "preview_id") -> str:
    """Cloud preview_id must be opaque (allowlisted or ``pa-<hex>``)."""
    value = _require_str(preview_id, label)
    if value in CLOUD_ALLOWED_PREVIEW_IDS:
        return value
    if CLOUD_PREVIEW_ID_RE.fullmatch(value) is None:
        raise OnlyWhenPrivateAnswersError(
            f"{label} must be an opaque cloud preview id; value refused"
        )
    # Digit-bearing hex can still be merchant-derived (``pa-deadcafe01``).
    body = value[3:] if value.casefold().startswith("pa-") else value
    if _cloud_preview_hex_looks_merchant_derived(body):
        raise OnlyWhenPrivateAnswersError(
            f"{label} must not embed merchant tokens; value refused"
        )
    return value


def _merchant_alias_tokens(alias: str) -> frozenset[str]:
    """NFKC/casefold alphanumeric tokens (≥2 chars) from a merchant alias."""
    if not isinstance(alias, str) or not alias:
        return frozenset()
    text = unicodedata.normalize("NFKC", alias).casefold()
    return frozenset(_MERCHANT_TOKEN_RE.findall(text))


def _id_segments_for_merchant_compare(value: str) -> frozenset[str]:
    """Atomic id segments for merchant-token comparison.

    Strips structural ``finding-`` / ``pa-`` prefixes and omits fixed components
    (prefix tokens, period words, month numbers, calendar years) so merchants
    like ``Finding Co`` / ``Studio 11`` do not collide with default finding ids.
    Only delimited atomic parts are compared — not the joined compound suffix —
    so fixed words inside ``november-total-2026-11`` cannot false-positive via
    substring embeds. The built-in uncertain-match finding id is exempt as an
    exact string only (``max`` / ``match`` are not global exemptions).
    """
    if not isinstance(value, str) or not value:
        return frozenset()
    if value.casefold() == _BUILTIN_UNCERTAIN_MATCH_FINDING_ID:
        return frozenset()
    text = value.casefold()
    for prefix in ("finding-", "pa-"):
        if text.startswith(prefix):
            text = text[len(prefix) :]
            break
    parts = [part for part in re.split(r"[._-]+", text) if part]
    segments = {
        part
        for part in parts
        if part not in _FIXED_ID_COMPONENT_SEGMENTS
        and _FIXED_YEAR_SEGMENT_RE.fullmatch(part) is None
    }
    return frozenset(segments)


def _segment_looks_opaque_hex(segment: str) -> bool:
    """True when a segment is an opaque hex body (digit-bearing, length ≥ 8)."""
    if not isinstance(segment, str) or not segment:
        return False
    return _OPAQUE_HEX_SEGMENT_RE.fullmatch(segment) is not None


def _short_alpha_glued_to_digits(segment: str, token: str) -> bool:
    """True when short alphabetic ``token`` is digit-glued inside ``segment``.

    Catches ``bp0`` / ``bp0a`` / ``bp0x`` (prefix + digit-leading remainder) and
    ``0bp`` (suffix + digit-ending prefix). Opaque hex segments are exempt so
    ``ab`` inside ``ab12cd34…`` stays safe.
    """
    if (
        not token.isalpha()
        or len(token) < 2
        or len(token) > 3
        or len(segment) <= len(token)
        or _segment_looks_opaque_hex(segment)
    ):
        return False
    if segment.startswith(token):
        remainder = segment[len(token) :]
        if remainder and remainder[0].isdigit():
            return True
    if segment.endswith(token):
        prefix = segment[: -len(token)]
        if prefix and prefix[-1].isdigit():
            return True
    return False


def _segment_has_short_digit_glued_alpha_run(segment: str) -> bool:
    """True when a 2–3 letter run is glued to digits (``bp0a`` / ``0bp`` / ``bp0x``).

    Used by the wire merchant-shape gate without charge-row merchant tokens.
    Opaque hex segments are exempt.
    """
    if not isinstance(segment, str) or not segment:
        return False
    if _segment_looks_opaque_hex(segment):
        return False
    for match in _ALPHA_RUN_RE.finditer(segment):
        run = match.group(0)
        if len(run) < 2 or len(run) > 3:
            continue
        start, end = match.span()
        left_digit = start > 0 and segment[start - 1].isdigit()
        right_digit = end < len(segment) and segment[end].isdigit()
        if left_digit or right_digit:
            return True
    return False


def _id_embeds_merchant_token(
    value: str, merchant_tokens: frozenset[str]
) -> bool:
    """True when an id equals, segments to, or embeds a raw merchant token.

    Exact segment equality catches ``finding-alba`` / ``pa-decafcafe`` /
    ``finding-bp`` / ``finding-bp-0``. Alphabetic tokens of length >= 4 also
    match as prefix, suffix, or substring inside a segment (``alba`` in
    ``alba2026``, ``cafe`` in ``deadcafe``). Short (2–3) alphabetic tokens
    match when digit-glued as a prefix or suffix (``bp`` in ``bp0`` /
    ``bp0a`` / ``0bp``), but not inside opaque hex (``ab`` in ``ab12cd34…``).
    Pure-digit tokens stay on exact segment equality so static year segments
    (``2026``) do not false-positive on ``20``.
    """
    if not merchant_tokens or not isinstance(value, str) or not value:
        return False
    segments = _id_segments_for_merchant_compare(value)
    if merchant_tokens.intersection(segments):
        return True
    for segment in segments:
        for token in merchant_tokens:
            if len(segment) <= len(token):
                continue
            if token.isdigit():
                # Pure-digit tokens: exact segment only (above).
                continue
            if len(token) < 4:
                # Short alphabetic: digit-glued prefix/suffix (not opaque hex).
                if _short_alpha_glued_to_digits(segment, token):
                    return True
                continue
            if token.isalpha():
                # Prefix, suffix, or mid-segment alphabetic embed.
                if token in segment:
                    return True
            elif segment.startswith(token):
                # Longer alphanumeric tokens keep prefix-of-segment.
                return True
    return False


def _finding_id_embeds_merchant_token(
    finding_id: str, merchant_tokens: frozenset[str]
) -> bool:
    """True when finding_id embeds a raw merchant token (see privacy wire rule)."""
    return _id_embeds_merchant_token(finding_id, merchant_tokens)


def _finding_id_part_is_structural(part: str) -> bool:
    """True for fixed finding-id components / calendar year segments.

    Also accepts structural vocabulary glued to a calendar year
    (``november2026`` / ``total2026``) so descriptive ids stay reconstructible.
    """
    if not isinstance(part, str) or not part:
        return False
    folded = part.casefold()
    if (
        folded in _FIXED_ID_COMPONENT_SEGMENTS
        or _FIXED_YEAR_SEGMENT_RE.fullmatch(folded) is not None
    ):
        return True
    glued = _FINDING_ID_STRUCTURAL_YEAR_GLUE_RE.fullmatch(folded)
    if glued is not None and glued.group(1) in _FIXED_ID_COMPONENT_SEGMENTS:
        return True
    return False


def _finding_id_part_is_descriptive(part: str) -> bool:
    """True when a segment is known non-merchant descriptive vocabulary."""
    if not isinstance(part, str) or not part:
        return False
    return part.casefold() in _DESCRIPTIVE_FINDING_ID_SEGMENTS


def _finding_id_alpha_digit_glue_is_merchant(part: str) -> bool:
    """True for merchant-like ``alba2026``; structural ``november2026`` is OK."""
    if _FINDING_ID_ALPHA_DIGIT_GLUE_RE.fullmatch(part) is None:
        return False
    if _finding_id_part_is_structural(part):
        return False
    return True


def _finding_id_suffix_looks_merchant_shaped(finding_id: str) -> bool:
    """True when suffix after ``finding-`` looks like a merchant-derived slug.

    Refuses without charge-row context:
    - single alphabetic (+ trailing digits): ``alba`` / ``bp`` / ``bp0``
    - short alpha glued to digits/letters: ``bp0a`` / ``bp0x`` / ``0bp``
    - long alpha glued to digits: ``alba2026``
    - hyphenated short-alpha + digit segments: ``bp-0`` / ``0-bp``
    - multi-segment stubs: ``bp2026-11`` / ``bp-november`` / ``alba-2026-11``
    - multi-segment unknown alphabetic vocabulary: ``cafe-alba`` / ``decaf…``
    - opaque hex embedding merchant roots / non-hexspeak runs: ``decaf2026``

    Descriptive multi-word ids (``november-total-2026-11`` /
    ``nov-total-2026-11`` / ``astra-note-ok`` / ``codex-qa-base``) and classic
    opaque hex (``abcdef12``, ``deadbeef01``) stay accepted. The built-in
    ``finding-uncertain-merchant-match`` id is exempt as an exact string only.
    """
    if not isinstance(finding_id, str) or not finding_id:
        return False
    fid = finding_id.casefold()
    if fid == _BUILTIN_UNCERTAIN_MATCH_FINDING_ID:
        return False
    if not fid.startswith("finding-"):
        return False
    suffix = fid[len("finding-") :]
    if not suffix:
        return False
    parts = [part for part in re.split(r"[._-]+", suffix) if part]
    # Opaque hex: allow classic hexspeak; refuse merchant-derived hex bodies so
    # ``finding-deadcafe01`` / ``finding-decaf2026`` cannot survive reconstruction.
    if len(parts) == 1 and _segment_looks_opaque_hex(parts[0]):
        return _hex_body_looks_merchant_derived(parts[0])
    if _FINDING_ID_MERCHANT_SHAPED_SUFFIX_RE.fullmatch(suffix) is not None:
        return True
    if len(parts) == 1:
        if _segment_has_short_digit_glued_alpha_run(parts[0]):
            return True
        return _finding_id_alpha_digit_glue_is_merchant(parts[0])
    # Multi-segment reconstruction: only known descriptive vocabulary, opaque
    # hex, numeric/date tokens, and structural year-glues are accepted.
    # Unknown alphabetic segments (``alba``, ``cafe``, ``max``, ``match``) fail
    # closed even when other segments look descriptive.
    for part in parts:
        if _finding_id_part_is_structural(part):
            continue
        if _segment_looks_opaque_hex(part):
            if _hex_body_looks_merchant_derived(part):
                return True
            continue
        if part.isdigit():
            continue
        if _finding_id_part_is_descriptive(part):
            continue
        if _segment_has_short_digit_glued_alpha_run(part):
            return True
        if _finding_id_alpha_digit_glue_is_merchant(part):
            return True
        # Any remaining alphabetic / mixed segment is merchant-shaped.
        return True
    return False


def _assert_finding_id_not_merchant_derived(
    finding_id: str,
    merchant_tokens: frozenset[str],
    *,
    label: str = "finding_id",
) -> None:
    # Exact built-in uncertain-match id only — never a global ``max``/``match``
    # segment exemption that would let merchant Max/Match through.
    if finding_id.casefold() == _BUILTIN_UNCERTAIN_MATCH_FINDING_ID:
        return
    if _finding_id_embeds_merchant_token(finding_id, merchant_tokens):
        raise OnlyWhenPrivateAnswersError(
            f"{label} must not embed merchant tokens; value refused"
        )


def _assert_preview_id_not_merchant_derived(
    preview_id: str,
    merchant_tokens: frozenset[str],
    *,
    label: str = "preview_id",
) -> None:
    # Static allowlisted cloud ids are fixed handoff canons (not merchant-
    # derived). Skip the token gate so digit tokens like ``20`` from
    # ``Gift shop 20`` cannot false-positive against year segments in
    # ``pa-november-recurring-2026``.
    if preview_id in CLOUD_ALLOWED_PREVIEW_IDS:
        return
    if _id_embeds_merchant_token(preview_id, merchant_tokens):
        raise OnlyWhenPrivateAnswersError(
            f"{label} must not embed merchant tokens; value refused"
        )


def _require_private_answers_finding_id(
    obj: Any, label: str = "finding_id"
) -> str:
    """Digest-only finding id (``finding-`` + 64 hex); never echo rejected values."""
    failed = False
    value: Optional[str] = None
    try:
        value = _require_finding_id_format(obj, label)
    except OnlyWhenFindingError:
        failed = True
    if failed or value is None:
        raise OnlyWhenPrivateAnswersError(
            f"{label} must be a finding digest id; value refused"
        )
    return value


def _merchant_aliases_on_finding(finding: Finding) -> frozenset[str]:
    return frozenset(
        cite.merchant_alias
        for cite in finding.evidence
        if isinstance(cite.merchant_alias, str) and cite.merchant_alias
    )


def _assert_finding_prose_surfaces_merchant_free(
    finding: Finding,
    lines: Sequence[tuple[str, str]],
) -> None:
    """Finding display lines must not echo evidence merchant aliases."""
    merchants = _merchant_aliases_on_finding(finding)
    for _key, text in lines:
        if not isinstance(text, str):
            continue
        folded = text.casefold()
        for merchant in merchants:
            if merchant.casefold() in folded:
                raise OnlyWhenPrivateAnswersError(
                    "finding prose must not include merchant names; value refused"
                )


def finding_prose_display_lines(
    finding: Finding,
) -> tuple[tuple[str, str], ...]:
    """Return prose ``(field_key, text)`` lines in canonical render order.

    Re-validates through ``serialize_finding`` and refuses merchant names on
    template prose surfaces (merchants stay on evidence rows only).
    """
    if not isinstance(finding, Finding):
        raise OnlyWhenPrivateAnswersError(
            "finding_prose_display_lines requires a Finding"
        )
    prose_failed = False
    payload: Optional[dict[str, Any]] = None
    try:
        payload = serialize_finding(finding)
    except OnlyWhenFindingError:
        prose_failed = True
    if prose_failed or payload is None:
        raise OnlyWhenPrivateAnswersError(
            "finding prose failed OnlyWhen findings validation; value refused"
        )
    lines: list[tuple[str, str]] = [
        ("finding_id", str(payload["finding_id"])),
        ("title", str(payload["title"])),
        ("summary", str(payload["summary"])),
    ]
    for lab in payload.get("labels") or ():
        lines.append(("labels", str(lab)))
    calc = payload.get("calculation")
    if not isinstance(calc, Mapping):
        raise OnlyWhenPrivateAnswersError(
            "finding calculation missing for display; value refused"
        )
    lines.append(("expression", str(calc["expression"])))
    for step in calc.get("steps") or ():
        if isinstance(step, Mapping):
            lines.append(("step_labels", str(step["label"])))
    _assert_finding_prose_surfaces_merchant_free(finding, lines)
    return tuple(lines)


def _citation_date_in_year_month(
    date_text: str, *, year: int, month: int
) -> bool:
    if not isinstance(date_text, str) or len(date_text) != 10:
        return False
    if _EXACT_DATE_TOKEN_RE.fullmatch(date_text) is None:
        return False
    try:
        parsed = datetime.date.fromisoformat(date_text)
    except ValueError:
        return False
    return parsed.year == year and parsed.month == month


def _assert_attached_finding_period_and_kind(
    finding: Finding,
    period_label: str,
    *,
    label: str,
) -> None:
    """Kind must be allowed; YYYY-MM previews require in-month evidence dates."""
    if finding.kind not in _PRIVATE_ANSWERS_ALLOWED_FINDING_KINDS:
        raise OnlyWhenPrivateAnswersError(
            f"{label}: attached finding kind is outside Private Answers "
            f"allowlist {sorted(_PRIVATE_ANSWERS_ALLOWED_FINDING_KINDS)}; "
            "value refused"
        )
    if finding.kind not in KNOWN_FINDING_KINDS:
        raise OnlyWhenPrivateAnswersError(
            f"{label}: attached finding has unknown kind; value refused"
        )
    if CLOUD_PERIOD_LABEL_RE.fullmatch(period_label) is None:
        return
    period_year = int(period_label[0:4])
    period_month = int(period_label[5:7])
    for cite in finding.evidence:
        if not _citation_date_in_year_month(
            cite.date, year=period_year, month=period_month
        ):
            raise OnlyWhenPrivateAnswersError(
                f"{label}: attached finding evidence dates must fall within "
                "preview period_label; value refused"
            )


def _assert_attached_finding_evidence_bound(
    finding: Finding,
    source_rows: Sequence[ChargeRow],
    *,
    label: str,
) -> None:
    """Refuse an attached Finding whose citations are not bound to ``source_rows``.

    Calls the same ``assert_evidence_bound`` gate used by findings construction
    so a November Finding built from an older statement cannot ride along on a
    corrected preview (stale dates/merchants in display prose).
    """
    if not finding.evidence:
        raise OnlyWhenPrivateAnswersError(
            f"{label}: attached finding must cite evidence; value refused"
        )
    sources = {
        cite.source_relpath
        for cite in finding.evidence
        if isinstance(cite.source_relpath, str) and cite.source_relpath
    }
    if len(sources) != 1:
        raise OnlyWhenPrivateAnswersError(
            f"{label}: attached finding evidence source_relpath refused"
        )
    source_relpath = next(iter(sources))
    bind_failed = False
    try:
        index = evidence_index_from_charge_rows(
            source_rows, source_relpath=source_relpath
        )
        assert_evidence_bound(finding, index)
    except OnlyWhenFindingError:
        # Capture only; findings messages can interpolate merchants/dates.
        bind_failed = True
    if bind_failed:
        raise OnlyWhenPrivateAnswersError(
            f"{label}: attached finding is not bound to preview evidence; "
            "value refused"
        )


def _assert_finding_not_cloud_bound(
    *,
    finding: Optional[Finding],
    destination: Optional[ModelDestination],
    label: str,
    finding_id: Optional[str] = None,
) -> None:
    """Refuse Finding body or wire finding_id with a cloud destination.

    Finding evidence carries raw merchants and source paths; cloud disclosure
    / cloud destinations are limited to the exact Private Answers allowlist
    (aliases, period_kind, amount, currency) and must never carry Finding
    or a local finding_id reference.
    """
    if finding is None and finding_id is None:
        return
    if destination is not None and destination.kind == "cloud":
        raise OnlyWhenPrivateAnswersError(
            f"{label}: Finding / finding_id is not allowed with a cloud "
            "model_destination (Finding evidence carries raw merchants/paths; "
            "cloud disclosure allowlist is aliases/amounts only)"
        )


def _emitted_item_field_set(
    items: Sequence[MinimizedDisclosureItem],
) -> frozenset[str]:
    """Fields actually emitted by minimized items (typed shape keys)."""
    emitted: set[str] = set()
    for item in items:
        if not isinstance(item, MinimizedDisclosureItem):
            raise OnlyWhenPrivateAnswersError(
                "items must be MinimizedDisclosureItem values"
            )
        emitted |= set(item.to_dict())
    # Typed item shape always emits the full allowlist; empty items still
    # declare that surface so disclosed_fields cannot under-claim.
    return frozenset(emitted) if emitted else frozenset(DISCLOSABLE_ITEM_FIELDS)


def _require_disclosed_fields_match_emitted(
    disclosed_fields: Any,
    *,
    items: Sequence[MinimizedDisclosureItem],
    label: str,
) -> tuple[str, ...]:
    """Require disclosed_fields exactly equal the fields items emit."""
    if not isinstance(disclosed_fields, tuple) or not disclosed_fields:
        raise OnlyWhenPrivateAnswersError(f"{label} must be a non-empty tuple")
    if len(disclosed_fields) > _MAX_LIST_LEN:
        raise OnlyWhenPrivateAnswersError(
            f"{label} exceeds max length {_MAX_LIST_LEN}"
        )
    names: list[str] = []
    for i, field in enumerate(disclosed_fields):
        name = _require_str(field, f"{label}[{i}]")
        if name not in DISCLOSABLE_ITEM_FIELDS:
            raise OnlyWhenPrivateAnswersError(
                f"{label} entry is outside the Private Answers allowlist "
                f"{sorted(DISCLOSABLE_ITEM_FIELDS)}; value refused"
            )
        names.append(name)
    declared = frozenset(names)
    if len(declared) != len(names):
        raise OnlyWhenPrivateAnswersError(
            f"{label} must not contain duplicates; value refused"
        )
    emitted = _emitted_item_field_set(items)
    if declared != emitted:
        raise OnlyWhenPrivateAnswersError(
            f"{label} must exactly equal the fields emitted by items "
            f"{sorted(emitted)}; value refused"
        )
    return tuple(names)


def _require_kept_local_inventory(
    kept_local: Any, *, label: str
) -> tuple[str, ...]:
    """Require kept_local to declare exactly the closed local inventory."""
    if not isinstance(kept_local, tuple) or not kept_local:
        raise OnlyWhenPrivateAnswersError(f"{label} must be a non-empty tuple")
    if len(kept_local) > _MAX_LIST_LEN:
        raise OnlyWhenPrivateAnswersError(
            f"{label} exceeds max length {_MAX_LIST_LEN}"
        )
    names: list[str] = []
    for i, raw in enumerate(kept_local):
        name = _require_str(raw, f"{label}[{i}]")
        if name not in KEPT_LOCAL_INVENTORY:
            raise OnlyWhenPrivateAnswersError(
                f"{label} entry is outside the closed inventory "
                f"{sorted(KEPT_LOCAL_INVENTORY)}; value refused"
            )
        names.append(name)
    declared = frozenset(names)
    if len(declared) != len(names):
        raise OnlyWhenPrivateAnswersError(
            f"{label} must not contain duplicates; value refused"
        )
    if declared != KEPT_LOCAL_INVENTORY:
        raise OnlyWhenPrivateAnswersError(
            f"{label} must exactly equal the closed inventory "
            f"{sorted(KEPT_LOCAL_INVENTORY)}; value refused"
        )
    return tuple(names)


def _finding_local_ref_payload(
    finding: Optional[Finding],
    finding_id: Optional[str] = None,
) -> Optional[dict[str, str]]:
    """Wire form for a Finding ref: local finding_id only (no Finding body)."""
    if finding is not None:
        if not isinstance(finding, Finding):
            raise OnlyWhenPrivateAnswersError("finding must be a Finding or None")
        fid = _require_private_answers_finding_id(
            finding.finding_id, "finding.finding_id"
        )
    elif finding_id is not None:
        fid = _require_private_answers_finding_id(finding_id, "finding.finding_id")
    else:
        return None
    payload = {"finding_id": fid}
    _reject_unknown(payload, set(_FINDING_LOCAL_REF_ALLOWED_KEYS), "finding")
    assert_no_account_identifiers(payload, label="finding")
    return payload


def _parse_finding_local_ref(raw: Any) -> Optional[str]:
    """Accept null or a local finding_id ref; refuse full Finding payloads.

    Preview documents never embed evidence / merchants / dates. The in-memory
    Finding is attached only in-process; display is derived locally from that
    object. A wire reference alone does not restore Finding for display, but
    the ``finding_id`` string is persisted on the preview for round-trip.
    Wire ids must pass the same path-safe finding_id gate as OW-M1-05.
    """
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise OnlyWhenPrivateAnswersError("finding must be an object or null")
    # Full Finding payloads (evidence, calculation, merchants, dates, …) are
    # refused so preview JSON cannot contradict aliases/amounts-only T7.
    if "evidence" in raw or "schema_kind" in raw or "calculation" in raw:
        raise OnlyWhenPrivateAnswersError(
            "finding on a Private Answers preview must be a local finding_id "
            "reference only (not a serialized Finding with evidence); attach "
            "the Finding in-process and derive display locally"
        )
    _reject_unknown(raw, set(_FINDING_LOCAL_REF_ALLOWED_KEYS), "finding")
    finding_id = _require_private_answers_finding_id(
        raw.get("finding_id"), "finding.finding_id"
    )
    assert_no_account_identifiers(finding_id, label="finding.finding_id")
    return finding_id


def assert_no_account_identifiers(
    payload: Union[Mapping[str, Any], Sequence[Any], str],
    *,
    label: str = "payload",
) -> None:
    """Fail closed if account-like keys or values appear in a minimized tree.

    ``amount`` fields use PAN-magnitude rules (≥13 integer digits), not the
    free-text 8+ digit-run scanner, so legitimate large money values such as
    ``10000000.00`` are not refused.
    """
    if isinstance(payload, str):
        # Bare amount strings (construction / labeled checks) use magnitude.
        if label == "amount" or label.endswith(".amount"):
            parsed = _parse_amount_for_pan_magnitude(payload, label)
            if parsed is not None:
                _assert_amount_not_pan_magnitude(parsed, label=label)
                return
        if label == "finding_id" or label.endswith(".finding_id"):
            digest_ok = False
            try:
                _require_finding_id_format(payload, "finding_id")
                digest_ok = True
            except OnlyWhenFindingError:
                digest_ok = False
            if digest_ok:
                return
        # Preview ids never get calendar exemption (incl. whitespace variants).
        calendar_exempt = not (
            label == "preview_id" or label.endswith(".preview_id")
        )
        if text_looks_like_account_identifier(
            payload, calendar_exempt=calendar_exempt
        ):
            raise OnlyWhenPrivateAnswersError(
                f"{label} must not contain account identifiers"
            )
        return
    if isinstance(payload, Mapping):
        for key, value in payload.items():
            key_s = str(key)
            stripped = _key_noise_stripped(key_s)
            if (
                key_s in _ACCOUNT_IDENTIFIER_KEYS
                or stripped in _ACCOUNT_IDENTIFIER_KEYS
            ):
                raise OnlyWhenPrivateAnswersError(
                    f"{label} must not include an account identifier field; "
                    "value refused"
                )
            child_label = f"{label}.{key_s}"
            if key_s == "amount" or stripped == "amount":
                parsed = _parse_amount_for_pan_magnitude(value, child_label)
                if parsed is None:
                    raise OnlyWhenPrivateAnswersError(
                        f"{child_label} must be a finite Decimal or decimal string"
                    )
                _assert_amount_not_pan_magnitude(parsed, label=child_label)
                continue
            assert_no_account_identifiers(value, label=child_label)
        return
    if isinstance(payload, (list, tuple)):
        for i, item in enumerate(payload):
            assert_no_account_identifiers(item, label=f"{label}[{i}]")
        return
    if isinstance(payload, Decimal):
        if label == "amount" or label.endswith(".amount"):
            _assert_amount_not_pan_magnitude(payload, label=label)
        return
    if payload is None or isinstance(payload, (int, float, bool)):
        return
    raise OnlyWhenPrivateAnswersError(
        f"{label} has unsupported type {type(payload).__name__}"
    )


@dataclass(frozen=True)
class MinimizedDisclosureItem:
    """One typed disclosure row (alias + amount; no raw merchant)."""

    disclosure_alias: str
    period_kind: str
    amount: Decimal
    currency: str

    def __post_init__(self) -> None:
        alias = _require_disclosure_alias(self.disclosure_alias, "disclosure_alias")
        period = _require_period_kind(self.period_kind, "period_kind")
        currency = _require_iso_currency(self.currency, "currency")
        if not isinstance(self.amount, Decimal):
            raise OnlyWhenPrivateAnswersError("amount must be a Decimal")
        # Findings non-negative / cent / finite gate (sanitized refusal).
        amount = _require_nonneg_money(self.amount, "amount")
        # Magnitude rule at construction (not only serialize); see
        # amount_looks_like_pan_magnitude.
        _assert_amount_not_pan_magnitude(amount, label="amount")
        object.__setattr__(self, "disclosure_alias", alias)
        object.__setattr__(self, "period_kind", period)
        object.__setattr__(self, "currency", currency)
        object.__setattr__(self, "amount", amount)
        # Defence in depth on typed strings (should already be closed-form).
        assert_no_account_identifiers(alias, label="disclosure_alias")
        assert_no_account_identifiers(period, label="period_kind")

    def to_dict(self) -> dict[str, str]:
        raw = {
            "disclosure_alias": self.disclosure_alias,
            "period_kind": self.period_kind,
            "amount": _decimal_str(self.amount),
            "currency": self.currency,
        }
        _reject_unknown(raw, set(DISCLOSABLE_ITEM_FIELDS), "minimized_item")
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
    model_destination: Optional[ModelDestination]
    finding: Optional[Finding] = None
    # Wire-persisted local ref (no Finding body). Kept when ``finding`` is None
    # after ``preview_from_dict`` so round-trip does not drop the id.
    finding_id: Optional[str] = None

    def __post_init__(self) -> None:
        _validate_preview(self)


    def finding_prose_display_lines(self) -> tuple[tuple[str, str], ...]:
        """T13 display lines derived from the attached Finding (never stored)."""
        if self.finding is None:
            return ()
        return render_finding_for_private_answers(self.finding)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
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
            "finding": _finding_local_ref_payload(
                self.finding, finding_id=self.finding_id
            ),
        }
        _reject_unknown(payload, set(_PREVIEW_ALLOWED_KEYS), "private_answer_preview")
        assert_preview_not_transmitted(self)
        _assert_finding_not_cloud_bound(
            finding=self.finding,
            finding_id=self.finding_id,
            destination=self.model_destination,
            label="private_answer_preview",
        )
        # Full envelope walk (T7): finding is a local finding_id ref only —
        # never evidence / merchants / dates — so it is included in the walk.
        assert_no_account_identifiers(payload, label="private_answer_preview")
        return payload


def _validate_preview(preview: PrivateAnswerPreview) -> None:
    """Shared validation for construction, build_local_preview, and reload."""
    if isinstance(preview.schema_version, bool) or not isinstance(
        preview.schema_version, int
    ):
        raise OnlyWhenPrivateAnswersError(
            "schema_version must be a JSON integer; value refused"
        )
    if preview.schema_version not in SUPPORTED_PRIVATE_ANSWER_SCHEMA_VERSIONS:
        raise OnlyWhenPrivateAnswersError(
            "unsupported private-answer schema_version; value refused"
        )
    preview_id = _require_str(preview.preview_id, "preview_id")
    query = _require_str(preview.query, "query")
    period = _require_str(preview.period_label, "period_label")
    state = _require_str(preview.transmission_state, "transmission_state")
    if state not in KNOWN_TRANSMISSION_STATES:
        raise OnlyWhenPrivateAnswersError(
            f"unknown transmission_state; known: "
            f"{sorted(KNOWN_TRANSMISSION_STATES)}; value refused"
        )
    transmitted = _require_bool(preview.transmitted, "transmitted")
    if state == TRANSMISSION_STATE_PREVIEW and transmitted:
        raise OnlyWhenPrivateAnswersError(
            "preview transmission_state must not set transmitted=true "
            "(preview ≠ transmitted)"
        )
    if not isinstance(preview.items, tuple):
        raise OnlyWhenPrivateAnswersError("items must be a tuple")
    if len(preview.items) > _MAX_ITEMS:
        raise OnlyWhenPrivateAnswersError(
            f"items exceeds max length {_MAX_ITEMS}"
        )
    for item in preview.items:
        if not isinstance(item, MinimizedDisclosureItem):
            raise OnlyWhenPrivateAnswersError(
                "items must be MinimizedDisclosureItem values"
            )
    disclosed = _require_disclosed_fields_match_emitted(
        preview.disclosed_fields, items=preview.items, label="disclosed_fields"
    )
    kept = _require_kept_local_inventory(preview.kept_local, label="kept_local")
    if preview.model_destination is not None and not isinstance(
        preview.model_destination, ModelDestination
    ):
        raise OnlyWhenPrivateAnswersError(
            "model_destination must be ModelDestination or None"
        )
    resolved_finding_id: Optional[str] = preview.finding_id
    if preview.finding is not None:
        if not isinstance(preview.finding, Finding):
            raise OnlyWhenPrivateAnswersError(
                "finding must be a Finding or None"
            )
        finding_failed = False
        try:
            serialize_finding(preview.finding)
        except OnlyWhenFindingError:
            finding_failed = True
        if finding_failed:
            raise OnlyWhenPrivateAnswersError(
                "attached finding failed findings validation; value refused"
            )
        attached_id = _require_private_answers_finding_id(
            preview.finding.finding_id, "finding.finding_id"
        )
        if (
            resolved_finding_id is not None
            and resolved_finding_id != attached_id
        ):
            raise OnlyWhenPrivateAnswersError(
                "finding_id must match attached Finding.finding_id; "
                "value refused"
            )
        resolved_finding_id = attached_id
        _assert_attached_finding_period_and_kind(
            preview.finding,
            period,
            label="private_answer_preview",
        )
    elif resolved_finding_id is not None:
        resolved_finding_id = _require_private_answers_finding_id(
            resolved_finding_id, "finding_id"
        )
    if resolved_finding_id is not None:
        assert_no_account_identifiers(resolved_finding_id, label="finding_id")
    _assert_finding_not_cloud_bound(
        finding=preview.finding,
        finding_id=resolved_finding_id,
        destination=preview.model_destination,
        label="private_answer_preview",
    )
    if (
        preview.model_destination is not None
        and preview.model_destination.kind == "cloud"
    ):
        assert_cloud_mode_disclosed(
            destination=preview.model_destination,
            disclosed_fields=disclosed,
        )
        _require_cloud_safe_envelope_strings(
            query,
            period,
            destination_label=preview.model_destination.label,
            preview_id=preview_id,
            label="private_answer_preview",
        )
    assert_no_account_identifiers(preview_id, label="preview_id")
    assert_no_account_identifiers(query, label="query")
    assert_no_account_identifiers(period, label="period_label")
    for i, name in enumerate(kept):
        assert_no_account_identifiers(name, label=f"kept_local[{i}]")
    if preview.model_destination is not None:
        assert_no_account_identifiers(
            preview.model_destination.label, label="model_destination.label"
        )
    object.__setattr__(preview, "preview_id", preview_id)
    object.__setattr__(preview, "query", query)
    object.__setattr__(preview, "period_label", period)
    object.__setattr__(preview, "transmission_state", state)
    object.__setattr__(preview, "transmitted", transmitted)
    object.__setattr__(preview, "disclosed_fields", disclosed)
    object.__setattr__(preview, "kept_local", kept)
    object.__setattr__(preview, "finding_id", resolved_finding_id)


def _require_cloud_disclosed_fields_exact(
    disclosed_fields: Any, *, label: str
) -> tuple[str, ...]:
    """Cloud disclosed_fields must exactly equal the four allowlisted keys.

    Rejects ``None``, empty, under-declaration, duplicates, and unknown names
    (OW-M1-10 acceptance: disclosed_fields matches what items emit).
    """
    if disclosed_fields is None:
        raise OnlyWhenPrivateAnswersError(
            f"{label} must be explicit (None is refused); value refused"
        )
    if not isinstance(disclosed_fields, (list, tuple)):
        raise OnlyWhenPrivateAnswersError(
            f"{label} must be a list or tuple; value refused"
        )
    if len(disclosed_fields) > _MAX_LIST_LEN:
        raise OnlyWhenPrivateAnswersError(
            f"{label} exceeds max length {_MAX_LIST_LEN}"
        )
    if not disclosed_fields:
        raise OnlyWhenPrivateAnswersError(
            f"{label} must be a non-empty list; value refused"
        )
    names: list[str] = []
    for i, field in enumerate(disclosed_fields):
        name = _require_str(field, f"{label}[{i}]")
        if name not in DISCLOSABLE_ITEM_FIELDS:
            raise OnlyWhenPrivateAnswersError(
                f"{label} entry is outside the Private Answers allowlist "
                f"{sorted(DISCLOSABLE_ITEM_FIELDS)}; value refused"
            )
        names.append(name)
    declared = frozenset(names)
    if len(declared) != len(names):
        raise OnlyWhenPrivateAnswersError(
            f"{label} must not contain duplicates; value refused"
        )
    if declared != DISCLOSABLE_ITEM_FIELDS:
        raise OnlyWhenPrivateAnswersError(
            f"{label} must exactly equal the fields items emit "
            f"{sorted(DISCLOSABLE_ITEM_FIELDS)}; value refused"
        )
    return tuple(names)


@dataclass(frozen=True)
class CloudDisclosure:
    """Explicit cloud destination + field disclosure (T7 / OW-M1-10)."""

    schema_version: int
    destination: ModelDestination
    disclosed_fields: tuple[str, ...]
    preview_id: str

    def __post_init__(self) -> None:
        if isinstance(self.schema_version, bool) or not isinstance(
            self.schema_version, int
        ):
            raise OnlyWhenPrivateAnswersError(
                "schema_version must be a JSON integer; value refused"
            )
        if self.schema_version not in SUPPORTED_PRIVATE_ANSWER_SCHEMA_VERSIONS:
            raise OnlyWhenPrivateAnswersError(
                "unsupported cloud-disclosure schema_version; value refused"
            )
        if not isinstance(self.destination, ModelDestination):
            raise OnlyWhenPrivateAnswersError(
                "cloud disclosure destination must be a ModelDestination"
            )
        if self.destination.kind != "cloud":
            raise OnlyWhenPrivateAnswersError(
                "cloud disclosure destination.kind must be 'cloud'"
            )
        cloud_label = _require_cloud_destination_label(
            self.destination.label, label="destination.label"
        )
        disclosed = _require_cloud_disclosed_fields_exact(
            self.disclosed_fields, label="disclosed_fields"
        )
        preview_id = _require_cloud_preview_id(self.preview_id, label="preview_id")
        assert_no_account_identifiers(preview_id, label="preview_id")
        assert_no_account_identifiers(cloud_label, label="destination.label")
        # Exact allowlist: Finding / merchants / paths are never cloud fields.
        object.__setattr__(self, "disclosed_fields", disclosed)
        object.__setattr__(self, "preview_id", preview_id)

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "schema_kind": SCHEMA_KIND_CLOUD_DISCLOSURE,
            "schema_version": self.schema_version,
            "preview_id": self.preview_id,
            "destination": self.destination.to_dict(),
            "disclosed_fields": list(self.disclosed_fields),
            "transmitted": False,
        }
        _reject_unknown(payload, set(_CLOUD_DISCLOSURE_ALLOWED_KEYS), "cloud_disclosure")
        # Full payload walk including destination.label (T7).
        assert_no_account_identifiers(payload, label="cloud_disclosure")
        return payload


def _parse_optional_model_destination(raw: Any) -> Optional[ModelDestination]:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise OnlyWhenPrivateAnswersError("model_destination must be an object")
    _reject_unknown(raw, set(_MODEL_DESTINATION_ALLOWED_KEYS), "model_destination")
    kind = _require_str(raw.get("kind"), "model_destination.kind")
    if kind not in MODEL_DESTINATION_KINDS:
        raise OnlyWhenPrivateAnswersError(
            f"model_destination.kind must be one of "
            f"{sorted(MODEL_DESTINATION_KINDS)}; value refused"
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
    destination: Optional[ModelDestination],
    disclosed_fields: Optional[Sequence[str]],
) -> ModelDestination:
    """Cloud mode fails closed without destination + exact field disclosure."""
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
            "cloud mode destination.kind must be 'cloud'; value refused"
        )
    if destination.kind not in MODEL_DESTINATION_KINDS:
        raise OnlyWhenPrivateAnswersError(
            "unknown model destination kind; value refused"
        )
    _require_cloud_destination_label(destination.label, label="destination.label")
    _require_cloud_disclosed_fields_exact(
        disclosed_fields, label="disclosed_fields"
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
        lines = finding_prose_display_lines(finding)
    except OnlyWhenPrivateAnswersError:
        raise
    except OnlyWhenFindingError:
        raise OnlyWhenPrivateAnswersError(
            "finding prose failed OnlyWhen findings validation; value refused"
        ) from None
    seen_keys = [key for key, _ in lines]
    allowed = set(FINDING_PROSE_DISPLAY_ORDER)
    if any(key not in allowed for key in seen_keys):
        raise OnlyWhenPrivateAnswersError(
            "finding renderer emitted keys outside canonical prose order"
        )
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


def _normalize_merchant_alias_key(alias: str) -> str:
    """Stable identity key for merchant → disclosure alias binding."""
    return unicodedata.normalize("NFKC", alias).casefold()


def _normalize_category_token(
    category: str, *, soft_hyphen: str = "join"
) -> str:
    """Normalize a charge category for unrelated / recurring matching.

    After NFKC + casefold: map Unicode dashes (Pd), minus (U+2212),
    whitespace (Z*), Cc (tab / newline / NUL / …), Cf format controls
    (ZWSP / BOM / …), symbols (``=`` / Sm*), ``_``, and other punctuation
    (``()`` / ``:`` / ``.`` / quotes) to ``-``, then collapse repeated
    hyphens. Soft hyphen (U+00AD) defaults to join (delete) so discretionary
    hyphenation inside an exclusion token (``non-recur\\u00adring`` /
    ``gi\\u00adft``) still matches the denylist. Pass
    ``soft_hyphen="delim"`` to treat soft hyphen as a separator so
    token-boundary cases (``one-off\\u00adbirthday``) keep ``one-off``
    detectable. Empty / noise-only results stay empty.

    Control / format characters (when not soft-hyphen-join) must become
    separators — not be deleted — so exclusion-token word boundaries survive
    both whitespace (``one-off\\nbirthday``) and invisible glue
    (``one-off\\u200bbirthday`` / ``one-off\\x00birthday``). Punctuation /
    symbol folding lets note signals like ``birthday dinner (one-off)``,
    ``one-off: birthday dinner``, ``one-off=Yes``, and ``non-recurring.``
    match the denylist.
    """
    if not isinstance(category, str) or not category:
        return ""
    if soft_hyphen not in {"join", "delim"}:
        soft_hyphen = "join"
    # Soft hyphen joins spelling variants by default; other Cc/Cf/Sm become
    # separators so ZWSP / NUL / BOM / ``=`` cannot hide exclusion tokens.
    text = unicodedata.normalize("NFKC", category).casefold()
    out: list[str] = []
    for ch in text:
        if ch == "\u00ad":  # soft hyphen
            if soft_hyphen == "join":
                continue
            out.append("-")
            continue
        cat = unicodedata.category(ch)
        if (
            ch in {"_", "\u2212"}
            or cat == "Pd"
            or cat.startswith("Z")
            or cat.startswith("S")
            or cat in {"Cf", "Cc"}
        ):
            out.append("-")
            continue
        # Po/Ps/Pe/Pi/Pf (and any other P*) become separators so punctuated
        # note tokens still hyphen-delimit for unrelated-signal matching.
        if cat.startswith("P"):
            out.append("-")
            continue
        out.append(ch)
    key = "".join(out).strip("-")
    while "--" in key:
        key = key.replace("--", "-")
    return key.strip("-")


def _category_is_unrelated_purchase(category: str) -> bool:
    """True when category must stay local (not disclosed as Monthly).

    Fail-closed: unrelated denylist tokens, empty/noise tokens, and any
    category outside the recurring allowlist stay local so Unicode-dash /
    ZWSP variants of ``one-off`` / ``gift`` cannot slip into preview JSON.
    """
    key = _normalize_category_token(category, soft_hyphen="join")
    if not key:
        return True
    if key in _UNRELATED_PURCHASE_CATEGORIES:
        return True
    if key not in _RECURRING_PURCHASE_CATEGORIES:
        return True
    return False


def _soft_hyphen_token_body_pattern(token: str) -> str:
    """Regex body for ``token`` where each U+00AD may join or delimit.

    Letters must match; a hard hyphen in the token may be a hard ``-`` or a
    soft hyphen used as a delimiter. Soft hyphens between atoms are optional
    (join). Fixed token set → linear in input length (no 2^n expansion).
    """
    atoms: list[str] = []
    for ch in token:
        if ch == "-":
            atoms.append(r"(?:-|\u00ad)")
        else:
            atoms.append(re.escape(ch))
    return r"\u00ad*".join(atoms)


def _compile_soft_hyphen_unrelated_patterns():
    """Compile soft-hyphen-aware negative-scrub + denylist segment matchers."""
    # Longest first so ``non-recurring`` wins over shorter prefixes in scrub.
    tokens = tuple(
        sorted(_UNRELATED_PURCHASE_CATEGORIES, key=len, reverse=True)
    )
    bodies = tuple(_soft_hyphen_token_body_pattern(token) for token in tokens)
    alt = "|".join(bodies)
    # Boundary soft hyphen counts as a segment delimiter (same as ``-``).
    boundary = r"(?:^|[-]|\u00ad)"
    end_boundary = r"(?:$|[-]|\u00ad)"
    # False-valued flags may themselves contain soft hyphens (``fa<U+00AD>lse``).
    false_values = "|".join(
        (
            _soft_hyphen_token_body_pattern("false"),
            _soft_hyphen_token_body_pattern("no"),
            _soft_hyphen_token_body_pattern("off"),
            r"0",
        )
    )
    negative = re.compile(
        boundary
        + r"(?:"
        + alt
        + r")(?:-|\u00ad)(?:"
        + false_values
        + r")(?=[-]|\u00ad|$)",
        re.IGNORECASE,
    )
    # Negated one-time / gift phrases (``not a one-time purchase``).
    negated_phrase = re.compile(
        boundary
        + r"not(?:-|\u00ad)(?:a(?:-|\u00ad))?(?:"
        + alt
        + r")"
        + end_boundary,
        re.IGNORECASE,
    )
    token_res = tuple(
        re.compile(boundary + body + end_boundary, re.IGNORECASE)
        for body in bodies
    )
    return negative, negated_phrase, token_res


(
    _SOFT_HYPHEN_NEGATIVE_ASSIGNMENT_RE,
    _SOFT_HYPHEN_NEGATED_UNRELATED_PHRASE_RE,
    _SOFT_HYPHEN_UNRELATED_TOKEN_RES,
) = _compile_soft_hyphen_unrelated_patterns()


def _category_soft_hyphen_skeleton(text: str) -> str:
    """Normalize like ``_normalize_category_token`` but keep U+00AD.

    Hard separators become ``-``; soft hyphens stay so a later linear scan can
    treat each as either join (delete) or delimiter without enumerating masks.
    Soft hyphens adjacent to hard ``-`` are redundant and dropped.
    """
    if not isinstance(text, str) or not text:
        return ""
    folded = unicodedata.normalize("NFKC", text).casefold()
    out: list[str] = []
    for ch in folded:
        if ch == "\u00ad":
            out.append(ch)
            continue
        cat = unicodedata.category(ch)
        if (
            ch in {"_", "\u2212"}
            or cat == "Pd"
            or cat.startswith("Z")
            or cat.startswith("S")
            or cat in {"Cf", "Cc"}
            or cat.startswith("P")
        ):
            out.append("-")
            continue
        out.append(ch)
    key = "".join(out)
    while True:
        nxt = (
            key.replace("\u00ad-", "-")
            .replace("-\u00ad", "-")
            .replace("--", "-")
        )
        if nxt == key:
            break
        key = nxt
    return key.strip("-")


def _scrub_soft_hyphen_negative_assignments(skeleton: str) -> str:
    """Drop negative flags / negated unrelated phrases from a skeleton.

    Removes ``token-no`` / ``gift-false`` (including soft-hyphenated values
    such as ``gift=fa<U+00AD>lse``) and ``not-a-one-time`` / ``not-one-off``
    spans so they do not exclude recurring rows. Soft hyphens may join or
    delimit.
    """
    if not skeleton:
        return ""
    key = skeleton
    while True:
        nxt = _SOFT_HYPHEN_NEGATIVE_ASSIGNMENT_RE.sub("-", key)
        nxt = _SOFT_HYPHEN_NEGATED_UNRELATED_PHRASE_RE.sub("-", nxt)
        while True:
            collapsed = (
                nxt.replace("\u00ad-", "-")
                .replace("-\u00ad", "-")
                .replace("--", "-")
            )
            if collapsed == nxt:
                break
            nxt = collapsed
        nxt = nxt.strip("-")
        if nxt == key:
            break
        key = nxt
    return key


def _skeleton_has_unrelated_token(skeleton: str) -> bool:
    """True when a denylist token is a soft-hyphen-aware hyphen-bounded segment."""
    if not skeleton:
        return False
    for pattern in _SOFT_HYPHEN_UNRELATED_TOKEN_RES:
        if pattern.search(skeleton) is not None:
            return True
    return False


def _normalized_text_has_unrelated_signal(text: str) -> bool:
    """True when normalized free text embeds an unrelated-purchase token.

    Used for charge ``note`` fields (e.g. ``one-off birthday dinner`` on a
    dining row) so category allowlisting alone cannot disclose one-offs.
    Soft hyphens are matched structurally in linear time: each U+00AD may join
    (inside a token) or delimit (token boundary), so mixed cases such as
    ``non-recur\\u00adring\\u00adpayment`` / ``one-o\\u00adff\\u00adbirthday``
    and adversarial notes with 9+ soft hyphens stay local without 2^n
    expansion. Ordinary ``one-time`` / ``not recurring`` notes stay local.
    Explicit negative assignments (``one-off=no``, ``gift=false``,
    ``gift=fa\\u00adlse``) and negated one-time phrases
    (``not a one-time purchase``) do not count.
    """
    if not isinstance(text, str) or not text:
        return False
    skeleton = _category_soft_hyphen_skeleton(text)
    if not skeleton:
        return False
    skeleton = _scrub_soft_hyphen_negative_assignments(skeleton)
    if not skeleton:
        return False
    return _skeleton_has_unrelated_token(skeleton)


def _row_is_unrelated_purchase(row: ChargeRow) -> bool:
    """True when the charge must stay local (category and/or note signals)."""
    if _category_is_unrelated_purchase(row.category):
        return True
    if isinstance(row.note, str) and row.note.strip():
        if _normalized_text_has_unrelated_signal(row.note):
            return True
    return False


def _filter_rows_for_period_label(
    rows: Sequence[ChargeRow], period_label: str
) -> tuple[ChargeRow, ...]:
    """When period_label is YYYY-MM, keep only rows with a real date in that month.

    Invalid calendar dates (e.g. ``2026-11-31``) and out-of-period rows stay
    local as ``unrelated_purchases`` (not disclosed). Free-text local period
    labels do not filter (account-scanned only).
    """
    if CLOUD_PERIOD_LABEL_RE.fullmatch(period_label) is None:
        return tuple(rows)
    try:
        period_year = int(period_label[0:4])
        period_month = int(period_label[5:7])
    except ValueError:
        return tuple(rows)
    kept: list[ChargeRow] = []
    for row in rows:
        if not isinstance(row, ChargeRow):
            raise OnlyWhenPrivateAnswersError("rows must be ChargeRow values")
        if not isinstance(row.date, str) or not row.date:
            continue
        try:
            row_date = datetime.date.fromisoformat(row.date)
        except ValueError:
            # Non-ISO or impossible calendar dates stay local.
            continue
        if row_date.year == period_year and row_date.month == period_month:
            kept.append(row)
    return tuple(kept)


def _filter_unrelated_purchase_rows(
    rows: Sequence[ChargeRow],
) -> tuple[ChargeRow, ...]:
    """Drop one-off / gift / note-marked purchases so they stay local."""
    kept: list[ChargeRow] = []
    for row in rows:
        if not isinstance(row, ChargeRow):
            raise OnlyWhenPrivateAnswersError("rows must be ChargeRow values")
        if _row_is_unrelated_purchase(row):
            continue
        kept.append(row)
    return tuple(kept)


def minimize_charge_rows(
    rows: Sequence[ChargeRow],
    *,
    period_kind: str = DEFAULT_PERIOD_KIND,
) -> tuple[MinimizedDisclosureItem, ...]:
    """Build allowlisted disclosure items with stable Merchant A/B/C aliases.

    Aliases bind to merchant identity (NFKC + casefold), not row position, so
    a second row for the same merchant reuses the same alias. Unrelated /
    one-off purchases (category denylist, non-allowlisted categories, or
    note signals such as ``one-off birthday dinner``) are excluded here — not
    only in preview builders — so direct callers cannot disclose them as
    Monthly items. Filtering runs before the 64-row limit so excluded gift /
    one-off rows do not consume preview capacity.
    """
    if not isinstance(rows, (list, tuple)):
        raise OnlyWhenPrivateAnswersError("rows must be a sequence of ChargeRow")
    period = _require_period_kind(period_kind, "period_kind")
    # Filter unrelated first so excluded rows do not burn the max-length budget.
    rows = _filter_unrelated_purchase_rows(rows)
    if len(rows) > _MAX_ITEMS:
        raise OnlyWhenPrivateAnswersError(f"rows exceeds max length {_MAX_ITEMS}")
    alias_by_merchant: dict[str, str] = {}
    next_index = 0
    items: list[MinimizedDisclosureItem] = []
    for row in rows:
        if not isinstance(row, ChargeRow):
            raise OnlyWhenPrivateAnswersError("rows must be ChargeRow values")
        key = _normalize_merchant_alias_key(row.merchant_alias)
        alias = alias_by_merchant.get(key)
        if alias is None:
            alias = disclosure_alias_for_index(next_index)
            alias_by_merchant[key] = alias
            next_index += 1
        items.append(
            MinimizedDisclosureItem(
                disclosure_alias=alias,
                period_kind=period,
                amount=_quantize_money(row.amount),
                currency=_require_iso_currency(row.currency, "currency"),
            )
        )
    return tuple(items)


def build_local_preview(
    rows: Union[Sequence[ChargeRow], ChargesAnalysis],
    *,
    preview_id: str,
    period_label: str,
    query: str = DEFAULT_RECURRING_QUERY,
    period_kind: str = DEFAULT_PERIOD_KIND,
    model_destination: Optional[ModelDestination] = None,
    finding: Optional[Finding] = None,
    kept_local: Sequence[str] = DEFAULT_KEPT_LOCAL,
) -> PrivateAnswerPreview:
    """Construct a local-only Private Answers preview (no network).

    Default ``model_destination`` is local / none. Cloud destinations are
    allowed on the preview object only as disclosure intent; transmission
    still requires ``build_cloud_disclosure`` and never sets ``transmitted``.

    When ``period_label`` is ``YYYY-MM``, only charge rows with a real calendar
    date in that month are disclosed. One-off / gift categories and notes that
    signal unrelated purchases (e.g. ``one-off birthday dinner``) stay local
    under ``unrelated_purchases`` even when dated in-month.
    """
    if isinstance(rows, ChargesAnalysis):
        source_rows: Sequence[ChargeRow] = rows.rows
    else:
        source_rows = rows
    if not isinstance(source_rows, (list, tuple)):
        raise OnlyWhenPrivateAnswersError("rows must be a sequence of ChargeRow")
    merchant_tokens: set[str] = set()
    for source_row in source_rows:
        if not isinstance(source_row, ChargeRow):
            raise OnlyWhenPrivateAnswersError("rows must be ChargeRow values")
        merchant_tokens |= _merchant_alias_tokens(source_row.merchant_alias)
    period = _require_str(period_label, "period_label")
    charge_rows = _filter_rows_for_period_label(source_rows, period)
    # minimize_charge_rows also filters unrelated rows (public API contract).
    items = minimize_charge_rows(charge_rows, period_kind=period_kind)
    disclosed_fields = tuple(sorted(DISCLOSABLE_ITEM_FIELDS))
    if isinstance(kept_local, tuple):
        kept_seq: tuple[str, ...] = kept_local
    else:
        kept_seq = tuple(kept_local)
    kept = _require_kept_local_inventory(kept_seq, label="kept_local")

    dest = model_destination
    if dest is None:
        dest = ModelDestination(kind="local", label="On this Mac")
    if dest.kind not in MODEL_DESTINATION_KINDS:
        raise OnlyWhenPrivateAnswersError(
            "unknown model destination kind; value refused"
        )

    if finding is not None and not isinstance(finding, Finding):
        raise OnlyWhenPrivateAnswersError("finding must be a Finding or None")
    finding_id_for_cloud = (
        None if finding is None else finding.finding_id
    )
    merchant_token_set = frozenset(merchant_tokens)
    if finding is not None:
        _require_private_answers_finding_id(
            finding.finding_id, "finding.finding_id"
        )
        _assert_attached_finding_evidence_bound(
            finding,
            source_rows,
            label="build_local_preview",
        )
        _assert_attached_finding_period_and_kind(
            finding,
            period,
            label="build_local_preview",
        )
    _assert_finding_not_cloud_bound(
        finding=finding,
        finding_id=finding_id_for_cloud,
        destination=dest,
        label="build_local_preview",
    )
    # Preview with cloud destination must satisfy the cloud disclosure gate.
    if dest.kind == "cloud":
        assert_cloud_mode_disclosed(
            destination=dest, disclosed_fields=disclosed_fields
        )
        # Refuse free-text query/period_label/destination.label before wire.
        _require_cloud_safe_envelope_strings(
            query,
            period,
            destination_label=dest.label,
            preview_id=preview_id,
            label="build_local_preview",
        )
        # Hex-shaped ``pa-decafcafe`` still embeds merchant tokens — refuse.
        _assert_preview_id_not_merchant_derived(
            preview_id,
            merchant_token_set,
            label="preview_id",
        )

    preview = PrivateAnswerPreview(
        schema_version=CURRENT_PRIVATE_ANSWER_SCHEMA_VERSION,
        preview_id=preview_id,
        query=query,
        period_label=period,
        transmission_state=TRANSMISSION_STATE_PREVIEW,
        transmitted=False,
        disclosed_fields=disclosed_fields,
        kept_local=kept,
        items=items,
        model_destination=dest,
        finding=finding,
        finding_id=None if finding is None else finding.finding_id,
    )
    _validate_preview(preview)
    assert_preview_not_transmitted(preview)
    # Full envelope including local finding_id ref (no evidence on the wire).
    assert_no_account_identifiers(preview.to_dict(), label="private_answer_preview")
    return preview


def build_cloud_disclosure(
    preview: PrivateAnswerPreview,
    *,
    destination: Optional[ModelDestination],
    disclosed_fields: Optional[Sequence[str]] = None,
) -> CloudDisclosure:
    """Bind explicit cloud destination + fields; never marks transmitted."""
    if not isinstance(preview, PrivateAnswerPreview):
        raise OnlyWhenPrivateAnswersError(
            "build_cloud_disclosure requires a PrivateAnswerPreview"
        )
    assert_preview_not_transmitted(preview)
    if preview.finding is not None or preview.finding_id is not None:
        raise OnlyWhenPrivateAnswersError(
            "build_cloud_disclosure refuses an attached Finding or "
            "finding_id wire reference (cloud disclosure allowlist is "
            "aliases/amounts only; Finding evidence carries raw "
            "merchants/paths)"
        )
    if (
        preview.model_destination is None
        or preview.model_destination.kind != "cloud"
    ):
        raise OnlyWhenPrivateAnswersError(
            "build_cloud_disclosure requires the preview's "
            "model_destination.kind to be 'cloud'; value refused"
        )
    # None / under-declare / duplicates fail closed (no silent fallback).
    fields = _require_cloud_disclosed_fields_exact(
        disclosed_fields, label="disclosed_fields"
    )
    dest = assert_cloud_mode_disclosed(
        destination=destination, disclosed_fields=fields
    )
    # Disclosure destination must match the preview's bound cloud destination.
    if (
        dest.kind != preview.model_destination.kind
        or dest.label != preview.model_destination.label
    ):
        raise OnlyWhenPrivateAnswersError(
            "cloud disclosure destination must match the preview's "
            "model_destination; value refused"
        )
    disclosure = CloudDisclosure(
        schema_version=CURRENT_PRIVATE_ANSWER_SCHEMA_VERSION,
        destination=dest,
        disclosed_fields=fields,
        preview_id=preview.preview_id,
    )
    if disclosure.to_dict().get("transmitted") is not False:
        raise OnlyWhenPrivateAnswersError(
            "cloud disclosure must keep transmitted=false"
        )
    return disclosure


def build_november_recurring_preview(
    charges: Union[ChargesAnalysis, Sequence[ChargeRow]],
    *,
    finding: Optional[Finding] = None,
    preview_id: str = DEFAULT_NOVEMBER_PREVIEW_ID,
) -> PrivateAnswerPreview:
    """Handoff Private Answers preview for November recurring charges.

    Only in-month, non-one-off rows are disclosed (Merchant A/B/C for the
    three handoff merchants). Out-of-month and one-off/gift rows stay local.
    """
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
    workspace: Union[Path, str],
    *,
    charges_relpath: str = "docs/onlywhen/fixtures/statements/november-charges.csv",
    finding: Optional[Finding] = None,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> PrivateAnswerPreview:
    """Load November charges via nofollow workspace read; build local preview."""
    text = load_csv_text_nofollow(
        workspace, charges_relpath, byte_limit=byte_limit
    )
    charges = analyze_charges_csv_text(text)
    return build_november_recurring_preview(charges, finding=finding)


def preview_to_json(
    preview: PrivateAnswerPreview, *, indent: Optional[int] = 2
) -> str:
    """JSON text of a local preview; re-checks preview ≠ transmitted."""
    return json.dumps(preview.to_dict(), indent=indent, sort_keys=True)


def preview_from_dict(obj: Mapping[str, Any]) -> PrivateAnswerPreview:
    """Parse a preview document; unknown fields fail closed.

    Rendered ``finding_prose_lines`` are **never** accepted. ``finding`` on
    the wire is a local ``finding_id`` reference only (never a serialized
    Finding with evidence). Attach the Finding in-process; display lines are
    derived only via ``finding_prose_display_lines`` (T13 order).
    """
    if not isinstance(obj, Mapping):
        raise OnlyWhenPrivateAnswersError("preview payload must be an object")
    if "finding_prose_lines" in obj:
        raise OnlyWhenPrivateAnswersError(
            "finding_prose_lines is not accepted on input; attach a Finding "
            "in-process and derive display via finding_prose_display_lines "
            "(T13 order); preview JSON may carry only a local finding_id ref"
        )
    _reject_unknown(obj, set(_PREVIEW_ALLOWED_KEYS), "private_answer_preview")
    # Exact-key surface: every allowlisted key must be present (null is OK;
    # omitting model_destination / finding and re-emitting null is refused).
    missing = sorted(set(_PREVIEW_ALLOWED_KEYS) - set(obj))
    if missing:
        raise OnlyWhenPrivateAnswersError(
            "private_answer_preview must declare exact allowlisted keys; "
            "value refused"
        )
    kind = _require_str(obj.get("schema_kind"), "schema_kind")
    if kind != SCHEMA_KIND_PRIVATE_ANSWER_PREVIEW:
        raise OnlyWhenPrivateAnswersError(
            f"schema_kind must be {SCHEMA_KIND_PRIVATE_ANSWER_PREVIEW!r}"
        )
    version = obj.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise OnlyWhenPrivateAnswersError(
            "schema_version must be a JSON integer; value refused"
        )
    if version not in SUPPORTED_PRIVATE_ANSWER_SCHEMA_VERSIONS:
        raise OnlyWhenPrivateAnswersError(
            "unsupported private-answer schema_version; value refused"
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
        items.append(
            MinimizedDisclosureItem(
                disclosure_alias=_require_disclosure_alias(
                    raw.get("disclosure_alias"), f"items[{i}].disclosure_alias"
                ),
                period_kind=_require_period_kind(
                    raw.get("period_kind"), f"items[{i}].period_kind"
                ),
                amount=_require_money_decimal(raw.get("amount"), f"items[{i}].amount"),
                currency=_require_iso_currency(
                    raw.get("currency"), f"items[{i}].currency"
                ),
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

    # Local finding_id ref only — never restore a full Finding from preview JSON.
    # Persist the id string so round-trip keeps the wire ref; display stays empty.
    finding_id = _parse_finding_local_ref(obj.get("finding"))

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
        finding=None,
        finding_id=finding_id,
    )
    _validate_preview(preview)
    assert_preview_not_transmitted(preview)
    for i, item in enumerate(preview.items):
        assert_no_account_identifiers(item.to_dict(), label=f"items[{i}]")
    return preview
