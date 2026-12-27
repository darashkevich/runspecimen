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
entry. Matching requires equal ``row_id`` (index entry ``raw.row_id`` must
equal the citation key), quantized amount, currency, merchant, **date**, and
exact ``source_relpath`` (wrong-file attribution refuses). Citation
``row_id`` values on a finding must be **unique** (no double-counting).

**Structural arithmetic / currency invariant** (enforced in
``Finding.__post_init__``, so also on ``dataclasses.replace`` /
deserialize, and again at ``assert_evidence_bound`` using index amounts):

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
- **Prose money figures** (title, summary, labels, expression, step labels)
  for ``certainty=observed``, ``certainty=estimate``, and
  ``certainty=uncertain_merchant_match`` (with or without a structured
  ``amount``): every money-looking figure must equal ``finding.amount``
  (when set) or a cited evidence amount (fail closed). Hedging words are
  allowed; mismatched figures refuse. When a currency marker appears in
  prose it must match ``finding.currency`` (``€``→EUR, ``$``→USD,
  ``£``→GBP).
- **Serialize path:** ``Finding.to_dict`` / ``serialize_finding`` re-run the
  same construction invariants (including arithmetic), so
  ``object.__new__`` / ``setattr`` bypasses cannot emit an inconsistent
  payload.

### Prose money-figure parser

Structural whole-token parse (not form-by-form patches); ASCII digits
``[0-9]`` only. Money scanning uses the **same NFKC-normalized text** as
the prose allowlist. A money token is:

``[sign?] [currency?] [sign?] NUMBER [sign?] [currency?] [sign?]``

with matched parentheses as a wrapping sign. **Any sign** in the expanded
token **refuses** — amounts are non-negative. Sign characters are derived
from Unicode (all ``Pd`` dashes, ``U+2212``, and any code point whose NFKC
form is ``-`` or ``+``), not a hand list — so fullwidth / compatibility
hyphens cannot bypass detection. After a money token is found, a
**fail-closed neighborhood walk** continues left/right across every
non-letter / non-number character (``L*`` / ``N*``); a sign (or
parentheses that wrap only that token) reached before a letter/number
refuses — including separators such as ``-:€12.00``, ``-_€12.00``,
``pre-€12.00``. Infix ``+`` between amounts (``12.00 + 18.00``) and
arrow dashes in ``->`` / ``<-`` are not money signs. Formula prose
``(€12.00 + €18.00 + €9.00)`` does not sign each addend.

- **Currency markers:** only **known ISO 4217** letter codes adjacent to
  the number (``EUR`` / ``JPY`` / ``CHF`` / …), symbols ``€`` / ``$`` /
  ``£`` / ``¥`` / ``₹`` / ``₩``, and letter-glued dollars (``US$``,
  ``CA$``, ``A$``, ``HK$``, ``NZ$``). Unknown 3-letter tokens (``XYZ``,
  ``BTC``, ``INV``) are **not** markers. When a marker is present it must
  match ``finding.currency``. Mixed markers raise ``OnlyWhenFindingError``.
- **Bare two-decimal** forms (``.`` or ``,``) and **bare grouped
  integers** (``1 234``, ``1,234``) count when they are not part of a
  date, version context, or identifier token; they must match a
  cite/amount or **refuse**.
- **Grouping** (space, NBSP, thin/narrow space, apostrophe, ``.`` / ``,``
  thousands) is consumed as one number. Ambiguous forms such as
  ``EUR 1,234`` **refuse** rather than matching a suffix.
- **Non-money exclusions (parser):** dotted / slashed / ISO dates;
  version-like figures after ``schema`` / ``version`` / ``ver`` / ``v``;
  identifier-glued tokens such as ``charge-99.00`` (not extracted as
  money). Formula prose like ``(€12.00 + €18.00 + €9.00)`` does **not**
  treat the outer parentheses as a sign on each addend. Unicode digits do
  not parse as money (``[0-9]`` only; prose allowlist also refuses them).
