# OW-M1-05 — Evidence-backed finding objects

**Status:** Implemented (cited row ids + calculation trace + digest IDs)  
**Module:** `src/runspecimen/onlywhen_findings.py`  
**Depends on:** OW-M1-04 (`onlywhen_csv` Decimal rows / nofollow loads)  
**Fixtures:** `docs/onlywhen/fixtures/findings/november-total.v2.json`

## Purpose

Typed **Finding** objects that cite real statement row ids and carry a
deterministic calculation trace. Findings are **observations** (and optionally
user-reviewable suggestions), never guaranteed or “verified savings”. No model
calls. No network. No source mutation.

## Acceptance (handoff / ticket)

| Check | Expected |
|---|---|
| November €39 finding | Cites three rows (€12, €18, €9) with expression `€12.00 + €18.00 + €9.00 = €39.00` |
| Uncertain merchant match | Visibly labeled (`certainty` + `labels` are exactly `uncertain_merchant_match`); candidate alias is never rendered |
| Serializer language | Never emits “verified savings” / “guaranteed savings” |
| Free-text redesign | No raw merchant name, alias, or other user-supplied free text in title, summary, expression, or step labels |

## Finding text and ID contract (for child PRs)

### Rendered prose (template-only)

`title`, `summary`, `calculation.expression`, and every step `label` must
**exactly** equal a closed template filled only from:

- typed money amounts and currency symbols/codes (`€` / `$` / `£` for
  EUR/USD/GBP; bare decimals otherwise)
- counts and English count words
- calendar periods / ISO dates already present on citations
- fixed labels (`Observed` / `Estimated`, `Evidence row N`, certainty suffixes)

**Merchant names and aliases never appear in rendered prose.** Evidence rows
keep `merchant_alias` as source-bound structured data. Templates that formerly
embedded a merchant now use a neutral evidence-row reference:

| Former surface | New surface |
|---|---|
| `{alias} on {date}` (addend) | `Evidence row {n} on {date}` |
| `top merchant {alias}` | `top evidence row {n}` |
| `{money} at {alias}` | `Evidence row {n}: {money}` |
| `Possible match: {alias}` | `Possible merchant match` |
| `Rows resemble {alias}, but…` | `The merchant match across {rows phrase} is uncertain. …` |

`candidate_alias` on the uncertain-match builder is checked against the first
citation’s merchant alias and is **not** rendered.

Certainty wording:

- `observed` → `Observed…` / `Observation only - not a savings claim.`
- `estimate` → `Estimated…` / `Estimate only - not a savings claim.`
  (never the word `Observation` / `Observed`)

### Finding IDs

Format: `finding-` + 64 lowercase hex characters (SHA-256).

- Derived deterministically from typed finding content (schema version, kind,
  certainty, title, summary, currency, amount, labels, ordered evidence, and
  calculation including step labels/expression) via
  `canonical_json_bytes` + `sha256_bytes`.
- Domain tag: `onlywhen.finding.v2`.
- Required to match on construction, serialization, and deserialization.
- Non-generated IDs (including legacy `finding-november-total-2026-11` and
  money-shaped ids) refuse. Nothing may infer meaning from an ID.

### Kind / certainty / labels

Exact policy tuples (disagreement refuses):

| Kind | Certainty | Amount | Labels |
|---|---|---|---|
| `monthly_total` / `merchant_observation` | `observed` | set | `("observation",)` |
| `monthly_total` / `merchant_observation` | `observed` | `None` | `("observation", "cited_rows")` |
| `monthly_total` / `merchant_observation` | `estimate` | set | `("estimate",)` |
| `monthly_total` / `merchant_observation` | `estimate` | `None` | `("estimate", "cited_rows")` |
| `uncertain_merchant_match` | `uncertain_merchant_match` | any | `("uncertain_merchant_match",)` |

### Shared validation

`_validate_finding` is the single path for `__post_init__` / `make_finding` /
`to_dict` / `finding_from_dict` / `assert_evidence_bound`. Cost is linear in
evidence rows, steps, and string lengths. Heuristic merchant/prose scanners
are absent. Evidence-row text (`merchant_alias`) has only structural limits:
non-empty string, max 80 characters, no Unicode control / line / paragraph
separators.

Diagnostics never echo user-supplied paths or values (including
`__cause__` / `__context__`).

`schema_version` is **2** (`SUPPORTED_FINDING_SCHEMA_VERSIONS = {2}`).

## Evidence binding

### Contract (draft vs source-verified)

- **Internal consistency only** (unbound draft): ``Finding`` /
  ``make_finding`` without ``evidence_index``, and plain
  ``finding_from_dict``. Arithmetic, templates, digest ID, and currency
  identity are checked; citation fields are **not** compared to a live
  statement. A draft may therefore carry a date (or other citation field)
  that disagrees with the named source row.
- **Source binding mandatory** wherever a finding is **produced from a
  statement** or **consumed as evidence**:
  - producers: ``build_november_total_finding``,
    ``build_uncertain_merchant_match_finding``,
    ``november_finding_from_workspace``, ``findings_from_fixture_pack``,
    and ``make_finding(..., evidence_index=...)``
  - consumers: ``assert_evidence_bound`` and ``finding_from_dict_bound``
    (deserialize + bind in one call)
- An unbound draft must not be treated as source-verified evidence.

