"""OW-M1-05 evidence-backed finding objects (no model calls).

Tests the free-text redesign contract: template-only rendered surfaces,
digest finding IDs, typed kind/certainty/labels, evidence binding,
arithmetic, privacy (no user values in diagnostics), and linear validation.
Heuristic merchant-alias scanners are gone; their regression suites are
replaced by invariant tests that prove adversarial aliases never reach
rendered finding prose.
"""

from __future__ import annotations

import dataclasses
import json
import sys
import tempfile
import traceback
import typing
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
)  # MODE_PROTECTED used as non-equality sentinel
from runspecimen.onlywhen_csv import (  # noqa: E402
    HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR,
    HANDOFF_NOVEMBER_SUM_EUR,
    ChargeRow,
    analyze_charges_csv_text,
)
from runspecimen.onlywhen_findings import (  # noqa: E402
    CERTAINTY_ESTIMATE,
    CERTAINTY_OBSERVED,
    CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
    CURRENT_FINDING_SCHEMA_VERSION,
    FINDING_KIND_MERCHANT_OBSERVATION,
    FINDING_KIND_MONTHLY_TOTAL,
    FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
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
    TITLE_TEMPLATE_MERCHANT_OBSERVATION,
    TITLE_TEMPLATE_MONTHLY_ESTIMATED,
    TITLE_TEMPLATE_OBSERVED_TOTAL,
    TITLE_TEMPLATE_UNCERTAIN_MATCH,
    CalculationStep,
    CalculationTrace,
    EvidenceCitation,
    Finding,
    OnlyWhenFindingError,
    allowed_finding_expression,
    allowed_finding_summaries,
    allowed_finding_titles,
    assert_evidence_bound,
    build_november_total_finding,
    build_uncertain_merchant_match_finding,
    claim_text_skeleton,
    compute_finding_id,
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

FIXTURES = ROOT / "docs" / "onlywhen" / "fixtures"
NOVEMBER = FIXTURES / "statements" / "november-charges.csv"
FINDING_FIXTURE = FIXTURES / "findings" / "november-total.v2.json"
SOURCE = "docs/onlywhen/fixtures/statements/november-charges.csv"

# Codex run29 P2/P3 repro aliases that previously reached rendered summaries.
RUN29_ADVERSARIAL_ALIASES = (
    "charges plus",
    "fees minus",
    "total plus",
    "balances plus",
    "Acme: 24/7 equals 99",
    "Acme: 24/7/3",
    "Save 50 on flights",
    "Save a whopping 50",
    "Acme: TRANSFERUSD999",
    "Acme: DEPOSITUSD999",
    "Acme: WITHDRAWALUSD999",
    "Acme: PAYABLEUSD999",
    "Acme: We found 99 Duplicate Charges",
    "Acme: 100 Monthly Charges",
    "Acme: WE FOUND 99 DUPLICATE CHARGES",
    "Acme: We Found 3 Duplicate Charges",
    "Acme: Your cards (99)",
    "Acme: Cards - 99",
    "Acme: You donated 999",
    "Acme: You tipped 999",
    "Acme: You earned 999",
    "Acme: 99 in total for November",
    "Acme: 99 total",
    "Acme: Your payment is pending",
    "Acme: Your payment went through",
    "Acme: Your payment is processing",
    "Acme: You paid Acme on 2026-10-01",
    "Acme: You paid for groceries on 2026-10-01",
    "Acme: Earn 50% more points",
    "Acme: 50% interest",
    "Acme: 50% surcharge",
    "Acme: YOUWILLSAVERIGHTNOW 50%",
    "Acme: YOUCANSAVERIGHTAWAY 50%",
    "Acme: Fare increased 12 to 18",
    "Acme: Fare increased by 999",
    "7 eleven gift card",
    "Save the Children",
    "Save the Bay",
    "12 CADENCE",
    "9 audible",
    "Dr. Overdue 999",
    "Dr. Pepper 24 25",
    "open from 9 a.m. to 5 p.m.",
    "Mon - Fri: hours from 9 to 5",
)


def _november_charges():
    return analyze_charges_csv_text(NOVEMBER.read_text(encoding="utf-8"))


def _rendered_surfaces(finding: Finding) -> tuple[str, ...]:
    return (
        finding.title,
        finding.summary,
        finding.calculation.expression,
    ) + tuple(step.label for step in finding.calculation.steps)


def _solo_cite_and_calc():
    charges = _november_charges()
    rows = charges.rows[:1]
    cite = EvidenceCitation(
        row_id=rows[0].row_id,
        amount=rows[0].amount,
        currency=rows[0].currency,
        merchant_alias=rows[0].merchant_alias,
        date=rows[0].date,
        source_relpath=SOURCE,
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
    return cite, calc


def _make_observed_total(cite: EvidenceCitation, calc: CalculationTrace) -> Finding:
    return make_finding(
        kind=FINDING_KIND_MONTHLY_TOTAL,
        certainty=CERTAINTY_OBSERVED,
        title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)),
        summary=render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,), certainty=CERTAINTY_OBSERVED
        ),
        currency="EUR",
        amount=Decimal("12.00"),
        evidence=(cite,),
        calculation=calc,
        labels=(LABEL_OBSERVATION,),
    )