- **Parser-independent digit allowlist (backstop):** after NFKC, blank
  **only** (a) spans of extracted and amount-validated money figures,
  (b) tokens that **exactly** equal an allowed citation/row id, and
  (c) validated calendar dates (digit-bounded) whose match is followed by
  end of text, whitespace, or punctuation from ``. , ; : ! ? ) ]`` that
  is **not** itself followed by a digit (optional whitespace between
  punct and digit). A date directly followed by a digit or by a
  separator+digit is **not** blanked. There is **no** letter-led /
  ``#``-led identifier blanking and **no** invoice numeric-ref blanking:
  uncited invoice/order numbers in prose refuse (cite the row id instead).
  Then **any remaining digit** refuses, except a standalone integer of
  **1–2 digits with no leading zero** whose nearest non-space neighbours
  are not a digit, a currency symbol or ISO code, or one of
  ``. , · ' - /``, that is not directly attached to letters, and that is
  separated from every money token and every validated equation span by at
  least one letter-bearing word (never by punctuation or whitespace alone).
  When the field contains any money figure or equation span, a residual
  bare 1–2 digit integer (outside validated equation spans) is admitted
  **only** when immediately followed by an allowlisted count noun
  (``merchant``, ``charge``, ``payment``, ``subscription``, ``item``,
  ``transaction``, ``renewal``, ``day``, ``week``, ``month``, ``year``,
  ``time``, ``account``, ``card``, plus pinned ``service``/``services``);
  a letter word alone is not enough (``€30.00 leaves 39`` refuses).
  ``Summary: 1 merchant, €12.00`` and counts like ``3 charges`` still
  accept. Unbound three-digit integers (``id 999``, ``12 + 987``) refuse.
  **Bound count templates are an intentional exception:** evidence-derived
  count slots (``across {n} charges``, ``{n} cited statement rows``, via
  ``SUMMARY_TEMPLATE_TOTAL_WITH_COUNT`` / ``…_AND_TOP``) may serialize
  three-or-more-digit counts when the cited evidence actually has that
  many rows (``across 100 charges``); those digits are count-bound, not
  residual money. A free-prose ``999 charges`` that is not an
  evidence-derived template fill still refuses when the count does not
  match cited evidence.
  Id keywords (``order``, ``invoice``, ``inv``, ``ref``, ``reference``,
  ``receipt``, ``txn``, ``transaction``, ``no``, ``nr``, ``number``, ``id``,
  ``№``) may be separated from a following 1–2 digit run by any run of
  whitespace / punctuation (``: # . - _ / №``, Zs/Pd/Po including NBSP);
  those short runs refuse (``Invoice: 42``, ``Ref:42``). Plurals and
  word-internal suffixes of keywords of length ≥ 3 also refuse
  (``Invoices: 42``, ``Orders: 42``, ``myinvoice: 42``).
  Out of scope: ``999·00`` / ``999٫00`` (prose allowlist) and amounts as
  words.

- **Unified equations (pre-blank):** before digit-allowlist blanking, a
  single pass builds an operand stream of every numeric operand — validated
  money tokens (any wrap) and bare integers/decimals outside money and
  calendar-date spans. Gaps that are operators (``+`` / ``plus`` / ``and``)
  or equality markers (``=`` / ``≈`` / ``=>`` / ``→`` / ``⇒``, plus
  ``equals``, ``equal to``, ``is equal to``, ``is``, ``are``, ``makes``,
  ``gives``, ``yields``, ``comes to``, ``adds up to``, ``sums to``,
  ``totals``, ``totalling`` / ``totaling``, ``results in``, ``amounts to``,
  ``works out to``, plus lemma/inflection defence forms such as ``gave``,
  ``leaves``, ``net``, ``so``, ``equal``, ``total``, ``yielded``,
  ``amounting to``, ``come to`` / ``came to``, ``brings it to``; punct-wrapped
  ``=`` such as ``%=`` / ``.=`` / ``*=`` counts as equality) must parse as
  ``operand (op operand)* (= operand (op operand)*)+``. Every
  equality-separated side must evaluate (exact Decimal addition) to the
  same value; the leftmost addend multiset must equal the calculation-trace
  ``addend`` multiset or a non-empty sub-multiset. Mixed money/bare chains
  (``12.00 + 18.00 = 30.00 = 39``) are checked jointly. Invariants:
  (I1) every ``=`` / eq-symbol in the field must be consumed by a validated
  equation; (I2) an unclassifiable punctuation gap after an open/completed
  equation refuses when another numeric operand follows (never a silent
  break); (I3/A1) count-noun allowlist for residual bare ints beside money;
  Lexicon phrases / lemma tokens / C1 letter-stream stems (≥4 letters;
  fragmented ``eq uals`` / ``eq-uals``; incidental ``totally``→``total``
  fail-closed) **route into equation validation only** (D3) — they are not
  the safety boundary. **D1 (final):** a field with two or more numeric
  values (money, or a bare int not an A1 count) ACCEPTs only when every
  adjacent pair is joined by (a) a fully validated Decimal equation/chain,
  (b) a money–merchant list template (``<money> (at|from|for|on|with)
  <cited merchant>``; items separated by ``,`` / ``;`` / ``and`` / ``, and``;
  optional leading label of **one or two letter words** + ``:`` and optional
  trailing ``.``; each item binds an evidence ``(merchant, amount, currency)``
  pair), (c) a whole-gap safe connector (``across`` / ``from`` / ``to`` /
  ``vs`` / ``versus`` / ``or``, plus optional articles; ``from``/``to`` need
  both amounts on the same merchant), or (d) count templates (``<money>
  across N <count noun>`` / ``N <count noun> totalling <money>``, via A1
  count exclusion; ``N`` and totalling/across money bind to evidence).
  Anything else REFUSES. **D2:** a sentence boundary never makes a gap safe.
  Bare 1–2 digit ints followed by a count noun are A1 counts and are not
  equation operands. Evidence-derived bound count templates may also carry
  3+ digit ``N`` values when the citation count warrants it (same intentional
  exception as the digit allowlist). Subtraction (spaced ``-`` / ``−``,
  ``minus``, ``less``), unknown verbal operators, dangling operators, and
  incomplete parses refuse. Validated **sub-sums** of the addend multiset
  may appear as money figures. Operator listings without equality refuse.
  Separately, one prose field must not show a validated money amount more
  times than evidence citations, calculation-step amounts, and
  ``finding.amount`` together support.
- **Intentional fail-closed residuals (pinned by tests):** short counts
  after id keywords refuse even when a cited money figure is also present
  (``Merchant id: 1 for €12.00``, ``There is no 12 here but €12.00``).
  Operator listings without an equality marker refuse
  (``Charges €12.00 and €18.00 observed``, ``Includes €12.00 + €18.00 in
  November``). Money–merchant **list labels** are limited to one or two
  letter words with no digits before ``:`` — a digit-bearing or longer
  label could smuggle a figure, so
  ``3 charges: €12.00 at Cafe Alba and €18.00 at Northline Transit`` and
  ``Full payment summary: €12.00 at Cafe Alba and €18.00 at Northline Transit``
  refuse even when the list body would otherwise accept under E1/E2.
  These are accepted residuals of fail-closed design, not open escapes.

Bare ``ChargeRow`` index values are refused because they cannot bind
source. Fabricated row ids or mismatched fields fail closed via
``assert_evidence_bound``. Other calculation ``row_ids`` must still be a
subset of cited evidence.

Money amounts (finding / citation / calculation) must be **finite**,
**non-negative**, **cent-aligned** (no sub-cent inputs), and must not be
**signed zero** (``Decimal("-0.00")``); accepted zero normalizes to
``0.00``. ``schema_version`` and calculation ``op`` are validated on every
construction path including ``Finding`` / ``CalculationStep``
``__post_init__``.

The handoff November builder validates that every **cited** row is EUR and
dated in November, and **refuses** when the CSV analysis carries parse
warnings or dropped rows (fail closed — no confident ``observed`` total from
partial parses).

Workspace CSV loads reuse ``onlywhen_csv.load_csv_text_nofollow`` →
``onlywhen_snapshots.read_workspace_relpath_bytes`` (held dir fds,
``O_NOFOLLOW``, hardlink refusal). Citation ``source_relpath`` values pass
``validate_onlywhen_relpath`` (string traversal fail-closed) at
``EvidenceCitation`` construction.

## Claim fields (template-only) + serializer language gate

`title`, `summary`, calculation `expression`, and each step `label` are
**not** free text. Each must equal (after NFKC + whitespace normalization) a
surface from the closed evidence-derived renderer for that field.
`labels` is a closed enum vocabulary (no money / merchant text). Builders
must emit claim fields through the renderers. Merchant aliases are gated at
citation construction so they cannot inject template punctuation, sentence
claims, or money surfaces into those templates.

Defense-in-depth prose / serializer gates still apply on top of templates:

1. **Allowlist (after NFKC):** only ASCII printable, the euro / pound signs,
   and **letters** from Latin-1 Supplement / Latin Extended-A. Anything else
   (small caps, IPA, Armenian, Cyrillic, Greek, math alphanumerics, bidi /
   format controls, etc.) fails closed.
2. **Skeleton check (on top):** NFKD → drop `Mn`/`Me` → Latin-1/Ext-A base
   fold (`ø→o`, `ß→ss`, …) → optional Cyrillic/Greek lookalike map →
   casefold → strip non-alnum. Refuse if the skeleton contains
   `verifiedsavings` / `verifiedsaving` / `guaranteedsavings` /
   `guaranteedsaving`.
3. **Cross-field (owner decision e):** on construct, serialize, and
   deserialize, the skeleton check runs on **all** of:
   1. each non-evidence-exempt string alone;
   2. the full payload-walk concat (every non-evidence-exempt string, no
      separator);
   3. a **prose-only** concat in **canonical render order** —
      `finding_id`, `title`, `summary`, `labels` (in order),
      `calculation.expression`, step labels (in order) — plus every
      contiguous sliding window of that prose list;
   4. every ordered pair of payload-walk strings **in both concat
      directions** (so payload-walk order cannot hide `verified`+`savings`
      across labels vs step labels).
   Renderers / dashboards **must** display prose fields in that canonical
   order.
4. **Accepted residual:** reassembly across **3+ non-adjacent,
   out-of-render-order** fields is not required to refuse.
5. **Payload walk:** serialize/deserialize share the same joint surface as
   construction (defence in depth).
6. **Bounds first:** label / evidence / step / `row_ids` counts and all
   string lengths are enforced **before** joint or skeleton scans on
   deserialize (and on direct construction before prose gates).
7. **Uncertain consistency:** `kind` / `certainty` /
   `uncertain_merchant_match` label agreement is enforced in
   `Finding.__post_init__` (including `dataclasses.replace`). Auto-labeling
   cannot push labels past the 32-label cap.

Every currency field (`Finding.currency`, `CalculationTrace.result_currency`,
`CalculationStep.currency` when set, `EvidenceCitation.currency`) must be an
ISO 4217 alphabetic code (`^[A-Z]{3}$`) from the known first-pack set including
`EUR`. `kind` / `certainty` are closed enums on every construction path.
`finding_id` must match `^[a-z0-9][a-z0-9._-]{0,63}$` (and the path-safe id
rules). Citation `date` values must be real calendar `YYYY-MM-DD`.

Evidence-derived citation strings (merchant names, dates, row ids, source
paths, amounts — and evidence currency after ISO validation) are **exempt from
the allowlist and payload skeleton walk** because they are bound to source CSV
rows; merchant aliases still fail closed on template-injection shapes.

### Intentional fail-closed mentions

Findings must **never** mention the banned claim phrases at all. Mentions such
as “Not verified savings” or “Unverified savings tip” are **refused on
purpose** (their skeletons still contain the banned substring). Template-only
claim fields cannot carry free-form “verified the savings account” prose;
banned skeletons remain refused wherever they appear in gated surfaces.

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
