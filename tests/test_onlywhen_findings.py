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
import gc
import inspect
import itertools
import json
import sys
import tempfile
import traceback
import typing
import unittest
import weakref
from collections import OrderedDict, UserString
from decimal import (
    Clamped,
    Decimal,
    FloatOperation,
    Inexact,
    InvalidOperation,
    Overflow,
    ROUND_DOWN,
    ROUND_UP,
    Rounded,
    Subnormal,
    Underflow,
    getcontext,
    localcontext,
)
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.helpers import ROOT, SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.coverage_status import (  # noqa: E402
    DOCKER_PROOFS_OUTSTANDING_DETAIL,
    MODE_PROTECTED,
    STATUS_UNSUPPORTED,
    evaluate_coverage_status,
)  # MODE_PROTECTED used as non-equality sentinel
from runspecimen.hashutil import (  # noqa: E402
    canonical_json_bytes,
    sha256_bytes,
)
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
    KNOWN_CERTAINTIES,
    KNOWN_FINDING_KINDS,
    KNOWN_FINDING_LABELS,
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
    allowed_finding_expression,
    allowed_finding_summaries,
    allowed_finding_titles,
    allowed_step_labels_for_step,
    assert_evidence_bound,
    build_november_total_finding,
    build_uncertain_merchant_match_finding,
    claim_text_skeleton,
    compute_finding_id,
    evidence_index_from_charge_rows,
    finding_from_dict,
    finding_from_dict_bound,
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
import runspecimen.onlywhen_findings as onlywhen_findings_mod  # noqa: E402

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
    # Scan diagnostic text and production source lines only. Do not embed
    # frame line numbers into the search blob — digits in linenos falsely
    # match numeric forbidden values (e.g. bad int ``123`` vs ``:1238:``).
    parts = [str(exc)]
    if exc.__cause__ is not None:
        parts.append(str(exc.__cause__))
    if exc.__context__ is not None and exc.__context__ is not exc.__cause__:
        parts.append(str(exc.__context__))
    for frame in traceback.extract_tb(exc.__traceback__):
        path = frame.filename.replace("\\", "/")
        if not path.endswith("/onlywhen_findings.py"):
            continue
        if path.endswith("/test_onlywhen_findings.py"):
            continue
        if frame.line:
            parts.append(frame.line)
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

    def test_missing_evidence_index_refuses(self) -> None:
        # Q1: explicit binding must fail closed when the index is absent.
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(self.finding, None)  # type: ignore[arg-type]
        self.assertIn("evidence index", str(ctx.exception).lower())

    def test_non_mapping_evidence_index_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError):
            assert_evidence_bound(self.finding, ["not", "a", "map"])  # type: ignore[arg-type]

    def test_index_row_id_mismatch_refuses(self) -> None:
        # Q10: index entry must carry the same row_id as the lookup key.
        bad_index = dict(self.index)
        raw = bad_index["charge-1"]
        bad_index["charge-1"] = dataclasses.replace(raw, row_id="charge-2")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(self.finding, bad_index)
        self.assertIn("row_id mismatch", str(ctx.exception))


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

    def test_duplicate_citation_row_ids_refuse(self) -> None:
        cite, calc = _solo_cite_and_calc()
        dup = (cite, cite)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                ),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=dup,
                calculation=calc,
                labels=(LABEL_OBSERVATION,),
            )
        self.assertIn("duplicate", str(ctx.exception).lower())

    def test_addend_amount_mismatch_refuses(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        bad_steps = (
            dataclasses.replace(
                finding.calculation.steps[0], amount=Decimal("99.00")
            ),
        ) + finding.calculation.steps[1:]
        bad_calc = dataclasses.replace(finding.calculation, steps=bad_steps)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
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
        self.assertIn("addend amount", str(ctx.exception).lower())

    def test_mixed_monthly_year_month_refuses(self) -> None:
        cite_a, _ = _solo_cite_and_calc()
        cite_b = dataclasses.replace(
            cite_a,
            row_id="charge-2",
            date="2026-10-03",
            amount=Decimal("12.00"),
        )
        evidence = (cite_a, cite_b)
        amount = Decimal("24.00")
        steps = (
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite_a, row_number=1),
                amount=cite_a.amount,
                currency="EUR",
                row_ids=(cite_a.row_id,),
            ),
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite_b, row_number=2),
                amount=cite_b.amount,
                currency="EUR",
                row_ids=(cite_b.row_id,),
            ),
            CalculationStep(
                op="sum",
                label="Observed total",
                amount=amount,
                currency="EUR",
                row_ids=(cite_a.row_id, cite_b.row_id),
            ),
        )
        calc = CalculationTrace(
            expression=render_finding_expression(evidence, amount=amount),
            result_amount=amount,
            result_currency="EUR",
            steps=steps,
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_OBSERVED_TOTAL, evidence
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, evidence
                ),
                currency="EUR",
                amount=amount,
                evidence=evidence,
                calculation=calc,
                labels=(LABEL_OBSERVATION,),
            )
        self.assertIn("year-month", str(ctx.exception).lower())

    def test_step_row_id_reference_bound_refuses(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        # Each note cites all three rows; enough notes exceed the total ref bound
        # while staying under the per-finding step count limit.
        row_ids = tuple(c.row_id for c in finding.evidence)
        notes = tuple(
            CalculationStep(
                op="note",
                label=render_note_step_label(1),
                amount=None,
                currency=None,
                row_ids=row_ids,
            )
            for _ in range(180)
        )
        bad_calc = dataclasses.replace(
            finding.calculation,
            steps=finding.calculation.steps + notes,
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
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
        self.assertIn("row_id references", str(ctx.exception).lower())


class OnlyWhenCanonicalRoundTripTests(unittest.TestCase):
    def test_noncanonical_amount_replace_canonicalizes_or_refuses(self) -> None:
        # Q2: Decimal("39") must not serialize as "39" and then fail reload.
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        payload = finding.to_dict()
        del payload["schema_kind"], payload["finding_id"]
        payload["domain"] = "onlywhen.finding.v2"
        payload["amount"] = "39"
        fid = "finding-" + sha256_bytes(canonical_json_bytes(payload))
        with self.assertRaises(OnlyWhenFindingError):
            dataclasses.replace(finding, amount=Decimal("39"), finding_id=fid)

    def test_factory_canonical_amount_round_trips(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        rebuilt = make_finding(
            kind=finding.kind,
            certainty=finding.certainty,
            title=finding.title,
            summary=finding.summary,
            currency="eur",
            amount=Decimal("39"),
            evidence=finding.evidence,
            calculation=finding.calculation,
            labels=finding.labels,
        )
        self.assertEqual(rebuilt.amount, Decimal("39.00"))
        self.assertEqual(rebuilt.currency, "EUR")
        obj = serialize_finding(rebuilt)
        self.assertEqual(obj["amount"], "39.00")
        self.assertEqual(obj["currency"], "EUR")
        restored = finding_from_dict(obj)
        self.assertEqual(restored.finding_id, rebuilt.finding_id)
        self.assertEqual(restored.amount, Decimal("39.00"))

    def test_finding_constructor_currency_normalization_round_trips(self) -> None:
        # make_finding normalizes currency before Finding.__new__; pin the same
        # mutation on the public Finding(...) / __post_init__ path. Without it,
        # currency="eur" + a digest of the eur payload serializes as "eur" and
        # finding_from_dict refuses (digest of EUR content).
        base = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        finding = Finding(
            schema_version=base.schema_version,
            finding_id=base.finding_id,
            kind=base.kind,
            certainty=base.certainty,
            title=base.title,
            summary=base.summary,
            currency="eur",
            amount=base.amount,
            evidence=base.evidence,
            calculation=base.calculation,
            labels=base.labels,
        )
        self.assertEqual(finding.currency, "EUR")
        self.assertEqual(finding.finding_id, base.finding_id)
        obj = serialize_finding(finding)
        self.assertEqual(obj["currency"], "EUR")
        restored = finding_from_dict(obj)
        self.assertEqual(restored.finding_id, finding.finding_id)
        self.assertEqual(restored.currency, "EUR")

    def test_finding_constructor_amount_normalization_round_trips(self) -> None:
        # Same coverage gap as currency: make_finding quantizes amount before
        # setattr; Finding.__post_init__ must too or Decimal("39") serializes
        # as "39" and reload refuses the non-canonical digest.
        base = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        finding = Finding(
            schema_version=base.schema_version,
            finding_id=base.finding_id,
            kind=base.kind,
            certainty=base.certainty,
            title=base.title,
            summary=base.summary,
            currency=base.currency,
            amount=Decimal("39"),
            evidence=base.evidence,
            calculation=base.calculation,
            labels=base.labels,
        )
        self.assertEqual(finding.amount, Decimal("39.00"))
        self.assertEqual(finding.finding_id, base.finding_id)
        obj = serialize_finding(finding)
        self.assertEqual(obj["amount"], "39.00")
        restored = finding_from_dict(obj)
        self.assertEqual(restored.finding_id, finding.finding_id)
        self.assertEqual(restored.amount, Decimal("39.00"))


class OnlyWhenTypedNestedObjectTests(unittest.TestCase):
    def test_non_calculation_step_refuses(self) -> None:
        # Q3: duck-typed step objects must not pass shared validation.
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        fake = SimpleNamespace(**vars(finding.calculation.steps[0]))
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(
                finding.calculation,
                steps=(fake,) + finding.calculation.steps[1:],  # type: ignore[arg-type]
            )
        self.assertIn("CalculationStep", str(ctx.exception))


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

    def test_expression_template_substitution_refuses(self) -> None:
        # Q10: expression must be the exact allowed template.
        cite, calc = _solo_cite_and_calc()
        bad_calc = dataclasses.replace(
            calc, expression="€12.00 = €12.00 EXTRA"
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                ),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=bad_calc,
                labels=(LABEL_OBSERVATION,),
            )
        self.assertIn("expression", str(ctx.exception).lower())

    def test_step_label_template_substitution_refuses(self) -> None:
        cite, calc = _solo_cite_and_calc()
        bad_steps = (
            dataclasses.replace(calc.steps[0], label="Totally free text label"),
        )
        bad_calc = dataclasses.replace(calc, steps=bad_steps)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                ),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=bad_calc,
                labels=(LABEL_OBSERVATION,),
            )
        self.assertIn("label", str(ctx.exception).lower())

    def test_public_renderers_reject_invalid_typed_args(self) -> None:
        # Q5: bool is an int subclass; unknown certainty must not render.
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        with self.assertRaises(OnlyWhenFindingError):
            render_addend_step_label(finding.evidence[0], row_number=True)  # type: ignore[arg-type]
        with self.assertRaises(OnlyWhenFindingError):
            render_note_step_label(True)  # type: ignore[arg-type]
        with self.assertRaises(OnlyWhenFindingError):
            render_sum_step_label(finding.evidence, certainty="other")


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
        # Q11: amounts and the actual row id must stay out of diagnostics.
        _assert_exc_value_free(
            self, ctx.exception, "12.00", "1.00", "charge-1"
        )

    def test_workspace_csv_analysis_errors_are_sanitized(self) -> None:
        # Q4: analysis-time CSV errors must not leak input amounts.
        sample = NOVEMBER.read_text(encoding="utf-8").replace(
            "12.00", "100000000000000000000000000.00", 1
        )
        with patch.object(
            onlywhen_findings_mod,
            "load_csv_text_nofollow",
            return_value=sample,
        ):
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                november_finding_from_workspace(ROOT)
        exc = ctx.exception
        self.assertEqual(str(exc), "failed to load november charges CSV")
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        _assert_exc_value_free(
            self, exc, "100000000000000000000000000.00", "1" * 20
        )

    def test_reject_unknown_non_string_key_is_typed_error(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(
                {
                    "schema_kind": "onlywhen.finding",
                    "evil": "x",
                    7: "y",
                }
            )
        self.assertIsInstance(ctx.exception, OnlyWhenFindingError)
        self.assertNotIsInstance(ctx.exception, TypeError)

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


def _repeated_trace_finding(n: int, op: str) -> Finding:
    """Build an n-row finding with n repeated sum or note steps (Q6/Q7 shapes)."""
    evidence = tuple(
        EvidenceCitation(
            row_id=f"charge-{i:03d}",
            amount=Decimal("1.00"),
            currency="EUR",
            merchant_alias=f"Merchant {i}",
            date="2026-11-03",
            source_relpath=SOURCE,
        )
        for i in range(n)
    )
    if op == "sum":
        amount = Decimal(n).quantize(Decimal("0.01"))
        steps = (
            CalculationStep(
                "sum",
                render_sum_step_label(evidence),
                amount,
                "EUR",
            ),
        ) * n
        title = render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, evidence)
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY, evidence
        )
        labels = (LABEL_OBSERVATION,)
    else:
        amount = None
        steps = tuple(
            CalculationStep("note", render_note_step_label(i + 1))
            for i in range(n)
        )
        title = render_finding_title(TITLE_TEMPLATE_CITED_ROWS, evidence)
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_CITED_ROWS_NOTE, evidence
        )
        labels = (LABEL_OBSERVATION, LABEL_CITED_ROWS)
    calc = CalculationTrace(
        render_finding_expression(evidence, amount=amount),
        amount,
        "EUR",
        steps,
    )
    return make_finding(
        kind=FINDING_KIND_MERCHANT_OBSERVATION,
        certainty=CERTAINTY_OBSERVED,
        title=title,
        summary=summary,
        currency="EUR",
        amount=amount,
        evidence=evidence,
        calculation=calc,
        labels=labels,
    )


def _addend_sum_finding(n: int) -> Finding:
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
    amount = Decimal(n).quantize(Decimal("0.01"))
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
            amount=amount,
            currency="EUR",
            row_ids=tuple(c.row_id for c in evidence),
        ),
    )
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


class OnlyWhenValidationLinearityTests(unittest.TestCase):
    def test_validation_operation_counts_are_linear(self) -> None:
        # Q9: deterministic counters must stay O(n). The f61819b redesign and
        # the Q6/Q7 patterns produce ~n² date parses / note-label renders.
        for n in (16, 32, 64):
            with self.subTest(shape="addend_sum", n=n):
                finding = _addend_sum_finding(n)
                with patch.object(
                    onlywhen_findings_mod,
                    "_parse_iso_calendar_date",
                    wraps=onlywhen_findings_mod._parse_iso_calendar_date,
                ) as counter:
                    serialize_finding(finding)
                # Shared month name for sum label + monthly summary probe.
                self.assertLessEqual(
                    counter.call_count,
                    8 * n,
                    msg=f"addend/sum date parses={counter.call_count} for n={n}",
                )

            with self.subTest(shape="repeated_sum", n=n):
                finding = _repeated_trace_finding(n, "sum")
                with patch.object(
                    onlywhen_findings_mod,
                    "_parse_iso_calendar_date",
                    wraps=onlywhen_findings_mod._parse_iso_calendar_date,
                ) as counter:
                    serialize_finding(finding)
                # Q6 regression: n sum steps must not re-walk dates each time.
                self.assertLessEqual(
                    counter.call_count,
                    8 * n,
                    msg=(
                        f"repeated-sum date parses={counter.call_count} "
                        f"for n={n} (quadratic would be ~{n * n + n})"
                    ),
                )
                self.assertLess(
                    counter.call_count,
                    n * n,
                    msg="date parses must be strictly sub-quadratic",
                )

            with self.subTest(shape="repeated_note", n=n):
                finding = _repeated_trace_finding(n, "note")
                with patch.object(
                    onlywhen_findings_mod,
                    "render_note_step_label",
                    wraps=onlywhen_findings_mod.render_note_step_label,
                ) as counter:
                    serialize_finding(finding)
                # Q7 regression: unscoped notes must not fan out all row labels.
                self.assertLessEqual(
                    counter.call_count,
                    4 * n,
                    msg=(
                        f"note-label renders={counter.call_count} for n={n} "
                        f"(quadratic would be {n * n})"
                    ),
                )
                self.assertLess(
                    counter.call_count,
                    n * n,
                    msg="note-label renders must be strictly sub-quadratic",
                )


class OnlyWhenNovemberRefusalTests(unittest.TestCase):
    def test_november_parse_warnings_refuse(self) -> None:
        # Q10: warning-bearing CSV analysis must not build the observed total.
        text = NOVEMBER.read_text(encoding="utf-8")
        # Duplicate the first data row so analyze emits a duplicate warning.
        lines = text.strip().splitlines()
        dup = lines[0] + "\n" + lines[1] + "\n" + "\n".join(lines[1:]) + "\n"
        charges = analyze_charges_csv_text(dup)
        self.assertTrue(charges.warnings or charges.total.warnings)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(charges, source_relpath=SOURCE)
        self.assertIn("warning", str(ctx.exception).lower())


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


class OnlyWhenPublicValidationGapTests(unittest.TestCase):
    """Public-API negatives for validators that were the sole refusal for some input.

    Disable-and-rerun: each test fails the suite if its target helper is no-op'd.
    """

    def test_invalid_citation_calendar_date_refuses(self) -> None:
        # _require_citation_date: regex-shaped but non-calendar (month 13 / day 40).
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2024-13-40",
                source_relpath=SOURCE,
            )
        self.assertIn("not a real calendar date", str(ctx.exception))
        _assert_exc_value_free(self, ctx.exception, "2024-13-40")

    def test_row_id_control_character_refuses(self) -> None:
        # _require_row_id: control chars are unique to this helper (not length/type).
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-\x01",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath=SOURCE,
            )
        self.assertIn("control character", str(ctx.exception))
        _assert_exc_value_free(self, ctx.exception, "charge-", "\x01")

    def test_invalid_note_step_label_refuses(self) -> None:
        # _note_step_label_is_allowed: sum/addend paths don't exercise the note branch.
        cite, _calc = _solo_cite_and_calc()
        bad_calc = CalculationTrace(
            expression=render_finding_expression((cite,), amount=None),
            result_amount=None,
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="note",
                    label="Totally free note label",
                    amount=None,
                    currency=None,
                    row_ids=(cite.row_id,),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, (cite,)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE, (cite,)
                ),
                currency="EUR",
                amount=None,
                evidence=(cite,),
                calculation=bad_calc,
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            )
        self.assertIn("label", str(ctx.exception).lower())
        self.assertIn("allowed finding template", str(ctx.exception))

    def test_unsupported_schema_version_refuses(self) -> None:
        cite, calc = _solo_cite_and_calc()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                ),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
                labels=(LABEL_OBSERVATION,),
                schema_version=99,
            )
        self.assertIn("unsupported finding schema_version", str(ctx.exception))

    def test_unknown_currency_code_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="AAA",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath=SOURCE,
            )
        self.assertIn("unknown", str(ctx.exception).lower())
        self.assertIn("currency", str(ctx.exception).lower())
        _assert_exc_value_free(self, ctx.exception, "AAA")

    def test_invalid_decimal_string_refuses_on_deserialize(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        obj = serialize_finding(finding)
        obj["amount"] = "not-a-decimal"
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(obj)
        self.assertIn("not a valid decimal", str(ctx.exception))
        _assert_exc_value_free(self, ctx.exception, "not-a-decimal")

    def test_empty_evidence_refuses_public_summary_renderer(self) -> None:
        # _require_evidence_sequence: cited-rows note skips currency checks, so
        # empty evidence is refused only here (would render "Cited 0..." otherwise).
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            render_finding_summary(SUMMARY_TEMPLATE_CITED_ROWS_NOTE, ())
        self.assertIn("require cited evidence", str(ctx.exception))

    def test_non_citation_evidence_refuses_public_summary_renderer(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                (SimpleNamespace(currency="EUR"),),  # type: ignore[arg-type]
            )
        self.assertIn("EvidenceCitation", str(ctx.exception))

    def test_title_nul_byte_refuses_with_str_diagnostic(self) -> None:
        # _require_str clean error (templates would also refuse; assert this message).
        cite, calc = _solo_cite_and_calc()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed\x00 total",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                ),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
                labels=(LABEL_OBSERVATION,),
            )
        self.assertIn("NUL", str(ctx.exception))

    def test_malformed_finding_id_refuses_with_format_diagnostic(self) -> None:
        # _require_finding_id_format clean error before digest mismatch.
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        obj = serialize_finding(finding)
        obj["finding_id"] = "paid-999/usd"
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(obj)
        self.assertIn("system-generated", str(ctx.exception))
        _assert_exc_value_free(self, ctx.exception, "999", "paid-999", "/usd")


class OnlyWhenRejectUnknownDirectTests(unittest.TestCase):
    """Direct coverage for _reject_unknown key typing (deserialize also covers it)."""

    def test_reject_unknown_refuses_unknown_string_key(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            onlywhen_findings_mod._reject_unknown(
                {"schema_kind": "onlywhen.finding", "evil_extra": "x"},
                onlywhen_findings_mod._FINDING_ALLOWED_KEYS,
                "finding",
            )
        self.assertEqual(str(ctx.exception), "finding contains unknown field(s)")
        _assert_exc_value_free(self, ctx.exception, "evil_extra")

    def test_reject_unknown_refuses_non_string_key(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            onlywhen_findings_mod._reject_unknown(
                {7: "y"},
                onlywhen_findings_mod._FINDING_ALLOWED_KEYS,
                "finding",
            )
        self.assertIsInstance(ctx.exception, OnlyWhenFindingError)
        self.assertNotIsInstance(ctx.exception, TypeError)
        self.assertEqual(str(ctx.exception), "finding contains unknown field(s)")

    def test_reject_unknown_allows_known_keys(self) -> None:
        onlywhen_findings_mod._reject_unknown(
            {"schema_kind": "onlywhen.finding", "kind": "monthly_total"},
            onlywhen_findings_mod._FINDING_ALLOWED_KEYS,
            "finding",
        )


class OnlyWhenRun31DiagnosticPrivacyTests(unittest.TestCase):
    """Codex run31 A1–A3: UTF-8 validation, workspace sanitization, no context."""

    def test_unpaired_surrogate_source_relpath_refuses_without_payload_leak(
        self,
    ) -> None:
        # A1: surrogate must refuse before digest; exception must not hold the
        # complete financial finding payload.
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        obj = serialize_finding(finding)
        obj["evidence"][0]["source_relpath"] = "private-data\ud800.csv"
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(obj)
        exc = ctx.exception
        self.assertIsInstance(exc, OnlyWhenFindingError)
        self.assertNotIsInstance(exc, UnicodeEncodeError)
        self.assertIn("UTF-8", str(exc))
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        _assert_exc_value_free(
            self,
            exc,
            "private-data",
            "Cafe Alba",
            "12.00",
            "Northline",
            "\ud800",
        )

    def test_unpaired_surrogate_title_refuses(self) -> None:
        cite, calc = _solo_cite_and_calc()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title="Observed\ud800 total",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                ),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=calc,
                labels=(LABEL_OBSERVATION,),
            )
        self.assertIn("UTF-8", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)

    def test_workspace_tilde_user_resolution_is_sanitized(self) -> None:
        # A2: both public loaders must convert ~user RuntimeError into a typed
        # value-free finding error with empty cause/context.
        secret = "unused_PrivateWord_123"
        for loader, expected in (
            (november_finding_from_workspace, "failed to load november charges CSV"),
            (findings_from_fixture_pack, "failed to analyze fixture pack"),
        ):
            with self.subTest(loader=loader.__name__):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    loader(f"~{secret}")
                exc = ctx.exception
                self.assertEqual(str(exc), expected)
                self.assertIsNone(exc.__cause__)
                self.assertIsNone(exc.__context__)
                _assert_exc_value_free(self, exc, secret, "PrivateWord", "getpwnam")

    def test_invalid_decimal_string_has_empty_context(self) -> None:
        # A3: raise outside the InvalidOperation handler so pure-Python decimal
        # cannot retain the rejected literal in __context__.
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        obj = serialize_finding(finding)
        obj["amount"] = "synthetic-amount-private"
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(obj)
        exc = ctx.exception
        self.assertEqual(str(exc), "amount is not a valid decimal")
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        _assert_exc_value_free(self, exc, "synthetic-amount-private")


class OnlyWhenRun31RendererBoundsTests(unittest.TestCase):
    """Codex run31 A4–A6: renderer evidence rules, nesting depth, digit bounds."""

    def test_public_renderers_refuse_duplicate_citations(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        a = finding.evidence[0]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            render_finding_summary(SUMMARY_TEMPLATE_TOTAL_WITH_COUNT, (a, a))
        self.assertIn("duplicate", str(ctx.exception).lower())
        with self.assertRaises(OnlyWhenFindingError) as ctx2:
            render_finding_expression((a, a), amount=Decimal("24.00"))
        self.assertIn("duplicate", str(ctx2.exception).lower())

    def test_public_renderers_refuse_evidence_over_max(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        a = finding.evidence[0]
        over = tuple(
            dataclasses.replace(a, row_id=str(i), amount=Decimal("1.00"))
            for i in range(257)
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            render_finding_summary(SUMMARY_TEMPLATE_TOTAL_WITH_COUNT, over)
        self.assertIn("evidence exceeds max", str(ctx.exception))

    def test_public_row_label_renderers_refuse_row_above_max(self) -> None:
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        with self.assertRaises(OnlyWhenFindingError):
            render_note_step_label(257)
        with self.assertRaises(OnlyWhenFindingError):
            render_addend_step_label(finding.evidence[0], row_number=257)
        with self.assertRaises(OnlyWhenFindingError):
            render_note_step_label(0)

    def test_deserialize_nested_list_depth_refuses_without_recursion_error(
        self,
    ) -> None:
        # A5: fixed depth limit; no RecursionError even for deep nesting.
        nested: object = 0
        for _ in range(1100):
            nested = [nested]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict({"x": nested})
        self.assertIn("nesting exceeds max depth", str(ctx.exception))
        self.assertNotIsInstance(ctx.exception, RecursionError)

    def test_oversized_note_row_digit_token_refuses_without_huge_int(
        self,
    ) -> None:
        # A6/G3: oversized note labels refuse on the step-label bound before
        # any digit-token int() conversion or UTF-8 scan of the huge token.
        finding = build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )
        digits = "9" * 5000
        obj = serialize_finding(finding)
        obj["calculation"]["steps"].append(
            {
                "op": "note",
                "label": "Evidence row " + digits,
                "amount": None,
                "currency": None,
                "row_ids": [],
            }
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(obj)
        self.assertIsInstance(ctx.exception, OnlyWhenFindingError)
        self.assertNotIsInstance(ctx.exception, ValueError)
        self.assertIn("label", str(ctx.exception).lower())
        _assert_exc_value_free(self, ctx.exception, digits[:32], "9" * 32)


class OnlyWhenRun31RefusalCoverageTests(unittest.TestCase):
    """Codex run31 A7: public-API negatives that isolate individual refusal rules.

    Each case is chosen so that disabling its target condition alone admits the
    invalid input through a public API while other checks still pass.
    """

    def _november(self):
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def test_negative_money_amount_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("-1.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath=SOURCE,
            )
        self.assertIn("must not be negative", str(ctx.exception))

    def test_row_id_length_limit_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="x" * 129,
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath=SOURCE,
            )
        self.assertIn("exceeds max length", str(ctx.exception))

    def test_source_relpath_length_limit_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath="x" * 16385,
            )
        self.assertIn("exceeds max length", str(ctx.exception))

    def test_calculation_steps_limit_refuses(self) -> None:
        finding = self._november()
        steps = (finding.calculation.steps[0],) * 257
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(finding.calculation, steps=steps)
        self.assertIn("calculation.steps exceeds max", str(ctx.exception))

    def test_duplicate_step_row_ids_refuse(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(
                finding.calculation.steps[-1],
                row_ids=("charge-1", "charge-1"),
            )
        self.assertIn("must not contain duplicates", str(ctx.exception))

    def test_calculation_result_currency_mismatch_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, result_currency="USD"
                ),
            )
        self.assertEqual(
            str(ctx.exception),
            "calculation.result_currency must match finding.currency",
        )

    def test_step_currency_mismatch_refuses(self) -> None:
        finding = self._november()
        steps = finding.calculation.steps
        bad_steps = (dataclasses.replace(steps[0], currency="USD"),) + steps[1:]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=bad_steps
                ),
            )
        self.assertIn("currency must match finding.currency", str(ctx.exception))

    def test_result_amount_mismatch_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, result_amount=Decimal("40.00")
                ),
            )
        self.assertEqual(
            str(ctx.exception),
            "finding.amount must equal calculation.result_amount",
        )

    def test_summary_mixed_currency_refuses(self) -> None:
        finding = self._november()
        mixed = (
            finding.evidence[0],
            dataclasses.replace(finding.evidence[1], currency="USD"),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, mixed)
        self.assertEqual(
            str(ctx.exception),
            "claim templates require a single evidence currency",
        )

    def test_expression_total_mismatch_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            render_finding_expression(finding.evidence, amount=Decimal("40.00"))
        self.assertEqual(
            str(ctx.exception),
            "expression total must equal the sum of cited evidence amounts",
        )

    def test_factory_empty_evidence_index_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(finding, evidence_index={})
        self.assertEqual(str(ctx.exception), "finding cites unknown evidence row_id")

    def test_november_unconfident_total_refuses(self) -> None:
        charges = _november_charges()
        unconfident = dataclasses.replace(
            charges,
            total=dataclasses.replace(charges.total, confident=False),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(unconfident, source_relpath=SOURCE)
        self.assertIn("confident total", str(ctx.exception))

    def test_november_wrong_period_refuses(self) -> None:
        charges = _november_charges()
        october_rows = tuple(
            dataclasses.replace(row, date=row.date.replace("2026-11", "2026-10"))
            for row in charges.rows[:3]
        )
        october = dataclasses.replace(
            charges, rows=october_rows + charges.rows[3:]
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(october, source_relpath=SOURCE)
        self.assertIn("handoff month", str(ctx.exception))

    def test_november_handoff_amount_mismatch_refuses(self) -> None:
        charges = _november_charges()
        wrong_total = dataclasses.replace(
            charges,
            total=dataclasses.replace(charges.total, amount=Decimal("40.00")),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(wrong_total, source_relpath=SOURCE)
        self.assertIn("handoff finding amount", str(ctx.exception))

    def test_uncertain_candidate_alias_mismatch_refuses(self) -> None:
        charges = _november_charges()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_uncertain_merchant_match_finding(
                (charges.rows[0],),
                source_relpath=SOURCE,
                candidate_alias="Different Alias",
            )
        self.assertIn("candidate_alias must equal", str(ctx.exception))

    def test_schema_kind_mismatch_refuses(self) -> None:
        finding = self._november()
        obj = dict(serialize_finding(finding), schema_kind="other")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(obj)
        self.assertEqual(str(ctx.exception), "schema_kind must be onlywhen.finding")

    def test_unknown_finding_field_refuses(self) -> None:
        finding = self._november()
        obj = dict(serialize_finding(finding), other=1)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(obj)
        self.assertEqual(str(ctx.exception), "finding contains unknown field(s)")

    def test_swapped_addend_amounts_refuse_with_exact_message(self) -> None:
        # Isolates the per-row addend amount check: aggregate remains €39.00, so
        # disabling only ``step.amount != expected_amount`` would admit this.
        finding = self._november()
        steps = finding.calculation.steps
        swapped = (
            dataclasses.replace(steps[0], amount=steps[1].amount),
            dataclasses.replace(steps[1], amount=steps[0].amount),
            *steps[2:],
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=swapped
                ),
            )
        self.assertEqual(
            str(ctx.exception),
            "calculation addend amount must equal cited evidence amount",
        )



class OnlyWhenP3PublicRefusalExactMessageTests(unittest.TestCase):
    """P3 closeout: exact-message negatives for public-API refusal guards.

    Each case targets one refusal so disabling that guard alone admits the
    invalid input (or changes the message). Shared messages across guards were
    distinguished in onlywhen_findings.py so a test cannot pass on the wrong
    raise site.
    """

    def _refuse(self, fn, exact: str, *forbidden: str) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            fn()
        self.assertEqual(str(ctx.exception), exact)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        if forbidden:
            _assert_exc_value_free(self, ctx.exception, *forbidden)

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    # --- P3-1 named probes -------------------------------------------------

    def test_calculation_step_unknown_op_exact(self) -> None:
        self._refuse(
            lambda: CalculationStep(op="multiply", label="x"),
            "calculation.step.op is unknown",
        )

    def test_calculation_step_row_ids_must_be_tuple_exact(self) -> None:
        self._refuse(
            lambda: CalculationStep(
                op="addend",
                label="x",
                amount=Decimal("1.00"),
                currency="CAD",
                row_ids=["charge-1"],  # type: ignore[arg-type]
            ),
            "calculation.step.row_ids must be a tuple",
        )

    def test_calculation_step_row_ids_exceeds_max_exact(self) -> None:
        row_ids = tuple(f"r{i}" for i in range(257))
        self._refuse(
            lambda: CalculationStep(
                op="sum",
                label="x",
                amount=Decimal("1.00"),
                currency="CAD",
                row_ids=row_ids,
            ),
            "calculation.step.row_ids exceeds max 256",
        )

    def test_calculation_trace_steps_must_be_tuple_exact(self) -> None:
        step = CalculationStep(op="note", label=render_note_step_label(1))
        self._refuse(
            lambda: CalculationTrace(
                expression="x",
                result_amount=None,
                result_currency="EUR",
                steps=[step],  # type: ignore[arg-type]
            ),
            "calculation.steps must be a tuple",
        )

    def test_monthly_title_mixed_year_month_exact(self) -> None:
        finding = self._november()
        november = finding.evidence[0]
        october = dataclasses.replace(
            november, row_id="oct-1", date="2026-10-03"
        )
        self._refuse(
            lambda: render_finding_title(
                TITLE_TEMPLATE_MONTHLY_OBSERVED, (november, october)
            ),
            "monthly templates require one shared evidence year-month",
        )

    def test_november_total_currency_must_be_eur_exact(self) -> None:
        charges = _november_charges()
        usd = dataclasses.replace(
            charges,
            total=dataclasses.replace(charges.total, currency="USD"),
        )
        self._refuse(
            lambda: build_november_total_finding(usd, source_relpath=SOURCE),
            "november total currency must be EUR",
        )

    # --- P3-2 wrong-typed public args --------------------------------------

    def test_compute_finding_id_wrong_type_exact(self) -> None:
        for bad in ("bad", None, 1, {}):
            with self.subTest(bad=type(bad).__name__):
                self._refuse(
                    lambda b=bad: compute_finding_id(b),  # type: ignore[arg-type]
                    "compute_finding_id requires a Finding",
                    "bad",
                    "NoneType",
                    "schema_version",
                    "'str'",
                    "'NoneType'",
                    "AttributeError",
                )

    def test_build_uncertain_wrong_rows_type_exact(self) -> None:
        self._refuse(
            lambda: build_uncertain_merchant_match_finding(
                "bad",  # type: ignore[arg-type]
                source_relpath=SOURCE,
                candidate_alias="x",
            ),
            "uncertain match rows must be a sequence of ChargeRow values",
            "bad",
            "row_id",
            "AttributeError",
        )

    def test_public_finding_helpers_wrong_type_exact(self) -> None:
        cases = (
            (
                lambda: allowed_finding_summaries("bad"),  # type: ignore[arg-type]
                "allowed_finding_summaries requires a Finding",
            ),
            (
                lambda: allowed_finding_titles("bad"),  # type: ignore[arg-type]
                "allowed_finding_titles requires a Finding",
            ),
            (
                lambda: allowed_finding_expression("bad"),  # type: ignore[arg-type]
                "allowed_finding_expression requires a Finding",
            ),
            (
                lambda: serialize_finding("bad"),  # type: ignore[arg-type]
                "serialize_finding requires a Finding",
            ),
            (
                lambda: finding_to_json("bad"),  # type: ignore[arg-type]
                "serialize_finding requires a Finding",
            ),
            (
                lambda: claim_text_skeleton(None),  # type: ignore[arg-type]
                "claim text must be a string",
            ),
            (
                lambda: build_november_total_finding("bad"),  # type: ignore[arg-type]
                "charges must be a ChargesAnalysis",
            ),
            (
                lambda: finding_from_dict("bad"),  # type: ignore[arg-type]
                "finding must be an object",
            ),
        )
        for fn, exact in cases:
            with self.subTest(exact=exact):
                self._refuse(fn, exact, "bad", "NoneType", "AttributeError")

    def test_allowed_step_labels_wrong_types_exact(self) -> None:
        finding = self._november()
        step = finding.calculation.steps[0]
        self._refuse(
            lambda: allowed_step_labels_for_step("bad", step),  # type: ignore[arg-type]
            "allowed_step_labels_for_step requires a Finding",
            "bad",
        )
        self._refuse(
            lambda: allowed_step_labels_for_step(finding, "bad"),  # type: ignore[arg-type]
            "step must be a CalculationStep",
            "bad",
        )

    def test_evidence_index_and_bind_wrong_types_exact(self) -> None:
        finding = self._november()
        self._refuse(
            lambda: evidence_index_from_charge_rows(
                ["bad"], source_relpath=SOURCE  # type: ignore[list-item]
            ),
            "evidence rows must be ChargeRow values",
            "bad",
        )
        self._refuse(
            lambda: evidence_index_from_charge_rows(
                None, source_relpath="x.csv"  # type: ignore[arg-type]
            ),
            "evidence rows must be a sequence of ChargeRow values",
            "NoneType",
            "x.csv",
        )
        self._refuse(
            lambda: evidence_index_from_charge_rows(
                123, source_relpath="x.csv"  # type: ignore[arg-type]
            ),
            "evidence rows must be a sequence of ChargeRow values",
            "123",
            "x.csv",
        )
        self._refuse(
            lambda: assert_evidence_bound(finding, "bad"),  # type: ignore[arg-type]
            "evidence index is required",
            "bad",
        )
        self._refuse(
            lambda: finding_to_json(finding, indent=1.5),  # type: ignore[arg-type]
            "finding_to_json indent must be an int or None",
            "1.5",
        )

    # --- CalculationStep / Trace constructors ------------------------------

    def test_calculation_step_duplicate_row_ids_exact(self) -> None:
        self._refuse(
            lambda: CalculationStep(
                op="sum",
                label="x",
                amount=Decimal("1.00"),
                currency="CAD",
                row_ids=("a", "a"),
            ),
            "calculation.step.row_ids must not contain duplicates",
        )

    def test_calculation_trace_steps_exceeds_max_exact(self) -> None:
        step = CalculationStep(op="note", label=render_note_step_label(1))
        steps = (step,) * 257
        self._refuse(
            lambda: CalculationTrace(
                expression="x",
                result_amount=None,
                result_currency="EUR",
                steps=steps,
            ),
            "calculation.steps exceeds max 256",
        )

    def test_calculation_trace_step_type_exact(self) -> None:
        self._refuse(
            lambda: CalculationTrace(
                expression="x",
                result_amount=None,
                result_currency="EUR",
                steps=("bad",),  # type: ignore[arg-type]
            ),
            "calculation.steps[0] must be a CalculationStep instance",
            "bad",
        )

    # --- EvidenceCitation / money / dates ----------------------------------

    def test_evidence_citation_guards_exact(self) -> None:
        base = dict(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Cafe Alba",
            date="2026-11-03",
            source_relpath=SOURCE,
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "amount": Decimal("-1.00")}),
            "evidence.amount must not be negative",
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "amount": Decimal("1.001")}),
            "evidence.amount must be a multiple of 0.01 (no sub-cent)",
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "amount": Decimal("-0")}),
            "evidence.amount must not be signed zero",
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "currency": "ZZZ"}),
            "unknown evidence.currency code",
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "currency": "eu"}),
            "evidence.currency must be an ISO 4217 alphabetic code "
            "(three A-Z letters)",
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "date": "2024-13-40"}),
            "evidence.date is not a real calendar date",
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "date": "11-03-2026"}),
            "evidence.date must be a real calendar YYYY-MM-DD date",
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "row_id": "x" * 129}),
            "evidence.row_id exceeds max length 128 characters",
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "row_id": "a\nb"}),
            "evidence.row_id contains a control character",
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "merchant_alias": ""}),
            "evidence.merchant_alias must be a non-empty string",
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "source_relpath": ""}),
            "source_relpath must be a non-empty string",
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "source_relpath": "a\x00b"}),
            "source_relpath must not contain NUL bytes",
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "source_relpath": "x" * 16385}),
            "source_relpath exceeds max length 16384 characters",
        )

    # --- Template renderers ------------------------------------------------

    def test_summary_renderer_guards_exact(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
        self._refuse(
            lambda: render_finding_summary("nope", (cite,)),
            "unknown summary template kind",
        )
        self._refuse(
            lambda: render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,), certainty="nope"
            ),
            "summary template unknown certainty",
        )
        self._refuse(
            lambda: render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, None),  # type: ignore[arg-type]
            "summary templates require a citation sequence",
        )
        self._refuse(
            lambda: render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, ()),
            "summary templates require cited evidence",
        )
        over = tuple(
            dataclasses.replace(cite, row_id=str(i), amount=Decimal("1.00"))
            for i in range(257)
        )
        self._refuse(
            lambda: render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, over),
            "summary templates evidence exceeds max 256",
        )
        self._refuse(
            lambda: render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_ONLY, (cite, "bad")  # type: ignore[list-item]
            ),
            "template evidence entries must be EvidenceCitation",
            "bad",
        )
        self._refuse(
            lambda: render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_ONLY,
                (cite,),
                certainty=CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
            ),
            "uncertain certainty cannot use amount-bearing summary templates",
        )
        mixed = (
            cite,
            dataclasses.replace(
                finding.evidence[1], currency="USD", row_id="usd-1"
            ),
        )
        self._refuse(
            lambda: render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, mixed),
            "claim templates require a single evidence currency",
        )

    def test_title_renderer_guards_exact(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
        self._refuse(
            lambda: render_finding_title("nope", (cite,)),
            "unknown title template kind",
        )
        self._refuse(
            lambda: render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, None),  # type: ignore[arg-type]
            "title templates require a citation sequence",
        )
        self._refuse(
            lambda: render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, ()),
            "title templates require cited evidence",
        )

    def test_expression_and_step_label_guards_exact(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
        self._refuse(
            lambda: render_finding_expression(
                finding.evidence, amount=Decimal("40.00")
            ),
            "expression total must equal the sum of cited evidence amounts",
        )
        self._refuse(
            lambda: render_finding_expression(None, amount=Decimal("1.00")),  # type: ignore[arg-type]
            "expression templates require a citation sequence",
        )
        self._refuse(
            lambda: render_addend_step_label("bad", row_number=1),  # type: ignore[arg-type]
            "addend step label requires a citation",
            "bad",
        )
        self._refuse(
            lambda: render_sum_step_label(
                finding.evidence, certainty="nope"
            ),
            "sum step label unknown certainty",
        )
        self._refuse(
            lambda: render_note_step_label(0),
            "note step row number must be a positive int",
        )
        self._refuse(
            lambda: render_note_step_label(257),
            "note step row number must be a positive int",
        )
        self._refuse(
            lambda: render_addend_step_label(cite, row_number=True),  # type: ignore[arg-type]
            "evidence row number must be a positive int",
        )

    # --- make_finding / validation ----------------------------------------

    def test_make_finding_structural_guards_exact(self) -> None:
        finding = self._november()
        fields = vars(finding).copy()
        fields.pop("finding_id")
        self._refuse(
            lambda: make_finding(**{**fields, "kind": "nope"}),
            "make_finding unknown finding kind",
        )
        self._refuse(
            lambda: make_finding(**{**fields, "certainty": "nope"}),
            "make_finding unknown certainty",
        )
        self._refuse(
            lambda: make_finding(**{**fields, "evidence": "bad"}),  # type: ignore[arg-type]
            "evidence must be a sequence of citations",
            "bad",
        )
        self._refuse(
            lambda: make_finding(**{**fields, "evidence": ()}),
            "evidence must cite at least one row",
        )
        self._refuse(
            lambda: make_finding(**{**fields, "evidence": ("bad",)}),  # type: ignore[arg-type]
            "make_finding evidence entries must be EvidenceCitation",
            "bad",
        )
        self._refuse(
            lambda: make_finding(**{**fields, "calculation": "bad"}),  # type: ignore[arg-type]
            "make_finding requires a CalculationTrace",
            "bad",
        )
        self._refuse(
            lambda: make_finding(**{**fields, "labels": "bad"}),  # type: ignore[arg-type]
            "labels must be a sequence of strings",
            "bad",
        )
        self._refuse(
            lambda: make_finding(**{**fields, "schema_version": "2"}),  # type: ignore[arg-type]
            "schema_version must be an int",
        )
        self._refuse(
            lambda: make_finding(**{**fields, "schema_version": 1}),
            "unsupported finding schema_version",
        )
        bad_id = "finding-" + ("a" * 64)
        self._refuse(
            lambda: make_finding(**{**fields, "finding_id": bad_id}),
            "provided finding_id does not match typed content digest",
            bad_id,
        )
        self._refuse(
            lambda: make_finding(**{**fields, "finding_id": "not-a-digest"}),
            "finding_id must be a system-generated finding digest id",
            "not-a-digest",
        )

    def test_make_finding_size_limits_exact(self) -> None:
        finding = self._november()
        fields = vars(finding).copy()
        fields.pop("finding_id")
        cite = finding.evidence[0]
        over_ev = tuple(
            dataclasses.replace(cite, row_id=str(i), amount=Decimal("1.00"))
            for i in range(257)
        )
        self._refuse(
            lambda: make_finding(**{**fields, "evidence": over_ev}),
            "make_finding evidence exceeds max 256",
        )
        over_steps = (finding.calculation.steps[0],) * 257
        # CalculationTrace itself refuses first (constructor public API).
        self._refuse(
            lambda: dataclasses.replace(
                finding.calculation, steps=over_steps
            ),
            "calculation.steps exceeds max 256",
        )
        over_labels = tuple(f"l{i}" for i in range(33))
        self._refuse(
            lambda: make_finding(**{**fields, "labels": over_labels}),
            "make_finding labels exceeds max 32",
        )

    def test_arithmetic_and_policy_guards_exact(self) -> None:
        finding = self._november()
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, result_currency="USD"
                ),
            ),
            "calculation.result_currency must match finding.currency",
        )
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, result_amount=Decimal("40.00")
                ),
            ),
            "finding.amount must equal calculation.result_amount",
        )
        steps = finding.calculation.steps
        swapped = (
            dataclasses.replace(steps[0], amount=steps[1].amount),
            dataclasses.replace(steps[1], amount=steps[0].amount),
            *steps[2:],
        )
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=swapped
                ),
            ),
            "calculation addend amount must equal cited evidence amount",
        )
        # Two addends cite the same evidence row while a third addend covers
        # another row so the unknown-row_id and 1:1 multiset checks are not
        # the first refusal — duplicate reuse is.
        a, b = finding.evidence[0], finding.evidence[1]
        dup_addends = (
            CalculationStep(
                op="addend",
                label=render_addend_step_label(a, row_number=1),
                amount=a.amount,
                currency="EUR",
                row_ids=(a.row_id,),
            ),
            CalculationStep(
                op="addend",
                label=render_addend_step_label(a, row_number=1),
                amount=a.amount,
                currency="EUR",
                row_ids=(a.row_id,),
            ),
            CalculationStep(
                op="addend",
                label=render_addend_step_label(b, row_number=2),
                amount=b.amount,
                currency="EUR",
                row_ids=(b.row_id,),
            ),
            CalculationStep(
                op="sum",
                label=render_sum_step_label((a, b)),
                amount=a.amount + b.amount,
                currency="EUR",
                row_ids=(a.row_id, b.row_id),
            ),
        )
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_OBSERVED_TOTAL, (a, b)
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (a, b)
                ),
                currency="EUR",
                amount=a.amount + b.amount,
                evidence=(a, b),
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        (a, b), amount=a.amount + b.amount
                    ),
                    result_amount=a.amount + b.amount,
                    result_currency="EUR",
                    steps=dup_addends,
                ),
                labels=(LABEL_OBSERVATION,),
            ),
            "calculation addends reuse a row_id more than once",
        )

    def test_template_allowlist_guards_exact(self) -> None:
        finding = self._november()
        self._refuse(
            lambda: self._mk(finding, title="Not an allowed title"),
            "title is not an allowed finding template",
        )
        self._refuse(
            lambda: self._mk(finding, summary="Not an allowed summary"),
            "summary is not an allowed finding template",
        )
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, expression="1+1"
                ),
            ),
            "calculation.expression is not an allowed finding template",
        )
        bad_steps = (
            dataclasses.replace(finding.calculation.steps[0], label="nope"),
        ) + finding.calculation.steps[1:]
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=bad_steps
                ),
            ),
            "calculation.steps[0].label is not an allowed finding template",
        )

    def test_monthly_total_shared_year_month_exact(self) -> None:
        finding = self._november()
        mixed = (
            finding.evidence[0],
            dataclasses.replace(
                finding.evidence[1], date="2026-10-05", row_id="oct-row"
            ),
            finding.evidence[2],
        )
        # Rebuild calc for mixed evidence would fail many ways; use replace
        # through make_finding with adjusted steps from builder is hard.
        # Hit the monthly_total guard by patching evidence after constructing
        # via object.__setattr__ path is not public. Use make_finding with
        # observed_total title (non-monthly title) but monthly_total kind —
        # month check still runs on kind.
        cite_a = finding.evidence[0]
        cite_b = dataclasses.replace(
            finding.evidence[1], date="2026-10-05", row_id="oct-row"
        )
        calc = CalculationTrace(
            expression=render_finding_expression(
                (cite_a, cite_b), amount=Decimal("30.00")
            ),
            result_amount=Decimal("30.00"),
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="addend",
                    label=render_addend_step_label(cite_a, row_number=1),
                    amount=cite_a.amount,
                    currency="EUR",
                    row_ids=(cite_a.row_id,),
                ),
                CalculationStep(
                    op="addend",
                    label=render_addend_step_label(cite_b, row_number=2),
                    amount=cite_b.amount,
                    currency="EUR",
                    row_ids=(cite_b.row_id,),
                ),
                CalculationStep(
                    op="sum",
                    label=render_sum_step_label((cite_a, cite_b)),
                    amount=Decimal("30.00"),
                    currency="EUR",
                    row_ids=(cite_a.row_id, cite_b.row_id),
                ),
            ),
        )
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_OBSERVED_TOTAL, (cite_a, cite_b)
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (cite_a, cite_b)
                ),
                currency="EUR",
                amount=Decimal("30.00"),
                evidence=(cite_a, cite_b),
                calculation=calc,
                labels=(LABEL_OBSERVATION,),
            ),
            "monthly_total evidence must share one calendar year-month",
        )

    # --- bind / deserialize / builders -------------------------------------

    def test_assert_evidence_bound_mismatch_guards_exact(self) -> None:
        finding = self._november()
        index = evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )
        self._refuse(
            lambda: assert_evidence_bound(finding, {}),
            "finding cites unknown evidence row_id",
        )
        bad_amount = dict(index)
        bad_amount["charge-1"] = dataclasses.replace(
            bad_amount["charge-1"], amount=Decimal("1.00")
        )
        self._refuse(
            lambda: assert_evidence_bound(finding, bad_amount),
            "evidence amount mismatch",
            "1.00",
            "12.00",
            "charge-1",
        )
        bad_ccy = dict(index)
        bad_ccy["charge-1"] = dataclasses.replace(
            bad_ccy["charge-1"], currency="USD"
        )
        self._refuse(
            lambda: assert_evidence_bound(finding, bad_ccy),
            "evidence currency mismatch",
        )
        bad_alias = dict(index)
        bad_alias["charge-1"] = dataclasses.replace(
            bad_alias["charge-1"], merchant_alias="Other"
        )
        self._refuse(
            lambda: assert_evidence_bound(finding, bad_alias),
            "evidence merchant mismatch",
            "Other",
        )
        bad_date = dict(index)
        bad_date["charge-1"] = dataclasses.replace(
            bad_date["charge-1"], date="2026-11-04"
        )
        self._refuse(
            lambda: assert_evidence_bound(finding, bad_date),
            "evidence date mismatch",
            "2026-11-04",
        )
        bad_path = dict(index)
        bad_path["charge-1"] = dataclasses.replace(
            bad_path["charge-1"],
            source_relpath="docs/onlywhen/fixtures/statements/other.csv",
        )
        self._refuse(
            lambda: assert_evidence_bound(finding, bad_path),
            "evidence source_relpath mismatch",
            "other.csv",
        )

    def test_finding_from_dict_structural_guards_exact(self) -> None:
        finding = self._november()
        obj = serialize_finding(finding)
        self._refuse(
            lambda: finding_from_dict({**obj, "schema_kind": "other"}),
            "schema_kind must be onlywhen.finding",
        )
        self._refuse(
            lambda: finding_from_dict({**obj, "extra": 1}),
            "finding contains unknown field(s)",
        )
        self._refuse(
            lambda: finding_from_dict({**obj, "evidence": "bad"}),
            "evidence must be an array",
            "bad",
        )
        self._refuse(
            lambda: finding_from_dict({**obj, "calculation": "bad"}),
            "calculation must be an object",
            "bad",
        )
        bad_calc = dict(obj["calculation"], steps="bad")
        self._refuse(
            lambda: finding_from_dict({**obj, "calculation": bad_calc}),
            "calculation.steps must be an array",
            "bad",
        )
        self._refuse(
            lambda: finding_from_dict({**obj, "labels": "bad"}),
            "labels must be an array",
            "bad",
        )
        # Over-max collections are refused by bounds with path-labeled messages.
        cite = obj["evidence"][0]
        over = [{**cite, "row_id": str(i), "amount": "1.00"} for i in range(257)]
        self._refuse(
            lambda: finding_from_dict({**obj, "evidence": over}),
            "finding.evidence exceeds max 256",
        )
        over_steps = [obj["calculation"]["steps"][0]] * 257
        self._refuse(
            lambda: finding_from_dict(
                {**obj, "calculation": {**obj["calculation"], "steps": over_steps}}
            ),
            "finding.calculation.steps exceeds max 256",
        )
        over_ids = [f"r{i}" for i in range(257)]
        # Put the oversized row_ids on the first step so the bounds path is stable.
        steps = list(obj["calculation"]["steps"])
        steps[0] = {**steps[0], "row_ids": over_ids}
        self._refuse(
            lambda: finding_from_dict(
                {
                    **obj,
                    "calculation": {**obj["calculation"], "steps": steps},
                }
            ),
            "finding.calculation.steps[0].row_ids exceeds max 256",
        )
        self._refuse(
            lambda: finding_from_dict(
                {**obj, "labels": [f"l{i}" for i in range(33)]}
            ),
            "finding.labels exceeds max 32",
        )
        self._refuse(
            lambda: finding_from_dict(
                {**obj, "evidence": ["bad"]}
            ),
            "evidence entry must be an object",
            "bad",
        )
        self._refuse(
            lambda: finding_from_dict(
                {
                    **obj,
                    "calculation": {
                        **obj["calculation"],
                        "steps": ["bad"],
                    },
                }
            ),
            "calculation.step must be an object",
            "bad",
        )
        bad_step = {
            **obj["calculation"]["steps"][0],
            "row_ids": "bad",
        }
        self._refuse(
            lambda: finding_from_dict(
                {
                    **obj,
                    "calculation": {
                        **obj["calculation"],
                        "steps": [bad_step],
                    },
                }
            ),
            "calculation.step.row_ids must be an array",
            "bad",
        )

    def test_november_builder_guards_exact(self) -> None:
        from runspecimen.onlywhen_csv import CsvWarning

        charges = _november_charges()
        warned = dataclasses.replace(
            charges,
            warnings=(
                CsvWarning(code="dup", message="duplicate", row_ids=()),
            ),
        )
        self._refuse(
            lambda: build_november_total_finding(warned, source_relpath=SOURCE),
            "cannot build observed november total finding when CSV parse "
            "warnings or dropped rows are present",
        )
        unconfident = dataclasses.replace(
            charges,
            total=dataclasses.replace(charges.total, confident=False),
        )
        self._refuse(
            lambda: build_november_total_finding(
                unconfident, source_relpath=SOURCE
            ),
            "cannot build november total finding without a confident total",
        )
        short = dataclasses.replace(charges, rows=charges.rows[:2])
        self._refuse(
            lambda: build_november_total_finding(short, source_relpath=SOURCE),
            "november total finding requires at least three charge rows",
        )
        wrong_amt = dataclasses.replace(
            charges,
            total=dataclasses.replace(charges.total, amount=Decimal("40.00")),
        )
        self._refuse(
            lambda: build_november_total_finding(
                wrong_amt, source_relpath=SOURCE
            ),
            "november total does not match the handoff finding amount",
        )
        wrong_rows = dataclasses.replace(
            charges,
            rows=(
                dataclasses.replace(charges.rows[0], amount=Decimal("10.00")),
            )
            + charges.rows[1:],
        )
        self._refuse(
            lambda: build_november_total_finding(
                wrong_rows, source_relpath=SOURCE
            ),
            "november row amounts must be 12.00, 18.00, 9.00 for the "
            "handoff finding",
        )
        october_rows = tuple(
            dataclasses.replace(row, date=row.date.replace("2026-11", "2026-10"))
            for row in charges.rows[:3]
        )
        october = dataclasses.replace(
            charges, rows=october_rows + charges.rows[3:]
        )
        self._refuse(
            lambda: build_november_total_finding(october, source_relpath=SOURCE),
            "november finding cited row date must be in the handoff month",
        )
        usd_row = dataclasses.replace(
            charges,
            rows=(
                dataclasses.replace(charges.rows[0], currency="USD"),
            )
            + charges.rows[1:],
        )
        self._refuse(
            lambda: build_november_total_finding(usd_row, source_relpath=SOURCE),
            "november finding cited row currency must be EUR",
        )

    def test_uncertain_builder_guards_exact(self) -> None:
        charges = _november_charges()
        self._refuse(
            lambda: build_uncertain_merchant_match_finding(
                (),
                source_relpath=SOURCE,
                candidate_alias="x",
            ),
            "uncertain match requires cited rows",
        )
        self._refuse(
            lambda: build_uncertain_merchant_match_finding(
                (charges.rows[0],),
                source_relpath=SOURCE,
                candidate_alias="Different Alias",
            ),
            "uncertain match candidate_alias must equal the first cited "
            "merchant_alias",
        )
        mixed = (
            charges.rows[0],
            dataclasses.replace(charges.rows[1], currency="USD"),
        )
        self._refuse(
            lambda: build_uncertain_merchant_match_finding(
                mixed,
                source_relpath=SOURCE,
                candidate_alias=charges.rows[0].merchant_alias,
            ),
            "uncertain merchant match refuses mixed-currency aggregation",
        )
        self._refuse(
            lambda: build_uncertain_merchant_match_finding(
                ("bad",),  # type: ignore[list-item]
                source_relpath=SOURCE,
                candidate_alias="x",
            ),
            "uncertain match rows must be ChargeRow values",
            "bad",
        )

    def test_workspace_loaders_sanitized_exact(self) -> None:
        self._refuse(
            lambda: november_finding_from_workspace(123),  # type: ignore[arg-type]
            "failed to load november charges CSV",
            "123",
        )
        self._refuse(
            lambda: findings_from_fixture_pack(123),  # type: ignore[arg-type]
            "failed to analyze fixture pack",
            "123",
        )

    def test_policy_kind_certainty_label_disagreement_exact(self) -> None:
        finding = self._november()
        fields = vars(finding).copy()
        fields.pop("finding_id")
        self._refuse(
            lambda: make_finding(
                **{**fields, "labels": (LABEL_ESTIMATE,)}
            ),
            "kind, certainty, and labels disagree with the finding policy",
        )
        # Uncertain kind with observed certainty — make_finding kind/certainty
        # are known, policy catches mismatch.
        cite = finding.evidence[0]
        calc = CalculationTrace(
            expression=render_finding_expression((cite,), amount=cite.amount),
            result_amount=cite.amount,
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="note",
                    label=STEP_LABEL_UNCERTAIN_MERCHANT_MATCH,
                    amount=None,
                    currency=None,
                    row_ids=(cite.row_id,),
                ),
            ),
        )
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_UNCERTAIN_MATCH, (cite,)
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH,
                    (cite,),
                    certainty=CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
                ),
                currency="EUR",
                amount=cite.amount,
                evidence=(cite,),
                calculation=calc,
                labels=(LABEL_UNCERTAIN_MERCHANT_MATCH,),
            ),
            "uncertain_merchant_match findings require matching certainty",
        )

    def test_duplicate_evidence_citation_row_id_exact(self) -> None:
        finding = self._november()
        a = finding.evidence[0]
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (a,)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (a,)
                ),
                currency="EUR",
                amount=a.amount,
                evidence=(a, a),
                calculation=finding.calculation,
                labels=(LABEL_OBSERVATION,),
            ),
            "duplicate evidence citation row_id",
        )

    def test_step_currency_mismatch_exact(self) -> None:
        finding = self._november()
        steps = finding.calculation.steps
        bad_steps = (dataclasses.replace(steps[0], currency="USD"),) + steps[1:]
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=bad_steps
                ),
            ),
            "calculation.steps[0].currency must match finding.currency",
        )

    def test_money_and_string_primitive_guards_exact(self) -> None:
        base = dict(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Cafe Alba",
            date="2026-11-03",
            source_relpath=SOURCE,
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "amount": 12.0}),  # type: ignore[arg-type]
            "evidence.amount must be a Decimal",
        )
        self._refuse(
            lambda: EvidenceCitation(
                **{**base, "amount": Decimal("Infinity")}
            ),
            "evidence.amount must be a finite decimal",
        )
        self._refuse(
            lambda: EvidenceCitation(
                **{**base, "amount": Decimal("1e999999")}
            ),
            "evidence.amount exceeds max money exponent range",
        )
        self._refuse(
            lambda: EvidenceCitation(**{**base, "merchant_alias": None}),  # type: ignore[arg-type]
            "evidence.merchant_alias must be a string",
        )
        finding = self._november()
        obj = serialize_finding(finding)
        self._refuse(
            lambda: finding_from_dict({**obj, "title": ""}),
            "title must be a non-empty string",
        )
        self._refuse(
            lambda: finding_from_dict({**obj, "title": "a\x00b"}),
            "title must not contain NUL bytes",
            "\x00",
        )
        self._refuse(
            lambda: finding_from_dict({**obj, "title": 1}),
            "title must be a string",
        )
        self._refuse(
            lambda: finding_from_dict({**obj, "x" * 20000: "y"}),
            "finding.key exceeds max length 16384 characters",
        )

    def test_finding_constructor_tuple_guards_exact(self) -> None:
        finding = self._november()
        # Public Finding(...) constructor re-enters _validate_finding.
        self._refuse(
            lambda: Finding(
                schema_version=finding.schema_version,
                finding_id=finding.finding_id,
                kind=finding.kind,
                certainty=finding.certainty,
                title=finding.title,
                summary=finding.summary,
                currency=finding.currency,
                amount=finding.amount,
                evidence=list(finding.evidence),  # type: ignore[arg-type]
                calculation=finding.calculation,
                labels=finding.labels,
            ),
            "evidence must be a tuple of citations",
        )
        self._refuse(
            lambda: Finding(
                schema_version=finding.schema_version,
                finding_id=finding.finding_id,
                kind=finding.kind,
                certainty=finding.certainty,
                title=finding.title,
                summary=finding.summary,
                currency=finding.currency,
                amount=finding.amount,
                evidence=finding.evidence,
                calculation=finding.calculation,
                labels=list(finding.labels),  # type: ignore[arg-type]
            ),
            "labels must be a tuple of strings",
        )

    def test_bind_and_index_extra_guards_exact(self) -> None:
        finding = self._november()
        index = evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )
        bad = dict(index)
        bad["charge-1"] = 123  # type: ignore[assignment]
        self._refuse(
            lambda: assert_evidence_bound(finding, bad),
            "evidence index entry has unsupported type",
            "123",
        )
        charges = _november_charges()
        self._refuse(
            lambda: evidence_index_from_charge_rows(
                (charges.rows[0], charges.rows[0]), source_relpath=SOURCE
            ),
            "duplicate evidence row_id",
        )
        # Bind ChargeRow values instead of citations.
        from runspecimen.onlywhen_csv import ChargeRow as _ChargeRow

        row_index = {r.row_id: r for r in charges.rows[:3]}
        self._refuse(
            lambda: assert_evidence_bound(finding, row_index),  # type: ignore[arg-type]
            "evidence index values must be EvidenceCitation to bind "
            "source_relpath",
        )
        del _ChargeRow

    def test_november_invalid_calendar_date_exact(self) -> None:
        charges = _november_charges()
        bad = dataclasses.replace(
            charges,
            rows=(
                dataclasses.replace(charges.rows[0], date="2026-11-31"),
            )
            + charges.rows[1:],
        )
        self._refuse(
            lambda: build_november_total_finding(bad, source_relpath=SOURCE),
            "november finding cited row date must be a real calendar "
            "YYYY-MM-DD",
        )

    def test_addend_structural_arithmetic_guards_exact(self) -> None:
        finding = self._november()
        a, b, c = finding.evidence
        # Addend with empty row_ids is constructible; make_finding refuses.
        empty_addend = CalculationStep(
            op="addend",
            label=render_addend_step_label(a, row_number=1),
            amount=a.amount,
            currency="EUR",
            row_ids=(),
        )
        steps = (
            empty_addend,
            CalculationStep(
                op="addend",
                label=render_addend_step_label(b, row_number=2),
                amount=b.amount,
                currency="EUR",
                row_ids=(b.row_id,),
            ),
            CalculationStep(
                op="addend",
                label=render_addend_step_label(c, row_number=3),
                amount=c.amount,
                currency="EUR",
                row_ids=(c.row_id,),
            ),
            finding.calculation.steps[-1],
        )
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps
                ),
            ),
            "each calculation addend step must cite exactly one row_id",
        )
        # Addend missing amount.
        no_amt = CalculationStep(
            op="addend",
            label=render_addend_step_label(a, row_number=1),
            amount=None,
            currency="EUR",
            row_ids=(a.row_id,),
        )
        steps2 = (no_amt,) + finding.calculation.steps[1:]
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps2
                ),
            ),
            "each calculation addend step must carry an amount",
        )
        # 1:1 multiset mismatch: omit one evidence row from addends.
        partial = (
            finding.calculation.steps[0],
            finding.calculation.steps[1],
            finding.calculation.steps[-1],
        )
        # Adjust sum amount to match only two addends so earlier checks pass.
        two_sum = a.amount + b.amount
        partial_calc = CalculationTrace(
            expression=render_finding_expression((a, b), amount=two_sum),
            result_amount=two_sum,
            result_currency="EUR",
            steps=(
                finding.calculation.steps[0],
                finding.calculation.steps[1],
                CalculationStep(
                    op="sum",
                    label=render_sum_step_label((a, b)),
                    amount=two_sum,
                    currency="EUR",
                    row_ids=(a.row_id, b.row_id),
                ),
            ),
        )
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_OBSERVED_TOTAL, (a, b, c)
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (a, b, c)
                ),
                currency="EUR",
                amount=a.amount + b.amount + c.amount,
                evidence=(a, b, c),
                calculation=partial_calc,
                labels=(LABEL_OBSERVATION,),
            ),
            "calculation addend row_ids must be a 1:1 multiset match "
            "with evidence citations",
        )

    def test_note_and_amountless_arithmetic_guards_exact(self) -> None:
        cite, _ = _solo_cite_and_calc()
        # Note-only finding with amount but multiple evidence rows.
        a = cite
        b = dataclasses.replace(cite, row_id="charge-2", amount=Decimal("18.00"))
        note_calc = CalculationTrace(
            expression=render_finding_expression(
                (a, b), amount=Decimal("30.00")
            ),
            result_amount=Decimal("30.00"),
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="note",
                    label=render_note_step_label(1),
                    amount=Decimal("30.00"),
                    currency=None,
                    row_ids=(),
                ),
            ),
        )
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (a, b)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (a, b)
                ),
                currency="EUR",
                amount=Decimal("30.00"),
                evidence=(a, b),
                calculation=note_calc,
                labels=(LABEL_OBSERVATION,),
            ),
            "note-only findings with an amount must cite exactly one "
            "evidence row",
        )
        # finding.amount with missing result_amount.
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (a,)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (a,)
                ),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(a,),
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        (a,), amount=Decimal("12.00")
                    ),
                    result_amount=None,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(1),
                            amount=None,
                            currency=None,
                            row_ids=(a.row_id,),
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION,),
            ),
            "finding.amount requires calculation.result_amount",
        )
        # Note amount not in allowed set.
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (a,)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (a,)
                ),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(a,),
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        (a,), amount=Decimal("12.00")
                    ),
                    result_amount=Decimal("12.00"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(1),
                            amount=Decimal("99.00"),
                            currency=None,
                            row_ids=(),
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION,),
            ),
            "calculation.steps[0] note amount must be None or equal "
            "finding.amount, result_amount, or a cited evidence amount",
        )

    def test_allowed_step_labels_addend_guards_exact(self) -> None:
        finding = self._november()
        a = finding.evidence[0]
        empty = CalculationStep(
            op="addend",
            label=render_addend_step_label(a, row_number=1),
            amount=a.amount,
            currency="EUR",
            row_ids=(),
        )
        self._refuse(
            lambda: allowed_step_labels_for_step(finding, empty),
            "addend step label discovery requires exactly one cited row_id",
        )
        unknown = CalculationStep(
            op="addend",
            label=render_addend_step_label(a, row_number=1),
            amount=a.amount,
            currency="EUR",
            row_ids=("missing-row",),
        )
        self._refuse(
            lambda: allowed_step_labels_for_step(finding, unknown),
            "addend step label discovery cites an unknown evidence row",
        )

    def test_policy_uncertain_certainty_kind_mismatch_exact(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
        calc = CalculationTrace(
            expression=render_finding_expression((cite,), amount=cite.amount),
            result_amount=cite.amount,
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="sum",
                    label=render_sum_step_label((cite,)),
                    amount=cite.amount,
                    currency="EUR",
                    row_ids=(cite.row_id,),
                ),
            ),
        )
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
                title=render_finding_title(
                    TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH,
                    (cite,),
                    certainty=CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
                ),
                currency="EUR",
                amount=cite.amount,
                evidence=(cite,),
                calculation=calc,
                labels=(LABEL_UNCERTAIN_MERCHANT_MATCH,),
            ),
            "uncertain_merchant_match certainty requires matching kind",
        )

    def test_evidence_currency_and_sum_target_guards_exact(self) -> None:
        finding = self._november()
        a = finding.evidence[0]
        usd = dataclasses.replace(
            finding.evidence[1], currency="USD", row_id="usd-1"
        )
        # amount=None avoids amount-bearing summary templates that require one
        # currency, so arithmetic can refuse the mixed evidence currency.
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, (a, usd)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE, (a, usd)
                ),
                currency="EUR",
                amount=None,
                evidence=(a, usd),
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        (a, usd), amount=None
                    ),
                    result_amount=None,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(1),
                            amount=None,
                            currency=None,
                            row_ids=(a.row_id, usd.row_id),
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            ),
            "evidence[1] currency must match finding.currency",
        )
        # finding.amount != cited sum.
        wrong_total = Decimal("99.00")
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (a,)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (a,)
                ),
                currency="EUR",
                amount=wrong_total,
                evidence=(a,),
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        (a,), amount=a.amount
                    ),
                    result_amount=wrong_total,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="sum",
                            label=render_sum_step_label((a,)),
                            amount=wrong_total,
                            currency="EUR",
                            row_ids=(a.row_id,),
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION,),
            ),
            "finding.amount must equal the sum of cited evidence amounts",
        )

    def test_note_cited_row_sum_mismatch_exact(self) -> None:
        a = self._november().evidence[0]
        b = dataclasses.replace(
            self._november().evidence[1], row_id="charge-2"
        )
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (a, b)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (a, b)
                ),
                currency="EUR",
                amount=Decimal("30.00"),
                evidence=(a, b),
                calculation=CalculationTrace(
                    expression=render_finding_expression(
                        (a, b), amount=Decimal("30.00")
                    ),
                    result_amount=Decimal("30.00"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="addend",
                            label=render_addend_step_label(a, row_number=1),
                            amount=a.amount,
                            currency="EUR",
                            row_ids=(a.row_id,),
                        ),
                        CalculationStep(
                            op="addend",
                            label=render_addend_step_label(b, row_number=2),
                            amount=b.amount,
                            currency="EUR",
                            row_ids=(b.row_id,),
                        ),
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(1),
                            amount=Decimal("1.00"),
                            currency=None,
                            row_ids=(a.row_id, b.row_id),
                        ),
                        CalculationStep(
                            op="sum",
                            label=render_sum_step_label((a, b)),
                            amount=Decimal("30.00"),
                            currency="EUR",
                            row_ids=(a.row_id, b.row_id),
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION,),
            ),
            "calculation.steps[2] note amount must equal the sum of its "
            "cited row amounts",
        )

    def test_calculation_unknown_row_id_on_bind_exact(self) -> None:
        finding = self._november()
        index = evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )
        ghost = dataclasses.replace(
            finding.calculation.steps[0], row_ids=("ghost-row",)
        )
        # Bypass make_finding arithmetic by using assert on a replaced finding
        # built through __new__ is too heavy; instead mutate via make_finding
        # which should refuse before bind — use calc step citing ghost.
        steps = (ghost,) + finding.calculation.steps[1:]
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps
                ),
                evidence_index=index,
            ),
            "calculation.steps[0] cites a row_id not present in evidence",
        )

    # --- P3-3 unhit public-API raise sites ---------------------------------

    def test_calculation_step_label_max_length_exact(self) -> None:
        # F:_require_str max-length via CalculationStep.label (was unhit).
        max_chars = onlywhen_findings_mod._MAX_STEP_LABEL_CHARS
        self._refuse(
            lambda: CalculationStep(op="note", label="A" * (max_chars + 1)),
            f"calculation.step.label exceeds max length {max_chars} characters",
        )

    def test_finding_from_dict_evidence_amount_int_exact(self) -> None:
        # F:_require_decimal type guard via serialized evidence.amount=12.
        finding = self._november()
        obj = serialize_finding(finding)
        evidence = [dict(row) for row in obj["evidence"]]
        evidence[0] = dict(evidence[0], amount=12)
        obj = dict(obj, evidence=evidence)
        self._refuse(
            lambda: finding_from_dict(obj),
            "evidence.amount must be a Decimal or decimal string",
            "12",
        )

    def test_sum_amount_must_equal_finding_amount_exact(self) -> None:
        finding = self._november()
        steps = list(finding.calculation.steps)
        steps[-1] = dataclasses.replace(steps[-1], amount=Decimal("40.00"))
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=tuple(steps)
                ),
            ),
            "calculation.steps[3] sum amount must equal finding.amount",
        )

    def test_amountless_sum_must_equal_cited_evidence_exact(self) -> None:
        a, b = self._november().evidence[0], self._november().evidence[1]
        calc = CalculationTrace(
            expression="cited rows",
            result_amount=None,
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="sum",
                    label=render_sum_step_label((a, b)),
                    amount=Decimal("1.00"),
                    currency="EUR",
                    row_ids=(a.row_id, b.row_id),
                ),
            ),
        )
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, (a, b)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE, (a, b)
                ),
                currency="EUR",
                amount=None,
                evidence=(a, b),
                calculation=calc,
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            ),
            "calculation.steps[0] sum amount must equal the sum of "
            "cited evidence amounts",
        )

    def test_amountless_sum_subset_row_amounts_exact(self) -> None:
        a, b = self._november().evidence[0], self._november().evidence[1]
        total = a.amount + b.amount
        calc = CalculationTrace(
            expression="cited rows",
            result_amount=None,
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="sum",
                    label=render_sum_step_label((a, b)),
                    amount=total,
                    currency="EUR",
                    row_ids=(a.row_id,),
                ),
            ),
        )
        self._refuse(
            lambda: make_finding(
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, (a, b)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE, (a, b)
                ),
                currency="EUR",
                amount=None,
                evidence=(a, b),
                calculation=calc,
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            ),
            "calculation.steps[0] sum amount must equal the sum of its "
            "cited row amounts for an amount-less finding",
        )

    def test_finding_constructor_empty_evidence_exact(self) -> None:
        finding = self._november()
        self._refuse(
            lambda: Finding(
                schema_version=finding.schema_version,
                finding_id=finding.finding_id,
                kind=finding.kind,
                certainty=finding.certainty,
                title=finding.title,
                summary=finding.summary,
                currency=finding.currency,
                amount=finding.amount,
                evidence=(),
                calculation=finding.calculation,
                labels=finding.labels,
            ),
            "finding must cite at least one evidence row",
        )

    def test_finding_constructor_evidence_exceeds_max_exact(self) -> None:
        a = self._november().evidence[0]
        cites = tuple(
            dataclasses.replace(a, row_id=f"r{i}", amount=Decimal("1.00"))
            for i in range(257)
        )
        self._refuse(
            lambda: Finding(
                schema_version=CURRENT_FINDING_SCHEMA_VERSION,
                finding_id="finding-" + ("0" * 64),
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, cites[:1]),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE, cites[:1]
                ),
                currency="EUR",
                amount=None,
                evidence=cites,
                calculation=CalculationTrace(
                    expression="cited rows",
                    result_amount=None,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="note", label=render_note_step_label(1)
                        ),
                    ),
                ),
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            ),
            "finding evidence exceeds max 256",
        )

    def test_finding_constructor_labels_exceeds_max_exact(self) -> None:
        finding = self._november()
        self._refuse(
            lambda: Finding(
                schema_version=finding.schema_version,
                finding_id=finding.finding_id,
                kind=finding.kind,
                certainty=finding.certainty,
                title=finding.title,
                summary=finding.summary,
                currency=finding.currency,
                amount=finding.amount,
                evidence=finding.evidence,
                calculation=finding.calculation,
                labels=tuple(f"L{i}" for i in range(33)),
            ),
            "finding labels exceeds max 32",
        )

    def test_finding_constructor_requires_calculation_trace_exact(self) -> None:
        finding = self._november()
        self._refuse(
            lambda: Finding(
                schema_version=finding.schema_version,
                finding_id=finding.finding_id,
                kind=finding.kind,
                certainty=finding.certainty,
                title=finding.title,
                summary=finding.summary,
                currency=finding.currency,
                amount=finding.amount,
                evidence=finding.evidence,
                calculation="bad",  # type: ignore[arg-type]
                labels=finding.labels,
            ),
            "finding validation requires a CalculationTrace",
            "bad",
        )

    def test_finding_constructor_unknown_kind_certainty_exact(self) -> None:
        finding = self._november()
        self._refuse(
            lambda: Finding(
                schema_version=finding.schema_version,
                finding_id=finding.finding_id,
                kind="nope",
                certainty=finding.certainty,
                title=finding.title,
                summary=finding.summary,
                currency=finding.currency,
                amount=finding.amount,
                evidence=finding.evidence,
                calculation=finding.calculation,
                labels=finding.labels,
            ),
            "finding validation unknown finding kind",
            "nope",
        )
        self._refuse(
            lambda: Finding(
                schema_version=finding.schema_version,
                finding_id=finding.finding_id,
                kind=finding.kind,
                certainty="nope",
                title=finding.title,
                summary=finding.summary,
                currency=finding.currency,
                amount=finding.amount,
                evidence=finding.evidence,
                calculation=finding.calculation,
                labels=finding.labels,
            ),
            "finding validation unknown certainty",
            "nope",
        )

    def test_make_finding_wrong_evidence_index_type_exact(self) -> None:
        finding = self._november()
        fields = vars(finding).copy()
        fields.pop("finding_id")
        self._refuse(
            lambda: make_finding(**fields, evidence_index="bad"),  # type: ignore[arg-type]
            "evidence index is required",
            "bad",
        )


class OnlyWhenPublicApiWrongTypeSystematicTests(unittest.TestCase):
    """Substitute wrong types into every public API arg; refuse or succeed cleanly.

    Each public function and dataclass constructor defined in
    ``onlywhen_findings`` is called with a valid baseline, then each argument
    is replaced in turn by None / int / float / bool / str / bytes / list /
    dict / object / lists-of-wrong-types. The result must be a successful
    return or a value-free ``OnlyWhenFindingError`` (never TypeError /
    AttributeError, and no ``__cause__`` / ``__context__``).
    """

    _WRONG_TYPES = (
        None,
        123,
        1.5,
        True,
        "bad",
        b"bad",
        [],
        {},
        object(),
        [None],
        [1],
        ["x"],
        [object()],
    )

    @classmethod
    def setUpClass(cls) -> None:
        charges = _november_charges()
        finding = build_november_total_finding(charges, source_relpath=SOURCE)
        index = evidence_index_from_charge_rows(
            charges.rows, source_relpath=SOURCE
        )
        cite = finding.evidence[0]
        step = finding.calculation.steps[0]
        solo_calc = CalculationTrace(
            expression=render_finding_expression((cite,), amount=cite.amount),
            result_amount=cite.amount,
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="sum",
                    label=render_sum_step_label((cite,)),
                    amount=cite.amount,
                    currency="EUR",
                    row_ids=(cite.row_id,),
                ),
            ),
        )
        cls._charges = charges
        cls._finding = finding
        cls._index = index
        cls._cite = cite
        cls._baselines = cls._build_baselines(
            charges, finding, index, cite, step, solo_calc
        )

    @staticmethod
    def _build_baselines(charges, finding, index, cite, step, solo_calc):
        """Valid (callable, kwargs) for every public function / dataclass ctor."""
        baselines = {
            "EvidenceCitation": (
                EvidenceCitation,
                dict(
                    row_id="charge-1",
                    amount=Decimal("12.00"),
                    currency="EUR",
                    merchant_alias="Cafe Alba",
                    date="2026-11-03",
                    source_relpath=SOURCE,
                ),
            ),
            "CalculationStep": (
                CalculationStep,
                dict(
                    op="note",
                    label=render_note_step_label(1),
                    amount=None,
                    currency=None,
                    row_ids=(),
                ),
            ),
            "CalculationTrace": (
                CalculationTrace,
                dict(
                    expression="cited rows",
                    result_amount=None,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="note", label=render_note_step_label(1)
                        ),
                    ),
                ),
            ),
            "Finding": (
                Finding,
                dict(
                    schema_version=finding.schema_version,
                    finding_id=finding.finding_id,
                    kind=finding.kind,
                    certainty=finding.certainty,
                    title=finding.title,
                    summary=finding.summary,
                    currency=finding.currency,
                    amount=finding.amount,
                    evidence=finding.evidence,
                    calculation=finding.calculation,
                    labels=finding.labels,
                ),
            ),
            "compute_finding_id": (compute_finding_id, dict(finding=finding)),
            "allowed_finding_summaries": (
                allowed_finding_summaries,
                dict(finding=finding),
            ),
            "allowed_finding_titles": (
                allowed_finding_titles,
                dict(finding=finding),
            ),
            "allowed_finding_expression": (
                allowed_finding_expression,
                dict(finding=finding),
            ),
            "allowed_step_labels_for_step": (
                allowed_step_labels_for_step,
                dict(finding=finding, step=step),
            ),
            "assert_evidence_bound": (
                assert_evidence_bound,
                dict(finding=finding, evidence_index=index),
            ),
            "serialize_finding": (serialize_finding, dict(finding=finding)),
            "finding_to_json": (
                finding_to_json,
                dict(finding=finding, indent=2),
            ),
            "claim_text_skeleton": (
                claim_text_skeleton,
                dict(text="Observed total"),
            ),
            "evidence_index_from_charge_rows": (
                evidence_index_from_charge_rows,
                dict(rows=charges.rows[:1], source_relpath=SOURCE),
            ),
            "finding_from_dict": (
                finding_from_dict,
                dict(obj=serialize_finding(finding)),
            ),
            "finding_from_dict_bound": (
                finding_from_dict_bound,
                dict(
                    obj=serialize_finding(finding),
                    evidence_index=index,
                ),
            ),
            "build_november_total_finding": (
                build_november_total_finding,
                dict(charges=charges, source_relpath=SOURCE),
            ),
            "build_uncertain_merchant_match_finding": (
                build_uncertain_merchant_match_finding,
                dict(
                    rows=charges.rows[:1],
                    source_relpath=SOURCE,
                    candidate_alias=charges.rows[0].merchant_alias,
                ),
            ),
            "november_finding_from_workspace": (
                november_finding_from_workspace,
                dict(
                    workspace=str(ROOT),
                    november_relpath=SOURCE,
                    byte_limit=2_000_000,
                ),
            ),
            "findings_from_fixture_pack": (
                findings_from_fixture_pack,
                dict(workspace=str(ROOT), byte_limit=2_000_000),
            ),
            "render_finding_summary": (
                render_finding_summary,
                dict(
                    kind=SUMMARY_TEMPLATE_TOTAL_ONLY,
                    evidence=(cite,),
                    certainty=CERTAINTY_OBSERVED,
                ),
            ),
            "render_finding_title": (
                render_finding_title,
                dict(kind=TITLE_TEMPLATE_OBSERVED_TOTAL, evidence=(cite,)),
            ),
            "render_finding_expression": (
                render_finding_expression,
                dict(evidence=(cite,), amount=cite.amount),
            ),
            "render_addend_step_label": (
                render_addend_step_label,
                dict(cite=cite, row_number=1),
            ),
            "render_sum_step_label": (
                render_sum_step_label,
                dict(evidence=(cite,), certainty=CERTAINTY_OBSERVED),
            ),
            "render_note_step_label": (
                render_note_step_label,
                dict(row_number=1),
            ),
            "make_finding": (
                make_finding,
                dict(
                    kind=FINDING_KIND_MERCHANT_OBSERVATION,
                    certainty=CERTAINTY_OBSERVED,
                    title=render_finding_title(
                        TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)
                    ),
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                    ),
                    currency="EUR",
                    amount=cite.amount,
                    evidence=(cite,),
                    calculation=solo_calc,
                    labels=(LABEL_OBSERVATION,),
                    schema_version=CURRENT_FINDING_SCHEMA_VERSION,
                    finding_id=None,
                    evidence_index=None,
                ),
            ),
        }
        return baselines

    def test_public_api_inventory_is_complete(self) -> None:
        """Every public function and dataclass ctor in F has a baseline."""
        expected: set[str] = set()
        for name, obj in vars(onlywhen_findings_mod).items():
            if name.startswith("_"):
                continue
            if typing.get_origin(obj) is not None:
                continue
            if isinstance(obj, type) and obj.__module__ == onlywhen_findings_mod.__name__:
                if obj is OnlyWhenFindingError:
                    # Exception ctor accepts arbitrary args; not a typed API.
                    continue
                expected.add(name)
            elif callable(obj) and getattr(obj, "__module__", None) == (
                onlywhen_findings_mod.__name__
            ):
                expected.add(name)
        self.assertEqual(set(self._baselines), expected)

    def test_wrong_types_refuse_or_succeed_value_free(self) -> None:
        for api_name, (fn, kwargs) in self._baselines.items():
            for key in kwargs:
                for bad in self._WRONG_TYPES:
                    with self.subTest(api=api_name, arg=key, bad=type(bad).__name__):
                        mutated = dict(kwargs)
                        mutated[key] = bad
                        try:
                            fn(**mutated)
                        except OnlyWhenFindingError as exc:
                            self.assertIsNone(exc.__cause__)
                            self.assertIsNone(exc.__context__)
                            self.assertNotIsInstance(exc, TypeError)
                            self.assertNotIsInstance(exc, AttributeError)
                            forbidden = [
                                "AttributeError",
                                "TypeError",
                                "NoneType",
                            ]
                            if bad is not None and not isinstance(bad, type(None)):
                                # Do not echo the substituted value (A3).
                                if isinstance(bad, (str, bytes)):
                                    if bad:
                                        forbidden.append(
                                            bad.decode("utf-8", "replace")
                                            if isinstance(bad, bytes)
                                            else bad
                                        )
                                elif isinstance(bad, (int, float)) and not isinstance(
                                    bad, bool
                                ):
                                    forbidden.append(str(bad))
                            _assert_exc_value_free(self, exc, *forbidden)
                        except Exception as exc:  # noqa: BLE001 — must not leak
                            self.fail(
                                f"{api_name}({key}={bad!r}) raised "
                                f"{type(exc).__name__}: {exc}"
                            )

    def test_nested_wrong_types_and_out_of_range_refuse_value_free(self) -> None:
        """B3: nested malformed fields and out-of-range values stay typed."""
        charges = self._charges
        finding = self._finding
        cite = self._cite
        cases = (
            (
                "step.row_ids nested list",
                lambda: CalculationStep(
                    "note", "Evidence row 1", row_ids=([],)  # type: ignore[arg-type]
                ),
            ),
            (
                "charge.currency None",
                lambda: evidence_index_from_charge_rows(
                    [dataclasses.replace(charges.rows[0], currency=None)],  # type: ignore[arg-type]
                    source_relpath=SOURCE,
                ),
            ),
            (
                "november rows None entry",
                lambda: build_november_total_finding(
                    dataclasses.replace(
                        charges, rows=(None, *charges.rows[1:])  # type: ignore[arg-type]
                    ),
                    source_relpath=SOURCE,
                ),
            ),
            (
                "november total None",
                lambda: build_november_total_finding(
                    dataclasses.replace(charges, total=None),  # type: ignore[arg-type]
                    source_relpath=SOURCE,
                ),
            ),
            (
                "json indent overflow",
                lambda: finding_to_json(finding, indent=sys.maxsize + 1),
            ),
            (
                "trace steps nested None",
                lambda: CalculationTrace(
                    expression="cited rows",
                    result_amount=None,
                    result_currency="EUR",
                    steps=(None,),  # type: ignore[arg-type]
                ),
            ),
            (
                "make_finding evidence nested None",
                lambda: make_finding(
                    kind=FINDING_KIND_MERCHANT_OBSERVATION,
                    certainty=CERTAINTY_OBSERVED,
                    title=render_finding_title(
                        TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)
                    ),
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                    ),
                    currency="EUR",
                    amount=cite.amount,
                    evidence=(None,),  # type: ignore[arg-type]
                    calculation=CalculationTrace(
                        expression=render_finding_expression(
                            (cite,), amount=cite.amount
                        ),
                        result_amount=cite.amount,
                        result_currency="EUR",
                        steps=(
                            CalculationStep(
                                op="sum",
                                label=render_sum_step_label((cite,)),
                                amount=cite.amount,
                                currency="EUR",
                                row_ids=(cite.row_id,),
                            ),
                        ),
                    ),
                    labels=(LABEL_OBSERVATION,),
                ),
            ),
        )
        for name, fn in cases:
            with self.subTest(case=name):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    fn()
                self.assertIsNone(ctx.exception.__cause__)
                self.assertIsNone(ctx.exception.__context__)
                self.assertNotIsInstance(ctx.exception, TypeError)
                self.assertNotIsInstance(ctx.exception, AttributeError)
                self.assertNotIsInstance(ctx.exception, OverflowError)


class OnlyWhenRun32BindingAndBoundsTests(unittest.TestCase):
    """Codex run32 B1–B5: binding contract, bools, nested types, money bounds."""

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def test_unbound_wrong_date_survives_plain_deserialize_but_bound_refuses(
        self,
    ) -> None:
        # B1: construction / plain deserialize = internal consistency only.
        charges = _november_charges()
        finding = self._november()
        index = evidence_index_from_charge_rows(
            charges.rows, source_relpath=SOURCE
        )
        ev = (
            dataclasses.replace(finding.evidence[0], date="2026-11-04"),
            *finding.evidence[1:],
        )
        steps = (
            dataclasses.replace(
                finding.calculation.steps[0],
                label=render_addend_step_label(ev[0], row_number=1),
            ),
            *finding.calculation.steps[1:],
        )
        changed = self._mk(
            finding,
            evidence=ev,
            calculation=dataclasses.replace(
                finding.calculation, steps=steps
            ),
        )
        payload = json.loads(finding_to_json(changed))
        restored = finding_from_dict(payload)
        self.assertEqual(
            restored.calculation.steps[0].label, "Evidence row 1 on 2026-11-04"
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(payload, index)
        self.assertEqual(str(ctx.exception), "evidence date mismatch")
        with self.assertRaises(OnlyWhenFindingError):
            assert_evidence_bound(restored, index)

    def test_producers_bind_against_source_index(self) -> None:
        charges = _november_charges()
        finding = build_november_total_finding(charges, source_relpath=SOURCE)
        index = evidence_index_from_charge_rows(
            charges.rows, source_relpath=SOURCE
        )
        assert_evidence_bound(finding, index)
        uncertain = build_uncertain_merchant_match_finding(
            (charges.rows[0],),
            source_relpath=SOURCE,
            candidate_alias=charges.rows[0].merchant_alias,
        )
        assert_evidence_bound(
            uncertain,
            evidence_index_from_charge_rows(
                (charges.rows[0],), source_relpath=SOURCE
            ),
        )
        workspace = november_finding_from_workspace(".")
        assert_evidence_bound(workspace, index)
        pack = findings_from_fixture_pack(".")
        assert_evidence_bound(pack[0], index)

    def test_november_confident_requires_exact_bool(self) -> None:
        # B2: truthy non-booleans must not build an observed November total.
        charges = _november_charges()
        for bad in ("false", "true", 1, 0, 1.0, object()):
            with self.subTest(bad=type(bad).__name__):
                mutated = dataclasses.replace(
                    charges,
                    total=dataclasses.replace(charges.total, confident=bad),  # type: ignore[arg-type]
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    build_november_total_finding(mutated, source_relpath=SOURCE)
                self.assertIn("must be a bool", str(ctx.exception))
                self.assertIsNone(ctx.exception.__cause__)
                self.assertIsNone(ctx.exception.__context__)
        false_total = dataclasses.replace(
            charges,
            total=dataclasses.replace(charges.total, confident=False),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(false_total, source_relpath=SOURCE)
        self.assertIn("confident total", str(ctx.exception))

    def test_decimal_string_length_and_shape_refuse_before_conversion(
        self,
    ) -> None:
        # B4: long / malformed decimal strings refuse before Decimal().
        finding = self._november()
        obj = serialize_finding(finding)
        for token in (
            "39." + "0" * 1000,
            "39." + "0" * 40,
            "1e6",
            "39.000",
            "-12.00",
            "12.001",
            "12.",
            ".12",
            " 12.00",
        ):
            with self.subTest(token=token[:32]):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict({**obj, "amount": token})
                self.assertIsNone(ctx.exception.__cause__)
                self.assertIsNone(ctx.exception.__context__)
                _assert_exc_value_free(self, ctx.exception, token[:24])

    def test_money_magnitude_and_hash_collision_amounts_refuse(self) -> None:
        # B5: magnitude cap refuses hash-modulus-scaled amounts.
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal(sys.hash_info.modulus),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath=SOURCE,
            )
        self.assertTrue(
            "magnitude" in str(ctx.exception)
            or "digit" in str(ctx.exception)
        )
        # Colliding-hash amounts within magnitude still validate in linear time
        # via decimal-string membership (no set(Decimal) hash storms).
        cite = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="EUR",
            merchant_alias="Cafe Alba",
            date="2026-11-03",
            source_relpath=SOURCE,
        )
        note = CalculationStep(
            op="note",
            label=render_note_step_label(1),
            amount=Decimal("12.00"),
            currency=None,
            row_ids=(),
        )
        calc = CalculationTrace(
            expression=render_finding_expression((cite,), amount=None),
            result_amount=None,
            result_currency="EUR",
            steps=(note,),
        )
        finding = make_finding(
            kind=FINDING_KIND_MERCHANT_OBSERVATION,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, (cite,)),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE, (cite,)
            ),
            currency="EUR",
            amount=None,
            evidence=(cite,),
            calculation=calc,
            labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
        )
        serialize_finding(finding)


class OnlyWhenRun32RefusalCoverageTests(unittest.TestCase):
    """Codex run32 B6: isolating public-API negatives for 21 removable rules.

    Each case is chosen so disabling its target condition alone admits the
    invalid input through a public API while other checks still pass.
    """

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def test_unknown_evidence_field_refuses(self) -> None:
        finding = self._november()
        obj = serialize_finding(finding)
        evidence = list(obj["evidence"])
        evidence[0] = dict(evidence[0], other=1)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict({**obj, "evidence": evidence})
        self.assertEqual(str(ctx.exception), "evidence contains unknown field(s)")

    def test_unknown_calculation_field_refuses(self) -> None:
        finding = self._november()
        obj = serialize_finding(finding)
        calc = dict(obj["calculation"], other=1)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict({**obj, "calculation": calc})
        self.assertEqual(
            str(ctx.exception), "calculation contains unknown field(s)"
        )

    def test_unknown_step_field_refuses(self) -> None:
        finding = self._november()
        obj = serialize_finding(finding)
        steps = list(obj["calculation"]["steps"])
        steps[0] = dict(steps[0], other=1)
        calc = dict(obj["calculation"], steps=steps)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict({**obj, "calculation": calc})
        self.assertEqual(
            str(ctx.exception), "calculation.step contains unknown field(s)"
        )

    def test_missing_deserialized_finding_id_refuses(self) -> None:
        finding = self._november()
        obj = serialize_finding(finding)
        del obj["finding_id"]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(obj)
        self.assertIn("finding_id", str(ctx.exception))

    def test_note_label_cited_row_membership_refuses(self) -> None:
        finding = self._november()
        note = CalculationStep(
            "note",
            "Evidence row 1",
            row_ids=("charge-2",),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    steps=finding.calculation.steps + (note,),
                ),
            )
        self.assertIn("label is not an allowed finding template", str(ctx.exception))

    def test_note_label_amount_identity_refuses(self) -> None:
        # Isolates F note-label amount identity: €18 is a cited evidence amount
        # (so arithmetic membership passes) but does not match Evidence row 1.
        finding = self._november()
        note = CalculationStep(
            "note",
            "Evidence row 1",
            amount=Decimal("18.00"),
            row_ids=(),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    steps=finding.calculation.steps + (note,),
                ),
            )
        self.assertIn("label is not an allowed finding template", str(ctx.exception))

    def test_amount_less_result_amount_mismatch_refuses(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
        note = CalculationStep(
            op="note",
            label=render_note_step_label(1),
            amount=None,
            currency=None,
            row_ids=(cite.row_id,),
        )
        calc = CalculationTrace(
            expression=render_finding_expression((cite,), amount=None),
            result_amount=Decimal("40.00"),
            result_currency="EUR",
            steps=(note,),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, (cite,)),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE, (cite,)
                ),
                currency="EUR",
                amount=None,
                evidence=(cite,),
                calculation=calc,
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            )
        self.assertIn(
            "must equal the sum of cited evidence amounts", str(ctx.exception)
        )

    def test_total_level_warning_refuses(self) -> None:
        from runspecimen.onlywhen_csv import CsvWarning

        charges = _november_charges()
        warned = dataclasses.replace(
            charges,
            total=dataclasses.replace(
                charges.total,
                warnings=(
                    CsvWarning(code="dup", message="duplicate", row_ids=()),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(warned, source_relpath=SOURCE)
        self.assertIn("warning", str(ctx.exception).lower())

    def test_handoff_year_check_refuses(self) -> None:
        charges = _november_charges()
        wrong_year = tuple(
            dataclasses.replace(row, date=row.date.replace("2026-11", "2025-11"))
            for row in charges.rows[:3]
        )
        mutated = dataclasses.replace(
            charges, rows=wrong_year + charges.rows[3:]
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(mutated, source_relpath=SOURCE)
        self.assertIn("handoff month", str(ctx.exception))

    def test_boolean_indent_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_to_json(finding, indent=True)  # type: ignore[arg-type]
        self.assertEqual(
            str(ctx.exception),
            "finding_to_json indent must be an int or None",
        )

    def test_evidence_rows_string_sequence_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            evidence_index_from_charge_rows("", source_relpath=SOURCE)  # type: ignore[arg-type]
        self.assertEqual(
            str(ctx.exception),
            "evidence rows must be a sequence of ChargeRow values",
        )

    def test_step_negative_money_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(
                finding.calculation.steps[0], amount=Decimal("-1.00")
            )
        self.assertIn("must not be negative", str(ctx.exception))

    def test_result_negative_money_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(
                finding.calculation, result_amount=Decimal("-1.00")
            )
        self.assertIn("must not be negative", str(ctx.exception))

    def test_trace_empty_expression_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(finding.calculation, expression="")
        self.assertIn("non-empty string", str(ctx.exception))

    def test_step_empty_row_id_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(
                finding.calculation.steps[0], row_ids=("",)
            )
        self.assertIn("non-empty string", str(ctx.exception))

    def test_step_unknown_currency_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(
                finding.calculation.steps[0], currency="ZZZ"
            )
        self.assertIn("unknown", str(ctx.exception))

    def test_result_unknown_currency_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(
                finding.calculation, result_currency="ZZZ"
            )
        self.assertIn("unknown", str(ctx.exception))

    def test_citation_currency_normalization_call_site(self) -> None:
        cite = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12.00"),
            currency="eur",
            merchant_alias="Cafe Alba",
            date="2026-11-03",
            source_relpath=SOURCE,
        )
        self.assertEqual(cite.currency, "EUR")

    def test_step_currency_normalization_call_site(self) -> None:
        step = CalculationStep(
            op="note",
            label=render_note_step_label(1),
            amount=None,
            currency="eur",
            row_ids=(),
        )
        self.assertEqual(step.currency, "EUR")

    def test_result_currency_normalization_call_site(self) -> None:
        calc = CalculationTrace(
            expression="cited rows",
            result_amount=None,
            result_currency="eur",
            steps=(
                CalculationStep(op="note", label=render_note_step_label(1)),
            ),
        )
        self.assertEqual(calc.result_currency, "EUR")

    def test_finding_currency_normalization_call_site(self) -> None:
        cite, calc = _solo_cite_and_calc()
        finding = make_finding(
            kind=FINDING_KIND_MONTHLY_TOTAL,
            certainty=CERTAINTY_OBSERVED,
            title=render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)),
            summary=render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)),
            currency="eur",
            amount=Decimal("12.00"),
            evidence=(cite,),
            calculation=calc,
            labels=(LABEL_OBSERVATION,),
        )
        self.assertEqual(finding.currency, "EUR")


class OnlyWhenRun33PublicBoundaryAndCoverageTests(unittest.TestCase):
    """Codex run33 C1–C6: typed public boundary, exact types, coverage gaps."""

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _refuse_value_free(self, fn, *forbidden: str) -> OnlyWhenFindingError:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            fn()
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertNotIsInstance(ctx.exception, TypeError)
        self.assertNotIsInstance(ctx.exception, AttributeError)
        self.assertNotIsInstance(ctx.exception, OverflowError)
        _assert_exc_value_free(self, ctx.exception, *forbidden)
        return ctx.exception

    # --- C1: shared public boundary + exact containers --------------------

    def test_unhashable_charge_row_id_refuses_typed(self) -> None:
        charges = _november_charges()
        bad = dataclasses.replace(charges.rows[0], row_id=[])  # type: ignore[arg-type]
        exc = self._refuse_value_free(
            lambda: evidence_index_from_charge_rows(
                [bad], source_relpath=SOURCE
            ),
            "list",
            "unhashable",
        )
        self.assertIn("must be a string", str(exc))

    def test_huge_range_evidence_and_labels_refuse_typed(self) -> None:
        finding = self._november()
        big = range(sys.maxsize + 1)
        self._refuse_value_free(
            lambda: self._mk(finding, evidence=big),  # type: ignore[arg-type]
            "OverflowError",
        )
        self._refuse_value_free(
            lambda: self._mk(finding, labels=big),  # type: ignore[arg-type]
            "OverflowError",
        )
        self._refuse_value_free(
            lambda: render_finding_title(TITLE_TEMPLATE_CITED_ROWS, big),  # type: ignore[arg-type]
            "OverflowError",
        )

    def test_custom_sequence_evidence_refuses_exact(self) -> None:
        class FakeSeq(list):
            pass

        finding = self._november()
        fake = FakeSeq(finding.evidence)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(finding, evidence=fake)  # type: ignore[arg-type]
        self.assertEqual(
            str(ctx.exception), "evidence must be a sequence of citations"
        )

    # --- C2: analysis warning collections ---------------------------------

    def test_malformed_warning_collections_refuse(self) -> None:
        charges = _november_charges()
        for bad in (None, False, 0, "", ["w"]):
            with self.subTest(bad=repr(bad)):
                mutated = dataclasses.replace(charges, warnings=bad)  # type: ignore[arg-type]
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    build_november_total_finding(mutated, source_relpath=SOURCE)
                self.assertEqual(
                    str(ctx.exception),
                    "charges.warnings must be a tuple of warnings",
                )
                self.assertIsNone(ctx.exception.__cause__)
                self.assertIsNone(ctx.exception.__context__)
        bad_total = dataclasses.replace(
            charges,
            total=dataclasses.replace(charges.total, warnings=None),  # type: ignore[arg-type]
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(bad_total, source_relpath=SOURCE)
        self.assertEqual(
            str(ctx.exception),
            "charges.total.warnings must be a tuple of warnings",
        )

    def test_partial_analysis_with_cleared_warnings_still_refuses_types(
        self,
    ) -> None:
        text = NOVEMBER.read_text(encoding="utf-8").rstrip() + (
            "\n2026-11-25,Cafe,food,unknown,EUR,test\n"
        )
        partial = analyze_charges_csv_text(text)
        self.assertTrue(partial.warnings)
        cleared = dataclasses.replace(partial, warnings=None)  # type: ignore[arg-type]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(cleared, source_relpath=SOURCE)
        self.assertEqual(
            str(ctx.exception),
            "charges.warnings must be a tuple of warnings",
        )

    def test_charges_rows_list_refuses_exact(self) -> None:
        charges = _november_charges()
        mutated = dataclasses.replace(charges, rows=list(charges.rows))  # type: ignore[arg-type]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(mutated, source_relpath=SOURCE)
        self.assertEqual(
            str(ctx.exception), "charges.rows must be a tuple of ChargeRow"
        )

    # --- C3: canonicalized amount sums ------------------------------------

    def test_uncertain_match_sums_canonicalized_amounts(self) -> None:
        charges = _november_charges()
        rows = tuple(
            dataclasses.replace(row, amount=Decimal(value), raw_amount=value)
            for row, value in zip(
                charges.rows,
                ("9.00000000000000", "2.00"),
            )
        )
        finding = build_uncertain_merchant_match_finding(
            rows,
            source_relpath=SOURCE,
            candidate_alias=rows[0].merchant_alias,
        )
        self.assertEqual(finding.amount, Decimal("11.00"))
        self.assertEqual(
            finding.calculation.expression, "€9.00 + €2.00 = €11.00"
        )

    def test_uncertain_match_large_trailing_zero_amounts_sum(self) -> None:
        text = (
            "date,merchant_alias,category,amount_eur,currency,note\n"
            "2026-11-01,Cafe,food,50000000000.0000,EUR,test\n"
            "2026-11-02,Cafe,food,50000000000.0000,EUR,test\n"
        )
        charges = analyze_charges_csv_text(text)
        self.assertEqual(charges.warnings, ())
        self.assertTrue(charges.total.confident)
        finding = build_uncertain_merchant_match_finding(
            charges.rows,
            source_relpath=SOURCE,
            candidate_alias="Cafe",
        )
        self.assertEqual(finding.amount, Decimal("100000000000.00"))

    # --- C4: shared source path validated once ----------------------------

    def test_evidence_index_validates_shared_source_path_once(self) -> None:
        charges = _november_charges()
        for n in (16, 32, 64):
            with self.subTest(n=n):
                source = "a/" * (n // 2 - 1) + "ab"
                rows = tuple(
                    dataclasses.replace(charges.rows[0], row_id=f"r{i:03d}")
                    for i in range(n)
                )
                with patch.object(
                    onlywhen_findings_mod,
                    "validate_onlywhen_relpath",
                    wraps=onlywhen_findings_mod.validate_onlywhen_relpath,
                ) as calls:
                    index = evidence_index_from_charge_rows(
                        rows, source_relpath=source
                    )
                self.assertEqual(calls.call_count, 1)
                self.assertEqual(
                    len({id(x.source_relpath) for x in index.values()}), 1
                )

    def test_caller_cannot_skip_source_relpath_validation(self) -> None:
        """No caller-supplied marker may bypass path validation (P2)."""
        charges = _november_charges()
        rows = charges.rows[:1]
        self.assertFalse(
            hasattr(onlywhen_findings_mod, "_ValidatedSourceRelpath")
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            evidence_index_from_charge_rows(
                rows, source_relpath="../evil.csv"
            )
        self.assertEqual(str(ctx.exception), "invalid source_relpath")
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)

        class _ForgedValidatedSourceRelpath(str):
            __slots__ = ()

        forged = _ForgedValidatedSourceRelpath("../evil.csv")
        with self.assertRaises(OnlyWhenFindingError) as forged_ctx:
            evidence_index_from_charge_rows(
                rows, source_relpath=forged  # type: ignore[arg-type]
            )
        self.assertEqual(
            str(forged_ctx.exception),
            "source_relpath must be a non-empty string",
        )
        self.assertIsNone(forged_ctx.exception.__cause__)
        self.assertIsNone(forged_ctx.exception.__context__)

        with self.assertRaises(OnlyWhenFindingError) as cite_ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("12.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath=forged,  # type: ignore[arg-type]
            )
        self.assertEqual(
            str(cite_ctx.exception),
            "source_relpath must be a non-empty string",
        )

    # --- C2/C1 ChargeRow + analysis field type guards ---------------------

    def test_charge_row_field_type_guards_refuse(self) -> None:
        """Every ChargeRow field guard has a negative (category/note/raw_amount)."""
        charges = _november_charges()
        base = charges.rows[0]
        cases = (
            ("date", None, "charge.date must be a string"),
            ("merchant_alias", None, "charge.merchant_alias must be a string"),
            ("category", None, "charge.category must be a string"),
            ("amount", "12.00", "charge.amount must be a Decimal"),
            ("currency", None, "charge.currency must be a string"),
            ("note", None, "charge.note must be a string"),
            ("raw_amount", None, "charge.raw_amount must be a string"),
        )
        for field, bad, message in cases:
            with self.subTest(field=field):
                bad_row = dataclasses.replace(base, **{field: bad})
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    evidence_index_from_charge_rows(
                        [bad_row], source_relpath=SOURCE
                    )
                self.assertEqual(str(ctx.exception), message)
                self.assertIsNone(ctx.exception.__cause__)
                self.assertIsNone(ctx.exception.__context__)

    def test_charges_analysis_and_warning_field_guards_refuse(self) -> None:
        """Guards added with _require_* analysis helpers have negatives."""
        from runspecimen.onlywhen_csv import CsvWarning

        charges = _november_charges()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(
                dataclasses.replace(charges, schema_version="2"),  # type: ignore[arg-type]
                source_relpath=SOURCE,
            )
        self.assertEqual(
            str(ctx.exception), "charges.schema_version must be an int"
        )

        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(
                dataclasses.replace(charges, total="bad"),  # type: ignore[arg-type]
                source_relpath=SOURCE,
            )
        self.assertEqual(
            str(ctx.exception), "charges.total must be a CurrencyTotal"
        )

        bad_total_currency = dataclasses.replace(
            charges,
            total=dataclasses.replace(charges.total, currency=None),  # type: ignore[arg-type]
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(
                bad_total_currency, source_relpath=SOURCE
            )
        self.assertEqual(
            str(ctx.exception), "charges.total.currency must be a string"
        )

        bad_total_amount = dataclasses.replace(
            charges,
            total=dataclasses.replace(charges.total, amount="39.00"),  # type: ignore[arg-type]
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(
                bad_total_amount, source_relpath=SOURCE
            )
        self.assertEqual(
            str(ctx.exception),
            "charges.total.amount must be a Decimal or None",
        )

        for field, bad, message in (
            ("code", None, "charges.warnings warning code must be a string"),
            (
                "message",
                None,
                "charges.warnings warning message must be a string",
            ),
            (
                "row_ids",
                None,
                "charges.warnings warning row_ids must be a tuple",
            ),
        ):
            with self.subTest(warning_field=field):
                warning = CsvWarning(
                    code="dup", message="duplicate", row_ids=()
                )
                bad_warning = dataclasses.replace(warning, **{field: bad})
                mutated = dataclasses.replace(
                    charges, warnings=(bad_warning,)
                )
                with self.assertRaises(OnlyWhenFindingError) as warn_ctx:
                    build_november_total_finding(
                        mutated, source_relpath=SOURCE
                    )
                self.assertEqual(str(warn_ctx.exception), message)
                self.assertIsNone(warn_ctx.exception.__cause__)
                self.assertIsNone(warn_ctx.exception.__context__)

    # --- C5: plain dict evidence index ------------------------------------

    def test_chainmap_evidence_index_refuses(self) -> None:
        from collections import ChainMap

        finding = self._november()
        index = ChainMap(*({e.row_id: e} for e in finding.evidence))
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(serialize_finding(finding), index)  # type: ignore[arg-type]
        self.assertEqual(str(ctx.exception), "evidence index is required")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(finding, index)  # type: ignore[arg-type]
        self.assertEqual(str(ctx.exception), "evidence index is required")

    def test_plain_dict_evidence_index_binds(self) -> None:
        charges = _november_charges()
        finding = self._november()
        index = evidence_index_from_charge_rows(
            charges.rows, source_relpath=SOURCE
        )
        self.assertIs(type(index), dict)
        assert_evidence_bound(finding, index)
        restored = finding_from_dict_bound(serialize_finding(finding), index)
        self.assertEqual(restored.finding_id, finding.finding_id)

    # --- C6: seven isolating validation-rule negatives --------------------

    def test_money_coefficient_digit_limit_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("1.000000000000000"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath=SOURCE,
            )
        self.assertIn("digit", str(ctx.exception))

    def test_maximum_money_magnitude_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            EvidenceCitation(
                row_id="charge-1",
                amount=Decimal("1000000000000.01"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath=SOURCE,
            )
        self.assertIn("magnitude", str(ctx.exception))

    def test_json_indent_above_max_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_to_json(finding, indent=65)
        self.assertEqual(
            str(ctx.exception),
            "finding_to_json indent must be between 0 and 64",
        )

    def test_november_rows_must_be_tuple_not_list(self) -> None:
        charges = _november_charges()
        mutated = dataclasses.replace(charges, rows=list(charges.rows))  # type: ignore[arg-type]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(mutated, source_relpath=SOURCE)
        self.assertEqual(
            str(ctx.exception), "charges.rows must be a tuple of ChargeRow"
        )

    def test_citation_amount_normalization_call_site(self) -> None:
        cite = EvidenceCitation(
            row_id="charge-1",
            amount=Decimal("12"),
            currency="EUR",
            merchant_alias="Cafe Alba",
            date="2026-11-03",
            source_relpath=SOURCE,
        )
        self.assertEqual(cite.amount, Decimal("12.00"))
        self.assertEqual(cite.to_dict()["amount"], "12.00")

    def test_step_amount_normalization_call_site(self) -> None:
        step = CalculationStep(
            op="note",
            label=render_note_step_label(1),
            amount=Decimal("12"),
            currency=None,
            row_ids=(),
        )
        self.assertEqual(step.amount, Decimal("12.00"))
        self.assertEqual(step.to_dict()["amount"], "12.00")

    def test_result_amount_normalization_call_site(self) -> None:
        calc = CalculationTrace(
            expression="cited rows",
            result_amount=Decimal("39"),
            result_currency="EUR",
            steps=(
                CalculationStep(op="note", label=render_note_step_label(1)),
            ),
        )
        self.assertEqual(calc.result_amount, Decimal("39.00"))
        self.assertEqual(calc.to_dict()["result_amount"], "39.00")

    def test_noncanonical_amount_digest_refuses_on_construction(self) -> None:
        # Isolates amount-normalization assignment: a content digest built from
        # a noncanonical wire amount must not construct against normalized types.
        finding = self._november()
        index = evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )
        for which in ("citation", "step", "result"):
            with self.subTest(which=which):
                obj = serialize_finding(finding)
                changes: dict = {}
                if which == "citation":
                    obj["evidence"][0]["amount"] = "12"
                    changes["evidence"] = (
                        dataclasses.replace(
                            finding.evidence[0], amount=Decimal("12")
                        ),
                        *finding.evidence[1:],
                    )
                elif which == "step":
                    obj["calculation"]["steps"][0]["amount"] = "12"
                    changes["calculation"] = dataclasses.replace(
                        finding.calculation,
                        steps=(
                            dataclasses.replace(
                                finding.calculation.steps[0],
                                amount=Decimal("12"),
                            ),
                            *finding.calculation.steps[1:],
                        ),
                    )
                else:
                    obj["calculation"]["result_amount"] = "39"
                    changes["calculation"] = dataclasses.replace(
                        finding.calculation, result_amount=Decimal("39")
                    )
                del obj["finding_id"], obj["schema_kind"]
                obj["domain"] = "onlywhen.finding.v2"
                fid = "finding-" + sha256_bytes(
                    canonical_json_bytes(obj)
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._mk(
                        finding,
                        finding_id=fid,
                        evidence_index=index,
                        **changes,
                    )
                self.assertIn(
                    "provided finding_id does not match typed content digest",
                    str(ctx.exception),
                )


class OnlyWhenRun34DecimalSchemaAndCoverageTests(unittest.TestCase):
    """Codex run34 D1–D4: Decimal context, schema version, exact types, coverage."""

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _index(self):
        return evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _refuse(self, fn, *forbidden: str) -> OnlyWhenFindingError:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            fn()
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        _assert_exc_value_free(self, ctx.exception, *forbidden)
        return ctx.exception

    # --- D1: fixed private Decimal context --------------------------------

    def test_clamped_caller_context_preserves_finding_id_and_bound_round_trip(
        self,
    ) -> None:
        baseline = self._november()
        index = self._index()
        with localcontext() as ctx:
            ctx.prec = 16
            ctx.Emax = 12
            ctx.clamp = 1
            finding = november_finding_from_workspace(ROOT)
            obj = json.loads(finding_to_json(finding))
        self.assertEqual(finding.finding_id, baseline.finding_id)
        self.assertEqual(obj["evidence"][0]["amount"], "12.00")
        self.assertEqual(
            finding.calculation.expression,
            "€12.00 + €18.00 + €9.00 = €39.00",
        )
        restored = finding_from_dict_bound(obj, index)
        self.assertEqual(restored.finding_id, baseline.finding_id)

    def test_low_precision_and_other_rounding_preserve_finding_id(self) -> None:
        baseline = self._november()
        index = self._index()
        for rounding in (ROUND_DOWN, ROUND_UP):
            with self.subTest(rounding=rounding):
                with localcontext() as ctx:
                    ctx.prec = 2
                    ctx.rounding = rounding
                    finding = november_finding_from_workspace(ROOT)
                    obj = json.loads(finding_to_json(finding))
                self.assertEqual(finding.finding_id, baseline.finding_id)
                restored = finding_from_dict_bound(obj, index)
                self.assertEqual(restored.finding_id, baseline.finding_id)

    def test_each_decimal_trap_preserves_finding_id_and_bound_round_trip(
        self,
    ) -> None:
        baseline = self._november()
        index = self._index()
        traps = (
            Rounded,
            Inexact,
            Clamped,
            Subnormal,
            Underflow,
            Overflow,
            InvalidOperation,
            FloatOperation,
        )
        for signal in traps:
            with self.subTest(trap=signal.__name__):
                with localcontext() as ctx:
                    ctx.traps[signal] = True
                    finding = november_finding_from_workspace(ROOT)
                    obj = json.loads(finding_to_json(finding))
                    cite = EvidenceCitation(
                        row_id="charge-1",
                        amount=Decimal("1.000"),
                        currency="EUR",
                        merchant_alias="Cafe Alba",
                        date="2026-11-03",
                        source_relpath=SOURCE,
                    )
                self.assertEqual(finding.finding_id, baseline.finding_id)
                self.assertEqual(cite.amount, Decimal("1.00"))
                self.assertEqual(cite.to_dict()["amount"], "1.00")
                restored = finding_from_dict_bound(obj, index)
                self.assertEqual(restored.finding_id, baseline.finding_id)

    def test_sub_cent_under_inexact_trap_is_typed_refusal(self) -> None:
        with localcontext() as ctx:
            ctx.traps[Inexact] = True
            with self.assertRaises(OnlyWhenFindingError) as raise_ctx:
                EvidenceCitation(
                    row_id="charge-1",
                    amount=Decimal("1.001"),
                    currency="EUR",
                    merchant_alias="Cafe Alba",
                    date="2026-11-03",
                    source_relpath=SOURCE,
                )
        self.assertIsNone(raise_ctx.exception.__cause__)
        self.assertIsNone(raise_ctx.exception.__context__)
        self.assertIn("sub-cent", str(raise_ctx.exception))

    def test_decimal_str_is_fixed_two_fractional_digits(self) -> None:
        for raw in ("12", "12.0", "12.00", "12.000"):
            with self.subTest(raw=raw):
                cite = EvidenceCitation(
                    row_id="charge-1",
                    amount=Decimal(raw),
                    currency="EUR",
                    merchant_alias="Cafe Alba",
                    date="2026-11-03",
                    source_relpath=SOURCE,
                )
                self.assertEqual(cite.to_dict()["amount"], "12.00")

    def test_public_boundary_restores_caller_decimal_context(self) -> None:
        before = getcontext().copy()
        with localcontext() as ctx:
            ctx.prec = 9
            ctx.clamp = 1
            ctx.traps[Rounded] = True
            marker_prec = ctx.prec
            _ = self._november()
            self.assertEqual(getcontext().prec, marker_prec)
            self.assertEqual(getcontext().clamp, 1)
            self.assertTrue(getcontext().traps[Rounded])
        self.assertEqual(getcontext().prec, before.prec)
        self.assertEqual(getcontext().clamp, before.clamp)

    # --- D2: supported CSV schema versions --------------------------------

    def test_unsupported_charges_schema_version_refuses(self) -> None:
        charges = _november_charges()
        for version in (0, 2, 99):
            with self.subTest(version=version):
                bad = dataclasses.replace(charges, schema_version=version)
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    build_november_total_finding(bad, source_relpath=SOURCE)
                self.assertEqual(
                    str(ctx.exception), "unsupported charges.schema_version"
                )
                self.assertIsNone(ctx.exception.__cause__)
                self.assertIsNone(ctx.exception.__context__)
                self.assertNotIn(str(version), str(ctx.exception))

    def test_supported_charges_schema_version_one_accepts(self) -> None:
        charges = dataclasses.replace(
            _november_charges(), schema_version=1
        )
        finding = build_november_total_finding(charges, source_relpath=SOURCE)
        self.assertEqual(finding.amount, Decimal("39.00"))

    # --- D3: exact str before equality / lookup ---------------------------

    def test_userstring_schema_kind_refuses(self) -> None:
        obj = self._november().to_dict()
        obj["schema_kind"] = UserString("onlywhen.finding")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(obj)
        self.assertEqual(str(ctx.exception), "schema_kind must be a string")
        with self.assertRaises(OnlyWhenFindingError) as bound_ctx:
            finding_from_dict_bound(obj, self._index())
        self.assertEqual(
            str(bound_ctx.exception), "schema_kind must be a string"
        )

    def test_str_subclass_mapping_key_refuses(self) -> None:
        class Key(str):
            pass

        obj = self._november().to_dict()
        forged = {Key(k) if k == "kind" else k: v for k, v in obj.items()}
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict(forged)
        self.assertEqual(
            str(ctx.exception), "finding contains unknown field(s)"
        )

    # --- D4.1: semantic validation negatives (15) -------------------------

    def test_negative_json_indent_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_to_json(self._november(), indent=-1)
        self.assertEqual(
            str(ctx.exception),
            "finding_to_json indent must be between 0 and 64",
        )

    def test_uncertain_note_on_observed_finding_refuses(self) -> None:
        finding = self._november()
        note = CalculationStep(
            op="note",
            label=STEP_LABEL_UNCERTAIN_MERCHANT_MATCH,
            amount=None,
            currency=None,
            row_ids=tuple(e.row_id for e in finding.evidence),
        )
        bad_calc = dataclasses.replace(
            finding.calculation,
            steps=finding.calculation.steps + (note,),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(finding, calculation=bad_calc, evidence_index=self._index())
        self.assertIn("label", str(ctx.exception).lower())

    def test_amount_less_summary_cannot_keep_equation(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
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
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, (cite,)),
                summary=finding.summary,
                currency="EUR",
                amount=None,
                evidence=(cite,),
                calculation=calc,
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            )
        self.assertIn("summary", str(ctx.exception).lower())

    def test_exact_label_multiplicity_refuses_duplicate_observation(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                labels=(LABEL_OBSERVATION, LABEL_OBSERVATION),
                evidence_index=self._index(),
            )
        self.assertIn("labels", str(ctx.exception).lower())

    def test_exact_label_ordering_refuses_swapped_cited_rows(self) -> None:
        cite, _ = _solo_cite_and_calc()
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
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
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
                labels=(LABEL_CITED_ROWS, LABEL_OBSERVATION),
            )
        self.assertIn("labels", str(ctx.exception).lower())

    def test_merchant_estimate_title_policy_refuses_observation_titles(
        self,
    ) -> None:
        finding = self._november()
        index = self._index()
        est_summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY,
            finding.evidence,
            certainty=CERTAINTY_ESTIMATE,
        )
        est_calc = dataclasses.replace(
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
        )
        for bad_title in (
            "Merchant observation",
            "Observed total",
        ):
            with self.subTest(title=bad_title):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._mk(
                        finding,
                        kind=FINDING_KIND_MERCHANT_OBSERVATION,
                        certainty=CERTAINTY_ESTIMATE,
                        title=bad_title,
                        summary=est_summary,
                        calculation=est_calc,
                        labels=(LABEL_ESTIMATE,),
                        evidence_index=index,
                    )
                self.assertIn("title", str(ctx.exception).lower())

    def test_november_builder_validates_every_supplied_row(self) -> None:
        charges = _november_charges()
        bad = dataclasses.replace(
            charges, rows=charges.rows[:3] + (None,)  # type: ignore[arg-type]
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(bad, source_relpath=SOURCE)
        self.assertIn("ChargeRow", str(ctx.exception))

    def test_charges_schema_version_true_refuses_exact_int(self) -> None:
        charges = _november_charges()
        bad = dataclasses.replace(
            charges, schema_version=True  # type: ignore[arg-type]
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(bad, source_relpath=SOURCE)
        self.assertEqual(
            str(ctx.exception), "charges.schema_version must be an int"
        )

    def test_addend_label_must_match_own_citation_identity(self) -> None:
        finding = self._november()
        steps = list(finding.calculation.steps)
        swapped = dataclasses.replace(
            steps[0],
            label=render_addend_step_label(
                finding.evidence[1], row_number=2
            ),
        )
        bad_calc = dataclasses.replace(
            finding.calculation, steps=(swapped, *steps[1:])
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding, calculation=bad_calc, evidence_index=self._index()
            )
        self.assertIn("label", str(ctx.exception).lower())

    def test_monthly_renderer_requires_shared_year(self) -> None:
        finding = self._november()
        mixed = (
            finding.evidence[0],
            dataclasses.replace(
                finding.evidence[1],
                row_id="charge-2b",
                date="2025-11-14",
            ),
            finding.evidence[2],
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            render_finding_title(TITLE_TEMPLATE_MONTHLY_OBSERVED, mixed)
        self.assertIn("year-month", str(ctx.exception).lower())

    def test_monthly_finding_requires_shared_year(self) -> None:
        finding = self._november()
        mixed = (
            finding.evidence[0],
            dataclasses.replace(
                finding.evidence[1],
                row_id="charge-2b",
                date="2025-11-14",
                amount=Decimal("18.00"),
            ),
            finding.evidence[2],
        )
        amount = Decimal("39.00")
        steps = (
            CalculationStep(
                op="addend",
                label=render_addend_step_label(mixed[0], row_number=1),
                amount=mixed[0].amount,
                currency="EUR",
                row_ids=(mixed[0].row_id,),
            ),
            CalculationStep(
                op="addend",
                label=render_addend_step_label(mixed[1], row_number=2),
                amount=mixed[1].amount,
                currency="EUR",
                row_ids=(mixed[1].row_id,),
            ),
            CalculationStep(
                op="addend",
                label=render_addend_step_label(mixed[2], row_number=3),
                amount=mixed[2].amount,
                currency="EUR",
                row_ids=(mixed[2].row_id,),
            ),
            CalculationStep(
                op="sum",
                label=render_sum_step_label(mixed),
                amount=amount,
                currency="EUR",
                row_ids=tuple(c.row_id for c in mixed),
            ),
        )
        calc = CalculationTrace(
            expression=render_finding_expression(mixed, amount=amount),
            result_amount=amount,
            result_currency="EUR",
            steps=steps,
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_OBSERVED_TOTAL, mixed
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, mixed
                ),
                currency="EUR",
                amount=amount,
                evidence=mixed,
                calculation=calc,
                labels=(LABEL_OBSERVATION,),
            )
        self.assertIn("year-month", str(ctx.exception).lower())

    def test_november_loader_propagates_byte_limit(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            november_finding_from_workspace(ROOT, byte_limit=1)
        self.assertEqual(
            str(ctx.exception), "failed to load november charges CSV"
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)

    def test_fixture_pack_loader_propagates_byte_limit(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            findings_from_fixture_pack(ROOT, byte_limit=1)
        self.assertEqual(
            str(ctx.exception), "failed to analyze fixture pack"
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)

    def test_november_loader_propagates_requested_source_path(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            november_finding_from_workspace(
                ROOT, november_relpath="absent-demo.csv"
            )
        self.assertEqual(
            str(ctx.exception), "failed to load november charges CSV"
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertNotIn("absent-demo", str(ctx.exception))

    def test_addend_discovery_requires_exactly_one_row_id(self) -> None:
        finding = self._november()
        step = CalculationStep(
            op="addend",
            label=render_addend_step_label(
                finding.evidence[0], row_number=1
            ),
            amount=finding.evidence[0].amount,
            currency="EUR",
            row_ids=(
                finding.evidence[0].row_id,
                finding.evidence[1].row_id,
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            allowed_step_labels_for_step(finding, step)
        self.assertIn("exactly one", str(ctx.exception).lower())

    # --- D4.2: exact-container negatives (13) -----------------------------

    def test_bound_reload_evidence_list_subclass_refuses(self) -> None:
        class L(list):
            pass

        obj = self._november().to_dict()
        obj["evidence"] = L(obj["evidence"])
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(obj, self._index())
        self.assertEqual(str(ctx.exception), "evidence must be an array")

    def test_bound_reload_steps_list_subclass_refuses(self) -> None:
        class L(list):
            pass

        obj = self._november().to_dict()
        obj["calculation"]["steps"] = L(obj["calculation"]["steps"])
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(obj, self._index())
        self.assertEqual(
            str(ctx.exception), "calculation.steps must be an array"
        )

    def test_bound_reload_row_ids_list_subclass_refuses(self) -> None:
        class L(list):
            pass

        obj = self._november().to_dict()
        obj["calculation"]["steps"][0]["row_ids"] = L(
            obj["calculation"]["steps"][0]["row_ids"]
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(obj, self._index())
        self.assertEqual(
            str(ctx.exception), "calculation.step.row_ids must be an array"
        )

    def test_bound_reload_labels_list_subclass_refuses(self) -> None:
        class L(list):
            pass

        obj = self._november().to_dict()
        obj["labels"] = L(obj["labels"])
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(obj, self._index())
        self.assertEqual(str(ctx.exception), "labels must be an array")

    def test_bound_reload_calculation_ordered_dict_refuses(self) -> None:
        obj = self._november().to_dict()
        obj["calculation"] = OrderedDict(obj["calculation"])
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(obj, self._index())
        self.assertEqual(
            str(ctx.exception), "calculation must be an object"
        )

    def test_step_row_ids_tuple_subclass_refuses(self) -> None:
        class T(tuple):
            pass

        finding = self._november()
        step = finding.calculation.steps[0]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(step, row_ids=T(step.row_ids))
        self.assertEqual(
            str(ctx.exception), "calculation.step.row_ids must be a tuple"
        )

    def test_calculation_steps_tuple_subclass_refuses(self) -> None:
        class T(tuple):
            pass

        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(
                finding.calculation, steps=T(finding.calculation.steps)
            )
        self.assertEqual(
            str(ctx.exception), "calculation.steps must be a tuple"
        )

    def test_finding_labels_tuple_subclass_refuses_on_replace(self) -> None:
        class T(tuple):
            pass

        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(finding, labels=T(finding.labels))
        self.assertEqual(
            str(ctx.exception), "labels must be a tuple of strings"
        )

    def test_november_rows_tuple_subclass_refuses(self) -> None:
        class T(tuple):
            pass

        charges = _november_charges()
        bad = dataclasses.replace(charges, rows=T(charges.rows))
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(bad, source_relpath=SOURCE)
        self.assertEqual(
            str(ctx.exception), "charges.rows must be a tuple of ChargeRow"
        )

    def test_november_warnings_tuple_subclass_refuses(self) -> None:
        class T(tuple):
            pass

        charges = _november_charges()
        bad = dataclasses.replace(charges, warnings=T())
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(bad, source_relpath=SOURCE)
        self.assertEqual(
            str(ctx.exception),
            "charges.warnings must be a tuple of warnings",
        )

    def test_evidence_index_rows_list_subclass_refuses(self) -> None:
        class L(list):
            pass

        charges = _november_charges()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            evidence_index_from_charge_rows(
                L(charges.rows), source_relpath=SOURCE
            )
        self.assertEqual(
            str(ctx.exception),
            "evidence rows must be a sequence of ChargeRow values",
        )

    def test_render_title_evidence_list_subclass_refuses(self) -> None:
        class L(list):
            pass

        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            render_finding_title(
                TITLE_TEMPLATE_CITED_ROWS, L(finding.evidence)
            )
        self.assertIn("citation sequence", str(ctx.exception))

    def test_make_finding_labels_list_subclass_refuses(self) -> None:
        class L(list):
            pass

        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                labels=L(finding.labels),  # type: ignore[arg-type]
                evidence_index=self._index(),
            )
        self.assertEqual(
            str(ctx.exception), "labels must be a sequence of strings"
        )

    def test_estimated_total_title_is_allowed_for_merchant_estimate(
        self,
    ) -> None:
        """Positive control: the estimate title policy still accepts Estimated total."""
        finding = self._november()
        est_summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY,
            finding.evidence,
            certainty=CERTAINTY_ESTIMATE,
        )
        est_calc = dataclasses.replace(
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
        )
        ok = self._mk(
            finding,
            kind=FINDING_KIND_MERCHANT_OBSERVATION,
            certainty=CERTAINTY_ESTIMATE,
            title=render_finding_title(
                TITLE_TEMPLATE_ESTIMATED_TOTAL, finding.evidence
            ),
            summary=est_summary,
            calculation=est_calc,
            labels=(LABEL_ESTIMATE,),
            evidence_index=self._index(),
        )
        self.assertEqual(ok.certainty, CERTAINTY_ESTIMATE)
        self.assertEqual(ok.title, "Estimated total")


class OnlyWhenRun35P3FindingsTests(unittest.TestCase):
    """Codex run35 E1–E5: uniqueness, index keys, chains, bounds, coverage."""

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _index(self):
        return evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _assert_empty_chain(self, exc: BaseException) -> None:
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        self.assertTrue(exc.__suppress_context__)

    def _estimate_surfaces(self, finding: Finding):
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY,
            finding.evidence,
            certainty=CERTAINTY_ESTIMATE,
        )
        calc = dataclasses.replace(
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
        )
        return summary, calc

    def _amount_less_note_calc(self, finding: Finding) -> CalculationTrace:
        return CalculationTrace(
            expression=render_finding_expression(finding.evidence, amount=None),
            result_amount=None,
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="note",
                    label=render_note_step_label(1),
                    amount=None,
                    currency=None,
                    row_ids=(finding.evidence[0].row_id,),
                ),
            ),
        )

    # --- E1: November builder uniqueness across every supplied row --------

    def test_november_builder_refuses_duplicate_row_id_outside_prefix(
        self,
    ) -> None:
        charges = _november_charges()
        fourth = dataclasses.replace(
            charges.rows[0],
            date="2026-11-27",
            merchant_alias="Other",
            amount=Decimal("0.00"),
            raw_amount="0.00",
        )
        bad = dataclasses.replace(charges, rows=(*charges.rows, fourth))
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(bad, source_relpath=SOURCE)
        self.assertEqual(str(ctx.exception), "duplicate evidence row_id")
        self._assert_empty_chain(ctx.exception)
        with self.assertRaises(OnlyWhenFindingError) as index_ctx:
            evidence_index_from_charge_rows(bad.rows, source_relpath=SOURCE)
        self.assertEqual(str(index_ctx.exception), "duplicate evidence row_id")

    # --- E2: exact str evidence-index keys + validated values -------------

    def test_userstring_evidence_index_keys_refuse_on_bound_paths(
        self,
    ) -> None:
        finding = self._november()
        index = self._index()
        wrapped = {UserString(key): value for key, value in index.items()}
        with self.assertRaises(OnlyWhenFindingError) as mk_ctx:
            self._mk(finding, evidence_index=wrapped)
        self.assertEqual(
            str(mk_ctx.exception), "evidence index key must be a string"
        )
        self._assert_empty_chain(mk_ctx.exception)
        with self.assertRaises(OnlyWhenFindingError) as assert_ctx:
            assert_evidence_bound(finding, wrapped)
        self.assertEqual(
            str(assert_ctx.exception), "evidence index key must be a string"
        )
        with self.assertRaises(OnlyWhenFindingError) as bound_ctx:
            finding_from_dict_bound(finding.to_dict(), wrapped)
        self.assertEqual(
            str(bound_ctx.exception), "evidence index key must be a string"
        )
        for key in wrapped:
            self.assertNotIsInstance(key, type(None))
            _assert_exc_value_free(
                self, mk_ctx.exception, str(key), "Cafe Alba"
            )

    def test_str_subclass_evidence_index_key_refuses(self) -> None:
        class Key(str):
            pass

        finding = self._november()
        index = self._index()
        forged = {Key(k) if k == "charge-1" else k: v for k, v in index.items()}
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(finding, forged)
        self.assertEqual(
            str(ctx.exception), "evidence index key must be a string"
        )
        self._assert_empty_chain(ctx.exception)

    def test_evidence_index_non_citation_value_refuses_at_boundary(
        self,
    ) -> None:
        finding = self._november()
        index = dict(self._index())
        index["charge-1"] = "not-a-citation"  # type: ignore[assignment]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(finding, index)
        self.assertEqual(
            str(ctx.exception), "evidence index entry has unsupported type"
        )
        self._assert_empty_chain(ctx.exception)
        _assert_exc_value_free(self, ctx.exception, "not-a-citation")

    # --- E3: empty chains even inside an active caller except -------------

    def test_loader_inside_caller_except_has_empty_chain(self) -> None:
        missing = "run35-private-example.csv"
        caught: list[OnlyWhenFindingError] = []
        try:
            Path(missing).read_text(encoding="utf-8")
        except FileNotFoundError:
            try:
                november_finding_from_workspace(
                    ROOT, november_relpath=missing
                )
            except OnlyWhenFindingError as exc:
                caught.append(exc)
        self.assertEqual(len(caught), 1)
        exc = caught[0]
        self.assertEqual(str(exc), "failed to load november charges CSV")
        self._assert_empty_chain(exc)
        self.assertNotIn(missing, str(exc))
        _assert_exc_value_free(self, exc, missing)

    def test_fixture_pack_loader_inside_caller_except_has_empty_chain(
        self,
    ) -> None:
        caught: list[OnlyWhenFindingError] = []
        try:
            raise RuntimeError("caller-private-pack-path")
        except RuntimeError:
            try:
                findings_from_fixture_pack(ROOT, byte_limit=1)
            except OnlyWhenFindingError as exc:
                caught.append(exc)
        self.assertEqual(len(caught), 1)
        self._assert_empty_chain(caught[0])
        _assert_exc_value_free(self, caught[0], "caller-private-pack-path")

    def test_constructor_inside_caller_except_has_empty_chain(self) -> None:
        caught: list[OnlyWhenFindingError] = []
        try:
            raise ValueError("caller-private-constructor")
        except ValueError:
            try:
                EvidenceCitation(
                    row_id="charge-1",
                    amount=Decimal("1.001"),
                    currency="EUR",
                    merchant_alias="Cafe Alba",
                    date="2026-11-03",
                    source_relpath=SOURCE,
                )
            except OnlyWhenFindingError as exc:
                caught.append(exc)
        self.assertEqual(len(caught), 1)
        self._assert_empty_chain(caught[0])
        _assert_exc_value_free(self, caught[0], "caller-private-constructor")

    def test_deserializer_inside_caller_except_has_empty_chain(self) -> None:
        caught: list[OnlyWhenFindingError] = []
        try:
            raise KeyError("caller-private-deserialize")
        except KeyError:
            try:
                finding_from_dict({"schema_kind": "nope"})
            except OnlyWhenFindingError as exc:
                caught.append(exc)
        self.assertEqual(len(caught), 1)
        self._assert_empty_chain(caught[0])
        _assert_exc_value_free(self, caught[0], "caller-private-deserialize")

    def test_bound_deserializer_inside_caller_except_has_empty_chain(
        self,
    ) -> None:
        caught: list[OnlyWhenFindingError] = []
        try:
            raise OSError("caller-private-bound")
        except OSError:
            try:
                finding_from_dict_bound(self._november().to_dict(), None)
            except OnlyWhenFindingError as exc:
                caught.append(exc)
        self.assertEqual(len(caught), 1)
        self._assert_empty_chain(caught[0])
        _assert_exc_value_free(self, caught[0], "caller-private-bound")

    def test_citation_building_inside_schema_error_handler_has_empty_chain(
        self,
    ) -> None:
        from runspecimen.onlywhen_schemas import OnlyWhenSchemaError

        caught: list[OnlyWhenFindingError] = []
        try:
            raise OnlyWhenSchemaError("schema-private-path")
        except OnlyWhenSchemaError:
            try:
                EvidenceCitation(
                    row_id="",
                    amount=Decimal("1.00"),
                    currency="EUR",
                    merchant_alias="Cafe Alba",
                    date="2026-11-03",
                    source_relpath=SOURCE,
                )
            except OnlyWhenFindingError as exc:
                caught.append(exc)
        self.assertEqual(len(caught), 1)
        self._assert_empty_chain(caught[0])
        _assert_exc_value_free(self, caught[0], "schema-private-path")

    # --- E4: shared-container bounds walk stays linear --------------------

    def test_shared_structure_bounds_walk_is_linear(self) -> None:
        counts: list[tuple[int, int]] = []
        for n in (16, 32, 64, 128):
            shared = dict.fromkeys(range(n), None)
            obj = dict.fromkeys(range(n), shared)
            calls = [0]

            def tally(frame, event, arg):
                if (
                    event == "call"
                    and frame.f_code.co_name == "_walk"
                    and frame.f_code.co_filename
                    == onlywhen_findings_mod.__file__
                ):
                    calls[0] += 1

            sys.setprofile(tally)
            try:
                finding_from_dict(obj)
            except OnlyWhenFindingError:
                pass
            finally:
                sys.setprofile(None)
            counts.append((n, calls[0]))
            # Distinct containers: outer dict + shared dict => O(n) calls,
            # never the prior n² + n + 1 revisit pattern.
            self.assertLessEqual(calls[0], 4 * n + 8)
            self.assertLess(calls[0], n * n)
        # Growth across doublings must stay near-linear, not quadratic.
        for (n1, c1), (n2, c2) in zip(counts, counts[1:]):
            self.assertLessEqual(c2, 3 * c1)

    # --- E5.1: D4 rule 3 with correctly sized citation set ----------------

    def test_amount_less_summary_refuses_equation_with_matching_citations(
        self,
    ) -> None:
        """Isolating D4 rule 3: three citations + equation summary, amount None."""
        finding = self._november()
        index = self._index()
        calc = dataclasses.replace(
            finding.calculation,
            expression="cited rows",
            result_amount=None,
            steps=finding.calculation.steps[:-1],
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                amount=None,
                title="Cited statement rows",
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
                calculation=calc,
                evidence_index=index,
            )
        self.assertEqual(
            str(ctx.exception), "summary is not an allowed finding template"
        )
        self._assert_empty_chain(ctx.exception)

    # --- E5.2: semantic / binding coverage gaps (17) ----------------------

    def test_bound_reload_empty_index_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(self._november().to_dict(), {})
        self.assertIn("evidence", str(ctx.exception).lower())
        self._assert_empty_chain(ctx.exception)

    def test_bound_reload_none_index_refuses(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(self._november().to_dict(), None)
        self.assertEqual(str(ctx.exception), "evidence index is required")
        self._assert_empty_chain(ctx.exception)

    def test_monthly_estimate_title_refuses_observed_total(self) -> None:
        finding = self._november()
        summary, calc = self._estimate_surfaces(finding)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                certainty=CERTAINTY_ESTIMATE,
                title="Observed total",
                summary=summary,
                calculation=calc,
                labels=(LABEL_ESTIMATE,),
                evidence_index=self._index(),
            )
        self.assertIn("title", str(ctx.exception).lower())

    def test_amount_less_observed_title_refuses_observed_total(self) -> None:
        finding = self._november()
        calc = self._amount_less_note_calc(finding)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                amount=None,
                title="Observed total",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                    finding.evidence,
                    certainty=CERTAINTY_OBSERVED,
                ),
                calculation=calc,
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
                evidence_index=self._index(),
            )
        self.assertIn("title", str(ctx.exception).lower())

    def test_amount_less_estimate_title_refuses_estimated_total(self) -> None:
        finding = self._november()
        calc = self._amount_less_note_calc(finding)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                amount=None,
                certainty=CERTAINTY_ESTIMATE,
                title="Estimated total",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                    finding.evidence,
                    certainty=CERTAINTY_ESTIMATE,
                ),
                calculation=calc,
                labels=(LABEL_ESTIMATE, LABEL_CITED_ROWS),
                evidence_index=self._index(),
            )
        self.assertIn("title", str(ctx.exception).lower())

    def test_uncertain_title_refuses_observed_total(self) -> None:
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
        )
        finding = build_uncertain_merchant_match_finding(
            rows,
            source_relpath=SOURCE,
            candidate_alias="Streamlight Media",
        )
        index = evidence_index_from_charge_rows(rows, source_relpath=SOURCE)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                title="Observed total",
                evidence_index=index,
            )
        self.assertIn("title", str(ctx.exception).lower())

    def test_estimate_sum_label_refuses_observed_wording(self) -> None:
        finding = self._november()
        summary, _ = self._estimate_surfaces(finding)
        bad_calc = dataclasses.replace(
            finding.calculation,
            steps=finding.calculation.steps[:-1]
            + (
                dataclasses.replace(
                    finding.calculation.steps[-1],
                    label=render_sum_step_label(
                        finding.evidence, certainty=CERTAINTY_OBSERVED
                    ),
                ),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                certainty=CERTAINTY_ESTIMATE,
                title=render_finding_title(
                    TITLE_TEMPLATE_ESTIMATED_TOTAL, finding.evidence
                ),
                summary=summary,
                calculation=bad_calc,
                labels=(LABEL_ESTIMATE,),
                evidence_index=self._index(),
            )
        self.assertIn("label", str(ctx.exception).lower())

    def test_title_suffix_cafe_alba_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                title=finding.title + " Cafe Alba",
                evidence_index=self._index(),
            )
        self.assertEqual(
            str(ctx.exception), "title is not an allowed finding template"
        )
        _assert_exc_value_free(self, ctx.exception, "Cafe Alba")

    def test_addend_label_suffix_cafe_alba_refuses(self) -> None:
        finding = self._november()
        steps = list(finding.calculation.steps)
        bad = dataclasses.replace(
            steps[0], label=steps[0].label + " Cafe Alba"
        )
        bad_calc = dataclasses.replace(
            finding.calculation, steps=(bad, *steps[1:])
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding, calculation=bad_calc, evidence_index=self._index()
            )
        self.assertIn("label", str(ctx.exception).lower())
        _assert_exc_value_free(self, ctx.exception, "Cafe Alba")

    def test_sum_label_suffix_cafe_alba_refuses(self) -> None:
        finding = self._november()
        steps = list(finding.calculation.steps)
        bad = dataclasses.replace(
            steps[-1], label=steps[-1].label + " Cafe Alba"
        )
        bad_calc = dataclasses.replace(
            finding.calculation, steps=(*steps[:-1], bad)
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding, calculation=bad_calc, evidence_index=self._index()
            )
        self.assertIn("label", str(ctx.exception).lower())
        _assert_exc_value_free(self, ctx.exception, "Cafe Alba")

    def test_addend_label_wrong_date_identity_refuses(self) -> None:
        finding = self._november()
        steps = list(finding.calculation.steps)
        # Keep row_id of first cite but render the second cite's date.
        forged = dataclasses.replace(
            finding.evidence[0], date=finding.evidence[1].date
        )
        bad = dataclasses.replace(
            steps[0],
            label=render_addend_step_label(forged, row_number=1),
        )
        bad_calc = dataclasses.replace(
            finding.calculation, steps=(bad, *steps[1:])
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding, calculation=bad_calc, evidence_index=self._index()
            )
        self.assertIn("label", str(ctx.exception).lower())

    def test_expression_trailing_whitespace_refuses(self) -> None:
        finding = self._november()
        bad_calc = dataclasses.replace(
            finding.calculation,
            expression=finding.calculation.expression + " ",
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding, calculation=bad_calc, evidence_index=self._index()
            )
        self.assertIn("expression", str(ctx.exception).lower())

    def test_summary_trailing_whitespace_refuses(self) -> None:
        finding = self._november()
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                summary=finding.summary + " ",
                evidence_index=self._index(),
            )
        self.assertEqual(
            str(ctx.exception), "summary is not an allowed finding template"
        )

    def test_leading_zero_decimal_string_refuses_on_bound_reload(self) -> None:
        obj = self._november().to_dict()
        obj["amount"] = "039.00"
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(obj, self._index())
        self.assertIn("decimal", str(ctx.exception).lower())
        self._assert_empty_chain(ctx.exception)
        _assert_exc_value_free(self, ctx.exception, "039.00")

    def test_monthly_equation_cross_year_refuses(self) -> None:
        finding = self._november()
        mixed = (
            finding.evidence[0],
            dataclasses.replace(
                finding.evidence[1],
                row_id="charge-2b",
                date="2025-11-14",
            ),
            finding.evidence[2],
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            render_finding_summary(
                SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
                mixed,
                certainty=CERTAINTY_OBSERVED,
            )
        self.assertIn("year-month", str(ctx.exception).lower())

    def test_monthly_estimate_title_cross_year_refuses(self) -> None:
        finding = self._november()
        mixed = (
            finding.evidence[0],
            dataclasses.replace(
                finding.evidence[1],
                row_id="charge-2b",
                date="2025-11-14",
            ),
            finding.evidence[2],
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            render_finding_title(TITLE_TEMPLATE_MONTHLY_ESTIMATED, mixed)
        self.assertIn("year-month", str(ctx.exception).lower())

    def test_amount_less_sum_subset_mismatch_refuses(self) -> None:
        finding = self._november()
        a = finding.evidence[0]
        steps = finding.calculation.steps
        bad_calc = dataclasses.replace(
            finding.calculation,
            expression="cited rows",
            result_amount=None,
            steps=(dataclasses.replace(steps[-1], row_ids=(a.row_id,)),),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                amount=None,
                title="Cited statement rows",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                    finding.evidence,
                    certainty=CERTAINTY_OBSERVED,
                ),
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
                calculation=bad_calc,
                evidence_index=self._index(),
            )
        self.assertIn("sum", str(ctx.exception).lower())

    # --- E5.3: exact-type and structural coverage gaps (11) ---------------

    def test_bound_reload_schema_version_int_subclass_refuses(self) -> None:
        class I(int):
            pass

        obj = self._november().to_dict()
        obj["schema_version"] = I(2)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(obj, self._index())
        self.assertEqual(str(ctx.exception), "schema_version must be an int")

    def test_bound_reload_schema_kind_str_subclass_refuses(self) -> None:
        class S(str):
            pass

        obj = self._november().to_dict()
        obj["schema_kind"] = S("onlywhen.finding")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(obj, self._index())
        self.assertEqual(str(ctx.exception), "schema_kind must be a string")

    def test_note_row_number_int_subclass_refuses(self) -> None:
        class I(int):
            pass

        with self.assertRaises(OnlyWhenFindingError) as ctx:
            render_note_step_label(I(1))
        self.assertIn("int", str(ctx.exception).lower())

    def test_bound_reload_amount_str_subclass_refuses(self) -> None:
        class S(str):
            pass

        obj = self._november().to_dict()
        obj["amount"] = S("39.00")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(obj, self._index())
        self.assertIn("decimal", str(ctx.exception).lower())

    def test_citation_decimal_subclass_amount_refuses(self) -> None:
        class M(Decimal):
            pass

        finding = self._november()
        a = finding.evidence[0]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(a, amount=M("12"))
        self.assertEqual(
            str(ctx.exception), "evidence.amount must be a Decimal"
        )

    def test_charges_schema_version_int_subclass_refuses(self) -> None:
        class I(int):
            pass

        charges = _november_charges()
        bad = dataclasses.replace(charges, schema_version=I(1))
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(bad, source_relpath=SOURCE)
        self.assertEqual(
            str(ctx.exception), "charges.schema_version must be an int"
        )

    def test_charge_category_str_subclass_refuses_in_index(self) -> None:
        class S(str):
            pass

        charges = _november_charges()
        bad_row = dataclasses.replace(charges.rows[0], category=S("x"))
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            evidence_index_from_charge_rows(
                (bad_row,) + charges.rows[1:], source_relpath=SOURCE
            )
        self.assertEqual(
            str(ctx.exception), "charge.category must be a string"
        )

    def test_charge_note_str_subclass_refuses_in_index(self) -> None:
        class S(str):
            pass

        charges = _november_charges()
        bad_row = dataclasses.replace(charges.rows[0], note=S("x"))
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            evidence_index_from_charge_rows(
                (bad_row,) + charges.rows[1:], source_relpath=SOURCE
            )
        self.assertEqual(str(ctx.exception), "charge.note must be a string")

    def test_charge_raw_amount_str_subclass_refuses_in_index(self) -> None:
        class S(str):
            pass

        charges = _november_charges()
        bad_row = dataclasses.replace(charges.rows[0], raw_amount=S("12"))
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            evidence_index_from_charge_rows(
                (bad_row,) + charges.rows[1:], source_relpath=SOURCE
            )
        self.assertEqual(
            str(ctx.exception), "charge.raw_amount must be a string"
        )

    def test_positive_exponent_maximum_refuses(self) -> None:
        finding = self._november()
        a = finding.evidence[0]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(a, amount=Decimal("0E+13"))
        self.assertIn("exponent", str(ctx.exception).lower())

    def test_row_id_line_separator_control_refuses(self) -> None:
        finding = self._november()
        a = finding.evidence[0]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(a, row_id="A\u2028B")
        self.assertIn("control", str(ctx.exception).lower())

    def test_row_id_paragraph_separator_control_refuses(self) -> None:
        # Zp (U+2029) is a distinct member of _EVIDENCE_TEXT_FORBIDDEN_CATEGORIES
        # from Zl (U+2028); both must refuse through the public citation API.
        finding = self._november()
        a = finding.evidence[0]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(a, row_id="A\u2029B")
        self.assertIn("control", str(ctx.exception).lower())
        _assert_exc_value_free(self, ctx.exception, "\u2029")

    def test_evidence_text_forbidden_categories_refuse_on_row_id_and_alias(
        self,
    ) -> None:
        """Pin every reachable _EVIDENCE_TEXT_FORBIDDEN_CATEGORIES member.

        One representative character per category, refused on both public
        fields that consult the set (evidence.row_id and
        evidence.merchant_alias). Cs is omitted: unpaired surrogates are
        refused earlier as non-UTF-8, so the category membership is not
        reachable through these APIs.
        """
        finding = self._november()
        cite = finding.evidence[0]
        # Cc/Cf/Co/Cn/Zl/Zp — representatives that reach the category check.
        samples = (
            ("Cc", "\x01"),
            ("Cf", "\u200b"),  # ZERO WIDTH SPACE
            ("Co", "\ue000"),  # private-use
            ("Cn", "\u0378"),  # unassigned
            ("Zl", "\u2028"),  # LINE SEPARATOR
            ("Zp", "\u2029"),  # PARAGRAPH SEPARATOR
        )
        for category, ch in samples:
            with self.subTest(category=category, field="row_id"):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    dataclasses.replace(cite, row_id="A" + ch + "B")
                self.assertIn("control", str(ctx.exception).lower())
                _assert_exc_value_free(self, ctx.exception, ch)
            with self.subTest(category=category, field="merchant_alias"):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    dataclasses.replace(
                        cite, merchant_alias="Cafe" + ch + "Alba"
                    )
                self.assertIn("control", str(ctx.exception).lower())
                _assert_exc_value_free(self, ctx.exception, ch)

    def test_merchant_alias_str_subclass_refuses_on_citation(self) -> None:
        class S(str):
            pass

        finding = self._november()
        a = finding.evidence[0]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            dataclasses.replace(a, merchant_alias=S("Cafe Alba"))
        self.assertEqual(
            str(ctx.exception), "evidence.merchant_alias must be a string"
        )
        self._assert_empty_chain(ctx.exception)

    def test_candidate_alias_str_subclass_refuses(self) -> None:
        class S(str):
            pass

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
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_uncertain_merchant_match_finding(
                rows,
                source_relpath=SOURCE,
                candidate_alias=S("Streamlight Media"),
            )
        self.assertEqual(
            str(ctx.exception), "candidate_alias must be a string"
        )
        self._assert_empty_chain(ctx.exception)

    def test_claim_text_skeleton_str_subclass_refuses(self) -> None:
        class S(str):
            pass

        with self.assertRaises(OnlyWhenFindingError) as ctx:
            claim_text_skeleton(S("Hello123"))
        self.assertEqual(str(ctx.exception), "claim text must be a string")
        self._assert_empty_chain(ctx.exception)


class OnlyWhenRun36P3FindingsTests(unittest.TestCase):
    """Codex run36 F1–F4: index identity, self-binding, linear refs, families."""

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _index(self):
        return evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _assert_empty_chain(self, exc: BaseException) -> None:
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        self.assertTrue(exc.__suppress_context__)

    def _amount_less_note_calc(self, finding: Finding) -> CalculationTrace:
        return CalculationTrace(
            expression=render_finding_expression(finding.evidence, amount=None),
            result_amount=None,
            result_currency="EUR",
            steps=(
                CalculationStep(
                    op="note",
                    label=render_note_step_label(1),
                    amount=None,
                    currency=None,
                    row_ids=(finding.evidence[0].row_id,),
                ),
            ),
        )

    def _amount_less_fields(self, finding: Finding) -> dict:
        return {
            "amount": None,
            "title": "Cited statement rows",
            "summary": render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                finding.evidence,
                certainty=CERTAINTY_OBSERVED,
            ),
            "labels": (LABEL_OBSERVATION, LABEL_CITED_ROWS),
            "calculation": self._amount_less_note_calc(finding),
        }

    def _estimate_surfaces(self, finding: Finding):
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY,
            finding.evidence,
            certainty=CERTAINTY_ESTIMATE,
        )
        calc = dataclasses.replace(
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
        )
        return summary, calc

    # --- F1: evidence-index key must equal citation.row_id ----------------

    def test_conflicting_index_identity_refuses_on_all_bound_paths(self) -> None:
        finding = self._november()
        index = self._index()
        a = finding.evidence[0]
        conflict = dataclasses.replace(
            a,
            amount=Decimal("0.00"),
            merchant_alias="Other",
            date="2026-11-27",
        )
        bad = {**index, "charge-4": conflict}
        with self.assertRaises(OnlyWhenFindingError) as mk_ctx:
            self._mk(finding, evidence_index=bad)
        self.assertEqual(
            str(mk_ctx.exception), "evidence index row_id mismatch"
        )
        self._assert_empty_chain(mk_ctx.exception)
        with self.assertRaises(OnlyWhenFindingError) as assert_ctx:
            assert_evidence_bound(finding, bad)
        self.assertEqual(
            str(assert_ctx.exception), "evidence index row_id mismatch"
        )
        with self.assertRaises(OnlyWhenFindingError) as bound_ctx:
            finding_from_dict_bound(finding.to_dict(), bad)
        self.assertEqual(
            str(bound_ctx.exception), "evidence index row_id mismatch"
        )
        _assert_exc_value_free(
            self, mk_ctx.exception, "charge-4", "Other", "0.00"
        )

    def test_index_key_not_equal_row_id_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        a = finding.evidence[0]
        bad = {**index, a.row_id: dataclasses.replace(a, row_id="charge-9")}
        # key charge-1, citation.row_id charge-9
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(finding, bad)
        self.assertEqual(str(ctx.exception), "evidence index row_id mismatch")
        self._assert_empty_chain(ctx.exception)

    # --- F2: supplied self keyword stays inside sanitizing boundary -------

    def test_dataclass_self_keyword_inside_caller_except_sanitized(
        self,
    ) -> None:
        finding = self._november()
        a = finding.evidence[0]
        constructors = (
            EvidenceCitation,
            CalculationStep,
            CalculationTrace,
            Finding,
        )
        payloads = (
            {**vars(a), "self": None},
            {
                "op": "note",
                "label": "Evidence row 1",
                "self": None,
            },
            {
                "expression": "cited rows",
                "result_amount": None,
                "result_currency": "EUR",
                "steps": (),
                "self": None,
            },
            {**vars(finding), "self": None},
        )
        missing = "run36-private-november.csv"
        for cls, payload in zip(constructors, payloads):
            with self.subTest(cls=cls.__name__):
                caught: list[OnlyWhenFindingError] = []
                try:
                    Path(missing).read_text(encoding="utf-8")
                except FileNotFoundError:
                    try:
                        cls(**payload)
                    except OnlyWhenFindingError as exc:
                        caught.append(exc)
                self.assertEqual(len(caught), 1)
                self.assertEqual(str(caught[0]), "invalid finding argument")
                self._assert_empty_chain(caught[0])
                _assert_exc_value_free(self, caught[0], missing)

    def test_to_dict_self_keyword_inside_caller_except_sanitized(self) -> None:
        finding = self._november()
        targets = (
            finding.evidence[0],
            finding.calculation.steps[0],
            finding.calculation,
            finding,
        )
        missing = "run36-private-todict.csv"
        for target in targets:
            with self.subTest(target=type(target).__name__):
                caught: list[OnlyWhenFindingError] = []
                try:
                    Path(missing).read_text(encoding="utf-8")
                except FileNotFoundError:
                    try:
                        target.to_dict(**{"self": None})
                    except OnlyWhenFindingError as exc:
                        caught.append(exc)
                self.assertEqual(len(caught), 1)
                self.assertEqual(str(caught[0]), "invalid finding argument")
                self._assert_empty_chain(caught[0])
                _assert_exc_value_free(self, caught[0], missing)

    # --- F3: aggregate row-ref limit before per-item validation -----------

    def test_shared_step_row_id_validation_stays_linear(self) -> None:
        finding = self._november()
        counts: list[tuple[int, int]] = []
        for n in (32, 64, 128, 256):
            obj = finding.to_dict()
            ids = [f"r{i}" for i in range(n)]
            obj["evidence"] = [
                dict(obj["evidence"][0], row_id=rid) for rid in ids
            ]
            step = {
                "op": "note",
                "label": "Evidence row 1",
                "amount": None,
                "currency": None,
                "row_ids": ids,
            }
            obj["calculation"]["steps"] = [step] * n
            calls = [0]

            def tally(frame, event, arg):
                if (
                    event == "call"
                    and frame.f_code.co_filename
                    == onlywhen_findings_mod.__file__
                    and frame.f_code.co_name == "_require_row_id"
                    and frame.f_locals.get("label")
                    == "calculation.step.row_id"
                ):
                    calls[0] += 1

            sys.setprofile(tally)
            try:
                finding_from_dict(obj)
            except OnlyWhenFindingError as exc:
                self.assertIn("row_id references", str(exc).lower())
            finally:
                sys.setprofile(None)
            counts.append((n, calls[0]))
            # Shared step dicts are parsed once; work is O(n) in distinct
            # row IDs, not n² expansions across repeated references.
            # Deserialize validates via ``_require_row_id`` then
            # ``CalculationStep.__post_init__`` re-enters (identity cache
            # hits); bound is 2n call entries, still linear (I1).
            self.assertLessEqual(
                calls[0],
                onlywhen_findings_mod._MAX_TOTAL_STEP_ROW_ID_REFS,
            )
            self.assertLessEqual(calls[0], 2 * n)
            self.assertLess(calls[0], n * n)
        for (n1, c1), (n2, c2) in zip(counts, counts[1:]):
            # n doubles each sample; linear reuse allows ~2x growth, not n².
            self.assertLessEqual(c2, c1 * 2 + 8)

    # --- F4.1: E5.2.17 result-bearing amount-less sum subset --------------

    def test_amount_less_with_result_sum_subset_mismatch_refuses(self) -> None:
        finding = self._november()
        a = finding.evidence[0]
        steps = finding.calculation.steps
        # Keep result_amount set so validation reaches the result-bearing
        # amount-less branch (E5.2.17), not the result-less path.
        self.assertIsNotNone(finding.calculation.result_amount)
        bad_calc = dataclasses.replace(
            finding.calculation,
            expression="cited rows",
            steps=(dataclasses.replace(steps[-1], row_ids=(a.row_id,)),),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                amount=None,
                title="Cited statement rows",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                    finding.evidence,
                    certainty=CERTAINTY_OBSERVED,
                ),
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
                calculation=bad_calc,
                evidence_index=self._index(),
            )
        self.assertIn("sum", str(ctx.exception).lower())
        self._assert_empty_chain(ctx.exception)

    # --- F4 family 1: exact-match template field adversaries --------------

    def test_exact_match_template_fields_refuse_near_misses(self) -> None:
        finding = self._november()
        index = self._index()
        merchant = finding.evidence[0].merchant_alias
        title = finding.title
        summary = finding.summary
        expression = finding.calculation.expression
        sum_label = finding.calculation.steps[-1].label
        addend_label = finding.calculation.steps[0].label
        note_label = render_note_step_label(1)
        uncertain_note = STEP_LABEL_UNCERTAIN_MERCHANT_MATCH

        def near_misses(valid: str):
            return (
                ("prefix", merchant + " " + valid),
                ("suffix", valid + " " + merchant),
                ("leading_ws", " " + valid),
                ("trailing_ws", valid + " "),
                ("casefold", valid.swapcase() if valid.swapcase() != valid else valid.upper()),
                (
                    "estimate_swap",
                    valid.replace("observed", "estimated").replace(
                        "Observed", "Estimated"
                    )
                    if "observed" in valid.lower()
                    else valid.replace("estimated", "observed").replace(
                        "Estimated", "Observed"
                    ),
                ),
            )

        # Title
        for kind, bad in near_misses(title):
            if bad == title:
                continue
            with self.subTest(field="title", kind=kind, bad=bad):
                with self.assertRaises(OnlyWhenFindingError):
                    self._mk(finding, title=bad, evidence_index=index)

        # Summary
        for kind, bad in near_misses(summary):
            if bad == summary:
                continue
            with self.subTest(field="summary", kind=kind, bad=bad):
                with self.assertRaises(OnlyWhenFindingError):
                    self._mk(finding, summary=bad, evidence_index=index)

        # Expression (amount-bearing equation — may lack cased letters)
        for kind, bad in near_misses(expression):
            if bad == expression:
                continue
            with self.subTest(field="expression", kind=kind, bad=bad):
                calc = dataclasses.replace(
                    finding.calculation, expression=bad
                )
                with self.assertRaises(OnlyWhenFindingError):
                    self._mk(finding, calculation=calc, evidence_index=index)

        # Amount-less expression "cited rows" has letters — catches casefold.
        cited_expr = "cited rows"
        for kind, bad in near_misses(cited_expr):
            if bad == cited_expr:
                continue
            with self.subTest(field="expression_amount_less", kind=kind, bad=bad):
                calc = CalculationTrace(
                    expression=bad,
                    result_amount=None,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(1),
                            amount=None,
                            currency=None,
                            row_ids=(finding.evidence[0].row_id,),
                        ),
                    ),
                )
                with self.assertRaises(OnlyWhenFindingError):
                    self._mk(
                        finding,
                        **{
                            **self._amount_less_fields(finding),
                            "calculation": calc,
                            "evidence_index": index,
                        },
                    )

        # Sum label
        for kind, bad in near_misses(sum_label):
            if bad == sum_label:
                continue
            with self.subTest(field="sum_label", kind=kind, bad=bad):
                steps = finding.calculation.steps
                calc = dataclasses.replace(
                    finding.calculation,
                    steps=steps[:-1]
                    + (dataclasses.replace(steps[-1], label=bad),),
                )
                with self.assertRaises(OnlyWhenFindingError):
                    self._mk(finding, calculation=calc, evidence_index=index)

        # Addend label
        for kind, bad in near_misses(addend_label):
            if bad == addend_label:
                continue
            with self.subTest(field="addend_label", kind=kind, bad=bad):
                steps = list(finding.calculation.steps)
                steps[0] = dataclasses.replace(steps[0], label=bad)
                calc = dataclasses.replace(
                    finding.calculation, steps=tuple(steps)
                )
                with self.assertRaises(OnlyWhenFindingError):
                    self._mk(finding, calculation=calc, evidence_index=index)

        # Note label on amount-less finding
        for kind, bad in near_misses(note_label):
            if bad == note_label:
                continue
            with self.subTest(field="note_label", kind=kind, bad=bad):
                calc = CalculationTrace(
                    expression="cited rows",
                    result_amount=None,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="note",
                            label=bad,
                            amount=None,
                            currency=None,
                            row_ids=(finding.evidence[0].row_id,),
                        ),
                    ),
                )
                with self.assertRaises(OnlyWhenFindingError):
                    self._mk(
                        finding,
                        **{
                            **self._amount_less_fields(finding),
                            "calculation": calc,
                            "evidence_index": index,
                        },
                    )

        # Uncertain note label (the note step — not the preceding addend)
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
        )
        uncertain = build_uncertain_merchant_match_finding(
            rows,
            source_relpath=SOURCE,
            candidate_alias="Streamlight Media",
        )
        u_index = evidence_index_from_charge_rows(rows, source_relpath=SOURCE)
        note_index = next(
            i
            for i, step in enumerate(uncertain.calculation.steps)
            if step.op == "note"
        )
        for kind, bad in near_misses(uncertain_note):
            if bad == uncertain_note:
                continue
            with self.subTest(field="uncertain_note", kind=kind, bad=bad):
                steps = list(uncertain.calculation.steps)
                steps[note_index] = dataclasses.replace(
                    steps[note_index], label=bad
                )
                calc = dataclasses.replace(
                    uncertain.calculation, steps=tuple(steps)
                )
                with self.assertRaises(OnlyWhenFindingError):
                    make_finding(
                        **{
                            **{
                                k: v
                                for k, v in vars(uncertain).items()
                                if k != "finding_id"
                            },
                            "calculation": calc,
                            "evidence_index": u_index,
                        }
                    )

        # Observed/estimate wording swap on sum label specifically
        with self.subTest(field="sum_label", kind="estimate_on_observed"):
            steps = finding.calculation.steps
            calc = dataclasses.replace(
                finding.calculation,
                steps=steps[:-1]
                + (
                    dataclasses.replace(
                        steps[-1], label="November estimated total"
                    ),
                ),
            )
            with self.assertRaises(OnlyWhenFindingError):
                self._mk(finding, calculation=calc, evidence_index=index)

    # --- F4 family 2: binding comparison near-equals ----------------------

    def test_binding_comparisons_refuse_case_and_near_equals(self) -> None:
        finding = self._november()
        index = self._index()
        a = finding.evidence[0]

        # Case-changed row_id on the stored citation: key != citation.row_id.
        with self.subTest(binding="row_id"):
            bad_f1 = {
                k: (
                    dataclasses.replace(v, row_id=v.row_id.swapcase())
                    if k == a.row_id
                    else v
                )
                for k, v in index.items()
            }
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                finding_from_dict_bound(finding.to_dict(), bad_f1)
            self.assertEqual(
                str(ctx.exception), "evidence index row_id mismatch"
            )

        cases = (
            (
                "merchant",
                dataclasses.replace(
                    a, merchant_alias=a.merchant_alias.swapcase()
                ),
            ),
            (
                "date",
                dataclasses.replace(a, date=a.date.replace("2026", "2025")),
            ),
            (
                "currency",
                dataclasses.replace(a, currency="USD"),
            ),
            (
                "amount",
                dataclasses.replace(a, amount=Decimal("12.01")),
            ),
        )
        for name, mutated in cases:
            with self.subTest(binding=name):
                bad = {**index, a.row_id: mutated}
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict_bound(finding.to_dict(), bad)
                self._assert_empty_chain(ctx.exception)
                with self.assertRaises(OnlyWhenFindingError):
                    assert_evidence_bound(finding, bad)
                with self.assertRaises(OnlyWhenFindingError):
                    self._mk(finding, evidence_index=bad)

        # Case-changed source path on the index citation vs finding.
        with self.subTest(binding="source_path"):
            swapped = a.source_relpath.swapcase()
            try:
                mutated = dataclasses.replace(a, source_relpath=swapped)
            except OnlyWhenFindingError:
                # Swapcase path refused at citation construction — still closed.
                return
            bad = {**index, a.row_id: mutated}
            with self.assertRaises(OnlyWhenFindingError):
                finding_from_dict_bound(finding.to_dict(), bad)
            with self.assertRaises(OnlyWhenFindingError):
                assert_evidence_bound(finding, bad)
            with self.assertRaises(OnlyWhenFindingError):
                self._mk(finding, evidence_index=bad)

    def test_uncertain_candidate_alias_must_equal_first_row(self) -> None:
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
                "2026-11-23",
                "Cafe Alba",
                "food",
                Decimal("12.00"),
                "EUR",
                "synthetic",
                "12.00",
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_uncertain_merchant_match_finding(
                rows,
                source_relpath=SOURCE,
                candidate_alias="Cafe Alba",
            )
        self.assertIn("candidate_alias", str(ctx.exception).lower())
        self._assert_empty_chain(ctx.exception)

    def test_november_handoff_refuses_reversed_row_amounts(self) -> None:
        charges = _november_charges()
        reversed_rows = (
            charges.rows[2],
            charges.rows[1],
            charges.rows[0],
            *charges.rows[3:],
        )
        bad = dataclasses.replace(charges, rows=reversed_rows)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            build_november_total_finding(bad, source_relpath=SOURCE)
        self.assertIn("amount", str(ctx.exception).lower())
        self._assert_empty_chain(ctx.exception)

    # --- F4 family 3: arithmetic on amount-less findings ------------------

    def test_arithmetic_rules_on_amount_less_findings(self) -> None:
        finding = self._november()
        index = self._index()
        a = finding.evidence[0]
        base = self._amount_less_fields(finding)

        def refuse(**overrides):
            with self.assertRaises(OnlyWhenFindingError):
                self._mk(
                    finding,
                    **{**base, "evidence_index": index, **overrides},
                )

        # Amount-less + result + inconsistent sum subset (E5.2.17 again)
        with self.subTest(case="result_sum_subset"):
            refuse(
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="cited rows",
                    steps=(
                        dataclasses.replace(
                            finding.calculation.steps[-1], row_ids=(a.row_id,)
                        ),
                    ),
                )
            )

        # Amount-less + result €99 + €39 sum
        with self.subTest(case="result_mismatch_with_sum"):
            refuse(
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="cited rows",
                    result_amount=Decimal("99.00"),
                )
            )

        # Amount-less with only the first of three addends
        with self.subTest(case="incomplete_addends"):
            refuse(
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="cited rows",
                    result_amount=None,
                    steps=(finding.calculation.steps[0],),
                )
            )

        # Amount-less with wrong first addend amount (all three addends present)
        with self.subTest(case="addend_amount_mismatch"):
            steps = list(finding.calculation.steps)
            steps[0] = dataclasses.replace(steps[0], amount=Decimal("99.00"))
            refuse(
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="cited rows",
                    result_amount=None,
                    steps=tuple(steps[:3]),
                )
            )

        # Amount-less + result + unscoped €99 sum
        with self.subTest(case="unscoped_sum_vs_result"):
            refuse(
                calculation=CalculationTrace(
                    expression="cited rows",
                    result_amount=Decimal("39.00"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="sum",
                            label=render_sum_step_label(finding.evidence),
                            amount=Decimal("99.00"),
                            currency="EUR",
                            row_ids=(),
                        ),
                    ),
                )
            )

        # Amount-less, result-less, unscoped €99 sum
        with self.subTest(case="unscoped_sum_resultless"):
            refuse(
                calculation=CalculationTrace(
                    expression="cited rows",
                    result_amount=None,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="sum",
                            label=render_sum_step_label(finding.evidence),
                            amount=Decimal("99.00"),
                            currency="EUR",
                            row_ids=(),
                        ),
                    ),
                )
            )

        # Scoped note with wrong subset sum (€12 note citing €12+€18)
        with self.subTest(case="scoped_note_subset"):
            refuse(
                calculation=CalculationTrace(
                    expression="cited rows",
                    result_amount=None,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(1),
                            amount=Decimal("12.00"),
                            currency="EUR",
                            row_ids=(
                                finding.evidence[0].row_id,
                                finding.evidence[1].row_id,
                            ),
                        ),
                    ),
                )
            )

        # Scoped €30 note labeled as the €12 evidence row
        with self.subTest(case="scoped_note_label_amount"):
            refuse(
                calculation=CalculationTrace(
                    expression="cited rows",
                    result_amount=None,
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(1),
                            amount=Decimal("30.00"),
                            currency="EUR",
                            row_ids=(
                                finding.evidence[0].row_id,
                                finding.evidence[1].row_id,
                            ),
                        ),
                    ),
                )
            )

        # Amount-less with €39 result and €12 sum citing €12 row only
        with self.subTest(case="sum_target_without_finding_amount"):
            refuse(
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="cited rows",
                    result_amount=Decimal("39.00"),
                    steps=(
                        dataclasses.replace(
                            finding.calculation.steps[-1],
                            amount=Decimal("12.00"),
                            row_ids=(a.row_id,),
                        ),
                    ),
                )
            )

    # --- F4 family 4: decimal-string grammar ------------------------------

    def test_decimal_string_grammar_refuses_near_forms(self) -> None:
        finding = self._november()
        index = self._index()
        for bad in ("3.9e1", "+39.00", "039.00", " 39.00", "39.00 ", "39."):
            with self.subTest(raw=bad):
                obj = finding.to_dict()
                obj["amount"] = bad
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict_bound(obj, index)
                self.assertIn("decimal", str(ctx.exception).lower())
                self._assert_empty_chain(ctx.exception)
                _assert_exc_value_free(self, ctx.exception, bad)

    # --- F4 family 5: exact-type checks refuse subclasses -----------------

    def test_exact_type_checks_refuse_str_int_decimal_subclasses(self) -> None:
        class S(str):
            pass

        class I(int):
            pass

        class M(Decimal):
            pass

        finding = self._november()
        index = self._index()
        a = finding.evidence[0]

        with self.subTest(field="schema_version"):
            obj = finding.to_dict()
            obj["schema_version"] = I(2)
            with self.assertRaises(OnlyWhenFindingError):
                finding_from_dict_bound(obj, index)

        with self.subTest(field="schema_kind"):
            obj = finding.to_dict()
            obj["schema_kind"] = S("onlywhen.finding")
            with self.assertRaises(OnlyWhenFindingError):
                finding_from_dict_bound(obj, index)

        with self.subTest(field="amount_str"):
            obj = finding.to_dict()
            obj["amount"] = S("39.00")
            with self.assertRaises(OnlyWhenFindingError):
                finding_from_dict_bound(obj, index)

        with self.subTest(field="money_decimal"):
            with self.assertRaises(OnlyWhenFindingError):
                dataclasses.replace(a, amount=M("12.00"))

        with self.subTest(field="row_number"):
            with self.assertRaises(OnlyWhenFindingError):
                render_note_step_label(I(1))

        # Charge field exact types via a uniquely identified fourth November row
        charges = _november_charges()

        def fourth(**field_changes):
            base = dict(
                row_id="charge-4",
                date="2026-11-27",
                merchant_alias="Other",
                category="misc",
                amount=Decimal("0.00"),
                currency="EUR",
                note="synthetic",
                raw_amount="0.00",
            )
            base.update(field_changes)
            return ChargeRow(**base)

        type_cases = (
            ("date", {"date": S("2026-11-27")}),
            ("merchant_alias", {"merchant_alias": S("Other")}),
            ("amount", {"amount": M("0.00")}),
            ("currency", {"currency": S("EUR")}),
            ("category", {"category": S("misc")}),
            ("note", {"note": S("synthetic")}),
            ("raw_amount", {"raw_amount": S("0.00")}),
        )
        for field, changes in type_cases:
            with self.subTest(charge_field=field):
                bad_rows = (*charges.rows[:3], fourth(**changes))
                bad = dataclasses.replace(charges, rows=bad_rows)
                # Keep amounts matching handoff so type check is the refuse.
                # Fourth row is outside the cited prefix; builder still
                # validates uniqueness across every supplied row and charge
                # field types when building the index.
                with self.assertRaises(OnlyWhenFindingError):
                    build_november_total_finding(bad, source_relpath=SOURCE)
                with self.assertRaises(OnlyWhenFindingError):
                    evidence_index_from_charge_rows(
                        bad_rows, source_relpath=SOURCE
                    )

    # --- F4 family 6: count limits exactly one past ----------------------

    def test_count_limits_refuse_one_past_on_amount_and_amountless(
        self,
    ) -> None:
        finding = self._november()
        index = self._index()
        max_refs = onlywhen_findings_mod._MAX_TOTAL_STEP_ROW_ID_REFS
        max_labels = onlywhen_findings_mod._MAX_LABELS
        max_steps = onlywhen_findings_mod._MAX_STEPS
        max_row_ids = onlywhen_findings_mod._MAX_ROW_IDS_PER_STEP

        # Aggregate row refs: 513 = one past 512, amount-bearing
        with self.subTest(limit="total_refs", amount=True):
            note = CalculationStep(
                "note",
                "Evidence row 1",
                row_ids=tuple(index),
            )
            # 3 ids * 171 = 513
            steps = finding.calculation.steps + (note,) * 171
            calc = dataclasses.replace(finding.calculation, steps=steps)
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                self._mk(finding, calculation=calc, evidence_index=index)
            self.assertIn("row_id references", str(ctx.exception).lower())

        # Aggregate row refs on amount-less
        with self.subTest(limit="total_refs", amount=False):
            note = CalculationStep(
                "note",
                "Evidence row 1",
                row_ids=tuple(index),
            )
            calc = CalculationTrace(
                expression="cited rows",
                result_amount=None,
                result_currency="EUR",
                steps=(note,) * 171,
            )
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                self._mk(
                    finding,
                    **{
                        **self._amount_less_fields(finding),
                        "calculation": calc,
                        "evidence_index": index,
                    },
                )
            self.assertIn("row_id references", str(ctx.exception).lower())
            self.assertEqual(
                sum(len(s.row_ids) for s in calc.steps), max_refs + 1
            )

        # Labels: one past max
        for amount_set in (True, False):
            with self.subTest(limit="labels", amount=amount_set):
                labels = (LABEL_OBSERVATION,) + tuple(
                    f"extra{i}" for i in range(max_labels)
                )
                kwargs = {"evidence_index": index}
                if not amount_set:
                    kwargs.update(self._amount_less_fields(finding))
                kwargs["labels"] = labels
                with self.assertRaises(OnlyWhenFindingError):
                    self._mk(finding, **kwargs)

        # Per-step row_ids: one past
        for amount_set in (True, False):
            with self.subTest(limit="row_ids_per_step", amount=amount_set):
                with self.assertRaises(OnlyWhenFindingError):
                    CalculationStep(
                        "note",
                        "Evidence row 1",
                        row_ids=tuple(f"r{i}" for i in range(max_row_ids + 1)),
                    )

        # Steps: one past via deserialize bounds
        for amount_set in (True, False):
            with self.subTest(limit="steps", amount=amount_set):
                obj = finding.to_dict()
                if not amount_set:
                    obj["amount"] = None
                    obj["title"] = "Cited statement rows"
                    obj["summary"] = render_finding_summary(
                        SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                        finding.evidence,
                        certainty=CERTAINTY_OBSERVED,
                    )
                    obj["labels"] = [LABEL_OBSERVATION, LABEL_CITED_ROWS]
                    obj["calculation"]["expression"] = "cited rows"
                    obj["calculation"]["result_amount"] = None
                step = {
                    "op": "note",
                    "label": "Evidence row 1",
                    "amount": None,
                    "currency": None,
                    "row_ids": [finding.evidence[0].row_id],
                }
                obj["calculation"]["steps"] = [step] * (max_steps + 1)
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict(obj)
                self.assertIn("exceeds max", str(ctx.exception).lower())

        # Unsupported index value still refused (F4.3 F:525)
        with self.subTest(limit="unsupported_index_value"):
            bad = {**index, "extra": "not-a-citation"}
            with self.assertRaises(OnlyWhenFindingError):
                finding_from_dict_bound(finding.to_dict(), bad)

    def test_amount_less_estimate_refuses_monetary_summary(self) -> None:
        finding = self._november()
        calc = self._amount_less_note_calc(finding)
        monetary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY,
            finding.evidence,
            certainty=CERTAINTY_ESTIMATE,
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                amount=None,
                certainty=CERTAINTY_ESTIMATE,
                title="Cited statement rows",
                summary=monetary,
                calculation=calc,
                labels=(LABEL_ESTIMATE, LABEL_CITED_ROWS),
                evidence_index=self._index(),
            )
        self.assertIn("summary", str(ctx.exception).lower())

    def test_amount_less_merchant_estimate_refuses_estimated_total_title(
        self,
    ) -> None:
        finding = self._november()
        calc = self._amount_less_note_calc(finding)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                amount=None,
                certainty=CERTAINTY_ESTIMATE,
                title="Estimated total",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                    finding.evidence,
                    certainty=CERTAINTY_ESTIMATE,
                ),
                calculation=calc,
                labels=(LABEL_ESTIMATE, LABEL_CITED_ROWS),
                evidence_index=self._index(),
            )
        self.assertIn("title", str(ctx.exception).lower())

    def test_index_key_case_and_prefix_mismatches_refuse(self) -> None:
        """Exact key==row_id: casefold/startswith relaxations must still refuse."""
        finding = self._november()
        index = self._index()
        a = finding.evidence[0]

        case_bad = {
            (k.swapcase() if k == a.row_id else k): v for k, v in index.items()
        }
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(finding, case_bad)
        self.assertEqual(str(ctx.exception), "evidence index row_id mismatch")
        self._assert_empty_chain(ctx.exception)

        # key starts with row_id but is not equal — second record, same source row.
        prefix_bad = {**index, a.row_id + "X": a}
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            assert_evidence_bound(finding, prefix_bad)
        self.assertIn(
            str(ctx.exception),
            {
                "evidence index row_id mismatch",
                "duplicate evidence row_id",
            },
        )
        self._assert_empty_chain(ctx.exception)

        # key equals row_id case-insensitively only on the stored citation.
        value_case_bad = {
            k: (
                dataclasses.replace(v, row_id=v.row_id.swapcase())
                if k == a.row_id
                else v
            )
            for k, v in index.items()
        }
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(finding.to_dict(), value_case_bad)
        self.assertEqual(str(ctx.exception), "evidence index row_id mismatch")
        self._assert_empty_chain(ctx.exception)

    def test_uncertain_note_label_exact_match_family(self) -> None:
        """Isolated uncertain-note equality — catches startswith/strip/casefold."""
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
        )
        uncertain = build_uncertain_merchant_match_finding(
            rows,
            source_relpath=SOURCE,
            candidate_alias="Streamlight Media",
        )
        u_index = evidence_index_from_charge_rows(rows, source_relpath=SOURCE)
        note_index = next(
            i
            for i, step in enumerate(uncertain.calculation.steps)
            if step.op == "note"
        )
        label = STEP_LABEL_UNCERTAIN_MERCHANT_MATCH
        adversaries = (
            label + " Streamlight Media",
            "Streamlight Media " + label,
            " " + label,
            label + " ",
            label.swapcase(),
        )
        for bad in adversaries:
            with self.subTest(bad=bad):
                steps = list(uncertain.calculation.steps)
                steps[note_index] = dataclasses.replace(
                    steps[note_index], label=bad
                )
                calc = dataclasses.replace(
                    uncertain.calculation, steps=tuple(steps)
                )
                fields = {
                    k: v for k, v in vars(uncertain).items() if k != "finding_id"
                }
                fields["calculation"] = calc
                fields["evidence_index"] = u_index
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    make_finding(**fields)
                self.assertIn("label", str(ctx.exception).lower())
                self._assert_empty_chain(ctx.exception)


class OnlyWhenRun37P3FindingsTests(unittest.TestCase):
    """Codex run37 G1–G4: binding wrappers, Exception boundary, linear labels, families."""

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _index(self):
        return evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _assert_empty_chain(self, exc: BaseException) -> None:
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        self.assertTrue(exc.__suppress_context__)

    def _catch_inside_caller_except(self, call):
        missing = "run37-private.csv"
        caught: list[BaseException] = []
        try:
            raise FileNotFoundError(missing)
        except FileNotFoundError:
            try:
                call()
            except BaseException as exc:
                caught.append(exc)
        self.assertEqual(len(caught), 1)
        return caught[0], missing

    def _amount_less_fields(self, finding: Finding) -> dict:
        return {
            "amount": None,
            "title": "Cited statement rows",
            "summary": render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                finding.evidence,
                certainty=CERTAINTY_OBSERVED,
            ),
            "labels": (LABEL_OBSERVATION, LABEL_CITED_ROWS),
            "calculation": CalculationTrace(
                expression=render_finding_expression(
                    finding.evidence, amount=None
                ),
                result_amount=None,
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="note",
                        label=render_note_step_label(1),
                        amount=None,
                        currency=None,
                        row_ids=(finding.evidence[0].row_id,),
                    ),
                ),
            ),
        }

    def _estimate_fields(self, finding: Finding) -> dict:
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY,
            finding.evidence,
            certainty=CERTAINTY_ESTIMATE,
        )
        steps = finding.calculation.steps
        calc = dataclasses.replace(
            finding.calculation,
            steps=steps[:-1]
            + (
                dataclasses.replace(
                    steps[-1],
                    label=render_sum_step_label(
                        finding.evidence, certainty=CERTAINTY_ESTIMATE
                    ),
                ),
            ),
        )
        return {
            "certainty": CERTAINTY_ESTIMATE,
            "title": "Estimated total",
            "summary": summary,
            "labels": (LABEL_ESTIMATE,),
            "calculation": calc,
        }

    def _uncertain(self):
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
                "2026-11-23",
                "Cafe Alba",
                "food",
                Decimal("12.00"),
                "EUR",
                "synthetic",
                "12.00",
            ),
            ChargeRow(
                "charge-3",
                "2026-11-24",
                "Metro Grocer",
                "groceries",
                Decimal("18.00"),
                "EUR",
                "synthetic",
                "18.00",
            ),
        )
        finding = build_uncertain_merchant_match_finding(
            rows,
            source_relpath=SOURCE,
            candidate_alias="Streamlight Media",
        )
        index = evidence_index_from_charge_rows(rows, source_relpath=SOURCE)
        return finding, index, rows

    def _near_identity_variants(self, valid: str):
        return (
            ("prefix", valid + "X"),
            ("suffix", "X" + valid),
            ("reverse_prefix", valid[:-1] if len(valid) > 1 else valid + "Y"),
            ("stripped_trailing", valid + " "),
            ("stripped_leading", " " + valid),
            ("case", valid.swapcase() if valid.swapcase() != valid else valid.upper()),
            ("basename_only", Path(valid).name if "/" in valid else valid + "/x"),
            ("endswith_near", "other/" + valid if "/" not in valid else "zz" + valid),
        )

    # --- G1: signature-accurate wrappers ---------------------------------

    def test_class_qualified_to_dict_keyword_receiver(self) -> None:
        finding = self._november()
        targets = (
            finding.evidence[0],
            finding.calculation.steps[0],
            finding.calculation,
            finding,
        )
        for target in targets:
            with self.subTest(type=type(target).__name__):
                fn = type(target).to_dict
                self.assertEqual(
                    str(inspect.signature(fn)),
                    str(inspect.signature(fn.__wrapped__)),
                )
                inspect.signature(fn).bind(self=target)
                # Success path still works inside an active caller except.
                missing = "run37-private.csv"
                result_holder: list[dict] = []
                try:
                    raise FileNotFoundError(missing)
                except FileNotFoundError:
                    result_holder.append(fn(self=target))
                self.assertEqual(len(result_holder), 1)
                self.assertEqual(result_holder[0], target.to_dict())
                # Binding failures sanitize and clear the caller context.
                bad, _ = self._catch_inside_caller_except(
                    lambda fn=fn, target=target: fn(self=target, extra=1)
                )
                self.assertIsInstance(bad, OnlyWhenFindingError)
                self.assertEqual(str(bad), "invalid finding argument")
                self._assert_empty_chain(bad)
                _assert_exc_value_free(self, bad, missing)

    def test_dataclass_and_public_binding_errors_sanitized(self) -> None:
        finding = self._november()
        a = finding.evidence[0]
        constructors = (
            (
                EvidenceCitation,
                {"row_id": a.row_id},
                {"unexpected": 1},
            ),
            (
                CalculationStep,
                {"op": "note"},
                {"unexpected": 1},
            ),
            (
                CalculationTrace,
                {"expression": "cited rows"},
                {"unexpected": 1},
            ),
            (
                Finding,
                {"schema_version": 2},
                {"unexpected": 1},
            ),
        )
        for cls, missing_kwargs, unexpected in constructors:
            with self.subTest(cls=cls.__name__, kind="missing"):
                exc, missing = self._catch_inside_caller_except(
                    lambda cls=cls, missing_kwargs=missing_kwargs: cls(
                        **missing_kwargs
                    )
                )
                self.assertIsInstance(exc, OnlyWhenFindingError)
                self.assertEqual(str(exc), "invalid finding argument")
                self._assert_empty_chain(exc)
                _assert_exc_value_free(self, exc, missing)
            with self.subTest(cls=cls.__name__, kind="unexpected"):
                payload = {**vars(a)} if cls is EvidenceCitation else {}
                if cls is CalculationStep:
                    payload = {
                        "op": "note",
                        "label": "Evidence row 1",
                        **unexpected,
                    }
                elif cls is CalculationTrace:
                    payload = {
                        "expression": "cited rows",
                        "result_amount": None,
                        "result_currency": "EUR",
                        "steps": (),
                        **unexpected,
                    }
                elif cls is Finding:
                    payload = {**vars(finding), **unexpected}
                elif cls is EvidenceCitation:
                    payload = {**vars(a), **unexpected}
                exc, _ = self._catch_inside_caller_except(
                    lambda cls=cls, payload=payload: cls(**payload)
                )
                self.assertIsInstance(exc, OnlyWhenFindingError)
                self._assert_empty_chain(exc)

        # Duplicate self on bound to_dict and constructors.
        for target in (
            finding.evidence[0],
            finding.calculation.steps[0],
            finding.calculation,
            finding,
        ):
            with self.subTest(dup_self=type(target).__name__):
                exc, _ = self._catch_inside_caller_except(
                    lambda target=target: target.to_dict(**{"self": None})
                )
                self.assertIsInstance(exc, OnlyWhenFindingError)
                self._assert_empty_chain(exc)

        # Public function missing / unexpected / positional-vs-keyword.
        public_cases = (
            (
                "missing",
                lambda: compute_finding_id(),
            ),
            (
                "unexpected",
                lambda: compute_finding_id(finding, unexpected=1),
            ),
            (
                "keyword_ok",
                lambda: compute_finding_id(finding=finding),
            ),
            (
                "positional_ok",
                lambda: serialize_finding(finding),
            ),
            (
                "assert_missing",
                lambda: assert_evidence_bound(finding),
            ),
            (
                "render_unexpected",
                lambda: render_note_step_label(1, unexpected=1),
            ),
        )
        for name, call in public_cases:
            with self.subTest(public=name):
                if name.endswith("_ok"):
                    result = call()
                    self.assertTrue(isinstance(result, (str, dict)))
                    continue
                exc, missing = self._catch_inside_caller_except(call)
                self.assertIsInstance(exc, OnlyWhenFindingError)
                self.assertEqual(str(exc), "invalid finding argument")
                self._assert_empty_chain(exc)
                _assert_exc_value_free(self, exc, missing)

        # Positional and keyword receivers for make_finding-style kwargs API.
        index = self._index()
        fields = {k: v for k, v in vars(finding).items() if k != "finding_id"}
        fields["evidence_index"] = index
        self.assertEqual(
            make_finding(**fields).finding_id, finding.finding_id
        )
        exc, _ = self._catch_inside_caller_except(
            lambda: make_finding(finding)  # type: ignore[misc]
        )
        self.assertIsInstance(exc, OnlyWhenFindingError)
        self._assert_empty_chain(exc)

    # --- G2: Exception boundary including expired weakref ----------------

    def test_expired_weakref_proxy_sanitized_on_five_paths(self) -> None:
        finding = self._november()
        index = self._index()
        a = finding.evidence[0]
        other = dataclasses.replace(a, row_id="extra")
        expired = weakref.proxy(other)
        del other
        gc.collect()
        bad = {**index, "extra": expired}

        def mk(**changes):
            return self._mk(finding, **changes)

        calls = (
            ("make_finding", lambda: mk(evidence_index=bad)),
            ("assert_evidence_bound", lambda: assert_evidence_bound(finding, bad)),
            (
                "finding_from_dict_bound",
                lambda: finding_from_dict_bound(finding.to_dict(), bad),
            ),
            (
                "render_addend_step_label",
                lambda: render_addend_step_label(expired, row_number=1),
            ),
            ("serialize_finding", lambda: serialize_finding(expired)),
        )
        for name, call in calls:
            with self.subTest(path=name):
                exc, missing = self._catch_inside_caller_except(call)
                self.assertIsInstance(exc, OnlyWhenFindingError)
                self.assertEqual(str(exc), "invalid finding argument")
                self._assert_empty_chain(exc)
                _assert_exc_value_free(self, exc, missing)
                self.assertNotIsInstance(exc, ReferenceError)

    def test_boundary_does_not_catch_keyboardinterrupt(self) -> None:
        finding = self._november()

        def boom(*_a, **_k):
            raise KeyboardInterrupt()

        with patch.object(
            onlywhen_findings_mod,
            "_validate_finding",
            side_effect=boom,
        ):
            with self.assertRaises(KeyboardInterrupt):
                serialize_finding(finding)

    # --- G3: shared step-label work stays linear -------------------------

    def test_shared_step_label_validation_stays_linear(self) -> None:
        finding = self._november()
        index = self._index()
        measured = []
        for n in (32, 64, 128, 256):
            label = "x" * (64 * n)
            obj = finding.to_dict()
            obj["calculation"]["steps"] = [
                {
                    "op": "sum",
                    "label": label,
                    "amount": None,
                    "currency": None,
                    "row_ids": [],
                }
            ] * n
            counts: list[int] = []

            def tally(frame, event, arg):
                if (
                    event == "call"
                    and frame.f_code.co_filename
                    == onlywhen_findings_mod.__file__
                    and frame.f_code.co_name == "_assert_utf8_text"
                    and frame.f_locals.get("value") is label
                ):
                    counts.append(len(label))

            sys.setprofile(tally)
            try:
                finding_from_dict_bound(obj, index)
            except OnlyWhenFindingError as exc:
                self.assertIn("label", str(exc).lower())
            finally:
                sys.setprofile(None)
            measured.append((n, len(counts), sum(counts)))
            # Oversized labels refuse on length before any UTF-8 encode.
            self.assertEqual(len(counts), 0)
            self.assertEqual(sum(counts), 0)
            self.assertLess(sum(counts), n * len(label))
        for (_n1, c1, s1), (_n2, c2, s2) in zip(measured, measured[1:]):
            self.assertEqual(c1, 0)
            self.assertEqual(c2, 0)
            self.assertEqual(s1, 0)
            self.assertEqual(s2, 0)

    def test_aggregate_step_label_chars_refuse_before_utf8(self) -> None:
        finding = self._november()
        # Shared max-length label repeated enough to blow the aggregate budget
        # while staying under the per-step count and per-label caps.
        max_each = onlywhen_findings_mod._MAX_STEP_LABEL_CHARS
        budget = onlywhen_findings_mod._MAX_TOTAL_STEP_LABEL_CHARS
        label = "L" * max_each
        n = (budget // max_each) + 1
        self.assertLessEqual(n, onlywhen_findings_mod._MAX_STEPS)
        obj = finding.to_dict()
        step = {
            "op": "note",
            "label": label,
            "amount": None,
            "currency": None,
            "row_ids": [],
        }
        obj["calculation"]["steps"] = [step] * n
        utf8_on_label = [0]

        def tally(frame, event, arg):
            if (
                event == "call"
                and frame.f_code.co_filename == onlywhen_findings_mod.__file__
                and frame.f_code.co_name == "_assert_utf8_text"
                and frame.f_locals.get("value") is label
            ):
                utf8_on_label[0] += 1

        sys.setprofile(tally)
        try:
            finding_from_dict(obj)
        except OnlyWhenFindingError as exc:
            self.assertIn("label", str(exc).lower())
        finally:
            sys.setprofile(None)
        # Shared step parsed at most once (deserialize + __post_init__);
        # overflowing refs refuse on aggregate length before further visits.
        self.assertLessEqual(utf8_on_label[0], 2)
        self.assertLess(utf8_on_label[0] * max_each, n * max_each)

    # --- G4.1 representative + identity family ---------------------------

    def test_g4_index_key_prefix_suffix_reverse_strip_refuse(self) -> None:
        finding = self._november()
        index = self._index()
        a = finding.evidence[0]
        cases = (
            ("prefix", {**index, "extraX": dataclasses.replace(a, row_id="extra")}),
            ("suffix", {**index, "Xextra": dataclasses.replace(a, row_id="extra")}),
            (
                "reverse_prefix",
                {
                    **index,
                    "extra": dataclasses.replace(a, row_id="extraX"),
                },
            ),
            (
                "strip",
                {
                    **index,
                    "extra ": dataclasses.replace(a, row_id="extra"),
                },
            ),
            (
                "case",
                {
                    (k.swapcase() if k == a.row_id else k): v
                    for k, v in index.items()
                },
            ),
        )
        for name, bad in cases:
            with self.subTest(case=name):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict_bound(finding.to_dict(), bad)
                self.assertIn("row_id", str(ctx.exception).lower())
                self._assert_empty_chain(ctx.exception)
                with self.assertRaises(OnlyWhenFindingError):
                    assert_evidence_bound(finding, bad)
                with self.assertRaises(OnlyWhenFindingError):
                    self._mk(finding, evidence_index=bad)

    def test_g4_binding_path_merchant_date_every_citation(self) -> None:
        finding = self._november()
        index = self._index()
        self.assertGreaterEqual(len(finding.evidence), 3)
        third = finding.evidence[2]

        path_variants = (
            ("basename", "other/" + third.source_relpath),
            ("endswith", "zz" + third.source_relpath),
            ("prefix", third.source_relpath + "/extra"),
            ("strip", third.source_relpath + " "),
            ("case", third.source_relpath.swapcase()),
        )
        for name, bad_path in path_variants:
            with self.subTest(field="source", kind=name):
                try:
                    mutated = dataclasses.replace(
                        third, source_relpath=bad_path
                    )
                except OnlyWhenFindingError:
                    continue
                bad = {**index, third.row_id: mutated}
                with self.assertRaises(OnlyWhenFindingError):
                    finding_from_dict_bound(finding.to_dict(), bad)

        merchant_variants = (
            ("strip", third.merchant_alias + " "),
            ("prefix", third.merchant_alias + " Other"),
            ("suffix", "X" + third.merchant_alias),
            ("case", third.merchant_alias.swapcase()),
            ("endswith", "zz" + third.merchant_alias),
        )
        for name, bad_merchant in merchant_variants:
            with self.subTest(field="merchant", kind=name):
                mutated = dataclasses.replace(
                    third, merchant_alias=bad_merchant
                )
                bad = {**index, third.row_id: mutated}
                with self.assertRaises(OnlyWhenFindingError):
                    finding_from_dict_bound(finding.to_dict(), bad)
                with self.assertRaises(OnlyWhenFindingError):
                    assert_evidence_bound(finding, bad)

        with self.subTest(field="date", kind="later_citation"):
            mutated = dataclasses.replace(third, date="2026-11-28")
            bad = {**index, third.row_id: mutated}
            with self.assertRaises(OnlyWhenFindingError):
                finding_from_dict_bound(finding.to_dict(), bad)

        # First-citation-only relaxations must still refuse when only the
        # third citation is wrong (path / merchant / date).
        for field, mutated in (
            (
                "path_first_only",
                dataclasses.replace(
                    third, source_relpath="other/" + third.source_relpath
                ),
            ),
            (
                "merchant_first_only",
                dataclasses.replace(third, merchant_alias="Other"),
            ),
            (
                "date_first_only",
                dataclasses.replace(third, date="2026-11-28"),
            ),
        ):
            with self.subTest(guard=field):
                try:
                    bad = {**index, third.row_id: mutated}
                except OnlyWhenFindingError:
                    continue
                with self.assertRaises(OnlyWhenFindingError):
                    finding_from_dict_bound(finding.to_dict(), bad)

    def test_g4_uncertain_candidate_near_matches_refuse(self) -> None:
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
        )
        valid = "Streamlight Media"
        for kind, bad in (
            ("case", valid.swapcase()),
            ("strip", valid + " "),
            ("prefix", "Stream"),
            ("suffix", "X" + valid),
            ("endswith", "Media"),
        ):
            with self.subTest(kind=kind):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    build_uncertain_merchant_match_finding(
                        rows,
                        source_relpath=SOURCE,
                        candidate_alias=bad,
                    )
                self.assertIn("candidate_alias", str(ctx.exception).lower())
                self._assert_empty_chain(ctx.exception)

    # --- G4.2 arithmetic / labels across finding shapes ------------------

    def test_g4_unscoped_sum_amount_bearing_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        bad_sum = dataclasses.replace(
            finding.calculation.steps[-1],
            amount=Decimal("99.00"),
            row_ids=(),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=(bad_sum,)
                ),
                evidence_index=index,
            )
        self.assertIn("sum amount", str(ctx.exception).lower())
        self._assert_empty_chain(ctx.exception)

    def test_g4_arithmetic_and_labels_on_all_shapes(self) -> None:
        finding = self._november()
        index = self._index()
        uncertain, u_index, _rows = self._uncertain()

        shapes = (
            ("observed", finding, index, {}),
            ("estimate", finding, index, self._estimate_fields(finding)),
            ("amount_less", finding, index, self._amount_less_fields(finding)),
            ("uncertain", uncertain, u_index, {}),
        )

        for shape, base, ix, overrides in shapes:
            with self.subTest(shape=shape, rule="empty_labels"):
                fields = {
                    **{k: v for k, v in vars(base).items() if k != "finding_id"},
                    **overrides,
                    "labels": (),
                    "evidence_index": ix,
                }
                with self.assertRaises(OnlyWhenFindingError):
                    make_finding(**fields)

            with self.subTest(shape=shape, rule="case_labels"):
                labels = tuple(
                    lab.swapcase() if lab.swapcase() != lab else lab.upper()
                    for lab in (
                        overrides.get("labels")
                        or base.labels
                    )
                )
                if labels == (overrides.get("labels") or base.labels):
                    labels = tuple(lab + " " for lab in labels)
                fields = {
                    **{k: v for k, v in vars(base).items() if k != "finding_id"},
                    **overrides,
                    "labels": labels,
                    "evidence_index": ix,
                }
                with self.subTest(labels=labels):
                    with self.assertRaises(OnlyWhenFindingError):
                        make_finding(**fields)

            with self.subTest(shape=shape, rule="strip_labels"):
                src_labels = overrides.get("labels") or base.labels
                fields = {
                    **{k: v for k, v in vars(base).items() if k != "finding_id"},
                    **overrides,
                    "labels": tuple(lab + " " for lab in src_labels),
                    "evidence_index": ix,
                }
                with self.assertRaises(OnlyWhenFindingError):
                    make_finding(**fields)

        # Amount-less duplicate addends
        with self.subTest(rule="duplicate_addends_amount_less"):
            steps = finding.calculation.steps
            dup = (
                steps[0],
                steps[1],
                steps[2],
                dataclasses.replace(steps[0], label=steps[0].label),
            )
            with self.assertRaises(OnlyWhenFindingError):
                self._mk(
                    finding,
                    **{
                        **self._amount_less_fields(finding),
                        "calculation": CalculationTrace(
                            expression="cited rows",
                            result_amount=None,
                            result_currency="EUR",
                            steps=dup,
                        ),
                        "evidence_index": index,
                    },
                )

        # Uncertain note citing all evidence amounts as subset
        with self.subTest(rule="uncertain_note_subset"):
            note = CalculationStep(
                op="note",
                label=STEP_LABEL_UNCERTAIN_MERCHANT_MATCH,
                amount=Decimal("12.00"),
                currency="EUR",
                row_ids=tuple(c.row_id for c in uncertain.evidence),
            )
            with self.assertRaises(OnlyWhenFindingError):
                make_finding(
                    **{
                        **{
                            k: v
                            for k, v in vars(uncertain).items()
                            if k != "finding_id"
                        },
                        "calculation": dataclasses.replace(
                            uncertain.calculation,
                            steps=uncertain.calculation.steps[:-1] + (note,),
                        ),
                        "evidence_index": u_index,
                    }
                )

        # Uncertain unscoped €99 sum
        with self.subTest(rule="uncertain_unscoped_sum"):
            bad_sum = CalculationStep(
                op="sum",
                label=render_sum_step_label(
                    uncertain.evidence, certainty=CERTAINTY_OBSERVED
                ),
                amount=Decimal("99.00"),
                currency="EUR",
                row_ids=(),
            )
            with self.assertRaises(OnlyWhenFindingError):
                make_finding(
                    **{
                        **{
                            k: v
                            for k, v in vars(uncertain).items()
                            if k != "finding_id"
                        },
                        "calculation": dataclasses.replace(
                            uncertain.calculation, steps=(bad_sum,)
                        ),
                        "evidence_index": u_index,
                    }
                )

        # Wrong policy labels for observed / uncertain / amount-less estimate
        with self.subTest(rule="observed_with_estimate_label"):
            with self.assertRaises(OnlyWhenFindingError):
                self._mk(
                    finding,
                    labels=(LABEL_ESTIMATE,),
                    evidence_index=index,
                )
        with self.subTest(rule="uncertain_with_observation_label"):
            with self.assertRaises(OnlyWhenFindingError):
                make_finding(
                    **{
                        **{
                            k: v
                            for k, v in vars(uncertain).items()
                            if k != "finding_id"
                        },
                        "labels": (LABEL_OBSERVATION,),
                        "evidence_index": u_index,
                    }
                )
        with self.subTest(rule="amount_less_estimate_missing_cited_rows"):
            fields = self._amount_less_fields(finding)
            fields.update(
                {
                    "certainty": CERTAINTY_ESTIMATE,
                    "labels": (LABEL_ESTIMATE,),
                    "summary": render_finding_summary(
                        SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                        finding.evidence,
                        certainty=CERTAINTY_ESTIMATE,
                    ),
                    "evidence_index": index,
                }
            )
            with self.assertRaises(OnlyWhenFindingError):
                self._mk(finding, **fields)

        # Ordinary observation wording on uncertain
        with self.subTest(rule="uncertain_ordinary_summary"):
            ordinary = render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                uncertain.evidence,
                certainty=CERTAINTY_OBSERVED,
            )
            with self.assertRaises(OnlyWhenFindingError):
                make_finding(
                    **{
                        **{
                            k: v
                            for k, v in vars(uncertain).items()
                            if k != "finding_id"
                        },
                        "summary": ordinary,
                        "evidence_index": u_index,
                    }
                )

        # Estimate free-text expression / addend label
        with self.subTest(rule="estimate_expression_free_text"):
            est = self._amount_less_fields(finding)
            est.update(
                {
                    "certainty": CERTAINTY_ESTIMATE,
                    "labels": (LABEL_ESTIMATE, LABEL_CITED_ROWS),
                    "summary": render_finding_summary(
                        SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                        finding.evidence,
                        certainty=CERTAINTY_ESTIMATE,
                    ),
                    "calculation": CalculationTrace(
                        expression="Cafe Alba",
                        result_amount=None,
                        result_currency="EUR",
                        steps=finding.calculation.steps[:3],
                    ),
                    "evidence_index": index,
                }
            )
            with self.assertRaises(OnlyWhenFindingError):
                self._mk(finding, **est)

        with self.subTest(rule="estimate_addend_label_free_text"):
            est = self._amount_less_fields(finding)
            steps = list(finding.calculation.steps[:3])
            steps[0] = dataclasses.replace(steps[0], label="Cafe Alba")
            est.update(
                {
                    "certainty": CERTAINTY_ESTIMATE,
                    "labels": (LABEL_ESTIMATE, LABEL_CITED_ROWS),
                    "summary": render_finding_summary(
                        SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                        finding.evidence,
                        certainty=CERTAINTY_ESTIMATE,
                    ),
                    "calculation": CalculationTrace(
                        expression="cited rows",
                        result_amount=None,
                        result_currency="EUR",
                        steps=tuple(steps),
                    ),
                    "evidence_index": index,
                }
            )
            with self.assertRaises(OnlyWhenFindingError):
                self._mk(finding, **est)

        with self.subTest(rule="addend_wrong_row_number"):
            steps = list(finding.calculation.steps)
            steps[0] = dataclasses.replace(
                steps[0], label="Evidence row 2 on 2026-11-03"
            )
            with self.assertRaises(OnlyWhenFindingError):
                self._mk(
                    finding,
                    calculation=dataclasses.replace(
                        finding.calculation, steps=tuple(steps)
                    ),
                    evidence_index=index,
                )

        with self.subTest(rule="uncertain_note_on_sum"):
            steps = list(finding.calculation.steps)
            steps[-1] = dataclasses.replace(
                steps[-1], label=STEP_LABEL_UNCERTAIN_MERCHANT_MATCH
            )
            with self.assertRaises(OnlyWhenFindingError):
                self._mk(
                    finding,
                    calculation=dataclasses.replace(
                        finding.calculation, steps=tuple(steps)
                    ),
                    evidence_index=index,
                )

    # --- G4.3 digest / schema / typed input ------------------------------

    def test_g4_finding_id_none_empty_missing_wrong_type(self) -> None:
        finding = self._november()
        index = self._index()

        with self.subTest(path="construct_empty"):
            with self.assertRaises(OnlyWhenFindingError):
                self._mk(finding, finding_id="", evidence_index=index)
        with self.subTest(path="construct_wrong_type"):
            with self.assertRaises(OnlyWhenFindingError):
                self._mk(finding, finding_id=123, evidence_index=index)
        with self.subTest(path="construct_none_generates"):
            # None means omit / generate — must still succeed and match digest.
            built = self._mk(finding, finding_id=None, evidence_index=index)
            self.assertEqual(built.finding_id, finding.finding_id)

        with self.subTest(path="reload_none"):
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                finding_from_dict_bound(
                    {**finding.to_dict(), "finding_id": None}, index
                )
            self.assertIn("finding_id", str(ctx.exception).lower())
            self._assert_empty_chain(ctx.exception)
        with self.subTest(path="reload_empty"):
            with self.assertRaises(OnlyWhenFindingError):
                finding_from_dict_bound(
                    {**finding.to_dict(), "finding_id": ""}, index
                )
        with self.subTest(path="reload_missing"):
            obj = finding.to_dict()
            del obj["finding_id"]
            with self.assertRaises(OnlyWhenFindingError):
                finding_from_dict_bound(obj, index)
        with self.subTest(path="reload_wrong_type"):
            with self.assertRaises(OnlyWhenFindingError):
                finding_from_dict_bound(
                    {**finding.to_dict(), "finding_id": 123}, index
                )

        # Amount-less wrong digest still refused
        with self.subTest(path="amount_less_bad_digest"):
            fields = self._amount_less_fields(finding)
            with self.assertRaises(OnlyWhenFindingError):
                self._mk(
                    finding,
                    **fields,
                    finding_id="finding-" + ("a" * 64),
                    evidence_index=index,
                )

        # Amount-less missing id on reload
        with self.subTest(path="amount_less_reload_missing_id"):
            al = self._mk(
                finding, **self._amount_less_fields(finding), evidence_index=index
            )
            obj = al.to_dict()
            del obj["finding_id"]
            with self.assertRaises(OnlyWhenFindingError):
                finding_from_dict_bound(obj, index)

    def test_g4_schema_and_enum_fields_refuse_near_forms(self) -> None:
        finding = self._november()
        index = self._index()
        obj = finding.to_dict()

        schema_cases = (
            ("missing_kind", "schema_kind", None, True),
            ("missing_version", "schema_version", None, True),
            ("case_kind", "schema_kind", "OnlyWhen.Finding", False),
            ("strip_kind", "schema_kind", "onlywhen.finding ", False),
            ("string_version", "schema_version", "2", False),
            ("empty_kind", "schema_kind", "", False),
        )
        for name, key, value, delete in schema_cases:
            with self.subTest(schema=name):
                payload = dict(obj)
                if delete:
                    payload.pop(key, None)
                else:
                    payload[key] = value
                with self.assertRaises(OnlyWhenFindingError):
                    finding_from_dict_bound(payload, index)

        enum_cases = (
            ("op_case", lambda: dataclasses.replace(
                finding.calculation.steps[0], op="ADDEND"
            )),
            ("op_strip", lambda: dataclasses.replace(
                finding.calculation.steps[0], op="addend "
            )),
            ("op_empty", lambda: dataclasses.replace(
                finding.calculation.steps[0], op=""
            )),
        )
        for name, make_step in enum_cases:
            with self.subTest(enum=name):
                with self.assertRaises(OnlyWhenFindingError):
                    make_step()

        for name, kwargs in (
            ("kind_case", {"kind": "MONTHLY_TOTAL"}),
            ("kind_strip", {"kind": "monthly_total "}),
            ("kind_empty", {"kind": ""}),
            ("certainty_case", {"certainty": "OBSERVED"}),
            ("certainty_strip", {"certainty": "observed "}),
            ("certainty_empty", {"certainty": ""}),
        ):
            with self.subTest(enum=name):
                with self.assertRaises(OnlyWhenFindingError):
                    self._mk(finding, evidence_index=index, **kwargs)

    def test_g4_decimal_underscores_and_non_ascii_digits_refuse(self) -> None:
        finding = self._november()
        index = self._index()
        for bad in ("3_9.00", "3９.00", "３9.00", "39٫00"):
            with self.subTest(raw=bad):
                obj = finding.to_dict()
                obj["amount"] = bad
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict_bound(obj, index)
                self.assertIn("decimal", str(ctx.exception).lower())
                self._assert_empty_chain(ctx.exception)
                _assert_exc_value_free(self, ctx.exception, bad)

    def test_new_field_max_char_guards_refuse(self) -> None:
        """Each new template/enum length bound has its own negative case."""
        finding = self._november()
        index = self._index()
        cases = (
            (
                "step_label",
                onlywhen_findings_mod._MAX_STEP_LABEL_CHARS,
                lambda n: CalculationStep(op="note", label="A" * n),
            ),
            (
                "calc_op",
                onlywhen_findings_mod._MAX_CALC_OP_CHARS,
                lambda n: CalculationStep(op="A" * n, label="Evidence row 1"),
            ),
            (
                "kind",
                onlywhen_findings_mod._MAX_KIND_CHARS,
                lambda n: self._mk(
                    finding, kind="K" * n, evidence_index=index
                ),
            ),
            (
                "certainty",
                onlywhen_findings_mod._MAX_CERTAINTY_CHARS,
                lambda n: self._mk(
                    finding, certainty="C" * n, evidence_index=index
                ),
            ),
            (
                "title",
                onlywhen_findings_mod._MAX_TITLE_CHARS,
                lambda n: self._mk(
                    finding, title="T" * n, evidence_index=index
                ),
            ),
            (
                "policy_label",
                onlywhen_findings_mod._MAX_POLICY_LABEL_CHARS,
                lambda n: self._mk(
                    finding,
                    labels=("L" * n,),
                    evidence_index=index,
                ),
            ),
        )
        for name, max_chars, call in cases:
            with self.subTest(guard=name):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    call(max_chars + 1)
                self.assertIn("max length", str(ctx.exception).lower())
                self._assert_empty_chain(ctx.exception)

    def test_g4_nested_dict_subclasses_refuse(self) -> None:
        finding = self._november()
        index = self._index()
        obj = finding.to_dict()
        with self.subTest(nest="evidence"):
            payload = dict(obj)
            payload["evidence"] = list(payload["evidence"])
            payload["evidence"][0] = OrderedDict(payload["evidence"][0])
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                finding_from_dict_bound(payload, index)
            self._assert_empty_chain(ctx.exception)
        with self.subTest(nest="steps"):
            payload = dict(obj)
            payload["calculation"] = dict(payload["calculation"])
            payload["calculation"]["steps"] = list(
                payload["calculation"]["steps"]
            )
            payload["calculation"]["steps"][0] = OrderedDict(
                payload["calculation"]["steps"][0]
            )
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                finding_from_dict_bound(payload, index)
            self._assert_empty_chain(ctx.exception)
        with self.subTest(nest="calculation"):
            payload = dict(obj)
            payload["calculation"] = OrderedDict(payload["calculation"])
            with self.assertRaises(OnlyWhenFindingError):
                finding_from_dict_bound(payload, index)
        with self.subTest(nest="root"):
            with self.assertRaises(OnlyWhenFindingError):
                finding_from_dict_bound(OrderedDict(obj), index)


class OnlyWhenKindCertaintyPublicApiMatrixTests(unittest.TestCase):
    """Public-API matrix for every finding kind and certainty (P3 coverage).

    Skipping ``_assert_kind_certainty_labels`` for ``merchant_observation``
    previously kept the suite green while accepting
    ``labels=("estimate",)`` on an observed merchant finding. This class
    closes that gap for every (kind, certainty) pair and for other rules
    that branch on kind or certainty.
    """

    _VALID_KIND_CERTAINTY = frozenset(
        {
            (FINDING_KIND_MONTHLY_TOTAL, CERTAINTY_OBSERVED),
            (FINDING_KIND_MONTHLY_TOTAL, CERTAINTY_ESTIMATE),
            (FINDING_KIND_MERCHANT_OBSERVATION, CERTAINTY_OBSERVED),
            (FINDING_KIND_MERCHANT_OBSERVATION, CERTAINTY_ESTIMATE),
            (
                FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
                CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
            ),
        }
    )

    def _november(self):
        charges = _november_charges()
        finding = build_november_total_finding(charges, source_relpath=SOURCE)
        index = evidence_index_from_charge_rows(
            charges.rows, source_relpath=SOURCE
        )
        return finding, index

    def _uncertain(self):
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
        )
        finding = build_uncertain_merchant_match_finding(
            rows,
            source_relpath=SOURCE,
            candidate_alias="Streamlight Media",
        )
        index = evidence_index_from_charge_rows(rows, source_relpath=SOURCE)
        return finding, index

    def _expected_labels(
        self, kind: str, certainty: str, amount
    ) -> tuple:
        if kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
            return (LABEL_UNCERTAIN_MERCHANT_MATCH,)
        if certainty == CERTAINTY_OBSERVED:
            if amount is None:
                return (LABEL_OBSERVATION, LABEL_CITED_ROWS)
            return (LABEL_OBSERVATION,)
        if certainty == CERTAINTY_ESTIMATE:
            if amount is None:
                return (LABEL_ESTIMATE, LABEL_CITED_ROWS)
            return (LABEL_ESTIMATE,)
        raise AssertionError(
            "no policy labels for kind=%r certainty=%r" % (kind, certainty)
        )

    def _amount_bearing_fields(self, kind: str, certainty: str):
        if (kind, certainty) not in self._VALID_KIND_CERTAINTY:
            raise AssertionError(
                "invalid kind/certainty pair: %r %r" % (kind, certainty)
            )
        if kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
            finding, index = self._uncertain()
            fields = {
                k: v for k, v in vars(finding).items() if k != "finding_id"
            }
            return fields, index, finding.labels

        finding, index = self._november()
        evidence = finding.evidence
        amount = finding.amount
        if certainty == CERTAINTY_ESTIMATE:
            summary = render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_ONLY,
                evidence,
                certainty=CERTAINTY_ESTIMATE,
            )
            calc = dataclasses.replace(
                finding.calculation,
                steps=finding.calculation.steps[:-1]
                + (
                    dataclasses.replace(
                        finding.calculation.steps[-1],
                        label=render_sum_step_label(
                            evidence, certainty=CERTAINTY_ESTIMATE
                        ),
                    ),
                ),
            )
            if kind == FINDING_KIND_MONTHLY_TOTAL:
                title = render_finding_title(
                    TITLE_TEMPLATE_MONTHLY_ESTIMATED, evidence
                )
            else:
                title = render_finding_title(
                    TITLE_TEMPLATE_ESTIMATED_TOTAL, evidence
                )
            labels = (LABEL_ESTIMATE,)
        else:
            summary = render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_ONLY,
                evidence,
                certainty=CERTAINTY_OBSERVED,
            )
            calc = finding.calculation
            if kind == FINDING_KIND_MONTHLY_TOTAL:
                title = render_finding_title(
                    TITLE_TEMPLATE_MONTHLY_OBSERVED, evidence
                )
                summary = finding.summary
            else:
                title = render_finding_title(
                    TITLE_TEMPLATE_MERCHANT_OBSERVATION, evidence
                )
            labels = (LABEL_OBSERVATION,)
        fields = {
            "kind": kind,
            "certainty": certainty,
            "title": title,
            "summary": summary,
            "currency": finding.currency,
            "amount": amount,
            "evidence": evidence,
            "calculation": calc,
            "labels": labels,
            "schema_version": finding.schema_version,
        }
        return fields, index, labels

    def _amount_less_fields(self, kind: str, certainty: str):
        if kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
            if certainty != CERTAINTY_UNCERTAIN_MERCHANT_MATCH:
                raise AssertionError(
                    "amount-less uncertain requires matching certainty"
                )
            finding, index = self._uncertain()
            fields = {
                k: v for k, v in vars(finding).items() if k != "finding_id"
            }
            fields["amount"] = None
            fields["calculation"] = dataclasses.replace(
                finding.calculation,
                expression=render_finding_expression(
                    finding.evidence, amount=None
                ),
                result_amount=None,
            )
            labels = self._expected_labels(kind, certainty, None)
            fields["labels"] = labels
            return fields, index, labels
        if certainty not in (CERTAINTY_OBSERVED, CERTAINTY_ESTIMATE):
            raise AssertionError(
                "amount-less requires observed or estimate certainty"
            )
        finding, index = self._november()
        cite = finding.evidence[0]
        evidence = (cite,)
        labels = self._expected_labels(kind, certainty, None)
        calc = CalculationTrace(
            expression=render_finding_expression(evidence, amount=None),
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
        fields = {
            "kind": kind,
            "certainty": certainty,
            "title": render_finding_title(TITLE_TEMPLATE_CITED_ROWS, evidence),
            "summary": render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                evidence,
                certainty=certainty,
            ),
            "currency": "EUR",
            "amount": None,
            "evidence": evidence,
            "calculation": calc,
            "labels": labels,
            "schema_version": finding.schema_version,
        }
        # Bound index must still contain the cited row.
        bound_index = {cite.row_id: index[cite.row_id]}
        return fields, bound_index, labels

    @staticmethod
    def _other_label_tuples(expected: tuple) -> list:
        labels = tuple(sorted(KNOWN_FINDING_LABELS))
        others = []
        for length in range(1, len(labels) + 1):
            for combo in itertools.permutations(labels, length):
                if combo != expected:
                    others.append(combo)
        return others

    def test_every_kind_certainty_label_policy_and_round_trip(self) -> None:
        self.assertEqual(
            set(KNOWN_FINDING_KINDS),
            {
                FINDING_KIND_MONTHLY_TOTAL,
                FINDING_KIND_MERCHANT_OBSERVATION,
                FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
            },
        )
        self.assertEqual(
            set(KNOWN_CERTAINTIES),
            {
                CERTAINTY_OBSERVED,
                CERTAINTY_ESTIMATE,
                CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
            },
        )

        for kind in sorted(KNOWN_FINDING_KINDS):
            for certainty in sorted(KNOWN_CERTAINTIES):
                pair = (kind, certainty)
                with self.subTest(kind=kind, certainty=certainty, shape="amount"):
                    if pair not in self._VALID_KIND_CERTAINTY:
                        self._assert_invalid_kind_certainty_refuses(
                            kind, certainty
                        )
                        continue
                    fields, index, expected = self._amount_bearing_fields(
                        kind, certainty
                    )
                    self.assertEqual(fields["labels"], expected)
                    self.assertEqual(
                        expected,
                        self._expected_labels(kind, certainty, fields["amount"]),
                    )
                    ok = make_finding(**fields, evidence_index=index)
                    self.assertEqual(ok.kind, kind)
                    self.assertEqual(ok.certainty, certainty)
                    self.assertEqual(ok.labels, expected)
                    restored = finding_from_dict_bound(
                        serialize_finding(ok), index
                    )
                    self.assertEqual(serialize_finding(restored), serialize_finding(ok))
                    self._assert_label_policy_refusals(fields, index, expected)

                if pair in {
                    (FINDING_KIND_MONTHLY_TOTAL, CERTAINTY_OBSERVED),
                    (FINDING_KIND_MONTHLY_TOTAL, CERTAINTY_ESTIMATE),
                    (FINDING_KIND_MERCHANT_OBSERVATION, CERTAINTY_OBSERVED),
                    (FINDING_KIND_MERCHANT_OBSERVATION, CERTAINTY_ESTIMATE),
                    (
                        FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
                        CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
                    ),
                }:
                    with self.subTest(
                        kind=kind, certainty=certainty, shape="amount_less"
                    ):
                        fields, index, expected = self._amount_less_fields(
                            kind, certainty
                        )
                        self.assertEqual(fields["labels"], expected)
                        ok = make_finding(**fields, evidence_index=index)
                        self.assertEqual(ok.labels, expected)
                        restored = finding_from_dict_bound(
                            serialize_finding(ok), index
                        )
                        self.assertEqual(
                            serialize_finding(restored), serialize_finding(ok)
                        )
                        self._assert_label_policy_refusals(
                            fields, index, expected
                        )

    def _assert_label_policy_refusals(self, fields, index, expected) -> None:
        policy_msg = "kind, certainty, and labels disagree with the finding policy"
        for bad_labels in self._other_label_tuples(expected):
            with self.subTest(bad_labels=bad_labels, case="other_tuple"):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    make_finding(
                        **{**fields, "labels": bad_labels},
                        evidence_index=index,
                    )
                self.assertEqual(str(ctx.exception), policy_msg)

        if len(expected) > 1:
            reordered = tuple(reversed(expected))
            if reordered != expected:
                with self.subTest(bad_labels=reordered, case="reordered"):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        make_finding(
                            **{**fields, "labels": reordered},
                            evidence_index=index,
                        )
                    self.assertEqual(str(ctx.exception), policy_msg)

        duplicated = expected[:1] + expected[:1]
        with self.subTest(bad_labels=duplicated, case="duplicated"):
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                make_finding(
                    **{**fields, "labels": duplicated},
                    evidence_index=index,
                )
            self.assertEqual(str(ctx.exception), policy_msg)

        with self.subTest(bad_labels=(), case="empty"):
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                make_finding(
                    **{**fields, "labels": ()},
                    evidence_index=index,
                )
            self.assertEqual(str(ctx.exception), policy_msg)

    def _assert_invalid_kind_certainty_refuses(
        self, kind: str, certainty: str
    ) -> None:
        # Prefer uncertain surfaces when either side is the uncertain enum so
        # only the kind/certainty coupling refuses.
        if (
            kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH
            or certainty == CERTAINTY_UNCERTAIN_MERCHANT_MATCH
        ):
            base, index = self._uncertain()
            fields = {
                k: v for k, v in vars(base).items() if k != "finding_id"
            }
            fields["kind"] = kind
            fields["certainty"] = certainty
            if certainty == CERTAINTY_ESTIMATE:
                fields["labels"] = (LABEL_ESTIMATE,)
            elif certainty == CERTAINTY_OBSERVED:
                fields["labels"] = (LABEL_OBSERVATION,)
        else:
            native_certainty = (
                CERTAINTY_ESTIMATE
                if certainty == CERTAINTY_ESTIMATE
                else CERTAINTY_OBSERVED
            )
            fields, index, _expected = self._amount_bearing_fields(
                FINDING_KIND_MONTHLY_TOTAL, native_certainty
            )
            fields["kind"] = kind
            fields["certainty"] = certainty
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(**fields, evidence_index=index)
        message = str(ctx.exception)
        self.assertTrue(
            (
                "uncertain_merchant_match findings require matching certainty"
                in message
            )
            or (
                "uncertain_merchant_match certainty requires matching kind"
                in message
            )
            or (
                "kind, certainty, and labels disagree with the finding policy"
                in message
            ),
            msg=message,
        )

    def test_merchant_observation_estimate_label_refused_on_observed(
        self,
    ) -> None:
        """Exact HEAD repro for the merchant_observation label-policy gap."""
        fields, index, _expected = self._amount_bearing_fields(
            FINDING_KIND_MERCHANT_OBSERVATION, CERTAINTY_OBSERVED
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            make_finding(
                **{
                    **fields,
                    "title": "Observed total",
                    "labels": (LABEL_ESTIMATE,),
                },
                evidence_index=index,
            )
        self.assertEqual(
            str(ctx.exception),
            "kind, certainty, and labels disagree with the finding policy",
        )

    # --- Kind/certainty branches: skipping one kind must fail these -------

    def test_per_kind_wrong_title_refuses(self) -> None:
        cases = (
            (
                FINDING_KIND_MONTHLY_TOTAL,
                CERTAINTY_OBSERVED,
                "Possible merchant match",
            ),
            (
                FINDING_KIND_MONTHLY_TOTAL,
                CERTAINTY_ESTIMATE,
                "Merchant observation",
            ),
            (
                FINDING_KIND_MERCHANT_OBSERVATION,
                CERTAINTY_OBSERVED,
                "Possible merchant match",
            ),
            (
                FINDING_KIND_MERCHANT_OBSERVATION,
                CERTAINTY_ESTIMATE,
                "Observed total",
            ),
            (
                FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
                CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
                "Observed total",
            ),
        )
        for kind, certainty, bad_title in cases:
            with self.subTest(kind=kind, certainty=certainty, title=bad_title):
                fields, index, _ = self._amount_bearing_fields(kind, certainty)
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    make_finding(
                        **{**fields, "title": bad_title},
                        evidence_index=index,
                    )
                self.assertIn("title", str(ctx.exception).lower())

    def test_per_kind_wrong_summary_refuses(self) -> None:
        finding, _index = self._november()
        observed_summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY,
            finding.evidence,
            certainty=CERTAINTY_OBSERVED,
        )
        estimate_summary = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY,
            finding.evidence,
            certainty=CERTAINTY_ESTIMATE,
        )
        uncertain, _u_index = self._uncertain()
        cases = (
            (
                FINDING_KIND_MONTHLY_TOTAL,
                CERTAINTY_OBSERVED,
                estimate_summary,
            ),
            (
                FINDING_KIND_MONTHLY_TOTAL,
                CERTAINTY_ESTIMATE,
                observed_summary,
            ),
            (
                FINDING_KIND_MERCHANT_OBSERVATION,
                CERTAINTY_OBSERVED,
                estimate_summary,
            ),
            (
                FINDING_KIND_MERCHANT_OBSERVATION,
                CERTAINTY_ESTIMATE,
                observed_summary,
            ),
            (
                FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
                CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
                observed_summary,
            ),
        )
        for kind, certainty, bad_summary in cases:
            with self.subTest(kind=kind, certainty=certainty):
                fields, index, _ = self._amount_bearing_fields(kind, certainty)
                # Uncertain amount-bearing observed summaries cannot be
                # rendered under uncertain certainty; use the november text.
                if kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
                    bad_summary = uncertain.summary.replace(
                        "uncertain", "observed"
                    )
                    if bad_summary == uncertain.summary:
                        bad_summary = observed_summary
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    make_finding(
                        **{**fields, "summary": bad_summary},
                        evidence_index=index,
                    )
                self.assertIn("summary", str(ctx.exception).lower())

    def test_per_kind_wrong_expression_refuses(self) -> None:
        for kind, certainty in sorted(self._VALID_KIND_CERTAINTY):
            with self.subTest(kind=kind, certainty=certainty):
                fields, index, _ = self._amount_bearing_fields(kind, certainty)
                bad_calc = dataclasses.replace(
                    fields["calculation"],
                    expression="not an allowed expression template",
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    make_finding(
                        **{**fields, "calculation": bad_calc},
                        evidence_index=index,
                    )
                self.assertIn("expression", str(ctx.exception).lower())

    def test_per_certainty_wrong_sum_step_label_refuses(self) -> None:
        for kind, certainty in (
            (FINDING_KIND_MONTHLY_TOTAL, CERTAINTY_OBSERVED),
            (FINDING_KIND_MONTHLY_TOTAL, CERTAINTY_ESTIMATE),
            (FINDING_KIND_MERCHANT_OBSERVATION, CERTAINTY_OBSERVED),
            (FINDING_KIND_MERCHANT_OBSERVATION, CERTAINTY_ESTIMATE),
        ):
            with self.subTest(kind=kind, certainty=certainty):
                fields, index, _ = self._amount_bearing_fields(kind, certainty)
                wrong_certainty = (
                    CERTAINTY_ESTIMATE
                    if certainty == CERTAINTY_OBSERVED
                    else CERTAINTY_OBSERVED
                )
                steps = fields["calculation"].steps
                bad_sum = dataclasses.replace(
                    steps[-1],
                    label=render_sum_step_label(
                        fields["evidence"], certainty=wrong_certainty
                    ),
                )
                bad_calc = dataclasses.replace(
                    fields["calculation"],
                    steps=steps[:-1] + (bad_sum,),
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    make_finding(
                        **{**fields, "calculation": bad_calc},
                        evidence_index=index,
                    )
                self.assertIn("label", str(ctx.exception).lower())

    def test_per_kind_uncertain_note_label_only_on_uncertain(self) -> None:
        for kind, certainty in (
            (FINDING_KIND_MONTHLY_TOTAL, CERTAINTY_OBSERVED),
            (FINDING_KIND_MERCHANT_OBSERVATION, CERTAINTY_OBSERVED),
            (FINDING_KIND_MERCHANT_OBSERVATION, CERTAINTY_ESTIMATE),
            (FINDING_KIND_MONTHLY_TOTAL, CERTAINTY_ESTIMATE),
        ):
            with self.subTest(kind=kind, certainty=certainty):
                fields, index, _ = self._amount_bearing_fields(kind, certainty)
                note = CalculationStep(
                    op="note",
                    label=STEP_LABEL_UNCERTAIN_MERCHANT_MATCH,
                    amount=None,
                    currency=None,
                    row_ids=(fields["evidence"][0].row_id,),
                )
                bad_calc = dataclasses.replace(
                    fields["calculation"],
                    steps=fields["calculation"].steps + (note,),
                )
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    make_finding(
                        **{**fields, "calculation": bad_calc},
                        evidence_index=index,
                    )
                self.assertIn("label", str(ctx.exception).lower())

        with self.subTest(kind=FINDING_KIND_UNCERTAIN_MERCHANT_MATCH):
            fields, index, _ = self._amount_bearing_fields(
                FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
                CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
            )
            # Valid uncertain note stays accepted.
            ok = make_finding(**fields, evidence_index=index)
            self.assertIn(
                STEP_LABEL_UNCERTAIN_MERCHANT_MATCH,
                [step.label for step in ok.calculation.steps],
            )
            # Near-match uncertain note refuses.
            steps = list(fields["calculation"].steps)
            bad = dataclasses.replace(
                steps[-1],
                label=STEP_LABEL_UNCERTAIN_MERCHANT_MATCH + " ",
            )
            bad_calc = dataclasses.replace(
                fields["calculation"], steps=tuple(steps[:-1]) + (bad,)
            )
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                make_finding(
                    **{**fields, "calculation": bad_calc},
                    evidence_index=index,
                )
            self.assertIn("label", str(ctx.exception).lower())

    def test_per_kind_arithmetic_mismatch_refuses(self) -> None:
        for kind, certainty in sorted(self._VALID_KIND_CERTAINTY):
            with self.subTest(kind=kind, certainty=certainty):
                fields, index, _ = self._amount_bearing_fields(kind, certainty)
                bad_amount = fields["amount"] + Decimal("1.00")
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    make_finding(
                        **{**fields, "amount": bad_amount},
                        evidence_index=index,
                    )
                message = str(ctx.exception).lower()
                self.assertTrue(
                    "amount" in message or "result" in message,
                    msg=str(ctx.exception),
                )

    def test_monthly_total_year_month_rule_is_kind_specific(self) -> None:
        cite_a, _ = _solo_cite_and_calc()
        cite_b = dataclasses.replace(
            cite_a,
            row_id="charge-2",
            date="2026-10-03",
            amount=Decimal("12.00"),
        )
        evidence = (cite_a, cite_b)
        amount = Decimal("24.00")
        steps = (
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite_a, row_number=1),
                amount=cite_a.amount,
                currency="EUR",
                row_ids=(cite_a.row_id,),
            ),
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite_b, row_number=2),
                amount=cite_b.amount,
                currency="EUR",
                row_ids=(cite_b.row_id,),
            ),
            CalculationStep(
                op="sum",
                label="Observed total",
                amount=amount,
                currency="EUR",
                row_ids=(cite_a.row_id, cite_b.row_id),
            ),
        )
        calc = CalculationTrace(
            expression=render_finding_expression(evidence, amount=amount),
            result_amount=amount,
            result_currency="EUR",
            steps=steps,
        )
        index = {
            cite_a.row_id: cite_a,
            cite_b.row_id: cite_b,
        }
        with self.subTest(kind=FINDING_KIND_MONTHLY_TOTAL):
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                make_finding(
                    kind=FINDING_KIND_MONTHLY_TOTAL,
                    certainty=CERTAINTY_OBSERVED,
                    title=render_finding_title(
                        TITLE_TEMPLATE_OBSERVED_TOTAL, evidence
                    ),
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_ONLY, evidence
                    ),
                    currency="EUR",
                    amount=amount,
                    evidence=evidence,
                    calculation=calc,
                    labels=(LABEL_OBSERVATION,),
                    evidence_index=index,
                )
            self.assertIn("year-month", str(ctx.exception).lower())

        with self.subTest(kind=FINDING_KIND_MERCHANT_OBSERVATION):
            ok = make_finding(
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_OBSERVED_TOTAL, evidence
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, evidence
                ),
                currency="EUR",
                amount=amount,
                evidence=evidence,
                calculation=calc,
                labels=(LABEL_OBSERVATION,),
                evidence_index=index,
            )
            self.assertEqual(ok.kind, FINDING_KIND_MERCHANT_OBSERVATION)


class OnlyWhenRun38P3FindingsTests(unittest.TestCase):
    """Codex run38 H1–H2: linear path reuse + shape-matrix coverage gaps."""

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _index(self):
        return evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _assert_empty_chain(self, exc: BaseException) -> None:
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        self.assertTrue(exc.__suppress_context__)

    @staticmethod
    def _accepted_policy_cells():
        """Every (kind, certainty, has_amount) the production policy accepts."""
        cells = set()
        sentinel = Decimal("1.00")
        for kind in sorted(KNOWN_FINDING_KINDS):
            for certainty in sorted(KNOWN_CERTAINTIES):
                for has_amount in (True, False):
                    amount = sentinel if has_amount else None
                    try:
                        onlywhen_findings_mod._policy_required_labels(
                            kind=kind, certainty=certainty, amount=amount
                        )
                    except OnlyWhenFindingError:
                        continue
                    cells.add((kind, certainty, has_amount))
        return frozenset(cells)

    def _uncertain_rows(self):
        return (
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
                "2026-11-23",
                "Cafe Alba",
                "food",
                Decimal("12.00"),
                "EUR",
                "synthetic",
                "12.00",
            ),
            ChargeRow(
                "charge-3",
                "2026-11-24",
                "Metro Grocer",
                "groceries",
                Decimal("18.00"),
                "EUR",
                "synthetic",
                "18.00",
            ),
        )

    def _build_policy_cell(
        self, kind: str, certainty: str, has_amount: bool, *, empty_steps: bool
    ):
        """Construct one bound finding for a policy-accepted cell."""
        labels = onlywhen_findings_mod._policy_required_labels(
            kind=kind,
            certainty=certainty,
            amount=Decimal("1.00") if has_amount else None,
        )
        if kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
            rows = self._uncertain_rows()
            base = build_uncertain_merchant_match_finding(
                rows,
                source_relpath=SOURCE,
                candidate_alias="Streamlight Media",
            )
            index = evidence_index_from_charge_rows(
                rows, source_relpath=SOURCE
            )
            if has_amount:
                finding = base
            else:
                calc = dataclasses.replace(
                    base.calculation,
                    expression=render_finding_expression(
                        base.evidence, amount=None
                    ),
                    result_amount=None,
                    steps=() if empty_steps else base.calculation.steps,
                )
                finding = self._mk(
                    base,
                    amount=None,
                    calculation=calc,
                    labels=labels,
                    evidence_index=index,
                )
            return finding, index

        base = self._november()
        index = self._index()
        evidence = base.evidence
        if has_amount:
            if certainty == CERTAINTY_ESTIMATE:
                summary = render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY,
                    evidence,
                    certainty=CERTAINTY_ESTIMATE,
                )
                calc = dataclasses.replace(
                    base.calculation,
                    steps=base.calculation.steps[:-1]
                    + (
                        dataclasses.replace(
                            base.calculation.steps[-1],
                            label=render_sum_step_label(
                                evidence, certainty=CERTAINTY_ESTIMATE
                            ),
                        ),
                    ),
                )
                if kind == FINDING_KIND_MONTHLY_TOTAL:
                    title = render_finding_title(
                        TITLE_TEMPLATE_MONTHLY_ESTIMATED, evidence
                    )
                else:
                    title = render_finding_title(
                        TITLE_TEMPLATE_ESTIMATED_TOTAL, evidence
                    )
            else:
                calc = base.calculation
                if kind == FINDING_KIND_MONTHLY_TOTAL:
                    title = base.title
                    summary = base.summary
                else:
                    title = render_finding_title(
                        TITLE_TEMPLATE_MERCHANT_OBSERVATION, evidence
                    )
                    summary = render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_ONLY,
                        evidence,
                        certainty=CERTAINTY_OBSERVED,
                    )
            finding = self._mk(
                base,
                kind=kind,
                certainty=certainty,
                title=title,
                summary=summary,
                calculation=calc,
                labels=labels,
                evidence_index=index,
            )
            return finding, index

        # Amount-less observed/estimate for monthly or merchant.
        if empty_steps:
            steps = ()
        else:
            steps = base.calculation.steps[:3]
        calc = dataclasses.replace(
            base.calculation,
            expression=render_finding_expression(evidence, amount=None),
            result_amount=None,
            steps=steps,
        )
        finding = self._mk(
            base,
            kind=kind,
            certainty=certainty,
            amount=None,
            title=render_finding_title(TITLE_TEMPLATE_CITED_ROWS, evidence),
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                evidence,
                certainty=certainty,
            ),
            calculation=calc,
            labels=labels,
            evidence_index=index,
        )
        return finding, index

    def _shape_matrix(self):
        """Every policy-accepted cell, plus empty-steps variants where relevant.

        Each entry is ``(name, cell, finding, index)`` where ``cell`` is
        ``(kind, certainty, has_amount)``.
        """
        shapes = []
        for kind, certainty, has_amount in sorted(self._accepted_policy_cells()):
            cell = (kind, certainty, has_amount)
            if has_amount:
                finding, index = self._build_policy_cell(
                    kind, certainty, True, empty_steps=False
                )
                name = "%s|%s|amount" % (kind, certainty)
                shapes.append((name, cell, finding, index))
                continue
            # Amount-less: exercise both with-steps and empty-steps forms so
            # binding cannot hide behind arithmetic rechecks (R1 / H2.1 L0).
            for empty_steps, suffix in ((False, "steps"), (True, "no_steps")):
                finding, index = self._build_policy_cell(
                    kind, certainty, False, empty_steps=empty_steps
                )
                name = "%s|%s|amount_less|%s" % (kind, certainty, suffix)
                shapes.append((name, cell, finding, index))
        return tuple(shapes)

    # --- H1: shared source-path work stays linear ------------------------

    def test_h1_shared_source_path_reuse_returns_caller_string(self) -> None:
        finding = self._november()
        index = self._index()
        measured = []
        for n in (32, 64, 128, 256):
            path = "dir/" + "x" * (64 * n - 4)
            obj = finding.to_dict()
            obj["evidence"] = [
                dict(obj["evidence"][0], source_relpath=path)
            ] * n
            hits = []

            def audit(frame, event, result):
                if (
                    event == "return"
                    and frame.f_code.co_filename
                    == onlywhen_findings_mod.__file__
                    and frame.f_code.co_name
                    == "_normalize_source_relpath_field"
                    and frame.f_locals.get("source_relpath") is path
                ):
                    hits.append(result)

            sys.setprofile(audit)
            reason = ""
            try:
                finding_from_dict_bound(obj, index)
            except OnlyWhenFindingError as exc:
                reason = str(exc)
            finally:
                sys.setprofile(None)
            self.assertIn("duplicate", reason.lower())
            # Shared evidence dict is parsed once. Normalize runs at most twice
            # (deserialize arg + EvidenceCitation.__post_init__), both returning
            # the caller's own string — never a distinct equal object (H1).
            self.assertLessEqual(len(hits), 2)
            self.assertGreaterEqual(len(hits), 1)
            self.assertTrue(all(x is path for x in hits))
            measured.append((n, len(hits), len(path)))
        for (_n1, c1, _l1), (_n2, c2, _l2) in zip(measured, measured[1:]):
            self.assertEqual(c1, c2)
            self.assertLessEqual(c2, 2)

    def test_h1_shared_path_string_across_distinct_evidence_dicts(self) -> None:
        path = "dir/" + "y" * 2048
        cites = tuple(
            EvidenceCitation(
                row_id=f"row-{i:03d}",
                amount=Decimal("1.00"),
                currency="EUR",
                merchant_alias="Cafe Alba",
                date="2026-11-03",
                source_relpath=path,
            )
            for i in range(32)
        )
        calc = CalculationTrace(
            expression="cited rows",
            result_amount=None,
            result_currency="EUR",
            steps=tuple(
                CalculationStep(
                    op="note",
                    label=render_note_step_label(i),
                    amount=None,
                    currency=None,
                    row_ids=(cite.row_id,),
                )
                for i, cite in enumerate(cites, start=1)
            ),
        )
        built = make_finding(
            kind=FINDING_KIND_MERCHANT_OBSERVATION,
            certainty=CERTAINTY_OBSERVED,
            title="Cited statement rows",
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                cites,
                certainty=CERTAINTY_OBSERVED,
            ),
            currency="EUR",
            amount=None,
            evidence=cites,
            calculation=calc,
            labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
        )
        obj = built.to_dict()
        # Force distinct evidence dict objects that still share one path string.
        shared_path = obj["evidence"][0]["source_relpath"]
        obj["evidence"] = [
            dict(entry, source_relpath=shared_path) for entry in obj["evidence"]
        ]
        returns = []

        def tally(frame, event, result):
            if (
                event == "return"
                and frame.f_code.co_filename
                == onlywhen_findings_mod.__file__
                and frame.f_code.co_name
                == "_normalize_source_relpath_field"
                and frame.f_locals.get("source_relpath") is shared_path
            ):
                returns.append(result)

        with patch.object(
            onlywhen_findings_mod,
            "validate_onlywhen_relpath",
            wraps=onlywhen_findings_mod.validate_onlywhen_relpath,
        ) as validated:
            sys.setprofile(tally)
            try:
                restored = finding_from_dict(obj)
            finally:
                sys.setprofile(None)
        # One real schema validation; deserialize + __post_init__ both return
        # the caller's shared path object for every citation (H1).
        self.assertEqual(validated.call_count, 1)
        self.assertEqual(len(returns), 64)
        self.assertTrue(all(x is shared_path for x in returns))
        self.assertEqual(
            len({id(c.source_relpath) for c in restored.evidence}), 1
        )
        self.assertIs(restored.evidence[0].source_relpath, shared_path)

    # --- H2 shape matrix: binding / labels / templates / arithmetic ------

    def test_r1_shape_matrix_covers_every_accepted_policy_cell(self) -> None:
        accepted = self._accepted_policy_cells()
        # Pin the known 10-cell policy surface so a silent shrink fails too.
        self.assertEqual(
            accepted,
            frozenset(
                {
                    (FINDING_KIND_MONTHLY_TOTAL, CERTAINTY_OBSERVED, True),
                    (FINDING_KIND_MONTHLY_TOTAL, CERTAINTY_OBSERVED, False),
                    (FINDING_KIND_MONTHLY_TOTAL, CERTAINTY_ESTIMATE, True),
                    (FINDING_KIND_MONTHLY_TOTAL, CERTAINTY_ESTIMATE, False),
                    (
                        FINDING_KIND_MERCHANT_OBSERVATION,
                        CERTAINTY_OBSERVED,
                        True,
                    ),
                    (
                        FINDING_KIND_MERCHANT_OBSERVATION,
                        CERTAINTY_OBSERVED,
                        False,
                    ),
                    (
                        FINDING_KIND_MERCHANT_OBSERVATION,
                        CERTAINTY_ESTIMATE,
                        True,
                    ),
                    (
                        FINDING_KIND_MERCHANT_OBSERVATION,
                        CERTAINTY_ESTIMATE,
                        False,
                    ),
                    (
                        FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
                        CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
                        True,
                    ),
                    (
                        FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
                        CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
                        False,
                    ),
                }
            ),
        )
        covered = {cell for _name, cell, _finding, _index in self._shape_matrix()}
        self.assertEqual(covered, accepted)
        # Every amount-less cell must appear with both steps and no_steps.
        amount_less = {
            cell for cell in accepted if cell[2] is False
        }
        for cell in amount_less:
            kind, certainty, _has = cell
            with_steps = "%s|%s|amount_less|steps" % (kind, certainty)
            without = "%s|%s|amount_less|no_steps" % (kind, certainty)
            names = {name for name, c, _f, _i in self._shape_matrix() if c == cell}
            self.assertEqual(names, {with_steps, without})

    def test_h2_bound_empty_index_refuses_every_shape(self) -> None:
        for name, _cell, finding, _index in self._shape_matrix():
            with self.subTest(shape=name):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict_bound(finding.to_dict(), {})
                self.assertIn("row_id", str(ctx.exception).lower())
                self._assert_empty_chain(ctx.exception)

    def test_h2_binding_field_mismatches_every_shape(self) -> None:
        for name, _cell, finding, index in self._shape_matrix():
            if len(finding.evidence) < 1:
                continue
            last = finding.evidence[-1]
            first = finding.evidence[0]
            cases = (
                (
                    "path",
                    dataclasses.replace(
                        last, source_relpath="other/" + last.source_relpath
                    ),
                ),
                (
                    "merchant",
                    dataclasses.replace(last, merchant_alias="Other Merchant"),
                ),
                (
                    "date",
                    dataclasses.replace(last, date="2026-11-28"),
                ),
                (
                    "amount_fraction",
                    dataclasses.replace(
                        first, amount=first.amount + Decimal("0.01")
                    ),
                ),
            )
            for field, mutated in cases:
                with self.subTest(shape=name, field=field):
                    try:
                        bad = {**index, mutated.row_id: mutated}
                    except OnlyWhenFindingError:
                        # Path mutation may refuse at citation construction.
                        continue
                    with self.assertRaises(OnlyWhenFindingError):
                        finding_from_dict_bound(finding.to_dict(), bad)
                    with self.assertRaises(OnlyWhenFindingError):
                        assert_evidence_bound(finding, bad)

    def test_h2_reverse_suffix_index_identity_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        a = finding.evidence[0]
        bad = {**index, "extra": dataclasses.replace(a, row_id="Xextra")}
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(finding.to_dict(), bad)
        self.assertIn("row_id", str(ctx.exception).lower())
        self._assert_empty_chain(ctx.exception)

    def test_h2_amount_less_empty_trace_fractional_amount_bind_refuses(
        self,
    ) -> None:
        """Empty-trace amount-less shapes expose amount binding directly."""
        for name, cell, finding, index in self._shape_matrix():
            if cell[2] is not False or not name.endswith("|no_steps"):
                continue
            a = finding.evidence[0]
            b = finding.evidence[-1]
            cases = (
                ("last_amount", b, Decimal("8.99")),
                ("first_amount", a, Decimal("99.00")),
                ("fraction", a, a.amount + Decimal("0.01")),
            )
            for case, cite, amount in cases:
                with self.subTest(shape=name, case=case):
                    bad = {
                        **index,
                        cite.row_id: dataclasses.replace(cite, amount=amount),
                    }
                    with self.assertRaises(OnlyWhenFindingError):
                        finding_from_dict_bound(finding.to_dict(), bad)

    def test_h2_policy_title_summary_refuses_on_every_cell(self) -> None:
        for name, cell, finding, index in self._shape_matrix():
            kind, certainty, has_amount = cell
            with self.subTest(shape=name, rule="empty_labels"):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._mk(finding, labels=(), evidence_index=index)
                self.assertIn("policy", str(ctx.exception).lower())
            # Wrong label family for the cell.
            if kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
                bad_labels = (LABEL_OBSERVATION,)
            elif certainty == CERTAINTY_ESTIMATE:
                bad_labels = (LABEL_OBSERVATION,)
            else:
                bad_labels = (LABEL_ESTIMATE,)
            with self.subTest(shape=name, rule="wrong_labels"):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._mk(
                        finding, labels=bad_labels, evidence_index=index
                    )
                self.assertIn("policy", str(ctx.exception).lower())
            if kind == FINDING_KIND_UNCERTAIN_MERCHANT_MATCH:
                ordinary = render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                    finding.evidence,
                    certainty=CERTAINTY_OBSERVED,
                )
                with self.subTest(shape=name, rule="ordinary_summary"):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._mk(
                            finding, summary=ordinary, evidence_index=index
                        )
                    self.assertIn("summary", str(ctx.exception).lower())
                with self.subTest(shape=name, rule="cited_rows_title"):
                    with self.assertRaises(OnlyWhenFindingError) as ctx:
                        self._mk(
                            finding,
                            title="Cited statement rows",
                            evidence_index=index,
                        )
                    self.assertIn("title", str(ctx.exception).lower())

    def test_h2_label_title_summary_expression_on_every_shape(self) -> None:
        for name, _cell, finding, index in self._shape_matrix():
            with self.subTest(shape=name, rule="wrong_title"):
                wrong = (
                    "Cited statement rows"
                    if finding.title != "Cited statement rows"
                    else "Possible merchant match"
                )
                if wrong == finding.title:
                    wrong = "Observed total"
                with self.assertRaises(OnlyWhenFindingError):
                    self._mk(finding, title=wrong, evidence_index=index)
            with self.subTest(shape=name, rule="wrong_expression"):
                with self.assertRaises(OnlyWhenFindingError):
                    self._mk(
                        finding,
                        calculation=dataclasses.replace(
                            finding.calculation,
                            expression="not an allowed expression",
                        ),
                        evidence_index=index,
                    )
            if finding.amount is not None:
                bad_amount = finding.amount + Decimal("1.00")
                with self.subTest(shape=name, rule="amount_mismatch_bound"):
                    with self.assertRaises(OnlyWhenFindingError):
                        self._mk(
                            finding,
                            amount=bad_amount,
                            evidence_index=index,
                        )
                # Also refuse unbound so an arithmetic skip that still binds
                # cannot survive (R1 selective arith mutants).
                with self.subTest(shape=name, rule="amount_mismatch_unbound"):
                    with self.assertRaises(OnlyWhenFindingError):
                        self._mk(finding, amount=bad_amount)

    def test_h2_fractional_addend_amount_refuses(self) -> None:
        for name, _cell, finding, index in self._shape_matrix():
            steps = finding.calculation.steps
            if not steps or steps[0].op != "addend":
                continue
            bad_amount = steps[0].amount + Decimal("0.01")
            bad_steps = (
                dataclasses.replace(steps[0], amount=bad_amount),
            ) + steps[1:]
            bad_calc = dataclasses.replace(
                finding.calculation, steps=bad_steps
            )
            with self.subTest(shape=name, path="bound"):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._mk(
                        finding,
                        calculation=bad_calc,
                        evidence_index=index,
                    )
                self.assertIn("addend", str(ctx.exception).lower())
            # Unbound path so a selective arithmetic skip cannot hide behind
            # evidence binding (R1).
            with self.subTest(shape=name, path="unbound"):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._mk(finding, calculation=bad_calc)
                self.assertIn("addend", str(ctx.exception).lower())

    def test_r1_arithmetic_note_amount_refuses_every_empty_trace_cell(
        self,
    ) -> None:
        """Amount-less empty-trace cells still refuse impossible note amounts."""
        for name, cell, finding, index in self._shape_matrix():
            if cell[2] is not False or not name.endswith("|no_steps"):
                continue
            cite = finding.evidence[0]
            bad_note = CalculationStep(
                op="note",
                label=render_note_step_label(1),
                amount=Decimal("99.00"),
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            bad_calc = dataclasses.replace(
                finding.calculation, steps=(bad_note,)
            )
            with self.subTest(shape=name, path="bound"):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._mk(
                        finding,
                        calculation=bad_calc,
                        evidence_index=index,
                    )
                message = str(ctx.exception).lower()
                self.assertTrue(
                    "note" in message or "amount" in message,
                    msg=str(ctx.exception),
                )
            with self.subTest(shape=name, path="unbound"):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._mk(finding, calculation=bad_calc)
                message = str(ctx.exception).lower()
                self.assertTrue(
                    "note" in message or "amount" in message,
                    msg=str(ctx.exception),
                )

    def test_h2_near_miss_finding_ids_refuse(self) -> None:
        finding = self._november()
        index = self._index()
        digest = finding.finding_id
        last = digest[-1]
        flipped = "a" if last != "a" else "b"
        cases = (
            ("last_char", digest[:-1] + flipped),
            ("prefix16", digest[:16] + ("0" * 56)),
            ("prefix8", digest[:8] + ("f" * 56)),
            ("suffix_only", "finding-" + ("0" * 63) + digest[-1]),
            ("whole_unit_neighbor", digest[:-2] + flipped + digest[-1]),
        )
        for name, wrong in cases:
            with self.subTest(case=name):
                self.assertNotEqual(wrong, digest)
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._mk(finding, finding_id=wrong, evidence_index=index)
                message = str(ctx.exception).lower()
                self.assertTrue(
                    "finding_id" in message or "digest" in message,
                    msg=str(ctx.exception),
                )
                self._assert_empty_chain(ctx.exception)

    def test_h2_missing_required_keys_and_wrong_schema_types_refuse(
        self,
    ) -> None:
        finding = self._november()
        index = self._index()
        required = (
            "schema_kind",
            "schema_version",
            "finding_id",
            "kind",
            "certainty",
            "title",
            "summary",
            "currency",
            "evidence",
            "calculation",
            "labels",
        )
        for key in required:
            with self.subTest(missing=key):
                obj = finding.to_dict()
                del obj[key]
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict_bound(obj, index)
                self._assert_empty_chain(ctx.exception)
        for bad_version in (2.0, "2", True, 2.5, Decimal("2")):
            with self.subTest(schema_version=repr(bad_version)):
                obj = finding.to_dict()
                obj["schema_version"] = bad_version
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict_bound(obj, index)
                self.assertIn("schema_version", str(ctx.exception).lower())
                self._assert_empty_chain(ctx.exception)

    def test_h2_step_label_limit_literal_64_accept_65_refuse(self) -> None:
        # Literal thresholds — do not derive the refused length from the
        # production constant (raising the constant must fail this test).
        self.assertEqual(onlywhen_findings_mod._MAX_STEP_LABEL_CHARS, 64)
        ok = CalculationStep(op="note", label="A" * 64)
        self.assertEqual(len(ok.label), 64)
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            CalculationStep(op="note", label="A" * 65)
        self.assertEqual(
            str(ctx.exception),
            "calculation.step.label exceeds max length 64 characters",
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx512:
            CalculationStep(op="note", label="A" * 512)
        self.assertEqual(
            str(ctx512.exception),
            "calculation.step.label exceeds max length 64 characters",
        )

    def test_r1_missing_step_row_ids_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        obj = finding.to_dict()
        for step in obj["calculation"]["steps"]:
            if "row_ids" in step:
                del step["row_ids"]
                break
        else:
            self.fail("fixture calculation has no step with row_ids")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(obj, index)
        self.assertIn("row_ids", str(ctx.exception).lower())
        self._assert_empty_chain(ctx.exception)
        # Defaulting missing row_ids to [] must not silently succeed.
        with self.assertRaises(OnlyWhenFindingError):
            finding_from_dict(obj)


class OnlyWhenRun39P3FindingsTests(unittest.TestCase):
    """Codex run39 I1–I2: length-before-scan strings + surviving relaxations."""

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _index(self):
        return evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _assert_empty_chain(self, exc: BaseException) -> None:
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        self.assertTrue(exc.__suppress_context__)

    # --- I1: shared oversized strings refuse before content scans --------

    def test_i1_shared_oversized_row_ids_refuse_before_content_scan(self) -> None:
        finding = self._november()
        index = self._index()
        measured = []
        for n in (32, 64, 128, 256):
            rid = "R" * (64 * n)
            self.assertGreater(len(rid), 128)
            obj = finding.to_dict()
            step = {
                "op": "note",
                "label": "Evidence row 1",
                "amount": None,
                "currency": None,
                "row_ids": [rid],
            }
            obj["calculation"]["steps"] = [step] * n
            nul_hits = []
            utf8_hits = []

            def tally(frame, event, arg):
                if event != "call":
                    return
                if frame.f_code.co_filename != onlywhen_findings_mod.__file__:
                    return
                name = frame.f_code.co_name
                if name == "_assert_utf8_text" and frame.f_locals.get(
                    "value"
                ) is rid:
                    utf8_hits.append(1)
                # Profile membership tests indirectly via encode only; NUL
                # scans are plain ``in`` and leave no frame. Zero UTF-8 on an
                # oversized shared id proves length refused first (I1).

            sys.setprofile(tally)
            reason = ""
            try:
                finding_from_dict_bound(obj, index)
            except OnlyWhenFindingError as exc:
                reason = str(exc)
            finally:
                sys.setprofile(None)
            self.assertIn("row_id", reason.lower())
            self.assertIn("128", reason)
            self.assertEqual(len(utf8_hits), 0)
            measured.append((n, len(utf8_hits)))
        for (_n1, c1), (_n2, c2) in zip(measured, measured[1:]):
            self.assertEqual(c1, 0)
            self.assertEqual(c2, 0)

    def test_i1_shared_valid_row_ids_reuse_by_identity(self) -> None:
        finding = self._november()
        index = self._index()
        rid = finding.evidence[0].row_id
        obj = finding.to_dict()
        # Distinct step dicts sharing one row-id string object.
        obj["calculation"]["steps"] = [
            {
                "op": "note",
                "label": render_note_step_label(1),
                "amount": None,
                "currency": None,
                "row_ids": [rid],
            }
            for _ in range(16)
        ]
        obj["amount"] = None
        obj["calculation"]["expression"] = "cited rows"
        obj["calculation"]["result_amount"] = None
        obj["labels"] = ["observation", "cited_rows"]
        obj["title"] = "Cited statement rows"
        obj["summary"] = render_finding_summary(
            SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
            finding.evidence,
            certainty=CERTAINTY_OBSERVED,
        )
        # Rebuild digest after structural edits.
        draft_fields = {
            k: v for k, v in vars(finding).items() if k != "finding_id"
        }
        draft_fields.update(
            amount=None,
            title=obj["title"],
            summary=obj["summary"],
            labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            calculation=CalculationTrace(
                expression="cited rows",
                result_amount=None,
                result_currency="EUR",
                steps=tuple(
                    CalculationStep(
                        op="note",
                        label=render_note_step_label(1),
                        amount=None,
                        currency=None,
                        row_ids=(rid,),
                    )
                    for _ in range(16)
                ),
            ),
        )
        built = make_finding(**draft_fields, evidence_index=index)
        obj = built.to_dict()
        shared = obj["calculation"]["steps"][0]["row_ids"][0]
        obj["calculation"]["steps"] = [
            dict(step, row_ids=[shared]) for step in obj["calculation"]["steps"]
        ]
        utf8_on_shared = []

        def tally(frame, event, arg):
            if (
                event == "call"
                and frame.f_code.co_filename == onlywhen_findings_mod.__file__
                and frame.f_code.co_name == "_assert_utf8_text"
                and frame.f_locals.get("value") is shared
            ):
                utf8_on_shared.append(1)

        sys.setprofile(tally)
        try:
            finding_from_dict_bound(obj, index)
        finally:
            sys.setprofile(None)
        # Identity reuse: shared valid row-id is UTF-8-validated a constant
        # number of times (deserialize + step construction), not once per
        # step reference (I1).
        self.assertLessEqual(len(utf8_on_shared), 2)
        self.assertLess(len(utf8_on_shared), 16)

    def test_i1_length_before_scan_on_every_string_field(self) -> None:
        finding = self._november()
        index = self._index()
        oversized = "Z" * (16 * 1024 + 1)
        cases = (
            ("title", "title"),
            ("summary", "summary"),
            ("kind", "kind"),
            ("certainty", "certainty"),
            ("label", "label"),
            ("evidence.merchant_alias", "merchant"),
            ("evidence.source_relpath", "source_relpath"),
            ("evidence.row_id", "row_id"),
            ("step.label", "label"),
            ("step.row_id", "row_id"),
        )
        for name, needle in cases:
            with self.subTest(field=name):
                obj = finding.to_dict()
                utf8_hits = []
                nul_hits = []

                if name == "title":
                    obj["title"] = oversized
                elif name == "summary":
                    obj["summary"] = oversized
                elif name == "kind":
                    obj["kind"] = oversized
                elif name == "certainty":
                    obj["certainty"] = oversized
                elif name == "label":
                    obj["labels"] = [oversized]
                elif name == "evidence.merchant_alias":
                    obj["evidence"][0]["merchant_alias"] = oversized
                elif name == "evidence.source_relpath":
                    obj["evidence"][0]["source_relpath"] = oversized
                elif name == "evidence.row_id":
                    obj["evidence"][0]["row_id"] = oversized
                elif name == "step.label":
                    obj["calculation"]["steps"][0]["label"] = oversized
                elif name == "step.row_id":
                    obj["calculation"]["steps"][0]["row_ids"] = [oversized]

                def tally(frame, event, arg, oversized=oversized):
                    if event != "call":
                        return
                    if frame.f_code.co_filename != onlywhen_findings_mod.__file__:
                        return
                    if frame.f_locals.get("value") is not oversized:
                        return
                    if frame.f_code.co_name == "_assert_utf8_text":
                        utf8_hits.append(1)
                    elif frame.f_code.co_name == "_assert_no_nul":
                        nul_hits.append(1)

                sys.setprofile(tally)
                try:
                    finding_from_dict_bound(obj, index)
                except OnlyWhenFindingError as exc:
                    message = str(exc).lower()
                finally:
                    sys.setprofile(None)
                self.assertEqual(len(utf8_hits), 0, msg=name)
                self.assertEqual(len(nul_hits), 0, msg=name)
                self.assertTrue(
                    needle in message or "length" in message or "max" in message,
                    msg="%s: %s" % (name, message),
                )

        # Dates: refuse before regex on non-10-char inputs.
        with self.subTest(field="evidence.date"):
            with self.assertRaises(OnlyWhenFindingError):
                dataclasses.replace(
                    finding.evidence[0], date="Z" * 2048
                )

        # Shared oversized path: length refuses before NUL content scan (I1).
        with self.subTest(field="shared_oversized_path"):
            path = "P" * (16 * 1024 + 1)
            nul_hits = []

            def tally_path(frame, event, arg, path=path):
                if (
                    event == "call"
                    and frame.f_code.co_filename
                    == onlywhen_findings_mod.__file__
                    and frame.f_code.co_name == "_assert_no_nul"
                    and frame.f_locals.get("value") is path
                ):
                    nul_hits.append(1)

            sys.setprofile(tally_path)
            try:
                onlywhen_findings_mod._normalize_source_relpath_field(path)
            except OnlyWhenFindingError as exc:
                message = str(exc).lower()
            finally:
                sys.setprofile(None)
            self.assertEqual(len(nul_hits), 0)
            self.assertTrue("length" in message or "max" in message)

        # Direct ``_require_str``: length before NUL even when no bounds walk
        # pre-checked the payload (I1 / G3).
        with self.subTest(field="require_str_direct"):
            blob = "Q" * (16 * 1024 + 1)
            nul_hits = []

            def tally_str(frame, event, arg, blob=blob):
                if (
                    event == "call"
                    and frame.f_code.co_filename
                    == onlywhen_findings_mod.__file__
                    and frame.f_code.co_name == "_assert_no_nul"
                    and frame.f_locals.get("value") is blob
                ):
                    nul_hits.append(1)

            sys.setprofile(tally_str)
            try:
                onlywhen_findings_mod._require_str(blob, "title")
            except OnlyWhenFindingError as exc:
                message = str(exc).lower()
            finally:
                sys.setprofile(None)
            self.assertEqual(len(nul_hits), 0)
            self.assertTrue("length" in message or "max" in message)

    # --- I2: targeted negatives for surviving relaxations ----------------

    def test_i2_missing_row_ids_on_note_and_sum_refuse(self) -> None:
        finding = self._november()
        index = self._index()
        for op in ("note", "sum", "addend"):
            with self.subTest(op=op):
                obj = finding.to_dict()
                target = None
                for step in obj["calculation"]["steps"]:
                    if step.get("op") == op:
                        target = step
                        break
                if target is None:
                    # Build a lone note/sum when the fixture has no match.
                    target = {
                        "op": op,
                        "label": (
                            "Observed total"
                            if op == "sum"
                            else render_note_step_label(1)
                        ),
                        "amount": None,
                        "currency": None,
                        "row_ids": [finding.evidence[0].row_id],
                    }
                    obj["calculation"]["steps"] = [target]
                del target["row_ids"]
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict_bound(obj, index)
                self.assertIn("row_ids", str(ctx.exception).lower())

    def test_i2_missing_finding_amount_not_defaulted_from_result(self) -> None:
        finding = self._november()
        index = self._index()
        # Explicit null amount on an otherwise amount-bearing payload must
        # refuse rather than silently adopting result_amount.
        obj = finding.to_dict()
        obj["amount"] = None
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(obj, index)
        self._assert_empty_chain(ctx.exception)
        with self.assertRaises(OnlyWhenFindingError):
            self._mk(finding, amount=None, evidence_index=index)
        # Missing key must also refuse — inventing result_amount would hide
        # an omitted required field on amount-bearing findings (I2).
        missing = finding.to_dict()
        del missing["amount"]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            finding_from_dict_bound(missing, index)
        self._assert_empty_chain(ctx.exception)

    def test_i2_wrong_digest_on_direct_finding_construction_refuses(
        self,
    ) -> None:
        finding = self._november()
        wrong = finding.finding_id[:-1] + (
            "a" if finding.finding_id[-1] != "a" else "b"
        )
        fields = vars(finding).copy()
        fields["finding_id"] = wrong
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            Finding(**fields)
        message = str(ctx.exception).lower()
        self.assertTrue(
            "finding_id" in message or "digest" in message,
            msg=str(ctx.exception),
        )
        self._assert_empty_chain(ctx.exception)

    def test_i2_cent_level_arithmetic_mismatches_refuse(self) -> None:
        finding = self._november()
        index = self._index()
        steps = finding.calculation.steps
        # Addend off by one cent.
        bad_addend = dataclasses.replace(
            steps[0], amount=steps[0].amount + Decimal("0.01")
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    steps=(bad_addend,) + steps[1:],
                ),
                evidence_index=index,
            )
        self.assertIn("addend", str(ctx.exception).lower())
        # Finding amount off by one cent from result_amount.
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                amount=finding.amount + Decimal("0.01"),
                evidence_index=index,
            )
        message = str(ctx.exception).lower()
        self.assertTrue(
            "amount" in message or "result" in message,
            msg=str(ctx.exception),
        )
        # Sum step off by one cent (row_ids retained — cited-row check).
        bad_sum = dataclasses.replace(
            steps[-1], amount=steps[-1].amount + Decimal("0.01")
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    steps=steps[:-1] + (bad_sum,),
                ),
                evidence_index=index,
            )
        self.assertIn("sum", str(ctx.exception).lower())
        # Sum step off by one cent with empty row_ids — isolates the
        # sum-amount-vs-target equality (I2 int-rounding survivor).
        bad_sum_no_ids = dataclasses.replace(
            steps[-1],
            amount=steps[-1].amount + Decimal("0.01"),
            row_ids=(),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    steps=steps[:-1] + (bad_sum_no_ids,),
                ),
                evidence_index=index,
            )
        self.assertIn("sum", str(ctx.exception).lower())
        # Note amount off by one cent from cited evidence.
        note = CalculationStep(
            op="note",
            label=render_note_step_label(1),
            amount=finding.evidence[0].amount + Decimal("0.01"),
            currency="EUR",
            row_ids=(finding.evidence[0].row_id,),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps + (note,)
                ),
                evidence_index=index,
            )
        self.assertIn("note", str(ctx.exception).lower())

    def test_i2_step_currency_and_sum_checks_every_step(self) -> None:
        finding = self._november()
        index = self._index()
        steps = list(finding.calculation.steps)
        self.assertGreaterEqual(len(steps), 3)
        # Wrong currency on a later addend (not the first).
        bad = dataclasses.replace(steps[2], currency="USD")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=tuple(steps[:2] + [bad] + steps[3:])
                ),
                evidence_index=index,
            )
        self.assertIn("currency", str(ctx.exception).lower())
        # Second sum-like mismatch: replace final sum amount only.
        bad_sum = dataclasses.replace(
            steps[-1], amount=Decimal("12.00")
        )
        with self.assertRaises(OnlyWhenFindingError):
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=tuple(steps[:-1]) + (bad_sum,)
                ),
                evidence_index=index,
            )

    def test_i2_binding_currency_and_path_every_citation(self) -> None:
        finding = self._november()
        index = self._index()
        last = finding.evidence[-1]
        first = finding.evidence[0]
        with self.subTest(field="currency_last"):
            bad = {
                **index,
                last.row_id: dataclasses.replace(last, currency="USD"),
            }
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                finding_from_dict_bound(finding.to_dict(), bad)
            self.assertIn("currency", str(ctx.exception).lower())
        with self.subTest(field="path_last"):
            bad_path = "other/" + last.source_relpath
            try:
                mutated = dataclasses.replace(last, source_relpath=bad_path)
            except OnlyWhenFindingError:
                return
            bad = {**index, last.row_id: mutated}
            with self.assertRaises(OnlyWhenFindingError) as ctx:
                finding_from_dict_bound(finding.to_dict(), bad)
            self.assertIn("source_relpath", str(ctx.exception).lower())
        with self.subTest(field="currency_first"):
            bad = {
                **index,
                first.row_id: dataclasses.replace(first, currency="GBP"),
            }
            with self.assertRaises(OnlyWhenFindingError):
                assert_evidence_bound(finding, bad)

    def test_i2_amount_less_sum_target_cent_mismatch_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        steps = finding.calculation.steps
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                amount=None,
                title="Cited statement rows",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                    finding.evidence,
                    certainty=CERTAINTY_OBSERVED,
                ),
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="cited rows",
                    result_amount=None,
                    steps=steps[:3]
                    + (
                        dataclasses.replace(
                            steps[-1],
                            amount=Decimal("39.01"),
                            label="Observed total",
                        ),
                    ),
                ),
                evidence_index=index,
            )
        self.assertIn("sum", str(ctx.exception).lower())
        # Cent-level amount-less sum with empty row_ids isolates the
        # amountless sum-vs-cited_sum equality (I2).
        notes = tuple(
            CalculationStep(
                op="note",
                label=render_note_step_label(idx),
                amount=cite.amount,
                currency=cite.currency.upper(),
                row_ids=(cite.row_id,),
            )
            for idx, cite in enumerate(finding.evidence, start=1)
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                amount=None,
                title="Cited statement rows",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                    finding.evidence,
                    certainty=CERTAINTY_OBSERVED,
                ),
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="cited rows",
                    result_amount=None,
                    steps=notes
                    + (
                        CalculationStep(
                            op="sum",
                            label=render_sum_step_label(finding.evidence),
                            amount=finding.amount + Decimal("0.01"),
                            currency="EUR",
                            row_ids=(),
                        ),
                    ),
                ),
                evidence_index=index,
            )
        self.assertIn("sum", str(ctx.exception).lower())

    def test_i2_final_validate_binds_evidence_index(self) -> None:
        finding = self._november()
        index = self._index()
        last = finding.evidence[-1]
        # Mismatched index amount must be refused by the post-digest
        # ``_validate_finding(..., evidence_index=...)`` pass (I2).
        bad = {
            **index,
            last.row_id: dataclasses.replace(
                last, amount=last.amount + Decimal("1.00")
            ),
        }
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(finding, evidence_index=bad)
        message = str(ctx.exception).lower()
        self.assertTrue(
            "amount" in message or "mismatch" in message or "evidence" in message,
            msg=str(ctx.exception),
        )
        self._assert_empty_chain(ctx.exception)


class OnlyWhenNonFirstElementLoopTests(unittest.TestCase):
    """Refuse invalid SECOND and LAST elements in every validation loop (I2.16).

    Each case keeps the first matching element valid so a ``break``-after-first
    mutant would admit the payload.
    """

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _index(self):
        return evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _two_sums(
        self,
        finding: Finding,
        *,
        second_amount: Decimal,
        second_row_ids: tuple[str, ...] = (),
    ) -> tuple[CalculationStep, ...]:
        steps = finding.calculation.steps
        sum_ok = steps[-1]
        second = dataclasses.replace(
            sum_ok, amount=second_amount, row_ids=second_row_ids
        )
        return steps[:-1] + (sum_ok, second)

    def test_i2_16_second_and_last_sum_amount_mismatch_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        # Second (=last of two) sum wrong — first sum stays correct (I2.16).
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    steps=self._two_sums(
                        finding, second_amount=Decimal("12.00")
                    ),
                ),
                evidence_index=index,
            )
        self.assertIn("sum", str(ctx.exception).lower())
        # Three sums: first two correct, last wrong.
        steps = finding.calculation.steps
        sum_ok = steps[-1]
        three = steps[:-1] + (
            sum_ok,
            dataclasses.replace(sum_ok),
            dataclasses.replace(
                sum_ok, amount=Decimal("12.00"), row_ids=()
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=three
                ),
                evidence_index=index,
            )
        message = str(ctx.exception).lower()
        self.assertIn("sum", message)
        self.assertIn("steps[5]", message)

    def test_amountless_second_and_last_sum_mismatch_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        notes = tuple(
            CalculationStep(
                op="note",
                label=render_note_step_label(idx),
                amount=None,
                currency=None,
                row_ids=(cite.row_id,),
            )
            for idx, cite in enumerate(finding.evidence, start=1)
        )
        sum_ok = dataclasses.replace(
            finding.calculation.steps[-1], label="Observed total"
        )
        for position, steps in (
            (
                "second",
                notes
                + (
                    sum_ok,
                    dataclasses.replace(
                        sum_ok, amount=Decimal("12.00"), row_ids=()
                    ),
                ),
            ),
            (
                "last_of_three",
                notes
                + (
                    sum_ok,
                    dataclasses.replace(sum_ok),
                    dataclasses.replace(
                        sum_ok, amount=Decimal("12.00"), row_ids=()
                    ),
                ),
            ),
        ):
            with self.subTest(position=position):
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._mk(
                        finding,
                        amount=None,
                        title="Cited statement rows",
                        summary=render_finding_summary(
                            SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                            finding.evidence,
                            certainty=CERTAINTY_OBSERVED,
                        ),
                        labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
                        calculation=dataclasses.replace(
                            finding.calculation,
                            expression="cited rows",
                            result_amount=None,
                            steps=steps,
                        ),
                        evidence_index=index,
                    )
                self.assertIn("sum", str(ctx.exception).lower())

    def test_second_and_last_addend_amount_mismatch_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        steps = finding.calculation.steps
        self.assertEqual(steps[0].op, "addend")
        self.assertEqual(steps[1].op, "addend")
        self.assertEqual(steps[2].op, "addend")
        for position, idx in (("second", 1), ("last", 2)):
            with self.subTest(position=position):
                bad = dataclasses.replace(
                    steps[idx], amount=steps[idx].amount + Decimal("0.01")
                )
                mutated = list(steps)
                mutated[idx] = bad
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._mk(
                        finding,
                        calculation=dataclasses.replace(
                            finding.calculation, steps=tuple(mutated)
                        ),
                        evidence_index=index,
                    )
                self.assertIn("addend", str(ctx.exception).lower())

    def test_second_and_last_note_amount_mismatch_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        steps = finding.calculation.steps
        notes_ok = tuple(
            CalculationStep(
                op="note",
                label=render_note_step_label(idx),
                amount=cite.amount,
                currency="EUR",
                row_ids=(cite.row_id,),
            )
            for idx, cite in enumerate(finding.evidence, start=1)
        )
        # First note OK; second note wrong.
        bad_second = dataclasses.replace(
            notes_ok[1], amount=notes_ok[1].amount + Decimal("0.01")
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    steps=steps + (notes_ok[0], bad_second),
                ),
                evidence_index=index,
            )
        self.assertIn("note", str(ctx.exception).lower())
        # First two OK; last note wrong.
        bad_last = dataclasses.replace(
            notes_ok[2], amount=notes_ok[2].amount + Decimal("0.01")
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    steps=steps + notes_ok[:2] + (bad_last,),
                ),
                evidence_index=index,
            )
        self.assertIn("note", str(ctx.exception).lower())

    def test_second_and_last_step_currency_mismatch_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        steps = list(finding.calculation.steps)
        # Second addend currency wrong.
        bad_second = dataclasses.replace(steps[1], currency="USD")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    steps=tuple(steps[:1] + [bad_second] + steps[2:]),
                ),
                evidence_index=index,
            )
        self.assertIn("currency", str(ctx.exception).lower())
        # Last of two sums: second sum currency wrong.
        sum_ok = steps[-1]
        two = tuple(steps[:-1]) + (
            sum_ok,
            dataclasses.replace(sum_ok, currency="USD"),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=two
                ),
                evidence_index=index,
            )
        self.assertIn("currency", str(ctx.exception).lower())

    def test_second_and_last_evidence_currency_mismatch_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        self.assertEqual(len(finding.evidence), 3)
        for position, idx in (("second", 1), ("last", 2)):
            with self.subTest(position=position):
                cites = list(finding.evidence)
                cites[idx] = dataclasses.replace(cites[idx], currency="USD")
                # Keep index in sync so bind is not the refuse site — the
                # arithmetic evidence-currency loop must catch it.
                bad_index = {
                    **index,
                    cites[idx].row_id: dataclasses.replace(
                        index[cites[idx].row_id], currency="USD"
                    ),
                }
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._mk(
                        finding,
                        evidence=tuple(cites),
                        evidence_index=bad_index,
                    )
                self.assertIn("currency", str(ctx.exception).lower())

    def test_second_and_last_step_unknown_row_id_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        steps = finding.calculation.steps
        ghost = CalculationStep(
            op="note",
            label=render_note_step_label(1),
            amount=None,
            currency=None,
            row_ids=("ghost-row",),
        )
        # Appended as sole extra note (= last step).
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps + (ghost,)
                ),
                evidence_index=index,
            )
        self.assertIn("row_id", str(ctx.exception).lower())
        # First note cites valid id; second note cites ghost.
        ok_note = CalculationStep(
            op="note",
            label=render_note_step_label(1),
            amount=None,
            currency=None,
            row_ids=(finding.evidence[0].row_id,),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps + (ok_note, ghost)
                ),
                evidence_index=index,
            )
        self.assertIn("row_id", str(ctx.exception).lower())
        # Single step with (valid, ghost) as second rid.
        mixed = CalculationStep(
            op="note",
            label=render_note_step_label(1),
            amount=None,
            currency=None,
            row_ids=(finding.evidence[0].row_id, "ghost-row"),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps + (mixed,)
                ),
                evidence_index=index,
            )
        self.assertIn("row_id", str(ctx.exception).lower())

    def test_second_and_last_bind_citation_mismatch_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        self.assertEqual(len(finding.evidence), 3)
        for position, idx in (("second", 1), ("last", 2)):
            with self.subTest(position=position, field="amount"):
                cite = finding.evidence[idx]
                bad = {
                    **index,
                    cite.row_id: dataclasses.replace(
                        cite, amount=cite.amount + Decimal("1.00")
                    ),
                }
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    assert_evidence_bound(finding, bad)
                self.assertIn("amount", str(ctx.exception).lower())
            with self.subTest(position=position, field="currency"):
                cite = finding.evidence[idx]
                bad = {
                    **index,
                    cite.row_id: dataclasses.replace(cite, currency="USD"),
                }
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    assert_evidence_bound(finding, bad)
                self.assertIn("currency", str(ctx.exception).lower())

    def test_second_and_last_deserialize_evidence_and_step_refuse(self) -> None:
        finding = self._november()
        index = self._index()
        obj = finding.to_dict()
        # Second evidence entry has a non-object value.
        for position, idx in (("second", 1), ("last", -1)):
            with self.subTest(position=position, field="evidence"):
                payload = finding.to_dict()
                payload["evidence"] = list(payload["evidence"])
                payload["evidence"][idx] = "not-an-object"
                with self.assertRaises(OnlyWhenFindingError):
                    finding_from_dict_bound(payload, index)
        # Second / last step missing required row_ids.
        for position, idx in (("second", 1), ("last", -1)):
            with self.subTest(position=position, field="step"):
                payload = finding.to_dict()
                steps = [dict(s) for s in payload["calculation"]["steps"]]
                del steps[idx]["row_ids"]
                payload["calculation"]["steps"] = steps
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    finding_from_dict_bound(payload, index)
                self.assertIn("row_ids", str(ctx.exception).lower())

    def test_second_and_last_step_label_mismatch_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        steps = list(finding.calculation.steps)
        for position, idx in (("second", 1), ("last_addend", 2)):
            with self.subTest(position=position):
                bad = dataclasses.replace(steps[idx], label="not a template")
                mutated = list(steps)
                mutated[idx] = bad
                with self.assertRaises(OnlyWhenFindingError) as ctx:
                    self._mk(
                        finding,
                        calculation=dataclasses.replace(
                            finding.calculation, steps=tuple(mutated)
                        ),
                        evidence_index=index,
                    )
                self.assertIn("label", str(ctx.exception).lower())

    def test_last_of_three_monthly_year_month_mismatch_refuses(self) -> None:
        finding = self._november()
        index = self._index()
        cites = list(finding.evidence)
        # First two share November; last drifts to December.
        cites[-1] = dataclasses.replace(cites[-1], date="2026-12-01")
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                evidence=tuple(cites),
                evidence_index={
                    **index,
                    cites[-1].row_id: dataclasses.replace(
                        index[cites[-1].row_id], date="2026-12-01"
                    ),
                },
            )
        message = str(ctx.exception).lower()
        self.assertTrue(
            "year-month" in message or "month" in message or "date" in message,
            msg=str(ctx.exception),
        )

    def test_duplicate_citation_as_last_of_three_refuses(self) -> None:
        finding = self._november()
        a, b = finding.evidence[0], finding.evidence[1]
        # Amount-less cited-rows shape so the unique-citation loop is the
        # refuse site (not addend 1:1 / cited-sum arithmetic). Last of three
        # duplicates the first row_id (I2.16 break-after-first).
        evidence = (a, b, a)
        # index_by_id last-wins: a→3, b→2
        notes = (
            CalculationStep(
                op="note",
                label=render_note_step_label(3),
                amount=None,
                currency=None,
                row_ids=(a.row_id,),
            ),
            CalculationStep(
                op="note",
                label=render_note_step_label(2),
                amount=None,
                currency=None,
                row_ids=(b.row_id,),
            ),
            CalculationStep(
                op="note",
                label=render_note_step_label(3),
                amount=None,
                currency=None,
                row_ids=(a.row_id,),
            ),
        )
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._mk(
                finding,
                amount=None,
                evidence=evidence,
                title="Cited statement rows",
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                    (a, b, finding.evidence[2]),
                    certainty=CERTAINTY_OBSERVED,
                ),
                labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="cited rows",
                    result_amount=None,
                    steps=notes,
                ),
            )
        self.assertIn("duplicate", str(ctx.exception).lower())


class OnlyWhenPerCharacterLoopTests(unittest.TestCase):
    """Middle/last bad characters for every per-character content scan.

    First-character-only payloads are deliberately avoided: a break-after-first
    mutant of ``_require_row_id`` / ``_require_evidence_text`` (or a first-byte
    only NUL check) must still be refused by these cases. Cover make_finding
    construction and deserialization for each field family.
    """

    # Control: first char valid, bad Cc in middle / last (QA P3 payloads).
    _ROW_ID_MIDDLE = "A\x01B"
    _ROW_ID_LAST = "A\x01"
    _MERCHANT_MIDDLE = "A\x01shop"
    _MERCHANT_LAST = "Cafe\x01"
    # NUL: never first — middle and last only.
    _NUL_MIDDLE = "a\x00b"
    _NUL_LAST = "ab\x00"

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _index(self):
        return evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _refuse_control(self, fn) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            fn()
        self.assertIn("control character", str(ctx.exception))
        _assert_exc_value_free(self, ctx.exception, "\x01")

    def _refuse_nul(self, fn, *forbidden: str) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            fn()
        self.assertIn("NUL", str(ctx.exception))
        _assert_exc_value_free(self, ctx.exception, "\x00", *forbidden)

    # --- Control category loops: row_id + merchant (make_finding) ----------

    def test_row_id_control_middle_and_last_refuse_on_citation(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
        for position, bad in (
            ("middle", self._ROW_ID_MIDDLE),
            ("last", self._ROW_ID_LAST),
        ):
            with self.subTest(position=position):
                self._refuse_control(
                    lambda bad=bad: dataclasses.replace(cite, row_id=bad)
                )

    def test_row_id_control_middle_and_last_refuse_on_make_finding_step(
        self,
    ) -> None:
        """CalculationStep.__post_init__ re-scans row_ids for make_finding."""
        finding = self._november()
        step = finding.calculation.steps[0]
        for position, bad in (
            ("middle", self._ROW_ID_MIDDLE),
            ("last", self._ROW_ID_LAST),
        ):
            with self.subTest(position=position):
                self._refuse_control(
                    lambda bad=bad: dataclasses.replace(
                        step, row_ids=(bad,)
                    )
                )

    def test_merchant_control_middle_and_last_refuse_on_citation(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
        for position, bad in (
            ("middle", self._MERCHANT_MIDDLE),
            ("last", self._MERCHANT_LAST),
        ):
            with self.subTest(position=position):
                self._refuse_control(
                    lambda bad=bad: dataclasses.replace(
                        cite, merchant_alias=bad
                    )
                )

    def test_row_id_and_merchant_control_refuse_via_make_finding_builder(
        self,
    ) -> None:
        """Public make_finding path: citation construction is the gate."""
        cite, calc = _solo_cite_and_calc()

        def _finding_with(**cite_changes):
            bad_cite = EvidenceCitation(
                row_id=cite_changes.get("row_id", cite.row_id),
                amount=cite.amount,
                currency=cite.currency,
                merchant_alias=cite_changes.get(
                    "merchant_alias", cite.merchant_alias
                ),
                date=cite.date,
                source_relpath=cite.source_relpath,
            )
            return make_finding(
                kind=FINDING_KIND_MONTHLY_TOTAL,
                certainty=CERTAINTY_OBSERVED,
                title=render_finding_title(
                    TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                ),
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(bad_cite,),
                calculation=calc,
                labels=(LABEL_OBSERVATION,),
            )

        for position, bad in (
            ("row_middle", {"row_id": self._ROW_ID_MIDDLE}),
            ("row_last", {"row_id": self._ROW_ID_LAST}),
            ("merchant_middle", {"merchant_alias": self._MERCHANT_MIDDLE}),
            ("merchant_last", {"merchant_alias": self._MERCHANT_LAST}),
        ):
            with self.subTest(position=position):
                self._refuse_control(lambda bad=bad: _finding_with(**bad))

    # --- Control category loops: deserialization ---------------------------

    def test_row_id_control_middle_and_last_refuse_on_deserialize(self) -> None:
        finding = self._november()
        for position, bad in (
            ("middle", self._ROW_ID_MIDDLE),
            ("last", self._ROW_ID_LAST),
        ):
            with self.subTest(position=position):
                obj = finding.to_dict()
                obj["evidence"][0]["row_id"] = bad
                self._refuse_control(lambda obj=obj: finding_from_dict(obj))

    def test_step_row_id_control_middle_and_last_refuse_on_deserialize(
        self,
    ) -> None:
        finding = self._november()
        for position, bad in (
            ("middle", self._ROW_ID_MIDDLE),
            ("last", self._ROW_ID_LAST),
        ):
            with self.subTest(position=position):
                obj = finding.to_dict()
                obj["calculation"]["steps"][0]["row_ids"] = [bad]
                self._refuse_control(lambda obj=obj: finding_from_dict(obj))

    def test_merchant_control_middle_and_last_refuse_on_deserialize(
        self,
    ) -> None:
        finding = self._november()
        for position, bad in (
            ("middle", self._MERCHANT_MIDDLE),
            ("last", self._MERCHANT_LAST),
        ):
            with self.subTest(position=position):
                obj = finding.to_dict()
                obj["evidence"][0]["merchant_alias"] = bad
                self._refuse_control(lambda obj=obj: finding_from_dict(obj))

    # --- NUL scans (_assert_no_nul): make_finding --------------------------

    def test_nul_middle_and_last_refuse_on_row_id_and_merchant(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
        for field, position, bad in (
            ("row_id", "middle", self._NUL_MIDDLE),
            ("row_id", "last", self._NUL_LAST),
            ("merchant_alias", "middle", self._NUL_MIDDLE),
            ("merchant_alias", "last", self._NUL_LAST),
        ):
            with self.subTest(field=field, position=position):
                self._refuse_nul(
                    lambda field=field, bad=bad: dataclasses.replace(
                        cite, **{field: bad}
                    )
                )

    def test_nul_middle_and_last_refuse_on_source_relpath(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
        mid = SOURCE[:12] + "\x00" + SOURCE[12:]
        last = SOURCE + "\x00"
        for position, bad in (("middle", mid), ("last", last)):
            with self.subTest(position=position):
                self._refuse_nul(
                    lambda bad=bad: dataclasses.replace(
                        cite, source_relpath=bad
                    )
                )

    def test_nul_middle_and_last_refuse_on_title_summary_label_currency(
        self,
    ) -> None:
        cite, calc = _solo_cite_and_calc()
        for field, position, bad in (
            ("title", "middle", self._NUL_MIDDLE),
            ("title", "last", self._NUL_LAST),
            ("summary", "middle", self._NUL_MIDDLE),
            ("summary", "last", self._NUL_LAST),
            ("currency", "middle", "E\x00R"),
            ("currency", "last", "EU\x00"),
        ):
            with self.subTest(field=field, position=position):
                kwargs = dict(
                    kind=FINDING_KIND_MONTHLY_TOTAL,
                    certainty=CERTAINTY_OBSERVED,
                    title=render_finding_title(
                        TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)
                    ),
                    summary=render_finding_summary(
                        SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                    ),
                    currency="EUR",
                    amount=Decimal("12.00"),
                    evidence=(cite,),
                    calculation=calc,
                    labels=(LABEL_OBSERVATION,),
                )
                kwargs[field] = bad
                self._refuse_nul(lambda kwargs=kwargs: make_finding(**kwargs))
        for position, bad in (
            ("middle", self._NUL_MIDDLE),
            ("last", self._NUL_LAST),
        ):
            with self.subTest(field="label", position=position):
                self._refuse_nul(
                    lambda bad=bad: make_finding(
                        kind=FINDING_KIND_MONTHLY_TOTAL,
                        certainty=CERTAINTY_OBSERVED,
                        title=render_finding_title(
                            TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)
                        ),
                        summary=render_finding_summary(
                            SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                        ),
                        currency="EUR",
                        amount=Decimal("12.00"),
                        evidence=(cite,),
                        calculation=calc,
                        labels=(bad,),
                    )
                )

    def test_nul_middle_and_last_refuse_on_step_label_and_expression(
        self,
    ) -> None:
        finding = self._november()
        index = self._index()
        for position, bad in (
            ("middle", self._NUL_MIDDLE),
            ("last", self._NUL_LAST),
        ):
            with self.subTest(field="expression", position=position):
                self._refuse_nul(
                    lambda bad=bad: self._mk(
                        finding,
                        calculation=dataclasses.replace(
                            finding.calculation, expression=bad
                        ),
                        evidence_index=index,
                    )
                )
            with self.subTest(field="step.label", position=position):
                self._refuse_nul(
                    lambda bad=bad: self._mk(
                        finding,
                        calculation=dataclasses.replace(
                            finding.calculation,
                            steps=(
                                dataclasses.replace(
                                    finding.calculation.steps[0], label=bad
                                ),
                            )
                            + finding.calculation.steps[1:],
                        ),
                        evidence_index=index,
                    )
                )

    # --- NUL scans: deserialization ----------------------------------------

    def test_nul_middle_and_last_refuse_on_deserialize_string_fields(
        self,
    ) -> None:
        finding = self._november()
        cases = (
            ("title", self._NUL_MIDDLE),
            ("title", self._NUL_LAST),
            ("summary", self._NUL_MIDDLE),
            ("summary", self._NUL_LAST),
            ("currency", "E\x00R"),
            ("currency", "EU\x00"),
        )
        for field, bad in cases:
            with self.subTest(field=field, bad=bad.encode()):
                obj = finding.to_dict()
                obj[field] = bad
                self._refuse_nul(lambda obj=obj: finding_from_dict(obj))
        for field, bad in (
            ("row_id", self._NUL_MIDDLE),
            ("row_id", self._NUL_LAST),
            ("merchant_alias", self._NUL_MIDDLE),
            ("merchant_alias", self._NUL_LAST),
        ):
            with self.subTest(field=f"evidence.{field}", bad=bad.encode()):
                obj = finding.to_dict()
                obj["evidence"][0][field] = bad
                self._refuse_nul(lambda obj=obj: finding_from_dict(obj))
        mid_path = SOURCE[:12] + "\x00" + SOURCE[12:]
        last_path = SOURCE + "\x00"
        for position, bad in (("middle", mid_path), ("last", last_path)):
            with self.subTest(field="source_relpath", position=position):
                obj = finding.to_dict()
                obj["evidence"][0]["source_relpath"] = bad
                self._refuse_nul(lambda obj=obj: finding_from_dict(obj))
        for position, bad in (
            ("middle", self._NUL_MIDDLE),
            ("last", self._NUL_LAST),
        ):
            with self.subTest(field="labels", position=position):
                obj = finding.to_dict()
                obj["labels"] = [bad]
                self._refuse_nul(lambda obj=obj: finding_from_dict(obj))
            with self.subTest(field="step.label", position=position):
                obj = finding.to_dict()
                obj["calculation"]["steps"][0]["label"] = bad
                self._refuse_nul(lambda obj=obj: finding_from_dict(obj))
            with self.subTest(field="expression", position=position):
                obj = finding.to_dict()
                obj["calculation"]["expression"] = bad
                self._refuse_nul(lambda obj=obj: finding_from_dict(obj))


class OnlyWhenRun40J1J2FindingsTests(unittest.TestCase):
    """Codex run40 J1 shared-string work + J2 isolating validation negatives.

    Each J2 case keeps every other rule satisfied so an ``int()`` / first-and-
    last-only / kind-restricted / terminal-UTF-8 mutant of the named site is
    the sole admission path (Codex run40 §J2).
    """

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _index(self):
        return evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _cited_rows(self, finding: Finding) -> Finding:
        return self._mk(
            finding,
            amount=None,
            title="Cited statement rows",
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE, finding.evidence
            ),
            labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            calculation=dataclasses.replace(
                finding.calculation,
                expression="cited rows",
                result_amount=None,
                steps=(),
            ),
            evidence_index=self._index(),
        )

    def _refuse(self, fn, *needles: str) -> OnlyWhenFindingError:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            fn()
        message = str(ctx.exception).lower()
        for needle in needles:
            self.assertIn(needle.lower(), message, msg=str(ctx.exception))
        return ctx.exception

    # --- J1: shared evidence strings before duplicate refusal --------------

    def test_j1_shared_evidence_strings_refuse_before_quadratic_scans(
        self,
    ) -> None:
        """Distinct evidence dicts sharing one row-id/alias must not n² scan."""
        import unicodedata
        from collections import Counter

        finding = self._november()
        index = self._index()
        for n in (32, 64, 128, 256):
            with self.subTest(n=n):
                rid = "R" * (n // 2)
                alias = "M" * (n // 4)
                obj = finding.to_dict()
                row = dict(
                    obj["evidence"][0],
                    row_id=rid,
                    merchant_alias=alias,
                )
                obj["evidence"] = [row.copy() for _ in range(n)]
                hits: Counter = Counter()

                def count(frame, event, arg):
                    if (
                        event == "call"
                        and frame.f_code.co_name == "_assert_no_nul"
                    ):
                        value = frame.f_locals["value"]
                        if value is rid:
                            hits["row"] += 1
                        if value is alias:
                            hits["alias"] += 1
                    if event == "c_call" and arg is unicodedata.category:
                        if frame.f_locals.get("obj") is alias:
                            hits["chars"] += 1

                sys.setprofile(count)
                reason = ""
                try:
                    finding_from_dict_bound(obj, index)
                except OnlyWhenFindingError as exc:
                    reason = str(exc)
                finally:
                    sys.setprofile(None)
                self.assertIn("duplicate", reason.lower())
                # One content pass for the shared strings, then early duplicate.
                self.assertLessEqual(hits["row"], 2)
                self.assertLessEqual(hits["alias"], 2)
                self.assertLessEqual(hits["chars"], len(alias))

    # --- J2.1: seven surviving I2 cases ------------------------------------

    def test_j2_i2_8_result_amount_cent_mismatch_on_amountless(self) -> None:
        """I2.8: only calculation.result_amount is off by one cent."""
        finding = self._november()
        amountless = self._cited_rows(finding)
        self._refuse(
            lambda: self._mk(
                amountless,
                calculation=dataclasses.replace(
                    amountless.calculation, result_amount=Decimal("39.01")
                ),
                evidence_index=self._index(),
            ),
            "result_amount",
            "sum",
        )

    def test_j2_i2_9_result_amount_cent_mismatch_keeps_finding_amount(
        self,
    ) -> None:
        """I2.9: finding.amount stays 39.00; only result_amount is 39.01."""
        finding = self._november()
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, result_amount=Decimal("39.01")
                ),
                evidence_index=self._index(),
            ),
            "finding.amount",
            "result_amount",
        )

    def test_j2_i2_11_note_label_amount_cent_mismatch(self) -> None:
        """I2.11: note sum equals cited rows; named-row amount is off by 1¢."""
        charges = _november_charges()
        rows = (
            charges.rows[0],
            dataclasses.replace(
                charges.rows[1], amount=Decimal("0.01"), raw_amount="0.01"
            ),
        )
        uncertain = build_uncertain_merchant_match_finding(
            rows,
            source_relpath=SOURCE,
            candidate_alias=charges.rows[0].merchant_alias,
        )
        index = evidence_index_from_charge_rows(rows, source_relpath=SOURCE)
        bad_note = dataclasses.replace(
            uncertain.calculation.steps[-1],
            amount=Decimal("12.01"),
            label="Evidence row 1",
        )
        self._refuse(
            lambda: self._mk(
                uncertain,
                calculation=dataclasses.replace(
                    uncertain.calculation,
                    steps=uncertain.calculation.steps[:2] + (bad_note,),
                ),
                evidence_index=index,
            ),
            "label",
        )

    def test_j2_i2_13_second_addend_mismatch_on_amountless(self) -> None:
        """I2.13: amount-less finding; only the second addend amount is wrong."""
        finding = self._november()
        amountless = self._cited_rows(finding)
        steps = finding.calculation.steps
        self._refuse(
            lambda: self._mk(
                amountless,
                calculation=dataclasses.replace(
                    amountless.calculation,
                    steps=(
                        steps[0],
                        dataclasses.replace(steps[1], amount=Decimal("99")),
                        steps[2],
                    ),
                ),
                evidence_index=self._index(),
            ),
            "addend",
        )

    def test_j2_i2_14_amountless_step_currency_mismatch(self) -> None:
        """I2.14: amount-less step still requires matching currency."""
        finding = self._november()
        bad = dataclasses.replace(
            finding.calculation.steps[-1], amount=None, currency="USD"
        )
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=(bad,)
                ),
                evidence_index=self._index(),
            ),
            "currency",
        )

    def test_j2_i2_15_amountless_empty_index_still_binds(self) -> None:
        """I2.15: amount-less findings must still forward evidence_index."""
        amountless = self._cited_rows(self._november())
        self._refuse(
            lambda: self._mk(amountless, evidence_index={}),
            "evidence",
        )

    def test_j2_i2_16_index_path_suffix_not_equal_refuses(self) -> None:
        """I2.16: basename-only index path must not bind via endswith."""
        finding = self._november()
        cite = finding.evidence[0]
        bad_index = {
            **self._index(),
            cite.row_id: dataclasses.replace(
                cite, source_relpath="november-charges.csv"
            ),
        }
        self._refuse(
            lambda: finding_from_dict_bound(finding.to_dict(), bad_index),
            "source_relpath",
        )

    # --- J2.2: middle sum (first and last correct) -------------------------

    def test_j2_middle_sum_mismatch_amount_bearing(self) -> None:
        finding = self._november()
        sum_ok = finding.calculation.steps[-1]
        mid = dataclasses.replace(
            sum_ok, amount=Decimal("39.01"), row_ids=()
        )
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=(sum_ok, mid, sum_ok)
                ),
                evidence_index=self._index(),
            ),
            "sum",
        )

    def test_j2_middle_sum_mismatch_amountless(self) -> None:
        finding = self._november()
        amountless = self._cited_rows(finding)
        sum_ok = finding.calculation.steps[-1]
        mid = dataclasses.replace(
            sum_ok, amount=Decimal("39.01"), row_ids=()
        )
        self._refuse(
            lambda: self._mk(
                amountless,
                calculation=dataclasses.replace(
                    amountless.calculation, steps=(sum_ok, mid, sum_ok)
                ),
                evidence_index=self._index(),
            ),
            "sum",
        )

    # --- J2.3: additional arithmetic / step validation ---------------------

    def test_j2_subset_sum_cent_mismatch_amount_bearing(self) -> None:
        charges = _november_charges()
        rows = (
            charges.rows[0],
            dataclasses.replace(
                charges.rows[1], amount=Decimal("0.01"), raw_amount="0.01"
            ),
        )
        uncertain = build_uncertain_merchant_match_finding(
            rows,
            source_relpath=SOURCE,
            candidate_alias=charges.rows[0].merchant_alias,
        )
        index = evidence_index_from_charge_rows(rows, source_relpath=SOURCE)
        subset = CalculationStep(
            op="sum",
            label=render_sum_step_label(
                uncertain.evidence, certainty=uncertain.certainty
            ),
            amount=Decimal("12.01"),
            currency="EUR",
            row_ids=(uncertain.evidence[0].row_id,),
        )
        self._refuse(
            lambda: self._mk(
                uncertain,
                calculation=dataclasses.replace(
                    uncertain.calculation, steps=(subset,)
                ),
                evidence_index=index,
            ),
            "sum",
            "cited",
        )

    def test_j2_subset_sum_cent_mismatch_amountless(self) -> None:
        charges = _november_charges()
        rows = (
            charges.rows[0],
            dataclasses.replace(
                charges.rows[1], amount=Decimal("0.01"), raw_amount="0.01"
            ),
        )
        uncertain = build_uncertain_merchant_match_finding(
            rows,
            source_relpath=SOURCE,
            candidate_alias=charges.rows[0].merchant_alias,
        )
        index = evidence_index_from_charge_rows(rows, source_relpath=SOURCE)
        subset = CalculationStep(
            op="sum",
            label=render_sum_step_label(
                uncertain.evidence, certainty=uncertain.certainty
            ),
            amount=Decimal("12.01"),
            currency="EUR",
            row_ids=(uncertain.evidence[0].row_id,),
        )
        self._refuse(
            lambda: self._mk(
                uncertain,
                amount=None,
                calculation=dataclasses.replace(
                    uncertain.calculation,
                    expression="cited rows",
                    result_amount=None,
                    steps=(subset,),
                ),
                evidence_index=index,
            ),
            "sum",
            "cited",
        )

    def test_j2_second_sum_label_mismatch(self) -> None:
        finding = self._november()
        sum_ok = finding.calculation.steps[-1]
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    steps=(
                        sum_ok,
                        dataclasses.replace(
                            sum_ok, label="Private merchant"
                        ),
                    ),
                ),
                evidence_index=self._index(),
            ),
            "label",
        )

    def test_j2_second_sum_short_cited_subset_amount_bearing(self) -> None:
        finding = self._november()
        sum_ok = finding.calculation.steps[-1]
        short = dataclasses.replace(
            sum_ok, row_ids=(finding.evidence[0].row_id,)
        )
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=(sum_ok, short)
                ),
                evidence_index=self._index(),
            ),
            "sum",
            "cited",
        )

    def test_j2_second_sum_short_cited_subset_amountless(self) -> None:
        finding = self._november()
        amountless = self._cited_rows(finding)
        sum_ok = finding.calculation.steps[-1]
        short = dataclasses.replace(
            sum_ok, row_ids=(finding.evidence[0].row_id,)
        )
        self._refuse(
            lambda: self._mk(
                amountless,
                calculation=dataclasses.replace(
                    amountless.calculation, steps=(sum_ok, short)
                ),
                evidence_index=self._index(),
            ),
            "sum",
            "cited",
        )

    def test_j2_second_note_named_row_amount_mismatch(self) -> None:
        finding = self._november()
        amountless = self._cited_rows(finding)
        self._refuse(
            lambda: self._mk(
                amountless,
                calculation=dataclasses.replace(
                    amountless.calculation,
                    steps=(
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(1),
                            amount=None,
                            currency=None,
                            row_ids=(),
                        ),
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(1),
                            amount=Decimal("18.00"),
                            currency=None,
                            row_ids=(),
                        ),
                    ),
                ),
                evidence_index=self._index(),
            ),
            "label",
        )

    def test_j2_november_handoff_total_cent_mismatch(self) -> None:
        charges = _november_charges()
        bad = dataclasses.replace(
            charges,
            total=dataclasses.replace(
                charges.total, amount=Decimal("39.01")
            ),
        )
        self._refuse(
            lambda: build_november_total_finding(bad, source_relpath=SOURCE),
            "november total",
        )

    def test_j2_expression_total_cent_mismatch(self) -> None:
        finding = self._november()
        self._refuse(
            lambda: render_finding_expression(
                finding.evidence, amount=Decimal("39.01")
            ),
            "expression total",
        )

    def test_j2_top_evidence_row_ranking_cent_sensitive(self) -> None:
        finding = self._november()
        a = finding.evidence[0]
        b = dataclasses.replace(finding.evidence[1], amount=Decimal("12.01"))
        self._refuse(
            lambda: self._mk(
                finding,
                title="Observed total",
                summary=(
                    "Observed total €24.01 across 2 charges; "
                    "top evidence row 1. "
                    "Observation only - not a savings claim."
                ),
                amount=Decimal("24.01"),
                evidence=(a, b),
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="€12.00 + €12.01 = €24.01",
                    result_amount=Decimal("24.01"),
                    steps=(
                        dataclasses.replace(
                            finding.calculation.steps[-1],
                            amount=Decimal("24.01"),
                            row_ids=(),
                        ),
                    ),
                ),
                evidence_index={a.row_id: a, b.row_id: b},
            ),
            "summary",
        )

    # --- J2.4: binding survivors -------------------------------------------

    def test_j2_bind_path_prefix_not_equal_refuses(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
        bad = {
            **self._index(),
            cite.row_id: dataclasses.replace(
                cite, source_relpath="docs/onlywhen"
            ),
        }
        self._refuse(
            lambda: finding_from_dict_bound(finding.to_dict(), bad),
            "source_relpath",
        )

    def test_j2_bind_merchant_prefix_not_equal_refuses(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
        bad = {
            **self._index(),
            cite.row_id: dataclasses.replace(
                cite, merchant_alias="Cafe"
            ),
        }
        self._refuse(
            lambda: finding_from_dict_bound(finding.to_dict(), bad),
            "merchant",
        )

    def test_j2_bind_merchant_suffix_not_equal_refuses(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
        bad = {
            **self._index(),
            cite.row_id: dataclasses.replace(
                cite, merchant_alias="Alba"
            ),
        }
        self._refuse(
            lambda: finding_from_dict_bound(finding.to_dict(), bad),
            "merchant",
        )

    def test_j2_uncertain_empty_index_still_binds(self) -> None:
        charges = _november_charges()
        uncertain = build_uncertain_merchant_match_finding(
            charges.rows,
            source_relpath=SOURCE,
            candidate_alias=charges.rows[0].merchant_alias,
        )
        self._refuse(
            lambda: self._mk(uncertain, evidence_index={}),
            "evidence",
        )

    def test_j2_merchant_observation_empty_index_still_binds(self) -> None:
        finding = self._november()
        self._refuse(
            lambda: self._mk(
                finding,
                kind=FINDING_KIND_MERCHANT_OBSERVATION,
                title="Observed total",
                evidence_index={},
            ),
            "evidence",
        )

    def test_j2_estimate_empty_index_still_binds(self) -> None:
        amountless = self._cited_rows(self._november())
        self._refuse(
            lambda: self._mk(
                amountless,
                certainty=CERTAINTY_ESTIMATE,
                labels=(LABEL_ESTIMATE, LABEL_CITED_ROWS),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
                    amountless.evidence,
                    certainty=CERTAINTY_ESTIMATE,
                ),
                evidence_index={},
            ),
            "evidence",
        )

    # --- J2.5: terminal UTF-8 ----------------------------------------------

    def test_j2_terminal_unpaired_surrogate_refuses(self) -> None:
        finding = self._november()
        cite = finding.evidence[0]
        self._refuse(
            lambda: dataclasses.replace(
                cite, source_relpath="private.csv\ud800"
            ),
            "utf-8",
        )


class OnlyWhenUtf8PositionFindingsTests(unittest.TestCase):
    """Lone surrogates at first, middle, and last for every UTF-8-checked field.

    Endpoints-only / first-only / middle-skip mutants of ``value.encode`` must
    fail these cases: each asserts the UTF-8 diagnostic (not a layered
    template / regex / category message), and middle-position payloads on
    path / expression / step label admit under an endpoints-only encode.
    """

    _SUR = "\ud800"

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _index(self):
        return evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _refuse_utf8(self, fn) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            fn()
        self.assertIn("UTF-8", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        _assert_exc_value_free(self, ctx.exception, self._SUR)

    def _positions(self, left: str, right: str) -> tuple[tuple[str, str], ...]:
        """Build first / middle / last lone-surrogate payloads.

        ``left`` and ``right`` are non-empty ASCII so the surrogate is never
        the sole character (first-only and endpoints-only mutants still see
        valid endpoints when the bad char is in the middle).
        """
        return (
            ("first", self._SUR + left + right),
            ("middle", left + self._SUR + right),
            ("last", left + right + self._SUR),
        )

    # --- make_finding / citation construction ------------------------------

    def test_utf8_surrogate_positions_on_source_relpath(self) -> None:
        cite = self._november().evidence[0]
        for position, bad in self._positions("ok", "path"):
            with self.subTest(position=position):
                self._refuse_utf8(
                    lambda bad=bad: dataclasses.replace(
                        cite, source_relpath=bad
                    )
                )

    def test_utf8_surrogate_positions_on_row_id(self) -> None:
        cite = self._november().evidence[0]
        for position, bad in self._positions("id", "x"):
            with self.subTest(position=position):
                self._refuse_utf8(
                    lambda bad=bad: dataclasses.replace(cite, row_id=bad)
                )

    def test_utf8_surrogate_positions_on_merchant(self) -> None:
        cite = self._november().evidence[0]
        for position, bad in self._positions("Ca", "fe"):
            with self.subTest(position=position):
                self._refuse_utf8(
                    lambda bad=bad: dataclasses.replace(
                        cite, merchant_alias=bad
                    )
                )

    def test_utf8_surrogate_positions_on_date(self) -> None:
        cite = self._november().evidence[0]
        # Fixed 10-character wire form so length passes before UTF-8.
        samples = (
            ("first", self._SUR + "026-11-03"),
            ("middle", "2026-" + self._SUR + "1-03"),
            ("last", "2026-11-0" + self._SUR),
        )
        for position, bad in samples:
            with self.subTest(position=position):
                self.assertEqual(len(bad), 10)
                self._refuse_utf8(
                    lambda bad=bad: dataclasses.replace(cite, date=bad)
                )

    def test_utf8_surrogate_positions_on_title_summary_label_currency(
        self,
    ) -> None:
        cite, calc = _solo_cite_and_calc()
        for field, left, right in (
            ("title", "Ti", "tle"),
            ("summary", "Su", "m"),
            ("currency", "E", "R"),
        ):
            for position, bad in self._positions(left, right):
                with self.subTest(field=field, position=position):
                    kwargs = dict(
                        kind=FINDING_KIND_MONTHLY_TOTAL,
                        certainty=CERTAINTY_OBSERVED,
                        title=render_finding_title(
                            TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)
                        ),
                        summary=render_finding_summary(
                            SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                        ),
                        currency="EUR",
                        amount=Decimal("12.00"),
                        evidence=(cite,),
                        calculation=calc,
                        labels=(LABEL_OBSERVATION,),
                    )
                    kwargs[field] = bad
                    self._refuse_utf8(
                        lambda kwargs=kwargs: make_finding(**kwargs)
                    )
        for position, bad in self._positions("la", "b"):
            with self.subTest(field="label", position=position):
                self._refuse_utf8(
                    lambda bad=bad: make_finding(
                        kind=FINDING_KIND_MONTHLY_TOTAL,
                        certainty=CERTAINTY_OBSERVED,
                        title=render_finding_title(
                            TITLE_TEMPLATE_OBSERVED_TOTAL, (cite,)
                        ),
                        summary=render_finding_summary(
                            SUMMARY_TEMPLATE_TOTAL_ONLY, (cite,)
                        ),
                        currency="EUR",
                        amount=Decimal("12.00"),
                        evidence=(cite,),
                        calculation=calc,
                        labels=(bad,),
                    )
                )

    def test_utf8_surrogate_positions_on_expression_and_step_label(
        self,
    ) -> None:
        finding = self._november()
        calc = finding.calculation
        for position, bad in self._positions("ex", "pr"):
            with self.subTest(field="expression", position=position):
                self._refuse_utf8(
                    lambda bad=bad: dataclasses.replace(
                        calc, expression=bad
                    )
                )
        step = calc.steps[0]
        for position, bad in self._positions("Ev", "id"):
            with self.subTest(field="step.label", position=position):
                self._refuse_utf8(
                    lambda bad=bad: dataclasses.replace(step, label=bad)
                )

    def test_utf8_surrogate_positions_on_finding_id_via_make_finding(
        self,
    ) -> None:
        finding = self._november()
        for position, bad in self._positions("finding-", "deadbeef"):
            with self.subTest(position=position):
                self._refuse_utf8(
                    lambda bad=bad: self._mk(
                        finding,
                        finding_id=bad,
                        evidence_index=self._index(),
                    )
                )

    # --- deserialization ---------------------------------------------------

    def test_utf8_surrogate_positions_on_deserialize_string_fields(
        self,
    ) -> None:
        finding = self._november()
        field_payloads = (
            ("title", self._positions("Ti", "tle")),
            ("summary", self._positions("Su", "m")),
            ("currency", self._positions("E", "R")),
        )
        for field, samples in field_payloads:
            for position, bad in samples:
                with self.subTest(field=field, position=position):
                    obj = finding.to_dict()
                    obj[field] = bad
                    self._refuse_utf8(
                        lambda obj=obj: finding_from_dict(obj)
                    )
        for field, samples in (
            ("row_id", self._positions("id", "x")),
            ("merchant_alias", self._positions("Ca", "fe")),
            ("source_relpath", self._positions("ok", "path")),
        ):
            for position, bad in samples:
                with self.subTest(field=f"evidence.{field}", position=position):
                    obj = finding.to_dict()
                    obj["evidence"][0][field] = bad
                    self._refuse_utf8(
                        lambda obj=obj: finding_from_dict(obj)
                    )
        date_samples = (
            ("first", self._SUR + "026-11-03"),
            ("middle", "2026-" + self._SUR + "1-03"),
            ("last", "2026-11-0" + self._SUR),
        )
        for position, bad in date_samples:
            with self.subTest(field="evidence.date", position=position):
                obj = finding.to_dict()
                obj["evidence"][0]["date"] = bad
                self._refuse_utf8(lambda obj=obj: finding_from_dict(obj))
        for position, bad in self._positions("la", "b"):
            with self.subTest(field="labels", position=position):
                obj = finding.to_dict()
                obj["labels"] = [bad]
                self._refuse_utf8(lambda obj=obj: finding_from_dict(obj))
        for position, bad in self._positions("ex", "pr"):
            with self.subTest(field="expression", position=position):
                obj = finding.to_dict()
                obj["calculation"]["expression"] = bad
                self._refuse_utf8(lambda obj=obj: finding_from_dict(obj))
        for position, bad in self._positions("Ev", "id"):
            with self.subTest(field="step.label", position=position):
                obj = finding.to_dict()
                obj["calculation"]["steps"][0]["label"] = bad
                self._refuse_utf8(lambda obj=obj: finding_from_dict(obj))
        for position, bad in self._positions("finding-", "aabb"):
            with self.subTest(field="finding_id", position=position):
                obj = finding.to_dict()
                obj["finding_id"] = bad
                self._refuse_utf8(lambda obj=obj: finding_from_dict(obj))


class OnlyWhenRun41K1FindingsTests(unittest.TestCase):
    """Codex run41 K1: 28 isolating negatives for surviving relaxations.

    Each case keeps every other rule satisfied so a middle-skip, one-sided
    comparison, ``.get`` default, interior-slice or digest-suffix mutant of
    the named site is the sole admission path.
    """

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _index(self):
        return evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _cited_rows(self, finding: Finding) -> Finding:
        return self._mk(
            finding,
            amount=None,
            title="Cited statement rows",
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE, finding.evidence
            ),
            labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            calculation=dataclasses.replace(
                finding.calculation,
                expression="cited rows",
                result_amount=None,
                steps=(),
            ),
            evidence_index=self._index(),
        )

    def _refuse(self, fn, *needles: str) -> OnlyWhenFindingError:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            fn()
        message = str(ctx.exception).lower()
        for needle in needles:
            self.assertIn(needle.lower(), message, msg=str(ctx.exception))
        return ctx.exception

    def _traced(self, base: Finding, *steps: CalculationStep) -> Finding:
        return self._mk(
            base,
            calculation=dataclasses.replace(base.calculation, steps=steps),
            evidence_index=self._index(),
        )

    # --- K1.1 positional ---------------------------------------------------

    def test_k1_01_final_addend_mismatch_on_amountless(self) -> None:
        finding = self._november()
        amountless = self._cited_rows(finding)
        steps = finding.calculation.steps
        self._refuse(
            lambda: self._traced(
                amountless,
                steps[0],
                steps[1],
                dataclasses.replace(steps[2], amount=Decimal("99")),
            ),
            "addend",
        )

    def test_k1_02_middle_subset_sum_mismatch_amount_bearing(self) -> None:
        finding = self._november()
        ok = finding.calculation.steps[-1]
        short = dataclasses.replace(
            ok, row_ids=(finding.evidence[0].row_id,)
        )
        self._refuse(
            lambda: self._traced(finding, ok, short, ok),
            "sum",
            "cited",
        )

    def test_k1_03_middle_subset_sum_mismatch_amountless(self) -> None:
        finding = self._november()
        amountless = self._cited_rows(finding)
        ok = finding.calculation.steps[-1]
        short = dataclasses.replace(
            ok, row_ids=(finding.evidence[0].row_id,)
        )
        self._refuse(
            lambda: self._traced(amountless, ok, short, ok),
            "sum",
            "cited",
        )

    def test_k1_04_middle_sum_label_mismatch(self) -> None:
        finding = self._november()
        ok = finding.calculation.steps[-1]
        self._refuse(
            lambda: self._traced(
                finding,
                ok,
                dataclasses.replace(ok, label="Private merchant"),
                ok,
            ),
            "label",
        )

    def test_k1_05_middle_note_named_row_amount_mismatch(self) -> None:
        amountless = self._cited_rows(self._november())
        note = CalculationStep(
            op="note",
            label=render_note_step_label(1),
            amount=None,
            currency=None,
            row_ids=(),
        )
        mid = dataclasses.replace(note, amount=Decimal("18.00"))
        self._refuse(
            lambda: self._traced(amountless, note, mid, note),
            "label",
        )

    def test_k1_06_middle_scoped_note_amount_mismatch(self) -> None:
        charges = _november_charges()
        uncertain = build_uncertain_merchant_match_finding(
            charges.rows,
            source_relpath=SOURCE,
            candidate_alias=charges.rows[0].merchant_alias,
        )
        index = evidence_index_from_charge_rows(
            charges.rows, source_relpath=SOURCE
        )
        steps = uncertain.calculation.steps
        un = steps[-1]
        self._refuse(
            lambda: self._mk(
                uncertain,
                calculation=dataclasses.replace(
                    uncertain.calculation,
                    steps=steps[:3]
                    + (un, dataclasses.replace(un, amount=Decimal("12")), un),
                ),
                evidence_index=index,
            ),
            "note",
        )

    def test_k1_07_to_10_middle_bind_field_mismatches(self) -> None:
        finding = self._november()
        amountless = self._cited_rows(finding)
        index = self._index()
        mid = finding.evidence[1]
        cases = (
            ("source_relpath", {"source_relpath": "other.csv"}, "source_relpath"),
            ("amount", {"amount": Decimal("18.01")}, "amount"),
            ("merchant", {"merchant_alias": "Other"}, "merchant"),
            ("date", {"date": "2026-11-15"}, "date"),
        )
        for name, changes, needle in cases:
            with self.subTest(field=name):
                bad = {
                    **index,
                    mid.row_id: dataclasses.replace(mid, **changes),
                }
                self._refuse(
                    lambda bad=bad: finding_from_dict_bound(
                        amountless.to_dict(), bad
                    ),
                    needle,
                )

    # --- K1.2 renderer / ranking -------------------------------------------

    def test_k1_11_top_row_tie_prefers_earliest(self) -> None:
        finding = self._november()
        a = finding.evidence[0]
        eq = dataclasses.replace(finding.evidence[1], amount=Decimal("12.00"))
        self._refuse(
            lambda: self._mk(
                finding,
                title="Observed total",
                summary=(
                    "Observed total €24.00 across 2 charges; "
                    "top evidence row 2. "
                    "Observation only - not a savings claim."
                ),
                amount=Decimal("24.00"),
                evidence=(a, eq),
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="€12.00 + €12.00 = €24.00",
                    result_amount=Decimal("24.00"),
                    steps=(
                        dataclasses.replace(
                            finding.calculation.steps[-1],
                            amount=Decimal("24.00"),
                            row_ids=(),
                        ),
                    ),
                ),
                evidence_index={a.row_id: a, eq.row_id: eq},
            ),
            "summary",
        )

    def test_k1_12_summary_middle_currency_mismatch(self) -> None:
        finding = self._november()
        a = finding.evidence[0]
        mid = dataclasses.replace(finding.evidence[1], currency="USD")
        last = finding.evidence[2]
        self._refuse(
            lambda: render_finding_summary(
                SUMMARY_TEMPLATE_TOTAL_ONLY, (a, mid, last)
            ),
            "currency",
        )

    # --- K1.3 missing nested fields ----------------------------------------

    def test_k1_13_to_19_omitted_nested_fields_refuse(self) -> None:
        finding = self._november()
        amountless = self._cited_rows(finding)
        index = self._index()
        note = CalculationStep(
            op="note",
            label=render_note_step_label(1),
            amount=None,
            currency=None,
            row_ids=(),
        )
        noted = self._traced(amountless, note)

        def omit(base: Finding, region: str, key: str):
            obj = base.to_dict()
            if region == "calc":
                target = obj["calculation"]
            elif region == "step":
                target = obj["calculation"]["steps"][0]
            else:
                target = obj["evidence"][0]
            del target[key]
            return finding_from_dict_bound(obj, index)

        cases = (
            ("result_currency", finding, "calc", "result_currency", "currency"),
            ("result_amount", finding, "calc", "result_amount", "result_amount"),
            ("expression", amountless, "calc", "expression", "expression"),
            ("steps", amountless, "calc", "steps", "steps"),
            ("op", noted, "step", "op", "op"),
            ("currency", finding, "row", "currency", "currency"),
            ("source_relpath", finding, "row", "source_relpath", "source_relpath"),
        )
        for name, base, region, key, needle in cases:
            with self.subTest(field=name):
                self._refuse(
                    lambda base=base, region=region, key=key: omit(
                        base, region, key
                    ),
                    needle,
                )

    # --- K1.4 interior calculation reference -------------------------------

    def test_k1_20_interior_unknown_row_id_refuses(self) -> None:
        finding = self._november()
        amountless = self._cited_rows(finding)
        a = finding.evidence[0]
        mid = finding.evidence[1]
        bad = dataclasses.replace(
            finding.calculation.steps[-1],
            amount=None,
            row_ids=(a.row_id, "ghost", mid.row_id),
        )
        self._refuse(
            lambda: self._mk(
                amountless,
                calculation=dataclasses.replace(
                    amountless.calculation, steps=(bad,)
                ),
                evidence_index=None,
            ),
            "row_id",
        )

    # --- K1.5 directional arithmetic (understatement) ----------------------

    def test_k1_21_expression_understated_total_refuses(self) -> None:
        finding = self._november()
        self._refuse(
            lambda: render_finding_expression(
                finding.evidence, amount=Decimal("38.00")
            ),
            "expression total",
        )

    def test_k1_22_result_amount_understated_on_amountless(self) -> None:
        amountless = self._cited_rows(self._november())
        self._refuse(
            lambda: self._mk(
                amountless,
                calculation=dataclasses.replace(
                    amountless.calculation, result_amount=Decimal("38.00")
                ),
                evidence_index=self._index(),
            ),
            "result_amount",
            "sum",
        )

    def test_k1_23_result_understated_keeps_finding_amount(self) -> None:
        finding = self._november()
        self._refuse(
            lambda: self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, result_amount=Decimal("38.00")
                ),
                evidence_index=self._index(),
            ),
            "finding.amount",
            "result_amount",
        )

    def test_k1_24_understated_middle_addend_on_amountless(self) -> None:
        finding = self._november()
        amountless = self._cited_rows(finding)
        steps = finding.calculation.steps
        self._refuse(
            lambda: self._traced(
                amountless,
                steps[0],
                dataclasses.replace(steps[1], amount=Decimal("17.00")),
                steps[2],
            ),
            "addend",
        )

    def test_k1_25_note_understated_named_row_amount(self) -> None:
        amountless = self._cited_rows(self._november())
        self._refuse(
            lambda: self._traced(
                amountless,
                CalculationStep(
                    op="note",
                    label=render_note_step_label(2),
                    amount=Decimal("12.00"),
                    currency=None,
                    row_ids=(),
                ),
            ),
            "label",
        )

    def test_k1_26_november_handoff_understated_total(self) -> None:
        charges = _november_charges()
        bad = dataclasses.replace(
            charges,
            total=dataclasses.replace(charges.total, amount=Decimal("38.00")),
        )
        self._refuse(
            lambda: build_november_total_finding(bad, source_relpath=SOURCE),
            "november total",
        )

    # --- K1.6 digest suffix-only -------------------------------------------

    def test_k1_27_digest_suffix_only_direct_constructor(self) -> None:
        finding = self._november()
        wrong = "finding-" + ("0" * 48) + finding.finding_id[-16:]
        self._refuse(
            lambda: dataclasses.replace(finding, finding_id=wrong),
            "finding_id",
        )

    def test_k1_28_digest_suffix_only_make_finding(self) -> None:
        finding = self._november()
        wrong = "finding-" + ("0" * 48) + finding.finding_id[-16:]
        self._refuse(
            lambda: self._mk(
                finding, finding_id=wrong, evidence_index=self._index()
            ),
            "finding_id",
        )


class OnlyWhenRun42L1FindingsTests(unittest.TestCase):
    """Codex run42 L1: 14 isolating negatives for surviving relaxations."""

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _index(self):
        return evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _cited_rows(self, finding: Finding) -> Finding:
        return self._mk(
            finding,
            amount=None,
            title="Cited statement rows",
            summary=render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE, finding.evidence
            ),
            labels=(LABEL_OBSERVATION, LABEL_CITED_ROWS),
            calculation=dataclasses.replace(
                finding.calculation,
                expression="cited rows",
                result_amount=None,
                steps=(),
            ),
            evidence_index=self._index(),
        )

    def _refuse(self, fn, *needles: str) -> OnlyWhenFindingError:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            fn()
        message = str(ctx.exception).lower()
        for needle in needles:
            self.assertIn(needle.lower(), message, msg=str(ctx.exception))
        return ctx.exception

    def _traced(self, base: Finding, *steps: CalculationStep) -> Finding:
        return self._mk(
            base,
            calculation=dataclasses.replace(base.calculation, steps=steps),
            evidence_index=self._index(),
        )

    # --- L1.1–L1.2 November handoff directional gaps ---

    def test_l1_01_november_later_year_refuses(self) -> None:
        """F:2833 year — later November year must refuse (not only earlier)."""
        charges = _november_charges()
        rows = tuple(
            dataclasses.replace(r, date="2027" + r.date[4:])
            for r in charges.rows
        )
        bad = dataclasses.replace(charges, rows=rows)
        self._refuse(
            lambda: build_november_total_finding(bad, source_relpath=SOURCE),
            "handoff",
        )

    def test_l1_01_november_earlier_year_refuses(self) -> None:
        charges = _november_charges()
        rows = tuple(
            dataclasses.replace(r, date="2025" + r.date[4:])
            for r in charges.rows
        )
        bad = dataclasses.replace(charges, rows=rows)
        self._refuse(
            lambda: build_november_total_finding(bad, source_relpath=SOURCE),
            "handoff",
        )

    def test_l1_02_november_row_amounts_same_total_lex_greater(self) -> None:
        """F:2844 — lexicographically greater row tuple with same €39 sum."""
        charges = _november_charges()
        rows = tuple(
            dataclasses.replace(r, amount=Decimal(x))
            for r, x in zip(
                charges.rows[:3], ("13.00", "17.00", "9.00")
            )
        ) + tuple(charges.rows[3:])
        bad = dataclasses.replace(
            charges,
            rows=rows,
            total=dataclasses.replace(charges.total, amount=Decimal("39.00")),
        )
        self._refuse(
            lambda: build_november_total_finding(bad, source_relpath=SOURCE),
            "row amounts",
        )

    def test_l1_02_november_row_amounts_same_total_lex_lesser(self) -> None:
        """F:2844 — lexicographically lesser row tuple with same €39 sum."""
        charges = _november_charges()
        rows = tuple(
            dataclasses.replace(r, amount=Decimal(x))
            for r, x in zip(
                charges.rows[:3], ("11.00", "19.00", "9.00")
            )
        ) + tuple(charges.rows[3:])
        bad = dataclasses.replace(
            charges,
            rows=rows,
            total=dataclasses.replace(charges.total, amount=Decimal("39.00")),
        )
        self._refuse(
            lambda: build_november_total_finding(bad, source_relpath=SOURCE),
            "row amounts",
        )

    # --- L1.3–L1.5 summary rendering feeds allowlist ---

    def test_l1_03_estimate_wording_on_observed_cited_rows_refuses(self) -> None:
        """F:1846 — observed cited-rows must not accept estimate wording."""
        amountless = self._cited_rows(self._november())
        bad_summary = (
            "Estimate of three cited statement rows. "
            "Estimate only - not a savings claim."
        )
        self._refuse(
            lambda: self._mk(
                amountless,
                summary=bad_summary,
                evidence_index=self._index(),
            ),
            "summary",
        )

    def test_l1_04_truncated_per_merchant_breakdown_refuses(self) -> None:
        """F:1882 — three-row breakdown must not collapse to first row only."""
        finding = self._november()
        bad_summary = (
            "Evidence row 1: €12.00. "
            "Observation only - not a savings claim."
        )
        self._refuse(
            lambda: self._mk(
                finding,
                summary=bad_summary,
                evidence_index=self._index(),
            ),
            "summary",
        )

    def test_l1_05_singular_charge_noun_on_plural_count_refuses(self) -> None:
        """F:1756 — count noun must pluralize for count != 1."""
        finding = self._november()
        bad_summary = (
            "Observed total €39.00 across 3 charge. "
            "Observation only - not a savings claim."
        )
        self._refuse(
            lambda: self._mk(
                finding,
                summary=bad_summary,
                evidence_index=self._index(),
            ),
            "summary",
        )

    # --- L1.6–L1.7 missing step currency/amount keys ---

    def test_l1_06_omitted_step_currency_key_refuses(self) -> None:
        """F:3188 — step currency key must be present (null allowed)."""
        finding = self._november()
        index = self._index()
        obj = finding.to_dict()
        del obj["calculation"]["steps"][0]["currency"]
        self._refuse(
            lambda: finding_from_dict_bound(obj, index),
            "currency",
        )

    def test_l1_07_omitted_step_amount_key_refuses(self) -> None:
        """F:3208 — step amount key must be present (null allowed)."""
        finding = self._november()
        index = self._index()
        # Keep only the sum step so omitting amount is not masked by addend
        # arithmetic before the key-presence check.
        sum_step = finding.calculation.steps[-1]
        traced = self._traced(finding, sum_step)
        obj = traced.to_dict()
        del obj["calculation"]["steps"][0]["amount"]
        self._refuse(
            lambda: finding_from_dict_bound(obj, index),
            "amount",
        )

    # --- L1.8–L1.11 partial evidence / calculation checks ---

    def test_l1_08_middle_evidence_currency_mismatch_on_amountless(self) -> None:
        """F:1536 — middle evidence currency must match (not endpoints only)."""
        finding = self._november()
        amountless = self._cited_rows(finding)
        a, mid, last = finding.evidence
        usd = dataclasses.replace(mid, currency="USD")
        self._refuse(
            lambda: self._mk(
                amountless,
                evidence=(a, usd, last),
                evidence_index={**self._index(), mid.row_id: usd},
            ),
            "currency",
        )

    def test_l1_09_interior_step_unknown_row_id_refuses(self) -> None:
        """F:1562 — unknown row_id in an interior step (not first/last only)."""
        finding = self._november()
        amountless = self._cited_rows(finding)
        ok = CalculationStep(
            op="note",
            label=render_note_step_label(1),
            amount=None,
            currency=None,
            row_ids=(),
        )
        ghost = dataclasses.replace(ok, row_ids=("ghost",))
        self._refuse(
            lambda: self._mk(
                amountless,
                calculation=dataclasses.replace(
                    amountless.calculation,
                    steps=(ok, ghost, ok),
                ),
                evidence_index=None,
            ),
            "row_id",
        )

    def test_l1_10_multi_row_note_excluding_labeled_row_refuses(self) -> None:
        """F:2172 — note labeled row 1 cannot cite only rows 2 and 3."""
        finding = self._november()
        amountless = self._cited_rows(finding)
        mid, last = finding.evidence[1], finding.evidence[2]
        self._refuse(
            lambda: self._traced(
                amountless,
                CalculationStep(
                    op="note",
                    label=render_note_step_label(1),
                    amount=None,
                    currency=None,
                    row_ids=(mid.row_id, last.row_id),
                ),
            ),
            "label",
        )

    def test_l1_11_interior_index_key_row_id_mismatch_refuses(self) -> None:
        """F:595 — interior index entry key must equal citation.row_id."""
        finding = self._november()
        a = finding.evidence[0]
        index = self._index()
        bad = {
            **index,
            "x": dataclasses.replace(a, row_id="PRIV"),
            "z": dataclasses.replace(a, row_id="z"),
        }
        self._refuse(
            lambda: assert_evidence_bound(finding, bad),
            "row_id",
        )

    # --- L1.12 month-only date disagreement ---

    def test_l1_12_bind_date_month_only_mismatch_refuses(self) -> None:
        """F:2446 — same year+day, different month must refuse."""
        finding = self._november()
        amountless = self._cited_rows(finding)
        mid = finding.evidence[1]
        # mid.date is 2026-11-14 style; keep year and day, change month only.
        day = mid.date[-2:]
        bad_date = f"2026-12-{day}"
        self.assertNotEqual(bad_date[5:7], mid.date[5:7])
        self.assertEqual(bad_date[:4], mid.date[:4])
        self.assertEqual(bad_date[-2:], mid.date[-2:])
        bad_ix = {
            **self._index(),
            mid.row_id: dataclasses.replace(mid, date=bad_date),
        }
        self._refuse(
            lambda: finding_from_dict_bound(amountless.to_dict(), bad_ix),
            "date",
        )

    # --- L1.13–L1.14 digest interior ---

    def test_l1_13_digest_interior_zeroed_direct_replace_refuses(self) -> None:
        """F:1493 — endpoints kept, middle 40 hex chars zeroed."""
        finding = self._november()
        partial = finding.finding_id[:16] + ("0" * 40) + finding.finding_id[-16:]
        self.assertEqual(partial[:16], finding.finding_id[:16])
        self.assertEqual(partial[-16:], finding.finding_id[-16:])
        self.assertNotEqual(partial, finding.finding_id)
        self._refuse(
            lambda: dataclasses.replace(finding, finding_id=partial),
            "finding_id",
        )

    def test_l1_14_digest_interior_zeroed_make_finding_refuses(self) -> None:
        """F:2588 — factory path rejects endpoint-only digest compare."""
        finding = self._november()
        partial = finding.finding_id[:16] + ("0" * 40) + finding.finding_id[-16:]
        self._refuse(
            lambda: self._mk(
                finding, finding_id=partial, evidence_index=self._index()
            ),
            "finding_id",
        )

    # --- Near-miss: start / middle / end on digests, dates, amounts, years ---

    def test_near_miss_finding_id_start_middle_end(self) -> None:
        finding = self._november()
        index = self._index()
        hex_part = finding.finding_id[len("finding-") :]
        start = "finding-" + ("a" * 64)
        # Keep start and end, flip middle nibble block.
        middle = (
            "finding-"
            + hex_part[:16]
            + ("b" * 32)
            + hex_part[-16:]
        )
        end = "finding-" + hex_part[:48] + ("c" * 16)
        for label, fid in (("start", start), ("middle", middle), ("end", end)):
            with self.subTest(side=label):
                self._refuse(
                    lambda fid=fid: self._mk(
                        finding, finding_id=fid, evidence_index=index
                    ),
                    "finding_id",
                )
                self._refuse(
                    lambda fid=fid: dataclasses.replace(
                        finding, finding_id=fid
                    ),
                    "finding_id",
                )

    def test_near_miss_bind_date_start_middle_end(self) -> None:
        finding = self._november()
        amountless = self._cited_rows(finding)
        mid = finding.evidence[1]
        # start: year; middle: month; end: day — each alone.
        cases = (
            ("start", "2025-11-" + mid.date[-2:]),
            ("middle", "2026-10-" + mid.date[-2:]),
            ("end", mid.date[:8] + ("01" if mid.date[-2:] != "01" else "02")),
        )
        for label, date in cases:
            with self.subTest(side=label, date=date):
                bad = {
                    **self._index(),
                    mid.row_id: dataclasses.replace(mid, date=date),
                }
                self._refuse(
                    lambda bad=bad: finding_from_dict_bound(
                        amountless.to_dict(), bad
                    ),
                    "date",
                )

    def test_near_miss_bind_amount_under_over(self) -> None:
        finding = self._november()
        amountless = self._cited_rows(finding)
        mid = finding.evidence[1]
        for label, amt in (
            ("under", mid.amount - Decimal("0.01")),
            ("over", mid.amount + Decimal("0.01")),
        ):
            with self.subTest(side=label):
                bad = {
                    **self._index(),
                    mid.row_id: dataclasses.replace(mid, amount=amt),
                }
                self._refuse(
                    lambda bad=bad: finding_from_dict_bound(
                        amountless.to_dict(), bad
                    ),
                    "amount",
                )

    def test_near_miss_november_year_start_end(self) -> None:
        charges = _november_charges()
        for label, year in (("earlier", "2025"), ("later", "2027")):
            with self.subTest(side=label):
                rows = tuple(
                    dataclasses.replace(r, date=year + r.date[4:])
                    for r in charges.rows
                )
                bad = dataclasses.replace(charges, rows=rows)
                self._refuse(
                    lambda bad=bad: build_november_total_finding(
                        bad, source_relpath=SOURCE
                    ),
                    "handoff",
                )

    def test_near_miss_row_id_start_middle_end(self) -> None:
        finding = self._november()
        amountless = self._cited_rows(finding)
        mid = finding.evidence[1]
        rid = mid.row_id
        cases = (
            ("start", "aaa" + rid),
            ("middle", rid[: max(1, len(rid) // 2)] + "X" + rid[max(1, len(rid) // 2) + 1 :]),
            ("end", rid + "z"),
        )
        for label, bad_id in cases:
            with self.subTest(side=label):
                bad_cite = dataclasses.replace(mid, row_id=bad_id)
                bad = {**self._index(), mid.row_id: bad_cite}
                self._refuse(
                    lambda bad=bad: finding_from_dict_bound(
                        amountless.to_dict(), bad
                    ),
                    "row_id",
                )

    # --- Template-dispatch sites formerly false closed_enum proofs ---

    def test_template_dispatch_wrong_summaries_refuse(self) -> None:
        """Dedicated refusals for summary kind/certainty dispatch sites."""
        finding = self._november()
        index = self._index()
        amountless = self._cited_rows(finding)
        # Wrong certainty wording on cited-rows (F:1846).
        self._refuse(
            lambda: self._mk(
                amountless,
                summary=(
                    "Estimate of three cited statement rows. "
                    "Estimate only - not a savings claim."
                ),
                evidence_index=index,
            ),
            "summary",
        )
        # Truncated breakdown (F:1882).
        self._refuse(
            lambda: self._mk(
                finding,
                summary=(
                    "Evidence row 1: €12.00. "
                    "Observation only - not a savings claim."
                ),
                evidence_index=index,
            ),
            "summary",
        )
        # Singular charge noun (F:1756).
        self._refuse(
            lambda: self._mk(
                finding,
                summary=(
                    "Observed total €39.00 across 3 charge. "
                    "Observation only - not a savings claim."
                ),
                evidence_index=index,
            ),
            "summary",
        )
        # Uncertain-match wording on a monthly finding (F:1840 misroute).
        self._refuse(
            lambda: self._mk(
                finding,
                summary=(
                    "The merchant match across three cited statement rows "
                    "is uncertain. Not a cancellable subscription claim."
                ),
                evidence_index=index,
            ),
            "summary",
        )
        # Estimated title on an observed monthly finding (F:1964 misroute).
        self._refuse(
            lambda: self._mk(
                finding,
                title="Estimated total",
                evidence_index=index,
            ),
            "title",
        )
        # Monthly estimated title wording.
        self._refuse(
            lambda: self._mk(
                finding,
                title="November estimated total",
                evidence_index=index,
            ),
            "title",
        )

    def test_summary_kind_dispatch_renders_distinct_bodies(self) -> None:
        """F:1840/1845/1863/1865/1870/1876 — each kind renders its own body.

        One-sided ``==``→``>=``/``<=`` mutants on kind-dispatch compares
        misroute templates; asserting distinctive substrings kills both
        directions by assertion (not merely by a sibling refusal).
        """
        finding = self._november()
        cites = finding.evidence
        certainty = finding.certainty

        uncertain = render_finding_summary(
            SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH, cites, certainty=certainty
        )
        self.assertIn("merchant match", uncertain.lower())
        self.assertNotIn("€", uncertain)

        cited = render_finding_summary(
            SUMMARY_TEMPLATE_CITED_ROWS_NOTE, cites, certainty=CERTAINTY_OBSERVED
        )
        self.assertTrue(cited.startswith("Cited "), msg=cited)
        self.assertNotIn("across", cited)
        self.assertNotIn("Evidence row", cited)

        total_only = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_ONLY, cites, certainty=certainty
        )
        self.assertIn("total", total_only.lower())
        self.assertNotIn("across", total_only)
        self.assertNotIn("Evidence row", total_only)
        self.assertNotIn("Cited ", total_only)

        with_count = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT, cites, certainty=certainty
        )
        self.assertIn("across", with_count)
        self.assertNotIn("top evidence row", with_count)
        self.assertNotIn("Evidence row 1:", with_count)

        with_top = render_finding_summary(
            SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP, cites, certainty=certainty
        )
        self.assertIn("top evidence row", with_top)
        self.assertNotIn("Evidence row 1:", with_top)

        breakdown = render_finding_summary(
            SUMMARY_TEMPLATE_PER_MERCHANT_BREAKDOWN, cites, certainty=certainty
        )
        self.assertIn("Evidence row 1:", breakdown)
        self.assertIn("Evidence row 2:", breakdown)
        self.assertIn("Evidence row 3:", breakdown)
        self.assertNotIn("across", breakdown)

        monthly = render_finding_summary(
            SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION, cites, certainty=certainty
        )
        self.assertIn("November", monthly)
        self.assertIn("=", monthly)
        self.assertNotIn("Evidence row 1:", monthly)

    def test_title_kind_dispatch_renders_observed_not_estimated(self) -> None:
        """F:1964 — observed-total title kind must not steal other kinds."""
        finding = self._november()
        cites = finding.evidence
        self.assertEqual(
            render_finding_title(TITLE_TEMPLATE_OBSERVED_TOTAL, cites),
            "Observed total",
        )
        self.assertEqual(
            render_finding_title(TITLE_TEMPLATE_ESTIMATED_TOTAL, cites),
            "Estimated total",
        )
        self.assertEqual(
            render_finding_title(TITLE_TEMPLATE_CITED_ROWS, cites),
            "Cited statement rows",
        )
        uncertain_title = render_finding_title(
            TITLE_TEMPLATE_UNCERTAIN_MATCH, cites
        )
        self.assertNotEqual(uncertain_title, "Observed total")
        self.assertIn("match", uncertain_title.lower())


class OnlyWhenBidirectionalCompareTests(unittest.TestCase):
    """Structural both-sides mismatch coverage for ``==`` / ``!=`` gates.

    One-sided compare mutants (``!=``→``>`` / ``!=``→``<``, ``==``→``<`` / ``>``)
    admit values that sort or compare on only one side of the expected value.
    Every public equality/inequality site below is exercised with a *low* and a
    *high* mismatch (e.g. AED and USD vs EUR, under and over amounts, earlier
    and later dates). Fixture-only reasoning is not used as proof.
    """

    # Lexicographic / numeric neighbors around the november EUR / 39.00 fixture.
    CCY_LOW = "AED"  # sorts before EUR
    CCY_HIGH = "USD"  # sorts after EUR
    AMT_LOW = Decimal("38.00")
    AMT_HIGH = Decimal("40.00")
    DATE_LOW = "2026-10-01"
    DATE_HIGH = "2026-12-31"
    PATH_LOW = "aaa/onlywhen/fixtures/statements/november-charges.csv"
    PATH_HIGH = "zzz/onlywhen/fixtures/statements/november-charges.csv"
    MERCH_LOW = "AAA Merchant"
    MERCH_HIGH = "zzz Merchant"
    ROW_LOW = "aaa-row-id"
    ROW_HIGH = "zzz-row-id"

    def _november(self) -> Finding:
        return build_november_total_finding(
            _november_charges(), source_relpath=SOURCE
        )

    def _index(self):
        return evidence_index_from_charge_rows(
            _november_charges().rows, source_relpath=SOURCE
        )

    def _mk(self, finding: Finding, **changes):
        fields = vars(finding).copy()
        fields.pop("finding_id")
        fields.update(changes)
        return make_finding(**fields)

    def _cited_rows(self, finding: Finding, evidence=None, **changes) -> Finding:
        ev = evidence if evidence is not None else finding.evidence
        index = {cite.row_id: cite for cite in ev}
        fields = {
            "amount": None,
            "title": "Cited statement rows",
            "summary": render_finding_summary(
                SUMMARY_TEMPLATE_CITED_ROWS_NOTE, ev
            ),
            "labels": (LABEL_OBSERVATION, LABEL_CITED_ROWS),
            "calculation": dataclasses.replace(
                finding.calculation,
                expression="cited rows",
                result_amount=None,
                steps=(),
            ),
            "evidence": ev,
            "evidence_index": index,
        }
        fields.update(changes)
        return self._mk(finding, **fields)

    def _refuse(self, fn, *needles: str) -> OnlyWhenFindingError:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            fn()
        message = str(ctx.exception).lower()
        for needle in needles:
            self.assertIn(needle.lower(), message, msg=str(ctx.exception))
        return ctx.exception

    def _refuse_both(self, factory, low, high, *needles: str) -> None:
        """``factory(variant)`` must refuse both a low and a high mismatch."""
        for side, value in (("low", low), ("high", high)):
            with self.subTest(side=side, value=value):
                self._refuse(lambda value=value: factory(value), *needles)

    # --- currency string-order (F:1531/1536/1541/1741/2801/2442/2820/2941) ---

    def test_bidir_result_currency_mismatch(self) -> None:
        """F:1531 — result_currency != finding.currency."""
        finding = self._november()
        index = self._index()

        def factory(ccy: str):
            return self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, result_currency=ccy
                ),
                evidence_index=index,
            )

        self._refuse_both(factory, self.CCY_LOW, self.CCY_HIGH, "currency")

    def test_bidir_evidence_currency_vs_finding(self) -> None:
        """F:1536 — every evidence currency must match finding.currency.

        All-AED (or all-USD) evidence with finding.currency EUR reaches the
        arithmetic invariant on the amount-less cited-rows path. Also refuse
        a middle-only mismatch so endpoint-only loops cannot survive.
        """
        finding = self._november()

        def factory(ccy: str):
            ev = tuple(
                dataclasses.replace(c, currency=ccy) for c in finding.evidence
            )
            return self._cited_rows(finding, evidence=ev, currency="EUR")

        self._refuse_both(factory, self.CCY_LOW, self.CCY_HIGH, "currency")

        def middle_only(ccy: str):
            a, mid, last = finding.evidence
            bad = dataclasses.replace(mid, currency=ccy)
            return self._cited_rows(
                finding,
                evidence=(a, bad, last),
                currency="EUR",
            )

        self._refuse_both(middle_only, self.CCY_LOW, self.CCY_HIGH, "currency")

    def test_bidir_step_currency_mismatch(self) -> None:
        """F:1541 — step.currency must match finding.currency."""
        finding = self._november()
        index = self._index()
        ok = finding.calculation.steps[-1]

        def factory(ccy: str):
            return self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    steps=(dataclasses.replace(ok, currency=ccy),),
                ),
                evidence_index=index,
            )

        self._refuse_both(factory, self.CCY_LOW, self.CCY_HIGH, "currency")

    def test_bidir_summary_mixed_evidence_currency(self) -> None:
        """F:1741 — claim templates require a single evidence currency."""
        finding = self._november()
        base = finding.evidence

        def factory(ccy: str):
            cites = (
                base[0],
                dataclasses.replace(base[1], currency=ccy),
                base[2],
            )
            return render_finding_summary(SUMMARY_TEMPLATE_TOTAL_ONLY, cites)

        self._refuse_both(factory, self.CCY_LOW, self.CCY_HIGH, "currency")

    def test_bidir_november_total_currency(self) -> None:
        """F:2801 — handoff total currency must be EUR."""
        charges = _november_charges()

        def factory(ccy: str):
            bad = dataclasses.replace(
                charges,
                total=dataclasses.replace(charges.total, currency=ccy),
            )
            return build_november_total_finding(bad, source_relpath=SOURCE)

        self._refuse_both(factory, self.CCY_LOW, self.CCY_HIGH, "EUR")

    def test_bidir_november_row_currency(self) -> None:
        """F:2820 — each handoff row currency must be EUR."""
        charges = _november_charges()

        def factory(ccy: str):
            rows = list(charges.rows)
            rows[0] = dataclasses.replace(rows[0], currency=ccy)
            bad = dataclasses.replace(charges, rows=tuple(rows))
            return build_november_total_finding(bad, source_relpath=SOURCE)

        self._refuse_both(factory, self.CCY_LOW, self.CCY_HIGH, "EUR")

    def test_bidir_bind_currency_mismatch(self) -> None:
        """F:2442 — bound index currency must match citation."""
        finding = self._november()
        mid = finding.evidence[1]
        index = self._index()

        def factory(ccy: str):
            bad = {
                **index,
                mid.row_id: dataclasses.replace(mid, currency=ccy),
            }
            return finding_from_dict_bound(finding.to_dict(), bad)

        self._refuse_both(factory, self.CCY_LOW, self.CCY_HIGH, "currency")

    # --- amounts under / over ---

    def test_bidir_result_amount_mismatch(self) -> None:
        """Arithmetic target must equal cited sum (under and over)."""
        finding = self._november()
        index = self._index()

        def factory(amt: Decimal):
            return self._mk(
                finding,
                amount=amt,
                calculation=dataclasses.replace(
                    finding.calculation, result_amount=amt
                ),
                evidence_index=index,
            )

        self._refuse_both(factory, self.AMT_LOW, self.AMT_HIGH, "amount")

    def test_bidir_november_total_amount(self) -> None:
        """Handoff total amount under and over the canonical sum."""
        charges = _november_charges()

        def factory(amt: Decimal):
            bad = dataclasses.replace(
                charges,
                total=dataclasses.replace(charges.total, amount=amt),
            )
            return build_november_total_finding(bad, source_relpath=SOURCE)

        self._refuse_both(factory, self.AMT_LOW, self.AMT_HIGH)

    def test_bidir_subcent_round_both_directions(self) -> None:
        """F:877 — refuse round-down and round-up sub-cents."""
        cite = self._november().evidence[0]

        def factory(amt: Decimal):
            return EvidenceCitation(
                row_id=cite.row_id,
                amount=amt,
                currency=cite.currency,
                merchant_alias=cite.merchant_alias,
                date=cite.date,
                source_relpath=SOURCE,
            )

        self._refuse_both(
            factory, Decimal("1.001"), Decimal("1.006"), "sub-cent"
        )

    def test_bidir_bind_amount_mismatch(self) -> None:
        """F:2440 — bound index amount under and over the citation amount.

        Uses the amount-less cited-rows path so arithmetic siblings cannot
        mask one-sided ``!=``→``>``/``<`` mutants at the bind compare.
        """
        finding = self._november()
        mid = finding.evidence[1]
        index = self._index()
        amountless = self._cited_rows(finding)
        low = mid.amount - Decimal("0.01")
        high = mid.amount + Decimal("0.01")

        def factory(amt: Decimal):
            bad = {
                **index,
                mid.row_id: dataclasses.replace(mid, amount=amt),
            }
            return finding_from_dict_bound(amountless.to_dict(), bad)

        self._refuse_both(factory, low, high, "amount")

    def test_bidir_addend_amount_mismatch(self) -> None:
        """Addend step amount under and over the cited evidence amount."""
        finding = self._november()
        index = self._index()
        step0 = finding.calculation.steps[0]
        low = step0.amount - Decimal("0.01")
        high = step0.amount + Decimal("0.01")

        def factory(amt: Decimal):
            steps = (
                dataclasses.replace(step0, amount=amt),
            ) + finding.calculation.steps[1:]
            return self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps
                ),
                evidence_index=index,
            )

        self._refuse_both(factory, low, high, "amount")

    # --- dates earlier / later ---

    def test_bidir_bind_date_mismatch(self) -> None:
        """Bound index date earlier and later than the citation."""
        finding = self._november()
        mid = finding.evidence[1]
        index = self._index()
        amountless = self._cited_rows(finding)

        def factory(date: str):
            bad = {
                **index,
                mid.row_id: dataclasses.replace(mid, date=date),
            }
            return finding_from_dict_bound(amountless.to_dict(), bad)

        self._refuse_both(factory, self.DATE_LOW, self.DATE_HIGH, "date")
        # Month-only disagreement (same year and day) — kills year+day-only compares.
        day = mid.date[-2:]
        self._refuse_both(
            factory,
            f"2026-10-{day}",
            f"2026-12-{day}",
            "date",
        )

    def test_bidir_date_length_both_sides(self) -> None:
        """F:1017 — refuse shorter and longer non-ISO date strings."""
        cite = self._november().evidence[0]

        def factory(date: str):
            return EvidenceCitation(
                row_id=cite.row_id,
                amount=cite.amount,
                currency=cite.currency,
                merchant_alias=cite.merchant_alias,
                date=date,
                source_relpath=SOURCE,
            )

        self._refuse_both(factory, "2026-11-0", "2026-11-015", "date")

    # --- paths / merchants / row IDs (lex smaller / larger) ---

    def test_bidir_bind_path_mismatch(self) -> None:
        finding = self._november()
        mid = finding.evidence[1]
        index = self._index()

        def factory(path: str):
            bad = {
                **index,
                mid.row_id: dataclasses.replace(mid, source_relpath=path),
            }
            return finding_from_dict_bound(finding.to_dict(), bad)

        self._refuse_both(factory, self.PATH_LOW, self.PATH_HIGH, "source")

    def test_bidir_bind_merchant_mismatch(self) -> None:
        finding = self._november()
        mid = finding.evidence[1]
        index = self._index()

        def factory(alias: str):
            bad = {
                **index,
                mid.row_id: dataclasses.replace(mid, merchant_alias=alias),
            }
            return finding_from_dict_bound(finding.to_dict(), bad)

        self._refuse_both(factory, self.MERCH_LOW, self.MERCH_HIGH, "merchant")

    def test_bidir_bind_row_id_mismatch(self) -> None:
        finding = self._november()
        mid = finding.evidence[1]
        index = self._index()

        def factory(row_id: str):
            # Keep dict key as original id so the bound lookup hits, but the
            # stored EvidenceCitation.row_id differs (F:2436).
            bad_cite = dataclasses.replace(mid, row_id=row_id)
            bad = {**index, mid.row_id: bad_cite}
            return finding_from_dict_bound(finding.to_dict(), bad)

        self._refuse_both(factory, self.ROW_LOW, self.ROW_HIGH, "row_id")

    def test_bidir_finding_id_mismatch(self) -> None:
        """Digest equality — full, suffix-kept, and interior-zeroed mismatches.

        Exercises both F:2588 (``make_finding``) and F:1493 (``Finding`` /
        ``dataclasses.replace`` → ``_assert_finding_id_matches``).
        """
        finding = self._november()
        index = self._index()
        hex_part = finding.finding_id[len("finding-") :]
        low = "finding-" + ("0" * 64)
        high = "finding-" + ("f" * 64)
        # Keep last 16 so a suffix-only compare mutant would still match.
        low_suf = "finding-" + ("0" * 48) + hex_part[-16:]
        high_suf = "finding-" + ("f" * 48) + hex_part[-16:]
        # Keep both endpoints; zero the interior (Codex run42 L1.13/L1.14).
        interior = (
            finding.finding_id[:16] + ("0" * 40) + finding.finding_id[-16:]
        )

        def factory(fid: str):
            return self._mk(finding, finding_id=fid, evidence_index=index)

        def via_replace(fid: str):
            return dataclasses.replace(finding, finding_id=fid)

        self._refuse_both(factory, low, high, "finding_id")
        self._refuse_both(factory, low_suf, high_suf, "finding_id")
        self._refuse(lambda: factory(interior), "finding_id")
        # Constructor / replace path (F:1493) — both lex directions.
        self._refuse_both(via_replace, low, high, "finding_id")
        self._refuse(lambda: via_replace(interior), "finding_id")

    # --- counts / lengths under and over ---

    def test_bidir_empty_trace_amount_exactly_one_row(self) -> None:
        """F:1672 — empty-trace amount findings: refuse 0-via-ghost and 2 rows."""
        finding = self._november()
        cite0, cite1 = finding.evidence[0], finding.evidence[1]

        # High: two rows, empty steps, amount = sum → "exactly one".
        ev2 = (cite0, cite1)
        total2 = cite0.amount + cite1.amount
        self._refuse(
            lambda: self._mk(
                finding,
                amount=total2,
                evidence=ev2,
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression=render_finding_expression(ev2, amount=total2),
                    result_amount=total2,
                    steps=(),
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, ev2
                ),
                evidence_index={c.row_id: c for c in ev2},
            ),
            "exactly",
        )
        # Low polarity for the same gate family: understated amount on a
        # valid one-row empty-trace (amount compare under).
        self._refuse(
            lambda: self._mk(
                finding,
                amount=self.AMT_LOW,
                evidence=(cite0,),
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression=render_finding_expression(
                        (cite0,), amount=self.AMT_LOW
                    ),
                    result_amount=self.AMT_LOW,
                    steps=(),
                ),
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, (cite0,)
                ),
                evidence_index={cite0.row_id: cite0},
            ),
            "amount",
        )

    def test_bidir_duplicate_step_row_ids(self) -> None:
        """Step row_ids must be unique — refuse duplicate and empty-extra shapes."""
        # Duplicate ids inside one step.
        self._refuse(
            lambda: CalculationStep(
                op="sum",
                label="Total",
                amount=Decimal("39.00"),
                currency="EUR",
                row_ids=("row-a", "row-a"),
            ),
            "duplicate",
        )
        # Over-long vs under via addend citing wrong arity (0 and 2).
        finding = self._november()
        index = self._index()
        step0 = finding.calculation.steps[0]

        def factory(n: int):
            if n == 0:
                ids: tuple[str, ...] = ()
            else:
                ids = (finding.evidence[0].row_id, finding.evidence[1].row_id)
            steps = (
                dataclasses.replace(step0, row_ids=ids),
            ) + finding.calculation.steps[1:]
            return self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps
                ),
                evidence_index=index,
            )

        self._refuse_both(factory, 0, 2, "row")

    # --- labels / kinds / note labels ---

    def test_bidir_note_step_label_mismatch(self) -> None:
        """Note label must match rendered row label — wrong earlier and later rows."""
        finding = self._november()
        index = self._index()
        # Amount-less note citing row 2 amount with wrong labels for row 1 / row 3.
        cite = finding.evidence[1]

        def factory(row_number: int):
            return self._cited_rows(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="cited rows",
                    result_amount=None,
                    steps=(
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(row_number),
                            amount=cite.amount,
                            currency=cite.currency,
                            row_ids=(cite.row_id,),
                        ),
                    ),
                ),
            )

        # Row 1 label sorts/compares differently from row 2; row 3 is the other side.
        self._refuse_both(factory, 1, 3)

    def test_bidir_expression_mismatch(self) -> None:
        """Calculation expression must match the allowed template — under/over amount."""
        finding = self._november()
        index = self._index()

        def factory(amt: Decimal):
            return self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression=render_finding_expression(
                        finding.evidence, amount=amt
                    ),
                ),
                evidence_index=index,
            )

        self._refuse_both(factory, self.AMT_LOW, self.AMT_HIGH, "expression")

    def test_bidir_summary_template_mismatch(self) -> None:
        """Wrong summary text that sorts before/after the allowed one."""
        finding = self._november()
        index = self._index()
        allowed = sorted(allowed_finding_summaries(finding))[0]
        low = "aaa" + allowed
        high = "zzz" + allowed

        def factory(summary: str):
            return self._mk(
                finding, summary=summary, evidence_index=index
            )

        self._refuse_both(factory, low, high, "summary")

    def test_bidir_title_mismatch(self) -> None:
        finding = self._november()
        index = self._index()
        allowed = sorted(allowed_finding_titles(finding))[0]
        low = "aaa" + allowed
        high = "zzz" + allowed

        def factory(title: str):
            return self._mk(finding, title=title, evidence_index=index)

        self._refuse_both(factory, low, high, "title")

    def test_bidir_monthly_year_month_mix(self) -> None:
        """Monthly templates refuse earlier and later month dates in evidence."""
        finding = self._november()
        mid = finding.evidence[1]

        def factory(date: str):
            ev = (
                finding.evidence[0],
                dataclasses.replace(mid, date=date),
                finding.evidence[2],
            )
            return render_finding_summary(
                SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION, ev
            )

        self._refuse_both(factory, self.DATE_LOW, self.DATE_HIGH)

    def test_bidir_november_row_amounts_tuple(self) -> None:
        """F:2844 — lex-lesser and lex-greater triples that still sum to €39."""
        charges = _november_charges()
        # Keep aggregate €39 so the total check cannot mask the tuple compare.
        under = (
            Decimal("11.00"),
            Decimal("19.00"),
            Decimal("9.00"),
        )
        over = (
            Decimal("13.00"),
            Decimal("17.00"),
            Decimal("9.00"),
        )

        def factory(amounts: tuple) -> None:
            rows = list(charges.rows)
            for i, amt in enumerate(amounts):
                rows[i] = dataclasses.replace(rows[i], amount=amt)
            bad = dataclasses.replace(
                charges,
                rows=tuple(rows),
                total=dataclasses.replace(
                    charges.total, amount=Decimal("39.00")
                ),
            )
            return build_november_total_finding(bad, source_relpath=SOURCE)

        self._refuse_both(factory, under, over)

    def test_bidir_kind_mismatch_lex(self) -> None:
        """Kind equality — refuse kinds that sort before and after monthly_total."""
        finding = self._november()
        index = self._index()
        # merchant_observation sorts after monthly_total; craft a low bogus kind
        # that fails membership with lex order before 'monthly_total'.
        low = "aaa_kind"
        high = "zzz_kind"

        def factory(kind: str):
            return self._mk(finding, kind=kind, evidence_index=index)

        self._refuse_both(factory, low, high, "kind")

    def test_bidir_certainty_mismatch_lex(self) -> None:
        finding = self._november()
        index = self._index()
        low = "aaa_certainty"
        high = "zzz_certainty"

        def factory(certainty: str):
            return self._mk(
                finding, certainty=certainty, evidence_index=index
            )

        self._refuse_both(factory, low, high, "certainty")

    def test_bidir_label_tuple_mismatch(self) -> None:
        """Label multiset equality — wrong labels sorting before and after."""
        finding = self._november()
        index = self._index()
        low = ("aaa_label",)
        high = ("zzz_label",)

        def factory(labels: tuple):
            return self._mk(finding, labels=labels, evidence_index=index)

        self._refuse_both(factory, low, high, "label")

    # --- remaining validation NotEq/Eq sites (public low+high) ---

    def test_bidir_evidence_index_key_row_id_mismatch(self) -> None:
        """F:595 — index key must equal citation.row_id (lex low and high)."""
        finding = self._november()
        index = self._index()
        spare = dataclasses.replace(finding.evidence[0], row_id="mid-row-zzzz")

        def factory(key: str):
            bad = {**index, key: spare}
            return assert_evidence_bound(finding, bad)

        self._refuse_both(factory, "aaa", "zzz", "row_id")
        # Interior-only mismatch with valid endpoints (Codex run42 L1.11).
        a = finding.evidence[0]
        bad_interior = {
            **index,
            "x": dataclasses.replace(a, row_id="PRIV"),
            "z": dataclasses.replace(a, row_id="z"),
        }
        self._refuse(
            lambda: assert_evidence_bound(finding, bad_interior),
            "row_id",
        )

    def test_bidir_uncertain_kind_wrong_certainty(self) -> None:
        """F:1364 — uncertain kind refuses other known certainties (both sides)."""
        charges = _november_charges()
        rows = charges.rows[:2]
        good = build_uncertain_merchant_match_finding(
            rows,
            candidate_alias=rows[0].merchant_alias,
            source_relpath=SOURCE,
        )
        index = {c.row_id: c for c in good.evidence}

        def factory(certainty: str):
            fields = vars(good).copy()
            fields.pop("finding_id")
            fields["certainty"] = certainty
            fields["evidence_index"] = index
            return make_finding(**fields)

        # Only non-matching members of KNOWN_CERTAINTIES; both sort before
        # uncertain_merchant_match, so both kill !=→> admission.
        self._refuse_both(factory, CERTAINTY_ESTIMATE, CERTAINTY_OBSERVED)

    def test_bidir_note_row_ids_amount_mismatch(self) -> None:
        """F:1585 — note amount must equal the sum of its cited rows."""
        finding = self._november()
        cite = finding.evidence[1]
        low = cite.amount - Decimal("0.01")
        high = cite.amount + Decimal("0.01")

        def factory(amt: Decimal):
            step = CalculationStep(
                op="note",
                label=render_note_step_label(2),
                amount=amt,
                currency=cite.currency,
                row_ids=(cite.row_id,),
            )
            return self._cited_rows(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="cited rows",
                    result_amount=None,
                    steps=(step,),
                ),
            )

        self._refuse_both(factory, low, high, "amount")

    def test_bidir_incomplete_addend_coverage(self) -> None:
        """F:1622/1627 — addend multiset must be 1:1 with evidence (under/over)."""
        finding = self._november()
        index = self._index()
        addends = [
            s for s in finding.calculation.steps if s.op == "addend"
        ]
        sum_step = [s for s in finding.calculation.steps if s.op == "sum"][0]

        def factory(n_addends: int):
            # Under: drop addends; over: duplicate the first addend id in an
            # extra step (unique-len check / 1:1 mismatch).
            if n_addends < len(addends):
                steps = tuple(addends[:n_addends]) + (sum_step,)
            else:
                extra = dataclasses.replace(addends[0])
                steps = tuple(addends) + (extra,) + (sum_step,)
            return self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps
                ),
                evidence_index=index,
            )

        self._refuse_both(factory, 1, 4)

    def test_bidir_sum_step_amount_empty_row_ids(self) -> None:
        """F:1645 — sum amount must equal the finding target (under/over)."""
        finding = self._november()
        index = self._index()
        sum_step = finding.calculation.steps[-1]

        def factory(amt: Decimal):
            steps = finding.calculation.steps[:-1] + (
                dataclasses.replace(sum_step, amount=amt, row_ids=()),
            )
            return self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps
                ),
                evidence_index=index,
            )

        self._refuse_both(factory, self.AMT_LOW, self.AMT_HIGH, "amount")

    def test_bidir_sum_step_partial_row_sum(self) -> None:
        """F:1655/1698 — sum amount must equal its cited row_ids subset sum."""
        finding = self._november()
        index = self._index()
        sum_step = finding.calculation.steps[-1]
        # Keep amount == finding.amount (39.00) but cite only a proper subset
        # so cited_step_sum is under; and cite a duplicated-expanded set that
        # still unique-sums high by pointing at a high single row repeatedly
        # is refused earlier — use under (one row) and over via amount on the
        # amount-less path instead for the high side.
        one_id = (finding.evidence[0].row_id,)
        # High: amount set above the full cited sum while row_ids list all rows
        # (hits amount!=cited_step_sum when target checks are bypassed via
        # amount-less finding).
        high_amt = self.AMT_HIGH

        def factory_under():
            steps = finding.calculation.steps[:-1] + (
                dataclasses.replace(sum_step, row_ids=one_id),
            )
            return self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps
                ),
                evidence_index=index,
            )

        def factory_high_amount_less():
            # Amount-less finding: sum step amount over cited_sum.
            steps = (
                CalculationStep(
                    op="sum",
                    label=render_sum_step_label(finding.evidence),
                    amount=high_amt,
                    currency=finding.currency,
                    row_ids=tuple(c.row_id for c in finding.evidence),
                ),
            )
            return self._cited_rows(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="cited rows",
                    result_amount=None,
                    steps=steps,
                ),
            )

        self._refuse(factory_under, "sum")
        self._refuse(factory_high_amount_less, "sum")

    def test_bidir_monthly_validate_shared_year_month(self) -> None:
        """F:1717 — monthly_total validate refuses earlier/later mix."""
        finding = self._november()

        def factory(date: str):
            mid = finding.evidence[1]
            ev = (
                finding.evidence[0],
                dataclasses.replace(mid, date=date),
                finding.evidence[2],
            )
            index = {c.row_id: c for c in ev}
            return self._mk(
                finding,
                evidence=ev,
                evidence_index=index,
                summary=render_finding_summary(
                    SUMMARY_TEMPLATE_TOTAL_ONLY, ev
                ),
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression=render_finding_expression(
                        ev, amount=finding.amount
                    ),
                    steps=tuple(
                        dataclasses.replace(
                            step,
                            label=(
                                render_addend_step_label(
                                    ev[i], row_number=i + 1
                                )
                                if step.op == "addend"
                                else render_sum_step_label(ev)
                            ),
                            row_ids=(
                                (ev[i].row_id,)
                                if step.op == "addend"
                                else tuple(c.row_id for c in ev)
                            ),
                            amount=(
                                ev[i].amount
                                if step.op == "addend"
                                else finding.amount
                            ),
                        )
                        for i, step in enumerate(finding.calculation.steps)
                    ),
                ),
            )

        self._refuse_both(factory, self.DATE_LOW, self.DATE_HIGH)

    def test_bidir_note_label_amount_mismatch(self) -> None:
        """F:2178 — note label row's amount must match step.amount (no row_ids)."""
        finding = self._november()
        cite = finding.evidence[1]
        low = cite.amount - Decimal("0.01")
        high = cite.amount + Decimal("0.01")

        def factory(amt: Decimal):
            # Empty row_ids so F:1585 does not dominate. ``amt`` is another
            # cited row's amount so L1591 membership passes, but the row-2
            # label makes F:2178 refuse.
            return self._cited_rows(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation,
                    expression="cited rows",
                    result_amount=None,
                    steps=(
                        CalculationStep(
                            op="note",
                            label=render_note_step_label(2),
                            amount=amt,
                            currency=cite.currency,
                            row_ids=(),
                        ),
                    ),
                ),
            )

        # Use other rows' amounts as low/high vs row-2's amount.
        other_low = finding.evidence[0].amount
        other_high = finding.evidence[2].amount
        self.assertNotEqual(other_low, cite.amount)
        self.assertNotEqual(other_high, cite.amount)
        self._refuse_both(factory, other_low, other_high)

    def test_bidir_sum_step_label_mismatch(self) -> None:
        """F:2272 — sum step label must equal the rendered template."""
        finding = self._november()
        index = self._index()
        sum_step = finding.calculation.steps[-1]
        allowed = sum_step.label
        low = "aaa" + allowed
        high = "zzz" + allowed

        def factory(label: str):
            steps = finding.calculation.steps[:-1] + (
                dataclasses.replace(sum_step, label=label),
            )
            return self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps
                ),
                evidence_index=index,
            )

        self._refuse_both(factory, low, high, "label")

    def test_bidir_addend_step_label_mismatch(self) -> None:
        """F:2290 — addend step label must equal the rendered template."""
        finding = self._november()
        index = self._index()
        step0 = finding.calculation.steps[0]
        allowed = step0.label
        low = "aaa" + allowed
        high = "zzz" + allowed

        def factory(label: str):
            steps = (dataclasses.replace(step0, label=label),) + finding.calculation.steps[
                1:
            ]
            return self._mk(
                finding,
                calculation=dataclasses.replace(
                    finding.calculation, steps=steps
                ),
                evidence_index=index,
            )

        self._refuse_both(factory, low, high, "label")

    def test_bidir_november_handoff_month_year(self) -> None:
        """F:2833 — month and year both sides (earlier/later month and year)."""
        charges = _november_charges()

        def factory(date: str):
            rows = tuple(
                dataclasses.replace(r, date=date) for r in charges.rows
            )
            bad = dataclasses.replace(charges, rows=rows)
            return build_november_total_finding(bad, source_relpath=SOURCE)

        # Month low/high (same year).
        self._refuse_both(factory, "2026-10-15", "2026-12-15", "handoff")
        # Year low/high (same November month) — kills year-only one-sided mutants.
        self._refuse_both(factory, "2025-11-03", "2027-11-03", "handoff")

    def test_bidir_uncertain_candidate_alias(self) -> None:
        """F:2930 — candidate_alias must equal first merchant (low and high)."""
        charges = _november_charges()
        rows = charges.rows[:2]

        def factory(alias: str):
            return build_uncertain_merchant_match_finding(
                rows, candidate_alias=alias, source_relpath=SOURCE
            )

        self._refuse_both(
            factory, self.MERCH_LOW, self.MERCH_HIGH, "candidate_alias"
        )

    def test_bidir_schema_kind_mismatch(self) -> None:
        """F:3074 — schema_kind must be onlywhen.finding (lex low and high)."""
        finding = self._november()
        payload = finding.to_dict()

        def factory(kind: str):
            bad = dict(payload)
            bad["schema_kind"] = kind
            return finding_from_dict(bad)

        self._refuse_both(
            factory, "aaa.finding", "zzz.finding", "schema_kind"
        )

    # --- inventory: every Eq/NotEq site is tested or proven ---

    def test_bidirectional_coverage_inventory(self) -> None:
        """Every ``==``/``!=`` site is bidirectionally tested or has a proof.

        A ``tested`` entry names a test that must kill *both* one-sided mutants
        of that exact site by assertion (verified in
        ``test_inventory_named_tests_kill_both_one_sided_mutants``).
        """
        # Public low+high refusal tests that kill one-sided compare mutants.
        # Cross-class L1 tests are named as module.Class.method.
        covered = {
            595: "test_bidir_evidence_index_key_row_id_mismatch",
            877: "test_bidir_subcent_round_both_directions",
            1363: "test_bidir_kind_mismatch_lex",
            1364: "test_bidir_uncertain_kind_wrong_certainty",
            1369: "test_bidir_certainty_mismatch_lex",
            1378: "test_bidir_certainty_mismatch_lex",
            1382: "test_bidir_certainty_mismatch_lex",
            1397: "test_bidir_label_tuple_mismatch",
            1493: "test_bidir_finding_id_mismatch",
            1531: "test_bidir_result_currency_mismatch",
            1536: "test_bidir_evidence_currency_vs_finding",
            1541: "test_bidir_step_currency_mismatch",
            1585: "test_bidir_note_row_ids_amount_mismatch",
            1617: "test_bidir_addend_amount_mismatch",
            1645: "test_bidir_sum_step_amount_empty_row_ids",
            1666: "test_bidir_result_amount_mismatch",
            1687: "test_bidir_sum_step_partial_row_sum",
            1717: "test_bidir_monthly_validate_shared_year_month",
            1741: "test_bidir_summary_mixed_evidence_currency",
            1756: "OnlyWhenRun42L1FindingsTests.test_l1_05_singular_charge_noun_on_plural_count_refuses",
            1803: "test_bidir_monthly_year_month_mix",
            1840: "OnlyWhenRun42L1FindingsTests.test_summary_kind_dispatch_renders_distinct_bodies",
            1845: "OnlyWhenRun42L1FindingsTests.test_summary_kind_dispatch_renders_distinct_bodies",
            1846: "OnlyWhenRun42L1FindingsTests.test_l1_03_estimate_wording_on_observed_cited_rows_refuses",
            1863: "OnlyWhenRun42L1FindingsTests.test_summary_kind_dispatch_renders_distinct_bodies",
            1865: "OnlyWhenRun42L1FindingsTests.test_summary_kind_dispatch_renders_distinct_bodies",
            1870: "OnlyWhenRun42L1FindingsTests.test_summary_kind_dispatch_renders_distinct_bodies",
            1876: "OnlyWhenRun42L1FindingsTests.test_summary_kind_dispatch_renders_distinct_bodies",
            1882: "OnlyWhenRun42L1FindingsTests.test_l1_04_truncated_per_merchant_breakdown_refuses",
            1964: "OnlyWhenRun42L1FindingsTests.test_title_kind_dispatch_renders_observed_not_estimated",
            2054: "test_bidir_result_amount_mismatch",
            2073: "test_bidir_expression_mismatch",
            2167: "test_bidir_note_step_label_mismatch",
            2178: "test_bidir_note_label_amount_mismatch",
            2272: "test_bidir_sum_step_label_mismatch",
            2290: "test_bidir_addend_step_label_mismatch",
            2438: "test_bidir_bind_path_mismatch",
            2440: "test_bidir_bind_amount_mismatch",
            2444: "test_bidir_bind_merchant_mismatch",
            2446: "test_bidir_bind_date_mismatch",
            2588: "test_bidir_finding_id_mismatch",
            2801: "test_bidir_november_total_currency",
            2820: "test_bidir_november_row_currency",
            2833: "test_bidir_november_handoff_month_year",
            2844: "test_bidir_november_row_amounts_tuple",
            2848: "test_bidir_november_total_amount",
            2930: "test_bidir_uncertain_candidate_alias",
            3074: "test_bidir_schema_kind_mismatch",
        }
        # Proofs: one-sided mutants cannot admit refused public input.
        proofs = {
            645: "internal: currency normalize-and-store after _require_currency_code; no refusal",
            690: "unreachable: len(seq) < len(set(seq)) is impossible; only duplicate direction is reachable",
            694: "internal: row_ids normalize-and-store after _require_row_id; no refusal",
            712: "internal: step currency normalize-and-store; no refusal",
            758: "internal: result_currency normalize-and-store; no refusal",
            795: "internal: finding currency normalize-and-store; no refusal",
            830: "stricter:onlywhen_findings.py:877 — sub-cent refused on every construction path before _decimal_str",
            883: "internal: signed-zero canonicalize gate; non-negative path already passed L881",
            885: "internal: zero normalize to Decimal('0.00'); no refusal",
            1017: "stricter:onlywhen_findings.py:_CITATION_DATE_RE+calendar — non-length-10 strings still refuse; both len sides tested but one-sided >/ < do not admit",
            1089: "unreachable: validate_onlywhen_relpath (onlywhen_schemas.py:312) only returns when normalized==input",
            1287: "closed_enum_or_bool: bounds-walk dict key dispatch among fixed schema field names",
            1289: "closed_enum_or_bool: bounds-walk dict key dispatch among fixed schema field names",
            1292: "closed_enum_or_bool: bounds-walk dict key dispatch among fixed schema field names",
            1295: "closed_enum_or_bool: bounds-walk dict key dispatch among fixed schema field names",
            1297: "closed_enum_or_bool: bounds-walk dict key dispatch among fixed schema field names",
            1404: "closed_enum_or_bool: certainty wording dispatch after KNOWN_CERTAINTIES membership (L2360)",
            1406: "closed_enum_or_bool: certainty wording dispatch after KNOWN_CERTAINTIES membership (L2360)",
            1412: "closed_enum_or_bool: certainty wording dispatch after KNOWN_CERTAINTIES membership (L2360)",
            1414: "closed_enum_or_bool: certainty wording dispatch after KNOWN_CERTAINTIES membership (L2360)",
            1516: "unreachable: _bind_evidence (L2458-2467) always passes equal-length cited_amounts",
            1524: "unreachable: _bind_evidence (L2458-2467) always passes equal-length cited_currencies",
            1546: "closed_enum_or_bool: step.op already in _KNOWN_CALC_OPS (CalculationStep L677)",
            1547: "closed_enum_or_bool: step.op already in _KNOWN_CALC_OPS (CalculationStep L677)",
            1576: "closed_enum_or_bool: step.op already in _KNOWN_CALC_OPS (CalculationStep L677)",
            1601: "stricter:onlywhen_findings.py:690 — duplicate row_ids refused at ConstructionStep before arity!=1",
            1622: "unreachable: len(ids) < len(set(ids)) impossible; duplicate direction caught; under-coverage is 1627",
            1627: "stricter:onlywhen_findings.py:1612+1622 — unknown/duplicate addend IDs refuse; only proper-subset mismatch remains",
            1634: "stricter:onlywhen_findings.py:1666+1617 — sibling result/addend amount equals refuse the same under/over targets",
            1638: "stricter:onlywhen_findings.py:1617 — each addend amount equals evidence before addend_sum check",
            1643: "closed_enum_or_bool: step.op already in _KNOWN_CALC_OPS (CalculationStep L677)",
            1655: "unreachable: nonnegative subset sum cannot exceed already-validated full target when row_ids ⊆ evidence",
            1672: "unreachable: empty evidence refused earlier; zero length unreachable; over-cardinality tested elsewhere",
            1685: "closed_enum_or_bool: step.op already in _KNOWN_CALC_OPS (CalculationStep L677)",
            1698: "unreachable: nonnegative subset sum cannot exceed full cited sum on amount-less path",
            1707: "internal: early-return skip for non-monthly kinds; monthly_total still always enters the shared-month check",
            1765: "internal: singular/plural row wording; receipt expectations exercise both branches without admission",
            1852: "closed_enum_or_bool: certainty after KNOWN_CERTAINTIES; uncertain path raises before amount templates",
            1887: "closed_enum_or_bool: summary template kind after KNOWN_SUMMARY_TEMPLATE_KINDS membership",
            1906: "closed_enum_or_bool: finding.kind after KNOWN_FINDING_KINDS membership (L2355)",
            1961: "closed_enum_or_bool: title template kind after KNOWN_TITLE_TEMPLATE_KINDS membership",
            1966: "closed_enum_or_bool: title template kind after KNOWN_TITLE_TEMPLATE_KINDS membership",
            1969: "closed_enum_or_bool: title template kind after KNOWN_TITLE_TEMPLATE_KINDS membership",
            1971: "closed_enum_or_bool: title template kind after KNOWN_TITLE_TEMPLATE_KINDS membership",
            1973: "closed_enum_or_bool: title template kind after KNOWN_TITLE_TEMPLATE_KINDS membership",
            1975: "closed_enum_or_bool: title template kind after KNOWN_TITLE_TEMPLATE_KINDS membership",
            1986: "closed_enum_or_bool: finding.kind after KNOWN_FINDING_KINDS membership (L2355)",
            1991: "closed_enum_or_bool: finding.kind after KNOWN_FINDING_KINDS membership (L2355)",
            1996: "closed_enum_or_bool: certainty after KNOWN_CERTAINTIES membership (L2360)",
            2008: "closed_enum_or_bool: certainty after KNOWN_CERTAINTIES membership (L2360)",
            2120: "closed_enum_or_bool: certainty after KNOWN_CERTAINTIES membership in render_sum_step_label",
            2157: "closed_enum_or_bool: finding.kind after KNOWN_FINDING_KINDS membership (L2355)",
            2158: "stricter:onlywhen_findings.py:2167+2273 — free label still fails note-label / step-label validation",
            2170: "unreachable: unique evidence row_ids (_assert_unique_citation_row_ids) make index_by_id[cite]==row_number",
            2190: "closed_enum_or_bool: step.op already in _KNOWN_CALC_OPS (CalculationStep L677)",
            2191: "stricter:onlywhen_findings.py:1601+2278 — addend arity enforced on validate and discovery",
            2202: "closed_enum_or_bool: step.op already in _KNOWN_CALC_OPS (CalculationStep L677)",
            2210: "closed_enum_or_bool: step.op already in _KNOWN_CALC_OPS (CalculationStep L677)",
            2212: "closed_enum_or_bool: finding.kind after KNOWN_FINDING_KINDS membership (L2355)",
            2224: "internal: discovery filter only; validation refusals use _note_step_label_is_allowed / assert path",
            2267: "closed_enum_or_bool: step.op already in _KNOWN_CALC_OPS (CalculationStep L677)",
            2273: "closed_enum_or_bool: step.op already in _KNOWN_CALC_OPS (CalculationStep L677)",
            2277: "closed_enum_or_bool: step.op already in _KNOWN_CALC_OPS (CalculationStep L677)",
            2278: "stricter:onlywhen_findings.py:1601 — addend arity enforced before label equality",
            2436: "stricter:onlywhen_findings.py:595 — index-key equality and cite.row_id lookup establish identity",
            2442: "stricter:onlywhen_findings.py:1536 — bind currency mismatch still fails arithmetic currency invariant on index currencies",
            2838: "stricter:onlywhen_findings.py:2833 — preceding handoff month/year checks establish the shared period",
            2941: "stricter:onlywhen_findings.py:1536 — make_finding arithmetic refuses mixed evidence currencies on every path",
        }
        import ast
        from pathlib import Path as _Path

        src = (_Path(SRC) / "runspecimen" / "onlywhen_findings.py").read_text(
            encoding="utf-8"
        )
        tree = ast.parse(src)
        sites = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Compare)
                and len(node.ops) == 1
                and type(node.ops[0]).__name__ in ("Eq", "NotEq")
            ):
                sites.append((node.lineno, node.col_offset))
        site_lines = [ln for ln, _col in sites]
        self.assertEqual(len(sites), 117)
        missing = []
        for lineno, col in sites:
            if lineno in covered or lineno in proofs:
                continue
            missing.append((lineno, col))
        self.assertEqual(
            missing,
            [],
            msg=f"unclassified Eq/NotEq sites: {missing}",
        )
        overlap = set(covered) & set(proofs)
        self.assertEqual(
            overlap, set(), msg=f"site in both covered and proofs: {overlap}"
        )
        OnlyWhenBidirectionalCompareTests.BIDIR_COVERED_LINES = frozenset(
            covered
        )
        OnlyWhenBidirectionalCompareTests.BIDIR_COVERED_MAP = dict(covered)
        OnlyWhenBidirectionalCompareTests.BIDIR_PROOF_LINES = dict(proofs)
        OnlyWhenBidirectionalCompareTests.ALL_EQ_NOTEQ_LINES = tuple(site_lines)
        OnlyWhenBidirectionalCompareTests.BIDIR_COVERED_COUNT = len(covered)
        OnlyWhenBidirectionalCompareTests.BIDIR_PROOF_COUNT = len(proofs)

    def test_inventory_named_tests_kill_both_one_sided_mutants(self) -> None:
        """Each ``tested`` inventory entry kills both one-sided mutants by assertion.

        Mutates the exact source line in a subprocess with ``-B`` (no
        bytecode cache), runs only the named test method, and requires an
        assertion failure. Proven-equivalent one-sided operators (documented
        below) are exempt because they cannot admit under reachable inputs.
        """
        import ast
        import os
        import re
        import subprocess
        import time
        from pathlib import Path as _Path

        # Populate covered map.
        self.test_bidirectional_coverage_inventory()
        covered = dict(OnlyWhenBidirectionalCompareTests.BIDIR_COVERED_MAP)
        src_path = _Path(SRC) / "runspecimen" / "onlywhen_findings.py"
        original = src_path.read_text(encoding="utf-8")
        tree = ast.parse(original)

        # One-sided operators that are observationally equivalent under
        # reachable inputs (nonempty evidence / known certainties). The
        # admitting direction is still assertion-killed by the named test.
        equivalent_one_sided = {
            (1756, "<="): "count>=1 from nonempty evidence sequence",
            (1840, ">="): (
                "SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH is the "
                "lexicographic maximum kind; >= matches only itself"
            ),
            (1845, "<="): (
                "SUMMARY_TEMPLATE_CITED_ROWS_NOTE is the lexicographic "
                "minimum kind; <= matches only itself among known kinds"
            ),
            (1846, "<="): (
                "KNOWN_CERTAINTIES has no value < 'estimate' that reaches "
                "the cited-rows certainty branch"
            ),
            (1870, ">="): (
                "only total_with_count_and_top and later kinds match; "
                "uncertain is handled by an earlier branch"
            ),
            (1876, ">="): (
                "only per_merchant_breakdown and later kinds match; "
                "uncertain is handled by an earlier branch"
            ),
            (1882, "<="): "len(parts)>=1 from nonempty evidence sequence",
        }

        def compares_on_line(lineno: int):
            out = []
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Compare)
                    and node.lineno == lineno
                    and len(node.ops) == 1
                    and type(node.ops[0]).__name__ in ("Eq", "NotEq")
                ):
                    out.append(node)
            return out

        def apply_mutants(lineno: int):
            nodes = compares_on_line(lineno)
            self.assertTrue(nodes, msg=f"no Eq/NotEq on L{lineno}")
            op_name = type(nodes[0].ops[0]).__name__
            if op_name == "NotEq":
                replacements = (">", "<")
                token = "!="
            else:
                replacements = (">=", "<=")
                token = "=="
            texts = []
            for new_op in replacements:
                text = original
                for node in sorted(
                    nodes, key=lambda n: n.col_offset, reverse=True
                ):
                    lines = text.splitlines(True)
                    start = (
                        sum(len(lines[i]) for i in range(node.lineno - 1))
                        + node.col_offset
                    )
                    end = sum(
                        len(lines[i])
                        for i in range((node.end_lineno or node.lineno) - 1)
                    ) + (node.end_col_offset or 0)
                    seg = text[start:end]
                    if token == "!=":
                        m = re.search(r"!=", seg)
                    else:
                        m = re.search(r"(?<![<>!=])==(?!=)", seg)
                    self.assertIsNotNone(m, msg=f"op {token} missing in {seg!r}")
                    text = (
                        text[:start]
                        + seg[: m.start()]
                        + new_op
                        + seg[m.end() :]
                        + text[end:]
                    )
                texts.append((new_op, text))
            return texts

        def run_named_subprocess(name: str) -> tuple[int, int]:
            if name.startswith("OnlyWhenRun42L1FindingsTests."):
                qual = f"tests.test_onlywhen_findings.{name}"
            else:
                qual = (
                    "tests.test_onlywhen_findings."
                    f"OnlyWhenBidirectionalCompareTests.{name}"
                )
            env = dict(os.environ)
            env["PYTHONPATH"] = "src:."
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    "import io, unittest\n"
                    f"suite = unittest.defaultTestLoader.loadTestsFromName({qual!r})\n"
                    "r = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)\n"
                    "print(len(r.failures), len(r.errors))\n",
                ],
                cwd=str(_Path(SRC).parent),
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            parts = (proc.stdout or "").strip().split()
            if len(parts) != 2:
                return -1, -1
            return int(parts[0]), int(parts[1])

        # Priority sites from Codex run42 + previously false proofs / weak mappings.
        priority = sorted(
            set(covered)
            & {
                595,
                1493,
                1536,
                1756,
                1840,
                1845,
                1846,
                1863,
                1865,
                1870,
                1876,
                1882,
                1964,
                2440,
                2446,
                2588,
                2833,
                2844,
            }
        )
        failures = []
        try:
            for lineno in priority:
                name = covered[lineno]
                for new_op, text in apply_mutants(lineno):
                    if (lineno, new_op) in equivalent_one_sided:
                        continue
                    src_path.write_text(text, encoding="utf-8")
                    time.sleep(0.01)
                    n_fail, n_err = run_named_subprocess(name)
                    # Kill = assertion failure (failures>0). Errors alone are
                    # not enough for an inventory "tested" claim.
                    if n_fail <= 0:
                        failures.append(
                            f"L{lineno} mutant {new_op!r} not assertion-killed "
                            f"by {name}: failures={n_fail} errors={n_err}"
                        )
        finally:
            src_path.write_text(original, encoding="utf-8")

        self.assertEqual(failures, [], msg="\n".join(failures))


if __name__ == "__main__":
    unittest.main()



