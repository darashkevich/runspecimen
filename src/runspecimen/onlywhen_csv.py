"""OnlyWhen financial CSV fixture pack automation (OW-M1-04).

Deterministic decimal arithmetic over synthetic statement fixtures under
``docs/onlywhen/fixtures/``. No model calls. No network. No source mutation.

Acceptance (handoff arithmetic)
-------------------------------
* November charge rows sum to ``€39.00`` (``12 + 18 + 9``).
* Jun–Nov history vector is ``30, 30, 32, 34, 36, 39``.
* History match requires that vector, EUR currency, and a confident total.
* Duplicate / locale / refund warning **hooks** are defined (detection may be
  minimal / stub-friendly for later parsers).
* Mixed currency without an FX table yields a visible warning and **no**
  confident total.

Filesystem reads of workspace-relative CSVs go through
``onlywhen_snapshots.read_workspace_relpath_bytes`` (held dir fds,
``O_NOFOLLOW`` component walks, hardlink refusal). This module never types
``APPROVE`` and never weakens coverage / dashboard gates.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence, Union

from runspecimen.errors import RunSpecimenError
from runspecimen.onlywhen_snapshots import (
    DEFAULT_PER_FILE_BYTE_LIMIT,
    OnlyWhenSnapshotError,
    read_workspace_relpath_bytes,
)

CURRENT_CSV_SCHEMA_VERSION = 1
SUPPORTED_CSV_SCHEMA_VERSIONS = frozenset({1})

# Handoff-authoritative fixture expectations (EUR major units as Decimal).
HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR: tuple[Decimal, ...] = (
    Decimal("12.00"),
    Decimal("18.00"),
    Decimal("9.00"),
)
HANDOFF_NOVEMBER_SUM_EUR = Decimal("39.00")
HANDOFF_HISTORY_EUR: tuple[Decimal, ...] = (
    Decimal("30.00"),
    Decimal("30.00"),
    Decimal("32.00"),
    Decimal("34.00"),
    Decimal("36.00"),
    Decimal("39.00"),
)
HANDOFF_HISTORY_MONTHS: tuple[str, ...] = (
    "2026-06",
    "2026-07",
    "2026-08",
    "2026-09",
    "2026-10",
    "2026-11",
)

DEFAULT_NOVEMBER_CHARGES_RELPATH = (
    "docs/onlywhen/fixtures/statements/november-charges.csv"
)
DEFAULT_MONTHLY_TOTALS_RELPATH = (
    "docs/onlywhen/fixtures/statements/monthly-totals.csv"
)

# Warning hook codes (stable ids for UI / findings). Parsers may stub the
# deeper locale / bank-format work; the hooks must still be callable.
WARNING_DUPLICATE_ROWS = "duplicate_rows"
WARNING_LOCALE_AMOUNT = "locale_amount_form"
WARNING_REFUND = "refund_or_negative_amount"
WARNING_MIXED_CURRENCY_NO_FX = "mixed_currency_without_fx"
WARNING_FORMULA_CELL = "formula_like_cell"
WARNING_UNSUPPORTED_AMOUNT = "unsupported_amount_form"

WARNING_HOOK_CODES: frozenset[str] = frozenset(
    {
        WARNING_DUPLICATE_ROWS,
        WARNING_LOCALE_AMOUNT,
        WARNING_REFUND,
        WARNING_MIXED_CURRENCY_NO_FX,
        WARNING_FORMULA_CELL,
        WARNING_UNSUPPORTED_AMOUNT,
    }
)

_MAX_ROWS = 10_000
_MAX_CELL_CHARS = 4_096
# Bound ASCII digits before Decimal() so oversize integers cannot reach
# quantize (default Decimal precision is 28; 27-digit ints fail closed).
_MAX_AMOUNT_DIGITS = 16
_AMOUNT_DOT = re.compile(r"^-?\d+(\.\d{1,4})?$")
_AMOUNT_COMMA_DECIMAL = re.compile(r"^-?\d+,\d{1,4}$")

# Known charge CSV columns (required + optional aliases). Unexpected named
# headers (and empty / whitespace-only headers) refuse fail-closed so surplus
# cells cannot be silently ignored while totals stay confident.
_CHARGES_CSV_KNOWN_COLUMNS = frozenset(
    {
        "date",
        "merchant_alias",
        "category",
        "amount_eur",
        "amount",
        "currency",
        "note",
    }
)
_MONTHLY_CSV_KNOWN_COLUMNS = frozenset(
    {
        "month",
        "total_eur",
        "total",
        "currency",
        "note",
    }
)
# Canonical + alias amount columns must not coexist (ambiguous / conflicting).
_CHARGES_AMOUNT_COLUMN_ALIASES = ("amount_eur", "amount")
_MONTHLY_TOTAL_COLUMN_ALIASES = ("total_eur", "total")
# Header-only / note-only files must not yield a confident €0 total.
_CHARGES_REQUIRED_COLUMNS = frozenset({"date", "merchant_alias", "currency"})
_MONTHLY_REQUIRED_COLUMNS = frozenset({"month", "currency"})
# Cent / integer / glued-ISO literals that must not appear in header
# diagnostics. Underscore counts as a boundary so ``invoice_999.00`` redacts;
# spaced ISO+digits (``EUR 999``) are covered by the digit/ISO backstop below.
_CSV_HEADER_MONEY_LITERAL = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z]{3})?[+-]?\d+(?:[.,]\d{1,2})?(?:[A-Za-z]{3})?(?!\d)"
)


class OnlyWhenCsvError(RunSpecimenError):
    """Financial CSV fixture pack refused or failed closed."""


class _StrictExcelDialect(csv.excel):
    """Excel dialect with ``strict=True`` so unclosed quotes refuse."""

    strict = True


def _csv_header_for_error(name: str) -> str:
    """Return a header label safe for exceptions (money literals redacted)."""
    redacted = _CSV_HEADER_MONEY_LITERAL.sub("<amount>", name)
    # Defense in depth: run after substitution too. Partial primary matches
    # (``2026_invoiceEUR999`` → ``<amount>_invoiceEUR999``, or
    # ``invoiceEUR999.00`` → ``invoiceEUR999.<amount>``) must not return early
    # while leftover digits / glued ISO forms remain visible.
    if re.search(r"\d", redacted) or re.search(
        r"(?i)(?:[A-Z]{3}\d|\d[A-Z]{3})", redacted
    ):
        return "<redacted>"
    if redacted != name:
        return redacted
    return name


def _require_unique_csv_fieldnames(
    fieldnames: Optional[Sequence[Any]],
    *,
    label: str,
    allowed: Optional[frozenset[str]] = None,
) -> tuple[str, ...]:
    """Refuse missing, empty, duplicate, or unexpected CSV headers.

    Empty / whitespace-only names (trailing ``note,`` → ``\"\"``) and named
    columns outside *allowed* would otherwise let DictReader keep surplus
    values that parsers silently ignore while reporting a confident total.
    """
    if fieldnames is None:
        raise OnlyWhenCsvError(f"{label} missing header row")
    names = tuple("" if name is None else str(name) for name in fieldnames)
    if not names:
        raise OnlyWhenCsvError(f"{label} missing header row")
    seen: set[str] = set()
    for name in names:
        if not name.strip():
            raise OnlyWhenCsvError(f"{label} has empty header name")
        safe = _csv_header_for_error(name)
        if name in seen:
            raise OnlyWhenCsvError(f"{label} has duplicate header {safe!r}")
        if allowed is not None and name not in allowed:
            raise OnlyWhenCsvError(
                f"{label} has unexpected header {safe!r}"
            )
        seen.add(name)
    return names


def _refuse_ambiguous_amount_columns(
    names: Sequence[str],
    *,
    label: str,
    aliases: Sequence[str],
) -> None:
    """Refuse when canonical and alias amount/total columns coexist."""
    present = [name for name in aliases if name in names]
    if len(present) > 1:
        raise OnlyWhenCsvError(
            f"{label} has ambiguous amount columns {present[0]!r} and "
            f"{present[1]!r}; refuse conflicting totals"
        )


def _require_financial_columns(
    names: Sequence[str],
    *,
    label: str,
    required: frozenset[str],
    amount_aliases: Sequence[str],
) -> None:
    """Refuse header-only / incomplete schemas that would yield €0 confident."""
    missing = sorted(col for col in required if col not in names)
    if missing:
        raise OnlyWhenCsvError(
            f"{label} missing required column(s): {', '.join(missing)}"
        )
    if not any(col in names for col in amount_aliases):
        raise OnlyWhenCsvError(
            f"{label} missing required amount column "
            f"({' or '.join(amount_aliases)})"
        )


def _strict_csv_dict_reader(
    text: str,
    *,
    label: str,
    allowed: Optional[frozenset[str]] = None,
) -> csv.DictReader:
    """Build a strict DictReader; refuse unclosed quotes / malformed rows.

    ``DictReader.fieldnames`` is lazy (reads the header on first access) and
    can raise ``csv.Error`` for unclosed quotes — keep that inside the typed
    handler so callers never see a raw ``_csv.Error``.
    """
    try:
        reader = csv.DictReader(io.StringIO(text), dialect=_StrictExcelDialect)
        _require_unique_csv_fieldnames(
            reader.fieldnames, label=label, allowed=allowed
        )
    except csv.Error as exc:
        raise OnlyWhenCsvError(
            f"{label} is malformed (unclosed quotes or bad rows)"
        ) from exc
    return reader


def _normalize_strict_csv_row(
    raw: Mapping[Any, Any], *, label: str, row_id: str
) -> dict[str, str]:
    """Normalize a DictReader row; refuse surplus columns fail-closed.

    ``csv.DictReader`` places cells beyond the header under key ``None``.
    Mapping that key to ``\"\"`` would silently drop the surplus values (and
    any money they carry). Refuse before normalization.
    """
    if not isinstance(raw, Mapping):
        raise OnlyWhenCsvError(f"{label} row must be a mapping")
    if None in raw:
        raise OnlyWhenCsvError(
            f"{label} row {row_id} has surplus columns beyond the header"
        )
    return {
        str(key): ("" if value is None else value)
        for key, value in raw.items()
    }


@dataclass(frozen=True)
class CsvWarning:
    """One visible warning attached to a parse / total result."""

    code: str
    message: str
    row_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "row_ids": list(self.row_ids),
        }


@dataclass(frozen=True)
class ChargeRow:
    """One statement charge row (Analyze-only observation)."""

    row_id: str
    date: str
    merchant_alias: str
    category: str
    amount: Decimal
    currency: str
    note: str
    raw_amount: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_id": self.row_id,
            "date": self.date,
            "merchant_alias": self.merchant_alias,
            "category": self.category,
            "amount": _decimal_str(self.amount),
            "currency": self.currency,
            "note": self.note,
            "raw_amount": self.raw_amount,
        }


@dataclass(frozen=True)
class MonthlyTotalRow:
    """One month aggregate row from ``monthly-totals.csv``."""

    row_id: str
    month: str
    total: Decimal
    currency: str
    note: str
    raw_total: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_id": self.row_id,
            "month": self.month,
            "total": _decimal_str(self.total),
            "currency": self.currency,
            "note": self.note,
            "raw_total": self.raw_total,
        }


@dataclass(frozen=True)
class CurrencyTotal:
    """Sum for one currency, with confidence flag."""

    currency: str
    amount: Optional[Decimal]
    confident: bool
    warnings: tuple[CsvWarning, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "currency": self.currency,
            "amount": None if self.amount is None else _decimal_str(self.amount),
            "confident": self.confident,
            "warnings": [w.to_dict() for w in self.warnings],
        }


@dataclass(frozen=True)
class ChargesAnalysis:
    """Parsed charge CSV plus deterministic totals / warnings."""

    schema_version: int
    rows: tuple[ChargeRow, ...]
    warnings: tuple[CsvWarning, ...]
    total: CurrencyTotal

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": "onlywhen.charges_analysis",
            "schema_version": self.schema_version,
            "rows": [r.to_dict() for r in self.rows],
            "warnings": [w.to_dict() for w in self.warnings],
            "total": self.total.to_dict(),
        }


@dataclass(frozen=True)
class MonthlyTotalsAnalysis:
    """Parsed monthly totals CSV plus history vector."""

    schema_version: int
    rows: tuple[MonthlyTotalRow, ...]
    warnings: tuple[CsvWarning, ...]
    history_vector: tuple[Decimal, ...]
    history_months: tuple[str, ...]
    total: CurrencyTotal

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": "onlywhen.monthly_totals_analysis",
            "schema_version": self.schema_version,
            "rows": [r.to_dict() for r in self.rows],
            "warnings": [w.to_dict() for w in self.warnings],
            "history_vector": [_decimal_str(v) for v in self.history_vector],
            "history_months": list(self.history_months),
            "total": self.total.to_dict(),
        }


@dataclass(frozen=True)
class FixturePackAnalysis:
    """Combined November charges + monthly history fixture pack result."""

    schema_version: int
    charges: ChargesAnalysis
    monthly: MonthlyTotalsAnalysis
    november_sum_eur: Optional[Decimal]
    november_confident: bool
    history_matches_handoff: bool
    november_matches_monthly: bool
    warnings: tuple[CsvWarning, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": "onlywhen.fixture_pack_analysis",
            "schema_version": self.schema_version,
            "charges": self.charges.to_dict(),
            "monthly": self.monthly.to_dict(),
            "november_sum_eur": (
                None
                if self.november_sum_eur is None
                else _decimal_str(self.november_sum_eur)
            ),
            "november_confident": self.november_confident,
            "history_matches_handoff": self.history_matches_handoff,
            "november_matches_monthly": self.november_matches_monthly,
            "warnings": [w.to_dict() for w in self.warnings],
        }


def _decimal_str(value: Decimal) -> str:
    return format(value, "f")


# First-pack fixtures are EUR (2 minor digits). Quantize duplicate keys so
# Decimal("12.00"), Decimal("12.0"), and Decimal("12") collide.
_CURRENCY_MINOR_QUANTUM = Decimal("0.01")


def _amount_duplicate_key(amount: Decimal) -> Decimal:
    """Normalize an amount for duplicate detection (currency minor unit)."""
    try:
        return amount.quantize(_CURRENCY_MINOR_QUANTUM)
    except InvalidOperation as exc:
        # Amount-free: never echo the oversize Decimal into the error text.
        raise OnlyWhenCsvError(
            "amount cannot be quantized for duplicate detection"
        ) from exc


def _assert_amount_digit_budget(text: str, *, row_id: str, label: str) -> None:
    """Refuse amount tokens whose ASCII digit count exceeds the bound."""
    digits = 0
    for ch in text:
        if ch.isdigit():
            digits += 1
            if digits > _MAX_AMOUNT_DIGITS:
                raise OnlyWhenCsvError(
                    f"{label} exceeds max digits at {row_id}"
                )


def _require_schema_version(schema_version: int) -> int:
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise OnlyWhenCsvError("schema_version must be a JSON integer")
    if schema_version not in SUPPORTED_CSV_SCHEMA_VERSIONS:
        raise OnlyWhenCsvError(
            f"unsupported csv schema_version: {schema_version}"
        )
    return schema_version


def _clip_cell(value: Any, *, label: str) -> str:
    if value is None:
        raise OnlyWhenCsvError(f"missing required cell {label}")
    if not isinstance(value, str):
        value = str(value)
    if len(value) > _MAX_CELL_CHARS:
        raise OnlyWhenCsvError(
            f"cell {label} exceeds max length {_MAX_CELL_CHARS}"
        )
    return value


def _is_formula_like(raw: str) -> bool:
    stripped = raw.lstrip()
    if not stripped:
        return False
    # Spreadsheet formula injection: leading = / @, or + / - followed by non-digit.
    if stripped.startswith(("=", "@")):
        return True
    if stripped[0] in "+-" and len(stripped) > 1 and not stripped[1].isdigit():
        return True
    return False


def parse_amount_token(
    raw: str, *, row_id: str, label: str = "amount"
) -> tuple[Optional[Decimal], tuple[CsvWarning, ...]]:
    """Parse one amount cell; emit locale / unsupported warnings.

    Dot-decimal forms parse confidently. Comma-decimal locale forms are
    detected (``WARNING_LOCALE_AMOUNT``) and parsed for fixture automation;
    richer bank-format parsers may replace this hook later without changing
    the warning code.
    """
    text = raw.strip()
    warnings: list[CsvWarning] = []
    if _is_formula_like(text):
        warnings.append(
            CsvWarning(
                WARNING_FORMULA_CELL,
                f"{label} looks formula-like; treated as data only",
                (row_id,),
            )
        )
        # Strip a single leading '=' so hostile export forms still parse as data
        # when the remainder is a plain amount; otherwise leave unsupported.
        if text.lstrip().startswith("="):
            text = text.lstrip()[1:].strip()

    if _AMOUNT_DOT.fullmatch(text):
        _assert_amount_digit_budget(text, row_id=row_id, label=label)
        try:
            return Decimal(text), tuple(warnings)
        except InvalidOperation as exc:
            raise OnlyWhenCsvError(f"invalid {label} at {row_id}") from exc

    if _AMOUNT_COMMA_DECIMAL.fullmatch(text):
        warnings.append(
            CsvWarning(
                WARNING_LOCALE_AMOUNT,
                f"{label} uses comma decimal (locale form)",
                (row_id,),
            )
        )
        _assert_amount_digit_budget(text, row_id=row_id, label=label)
        try:
            return Decimal(text.replace(",", ".")), tuple(warnings)
        except InvalidOperation as exc:
            raise OnlyWhenCsvError(f"invalid locale {label} at {row_id}") from exc

    # Amount-free: do not echo the rejected token (may name currency / money).
    warnings.append(
        CsvWarning(
            WARNING_UNSUPPORTED_AMOUNT,
            f"unsupported {label} form; no confident parse",
            (row_id,),
        )
    )
    return None, tuple(warnings)


# --- Warning hooks (callable even when deeper parsers are stubbed) ---------


def warn_duplicate_charge_rows(
    rows: Sequence[ChargeRow],
) -> tuple[CsvWarning, ...]:
    """Hook: identical date/merchant/amount/currency rows → duplicate warning.

    Amounts are compared numerically after quantizing to the currency minor
    unit, so ``12``, ``12.0``, and ``12.00`` count as the same amount.
    """
    seen: dict[tuple[str, str, Decimal, str], str] = {}
    dup_ids: list[str] = []
    for row in rows:
        key = (
            row.date,
            row.merchant_alias,
            _amount_duplicate_key(row.amount),
            row.currency,
        )
        prior = seen.get(key)
        if prior is not None:
            dup_ids.extend([prior, row.row_id])
        else:
            seen[key] = row.row_id
    if not dup_ids:
        return ()
    # Preserve order, unique.
    ordered = tuple(dict.fromkeys(dup_ids))
    return (
        CsvWarning(
            WARNING_DUPLICATE_ROWS,
            "duplicate charge rows detected (same date/merchant/amount/currency)",
            ordered,
        ),
    )


def warn_refund_rows(rows: Sequence[ChargeRow]) -> tuple[CsvWarning, ...]:
    """Hook: negative amounts → refund / credit warning (still summed)."""
    ids = tuple(r.row_id for r in rows if r.amount < 0)
    if not ids:
        return ()
    return (
        CsvWarning(
            WARNING_REFUND,
            "negative amount(s) treated as refund/credit observations",
            ids,
        ),
    )


def warn_locale_amount_rows(
    rows: Sequence[ChargeRow],
) -> tuple[CsvWarning, ...]:
    """Hook: re-scan raw amount cells for locale comma forms."""
    ids: list[str] = []
    for row in rows:
        if _AMOUNT_COMMA_DECIMAL.fullmatch(row.raw_amount.strip()):
            ids.append(row.row_id)
    if not ids:
        return ()
    return (
        CsvWarning(
            WARNING_LOCALE_AMOUNT,
            "locale comma-decimal amount form(s) present",
            tuple(ids),
        ),
    )


def warn_mixed_currency_without_fx(
    currencies: Sequence[str],
    *,
    fx_table: Optional[Mapping[str, Decimal]],
) -> tuple[CsvWarning, ...]:
    """Hook: more than one currency and no FX table → visible warning."""
    unique = tuple(sorted({c.upper() for c in currencies if c}))
    if len(unique) <= 1:
        return ()
    if fx_table:
        return ()
    return (
        CsvWarning(
            WARNING_MIXED_CURRENCY_NO_FX,
            "mixed currencies without FX table; refusing confident total",
            (),
        ),
    )


def warn_formula_like_cells(
    cells: Sequence[tuple[str, str]],
) -> tuple[CsvWarning, ...]:
    """Hook: formula-like cell values are data only (never executed)."""
    ids = tuple(row_id for row_id, raw in cells if _is_formula_like(raw))
    if not ids:
        return ()
    return (
        CsvWarning(
            WARNING_FORMULA_CELL,
            "formula-like cell(s) treated as inert data",
            ids,
        ),
    )


def sum_charge_amounts(
    rows: Sequence[ChargeRow],
    *,
    fx_table: Optional[Mapping[str, Decimal]] = None,
) -> CurrencyTotal:
    """Sum charge amounts with fail-closed mixed-currency behavior.

    Without an FX table, multiple currencies yield ``confident=False`` and
    ``amount=None`` plus ``WARNING_MIXED_CURRENCY_NO_FX``.
    """
    if not rows:
        # Header-only / zero verified rows must not claim a confident €0 total.
        return CurrencyTotal(
            currency="EUR",
            amount=None,
            confident=False,
            warnings=(),
        )

    currencies = tuple(r.currency for r in rows)
    mix_warnings = warn_mixed_currency_without_fx(currencies, fx_table=fx_table)
    unique = sorted({c.upper() for c in currencies})

    if mix_warnings:
        return CurrencyTotal(
            currency=",".join(unique),
            amount=None,
            confident=False,
            warnings=mix_warnings,
        )

    currency = unique[0]
    if fx_table and len(unique) > 1:
        # FX path reserved; first pack has no rates — refuse rather than guess.
        return CurrencyTotal(
            currency=",".join(unique),
            amount=None,
            confident=False,
            warnings=(
                CsvWarning(
                    WARNING_MIXED_CURRENCY_NO_FX,
                    "FX table present but conversion not implemented; "
                    "refusing confident total",
                    (),
                ),
            ),
        )

    total = sum((r.amount for r in rows), Decimal("0.00"))
    return CurrencyTotal(
        currency=currency,
        amount=total,
        confident=True,
        warnings=(),
    )


def _parse_charge_dict(
    raw: Mapping[str, str], *, index: int
) -> tuple[Optional[ChargeRow], tuple[CsvWarning, ...]]:
    row_id = f"charge-{index + 1}"
    date = _clip_cell(raw.get("date", ""), label="date").strip()
    merchant = _clip_cell(
        raw.get("merchant_alias", ""), label="merchant_alias"
    ).strip()
    category = _clip_cell(raw.get("category", ""), label="category").strip()
    raw_amount = _clip_cell(
        raw.get("amount_eur", raw.get("amount", "")), label="amount"
    )
    currency = _clip_cell(raw.get("currency", ""), label="currency").strip().upper()
    note = _clip_cell(raw.get("note", ""), label="note")

    if not date or not merchant or not currency:
        raise OnlyWhenCsvError(f"charge row {row_id} missing required fields")

    amount, amount_warnings = parse_amount_token(
        raw_amount, row_id=row_id, label="amount_eur"
    )
    warnings = list(amount_warnings)
    if amount is None:
        return None, tuple(warnings)

    row = ChargeRow(
        row_id=row_id,
        date=date,
        merchant_alias=merchant,
        category=category,
        amount=amount,
        currency=currency,
        note=note,
        raw_amount=raw_amount,
    )
    return row, tuple(warnings)


def analyze_charges_csv_text(
    text: str,
    *,
    schema_version: int = CURRENT_CSV_SCHEMA_VERSION,
    fx_table: Optional[Mapping[str, Decimal]] = None,
) -> ChargesAnalysis:
    """Parse charge CSV text; compute totals and run warning hooks.

    Uses a strict CSV dialect so unclosed quotes cannot silently absorb later
    rows into a note field, and refuses duplicate headers (DictReader would
    otherwise keep the last column silently).
    """
    _require_schema_version(schema_version)
    if not isinstance(text, str):
        raise OnlyWhenCsvError("charges csv text must be a string")

    reader = _strict_csv_dict_reader(
        text, label="charges csv", allowed=_CHARGES_CSV_KNOWN_COLUMNS
    )
    fieldnames = tuple(reader.fieldnames or ())
    _refuse_ambiguous_amount_columns(
        fieldnames,
        label="charges csv",
        aliases=_CHARGES_AMOUNT_COLUMN_ALIASES,
    )
    _require_financial_columns(
        fieldnames,
        label="charges csv",
        required=_CHARGES_REQUIRED_COLUMNS,
        amount_aliases=_CHARGES_AMOUNT_COLUMN_ALIASES,
    )

    rows: list[ChargeRow] = []
    warnings: list[CsvWarning] = []
    formula_cells: list[tuple[str, str]] = []

    try:
        for index, raw in enumerate(reader):
            if index >= _MAX_ROWS:
                raise OnlyWhenCsvError(f"charges csv exceeds max rows {_MAX_ROWS}")
            row_id = f"charge-{index + 1}"
            # DictReader may yield None values; refuse surplus (None-key) columns.
            normalized = _normalize_strict_csv_row(
                raw, label="charges csv", row_id=row_id
            )
            for key, value in normalized.items():
                if key and _is_formula_like(value):
                    formula_cells.append((row_id, value))
            row, row_warnings = _parse_charge_dict(normalized, index=index)
            warnings.extend(row_warnings)
            if row is not None:
                rows.append(row)
    except csv.Error as exc:
        raise OnlyWhenCsvError(
            "charges csv is malformed (unclosed quotes or bad rows)"
        ) from exc

    warnings.extend(warn_formula_like_cells(formula_cells))
    warnings.extend(warn_duplicate_charge_rows(rows))
    warnings.extend(warn_refund_rows(rows))
    # Locale hook: ensure code fires even if parse_amount_token already warned.
    locale_ids = {
        w.row_ids[i]
        for w in warnings
        if w.code == WARNING_LOCALE_AMOUNT
        for i in range(len(w.row_ids))
    }
    for extra in warn_locale_amount_rows(rows):
        new_ids = tuple(rid for rid in extra.row_ids if rid not in locale_ids)
        if new_ids:
            warnings.append(
                CsvWarning(extra.code, extra.message, new_ids)
            )

    total = sum_charge_amounts(rows, fx_table=fx_table)
    warnings.extend(total.warnings)

    # Deduplicate warning entries by (code, row_ids, message) preserving order.
    seen: set[tuple[str, tuple[str, ...], str]] = set()
    unique_warnings: list[CsvWarning] = []
    for w in warnings:
        key = (w.code, w.row_ids, w.message)
        if key in seen:
            continue
        seen.add(key)
        unique_warnings.append(w)

    # Unparsed / unsupported amount rows must not leave a confident total.
    if any(w.code == WARNING_UNSUPPORTED_AMOUNT for w in unique_warnings):
        total = CurrencyTotal(
            currency=total.currency,
            amount=total.amount,
            confident=False,
            warnings=total.warnings,
        )

    return ChargesAnalysis(
        schema_version=schema_version,
        rows=tuple(rows),
        warnings=tuple(unique_warnings),
        total=total,
    )


def analyze_monthly_totals_csv_text(
    text: str,
    *,
    schema_version: int = CURRENT_CSV_SCHEMA_VERSION,
    fx_table: Optional[Mapping[str, Decimal]] = None,
) -> MonthlyTotalsAnalysis:
    """Parse monthly-totals CSV; expose Jun–Nov history vector.

    Same strict dialect + unique-header gates as ``analyze_charges_csv_text``.
    """
    _require_schema_version(schema_version)
    if not isinstance(text, str):
        raise OnlyWhenCsvError("monthly totals csv text must be a string")

    reader = _strict_csv_dict_reader(
        text, label="monthly totals csv", allowed=_MONTHLY_CSV_KNOWN_COLUMNS
    )
    fieldnames = tuple(reader.fieldnames or ())
    _refuse_ambiguous_amount_columns(
        fieldnames,
        label="monthly totals csv",
        aliases=_MONTHLY_TOTAL_COLUMN_ALIASES,
    )
    _require_financial_columns(
        fieldnames,
        label="monthly totals csv",
        required=_MONTHLY_REQUIRED_COLUMNS,
        amount_aliases=_MONTHLY_TOTAL_COLUMN_ALIASES,
    )

    rows: list[MonthlyTotalRow] = []
    warnings: list[CsvWarning] = []

    try:
        for index, raw in enumerate(reader):
            if index >= _MAX_ROWS:
                raise OnlyWhenCsvError(
                    f"monthly totals csv exceeds max rows {_MAX_ROWS}"
                )
            row_id = f"month-{index + 1}"
            normalized = _normalize_strict_csv_row(
                raw, label="monthly totals csv", row_id=row_id
            )
            month = _clip_cell(normalized.get("month", ""), label="month").strip()
            raw_total = _clip_cell(
                normalized.get("total_eur", normalized.get("total", "")),
                label="total_eur",
            )
            currency = (
                _clip_cell(normalized.get("currency", ""), label="currency")
                .strip()
                .upper()
            )
            note = _clip_cell(normalized.get("note", ""), label="note")
            if not month or not currency:
                raise OnlyWhenCsvError(
                    f"monthly row {row_id} missing required fields"
                )
            amount, amount_warnings = parse_amount_token(
                raw_total, row_id=row_id, label="total_eur"
            )
            warnings.extend(amount_warnings)
            if amount is None:
                continue
            rows.append(
                MonthlyTotalRow(
                    row_id=row_id,
                    month=month,
                    total=amount,
                    currency=currency,
                    note=note,
                    raw_total=raw_total,
                )
            )
    except csv.Error as exc:
        raise OnlyWhenCsvError(
            "monthly totals csv is malformed (unclosed quotes or bad rows)"
        ) from exc

    # Synthetic charge-shaped rows so currency / refund hooks stay uniform.
    as_charges = tuple(
        ChargeRow(
            row_id=r.row_id,
            date=r.month,
            merchant_alias="monthly-total",
            category="aggregate",
            amount=r.total,
            currency=r.currency,
            note=r.note,
            raw_amount=r.raw_total,
        )
        for r in rows
    )
    warnings.extend(warn_refund_rows(as_charges))
    total = sum_charge_amounts(as_charges, fx_table=fx_table)
    warnings.extend(total.warnings)

    history_vector = tuple(r.total for r in rows)
    history_months = tuple(r.month for r in rows)

    seen: set[tuple[str, tuple[str, ...], str]] = set()
    unique_warnings: list[CsvWarning] = []
    for w in warnings:
        key = (w.code, w.row_ids, w.message)
        if key in seen:
            continue
        seen.add(key)
        unique_warnings.append(w)

    # Unparsed / unsupported amount rows must not leave a confident total.
    if any(w.code == WARNING_UNSUPPORTED_AMOUNT for w in unique_warnings):
        total = CurrencyTotal(
            currency=total.currency,
            amount=total.amount,
            confident=False,
            warnings=total.warnings,
        )

    return MonthlyTotalsAnalysis(
        schema_version=schema_version,
        rows=tuple(rows),
        warnings=tuple(unique_warnings),
        history_vector=history_vector,
        history_months=history_months,
        total=total,
    )


def decode_csv_bytes(data: bytes) -> str:
    """Decode CSV bytes as UTF-8 (BOM optional; fail closed on undecodable).

    Uses ``utf-8-sig`` so a leading UTF-8 BOM does not poison the header
    field name (``\\ufeffdate`` → ``date``).
    """
    if not isinstance(data, (bytes, bytearray)):
        raise OnlyWhenCsvError("csv payload must be bytes")
    try:
        return bytes(data).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise OnlyWhenCsvError("csv payload is not valid UTF-8") from exc


def load_csv_text_nofollow(
    workspace: Union[Path, str],
    relpath: str,
    *,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> str:
    """Dirfd-safe read of a workspace-relative CSV → UTF-8 text."""
    try:
        raw = read_workspace_relpath_bytes(
            workspace, relpath, byte_limit=byte_limit
        )
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenCsvError(str(exc)) from exc
    return decode_csv_bytes(raw)


def analyze_fixture_pack(
    workspace: Union[Path, str],
    *,
    november_relpath: str = DEFAULT_NOVEMBER_CHARGES_RELPATH,
    monthly_relpath: str = DEFAULT_MONTHLY_TOTALS_RELPATH,
    schema_version: int = CURRENT_CSV_SCHEMA_VERSION,
    fx_table: Optional[Mapping[str, Decimal]] = None,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> FixturePackAnalysis:
    """Load + analyze the synthetic fixture pack via nofollow reads."""
    _require_schema_version(schema_version)
    charges = analyze_charges_csv_text(
        load_csv_text_nofollow(
            workspace, november_relpath, byte_limit=byte_limit
        ),
        schema_version=schema_version,
        fx_table=fx_table,
    )
    monthly = analyze_monthly_totals_csv_text(
        load_csv_text_nofollow(
            workspace, monthly_relpath, byte_limit=byte_limit
        ),
        schema_version=schema_version,
        fx_table=fx_table,
    )

    november_sum = charges.total.amount if charges.total.confident else None
    november_confident = charges.total.confident and charges.total.amount is not None

    history_matches = _monthly_history_matches_handoff(monthly)

    november_matches_monthly = False
    if november_confident and november_sum is not None:
        nov_monthly = next(
            (r for r in monthly.rows if r.month == "2026-11"),
            None,
        )
        if nov_monthly is not None:
            november_matches_monthly = nov_monthly.total == november_sum

    combined = tuple(charges.warnings) + tuple(monthly.warnings)
    return FixturePackAnalysis(
        schema_version=schema_version,
        charges=charges,
        monthly=monthly,
        november_sum_eur=november_sum,
        november_confident=november_confident,
        history_matches_handoff=history_matches,
        november_matches_monthly=november_matches_monthly,
        warnings=combined,
    )


def handoff_november_sum_matches(
    analysis: Union[ChargesAnalysis, FixturePackAnalysis],
) -> bool:
    """True when November rows confidently total the handoff €39.00."""
    if isinstance(analysis, FixturePackAnalysis):
        return (
            analysis.november_confident
            and analysis.november_sum_eur == HANDOFF_NOVEMBER_SUM_EUR
        )
    return (
        analysis.total.confident
        and analysis.total.amount == HANDOFF_NOVEMBER_SUM_EUR
    )


def _monthly_history_matches_handoff(monthly: MonthlyTotalsAnalysis) -> bool:
    """True when history is a confident EUR match for the handoff series.

    Fail closed when the monthly total is not confident or the currency is
    not EUR, even if the numeric vector and month labels still match.
    """
    return (
        monthly.total.confident
        and monthly.total.currency == "EUR"
        and monthly.history_vector == HANDOFF_HISTORY_EUR
        and monthly.history_months == HANDOFF_HISTORY_MONTHS
    )


def handoff_history_matches(
    analysis: Union[MonthlyTotalsAnalysis, FixturePackAnalysis],
) -> bool:
    """True when history matches the handoff Jun–Nov EUR series confidently."""
    if isinstance(analysis, FixturePackAnalysis):
        return analysis.history_matches_handoff
    return _monthly_history_matches_handoff(analysis)
