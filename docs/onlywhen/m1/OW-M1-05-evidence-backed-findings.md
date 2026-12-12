# OW-M1-05 — Evidence-backed finding objects

**Status:** Implemented (cited row ids + calculation trace + serializer gate)  
**Module:** `src/runspecimen/onlywhen_findings.py`  
**Depends on:** OW-M1-04 (`onlywhen_csv` Decimal rows / nofollow loads)  
**Fixtures:** `docs/onlywhen/fixtures/findings/november-total.v1.json`

## Purpose

Typed **Finding** objects that cite real statement row ids and carry a
deterministic calculation trace. Findings are **observations** (and optionally
user-reviewable suggestions), never guaranteed or “verified savings”. No model
calls. No network. No source mutation.

## Acceptance (handoff / ticket)

| Check | Expected |
|---|---|
| November €39 finding | Cites three rows (€12, €18, €9) with expression `12.00 + 18.00 + 9.00 = 39.00` |
| Uncertain merchant match | Visibly labeled (`certainty` + `labels` include `uncertain_merchant_match`) |
| Serializer language | Never emits “verified savings” / “guaranteed savings” |

## Evidence binding

Every citation must resolve to a real ``EvidenceCitation`` evidence-index
entry. Matching requires equal ``row_id``, quantized amount, currency,
merchant, **date**, and exact ``source_relpath`` (wrong-file attribution
refuses). Citation ``row_id`` values on a finding must be **unique** (no
double-counting). Bare ``ChargeRow`` index values are refused because they
cannot bind source. Fabricated row ids or mismatched fields fail closed via
``assert_evidence_bound``. Calculation ``row_ids`` must be a subset of cited
evidence.

Workspace CSV loads reuse ``onlywhen_csv.load_csv_text_nofollow`` →
``onlywhen_snapshots.read_workspace_relpath_bytes`` (held dir fds,
``O_NOFOLLOW``, hardlink refusal). Citation ``source_relpath`` values pass
``validate_onlywhen_relpath`` (string traversal fail-closed) at
``EvidenceCitation`` construction.

## Prose / serializer language gate

Free-text prose fields (`title`, `summary`, `labels`, calculation
`expression` / step `labels`) are gated structurally (not a confusable arms
race):

1. **Allowlist (after NFKC):** only ASCII printable, the euro sign (`€`), and
   **letters** from Latin-1 Supplement / Latin Extended-A. Anything else
   (small caps, IPA, Armenian, Cyrillic, Greek, math alphanumerics, bidi /
   format controls, etc.) fails closed.
2. **Skeleton check (on top):** NFKD → drop `Mn`/`Me` → Latin-1/Ext-A base
   fold (`ø→o`, `ß→ss`, …) → optional Cyrillic/Greek lookalike map →
   casefold → strip non-alnum. Refuse if the skeleton contains
   `verifiedsavings` / `verifiedsaving` / `guaranteedsavings` /
   `guaranteedsaving`.
3. **Cross-field:** the same skeleton check runs on the concatenation of all
   prose fields joined with **no** separator, so splits such as
   `title='verified'` + `summary='savings observed'` refuse.
4. **Payload walk:** serialize/deserialize also skeleton-checks every string
   in the finding payload except evidence citation strings (defence in depth).

`Finding.currency` is an ISO 4217 alphabetic code (`^[A-Z]{3}$`) from a known
first-pack set including `EUR` — not free prose. `kind` / `certainty` are
enforced as closed enums on every construction path (`__post_init__` included).

Evidence-derived citation strings (merchant names, dates, row ids, currencies)
are **exempt from the allowlist and payload skeleton walk** because they are
bound to source CSV rows and must not be treated as free prose.

### Intentional fail-closed mentions

Findings must **never** mention the banned claim phrases at all. Mentions such
as “Not verified savings” or “Unverified savings tip” are **refused on
purpose** (their skeletons still contain the banned substring). Benign text
that does not form the contiguous banned skeleton — e.g. merchant names,
amounts, and “We verified the savings account” (words separated by other
letters) — still passes.

### Known non-goal

**Digits-for-letters** obfuscation (e.g. `ver1fied sav1ngs`) is **out of
scope** for this ticket and is not required to refuse.

## API

- ``Finding`` / ``EvidenceCitation`` / ``CalculationTrace`` / ``CalculationStep``
- ``make_finding(...)`` — construct + optional immediate evidence bind
- ``build_november_total_finding(charges, ...)`` — handoff €39 finding
- ``build_uncertain_merchant_match_finding(rows, ...)`` — labeled uncertain match
- ``november_finding_from_workspace`` / ``findings_from_fixture_pack``
- ``assert_evidence_bound`` / ``serialize_finding`` / ``finding_from_dict``
- ``finding_to_json`` / ``claim_text_skeleton``

Unknown fields on ``finding_from_dict`` fail closed (no silent strip).

## Certainty / labels

| Value | Meaning |
|---|---|
| ``observed`` | Arithmetic from cited rows |
| ``estimate`` | Estimate; not a verified outcome |
| ``uncertain_merchant_match`` | Merchant identity match is uncertain (must also appear in ``labels``) |

## Non-goals (this ticket)

- Digits-for-letters claim obfuscation (documented above)
- Budget proposal / rehearsal (OW-M1-06)
- Binding proposals into live ``approve`` (OW-M1-07)
- Private Answers minimization (OW-M1-10)
- Policy ``resource.kind`` / path binding (open P3 from OW-M1-02; this ticket
  does not evaluate policy decisions)
- Weakening coverage, Docker-proof refusals, TTY ``APPROVE``, or the read-only
  dashboard. Agents never type ``APPROVE`` or pass ``--human-invoked``.

## Tests

``tests/test_onlywhen_findings.py`` (no model calls), including adversarial
fabricated-evidence refusals, symlink / path-escape filesystem boundaries,
allowlist / skeleton / cross-field prose gates, and intentional fail-closed
mention tests.