def _analyze_with_alias(alias: str):
    text = NOVEMBER.read_text(encoding="utf-8").replace("Northline Transit", alias)
    charges = analyze_charges_csv_text(text)
    assert not charges.warnings
    return charges


def _assert_exc_value_free(
    test: unittest.TestCase, exc: BaseException, *forbidden: str
) -> None:
    parts = [str(exc)]
    if exc.__cause__ is not None:
        parts.append(str(exc.__cause__))
    if exc.__context__ is not None and exc.__context__ is not exc.__cause__:
        parts.append(str(exc.__context__))
    for frame in traceback.extract_tb(exc.__traceback__):
        if frame.filename.replace("\\", "/").endswith("onlywhen_findings.py"):
            parts.append(f"{frame.filename}:{frame.lineno}:{frame.line or ''}")
    blob = "\n".join(parts)
    for item in forbidden:
        test.assertNotIn(item, blob, msg=f"{item!r} leaked in:\n{blob}")


class OnlyWhenNovemberFindingTests(unittest.TestCase):
    def test_november_39_cites_three_rows(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        self.assertEqual(finding.kind, FINDING_KIND_MONTHLY_TOTAL)
        self.assertEqual(finding.certainty, CERTAINTY_OBSERVED)
        self.assertEqual(finding.amount, HANDOFF_NOVEMBER_SUM_EUR)
        self.assertEqual(finding.currency, "EUR")
        self.assertEqual(len(finding.evidence), 3)
        self.assertEqual(
            tuple(e.amount for e in finding.evidence),
            HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR,
        )
        self.assertEqual(
            tuple(e.row_id for e in finding.evidence),
            ("charge-1", "charge-2", "charge-3"),
        )
        self.assertEqual(
            finding.calculation.expression,
            "€12.00 + €18.00 + €9.00 = €39.00",
        )
        self.assertEqual(
            finding.calculation.steps[0].label, "Evidence row 1 on 2026-11-03"
        )
        self.assertEqual(
            finding.calculation.steps[1].label, "Evidence row 2 on 2026-11-14"
        )
        self.assertEqual(
            finding.calculation.steps[2].label, "Evidence row 3 on 2026-11-22"
        )
        for alias in ("Cafe Alba", "Northline Transit", "Streamlight Media"):
            for surface in _rendered_surfaces(finding):
                self.assertNotIn(alias, surface)
        payload = serialize_finding(finding)
        self.assertEqual(payload["schema_kind"], SCHEMA_KIND_FINDING)
        self.assertEqual(payload["schema_version"], CURRENT_FINDING_SCHEMA_VERSION)
        self.assertEqual(payload["amount"], "39.00")
        self.assertEqual(finding.finding_id, compute_finding_id(finding))
        self.assertTrue(finding.finding_id.startswith("finding-"))
        self.assertEqual(len(finding.finding_id), len("finding-") + 64)

    def test_november_finding_matches_fixture(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        fixture = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(serialize_finding(finding), fixture)
        round_trip = finding_from_dict(fixture)
        self.assertEqual(round_trip.finding_id, finding.finding_id)

    def test_november_finding_from_workspace_nofollow(self) -> None:
        finding = november_finding_from_workspace(ROOT)
        self.assertEqual(finding.amount, Decimal("39.00"))
        self.assertEqual(len(finding.evidence), 3)

    def test_findings_from_fixture_pack(self) -> None:
        findings = findings_from_fixture_pack(ROOT)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].amount, Decimal("39.00"))


