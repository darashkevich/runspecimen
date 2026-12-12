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
    finding_from_dict,
    finding_prose_display_lines,
    serialize_finding,
)
from runspecimen.onlywhen_private_answers import (  # noqa: E402
    DEFAULT_KEPT_LOCAL,
    DISCLOSABLE_ITEM_FIELDS,
    SCHEMA_KIND_PRIVATE_ANSWER_PREVIEW,
    TRANSMISSION_STATE_PREVIEW,
    MinimizedDisclosureItem,
    OnlyWhenPrivateAnswersError,
    PrivateAnswerPreview,
    amount_looks_like_pan_magnitude,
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
FINDING_FIXTURE = FIXTURES / "findings" / "november-total.v1.json"


def _november_charges():
    return analyze_charges_csv_text(NOVEMBER.read_text(encoding="utf-8"))


def _base_preview_dict() -> dict:
    return json.loads(PREVIEW_FIXTURE.read_text(encoding="utf-8"))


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
        items_blob = json.dumps([i.to_dict() for i in preview.items])
        for name in ("Cafe Alba", "Northline Transit", "Streamlight Media"):
            self.assertNotIn(name, items_blob)
        for date in ("2026-11-03", "2026-11-14", "2026-11-22"):
            self.assertNotIn(date, items_blob)

    def test_preview_not_marked_transmitted(self) -> None:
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
        raw = _base_preview_dict()
        preview = preview_from_dict(raw)
        self.assertEqual(preview.schema_version, 1)
        self.assertEqual(
            preview.to_dict()["schema_kind"], SCHEMA_KIND_PRIVATE_ANSWER_PREVIEW
        )
        self.assertIsNone(preview.finding)
        self.assertEqual(preview.finding_prose_display_lines(), ())
        for item in preview.items:
            assert_no_account_identifiers(item.to_dict())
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
        items_blob = json.dumps([i.to_dict() for i in preview.items])
        self.assertNotIn("Cafe Alba", items_blob)

    def test_assert_no_account_identifiers_refuses_keys(self) -> None:
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_no_account_identifiers({"iban": "DE00"})
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            assert_no_account_identifiers({"amount": "12.00", "account_number": "1"})


class PrivateAnswersTypedFieldTests(unittest.TestCase):
    """P2: allowlist by type — alias / period / currency / amount."""

    def test_disclosure_alias_refuses_merchant_email_path(self) -> None:
        for bad in (
            "Cafe Alba",
            "user@example.com",
            "/etc/passwd",
            "Merchant",
            "Merchant ABC",
            "merchant A",
            "Merchant a",
        ):
            with self.assertRaises(OnlyWhenPrivateAnswersError):
                MinimizedDisclosureItem(
                    disclosure_alias=bad,
                    period_kind="Monthly",
                    amount=Decimal("12.00"),
                    currency="EUR",
                )
            raw = _base_preview_dict()
            raw["items"][0]["disclosure_alias"] = bad
            with self.assertRaises(OnlyWhenPrivateAnswersError):
                preview_from_dict(raw)

    def test_period_kind_closed_enum_refuses_card_group(self) -> None:
        # Repro: en-dash card group must not be accepted as period_kind.
        en_dash_card = "4111\u20131111\u20131111\u20131111"
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind=en_dash_card,
                amount=Decimal("12.00"),
                currency="EUR",
            )
        raw = _base_preview_dict()
        raw["items"][0]["period_kind"] = en_dash_card
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Weekly",
                amount=Decimal("12.00"),
                currency="EUR",
            )

    def test_currency_uses_findings_iso_validator(self) -> None:
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Monthly",
                amount=Decimal("12.00"),
                currency="verified savings",
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Monthly",
                amount=Decimal("12.00"),
                currency="ZZZ",
            )

    def test_hardened_scanner_catches_en_dash_soft_hyphen_zwsp(self) -> None:
        en_dash = "4111\u20131111\u20131111\u20131111"
        soft_hyphen = "4111\u00ad1111\u00ad1111\u00ad1111"
        zwsp_digits = "4111\u200b1111\u200b1111\u200b1111"
        for sample in (en_dash, soft_hyphen, zwsp_digits):
            self.assertTrue(
                text_looks_like_account_identifier(sample),
                msg=repr(sample),
            )
            with self.assertRaises(OnlyWhenPrivateAnswersError):
                assert_no_account_identifiers(sample, label="period_kind")

    def test_scanner_treats_all_non_alnum_as_separators_after_nfkc(self) -> None:
        """P3: NFKC products and Po/Pc splitters must not hide PAN digit runs."""
        samples = (
            "4111\u22121111\u22121111\u22121111",  # MINUS SIGN
            "4111\u00b71111\u00b71111\u00b71111",  # MIDDLE DOT
            "4111\u20271111\u20271111\u20271111",  # HYPHENATION POINT
            "4111\u30fb1111\u30fb1111\u30fb1111",  # KATAKANA MIDDLE DOT
            "4111\uff0d1111\uff0d1111\uff0d1111",  # FULLWIDTH HYPHEN-MINUS
            "4111\u22191111\u22191111\u22191111",  # BULLET OPERATOR
            "4111\u20241111\u20241111\u20241111",  # ONE DOT LEADER → '.' via NFKC
            "4111\uff0e1111\uff0e1111\uff0e1111",  # FULLWIDTH FULL STOP → '.'
            "4111/1111/1111/1111",
            "4111_1111_1111_1111",
            "4111*1111*1111*1111",
            "4111\\1111\\1111\\1111",
            "4111\uff0f1111\uff0f1111\uff0f1111",  # FULLWIDTH SOLIDUS → '/'
        )
        for sample in samples:
            self.assertTrue(
                text_looks_like_account_identifier(sample),
                msg=repr(sample),
            )
            with self.assertRaises(OnlyWhenPrivateAnswersError):
                assert_no_account_identifiers(sample, label="query")

    def test_nfkc_dot_leader_preview_id_refused_for_cloud_disclosure(self) -> None:
        """Regression: U+2024 must not sneak a PAN past preview_id → cloud."""
        charges = _november_charges()
        pan = "4111\u20241111\u20241111\u20241111"
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id=pan,
                period_label="2026-11",
                model_destination=ModelDestination(
                    kind="cloud", label="Example Cloud Model"
                ),
            )
        # Local construction also refuses the same preview_id.
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id=pan,
                period_label="2026-11",
            )

    def test_pan_magnitude_amount_refused_at_construction(self) -> None:
        """P3: PAN-magnitude amounts fail in __post_init__, not only to_dict."""
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            MinimizedDisclosureItem(
                disclosure_alias="Merchant A",
                period_kind="Monthly",
                amount=Decimal("4111111111111111.00"),
                currency="EUR",
            )
        self.assertIn("amount", str(ctx.exception))
        self.assertTrue(amount_looks_like_pan_magnitude(Decimal("4111111111111111.00")))

    def test_large_money_amount_not_false_positive_as_pan(self) -> None:
        """P3: ≥8 digit money (e.g. 10000000.00) uses magnitude, not text scan."""
        self.assertFalse(amount_looks_like_pan_magnitude(Decimal("10000000.00")))
        self.assertFalse(text_looks_like_account_identifier("12.00"))
        item = MinimizedDisclosureItem(
            disclosure_alias="Merchant A",
            period_kind="Monthly",
            amount=Decimal("10000000.00"),
            currency="EUR",
        )
        self.assertEqual(item.to_dict()["amount"], "10000000.00")
        assert_no_account_identifiers(item.to_dict(), label="minimized_item")

    def test_envelope_fields_are_account_scanned(self) -> None:
        """P3: T7 envelope strings (not only items) are walked for account ids."""
        charges = _november_charges()
        pan = "4111\u22121111\u22121111\u22121111"
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id="pa-ok",
                period_label="2026-11",
                query=f"charges for {pan}",
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id=pan,
                period_label="2026-11",
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id="pa-ok",
                period_label=pan,
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id="pa-ok",
                period_label="2026-11",
                kept_local=("source_files", pan),
            )
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            build_local_preview(
                charges,
                preview_id="pa-ok",
                period_label="2026-11",
                model_destination=ModelDestination(kind="local", label=pan),
            )


