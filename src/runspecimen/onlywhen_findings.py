"""OnlyWhen evidence-backed finding objects (OW-M1-05).

Finding type with cited row ids and a calculation trace. Findings are
**observations** (and optionally user-reviewable suggestions), never
guaranteed or \"verified savings\". No model calls. No network. No source
mutation.

Evidence binding
----------------
Every citation must resolve to a real evidence row (id + amount + currency +
merchant). Fabricated row ids or mismatched amounts fail closed. Workspace
CSV loads reuse ``onlywhen_snapshots.read_workspace_relpath_bytes`` via
``onlywhen_csv`` (held dir fds, ``O_NOFOLLOW``).

Prose / serializer gate
-----------------------
Free-text prose (title, summary, labels, calculation expression / step
labels) is **allowlisted** after NFKC to ASCII printable, the euro sign, and
Latin-1 Supplement / Latin Extended-A **letters**. Disallowed scripts and
symbol sets fail closed. An alphanumeric **skeleton** check (kept on top)
refuses banned claim phrases such as \"verified savings\", including when
split across fields. Joint checks (construct / serialize / deserialize):
(1) each non-evidence string alone; (2) full payload-walk concat; (3)
prose-only concat in **canonical render order**
(``finding_id``, ``title``, ``summary``, ``labels``, ``expression``,
step labels) plus every contiguous sliding window of that list;
(4) ordered pairs over that same canonical prose list (not dict key
order). Renderers must display prose in that canonical order via
``finding_prose_display_lines`` / ``FINDING_PROSE_DISPLAY_ORDER``.
Accepted residuals: reassembly across 3+ non-adjacent out-of-render-order
fields, and in-order non-contiguous splits with a gap field. Mentions
such as \"Not verified savings\" are intentionally refused.
Digits-for-letters obfuscation is a documented non-goal. Evidence-derived
citation strings (merchant names, dates, row ids) are exempt from the
allowlist because they are bound to source rows and are not free prose.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence

from runspecimen.errors import PathEscapeError, RunSpecimenError
from runspecimen.onlywhen_csv import (
    DEFAULT_NOVEMBER_CHARGES_RELPATH,
    HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR,
    HANDOFF_NOVEMBER_SUM_EUR,
    ChargeRow,
    ChargesAnalysis,
    OnlyWhenCsvError,
    analyze_charges_csv_text,
    analyze_fixture_pack,
    load_csv_text_nofollow,
)
from runspecimen.onlywhen_schemas import (
    OnlyWhenSchemaError,
    validate_onlywhen_relpath,
)
from runspecimen.onlywhen_snapshots import DEFAULT_PER_FILE_BYTE_LIMIT
from runspecimen.paths import validate_id

CURRENT_FINDING_SCHEMA_VERSION = 1
SUPPORTED_FINDING_SCHEMA_VERSIONS = frozenset({1})

SCHEMA_KIND_FINDING = "onlywhen.finding"

FINDING_KIND_MONTHLY_TOTAL = "monthly_total"
FINDING_KIND_MERCHANT_OBSERVATION = "merchant_observation"
FINDING_KIND_UNCERTAIN_MERCHANT_MATCH = "uncertain_merchant_match"
KNOWN_FINDING_KINDS = frozenset(
    {
        FINDING_KIND_MONTHLY_TOTAL,
        FINDING_KIND_MERCHANT_OBSERVATION,
        FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
    }
)

# Visible certainty labels (F06: estimates and uncertain merchant matches
# must be labeled; arithmetic from cited rows is "observed").
CERTAINTY_OBSERVED = "observed"
CERTAINTY_ESTIMATE = "estimate"
CERTAINTY_UNCERTAIN_MERCHANT_MATCH = "uncertain_merchant_match"
KNOWN_CERTAINTIES = frozenset(
    {
        CERTAINTY_OBSERVED,
        CERTAINTY_ESTIMATE,
        CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
    }
)

LABEL_UNCERTAIN_MERCHANT_MATCH = "uncertain_merchant_match"
LABEL_ESTIMATE = "estimate"
LABEL_OBSERVATION = "observation"

# Human-readable forbidden claim phrases (for error messages).
_FORBIDDEN_SERIALIZER_PHRASES: tuple[str, ...] = (
    "verified savings",
    "verified saving",
    "guaranteed savings",
    "guaranteed saving",
)

# Alphanumeric skeletons of the forbidden phrases (after NFKD / confusable
# folding / non-alnum strip). Matched as substrings of the claim skeleton.
_BANNED_CLAIM_SKELETONS: tuple[tuple[str, str], ...] = (
    ("verifiedsavings", "verified savings"),
    ("verifiedsaving", "verified saving"),
    ("guaranteedsavings", "guaranteed savings"),
    ("guaranteedsaving", "guaranteed saving"),
)

# Latin-1 / Extended-A letters that often do **not** decompose under NFKD to
# ASCII base letters. Applied in the skeleton step only (allowlist still
# permits them as free-text letters).
_LATIN_BASE_FOLD: dict[str, str] = {
    "ø": "o",
    "Ø": "o",
    "đ": "d",
    "Đ": "d",
    "ð": "d",
    "Ð": "d",
    "ł": "l",
    "Ł": "l",
    "ß": "ss",
    "æ": "ae",
    "Æ": "ae",
    "œ": "oe",
    "Œ": "oe",
    "ħ": "h",
    "Ħ": "h",
    "ı": "i",
    "ŀ": "l",
    "Ŀ": "l",
    "þ": "th",
    "Þ": "th",
    "ŧ": "t",
    "Ŧ": "t",
    "ĸ": "k",
    "ŋ": "n",
    "Ŋ": "n",
}

# Minimal Cyrillic / Greek → Latin lookalike map (plus a few common forms).
# Applied after NFKD and Mn/Me stripping, before casefold + alnum filter.
_CONFUSABLE_TO_LATIN: dict[str, str] = {
    # Cyrillic lowercase
    "а": "a",
    "е": "e",
    "ё": "e",
    "о": "o",
    "р": "p",
    "с": "c",
    "у": "y",
    "х": "x",
    "і": "i",
    "ї": "i",
    "ј": "j",
    "ѕ": "s",
    "һ": "h",
    "ѵ": "v",
    "ѡ": "w",
    "ｇ": "g",  # fullwidth often handled by NFKD; keep explicit fallbacks light
    # Cyrillic uppercase
    "А": "A",
    "Е": "E",
    "Ё": "E",
    "О": "O",
    "Р": "P",
    "С": "C",
    "У": "Y",
    "Х": "X",
    "І": "I",
    "Ї": "I",
    "Ј": "J",
    "Ѕ": "S",
    "Ѵ": "V",
    # Greek lowercase
    "α": "a",
    "ε": "e",
    "ο": "o",
    "ρ": "p",
    "τ": "t",
    "υ": "y",
    "ι": "i",
    "ν": "v",
    "η": "n",
    "κ": "k",
    "χ": "x",
    "ѕ": "s",
    "β": "b",
    "μ": "u",
    # Greek uppercase
    "Α": "A",
    "Ε": "E",
    "Ο": "O",
    "Ρ": "P",
    "Τ": "T",
    "Υ": "Y",
    "Ι": "I",
    "Ν": "V",
    "Η": "N",
    "Κ": "K",
    "Χ": "X",
    "Β": "B",
}

_MAX_STRING_CHARS = 16 * 1024
_MAX_EVIDENCE = 256
_MAX_STEPS = 256
_MAX_LABELS = 32
_CURRENCY_MINOR_QUANTUM = Decimal("0.01")

# ISO 4217 alphabetic codes accepted by Finding.currency (first-pack subset).
_ISO4217_CODE_RE = re.compile(r"^[A-Z]{3}$")
KNOWN_ISO4217_CODES: frozenset[str] = frozenset(
    {
        "EUR",
        "USD",
        "GBP",
        "CHF",
        "JPY",
        "CAD",
        "AUD",
        "NZD",
        "SEK",
        "NOK",
        "DKK",
        "PLN",
        "CZK",
        "HUF",
        "RON",
        "BGN",
        "ISK",
        "TRY",
        "CNY",
        "HKD",
        "SGD",
        "KRW",
        "INR",
        "BRL",
        "MXN",
        "ZAR",
        "AED",
        "SAR",
        "ILS",
        "THB",
    }
)

# Evidence citation string keys exempt from payload-wide skeleton walks /
# cross-field concat (bound to source CSV rows; not free prose).
# Note: evidence ``currency`` is still ISO-4217 validated at construction.
_EVIDENCE_SKELETON_EXEMPT_KEYS = frozenset(
    {
        "row_id",
        "merchant_alias",
        "date",
        "currency",
        "source_relpath",
        "amount",
    }
)

# Strict finding_id pattern (lowercase path-safe id, length-capped).
_FINDING_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

_CALC_OP_ADDEND = "addend"
_CALC_OP_SUM = "sum"
_CALC_OP_NOTE = "note"
_KNOWN_CALC_OPS = frozenset({_CALC_OP_ADDEND, _CALC_OP_SUM, _CALC_OP_NOTE})


class OnlyWhenFindingError(RunSpecimenError):
    """Finding validation or evidence-binding refused (fail closed)."""


@dataclass(frozen=True)
class EvidenceCitation:
    """One cited source row that backs a finding."""

    row_id: str
    amount: Decimal
    currency: str
    merchant_alias: str
    date: str
    source_relpath: str

    def __post_init__(self) -> None:
        # Validate source at construction (not only on deserialize/bind).
        # Evidence-derived strings (merchant/date/row_id) are NOT free prose:
        # no allowlist / skeleton here — they must match bound CSV rows.
        try:
            normalized = validate_onlywhen_relpath(
                self.source_relpath, label="source_relpath"
            )
        except (OnlyWhenSchemaError, PathEscapeError, TypeError, ValueError) as exc:
            raise OnlyWhenFindingError(f"invalid source_relpath: {exc}") from exc
        if not isinstance(self.source_relpath, str) or not self.source_relpath:
            raise OnlyWhenFindingError("source_relpath must be a non-empty string")
        if normalized != self.source_relpath:
            object.__setattr__(self, "source_relpath", normalized)
        for label, value in (
            ("row_id", self.row_id),
            ("merchant_alias", self.merchant_alias),
            ("date", self.date),
            ("source_relpath", self.source_relpath),
        ):
            if not isinstance(value, str) or not value:
                raise OnlyWhenFindingError(f"{label} must be a non-empty string")
            if "\x00" in value:
                raise OnlyWhenFindingError(f"{label} must not contain NUL bytes")
        currency_v = _require_currency_code(self.currency, "evidence.currency")
        if currency_v != self.currency:
            object.__setattr__(self, "currency", currency_v)

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_id": self.row_id,
            "amount": _decimal_str(self.amount),
            "currency": self.currency,
            "merchant_alias": self.merchant_alias,
            "date": self.date,
            "source_relpath": self.source_relpath,
        }


@dataclass(frozen=True)
class CalculationStep:
    """One step in a finding's calculation trace."""

    op: str
    label: str
    amount: Decimal | None = None
    currency: str | None = None
    row_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _assert_prose_text(self.label, "calculation.step.label")
        if self.currency is not None:
            currency_v = _require_currency_code(
                self.currency, "calculation.step.currency"
            )
            if currency_v != self.currency:
                object.__setattr__(self, "currency", currency_v)

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "label": self.label,
            "amount": None if self.amount is None else _decimal_str(self.amount),
            "currency": self.currency,
            "row_ids": list(self.row_ids),
        }