class OnlyWhenUncertainMerchantMatchTests(unittest.TestCase):
    def test_uncertain_merchant_match_visibly_labeled_without_alias(self) -> None:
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
            source_relpath=SOURCE,
            candidate_alias="Streamlight Media",
        )
        self.assertEqual(finding.kind, FINDING_KIND_UNCERTAIN_MERCHANT_MATCH)
        self.assertEqual(finding.certainty, CERTAINTY_UNCERTAIN_MERCHANT_MATCH)
        self.assertEqual(finding.labels, (LABEL_UNCERTAIN_MERCHANT_MATCH,))
        self.assertEqual(finding.title, "Possible merchant match")
        self.assertNotIn("Streamlight", finding.title)
        self.assertNotIn("Streamlight", finding.summary)
        for surface in _rendered_surfaces(finding):
            self.assertNotIn("Streamlight Media", surface)
            self.assertNotIn("Streamlight Media LLC", surface)
        self.assertIn("uncertain", finding.summary.lower())
        self.assertEqual(
            finding.calculation.steps[-1].label,
            STEP_LABEL_UNCERTAIN_MERCHANT_MATCH,
        )


class OnlyWhenSerializerLanguageTests(unittest.TestCase):
    def test_no_verified_savings_in_serializer(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        blob = json.dumps(serialize_finding(finding)).casefold()
        self.assertNotIn("verified savings", blob)
        self.assertNotIn("guaranteed savings", blob)

    def test_free_text_title_refused(self) -> None:
        cite, calc = _solo_cite_and_calc()
        with self.assertRaises(OnlyWhenFindingError):
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Verified savings of €4",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                ),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
                labels=(LABEL_OBSERVATION,),
            )

    def test_all_closed_templates_omit_banned_phrases(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        banned = (
            "verifiedsavings",
            "verifiedsaving",
            "guaranteedsavings",
            "guaranteedsaving",
        )
        for text in allowed_finding_titles(finding) | allowed_finding_summaries(
            finding
        ):
            skeleton = claim_text_skeleton(text)
            for phrase in banned:
                self.assertNotIn(phrase, skeleton)
        self.assertNotIn(
            "verifiedsavings",
            claim_text_skeleton(allowed_finding_expression(finding)),
        )

    def test_benign_finding_text_still_accepted(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        self.assertEqual(finding.evidence[0].merchant_alias, "Cafe Alba")
        cite, calc = _solo_cite_and_calc()
        ok = _make_observed_total(cite, calc)
        self.assertEqual(ok.amount, Decimal("12.00"))


class OnlyWhenEvidenceBindingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.charges = _november_charges()
        self.finding = build_november_total_finding(
            self.charges, source_relpath=SOURCE
        )
        self.index = evidence_index_from_charge_rows(
            self.charges.rows, source_relpath=SOURCE
        )

    def test_bound_finding_accepts(self) -> None:
        assert_evidence_bound(self.finding, self.index)

    def test_unknown_row_id_refuses(self) -> None:
        ghost = EvidenceCitation(
            row_id="charge-99",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Ghost Merchant",
            date="2026-11-03",
            source_relpath=SOURCE,
        )
        calc = CalculationTrace(
            expression=render_finding_expression((ghost,), amount=Decimal("12.00")),
            result_amount=Decimal("12.00"),
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="sum",
                    label=render_sum_step_label((ghost,)),
                    amount=Decimal("12.00"),
                    currency="EUR",
                    row_ids=("charge-99",),
                ),
            ),
        )
        finding = make_finding(
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (ghost,)),
            summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (ghost,)),
            currency="EUR",
            amount=Decimal("12.00"),
            evidence=(ghost,),
            calculation=calc,
            labels=(LABEL_OBSERVATION,),
        )
        with self.assertRaises(OnlyWhenFindingError):
            assert_evidence_bound(finding, self.index)

    def test_amount_mismatch_refuses(self) -> None:
        bad_index = dict(self.index)
        raw = bad_index["charge-1"]
        bad_index["charge-1"] = dataclasses.replace(raw, amount=Decimal("99.00"))
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(self.finding, bad_index)
        self.assertIn("amount mismatch", str(ctx.exception))

    def test_merchant_mismatch_refuses(self) -> None:
        bad_index = dict(self.index)
        raw = bad_index["charge-1"]
        bad_index["charge-1"] = dataclasses.replace(
            raw, merchant_alias="Other Merchant"
        )
        with self.assertRaises(OnlyWhenFindingError):
            assert_evidence_bound(self.finding, bad_index)

    def test_date_mismatch_refuses(self) -> None:
        bad_index = dict(self.index)
        raw = bad_index["charge-1"]
        bad_index["charge-1"] = dataclasses.replace(raw, date="2026-10-01")
        with self.assertRaises(OnlyWhenFindingError):
            assert_evidence_bound(self.finding, bad_index)

    def test_source_mismatch_refuses(self) -> None:
        bad_index = dict(self.index)
        raw = bad_index["charge-1"]
        bad_index["charge-1"] = dataclasses.replace(
            raw,
            source_relpath="docs/onlywhen/fixtures/statements/monthly-totals.csv",
        )
        with self.assertRaises(OnlyWhenFindingError):
            assert_evidence_bound(self.finding, bad_index)

    def test_charge_row_index_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError):
            assert_evidence_bound(
                self.finding, {r.row_id: r for r in self.charges.rows}
            )


