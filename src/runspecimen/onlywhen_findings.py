"""OnlyWhen evidence-backed finding objects (OW-M1-05).

Finding type with cited row ids and a calculation trace. Findings are
observations (and optionally user-reviewable suggestions), never guaranteed
or "verified savings". No model calls. No network. No source mutation.

Claim-field contract (free-text redesign)
-----------------------------------------
Rendered finding prose — ``title``, ``summary``, ``calculation.expression``,
and every step ``label`` — is **template-only**. Templates are filled only
from typed, validated values (amounts, currency codes, counts, periods,
dates) and fixed labels. Raw merchant names, aliases, candidate aliases, and
other user-supplied free text never appear in those surfaces. Merchant
aliases remain only on evidence rows, bound to the source statement.

Finding IDs are system-generated digests: ``finding-`` plus the lowercase
SHA-256 hex of the finding's typed content. Nothing may infer meaning from
an ID. Non-matching IDs refuse on construction, serialization, and
deserialization.

Kind, certainty, and labels are a closed, mutually agreeing policy table.
Estimate findings never render the word "Observation".

Evidence-binding contract
-------------------------
Construction (``Finding`` / ``make_finding`` without an index) and plain
deserialization (``finding_from_dict``) check **internal consistency only**
(arithmetic, templates, digest ID, currency identity). That path may hold an
unbound draft whose citation fields disagree with a live statement.

Binding to the source statement is **mandatory** wherever a finding is
produced from a statement or consumed as evidence:

- producers: ``build_november_total_finding``,
  ``build_uncertain_merchant_match_finding``,
  ``november_finding_from_workspace``, ``findings_from_fixture_pack``, and
  any ``make_finding(..., evidence_index=...)`` call
- consumers: ``assert_evidence_bound`` and ``finding_from_dict_bound``
  (deserialize + bind in one call)

An unbound draft must not be treated as source-verified evidence.

One shared validation path (``_validate_finding``) covers construction,
serialization, deserialization, and evidence binding. Validation cost is
linear in input size. Heuristic merchant/prose scanners are intentionally
absent; evidence-row text has only structural limits (type, length, control
characters). Every public function and dataclass constructor shares one boundary that
converts every unexpected ``Exception`` subclass other than
``OnlyWhenFindingError`` into a typed, value-free ``OnlyWhenFindingError``
(empty ``__cause__`` / ``__context__``). ``BaseException``-only types such as
``KeyboardInterrupt`` and ``SystemExit`` are not caught. Every public entry
point (functions, dataclass constructors, and public methods such as
``to_dict``) runs under one fixed, private Decimal context so money
arithmetic, canonicalization, finding IDs, and CSV parsing invoked by
workspace loaders are identical regardless of the caller's context.
Public containers accept only exact built-in ``tuple`` / ``list`` / ``dict``;
evidence indexes must be a plain ``dict``.
"""

from __future__ import annotations

import contextvars
import functools
import inspect
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date as calendar_date
from decimal import (
    Context,
    Decimal,
    DivisionByZero,
    FloatOperation,
    InvalidOperation,
    Overflow,
    ROUND_HALF_EVEN,
    localcontext,
)
from pathlib import Path
from typing import Any, Callable, Mapping, NoReturn, Optional, Sequence, TypeVar, Union

from runspecimen.errors import PathEscapeError, RunSpecimenError
from runspecimen.hashutil import canonical_json_bytes, sha256_bytes
from runspecimen.onlywhen_csv import (
    DEFAULT_NOVEMBER_CHARGES_RELPATH,
    HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR,
    HANDOFF_NOVEMBER_SUM_EUR,
    SUPPORTED_CSV_SCHEMA_VERSIONS,
    ChargeRow,
    ChargesAnalysis,
    CsvWarning,
    CurrencyTotal,
    analyze_charges_csv_text,
    analyze_fixture_pack,
    load_csv_text_nofollow,
)
from runspecimen.onlywhen_schemas import (
    OnlyWhenSchemaError,
    validate_onlywhen_relpath,
)
from runspecimen.onlywhen_snapshots import DEFAULT_PER_FILE_BYTE_LIMIT

# ---------------------------------------------------------------------------
# Schema / vocabulary
# ---------------------------------------------------------------------------

CURRENT_FINDING_SCHEMA_VERSION = 2
SUPPORTED_FINDING_SCHEMA_VERSIONS = frozenset({2})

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

SUMMARY_TEMPLATE_TOTAL_ONLY = "total_only"
SUMMARY_TEMPLATE_TOTAL_WITH_COUNT = "total_with_count"
SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP = "total_with_count_and_top"
SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN = "per_merchant_breakdown"
SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION = "monthly_total_equation"
SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH = "uncertain_merchant_match"
SUMMARY_TEMPLATE_CITED_ROWS_NOTE = "cited_rows_note"
KNOWN_SUMMARY_TEMPLATE_KINDS = frozenset(
    {
        SUMMARY_TEMPLATE_TOTAL_ONLY,
        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT,
        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP,
        SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN,
        SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
        SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH,
        SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
    }
)

_SUMMARY_COUNT_WORDS = {
    1: "one",
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
    7: "seven",
    8: "eight",
    9: "nine",
    10: "ten",
    11: "eleven",
    12: "twelve",
}

_SUMMARY_CURRENCY_CODE_TO_SYMBOL = {
    "EUR": "€",
    "USD": "$",
    "GBP": "£",
}

_ENGLISH_MONTH_NAMES = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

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
LABEL_CITED_ROWS = "cited_rows"
KNOWN_FINDING_LABELS = frozenset(
    {
        LABEL_UNCERTAIN_MERCHANT_MATCH,
        LABEL_ESTIMATE,
        LABEL_OBSERVATION,
        LABEL_CITED_ROWS,
    }
)

TITLE_TEMPLATE_MONTHLY_OBSERVED = "monthly_observed_total"
TITLE_TEMPLATE_OBSERVED_TOTAL = "observed_total"
TITLE_TEMPLATE_MONTHLY_ESTIMATED = "monthly_estimated_total"
TITLE_TEMPLATE_ESTIMATED_TOTAL = "estimated_total"
TITLE_TEMPLATE_CITED_ROWS = "cited_rows"
TITLE_TEMPLATE_UNCERTAIN_MATCH = "uncertain_match"
TITLE_TEMPLATE_MERCHANT_OBSERVATION = "merchant_observation"
KNOWN_TITLE_TEMPLATE_KINDS = frozenset(
    {
        TITLE_TEMPLATE_MONTHLY_OBSERVED,
        TITLE_TEMPLATE_OBSERVED_TOTAL,
        TITLE_TEMPLATE_MONTHLY_ESTIMATED,
        TITLE_TEMPLATE_ESTIMATED_TOTAL,
        TITLE_TEMPLATE_CITED_ROWS,
        TITLE_TEMPLATE_UNCERTAIN_MATCH,
        TITLE_TEMPLATE_MERCHANT_OBSERVATION,
    }
)

STEP_LABEL_UNCERTAIN_MERCHANT_MATCH = "Uncertain merchant match"