@dataclass(frozen=True)
class CalculationTrace:
    """Deterministic arithmetic trail for a finding."""

    expression: str
    result_amount: Decimal | None
    result_currency: str
    steps: tuple[CalculationStep, ...]

    def __post_init__(self) -> None:
        _assert_prose_text(self.expression, "calculation.expression")
        currency_v = _require_currency_code(
            self.result_currency, "calculation.result_currency"
        )
        if currency_v != self.result_currency:
            object.__setattr__(self, "result_currency", currency_v)

    def to_dict(self) -> dict[str, Any]:
        return {
            "expression": self.expression,
            "result_amount": (
                None
                if self.result_amount is None
                else _decimal_str(self.result_amount)
            ),
            "result_currency": self.result_currency,
            "steps": [s.to_dict() for s in self.steps],
        }


@dataclass(frozen=True)
class Finding:
    """Evidence-backed finding (observation; not verified savings)."""

    schema_version: int
    finding_id: str
    kind: str
    certainty: str
    title: str
    summary: str
    currency: str
    amount: Decimal | None
    evidence: tuple[EvidenceCitation, ...]
    calculation: CalculationTrace
    labels: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # Enforce on direct construction and dataclasses.replace(), not only
        # make_finding / assert_evidence_bound.
        if not isinstance(self.evidence, tuple):
            raise OnlyWhenFindingError("evidence must be a tuple of citations")
        if not self.evidence:
            raise OnlyWhenFindingError("finding must cite at least one evidence row")
        _assert_unique_citation_row_ids(self.evidence)
        finding_id_v = _require_finding_id(self.finding_id, "finding_id")
        if finding_id_v != self.finding_id:
            object.__setattr__(self, "finding_id", finding_id_v)
        kind_v = _require_str(self.kind, "kind")
        if kind_v not in KNOWN_FINDING_KINDS:
            raise OnlyWhenFindingError(
                f"unknown finding kind {kind_v!r}; known: {sorted(KNOWN_FINDING_KINDS)}"
            )
        certainty_v = _require_str(self.certainty, "certainty")
        if certainty_v not in KNOWN_CERTAINTIES:
            raise OnlyWhenFindingError(
                f"unknown certainty {certainty_v!r}; "
                f"known: {sorted(KNOWN_CERTAINTIES)}"
            )
        currency_v = _require_currency_code(self.currency, "currency")
        if currency_v != self.currency:
            object.__setattr__(self, "currency", currency_v)
        if not isinstance(self.labels, tuple):
            raise OnlyWhenFindingError("labels must be a tuple of strings")
        if not isinstance(self.calculation, CalculationTrace):
            raise OnlyWhenFindingError("calculation must be a CalculationTrace")
        _assert_finding_prose_gates(self)

    def to_dict(self) -> dict[str, Any]:
        """Serialize; refuse disallowed prose / forbidden claim skeletons."""
        _assert_unique_citation_row_ids(self.evidence)
        _assert_finding_prose_gates(self)
        payload = _finding_payload_dict(self)
        # Defence in depth: payload-wide skeleton walk + joint concat.
        _assert_payload_skeleton_except_evidence(payload)
        return payload