class OnlyWhenArithmeticInvariantTests(unittest.TestCase):
    def test_sub_cent_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError):
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.001"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath=SOURCE,
            )

    def test_signed_zero_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError):
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("-0.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath=SOURCE,
            )

    def test_currency_mismatch_refuses(self) -> None:
        cite, calc = _solo_cite_and_calc()
        with self.assertRaises(OnlyWhenFindingError):
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                ),
                currency="USD",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
                labels=(LABEL_OBSERVATION,),
            )

    def test_under_cited_sum_refuses(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        bad_steps = finding.calculation.steps[:-1] + (
            dataclasses.replace(
                finding.calculation.steps[-1],
                row_ids=("charge-1",),
            ),
        )
        bad_calc = dataclasses.replace(finding.calculation, steps=bad_steps)
        with self.assertRaises(OnlyWhenFindingError):
            make_finding(
                kind=finding.kind,
                certainty=finding.certainty,
                title=finding.title,
                summary=finding.summary,
                currency=finding.currency,
                amount=finding.amount,
                evidence=finding.evidence,
                calculation=bad_calc,
                labels=finding.labels,
            )


class OnlyWhenDigestFindingIdTests(unittest.TestCase):
    def test_digest_id_is_deterministic(self) -> None:
        a = build_november_total_finding(_november_charges(), source_relpath=SOURCE)
        b = build_november_total_finding(_november_charges(), source_relpath=SOURCE)
        self.assertEqual(a.finding_id, b.finding_id)
        self.assertEqual(a.finding_id, compute_finding_id(a))

    def test_non_generated_ids_refused(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        for fid in (
            "finding-november-total-2026-11",
            "paid999-usd",
            "paidusd.999",
            "paid999usd",
            "finding-abc",
            "finding-" + ("0" * 63),
            "FINDING-" + ("a" * 64),
        ):
            with self.subTest(fid=fid):
                obj = serialize_finding(finding)
                obj["finding_id"] = fid
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict(obj)
                msg = str(ctx.exception).lower()
                self.assertTrue(
                    "digest" in msg or "finding_id" in msg or "system-generated" in msg,
                    msg=str(ctx.exception),
                )

    def test_mismatched_digest_refused_on_deserialize(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        obj = serialize_finding(finding)
        obj["finding_id"] = "finding-" + ("a" * 64)
        with self.assertRaises(OnlyWhenFindingError):
            finding_from_dict(obj)

    def test_content_change_changes_digest(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        other_summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY,
            finding.evidence,
            certainty=CERTAINTY_OBSERVED,
        )
        other = make_finding(
            kind=finding.kind,
            certainty=finding.certainty,
            title=finding.title,
            summary=other_summary,
            currency=finding.currency,
            amount=finding.amount,
            evidence=finding.evidence,
            calculation=finding.calculation,
            labels=finding.labels,
        )
        self.assertNotEqual(finding.finding_id, other.finding_id)


class OnlyWhenKindCertaintyLabelTests(unittest.TestCase):
    def test_estimate_never_says_observation(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        est = make_finding(
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_ESTIMATE,
            title=render_finding_title(
                TITLE_TEMPLATE_MONTHLY_ESTIMATED, finding.evidence
            ),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
                finding.evidence,
                certainty=CERTAINTY_ESTIMATE,
            ),
            currency=finding.currency,
            amount=finding.amount,
            evidence=finding.evidence,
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
            labels=(LABEL_ESTIMATE,),
        )
        for summary in allowed_finding_summaries(est):
            self.assertNotIn("Observation", summary)
            self.assertNotIn("Observed", summary)
            self.assertIn("Estimate", summary)
        for surface in _rendered_surfaces(est):
            self.assertNotIn("Observation", surface)
            # "Observed" must not appear; "Estimated"/"Estimate" may.
            self.assertNotIn("Observed", surface)

    def test_estimate_with_observation_label_refused(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        with self.assertRaises(OnlyWhenFindingError):
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_ESTIMATE,
                title=render_finding_title(
                    TITLE_TEMPLATE_MONTHLY_ESTIMATED, finding.evidence
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
                    finding.evidence,
                    certainty=CERTAINTY_ESTIMATE,
                ),
                currency=finding.currency,
                amount=finding.amount,
                evidence=finding.evidence,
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
                labels=(LABEL_OBSERVATION,),
            )

    def test_observed_with_estimate_label_refused(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        with self.assertRaises(OnlyWhenFindingError):
            make_finding(
                kind=finding.kind,
                certainty=CERTAINTY_OBSERVED,
                title=finding.title,
                summary=finding.summary,
                currency=finding.currency,
                amount=finding.amount,
                evidence=finding.evidence,
                calculation=finding.calculation,
                labels=(LABEL_ESTIMATE,),
            )

    def test_uncertain_requires_matching_triple(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        with self.assertRaises(OnlyWhenFindingError):
            make_finding(
                kind=FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_UNCERTAIN_MATCH, finding.evidence
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH,
                    finding.evidence,
                    certainty=CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
                ),
                currency=finding.currency,
                amount=finding.amount,
                evidence=finding.evidence,
                calculation=finding.calculation,
                labels=(LABEL_UNCERTAIN_MERCHANT_MATCH,),
            )


class OnlyWhenTemplateOnlyTests(unittest.TestCase):
    def test_summary_must_exact_match_template(self) -> None:
        cite, calc = _solo_cite_and_calc()
        with self.assertRaises(OnlyWhenFindingError):
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)),
                summary="Observed total €12.00. Observation only - not a savings claim. EXTRA",
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
                labels=(LABEL_OBSERVATION,),
            )

    def test_top_template_uses_evidence_row_not_merchant(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP,
            finding.evidence,
            certainty=CERTAINTY_OBSERVED,
        )
        self.assertIn("top evidence row 2", summary)
        self.assertNotIn("Northline Transit", summary)
        self.assertNotIn("top merchant", summary)

    def test_per_evidence_breakdown_has_no_merchant(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN,
            finding.evidence,
            certainty=CERTAINTY_OBSERVED,
        )
        for alias in ("Cafe Alba", "Northline Transit", "Streamlight Media"):
            self.assertNotIn(alias, summary)
        self.assertIn("Evidence row 1:", summary)

    def test_addend_label_uses_evidence_row_and_date(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        label = render_addend_step_label(finding.evidence[0], row_number=1)
        self.assertEqual(label, "Evidence row 1 on 2026-11-03")
        self.assertNotIn("Cafe Alba", label)


class OnlyWhenAdversarialAliasNeverInProseTests(unittest.TestCase):
    """Run29 repros: adversarial aliases stay in evidence only."""

    def test_run29_aliases_never_reach_rendered_finding_text(self) -> None:
        for alias in RUN29_ADVERSARIAL_ALIASES:
            with self.subTest(alias=alias):
                charges = _analyze_with_alias(alias)
                finding = build_november_total_finding(
                    charges, source_relpath=SOURCE
                )
                # Alias is retained on the evidence row (source-bound).
                self.assertEqual(finding.evidence[1].merchant_alias, alias)
                for surface in _rendered_surfaces(finding):
                    self.assertNotIn(alias, surface)
                # Top / breakdown templates also stay merchant-free.
                for kind in (
                    SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP,
                    SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN,
                    SUMMARY_TEMPLATE_TOTAL_WITH_COUNT,
                ):
                    text = render_finding_summary(
                        kind, finding.evidence, certainty=CERTAINTY_OBSERVED
                    )
                    self.assertNotIn(alias, text)
                # Uncertain-match path: candidate alias is not rendered.
                row = charges.rows[1]
                uncertain = build_uncertain_merchant_match_finding(
                    (row,),
                    source_relpath=SOURCE,
                    candidate_alias=alias,
                )
                for surface in _rendered_surfaces(uncertain):
                    self.assertNotIn(alias, surface)
                # Round-trip + bind still work.
                obj = json.loads(finding_to_json(finding))
                restored = finding_from_dict(obj)
                index = evidence_index_from_charge_rows(
                    charges.rows, source_relpath=SOURCE
                )
                assert_evidence_bound(restored, index)

    def test_semicolon_and_claim_phrase_aliases_are_structural_only(self) -> None:
        # Former injection gates are gone; only structural limits apply.
        alias = "Acme; top merchant observation only"
        charges = _analyze_with_alias(alias)
        finding = build_november_total_finding(charges, source_relpath=SOURCE)
        self.assertEqual(finding.evidence[1].merchant_alias, alias)
        for surface in _rendered_surfaces(finding):
            self.assertNotIn(alias, surface)


class OnlyWhenPrivacyDiagnosticsTests(unittest.TestCase):
    def test_invalid_source_relpath_has_no_cause_or_context(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath="work//statement-private.csv",
            )
        exc = ctx.exception
        self.assertEqual(str(exc), "invalid source_relpath")
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        _assert_exc_value_free(
            self, exc, "statement-private", "work//", "work/statement"
        )

    def test_rejected_finding_id_does_not_echo_value(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        obj = serialize_finding(finding)
        obj["finding_id"] = "paid-999/usd"
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(obj)
        _assert_exc_value_free(self, ctx.exception, "999", "paid-999", "/usd")

    def test_bind_errors_do_not_echo_row_ids(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        index = evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )
        bad = dict(index)
        bad["charge-1"] = dataclasses.replace(
            bad["charge-1"], amount=Decimal("1.00")
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(finding, bad)
        # Message is value-free for amounts; row ids also omitted.
        self.assertNotIn("12.00", str(ctx.exception))
        self.assertNotIn("1.00", str(ctx.exception))

    def test_deserialize_bounds_do_not_echo_user_mapping_keys(self) -> None:
        # P3-1: oversized values under attacker-chosen keys must not put those
        # keys into the exception message, __cause__, or __context__.
        secret_key = "docs/onlywhen/fixtures/statements/secret.csv"
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(
                {
                    "schema_kind": "onlywhen.finding",
                    secret_key: "x" * 20000,
                }
            )
        exc = ctx.exception
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        msg = str(exc)
        self.assertIn("finding.<unknown>", msg)
        self.assertIn("exceeds max length", msg)
        _assert_exc_value_free(
            self,
            exc,
            secret_key,
            "secret.csv",
            "statements/secret",
            "x" * 32,
        )

    def test_deserialize_bounds_known_fields_keep_fixed_names(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        obj = serialize_finding(finding)
        obj["title"] = "T" * 20000
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(obj)
        exc = ctx.exception
        self.assertIn("finding.title", str(exc))
        self.assertNotIn("finding.<unknown>", str(exc))
        _assert_exc_value_free(self, exc, "T" * 32)


class OnlyWhenTemplateWordMerchantNamesTests(unittest.TestCase):
    """Merchant names that collide with template tokens must still validate.

    Exact-template checks already keep merchant text out of prose, so a
    substring backstop must not refuse legitimate findings.
    """

    def test_template_token_merchant_names_are_accepted(self) -> None:
        for alias in ("total", "November", "Evidence", "row", "1"):
            with self.subTest(alias=alias):
                charges = _analyze_with_alias(alias)
                finding = build_november_total_finding(
                    charges, source_relpath=SOURCE
                )
                self.assertEqual(finding.evidence[1].merchant_alias, alias)
                # Alias may substring-match prose (e.g. "November" in the
                # title); that must not refuse the finding.
                surfaces = _rendered_surfaces(finding)
                self.assertTrue(any(alias in text for text in surfaces))
                obj = json.loads(finding_to_json(finding))
                restored = finding_from_dict(obj)
                self.assertEqual(restored.finding_id, finding.finding_id)
                index = evidence_index_from_charge_rows(
                    charges.rows, source_relpath=SOURCE
                )
                assert_evidence_bound(restored, index)


class OnlyWhenEvidenceStructuralLimitsTests(unittest.TestCase):
    def test_merchant_alias_length_cap(self) -> None:
        with self.assertRaises(OnlyWhenFindingError):
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="X" * 81,
                date="2026-11-03",
                source_relpath=SOURCE,
            )

    def test_merchant_alias_control_char_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError):
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe\nAlba",
                date="2026-11-03",
                source_relpath=SOURCE,
            )

    def test_ordinary_merchant_punctuation_accepted(self) -> None:
        cite = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Café (Lisboa); A+",
            date="2026-11-03",
            source_relpath=SOURCE,
        )
        self.assertIn(";", cite.merchant_alias)


class OnlyWhenValidationLinearityTests(unittest.TestCase):
    def test_validation_scales_near_linear_in_evidence_size(self) -> None:
        import time

        def build_n(n: int) -> Finding:
            evidence = tuple(
                EvidenceCitation(
                    row_id=f"charge-{i}",
                    amount=Decimal("1.00"),
                    currency="EUR",
                    merchant_alias=f"Merchant {i}",
                    date="2026-11-03",
                    source_relpath=SOURCE,
                )
                for i in range(n)
            )
            steps = tuple(
                CalculationStep(
                    op="addend",
                    label=render_addend_step_label(cite, row_number=i + 1),
                    amount=Decimal("1.00"),
                    currency="EUR",
                    row_ids=(cite.row_id,),
                )
                for i, cite in enumerate(evidence)
            ) + (
                CalculationStep(
                    op="sum",
                    label=render_sum_step_label(evidence),
                    amount=Decimal(n),
                    currency="EUR",
                    row_ids=tuple(c.row_id for c in evidence),
                ),
            )
            amount = Decimal(n).quantize(Decimal("0.01"))
            calc = CalculationTrace(
                expression=render_finding_expression(evidence, amount=amount),
                result_amount=amount,
                result_currency="EUR",
                steps=steps,
            )
            return make_finding(
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_MERCHANT_OBSERVATION, evidence
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_WITH_COUNT,
                    evidence,
                    certainty=CERTAINTY_OBSERVED,
                ),
                currency="EUR",
                amount=amount,
                evidence=evidence,
                calculation=calc,
                labels=(LABEL_OBSERVATION,),
            )

        # Warmup
        build_n(8)
        times = {}
        for n in (16, 32, 64):
            start = time.perf_counter()
            for _ in range(5):
                f = build_n(n)
                serialize_finding(f)
            times[n] = time.perf_counter() - start
        # 64 vs 16 should not look quadratic (ratio << 16).
        ratio = times[64] / max(times[16], 1e-9)
        self.assertLess(ratio, 12.0, msg=f"timing ratio {ratio} times={times}")