_ISO4217_CODE_RE = re.compile(r"^[A-Z]{3}$")
KNOWN_ISO4217_CODES = frozenset(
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

_MAX_STRING_CHARS = 16 * 1024
_MAX_MERCHANT_ALIAS_CHARS = 80
_MAX_ROW_ID_CHARS = 128
_MAX_EVIDENCE = 256
_MAX_STEPS = 256
_MAX_LABELS = 32
_MAX_ROW_IDS_PER_STEP = 256
_MAX_GENERIC_LIST = 256
_MAX_TOTAL_STEP_ROW_ID_REFS = 512
# Step labels are short closed templates ("Evidence row N on DATE", month
# totals, uncertain-match note). Bound before per-character UTF-8 / NUL work
# so a shared oversized label cannot force n² encoding (G3).
_MAX_STEP_LABEL_CHARS = 64
_MAX_TITLE_CHARS = 64
_MAX_POLICY_LABEL_CHARS = 32
_MAX_KIND_CHARS = 64
_MAX_CERTAINTY_CHARS = 64
_MAX_CALC_OP_CHARS = 32
# Tighter than steps×per-label so shared/repeated labels cannot accumulate
# quadratic character work before refusal (G3); still admits 256 short templates.
_MAX_TOTAL_STEP_LABEL_CHARS = 8192
# Schema nesting is shallow (finding → calc → steps → row_ids). Cap walk depth
# so adversarial nesting cannot recurse unboundedly or build quadratic paths.
_MAX_BOUNDS_DEPTH = 16
# Row numbers are 1-based indexes into evidence (max _MAX_EVIDENCE).
_MAX_ROW_NUMBER_DIGITS = len(str(_MAX_EVIDENCE))
_CURRENCY_MINOR_QUANTUM = Decimal("0.01")
# Money magnitude / decimal-string bounds (B4/B5): refuse before quadratic
# pure-Python Decimal conversion and before hash-collision-prone amount sets.
_MAX_MONEY_AMOUNT = Decimal("1000000000000.00")  # one trillion major units
_MAX_MONEY_DIGITS = 15  # digits in 1000000000000.00 coefficient
_MAX_MONEY_DECIMAL_CHARS = 32
_MONEY_DECIMAL_STRING_RE = re.compile(
    r"^(0|[1-9][0-9]{0,12})(\.[0-9]{1,2})?$"
)
_MAX_JSON_INDENT = 64
_HANDOFF_NOVEMBER_MONTH = 11
_HANDOFF_NOVEMBER_YEAR = 2026
_HANDOFF_NOVEMBER_CURRENCY = "EUR"

_ISO_CALENDAR_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_FINDING_ID_PREFIX = "finding-"
_FINDING_ID_DIGEST_HEX_LEN = 64
_FINDING_ID_RE = re.compile(
    r"^" + re.escape(_FINDING_ID_PREFIX) + r"[0-9a-f]{"
    + str(_FINDING_ID_DIGEST_HEX_LEN)
    + r"}$"
)
_FINDING_ID_DOMAIN = "onlywhen.finding.v2"

_CALC_OP_ADDEND = "addend"
_CALC_OP_SUM = "sum"
_CALC_OP_NOTE = "note"
_KNOWN_CALC_OPS = frozenset({_CALC_OP_ADDEND, _CALC_OP_SUM, _CALC_OP_NOTE})

_SUFFIX_OBSERVATION = "Observation only - not a savings claim."
_SUFFIX_ESTIMATE = "Estimate only - not a savings claim."

# Control / separator categories refused in evidence-row free text.
_EVIDENCE_TEXT_FORBIDDEN_CATEGORIES = frozenset(
    {
        "Cc",
        "Cf",
        "Cs",
        "Co",
        "Cn",
        "Zl",
        "Zp",
    }
)


class OnlyWhenFindingError(RunSpecimenError):
    """Finding construction, validation, or binding refused."""


# ---------------------------------------------------------------------------
# Public boundary: typed refusals, empty exception chains (C1)
# ---------------------------------------------------------------------------

_F = TypeVar("_F", bound=Callable[..., Any])
_T = TypeVar("_T")


def _raise_sanitized_finding_error(
    message: str, *, tb: Optional[Any] = None
) -> NoReturn:
    """Raise ``OnlyWhenFindingError`` with empty cause/context (E3).

    When the caller is inside an active ``except`` block, a bare ``raise``
    would attach that exception as ``__context__``. Clear the chain in a
    ``finally`` so the public contract stays value-free even then.
    """
    exc = OnlyWhenFindingError(message)
    if tb is not None:
        exc = exc.with_traceback(tb)
    try:
        raise exc
    finally:
        exc.__cause__ = None
        exc.__context__ = None
        exc.__suppress_context__ = True


def _raise_invalid_finding_argument() -> NoReturn:
    """Typed public-boundary refusal; call outside ``except`` so chains stay empty."""
    _raise_sanitized_finding_error("invalid finding argument")


# Fixed private Decimal context for every public entry point (D1). All fields
# are set explicitly; never derived from ``getcontext()`` or mutable
# ``DefaultContext``. Rounded/Inexact/Clamped traps stay off so cent-aligned
# quantize of exact values cannot escape as Decimal signals.
_FINDING_DECIMAL_CONTEXT = Context(
    prec=28,
    rounding=ROUND_HALF_EVEN,
    Emin=-999999,
    Emax=999999,
    capitals=1,
    clamp=0,
    flags=[],
    traps=[InvalidOperation, DivisionByZero, Overflow, FloatOperation],
)


# Call-local reuse of paths that passed ``validate_onlywhen_relpath``. The
# ContextVar holds a plain dict only for the duration of one outermost public
# call; nested public entry points share that map. Entries are inserted only
# after real validation, keyed by ``id(path)`` so repeated shared inputs hit in
# O(1) without equal-string compares of a distinct normalized object (H1/C4).
# Public callers cannot inject a skip marker or retain the map after return.
_validated_source_reuse: "contextvars.ContextVar[Optional[dict[int, str]]]" = (
    contextvars.ContextVar("onlywhen_validated_source_reuse", default=None)
)
# Call-local cache of immutable strings already UTF-8-validated. Shared string
# objects across many steps/fields are encoded once per public call (G3).
_validated_utf8_reuse: "contextvars.ContextVar[Optional[dict[int, None]]]" = (
    contextvars.ContextVar("onlywhen_validated_utf8_reuse", default=None)
)
# Call-local reuse of row IDs that passed ``_require_row_id``. Keyed by
# ``id(row_id)`` so shared oversized inputs refuse on length in O(1) and
# repeated valid IDs skip per-character control scans (I1).
_validated_row_id_reuse: "contextvars.ContextVar[Optional[dict[int, str]]]" = (
    contextvars.ContextVar("onlywhen_validated_row_id_reuse", default=None)
)
# Call-local reuse of merchant aliases / citation dates / NUL-clean strings
# so distinct evidence dicts sharing one immutable string skip repeated
# category and calendar work before duplicate-row refusal (J1).
_validated_evidence_text_reuse: (
    "contextvars.ContextVar[Optional[dict[int, str]]]"
) = contextvars.ContextVar(
    "onlywhen_validated_evidence_text_reuse", default=None
)
_validated_citation_date_reuse: (
    "contextvars.ContextVar[Optional[dict[int, str]]]"
) = contextvars.ContextVar(
    "onlywhen_validated_citation_date_reuse", default=None
)
_validated_nul_reuse: "contextvars.ContextVar[Optional[dict[int, None]]]" = (
    contextvars.ContextVar("onlywhen_validated_nul_reuse", default=None)
)


def _run_with_validated_source_reuse(thunk: Callable[[], _T]) -> _T:
    """Install call-local path / UTF-8 / row-id / merchant / date / NUL reuse."""
    if _validated_source_reuse.get() is not None:
        return thunk()
    reuse: dict[int, str] = {}
    utf8_reuse: dict[int, None] = {}
    row_id_reuse: dict[int, str] = {}
    evidence_text_reuse: dict[int, str] = {}
    citation_date_reuse: dict[int, str] = {}
    nul_reuse: dict[int, None] = {}
    token = _validated_source_reuse.set(reuse)
    utf8_token = _validated_utf8_reuse.set(utf8_reuse)
    row_id_token = _validated_row_id_reuse.set(row_id_reuse)
    evidence_text_token = _validated_evidence_text_reuse.set(evidence_text_reuse)
    citation_date_token = _validated_citation_date_reuse.set(citation_date_reuse)
    nul_token = _validated_nul_reuse.set(nul_reuse)
    try:
        return thunk()
    finally:
        _validated_nul_reuse.reset(nul_token)
        _validated_citation_date_reuse.reset(citation_date_token)
        _validated_evidence_text_reuse.reset(evidence_text_token)
        _validated_row_id_reuse.reset(row_id_token)
        _validated_utf8_reuse.reset(utf8_token)
        _validated_source_reuse.reset(token)
        nul_reuse.clear()
        citation_date_reuse.clear()
        evidence_text_reuse.clear()
        row_id_reuse.clear()
        utf8_reuse.clear()
        reuse.clear()


def _run_with_finding_decimal_context(thunk: Callable[[], _T]) -> _T:
    """Run ``thunk`` under a fresh copy of the fixed private Decimal context."""
    # Fresh copy per call so flags are not shared across calls or threads;
    # ``localcontext`` restores the caller's context afterward.
    with localcontext(_FINDING_DECIMAL_CONTEXT.copy()):
        return thunk()


def _call_at_public_boundary(thunk: Callable[[], _T]) -> _T:
    """Run ``thunk`` under fixed Decimal context; convert unexpected failures.

    Every ``Exception`` subclass other than ``OnlyWhenFindingError`` becomes a
    value-free ``OnlyWhenFindingError``. ``BaseException``-only types
    (``KeyboardInterrupt``, ``SystemExit``, …) propagate unchanged (G2).
    """

    def bounded() -> _T:
        failed = False
        finding_message: Optional[str] = None
        finding_tb: Optional[Any] = None
        result: Optional[_T] = None
        try:
            result = thunk()
        except OnlyWhenFindingError as exc:
            # Capture message + traceback; re-raise sanitized outside this
            # handler so an active caller exception cannot stick as
            # __context__ (E3).
            finding_message = str(exc)
            finding_tb = exc.__traceback__
        except Exception:
            failed = True
        if finding_message is not None:
            _raise_sanitized_finding_error(finding_message, tb=finding_tb)
        if failed:
            _raise_invalid_finding_argument()
        return result  # type: ignore[return-value]

    return _run_with_finding_decimal_context(
        lambda: _run_with_validated_source_reuse(bounded)
    )


def _invoke_with_bound_signature(
    fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> Any:
    """Bind ``args``/``kwargs`` against ``fn`` then call it.

    Binding errors raise ``TypeError`` inside the sanitizing boundary so they
    become value-free ``OnlyWhenFindingError`` (G1).
    """
    bound = inspect.signature(fn).bind(*args, **kwargs)
    bound.apply_defaults()
    return fn(*bound.args, **bound.kwargs)


def _public_api(fn: _F) -> _F:
    """Decorator: one shared boundary on every public function."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        return _call_at_public_boundary(
            lambda: _invoke_with_bound_signature(fn, args, kwargs)
        )

    return wrapper  # type: ignore[return-value]


def _wrap_public_dataclass(cls: type) -> type:
    """Wrap dataclass ``__init__`` and ``to_dict`` with the shared public boundary.

    Wrappers accept ``*args, **kwargs`` and bind against the original signature
    inside the sanitizing boundary so every call the original accepts still
    works (including class-qualified ``Type.to_dict(self=instance)``) while
    binding errors become value-free ``OnlyWhenFindingError`` (G1/F2).
    ``inspect.signature`` stays accurate via ``functools.wraps``.
    """
    original_init = cls.__init__

    @functools.wraps(original_init)
    def wrapped_init(*args: Any, **kwargs: Any) -> None:
        _call_at_public_boundary(
            lambda: _invoke_with_bound_signature(original_init, args, kwargs)
        )

    cls.__init__ = wrapped_init  # type: ignore[method-assign]

    original_to_dict = getattr(cls, "to_dict", None)
    if callable(original_to_dict):

        @functools.wraps(original_to_dict)
        def wrapped_to_dict(*args: Any, **kwargs: Any) -> Any:
            return _call_at_public_boundary(
                lambda: _invoke_with_bound_signature(
                    original_to_dict, args, kwargs
                )
            )

        cls.to_dict = wrapped_to_dict  # type: ignore[method-assign]

    return cls


def _require_exact_tuple_or_list(value: Any, label: str) -> Union[tuple, list]:
    """Accept only plain ``tuple`` / ``list`` (no custom sequences; C1)."""
    if type(value) not in (tuple, list):
        raise OnlyWhenFindingError(label)
    return value


def _require_plain_dict(value: Any, label: str) -> dict[str, Any]:
    """Accept only a plain ``dict`` (no custom mappings; C1/C5)."""
    if type(value) is not dict:
        raise OnlyWhenFindingError(label)
    return value


def _require_plain_evidence_index(evidence_index: Any) -> dict[str, Any]:
    """Bound indexes must be a plain ``dict`` with exact ``str`` keys (C5/E2).

    Linear scan: every key is an exact ``str``, every value is an
    ``EvidenceCitation``, each key equals that citation's ``row_id``, and no
    source row appears twice. Diagnostics stay value-free (no key/value echo).
    """
    index = _require_plain_dict(evidence_index, "evidence index is required")
    seen_row_ids: set[str] = set()
    for key, value in index.items():
        if type(key) is not str:
            raise OnlyWhenFindingError("evidence index key must be a string")
        if isinstance(value, ChargeRow):
            raise OnlyWhenFindingError(
                "evidence index values must be EvidenceCitation to bind "
                "source_relpath"
            )
        if not isinstance(value, EvidenceCitation):
            raise OnlyWhenFindingError(
                "evidence index entry has unsupported type"
            )
        # Key must identify its own citation; refuse conflicting identities (F1).
        if key != value.row_id:
            raise OnlyWhenFindingError("evidence index row_id mismatch")
        if value.row_id in seen_row_ids:
            raise OnlyWhenFindingError("duplicate evidence row_id")
        seen_row_ids.add(value.row_id)
    return index


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@_wrap_public_dataclass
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
        # Store the call-local reused validated path so batch builders
        # normalize a shared path once without re-running
        # ``validate_onlywhen_relpath`` (C4).
        object.__setattr__(
            self,
            "source_relpath",
            _normalize_source_relpath_field(self.source_relpath),
        )
        object.__setattr__(
            self, "row_id", _require_row_id(self.row_id, "evidence.row_id")
        )
        object.__setattr__(
            self,
            "merchant_alias",
            _require_evidence_text(
                self.merchant_alias,
                "evidence.merchant_alias",
                max_chars=_MAX_MERCHANT_ALIAS_CHARS,
            ),
        )
        object.__setattr__(
            self, "date", _require_citation_date(self.date, "evidence.date")
        )
        currency_v = _require_currency_code(self.currency, "evidence.currency")
        if currency_v != self.currency:
            object.__setattr__(self, "currency", currency_v)
        object.__setattr__(
            self, "amount", _require_money_amount(self.amount, "evidence.amount")
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_id": self.row_id,
            "amount": _decimal_str(self.amount),
            "currency": self.currency,
            "merchant_alias": self.merchant_alias,
            "date": self.date,
            "source_relpath": self.source_relpath,
        }


@_wrap_public_dataclass
@dataclass(frozen=True)
class CalculationStep:
    """One step in a finding's calculation trace."""

    op: str
    label: str
    amount: Optional[Decimal] = None
    currency: Optional[str] = None
    row_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        op_v = _require_str(
            self.op, "calculation.step.op", max_chars=_MAX_CALC_OP_CHARS
        )
        if op_v not in _KNOWN_CALC_OPS:
            raise OnlyWhenFindingError("calculation.step.op is unknown")
        if type(self.row_ids) is not tuple:
            raise OnlyWhenFindingError("calculation.step.row_ids must be a tuple")
        if len(self.row_ids) > _MAX_ROW_IDS_PER_STEP:
            raise OnlyWhenFindingError(
                f"calculation.step.row_ids exceeds max {_MAX_ROW_IDS_PER_STEP}"
            )
        # Normalize element types before set()/hash so nested wrong types
        # become OnlyWhenFindingError instead of TypeError (B3).
        normalized_ids = tuple(
            _require_row_id(rid, "calculation.step.row_id") for rid in self.row_ids
        )
        if len(normalized_ids) != len(set(normalized_ids)):
            raise OnlyWhenFindingError(
                "calculation.step.row_ids must not contain duplicates"
            )
        if normalized_ids != self.row_ids:
            object.__setattr__(self, "row_ids", normalized_ids)
        if self.amount is not None:
            object.__setattr__(
                self,
                "amount",
                _require_money_amount(self.amount, "calculation.step.amount"),
            )
        # Template-sized bound before per-character work (G3).
        _require_str(
            self.label,
            "calculation.step.label",
            max_chars=_MAX_STEP_LABEL_CHARS,
        )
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


@_wrap_public_dataclass
@dataclass(frozen=True)
class CalculationTrace:
    """Deterministic arithmetic trail for a finding."""

    expression: str
    result_amount: Optional[Decimal]
    result_currency: str
    steps: tuple[CalculationStep, ...]

    def __post_init__(self) -> None:
        if type(self.steps) is not tuple:
            raise OnlyWhenFindingError("calculation.steps must be a tuple")
        if len(self.steps) > _MAX_STEPS:
            raise OnlyWhenFindingError(f"calculation.steps exceeds max {_MAX_STEPS}")
        for index, step in enumerate(self.steps):
            if not isinstance(step, CalculationStep):
                raise OnlyWhenFindingError(
                    f"calculation.steps[{index}] must be a CalculationStep "
                    "instance"
                )
        if self.result_amount is not None:
            object.__setattr__(
                self,
                "result_amount",
                _require_money_amount(
                    self.result_amount, "calculation.result_amount"
                ),
            )
        _require_str(self.expression, "calculation.expression")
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


@_wrap_public_dataclass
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
    amount: Optional[Decimal]
    evidence: tuple[EvidenceCitation, ...]
    calculation: CalculationTrace
    labels: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # Canonicalize currency/amount on every construction path (including
        # dataclasses.replace) so serialize and reload share one digest.
        currency_v = _require_currency_code(self.currency, "currency")
        if currency_v != self.currency:
            object.__setattr__(self, "currency", currency_v)
        if self.amount is not None:
            object.__setattr__(
                self, "amount", _require_money_amount(self.amount, "amount")
            )
        _validate_finding(self)

    def to_dict(self) -> dict[str, Any]:
        """Serialize; re-run the shared validation path."""
        _validate_finding(self)
        return _finding_payload_dict(self)


# ---------------------------------------------------------------------------
# Primitive validators (value-free diagnostics)
# ---------------------------------------------------------------------------


def _decimal_str(value: Decimal) -> str:
    """Fixed two-decimal money wire form; independent of Decimal context (D1)."""
    if type(value) is not Decimal or not value.is_finite():
        raise OnlyWhenFindingError("amount must be a finite decimal")
    sign, digits, exp = value.as_tuple()
    if not isinstance(exp, int):
        raise OnlyWhenFindingError("amount must be a finite decimal")
    coeff = 0
    for digit in digits:
        coeff = coeff * 10 + int(digit)
    # cents = coeff * 10**(exp + 2); must be an exact integer number of cents.
    power = exp + 2
    if power >= 0:
        cents = coeff * (10 ** power)
    else:
        scale = 10 ** (-power)
        if coeff % scale != 0:
            raise OnlyWhenFindingError(
                f"amount must be a multiple of {_CURRENCY_MINOR_QUANTUM} "
                "(no sub-cent)"
            )
        cents = coeff // scale
    whole, frac = divmod(cents, 100)
    if sign:
        return f"-{whole}.{frac:02d}"
    return f"{whole}.{frac:02d}"


def _require_exact_bool(value: Any, label: str) -> bool:
    """Require an exact ``bool`` (refuse truthy non-booleans; B2)."""
    if type(value) is not bool:
        raise OnlyWhenFindingError(f"{label} must be a bool")
    return value


def _require_money_amount(value: Decimal, label: str) -> Decimal:
    """Require a finite, non-negative, cent-aligned Decimal money amount."""
    if type(value) is not Decimal:
        raise OnlyWhenFindingError(f"{label} must be a Decimal")
    if not value.is_finite():
        raise OnlyWhenFindingError(f"{label} must be a finite decimal")
    # Bound coefficient size / positive exponent before quantize (B4/B5).
    # Exponents below -2 still reach the sub-cent / quantize checks below.
    digits, exponent = value.as_tuple().digits, value.as_tuple().exponent
    if len(digits) > _MAX_MONEY_DIGITS:
        raise OnlyWhenFindingError(f"{label} exceeds max money digit count")
    if isinstance(exponent, str) or (
        isinstance(exponent, int) and exponent > 12
    ):
        # Non-int exponents are special values; large positive exponents refuse
        # before expensive quantize on the pure-Python decimal path.
        raise OnlyWhenFindingError(f"{label} exceeds max money exponent range")
    if value.copy_abs() > _MAX_MONEY_AMOUNT:
        raise OnlyWhenFindingError(f"{label} exceeds max money magnitude")
    # Raise outside the handler so __cause__/__context__ stay empty (A3).
    quantize_failed = False
    quantized: Optional[Decimal] = None
    try:
        quantized = value.quantize(_CURRENCY_MINOR_QUANTUM)
    except InvalidOperation:
        quantize_failed = True
    if quantize_failed or quantized is None:
        raise OnlyWhenFindingError("amount cannot be quantized")
    if quantized != value:
        raise OnlyWhenFindingError(
            f"{label} must be a multiple of {_CURRENCY_MINOR_QUANTUM} (no sub-cent)"
        )
    if quantized < 0:
        raise OnlyWhenFindingError(f"{label} must not be negative")
    if quantized == 0 and quantized.is_signed():
        raise OnlyWhenFindingError(f"{label} must not be signed zero")
    if quantized == 0:
        return Decimal("0.00")
    return quantized


def _quantize_money(value: Decimal) -> Decimal:
    return _require_money_amount(value, "amount")


def _require_schema_version(schema_version: int) -> int:
    if type(schema_version) is not int:
        raise OnlyWhenFindingError("schema_version must be an int")
    if schema_version not in SUPPORTED_FINDING_SCHEMA_VERSIONS:
        raise OnlyWhenFindingError("unsupported finding schema_version")
    return schema_version


def _assert_utf8_text(value: str, label: str) -> None:
    """Refuse unpaired surrogates / non-UTF-8 text with a value-free error.

    Within one public call, identical immutable string objects are encoded
    once; later visits reuse the call-local cache (G3).
    """
    cache = _validated_utf8_reuse.get()
    value_id = id(value)
    if cache is not None and value_id in cache:
        return
    encode_failed = False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        encode_failed = True
    if encode_failed:
        raise OnlyWhenFindingError(f"{label} must be well-formed UTF-8 text")
    if cache is not None:
        cache[value_id] = None


def _assert_no_nul(value: str, label: str) -> None:
    """Refuse embedded NUL bytes.

    Named so work-counting tests can profile content scans separately from
    O(1) length checks (I1). Call only after length limits. Within one public
    call, identical immutable string objects are scanned once (J1).
    """
    cache = _validated_nul_reuse.get()
    value_id = id(value)
    if cache is not None and value_id in cache:
        return
    if "\x00" in value:
        raise OnlyWhenFindingError(f"{label} must not contain NUL bytes")
    if cache is not None:
        cache[value_id] = None


def _require_str(
    obj: Any, label: str, *, max_chars: int = _MAX_STRING_CHARS
) -> str:
    if type(obj) is not str:
        raise OnlyWhenFindingError(f"{label} must be a string")
    if not obj:
        raise OnlyWhenFindingError(f"{label} must be a non-empty string")
    # Length before NUL scan / UTF-8 so oversized shared strings refuse in
    # O(1) and cannot force quadratic per-character work (G3).
    if len(obj) > max_chars:
        raise OnlyWhenFindingError(
            f"{label} exceeds max length {max_chars} characters"
        )
    _assert_no_nul(obj, label)
    _assert_utf8_text(obj, label)
    return obj


def _require_decimal(obj: Any, label: str) -> Decimal:
    if type(obj) is Decimal:
        return _require_money_amount(obj, label)
    if type(obj) is str:
        # Bound length and shape before Decimal() so pure-Python conversion
        # cannot go quadratic in string length (B4).
        if len(obj) > _MAX_MONEY_DECIMAL_CHARS:
            raise OnlyWhenFindingError(
                f"{label} decimal string exceeds max {_MAX_MONEY_DECIMAL_CHARS} "
                "characters"
            )
        if not _MONEY_DECIMAL_STRING_RE.fullmatch(obj):
            raise OnlyWhenFindingError(f"{label} is not a valid decimal")
        # Raise outside the handler so __cause__/__context__ stay empty (A3).
        # Pure-Python decimal embeds the rejected literal in InvalidOperation.
        parse_failed = False
        value: Optional[Decimal] = None
        try:
            value = Decimal(obj)
        except InvalidOperation:
            parse_failed = True
        if parse_failed or value is None:
            raise OnlyWhenFindingError(f"{label} is not a valid decimal")
        return _require_money_amount(value, label)
    raise OnlyWhenFindingError(f"{label} must be a Decimal or decimal string")


def _require_optional_decimal(obj: Any, label: str) -> Optional[Decimal]:
    if obj is None:
        return None
    return _require_decimal(obj, label)


def _require_currency_code(obj: Any, label: str = "currency") -> str:
    value = _require_str(obj, label).upper()
    if not _ISO4217_CODE_RE.fullmatch(value):
        raise OnlyWhenFindingError(
            f"{label} must be an ISO 4217 alphabetic code (three A-Z letters)"
        )
    if value not in KNOWN_ISO4217_CODES:
        raise OnlyWhenFindingError(f"unknown {label} code")
    return value


def _parse_iso_calendar_date(value: str) -> Optional[calendar_date]:
    if type(value) is not str or not _ISO_CALENDAR_DATE_RE.fullmatch(value):
        return None
    try:
        return calendar_date.fromisoformat(value)
    except ValueError:
        return None


def _require_citation_date(value: str, label: str) -> str:
    if type(value) is not str:
        raise OnlyWhenFindingError(
            f"{label} must be a real calendar YYYY-MM-DD date"
        )
    # Fixed wire length before regex / calendar work (I1).
    if len(value) != 10:
        raise OnlyWhenFindingError(
            f"{label} must be a real calendar YYYY-MM-DD date"
        )
    reuse = _validated_citation_date_reuse.get()
    value_id = id(value)
    if reuse is not None:
        cached = reuse.get(value_id)
        if cached is not None:
            return cached
    # UTF-8 before regex so unpaired surrogates refuse with the shared
    # encode diagnostic (not a date-format message) and middle-skip encode
    # mutants cannot hide behind the calendar grammar.
    _assert_utf8_text(value, label)
    if not _ISO_CALENDAR_DATE_RE.fullmatch(value):
        raise OnlyWhenFindingError(
            f"{label} must be a real calendar YYYY-MM-DD date"
        )
    if _parse_iso_calendar_date(value) is None:
        raise OnlyWhenFindingError(f"{label} is not a real calendar date")
    if reuse is not None:
        reuse[value_id] = value
    return value


def _date_year_month(date: str) -> Optional[tuple[int, int]]:
    parsed = _parse_iso_calendar_date(date)
    if parsed is None:
        return None
    return parsed.year, parsed.month


def _normalize_source_relpath_field(source_relpath: Any) -> str:
    """Validate a source path without retaining exception context.

    When a public call is active, a call-local reuse map keyed by object
    identity (filled only after real ``validate_onlywhen_relpath`` success)
    lets batch citation construction validate a shared path once (C4/H1).
    On success the caller's own string is returned and cached: the schema
    helper may allocate an equal-but-distinct normalized object, and caching
    that distinct object under content equality made repeated shared inputs
    pay full equal-string compares (H1). The map is discarded when the public
    call returns. No caller-supplied marker can skip validation.
    """
    if type(source_relpath) is not str or not source_relpath:
        raise OnlyWhenFindingError("source_relpath must be a non-empty string")
    reuse = _validated_source_reuse.get()
    if reuse is not None:
        cached = reuse.get(id(source_relpath))
        if cached is not None:
            return cached
    # Length before NUL / UTF-8 so oversized shared paths refuse in O(1) (I1).
    if len(source_relpath) > _MAX_STRING_CHARS:
        raise OnlyWhenFindingError(
            f"source_relpath exceeds max length {_MAX_STRING_CHARS} characters"
        )
    _assert_no_nul(source_relpath, "source_relpath")
    # Reject unpaired surrogates before path/digest work (A1).
    _assert_utf8_text(source_relpath, "source_relpath")
    failed = False
    normalized: Optional[str] = None
    try:
        normalized = validate_onlywhen_relpath(
            source_relpath, label="source_relpath"
        )
    except (OnlyWhenSchemaError, PathEscapeError, TypeError, ValueError):
        failed = True
    if failed or normalized is None:
        raise OnlyWhenFindingError("invalid source_relpath")
    # ``validate_onlywhen_relpath`` only succeeds when the normalized form
    # equals the input, but may still return a distinct string object. Prefer
    # the caller's immutable input so identity-keyed reuse stays O(1) (H1).
    if normalized != source_relpath:
        raise OnlyWhenFindingError("invalid source_relpath")
    if reuse is not None:
        reuse[id(source_relpath)] = source_relpath
    return source_relpath


def _require_row_id(obj: Any, label: str) -> str:
    """Validate a row ID with length-before-scan and call-local identity reuse.

    The row-ID limit (``_MAX_ROW_ID_CHARS``) is enforced before NUL / UTF-8 /
    control-category walks so shared oversized inputs cannot force quadratic
    character work across many step references (I1).
    """
    if type(obj) is not str:
        raise OnlyWhenFindingError(f"{label} must be a string")
    if not obj:
        raise OnlyWhenFindingError(f"{label} must be a non-empty string")
    # O(1) length before any content scan (I1).
    if len(obj) > _MAX_ROW_ID_CHARS:
        raise OnlyWhenFindingError(
            f"{label} exceeds max length {_MAX_ROW_ID_CHARS} characters"
        )
    reuse = _validated_row_id_reuse.get()
    if reuse is not None:
        cached = reuse.get(id(obj))
        if cached is not None:
            return cached
    _assert_no_nul(obj, label)
    _assert_utf8_text(obj, label)
    for ch in obj:
        category = unicodedata.category(ch)
        if category in _EVIDENCE_TEXT_FORBIDDEN_CATEGORIES:
            raise OnlyWhenFindingError(f"{label} contains a control character")
    if reuse is not None:
        reuse[id(obj)] = obj
    return obj


def _require_evidence_text(
    obj: Any, label: str, *, max_chars: int
) -> str:
    """Structural limits only for evidence-row free text (merchant aliases)."""
    if type(obj) is not str:
        raise OnlyWhenFindingError(f"{label} must be a string")
    if not obj:
        raise OnlyWhenFindingError(f"{label} must be a non-empty string")
    # Length before NUL / UTF-8 / category walks (I1).
    if len(obj) > max_chars:
        raise OnlyWhenFindingError(
            f"{label} exceeds max length {max_chars} characters"
        )
    reuse = _validated_evidence_text_reuse.get()
    obj_id = id(obj)
    if reuse is not None:
        cached = reuse.get(obj_id)
        if cached is not None:
            return cached
    _assert_no_nul(obj, label)
    _assert_utf8_text(obj, label)
    for ch in obj:
        category = unicodedata.category(ch)
        if category in _EVIDENCE_TEXT_FORBIDDEN_CATEGORIES:
            raise OnlyWhenFindingError(f"{label} contains a control character")
    if reuse is not None:
        reuse[obj_id] = obj
    return obj


def _assert_unique_citation_row_ids(
    evidence: Sequence[EvidenceCitation],
) -> None:
    seen: set[str] = set()
    for cite in evidence:
        if not isinstance(cite, EvidenceCitation):
            raise OnlyWhenFindingError(
                "unique-citation check requires EvidenceCitation entries"
            )
        if cite.row_id in seen:
            raise OnlyWhenFindingError("duplicate evidence citation row_id")
        seen.add(cite.row_id)


def _bounds_path_label(parts: Sequence[str]) -> str:
    """Join diagnostic path segments only when raising (keeps walk linear).

    List index tokens start with ``[`` and append without a dot so labels stay
    ``finding.evidence[0]`` rather than ``finding.evidence.[0]``.
    """
    if not parts:
        return "finding"
    label = parts[0]
    for part in parts[1:]:
        if part.startswith("["):
            label = f"{label}{part}"
        else:
            label = f"{label}.{part}"
    return label


# Closed field-name sets for deserialize bounds / unknown-field rejection.
# Path labels in bounds errors may only use these fixed names (never raw keys).
_FINDING_ALLOWED_KEYS = frozenset(
    {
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
)
_EVIDENCE_ALLOWED_KEYS = frozenset(
    {
        "row_id",
        "amount",
        "currency",
        "merchant_alias",
        "date",
        "source_relpath",
    }
)
_CALC_ALLOWED_KEYS = frozenset(
    {
        "expression",
        "result_amount",
        "result_currency",
        "steps",
    }
)
_STEP_ALLOWED_KEYS = frozenset(
    {
        "op",
        "label",
        "amount",
        "currency",
        "row_ids",
    }
)
_BOUNDS_UNKNOWN_FIELD = "<unknown>"


def _assert_finding_mapping_bounds(obj: Mapping[str, Any]) -> None:
    if type(obj) is not dict:
        raise OnlyWhenFindingError("finding bounds check requires an object")
    # Shared containers are walked once so cost stays linear in distinct
    # objects (E4). Field-specific limits still apply on the first visit.
    visited: set[int] = set()

    def _walk(
        node: Any,
        *,
        path: list[str],
        depth: int,
        list_limit: int,
        allowed_keys: Optional[frozenset[str]],
    ) -> None:
        # Fixed depth cap: refuse before RecursionError / quadratic path work.
        if depth > _MAX_BOUNDS_DEPTH:
            raise OnlyWhenFindingError("finding nesting exceeds max depth")
        if type(node) is str:
            # Build the diagnostic label only when refusing (linear walk).
            if len(node) > _MAX_STRING_CHARS:
                raise OnlyWhenFindingError(
                    f"{_bounds_path_label(path)} exceeds max length "
                    f"{_MAX_STRING_CHARS} characters"
                )
            return
        if type(node) is dict:
            node_id = id(node)
            if node_id in visited:
                return
            visited.add(node_id)
            for key, value in node.items():
                known = (
                    type(key) is str
                    and allowed_keys is not None
                    and key in allowed_keys
                )
                if type(key) is str:
                    # Key-length diagnostics use a fixed ".key" suffix only.
                    if len(key) > _MAX_STRING_CHARS:
                        raise OnlyWhenFindingError(
                            f"{_bounds_path_label(path)}.key exceeds max "
                            f"length {_MAX_STRING_CHARS} characters"
                        )
                    child_segment = key if known else _BOUNDS_UNKNOWN_FIELD
                else:
                    child_segment = _BOUNDS_UNKNOWN_FIELD
                child_limit = list_limit
                child_allowed: Optional[frozenset[str]] = None
                if known:
                    if key == "labels":
                        child_limit = _MAX_LABELS
                    elif key == "evidence":
                        child_limit = _MAX_EVIDENCE
                        child_allowed = _EVIDENCE_ALLOWED_KEYS
                    elif key == "steps":
                        child_limit = _MAX_STEPS
                        child_allowed = _STEP_ALLOWED_KEYS
                    elif key == "row_ids":
                        child_limit = _MAX_ROW_IDS_PER_STEP
                    elif key == "calculation":
                        child_allowed = _CALC_ALLOWED_KEYS
                path.append(child_segment)
                try:
                    _walk(
                        value,
                        path=path,
                        depth=depth + 1,
                        list_limit=child_limit,
                        allowed_keys=child_allowed,
                    )
                finally:
                    path.pop()
            return
        if type(node) is list:
            node_id = id(node)
            if node_id in visited:
                return
            visited.add(node_id)
            if len(node) > list_limit:
                raise OnlyWhenFindingError(
                    f"{_bounds_path_label(path)} exceeds max {list_limit}"
                )
            for index, item in enumerate(node):
                # Fixed segment token keeps path length O(depth), not O(n*depth).
                path.append(f"[{index}]")
                try:
                    _walk(
                        item,
                        path=path,
                        depth=depth + 1,
                        list_limit=_MAX_GENERIC_LIST,
                        allowed_keys=allowed_keys,
                    )
                finally:
                    path.pop()
            return

    _walk(
        obj,
        path=["finding"],
        depth=0,
        list_limit=_MAX_GENERIC_LIST,
        allowed_keys=_FINDING_ALLOWED_KEYS,
    )


def _reject_unknown(
    obj: Mapping[str, Any], allowed: frozenset[str], label: str
) -> None:
    # Linear scan; do not sort (avoids mixed-type key TypeError and O(n log n)).
    # Exact ``str`` keys only — refuse str subclasses that compare equal (D3).
    for key in obj:
        if type(key) is not str or key not in allowed:
            raise OnlyWhenFindingError(f"{label} contains unknown field(s)")


# ---------------------------------------------------------------------------
# Policy: kind / certainty / labels / certainty wording
# ---------------------------------------------------------------------------


def _policy_required_labels(
    *, kind: str, certainty: str, amount: Optional[Decimal]
) -> tuple[str, ...]:
    """Exact label tuple required for a kind/certainty/amount combination."""
    if kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
        if certainty != CERTAINTY_UNCERTAIN_MERCHANT_MATCH:
            raise OnlyWhenFindingError(
                "uncertain_merchant_match findings require matching certainty"
            )
        return (LABEL_UNCERTAIN_MERCHANT_MATCH,)
    if certainty == CERTAINTY_UNCERTAIN_MERCHANT_MATCH:
        raise OnlyWhenFindingError(
            "uncertain_merchant_match certainty requires matching kind"
        )
    if kind not in (
        FINDING_KIND_MONTHLY_TOTAL,
        FINDING_KIND_MERCHANT_OBSERVATION,
    ):
        raise OnlyWhenFindingError("finding policy unknown finding kind")
    if certainty == CERTAINTY_OBSERVED:
        if amount is None:
            return (LABEL_OBSERVATION, LABEL_CITED_ROWS)
        return (LABEL_OBSERVATION,)
    if certainty == CERTAINTY_ESTIMATE:
        if amount is None:
            return (LABEL_ESTIMATE, LABEL_CITED_ROWS)
        return (LABEL_ESTIMATE,)
    raise OnlyWhenFindingError("finding policy unknown certainty")


def _assert_kind_certainty_labels(
    *,
    kind: str,
    certainty: str,
    labels: Sequence[str],
    amount: Optional[Decimal],
) -> None:
    expected = _policy_required_labels(kind=kind, certainty=certainty, amount=amount)
    if tuple(labels) != expected:
        raise OnlyWhenFindingError(
            "kind, certainty, and labels disagree with the finding policy"
        )


def _certainty_total_word(certainty: str) -> str:
    if certainty == CERTAINTY_ESTIMATE:
        return "Estimated"
    if certainty == CERTAINTY_OBSERVED:
        return "Observed"
    raise OnlyWhenFindingError("certainty does not support amount-bearing totals")


def _certainty_suffix(certainty: str) -> str:
    if certainty == CERTAINTY_ESTIMATE:
        return _SUFFIX_ESTIMATE
    if certainty == CERTAINTY_OBSERVED:
        return _SUFFIX_OBSERVATION
    raise OnlyWhenFindingError("certainty does not support amount-bearing suffixes")


# ---------------------------------------------------------------------------
# Digest finding IDs
# ---------------------------------------------------------------------------


def _finding_digest_payload(finding: Finding) -> dict[str, Any]:
    """Typed content hashed into the finding id (excludes finding_id itself)."""
    return {
        "domain": _FINDING_ID_DOMAIN,
        "schema_version": finding.schema_version,
        "kind": finding.kind,
        "certainty": finding.certainty,
        "title": finding.title,
        "summary": finding.summary,
        "currency": finding.currency,
        "amount": None if finding.amount is None else _decimal_str(finding.amount),
        "labels": list(finding.labels),
        "evidence": [cite.to_dict() for cite in finding.evidence],
        "calculation": {
            "expression": finding.calculation.expression,
            "result_amount": (
                None
                if finding.calculation.result_amount is None
                else _decimal_str(finding.calculation.result_amount)
            ),
            "result_currency": finding.calculation.result_currency,
            "steps": [
                {
                    "op": step.op,
                    "label": step.label,
                    "amount": (
                        None if step.amount is None else _decimal_str(step.amount)
                    ),
                    "currency": step.currency,
                    "row_ids": list(step.row_ids),
                }
                for step in finding.calculation.steps
            ],
        },
    }


@_public_api
def compute_finding_id(finding: Finding) -> str:
    """Deterministic ``finding-<sha256>`` from the finding's typed content."""
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("compute_finding_id requires a Finding")
    # Defense in depth (A1): never let UnicodeEncodeError expose the payload.
    encode_failed = False
    digest: Optional[str] = None
    try:
        digest = sha256_bytes(
            canonical_json_bytes(_finding_digest_payload(finding))
        )
    except UnicodeEncodeError:
        encode_failed = True
    if encode_failed or digest is None:
        raise OnlyWhenFindingError(
            "finding digest payload must be well-formed UTF-8 text"
        )
    return f"{_FINDING_ID_PREFIX}{digest}"


def _require_finding_id_format(obj: Any, label: str = "finding_id") -> str:
    value = _require_str(obj, label)
    if not _FINDING_ID_RE.fullmatch(value):
        raise OnlyWhenFindingError(
            f"{label} must be a system-generated finding digest id"
        )
    return value


def _assert_finding_id_matches(finding: Finding) -> None:
    expected = compute_finding_id(finding)
    if finding.finding_id != expected:
        raise OnlyWhenFindingError("finding_id does not match typed content digest")


# ---------------------------------------------------------------------------
# Arithmetic invariant
# ---------------------------------------------------------------------------


def _assert_finding_arithmetic_invariant(
    finding: Finding,
    *,
    cited_amounts: Optional[Sequence[Decimal]] = None,
    cited_currencies: Optional[Sequence[str]] = None,
) -> None:
    """Structural amount/currency invariant (construct / replace / bind)."""
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("arithmetic invariant requires a Finding")
    evidence = finding.evidence
    calculation = finding.calculation
    if cited_amounts is None:
        amounts = tuple(cite.amount for cite in evidence)
    else:
        if len(cited_amounts) != len(evidence):
            raise OnlyWhenFindingError(
                "cited_amounts length must match evidence citations"
            )
        amounts = tuple(_require_money_amount(a, "cited_amount") for a in cited_amounts)
    if cited_currencies is None:
        currencies = tuple(cite.currency.upper() for cite in evidence)
    else:
        if len(cited_currencies) != len(evidence):
            raise OnlyWhenFindingError(
                "cited_currencies length must match evidence citations"
            )
        currencies = tuple(c.upper() for c in cited_currencies)

    expected_ccy = finding.currency.upper()
    if calculation.result_currency.upper() != expected_ccy:
        raise OnlyWhenFindingError(
            "calculation.result_currency must match finding.currency"
        )
    for index, ccy in enumerate(currencies):
        if ccy != expected_ccy:
            raise OnlyWhenFindingError(
                f"evidence[{index}] currency must match finding.currency"
            )
    for index, step in enumerate(calculation.steps):
        if step.currency is not None and step.currency.upper() != expected_ccy:
            raise OnlyWhenFindingError(
                f"calculation.steps[{index}].currency must match finding.currency"
            )

    addend_steps = [s for s in calculation.steps if s.op == _CALC_OP_ADDEND]
    sum_steps = [s for s in calculation.steps if s.op == _CALC_OP_SUM]
    evidence_by_id = {
        cite.row_id: (cite, amounts[i]) for i, cite in enumerate(evidence)
    }
    cited_row_id_set = {cite.row_id for cite in evidence}
    cited_sum = sum(amounts, Decimal("0.00"))

    total_row_id_refs = 0
    for index, step in enumerate(calculation.steps):
        total_row_id_refs += len(step.row_ids)
        if total_row_id_refs > _MAX_TOTAL_STEP_ROW_ID_REFS:
            raise OnlyWhenFindingError(
                "calculation steps exceed max total row_id references"
            )
        for rid in step.row_ids:
            if rid not in cited_row_id_set:
                raise OnlyWhenFindingError(
                    f"calculation.steps[{index}] cites a row_id not present "
                    "in evidence"
                )

    # Membership via quantized decimal strings avoids Decimal hash-collision
    # quadratic equality work on colliding numeric hashes (B5).
    allowed_note_amount_keys = {_decimal_str(a) for a in amounts}
    if finding.amount is not None:
        allowed_note_amount_keys.add(_decimal_str(finding.amount))
    if calculation.result_amount is not None:
        allowed_note_amount_keys.add(_decimal_str(calculation.result_amount))
    for index, step in enumerate(calculation.steps):
        if step.op != _CALC_OP_NOTE:
            continue
        if step.amount is None:
            continue
        if step.row_ids:
            note_sum = sum(
                (evidence_by_id[rid][1] for rid in step.row_ids),
                Decimal("0.00"),
            )
            if step.amount != _quantize_money(note_sum):
                raise OnlyWhenFindingError(
                    f"calculation.steps[{index}] note amount must equal the "
                    "sum of its cited row amounts"
                )
            continue
        if _decimal_str(step.amount) not in allowed_note_amount_keys:
            raise OnlyWhenFindingError(
                f"calculation.steps[{index}] note amount must be None or "
                "equal finding.amount, result_amount, or a cited evidence amount"
            )

    addend_sum = Decimal("0.00")
    if addend_steps:
        addend_ids: list[str] = []
        for step in addend_steps:
            if len(step.row_ids) != 1:
                raise OnlyWhenFindingError(
                    "each calculation addend step must cite exactly one row_id"
                )
            rid = step.row_ids[0]
            addend_ids.append(rid)
            if step.amount is None:
                raise OnlyWhenFindingError(
                    "each calculation addend step must carry an amount"
                )
            bound = evidence_by_id.get(rid)
            if bound is None:
                raise OnlyWhenFindingError(
                    "calculation addend cites a row_id not present in evidence"
                )
            _cite, expected_amount = bound
            if step.amount != expected_amount:
                raise OnlyWhenFindingError(
                    "calculation addend amount must equal cited evidence amount"
                )
            addend_sum += step.amount
        if len(addend_ids) != len(set(addend_ids)):
            raise OnlyWhenFindingError(
                "calculation addends reuse a row_id more than once"
            )
        # Unique addend IDs + unique citation IDs: set equality is a 1:1 match.
        if set(addend_ids) != cited_row_id_set:
            raise OnlyWhenFindingError(
                "calculation addend row_ids must be a 1:1 multiset match "
                "with evidence citations"
            )

    def _assert_target(target: Decimal, *, label: str) -> None:
        if target != cited_sum:
            raise OnlyWhenFindingError(
                f"{label} must equal the sum of cited evidence amounts"
            )
        if addend_steps and target != addend_sum:
            raise OnlyWhenFindingError(
                f"{label} must equal the sum of addend amounts"
            )
        for index, step in enumerate(calculation.steps):
            if step.op != _CALC_OP_SUM:
                continue
            if step.amount is not None and step.amount != target:
                raise OnlyWhenFindingError(
                    f"calculation.steps[{index}] sum amount must equal {label}"
                )
            if step.row_ids and step.amount is not None:
                unique_ids = tuple(dict.fromkeys(step.row_ids))
                cited_step_sum = sum(
                    (evidence_by_id[rid][1] for rid in unique_ids),
                    Decimal("0.00"),
                )
                if step.amount != _quantize_money(cited_step_sum):
                    raise OnlyWhenFindingError(
                        f"calculation.steps[{index}] sum amount must equal "
                        "the sum of its cited row amounts"
                    )

    if finding.amount is not None:
        if calculation.result_amount is None:
            raise OnlyWhenFindingError(
                "finding.amount requires calculation.result_amount"
            )
        if finding.amount != calculation.result_amount:
            raise OnlyWhenFindingError(
                "finding.amount must equal calculation.result_amount"
            )
        _assert_target(finding.amount, label="finding.amount")
        if not addend_steps and not sum_steps:
            if len(evidence) != 1:
                raise OnlyWhenFindingError(
                    "note-only findings with an amount must cite exactly "
                    "one evidence row"
                )
        return

    if calculation.result_amount is not None:
        _assert_target(
            calculation.result_amount, label="calculation.result_amount"
        )
    elif sum_steps:
        for index, step in enumerate(calculation.steps):
            if step.op != _CALC_OP_SUM:
                continue
            if step.amount is not None and step.amount != cited_sum:
                raise OnlyWhenFindingError(
                    f"calculation.steps[{index}] sum amount must equal "
                    "the sum of cited evidence amounts"
                )
            if step.row_ids and step.amount is not None:
                unique_ids = tuple(dict.fromkeys(step.row_ids))
                cited_step_sum = sum(
                    (evidence_by_id[rid][1] for rid in unique_ids),
                    Decimal("0.00"),
                )
                if step.amount != _quantize_money(cited_step_sum):
                    raise OnlyWhenFindingError(
                        f"calculation.steps[{index}] sum amount must equal "
                        "the sum of its cited row amounts for an amount-less "
                        "finding"
                    )


def _assert_monthly_total_shared_year_month(finding: Finding) -> None:
    if finding.kind != FINDING_KIND_MONTHLY_TOTAL:
        return
    year_months: list[tuple[int, int]] = []
    for cite in finding.evidence:
        ym = _date_year_month(cite.date)
        if ym is None:
            raise OnlyWhenFindingError(
                "monthly_total evidence dates must be real calendar YYYY-MM-DD"
            )
        year_months.append(ym)
    if len(set(year_months)) != 1:
        raise OnlyWhenFindingError(
            "monthly_total evidence must share one calendar year-month"
        )


# ---------------------------------------------------------------------------
# Template renderers (merchant-free)
# ---------------------------------------------------------------------------


def _format_summary_money(amount: Decimal, currency: str) -> str:
    code = currency.upper()
    body = _decimal_str(_quantize_money(amount))
    symbol = _SUMMARY_CURRENCY_CODE_TO_SYMBOL.get(code)
    if symbol is not None:
        return f"{symbol}{body}"
    return body


def _summary_evidence_currency(evidence: Sequence[EvidenceCitation]) -> str:
    if not evidence:
        raise OnlyWhenFindingError("claim templates require cited evidence")
    currency = evidence[0].currency.upper()
    if any(cite.currency.upper() != currency for cite in evidence):
        raise OnlyWhenFindingError(
            "claim templates require a single evidence currency"
        )
    return currency


def _summary_evidence_total(evidence: Sequence[EvidenceCitation]) -> Decimal:
    total = Decimal("0.00")
    for cite in evidence:
        total += _quantize_money(cite.amount)
    return _quantize_money(total)


def _summary_charge_count_noun(count: int) -> str:
    return "charge" if count == 1 else "charges"


def _summary_count_word(count: int) -> str:
    return _SUMMARY_COUNT_WORDS.get(count, str(count))


def _summary_cited_rows_noun_phrase(count: int) -> str:
    word = _summary_count_word(count)
    if count == 1:
        return f"{word} cited statement row"
    return f"{word} cited statement rows"


def _require_evidence_sequence(
    evidence: Sequence[EvidenceCitation], *, label: str
) -> tuple[EvidenceCitation, ...]:
    """Require a non-empty evidence sequence with finding-grade citation rules."""
    _require_exact_tuple_or_list(
        evidence, f"{label} require a citation sequence"
    )
    if not evidence:
        raise OnlyWhenFindingError(f"{label} require cited evidence")
    if len(evidence) > _MAX_EVIDENCE:
        raise OnlyWhenFindingError(
            f"{label} evidence exceeds max {_MAX_EVIDENCE}"
        )
    cites = tuple(evidence)
    for cite in cites:
        if not isinstance(cite, EvidenceCitation):
            raise OnlyWhenFindingError(
                "template evidence entries must be EvidenceCitation"
            )
    # Same uniqueness rule as complete findings (A4).
    _assert_unique_citation_row_ids(cites)
    return cites


def _summary_shared_month_name(evidence: Sequence[EvidenceCitation]) -> str:
    months: list[tuple[int, int]] = []
    for cite in evidence:
        parsed = _parse_iso_calendar_date(cite.date)
        if parsed is None:
            raise OnlyWhenFindingError(
                "monthly templates require ISO calendar evidence dates"
            )
        months.append((parsed.year, parsed.month))
    if len(set(months)) != 1:
        raise OnlyWhenFindingError(
            "monthly templates require one shared evidence year-month"
        )
    return _ENGLISH_MONTH_NAMES[months[0][1]]


def _top_evidence_row_number(evidence: Sequence[EvidenceCitation]) -> int:
    """1-based evidence index of the largest cited amount; earliest wins ties."""
    best_index = 0
    best_total = _quantize_money(evidence[0].amount)
    for index, cite in enumerate(evidence[1:], start=1):
        amount = _quantize_money(cite.amount)
        if amount > best_total:
            best_index = index
            best_total = amount
    return best_index + 1


@_public_api
def render_finding_summary(
    kind: str,
    evidence: Sequence[EvidenceCitation],
    *,
    certainty: str = CERTAINTY_OBSERVED,
) -> str:
    """Render one closed summary template from typed evidence values only."""
    kind_v = _require_str(kind, "summary_template_kind")
    if kind_v not in KNOWN_SUMMARY_TEMPLATE_KINDS:
        raise OnlyWhenFindingError("unknown summary template kind")
    certainty_v = _require_str(certainty, "certainty")
    if certainty_v not in KNOWN_CERTAINTIES:
        raise OnlyWhenFindingError("summary template unknown certainty")
    cites = _require_evidence_sequence(evidence, label="summary templates")
    count = len(cites)
    rows_phrase = _summary_cited_rows_noun_phrase(count)

    if kind_v == SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH:
        return (
            f"The merchant match across {rows_phrase} is uncertain. "
            "Not a cancellable subscription claim."
        )
    if kind_v == SUMMARY_TEMPLATE_CITED_ROWS_NOTE:
        if certainty_v == CERTAINTY_ESTIMATE:
            return (
                f"Estimate of {rows_phrase}. {_SUFFIX_ESTIMATE}"
            )
        return f"Cited {rows_phrase}. {_SUFFIX_OBSERVATION}"

    if certainty_v == CERTAINTY_UNCERTAIN_MERCHANT_MATCH:
        raise OnlyWhenFindingError(
            "uncertain certainty cannot use amount-bearing summary templates"
        )
    total_word = _certainty_total_word(certainty_v)
    suffix = _certainty_suffix(certainty_v)
    currency = _summary_evidence_currency(cites)
    total = _summary_evidence_total(cites)
    total_money = _format_summary_money(total, currency)
    count_noun = _summary_charge_count_noun(count)

    if kind_v == SUMMARY_TEMPLATE_TOTAL_ONLY:
        return f"{total_word} total {total_money}. {suffix}"
    if kind_v == SUMMARY_TEMPLATE_TOTAL_WITH_COUNT:
        return (
            f"{total_word} total {total_money} across {count} {count_noun}. "
            f"{suffix}"
        )
    if kind_v == SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP:
        top_n = _top_evidence_row_number(cites)
        return (
            f"{total_word} total {total_money} across {count} {count_noun}; "
            f"top evidence row {top_n}. {suffix}"
        )
    if kind_v == SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN:
        parts = [
            f"Evidence row {index}: "
            f"{_format_summary_money(cite.amount, currency)}"
            for index, cite in enumerate(cites, start=1)
        ]
        if len(parts) == 1:
            body = f"{parts[0]}."
        else:
            body = "; ".join(parts) + "."
        return f"{body} {suffix}"
    if kind_v == SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION:
        month = _summary_shared_month_name(cites)
        addends = " + ".join(
            _format_summary_money(cite.amount, currency) for cite in cites
        )
        return (
            f"{total_word} {month} total from {rows_phrase} "
            f"({addends} = {total_money}). {suffix}"
        )
    raise OnlyWhenFindingError("unhandled summary template kind")


@_public_api
def allowed_finding_summaries(finding: Finding) -> frozenset[str]:
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("allowed_finding_summaries requires a Finding")
    evidence = finding.evidence
    certainty = finding.certainty
    allowed: set[str] = set()
    if finding.kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
        allowed.add(
            render_finding_summary(
                SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH,
                evidence,
                certainty=certainty,
            )
        )
        return frozenset(allowed)
    if finding.amount is None:
        allowed.add(
            render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                evidence,
                certainty=certainty,
            )
        )
        return frozenset(allowed)
    for kind in (
        SUMMARY_TEMPLATE_TOTAL_ONLY,
        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT,
        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP,
        SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN,
        SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
    ):
        allowed.add(
            render_finding_summary(kind, evidence, certainty=certainty)
        )
    try:
        allowed.add(
            render_finding_summary(
                SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
                evidence,
                certainty=certainty,
            )
        )
    except OnlyWhenFindingError:
        pass
    return frozenset(allowed)


def _assert_summary_is_allowed_template(finding: Finding) -> None:
    if finding.summary not in allowed_finding_summaries(finding):
        raise OnlyWhenFindingError("summary is not an allowed finding template")


@_public_api
def render_finding_title(
    kind: str, evidence: Sequence[EvidenceCitation]
) -> str:
    """Render one closed title template (no merchant free text)."""
    kind_v = _require_str(kind, "title_template_kind")
    if kind_v not in KNOWN_TITLE_TEMPLATE_KINDS:
        raise OnlyWhenFindingError("unknown title template kind")
    cites = _require_evidence_sequence(evidence, label="title templates")
    if kind_v == TITLE_TEMPLATE_MONTHLY_OBSERVED:
        month = _summary_shared_month_name(cites)
        return f"{month} observed total"
    if kind_v == TITLE_TEMPLATE_OBSERVED_TOTAL:
        return "Observed total"
    if kind_v == TITLE_TEMPLATE_MONTHLY_ESTIMATED:
        month = _summary_shared_month_name(cites)
        return f"{month} estimated total"
    if kind_v == TITLE_TEMPLATE_ESTIMATED_TOTAL:
        return "Estimated total"
    if kind_v == TITLE_TEMPLATE_CITED_ROWS:
        return "Cited statement rows"
    if kind_v == TITLE_TEMPLATE_UNCERTAIN_MATCH:
        return "Possible merchant match"
    if kind_v == TITLE_TEMPLATE_MERCHANT_OBSERVATION:
        return "Merchant observation"
    raise OnlyWhenFindingError("unhandled title template kind")


@_public_api
def allowed_finding_titles(finding: Finding) -> frozenset[str]:
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("allowed_finding_titles requires a Finding")
    evidence = finding.evidence
    allowed: set[str] = set()
    if finding.kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
        allowed.add(
            render_finding_title(TITLE_TEMPLATE_UNCERTAIN_MATCH, evidence)
        )
        return frozenset(allowed)
    if finding.kind == FINDING_KIND_MERCHANT_OBSERVATION:
        if finding.amount is None:
            allowed.add(
                render_finding_title(TITLE_TEMPLATE_CITED_ROWS, evidence)
            )
        elif finding.certainty == CERTAINTY_ESTIMATE:
            allowed.add(
                render_finding_title(TITLE_TEMPLATE_ESTIMATED_TOTAL, evidence)
            )
        else:
            allowed.add(
                render_finding_title(TITLE_TEMPLATE_MERCHANT_OBSERVATION, evidence)
            )
            allowed.add(
                render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, evidence)
            )
        return frozenset(allowed)
    if finding.certainty == CERTAINTY_ESTIMATE:
        if finding.amount is None:
            allowed.add(
                render_finding_title(TITLE_TEMPLATE_CITED_ROWS, evidence)
            )
            return frozenset(allowed)
        allowed.add(
            render_finding_title(TITLE_TEMPLATE_ESTIMATED_TOTAL, evidence)
        )
        try:
            allowed.add(
                render_finding_title(TITLE_TEMPLATE_MONTHLY_ESTIMATED, evidence)
            )
        except OnlyWhenFindingError:
            pass
        return frozenset(allowed)
    if finding.amount is None:
        allowed.add(render_finding_title(TITLE_TEMPLATE_CITED_ROWS, evidence))
        return frozenset(allowed)
    allowed.add(render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, evidence))
    try:
        allowed.add(
            render_finding_title(TITLE_TEMPLATE_MONTHLY_OBSERVED, evidence)
        )
    except OnlyWhenFindingError:
        pass
    return frozenset(allowed)