def _decimal_str(value: Decimal) -> str:
    return format(value, "f")


def _quantize_money(value: Decimal) -> Decimal:
    try:
        return value.quantize(_CURRENCY_MINOR_QUANTUM)
    except InvalidOperation as exc:
        raise OnlyWhenFindingError(
            f"amount cannot be quantized: {value!r}"
        ) from exc


def _require_schema_version(schema_version: int) -> int:
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise OnlyWhenFindingError("schema_version must be a JSON integer")
    if schema_version not in SUPPORTED_FINDING_SCHEMA_VERSIONS:
        raise OnlyWhenFindingError(
            f"unsupported finding schema_version: {schema_version}"
        )
    return schema_version


def _require_str(obj: Any, label: str) -> str:
    if not isinstance(obj, str) or not obj:
        raise OnlyWhenFindingError(f"{label} must be a non-empty string")
    if "\x00" in obj:
        raise OnlyWhenFindingError(f"{label} must not contain NUL bytes")
    if len(obj) > _MAX_STRING_CHARS:
        raise OnlyWhenFindingError(
            f"{label} exceeds max length {_MAX_STRING_CHARS} characters"
        )
    return obj


def _require_id(obj: Any, label: str) -> str:
    value = _require_str(obj, label)
    try:
        return validate_id(value)
    except PathEscapeError as exc:
        raise OnlyWhenFindingError(f"{label} is not a path-safe id: {exc}") from exc


def _require_decimal(obj: Any, label: str) -> Decimal:
    if isinstance(obj, Decimal):
        return _quantize_money(obj)
    if isinstance(obj, bool) or not isinstance(obj, (str, int)):
        raise OnlyWhenFindingError(f"{label} must be a decimal string or int")
    try:
        return _quantize_money(Decimal(str(obj)))
    except (InvalidOperation, ValueError) as exc:
        raise OnlyWhenFindingError(f"invalid {label}: {obj!r}") from exc


def _require_optional_decimal(obj: Any, label: str) -> Decimal | None:
    if obj is None:
        return None
    return _require_decimal(obj, label)


def _reject_unknown(obj: Mapping[str, Any], allowed: set[str], label: str) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise OnlyWhenFindingError(
            f"{label} contains unknown field(s): {', '.join(unknown)}"
        )


def _is_allowed_prose_char(ch: str) -> bool:
    """True when ``ch`` is in the free-text prose allowlist."""
    if len(ch) != 1:
        return False
    code = ord(ch)
    # ASCII printable (space through ~), including digits and punctuation.
    if 0x20 <= code <= 0x7E:
        return True
    # Euro sign (explicitly allowed for money copy).
    if ch == "€" or code == 0x20AC:
        return True
    # Latin-1 Supplement letters only (U+00C0..U+00FF letter code points).
    if 0x00C0 <= code <= 0x00FF and ch.isalpha():
        return True
    # Latin Extended-A letters (U+0100..U+017F).
    if 0x0100 <= code <= 0x017F and ch.isalpha():
        return True
    return False


def _assert_prose_allowlist_only(text: Any, label: str) -> str:
    """Require non-empty str whose NFKC form is prose-allowlisted."""
    value = _require_str(text, label)
    nfkc = unicodedata.normalize("NFKC", value)
    for ch in nfkc:
        if not _is_allowed_prose_char(ch):
            raise OnlyWhenFindingError(
                f"{label} contains disallowed character {ch!r} "
                f"(U+{ord(ch):04X}) after NFKC; free-text prose allows only "
                "ASCII printable, the euro sign, and Latin-1 Supplement / "
                "Latin Extended-A letters"
            )
    return value


def _require_currency_code(obj: Any, label: str = "currency") -> str:
    """Require an uppercase ISO 4217 alphabetic code from the known set."""
    value = _require_str(obj, label).upper()
    if not _ISO4217_CODE_RE.fullmatch(value):
        raise OnlyWhenFindingError(
            f"{label} must be an ISO 4217 alphabetic code (three A-Z letters)"
        )
    if value not in KNOWN_ISO4217_CODES:
        raise OnlyWhenFindingError(
            f"unknown {label} code {value!r}; known: {sorted(KNOWN_ISO4217_CODES)}"
        )
    return value


def _require_finding_id(obj: Any, label: str = "finding_id") -> str:
    """Require a path-safe lowercase finding id (length-capped)."""
    value = _require_id(obj, label)
    if not _FINDING_ID_RE.fullmatch(value):
        raise OnlyWhenFindingError(
            f"{label} must match {_FINDING_ID_RE.pattern} (got {value!r})"
        )
    return value