Every bound citation must resolve to a real ``EvidenceCitation`` evidence-index
entry. Matching requires equal ``row_id`` (index entry ``raw.row_id`` must
equal the citation key), quantized amount, currency, merchant, **date**, and
exact ``source_relpath`` (wrong-file attribution refuses). Citation
``row_id`` values on a finding must be **unique** (no double-counting).

When proposal-card binding loads more than one operator-selected CSV,
``_load_evidence_index_for_sources`` refuses if the same ``row_id`` appears
from more than one evidence source, even when the citation payloads compare
equal. A single source keeps its ``charge-N`` ids unchanged.

**Structural arithmetic / currency invariant** (shared validation path):

- **Currencies:** ``Finding.currency``, ``calculation.result_currency``,
  every step ``currency`` when set, and every citation currency must be
  identical.
- **Addends:** each ``addend`` cites **exactly one** ``row_id``, carries a
  non-``None`` amount equal to that citation (and the bound index row), and
  the addend ``row_id`` multiset matches evidence **1:1**.
- **When ``finding.amount`` is set:** require non-``None``
  ``result_amount``, and
  ``amount == result_amount ==`` (sum of addends, if any) ``==`` (each
  ``sum`` step amount when set) ``==`` sum of cited evidence amounts.
  Note-only / empty traces (no ``addend`` or ``sum`` steps) may carry an
  amount only with **exactly one** citation equal to that amount.
- **Amount-less findings** (``amount is None``) keep looser semantics but
  still cannot inflate ``result_amount`` / ``sum`` step amounts past the
  cited sum, and still require currency identity.
- **Serialize path:** ``Finding.to_dict`` / ``serialize_finding`` re-run the
  same construction invariants, so ``object.__new__`` / ``setattr`` bypasses
  cannot emit an inconsistent payload.

Money amounts (finding / citation / calculation) must be **finite**,
**non-negative**, **cent-aligned** (no sub-cent inputs), must not be
**signed zero** (``Decimal("-0.00")``), must not exceed the configured max
magnitude (one trillion major units), and must not exceed bounded digit /
exponent counts. Decimal **strings** are length- and shape-bounded before
``Decimal()`` conversion (no scientific notation; at most two fractional
digits). Accepted zero normalizes to ``0.00``. ``schema_version`` and
calculation ``op`` are validated on every construction path including
``Finding`` / ``CalculationStep`` ``__post_init__``.

Boolean flags (for example November ``charges.total.confident``) must be
exact ``True`` / ``False``; truthy non-booleans refuse.

The handoff November builder validates that every **cited** row is EUR and
dated in the handoff November year/month, **binds** against an evidence
index built from those rows, and **refuses** when the CSV analysis carries
parse warnings or dropped rows (fail closed — no confident ``observed``
total from partial parses).

Workspace CSV loads reuse ``onlywhen_csv.load_csv_text_nofollow`` →
``onlywhen_snapshots.read_workspace_relpath_bytes`` (held dir fds,
``O_NOFOLLOW``, hardlink refusal). Citation ``source_relpath`` values pass
``validate_onlywhen_relpath`` (string traversal fail-closed) at
``EvidenceCitation`` construction.

## API

- ``Finding`` / ``EvidenceCitation`` / ``CalculationTrace`` / ``CalculationStep``
- ``make_finding(...)`` — construct + digest ID; optional ``evidence_index`` bind
- ``compute_finding_id(finding)`` — deterministic digest
- ``build_november_total_finding(charges, ...)`` — handoff €39 finding (bound)
- ``build_uncertain_merchant_match_finding(rows, ...)`` — labeled uncertain match (bound)
- ``november_finding_from_workspace`` / ``findings_from_fixture_pack`` (bound)
- ``assert_evidence_bound`` — consume a finding as source-verified evidence
- ``serialize_finding`` / ``finding_from_dict`` — plain dump / unbound reload
- ``finding_from_dict_bound`` — deserialize and bind in one call
- ``finding_to_json`` / ``claim_text_skeleton`` (template audit helper only)
- ``render_finding_{title,summary,expression}`` / ``render_{addend,sum,note}_step_label``
- ``allowed_finding_{titles,summaries,expression}`` / ``allowed_step_labels_for_step``

Unknown fields on ``finding_from_dict`` fail closed (no silent strip).
Public entry points refuse nested wrong types with value-free
``OnlyWhenFindingError`` (no ``TypeError`` / ``AttributeError`` /
``OverflowError`` escape).

## Non-goals (this ticket)

- Digits-for-letters claim obfuscation
- Budget proposal / rehearsal (OW-M1-06)
- Binding proposals into live ``approve`` (OW-M1-07)
- Private Answers minimization (OW-M1-10) —
  see [`OW-M1-10-private-answers-privacy.md`](OW-M1-10-private-answers-privacy.md)
- Policy ``resource.kind`` / path binding (open P3 from OW-M1-02; this ticket
  does not evaluate policy decisions)
- Weakening coverage, Docker-proof refusals, TTY ``APPROVE``, or the read-only
  dashboard. Agents never type ``APPROVE`` or pass ``--human-invoked``.

## Tests

``tests/test_onlywhen_findings.py`` (no model calls), including evidence
binding (draft vs bound paths), arithmetic, template-only text, digest IDs,
kind/certainty/label agreement, adversarial aliases never reaching rendered
prose, privacy of diagnostics, structural evidence-row limits, money
magnitude / decimal-string bounds, exact boolean confidence, nested
wrong-type refusals, isolating validation-rule negatives, and linear
validation cost.