def _assert_title_is_allowed_template(finding: Finding) -> None:
    if finding.title not in allowed_finding_titles(finding):
        raise OnlyWhenFindingError("title is not an allowed finding template")


@_public_api
def render_finding_expression(
    evidence: Sequence[EvidenceCitation],
    *,
    amount: Optional[Decimal],
) -> str:
    cites = _require_evidence_sequence(evidence, label="expression templates")
    if amount is None:
        return "cited rows"
    currency = _summary_evidence_currency(cites)
    total = _quantize_money(amount)
    cited_total = _summary_evidence_total(cites)
    if total != cited_total:
        raise OnlyWhenFindingError(
            "expression total must equal the sum of cited evidence amounts"
        )
    addends = " + ".join(
        _format_summary_money(cite.amount, currency) for cite in cites
    )
    total_money = _format_summary_money(total, currency)
    return f"{addends} = {total_money}"


@_public_api
def allowed_finding_expression(finding: Finding) -> str:
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("allowed_finding_expression requires a Finding")
    return render_finding_expression(finding.evidence, amount=finding.amount)


def _assert_expression_is_allowed_template(finding: Finding) -> None:
    if finding.calculation.expression != allowed_finding_expression(finding):
        raise OnlyWhenFindingError(
            "calculation.expression is not an allowed finding template"
        )