def claim_text_skeleton(text: str) -> str:
    """Build an alphanumeric claim skeleton for forbidden-phrase matching.

    Pipeline (fail closed on non-str):
    1. NFKD
    2. Drop combining marks (Unicode categories ``Mn`` / ``Me``)
    3. Fold Latin-1 / Extended-A base lookalikes (``_LATIN_BASE_FOLD``,
       e.g. ``ø→o``, ``ß→ss``) then Cyrillic / Greek lookalikes
       (``_CONFUSABLE_TO_LATIN``)
    4. Casefold
    5. Remove every non-alphanumeric character

    Kept **on top of** the prose allowlist. Hyphen / underscore / dot joins
    and residual ASCII separators collapse into the same skeleton.

    Intentional fail-closed: any prose whose skeleton contains a banned
    substring (including ``Not verified savings`` / ``Unverified savings tip``)
    is refused. Digits-for-letters (e.g. ``ver1fied sav1ngs``) is a documented
    non-goal and is not required to refuse.
    """
    if not isinstance(text, str):
        raise OnlyWhenFindingError("claim text must be a string")
    decomposed = unicodedata.normalize("NFKD", text)
    mapped_chars: list[str] = []
    for ch in decomposed:
        if unicodedata.category(ch) in {"Mn", "Me"}:
            continue
        folded_ch = _LATIN_BASE_FOLD.get(ch)
        if folded_ch is None:
            folded_ch = _CONFUSABLE_TO_LATIN.get(ch, ch)
        mapped_chars.append(folded_ch)
    folded = "".join(mapped_chars).casefold()
    return "".join(ch for ch in folded if ch.isalnum())


# Alias retained for older call sites / tests.
def _normalize_claim_text(text: str) -> str:
    return claim_text_skeleton(text)


def _text_has_forbidden_phrase(text: str) -> str | None:
    skeleton = claim_text_skeleton(text)
    for banned_skeleton, phrase in _BANNED_CLAIM_SKELETONS:
        if banned_skeleton in skeleton:
            return phrase
    return None


def _canonical_prose_strings_from_payload(
    payload: Mapping[str, Any],
) -> list[str]:
    """Prose-ish strings in canonical renderer / dashboard display order.

    Order (owner decision e): ``finding_id``, ``title``, ``summary``, each
    ``labels`` entry, ``calculation.expression``, each step ``label``.
    Missing or non-string entries are skipped (deserialize fail-closed
    happens on typed construction).
    """
    if not isinstance(payload, Mapping):
        raise OnlyWhenFindingError("finding payload must be an object")
    out: list[str] = []
    for key in ("finding_id", "title", "summary"):
        value = payload.get(key)
        if isinstance(value, str):
            out.append(value)
    labels = payload.get("labels", [])
    if isinstance(labels, (list, tuple)):
        for lab in labels:
            if isinstance(lab, str):
                out.append(lab)
    calc = payload.get("calculation")
    if isinstance(calc, Mapping):
        expression = calc.get("expression")
        if isinstance(expression, str):
            out.append(expression)
        steps = calc.get("steps", [])
        if isinstance(steps, (list, tuple)):
            for step in steps:
                if isinstance(step, Mapping):
                    step_label = step.get("label")
                    if isinstance(step_label, str):
                        out.append(step_label)
    return out


def _contiguous_window_forbidden_hit(strings: list[str]) -> str | None:
    """Refuse if any contiguous window concat forms a banned claim skeleton."""
    n = len(strings)
    for start in range(n):
        for end in range(start + 1, n + 1):
            hit = _text_has_forbidden_phrase("".join(strings[start:end]))
            if hit is not None:
                return hit
    return None


def _ordered_pairs_forbidden_hit(strings: list[str]) -> str | None:
    """Refuse if any ordered pair concat forms a banned claim skeleton."""
    for i in range(len(strings)):
        left = strings[i]
        if not left:
            continue
        for j in range(i + 1, len(strings)):
            right = strings[j]
            if not right:
                continue
            hit = _text_has_forbidden_phrase(left + right)
            if hit is not None:
                return hit
    return None


def _joint_forbidden_phrase_hit(
    payload_strings: list[str],
    *,
    prose_strings: list[str],
) -> str | None:
    """Owner decision (e): joint claim-skeleton surface.

    Caller already checks each string alone. This additionally checks:

    2. Full no-separator concat of every non-evidence payload-walk string.
    3. Prose-only concat in canonical render order, plus every contiguous
       sliding window of that prose list.
    4. Ordered pairs over the canonical prose list (``finding_id``,
       ``title``, ``summary``, labels, expression, step labels) — never
       dict insertion / JSON key order.

    Residual (accepted): reassembly across 3+ non-adjacent out-of-render-
    order fields, and in-order non-contiguous splits with a gap field.
    """
    if payload_strings:
        hit = _text_has_forbidden_phrase("".join(payload_strings))
        if hit is not None:
            return hit
    if prose_strings:
        hit = _contiguous_window_forbidden_hit(prose_strings)
        if hit is not None:
            return hit
    return _ordered_pairs_forbidden_hit(prose_strings)


def _assert_prose_text(text: Any, label: str) -> str:
    """Allowlist + per-field skeleton check for free-text prose."""
    value = _assert_prose_allowlist_only(text, label)
    hit = _text_has_forbidden_phrase(value)
    if hit is not None:
        raise OnlyWhenFindingError(
            f"{label} must not contain forbidden claim language {hit!r}"
        )
    return value


def _assert_clean_user_text(text: str, label: str) -> str:
    """Public-ish helper used by ``make_finding`` (allowlist + skeleton)."""
    return _assert_prose_text(text, label)


def _finding_payload_dict(finding: Finding) -> dict[str, Any]:
    """Raw serialized finding mapping (no gate checks)."""
    return {
        "schema_kind": SCHEMA_KIND_FINDING,
        "schema_version": finding.schema_version,
        "finding_id": finding.finding_id,
        "kind": finding.kind,
        "certainty": finding.certainty,
        "title": finding.title,
        "summary": finding.summary,
        "currency": finding.currency,
        "amount": None if finding.amount is None else _decimal_str(finding.amount),
        "evidence": [e.to_dict() for e in finding.evidence],
        "calculation": finding.calculation.to_dict(),
        "labels": list(finding.labels),
    }


def _iter_non_evidence_payload_strings(
    payload: Mapping[str, Any],
) -> list[str]:
    """Collect every string in ``payload`` except evidence-exempt citation fields.

    Used for per-string skeleton checks and for the generic cross-field
    concatenation (no separator), so finding_id / kind / certainty / currencies
    / labels / expression / title / summary / step labels / any future field
    cannot be omitted from the joint check.
    """
    if not isinstance(payload, Mapping):
        raise OnlyWhenFindingError("finding payload must be an object")
    collected: list[str] = []

    def _walk(obj: Any, *, under_evidence_item: bool, parent_key: str | None) -> None:
        if isinstance(obj, str):
            if under_evidence_item and parent_key in _EVIDENCE_SKELETON_EXEMPT_KEYS:
                return
            collected.append(obj)
            return
        if isinstance(obj, Mapping):
            for key, value in obj.items():
                key_s = key if isinstance(key, str) else None
                _walk(
                    value,
                    under_evidence_item=under_evidence_item,
                    parent_key=key_s,
                )
            return
        if isinstance(obj, (list, tuple)):
            for item in obj:
                nested_evidence = under_evidence_item
                if parent_key == "evidence" and isinstance(item, Mapping):
                    nested_evidence = True
                _walk(
                    item,
                    under_evidence_item=nested_evidence,
                    parent_key=parent_key,
                )

    _walk(payload, under_evidence_item=False, parent_key=None)
    return collected


