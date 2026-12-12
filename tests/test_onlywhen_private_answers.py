"""OW-M1-10 Private Answers privacy defaults (no model calls / no network)."""

from __future__ import annotations

import json
import sys
import tempfile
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
    HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR,
    analyze_charges_csv_text,
)
from runspecimen.onlywhen_findings import (  # noqa: E402
    FINDING_PROSE_DISPLAY_ORDER,
    build_november_total_finding,
    finding_prose_display_lines,
)
from runspecimen.onlywhen_private_answers import (  # noqa: E402
    DEFAULT_KEPT_LOCAL,
    DISCLOSABLE_ITEM_FIELDS,
    SCHEMA_KIND_PRIVATE_ANSWER_PREVIEW,
    TRANSMISSION_STATE_PREVIEW,
    OnlyWhenPrivateAnswersError,
    assert_cloud_mode_disclosed,
    assert_no_account_identifiers,
    assert_preview_not_transmitted,
    build_cloud_disclosure,
    build_local_preview,
    build_november_recurring_preview,
    disclosure_alias_for_index,
    minimize_charge_rows,
    november_preview_from_workspace,
    preview_from_dict,
    preview_to_json,
    render_finding_for_private_answers,
    text_looks_like_account_identifier,
)
from runspecimen.onlywhen_schemas import ModelDestination  # noqa: E402

FIXTURES = ROOT / "docs" / "onlywhen" / "fixtures"
NOVEMBER = FIXTURES / "statements" / "november-charges.csv"
PREVIEW_FIXTURE = (
    FIXTURES / "private-answers" / "recurring-charges-preview.v1.json"
)


def _november_charges():
    return analyze_charges_csv_text(NOVEMBER.read_text(encoding="utf-8"))


class PrivateAnswersMinimizationTests(unittest.TestCase):
    def test_november_preview_uses_aliases_not_merchant_names(self) -> None:
        charges = _november_charges()
        preview = build_november_recurring_preview(charges)
        self.assertEqual(preview.transmission_state, TRANSMISSION_STATE_PREVIEW)
        self.assertFalse(preview.transmitted)
        self.assertEqual(len(preview.items), 3)
        self.assertEqual(
            tuple(item.disclosure_alias for item in preview.items),
            ("Merchant A", "Merchant B", "Merchant C"),
        )
        self.assertEqual(
            tuple(item.amount for item in preview.items),
            HANDOFF_NOVEMBER_ROW_AMOUNTS_EUR,
        )
        payload = preview.to_dict()
        blob = json.dumps(payload)
        for name in ("Cafe Alba", "Northline Transit", "Streamlight Media"):
            self.assertNotIn(name, blob)
        for date in ("2026-11-03", "2026-11-14", "2026-11-22"):
            self.assertNotIn(date, blob)

    def test_preview_not_marked_transmitted(self) -> None:
        from runspecimen.onlywhen_private_answers import PrivateAnswerPreview

        preview = build_november_recurring_preview(_november_charges())
        assert_preview_not_transmitted(preview)
        self.assertFalse(preview.to_dict()["transmitted"])
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            PrivateAnswerPreview(
                schema_version=preview.schema_version,
                preview_id="bad-tx",
                query=preview.query,
                period_label=preview.period_label,
                transmission_state=TRANSMISSION_STATE_PREVIEW,
                transmitted=True,
                disclosed_fields=preview.disclosed_fields,
                kept_local=preview.kept_local,
                items=preview.items,
                model_destination=preview.model_destination,
            )

    def test_fixture_round_trip_and_no_account_identifiers(self) -> None:
        raw = json.loads(PREVIEW_FIXTURE.read_text(encoding="utf-8"))
        preview = preview_from_dict(raw)
        self.assertEqual(preview.schema_version, 1)
        self.assertEqual(preview.to_dict()["schema_kind"], SCHEMA_KIND_PRIVATE_ANSWER_PREVIEW)
        assert_no_account_identifiers(preview.to_dict())
        # Account identifier *values* / keys absent from minimized items
        # (kept_local may honestly name "account_identifiers" as retained).
        items_blob = json.dumps(preview.to_dict()["items"]).lower()
        for needle in (
            "iban",
            "account_number",
            "account_id",
            "de89370400440532013000",
            "4111-1111-1111-1111",
        ):
            self.assertNotIn(needle, items_blob)
        self.assertIn("account_identifiers", preview.kept_local)
        rebuilt = build_november_recurring_preview(_november_charges())
        self.assertEqual(
            [i.to_dict() for i in rebuilt.items],
            [i.to_dict() for i in preview.items],
        )

    def test_account_identifiers_stripped_from_notes_input(self) -> None:
        text = (
            "date,merchant_alias,category,amount_eur,currency,note\n"
            "2026-11-03,Cafe Alba,dining,12.00,EUR,"
            "IBAN DE89370400440532013000 acct 123456789012\n"
            "2026-11-14,Northline Transit,transit,18.00,EUR,"
            "card 4111-1111-1111-1111\n"
            "2026-11-22,Streamlight Media,subscriptions,9.00,EUR,ok\n"
        )
        charges = analyze_charges_csv_text(text)
        # Raw rows may carry account-like notes; minimized items must not.
        for row in charges.rows:
            if row.note:
                self.assertTrue(
                    text_looks_like_account_identifier(row.note)
                    or row.note == "ok"
                )
        items = minimize_charge_rows(charges.rows)
        for item in items:
            assert_no_account_identifiers(item.to_dict())
        preview = build_local_preview(
            charges.rows,
            preview_id="pa-hostile-notes",
            period_label="2026-11",
        )
        blob = preview_to_json(preview)
        self.assertNotIn("DE89370400440532013000", blob)
        self.assertNotIn("4111-1111-1111-1111", blob)
        self.assertNotIn("123456789012", blob)
        self.assertNotIn("Cafe Alba", blob)

    def test_assert_no_account_identifiers_refuses_keys(self) -> None:
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_no_account_identifiers({"iban": "DE00"})
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_no_account_identifiers({"amount": "12.00", "account_number": "1"})