# Cap digits before int() so conversion stays O(1) vs evidence max (A6).
_NOTE_ROW_LABEL_RE = re.compile(
    r"^Evidence row ([1-9][0-9]{0," + str(_MAX_ROW_NUMBER_DIGITS - 1) + r"})$"
)


def _require_positive_row_number(row_number: Any, *, label: str) -> int:
    # Exact int only — bool is a subclass of int and must refuse (C1).
    if type(row_number) is not int:
        raise OnlyWhenFindingError(label)
    if row_number < 1:
        raise OnlyWhenFindingError(label)
    # Public renderers must not accept row numbers above the evidence max (A4).
    if row_number > _MAX_EVIDENCE:
        raise OnlyWhenFindingError(label)
    return row_number


@_public_api
def render_addend_step_label(
    cite: EvidenceCitation, *, row_number: int
) -> str:
    """``Evidence row {n} on {date}`` — date is typed; merchant is not rendered."""
    if not isinstance(cite, EvidenceCitation):
        raise OnlyWhenFindingError("addend step label requires a citation")
    _require_positive_row_number(
        row_number, label="evidence row number must be a positive int"
    )
    return f"Evidence row {row_number} on {cite.date}"


@_public_api
def render_sum_step_label(
    evidence: Sequence[EvidenceCitation],
    *,
    certainty: str = CERTAINTY_OBSERVED,
) -> str:
    cites = _require_evidence_sequence(evidence, label="sum step labels")
    certainty_v = _require_str(certainty, "certainty")
    if certainty_v not in KNOWN_CERTAINTIES:
        raise OnlyWhenFindingError("sum step label unknown certainty")
    estimated = certainty_v == CERTAINTY_ESTIMATE
    try:
        month = _summary_shared_month_name(cites)
    except OnlyWhenFindingError:
        return "Estimated total" if estimated else "Observed total"
    if estimated:
        return f"{month} estimated total"
    return f"{month} observed total"