def _assert_finding_prose_gates(finding: Finding) -> None:
    """Per-field free-prose gates, then owner-decision-(e) joint skeleton.

    Free prose (title / summary / labels / calculation expression / step
    labels) still gets allowlist + per-field skeleton. Joint checks then
    cover full payload-walk concat, canonical prose windows, and ordered
    pairs over the canonical prose list (see ``_joint_forbidden_phrase_hit``).
    """
    _assert_prose_text(finding.title, "title")
    _assert_prose_text(finding.summary, "summary")
    _assert_prose_text(finding.calculation.expression, "calculation.expression")
    for index, lab in enumerate(finding.labels):
        _assert_prose_text(lab, f"labels[{index}]")
    for index, step in enumerate(finding.calculation.steps):
        _assert_prose_text(step.label, f"calculation.steps[{index}].label")

    payload = _finding_payload_dict(finding)
    strings = _iter_non_evidence_payload_strings(payload)
    prose = _canonical_prose_strings_from_payload(payload)
    hit = _joint_forbidden_phrase_hit(strings, prose_strings=prose)
    if hit is not None:
        raise OnlyWhenFindingError(
            f"finding fields jointly contain forbidden claim language {hit!r}"
        )


def _assert_payload_skeleton_except_evidence(payload: Mapping[str, Any]) -> None:
    """Skeleton-check every non-evidence-exempt string in a finding payload.

    Defence in depth so a future field cannot leak a banned claim phrase.
    Evidence citation strings stay exempt (bound to source CSV rows); evidence
    ``currency`` is still ISO-validated at construction. Also runs the
    owner-decision-(e) joint surface (full concat, prose windows, pairs).
    """
    strings = _iter_non_evidence_payload_strings(payload)
    for text in strings:
        hit = _text_has_forbidden_phrase(text)
        if hit is not None:
            raise OnlyWhenFindingError(
                f"finding payload contains forbidden claim language {hit!r}"
            )
    prose = _canonical_prose_strings_from_payload(payload)
    hit = _joint_forbidden_phrase_hit(strings, prose_strings=prose)
    if hit is not None:
        raise OnlyWhenFindingError(
            f"finding payload fields jointly contain forbidden claim language "
            f"{hit!r}"
        )


def _assert_unique_citation_row_ids(
    evidence: Sequence[EvidenceCitation],
) -> None:
    """Refuse duplicate citation ``row_id`` values (no double-counting)."""
    seen: set[str] = set()
    for cite in evidence:
        if not isinstance(cite, EvidenceCitation):
            raise OnlyWhenFindingError("evidence entries must be EvidenceCitation")
        if cite.row_id in seen:
            raise OnlyWhenFindingError(
                f"duplicate evidence citation row_id: {cite.row_id!r}"
            )
        seen.add(cite.row_id)


def serialize_finding(finding: Finding) -> dict[str, Any]:
    """Public serializer entry point (same rules as ``Finding.to_dict``)."""
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("serialize_finding requires a Finding")
    # Defense in depth: re-check uniqueness even if construction was bypassed.
    _assert_unique_citation_row_ids(finding.evidence)
    return finding.to_dict()


def finding_to_json(finding: Finding, *, indent: int | None = 2) -> str:
    """JSON text of a finding; inherits serializer forbidden-phrase rules."""
    return json.dumps(serialize_finding(finding), indent=indent, sort_keys=True)


# Canonical T13 / OW-M1-05 prose display order for renderers and dashboards.
# Labels and step labels expand as ordered entries under their group keys.
FINDING_PROSE_DISPLAY_ORDER: tuple[str, ...] = (
    "finding_id",
    "title",
    "summary",
    "labels",
    "expression",
    "step_labels",
)


def finding_prose_display_lines(
    finding: Finding,
) -> tuple[tuple[str, str], ...]:
    """Return prose ``(field_key, text)`` lines in canonical render order.

    Re-validates through ``serialize_finding`` so callers cannot bypass the
    allowlist / claim-skeleton gates. Threat-model T13 requires UI renderers
    to show prose in this order (``finding_id`` → ``title`` → ``summary`` →
    ``labels`` → ``expression`` → step labels).
    """
    payload = serialize_finding(finding)
    lines: list[tuple[str, str]] = [
        ("finding_id", str(payload["finding_id"])),
        ("title", str(payload["title"])),
        ("summary", str(payload["summary"])),
    ]
    for lab in payload.get("labels") or ():
        lines.append(("labels", str(lab)))
    calc = payload.get("calculation")
    if not isinstance(calc, Mapping):
        raise OnlyWhenFindingError("finding calculation missing for display")
    lines.append(("expression", str(calc["expression"])))
    for step in calc.get("steps") or ():
        if isinstance(step, Mapping):
            lines.append(("step_labels", str(step["label"])))
    return tuple(lines)


# Alias retained for OW-M1-06 call sites that named the sequence helper first.
def finding_prose_render_sequence(
    finding: Finding,
) -> tuple[tuple[str, str], ...]:
    """Alias of ``finding_prose_display_lines`` (T13 order)."""
    return finding_prose_display_lines(finding)


def assert_user_visible_finding_text(text: str, *, label: str = "text") -> str:
    """Validate free-text that will appear as finding/card prose.

    Reuses the OW-M1-05 allowlist + claim-skeleton gates. Prefer attaching
    full ``Finding`` objects via ``serialize_finding`` /
    ``finding_prose_display_lines`` when possible.
    """
    return _assert_prose_text(text, label)


def _require_source_relpath(source_relpath: Any) -> str:
    """Workspace-relative evidence path; string traversal fails closed."""
    source = _require_str(source_relpath, "source_relpath")
    try:
        return validate_onlywhen_relpath(source, label="source_relpath")
    except (OnlyWhenSchemaError, PathEscapeError) as exc:
        raise OnlyWhenFindingError(f"invalid source_relpath: {exc}") from exc


def evidence_index_from_charge_rows(
    rows: Sequence[ChargeRow],
    *,
    source_relpath: str,
) -> dict[str, EvidenceCitation]:
    """Build a row_id → citation map from parsed charge rows."""
    source = _require_source_relpath(source_relpath)
    index: dict[str, EvidenceCitation] = {}
    for row in rows:
        if not isinstance(row, ChargeRow):
            raise OnlyWhenFindingError("evidence rows must be ChargeRow values")
        if row.row_id in index:
            raise OnlyWhenFindingError(f"duplicate evidence row_id: {row.row_id}")
        index[row.row_id] = EvidenceCitation(
            row_id=row.row_id,
            amount=_quantize_money(row.amount),
            currency=row.currency.upper(),
            merchant_alias=row.merchant_alias,
            date=row.date,
            source_relpath=source,
        )
    return index


