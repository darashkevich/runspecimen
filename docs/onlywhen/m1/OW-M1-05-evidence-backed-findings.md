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
``validate_onlywhen_relpath`` (string traversal fail-closed).

## Serializer language gate

Forbidden claim phrases are matched on an alphanumeric **skeleton**: NFKD →
drop combining marks (``Mn``/``Me``) → map Cyrillic/Greek lookalikes to Latin →
casefold → strip every non-alphanumeric character. Refuse if the skeleton
contains ``verifiedsavings`` / ``verifiedsaving`` / ``guaranteedsavings`` /
``guaranteedsaving``. Applies on construction (``Finding`` /
``EvidenceCitation`` / calculation types ``__post_init__``), serialization, and
deserialization — including nested fields. Hyphen/underscore/dot joins, soft
hyphen / ZWNBSP separators, NBSP/ZWSP, combining marks, and common homoglyphs
collapse into the same skeleton.

## API

- ``Finding`` / ``EvidenceCitation`` / ``CalculationTrace`` / ``CalculationStep``
- ``make_finding(...)`` — construct + optional immediate evidence bind
- ``build_november_total_finding(charges, ...)`` — handoff €39 finding
- ``build_uncertain_merchant_match_finding(rows, ...)`` — labeled uncertain match
- ``november_finding_from_workspace`` / ``findings_from_fixture_pack``
- ``assert_evidence_bound`` / ``serialize_finding`` / ``finding_from_dict``
- ``finding_to_json``

Unknown fields on ``finding_from_dict`` fail closed (no silent strip).

## Certainty / labels

| Value | Meaning |
|---|---|
| ``observed`` | Arithmetic from cited rows |
| ``estimate`` | Estimate; not a verified outcome |
| ``uncertain_merchant_match`` | Merchant identity match is uncertain (must also appear in ``labels``) |

## Non-goals (this ticket)

- Budget proposal / rehearsal (OW-M1-06)
- Binding proposals into live ``approve`` (OW-M1-07)
- Private Answers minimization (OW-M1-10)
- Policy ``resource.kind`` / path binding (open P3 from OW-M1-02; this ticket
  does not evaluate policy decisions)
- Weakening coverage, Docker-proof refusals, TTY ``APPROVE``, or the read-only
  dashboard. Agents never type ``APPROVE`` or pass ``--human-invoked``.

## Tests

``tests/test_onlywhen_findings.py`` (no model calls), including adversarial
fabricated-evidence refusals and symlink / path-escape filesystem boundaries.