@_public_api
def render_note_step_label(row_number: int) -> str:
    _require_positive_row_number(
        row_number, label="note step row number must be a positive int"
    )
    return f"Evidence row {row_number}"


def _evidence_index_maps(
    evidence: Sequence[EvidenceCitation],
) -> tuple[dict[str, int], dict[str, EvidenceCitation]]:
    """Build O(rows) lookup maps once for step-label template checks."""
    index_by_id = {
        cite.row_id: index for index, cite in enumerate(evidence, start=1)
    }
    evidence_by_id = {cite.row_id: cite for cite in evidence}
    return index_by_id, evidence_by_id


def _note_step_label_is_allowed(
    finding: Finding,
    step: CalculationStep,
    index_by_id: Mapping[str, int],
    evidence_by_id: Mapping[str, EvidenceCitation],
) -> bool:
    """Validate a note label in O(1) against the named row (no candidate fan-out)."""
    if (
        finding.kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH
        and step.label == STEP_LABEL_UNCERTAIN_MERCHANT_MATCH
    ):
        return True
    match = _NOTE_ROW_LABEL_RE.fullmatch(step.label)
    if match is None:
        return False
    row_number = int(match.group(1))
    if row_number > len(finding.evidence):
        return False
    if step.label != render_note_step_label(row_number):
        return False
    cite = finding.evidence[row_number - 1]
    if index_by_id.get(cite.row_id) != row_number:
        return False
    if step.row_ids and cite.row_id not in step.row_ids:
        return False
    if step.row_ids:
        for rid in step.row_ids:
            if rid not in evidence_by_id:
                return False
    if step.amount is not None and cite.amount != step.amount:
        return False
    return True