def assert_evidence_bound(
    finding: Finding,
    evidence_index: Mapping[str, EvidenceCitation] | Mapping[str, ChargeRow],
) -> None:
    """Fail closed unless every citation matches real evidence.

    Policy
    ------
    * Citation ``row_id`` values on the finding must be unique (no
      double-counting the same row).
    * Each citation must resolve in ``evidence_index`` by ``row_id``.
    * Matching requires equal quantized amount, currency, merchant alias,
      **and date**.
    * Index values must be ``EvidenceCitation`` entries so each citation
      binds to its exact ``source_relpath`` (wrong-file attribution refuses).
      Bare ``ChargeRow`` index values are refused because they cannot bind
      source.
    * Fabricated evidence (missing ids or mismatched fields) raises
      ``OnlyWhenFindingError``.
    """
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("finding must be a Finding")
    if not finding.evidence:
        raise OnlyWhenFindingError("finding must cite at least one evidence row")
    _assert_unique_citation_row_ids(finding.evidence)

    for cite in finding.evidence:
        raw = evidence_index.get(cite.row_id)
        if raw is None:
            raise OnlyWhenFindingError(
                f"finding cites unknown evidence row_id {cite.row_id!r}"
            )
        if isinstance(raw, ChargeRow):
            raise OnlyWhenFindingError(
                "evidence index values must be EvidenceCitation to bind "
                f"source_relpath (row_id {cite.row_id!r})"
            )
        if not isinstance(raw, EvidenceCitation):
            raise OnlyWhenFindingError(
                f"evidence index entry for {cite.row_id!r} has unsupported type"
            )

        expected_amount = _quantize_money(raw.amount)
        expected_currency = raw.currency.upper()
        expected_merchant = raw.merchant_alias
        expected_date = raw.date
        expected_source = raw.source_relpath

        if cite.source_relpath != expected_source:
            raise OnlyWhenFindingError(
                f"evidence source_relpath mismatch for {cite.row_id}: "
                f"cited {cite.source_relpath!r} != actual {expected_source!r}"
            )
        if _quantize_money(cite.amount) != expected_amount:
            raise OnlyWhenFindingError(
                f"evidence amount mismatch for {cite.row_id}: "
                f"cited {_decimal_str(cite.amount)} != "
                f"actual {_decimal_str(expected_amount)}"
            )
        if cite.currency.upper() != expected_currency:
            raise OnlyWhenFindingError(
                f"evidence currency mismatch for {cite.row_id}"
            )
        if cite.merchant_alias != expected_merchant:
            raise OnlyWhenFindingError(
                f"evidence merchant mismatch for {cite.row_id}"
            )
        if cite.date != expected_date:
            raise OnlyWhenFindingError(
                f"evidence date mismatch for {cite.row_id}"
            )

    # Calculation row_ids must also be a subset of cited evidence.
    cited = {e.row_id for e in finding.evidence}
    for step in finding.calculation.steps:
        for rid in step.row_ids:
            if rid not in cited:
                raise OnlyWhenFindingError(
                    f"calculation cites row_id {rid!r} not present in evidence"
                )


def make_finding(
    *,
    finding_id: str,
    kind: str,
    certainty: str,
    title: str,
    summary: str,
    currency: str,
    amount: Decimal | None,
    evidence: Sequence[EvidenceCitation],
    calculation: CalculationTrace,
    labels: Sequence[str] = (),
    schema_version: int = CURRENT_FINDING_SCHEMA_VERSION,
    evidence_index: Mapping[str, EvidenceCitation] | Mapping[str, ChargeRow] | None = None,
) -> Finding:
    """Construct a Finding; optionally bind evidence immediately."""
    _require_schema_version(schema_version)
    fid = _require_finding_id(finding_id, "finding_id")
    kind_v = _require_str(kind, "kind")
    if kind_v not in KNOWN_FINDING_KINDS:
        raise OnlyWhenFindingError(
            f"unknown finding kind {kind_v!r}; known: {sorted(KNOWN_FINDING_KINDS)}"
        )
    certainty_v = _require_str(certainty, "certainty")
    if certainty_v not in KNOWN_CERTAINTIES:
        raise OnlyWhenFindingError(
            f"unknown certainty {certainty_v!r}; known: {sorted(KNOWN_CERTAINTIES)}"
        )
    title_v = _assert_clean_user_text(title, "title")
    summary_v = _assert_clean_user_text(summary, "summary")
    currency_v = _require_currency_code(currency, "currency")
    amount_v = None if amount is None else _quantize_money(amount)

    if not isinstance(evidence, Sequence) or isinstance(evidence, (str, bytes)):
        raise OnlyWhenFindingError("evidence must be a sequence of citations")
    if len(evidence) > _MAX_EVIDENCE:
        raise OnlyWhenFindingError(f"evidence exceeds max {_MAX_EVIDENCE}")
    if len(evidence) < 1:
        raise OnlyWhenFindingError("evidence must cite at least one row")
    cites = tuple(evidence)
    for cite in cites:
        if not isinstance(cite, EvidenceCitation):
            raise OnlyWhenFindingError("evidence entries must be EvidenceCitation")
    _assert_unique_citation_row_ids(cites)

    if not isinstance(calculation, CalculationTrace):
        raise OnlyWhenFindingError("calculation must be a CalculationTrace")
    _assert_clean_user_text(calculation.expression, "calculation.expression")
    if len(calculation.steps) > _MAX_STEPS:
        raise OnlyWhenFindingError(f"calculation.steps exceeds max {_MAX_STEPS}")
    for step in calculation.steps:
        if step.op not in _KNOWN_CALC_OPS:
            raise OnlyWhenFindingError(f"unknown calculation op {step.op!r}")
        _assert_clean_user_text(step.label, "calculation.step.label")

    if not isinstance(labels, Sequence) or isinstance(labels, (str, bytes)):
        raise OnlyWhenFindingError("labels must be a sequence of strings")
    if len(labels) > _MAX_LABELS:
        raise OnlyWhenFindingError(f"labels exceeds max {_MAX_LABELS}")
    label_vals = tuple(_assert_clean_user_text(str(x), "label") for x in labels)

    # Uncertain merchant matches must be visibly labeled.
    if (
        kind_v == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH
        or certainty_v == CERTAINTY_UNCERTAIN_MERCHANT_MATCH
    ):
        if LABEL_UNCERTAIN_MERCHANT_MATCH not in label_vals:
            label_vals = label_vals + (LABEL_UNCERTAIN_MERCHANT_MATCH,)
        if certainty_v != CERTAINTY_UNCERTAIN_MERCHANT_MATCH:
            raise OnlyWhenFindingError(
                "uncertain_merchant_match findings require matching certainty"
            )

    finding = Finding(
        schema_version=schema_version,
        finding_id=fid,
        kind=kind_v,
        certainty=certainty_v,
        title=title_v,
        summary=summary_v,
        currency=currency_v,
        amount=amount_v,
        evidence=cites,
        calculation=calculation,
        labels=label_vals,
    )
    if evidence_index is not None:
        assert_evidence_bound(finding, evidence_index)
    # Serializer gate also runs on construction path.
    serialize_finding(finding)
    return finding