class PrivateAnswersCloudDisclosureTests(unittest.TestCase):
    def test_cloud_mode_requires_destination_and_fields(self) -> None:
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_cloud_mode_disclosed(
                destination=None, disclosed_fields=["amount"]
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_cloud_mode_disclosed(
                destination=ModelDestination(kind="local", label="Mac"),
                disclosed_fields=["amount"],
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_cloud_mode_disclosed(
                destination=ModelDestination(kind="cloud", label="Provider X"),
                disclosed_fields=None,
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_cloud_mode_disclosed(
                destination=ModelDestination(kind="cloud", label="Provider X"),
                disclosed_fields=[],
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_cloud_mode_disclosed(
                destination=ModelDestination(kind="cloud", label="Provider X"),
                disclosed_fields=["merchant_names"],
            )

    def test_cloud_disclosure_keeps_transmitted_false(self) -> None:
        preview = build_november_recurring_preview(_november_charges())
        disclosure = build_cloud_disclosure(
            preview,
            destination=ModelDestination(
                kind="cloud", label="Example Cloud Model"
            ),
            disclosed_fields=sorted(DISCLOSABLE_ITEM_FIELDS),
        )
        payload = disclosure.to_dict()
        self.assertFalse(payload["transmitted"])
        self.assertEqual(payload["destination"]["kind"], "cloud")
        self.assertEqual(
            set(payload["disclosed_fields"]), set(DISCLOSABLE_ITEM_FIELDS)
        )
        # Preview remains a preview after disclosure object is built.
        assert_preview_not_transmitted(preview)


class PrivateAnswersFindingRendererTests(unittest.TestCase):
    def test_finding_prose_uses_canonical_order_via_findings_validators(self) -> None:
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        lines = render_finding_for_private_answers(finding)
        self.assertEqual(lines, finding_prose_display_lines(finding))
        keys = [key for key, _ in lines]
        # First occurrences follow FINDING_PROSE_DISPLAY_ORDER.
        ranks = []
        for key in keys:
            ranks.append(FINDING_PROSE_DISPLAY_ORDER.index(key))
        self.assertEqual(ranks, sorted(ranks))
        self.assertEqual(keys[0], "finding_id")
        self.assertEqual(keys[1], "title")
        self.assertEqual(keys[2], "summary")
        self.assertIn("expression", keys)
        preview = build_november_recurring_preview(charges, finding=finding)
        self.assertEqual(preview.finding_prose_lines, lines)
        # Banned claim language still refused through findings gates.
        from runspecimen.onlywhen_findings import (  # noqa: E402
            CalculationStep,
            CalculationTrace,
            OnlyWhenFindingError,
            make_finding,
        )

        cite = finding.evidence[0]
        with self.assertRaises(OnlyWhenFindingError):
            make_finding(
                finding_id="bad-claim",
                kind=finding.kind,
                certainty=finding.certainty,
                title="verified savings tip",
                summary="Observation",
                currency="EUR",
                amount=Decimal("12.00"),
                evidence=(cite,),
                calculation=CalculationTrace(
                    expression="12.00 = 12.00",
                    result_amount=Decimal("12.00"),
                    result_currency="EUR",
                    steps=(
                        CalculationStep(
                            op="sum",
                            label="solo",
                            amount=Decimal("12.00"),
                            currency="EUR",
                            row_ids=(cite.row_id,),
                        ),
                    ),
                ),
            )


class PrivateAnswersWorkspaceTests(unittest.TestCase):
    def test_november_preview_from_workspace_nofollow(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ow-pa-") as raw:
            workspace = Path(raw)
            rel = Path("docs/onlywhen/fixtures/statements/november-charges.csv")
            dest = workspace / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(NOVEMBER.read_text(encoding="utf-8"), encoding="utf-8")
            preview = november_preview_from_workspace(
                workspace, charges_relpath=str(rel.as_posix())
            )
            self.assertEqual(len(preview.items), 3)
            self.assertEqual(
                preview.items[0].disclosure_alias, disclosure_alias_for_index(0)
            )
            self.assertEqual(tuple(preview.kept_local), DEFAULT_KEPT_LOCAL)

    def test_unknown_fixture_field_fails_closed(self) -> None:
        raw = json.loads(PREVIEW_FIXTURE.read_text(encoding="utf-8"))
        raw["extra"] = True
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)

    def test_coverage_refusal_unchanged(self) -> None:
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