def _discover_allowed_step_labels(
    finding: Finding,
    step: CalculationStep,
    index_by_id: Mapping[str, int],
    evidence_by_id: Mapping[str, EvidenceCitation],
) -> frozenset[str]:
    """Enumerate allowed labels for one step (public discovery; O(rows) worst)."""
    if step.op == _CALC_OP_ADDEND:
        if len(step.row_ids) != 1:
            raise OnlyWhenFindingError(
                "addend step label discovery requires exactly one cited row_id"
            )
        cite = evidence_by_id.get(step.row_ids[0])
        if cite is None:
            raise OnlyWhenFindingError(
                "addend step label discovery cites an unknown evidence row"
            )
        row_number = index_by_id[cite.row_id]
        return frozenset({render_addend_step_label(cite, row_number=row_number)})
    if step.op == _CALC_OP_SUM:
        return frozenset(
            {
                render_sum_step_label(
                    finding.evidence, certainty=finding.certainty
                )
            }
        )
    if step.op == _CALC_OP_NOTE:
        allowed: set[str] = set()
        if finding.kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
            allowed.add(STEP_LABEL_UNCERTAIN_MERCHANT_MATCH)
        if step.amount is not None:
            if step.row_ids:
                candidates = (
                    evidence_by_id[rid]
                    for rid in step.row_ids
                    if rid in evidence_by_id
                )
            else:
                candidates = iter(finding.evidence)
            for cite in candidates:
                if cite.amount != step.amount:
                    continue
                row_number = index_by_id.get(cite.row_id)
                if row_number is not None:
                    allowed.add(render_note_step_label(row_number))
        elif step.row_ids:
            for rid in step.row_ids:
                row_number = index_by_id.get(rid)
                if row_number is not None:
                    allowed.add(render_note_step_label(row_number))
        else:
            for row_number in range(1, len(finding.evidence) + 1):
                allowed.add(render_note_step_label(row_number))
        return frozenset(allowed)
    raise OnlyWhenFindingError(
        "step label discovery does not support this calculation op"
    )


@_public_api
def allowed_step_labels_for_step(
    finding: Finding, step: CalculationStep
) -> frozenset[str]:
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("allowed_step_labels_for_step requires a Finding")
    if not isinstance(step, CalculationStep):
        raise OnlyWhenFindingError("step must be a CalculationStep")
    index_by_id, evidence_by_id = _evidence_index_maps(finding.evidence)
    return _discover_allowed_step_labels(
        finding, step, index_by_id, evidence_by_id
    )


def _assert_step_labels_are_allowed_templates(finding: Finding) -> None:
    # Linear validation: maps once, sum label once, note labels O(1) each.
    index_by_id, evidence_by_id = _evidence_index_maps(finding.evidence)
    sum_label: Optional[str] = None
    for index, step in enumerate(finding.calculation.steps):
        if not isinstance(step, CalculationStep):
            raise OnlyWhenFindingError(
                f"step label validation calculation.steps[{index}] must be a "
                "CalculationStep"
            )
        if step.op == _CALC_OP_SUM:
            if sum_label is None:
                sum_label = render_sum_step_label(
                    finding.evidence, certainty=finding.certainty
                )
            ok = step.label == sum_label
        elif step.op == _CALC_OP_NOTE:
            ok = _note_step_label_is_allowed(
                finding, step, index_by_id, evidence_by_id
            )
        elif step.op == _CALC_OP_ADDEND:
            if len(step.row_ids) != 1:
                raise OnlyWhenFindingError(
                    "addend step label validation requires exactly one "
                    "cited row_id"
                )
            cite = evidence_by_id.get(step.row_ids[0])
            if cite is None:
                raise OnlyWhenFindingError(
                    "addend step label validation cites an unknown "
                    "evidence row"
                )
            row_number = index_by_id[cite.row_id]
            ok = step.label == render_addend_step_label(
                cite, row_number=row_number
            )
        else:
            raise OnlyWhenFindingError(
                "step label validation does not support this calculation op"
            )
        if not ok:
            raise OnlyWhenFindingError(
                f"calculation.steps[{index}].label is not an allowed "
                "finding template"
            )


# ---------------------------------------------------------------------------
# Shared validation path
# ---------------------------------------------------------------------------


def _validate_finding(
    finding: Finding,
    *,
    evidence_index: Optional[
        Union[Mapping[str, EvidenceCitation], Mapping[str, ChargeRow]]
    ] = None,
    skip_id_check: bool = False,
) -> None:
    """Single validation path for construct / serialize / deserialize / bind.

    Cost is linear in evidence rows, steps, and string lengths.
    """
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("finding validation requires a Finding")
    _require_schema_version(finding.schema_version)
    if type(finding.evidence) is not tuple:
        raise OnlyWhenFindingError("evidence must be a tuple of citations")
    if not finding.evidence:
        raise OnlyWhenFindingError("finding must cite at least one evidence row")
    if len(finding.evidence) > _MAX_EVIDENCE:
        raise OnlyWhenFindingError(
            f"finding evidence exceeds max {_MAX_EVIDENCE}"
        )
    _assert_unique_citation_row_ids(finding.evidence)
    if type(finding.labels) is not tuple:
        raise OnlyWhenFindingError("labels must be a tuple of strings")
    if len(finding.labels) > _MAX_LABELS:
        raise OnlyWhenFindingError(f"finding labels exceeds max {_MAX_LABELS}")
    if not isinstance(finding.calculation, CalculationTrace):
        raise OnlyWhenFindingError(
            "finding validation requires a CalculationTrace"
        )
    if type(finding.calculation.steps) is not tuple:
        raise OnlyWhenFindingError("calculation.steps must be a tuple")
    if len(finding.calculation.steps) > _MAX_STEPS:
        raise OnlyWhenFindingError(
            f"finding calculation.steps exceeds max {_MAX_STEPS}"
        )
    for index, step in enumerate(finding.calculation.steps):
        if not isinstance(step, CalculationStep):
            raise OnlyWhenFindingError(
                f"finding validation calculation.steps[{index}] must be a "
                "CalculationStep"
            )

    kind_v = _require_str(finding.kind, "kind", max_chars=_MAX_KIND_CHARS)
    if kind_v not in KNOWN_FINDING_KINDS:
        raise OnlyWhenFindingError("finding validation unknown finding kind")
    certainty_v = _require_str(
        finding.certainty, "certainty", max_chars=_MAX_CERTAINTY_CHARS
    )
    if certainty_v not in KNOWN_CERTAINTIES:
        raise OnlyWhenFindingError("finding validation unknown certainty")
    _require_currency_code(finding.currency, "currency")
    _require_str(finding.title, "title", max_chars=_MAX_TITLE_CHARS)
    _require_str(finding.summary, "summary")
    for index, lab in enumerate(finding.labels):
        _require_str(
            lab, f"labels[{index}]", max_chars=_MAX_POLICY_LABEL_CHARS
        )
    if finding.amount is not None:
        _require_money_amount(finding.amount, "amount")

    _assert_kind_certainty_labels(
        kind=kind_v,
        certainty=certainty_v,
        labels=finding.labels,
        amount=finding.amount,
    )
    _assert_finding_arithmetic_invariant(finding)
    _assert_monthly_total_shared_year_month(finding)
    _assert_summary_is_allowed_template(finding)
    _assert_title_is_allowed_template(finding)
    _assert_expression_is_allowed_template(finding)
    _assert_step_labels_are_allowed_templates(finding)

    if not skip_id_check:
        _require_finding_id_format(finding.finding_id, "finding_id")
        _assert_finding_id_matches(finding)

    if evidence_index is not None:
        # Optional on unbound make_finding / Finding construction. Producers
        # and evidence consumers must supply an index (see module docs / B1).
        _bind_evidence(finding, _require_plain_evidence_index(evidence_index))


def _finding_payload_dict(finding: Finding) -> dict[str, Any]:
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


# ---------------------------------------------------------------------------
# Evidence binding / construction / builders
# ---------------------------------------------------------------------------


def _bind_evidence(
    finding: Finding,
    evidence_index: dict[str, Any],
) -> None:
    # Caller must pass a plain dict (C5); do not accept custom mappings here.
    if type(evidence_index) is not dict:
        raise OnlyWhenFindingError("evidence index is required")
    bound: dict[str, EvidenceCitation] = {}
    for cite in finding.evidence:
        raw = evidence_index.get(cite.row_id)
        if raw is None:
            raise OnlyWhenFindingError("finding cites unknown evidence row_id")
        if isinstance(raw, ChargeRow):
            raise OnlyWhenFindingError(
                "evidence index values must be EvidenceCitation to bind "
                "source_relpath"
            )
        if not isinstance(raw, EvidenceCitation):
            raise OnlyWhenFindingError("evidence index entry has unsupported type")
        if raw.row_id != cite.row_id:
            raise OnlyWhenFindingError("evidence index row_id mismatch")
        if cite.source_relpath != raw.source_relpath:
            raise OnlyWhenFindingError("evidence source_relpath mismatch")
        if _quantize_money(cite.amount) != _quantize_money(raw.amount):
            raise OnlyWhenFindingError("evidence amount mismatch")
        if cite.currency.upper() != raw.currency.upper():
            raise OnlyWhenFindingError("evidence currency mismatch")
        if cite.merchant_alias != raw.merchant_alias:
            raise OnlyWhenFindingError("evidence merchant mismatch")
        if cite.date != raw.date:
            raise OnlyWhenFindingError("evidence date mismatch")
        bound[cite.row_id] = raw

    cited = {e.row_id for e in finding.evidence}
    for step in finding.calculation.steps:
        for rid in step.row_ids:
            if rid not in cited:
                raise OnlyWhenFindingError(
                    "calculation cites a row_id not present in evidence"
                )

    index_amounts = tuple(
        _quantize_money(bound[cite.row_id].amount) for cite in finding.evidence
    )
    index_currencies = tuple(
        bound[cite.row_id].currency.upper() for cite in finding.evidence
    )
    _assert_finding_arithmetic_invariant(
        finding,
        cited_amounts=index_amounts,
        cited_currencies=index_currencies,
    )


@_public_api
def assert_evidence_bound(
    finding: Finding,
    evidence_index: Mapping[str, EvidenceCitation],
) -> None:
    """Fail closed unless every citation matches real evidence.

    Re-runs the shared validation path (including digest ID and templates)
    then binds against the index. A missing or non-dict index refuses.
    """
    index = _require_plain_evidence_index(evidence_index)
    _validate_finding(finding, evidence_index=index)