def _citation_from_charge(
    row: ChargeRow, *, source_relpath: str
) -> EvidenceCitation:
    return EvidenceCitation(
        row_id=row.row_id,
        amount=_quantize_money(row.amount),
        currency=row.currency.upper(),
        merchant_alias=row.merchant_alias,
        date=row.date,
        source_relpath=source_relpath,
    )


def build_november_total_finding(
    charges: ChargesAnalysis,
    *,
    source_relpath: str = DEFAULT_NOVEMBER_CHARGES_RELPATH,
    finding_id: str = "finding-november-total-2026-11",
) -> Finding:
    """Build the handoff November €39 finding citing three rows (€12, €18, €9)."""
    if not isinstance(charges, ChargesAnalysis):
        raise OnlyWhenFindingError("charges must be a ChargesAnalysis")
    if not charges.total.confident or charges.total.amount is None:
        raise OnlyWhenFindingError(
            "cannot build november total finding without a confident total"
        )
    if len(charges.rows) < 3:
        raise OnlyWhenFindingError(
            "november total finding requires at least three charge rows"
        )

    # Cite the first three EUR rows in order (fixture pack: 12, 18, 9).
    rows = tuple(charges.rows[:3])
    amounts = tuple(_quantize_money(r.amount) for r in rows)
    if amounts != HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR:
        raise OnlyWhenFindingError(
            "november row amounts must be 12.00, 18.00, 9.00 for the handoff finding"
        )
    if _quantize_money(charges.total.amount) != HANDOFF_NOVEMBER_SUM_EUR:
        raise OnlyWhenFindingError(
            f"november total must be {HANDOFF_NOVEMBER_SUM_EUR}, "
            f"got {charges.total.amount}"
        )

    source = _require_source_relpath(source_relpath)
    evidence = tuple(_citation_from_charge(r, source_relpath=source) for r in rows)
    steps = tuple(
        CalculationStep(
            op=_CALC_OP_ADDEND,
            label=f"{r.merchant_alias} ({r.date})",
            amount=_quantize_money(r.amount),
            currency=r.currency.upper(),
            row_ids=(r.row_id,),
        )
        for r in rows
    ) + (
        CalculationStep(
            op=_CALC_OP_SUM,
            label="November total",
            amount=HANDOFF_NOVEMBER_SUM_EUR,
            currency="EUR",
            row_ids=tuple(r.row_id for r in rows),
        ),
    )
    expression = (
        f"{_decimal_str(amounts[0])} + {_decimal_str(amounts[1])} + "
        f"{_decimal_str(amounts[2])} = {_decimal_str(HANDOFF_NOVEMBER_SUM_EUR)}"
    )
    calc = CalculationTrace(
        expression=expression,
        result_amount=HANDOFF_NOVEMBER_SUM_EUR,
        result_currency="EUR",
        steps=steps,
    )
    index = evidence_index_from_charge_rows(rows, source_relpath=source)
    return make_finding(
        finding_id=finding_id,
        kind=FINDING_KIND_MONTHLY_TOTAL,
        certainty=CERTAINTY_OBSERVED,
        title="November charges total €39.00",
        summary=(
            "Observed November total from three cited statement rows "
            "(€12.00 + €18.00 + €9.00). Observation only - not a savings claim."
        ),
        currency="EUR",
        amount=HANDOFF_NOVEMBER_SUM_EUR,
        evidence=evidence,
        calculation=calc,
        labels=(LABEL_OBSERVATION,),
        evidence_index=index,
    )


def build_uncertain_merchant_match_finding(
    rows: Sequence[ChargeRow],
    *,
    source_relpath: str,
    candidate_alias: str,
    finding_id: str = "finding-uncertain-merchant-match",
) -> Finding:
    """Build a visibly labeled uncertain merchant-match finding.

    Does **not** claim a cancellable subscription. Certainty and labels both
    surface ``uncertain_merchant_match``.
    """
    if not rows:
        raise OnlyWhenFindingError("uncertain match requires cited rows")
    source = _require_source_relpath(source_relpath)
    alias = _require_str(candidate_alias, "candidate_alias")
    cites = tuple(_citation_from_charge(r, source_relpath=source) for r in rows)
    amount = _quantize_money(sum((r.amount for r in rows), Decimal("0.00")))
    currency = rows[0].currency.upper()
    if any(r.currency.upper() != currency for r in rows):
        raise OnlyWhenFindingError(
            "uncertain merchant match refuses mixed-currency aggregation"
        )
    steps = tuple(
        CalculationStep(
            op=_CALC_OP_ADDEND,
            label=f"candidate row {r.row_id}",
            amount=_quantize_money(r.amount),
            currency=r.currency.upper(),
            row_ids=(r.row_id,),
        )
        for r in rows
    ) + (
        CalculationStep(
            op=_CALC_OP_NOTE,
            label=(
                f"Merchant match to {alias!r} is uncertain; "
                "confirm with the merchant before treating as a subscription"
            ),
            amount=None,
            currency=None,
            row_ids=tuple(r.row_id for r in rows),
        ),
    )
    calc = CalculationTrace(
        expression=f"uncertain match -> {_decimal_str(amount)} {currency}",
        result_amount=amount,
        result_currency=currency,
        steps=steps,
    )
    index = evidence_index_from_charge_rows(rows, source_relpath=source)
    return make_finding(
        finding_id=finding_id,
        kind=FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
        certainty=CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
        title=f"Possible match for {alias} (uncertain)",
        summary=(
            f"Rows resemble {alias}, but the merchant match is uncertain. "
            "Labeled estimate/observation only - not a cancellable "
            "subscription claim."
        ),
        currency=currency,
        amount=amount,
        evidence=cites,
        calculation=calc,
        labels=(LABEL_UNCERTAIN_MERCHANT_MATCH, LABEL_ESTIMATE, LABEL_OBSERVATION),
        evidence_index=index,
    )


