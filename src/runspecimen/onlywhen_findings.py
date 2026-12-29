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

Finding claim fields (template-only)
------------------------------------
``Finding.summary``, ``Finding.title``, ``calculation.expression``, and
each ``calculation.steps[].label`` are **not** free text. Each must equal
(after NFKC + whitespace normalization) a surface from the closed
evidence-derived renderer for that field. ``Finding.labels`` is a closed
enum vocabulary (no money / merchant text). Evidence ``merchant_alias``
values are validated at citation construction so they cannot inject
template punctuation or keywords. Builders must emit claim fields through
the renderers. Existing prose money / merchant binders still run afterward
as defense in depth; they do not authorize free-text claim fields.

Prose / serializer gate
-----------------------
Template / enum claim fields still pass through the allowlist + alphanumeric
**skeleton** check (defense in depth) so banned claim phrases such as
\"verified savings\" refuse even when split across fields. Joint checks
(construct / serialize / deserialize): (1) each non-evidence string alone;
(2) full payload-walk concat; (3) prose-only concat in **canonical render
order** (``finding_id``, ``title``, ``summary``, ``labels``, ``expression``,
step labels) plus every contiguous sliding window of that list; (4) ordered
pairs over the payload-walk strings **in both concat directions**.
Renderers must display prose in that canonical order. Reassembly across
3+ non-adjacent, out-of-render-order fields is an accepted residual.
Mentions such as \"Not verified savings\" are intentionally refused.
Digits-for-letters obfuscation is a documented non-goal. Evidence-derived
citation strings (merchant names, dates, row ids) are exempt from the
allowlist because they are bound to source rows and are not free prose;
merchant aliases still fail closed on template-injection shapes.

Parser-independent digit allowlist (prose money backstop)
---------------------------------------------------------
After structural money extraction, free prose is checked again on the NFKC
surface. Blank **only**:

(a) spans of extracted and amount-validated money figures;
(b) tokens that **exactly** equal an allowed citation/row id;
(c) validated calendar dates (digit-bounded) whose match is followed by end
    of text, whitespace, or punctuation from ``. , ; : ! ? ) ]`` that is
    **not** itself followed by a digit (optional whitespace between punct
    and digit). A date directly followed by a digit, or by a separator +
    digit, is not blanked — residual digits refuse.

There is **no** letter-led / ``#``-led identifier blanking and **no** invoice
numeric-ref blanking. Uncited invoice/order numbers in prose refuse; cite
the row id instead (exact id tokens are blanked by (b)).

Then **any remaining digit** refuses, except a standalone integer of
**1–2 digits with no leading zero** whose nearest non-space neighbours are
not a digit, a currency symbol or ISO code, or one of ``. , · ' - /``, and
that is not directly attached to letters. A ``:`` before the integer is
fine (``Summary: 1 merchant``), but id keywords (``order``, ``invoice``,
``inv``, ``ref``, ``reference``, ``receipt``, ``txn``, ``transaction``,
``no``, ``nr``, ``number``, ``id``, ``№``) followed by any run of
whitespace / punctuation (``:``, ``#``, ``.``, ``-``, ``_``, ``/``, ``№``,
Zs/Pd/Po including NBSP) then a 1–2 digit run refuse. Plurals and
word-internal suffixes of those keywords (``Invoices: 42``,
``myinvoice: 42``) also refuse. Three-digit residual integers (``999``,
``12 + 987``) refuse. **Bound count templates are an intentional
exception:** evidence-derived count slots (``across {n} charges``,
``{n} cited statement rows``) may serialize three-or-more-digit counts
when the cited evidence actually has that many rows; those digits are
count-bound, not residual money. This backstop is a digit allowlist —
not money-shape matching.

Displayed money / bare-digit equations (unified pre-blank stream)
-----------------------------------------------------------------
Before digit-allowlist blanking, each prose field is checked on a
**unified operand stream** of every numeric operand on the NFKC surface:
validated money tokens (any wrap) and bare integers/decimals outside
money and calendar-date spans. Gaps that are operators (``+``, ``plus``,
``and``) or equality markers (lexicon below, plus ``=`` / ``≈`` / ``=>`` /
``→`` / ``⇒``) must form a complete equation
``operand (op operand)* (= operand (op operand)*)+``. Every
equality-separated side must evaluate (exact Decimal addition) to the
same value; the leftmost addend multiset must equal the calculation
trace addends or a non-empty sub-multiset. Mixed money/bare chains are
checked jointly. Invariants: (I1) every ``=``/eq-symbol in the field must
be consumed by a validated equation; (I2) an unclassifiable
punctuation gap after an open/completed equation refuses when another
numeric operand follows; (I3/A1) when a field contains money or an
equation, a residual bare 1–2 digit integer is admitted only when
immediately followed by an allowlisted count noun (merchant, charge,
payment, …) — a letter word alone is not enough; (I4/A3) equality lexicon
includes equals/gives/yields/… plus lemma/inflection forms) and C1
letter-stream stem hits **route into equation validation only** — they are
not the safety boundary. **D1 (final):** a field with two or more numeric
values (money, or a bare int not consumed as an A1 count) ACCEPTs only when
every adjacent pair is joined by (a) a fully validated Decimal equation /
chain, (b) a money–merchant list template (``<money> (at|from|for|on|with)
<cited merchant>`` items separated by ``,`` / ``;`` / ``and`` / ``, and``,
with optional leading label and trailing ``.``), (c) a whole-gap safe
connector (across / from / to / vs / versus / or, plus optional articles),
or (d) the existing count templates (``<money> across N <count noun>`` /
``N <count noun> totalling <money>``, via A1 count exclusion). Anything
else REFUSES. **E1:** each list item binds an exact evidence
``(merchant, amount, currency)`` pair (NFKC/casefold merchant; Decimal
equal amount; same currency) — merchant-only membership is not enough.
**E2:** optional leading label (one or two letter words + ``:``) and
trailing ``.`` around the list. Labels with digits or more than two
letter words are an **intentional fail-closed residual** (a digit-bearing
or long label could smuggle a figure) — e.g. ``3 charges: …`` and
``Full payment summary: …`` refuse even when the list body is otherwise
valid. **E3:** exact evidence merchant-alias
spans are masked before lexicon/C1 routing and residual-digit checks.
**E4:** count-template ``N`` must equal distinct cited charges (or
merchants for ``merchant(s)``); totalling/across/total money must equal
the exact sum of cited charges. **E5:** ``per``/``then`` are not safe
connectors; ``from``/``to`` require both amounts on the same merchant in
evidence. **D2:** a sentence boundary never makes a gap safe. **D3:**
lexicon/C1 matching is routing only. Subtraction (spaced ``-`` / ``−``,
``minus``, ``less``), unknown verbal operators, dangling operators, and
incomplete parses refuse.
"""

from __future__ import annotations

import bisect
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date as calendar_date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import AbstractSet, Any, Mapping, Sequence, Optional, Union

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

# Closed finding-summary template kinds (OW-M1-05 owner decision: template-only).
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
_SUMMARY_COUNT_WORDS: dict[int, str] = {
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
# Claim-template money symbols must stay inside the free-text prose allowlist
# (€ / $ / £). Other ISO codes render as bare decimals; currency lives in
# structured fields (``Finding.currency`` / citation currency).
_SUMMARY_CURRENCY_CODE_TO_SYMBOL: dict[str, str] = {
    "EUR": "€",
    "USD": "$",
    "GBP": "£",
}
_ENGLISH_MONTH_NAMES: tuple[str, ...] = (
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
LABEL_CITED_ROWS = "cited_rows"
KNOWN_FINDING_LABELS = frozenset(
    {
        LABEL_UNCERTAIN_MERCHANT_MATCH,
        LABEL_ESTIMATE,
        LABEL_OBSERVATION,
        LABEL_CITED_ROWS,
    }
)

# Merchant-alias template-injection gate (evidence ingestion / Finding).
# Claim fields are closed templates with exact-match validation, so ordinary
# merchant punctuation / tokens (``Total``, ``A+``, ``Café (Lisboa)``, ``:``)
# cannot forge another allowed rendering. Keep only separators/phrases that
# still appear as template clause boundaries (``;``, ``top merchant``,
# ``observation only``) plus money/control/length gates.
_MAX_MERCHANT_ALIAS_CHARS = 80
_ALIAS_FORBIDDEN_CHARS = frozenset({";"})
_ALIAS_FORBIDDEN_PHRASES: tuple[str, ...] = (
    "top merchant",
    "observation only",
)
# One or two fractional digits (``18.0`` / ``18.00``); integers alone stay
# allowed for digit merchants (``3M``, ``Coiffeur 24``).
_ALIAS_MONEY_AMOUNT_RE = re.compile(r"\d+[.,]\d{1,2}")
# ISO 4217 alphabetic codes accepted by Finding.currency (first-pack subset).
# Defined before the alias money gate so the code↔amount regex covers every
# known code (not a hardcoded subset that leaves CAD/AUD/… ungated).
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
# Money+ISO-code adjacency after NFKC (linear; no nested overlap).
# Non-alnum edges (not ``\b``) so ``_USD_`` / ``99 _USD_`` refuse while
# ``Euronics``, ``1 Euro Shop``, and ``USD Cafe`` stay intact. Letter-prefixed
# ISO+digit surfaces (``paidusd999`` / ``PAIDUSD999``) refuse when the
# alphabetic prefix is a money verb; ordinary words that merely end in an
# ISO code (``Coiffeur 24`` / ``COIFFEUR 24``) stay intact. Separator is any
# run of non-alphanumerics (including empty / ``=`` / ``,``) so glued and
# exotic seps share one rule. Digit→ISO also allows one intervening
# preposition (``999 in USD``). Suffix arm omits a leading lookbehind so
# ``12EUR`` still matches.
def _iso4217_case_variants_with_uppercase(code: str) -> tuple[str, ...]:
    """All case spellings of *code* that contain at least one uppercase letter."""
    upper = code.upper()
    variants: list[str] = []
    # Bitmask over three letters; skip 0 (all lowercase).
    for mask in range(1, 1 << len(upper)):
        chars = [
            ch.upper() if mask & (1 << (len(upper) - 1 - index)) else ch.lower()
            for index, ch in enumerate(upper)
        ]
        variants.append("".join(chars))
    return tuple(variants)


_ALIAS_CURRENCY_CODES_ALT = "(?:{})".format(
    "|".join(re.escape(code) for code in sorted(KNOWN_ISO4217_CODES))
)
_ALIAS_CURRENCY_CODES_NONEMPTY_UPPER = "(?:{})".format(
    "|".join(
        re.escape(variant)
        for code in sorted(KNOWN_ISO4217_CODES)
        for variant in _iso4217_case_variants_with_uppercase(code)
    )
)
# Bounded any-non-alnum sep (symbol arms).
_ALIAS_CURRENCY_SEP = r"[^a-zA-Z0-9]{0,3}"
# Unbounded any-non-alnum sep for code↔amount (empty / space / ``=`` / ``,`` / …).
_ALIAS_CURRENCY_ANY_SEP = r"[^A-Za-z0-9]*"
# Exact ordinary non-currency merchant words (casefolded) that may follow a
# digit amount as Titlecase ISO + lowercase letter tail. Fail-closed: any
# other digit+ISO+letters surface refuses (incl. compounds/plurals like
# ``UsdMonthlyFee`` / ``Cadfees`` / ``Usdplans``).
_ALIAS_ISO_ORDINARY_MERCHANT_WORDS: frozenset[str] = frozenset(
    {
        "cadence",
        "audible",
        "audio",
        "audit",
        "audience",
        "cadillac",
        "cadet",
        "eurostore",
        "euronics",
        "eurostar",
        "audia",
        "audi",
    }
)
# Bare currency-name tokens after a digit amount (``999 Euro`` / ``999 Euros``).
# Plural ``Euros`` after a digit always refuses. Singular ``Euro`` after a
# digit refuses unless followed only by an explicit small retail/venue noun
# from ``_ALIAS_EURO_MERCHANT_NOUNS`` (``1 Euro Shop``). Compounds like
# ``Eurostore`` / ``Euronics`` use ``_ALIAS_ISO_ORDINARY_MERCHANT_WORDS``.
_ALIAS_BARE_CURRENCY_NAME_WORDS: frozenset[str] = frozenset({"euro", "euros"})
# Explicit retail/venue nouns that may follow singular ``Euro`` after a digit.
# Fail-closed: any other trailing token (``Total`` / ``Charges`` / ``Refund`` /
# ``Monthly Fee``) or bare ``Euro`` refuses. Whitespace includes Unicode Zs
# (``\xa0``) via ``\s``.
_ALIAS_EURO_MERCHANT_NOUNS: frozenset[str] = frozenset(
    {
        "shop",
        "store",
        "market",
        "mart",
        "outlet",
        "cafe",
        "bakery",
        "bar",
        "grill",
        "hotel",
        "inn",
        "park",
        "star",
    }
)
_ALIAS_EURO_MERCHANT_NOUN_AFTER_RE = re.compile(
    r"\s+([A-Za-z]+)\s*\Z", re.UNICODE
)
# Alphabetic prefixes that turn ``prefix + ISO + digit`` into a money surface
# (``paidusd999`` / ``PAIDUSD 12``). Ordinary words ending in ISO letters
# (``coiffeur`` / ``COIFFEUR``) are not in this set.
_ALIAS_CURRENCY_MONEY_LETTER_PREFIXES: frozenset[str] = frozenset(
    {
        "paid",
        "pay",
        "pays",
        "paying",
        "payment",
        "payments",
        "only",
        "cost",
        "costs",
        "price",
        "priced",
        "due",
        "owe",
        "owed",
        "owes",
        "tip",
        "tax",
        "fee",
        "net",
        "gross",
        "total",
        "totals",
        "amount",
        "amounts",
        "amt",
        "bill",
        "bills",
        "billed",
        "charge",
        "charges",
        "charged",
        "spend",
        "spent",
        "debit",
        "debited",
        "debits",
        "credit",
        "credited",
        "credits",
        "refund",
        "refunded",
        "balance",
        "balances",
        "balanced",
        "balancing",
        # Debt hosts fused to ISO+digit (``Debtusd999`` / ``DEBTUSD999``).
        "debt",
        "debts",
    }
)
# Letter-run + ISO + sep + digit. Filtered so money-verb prefixes refuse
# while uniform-case ordinary words that merely end in ISO letters
# (``COIFFEUR`` / ``CHEVRON`` / ``FLEUR`` / ``Coiffeur``) stay intact.
# Mixed-case embeddings (``ShopEUR``) and short hosts (``xEUR``) refuse.
_ALIAS_CURRENCY_LETTER_PREFIX_ISO_RE = re.compile(
    rf"(?P<money_prefix>[A-Za-z]+)(?P<prefix_iso>{_ALIAS_CURRENCY_CODES_ALT})"
    rf"{_ALIAS_CURRENCY_ANY_SEP}\d",
    re.IGNORECASE,
)
# Optional label/preposition between a digit amount and an ISO code.
# Covers ``999 in USD``, ``999 of EUR``, ``999 (currency USD)``, ``999 using USD``,
# money-noun bridges (``999 due in USD`` / ``USD fee 999``), and composed
# runs (``999 denominated in USD`` / ``999 in USDMonthly``). Broader
# ISO↔digit alphabetic bridges (``USD tax999`` / ``999 tip USD``) are
# handled by the structural linear scanner below — not by widening this
# alternation into open ``[A-Za-z]+`` (which backtracks catastrophically).
_ALIAS_CURRENCY_AMOUNT_PREP_ALT = (
    r"(?:in|of|as|using|with|via|for|currency|currencies|code|codes|"
    r"iso|denomination|denominated|priced|quoted|"
    r"due|fee|fees|amount|amounts|owed|owing|balance|balances|"
    r"payment|payments|cost|costs|price|prices)"
)
# One or more prep/label tokens between a digit amount and the ISO code.
# Separators are optional so glued bridges (``999feeUSD`` / ``999dueinUSD``)
# refuse like spaced ``999 fee USD`` / ``999 due in USD``.
_ALIAS_CURRENCY_AMOUNT_PREP_RUN = (
    rf"(?:[^A-Za-z0-9]*{_ALIAS_CURRENCY_AMOUNT_PREP_ALT})+[^A-Za-z0-9]*"
)
# ISO + money-noun label + digit (``USD fee 999`` / ``USDfee999`` /
# ``EUR amount 12`` / ``usdFEE999``). Separators optional so glued
# ``ISO + label + digits`` cannot bypass the spaced form.
_ALIAS_CURRENCY_ISO_LABEL_DIGIT_RUN = (
    rf"(?:[^A-Za-z0-9]*{_ALIAS_CURRENCY_AMOUNT_PREP_ALT})+[^A-Za-z0-9]*"
)
_ALIAS_CURRENCY_CODE_AMOUNT_RE = re.compile(
    rf"(?:"
    # Word-boundary ISO before a digit (``USD 12`` / ``PAID USD12`` after space).
    rf"(?<![a-zA-Z0-9]){_ALIAS_CURRENCY_CODES_ALT}"
    rf"{_ALIAS_CURRENCY_ANY_SEP}\d|"
    # ISO + money-noun label run + digit (``USD fee 999``).
    rf"(?<![a-zA-Z0-9]){_ALIAS_CURRENCY_CODES_ALT}"
    rf"{_ALIAS_CURRENCY_ISO_LABEL_DIGIT_RUN}\d|"
    # Digit + (direct sep *or* prep/label run) + ISO + optional letter suffix.
    # Composes intervening prepositions with trailing billing suffixes so
    # ``999 in USD``, ``999 due in USD``, ``999 denominated in USD``, and
    # ``999 in USDMonthly`` share one scanner. Empty suffix keeps ``USD Cafe``
    # intact via the non-alnum boundary; non-empty suffixes feed
    # ``_alias_currency_letter_suffix_is_money`` (``12 Cadence`` / ``999USDMonthly``).
    rf"\d+(?:[.,]\d+)*"
    rf"(?P<iso_sep>{_ALIAS_CURRENCY_ANY_SEP}|{_ALIAS_CURRENCY_AMOUNT_PREP_RUN})"
    rf"(?P<iso_code>{_ALIAS_CURRENCY_CODES_ALT})"
    rf"(?P<iso_suffix>[A-Za-z]*)"
    rf")",
    re.IGNORECASE,
)
# Venue / retail nouns that may sit between an ISO code and a trailing store
# number without forming a money surface (``USD Cafe 12`` / ``EUR Shop 24``).
# Fail-closed: any other alphabetic bridge (tax/tip/vat/fee/…) refuses.
_ALIAS_ISO_DIGIT_BRIDGE_MERCHANT_NOUNS: frozenset[str] = frozenset(
    _ALIAS_EURO_MERCHANT_NOUNS
    | {
        "pub",
        "restaurant",
        "bistro",
        "diner",
        "deli",
        "kitchen",
        "gallery",
        "studio",
        "pharmacy",
        "clinic",
        "salon",
        "spa",
        "gym",
        "fitness",
        "alps",
        "plaza",
        "mall",
        "boutique",
        "atelier",
    }
)
# Cap alphabetic bridge tokens / length for the linear ISO↔digit scanner.
# The short window keeps ISO→digit merchant-noun carve-outs cheap; digit→ISO
# money detection continues across the full remaining line/clause in O(n)
# (see ``_alias_has_structural_iso_alpha_digit_bridge``) so long filler runs
# like ``999 a b c … USD`` and prep runs like
# ``999 payable at the counter in USD`` still refuse.
_ALIAS_ISO_DIGIT_BRIDGE_MAX_TOKENS = 4
_ALIAS_ISO_DIGIT_BRIDGE_MAX_TOKEN_LEN = 24
# Digit↔symbol with the same bounded sep (covers ``12-€``, ``€-12``, ``£/12``).
_ALIAS_CURRENCY_SYMBOL_CLASS = r"€$£¥₹₩"
_ALIAS_CURRENCY_SYMBOL_AMOUNT_RE = re.compile(
    rf"(?:[{_ALIAS_CURRENCY_SYMBOL_CLASS}]{_ALIAS_CURRENCY_SEP}\d|"
    rf"\d+(?:[.,]\d+)*{_ALIAS_CURRENCY_SEP}[{_ALIAS_CURRENCY_SYMBOL_CLASS}])"
)
_ALIAS_CURRENCY_SYMBOLS = frozenset("€$£¥₹₩")

# Closed title template kinds.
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

# Closed note-step label for uncertain findings.
STEP_LABEL_UNCERTAIN_MERCHANT_MATCH = "Uncertain merchant match"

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
    # Verb forms (``We guarantee savings``) — substring of ``weguaranteesavings``.
    ("guaranteesavings", "guarantee savings"),
    ("guaranteesaving", "guarantee saving"),
    # Promissory / advice claim shapes that must not ride in merchant aliases.
    ("guaranteedtosave", "guaranteed to save"),
    ("guaranteedsave", "guaranteed save"),
    ("savingsareguaranteed", "savings are guaranteed"),
    ("savingareguaranteed", "saving are guaranteed"),
    ("savingsguaranteed", "savings guaranteed"),
    ("savingguaranteed", "saving guaranteed"),
)

# Letter-token stems for order/gap-insensitive savings-guarantee co-occurrence
# (``100% savings guaranteed``, ``we guarantee your savings``). Exact tokens
# only — short stems like ``save`` must not match inside unrelated words.
_PROMISSORY_CLAIM_WORDS: frozenset[str] = frozenset(
    {
        "guarantee",
        "guaranteed",
        "guarantees",
        "guaranteeing",
        "promised",
        "promise",
        "promises",
        "promising",
        "verified",
        "verify",
        "verifies",
        "verifying",
        "proven",
        "prove",
        "proves",
        "proving",
    }
)
_SAVE_CLAIM_WORDS: frozenset[str] = frozenset(
    {
        "save",
        "saving",
        "savings",
        "saved",
        "saves",
    }
)
# Alias-only claim stems (exact tokens + longer-stem substrings / skeletons).
# Closes independent save / guarantee / subscription / cancel wording on every
# builder path; ``Savings Bank`` is intentionally refused.
_ALIAS_CLAIM_STEMS_EXACT: frozenset[str] = frozenset(
    _SAVE_CLAIM_WORDS
    | {
        "guarantee",
        "guaranteed",
        "guarantees",
        "guaranteeing",
        "subscription",
        "subscriptions",
        "cancel",
        "cancels",
        "canceled",
        "cancelled",
        "cancellable",
        "cancelable",
        "cancellation",
        "cancellations",
    }
)
_ALIAS_CLAIM_STEMS_SUBSTR: frozenset[str] = frozenset(
    {
        "savings",
        "saving",
        "guarantee",
        "subscription",
        "cancel",
    }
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
_MAX_ROW_IDS_PER_STEP = 256
_MAX_GENERIC_LIST = 256
# Bound prose money integer digits before Decimal ops (P3-3: no figure leak).
_MAX_PROSE_MONEY_INT_DIGITS = 18
# Joint skeleton work is near-linear (full concat + banned-skeleton
# straddles). Cap collected strings and total characters so worst-case
# findings stay bounded after row_ids are excluded from the walk
# (row_ids are bound separately).
_MAX_PAYLOAD_SKELETON_STRINGS = 512
_MAX_JOINT_SKELETON_CHARS = 64 * 1024
_CURRENCY_MINOR_QUANTUM = Decimal("0.01")
_HANDOFF_NOVEMBER_MONTH = 11
_HANDOFF_NOVEMBER_YEAR = 2026
_HANDOFF_NOVEMBER_CURRENCY = "EUR"
# Citation dates are strict real calendar YYYY-MM-DD only (no opaque prose).
_ISO_CALENDAR_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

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
# Calculation ``row_ids`` are bound to evidence separately; including them in
# the joint skeleton makes NxN note steps quadratic/cubic and DoS-prone.
_SKELETON_EXEMPT_PARENT_KEYS = frozenset({"row_ids"})

# Strict finding_id pattern (lowercase path-safe id, length-capped).
_FINDING_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
# Money shapes inside finding_id must refuse without echoing the amount.
# Covers decimals (``paid-999.00-usd`` / ``paid-999.0-usd``) and
# integer-amount+ISO tails (``paid-999-usd``).
# Finding-id money shapes: digit↔ISO in either order, with ``-`` / ``_`` /
# ``/`` / empty separators, including single-digit amounts (``paid-9-usd``)
# and glued forms (``paid-999usd``). ISO list tracks ``KNOWN_ISO4217_CODES``.
_FINDING_ID_ISO_ALT = "|".join(
    re.escape(code.casefold()) for code in sorted(KNOWN_ISO4217_CODES)
)
# Money-verb hosts that may glue directly onto finding-id amounts / ISOs
# (``paid999usd`` / ``paidusd999``) without a non-alnum left edge.
_FINDING_ID_MONEY_VERBS_ALT = (
    r"paid|pay|pays|paying|payment|payments|owe|owed|owes|owing|due|"
    r"cost|costs|price|priced|bill|bills|billed|charge|charges|charged|"
    r"debit|debited|debits|credit|credited|credits|refund|refunded|"
    r"balance|balances|spend|spent|debt|debts|fee|fees|tax|tip|net|gross|"
    r"total|totals|amount|amounts|amt"
)
_FINDING_ID_MONEY_RE = re.compile(
    rf"\d+\.\d+|"
    # Period separators are legal in finding ids, so money shapes must
    # treat ``.`` like ``-`` / ``_`` (``paid-999.usd`` / ``paid.usd.999``).
    rf"(?<![a-z0-9])(?:{_FINDING_ID_ISO_ALT})[-_/.]*\d+(?:[.,]\d+)?(?![a-z0-9])|"
    rf"(?<![a-z0-9])\d+(?:[.,]\d+)?[-_/.]*(?:{_FINDING_ID_ISO_ALT})(?![a-z0-9])|"
    rf"(?<![a-z0-9])\d+(?:[.,]\d+)?(?:{_FINDING_ID_ISO_ALT})(?![a-z0-9])|"
    rf"(?<![a-z0-9])(?:{_FINDING_ID_ISO_ALT})\d+(?:[.,]\d+)?(?![a-z0-9])|"
    # Glued money-verb + amount + ISO / money-verb + ISO + amount
    # (``paid999usd`` / ``paidusd999``) — no non-alnum left edge required.
    rf"(?:{_FINDING_ID_MONEY_VERBS_ALT})\d+(?:[.,]\d+)?(?:{_FINDING_ID_ISO_ALT})|"
    rf"(?:{_FINDING_ID_MONEY_VERBS_ALT})(?:{_FINDING_ID_ISO_ALT})\d+(?:[.,]\d+)?",
    re.IGNORECASE,
)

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
        # Length / emptiness first (cheap, value-free) so oversized paths never
        # reach schema validation that echoes the input.
        if not isinstance(self.source_relpath, str) or not self.source_relpath:
            raise OnlyWhenFindingError("source_relpath must be a non-empty string")
        if "\x00" in self.source_relpath:
            raise OnlyWhenFindingError("source_relpath must not contain NUL bytes")
        if len(self.source_relpath) > _MAX_STRING_CHARS:
            raise OnlyWhenFindingError(
                f"source_relpath exceeds max length {_MAX_STRING_CHARS} characters"
            )
        # Validate source at construction (not only on deserialize/bind).
        # Evidence-derived strings (merchant/date/row_id) are NOT free prose:
        # no allowlist / skeleton here — they must match bound CSV rows.
        try:
            normalized = validate_onlywhen_relpath(
                self.source_relpath, label="source_relpath"
            )
        except (OnlyWhenSchemaError, PathEscapeError, TypeError, ValueError):
            raise OnlyWhenFindingError("invalid source_relpath") from None
        if normalized != self.source_relpath:
            object.__setattr__(self, "source_relpath", normalized)
        for label, value in (
            ("row_id", self.row_id),
            ("date", self.date),
        ):
            if not isinstance(value, str) or not value:
                raise OnlyWhenFindingError(f"{label} must be a non-empty string")
            if "\x00" in value:
                raise OnlyWhenFindingError(f"{label} must not contain NUL bytes")
            if len(value) > _MAX_STRING_CHARS:
                raise OnlyWhenFindingError(
                    f"{label} exceeds max length {_MAX_STRING_CHARS} characters"
                )
        object.__setattr__(
            self,
            "merchant_alias",
            _assert_merchant_alias_safe(self.merchant_alias),
        )
        if not isinstance(self.currency, str) or not self.currency:
            raise OnlyWhenFindingError("evidence.currency must be a non-empty string")
        if len(self.currency) > _MAX_STRING_CHARS:
            raise OnlyWhenFindingError(
                f"evidence.currency exceeds max length {_MAX_STRING_CHARS} characters"
            )
        _require_citation_date(self.date, "evidence.date")
        currency_v = _require_currency_code(self.currency, "evidence.currency")
        if currency_v != self.currency:
            object.__setattr__(self, "currency", currency_v)
        # Always assign: Decimal("0") == Decimal("0.00") but must normalize.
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


@dataclass(frozen=True)
class CalculationStep:
    """One step in a finding's calculation trace."""

    op: str
    label: str
    amount: Optional[Decimal] = None
    currency: Optional[str] = None
    row_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        op_v = _require_str(self.op, "calculation.step.op")
        if op_v not in _KNOWN_CALC_OPS:
            raise OnlyWhenFindingError(f"unknown calculation op {op_v!r}")
        if not isinstance(self.row_ids, tuple):
            raise OnlyWhenFindingError("calculation.step.row_ids must be a tuple")
        if len(self.row_ids) > _MAX_ROW_IDS_PER_STEP:
            raise OnlyWhenFindingError(
                f"calculation.step.row_ids exceeds max {_MAX_ROW_IDS_PER_STEP}"
            )
        if len(self.row_ids) != len(set(self.row_ids)):
            raise OnlyWhenFindingError(
                "calculation.step.row_ids must not contain duplicates"
            )
        for rid in self.row_ids:
            if not isinstance(rid, str) or not rid:
                raise OnlyWhenFindingError(
                    "calculation.step.row_id must be a non-empty string"
                )
            if len(rid) > _MAX_STRING_CHARS:
                raise OnlyWhenFindingError(
                    "calculation.step.row_id exceeds max length "
                    f"{_MAX_STRING_CHARS} characters"
                )
        if self.amount is not None:
            object.__setattr__(
                self,
                "amount",
                _require_money_amount(self.amount, "calculation.step.amount"),
            )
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
    result_amount: Optional[Decimal]
    result_currency: str
    steps: tuple[CalculationStep, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.steps, tuple):
            raise OnlyWhenFindingError("calculation.steps must be a tuple")
        if len(self.steps) > _MAX_STEPS:
            raise OnlyWhenFindingError(f"calculation.steps exceeds max {_MAX_STEPS}")
        if self.result_amount is not None:
            object.__setattr__(
                self,
                "result_amount",
                _require_money_amount(
                    self.result_amount, "calculation.result_amount"
                ),
            )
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
    amount: Optional[Decimal]
    evidence: tuple[EvidenceCitation, ...]
    calculation: CalculationTrace
    labels: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # Enforce on direct construction and dataclasses.replace(), not only
        # make_finding / assert_evidence_bound. Bounds before prose/joint scans.
        _require_schema_version(self.schema_version)
        if not isinstance(self.evidence, tuple):
            raise OnlyWhenFindingError("evidence must be a tuple of citations")
        if not self.evidence:
            raise OnlyWhenFindingError("finding must cite at least one evidence row")
        if len(self.evidence) > _MAX_EVIDENCE:
            raise OnlyWhenFindingError(f"evidence exceeds max {_MAX_EVIDENCE}")
        _assert_unique_citation_row_ids(self.evidence)
        if not isinstance(self.labels, tuple):
            raise OnlyWhenFindingError("labels must be a tuple of strings")
        if len(self.labels) > _MAX_LABELS:
            raise OnlyWhenFindingError(f"labels exceeds max {_MAX_LABELS}")
        if not isinstance(self.calculation, CalculationTrace):
            raise OnlyWhenFindingError("calculation must be a CalculationTrace")
        if len(self.calculation.steps) > _MAX_STEPS:
            raise OnlyWhenFindingError(f"calculation.steps exceeds max {_MAX_STEPS}")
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
        _assert_uncertain_kind_certainty_labels(
            kind=kind_v, certainty=certainty_v, labels=self.labels
        )
        currency_v = _require_currency_code(self.currency, "currency")
        if currency_v != self.currency:
            object.__setattr__(self, "currency", currency_v)
        # P3-2: type/length before money extraction (None / oversized prose).
        _require_str(self.title, "title")
        _require_str(self.summary, "summary")
        for index, lab in enumerate(self.labels):
            _require_str(lab, f"labels[{index}]")
        if self.amount is not None:
            object.__setattr__(
                self, "amount", _require_money_amount(self.amount, "amount")
            )
        _assert_finding_invariants(self)

    def to_dict(self) -> dict[str, Any]:
        """Serialize; re-run construction invariants (bypass-resistant)."""
        _assert_finding_invariants(self)
        payload = _finding_payload_dict(self)
        # Defence in depth: payload-wide skeleton walk + joint concat.
        _assert_payload_skeleton_except_evidence(payload)
        return payload


def _decimal_str(value: Decimal) -> str:
    return format(value, "f")


def _require_money_amount(value: Decimal, label: str) -> Decimal:
    """Require a finite, non-negative, cent-aligned Decimal money amount."""
    if not isinstance(value, Decimal):
        raise OnlyWhenFindingError(f"{label} must be a Decimal")
    if not value.is_finite():
        raise OnlyWhenFindingError(f"{label} must be a finite decimal")
    try:
        quantized = value.quantize(_CURRENCY_MINOR_QUANTUM)
    except InvalidOperation:
        # Amount-free: never echo the Decimal (or its cause) into the error.
        raise OnlyWhenFindingError("amount cannot be quantized") from None
    # Refuse sub-cent inputs so displayed addends cannot disagree with results.
    if quantized != value:
        raise OnlyWhenFindingError(
            f"{label} must be a multiple of {_CURRENCY_MINOR_QUANTUM} (no sub-cent)"
        )
    if quantized < 0:
        raise OnlyWhenFindingError(f"{label} must not be negative")
    # Decimal("-0.00") compares equal to 0 but is signed; refuse and normalize.
    if quantized == 0 and quantized.is_signed():
        raise OnlyWhenFindingError(f"{label} must not be signed zero")
    if quantized == 0:
        return Decimal("0.00")
    return quantized


def _quantize_money(value: Decimal) -> Decimal:
    """Quantize a money amount; refuse non-finite / negative / sub-cent values."""
    return _require_money_amount(value, "amount")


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
        return _require_money_amount(obj, label)
    if isinstance(obj, bool) or not isinstance(obj, (str, int)):
        raise OnlyWhenFindingError(f"{label} must be a decimal string or int")
    try:
        parsed = Decimal(str(obj))
    except (InvalidOperation, ValueError):
        # Do not echo the rejected value (amounts / long tokens).
        raise OnlyWhenFindingError(f"invalid {label}") from None
    return _require_money_amount(parsed, label)


def _require_optional_decimal(obj: Any, label: str) -> Optional[Decimal]:
    if obj is None:
        return None
    return _require_decimal(obj, label)


def _assert_uncertain_kind_certainty_labels(
    *,
    kind: str,
    certainty: str,
    labels: Sequence[str],
) -> None:
    """Factory consistency: uncertain kind/certainty/label must agree.

    Bidirectional: any one of kind, certainty, or the uncertain label
    requires the other two to match. Estimates must be visibly labeled
    (F06 / agent-permissions-brief) and cannot present as observation-only.
    """
    has_label = LABEL_UNCERTAIN_MERCHANT_MATCH in labels
    uncertain = (
        kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH
        or certainty == CERTAINTY_UNCERTAIN_MERCHANT_MATCH
        or has_label
    )
    if uncertain:
        if kind != FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
            raise OnlyWhenFindingError(
                "uncertain_merchant_match label/certainty requires matching kind"
            )
        if certainty != CERTAINTY_UNCERTAIN_MERCHANT_MATCH:
            raise OnlyWhenFindingError(
                "uncertain_merchant_match findings require matching certainty"
            )
        if not has_label:
            raise OnlyWhenFindingError(
                "uncertain_merchant_match findings require "
                f"{LABEL_UNCERTAIN_MERCHANT_MATCH!r} in labels"
            )
        return
    if certainty == CERTAINTY_ESTIMATE:
        if LABEL_ESTIMATE not in labels:
            raise OnlyWhenFindingError(
                "estimate certainty requires the estimate label"
            )
        # Observation-only display conflicts with F06 visibility.
        if labels and set(labels) <= {LABEL_OBSERVATION, LABEL_CITED_ROWS}:
            raise OnlyWhenFindingError(
                "estimate certainty cannot display as observation-only"
            )


def _assert_finding_arithmetic_invariant(
    finding: Finding,
    *,
    cited_amounts: Optional[Sequence[Decimal]] = None,
    cited_currencies: Optional[Sequence[str]] = None,
) -> None:
    """Structural amount/currency invariant (construct / replace / bind).

    Currencies: ``Finding.currency``, ``result_currency``, every step
    currency (when set), and every citation currency must be identical.

    Addends: each ``addend`` cites exactly one ``row_id``, carries an
    amount equal to that citation, and the addend ``row_id`` multiset
    matches evidence 1:1.

    When ``finding.amount`` is set (observed / totaled findings):
      ``amount == result_amount == sum(addends)`` (if any) ``==`` each
      ``sum`` step amount (when set) ``==`` sum of cited amounts.
      ``result_amount`` is required. Note-only traces (no addend/sum)
      may carry an amount only with **exactly one** citation equal to
      that amount.

    Amount-less findings (``amount is None``) keep looser semantics but
    still refuse inflated ``result_amount`` / ``sum`` step amounts that
    disagree with the cited sum, and still require currency identity.
    """
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("finding must be a Finding")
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
            "calculation.result_currency must match finding.currency "
            f"({calculation.result_currency!r} != {expected_ccy!r})"
        )
    for index, ccy in enumerate(currencies):
        if ccy != expected_ccy:
            raise OnlyWhenFindingError(
                f"evidence[{index}] currency must match finding.currency "
                f"({ccy!r} != {expected_ccy!r})"
            )
    for index, step in enumerate(calculation.steps):
        if step.currency is not None and step.currency.upper() != expected_ccy:
            raise OnlyWhenFindingError(
                f"calculation.steps[{index}].currency must match "
                f"finding.currency ({step.currency!r} != {expected_ccy!r})"
            )

    addend_steps = [s for s in calculation.steps if s.op == _CALC_OP_ADDEND]
    sum_steps = [s for s in calculation.steps if s.op == _CALC_OP_SUM]
    note_steps = [s for s in calculation.steps if s.op == _CALC_OP_NOTE]
    evidence_by_id = {
        cite.row_id: (cite, amounts[i]) for i, cite in enumerate(evidence)
    }
    cited_row_id_set = {cite.row_id for cite in evidence}
    cited_sum = sum(amounts, Decimal("0.00"))

    # Every step row_id (including notes) must be empty or ⊆ evidence ids.
    # Enforced on construct / replace / serialize / deserialize, not only bind.
    for index, step in enumerate(calculation.steps):
        for rid in step.row_ids:
            if rid not in cited_row_id_set:
                raise OnlyWhenFindingError(
                    f"calculation.steps[{index}] cites row_id {rid!r} "
                    "not present in evidence"
                )

    # Note-step amounts must be None, or equal the sum of the note's own
    # cited row amounts when row_ids are present. Notes without row_ids may
    # still carry finding.amount / result_amount / any cited amount.
    allowed_note_amounts = set(amounts)
    if finding.amount is not None:
        allowed_note_amounts.add(finding.amount)
    if calculation.result_amount is not None:
        allowed_note_amounts.add(calculation.result_amount)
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
        if step.amount not in allowed_note_amounts:
            raise OnlyWhenFindingError(
                f"calculation.steps[{index}] note amount must be None or "
                "equal finding.amount, result_amount, or a cited evidence "
                "amount"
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
                    f"calculation addend cites row_id {rid!r} not present "
                    "in evidence"
                )
            _cite, expected_amount = bound
            if step.amount != expected_amount:
                raise OnlyWhenFindingError(
                    f"calculation addend amount for {rid!r} must equal cited "
                    "evidence amount"
                )
            addend_sum += step.amount
        if len(addend_ids) != len(set(addend_ids)):
            raise OnlyWhenFindingError(
                "calculation addends reuse a row_id more than once"
            )
        evidence_ids = [cite.row_id for cite in evidence]
        if sorted(addend_ids) != sorted(evidence_ids):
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
                    f"calculation.steps[{index}] sum amount must equal "
                    f"{label}"
                )
            if step.row_ids and step.amount is not None:
                # Unique cited rows must actually sum to the step amount
                # (no under-cite of a €12 row for a €39 sum).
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
            # Note-only / empty-trace with an amount: single citation only.
            if len(evidence) != 1:
                raise OnlyWhenFindingError(
                    "note-only findings with an amount must cite exactly "
                    "one evidence row"
                )
        return

    # Amount-less: still refuse inflated result / sum steps vs cited sum.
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
            # Same under-cite gate as ``_assert_target`` (amount-less path).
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


# --- Prose money-figure parser (whole-token; fail closed on ambiguity) -----
#
# Structural money token (not form-by-form patches):
#   [sign?] [currency?] [sign?] NUMBER [sign?] [currency?] [sign?]
# with parentheses as wrapping signs. Any sign anywhere in the expanded
# token refuses (domain is non-negative). Currency markers include known
# ISO 4217 letter codes, unknown uppercase 3-letter tokens (refuse),
# ``€`` / ``$`` / ``£`` / ``¥`` / ``₹`` / ``₩``, and letter-glued dollars
# (``US$``, ``CA$``, ``A$``, ``HK$``, ``NZ$``). When a marker is present it
# must match ``finding.currency`` (unknown markers refuse).
#
# Money scanning runs on the **same NFKC-normalized text** the prose
# allowlist checks, so fullwidth / compatibility hyphens cannot bypass
# sign detection. Sign characters are derived from Unicode (all ``Pd``
# dashes, ``U+2212``, and any code point whose NFKC form is ``-`` or
# ``+``) — not a hand-maintained shortlist.
#
# A span counts as money when the expanded token has a currency marker, or
# the number is two-decimal / grouped. Patterns use ASCII digits ``[0-9]``
# only. Identifier-glued hyphens (``charge-99.00``), dates, and version
# contexts are excluded.
_PROSE_GROUP_CHARS = "\u00a0\u2009\u202f'\u2019\u2018"
_PROSE_GROUP_CLASS = r"\s\u00a0\u2009\u202f'\u2019\u2018.,"


def _derive_prose_sign_chars() -> frozenset[str]:
    """All dash/plus-like signs: Unicode ``Pd``, ``U+2212``, NFKC→``-``/``+``."""
    signs: set[str] = {"\u2212"}
    for cp in range(0x110000):
        if 0xD800 <= cp <= 0xDFFF:
            continue
        ch = chr(cp)
        if unicodedata.category(ch) == "Pd":
            signs.add(ch)
        nfkc = unicodedata.normalize("NFKC", ch)
        if nfkc in {"-", "+"}:
            signs.add(ch)
    return frozenset(signs)


_PROSE_SIGN_CHARS: frozenset[str] = _derive_prose_sign_chars()
_PROSE_CURRENCY_SYMBOL_TO_CODE: dict[str, str] = {
    "€": "EUR",
    "$": "USD",
    "£": "GBP",
    "¥": "JPY",
    "₹": "INR",
    "₩": "KRW",
    "US$": "USD",
    "CA$": "CAD",
    "A$": "AUD",
    "HK$": "HKD",
    "NZ$": "NZD",
}
_PROSE_CURRENCY_SYMBOLS: frozenset[str] = frozenset(
    {"€", "$", "£", "¥", "₹", "₩"}
)
# Longest-first letter-glued dollar prefixes (ASCII letters + ``$``).
_PROSE_PREFIXED_DOLLARS: tuple[str, ...] = ("US$", "CA$", "HK$", "NZ$", "A$", "$")
# ASCII digits only — do not use ``\d`` (would match Arabic-Indic etc.).
# One or two fractional digits are candidates (``12.5`` / ``12.50``); bare
# integers remain last. Grouped forms still require a trailing ``[.,][0-9]{2}``
# when a decimal is present (thousands grouping + cents).
_PROSE_NUM_CANDIDATE_RE = re.compile(
    r"[0-9]{1,3}(?:[" + _PROSE_GROUP_CLASS + r"][0-9]{3})+(?:[.,][0-9]{2})?"
    r"|"
    r"[0-9]+[.,][0-9]{1,2}"
    r"|"
    r"[0-9]+"
)
# Year is exactly 2 or 4 digits; digit boundaries so a match cannot end inside
# a longer digit run (``10.25.999``) and letter-glued dates (``ref23.10.25``)
# still match (``\b`` fails between letters and digits).
_PROSE_DATE_RE = re.compile(
    r"(?<![0-9])[0-9]{4}-[0-9]{2}-[0-9]{2}(?![0-9])"
    r"|(?<![0-9])[0-9]{1,2}\.[0-9]{1,2}\.(?:[0-9]{4}|[0-9]{2})(?![0-9])"
    r"|(?<![0-9])[0-9]{1,2}/[0-9]{1,2}/(?:[0-9]{4}|[0-9]{2})(?![0-9])"
    r"|(?<![0-9])[0-9]{1,2}-[0-9]{1,2}-(?:[0-9]{4}|[0-9]{2})(?![0-9])"
)
# Neighbors that disqualify the small-integer digit-allowlist exception.
# ``:`` is intentionally absent so ``Summary: 1 merchant`` remains allowed.
_BACKSTOP_FORBIDDEN_ADJ = frozenset(".,·'-/")
_BACKSTOP_DATE_FOLLOW_PUNCT = frozenset(".,;:!?)]")
_BACKSTOP_DIGIT_RUN_RE = re.compile(r"[0-9]+")
# Short uncited identifiers: keywords before a 1–2 digit run (seps skipped).
_BACKSTOP_ID_KEYWORDS = frozenset(
    {
        "order",
        "invoice",
        "inv",
        "ref",
        "reference",
        "receipt",
        "txn",
        "transaction",
        "no",
        "nr",
        "number",
        "id",
    }
)
# Displayed money-equation markers between extracted money tokens (I4 / A3).
# Exact phrases plus lemma/inflection defence-in-depth forms.
_PROSE_EQ_GAP_PHRASES = frozenset(
    {
        "=",
        "equals",
        "equal",
        "equaled",
        "equalled",
        "equal to",
        "is equal to",
        "is",
        "are",
        "makes",
        "gives",
        "gave",
        "given",
        "giving",
        "yields",
        "yielded",
        "yielding",
        "comes to",
        "come to",
        "came to",
        "coming to",
        "adds up to",
        "added up to",
        "adding up to",
        "sums to",
        "summed to",
        "summing to",
        "totals",
        "total",
        "totalled",
        "totaled",
        "totalling",
        "totaling",
        "results in",
        "resulted in",
        "resulting in",
        "amounts to",
        "amounted to",
        "amounting to",
        "works out to",
        "worked out to",
        "working out to",
        "leaves",
        "left",
        "leaving",
        "brings",
        "brought",
        "brings it to",
        "brought it to",
        "produce",
        "produces",
        "produced",
        "producing",
        "equates to",
        "equate to",
        "equated to",
        "equating to",
        "computes to",
        "compute to",
        "computed to",
        "computing to",
        "evaluates to",
        "evaluate to",
        "evaluated to",
        "evaluating to",
        "->",
        "-->",
        "net",
        "nets",
        "so",
    }
)
# B3: individual equality-lexicon lemmas / surface forms for token scans.
# Any gap token whose casefolded form or simple lemma hits this set is
# equality, even when wrapped in other words (``charges totalling``).
# Keep aligned with ``_PROSE_ADD_UP_LEMMAS`` / ``_PROSE_WORK_OUT_LEMMAS``
# inflections so merchant-equation masking sees the same verbs.
_PROSE_EQ_LEMMA_TOKENS = frozenset(
    {
        "equal",
        "equals",
        "equaled",
        "equalled",
        "is",
        "are",
        "make",
        "makes",
        "made",
        "making",
        "give",
        "gives",
        "gave",
        "given",
        "giving",
        "yield",
        "yields",
        "yielded",
        "yielding",
        "come",
        "comes",
        "came",
        "coming",
        "add",
        "adds",
        "added",
        "adding",
        "sum",
        "sums",
        "summed",
        "summing",
        "total",
        "totals",
        "totalled",
        "totaled",
        "totalling",
        "totaling",
        "result",
        "results",
        "resulted",
        "resulting",
        "amount",
        "amounts",
        "amounted",
        "amounting",
        "work",
        "works",
        "worked",
        "working",
        "was",
        "were",
        "leave",
        "leaves",
        "left",
        "leaving",
        "bring",
        "brings",
        "brought",
        "combine",
        "combines",
        "combined",
        "combining",
        "reach",
        "reaches",
        "reached",
        "reaching",
        "stand",
        "stands",
        "stood",
        "standing",
        # State / level verbs for soft short totals
        # (``sits at`` / ``stays at`` / ``remains at`` / ``hit`` / ``topped``).
        "sit",
        "sits",
        "sat",
        "sitting",
        "stay",
        "stays",
        "stayed",
        "staying",
        "remain",
        "remains",
        "remained",
        "remaining",
        "hit",
        "hits",
        "hitting",
        "top",
        "tops",
        "topped",
        "topping",
        # Rise / exceed / movement short-total predicates
        # (``total rose to 99`` / ``total climbed to 99`` /
        # ``total exceeded 99`` / ``total fell to 99``).
        "rise",
        "rises",
        "rose",
        "risen",
        "rising",
        "exceed",
        "exceeds",
        "exceeded",
        "exceeding",
        "climb",
        "climbs",
        "climbed",
        "climbing",
        "fall",
        "falls",
        "fell",
        "fallen",
        "falling",
        "grow",
        "grows",
        "grew",
        "grown",
        "growing",
        "jump",
        "jumps",
        "jumped",
        "jumping",
        "drop",
        "drops",
        "dropped",
        "dropping",
        "dip",
        "dips",
        "dipped",
        "dipping",
        "surge",
        "surges",
        "surged",
        "surging",
        "spike",
        "spikes",
        "spiked",
        "spiking",
        "slip",
        "slips",
        "slipped",
        "slipping",
        "decline",
        "declines",
        "declined",
        "declining",
        "sink",
        "sinks",
        "sank",
        "sunk",
        "sinking",
        "average",
        "averages",
        "averaged",
        "averaging",
        # Verbal equality (``12 - 9 produced 999``).
        "produce",
        "produces",
        "produced",
        "producing",
        "net",
        "nets",
        "so",
        # Result verbs for false arithmetic (``12 - 9 becomes 999`` /
        # ``12 - 9 returned 999`` / ``12 * 9 equates to 999`` /
        # ``12 / 9 computes to 999``).
        "become",
        "becomes",
        "became",
        "becoming",
        "return",
        "returns",
        "returned",
        "returning",
        "equate",
        "equates",
        "equated",
        "equating",
        "compute",
        "computes",
        "computed",
        "computing",
        "evaluate",
        "evaluates",
        "evaluated",
        "evaluating",
    }
)
# Equality symbols that must be consumed by a validated equation (I1).
# ASCII ``->`` / ``-->`` sit alongside the Unicode arrows.
_PROSE_EQ_SYMBOL_RE = re.compile(r"-->|->|=>|⇒|→|≈|=")
_PROSE_EQ_SYMBOL_CORES = frozenset({"=", "≈", "=>", "→", "⇒", "->", "-->"})
# Inequality symbols / phrases — never validate as equalities (fail closed).
_PROSE_INEQ_SYMBOL_CORES = frozenset(
    {"!=", "≠", "<>", "<=", ">=", "<", ">", "≮", "≯"}
)
_PROSE_INEQ_GAP_PHRASES = frozenset(
    {
        "!=",
        "≠",
        "<>",
        "<=",
        ">=",
        "<",
        ">",
        "is less than",
        "less than",
        "is greater than",
        "greater than",
        "more than",
        "is more than",
        "fewer than",
        "is fewer than",
        "at least",
        "at most",
        "no more than",
        "no less than",
        "not equal",
        "not equals",
        "not equal to",
        "does not equal",
        "do not equal",
        "isn't equal",
        "isn't equal to",
        "is not equal",
        "is not equal to",
        "unequal",
        "unequals",
    }
)
# Punctuation that may wrap a clean equality symbol in a gap (I1/P1).
# ``!`` is intentionally absent so ``!=`` is not stripped down to ``=``.
_PROSE_EQ_WRAP_PUNCT = frozenset("%.;:()[]{}~*,'\"`?#/\\|_^")
_PROSE_OP_GAP_TOKENS = frozenset({"+", "plus", "and"})
# Multiplication / scaling between operands refuses (fail closed).
_PROSE_MUL_GAP_TOKENS = frozenset(
    {"times", "time", "x", "×", "*", "multiplied", "multipliedby", "mul"}
)
# Division between money / bare digit tokens refuses (fail closed).
_PROSE_DIV_GAP_TOKENS = frozenset(
    {"/", "÷", "divided", "dividedby", "div", "over"}
)
# Subtraction between money / bare digit tokens refuses (fail closed).
_PROSE_SUB_GAP_TOKENS = frozenset({"-", "−", "minus", "less"})
# Abbreviation stems whose trailing ``.`` must not end a total-bind window.
# Includes undotted company-suffix stems (``Inc.`` / ``Co.`` / ``Ltd.``) so a
# claim-phrase merchant period cannot break ``Total Inc.: €12``.
_PROSE_BIND_ABBREV_STEMS = frozenset(
    {
        "approx",
        "ca",
        "eg",
        "ie",
        "etc",
        "vs",
        "cf",
        "al",
        "dept",
        "est",
        "incl",
        "excl",
        "misc",
        "no",
        "nos",
        "vol",
        "fig",
        # Legal / company suffix stems (single trailing period forms).
        "co",
        "inc",
        "ltd",
        "corp",
        "plc",
        "pty",
        "gmbh",
        "limited",
        "company",
        "llp",
        "lda",
        "sarl",
        "ag",
        "bv",
        "nv",
        "oy",
        "ab",
        "sa",
        "sas",
        "sl",
        "llc",
    }
)
# Dotted company suffixes / abbreviations: periods inside these spans are not
# clause breaks (``S.A.`` / ``L.L.C.`` / ``B.V.`` / ``Co.``). Longer forms
# first so ``S.A.S.`` wins over ``S.A.``.
_PROSE_DOTTED_COMPANY_SUFFIX_RE = re.compile(
    r"(?ix)(?<![A-Za-z0-9])(?:"
    r"S\.A\.S\.|"
    r"S\.p\.A\.|"
    r"L\.L\.C\.|"
    r"P\.L\.C\.|"
    r"S\.A\.|"
    r"S\.L\.|"
    r"N\.V\.|"
    r"B\.V\.|"
    r"A\.G\.|"
    r"e\.V\.|"
    r"Co\.|"
    r"Inc\.|"
    r"Ltd\.|"
    r"Corp\.|"
    r"Pty\."
    r")"
)
# Longest dotted form is 6 chars (``S.A.S.`` / ``L.L.C.``); pad the per-period
# search window so ``finditer`` never walks the rest of a long field.
_PROSE_DOTTED_COMPANY_SUFFIX_WINDOW = 8
# A1: bare small ints beside money/equations require a following count noun.
_PROSE_COUNT_NOUNS = frozenset(
    {
        "merchant",
        "merchants",
        "charge",
        "charges",
        "payment",
        "payments",
        "subscription",
        "subscriptions",
        "item",
        "items",
        "transaction",
        "transactions",
        "renewal",
        "renewals",
        "day",
        "days",
        "week",
        "weeks",
        "month",
        "months",
        "year",
        "years",
        "time",
        "times",
        "account",
        "accounts",
        "card",
        "cards",
        # Allowlisted count noun (E4 binds N to cited charge count).
        "service",
        "services",
        # Cited-rows / statement-row count templates.
        "row",
        "rows",
        "entry",
        "entries",
        "debit",
        "debits",
        "bill",
        "bills",
        "invoice",
        "invoices",
    }
)
# Scan-cost cap on ordinary alphabetic / hyphenated modifiers between a count
# digit and its count noun (``100 successful charges`` / ``13 cited statement
# rows`` / ``100 observed monthly recurring charges``). Not a grammar limit —
# any ordinary letter word (or hyphenated compound) may intervene; the cap
# only bounds worst-case walks on dense digit fields.
_COUNT_NOUN_MODIFIER_MAX = 32
# D1(c)/E5: money–money safe connectors (optional articles). ``and`` is
# list-only; ``per``/``then`` removed (E5). ``from``/``to`` need same-merchant
# evidence for both amounts (E5). ``across`` stays for count-template prose.
_PROSE_SAFE_CONNECTORS = frozenset(
    {
        "or",  # alternatives, not equality
        "vs",  # comparison without claiming equal values
        "versus",  # same as vs
        "across",  # aggregate listing with a count (D1(d))
        "from",  # price-change start (E5: same merchant)
        "to",  # price-change end (E5: same merchant)
    }
)
_PROSE_SAFE_ARTICLES = frozenset({"a", "an", "the"})
_PROSE_FROM_TO_CONNECTORS = frozenset({"from", "to"})
# D1(b): money–merchant list template.
_PROSE_LIST_PREPS = frozenset({"at", "from", "for", "on", "with"})
# Explicit non-merchant allowlist for non-cued merchant-like scans.
# Trimmed: merchant-plausible nouns (team/fine/order/invoice/…) stay off-list.
# Charge-count nouns are NOT treated as inert in cued positions.
_PROSE_MERCHANT_NON_MERCHANT_WORDS = frozenset(
    {
        # Months / weekdays.
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        # Totals / claims / receipts / charge vocabulary.
        "total",
        "totals",
        "totalling",
        "totaling",
        "totalled",
        "totaled",
        "sum",
        "sums",
        "summed",
        "summing",
        "overall",
        "altogether",
        "combined",
        "charges",
        "charge",
        "receipts",
        "receipt",
        "amount",
        "amounts",
        "payment",
        "payments",
        "tally",
        "tallies",
        "aggregate",
        "aggregates",
        # Currency words / codes.
        "eur",
        "usd",
        "gbp",
        "chf",
        "jpy",
        "currency",
        "euro",
        "euros",
        "dollar",
        "dollars",
        "pound",
        "pounds",
        "eu",
        # Time words.
        "month",
        "months",
        "week",
        "weeks",
        "day",
        "days",
        "year",
        "years",
        "morning",
        "evening",
        "night",
        "noon",
        "today",
        "yesterday",
        "tomorrow",
        "date",
        "dates",
        "time",
        "times",
        # Number words.
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        # Function / glue words.
        "a",
        "an",
        "the",
        "and",
        "or",
        "plus",
        "in",
        "of",
        "to",
        "for",
        "on",
        "at",
        "with",
        "from",
        "by",
        "via",
        "per",
        "into",
        "through",
        "toward",
        "towards",
        "over",
        "under",
        "between",
        "among",
        "within",
        "without",
        "against",
        "after",
        "during",
        "until",
        "since",
        "than",
        "then",
        "when",
        "where",
        "while",
        "because",
        "but",
        "also",
        "still",
        "already",
        "all",
        "told",
        "up",
        "out",
        "so",
        "as",
        "about",
        "roughly",
        "approximately",
        "nearly",
        "exactly",
        "just",
        "only",
        "not",
        "no",
        "some",
        "any",
        "here",
        "there",
        "this",
        "that",
        "these",
        "those",
        "were",
        "was",
        "near",
        "versus",
        "vs",
        "across",
        "equals",
        "equal",
        # Attribution / observation verbs (non-cued glue).
        "paid",
        "charged",
        "billed",
        "spent",
        "spend",
        "cost",
        "costs",
        "went",
        "sent",
        "given",
        "give",
        "giving",
        "came",
        "come",
        "comes",
        "coming",
        "amounting",
        "used",
        "using",
        "observed",
        "observation",
        "cited",
        "summary",
        "note",
        "notes",
        "count",
        "counts",
        "id",
        "ids",
        "identifier",
        "identifiers",
        "ref",
        "refs",
        "reference",
        "references",
        "savings",
        "claim",
        "claims",
        "claimed",
        # P3 natural vocabulary (non-cued).
        "your",
        "mostly",
        "mainly",
        "largely",
        "subscription",
        "subscriptions",
        # Charge-count / A1 nouns (non-cued only — not in cued exceptions).
        "item",
        "items",
        "transaction",
        "transactions",
        "renewal",
        "renewals",
        "account",
        "accounts",
        "card",
        "cards",
        "service",
        "services",
        "merchant",
        "merchants",
        # Decided ACCEPT vocabulary (``Rate €12.00 per 1 month``,
        # ``Invoice <cited-id> total €12``, ``Cited row EUR 12.00``).
        # Still refused in cued positions (``€12 at Invoice`` / ``at Row``).
        "rate",
        "rates",
        "invoice",
        "invoices",
        "order",
        "orders",
        "row",
        "rows",
        "due",
        "form",
        "forms",
        # Decided-KEEP / uncertain-match / soft-break vocabulary.
        "uncertain",
        "match",
        "matches",
        "matching",
        "likely",
        "possibly",
        "possible",
        "confirm",
        "before",
        "acting",
        "treating",
        "resemble",
        "resembles",
        "labeled",
        "cancellable",
        "cancelable",
        "estimate",
        "estimated",
        "same",
        "agreed",
        "discussed",
        "ordinary",
        "unrelated",
        "commentary",
        "follows",
        "follow",
        "following",
        "later",
        "effectively",
        "essentially",
        "around",
        "almost",
        "precisely",
        "mentions",
        "mention",
        "mentioned",
    }
)
# Tiny fixed set of non-merchant objects allowed in *cued* positions
# (allowlist does not otherwise apply when a cue binds a phrase to money).
_PROSE_CUED_NON_MERCHANT_OBJECTS = frozenset(
    {
        "total",
        "totals",
        "totalling",
        "totaling",
        "totalled",
        "totaled",
        "sum",
        "sums",
        "summed",
        "summing",
        "overall",
        "altogether",
        "combined",
        "charges",
        "charge",
        "receipts",
        "receipt",
        "amount",
        "amounts",
        "tally",
        "tallies",
        "aggregate",
        "aggregates",
        # Months / weekdays (``On Monday €12``, ``In November, €39 total``).
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    }
)
# Cues that bind the following phrase to money (strict evidence match).
_PROSE_MERCHANT_CUE_PREPS = frozenset(
    {"at", "to", "via", "from", "of", "by", "for", "on", "with"}
)
_PROSE_MERCHANT_CUE_VERBS = frozenset(
    {"paid", "charged", "billed", "spent"}
)
_PROSE_MERCHANT_CUE_LEFT_VERBS = frozenset({"charged", "billed"})
# Max letter tokens pulled into one cued / merchant-like phrase.
_PROSE_MERCHANT_PHRASE_MAX_TOKENS = 6

_PROSE_LIST_ITEM_SEP_RE = re.compile(
    r"^\s*(?:,|;|,?\s+and)\s*$", re.IGNORECASE
)
# E2: optional leading label + optional trailing period around a list.
_PROSE_LIST_LEADING_LABEL_RE = re.compile(
    r"^[A-Za-z]+(?:\s+[A-Za-z]+)?\s*:\s*"
)
# Count nouns that bind N to distinct cited merchants (E4).
_PROSE_MERCHANT_COUNT_NOUNS = frozenset({"merchant", "merchants"})
# Count nouns that bind N to cited charge count (E4). Temporal nouns
# (day/month/year/…) stay unbound so ``per 1 month`` remains valid.
_PROSE_CHARGE_COUNT_NOUNS = frozenset(
    {
        "charge",
        "charges",
        "payment",
        "payments",
        "subscription",
        "subscriptions",
        "item",
        "items",
        "transaction",
        "transactions",
        "renewal",
        "renewals",
        "account",
        "accounts",
        "card",
        "cards",
        "service",
        "services",
        "row",
        "rows",
        "entry",
        "entries",
        "debit",
        "debits",
        "bill",
        "bills",
        "invoice",
        "invoices",
    }
)
# Trailing/leading dangling arithmetic markers (P3-1).
# Verbal ``less`` / ``plus`` / ``minus`` require a non-letter boundary so
# merchant names like ``Payless`` / ``Wireless`` are not false-positive ops.
# Standalone ``+`` requires a non-letter/digit boundary so ``Disney+`` /
# ``Paramount+`` / ``Café+`` (Unicode letter before ``+``) are intact.
# Titlecase trailing ``Plus`` as a brand token is handled in the digitless
# dangling carve-out (``Disney Plus`` / ``Paramount Plus``).
_PROSE_DANGLING_OP_RE = re.compile(
    r"(?:^|(?<=\s))(?:\+|plus|minus|less)(?:\s*$|\s+)|"
    r"(?<!\w)\+\s*$|(?<![A-Za-z])(?:plus|minus|less)\s*$",
    re.IGNORECASE | re.UNICODE,
)
# Bare digit bodies used when scanning residual non-money equations.
_BARE_DIGIT_NUM_RE = re.compile(r"[0-9]+(?:[.,][0-9]{1,2})?")
# Unicode letter runs (``Marché`` / ``Café`` stay one token; ASCII-only
# ``[A-Za-z]+`` previously peeled ``Marché`` → ``march`` and false-hit month
# total-claim complements).
_LETTER_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
# C1: equality stems (≥4 letters) searched in the de-separated letter stream.
# Short lexicon words (is/are/so/net/to) stay token-based only.
_PROSE_EQ_LETTER_STEMS = frozenset(
    {
        "equal",
        "equals",
        "equaled",
        "equalled",
        "total",
        "totals",
        "totalled",
        "totaled",
        "totalling",
        "totaling",
        "give",
        "gives",
        "gave",
        "given",
        "giving",
        "yield",
        "yields",
        "yielded",
        "yielding",
        "make",
        "makes",
        "made",
        "come",
        "comes",
        "came",
        "coming",
        "become",
        "becomes",
        "became",
        "becoming",
        "return",
        "returns",
        "returned",
        "returning",
        "amount",
        "amounts",
        "amounted",
        "amounting",
        "sums",
        "summed",
        "summing",
        "leave",
        "leaves",
        "left",
        "leaving",
        "bring",
        "brings",
        "brought",
        "result",
        "results",
        "work",
        "works",
        "worksout",
        "sumto",
        "summedto",
        "summingto",
        "addsup",
        "addsupto",
        "comesto",
        "cameto",
        "amountsto",
        "amountedto",
        "amountingto",
        "resultsin",
        "equalto",
        "isequalto",
        "bringsto",
        "broughtto",
        "bringsitto",
        "broughtitto",
        "equate",
        "equates",
        "equated",
        "equating",
        "equatesto",
        "compute",
        "computes",
        "computed",
        "computing",
        "computesto",
        "evaluate",
        "evaluates",
        "evaluated",
        "evaluating",
        "evaluatesto",
    }
)
# Longest-first for stable substring preference (not required for correctness).
_PROSE_EQ_LETTER_STEMS_SORTED = tuple(
    sorted(_PROSE_EQ_LETTER_STEMS, key=len, reverse=True)
)
# Subset-sum expansion for validated intermediate equation totals.
_MAX_SUBSET_SUM_ADDENDS = 16
# Date component separators for structural peel (ISO / D.M.Y / D/M/Y / D-M-Y).
_PROSE_DATE_SEPS = frozenset(".-/")
# Characters that, immediately after a date, mean the date did not end on a
# strict boundary and a following money figure may be glued.
_PROSE_DATE_GLUE_CHARS = frozenset(".-/,")
# Version/schema markers; ``$`` form is retained for single-shot prefix checks.
_PROSE_VERSION_PREFIX_RE = re.compile(
    r"(?i)(?:\bschema|\bversion|\bver|\bv)\s*$"
)
# Same markers without ``$`` for a single per-field finditer (P2 perf).
_PROSE_VERSION_TOKEN_RE = re.compile(
    r"(?i)(?:\bschema|\bversion|\bver|\bv)\s*"
)
_PROSE_ISO_CODE_RE = re.compile(r"[A-Za-z]{3}")
# Structural total binder hard cap (prefix trigger → money, same clause).
_PROSE_TOTAL_BIND_MAX_GAP_TOKENS = 12
# Postfix: content-word cap between money and trigger / inside fragments.
_PROSE_TOTAL_POSTFIX_MAX_GAP_TOKENS = 4
# Soft-break short-fragment path: all-word count ceiling (incl. hedges).
_PROSE_TOTAL_POSTFIX_SHORT_ALL_WORDS = 6
# Absolute token safety bound (hedges + content) for postfix gaps/fragments.
_PROSE_TOTAL_POSTFIX_MAX_TOTAL_TOKENS = 24
# Clause / group boundaries that end a *prefix* bind window.
# Runs of ``:`` / whitespace and an opening ``[`` / ``(`` right after the
# trigger are not breaks — see ``_prose_prefix_gap_has_clause_break``.
_PROSE_CLAUSE_BREAK_CHARS = frozenset(".;:\n\r([")
# Postfix money → total-intent only hard-breaks on newlines.
_PROSE_POSTFIX_HARD_BREAK_CHARS = frozenset("\n\r")
# Soft breaks: lemma is evaluated as a short fragment after these.
_PROSE_POSTFIX_SOFT_BREAK_CHARS = frozenset(".;([")
# Hedge / filler tokens: excluded from content-word gap/fragment caps.
_PROSE_POSTFIX_HEDGE_FILLER = frozenset(
    {
        "roughly",
        "approximately",
        "about",
        "nearly",
        "exactly",
        "just",
        "only",
        "that",
        "is",
        "the",
        "so",
        "all",
        "in",
        "a",
        "an",
        "of",
        "for",
        "as",
        "to",
        "up",
        "out",
        "told",
        "well",
        "some",
        "any",
        "no",
        "not",
        "effectively",
        "essentially",
        "around",
        "almost",
        "precisely",
    }
)
# Casefold merchant matches that must not blank ordinary stopwords / 1-grams.
# These aliases never become merchant spans (masking or gap suppression).
_MERCHANT_MATCH_STOPWORDS = frozenset(
    {
        "a",
        "i",
        "the",
        "its",
        "it",
        "an",
        "to",
        "of",
        "or",
        "in",
        "on",
        "is",
        "as",
        "at",
        "by",
        "be",
        "we",
        "he",
        "me",
        "my",
        "so",
        "no",
        "if",
        "do",
        "s",
    }
)
# Legal / company suffixes ignored when deciding merchant-alias gap inertness
# (``Sum Ltd`` / ``Total LLC`` stay claim-inert; ``Total Foods`` stays active).
# Letter tokenization drops punctuation, so ``S.A.`` yields tokens ``s``, ``a``
# (1-char → inert parts) and ``& Co.`` yields ``co`` (company suffix). Dotted
# forms are also recognized as bind-window abbreviations via
# ``_PROSE_DOTTED_COMPANY_SUFFIX_RE`` so their periods do not end a claim bind.
_MERCHANT_COMPANY_SUFFIXES = frozenset(
    {
        "ltd",
        "limited",
        "inc",
        "llc",
        "llp",
        "corp",
        "co",
        "company",
        "gmbh",
        "ag",
        "sa",
        "sas",
        "sarl",
        "lda",
        "sl",
        "bv",
        "nv",
        "plc",
        "pty",
        "oy",
        "ab",
    }
)
# Multi-word total-intent lemma families (token stream; whitespace-insensitive).
_PROSE_COME_TO_LEMMAS = frozenset({"come", "came", "comes", "coming"})
_PROSE_ADD_UP_LEMMAS = frozenset({"add", "adds", "added", "adding"})
_PROSE_WORK_OUT_LEMMAS = frozenset({"work", "works", "worked", "working"})
_PROSE_SUM_FAMILY = frozenset({"sum", "sums", "summed", "summing"})
# Adverbial total-intent lemmas: long-fragment final position does not bind.
_PROSE_ADVERBIAL_TOTAL_LEMMAS = frozenset(
    {
        "overall",
        "altogether",
        "combined",
        "combine",
        "combines",
        "combining",
    }
)
_PROSE_SINGLE_TOTAL_LEMMAS = frozenset(
    {
        "tally",
        "tallies",
        "tallied",
        "tallying",
        "aggregate",
        "aggregates",
        "aggregated",
        "aggregating",
    }
) | _PROSE_ADVERBIAL_TOTAL_LEMMAS
# Content words that continue a short money-claim after a total lemma
# (``total spent``, ``overall spend``, ``total for November``).
_PROSE_TOTAL_CLAIM_COMPLEMENTS = frozenset(
    {
        "spent",
        "paid",
        "charges",
        "charge",
        "owed",
        "cost",
        "spend",
        "amount",
        "amounts",
        "due",
        "payment",
        "payments",
        "price",
        "fee",
        "fees",
        "balance",
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
    }
)
# Cap separator scan when looking for an immediate following letter word
# (count nouns). Unbounded ``re.search`` over ``text[start:]`` is quadratic
# on dense digit fields such as ``12=12 ``.
_PROSE_NEXT_WORD_SEP_CAP = 32


def _ascii_digit_str(value: str) -> bool:
    """True when ``value`` is non-empty and contains only ASCII digits."""
    return bool(value) and all("0" <= ch <= "9" for ch in value)


def _map_prose_currency_marker(marker: str) -> str:
    """Map a prose currency marker to an ISO code; unknown markers refuse."""
    key = marker.strip()
    mapped = _PROSE_CURRENCY_SYMBOL_TO_CODE.get(key)
    if mapped is None:
        mapped = _PROSE_CURRENCY_SYMBOL_TO_CODE.get(key.upper())
    if mapped is None:
        upper = key.upper()
        if upper in KNOWN_ISO4217_CODES:
            return upper
        raise OnlyWhenFindingError("unrecognized prose currency marker")
    return mapped


def _parse_prose_money_number_body(body: str) -> Decimal:
    """Parse one whole money-number token; refuse ambiguous forms."""
    original = body
    normalized = body.strip()
    for ch in _PROSE_GROUP_CHARS:
        normalized = normalized.replace(ch, " ")
    normalized = re.sub(r" +", " ", normalized)
    if not normalized:
        raise OnlyWhenFindingError(
            "free prose contains an invalid money figure"
        )

    last_dot = normalized.rfind(".")
    last_comma = normalized.rfind(",")
    int_part: str
    frac_part: str

    if last_dot >= 0 and last_comma >= 0:
        if last_dot > last_comma:
            # US-style 1,234.56
            frac = normalized[last_dot + 1 :]
            left = normalized[:last_dot]
            if not (_ascii_digit_str(frac) and len(frac) == 2):
                raise OnlyWhenFindingError("ambiguous money figure")
            int_part = left.replace(",", "").replace(" ", "")
            frac_part = frac
        else:
            # EU-style 1.234,56
            frac = normalized[last_comma + 1 :]
            left = normalized[:last_comma]
            if not (_ascii_digit_str(frac) and len(frac) == 2):
                raise OnlyWhenFindingError("ambiguous money figure")
            int_part = left.replace(".", "").replace(" ", "")
            frac_part = frac
    elif last_comma >= 0:
        frac = normalized[last_comma + 1 :]
        left = normalized[:last_comma]
        if _ascii_digit_str(frac) and len(frac) in {1, 2}:
            # ``12,5`` / ``12,50`` — pad single tenths; never truncate.
            int_part = left.replace(".", "").replace(" ", "")
            frac_part = frac if len(frac) == 2 else frac + "0"
        else:
            # e.g. 1,234 with no clear decimal → refuse (do not take suffix)
            raise OnlyWhenFindingError("ambiguous money figure")
    elif last_dot >= 0:
        frac = normalized[last_dot + 1 :]
        left = normalized[:last_dot]
        if _ascii_digit_str(frac) and len(frac) in {1, 2}:
            # ``12.5`` / ``12.50`` — pad single tenths; never truncate.
            int_part = left.replace(",", "").replace(" ", "")
            frac_part = frac if len(frac) == 2 else frac + "0"
        else:
            # e.g. 1.234 (thousands vs decimals) → refuse
            raise OnlyWhenFindingError("ambiguous money figure")
    else:
        int_part = normalized.replace(" ", "")
        frac_part = "00"

    if not _ascii_digit_str(int_part):
        raise OnlyWhenFindingError("ambiguous money figure")
    # P3-3: refuse oversized digit runs before Decimal so chained errors
    # cannot echo the figure.
    if len(int_part) > _MAX_PROSE_MONEY_INT_DIGITS:
        raise OnlyWhenFindingError(
            "free prose contains an invalid money figure"
        ) from None
    try:
        return _require_money_amount(
            Decimal(f"{int_part}.{frac_part}"), "prose amount"
        )
    except OnlyWhenFindingError:
        raise OnlyWhenFindingError(
            "free prose contains an invalid money figure"
        ) from None


def _prose_range_excluded(
    start: int, end: int, excluded: Sequence[tuple[int, int]]
) -> bool:
    """True when ``[start, end)`` overlaps any excluded span.

    ``excluded`` from ``_prose_date_spans`` is sorted / non-overlapping, so
    the probe is O(log n) via bisect.
    """
    return _prose_sorted_spans_overlap(start, end, excluded)


def _prose_expand_year(year: int, *, ylen: int) -> int:
    """Map a parsed year component to a full Gregorian year."""
    if ylen == 2:
        return 2000 + year
    return year


def _prose_try_calendar_date(year: int, month: int, day: int) -> Optional[calendar_date]:
    try:
        return calendar_date(year, month, day)
    except ValueError:
        return None


def _prose_remainder_looks_like_money(text: str, pos: int) -> bool:
    """True when ``text[pos:]`` is glue + money or a money-shaped tail."""
    if pos >= len(text):
        return False
    cursor = pos
    if text[cursor] in _PROSE_DATE_GLUE_CHARS or text[cursor] == " ":
        cursor += 1
        while cursor < len(text) and text[cursor] == " ":
            cursor += 1
    if cursor >= len(text):
        return False
    if _prose_currency_at(text, cursor, facing="right") is not None:
        return True
    match = _PROSE_NUM_CANDIDATE_RE.match(text, cursor)
    if match is None:
        return False
    body = match.group(0)
    return _prose_number_is_money_shaped(body) or bool(
        _prose_currency_at(text, match.end(), facing="right")
    )


def _prose_date_glue_or_boundary(text: str, end: int) -> bool:
    """True when a date ending at ``end`` is bounded or glued to a tail."""
    if end >= len(text):
        return True
    nxt = text[end]
    if nxt.isspace():
        return True
    if nxt.isdigit() or nxt in _PROSE_DATE_GLUE_CHARS:
        return True
    if _prose_currency_at(text, end, facing="right") is not None:
        return True
    # Letter / other punctuation: treat as a normal word boundary only when
    # the date regex would also accept it (non-digit non-glue).
    if not nxt.isalnum() and nxt != "_":
        return True
    return False


def _prose_match_iso_date_at(text: str, start: int) -> Optional[int]:
    """Exclusive end of ``YYYY-MM-DD`` at ``start``, or None."""
    if start > 0 and text[start - 1].isdigit():
        return None
    if start + 10 > len(text):
        return None
    chunk = text[start : start + 10]
    if not _ISO_CALENDAR_DATE_RE.fullmatch(chunk):
        return None
    try:
        calendar_date.fromisoformat(chunk)
    except ValueError:
        return None
    end = start + 10
    if not _prose_date_glue_or_boundary(text, end):
        return None
    return end


def _prose_match_numeric_date_at(text: str, start: int) -> Optional[int]:
    """Exclusive end of D.M.Y / M.D.Y / D/M/Y / D-M-Y at ``start``, or None.

    Same separator throughout. Year may be 2 or 4 digits. When extra digits
    follow the year, prefer the peel whose remainder looks like money
    (``12.11.2026999.00`` → date through ``2026``, ``12.11.26999.00`` →
    through ``26``).
    """
    if start > 0 and text[start - 1].isdigit():
        return None
    n = len(text)
    if start >= n or not text[start].isdigit():
        return None

    def _read_digits(pos: int, min_len: int, max_len: int) -> Optional[tuple[str, int]]:
        j = pos
        while j < n and text[j].isdigit() and (j - pos) < max_len:
            j += 1
        length = j - pos
        if length < min_len:
            return None
        return text[pos:j], j

    first = _read_digits(start, 1, 2)
    if first is None:
        return None
    a_str, pos = first
    if pos >= n or text[pos] not in _PROSE_DATE_SEPS:
        return None
    sep = text[pos]
    pos += 1
    second = _read_digits(pos, 1, 2)
    if second is None:
        return None
    b_str, pos = second
    if pos >= n or text[pos] != sep:
        return None
    pos += 1
    if pos >= n or not text[pos].isdigit():
        return None

    # Maximal digit run for the year (may include glued amount digits).
    year_start = pos
    year_run_end = pos
    while year_run_end < n and text[year_run_end].isdigit():
        year_run_end += 1
    run_len = year_run_end - year_start
    if run_len < 2:
        return None

    a = int(a_str)
    b = int(b_str)
    candidates: list[tuple[int, int]] = []  # (score, end)
    y4_raw: Optional[int] = None
    if run_len >= 4:
        y4_raw = int(text[year_start : year_start + 4])

    # Exactly 2- or 4-digit years (or those lengths plus a glued money tail).
    # A pure 3-digit year run (``10.25.999``) is never a date.
    if run_len == 3:
        return None

    for ylen in (4, 2):
        if run_len < ylen:
            continue
        overflow = run_len - ylen
        y_raw = int(text[year_start : year_start + ylen])
        y = _prose_expand_year(y_raw, ylen=ylen)
        end = year_start + ylen
        # DMY and MDY (slash forms often MDY; dots often DMY).
        parsed = _prose_try_calendar_date(y, b, a) or _prose_try_calendar_date(
            y, a, b
        )
        if parsed is None:
            continue
        # Calendar-valid years only (2-digit expand → 20xx).
        if not (1900 <= y <= 2100):
            continue
        if not _prose_date_glue_or_boundary(text, end):
            continue
        # Overflow must be empty or long enough to be a glued amount, not a
        # stolen single digit from ``999``.
        if overflow not in {0} and overflow < 3:
            continue
        score = 0
        money_rest = _prose_remainder_looks_like_money(text, end)
        if 2000 <= y <= 2099:
            score += 3
        elif 1900 <= y <= 2100:
            score += 1
        if money_rest:
            score += 10
            # Prefer leaving a longer money-looking digit run (999 vs 9).
            score += min(overflow, 6)
        elif end == n or text[end].isspace() or (
            not text[end].isdigit() and text[end] not in _PROSE_DATE_GLUE_CHARS
        ):
            score += 4
        else:
            # Glued but remainder not money-shaped — still peel (fail closed
            # scanning happens on the tail).
            score += 1
        # Prefer a plausible 4-digit century peel when both lengths work
        # (``12.11.2026999.00`` → year 2026, not 20).
        if ylen == 4 and 2000 <= y <= 2099 and money_rest:
            score += 8
        # Prefer 2-digit year only when a 4-digit take is an implausible year
        # (``12.11.26999.00`` → year 26, not 2699).
        if (
            ylen == 2
            and run_len > 4
            and y4_raw is not None
            and not (2000 <= y4_raw <= 2099)
        ):
            score += 8
        candidates.append((score, end))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], -item[1]), reverse=True)
    return candidates[0][1]


def _prose_regex_date_is_calendar_valid(matched: str) -> bool:
    """True when a ``_PROSE_DATE_RE`` hit is a real calendar day."""
    iso = re.fullmatch(r"([0-9]{4})-([0-9]{2})-([0-9]{2})", matched)
    if iso is not None:
        return (
            _prose_try_calendar_date(
                int(iso.group(1)), int(iso.group(2)), int(iso.group(3))
            )
            is not None
        )
    dotted = re.fullmatch(
        r"([0-9]{1,2})[./-]([0-9]{1,2})[./-]([0-9]{4}|[0-9]{2})", matched
    )
    if dotted is None:
        return False
    a = int(dotted.group(1))
    b = int(dotted.group(2))
    y_raw = dotted.group(3)
    y = _prose_expand_year(int(y_raw), ylen=len(y_raw))
    return (
        _prose_try_calendar_date(y, b, a) is not None
        or _prose_try_calendar_date(y, a, b) is not None
    )


def _prose_sorted_spans_overlap(
    start: int, end: int, spans: Sequence[tuple[int, int]]
) -> bool:
    """True when ``[start, end)`` overlaps a sorted non-overlapping span list.

    ``spans`` must be sorted by start ascending and pairwise non-overlapping.
    Uses bisect so each probe is O(log spans), keeping date scans near-linear
    in text length even when many dates are present (P3-13).
    """
    if not spans or start >= end:
        return False
    # First span whose end is past ``start`` (could still overlap).
    lo = 0
    hi = len(spans)
    while lo < hi:
        mid = (lo + hi) // 2
        if spans[mid][1] <= start:
            lo = mid + 1
        else:
            hi = mid
    return lo < len(spans) and spans[lo][0] < end


def _prose_date_spans(text: str) -> list[tuple[int, int]]:
    """Date spans that must not contribute digits to money candidates.

    Structurally peels ISO ``YYYY-MM-DD`` and numeric ``D.M.Y`` / ``M.D.Y`` /
    ``D/M/Y`` / ``D-M-Y`` (2- or 4-digit years), including when a money-shaped
    tail is glued without a clean boundary. Bounded ``_PROSE_DATE_RE`` hits
    are included as a baseline only when calendar-valid. Scans only at digit
    starts, collects candidates, then sorts once so mixed invalid/valid
    inputs stay linear (not O(n·spans) from repeated ``bisect.insort``).
    """
    spans: list[tuple[int, int]] = [
        (m.start(), m.end())
        for m in _PROSE_DATE_RE.finditer(text)
        if _prose_regex_date_is_calendar_valid(m.group(0))
    ]
    # Collect structural peels first; overlap-filter against a sorted view
    # only after the scan so mixed inputs do not pay quadratic shifts.
    # Extras stay sorted/non-overlapping (left-to-right append) so each
    # overlap probe is O(log n) via bisect — not O(n) linear scans that
    # make large peel inputs quadratic (P3-1).
    extras: list[tuple[int, int]] = []
    spans.sort()
    i = 0
    n = len(text)
    while i < n:
        if not text[i].isdigit():
            i += 1
            continue
        end = _prose_match_iso_date_at(text, i)
        if end is None:
            end = _prose_match_numeric_date_at(text, i)
        if end is not None:
            if not _prose_sorted_spans_overlap(
                i, end, spans
            ) and not _prose_sorted_spans_overlap(i, end, extras):
                extras.append((i, end))
            i = end
            continue
        # Skip the rest of this digit run; dates only start on a digit.
        i += 1
        while i < n and text[i].isdigit():
            i += 1
    if extras:
        spans.extend(extras)
        spans.sort()
    return spans


def _prose_immediately_after_date(
    pos: int, date_spans: Sequence[tuple[int, int]]
) -> bool:
    """True when ``pos`` is the first index after a date span."""
    return any(ex_end == pos for _ex_start, ex_end in date_spans)


def _prose_digits_begin_calendar_date(
    text: str,
    pos: int,
    date_spans: Optional[Sequence[tuple[int, int]]] = None,
) -> bool:
    """True when a validated calendar date begins at ``pos``."""
    if pos < 0 or pos >= len(text) or not text[pos].isdigit():
        return False
    if date_spans is not None:
        return any(start == pos for start, _end in date_spans)
    end = _prose_match_iso_date_at(text, pos)
    if end is None:
        end = _prose_match_numeric_date_at(text, pos)
    if end is None:
        # Bounded regex forms (digit lookaround, calendar-valid only).
        for match in _PROSE_DATE_RE.finditer(text, pos):
            if match.start() != pos:
                break
            return _prose_regex_date_is_calendar_valid(match.group(0))
        return False
    return True


def _prose_version_end_positions(text: str) -> list[int]:
    """Indices where a number start is version/schema context (once per field).

    Equivalent to ``_PROSE_VERSION_PREFIX_RE.search(text[:start])`` for each
    candidate ``start``, without rescanning ``text[:start]`` per token.
    """
    return [match.end() for match in _PROSE_VERSION_TOKEN_RE.finditer(text)]


def _prose_version_context_at(
    start: int, version_ends: Sequence[int]
) -> bool:
    """True when ``start`` is exactly a precomputed version-token end."""
    index = bisect.bisect_left(version_ends, start)
    return index < len(version_ends) and version_ends[index] == start


def _prose_version_context(text: str, start: int) -> bool:
    """Fallback single-shot check; hot paths must use precomputed ends."""
    return _PROSE_VERSION_PREFIX_RE.search(text[:start]) is not None


def _prose_number_is_money_shaped(body: str) -> bool:
    """True when ``body`` is one/two-decimal or grouped (bare money forms)."""
    if re.fullmatch(
        r"[0-9]+[.,][0-9]{1,2}"
        r"|[0-9]{1,3}(?:[" + _PROSE_GROUP_CLASS + r"][0-9]{3})+(?:[.,][0-9]{2})?",
        body,
    ):
        return True
    if re.fullmatch(
        r"[0-9]{1,3}(?:[" + _PROSE_GROUP_CLASS + r"][0-9]{3})+",
        body,
    ):
        return True
    return False


def _prose_letter_code_is_marker(code: str) -> bool:
    """True when a 3-letter token is a real ISO 4217 currency marker.

    Only codes in ``KNOWN_ISO4217_CODES`` count. Identifier fragments such as
    ``INV`` must not be treated as currency (``ref INV-2026-0042: €12.00``).
    """
    return code.upper() in KNOWN_ISO4217_CODES


def _prose_currency_at(text: str, index: int, *, facing: str) -> Optional[tuple[str, int, int]]:
    """Match a currency marker touching ``index``.

    ``facing='left'``: marker ends at ``index`` (exclusive end).
    ``facing='right'``: marker starts at ``index``.
    Returns ``(raw_marker, start, end)`` or ``None``.
    """
    if facing == "right":
        rest = text[index:]
        upper = rest.upper()
        for prefix in _PROSE_PREFIXED_DOLLARS:
            if upper.startswith(prefix.upper() if prefix != "$" else "$"):
                # Preserve exact slice length (``$`` / ``A$`` / ``US$``).
                raw = rest[: len(prefix)]
                # Letter-glued dollars may sit after letters (``US$``).
                return raw, index, index + len(prefix)
        if rest[:1] in _PROSE_CURRENCY_SYMBOLS:
            return rest[0], index, index + 1
        match = _PROSE_ISO_CODE_RE.match(rest)
        if match and _prose_letter_code_is_marker(match.group(0)):
            # Letter codes need a left boundary (not mid-word).
            if index > 0 and text[index - 1].isalpha():
                return None
            end = index + match.end()
            if end < len(text) and text[end].isalpha():
                return None
            return match.group(0), index, end
        return None

    # facing == "left": scan backwards from index
    # Prefixed dollars / symbols ending at index.
    for prefix in _PROSE_PREFIXED_DOLLARS:
        start = index - len(prefix)
        if start < 0:
            continue
        chunk = text[start:index]
        if chunk.upper() == prefix.upper() or (
            prefix == "$" and chunk == "$"
        ):
            # ``US$`` may be preceded by non-letters; letter codes for ISO
            # are handled below. Prefixed dollars intentionally allow a
            # letter run that is part of the marker itself only.
            return chunk, start, index
    if index >= 1 and text[index - 1] in _PROSE_CURRENCY_SYMBOLS:
        return text[index - 1], index - 1, index
    if index >= 3:
        chunk = text[index - 3 : index]
        if _PROSE_ISO_CODE_RE.fullmatch(chunk) and _prose_letter_code_is_marker(
            chunk
        ):
            start = index - 3
            if start > 0 and text[start - 1].isalpha():
                return None
            return chunk, start, index
    return None


def _prose_is_letter_or_number(ch: str) -> bool:
    """True for Unicode letter (``L*``) or number (``N*``) characters."""
    if not ch:
        return False
    cat = unicodedata.category(ch)
    return cat.startswith("L") or cat.startswith("N")


def _prose_skip_space_left(text: str, idx: int) -> int:
    probe = idx
    while probe > 0 and (
        text[probe - 1] == " "
        or ord(text[probe - 1]) in {0x00A0, 0x2009, 0x202F}
    ):
        probe -= 1
    return probe


def _prose_skip_space_right(text: str, idx: int) -> int:
    probe = idx
    while probe < len(text) and (
        text[probe] == " "
        or ord(text[probe]) in {0x00A0, 0x2009, 0x202F}
    ):
        probe += 1
    return probe


# Light punctuation / separators allowed between an amount and a currency
# marker (``12.00 (USD)``, ``USD: 12.00``, ``12.00/USD``, ``USD|12.00``)
# without mixing markers. Hyphen stays a sign (not listed here) so
# ``USD-12.00`` / ``EUR-12.00`` remain signed-refuse, not bare accepts.
_PROSE_CURRENCY_ADJ_PUNCT = frozenset("():[]{}/|;,")


def _prose_skip_currency_adj_right(text: str, idx: int) -> int:
    """Skip spaces and light punct when hunting a currency marker to the right."""
    probe = _prose_skip_space_right(text, idx)
    while probe < len(text) and text[probe] in _PROSE_CURRENCY_ADJ_PUNCT:
        probe += 1
        probe = _prose_skip_space_right(text, probe)
    return probe


def _prose_skip_currency_adj_left(text: str, idx: int) -> int:
    """Skip spaces and light punct when hunting a currency marker to the left."""
    probe = _prose_skip_space_left(text, idx)
    while probe > 0 and text[probe - 1] in _PROSE_CURRENCY_ADJ_PUNCT | {":"}:
        probe -= 1
        probe = _prose_skip_space_left(text, probe)
    return probe


def _prose_infix_plus_right(text: str, plus_idx: int) -> bool:
    """True when ``+`` at ``plus_idx`` introduces another amount (arithmetic)."""
    if unicodedata.normalize("NFKC", text[plus_idx]) != "+":
        return False
    after = _prose_skip_space_right(text, plus_idx + 1)
    if after < len(text) and text[after].isdigit():
        return True
    nxt = _prose_currency_at(text, after, facing="right")
    if nxt is None:
        return False
    _raw, _cs, ce = nxt
    probe_num = _prose_skip_space_right(text, ce)
    return probe_num < len(text) and text[probe_num].isdigit()


def _prose_is_brand_trailing_plus(text: str, plus_idx: int) -> bool:
    """True when ``+`` at *plus_idx* is a merchant brand trailer, not a sign.

    Covers glued ``Disney+`` / ``C++`` / ``Café+`` and spaced ``Apple TV +``
    so a following list amount (``Disney+, €18.00``) is not treated as
    signed money. Does **not** match signed surfaces like ``EUR+12.00`` /
    ``JPY+12.00`` where a digit (or currency amount) follows the ``+``.
    """
    if plus_idx < 0 or plus_idx >= len(text):
        return False
    if unicodedata.normalize("NFKC", text[plus_idx]) != "+":
        return False
    # Signed money: ``+`` immediately before a digit / currency marker
    # (``EUR+12.00`` / ``+€12.00`` / ``JPY+ 12``). List separators after a
    # brand ``+`` (``Disney+, €18.00``) stay brand trailers.
    after = plus_idx + 1
    while after < len(text) and unicodedata.normalize("NFKC", text[after]) == "+":
        after += 1
    if after < len(text) and text[after] not in ",;)]}/|":
        probe = after
        while probe < len(text) and (
            text[probe] == " " or ord(text[probe]) in {0x00A0, 0x2009, 0x202F}
        ):
            probe += 1
        if probe < len(text) and (
            text[probe].isdigit() or text[probe] in "$€£¥₹₩"
        ):
            return False
    prev = plus_idx - 1
    # Collapse runs of brand ``+`` (``C++``).
    while prev >= 0 and unicodedata.normalize("NFKC", text[prev]) == "+":
        prev -= 1
    if prev >= 0 and text[prev].isalpha():
        return True
    # Spaced brand trailer (``Apple TV +``).
    while prev >= 0 and (
        text[prev] == " " or ord(text[prev]) in {0x00A0, 0x2009, 0x202F}
    ):
        prev -= 1
    if prev < 0:
        return False
    # Letterful brand head — not a digit amount.
    return text[prev].isalpha()


def _prose_infix_plus_left(
    text: str,
    plus_idx: int,
    date_spans: Optional[Sequence[tuple[int, int]]] = None,
) -> bool:
    """True when ``+`` at ``plus_idx`` is arithmetic or a brand trailer.

    Includes suffix-currency forms such as ``12.00 EUR + 18.00 EUR`` where the
    character immediately before ``+`` is a letter of the ISO code, not a digit.
    Digits inside calendar-date spans do not count (P2-7:
    ``2026-11-12 +€12.00`` keeps the sign). Also true for merchant-trailing
    ``+`` (``Disney+`` / ``C++`` / ``Apple TV +``) so list prose
    ``Disney+, €18.00`` does not treat the next amount as signed.

    Callers in hot paths must pass precomputed ``date_spans``; recomputing
    ``_prose_date_spans`` per ``+`` is quadratic in field length.
    """
    if unicodedata.normalize("NFKC", text[plus_idx]) != "+":
        return False
    if _prose_is_brand_trailing_plus(text, plus_idx):
        return True
    prev = plus_idx - 1
    while prev >= 0 and (
        text[prev] == " " or ord(text[prev]) in {0x00A0, 0x2009, 0x202F}
    ):
        prev -= 1
    if prev < 0:
        return False
    spans = date_spans if date_spans is not None else _prose_date_spans(text)
    if text[prev].isdigit():
        if any(start <= prev < end for start, end in spans):
            return False
        return True
    # Suffix currency marker ending at ``prev`` after an amount.
    hit = _prose_currency_at(text, prev + 1, facing="left")
    if hit is None or hit[2] != prev + 1:
        return False
    before = hit[1] - 1
    while before >= 0 and (
        text[before] == " " or ord(text[before]) in {0x00A0, 0x2009, 0x202F}
    ):
        before -= 1
    if before < 0 or not text[before].isdigit():
        return False
    if any(start <= before < end for start, end in spans):
        return False
    return True


def _prose_paren_encloses_only_token(
    text: str, open_idx: int, token_start: int, token_end: int
) -> bool:
    """True when ``(`` at ``open_idx`` wraps only this money token (no other N/L)."""
    depth = 0
    for k in range(open_idx, len(text)):
        ch = text[k]
        if ch == "(":
            depth += 1
            continue
        if ch == ")":
            depth -= 1
            if depth != 0:
                continue
            for p in range(open_idx + 1, k):
                if token_start <= p < token_end:
                    continue
                if _prose_is_letter_or_number(text[p]):
                    return False
            return True
        if depth == 1 and _prose_is_letter_or_number(ch):
            if not (token_start <= k < token_end):
                return False
    return False


def _prose_is_arrow_dash(text: str, idx: int, *, facing: str) -> bool:
    """True when a dash at ``idx`` is a textual arrow, not a money sign.

    ``facing='left'``: recognize ``->`` toward the token (with whitespace
    after ``>``, as in ``match -> 12.00``) and ``<-`` further outward.
    ``facing='right'``: recognize only ``->`` with whitespace after ``>``.
    Trailing ``€12.00<-`` keeps the dash as a money sign (``<`` is a
    separator).
    """
    if idx < 0 or idx >= len(text):
        return False
    if unicodedata.normalize("NFKC", text[idx]) != "-":
        return False
    if idx + 1 < len(text) and text[idx + 1] == ">":
        after = idx + 2
        if after >= len(text):
            return True
        return text[after] == " " or ord(text[after]) in {
            0x00A0,
            0x2009,
            0x202F,
        }
    if facing == "left" and idx > 0 and text[idx - 1] == "<":
        return True
    return False


def _prose_neighborhood_is_signed(
    text: str,
    token_start: int,
    token_end: int,
    date_spans: Optional[Sequence[tuple[int, int]]] = None,
) -> bool:
    """Fail-closed signed check: walk out across non-letter/non-number chars.

    After a money token is identified, walk left and right through every
    character that is not Unicode ``L*`` / ``N*``. If a ``_PROSE_SIGN_CHARS``
    code point is reached before a letter/number, the token is signed.
    Parentheses that wrap only this token also count as signed. Infix
    ``+`` between amounts is arithmetic (not a money sign). Textual arrows
    ``->`` / ``<-`` are not money signs. Formula prose
    ``(€12.00 + €18.00 + €9.00)`` is not treated as signing each addend.
    """
    # Walk left across punctuation / symbols / spaces / signs.
    i = token_start - 1
    while i >= 0:
        ch = text[i]
        if _prose_is_letter_or_number(ch):
            break
        if ch in _PROSE_SIGN_CHARS:
            if _prose_is_arrow_dash(text, i, facing="left"):
                i -= 1
                continue
            if _prose_infix_plus_left(text, i, date_spans=date_spans):
                break
            return True
        if ch == "(":
            if _prose_paren_encloses_only_token(
                text, i, token_start, token_end
            ):
                return True
            # Non-enclosing ``(`` (formula / noise): keep walking for signs.
            i -= 1
            continue
        i -= 1

    # Walk right.
    j = token_end
    while j < len(text):
        ch = text[j]
        if _prose_is_letter_or_number(ch):
            break
        if ch in _PROSE_SIGN_CHARS:
            if _prose_is_arrow_dash(text, j, facing="right"):
                j += 1
                continue
            if _prose_infix_plus_right(text, j):
                break
            return True
        if ch == ")":
            # Enclosing ``)``: find matching ``(`` to the left of the token.
            k = token_start - 1
            enclosed = False
            while k >= 0 and not _prose_is_letter_or_number(text[k]):
                if text[k] == "(":
                    if _prose_paren_encloses_only_token(
                        text, k, token_start, token_end
                    ):
                        return True
                    enclosed = True
                    break
                k -= 1
            # Non-enclosing ``)``: keep walking for trailing signs
            # (``€12.00)-``).
            if not enclosed:
                j += 1
                continue
            break
        j += 1

    return False


def _expand_prose_money_token(
    text: str,
    num_start: int,
    num_end: int,
    date_spans: Optional[Sequence[tuple[int, int]]] = None,
) -> tuple[int, int, bool, list[str]]:
    """Expand a number span into a money token.

    Returns ``(token_start, token_end, signed, currency_markers)``.
    Identifier-glued hyphens (``charge-99.00``) are not treated as signs and
    are not consumed; callers should skip those numbers as non-money.

    Immediate adjacent signs set ``signed``; separator-tolerant signed
    detection is applied afterward via ``_prose_neighborhood_is_signed``.
    """
    start = num_start
    end = num_end
    signed = False
    markers: list[str] = []

    def _is_id_glued_hyphen(pos: int) -> bool:
        """True when ``text[pos]`` is a dash-like sign glued to an identifier."""
        if pos < 0 or pos >= len(text):
            return False
        ch = text[pos]
        # Only hyphen-like signs participate in identifier glue; ``+`` does not.
        if ch not in _PROSE_SIGN_CHARS:
            return False
        if unicodedata.normalize("NFKC", ch) != "-":
            return False
        return pos > 0 and (text[pos - 1].isalnum() or text[pos - 1] == "_")

    # Grow left: spaces / light punct, then minus-type sign or currency.
    growing = True
    while growing:
        growing = False
        probe = _prose_skip_space_left(text, start)
        if probe <= 0:
            break
        cursor = probe - 1
        if text[cursor] in _PROSE_SIGN_CHARS:
            if _prose_infix_plus_left(text, cursor, date_spans=date_spans):
                break
            if _is_id_glued_hyphen(cursor):
                # ``EUR-12.00``: hyphen after a currency marker is a sign,
                # not identifier glue (unlike ``charge-99.00``).
                cur_hit = _prose_currency_at(text, cursor, facing="left")
                if cur_hit is None:
                    break
                raw, m_start, m_end = cur_hit
                if m_end != cursor:
                    break
                markers.append(raw)
                signed = True
                start = m_start
                growing = True
                continue
            signed = True
            start = cursor
            growing = True
            continue
        # ``USD: 12.00`` / ``(USD) 12.00`` / ``USD/12.00``: skip ``:`` /
        # brackets / slash-like separators to the marker. Hyphen stays in
        # the sign branch below (``USD-12.00`` remains signed-refuse).
        currency_probe = _prose_skip_currency_adj_left(text, start)
        hit = _prose_currency_at(text, currency_probe, facing="left")
        if hit is not None:
            raw, m_start, m_end = hit
            if m_end != currency_probe:
                break
            # Second marker on the same number → mixed / refuse (do not
            # silently drop). A separate preceding amount is a different
            # candidate to the left.
            if markers:
                raise OnlyWhenFindingError(
                    "free prose money figure mixes currency markers"
                )
            markers.append(raw)
            start = m_start
            growing = True
            continue
        break

    # Grow right: spaces / light punct, then minus-type sign or currency.
    # Do not cross a second currency marker into another amount
    # (``€12.00 €999.00`` → two tokens). A trailing second marker with no
    # following digits (``€12.00$``) refuses as mixed.
    growing = True
    while growing:
        growing = False
        cursor = _prose_skip_space_right(text, end)
        if cursor >= len(text):
            break
        if text[cursor] in _PROSE_SIGN_CHARS:
            if _prose_infix_plus_right(text, cursor):
                break
            signed = True
            end = cursor + 1
            growing = True
            continue
        # ``12.00 (USD)`` / ``12.00/USD``: skip brackets / separators to the
        # marker, then trailing closer.
        currency_cursor = _prose_skip_currency_adj_right(text, end)
        hit = _prose_currency_at(text, currency_cursor, facing="right")
        if hit is not None:
            raw, _m_start, m_end = hit
            after = _prose_skip_space_right(text, m_end)
            digits_follow = after < len(text) and text[after].isdigit()
            # A calendar date after the marker is not a following amount
            # (``12.00 USD 2026-11-12`` keeps USD on 12.00).
            if digits_follow and _prose_digits_begin_calendar_date(
                text, after, date_spans=date_spans
            ):
                digits_follow = False
            if markers:
                if digits_follow:
                    # Next amount owns this marker (``€12.00 €999.00``).
                    break
                raise OnlyWhenFindingError(
                    "free prose money figure mixes currency markers"
                )
            if digits_follow:
                # Do not steal a following amount's marker
                # (``order #A-12345 €12.00``).
                break
            markers.append(raw)
            end = m_end
            closer = _prose_skip_space_right(text, end)
            if closer < len(text) and text[closer] in ")]":
                end = closer + 1
            growing = True
            continue
        break

    # Matched parentheses tightly wrapping the expanded token → signed.
    left = _prose_skip_space_left(text, start)
    right = _prose_skip_space_right(text, end)
    if (
        left > 0
        and text[left - 1] == "("
        and right < len(text)
        and text[right] == ")"
        and _prose_paren_encloses_only_token(
            text, left - 1, start, end
        )
    ):
        signed = True
        start = left - 1
        end = right + 1

    return start, end, signed, markers


def _money_figures_in_text(text: str) -> list[tuple[Decimal, Optional[str]]]:
    """Extract ``(amount, currency_or_None)`` from free prose (fail closed)."""
    figures, _covered = _extract_prose_money_figures(text)
    return figures


def _extract_prose_money_figures(
    text: str,
) -> tuple[list[tuple[Decimal, Optional[str]]], list[tuple[int, int]]]:
    """Extract money figures and their covered spans from free prose.

    Builds structural money tokens around ASCII number candidates: optional
    signs and currency markers on either side (any order). Any sign refuses.

    Scans the **NFKC-normalized** form of ``text`` (same surface as the prose
    allowlist) so compatibility hyphens cannot bypass sign detection.
    Returns ``(figures, covered_spans)`` on the NFKC surface.
    """
    if not isinstance(text, str) or not text:
        return [], []

    text = unicodedata.normalize("NFKC", text)

    # Mask date spans before number scanning so whitespace thousands-grouping
    # cannot bridge a date into a following amount (``2026-11-12 999.00``),
    # and so glued ISO tails (``2026-11-12999.00``) peel to a date + remainder.
    # Indices stay aligned with ``text`` (same-length space replacement).
    excluded = _prose_date_spans(text)
    version_ends = _prose_version_end_positions(text)
    scan_text = text
    if excluded:
        chars = list(text)
        for ex_start, ex_end in excluded:
            for i in range(ex_start, ex_end):
                chars[i] = " "
        scan_text = "".join(chars)

    # Covered money-token spans stay sorted / non-overlapping (left-to-right
    # append). Overlap probes use bisect so dense amount lists stay
    # O(n log n) instead of O(n²) linear scans (P3-23).
    covered: list[tuple[int, int]] = []
    out: list[tuple[Decimal, Optional[str]]] = []

    def _already_covered(start: int, end: int) -> bool:
        return _prose_sorted_spans_overlap(start, end, covered)

    def _currency_follows_number(num_end: int) -> bool:
        """True when a currency marker follows the number (spaces allowed)."""
        cursor = _prose_skip_space_right(text, num_end)
        if cursor >= len(text):
            return False
        return _prose_currency_at(text, cursor, facing="right") is not None

    def _date_boundary_before_number(num_start: int) -> bool:
        """Number starts at a date end, or after ``.`` / ``-`` glued to a date."""
        if _prose_immediately_after_date(num_start, excluded):
            return True
        if num_start <= 0:
            return False
        prev = text[num_start - 1]
        if prev in _PROSE_DATE_GLUE_CHARS and _prose_immediately_after_date(
            num_start - 1, excluded
        ):
            return True
        return False

    for match in _PROSE_NUM_CANDIDATE_RE.finditer(scan_text):
        num_start, num_end = match.start(), match.end()
        body = match.group(0)
        # Date spans are masked to spaces; skip any residual overlap.
        if _prose_range_excluded(num_start, num_end, excluded):
            continue
        if _prose_version_context_at(num_start, version_ends):
            continue

        after_date = _date_boundary_before_number(num_start)

        # Leading decimal fraction ``.12`` / ``,50`` → ``0.12`` / ``0,50``.
        # Never treat ``.12`` as integer ``12``. Domain / host labels
        # (``www.3m.com`` / ``www.7-eleven.com``) keep the dot as a DNS
        # separator: a letter immediately before the dot is not a money
        # fraction introducer.
        leading_fraction = False
        if (
            not after_date
            and num_start > 0
            and text[num_start - 1] in ".,"
            and (
                num_start < 2
                or not (
                    text[num_start - 2].isdigit() or text[num_start - 2].isalpha()
                )
            )
            and body.isdigit()
        ):
            if not (1 <= len(body) <= 2):
                raise OnlyWhenFindingError(
                    "free prose contains an invalid money figure"
                )
            leading_fraction = True
            body = f"0{text[num_start - 1]}{body}"
            num_start = num_start - 1

        # Identifier-glued hyphen before the number (charge-99.00): not money.
        # Exceptions:
        # - hyphen after a currency marker (EUR-12.00) is a sign
        # - letter-hyphen-amount with a currency marker *after* the number
        #   (Refund-999.00 USD) is money
        # - hyphen / digit immediately after a date boundary is not id-glue
        #   (``2026-11-01-999.00``, ``2026-11-12999.00``)
        # Leading-fraction numbers start at ``.`` / ``,`` — not a sign hyphen.
        if (
            not leading_fraction
            and num_start > 0
            and text[num_start - 1] in _PROSE_SIGN_CHARS
        ):
            hy = num_start - 1
            if unicodedata.normalize("NFKC", text[hy]) == "-" and hy > 0 and (
                text[hy - 1].isalnum() or text[hy - 1] == "_"
            ):
                cur_hit = _prose_currency_at(text, hy, facing="left")
                if cur_hit is None or cur_hit[2] != hy:
                    if not after_date and not _currency_follows_number(num_end):
                        continue

        token_start, token_end, signed, markers = _expand_prose_money_token(
            text, num_start, num_end, date_spans=excluded
        )
        if leading_fraction:
            token_start = min(token_start, num_start)

        money_shaped = _prose_number_is_money_shaped(body) or leading_fraction
        if not markers and not money_shaped:
            # Plain integers count only when currency-adjacent.
            continue

        # Fail-closed neighborhood walk (signs across any non-L*/N* separators).
        if markers or money_shaped:
            if _prose_neighborhood_is_signed(
                text, token_start, token_end, date_spans=excluded
            ):
                signed = True

        # Word-glued letter-hyphen-amount with a following currency marker
        # (``Refund-999.00 USD``) is unsigned money: the hyphen is identifier
        # glue, not a sign. Only the *prefix* hyphen is cleared — a trailing
        # sign (``Refund-12.00 EUR-``) stays signed.
        if signed and (markers or after_date) and not leading_fraction:
            hy = num_start - 1
            if (
                num_start > 0
                and text[hy] in _PROSE_SIGN_CHARS
                and unicodedata.normalize("NFKC", text[hy]) == "-"
                and hy > 0
                and (text[hy - 1].isalnum() or text[hy - 1] == "_")
            ):
                cur_hit = _prose_currency_at(text, hy, facing="left")
                if cur_hit is None or cur_hit[2] != hy:
                    if markers or after_date:
                        if token_start <= hy < num_start:
                            token_start = num_start
                        # Keep signed when any sign remains at/after the number.
                        signed = any(
                            text[i] in _PROSE_SIGN_CHARS
                            for i in range(num_start, token_end)
                        )
                        if not signed:
                            j = token_end
                            while j < len(text):
                                ch = text[j]
                                if _prose_is_letter_or_number(ch):
                                    break
                                if ch in _PROSE_SIGN_CHARS:
                                    if _prose_is_arrow_dash(
                                        text, j, facing="right"
                                    ):
                                        j += 1
                                        continue
                                    if _prose_infix_plus_right(text, j):
                                        break
                                    signed = True
                                    break
                                # P2-7: keep scanning past ``)`` so
                                # ``(Refund-12.00 EUR)-`` stays signed.
                                if ch == ")":
                                    j += 1
                                    continue
                                j += 1

        # Signed money-shaped / currency-adjacent tokens refuse before glue
        # skips (``-12.00`` is signed money, not an identifier).
        if signed and (markers or money_shaped):
            if _already_covered(token_start, token_end):
                continue
            covered.append((token_start, token_end))
            raise OnlyWhenFindingError(
                "free prose contains signed money figure; "
                "amounts must be non-negative"
            )

        # Identifier / id-continuation skips are fail-closed for money-shaped
        # spans: never silently drop a money-shaped (or currency-marked) figure
        # unless it is date-boundary glue or letter-hyphen id-shape without a
        # following currency (``charge-99.00``).
        if not markers and not leading_fraction:
            left_alnum_glue = (
                not after_date
                and num_start > 0
                and (
                    text[num_start - 1].isalnum() or text[num_start - 1] == "_"
                )
            )
            right_alnum_glue = num_end < len(text) and (
                text[num_end].isalnum() or text[num_end] == "_"
            )
            leading_dot_id = (
                not after_date
                and num_start > 0
                and text[num_start - 1] == "."
            )
            # Trailing ``.`` + digit is an id continuation (``file.99.00`` /
            # ``12.11.2026…`` before peel). Sentence-final ``999.00.`` is not.
            trailing_dot_id = (
                num_end < len(text)
                and text[num_end] == "."
                and num_end + 1 < len(text)
                and text[num_end + 1].isdigit()
            )
            if left_alnum_glue or right_alnum_glue or leading_dot_id or trailing_dot_id:
                if money_shaped:
                    # Money-shaped id-continuation cannot be dropped: emit
                    # (caller validates) rather than ACCEPT with empty figures.
                    pass
                else:
                    continue

        if _already_covered(token_start, token_end):
            continue
        covered.append((token_start, token_end))

        currency: Optional[str] = None
        if markers:
            codes = {_map_prose_currency_marker(m) for m in markers}
            if len(codes) != 1:
                raise OnlyWhenFindingError(
                    "free prose money figure mixes currency markers"
                )
            currency = next(iter(codes))

        out.append((_parse_prose_money_number_body(body), currency))

    return out, covered


def _backstop_blank_span(chars: list[str], start: int, end: int) -> None:
    for i in range(max(0, start), min(end, len(chars))):
        chars[i] = " "


def _backstop_id_token_char(ch: str) -> bool:
    return ch.isalnum() or ch in "#_-"


def _backstop_blank_exact_allowed_ids(
    text: str, chars: list[str], allowed_ids: AbstractSet[str]
) -> None:
    """Blank tokens that exactly equal an allowed citation/row id."""
    if not allowed_ids:
        return
    for aid in allowed_ids:
        if not aid:
            continue
        start = 0
        while True:
            idx = text.find(aid, start)
            if idx < 0:
                break
            end = idx + len(aid)
            left_ok = idx == 0 or not _backstop_id_token_char(text[idx - 1])
            right_ok = end >= len(text) or not _backstop_id_token_char(text[end])
            if left_ok and right_ok:
                _backstop_blank_span(chars, idx, end)
            start = idx + 1


def _backstop_date_has_clean_follow(text: str, end: int) -> bool:
    """True when a date ending at ``end`` is followed by a blankable boundary.

    Allowed: end of text; whitespace; or punctuation from
    ``_BACKSTOP_DATE_FOLLOW_PUNCT`` that is not itself followed by a digit
    (optional whitespace between punct and the next non-space). A date
    followed by a digit, or by a separator+digit, is not blankable.
    """
    if end >= len(text):
        return True
    ch = text[end]
    if ch.isspace():
        return True
    if ch.isdigit():
        return False
    if ch in _BACKSTOP_DATE_FOLLOW_PUNCT:
        probe = end + 1
        while probe < len(text) and text[probe].isspace():
            probe += 1
        if probe < len(text) and text[probe].isdigit():
            return False
        return True
    # Other separators (``/``, ``-``, currency, letters, …): not a clean
    # follow — leave the date digits for the allowlist (fail closed).
    return False


def _backstop_blank_calendar_dates(text: str, chars: list[str]) -> None:
    """Blank validated calendar dates only when the follow boundary is clean."""
    for match in _PROSE_DATE_RE.finditer(text):
        if not _prose_regex_date_is_calendar_valid(match.group(0)):
            continue
        if not _backstop_date_has_clean_follow(text, match.end()):
            continue
        _backstop_blank_span(chars, match.start(), match.end())


def _backstop_neighbor_is_currency(text: str, index: int, *, facing: str) -> bool:
    """True when a currency symbol or ISO code touches ``index`` outward."""
    if facing == "left":
        if index < 0:
            return False
        if text[index] in _PROSE_CURRENCY_SYMBOLS:
            return True
        hit = _prose_currency_at(text, index + 1, facing="left")
        return hit is not None and hit[2] == index + 1
    if index >= len(text):
        return False
    if text[index] in _PROSE_CURRENCY_SYMBOLS:
        return True
    hit = _prose_currency_at(text, index, facing="right")
    return hit is not None and hit[1] == index


def _backstop_pos_in_spans(
    pos: int, spans: Sequence[tuple[int, int]]
) -> bool:
    return any(start <= pos < end for start, end in spans)


# Equation / total-claim surfaces inside a merchant span (false arithmetic).
# Word-boundary verbal ops so ``Payless`` is not treated as ``less``.
# Verbal set stays aligned with prose equality lemmas plus arithmetic ops.
_MERCHANT_EQUATION_VERBAL_TOKENS = frozenset(
    token
    for token in (
        _PROSE_EQ_LEMMA_TOKENS
        | _PROSE_ADVERBIAL_TOTAL_LEMMAS
        | {t for t in _PROSE_OP_GAP_TOKENS if t.isalpha()}
        | {t for t in _PROSE_MUL_GAP_TOKENS if t.isalpha()}
        | {t for t in _PROSE_DIV_GAP_TOKENS if t.isalpha()}
        | {t for t in _PROSE_SUB_GAP_TOKENS if t.isalpha()}
    )
    if token.isalpha()
)
_MERCHANT_EQUATION_SURFACE_RE = re.compile(
    # Include ASCII/Unicode subtraction and ``*`` / ``/`` so
    # ``12 - 9 becomes 999`` / ``12 * 9 equates to 999`` / ``12 / 9`` are
    # equation surfaces (not blanked before the unified equation stream).
    # Brand hyphens (``7-Eleven``) are masked before this search in
    # ``_merchant_span_has_equation_surface``.
    r"[+\-−=*/÷=≈×&]|-->|->|=>|→|⇒|"
    r"(?<![A-Za-z])(?:{})(?![A-Za-z])".format(
        "|".join(
            re.escape(token)
            for token in sorted(
                _MERCHANT_EQUATION_VERBAL_TOKENS, key=len, reverse=True
            )
        )
    ),
    re.IGNORECASE,
)
# Brand-internal hyphen between a digit and a letter (``7-Eleven``) — not
# arithmetic subtraction. Masked before equation-surface detection.
_MERCHANT_BRAND_HYPHEN_RE = re.compile(r"(?<=\d)[-−](?=[A-Za-z])")
# Always-open brand slash — only the literal whole-token ``24/7`` /
# ``24 / 7`` (optional spaces around the slash), not other digit/digit
# pairs. Masked before equation-surface detection so ``24/7 Fitness`` /
# ``Cafe 24/7`` stay blankable while ``12/7 Fitness`` / ``24/3 Gym`` still
# refuse as adjacent numerics / division.
_MERCHANT_BRAND_SLASH_RE = re.compile(r"(?<!\d)24\s*/\s*7(?!\d)")
# Payment / debt verbs that turn a bare integer into an unsupported amount
# claim inside a merchant span (``You paid 999`` / ``Payment of 999`` /
# ``You transferred 999`` / ``Balance due 999`` / ``You sent 999`` /
# ``You withdrew 999`` / ``You borrowed 999``).
# Count nouns (``charges`` / ``payments`` as bare N-counts) stay out so
# ordinary ``3 charges`` merchants remain blankable / acceptable.
_MERCHANT_PAYMENT_AMOUNT_VERBS: frozenset[str] = frozenset(
    {
        "paid",
        "pay",
        "pays",
        "paying",
        "spent",
        "spend",
        "spends",
        "spending",
        "owe",
        "owed",
        "owes",
        "owing",
        "cost",
        "costs",
        "costing",
        "charged",
        "billed",
        "debited",
        "credited",
        "payment",
        "payments",
        "transfer",
        "transfers",
        "transferred",
        "transferring",
        "balance",
        "balances",
        "due",
        # Transfer / debt family (spaced ``You sent 999`` / glued ``YouPaid999``).
        "sent",
        "send",
        "sends",
        "sending",
        "withdrew",
        "withdraw",
        "withdraws",
        "withdrawing",
        "withdrawn",
        "borrowed",
        "borrow",
        "borrows",
        "borrowing",
        "lent",
        "lend",
        "lends",
        "lending",
        "repaid",
        "repay",
        "repays",
        "repaying",
        "remitted",
        "remit",
        "remits",
        "remitting",
        "wired",
        "wire",
        "wires",
        "wiring",
        "debt",
        "debts",
        "loan",
        "loans",
        "loaned",
        "loaning",
        # Deposit / deduct / invoice / assess / remit / disburse / settle /
        # collect family (``You deposited 999`` / ``We deducted 999``).
        "deposited",
        "deposit",
        "deposits",
        "depositing",
        "deducted",
        "deduct",
        "deducts",
        "deducting",
        "deduction",
        "deductions",
        "invoiced",
        "invoice",
        "invoices",
        "invoicing",
        "assessed",
        "assess",
        "assesses",
        "assessing",
        "assessment",
        "assessments",
        "disbursed",
        "disburse",
        "disburses",
        "disbursing",
        "disbursement",
        "disbursements",
        "settled",
        "settle",
        "settles",
        "settling",
        "settlement",
        "settlements",
        "collected",
        "collect",
        "collects",
        "collecting",
        "collection",
        "collections",
        "billed",
        "bill",
        "bills",
        "billing",
        # Escrow / withhold / garnish / refund / forfeit / pledge / stake
        # settlement family (``You escrowed 999`` / ``We withheld 999`` /
        # ``You refunded 999`` / ``You staked 999``).
        "escrowed",
        "escrow",
        "escrows",
        "escrowing",
        "withheld",
        "withhold",
        "withholds",
        "withholding",
        "garnished",
        "garnish",
        "garnishes",
        "garnishing",
        "reimbursed",
        "reimburse",
        "reimburses",
        "reimbursing",
        "reimbursement",
        "reimbursements",
        "refunded",
        "refund",
        "refunds",
        "refunding",
        "forfeited",
        "forfeit",
        "forfeits",
        "forfeiting",
        "pledged",
        "pledge",
        "pledges",
        "pledging",
        "staked",
        "stake",
        "stakes",
        "staking",
    }
)
# Promotional percent claim tails (``100% cashback`` / ``90% off`` /
# ``100% refund`` / ``50% cheaper`` / ``50% price cut`` /
# ``50% reduction`` / ``50% markdown`` / ``100% reimbursement`` /
# ``50% lower fees`` / ``50% fee waiver``).
_MERCHANT_PROMO_PERCENT_TAILS: frozenset[str] = frozenset(
    {
        "cashback",
        "cashbacks",
        "off",
        "discount",
        "discounts",
        "promo",
        "promos",
        "promotion",
        "promotions",
        "rebate",
        "rebates",
        "reward",
        "rewards",
        "bonus",
        "bonuses",
        "back",
        "refund",
        "refunds",
        "refunded",
        "cheaper",
        "cheap",
        "cut",
        "cuts",
        "price",
        "prices",
        "reduction",
        "reductions",
        "markdown",
        "markdowns",
        "reimbursement",
        "reimbursements",
        "reimburse",
        "reimbursed",
        "reimburses",
        "reimbursing",
        "savings",
        "saving",
        "deal",
        "deals",
        "sale",
        "sales",
        "lower",
        "less",
        "fewer",
        "reduced",
        "waiver",
        "waivers",
        "waive",
        "waived",
        "waives",
        "waiving",
        "fee",
        "fees",
        "credit",
        "credits",
    }
)
# Word-form percent markers (``percent`` / ``pct``); ``per``+``cent`` is a
# two-token British spelling handled in ``_span_has_percent_marker``.
_MERCHANT_PERCENT_WORD_TOKENS: frozenset[str] = frozenset(
    {
        "percent",
        "percentage",
        "percentages",
        "pct",
        "pc",
    }
)


def _merchant_span_has_equation_surface(span: str) -> bool:
    """True when a merchant span embeds a multi-operand equation claim.

    Requires at least two bare numeric operands so ordinary operator-like
    merchant names (``Less Is More`` / ``Plus500`` / ``AT&T 5G`` /
    ``Plus Fitness``) stay blankable while ``12 & 18 made 999`` and
    ``12 - 9 -> 999`` still qualify. A lone equality verb introducing a
    bound count phrase (``You made 0 charges``) is not an equation surface.
    Brand hyphens (``7-Eleven`` / ``7-Eleven Store 123``), always-open
    brand slashes (``24/7 Fitness`` / ``Cafe 24/7``), and day-range hyphens
    (``mon-fri: hours from 9 to 5``) are masked so ordinary brand /
    schedule punctuation is not treated as arithmetic.
    """
    masked = _MERCHANT_BRAND_HYPHEN_RE.sub(" ", span)
    masked = _MERCHANT_BRAND_SLASH_RE.sub(" ", masked)
    masked = _MERCHANT_DAY_RANGE_HYPHEN_RE.sub(" ", masked)
    if _MERCHANT_EQUATION_SURFACE_RE.search(masked) is None:
        return False
    digit_matches = [
        match
        for match in _BARE_DIGIT_NUM_RE.finditer(masked)
        if not any(ch in ".," for ch in match.group(0))
    ]
    if len(digit_matches) < 2:
        return False
    return True


def _merchant_payment_left_run_is_claim(left_run: str) -> bool:
    """True when a letter run glued before an amount is a payment/debt claim.

    Exact verbs (``paid999``) qualify. CamelCase / host+verb glue
    (``YouPaid999`` / ``weSent999``) qualifies when any camel part or a
    trailing payment/debt stem matches the verb set — not only whole-run
    exact membership.
    """
    if not left_run:
        return False
    folded = left_run.casefold()
    if folded in _MERCHANT_PAYMENT_AMOUNT_VERBS:
        return True
    # Original-case camel split so ``YouPaid`` → ``you`` + ``paid``.
    parts = _split_camel_case_word(left_run)
    if any(part in _MERCHANT_PAYMENT_AMOUNT_VERBS for part in parts):
        return True
    # Trailing stem after a subject/host prefix (``youpaid`` / ``wesent``).
    for verb in sorted(_MERCHANT_PAYMENT_AMOUNT_VERBS, key=len, reverse=True):
        if len(folded) <= len(verb) or not folded.endswith(verb):
            continue
        before = folded[: -len(verb)]
        if before and before.isalpha():
            return True
    return False


def _merchant_span_has_payment_amount_surface(span: str) -> bool:
    """True when *span* embeds a payment/debt verb near a bare amount digit.

    Count phrases (``3 charges`` / ``3 payments``) and calendar dates
    (``payment was made on 2026-10-01``) are not payment-amount claims even
    when the vocabulary overlaps. Glued stems (``paid999`` / ``owe999`` /
    ``YouPaid999``) still qualify when the left letter run is a payment
    claim (exact verb, camel part, or host+verb suffix).
    """
    if not any(ch.isdigit() for ch in span):
        return False
    tokens = [word for word, _s, _e in _prose_letter_tokens(span)]
    # Also expand camelCase tokens so ``YouPaid`` contributes ``paid``.
    expanded: list[str] = list(tokens)
    for raw in _LETTER_WORD_RE.findall(span):
        expanded.extend(_split_camel_case_word(raw))
    has_payment_verb = any(
        token in _MERCHANT_PAYMENT_AMOUNT_VERBS for token in expanded
    )
    date_spans = [
        (start, end)
        for start, end in _prose_date_spans(span)
    ]
    # Any standalone digit run (not mid-token like ``3M`` / ``B2B``).
    for match in _BARE_DIGIT_NUM_RE.finditer(span):
        start, end = match.start(), match.end()
        if any(span_start <= start and end <= span_end for span_start, span_end in date_spans):
            continue
        if any(ch in ".," for ch in match.group(0)):
            if has_payment_verb:
                return True
            continue
        left_alpha = start > 0 and span[start - 1].isalpha()
        right_alpha = end < len(span) and span[end].isalpha()
        if left_alpha:
            # Glued payment stem + amount (``paid999`` / ``YouPaid999``).
            j = start
            while j > 0 and span[j - 1].isalpha():
                j -= 1
            left_run = span[j:start]
            if _merchant_payment_left_run_is_claim(left_run):
                if right_alpha:
                    continue
                return True
            continue
        if right_alpha:
            continue
        if not has_payment_verb:
            continue
        # Bound count phrases are not unsupported payment amounts.
        if _bound_count_noun_after(span, end) is not None:
            continue
        if _bound_count_noun_before(span, start) is not None:
            continue
        return True
    return False


# Structural from-amount price-change surface: a span embeds a from-amount
# (``from <num>`` / ``from<num>`` / alphabetic glue ``wentfrom 12`` /
# ``increasedfrom 12`` / digit-glued reverse ``to18from12``) AND any other
# distinct numeric amount anywhere before OR after that from-amount.
# The gap between amounts is unbounded non-digit text/punctuation — no
# bridge-length cap, no connector allowlist — scanned in O(n) without
# nested quantifiers. That permanently closes forward and reverse
# connector whack-a-mole (``to`` / ``by`` / ``through`` / ``thru`` /
# ``until`` / ``till`` / ``into`` / ``up to`` / dash / ``/`` / ``~`` /
# ``..`` / ``...`` / ``→`` / ``->`` / ``=>`` / ``⇒`` / ``➜`` / ``:`` /
# long whitespace filler / …) and reverse-order forms
# (``increased through 18 from 12`` / ``by 18 from 12``).
#
# After ``from``, any non-alphanumeric separator run (``[^A-Za-z0-9]*``)
# may sit before the digit body — not a punctuation allowlist. That
# covers glued operands (``from12`` / ``from12to18``), signed /
# currency / paren / brace / slash / tilde / angle wrappers
# (``from -12`` / ``from $12`` / ``from (12)`` / ``from {12}`` /
# ``from /12`` / ``from ~12`` / ``from <12>`` / ``from@12``), and
# keeps lone single-number brands blankable (``From12 Coffee`` /
# ``Upto18 Fitness`` lack a second amount). Whole-span hours/schedule
# exemptions still apply before this scan. Calendar-date digit runs
# do not count as amounts.
#
# Both arms are strictly linear: the letterful arm starts only at
# non-alnum boundaries (one attempt per word); the digit-glued arm is a
# fixed-width lookbehind. Separator + amount capture has no nested
# quantifiers. Companion amounts are bare digit bodies only — wrappers
# are non-digit so they never need a prefix class (and a prefix class
# star under ``finditer`` would be quadratic on wrapper filler).
_MERCHANT_FROM_AMOUNT_RE = re.compile(
    r"(?i)(?:"
    r"(?:^|(?<![A-Za-z0-9]))[A-Za-z]*from"
    r"|"
    r"(?<=\d)from"
    r")[^A-Za-z0-9]*"
    r"(\d+(?:[.,]\d+)*)"
)
# Companion amounts are bare digit bodies (date-span checks stay
# digit-bounded). Leading wrappers (``-18`` / ``(18)`` / ``$18`` /
# ``{18}`` / ``/18``) are non-digit so they do not need a prefix class.
_MERCHANT_COMPANION_AMOUNT_RE = re.compile(r"(\d+(?:[.,]\d+)*)")
# Schedule heads that keep genuine hours/open ranges blankable when they
# introduce the range (``hours from 9 to 5`` / ``open from 10 to 18`` /
# ``hours 9 to 5``). A bare unit ``hour`` / ``hourly`` elsewhere in the
# span (``Hourly rate went from 12 to 18 per hour``) is NOT enough.
_MERCHANT_HOURS_SCHEDULE_HEADS: frozenset[str] = frozenset(
    {
        "hour",
        "hours",
        "open",
        "opens",
        "opened",
        "opening",
        "close",
        "closes",
        "closed",
        "closing",
        "schedule",
        "schedules",
        "scheduled",
    }
)
# Optional am/pm on a clock endpoint (``9am`` / ``9 am`` / ``9a.m.`` /
# ``5pm`` / ``5 p.m.``). Used inside the schedule range so glued and spaced
# meridian forms share one exemption with bare ``9 to 5``.
_MERCHANT_HOURS_SCHEDULE_MERIDIAN = r"(?:\s*(?:a\.?m\.?|p\.?m\.?))?"
# ``hours from 9 to 5`` / ``open from 10 to 18`` / ``hours 9 to 5`` /
# ``open from 9am to 5pm`` / ``opening hours from9to5``.
# ``\s*`` (not ``\s+``) after optional ``from`` and around ``to`` so glued
# schedule operands still match (``Hours from9to5`` / ``hours from 9to5`` /
# ``open from10 to18`` / ``open from 10to18`` / ``from9to5``). Schedule
# heads stay spaced (``\s+``) so bare price-change claims without a head
# (``Fare increased from 12to18``) keep refusing via the structural
# from-amount companion scan in ``_merchant_span_has_price_change_surface``.
# Fillers between the head and the range are captured and validated in
# ``_merchant_span_is_hours_schedule_from_to`` — never arbitrary words.
_MERCHANT_HOURS_SCHEDULE_FROM_TO_RE = re.compile(
    r"(?i)(?:^|(?<![A-Za-z0-9]))(?:{})\s+".format(
        "|".join(
            re.escape(tok)
            for tok in sorted(_MERCHANT_HOURS_SCHEDULE_HEADS, key=len, reverse=True)
        )
    )
    # Never let fillers swallow ``from`` — that token belongs to the range.
    + r"(?P<fillers>(?:(?!from\b)[A-Za-z]+\s+){0,2})"
    + r"(?P<range>(?:from\s*)?\d+(?:[.,]\d+)*"
    + _MERCHANT_HOURS_SCHEDULE_MERIDIAN
    + r"\s*to\s*\d+(?:[.,]\d+)*"
    + _MERCHANT_HOURS_SCHEDULE_MERIDIAN
    + r")"
)
# Fully spaced ``from <num> to <num>`` / ``<num> to <num>`` ranges may keep
# at most two schedule/day fillers (``opens today from 9 to 5``). Glued
# ranges (missing whitespace around ``from`` / ``to``) require the head to
# sit immediately before the range — no fillers. Meridian suffixes are
# allowed on either endpoint.
_MERCHANT_HOURS_SCHEDULE_SPACED_RANGE_RE = re.compile(
    r"(?i)^(?:from\s+)?\d+(?:[.,]\d+)*"
    + _MERCHANT_HOURS_SCHEDULE_MERIDIAN
    + r"\s+to\s+\d+(?:[.,]\d+)*"
    + _MERCHANT_HOURS_SCHEDULE_MERIDIAN
    + r"$"
)
_MERCHANT_HOURS_SCHEDULE_DAY_FILLERS: frozenset[str] = frozenset(
    {
        "today",
        "tomorrow",
        "yesterday",
        "daily",
        "nightly",
        "weekly",
        "weekday",
        "weekdays",
        "weekend",
        "weekends",
        "morning",
        "afternoon",
        "evening",
        "night",
        "noon",
        "midnight",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "mon",
        "tue",
        "tues",
        "wed",
        "thu",
        "thur",
        "thurs",
        "fri",
        "sat",
        "sun",
    }
)
# Day-range hyphen between alphabetic day tokens (``mon-fri`` / ``Mon-Fri``)
# — not arithmetic subtraction. Masked so schedule aliases like
# ``mon-fri: hours from 9 to 5`` stay blankable after the hours exemption.
_MERCHANT_DAY_RANGE_HYPHEN_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:{})[-−](?:{})(?![A-Za-z0-9])".format(
        "|".join(
            re.escape(tok)
            for tok in sorted(
                _MERCHANT_HOURS_SCHEDULE_DAY_FILLERS, key=len, reverse=True
            )
        ),
        "|".join(
            re.escape(tok)
            for tok in sorted(
                _MERCHANT_HOURS_SCHEDULE_DAY_FILLERS, key=len, reverse=True
            )
        ),
    )
)
# Price-change / financial / billing tokens that fail-close the hours
# schedule exemption anywhere in the alias (``Fare increased hours from
# 12to18`` / ``hours rate from12to18`` / ``closing sale from12to18``).
# Kept as defense-in-depth; the structural allowlist below is the primary
# gate against unknown promo/pricing words before a schedule head.
_MERCHANT_HOURS_SCHEDULE_FINANCIAL_BLOCKERS: frozenset[str] = frozenset(
    {
        "fare",
        "fares",
        "rate",
        "rates",
        "price",
        "prices",
        "priced",
        "pricing",
        "sale",
        "sales",
        "fee",
        "fees",
        "cost",
        "costs",
        "charge",
        "charges",
        "increased",
        "decreased",
        "raised",
        "dropped",
        "rose",
        "fell",
        "hiked",
        "cut",
        "cuts",
        "plan",
        "plans",
        "tier",
        "tiers",
        "bill",
        "bills",
        "billing",
        "billed",
    }
)
_MERCHANT_HOURS_SCHEDULE_FINANCIAL_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:{})\b".format(
        "|".join(
            re.escape(tok)
            for tok in sorted(
                _MERCHANT_HOURS_SCHEDULE_FINANCIAL_BLOCKERS, key=len, reverse=True
            )
        )
    )
)
# Structural allowlist for every alphabetic token before the from/to
# numbers across the full span: schedule heads plus day/schedule fillers.
# Unknown words (``discount`` / ``premium`` / ``tariff`` / ``deal`` / …)
# anywhere before the numbers — including left of a ``:`` label separator —
# fail closed. ``:`` is punctuation only (``hours: from 9 to 5``).
_MERCHANT_HOURS_SCHEDULE_PREFIX_ALLOWLIST: frozenset[str] = (
    _MERCHANT_HOURS_SCHEDULE_HEADS | _MERCHANT_HOURS_SCHEDULE_DAY_FILLERS
)
# After the single clock from/to pair, only am/pm and day/schedule fillers
# may trail — never a second range, amount, or arbitrary promo word.
_MERCHANT_HOURS_SCHEDULE_TRAILING_ALLOWLIST: frozenset[str] = (
    _MERCHANT_HOURS_SCHEDULE_DAY_FILLERS | frozenset({"am", "pm"})
)
_MERCHANT_HOURS_SCHEDULE_RANGE_ENDS_RE = re.compile(
    r"(?i)^(?:from\s*)?(\d+(?:[.,]\d+)*)"
    + _MERCHANT_HOURS_SCHEDULE_MERIDIAN
    + r"\s*to\s*(\d+(?:[.,]\d+)*)"
    + _MERCHANT_HOURS_SCHEDULE_MERIDIAN
    + r"$"
)
# Unicode letters so accented schedule words stay intact if they appear.
_MERCHANT_HOURS_SCHEDULE_ALPHA_TOKEN_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
_MERCHANT_HOURS_SCHEDULE_TRAILING_AMPM_RE = re.compile(
    r"(?i)\ba\.?m\.?\b|\bp\.?m\.?\b"
)


def _merchant_hours_are_clock_endpoints(left: str, right: str) -> bool:
    """True when both endpoints are integer clock hours in ``0..24``."""
    if not (left.isdigit() and right.isdigit()):
        return False
    left_n = int(left)
    right_n = int(right)
    return 0 <= left_n <= 24 and 0 <= right_n <= 24


def _merchant_hours_schedule_trailing_ok(tail: str) -> bool:
    """True when schedule-range *tail* has no digits and only allowlisted tokens.

    Whole-span gate: a leading ``hours from 9 to 5`` must not exempt a
    trailing smuggled range / amount (``… from 12 to 18`` / ``… $99`` /
    ``… discount 50``). Only ``am`` / ``pm`` and day/schedule fillers may
    follow the single clock pair; punctuation/whitespace alone is fine.
    """
    if any(ch.isdigit() for ch in tail):
        return False

    def _ampm_token(match: "re.Match[str]") -> str:
        token = match.group(0).casefold().replace(".", "")
        return " am " if token.startswith("a") else " pm "

    normalized = _MERCHANT_HOURS_SCHEDULE_TRAILING_AMPM_RE.sub(_ampm_token, tail)
    words = _MERCHANT_HOURS_SCHEDULE_ALPHA_TOKEN_RE.findall(normalized)
    return all(
        word.casefold() in _MERCHANT_HOURS_SCHEDULE_TRAILING_ALLOWLIST
        for word in words
    )


def _merchant_span_is_hours_schedule_from_to(span: str) -> bool:
    """True when a from/to numeric range is clearly hours/schedule context.

    Schedule heads that introduce the range qualify only when:

    * the alias has no price-change / financial / billing blockers; and
    * every alphabetic token in the full NFKC span before the from/to
      numbers belongs to ``{schedule heads ∪ day/schedule fillers}`` —
      ``:`` is punctuation only (``hours: from 9 to 5`` /
      ``mon-fri: hours from 9 to 5``), never a carve-out for arbitrary
      left-of-``:`` labels (``discount: hours from …`` fails closed); and
    * at least one schedule head appears before the numbers; and
    * both endpoints are integer clock hours (``0 <= n <= 24``, no
      decimals); and
    * glued ``from…to…`` ranges (missing whitespace around ``from`` / ``to``)
      have the matched head immediately before the range (no filler words);
      and
    * fully spaced ``from <num> to <num>`` ranges may use any combination of
      allowlisted schedule heads and day fillers between the first matched
      head and the numbers (``opening hours from 9 to 5`` /
      ``open hours from 9 to 5`` / ``schedule hours from 9 to 5``) — never
      arbitrary ``[A-Za-z]+`` words; and
    * after that single clock pair the remainder of the NFKC span contains
      no digits and only allowlisted trailing ``am`` / ``pm`` / day fillers
      (``hours from 9 to 5pm`` / ``open from 9 to 5 monday``) — never a
      second range or financial/amount/extra-number suffix
      (``hours from 9 to 5 from 12 to 18`` / ``hours from 9 to 5 $99``).

    A clock token elsewhere in the span (``… at 5pm``) does **not** by
    itself exempt a fare/price from/to change. A lone ``hour`` /
    ``hourly`` / ``per hour`` unit on a price-change claim does not.
    """
    if _MERCHANT_HOURS_SCHEDULE_FINANCIAL_RE.search(span) is not None:
        return False
    # ``:`` is punctuation between tokens (``hours: from 9 to 5`` /
    # ``mon-fri: hours from 9 to 5``), never a carve-out that drops a
    # free-text left label from the allowlist. Normalize to spaces so the
    # head/filler regex and alpha-token scan see the same token stream.
    clause = span.strip().replace(":", " ")
    match = _MERCHANT_HOURS_SCHEDULE_FROM_TO_RE.search(clause)
    if match is None:
        return False
    # Every alphabetic token before the range numbers must be allowlisted
    # (schedule heads + day/schedule fillers only).
    before_range = clause[: match.start("range")]
    before_words = _MERCHANT_HOURS_SCHEDULE_ALPHA_TOKEN_RE.findall(before_range)
    if not before_words or any(
        word.casefold() not in _MERCHANT_HOURS_SCHEDULE_PREFIX_ALLOWLIST
        for word in before_words
    ):
        return False
    if not any(
        word.casefold() in _MERCHANT_HOURS_SCHEDULE_HEADS for word in before_words
    ):
        return False
    filler_words = [part for part in match.group("fillers").split() if part]
    range_text = match.group("range")
    ends = _MERCHANT_HOURS_SCHEDULE_RANGE_ENDS_RE.fullmatch(range_text)
    if ends is None or not _merchant_hours_are_clock_endpoints(
        ends.group(1), ends.group(2)
    ):
        return False
    # Spaced and glued ranges share the filler allowlist: multi-head
    # schedules (``opening hours from 9 to 5`` / ``opening hours from9to5``)
    # keep every filler in the prefix allowlist. Unknown glued fillers
    # (``hours rate from12to18``) still fail closed — financial blockers
    # and the allowlist are the gate, not a blank "no fillers when glued"
    # rule that also rejected benign ``opening hours from9to5``.
    if any(
        word.casefold() not in _MERCHANT_HOURS_SCHEDULE_PREFIX_ALLOWLIST
        for word in filler_words
    ):
        return False
    # Whole-span: one clock pair only — trailing digits / second ranges /
    # promo-amount suffixes fail closed.
    return _merchant_hours_schedule_trailing_ok(clause[match.end() :])


def _merchant_amount_in_date_span(
    start: int, end: int, date_spans: Sequence[tuple[int, int]]
) -> bool:
    """True when ``[start, end)`` lies entirely inside a calendar-date span.

    ``date_spans`` must be sorted by start ascending (as ``_prose_date_spans``
    returns). Bisect keeps repeated from-amount / companion probes O(log n)
    so ``from 1/1/26 `` × n stays near-linear rather than n(n+1)/2.
    """
    if not date_spans or start >= end:
        return False
    # First span whose end is past ``start`` (could still contain the amount).
    lo = 0
    hi = len(date_spans)
    while lo < hi:
        mid = (lo + hi) // 2
        if date_spans[mid][1] <= start:
            lo = mid + 1
        else:
            hi = mid
    if lo >= len(date_spans):
        return False
    ds, de = date_spans[lo]
    return ds <= start and end <= de


def _merchant_span_has_price_change_surface(span: str) -> bool:
    """True when *span* embeds a merchant price/amount from/to change claim.

    Structural rule: a from-amount (``[A-Za-z]*from`` + any non-alnum
    separator + digit body / glued ``from<num>`` / digit-glued
    ``…Nfrom<num>`` / wrapped ``from -12`` / ``from (12)`` / ``from $12``
    / ``from {12}`` / ``from /12`` / ``from@12``) plus any other distinct
    numeric amount anywhere before or after it — with any non-digit
    text/punctuation between them, unbounded length — is an unsupported
    range/price-change claim. Companion amounts are bare digit bodies;
    leading wrappers (``to -18`` / ``to (18)`` / ``to $18`` / ``to /18`` /
    reverse ``to -18 from -12``) are non-digit and need no prefix class.
    Covers forward and reverse order without a connector allowlist,
    wrapper-punctuation allowlist, or bridge-length cap
    (``slid from 18 to 12`` / ``increased to 18 from 12`` /
    ``increased through 18 from 12`` / ``by 18 from 12`` /
    ``from 12 through 18`` / ``from 12/18`` / ``from 12→18`` /
    ``from 12-18`` / ``from 12`` + long filler + ``18`` / glued
    ``wentfrom 12 to 18`` / ``from12-18`` / ``to18from12`` /
    ``from -12 to 18`` / ``price from -12 to -8`` /
    ``from {12} to 18`` / ``fare from /12 to /18``). Calendar-date digit
    runs are excluded so benign date ranges do not qualify.
    Hours/schedule context introduced by schedule heads
    (``open from 9 to 5`` / ``hours from 9 to 5``) stays blankable — but
    only when the schedule helper validates the **entire** span (a
    leading ``hours from 9 to 5`` does not short-circuit a trailing
    ``from 12 to 18`` / ``from 12 through 18`` / ``from 12/18`` /
    ``from 12-18`` / ``$99``). A bare clock pair without a from-amount
    (``9am to 5pm``) is not this surface. A clock elsewhere
    (``Fare increased to 18 from 12 at 5pm``) does not exempt the price
    change. ``Hourly rate … per hour`` does not. Lone single-number
    brands (``From12 Coffee`` / ``Upto18 Fitness``) stay blankable.
    """
    if _merchant_span_is_hours_schedule_from_to(span):
        return False
    date_spans = _prose_date_spans(span)
    from_amounts = [
        (match.start(1), match.end(1))
        for match in _MERCHANT_FROM_AMOUNT_RE.finditer(span)
        if not _merchant_amount_in_date_span(
            match.start(1), match.end(1), date_spans
        )
    ]
    if not from_amounts:
        return False
    # Two from-amounts are already companions for each other (O(1) after scan).
    if len(from_amounts) >= 2:
        return True
    from_start, from_end = from_amounts[0]
    # Linear pass: any non-date digit body outside the sole from-amount
    # digit span. Wrappers are non-digit so ``-18`` / ``(18)`` / ``$18`` /
    # ``{18}`` / ``/18`` still compare as bare digit spans.
    for match in _MERCHANT_COMPANION_AMOUNT_RE.finditer(span):
        start, end = match.start(1), match.end(1)
        if _merchant_amount_in_date_span(start, end, date_spans):
            continue
        if end <= from_start or start >= from_end:
            return True
    return False


def _span_has_percent_marker(span: str, tokens: Sequence[str]) -> bool:
    """True when *span* embeds ``%`` / ``％`` or a word-form percent token.

    Covers ``100%``, ``100％``, ``100 percent``, ``100 pct``, and the
    two-word British spelling ``per cent``. Linear token scan only.
    """
    if "%" in span or "％" in span:
        return True
    if any(token in _MERCHANT_PERCENT_WORD_TOKENS for token in tokens):
        return True
    for index in range(len(tokens) - 1):
        if tokens[index] == "per" and tokens[index + 1] == "cent":
            return True
    return False


def _merchant_span_has_promotional_percent_surface(span: str) -> bool:
    """True when *span* embeds a promotional percent / cashback claim.

    Handles both ``%`` / ``％`` and word-form markers (``percent`` /
    ``per cent`` / ``pct``) with promo tails or get/will claim verbs.
    """
    tokens = [word for word, _s, _e in _prose_letter_tokens(span)]
    if not _span_has_percent_marker(span, tokens):
        return False
    if any(token in _MERCHANT_PROMO_PERCENT_TAILS for token in tokens):
        return True
    # Bare ``N%`` / ``N percent`` with get/will claim verbs still refuses.
    return any(
        token in {"get", "gets", "getting", "got", "will", "receive", "receives"}
        for token in tokens
    )


def _merchant_span_has_claim_amount_surface(span: str) -> bool:
    """True when merchant digits must stay visible to residual/equation gates."""
    if _merchant_span_has_equation_surface(span):
        return True
    if _merchant_span_has_payment_amount_surface(span):
        return True
    if _merchant_span_has_promotional_percent_surface(span):
        return True
    if _merchant_span_has_price_change_surface(span):
        return True
    # Total-claim soft predicates (``November total reached 99``).
    for match in _BARE_DIGIT_NUM_RE.finditer(span):
        if _residual_digit_in_total_claim_predicate(span, match.start()):
            return True
    return False


def _merchant_span_digit_blankable(text: str, start: int, end: int) -> bool:
    """P2-5: blank merchants only when letterful and not after an id keyword.

    Digit-only aliases (``365``) and tokens after ``Invoice`` / ``Order`` /
    ``#`` must not exempt residual digits from the invoice rule. Spans that
    embed equation / payment / total-claim / promo surfaces
    (``12 + 18 equals 999``, ``You paid 999``, ``November total reached 99``,
    ``100% cashback``) also stay unblankable so operands remain visible to
    equation and residual-digit validation.
    """
    span = text[start:end]
    if not any(ch.isalpha() for ch in span):
        return False
    if _backstop_id_keyword_before(text, start):
        return False
    if _merchant_span_has_claim_amount_surface(span):
        return False
    return True


def _backstop_collect_blanked_spans(
    text: str,
    *,
    covered: Sequence[tuple[int, int]],
    allowed_ids: AbstractSet[str],
    merchant_spans: Sequence[tuple[int, int]] = (),
    evidence_dates: AbstractSet[str] = frozenset(),
) -> list[tuple[int, int]]:
    """Spans blanked by the digit allowlist (money / ids / dates / merchants)."""
    spans: list[tuple[int, int]] = list(covered)
    for start, end in merchant_spans:
        if _merchant_span_digit_blankable(text, start, end):
            spans.append((start, end))
    for aid in allowed_ids:
        if not aid:
            continue
        start = 0
        while True:
            idx = text.find(aid, start)
            if idx < 0:
                break
            end = idx + len(aid)
            left_ok = idx == 0 or not _backstop_id_token_char(text[idx - 1])
            right_ok = end >= len(text) or not _backstop_id_token_char(text[end])
            if left_ok and right_ok:
                spans.append((idx, end))
            start = idx + 1
    for match in _PROSE_DATE_RE.finditer(text):
        if not _prose_regex_date_is_calendar_valid(match.group(0)):
            continue
        if not _backstop_date_has_clean_follow(text, match.end()):
            continue
        # Asserted transaction dates are not inert identifiers: only blank
        # them when they match a cited evidence date (P2-7). Otherwise leave
        # the digits for residual refusal.
        if _prose_date_has_assertion_cue(text, match.start()):
            if match.group(0) not in evidence_dates:
                continue
        spans.append((match.start(), match.end()))
    spans.sort()
    return spans


def _letter_word_between(text: str, start: int, end: int) -> bool:
    """True when ``text[start:end]`` contains at least one letter-bearing word."""
    if start >= end:
        return False
    return _LETTER_WORD_RE.search(text, start, end) is not None


def _next_letter_word(text: str, start: int) -> Optional[str]:
    """Return the next letter word after only light separators from ``start``.

    Digits before any letter mean the integer is not immediately followed by a
    word (``12=12``). Separator scans are capped so dense digit fields stay
    near-linear.
    """
    n = len(text)
    i = start
    while i < n:
        ch = text[i]
        if ch.isalpha():
            break
        if ch.isdigit():
            return None
        if i - start >= _PROSE_NEXT_WORD_SEP_CAP:
            return None
        i += 1
    else:
        return None
    j = i + 1
    while j < n and text[j].isalpha():
        j += 1
    return text[i:j].casefold()


# Bracket pairs skipped as delimited count modifiers
# (``99 (monthly) charges`` / ``99[monthly] charges`` / ``99{monthly} charges``).
_COUNT_PHRASE_BRACKET_PAIRS: tuple[tuple[str, str], ...] = (
    ("(", ")"),
    ("[", "]"),
    ("{", "}"),
)
# Light separators between count modifiers (``99 (monthly) / recurring`` /
# ``99 - monthly - charges``). Dashes are delimiters here; compound hyphens
# inside a modifier word (``semi-annual``) stay in the word scan below.
_COUNT_PHRASE_LIGHT_SEPS: frozenset[str] = frozenset("/|-–—")
# Multiplier binders between a count digit and its count noun
# (``99x charges`` / ``99* charges`` / ``99×charges`` / ``99 times charges``).
# Symbol forms and the letter ``x`` / word ``times``; product versions like
# ``Office 365`` never reach this peel because they lack a following count
# noun. Benign merchants (``Audi A4`` / ``Eurostar 24``) stay unbound.
_COUNT_MULTIPLIER_SYMBOLS: frozenset[str] = frozenset({"*", "×", "x", "X"})
_COUNT_MULTIPLIER_WORDS: frozenset[str] = frozenset(
    {"x", "times", "time", "multiplied"}
)
# Ungrounded multiplicity modifiers between a count digit and its noun
# (``3 duplicate charges``). Distinct from ordinary adjectives
# (``monthly`` / ``successful``) and from grounded template counts
# (``across 3 charges``).
_COUNT_UNGROUNDED_MULTIPLICITY_MODIFIERS: frozenset[str] = frozenset(
    {
        "duplicate",
        "duplicates",
        "duplicated",
    }
)


def _count_phrase_has_ungrounded_multiplicity(text: str, digit_end: int) -> bool:
    """True when a bound count at *digit_end* uses duplicate / ``Nx`` phrasing.

    Catches ``3 duplicate charges`` / ``3x charges`` / ``3× charges`` /
    ``3 times charges`` / ``3xcharges`` regardless of whether N matches the
    cited evidence count. Ordinary modified counts (``3 monthly charges`` /
    ``3 successful charges``) and bare template counts (``3 charges``) stay
    intact so valid renderer outputs continue to bind.
    """
    peeled = _skip_count_multiplier_binder(text, digit_end)
    if peeled != digit_end:
        return True
    pos = digit_end
    for _ in range(1 + _COUNT_NOUN_MODIFIER_MAX):
        nxt = _next_count_phrase_word(text, pos)
        if nxt is None:
            return False
        word, word_end = nxt
        if word in _PROSE_COUNT_NOUNS:
            return False
        if word in _COUNT_UNGROUNDED_MULTIPLICITY_MODIFIERS:
            return True
        pos = word_end
    return False


def _skip_count_multiplier_binder(text: str, start: int) -> int:
    """Advance past one optional multiplier binder after a count digit.

    Peels ``*`` / ``×`` / ``x`` / ``times`` (with optional surrounding
    whitespace) so ``99x charges``, ``99*charges``, ``99× charges``, and
    ``99 times charges`` are visible to the count binder (then refused as
    ungrounded multiplicity). Returns *start* unchanged when no binder is
    present. Does not consume a trailing count noun glued after ``x``
    (``99xcharges``) — callers peel that letter and re-scan the noun.
    """
    n = len(text)
    i = start
    scanned = 0
    while i < n and text[i].isspace() and scanned < _PROSE_NEXT_WORD_SEP_CAP:
        i += 1
        scanned += 1
    if i >= n:
        return start
    # Symbol multipliers (``*`` / ``×``) or a lone letter ``x``/``X``.
    if text[i] in _COUNT_MULTIPLIER_SYMBOLS:
        # Glued ``x`` + letters (``99xcharges``): peel only the binder letter
        # when the remainder is a count noun; otherwise leave intact.
        if text[i] in {"x", "X"} and i + 1 < n and text[i + 1].isalpha():
            j = i + 1
            while j < n and text[j].isalpha():
                j += 1
            if text[i + 1 : j].casefold() in _PROSE_COUNT_NOUNS:
                return i + 1
            return start
        return i + 1
    # Word multipliers (``times`` / ``time`` / ``multiplied`` / spaced ``x``).
    if text[i].isalpha():
        j = i
        while j < n and text[j].isalpha():
            j += 1
        word = text[i:j].casefold()
        if word in _COUNT_MULTIPLIER_WORDS:
            # ``times`` is also a count noun; only peel when a charge-count
            # noun follows (``99 times charges``), not bare ``99 times``.
            if word in {"time", "times"}:
                nxt = _next_count_phrase_word(text, j)
                if nxt is None or nxt[0] not in _PROSE_CHARGE_COUNT_NOUNS:
                    return start
            return j
    return start


def _next_count_phrase_word(text: str, start: int) -> Optional[tuple[str, int]]:
    """Next alphabetic / hyphenated word after light separators from ``start``.

    Count phrases are whitespace-separated (``100 successful charges``).
    Bracketed modifier groups (``99 (monthly) charges`` /
    ``99[monthly] charges`` / ``99{monthly} charges``) and light separators
    (``/``, ``|``, ``-`` / ``–`` / ``—``) are skipped so delimited modifiers
    do not break the forward count scan. Other punctuation / digits break
    the phrase so clause text after a merchant number (``COIFFEUR 24, but
    the merchant…``) cannot bind as a count claim. Hyphenated modifiers
    (``semi-annual``) count as one word. Separator scans are capped so dense
    digit fields stay near-linear.
    """
    n = len(text)
    i = start
    scanned = 0
    while i < n:
        if scanned >= _PROSE_NEXT_WORD_SEP_CAP:
            return None
        if text[i].isspace():
            i += 1
            scanned += 1
            continue
        # Skip balanced bracketed modifier groups between count and noun.
        skipped_bracket = False
        for open_ch, close_ch in _COUNT_PHRASE_BRACKET_PAIRS:
            if text[i] != open_ch:
                continue
            depth = 1
            j = i + 1
            while j < n and depth > 0 and (j - i) <= _PROSE_NEXT_WORD_SEP_CAP:
                if text[j] == open_ch:
                    depth += 1
                elif text[j] == close_ch:
                    depth -= 1
                j += 1
            if depth != 0:
                return None
            scanned += j - i
            i = j
            skipped_bracket = True
            break
        if skipped_bracket:
            continue
        # Skip light separators between modifiers (``/``, ``|``, dashes).
        if text[i] in _COUNT_PHRASE_LIGHT_SEPS:
            i += 1
            scanned += 1
            continue
        # Skip closing brackets after parenthesized counts (``(99) charges``).
        if text[i] in ")]}":
            i += 1
            scanned += 1
            continue
        break
    if i >= n:
        return None
    if text[i].isdigit() or not text[i].isalpha():
        return None
    j = i
    while j < n:
        if text[j].isalpha():
            j += 1
            continue
        # Single hyphen inside a compound modifier (``semi-annual``).
        if text[j] == "-" and j + 1 < n and text[j + 1].isalpha():
            j += 1
            continue
        break
    if j == i:
        return None
    return text[i:j].casefold(), j


# Light words that may precede a modified count digit (``of 100 cited rows`` /
# ``across 3 charges`` / ``You made 3 charges``) without making the digit a
# product/version continuation like ``Office 365 Business Services``.
_COUNT_PHRASE_LEFT_LIGHT_WORDS: frozenset[str] = frozenset(
    {
        "of",
        "for",
        "across",
        "in",
        "at",
        "to",
        "from",
        "by",
        "with",
        "and",
        "or",
        "over",
        "within",
        "among",
        "amongst",
        "per",
        "via",
        "on",
        "into",
        "onto",
        "made",
        "make",
        "makes",
        "making",
        "total",
        "totals",
        "observed",
        "estimated",
        "cited",
        "counted",
        "count",
        "counts",
        "exactly",
        "only",
        "just",
        "about",
        "around",
        "nearly",
        "almost",
        "over",
        "under",
        "you",
        "we",
        "they",
        "has",
        "have",
        "had",
        "was",
        "were",
        "is",
        "are",
        "been",
        # Incur / count verbs head modified count phrases
        # (``You incurred 99 monthly charges`` / ``incurred99 charges``).
        "incurred",
        "incur",
        "incurs",
        "incurring",
        "recorded",
        "record",
        "records",
        "recording",
        "posted",
        "post",
        "posts",
        "posting",
        "logged",
        "log",
        "logs",
        "logging",
        # Verb forms only — noun ``charge`` / ``charges`` / ``bill`` /
        # ``bills`` stay out so ``Microsoft charges 365 Services`` cannot
        # bind as a false count head.
        "billed",
        "billing",
        "charged",
        "charging",
        # Discovery / receipt verbs head modified count phrases
        # (``We found 99 duplicate charges`` / ``You received 99x charges``).
        "found",
        "find",
        "finds",
        "finding",
        "received",
        "receive",
        "receives",
        "receiving",
        "saw",
        "see",
        "sees",
        "seeing",
        "detected",
        "detect",
        "detects",
        "detecting",
        "identified",
        "identify",
        "identifies",
        "identifying",
        "noticed",
        "notice",
        "notices",
        "noticing",
        "spotted",
        "spot",
        "spots",
        "spotting",
        "reported",
        "report",
        "reports",
        "reporting",
        "discovered",
        "discover",
        "discovers",
        "discovering",
        "listed",
        "list",
        "lists",
        "listing",
        "showed",
        "shown",
        "show",
        "shows",
        "showing",
    }
)


# Product-line nouns that continue a glued brand+version token
# (``Office365 Services``). Bind only at true phrase heads (``3 services`` /
# ``Counts: 2 services``), matching spaced ``Office 365 Services``. Case of
# the glued stem must never carve out ordinary count nouns (``charges``).
_PROSE_PRODUCT_VERSION_NOUNS: frozenset[str] = frozenset({"service", "services"})


def _count_glued_left_light_word(text: str, digit_start: int) -> Optional[str]:
    """Return an alphabetic prefix glued immediately before *digit_start*.

    Structural count-cue rule: any ``[A-Za-z]+\\d+`` run that sits before a
    count noun (see ``_bound_count_noun_after``) binds as a glued count claim
    — ``incurred99`` / ``Incurred99`` / ``TOTALED99`` / ``YouIncurred99`` —
    without relying on a closed verb allowlist or capitalization. Case must
    never turn a refused count claim into an accepted one. Spaced product
    versions (``Office 365 Services``) stay unbound via phrase-head checks;
    glued product-line nouns (``Office365 Services``) stay unbound via
    ``_PROSE_PRODUCT_VERSION_NOUNS``. Digit-leading merchants (``3M`` /
    ``7-Eleven``) never hit this glue path.
    """
    if digit_start <= 0 or not text[digit_start - 1].isalpha():
        return None
    j = digit_start
    while j > 0 and text[j - 1].isalpha():
        j -= 1
    if j > 0 and text[j - 1].isalnum():
        return None
    return text[j:digit_start].casefold()


def _count_digit_left_alpha_word(text: str, start: int) -> Optional[str]:
    """Return the alphabetic token immediately left of a digit at *start*."""
    i = start
    while i > 0 and text[i - 1].isspace():
        i -= 1
    if i == 0 or not text[i - 1].isalpha():
        return None
    j = i
    while j > 0 and text[j - 1].isalpha():
        j -= 1
    if j > 0 and text[j - 1].isalnum():
        return None
    return text[j:i].casefold()


def _count_noun_binds_after_digit(
    text: str, run_start: int, word: str, *, immediate: bool = False
) -> bool:
    """True when *word* after a digit run at *run_start* is a bound count.

    Ordinary count nouns that sit immediately after the digits
    (``We found 99 charges`` / ``99charges``) always bind — the preceding
    word is not consulted. With intervening modifiers, ordinary nouns bind
    at phrase heads, after any alphabetic glue, or after any preceding
    letterful phrase word (``We found 99 duplicate charges`` /
    ``You received 99x charges``). Product-line nouns
    (``service`` / ``services``) bind only as *immediate* phrase heads
    (``3 services``) so merchant names (``24 Hour Fitness Services``) and
    brand versions (``Office365 Services`` / ``Office 365 Services``) stay
    unbound. Gift-card / product nouns after a brand-hyphen digit
    (``7-Eleven Gift Card``) stay unbound via the hyphenated-brand peel in
    ``_bound_count_noun_after``.
    """
    phrase_head = _count_digit_left_is_phrase_head(text, run_start)
    glued = _count_glued_left_light_word(text, run_start)
    if word in _PROSE_PRODUCT_VERSION_NOUNS:
        return bool(immediate and phrase_head)
    if immediate:
        return True
    if phrase_head or glued is not None:
        return True
    # Modified / multiplier-bound charge counts after any preceding phrase
    # word (``found`` / ``received`` / merchant stem) still bind.
    if (
        word in _PROSE_CHARGE_COUNT_NOUNS
        and _count_digit_left_alpha_word(text, run_start) is not None
    ):
        return True
    return False


def _count_digit_left_is_phrase_head(text: str, start: int) -> bool:
    """True when a digit at *start* can head a modified count phrase.

    Accepts start-of-text, label punctuation (``Acme: 99 charges``), opening
    punctuation, and a single preceding light word (``of 100 cited rows``).
    Used only when modifiers intervene between the digit and the count noun
    so product names like ``Office 365 Business Services`` stay unbound.
    """
    i = start
    while i > 0 and text[i - 1].isspace():
        i -= 1
    if i == 0:
        return True
    if text[i - 1] in ":=-–—/~|,;([{":
        return True
    if text[i - 1].isalpha():
        j = i
        while j > 0 and text[j - 1].isalpha():
            j -= 1
        word = text[j:i].casefold()
        if word in _COUNT_PHRASE_LEFT_LIGHT_WORDS:
            if j == 0 or not text[j - 1].isalnum():
                return True
    return False


def _bound_count_noun_after(text: str, end: int) -> Optional[str]:
    """Return the count noun after ``end``, allowing arbitrary ordinary modifiers.

    Recognizes ``13 charges``, ``100 successful charges``, ``13 cited statement
    rows``, ``100 observed monthly recurring charges``, hyphenated modifiers
    (``100 semi-annual charges``), and delimited / bracketed modifiers
    (``99 (monthly) charges`` / ``99[monthly] charges`` /
    ``99 - monthly - charges`` / ``99 (monthly) / recurring charges`` /
    ``99{monthly} charges`` / ``(99) charges``). Also binds glued
    ``99charges`` when the letter tail is exactly a count noun, multiplier
    binders (``99x charges`` / ``99* charges`` / ``99xcharges`` /
    ``99× charges`` / ``99 times charges``), and any alphabetic glue before
    digits in any case (``incurred99`` / ``Incurred99`` / ``TOTALED99`` /
    ``YouIncurred99 monthly charges``). Product-line nouns after glued brand
    versions (``Office365 Services``) stay unbound like spaced
    ``Office 365 Services``. Any ordinary alphabetic / hyphenated word may
    intervene (not an adjective allowlist). Walks until a count noun or
    phrase break; ``_COUNT_NOUN_MODIFIER_MAX`` is only a scan-cost cap. Only
    whitespace / bracket groups / light separators / one multiplier binder
    may separate phrase words, so digit-bearing merchants (``3M``,
    ``7-Eleven``, ``Coiffeur 24``) and clause text after a trailing merchant
    number stay unbound. Product-name counts that continue a prior letter
    word (``Microsoft 365 Services`` / ``Office 365 Business Services``)
    stay unbound unless the digit is a phrase head
    (``You incurred 99 monthly charges`` / ``Acme: 3 charges``).
    """
    # Brand-hyphenated digit tokens (``7-Eleven`` / ``7-Eleven Gift Card``)
    # are merchant identifiers, not count heads. Require a real separator
    # (space / punctuation with space) before walking modifiers — a bare
    # ``digit-Letter`` join stays unbound.
    if (
        end < len(text)
        and text[end] in "-–—"
        and end + 1 < len(text)
        and text[end + 1].isalpha()
    ):
        return None
    # Spaced brand digit + proper-noun continuation (``7 Eleven Gift Card``)
    # matches the hyphenated brand shape: the first following letter word is
    # a capitalized non-count token, so the digit is a merchant identifier
    # rather than a count head.
    if end < len(text) and text[end].isspace():
        probe = end
        while probe < len(text) and text[probe].isspace():
            probe += 1
        if probe < len(text) and text[probe].isalpha():
            word_end = probe
            while word_end < len(text) and text[word_end].isalpha():
                word_end += 1
            brand_word = text[probe:word_end]
            folded = brand_word.casefold()
            if (
                folded not in _PROSE_COUNT_NOUNS
                and brand_word[0].isupper()
                and len(brand_word) >= 2
            ):
                return None
    # Optional multiplier binder immediately after the digit (``99x…`` /
    # ``99*…`` / ``99×…`` / ``99 times …``). Peeled before glued / spaced
    # noun scans so multiplier forms refuse like plain ``99 charges``.
    peeled = _skip_count_multiplier_binder(text, end)
    scan_end = peeled if peeled != end else end
    # Glued count noun immediately after the digit (``99charges``) or after
    # a peeled multiplier letter (``99xcharges``).
    if scan_end < len(text) and text[scan_end].isalpha():
        run_start = end
        if end > 0 and text[end - 1].isdigit():
            run_start = end - 1
            while run_start > 0 and text[run_start - 1].isdigit():
                run_start -= 1
            # Mid-token digit runs (letter after a prior digit glue) stay
            # unbound; any clean alphabetic glue is a count cue below.
            if (
                run_start > 0
                and text[run_start - 1].isalpha()
                and _count_glued_left_light_word(text, run_start) is None
            ):
                return None
        word_end = scan_end
        while word_end < len(text) and text[word_end].isalpha():
            word_end += 1
        word = text[scan_end:word_end].casefold()
        if word in _PROSE_COUNT_NOUNS:
            if _count_noun_binds_after_digit(
                text, run_start, word, immediate=True
            ):
                return word
        # Multiplier peel moved the scan point; fall through to the spaced
        # modifier walk from the peeled index. Without a peel, a non-count
        # letter tail (``99xbox``) stays unbound.
        if peeled == end:
            return None
    run_start = end
    if end > 0 and text[end - 1].isdigit():
        # Walk back through the digit run; letter immediately before means
        # the run is glued inside an alphanumeric token. Structural count
        # cues (any alphabetic glue, any case) still bind (``incurred99`` /
        # ``Incurred99`` / ``TOTALED99``); product-line nouns after glued
        # brands (``Office365 Services``) stay unbound below.
        run_start = end - 1
        while run_start > 0 and text[run_start - 1].isdigit():
            run_start -= 1
        if (
            run_start > 0
            and text[run_start - 1].isalpha()
            and _count_glued_left_light_word(text, run_start) is None
        ):
            return None
    else:
        run_start = end
        while run_start > 0 and text[run_start - 1].isdigit():
            run_start -= 1
    pos = scan_end
    modifiers = 0
    # A peeled multiplier counts as an intervening binder, not an immediate
    # bare count — still bind at phrase heads (``Acme: 99x charges``).
    if peeled != end:
        modifiers = 1
    for _ in range(1 + _COUNT_NOUN_MODIFIER_MAX):
        nxt = _next_count_phrase_word(text, pos)
        if nxt is None:
            return None
        word, word_end = nxt
        if word in _PROSE_COUNT_NOUNS:
            # Immediate bare counts (``We found 99 charges``) always bind.
            # Modified counts still need a phrase head or glued cue so
            # product names (``Microsoft 365 Services`` /
            # ``24 Hour Fitness Services``) stay unbound while
            # ``You incurred 99 monthly charges`` / ``Incurred99 charges``
            # bind. Multiplier-bound forms (``99x charges``) bind when the
            # digit is a phrase head.
            if not _count_noun_binds_after_digit(
                text, run_start, word, immediate=(modifiers == 0)
            ):
                return None
            return word
        modifiers += 1
        pos = word_end
    return None


def _bound_count_noun_before(text: str, start: int) -> Optional[str]:
    """Return a count noun immediately before ``start`` (noun-first counts).

    Recognizes ``Charges: 99`` / ``Charges - 99`` / ``Charges (99)`` where a
    count noun (with optional light separators / parentheses) precedes the
    digit. Digits that continue a merchant token (``top merchant 7-Eleven``)
    stay unbound. Template ``top merchant {alias}`` does not bind the
    keyword ``merchant`` to a digit-leading alias. Does not cross letters
    other than the noun itself so ``Office 365`` stays unbound.
    """
    # Standalone count digits only — not ``7-Eleven`` / ``B2B``.
    end = start
    while end < len(text) and text[end].isdigit():
        end += 1
    if end < len(text) and (text[end].isalpha() or text[end] in "-_/"):
        return None
    i = start
    scanned = 0
    while i > 0 and scanned < _PROSE_NEXT_WORD_SEP_CAP:
        ch = text[i - 1]
        if ch.isspace() or ch in ":=-–—/~|()[]{}":
            i -= 1
            scanned += 1
            continue
        break
    if i <= 0:
        return None
    if not text[i - 1].isalpha():
        return None
    j = i
    while j > 0 and text[j - 1].isalpha():
        j -= 1
    word = text[j:i].casefold()
    if word in _PROSE_COUNT_NOUNS:
        # Noun must be a standalone token (not ``…Services`` glued).
        if j > 0 and text[j - 1].isalnum():
            return None
        # Singular ``Row N`` is the note-step row identifier template, not a
        # noun-first count (``Rows: 13`` / forward ``13 rows`` still bind).
        if word == "row":
            return None
        # Product-line nouns before a store number (``Amazon Web Services 24`` /
        # ``Office 365 Services`` trailing form) stay unbound unless an
        # explicit label separator (``Services: 3``) introduces the digit.
        # Gift-card product nouns (``7-Eleven Gift Card 24``) share that rule.
        if word in _PROSE_PRODUCT_VERSION_NOUNS or word in {"card", "cards"}:
            sep_slice = text[i:start]
            if ":" not in sep_slice and "=" not in sep_slice:
                return None
        # Template phrase ``top merchant {alias}`` is not a noun-first count.
        if word in _PROSE_MERCHANT_COUNT_NOUNS:
            k = j
            while k > 0 and text[k - 1].isspace():
                k -= 1
            if k >= 3 and text[k - 3 : k].casefold() == "top":
                top_start = k - 3
                if top_start == 0 or not text[top_start - 1].isalnum():
                    return None
        return word
    return None


def _followed_by_count_noun(text: str, end: int) -> bool:
    """True when a count noun follows ``end``, with optional ordinary modifiers."""
    return _bound_count_noun_after(text, end) is not None


def _run_inside_spans(
    start: int, end: int, spans: Sequence[tuple[int, int]]
) -> bool:
    return any(span_start <= start and end <= span_end for span_start, span_end in spans)


def _backstop_small_integer_allowed(
    original: str,
    start: int,
    end: int,
    *,
    blanked_spans: Sequence[tuple[int, int]],
    money_spans: Sequence[tuple[int, int]] = (),
    equation_spans: Sequence[tuple[int, int]] = (),
) -> bool:
    """Allow a 1–3 digit run with no leading zero (see module docstring).

    Neighbour checks use the **pre-blank** ``original`` text so a run next to
    a blanked money / date / id span (across whitespace) still refuses.

    A1: when the field contains any money figure or equation span, a bare
    1–3 digit integer outside those equation spans is admitted only when
    followed by an allowlisted count noun (optional 1–2 ordinary alphabetic
    / hyphenated modifiers allowed). Digits inside a validated equation span
    are already checked by the equation pass. Fields with neither money nor
    equations keep the prior letter-word separation behaviour for 1–2 digit
    runs only.
    """
    run = original[start:end]
    if not (1 <= len(run) <= 3):
        return False
    if run[0] == "0":
        return False
    # Not directly attached to letters (no intervening whitespace).
    if start > 0 and original[start - 1].isalpha():
        return False
    if end < len(original) and original[end].isalpha():
        return False
    # Short uncited identifiers: ``#42``, ``INV_42``, ``Order: 42``.
    if start > 0 and original[start - 1] in "#_":
        return False
    if _backstop_id_keyword_before(original, start):
        return False
    left = start - 1
    while left >= 0 and original[left].isspace():
        left -= 1
    if left >= 0:
        if _backstop_pos_in_spans(left, blanked_spans):
            return False
        ch = original[left]
        if ch.isdigit() or ch in _BACKSTOP_FORBIDDEN_ADJ:
            return False
        if ch in "#_":
            return False
        if _backstop_neighbor_is_currency(original, left, facing="left"):
            return False
    right = end
    while right < len(original) and original[right].isspace():
        right += 1
    if right < len(original):
        if _backstop_pos_in_spans(right, blanked_spans):
            return False
        ch = original[right]
        if ch.isdigit() or ch in _BACKSTOP_FORBIDDEN_ADJ:
            return False
        if _backstop_neighbor_is_currency(original, right, facing="right"):
            return False
    # Note-step template ``Row N`` (N may be 3 digits up to ``_MAX_EVIDENCE``).
    # ``Row 100`` must ACCEPT; a leading ``row`` token is not a count noun.
    row_prefix_start = start - 4
    if (
        row_prefix_start >= 0
        and original[row_prefix_start:start].casefold() == "row "
        and (row_prefix_start == 0 or not original[row_prefix_start - 1].isalnum())
        and (end == len(original) or not original[end].isalnum())
    ):
        return True
    has_money_or_equation = bool(money_spans) or bool(equation_spans)
    if has_money_or_equation:
        # Validated equation operands are not residual soft-equality leaks.
        if _run_inside_spans(start, end, equation_spans):
            return True
        # A1: count noun required; a letter word alone is not enough.
        return _followed_by_count_noun(original, end)
    # No money/equation: 3-digit runs still need a count noun (``100 rows``);
    # 1–2 digit runs keep letter-word separation (legacy I3) unless they sit
    # in a total-claim predicate (``November total is 99 today`` — P2-5).
    if len(run) == 3:
        return _followed_by_count_noun(original, end)
    if _residual_digit_in_total_claim_predicate(original, start):
        return _followed_by_count_noun(original, end)
    for span_start, span_end in (*money_spans, *equation_spans):
        if end <= span_start:
            if not _letter_word_between(original, end, span_start):
                return False
        elif start >= span_end:
            if not _letter_word_between(original, span_end, start):
                return False
    return True


# Non-``-ly`` soft adverbs that may sit between a total-claim equality word
# and the residual short total (``November total is now 99 today``).
# Productive ``-ly`` forms (``actually`` / ``currently`` / ``previously``)
# are recognized structurally by ``_is_soft_intervening_adverb``.
_RESIDUAL_TOTAL_CLAIM_SOFT_ADVERBS = frozenset(
    {
        "now",
        "today",
        "currently",
        "still",
        "already",
        "presently",
        "here",
        "just",
        "only",
        "exactly",
        "precisely",
        "roughly",
        "about",
        "around",
        "nearly",
        "almost",
        "actually",
        "really",
        "truly",
        "simply",
        "merely",
    }
)


def _is_soft_intervening_adverb(word: str) -> bool:
    """True for soft adverbs between an equality head and a residual total.

    Accepts the closed non-``-ly`` set plus any productive ``-ly`` adverb
    (``actually`` / ``previously`` / ``apparently``) so new variants refuse
    without extending the enumeration.
    """
    if word in _RESIDUAL_TOTAL_CLAIM_SOFT_ADVERBS:
        return True
    return len(word) >= 4 and word.endswith("ly")


# Light prepositions that close a short-total movement/state claim after a
# total head (``total soared to 99`` / ``total settled at 99`` /
# ``total grew above 99`` / ``total fell by 99`` / ``total of 99``). Not a
# verb list — any alphabetic word(s) before these preps still bind.
_RESIDUAL_TOTAL_CLAIM_PREPS: frozenset[str] = frozenset(
    {
        "to",
        "at",
        "by",
        "above",
        "below",
        "over",
        "under",
        "near",
        "around",
        "past",
        "of",
    }
)
# Future / modal auxiliaries that head ``total will be 99`` /
# ``total would be 99`` / ``total should be 99`` short-total claims.
_RESIDUAL_TOTAL_CLAIM_MODAL_AUX: frozenset[str] = frozenset(
    {
        "will",
        "would",
        "should",
        "shall",
        "may",
        "might",
        "can",
        "could",
        "must",
    }
)
# Suffixes that mark camel-glued / compounded total heads after casefolding
# (``novembertotal`` / ``monthlytotal`` / ``spendtotal`` / ``novembertotals``).
_RESIDUAL_TOTAL_HEAD_SUFFIXES: tuple[str, ...] = (
    "totals",
    "total",
    "amounts",
    "amount",
    "sums",
    "sum",
)


def _residual_token_is_strict_total_head(word: str) -> bool:
    """True for total/amount heads that bound a short-total claim leftward.

    Includes bare ``total`` / ``amount``, claim complements (``november``),
    single-total lemmas (``tally``), and camel-/suffix-glued heads
    (``novembertotal`` / ``spendtotal``). Excludes sum-family *verbs*
    (``summed`` / ``summing``) so they can still act as content predicates
    in ``November total summed to 99``.
    """
    if word in {"total", "totals", "amount", "amounts"}:
        return True
    if word in _PROSE_TOTAL_CLAIM_COMPLEMENTS or word in _PROSE_SINGLE_TOTAL_LEMMAS:
        return True
    if _prose_is_total_star(word) or _prose_is_amount_star(word):
        return True
    for suffix in _RESIDUAL_TOTAL_HEAD_SUFFIXES:
        if len(word) > len(suffix) and word.endswith(suffix):
            return True
    return False


def _residual_token_is_total_claim_predicate(word: str) -> bool:
    """True when *word* is a claim predicate after a total head, not a noun.

    Equality / state / movement / sum lemmas qualify (``is`` / ``soared`` /
    ``exceeded`` / ``has`` in ``total has been 99``). Ordinary merchant
    continuations (``Wine`` / ``Foods`` / ``Fitness`` between ``Total`` and
    a store number) do not.
    """
    if word in _PROSE_EQ_LEMMA_TOKENS:
        return True
    if word in _PROSE_SUM_FAMILY:
        return True
    # Finite auxiliaries that head ``has been`` / ``have been`` short totals.
    if word in {"has", "have", "had"}:
        return True
    # Modal / future auxiliaries that head ``will be`` / ``would be`` /
    # ``should be`` short totals.
    if word in _RESIDUAL_TOTAL_CLAIM_MODAL_AUX:
        return True
    # Copula ``be`` in ``total will be 99`` (after modal skip) / ``total be 99``.
    if word == "be":
        return True
    # Productive movement / state verbs often end in common verb suffixes
    # and are not ordinary merchant nouns. Keep this structural: any token
    # already classified as an equality letter stem also qualifies.
    if word in _PROSE_EQ_LETTER_STEMS:
        return True
    if len(word) >= 4 and word.endswith(
        ("ed", "ing", "es", "ied", "ies")
    ):
        # Guard ordinary plural nouns ending in ``ies`` / short stems that
        # are not claim-shaped when they also sit in company-suffix sets.
        if word in _MERCHANT_COMPANY_SUFFIXES:
            return False
        return True
    return False


def _residual_digit_in_total_claim_predicate(text: str, digit_start: int) -> bool:
    """True when a residual digit sits after a structural short-total claim.

    Closes false short totals that never extract as money figures:

    * direct total + number (``November total: 99`` / ``November total 99`` /
      ``Grand total: 999`` / ``November total of 99``)
    * equality / state (``November total is 99`` / ``… was actually 99`` /
      ``… has been 99`` / ``… stands at 99`` / ``… will be 99``)
    * movement with prep (``… soared to 99`` / ``… plummeted to 99`` /
      ``… settled at 99`` / ``… fell by 99`` / ``… grew above 99``)
    * transitive verb (``… exceeded 99`` / ``… hit 99`` / ``… topped 99``)
    * sum-family predicates (``… summed to 99``)
    * camel-glued heads (``NovemberTotal climbed to 99``)

    Ordinary merchant names with ``Total`` + noun + store number
    (``Total Wine 24`` / ``Total Foods 24``) stay unbound — the intervening
    word is not a claim predicate. Compound brands whose letters merely
    start with ``total`` (``TotalEnergies 24``) are not total heads.
    """
    left_tokens = [
        word for word, _start, _end in _prose_letter_tokens(text[:digit_start])
    ]
    if not left_tokens:
        return False
    # Trailing preps / participle ``been`` / copula ``be`` may sit between
    # the verb/modal and the number (``soared to 99`` / ``has been 99`` /
    # ``will be 99`` / ``stands at 99`` / ``total of 99``). Do not soft-skip
    # finite auxiliaries ``has`` / ``have`` / ``had`` or modals — they are
    # the content verb in ``total has been 99`` / ``total will be 99``.
    soft_skip = _RESIDUAL_TOTAL_CLAIM_PREPS | frozenset({"been", "being", "be"})
    saw_prep = False
    idx = len(left_tokens) - 1
    while idx >= 0 and (
        _is_soft_intervening_adverb(left_tokens[idx])
        or left_tokens[idx] in soft_skip
    ):
        if left_tokens[idx] in _RESIDUAL_TOTAL_CLAIM_PREPS:
            saw_prep = True
        idx -= 1
    if idx < 0:
        return False
    # Direct ``<total-head> <number>`` (optional soft/prep already skipped).
    # ``total of 99`` lands here after skipping ``of``.
    if _residual_token_is_strict_total_head(left_tokens[idx]):
        return True
    # Consume 1–2 alphabetic content words until a strict total head bounds
    # the walk. Content must be claim-shaped (equality / movement / state /
    # modal), not an ordinary merchant noun (``Total Wine 24``).
    content = 0
    content_words: list[str] = []
    while idx >= 0 and content < 2:
        word = left_tokens[idx]
        if _is_soft_intervening_adverb(word) or word in soft_skip:
            if word in _RESIDUAL_TOTAL_CLAIM_PREPS:
                saw_prep = True
            idx -= 1
            continue
        if _residual_token_is_strict_total_head(word):
            break
        content_words.append(word)
        content += 1
        idx -= 1
    if content == 0:
        return False
    has_total_head = (
        idx >= 0 and _residual_token_is_strict_total_head(left_tokens[idx])
    ) or any(
        _residual_token_is_strict_total_head(token)
        for token in left_tokens[: max(idx + 1, 0)]
    )
    if not has_total_head:
        return False
    # Intervening content must be claim-shaped. Ordinary merchant nouns
    # between ``Total`` and a store number (``Total Wine 24``) stay unbound.
    if any(_residual_token_is_total_claim_predicate(w) for w in content_words):
        return True
    # Movement with prep after an unseen verb stem (``total rocketed to 99``)
    # when the stem is not yet classified as a lemma — require the prep and
    # a letterful content word of length ≥ 4.
    if saw_prep and any(len(w) >= 4 for w in content_words):
        return True
    return False


def _assert_no_residual_digits(
    text: str,
    *,
    covered: Sequence[tuple[int, int]],
    allowed_ids: AbstractSet[str],
    label: str,
    equation_spans: Sequence[tuple[int, int]] = (),
    merchant_spans: Sequence[tuple[int, int]] = (),
    evidence_dates: AbstractSet[str] = frozenset(),
) -> None:
    """Parser-independent digit allowlist backstop (see module docstring)."""
    nfkc = unicodedata.normalize("NFKC", text)
    # Fast path: digitless prose cannot fail the allowlist.
    if not any("0" <= ch <= "9" for ch in nfkc):
        return
    blanked = _backstop_collect_blanked_spans(
        nfkc,
        covered=covered,
        allowed_ids=allowed_ids,
        merchant_spans=merchant_spans,
        evidence_dates=evidence_dates,
    )
    chars = list(nfkc)
    for start, end in blanked:
        _backstop_blank_span(chars, start, end)
    residual = "".join(chars)
    for match in _BACKSTOP_DIGIT_RUN_RE.finditer(residual):
        # Match indices align with ``nfkc`` (blanking replaces with spaces).
        if _backstop_small_integer_allowed(
            nfkc,
            match.start(),
            match.end(),
            blanked_spans=blanked,
            money_spans=covered,
            equation_spans=equation_spans,
        ):
            continue
        raise OnlyWhenFindingError(
            f"{label} contains a residual digit that does not match "
            "finding.amount or any cited evidence amount"
        )


def _backstop_char_is_id_sep(ch: str) -> bool:
    """Whitespace / punctuation allowed between an id keyword and digits.

    Includes opening/closing brackets (Ps/Pe) so ``Invoice (42)`` /
    ``Order [42]`` refuse (P2-4).
    """
    if ch.isspace():
        return True
    if ch in ":#.-_/№\u2116()[]{}":
        return True
    return unicodedata.category(ch) in {"Zs", "Pd", "Po", "Ps", "Pe"}


def _backstop_word_is_id_keyword(word: str) -> bool:
    """True for id keywords, their plurals, compounds, or long suffixes.

    Compounds cover CamelCase / glued forms such as ``OrderID``,
    ``InvoiceNo``, and ``InvoiceNumber``. Ordinary words that merely
    contain an id keyword as an interior substring (``recorder`` /
    ``disorder`` / ``border``) are not id surfaces — suffix matches need a
    clear compound boundary (non-letter break or known compound join), not
    ``order`` inside ``recorder``.
    """
    w = word.casefold()
    if not w:
        return False
    if w in _BACKSTOP_ID_KEYWORDS:
        return True
    if w.endswith("s") and w[:-1] in _BACKSTOP_ID_KEYWORDS:
        return True
    # keyword+keyword compounds (``orderid``, ``invoiceno``, ``invoicenumber``).
    for left in _BACKSTOP_ID_KEYWORDS:
        if len(left) < 2:
            continue
        if not w.startswith(left):
            continue
        rest = w[len(left) :]
        if not rest:
            continue
        if rest in _BACKSTOP_ID_KEYWORDS or (
            rest.endswith("s") and rest[:-1] in _BACKSTOP_ID_KEYWORDS
        ):
            return True
    for keyword in _BACKSTOP_ID_KEYWORDS:
        # Short stems (``id``, ``no``, ``nr``) are exact/plural only — suffix
        # match would false-hit ordinary words (``paid``, ``valid``).
        if len(keyword) < 3:
            continue
        for suffix in (keyword, keyword + "s"):
            if not w.endswith(suffix) or len(w) <= len(suffix):
                continue
            prefix = w[: -len(suffix)]
            # Require a real compound boundary: the prefix itself must be an
            # id keyword / article-like host (``my`` / ``your`` / ``the``) or
            # end with a camel break already handled above. Bare alphabetic
            # prefixes that swallow the keyword mid-lexeme (``rec``+``order``,
            # ``dis``+``order``) stay ordinary words.
            if len(prefix) < 2:
                continue
            if prefix in _BACKSTOP_ID_KEYWORDS or prefix in {
                "my",
                "your",
                "our",
                "their",
                "his",
                "her",
                "its",
                "the",
                "a",
                "an",
                "this",
                "that",
                "customer",
                "user",
                "client",
                "account",
                "acct",
                # Compound invoice/order hosts (``StoreInvoice`` /
                # ``WebOrder`` / ``PurchaseOrder`` / ``SalesOrder``).
                "store",
                "stores",
                "web",
                "purchase",
                "purchases",
                "online",
                "sales",
                "sale",
                "service",
                "services",
                "work",
                "shop",
                "net",
                "app",
                "apps",
                "pos",
                "mobile",
                "digital",
            }:
                return True
            # Trailing digit hosts (``order12`` handled elsewhere); letter
            # prefixes alone are not enough for long-suffix id keywords.
    return False


def _backstop_id_keyword_before(text: str, start: int) -> bool:
    """True when an id keyword sits before ``start`` across keyword seps.

    After NFKC, skip a run of whitespace and punctuation (``:``, ``#``,
    ``.``, ``-``, ``_``, ``/``, ``№``, Zs/Pd/Po including NBSP), then match
    a case-insensitive keyword (including plurals / long suffixes) or ``№``.
    Copulas (``is`` / ``are`` / ``was`` / ``were``) between the keyword and
    digits are skipped so ``Invoice number is 42`` refuses.
    """
    i = start
    while i > 0 and _backstop_char_is_id_sep(text[i - 1]):
        if text[i - 1] in {"№", "\u2116"}:
            return True
        i -= 1
    if i <= 0:
        return False
    # Optionally skip one copula, then re-skip seps to the keyword.
    for _ in range(2):
        j = i
        while j > 0 and text[j - 1].isalnum():
            j -= 1
        word = text[j:i].casefold()
        if _backstop_word_is_id_keyword(word):
            return j == 0 or not text[j - 1].isalnum()
        if word not in {"is", "are", "was", "were", "be", "been"}:
            return False
        i = j
        while i > 0 and _backstop_char_is_id_sep(text[i - 1]):
            i -= 1
        if i <= 0:
            return False
    return False


def _gap_core_symbol(gap: str) -> str:
    """Strip spaces and outer wrap punct; return the compact core."""
    compact = "".join(
        ch for ch in unicodedata.normalize("NFKC", gap) if not ch.isspace()
    )
    if not compact:
        return ""
    i = 0
    j = len(compact)
    while i < j and compact[i] in _PROSE_EQ_WRAP_PUNCT:
        i += 1
    while j > i and compact[j - 1] in _PROSE_EQ_WRAP_PUNCT:
        j -= 1
    return compact[i:j]


def _gap_is_clean_equality_symbol(gap: str) -> bool:
    """True when ``gap`` is an equality symbol optionally wrapped in punct.

    Used so ``%=``, ``.=``, ``*=``, and ``% =`` classify as equality (I1/P1)
    rather than punctuation-only ``None``. ``!=`` is inequality, not equality.
    """
    core = _gap_core_symbol(gap)
    if core in _PROSE_INEQ_SYMBOL_CORES:
        return False
    return core in _PROSE_EQ_SYMBOL_CORES


def _gap_is_inequality(gap: str, words: Sequence[str], collapsed: str) -> bool:
    """True when the gap is an inequality symbol or phrase."""
    core = _gap_core_symbol(gap)
    if core in _PROSE_INEQ_SYMBOL_CORES:
        return True
    word_collapsed = " ".join(words)
    if collapsed in _PROSE_INEQ_GAP_PHRASES or word_collapsed in _PROSE_INEQ_GAP_PHRASES:
        return True
    # ``is less than`` / ``not equal to`` with optional articles.
    content = [w for w in words if w not in _PROSE_SAFE_ARTICLES]
    if " ".join(content) in _PROSE_INEQ_GAP_PHRASES:
        return True
    return False


def _prose_gap_letter_words(gap: str) -> list[str]:
    """Letter-bearing words in a gap, casefolded."""
    return [match.group(0).casefold() for match in _LETTER_WORD_RE.finditer(gap)]


def _gap_is_safe_connector(words: Sequence[str]) -> bool:
    """D1(c)/B2: entire gap is a safe connector plus optional articles only."""
    if not words:
        return False
    content = [w for w in words if w not in _PROSE_SAFE_ARTICLES]
    if not content:
        return False
    return " ".join(content) in _PROSE_SAFE_CONNECTORS


def _prose_eq_token_lemma(token: str) -> str:
    """Light lemmatisation for equality-lexicon token scans (B3)."""
    t = token.casefold()
    if t in _PROSE_EQ_LEMMA_TOKENS:
        return t
    # Prefer longer inflectional suffixes first.
    for suffix, stem_min in (("lling", 3), ("ling", 3), ("ing", 3), ("ied", 3), ("ed", 3), ("es", 3), ("s", 3)):
        if len(t) > stem_min + len(suffix) and t.endswith(suffix):
            stem = t[: -len(suffix)]
            if suffix == "lling":
                # totalling → total
                candidate = stem + "l"
            elif suffix == "ling":
                candidate = stem
            elif suffix == "ied":
                candidate = stem + "y"
            else:
                candidate = stem
            if candidate in _PROSE_EQ_LEMMA_TOKENS:
                return candidate
            if stem in _PROSE_EQ_LEMMA_TOKENS:
                return stem
    return t


def _gap_contains_equality_token(words: Sequence[str]) -> bool:
    """B3: any gap token that is an equality-lexicon word (lemma-aware)."""
    for word in words:
        lemma = _prose_eq_token_lemma(word)
        if word in _PROSE_EQ_LEMMA_TOKENS or lemma in _PROSE_EQ_LEMMA_TOKENS:
            return True
    return False


def _gap_letter_stream(gap: str) -> str:
    """C1: NFKC + casefold letter-only stream (drop spaces/punct/format)."""
    nfkc = unicodedata.normalize("NFKC", gap).casefold()
    out: list[str] = []
    for ch in nfkc:
        # Drop format/control (Cf includes ZWSP / soft hyphen after NFKC may remain).
        if unicodedata.category(ch) in {"Cf", "Cc", "Mn"}:
            continue
        if ch.isalpha():
            out.append(ch)
    return "".join(out)


def _gap_contains_equality_letter_stem(gap: str) -> bool:
    """C1: de-separated letter stream contains an equality stem (≥4 letters).

    No word-count limit. Same-sentence only (caller skips sentence boundaries).
    Incidental substrings (``totally`` → ``total``) are intentional fail-closed.
    """
    stream = _gap_letter_stream(gap)
    if len(stream) < 4:
        return False
    for stem in _PROSE_EQ_LETTER_STEMS_SORTED:
        if stem in stream:
            return True
    return False


def _prose_money_gap_role(gap: str) -> Optional[str]:
    """Classify a gap between amount tokens (routing into equation / D1).

    Returns ``equality``, ``operator`` (addition), ``subtraction``,
    ``inequality``, ``multiplication``, ``division``, ``unknown``
    (letter-bearing non-operator / prose), or ``None`` (empty /
    punctuation-only). Lexicon / C1 hits route to equality validation (D3);
    D1 is the safety boundary for unpaired gaps. Short non-lexicon letter
    gaps are left ``unknown`` so D1 can allow list templates / safe
    connectors without forcing a false equation. Inequalities, multipliers,
    and divisors never classify as equality.
    """
    nfkc = unicodedata.normalize("NFKC", gap)
    # Token collapse keeps symbols (``+``, ``=``); word collapse is letters only.
    collapsed = " ".join(nfkc.split()).casefold()
    words = _prose_gap_letter_words(nfkc)
    word_collapsed = " ".join(words)
    if not collapsed:
        return None
    if _gap_is_inequality(nfkc, words, collapsed):
        return "inequality"
    if collapsed in _PROSE_MUL_GAP_TOKENS or word_collapsed in _PROSE_MUL_GAP_TOKENS:
        return "multiplication"
    if (
        collapsed in _PROSE_DIV_GAP_TOKENS
        or word_collapsed in _PROSE_DIV_GAP_TOKENS
        or word_collapsed in {"divided by", "div by"}
        or collapsed in {"divided by", "div by"}
    ):
        return "division"
    if collapsed in _PROSE_EQ_GAP_PHRASES or word_collapsed in _PROSE_EQ_GAP_PHRASES:
        return "equality"
    if _gap_contains_equality_token(words):
        return "equality"
    # C1: fragmented lexicon stems (D2: ignore sentence boundaries).
    if _gap_contains_equality_letter_stem(nfkc):
        return "equality"
    if _gap_is_clean_equality_symbol(nfkc):
        return "equality"
    if collapsed in _PROSE_OP_GAP_TOKENS:
        return "operator"
    # Spaced minus is subtraction; tight ``-``/``−`` is id/date glue.
    if collapsed in {"minus", "less"}:
        return "subtraction"
    if collapsed in {"-", "−"}:
        if any(ch.isspace() for ch in nfkc):
            return "subtraction"
        return None
    if words:
        return "unknown"
    # Punctuation-only (or symbols without letters).
    return None


def _normalize_merchant_key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _evidence_amount_merchant_pairs(
    finding: Finding,
) -> list[tuple[str, Decimal, str]]:
    """E1: (merchant_key, amount, currency) multiset from citations."""
    pairs: list[tuple[str, Decimal, str]] = []
    for cite in finding.evidence:
        if not cite.merchant_alias:
            continue
        pairs.append(
            (
                _normalize_merchant_key(cite.merchant_alias),
                cite.amount,
                cite.currency,
            )
        )
    return pairs


def _casefold_to_nfkc_index_map(nfkc: str) -> list[int]:
    """Map each ``casefold(nfkc)`` index back to an ``nfkc`` index (P2-6)."""
    mapping: list[int] = []
    for index, ch in enumerate(nfkc):
        for _ in ch.casefold():
            mapping.append(index)
    return mapping


def _merchant_token_is_total_lemma(word: str) -> bool:
    """True when *word* is a total-intent lemma (not mere multi-word glue)."""
    if _prose_is_total_star(word) or _prose_is_equal_star(word):
        return True
    if _prose_is_amount_star(word):
        return True
    if word in _PROSE_SUM_FAMILY or word in _PROSE_SINGLE_TOTAL_LEMMAS:
        return True
    if word in _PROSE_COME_TO_LEMMAS or word in _PROSE_ADD_UP_LEMMAS:
        return True
    return word in _PROSE_WORK_OUT_LEMMAS


def _merchant_token_is_company_suffix(word: str) -> bool:
    """True when *word* is a common legal/company suffix (casefolded)."""
    return word in _MERCHANT_COMPANY_SUFFIXES


def _merchant_token_is_inert_part(word: str) -> bool:
    """True when one alias token is stopword / 1-char / total-intent lemma.

    Glue tokens from multi-word total lemmas (``to`` / ``up`` / ``out`` /
    ``in`` / ``all`` / ``told``) and legal/company suffixes (``ltd`` /
    ``llc`` / ``inc`` / …) count as inert parts so aliases like ``in all``
    and ``Sum Ltd`` stay inert while ``Total Foods`` does not.
    """
    if len(word) < 2:
        return True
    if word in _MERCHANT_MATCH_STOPWORDS:
        return True
    if _merchant_token_is_company_suffix(word):
        return True
    if _merchant_token_is_total_lemma(word):
        return True
    return word in {"to", "up", "out", "in", "all", "told"}


# Short id keywords that are also ordinary English words. Alone they do not
# make a merchant alias an id surface (``No Frills`` / ``Number One``);
# they still bind digits via ``_backstop_id_keyword_before``.
_BACKSTOP_ID_KEYWORDS_NEED_DIGITS: frozenset[str] = frozenset(
    {"no", "nr", "number", "numbers", "id", "ids"}
)


def _merchant_alias_has_id_surface(alias: str) -> bool:
    """True when the alias embeds an invoice/order keyword or ``#`` id.

    Ordinary merchants that merely use short English words also on the id
    keyword list (``No Frills`` / ``Number One`` / ``No Frills 24`` /
    ``Number One 24``) stay intact: short keywords only refuse when they
    actually bind a digit (``No 24`` / ``Number 42``), not when a store
    number follows other brand words. Stronger keywords (``invoice`` /
    ``order`` / ``receipt`` / ``StoreInvoice``) still refuse on their own.
    """
    if any(ch in alias for ch in "#№\u2116"):
        return True
    has_digit = any(ch.isdigit() for ch in alias)
    for word, _s, _e in _prose_letter_tokens(alias):
        if not _backstop_word_is_id_keyword(word):
            continue
        # Short English id keywords need a bound digit, checked below.
        if word in _BACKSTOP_ID_KEYWORDS_NEED_DIGITS:
            continue
        return True
    if not has_digit:
        return False
    for match in _BARE_DIGIT_NUM_RE.finditer(alias):
        if _backstop_id_keyword_before(alias, match.start()):
            return True
    return False


def _merchant_alias_is_gap_inert(alias: str) -> bool:
    """True when *alias* must never mask or suppress postfix binds.

    Inert when:

    * every letter token is a stopword / 1-char / company suffix /
      total-intent lemma, or
    * after ignoring stopwords and company suffixes, a total-intent /
      claim lemma remains with no ordinary content after it (``Grand Total``,
      ``Sum Ltd``, ``Total LLC``, ``Grand Total LLC``) so a claim-phrase
      merchant cannot blank ``Sum Ltd: €12``, or
    * the alias embeds an id keyword / ``#`` identifier (``Invoice #365``).

    Multi-word aliases with ordinary content after a lemma (``Total Foods``)
    stay active so E3 still masks the merchant name.

    Digit-bearing aliases (``3M``, ``7-Eleven``, ``Coiffeur 24``) are never
    inert — their digits must be blankable for the residual-digit backstop.
    """
    alias_nfkc = unicodedata.normalize("NFKC", alias)
    if not alias_nfkc:
        return True
    if len(alias_nfkc) < 2:
        return True
    # Id surfaces (``Invoice #365``) before the digit short-circuit so digits
    # inside invoice/order aliases stay unmaskable residual digits.
    if _merchant_alias_has_id_surface(alias_nfkc):
        return True
    if any(ch.isdigit() for ch in alias_nfkc):
        return False
    folded = alias_nfkc.casefold()
    if folded in _MERCHANT_MATCH_STOPWORDS:
        return True
    tokens = _prose_letter_tokens(alias_nfkc)
    if not tokens:
        return True
    words = [word for word, _s, _e in tokens]
    if all(_merchant_token_is_inert_part(word) for word in words):
        return True
    # Ignore stopwords and legal/company suffixes when locating claim lemmas
    # so ``Sum Ltd`` / ``Total LLC`` behave like ``Sum`` / ``Total``.
    content = [
        word
        for word in words
        if word not in _MERCHANT_MATCH_STOPWORDS
        and len(word) >= 2
        and not _merchant_token_is_company_suffix(word)
    ]
    # ``Grand Total`` / ``Sum Ltd`` / ``Total LLC``: claim-phrase merchant →
    # inert. ``Total Foods``: last content is ordinary → active.
    if content and _merchant_token_is_total_lemma(content[-1]):
        return True
    # Claim lemma anywhere among content with *only* claim/inert remainder
    # (no ordinary noun): ``Total Sum`` / ``Sum Total`` stay inert even when
    # a company suffix previously displaced the lemma from last position.
    if content and any(_merchant_token_is_total_lemma(word) for word in content):
        if all(_merchant_token_is_total_lemma(word) for word in content):
            return True
    return False


def _collect_evidence_merchant_spans(
    text: str, merchants: AbstractSet[str]
) -> list[tuple[int, int]]:
    """Evidence merchant-alias spans for E3 masking (NFKC / casefold).

    Stopword, one-character, and total-intent-lemma aliases are skipped
    entirely (never mask, never count as an intervening merchant). Single-token
    total lemmas must not blank the claim surface (``Total: €12`` with merchant
    ``Total``).
    """
    spans: list[tuple[int, int]] = []
    nfkc = unicodedata.normalize("NFKC", text)
    folded = nfkc.casefold()
    fold_map = _casefold_to_nfkc_index_map(nfkc)
    # Search longest aliases first so ``Shop 99`` wins over shorter fragments.
    aliases = sorted(
        (m for m in merchants if m and not _merchant_alias_is_gap_inert(m)),
        key=lambda value: len(_normalize_merchant_key(value)),
        reverse=True,
    )
    occupied = [False] * len(nfkc)
    for alias in aliases:
        alias_nfkc = unicodedata.normalize("NFKC", alias)
        if not alias_nfkc:
            continue
        alias_fold = alias_nfkc.casefold()
        start = 0
        while True:
            idx = folded.find(alias_fold, start)
            if idx < 0:
                break
            fold_end = idx + len(alias_fold)
            if fold_end > len(fold_map):
                break
            # Map folded hit back onto NFKC indices (ß→ss safe).
            orig_start = fold_map[idx]
            orig_end = fold_map[fold_end - 1] + 1
            if not any(occupied[orig_start:orig_end]):
                left_ok = (
                    orig_start == 0 or not nfkc[orig_start - 1].isalnum()
                )
                right_ok = (
                    orig_end >= len(nfkc) or not nfkc[orig_end].isalnum()
                )
                if left_ok and right_ok:
                    # Belt: never blank a span that is only a single total-intent
                    # lemma token (alias may have slipped past inert checks).
                    # Digit-bearing aliases (``3M``) must still blank — their
                    # sole letter token may look inert (``M``).
                    span_slice = nfkc[orig_start:orig_end]
                    span_words = [
                        word
                        for word, start, end in _prose_letter_tokens(span_slice)
                    ]
                    if (
                        not any(ch.isdigit() for ch in span_slice)
                        and len(span_words) == 1
                        and _merchant_token_is_inert_part(span_words[0])
                    ):
                        start = idx + 1
                        continue
                    spans.append((orig_start, orig_end))
                    for pos in range(orig_start, orig_end):
                        occupied[pos] = True
            start = idx + 1
    spans.sort()
    return spans


def _mask_text_spans(text: str, spans: Sequence[tuple[int, int]]) -> str:
    """Blank merchant spans; never erase a lone total-intent lemma token."""
    chars = list(text)
    for start, end in spans:
        lo = max(0, start)
        hi = min(end, len(chars))
        if lo >= hi:
            continue
        span_words = [
            word
            for word, _s, _e in _prose_letter_tokens("".join(chars[lo:hi]))
        ]
        if len(span_words) == 1 and _merchant_token_is_inert_part(span_words[0]):
            continue
        for index in range(lo, hi):
            chars[index] = " "
    return "".join(chars)


def _strip_list_wrapper(text: str) -> str:
    """E2: optional leading label and trailing period around a list body.

    Also strips the closed observation-suffix sentence so money–merchant
    list templates can round-trip through claim summaries that append
    ``Observation only - not a savings claim.``.
    """
    nfkc = unicodedata.normalize("NFKC", text).strip()
    obs_suffix = " Observation only - not a savings claim."
    if nfkc.casefold().endswith(obs_suffix.casefold()):
        nfkc = nfkc[: -len(obs_suffix)].rstrip()
    if nfkc.endswith("."):
        nfkc = nfkc[:-1].rstrip()
    match = _PROSE_LIST_LEADING_LABEL_RE.match(nfkc)
    if match is not None:
        nfkc = nfkc[match.end() :]
    return nfkc


def _prose_token_is_allowlisted(word: str) -> bool:
    """True when *word* is on the non-merchant allowlist / stopword / suffix.

    Postfix hedge fillers are intentionally **not** allowlisted here — words
    like ``well`` stay merchant-plausible in cued / capitalized scans.
    """
    if len(word) < 2:
        return True
    if word in _MERCHANT_MATCH_STOPWORDS:
        return True
    if word in _PROSE_SAFE_ARTICLES:
        return True
    if _merchant_token_is_company_suffix(word):
        return True
    if word in _PROSE_MERCHANT_NON_MERCHANT_WORDS:
        return True
    if word in _PROSE_SAFE_CONNECTORS:
        return True
    if _merchant_token_is_total_lemma(word):
        return True
    return False


def _prose_phrase_is_cued_exception(phrase: str) -> bool:
    """True when a cued phrase is a fixed non-merchant cue object.

    Covers ``total`` / ``in total`` / ``charges``, month/weekday names, and
    date-like digit/slash surfaces (``03/11/2026``). Allowlist words alone do
    **not** pass this gate — cued positions are fail-closed.
    """
    stripped = phrase.strip(" \t\r\n,;:@/-–—()[]")
    if not stripped:
        return True
    # Date-like surfaces (digits / separators only after stripping letters).
    if not any(ch.isalpha() for ch in stripped):
        return True
    tokens = _prose_letter_tokens(stripped)
    if not tokens:
        return True
    words = [word for word, _s, _e in tokens]
    # ``in total`` / ``in all``.
    if words == ["in", "total"] or words == ["in", "all"]:
        return True
    # ``across`` + optional number word + ``charge(s)`` handled as multi-token.
    if words and words[0] == "across":
        body = words[1:]
        if body and body[-1] in {"charge", "charges"}:
            mid = body[:-1]
            if not mid or all(
                w in _PROSE_MERCHANT_NON_MERCHANT_WORDS or w.isdigit()
                or w in {"one", "two", "three", "four", "five", "six", "seven",
                         "eight", "nine", "ten"}
                for w in mid
            ):
                return True
    for word in words:
        if word in _PROSE_CUED_NON_MERCHANT_OBJECTS:
            continue
        if _merchant_token_is_company_suffix(word):
            continue
        if word in _MERCHANT_MATCH_STOPWORDS or len(word) < 2:
            continue
        if _merchant_token_is_total_lemma(word):
            continue
        return False
    return True


def _extend_span_over_company_suffixes(text: str, end: int) -> int:
    """Extend *end* over trailing Corp./Inc./Ltd/S.A.-style suffixes."""
    n = len(text)
    probe = end
    while True:
        probe = _prose_skip_space_right(text, probe)
        if probe < n and text[probe] in "'’":
            nxt = probe + 1
            if nxt < n and text[nxt].casefold() == "s":
                after_s = nxt + 1
                if after_s >= n or not text[after_s].isalnum():
                    return after_s
            break
        window_end = min(n, probe + _PROSE_DOTTED_COMPANY_SUFFIX_WINDOW)
        dotted = _PROSE_DOTTED_COMPANY_SUFFIX_RE.match(text, probe, window_end)
        if dotted is not None:
            probe = dotted.end()
            continue
        match = _LETTER_WORD_RE.match(text, probe)
        if match is None:
            break
        word = match.group(0).casefold()
        if not _merchant_token_is_company_suffix(word):
            break
        probe = match.end()
        probe = _prose_skip_space_right(text, probe)
        if probe < n and text[probe] == ".":
            if _prose_period_is_abbreviation(text, probe):
                probe += 1
            else:
                break
        continue
    return probe


def _phrase_surface(text: str, start: int, end: int) -> str:
    return text[start:end].strip(" \t\r\n,;:@/-–—()[]")


def _collect_phrase_tokens_from(
    text: str, start: int, limit: int
) -> Optional[tuple[str, int]]:
    """Collect a merchant-like phrase starting at *start* (letter tokens)."""
    probe = _prose_skip_space_right(text, start)
    if probe >= limit:
        return None
    matches: list[tuple[str, int, int]] = []
    index = probe
    while index < limit and len(matches) < _PROSE_MERCHANT_PHRASE_MAX_TOKENS:
        while index < limit and text[index] in " \t&.'’":
            index += 1
        if index >= limit:
            break
        if text[index] in _PROSE_CURRENCY_SYMBOLS or text[index].isdigit():
            break
        match = _LETTER_WORD_RE.match(text, index)
        if match is None:
            break
        word = match.group(0).casefold()
        # List separators are not merchant name tokens. A leading ``and``/``or``
        # means the next phrase belongs to a later list item (``€18.00 and
        # Streamlight Media €9.00``), so do not collect a right cue here.
        if word in {"and", "or"}:
            break
        if matches and word in _PROSE_MERCHANT_CUE_LEFT_VERBS:
            break
        matches.append((word, match.start(), match.end()))
        index = match.end()
        index = _prose_skip_space_right(text, index)
        if index < limit and text[index] == ".":
            if _prose_period_is_abbreviation(text, index):
                index += 1
            else:
                break
    if not matches:
        return None
    while matches and matches[0][0] in _PROSE_MERCHANT_CUE_VERBS:
        matches = matches[1:]
    if not matches:
        return None
    abs_start = matches[0][1]
    abs_end = _extend_span_over_company_suffixes(text, matches[-1][2])
    abs_end = min(abs_end, limit)
    phrase = _phrase_surface(text, abs_start, abs_end)
    return (phrase, abs_end) if phrase else None


def _left_token_matches(
    text: str,
    end: int,
    left_bound: int,
) -> list[Any]:
    """Letter-token match objects in ``[left_bound, end)``.

    When a list separator ``and``/``or`` appears in the window, only tokens
    *after* the last separator are kept so the previous list item's merchant
    (``€12 at Cafe Alba and €18 …``) is not re-attributed to the next money.
    """
    probe = _prose_skip_space_left(text, end)
    if probe <= left_bound:
        return []
    if probe > left_bound and text[probe - 1].casefold() == "s":
        if probe > left_bound + 1 and text[probe - 2] in "'’":
            probe -= 2
            probe = _prose_skip_space_left(text, probe)
    tokens = list(_LETTER_WORD_RE.finditer(text[left_bound:probe]))
    sep_at = None
    for index, match in enumerate(tokens):
        if match.group(0).casefold() in {"and", "or"}:
            sep_at = index
    if sep_at is not None:
        tokens = tokens[sep_at + 1 :]
    return tokens


def _phrase_from_token_suffix(
    text: str,
    left_bound: int,
    tokens: Sequence[Any],
    count: int,
    end_limit: int,
) -> Optional[tuple[str, int, int]]:
    """Build a phrase from the last *count* tokens before *end_limit*."""
    if count <= 0 or count > len(tokens):
        return None
    body = list(tokens[-count:])
    # Drop a leading attribution verb (``paid Cafe Alba``).
    if body[0].group(0).casefold() in _PROSE_MERCHANT_CUE_VERBS and len(body) >= 2:
        body = body[1:]
    if not body:
        return None
    abs_start = left_bound + body[0].start()
    abs_end = left_bound + body[-1].end()
    abs_end = _extend_span_over_company_suffixes(text, abs_end)
    abs_end = min(abs_end, end_limit)
    phrase = _phrase_surface(text, abs_start, abs_end)
    if not phrase:
        return None
    return phrase, abs_start, abs_end


def _pick_left_cued_phrase(
    text: str,
    end: int,
    left_bound: int,
    *,
    amount: Decimal,
    evidence_pairs: AbstractSet[tuple[str, Decimal]],
    evidence_keys: AbstractSet[str],
) -> Optional[tuple[str, int, int]]:
    """Choose the shortest right-aligned left phrase that is exception/evidence.

    Falls back to the longest trailing cluster (max tokens) so unknown
    merchants still refuse.
    """
    tokens = _left_token_matches(text, end, left_bound)
    if not tokens:
        return None
    # Drop trailing charged/billed (``Name charged``).
    while tokens and tokens[-1].group(0).casefold() in _PROSE_MERCHANT_CUE_LEFT_VERBS:
        tokens = tokens[:-1]
    if not tokens:
        return None
    max_n = min(len(tokens), _PROSE_MERCHANT_PHRASE_MAX_TOKENS)
    fallback: Optional[tuple[str, int, int]] = None
    for count in range(1, max_n + 1):
        hit = _phrase_from_token_suffix(text, left_bound, tokens, count, end)
        if hit is None:
            continue
        phrase, start, phrase_end = hit
        fallback = (phrase, start, phrase_end)
        if _prose_phrase_is_cued_exception(phrase):
            return fallback
        status = _phrase_matches_evidence(
            phrase,
            amount,
            evidence_pairs=evidence_pairs,
            evidence_keys=evidence_keys,
        )
        if status in {"ok", "wrong_amount"}:
            return fallback
    return fallback


def _gap_is_light_punct(gap: str) -> bool:
    """True when *gap* is only spaces / light punctuation (juxtaposition).

    Comma / semicolon are **not** juxtaposition glue — they separate list
    items (``€9 on Streamlight Media, €12 with Cafe Alba``) and must not
    re-attribute the prior merchant. Parentheses are not juxtaposition glue
    either (``rows (€12`` is grouping); a right-side ``(`` is an explicit cue.
    """
    return all(ch in " \t\r\n:\"'" or ch in "-–—/" for ch in gap)


def _iter_cued_phrases_for_money(
    text: str,
    money_start: int,
    money_end: int,
    *,
    left_bound: int,
    right_bound: int,
    amount: Decimal,
    evidence_pairs: AbstractSet[tuple[str, Decimal]],
    evidence_keys: AbstractSet[str],
) -> list[tuple[str, int, int]]:
    """Cued merchant phrases bound to one money span (strict evidence)."""
    phrases: list[tuple[str, int, int]] = []
    # --- Right side of money ---
    probe = _prose_skip_space_right(text, money_end)
    if probe < right_bound:
        cued = False
        phrase_at = probe
        if text[probe] == "@":
            phrase_at = _prose_skip_space_right(text, probe + 1)
            cued = True
        else:
            match = _LETTER_WORD_RE.match(text, probe)
            if match is not None:
                word = match.group(0).casefold()
                if (
                    word in _PROSE_MERCHANT_CUE_PREPS
                    or word in _PROSE_MERCHANT_CUE_VERBS
                ):
                    phrase_at = _prose_skip_space_right(text, match.end())
                    cued = True
                    prep = _LETTER_WORD_RE.match(text, phrase_at)
                    if (
                        prep is not None
                        and prep.group(0).casefold() in _PROSE_MERCHANT_CUE_PREPS
                    ):
                        phrase_at = _prose_skip_space_right(text, prep.end())
        if cued:
            hit = _collect_phrase_tokens_from(text, phrase_at, right_bound)
            if hit is not None:
                phrase, end = hit
                phrases.append((phrase, phrase_at, end))
        else:
            # Bare juxtaposition ``€12 Name`` — skip allowlist-only tails
            # (``across 3 charges``) which are not merchant cues.
            hit = _collect_phrase_tokens_from(text, probe, right_bound)
            if hit is not None:
                phrase, end = hit
                first = _LETTER_WORD_RE.match(text, probe)
                if (
                    first is not None
                    and _gap_is_light_punct(text[money_end:first.start()])
                    and not _phrase_is_allowlisted_only(phrase)
                    and not _prose_phrase_is_cued_exception(phrase)
                ):
                    phrases.append((phrase, first.start(), end))

    # --- Left side of money ---
    left_probe = _prose_skip_space_left(text, money_start)
    if left_probe <= left_bound:
        return phrases
    # Total-intent multi-word lemmas ending in ``to`` are not merchant cues
    # (``came to €39`` / ``worked out to €12`` / ``adds up to €12``).
    left_tokens = _left_token_matches(text, money_start, left_bound)
    if left_tokens and left_tokens[-1].group(0).casefold() == "to":
        words = [t.group(0).casefold() for t in left_tokens]
        if len(words) >= 2 and (
            words[-2] in _PROSE_COME_TO_LEMMAS
            or _prose_is_amount_star(words[-2])
            or words[-2] in _PROSE_ADD_UP_LEMMAS
            or _prose_is_equal_star(words[-2])
        ):
            return phrases
        if (
            len(words) >= 3
            and words[-2] == "out"
            and words[-3] in _PROSE_WORK_OUT_LEMMAS
        ):
            return phrases
        if (
            len(words) >= 3
            and words[-2] == "up"
            and words[-3] in _PROSE_ADD_UP_LEMMAS
        ):
            return phrases
    # ``Merchant for €12`` / ``Merchant at €12`` — prep between name and money.
    if left_tokens:
        last = left_tokens[-1].group(0).casefold()
        if last in _PROSE_MERCHANT_CUE_PREPS:
            prep_start = left_bound + left_tokens[-1].start()
            hit = _pick_left_cued_phrase(
                text,
                prep_start,
                left_bound,
                amount=amount,
                evidence_pairs=evidence_pairs,
                evidence_keys=evidence_keys,
            )
            # Allowlist-only left phrases are false cues (``observed for €12``,
            # ``charges for €12``) — skip unless evidence / cued exception.
            if hit is not None:
                phrase, _s, _e = hit
                if _prose_phrase_is_cued_exception(phrase):
                    phrases.append(hit)
                else:
                    status = _phrase_matches_evidence(
                        phrase,
                        amount,
                        evidence_pairs=evidence_pairs,
                        evidence_keys=evidence_keys,
                    )
                    if status is not None:
                        phrases.append(hit)
                    elif not _phrase_is_allowlisted_only(phrase):
                        phrases.append(hit)
            return phrases
    if text[left_probe - 1] == ":":
        hit = _pick_left_cued_phrase(
            text,
            left_probe - 1,
            left_bound,
            amount=amount,
            evidence_pairs=evidence_pairs,
            evidence_keys=evidence_keys,
        )
        if hit is not None:
            phrases.append(hit)
        return phrases
    # ``Name charged €12`` / ``paid Name €12`` / juxta ``Name €12``.
    window_tokens = [t.group(0).casefold() for t in left_tokens]
    has_left_verb = any(w in _PROSE_MERCHANT_CUE_LEFT_VERBS for w in window_tokens)
    has_lead_verb = bool(window_tokens) and (
        window_tokens[0] in _PROSE_MERCHANT_CUE_VERBS
    )
    hit = _pick_left_cued_phrase(
        text,
        money_start,
        left_bound,
        amount=amount,
        evidence_pairs=evidence_pairs,
        evidence_keys=evidence_keys,
    )
    if hit is None:
        return phrases
    phrase, start, phrase_end = hit
    tight = _gap_is_light_punct(text[phrase_end:money_start])
    if has_left_verb or has_lead_verb or tight:
        # Bare attribution verb / allowlist-only juxta is not a merchant
        # (``Paid €12``, ``November €39``); keep unknown content for refuse.
        if _phrase_is_allowlisted_only(phrase) and not _prose_phrase_is_cued_exception(
            phrase
        ):
            status = _phrase_matches_evidence(
                phrase,
                amount,
                evidence_pairs=evidence_pairs,
                evidence_keys=evidence_keys,
            )
            if status is None:
                return phrases
        phrases.append((phrase, start, phrase_end))
    return phrases


def _merchant_phrase_key(phrase: str) -> str:
    """Letter-token merchant key (drops ``S.A.`` periods / suffixes)."""
    tokens = [w for w, _s, _e in _prose_letter_tokens(phrase)]
    while tokens and _merchant_token_is_company_suffix(tokens[-1]):
        tokens.pop()
    while tokens and len(tokens[-1]) < 2:
        tokens.pop()
    return " ".join(tokens)


def _phrase_matches_evidence(
    phrase: str,
    amount: Decimal,
    *,
    evidence_pairs: AbstractSet[tuple[str, Decimal]],
    evidence_keys: AbstractSet[str],
) -> Optional[str]:
    """Return ``ok`` / ``wrong_amount`` / ``None`` for evidence match."""
    key = _merchant_phrase_key(phrase)
    if not key:
        key = _normalize_merchant_key(phrase)
    if not key:
        return None
    if (key, amount) in evidence_pairs:
        return "ok"
    if key in evidence_keys:
        return "wrong_amount"
    full = _normalize_merchant_key(phrase)
    if (full, amount) in evidence_pairs:
        return "ok"
    if full in evidence_keys:
        return "wrong_amount"
    return None


def _iter_capitalized_merchant_like_phrases(
    text: str,
) -> list[tuple[str, int, int]]:
    """Capitalized / merchant-like phrases for the whole-field scan."""
    phrases: list[tuple[str, int, int]] = []
    n = len(text)
    index = 0
    while index < n:
        if not text[index].isalpha() or not text[index].isupper():
            index += 1
            continue
        # Start of a capitalized run (Title Case / ALL CAPS tokens).
        start = index
        tokens: list[tuple[str, int, int]] = []
        while index < n and len(tokens) < _PROSE_MERCHANT_PHRASE_MAX_TOKENS:
            while index < n and text[index] in " \t&.'’":
                index += 1
            if index >= n or not text[index].isalpha():
                break
            if not text[index].isupper():
                break
            match = _LETTER_WORD_RE.match(text, index)
            if match is None:
                break
            tokens.append((match.group(0), match.start(), match.end()))
            index = match.end()
            index = _prose_skip_space_right(text, index)
            if index < n and text[index] == ".":
                if _prose_period_is_abbreviation(text, index):
                    index += 1
                else:
                    break
        if not tokens:
            index = start + 1
            continue
        abs_start = tokens[0][1]
        abs_end = _extend_span_over_company_suffixes(text, tokens[-1][2])
        phrase = text[abs_start:abs_end].strip(" \t\r\n,;:@/-–—()[]")
        if phrase:
            phrases.append((phrase, abs_start, abs_end))
        index = max(abs_end, start + 1)
    return phrases


def _phrase_is_allowlisted_only(phrase: str) -> bool:
    """True when every content token in *phrase* is allowlisted / inert."""
    tokens = _prose_letter_tokens(phrase)
    if not tokens:
        return True
    for word, _s, _e in tokens:
        if _prose_token_is_allowlisted(word):
            continue
        return False
    return True


def _mask_cited_row_id_spans(
    text: str,
    window_left: int,
    window_right: int,
    allowed_ids: AbstractSet[str],
    masked: list[bool],
) -> None:
    """Blank cited row-id surfaces (letter tails) inside a window."""
    if window_left >= window_right or not allowed_ids:
        return
    chunk = text[window_left:window_right]
    folded = chunk.casefold()
    for row_id in allowed_ids:
        if not row_id:
            continue
        needle = unicodedata.normalize("NFKC", row_id).casefold()
        if not needle:
            continue
        start = 0
        while True:
            idx = folded.find(needle, start)
            if idx < 0:
                break
            end = idx + len(needle)
            for pos in range(idx, end):
                if 0 <= pos < len(masked):
                    masked[pos] = True
            start = idx + 1


def _assert_single_money_merchant_attributions(
    text: str,
    *,
    label: str,
    finding: Finding,
    figures: Sequence[tuple[Decimal, Optional[str]]],
    covered: Sequence[tuple[int, int]],
) -> None:
    """Refuse unknown/wrong money↔merchant cues and field-wide merchant leaks.

    (a) Cued positions (after at/to/via/@/from/of/by/paid/…, before ``:`` /
    charged/billed, or money juxtaposition) must match an evidence merchant
    alias (casefold/NFKC, suffix/possessive folded). The general allowlist does
    **not** apply in cued positions — only ``_PROSE_CUED_NON_MERCHANT_OBJECTS``
    (totals / months / weekdays / ``in total`` / ``across N charges``).

    (b) When the field contains any money figure, every capitalized
    merchant-like phrase anywhere in the field (no window) must be an evidence
    merchant or allowlist-only. This closes 24-token / sentence escapes.
    """
    if not figures or len(figures) != len(covered):
        return
    nfkc = unicodedata.normalize("NFKC", text)
    # Validated money↔merchant list templates already bind every figure;
    # skip cue/field scans that truncate parenthetical aliases (``Café (Lisboa)``).
    list_pairs = _evidence_amount_merchant_pairs(finding)
    if _field_matches_any_money_merchant_list(
        nfkc,
        money_spans=covered,
        evidence_pairs=list_pairs,
        currency=finding.currency,
    ):
        return
    evidence_pairs: set[tuple[str, Decimal]] = set()
    evidence_keys: set[str] = set()
    for cite in finding.evidence:
        if not cite.merchant_alias:
            continue
        letter_key = _merchant_phrase_key(cite.merchant_alias)
        norm_key = _normalize_merchant_key(cite.merchant_alias)
        for key in {letter_key, norm_key}:
            if not key:
                continue
            evidence_pairs.add((key, cite.amount))
            evidence_keys.add(key)
    merchants = {
        cite.merchant_alias
        for cite in finding.evidence
        if cite.merchant_alias
    }
    allowed_ids = {cite.row_id for cite in finding.evidence if cite.row_id}
    money_spans = list(covered)
    id_mask = [False] * len(nfkc)
    _mask_cited_row_id_spans(nfkc, 0, len(nfkc), allowed_ids, id_mask)

    def _cue_is_cited_id_label(ps: int, money_start: int) -> bool:
        """True when the cue window is allowlist glue around a cited row id.

        Merchant-phrase collection stops at digits, so ``ref INV-2026-0042:``
        yields phrase ``ref INV``. Look at the full window through money and
        blank the cited id there. Plain allowlist words alone (``Card``) are
        **not** skipped — cued positions still refuse those.
        """
        if not allowed_ids or ps >= money_start:
            return False
        window = nfkc[ps:money_start]
        surface = list(window)
        folded = window.casefold()
        blanked = False
        for row_id in allowed_ids:
            if not row_id:
                continue
            needle = unicodedata.normalize("NFKC", row_id).casefold()
            if not needle:
                continue
            start = 0
            while True:
                idx = folded.find(needle, start)
                if idx < 0:
                    break
                blanked = True
                for pos in range(idx, idx + len(needle)):
                    if 0 <= pos < len(surface):
                        surface[pos] = " "
                start = idx + 1
        if not blanked:
            return False
        return _phrase_is_allowlisted_only("".join(surface))

    # (a) Cued positions per money span.
    for index, ((amount, _currency), (start, end)) in enumerate(
        zip(figures, covered)
    ):
        left_bound = money_spans[index - 1][1] if index > 0 else 0
        right_bound = (
            money_spans[index + 1][0] if index + 1 < len(money_spans) else len(nfkc)
        )
        for phrase, ps, pe in _iter_cued_phrases_for_money(
            nfkc,
            start,
            end,
            left_bound=left_bound,
            right_bound=right_bound,
            amount=amount,
            evidence_pairs=evidence_pairs,
            evidence_keys=evidence_keys,
        ):
            status = _phrase_matches_evidence(
                phrase,
                amount,
                evidence_pairs=evidence_pairs,
                evidence_keys=evidence_keys,
            )
            # Evidence merchants win over cued non-merchant exceptions so an
            # alias literally named ``Total`` still binds (``€12 at Total``).
            if status == "ok":
                continue
            if _prose_phrase_is_cued_exception(phrase):
                continue
            # ``ref INV-2026-0042: €12`` — cited row-id surfaces are not merchants.
            if _cue_is_cited_id_label(ps, start):
                continue
            if status == "wrong_amount":
                raise OnlyWhenFindingError(
                    f"{label} attributes a money figure to a merchant that "
                    "does not match the cited evidence amount"
                )
            raise OnlyWhenFindingError(
                f"{label} attributes a money figure to a merchant that is not "
                "present in the cited evidence"
            )

    # (b) Whole-field capitalized / merchant-like scan (no window).
    occupied = list(id_mask)
    for hit_start, hit_end in _collect_evidence_merchant_spans(nfkc, merchants):
        ext_end = _extend_span_over_company_suffixes(nfkc, hit_end)
        for pos in range(hit_start, min(ext_end, len(nfkc))):
            occupied[pos] = True
    for phrase, ps, pe in _iter_capitalized_merchant_like_phrases(nfkc):
        if any(occupied[ps:pe]):
            continue
        if _phrase_is_allowlisted_only(phrase):
            continue
        if _prose_phrase_is_cued_exception(phrase):
            continue
        folded = _merchant_phrase_key(phrase) or _normalize_merchant_key(phrase)
        if folded in evidence_keys:
            continue
        raise OnlyWhenFindingError(
            f"{label} attributes a money figure to a merchant that is not "
            "present in the cited evidence"
        )


def _field_matches_money_merchant_list(
    text: str,
    *,
    money_spans: Sequence[tuple[int, int]],
    evidence_pairs: Sequence[tuple[str, Decimal, str]],
    currency: str,
) -> bool:
    """D1(b)/E1/E2: money–merchant list with evidence (merchant, amount) binding.

    One-row breakdowns (``€12.00 at Café (Lisboa)``) are valid list templates;
    the prior two-figure floor false-refused single citations (P3-3).
    """
    if len(money_spans) < 1:
        return False
    if not evidence_pairs:
        return False
    nfkc = _strip_list_wrapper(text)
    try:
        figures, covered = _extract_prose_money_figures(nfkc)
    except OnlyWhenFindingError:
        return False
    if len(figures) < 1 or len(covered) != len(figures):
        return False
    # Field must be entirely the list template (no leftover money outside).
    if len(figures) != len(money_spans):
        return False
    amounts = [amount for amount, _currency in figures]
    remaining = list(evidence_pairs)
    if nfkc[: covered[0][0]].strip():
        return False
    for index, (_start, end) in enumerate(covered):
        is_last = index == len(covered) - 1
        next_start = len(nfkc) if is_last else covered[index + 1][0]
        after = nfkc[end:next_start]
        words = _prose_gap_letter_words(after)
        if len(words) < 2:
            return False
        prep = words[0]
        if prep not in _PROSE_LIST_PREPS:
            return False
        prep_match = re.search(rf"(?i)\b{re.escape(prep)}\b", after)
        if prep_match is None:
            return False
        rest = after[prep_match.end() :]
        if is_last:
            merchant_raw = rest.strip(" \t\r\n,;")
            if not merchant_raw:
                return False
            merchant_key = _normalize_merchant_key(merchant_raw)
        else:
            sep_match = re.search(r"(?i)(?:,|;|,?\s+and)\s*$", rest)
            if sep_match is None:
                return False
            merchant_raw = rest[: sep_match.start()].strip(" \t\r\n,;")
            sep_raw = rest[sep_match.start() :]
            if not merchant_raw:
                return False
            if _PROSE_LIST_ITEM_SEP_RE.match(sep_raw) is None:
                return False
            merchant_key = _normalize_merchant_key(merchant_raw)
        amount = amounts[index]
        matched_index = None
        for pair_index, (pair_merchant, pair_amount, pair_currency) in enumerate(
            remaining
        ):
            if (
                pair_merchant == merchant_key
                and pair_amount == amount
                and pair_currency == currency
            ):
                matched_index = pair_index
                break
        if matched_index is None:
            return False
        remaining.pop(matched_index)
    return True


def _field_matches_merchant_money_breakdown(
    text: str,
    *,
    money_spans: Sequence[tuple[int, int]],
    evidence_pairs: Sequence[tuple[str, Decimal, str]],
    currency: str,
) -> bool:
    """Merchant–money breakdown list with optional trailing total.

    Accepts ``Cafe Alba €12.00, Northline Transit €18.00 and Streamlight
    Media €9.00, €39.00 total.`` when each merchant↔amount pair matches
    evidence and the final money equals the cited sum (total-intent cue).
    """
    if len(money_spans) < 2 or not evidence_pairs:
        return False
    nfkc = _strip_list_wrapper(text)
    try:
        figures, covered = _extract_prose_money_figures(nfkc)
    except OnlyWhenFindingError:
        return False
    if len(figures) < 2 or len(covered) != len(figures):
        return False
    if len(figures) != len(money_spans):
        return False
    amounts = [amount for amount, _currency in figures]
    remaining = list(evidence_pairs)
    evidence_sum = sum((amt for _m, amt, _c in evidence_pairs), Decimal("0.00"))
    # Detect trailing total: last money equals evidence sum and carries a
    # total-intent lemma in its immediate right (or left) window.
    line_items = len(covered)
    last_is_total = False
    if len(covered) >= 2 and amounts[-1] == evidence_sum:
        last_start, last_end = covered[-1]
        right = nfkc[last_end:]
        left = nfkc[:last_start]
        right_words = _prose_gap_letter_words(right)
        left_tokens = _prose_letter_tokens(left)
        left_tail = [w for w, _s, _e in left_tokens[-3:]]
        if right_words and (
            _merchant_token_is_total_lemma(right_words[0])
            or right_words[0] in _PROSE_CUED_NON_MERCHANT_OBJECTS
        ):
            last_is_total = True
        elif left_tail and (
            _merchant_token_is_total_lemma(left_tail[-1])
            or left_tail[-1] in _PROSE_CUED_NON_MERCHANT_OBJECTS
        ):
            last_is_total = True
    if last_is_total:
        line_items = len(covered) - 1
    if line_items < 1:
        return False
    # Walk each line-item money: merchant phrase immediately before it.
    prev_end = 0
    letter_remaining = [
        (_merchant_phrase_key(m) or m, amt, cur) for m, amt, cur in remaining
    ]
    for index in range(line_items):
        start, end = covered[index]
        amount = amounts[index]
        ev_pairs = {(m, a) for m, a, _c in letter_remaining}
        ev_keys = {m for m, _a, _c in letter_remaining}
        hit = _pick_left_cued_phrase(
            nfkc,
            start,
            prev_end,
            amount=amount,
            evidence_pairs=ev_pairs,
            evidence_keys=ev_keys,
        )
        if hit is None:
            return False
        phrase, phrase_start, phrase_end = hit
        lead = nfkc[prev_end:phrase_start]
        if index == 0:
            if lead.strip(" \t\r\n,;:"):
                return False
        else:
            if _PROSE_LIST_ITEM_SEP_RE.match(lead) is None and not all(
                ch in " \t\r\n,;" for ch in lead
            ):
                return False
        if not _gap_is_light_punct(nfkc[phrase_end:start]):
            return False
        merchant_key = _merchant_phrase_key(phrase) or _normalize_merchant_key(
            phrase
        )
        matched_index = None
        for pair_index, (pair_merchant, pair_amount, pair_currency) in enumerate(
            letter_remaining
        ):
            if (
                pair_merchant == merchant_key
                and pair_amount == amount
                and pair_currency == currency
            ):
                matched_index = pair_index
                break
        if matched_index is None:
            return False
        letter_remaining.pop(matched_index)
        prev_end = end
    remaining = letter_remaining
    # If a trailing total remains, require list sep before it and no
    # unmatched evidence left for line items (all pairs consumed).
    if last_is_total:
        last_start, _last_end = covered[-1]
        sep = nfkc[prev_end:last_start]
        if _PROSE_LIST_ITEM_SEP_RE.match(sep) is None and sep.strip() not in {
            ",",
            ";",
            "",
        }:
            # Allow comma/space between last line item and total money.
            if not all(ch in " \t\r\n,;" for ch in sep):
                return False
        if remaining:
            return False
        return True
    # No trailing total: every evidence pair must be consumed (full breakdown).
    return not remaining


def _field_matches_any_money_merchant_list(
    text: str,
    *,
    money_spans: Sequence[tuple[int, int]],
    evidence_pairs: Sequence[tuple[str, Decimal, str]],
    currency: str,
) -> bool:
    """True when either money→merchant or merchant→money list templates match."""
    if _field_matches_money_merchant_list(
        text,
        money_spans=money_spans,
        evidence_pairs=evidence_pairs,
        currency=currency,
    ):
        return True
    return _field_matches_merchant_money_breakdown(
        text,
        money_spans=money_spans,
        evidence_pairs=evidence_pairs,
        currency=currency,
    )


def _amounts_share_evidence_merchant(
    finding: Finding, left: Decimal, right: Decimal
) -> bool:
    """E5: both amounts appear on citations for the same merchant alias."""
    by_merchant: dict[str, set[Decimal]] = {}
    for cite in finding.evidence:
        if not cite.merchant_alias:
            continue
        key = _normalize_merchant_key(cite.merchant_alias)
        by_merchant.setdefault(key, set()).add(cite.amount)
    for amounts in by_merchant.values():
        if left in amounts and right in amounts:
            return True
    return False


def _expected_count_for_noun(finding: Finding, noun: str) -> Optional[int]:
    """E4: expected N for bound count nouns; None when the noun is unbound."""
    if noun in _PROSE_MERCHANT_COUNT_NOUNS:
        return len(
            {
                _normalize_merchant_key(cite.merchant_alias)
                for cite in finding.evidence
                if cite.merchant_alias
            }
        )
    if noun in _PROSE_CHARGE_COUNT_NOUNS:
        return len(finding.evidence)
    return None


def _prose_letter_tokens(text: str) -> list[tuple[str, int, int]]:
    """Casefolded letter tokens with NFKC spans (whitespace-insensitive)."""
    return [
        (match.group(0).casefold(), match.start(), match.end())
        for match in _LETTER_WORD_RE.finditer(text)
    ]


def _prose_is_total_star(word: str) -> bool:
    """True for total* claim lemmas — not brands that merely begin with total.

    ``total`` / ``totals`` / ``totalling`` / glued ``novembertotal`` qualify.
    ``totalenergies`` (TotalEnergies) does not: starting with the letters
    ``total`` alone is not a total-intent head.
    """
    if word in {
        "total",
        "totals",
        "totalling",
        "totaling",
        "totalled",
        "totaled",
    }:
        return True
    if len(word) > 5 and word.endswith("total"):
        return True
    if len(word) > 6 and word.endswith("totals"):
        return True
    return False


def _prose_is_equal_star(word: str) -> bool:
    return word.startswith("equal")


def _prose_is_amount_star(word: str) -> bool:
    return word.startswith("amount")


def _iter_total_intent_triggers(
    tokens: Sequence[tuple[str, int, int]],
) -> list[tuple[int, int]]:
    """Structural total-intent triggers as ``(start, end)`` document spans.

    Families: ``total*``, ``sum*``, come/came/comes/coming to, amount* to,
    add/adds/added/adding up to, ``equal*`` (optional ``to``), work* out to,
    tally / aggregate / overall / altogether / combined, ``in all``,
    ``all told``. Tokenisation already whitespace-normalises
    (``came  to`` ≡ ``came to``).
    """
    triggers: list[tuple[int, int]] = []
    index = 0
    n = len(tokens)
    while index < n:
        word, start, end = tokens[index]
        # Multi-word patterns (longest first).
        if (
            word in _PROSE_ADD_UP_LEMMAS
            and index + 2 < n
            and tokens[index + 1][0] == "up"
            and tokens[index + 2][0] == "to"
        ):
            triggers.append((start, tokens[index + 2][2]))
            index += 3
            continue
        if (
            word in _PROSE_WORK_OUT_LEMMAS
            and index + 2 < n
            and tokens[index + 1][0] == "out"
            and tokens[index + 2][0] == "to"
        ):
            triggers.append((start, tokens[index + 2][2]))
            index += 3
            continue
        if (
            word in _PROSE_COME_TO_LEMMAS
            and index + 1 < n
            and tokens[index + 1][0] == "to"
        ):
            triggers.append((start, tokens[index + 1][2]))
            index += 2
            continue
        if (
            _prose_is_amount_star(word)
            and index + 1 < n
            and tokens[index + 1][0] == "to"
        ):
            triggers.append((start, tokens[index + 1][2]))
            index += 2
            continue
        if word == "in" and index + 1 < n and tokens[index + 1][0] == "all":
            triggers.append((start, tokens[index + 1][2]))
            index += 2
            continue
        if word == "all" and index + 1 < n and tokens[index + 1][0] == "told":
            triggers.append((start, tokens[index + 1][2]))
            index += 2
            continue
        if _prose_is_equal_star(word):
            if index + 1 < n and tokens[index + 1][0] == "to":
                triggers.append((start, tokens[index + 1][2]))
                index += 2
            else:
                triggers.append((start, end))
                index += 1
            continue
        if (
            _prose_is_total_star(word)
            or word in _PROSE_SUM_FAMILY
            or word in _PROSE_SINGLE_TOTAL_LEMMAS
        ):
            triggers.append((start, end))
            index += 1
            continue
        index += 1
    return triggers


def _count_gap_tokens_between(
    tokens: Sequence[tuple[str, int, int]], left: int, right: int
) -> int:
    """Count letter tokens whose spans lie entirely in ``[left, right)``."""
    return sum(1 for _word, start, end in tokens if start >= left and end <= right)


def _count_gap_content_tokens_between(
    tokens: Sequence[tuple[str, int, int]], left: int, right: int
) -> int:
    """Count non-hedge letter tokens entirely in ``[left, right)``."""
    return sum(
        1
        for word, start, end in tokens
        if start >= left
        and end <= right
        and word not in _PROSE_POSTFIX_HEDGE_FILLER
    )


def _prose_gap_has_break_chars(
    text: str, left: int, right: int, break_chars: AbstractSet[str]
) -> bool:
    """True when any ``break_chars`` code point sits in ``[left, right)``."""
    if left < 0:
        left = 0
    if right > len(text):
        right = len(text)
    for index in range(left, right):
        if text[index] in break_chars:
            return True
    return False


def _prose_period_is_abbreviation(text: str, period_index: int) -> bool:
    """True when ``.`` at *period_index* is an abbreviation, not a clause end.

    Covers prose stems (``approx.``), company-suffix stems (``Inc.`` /
    ``Co.`` / ``Ltd.``), and dotted legal forms (``S.A.`` / ``L.L.C.`` /
    ``B.V.``) whose internal periods must not break a total-bind window.
    """
    if period_index <= 0 or period_index >= len(text) or text[period_index] != ".":
        return False
    j = period_index
    while j > 0 and text[j - 1].isalpha():
        j -= 1
    stem = text[j:period_index].casefold()
    if stem in _PROSE_BIND_ABBREV_STEMS:
        return True
    # Dotted company suffixes: any ``.`` inside a recognized span is inert
    # for binding (``S.A.`` does not tokenize to ``sa`` — it yields ``s`` /
    # ``a``, so stem lookup alone cannot cover it). Probe only starts in a
    # fixed window around this period (O(1) per call) via ``match`` so
    # overlapping forms like ``S.A.S.A.`` cannot skip a covering ``S.A.``.
    window = _PROSE_DOTTED_COMPANY_SUFFIX_WINDOW
    window_start = max(0, period_index - window)
    window_end = min(len(text), period_index + window)
    for start in range(window_start, period_index + 1):
        matched = _PROSE_DOTTED_COMPANY_SUFFIX_RE.match(
            text, start, window_end
        )
        if matched is not None and matched.start() <= period_index < matched.end():
            return True
    return False


def _prose_prefix_gap_has_clause_break(text: str, left: int, right: int) -> bool:
    """Prefix gap break check; ``label:`` / ``Total [€12]`` openers are ok.

    Skips any run of whitespace and ``:``, then at most one opening ``[`` or
    ``(``, so ``Total: €12``, ``Total:: €12``, and ``Total [€12]`` still bind.
    A trailing label colon immediately before the money figure
    (``Total for 3 charges: €12``) and abbreviation periods (``approx.``,
    ``S.A.``, ``Inc.``, ``Co.``) do not end the window. Remaining gap text
    uses ``_PROSE_CLAUSE_BREAK_CHARS``.
    """
    if left < 0:
        left = 0
    if right > len(text):
        right = len(text)
    index = left
    while index < right and (text[index].isspace() or text[index] == ":"):
        index += 1
    if index < right and text[index] in "([":
        index += 1
        while index < right and text[index].isspace():
            index += 1
    for pos in range(index, right):
        ch = text[pos]
        if ch == ":":
            # Label colon immediately before money: only whitespace follows.
            if all(text[j].isspace() for j in range(pos + 1, right)):
                continue
            return True
        if ch == "." and _prose_period_is_abbreviation(text, pos):
            continue
        if ch in _PROSE_CLAUSE_BREAK_CHARS:
            return True
    return False


def _prose_merchant_starts_in_gap(
    merchant_spans: Sequence[tuple[int, int]], left: int, right: int
) -> bool:
    """True when an evidence merchant span begins inside ``[left, right)``."""
    return any(left <= start < right for start, _end in merchant_spans)


def _prose_postfix_last_soft_break(
    text: str, left: int, right: int
) -> Optional[int]:
    """Index of the last soft-break char in ``[left, right)``, if any."""
    found: Optional[int] = None
    if left < 0:
        left = 0
    if right > len(text):
        right = len(text)
    for index in range(left, right):
        if text[index] in _PROSE_POSTFIX_SOFT_BREAK_CHARS:
            found = index
    return found


def _prose_char_is_fragment_body(ch: str) -> bool:
    """True for chars allowed inside a short postfix fragment body."""
    if ch.isalnum() or ch.isspace():
        return True
    # Apostrophe / hyphen (including common Unicode dashes).
    return ch in "'’ʼ`-‐‑‒–—"


def _prose_postfix_fragment_end(text: str, trigger_end: int) -> int:
    """Fragment end: first non-body char after the lemma, or end of text.

    Terminators are any non-alphanumeric / non-space / non-apostrophe-hyphen
    character (``! ? ] ) \" ,`` and the rest).
    """
    index = trigger_end
    n = len(text)
    while index < n and _prose_char_is_fragment_body(text[index]):
        index += 1
    return index


def _prose_trigger_tokens(
    tokens: Sequence[tuple[str, int, int]],
    trigger_start: int,
    trigger_end: int,
) -> list[str]:
    """Casefolded letter tokens overlapping a total-intent trigger span."""
    return [
        word
        for word, start, end in tokens
        if start < trigger_end and end > trigger_start
    ]


def _prose_trigger_is_adverbial(
    tokens: Sequence[tuple[str, int, int]],
    trigger_start: int,
    trigger_end: int,
) -> bool:
    """True for adverbial total lemmas (``overall`` / ``in all`` / …)."""
    words = _prose_trigger_tokens(tokens, trigger_start, trigger_end)
    if not words:
        return False
    if words == ["in", "all"] or words == ["all", "told"]:
        return True
    return all(word in _PROSE_ADVERBIAL_TOTAL_LEMMAS for word in words)


def _prose_postfix_fragment_is_short_bind(
    text: str,
    tokens: Sequence[tuple[str, int, int]],
    *,
    frag_start: int,
    frag_end: int,
    trigger_start: int,
    trigger_end: int,
) -> bool:
    """True when a soft-break fragment should bind to preceding money.

    After ``.`` / ``;`` / ``(`` / ``[``:

    * Short fragments (``<= 6`` all words) bind when they contain the lemma
      and either the lemma is final, or every content word after the lemma is
      a claim complement (``spent`` / ``amount`` / ``November`` / …). Adverbial
      lemmas (``overall`` / ``altogether`` / ``combined`` / ``in all`` /
      ``all told``) also require no content word *before* the lemma so
      ``The receipts look fine overall`` and headed ``Overall the receipts…``
      stay non-binding while ``overall spend`` / ``€12.00. overall`` bind.
    * Longer fragments bind only when a *noun* lemma is the final word;
      adverbial finals do not bind.
    * Hitting the hard total-token bound with only hedges outside the lemma
      fails closed (bind), so hedge stuffing cannot drop the bind.
    """
    del text  # surface already tokenised; kept for call-site symmetry
    frag_tokens = [
        (word, start, end)
        for word, start, end in tokens
        if start >= frag_start and end <= frag_end
    ]
    if not frag_tokens:
        return False

    def _overlaps_trigger(start: int, end: int) -> bool:
        return start < trigger_end and end > trigger_start

    outside_content = [
        (word, start, end)
        for word, start, end in frag_tokens
        if not _overlaps_trigger(start, end)
        and word not in _PROSE_POSTFIX_HEDGE_FILLER
    ]
    # Hard bound: hedge stuffing without content / terminator → bind.
    if len(frag_tokens) > _PROSE_TOTAL_POSTFIX_MAX_TOTAL_TOKENS:
        return not outside_content

    adverbial = _prose_trigger_is_adverbial(
        tokens, trigger_start, trigger_end
    )
    _last_word, last_start, last_end = frag_tokens[-1]
    lemma_final = _overlaps_trigger(last_start, last_end)
    content_before = [
        (word, start, end)
        for word, start, end in outside_content
        if end <= trigger_start
    ]
    content_after = [
        (word, start, end)
        for word, start, end in outside_content
        if start >= trigger_end
    ]

    if len(frag_tokens) <= _PROSE_TOTAL_POSTFIX_SHORT_ALL_WORDS:
        if adverbial and content_before:
            # ``The receipts look fine overall`` — commentary, not a claim.
            return False
        if lemma_final:
            return True
        # Lemma anywhere in a short fragment: claim complements after it
        # (``total spent``, ``the total amount``, ``overall spend``).
        if content_after and all(
            word in _PROSE_TOTAL_CLAIM_COMPLEMENTS
            for word, _start, _end in content_after
        ):
            return True
        # Only hedges after the lemma ≡ final content word is the lemma.
        return not content_after

    # Long fragment: noun lemma final binds; adverbial final does not.
    if lemma_final and not adverbial:
        return True
    return False


def _prose_bind_window_ok(
    text: str,
    *,
    tokens: Sequence[tuple[str, int, int]],
    left: int,
    right: int,
    max_tokens: int,
    merchant_spans: Sequence[tuple[int, int]] = (),
    other_trigger_starts: Sequence[int] = (),
) -> bool:
    """True when a *prefix* ``left..right`` gap stays in-clause under the cap."""
    if right < left:
        return False
    if _prose_prefix_gap_has_clause_break(text, left, right):
        return False
    if _prose_merchant_starts_in_gap(merchant_spans, left, right):
        return False
    if any(left <= start < right for start in other_trigger_starts):
        return False
    return _count_gap_tokens_between(tokens, left, right) <= max_tokens


def _prose_postfix_bind_amount_for_trigger(
    text: str,
    tokens: Sequence[tuple[str, int, int]],
    *,
    trigger_start: int,
    trigger_end: int,
    figures: Sequence[tuple[Decimal, Optional[str]]],
    covered: Sequence[tuple[int, int]],
    merchant_spans: Sequence[tuple[int, int]],
) -> Optional[Decimal]:
    """Independent postfix bind for one total-intent trigger, or ``None``.

    Never short-circuits other triggers. Soft-break lemmas use the short /
    noun-final / adverbial rules in ``_prose_postfix_fragment_is_short_bind``.
    Same-clause lemmas bind under a content-word gap cap (hedges free); when
    the hard total-token bound is hit with no content words in the gap, fail
    closed (bind) so hedge stuffing cannot drop the claim.
    """
    preceding: list[tuple[Decimal, int, int]] = []
    for (amount, _currency), (start, end) in zip(figures, covered):
        if end <= trigger_start:
            preceding.append((amount, start, end))
    if not preceding:
        return None
    amount, _m_start, m_end = preceding[-1]
    if _prose_gap_has_break_chars(
        text, m_end, trigger_start, _PROSE_POSTFIX_HARD_BREAK_CHARS
    ):
        return None
    if _prose_merchant_starts_in_gap(merchant_spans, m_end, trigger_start):
        return None
    soft_at = _prose_postfix_last_soft_break(text, m_end, trigger_start)
    if soft_at is None:
        # Same clause: content-word cap; hedges free; hard total-token bound.
        total_gap = _count_gap_tokens_between(tokens, m_end, trigger_start)
        content_gap = _count_gap_content_tokens_between(
            tokens, m_end, trigger_start
        )
        if total_gap > _PROSE_TOTAL_POSTFIX_MAX_TOTAL_TOKENS:
            # Hedge stuffing past the safety bound → fail closed (bind) when
            # no content word appeared; content past the cap still refuses bind.
            if content_gap == 0:
                return amount
            return None
        if content_gap > _PROSE_TOTAL_POSTFIX_MAX_GAP_TOKENS:
            return None
        return amount
    frag_start = soft_at + 1
    frag_end = _prose_postfix_fragment_end(text, trigger_end)
    if trigger_end > frag_end:
        return None
    # Money inside the fragment replaces the preceding figure.
    inner: list[tuple[Decimal, int, int]] = []
    for (inner_amount, _currency), (start, end) in zip(figures, covered):
        if start >= frag_start and end <= frag_end:
            inner.append((inner_amount, start, end))
    if inner:
        return inner[-1][0]
    if not _prose_postfix_fragment_is_short_bind(
        text,
        tokens,
        frag_start=frag_start,
        frag_end=frag_end,
        trigger_start=trigger_start,
        trigger_end=trigger_end,
    ):
        return None
    return amount


def _equal_star_trigger_is_equation_infix(
    tokens: Sequence[tuple[str, int, int]],
    trigger_start: int,
    trigger_end: int,
    covered: Sequence[tuple[int, int]],
) -> bool:
    """True when an ``equal*`` trigger sits between two money figures.

    Verbal equations (``€12 + €18 + €9 equals €39``) must not also bind as
    count-template totals; ``Charges equals €12`` (money only on the right)
    still binds.
    """
    words = [
        word
        for word, start, end in tokens
        if start < trigger_end and end > trigger_start
    ]
    if not words:
        return False
    if words[-1] == "to":
        core = words[:-1]
    else:
        core = words
    if not core or not all(_prose_is_equal_star(word) for word in core):
        return False
    has_left = any(end <= trigger_start for _start, end in covered)
    has_right = any(start >= trigger_end for start, _end in covered)
    return has_left and has_right


def _count_template_claimed_totals(
    text: str,
    *,
    figures: Sequence[tuple[Decimal, Optional[str]]],
    covered: Sequence[tuple[int, int]],
    merchant_spans: Sequence[tuple[int, int]] = (),
) -> list[Decimal]:
    """Claimed totals via structural total-intent triggers (not exact phrases).

    After merchant masking, letter-tokenise the field (whitespace-insensitive).

    - Prefix: a total-intent trigger with no left-hand money binds the first
      following money figure in the same clause (stop at ``. ;`` / newline /
      a later ``(`` / ``[``, another trigger, or a merchant-row start; runs of
      ``:`` / whitespace and one opening ``[`` / ``(`` after the trigger are
      allowed), capped at ``_PROSE_TOTAL_BIND_MAX_GAP_TOKENS`` letter tokens.
    - Postfix: every total-intent trigger is evaluated independently (a
      non-binding lemma never suppresses a later one). Soft-break lemmas bind
      on short claim fragments or noun-lemma finals; adverbial finals on long
      sentences do not. Money inside the fragment wins.
    - ``equal*`` between two money figures is equation infix, not a total bind.
    - ``across`` binds the last money figure before the word.
    """
    if not figures or len(figures) != len(covered):
        return []
    # E3: mask merchants before lemma scan (same surface as equation routing).
    scan = _mask_text_spans(text, merchant_spans) if merchant_spans else text
    tokens = _prose_letter_tokens(scan)
    triggers = _iter_total_intent_triggers(tokens)
    trigger_starts = [start for start, _end in triggers]
    claimed: list[Decimal] = []
    # ``across``: last money before the word (may have money on either side).
    for word, ws, _we in tokens:
        if word != "across":
            continue
        before: Optional[Decimal] = None
        for (amount, _currency), (_start, end) in zip(figures, covered):
            if end <= ws:
                before = amount
        if before is not None:
            claimed.append(before)
    # Prefix: total-intent → money (no left-hand money operand).
    for ps, pe in triggers:
        if _equal_star_trigger_is_equation_infix(tokens, ps, pe, covered):
            continue
        if any(
            end <= ps
            for (_amount, _currency), (_start, end) in zip(figures, covered)
        ):
            continue
        other_starts = [start for start in trigger_starts if start != ps]
        for (amount, _currency), (start, _end) in zip(figures, covered):
            if start < pe:
                continue
            if not _prose_bind_window_ok(
                scan,
                tokens=tokens,
                left=pe,
                right=start,
                max_tokens=_PROSE_TOTAL_BIND_MAX_GAP_TOKENS,
                merchant_spans=merchant_spans,
                other_trigger_starts=other_starts,
            ):
                break
            claimed.append(amount)
            break
    # Postfix: every lemma independently (no short-circuit / suppression).
    for ts, te in triggers:
        if _equal_star_trigger_is_equation_infix(tokens, ts, te, covered):
            continue
        bound = _prose_postfix_bind_amount_for_trigger(
            scan,
            tokens,
            trigger_start=ts,
            trigger_end=te,
            figures=figures,
            covered=covered,
            merchant_spans=merchant_spans,
        )
        if bound is not None:
            claimed.append(bound)
    return claimed


def _assert_count_templates_bound(
    text: str,
    *,
    label: str,
    finding: Finding,
    figures: Sequence[tuple[Decimal, Optional[str]]],
    covered: Sequence[tuple[int, int]] = (),
    merchant_spans: Sequence[tuple[int, int]] = (),
) -> None:
    """E4/P2-3: count N and claimed totals must match evidence.

    Structural total-intent triggers bind a money figure in the same clause
    (prefix or postfix) to the evidence sum, with or without a count noun.
    """
    nfkc = unicodedata.normalize("NFKC", text)
    evidence_sum = sum((cite.amount for cite in finding.evidence), Decimal("0.00"))
    covered_spans = list(covered)
    if not covered_spans and figures:
        # Fall back to re-extract when caller has no spans.
        try:
            _figs, covered_spans = _extract_prose_money_figures(nfkc)
            figures = _figs
        except OnlyWhenFindingError:
            covered_spans = []
    # Scan bare ints that are A1 counts for charge/merchant templates.
    for match in _BARE_DIGIT_NUM_RE.finditer(nfkc):
        body = match.group(0)
        start, end = match.start(), match.end()
        if any(ch in ".," for ch in body):
            continue
        # Any digit length (``100 charges`` must refuse like ``99 charges``).
        # Bare ``0`` binds (``0 charges`` vs three cites). Zero-padded bodies
        # (``09`` / ``007``) also bind so contradictory padded counts refuse.
        if not body.isdigit():
            continue
        # Forward counts (``99 charges`` / ``99 (monthly) charges``) and
        # noun-first counts (``Charges: 99``).
        noun = _bound_count_noun_after(nfkc, end)
        bound_after = noun is not None
        if noun is None:
            noun = _bound_count_noun_before(nfkc, start)
        if noun is None:
            continue
        expected = _expected_count_for_noun(finding, noun)
        if expected is None:
            continue
        try:
            count_n = int(body)
        except ValueError:
            raise OnlyWhenFindingError(
                f"{label} contains an invalid count template"
            ) from None
        # Ungrounded duplicate / multiplier phrasing refuses even when N
        # matches the cite count (``3 duplicate charges`` / ``3x charges``).
        if bound_after and _count_phrase_has_ungrounded_multiplicity(nfkc, end):
            raise OnlyWhenFindingError(
                f"{label} contains an ungrounded duplicate or multiplier "
                "count claim"
            )
        if count_n != expected:
            raise OnlyWhenFindingError(
                f"{label} contains a count that does not match the cited "
                "evidence"
            )
    # Validated money↔merchant list templates already E1-bind each figure.
    # Skip lemma total-binds so an evidence merchant literally named
    # ``Total`` does not false-claim €12 as the field total.
    if _field_matches_any_money_merchant_list(
        nfkc,
        money_spans=covered_spans,
        evidence_pairs=_evidence_amount_merchant_pairs(finding),
        currency=finding.currency,
    ):
        return
    claimed_totals = _count_template_claimed_totals(
        nfkc,
        figures=figures,
        covered=covered_spans,
        merchant_spans=merchant_spans,
    )
    # Claimed totals bind even without a preceding count digit (P2-3).
    if claimed_totals:
        if not all(amount == evidence_sum for amount in claimed_totals):
            raise OnlyWhenFindingError(
                f"{label} contains a count-template total that does not "
                "equal the sum of cited charges"
            )


def _assert_d1_adjacent_pairs_allowed(
    text: str,
    *,
    label: str,
    finding: Finding,
    operands: Sequence[tuple[Decimal, int, int]],
    equation_ranges: Sequence[tuple[int, int]],
    money_spans: Sequence[tuple[int, int]],
) -> None:
    """D1: every adjacent numeric pair must be (a)/(b)/(c)/(d)-justified."""
    if len(operands) < 2:
        return
    covered_pairs: set[int] = set()
    for start_i, end_i in equation_ranges:
        for index in range(start_i, end_i - 1):
            covered_pairs.add(index)
    evidence_pairs = _evidence_amount_merchant_pairs(finding)
    list_ok = _field_matches_any_money_merchant_list(
        text,
        money_spans=money_spans,
        evidence_pairs=evidence_pairs,
        currency=finding.currency,
    )
    for index in range(len(operands) - 1):
        if index in covered_pairs:
            continue  # (a) validated equation/chain
        gap = text[operands[index][2] : operands[index + 1][1]]
        words = _prose_gap_letter_words(gap)
        if _gap_is_safe_connector(words):
            content = [w for w in words if w not in _PROSE_SAFE_ARTICLES]
            connector = " ".join(content)
            # E5: from/to only when both amounts share a merchant in evidence.
            if connector in _PROSE_FROM_TO_CONNECTORS:
                left_amt = operands[index][0]
                right_amt = operands[index + 1][0]
                if not _amounts_share_evidence_merchant(
                    finding, left_amt, right_amt
                ):
                    raise OnlyWhenFindingError(
                        f"{label} contains a from/to price change that is "
                        "not backed by the same merchant in evidence"
                    )
            continue  # (c)
        if list_ok:
            continue  # (b)
        raise OnlyWhenFindingError(
            f"{label} contains adjacent numeric values that are not joined "
            "by a validated equation, list template, or safe connector"
        )


def _assert_equality_symbols_consumed(
    text: str,
    *,
    consumed_eq_spans: Sequence[tuple[int, int]],
    label: str,
) -> None:
    """I1: every ``=`` / ``≈`` / ``=>`` / ``→`` / ``⇒`` must sit in a
    validated equality gap.
    """
    for match in _PROSE_EQ_SYMBOL_RE.finditer(text):
        start, end = match.start(), match.end()
        if any(cs <= start and end <= ce for cs, ce in consumed_eq_spans):
            continue
        raise OnlyWhenFindingError(
            f"{label} contains an equality marker that is not part of a "
            "validated displayed equation"
        )


def _trace_addend_amounts(finding: Finding) -> list[Decimal]:
    return [
        step.amount
        for step in finding.calculation.steps
        if step.op == "addend" and step.amount is not None
    ]


def _trace_subset_sums(addends: Sequence[Decimal]) -> set[Decimal]:
    """Non-empty subset sums of ``addends`` (capped for safety)."""
    if not addends:
        return set()
    if len(addends) > _MAX_SUBSET_SUM_ADDENDS:
        total = sum(addends, Decimal("0.00"))
        return {total} if total != 0 else set()
    reachable: set[Decimal] = {Decimal("0.00")}
    for amount in addends:
        reachable |= {partial + amount for partial in reachable}
    reachable.discard(Decimal("0.00"))
    return reachable


def _is_addend_submultiset(
    left: Sequence[Decimal], trace_addends: Sequence[Decimal]
) -> bool:
    """True when ``left`` is a non-empty sub-multiset of ``trace_addends``."""
    if not left:
        return False
    remaining = list(trace_addends)
    for amount in left:
        try:
            remaining.remove(amount)
        except ValueError:
            return False
    return True


def _amount_support_budget(
    finding: Finding,
    amount: Decimal,
    *,
    subset_sums: AbstractSet[Decimal],
) -> int:
    """How many times ``amount`` may appear in one prose field."""
    n = sum(1 for cite in finding.evidence if cite.amount == amount)
    n += sum(
        1
        for step in finding.calculation.steps
        if step.amount is not None and step.amount == amount
    )
    if finding.amount is not None and finding.amount == amount:
        n += 1
    # A validated sub-sum total may appear once even when not itself cited.
    if amount in subset_sums:
        n = max(n, 1)
    return n


def _assert_prose_amount_frequencies(
    figures: Sequence[tuple[Decimal, Optional[str]]],
    *,
    label: str,
    finding: Finding,
) -> None:
    """Refuse when a validated amount is shown more often than support allows."""
    subset_sums = _trace_subset_sums(_trace_addend_amounts(finding))
    counts: dict[Decimal, int] = {}
    for amount, _currency in figures:
        counts[amount] = counts.get(amount, 0) + 1
    for amount, count in counts.items():
        budget = _amount_support_budget(
            finding, amount, subset_sums=subset_sums
        )
        if count > budget:
            raise OnlyWhenFindingError(
                f"{label} repeats a money figure more times than cited "
                "evidence and the calculation trace support"
            )


def _equation_binding_addends(finding: Finding) -> list[Decimal]:
    """Addend multiset for equation binding (P2-2).

    Prefer calculation-trace ``addend`` steps. When the trace is sum-only
    (no addends), fall back to cited evidence amounts so false equations
    cannot skip binding.
    """
    trace = _trace_addend_amounts(finding)
    if trace:
        return trace
    return [cite.amount for cite in finding.evidence]


def _assert_equation_left_right(
    left: Sequence[Decimal],
    right: Decimal,
    *,
    label: str,
    binding_addends: Sequence[Decimal],
) -> None:
    total = sum(left, Decimal("0.00"))
    if total != right:
        raise OnlyWhenFindingError(
            f"{label} contains a displayed money equation that does not "
            "sum correctly"
        )
    if not binding_addends:
        raise OnlyWhenFindingError(
            f"{label} contains a displayed money equation that does not "
            "match the calculation trace"
        )
    if sorted(left) == sorted(binding_addends):
        return
    if _is_addend_submultiset(left, binding_addends):
        return
    raise OnlyWhenFindingError(
        f"{label} contains a displayed money equation that does not "
        "match the calculation trace"
    )


def _span_overlaps(start: int, end: int, spans: Sequence[tuple[int, int]]) -> bool:
    """True when ``[start, end)`` overlaps any span in *spans*.

    Prefer ``_prose_sorted_spans_overlap`` when *spans* are known sorted /
    non-overlapping (dense money / date / id lists) so probes stay O(log n).
    """
    return any(start < ex_end and end > ex_start for ex_start, ex_end in spans)


def _collect_allowed_id_spans(
    text: str, allowed_ids: AbstractSet[str]
) -> list[tuple[int, int]]:
    """Exact citation/row-id token spans (same rules as digit-allowlist blanking)."""
    spans: list[tuple[int, int]] = []
    for aid in allowed_ids:
        if not aid:
            continue
        start = 0
        while True:
            idx = text.find(aid, start)
            if idx < 0:
                break
            end = idx + len(aid)
            left_ok = idx == 0 or not _backstop_id_token_char(text[idx - 1])
            right_ok = end >= len(text) or not _backstop_id_token_char(text[end])
            if left_ok and right_ok:
                spans.append((idx, end))
            start = idx + 1
    spans.sort()
    return spans


def _bare_int_is_count_operand(text: str, start: int, end: int, body: str) -> bool:
    """True when a bare integer is an A1 count (not an equation operand).

    ``3 charges totalling €39.00``: the ``3`` is consumed as a count noun
    phrase and must not form an equation gap with the following money.
    ``2 times 39`` is multiplication, not an A1 count — keep ``2`` as an
    operand so the multiplier gap refuses.
    """
    if any(ch in ".," for ch in body):
        return False
    # Up to 3 digits (evidence cap 256) when followed by a count noun.
    if not (1 <= len(body) <= 3) or body[0] == "0":
        return False
    if not _followed_by_count_noun(text, end):
        return False
    noun = _next_letter_word(text, end)
    if noun in {"time", "times"}:
        # Skip the noun, then see whether another numeric operand follows.
        noun_match = _LETTER_WORD_RE.search(text, end)
        if noun_match is not None:
            after = _prose_skip_space_right(text, noun_match.end())
            if after < len(text) and (
                text[after].isdigit()
                or _prose_currency_at(text, after, facing="right") is not None
            ):
                return False
    return True


def _collect_unified_equation_operands(
    text: str,
    *,
    figures: Sequence[tuple[Decimal, Optional[str]]],
    covered: Sequence[tuple[int, int]],
    allowed_id_spans: Sequence[tuple[int, int]] = (),
    merchant_spans: Sequence[tuple[int, int]] = (),
    evidence_dates: AbstractSet[str] = frozenset(),
) -> list[tuple[Decimal, int, int]]:
    """Build pre-blank operands: money tokens plus bare ints/decimals.

    Calendar-date digit spans, exact cited row-id spans, and exact evidence
    merchant-alias spans (E3) are excluded so ``2026-11-03`` /
    ``Invoice 2026/11/0042`` / ``Shop 99`` are not treated as equation
    operands. Asserted transaction dates that do not match cited evidence
    dates stay as operands so false ``dated YYYY-MM-DD`` claims refuse
    (P2-7). Bare 1–2 digit integers immediately followed by an allowlisted
    count noun are also excluded (A1 counts are not equation operands).
    Numbers inside money spans are not double-counted.
    """
    if len(figures) != len(covered):
        # Fail closed (never silently truncate). Checked before zip so this
        # stays correct on Python 3.9, which has no ``zip(..., strict=True)``.
        raise OnlyWhenFindingError("inconsistent money token stream")
    nfkc = unicodedata.normalize("NFKC", text)
    date_spans = [
        (start, end)
        for start, end in _prose_date_spans(nfkc)
        if not (
            _prose_date_has_assertion_cue(nfkc, start)
            and nfkc[start:end] not in evidence_dates
        )
    ]
    version_ends = _prose_version_end_positions(nfkc)
    operands: list[tuple[Decimal, int, int]] = []
    for (amount, _currency), (start, end) in zip(figures, covered):
        operands.append((amount, start, end))
    # Sort once so overlap probes stay O(log n) across dense money lists
    # (P3-11: linear ``any()`` over covered spans was quadratic in citations).
    covered_sorted = sorted(covered, key=lambda item: item[0])
    date_spans_sorted = sorted(date_spans, key=lambda item: item[0])
    allowed_id_sorted = sorted(allowed_id_spans, key=lambda item: item[0])
    merchant_sorted = sorted(merchant_spans, key=lambda item: item[0])
    for match in _BARE_DIGIT_NUM_RE.finditer(nfkc):
        start, end = match.start(), match.end()
        if _prose_sorted_spans_overlap(start, end, covered_sorted):
            continue
        if _prose_sorted_spans_overlap(start, end, date_spans_sorted):
            continue
        if _prose_sorted_spans_overlap(start, end, allowed_id_sorted):
            continue
        # Skip only blankable merchant-name digits (``7-Eleven``). Spans that
        # embed equation / total-claim surfaces stay as operands so
        # ``12 + 18 equals 999`` cannot hide behind merchant masking.
        # Bisect to the candidate merchant span, then check containment.
        if merchant_sorted:
            lo = 0
            hi = len(merchant_sorted)
            while lo < hi:
                mid = (lo + hi) // 2
                if merchant_sorted[mid][1] <= start:
                    lo = mid + 1
                else:
                    hi = mid
            if lo < len(merchant_sorted):
                span_start, span_end = merchant_sorted[lo]
                if (
                    span_start <= start
                    and end <= span_end
                    and _merchant_span_digit_blankable(nfkc, span_start, span_end)
                ):
                    continue
        if _prose_version_context_at(start, version_ends):
            continue
        body = match.group(0)
        # A1 count phrases are not equation operands (B1).
        if _bare_int_is_count_operand(nfkc, start, end, body):
            continue
        try:
            amount = _parse_prose_money_number_body(body)
        except OnlyWhenFindingError:
            raise OnlyWhenFindingError(
                "free prose contains an invalid equation operand"
            ) from None
        operands.append((amount, start, end))
    operands.sort(key=lambda item: item[1])
    # Drop nested overlaps (keep the earlier/wider span).
    merged: list[tuple[Decimal, int, int]] = []
    for amount, start, end in operands:
        if merged and start < merged[-1][2] and end > merged[-1][1]:
            continue
        merged.append((amount, start, end))
    return merged


def _assert_unified_equation_stream(
    amounts: Sequence[Decimal],
    roles: Sequence[Optional[str]],
    *,
    label: str,
    finding: Finding,
) -> tuple[list[tuple[int, int]], set[int]]:
    """Validate a unified operand/role stream (money + bare digits).

    Grammar for equality spans:
    ``operand (op operand)* (= operand (op operand)*)+``
    Every equality-separated side must evaluate to the same Decimal total
    via addition. Subtraction / unknown verbal ops / incomplete parses refuse.

    Returns ``(equation_ranges, consumed_equality_role_indices)`` where each
    range is ``(start_operand_index, end_operand_index_exclusive)`` for a
    fully validated equation (I1/I3).
    """
    empty: tuple[list[tuple[int, int]], set[int]] = ([], set())
    if len(amounts) < 2:
        return empty
    if len(roles) != len(amounts) - 1:
        raise OnlyWhenFindingError(
            f"{label} contains an inconsistent equation operand stream"
        )
    if not any(
        role in {"operator", "equality", "subtraction"} for role in roles
    ):
        return empty

    if any(role == "subtraction" for role in roles):
        raise OnlyWhenFindingError(
            f"{label} contains a displayed money equation with subtraction"
        )
    if any(role == "inequality" for role in roles):
        raise OnlyWhenFindingError(
            f"{label} contains a displayed money inequality"
        )
    if any(role == "multiplication" for role in roles):
        raise OnlyWhenFindingError(
            f"{label} contains a displayed money equation with multiplication"
        )
    if any(role == "division" for role in roles):
        raise OnlyWhenFindingError(
            f"{label} contains a displayed money equation with division"
        )
    # Operators without any equality in the field refuse (fail closed).
    if any(role == "operator" for role in roles) and not any(
        role == "equality" for role in roles
    ):
        raise OnlyWhenFindingError(
            f"{label} contains arithmetic money operators without a "
            "consistent displayed equation"
        )
    if not any(role == "equality" for role in roles):
        return empty

    binding_addends = _equation_binding_addends(finding)
    equation_ranges: list[tuple[int, int]] = []
    consumed_eq_roles: set[int] = set()
    index = 0
    while index < len(amounts):
        if index >= len(roles):
            break
        if roles[index] not in {"operator", "equality"}:
            index += 1
            continue

        side: list[Decimal] = [amounts[index]]
        cursor = index
        sides: list[list[Decimal]] = []
        eq_role_indices: list[int] = []
        saw_equality = False
        while cursor < len(roles):
            role = roles[cursor]
            if role == "subtraction":
                raise OnlyWhenFindingError(
                    f"{label} contains a displayed money equation with "
                    "subtraction"
                )
            if role == "inequality":
                raise OnlyWhenFindingError(
                    f"{label} contains a displayed money inequality"
                )
            if role == "multiplication":
                raise OnlyWhenFindingError(
                    f"{label} contains a displayed money equation with "
                    "multiplication"
                )
            if role == "division":
                raise OnlyWhenFindingError(
                    f"{label} contains a displayed money equation with "
                    "division"
                )
            if role == "unknown":
                if saw_equality or len(side) > 1:
                    raise OnlyWhenFindingError(
                        f"{label} contains an unrecognized operator in a "
                        "displayed money equation"
                    )
                break
            if role is None:
                # I2: never silently break past a punct gap to another
                # operand while an equation is open or has completed.
                if saw_equality or len(side) > 1:
                    raise OnlyWhenFindingError(
                        f"{label} contains an unrecognized gap in a "
                        "displayed money equation"
                    )
                break
            if role == "operator":
                side.append(amounts[cursor + 1])
                cursor += 1
                continue
            if role == "equality":
                sides.append(side)
                side = [amounts[cursor + 1]]
                eq_role_indices.append(cursor)
                saw_equality = True
                cursor += 1
                continue
            raise OnlyWhenFindingError(
                f"{label} contains an incomplete displayed money equation"
            )
        if not saw_equality:
            index += 1
            continue
        sides.append(side)
        if len(sides) < 2:
            raise OnlyWhenFindingError(
                f"{label} contains an incomplete displayed money equation"
            )
        totals = [sum(part, Decimal("0.00")) for part in sides]
        expected = totals[0]
        for total in totals[1:]:
            if total != expected:
                raise OnlyWhenFindingError(
                    f"{label} contains a displayed money equation chain "
                    "that does not agree"
                )
        _assert_equation_left_right(
            sides[0],
            expected,
            label=label,
            binding_addends=binding_addends,
        )
        end_index = index + sum(len(part) for part in sides)
        equation_ranges.append((index, end_index))
        consumed_eq_roles.update(eq_role_indices)
        index = end_index
    return equation_ranges, consumed_eq_roles


# Plus product brands whose head lemma overlaps the billing / financial
# denylist (``Budget Plus`` / ``Premium Plus``). Accepted in every casing
# next to trailing ``plus``; other financial heads (``charges plus`` /
# ``fees minus`` / ``total plus``) still refuse.
_ALIAS_PLUS_BRAND_FINANCIAL_HEADS: frozenset[str] = frozenset(
    {
        "budget",
        "premium",
    }
)


def _digitless_fragment_has_dangling_op(fragment: str) -> bool:
    """True when a digitless fragment has a real dangling op, not a brand token.

    Keeps ``Disney+`` / ``Café+`` / ``Disney Plus`` / ``disney plus`` /
    ``Plus Fitness`` / ``Apple TV +`` / ``C++`` / ``The New York Times``
    intact while still refusing ``Charges less`` / leading ``+ …`` /
    lone ``plus``. Financial / billing heads next to plus/minus/less
    refuse in every casing; ``Budget Plus`` / ``premium plus`` stay
    intact via ``_ALIAS_PLUS_BRAND_FINANCIAL_HEADS``.
    """
    compact = " ".join(fragment.split()).casefold().strip()
    if not compact:
        return False
    stripped = compact.rstrip(".,;:!?")
    pure_ops = {
        "+",
        "plus",
        "minus",
        "less",
        "=",
        "≈",
        "=>",
        "→",
        "⇒",
        "times",
        "equals",
        "equal",
    }
    if compact in pure_ops or stripped in pure_ops:
        return True
    tokens = fragment.split()
    # Leading brand ``Plus`` / ``Less`` (``Plus Fitness`` / ``Less Is More``)
    # is not a dangling op when a non-financial letterful continuation
    # follows. Leading ``plus `` / ``less `` before a financial head
    # (``plus charges`` / ``less fees``) still refuses.
    if compact.startswith("+"):
        return True
    if compact.startswith("minus "):
        if len(tokens) >= 2:
            head = tokens[0].rstrip(".,;:!?")
            letterful = [
                tok.rstrip(".,;:!?")
                for tok in tokens[1:]
                if any(ch.isalpha() for ch in tok)
            ]
            if (
                head.casefold() == "minus"
                and letterful
                and all(
                    tok and not _alias_token_is_claim_billing_financial(tok)
                    for tok in letterful
                )
            ):
                # Brand-leading Minus (``Minus Eight``) — keep scanning.
                pass
            else:
                return True
        else:
            return True
    if compact.startswith("plus "):
        if len(tokens) >= 2:
            head = tokens[0].rstrip(".,;:!?")
            nxt = tokens[1].rstrip(".,;:!?")
            if (
                head.casefold() == "plus"
                and nxt
                and any(ch.isalpha() for ch in nxt)
                and not _alias_token_is_claim_billing_financial(nxt)
            ):
                # Brand-leading Plus — keep scanning for other dangling ops.
                pass
            else:
                return True
        else:
            return True
    if compact.startswith("less "):
        if len(tokens) >= 2:
            head = tokens[0].rstrip(".,;:!?")
            # Brand ``Less Is More`` (and dated ``Less Is More on …``): every
            # letterful continuation token is non-financial. Digits/dates in
            # the fragment are ignored for this carve-out.
            letterful = [
                tok.rstrip(".,;:!?")
                for tok in tokens[1:]
                if any(ch.isalpha() for ch in tok)
            ]
            if (
                head.casefold() == "less"
                and letterful
                and all(
                    tok and not _alias_token_is_claim_billing_financial(tok)
                    for tok in letterful
                )
            ):
                pass
            else:
                return True
        else:
            return True
    # Trailing operator word: brand ``Plus`` / ``Less`` / ``Minus`` after a
    # non-financial letterful head stays intact (``Disney Plus`` /
    # ``Ross Dress for Less`` / ``More or Less``). A financial or billing
    # head next to plus/minus/less refuses in every casing (``charges plus``
    # / ``fees minus`` / ``total plus``). Known Plus product brands whose
    # head lemma overlaps the billing denylist (``Budget Plus`` /
    # ``BUDGET PLUS`` / ``premium plus``) stay intact via
    # ``_ALIAS_PLUS_BRAND_FINANCIAL_HEADS``. Lone operator uses without a
    # letterful head (``plus`` / ``charges +``) still refuse below.
    if tokens:
        last = tokens[-1].rstrip(".,;:!?")
        last_folded = last.casefold()
        if last_folded in {"plus", "minus", "less"} and len(tokens) >= 2:
            head = tokens[-2].rstrip(".,;:!?")
            if head and any(ch.isalpha() for ch in head):
                head_folded = head.casefold()
                # Plus product brands overlapping the financial denylist.
                if (
                    last_folded == "plus"
                    and head_folded in _ALIAS_PLUS_BRAND_FINANCIAL_HEADS
                ):
                    return False
                if not _alias_token_is_claim_billing_financial(head):
                    return False
        if last_folded in {"plus", "minus", "less"}:
            return True
        if last in {"+", "=", "≈", "=>", "→", "⇒"}:
            # Trailing brand ``+`` after a letterful token (``Apple TV +`` /
            # ``C++``) stays intact; lone / double ``+`` without a letterful
            # head still refuses via pure_ops / startswith above.
            if last == "+" and len(tokens) >= 2:
                head = tokens[-2].rstrip(".,;:!?+")
                if head and any(ch.isalpha() for ch in head):
                    if not _alias_token_is_claim_billing_financial(head):
                        return False
            return True
    # Glued ``+`` / ``++`` after a Unicode letter stays intact (``Café+`` /
    # ``Disney+`` / ``C++``). Otherwise trailing ``+`` refuses.
    plus_match = re.search(r"\++\s*$", fragment)
    if plus_match is not None:
        idx = plus_match.start()
        if idx > 0 and fragment[idx - 1].isalpha():
            return False
        # Whitespace before ``+`` with a prior letterful brand token
        # (``Apple TV +``) — already handled via token scan; if we still see
        # a spaced trailing ``+`` with no letterful head, refuse.
        if idx == 0 or not fragment[idx - 1].isalpha():
            # Look back across spaces for a letterful brand token.
            probe = idx - 1
            while probe >= 0 and fragment[probe].isspace():
                probe -= 1
            while probe >= 0 and fragment[probe] == "+":
                probe -= 1
            while probe >= 0 and fragment[probe].isspace():
                probe -= 1
            if probe >= 0 and (
                fragment[probe].isalpha() or fragment[probe].isalnum()
            ):
                return False
            return True
    return False


def _assert_no_dangling_equation_ops(
    text: str,
    *,
    operands: Sequence[tuple[Decimal, int, int]],
    label: str,
) -> None:
    """P3-1: refuse trailing/leading dangling ``+`` / ``plus`` / empty sides."""
    nfkc = unicodedata.normalize("NFKC", text)
    if operands:
        head = nfkc[: operands[0][1]]
        tail = nfkc[operands[-1][2] :]
    else:
        head = nfkc
        tail = ""
    digitless = not operands
    dangling_atoms = {
        "+",
        "plus",
        "minus",
        "less",
        "=",
        "≈",
        "=>",
        "→",
        "⇒",
        "times",
    }
    # Verbal ``equals`` / ``equal`` only dangle *after* the last operand
    # (``… = 39 equals``). Before the first operand they are total-intent
    # prefixes (``Charges equals €12``) handled by the binder.
    tail_extra = {"equals", "equal"}
    for which, fragment in (("head", head), ("tail", tail)):
        compact = " ".join(fragment.split()).casefold().strip()
        if not compact:
            continue
        stripped = compact.rstrip(".,;:!?")
        atoms = dangling_atoms | (tail_extra if which == "tail" else frozenset())
        # Lone / trailing operators or equality with an empty side.
        if compact in atoms or stripped in atoms:
            raise OnlyWhenFindingError(
                f"{label} contains an incomplete displayed money equation"
            )
        # Leading ops: brand ``Plus Fitness`` / dated ``Plus Fitness on
        # 2026-11-03`` stay intact via the digitless helper; pure leading
        # ``+ …`` / ``plus charges`` still refuse.
        if compact.startswith(("+", "plus ", "minus ", "less ")):
            if not _digitless_fragment_has_dangling_op(fragment):
                if digitless:
                    continue
                # Dated brand labels still have digits (the date) but no
                # equation operands — treat like digitless brand carve-out.
                if which == "head" and not operands:
                    continue
            raise OnlyWhenFindingError(
                f"{label} contains an incomplete displayed money equation"
            )
        # Digitless titles/aliases: do not treat trailing ``times`` (New York
        # Times), glued ``+`` (Disney+/Paramount+/Café+), or Titlecase brand
        # ``Plus`` (Disney Plus / Paramount Plus / Plus Fitness) as incomplete
        # equations. Still refuse pure dangling ops via atoms / startswith,
        # and lowercase operator forms (``Charges less`` / ``… plus``).
        if digitless:
            if _digitless_fragment_has_dangling_op(fragment):
                raise OnlyWhenFindingError(
                    f"{label} contains an incomplete displayed money "
                    "equation"
                )
            continue
        end_atoms = ("+", "plus", "minus", "less", "=", "≈", "times")
        if which == "tail":
            end_atoms = end_atoms + ("equals", "equal")
        # Token-aware trailing ops: ``Payless`` / ``Wireless`` end with the
        # letters ``less`` but are not the operator token ``less``.
        end_atom_set = frozenset(end_atoms)
        tokens = stripped.split()
        last = tokens[-1] if tokens else ""
        if last in end_atom_set:
            raise OnlyWhenFindingError(
                f"{label} contains an incomplete displayed money equation"
            )
        for sym in ("+", "=", "≈", "=>", "→", "⇒"):
            if sym in end_atom_set and stripped.endswith(sym) and last != sym:
                raise OnlyWhenFindingError(
                    f"{label} contains an incomplete displayed money equation"
                )
        # ``… = 39 +`` / ``+ …`` with residual op tokens after stripping spaces.
        if _PROSE_DANGLING_OP_RE.search(fragment):
            # Only refuse when the fragment has no digit (pure dangling op).
            # Brand ``Plus Fitness`` in a money-list tail
            # (``€12.00 at Plus Fitness``) is not a dangling operator — the
            # digitless helper already carves Titlecase brand Plus out.
            if not any("0" <= ch <= "9" for ch in fragment):
                if not _digitless_fragment_has_dangling_op(fragment):
                    continue
                raise OnlyWhenFindingError(
                    f"{label} contains an incomplete displayed money equation"
                )


def _assert_count_not_inside_equation(
    text: str,
    *,
    label: str,
    equation_spans: Sequence[tuple[int, int]],
    money_spans: Sequence[tuple[int, int]],
) -> None:
    """P2-1: A1 counts immediately before an equation refuse (no silent drop)."""
    if not equation_spans:
        return
    nfkc = unicodedata.normalize("NFKC", text)
    for match in _BARE_DIGIT_NUM_RE.finditer(nfkc):
        body = match.group(0)
        start, end = match.start(), match.end()
        if not _bare_int_is_count_operand(nfkc, start, end, body):
            continue
        noun_match = _LETTER_WORD_RE.search(nfkc, end)
        if noun_match is None:
            continue
        after = noun_match.end()
        for eq_start, eq_end in equation_spans:
            if eq_start < after:
                continue
            between = nfkc[after:eq_start]
            # Only whitespace/punct between count-noun and equation → refuse.
            if _LETTER_WORD_RE.search(between) is None:
                raise OnlyWhenFindingError(
                    f"{label} contains a count or multiplier inside a "
                    "displayed money equation"
                )
            break
        # Also: count noun immediately before a money span that itself sits
        # inside an equation span.
        for m_start, m_end in money_spans:
            if m_start < after:
                continue
            between = nfkc[after:m_start]
            if _LETTER_WORD_RE.search(between) is not None:
                break
            if any(es <= m_start and m_end <= ee for es, ee in equation_spans):
                raise OnlyWhenFindingError(
                    f"{label} contains a count or multiplier inside a "
                    "displayed money equation"
                )
            break


def _assert_unified_prose_equations(
    text: str,
    *,
    label: str,
    finding: Finding,
    figures: Sequence[tuple[Decimal, Optional[str]]],
    covered: Sequence[tuple[int, int]],
    allowed_ids: AbstractSet[str] = frozenset(),
    merchant_spans: Sequence[tuple[int, int]] = (),
) -> list[tuple[int, int]]:
    """Single pre-blank equation pass over money + bare numeric operands.

    Returns validated equation character spans for the I3 digit allowlist.
    Applies D1 adjacent-pair allowlist after equation validation.
    """
    nfkc = unicodedata.normalize("NFKC", text)
    id_spans = _collect_allowed_id_spans(nfkc, allowed_ids)
    evidence_dates = frozenset(
        cite.date for cite in finding.evidence if cite.date
    )
    operands = _collect_unified_equation_operands(
        nfkc,
        figures=figures,
        covered=covered,
        allowed_id_spans=id_spans,
        merchant_spans=merchant_spans,
        evidence_dates=evidence_dates,
    )
    _assert_no_dangling_equation_ops(
        nfkc, operands=operands, label=label
    )
    if len(operands) < 2:
        # I1: a lone ``=`` with fewer than two operands still refuses.
        _assert_equality_symbols_consumed(
            nfkc, consumed_eq_spans=(), label=label
        )
        return []
    # E3: mask evidence merchant spans before lexicon / C1 routing so names
    # like ``Total Foods`` do not false-hit equality stems.
    masked = _mask_text_spans(nfkc, merchant_spans)
    amounts = [amount for amount, _start, _end in operands]
    roles: list[Optional[str]] = []
    gap_spans: list[tuple[int, int]] = []
    for index in range(len(operands) - 1):
        gap_start = operands[index][2]
        gap_end = operands[index + 1][1]
        gap_spans.append((gap_start, gap_end))
        roles.append(_prose_money_gap_role(masked[gap_start:gap_end]))
    # Merchant↔money list templates justify ``and``/comma gaps without a
    # displayed equation (``Cafe Alba €12, Northline €18 and …, €39 total``).
    evidence_pairs = _evidence_amount_merchant_pairs(finding)
    list_ok = _field_matches_any_money_merchant_list(
        nfkc,
        money_spans=covered,
        evidence_pairs=evidence_pairs,
        currency=finding.currency,
    )
    # Merchant list templates already E1-bind each money↔merchant pair. Gap
    # roles may still classify as ``equality`` when an evidence merchant is a
    # total lemma (``€12.00 at Total and …``) — list_ok is authoritative.
    if list_ok:
        _assert_d1_adjacent_pairs_allowed(
            nfkc,
            label=label,
            finding=finding,
            operands=operands,
            equation_ranges=(),
            money_spans=covered,
        )
        return []
    equation_ranges, consumed_eq_roles = _assert_unified_equation_stream(
        amounts, roles, label=label, finding=finding
    )
    # I1: every gap classified as equality must be consumed by a validated
    # equation (lexicon/C1 routing into (a)).
    for role_index, role in enumerate(roles):
        if role != "equality":
            continue
        if role_index not in consumed_eq_roles:
            raise OnlyWhenFindingError(
                f"{label} contains an equality marker that is not part of a "
                "validated displayed equation"
            )
    consumed_eq_spans = [gap_spans[i] for i in sorted(consumed_eq_roles)]
    _assert_equality_symbols_consumed(
        nfkc, consumed_eq_spans=consumed_eq_spans, label=label
    )
    _assert_d1_adjacent_pairs_allowed(
        nfkc,
        label=label,
        finding=finding,
        operands=operands,
        equation_ranges=equation_ranges,
        money_spans=covered,
    )
    equation_spans: list[tuple[int, int]] = []
    for start_i, end_i in equation_ranges:
        equation_spans.append((operands[start_i][1], operands[end_i - 1][2]))
    _assert_count_not_inside_equation(
        nfkc,
        label=label,
        equation_spans=equation_spans,
        money_spans=covered,
    )
    return equation_spans


def _assert_prose_money_figures(finding: Finding) -> None:
    """Prose money figures must equal ``finding.amount`` or a cited amount.

    Applies to ``observed``, ``estimate``, and ``uncertain_merchant_match``
    findings (with or without a structured ``amount``). Hedging words are
    allowed; mismatched money figures refuse. When a currency marker is
    present in prose it must match ``finding.currency``.

    After extraction, a parser-independent **digit allowlist** backstop
    refuses any remaining digit that is not an allowed small integer or
    blanked identifier / date / cited id (see module docstring).
    """
    if finding.certainty not in {
        CERTAINTY_OBSERVED,
        CERTAINTY_ESTIMATE,
        CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
    }:
        return
    allowed = {cite.amount for cite in finding.evidence}
    if finding.amount is not None:
        allowed.add(finding.amount)
    for step in finding.calculation.steps:
        if step.amount is not None:
            allowed.add(step.amount)
    # Documented: sub-sums of the addend multiset are validated equation totals.
    allowed |= _trace_subset_sums(_trace_addend_amounts(finding))
    allowed_ids = {cite.row_id for cite in finding.evidence}
    # Prefer canonical template surfaces for binder analysis so NFKC /
    # whitespace-equivalent claim fields (already accepted by template gates)
    # do not false-refuse list matching on doubled spaces.
    summary_canon = {
        _normalize_claim_template_surface(text): text
        for text in allowed_finding_summaries(finding)
    }
    title_canon = {
        _normalize_claim_template_surface(text): text
        for text in allowed_finding_titles(finding)
    }
    expression_canon = {
        _normalize_claim_template_surface(
            allowed_finding_expression(finding)
        ): allowed_finding_expression(finding)
    }
    fields: list[tuple[str, str]] = [
        (
            "title",
            title_canon.get(
                _normalize_claim_template_surface(finding.title),
                finding.title,
            ),
        ),
        (
            "summary",
            summary_canon.get(
                _normalize_claim_template_surface(finding.summary),
                finding.summary,
            ),
        ),
        (
            "calculation.expression",
            expression_canon.get(
                _normalize_claim_template_surface(
                    finding.calculation.expression
                ),
                finding.calculation.expression,
            ),
        ),
    ]
    for index, lab in enumerate(finding.labels):
        fields.append((f"labels[{index}]", lab))
    for index, step in enumerate(finding.calculation.steps):
        step_canon = {
            _normalize_claim_template_surface(text): text
            for text in allowed_step_labels_for_step(finding, step)
        }
        fields.append(
            (
                f"calculation.steps[{index}].label",
                step_canon.get(
                    _normalize_claim_template_surface(step.label),
                    step.label,
                ),
            )
        )
    for label, text in fields:
        nfkc_probe = unicodedata.normalize("NFKC", text)
        # P3-1: digitless fields still refuse lone ``=`` / dangling ops.
        if not any("0" <= ch <= "9" for ch in nfkc_probe):
            _assert_equality_symbols_consumed(
                nfkc_probe, consumed_eq_spans=(), label=label
            )
            _assert_no_dangling_equation_ops(
                nfkc_probe, operands=(), label=label
            )
            continue
        figures, covered = _extract_prose_money_figures(text)
        for figure, prose_currency in figures:
            if (
                prose_currency is not None
                and prose_currency != finding.currency
            ):
                raise OnlyWhenFindingError(
                    f"{label} contains currency {prose_currency} that does "
                    f"not match finding.currency {finding.currency}"
                )
            if figure not in allowed:
                raise OnlyWhenFindingError(
                    f"{label} contains a money figure that does not match "
                    "finding.amount or any cited evidence amount"
                )
        _assert_prose_amount_frequencies(
            figures, label=label, finding=finding
        )
        merchants = {
            cite.merchant_alias
            for cite in finding.evidence
            if cite.merchant_alias
        }
        merchant_spans = _collect_evidence_merchant_spans(text, merchants)
        evidence_dates = frozenset(
            cite.date for cite in finding.evidence if cite.date
        )
        # Unified equation pass BEFORE digit-allowlist blanking so mixed
        # money/bare chains cannot skip an operand.
        equation_spans = _assert_unified_prose_equations(
            text,
            label=label,
            finding=finding,
            figures=figures,
            covered=covered,
            allowed_ids=allowed_ids,
            merchant_spans=merchant_spans,
        )
        _assert_single_money_merchant_attributions(
            text,
            label=label,
            finding=finding,
            figures=figures,
            covered=covered,
        )
        _assert_count_templates_bound(
            text,
            label=label,
            finding=finding,
            figures=figures,
            covered=covered,
            merchant_spans=merchant_spans,
        )
        _assert_no_residual_digits(
            text,
            covered=covered,
            allowed_ids=allowed_ids,
            label=label,
            equation_spans=equation_spans,
            merchant_spans=merchant_spans,
            evidence_dates=evidence_dates,
        )


def _assert_finding_invariants(finding: Finding) -> None:
    """Construction + serialization invariants (bypass-resistant).

    Re-runs the structural checks from ``Finding.__post_init__`` so
    ``object.__new__`` / ``setattr`` bypasses cannot serialize an invalid
    finding. Does not mutate fields.
    """
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("finding must be a Finding")
    _require_schema_version(finding.schema_version)
    if not isinstance(finding.evidence, tuple):
        raise OnlyWhenFindingError("evidence must be a tuple of citations")
    if not finding.evidence:
        raise OnlyWhenFindingError("finding must cite at least one evidence row")
    if len(finding.evidence) > _MAX_EVIDENCE:
        raise OnlyWhenFindingError(f"evidence exceeds max {_MAX_EVIDENCE}")
    _assert_unique_citation_row_ids(finding.evidence)
    if not isinstance(finding.labels, tuple):
        raise OnlyWhenFindingError("labels must be a tuple of strings")
    if len(finding.labels) > _MAX_LABELS:
        raise OnlyWhenFindingError(f"labels exceeds max {_MAX_LABELS}")
    if not isinstance(finding.calculation, CalculationTrace):
        raise OnlyWhenFindingError("calculation must be a CalculationTrace")
    if len(finding.calculation.steps) > _MAX_STEPS:
        raise OnlyWhenFindingError(f"calculation.steps exceeds max {_MAX_STEPS}")
    _require_finding_id(finding.finding_id, "finding_id")
    kind_v = _require_str(finding.kind, "kind")
    if kind_v not in KNOWN_FINDING_KINDS:
        raise OnlyWhenFindingError(
            f"unknown finding kind {kind_v!r}; known: {sorted(KNOWN_FINDING_KINDS)}"
        )
    certainty_v = _require_str(finding.certainty, "certainty")
    if certainty_v not in KNOWN_CERTAINTIES:
        raise OnlyWhenFindingError(
            f"unknown certainty {certainty_v!r}; "
            f"known: {sorted(KNOWN_CERTAINTIES)}"
        )
    _assert_uncertain_kind_certainty_labels(
        kind=kind_v, certainty=certainty_v, labels=finding.labels
    )
    _require_currency_code(finding.currency, "currency")
    # P3-2: validate free-prose type/length before money extraction.
    _require_str(finding.title, "title")
    _require_str(finding.summary, "summary")
    for index, lab in enumerate(finding.labels):
        _require_str(lab, f"labels[{index}]")
    if finding.amount is not None:
        _require_money_amount(finding.amount, "amount")
    _assert_finding_arithmetic_invariant(finding)
    _assert_monthly_total_shared_year_month(finding)
    # Claim fields are template/enum-only (fail-closed); binders below are
    # defense in depth.
    _assert_summary_is_allowed_template(finding)
    _assert_title_is_allowed_template(finding)
    _assert_labels_are_allowed_vocabulary(finding)
    _assert_expression_is_allowed_template(finding)
    _assert_step_labels_are_allowed_templates(finding)
    _assert_prose_money_figures(finding)
    _assert_finding_prose_gates(finding)


def _assert_monthly_total_shared_year_month(finding: Finding) -> None:
    """Fail closed when ``monthly_total`` evidence spans multiple months."""
    if finding.kind != FINDING_KIND_MONTHLY_TOTAL:
        return
    year_months: list[tuple[int, int]] = []
    for cite in finding.evidence:
        ym = _date_year_month(cite.date)
        if ym is None:
            raise OnlyWhenFindingError(
                "monthly_total evidence dates must be real calendar "
                "YYYY-MM-DD"
            )
        year_months.append(ym)
    if len(set(year_months)) != 1:
        raise OnlyWhenFindingError(
            "monthly_total evidence must share one calendar year-month"
        )


def _parse_iso_calendar_date(value: str) -> Optional[calendar_date]:
    """Parse a real ``YYYY-MM-DD`` calendar date; None if not that shape."""
    if not isinstance(value, str) or not _ISO_CALENDAR_DATE_RE.fullmatch(value):
        return None
    try:
        return calendar_date.fromisoformat(value)
    except ValueError:
        return None


def _require_citation_date(value: str, label: str) -> str:
    """Require a real calendar ``YYYY-MM-DD`` (no opaque / prose dates)."""
    if not _ISO_CALENDAR_DATE_RE.fullmatch(value):
        raise OnlyWhenFindingError(
            f"{label} must be a real calendar YYYY-MM-DD date"
        )
    parsed = _parse_iso_calendar_date(value)
    if parsed is None:
        raise OnlyWhenFindingError(
            f"{label} is not a real calendar date: {value!r}"
        )
    return value


def _date_year_month(date: str) -> Optional[tuple[int, int]]:
    """Parse ``(year, month)`` from a real ISO calendar date; else None."""
    parsed = _parse_iso_calendar_date(date)
    if parsed is None:
        return None
    return parsed.year, parsed.month


def _date_month_number(date: str) -> Optional[int]:
    """Parse month from a real ISO ``YYYY-MM-DD`` date; None if not parseable."""
    ym = _date_year_month(date)
    if ym is None:
        return None
    return ym[1]


def _assert_string_length(value: Any, label: str) -> None:
    if isinstance(value, str) and len(value) > _MAX_STRING_CHARS:
        raise OnlyWhenFindingError(
            f"{label} exceeds max length {_MAX_STRING_CHARS} characters"
        )


def _assert_finding_mapping_bounds(obj: Mapping[str, Any]) -> None:
    """Enforce list/string bounds before joint or skeleton scans."""
    if not isinstance(obj, Mapping):
        raise OnlyWhenFindingError("finding must be an object")

    def _walk(node: Any, *, label: str, list_limit: int) -> None:
        if isinstance(node, str):
            _assert_string_length(node, label)
            return
        if isinstance(node, Mapping):
            for key, value in node.items():
                key_label = f"{label}.{key}" if isinstance(key, str) else label
                if isinstance(key, str):
                    _assert_string_length(key, f"{label}.key")
                child_limit = list_limit
                if key == "labels":
                    child_limit = _MAX_LABELS
                elif key == "evidence":
                    child_limit = _MAX_EVIDENCE
                elif key == "steps":
                    child_limit = _MAX_STEPS
                elif key == "row_ids":
                    child_limit = _MAX_ROW_IDS_PER_STEP
                _walk(value, label=key_label, list_limit=child_limit)
            return
        if isinstance(node, list):
            if len(node) > list_limit:
                raise OnlyWhenFindingError(
                    f"{label} exceeds max {list_limit}"
                )
            for index, item in enumerate(node):
                _walk(
                    item,
                    label=f"{label}[{index}]",
                    list_limit=_MAX_GENERIC_LIST,
                )
            return

    _walk(obj, label="finding", list_limit=_MAX_GENERIC_LIST)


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
    # Euro / pound signs (explicitly allowed for money copy).
    if ch == "€" or code == 0x20AC:
        return True
    if ch == "£" or code == 0x00A3:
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
                "ASCII printable, the euro/pound signs, and Latin-1 "
                "Supplement / Latin Extended-A letters"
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
    """Require a path-safe lowercase finding id (length-capped).

    Also refuses money shapes (``paid-999.00-usd`` / ``paid-999.0-usd`` /
    ``paid-999-usd`` / ``paid-usd-999`` / ``paid-999_usd`` / ``paid-9-usd`` /
    ``paid-999usd`` / ``paid-999-isk`` / ``paid-999.usd`` / ``paid.usd.999``)
    so serialized finding ids cannot echo unsupported amounts. Money
    detection runs before path-safe validation so rejected values like
    ``paid-999.00/usd`` never leak through chained ``PathEscapeError``
    messages. Error messages stay amount-free (field label only). Raises
    outside any active ``except`` so ``__context__`` cannot retain the
    rejected amount from a prior path-safe failure.
    """
    value = _require_str(obj, label)
    money_hit = _FINDING_ID_MONEY_RE.search(value) is not None
    path_safe_error = False
    validated = value
    if not money_hit:
        try:
            validated = validate_id(value)
        except PathEscapeError:
            path_safe_error = True
    if money_hit:
        # Raise outside the path-safe except so context cannot chain an
        # amount-bearing PathEscapeError (P3-10).
        raise OnlyWhenFindingError(
            f"{label} contains a disallowed money surface"
        ) from None
    if path_safe_error:
        raise OnlyWhenFindingError(f"{label} is not a path-safe id") from None
    if not _FINDING_ID_RE.fullmatch(validated):
        raise OnlyWhenFindingError(
            f"{label} must match {_FINDING_ID_RE.pattern}"
        ) from None
    return validated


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


def _glued_token_has_promissory_and_save(word: str) -> bool:
    """True when one alphanumeric token concatenates both stem families."""
    has_promissory = any(stem in word for stem in _PROMISSORY_CLAIM_WORDS)
    if not has_promissory:
        return False
    # Prefer longer save stems so ``save`` does not match inside ``savanna``.
    if "savings" in word or "saving" in word:
        return True
    for stem in ("saved", "saves", "save"):
        if word.startswith(stem) or word.endswith(stem):
            return True
    return False


def _text_has_savings_guarantee_cooccurrence(text: str) -> Optional[str]:
    """Refuse promissory + save stems in either order / with intervening words.

    Letter-token co-occurrence (not contiguous skeleton) so
    ``100% savings guaranteed`` and ``we guarantee your savings`` refuse.
    """
    nfkc = unicodedata.normalize("NFKC", text)
    words = [word for word, _start, _end in _prose_letter_tokens(nfkc)]
    has_promissory = any(
        word in _PROMISSORY_CLAIM_WORDS
        or any(stem in word for stem in ("guarantee", "promised", "verified", "proven"))
        for word in words
    )
    has_save = any(
        word in _SAVE_CLAIM_WORDS
        or "savings" in word
        or "saving" in word
        or word.startswith("save")
        for word in words
    )
    if has_promissory and has_save:
        return "savings guarantee claim"
    if any(_glued_token_has_promissory_and_save(word) for word in words):
        return "savings guarantee claim"
    return None


def _split_camel_case_word(word: str) -> tuple[str, ...]:
    """Split ``YouWillSave`` into ``('you', 'will', 'save')`` (casefolded)."""
    if not word:
        return ()
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1\n\2", word)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1\n\2", spaced)
    return tuple(part.casefold() for part in spaced.split("\n") if part)


# Fused save stem in alphanumeric skeleton:
# - token-initial / boundary: ``save50``, ``savenow``, ``youwillsave``
# - after subject/promissory glues: ``yousaveatleast`` / ``weguaranteesave``
# Requires a non-letter left boundary so ordinary merchants like
# ``Specsavers`` / ``SpecSavers`` / ``Life Savers`` / ``Savers`` (``save`` /
# ``savers`` as ordinary words) stay intact while promo tails remain
# productive. The promo-tail arm must not treat ``savers``+continuation
# (``saversthriftstore``) as ``saves``+promo.
_ALIAS_FUSED_SAVE_RE = re.compile(
    r"(?:^|(?<=[^a-z]))(?:savings|saving|saved|saves|save)(?![a-z])"
    r"|(?:^|(?<=[^a-z]))(?:savings|saving|saved|saves)[a-z]{3,}"
    r"|(?:^|(?<=[^a-z]))save(?![rs])[a-z]{3,}"
)
# Pronoun / modal / adverb prefixes stripped before fused-save matching so
# ``yousaveatleast`` / ``acmeyouwillsave`` / ``younowsave`` /
# ``youstillsave`` / ``youwillstillsave`` still refuse after the boundary
# fix that protects ``Specsavers`` / ``Savers``. Kept local (not
# ``_ALIAS_MONEY_VERB_SUBJECT_GLUES``) because this block loads earlier.
_ALIAS_FUSED_SAVE_PREFIX_GLUES: tuple[str, ...] = tuple(
    sorted(
        {
            "you",
            "they",
            "we",
            "i",
            "he",
            "she",
            "it",
            "who",
            "customer",
            "customers",
            "user",
            "users",
            "buyer",
            "buyers",
            "payer",
            "payers",
            "client",
            "clients",
            "will",
            "can",
            "could",
            "should",
            "would",
            "may",
            "might",
            "must",
            "do",
            "does",
            "did",
            "to",
            "and",
            "or",
            "now",
            "today",
            "forever",
            "always",
            "still",
            "even",
            "also",
            "just",
            "really",
            "acme",
            "shop",
            "store",
        },
        key=len,
        reverse=True,
    )
)


def _alias_digit_free_save_surfaces(word: str) -> tuple[str, ...]:
    """Digit-free surfaces to test for fused save, including glue peeling.

    Also exposes every suffix that begins at a save stem so arbitrary
    fused adverb/subject prefixes (``youcaneasilysave`` /
    ``youinstantlysave``) refuse without enumerating each adverb. Merchant
    plurals ``savers`` / ``saver`` stay out of the suffix peel.
    """
    digit_free = "".join(ch for ch in word if not ch.isdigit())
    if not digit_free:
        return ()
    surfaces = [digit_free]
    folded = digit_free
    # Peel stacked subject/modal/adverb glues (``youwillstill``, ``acmeyou``).
    for _ in range(8):
        peeled = False
        for glue in _ALIAS_FUSED_SAVE_PREFIX_GLUES:
            if folded.startswith(glue) and len(folded) > len(glue):
                folded = folded[len(glue) :]
                surfaces.append(folded)
                peeled = True
                break
        if not peeled:
            break
    # Arbitrary fused prefixes before a save stem (``easilysave`` after
    # peeling ``you``+``can``, or the whole ``youinstantlysave``).
    if not (
        digit_free.endswith("savers") or digit_free.endswith("saver")
    ):
        for match in re.finditer(r"(?=savings|saving|saved|saves|save)", digit_free):
            surfaces.append(digit_free[match.start() :])
    # Preserve order; drop duplicates.
    seen: set[str] = set()
    out: list[str] = []
    for surface in surfaces:
        if surface and surface not in seen:
            seen.add(surface)
            out.append(surface)
    return tuple(out)


# Imperative / promo tails that keep a leading ``Save`` token as a savings
# claim (``Save now`` / ``Save more``) rather than a grocery brand.
# Note: ``on`` alone is NOT a promo continuation — grocery brands
# ``Save-On-Foods`` use ``On`` as a name particle. ``Save on fees`` still
# refuses via other claim stems / percent / currency markers.
_ALIAS_SAVE_CLAIM_CONTINUATION_WORDS: frozenset[str] = frozenset(
    {
        "now",
        "today",
        "more",
        "big",
        "money",
        "cash",
        "off",
        "percent",
        "pct",
        "upto",
        "up",
        "least",
        "atleast",
        "at",
        "with",
        "when",
        "while",
        "every",
        "each",
        "all",
        "your",
        "our",
        "my",
        "extra",
        "huge",
        "great",
        "better",
        "best",
    }
)
# Core grocery / retail brand particles that may follow ``Save`` as the
# primary brand stem (``Save Mart`` / ``Save-A-Lot`` / ``Save-On-Foods``).
_ALIAS_SAVE_BRAND_PARTICLES: frozenset[str] = frozenset(
    {
        "mart",
        "lot",
        "a",
        "on",
        "foods",
        "food",
        "store",
        "stores",
        "market",
        "markets",
        "grocery",
        "groceries",
        "shop",
        "shops",
        "plus",
        "supermarket",
        "supermarkets",
        "pharmacy",
        "pharmacies",
    }
)


def _alias_is_benign_save_merchant_name(text: str) -> bool:
    """True when ``Save`` is a brand prefix, not a savings claim.

    ``Save Mart`` / ``Save Mart 24`` / ``Save Mart Pharmacy 24`` /
    ``Save Mart Supermarkets 24`` / ``Save-A-Lot`` / ``Save-On-Foods``
    accept; ``Save 50%`` / ``Save $20`` / ``Save now`` / bare ``Save`` /
    fused ``YOUSTILLSAVE`` / ``Save Mart Overcharge 24`` /
    ``Save Mart Premium 24`` refuse. Requires at least one trailing letter
    token, no percent / currency markers, and no promo-claim continuation
    words after ``Save``. A trailing store number is allowed when at least
    one letter token after ``Save`` is a core brand particle; further
    descriptive retail nouns stay intact without an exhaustive particle
    allowlist for every trailing word, but any remaining token in
    ``_ALIAS_CLAIM_BILLING_FINANCIAL_TOKENS`` (or another billing / claim
    token) still refuses.
    """
    nfkc = unicodedata.normalize("NFKC", text)
    if any(ch in "%％$€£¥₹₩" for ch in nfkc):
        return False
    raw_words = [match.group(0) for match in _LETTER_WORD_RE.finditer(nfkc)]
    if len(raw_words) < 2 or raw_words[0].casefold() != "save":
        return False
    # Structural brand stem: at least one core brand particle after ``Save``
    # (``Mart`` / ``Lot`` / ``Foods`` / …). Later descriptive retail nouns
    # (``Pharmacy`` / ``Supermarkets``) may follow even with a store number.
    if not any(
        tok.casefold() in _ALIAS_SAVE_BRAND_PARTICLES for tok in raw_words[1:]
    ):
        return False
    for token in raw_words[1:]:
        folded = token.casefold()
        if not folded.isalpha():
            return False
        if folded in _SAVE_CLAIM_WORDS or folded in _PROMISSORY_CLAIM_WORDS:
            return False
        if folded in _ALIAS_SAVE_CLAIM_CONTINUATION_WORDS:
            return False
        if folded in _ALIAS_CLAIM_STEMS_EXACT or folded in _ALIAS_CLAIM_STEMS_SUBSTR:
            return False
        # Trailing billing / claim / financial tokens after a brand particle
        # (``Save Mart Overcharge`` / ``Save Mart Premium``) are not retail
        # descriptors — refuse even when a core particle is present.
        if (
            folded in _ALIAS_CLAIM_BILLING_FINANCIAL_TOKENS
            or _alias_token_is_claim_billing_financial(token)
        ):
            return False
    return True


def _alias_has_disallowed_claim_wording(text: str) -> Optional[str]:
    """Refuse save/guarantee/subscription/cancel wording in merchant aliases.

    Matches exact tokens, camelCase parts (``YouWillSave`` / ``SaveNow``),
    glued hosts (``WeGuarantee`` / ``youwillsave50`` / ``savenow``), and
    digit-stripped skeletons. Ordinary merchants that merely contain the
    letters ``save`` inside a longer word (``Specsavers`` / ``Savers``) stay
    intact. Grocery brands whose first token is ``Save`` (``Save Mart`` /
    ``Save-A-Lot``) stay intact while ``Save 50%`` / ``Save $20`` still refuse.

    CamelCase splitting must run on **original-case** letter runs; casefolded
    ``_prose_letter_tokens`` alone makes ``_split_camel_case_word`` a no-op.
    """
    nfkc = unicodedata.normalize("NFKC", text)
    benign_save = _alias_is_benign_save_merchant_name(nfkc)
    # Original-case letter runs (not casefolded) so camelCase boundaries remain.
    raw_words = [match.group(0) for match in _LETTER_WORD_RE.finditer(nfkc)]
    expanded: list[str] = []
    for word in raw_words:
        expanded.append(word.casefold())
        expanded.extend(_split_camel_case_word(word))
    for word in expanded:
        if word in _ALIAS_CLAIM_STEMS_EXACT:
            if benign_save and word in _SAVE_CLAIM_WORDS:
                continue
            return word
        for stem in _ALIAS_CLAIM_STEMS_SUBSTR:
            if stem in word:
                if benign_save and stem in {"saving", "savings"}:
                    continue
                return stem
        # Per-token fused save before full-text skeleton collapse. Leading
        # merchant prefixes are peeled so ``acmeyouwillsave`` still matches
        # while ``specsavers`` does not.
        if not benign_save:
            for surface in _alias_digit_free_save_surfaces(word):
                if _ALIAS_FUSED_SAVE_RE.search(surface):
                    return "save"
    skeleton = claim_text_skeleton(nfkc)
    digit_free = "".join(ch for ch in skeleton if not ch.isdigit())
    for stem in _ALIAS_CLAIM_STEMS_SUBSTR:
        if stem in digit_free:
            if benign_save and stem in {"saving", "savings"}:
                continue
            return stem
    if not benign_save:
        for surface in _alias_digit_free_save_surfaces(digit_free):
            if _ALIAS_FUSED_SAVE_RE.search(surface) is not None:
                return "save"
    return None


def _text_has_forbidden_phrase(text: str) -> Optional[str]:
    skeleton = claim_text_skeleton(text)
    # Digit-stripped skeleton catches ``Guaranteed 100% savings`` where the
    # interposed digits break the contiguous banned substring.
    digit_free = "".join(ch for ch in skeleton if not ch.isdigit())
    for banned_skeleton, phrase in _BANNED_CLAIM_SKELETONS:
        if banned_skeleton in skeleton or banned_skeleton in digit_free:
            return phrase
    return _text_has_savings_guarantee_cooccurrence(text)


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


def _contiguous_window_forbidden_hit(strings: list[str]) -> Optional[str]:
    """Refuse if any contiguous window concat forms a banned claim skeleton.

    Near-linear: ``claim_text_skeleton`` is character-wise, so the skeleton of
    any contiguous join is a substring of the skeleton of the full join.
    Checking the full concat once covers every window.
    """
    if not strings:
        return None
    return _text_has_forbidden_phrase("".join(strings))


def _ordered_pairs_forbidden_hit(strings: list[str]) -> Optional[str]:
    """Refuse if any ordered pair concat forms a banned claim skeleton.

    Near-linear straddle check: ``skeleton(left+right) == sk_left + sk_right``,
    and per-string hits are already refused by the caller. A banned phrase can
    only newly appear across a pair boundary, which is detected by matching
    suffix/prefix splits of each banned skeleton across distinct indices.

    Preserves fail-closed coverage for both concat directions (owner decision
    on joint evasion). Residual: reassembly across 3+ non-adjacent,
    out-of-render-order fields.
    """
    skeletons = [claim_text_skeleton(s) for s in strings if s]
    if len(skeletons) < 2:
        return None
    for banned_skeleton, phrase in _BANNED_CLAIM_SKELETONS:
        m = len(banned_skeleton)
        if m < 2:
            continue
        for split in range(1, m):
            left_part = banned_skeleton[:split]
            right_part = banned_skeleton[split:]
            left_idxs = [
                i for i, sk in enumerate(skeletons) if sk.endswith(left_part)
            ]
            if not left_idxs:
                continue
            right_idxs = [
                i for i, sk in enumerate(skeletons) if sk.startswith(right_part)
            ]
            if not right_idxs:
                continue
            # Any distinct (i, j) ordered pair straddling the banned phrase.
            if len(left_idxs) >= 2 or len(right_idxs) >= 2:
                return phrase
            if left_idxs[0] != right_idxs[0]:
                return phrase
    return None


def _joint_forbidden_phrase_hit(
    payload_strings: list[str],
    *,
    prose_strings: list[str],
) -> Optional[str]:
    """Owner decision (e): joint claim-skeleton surface.

    Caller already checks each string alone. This additionally checks:

    2. Full no-separator concat of every non-evidence payload-walk string.
    3. Prose-only concat in canonical render order (contiguous windows are
       implied by the full prose skeleton concat).
    4. Ordered-pair boundary straddles over the payload-walk strings (both
       directions), in near-linear time.

    Residual (accepted): reassembly across 3+ fields that are non-adjacent
    **and** out of canonical render order.
    """
    if payload_strings:
        hit = _text_has_forbidden_phrase("".join(payload_strings))
        if hit is not None:
            return hit
    if prose_strings:
        hit = _contiguous_window_forbidden_hit(prose_strings)
        if hit is not None:
            return hit
    return _ordered_pairs_forbidden_hit(payload_strings)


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
    cannot be omitted from the joint check. Calculation ``row_ids`` are
    excluded (bound separately) so NxN id lists cannot DoS the joint scan.
    """
    if not isinstance(payload, Mapping):
        raise OnlyWhenFindingError("finding payload must be an object")
    collected: list[str] = []
    total_chars = 0

    def _walk(obj: Any, *, under_evidence_item: bool, parent_key: Optional[str]) -> None:
        nonlocal total_chars
        if isinstance(obj, str):
            if under_evidence_item and parent_key in _EVIDENCE_SKELETON_EXEMPT_KEYS:
                return
            if parent_key in _SKELETON_EXEMPT_PARENT_KEYS:
                return
            collected.append(obj)
            total_chars += len(obj)
            if len(collected) > _MAX_PAYLOAD_SKELETON_STRINGS:
                raise OnlyWhenFindingError(
                    "finding payload exceeds max skeleton string count "
                    f"{_MAX_PAYLOAD_SKELETON_STRINGS}"
                )
            if total_chars > _MAX_JOINT_SKELETON_CHARS:
                raise OnlyWhenFindingError(
                    "finding payload exceeds max joint skeleton character "
                    f"budget {_MAX_JOINT_SKELETON_CHARS}"
                )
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
    pairs (see ``_joint_forbidden_phrase_hit``).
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
    # Defense in depth: full invariants even if construction was bypassed.
    return finding.to_dict()


def finding_to_json(finding: Finding, *, indent: Optional[int] = 2) -> str:
    """JSON text of a finding; inherits serializer forbidden-phrase rules."""
    return json.dumps(serialize_finding(finding), indent=indent, sort_keys=True)


def _require_source_relpath(source_relpath: Any) -> str:
    """Workspace-relative evidence path; string traversal fails closed."""
    source = _require_str(source_relpath, "source_relpath")
    try:
        return validate_onlywhen_relpath(source, label="source_relpath")
    except (OnlyWhenSchemaError, PathEscapeError):
        # Do not echo the rejected path (can be long / attacker-controlled).
        raise OnlyWhenFindingError("invalid source_relpath") from None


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
    evidence_index: Union[Mapping[str, EvidenceCitation], Mapping[str, ChargeRow]],
) -> None:
    """Fail closed unless every citation matches real evidence.

    Policy
    ------
    * Citation ``row_id`` values on the finding must be unique (no
      double-counting the same row).
    * Each citation must resolve in ``evidence_index`` by ``row_id``.
    * Index entry ``raw.row_id`` must equal the citation ``row_id`` (no
      aliasing a different real row under a fabricated key).
    * Matching requires equal quantized amount, currency, merchant alias,
      **and date**.
    * Index values must be ``EvidenceCitation`` entries so each citation
      binds to its exact ``source_relpath`` (wrong-file attribution refuses).
      Bare ``ChargeRow`` index values are refused because they cannot bind
      source.
    * Structural arithmetic/currency invariant (see
      ``_assert_finding_arithmetic_invariant``): when ``finding.amount`` is
      set, ``amount == result_amount ==`` addend sum (if any) ``==`` each
      sum-step amount (when set) ``==`` sum of bound index amounts; all
      currencies identical. Addend steps require exactly one ``row_id`` and
      an amount matching the bound index row.
    * Fabricated evidence (missing ids or mismatched fields) raises
      ``OnlyWhenFindingError``.
    """
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("finding must be a Finding")
    if not finding.evidence:
        raise OnlyWhenFindingError("finding must cite at least one evidence row")
    _assert_unique_citation_row_ids(finding.evidence)

    bound: dict[str, EvidenceCitation] = {}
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
        if raw.row_id != cite.row_id:
            raise OnlyWhenFindingError(
                f"evidence index row_id mismatch for key {cite.row_id!r}: "
                f"index entry row_id is {raw.row_id!r}"
            )

        expected_amount = _quantize_money(raw.amount)
        expected_currency = raw.currency.upper()
        expected_merchant = raw.merchant_alias
        expected_date = raw.date
        expected_source = raw.source_relpath

        if cite.source_relpath != expected_source:
            raise OnlyWhenFindingError(
                f"evidence source_relpath mismatch for {cite.row_id}"
            )
        if _quantize_money(cite.amount) != expected_amount:
            raise OnlyWhenFindingError(
                f"evidence amount mismatch for {cite.row_id}"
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
        bound[cite.row_id] = raw

    # Calculation row_ids must also be a subset of cited evidence.
    cited = {e.row_id for e in finding.evidence}
    for step in finding.calculation.steps:
        for rid in step.row_ids:
            if rid not in cited:
                raise OnlyWhenFindingError(
                    f"calculation cites row_id {rid!r} not present in evidence"
                )

    # Bind-time structural invariant using evidence-index amounts/currencies.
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


def make_finding(
    *,
    finding_id: str,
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
    evidence_index: Optional[Union[Mapping[str, EvidenceCitation], Mapping[str, ChargeRow]]] = None,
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
    amount_v = None if amount is None else _require_money_amount(amount, "amount")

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
    if len(calculation.steps) > _MAX_STEPS:
        raise OnlyWhenFindingError(f"calculation.steps exceeds max {_MAX_STEPS}")
    for step in calculation.steps:
        if step.op not in _KNOWN_CALC_OPS:
            raise OnlyWhenFindingError(f"unknown calculation op {step.op!r}")
        if len(step.row_ids) > _MAX_ROW_IDS_PER_STEP:
            raise OnlyWhenFindingError(
                f"calculation.step.row_ids exceeds max {_MAX_ROW_IDS_PER_STEP}"
            )

    if not isinstance(labels, Sequence) or isinstance(labels, (str, bytes)):
        raise OnlyWhenFindingError("labels must be a sequence of strings")
    if len(labels) > _MAX_LABELS:
        raise OnlyWhenFindingError(f"labels exceeds max {_MAX_LABELS}")
    label_vals_list: list[str] = []
    for x in labels:
        if not isinstance(x, str):
            raise OnlyWhenFindingError("label must be a string")
        label_vals_list.append(_assert_clean_user_text(x, "label"))
    label_vals = tuple(label_vals_list)

    # Uncertain merchant matches must be visibly labeled (auto-label, then
    # re-check the 32-label cap so auto-label cannot push 32 → 33).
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
        if kind_v != FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
            raise OnlyWhenFindingError(
                "uncertain_merchant_match certainty requires matching kind"
            )
    # Estimates must be visibly labeled (F06); auto-label when missing.
    if certainty_v == CERTAINTY_ESTIMATE and LABEL_ESTIMATE not in label_vals:
        label_vals = label_vals + (LABEL_ESTIMATE,)
    if len(label_vals) > _MAX_LABELS:
        raise OnlyWhenFindingError(f"labels exceeds max {_MAX_LABELS}")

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


def _normalize_claim_template_surface(text: str) -> str:
    """NFKC + whitespace collapse for claim-field template equality."""
    if not isinstance(text, str):
        raise OnlyWhenFindingError("claim text must be a string")
    return " ".join(unicodedata.normalize("NFKC", text).split())


# Alias retained for older call sites / tests.
def _normalize_summary_template_surface(text: str) -> str:
    return _normalize_claim_template_surface(text)


# Honorific / place abbreviations whose trailing period is not a sentence
# boundary (``St. Louis``, ``Dr. Pepper``, ``Mr.`` / ``Mrs.`` / ``Ms.`` /
# ``Mt.`` / ``Ft.``).
_ALIAS_HONORIFIC_ABBREVS = frozenset(
    {"st", "dr", "mr", "mrs", "ms", "mt", "ft"}
)
# Common DNS labels after a merchant domain period (case-insensitive).
_ALIAS_COMMON_TLDS = frozenset(
    {
        "com",
        "org",
        "net",
        "io",
        "co",
        "ai",
        "app",
        "dev",
        "edu",
        "gov",
        "info",
        "biz",
        "me",
        "us",
        "uk",
        "de",
        "fr",
        "eu",
        "ca",
        "au",
        "nz",
        "jp",
        "cn",
        "in",
        "br",
        "mx",
        "es",
        "it",
        "nl",
        "se",
        "no",
        "dk",
        "fi",
        "ch",
        "at",
        "be",
        "pl",
        "pt",
        "ie",
        "za",
        "kr",
        "sg",
        "hk",
        "tw",
        "xyz",
        "online",
        "store",
        "shop",
        "tech",
        "cloud",
        "pro",
    }
)
# ``!`` / ``?`` before whitespace, letter, or digit (``Acme!100% refunded``).
_ALIAS_BANG_Q_BOUNDARY_RE = re.compile(r"[!?]\s|[!?][A-Za-z0-9]")
# Period after two word characters (Unicode letters or digits), a standalone
# digit (``Acme 7. …``), or a closing parenthesis (``Acme (UK). …``) so
# refund/sentence clauses refuse like ``Acme. …`` / ``Acme 24. …``.
_ALIAS_MULTI_LETTER_PERIOD_RE = re.compile(
    r"(?:(?<=[^\W_]{2})|(?<=\d)|(?<=\)))\.",
    re.UNICODE,
)
# Hostname labels that introduce ``host.label.tld`` rather than a sentence
# boundary (``www.amazon.com`` / ``mail.apple.com``). Merchant names that are
# themselves a DNS label before a TLD (``Shop.com`` / ``Pay.com``) must NOT
# be listed here — they use the ordinary TLD continuation path.
_ALIAS_DOMAIN_HOST_LABELS: frozenset[str] = frozenset(
    {
        "www",
        "wwww",
        "mail",
        "email",
        "webmail",
    }
)
# Benign trailing junk after a domain TLD before an optional legal suffix.
# Period is handled separately so multi-part ccTLDs (``.co.uk``) are not
# skipped away before the second label is inspected.
_ALIAS_TLD_TRAILING_SKIP_CHARS = frozenset(" \t\r\n,")
# Clean billing URL path labels allowed after a domain TLD (``APPLE.COM/BILL``).
_ALIAS_DOMAIN_BILLING_PATHS: frozenset[str] = frozenset(
    {
        "bill",
        "billing",
        "invoice",
        "invoices",
        "pay",
        "payment",
        "payments",
        "account",
        "accounts",
        "order",
        "orders",
        "receipt",
        "receipts",
        "statement",
        "statements",
    }
)
# Short proper-noun token after an honorific / place abbreviation.
# Case-insensitive so ``DR. PEPPER`` / ``ST. LOUIS`` match like Titlecase.
_ALIAS_HONORIFIC_PROPER_NOUN_RE = re.compile(
    r"[A-Za-z][A-Za-z]{0,23}$", re.UNICODE
)
# Optional trailing store / location number after the proper-noun name
# (``Dr. Pepper 24`` / ``St. Louis 24``).
_ALIAS_HONORIFIC_TRAILING_STORE_NUM_RE = re.compile(r"^\d{1,4}$")
_ALIAS_HONORIFIC_MAX_PROPER_NOUNS = 2
# Month names appear in ``_PROSE_TOTAL_CLAIM_COMPLEMENTS`` as total-claim
# continuations (``total for November``) but must not refuse honorific
# proper nouns (``Dr. May`` / ``St. August``).
_ALIAS_CLAIM_BILLING_MONTH_TOKENS: frozenset[str] = frozenset(
    {
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
    }
)
# Shared financial / claim / billing / period tokens refused after honorific
# proper-noun carve-outs and after allowlisted digit+ISO merchant stems
# (``12 Cadence Total`` / ``Dr. Overcharge``). Combines existing alias claim
# stems + prose claim complements + billing vocabulary. Proper merchant
# names (``Dr. Pepper`` / ``Mr. Coffee``) are not in this set.
_ALIAS_CLAIM_BILLING_FINANCIAL_TOKENS: frozenset[str] = (
    _ALIAS_CLAIM_STEMS_EXACT
    | _SAVE_CLAIM_WORDS
    | _PROMISSORY_CLAIM_WORDS
    | (_PROSE_TOTAL_CLAIM_COMPLEMENTS - _ALIAS_CLAIM_BILLING_MONTH_TOKENS)
    | _PROSE_SUM_FAMILY
    | _PROSE_SINGLE_TOTAL_LEMMAS
    | frozenset(
        {
            # Existing honorific / evidence / claim nouns & adjectives.
            "observed",
            "total",
            "totals",
            "charge",
            "charges",
            "refund",
            "refunds",
            "refunded",
            "credit",
            "credits",
            "debit",
            "debits",
            "balance",
            "fee",
            "fees",
            "paid",
            "billed",
            "billing",
            "saving",
            "savings",
            "save",
            "all",
            "summary",
            "monthly",
            "count",
            "counts",
            "amount",
            "amounts",
            "estimated",
            "estimate",
            "estimates",
            "note",
            "notes",
            "cost",
            "costs",
            "plan",
            "plans",
            "payment",
            "payments",
            "statement",
            "statements",
            "price",
            "prices",
            "priced",
            "pricing",
            "rate",
            "rates",
            "bill",
            "bills",
            "invoice",
            "invoices",
            "invoiced",
            "receipt",
            "receipts",
            "voucher",
            "vouchers",
            "due",
            "owed",
            "owing",
            "spend",
            "spending",
            "spent",
            "tax",
            "taxes",
            "vat",
            "gst",
            "discount",
            "discounts",
            "subscription",
            "subscriptions",
            "audit",
            "report",
            "verified",
            "unverified",
            "average",
            "avg",
            "mean",
            "median",
            "minimum",
            "min",
            "maximum",
            "max",
            "sum",
            "subtotal",
            "net",
            "gross",
            "pending",
            "posted",
            "settled",
            "settlement",
            "settlements",
            "recurring",
            "annual",
            "yearly",
            "quarterly",
            "weekly",
            "daily",
            "hourly",
            "budget",
            "budgets",
            "limit",
            "limits",
            "cap",
            "caps",
            "alert",
            "alerts",
            "warning",
            "warnings",
            "finding",
            "findings",
            "claim",
            "claims",
            "adjustment",
            "adjustments",
            # Billing / financial nouns (Cursor source QA P3 — honorific
            # denylist + digit+ISO trailing claim tokens).
            "overcharge",
            "overcharges",
            "overdraft",
            "overdrafts",
            "premium",
            "premiums",
            "deductible",
            "deductibles",
            "deduction",
            "deductions",
            "refundable",
            "refundables",
            "nonrefundable",
            "nonrefundables",
            "cashback",
            "cashbacks",
            "chargeback",
            "chargebacks",
            "expense",
            "expenses",
            "surcharge",
            "surcharges",
            "reimbursement",
            "reimbursements",
            "payable",
            "payables",
            "receivable",
            "receivables",
            "copay",
            "coinsurance",
            "penalty",
            "penalties",
            "fine",
            "fines",
            "levy",
            "levies",
            "interest",
            "principal",
            "dividend",
            "dividends",
            "payout",
            "payouts",
            "rebate",
            "rebates",
            "commission",
            "commissions",
            "tip",
            "tips",
            "gratuity",
            "tuition",
            "rent",
            "mortgage",
            "payroll",
            "salary",
            "wage",
            "wages",
            "bonus",
            "bonuses",
            "arrear",
            "arrears",
            "retainer",
            "escrow",
            "deposit",
            "deposits",
            "withdrawal",
            "withdrawals",
            "transfer",
            "transfers",
            "wire",
            "remittance",
            "royalty",
            "debt",
            "debts",
            "debtor",
            "debtors",
            "bankrupt",
            "bankruptcy",
            "bankruptcies",
            "taxation",
            "taxations",
            "financing",
            "finance",
            "finances",
            "financed",
            "loan",
            "loans",
            "lending",
            "lender",
            "lenders",
            "borrower",
            "borrowers",
            "owe",
            "owes",
            "owing",
            "owed",
            "royalties",
            "tariff",
            "tariffs",
            "duty",
            "duties",
            "toll",
            "tolls",
            "fare",
            "fares",
            "quote",
            "quotes",
            "quoted",
            "bid",
            "bids",
            "markup",
            "markdown",
            "spread",
            "yield",
            "margin",
            "loss",
            "losses",
            "gain",
            "gains",
            "profit",
            "profits",
            "revenue",
            "revenues",
            "income",
            "outlay",
            "liability",
            "liabilities",
            "asset",
            "assets",
            "equity",
            "deficit",
            "surplus",
            "shortfall",
            "overage",
            "pastdue",
            "delinquent",
            "unpaid",
            "charged",
            "charging",
            "projected",
            "actual",
            "final",
            "prorated",
            "installment",
            "installments",
        }
    )
)
# Backward-compatible name for honorific trailing checks.
_ALIAS_HONORIFIC_FINANCIAL_TOKENS = _ALIAS_CLAIM_BILLING_FINANCIAL_TOKENS


def _alias_tld_trailing_is_safe(text: str, after_tld: int) -> bool:
    """True when text after a domain TLD is empty or only a safe continuation.

    Safe continuations: legal entity suffixes, multi-part ccTLDs
    (``Amazon.co.uk``), and clean billing URL paths (``APPLE.COM/BILL``).
    Ignores trailing whitespace / ``,`` / ``.``. Arbitrary prose after the
    TLD (``Amazon.com All charges were refunded``) is unsafe.
    """
    i = after_tld
    n = len(text)
    while i < n and text[i] in _ALIAS_TLD_TRAILING_SKIP_CHARS:
        i += 1
    if i >= n:
        return True
    # Multi-part ccTLD continuation: ``.co.uk`` / ``.com.au``.
    if text[i] == ".":
        label_start = i + 1
        label_end = label_start
        while label_end < n and text[label_end].isalpha():
            label_end += 1
        if label_end > label_start and (
            text[label_start:label_end].casefold() in _ALIAS_COMMON_TLDS
        ):
            return _alias_tld_trailing_is_safe(text, label_end)
        # Lone trailing periods (``Amazon.com.``) are benign junk.
        j = i
        while j < n and text[j] == ".":
            j += 1
        while j < n and text[j] in _ALIAS_TLD_TRAILING_SKIP_CHARS:
            j += 1
        if j >= n:
            return True
        # Period then a legal suffix (``Amazon.com. Inc``) — rare but safe.
        i = j
    # Clean billing path: ``/BILL`` / ``/invoice``. A bare trailing slash
    # (``www.apple.com/``) is benign URL junk, same as end-of-string.
    if text[i] == "/":
        path_start = i + 1
        path_end = path_start
        while path_end < n and text[path_end].isalpha():
            path_end += 1
        if path_end == path_start:
            j = path_start
            while j < n and text[j] in _ALIAS_TLD_TRAILING_SKIP_CHARS:
                j += 1
            while j < n and text[j] == ".":
                j += 1
            while j < n and text[j] in _ALIAS_TLD_TRAILING_SKIP_CHARS:
                j += 1
            return j >= n
        if path_end > path_start and (
            text[path_start:path_end].casefold() in _ALIAS_DOMAIN_BILLING_PATHS
        ):
            j = path_end
            # Trailing slash after a billing path (``www.apple.com/bill/``)
            # is benign URL junk, same as a bare trailing slash on the TLD.
            while j < n and text[j] == "/":
                j += 1
            while j < n and text[j] in _ALIAS_TLD_TRAILING_SKIP_CHARS:
                j += 1
            while j < n and text[j] == ".":
                j += 1
            while j < n and text[j] in _ALIAS_TLD_TRAILING_SKIP_CHARS:
                j += 1
            return j >= n
        return False
    end = i
    while end < n and text[end].isalpha():
        end += 1
    if end == i:
        return False
    if text[i:end].casefold() not in _MERCHANT_COMPANY_SUFFIXES:
        return False
    j = end
    while j < n and text[j] in _ALIAS_TLD_TRAILING_SKIP_CHARS:
        j += 1
    while j < n and text[j] == ".":
        j += 1
    while j < n and text[j] in _ALIAS_TLD_TRAILING_SKIP_CHARS:
        j += 1
    return j >= n


def _alias_honorific_trailing_is_safe(text: str, after_period: int) -> bool:
    """True when honorific trailing text is 1–2 short proper-noun tokens.

    Accepts ``St. Louis`` / ``Dr. Pepper`` / ``Mt. Hood`` / ``Mr. Coffee``
    and the same names in any casing (``DR. PEPPER`` / ``ST. LOUIS``) plus
    an optional trailing store number (``Dr. Pepper 24`` / ``St. Louis 24``).
    Refuses clause / sentence structure (``Dr. All charges were refunded``,
    ``St. You were overcharged``), 3+ letterful trailing words, and financial /
    claim / billing / evidence keywords in proper-noun shape
    (``Dr. Observed Total``, ``Dr. Overcharge``, ``Dr. Premium``,
    ``Dr. Deductible``, ``Dr. Expense``).
    """
    rest = text[after_period:]
    if not rest:
        return True
    if rest.strip() == "":
        return True
    for ch in rest:
        if ch in "!?":
            return False
    tokens = rest.split()
    if not tokens:
        return True
    # Honorifics used as merchant names keep a space before the name
    # (``Dr. Pepper``). A glued letter immediately after the period is not
    # a place/person abbreviation form we carve out.
    if rest[0].isalpha():
        return False
    # Optional trailing store number after the proper-noun name(s).
    letterful: list[str] = []
    for token in tokens:
        core = token.rstrip(".,")
        if not core:
            return False
        if _ALIAS_HONORIFIC_TRAILING_STORE_NUM_RE.fullmatch(core) is not None:
            # Store numbers may only trail after at least one proper noun.
            if not letterful:
                return False
            continue
        letterful.append(core)
    if len(letterful) > _ALIAS_HONORIFIC_MAX_PROPER_NOUNS:
        return False
    if not letterful:
        return False
    for core in letterful:
        if _ALIAS_HONORIFIC_PROPER_NOUN_RE.fullmatch(core) is None:
            return False
        if _alias_token_is_claim_billing_financial(core):
            return False
    return True


def _alias_iso_spelling_is_titlecase(iso: str) -> bool:
    """True for ``Usd`` / ``Cad`` / ``Eur`` (first upper, remaining lower)."""
    return bool(iso) and iso[0].isupper() and iso[1:].islower()


# Verb stems whose -ed/-ing/-s inflections are financial claim wording
# (``reimbursed`` / ``overcharged`` / ``undercharged`` / ``overpaying`` …).
# Polarity prefixes (``over`` / ``under`` / …) compose with these bases so
# ``overbilled`` / ``overbilling`` refuse without enumerating each surface.
_ALIAS_FINANCIAL_INFLECTABLE_STEMS: frozenset[str] = frozenset(
    {
        "reimburse",
        "overcharge",
        "undercharge",
        "overpay",
        "underpay",
        "prepay",
        "repay",
        "charge",
        "bill",
        "refund",
        "credit",
        "debit",
        "deduct",
        "assess",
        "invoice",
        "prorate",
        "waive",
        "owe",
        "pay",
        "dispute",
        "settle",
        "debt",
        "tax",
        "bankrupt",
    }
)
_ALIAS_FINANCIAL_POLARITY_PREFIXES: tuple[str, ...] = (
    "over",
    "under",
    "pre",
    "re",
    "mis",
    "un",
    "non",
    "post",
)
_ALIAS_FINANCIAL_INFLECTION_TAILS: frozenset[str] = frozenset(
    {
        "",
        "d",
        "ed",
        "s",
        "es",
        "ing",
        "ment",
        "ments",
        "able",
        "ables",
        "ion",
        "ions",
        "ation",
        "ations",
        "or",
        "ors",
        "er",
        "ers",
        "cy",
        "cies",
    }
)
# Silent-e drop tails (``overcharge`` → ``overcharging``, ``reimburse`` →
# ``reimbursing``) and irregular paid participles.
_ALIAS_FINANCIAL_SILENT_E_TAILS: frozenset[str] = frozenset(
    {"ing", "ed", "er", "ers", "able", "ables"}
)
_ALIAS_FINANCIAL_IRREGULAR_FORMS: frozenset[str] = frozenset(
    {
        "overpaid",
        "underpaid",
        "prepaid",
        "postpaid",
        "repaid",
        "unpaid",
        "misspaid",
        "overpaying",
        "underpaying",
        "prepaying",
        "repaying",
    }
)


def _alias_token_matches_financial_stem(folded: str, stem: str) -> bool:
    """True when *folded* is *stem* plus an allowlisted inflection tail."""
    if folded.startswith(stem):
        rest = folded[len(stem) :]
        if rest in _ALIAS_FINANCIAL_INFLECTION_TAILS:
            return True
    # Silent-e drop before -ing/-ed (``overcharging`` / ``reimbursing``).
    if stem.endswith("e") and len(stem) > 2:
        base = stem[:-1]
        if folded.startswith(base):
            rest = folded[len(base) :]
            if rest in _ALIAS_FINANCIAL_SILENT_E_TAILS:
                return True
    return False


def _alias_strip_trailing_digits(token: str) -> str:
    """Strip trailing digits from an alphabetic stem (``Fee2`` → ``Fee``).

    Pure digit tokens and digit-leading fragments (``3M``, ``24``) are
    unchanged so ordinary merchants stay intact.
    """
    if not token:
        return token
    i = len(token)
    while i > 0 and token[i - 1].isdigit():
        i -= 1
    if i == 0 or i == len(token):
        return token
    prefix = token[:i]
    if prefix.isalpha():
        return prefix
    return token


def _alias_financial_token_candidates(token: str) -> tuple[str, ...]:
    """Casefolded stems for claim/billing checks, including digit-stripped."""
    folded = token.casefold()
    if not folded:
        return ()
    candidates = [folded]
    stripped = _alias_strip_trailing_digits(folded)
    if stripped != folded and stripped:
        candidates.append(stripped)
    # Preserve order; drop duplicates.
    seen: set[str] = set()
    out: list[str] = []
    for cand in candidates:
        if cand not in seen:
            seen.add(cand)
            out.append(cand)
    return tuple(out)


def _alias_folded_is_claim_billing_financial(folded: str) -> bool:
    """True when a casefolded stem is an exact/inflected claim/billing word."""
    if folded in _ALIAS_CLAIM_BILLING_FINANCIAL_TOKENS:
        return True
    if folded in _ALIAS_FINANCIAL_IRREGULAR_FORMS:
        return True
    for stem in _ALIAS_FINANCIAL_INFLECTABLE_STEMS:
        if _alias_token_matches_financial_stem(folded, stem):
            return True
    # Polarity prefix + base stem (``overbilled`` / ``underpaying``).
    for polar in _ALIAS_FINANCIAL_POLARITY_PREFIXES:
        if not folded.startswith(polar) or len(folded) <= len(polar):
            continue
        base = folded[len(polar) :]
        for stem in _ALIAS_FINANCIAL_INFLECTABLE_STEMS:
            if _alias_token_matches_financial_stem(base, stem):
                return True
            if _alias_token_matches_financial_stem(folded, polar + stem):
                return True
    return False


# Period / cadence stems that compose with billing nouns into uniform-case
# compounds (``MONTHLYFEE`` / ``monthlyfee`` / ``AnnualTotal``).
_ALIAS_BILLING_PERIOD_COMPOUND_STEMS: tuple[str, ...] = (
    "monthly",
    "annual",
    "yearly",
    "weekly",
    "daily",
    "hourly",
    "quarterly",
    "recurring",
)


def _alias_folded_has_billing_compound(folded: str) -> bool:
    """True when *folded* is a period+billing compound without CamelCase breaks.

    Catches ``monthlyfee`` / ``MONTHLYFEE`` / ``annualtotal2`` the same way
    CamelCase splitting catches ``MonthlyFee``.
    """
    for period in sorted(_ALIAS_BILLING_PERIOD_COMPOUND_STEMS, key=len, reverse=True):
        if not folded.startswith(period) or len(folded) <= len(period):
            continue
        rest = _alias_strip_trailing_digits(folded[len(period) :])
        if rest and _alias_folded_is_claim_billing_financial(rest):
            return True
    return False


def _alias_token_is_claim_billing_financial(token: str) -> bool:
    """True when *token* is an exact or inflected claim/billing financial word.

    Trailing digits on alphabetic stems are stripped (``Fee2`` / ``Billing22`` /
    ``Charge2``) so digit-suffixed billing tokens refuse like bare ``Fee``.
    Uniform-case compounds (``MONTHLYFEE`` / ``monthlyfee``) refuse like
    CamelCase ``MonthlyFee``.
    """
    for cand in _alias_financial_token_candidates(token):
        if _alias_folded_is_claim_billing_financial(cand):
            return True
        if _alias_folded_has_billing_compound(cand):
            return True
    # CamelCase compounds (``MonthlyFee`` / ``AnnualTotal`` / ``MonthlyFee2``).
    for part in _split_camel_case_word(token):
        for cand in _alias_financial_token_candidates(part):
            if _alias_folded_is_claim_billing_financial(cand):
                return True
    return False


_ALIAS_TRAILING_TOKEN_SPLIT_RE = re.compile(r"[^\W_]+", re.UNICODE)


# Single-character punctuation / whitespace separators collapsed inside
# fee-fragment initialisms (``F.E`` / ``F_E`` / ``F|E`` / ``F\\E`` /
# ``F/E`` / ``F-E`` / ``F E``). Multi-letter abbreviations (``A/B`` /
# ``R/D`` / ``AT/T``) stay intact because each side of the sep must be a
# single letter.
# Include ``:`` / ``&`` / ``+`` / ``*`` so ``F:E:E`` / ``F&E&E`` /
# ``F+E+E`` / ``F*E*E`` collapse like ``F.E.E``.
_ALIAS_FEE_FRAGMENT_SEP_CLASS = r"[\s/.\-_\\|&:+*]"
_ALIAS_FEE_FRAGMENT_INITIALISM_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?:[A-Za-z]{_ALIAS_FEE_FRAGMENT_SEP_CLASS}+)"
    rf"{{1,}}[A-Za-z]\.?(?![A-Za-z0-9])"
)


def _alias_collapse_dotted_initialism(text: str) -> str:
    """Collapse fragmented letter initialisms into joined letters.

    Structurally normalizes every single-character punctuation/whitespace
    separator (``[\\s/.\\-_\\\\|]+``) between single letters so fee fragments
    refuse uniformly: dotted (``F.E.E.`` / ``F.E``), hyphenated (``F-E-E`` /
    ``F-E``), slash (``F/E`` / ``F/E/E/E``), underscore (``F_E``), pipe
    (``F|E``), backslash (``F\\E``), and spaced (``F E E`` / ``F  E``).
    Two-letter fragments (``F/E``) are included so short fee-stem prefixes
    are visible to the billing check (P3-4). Multi-letter abbreviations
    (``A/B`` / ``R/D`` / ``AT/T``) are not single-letter runs and stay
    intact. A lone honorific ``A.`` is not joined (needs ≥2 letters).
    """
    return _ALIAS_FEE_FRAGMENT_INITIALISM_RE.sub(
        lambda match: re.sub(r"[^A-Za-z]", "", match.group(0)),
        text,
    )


# Compact billing stems whose single-letter fragments / repeated-letter
# pads are treated as fee-fragment obfuscation (``F/E`` → ``fe``,
# ``F/E/E/E`` → ``feee`` → ``fee``). Longer stems stay exact-match only so
# ordinary abbreviations (``A/B``, ``R/D``, ``AT/T``) are not swept in.
_ALIAS_BILLING_FRAGMENT_STEMS: frozenset[str] = frozenset(
    {
        "fee",
        "fees",
        "tax",
        "vat",
        "pay",
        "due",
        "net",
        "tip",
        "bill",
        "cost",
    }
)


def _alias_folded_matches_repeated_letter_stem(folded: str, stem: str) -> bool:
    """True when *folded* is *stem* with optional consecutive letter repeats.

    ``feee`` / ``ffeeee`` match ``fee`` via ``f+e+e+``; plain ``fe`` does
    not (each stem letter must appear at least once, in order, consuming
    the whole token). Consecutive identical stem letters
    (``fee`` → ``e+e+``) still require that many minimum occurrences.
    """
    if not folded.isalpha() or not stem.isalpha():
        return False
    pattern = "".join(f"{re.escape(ch)}+" for ch in stem)
    return re.fullmatch(pattern, folded) is not None


def _alias_folded_is_billing_fragment(folded: str) -> bool:
    """True when *folded* is a compact billing stem, pad, or short prefix.

    Handles ``fee``, repeated-letter pads (``feee``), and two-letter
    prefixes of compact stems (``fe`` from ``F/E``) without treating
    ordinary two-letter abbreviations (``ab`` / ``rd``) as billing.
    """
    if not folded.isalpha():
        return False
    if folded in _ALIAS_BILLING_FRAGMENT_STEMS:
        return True
    for stem in _ALIAS_BILLING_FRAGMENT_STEMS:
        if _alias_folded_matches_repeated_letter_stem(folded, stem):
            return True
        # Proper prefix within one letter of a short stem (``fe`` → ``fee``).
        if (
            3 <= len(stem) <= 4
            and len(folded) >= 2
            and len(folded) >= len(stem) - 1
            and len(folded) < len(stem)
            and stem.startswith(folded)
        ):
            return True
    return False


def _alias_trailing_has_claim_billing_token(after: str) -> bool:
    """True when any token in *after* is a claim/billing keyword.

    Tokenizes on punctuation / hyphens / parentheses so ``(Fee)`` /
    ``(Fee2)`` and ``Monthly-Fee`` refuse like bare ``Fee`` (P3-4). Also
    collapses dotted / slash / spaced initialisms (``(F.E.E.)`` /
    ``(F/E)`` / ``(F/E/E/E)`` → ``fee`` / ``fe`` / ``feee``) and CamelCase
    compounds (``MonthlyFee``), and strips trailing digits on alphabetic
    stems (``Fee2`` / ``Billing2`` / ``Charge2``). Fragment pads and short
    prefixes of compact billing stems refuse; ordinary abbreviations such
    as ``A/B`` / ``R/D`` / ``AT/T`` stay intact.
    """
    collapsed = _alias_collapse_dotted_initialism(after)
    for token in _ALIAS_TRAILING_TOKEN_SPLIT_RE.findall(collapsed):
        if _alias_token_is_claim_billing_financial(token):
            return True
        if _alias_folded_is_billing_fragment(token.casefold()):
            return True
    return False


def _alias_has_obfuscated_fee_fragment(text: str) -> bool:
    """True when *text* embeds a separator-obfuscated billing initialism.

    Catches bare / standalone fragments such as ``(F+E+E)`` / ``(F*E*E)`` /
    ``F.E.E`` / ``F/E`` anywhere in the alias. Glued brand trailing
    operators (``Disney+`` / ``C++``) and multi-letter abbreviations
    (``A/B`` / ``AT/T``) stay intact because they either lack
    letter-sep-letter shape or collapse to a non-billing stem. Plain
    ``Fee`` / ``Acme Fee`` are not obfuscated initialisms and stay for
    other gates.
    """
    for match in _ALIAS_FEE_FRAGMENT_INITIALISM_RE.finditer(text):
        collapsed = re.sub(r"[^A-Za-z]", "", match.group(0))
        if _alias_folded_is_billing_fragment(collapsed.casefold()):
            return True
    return False


def _alias_currency_letter_suffix_is_money(
    iso: str, suffix: str, after: str
) -> bool:
    """True when digit+ISO+letters is a money surface, not ordinary merchant.

    Fail-closed: refuse every digit+ISO+letters surface unless it is an
    exact allowlisted ordinary merchant word with Titlecase ISO stem and
    lowercase letter tail (``12 Cadence``, ``9 Audible``, ``Eurostore``).
    Allowlisted stems still refuse when any trailing token is a financial /
    claim / billing / period keyword (``12 Cadence Total`` / ``999 Cadence
    Fee`` / ``9 Audible Monthly`` / ``51 Eurostore Total``). Plural
    ``Euros`` after a digit always refuses. Singular ``Euro`` after a digit
    refuses unless followed only by an explicit allowlisted retail/venue
    noun at end-of-alias (``1 Euro Shop``). Arbitrary trailing words
    (``999 Euro Total`` / ``999 Euro\\xa0Total`` / ``50 Euro Refund``)
    refuse. Compounds / plurals / mixed casing (``UsdMonthlyFee``,
    ``Cadfees``, ``USDMonthly``) always refuse.
    """
    word = f"{iso}{suffix}".casefold()
    if word in _ALIAS_BARE_CURRENCY_NAME_WORDS:
        # Plural ``Euros`` after a digit is always a money surface.
        if word == "euros":
            return True
        # Singular ``Euro`` after a digit is money unless followed only by
        # one allowlisted retail/venue noun (Unicode whitespace ok).
        match = _ALIAS_EURO_MERCHANT_NOUN_AFTER_RE.fullmatch(after)
        if match is None:
            return True
        return match.group(1).casefold() not in _ALIAS_EURO_MERCHANT_NOUNS
    if (
        _alias_iso_spelling_is_titlecase(iso)
        and suffix.islower()
        and word in _ALIAS_ISO_ORDINARY_MERCHANT_WORDS
    ):
        # Allowlisted ordinary merchant stems still refuse trailing
        # claim / billing / period tokens (shared financial denylist).
        return _alias_trailing_has_claim_billing_token(after)
    return True


# Subject / host glues that compose with short money verbs (``youpay`` /
# ``theypaid``). Keeps accidental suffixes (``coffee``/``fee``, ``internet``/
# ``net``) from firing while ``YOUPAYUSD999`` refuses.
_ALIAS_MONEY_VERB_SUBJECT_GLUES: frozenset[str] = frozenset(
    {
        "you",
        "they",
        "we",
        "i",
        "he",
        "she",
        "it",
        "who",
        "customer",
        "customers",
        "user",
        "users",
        "buyer",
        "buyers",
        "payer",
        "payers",
        "client",
        "clients",
    }
)
# Commercial / placeholder hosts that compose with an ISO code as a fabricated
# money embedding (``SHOPEUR`` / ``ACMECAD``). Ordinary lexemes that merely
# end in ISO letters (``COIFFEUR`` / ``CHEVRON``) are not in this set.
_ALIAS_SEPARABLE_ISO_HOST_STEMS: frozenset[str] = frozenset(
    set(_ALIAS_EURO_MERCHANT_NOUNS)
    | set(_ALIAS_CURRENCY_MONEY_LETTER_PREFIXES)
    | {
        "acme",
        "mega",
        "mini",
        "super",
        "hyper",
        "ultra",
        "mall",
        "depot",
        "plaza",
        "center",
        "centre",
        "world",
        "global",
        "best",
        "top",
        "pro",
        "max",
        "big",
        "buy",
        "cart",
        "deal",
        "sale",
        "promo",
        "gift",
        "club",
        "prime",
        "express",
        "direct",
        "online",
        "digital",
        "mobile",
        "smart",
        "quick",
        "fast",
        "easy",
        "value",
        "budget",
        "cheap",
        "free",
        "dollar",
        "pound",
        "yen",
        "franc",
        "money",
        "cash",
        "wallet",
        "vault",
        "new",
        "old",
        "hot",
        "cool",
    }
)
# Ordinary lexemes whose letters merely end in an ISO code (coincidental).
# ALLCAPS forms of French -eur occupations and similar nouns live here;
# Titlecase forms also accept via morphological checks below. Casefolded
# incidental merchants (``iron`` / ``disk``) stay accepted in every casing
# without reopening short fabricated hosts (``xeur`` / ``xEUR``).
_ALIAS_ISO_ORDINARY_EMBEDDED_WORDS: frozenset[str] = frozenset(
    {
        "coiffeur",
        "chauffeur",
        "traiteur",
        "fleur",
        "chevron",
        "iron",
        "disk",
        "disc",
        "pantry",
        # Single-letter / short ISO-prefix incidental merchants (``Risk`` /
        # ``RISK`` / ``Fisk`` / ``FISK`` / ``Tron`` / ``TRON`` / ``Baron`` /
        # ``BARON``). Case must not change the money decision for these
        # ordinary lexemes.
        "risk",
        "fisk",
        "tron",
        "baron",
        # RON-ending ordinary merchants (``Heron`` / ``HERON`` / ``Apron`` /
        # ``APRON`` / ``Blue Apron``) — casing must not change the money
        # decision for these incidental lexemes.
        "heron",
        "apron",
    }
)


def _alias_prefix_has_money_verb(prefix: str) -> bool:
    """True when *prefix* is or ends with a money-verb letter prefix.

    Exact ``paidusd999`` and host-glued ``youpaidusd999`` / ``youpayusd999``
    both refuse. Short verbs (``fee`` / ``net`` / ``tax`` / ``pay``) fire on
    suffix match only after a subject/host glue so ordinary words like
    ``coffee`` / ``internet`` are not false hits.
    """
    folded = prefix.casefold()
    if not folded:
        return False
    if folded in _ALIAS_CURRENCY_MONEY_LETTER_PREFIXES:
        return True
    # Longest-first so ``paying`` wins over ``pay``.
    for verb in sorted(
        _ALIAS_CURRENCY_MONEY_LETTER_PREFIXES, key=len, reverse=True
    ):
        if len(folded) <= len(verb) or not folded.endswith(verb):
            continue
        before = folded[: -len(verb)]
        if not before or not before[-1].isalpha():
            continue
        if len(verb) < 4:
            if (
                before in _ALIAS_MONEY_VERB_SUBJECT_GLUES
                or before in _ALIAS_CURRENCY_MONEY_LETTER_PREFIXES
            ):
                return True
            continue
        return True
    return False


def _alias_letter_run_is_uniform_case(text: str) -> bool:
    """True for ALLCAPS, alllower, or Titlecase alphabetic runs."""
    if not text or not text.isalpha():
        return False
    if text.isupper() or text.islower():
        return True
    return text[0].isupper() and text[1:].islower()


def _alias_whole_is_ordinary_iso_embedded(
    whole: str, prefix: str, iso: str
) -> bool:
    """True when letter-run+ISO is an ordinary lexeme, not a currency embed.

    Covers allowlisted ordinary words (``COIFFEUR`` / ``CHEVRON`` / ``FLEUR`` /
    ``Iron`` / ``IRON`` / ``iron`` / ``Risk`` / ``RISK``), Titlecase incidental
    endings still not on the allowlist, and Titlecase French ``-eur``
    occupations (``Coiffeur`` / ``Chauffeur`` / ``Traiteur``) whose peeled
    prefix is not a separable commercial host. Short fabricated hosts
    (``xEUR`` / ``XEUR``) stay out.
    """
    folded = whole.casefold()
    if folded in _ALIAS_ISO_ORDINARY_EMBEDDED_WORDS:
        return True
    # Titlecase incidental (single-letter prefix on a proper-noun-shaped
    # lexeme). Short fabricated hosts like ``XEUR`` are not Titlecase.
    if (
        len(prefix) == 1
        and whole[0].isupper()
        and len(whole) > 1
        and whole[1:].islower()
    ):
        return True
    # French -eur occupations in any uniform casing (``Tailleur`` /
    # ``TAILLEUR`` / ``tailleur``), not separable hosts like Shop+EUR.
    # Case must not change the money decision for these ordinary lexemes.
    if (
        iso.casefold() == "eur"
        and len(prefix) >= 4
        and _alias_letter_run_is_uniform_case(whole)
        and prefix.casefold() not in _ALIAS_SEPARABLE_ISO_HOST_STEMS
    ):
        return True
    return False


def _alias_letter_prefix_iso_is_money(prefix: str, iso: str) -> bool:
    """True when letter-run+ISO+digit is a money surface, not an ordinary word.

    - Money-verb prefixes (``paidusd999`` / ``youpayusd999`` /
      ``balanceusd999`` / ``debitedusd999`` / ``paymentusd999``) always refuse.
    - Separable commercial hosts glued to an ISO (``SHOPEUR`` / ``ACMECAD``)
      refuse.
    - Short fabricated hosts (``xEUR`` / ``XEUR``) refuse.
    - Mixed-case ISO embeddings (``ShopEUR`` / ``shopEUR``) refuse.
    - Otherwise ISO codes match **whole tokens** only: a multi-letter
      uniform-case lexeme that merely ends in ISO letters
      (``Citron`` / ``Country`` / ``Tailleur`` / ``TAILLEUR`` / ``Iron`` /
      ``COIFFEUR``) is an ordinary merchant word in every casing — not a
      peeled currency amount. Money-verb / separable-host glue still refuses.
    """
    if _alias_prefix_has_money_verb(prefix):
        return True
    if prefix.casefold() in _ALIAS_SEPARABLE_ISO_HOST_STEMS:
        return True
    whole = f"{prefix}{iso}"
    if not _alias_letter_run_is_uniform_case(whole):
        return True
    # Allowlisted / morphological ordinary embeds (``Iron`` / ``Disk`` /
    # ``Risk`` / French ``-eur``) before the short-host gate so single-letter
    # ISO peels inside those lexemes are not treated as fabricated ``xEUR``.
    if _alias_whole_is_ordinary_iso_embedded(whole, prefix, iso):
        return False
    # Uniform-case short fabricated hosts (``XEUR`` / ``xeur``).
    if len(prefix) <= 1:
        return True
    # Whole-token rule: remaining multi-letter letter+ISO is an ordinary
    # lexeme (``Citron`` / ``Country`` / ``Tailleur`` / ``TAILLEUR``), not a
    # peeled currency amount.
    return False


def _alias_iso_digit_bridges_are_merchant_nouns(words: Sequence[str]) -> bool:
    """True when every alphabetic bridge token is an ordinary venue noun.

    Used so ``USD Cafe 12`` / ``EUR Shop 24`` stay intact while any
    billing/tax/money label bridge (``USD tax999`` / ``USDtip999`` /
    ``999 vat USD``) refuses without maintaining a closed synonym list.
    """
    if not words:
        return False
    return all(
        word.casefold() in _ALIAS_ISO_DIGIT_BRIDGE_MERCHANT_NOUNS for word in words
    )


def _alias_scan_alpha_bridge_tokens(
    text: str, start: int, end: int
) -> Optional[tuple[list[str], int]]:
    """Scan up to four alphabetic tokens forward from *start* toward *end*.

    Returns ``(tokens, next_index)`` when 1–4 letter tokens are found with
    only non-alnum separators between them (glued = zero-width sep). Returns
    ``None`` when the span is empty, hits a digit early, exceeds caps, or
    contains no letters. *next_index* is the first index after the last
    token (already advanced past trailing separators).

    Always advances the scan index: Unicode characters that are alphanumeric
    but neither digits nor letters (e.g. ``〇`` / circled numbers) are skipped
    one code point at a time so the scanner cannot spin forever.
    """
    tokens: list[str] = []
    i = start
    while i < end and not text[i].isalnum():
        i += 1
    while i < end and len(tokens) < _ALIAS_ISO_DIGIT_BRIDGE_MAX_TOKENS:
        if text[i].isdigit():
            break
        if not text[i].isalpha():
            # Skip separators; always advance past alnum non-letters so
            # ``isalnum ∧ ¬isalpha ∧ ¬isdigit`` cannot revisit the same index.
            if text[i].isalnum():
                i += 1
                continue
            while i < end and not text[i].isalnum():
                i += 1
            continue
        j = i
        while j < end and text[j].isalpha():
            j += 1
        if j - i > _ALIAS_ISO_DIGIT_BRIDGE_MAX_TOKEN_LEN:
            return None
        tokens.append(text[i:j])
        i = j
        while i < end and not text[i].isalnum():
            i += 1
    if not tokens:
        return None
    return tokens, i


def _alias_iso_code_at(text: str, index: int) -> Optional[str]:
    """Return the ISO code if *index* starts a known standalone 3-letter code.

    Requires non-alnum (or start) on the left and non-letter on the right so
    interior peels of longer tokens (``AUD`` in ``Audi``, ``EUR`` in
    ``Eurostar``) are not treated as currency codes. Glued
    ``USDtax999`` is handled by ``_alias_has_glued_iso_label_digit``.
    """
    if index < 0 or index + 3 > len(text):
        return None
    if index > 0 and text[index - 1].isalnum():
        return None
    candidate = text[index : index + 3]
    if not candidate.isalpha():
        return None
    if candidate.upper() not in KNOWN_ISO4217_CODES:
        return None
    after = index + 3
    if after < len(text) and text[after].isalpha():
        return None
    return candidate


# Billing / money labels that may follow a leading ISO in a glued
# ``ISO``+label+digit surface (``USDtax999`` / ``EURfee12``). Ordinary
# brand continuations (``Eurostar`` / ``Euronics`` / ``AudiA``) are not
# in this set and stay intact when glued to a store number.
_ALIAS_GLUED_ISO_BILLING_LABELS: frozenset[str] = frozenset(
    {
        "tax",
        "taxes",
        "tip",
        "tips",
        "fee",
        "fees",
        "vat",
        "levy",
        "levies",
        "duty",
        "duties",
        "excise",
        "due",
        "dues",
        "cost",
        "costs",
        "price",
        "prices",
        "amount",
        "amounts",
        "amt",
        "bill",
        "bills",
        "charge",
        "charges",
        "debit",
        "debits",
        "credit",
        "credits",
        "balance",
        "balances",
        "payment",
        "payments",
        "refund",
        "refunds",
        "total",
        "totals",
        "net",
        "gross",
        "owe",
        "owed",
        "owing",
        "paid",
        "pay",
        "royalty",
        "royalties",
        "surcharge",
        "surcharges",
        "toll",
        "tolls",
        "fare",
        "fares",
        "tariff",
        "tariffs",
        "premium",
        "premiums",
        "penalty",
        "penalties",
        "fine",
        "fines",
        "interest",
        "commission",
        "commissions",
    }
)


def _alias_has_glued_iso_label_digit(text: str) -> bool:
    """True for glued ``ISO`` + billing label + digit (``USDtax999``).

    Distinct from interior peels of ordinary words (``Eurostar 24`` /
    ``Eurostar24`` / ``Audi A4`` / ``AudiA4`` / ``Euronics24``): those are
    brands whose letters merely begin with an ISO trigram. ``USDtax999`` /
    ``USDexcise999`` are an ISO code prefix of a letter run whose remnant
    is a billing/money label that butts directly into digits. Allowlisted
    ordinary merchant words (``euronics`` / ``eurostar`` / ``audia``) also
    stay intact.
    """
    n = len(text)
    i = 0
    while i < n:
        if not text[i].isalpha():
            i += 1
            continue
        if i > 0 and text[i - 1].isalnum():
            i += 1
            continue
        j = i
        while j < n and text[j].isalpha():
            j += 1
        # Letter run must be immediately followed by a digit.
        if j >= n or not text[j].isdigit():
            i = j if j > i else i + 1
            continue
        if j - i > 3 and text[i : i + 3].upper() in KNOWN_ISO4217_CODES:
            whole = text[i:j].casefold()
            if whole in _ALIAS_ISO_ORDINARY_MERCHANT_WORDS:
                i = j if j > i else i + 1
                continue
            if whole in _ALIAS_ISO_ORDINARY_EMBEDDED_WORDS:
                i = j if j > i else i + 1
                continue
            remnant = text[i + 3 : j].casefold()
            # Billing label after a leading ISO → money surface.
            if remnant in _ALIAS_GLUED_ISO_BILLING_LABELS:
                return True
            # Separable commercial hosts glued after ISO (``USDshop999``).
            if remnant in _ALIAS_SEPARABLE_ISO_HOST_STEMS:
                return True
            # Accidental ISO prefix of a longer brand (``Eurostar`` /
            # ``AudiA`` / ``Euronics``) — not a money surface.
            i = j if j > i else i + 1
            continue
        i = j if j > i else i + 1
    return False


def _alias_token_has_trailing_iso(token: str) -> bool:
    """True when *token* is ``<label><ISO>`` with a non-empty alphabetic label.

    Closes glued digit→label→ISO surfaces (``999tipUSD`` / ``999levyUSD``)
    where the ISO is fused onto the billing label in one letter run.
    """
    if len(token) <= 3 or not token.isalpha():
        return False
    return token[-3:].upper() in KNOWN_ISO4217_CODES


def _alias_has_structural_iso_alpha_digit_bridge(text: str) -> bool:
    """True for structural ISO↔digit alphabetic bridges (any label family).

    Linear O(n) scan — no open regex quantifiers — covering glued and
    spaced forms in either order (``USD tax999`` / ``USDtip999`` /
    ``999 vat USD`` / ``999levyUSD`` / ``USD royalty999``) without
    enumerating billing synonyms. Ordinary venue nouns between an ISO
    code and a trailing store number (``USD Cafe 12``) are carved out on
    the ISO→digit arm only; digit→ISO bridges always refuse.
    """
    n = len(text)
    i = 0
    while i < n:
        # Digit run → alphabetic bridge → ISO (spaced or glued).
        if text[i].isdigit():
            j = i
            while j < n and (text[j].isdigit() or text[j] in ".,"):
                j += 1
            bridged = _alias_scan_alpha_bridge_tokens(text, j, n)
            tokens: list[str] = []
            after = j
            if bridged is not None:
                tokens, after = bridged
            # Spaced ``999 tax USD`` / ``999 payable in USD today`` /
            # ``999 payable at the counter in USD`` / long filler runs like
            # ``999 a b c … u USD``: any bridge token may be the ISO (not
            # only the final token). Continue past the short bridge window
            # across the full remaining clause in true O(n): each window's
            # tokens are examined once (running checks; no cumulative
            # re-scan of prior windows), and each call advances ``cursor``.
            cursor = after
            while True:
                if any(
                    token.upper() in KNOWN_ISO4217_CODES for token in tokens
                ):
                    return True
                if any(_alias_token_has_trailing_iso(token) for token in tokens):
                    return True
                if _alias_iso_code_at(text, cursor) is not None:
                    return True
                more = _alias_scan_alpha_bridge_tokens(text, cursor, n)
                if more is None:
                    break
                tokens, cursor = more
                if not tokens:
                    break
                # Stop if a digit appears before further letters — handled
                # by the outer digit-run scan.
            i = j
            continue
        # ISO → alphabetic bridge → digit.
        iso = _alias_iso_code_at(text, i)
        if iso is not None:
            after_iso = i + 3
            # Direct sep+digit is handled by the main amount regex; here
            # require at least one alphabetic bridge token.
            bridged = _alias_scan_alpha_bridge_tokens(text, after_iso, n)
            if bridged is not None:
                tokens, after = bridged
                k = after
                while k < n and not text[k].isalnum():
                    k += 1
                if k < n and text[k].isdigit():
                    if not _alias_iso_digit_bridges_are_merchant_nouns(tokens):
                        return True
            i = after_iso
            continue
        i += 1
    return False


def _alias_has_disallowed_currency_code_amount(text: str) -> bool:
    """True when *text* embeds a digit↔ISO money surface (not ordinary words)."""
    for match in _ALIAS_CURRENCY_LETTER_PREFIX_ISO_RE.finditer(text):
        if _alias_letter_prefix_iso_is_money(
            match.group("money_prefix"), match.group("prefix_iso")
        ):
            return True
    if _alias_has_structural_iso_alpha_digit_bridge(text):
        return True
    if _alias_has_glued_iso_label_digit(text):
        return True
    for match in _ALIAS_CURRENCY_CODE_AMOUNT_RE.finditer(text):
        iso = match.group("iso_code")
        suffix = match.group("iso_suffix")
        if iso is None:
            # ISO-before-digit arm.
            return True
        if suffix is None or suffix == "":
            # Bare ISO after amount / prep run (``999 in USD``).
            return True
        if _alias_currency_letter_suffix_is_money(
            iso, suffix, text[match.end() :]
        ):
            return True
    return False


def _alias_domain_label_end(text: str, start: int) -> int:
    """Return end index of an LDH DNS label starting at *start*.

    Accepts letters, digits, and interior hyphens (``t-mobile``, ``3m``,
    ``7-eleven``) so ordinary merchant domains stay intact. Labels may not
    start or end with a hyphen.
    """
    n = len(text)
    if start >= n:
        return start
    if not (text[start].isalpha() or text[start].isdigit()):
        return start
    end = start + 1
    while end < n and (
        text[end].isalpha() or text[end].isdigit() or text[end] == "-"
    ):
        end += 1
    # Trim trailing hyphens so ``shop-.com`` does not consume the hyphen.
    while end > start and text[end - 1] == "-":
        end -= 1
    return end


def _alias_domain_labels_then_tld_end(text: str, start: int) -> int:
    """Return end of ``label(.label)*.tld`` starting at *start*, or -1.

    Accepts multi-label hosts (``store.apple.com`` / ``www.t-mobile.com``).
    """
    i = start
    n = len(text)
    saw_label = False
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            return -1
        label_end = _alias_domain_label_end(text, i)
        if label_end == i:
            return -1
        label = text[i:label_end]
        saw_label = True
        if label_end < n and text[label_end] == ".":
            # More labels / TLD follow.
            next_start = label_end + 1
            next_end = _alias_domain_label_end(text, next_start)
            if next_end == next_start:
                return -1
            next_label = text[next_start:next_end]
            if next_label.casefold() in _ALIAS_COMMON_TLDS:
                # This label was the final host label; next is TLD.
                if not _alias_tld_trailing_is_safe(text, next_end):
                    return -1
                return next_end
            # Intermediate host label — continue.
            i = label_end + 1
            continue
        # No trailing period: final token must itself be a TLD after at least
        # one prior host label (``Amazon.com`` handled by caller).
        if saw_label and label.casefold() in _ALIAS_COMMON_TLDS:
            if not _alias_tld_trailing_is_safe(text, label_end):
                return -1
            return label_end
        return -1
    return -1


def _alias_www_host_trailing_is_safe(text: str, after_www_period: int) -> bool:
    """True when ``www.<label>.<tld>…`` continues as a safe domain merchant.

    Accepts ``www.amazon.com`` / ``www.apple.com/bill`` / ``www.shop.co.uk`` /
    ``www.t-mobile.com`` / ``www.3m.com`` / ``www.7-eleven.com``. Arbitrary
    prose after the host (``www.amazon.com All charges…``) refuses.
    """
    return _alias_domain_labels_then_tld_end(text, after_www_period) >= 0


# Past-participle / cleared-state verbs that turn a colon clause into a
# financial claim sentence (``All charges were refunded``).
_ALIAS_FINANCIAL_SENTENCE_PARTICIPLES: frozenset[str] = frozenset(
    {
        "refunded",
        "reimbursed",
        "voided",
        "reversed",
        "credited",
        "debited",
        "waived",
        "forgiven",
        "cancelled",
        "canceled",
        "disputed",
        "settled",
        "cleared",
        "charged",
        "billed",
        "overcharged",
        "undercharged",
        "overbilled",
        "underbilled",
        "declined",
        "declining",
        "rejected",
        "rejecting",
        "approved",
        "approving",
        "approve",
        "approves",
        "accepted",
        "accepting",
        "accept",
        "accepts",
        "failed",
        "failing",
        "fail",
        "fails",
        "succeeded",
        "succeeding",
        "success",
        "successful",
        "denied",
        "denying",
        "deny",
        "denies",
        "authorized",
        "authorised",
        "authorizing",
        "authorising",
        "completed",
        "completing",
        "complete",
        "completes",
        # Payment / refund outcomes (``payment was received`` /
        # ``payment bounced`` / ``transfer cleared``).
        "received",
        "receiving",
        "receive",
        "receives",
        "bounced",
        "bouncing",
        "bounce",
        "bounces",
        "landed",
        "landing",
        "arrived",
        "arriving",
        "arrive",
        "arrives",
    }
)
_ALIAS_FINANCIAL_SENTENCE_OBJECTS: frozenset[str] = frozenset(
    {
        "payment",
        "payments",
        "charge",
        "charges",
        "refund",
        "refunds",
        "transfer",
        "transfers",
        "transaction",
        "transactions",
        "debit",
        "debits",
        "credit",
        "credits",
    }
)
# Light fillers that may thinly qualify a bare refund/status claim
# (``got refunded`` / ``just approved`` / ``has been refunded`` /
# ``Refunded yesterday`` / ``Refunded last week``) without introducing a
# full clause. Relative-time / calendar words stay fillers so they do not
# break thin status peels.
_ALIAS_FINANCIAL_STATUS_FILLERS: frozenset[str] = frozenset(
    {
        "got",
        "get",
        "gets",
        "getting",
        "gotten",
        "was",
        "were",
        "is",
        "are",
        "been",
        "be",
        "being",
        "has",
        "have",
        "had",
        "having",
        "just",
        "already",
        "fully",
        "still",
        "now",
        "today",
        "yesterday",
        "tomorrow",
        "tonight",
        "recently",
        "earlier",
        "previously",
        "overnight",
        "successfully",
        "partially",
        "completely",
        "a",
        "an",
        "the",
        "this",
        "that",
        "last",
        "next",
        "past",
        "prior",
        "ago",
        "since",
        "before",
        "after",
        "later",
        "soon",
        "day",
        "days",
        "week",
        "weeks",
        "weekday",
        "weekdays",
        "weekend",
        "weekends",
        "month",
        "months",
        "year",
        "years",
        "morning",
        "evening",
        "afternoon",
        "night",
        "nights",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    }
)
_ALIAS_FINANCIAL_STATUS_SUBJECTS: frozenset[str] = frozenset(
    {"we", "you", "they", "i", "he", "she", "it", "your", "our"}
)
_ALIAS_FINANCIAL_STRONG_STEMS: tuple[str, ...] = (
    "refund",
    "reimburse",
    "decline",
    "reject",
    "approve",
    "accept",
    "fail",
    "deny",
    "bounce",
    "receiv",
)
# Thin status peels use payment-outcome verbs only — not brand adjectives
# like ``complete`` / ``success`` that appear in ordinary merchant names
# (``Complete Care`` / ``Success Academy``).
_ALIAS_THIN_FINANCIAL_STATUS_TOKENS: frozenset[str] = frozenset(
    {
        "refunded",
        "refunding",
        "refund",
        "refunds",
        "reimbursed",
        "reimbursing",
        "reimburse",
        "reimburses",
        "declined",
        "declining",
        "decline",
        "declines",
        "rejected",
        "rejecting",
        "reject",
        "rejects",
        "approved",
        "approving",
        "approve",
        "approves",
        "accepted",
        "accepting",
        "accept",
        "accepts",
        "failed",
        "failing",
        "fail",
        "fails",
        "denied",
        "denying",
        "deny",
        "denies",
        "voided",
        "reversed",
        "waived",
        "forgiven",
        "cancelled",
        "canceled",
        "disputed",
        "settled",
        "cleared",
        "charged",
        "billed",
        "overcharged",
        "undercharged",
        "received",
        "receiving",
        "receive",
        "receives",
        "bounced",
        "bouncing",
        "bounce",
        "bounces",
        "landed",
        "landing",
        "arrived",
        "arriving",
        "authorized",
        "authorised",
        "authorizing",
        "authorising",
    }
)


def _alias_token_is_strong_financial_status(token: str) -> bool:
    """True when *token* is a strong refund / payment-status verb form.

    Used by thin status peels — brand adjectives ``complete`` / ``success``
    are intentionally excluded so ``Complete Care`` / ``Success Academy``
    stay intact. Full financial-sentence detection consults the broader
    participle set separately.
    """
    if token in _ALIAS_THIN_FINANCIAL_STATUS_TOKENS:
        return True
    return any(
        _alias_token_matches_financial_stem(token, stem)
        for stem in _ALIAS_FINANCIAL_STRONG_STEMS
    )


def _alias_token_is_financial_sentence_participle(token: str) -> bool:
    """True when *token* is a financial-sentence participle / outcome verb."""
    if token in _ALIAS_FINANCIAL_SENTENCE_PARTICIPLES:
        return True
    if token in _ALIAS_THIN_FINANCIAL_STATUS_TOKENS:
        return True
    return any(
        _alias_token_matches_financial_stem(token, stem)
        for stem in _ALIAS_FINANCIAL_STRONG_STEMS
    )


def _alias_tokens_are_thin_financial_status(tokens: Sequence[str]) -> bool:
    """True when *tokens* are only fillers/subjects + strong status verbs.

    Matches ``refunded`` / ``got refunded`` / ``just approved`` /
    ``has been declined`` / ``was refunding``. Named financial objects
    (``charges`` / ``payment``) are not thin — those fuller clauses stay
    on the object/subject paths. Ordinary merchant tokens (``Acme`` /
    ``Blue`` / ``Bottle`` / ``Billing``) fail closed so space-separated
    peels never treat a merchant stem as a status claim.
    """
    if not tokens:
        return False
    # Thin claims are filler/subject + status verbs only. Spans that still
    # name a financial object (``successful charges``) are not thin and
    # must not refuse ``Acme: 3 successful charges`` via a trailing peel.
    if any(token in _ALIAS_FINANCIAL_SENTENCE_OBJECTS for token in tokens):
        return False
    non_filler = [
        token
        for token in tokens
        if token not in _ALIAS_FINANCIAL_STATUS_FILLERS
        and token not in _ALIAS_FINANCIAL_STATUS_SUBJECTS
    ]
    return bool(non_filler) and all(
        _alias_token_is_strong_financial_status(token) for token in non_filler
    )


def _alias_token_is_merchant_content(token: str) -> bool:
    """True when *token* is content that can anchor a merchant stem peel."""
    return (
        token not in _ALIAS_FINANCIAL_STATUS_FILLERS
        and token not in _ALIAS_FINANCIAL_STATUS_SUBJECTS
    )


def _alias_has_space_separated_thin_status_claim(text: str) -> bool:
    """True when a merchant stem is flanked by a thin refund/status claim.

    Colon / dash / paren peels already catch ``Acme: refunded``. This closes
    the no-delimiter gap: ``Acme refunded``, ``Acme got refunded``,
    ``Acme just approved``, ``Blue Bottle refunded``, ``refunded Acme``, and
    ``got refunded Blue Bottle`` refuse. Benign merchants (``Audi A4`` /
    ``All Star Billing`` / ``Save Mart``) stay intact because they never
    expose a trailing or leading thin-status token span.
    """
    tokens = [word for word, _s, _e in _prose_letter_tokens(text)]
    if len(tokens) < 2:
        return False
    # Trailing thin status after a merchant stem.
    for split in range(1, len(tokens)):
        prefix = tokens[:split]
        suffix = tokens[split:]
        if (
            _alias_tokens_are_thin_financial_status(suffix)
            and not _alias_tokens_are_thin_financial_status(prefix)
            and any(_alias_token_is_merchant_content(token) for token in prefix)
        ):
            return True
    # Leading thin status before a merchant stem.
    for split in range(1, len(tokens)):
        prefix = tokens[:split]
        suffix = tokens[split:]
        if (
            _alias_tokens_are_thin_financial_status(prefix)
            and not _alias_tokens_are_thin_financial_status(suffix)
            and any(_alias_token_is_merchant_content(token) for token in suffix)
        ):
            return True
    return False


def _alias_clause_is_financial_sentence(rest: str) -> bool:
    """True when *rest* is a financial claim clause (not a short label value).

    ``All charges were refunded`` / ``We refunded your payment`` /
    ``We refunded you`` / ``Your payment was declined`` /
    ``Your payment was approved`` / ``Your payment failed`` refuse;
    thin status claims (``refunded`` / ``got refunded`` / ``approved`` /
    ``failed`` / ``declined`` / ``refunding``) also refuse.
    ``3 charges`` / ``November total was 99`` / ordinary ``All Star Billing``
    merchants stay for other gates.
    """
    tokens = [word for word, _s, _e in _prose_letter_tokens(rest)]
    if not tokens:
        return False
    # Broad participles for full clauses (includes ``received`` / ``bounced``
    # and brand-overlapping ``complete`` / ``success`` when paired with a
    # financial object). Thin peels use the narrower status set so
    # ``Complete Care`` / ``Success Academy`` stay intact.
    has_sentence_participle = any(
        _alias_token_is_financial_sentence_participle(token) for token in tokens
    )
    has_thin_status = any(
        _alias_token_is_strong_financial_status(token) for token in tokens
    )
    has_weak_billing = any(
        _alias_token_matches_financial_stem(token, "bill")
        or _alias_token_matches_financial_stem(token, "charge")
        for token in tokens
    )
    has_participle = has_sentence_participle or has_weak_billing
    if not has_participle:
        return False
    # Quantifier + charges/payments… were refunded. Require a thin-status
    # participle so ordinary merchant names (``All Star Billing`` /
    # ``All Pro Billing`` / ``Complete Care``) are not treated as claims.
    if any(token in {"all", "every", "each", "no", "zero"} for token in tokens):
        return has_thin_status
    # Copula + financial participle (``charges were refunded`` /
    # ``payment was declined`` / ``payment was received`` /
    # ``payment bounced``).
    has_aux = any(
        token in {"was", "were", "is", "are", "been", "be", "being"}
        for token in tokens
    )
    if has_aux and has_sentence_participle and len(tokens) >= 2:
        # Object + aux + outcome (``payment was received``) always refuses.
        if any(token in _ALIAS_FINANCIAL_SENTENCE_OBJECTS for token in tokens):
            return True
        # Otherwise require a thin-status verb so ``Complete Care was …``
        # brand phrases are not treated as payment claims from ``complete``.
        if has_thin_status:
            return True
    if has_aux and has_weak_billing and len(tokens) >= 3:
        # ``charges were billed``-style needs more than a bare billing noun.
        return True
    # Active voice: subject + refunded/failed/bounced (+ optional object)
    # (``We refunded your payment`` / ``We refunded you`` /
    # ``Your payment failed`` / ``Your payment bounced``).
    # Digit-bearing count phrases stay for the count binder.
    if has_sentence_participle and not any(ch.isdigit() for ch in rest):
        if any(token in _ALIAS_FINANCIAL_SENTENCE_OBJECTS for token in tokens):
            return len(tokens) >= 2
        # Pronoun / subject + strong refund/status verb without a named
        # financial object still asserts a payment event.
        if has_thin_status and any(
            token in _ALIAS_FINANCIAL_STATUS_SUBJECTS for token in tokens
        ):
            return len(tokens) >= 2
        # Thin / bare status claims: ``refunded`` / ``got refunded`` /
        # ``approved`` / ``failed`` / ``declined`` / ``Refunded yesterday``.
        # Every non-filler token must itself be a thin status verb so
        # ordinary multi-word merchants (``Complete Care``) never match.
        if _alias_tokens_are_thin_financial_status(tokens):
            return True
    return False


def _alias_single_letter_period_clause_unsafe(text: str, after: int) -> bool:
    """True when a single-letter period starts a claim sentence clause.

    Keeps dotted initialisms (``U.S. Bank`` / ``A.B Corp``) whose trailing
    token is a short proper noun, while ``Acme X. All charges were refunded``
    and lowercase ``Acme X. all charges were refunded`` refuse.
    """
    rest = text[after:]
    if not rest or not rest[0].isspace():
        return False
    stripped = rest.lstrip()
    if not stripped or not stripped[0].isalpha():
        return False
    tokens = stripped.split()
    if len(tokens) >= 3:
        return True
    for token in tokens:
        core = token.rstrip(".,;:!?")
        if core and _alias_token_is_claim_billing_financial(core):
            return True
    return _alias_clause_is_financial_sentence(stripped)


# Label / clause separators that introduce an independent financial claim
# sentence after a merchant stem (``Acme: …`` / ``Acme / …`` / ``Acme | …``).
_ALIAS_CLAUSE_INTRODUCER_RE = re.compile(r"[:\-–—/;|]\s*")
# Separators that may glue alnum tokens (``t-mobile`` / ``A/B``) and must not
# be treated as clause introducers when both sides are alphanumeric.
_ALIAS_CLAUSE_GLUED_INTRODUCERS = frozenset("-–—/")


def _alias_has_disallowed_colon_clause(text: str) -> bool:
    """True when a label separator introduces a financial claim sentence.

    ``Acme: All charges were refunded``, ``Acme - All…``, ``Acme / all…``,
    ``Acme ; all…``, and ``Acme | all…`` refuse; ``Acme: 3 charges`` and
    ordinary ``Label: value`` merchants stay intact. Glued interior
    hyphens/slashes (``t-mobile`` / ``A/B``) are not clause introducers
    unless the tail after the separator is itself a financial claim
    sentence (``Acme/all charges were refunded``).
    """
    for match in _ALIAS_CLAUSE_INTRODUCER_RE.finditer(text):
        after = match.end()
        if after >= len(text):
            continue
        boundary = match.start()
        intro = match.group(0)[0]
        # Glued compounds require alnum immediately on BOTH sides of the
        # separator character itself (``t-mobile`` / ``A/B``). Do not use
        # ``match.end()`` here — the pattern consumes trailing whitespace, so
        # ``Acme/ all…`` / ``Acme- all…`` would falsely look glued. Still run
        # the financial-clause check on the tail: no-space separator +
        # multi-word refund prose (``Acme/all charges were refunded`` /
        # ``Acme–all…`` / ``Acme—all…``) must refuse; genuine compounds are
        # not financial sentences.
        if (
            boundary > 0
            and text[boundary - 1].isalnum()
            and intro in _ALIAS_CLAUSE_GLUED_INTRODUCERS
            and boundary + 1 < len(text)
            and text[boundary + 1].isalnum()
            and not _alias_clause_is_financial_sentence(text[after:])
        ):
            continue
        if _alias_clause_is_financial_sentence(text[after:]):
            return True
    return False


def _alias_has_disallowed_parenthetical_financial_clause(text: str) -> bool:
    """True when a bracketed group embeds a financial claim sentence.

    ``Acme (all charges were refunded)``, ``Acme [all charges were
    refunded]``, and ``Acme {all charges were refunded}`` refuse; ordinary
    parentheticals (``Café (Lisboa)``) stay intact.
    """
    for open_ch, close_ch in (("(", ")"), ("[", "]"), ("{", "}")):
        # Linear scan: find each balanced pair without nested backtracking.
        depth = 0
        start = -1
        for index, ch in enumerate(text):
            if ch == open_ch:
                if depth == 0:
                    start = index
                depth += 1
            elif ch == close_ch and depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    inner = text[start + 1 : index].strip()
                    if inner and _alias_clause_is_financial_sentence(inner):
                        return True
                    start = -1
    return False


def _alias_has_disallowed_sentence_boundary(text: str) -> bool:
    """True when *text* embeds an independent sentence claim clause.

    ``!`` / ``?`` followed by whitespace or a letter always refuse (any
    casing). A period after a multi-letter stem, standalone digit, or
    closing parenthesis refuses when it starts a new clause
    (``Acme.All…`` / ``Acme 7. All…`` / ``Acme (UK). All…``). A period after
    a single letter refuses when it starts a multi-word claim clause
    (``Acme X. All charges were refunded``) while dotted initialisms
    (``J.Crew``, ``U.S. Bank``) stay intact. Separator-introduced financial
    sentences (``Acme: All…`` / ``Acme - All…`` / ``Acme / all…`` /
    ``Acme ; all…`` / ``Acme | all…``), space-separated whole-alias
    financial clauses (``Acme refunded all charges``), space-separated
    thin refund/status claims (``Acme refunded`` / ``Blue Bottle
    refunded`` / ``got refunded Acme``), and bracketed financial clauses
    also refuse. Domains, ``www.`` / ``mail.`` host labels, and honorifics
    stay intact.
    """
    if _ALIAS_BANG_Q_BOUNDARY_RE.search(text) is not None:
        return True
    # Whole-alias financial claim sentences (no separator required).
    if _alias_clause_is_financial_sentence(text):
        return True
    # No-delimiter thin refund/status claims flanking a merchant stem.
    if _alias_has_space_separated_thin_status_claim(text):
        return True
    if _alias_has_disallowed_colon_clause(text):
        return True
    if _alias_has_disallowed_parenthetical_financial_clause(text):
        return True
    # Single-letter period + whitespace + capital claim clause.
    for match in re.finditer(r"(?<=[A-Za-z])\.", text):
        period_index = match.start()
        stem_start = period_index
        while stem_start > 0 and text[stem_start - 1].isalpha():
            stem_start -= 1
        stem = text[stem_start:period_index]
        if len(stem) != 1:
            continue
        after = period_index + 1
        if after >= len(text):
            continue
        if _alias_single_letter_period_clause_unsafe(text, after):
            return True
    for match in _ALIAS_MULTI_LETTER_PERIOD_RE.finditer(text):
        period_index = match.start()
        stem_start = period_index
        while stem_start > 0 and text[stem_start - 1].isalpha():
            stem_start -= 1
        stem = text[stem_start:period_index].casefold()
        after = period_index + 1
        if after >= len(text):
            continue
        if stem in _ALIAS_HONORIFIC_ABBREVS:
            if _alias_honorific_trailing_is_safe(text, after):
                continue
            return True
        if stem in _ALIAS_DOMAIN_HOST_LABELS:
            # ``www.amazon.com`` needs another host label; ``mail.com`` is
            # itself a label.tld and falls through to the ordinary TLD path.
            if _alias_www_host_trailing_is_safe(text, after):
                continue
            if text[after].isalpha() or text[after].isdigit():
                token_end = _alias_domain_label_end(text, after)
                if text[after:token_end].casefold() in _ALIAS_COMMON_TLDS:
                    if _alias_tld_trailing_is_safe(text, token_end):
                        continue
                    return True
            return True
        if text[after].isspace():
            return True
        if text[after].isalpha() or text[after].isdigit():
            # Ordinary domains: ``Amazon.com`` / ``store.apple.com`` /
            # ``shop.3m.com`` (LDH labels + TLD, optional multi-label).
            domain_end = _alias_domain_labels_then_tld_end(text, after)
            if domain_end >= 0:
                continue
            token_end = _alias_domain_label_end(text, after)
            if text[after:token_end].casefold() in _ALIAS_COMMON_TLDS:
                if _alias_tld_trailing_is_safe(text, token_end):
                    continue
                return True
            return True
    return False


# Cues that make a following calendar date a transaction-date assertion
# rather than an inert identifier (Codex Astra run16 P2-7).
_ALIAS_DATE_ASSERTION_CUES: frozenset[str] = frozenset(
    {
        "dated",
        "date",
        "dates",
        "timestamp",
        "timestamps",
        "timestamped",
        "posted",
        "posting",
        "occurred",
        "occurs",
        "occur",
        "happened",
        "settled",
        "cleared",
        "processed",
        "authorized",
        "authorised",
        "booked",
        "valued",
        "value",
        "asof",
        "effective",
        # Payment / charge nouns that assert a transaction date
        # (``Your last payment was made on 2026-10-01``).
        "payment",
        "payments",
        "charge",
        "charges",
        "transaction",
        "transactions",
        "purchase",
        "purchases",
        "debit",
        "debits",
        "credit",
        "credits",
        "transfer",
        "transfers",
        "withdrawal",
        "withdrawals",
        "deposit",
        "deposits",
        # Paid / pay verbs assert a transaction date
        # (``You paid on 2026-10-01``).
        "paid",
        "pay",
        "pays",
        "paying",
    }
)
_ALIAS_DATE_ASSERTION_MULTIWORD: frozenset[str] = frozenset(
    {
        "as of",
        "charged on",
        "billed on",
        "posted on",
        "dated on",
        "dated as",
        "transaction date",
        "charge date",
        "payment date",
        "value date",
        "settlement date",
        "booking date",
        "payment was",
        "payments were",
        "last payment",
        "latest payment",
        "last charge",
        "latest charge",
        "went through",
        "gone through",
        "payment went",
        "payments went",
        "paid on",
        "pay on",
    }
)


# Date prepositions that may sit between an assertion cue and the calendar
# date (``processed on 2026-10-01`` / ``settled at 2026-10-01``).
_ALIAS_DATE_ASSERTION_PREPOSITIONS: frozenset[str] = frozenset(
    {"on", "at", "as", "of", "for", "from", "to", "by", "in"}
)
# Light verbs that may sit between a payment/charge cue and the date
# preposition (``payment was made on …`` / ``charge was placed on …`` /
# ``payment went through on …``).
_ALIAS_DATE_ASSERTION_LIGHT_VERBS: frozenset[str] = frozenset(
    {
        "made",
        "placed",
        "taken",
        "done",
        "completed",
        "recorded",
        "logged",
        "entered",
        "created",
        "issued",
        "executed",
        "went",
        "gone",
        "through",
        "arrived",
        "arrive",
        "arrives",
        "arriving",
        "received",
        "receive",
        "receives",
        "receiving",
        "landed",
        "land",
        "lands",
        "landing",
        "posted",
        "post",
        "posts",
        "posting",
        "cleared",
        "clear",
        "clears",
        "clearing",
        "settled",
        "settle",
        "settles",
        "settling",
        "hit",
        "hits",
        "hitting",
        "occurred",
        "occur",
        "occurs",
        "happened",
        "happen",
        "happens",
    }
)
# Soft object / pronoun / bill nouns that may sit between a payment cue and
# the date preposition (``You paid us on …`` / ``You paid rent on …`` /
# ``You paid mortgage on …`` / ``payment landed on …`` /
# ``payment arrived on …``). Household / financial obligation nouns stay
# soft so payment-dated claims refuse without sweeping ordinary merchant
# names that merely contain the same letters.
_ALIAS_DATE_ASSERTION_SOFT_OBJECTS: frozenset[str] = frozenset(
    {
        "us",
        "me",
        "them",
        "you",
        "him",
        "her",
        "it",
        "this",
        "that",
        "yourself",
        "ourselves",
        "themselves",
        "rent",
        "rents",
        "mortgage",
        "mortgages",
        "utility",
        "utilities",
        "tuition",
        "tuitions",
        "insurance",
        "insurances",
        "loan",
        "loans",
        "lease",
        "leases",
        "membership",
        "memberships",
        "bill",
        "bills",
        "invoice",
        "invoices",
        "fee",
        "fees",
        "fare",
        "fares",
        "dues",
        "due",
        "tax",
        "taxes",
        "toll",
        "tolls",
        "subscription",
        "subscriptions",
        "premium",
        "premiums",
        "balance",
        "balances",
        "amount",
        "amounts",
        "cost",
        "costs",
        "price",
        "prices",
        "the",
        "a",
        "an",
        "our",
        "your",
        "my",
        "their",
        "his",
        "its",
    }
)


def _prose_date_has_assertion_cue(text: str, date_start: int) -> bool:
    """True when a calendar date at *date_start* is asserted as a txn date."""
    left = text[:date_start]
    tokens = [word for word, _s, _e in _prose_letter_tokens(left)]
    if not tokens:
        return False
    # Multi-word cues ending immediately before the date.
    for window in (3, 2):
        if len(tokens) >= window:
            phrase = " ".join(tokens[-window:])
            if phrase in _ALIAS_DATE_ASSERTION_MULTIWORD:
                return True
    # Soft copula / adverb / date-preposition / light-verb / object skip so
    # ``was processed on 2026-10-01`` / ``payment was made on …`` /
    # ``You paid us on …`` / ``Your payment arrived on …`` bind like
    # ``processed 2026-10-01`` / ``posted on …``.
    idx = len(tokens) - 1
    soft = frozenset({"is", "are", "was", "were", "be", "been", "being"})
    soft |= _ALIAS_DATE_ASSERTION_PREPOSITIONS
    soft |= _ALIAS_DATE_ASSERTION_LIGHT_VERBS
    soft |= _ALIAS_DATE_ASSERTION_SOFT_OBJECTS
    while idx >= 0 and (
        tokens[idx] in soft or _is_soft_intervening_adverb(tokens[idx])
    ):
        idx -= 1
    if idx < 0:
        return False
    return tokens[idx] in _ALIAS_DATE_ASSERTION_CUES


def _alias_has_disallowed_transaction_date(text: str) -> bool:
    """True when *text* asserts a calendar transaction date in the alias."""
    for match in _PROSE_DATE_RE.finditer(text):
        if not _prose_regex_date_is_calendar_valid(match.group(0)):
            continue
        if _prose_date_has_assertion_cue(text, match.start()):
            return True
    return False


def _assert_merchant_alias_safe(alias: Any) -> str:
    """Refuse merchant aliases that can forge claim-template surfaces.

    Exact-match claim templates make ``total`` / ``()+:=`` tokens safe as
    merchant text (owner-decided ACCEPTs include ``Total Foods`` /
    ``A+ Cleaners`` / ``Café (Lisboa)``). ``;`` remains banned because summary
    templates use it as a clause separator (``…; top merchant {alias}``).
    Under template-only claims, aliases also refuse sentence boundaries
    (``. ``), save/guarantee/subscription/cancel wording, invoice/id
    surfaces, banned claim skeletons, money surfaces, and asserted
    transaction dates (``… dated 2026-10-01``).
    """
    if not isinstance(alias, str) or not alias:
        raise OnlyWhenFindingError("merchant alias is invalid")
    if "\x00" in alias:
        raise OnlyWhenFindingError("merchant alias is invalid")
    if len(alias) > _MAX_MERCHANT_ALIAS_CHARS:
        raise OnlyWhenFindingError("merchant alias exceeds max length")
    for ch in alias:
        category = unicodedata.category(ch)
        if category.startswith("C") or ch in _ALIAS_FORBIDDEN_CHARS:
            raise OnlyWhenFindingError(
                "merchant alias contains disallowed characters"
            )
    nfkc = unicodedata.normalize("NFKC", alias)
    # Sentence / exclamation / question boundaries introduce independent
    # claim clauses regardless of casing after the delimiter. Domains,
    # honorifics, and dotted initials stay intact (see helper).
    if _alias_has_disallowed_sentence_boundary(nfkc):
        raise OnlyWhenFindingError(
            "merchant alias contains disallowed sentence text"
        )
    folded = nfkc.casefold()
    collapsed = re.sub(r"\s+", " ", folded).strip()
    for phrase in _ALIAS_FORBIDDEN_PHRASES:
        if phrase in collapsed:
            raise OnlyWhenFindingError(
                "merchant alias contains disallowed template text"
            )
    if _merchant_alias_has_id_surface(nfkc):
        raise OnlyWhenFindingError(
            "merchant alias contains disallowed id surface"
        )
    if _alias_has_disallowed_claim_wording(nfkc) is not None:
        raise OnlyWhenFindingError(
            "merchant alias contains disallowed claim text"
        )
    if _text_has_forbidden_phrase(nfkc) is not None:
        raise OnlyWhenFindingError(
            "merchant alias contains disallowed claim text"
        )
    if (
        _ALIAS_MONEY_AMOUNT_RE.search(nfkc)
        or _alias_has_disallowed_currency_code_amount(nfkc)
        or _ALIAS_CURRENCY_SYMBOL_AMOUNT_RE.search(nfkc)
        or _merchant_span_has_payment_amount_surface(nfkc)
        or _merchant_span_has_promotional_percent_surface(nfkc)
        or _merchant_span_has_price_change_surface(nfkc)
        or _alias_has_obfuscated_fee_fragment(nfkc)
    ):
        raise OnlyWhenFindingError(
            "merchant alias contains disallowed money surface"
        )
    if _alias_has_disallowed_transaction_date(nfkc):
        raise OnlyWhenFindingError(
            "merchant alias contains disallowed transaction date"
        )
    return alias


def _format_summary_money(amount: Decimal, currency: str) -> str:
    """Canonical money surface for claim templates (allowlisted symbol)."""
    code = currency.upper()
    body = _decimal_str(_quantize_money(amount))
    symbol = _SUMMARY_CURRENCY_CODE_TO_SYMBOL.get(code)
    if symbol is not None:
        return f"{symbol}{body}"
    # Bare decimal keeps ISO codes / ¥₹₩ out of allowlisted claim prose.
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
    """``one cited statement row`` / ``{word} cited statement rows``."""
    word = _summary_count_word(count)
    if count == 1:
        return f"{word} cited statement row"
    return f"{word} cited statement rows"


def _summary_top_merchant_alias(evidence: Sequence[EvidenceCitation]) -> str:
    """Merchant with the largest summed cited amount; earliest cite wins ties."""
    totals: dict[str, Decimal] = {}
    first_alias: dict[str, str] = {}
    order: list[str] = []
    for cite in evidence:
        key = _normalize_merchant_key(cite.merchant_alias)
        if key not in totals:
            totals[key] = Decimal("0.00")
            first_alias[key] = cite.merchant_alias
            order.append(key)
        totals[key] += _quantize_money(cite.amount)
    best_key = order[0]
    best_total = totals[best_key]
    for key in order[1:]:
        amount = totals[key]
        if amount > best_total:
            best_key = key
            best_total = amount
    return first_alias[best_key]


def _summary_shared_month_name(evidence: Sequence[EvidenceCitation]) -> str:
    """English month name when every cite shares one calendar year-month."""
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


def _summary_observation_suffix() -> str:
    return "Observation only - not a savings claim."


def _require_evidence_sequence(
    evidence: Sequence[EvidenceCitation], *, label: str
) -> tuple[EvidenceCitation, ...]:
    if not isinstance(evidence, Sequence) or isinstance(evidence, (str, bytes)):
        raise OnlyWhenFindingError(f"{label} require cited evidence")
    if not evidence:
        raise OnlyWhenFindingError(f"{label} require cited evidence")
    cites = tuple(evidence)
    for cite in cites:
        if not isinstance(cite, EvidenceCitation):
            raise OnlyWhenFindingError("evidence entries must be EvidenceCitation")
    return cites


def _render_per_merchant_breakdown(
    evidence: Sequence[EvidenceCitation], *, currency: str, total: Decimal
) -> str:
    # Money→merchant list form binds digit-bearing aliases (``Coiffeur 24``,
    # ``7-Eleven``) that break left-cued merchant→money phrase picking.
    del total  # total lives in structured amount / expression fields
    parts = [
        f"{_format_summary_money(cite.amount, currency)} at {cite.merchant_alias}"
        for cite in evidence
    ]
    suffix = _summary_observation_suffix()
    if len(parts) == 1:
        body = f"{parts[0]}."
    elif len(parts) == 2:
        body = f"{parts[0]} and {parts[1]}."
    else:
        head = ", ".join(parts[:-1])
        body = f"{head} and {parts[-1]}."
    return f"{body} {suffix}"


def render_finding_summary(
    kind: str,
    evidence: Sequence[EvidenceCitation],
    *,
    certainty: str = CERTAINTY_OBSERVED,
) -> str:
    """Render one closed summary template from cited evidence only.

    Amount-bearing templates derive ``Observed`` vs ``Estimated`` from
    *certainty* (same rule as titles / sum-step labels). An estimate finding
    cannot keep an Observed summary surface, and vice versa.

    Templates (verbatim shapes; braces are placeholders):

    * ``total_only``:
      ``{Observed|Estimated} total {money}. Observation only - not a savings claim.``
    * ``total_with_count``:
      ``{Observed|Estimated} total {money} across {n} {charge|charges}. Observation only - not a savings claim.``
    * ``total_with_count_and_top``:
      ``{Observed|Estimated} total {money} across {n} {charge|charges}; top merchant {alias}. Observation only - not a savings claim.``
    * ``per_merchant_breakdown`` (one line-item per citation, cite order):
      ``{money} at {alias}, … and {money} at {alias}. Observation only - not a savings claim.``
    * ``monthly_total_equation``:
      ``{Observed|Estimated} {Month} total from {one cited statement row|{word} cited statement rows} ({m1} + … = {total}). Observation only - not a savings claim.``
    * ``uncertain_merchant_match``:
      ``Rows resemble {alias}, but the merchant match is uncertain. Labeled estimate/observation only - not a cancellable subscription claim.``
    * ``cited_rows_note`` (amount-less findings):
      ``Observation of {one cited statement row|{word} cited statement rows}. Observation only - not a savings claim.``
    """
    kind_v = _require_str(kind, "summary_template_kind")
    if kind_v not in KNOWN_SUMMARY_TEMPLATE_KINDS:
        raise OnlyWhenFindingError(
            f"unknown summary template kind {kind_v!r}; "
            f"known: {sorted(KNOWN_SUMMARY_TEMPLATE_KINDS)}"
        )
    certainty_v = _require_str(certainty, "certainty")
    if certainty_v not in KNOWN_CERTAINTIES:
        raise OnlyWhenFindingError(
            f"unknown certainty {certainty_v!r}; known: {sorted(KNOWN_CERTAINTIES)}"
        )
    cites = _require_evidence_sequence(evidence, label="summary templates")
    count = len(cites)
    suffix = _summary_observation_suffix()
    rows_phrase = _summary_cited_rows_noun_phrase(count)
    total_word = (
        "Estimated" if certainty_v == CERTAINTY_ESTIMATE else "Observed"
    )

    if kind_v == SUMMARY_TEMPLATE_CITED_ROWS_NOTE:
        return f"Observation of {rows_phrase}. {suffix}"
    if kind_v == SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH:
        alias = cites[0].merchant_alias
        return (
            f"Rows resemble {alias}, but the merchant match is uncertain. "
            "Labeled estimate/observation only - not a cancellable "
            "subscription claim."
        )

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
        alias = _summary_top_merchant_alias(cites)
        return (
            f"{total_word} total {total_money} across {count} {count_noun}; "
            f"top merchant {alias}. {suffix}"
        )
    if kind_v == SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN:
        return _render_per_merchant_breakdown(
            cites, currency=currency, total=total
        )
    if kind_v == SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION:
        month = _summary_shared_month_name(cites)
        addends = " + ".join(
            _format_summary_money(cite.amount, currency) for cite in cites
        )
        return (
            f"{total_word} {month} total from {rows_phrase} "
            f"({addends} = {total_money}). {suffix}"
        )
    raise OnlyWhenFindingError(f"unhandled summary template kind {kind_v!r}")


def allowed_finding_summaries(finding: Finding) -> frozenset[str]:
    """Closed set of summaries allowed for *finding* (evidence-derived).

    Amount-bearing Observed vs Estimated surfaces follow ``finding.certainty``
    so a mismatched summary refuses on construct / serialize / deserialize.
    """
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("finding must be a Finding")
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
    # Amount-less findings cannot carry money totals in summary (binder:
    # prose money must match finding.amount or a single cited amount).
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
    """Refuse summaries that are not an exact allowed template surface."""
    allowed = {
        _normalize_claim_template_surface(text)
        for text in allowed_finding_summaries(finding)
    }
    got = _normalize_claim_template_surface(finding.summary)
    if got not in allowed:
        raise OnlyWhenFindingError(
            "summary is not an allowed finding template"
        )


def render_finding_title(
    kind: str, evidence: Sequence[EvidenceCitation]
) -> str:
    """Render one closed title template from cited evidence only.

    * ``monthly_observed_total``: ``{Month} observed total``
    * ``observed_total``: ``Observed total``
    * ``monthly_estimated_total``: ``{Month} estimated total``
    * ``estimated_total``: ``Estimated total``
    * ``cited_rows``: ``Cited statement rows``
    * ``uncertain_match``: ``Possible match: {alias}``
    * ``merchant_observation``: ``Merchant observation``
    """
    kind_v = _require_str(kind, "title_template_kind")
    if kind_v not in KNOWN_TITLE_TEMPLATE_KINDS:
        raise OnlyWhenFindingError(
            f"unknown title template kind {kind_v!r}; "
            f"known: {sorted(KNOWN_TITLE_TEMPLATE_KINDS)}"
        )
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
        return f"Possible match: {cites[0].merchant_alias}"
    if kind_v == TITLE_TEMPLATE_MERCHANT_OBSERVATION:
        return "Merchant observation"
    raise OnlyWhenFindingError(f"unhandled title template kind {kind_v!r}")


def allowed_finding_titles(finding: Finding) -> frozenset[str]:
    """Closed set of titles allowed for *finding* (evidence-derived)."""
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("finding must be a Finding")
    evidence = finding.evidence
    allowed: set[str] = set()
    if finding.kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
        allowed.add(
            render_finding_title(TITLE_TEMPLATE_UNCERTAIN_MATCH, evidence)
        )
        return frozenset(allowed)
    if finding.kind == FINDING_KIND_MERCHANT_OBSERVATION:
        allowed.add(
            render_finding_title(TITLE_TEMPLATE_MERCHANT_OBSERVATION, evidence)
        )
        if finding.amount is None:
            allowed.add(
                render_finding_title(TITLE_TEMPLATE_CITED_ROWS, evidence)
            )
        elif finding.certainty == CERTAINTY_ESTIMATE:
            # Estimates cannot keep observed-total titles (same F06 rule as
            # monthly_total — do not return before the estimate title gate).
            allowed.add(
                render_finding_title(TITLE_TEMPLATE_ESTIMATED_TOTAL, evidence)
            )
        else:
            allowed.add(
                render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, evidence)
            )
        return frozenset(allowed)
    # Estimates cannot use observed-total titles (F06 visibility).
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
    # monthly_total (and default amount-bearing / amount-less paths)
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
    allowed = {
        _normalize_claim_template_surface(text)
        for text in allowed_finding_titles(finding)
    }
    got = _normalize_claim_template_surface(finding.title)
    if got not in allowed:
        raise OnlyWhenFindingError("title is not an allowed finding template")


def _assert_labels_are_allowed_vocabulary(finding: Finding) -> None:
    for index, lab in enumerate(finding.labels):
        if lab not in KNOWN_FINDING_LABELS:
            raise OnlyWhenFindingError(
                f"labels[{index}] is not an allowed finding label"
            )


def render_finding_expression(
    evidence: Sequence[EvidenceCitation],
    *,
    amount: Optional[Decimal],
) -> str:
    """Canonical calculation.expression from cited amounts (and total).

    * Amount-bearing: ``{m1} + … + {mn} = {total}`` (currency-formatted).
    * Single cite equals itself when total matches that cite.
    * Amount-less: ``cited rows``.
    """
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


def allowed_finding_expression(finding: Finding) -> str:
    """Single canonical expression allowed for *finding*."""
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("finding must be a Finding")
    return render_finding_expression(
        finding.evidence, amount=finding.amount
    )


def _assert_expression_is_allowed_template(finding: Finding) -> None:
    allowed = _normalize_claim_template_surface(
        allowed_finding_expression(finding)
    )
    got = _normalize_claim_template_surface(finding.calculation.expression)
    if got != allowed:
        raise OnlyWhenFindingError(
            "calculation.expression is not an allowed finding template"
        )


def render_addend_step_label(cite: EvidenceCitation) -> str:
    """``{alias} on {date}``."""
    if not isinstance(cite, EvidenceCitation):
        raise OnlyWhenFindingError("addend step label requires a citation")
    return f"{cite.merchant_alias} on {cite.date}"


def render_sum_step_label(
    evidence: Sequence[EvidenceCitation],
    *,
    certainty: str = CERTAINTY_OBSERVED,
) -> str:
    """``{Month} observed/estimated total`` when shared month else plain total."""
    cites = _require_evidence_sequence(evidence, label="sum step labels")
    estimated = certainty == CERTAINTY_ESTIMATE
    try:
        month = _summary_shared_month_name(cites)
    except OnlyWhenFindingError:
        return "Estimated total" if estimated else "Observed total"
    if estimated:
        return f"{month} estimated total"
    return f"{month} observed total"


def render_note_step_label(row_number: int) -> str:
    """``Row {n}`` (1-based)."""
    if not isinstance(row_number, int) or row_number < 1:
        raise OnlyWhenFindingError("note step row number must be a positive int")
    return f"Row {row_number}"


def allowed_step_labels_for_step(
    finding: Finding, step: CalculationStep
) -> frozenset[str]:
    """Closed step-label surfaces allowed for one calculation step."""
    if not isinstance(finding, Finding):
        raise OnlyWhenFindingError("finding must be a Finding")
    if not isinstance(step, CalculationStep):
        raise OnlyWhenFindingError("step must be a CalculationStep")
    evidence_by_id = {cite.row_id: cite for cite in finding.evidence}
    if step.op == _CALC_OP_ADDEND:
        if len(step.row_ids) != 1:
            raise OnlyWhenFindingError(
                "addend step labels require exactly one cited row_id"
            )
        cite = evidence_by_id.get(step.row_ids[0])
        if cite is None:
            raise OnlyWhenFindingError(
                "addend step label cites an unknown evidence row"
            )
        return frozenset({render_addend_step_label(cite)})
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
        # Row N where N is 1-based index of each cited row_id in evidence order.
        index_by_id = {
            cite.row_id: index for index, cite in enumerate(finding.evidence, start=1)
        }
        if step.amount is not None:
            # ``Row N`` must name a row whose amount equals the note amount
            # (blocks empty-``row_ids`` misattribution and multi-row sum labels).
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
    raise OnlyWhenFindingError(f"unknown calculation op {step.op!r}")


def _assert_step_labels_are_allowed_templates(finding: Finding) -> None:
    for index, step in enumerate(finding.calculation.steps):
        allowed = {
            _normalize_claim_template_surface(text)
            for text in allowed_step_labels_for_step(finding, step)
        }
        got = _normalize_claim_template_surface(step.label)
        if got not in allowed:
            raise OnlyWhenFindingError(
                f"calculation.steps[{index}].label is not an allowed "
                "finding template"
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
    # Fail closed on parse warnings / dropped rows (no confident observed total).
    if charges.warnings or charges.total.warnings:
        raise OnlyWhenFindingError(
            "cannot build observed november total finding when CSV parse "
            "warnings or dropped rows are present"
        )
    if not charges.total.confident or charges.total.amount is None:
        raise OnlyWhenFindingError(
            "cannot build november total finding without a confident total"
        )
    if charges.total.currency.upper() != _HANDOFF_NOVEMBER_CURRENCY:
        raise OnlyWhenFindingError(
            "november total currency must be "
            f"{_HANDOFF_NOVEMBER_CURRENCY}, got {charges.total.currency!r}"
        )
    if len(charges.rows) < 3:
        raise OnlyWhenFindingError(
            "november total finding requires at least three charge rows"
        )

    # Cite the first three EUR November rows in order (fixture pack: 12, 18, 9).
    rows = tuple(charges.rows[:3])
    year_months: list[tuple[int, int]] = []
    for row in rows:
        if row.currency.upper() != _HANDOFF_NOVEMBER_CURRENCY:
            raise OnlyWhenFindingError(
                f"november finding cited row {row.row_id!r} currency must be "
                f"{_HANDOFF_NOVEMBER_CURRENCY}, got {row.currency!r}"
            )
        ym = _date_year_month(row.date)
        if ym is None:
            raise OnlyWhenFindingError(
                f"november finding cited row {row.row_id!r} date must be a "
                f"real calendar YYYY-MM-DD, got {row.date!r}"
            )
        year, month = ym
        if month != _HANDOFF_NOVEMBER_MONTH or year != _HANDOFF_NOVEMBER_YEAR:
            raise OnlyWhenFindingError(
                f"november finding cited row {row.row_id!r} date must be in "
                f"{_HANDOFF_NOVEMBER_YEAR}-{_HANDOFF_NOVEMBER_MONTH:02d}, "
                f"got {row.date!r}"
            )
        year_months.append(ym)
    if len(set(year_months)) != 1:
        raise OnlyWhenFindingError(
            "november finding cited rows must share one calendar year-month"
        )
    amounts = tuple(_quantize_money(r.amount) for r in rows)
    if amounts != HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR:
        raise OnlyWhenFindingError(
            "november row amounts must be 12.00, 18.00, 9.00 for the handoff finding"
        )
    if _quantize_money(charges.total.amount) != HANDOFF_NOVEMBER_SUM_EUR:
        # Amount-free refusal: do not disclose the computed statement total.
        raise OnlyWhenFindingError(
            "november total does not match the handoff finding amount"
        )

    source = _require_source_relpath(source_relpath)
    evidence = tuple(_citation_from_charge(r, source_relpath=source) for r in rows)
    steps = tuple(
        CalculationStep(
            op=_CALC_OP_ADDEND,
            label=render_addend_step_label(cite),
            amount=_quantize_money(cite.amount),
            currency=cite.currency.upper(),
            row_ids=(cite.row_id,),
        )
        for cite in evidence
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
        finding_id=finding_id,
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
            label=render_addend_step_label(cite),
            amount=_quantize_money(cite.amount),
            currency=cite.currency.upper(),
            row_ids=(cite.row_id,),
        )
        for cite in cites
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
    # Claim templates are evidence-derived only; candidate_alias must match
    # the first cite so title/summary stay honest.
    if cites[0].merchant_alias != alias:
        raise OnlyWhenFindingError(
            "uncertain match candidate_alias must equal the first cited "
            "merchant_alias for template summary rendering"
        )
    return make_finding(
        finding_id=finding_id,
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
        labels=(LABEL_UNCERTAIN_MERCHANT_MATCH, LABEL_ESTIMATE, LABEL_OBSERVATION),
        evidence_index=index,
    )


def november_finding_from_workspace(
    workspace: Union[Path, str],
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
    workspace: Union[Path, str],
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
    # Bounds BEFORE joint/skeleton scans (labels/steps/row_ids/strings).
    _assert_finding_mapping_bounds(obj)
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
        if len(raw_ids) > _MAX_ROW_IDS_PER_STEP:
            raise OnlyWhenFindingError(
                f"calculation.step.row_ids exceeds max {_MAX_ROW_IDS_PER_STEP}"
            )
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
    if len(raw_labels) > _MAX_LABELS:
        raise OnlyWhenFindingError(f"labels exceeds max {_MAX_LABELS}")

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
        labels=tuple(_require_str(x, "label") for x in raw_labels),
    )