class PrivateAnswersFindingGateTests(unittest.TestCase):
    """P1: never accept rendered prose; rebuild Finding via findings gates."""

    def test_finding_prose_lines_key_refused_on_input(self) -> None:
        raw = _base_preview_dict()
        raw["finding_prose_lines"] = [
            {"key": "title", "text": "verified savings tip"},
        ]
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            preview_from_dict(raw)
        self.assertIn("finding_prose_lines", str(ctx.exception))

    def test_raw_prose_bypass_repros_refused_via_finding_payload(self) -> None:
        finding = json.loads(FINDING_FIXTURE.read_text(encoding="utf-8"))
        # Banned claim in title.
        bad_title = dict(finding)
        bad_title["title"] = "verified savings tip"
        raw = _base_preview_dict()
        raw["finding"] = bad_title
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            preview_from_dict(raw)
        self.assertIn("verified saving", str(ctx.exception).casefold())

        # Cross-field split: title + summary.
        bad_split = dict(finding)
        bad_split["title"] = "verified"
        bad_split["summary"] = " savings observed"
        raw["finding"] = bad_split
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx2:
            preview_from_dict(raw)
        msg = str(ctx2.exception).casefold()
        self.assertTrue(
            "verified saving" in msg or "jointly" in msg,
            msg=msg,
        )

    def test_out_of_order_prose_input_cannot_affect_output(self) -> None:
        """P2/P4: prose-lines key refused; display always T13 from Finding."""
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        preview = build_november_recurring_preview(charges, finding=finding)
        expected = finding_prose_display_lines(finding)
        self.assertEqual(preview.finding_prose_display_lines(), expected)
        self.assertEqual(render_finding_for_private_answers(finding), expected)
        keys = [k for k, _ in expected]
        ranks = [FINDING_PROSE_DISPLAY_ORDER.index(k) for k in keys]
        self.assertEqual(ranks, sorted(ranks))

        # Round-trip via serialized finding — not via prose lines.
        payload = preview.to_dict()
        self.assertNotIn("finding_prose_lines", payload)
        self.assertIsInstance(payload["finding"], dict)
        restored = preview_from_dict(payload)
        self.assertEqual(
            restored.finding_prose_display_lines(),
            expected,
        )
        # Injecting out-of-order prose lines is rejected and cannot change output.
        tampered = dict(payload)
        tampered["finding_prose_lines"] = [
            {"key": "expression", "text": "first"},
            {"key": "finding_id", "text": "second"},
            {"key": "title", "text": "verified savings tip"},
        ]
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(tampered)
        # Re-derive still matches findings order after a clean round-trip.
        self.assertEqual(
            [k for k, _ in restored.finding_prose_display_lines()],
            [k for k, _ in finding_prose_display_lines(finding_from_dict(payload["finding"]))],
        )

    def test_attached_finding_round_trip_uses_serialize(self) -> None:
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        preview = build_november_recurring_preview(charges, finding=finding)
        payload = preview.to_dict()
        self.assertEqual(payload["finding"], serialize_finding(finding))
        restored = preview_from_dict(payload)
        self.assertIsNotNone(restored.finding)
        assert restored.finding is not None
        self.assertEqual(serialize_finding(restored.finding), serialize_finding(finding))