def november_finding_from_workspace(
    workspace: Path | str,
    *,
    november_relpath: str = DEFAULT_NOVEMBER_CHARGES_RELPATH,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
    finding_id: str = "finding-november-total-2026-11",
) -> Finding:
    """Load November charges via nofollow read and build the €39 finding."""
    try:
        text = load_csv_text_nofollow(
            workspace, november_relpath, byte_limit=byte_limit
        )
    except OnlyWhenCsvError as exc:
        raise OnlyWhenFindingError(str(exc)) from exc
    charges = analyze_charges_csv_text(text)
    return build_november_total_finding(
        charges,
        source_relpath=november_relpath,
        finding_id=finding_id,
    )


def findings_from_fixture_pack(
    workspace: Path | str,
    *,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> tuple[Finding, ...]:
    """Analyze the synthetic fixture pack and emit bound findings.

    Emits the November total finding. Does not invent rows outside the pack.
    """
    try:
        pack = analyze_fixture_pack(workspace, byte_limit=byte_limit)
    except OnlyWhenCsvError as exc:
        raise OnlyWhenFindingError(str(exc)) from exc
    november = build_november_total_finding(
        pack.charges,
        source_relpath=DEFAULT_NOVEMBER_CHARGES_RELPATH,
    )
    return (november,)


_FINDING_ALLOWED_KEYS = {
    "schema_kind",
    "schema_version",
    "finding_id",
    "kind",
    "certainty",
    "title",
    "summary",
    "currency",
    "amount",
    "evidence",
    "calculation",
    "labels",
}

_EVIDENCE_ALLOWED_KEYS = {
    "row_id",
    "amount",
    "currency",
    "merchant_alias",
    "date",
    "source_relpath",
}

_CALC_ALLOWED_KEYS = {
    "expression",
    "result_amount",
    "result_currency",
    "steps",
}

_STEP_ALLOWED_KEYS = {
    "op",
    "label",
    "amount",
    "currency",
    "row_ids",
}


def finding_from_dict(obj: Mapping[str, Any]) -> Finding:
    """Validate a finding mapping (unknown fields fail closed)."""
    if not isinstance(obj, Mapping):
        raise OnlyWhenFindingError("finding must be an object")
    _reject_unknown(obj, _FINDING_ALLOWED_KEYS, "finding")
    # Defence in depth on deserialize (evidence citation strings exempt).
    _assert_payload_skeleton_except_evidence(obj)
    kind = obj.get("schema_kind")
    if kind != SCHEMA_KIND_FINDING:
        raise OnlyWhenFindingError(
            f"schema_kind must be {SCHEMA_KIND_FINDING!r}"
        )
    schema_version = _require_schema_version(obj.get("schema_version"))

    raw_evidence = obj.get("evidence")
    if not isinstance(raw_evidence, list):
        raise OnlyWhenFindingError("evidence must be an array")
    if len(raw_evidence) > _MAX_EVIDENCE:
        raise OnlyWhenFindingError(f"evidence exceeds max {_MAX_EVIDENCE}")
    evidence: list[EvidenceCitation] = []
    for item in raw_evidence:
        if not isinstance(item, Mapping):
            raise OnlyWhenFindingError("evidence entry must be an object")
        _reject_unknown(item, _EVIDENCE_ALLOWED_KEYS, "evidence")
        evidence.append(
            EvidenceCitation(
                row_id=_require_str(item.get("row_id"), "evidence.row_id"),
                amount=_require_decimal(item.get("amount"), "evidence.amount"),
                currency=_require_currency_code(
                    item.get("currency"), "evidence.currency"
                ),
                merchant_alias=_require_str(
                    item.get("merchant_alias"), "evidence.merchant_alias"
                ),
                date=_require_str(item.get("date"), "evidence.date"),
                source_relpath=_require_source_relpath(item.get("source_relpath")),
            )
        )

    raw_calc = obj.get("calculation")
    if not isinstance(raw_calc, Mapping):
        raise OnlyWhenFindingError("calculation must be an object")
    _reject_unknown(raw_calc, _CALC_ALLOWED_KEYS, "calculation")
    raw_steps = raw_calc.get("steps")
    if not isinstance(raw_steps, list):
        raise OnlyWhenFindingError("calculation.steps must be an array")
    if len(raw_steps) > _MAX_STEPS:
        raise OnlyWhenFindingError(f"calculation.steps exceeds max {_MAX_STEPS}")
    steps: list[CalculationStep] = []
    for step in raw_steps:
        if not isinstance(step, Mapping):
            raise OnlyWhenFindingError("calculation.step must be an object")
        _reject_unknown(step, _STEP_ALLOWED_KEYS, "calculation.step")
        raw_ids = step.get("row_ids", [])
        if not isinstance(raw_ids, list):
            raise OnlyWhenFindingError("calculation.step.row_ids must be an array")
        row_ids = tuple(_require_str(x, "calculation.step.row_id") for x in raw_ids)
        currency_raw = step.get("currency")
        currency = (
            None
            if currency_raw is None
            else _require_currency_code(
                currency_raw, "calculation.step.currency"
            )
        )
        steps.append(
            CalculationStep(
                op=_require_str(step.get("op"), "calculation.step.op"),
                label=_require_str(step.get("label"), "calculation.step.label"),
                amount=_require_optional_decimal(
                    step.get("amount"), "calculation.step.amount"
                ),
                currency=currency,
                row_ids=row_ids,
            )
        )
    calc = CalculationTrace(
        expression=_require_str(raw_calc.get("expression"), "calculation.expression"),
        result_amount=_require_optional_decimal(
            raw_calc.get("result_amount"), "calculation.result_amount"
        ),
        result_currency=_require_currency_code(
            raw_calc.get("result_currency"), "calculation.result_currency"
        ),
        steps=tuple(steps),
    )

    raw_labels = obj.get("labels", [])
    if not isinstance(raw_labels, list):
        raise OnlyWhenFindingError("labels must be an array")

    return make_finding(
        schema_version=schema_version,
        finding_id=_require_finding_id(obj.get("finding_id"), "finding_id"),
        kind=_require_str(obj.get("kind"), "kind"),
        certainty=_require_str(obj.get("certainty"), "certainty"),
        title=_require_str(obj.get("title"), "title"),
        summary=_require_str(obj.get("summary"), "summary"),
        currency=_require_currency_code(obj.get("currency"), "currency"),
        amount=_require_optional_decimal(obj.get("amount"), "amount"),
        evidence=evidence,
        calculation=calc,
        labels=tuple(str(x) for x in raw_labels),
    )
