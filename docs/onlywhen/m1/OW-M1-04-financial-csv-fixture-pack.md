# OW-M1-04 — Financial CSV fixture pack automation

**Status:** Implemented (decimal arithmetic + warning hooks + nofollow reads)  
**Module:** `src/runspecimen/onlywhen_csv.py`  
**Depends on:** OW-M1-03 (`read_workspace_relpath_bytes` dirfd reads)  
**Fixtures:** `docs/onlywhen/fixtures/statements/`

## Purpose

Automate handoff arithmetic over the synthetic statement fixtures **without**
model calls or network. November charge rows must sum to **€39.00**; the
Jun–Nov history vector must match the handoff series. Duplicate / locale /
refund warning **hooks** are defined (even when deeper bank-format parsers
remain stub-level). Mixed currency without an FX table yields a visible
warning and **no** confident total.

## Handoff arithmetic (authoritative)

| Check | Expected |
|---|---|
| November rows | `12.00 + 18.00 + 9.00 = 39.00` |
| History vector | `30, 30, 32, 34, 36, 39` (Jun–Nov 2026) |
| November vs monthly | `monthly-totals` Nov `39.00` equals row sum |
| Currency | All EUR in happy-path fixtures; no silent FX |
| History match | Vector, months, EUR currency, and a confident monthly total |

`handoff_history_matches` / `history_matches_handoff` fail closed when the
monthly total is not confident (for example an unsupported amount row) or
when the currency is not EUR, even if the numeric Jun–Nov vector still
matches.

Use `Decimal` major-unit math. Findings remain observations — not guaranteed
savings.

## Warning hooks

| Code | When |
|---|---|
| `duplicate_rows` | Identical date/merchant/amount/currency rows |
| `locale_amount_form` | Comma-decimal amount cells (locale form) |
| `refund_or_negative_amount` | Negative amounts (refund/credit) |
| `mixed_currency_without_fx` | ≥2 currencies and no FX table → not confident |
| `formula_like_cell` | `=` / `@` / non-numeric `+`/`-` cells treated as data |
| `unsupported_amount_form` | Amount token not parseable → row omitted from total |

Hooks are public callables (`warn_*`) so later parsers can deepen detection
without renaming codes.

## Filesystem

Workspace-relative CSV loads use
`onlywhen_snapshots.read_workspace_relpath_bytes` (held dir fds,
`O_DIRECTORY|O_NOFOLLOW` walks, hardlink refusal). Path escape / symlink /
TOCTOU cases fail closed. Sources are never written.

## API

- `analyze_charges_csv_text(text) → ChargesAnalysis`
- `analyze_monthly_totals_csv_text(text) → MonthlyTotalsAnalysis`
- `analyze_fixture_pack(workspace, …) → FixturePackAnalysis`
- `load_csv_text_nofollow(workspace, relpath) → str`
- `sum_charge_amounts(rows, *, fx_table=None) → CurrencyTotal`
- `handoff_november_sum_matches` / `handoff_history_matches`

## Acceptance

- Nov rows sum to €39.00
- History vector matches handoff only with confident EUR totals
- Duplicate / locale / refund warning hooks defined
- Mixed-currency without FX → visible warning, not confident total

## Tests

`tests/test_onlywhen_csv.py` (no model calls), including adversarial
symlink / escape reads and formula-like cells.

## Non-goals (this ticket)

- Evidence-backed finding objects (OW-M1-05) —
  see [`OW-M1-05-evidence-backed-findings.md`](OW-M1-05-evidence-backed-findings.md)
- Budget proposal / rehearsal (OW-M1-06)
- Binding proposals into live `approve` (OW-M1-07)
- Policy `resource.kind` / path binding (open P3 from OW-M1-02; this ticket
  does not evaluate policy decisions)
- Weakening coverage, Docker-proof refusals, TTY `APPROVE`, or the read-only
  dashboard. Agents never type `APPROVE` or pass `--human-invoked`.