class PrivateAnswersExactKeyTests(unittest.TestCase):
    """P3: keys must exactly equal the allowlist."""

    def test_unknown_and_noisy_keys_fail_closed(self) -> None:
        raw = _base_preview_dict()
        raw["extra"] = True
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)

        raw = _base_preview_dict()
        # ZWSP-suffixed allowlist lookalike.
        raw["preview_id\u200b"] = raw.pop("preview_id")
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)

        raw = _base_preview_dict()
        # Homoglyph / soft-normalized account key on an item.
        item = dict(raw["items"][0])
        item["account_id"] = "12345678"
        raw["items"][0] = item
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)

        raw = _base_preview_dict()
        item = dict(raw["items"][0])
        item["iban\u200b"] = "DE00"
        raw["items"][0] = item
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)

        # Soft-hyphen inside an otherwise allowlisted key name.
        raw = _base_preview_dict()
        item = dict(raw["items"][0])
        amount = item.pop("amount")
        item["am\u00adount"] = amount
        raw["items"][0] = item
        with self.assertRaises(OnlyWhenPrivateAnswersError):
            preview_from_dict(raw)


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
        assert_preview_not_transmitted(preview)
        # Exact allowlist: Finding never appears on cloud disclosure payloads.
        self.assertNotIn("finding", payload)
        self.assertEqual(
            set(payload),
            {
                "schema_kind",
                "schema_version",
                "preview_id",
                "destination",
                "disclosed_fields",
                "transmitted",
            },
        )

    def test_finding_never_enters_cloud_destination_or_disclosure(self) -> None:
        """P3: attached Finding (raw merchants/paths) cannot bind to cloud."""
        charges = _november_charges()
        finding = build_november_total_finding(
            charges,
            source_relpath="docs/onlywhen/fixtures/statements/november-charges.csv",
        )
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx:
            build_local_preview(
                charges,
                preview_id="pa-cloud-finding",
                period_label="2026-11",
                model_destination=ModelDestination(
                    kind="cloud", label="Example Cloud Model"
                ),
                finding=finding,
            )
        self.assertIn("Finding", str(ctx.exception))

        local = build_november_recurring_preview(charges, finding=finding)
        self.assertIsNotNone(local.finding)
        with self.assertRaises(OnlyWhenPrivateAnswersError) as ctx2:
            build_cloud_disclosure(
                local,
                destination=ModelDestination(
                    kind="cloud", label="Example Cloud Model"
                ),
            )
        self.assertIn("Finding", str(ctx2.exception))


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