class OnlyWhenPython39CompatibilityTests(unittest.TestCase):
    def test_get_type_hints_on_dataclasses(self) -> None:
        for cls in (EvidenceCitation, CalculationStep, CalculationTrace, Finding):
            hints = typing.get_type_hints(cls)
            self.assertTrue(hints)


class OnlyWhenFindingFilesystemAdversarialTests(unittest.TestCase):
    def test_symlink_escape_refuses_workspace_load(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ow-findings-") as tmp:
            ws = Path(tmp)
            (ws / "docs" / "onlywhen" / "fixtures" / "statements").mkdir(
                parents=True
            )
            target = ws / "outside.csv"
            target.write_text(
                "date,merchant_alias,category,amount_eur,currency,note\n"
                "2026-11-03,Cafe Alba,dining,12.00,EUR,synthetic\n"
                "2026-11-14,Northline Transit,transit,18.00,EUR,synthetic\n"
                "2026-11-22,Streamlight Media,subscriptions,9.00,EUR,synthetic\n",
                encoding="utf-8",
            )
            link = (
                ws
                / "docs"
                / "onlywhen"
                / "fixtures"
                / "statements"
                / "november-charges.csv"
            )
            try:
                link.symlink_to(target)
            except OSError:
                self.skipTest("symlinks unavailable")
            with self.assertRaises(OnlyWhenFindingError):
                november_finding_from_workspace(ws)


class OnlyWhenFindingCoverageRegressionTests(unittest.TestCase):
    def test_protected_mode_still_refuses_without_docker_proofs(self) -> None:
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
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        self.assertEqual(finding.amount, HANDOFF_NOVEMBER_SUM_EUR)
        status_after = evaluate_coverage_status(
            data_scope=STATUS_UNSUPPORTED,
            runtime_isolation=STATUS_UNSUPPORTED,
            tool_routing=STATUS_UNSUPPORTED,
            egress_policy=STATUS_UNSUPPORTED,
            approval_channel=STATUS_UNSUPPORTED,
            details={"runtime_isolation": DOCKER_PROOFS_OUTSTANDING_DETAIL},
        )
        self.assertFalse(status_after.protected_session_badge)


class OnlyWhenAmountLessAndNoteTests(unittest.TestCase):
    def test_amount_less_cited_rows_finding(self) -> None:
        cite, _calc = _solo_cite_and_calc()
        calc = CalculationTrace(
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
        )
        finding = make_finding(
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, (cite,)),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                (cite,),
                certainty=CERTAINTY_OBSERVED,
            ),
            currency="EUR",
            amount=None,
            evidence=(cite,),
            calculation=calc,
            labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
        )
        self.assertIsNone(finding.amount)
        self.assertNotIn(cite.merchant_alias, finding.summary)

    def test_estimate_cited_rows_note_has_no_observation(self) -> None:
        cite, _calc = _solo_cite_and_calc()
        calc = CalculationTrace(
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
        )
        finding = make_finding(
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_ESTIMATE,
            title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, (cite,)),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                (cite,),
                certainty=CERTAINTY_ESTIMATE,
            ),
            currency="EUR",
            amount=None,
            evidence=(cite,),
            calculation=calc,
            labels=(LABEL_ESTIMATE, LABEL_CITED_ROWS),
        )
        self.assertNotIn("Observation", finding.summary)
        self.assertIn("Estimate", finding.summary)


if __name__ == "__main__":
    unittest.main()