@_public_api
def make_finding(
    *,
    kind: str,
    certainty: str,
    title: str,
    summary: str,
    currency: str,
    amount: Optional[Decimal],
    evidence: Sequence[EvidenceCitation],
    calculation: CalculationTrace,
    labels: Sequence[str] = (),
    schema_version: int = CURRENT_FINDING_SCHEMA_VERSION,
    finding_id: Optional[str] = None,
    evidence_index: Optional[Mapping[str, EvidenceCitation]] = None,
) -> Finding:
    """Construct a Finding; finding_id is derived from typed content.

    If ``finding_id`` is provided it must equal the digest of the constructed
    finding. Labels must already match the kind/certainty policy (no auto-add).

    Without ``evidence_index``, only internal consistency is checked (unbound
    draft). Pass ``evidence_index`` — or use a producer / ``finding_from_dict_bound``
    — whenever the finding is produced from a statement or consumed as evidence.
    """
    _require_schema_version(schema_version)
    kind_v = _require_str(kind, "kind", max_chars=_MAX_KIND_CHARS)
    if kind_v not in KNOWN_FINDING_KINDS:
        raise OnlyWhenFindingError("make_finding unknown finding kind")
    certainty_v = _require_str(
        certainty, "certainty", max_chars=_MAX_CERTAINTY_CHARS
    )
    if certainty_v not in KNOWN_CERTAINTIES:
        raise OnlyWhenFindingError("make_finding unknown certainty")
    title_v = _require_str(title, "title", max_chars=_MAX_TITLE_CHARS)
    summary_v = _require_str(summary, "summary")
    currency_v = _require_currency_code(currency, "currency")
    amount_v = None if amount is None else _require_money_amount(amount, "amount")

    _require_exact_tuple_or_list(
        evidence, "evidence must be a sequence of citations"
    )
    if len(evidence) > _MAX_EVIDENCE:
        raise OnlyWhenFindingError(
            f"make_finding evidence exceeds max {_MAX_EVIDENCE}"
        )
    if len(evidence) < 1:
        raise OnlyWhenFindingError("evidence must cite at least one row")
    cites = tuple(evidence)
    for cite in cites:
        if not isinstance(cite, EvidenceCitation):
            raise OnlyWhenFindingError(
                "make_finding evidence entries must be EvidenceCitation"
            )
    _assert_unique_citation_row_ids(cites)

    if not isinstance(calculation, CalculationTrace):
        raise OnlyWhenFindingError(
            "make_finding requires a CalculationTrace"
        )
    if type(calculation.steps) is not tuple:
        raise OnlyWhenFindingError("calculation.steps must be a tuple")
    if len(calculation.steps) > _MAX_STEPS:
        raise OnlyWhenFindingError(
            f"make_finding calculation.steps exceeds max {_MAX_STEPS}"
        )

    _require_exact_tuple_or_list(labels, "labels must be a sequence of strings")
    if len(labels) > _MAX_LABELS:
        raise OnlyWhenFindingError(
            f"make_finding labels exceeds max {_MAX_LABELS}"
        )
    label_vals = tuple(
        _require_str(x, "label", max_chars=_MAX_POLICY_LABEL_CHARS)
        for x in labels
    )
    index = (
        None
        if evidence_index is None
        else _require_plain_evidence_index(evidence_index)
    )

    # Build with a temporary id, then replace with the digest.
    # Bypass Finding.__init__ (and its public-boundary wrapper) so digest
    # assignment can happen before the final shared validation pass.
    placeholder = f"{_FINDING_ID_PREFIX}{'0' * _FINDING_ID_DIGEST_HEX_LEN}"
    finding = Finding.__new__(Finding)
    object.__setattr__(finding, "schema_version", schema_version)
    object.__setattr__(finding, "finding_id", placeholder)
    object.__setattr__(finding, "kind", kind_v)
    object.__setattr__(finding, "certainty", certainty_v)
    object.__setattr__(finding, "title", title_v)
    object.__setattr__(finding, "summary", summary_v)
    object.__setattr__(finding, "currency", currency_v)
    object.__setattr__(finding, "amount", amount_v)
    object.__setattr__(finding, "evidence", cites)
    object.__setattr__(finding, "calculation", calculation)
    object.__setattr__(finding, "labels", label_vals)

    _validate_finding(finding, skip_id_check=True)
    digest_id = compute_finding_id(finding)
    if finding_id is not None:
        provided = _require_finding_id_format(finding_id, "finding_id")
        if provided != digest_id:
            raise OnlyWhenFindingError(
                "provided finding_id does not match typed content digest"
            )
    object.__setattr__(finding, "finding_id", digest_id)
    _validate_finding(finding, evidence_index=index)
    return finding


def _require_charge_row_fields(row: ChargeRow, *, label: str) -> ChargeRow:
    """Validate every ChargeRow field the builders consume (C1/C2)."""
    if not isinstance(row, ChargeRow):
        raise OnlyWhenFindingError(label)
    # Validate identity fields before any dict-key / hash use (C1).
    _require_row_id(row.row_id, "charge.row_id")
    if type(row.date) is not str:
        raise OnlyWhenFindingError("charge.date must be a string")
    if type(row.merchant_alias) is not str:
        raise OnlyWhenFindingError("charge.merchant_alias must be a string")
    if type(row.category) is not str:
        raise OnlyWhenFindingError("charge.category must be a string")
    if type(row.amount) is not Decimal:
        raise OnlyWhenFindingError("charge.amount must be a Decimal")
    if type(row.currency) is not str:
        raise OnlyWhenFindingError("charge.currency must be a string")
    if type(row.note) is not str:
        raise OnlyWhenFindingError("charge.note must be a string")
    if type(row.raw_amount) is not str:
        raise OnlyWhenFindingError("charge.raw_amount must be a string")
    return row


def _require_csv_warning_tuple(value: Any, label: str) -> tuple[CsvWarning, ...]:
    """Require an exact tuple of ``CsvWarning`` values (C2)."""
    if type(value) is not tuple:
        raise OnlyWhenFindingError(f"{label} must be a tuple of warnings")
    for warning in value:
        if not isinstance(warning, CsvWarning):
            raise OnlyWhenFindingError(f"{label} must be a tuple of warnings")
        if type(warning.code) is not str:
            raise OnlyWhenFindingError(f"{label} warning code must be a string")
        if type(warning.message) is not str:
            raise OnlyWhenFindingError(
                f"{label} warning message must be a string"
            )
        if type(warning.row_ids) is not tuple:
            raise OnlyWhenFindingError(
                f"{label} warning row_ids must be a tuple"
            )
    return value


def _require_currency_total_fields(total: Any, *, label: str) -> CurrencyTotal:
    """Validate every CurrencyTotal field builders consume (C2)."""
    if not isinstance(total, CurrencyTotal):
        raise OnlyWhenFindingError(f"{label} must be a CurrencyTotal")
    if type(total.currency) is not str:
        raise OnlyWhenFindingError(f"{label}.currency must be a string")
    if total.amount is not None and type(total.amount) is not Decimal:
        raise OnlyWhenFindingError(f"{label}.amount must be a Decimal or None")
    _require_exact_bool(total.confident, f"{label}.confident")
    _require_csv_warning_tuple(total.warnings, f"{label}.warnings")
    return total


def _require_charges_analysis_fields(charges: Any) -> ChargesAnalysis:
    """Validate every ChargesAnalysis field the November builder consumes (C2)."""
    if not isinstance(charges, ChargesAnalysis):
        raise OnlyWhenFindingError("charges must be a ChargesAnalysis")
    if type(charges.schema_version) is not int:
        raise OnlyWhenFindingError("charges.schema_version must be an int")
    # Membership in the CSV module's supported versions (D2).
    if charges.schema_version not in SUPPORTED_CSV_SCHEMA_VERSIONS:
        raise OnlyWhenFindingError("unsupported charges.schema_version")
    if type(charges.rows) is not tuple:
        raise OnlyWhenFindingError("charges.rows must be a tuple of ChargeRow")
    _require_csv_warning_tuple(charges.warnings, "charges.warnings")
    _require_currency_total_fields(charges.total, label="charges.total")
    for row in charges.rows:
        _require_charge_row_fields(
            row, label="november finding cited rows must be ChargeRow values"
        )
    return charges


def _citation_from_charge(
    row: ChargeRow, *, source_relpath: str
) -> EvidenceCitation:
    if not isinstance(row, ChargeRow):
        raise OnlyWhenFindingError("charge citation requires a ChargeRow")
    return EvidenceCitation(
        row_id=row.row_id,
        amount=_quantize_money(row.amount),
        currency=_require_currency_code(row.currency, "charge.currency"),
        merchant_alias=row.merchant_alias,
        date=row.date,
        source_relpath=source_relpath,
    )


def _assert_unique_charge_row_ids(rows: Sequence[ChargeRow]) -> None:
    """Refuse duplicate row_ids — shared by index builders and producers (E1)."""
    seen: set[str] = set()
    for row in rows:
        row_id = _require_row_id(row.row_id, "charge.row_id")
        if row_id in seen:
            raise OnlyWhenFindingError("duplicate evidence row_id")
        seen.add(row_id)


@_public_api
def evidence_index_from_charge_rows(
    rows: Sequence[ChargeRow],
    *,
    source_relpath: str,
) -> dict[str, EvidenceCitation]:
    """Build a row_id → citation map from parsed charge rows."""
    _require_exact_tuple_or_list(
        rows, "evidence rows must be a sequence of ChargeRow values"
    )
    # Validate the shared source path once; citations reuse the call-local
    # map (C4).
    source = _normalize_source_relpath_field(source_relpath)
    for row in rows:
        _require_charge_row_fields(
            row, label="evidence rows must be ChargeRow values"
        )
    _assert_unique_charge_row_ids(rows)
    index: dict[str, EvidenceCitation] = {}
    for row in rows:
        cite = _citation_from_charge(row, source_relpath=source)
        index[cite.row_id] = cite
    return index


@_public_api
def serialize_finding(finding: Finding) -> dict[str, Any]:
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("serialize_finding requires a Finding")
    return finding.to_dict()


@_public_api
def finding_to_json(finding: Finding, *, indent: Optional[int] = 2) -> str:
    # bool is a subclass of int; reject it. Non-ints must not reach json.dumps
    # (which TypeErrors on float/list/object indent and accepts str).
    if indent is not None and (
        isinstance(indent, bool) or not isinstance(indent, int)
    ):
        raise OnlyWhenFindingError(
            "finding_to_json indent must be an int or None"
        )
    if indent is not None and (indent < 0 or indent > _MAX_JSON_INDENT):
        raise OnlyWhenFindingError(
            f"finding_to_json indent must be between 0 and {_MAX_JSON_INDENT}"
        )
    # OverflowError on extreme ints must not escape the typed boundary (B3).
    dumps_failed = False
    text: Optional[str] = None
    try:
        text = json.dumps(serialize_finding(finding), indent=indent, sort_keys=True)
    except (TypeError, OverflowError, ValueError):
        dumps_failed = True
    if dumps_failed or text is None:
        raise OnlyWhenFindingError("finding_to_json indent must be an int or None")
    return text


@_public_api
def claim_text_skeleton(text: str) -> str:
    """Alphanumeric skeleton helper for template audits (no heuristic gates)."""
    if type(text) is not str:
        raise OnlyWhenFindingError("claim text must be a string")
    decomposed = unicodedata.normalize("NFKD", text)
    folded = "".join(
        ch
        for ch in decomposed
        if unicodedata.category(ch) not in {"Mn", "Me"}
    ).casefold()
    return "".join(ch for ch in folded if ch.isalnum())


@_public_api
def build_november_total_finding(
    charges: ChargesAnalysis,
    *,
    source_relpath: str = DEFAULT_NOVEMBER_CHARGES_RELPATH,
) -> Finding:
    """Build the handoff November €39 finding citing three rows (€12, €18, €9).

    Always binds against an evidence index built from the cited statement rows.
    """
    charges = _require_charges_analysis_fields(charges)
    analysis_warnings = _require_csv_warning_tuple(
        charges.warnings, "charges.warnings"
    )
    total_warnings = _require_csv_warning_tuple(
        charges.total.warnings, "charges.total.warnings"
    )
    if analysis_warnings or total_warnings:
        raise OnlyWhenFindingError(
            "cannot build observed november total finding when CSV parse "
            "warnings or dropped rows are present"
        )
    # Exact bool only — truthy non-booleans (e.g. "false", 1) refuse (B2).
    confident = _require_exact_bool(
        charges.total.confident, "charges.total.confident"
    )
    if confident is not True or charges.total.amount is None:
        raise OnlyWhenFindingError(
            "cannot build november total finding without a confident total"
        )
    if (
        _require_currency_code(charges.total.currency, "charges.total.currency")
        != _HANDOFF_NOVEMBER_CURRENCY
    ):
        raise OnlyWhenFindingError("november total currency must be EUR")
    if len(charges.rows) < 3:
        raise OnlyWhenFindingError(
            "november total finding requires at least three charge rows"
        )

    # Source-identity uniqueness across every supplied row before selecting
    # handoff citations (E1). Same duplicate-ID refusal as
    # evidence_index_from_charge_rows — a conflicting residual row cannot
    # share a cited row_id even when the aggregate total still matches.
    _assert_unique_charge_row_ids(charges.rows)

    rows = tuple(charges.rows[:3])
    year_months: list[tuple[int, int]] = []
    for row in rows:
        if (
            _require_currency_code(row.currency, "charge.currency")
            != _HANDOFF_NOVEMBER_CURRENCY
        ):
            raise OnlyWhenFindingError(
                "november finding cited row currency must be EUR"
            )
        ym = _date_year_month(row.date)
        if ym is None:
            raise OnlyWhenFindingError(
                "november finding cited row date must be a real calendar "
                "YYYY-MM-DD"
            )
        year, month = ym
        if month != _HANDOFF_NOVEMBER_MONTH or year != _HANDOFF_NOVEMBER_YEAR:
            raise OnlyWhenFindingError(
                "november finding cited row date must be in the handoff month"
            )
        year_months.append(ym)
    if len(set(year_months)) != 1:
        raise OnlyWhenFindingError(
            "november finding cited rows must share one calendar year-month"
        )
    # Canonicalize per-row amounts before comparing handoff constants (C3).
    amounts = tuple(_quantize_money(r.amount) for r in rows)
    if amounts != HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR:
        raise OnlyWhenFindingError(
            "november row amounts must be 12.00, 18.00, 9.00 for the handoff finding"
        )
    if _quantize_money(charges.total.amount) != HANDOFF_NOVEMBER_SUM_EUR:
        raise OnlyWhenFindingError(
            "november total does not match the handoff finding amount"
        )

    source = _normalize_source_relpath_field(source_relpath)
    evidence = tuple(_citation_from_charge(r, source_relpath=source) for r in rows)
    steps = tuple(
        CalculationStep(
            op=_CALC_OP_ADDEND,
            label=render_addend_step_label(cite, row_number=index),
            amount=_quantize_money(cite.amount),
            currency=cite.currency.upper(),
            row_ids=(cite.row_id,),
        )
        for index, cite in enumerate(evidence, start=1)
    ) + (
        CalculationStep(
            op=_CALC_OP_SUM,
            label=render_sum_step_label(evidence),
            amount=HANDOFF_NOVEMBER_SUM_EUR,
            currency="EUR",
            row_ids=tuple(cite.row_id for cite in evidence),
        ),
    )
    expression = render_finding_expression(
        evidence, amount=HANDOFF_NOVEMBER_SUM_EUR
    )
    calc = CalculationTrace(
        expression=expression,
        result_amount=HANDOFF_NOVEMBER_SUM_EUR,
        result_currency="EUR",
        steps=steps,
    )
    index = evidence_index_from_charge_rows(rows, source_relpath=source)
    return make_finding(
        kind=FINDING_KIND_MONTHLY_TOTAL,
        certainty=CERTAINTY_OBSERVED,
        title=render_finding_title(TITLE_TEMPLATE_MONTHLY_OBSERVED, evidence),
        summary=render_finding_summary(
            SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
            evidence,
            certainty=CERTAINTY_OBSERVED,
        ),
        currency="EUR",
        amount=HANDOFF_NOVEMBER_SUM_EUR,
        evidence=evidence,
        calculation=calc,
        labels=(LABEL_OBSERVATION,),
        evidence_index=index,
    )


