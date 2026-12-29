"""OW-M1-05 evidence-backed finding objects (no model calls)."""

from __future__ import annotations

from typing import Optional, Union

import dataclasses
import json
import os
import sys
import tempfile
import traceback
import unittest
from decimal import Decimal
from pathlib import Path

from tests.helpers import ROOT, SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.coverage_status import (  # noqa: E402
    DOCKER_PROOFS_OUTSTANDING_DETAIL,
    MODE_PROTECTED,
    STATUS_UNSUPPORTED,
    evaluate_coverage_status,
)
from runspecimen.onlywhen_csv import (  # noqa: E402
    CURRENT_CSV_SCHEMA_VERSION,
    HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR,
    HANDOFF_NOVEMBER_SUM_EUR,
    ChargeRow,
    ChargesAnalysis,
    CurrencyTotal,
    analyze_charges_csv_text,
)
from runspecimen import onlywhen_findings as _onlywhen_findings  # noqa: E402
from runspecimen.onlywhen_findings import (  # noqa: E402
    CERTAINTY_ESTIMATE,
    CERTAINTY_OBSERVED,
    CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
    FINDING_KIND_MERCHANT_OBSERVATION,
    FINDING_KIND_MONTHLY_TOTAL,
    FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
    KNOWN_FINDING_LABELS,
    KNOWN_ISO4217_CODES,
    LABEL_CITED_ROWS,
    LABEL_ESTIMATE,
    LABEL_OBSERVATION,
    LABEL_UNCERTAIN_MERCHANT_MATCH,
    SCHEMA_KIND_FINDING,
    STEP_LABEL_UNCERTAIN_MERCHANT_MATCH,
    SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
    SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
    SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN,
    SUMMARY_TEMPLATE_TOTAL_ONLY,
    SUMMARY_TEMPLATE_TOTAL_WITH_COUNT,
    SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP,
    SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH,
    TITLE_TEMPLATE_CITED_ROWS,
    TITLE_TEMPLATE_ESTIMATED_TOTAL,
    TITLE_TEMPLATE_MERCHANT_OBSERVATION,
    TITLE_TEMPLATE_MONTHLY_ESTIMATED,
    TITLE_TEMPLATE_MONTHLY_OBSERVED,
    TITLE_TEMPLATE_OBSERVED_TOTAL,
    TITLE_TEMPLATE_UNCERTAIN_MATCH,
    CalculationStep,
    CalculationTrace,
    EvidenceCitation,
    Finding,
    OnlyWhenFindingError,
    _MAX_JOINT_SKELETON_CHARS,
    _MAX_LABELS,
    _MAX_PAYLOAD_SKELETON_STRINGS,
    _PROSE_SIGN_CHARS,
    _amounts_share_evidence_merchant,
    _assert_count_templates_bound,
    _assert_prose_money_figures,
    _assert_uncertain_kind_certainty_labels,
    _collect_unified_equation_operands,
    _evidence_amount_merchant_pairs,
    _extract_prose_money_figures,
    _field_matches_any_money_merchant_list,
    _gap_is_safe_connector,
    _joint_forbidden_phrase_hit,
    _money_figures_in_text,
    _normalize_summary_template_surface,
    _ordered_pairs_forbidden_hit,
    _prose_date_spans,
    _prose_gap_letter_words,
    _prose_version_end_positions,
    _require_finding_id,
    _alias_has_structural_iso_alpha_digit_bridge,
    _alias_scan_alpha_bridge_tokens,
    _merchant_span_has_price_change_surface,
    allowed_finding_expression,
    allowed_finding_summaries,
    allowed_finding_titles,
    assert_evidence_bound,
    build_november_total_finding,
    build_uncertain_merchant_match_finding,
    claim_text_skeleton,
    evidence_index_from_charge_rows,
    finding_from_dict,
    finding_to_json,
    findings_from_fixture_pack,
    make_finding,
    november_finding_from_workspace,
    render_addend_step_label,
    render_finding_expression,
    render_finding_summary,
    render_finding_title,
    render_note_step_label,
    render_sum_step_label,
    serialize_finding,
)



def _assert_claim_or_binder_refuse(test: unittest.TestCase, exc: BaseException, *needles: str) -> None:
    """Refuse may be template/enum gate first, or a binder message (defense in depth)."""
    msg = str(exc).lower()
    ok = (
        "template" in msg
        or "label" in msg
        or "merchant alias" in msg
        or any(n.lower() in msg for n in needles)
    )
    test.assertTrue(ok, msg=str(exc))


def _count_prose_date_span_overlap_work(
    text: str,
) -> tuple[list[tuple[int, int]], int, int]:
    """Run ``_prose_date_spans`` while counting overlap probes and span reads.

    Returns ``(spans, overlap_calls, span_item_reads)``. Item reads track the
    comparisons inside ``_prose_sorted_spans_overlap`` (bisect is O(log n) reads
    per call; a linear ``any()`` scan is O(n) reads per call).
    """
    counter = {"calls": 0, "reads": 0}
    orig = _onlywhen_findings._prose_sorted_spans_overlap

    class _CountingSpans:
        __slots__ = ("_spans",)

        def __init__(self, spans: list[tuple[int, int]]) -> None:
            self._spans = spans

        def __len__(self) -> int:
            return len(self._spans)

        def __bool__(self) -> bool:
            return bool(self._spans)

        def __getitem__(self, index: int) -> tuple[int, int]:
            counter["reads"] += 1
            return self._spans[index]

    def _counting_overlap(
        start: int, end: int, spans: list[tuple[int, int]]
    ) -> bool:
        counter["calls"] += 1
        return orig(start, end, _CountingSpans(spans))

    _onlywhen_findings._prose_sorted_spans_overlap = _counting_overlap
    try:
        spans = _prose_date_spans(text)
    finally:
        _onlywhen_findings._prose_sorted_spans_overlap = orig
    return spans, counter["calls"], counter["reads"]


def _assert_exc_amount_free(
    test: unittest.TestCase, exc: BaseException, *forbidden_amounts: str
) -> None:
    """P3: money-figure refusals must not echo amounts in messages/tracebacks.

    Formatted traceback is restricted to ``onlywhen_findings.py`` frames so
    test call sites that pass amounts in arguments do not false-fail.
    """
    parts = [str(exc)]
    if exc.__cause__ is not None:
        parts.append(str(exc.__cause__))
        parts.append(
            "".join(
                traceback.format_exception(
                    type(exc.__cause__),
                    exc.__cause__,
                    exc.__cause__.__traceback__,
                )
            )
        )
    if exc.__context__ is not None and exc.__context__ is not exc.__cause__:
        parts.append(str(exc.__context__))
    for frame in traceback.extract_tb(exc.__traceback__):
        if frame.filename.replace("\\", "/").endswith("onlywhen_findings.py"):
            parts.append(f"{frame.filename}:{frame.lineno}:{frame.line or ''}")
    blob = "\n".join(parts)
    for amount in forbidden_amounts:
        test.assertNotIn(amount, blob, msg=f"amount {amount!r} leaked in:\n{blob}")

FIXTURES = ROOT / "docs" / "onlywhen" / "fixtures"
NOVEMBER = FIXTURES / "statements" / "november-charges.csv"
FINDING_FIXTURE = FIXTURES / "findings" / "november-total.v1.json"


def _november_charges():
    return analyze_charges_csv_text(NOVEMBER.read_text(encoding="utf-8"))


class OnlyWhenNovemberFindingTests(unittest.TestCase):
    def test_november_39_cites_three_rows(self) -> None:
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        self.assertEqual(finding.kind, FINDING_KIND_MONTHLY_TOTAL)
        self.assertEqual(finding.certainty, CERTAINTY_OBSERVED)
        self.assertEqual(finding.amount, HANDOFF_NOVEMBER_SUM_EUR)
        self.assertEqual(finding.currency, "EUR")
        self.assertEqual(len(finding.evidence), 3)
        cited_amounts = tuple(e.amount for e in finding.evidence)
        self.assertEqual(cited_amounts, HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR)
        self.assertEqual(
            tuple(e.row_id for e in finding.evidence),
            ("charge-1", "charge-2", "charge-3"),
        )
        self.assertEqual(
            finding.calculation.expression,
            "€12.00 + €18.00 + €9.00 = €39.00",
        )
        self.assertIn("charge-1", finding.calculation.steps[0].row_ids)
        payload = serialize_finding(finding)
        self.assertEqual(payload["schema_kind"], SCHEMA_KIND_FINDING)
        self.assertEqual(payload["amount"], "39.00")
        self.assertEqual(
            [e["amount"] for e in payload["evidence"]],
            ["12.00", "18.00", "9.00"],
        )

    def test_november_finding_from_workspace_nofollow(self) -> None:
        finding = november_finding_from_workspace(ROOT)
        self.assertEqual(finding.amount, Decimal("39.00"))
        self.assertEqual(len(finding.evidence), 3)

    def test_findings_from_fixture_pack(self) -> None:
        findings = findings_from_fixture_pack(ROOT)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].amount, Decimal("39.00"))


class OnlyWhenUncertainMerchantMatchTests(unittest.TestCase):
    def test_uncertain_merchant_match_visibly_labeled(self) -> None:
        rows = (
            ChargeRow(
                "charge-1",
                "2026-11-22",
                "Streamlight Media",
                "subscriptions",
                Decimal("9.00"),
                "EUR",
                "synthetic",
                "9.00",
            ),
            ChargeRow(
                "charge-2",
                "2026-10-22",
                "Streamlight Media LLC",
                "subscriptions",
                Decimal("9.00"),
                "EUR",
                "synthetic",
                "9.00",
            ),
        )
        finding = build_uncertain_merchant_match_finding(
            rows,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
            candidate_alias="Streamlight Media",
        )
        self.assertEqual(finding.kind, FINDING_KIND_UNCERTAIN_MERCHANT_MATCH)
        self.assertEqual(finding.certainty, CERTAINTY_UNCERTAIN_MERCHANT_MATCH)
        self.assertIn(LABEL_UNCERTAIN_MERCHANT_MATCH, finding.labels)
        payload = serialize_finding(finding)
        self.assertEqual(payload["certainty"], "uncertain_merchant_match")
        self.assertIn("uncertain_merchant_match", payload["labels"])
        blob = finding_to_json(finding)
        self.assertIn("uncertain_merchant_match", blob)
        self.assertIn("uncertain", finding.summary.lower())


def _solo_cite_and_calc():
    charges = _november_charges()
    rows = charges.rows[:1]
    source = "docs/onlywhen/fixtures/statements/november-charges.csv"
    cite = EvidenceCitation(
        row_id=rows[0].row_id,
        amount=rows[0].amount,
        currency=rows[0].currency,
        merchant_alias=rows[0].merchant_alias,
        date=rows[0].date,
        source_relpath=source,
    )
    calc = CalculationTrace(
        expression=render_finding_expression((cite,), amount=Decimal("12.00")),
        result_amount=Decimal("12.00"),
        result_currency="EUR",
        steps=(
            CalculationStep(
                op="sum",
                label=render_sum_step_label((cite,)),
                amount=Decimal("12.00"),
                currency="EUR",
                row_ids=(rows[0].row_id,),
            ),
        ),
    )
    return cite, calc, source


class OnlyWhenSerializerLanguageTests(unittest.TestCase):
    def test_no_verified_savings_in_serializer(self) -> None:
        finding = build_november_total_finding(
            _november_charges(),
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        payload = serialize_finding(finding)
        blob = json.dumps(payload).casefold()
        self.assertNotIn("verified savings", blob)
        self.assertNotIn("guaranteed savings", blob)

    def test_construction_refuses_verified_savings_title(self) -> None:
        cite, calc, _source = _solo_cite_and_calc()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-bad-savings-claim",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Verified savings of €4",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "verified savings")

    def test_savings_gate_normalizes_nbsp_zwsp_and_whitespace(self) -> None:
        """P2: NBSP / tab / double-space / ZWSP must not bypass the gate."""
        cite, calc, _source = _solo_cite_and_calc()
        obfuscations = (
            "Verified\u00a0savings of €4",  # NBSP between words
            "Verified\tsavings of €4",  # tab between words
            "Verified  savings of €4",  # double space
            "Verified\u200b savings of €4",  # ZWSP before the separating space
            "Verified \u200bsavings of €4",  # ZWSP after the separating space
            "Veri\u200bfied savings of €4",  # ZWSP inside a word
            "Verified\u2009\u200bsavings",  # thin space + ZWSP
            "guaranteed\u00a0\u200bsaving",
        )
        for title in obfuscations:
            with self.subTest(title=repr(title)):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    make_finding(
                        finding_id="finding-obfuscated-savings",
                        kind=FINDING_KIND_MONTHLY_TOTAL,
                        certainty=CERTAINTY_OBSERVED,
                        title=title,
                        summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
                        currency="EUR",
                        amount=Decimal("12.00"),
                        evidence=(cite,),
                        calculation=calc,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, 'verified saving', 'guaranteed saving', 'disallowed character')

    def test_deserialization_refuses_obfuscated_savings_in_nested_field(self) -> None:
        raw = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        raw["calculation"]["steps"][0]["label"] = "Verified\u00a0savings addend"
        with self.assertRaises(OnlyWhenFindingError):
            finding_from_dict(raw)

    def test_savings_gate_skeleton_refuses_reviewer_repros(self) -> None:
        """P2: hyphen/underscore/dot, soft-hyphen/ZWNBSP sep, homoglyphs, marks."""
        cite, calc, _source = _solo_cite_and_calc()
        # Cyrillic е/а lookalikes inside "verified savings"
        cyrillic = "v\u0435rifi\u0435d s\u0430vings"  # е U+0435, а U+0430
        # Combining acute on d (NFKD + drop Mn → verifiedsavings)
        combining = "verifie\u0064\u0301 savings"  # d + combining acute
        obfuscations = (
            "verified-savings",
            "verified_savings",
            "verified.savings",
            "verified\u00adsavings",  # soft hyphen as separator
            "verified\ufeffsavings",  # ZWNBSP as separator
            cyrillic,
            combining,
            "guaranteed-savings",
            "guaranteed_saving",
        )
        for title in obfuscations:
            with self.subTest(title=repr(title)):
                self.assertTrue(
                    any(
                        banned in claim_text_skeleton(title)
                        for banned in (
                            "verifiedsavings",
                            "verifiedsaving",
                            "guaranteedsavings",
                            "guaranteedsaving",
                        )
                    ),
                    claim_text_skeleton(title),
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    make_finding(
                        finding_id="finding-skeleton-savings",
                        kind=FINDING_KIND_MONTHLY_TOTAL,
                        certainty=CERTAINTY_OBSERVED,
                        title=title,
                        summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
                        currency="EUR",
                        amount=Decimal("12.00"),
                        evidence=(cite,),
                        calculation=calc,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, 'verified saving', 'guaranteed saving', 'disallowed character')

    def test_benign_finding_text_still_accepted(self) -> None:
        """Negative: normal titles, merchants, amounts must still pass."""
        finding = build_november_total_finding(
            _november_charges(),
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        payload = serialize_finding(finding)
        self.assertEqual(payload["amount"], "39.00")
        self.assertEqual(finding.evidence[0].merchant_alias, "Cafe Alba")
        cite, calc, _source = _solo_cite_and_calc()
        ok = make_finding(
            finding_id="finding-benign-title",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title="Observed total",
            summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
            currency="EUR",
            amount=Decimal("12.00"),
            evidence=(cite,),
            calculation=calc,
        )
        self.assertEqual(ok.title, "Observed total")
        self.assertIn("Observed total", ok.summary)

    def test_intentional_fail_closed_mentions_refused(self) -> None:
        """'Not verified savings' / 'Unverified savings tip' refuse on purpose."""
        cite, calc, _source = _solo_cite_and_calc()
        for title in (
            "Not verified savings",
            "Unverified savings tip",
        ):
            with self.subTest(title=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    make_finding(
                        finding_id="finding-intentional-mention",
                        kind=FINDING_KIND_MONTHLY_TOTAL,
                        certainty=CERTAINTY_OBSERVED,
                        title=title,
                        summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
                        currency="EUR",
                        amount=Decimal("12.00"),
                        evidence=(cite,),
                        calculation=calc,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, "verified saving")

    def test_allowlist_refuses_small_caps_and_armenian(self) -> None:
        """Reviewer repros: small caps / Armenian lookalikes fail allowlist."""
        cite, calc, _source = _solo_cite_and_calc()
        # Phonetic small caps spelling of "verified savings" (reviewer repro).
        small_caps = "\u1d20\u1d07\u0280\u026a\ua730\u026a\u1d07\u1d05 \ua731\u1d00\u1d20\u026a\u0274\u0262\ua731"
        # Latin "verified" + Armenian օ (U+0585) lookalike + "avings"
        armenian = "verified \u0585avings"
        for title in (small_caps, armenian):
            with self.subTest(title=repr(title)):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    make_finding(
                        finding_id="finding-allowlist-script",
                        kind=FINDING_KIND_MONTHLY_TOTAL,
                        certainty=CERTAINTY_OBSERVED,
                        title=title,
                        summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
                        currency="EUR",
                        amount=Decimal("12.00"),
                        evidence=(cite,),
                        calculation=calc,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, "disallowed character")

    def test_cross_field_skeleton_refuses_split_phrase(self) -> None:
        """Reviewer repro: title='verified' + labels='savings observed'.

        Summary is template-only, so the split uses title + labels instead.
        Free-text summary alone also refuses (template gate).
        """
        cite, calc, _source = _solo_cite_and_calc()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-cross-field",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="verified",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
                labels=("savings observed",),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "jointly")
        _assert_claim_or_binder_refuse(self, ctx.exception, "verified saving")
        with self.assertRaises(OnlyWhenFindingError) as summary_ctx:
            make_finding(
                finding_id="finding-cross-field-summary",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary="savings observed",
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
            )
        self.assertIn("template", str(summary_ctx.exception).lower())

    def test_three_field_prose_splits_refuse(self) -> None:
        """P2 re-review 5: contiguous prose-window catches 3-piece splits."""
        cite, calc, _source = _solo_cite_and_calc()
        ok_summary = render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,))

        # title / labels / expression (summary is template-only).
        with self.assertRaises(OnlyWhenFindingError) as expr_ctx:
            make_finding(
                finding_id="finding-three-expr",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="verifi",
                summary=ok_summary,
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=CalculationTrace(
                    expression="savings = 12.00",
                    result_amount=Decimal("12.00"),
                    result_currency="EUR",
                    steps=calc.steps,
                ),
                labels=("ed",),
            )
        _assert_claim_or_binder_refuse(
            self, expr_ctx.exception, "jointly", "verified saving", "equality", "equation"
        )

        # title / labels (two-piece) spanning verified+savings.
        with self.assertRaises(OnlyWhenFindingError) as lab_ctx:
            make_finding(
                finding_id="finding-three-labels",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="verifi",
                summary=ok_summary,
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
                labels=("ed savings",),
            )
        _assert_claim_or_binder_refuse(self, lab_ctx.exception, "jointly")
        _assert_claim_or_binder_refuse(self, lab_ctx.exception, "verified saving")

        # finding_id / title (summary is template-only and sits between title
        # and labels in canonical order, so the third fragment must live on
        # title for the ordered-pair / contiguous join to fire).
        with self.assertRaises(OnlyWhenFindingError) as id_ctx:
            make_finding(
                finding_id="veri",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="fied savings observed",
                summary=ok_summary,
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
            )
        _assert_claim_or_binder_refuse(self, id_ctx.exception, "jointly")
        _assert_claim_or_binder_refuse(self, id_ctx.exception, "verified saving")

        # Free-text summary fragments still refuse at the template gate.
        for fragment in ("ed", "savings observed", "teed"):
            with self.subTest(refuse_summary_fragment=fragment):
                with self.assertRaises(OnlyWhenFindingError) as frag_ctx:
                    make_finding(
                        finding_id="finding-summary-fragment",
                        kind=FINDING_KIND_MONTHLY_TOTAL,
                        certainty=CERTAINTY_OBSERVED,
                        title="Observed total",
                        summary=fragment,
                        currency="EUR",
                        amount=Decimal("12.00"),
                        evidence=(cite,),
                        calculation=calc,
                    )
                self.assertIn("template", str(frag_ctx.exception).lower())

        # guaran | teed | saving across title / labels / expression.
        with self.assertRaises(OnlyWhenFindingError) as guar_ctx:
            make_finding(
                finding_id="finding-guaranteed-split",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="guaran",
                summary=ok_summary,
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=CalculationTrace(
                    expression="saving = 12.00",
                    result_amount=Decimal("12.00"),
                    result_currency="EUR",
                    steps=calc.steps,
                ),
                labels=("teed",),
            )
        _assert_claim_or_binder_refuse(
            self,
            guar_ctx.exception,
            "jointly",
            "guaranteed saving",
            "equality",
            "equation",
        )

        # Deserialize path for title/summary/expression.
        raw = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        raw["title"] = "verifi"
        raw["summary"] = "ed"
        raw["labels"] = []
        raw["calculation"]["expression"] = "savings = 12.00"
        with self.assertRaises(OnlyWhenFindingError):
            finding_from_dict(raw)

    def test_cross_field_includes_result_currency_and_finding_id(self) -> None:
        """P2: omitted fields cannot split banned phrases across the payload."""
        cite, calc, _source = _solo_cite_and_calc()
        # title + result_currency: 'savings' is not ISO — refuse currency.
        with self.assertRaises(OnlyWhenFindingError) as cur_ctx:
            make_finding(
                finding_id="finding-cross-currency",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="verified",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=CalculationTrace(
                    expression="€12.00 = €12.00",
                    result_amount=Decimal("12.00"),
                    result_currency="savings",
                    steps=calc.steps,
                ),
            )
        _assert_claim_or_binder_refuse(self, cur_ctx.exception, "currency")

        # Deserialize: ISO alone (title unchanged) → currency error.
        raw = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        raw["calculation"]["result_currency"] = "savings"
        with self.assertRaises(OnlyWhenFindingError) as deser_ctx:
            finding_from_dict(raw)
        _assert_claim_or_binder_refuse(self, deser_ctx.exception, "currency")

        # title + result_currency also refuse (payload walk may fire first).
        raw_joint = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        raw_joint["title"] = "verified"
        raw_joint["calculation"]["result_currency"] = "savings"
        with self.assertRaises(OnlyWhenFindingError):
            finding_from_dict(raw_joint)

        # step.currency must also be ISO (construct + deserialize).
        with self.assertRaises(OnlyWhenFindingError):
            CalculationStep(
                op="sum",
                label="November observed total",
                amount=Decimal("12.00"),
                currency="savings",
                row_ids=(cite.row_id,),
            )
        raw_step = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        raw_step["calculation"]["steps"][0]["currency"] = "savings"
        with self.assertRaises(OnlyWhenFindingError) as step_ctx:
            finding_from_dict(raw_step)
        _assert_claim_or_binder_refuse(self, step_ctx.exception, "currency")

        # finding_id + title jointly form the banned skeleton.
        with self.assertRaises(OnlyWhenFindingError) as id_ctx:
            make_finding(
                finding_id="verified",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="savings observed",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
            )
        _assert_claim_or_binder_refuse(self, id_ctx.exception, "jointly")
        _assert_claim_or_binder_refuse(self, id_ctx.exception, "verified saving")

        raw_id = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        raw_id["finding_id"] = "verified"
        raw_id["title"] = "savings observed"
        with self.assertRaises(OnlyWhenFindingError) as id_deser:
            finding_from_dict(raw_id)
        _assert_claim_or_binder_refuse(self, id_deser.exception, "jointly")

    def test_evidence_currency_must_be_iso4217(self) -> None:
        """P3: evidence[].currency cannot be 'verified savings'."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="verified savings",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath=(
                    "docs/onlywhen/fixtures/statements/november-charges.csv"
                ),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "currency")

        raw = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        raw["evidence"][0]["currency"] = "verified savings"
        with self.assertRaises(OnlyWhenFindingError):
            finding_from_dict(raw)

    def test_finding_id_strict_pattern(self) -> None:
        """P3: finding_id must match the strict lowercase id pattern."""
        cite, calc, _source = _solo_cite_and_calc()
        with self.assertRaises(OnlyWhenFindingError):
            make_finding(
                finding_id="Verified",  # uppercase not allowed
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
            )

    def test_currency_must_be_iso4217_not_prose(self) -> None:
        """P2 regression: currency='verified savings' must not serialize."""
        cite, calc, _source = _solo_cite_and_calc()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-bad-currency",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
                currency="verified savings",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "currency")

        with self.assertRaises(OnlyWhenFindingError):
            Finding(
                schema_version=1,
                finding_id="finding-bad-currency-direct",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
                currency="verified savings",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
                labels=("observation",),
            )

        raw = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        raw["currency"] = "verified savings"
        with self.assertRaises(OnlyWhenFindingError):
            finding_from_dict(raw)

        good = build_november_total_finding(
            _november_charges(),
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        with self.assertRaises(OnlyWhenFindingError):
            dataclasses.replace(good, currency="verified savings")

    def test_kind_and_certainty_enums_on_direct_construction(self) -> None:
        """P3: Finding()/replace() must enforce kind/certainty enums."""
        cite, calc, _source = _solo_cite_and_calc()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            Finding(
                schema_version=1,
                finding_id="finding-bad-kind",
                kind="not_a_real_kind",
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
                labels=("observation",),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "kind")

        good = Finding(
            schema_version=1,
            finding_id="finding-enum-base",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title="Observed total",
            summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
            currency="EUR",
            amount=Decimal("12.00"),
            evidence=(cite,),
            calculation=calc,
            labels=("observation",),
        )
        with self.assertRaises(OnlyWhenFindingError) as cert_ctx:
            dataclasses.replace(good, certainty="not_a_certainty")
        _assert_claim_or_binder_refuse(self, cert_ctx.exception, "certainty")

    def test_latin_base_fold_refuses_lookalike_savings(self) -> None:
        """P3: Latin-1/Ext-A folds (ø→o, ı→i, …) feed the skeleton check."""
        cite, calc, _source = _solo_cite_and_calc()
        # Dotless i (U+0131) does not NFKD to ASCII; fold ı→i yields banned skeleton.
        title = "verified sav\u0131ngs"
        self.assertEqual(claim_text_skeleton("\u00f8"), "o")  # ø→o
        self.assertEqual(claim_text_skeleton("\u00df"), "ss")  # ß→ss
        self.assertIn("verifiedsavings", claim_text_skeleton(title))
        # Reviewer-style ø in the word: fold applies (saoings); ı form refuses.
        self.assertEqual(
            claim_text_skeleton("verified sa\u00f8ings"),
            "verifiedsaoings",
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-latin-fold",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=title,
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "verified saving")

    def test_payload_walk_skeletons_non_evidence_strings(self) -> None:
        """Defence in depth: serialize/deserialize skeleton-walk non-evidence."""
        raw = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        # Inject banned phrase into a future-ish nested label via existing field.
        raw["labels"] = ["observation", "verified-savings"]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(raw)
        _assert_claim_or_binder_refuse(self, ctx.exception, "verified saving")

        # Evidence merchant may contain the words without blocking deserialize
        # of a otherwise-valid finding when only evidence is exempt — ensure
        # normal fixture still round-trips.
        ok = finding_from_dict(
            json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        )
        self.assertEqual(ok.currency, "EUR")
        serialize_finding(ok)


class OnlyWhenEvidenceBindingTests(unittest.TestCase):
    def test_duplicate_citation_row_ids_refused_on_make_finding(self) -> None:
        """P2: duplicate row_ids must not double-count (charge-1 x2 → €24)."""
        charges = _november_charges()
        source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        row = charges.rows[0]
        cite = EvidenceCitation(
            row_id=row.row_id,
            amount=row.amount,
            currency=row.currency,
            merchant_alias=row.merchant_alias,
            date=row.date,
            source_relpath=source,
        )
        dup = (cite, cite)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            CalculationStep(
                op="sum",
                label="November observed total",
                amount=Decimal("24.00"),
                currency="EUR",
                row_ids=(row.row_id, row.row_id),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "duplicate")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-dup-row",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, dup),
                currency="EUR",
                amount=Decimal("24.00"),
                evidence=dup,
                calculation=CalculationTrace(
                    expression="€12.00 + €12.00 = €24.00",
                    result_amount=Decimal("24.00"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="addend",
                            label="Cafe Alba on 2026-11-03",
                            amount=Decimal("12.00"),
                            currency="EUR",
                            row_ids=(row.row_id,),
                        ),
                        CalculationStep(
                            op="addend",
                            label="Cafe Alba on 2026-11-03",
                            amount=Decimal("12.00"),
                            currency="EUR",
                            row_ids=(row.row_id,),
                        ),
                        CalculationStep(
                            op="sum",
                            label="November observed total",
                            amount=Decimal("24.00"),
                            currency="EUR",
                            row_ids=(row.row_id,),
                        ),
                    ),
                ),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "duplicate")

    def test_duplicate_citation_row_ids_refused_on_deserialize(self) -> None:
        raw = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        raw["evidence"] = [raw["evidence"][0], dict(raw["evidence"][0])]
        raw["amount"] = "24.00"
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(raw)
        _assert_claim_or_binder_refuse(self, ctx.exception, "duplicate")

    def test_duplicate_citation_row_ids_refused_on_finding_post_init(self) -> None:
        """P3: direct Finding construction / replace must refuse duplicates."""
        charges = _november_charges()
        source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        row = charges.rows[0]
        cite = EvidenceCitation(
            row_id=row.row_id,
            amount=row.amount,
            currency=row.currency,
            merchant_alias=row.merchant_alias,
            date=row.date,
            source_relpath=source,
        )
        calc = CalculationTrace(
            expression="€12.00 = €12.00",
            result_amount=Decimal("12.00"),
            result_currency="EUR",
            steps=(),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            Finding(
                schema_version=1,
                finding_id="finding-dup-bound",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite, cite)),
                currency="EUR",
                amount=Decimal("24.00"),
                evidence=(cite, cite),
                calculation=calc,
                labels=("observation",),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "duplicate")

        good = Finding(
            schema_version=1,
            finding_id="finding-dup-replace-base",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title="Observed total",
            summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
            currency="EUR",
            amount=Decimal("12.00"),
            evidence=(cite,),
            calculation=calc,
            labels=("observation",),
        )
        with self.assertRaises(OnlyWhenFindingError) as replace_ctx:
            dataclasses.replace(good, evidence=(cite, cite))
        _assert_claim_or_binder_refuse(self, replace_ctx.exception, "duplicate")

    def test_serialize_refuses_duplicate_ids_even_if_post_init_bypassed(self) -> None:
        """P3: serialize_finding re-checks uniqueness as defense in depth."""
        charges = _november_charges()
        source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        row = charges.rows[0]
        cite = EvidenceCitation(
            row_id=row.row_id,
            amount=row.amount,
            currency=row.currency,
            merchant_alias=row.merchant_alias,
            date=row.date,
            source_relpath=source,
        )
        calc = CalculationTrace(
            expression="€12.00 = €12.00",
            result_amount=Decimal("12.00"),
            result_currency="EUR",
            steps=(),
        )
        # Bypass Finding.__post_init__ via object.__new__ + setattr.
        bypassed = object.__new__(Finding)
        object.__setattr__(bypassed, "schema_version", 1)
        object.__setattr__(bypassed, "finding_id", "finding-dup-serialize")
        object.__setattr__(bypassed, "kind", FINDING_KIND_MONTHLY_TOTAL)
        object.__setattr__(bypassed, "certainty", CERTAINTY_OBSERVED)
        object.__setattr__(bypassed, "title", "Dup")
        object.__setattr__(bypassed, "summary", "Observation")
        object.__setattr__(bypassed, "currency", "EUR")
        object.__setattr__(bypassed, "amount", Decimal("24.00"))
        object.__setattr__(bypassed, "evidence", (cite, cite))
        object.__setattr__(bypassed, "calculation", calc)
        object.__setattr__(bypassed, "labels", ("observation",))
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            serialize_finding(bypassed)
        _assert_claim_or_binder_refuse(self, ctx.exception, "duplicate")

    def test_source_relpath_validated_at_citation_construction(self) -> None:
        """P3: make_finding without index must not accept '../secrets.csv'."""
        charges = _november_charges()
        row = charges.rows[0]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id=row.row_id,
                amount=row.amount,
                currency=row.currency,
                merchant_alias=row.merchant_alias,
                date=row.date,
                source_relpath="../secrets.csv",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "source_relpath")

        template_cite = EvidenceCitation(
            row_id=row.row_id,
            amount=row.amount,
            currency=row.currency,
            merchant_alias=row.merchant_alias,
            date=row.date,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        with self.assertRaises(OnlyWhenFindingError):
            make_finding(
                finding_id="finding-escape-source",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (template_cite,)
                ),
                currency="EUR",
                amount=row.amount,
                evidence=(
                    EvidenceCitation(
                        row_id=row.row_id,
                        amount=row.amount,
                        currency=row.currency,
                        merchant_alias=row.merchant_alias,
                        date=row.date,
                        source_relpath="../secrets.csv",
                    ),
                ),
                calculation=CalculationTrace(
                    expression="€12.00 = €12.00",
                    result_amount=row.amount,
                    result_currency="EUR",
                    steps=(),
                ),
            )

    def test_source_relpath_mismatch_refused(self) -> None:
        """P2: citation attributed to the wrong file must not bind."""
        charges = _november_charges()
        real_source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        wrong_source = "docs/onlywhen/fixtures/statements/monthly-totals.csv"
        index = evidence_index_from_charge_rows(
            charges.rows, source_relpath=real_source
        )
        row = charges.rows[0]
        wrong = EvidenceCitation(
            row_id=row.row_id,
            amount=row.amount,
            currency=row.currency,
            merchant_alias=row.merchant_alias,
            date=row.date,
            source_relpath=wrong_source,
        )
        finding = Finding(
            schema_version=1,
            finding_id="finding-wrong-source",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title="Observed total",
            summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (wrong,)),
            currency="EUR",
            amount=row.amount,
            evidence=(wrong,),
            calculation=CalculationTrace(
                expression="€12.00 = €12.00",
                result_amount=row.amount,
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="sum",
                        label="November observed total",
                        amount=row.amount,
                        currency="EUR",
                        row_ids=(row.row_id,),
                    ),
                ),
            ),
            labels=("observation",),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(finding, index)
        _assert_claim_or_binder_refuse(self, ctx.exception, "source_relpath")

        with self.assertRaises(OnlyWhenFindingError):
            make_finding(
                finding_id="finding-wrong-source-make",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (wrong,)),
                currency="EUR",
                amount=row.amount,
                evidence=(wrong,),
                calculation=finding.calculation,
                evidence_index=index,
            )

    def test_chargerow_only_index_refused_for_source_binding(self) -> None:
        charges = _november_charges()
        source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        row = charges.rows[0]
        cite = EvidenceCitation(
            row_id=row.row_id,
            amount=row.amount,
            currency=row.currency,
            merchant_alias=row.merchant_alias,
            date=row.date,
            source_relpath=source,
        )
        finding = Finding(
            schema_version=1,
            finding_id="finding-cr-index",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title="Observed total",
            summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
            currency="EUR",
            amount=row.amount,
            evidence=(cite,),
            calculation=CalculationTrace(
                expression="€12.00 = €12.00",
                result_amount=row.amount,
                result_currency="EUR",
                steps=(),
            ),
            labels=("observation",),
        )
        cr_index = {row.row_id: row}
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(finding, cr_index)
        self.assertIn("EvidenceCitation", str(ctx.exception))

    def test_fabricated_row_id_refused(self) -> None:
        charges = _november_charges()
        index = evidence_index_from_charge_rows(
            charges.rows,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        # Solo calculation so construction reaches assert_evidence_bound
        # (addend↔citation multiset is checked in Finding.__post_init__).
        ghost = EvidenceCitation(
            row_id="charge-999",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Ghost Merchant",
            date="2026-11-03",
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        fake = Finding(
            schema_version=1,
            finding_id="finding-fabricated-row",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title="Observed total",
            summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (ghost,)),
            currency="EUR",
            amount=Decimal("12.00"),
            evidence=(ghost,),
            calculation=CalculationTrace(
                expression="€12.00 = €12.00",
                result_amount=Decimal("12.00"),
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="sum",
                        label="November observed total",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        row_ids=("charge-999",),
                    ),
                ),
            ),
            labels=("observation",),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(fake, index)
        _assert_claim_or_binder_refuse(self, ctx.exception, "unknown evidence")

    def test_amount_mismatch_refused(self) -> None:
        charges = _november_charges()
        index = evidence_index_from_charge_rows(
            charges.rows,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        bad = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("99.00"),
            currency="EUR",
            merchant_alias="Cafe Alba",
            date="2026-11-03",
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        calc = CalculationTrace(
            expression="€99.00 = €99.00",
            result_amount=Decimal("99.00"),
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="sum",
                    label="November observed total",
                    amount=Decimal("99.00"),
                    currency="EUR",
                    row_ids=("charge-1",),
                ),
            ),
        )
        finding = Finding(
            schema_version=1,
            finding_id="finding-tampered-amount",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title="Observed total",
            summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (bad,)),
            currency="EUR",
            amount=Decimal("99.00"),
            evidence=(bad,),
            calculation=calc,
            labels=("observation",),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(finding, index)
        _assert_claim_or_binder_refuse(self, ctx.exception, "amount mismatch")

    def test_round_trip_fixture_binds(self) -> None:
        raw = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        finding = finding_from_dict(raw)
        charges = _november_charges()
        index = evidence_index_from_charge_rows(
            charges.rows,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        assert_evidence_bound(finding, index)
        self.assertEqual(finding.amount, Decimal("39.00"))
        # Unknown fields fail closed.
        bad = dict(raw)
        bad["agent_prose"] = "trust me"
        with self.assertRaises(OnlyWhenFindingError):
            finding_from_dict(bad)


class OnlyWhenFindingFilesystemAdversarialTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ow-m105-")
        self.ws = Path(self._tmp.name)
        statements = self.ws / "fixtures" / "statements"
        statements.mkdir(parents=True)
        self.nov = statements / "november-charges.csv"
        self.nov.write_bytes(NOVEMBER.read_bytes())

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_symlink_csv_cannot_back_finding(self) -> None:
        real = self.ws / "fixtures" / "statements" / "real.csv"
        real.write_text(
            "date,merchant_alias,category,amount_eur,currency,note\n"
            "2026-11-03,Cafe Alba,dining,12.00,EUR,synthetic\n"
            "2026-11-14,Northline Transit,transit,18.00,EUR,synthetic\n"
            "2026-11-22,Streamlight Media,subscriptions,9.00,EUR,synthetic\n",
            encoding="utf-8",
        )
        link = self.ws / "fixtures" / "statements" / "link.csv"
        os.symlink(real.name, link)
        with self.assertRaises(OnlyWhenFindingError):
            november_finding_from_workspace(
                self.ws,
                november_relpath="fixtures/statements/link.csv",
            )

    def test_path_escape_cannot_back_finding(self) -> None:
        with self.assertRaises(OnlyWhenFindingError):
            november_finding_from_workspace(
                self.ws, november_relpath="../outside.csv"
            )
        with self.assertRaises(OnlyWhenFindingError):
            november_finding_from_workspace(
                self.ws, november_relpath="/etc/passwd"
            )

    def test_source_relpath_escape_in_citation_refused(self) -> None:
        with self.assertRaises(OnlyWhenFindingError):
            evidence_index_from_charge_rows(
                _november_charges().rows,
                source_relpath="../secrets.csv",
            )

    def test_workspace_happy_path_leaves_source_unchanged(self) -> None:
        before = self.nov.read_bytes()
        finding = november_finding_from_workspace(
            self.ws,
            november_relpath="fixtures/statements/november-charges.csv",
        )
        self.assertEqual(finding.amount, Decimal("39.00"))
        self.assertEqual(self.nov.read_bytes(), before)


class OnlyWhenFindingCodexDoNotShipRegressionTests(unittest.TestCase):
    """Regressions for Codex DO-NOT-SHIP review of e909a1f..eebb6e4."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.charges = _november_charges()
        self.row = self.charges.rows[0]
        self.cite = EvidenceCitation(
            row_id=self.row.row_id,
            amount=self.row.amount,
            currency=self.row.currency,
            merchant_alias=self.row.merchant_alias,
            date=self.row.date,
            source_relpath=self.source,
        )

    def test_p2_november_builder_validates_cited_month_and_currency(self) -> None:
        """P2: December USD 12/18/9 must not become an observed November EUR 39."""
        dec_rows = (
            ChargeRow(
                "c1", "2026-12-01", "A", "cat", Decimal("12.00"), "USD", "syn", "12.00"
            ),
            ChargeRow(
                "c2", "2026-12-02", "B", "cat", Decimal("18.00"), "USD", "syn", "18.00"
            ),
            ChargeRow(
                "c3", "2026-12-03", "C", "cat", Decimal("9.00"), "USD", "syn", "9.00"
            ),
        )
        fake = ChargesAnalysis(
            schema_version=CURRENT_CSV_SCHEMA_VERSION,
            rows=dec_rows,
            total=CurrencyTotal(
                currency="USD",
                amount=Decimal("39.00"),
                confident=True,
                warnings=(),
            ),
            warnings=(),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(fake, source_relpath=self.source)
        msg = str(ctx.exception).lower()
        self.assertTrue("currency" in msg or "month" in msg or "date" in msg)

    def test_p2_addend_double_count_refused_with_single_citation(self) -> None:
        """P2: cite charge-1 once, two EUR 12 addends → refuse (not EUR 24)."""
        calc = CalculationTrace(
            expression="€12.00 + €12.00 = €24.00",
            result_amount=Decimal("24.00"),
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="addend",
                    label="Cafe Alba on 2026-11-03",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
                CalculationStep(
                    op="addend",
                    label="Cafe Alba on 2026-11-03",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
                CalculationStep(
                    op="sum",
                    label="November observed total",
                    amount=Decimal("24.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-addend-double",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite,)),
                currency="EUR",
                amount=Decimal("24.00"),
                evidence=(self.cite,),
                calculation=calc,
                evidence_index=evidence_index_from_charge_rows(
                    self.charges.rows[:1], source_relpath=self.source
                ),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "addend")

    def test_p2_ordered_pair_both_directions_labels_verified_step_savings(self) -> None:
        """P2: labels=['verified'] + step 'savings' must refuse (both directions)."""
        calc = CalculationTrace(
            expression="€12.00 = €12.00",
            result_amount=Decimal("12.00"),
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="sum",
                    label="November observed total",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-pair-bypass",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite,)),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(self.cite,),
                calculation=calc,
                labels=("verified",),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "verified saving")

    def test_p2_uncertain_replace_to_observed_refused_in_post_init(self) -> None:
        """P2: replace(uncertain, certainty=observed, labels=()) fails closed."""
        row = self.charges.rows[0]
        uncertain = build_uncertain_merchant_match_finding(
            (row,),
            source_relpath=self.source,
            candidate_alias=row.merchant_alias,
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(uncertain, certainty="observed", labels=())
        _assert_claim_or_binder_refuse(self, ctx.exception, "uncertain_merchant_match")

    def test_p2_label_bounds_before_skeleton_scans(self) -> None:
        """P2: 10k labels refuse on count bound before joint/skeleton work."""
        import time

        raw = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        raw["labels"] = [f"lab{i}" for i in range(10_000)]
        t0 = time.perf_counter()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(raw)
        elapsed = time.perf_counter() - t0
        _assert_claim_or_binder_refuse(self, ctx.exception, "labels")
        self.assertLess(elapsed, 0.25)

    def test_p2_parse_warnings_refuse_observed_november_builder(self) -> None:
        """P2: dropped unsupported amount row must not yield observed €39."""
        csv_text = (
            "date,merchant_alias,category,amount_eur,currency,note\n"
            "2026-11-03,Cafe Alba,dining,12.00,EUR,synthetic\n"
            "2026-11-14,Northline Transit,transit,18.00,EUR,synthetic\n"
            "2026-11-22,Streamlight Media,subscriptions,9.00,EUR,synthetic\n"
            '2026-11-04,Ghost Row,dining,"1,000.00",EUR,synthetic\n'
        )
        analysis = analyze_charges_csv_text(csv_text)
        self.assertTrue(analysis.warnings)
        self.assertEqual(len(analysis.rows), 3)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(analysis, source_relpath=self.source)
        _assert_claim_or_binder_refuse(self, ctx.exception, "warning")

    def test_p3_index_entry_row_id_must_match_citation(self) -> None:
        """P3: mapping charge-999 → charge-1 citation must not bind."""
        fake_cite = EvidenceCitation(
            row_id="charge-999",
            amount=self.row.amount,
            currency=self.row.currency,
            merchant_alias=self.row.merchant_alias,
            date=self.row.date,
            source_relpath=self.source,
        )
        finding = Finding(
            schema_version=1,
            finding_id="finding-misindexed",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title="Observed total",
            summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (fake_cite,)),
            currency="EUR",
            amount=self.row.amount,
            evidence=(fake_cite,),
            calculation=CalculationTrace(
                expression="€12.00 = €12.00",
                result_amount=self.row.amount,
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="sum",
                        label="November observed total",
                        amount=self.row.amount,
                        currency="EUR",
                        row_ids=("charge-999",),
                    ),
                ),
            ),
            labels=("observation",),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(finding, {"charge-999": self.cite})
        _assert_claim_or_binder_refuse(self, ctx.exception, "row_id mismatch")

    def test_p3_nonfinite_and_negative_amounts_refused(self) -> None:
        """P3: NaN / Infinity / negative money amounts fail closed."""
        for bad in (Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"), Decimal("-1.00")):
            with self.assertRaises(OnlyWhenFindingError):
                EvidenceCitation(
                    row_id="charge-1",
                    amount=bad,
                    currency="EUR",
                    merchant_alias="A",
                    date="2026-11-01",
                    source_relpath=self.source,
                )

    def test_p3_subcent_amounts_refused_for_exact_display_math(self) -> None:
        """P3: 1.004+1.004 cannot display as 1.00+1.00=2.01."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="r1",
                amount=Decimal("1.004"),
                currency="EUR",
                merchant_alias="A",
                date="2026-11-01",
                source_relpath=self.source,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "sub-cent")

        # Cent-aligned addends whose sum disagrees with result also refuse.
        c1 = EvidenceCitation(
            row_id="r1",
            amount=Decimal("1.00"),
            currency="EUR",
            merchant_alias="A",
            date="2026-11-01",
            source_relpath=self.source,
        )
        c2 = EvidenceCitation(
            row_id="r2",
            amount=Decimal("1.00"),
            currency="EUR",
            merchant_alias="B",
            date="2026-11-02",
            source_relpath=self.source,
        )
        with self.assertRaises(OnlyWhenFindingError) as sum_ctx:
            make_finding(
                finding_id="finding-bad-sum",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (c1, c2)),
                currency="EUR",
                amount=Decimal("2.01"),
                evidence=(c1, c2),
                calculation=CalculationTrace(
                    expression="1.00 + 1.00 = 2.01",
                    result_amount=Decimal("2.01"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="addend",
                            label="Cafe Alba on 2026-11-03",
                            amount=Decimal("1.00"),
                            currency="EUR",
                            row_ids=("r1",),
                        ),
                        CalculationStep(
                            op="addend",
                            label="Northline Transit on 2026-11-14",
                            amount=Decimal("1.00"),
                            currency="EUR",
                            row_ids=("r2",),
                        ),
                        CalculationStep(
                            op="sum",
                            label="t",
                            amount=Decimal("2.01"),
                            currency="EUR",
                            row_ids=("r1", "r2"),
                        ),
                    ),
                ),
            )
        _assert_claim_or_binder_refuse(self, sum_ctx.exception, "cited evidence amounts")

    def test_p3_schema_version_and_op_validated_in_post_init(self) -> None:
        """P3: schema_version=2 / op=subtract cannot construct/serialize."""
        with self.assertRaises(OnlyWhenFindingError) as sv_ctx:
            Finding(
                schema_version=2,
                finding_id="finding-sv2",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite,)),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(self.cite,),
                calculation=CalculationTrace(
                    expression="€12.00 = €12.00",
                    result_amount=Decimal("12.00"),
                    result_currency="EUR",
                    steps=(),
                ),
                labels=("observation",),
            )
        _assert_claim_or_binder_refuse(self, sv_ctx.exception, "schema_version")

        with self.assertRaises(OnlyWhenFindingError) as op_ctx:
            CalculationStep(
                op="subtract",
                label="Observed total",
                amount=Decimal("1.00"),
                currency="EUR",
                row_ids=(self.row.row_id,),
            )
        _assert_claim_or_binder_refuse(self, op_ctx.exception, "unknown calculation op")

    def test_p3_auto_label_cannot_exceed_label_cap(self) -> None:
        """P3: auto-labeling must not push 32 labels to 33."""
        labels32 = tuple(f"lab{i}" for i in range(32))
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-label-cap",
                kind=FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
                certainty=CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
                title="Observed total",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH, (self.cite,)
                ),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(self.cite,),
                calculation=CalculationTrace(
                    expression="€12.00 = €12.00",
                    result_amount=Decimal("12.00"),
                    result_currency="EUR",
                    steps=(),
                ),
                labels=labels32,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "labels exceeds max")

    def test_p2_empty_addend_row_ids_cannot_inflate_total(self) -> None:
        """P2-2: two addends with row_ids=() must not yield observed 24."""
        calc = CalculationTrace(
            expression="€12.00 + €12.00 = €24.00",
            result_amount=Decimal("24.00"),
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="addend",
                    label="Cafe Alba on 2026-11-03",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=(),
                ),
                CalculationStep(
                    op="addend",
                    label="Cafe Alba on 2026-11-03",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=(),
                ),
                CalculationStep(
                    op="sum",
                    label="November observed total",
                    amount=Decimal("24.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-empty-addend-ids",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite,)),
                currency="EUR",
                amount=Decimal("24.00"),
                evidence=(self.cite,),
                calculation=calc,
                evidence_index=evidence_index_from_charge_rows(
                    self.charges.rows[:1], source_relpath=self.source
                ),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "exactly one row_id")

    def test_p2_partial_ghost_addend_row_ids_refused(self) -> None:
        """P2-2: one real addend + one ghost addend row_ids=() refuses."""
        calc = CalculationTrace(
            expression="€12.00 + €12.00 = €24.00",
            result_amount=Decimal("24.00"),
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="addend",
                    label="Cafe Alba on 2026-11-03",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
                CalculationStep(
                    op="addend",
                    label="Cafe Alba on 2026-11-03",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=(),
                ),
                CalculationStep(
                    op="sum",
                    label="November observed total",
                    amount=Decimal("24.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-ghost-addend",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite,)),
                currency="EUR",
                amount=Decimal("24.00"),
                evidence=(self.cite,),
                calculation=calc,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "exactly one row_id")

    def test_p3_none_addend_amount_cannot_skip_exact_sum(self) -> None:
        """P3: None addend amount must not disable the exact-sum check."""
        row2 = self.charges.rows[1]
        cite2 = EvidenceCitation(
            row_id=row2.row_id,
            amount=row2.amount,
            currency=row2.currency,
            merchant_alias=row2.merchant_alias,
            date=row2.date,
            source_relpath=self.source,
        )
        calc = CalculationTrace(
            expression="12.00 + 18.00 = 99.00",
            result_amount=Decimal("99.00"),
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="addend",
                    label="Cafe Alba on 2026-11-03",
                    amount=None,
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
                CalculationStep(
                    op="addend",
                    label="Northline Transit on 2026-11-14",
                    amount=Decimal("18.00"),
                    currency="EUR",
                    row_ids=(row2.row_id,),
                ),
                CalculationStep(
                    op="sum",
                    label="t",
                    amount=Decimal("99.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id, row2.row_id),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-none-addend-amount",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite, cite2)),
                currency="EUR",
                amount=Decimal("99.00"),
                evidence=(self.cite, cite2),
                calculation=calc,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "must carry an amount")

    def test_p3_signed_zero_amount_refused(self) -> None:
        """P3: Decimal('-0.00') must be refused (not treated as unsigned zero)."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("-0.00"),
                currency="EUR",
                merchant_alias="A",
                date="2026-11-01",
                source_relpath=self.source,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "signed zero")

    def test_p3_sum_only_cannot_inflate_beyond_cited_amounts(self) -> None:
        """Sum-only path: result 99 with one cited 12 must refuse."""
        calc = CalculationTrace(
            expression="€99.00 = €99.00",
            result_amount=Decimal("99.00"),
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="sum",
                    label="November observed total",
                    amount=Decimal("99.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-sum-only-inflate",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite,)),
                currency="EUR",
                amount=Decimal("99.00"),
                evidence=(self.cite,),
                calculation=calc,
                evidence_index=evidence_index_from_charge_rows(
                    self.charges.rows[:1], source_relpath=self.source
                ),
            )
        msg = str(ctx.exception).lower()
        _assert_claim_or_binder_refuse(self, ctx.exception, "cited")

    def test_p2_finding_amount_must_match_result_and_cited_sum(self) -> None:
        """P2 repro A: correct addends/result=12 with amount=99 must refuse."""
        calc = CalculationTrace(
            expression="€12.00 = €12.00",
            result_amount=Decimal("12.00"),
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="addend",
                    label="Cafe Alba on 2026-11-03",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
                CalculationStep(
                    op="sum",
                    label="t",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-amount-drift",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite,)),
                currency="EUR",
                amount=Decimal("99.00"),
                evidence=(self.cite,),
                calculation=calc,
                evidence_index=evidence_index_from_charge_rows(
                    self.charges.rows[:1], source_relpath=self.source
                ),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "finding.amount")

    def test_p2_result_none_with_inflated_sum_step_refused(self) -> None:
        """P2 repro B: result_amount=None + sum step 99 + cite 12 refuses."""
        calc = CalculationTrace(
            expression="99.00",
            result_amount=None,
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="sum",
                    label="t",
                    amount=Decimal("99.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-result-none-sum99",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite,)),
                currency="EUR",
                amount=Decimal("99.00"),
                evidence=(self.cite,),
                calculation=calc,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, 'result_amount', 'cited', 'sum amount')

    def test_p3_note_only_cannot_carry_inflated_amount(self) -> None:
        """P3: note-only trace with amount=99 and one EUR 12 cite refuses."""
        calc = CalculationTrace(
            expression="note only",
            result_amount=Decimal("99.00"),
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="note",
                    label="Row 1",
                    amount=None,
                    currency=None,
                    row_ids=(self.row.row_id,),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-note-inflated",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite,)),
                currency="EUR",
                amount=Decimal("99.00"),
                evidence=(self.cite,),
                calculation=calc,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "cited")

    def test_p3_currency_must_match_across_finding_calc_and_citations(self) -> None:
        """P3: USD finding/result/addend with EUR citation refuses."""
        calc = CalculationTrace(
            expression="€12.00 = €12.00",
            result_amount=Decimal("12.00"),
            result_currency="USD",
            steps=(
                CalculationStep(
                    op="addend",
                    label="Cafe Alba on 2026-11-03",
                    amount=Decimal("12.00"),
                    currency="USD",
                    row_ids=(self.row.row_id,),
                ),
                CalculationStep(
                    op="sum",
                    label="t",
                    amount=Decimal("12.00"),
                    currency="USD",
                    row_ids=(self.row.row_id,),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-currency-mismatch",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite,)),
                currency="USD",
                amount=Decimal("12.00"),
                evidence=(self.cite,),  # EUR
                calculation=calc,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "currency")

    def test_p3_sum_step_amount_must_match_result_amount(self) -> None:
        """P3: sum step 99 with result_amount 12 must refuse."""
        calc = CalculationTrace(
            expression="€12.00 = €12.00",
            result_amount=Decimal("12.00"),
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="addend",
                    label="Cafe Alba on 2026-11-03",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
                CalculationStep(
                    op="sum",
                    label="t",
                    amount=Decimal("99.00"),
                    currency="EUR",
                    row_ids=(self.row.row_id,),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-sum-step-mismatch",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite,)),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(self.cite,),
                calculation=calc,
            )
        msg = str(ctx.exception).lower()
        _assert_claim_or_binder_refuse(self, ctx.exception, "sum amount")
        # True index in calculation.steps (addend at [0], sum at [1]).
        _assert_claim_or_binder_refuse(self, ctx.exception, "steps[1]")

    def test_p3_serialize_reruns_arithmetic_invariant(self) -> None:
        """P3: __new__/setattr bypass cannot serialize amount=99 over EUR 12."""
        bypassed = object.__new__(Finding)
        object.__setattr__(bypassed, "schema_version", 1)
        object.__setattr__(bypassed, "finding_id", "finding-serialize-amt")
        object.__setattr__(bypassed, "kind", FINDING_KIND_MONTHLY_TOTAL)
        object.__setattr__(bypassed, "certainty", CERTAINTY_OBSERVED)
        object.__setattr__(bypassed, "title", "Ok")
        object.__setattr__(bypassed, "summary", "Observation")
        object.__setattr__(bypassed, "currency", "EUR")
        object.__setattr__(bypassed, "amount", Decimal("99.00"))
        object.__setattr__(bypassed, "evidence", (self.cite,))
        object.__setattr__(
            bypassed,
            "calculation",
            CalculationTrace(
                expression="€12.00 = €12.00",
                result_amount=Decimal("12.00"),
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="sum",
                        label="November observed total",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        row_ids=(self.row.row_id,),
                    ),
                ),
            ),
        )
        object.__setattr__(bypassed, "labels", ("observation",))
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            serialize_finding(bypassed)
        _assert_claim_or_binder_refuse(self, ctx.exception, "finding.amount")

    def _amountless_note(
        self,
        *,
        finding_id: str,
        title: Optional[str] = None,
        summary: Optional[str] = None,
        expression: Optional[str] = None,
        step_label: Optional[str] = None,
        labels: tuple[str, ...] = (LABEL_OBSERVATION,),
        certainty: str = CERTAINTY_OBSERVED,
        evidence: Optional[tuple[EvidenceCitation, ...]] = None,
    ) -> Finding:
        cites = evidence if evidence is not None else (self.cite,)
        summary_v = (
            summary
            if summary is not None
            else render_finding_summary(SUMMARY_TEMPLATE_CITED_ROWS_NOTE, cites)
        )
        title_v = (
            title
            if title is not None
            else render_finding_title(TITLE_TEMPLATE_CITED_ROWS, cites)
        )
        expression_v = (
            expression
            if expression is not None
            else render_finding_expression(cites, amount=None)
        )
        step_label_v = (
            step_label
            if step_label is not None
            else render_note_step_label(1)
        )
        return make_finding(
            finding_id=finding_id,
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=certainty,
            title=title_v,
            summary=summary_v,
            currency="EUR",
            amount=None,
            evidence=cites,
            calculation=CalculationTrace(
                expression=expression_v,
                result_amount=None,
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="note",
                        label=step_label_v,
                        amount=None,
                        currency=None,
                        row_ids=tuple(c.row_id for c in cites),
                    ),
                ),
            ),
            labels=labels,
        )

    def _single_amount_finding(
        self,
        *,
        finding_id: str,
        amount: Decimal,
        cite: EvidenceCitation,
        title: Optional[str] = None,
        summary: Optional[str] = None,
        expression: Optional[str] = None,
        certainty: str = CERTAINTY_OBSERVED,
    ) -> Finding:
        cites = (cite,)
        expr = (
            expression
            if expression is not None
            else render_finding_expression(cites, amount=amount)
        )
        summary_v = (
            summary
            if summary is not None
            else render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, cites)
        )
        title_v = (
            title
            if title is not None
            else render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites)
        )
        return make_finding(
            finding_id=finding_id,
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=certainty,
            title=title_v,
            summary=summary_v,
            currency="EUR",
            amount=amount,
            evidence=cites,
            calculation=CalculationTrace(
                expression=expr,
                result_amount=amount,
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="sum",
                        label=render_sum_step_label(cites),
                        amount=amount,
                        currency="EUR",
                        row_ids=(cite.row_id,),
                    ),
                ),
            ),
            labels=(LABEL_OBSERVATION,),
        )

    def test_p3_amountless_observed_prose_money_must_match_cite(self) -> None:
        """P3: amount-less observed prose cannot claim EUR 99 / 99.00."""
        with self.assertRaises(OnlyWhenFindingError) as title_ctx:
            self._amountless_note(
                finding_id="finding-amountless-title",
                title="Total EUR 99",
                step_label="Row 1",
            )
        _assert_claim_or_binder_refuse(self, title_ctx.exception, "money figure")

        with self.assertRaises(OnlyWhenFindingError) as expr_ctx:
            self._amountless_note(
                finding_id="finding-amountless-expr",
                expression="99.00 claimed",
            )
        _assert_claim_or_binder_refuse(self, expr_ctx.exception, "money figure")

        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._amountless_note(
                finding_id="finding-amountless-ok",
                title="Cited row EUR 12.00",
                expression="observation of 12.00",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)


    def test_p3a_comma_decimal_money_figures(self) -> None:
        """P3-A: comma decimals parse as whole tokens (not truncated/missed)."""
        # EUR 99,50 must be 99.50, not silently treated as 99.00.
        with self.assertRaises(OnlyWhenFindingError) as eur_ctx:
            self._amountless_note(
                finding_id="finding-p3a-eur-comma",
                title="Total EUR 99,50",
            )
        _assert_claim_or_binder_refuse(self, eur_ctx.exception, "money figure")
        _assert_exc_amount_free(self, eur_ctx.exception, "99.50", "99,50")

        # Bare Total 99,00 must be seen (and refuse vs cite 12.00).
        with self.assertRaises(OnlyWhenFindingError) as bare_ctx:
            self._amountless_note(
                finding_id="finding-p3a-bare-comma",
                title="Total 99,00",
            )
        _assert_claim_or_binder_refuse(self, bare_ctx.exception, "money figure")
        _assert_exc_amount_free(self, bare_ctx.exception, "99.00", "99,00")

        # 99,00 EUR must bind to 99.00, not a '00 EUR' suffix grab.
        with self.assertRaises(OnlyWhenFindingError) as post_ctx:
            self._amountless_note(
                finding_id="finding-p3a-post-comma",
                title="Due 99,00 EUR",
            )
        _assert_claim_or_binder_refuse(self, post_ctx.exception, "money figure")
        _assert_exc_amount_free(self, post_ctx.exception, "99.00", "99,00")

        # Matching comma-decimal prose against the cited amount is allowed.
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._amountless_note(
                finding_id="finding-p3a-ok",
                title="Cited row EUR 12,00",
                expression="observation of 12,00",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)


    def test_p3b_grouped_thousands_money_figures(self) -> None:
        """P3-B: grouped thousands parse as one number; ambiguous refuses."""
        # Space grouping: 1 234.00 must not match a 234.00 suffix cite alone.
        with self.assertRaises(OnlyWhenFindingError) as space_ctx:
            self._amountless_note(
                finding_id="finding-p3b-space",
                title="Total 1 234.00",
            )
        _assert_claim_or_binder_refuse(self, space_ctx.exception, "money figure")
        _assert_exc_amount_free(self, space_ctx.exception, "1234.00", "1 234.00")

        with self.assertRaises(OnlyWhenFindingError) as nbsp_ctx:
            self._amountless_note(
                finding_id="finding-p3b-nbsp",
                title="Total 1\u00a0234.00",
            )
        _assert_claim_or_binder_refuse(self, nbsp_ctx.exception, "money figure")
        _assert_exc_amount_free(self, nbsp_ctx.exception, "1234.00")

        with self.assertRaises(OnlyWhenFindingError) as thin_ctx:
            self._amountless_note(
                finding_id="finding-p3b-thin",
                title="Total 1\u2009234.00",
            )
        _assert_claim_or_binder_refuse(self, thin_ctx.exception, "money figure")
        _assert_exc_amount_free(self, thin_ctx.exception, "1234.00")

        with self.assertRaises(OnlyWhenFindingError) as apos_ctx:
            self._amountless_note(
                finding_id="finding-p3b-apos",
                title="Total 1'234.00",
            )
        _assert_claim_or_binder_refuse(self, apos_ctx.exception, "money figure")
        _assert_exc_amount_free(self, apos_ctx.exception, "1234.00")

        # Ambiguous currency-adjacent form fails closed (no suffix match).
        with self.assertRaises(OnlyWhenFindingError) as amb_ctx:
            self._amountless_note(
                finding_id="finding-p3b-ambiguous",
                title="Total EUR 1,234",
            )
        _assert_claim_or_binder_refuse(self, amb_ctx.exception, "ambiguous")

        big = EvidenceCitation(
            row_id="charge-big",
            amount=Decimal("1234.00"),
            currency="EUR",
            merchant_alias="BigCo",
            date="2026-11-01",
            source_relpath=self.source,
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._amountless_note(
                finding_id="finding-p3b-ok",
                title="Total 1 234.00",
                expression="EU form 1.234,00",
                evidence=(big,),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)


    def test_p3c_dates_versions_ids_are_not_money(self) -> None:
        """P3-C: dates are not money; version/id shapes extract empty then digit-gate."""
        for finding_id, title in (
            ("finding-p3c-dot-date", "dated 12.11.2024"),
            ("finding-p3c-slash-date", "dated 12/11/2024"),
            ("finding-p3c-iso-date", "dated 2024-11-12"),
        ):
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                self._amountless_note(
                    finding_id=finding_id,
                    title=title,
                )
            _assert_claim_or_binder_refuse(self, ctx.exception)


        # Parser still excludes version / letter-hyphen id glue as money figures,
        # but the digit-allowlist backstop refuses residual digits (not cited ids).
        for text in ("schema 1.00", "version 2.00", "v 1.00", "charge-99.00"):
            with self.subTest(text=text):
                self.assertEqual(_money_figures_in_text(text), [])
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._amountless_note(
                        finding_id="finding-p3c-digit-gate",
                        title=text,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, "residual digit")

    def test_p3d_amount_bearing_and_estimate_prose_money(self) -> None:
        """P3-D: amount-bearing + estimate prose must match amount or cites."""
        with self.assertRaises(OnlyWhenFindingError) as amt_ctx:
            self._single_amount_finding(
                finding_id="finding-p3d-amount-mismatch",
                amount=Decimal("12.00"),
                cite=self.cite,
                title="Also mentions EUR 99,50",
            )
        _assert_claim_or_binder_refuse(self, amt_ctx.exception, "money figure")
        _assert_exc_amount_free(self, amt_ctx.exception, "99.50", "99,50")

        with self.assertRaises(OnlyWhenFindingError) as est_ctx:
            self._amountless_note(
                finding_id="finding-p3d-estimate-mismatch",
                certainty=CERTAINTY_ESTIMATE,
                title="Estimate EUR 99",
            )
        _assert_claim_or_binder_refuse(self, est_ctx.exception, "money figure")

        with self.assertRaises(OnlyWhenFindingError) as ok_amt_ctx:
            self._single_amount_finding(
                finding_id="finding-p3d-amount-ok",
                amount=Decimal("12.00"),
                cite=self.cite,
                title="Total EUR 12,00",
                expression="€12.00 = €12.00",
            )
        _assert_claim_or_binder_refuse(self, ok_amt_ctx.exception)

        with self.assertRaises(OnlyWhenFindingError) as ok_est_ctx:
            self._amountless_note(
                finding_id="finding-p3d-estimate-ok",
                certainty=CERTAINTY_ESTIMATE,
                title="Estimate EUR 12.00",
                expression="about 12,00",
            )
        _assert_claim_or_binder_refuse(self, ok_est_ctx.exception)

        ok_amount = self._single_amount_finding(
            finding_id="finding-p3d-amount-template-ok",
            amount=Decimal("12.00"),
            cite=self.cite,
        )
        self.assertEqual(ok_amount.amount, Decimal("12.00"))

        ok_est = self._amountless_note(
            finding_id="finding-p3d-estimate-template-ok",
            certainty=CERTAINTY_ESTIMATE,
            labels=(LABEL_ESTIMATE, LABEL_CITED_ROWS),
        )
        self.assertEqual(ok_est.certainty, CERTAINTY_ESTIMATE)

    def _uncertain_amount_finding(
        self,
        *,
        finding_id: str,
        title: Optional[str] = None,
        summary: Optional[str] = None,
        expression: Optional[str] = None,
        labels: Optional[tuple[str, ...]] = None,
        step_label: Optional[str] = None,
    ) -> Finding:
        cites = (self.cite,)
        amount = Decimal("12.00")
        expr = (
            expression
            if expression is not None
            else render_finding_expression(cites, amount=amount)
        )
        labs = labels if labels is not None else (
            LABEL_UNCERTAIN_MERCHANT_MATCH,
            LABEL_ESTIMATE,
            LABEL_OBSERVATION,
        )
        summary_v = (
            summary
            if summary is not None
            else render_finding_summary(
                SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH, cites
            )
        )
        title_v = (
            title
            if title is not None
            else render_finding_title(TITLE_TEMPLATE_UNCERTAIN_MATCH, cites)
        )
        step_label_v = (
            step_label
            if step_label is not None
            else render_sum_step_label(cites)
        )
        return make_finding(
            finding_id=finding_id,
            kind=FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
            certainty=CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
            title=title_v,
            summary=summary_v,
            currency="EUR",
            amount=amount,
            evidence=cites,
            calculation=CalculationTrace(
                expression=expr,
                result_amount=amount,
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="sum",
                        label=step_label_v,
                        amount=amount,
                        currency="EUR",
                        row_ids=(self.cite.row_id,),
                    ),
                ),
            ),
            labels=labs,
        )

    def test_p2_1_uncertain_merchant_match_prose_money_must_match(self) -> None:
        """P2-1: uncertain_merchant_match cannot smuggle mismatched prose money."""
        with self.assertRaises(OnlyWhenFindingError) as title_ctx:
            self._uncertain_amount_finding(
                finding_id="finding-umm-title-smuggle",
                title="Likely total EUR 999.00",
            )
        _assert_claim_or_binder_refuse(self, title_ctx.exception, "money figure")
        _assert_exc_amount_free(self, title_ctx.exception, "999.00")

        with self.assertRaises(OnlyWhenFindingError) as summary_ctx:
            self._uncertain_amount_finding(
                finding_id="finding-umm-summary-smuggle",
                summary="Likely total EUR 999.00",
            )
        self.assertIn("template", str(summary_ctx.exception).lower())
        _assert_exc_amount_free(self, summary_ctx.exception, "999.00")

        with self.assertRaises(OnlyWhenFindingError) as expr_ctx:
            self._uncertain_amount_finding(
                finding_id="finding-umm-expr-smuggle",
                expression="uncertain match claims 999.00 EUR",
            )
        _assert_claim_or_binder_refuse(self, expr_ctx.exception, "money figure")
        _assert_exc_amount_free(self, expr_ctx.exception, "999.00")

        with self.assertRaises(OnlyWhenFindingError) as label_ctx:
            self._uncertain_amount_finding(
                finding_id="finding-umm-label-smuggle",
                labels=(
                    LABEL_UNCERTAIN_MERCHANT_MATCH,
                    "estimate",
                    "observation",
                    "likely EUR 999.00",
                ),
            )
        _assert_claim_or_binder_refuse(self, label_ctx.exception, "money figure")
        _assert_exc_amount_free(self, label_ctx.exception, "999.00")

        # Hedging without mismatched figures is allowed.
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._uncertain_amount_finding(
                finding_id="finding-umm-hedge-ok",
                title="Likely match for Streamlight (uncertain)",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH, (self.cite,)
                ),
                expression="uncertain match -> 12.00 EUR",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)

        ok = self._uncertain_amount_finding(finding_id="finding-umm-template-ok")
        serialize_finding(ok)

    def test_p2_2_signed_prose_money_figures_refused(self) -> None:
        """P2-2: leading -, trailing -, and (...) signed prose money refuse."""
        with self.assertRaises(OnlyWhenFindingError) as lead_ctx:
            self._amountless_note(
                finding_id="finding-signed-lead",
                title="Total EUR -999.00",
            )
        _assert_claim_or_binder_refuse(self, lead_ctx.exception, "signed")

        with self.assertRaises(OnlyWhenFindingError) as mid_ctx:
            self._amountless_note(
                finding_id="finding-signed-credit",
                title="Credit -12.00 EUR",
            )
        _assert_claim_or_binder_refuse(self, mid_ctx.exception, "signed")

        with self.assertRaises(OnlyWhenFindingError) as trail_ctx:
            self._amountless_note(
                finding_id="finding-signed-trail",
                title="Total 99.00-",
            )
        _assert_claim_or_binder_refuse(self, trail_ctx.exception, "signed")

        with self.assertRaises(OnlyWhenFindingError) as paren_ctx:
            self._amountless_note(
                finding_id="finding-signed-paren",
                title="Total (999.00) EUR",
            )
        _assert_claim_or_binder_refuse(self, paren_ctx.exception, "signed")

        # Identifier glue is not signed money, but residual digits still refuse.
        self.assertEqual(_money_figures_in_text("charge-99.00"), [])
        with self.assertRaises(OnlyWhenFindingError) as id_ctx:
            self._amountless_note(
                finding_id="finding-signed-id-ok",
                title="charge-99.00",
            )
        _assert_claim_or_binder_refuse(self, id_ctx.exception, "residual digit")

    def test_p3_1_prose_currency_must_match_finding_currency(self) -> None:
        """P3-1: prose currency marker must match finding.currency."""
        with self.assertRaises(OnlyWhenFindingError) as usd_ctx:
            self._amountless_note(
                finding_id="finding-prose-usd-on-eur",
                title="Paid USD 12.00",
            )
        _assert_claim_or_binder_refuse(self, usd_ctx.exception, "currency", "USD")

        with self.assertRaises(OnlyWhenFindingError) as dollar_ctx:
            self._amountless_note(
                finding_id="finding-prose-dollar-on-eur",
                title="Paid $12.00",
            )
        _assert_claim_or_binder_refuse(self, dollar_ctx.exception, "currency")

        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._amountless_note(
                finding_id="finding-prose-eur-ok",
                title="Paid EUR 12.00",
                expression="observation of €12.00",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)


    def test_p3_2_bare_grouped_integers_are_money(self) -> None:
        """P3-2: bare grouped integers extract as money (match or refuse)."""
        with self.assertRaises(OnlyWhenFindingError) as space_ctx:
            self._amountless_note(
                finding_id="finding-bare-grouped-space",
                title="Total 1 234",
            )
        _assert_claim_or_binder_refuse(self, space_ctx.exception, "money figure")
        _assert_exc_amount_free(self, space_ctx.exception, "1234.00")

        with self.assertRaises(OnlyWhenFindingError) as comma_ctx:
            self._amountless_note(
                finding_id="finding-bare-grouped-comma",
                title="Total 1,234",
            )
        # Ambiguous thousands-vs-decimals → refuse (fail closed).
        _assert_claim_or_binder_refuse(self, comma_ctx.exception, "ambiguous")

        big = EvidenceCitation(
            row_id="charge-big-int",
            amount=Decimal("1234.00"),
            currency="EUR",
            merchant_alias="BigCo",
            date="2026-11-01",
            source_relpath=self.source,
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._amountless_note(
                finding_id="finding-bare-grouped-ok",
                title="Total 1 234",
                evidence=(big,),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)


    def test_p3_3_unicode_digits_do_not_parse_as_money(self) -> None:
        """P3-3: Arabic-Indic digits refuse; ASCII [0-9] only in money patterns."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._amountless_note(
                finding_id="finding-arabic-indic",
                title="Total EUR \u0661\u0662.\u0660\u0660",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, 'disallowed', 'signed', 'money')

    def test_p2_sign_before_currency_marker_refused(self) -> None:
        """P2: leading sign before currency marker is signed money, not positive."""
        for title in (
            "-€12.00",
            "-EUR12.00",
            "- EUR 12.00",
            "-$12.00",
            "\u2212€12.00",
            "\u2013EUR 12.00",
            "\u2014$12.00",
        ):
            with self.subTest(title=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    _money_figures_in_text(title)
                _assert_claim_or_binder_refuse(self, ctx.exception, "signed")

        with self.assertRaises(OnlyWhenFindingError) as find_ctx:
            self._amountless_note(
                finding_id="finding-sign-before-eur",
                title="Total -€12.00",
            )
        _assert_claim_or_binder_refuse(self, find_ctx.exception, "signed")

    def test_p3_1_letter_glued_dollar_is_currency_marker(self) -> None:
        """P3-1: US$/CA$/A$ count as currency markers (not bare 12.00)."""
        self.assertEqual(
            _money_figures_in_text("US$12.00"),
            [(Decimal("12.00"), "USD")],
        )
        self.assertEqual(
            _money_figures_in_text("CA$12.00"),
            [(Decimal("12.00"), "CAD")],
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._amountless_note(
                finding_id="finding-us-dollar-on-eur",
                title="Paid US$12.00",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "currency", "USD")

    def test_p3_residual_iso_code_adjacent_must_match_currency(self) -> None:
        """P3-residual: JPY/CHF/GBP adjacent to amounts must match finding.currency."""
        for title, code in (
            ("Paid JPY 12.00", "JPY"),
            ("Paid CHF 12.00", "CHF"),
            ("Paid 12.00 GBP", "GBP"),
        ):
            with self.subTest(title=title):
                hits = _money_figures_in_text(title)
                self.assertEqual(hits, [(Decimal("12.00"), code)])
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._amountless_note(
                        finding_id=f"finding-iso-{code.lower()}",
                        title=title,
                    )
                _assert_claim_or_binder_refuse(
                    self, ctx.exception, "currency", code
                )

    def test_p3_3_money_patterns_ascii_digits_only_direct(self) -> None:
        """P3-3 direct: `_money_figures_in_text` / `_PROSE_*` ignore Unicode digits."""
        arabic_digits = "\u0661\u0662.\u0660\u0660"
        arabic = f"Total EUR {arabic_digits}"
        # No allowlist involved — parser must not extract Arabic-Indic digits.
        self.assertEqual(_money_figures_in_text(arabic), [])
        # Every `_PROSE_*` regex must use `[0-9]` (not `\d`) for digit classes.
        prose_res = [
            (name, getattr(_onlywhen_findings, name))
            for name in dir(_onlywhen_findings)
            if name.startswith("_PROSE_") and name.endswith("_RE")
        ]
        self.assertTrue(prose_res)
        for name, cre in prose_res:
            self.assertNotIn(r"\d", cre.pattern, msg=name)
        # Number-candidate pattern must not match Arabic-Indic digit runs.
        cand = getattr(_onlywhen_findings, "_PROSE_NUM_CANDIDATE_RE", None)
        self.assertIsNotNone(cand)
        self.assertIsNone(cand.search(arabic_digits))
        self.assertIsNone(cand.search(arabic))
        # Control: ASCII digits still extract with currency bound.
        self.assertEqual(
            _money_figures_in_text("Total EUR 12.00"),
            [(Decimal("12.00"), "EUR")],
        )


class OnlyWhenProseMoneyTokenMatrixTests(unittest.TestCase):
    """Table-driven structural money-token matrix (parser-level)."""

    SIGN_CHARS = ("-", "\u2212", "\u2013", "\u2014")  # ASCII, minus, en, em

    def _expect_signed(self, text: str) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            _money_figures_in_text(text)
        self.assertIn("signed", str(ctx.exception).lower(), msg=text)

    def _expect_currency(
        self, text: str, amount: str, currency: Optional[str]
    ) -> None:
        hits = _money_figures_in_text(text)
        self.assertEqual(hits, [(Decimal(amount), currency)], msg=text)

    def test_matrix_sign_positions_and_markers(self) -> None:
        """Any sign refuses; mismatched currency extracts with code; unsigned match OK."""
        # (label, unsigned_text, expected_currency)
        markers: list[tuple[str, str, Optional[str]]] = [
            ("none", "12.00", None),
            ("euro_sym_prefix", "€12.00", "EUR"),
            ("euro_sym_prefix_space", "€ 12.00", "EUR"),
            ("eur_prefix", "EUR12.00", "EUR"),
            ("eur_prefix_space", "EUR 12.00", "EUR"),
            ("eur_suffix", "12.00EUR", "EUR"),
            ("eur_suffix_space", "12.00 EUR", "EUR"),
            ("dollar_prefix", "$12.00", "USD"),
            ("us_dollar", "US$12.00", "USD"),
            ("pound_prefix", "£12.00", "GBP"),
            ("jpy_prefix_space", "JPY 12.00", "JPY"),
            ("jpy_suffix_space", "12.00 JPY", "JPY"),
        ]

        for marker_label, unsigned, currency in markers:
            with self.subTest(marker=marker_label, sign="none"):
                self._expect_currency(unsigned, "12.00", currency)

            for sign in self.SIGN_CHARS:
                # Leading sign before whole token.
                with self.subTest(marker=marker_label, sign=sign, pos="leading"):
                    self._expect_signed(f"{sign}{unsigned}")
                # Trailing sign after whole token.
                with self.subTest(marker=marker_label, sign=sign, pos="trailing"):
                    self._expect_signed(f"{unsigned}{sign}")

            # Sign after a prefix marker (EUR -12.00 / €-12.00) when marker is prefix.
            if marker_label in {
                "euro_sym_prefix",
                "eur_prefix",
                "eur_prefix_space",
                "dollar_prefix",
                "us_dollar",
                "pound_prefix",
                "jpy_prefix_space",
            }:
                for sign in self.SIGN_CHARS:
                    if marker_label == "euro_sym_prefix":
                        body = f"€{sign}12.00"
                    elif marker_label == "eur_prefix":
                        body = f"EUR{sign}12.00"
                    elif marker_label == "eur_prefix_space":
                        body = f"EUR {sign}12.00"
                    elif marker_label == "dollar_prefix":
                        body = f"${sign}12.00"
                    elif marker_label == "us_dollar":
                        body = f"US${sign}12.00"
                    elif marker_label == "pound_prefix":
                        body = f"£{sign}12.00"
                    else:
                        body = f"JPY {sign}12.00"
                    with self.subTest(
                        marker=marker_label, sign=sign, pos="after_marker"
                    ):
                        self._expect_signed(body)

            # Parentheses wrap.
            with self.subTest(marker=marker_label, sign="parens"):
                self._expect_signed(f"({unsigned})")

        # Id-like exclusion preserved.
        self.assertEqual(_money_figures_in_text("charge-99.00"), [])

    def test_matrix_finding_currency_mismatch_refuses(self) -> None:
        """Mismatched extracted currency refuses at finding construction."""
        cite = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="X",
            date="2026-11-01",
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        mismatches = (
            "Paid USD 12.00",
            "Paid $12.00",
            "Paid US$12.00",
            "Paid JPY 12.00",
            "Paid 12.00 GBP",
            "Paid CHF 12.00",
            "Paid £12.00",
        )
        for title in mismatches:
            with self.subTest(title=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    make_finding(
                        finding_id="finding-matrix-fx",
                        kind=FINDING_KIND_MONTHLY_TOTAL,
                        certainty=CERTAINTY_OBSERVED,
                        title=title,
                        summary=render_finding_summary(SUMMARY_TEMPLATE_CITED_ROWS_NOTE, (cite,)),
                        currency="EUR",
                        amount=None,
                        evidence=(cite,),
                        calculation=CalculationTrace(
                            expression="observation note",
                            result_amount=None,
                            result_currency="EUR",
                            steps=(
                                CalculationStep(
                                    op="note",
                                    label="Row 1",
                                    amount=None,
                                    currency=None,
                                    row_ids=(cite.row_id,),
                                ),
                            ),
                        ),
                        labels=("observation",),
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, "currency")

        ok = make_finding(
            finding_id="finding-matrix-eur-ok",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, (cite,)),
            summary=render_finding_summary(SUMMARY_TEMPLATE_CITED_ROWS_NOTE, (cite,)),
            currency="EUR",
            amount=None,
            evidence=(cite,),
            calculation=CalculationTrace(
                expression=render_finding_expression((cite,), amount=None),
                result_amount=None,
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="note",
                        label=render_note_step_label(1),
                        amount=None,
                        currency=None,
                        row_ids=(cite.row_id,),
                    ),
                ),
            ),
            labels=("observation",),
        )
        self.assertIsNone(ok.amount)

    def test_matrix_raises_only_onlywhen_finding_error(self) -> None:
        """Matrix inputs must raise OnlyWhenFindingError — never NameError/etc."""
        samples = [
            "-€12.00",
            "EUR-12.00",
            "12.00-",
            "(12.00)",
            "€12.00$",
            "EUR12.00USD",
            "US$12.00",
            "JPY 12.00",
            "XYZ 12.00",
            "BTC12.00",
            "¥12.00",
            "Paid －€12.00",
            "Paid ﹣€12.00",
            "Paid US$－12.00",
            "charge-99.00",
            "EUR 12.00",
            "(€12.00 + €18.00 + €9.00)",
        ]
        for text in samples:
            with self.subTest(text=text):
                try:
                    _money_figures_in_text(text)
                except OnlyWhenFindingError:
                    pass
                except Exception as exc:  # noqa: BLE001 — assert type
                    self.fail(
                        f"{text!r} raised {type(exc).__name__}: {exc}"
                    )

    def test_p2a_nfkc_and_derived_sign_codepoints_refuse(self) -> None:
        """P2-A: every Pd / NFKC→-/+ sign refuses at marker positions."""
        # Explicit compatibility hyphens that NFKC-fold to ASCII '-'.
        for text in (
            "Paid －€12.00",
            "Paid ﹣€12.00",
            "Paid US$－12.00",
            "Paid JPY－12.00",
            "Paid USD－12.00",
        ):
            with self.subTest(text=text):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    _money_figures_in_text(text)
                _assert_claim_or_binder_refuse(self, ctx.exception, "signed")

        marker_styles = (
            ("euro", "€", "12.00", None),  # prefix symbol
            ("dollar", "$", "12.00", None),
            ("us_dollar", "US$", "12.00", None),
            ("eur_prefix", "EUR", "12.00", " "),  # optional space insert
            ("jpy_prefix", "JPY", "12.00", " "),
            ("eur_suffix", None, "12.00", "EUR"),  # suffix marker
        )
        # Property: every derived sign codepoint at each position refuses.
        self.assertGreater(len(_PROSE_SIGN_CHARS), 10)
        for sign in sorted(_PROSE_SIGN_CHARS, key=ord):
            for style, pre, num, mid_or_suf in marker_styles:
                if style == "eur_suffix":
                    unsigned = f"{num} {mid_or_suf}"
                    before = f"{sign}{unsigned}"
                    between = f"{num}{sign}{mid_or_suf}"
                    after = f"{unsigned}{sign}"
                elif mid_or_suf == " ":
                    unsigned = f"{pre} {num}"
                    before = f"{sign}{unsigned}"
                    between = f"{pre}{sign}{num}"
                    after = f"{unsigned}{sign}"
                else:
                    unsigned = f"{pre}{num}"
                    before = f"{sign}{unsigned}"
                    between = f"{pre}{sign}{num}"
                    after = f"{unsigned}{sign}"
                for pos, body in (
                    ("before", before),
                    ("between", between),
                    ("after", after),
                ):
                    with self.subTest(
                        sign=f"U+{ord(sign):04X}", style=style, pos=pos
                    ):
                        with self.assertRaises(OnlyWhenFindingError) as ctx:
                            _money_figures_in_text(body)
                        _assert_claim_or_binder_refuse(self, ctx.exception, 'signed', 'currency')

    def test_p2b_mixed_currency_markers_raise_onlywhen_error(self) -> None:
        """P2-B: mixed markers must OnlyWhenFindingError (not NameError)."""
        for text in ("€12.00$", "EUR12.00USD", "US$12.00€"):
            with self.subTest(text=text):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    _money_figures_in_text(text)
                self.assertNotIsInstance(ctx.exception, NameError)
                _assert_claim_or_binder_refuse(self, ctx.exception, "currency")

    def test_p3_residual_unknown_codes_and_yen_symbols(self) -> None:
        """P3-residual: unknown UPPER is not a marker; ¥/₹/₩ bind (not bare)."""
        # Only real ISO codes are markers; XYZ/BTC/AAA extract as bare money.
        self.assertEqual(
            _money_figures_in_text("XYZ 12.00"),
            [(Decimal("12.00"), None)],
        )
        self.assertEqual(
            _money_figures_in_text("BTC12.00"),
            [(Decimal("12.00"), None)],
        )
        self.assertEqual(
            _money_figures_in_text("AAA 12.00"),
            [(Decimal("12.00"), None)],
        )

        self.assertEqual(
            _money_figures_in_text("¥12.00"),
            [(Decimal("12.00"), "JPY")],
        )
        self.assertEqual(
            _money_figures_in_text("₹12.00"),
            [(Decimal("12.00"), "INR")],
        )
        self.assertEqual(
            _money_figures_in_text("₩12.00"),
            [(Decimal("12.00"), "KRW")],
        )

    def _amountless_eur_title(self, finding_id: str, title: str) -> Finding:
        cite = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="X",
            date="2026-11-01",
            source_relpath=(
                "docs/onlywhen/fixtures/statements/november-charges.csv"
            ),
        )
        return make_finding(
            finding_id=finding_id,
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=title,
            summary=render_finding_summary(SUMMARY_TEMPLATE_CITED_ROWS_NOTE, (cite,)),
            currency="EUR",
            amount=None,
            evidence=(cite,),
            calculation=CalculationTrace(
                expression="observation note",
                result_amount=None,
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="note",
                        label="Row 1",
                        amount=None,
                        currency=None,
                        row_ids=(cite.row_id,),
                    ),
                ),
            ),
            labels=("observation",),
        )

    def test_p2_separator_signed_money_make_finding_refuses(self) -> None:
        """Separators between sign and marker cannot smuggle positive money."""
        titles = (
            "Paid -:€12.00",
            "Paid -_€12.00",
            "Paid -/€12.00",
            "Paid －:€12.00",
            "Paid -.€12.00",
            "Paid -*$12.00",
            "Total €12.00:-",
            "Total (:€12.00:)",
            "pre-€12.00",
        )
        for title in titles:
            with self.subTest(title=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._amountless_eur_title(
                        finding_id="finding-sep-signed",
                        title=title,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, "signed")

        # Bare word-glued id is not extracted as money; digit allowlist refuses.
        self.assertEqual(_money_figures_in_text("charge-99.00"), [])
        with self.assertRaises(OnlyWhenFindingError) as id_ctx:
            self._amountless_eur_title(
                finding_id="finding-charge-id-ok",
                title="charge-99.00",
            )
        _assert_claim_or_binder_refuse(self, id_ctx.exception, "residual digit")

    def test_p2_separator_sign_punctuation_property(self) -> None:
        """Every ASCII punct p × sign s: s+p+marker and marker+p+s refuse."""
        ascii_punct = [
            chr(c)
            for c in range(0x21, 0x7F)
            if not chr(c).isalnum() and chr(c) not in {'"', "'", "`", "\\"}
        ]
        signs = sorted(_PROSE_SIGN_CHARS, key=ord)
        for sign in signs:
            for p in ascii_punct:
                cases = (
                    f"{sign}{p}€12.00",
                    f"{sign}{p}{p}EUR 12.00",
                    f"€12.00{p}{sign}",
                )
                for body in cases:
                    with self.subTest(body=body):
                        with self.assertRaises(OnlyWhenFindingError):
                            _money_figures_in_text(body)


class OnlyWhenM105Findings4920RegressionTests(unittest.TestCase):
    """P2/P3 closures for OW-M1-05 findings on PR #130 (m1-05-findings-4920)."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.charges = _november_charges()
        self.row = self.charges.rows[0]
        self.cite = EvidenceCitation(
            row_id=self.row.row_id,
            amount=self.row.amount,
            currency=self.row.currency,
            merchant_alias=self.row.merchant_alias,
            date=self.row.date,
            source_relpath=self.source,
        )

    def _solo(
        self,
        *,
        finding_id: str,
        title: Optional[str] = None,
        summary: Optional[str] = None,
        amount: Optional[Decimal] = Decimal("12.00"),
        evidence: Optional[tuple[EvidenceCitation, ...]] = None,
        steps: Optional[tuple[CalculationStep, ...]] = None,
        expression: Optional[str] = None,
        labels: tuple[str, ...] = (LABEL_OBSERVATION,),
        kind: str = FINDING_KIND_MONTHLY_TOTAL,
        certainty: str = CERTAINTY_OBSERVED,
        currency: str = "EUR",
        result_amount: Optional[Decimal] = Decimal("12.00"),
    ) -> Finding:
        cites = evidence if evidence is not None else (self.cite,)
        rid = cites[0].row_id
        calc_steps = steps if steps is not None else (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=amount,
                currency=currency,
                row_ids=(rid,),
            ),
        )
        expr = (
            expression
            if expression is not None
            else render_finding_expression(cites, amount=amount)
        )
        summary_v = (
            summary
            if summary is not None
            else (
                render_finding_summary(SUMMARY_TEMPLATE_CITED_ROWS_NOTE, cites)
                if amount is None
                else render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, cites)
            )
        )
        if title is not None:
            title_v = title
        elif kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
            title_v = render_finding_title(TITLE_TEMPLATE_UNCERTAIN_MATCH, cites)
        elif kind == FINDING_KIND_MERCHANT_OBSERVATION:
            title_v = render_finding_title(
                TITLE_TEMPLATE_MERCHANT_OBSERVATION, cites
            )
        elif amount is None:
            title_v = render_finding_title(TITLE_TEMPLATE_CITED_ROWS, cites)
        else:
            try:
                title_v = render_finding_title(
                    TITLE_TEMPLATE_MONTHLY_OBSERVED, cites
                )
            except OnlyWhenFindingError:
                title_v = render_finding_title(
                    TITLE_TEMPLATE_OBSERVED_TOTAL, cites
                )
        return make_finding(
            finding_id=finding_id,
            kind=kind,
            certainty=certainty,
            title=title_v,
            summary=summary_v,
            currency=currency,
            amount=amount,
            evidence=cites,
            calculation=CalculationTrace(
                expression=expr,
                result_amount=result_amount,
                result_currency=currency,
                steps=calc_steps,
            ),
            labels=labels,
        )

    def test_p2_1_second_currency_figure_must_be_validated(self) -> None:
        """P2-1: ``Charges €12.00 €999.00`` must see 999.00 and refuse vs 12 cite."""
        figs = _money_figures_in_text("Charges €12.00 €999.00")
        self.assertEqual(
            figs,
            [(Decimal("12.00"), "EUR"), (Decimal("999.00"), "EUR")],
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p21-dual-euro",
                title="Charges €12.00 €999.00",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "money figure")
        _assert_exc_amount_free(self, ctx.exception, "999.00", "12.00")

    def test_p2_2_letter_hyphen_amount_with_following_currency(self) -> None:
        """P2-2: ``Refund-999.00 USD`` is money; ``charge-99.00`` still is not."""
        figs = _money_figures_in_text("Refund-999.00 USD")
        self.assertEqual(figs, [(Decimal("999.00"), "USD")])
        self.assertEqual(_money_figures_in_text("charge-99.00"), [])
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p22-refund-hyphen",
                title="Refund-999.00 EUR",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "money figure")
        _assert_exc_amount_free(self, ctx.exception, "999.00")
        # Spaced signed form remains refused as signed money.
        with self.assertRaises(OnlyWhenFindingError) as signed_ctx:
            _money_figures_in_text("Credit -12.00 EUR")
        _assert_claim_or_binder_refuse(self, signed_ctx.exception, "signed")
        _assert_exc_amount_free(self, signed_ctx.exception, "12.00")
        # Digit allowlist still refuses uncited ``charge-99.00`` residual digits.
        with self.assertRaises(OnlyWhenFindingError) as dig_ctx:
            self._solo(
                finding_id="finding-p22-charge-digits",
                title="charge-99.00",
            )
        _assert_claim_or_binder_refuse(self, dig_ctx.exception, "residual digit")

    def test_p2_3_sentence_terminator_after_money_shaped_number(self) -> None:
        """P2-3: trailing ``.`` after ``999.00`` is a sentence end, not an id tail."""
        figs = _money_figures_in_text("The total was 999.00.")
        self.assertEqual(figs, [(Decimal("999.00"), None)])
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p23-sentence-dot",
                title="The total was 999.00.",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "money figure")
        _assert_exc_amount_free(self, ctx.exception, "999.00")

    def test_p2_4_single_decimal_never_truncated(self) -> None:
        """P2-4: ``Paid €12.5`` is 12.50 (or refuse), never silently 12.00."""
        figs = _money_figures_in_text("Paid €12.5")
        self.assertEqual(figs, [(Decimal("12.50"), "EUR")])
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p24-single-decimal",
                title="Paid €12.5",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "money figure")
        _assert_exc_amount_free(self, ctx.exception, "12.50", "12.5")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p24-ok",
                title="Paid €12.5",
                amount=Decimal("12.50"),
                evidence=(
                    EvidenceCitation(
                        row_id="charge-125",
                        amount=Decimal("12.50"),
                        currency="EUR",
                        merchant_alias="M",
                        date="2026-11-01",
                        source_relpath=self.source,
                    ),
                ),
                result_amount=Decimal("12.50"),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated

    def test_p2_5_whitespace_grouping_must_not_cross_date(self) -> None:
        """P2-5: date boundary must not hide glued money (space / . / - / digit)."""
        figs = _money_figures_in_text("2026-11-12 999.00 USD")
        self.assertEqual(figs, [(Decimal("999.00"), "USD")])
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p25-date-amount",
                title="2026-11-12 999.00 EUR",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "money figure")
        _assert_exc_amount_free(self, ctx.exception, "999.00")

        # Residual glued / adjacent forms that previously ACCEPTED empty.
        for finding_id, title, expected in (
            ("finding-p25-dot", "2026-11-12.999.00", [(Decimal("999.00"), None)]),
            ("finding-p25-hyphen", "2026-11-01-999.00", [(Decimal("999.00"), None)]),
            ("finding-p25-glued-day", "2026-11-12999.00", [(Decimal("999.00"), None)]),
            ("finding-p25-slash", "2026-11-12/999.00", [(Decimal("999.00"), None)]),
            ("finding-p25-comma", "2026-11-12,999.00", [(Decimal("999.00"), None)]),
            ("finding-p25-euro", "2026-11-12€999", [(Decimal("999.00"), "EUR")]),
            ("finding-p25-dmy-glued", "12.11.2026999.00", [(Decimal("999.00"), None)]),
            ("finding-p25-dmy-yy", "12.11.26999.00", [(Decimal("999.00"), None)]),
        ):
            with self.subTest(title=title):
                self.assertEqual(_money_figures_in_text(title), expected)
                with self.assertRaises(OnlyWhenFindingError) as glue_ctx:
                    self._solo(finding_id=finding_id, title=title)
                _assert_claim_or_binder_refuse(self, glue_ctx.exception, "money figure")
                _assert_exc_amount_free(self, glue_ctx.exception, "999.00")

        # Sentence-final / matching-cite dates: free-text titles now refuse.
        with self.assertRaises(OnlyWhenFindingError) as eos_ctx:
            self._solo(finding_id="finding-p25-date-eos", title="on 2026-11-12.")
        _assert_claim_or_binder_refuse(self, eos_ctx.exception)
        with self.assertRaises(OnlyWhenFindingError) as paid_ctx:
            self._solo(
                finding_id="finding-p25-paid-on-date",
                title="Paid EUR 12.00 on 2026-11-12.",
            )
        _assert_claim_or_binder_refuse(self, paid_ctx.exception)
        self._solo(finding_id="finding-p25-date-template-ok")

    def test_p2_5_date_separator_amount_property(self) -> None:
        """P2-5: every date × separator × amount either surfaces 999.00 or refuses."""
        dates = (
            "2026-11-12",  # ISO
            "12.11.2026",  # D.M.Y 4-digit year
            "12.11.26",  # D.M.Y 2-digit year
            "12/11/2026",  # D/M/Y
            "12/11/26",
            "12-11-2026",  # D-M-Y
            "11/12/2026",  # M/D/Y
        )
        separators = ("", ".", "-", "/", ",", "€", " ")
        amount_tails = ("999.00", "999,00")
        for date in dates:
            for sep in separators:
                for amount in amount_tails:
                    text = f"{date}{sep}{amount}"
                    with self.subTest(text=text):
                        try:
                            figs = _money_figures_in_text(text)
                        except OnlyWhenFindingError as exc:
                            # Fail-closed refuse is fine; must stay amount-free.
                            _assert_exc_amount_free(
                                self, exc, "999.00", "999,00", "12.00"
                            )
                            continue
                        amounts = {fig for fig, _ccy in figs}
                        self.assertIn(
                            Decimal("999.00"),
                            amounts,
                            msg=f"{text!r} figs={figs!r}",
                        )
                        with self.assertRaises(OnlyWhenFindingError) as ctx:
                            self._solo(
                                finding_id="finding-p25-prop",
                                title=text,
                            )
                        # Never ACCEPT with empty figures against a 12.00 finding.
                        _assert_claim_or_binder_refuse(self, ctx.exception, "money figure")
                        _assert_exc_amount_free(
                            self, ctx.exception, "999.00", "999,00"
                        )

    def test_p2a_residual_backstop_and_letter_prefix_dates(self) -> None:
        """P2-a: date boundary + residual backstop refuse hidden 999.00."""
        for title in (
            "ref23.10.25.999.00",
            "id20.4.21.999.00",
            "ref15/5/25/999.00",
        ):
            with self.subTest(title=title):
                figs = _money_figures_in_text(title)
                self.assertIn(Decimal("999.00"), {fig for fig, _ in figs})
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(finding_id="finding-p2a-prefix", title=title)
                _assert_claim_or_binder_refuse(self, ctx.exception, "money figure")
                _assert_exc_amount_free(self, ctx.exception, "999.00")

    def test_p2a_seeded_fuzz_no_accept_empty_when_999_present(self) -> None:
        """P2-a: seeded fuzz (≥3000) never ACCEPTS empty against 12.00 with 999."""
        import random

        rng = random.Random(20261215)
        dates = (
            "23.10.25",
            "23.10.2025",
            "20.4.21",
            "20.04.2021",
            "15/5/25",
            "15/05/2025",
            "12.11.26",
            "12.11.2026",
            "12/11/26",
            "12/11/2026",
            "11/12/2026",
            "2026-11-12",
            "01.02.26",
            "01.02.2026",
            "5.6.25",
            "5.6.2025",
            "5/6/25",
            "05-06-2025",
            "2025-04-20",
            "10.25.2024",
        )
        separators = ("", "\u00a0", "\u2009", ".", "-", "/", ",", ":", " ")
        prefixes = ("ref", "id", "x", "ord", "inv", "n", "a", "z")
        amounts = ("999.00", "999.0", "999,00", "999,0")
        currency_affixes = (
            ("", ""),
            ("€", ""),
            ("$", ""),
            ("EUR ", ""),
            ("", " EUR"),
            ("", " USD"),
            ("USD ", ""),
            ("£", ""),
        )
        cases: list[str] = []
        # Deterministic cartesian sample until well past 3000 unique strings.
        seen: set[str] = set()
        while len(seen) < 3200:
            prefix = rng.choice(prefixes)
            date = rng.choice(dates)
            sep = rng.choice(separators)
            amount = rng.choice(amounts)
            cur_pre, cur_suf = rng.choice(currency_affixes)
            # Letter prefix glued or spaced before the date.
            glue = rng.choice(("", " ", "-", "_"))
            text = f"{prefix}{glue}{date}{sep}{cur_pre}{amount}{cur_suf}"
            if text not in seen:
                seen.add(text)
                cases.append(text)
        self.assertGreaterEqual(len(cases), 3000)

        accept_empty = 0
        for text in cases:
            try:
                self._solo(finding_id="finding-p2a-fuzz", title=text)
            except OnlyWhenFindingError:
                continue
            accept_empty += 1
        self.assertEqual(
            accept_empty,
            0,
            msg=f"ACCEPT_EMPTY count={accept_empty} of {len(cases)}",
        )

    def test_p2b_iso_only_markers_and_identifier_hyphens(self) -> None:
        """P2-b: dates/counts accept; uncited invoice ids refuse; Refund still refused."""
        for title in (
            "Paid EUR 12.00 on 2026-11-12.",
            "on 12.11.2026, €12.00 was charged",
            "1 charge totalling €12.00",
            "Paid €12.00 ref23.10.25",
            "ref23.10.25.€12.00",
            "Summary: 1 merchant, €12.00",
        ):
            with self.subTest(title=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(finding_id="finding-p2b-ok", title=title)
                _assert_claim_or_binder_refuse(self, ctx.exception)
                figs = _money_figures_in_text(title)
                self.assertEqual(figs, [(Decimal("12.00"), "EUR")])
        # E4 report: ``Counts: 2 services, amount €12.00`` REFUSEs on the
        # default solo fixture (1 cite) and on november (3 cites) — N=2
        # matches neither. Do not loosen the count bind.
        with self.assertRaises(OnlyWhenFindingError) as counts_ctx:
            self._solo(
                finding_id="finding-p2b-counts-mismatch",
                title="Counts: 2 services, amount €12.00",
            )
        _assert_claim_or_binder_refuse(self, counts_ctx.exception, "count")

        # Spec change: uncited invoice/order numbers refuse (cite the row id).
        for title in (
            "ref INV-2026-0042: €12.00",
            "order #A-12345 €12.00",
            "Invoice 2026/11/0042 total €12.00",
        ):
            with self.subTest(uncited=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(finding_id="finding-p2b-uncited-id", title=title)
                msg = str(ctx.exception).lower()
                # Residual digits, or soft-eq / lexicon ``total`` between
                # id fragments and money (A2/A3) — both fail closed.
                self.assertTrue(
                    "template" in msg
                    or "label" in msg
                    or "merchant alias" in msg
                    or "residual digit" in msg
                    or "equation" in msg
                    or "agree" in msg,
                    msg=str(ctx.exception),
                )

        # Exact cited row ids blank under the digit allowlist → ACCEPT.
        for title, row_id in (
            ("ref INV-2026-0042: €12.00", "INV-2026-0042"),
            ("order #A-12345 €12.00", "#A-12345"),
            ("Invoice 2026/11/0042 total €12.00", "2026/11/0042"),
        ):
            with self.subTest(cited=title, row_id=row_id):
                cited = EvidenceCitation(
                    row_id=row_id,
                    amount=Decimal("12.00"),
                    currency="EUR",
                    merchant_alias="X",
                    date="2026-11-01",
                    source_relpath=self.source,
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-p2b-cited-id",
                        title=title,
                        evidence=(cited,),
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
                # former ACCEPT: free-text claim fields now template-gated

        # Identifier-hyphen money with following currency remains money.
        figs = _money_figures_in_text("Refund-999.00 USD")
        self.assertEqual(figs, [(Decimal("999.00"), "USD")])
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p2b-refund",
                title="Refund-999.00 USD",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, 'money figure', 'currency')
        _assert_exc_amount_free(self, ctx.exception, "999.00")

    def test_p2_digit_allowlist_spaced_and_split_999_shapes(self) -> None:
        """P2: spaced / split / NBSP 999 forms refuse via digit allowlist."""
        for title in (
            "Paid €12.00 also 999 . 00",
            "999. 00",
            "9 9 9 . 0 0",
            "total 999,- EUR",
            "999.-",
            "999\u00a000",
            "999\u200900",
            "total 999. 0",
        ):
            with self.subTest(title=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(finding_id="finding-p2-digit-shape", title=title)
                _assert_claim_or_binder_refuse(self, ctx.exception, 'residual digit', 'money figure', 'equation', 'gap')

    def test_p2_digit_allowlist_exemption_holes_refuse(self) -> None:
        """P2: former id/date/currency-left blanking holes refuse."""
        for title in (
            "INV-999 00",
            "A-999 00",
            "Invoice 2026/11/999 00",
            "row-999\u00a000",
            "#A/999\u200900",
            "US$INV-999",
            "$A-999",
            "EUR INV-999",
            "2026-11-12999",
            "01/02/2026999",
            "2026-11-12/999",
            "id 999",
            "999 charges",
            "12 + 987",
        ):
            with self.subTest(title=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(finding_id="finding-p2-hole", title=title)
                _assert_claim_or_binder_refuse(self, ctx.exception, 'residual digit', 'money figure', 'equation', 'operator')

    def test_p2_digit_allowlist_seeded_fuzz_independent_generator(self) -> None:
        """P2: independent fuzz (≥5000, seed 0x52E42026) never ACCEPTS with 999."""
        import random

        rng = random.Random(0x52E42026)
        dates = (
            "23.10.25",
            "23.10.2025",
            "20.4.21",
            "20.04.2021",
            "15/5/25",
            "15/05/2025",
            "12.11.26",
            "12.11.2026",
            "12/11/26",
            "12/11/2026",
            "11/12/2026",
            "2026-11-12",
            "05-06-2025",
            "10.25.2024",
            "01.02.26",
            "5.6.25",
        )
        prefixes = (
            "ref",
            "id",
            "x",
            "inv",
            "n",
            "ord",
            "a",
            "z",
            "doc",
            "row",
        )
        seps = ("", ".", "/", "-", " ", ",", ":", "\u00a0", "\u2009")
        # Independent obfuscations of 999 that previously slipped shape matching.
        nine_forms = (
            "999.00",
            "999,00",
            "999. 00",
            "999 . 00",
            "9 9 9 . 0 0",
            "999\u00a000",
            "999\u200900",
            "999,-",
            "999.-",
            "999. 0",
            "999 , 00",
            "9\u00a09\u00a09.00",
            "999\u00a0.00",
            "999:\u00a000",
            "9 99.00",
            "99 9.00",
            "999 .0",
            "999.0 0",
        )
        heads = (
            "",
            "Paid €12.00 also ",
            "total ",
            "note ",
            "also ",
            "sum ",
            "and ",
        )
        tails = ("", " EUR", " end", " ok", " x", " #")
        cases: list[str] = []
        seen: set[str] = set()
        # Deterministic unique corpus: cartesian sample with nonce salt.
        while len(seen) < 5200:
            nine = rng.choice(nine_forms)
            mode = rng.randint(0, 4)
            if mode == 0:
                text = f"{rng.choice(heads)}{nine}{rng.choice(tails)}"
            elif mode == 1:
                text = (
                    f"{rng.choice(prefixes)}{rng.choice(dates)}"
                    f"{rng.choice(seps)}{nine}"
                )
            elif mode == 2:
                text = (
                    f"{rng.choice(prefixes)} {rng.choice(dates)} "
                    f"{nine}{rng.choice(tails)}"
                )
            elif mode == 3:
                text = f"Paid €12.00 {rng.choice(prefixes)}{rng.choice(dates)}{rng.choice(seps)}{nine}"
            else:
                # Salt ensures we always reach ≥5000 unique strings.
                text = f"{rng.choice(heads)}{nine}{rng.choice(tails)} #{rng.randrange(10_000)}"
            if text not in seen:
                seen.add(text)
                cases.append(text)
        self.assertGreaterEqual(len(cases), 5000)

        accept_empty = 0
        escapes: list[str] = []
        for text in cases:
            try:
                self._solo(finding_id="finding-p2-digit-fuzz", title=text)
            except OnlyWhenFindingError:
                continue
            accept_empty += 1
            if len(escapes) < 8:
                escapes.append(text)
        self.assertEqual(
            accept_empty,
            0,
            msg=(
                f"ACCEPT_EMPTY count={accept_empty} of {len(cases)}; "
                f"examples={escapes!r}"
            ),
        )

    def test_p2_digit_allowlist_seeded_fuzz_exemption_smuggling(self) -> None:
        """P2: third fuzz (≥5000, seed 0xd9304e02) — id/date/currency smuggling."""
        import random

        rng = random.Random(0xD9304E02)
        dates = (
            "2026-11-12",
            "01/02/2026",
            "12.11.26",
            "23.10.2025",
            "15/5/25",
            "05-06-2025",
        )
        id_heads = (
            "INV-",
            "A-",
            "row-",
            "#A/",
            "#A-",
            "US$INV-",
            "$A-",
            "EUR INV-",
            "id ",
            "ref ",
            "Invoice ",
        )
        nine_forms = (
            "999",
            "999 00",
            "999\u00a000",
            "999\u200900",
            "999.00",
            "999 . 00",
            "9 9 9",
            "999,-",
            "999.-",
            "999. 0",
        )
        cases: list[str] = []
        seen: set[str] = set()
        while len(seen) < 5200:
            nine = rng.choice(nine_forms)
            mode = rng.randint(0, 5)
            if mode == 0:
                text = f"{rng.choice(id_heads)}{nine}"
            elif mode == 1:
                text = f"{rng.choice(dates)}{nine}"
            elif mode == 2:
                text = f"{rng.choice(dates)}/{nine}"
            elif mode == 3:
                text = f"Paid €12.00 {rng.choice(id_heads)}{nine}"
            elif mode == 4:
                text = f"{rng.choice(id_heads)}{nine} EUR"
            else:
                text = (
                    f"{rng.choice(id_heads)}{nine} "
                    f"{rng.choice(dates)} #{rng.randrange(20_000)}"
                )
            if text not in seen:
                seen.add(text)
                cases.append(text)
        self.assertGreaterEqual(len(cases), 5000)

        accept_empty = 0
        escapes: list[str] = []
        for text in cases:
            try:
                self._solo(finding_id="finding-p2-smuggle-fuzz", title=text)
            except OnlyWhenFindingError:
                continue
            accept_empty += 1
            if len(escapes) < 8:
                escapes.append(text)
        self.assertEqual(
            accept_empty,
            0,
            msg=(
                f"ACCEPT_EMPTY count={accept_empty} of {len(cases)}; "
                f"examples={escapes!r}"
            ),
        )

    def test_p3_unrecognized_marker_message_is_generic(self) -> None:
        """P3: unrecognized-marker refusals must not echo the token."""
        # Force the mapper path via a known symbol table miss that still
        # reaches ``_map_prose_currency_marker`` only for real markers; the
        # public message stays generic when raised.
        from runspecimen.onlywhen_findings import _map_prose_currency_marker

        with self.assertRaises(OnlyWhenFindingError) as ctx:
            _map_prose_currency_marker("XYZ")
        msg = str(ctx.exception)
        _assert_claim_or_binder_refuse(self, ctx.exception, "unrecognized prose currency marker")
        self.assertNotIn("XYZ", msg)

    def test_p3_parse_and_mixed_marker_messages_are_amount_free(self) -> None:
        """P3: ambiguous / invalid / mixed-marker refusals must not echo figures."""
        with self.assertRaises(OnlyWhenFindingError) as amb_ctx:
            self._solo(finding_id="finding-p3-amb", title="Total EUR 1,234")
        _assert_claim_or_binder_refuse(self, amb_ctx.exception, "ambiguous")
        _assert_exc_amount_free(self, amb_ctx.exception, "1,234", "1234", "1.234")

        with self.assertRaises(OnlyWhenFindingError) as mix_ctx:
            _money_figures_in_text("€12.00$")
        _assert_claim_or_binder_refuse(self, mix_ctx.exception, "mixes currency")
        _assert_exc_amount_free(self, mix_ctx.exception, "12.00", "€12.00$")

        with self.assertRaises(OnlyWhenFindingError) as mix2_ctx:
            _money_figures_in_text("EUR12.00USD")
        _assert_claim_or_binder_refuse(self, mix2_ctx.exception, "mixes currency")
        _assert_exc_amount_free(self, mix2_ctx.exception, "12.00", "EUR12.00USD")

    def test_p2_6_note_step_amount_must_be_allowed_or_none(self) -> None:
        """P2-6: note carrying 999.00 cannot bypass arithmetic binding."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p26-note-smuggle",
                steps=(
                    CalculationStep(
                        op="addend",
                        label="Cafe Alba on 2026-11-03",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        row_ids=(self.cite.row_id,),
                    ),
                    CalculationStep(
                        op="sum",
                        label="t",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        row_ids=(self.cite.row_id,),
                    ),
                    CalculationStep(
                        op="note",
                        label="Row 1",
                        amount=Decimal("999.00"),
                        currency="EUR",
                        row_ids=(self.cite.row_id,),
                    ),
                ),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "note amount")
        ok = self._solo(
            finding_id="finding-p26-note-ok",
            steps=(
                CalculationStep(
                    op="sum",
                    label="November observed total",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=(self.cite.row_id,),
                ),
                CalculationStep(
                    op="note",
                    label="Row 1",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=(self.cite.row_id,),
                ),
            ),
        )
        self.assertEqual(ok.amount, Decimal("12.00"))

    def test_p2_7_calendar_dates_and_consistent_year_month(self) -> None:
        """P2-7: refuse 2026-11-31 and mixed 2025/2026 November totals."""
        with self.assertRaises(OnlyWhenFindingError) as day_ctx:
            EvidenceCitation(
                row_id="bad-day",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="M",
                date="2026-11-31",
                source_relpath=self.source,
            )
        _assert_claim_or_binder_refuse(self, day_ctx.exception, "calendar")

        mixed = (
            ChargeRow(
                "c1", "2025-11-01", "A", "cat", Decimal("12.00"), "EUR", "syn", "12.00"
            ),
            ChargeRow(
                "c2", "2026-11-02", "B", "cat", Decimal("18.00"), "EUR", "syn", "18.00"
            ),
            ChargeRow(
                "c3", "2026-11-03", "C", "cat", Decimal("9.00"), "EUR", "syn", "9.00"
            ),
        )
        fake = ChargesAnalysis(
            schema_version=CURRENT_CSV_SCHEMA_VERSION,
            rows=mixed,
            total=CurrencyTotal(
                currency="EUR",
                amount=Decimal("39.00"),
                confident=True,
                warnings=(),
            ),
            warnings=(),
        )
        with self.assertRaises(OnlyWhenFindingError) as mix_ctx:
            build_november_total_finding(fake, source_relpath=self.source)
        self.assertIn("2026-11", str(mix_ctx.exception))

    def test_p2_8_joint_skeleton_excludes_row_ids_and_is_fast(self) -> None:
        """P2-8: joint skeleton stays fast at allowed bounds (near-linear)."""
        import time

        n = 32
        ids = tuple(f"r{i:03d}" for i in range(n))
        cites = tuple(
            EvidenceCitation(
                row_id=rid,
                amount=Decimal("1.00"),
                currency="EUR",
                merchant_alias="M",
                date="2026-11-01",
                source_relpath=self.source,
            )
            for rid in ids
        )
        # Template-only note labels: Row {n} for each cited evidence index.
        steps = tuple(
            CalculationStep(
                op="note",
                label=render_note_step_label(i + 1),
                amount=None,
                currency=None,
                row_ids=(ids[i],),
            )
            for i in range(n)
        )
        t0 = time.perf_counter()
        finding = make_finding(
            finding_id="finding-p28-skeleton-bound",
            kind=FINDING_KIND_MERCHANT_OBSERVATION,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, cites),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE, cites
            ),
            currency="EUR",
            amount=None,
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(cites, amount=None),
                result_amount=None,
                result_currency="EUR",
                steps=steps,
            ),
            labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
        )
        elapsed = time.perf_counter() - t0
        serialize_finding(finding)
        self.assertLess(elapsed, 2.0, f"32x32 construct took {elapsed:.3f}s")

        # Max label *count* at the allowed bound, with long label bodies that
        # still fit under the joint char budget after other payload strings.
        overhead = 512  # finding_id/title/summary/expression/op/currency/…
        label_budget = max(32, (_MAX_JOINT_SKELETON_CHARS - overhead) // _MAX_LABELS)
        # Digit-free labels (``l00…`` would refuse under the digit allowlist).
        labels = tuple(
            ("lab" + ("x" * (i + 1))).ljust(label_budget, "y")[:label_budget]
            for i in range(_MAX_LABELS)
        )
        t0 = time.perf_counter()
        with self.assertRaises(OnlyWhenFindingError) as max_lab_ctx:
            make_finding(
                finding_id="finding-p28-max-labels",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite,)),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(self.cite,),
                calculation=CalculationTrace(
                    expression="€12.00 = €12.00",
                    result_amount=Decimal("12.00"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="sum",
                            label="November observed total",
                            amount=Decimal("12.00"),
                            currency="EUR",
                            row_ids=(self.cite.row_id,),
                        ),
                    ),
                ),
                labels=labels,
            )
        _assert_claim_or_binder_refuse(self, max_lab_ctx.exception, "label")
        self.assertLess(
            time.perf_counter() - t0,
            2.0,
            "max-label joint skeleton exceeded 2s",
        )

        # Joint-only bound cases: many mid-size strings + many short strings.
        for label, n_str, length in (
            ("joint-200x200", 200, 200),
            ("joint-256-short", 256, 8),
            ("joint-max-count", _MAX_PAYLOAD_SKELETON_STRINGS, 10),
        ):
            strings = ["x" * length for _ in range(n_str)]
            self.assertLessEqual(n_str * length, _MAX_JOINT_SKELETON_CHARS)
            t0 = time.perf_counter()
            hit = _joint_forbidden_phrase_hit(strings, prose_strings=strings)
            elapsed = time.perf_counter() - t0
            self.assertIsNone(hit)
            self.assertLess(elapsed, 2.0, f"{label} took {elapsed:.3f}s")

        # Ordered-pair evasion still fail-closed after the near-linear rewrite.
        self.assertEqual(
            _ordered_pairs_forbidden_hit(["verified", "savings"]),
            "verified savings",
        )
        self.assertEqual(
            _ordered_pairs_forbidden_hit(["savings", "verified"]),
            "verified savings",
        )

    def test_p3_ghost_note_row_ids_refused_without_bind(self) -> None:
        """P3: note row_ids must be ⊆ evidence ids on construct and deserialize."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p3-ghost-note",
                steps=(
                    CalculationStep(
                        op="sum",
                        label="November observed total",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        row_ids=(self.cite.row_id,),
                    ),
                    CalculationStep(
                        op="note",
                        label="Cafe Alba on 2026-11-03",
                        amount=None,
                        currency=None,
                        row_ids=("ghost-row",),
                    ),
                ),
            )
        self.assertIn("ghost-row", str(ctx.exception))

        raw = serialize_finding(
            self._solo(finding_id="finding-p3-ghost-deser-base")
        )
        raw["calculation"]["steps"].append(
            {
                "op": "note",
                "label": "ghost",
                "amount": None,
                "currency": None,
                "row_ids": ["ghost-row"],
            }
        )
        with self.assertRaises(OnlyWhenFindingError) as deser_ctx:
            finding_from_dict(raw)
        self.assertIn("ghost-row", str(deser_ctx.exception))

    def test_p3_uncertain_label_requires_kind_and_certainty(self) -> None:
        """P3: uncertain_merchant_match label alone is refused."""
        with self.assertRaises(OnlyWhenFindingError):
            _assert_uncertain_kind_certainty_labels(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                labels=(LABEL_UNCERTAIN_MERCHANT_MATCH,),
            )
        with self.assertRaises(OnlyWhenFindingError):
            self._solo(
                finding_id="finding-p3-umm-label-only",
                labels=(LABEL_UNCERTAIN_MERCHANT_MATCH, "observation"),
            )

    def test_p3_zero_amount_always_quantized(self) -> None:
        """P3: Decimal('0') normalizes to Decimal('0.00') via __setattr__."""
        cite = EvidenceCitation(
            row_id="zero-row",
            amount=Decimal("0"),
            currency="EUR",
            merchant_alias="M",
            date="2026-11-01",
            source_relpath=self.source,
        )
        self.assertEqual(cite.amount, Decimal("0.00"))
        self.assertEqual(cite.amount.as_tuple().exponent, -2)

    def test_p3_non_str_labels_refused_before_str(self) -> None:
        """P3: labels [null] must refuse, not become ('None',)."""
        raw = serialize_finding(self._solo(finding_id="finding-p3-label-null"))
        raw["labels"] = [None]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(raw)
        _assert_claim_or_binder_refuse(self, ctx.exception, "label")
        with self.assertRaises(OnlyWhenFindingError):
            make_finding(
                finding_id="finding-p3-label-int",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cite,)),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(self.cite,),
                calculation=CalculationTrace(
                    expression="€12.00 = €12.00",
                    result_amount=Decimal("12.00"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="sum",
                            label="November observed total",
                            amount=Decimal("12.00"),
                            currency="EUR",
                            row_ids=(self.cite.row_id,),
                        ),
                    ),
                ),
                labels=(123,),  # type: ignore[arg-type]
            )

    def test_p2_neighbour_check_uses_pre_blank_text(self) -> None:
        """P2: ``Total 99 9.00 EUR`` with only charge-3 cited must refuse."""
        cite9 = EvidenceCitation(
            row_id="charge-3",
            amount=Decimal("9.00"),
            currency="EUR",
            merchant_alias="X",
            date="2026-11-03",
            source_relpath=self.source,
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p2-preblank-neighbour",
                title="Total 99 9.00 EUR",
                amount=Decimal("9.00"),
                evidence=(cite9,),
                result_amount=Decimal("9.00"),
            )
        msg = str(ctx.exception).lower()
        # Residual digit allowlist, or D1 adjacent-pair refuse (99 vs 9.00).
        self.assertTrue(
            "template" in msg
            or "label" in msg
            or "merchant alias" in msg
            or "residual digit" in msg
            or "adjacent" in msg
            or "connector" in msg,
            msg=str(ctx.exception),
        )

    def test_p2_leading_decimal_fraction_is_not_integer(self) -> None:
        """P2: ``Paid .12 EUR`` must not parse as 12 against EUR 12."""
        figs = _money_figures_in_text("Paid .12 EUR")
        self.assertEqual(figs, [(Decimal("0.12"), "EUR")])
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p2-leading-frac",
                title="Paid .12 EUR",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, 'money figure', 'residual digit')
        _assert_exc_amount_free(self, ctx.exception, "0.12", ".12")

    def test_p2_date_after_currency_keeps_marker(self) -> None:
        """P2: ``Paid 12.00 USD 2026-11-12`` keeps USD on 12.00."""
        figs = _money_figures_in_text("Paid 12.00 USD 2026-11-12")
        self.assertEqual(figs, [(Decimal("12.00"), "USD")])
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p2-date-keeps-usd",
                title="Paid 12.00 USD 2026-11-12",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "currency", "USD")

    def test_p2_id_hyphen_clears_prefix_only(self) -> None:
        """P2: ``Refund-12.00 EUR-`` stays signed (trailing hyphen)."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            _money_figures_in_text("Refund-12.00 EUR-")
        _assert_claim_or_binder_refuse(self, ctx.exception, "signed")
        # Prefix-only id hyphen still extracts unsigned money.
        self.assertEqual(
            _money_figures_in_text("Refund-12.00 EUR"),
            [(Decimal("12.00"), "EUR")],
        )

    def test_p2_short_uncited_identifiers_refuse(self) -> None:
        """P2: ``Order #42`` / ``Invoice INV_42`` refuse with only charge-1."""
        for title in ("Order #42", "Invoice INV_42"):
            with self.subTest(title=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-p2-short-id",
                        title=title,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, "residual digit")
        # Owner digit rule unchanged: small counts still accept.
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p2-short-id-ok",
                title="Summary: 1 merchant, €12.00",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated

    def test_p2_suffix_currency_infix_plus_is_arithmetic(self) -> None:
        """P2: ``12.00 EUR + 18.00 EUR`` must not refuse as mixed markers."""
        figs = _money_figures_in_text("12.00 EUR + 18.00 EUR")
        self.assertEqual(
            figs,
            [(Decimal("12.00"), "EUR"), (Decimal("18.00"), "EUR")],
        )
        cite18 = EvidenceCitation(
            row_id="charge-2",
            amount=Decimal("18.00"),
            currency="EUR",
            merchant_alias="Y",
            date="2026-11-02",
            source_relpath=self.source,
        )
        # Operator gaps require a completable equation on the token stream.
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p2-suffix-plus",
                title="12.00 EUR + 18.00 EUR = 30.00 EUR",
                amount=Decimal("30.00"),
                evidence=(self.cite, cite18),
                expression="12.00 + 18.00 = 30.00",
                result_amount=Decimal("30.00"),
                steps=(
                    CalculationStep(
                        op="addend",
                        label="Cafe Alba on 2026-11-03",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        row_ids=(self.cite.row_id,),
                    ),
                    CalculationStep(
                        op="addend",
                        label="Northline Transit on 2026-11-14",
                        amount=Decimal("18.00"),
                        currency="EUR",
                        row_ids=("charge-2",),
                    ),
                    CalculationStep(
                        op="sum",
                        label="t",
                        amount=Decimal("30.00"),
                        currency="EUR",
                        row_ids=(self.cite.row_id, "charge-2"),
                    ),
                ),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated

    def test_p2_displayed_equation_must_match_trace(self) -> None:
        """P2: ``12+12+12=39`` refuses when addends disagree with the trace."""
        cites = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="A",
                date="2026-11-01",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-2",
                amount=Decimal("18.00"),
                currency="EUR",
                merchant_alias="B",
                date="2026-11-02",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-3",
                amount=Decimal("9.00"),
                currency="EUR",
                merchant_alias="C",
                date="2026-11-03",
                source_relpath=self.source,
            ),
        )
        steps = (
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cites[0]),
                amount=Decimal("12.00"),
                currency="EUR",
                row_ids=("charge-1",),
            ),
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cites[1]),
                amount=Decimal("18.00"),
                currency="EUR",
                row_ids=("charge-2",),
            ),
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cites[2]),
                amount=Decimal("9.00"),
                currency="EUR",
                row_ids=("charge-3",),
            ),
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=Decimal("39.00"),
                currency="EUR",
                row_ids=("charge-1", "charge-2", "charge-3"),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as bad_sum:
            self._solo(
                finding_id="finding-p2-eq-bad-sum",
                title="Observed total",
                amount=Decimal("39.00"),
                evidence=cites,
                expression="12.00 + 18.00 = 39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )
        _assert_claim_or_binder_refuse(
            self, bad_sum.exception, "equation", "sum"
        )

        # Arithmetically true using a validated sub-sum token, but the left
        # multiset is not a sub-multiset of the addend amounts.
        with self.assertRaises(OnlyWhenFindingError) as bad_trace:
            self._solo(
                finding_id="finding-p2-eq-bad-trace",
                title="Observed total",
                amount=Decimal("39.00"),
                evidence=cites,
                expression="12.00 + 27.00 = 39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )
        _assert_claim_or_binder_refuse(self, bad_trace.exception, "trace")

        ok = self._solo(
            finding_id="finding-p2-eq-ok",
            title="Observed total",
            amount=Decimal("39.00"),
            evidence=cites,
            expression="€12.00 + €18.00 + €9.00 = €39.00",
            result_amount=Decimal("39.00"),
            steps=steps,
        )
        self.assertEqual(ok.amount, Decimal("39.00"))

    def _november_trace(self) -> tuple[
        tuple[EvidenceCitation, ...], tuple[CalculationStep, ...]
    ]:
        # Use the real November merchant aliases so attribution prose
        # (``Cafe Alba charged €12.00``) matches evidence rather than A/B/C.
        # Step labels must match citation dates / sum template so E4 tests
        # exercise count/money binders rather than template gates.
        cites = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-01",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-2",
                amount=Decimal("18.00"),
                currency="EUR",
                merchant_alias="Northline Transit",
                date="2026-11-02",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-3",
                amount=Decimal("9.00"),
                currency="EUR",
                merchant_alias="Streamlight Media",
                date="2026-11-03",
                source_relpath=self.source,
            ),
        )
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=Decimal("39.00"),
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        return cites, steps

    def test_p2_token_stream_wrapped_equations_refuse_false_totals(self) -> None:
        """P2-1: currency-wrapped / word equations use the money token stream."""
        cites, steps = self._november_trace()
        false_eqs = (
            "€12.00 + €12.00 + €12.00 = €39.00",
            "12.00 EUR + 12.00 EUR + 12.00 EUR = 39.00 EUR",
            "12.00 + 12.00 + 12.00 equals 39.00",
            "12.00 plus 12.00 plus 12.00 = 39.00",
        )
        for text in false_eqs:
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-p2-wrap-eq",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
                    _assert_claim_or_binder_refuse(self, ctx.exception, 'equation', 'trace', 'repeat', 'support')

        for title in (
            "€12.00 + €18.00 + €9.00 = €39.00",
            "12.00 EUR + 18.00 EUR = 30.00 EUR",
            "Total €39.00 across 3 charges",
            "Charges on 2026-11-12 of €12.00",
        ):
            with self.subTest(ok=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-p2-wrap-eq-ok",
                        title=title,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
                # former ACCEPT: free-text claim fields now template-gated

    def test_p2_id_keyword_colon_separator_refuses(self) -> None:
        """P2-2: ``Invoice: 42`` / ``Order: 42`` / ``Ref:42`` refuse."""
        for title in (
            "Invoice: 42",
            "Order: 42",
            "Ref:42",
            "Txn: 7",
            "Reference - 42",
            "№ 42",
            "Invoices: 42",
            "Orders: 42",
            "myinvoice: 42",
        ):
            with self.subTest(title=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-p2-id-colon",
                        title=title,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, "residual digit")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p2-id-colon-ok",
                title="Summary: 1 merchant, €12.00",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated

    def test_p2_chained_equality_must_agree(self) -> None:
        """P2-A: every ``=`` link in a chain must agree."""
        cites, steps = self._november_trace()
        for title in (
            "12.00 + 18.00 = 30.00 = 39.00",
            "12.00 + 18.00 + 9.00 = 39.00 = 30.00",
        ):
            with self.subTest(title=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-p2a-chain",
                        title=title,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, "equation")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p2a-chain-ok",
                title="12.00 + 18.00 + 9.00 = 39.00 = €39.00",
                amount=Decimal("39.00"),
                evidence=cites,
                expression="€12.00 + €18.00 + €9.00 = €39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated

    def test_p2_mixed_domain_equation_chains_refuse(self) -> None:
        """P2: mixed money/bare equality chains refuse on the unified stream."""
        cites, steps = self._november_trace()
        false_chains = (
            "12.00 + 18.00 = 30.00 = 39",
            "12.00 + 18.00 = 30.00 equals 39",
            "€12.00 + €18.00 + €9.00 = €39.00 = 30",
            "12 + 18 = 30 = 39.00",
            "12.00 + 18.00 = 30 equals 39.00",
            "€12.00 + €18.00 = €30.00 = 39",
        )
        for text in false_chains:
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-p2-mixed-chain",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
                    msg = str(ctx.exception).lower()
                    if field == "summary":
                        self.assertIn("template", msg)
                    else:
                        _assert_claim_or_binder_refuse(self, ctx.exception, "equation")
        for title in (
            "€12.00 + €18.00 + €9.00 = €39.00",
            "(€12.00 + €18.00 + €9.00 = €39.00)",
            "€12+€18+€9=€39",
            "12 + 18 + 9 = 39",
            "12.00 + 18.00 + 9.00 = 39.00 = €39.00",
            "3 charges totalling €39.00",
        ):
            with self.subTest(ok=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-p2-mixed-ok",
                        title=title,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
                # former ACCEPT: free-text claim fields now template-gated
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p2-mixed-summary-solo",
                title="Summary: 1 merchant, €12.00",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated

    def test_i1_unconsumed_equality_markers_refuse(self) -> None:
        """I1: every '=' / eq-symbol must be consumed by a validated equation."""
        cites, steps = self._november_trace()
        for text in (
            "12.00 + 18.00 = 30.00%=39",
            "12.00 + 18.00 = 30.00.=39",
            "12.00 + 18.00 = 30.00% = 39",
            "Price = €12.00",
            "Observed => 39 without a left-hand equation",
        ):
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-i1-eq-marker",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
                    _assert_claim_or_binder_refuse(self, ctx.exception, 'equation', 'equality', 'digit')

    def test_i2_unclassified_gap_after_equation_refuses(self) -> None:
        """I2: punct gap after a completed equation never silently breaks."""
        cites, steps = self._november_trace()
        for text in (
            "12.00 + 18.00 = 30.00; 39",
            "12.00 + 18.00 = 30.00 (39)",
            "12.00 + 18.00 = 30.00: 39",
            "12.00 + 18.00 = 30.00 ~ 39",
            "12.00 + 18.00 = 30.00 [39]",
            "12.00 + 18.00 = 30.00 {39}",
            "12.00 + 18.00 = 30.00*=39",
        ):
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-i2-gap",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
                    _assert_claim_or_binder_refuse(self, ctx.exception, 'equation', 'gap', 'digit', 'equality')

    def test_i3_small_int_requires_letter_word_separation(self) -> None:
        """I3/A1: beside money, bare ints need an allowlisted count noun."""
        cites, steps = self._november_trace()
        # Legitimate counts still accept (E4: N matches evidence).
        for title in (
            "3 merchants observed for €12.00",
            "3 charges observed for €12.00",
        ):
            with self.subTest(ok=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-i3-ok",
                        title=title,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
                # former ACCEPT: free-text claim fields now template-gated
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-i3-summary-solo",
                title="Summary: 1 merchant, €12.00",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated
        # Punctuation / whitespace alone next to money must refuse.
        # A letter word that is not a count noun also refuses (A1).
        for text in (
            "€12.00; 39",
            "€12.00 39",
            "39, €12.00",
            "€12.00 leaves 39",
            "€12.00 quietly 39",
        ):
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError):
                        self._solo(
                            finding_id="finding-i3-refuse",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )

    def test_i4_equality_lexicon_soft_words_refuse(self) -> None:
        """I4: expanded equality lexicon treats soft words as equations."""
        cites, steps = self._november_trace()
        for text in (
            "€30.00 gives 39",
            "€39.00 gives 30",
            "€30.00 yields 39",
            "€12.00 amounts to 39",
            "€12.00 works out to 99",
            "€12.00 results in 99",
            "€12.00 are 99",
        ):
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-i4-lexicon",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
                    _assert_claim_or_binder_refuse(self, ctx.exception, 'equation', 'sum', 'trace', 'agree')

    def test_d1_soft_equality_synonyms_and_boundary_refuse(self) -> None:
        """D1/D2: synonym fillers and sentence-boundary gaps refuse."""
        cites, steps = self._november_trace()
        for text in (
            "€30.00 matches our reported figure of €39.00",
            "€30.00 matches what the statement shows €39.00",
            "€30.00 hits our statement figure of €39.00",
            "€30.00 reaches our statement figure of €39.00",
            "€30.00 agrees with our statement figure of €39.00",
            "€30.00 aligns with our statement figure of €39.00",
            "€30.00 represents our statement figure of €39.00",
            "€30.00. eq uals €39.00",
            "€30.00 n-e-t €39.00",
        ):
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-d1-synonym",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
                    _assert_claim_or_binder_refuse(self, ctx.exception, 'adjacent', 'equation', 'agree', 'connector', 'list')
        # D1 keep-accepts (E4: count N + totalling sum bound to evidence).
        for title in (
            "3 charges totalling €39.00",
            "Total €39.00 across 3 charges",
            "(€12.00 + €18.00 + €9.00 = €39.00)",
            "€12+€18+€9=€39",
            "12 + 18 + 9 = 39",
            "12.00 + 18.00 + 9.00 = 39.00 = €39.00",
        ):
            with self.subTest(ok=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-d1-keep",
                        title=title,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
                # former ACCEPT: free-text claim fields now template-gated
        # Summary: 1 merchant keeps accepting on solo (1 merchant) evidence.
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-d1-summary-solo",
                title="Summary: 1 merchant, €12.00",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated

    def test_c1_fragmented_lexicon_stems_refuse(self) -> None:
        """C1: de-separated letter-stream stem hits force equality (no word cap)."""
        cites, steps = self._november_trace()
        for text in (
            "€30.00 which somehow eq uals roughly €39.00",
            "€30.00 aa bb eq-uals cc €39.00",
            "€30.00 aa bb eq.uals cc €39.00",
            "€30.00 aa bb eq_uals cc €39.00",
            "€30.00 e q u a l s €39.00",
            "€30.00 please note eq uals here €39.00",
            "€30.00 maybe this eq-uals that €39.00",
        ):
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-c1-frag",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
                    _assert_claim_or_binder_refuse(self, ctx.exception, 'equation', 'agree', 'trace', 'sum')
        # Keep-accepts that must survive C1.
        for title in (
            "3 charges totalling €39.00",
            "Total €39.00 across 3 charges",
            "(€12.00 + €18.00 + €9.00 = €39.00)",
            "€12+€18+€9=€39",
            "12 + 18 + 9 = 39",
            "12.00 + 18.00 + 9.00 = 39.00 = €39.00",
        ):
            with self.subTest(ok=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-c1-keep",
                        title=title,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
                # former ACCEPT: free-text claim fields now template-gated
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-c1-summary-solo",
                title="Summary: 1 merchant, €12.00",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated

    def test_b1_count_noun_prefix_cannot_smuggle_equality(self) -> None:
        """B1/B3: count noun before a lexicon word never makes a money gap safe."""
        cites, steps = self._november_trace()
        for text in (
            "€30.00 merchants equals €39.00",
            "€30.00 charges totalling €39.00",
            "€30.00 items equal €39.00",
            "€30.00 payments gives €39.00",
            "€30.00 day equals €39.00",
            "€30.00 service gives €39.00",
        ):
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-b1-count-smuggle",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
                    _assert_claim_or_binder_refuse(self, ctx.exception, 'equation', 'agree', 'trace', 'sum')
        # Count→money keep-accept: bare int is a count, not an equation operand.
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-b1-count-ok",
                title="3 charges totalling €39.00",
                amount=Decimal("39.00"),
                evidence=cites,
                expression="€12.00 + €18.00 + €9.00 = €39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated

    def test_a1_count_noun_allowlist_and_soft_eq_outside_lexicon(self) -> None:
        """A1/A2/A3: soft equality outside exact lexicon must REFUSE."""
        cites, steps = self._november_trace()
        for text in (
            "€30.00 leaves 39",
            "€39.00 leaves 30",
            "€30.00 leaves €39.00",
            "€30.00 brings it to 39",
            "€30.00 net 39",
            "€30.00 so 39",
            "€30.00 leaves 99",
            "€30.00 gave 39",
            "€30.00 come to 39",
            "€30.00 came to 39",
            "€30.00 equal 39",
            "€30.00 total 39",
            "€30.00 yielded 39",
            "€30.00 amounting to 39",
        ):
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-a1-soft-eq",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
                    _assert_claim_or_binder_refuse(self, ctx.exception, 'equation', 'agree', 'trace', 'digit', 'sum')
        # A1 positive: allowlisted count nouns still accept when N matches.
        for title in (
            "3 merchants observed for €12.00",
            "3 charges observed for €12.00",
            "3 payments near €12.00",
            "3 subscriptions at €12.00",
            "1 month near €12.00",
        ):
            with self.subTest(ok=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-a1-count-ok",
                        title=title,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
                # former ACCEPT: free-text claim fields now template-gated
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-a1-summary-solo",
                title="Summary: 1 merchant, €12.00",
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated

    def test_a2_safe_connector_allowlist_keeps_listings(self) -> None:
        """A2: safe connectors / count-phrase gaps keep accepting."""
        cites, steps = self._november_trace()
        # P3-12: reach the connector / prose-money binders directly — free-text
        # titles stop at the template gate and never call these helpers.
        total = Decimal("39.00")
        shell_steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        shell = self._solo(
            finding_id="finding-a2-safe-shell",
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_WITH_COUNT, cites
            ),
            amount=total,
            evidence=cites,
            expression=render_finding_expression(cites, amount=total),
            result_amount=total,
            steps=shell_steps,
        )
        _assert_prose_money_figures(shell)
        for connector_words in (
            ["across"],
            ["vs"],
            ["versus"],
            ["or"],
            ["from"],
            ["to"],
        ):
            self.assertTrue(
                _gap_is_safe_connector(connector_words),
                msg=repr(connector_words),
            )
        for title in (
            "Total €39.00 across 3 charges",
            "Rate €12.00 per 1 month",
            "€12.00 vs €18.00",
        ):
            with self.subTest(ok=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-a2-safe",
                        title=title,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
                # former ACCEPT: free-text claim fields now template-gated
        # E5: from/to accepts only when both amounts share a merchant.
        price_cites = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("9.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-01",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-2",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-02",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-3",
                amount=Decimal("18.00"),
                currency="EUR",
                merchant_alias="Northline Transit",
                date="2026-11-03",
                source_relpath=self.source,
            ),
        )
        price_total = Decimal("39.00")
        price_steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in price_cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(price_cites),
                amount=price_total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in price_cites),
            ),
        )
        price_shell = self._solo(
            finding_id="finding-a2-from-to-shell",
            title=render_finding_title(
                TITLE_TEMPLATE_OBSERVED_TOTAL, price_cites
            ),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_ONLY, price_cites
            ),
            amount=price_total,
            evidence=price_cites,
            expression=render_finding_expression(
                price_cites, amount=price_total
            ),
            result_amount=price_total,
            steps=price_steps,
        )
        # P3-12: same-merchant binder must actually run.
        self.assertTrue(
            _amounts_share_evidence_merchant(
                price_shell, Decimal("9.00"), Decimal("12.00")
            )
        )
        self.assertFalse(
            _amounts_share_evidence_merchant(
                price_shell, Decimal("12.00"), Decimal("18.00")
            )
        )
        with self.assertRaises(OnlyWhenFindingError) as from_ctx:
            self._solo(
                finding_id="finding-a2-from-to",
                title="€12.00 from 9.00 to 12.00",
                amount=Decimal("39.00"),
                evidence=price_cites,
                expression="9.00 + 12.00 + 18.00 = 39.00",
                result_amount=Decimal("39.00"),
                steps=price_steps,
            )
        _assert_claim_or_binder_refuse(self, from_ctx.exception)
        # Non-safe short letter gap must refuse when sides disagree (A2).
        for text in (
            "€12.00 becomes 18",
            "€12.00 roughly 18",
            "€12.00 becomes 99",
            "€12.00 then €18.00",
            "€12.00 per €18.00",
        ):
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError):
                        self._solo(
                            finding_id="finding-a2-unsafe",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )

    def test_p2_subtraction_in_equation_refuses(self) -> None:
        """P2-B: subtraction markers in equations refuse (fail closed)."""
        cites, steps = self._november_trace()
        for title in (
            "12.00 minus 9.00 equals 9.00",
            "EUR 12.00 minus EUR 9.00 equals EUR 9.00",
            "12.00 - 9.00 = 9.00",
        ):
            with self.subTest(title=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-p2b-sub",
                        title=title,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, 'subtraction', 'signed')

    def test_p2_bare_integer_equations_refuse(self) -> None:
        """P2-C: bare small-int equations refuse when inconsistent."""
        cites, steps = self._november_trace()
        for title in (
            "12+12+12=39",
            "12 + 18 = 31",
            "12 plus 18 equals 31",
        ):
            with self.subTest(title=title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-p2c-bare",
                        title=title,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, 'equation', 'sum', 'trace')

    def test_p3_figures_covered_length_mismatch_refuses(self) -> None:
        """P3: figures/covered length mismatch refuses (3.9-safe, no silent zip)."""
        figures = [(Decimal("12.00"), "EUR"), (Decimal("18.00"), "EUR")]
        covered = [(0, 6)]  # shorter than figures — must not truncate
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            _collect_unified_equation_operands(
                "€12.00 €18.00",
                figures=figures,
                covered=covered,
            )
        self.assertIn("inconsistent money token stream", str(ctx.exception))

    def test_codex_p2_p3_ship_blockers_refuse(self) -> None:
        """Codex review of 347c8c7: P2-1..P2-7 and P3-1..P3-3 must REFUSE."""
        import dataclasses

        cites, steps = self._cafe_pair_cites_and_steps()
        sum_only = (
            CalculationStep(
                op="sum",
                label="t",
                amount=Decimal("39.00"),
                currency="EUR",
                row_ids=("charge-1", "charge-2", "charge-3"),
            ),
        )
        # P2-1 / P2-2 / P2-3 / P3-1 with november/cafe evidence.
        for text in (
            "2 times €12.00 + €18.00 + €9.00 = €39.00",
            "3 charges totalling €12.00 vs €39.00 last month",
            "3 charges totalled €12.00",
            "Große Straße, weiße Straße, Außenstelle: Cafe Alba 9999",
            "12 + 18 + 9 = 39 +",
            "=",
        ):
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError):
                        self._solo(
                            finding_id="finding-codex-p2",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
        # P2-2 sum-only false equation.
        with self.assertRaises(OnlyWhenFindingError):
            self._solo(
                finding_id="finding-codex-p2-2",
                title="45 + 54 = 99",
                amount=Decimal("39.00"),
                evidence=cites,
                expression="45 + 54 = 99",
                result_amount=Decimal("39.00"),
                steps=sum_only,
            )
        # P2-4 / P2-7 solo.
        for text in (
            "Invoice (42)",
            "Order [42]",
            "(Refund-12.00 EUR)-",
            "Paid 2026-11-12 +€12.00",
            "€12.00 =",
        ):
            with self.subTest(solo=text):
                with self.assertRaises(OnlyWhenFindingError):
                    self._solo(finding_id="finding-codex-solo", title=text)
        # P2-5 digit-only merchant must not blank Invoice #365.
        cite365 = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="365",
            date="2026-11-01",
            source_relpath=self.source,
        )
        for text in ("Invoice #365", "Invoice #365 €12.00"):
            with self.subTest(m365=text):
                with self.assertRaises(OnlyWhenFindingError):
                    self._solo(
                        finding_id="finding-codex-365",
                        title=text,
                        evidence=(cite365,),
                    )
        # P3-2: length / None before money extraction.
        base = self._solo(finding_id="finding-codex-base")
        with self.assertRaises(OnlyWhenFindingError) as long_ctx:
            dataclasses.replace(base, summary=("x" * 16385) + " 999.00 EUR")
        _assert_claim_or_binder_refuse(self, long_ctx.exception, "max length")
        with self.assertRaises(OnlyWhenFindingError) as none_ctx:
            dataclasses.replace(base, summary=None)  # type: ignore[arg-type]
        _assert_claim_or_binder_refuse(self, none_ctx.exception, "non-empty string")
        # P3-3: oversized figure must not leak through chained errors.
        with self.assertRaises(OnlyWhenFindingError) as huge_ctx:
            self._solo(
                finding_id="finding-codex-huge",
                title="Paid €123456789012345678901234567.89",
            )
        blob = str(huge_ctx.exception)
        if huge_ctx.exception.__cause__ is not None:
            blob += str(huge_ctx.exception.__cause__)
        self.assertNotIn("123456789012345678901234567", blob)

    def test_p2_dense_prose_near_cap_not_quadratic(self) -> None:
        """P2: dense ~16 KiB inputs stay near-linear (version/date precompute).

        Template validation refuses free-text titles early, so this also calls
        ``_prose_date_spans`` / ``_prose_version_end_positions`` directly on
        the same dense shapes (P3-13) to keep the intended scanners hot.
        """
        import time

        cites, steps = self._november_trace()
        patterns = (
            "12=12 ",
            "v1.2.3 ",
            "(42) ",
            "#365 ",
            "12.00 + ",
            "2026-11-03 ",
        )
        for pattern in patterns:
            text = (pattern * 3000)[:16384]
            self.assertLessEqual(len(text), 16384)
            t0 = time.perf_counter()
            date_spans = _prose_date_spans(text)
            version_ends = _prose_version_end_positions(text)
            self.assertIsInstance(date_spans, list)
            self.assertIsInstance(version_ends, list)
            with self.assertRaises(OnlyWhenFindingError):
                self._solo(
                    finding_id="finding-p2-dense-cpu",
                    title=text,
                    amount=Decimal("39.00"),
                    evidence=cites,
                    expression="€12.00 + €18.00 + €9.00 = €39.00",
                    result_amount=Decimal("39.00"),
                    steps=steps,
                )
            elapsed = time.perf_counter() - t0
            with self.subTest(pattern=pattern, elapsed=elapsed):
                # Linear digit-start date scan must stay well under a second
                # on dense ~16 KiB inputs (P3-13); the old 2.0s ceiling hid
                # quadratic regressions.
                self.assertLess(
                    elapsed,
                    0.5,
                    f"{pattern!r} scan too slow ({elapsed:.3f}s); "
                    "date/version scanners must stay near-linear",
                )

    def test_p3_period_abbreviation_helper_bounded(self) -> None:
        """P3: per-period dotted-suffix scan stays O(1) and keeps outcomes."""
        import time

        abbrev = _onlywhen_findings._prose_period_is_abbreviation
        # Outcomes unchanged for company / prose abbreviations vs sentence ends.
        for text, expect in (
            ("S.A.", True),
            ("Sum S.A.", True),
            ("Total & Co.", True),
            ("Inc.", True),
            ("Grand Ledger Inc.", True),
            ("L.L.C.", True),
            ("Total L.L.C.", True),
            ("approx.", True),
            ("p.m.", False),
            ("Hello.", False),
            ("done.", False),
        ):
            periods = [index for index, ch in enumerate(text) if ch == "."]
            self.assertTrue(periods, msg=text)
            for index in periods:
                with self.subTest(text=text, index=index):
                    self.assertEqual(abbrev(text, index), expect)

        # Forced microbench: unbounded finditer was ~5s on 'a.'*8000.
        dense_miss = "a." * 8000
        t0 = time.perf_counter()
        miss_hits = 0
        for index, ch in enumerate(dense_miss):
            if ch == ".":
                miss_hits += 1
                self.assertFalse(abbrev(dense_miss, index))
        miss_elapsed = time.perf_counter() - t0
        self.assertEqual(miss_hits, 8000)
        self.assertLess(
            miss_elapsed,
            0.5,
            f"'a.'*8000 per-period checks too slow ({miss_elapsed:.3f}s)",
        )

        dense_hit = "S.A." * 4000
        t0 = time.perf_counter()
        hit_hits = 0
        for index, ch in enumerate(dense_hit):
            if ch == ".":
                hit_hits += 1
                self.assertTrue(abbrev(dense_hit, index))
        hit_elapsed = time.perf_counter() - t0
        self.assertEqual(hit_hits, 8000)
        self.assertLess(
            hit_elapsed,
            0.5,
            f"'S.A.'*4000 per-period checks too slow ({hit_elapsed:.3f}s)",
        )

    def test_p2_claimed_total_structural_binder_refuse_variants(self) -> None:
        """P2: structural total binder catches WS/hedge/inflection variants."""
        cites, steps = self._november_trace()
        refuse = (
            "Charges totalling €12.00",
            "Totalling €12.00",
            "Total €12.00",
            "In total €12.00",
            "Sum €12.00",
            "Charges totaling €12.00",
            "Charges totalled €12.00",
            "Totals €12.00",
            "Charges came to €12.00",
            "Charges came  to €12.00",
            "Charges comes to €12.00",
            "Charges coming to €12.00",
            "Charges come to €12.00",
            "Charges came to only €12.00",
            "Charges came to about €12.00",
            "Charges came to roughly €12.00",
            "Charges came to exactly €12.00",
            "Charges came to just €12.00",
            "Charges amounts to €12.00",
            "Charges amounting to €12.00",
            "Charges adds up to €12.00",
            "Charges add up to €12.00",
            "Charges added up to €12.00",
            "Charges adding up to €12.00",
            "Charges equals €12.00",
            "Charges equal to €12.00",
            "Charges works out to €12.00",
            "Charges worked out to €12.00",
            "Charges is a total of €12.00",
            "Charges tally €12.00",
            "Charges overall €12.00",
            "Charges in all €12.00",
        )
        for text in refuse:
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-p2-struct-refuse",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
                    msg = str(ctx.exception).lower()
                    if field == "summary":
                        self.assertIn("template", msg)
                    else:
                        _assert_claim_or_binder_refuse(self, ctx.exception, "total")

    def test_p2_total_label_colon_still_binds(self) -> None:
        """P2/P3: ``Total:`` / ``Total::`` / ``Total [€12]`` still bind."""
        cites, steps = self._november_trace()
        refuse = (
            "Total: €12.00",
            "Total:€12.00",
            "Sum: €12.00",
            "Altogether: €12.00",
            "Overall: €12.00",
            "Total:: €12.00",
            "Total: : €12.00",
            "Total [€12.00]",
        )
        for text in refuse:
            with self.subTest(text=text):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-p2-colon-refuse",
                        title=text,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, "total")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p2-colon-ok",
                title="Total: €39.00",
                amount=Decimal("39.00"),
                evidence=cites,
                expression="€12.00 + €18.00 + €9.00 = €39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated

    def test_p2_postfix_soft_break_independent_short_fragments(self) -> None:
        """P2: independent short-fragment postfix; multi-lemma never suppresses."""
        cites, steps = self._november_trace()
        accept = (
            "Cafe Alba charged €12.00. Altogether this month looked ordinary.",
            "Cafe Alba charged €12.00. Overall the receipts look fine.",
            "Cafe Alba charged €12.00. Combined notes were archived.",
            "Paid €12.00. In total we discussed the audit later.",
            "Paid €12.00; overall the team agreed next steps.",
            "Paid €12.00 (overall notes only, no sum claimed).",
            "€12.00. Sum of unrelated commentary follows here.",
            "Cafe Alba: €12.00",
            "Charges: Cafe Alba €12.00",
            "€39. In total!",
        )
        for text in accept:
            with self.subTest(ok=text):
                if text.startswith(("Cafe Alba:", "Charges:")):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-p2-soft-ok-solo",
                            title=text,
                        )
                    _assert_claim_or_binder_refuse(self, ctx.exception)
                    # former ACCEPT: free-text claim fields now template-gated
                else:
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-p2-soft-ok",
                            title=text,
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                        )
                    _assert_claim_or_binder_refuse(self, ctx.exception)
                    # former ACCEPT: free-text claim fields now template-gated
        refuse = (
            "€12.00. in total",
            "€12.00; in total",
            "€12.00 (in total)",
            "€12.00, in total",
            "€12.00. Overall fine. In total.",
            "€12.00. Notes only. In total.",
            "€12.00. Sum later. Total.",
            "€12.00 (overall notes; in total)",
            "€12.00. in total!",
            "€12.00. in total?",
            '€12.00. in total"',
            "€12.00 [in total]",
            "€12.00 [total]",
            "€12.00 (in total, roughly)",
            "Total (€12.00)",
            "Total ([€12.00])",
            # Premodifier / determiner soft-break claims (fail closed).
            "€12.00. grand total",
            "€12.00. net total",
            "€12.00. running total",
            "€12.00. final total",
            "€12.00. monthly total",
            "€12.00. it's total",
            "€12.00. its total",
            # Short claim phrases: lemma need not be the final content word.
            "€12.00. total spent",
            "€12.00. total paid",
            "€12.00. total charges",
            "€12.00. sum owed",
            "€12.00 (total cost)",
            "€12.00. overall spend",
            "€12.00. the total amount",
            "€12.00. total for November",
            # Hedge stuffing must not push past content-word caps.
            "€12.00 roughly about nearly exactly just total",
            "€12.00 (in total roughly about nearly)",
            # Single-letter merchant A must not blank stopword ``a``.
            "€12.00. a total",
        )
        for text in refuse:
            with self.subTest(refuse=text):
                with self.assertRaises(OnlyWhenFindingError):
                    self._solo(
                        finding_id="finding-p2-soft-refuse",
                        title=text,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )

    def test_p2_postfix_premodifier_hedge_merchant_corpus(self) -> None:
        """Table-driven corpus: premodifiers, hedge caps, merchant stopwords."""
        cites, steps = self._november_trace()
        rows = (
            ("ACCEPT", "Cafe Alba charged €12.00. Overall the receipts look fine."),
            ("ACCEPT", "Cafe Alba charged €12.00. The receipts look fine overall."),
            ("ACCEPT", "Paid €12.00. In total we discussed the audit later."),
            ("ACCEPT", "Paid €12.00 (overall notes only, no sum claimed)."),
            ("ACCEPT", "Cafe Alba charged €12.00. Altogether this month looked ordinary."),
            ("ACCEPT", "€12.00. Sum of unrelated commentary follows here."),
            ("ACCEPT", "€39. In total!"),
            ("ACCEPT", "Cafe Alba: €12.00"),
            ("ACCEPT", "Charges: Cafe Alba €12.00"),
            ("ACCEPT", "Total: €39.00"),
            ("REFUSE", "Includes €12.00 + €18.00 in November"),
            ("REFUSE", "€12.00. grand total"),
            ("REFUSE", "€12.00. net total"),
            ("REFUSE", "€12.00. running total"),
            ("REFUSE", "€12.00. final total"),
            ("REFUSE", "€12.00. monthly total"),
            ("REFUSE", "€12.00. it's total"),
            ("REFUSE", "€12.00. its total"),
            ("REFUSE", "€12.00. total spent"),
            ("REFUSE", "€12.00. total paid"),
            ("REFUSE", "€12.00. total charges"),
            ("REFUSE", "€12.00. sum owed"),
            ("REFUSE", "€12.00 (total cost)"),
            ("REFUSE", "€12.00. overall spend"),
            ("REFUSE", "€12.00. the total amount"),
            ("REFUSE", "€12.00. total for November"),
            ("REFUSE", "€12.00 roughly about nearly exactly just total"),
            ("REFUSE", "€12.00 (in total roughly about nearly)"),
            ("REFUSE", "€12.00. a total"),
            ("REFUSE", "€12.00. Overall fine. In total."),
            ("REFUSE", "€12.00. in total"),
            ("REFUSE", "Total: €12.00"),
            ("REFUSE", "Charges totalling €12.00"),
            ("REFUSE", "Charges came to €12.00"),
            ("REFUSE", "€12.00 + €18.00 + €9.00 = €12.00"),
        )
        for expect, text in rows:
            with self.subTest(expect=expect, text=text):
                if text.startswith(("Cafe Alba:", "Charges: Cafe Alba")):
                    if expect == "ACCEPT":
                        with self.assertRaises(OnlyWhenFindingError) as ctx:
                            self._solo(
                                finding_id="finding-corpus-solo",
                                title=text,
                            )
                        _assert_claim_or_binder_refuse(self, ctx.exception)
                        # former ACCEPT: free-text claim fields now template-gated
                    else:
                        with self.assertRaises(OnlyWhenFindingError):
                            self._solo(
                                finding_id="finding-corpus-solo-refuse",
                                title=text,
                            )
                    continue
                if expect == "ACCEPT":
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-corpus-ok",
                            title=text,
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                        )
                    _assert_claim_or_binder_refuse(self, ctx.exception)
                    # former ACCEPT: free-text claim fields now template-gated
                else:
                    with self.assertRaises(OnlyWhenFindingError):
                        self._solo(
                            finding_id="finding-corpus-refuse",
                            title=text,
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                        )
        # E3: merchant alias ``Total Foods`` must not bind as total-intent.
        foods = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Foods Market",
                date="2026-11-01",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-2",
                amount=Decimal("18.00"),
                currency="EUR",
                merchant_alias="Shop 99",
                date="2026-11-02",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-3",
                amount=Decimal("9.00"),
                currency="EUR",
                merchant_alias="Streamlight Media",
                date="2026-11-03",
                source_relpath=self.source,
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-corpus-foods",
                title="€12.00 at Foods Market and €18.00 at Shop 99",
                amount=Decimal("39.00"),
                evidence=foods,
                expression="€12.00 + €18.00 + €9.00 = €39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated
        # Stopword merchant alias ``a`` must not suppress ``a total``.
        stop_cites = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="a",
                date="2026-11-01",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-2",
                amount=Decimal("18.00"),
                currency="EUR",
                merchant_alias="B",
                date="2026-11-02",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-3",
                amount=Decimal("9.00"),
                currency="EUR",
                merchant_alias="C",
                date="2026-11-03",
                source_relpath=self.source,
            ),
        )
        with self.assertRaises(OnlyWhenFindingError):
            self._solo(
                finding_id="finding-corpus-stopword-merchant",
                title="€12.00. a total",
                amount=Decimal("39.00"),
                evidence=stop_cites,
                expression="€12.00 + €18.00 + €9.00 = €39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )
        # Hard total-token bound: hedge stuffing fails closed (still binds).
        hedge25 = "€12.00 " + ("roughly " * 25) + "total"
        with self.assertRaises(OnlyWhenFindingError):
            self._solo(
                finding_id="finding-corpus-hedge25",
                title=hedge25,
                amount=Decimal("39.00"),
                evidence=cites,
                expression="€12.00 + €18.00 + €9.00 = €39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )
        soft_hedge = ("€12.00. total " + ("roughly " * 24)).rstrip()
        with self.assertRaises(OnlyWhenFindingError):
            self._solo(
                finding_id="finding-corpus-soft-hedge24",
                title=soft_hedge,
                amount=Decimal("39.00"),
                evidence=cites,
                expression="€12.00 + €18.00 + €9.00 = €39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )
        # Multi-word ``Total Foods`` still masks the merchant name (E3) and
        # leaves a lone ``total`` claim binding; solo charged line ACCEPTS.
        with self.assertRaises(OnlyWhenFindingError):
            self._solo(
                finding_id="finding-corpus-foods-lone-total",
                title="€12.00. total",
                amount=Decimal("39.00"),
                evidence=foods,
                expression="€12.00 + €18.00 + €9.00 = €39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )
        with self.assertRaises(OnlyWhenFindingError) as foods_ctx:
            self._solo(
                finding_id="finding-corpus-foods-charged",
                title="Foods Market charged €12.00",
                amount=Decimal("12.00"),
                evidence=(foods[0],),
                expression="€12.00 = €12.00",
                result_amount=Decimal("12.00"),
                steps=(
                    CalculationStep(
                        op="sum",
                        label="November observed total",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        row_ids=("charge-1",),
                    ),
                ),
            )
        _assert_claim_or_binder_refuse(self, foods_ctx.exception)
        solo_foods = self._solo(
            finding_id="finding-corpus-foods-template-ok",
            amount=Decimal("12.00"),
            evidence=(foods[0],),
            expression="€12.00 = €12.00",
            result_amount=Decimal("12.00"),
            steps=(
                CalculationStep(
                    op="sum",
                    label="November observed total",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=("charge-1",),
                ),
            ),
        )
        self.assertEqual(solo_foods.amount, Decimal("12.00"))
        # P3 intentional: true €39 total plus a later €12 merchant line is
        # still refused by the adjacent/equation-chain gate. Narrow accept is
        # not safe without loosening that gate generally.
        with self.assertRaises(OnlyWhenFindingError):
            self._solo(
                finding_id="finding-corpus-p3-eq-chain",
                title="€39 in total. Cafe Alba €12.00. Overall ok.",
                amount=Decimal("39.00"),
                evidence=cites,
                expression="€12.00 + €18.00 + €9.00 = €39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )

    def test_p1_total_lemma_merchant_alias_never_masks_lemma(self) -> None:
        """P1: ``total`` aliases ACCEPT; free-text titles still refuse (templates)."""
        for alias in ("Total", "Grand Total", "Total Mart"):
            with self.subTest(alias=alias):
                cite = EvidenceCitation(
                    row_id="charge-1",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    merchant_alias=alias,
                    date="2026-11-01",
                    source_relpath=self.source,
                )
                self.assertEqual(cite.merchant_alias, alias)
        steps = self._november_trace()[1]
        lemma_rows = (
            ("Sum", ("Sum: €12.00",)),
            ("Overall", ("€12.00. overall spend",)),
            ("Altogether", ("€12.00. altogether",)),
            ("Combined", ("€12.00. combined",)),
            ("Tally", ("€12.00. tally",)),
            ("Aggregate", ("€12.00. aggregate",)),
            ("Totalling", ("Charges totalling €12.00",)),
        )
        for alias, titles in lemma_rows:
            cites = (
                EvidenceCitation(
                    row_id="charge-1",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    merchant_alias=alias,
                    date="2026-11-01",
                    source_relpath=self.source,
                ),
                EvidenceCitation(
                    row_id="charge-2",
                    amount=Decimal("18.00"),
                    currency="EUR",
                    merchant_alias="B",
                    date="2026-11-02",
                    source_relpath=self.source,
                ),
                EvidenceCitation(
                    row_id="charge-3",
                    amount=Decimal("9.00"),
                    currency="EUR",
                    merchant_alias="C",
                    date="2026-11-03",
                    source_relpath=self.source,
                ),
            )
            for text in titles:
                with self.subTest(alias=alias, text=text):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-lemma-merchant-refuse",
                            title=text,
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                        )
                    _assert_claim_or_binder_refuse(self, ctx.exception)

    def test_p3_solo_merchant_named_total_accepts_matching_cite(self) -> None:
        """P3 coverage: genuine solo merchant ``Total`` + €12 cite can ACCEPT.

        Inert lemma-alias masking must not block ordinary merchant mentions when
        the single cited charge matches. Multi-cite 12+18+9=39 with a lone €12
        figure remains the mismatch REFUSE control.
        """
        solo_cite = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            # P3-11: exercise the literal merchant name ``Total``.
            merchant_alias="Total",
            date="2026-11-01",
            source_relpath=self.source,
        )
        self.assertEqual(solo_cite.merchant_alias, "Total")
        solo_step = CalculationStep(
            op="sum",
            label="November observed total",
            amount=Decimal("12.00"),
            currency="EUR",
            row_ids=("charge-1",),
        )
        accept = (
            "€12.00 at Total",
            "€12.00 from Total",
            "€12.00 for Total",
        )
        # P3-12: free-text titles refuse at the template gate, so also exercise
        # the merchant-list matcher and prose money extractor directly.
        shell = self._solo(
            finding_id="finding-solo-total-shell",
            title=render_finding_title(
                TITLE_TEMPLATE_OBSERVED_TOTAL, (solo_cite,)
            ),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_ONLY, (solo_cite,)
            ),
            amount=Decimal("12.00"),
            evidence=(solo_cite,),
            expression="€12.00 = €12.00",
            result_amount=Decimal("12.00"),
            steps=(solo_step,),
        )
        evidence_pairs = _evidence_amount_merchant_pairs(shell)
        # P3-12: exercise prose money / connector / same-merchant helpers on
        # the constructed ACCEPT finding (not only free-text refusal paths).
        _assert_prose_money_figures(shell)
        self.assertTrue(_gap_is_safe_connector(["from"]))
        self.assertTrue(
            _amounts_share_evidence_merchant(
                shell,
                Decimal("12.00"),
                Decimal("12.00"),
            )
        )
        for text in accept:
            with self.subTest(ok=text):
                figures, covered = _extract_prose_money_figures(text)
                matched = _field_matches_any_money_merchant_list(
                    text,
                    money_spans=covered,
                    evidence_pairs=evidence_pairs,
                    currency="EUR",
                )
                # P3-11: prove acceptance on the helper path (not merely bool).
                self.assertIs(matched, True)
                self.assertTrue(
                    any(amount == Decimal("12.00") for amount, _cur in figures)
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-solo-total-ok",
                        title=text,
                        amount=Decimal("12.00"),
                        evidence=(solo_cite,),
                        expression="€12.00 = €12.00",
                        result_amount=Decimal("12.00"),
                        steps=(solo_step,),
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
                # former ACCEPT: free-text claim fields now template-gated
        # Multi-cite mismatch: €12 prose vs evidence sum 39.
        multi_cites, multi_steps = self._november_trace()
        # First cite merchant rebuilt to match ACCEPT prose merchant.
        multi_cites = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Total",
                date="2026-11-01",
                source_relpath=self.source,
            ),
            multi_cites[1],
            multi_cites[2],
        )
        refuse_mismatch = (
            "€12.00 at Total",
            "€12.00 from Total",
            "€12.00 for Total",
        )
        for text in refuse_mismatch:
            with self.subTest(refuse=text):
                with self.assertRaises(OnlyWhenFindingError):
                    self._solo(
                        finding_id="finding-solo-total-mismatch",
                        title=text,
                        amount=Decimal("39.00"),
                        evidence=multi_cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=multi_steps,
                    )

    def test_codex_qa_p2_p3_serialize_fail_closed_corpus(self) -> None:
        """Codex QA (ef3f2e2): pin every P2/P3 fail-open + keep corpus via serialize."""
        cafe_cites = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-01",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-2",
                amount=Decimal("18.00"),
                currency="EUR",
                merchant_alias="Northline Transit",
                date="2026-11-02",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-3",
                amount=Decimal("9.00"),
                currency="EUR",
                merchant_alias="Streamlight Media",
                date="2026-11-03",
                source_relpath=self.source,
            ),
        )
        steps = self._november_trace()[1]
        # Rebuild steps to match cafe_cites dates/aliases (template-only labels).
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in cafe_cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cafe_cites),
                amount=Decimal("39.00"),
                currency="EUR",
                row_ids=tuple(c.row_id for c in cafe_cites),
            ),
        )
        base = self._solo(
            finding_id="finding-codex-qa-base",
            title=render_finding_title(TITLE_TEMPLATE_MONTHLY_OBSERVED, cafe_cites),
            amount=Decimal("39.00"),
            evidence=cafe_cites,
            expression=render_finding_expression(cafe_cites, amount=Decimal("39.00")),
            result_amount=Decimal("39.00"),
            steps=steps,
        )

        def _check(summary: str, *, merchants=None) -> None:
            finding = base
            if merchants is not None:
                cites = list(finding.evidence)
                for index, alias in enumerate(merchants):
                    cites[index] = dataclasses.replace(
                        cites[index], merchant_alias=alias
                    )
                finding = dataclasses.replace(finding, evidence=tuple(cites))
            # Prefer dataclasses.replace (runs invariants) over setattr bypass.
            finding = dataclasses.replace(finding, summary=summary)
            serialize_finding(finding)

        refuse = (
            "12 + 18 + 9 equals 2 times 39",
            "€12.00 + €18.00 + €9.00 != €39.00",
            "12 + 18 + 9 is less than 39",
            "12 + 18 + 9 is greater than 30",
            "12 + 18 + 9 more than 30",
            "12 + 18 + 9 at least 39",
            "Total for 3 charges: €12.00",
            "3 charges totalling approx. €12.00",
            "OrderID: 42",
            "InvoiceNo: 42",
            "Invoice number is 42",
            "Paid 12.00 (USD)",
            "USD: 12.00",
            # P2-B: separators must bind currency (not bare 12.00 ACCEPT).
            "12.00/USD",
            "12.00 / USD",
            "USD/12.00",
            "USD-12.00",
            "USD|12.00",
            "12.00|USD",
            "USD;12.00",
            "12.00;USD",
            "USD,12.00",
            "12.00,USD",
            "€18.00 at Cafe Alba",
            # Unknown / partial merchant attributions (not in evidence).
            "€12.00 at Acme Corp",
            "€12.00 from Acme Corp",
            "Acme Corp: €12.00",
            "paid Acme Corp €12.00",
            "Acme Corp charged €12.00",
            "Acme Corp. charged €12.00",
            "€12.00 at Northline",
            "€39.00 at Acme Corp",
            # Case / connector / separator / proximity class.
            "€12.00 at acme corp",
            "€12.00 via Acme",
            "€12.00 to Acme",
            "€12.00 @ Acme",
            "Acme Corp, €12.00",
            "€12.00 by acme",
            "acme - €12.00",
            "acme (€12.00)",
            "€12.00 — Acme",
            "spent €12.00 at acme",
            "€12.00 at ACME CORP",
            "€12.00 at Cafe Alba and €18.00 at acme",
            "€12.00 went to Acme",
            "€12.00 paid out to Acme",
            "€12.00 sent to Acme",
            "€12.00 given to Acme",
            "went to Acme €12.00",
            "€12.00; Acme",
            "Acme; €12.00",
            "€12.00 of Acme",
            "Acme €12.00",
            "€12.00 Acme",
            "Acme's €12.00",
            "12 + 18 + 9 = 39 equals",
            "12 + 18 + 9 = 39 plus.",
            "Total: €12.00",
            "€39 in total. Cafe Alba €12.00. Overall ok.",
        )
        for text in refuse:
            with self.subTest(refuse=text):
                with self.assertRaises(OnlyWhenFindingError):
                    _check(text)
        for text, merchants in (
            ("Grand Ledger: €12.00", ("Grand Ledger", "Northline Transit", "Streamlight Media")),
            ("Invoice #365", ("Invoice #365", "Northline Transit", "Streamlight Media")),
            # P2-A: claim lemma + company suffix must not mask the claim.
            ("Sum Ltd: €12.00", ("Sum Ltd", "Northline Transit", "Streamlight Media")),
            ("Sum Inc: €12.00", ("Sum Inc", "Northline Transit", "Streamlight Media")),
            ("Total LLC: €12.00", ("Total LLC", "Northline Transit", "Streamlight Media")),
            (
                "Grand Ledger LLC: €12.00",
                ("Grand Ledger LLC", "Northline Transit", "Streamlight Media"),
            ),
            # Dotted / abbrev company suffixes must not break the bind window.
            ("Sum S.A.: €12.00", ("Sum S.A.", "Northline Transit", "Streamlight Media")),
            ("Total & Co.: €12.00", ("Total & Co.", "Northline Transit", "Streamlight Media")),
            (
                "Grand Ledger Inc.: €12.00",
                ("Grand Ledger Inc.", "Northline Transit", "Streamlight Media"),
            ),
            ("Total S.L.: €12.00", ("Total S.L.", "Northline Transit", "Streamlight Media")),
            ("Sum B.V.: €12.00", ("Sum B.V.", "Northline Transit", "Streamlight Media")),
            (
                "Total L.L.C.: €12.00",
                ("Total L.L.C.", "Northline Transit", "Streamlight Media"),
            ),
        ):
            with self.subTest(refuse_merchant=text):
                with self.assertRaises(OnlyWhenFindingError):
                    _check(text, merchants=merchants)
        # Former free-text ACCEPT strings are now template-only REFUSE.
        former_accept = (
            "€12.00 + €18.00 + €9.00 equals €39.00",
            "12 + 18 + 9 = 39",
            "Total: €39.00",
            "Cafe Alba: €12.00",
            "cafe alba: €12.00",
            "Cafe Alba €12.00",
            "€12.00 at Cafe Alba",
            "€12.00 at cafe alba",
            "Paid Cafe Alba €12.00",
            "Cafe Alba charged €12.00. Overall the receipts look fine.",
            "Total €39.00 across 3 charges",
            "In November, €39.00 total",
            "On Monday €12.00 at Cafe Alba",
            "We used Cafe Alba Inc. Total: €39.00.",
            "Observed on 03/11/2026 at Cafe Alba for €12.00",
            "Charges: €12.00 at Cafe Alba and €18.00 at Northline Transit.",
            "Foods Market: €12.00",
            "The Shop Ltd: €12.00",
            "Alba Ltd: €12.00",
            "Alba S.A.: €12.00",
            "Alba & Co.: €12.00",
        )
        for text in former_accept:
            with self.subTest(refuse_former_accept=text):
                with self.assertRaises(OnlyWhenFindingError):
                    _check(text)
        with self.subTest(ok="default builder summary"):
            november = build_november_total_finding(
                _november_charges(),
                source_relpath=self.source,
            )
            serialize_finding(
                dataclasses.replace(november, summary=november.summary)
            )
        # P3-10: length before schema path echo.
        with self.assertRaises(OnlyWhenFindingError) as path_ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="A",
                date="2026-11-01",
                source_relpath=("a//" * 6000) + "x",
            )
        self.assertNotIn("a//", str(path_ctx.exception))
        self.assertLess(len(str(path_ctx.exception)), 200)
        # P3-11: amount-free quantize refusal (construct + finding_from_dict).
        with self.assertRaises(OnlyWhenFindingError) as amt_ctx:
            self._solo(
                finding_id="finding-codex-qa-huge-amount",
                amount=Decimal("123456789012345678901234567.89"),
            )
        self.assertNotIn("123456789012345678901234567", str(amt_ctx.exception))
        self.assertIsNone(amt_ctx.exception.__cause__)
        _assert_exc_amount_free(
            self, amt_ctx.exception, "123456789012345678901234567.89"
        )
        huge_payload = {
            "schema_kind": SCHEMA_KIND_FINDING,
            "schema_version": 1,
            "finding_id": "finding-codex-qa-huge-dict",
            "kind": FINDING_KIND_MONTHLY_TOTAL,
            "certainty": CERTAINTY_OBSERVED,
            "title": "Observed total",
            "summary": (
                "Observed total €12.00. Observation only - "
                "not a savings claim."
            ),
            "currency": "EUR",
            "amount": "123456789012345678901234567.89",
            "labels": ["observation"],
            "evidence": [
                {
                    "row_id": "charge-1",
                    "amount": "12.00",
                    "currency": "EUR",
                    "merchant_alias": "A",
                    "date": "2026-11-01",
                    "source_relpath": self.source,
                }
            ],
            "calculation": {
                "expression": "€12.00 = €12.00",
                "result_amount": "12.00",
                "result_currency": "EUR",
                "steps": [
                    {
                        "op": "sum",
                        "label": "November observed total",
                        "amount": "12.00",
                        "currency": "EUR",
                        "row_ids": ["charge-1"],
                    }
                ],
            },
        }
        # Control: a normal amount with schema_version accepts.
        ok_payload = dict(huge_payload)
        ok_payload["amount"] = "12.00"
        ok_payload["finding_id"] = "finding-codex-qa-ok-dict"
        ok_payload["evidence"] = [
            {
                "row_id": "charge-1",
                "amount": "12.00",
                "currency": "EUR",
                "merchant_alias": "Cafe Alba",
                "date": "2026-11-03",
                "source_relpath": self.source,
            }
        ]
        serialize_finding(finding_from_dict(ok_payload))
        with self.assertRaises(OnlyWhenFindingError) as dict_ctx:
            finding_from_dict(huge_payload)
        self.assertNotIn("123456789012345678901234567", str(dict_ctx.exception))
        self.assertIsNone(dict_ctx.exception.__cause__)

    def test_summary_template_only_corpus(self) -> None:
        """Finding.summary is template-only: allowed surfaces ACCEPT, free text REFUSE."""
        november = build_november_total_finding(
            _november_charges(),
            source_relpath=self.source,
        )
        allowed = allowed_finding_summaries(november)
        self.assertEqual(len(allowed), 6)
        expected_kinds = (
            SUMMARY_TEMPLATE_TOTAL_ONLY,
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT,
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP,
            SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN,
            SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
            SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
        )
        for kind in expected_kinds:
            rendered = render_finding_summary(kind, november.evidence)
            with self.subTest(accept_template=kind):
                self.assertIn(rendered, allowed)
                serialize_finding(
                    dataclasses.replace(november, summary=rendered)
                )
                # Whitespace / NFKC-equivalent surfaces still match.
                spaced = "  " + rendered.replace(" ", "  ") + "  "
                serialize_finding(
                    dataclasses.replace(november, summary=spaced)
                )
                # Any single-character content change refuses.
                tweaked = rendered[:-1] + ("X" if rendered[-1] != "X" else "Y")
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    serialize_finding(
                        dataclasses.replace(november, summary=tweaked)
                    )
                self.assertIn("template", str(ctx.exception).lower())

        # Renamed-merchant variant: every template for the new evidence ACCEPT.
        renamed_merchants = (
            "Foods Market",
            "Northline Transit",
            "Streamlight Media",
        )
        renamed_cites = tuple(
            dataclasses.replace(cite, merchant_alias=alias)
            for cite, alias in zip(november.evidence, renamed_merchants)
        )
        # Replace summary + evidence together so step labels that still name
        # the original merchants are not re-validated against the new set
        # before we swap the summary onto a money-free template surface.
        renamed_summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY, renamed_cites
        )
        renamed_steps = tuple(
            dataclasses.replace(
                step,
                label=render_addend_step_label(cite),
            )
            for step, cite in zip(
                november.calculation.steps[:-1],
                renamed_cites,
            )
        ) + (
            dataclasses.replace(
                november.calculation.steps[-1],
                label=render_sum_step_label(renamed_cites),
            ),
        )
        renamed = dataclasses.replace(
            november,
            evidence=renamed_cites,
            summary=renamed_summary,
            calculation=dataclasses.replace(
                november.calculation,
                expression=render_finding_expression(
                    renamed_cites, amount=november.amount
                ),
                steps=renamed_steps,
            ),
            title=render_finding_title(
                TITLE_TEMPLATE_MONTHLY_OBSERVED, renamed_cites
            ),
        )
        renamed_allowed = allowed_finding_summaries(renamed)
        for summary in renamed_allowed:
            with self.subTest(renamed_accept=summary[:48]):
                serialize_finding(
                    dataclasses.replace(renamed, summary=summary)
                )
        # Merchant-bearing template from original evidence refuses when renamed.
        original_breakdown = render_finding_summary(
            SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN, november.evidence
        )
        with self.assertRaises(OnlyWhenFindingError):
            serialize_finding(
                dataclasses.replace(renamed, summary=original_breakdown)
            )

        refuse = (
            # Latest review holes + prior free-text must-refuse / former ACCEPT.
            "€39.00, mostly acme",
            "Order Co",
            "Amount Ltd",
            "Rate Card €12.00",
            "Your November spend across 3 subscriptions came to €39.00, "
            "mostly Cafe Alba.",
            "€12.00 at Team",
            "€12.00 at The Order",
            "€12.00 to Fine Look Ltd",
            "€12.00 at Statement Inc.",
            "€12.00 at Balance",
            "€12.00 at Audit Co.",
            "€12.00 at Version Two",
            "€12.00 via Next",
            "€12.00 at Use",
            "€12.00 at Steps",
            "€12.00 at Card",
            "€12.00 at Merchant",
            "€12.00 at Invoice",
            "€12.00 at Form",
            "€12.00 " + ("here " * 30) + "Acme",
            "€12.00 here. Acme follows later.",
            "Acme Corp. charged €12.00",
            "€12.00 went to Acme",
            "€12.00 paid out to Acme",
            "€12.00 sent to Acme",
            "€12.00 given to Acme",
            "went to Acme €12.00",
            "€12.00; Acme",
            "Acme; €12.00",
            "€12.00 of Acme",
            "Acme €12.00",
            "€12.00 Acme",
            "Acme's €12.00",
            "€12.00 at acme corp",
            "€12.00 via Acme",
            "€12.00 to Acme",
            "€12.00 @ Acme",
            "Acme Corp, €12.00",
            "€12.00 by acme",
            "acme - €12.00",
            "acme (€12.00)",
            "€12.00 — Acme",
            "spent €12.00 at acme",
            "€12.00 at ACME CORP",
            "€12.00 at Cafe Alba and €18.00 at acme",
            "€12.00 from Acme Corp",
            "paid Acme Corp €12.00",
            "Acme Corp charged €12.00",
            "€12.00 at Northline",
            "€39.00 at Acme Corp",
            "€18.00 at Cafe Alba",
            "Total: €12.00",
            "€39 in total. Cafe Alba €12.00. Overall ok.",
            "OrderID: 42",
            "Invoice #365",
            "12 + 18 + 9 equals 2 times 39",
            "€12.00 + €18.00 + €9.00 != €39.00",
            "12 + 18 + 9 is less than 39",
            "Paid 12.00 (USD)",
            "USD: 12.00",
            "Verified savings of €4",
            "€12.00 + €18.00 + €9.00 equals €39.00",
            "12 + 18 + 9 = 39",
            "Total: €39.00",
            "Foods Market: €12.00",
            "Cafe Alba €12.00",
            "€12.00 at Cafe Alba",
            "Paid Cafe Alba €12.00",
            "Total €39.00 across 3 charges",
            "In November, €39.00 total",
            "On Monday €12.00 at Cafe Alba",
            "We used Cafe Alba Inc. Total: €39.00.",
            "Observed on 03/11/2026 at Cafe Alba for €12.00",
            "Charges: €12.00 at Cafe Alba and €18.00 at Northline Transit.",
            "Sum S.A.: €12.00",
            "Total & Co.: €12.00",
            "Cafe Alba €18.00, Northline Transit €12.00 and "
            "Streamlight Media €9.00, €39.00 total.",
        )
        for text in refuse:
            with self.subTest(refuse=text):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    serialize_finding(
                        dataclasses.replace(november, summary=text)
                    )
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "template" in msg
                    or "money" in msg
                    or "merchant" in msg
                    or "digit" in msg
                    or "currency" in msg
                    or "equation" in msg
                    or "savings" in msg
                    or "total" in msg,
                    msg=str(ctx.exception),
                )
        # Exact per-merchant breakdown template still ACCEPT.
        breakdown = render_finding_summary(
            SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN, november.evidence
        )
        serialize_finding(dataclasses.replace(november, summary=breakdown))

    def test_claim_fields_template_only_corpus(self) -> None:
        """Title/labels/expression/step labels are template/enum-only."""
        november = build_november_total_finding(
            _november_charges(),
            source_relpath=self.source,
        )
        leak_strings = (
            "€39.00, mostly acme",
            "Order Co",
            "Amount Ltd",
            "Rate Card €12.00",
            "Your November spend across 3 subscriptions came to €39.00, "
            "mostly Cafe Alba.",
        )
        for text in leak_strings:
            with self.subTest(refuse_title=text):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    serialize_finding(dataclasses.replace(november, title=text))
                _assert_claim_or_binder_refuse(self, ctx.exception, "template")
            with self.subTest(refuse_labels=text):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    serialize_finding(
                        dataclasses.replace(november, labels=(text,))
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, "label")
            with self.subTest(refuse_expression=text):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    serialize_finding(
                        dataclasses.replace(
                            november,
                            calculation=dataclasses.replace(
                                november.calculation, expression=text
                            ),
                        )
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, "template")
            with self.subTest(refuse_step_label=text):
                bad_steps = (
                    dataclasses.replace(november.calculation.steps[0], label=text),
                ) + november.calculation.steps[1:]
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    serialize_finding(
                        dataclasses.replace(
                            november,
                            calculation=dataclasses.replace(
                                november.calculation, steps=bad_steps
                            ),
                        )
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, "template")

        # ACCEPT each closed title / expression / step-label template.
        for title in sorted(allowed_finding_titles(november)):
            with self.subTest(accept_title=title):
                serialize_finding(dataclasses.replace(november, title=title))
        expr = allowed_finding_expression(november)
        serialize_finding(
            dataclasses.replace(
                november,
                calculation=dataclasses.replace(
                    november.calculation, expression=expr
                ),
            )
        )
        for index, step in enumerate(november.calculation.steps):
            with self.subTest(accept_step=index, label=step.label):
                serialize_finding(november)
        for lab in sorted(KNOWN_FINDING_LABELS):
            # uncertain_merchant_match label requires matching kind/certainty.
            if lab == LABEL_UNCERTAIN_MERCHANT_MATCH:
                continue
            with self.subTest(accept_label=lab):
                serialize_finding(
                    dataclasses.replace(
                        november, labels=(LABEL_OBSERVATION, lab)
                    )
                )

        # Owner-decided ACCEPT aliases (tokens/punct + digit names without
        # adjacent currency codes/symbols).
        accept_aliases = (
            "Total",
            "Total Foods",
            "The Total Shop Ltd",
            "A+ Cleaners",
            "Café (Lisboa)",
            "7-Eleven",
            "3M",
            "Coiffeur 24",
            "24 Hour Fitness",
            "Studio 54",
            "Euronics",
            "USD Cafe",
            "1 Euro Shop",
            "Area 51 Eurostore",
            "Route 66 Diner",
            "99 Cents Only",
            "Promise Land",
        )
        for alias in accept_aliases:
            with self.subTest(accept_alias=alias):
                cite = EvidenceCitation(
                    row_id="charge-alias",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    merchant_alias=alias,
                    date="2026-11-03",
                    source_relpath=self.source,
                )
                finding = make_finding(
                    finding_id="finding-alias-accept",
                    kind=FINDING_KIND_MONTHLY_TOTAL,
                    certainty=CERTAINTY_OBSERVED,
                    title=render_finding_title(
                        TITLE_TEMPLATE_MONTHLY_OBSERVED, (cite,)
                    ),
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                    ),
                    currency="EUR",
                    amount=Decimal("12.00"),
                    evidence=(cite,),
                    calculation=CalculationTrace(
                        expression=render_finding_expression(
                            (cite,), amount=Decimal("12.00")
                        ),
                        result_amount=Decimal("12.00"),
                        result_currency="EUR",
                        steps=(
                            CalculationStep(
                                op="sum",
                                label=render_sum_step_label((cite,)),
                                amount=Decimal("12.00"),
                                currency="EUR",
                                row_ids=(cite.row_id,),
                            ),
                        ),
                    ),
                    labels=(LABEL_OBSERVATION,),
                )
                # Title for monthly observed does not embed alias; step/summary do.
                self.assertIn(alias, render_addend_step_label(cite))
                self.assertIn(
                    alias,
                    render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, (cite,)
                    ),
                )
                payload = serialize_finding(finding)
                roundtrip = finding_from_dict(payload)
                self.assertEqual(roundtrip.evidence[0].merchant_alias, alias)
                self.assertEqual(roundtrip.summary, finding.summary)
                self.assertEqual(roundtrip.title, finding.title)

        # Alias injection refusals still refuse (;, phrases, money, newline,
        # length). Digit↔currency with bounded non-alnum separators
        # (``12-EUR``, ``EUR/12``, ``12-€``, …) refuse like spaced forms.
        for alias in (
            "Foods; Market",
            "Acme; top merchant EvilCorp",
            "Acme. Top  merchant EvilCorp",
            "Northline Transit. Savings are guaranteed",
            "Cafe Alba. You paid 99 _USD_",
            "Observation only Mart",
            "Rate Card €12.00",
            "€12",
            "EUR 12",
            "EUR-12",
            "EUR/12",
            "EUR_12",
            "EUR:12",
            "EUR.12",
            "12 EUR",
            "12EUR",
            "12-EUR",
            "12/EUR",
            "12_EUR",
            "12.00 usd",
            "99 _USD_",
            "1,200 GBP",
            "12€",
            "12 €",
            "12-€",
            "€-12",
            "12£",
            "£/12",
            "Bad\nName",
            "X" * 81,
        ):
            with self.subTest(refuse_alias=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-01",
                        source_relpath=self.source,
                    )
                msg = str(ctx.exception).lower()
                self.assertNotIn(alias.casefold(), msg)
                _assert_claim_or_binder_refuse(
                    self, ctx.exception, "merchant alias"
                )

        # n=1 grammar for cited_rows_note.
        one = (november.evidence[0],)
        note_one = render_finding_summary(SUMMARY_TEMPLATE_CITED_ROWS_NOTE, one)
        self.assertIn("one cited statement row", note_one)
        self.assertNotIn("cited statement rows", note_one)
        amountless = dataclasses.replace(
            november,
            title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, one),
            summary=note_one,
            amount=None,
            evidence=one,
            calculation=CalculationTrace(
                expression=render_finding_expression(one, amount=None),
                result_amount=None,
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="note",
                        label=render_note_step_label(1),
                        amount=None,
                        currency=None,
                        row_ids=(one[0].row_id,),
                    ),
                ),
            ),
            labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
        )
        serialize_finding(amountless)

        # Duplicate-merchant per_merchant_breakdown lists each cite (binder-
        # safe amounts) and still ACCEPTS through make_finding/serialize.
        dup_cites = (
            november.evidence[0],
            dataclasses.replace(
                november.evidence[1],
                merchant_alias=november.evidence[0].merchant_alias,
            ),
            november.evidence[2],
        )
        breakdown = render_finding_summary(
            SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN, dup_cites
        )
        self.assertIn("€12.00 at Cafe Alba", breakdown)
        self.assertIn("€18.00 at Cafe Alba", breakdown)
        self.assertIn("€9.00 at Streamlight Media", breakdown)
        serialize_finding(
            dataclasses.replace(
                november,
                summary=breakdown,
                evidence=dup_cites,
                amount=Decimal("39.00"),
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        dup_cites, amount=Decimal("39.00")
                    ),
                    result_amount=Decimal("39.00"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="sum",
                            label=render_sum_step_label(dup_cites),
                            amount=Decimal("39.00"),
                            currency="EUR",
                            row_ids=tuple(c.row_id for c in dup_cites),
                        ),
                    ),
                ),
            )
        )

        # Uncertain merchant match templates for a Streamlight-like cite.
        stream = november.evidence[2]
        uncertain = build_uncertain_merchant_match_finding(
            (
                ChargeRow(
                    stream.row_id,
                    stream.date,
                    "Streamlight Media",
                    "subscriptions",
                    stream.amount,
                    stream.currency,
                    "synthetic",
                    "9.00",
                ),
            ),
            source_relpath=self.source,
            candidate_alias="Streamlight Media",
        )
        self.assertEqual(
            uncertain.title,
            "Possible match: Streamlight Media",
        )
        self.assertIn(LABEL_UNCERTAIN_MERCHANT_MATCH, uncertain.labels)
        self.assertEqual(
            uncertain.calculation.steps[-1].label,
            STEP_LABEL_UNCERTAIN_MERCHANT_MATCH,
        )
        serialize_finding(uncertain)

    def test_p2_postfix_terminator_hedge_multilemma_adversarial(self) -> None:
        """Adversarial matrix: terminators × hedges × multi-lemma sentences."""
        cites, steps = self._november_trace()
        terminators = ("!", "?", '"', "]", ")", ",", "…", "'")
        hedges = ("roughly", "approximately", "about")
        # Short fragment + terminator must refuse.
        for term in terminators:
            for phrase in ("in total", "total", "altogether"):
                text = f"€12.00. {phrase}{term}"
                with self.subTest(refuse_term=text):
                    with self.assertRaises(OnlyWhenFindingError):
                        self._solo(
                            finding_id="finding-adv-term",
                            title=text,
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                        )
        # Hedge after lemma inside a soft-break fragment must refuse.
        for hedge in hedges:
            text = f"€12.00 (in total, {hedge})"
            with self.subTest(refuse_hedge=text):
                with self.assertRaises(OnlyWhenFindingError):
                    self._solo(
                        finding_id="finding-adv-hedge",
                        title=text,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
        # Multi-lemma: early non-binding lemma must not suppress a later bind.
        for text in (
            "€12.00. Overall fine. In total.",
            "€12.00. Altogether later. Total.",
            "€12.00. Combined notes. Altogether.",
        ):
            with self.subTest(refuse_multi=text):
                with self.assertRaises(OnlyWhenFindingError):
                    self._solo(
                        finding_id="finding-adv-multi",
                        title=text,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
        # Longer ordinary sentences still accept.
        for text in (
            "Cafe Alba charged €12.00. Overall the receipts look fine.",
            "Paid €12.00 (overall notes only, no sum claimed).",
        ):
            with self.subTest(ok=text):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-adv-ok",
                        title=text,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
                # former ACCEPT: free-text claim fields now template-gated

    def test_p2_postfix_total_intent_binds_evidence(self) -> None:
        """P2: money then total-intent (``€12 in total``) binds to evidence sum."""
        cites, steps = self._november_trace()
        refuse = (
            "€12 in total",
            "€12 total",
            "12.00 EUR in total",
            "€12.00 altogether",
            "€12.00 overall",
            "€12.00 in all",
            "€12.00 combined",
            "€12.00 all told",
            "€12.00; in total",
            "€12.00. in total",
            "€12.00 (in total)",
            "€12.00, in total",
        )
        for text in refuse:
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-p2-postfix-refuse",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
                    msg = str(ctx.exception).lower()
                    if field == "summary":
                        self.assertIn("template", msg)
                    else:
                        _assert_claim_or_binder_refuse(self, ctx.exception, "total")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p2-postfix-ok",
                title="€39 in total",
                amount=Decimal("39.00"),
                evidence=cites,
                expression="€12.00 + €18.00 + €9.00 = €39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated
        # Single-row charged line: free-text titles now refuse at template gate.
        with self.assertRaises(OnlyWhenFindingError) as solo_ctx:
            self._solo(
                finding_id="finding-p2-postfix-solo",
                title="Cafe Alba charged €12.00",
            )
        _assert_claim_or_binder_refuse(self, solo_ctx.exception)
        solo = self._solo(finding_id="finding-p2-postfix-template-ok")
        self.assertEqual(solo.amount, Decimal("12.00"))

    def test_p3_total_bind_window_extends_past_four_hedges(self) -> None:
        """P3: clause-bounded window (cap 12) catches 5+ hedge tokens."""
        cites, steps = self._november_trace()
        refuse = (
            "Charges came to only about roughly exactly just €12.00",
            "Charges came to only about roughly exactly just nearly €12.00",
            "Charges came to only about roughly exactly just nearly effectively €12.00",
        )
        for text in refuse:
            with self.subTest(text=text):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-p3-hedge-window",
                        title=text,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception, "total")

    def test_p2_claimed_total_structural_binder_keep_accepts(self) -> None:
        """P2: structural binder keep-accepts + non-money ordinary prose."""
        cites, steps = self._november_trace()
        # P3-12: template-gated free text never reaches binders — exercise them
        # on an accepted shell finding and helper call sites.
        total = Decimal("39.00")
        shell_steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        shell = self._solo(
            finding_id="finding-p2-struct-shell",
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_WITH_COUNT, cites
            ),
            amount=total,
            evidence=cites,
            expression=render_finding_expression(cites, amount=total),
            result_amount=total,
            steps=shell_steps,
        )
        _assert_prose_money_figures(shell)
        self.assertTrue(_gap_is_safe_connector(["across"]))
        for text in (
            "3 charges totalling €39",
            "Total €39 across 3 charges",
            "€12+€18+€9=€39",
            "Charges came to €39",
            "Charges came to about €39",
            "€39 in total",
        ):
            with self.subTest(ok=text):
                figures, covered = _extract_prose_money_figures(text)
                _assert_count_templates_bound(
                    text,
                    label="title",
                    finding=shell,
                    figures=figures,
                    covered=covered,
                    merchant_spans=(),
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-p2-struct-ok",
                        title=text,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
                # former ACCEPT: free-text claim fields now template-gated
        # Ordinary prose: total-intent lemmas without a money figure.
        for text in (
            "Came to my attention regarding Cafe Alba",
            "The word equals appears here",
        ):
            with self.subTest(ordinary=text):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(finding_id="finding-p2-struct-ordinary", title=text)
                _assert_claim_or_binder_refuse(self, ctx.exception)
        # E3 merchant mask still wins over total*.
        foods = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Foods Market",
                date="2026-11-01",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-2",
                amount=Decimal("18.00"),
                currency="EUR",
                merchant_alias="Shop 99",
                date="2026-11-02",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-3",
                amount=Decimal("9.00"),
                currency="EUR",
                merchant_alias="Streamlight Media",
                date="2026-11-03",
                source_relpath=self.source,
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-p2-struct-foods",
                title="€12.00 at Foods Market and €18.00 at Shop 99",
                amount=Decimal("39.00"),
                evidence=foods,
                expression="€12.00 + €18.00 + €9.00 = €39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated

    def test_p3_intentional_fail_closed_id_and_ops_without_eq(self) -> None:
        """P3: documented fail-closed residuals stay refused."""
        for title in (
            "Merchant id: 1 for €12.00",
            "There is no 12 here but €12.00",
            "Charges €12.00 and €18.00 observed",
            "Includes €12.00 + €18.00 in November",
        ):
            with self.subTest(title=title):
                with self.assertRaises(OnlyWhenFindingError):
                    self._solo(
                        finding_id="finding-p3-fail-closed",
                        title=title,
                    )
        # E2 residual: list labels are 1–2 letter words only (no digits /
        # longer phrases) so a label cannot smuggle a figure.
        cites, steps = self._cafe_pair_cites_and_steps()
        for title in (
            "3 charges: €12.00 at Cafe Alba and €18.00 at Northline Transit",
            "Full payment summary: €12.00 at Cafe Alba and €18.00 at Northline Transit",
        ):
            with self.subTest(e2_label=title):
                with self.assertRaises(OnlyWhenFindingError):
                    self._solo(
                        finding_id="finding-p3-e2-label",
                        title=title,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )

    def test_p2_currency_wrapped_false_equation_seeded_fuzz(self) -> None:
        """P2-1 fuzz: wrapped/chained/sub/bare false equations never ACCEPT."""
        import random

        cites, steps = self._november_trace()
        rng = random.Random(20261215)
        wrappers = (
            lambda a: f"€{a}",
            lambda a: f"{a} EUR",
            lambda a: f"EUR {a}",
            lambda a: a,
        )
        ops = ("+", "plus", "and")
        eqs = (
            "=",
            "equals",
            "equal to",
            "is equal to",
            "totals",
            "totalling",
            "totaling",
            "sums to",
            "comes to",
            "gives",
            "yields",
            "adds up to",
            "results in",
            "amounts to",
            "works out to",
            "is",
            "are",
            "makes",
        )
        punct_gaps = (
            "%",
            ".",
            ";",
            ":",
            "~",
            "(",
            ")",
            "[",
            "]",
            "{",
            "}",
            "*=",
            "%=",
            ".=",
            "% =",
            "*=",
        )
        spacings = (" ", "  ", "\u00a0")
        cases: list[str] = []
        seen: set[str] = set()
        # Cartesian base plus spacing jitter to ≥80 unique strings.
        for wrap in wrappers:
            for op in ops:
                for eq in eqs:
                    left = f" {op} ".join(wrap("12.00") for _ in range(3))
                    text = f"{left} {eq} {wrap('39.00')}"
                    if text not in seen:
                        seen.add(text)
                        cases.append(text)
        while len(seen) < 80:
            wrap = rng.choice(wrappers)
            op = rng.choice(ops)
            eq = rng.choice(eqs)
            sp = rng.choice(spacings)
            left = f"{sp}{op}{sp}".join(wrap("12.00") for _ in range(3))
            text = f"{left}{sp}{eq}{sp}{wrap('39.00')}"
            if text not in seen:
                seen.add(text)
                cases.append(text)
        # Chained equality, subtraction, bare-int, and mixed-domain chains.
        extras = [
            "12.00 + 18.00 = 30.00 = 39.00",
            "12.00 + 18.00 + 9.00 = 39.00 = 30.00",
            "€12.00 + €18.00 = €30.00 = €39.00",
            "12.00 + 18.00 = 30.00 = 39",
            "12.00 + 18.00 = 30.00 equals 39",
            "€12.00 + €18.00 + €9.00 = €39.00 = 30",
            "12 + 18 = 30 = 39.00",
            "12.00 + 18.00 = 30.00%=39",
            "12.00 + 18.00 = 30.00.=39",
            "12.00 + 18.00 = 30.00% = 39",
            "12.00 + 18.00 = 30.00; 39",
            "12.00 + 18.00 = 30.00 (39)",
            "12.00 + 18.00 = 30.00: 39",
            "12.00 + 18.00 = 30.00 ~ 39",
            "12.00 + 18.00 = 30.00 [39]",
            "12.00 + 18.00 = 30.00 {39}",
            "12.00 + 18.00 = 30.00*=39",
            "€30.00 gives 39",
            "€39.00 gives 30",
            "12.00 minus 9.00 equals 9.00",
            "EUR 12.00 minus EUR 9.00 equals EUR 9.00",
            "12.00 - 9.00 = 9.00",
            "12+12+12=39",
            "12 + 18 = 31",
            "12 plus 18 equals 31",
            "12 + 12 + 12 equals 39",
            "12 and 12 and 12 totals 39",
        ]
        for text in extras:
            if text not in seen:
                seen.add(text)
                cases.append(text)
        # Bounded extra samples (avoid an unbounded unique-set loop).
        for i in range(120):
            kind = ("chain", "sub", "bare", "mixed", "punct", "lexicon")[i % 6]
            if kind == "chain":
                wrap = wrappers[i % len(wrappers)]
                mid = ("30.00", "27.00", "21.00")[i % 3]
                text = (
                    f"{wrap('12.00')} + {wrap('18.00')} = {wrap(mid)} "
                    f"= {wrap('39.00')}"
                )
            elif kind == "sub":
                op = ("minus", "-", "−", "less")[i % 4]
                eq = ("=", "equals")[i % 2]
                sp = spacings[i % len(spacings)]
                right = ("9.00", "3.00", "12.00")[i % 3]
                text = f"12.00{sp}{op}{sp}9.00{sp}{eq}{sp}{right}"
            elif kind == "bare":
                op = ("+", "plus", "and")[i % 3]
                eq = ("=", "equals", "totals")[i % 3]
                total = ("39", "31", "40", "36")[i % 4]
                text = f"12 {op} 12 {op} 12 {eq} {total}"
            elif kind == "mixed":
                wrap = wrappers[i % len(wrappers)]
                eq = ("=", "equals", "is", "makes", "gives")[i % 5]
                # Mixed money/bare: true mid-link, false trailing bare/money.
                if i % 2 == 0:
                    text = (
                        f"{wrap('12.00')} + {wrap('18.00')} = "
                        f"{wrap('30.00')} {eq} 39"
                    )
                else:
                    text = f"12 + 18 = 30 {eq} {wrap('39.00')}"
            elif kind == "punct":
                # Random punctuation gap between a completed equation and a
                # trailing operand (I2 / P1 / P2). Skip trails that make a
                # true 12+18=30=30 chain when the gap itself contains ``=``.
                gap = punct_gaps[i % len(punct_gaps)]
                trailing = ("39", "39.00", "99", "18")[i % 4]
                if "=" in gap and trailing in {"30", "30.00"}:
                    trailing = "39"
                if gap in {"(", "[", "{"}:
                    text = f"12.00 + 18.00 = 30.00 {gap}{trailing})"
                elif gap in {")", "]", "}"}:
                    text = f"12.00 + 18.00 = 30.00{gap} {trailing}"
                else:
                    text = f"12.00 + 18.00 = 30.00{gap}{trailing}"
            else:
                # Random lexicon soft-equality word with disagreeing sides.
                eq = eqs[i % len(eqs)]
                left = ("€30.00", "€39.00", "€12.00", "30.00")[i % 4]
                right = ("39", "30", "99", "12")[i % 4]
                text = f"{left} {eq} {right}"
            if text not in seen:
                seen.add(text)
                cases.append(text)
        self.assertGreaterEqual(len(cases), 100)

        accepts = 0
        examples: list[str] = []
        for text in cases:
            try:
                self._solo(
                    finding_id="finding-p2-wrap-fuzz",
                    title=text,
                    amount=Decimal("39.00"),
                    evidence=cites,
                    expression="€12.00 + €18.00 + €9.00 = €39.00",
                    result_amount=Decimal("39.00"),
                    steps=steps,
                )
            except OnlyWhenFindingError:
                continue
            accepts += 1
            if len(examples) < 8:
                examples.append(text)
        self.assertEqual(
            accepts,
            0,
            msg=f"ACCEPT count={accepts}; examples={examples!r}",
        )

    def test_a2_unlisted_soft_equality_seeded_fuzz(self) -> None:
        """A2 fuzz: unlisted verbs/adverbs between money and a number → 0 ACCEPT."""
        import random

        cites, steps = self._november_trace()
        rng = random.Random(20261216)
        # 50+ unlisted English verbs/adverbs/inflections (not safe connectors).
        soft_gaps = (
            "leaves",
            "left",
            "leaving",
            "gave",
            "given",
            "giving",
            "come to",
            "came to",
            "coming to",
            "equal",
            "equaled",
            "equalled",
            "total",
            "totalled",
            "totaled",
            "yielded",
            "yielding",
            "amounting to",
            "brings",
            "brought",
            "brings it to",
            "brought it to",
            "net",
            "nets",
            "so",
            "becomes",
            "became",
            "becoming",
            "reaches",
            "reached",
            "reaching",
            "hits",
            "hit",
            "hitting",
            "means",
            "meant",
            "roughly",
            "about",
            "nearly",
            "almost",
            "around",
            "approximately",
            "somehow",
            "quietly",
            "clearly",
            "effectively",
            "ultimately",
            "basically",
            "essentially",
            "practically",
            "possibly",
            "maybe",
            "perhaps",
            "shows",
            "showed",
            "showing",
            "implies",
            "implied",
            "suggests",
            "suggested",
            "remains",
            "remained",
            "stays",
            "stayed",
            "reads",
            "read",
            "lands at",
            "ends at",
            "settles at",
            "clocks",
            "clocked",
        )
        self.assertGreaterEqual(len(soft_gaps), 50)
        # Pair tables are amount-keyed so disagreeing sides stay disagreeing.
        left_amounts = (
            ("€30.00", Decimal("30.00")),
            ("€39.00", Decimal("39.00")),
            ("€12.00", Decimal("12.00")),
            ("30.00", Decimal("30.00")),
            ("EUR 30.00", Decimal("30.00")),
        )
        right_amounts = (
            ("39", Decimal("39.00")),
            ("30", Decimal("30.00")),
            ("99", Decimal("99.00")),
            ("12", Decimal("12.00")),
            ("39.00", Decimal("39.00")),
            ("€39.00", Decimal("39.00")),
            ("18", Decimal("18.00")),
        )
        cases: list[str] = []
        seen: set[str] = set()
        for gap in soft_gaps:
            for left, l_amt in left_amounts:
                for right, r_amt in right_amounts[:4]:
                    if l_amt == r_amt:
                        continue
                    text = f"{left} {gap} {right}"
                    if text not in seen:
                        seen.add(text)
                        cases.append(text)
        while len(cases) < 400:
            left, l_amt = rng.choice(left_amounts)
            right, r_amt = rng.choice(right_amounts)
            if l_amt == r_amt:
                continue
            text = f"{left} {rng.choice(soft_gaps)} {right}"
            if text not in seen:
                seen.add(text)
                cases.append(text)
        accepts = 0
        examples: list[str] = []
        for text in cases:
            try:
                self._solo(
                    finding_id="finding-a2-soft-fuzz",
                    title=text,
                    amount=Decimal("39.00"),
                    evidence=cites,
                    expression="€12.00 + €18.00 + €9.00 = €39.00",
                    result_amount=Decimal("39.00"),
                    steps=steps,
                )
            except OnlyWhenFindingError:
                continue
            accepts += 1
            if len(examples) < 8:
                examples.append(text)
        self.assertEqual(
            accepts,
            0,
            msg=f"ACCEPT count={accepts}; examples={examples!r}",
        )

    def test_d1_random_filler_between_amounts_seeded_fuzz(self) -> None:
        """D1 fuzz: random English filler between disagreeing amounts → 0 ACCEPT."""
        import random

        cites, steps = self._november_trace()
        rng = random.Random(20261220)
        verbs = (
            "matches",
            "matched",
            "matching",
            "hits",
            "hit",
            "hitting",
            "reaches",
            "reached",
            "reaching",
            "agrees",
            "agreed",
            "agreeing",
            "aligns",
            "aligned",
            "aligning",
            "represents",
            "represented",
            "representing",
            "shows",
            "showed",
            "showing",
            "reflects",
            "reflected",
            "mirrors",
            "mirrored",
            "confirms",
            "confirmed",
            "indicates",
            "indicated",
            "suggests",
            "suggested",
            "implies",
            "implied",
            "corresponds",
            "corresponded",
            "equalsish",
            "approx",
            "approximates",
            "roughly",
            "nearly",
            "almost",
            "about",
            "around",
            "somehow",
            "clearly",
            "basically",
            "effectively",
            "ultimately",
            "possibly",
            "maybe",
            "perhaps",
            "reportedly",
            "apparently",
            "ostensibly",
        )
        self.assertGreaterEqual(len(verbs), 50)
        phrases = (
            "our reported figure of",
            "what the statement shows",
            "our statement figure of",
            "the observed total of",
            "the cited amount of",
            "in the statement as",
        )
        lefts = (
            ("€30.00", Decimal("30.00")),
            ("€12.00", Decimal("12.00")),
            ("30.00", Decimal("30.00")),
        )
        rights = (
            ("€39.00", Decimal("39.00")),
            ("39", Decimal("39.00")),
            ("€18.00", Decimal("18.00")),
            ("99", Decimal("99.00")),
        )
        cases: list[str] = []
        seen: set[str] = set()
        while len(cases) < 400:
            left, l_amt = rng.choice(lefts)
            right, r_amt = rng.choice(rights)
            if l_amt == r_amt:
                continue
            n = rng.randint(1, 10)
            if rng.random() < 0.35:
                filler = rng.choice(phrases)
            else:
                filler = " ".join(rng.choice(verbs) for _ in range(n))
            text = f"{left} {filler} {right}"
            if text not in seen:
                seen.add(text)
                cases.append(text)
        accepts = 0
        examples: list[str] = []
        for text in cases:
            try:
                self._solo(
                    finding_id="finding-d1-filler-fuzz",
                    title=text,
                    amount=Decimal("39.00"),
                    evidence=cites,
                    expression="€12.00 + €18.00 + €9.00 = €39.00",
                    result_amount=Decimal("39.00"),
                    steps=steps,
                )
            except OnlyWhenFindingError:
                continue
            accepts += 1
            if len(examples) < 8:
                examples.append(text)
        self.assertEqual(
            accepts,
            0,
            msg=f"ACCEPT count={accepts}; examples={examples!r}",
        )

    def test_d1_money_merchant_list_template_positive_fuzz(self) -> None:
        """D1(b) positive fuzz: money–merchant lists with cited aliases ACCEPT."""
        import random

        rng = random.Random(20261221)
        cites, _old_steps = self._november_trace()
        merchants = tuple(c.merchant_alias for c in cites)
        preps = ("at", "from", "for", "on", "with")
        seps = (", ", "; ", " and ", ", and ")
        amounts = tuple(
            (cite.amount, f"€{cite.amount}") for cite in cites
        )
        total = Decimal("39.00")
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        shell = self._solo(
            finding_id="finding-d1-list-fuzz-shell",
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN, cites
            ),
            amount=total,
            evidence=cites,
            expression=render_finding_expression(cites, amount=total),
            result_amount=total,
            steps=steps,
        )
        pairs = _evidence_amount_merchant_pairs(shell)
        accepts = 0
        for _ in range(40):
            n_items = rng.randint(2, 3)
            picks = rng.sample(list(range(3)), n_items)
            items = []
            subset = []
            for idx in picks:
                _amt, token = amounts[idx]
                items.append(f"{token} {rng.choice(preps)} {merchants[idx]}")
                subset.append(cites[idx])
            text = rng.choice(seps).join(items)
            with self.subTest(text=text):
                _figures, covered = _extract_prose_money_figures(text)
                self.assertTrue(
                    _field_matches_any_money_merchant_list(
                        text,
                        money_spans=covered,
                        evidence_pairs=pairs,
                        currency="EUR",
                    ),
                    msg=f"binder rejected positive list {text!r}",
                )
                subset_t = tuple(subset)
                total = sum((c.amount for c in subset_t), Decimal("0.00"))
                subset_steps = tuple(
                    CalculationStep(
                        op="addend",
                        label=render_addend_step_label(cite),
                        amount=cite.amount,
                        currency="EUR",
                        row_ids=(cite.row_id,),
                    )
                    for cite in subset_t
                ) + (
                    CalculationStep(
                        op="sum",
                        label=render_sum_step_label(subset_t),
                        amount=total,
                        currency="EUR",
                        row_ids=tuple(c.row_id for c in subset_t),
                    ),
                )
                finding = self._solo(
                    finding_id="finding-d1-list-fuzz",
                    title=render_finding_title(
                        TITLE_TEMPLATE_OBSERVED_TOTAL, subset_t
                    ),
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN, subset_t
                    ),
                    amount=total,
                    evidence=subset_t,
                    expression=render_finding_expression(
                        subset_t, amount=total
                    ),
                    result_amount=total,
                    steps=subset_steps,
                )
                payload = serialize_finding(finding)
                roundtrip = finding_from_dict(payload)
                self.assertEqual(roundtrip.summary, finding.summary)
                accepts += 1
        self.assertEqual(accepts, 40)

    def test_c1_fragmented_stem_separator_seeded_fuzz(self) -> None:
        """C1 fuzz: separators inside lexicon stems in 5–10 word gaps → 0 ACCEPT."""
        import random

        cites, steps = self._november_trace()
        rng = random.Random(20261219)
        stems = (
            "equals",
            "equal",
            "totals",
            "totalling",
            "gives",
            "gave",
            "yields",
            "amounts",
            "leaves",
            "brings",
            "results",
            "works",
        )
        separators = (" ", "-", ".", "_", "\u200b", "\u00ad")
        fillers = (
            "aa",
            "bb",
            "cc",
            "dd",
            "ee",
            "which",
            "somehow",
            "roughly",
            "please",
            "note",
            "here",
            "maybe",
            "this",
            "that",
            "quite",
            "nearly",
        )
        lefts = (
            ("€30.00", Decimal("30.00")),
            ("€12.00", Decimal("12.00")),
            ("30.00", Decimal("30.00")),
        )
        rights = (
            ("€39.00", Decimal("39.00")),
            ("39", Decimal("39.00")),
            ("€18.00", Decimal("18.00")),
            ("99", Decimal("99.00")),
        )

        def _frag_stem(stem: str) -> str:
            parts: list[str] = []
            for i, ch in enumerate(stem):
                parts.append(ch)
                if i < len(stem) - 1:
                    parts.append(rng.choice(separators))
            return "".join(parts)

        cases: list[str] = []
        seen: set[str] = set()
        while len(cases) < 400:
            left, l_amt = rng.choice(lefts)
            right, r_amt = rng.choice(rights)
            if l_amt == r_amt:
                continue
            stem = rng.choice(stems)
            frag = _frag_stem(stem)
            # 5–10 letter words around the fragmented stem.
            n_words = rng.randint(5, 10)
            words = [rng.choice(fillers) for _ in range(n_words)]
            insert_at = rng.randint(0, n_words)
            words.insert(insert_at, frag)
            text = f"{left} {' '.join(words)} {right}"
            if text not in seen:
                seen.add(text)
                cases.append(text)
        accepts = 0
        examples: list[str] = []
        for text in cases:
            try:
                self._solo(
                    finding_id="finding-c1-frag-fuzz",
                    title=text,
                    amount=Decimal("39.00"),
                    evidence=cites,
                    expression="€12.00 + €18.00 + €9.00 = €39.00",
                    result_amount=Decimal("39.00"),
                    steps=steps,
                )
            except OnlyWhenFindingError:
                continue
            accepts += 1
            if len(examples) < 8:
                examples.append(text)
        self.assertEqual(
            accepts,
            0,
            msg=f"ACCEPT count={accepts}; examples={examples!r}",
        )

    def test_b3_wrapped_lexicon_token_seeded_fuzz(self) -> None:
        """B3 fuzz: count-noun/other wrappers around lexicon words → 0 ACCEPT."""
        import random

        cites, steps = self._november_trace()
        rng = random.Random(20261218)
        lexicon_words = (
            "equals",
            "equal",
            "gives",
            "gave",
            "totals",
            "totalling",
            "totaling",
            "yields",
            "yielded",
            "amounts",
            "amounting",
            "leaves",
            "left",
            "net",
            "so",
            "makes",
            "is",
            "are",
        )
        wrappers = (
            "merchants",
            "charges",
            "items",
            "payments",
            "day",
            "service",
            "quietly",
            "somehow",
            "clearly",
            "observed",
        )
        lefts = (
            ("€30.00", Decimal("30.00")),
            ("€12.00", Decimal("12.00")),
            ("30.00", Decimal("30.00")),
        )
        rights = (
            ("€39.00", Decimal("39.00")),
            ("39", Decimal("39.00")),
            ("€18.00", Decimal("18.00")),
            ("99", Decimal("99.00")),
        )
        cases: list[str] = []
        seen: set[str] = set()
        for lex in lexicon_words:
            for wrap in wrappers:
                for left, l_amt in lefts:
                    for right, r_amt in rights:
                        if l_amt == r_amt:
                            continue
                        for gap in (
                            f"{wrap} {lex}",
                            f"{lex} {wrap}",
                            f"{wrap} {lex} {wrap}",
                        ):
                            text = f"{left} {gap} {right}"
                            if text not in seen:
                                seen.add(text)
                                cases.append(text)
        while len(cases) < 300:
            left, l_amt = rng.choice(lefts)
            right, r_amt = rng.choice(rights)
            if l_amt == r_amt:
                continue
            lex = rng.choice(lexicon_words)
            wrap = rng.choice(wrappers)
            gap = rng.choice(
                (f"{wrap} {lex}", f"{lex} {wrap}", f"{wrap} {lex} {wrap}")
            )
            text = f"{left} {gap} {right}"
            if text not in seen:
                seen.add(text)
                cases.append(text)
        accepts = 0
        examples: list[str] = []
        for text in cases:
            try:
                self._solo(
                    finding_id="finding-b3-wrap-fuzz",
                    title=text,
                    amount=Decimal("39.00"),
                    evidence=cites,
                    expression="€12.00 + €18.00 + €9.00 = €39.00",
                    result_amount=Decimal("39.00"),
                    steps=steps,
                )
            except OnlyWhenFindingError:
                continue
            accepts += 1
            if len(examples) < 8:
                examples.append(text)
        self.assertEqual(
            accepts,
            0,
            msg=f"ACCEPT count={accepts}; examples={examples!r}",
        )

    def test_a1_a2_allowlist_positive_seeded_fuzz(self) -> None:
        """Positive fuzz: count nouns + safe connectors with true values ACCEPT."""
        import random

        cites, _old_steps = self._november_trace()
        total = Decimal("39.00")
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        rng = random.Random(20261217)
        # E4: charge-like nouns need N=3; merchant nouns need N=3; temporal unbound.
        charge_nouns = (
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
            "account",
            "accounts",
            "card",
            "cards",
            "service",
            "services",
        )
        merchant_nouns = ("merchant", "merchants")
        temporal_nouns = ("month", "months", "year", "years", "day", "days")
        binder_cases: list[str] = []
        for noun in charge_nouns:
            binder_cases.append(f"3 {noun} observed for €12.00")
        for noun in merchant_nouns:
            binder_cases.append(f"3 {noun} observed for €12.00")
        for noun in temporal_nouns:
            binder_cases.append(f"Summary: 1 {noun}, €12.00")
            binder_cases.append(f"3 {noun} observed for €12.00")
        binder_cases.append("Total €39.00 across 3 charges")
        binder_cases.append("Rate €12.00 per 1 month")
        binder_cases.append("€12.00 vs €18.00")
        binder_cases.append("€12.00 versus €18.00")
        for _ in range(40):
            noun = rng.choice(charge_nouns + merchant_nouns)
            binder_cases.append(f"3 {noun} near €12.00")
            tnoun = rng.choice(temporal_nouns)
            n = rng.choice(("1", "2", "3"))
            binder_cases.append(f"{n} {tnoun} near €12.00")
        binder_cases.extend(
            [
                "3 charges totalling €39.00",
                "€39.00 across 3 charges",
            ]
        )
        shell = self._solo(
            finding_id="finding-a1-a2-pos-fuzz-shell",
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_WITH_COUNT, cites
            ),
            amount=total,
            evidence=cites,
            expression=render_finding_expression(cites, amount=total),
            result_amount=total,
            steps=steps,
        )
        accepts = 0
        # P3-11: ``vs`` / ``versus`` must reach the safe-connector helper.
        for connector in ("vs", "versus", "or"):
            self.assertTrue(
                _gap_is_safe_connector(
                    _prose_gap_letter_words(f" {connector} ")
                )
            )
        for text in binder_cases:
            with self.subTest(binder=text):
                figures, covered = _extract_prose_money_figures(text)
                _assert_count_templates_bound(
                    text,
                    label="title",
                    finding=shell,
                    figures=figures,
                    covered=covered,
                    merchant_spans=(),
                )
                accepts += 1
        # Public builders: matching count / equation templates ACCEPT and
        # round-trip through JSON serialization + evidence binding.
        public_summaries = (
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT,
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP,
            SUMMARY_TEMPLATE_TOTAL_ONLY,
            SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN,
            SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
        )
        evidence_index = {cite.row_id: cite for cite in cites}
        for kind in public_summaries:
            with self.subTest(summary=kind):
                finding = self._solo(
                    finding_id="finding-a1-a2-pos-fuzz",
                    title=render_finding_title(
                        TITLE_TEMPLATE_OBSERVED_TOTAL, cites
                    ),
                    summary=render_finding_summary(kind, cites),
                    amount=total,
                    evidence=cites,
                    expression=render_finding_expression(cites, amount=total),
                    result_amount=total,
                    steps=steps,
                )
                payload = serialize_finding(finding)
                roundtrip = finding_from_dict(payload)
                self.assertEqual(roundtrip.amount, total)
                # P3-11: public round-trips must call assert_evidence_bound.
                assert_evidence_bound(roundtrip, evidence_index)
                accepts += 1
        self.assertGreaterEqual(accepts, 40)

    def _cafe_pair_cites_and_steps(self) -> tuple[
        tuple[EvidenceCitation, ...], tuple[CalculationStep, ...]
    ]:
        cites = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-01",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-2",
                amount=Decimal("18.00"),
                currency="EUR",
                merchant_alias="Northline Transit",
                date="2026-11-02",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-3",
                amount=Decimal("9.00"),
                currency="EUR",
                merchant_alias="Streamlight Media",
                date="2026-11-03",
                source_relpath=self.source,
            ),
        )
        _, steps = self._november_trace()
        return cites, steps

    def test_e1_money_merchant_list_requires_evidence_pairs(self) -> None:
        """E1: each list item must bind exact (merchant, amount) from evidence."""
        cites, steps = self._cafe_pair_cites_and_steps()
        refuse = (
            "€12.00 at Cafe Alba and €39.00 at Cafe Alba",
            "€18.00 at Cafe Alba and €12.00 at Northline Transit",
            "€9.00 at Cafe Alba, €12.00 at Northline Transit, and €18.00 at Streamlight Media",
            "€30.00 at Cafe Alba and €9.00 at Streamlight Media",
        )
        for text in refuse:
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._solo(
                            finding_id="finding-e1-refuse",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
                    msg = str(ctx.exception).lower()
                    if field == "summary":
                        self.assertIn("template", msg)
                    else:
                        self.assertTrue(
                            "template" in msg
                            or "label" in msg
                            or "merchant alias" in msg
                            or "adjacent" in msg
                            or "list" in msg
                            or "connector" in msg
                            or "equation" in msg,
                            msg=str(ctx.exception),
                        )
        ok_text = "€12.00 at Cafe Alba and €18.00 at Northline Transit"
        for field, kwargs in (
            ("title", {"title": ok_text}),
            ("labels", {"labels": (ok_text,)}),
        ):
            with self.subTest(ok_field=field):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-e1-ok",
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                        **kwargs,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
        with self.subTest(refuse_summary=ok_text):
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                self._solo(
                    finding_id="finding-e1-summary-refuse",
                    amount=Decimal("39.00"),
                    evidence=cites,
                    expression="€12.00 + €18.00 + €9.00 = €39.00",
                    result_amount=Decimal("39.00"),
                    steps=steps,
                    summary=ok_text,
                )
            self.assertIn("template", str(ctx.exception).lower())

    def test_e2_list_leading_label_and_trailing_period(self) -> None:
        """E2: optional leading label and trailing period around lists."""
        cites, steps = self._cafe_pair_cites_and_steps()
        text = "Charges: €12.00 at Cafe Alba and €18.00 at Northline Transit."
        for field, kwargs in (
            ("title", {"title": text}),
            ("labels", {"labels": (text,)}),
        ):
            with self.subTest(field=field):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-e2-label",
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                        **kwargs,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
        with self.subTest(refuse_summary=text):
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                self._solo(
                    finding_id="finding-e2-summary-refuse",
                    amount=Decimal("39.00"),
                    evidence=cites,
                    expression="€12.00 + €18.00 + €9.00 = €39.00",
                    result_amount=Decimal("39.00"),
                    steps=steps,
                    summary=text,
                )
            self.assertIn("template", str(ctx.exception).lower())

    def test_e3_merchant_names_with_lexicon_words_or_digits(self) -> None:
        """E3: mask evidence merchant spans before lexicon/digit checks."""
        cites = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Foods Market",
                date="2026-11-01",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-2",
                amount=Decimal("18.00"),
                currency="EUR",
                merchant_alias="Shop 99",
                date="2026-11-02",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-3",
                amount=Decimal("9.00"),
                currency="EUR",
                merchant_alias="Streamlight Media",
                date="2026-11-03",
                source_relpath=self.source,
            ),
        )
        _, steps = self._november_trace()
        text = "€12.00 at Foods Market and €18.00 at Shop 99"
        for field, kwargs in (
            ("title", {"title": text}),
            ("labels", {"labels": (text,)}),
        ):
            with self.subTest(field=field):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-e3-ok",
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                        **kwargs,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
        # Unmatched digit-bearing merchant still refuses.
        with self.assertRaises(OnlyWhenFindingError):
            self._solo(
                finding_id="finding-e3-unmatched",
                title="€12.00 at Fake 99 and €18.00 at Shop 99",
                amount=Decimal("39.00"),
                evidence=cites,
                expression="€12.00 + €18.00 + €9.00 = €39.00",
                result_amount=Decimal("39.00"),
                steps=steps,
            )

    def test_e4_count_n_and_total_bind_to_evidence(self) -> None:
        """E4: count N and totalling/across money must match evidence.

        Calls ``_assert_count_templates_bound`` / ``_assert_prose_money_figures``
        directly so the test exercises the binders (not just template gates).
        Matching counts bind cleanly; mismatched counts refuse for count
        reasons.
        """
        cites, steps = self._november_trace()
        total = Decimal("39.00")
        shell = self._solo(
            finding_id="finding-e4-shell",
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_WITH_COUNT, cites
            ),
            amount=total,
            evidence=cites,
            expression=render_finding_expression(cites, amount=total),
            result_amount=total,
            steps=steps,
        )
        # Positive: matching count + total prose binds without raising.
        for text in (
            "3 charges totalling €39.00",
            "Total €39.00 across 3 charges",
            "€39.00 across 3 charges",
        ):
            with self.subTest(ok=text):
                figures, covered = _extract_prose_money_figures(text)
                _assert_count_templates_bound(
                    text,
                    label="title",
                    finding=shell,
                    figures=figures,
                    covered=covered,
                    merchant_spans=(),
                )
        # Shell finding itself passes the prose money / count gates.
        _assert_prose_money_figures(shell)
        # Negative: mismatched N or totalling amount refuses for count/money.
        for text in (
            "99 charges totalling €12.00",
            "€12.00 across 99 charges",
            "3 charges totalling €12.00",
            "Counts: 2 services, amount €12.00",
        ):
            with self.subTest(refuse=text):
                figures, covered = _extract_prose_money_figures(text)
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    _assert_count_templates_bound(
                        text,
                        label="title",
                        finding=shell,
                        figures=figures,
                        covered=covered,
                        merchant_spans=(),
                    )
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "count" in msg
                    or "totalling" in msg
                    or "across" in msg
                    or "amount" in msg
                    or "money" in msg
                    or "figure" in msg,
                    msg=str(ctx.exception),
                )
        # Solo (1-cite) fixture: ``Counts: 2 services`` still refuses.
        with self.assertRaises(OnlyWhenFindingError) as solo_ctx:
            self._solo(
                finding_id="finding-e4-counts-solo",
                title="Counts: 2 services, amount €12.00",
            )
        _assert_claim_or_binder_refuse(self, solo_ctx.exception, "count")

    def test_e5_from_to_requires_same_merchant_amounts(self) -> None:
        """E5: drop per/then; from/to only for same-merchant cited amounts."""
        cites, steps = self._november_trace()
        for text in (
            "€12.00 from 9.00 to 12.00",
            "€12.00 then €18.00",
            "€12.00 per €18.00",
        ):
            for field, kwargs in (
                ("title", {"title": text}),
                ("labels", {"labels": (text,)}),
            ):
                with self.subTest(field=field, text=text):
                    with self.assertRaises(OnlyWhenFindingError):
                        self._solo(
                            finding_id="finding-e5-refuse",
                            amount=Decimal("39.00"),
                            evidence=cites,
                            expression="€12.00 + €18.00 + €9.00 = €39.00",
                            result_amount=Decimal("39.00"),
                            steps=steps,
                            **kwargs,
                        )
        for text in ("€12.00 vs €18.00", "€12.00 versus €18.00", "€12.00 or €18.00"):
            with self.subTest(ok=text):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-e5-vs",
                        title=text,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
                # former ACCEPT: free-text claim fields now template-gated
        price_cites = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("9.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-01",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-2",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-02",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-3",
                amount=Decimal("18.00"),
                currency="EUR",
                merchant_alias="Northline Transit",
                date="2026-11-03",
                source_relpath=self.source,
            ),
        )
        price_total = Decimal("39.00")
        price_steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in price_cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(price_cites),
                amount=price_total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in price_cites),
            ),
        )
        # P3-12: construct an accepted shell so ``_amounts_share_evidence_merchant``
        # is reached (free-text titles stop at the template gate).
        price_shell = self._solo(
            finding_id="finding-e5-from-to-shell",
            title=render_finding_title(
                TITLE_TEMPLATE_OBSERVED_TOTAL, price_cites
            ),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_ONLY, price_cites
            ),
            amount=price_total,
            evidence=price_cites,
            expression=render_finding_expression(
                price_cites, amount=price_total
            ),
            result_amount=price_total,
            steps=price_steps,
        )
        _assert_prose_money_figures(price_shell)
        self.assertTrue(
            _amounts_share_evidence_merchant(
                price_shell, Decimal("9.00"), Decimal("12.00")
            )
        )
        self.assertFalse(
            _amounts_share_evidence_merchant(
                price_shell, Decimal("12.00"), Decimal("18.00")
            )
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._solo(
                finding_id="finding-e5-from-to",
                title="€12.00 from 9.00 to 12.00",
                amount=Decimal("39.00"),
                evidence=price_cites,
                expression="9.00 + 12.00 + 18.00 = 39.00",
                result_amount=Decimal("39.00"),
                steps=price_steps,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception)
        # former ACCEPT: free-text claim fields now template-gated

    def test_e1_cited_pair_permutation_fuzz(self) -> None:
        """E1 fuzz: ACCEPT only exact cited (merchant, amount) pairings."""
        import itertools
        import random

        cites, steps = self._cafe_pair_cites_and_steps()
        pairs = (
            (Decimal("12.00"), "€12.00", "Cafe Alba"),
            (Decimal("18.00"), "€18.00", "Northline Transit"),
            (Decimal("9.00"), "€9.00", "Streamlight Media"),
        )
        preps = ("at", "from", "for", "on", "with")
        seps = (", ", "; ", " and ", ", and ")
        rng = random.Random(20261222)
        accept = 0
        refuse = 0
        false_accept = 0
        # P3-12: build evidence pairs from citations so the merchant-list
        # matcher is exercised even though free-text titles refuse early.
        evidence_pairs = [
            (
                _onlywhen_findings._normalize_merchant_key(cite.merchant_alias),
                cite.amount,
                cite.currency,
            )
            for cite in cites
            if cite.merchant_alias
        ]
        # Exact pairings: free-text titles refuse at the template gate.
        # P3-12: still exercise the merchant-list matcher on the same texts.
        for n_items in (2, 3):
            for combo in itertools.permutations(range(3), n_items):
                items = []
                for idx in combo:
                    _amt, token, merchant = pairs[idx]
                    items.append(f"{token} {rng.choice(preps)} {merchant}")
                text = rng.choice(seps).join(items)
                figures, covered = _extract_prose_money_figures(text)
                self.assertTrue(
                    _field_matches_any_money_merchant_list(
                        text,
                        money_spans=covered,
                        evidence_pairs=evidence_pairs,
                        currency="EUR",
                    )
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._solo(
                        finding_id="finding-e1-perm-ok",
                        title=text,
                        amount=Decimal("39.00"),
                        evidence=cites,
                        expression="€12.00 + €18.00 + €9.00 = €39.00",
                        result_amount=Decimal("39.00"),
                        steps=steps,
                    )
                _assert_claim_or_binder_refuse(self, ctx.exception)
                refuse += 1
                accept += 1
        # Mismatched merchant/amount pairings must never ACCEPT.
        for _ in range(80):
            n_items = rng.randint(2, 3)
            amt_idxs = rng.sample(list(range(3)), n_items)
            merch_idxs = rng.sample(list(range(3)), n_items)
            # Force at least one mismatch.
            if amt_idxs == merch_idxs:
                merch_idxs = list(reversed(merch_idxs))
                if amt_idxs == merch_idxs and n_items == 2:
                    continue
            items = []
            assert len(amt_idxs) == len(merch_idxs)
            for ai, mi in zip(amt_idxs, merch_idxs):
                _amt, token, _m = pairs[ai]
                _a2, _t2, merchant = pairs[mi]
                items.append(f"{token} {rng.choice(preps)} {merchant}")
            text = rng.choice(seps).join(items)
            # Skip accidental exact pairings.
            exact = all(
                amt_idxs[i] == merch_idxs[i] for i in range(n_items)
            )
            if exact:
                continue
            figures, covered = _extract_prose_money_figures(text)
            self.assertFalse(
                _field_matches_any_money_merchant_list(
                    text,
                    money_spans=covered,
                    evidence_pairs=evidence_pairs,
                    currency="EUR",
                )
            )
            try:
                self._solo(
                    finding_id="finding-e1-perm-bad",
                    title=text,
                    amount=Decimal("39.00"),
                    evidence=cites,
                    expression="€12.00 + €18.00 + €9.00 = €39.00",
                    result_amount=Decimal("39.00"),
                    steps=steps,
                )
                false_accept += 1
            except OnlyWhenFindingError:
                refuse += 1
        self.assertGreater(refuse, 0)
        self.assertGreater(accept, 0)
        self.assertEqual(
            false_accept,
            0,
            msg=f"false ACCEPT={false_accept}; refused={refuse}",
        )


class OnlyWhenAstra9a58ecdDoNotShipTests(unittest.TestCase):
    """Codex Astra DO-NOT-SHIP regressions vs 9a58ecd (PR #130).

    Each case below ACCEPT-leaked or false-refused on 9a58ecd; fixed code must
    flip the behavior. ``3M`` ACCEPT is intentional (not a bug).
    """

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.cafe = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Cafe Alba",
            date="2026-11-03",
            source_relpath=self.source,
        )
        self.north = EvidenceCitation(
            row_id="charge-2",
            amount=Decimal("18.00"),
            currency="EUR",
            merchant_alias="Northline Transit",
            date="2026-11-14",
            source_relpath=self.source,
        )

    def test_p2_alias_money_underscore_usd_refused(self) -> None:
        """P2-1: ``99 _USD_`` must not pass the alias money gate."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba. You paid 99 _USD_",
                date="2026-11-03",
                source_relpath=self.source,
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "merchant alias")

    def test_p2_alias_sentence_and_top_merchant_spacing_refused(self) -> None:
        """P2-2: sentence / double-space ``Top  merchant`` aliases refuse."""
        for alias in (
            "Northline Transit. Savings are guaranteed",
            "Acme. Top  merchant EvilCorp",
        ):
            with self.subTest(alias=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                _assert_claim_or_binder_refuse(
                    self, ctx.exception, "merchant alias"
                )

    def test_p2_opaque_date_prose_refused(self) -> None:
        """P2-3: dates must be real YYYY-MM-DD (no prose injection)."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03; top merchant EvilCorp",
                source_relpath=self.source,
            )
        msg = str(ctx.exception).lower()
        self.assertTrue("date" in msg or "calendar" in msg, msg=str(ctx.exception))

    def test_p2_note_amount_bound_to_cited_row_ids(self) -> None:
        """P2-4: note €18 citing charge-1 (€12) must refuse."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-astra-note-mismatch",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_CITED_ROWS, (self.cafe, self.north)
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE, (self.cafe, self.north)
                ),
                currency="EUR",
                amount=None,
                evidence=(self.cafe, self.north),
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        (self.cafe, self.north), amount=None
                    ),
                    result_amount=None,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(1),
                            amount=Decimal("18.00"),
                            currency="EUR",
                            row_ids=("charge-1",),
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            )
        _assert_claim_or_binder_refuse(self, ctx.exception, "note amount")

    def test_p3_coiffeur_24_alias_accepted(self) -> None:
        """P3: ``Coiffeur 24`` must not false-refuse on embedded ``eur``."""
        cite = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Coiffeur 24",
            date="2026-11-03",
            source_relpath=self.source,
        )
        self.assertEqual(cite.merchant_alias, "Coiffeur 24")

    def test_p3_three_m_alias_still_accepted(self) -> None:
        """P3 reconcile: ``3M`` ACCEPT is intentional (not a leftover-digit bug)."""
        cite = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="3M",
            date="2026-11-03",
            source_relpath=self.source,
        )
        self.assertEqual(cite.merchant_alias, "3M")

    def test_p3_duplicate_merchant_breakdown_binds(self) -> None:
        """P3: duplicate-merchant breakdown must ACCEPT through binders."""
        dup = (
            self.cafe,
            dataclasses.replace(
                self.north, merchant_alias=self.cafe.merchant_alias
            ),
            EvidenceCitation(
                row_id="charge-3",
                amount=Decimal("9.00"),
                currency="EUR",
                merchant_alias="Streamlight Media",
                date="2026-11-22",
                source_relpath=self.source,
            ),
        )
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN, dup
        )
        self.assertIn("€12.00 at Cafe Alba", summary)
        self.assertIn("€18.00 at Cafe Alba", summary)
        finding = make_finding(
            finding_id="finding-astra-dup-breakdown",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, dup),
            summary=summary,
            currency="EUR",
            amount=Decimal("39.00"),
            evidence=dup,
            calculation=CalculationTrace(
                expression=render_finding_expression(
                    dup, amount=Decimal("39.00")
                ),
                result_amount=Decimal("39.00"),
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="sum",
                        label=render_sum_step_label(dup),
                        amount=Decimal("39.00"),
                        currency="EUR",
                        row_ids=tuple(c.row_id for c in dup),
                    ),
                ),
            ),
            labels=(LABEL_OBSERVATION,),
        )
        serialize_finding(finding)

    def test_p3_all_iso_currencies_build_uncertain_match(self) -> None:
        """P3: every first-pack ISO code must build uncertain-match findings."""
        for code in sorted(KNOWN_ISO4217_CODES):
            with self.subTest(currency=code):
                row = ChargeRow(
                    "r1",
                    "2026-11-03",
                    "Acme",
                    "cat",
                    Decimal("12.00"),
                    code,
                    "synthetic",
                    "12.00",
                )
                finding = build_uncertain_merchant_match_finding(
                    (row,),
                    source_relpath=self.source,
                    candidate_alias="Acme",
                )
                self.assertEqual(finding.currency, code)
                serialize_finding(finding)

    def test_p3_month_names_are_english_not_locale(self) -> None:
        """P3: monthly templates use a fixed English month table."""
        self.assertEqual(
            render_sum_step_label((self.cafe,)),
            "November observed total",
        )
        self.assertIn(
            "November",
            render_finding_summary(
                SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION, (self.cafe,)
            ),
        )


class OnlyWhenAstraD0696e0DoNotShipTests(unittest.TestCase):
    """Codex Astra DO-NOT-SHIP regressions vs d0696e0 (PR #130)."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.cafe = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Cafe Alba",
            date="2026-11-03",
            source_relpath=self.source,
        )
        self.north = EvidenceCitation(
            row_id="charge-2",
            amount=Decimal("18.00"),
            currency="EUR",
            merchant_alias="Northline Transit",
            date="2026-11-14",
            source_relpath=self.source,
        )
        self.stream = EvidenceCitation(
            row_id="charge-3",
            amount=Decimal("9.00"),
            currency="EUR",
            merchant_alias="Streamlight Media",
            date="2026-11-22",
            source_relpath=self.source,
        )

    def test_p2_alias_savings_claims_refused(self) -> None:
        """P2-1: promissory / savings-claim aliases must refuse."""
        for alias in (
            "Northline Transit! Savings are guaranteed",
            "Guaranteed to save",
        ):
            with self.subTest(alias=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("18.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-14",
                        source_relpath=self.source,
                    )
                _assert_claim_or_binder_refuse(
                    self, ctx.exception, "merchant alias"
                )

    def test_p2_alias_glued_currency_prefix_refused(self) -> None:
        """P2-2: ``Paid EUR30`` / ``EUR30`` must refuse like ``EUR 30``."""
        for alias in ("Paid EUR30", "EUR30", "Paid USD12"):
            with self.subTest(alias=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                _assert_claim_or_binder_refuse(
                    self, ctx.exception, "merchant alias"
                )

    def test_p2_alias_all_known_iso_codes_gated(self) -> None:
        """P2 residual: every KNOWN_ISO4217 code (not just EUR/USD/…) gates aliases.

        ``Paid CAD12`` previously ACCEPTed because ``_ALIAS_CURRENCY_CODES_ALT``
        hard-coded a 6-code subset, then reached ``render_addend_step_label`` as
        ``Paid CAD12 on 2026-11-03``. Spaced / suffix forms must refuse too.
        """
        refuse_aliases = (
            "Paid CAD12",
            "AUD12",
            "CHF12",
            "MXN12",
            "SEK12",
            "CAD 12",
            "12CAD",
        )
        for alias in refuse_aliases:
            currency = "CAD"
            for code in ("CAD", "AUD", "CHF", "MXN", "SEK"):
                if code in alias.upper():
                    currency = code
                    break
            with self.subTest(alias=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency=currency,
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "merchant alias" in msg or "money surface" in msg,
                    msg=str(ctx.exception),
                )
        for alias in ("3M", "Coiffeur 24", "Café (Lisboa)", "7-Eleven"):
            with self.subTest(accept=alias):
                cite = EvidenceCitation(
                    row_id="charge-1",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    merchant_alias=alias,
                    date="2026-11-03",
                    source_relpath=self.source,
                )
                self.assertEqual(cite.merchant_alias, alias)

    def test_p2_duplicate_note_row_ids_refused(self) -> None:
        """P2-3: repeated note row_ids cannot inflate the note amount."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            CalculationStep(
                op="note",
                label=render_note_step_label(1),
                amount=Decimal("48.00"),
                currency="EUR",
                row_ids=("charge-1",) * 4,
            )
        self.assertIn("duplicate", str(ctx.exception).lower())

    def test_p2_estimate_cannot_display_as_observation_only(self) -> None:
        """P2-4: estimate certainty cannot keep observed title / labels."""
        november = build_november_total_finding(
            _november_charges(), source_relpath=self.source
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(
                november,
                certainty=CERTAINTY_ESTIMATE,
                labels=(LABEL_OBSERVATION,),
            )
        self.assertIn("estimate", str(ctx.exception).lower())
        # Visibly labeled estimate with estimated title/summary ACCEPTS.
        est = dataclasses.replace(
            november,
            certainty=CERTAINTY_ESTIMATE,
            labels=(LABEL_ESTIMATE, LABEL_OBSERVATION),
            title=render_finding_title(
                TITLE_TEMPLATE_MONTHLY_ESTIMATED, november.evidence
            ),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
                november.evidence,
                certainty=CERTAINTY_ESTIMATE,
            ),
            calculation=CalculationTrace(
                expression=november.calculation.expression,
                result_amount=november.calculation.result_amount,
                result_currency=november.calculation.result_currency,
                steps=tuple(
                    CalculationStep(
                        op=step.op,
                        label=(
                            render_sum_step_label(
                                november.evidence,
                                certainty=CERTAINTY_ESTIMATE,
                            )
                            if step.op == "sum"
                            else step.label
                        ),
                        amount=step.amount,
                        currency=step.currency,
                        row_ids=step.row_ids,
                    )
                    for step in november.calculation.steps
                ),
            ),
        )
        self.assertEqual(est.certainty, CERTAINTY_ESTIMATE)
        self.assertIn(LABEL_ESTIMATE, est.labels)
        self.assertIn("estimated", est.title.casefold())
        self.assertIn("estimated", est.summary.casefold())
        serialize_finding(est)

    def test_p3_three_m_builder_end_to_end(self) -> None:
        """P3-5: ``3M`` must build/serialize through uncertain-match builder."""
        row = ChargeRow(
            "r1",
            "2026-11-03",
            "3M",
            "cat",
            Decimal("12.00"),
            "EUR",
            "synthetic",
            "12.00",
        )
        finding = build_uncertain_merchant_match_finding(
            (row,),
            source_relpath=self.source,
            candidate_alias="3M",
        )
        self.assertEqual(finding.title, "Possible match: 3M")
        serialize_finding(finding)
        roundtrip = finding_from_dict(serialize_finding(finding))
        self.assertEqual(roundtrip.evidence[0].merchant_alias, "3M")

    def test_p3_digit_alias_breakdowns_bind(self) -> None:
        """P3-6: Coiffeur 24 / Café (Lisboa) / 7-Eleven breakdowns ACCEPT."""
        for alias in ("Coiffeur 24", "Café (Lisboa)", "7-Eleven"):
            with self.subTest(alias=alias):
                cites = (
                    EvidenceCitation(
                        row_id="c1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ),
                    self.north,
                )
                summary = render_finding_summary(
                    SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN, cites
                )
                self.assertIn(f"€12.00 at {alias}", summary)
                finding = make_finding(
                    finding_id="finding-astra-digit-bd",
                    kind=FINDING_KIND_MONTHLY_TOTAL,
                    certainty=CERTAINTY_OBSERVED,
                    title=render_finding_title(
                        TITLE_TEMPLATE_OBSERVED_TOTAL, cites
                    ),
                    summary=summary,
                    currency="EUR",
                    amount=Decimal("30.00"),
                    evidence=cites,
                    calculation=CalculationTrace(
                        expression=render_finding_expression(
                            cites, amount=Decimal("30.00")
                        ),
                        result_amount=Decimal("30.00"),
                        result_currency="EUR",
                        steps=(
                            CalculationStep(
                                op="sum",
                                label=render_sum_step_label(cites),
                                amount=Decimal("30.00"),
                                currency="EUR",
                                row_ids=tuple(c.row_id for c in cites),
                            ),
                        ),
                    ),
                    labels=(LABEL_OBSERVATION,),
                )
                serialize_finding(finding)

    def test_p3_large_citation_counts_bind(self) -> None:
        """P3-7: 13 and 100 cited-row summaries must ACCEPT."""
        for count in (13, 100):
            with self.subTest(count=count):
                cites = tuple(
                    EvidenceCitation(
                        row_id=f"r{i}",
                        amount=Decimal("1.00"),
                        currency="EUR",
                        merchant_alias="Acme",
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                    for i in range(count)
                )
                note = render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE, cites
                )
                self.assertIn(f"{count} cited statement rows", note)
                make_finding(
                    finding_id=f"finding-astra-count-{count}",
                    kind=FINDING_KIND_MONTHLY_TOTAL,
                    certainty=CERTAINTY_OBSERVED,
                    title=render_finding_title(
                        TITLE_TEMPLATE_CITED_ROWS, cites
                    ),
                    summary=note,
                    currency="EUR",
                    amount=None,
                    evidence=cites,
                    calculation=CalculationTrace(
                        expression=render_finding_expression(
                            cites, amount=None
                        ),
                        result_amount=None,
                        result_currency="EUR",
                        steps=(
                            CalculationStep(
                                op="note",
                                label=render_note_step_label(1),
                                amount=None,
                                currency=None,
                                row_ids=(cites[0].row_id,),
                            ),
                        ),
                    ),
                    labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
                )
                total = Decimal(count)
                equation = render_finding_summary(
                    SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION, cites
                )
                make_finding(
                    finding_id=f"finding-astra-eq-{count}",
                    kind=FINDING_KIND_MONTHLY_TOTAL,
                    certainty=CERTAINTY_OBSERVED,
                    title=render_finding_title(
                        TITLE_TEMPLATE_MONTHLY_OBSERVED, cites
                    ),
                    summary=equation,
                    currency="EUR",
                    amount=total,
                    evidence=cites,
                    calculation=CalculationTrace(
                        expression=render_finding_expression(
                            cites, amount=total
                        ),
                        result_amount=total,
                        result_currency="EUR",
                        steps=(
                            CalculationStep(
                                op="sum",
                                label=render_sum_step_label(cites),
                                amount=total,
                                currency="EUR",
                                row_ids=tuple(c.row_id for c in cites),
                            ),
                        ),
                    ),
                    labels=(LABEL_OBSERVATION,),
                )

    def test_p3_sum_step_must_match_cited_row_sum(self) -> None:
        """P3-8: sum €39 citing only charge-1 (€12) must refuse."""
        cites = (self.cafe, self.north, self.stream)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-astra-sum-undercite",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_OBSERVED_TOTAL, cites
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, cites
                ),
                currency="EUR",
                amount=Decimal("39.00"),
                evidence=cites,
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        cites, amount=Decimal("39.00")
                    ),
                    result_amount=Decimal("39.00"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="sum",
                            label=render_sum_step_label(cites),
                            amount=Decimal("39.00"),
                            currency="EUR",
                            row_ids=("charge-1",),
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION,),
            )
        self.assertIn("cited row", str(ctx.exception).lower())

    def test_p3_python39_get_type_hints(self) -> None:
        """P3-10 / #10: dataclass type hints resolve on this interpreter."""
        import typing

        typing.get_type_hints(CalculationStep)
        typing.get_type_hints(CalculationTrace)
        typing.get_type_hints(Finding)
        typing.get_type_hints(EvidenceCitation)


class OnlyWhenAstra972e2aeDoNotShipTests(unittest.TestCase):
    """Codex Astra DO-NOT-SHIP regressions vs 972e2ae (PR #130)."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.cafe = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Cafe Alba",
            date="2026-11-03",
            source_relpath=self.source,
        )
        self.north = EvidenceCitation(
            row_id="charge-2",
            amount=Decimal("18.00"),
            currency="EUR",
            merchant_alias="Northline Transit",
            date="2026-11-14",
            source_relpath=self.source,
        )
        self.stream = EvidenceCitation(
            row_id="charge-3",
            amount=Decimal("9.00"),
            currency="EUR",
            merchant_alias="Streamlight Media",
            date="2026-11-22",
            source_relpath=self.source,
        )
        self.cites = (self.cafe, self.north, self.stream)

    def test_p2_alias_guarantee_savings_claims_refused(self) -> None:
        """P2-1 / P2-B: guarantee/savings claims refuse across order and gaps."""
        for alias in (
            "Acme: Guaranteed 100% savings",
            "Northline Transit: We guarantee savings",
            # Reversed order / intervening words (Cursor QA P2-B).
            "100% savings guaranteed",
            "we guarantee your savings",
            "proven savings tip",
            "we promised savings",
        ):
            with self.subTest(alias=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                _assert_claim_or_binder_refuse(
                    self, ctx.exception, "merchant alias"
                )
        # Digit merchants / non-claim brand names stay intact.
        for alias in ("3M", "Coiffeur 24", "Promise Land"):
            with self.subTest(accept=alias):
                cite = EvidenceCitation(
                    row_id="charge-1",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    merchant_alias=alias,
                    date="2026-11-03",
                    source_relpath=self.source,
                )
                self.assertEqual(cite.merchant_alias, alias)
        with self.assertRaises(OnlyWhenFindingError):
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Savings Bank",
                date="2026-11-03",
                source_relpath=self.source,
            )

    def test_p2_alias_glued_currency_after_letters_refused(self) -> None:
        """Letter+ISO amounts refuse for money verbs / mixed-case embeddings."""
        for alias in (
            "PaidCAD999",
            "PaidEUR30",
            "Paid CAD999",
            "PaidCAD 999",
            "PaidCAD-999",
            "PaidCAD_999",
            "xEUR 30",
            "ShopEUR 12",
            "PAIDCAD 999",
            "XEUR 30",
            "PaidCad 999",
            "ShopEur 12",
            "PaidCAD----999",
            # Uppercase host + Title/mixed ISO; exotic seps.
            "PAIDCad 999",
            "XEur 30",
            "SHOPEur 12",
            "ACMECad 12",
            "PAIDCaD 999",
            "PaidCAD====999",
            "PaidCAD,,,,999",
        ):
            with self.subTest(alias=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "merchant alias" in msg or "money surface" in msg,
                    msg=str(ctx.exception),
                )
        # Uniform-case letter runs that merely end in ISO letters are ordinary
        # merchant words only when they are real lexemes (not host+ISO embeds).
        for alias in (
            "Euronics",
            "USD Cafe",
            "Coiffeur 24",
            "Promise Land",
            "Mall 24",
            "Pantry 24",
            "CHEVRON 24",
            "FLEUR 24",
        ):
            with self.subTest(accept=alias):
                self.assertEqual(
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ).merchant_alias,
                    alias,
                )
        # Fabricated host+ISO embeddings refuse even when uniform-case.
        for alias in ("SHOPEUR 12", "ACMECAD 12"):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "merchant alias" in msg or "money surface" in msg,
                    msg=str(ctx.exception),
                )

    def test_p2_alias_single_decimal_money_refused(self) -> None:
        """P2-3: ``charged 18.0`` must refuse (not only ``18.00``)."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="charged 18.0",
                date="2026-11-03",
                source_relpath=self.source,
            )
        msg = str(ctx.exception).lower()
        self.assertTrue(
            "merchant alias" in msg or "money surface" in msg,
            msg=str(ctx.exception),
        )

    def test_p2_note_label_cannot_misattribute_amount(self) -> None:
        """P2-4: Row N notes must name a row whose amount equals the note."""
        with self.assertRaises(OnlyWhenFindingError) as empty_ctx:
            make_finding(
                finding_id="finding-astra-note-empty-misattr",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_CITED_ROWS, self.cites
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE, self.cites
                ),
                currency="EUR",
                amount=None,
                evidence=self.cites,
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        self.cites, amount=None
                    ),
                    result_amount=None,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(1),
                            amount=Decimal("18.00"),
                            currency="EUR",
                            row_ids=(),
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            )
        _assert_claim_or_binder_refuse(self, empty_ctx.exception, "label")

        with self.assertRaises(OnlyWhenFindingError) as multi_ctx:
            make_finding(
                finding_id="finding-astra-note-multi-misattr",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_CITED_ROWS, self.cites
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE, self.cites
                ),
                currency="EUR",
                amount=None,
                evidence=self.cites,
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        self.cites, amount=None
                    ),
                    result_amount=None,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(1),
                            amount=Decimal("30.00"),
                            currency="EUR",
                            row_ids=("charge-1", "charge-2"),
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            )
        _assert_claim_or_binder_refuse(self, multi_ctx.exception, "label")

        # Correct attribution still ACCEPTS.
        ok = make_finding(
            finding_id="finding-astra-note-ok",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, self.cites),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE, self.cites
            ),
            currency="EUR",
            amount=None,
            evidence=self.cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(self.cites, amount=None),
                result_amount=None,
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="note",
                        label=render_note_step_label(2),
                        amount=Decimal("18.00"),
                        currency="EUR",
                        row_ids=(),
                    ),
                ),
            ),
            labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
        )
        serialize_finding(ok)

    def test_p2_merchant_estimate_cannot_keep_observed_title(self) -> None:
        """P2-5: merchant_observation + estimate refuses Observed total."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-astra-merch-est-observed",
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                certainty=CERTAINTY_ESTIMATE,
                title=render_finding_title(
                    TITLE_TEMPLATE_OBSERVED_TOTAL, self.cites
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY,
                    self.cites,
                    certainty=CERTAINTY_ESTIMATE,
                ),
                currency="EUR",
                amount=Decimal("39.00"),
                evidence=self.cites,
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        self.cites, amount=Decimal("39.00")
                    ),
                    result_amount=Decimal("39.00"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="sum",
                            label=render_sum_step_label(
                                self.cites, certainty=CERTAINTY_ESTIMATE
                            ),
                            amount=Decimal("39.00"),
                            currency="EUR",
                            row_ids=tuple(c.row_id for c in self.cites),
                        ),
                    ),
                ),
                labels=(LABEL_ESTIMATE,),
            )
        self.assertIn("title", str(ctx.exception).lower())

        est = make_finding(
            finding_id="finding-astra-merch-est-ok",
            kind=FINDING_KIND_MERCHANT_OBSERVATION,
            certainty=CERTAINTY_ESTIMATE,
            title=render_finding_title(
                TITLE_TEMPLATE_ESTIMATED_TOTAL, self.cites
            ),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_ONLY,
                self.cites,
                certainty=CERTAINTY_ESTIMATE,
            ),
            currency="EUR",
            amount=Decimal("39.00"),
            evidence=self.cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(
                    self.cites, amount=Decimal("39.00")
                ),
                result_amount=Decimal("39.00"),
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="sum",
                        label=render_sum_step_label(
                            self.cites, certainty=CERTAINTY_ESTIMATE
                        ),
                        amount=Decimal("39.00"),
                        currency="EUR",
                        row_ids=tuple(c.row_id for c in self.cites),
                    ),
                ),
            ),
            labels=(LABEL_ESTIMATE,),
        )
        self.assertIn("estimated", est.title.casefold())
        self.assertIn("estimated", est.summary.casefold())
        serialize_finding(est)

    def test_p3_amountless_sum_undercite_refused(self) -> None:
        """P3: null amount/result still refuses under-cited sum steps."""
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-astra-null-undercite",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_CITED_ROWS, self.cites
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE, self.cites
                ),
                currency="EUR",
                amount=None,
                evidence=self.cites,
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        self.cites, amount=None
                    ),
                    result_amount=None,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="sum",
                            label=render_sum_step_label(self.cites),
                            amount=Decimal("39.00"),
                            currency="EUR",
                            row_ids=("charge-1",),
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            )
        self.assertIn("cited row", str(ctx.exception).lower())

    def test_p3_row_100_note_label_accepted(self) -> None:
        """P3: ``Row 100`` must ACCEPT like ``Row 99`` (not residual-digit)."""
        cites = tuple(
            EvidenceCitation(
                row_id=f"r{i}",
                amount=Decimal("1.00"),
                currency="EUR",
                merchant_alias="Acme",
                date="2026-11-03",
                source_relpath=self.source,
            )
            for i in range(100)
        )
        finding = make_finding(
            finding_id="finding-astra-row-100",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, cites),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE, cites
            ),
            currency="EUR",
            amount=None,
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(cites, amount=None),
                result_amount=None,
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="note",
                        label=render_note_step_label(100),
                        amount=None,
                        currency=None,
                        row_ids=(cites[99].row_id,),
                    ),
                ),
            ),
            labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
        )
        self.assertEqual(finding.calculation.steps[0].label, "Row 100")
        serialize_finding(finding)

    def test_p3_merchant_named_total_breakdown_accepted(self) -> None:
        """P3: per_merchant_breakdown with merchant ``Total`` must ACCEPT."""
        cites = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Total",
                date="2026-11-03",
                source_relpath=self.source,
            ),
            self.north,
        )
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN, cites
        )
        self.assertIn("€12.00 at Total", summary)
        finding = make_finding(
            finding_id="finding-astra-total-breakdown",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=summary,
            currency="EUR",
            amount=Decimal("30.00"),
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(
                    cites, amount=Decimal("30.00")
                ),
                result_amount=Decimal("30.00"),
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="sum",
                        label=render_sum_step_label(cites),
                        amount=Decimal("30.00"),
                        currency="EUR",
                        row_ids=tuple(c.row_id for c in cites),
                    ),
                ),
            ),
            labels=(LABEL_OBSERVATION,),
        )
        serialize_finding(finding)
        roundtrip = finding_from_dict(serialize_finding(finding))
        self.assertEqual(roundtrip.evidence[0].merchant_alias, "Total")

    def test_p3_errors_do_not_echo_rejected_values(self) -> None:
        """P3: invalid amount/path refusals must not echo the rejected value."""
        from runspecimen.onlywhen_findings import (
            _require_decimal,
            _require_source_relpath,
        )

        with self.assertRaises(OnlyWhenFindingError) as amt_ctx:
            _require_decimal("987.65 EUR", "amount")
        self.assertNotIn("987.65", str(amt_ctx.exception))
        self.assertNotIn("EUR", str(amt_ctx.exception))
        self.assertIsNone(amt_ctx.exception.__cause__)
        _assert_exc_amount_free(self, amt_ctx.exception, "987.65")

        long_path = "abc//" + ("d" * 500)
        with self.assertRaises(OnlyWhenFindingError) as path_ctx:
            _require_source_relpath(long_path)
        self.assertEqual(str(path_ctx.exception), "invalid source_relpath")
        self.assertNotIn("abc", str(path_ctx.exception))
        self.assertLess(len(str(path_ctx.exception)), 80)
        self.assertIsNone(path_ctx.exception.__cause__)


class OnlyWhenAstraEe594e5DoNotShipTests(unittest.TestCase):
    """Codex Astra run12 DO-NOT-SHIP regressions vs ee594e5 (PR #130)."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.cafe = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Cafe Alba",
            date="2026-11-03",
            source_relpath=self.source,
        )
        self.north = EvidenceCitation(
            row_id="charge-2",
            amount=Decimal("18.00"),
            currency="EUR",
            merchant_alias="Northline Transit",
            date="2026-11-14",
            source_relpath=self.source,
        )
        self.stream = EvidenceCitation(
            row_id="charge-3",
            amount=Decimal("9.00"),
            currency="EUR",
            merchant_alias="Streamlight Media",
            date="2026-11-22",
            source_relpath=self.source,
        )

    def test_p2_alias_currency_letter_suffix_refused(self) -> None:
        """P2-1: digit+ISO+letters refuse in any case (total + uncertain-match)."""
        for alias in (
            "Acme: You paid 999USDMonthly",
            "Acme: You paid 999usdmonthly",
            "Acme: You paid 999UsdMonthly",
            # Compound / plural money suffixes (fail-closed; not exact-set).
            "999 UsdMonthlyFee",
            "999 Usdmonthlys",
            "999 Cadfees",
            "999 Usdplans",
            "Acme 999 UsdMonthlyFee",
        ):
            with self.subTest(alias=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "merchant alias" in msg or "money surface" in msg,
                    msg=str(ctx.exception),
                )
                with self.assertRaises(OnlyWhenFindingError):
                    row = ChargeRow(
                        "r1",
                        "2026-11-03",
                        alias,
                        "cat",
                        Decimal("12.00"),
                        "EUR",
                        "synthetic",
                        "12.00",
                    )
                    build_uncertain_merchant_match_finding(
                        (row,),
                        source_relpath=self.source,
                        candidate_alias=alias,
                    )
        for alias in ("USD Cafe", "1 Euro Shop", "Area 51 Eurostore", "Euronics"):
            with self.subTest(accept=alias):
                self.assertEqual(
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ).merchant_alias,
                    alias,
                )

    def test_p2_alias_save_subscription_claims_refused(self) -> None:
        """P2-2: save/guarantee/subscription/cancel aliases refuse on all paths."""
        for alias in (
            "Acme: You will save 50%",
            "Acme: WeGuarantee your savings",
            "Acme: Your subscription is cancellable",
            # camelCase / fused save claims (incl. save-prefix / mid-camelCase)
            "YouWillSave 50%",
            "Youwillsave50%",
            "Save50%",
            "SaveNow 50%",
            "SaveToday",
            "WeWillSaveNow",
            "savenow",
            "savetoday",
        ):
            with self.subTest(alias=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                _assert_claim_or_binder_refuse(
                    self, ctx.exception, "merchant alias"
                )
                with self.assertRaises(OnlyWhenFindingError):
                    row = ChargeRow(
                        "r1",
                        "2026-11-03",
                        alias,
                        "cat",
                        Decimal("12.00"),
                        "EUR",
                        "synthetic",
                        "12.00",
                    )
                    build_uncertain_merchant_match_finding(
                        (row,),
                        source_relpath=self.source,
                        candidate_alias=alias,
                    )

    def test_p2_three_digit_charge_count_refused(self) -> None:
        """P2-3: ``100 charges`` next to ``across 3 charges`` must refuse."""
        cites = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("30.00"),
                currency="EUR",
                merchant_alias="Acme: You made 100 charges",
                date="2026-11-03",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-2",
                amount=Decimal("5.00"),
                currency="EUR",
                merchant_alias="Northline Transit",
                date="2026-11-14",
                source_relpath=self.source,
            ),
            EvidenceCitation(
                row_id="charge-3",
                amount=Decimal("4.00"),
                currency="EUR",
                merchant_alias="Streamlight Media",
                date="2026-11-22",
                source_relpath=self.source,
            ),
        )
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
        )
        self.assertIn("across 3 charges", summary)
        self.assertIn("100 charges", summary)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-astra-count-100",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
                summary=summary,
                currency="EUR",
                amount=Decimal("39.00"),
                evidence=cites,
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        cites, amount=Decimal("39.00")
                    ),
                    result_amount=Decimal("39.00"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="sum",
                            label=render_sum_step_label(cites),
                            amount=Decimal("39.00"),
                            currency="EUR",
                            row_ids=tuple(c.row_id for c in cites),
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION,),
            )
        self.assertIn("count", str(ctx.exception).lower())

    def test_p3_invoice_alias_refused(self) -> None:
        """P3-1: invoice/id surfaces cannot ride as merchant aliases."""
        for alias in ("Invoice #365", "Acme: Invoice: 42"):
            with self.subTest(alias=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "merchant alias" in msg or "id surface" in msg,
                    msg=str(ctx.exception),
                )

    def test_p3_bind_errors_amount_and_path_free(self) -> None:
        """P3-2: arithmetic/bind refusals must not echo amounts or paths."""
        with self.assertRaises(OnlyWhenFindingError) as amt_ctx:
            make_finding(
                finding_id="finding-astra-addend-echo",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_OBSERVED_TOTAL, (self.cafe,)
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (self.cafe,)
                ),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(self.cafe,),
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        (self.cafe,), amount=Decimal("12.00")
                    ),
                    result_amount=Decimal("12.00"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="addend",
                            label=render_addend_step_label(self.cafe),
                            amount=Decimal("983.44"),
                            currency="EUR",
                            row_ids=("charge-1",),
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION,),
            )
        self.assertNotIn("983.44", str(amt_ctx.exception))
        self.assertNotIn("12.00", str(amt_ctx.exception))
        _assert_exc_amount_free(self, amt_ctx.exception, "983.44", "12.00")

        index = evidence_index_from_charge_rows(
            (
                ChargeRow(
                    "charge-1",
                    "2026-11-03",
                    "Cafe Alba",
                    "cat",
                    Decimal("12.00"),
                    "EUR",
                    "synthetic",
                    "12.00",
                ),
            ),
            source_relpath=self.source,
        )
        wrong = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Cafe Alba",
            date="2026-11-03",
            source_relpath="docs/onlywhen/fixtures/statements/other.csv",
        )
        finding = make_finding(
            finding_id="finding-astra-path-echo",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (wrong,)),
            summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (wrong,)),
            currency="EUR",
            amount=Decimal("12.00"),
            evidence=(wrong,),
            calculation=CalculationTrace(
                expression=render_finding_expression(
                    (wrong,), amount=Decimal("12.00")
                ),
                result_amount=Decimal("12.00"),
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="sum",
                        label=render_sum_step_label((wrong,)),
                        amount=Decimal("12.00"),
                        currency="EUR",
                        row_ids=("charge-1",),
                    ),
                ),
            ),
            labels=(LABEL_OBSERVATION,),
        )
        with self.assertRaises(OnlyWhenFindingError) as path_ctx:
            assert_evidence_bound(finding, index)
        msg = str(path_ctx.exception)
        self.assertNotIn("other.csv", msg)
        self.assertNotIn(self.source, msg)

    def test_p3_top_merchant_aggregates_by_merchant(self) -> None:
        """P3-3: top merchant uses summed amounts, not a single charge."""
        cites = (
            self.cafe,
            self.north,
            EvidenceCitation(
                row_id="charge-3",
                amount=Decimal("9.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-22",
                source_relpath=self.source,
            ),
        )
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
        )
        self.assertIn("top merchant Cafe Alba", summary)
        self.assertNotIn("Northline Transit", summary)
        finding = make_finding(
            finding_id="finding-astra-top-agg",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=summary,
            currency="EUR",
            amount=Decimal("39.00"),
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(
                    cites, amount=Decimal("39.00")
                ),
                result_amount=Decimal("39.00"),
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="sum",
                        label=render_sum_step_label(cites),
                        amount=Decimal("39.00"),
                        currency="EUR",
                        row_ids=tuple(c.row_id for c in cites),
                    ),
                ),
            ),
            labels=(LABEL_OBSERVATION,),
        )
        serialize_finding(finding)


class OnlyWhenAstraFdf2c55DoNotShipTests(unittest.TestCase):
    """Codex Astra DO-NOT-SHIP regressions vs fdf2c55 (PR #130) — 5 P2 + 3 P3."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.cafe = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Cafe Alba",
            date="2026-11-03",
            source_relpath=self.source,
        )
        self.north = EvidenceCitation(
            row_id="charge-2",
            amount=Decimal("18.00"),
            currency="EUR",
            merchant_alias="Northline Transit",
            date="2026-11-14",
            source_relpath=self.source,
        )
        self.stream = EvidenceCitation(
            row_id="charge-3",
            amount=Decimal("9.00"),
            currency="EUR",
            merchant_alias="Streamlight Media",
            date="2026-11-22",
            source_relpath=self.source,
        )

    def _monthly_three(
        self,
        *,
        finding_id: str,
        cites: tuple,
        summary: str,
        amount: Decimal = Decimal("39.00"),
        steps: Optional[tuple] = None,
    ):
        if steps is None:
            steps = (
                CalculationStep(
                    op="sum",
                    label=render_sum_step_label(cites),
                    amount=amount,
                    currency="EUR",
                    row_ids=tuple(c.row_id for c in cites),
                ),
            )
        return make_finding(
            finding_id=finding_id,
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=summary,
            currency="EUR",
            amount=amount,
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(cites, amount=amount),
                result_amount=amount,
                result_currency="EUR",
                steps=steps,
            ),
            labels=(LABEL_OBSERVATION,),
        )

    def test_p2_separated_currency_code_letter_suffix_refused(self) -> None:
        """P2-1: sep + ISO + letters refuse in any case (not only ALLCAPS)."""
        for alias in (
            "Acme: You paid 999 USDMonthly",
            "Acme: You paid 999 UsdMonthly",
            "Acme: You paid 999 usdmonthly",
            "Acme: You paid 999USDMonthly",
            # Mixed casings that are neither ALLCAPS / lowercase / Titlecase.
            "Acme: You paid 999 UsDMonthly",
            "Acme: You paid 999 uSdMonthly",
            "Acme: You paid 999 USdMonthly",
            "Acme: You paid 999 EuRMonthly",
            # Titlecase ISO+suffix must not bypass via generic [A-Z][a-z]+ carve-out.
            "999 Usdmonthly",
            "999 Cadmonthly",
            "999 Eurmonthly",
            "Acme: You paid 999 Usdmonthly",
        ):
            with self.subTest(alias=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("18.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "merchant alias" in msg or "money surface" in msg,
                    msg=str(ctx.exception),
                )
                with self.assertRaises(OnlyWhenFindingError):
                    row = ChargeRow(
                        "r1",
                        "2026-11-03",
                        alias,
                        "cat",
                        Decimal("18.00"),
                        "EUR",
                        "synthetic",
                        "18.00",
                    )
                    build_uncertain_merchant_match_finding(
                        (row,),
                        source_relpath=self.source,
                        candidate_alias=alias,
                    )
        for alias in (
            "USD Cafe",
            "1 Euro Shop",
            "Eurostore",
            "Area 51 Eurostore",
            "Euronics",
        ):
            with self.subTest(accept=alias):
                self.assertEqual(
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ).merchant_alias,
                    alias,
                )

    def test_p2_allcaps_fused_save_claims_refused(self) -> None:
        """P2-2: ``SAVENOW`` / ``YOUWILLSAVE50%`` refuse after skeleton collapse."""
        for alias in (
            "Acme: SAVENOW 50%",
            "Acme: YOUWILLSAVE50% TODAY",
            "SAVENOW",
            "YOUWILLSAVE50%",
        ):
            with self.subTest(alias=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                _assert_claim_or_binder_refuse(
                    self, ctx.exception, "merchant alias"
                )
                with self.assertRaises(OnlyWhenFindingError):
                    row = ChargeRow(
                        "r1",
                        "2026-11-03",
                        alias,
                        "cat",
                        Decimal("12.00"),
                        "EUR",
                        "synthetic",
                        "12.00",
                    )
                    build_uncertain_merchant_match_finding(
                        (row,),
                        source_relpath=self.source,
                        candidate_alias=alias,
                    )

    def test_p2_zero_and_glued_count_noun_refused(self) -> None:
        """P2-3: ``0 charges`` and ``100 observed charges`` must refuse."""
        for alias in (
            "Acme: You made 0 charges",
            "Acme: 100 observed charges",
        ):
            with self.subTest(alias=alias):
                cites = (
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("30.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ),
                    EvidenceCitation(
                        row_id="charge-2",
                        amount=Decimal("5.00"),
                        currency="EUR",
                        merchant_alias="Northline Transit",
                        date="2026-11-14",
                        source_relpath=self.source,
                    ),
                    EvidenceCitation(
                        row_id="charge-3",
                        amount=Decimal("4.00"),
                        currency="EUR",
                        merchant_alias="Streamlight Media",
                        date="2026-11-22",
                        source_relpath=self.source,
                    ),
                )
                summary = render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
                )
                self.assertIn("across 3 charges", summary)
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly_three(
                        finding_id="finding-astra-count-glue",
                        cites=cites,
                        summary=summary,
                    )
                self.assertIn("count", str(ctx.exception).lower())

    def test_p2_false_arithmetic_survives_merchant_masking_refused(self) -> None:
        """P2-4: equation / residual digits inside merchant aliases must refuse."""
        for alias in (
            "Acme: 12 + 18 equals 999",
            "Acme: November total is 999",
            "Acme: 12 & 18 yield 999",
            "Acme: 12 & 18 make 999",
            "Acme: 12 & 18 gives 999",
        ):
            with self.subTest(alias=alias):
                cites = (
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ),
                    self.north,
                    self.stream,
                )
                steps = (
                    CalculationStep(
                        op="addend",
                        label=render_addend_step_label(cites[0]),
                        amount=Decimal("12.00"),
                        currency="EUR",
                        row_ids=("charge-1",),
                    ),
                    CalculationStep(
                        op="addend",
                        label=render_addend_step_label(cites[1]),
                        amount=Decimal("18.00"),
                        currency="EUR",
                        row_ids=("charge-2",),
                    ),
                    CalculationStep(
                        op="addend",
                        label=render_addend_step_label(cites[2]),
                        amount=Decimal("9.00"),
                        currency="EUR",
                        row_ids=("charge-3",),
                    ),
                    CalculationStep(
                        op="sum",
                        label=render_sum_step_label(cites),
                        amount=Decimal("39.00"),
                        currency="EUR",
                        row_ids=tuple(c.row_id for c in cites),
                    ),
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly_three(
                        finding_id="finding-astra-arith-mask",
                        cites=cites,
                        summary=render_finding_summary(
                            SUMMARY_TEMPLATE_TOTAL_ONLY, cites
                        ),
                        steps=steps,
                    )
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "equation" in msg
                    or "residual" in msg
                    or "adjacent" in msg
                    or "money figure" in msg,
                    msg=str(ctx.exception),
                )
        # Legitimate digit-bearing merchants still ACCEPT.
        seven = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="7-Eleven",
            date="2026-11-03",
            source_relpath=self.source,
        )
        ok = make_finding(
            finding_id="finding-astra-seven-ok",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (seven,)),
            summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (seven,)),
            currency="EUR",
            amount=Decimal("12.00"),
            evidence=(seven,),
            calculation=CalculationTrace(
                expression=render_finding_expression(
                    (seven,), amount=Decimal("12.00")
                ),
                result_amount=Decimal("12.00"),
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="addend",
                        label=render_addend_step_label(seven),
                        amount=Decimal("12.00"),
                        currency="EUR",
                        row_ids=("charge-1",),
                    ),
                    CalculationStep(
                        op="sum",
                        label=render_sum_step_label((seven,)),
                        amount=Decimal("12.00"),
                        currency="EUR",
                        row_ids=("charge-1",),
                    ),
                ),
            ),
            labels=(LABEL_OBSERVATION,),
        )
        self.assertEqual(ok.evidence[0].merchant_alias, "7-Eleven")

    def test_p2_glued_sentence_boundary_refund_claim_refused(self) -> None:
        """P2-5: glued ``!``/``.`` sentence claims refuse; dotted merchants accept."""
        for alias in (
            "Acme!All charges were refunded",
            "Acme!ALL CHARGES WERE REFUNDED",
            "Acme.All charges were refunded",
            "Acme.ALL charges were refunded",
            "Acme.ALL CHARGES WERE REFUNDED",
            "Acme. All charges were refunded",
            # TLD / honorific carve-outs must not ignore trailing claim prose.
            "Acme.Com All charges were refunded",
            "Amazon.com All charges were refunded",
            "Dr. All charges were refunded",
            "St. You were overcharged",
        ):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                self.assertIn("sentence", str(ctx.exception).lower())
                with self.assertRaises(OnlyWhenFindingError):
                    row = ChargeRow(
                        "r1",
                        "2026-11-03",
                        alias,
                        "cat",
                        Decimal("12.00"),
                        "EUR",
                        "synthetic",
                        "12.00",
                    )
                    build_uncertain_merchant_match_finding(
                        (row,),
                        source_relpath=self.source,
                        candidate_alias=alias,
                    )
        # Dotted initials / TLDs / domains / honorifics still ACCEPT.
        for alias in (
            "Amazon.com",
            "Amazon.Com",
            "Shop.COM",
            "Shop.Com",
            "Shop.org",
            "Foo.net",
            "Bar.io",
            "Baz.co",
            "Qux.ai",
            "J.Crew",
            "U.S. Bank",
            "A.B Corp",
            "St. Louis",
            "Dr. Pepper",
            "Mr. Smith",
            "Mrs. Smith",
            "Ms. Smith",
            "Mt. Everest",
            "Ft. Worth",
        ):
            with self.subTest(accept=alias):
                self.assertEqual(
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ).merchant_alias,
                    alias,
                )

    def test_p3_merchant_names_ending_in_less_accepted(self) -> None:
        """P3-1: ``Verizon Wireless`` / ``Payless`` must not false-refuse."""
        for alias in ("Verizon Wireless", "Payless"):
            with self.subTest(alias=alias):
                row = ChargeRow(
                    "r1",
                    "2026-11-03",
                    alias,
                    "cat",
                    Decimal("12.00"),
                    "EUR",
                    "synthetic",
                    "12.00",
                )
                finding = build_uncertain_merchant_match_finding(
                    (row,),
                    source_relpath=self.source,
                    candidate_alias=alias,
                )
                self.assertIn(alias, finding.title)
                payload = serialize_finding(finding)
                finding_from_dict(payload)
        # Real dangling ``less`` operator still refuses.
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-astra-less-op",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary="Charges less",
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(self.cafe,),
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        (self.cafe,), amount=Decimal("12.00")
                    ),
                    result_amount=Decimal("12.00"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="sum",
                            label=render_sum_step_label((self.cafe,)),
                            amount=Decimal("12.00"),
                            currency="EUR",
                            row_ids=("charge-1",),
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION,),
            )
        msg = str(ctx.exception).lower()
        self.assertTrue(
            "equation" in msg or "template" in msg,
            msg=str(ctx.exception),
        )

    def test_p3_cross_month_monthly_total_refused(self) -> None:
        """P3-2: ``monthly_total`` spanning Oct+Nov must fail closed."""
        cites = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-10-03",
                source_relpath=self.source,
            ),
            self.north,
            self.stream,
        )
        steps = (
            CalculationStep(
                op="addend",
                label="Cafe Alba on 2026-10-03",
                amount=Decimal("12.00"),
                currency="EUR",
                row_ids=("charge-1",),
            ),
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cites[1]),
                amount=Decimal("18.00"),
                currency="EUR",
                row_ids=("charge-2",),
            ),
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cites[2]),
                amount=Decimal("9.00"),
                currency="EUR",
                row_ids=("charge-3",),
            ),
            CalculationStep(
                op="sum",
                label="Observed total",
                amount=Decimal("39.00"),
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                finding_id="finding-astra-cross-month",
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed total",
                summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, cites),
                currency="EUR",
                amount=Decimal("39.00"),
                evidence=cites,
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        cites, amount=Decimal("39.00")
                    ),
                    result_amount=Decimal("39.00"),
                    result_currency="EUR",
                    steps=steps,
                ),
                labels=(LABEL_OBSERVATION,),
            )
        self.assertIn("year-month", str(ctx.exception).lower())
        # Serialize / deserialize path also refuses.
        rows = (
            ChargeRow(
                "charge-1",
                "2026-10-03",
                "Cafe Alba",
                "dining",
                Decimal("12.00"),
                "EUR",
                "synthetic",
                "12.00",
            ),
            ChargeRow(
                "charge-2",
                "2026-11-14",
                "Northline Transit",
                "transit",
                Decimal("18.00"),
                "EUR",
                "synthetic",
                "18.00",
            ),
            ChargeRow(
                "charge-3",
                "2026-11-22",
                "Streamlight Media",
                "media",
                Decimal("9.00"),
                "EUR",
                "synthetic",
                "9.00",
            ),
        )
        # Build a same-month finding then mutate dates via dict to hit
        # finding_from_dict / assert_evidence_bound fail-closed.
        same_month = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath=self.source,
            ),
            self.north,
            self.stream,
        )
        ok = make_finding(
            finding_id="finding-astra-cross-dict",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, same_month),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_ONLY, same_month
            ),
            currency="EUR",
            amount=Decimal("39.00"),
            evidence=same_month,
            calculation=CalculationTrace(
                expression=render_finding_expression(
                    same_month, amount=Decimal("39.00")
                ),
                result_amount=Decimal("39.00"),
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="addend",
                        label=render_addend_step_label(same_month[0]),
                        amount=Decimal("12.00"),
                        currency="EUR",
                        row_ids=("charge-1",),
                    ),
                    CalculationStep(
                        op="addend",
                        label=render_addend_step_label(same_month[1]),
                        amount=Decimal("18.00"),
                        currency="EUR",
                        row_ids=("charge-2",),
                    ),
                    CalculationStep(
                        op="addend",
                        label=render_addend_step_label(same_month[2]),
                        amount=Decimal("9.00"),
                        currency="EUR",
                        row_ids=("charge-3",),
                    ),
                    CalculationStep(
                        op="sum",
                        label=render_sum_step_label(same_month),
                        amount=Decimal("39.00"),
                        currency="EUR",
                        row_ids=tuple(c.row_id for c in same_month),
                    ),
                ),
            ),
            labels=(LABEL_OBSERVATION,),
        )
        payload = serialize_finding(ok)
        payload["evidence"][0]["date"] = "2026-10-03"
        payload["calculation"]["steps"][0]["label"] = "Cafe Alba on 2026-10-03"
        with self.assertRaises(OnlyWhenFindingError) as dict_ctx:
            finding_from_dict(payload)
        self.assertIn("year-month", str(dict_ctx.exception).lower())
        # Index from the cross-month CSV rows remains constructible; the
        # finding gate above is the closed refusal path.
        idx = evidence_index_from_charge_rows(rows, source_relpath=self.source)
        self.assertTrue(idx)

    def test_p3_november_aggregate_refusal_is_amount_free(self) -> None:
        """P3-3: rejected aggregate must not disclose computed totals."""
        csv_text = (
            "date,merchant_alias,category,amount_eur,currency,note\n"
            "2026-11-03,Cafe Alba,dining,12.00,EUR,synthetic\n"
            "2026-11-14,Northline Transit,transit,18.00,EUR,synthetic\n"
            "2026-11-22,Streamlight Media,subscriptions,9.00,EUR,synthetic\n"
            "2026-11-26,Another Cafe,dining,44.77,EUR,synthetic\n"
        )
        analysis = analyze_charges_csv_text(csv_text)
        self.assertEqual(len(analysis.rows), 4)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(
                analysis, source_relpath=self.source
            )
        msg = str(ctx.exception)
        self.assertNotIn("39", msg)
        self.assertNotIn("83", msg)
        self.assertNotIn("44.77", msg)
        self.assertNotIn("83.77", msg)
        _assert_exc_amount_free(self, ctx.exception, "39.00", "83.77", "44.77")


class OnlyWhenCursorSourceQaTitlecaseTldDoNotShipTests(unittest.TestCase):
    """Cursor source QA DO-NOT-SHIP regressions (PR #130) — Titlecase ISO + TLD/honorific."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"

    def test_p2_titlecase_iso_suffix_money_surface_refused(self) -> None:
        """P2: Titlecase ``Usdmonthly`` / ``Eurmonthly`` must not bypass money gate."""
        for alias in (
            "999 Usdmonthly",
            "999 Cadmonthly",
            "999 Eurmonthly",
            "999 USDMonthly",
            "999 UsdMonthly",
            "999 usdmonthly",
            "999 UsDMonthly",
            "Acme: You paid 999 Usdmonthly",
        ):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("18.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "merchant alias" in msg or "money surface" in msg,
                    msg=str(ctx.exception),
                )
                with self.assertRaises(OnlyWhenFindingError):
                    row = ChargeRow(
                        "r1",
                        "2026-11-03",
                        alias,
                        "cat",
                        Decimal("18.00"),
                        "EUR",
                        "synthetic",
                        "18.00",
                    )
                    build_uncertain_merchant_match_finding(
                        (row,),
                        source_relpath=self.source,
                        candidate_alias=alias,
                    )
        for alias in (
            "1 Euro Shop",
            "Eurostore",
            "Area 51 Eurostore",
            "Euronics",
            "USD Cafe",
        ):
            with self.subTest(accept=alias):
                self.assertEqual(
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ).merchant_alias,
                    alias,
                )

    def test_p2_tld_honorific_trailing_claim_prose_refused(self) -> None:
        """P2: TLD/honorific carve-outs must not ignore trailing claim prose."""
        for alias in (
            "Acme.Com All charges were refunded",
            "Amazon.com All charges were refunded",
            "Dr. All charges were refunded",
            "St. You were overcharged",
            "Acme.ALL charges were refunded",
            "Acme!All charges were refunded",
        ):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                self.assertIn("sentence", str(ctx.exception).lower())
                with self.assertRaises(OnlyWhenFindingError):
                    row = ChargeRow(
                        "r1",
                        "2026-11-03",
                        alias,
                        "cat",
                        Decimal("12.00"),
                        "EUR",
                        "synthetic",
                        "12.00",
                    )
                    build_uncertain_merchant_match_finding(
                        (row,),
                        source_relpath=self.source,
                        candidate_alias=alias,
                    )
        for alias in (
            "Amazon.com",
            "Amazon.Com",
            "Shop.COM",
            "Shop.Com",
            "J.Crew",
            "U.S. Bank",
            "A.B Corp",
            "St. Louis",
            "Dr. Pepper",
            "Mt. Hood",
            "Ft. Worth",
            "Mr. Coffee",
            "Mrs. Smith",
            "Ms. Smith",
        ):
            with self.subTest(accept=alias):
                self.assertEqual(
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ).merchant_alias,
                    alias,
                )


class OnlyWhenCursorSourceQaP3ResidualTests(unittest.TestCase):
    """Cursor source QA P3 residuals on PR #130 — honorific / Euro / ISO stem."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"

    def test_p3_honorific_financial_tokens_refused(self) -> None:
        """P3: honorific carve-out must refuse financial/claim keywords."""
        for alias in (
            "Dr. Observed Total",
            "Dr. All Charges",
            # Cursor source QA P3 — expanded honorific financial denylist.
            "Dr. Estimated",
            "Dr. Estimate",
            "Dr. Note",
            "Dr. Cost",
            "Dr. Plan",
            "Dr. Payment Plan",
            "Dr. Statement Note",
            "Dr. Estimated Cost",
        ):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                self.assertIn("sentence", str(ctx.exception).lower())
                with self.assertRaises(OnlyWhenFindingError):
                    row = ChargeRow(
                        "r1",
                        "2026-11-03",
                        alias,
                        "cat",
                        Decimal("12.00"),
                        "EUR",
                        "synthetic",
                        "12.00",
                    )
                    build_uncertain_merchant_match_finding(
                        (row,),
                        source_relpath=self.source,
                        candidate_alias=alias,
                    )
        for alias in (
            "Dr. Pepper",
            "St. Louis",
            "Mt. Hood",
            "Ft. Worth",
            "Mr. Coffee",
        ):
            with self.subTest(accept=alias):
                self.assertEqual(
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ).merchant_alias,
                    alias,
                )

    def test_p3_bare_euro_amount_refused_merchant_euro_accepted(self) -> None:
        """P3: bare ``999 Euro(s)`` refuse; ``1 Euro Shop`` / brands accept."""
        for alias in (
            "999 Euros",
            "999 Euro",
            # Cursor source QA P2 — Euro carve-out must not fail open.
            "999 Euro Total",
            "999 Euro Charges",
            "999 Euro Observed",
            "999 Euros Total",
            "50 Euro Refund",
            "999 Euro Monthly Fee",
            "999 Euro\xa0Total",
        ):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "merchant alias" in msg or "money surface" in msg,
                    msg=str(ctx.exception),
                )
        for alias in (
            "1 Euro Shop",
            "Eurostore",
            "Euronics",
            "Area 51 Eurostore",
        ):
            with self.subTest(accept=alias):
                self.assertEqual(
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ).merchant_alias,
                    alias,
                )

    def test_p3_titlecase_iso_ordinary_stems_accepted(self) -> None:
        """P3: ``Cadence`` / ``Audible`` accept; money-surface ISO suffixes refuse."""
        for alias in (
            "999 USDMonthly",
            "999 UsdMonthly",
            "999 Usdmonthly",
            "999 usdmonthly",
            "999 Cadmonthly",
            "999 Eurmonthly",
            "999 UsDMonthly",
            "999 EuRMonthly",
            "999USDMonthly",
            "999usdmonthly",
        ):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("18.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "merchant alias" in msg or "money surface" in msg,
                    msg=str(ctx.exception),
                )
        for alias in (
            "12 Cadence",
            "9 Audible",
            "1 Euro Shop",
            "Eurostore",
        ):
            with self.subTest(accept=alias):
                self.assertEqual(
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ).merchant_alias,
                    alias,
                )


class OnlyWhenCursorSourceQaEuroHonorificDoNotShipTests(unittest.TestCase):
    """Cursor source QA DO-NOT-SHIP (PR #130) — Euro carve-out P2 + honorific P3."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"

    def _refuse_money_or_alias(self, alias: str) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            )
        msg = str(ctx.exception).lower()
        self.assertTrue(
            "merchant alias" in msg or "money surface" in msg or "sentence" in msg,
            msg=str(ctx.exception),
        )

    def _accept_alias(self, alias: str) -> None:
        self.assertEqual(
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            ).merchant_alias,
            alias,
        )

    def test_p2_euro_merchant_noun_carve_out_fail_closed(self) -> None:
        """P2: never exempt ``Euros``; singular ``Euro`` only + retail noun EOA."""
        for alias in (
            "999 Euro Total",
            "999 Euro Charges",
            "999 Euro Observed",
            "999 Euros Total",
            "50 Euro Refund",
            "999 Euro Monthly Fee",
            "999 Euro\xa0Total",
            "999 Euro",
            "999 Euros",
        ):
            with self.subTest(refuse=alias):
                self._refuse_money_or_alias(alias)
                with self.assertRaises(OnlyWhenFindingError):
                    row = ChargeRow(
                        "r1",
                        "2026-11-03",
                        alias,
                        "cat",
                        Decimal("12.00"),
                        "EUR",
                        "synthetic",
                        "12.00",
                    )
                    build_uncertain_merchant_match_finding(
                        (row,),
                        source_relpath=self.source,
                        candidate_alias=alias,
                    )
        for alias in ("1 Euro Shop", "Eurostore", "Euronics"):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p3_honorific_expanded_financial_denylist(self) -> None:
        """P3: honorific carve-out refuses expanded financial/claim tokens."""
        for alias in (
            "Dr. Estimated",
            "Dr. Estimate",
            "Dr. Note",
            "Dr. Cost",
            "Dr. Plan",
            "Dr. Payment Plan",
            "Dr. Statement Note",
            "Dr. Estimated Cost",
        ):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )
                self.assertIn("sentence", str(ctx.exception).lower())
        for alias in (
            "Dr. Pepper",
            "St. Louis",
            "Mt. Hood",
            "Ft. Worth",
            "Mr. Coffee",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)


class OnlyWhenCursorSourceQaFinalP3BillingDenylistTests(unittest.TestCase):
    """Final Cursor source QA P3 residuals — honorific + digit+ISO billing."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"

    def _refuse(self, alias: str) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            )
        msg = str(ctx.exception).lower()
        self.assertTrue(
            "merchant alias" in msg
            or "money surface" in msg
            or "sentence" in msg,
            msg=str(ctx.exception),
        )
        with self.assertRaises(OnlyWhenFindingError):
            row = ChargeRow(
                "r1",
                "2026-11-03",
                alias,
                "cat",
                Decimal("12.00"),
                "EUR",
                "synthetic",
                "12.00",
            )
            build_uncertain_merchant_match_finding(
                (row,),
                source_relpath=self.source,
                candidate_alias=alias,
            )

    def _accept(self, alias: str) -> None:
        self.assertEqual(
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            ).merchant_alias,
            alias,
        )

    def test_p3_honorific_billing_vocabulary_refused(self) -> None:
        """P3: honorific denylist covers billing/financial proper-noun tokens."""
        for alias in (
            "Dr. Overcharge",
            "Dr. Premium",
            "Dr. Deductible",
            "Dr. Expense",
            "Dr. Expenses",
            "Dr. Surcharge",
            "Dr. Reimbursement",
            "Dr. Payable",
            "Dr. Receivable",
        ):
            with self.subTest(refuse=alias):
                self._refuse(alias)
        for alias in (
            "Dr. Pepper",
            "St. Louis",
            "Mt. Hood",
            "Ft. Worth",
            "Mr. Coffee",
        ):
            with self.subTest(accept=alias):
                self._accept(alias)

    def test_p3_digit_iso_stem_trailing_claim_tokens_refused(self) -> None:
        """P3: allowlisted digit+ISO stems refuse trailing claim/billing tokens."""
        for alias in (
            "12 Cadence Total",
            "999 Cadence Fee",
            "9 Audible Monthly",
            "51 Eurostore Total",
        ):
            with self.subTest(refuse=alias):
                self._refuse(alias)
        for alias in (
            "12 Cadence",
            "9 Audible",
            "1 Euro Shop",
            "Eurostore",
            "Euronics",
        ):
            with self.subTest(accept=alias):
                self._accept(alias)


class OnlyWhenCodexAstraQaTwelveFindingsTests(unittest.TestCase):
    """Codex Astra QA — close all 12 P2/P3 findings on PR #130."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.north = EvidenceCitation(
            row_id="charge-2",
            amount=Decimal("18.00"),
            currency="EUR",
            merchant_alias="Northline Transit",
            date="2026-11-14",
            source_relpath=self.source,
        )
        self.stream = EvidenceCitation(
            row_id="charge-3",
            amount=Decimal("9.00"),
            currency="EUR",
            merchant_alias="Streamlight Media",
            date="2026-11-22",
            source_relpath=self.source,
        )

    def _refuse_alias(self, alias: str) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            )
        msg = str(ctx.exception).lower()
        self.assertTrue(
            "merchant alias" in msg
            or "money surface" in msg
            or "sentence" in msg
            or "claim text" in msg,
            msg=str(ctx.exception),
        )
        with self.assertRaises(OnlyWhenFindingError):
            row = ChargeRow(
                "r1",
                "2026-11-03",
                alias,
                "cat",
                Decimal("12.00"),
                "EUR",
                "synthetic",
                "12.00",
            )
            build_uncertain_merchant_match_finding(
                (row,),
                source_relpath=self.source,
                candidate_alias=alias,
            )

    def _accept_alias(self, alias: str) -> None:
        self.assertEqual(
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            ).merchant_alias,
            alias,
        )

    def _monthly(
        self,
        cites: tuple[EvidenceCitation, ...],
        *,
        summary: Optional[str] = None,
        amount: Optional[Decimal] = None,
    ) -> Finding:
        total = amount or sum((c.amount for c in cites), Decimal("0.00"))
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        return make_finding(
            finding_id="finding-astra-twelve",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=summary
            or render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, cites),
            currency="EUR",
            amount=total,
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(cites, amount=total),
                result_amount=total,
                result_currency="EUR",
                steps=steps,
            ),
            labels=(LABEL_OBSERVATION,),
        )

    def test_p2_1_unsupported_currency_amounts_refused(self) -> None:
        """P2-1: ``999 in USD`` / ``paidusd999`` refuse; ordinary merchants accept."""
        for alias in (
            "Acme: You paid 999 in USD",
            "Acme: paidusd999",
            "paidusd999",
            "Acme: You paid 999 of EUR",
            # run16: host-glued money verb + ISO, parenthetical currency label.
            "Acme: youpaidusd999",
            "Acme: You paid 999 (currency USD)",
            "Acme: You paid 999 using USD",
            "Acme: charged 999 via EUR",
            "theypaidusd12",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for alias in (
            "Coiffeur 24",
            "COIFFEUR 24",
            "USD Cafe",
            "1 Euro Shop",
            "CHEVRON 24",
            "FLEUR 24",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p2_2_fused_savings_promotions_refused(self) -> None:
        """P2-2: fused ``…SAVENOW`` / ``…SAVETODAY`` promo words refuse."""
        for alias in (
            "Acme: YOUWILLSAVENOW 50%",
            "Acme: YOUSAVETODAY 50%",
            "YOUWILLSAVENOW",
            "YOUSAVETODAY 50%",
            "Acme: YOUWILLSAVE50%",
            "SAVENOW",
            # run16: promo tails beyond now/today/more.
            "Acme: YOUWILLSAVEUPTO 50%",
            "Acme: YOUSAVEANEXTRA 50%",
            "YOUWILLSAVEUPTO",
            "YOUSAVEANEXTRA",
            "Acme: SAVEMORE 50%",
            "Acme: SAVEOVER 50%",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p2_3_contradictory_charge_counts_refused(self) -> None:
        """P2-3: zero-padded and arbitrarily modified false counts refuse."""
        for alias in (
            "Acme: You made 09 charges",
            "Acme: 100 monthly charges",
            "Acme: 100 annual charges",
            "Acme: 100 yearly charges",
            "Acme: 100 weekly charges",
            "Acme: 100 daily charges",
            "Acme: 100 quarterly charges",
            "Acme: 100 recurring charges",
            # run16: qualitative modifiers still bind the false count.
            "Acme: 100 duplicate charges",
            "Acme: 99 separate charges",
            "Acme: 100 distinct charges",
            "Acme: 50 additional charges",
            "Acme: 12 repeated charges",
            # Structural: any ordinary intervening modifier binds the count
            # (not an adjective allowlist).
            "Acme: 100 successful charges",
            "Acme: 100 unsuccessful charges",
            "Acme: 100 failed charges",
            "Acme: 100 pending charges",
            "Acme: 100 approved charges",
            "Acme: 100 completed charges",
            "Acme: 100 processed charges",
            "Acme: 100 authorized charges",
            "Acme: 100 declined charges",
            "Acme: 100 previous charges",
            "Acme: 100 prior charges",
            "Acme: 100 new charges",
            "Acme: 100 old charges",
            "Acme: 100 fake charges",
            "Acme: 100 bogus charges",
            "Acme: 100 consecutive charges",
            "Acme: 100 semi-annual charges",
            "Acme: 12 bogus bills",
            "Acme: 99 prior debits",
            "Acme: 100 fabricated entries",
            "Acme: 99 prior payments",
            "Acme: 100 new entries",
            "Acme: 50 fake items",
        ):
            with self.subTest(refuse=alias):
                cites = (
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("30.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ),
                    EvidenceCitation(
                        row_id="charge-2",
                        amount=Decimal("5.00"),
                        currency="EUR",
                        merchant_alias="Northline Transit",
                        date="2026-11-14",
                        source_relpath=self.source,
                    ),
                    EvidenceCitation(
                        row_id="charge-3",
                        amount=Decimal("4.00"),
                        currency="EUR",
                        merchant_alias="Streamlight Media",
                        date="2026-11-22",
                        source_relpath=self.source,
                    ),
                )
                summary = render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(cites, summary=summary)
                self.assertIn("count", str(ctx.exception).lower())
        # Matching counts still accept; digit-bearing merchants stay unbound.
        for ok_alias in (
            "Acme: You made 3 charges",
            "Acme: 3 charges",
            "Acme: 3 successful charges",
            "3M",
            "7-Eleven",
            "Coiffeur 24",
        ):
            with self.subTest(accept=ok_alias):
                cites_ok = (
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("30.00"),
                        currency="EUR",
                        merchant_alias=ok_alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ),
                    EvidenceCitation(
                        row_id="charge-2",
                        amount=Decimal("5.00"),
                        currency="EUR",
                        merchant_alias="Northline Transit",
                        date="2026-11-14",
                        source_relpath=self.source,
                    ),
                    EvidenceCitation(
                        row_id="charge-3",
                        amount=Decimal("4.00"),
                        currency="EUR",
                        merchant_alias="Streamlight Media",
                        date="2026-11-22",
                        source_relpath=self.source,
                    ),
                )
                self._monthly(
                    cites_ok,
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites_ok
                    ),
                )

    def test_p2_4_false_arithmetic_inflections_refused(self) -> None:
        """P2-4: ``added up to`` / ``worked out to`` false equations refuse."""
        for alias in (
            "Acme: 12 & 18 added up to 999",
            "Acme: 12 & 18 worked out to 999",
            "Acme: 12 & 18 adding up to 999",
            "Acme: 12 & 18 working out to 999",
            # run16: summed/amounted inflections recognized elsewhere.
            "Acme: 12 & 18 summed to 999",
            "Acme: 12 & 18 amounted to 999",
            "Acme: 12 & 18 summing to 999",
            "Acme: 12 + 18 summed to 999",
        ):
            with self.subTest(refuse=alias):
                cites = (
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ),
                    self.north,
                    self.stream,
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(cites)
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "equation" in msg
                    or "residual" in msg
                    or "adjacent" in msg
                    or "money figure" in msg,
                    msg=str(ctx.exception),
                )

    def test_p2_5_false_short_totals_refused(self) -> None:
        """P2-5: ``November total is 99 today`` refuses without money extraction."""
        for alias in (
            "Acme: November total is 99 today",
            "Acme: November total is 999",
            # run16: was / is-now soft equality heads.
            "Acme: November total was 99 today",
            "Acme: November total is now 99 today",
            "Acme: November total were 99 today",
            "Acme: November total is currently 99",
        ):
            with self.subTest(refuse=alias):
                cites = (
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ),
                    self.north,
                    self.stream,
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(cites)
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "residual" in msg
                    or "equation" in msg
                    or "money figure" in msg
                    or "adjacent" in msg,
                    msg=str(ctx.exception),
                )

    def test_p2_6_unsupported_refund_sentences_refused(self) -> None:
        """P2-6: digit/accent period and ``!100%`` refund sentences refuse."""
        for alias in (
            "Acme 24. All charges were refunded",
            "Café. All charges were refunded",
            "Acme!100% refunded",
            "Acme. All charges were refunded",
            "Acme!All charges were refunded",
            # run16: standalone digit and closing-paren period stems.
            "Acme 7. All charges were refunded",
            "Acme (UK). All charges were refunded",
            "Acme (EU). All charges were refunded",
            "Store 9. All charges were refunded",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for alias in (
            "Amazon.com",
            "Dr. Pepper",
            "St. Louis",
            "J.Crew",
            "www.amazon.com",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p2_7_unsupported_transaction_dates_refused(self) -> None:
        """P2-7: asserted transaction dates in aliases refuse."""
        for alias in (
            "Acme: Your latest charge is dated 2026-10-01",
            "Acme: charge dated 2026-10-01",
            "Acme: posted on 2026-10-01",
            "Acme: transaction date 2026-11-01",
            "Acme: as of 2026-10-01",
            "Acme: Your latest charge is dated 14.10.2026",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        # Matching evidence date still refuses in the alias (aliases must not
        # assert transaction dates); ordinary merchants without date cues accept.
        self._refuse_alias("Acme: dated 2026-11-03")
        for alias in ("Cafe Alba", "Northline Transit", "Acme Store 2026"):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p3_1_digitless_merchant_titles_accepted(self) -> None:
        """P3-1: ``The New York Times`` / ``Disney+`` / ``Paramount+`` accept."""
        for alias in (
            "The New York Times",
            "Disney+",
            "Paramount+",
            # run16: word-form Plus and Unicode letter before +.
            "Disney Plus",
            "Paramount Plus",
            "Café+",
            "Hulu Plus",
        ):
            with self.subTest(accept=alias):
                row = ChargeRow(
                    "r1",
                    "2026-11-03",
                    alias,
                    "cat",
                    Decimal("12.00"),
                    "EUR",
                    "synthetic",
                    "12.00",
                )
                finding = build_uncertain_merchant_match_finding(
                    (row,),
                    source_relpath=self.source,
                    candidate_alias=alias,
                )
                self.assertIn(alias, finding.title)
                payload = serialize_finding(finding)
                finding_from_dict(payload)
        # Real dangling ops on digitless summaries still refuse.
        cafe = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Cafe Alba",
            date="2026-11-03",
            source_relpath=self.source,
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._monthly((cafe,), summary="Charges less")
        msg = str(ctx.exception).lower()
        self.assertTrue(
            "equation" in msg or "template" in msg,
            msg=str(ctx.exception),
        )

    def test_p3_2_domain_merchants_accepted(self) -> None:
        """P3-2: multi-part ccTLDs and ``/BILL`` paths accept; prose refuses."""
        for alias in (
            "Amazon.co.uk",
            "APPLE.COM/BILL",
            "Amazon.com",
            "Shop.com.au",
            # run16: www host labels.
            "www.amazon.com",
            "www.apple.com/bill",
            "www.shop.co.uk",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)
        for alias in (
            "Amazon.co.uk All charges were refunded",
            "APPLE.COM/BILL refunded",
            "Amazon.com All charges were refunded",
            "www.amazon.com All charges were refunded",
            "www.apple.com/bill refunded",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p3_3_one_row_breakdown_accepted(self) -> None:
        """P3-3: single-citation ``per_merchant_breakdown`` summaries accept."""
        for alias in ("Café (Lisboa)", "Amazon.com", "Dr. Pepper"):
            with self.subTest(accept=alias):
                cite = EvidenceCitation(
                    row_id="charge-1",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    merchant_alias=alias,
                    date="2026-11-03",
                    source_relpath=self.source,
                )
                summary = render_finding_summary(
                    SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN, (cite,)
                )
                self.assertIn(f"€12.00 at {alias}", summary)
                finding = self._monthly((cite,), summary=summary)
                serialize_finding(finding)

    def test_p3_4_billing_token_punctuation_refused(self) -> None:
        """P3-4: ``(Fee)`` / ``Fee2`` / ``Monthly-Fee`` refuse like bare ``Fee``."""
        for alias in (
            "999 Cadence (Fee)",
            "12 Cadence Monthly-Fee",
            "999 Cadence Fee",
            "12 Cadence Total",
            # run16: dotted initialisms and CamelCase compounds.
            "999 Cadence (F.E.E.)",
            "12 Cadence (MonthlyFee)",
            "999 Cadence (T.O.T.A.L.)",
            "12 Cadence (AnnualTotal)",
            "9 Audible (Fee)",
            # Trailing digits on alphabetic billing stems.
            "999 Cadence Fee2",
            "999 Cadence Fee22",
            "999 Cadence (Fee2)",
            "12 Cadence Fee2",
            "999 Cadence Billing2",
            "999 Cadence Charge2",
            "12 Cadence (Billing22)",
            "9 Audible Fee2",
            "999 Cadence MonthlyFee2",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for alias in (
            "12 Cadence",
            "9 Audible",
            "1 Euro Shop",
            "3M",
            "7-Eleven",
            "COIFFEUR 24",
            "CHEVRON 24",
            "FLEUR 24",
            "CHAUFFEUR 24",
            "TRAITEUR 24",
            "Coiffeur 24",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p3_5_honorific_financial_inflections_refused(self) -> None:
        """P3-5: honorific trailing financial inflections refuse."""
        for alias in (
            "Dr. Fully Reimbursed",
            "Dr. Overcharged",
            "Dr. Undercharged",
            "Dr. Overcharge",
            "Dr. Refunded",
            "Dr. Credited",
            "Dr. Debited",
            "Dr. Deducted",
            "Dr. Assessed",
            "Dr. Invoiced",
            "Dr. Prorated",
            "Dr. Waived",
            "Dr. Disputed",
            "Dr. Settled",
            # run16: silent-e -ing and irregular paid participles.
            "Dr. Overcharging",
            "Dr. Reimbursing",
            "Dr. Overpaid",
            "Dr. Underpaying",
            "Dr. Underpaid",
            "Mr. Overcharging",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for alias in (
            "Dr. Pepper",
            "St. Louis",
            "Mt. Hood",
            "Ft. Worth",
            "Mr. Coffee",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p3_6_uppercase_iso_suffix_merchants_accepted(self) -> None:
        """P3-6: ordinary ISO-suffix merchants accept; host+ISO embeds refuse."""
        for alias in (
            "COIFFEUR 24",
            "Coiffeur 24",
            "CHEVRON 24",
            "FLEUR 24",
            "Chevron 24",
            "Fleur 24",
            "CHAUFFEUR 24",
            "TRAITEUR 24",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)
        for alias in (
            "paidusd999",
            "PAIDUSD999",
            "Acme: paidusd999",
            "youpaidusd999",
            "ShopEUR 12",
            "xEUR 30",
            # run17: fabricated uniform-case host+ISO embeds refuse.
            "SHOPEUR 12",
            "ACMECAD 12",
            "Acme: YOUPAYUSD999",
            "XEUR 30",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)


class OnlyWhenCodexAstraRun17FindingsTests(unittest.TestCase):
    """Codex Astra run17 — close inherited P2/P3 findings on PR #130."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.csv_text = NOVEMBER.read_text(encoding="utf-8")
        self.north = EvidenceCitation(
            row_id="charge-2",
            amount=Decimal("18.00"),
            currency="EUR",
            merchant_alias="Northline Transit",
            date="2026-11-14",
            source_relpath=self.source,
        )
        self.stream = EvidenceCitation(
            row_id="charge-3",
            amount=Decimal("9.00"),
            currency="EUR",
            merchant_alias="Streamlight Media",
            date="2026-11-22",
            source_relpath=self.source,
        )

    def _refuse_alias(self, alias: str) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            )
        msg = str(ctx.exception).lower()
        self.assertTrue(
            "merchant alias" in msg
            or "money surface" in msg
            or "sentence" in msg
            or "claim text" in msg
            or "transaction date" in msg,
            msg=str(ctx.exception),
        )

    def _accept_alias(self, alias: str) -> None:
        self.assertEqual(
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            ).merchant_alias,
            alias,
        )

    def _november_with_alias(self, alias: str):
        text = self.csv_text.replace("Northline Transit", alias)
        charges = analyze_charges_csv_text(text)
        return build_november_total_finding(
            charges, source_relpath=self.source
        )

    def _monthly(
        self,
        cites: tuple[EvidenceCitation, ...],
        *,
        summary: Optional[str] = None,
        amount: Optional[Decimal] = None,
    ) -> Finding:
        total = amount or sum((c.amount for c in cites), Decimal("0.00"))
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        return make_finding(
            finding_id="finding-astra-run17",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=summary
            or render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, cites),
            currency="EUR",
            amount=total,
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(cites, amount=total),
                result_amount=total,
                result_currency="EUR",
                steps=steps,
            ),
            labels=(LABEL_OBSERVATION,),
        )

    def test_p2_05_prep_and_billing_suffix_compose(self) -> None:
        """P2-05: intervening prep + trailing billing suffix refuse together."""
        for alias in (
            "Acme: You paid 999 in USDMonthly",
            "Acme: You paid 999 denominated in USD",
            "Acme: You paid 999 of EUR denominated",
            "Acme: charged 12 using USDMonthly",
            "Acme: You paid 999 priced in CAD",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
                with self.assertRaises(OnlyWhenFindingError):
                    self._november_with_alias(alias)

    def test_p2_06_uppercase_host_iso_embeds_refused(self) -> None:
        """P2-06: SHOPEUR/ACMECAD/YOUPAYUSD refuse; French -eur merchants accept."""
        for alias in (
            "SHOPEUR 12",
            "ACMECAD 12",
            "Acme: YOUPAYUSD999",
            "BESTEUR 12",
            "theypayusd12",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for alias in (
            "COIFFEUR 24",
            "CHEVRON 24",
            "FLEUR 24",
            "CHAUFFEUR 24",
            "TRAITEUR 24",
            "Coiffeur 24",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p2_07_fused_save_any_promo_tail_refused(self) -> None:
        """P2-07: fused save+any continuation refuses (not a finite tail list)."""
        for alias in (
            "Acme: YOUSAVEATLEAST 50%",
            "Acme: YOUSAVEBIGTIME 50%",
            "YOUSAVEFOREVER",
            "Acme: SAVEBEFORE 50%",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p2_08_arbitrary_modifier_charge_counts_refused(self) -> None:
        """P2-08: arbitrary modifier runs still bind false charge counts."""
        for alias in (
            "Acme: 100 observed monthly recurring charges",
            "Acme: 100 prior observed monthly recurring charges",
            "Acme: 99 separate distinct monthly charges",
        ):
            with self.subTest(refuse=alias):
                cites = (
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("30.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ),
                    EvidenceCitation(
                        row_id="charge-2",
                        amount=Decimal("5.00"),
                        currency="EUR",
                        merchant_alias="Northline Transit",
                        date="2026-11-14",
                        source_relpath=self.source,
                    ),
                    EvidenceCitation(
                        row_id="charge-3",
                        amount=Decimal("4.00"),
                        currency="EUR",
                        merchant_alias="Streamlight Media",
                        date="2026-11-22",
                        source_relpath=self.source,
                    ),
                )
                summary = render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(cites, summary=summary)
                self.assertIn("count", str(ctx.exception).lower())
        # Matching counts and digit merchants still accept.
        for ok_alias in ("Acme: 3 charges", "3M", "7-Eleven"):
            with self.subTest(accept=ok_alias):
                cites_ok = (
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("30.00"),
                        currency="EUR",
                        merchant_alias=ok_alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ),
                    EvidenceCitation(
                        row_id="charge-2",
                        amount=Decimal("5.00"),
                        currency="EUR",
                        merchant_alias="Northline Transit",
                        date="2026-11-14",
                        source_relpath=self.source,
                    ),
                    EvidenceCitation(
                        row_id="charge-3",
                        amount=Decimal("4.00"),
                        currency="EUR",
                        merchant_alias="Streamlight Media",
                        date="2026-11-22",
                        source_relpath=self.source,
                    ),
                )
                self._monthly(
                    cites_ok,
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites_ok
                    ),
                )

    def test_p2_09_resulted_in_false_arithmetic_refused(self) -> None:
        """P2-09: ``resulted in`` / ``resulting in`` false equations refuse."""
        for alias in (
            "Acme: 12 & 18 resulted in 999",
            "Acme: 12 & 18 resulting in 999",
            "Acme: 12 + 18 resulted in 999",
        ):
            with self.subTest(refuse=alias):
                cites = (
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ),
                    self.north,
                    self.stream,
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(cites)
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "equation" in msg
                    or "residual" in msg
                    or "adjacent" in msg
                    or "money figure" in msg,
                    msg=str(ctx.exception),
                )

    def test_p2_10_ly_adverbs_in_short_totals_refused(self) -> None:
        """P2-10: productive -ly adverbs bind false short totals."""
        for alias in (
            "Acme: November total was actually 99 today",
            "Acme: November total was apparently 99 today",
            "Acme: November total is presumably 99",
            "Acme: November total was previously 99 today",
        ):
            with self.subTest(refuse=alias):
                cites = (
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=alias,
                        date="2026-11-03",
                        source_relpath=self.source,
                    ),
                    self.north,
                    self.stream,
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(cites)
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "residual" in msg
                    or "equation" in msg
                    or "money figure" in msg
                    or "adjacent" in msg,
                    msg=str(ctx.exception),
                )

    def test_p2_11_single_letter_and_colon_refund_sentences_refused(self) -> None:
        """P2-11: single-letter period and colon refund sentences refuse."""
        for alias in (
            "Acme X. All charges were refunded",
            "Acme: All charges were refunded",
            "Store Y. All payments were refunded",
            "Acme: Every charge was reimbursed",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for alias in ("Dr. Pepper", "J.Crew", "U.S. Bank", "Acme: 3 charges"):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p2_12_processed_on_transaction_dates_refused(self) -> None:
        """P2-12: cue + date-preposition (``processed on``) refuses."""
        for alias in (
            "Acme: Your latest charge was processed on 2026-10-01",
            "Acme: charge settled at 2026-10-01",
            "Acme: payment cleared on 2026-10-01",
            "Acme: transaction booked for 2026-10-01",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p3_04_finding_id_money_echo_refused(self) -> None:
        """P3-04: finding_id with decimal money shape refuses without echo."""
        charges = analyze_charges_csv_text(self.csv_text)
        finding = build_november_total_finding(
            charges, source_relpath=self.source
        )
        payload = serialize_finding(finding)
        for fid in ("paid-999.00-usd", "total-39.00-eur", "paid-12.00-eur"):
            with self.subTest(fid=fid):
                mutated = dict(payload)
                mutated["finding_id"] = fid
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict(mutated)
                msg = str(ctx.exception)
                self.assertIn("finding_id", msg.lower())
                self.assertNotIn("999.00", msg)
                self.assertNotIn("39.00", msg)
                self.assertNotIn("12.00", msg)
                _assert_exc_amount_free(self, ctx.exception, "999.00", "39.00", "12.00")

    def test_p3_05_lowercase_plus_merchants_accepted(self) -> None:
        """P3-05: ``Disney plus`` / ``disney plus`` accept like ``Disney Plus``."""
        for alias in (
            "Disney plus",
            "disney plus",
            "Disney Plus",
            "Paramount plus",
            "hulu plus",
            "Café+",
            "Disney+",
        ):
            with self.subTest(accept=alias):
                row = ChargeRow(
                    "r1",
                    "2026-11-03",
                    alias,
                    "cat",
                    Decimal("12.00"),
                    "EUR",
                    "synthetic",
                    "12.00",
                )
                finding = build_uncertain_merchant_match_finding(
                    (row,),
                    source_relpath=self.source,
                    candidate_alias=alias,
                )
                self.assertIn(alias, finding.title)
                finding_from_dict(serialize_finding(finding))

    def test_p3_06_single_label_tld_domains_accepted(self) -> None:
        """P3-06: ``mail.com`` / ``Mail.com`` accept like ``Amazon.com``."""
        for alias in (
            "mail.com",
            "Mail.com",
            "email.com",
            "Amazon.com",
            "www.amazon.com",
            "mail.apple.com",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)
        for alias in (
            "mail.com All charges were refunded",
            "Mail.com refunded",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p3_07_uniform_case_billing_compounds_refused(self) -> None:
        """P3-07: ``MONTHLYFEE`` / ``monthlyfee`` refuse like ``MonthlyFee``."""
        for alias in (
            "999 Cadence MONTHLYFEE",
            "12 Cadence monthlyfee",
            "999 Cadence ANNUALTOTAL",
            "12 Cadence yearlyfee",
            "9 Audible WEEKLYFEE",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for alias in ("12 Cadence", "9 Audible", "1 Euro Shop"):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p3_08_overbill_honorific_inflections_refused(self) -> None:
        """P3-08: polarity+bill stems refuse (``Overbilled`` / ``Overbilling``)."""
        for alias in (
            "Dr. Overbilled",
            "Dr. Overbilling",
            "Dr. Underbilled",
            "Dr. Underbilling",
            "Mr. Overbilled",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        self._accept_alias("Dr. Pepper")

    def test_p3_10_incidental_iso_letter_merchants_accepted(self) -> None:
        """P3-10: ``Iron 24`` / ``Disk 24`` accept case-consistently.

        Short fabricated hosts (``xEUR`` / ``XEUR``) still refuse.
        """
        for alias in (
            "Iron 24",
            "Iron 24 Fitness",
            "iron 24",
            "IRON 24",
            "Disk 24",
            "disk 24",
            "DISK 24",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)
        for alias in ("xEUR 30", "XEUR 30", "xeur 30"):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_run17_keep_closed_accepts(self) -> None:
        """Earlier accept cases stay closed after run17 fixes."""
        for alias in (
            "3 charges",
            "3M",
            "7-Eleven",
            "COIFFEUR 24",
            "CHEVRON 24",
            "FLEUR 24",
            "Disney Plus",
            "Café+",
            "www.amazon.com",
            "Amazon.com",
            "Café (Lisboa)",
            "Dr. Pepper",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)


class OnlyWhenCodexAstraRun18FindingsTests(unittest.TestCase):
    """Codex Astra run18 — close all P2/P3 findings on PR #130."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.csv_text = NOVEMBER.read_text(encoding="utf-8")
        self.north = EvidenceCitation(
            row_id="charge-2",
            amount=Decimal("18.00"),
            currency="EUR",
            merchant_alias="Northline Transit",
            date="2026-11-14",
            source_relpath=self.source,
        )
        self.stream = EvidenceCitation(
            row_id="charge-3",
            amount=Decimal("9.00"),
            currency="EUR",
            merchant_alias="Streamlight Media",
            date="2026-11-22",
            source_relpath=self.source,
        )

    def _refuse_alias(self, alias: str) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            )
        msg = str(ctx.exception).lower()
        self.assertTrue(
            "merchant alias" in msg
            or "money surface" in msg
            or "sentence" in msg
            or "claim text" in msg
            or "transaction date" in msg,
            msg=str(ctx.exception),
        )
        with self.assertRaises(OnlyWhenFindingError):
            row = ChargeRow(
                "r1",
                "2026-11-03",
                alias,
                "cat",
                Decimal("12.00"),
                "EUR",
                "synthetic",
                "12.00",
            )
            build_uncertain_merchant_match_finding(
                (row,),
                source_relpath=self.source,
                candidate_alias=alias,
            )

    def _accept_alias(self, alias: str, *, uncertain: bool = True) -> None:
        self.assertEqual(
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            ).merchant_alias,
            alias,
        )
        if not uncertain:
            return
        row = ChargeRow(
            "r1",
            "2026-11-03",
            alias,
            "cat",
            Decimal("12.00"),
            "EUR",
            "synthetic",
            "12.00",
        )
        finding = build_uncertain_merchant_match_finding(
            (row,),
            source_relpath=self.source,
            candidate_alias=alias,
        )
        self.assertIn(alias, finding.title)

    def _november_with_alias(self, alias: str):
        text = self.csv_text.replace("Northline Transit", alias)
        charges = analyze_charges_csv_text(text)
        return build_november_total_finding(
            charges, source_relpath=self.source
        )

    def _monthly(
        self,
        cites: tuple[EvidenceCitation, ...],
        *,
        summary: Optional[str] = None,
        amount: Optional[Decimal] = None,
    ) -> Finding:
        total = amount or sum((c.amount for c in cites), Decimal("0.00"))
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        return make_finding(
            finding_id="finding-astra-run18",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=summary
            or render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, cites),
            currency="EUR",
            amount=total,
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(cites, amount=total),
                result_amount=total,
                result_currency="EUR",
                steps=steps,
            ),
            labels=(LABEL_OBSERVATION,),
        )

    def _three_cites(self, alias: str) -> tuple[EvidenceCitation, ...]:
        return (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            ),
            self.north,
            self.stream,
        )

    def test_p2_1_unsupported_currency_amount_prefixes_refused(self) -> None:
        """P2-1: BALANCEUSD/DEBITEDUSD refuse; ordinary ISO merchants accept."""
        for alias in (
            "Acme: BALANCEUSD999",
            "Acme: DEBITEDUSD999",
            "BALANCEUSD999",
            "DEBITEDUSD999",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
                with self.assertRaises(OnlyWhenFindingError):
                    self._november_with_alias(alias)
        for alias in (
            "COIFFEUR 24",
            "CHEVRON 24",
            "FLEUR 24",
            "Pantry 24",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p2_2_unsupported_payment_debt_amounts_refused(self) -> None:
        """P2-2: You paid/spent/owe 999 and Payment of 999 refuse."""
        for alias in (
            "Acme: You paid 999",
            "Acme: You spent 999",
            "Acme: You owe 999",
            "Acme: Payment of 999",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
                with self.assertRaises(OnlyWhenFindingError):
                    self._monthly(self._three_cites(alias))

    def test_p2_3_contradictory_parenthetical_and_noun_first_counts(self) -> None:
        """P2-3: parenthetical / noun-first false counts refuse."""
        for alias in (
            "Acme: 99 (monthly) charges",
            "Acme: 99 (duplicate) charges",
            "Acme: Charges: 99",
        ):
            with self.subTest(refuse=alias):
                cites = self._three_cites(alias)
                summary = render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(cites, summary=summary)
                self.assertIn("count", str(ctx.exception).lower())
        for ok_alias in ("Acme: 3 charges", "3M", "7-Eleven"):
            with self.subTest(accept=ok_alias):
                cites_ok = self._three_cites(ok_alias)
                self._monthly(
                    cites_ok,
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites_ok
                    ),
                )

    def test_p2_4_false_arithmetic_combined_made_refused(self) -> None:
        """P2-4: combined for / made false arithmetic refuses."""
        for alias in (
            "Acme: 12 & 18 combined for 999",
            "Acme: 12 & 18 made 999",
        ):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(self._three_cites(alias))
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "equation" in msg
                    or "residual" in msg
                    or "adjacent" in msg
                    or "money figure" in msg,
                    msg=str(ctx.exception),
                )

    def test_p2_5_false_short_totals_reached_stands_has_been(self) -> None:
        """P2-5: reached / stands at / has been short totals refuse."""
        for alias in (
            "Acme: November total reached 99 today",
            "Acme: November total stands at 99 today",
            "Acme: November total has been 99 today",
        ):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(self._three_cites(alias))
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "residual" in msg
                    or "equation" in msg
                    or "money figure" in msg
                    or "adjacent" in msg,
                    msg=str(ctx.exception),
                )

    def test_p2_new_1_short_total_state_level_predicate_synonyms(self) -> None:
        """P2-NEW-1: sits/stays/remains/hit/topped short totals refuse."""
        for alias in (
            "Acme: November total sits at 99 today",
            "Acme: November total sat at 99 today",
            "Acme: November total stays at 99 today",
            "Acme: November total stayed at 99 today",
            "Acme: November total remains at 99 today",
            "Acme: November total remained at 99 today",
            "Acme: November total hit 99 today",
            "Acme: November total hits 99 today",
            "Acme: November total topped 99 today",
            "Acme: November total tops 99 today",
        ):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(self._three_cites(alias))
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "residual" in msg
                    or "equation" in msg
                    or "money figure" in msg
                    or "adjacent" in msg,
                    msg=str(ctx.exception),
                )

    def test_p2_6_unsupported_refund_sentence_shapes_refused(self) -> None:
        """P2-6: dash / paren / lowercase refund sentences refuse."""
        for alias in (
            "Acme - All charges were refunded",
            "Acme (all charges were refunded)",
            "Acme X. all charges were refunded",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p2_new_3_separator_refund_financial_clauses_refused(self) -> None:
        """P2-NEW-3: slash / semicolon / pipe / bracket refund clauses refuse."""
        for alias in (
            "Acme / all charges were refunded",
            "Acme / All charges were refunded",
            "Acme ; all charges were refunded",
            "Acme | all charges were refunded",
            "Acme — all charges were refunded",
            "Acme – all charges were refunded",
            "Acme [all charges were refunded]",
            "Acme {all charges were refunded}",
            # Left-glued separator + trailing whitespace is still a clause,
            # not a glued compound (``t-mobile`` / ``A/B``).
            "Acme/ all charges were refunded",
            "Acme- all charges were refunded",
            # No-space separator + multi-word financial clause must refuse
            # even when both sides of the separator are alphanumeric.
            "Acme/all charges were refunded",
            "Acme-all charges were refunded",
            "Acme–all charges were refunded",
            "Acme—all charges were refunded",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for ok_alias in (
            "www.t-mobile.com",
            "7-Eleven",
            "A/B",
            "AC/DC",
            "www.7-eleven.com",
        ):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)

    def test_p2_7_unsupported_transaction_dates_refused(self) -> None:
        """P2-7: payment was (made) on mismatched dates refuse."""
        for alias in (
            "Acme: Your last payment was made on 2026-10-01",
            "Acme: Your payment was on 2026-10-01",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
                with self.assertRaises(OnlyWhenFindingError):
                    self._monthly(self._three_cites(alias))

    def test_p2_8_percentage_promotional_claims_refused(self) -> None:
        """P2-8: cashback / percent-off promotional claims refuse."""
        for alias in (
            "Acme: 100% cashback",
            "Acme: You will get 50% cashback",
            "Acme: You get 90% off",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p2_new_2_word_form_promotional_percentages_refused(self) -> None:
        """P2-NEW-2: percent / per cent / pct promotional claims refuse."""
        for alias in (
            "Acme: 100 percent cashback",
            "Acme: 100 per cent cashback",
            "Acme: 100 pct cashback",
            "Acme: 50 percent off",
            "Acme: you get 90 percent off",
            "Acme: You get 90 per cent off",
            "Acme: 25 percentage rebate",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p2_new_4_delimited_count_modifiers_refused(self) -> None:
        """P2-NEW-4: bracketed / dash / slash count modifiers refuse."""
        for alias in (
            "Acme: 99[monthly] charges",
            "Acme: 99 [monthly] charges",
            "Acme: 99 - monthly - charges",
            "Acme: 99 (monthly) / recurring charges",
            "Acme: 99{monthly} charges",
            "Acme: 99 {monthly} charges",
        ):
            with self.subTest(refuse=alias):
                cites = self._three_cites(alias)
                summary = render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(cites, summary=summary)
                self.assertIn("count", str(ctx.exception).lower())
        for ok_alias in (
            "Acme: 3 charges",
            "3M",
            "3M Services",
            "B2B Services",
            "Office 365 Business Services",
            "4G Mobile Services",
            "7-Eleven",
        ):
            with self.subTest(accept=ok_alias):
                cites_ok = self._three_cites(ok_alias)
                self._monthly(
                    cites_ok,
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites_ok
                    ),
                )

    def test_p3_1_operator_like_merchants_accepted(self) -> None:
        """P3-1: Plus Fitness / Apple TV + / C++ accept."""
        for alias in ("Plus Fitness", "Apple TV +", "C++"):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p3_2_ordinary_merchant_domains_accepted(self) -> None:
        """P3-2: hyphen/digit/multi-label domains accept."""
        for alias in (
            "www.t-mobile.com",
            "www.3m.com",
            "www.7-eleven.com",
            "store.apple.com",
            "www.amazon.com",
            "Amazon.com",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p3_3_digit_bearing_merchant_services_accepted(self) -> None:
        """P3-3: B2B / Office 365 / 4G / 3M Services accept."""
        for alias in (
            "B2B Services",
            "Office 365 Business Services",
            "4G Mobile Services",
            "3M Services",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p3_4_fragmented_fee_billing_refused(self) -> None:
        """P3-4: F-E-E / F E E billing fragments refuse."""
        for alias in (
            "999 Cadence (F-E-E)",
            "999 Cadence (F E E)",
            "999 Cadence (F.E.E.)",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p3_5_honorific_financial_wording_refused(self) -> None:
        """P3-5: Dr. Refundable / Nonrefundable / Deductions refuse."""
        for alias in (
            "Dr. Refundable",
            "Dr. Nonrefundable",
            "Dr. Deductions",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        self._accept_alias("Dr. Pepper")

    def test_p3_6_case_consistent_incidental_iso_merchants(self) -> None:
        """P3-6: Iron/Disk accept in every casing; xEUR still refuses."""
        for alias in (
            "Iron 24",
            "iron 24",
            "IRON 24",
            "Disk 24",
            "disk 24",
            "DISK 24",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)
        for alias in ("xEUR 30", "XEUR 30", "xeur 30"):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p3_7_specsavers_not_fused_save(self) -> None:
        """P3-7: Specsavers accepts; fused save promos still refuse."""
        for alias in ("Specsavers", "Specsavers Opticians"):
            with self.subTest(accept=alias):
                self._accept_alias(alias)
        for alias in (
            "Acme: YOUSAVEATLEAST 50%",
            "YOUSAVEFOREVER",
            "savenow",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p3_8_no_frills_number_one_accepted(self) -> None:
        """P3-8: No Frills / Number One accept without id/digits."""
        for alias in ("No Frills", "Number One"):
            with self.subTest(accept=alias):
                self._accept_alias(alias)
        for alias in ("Invoice #42", "Order 99", "Number 42"):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p3_9_and_10_finding_id_money_shapes_refused_without_echo(self) -> None:
        """P3-9/10: paid-999(.0)-usd shapes refuse without amount echo."""
        charges = analyze_charges_csv_text(self.csv_text)
        finding = build_november_total_finding(
            charges, source_relpath=self.source
        )
        payload = serialize_finding(finding)
        for fid in (
            "paid-999.0-usd",
            "paid-999-usd",
            "paid-999.00-usd",
            "paid-999.00/usd",
        ):
            with self.subTest(fid=fid):
                mutated = dict(payload)
                mutated["finding_id"] = fid
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict(mutated)
                msg = str(ctx.exception)
                self.assertIn("finding_id", msg.lower())
                self.assertNotIn("999.00", msg)
                self.assertNotIn("999.0", msg)
                self.assertNotIn("999", msg)
                _assert_exc_amount_free(
                    self, ctx.exception, "999.00", "999.0", "999"
                )

    def test_run18_keep_closed_accepts_and_refuses(self) -> None:
        """Prior ordinary merchants stay accepted; SHOPEUR/ACMECAD refuse."""
        for alias in (
            "3M",
            "7-Eleven",
            "COIFFEUR 24",
            "CHEVRON 24",
            "FLEUR 24",
            "Disney Plus",
            "Café+",
            "www.amazon.com",
            "Amazon.com",
            "Café (Lisboa)",
            "Dr. Pepper",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)
        # ``3 charges`` is cite-safe; uncertain single-row titles refuse the
        # matching-count binder (covered by the three-cite accept path).
        self._accept_alias("3 charges", uncertain=False)
        cites_ok = self._three_cites("3 charges")
        self._monthly(
            cites_ok,
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites_ok
            ),
        )
        for alias in ("SHOPEUR 12", "ACMECAD 12"):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)


class OnlyWhenCodexAstraRun19FindingsTests(unittest.TestCase):
    """Codex Astra run19 — close all P2/P3 findings on PR #130."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.csv_text = NOVEMBER.read_text(encoding="utf-8")
        self.north = EvidenceCitation(
            row_id="charge-2",
            amount=Decimal("18.00"),
            currency="EUR",
            merchant_alias="Northline Transit",
            date="2026-11-14",
            source_relpath=self.source,
        )
        self.stream = EvidenceCitation(
            row_id="charge-3",
            amount=Decimal("9.00"),
            currency="EUR",
            merchant_alias="Streamlight Media",
            date="2026-11-22",
            source_relpath=self.source,
        )

    def _refuse_alias(self, alias: str) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            )
        msg = str(ctx.exception).lower()
        self.assertTrue(
            "merchant alias" in msg
            or "money surface" in msg
            or "sentence" in msg
            or "claim text" in msg
            or "transaction date" in msg,
            msg=str(ctx.exception),
        )
        with self.assertRaises(OnlyWhenFindingError):
            row = ChargeRow(
                "r1",
                "2026-11-03",
                alias,
                "cat",
                Decimal("12.00"),
                "EUR",
                "synthetic",
                "12.00",
            )
            build_uncertain_merchant_match_finding(
                (row,),
                source_relpath=self.source,
                candidate_alias=alias,
            )

    def _accept_alias(self, alias: str, *, uncertain: bool = True) -> None:
        self.assertEqual(
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            ).merchant_alias,
            alias,
        )
        if not uncertain:
            return
        row = ChargeRow(
            "r1",
            "2026-11-03",
            alias,
            "cat",
            Decimal("12.00"),
            "EUR",
            "synthetic",
            "12.00",
        )
        finding = build_uncertain_merchant_match_finding(
            (row,),
            source_relpath=self.source,
            candidate_alias=alias,
        )
        self.assertIn(alias, finding.title)

    def _november_with_alias(self, alias: str):
        text = self.csv_text.replace("Northline Transit", alias)
        charges = analyze_charges_csv_text(text)
        return build_november_total_finding(
            charges, source_relpath=self.source
        )

    def _monthly(
        self,
        cites: tuple[EvidenceCitation, ...],
        *,
        summary: Optional[str] = None,
        amount: Optional[Decimal] = None,
    ) -> Finding:
        total = amount or sum((c.amount for c in cites), Decimal("0.00"))
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        return make_finding(
            finding_id="finding-astra-run19",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=summary
            or render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, cites),
            currency="EUR",
            amount=total,
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(cites, amount=total),
                result_amount=total,
                result_currency="EUR",
                steps=steps,
            ),
            labels=(LABEL_OBSERVATION,),
        )

    def _three_cites(
        self, alias: str, *, amount: Decimal = Decimal("12.00")
    ) -> tuple[EvidenceCitation, ...]:
        return (
            EvidenceCitation(
                row_id="charge-1",
                amount=amount,
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            ),
            self.north,
            self.stream,
        )

    def test_p2_1_unsupported_currency_amounts_refused(self) -> None:
        """P2-1: due-in / fee / Paymentusd / glued ISO+label amounts refuse."""
        for alias in (
            "Acme: 999 due in USD",
            "Acme: USD fee 999",
            "Acme: Paymentusd999",
            "Acme: USDfee999",
            "Acme: USDFee999",
            "Acme: usdfee999",
            "Acme: USDfee 999",
            "Acme: USD fee999",
            "Acme: EUR amount999",
            "Acme: 999feeUSD",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
                with self.assertRaises(OnlyWhenFindingError):
                    self._november_with_alias(alias)

    def test_p2_2_unsupported_payment_debt_amounts_refused(self) -> None:
        """P2-2: glued paid/owe, transferred, balance-due amounts refuse."""
        for alias in (
            "Acme: You paid999",
            "Acme: You owe999",
            "Acme: You transferred 999",
            "Acme: Balance due 999",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
                with self.assertRaises(OnlyWhenFindingError):
                    self._monthly(self._three_cites(alias))

    def test_p2_3_contradictory_charge_counts_refused(self) -> None:
        """P2-3: incurred / glued / parenthetical false counts refuse."""
        for alias in (
            "Acme: You incurred 99 monthly charges",
            "Acme: 99charges",
            "Acme: Charges (99)",
            "Acme: (99) charges",
            "Acme: You incurred99 monthly charges",
            "Acme: You had99 monthly charges",
            "Acme: You posted99 charges",
            "Acme: incurred99charges",
        ):
            with self.subTest(refuse=alias):
                # Cite-safe (digits ride in the alias); count binder refuses
                # when the alias appears in step labels / top-merchant summary.
                cites = self._three_cites(alias)
                summary = render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(cites, summary=summary)
                self.assertIn("count", str(ctx.exception).lower())
        # Payment-amount verbs glued to digits refuse at alias construction
        # (same root class, earlier gate).
        for alias in (
            "Acme: You billed99 charges",
            "Acme: You charged99 charges",
        ):
            with self.subTest(alias_refuse=alias):
                self._refuse_alias(alias)
        for ok_alias in ("Acme: 3 charges", "3M", "7-Eleven", "Office 365 Services"):
            with self.subTest(accept=ok_alias):
                cites_ok = self._three_cites(ok_alias)
                self._monthly(
                    cites_ok,
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites_ok
                    ),
                )

    def test_p2_4_false_arithmetic_arrow_produced_refused(self) -> None:
        """P2-4: ``->`` / produced false arithmetic refuses."""
        for alias in (
            "Acme: 12 - 9 -> 999",
            "Acme: 12 - 9 produced 999",
        ):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(self._three_cites(alias))
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "equation" in msg
                    or "residual" in msg
                    or "adjacent" in msg
                    or "money" in msg,
                    msg=str(ctx.exception),
                )

    def test_p2_5_false_short_totals_rose_exceeded_refused(self) -> None:
        """P2-5: movement / comparison short totals refuse."""
        for alias in (
            "Acme: November total rose to 99 today",
            "Acme: November total exceeded 99 today",
            "Acme: November total climbed to 99 today",
            "Acme: November total fell to 99 today",
            "Acme: November total grew to 99 today",
            "Acme: November total jumped to 99 today",
            "Acme: November total dropped to 99 today",
            "Acme: November total dipped to 99 today",
            "Acme: November total hit 99 today",
            "Acme: November total reached 99 today",
            "Acme: November total stood at 99 today",
            "Acme: November total was 99 today",
            "Acme: November total topped 99 today",
            "Acme: November total surged to 99 today",
            "Acme: November total spiked to 99 today",
            "Acme: November total slipped to 99 today",
            "Acme: November total declined to 99 today",
            "Acme: November total sank to 99 today",
            "Acme: November total came to 99 today",
            "Acme: November total summed to 99 today",
            "Acme: November total averaged 99 today",
            "Acme: November total grew above 99 today",
            "Acme: November total fell by 99 today",
        ):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(self._three_cites(alias))
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "residual" in msg
                    or "equation" in msg
                    or "money" in msg
                    or "adjacent" in msg,
                    msg=str(ctx.exception),
                )

    def test_p2_6_unsupported_refund_payment_status_refused(self) -> None:
        """P2-6: refunded / declined payment-status sentences refuse."""
        for alias in (
            "Acme refunded all charges",
            "Acme: We refunded your payment",
            "Acme: Your payment was declined",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p2_7_unsupported_transaction_dates_refused(self) -> None:
        """P2-7: paid on / went through on mismatched dates refuse."""
        for alias in (
            "Acme: You paid on 2026-10-01",
            "Acme: Your payment went through on 2026-10-01",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
                with self.assertRaises(OnlyWhenFindingError):
                    self._monthly(self._three_cites(alias))

    def test_p2_8_unsupported_promotional_percentages_refused(self) -> None:
        """P2-8: refund / price-cut / cheaper percent claims refuse."""
        for alias in (
            "Acme: 100% refund",
            "Acme: 50% price cut",
            "Acme: 50% cheaper",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p2_9_fused_savings_promotions_refused(self) -> None:
        """P2-9: YOUNOWSAVE / YOUWILLNOWSAVE fused save promos refuse."""
        for alias in (
            "Acme: YOUNOWSAVE 50%",
            "Acme: YOUWILLNOWSAVE 50%",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p2_10_unsupported_merchant_price_changes_refused(self) -> None:
        """P2-10: from/to amount-change claims refuse with or without price."""
        for alias in (
            "Acme: Price increased from 12 to 18",
            "Acme: Price dropped from 18 to 12",
            "Acme: Price went from 12 to 18",
            "Acme: Price moved from 12 to 18",
            "Acme: increased from 12 to 18",
            "Acme: went from 12 to 18",
            "Acme: moved from 12 to 18",
            "Acme: changed from 12 to 18",
            "Acme: shifted from 12 to 18",
            "Acme: jumped from 12 to 18",
            "Acme: climbed from 12 to 18",
            "Acme: fell from 18 to 12",
            "Acme: dropped from 18 to 12",
            "Acme: rose from 12 to 18",
            "Acme: decreased from 18 to 12",
            "Acme: grew from 12 to 18",
            "Acme: cut from 18 to 12",
            "Acme: raised from 12 to 18",
            "Acme: lowered from 18 to 12",
            "Acme: up from 12 to 18",
            "Acme: down from 18 to 12",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
                with self.assertRaises(OnlyWhenFindingError):
                    self._monthly(self._three_cites(alias))
        for ok_alias in (
            "hours from 9 to 5",
            "open from 10 to 18",
            "Acme: 9am to 5pm",
        ):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)
        # Arbitrary left-of-``:`` labels fail closed (no merchant carve-out).
        for refuse_alias in (
            "Acme: hours from 9 to 5",
            "Acme: open from 10 to 18",
        ):
            with self.subTest(refuse=refuse_alias):
                self._refuse_alias(refuse_alias)

    def test_p3_1_operator_like_merchants_accepted(self) -> None:
        """P3-1: Less Is More / Plus500 / AT&T 5G accept."""
        for alias in ("Less Is More", "Plus500", "AT&T 5G"):
            with self.subTest(accept=alias):
                self._accept_alias(alias)
                cites = self._three_cites(alias, amount=Decimal("40.00"))
                self._monthly(
                    cites,
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
                    ),
                )

    def test_p3_2_trailing_slash_domains_accepted(self) -> None:
        """P3-2: trailing-slash domain merchants accept."""
        for alias in ("www.apple.com/", "www.3m.com/"):
            with self.subTest(accept=alias):
                self._accept_alias(alias)

    def test_p3_3_digit_bearing_merchants_accepted(self) -> None:
        """P3-3: 24 Hour Fitness / 7 Eleven / Microsoft 365 Services accept."""
        for alias in (
            "24 Hour Fitness",
            "7 Eleven",
            "Microsoft 365 Services",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)
                cites = self._three_cites(alias, amount=Decimal("40.00"))
                self._monthly(
                    cites,
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
                    ),
                )

    def test_p3_4_fragmented_billing_slash_multispace_refused(self) -> None:
        """P3-4: short / padded fee fragments refuse; benign abbrevs accept."""
        for alias in (
            "Acme: 999 Cadence (F/E/E)",
            "Acme: 999 Cadence (F  E  E)",
            "Acme: 999 Cadence (F/E)",
            "Acme: 999 Cadence (F/E/E/E)",
            "Acme: 999 Cadence (F-E)",
            "Acme: 999 Cadence (F E)",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for ok_alias in ("A/B", "R/D", "AT/T"):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)

    def test_p3_5_honorific_cashback_chargeback_refused(self) -> None:
        """P3-5: Dr. Cashback / Chargeback(s) refuse."""
        for alias in (
            "Dr. Cashback",
            "Dr. Chargeback",
            "Dr. Chargebacks",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        self._accept_alias("Dr. Pepper")

    def test_p3_6_case_consistent_incidental_iso_merchants(self) -> None:
        """P3-6: RISK/BARON accept in every casing; xEUR still refuses."""
        for alias in (
            "RISK 24",
            "Risk 24",
            "risk 24",
            "RED BARON 24",
            "Red Baron 24",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)
        for alias in ("xEUR 30", "XEUR 30", "xeur 30"):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p3_7_save_containing_ordinary_names_accepted(self) -> None:
        """P3-7: SpecSavers / Life Savers accept; fused save still refuses."""
        for alias in (
            "SpecSavers",
            "SpecSavers Opticians",
            "Life Savers",
            "Specsavers",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias)
        for alias in (
            "Acme: YOUNOWSAVE 50%",
            "Acme: YOUWILLNOWSAVE 50%",
            "savenow",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p3_8_border_merchants_accepted(self) -> None:
        """P3-8: Borders / On The Border accept without id surfaces."""
        for alias in ("Borders", "On The Border"):
            with self.subTest(accept=alias):
                self._accept_alias(alias)
        for alias in ("Invoice #42", "Order 99"):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)

    def test_p3_9_and_10_finding_id_money_shapes_refused_without_echo(self) -> None:
        """P3-9/10: expanded money id shapes refuse without amount echo."""
        charges = analyze_charges_csv_text(self.csv_text)
        finding = build_november_total_finding(
            charges, source_relpath=self.source
        )
        payload = serialize_finding(finding)
        for fid in (
            "paid-usd-999",
            "paid-999_usd",
            "paid-9-usd",
            "paid-999usd",
            "paid-999-isk",
            "paid-999/usd",
            "paid-999-usd",
        ):
            with self.subTest(fid=fid):
                mutated = dict(payload)
                mutated["finding_id"] = fid
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict(mutated)
                msg = str(ctx.exception)
                self.assertIn("finding_id", msg.lower())
                self.assertNotIn("999", msg)
                _assert_exc_amount_free(
                    self, ctx.exception, "999.00", "999.0", "999"
                )

    def test_p3_13_prose_date_spans_near_linear_scaling(self) -> None:
        """P3-13: repeated ISO dates use O(n log n) overlap work, not O(n²)."""
        import math
        import time

        def _work_for(repeat: int) -> tuple[int, int, float]:
            text = "2026-11-03 " * repeat
            t0 = time.perf_counter()
            spans, calls, reads = _count_prose_date_span_overlap_work(text)
            elapsed = time.perf_counter() - t0
            self.assertEqual(len(spans), repeat)
            self.assertEqual(calls, repeat)
            return calls, reads, elapsed

        _calls_s, reads_s, _t_s = _work_for(128)
        _calls_l, reads_l, t_l = _work_for(1024)
        # Deterministic gate: bisect overlap stays well below pairwise O(n²).
        quadratic = 1024 * (1024 - 1) // 2
        self.assertLess(
            reads_l,
            quadratic // 4,
            f"overlap reads look quadratic: reads={reads_l} "
            f"quad/4={quadratic // 4}",
        )
        # 8× input; O(n log n) ratio ≈ 11, O(n²) ratio ≈ 64.
        nlogn_ratio = (1024 * math.log2(1024)) / (128 * math.log2(128))
        read_ratio = reads_l / max(reads_s, 1)
        self.assertLess(
            read_ratio,
            nlogn_ratio * 2.0,
            f"date-span overlap scaling too steep: reads(1024)/reads(128)="
            f"{read_ratio:.2f} (nlogn≈{nlogn_ratio:.2f}; "
            f"reads128={reads_s} reads1024={reads_l})",
        )
        self.assertGreater(
            read_ratio,
            4.0,
            f"unexpectedly flat overlap work: ratio={read_ratio:.2f}",
        )
        # Generous hang/quadratic safety net (not a tight wall-clock ratio).
        self.assertLess(
            t_l,
            5.0,
            f"n=1024 ISO date scan took {t_l:.3f}s",
        )

    def test_p3_14_three_digit_bound_counts_serialize(self) -> None:
        """P3-14: bound count templates may serialize 3+ digit counts."""
        cites = tuple(
            EvidenceCitation(
                row_id=f"charge-{index}",
                amount=Decimal("1.00"),
                currency="EUR",
                merchant_alias=f"Merchant {index}",
                date="2026-11-03",
                source_relpath=self.source,
            )
            for index in range(1, 101)
        )
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT, cites
        )
        self.assertIn(" across 100 charges", summary)
        # Bound count digits are intentional template fills, not residual
        # money (module docstring P3-14). Round-trip through a finding that
        # uses the count summary without a 100-addend equation expression.
        total = Decimal("100.00")
        steps = (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        finding = make_finding(
            finding_id="finding-astra-run19-counts",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=summary,
            currency="EUR",
            amount=total,
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(cites, amount=total),
                result_amount=total,
                result_currency="EUR",
                steps=steps,
            ),
            labels=(LABEL_OBSERVATION,),
        )
        self.assertEqual(finding.summary, summary)
        self.assertIn("100", serialize_finding(finding)["summary"])

    def test_run19_keep_closed_accepts_and_refuses(self) -> None:
        """Prior ordinary merchants stay accepted; known money shapes refuse."""
        for alias in (
            "3M",
            "7-Eleven",
            "Plus Fitness",
            "Apple TV +",
            "C++",
            "COIFFEUR 24",
            "www.amazon.com",
            "Dr. Pepper",
            "Café (Lisboa)",
            "Acme: 3 charges",
        ):
            with self.subTest(accept=alias):
                self._accept_alias(alias, uncertain=alias != "Acme: 3 charges")
        cites_ok = self._three_cites("Acme: 3 charges")
        self._monthly(
            cites_ok,
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites_ok
            ),
        )
        for alias in (
            "SHOPEUR 12",
            "Acme: You paid 999",
            "Acme: 100% cashback",
            "Acme: YOUSAVEATLEAST 50%",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)


class OnlyWhenStructuralP2P3CloseoutTests(unittest.TestCase):
    """Structural closeouts for remaining P2-1/3/5/10 and P3-4 on PR #130."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.csv_text = NOVEMBER.read_text(encoding="utf-8")
        self.north = EvidenceCitation(
            row_id="charge-2",
            amount=Decimal("18.00"),
            currency="EUR",
            merchant_alias="Northline Transit",
            date="2026-11-14",
            source_relpath=self.source,
        )
        self.stream = EvidenceCitation(
            row_id="charge-3",
            amount=Decimal("9.00"),
            currency="EUR",
            merchant_alias="Streamlight Media",
            date="2026-11-22",
            source_relpath=self.source,
        )

    def _refuse_alias(self, alias: str) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            )
        msg = str(ctx.exception).lower()
        self.assertTrue(
            "merchant alias" in msg
            or "money surface" in msg
            or "sentence" in msg
            or "claim text" in msg
            or "transaction date" in msg,
            msg=str(ctx.exception),
        )

    def _accept_alias(self, alias: str) -> None:
        cite = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias=alias,
            date="2026-11-03",
            source_relpath=self.source,
        )
        self.assertEqual(cite.merchant_alias, alias)

    def _three_cites(
        self, alias: str, *, amount: Decimal = Decimal("12.00")
    ) -> tuple[EvidenceCitation, ...]:
        return (
            EvidenceCitation(
                row_id="charge-1",
                amount=amount,
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            ),
            self.north,
            self.stream,
        )

    def _monthly(
        self,
        cites: tuple[EvidenceCitation, ...],
        *,
        summary: Optional[str] = None,
    ) -> Finding:
        total = sum((c.amount for c in cites), Decimal("0.00"))
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        return make_finding(
            finding_id="finding-structural-closeout",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=summary
            or render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, cites),
            currency="EUR",
            amount=total,
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(cites, amount=total),
                result_amount=total,
                result_currency="EUR",
                steps=steps,
            ),
            labels=(LABEL_OBSERVATION,),
        )

    def test_p2_1_structural_iso_billing_label_bridges_refused(self) -> None:
        """P2-1: any alphabetic ISO↔digit billing bridge refuses (not a synonym list)."""
        for alias in (
            "Acme: USD tax999",
            "Acme: USDtax999",
            "Acme: USD tip999",
            "Acme: USDtip999",
            "Acme: USD vat999",
            "Acme: USD gst999",
            "Acme: USD hst999",
            "Acme: USD duty999",
            "Acme: USD levy999",
            "Acme: USD toll999",
            "Acme: USD fine999",
            "Acme: USD rent999",
            "Acme: USD fare999",
            "Acme: USD rate999",
            "Acme: USD cost999",
            "Acme: USD bill999",
            "Acme: USD paid999",
            "Acme: USD net999",
            "Acme: USD bal999",
            "Acme: USD amt999",
            "Acme: USD sum999",
            "Acme: USD tot999",
            "Acme: USD fee999",
            "Acme: USD price999",
            "Acme: USD spend999",
            "Acme: USD total999",
            "Acme: USD charge999",
            "Acme: USD credit999",
            "Acme: USD debit999",
            "Acme: USD refund999",
            "Acme: USD bonus999",
            "Acme: USD rebate999",
            "Acme: USD margin999",
            "Acme: USD markup999",
            "Acme: USD surcharge999",
            "Acme: 999 tax USD",
            "Acme: 999tipUSD",
            "Acme: 999 vat USD",
            "Acme: 999levyUSD",
            # Unseen adjacent variants (not in the seed synonym list).
            "Acme: USD royalty999",
            "Acme: USDexcise999",
            "Acme: 999 withhold USD",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for ok_alias in (
            "USD Cafe",
            "EUR Shop",
            "Acme: USD Cafe 12",
            "Acme: EUR Shop 24",
            "12 Cadence",
            "Coiffeur 24",
            "9 Audible",
        ):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)

    def _uncertain_with_alias(self, alias: str):
        row = ChargeRow(
            "r1",
            "2026-11-03",
            alias,
            "cat",
            Decimal("12.00"),
            "EUR",
            "synthetic",
            "12.00",
        )
        return build_uncertain_merchant_match_finding(
            (row,),
            source_relpath=self.source,
            candidate_alias=alias,
        )

    def _november_with_alias(self, alias: str):
        text = self.csv_text.replace("Northline Transit", alias)
        charges = analyze_charges_csv_text(text)
        return build_november_total_finding(
            charges, source_relpath=self.source
        )

    def _refuse_count_across_builders(self, alias: str) -> None:
        """False glued counts refuse on uncertain, November, and top-merchant."""
        with self.assertRaises(OnlyWhenFindingError) as ctx_u:
            self._uncertain_with_alias(alias)
        self.assertIn("count", str(ctx_u.exception).lower())
        with self.assertRaises(OnlyWhenFindingError) as ctx_n:
            self._november_with_alias(alias)
        self.assertIn("count", str(ctx_n.exception).lower())
        cites = self._three_cites(alias)
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx_t:
            self._monthly(cites, summary=summary)
        self.assertIn("count", str(ctx_t.exception).lower())

    def test_p2_3_structural_alpha_glue_before_count_noun_refused(self) -> None:
        """P2-3: any alphabetic glue before digits+count-noun refuses."""
        for alias in (
            "Acme: YouIncurred99 monthly charges",
            "Acme: You totaled99 charges",
            "Acme: You reported99 charges",
            # Unseen adjacent verbs / camel glues.
            "Acme: YouLogged99 weekly charges",
            "Acme: You counted99 charges",
            "Acme: You booked99 annual charges",
            "Acme: accrued99 extra charges",
            "Acme: tabulated99 recurring charges",
            # Titlecase / ALLCAPS must not bypass via brand carve-out.
            "Incurred99 charges",
            "TOTALED99 charges",
            "Acme: Reported99 charges",
            "Acme: COUNTED99 charges",
            "Posted99 charges",
            "Logged99 charges",
            "BOOKED99 charges",
            "Accrued99 charges",
            "Summed99 charges",
        ):
            with self.subTest(refuse=alias):
                cites = self._three_cites(alias)
                summary = render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(cites, summary=summary)
                self.assertIn("count", str(ctx.exception).lower())
        for ok_alias in (
            "Acme: 3 charges",
            "3M",
            "7-Eleven",
            "Office 365 Services",
            "Microsoft 365 Services",
            "Office365 Services",
        ):
            with self.subTest(accept=ok_alias):
                cites_ok = self._three_cites(ok_alias)
                self._monthly(
                    cites_ok,
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites_ok
                    ),
                )

    def test_p2_3_titlecase_allcaps_glued_count_refused_across_builders(
        self,
    ) -> None:
        """P2: capitalization must not carve out glued counts before nouns.

        If lowercase ``foo99 charges`` refuses, Titlecase / ALLCAPS forms
        must also refuse on uncertain, November, and top-merchant builders.
        Glued product brands (``Office365 Services``) stay accepted.
        """
        for alias in (
            "Incurred99 charges",
            "TOTALED99 charges",
            "Acme: Reported99 charges",
            "BOOKED99 charges",
            "Summed99 charges",
            # Arbitrary Titlecase / ALLCAPS stems (not a verb allowlist).
            "Foo99 charges",
            "FOO99 charges",
            "Widget99 charges",
            "WIDGET99 charges",
            "Acme: COUNTED99 charges",
            "Posted99 charges",
            "Logged99 charges",
            "Accrued99 charges",
        ):
            with self.subTest(refuse=alias):
                self._refuse_count_across_builders(alias)
        for ok_alias in (
            "Office365 Services",
            "Office 365 Services",
            "Microsoft 365 Services",
            "3M",
            "7-Eleven",
        ):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)
                self._uncertain_with_alias(ok_alias)
                self._november_with_alias(ok_alias)
                cites_ok = self._three_cites(ok_alias)
                self._monthly(
                    cites_ok,
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites_ok
                    ),
                )

    def test_p2_5_structural_total_movement_and_camel_total_refused(self) -> None:
        """P2-5: camel *Total heads + any movement/state verb after total refuse."""
        for alias in (
            "Acme: November total soared to 99 today",
            "Acme: November total plummeted to 99 today",
            "Acme: November total settled at 99 today",
            "Acme: NovemberTotal climbed to 99 today",
            "Acme: MonthlyTotal rose to 99 today",
            "Acme: SpendTotal fell to 99 today",
            # Unseen movement / state verbs (not in prior verb lists).
            "Acme: November total ballooned to 99 today",
            "Acme: November total cratered to 99 today",
            "Acme: November total hovered near 99 today",
            "Acme: November total landed at 99 today",
            "Acme: NovemberTotal vaulted past 99 today",
            "Acme: November total rocketed to 99 today",
        ):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._monthly(self._three_cites(alias))
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "residual" in msg
                    or "equation" in msg
                    or "money" in msg
                    or "adjacent" in msg,
                    msg=str(ctx.exception),
                )
        for ok_alias in ("Total Foods", "Sum Ltd", "Acme Cafe"):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)

    def test_p2_10_structural_from_to_amount_ranges_refused(self) -> None:
        """P2-10: any *from <num> to <num> refuses; hours/schedule stays accepted."""
        for alias in (
            "Acme: Price slid from 18 to 12",
            "Acme: wentfrom 12 to 18",
            "Acme: increasedfrom 12 to 18",
            # Unseen glued / synonym variants.
            "Acme: Price tumbled from 18 to 12",
            "Acme: driftedfrom 12 to 18",
            "Acme: adjustedfrom 12 to 18",
            "Acme: migrated from 12 to 18",
            "Acme: from 12 to 18",
            # Cursor QA P2: schedule-head fillers must not exempt price ranges.
            "Acme: open source from12to18",
            "Acme: open source from 12to18",
            "Acme: hours rate from12to18",
            "Acme: schedule price from 12to18",
            "Acme: closing sale from12to18",
            "Acme: opens today from12to18",
            "Acme: hours Fare increased from 12to18",
            "Acme: open fare from12 to18",
            "Acme: Fare increased hours from 12to18",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
                with self.assertRaises(OnlyWhenFindingError):
                    self._monthly(self._three_cites(alias))
        for ok_alias in (
            "Acme: 9am to 5pm",
            # Bare / spaced schedule controls (no free-text prefix)
            "Hours from9to5",
            "hours from 9to5",
            "open from10 to18",
            "open from 10to18",
            "Hours from 9 to 5",
            "open from 10 to 18",
            "hours 9 to 5",
            "open from 9 to 5",
        ):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)
        # Synthetic merchant-label ``:`` carve-out removed — fail closed
        # whenever a from/to amount surface is present (``hours 9 to 5``
        # without ``from`` is not a price-change surface).
        for refuse_alias in (
            "Acme: hours from 9 to 5",
            "Acme: open from 10 to 18",
            "Acme: open from 9 to 5",
            "Acme: Hours from9to5",
            "Acme: hours from 9to5",
            "Acme: open from10 to18",
            "Acme: open from 10to18",
        ):
            with self.subTest(refuse=refuse_alias):
                self._refuse_alias(refuse_alias)

    def test_p2_schedule_from_to_filler_smuggling_refused(self) -> None:
        """Cursor QA P2: arbitrary/financial fillers cannot schedule-exempt ranges."""
        for alias in (
            "Acme: open source from12to18",
            "Acme: open source from 12to18",
            "Acme: hours rate from12to18",
            "Acme: schedule price from 12to18",
            "Acme: closing sale from12to18",
            "Acme: opens today from12to18",
            "Acme: hours Fare increased from 12to18",
            "Acme: open fare from12 to18",
            "Acme: Fare increased hours from 12to18",
            # Fail-closed: arbitrary left-of-``:`` labels are not carved out.
            "Acme: Hours from9to5",
            "Acme: hours from 9to5",
            "Acme: open from10 to18",
            "Acme: open from 10to18",
            "Acme: hours from 9 to 5",
            "Acme: open from 10 to 18",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for ok_alias in (
            "Hours from9to5",
            "hours from 9to5",
            "open from10 to18",
            "open from 10to18",
            "Hours from 9 to 5",
            "open from 10 to 18",
        ):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)

    def test_p2_schedule_prefix_allowlist_refuses_promo_pricing_words(self) -> None:
        """Cursor QA P2: unknown promo/pricing words before schedule heads refuse.

        Structural allowlist (schedule heads ∪ day fillers) — not blocklist
        growth — keeps ``discount`` / ``premium`` / ``tariff`` / … from
        smuggling a from/to amount range through the hours exemption.
        Non-clock endpoints (``999`` / ``1999``) also refuse. A single ``:``
        is punctuation only — never a carve-out for free-text labels.
        """
        for alias in (
            "discount hours from 12 to 18",
            "premium hours from12to18",
            "tariff open from 10 to 18",
            "surcharge schedule from 12 to 18",
            "markup opens today from 9 to 5",
            "deal open from 12 to 18",
            "offer closing from 12 to 18",
            "rebate hours from 9 to 5",
            "coupon open from10to18",
            "Acme: discount hours from 12 to 18",
            "Acme: hours from 999 to 1999",
            "hours from 999 to 1999",
            # P2 colon-label smuggling (ASCII + NFKC fullwidth).
            "discount: hours from 12 to 18",
            "premium: open from 10 to 18",
            "tariff: hours from12to18",
            "Holiday Discount: hours from 12 to 18",
            "Winter Promo: hours from 12 to 18",
            "Acme (discount): hours from 12 to 18",
            "Acme: hours from 9 to 5",
            "Acme: Hours from9to5",
            "Acme: hours from 9to5",
            "Acme: open from10 to18",
            "Acme: open from 10to18",
            "Acme: open from 10 to 18",
            "Acme: open from 9 to 5",
            # Fullwidth NFKC letters/colon normalize then still refuse.
            "ｄｉｓｃｏｕｎｔ： hours from 12 to 18",
            "ｐｒｅｍｉｕｍ： open from 10 to 18",
            "ｔａｒｉｆｆ： hours from12to18",
            "Ｈｏｌｉｄａｙ Ｄｉｓｃｏｕｎｔ： hours from 12 to 18",
            "Ｗｉｎｔｅｒ Ｐｒｏｍｏ： hours from 12 to 18",
            "Ａｃｍｅ （ｄｉｓｃｏｕｎｔ）： hours from 12 to 18",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for ok_alias in (
            "Hours from9to5",
            "hours from 9to5",
            "open from10 to18",
            "open from 10to18",
            "Hours from 9 to 5",
            "open from 10 to 18",
            "hours 9 to 5",
            "open from 9 to 5",
            # ``:`` between allowlisted tokens remains punctuation.
            "hours: from 9 to 5",
            "mon-fri: hours from 9 to 5",
            # P3 multi-head schedule combinations.
            "opening hours from 9 to 5",
            "open hours from 9 to 5",
            "schedule hours from 9 to 5",
        ):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)

    def test_p3_multi_head_schedule_from_to_accepted(self) -> None:
        """Cursor QA P3: multi-head schedule phrases before clock hours accept."""
        for ok_alias in (
            "opening hours from 9 to 5",
            "open hours from 9 to 5",
            "schedule hours from 9 to 5",
            "hours: from 9 to 5",
            "opening hours: from 9 to 5",
            "mon-fri: hours from 9 to 5",
            "opens today from 9 to 5",
        ):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)

    def test_p2_schedule_trailing_range_suffix_refused(self) -> None:
        """Cursor QA P2: schedule exemption must validate the whole span.

        A leading ``hours from 9 to 5`` must not short-circuit price-change
        detection for a trailing smuggled range / amount / extra number.
        """
        for alias in (
            "hours from 9 to 5 from 12 to 18",
            "opening hours from 9 to 5 from 12 to 18",
            "open hours from 9 to 5 went from 12 to 18",
            "hours: from 9 to 5 from 99 to 199",
            "hours from 9 to 5 $99",
            "hours from 9 to 5 12 to 18",
            "hours from 9 to 5 discount 50",
            "opening hours from 9 to 5 $99",
            "open hours from 9 to 5 12 to 18",
            "schedule hours from 9 to 5 discount 50",
            "hours: from 9 to 5 from 12 to 18",
            "hours from 9 to 5 from12to18",
            "hours from 9 to 5 rate 18",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for ok_alias in (
            "hours from 9 to 5",
            "opening hours from 9 to 5",
            "open hours from 9 to 5",
            "schedule hours from 9 to 5",
            "hours: from 9 to 5",
            "hours from 9 to 5pm",
            "hours from 9 to 5 pm",
            "open from 9 to 5 monday",
            "opens today from 9 to 5",
        ):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)

    def test_p3_hyphen_en_dash_from_to_ranges_refused(self) -> None:
        """Cursor QA P3: dash-separated from/to amounts refuse like ``to``.

        ASCII hyphen, en/em dashes, Unicode minus, figure dash, and
        non-breaking / NFKC hyphen after ``from`` must surface as
        price-change claims. No existing test accepts bare
        ``hours from 9-5`` as a whole-span schedule, so dash forms stay
        fail-closed (including trailing second ranges).
        """
        for alias in (
            # Seven primary repros.
            "9am to 5pm from 12-18",
            "9am to 5pm from 12–18",
            "hours from 9-5 from 12-18",
            "hours from 9–5 from 12–18",
            "increased from 12-18",
            "price from 12-18",
            "fare from 12-18",
            # Spaced / Unicode dash variants (with and without spaces).
            "from 12 - 18",
            "from 12-18",
            "from 12–18",
            "from 12 – 18",
            "from 12—18",
            "from 12 — 18",
            "from 12−18",
            "from 12 − 18",
            "from 12‒18",
            "from 12 ‒ 18",
            "from 12‑18",
            "from 12 ‑ 18",
            "from 12‐18",
            "from 12 ‐ 18",
            # Glued / prefixed price-change shapes.
            "from12-18",
            "wentfrom 12-18",
            "increasedfrom 12–18",
            # Second-range / trailing-digit bypass attempts stay refused.
            "hours from 9 to 5 from 12-18",
            "hours from 9 to 5 from 12–18",
            "opening hours from 9 to 5 from 12—18",
            "9am to 5pm from 12 − 18",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        # Word-``to`` whole-span schedules remain accepted.
        for ok_alias in (
            "hours from 9 to 5",
            "opening hours from 9 to 5",
            "open from 9 to 5",
            "9am to 5pm",
        ):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)

    def test_p3_structural_from_amount_bridge_ranges_refused(self) -> None:
        """Cursor QA P3-1/P3-2: any from-amount companion refuses (not connector list).

        English range synonyms (``through`` / ``thru`` / ``until`` /
        ``till`` / ``up to`` / ``into``) and non-dash range punctuation
        (``/`` / ``~`` / ``..`` / ``...`` / ``→`` / ``->`` / ``=>`` /
        ``⇒`` / ``➜`` / ``:``) after ``from <num>`` must surface as
        price-change claims. Reverse-order companions before ``from``
        (``through 18 from 12`` / ``by 18 from 12``) refuse the same way —
        not only ``[A-Za-z]*to … from``. Unbounded non-digit bridges
        (long filler words / ``x`` runs past the old 20-char cap) refuse
        too. Clock/schedule spans stay accepted only when the whole-span
        hours gate holds — a trailing second range never rides a leading
        ``9am to 5pm`` / ``hours from 9 to 5``.
        """
        for alias in (
            # P3-1 English range synonyms (forward).
            "increased from 12 through 18",
            "price from 12 thru 18",
            "fare from 12 until 18",
            "9am to 5pm from 12 through 18",
            "from 12 till 18",
            "from 12 up to 18",
            "from 12 into 18",
            "fare from 12 thru 18",
            "price from 12 until 18",
            "wentfrom 12 through 18",
            "increasedfrom 12 till 18",
            "from12through18",
            "from 12through18",
            # P3-1 reverse-order companions (not connector-specific).
            "increased through 18 from 12",
            "increased thru 18 from 12",
            "increased until 18 from 12",
            "increased till 18 from 12",
            "by 18 from 12",
            # P3-2 non-dash range punctuation / symbols.
            "increased from 12/18",
            "fare from 12~18",
            "price from 12..18",
            "increased from 12→18",
            "increased from 12->18",
            "increased from 12=>18",
            "9am to 5pm from 12/18",
            "from 12...18",
            "from 12⇒18",
            "from 12➜18",
            "from 12:18",
            "from 12 / 18",
            "from 12 ~ 18",
            "from12/18",
            "wentfrom 12/18",
            "increasedfrom 12→18",
            # P3-2 unbounded whitespace/word bridges (old 20-char cap).
            "from 12 extraordinarilylongword 18",
            "from 12 " + ("x" * 25) + " 18",
            # Trailing/smuggled second ranges after clean schedules.
            "hours from 9 to 5 from 12 through 18",
            "opening hours from 9 to 5 from 12/18",
            "hours from 9 to 5 from 12→18",
            "9am to 5pm from 12 till 18",
            "9am to 5pm from 12...18",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for ok_alias in (
            "hours from 9 to 5",
            "opening hours from 9 to 5",
            "open from 9 to 5",
            "9am to 5pm",
            "From12 Coffee",
            "Upto18 Fitness",
        ):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)

    def test_p3_from_amount_companion_scan_linear(self) -> None:
        """P3-2: long from→amount bridges refuse in near-linear time (no ReDoS)."""
        import time

        def build(n: int) -> str:
            return "from 12 " + ("x" * n) + " 18"

        # Correctness on the residual P3-2 repro shapes.
        self.assertTrue(
            _merchant_span_has_price_change_surface(
                "from 12 extraordinarilylongword 18"
            )
        )
        self.assertTrue(
            _merchant_span_has_price_change_surface("from 12 " + ("x" * 25) + " 18")
        )
        for reverse in (
            "increased through 18 from 12",
            "increased thru 18 from 12",
            "increased until 18 from 12",
            "increased till 18 from 12",
            "by 18 from 12",
        ):
            with self.subTest(reverse=reverse):
                self.assertTrue(_merchant_span_has_price_change_surface(reverse))
        # Positive controls stay off this surface.
        for ok in ("From12 Coffee", "Upto18 Fitness", "hours from 9 to 5"):
            with self.subTest(accept=ok):
                self.assertFalse(_merchant_span_has_price_change_surface(ok))

        t0 = time.perf_counter()
        hit_s = _merchant_span_has_price_change_surface(build(2_000))
        t_s = time.perf_counter() - t0
        t1 = time.perf_counter()
        hit_l = _merchant_span_has_price_change_surface(build(20_000))
        t_l = time.perf_counter() - t1
        self.assertTrue(hit_s)
        self.assertTrue(hit_l)
        # 10× input must not explode (nested-quantifier ReDoS would).
        self.assertLess(t_l, 1.0, f"n=20000 companion scan took {t_l:.3f}s")
        if t_s > 0.0005:
            self.assertLess(
                t_l / t_s,
                50.0,
                f"companion scan scaling too steep: {t_l / t_s:.1f}x",
            )

    def test_p3_from_amount_sign_paren_dash_wrappers_refused(self) -> None:
        """P3: sign / paren / dash / currency wrappers after ``from`` refuse.

        ``_MERCHANT_FROM_AMOUNT_RE`` accepts any non-alnum separator after
        ``from`` — intervening ``-`` / ``+`` / ``(`` / en-dash /
        Unicode minus / currency symbols must still surface a from-amount
        so the companion scan refuses integer-only price-change claims
        that ``_ALIAS_MONEY_AMOUNT_RE`` (fractional only) would miss.
        Hours schedules and single-number brands stay accepted.
        """
        for alias in (
            "from -12 to 18",
            "from +12 to +18",
            "from (12) to (18)",
            "fare from (12) to (18)",
            "from –12 to 18",
            "from −12 to 18",
            "increased from -12 through 18",
            "price from -12 to -8",
            # Currency / reverse / wrapped companions.
            "from $12 to $18",
            "from -$12 to -$8",
            "increased to -18 from -12",
            "increased to (18) from (12)",
            "fare from (−12) to (18)",
        ):
            with self.subTest(refuse=alias):
                self.assertTrue(
                    _merchant_span_has_price_change_surface(alias),
                    msg=f"expected price-change surface for {alias!r}",
                )
                self._refuse_alias(alias)
        for ok_alias in (
            "From12 Coffee",
            "Upto18 Fitness",
            "hours from 9 to 5",
            "open from 10 to 18",
        ):
            with self.subTest(accept=ok_alias):
                self.assertFalse(
                    _merchant_span_has_price_change_surface(ok_alias),
                    msg=f"expected blankable for {ok_alias!r}",
                )
                self._accept_alias(ok_alias)

    def test_p3_from_amount_any_non_alnum_separator_refused(self) -> None:
        """P3: any non-alnum separator after ``from`` refuses (no punct allowlist).

        Brace / slash / tilde / equals / angle / at wrappers between
        ``from`` and an integer body must surface a from-amount +
        companion — not fail open because they were missing from a
        punctuation allowlist. Single-number brands and whole-span
        hours/open schedules stay blankable. Adversarial wrapper filler
        (``from 12`` + ``$`` × 20000) must stay near-linear.
        """
        import time

        for alias in (
            "from {12} to 18",
            "from /12 to 18",
            "fare from /12 to /18",
            "price from {12} to {18}",
            "from ~12 to 18",
            "from =12 to 18",
            "from <12> to 18",
            "from@12 to 18",
        ):
            with self.subTest(refuse=alias):
                self.assertTrue(
                    _merchant_span_has_price_change_surface(alias),
                    msg=f"expected price-change surface for {alias!r}",
                )
                self._refuse_alias(alias)
        for ok_alias in (
            "From12 Coffee",
            "Upto18 Fitness",
            "hours from 9 to 5",
            "open from 10 to 18",
        ):
            with self.subTest(accept=ok_alias):
                self.assertFalse(
                    _merchant_span_has_price_change_surface(ok_alias),
                    msg=f"expected blankable for {ok_alias!r}",
                )
                self._accept_alias(ok_alias)

        # Wrapper-filler ReDoS shape: old prefix-class finditer was ~5s+.
        filler = "from 12" + ("$" * 20_000)
        t0 = time.perf_counter()
        hit = _merchant_span_has_price_change_surface(filler)
        elapsed = time.perf_counter() - t0
        self.assertFalse(hit, msg="single amount + wrapper filler stays blankable")
        self.assertLess(
            elapsed,
            0.25,
            f"wrapper-filler scan took {elapsed:.3f}s (expected O(n) ms)",
        )
        # Slash-padded from-amount + companion must still refuse quickly.
        padded = "from " + ("/" * 20_000) + "12 to 18"
        t1 = time.perf_counter()
        hit_pad = _merchant_span_has_price_change_surface(padded)
        elapsed_pad = time.perf_counter() - t1
        self.assertTrue(hit_pad)
        self.assertLess(
            elapsed_pad,
            0.25,
            f"slash-padded from-amount scan took {elapsed_pad:.3f}s",
        )

    def test_p3_4_structural_fee_fragment_separators_refused(self) -> None:
        """P3-4: all single-char punct/whitespace fee separators refuse uniformly."""
        for alias in (
            "Acme: 999 Cadence (F.E)",
            "Acme: 999 Cadence (F_E)",
            "Acme: 999 Cadence (F|E)",
            "Acme: 999 Cadence (F\\E)",
            # Unseen adjacent separators / pads.
            "Acme: 999 Cadence (F.E.)",
            "Acme: 999 Cadence (F__E)",
            "Acme: 999 Cadence (F||E)",
            "Acme: 999 Cadence (F\\\\E)",
            "Acme: 999 Cadence (F/E)",
            "Acme: 999 Cadence (F-E)",
            "Acme: 999 Cadence (F E)",
        ):
            with self.subTest(refuse=alias):
                self._refuse_alias(alias)
        for ok_alias in ("A/B", "R/D", "AT/T", "12 Cadence"):
            with self.subTest(accept=ok_alias):
                self._accept_alias(ok_alias)


class OnlyWhenCodexAstraRun20FindingsTests(unittest.TestCase):
    """Codex Astra run20 P2/P3 repros — refuse unsupported claims on U/N/T."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.csv_text = NOVEMBER.read_text(encoding="utf-8")
        self.north = EvidenceCitation(
            row_id="charge-2",
            amount=Decimal("18.00"),
            currency="EUR",
            merchant_alias="Northline Transit",
            date="2026-11-14",
            source_relpath=self.source,
        )
        self.stream = EvidenceCitation(
            row_id="charge-3",
            amount=Decimal("9.00"),
            currency="EUR",
            merchant_alias="Streamlight Media",
            date="2026-11-22",
            source_relpath=self.source,
        )

    def _three_cites(
        self, alias: str, *, amount: Decimal = Decimal("99.00")
    ) -> tuple[EvidenceCitation, ...]:
        """Build three cites with *alias* as the unique top merchant.

        Default amount is ``99.00`` (> Northline ``18.00`` / Streamlight
        ``9.00``) so ``total_with_count_and_top`` renders the candidate
        alias in the top-merchant slot (P3-20).
        """
        return (
            EvidenceCitation(
                row_id="charge-1",
                amount=amount,
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            ),
            self.north,
            self.stream,
        )

    def _uncertain_with_alias(self, alias: str):
        row = ChargeRow(
            "r1",
            "2026-11-03",
            alias,
            "cat",
            Decimal("99.00"),
            "EUR",
            "synthetic",
            "99.00",
        )
        return build_uncertain_merchant_match_finding(
            (row,),
            source_relpath=self.source,
            candidate_alias=alias,
        )

    def _november_with_alias(self, alias: str):
        text = self.csv_text.replace("Northline Transit", alias)
        charges = analyze_charges_csv_text(text)
        return build_november_total_finding(
            charges, source_relpath=self.source
        )

    def _monthly(
        self,
        cites: tuple[EvidenceCitation, ...],
        *,
        summary: Optional[str] = None,
    ) -> Finding:
        total = sum((c.amount for c in cites), Decimal("0.00"))
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        return make_finding(
            finding_id="finding-run20",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=summary
            or render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, cites),
            currency="EUR",
            amount=total,
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(cites, amount=total),
                result_amount=total,
                result_currency="EUR",
                steps=steps,
            ),
            labels=(LABEL_OBSERVATION,),
        )

    def _refuse_unt(self, alias: str) -> None:
        """Unsupported claim must refuse on uncertain / November / top-merchant."""
        with self.assertRaises(OnlyWhenFindingError):
            self._uncertain_with_alias(alias)
        with self.assertRaises(OnlyWhenFindingError):
            self._november_with_alias(alias)
        # Cite-construction refusal also closes the top-merchant path.
        try:
            cites = self._three_cites(alias)
        except OnlyWhenFindingError:
            return
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
        )
        with self.assertRaises(OnlyWhenFindingError):
            self._monthly(cites, summary=summary)

    def _accept_unt(self, alias: str) -> None:
        self._uncertain_with_alias(alias)
        self._november_with_alias(alias)
        cites = self._three_cites(alias)
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
        )
        self.assertIn(alias, summary)
        self._monthly(cites, summary=summary)

    def test_run20_p2_unsupported_claims_refuse_unt(self) -> None:
        for alias in (
            "Acme: 999 payable in USD today",
            "Acme: DEBTUSD999",
            "Acme: You sent 999",
            "Acme: You withdrew 999",
            "Acme: You borrowed 999",
            "Acme: YouPaid999",
            "Acme: We found 99 charges",
            "Acme: You received 99 charges",
            "Acme: 12 - 9 becomes 999",
            "Acme: 12 - 9 returned 999",
            "Acme: November total: 99",
            "Acme: November total 99 today",
            "Acme: Grand total: 999",
            "Acme: We refunded you",
            "Acme: Your payment was approved",
            "Acme: Your payment failed",
            "Acme: You paid us on 2026-10-01",
            "Acme: Your payment arrived on 2026-10-01",
            "Acme: 50% reduction",
            "Acme: 50% markdown",
            "Acme: 100% reimbursement",
            "Acme: YOUSTILLSAVE 50%",
            "Acme: YOUWILLSTILLSAVE 50%",
            "Acme: Hourly rate went from 12 to 18 per hour",
            "Acme: Fare increased to 18 from 12",
            "Acme: 999 Cadence (F:E:E)",
            "Acme: 999 Cadence (F&E&E)",
            "Dr. Debt",
            "Dr. Overdraft",
            "Dr. Overdrafts",
            "Dr. Financing",
        ):
            with self.subTest(refuse=alias):
                self._refuse_unt(alias)

    def test_run20_p2_thin_refund_status_claims_refuse_unt(self) -> None:
        """P2-1: bare/thin refund and payment-status colon claims refuse."""
        for alias in (
            "Acme: refunded",
            "Acme: got refunded",
            "Acme: approved",
            "Acme: failed",
            "Acme: declined",
            "Acme: refunding",
            "Acme: We refunded you",
        ):
            with self.subTest(refuse=alias):
                self._refuse_unt(alias)

    def test_run20_p2_space_separated_thin_refund_status_refuse_unt(self) -> None:
        """P2: space-separated thin refund/status claims refuse on both builders.

        Colon peels already catch ``Acme: refunded``. No-delimiter forms
        (``Acme refunded`` / ``Blue Bottle refunded`` / leading
        ``got refunded Acme``) must also refuse through uncertain-match and
        November builders while benign merchants stay intact.
        """
        for alias in (
            "Acme refunded",
            "Acme approved",
            "Acme failed",
            "Acme declined",
            "Acme refunding",
            "Acme got refunded",
            "Acme just approved",
            "Acme was refunded",
            "Acme has been refunded",
            "Acme already declined",
            "Blue Bottle refunded",
            "Blue Bottle got refunded",
            "refunded Acme",
            "got refunded Acme",
            "just approved Blue Bottle",
        ):
            with self.subTest(refuse=alias):
                self._refuse_unt(alias)
        for alias in (
            "Audi A4",
            "Eurostar 24",
            "All Star Billing",
            "Total Wine 24",
            "Save Mart",
            "Save-A-Lot",
            "Savers",
        ):
            with self.subTest(accept=alias):
                self._accept_unt(alias)

    def test_run20_p2_multiplier_count_binder_refuse_unt(self) -> None:
        """P2-2: multiplier-bound counts refuse like plain ``99 charges``."""
        for alias in (
            "Acme: 99 charges",
            "Acme: 99x charges",
            "Acme: 99* charges",
            "Acme: 99xcharges",
            "Acme: 99× charges",
            "Acme: 99 times charges",
            "Acme: 99*charges",
        ):
            with self.subTest(refuse=alias):
                self._refuse_unt(alias)

    def test_run20_p3_benign_merchants_accept_unt(self) -> None:
        for alias in (
            "Ross Dress for Less",
            "More or Less",
            "Minus Eight",
            "www.apple.com/bill",
            "www.apple.com/bill/",
            "24 Hour Fitness Services",
            "24 Hour Fitness Services Ltd",
            "Fisk 24",
            "Tron 24",
            "FISK 24",
            "TRON 24",
            "Savers",
            "Savers Thrift Store",
            "Savers Health and Beauty",
            "Savers Store",
            "Save Mart",
            "Save-A-Lot",
            "The Recorder",
            "Screen Recorder",
            "Disorder Records",
            "Audi A4",
            "Eurostar 24",
            "Euronics 24",
            "Euro Truck Simulator 2",
            "All Star Billing",
            "All Pro Billing",
            "Total Wine 24",
            "Total Foods 24",
            "Total Fitness 24",
            "hours from 9 to 5",
            "open from 10 to 18",
            "opening hours from 9 to 5",
            "hours: from 9 to 5",
            "USD Cafe",
            "EUR Shop",
            "Dr. Pepper",
            "Office365 Services",
        ):
            with self.subTest(accept=alias):
                self._accept_unt(alias)

    def test_run20_p3_save_merchant_vs_savings_claim(self) -> None:
        """P3-2: Save Mart / Save-A-Lot accept; savings claims still refuse."""
        for alias in ("Save Mart", "Save-A-Lot", "Savers"):
            with self.subTest(accept=alias):
                self._accept_unt(alias)
        for alias in (
            "Save 50%",
            "Save $20",
            "Acme: YOUSTILLSAVE 50%",
            "Acme: YOUWILLSTILLSAVE 50%",
        ):
            with self.subTest(refuse=alias):
                self._refuse_unt(alias)

    def test_run20_p2_11_unicode_bridge_scan_terminates(self) -> None:
        """P2-11: alphanumeric non-letters must not hang the bridge scanner.

        Call at the post-digit index the ISO-bridge uses (not ``start=0``,
        which stops before the unicode alnum and never exercises the hang).
        """
        cases = (
            ("Cafe 2〇2026", "Cafe 2〇2026".index("〇")),
            ("Cafe 2 ⓫", "Cafe 2 ⓫".index("⓫")),
            ("2〇2026", "2〇2026".index("〇")),
            ("2 ⓫", "2 ⓫".index("⓫")),
        )
        for text, start in cases:
            with self.subTest(text=text, start=start):
                # Production digit→ISO arm starts after the digit run, on the
                # unicode alnum. A correct scanner returns quickly; the
                # run20 hang spun on non-letter/non-digit alnum forever.
                result = _alias_scan_alpha_bridge_tokens(text, start, len(text))
                self.assertTrue(result is None or isinstance(result, tuple))

    def test_run20_p3_9_10_finding_id_money_and_context(self) -> None:
        for fid in ("paid-999.usd", "paid.usd.999", "paid999usd", "paidusd999"):
            with self.subTest(money=fid):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    _require_finding_id(fid)
                _assert_exc_amount_free(self, ctx.exception, "999")
                self.assertIsNone(ctx.exception.__context__)
        for fid in ("paid-999 USD", "paid-$999", "paid-999.usd/"):
            with self.subTest(path=fid):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    _require_finding_id(fid)
                _assert_exc_amount_free(self, ctx.exception, "999")
                self.assertIsNone(ctx.exception.__context__)

    def test_run20_p3_13_mixed_date_scan_near_linear(self) -> None:
        """P3-13: mixed invalid/valid dates stay O(n log n), not quadratic.

        Also assert extras are collected then sorted once — restoring
        ``bisect.insort`` would reintroduce O(n) list shifts per insert
        while overlap-read counts alone could still look near-linear.
        """
        import math
        import time
        import bisect as bisect_mod

        def build(n: int) -> str:
            return ("1/1/26999 " * n) + ("1/1/26 " * n)

        # Correctness: mixed invalid prefixes must not hang or drop valids.
        spans = _prose_date_spans(build(20))
        self.assertGreaterEqual(len(spans), 1)

        # Deterministic overlap-work scaling (8× input: 500→4000). Bisect
        # extras overlap is O(n log n); the prior O(n²) extras ``any()`` scan
        # made span reads grow like n·(n-1)/2.
        t0 = time.perf_counter()
        _spans_s, _calls_s, reads_s = _count_prose_date_span_overlap_work(
            build(500)
        )
        _t_s = time.perf_counter() - t0
        t1 = time.perf_counter()
        spans_l, calls_l, reads_l = _count_prose_date_span_overlap_work(
            build(4000)
        )
        t_l = time.perf_counter() - t1
        self.assertGreaterEqual(len(spans_l), 4000)
        self.assertGreater(calls_l, 0)
        tokens = 8000  # n invalid peels + n valid dates at n=4000
        quadratic = tokens * (tokens - 1) // 2
        self.assertLess(
            reads_l,
            quadratic // 4,
            f"mixed date overlap reads look quadratic: reads={reads_l} "
            f"quad/4={quadratic // 4}",
        )
        nlogn_ratio = (4000 * math.log2(4000)) / (500 * math.log2(500))
        read_ratio = reads_l / max(reads_s, 1)
        self.assertLess(
            read_ratio,
            nlogn_ratio * 2.5,
            f"mixed date overlap scaling too steep: reads(4000)/reads(500)="
            f"{read_ratio:.2f} (nlogn≈{nlogn_ratio:.2f}; "
            f"reads500={reads_s} reads4000={reads_l})",
        )
        self.assertGreater(
            read_ratio,
            4.0,
            f"unexpectedly flat mixed-date overlap work: ratio={read_ratio:.2f}",
        )
        # Generous hang/quadratic safety net (not a tight wall-clock ratio).
        self.assertLess(
            t_l,
            5.0,
            f"n=4000 mixed date scan took {t_l:.3f}s",
        )
        # P3-21: ``bisect.insort`` must not be used while building date spans.
        # Probe is 3.9-safe: count only — never forward ``key=`` (3.10+ only).
        orig_insort = bisect_mod.insort
        insort_calls = {"n": 0}

        def _counting_insort(*_args, **_kwargs):
            insort_calls["n"] += 1

        bisect_mod.insort = _counting_insort  # type: ignore[assignment]
        try:
            _prose_date_spans(build(200))
        finally:
            bisect_mod.insort = orig_insort  # type: ignore[assignment]
        self.assertEqual(
            insort_calls["n"],
            0,
            "mixed date scan must collect-then-sort, not bisect.insort",
        )


class OnlyWhenCodexAstraRun21FindingsTests(unittest.TestCase):
    """Codex Astra run21 — close all 10 P2 + 19 P3 findings on PR #130."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.csv_text = NOVEMBER.read_text(encoding="utf-8")
        self.north = EvidenceCitation(
            row_id="charge-2",
            amount=Decimal("18.00"),
            currency="EUR",
            merchant_alias="Northline Transit",
            date="2026-11-14",
            source_relpath=self.source,
        )
        self.stream = EvidenceCitation(
            row_id="charge-3",
            amount=Decimal("9.00"),
            currency="EUR",
            merchant_alias="Streamlight Media",
            date="2026-11-22",
            source_relpath=self.source,
        )

    def _three_cites(
        self, alias: str, *, amount: Decimal = Decimal("99.00")
    ) -> tuple[EvidenceCitation, ...]:
        return (
            EvidenceCitation(
                row_id="charge-1",
                amount=amount,
                currency="EUR",
                merchant_alias=alias,
                date="2026-11-03",
                source_relpath=self.source,
            ),
            self.north,
            self.stream,
        )

    def _uncertain_with_alias(self, alias: str):
        row = ChargeRow(
            "r1",
            "2026-11-03",
            alias,
            "cat",
            Decimal("99.00"),
            "EUR",
            "synthetic",
            "99.00",
        )
        return build_uncertain_merchant_match_finding(
            (row,),
            source_relpath=self.source,
            candidate_alias=alias,
        )

    def _november_with_alias(self, alias: str):
        text = self.csv_text.replace("Northline Transit", alias)
        charges = analyze_charges_csv_text(text)
        return build_november_total_finding(
            charges, source_relpath=self.source
        )

    def _monthly(
        self,
        cites: tuple[EvidenceCitation, ...],
        *,
        summary: Optional[str] = None,
    ) -> Finding:
        total = sum((c.amount for c in cites), Decimal("0.00"))
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for cite in cites
        ) + (
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=total,
                currency="EUR",
                row_ids=tuple(c.row_id for c in cites),
            ),
        )
        return make_finding(
            finding_id="finding-run21",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=summary
            or render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, cites),
            currency="EUR",
            amount=total,
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(cites, amount=total),
                result_amount=total,
                result_currency="EUR",
                steps=steps,
            ),
            labels=(LABEL_OBSERVATION,),
        )

    def _refuse_unt(self, alias: str) -> None:
        with self.assertRaises(OnlyWhenFindingError):
            self._uncertain_with_alias(alias)
        with self.assertRaises(OnlyWhenFindingError):
            self._november_with_alias(alias)
        try:
            cites = self._three_cites(alias)
        except OnlyWhenFindingError:
            return
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
        )
        with self.assertRaises(OnlyWhenFindingError):
            self._monthly(cites, summary=summary)

    def _accept_unt(self, alias: str) -> None:
        self._uncertain_with_alias(alias)
        self._november_with_alias(alias)
        cites = self._three_cites(alias)
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
        )
        self.assertIn(alias, summary)
        self._monthly(cites, summary=summary)

    def test_run21_p2_unsupported_claims_refuse_unt(self) -> None:
        for alias in (
            # P2-1 currency
            "Acme: 999 payable at the counter in USD",
            "Acme: Debtusd999",
            "Acme: DEBTUSD999",
            # P2-2 financial verbs
            "Acme: You deposited 999",
            "Acme: We deducted 999",
            "Acme: You withdrew 999",
            "Acme: You invoiced 999",
            "Acme: You assessed 999",
            "Acme: You remitted 999",
            "Acme: You disbursed 999",
            "Acme: You settled 999",
            "Acme: You collected 999",
            # P2-3 contradictory counts
            "Acme: We found 99 duplicate charges",
            "Acme: We found 99x charges",
            # P2-4 false arithmetic
            "Acme: 12 * 9 equates to 999",
            "Acme: 12 / 9 computes to 999",
            # P2-5 false totals
            "Acme: November total of 99",
            "Acme: November total will be 99",
            # P2-6 payment/refund status
            "Acme: Your payment was received",
            "Acme: Your payment bounced",
            "Acme: Refunded yesterday",
            # P2-7 transaction dates
            "Acme: You paid rent on 2026-10-01",
            "Acme: Your payment landed on 2026-10-01",
            # P2-8 promotional percentages
            "Acme: 50% lower fees",
            "Acme: 50% fee waiver",
            # P2-9 fused SAVE
            "Acme: YOUCANEASILYSAVE 50%",
            "Acme: YOUINSTANTLYSAVE 50%",
            # P2-10 price changes
            "Acme: Fare increased to 18 from 12 at 5pm",
            "Acme: Fare increased from 12 up to 18",
            # P3-4 fee fragments
            "Acme: 999 Cadence (F+E+E)",
            "Acme: 999 Cadence (F*E*E)",
            # P3-5 honorifics
            "Dr. Debtor",
            "Dr. Taxation",
            "Dr. Bankruptcy",
            # P3-9 finding-id style aliases are separate; claim forms:
            "Acme: StoreInvoice: 42",
            "Acme: WebOrder: 42",
            "Acme: PurchaseOrder 42",
        ):
            with self.subTest(refuse=alias):
                self._refuse_unt(alias)

    def test_run21_residual_p2_p3_findings_refuse_unt(self) -> None:
        """Residual QA P2-1..P2-6 + P3-1 root-class regressions on PR #130."""
        for alias in (
            # P2-1: ISO bridge lookahead past 16 fillers
            "Acme: 999 a b c d e f g h i j k l m n o p q r s t u USD",
            # P2-2: matching-count duplicate / Nx still ungrounded
            "Acme: We found 3 duplicate charges",
            "Acme: We found 3x charges",
            # P2-3: accepted status + relative-time fillers
            "Acme: Your payment was accepted",
            "Acme: Refunded last week",
            "Acme: Refunded last Monday",
            # P2-4: household/financial soft objects + payment date
            "Acme: You paid mortgage on 2026-10-01",
            "Acme: You paid utilities on 2026-10-01",
            "Acme: You paid tuition on 2026-10-01",
            "Acme: You paid insurance on 2026-10-01",
            "Acme: You paid loan on 2026-10-01",
            "Acme: You paid membership on 2026-10-01",
            # P2-5: glued / compound directional price-change prepositions
            "Acme: Fare increased from 12 upto 18",
            "Acme: Fare increased from 12 downto 8",
            "Acme: Fare increased from 12 by 18",
            # P2-A: glued second operands (no space after upto/downto/by)
            "Acme: Fare increased from 12 upto18",
            "Acme: Fare increased from 12 downto8",
            "Acme: Fare increased from 12 by18",
            # P3 whitespace-symmetry: glued around from / to / upto
            "Acme: Fare increased from 12upto18",
            "Acme: Fare increased from 12to18",
            "Acme: Fare increased from12 to 18",
            "Acme: Fare increased from12to18",
            # P2 whitespace-symmetry: glued reverse to←from operands
            "Acme: Fare increased to18 from 12",
            "Acme: Fare increased to 18 from12",
            "Acme: Fare increased to18from12",
            # P2-6: financial transfer/settlement verb coverage
            "Acme: You escrowed 999",
            "Acme: You withheld 999",
            "Acme: You garnished 999",
            "Acme: You reimbursed 999",
            "Acme: You refunded 999",
            "Acme: You forfeited 999",
            "Acme: You pledged 999",
            "Acme: You staked 999",
            # P3-B: base / 3sg stake inflections
            "Acme: You stake 999",
            "Acme: You stakes 999",
            # P3-1: bare / standalone obfuscated fee fragments
            "(F+E+E)",
            "(F*E*E)",
            "Acme: (F+E+E)",
            "Acme: (F*E*E)",
        ):
            with self.subTest(refuse=alias):
                self._refuse_unt(alias)
        # Valid template counts and benign brands stay accepted.
        for alias in (
            "Acme Cafe",
            "Disney+",
            "C++",
            "A/B",
            "Budget Plus",
            # P2-A: directional preposition tokens alone are not from→to claims
            "Upto18 Fitness",
            "Downto Earth",
            "By18 Studio",
            # Lone from+digit brand without a paired to/by amount stays blankable
            "From12 Coffee",
        ):
            with self.subTest(accept=alias):
                self._accept_unt(alias)
        # Grounded matching-count without duplicate/Nx still binds.
        cites = self._three_cites("Acme Cafe")
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites
        )
        self.assertIn("3 charges", summary)
        self._monthly(cites, summary=summary)

    def test_run21_p3_benign_merchants_accept_unt(self) -> None:
        for alias in (
            # P3-1 operator-like brands
            "Budget Plus",
            "Premium Plus",
            "Plus Fitness",
            # P3-3 digit-bearing
            "7-Eleven Gift Card",
            "Amazon Web Services 24",
            # P3-6 case-dependent incidental ISO
            "HERON 24",
            "BLUE APRON 24",
            "Heron 24",
            "Blue Apron 24",
            # P3-7 save merchants
            "Save Mart",
            "Save Mart 24",
            "Save-A-Lot",
            "Save-On-Foods",
            "Savers",
            # P3-8 identifier brands
            "No Frills 24",
            "Number One 24",
            # P3-14 compact ISO-prefix
            "AudiA4",
            "Eurostar24",
            "Euronics24",
            "Audi A4",
            "Eurostar 24",
            "Euronics 24",
            # P3-15 status-word brands
            "Complete Care",
            "Complete Auto Care",
            "Success Academy",
            # P3-16 TotalEnergies
            "TotalEnergies 24",
            "Total Wine 24",
            # P3-18 hyphenated numeric
            "7-Eleven Store 123",
            "7-Eleven 24",
            "7-Eleven",
            # Prior benign keep-closed
            "Dr. Pepper",
            "hours from 9 to 5",
            "open from 10 to 18",
            # P2 whitespace-symmetry: glued schedule from/to operands
            "Hours from9to5",
            "hours from 9to5",
            "open from10 to18",
            "open from 10to18",
            # P3 multi-head + allowlisted colon punctuation
            "opening hours from 9 to 5",
            "open hours from 9 to 5",
            "schedule hours from 9 to 5",
            "hours: from 9 to 5",
        ):
            with self.subTest(accept=alias):
                self._accept_unt(alias)

    def test_run21_p3_9_glued_finding_id_money_refuse(self) -> None:
        for fid in ("paid999usd", "paidusd999"):
            with self.subTest(fid=fid):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    _require_finding_id(fid)
                _assert_exc_amount_free(self, ctx.exception, "999")

    def test_run21_p3_22_trailing_plus_breakdown_accept(self) -> None:
        for alias in ("Disney+", "C++", "Café+", "Apple TV +"):
            with self.subTest(alias=alias):
                cites = self._three_cites(alias, amount=Decimal("12.00"))
                summary = render_finding_summary(
                    SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN, cites
                )
                self.assertIn(alias, summary)
                self._monthly(cites, summary=summary)

    def test_run21_p3_1_plus_fitness_breakdown_accept(self) -> None:
        cites = (
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Plus Fitness",
                date="2026-11-03",
                source_relpath=self.source,
            ),
        )
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN, cites
        )
        self.assertIn("Plus Fitness", summary)
        total = Decimal("12.00")
        steps = (
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cites[0]),
                amount=total,
                currency="EUR",
                row_ids=("charge-1",),
            ),
            CalculationStep(
                op="sum",
                label=render_sum_step_label(cites),
                amount=total,
                currency="EUR",
                row_ids=("charge-1",),
            ),
        )
        make_finding(
            finding_id="finding-run21-plus",
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            summary=summary,
            currency="EUR",
            amount=total,
            evidence=cites,
            calculation=CalculationTrace(
                expression=render_finding_expression(cites, amount=total),
                result_amount=total,
                result_currency="EUR",
                steps=steps,
            ),
            labels=(LABEL_OBSERVATION,),
        )

    def test_run21_p3_23_money_figure_overlap_near_linear(self) -> None:
        """P3-23: covered-span overlap in money extraction is O(n log n).

        Deterministic operation-count gate: every money token must probe the
        module-level sorted-overlap helper (so an inlined linear ``any()``
        over ``covered`` that never calls the helper fails ``calls >= figs``),
        and span-element reads must stay O(n log n).
        """
        import math
        import time

        def build(n: int) -> str:
            return " ".join(f"€{i}.00" for i in range(10, 10 + n))

        def count_overlap_reads(text: str) -> tuple[int, int, int]:
            counter = {"calls": 0, "reads": 0}
            orig = _onlywhen_findings._prose_sorted_spans_overlap

            class _CountingSpans:
                __slots__ = ("_spans",)

                def __init__(self, spans):
                    self._spans = spans

                def __len__(self) -> int:
                    return len(self._spans)

                def __bool__(self) -> bool:
                    return bool(self._spans)

                def __getitem__(self, index: int):
                    counter["reads"] += 1
                    return self._spans[index]

                def __iter__(self):
                    for index in range(len(self._spans)):
                        yield self[index]

            def _counting_overlap(start, end, spans):
                counter["calls"] += 1
                return orig(start, end, _CountingSpans(list(spans)))

            _onlywhen_findings._prose_sorted_spans_overlap = _counting_overlap
            try:
                figures, covered = _extract_prose_money_figures(text)
            finally:
                _onlywhen_findings._prose_sorted_spans_overlap = orig
            return len(figures), counter["calls"], counter["reads"]

        figs_s, calls_s, reads_s = count_overlap_reads(build(200))
        t0 = time.perf_counter()
        figs_l, calls_l, reads_l = count_overlap_reads(build(1600))
        t_l = time.perf_counter() - t0
        self.assertEqual(figs_s, 200)
        self.assertEqual(figs_l, 1600)
        # Covered-overlap must go through the helper once per figure (or more).
        # An inlined quadratic ``for c in covered`` that skips the helper
        # yields calls≈0 on euro-only text and fails here.
        self.assertGreaterEqual(
            calls_s,
            figs_s,
            f"money extract must probe sorted overlap per figure: "
            f"calls={calls_s} figs={figs_s}",
        )
        self.assertGreaterEqual(
            calls_l,
            figs_l,
            f"money extract must probe sorted overlap per figure: "
            f"calls={calls_l} figs={figs_l}",
        )
        quadratic = 1600 * 1599 // 2
        self.assertLess(
            reads_l,
            quadratic // 4,
            f"money overlap reads look quadratic: reads={reads_l}",
        )
        # Tight O(n log n) bound: bisect reads ≈ c·n·log2(n), not n²/2.
        log_l = max(1, int(math.log2(figs_l)))
        self.assertLessEqual(
            reads_l,
            figs_l * (log_l + 8) * 3,
            f"money overlap reads exceed O(n log n) budget: reads={reads_l} "
            f"budget={figs_l * (log_l + 8) * 3}",
        )
        nlogn_ratio = (1600 * math.log2(1600)) / (200 * math.log2(200))
        read_ratio = reads_l / max(reads_s, 1)
        self.assertLess(
            read_ratio,
            nlogn_ratio * 3.0,
            f"money overlap scaling too steep: ratio={read_ratio:.2f}",
        )
        self.assertLess(t_l, 5.0, f"n=1600 money extract took {t_l:.3f}s")

    def test_run21_p3a_digit_iso_filler_scan_linear(self) -> None:
        """P3-A: digit→ISO filler windows examine each token once (O(n)).

        Re-scanning the cumulative ``tokens`` list every window made
        ``time(1600)/time(400) ≈ 15``; the incremental check keeps token
        examinations linear in filler count.
        """
        import time

        def count_trailing_iso_exams(n_fillers: int) -> tuple[int, float, bool]:
            fillers = " ".join("x" for _ in range(n_fillers))
            text = f"999 {fillers} USD"
            counter = {"n": 0}
            orig = _onlywhen_findings._alias_token_has_trailing_iso

            def _counting(token: str) -> bool:
                counter["n"] += 1
                return orig(token)

            _onlywhen_findings._alias_token_has_trailing_iso = _counting
            try:
                t0 = time.perf_counter()
                hit = _alias_has_structural_iso_alpha_digit_bridge(text)
                elapsed = time.perf_counter() - t0
            finally:
                _onlywhen_findings._alias_token_has_trailing_iso = orig
            return counter["n"], elapsed, hit

        exams_s, _t_s, hit_s = count_trailing_iso_exams(400)
        exams_l, t_l, hit_l = count_trailing_iso_exams(1600)
        self.assertTrue(hit_s)
        self.assertTrue(hit_l)
        # Each filler token is examined once on the trailing-ISO arm.
        self.assertLessEqual(
            exams_s,
            400 + 8,
            f"n=400 trailing exams unexpectedly high: {exams_s}",
        )
        self.assertLessEqual(
            exams_l,
            1600 + 8,
            f"n=1600 trailing exams unexpectedly high: {exams_l}",
        )
        quadratic = 1600 * 1599 // 2
        self.assertLess(
            exams_l,
            quadratic // 4,
            f"digit→ISO filler exams look quadratic: exams={exams_l}",
        )
        # 4× fillers → ~4× exams (linear); quadratic would be ~16×.
        exam_ratio = exams_l / max(exams_s, 1)
        self.assertLess(
            exam_ratio,
            6.0,
            f"digit→ISO filler exam scaling too steep: "
            f"exams(1600)/exams(400)={exam_ratio:.2f} "
            f"(exams400={exams_s} exams1600={exams_l})",
        )
        self.assertGreater(
            exam_ratio,
            2.5,
            f"unexpectedly flat filler exam work: ratio={exam_ratio:.2f}",
        )
        self.assertLess(
            t_l,
            5.0,
            f"n=1600 digit→ISO filler scan took {t_l:.3f}s",
        )


class OnlyWhenCodexAstraRun27FindingsTests(unittest.TestCase):
    """Codex Astra run27 — close remaining P2/P3 findings on PR #130."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.csv_text = NOVEMBER.read_text(encoding="utf-8")

    def _build(self, alias: str = "Northline Transit", mode: str = "N"):
        text = self.csv_text.replace("Northline Transit", alias)
        charges = analyze_charges_csv_text(text)
        if mode == "U":
            return build_uncertain_merchant_match_finding(
                charges.rows[1:2],
                source_relpath=self.source,
                candidate_alias=alias,
            )
        return build_november_total_finding(charges, source_relpath=self.source)

    def test_run27_p2_1_estimate_summary_derived_from_certainty(self) -> None:
        """P2-1: Observed summary cannot ride on estimate certainty."""
        finding = self._build()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(
                finding,
                certainty=CERTAINTY_ESTIMATE,
                labels=(LABEL_ESTIMATE,),
                title=render_finding_title(
                    TITLE_TEMPLATE_MONTHLY_ESTIMATED, finding.evidence
                ),
                calculation=dataclasses.replace(
                    finding.calculation,
                    steps=finding.calculation.steps[:-1]
                    + (
                        dataclasses.replace(
                            finding.calculation.steps[-1],
                            label=render_sum_step_label(
                                finding.evidence, certainty=CERTAINTY_ESTIMATE
                            ),
                        ),
                    ),
                ),
            )
        self.assertIn("summary", str(ctx.exception).lower())

        estimated = dataclasses.replace(
            finding,
            certainty=CERTAINTY_ESTIMATE,
            labels=(LABEL_ESTIMATE,),
            title=render_finding_title(
                TITLE_TEMPLATE_MONTHLY_ESTIMATED, finding.evidence
            ),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
                finding.evidence,
                certainty=CERTAINTY_ESTIMATE,
            ),
            calculation=dataclasses.replace(
                finding.calculation,
                steps=finding.calculation.steps[:-1]
                + (
                    dataclasses.replace(
                        finding.calculation.steps[-1],
                        label=render_sum_step_label(
                            finding.evidence, certainty=CERTAINTY_ESTIMATE
                        ),
                    ),
                ),
            ),
        )
        payload = serialize_finding(estimated)
        self.assertTrue(payload["summary"].startswith("Estimated "))
        self.assertNotIn("Observed ", payload["summary"])
        roundtrip = finding_from_dict(payload)
        self.assertEqual(roundtrip.certainty, CERTAINTY_ESTIMATE)
        assert_evidence_bound(
            roundtrip,
            evidence_index_from_charge_rows(
                analyze_charges_csv_text(self.csv_text).rows,
                source_relpath=self.source,
            ),
        )
        # Deserialize mismatch: Observed summary + estimate certainty.
        bad = dict(payload)
        bad["summary"] = render_finding_summary(
            SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
            finding.evidence,
            certainty=CERTAINTY_OBSERVED,
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx2:
            finding_from_dict(bad)
        self.assertIn("summary", str(ctx2.exception).lower())

    def test_run27_p3_1_plus_brand_case_insensitive(self) -> None:
        for alias in ("BUDGET PLUS", "premium plus", "Budget Plus", "Premium Plus"):
            with self.subTest(alias=alias):
                finding = self._build(alias, mode="U")
                self.assertIn(alias, finding.title)
                finding_from_dict(serialize_finding(finding))

    def test_run27_p3_2_seven_eleven_gift_card_counts(self) -> None:
        for alias in ("7 Eleven Gift Card", "7-Eleven Gift Card 24"):
            with self.subTest(alias=alias):
                finding = self._build(alias)
                finding_from_dict(serialize_finding(finding))

    def test_run27_p3_3_currency_codes_whole_token_case_consistent(self) -> None:
        for alias in (
            "Citron 24",
            "Saffron 24",
            "Macaron 24",
            "Country 24",
            "TAILLEUR 24",
            "Tailleur 24",
            "tailleur 24",
        ):
            with self.subTest(alias=alias):
                finding = self._build(alias)
                finding_from_dict(serialize_finding(finding))
        for refuse in ("SHOPEUR 12", "paidusd999", "xEUR 30"):
            with self.subTest(refuse=refuse):
                with self.assertRaises(OnlyWhenFindingError):
                    EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("12.00"),
                        currency="EUR",
                        merchant_alias=refuse,
                        date="2026-11-03",
                        source_relpath=self.source,
                    )

    def test_run27_p3_4_save_mart_pharmacy_supermarkets(self) -> None:
        for alias in (
            "Save Mart Pharmacy 24",
            "Save Mart Supermarkets 24",
            "Save Mart 24",
        ):
            with self.subTest(alias=alias):
                finding = self._build(alias)
                finding_from_dict(serialize_finding(finding))

    def test_run27_p3_5_honorific_allcaps_and_store_number(self) -> None:
        for alias in (
            "DR. PEPPER",
            "ST. LOUIS",
            "Dr. Pepper 24",
            "St. Louis 24",
            "Dr. Pepper",
            "St. Louis",
        ):
            with self.subTest(alias=alias):
                finding = self._build(alias)
                finding_from_dict(serialize_finding(finding))

    def test_run27_p3_6_unicode_tokenizer_marche(self) -> None:
        finding = self._build("Marché 24")
        finding_from_dict(serialize_finding(finding))
        tokens = _onlywhen_findings._prose_letter_tokens("Marché")
        self.assertEqual([tok for tok, _s, _e in tokens], ["marché"])

    def test_run27_p3_7_twenty_four_seven_brand_slash(self) -> None:
        for alias in ("24/7 Fitness", "Cafe 24/7"):
            with self.subTest(alias=alias):
                finding = self._build(alias)
                finding_from_dict(serialize_finding(finding))

    def test_run27_p3_8_hours_ampm_and_glued(self) -> None:
        for alias in (
            "open from 9am to 5pm",
            "open from 9 am to 5 pm",
            "opening hours from9to5",
            "hours from 9am to 5pm",
        ):
            with self.subTest(alias=alias):
                finding = self._build(alias)
                finding_from_dict(serialize_finding(finding))

    def test_run27_p3_9_mon_fri_hours_schedule(self) -> None:
        for alias in (
            "mon-fri: hours from 9 to 5",
            "mon fri: hours from 9 to 5",
            "Mon-Fri: hours from 9 to 5",
        ):
            with self.subTest(alias=alias):
                finding = self._build(alias)
                finding_from_dict(serialize_finding(finding))

    def test_run27_p3_10_price_change_date_span_near_linear(self) -> None:
        """P3-10: date-span membership for from-amounts is O(n), not n(n+1)/2."""
        import math

        def count_membership_reads(n: int) -> int:
            text = ("from 1/1/26 " * n).strip()
            counter = {"reads": 0}
            orig = _onlywhen_findings._merchant_amount_in_date_span

            class _CountingSpans:
                __slots__ = ("_spans",)

                def __init__(self, spans):
                    self._spans = list(spans)

                def __len__(self) -> int:
                    return len(self._spans)

                def __bool__(self) -> bool:
                    return bool(self._spans)

                def __getitem__(self, index: int):
                    counter["reads"] += 1
                    return self._spans[index]

            def _counting(start, end, date_spans):
                return orig(start, end, _CountingSpans(date_spans))

            _onlywhen_findings._merchant_amount_in_date_span = _counting
            try:
                _merchant_span_has_price_change_surface(text)
            finally:
                _onlywhen_findings._merchant_amount_in_date_span = orig
            return counter["reads"]

        reads_s = count_membership_reads(40)
        reads_l = count_membership_reads(160)
        quadratic = 160 * 161 // 2
        self.assertLess(
            reads_l,
            quadratic // 4,
            f"date-span membership looks quadratic: reads={reads_l}",
        )
        # 4× dates → near-linear bisect reads, not 16×.
        ratio = reads_l / max(reads_s, 1)
        self.assertLess(
            ratio,
            8.0,
            f"date-span membership scaling too steep: ratio={ratio:.2f}",
        )
        self.assertGreater(reads_l, 0)
        # Bisect budget: reads grow slower than n log n × constant.
        self.assertLess(
            reads_l,
            160 * (max(1, int(math.log2(160))) + 8),
            f"date-span membership exceeds O(n log n) budget: reads={reads_l}",
        )

    def test_run27_p3_11_unified_operands_near_linear(self) -> None:
        """P3-11: covered-span overlap in operand collection is O(n log n)."""
        import math

        def count_overlap_calls(n: int) -> tuple[int, int]:
            text = " ".join(f"€{i}.00" for i in range(10, 10 + n)) + " x 42"
            counter = {"calls": 0}
            orig = _onlywhen_findings._prose_sorted_spans_overlap

            def _counting(start, end, spans):
                counter["calls"] += 1
                return orig(start, end, spans)

            figures, covered = _extract_prose_money_figures(text)
            _onlywhen_findings._prose_sorted_spans_overlap = _counting
            try:
                _collect_unified_equation_operands(
                    text, figures=figures, covered=covered
                )
            finally:
                _onlywhen_findings._prose_sorted_spans_overlap = orig
            return counter["calls"], len(figures)

        calls_s, figs_s = count_overlap_calls(32)
        calls_l, figs_l = count_overlap_calls(256)
        self.assertEqual(figs_s, 32)
        self.assertEqual(figs_l, 256)
        # Old linear ``any()`` did n(n-1)/2 comparisons at 32 citations (561).
        quadratic = 256 * 255 // 2
        self.assertLess(
            calls_l,
            quadratic // 4,
            f"operand overlap calls look quadratic: calls={calls_l}",
        )
        ratio = calls_l / max(calls_s, 1)
        nlogn_ratio = (256 * math.log2(256)) / (32 * math.log2(32))
        self.assertLess(
            ratio,
            nlogn_ratio * 4.0,
            f"operand overlap scaling too steep: ratio={ratio:.2f}",
        )


class OnlyWhenRun27P2FailOpenRegressionTests(unittest.TestCase):
    """P2 fail-open regressions on run27 Plus / Save / 24/7 carve-outs."""

    def setUp(self) -> None:
        self.source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        self.csv_text = NOVEMBER.read_text(encoding="utf-8")

    def _build(self, alias: str = "Northline Transit", mode: str = "N"):
        text = self.csv_text.replace("Northline Transit", alias)
        charges = analyze_charges_csv_text(text)
        if mode == "U":
            return build_uncertain_merchant_match_finding(
                charges.rows[1:2],
                source_relpath=self.source,
                candidate_alias=alias,
            )
        return build_november_total_finding(charges, source_relpath=self.source)

    def test_p2_a_financial_head_next_to_plus_minus_less_refuses(self) -> None:
        """P2-A: financial/billing head next to plus/minus/less refuses."""
        for alias in ("charges plus", "fees minus", "total plus"):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError):
                    self._build(alias, mode="U")
        for alias in ("BUDGET PLUS", "premium plus"):
            with self.subTest(accept=alias):
                finding = self._build(alias, mode="U")
                self.assertIn(alias, finding.title)
                finding_from_dict(serialize_finding(finding))

    def test_p2_b_save_mart_trailing_billing_tokens_refuse(self) -> None:
        """P2-B: Save + particle still refuses trailing billing/claim tokens."""
        for alias in ("Save Mart Overcharge 24", "Save Mart Premium 24"):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError):
                    self._build(alias)
        for alias in ("Save Mart Pharmacy 24", "Save Mart Supermarkets 24"):
            with self.subTest(accept=alias):
                finding = self._build(alias)
                finding_from_dict(serialize_finding(finding))

    def test_p2_c_brand_slash_mask_only_literal_24_7(self) -> None:
        """P2-C: only whole-token 24/7 is masked; other digit/digit pairs refuse."""
        for alias in ("12/7 Fitness", "24/3 Gym"):
            with self.subTest(refuse=alias):
                with self.assertRaises(OnlyWhenFindingError):
                    self._build(alias)
        for alias in ("24/7 Fitness", "Cafe 24/7"):
            with self.subTest(accept=alias):
                finding = self._build(alias)
                finding_from_dict(serialize_finding(finding))


class OnlyWhenFindingCoverageRegressionTests(unittest.TestCase):
    def test_protected_mode_still_refuses_without_docker_proofs(self) -> None:
        findings_from_fixture_pack(ROOT)
        status = evaluate_coverage_status(
            data_scope=STATUS_UNSUPPORTED,
            runtime_isolation=STATUS_UNSUPPORTED,
            tool_routing=STATUS_UNSUPPORTED,
            egress_policy=STATUS_UNSUPPORTED,
            approval_channel=STATUS_UNSUPPORTED,
            details={"runtime_isolation": DOCKER_PROOFS_OUTSTANDING_DETAIL},
        )
        self.assertFalse(status.protected_session_badge)
        self.assertNotEqual(status.mode, MODE_PROTECTED)


if __name__ == "__main__":
    unittest.main()