@_public_api
def build_uncertain_merchant_match_finding(
    rows: Sequence[ChargeRow],
    *,
    source_relpath: str,
    candidate_alias: str,
) -> Finding:
    """Build a visibly labeled uncertain merchant-match finding.

    ``candidate_alias`` is checked against the first citation's merchant alias
    but is never rendered into title, summary, or step labels. Always binds
    against an evidence index built from the cited statement rows.
    """
    _require_exact_tuple_or_list(
        rows, "uncertain match rows must be a sequence of ChargeRow values"
    )
    if not rows:
        raise OnlyWhenFindingError("uncertain match requires cited rows")
    for row in rows:
        _require_charge_row_fields(
            row, label="uncertain match rows must be ChargeRow values"
        )
    source = _normalize_source_relpath_field(source_relpath)
    alias = _require_evidence_text(
        candidate_alias,
        "candidate_alias",
        max_chars=_MAX_MERCHANT_ALIAS_CHARS,
    )
    cites = tuple(_citation_from_charge(r, source_relpath=source) for r in rows)
    if cites[0].merchant_alias != alias:
        raise OnlyWhenFindingError(
            "uncertain match candidate_alias must equal the first cited "
            "merchant_alias"
        )
    # Sum already-canonical citation amounts so trailing zeros on raw
    # ChargeRow values cannot inflate the coefficient digit count (C3).
    amount = _quantize_money(
        sum((cite.amount for cite in cites), Decimal("0.00"))
    )
    currency = _require_currency_code(cites[0].currency, "charge.currency")
    if any(cite.currency.upper() != currency for cite in cites):
        raise OnlyWhenFindingError(
            "uncertain merchant match refuses mixed-currency aggregation"
        )
    steps = tuple(
        CalculationStep(
            op=_CALC_OP_ADDEND,
            label=render_addend_step_label(cite, row_number=index),
            amount=_quantize_money(cite.amount),
            currency=cite.currency.upper(),
            row_ids=(cite.row_id,),
        )
        for index, cite in enumerate(cites, start=1)
    ) + (
        CalculationStep(
            op=_CALC_OP_NOTE,
            label=STEP_LABEL_UNCERTAIN_MERCHANT_MATCH,
            amount=None,
            currency=None,
            row_ids=tuple(cite.row_id for cite in cites),
        ),
    )
    calc = CalculationTrace(
        expression=render_finding_expression(cites, amount=amount),
        result_amount=amount,
        result_currency=currency,
        steps=steps,
    )
    index = evidence_index_from_charge_rows(rows, source_relpath=source)
    return make_finding(
        kind=FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
        certainty=CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
        title=render_finding_title(TITLE_TEMPLATE_UNCERTAIN_MATCH, cites),
        summary=render_finding_summary(
            SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH,
            cites,
            certainty=CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
        ),
        currency=currency,
        amount=amount,
        evidence=cites,
        calculation=calc,
        labels=(LABEL_UNCERTAIN_MERCHANT_MATCH,),
        evidence_index=index,
    )


@_public_api
def november_finding_from_workspace(
    workspace: Union[Path, str],
    *,
    november_relpath: str = DEFAULT_NOVEMBER_CHARGES_RELPATH,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> Finding:
    """Load November charges via nofollow read and build the €39 finding."""
    failed = False
    text: Optional[str] = None
    charges: Optional[ChargesAnalysis] = None
    try:
        text = load_csv_text_nofollow(
            workspace, november_relpath, byte_limit=byte_limit
        )
        charges = analyze_charges_csv_text(text)
    except Exception:
        # Catch-all at the public boundary (A2): workspace expansion can raise
        # RuntimeError with a supplied ~user name; CSV/path helpers raise other
        # types. Convert every unexpected failure into a typed, value-free error.
        failed = True
    if failed or text is None or charges is None:
        # Raise after leaving the handler so __cause__/__context__ stay empty.
        raise OnlyWhenFindingError("failed to load november charges CSV")
    return build_november_total_finding(
        charges,
        source_relpath=november_relpath,
    )


@_public_api
def findings_from_fixture_pack(
    workspace: Union[Path, str],
    *,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> tuple[Finding, ...]:
    """Analyze the synthetic fixture pack and emit bound findings."""
    failed = False
    pack = None
    try:
        pack = analyze_fixture_pack(workspace, byte_limit=byte_limit)
    except Exception:
        # Same public-boundary sanitization as november_finding_from_workspace.
        failed = True
    if failed or pack is None:
        raise OnlyWhenFindingError("failed to analyze fixture pack")
    november = build_november_total_finding(
        pack.charges,
        source_relpath=DEFAULT_NOVEMBER_CHARGES_RELPATH,
    )
    return (november,)


@_public_api
def finding_from_dict(obj: Mapping[str, Any]) -> Finding:
    """Validate a finding mapping (unknown fields fail closed).

    Checks internal consistency only. For source-verified reload use
    ``finding_from_dict_bound``.
    """
    return _finding_from_dict_unguarded(obj)


@_public_api
def finding_from_dict_bound(
    obj: Mapping[str, Any],
    evidence_index: Mapping[str, EvidenceCitation],
) -> Finding:
    """Deserialize a finding and bind it to the source evidence index.

    Binding is mandatory on this path: a missing or non-dict index refuses,
    and every citation must match the index (row_id, amount, currency,
    merchant, date, source_relpath).
    """
    index = _require_plain_evidence_index(evidence_index)
    finding = finding_from_dict(obj)
    assert_evidence_bound(finding, index)
    return finding


def _finding_from_dict_unguarded(obj: Mapping[str, Any]) -> Finding:
    obj = _require_plain_dict(obj, "finding must be an object")
    _assert_finding_mapping_bounds(obj)
    _reject_unknown(obj, _FINDING_ALLOWED_KEYS, "finding")
    # Exact ``str`` before equality — refuse UserString / str subclasses (D3).
    kind = _require_str(obj.get("schema_kind"), "schema_kind")
    if kind != SCHEMA_KIND_FINDING:
        raise OnlyWhenFindingError("schema_kind must be onlywhen.finding")
    schema_version = _require_schema_version(obj.get("schema_version"))

    raw_evidence = obj.get("evidence")
    if type(raw_evidence) is not list:
        raise OnlyWhenFindingError("evidence must be an array")
    # Size limits for evidence/steps/row_ids/labels are enforced by
    # _assert_finding_mapping_bounds above (path-labeled exceeds-max errors).
    # Reuse already-parsed citation objects by identity so a shared evidence
    # dict (or shared path string) cannot force repeated path normalization
    # before duplicate-row refusal (H1). Field-specific validators (not a
    # generic ``_require_str`` pre-scan) run inside ``EvidenceCitation`` so
    # row-ID / merchant / date length limits precede content walks (J1).
    # Duplicate row_ids refuse after type+length and before merchant category
    # work so distinct dicts sharing one alias cannot force quadratic scans.
    evidence: list[EvidenceCitation] = []
    parsed_evidence_by_id: dict[int, EvidenceCitation] = {}
    seen_evidence_row_ids: set[str] = set()
    for item in raw_evidence:
        item_obj = _require_plain_dict(item, "evidence entry must be an object")
        item_id = id(item_obj)
        if item_id in parsed_evidence_by_id:
            evidence.append(parsed_evidence_by_id[item_id])
            continue
        _reject_unknown(item_obj, _EVIDENCE_ALLOWED_KEYS, "evidence")
        row_id_raw = item_obj.get("row_id")
        if type(row_id_raw) is not str:
            raise OnlyWhenFindingError("evidence.row_id must be a string")
        if not row_id_raw:
            raise OnlyWhenFindingError(
                "evidence.row_id must be a non-empty string"
            )
        if len(row_id_raw) > _MAX_ROW_ID_CHARS:
            raise OnlyWhenFindingError(
                f"evidence.row_id exceeds max length {_MAX_ROW_ID_CHARS} "
                "characters"
            )
        if row_id_raw in seen_evidence_row_ids:
            raise OnlyWhenFindingError("duplicate evidence citation row_id")
        seen_evidence_row_ids.add(row_id_raw)
        # Pass raw strings into EvidenceCitation: field-specific length /
        # content validators and call-local identity reuse (J1) live there.
        # Amount still goes through ``_require_decimal`` so JSON strings
        # become Decimal before the citation constructor.
        parsed = EvidenceCitation(
            row_id=row_id_raw,
            amount=_require_decimal(item_obj.get("amount"), "evidence.amount"),
            currency=_require_currency_code(
                item_obj.get("currency"), "evidence.currency"
            ),
            merchant_alias=item_obj.get("merchant_alias"),
            date=item_obj.get("date"),
            source_relpath=_normalize_source_relpath_field(
                item_obj.get("source_relpath")
            ),
        )
        parsed_evidence_by_id[item_id] = parsed
        evidence.append(parsed)

    raw_calc = obj.get("calculation")
    raw_calc_obj = _require_plain_dict(raw_calc, "calculation must be an object")
    _reject_unknown(raw_calc_obj, _CALC_ALLOWED_KEYS, "calculation")
    raw_steps = raw_calc_obj.get("steps")
    if type(raw_steps) is not list:
        raise OnlyWhenFindingError("calculation.steps must be an array")
    steps: list[CalculationStep] = []
    # Enforce aggregate row-reference and label-character limits before
    # per-item validation so shared oversized lists/strings cannot force
    # n² work (F3/G3). Reuse already-parsed step objects by identity.
    total_row_id_refs = 0
    total_label_chars = 0
    parsed_steps_by_id: dict[int, CalculationStep] = {}
    for step in raw_steps:
        step_obj = _require_plain_dict(step, "calculation.step must be an object")
        step_id = id(step_obj)
        # No default for missing row_ids — inventing ``[]`` would hide an
        # omitted required key (R1).
        raw_ids = step_obj.get("row_ids")
        if type(raw_ids) is not list:
            raise OnlyWhenFindingError("calculation.step.row_ids must be an array")
        total_row_id_refs += len(raw_ids)
        if total_row_id_refs > _MAX_TOTAL_STEP_ROW_ID_REFS:
            raise OnlyWhenFindingError(
                "calculation steps exceed max total row_id references"
            )
        # O(1) per-id length before any content scan so shared oversized
        # row_ids cannot force quadratic NUL/UTF-8 work (I1).
        for rid in raw_ids:
            if type(rid) is str and len(rid) > _MAX_ROW_ID_CHARS:
                raise OnlyWhenFindingError(
                    f"calculation.step.row_id exceeds max length "
                    f"{_MAX_ROW_ID_CHARS} characters"
                )
        label_raw = step_obj.get("label")
        if type(label_raw) is str:
            # O(1) length only — refuse before UTF-8 / NUL scans (G3).
            total_label_chars += len(label_raw)
            if total_label_chars > _MAX_TOTAL_STEP_LABEL_CHARS:
                raise OnlyWhenFindingError(
                    "calculation steps exceed max total label characters"
                )
            if len(label_raw) > _MAX_STEP_LABEL_CHARS:
                raise OnlyWhenFindingError(
                    f"calculation.step.label exceeds max length "
                    f"{_MAX_STEP_LABEL_CHARS} characters"
                )
        if step_id in parsed_steps_by_id:
            steps.append(parsed_steps_by_id[step_id])
            continue
        _reject_unknown(step_obj, _STEP_ALLOWED_KEYS, "calculation.step")
        row_ids = tuple(
            _require_row_id(x, "calculation.step.row_id") for x in raw_ids
        )
        # Require the currency/amount keys to be present (null allowed). A
        # missing key must refuse — never silently fill from the parent
        # finding (Codex run42 L1.6/L1.7).
        if "currency" not in step_obj:
            raise OnlyWhenFindingError(
                "calculation.step.currency is required"
            )
        if "amount" not in step_obj:
            raise OnlyWhenFindingError(
                "calculation.step.amount is required"
            )
        currency_raw = step_obj["currency"]
        currency = (
            None
            if currency_raw is None
            else _require_currency_code(
                currency_raw, "calculation.step.currency"
            )
        )
        parsed = CalculationStep(
            op=_require_str(
                step_obj.get("op"),
                "calculation.step.op",
                max_chars=_MAX_CALC_OP_CHARS,
            ),
            label=_require_str(
                step_obj.get("label"),
                "calculation.step.label",
                max_chars=_MAX_STEP_LABEL_CHARS,
            ),
            amount=_require_optional_decimal(
                step_obj["amount"], "calculation.step.amount"
            ),
            currency=currency,
            row_ids=row_ids,
        )
        parsed_steps_by_id[step_id] = parsed
        steps.append(parsed)
    calc = CalculationTrace(
        expression=_require_str(
            raw_calc_obj.get("expression"), "calculation.expression"
        ),
        result_amount=_require_optional_decimal(
            raw_calc_obj.get("result_amount"), "calculation.result_amount"
        ),
        result_currency=_require_currency_code(
            raw_calc_obj.get("result_currency"), "calculation.result_currency"
        ),
        steps=tuple(steps),
    )

    # No default for missing labels — inventing ``[]`` or a policy tuple would
    # hide omitted required keys (H2).
    raw_labels = obj.get("labels")
    if type(raw_labels) is not list:
        raise OnlyWhenFindingError("labels must be an array")

    return make_finding(
        schema_version=schema_version,
        finding_id=_require_finding_id_format(obj.get("finding_id"), "finding_id"),
        kind=_require_str(obj.get("kind"), "kind", max_chars=_MAX_KIND_CHARS),
        certainty=_require_str(
            obj.get("certainty"), "certainty", max_chars=_MAX_CERTAINTY_CHARS
        ),
        title=_require_str(obj.get("title"), "title", max_chars=_MAX_TITLE_CHARS),
        summary=_require_str(obj.get("summary"), "summary"),
        currency=_require_currency_code(obj.get("currency"), "currency"),
        amount=_require_optional_decimal(obj.get("amount"), "amount"),
        evidence=evidence,
        calculation=calc,
        labels=tuple(
            _require_str(x, "label", max_chars=_MAX_POLICY_LABEL_CHARS)
            for x in raw_labels
        ),
    )
