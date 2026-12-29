"""OW-M1-06 budget proposal + rehearsal-on-copy (no model calls)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
import typing
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Optional

from tests.helpers import ROOT, SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.coverage_status import (  # noqa: E402
    DOCKER_PROOFS_OUTSTANDING_DETAIL,
    MODE_PROTECTED,
    STATUS_UNSUPPORTED,
    evaluate_coverage_status,
)
from runspecimen import onlywhen_budget as budget_mod  # noqa: E402
from runspecimen.onlywhen_budget import (  # noqa: E402
    ACTIVITY_STATE_CARD_OPENED,
    ACTIVITY_STATE_VERIFIED,
    APPROVAL_METHOD_LOCAL_TTY,
    CURRENT_BUDGET_SCHEMA_VERSION,
    DEFAULT_BUDGET_AFTER_RELPATH,
    DEFAULT_BUDGET_BEFORE_RELPATH,
    DEFAULT_BUDGET_REHEARSAL_RELPATH,
    HANDOFF_ANNUAL_EUR_AFTER,
    HANDOFF_ANNUAL_EUR_BEFORE,
    HANDOFF_LIMIT_EUR_AFTER,
    HANDOFF_LIMIT_EUR_BEFORE,
    REHEARSAL_LABEL_NON_AUTHORITATIVE,
    ActivityView,
    OnlyWhenBudgetError,
    OutcomeCheckSuccess,
    ProposalCard,
    TypedBudgetPatch,
    activity_state_is_verified,
    activity_view_from_outcome_check_success,
    apply_typed_budget_patch,
    assert_proposal_matches_patch,
    budget_documents_financially_equal,
    build_proposal_card,
    handoff_subscriptions_limit_patch,
    load_budget_document_nofollow,
    open_proposal_card,
    parse_budget_document,
    parse_typed_budget_patch,
    patch_from_proposal,
    proposal_card_from_dict,
    rehearse_budget_patch_on_copy,
)
from runspecimen.onlywhen_findings import (  # noqa: E402
    CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
    CalculationStep,
    CalculationTrace,
    FINDING_KIND_MERCHANT_OBSERVATION,
    FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
    LABEL_ESTIMATE,
    LABEL_OBSERVATION,
    LABEL_UNCERTAIN_MERCHANT_MATCH,
    OnlyWhenFindingError,
    STEP_LABEL_UNCERTAIN_MERCHANT_MATCH,
    finding_from_dict,
    finding_prose_display_lines,
    findings_from_fixture_pack,
    make_finding,
    render_addend_step_label,
    render_finding_expression,
    render_finding_summary,
    render_finding_title,
    render_sum_step_label,
    serialize_finding,
    SUMMARY_TEMPLATE_CITED_ROWS_NOTE,
    SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
    SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP,
    SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH,
    TITLE_TEMPLATE_MONTHLY_OBSERVED,
    TITLE_TEMPLATE_OBSERVED_TOTAL,
    TITLE_TEMPLATE_UNCERTAIN_MATCH,
    _require_finding_id,
)
from runspecimen.onlywhen_schemas import (  # noqa: E402
    CURRENT_CONTRACT_VERSION,
    parse_proposal,
)

FIXTURES = ROOT / "docs" / "onlywhen" / "fixtures"
BUDGET_DIR = FIXTURES / "budget"
BEFORE = BUDGET_DIR / "budget-before.json"
AFTER = BUDGET_DIR / "budget-after.json"
REHEARSAL = BUDGET_DIR / "budget-rehearsal-copy.json"
PROPOSAL_FIXTURE = FIXTURES / "schemas" / "proposal.v1.json"


_NON_FINITE_MONEY_STRINGS = (
    "NaN",
    "+NaN",
    "-NaN",
    "sNaN",
    "Infinity",
    "-Infinity",
    "+Infinity",
)


class OnlyWhenTypedBudgetPatchTests(unittest.TestCase):
    def test_handoff_patch_amounts(self) -> None:
        patch = handoff_subscriptions_limit_patch()
        self.assertEqual(patch.limit_eur_before, HANDOFF_LIMIT_EUR_BEFORE)
        self.assertEqual(patch.limit_eur_after, HANDOFF_LIMIT_EUR_AFTER)
        self.assertEqual(
            patch.planned_annual_total_eur_before, HANDOFF_ANNUAL_EUR_BEFORE
        )
        self.assertEqual(
            patch.planned_annual_total_eur_after, HANDOFF_ANNUAL_EUR_AFTER
        )
        self.assertEqual(patch.category_id, "subscriptions")
        self.assertEqual(patch.currency, "EUR")

    def test_apply_patch_to_before_matches_after_financially(self) -> None:
        before = parse_budget_document(json.loads(BEFORE.read_text(encoding="utf-8")))
        after = parse_budget_document(json.loads(AFTER.read_text(encoding="utf-8")))
        updated = apply_typed_budget_patch(before, handoff_subscriptions_limit_patch())
        self.assertTrue(budget_documents_financially_equal(updated, after))
        self.assertEqual(updated.category("subscriptions").limit_eur, Decimal("40.00"))
        self.assertEqual(updated.planned_annual_total_eur, Decimal("1205.00"))

    def test_apply_refuses_mismatched_before(self) -> None:
        after = parse_budget_document(json.loads(AFTER.read_text(encoding="utf-8")))
        with self.assertRaises(OnlyWhenBudgetError):
            apply_typed_budget_patch(after, handoff_subscriptions_limit_patch())

    def test_unknown_patch_fields_fail_closed(self) -> None:
        payload = handoff_subscriptions_limit_patch().to_dict()
        payload["extra"] = "nope"
        with self.assertRaises(OnlyWhenBudgetError):
            parse_typed_budget_patch(payload)

    def test_parser_refuses_non_finite_money_strings(self) -> None:
        # P2: NaN / sNaN / ±Infinity must not flow into TypedBudgetPatch /
        # proposal-card before_after.
        base = handoff_subscriptions_limit_patch().to_dict()
        money_fields = (
            "limit_eur_before",
            "limit_eur_after",
            "planned_annual_total_eur_before",
            "planned_annual_total_eur_after",
        )
        for field in money_fields:
            for raw in _NON_FINITE_MONEY_STRINGS:
                payload = dict(base)
                payload[field] = raw
                with self.assertRaises(OnlyWhenBudgetError, msg=f"{field}={raw!r}"):
                    parse_typed_budget_patch(payload)

    def test_require_money_refuses_non_finite_at_entry(self) -> None:
        for raw in _NON_FINITE_MONEY_STRINGS:
            with self.assertRaises(OnlyWhenBudgetError, msg=raw):
                budget_mod._require_money(raw, "limit_eur")
            with self.assertRaises(OnlyWhenBudgetError, msg=raw):
                budget_mod._require_money(Decimal(raw), "limit_eur")

    def test_dataclass_post_init_refuses_non_finite_and_negative(self) -> None:
        # TypedBudgetPatch / BudgetCategory / BudgetDocument __post_init__.
        for raw in _NON_FINITE_MONEY_STRINGS:
            with self.assertRaises(OnlyWhenBudgetError, msg=raw):
                TypedBudgetPatch(
                    schema_version=1,
                    category_id="subscriptions",
                    currency="EUR",
                    limit_eur_before=Decimal(raw),
                    limit_eur_after=Decimal("40.00"),
                    planned_annual_total_eur_before=Decimal("1200.00"),
                    planned_annual_total_eur_after=Decimal("1205.00"),
                    contract_version=CURRENT_CONTRACT_VERSION,
                )
            with self.assertRaises(OnlyWhenBudgetError, msg=raw):
                budget_mod.BudgetCategory(
                    category_id="subscriptions",
                    label="Subscriptions",
                    limit_eur=Decimal(raw),
                )

        with self.assertRaises(OnlyWhenBudgetError):
            TypedBudgetPatch(
                schema_version=1,
                category_id="subscriptions",
                currency="EUR",
                limit_eur_before=Decimal("-1.00"),
                limit_eur_after=Decimal("40.00"),
                planned_annual_total_eur_before=Decimal("1200.00"),
                planned_annual_total_eur_after=Decimal("1205.00"),
                contract_version=CURRENT_CONTRACT_VERSION,
            )
        with self.assertRaises(OnlyWhenBudgetError):
            TypedBudgetPatch(
                schema_version=1,
                category_id="subscriptions",
                currency="EUR",
                limit_eur_before=Decimal("35.00"),
                limit_eur_after=Decimal("40.00"),
                planned_annual_total_eur_before=Decimal("-1200.00"),
                planned_annual_total_eur_after=Decimal("1205.00"),
                contract_version=CURRENT_CONTRACT_VERSION,
            )
        with self.assertRaises(OnlyWhenBudgetError):
            budget_mod.BudgetCategory(
                category_id="subscriptions",
                label="Subscriptions",
                limit_eur=Decimal("-5.00"),
            )
        with self.assertRaises(OnlyWhenBudgetError):
            budget_mod.BudgetDocument(
                schema=budget_mod.SCHEMA_KIND_BUDGET_DOCUMENT,
                currency="EUR",
                planned_annual_total_eur=Decimal("-1.00"),
                categories=(
                    budget_mod.BudgetCategory(
                        category_id="subscriptions",
                        label="Subscriptions",
                        limit_eur=Decimal("35.00"),
                    ),
                ),
                notes="n",
            )

    def test_parser_and_document_refuse_negative_limits_and_totals(self) -> None:
        payload = handoff_subscriptions_limit_patch().to_dict()
        payload["limit_eur_after"] = "-40.00"
        with self.assertRaises(OnlyWhenBudgetError):
            parse_typed_budget_patch(payload)
        payload = handoff_subscriptions_limit_patch().to_dict()
        payload["planned_annual_total_eur_after"] = "-1205.00"
        with self.assertRaises(OnlyWhenBudgetError):
            parse_typed_budget_patch(payload)

        doc = json.loads(BEFORE.read_text(encoding="utf-8"))
        doc["planned_annual_total_eur"] = "-1200.00"
        with self.assertRaises(OnlyWhenBudgetError):
            parse_budget_document(doc)
        doc = json.loads(BEFORE.read_text(encoding="utf-8"))
        doc["categories"][0]["limit_eur"] = "-35.00"
        with self.assertRaises(OnlyWhenBudgetError):
            parse_budget_document(doc)

    def test_budget_notes_and_category_labels_user_visible_gates(self) -> None:
        # P3: rehearsal document notes / category labels are user-visible text.
        # Plain labels / period notes stay accepted (no space-group money join).
        # Claim phrases, controls, and currency-adjacent / explicit money refuse.
        for index, label in enumerate(
            (
                "Groceries",
                "Streaming",
                "Gym & Fitness",
                "Cafés (Lisboa)",
                "Subscriptions",
                "Kids 2-5 activities",
                "Room 12 rent split",
            )
        ):
            cat = budget_mod.BudgetCategory(
                category_id=f"cat-{index}",
                label=label,
                limit_eur=Decimal("10.00"),
            )
            self.assertEqual(cat.label, label)

        for notes in (
            "Q4 2026 planning",
            "Budget for 2027",
            "Kids 2-5 activities",
            "Room 12 rent split",
        ):
            doc_ok = budget_mod.BudgetDocument(
                schema=budget_mod.SCHEMA_KIND_BUDGET_DOCUMENT,
                currency="EUR",
                planned_annual_total_eur=Decimal("1200.00"),
                categories=(
                    budget_mod.BudgetCategory(
                        category_id="subscriptions",
                        label="Subscriptions",
                        limit_eur=Decimal("35.00"),
                    ),
                ),
                notes=notes,
            )
            self.assertEqual(doc_ok.notes, notes)

        with self.assertRaises(OnlyWhenBudgetError) as ctx_claim:
            budget_mod.BudgetCategory(
                category_id="bad-claim",
                label="verified savings",
                limit_eur=Decimal("10.00"),
            )
        self.assertRegex(
            str(ctx_claim.exception).lower(),
            r"user-visible text validation|forbidden claim",
        )

        with self.assertRaises(OnlyWhenBudgetError) as ctx_nl:
            budget_mod.BudgetDocument(
                schema=budget_mod.SCHEMA_KIND_BUDGET_DOCUMENT,
                currency="EUR",
                planned_annual_total_eur=Decimal("1200.00"),
                categories=(
                    budget_mod.BudgetCategory(
                        category_id="subscriptions",
                        label="Subscriptions",
                        limit_eur=Decimal("35.00"),
                    ),
                ),
                notes="line one\nline two",
            )
        self.assertRegex(
            str(ctx_nl.exception).lower(),
            r"user-visible text validation|disallowed",
        )

        for money_notes in (
            "Planned spend €12.00 this month",
            "saved €12",
            "€1 200",
            "1 200 EUR",
            "12.00 EUR",
        ):
            with self.assertRaises(OnlyWhenBudgetError) as ctx_money:
                budget_mod.BudgetDocument(
                    schema=budget_mod.SCHEMA_KIND_BUDGET_DOCUMENT,
                    currency="EUR",
                    planned_annual_total_eur=Decimal("1200.00"),
                    categories=(
                        budget_mod.BudgetCategory(
                            category_id="subscriptions",
                            label="Subscriptions",
                            limit_eur=Decimal("35.00"),
                        ),
                    ),
                    notes=money_notes,
                )
            self.assertRegex(str(ctx_money.exception).lower(), r"money figure")

        doc = json.loads(BEFORE.read_text(encoding="utf-8"))
        doc["notes"] = "verified savings in notes"
        with self.assertRaises(OnlyWhenBudgetError) as ctx_parse:
            parse_budget_document(doc)
        self.assertRegex(
            str(ctx_parse.exception).lower(),
            r"user-visible text validation|forbidden claim",
        )
        doc = json.loads(BEFORE.read_text(encoding="utf-8"))
        doc["categories"][0]["label"] = "verified savings"
        with self.assertRaises(OnlyWhenBudgetError):
            parse_budget_document(doc)

    def test_apply_refuses_non_finite_and_negative_via_new_bypass(self) -> None:
        # apply re-validates even if TypedBudgetPatch.__post_init__ is bypassed.
        before = parse_budget_document(json.loads(BEFORE.read_text(encoding="utf-8")))
        for raw in ("NaN", "+NaN", "sNaN", "Infinity", "-Infinity"):
            forged = object.__new__(TypedBudgetPatch)
            object.__setattr__(forged, "schema_version", 1)
            object.__setattr__(forged, "category_id", "subscriptions")
            object.__setattr__(forged, "currency", "EUR")
            object.__setattr__(forged, "limit_eur_before", Decimal("35.00"))
            object.__setattr__(forged, "limit_eur_after", Decimal(raw))
            object.__setattr__(
                forged, "planned_annual_total_eur_before", Decimal("1200.00")
            )
            object.__setattr__(
                forged, "planned_annual_total_eur_after", Decimal("1205.00")
            )
            object.__setattr__(forged, "contract_version", CURRENT_CONTRACT_VERSION)
            with self.assertRaises(OnlyWhenBudgetError, msg=raw):
                apply_typed_budget_patch(before, forged)

        negative = object.__new__(TypedBudgetPatch)
        object.__setattr__(negative, "schema_version", 1)
        object.__setattr__(negative, "category_id", "subscriptions")
        object.__setattr__(negative, "currency", "EUR")
        object.__setattr__(negative, "limit_eur_before", Decimal("35.00"))
        object.__setattr__(negative, "limit_eur_after", Decimal("-40.00"))
        object.__setattr__(
            negative, "planned_annual_total_eur_before", Decimal("1200.00")
        )
        object.__setattr__(
            negative, "planned_annual_total_eur_after", Decimal("1205.00")
        )
        object.__setattr__(negative, "contract_version", CURRENT_CONTRACT_VERSION)
        with self.assertRaises(OnlyWhenBudgetError):
            apply_typed_budget_patch(before, negative)


class OnlyWhenRehearsalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        budget = self.ws / "docs" / "onlywhen" / "fixtures" / "budget"
        budget.mkdir(parents=True)
        shutil.copy2(BEFORE, budget / "budget-before.json")
        shutil.copy2(AFTER, budget / "budget-after.json")
        # Start rehearsal identical financially to before (fresh copy).
        budget_mod._seed_rehearsal_copy_from_before(self.ws)
        self.before_path = self.ws / DEFAULT_BUDGET_BEFORE_RELPATH
        self.after_path = self.ws / DEFAULT_BUDGET_AFTER_RELPATH
        self.rehearsal_path = self.ws / DEFAULT_BUDGET_REHEARSAL_RELPATH
        self.before_bytes = self.before_path.read_bytes()

    def test_rehearsal_matches_after_and_before_unchanged(self) -> None:
        result = rehearse_budget_patch_on_copy(self.ws)
        self.assertTrue(result.matches_expected_after)
        self.assertTrue(result.before_unchanged)
        self.assertFalse(result.authoritative)
        self.assertEqual(result.label, REHEARSAL_LABEL_NON_AUTHORITATIVE)
        self.assertEqual(result.policy_decision, "allow")
        self.assertEqual(self.before_path.read_bytes(), self.before_bytes)

        written = load_budget_document_nofollow(
            self.ws, DEFAULT_BUDGET_REHEARSAL_RELPATH
        )
        expected = load_budget_document_nofollow(
            self.ws, DEFAULT_BUDGET_AFTER_RELPATH
        )
        self.assertTrue(budget_documents_financially_equal(written, expected))
        self.assertEqual(written.category("subscriptions").limit_eur, Decimal("40.00"))
        self.assertEqual(written.planned_annual_total_eur, Decimal("1205.00"))

        # Real before still €35 / €1200.
        before = load_budget_document_nofollow(
            self.ws, DEFAULT_BUDGET_BEFORE_RELPATH
        )
        self.assertEqual(before.category("subscriptions").limit_eur, Decimal("35.00"))
        self.assertEqual(before.planned_annual_total_eur, Decimal("1200.00"))

    def test_rehearsal_refuses_symlink_target(self) -> None:
        # Replace rehearsal with a symlink to before — write must fail closed.
        self.rehearsal_path.unlink()
        os.symlink(self.before_path.name, self.rehearsal_path)
        with self.assertRaises(OnlyWhenBudgetError):
            rehearse_budget_patch_on_copy(self.ws)
        self.assertEqual(self.before_path.read_bytes(), self.before_bytes)

    def test_rehearsal_refuses_hardlink_alias_of_before(self) -> None:
        # Destination hardlinked to before must refuse (inode alias).
        self.rehearsal_path.unlink()
        os.link(self.before_path, self.rehearsal_path)
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            rehearse_budget_patch_on_copy(self.ws)
        self.assertRegex(
            str(ctx.exception).lower(),
            r"hardlink|inode|alias",
        )
        self.assertEqual(self.before_path.read_bytes(), self.before_bytes)

    def test_rehearsal_refuses_attacker_chosen_relpaths(self) -> None:
        # P3(c): pinned fixture paths — before-path as rehearsal refuses.
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            rehearse_budget_patch_on_copy(
                self.ws,
                rehearsal_relpath=DEFAULT_BUDGET_BEFORE_RELPATH,
            )
        self.assertIn("pinned", str(ctx.exception).lower())
        with self.assertRaises(OnlyWhenBudgetError):
            rehearse_budget_patch_on_copy(
                self.ws,
                expected_after_relpath="docs/onlywhen/fixtures/budget/evil-after.json",
            )

    def test_rehearsal_refuses_arbitrary_typed_patch(self) -> None:
        # P3(c): handoff amounts only.
        other = TypedBudgetPatch(
            schema_version=1,
            category_id="subscriptions",
            currency="EUR",
            limit_eur_before=Decimal("35.00"),
            limit_eur_after=Decimal("99.00"),
            planned_annual_total_eur_before=Decimal("1200.00"),
            planned_annual_total_eur_after=Decimal("1999.00"),
            contract_version=CURRENT_CONTRACT_VERSION,
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            rehearse_budget_patch_on_copy(self.ws, patch=other)
        self.assertIn("pinned", str(ctx.exception).lower())
        # Identical handoff object is accepted.
        result = rehearse_budget_patch_on_copy(
            self.ws, patch=handoff_subscriptions_limit_patch()
        )
        self.assertTrue(result.matches_expected_after)


class OnlyWhenSeedWriteSurfaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        budget = self.ws / "docs" / "onlywhen" / "fixtures" / "budget"
        budget.mkdir(parents=True)
        shutil.copy2(BEFORE, budget / "budget-before.json")
        shutil.copy2(AFTER, budget / "budget-after.json")
        self.before_path = self.ws / DEFAULT_BUDGET_BEFORE_RELPATH
        self.before_bytes = self.before_path.read_bytes()

    def test_public_seed_api_removed_from_module(self) -> None:
        # P2: former public seed_rehearsal_copy_from_before must not be callable.
        self.assertNotIn("seed_rehearsal_copy_from_before", budget_mod.__all__)
        self.assertFalse(hasattr(budget_mod, "seed_rehearsal_copy_from_before"))
        self.assertTrue(callable(budget_mod._seed_rehearsal_copy_from_before))

    def test_seed_rejects_caller_chosen_relpaths_and_notes(self) -> None:
        # Exact DO-NOT-SHIP repro kwargs must TypeError (no free surface).
        with self.assertRaises(TypeError):
            budget_mod._seed_rehearsal_copy_from_before(
                self.ws,
                before_relpath=DEFAULT_BUDGET_AFTER_RELPATH,
                rehearsal_relpath=DEFAULT_BUDGET_BEFORE_RELPATH,
                notes="MUTATED",
            )
        self.assertEqual(self.before_path.read_bytes(), self.before_bytes)

    def test_seed_writes_only_rehearsal_and_preserves_before(self) -> None:
        seeded = budget_mod._seed_rehearsal_copy_from_before(self.ws)
        self.assertEqual(self.before_path.read_bytes(), self.before_bytes)
        rehearsal = load_budget_document_nofollow(
            self.ws, DEFAULT_BUDGET_REHEARSAL_RELPATH
        )
        before = load_budget_document_nofollow(
            self.ws, DEFAULT_BUDGET_BEFORE_RELPATH
        )
        self.assertTrue(budget_documents_financially_equal(seeded, before))
        self.assertTrue(budget_documents_financially_equal(rehearsal, before))
        self.assertEqual(seeded.notes, before.notes)

    def test_seed_refuses_hardlink_destination_aliasing_before(self) -> None:
        rehearsal_path = self.ws / DEFAULT_BUDGET_REHEARSAL_RELPATH
        os.link(self.before_path, rehearsal_path)
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod._seed_rehearsal_copy_from_before(self.ws)
        self.assertRegex(str(ctx.exception).lower(), r"hardlink|inode|alias")
        self.assertEqual(self.before_path.read_bytes(), self.before_bytes)


class OnlyWhenProposalCardTests(unittest.TestCase):
    def test_card_fields_target_before_after_evidence_expiry_approval(self) -> None:
        proposal = parse_proposal(json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8")))
        findings = findings_from_fixture_pack(ROOT)
        card = build_proposal_card(proposal, findings=findings, workspace=ROOT)
        payload = card.to_dict()

        self.assertEqual(payload["target"]["path"], proposal.target.path)
        self.assertEqual(payload["target"]["sha256"], proposal.target.sha256)
        self.assertEqual(payload["before_after"]["limit_eur"]["before"], "35.00")
        self.assertEqual(payload["before_after"]["limit_eur"]["after"], "40.00")
        self.assertEqual(
            payload["before_after"]["planned_annual_total_eur"]["before"], "1200.00"
        )
        self.assertEqual(
            payload["before_after"]["planned_annual_total_eur"]["after"], "1205.00"
        )
        self.assertEqual(payload["expires_at_unix"], proposal.expires_at_unix)
        self.assertEqual(payload["approval_method"], APPROVAL_METHOD_LOCAL_TTY)
        self.assertFalse(payload["rehearsal_authoritative"])
        self.assertGreaterEqual(len(payload["evidence"]), 1)
        self.assertEqual(payload["evidence"][0]["finding_id"], findings[0].finding_id)
        self.assertEqual(len(payload["findings"]), len(findings))

        # Finding prose on the card is derived (T13) — never a stored field.
        expected_prose = finding_prose_display_lines(findings[0])
        self.assertEqual(
            card.finding_prose_display_lines()[: len(expected_prose)],
            expected_prose,
        )
        self.assertEqual(
            [entry["field"] for entry in payload["finding_prose"][:3]],
            ["finding_id", "title", "summary"],
        )
        self.assertFalse(hasattr(card, "finding_prose"))
        serialize_finding(findings[0])

    def test_raw_finding_prose_replace_refused_and_cannot_split_verified_savings(
        self,
    ) -> None:
        # P2 repro: replace(card, finding_prose=(...split...)) must not open /
        # emit "verified savings".
        proposal = parse_proposal(json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8")))
        findings = findings_from_fixture_pack(ROOT)
        card = build_proposal_card(proposal, findings=findings, workspace=ROOT)

        with self.assertRaises(TypeError):
            dataclasses.replace(
                card,
                finding_prose=(
                    ("title", "veri"),
                    ("summary", "fied sav"),
                    ("labels[0]", "ings"),
                ),
            )

        # from_dict also refuses raw finding_prose input.
        payload = card.to_dict()
        payload["finding_prose"] = [
            {"field": "title", "text": "veri"},
            {"field": "summary", "text": "fied sav"},
            {"field": "labels", "text": "ings"},
        ]
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            proposal_card_from_dict(payload, proposal=proposal, workspace=ROOT)
        self.assertIn("finding_prose is not accepted", str(ctx.exception))

        # Happy path still derives prose; concatenated display must not form
        # the banned claim (findings gates already enforce this).
        opened = open_proposal_card(
            card, now_unix=1, workspace=ROOT, proposal=proposal
        )
        self.assertEqual(opened.state, ACTIVITY_STATE_CARD_OPENED)
        joined = "".join(text for _name, text in card.finding_prose_display_lines())
        self.assertNotIn("verifiedsavings", joined.replace(" ", "").lower())

    def test_agent_prose_cannot_replace_canonical_args(self) -> None:
        proposal = parse_proposal(json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8")))
        patch = handoff_subscriptions_limit_patch()
        assert_proposal_matches_patch(proposal, patch)
        tampered = parse_proposal(
            {
                **proposal.to_dict(),
                "canonical_arguments": {
                    **proposal.canonical_arguments,
                    "limit_eur_after": "999.00",
                },
            }
        )
        with self.assertRaises(OnlyWhenBudgetError):
            assert_proposal_matches_patch(tampered, patch)
        with self.assertRaises(OnlyWhenBudgetError):
            build_proposal_card(tampered, patch)

    def test_patch_from_proposal_round_trip(self) -> None:
        proposal = parse_proposal(json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8")))
        patch = patch_from_proposal(proposal)
        self.assertEqual(patch.limit_eur_before, Decimal("35.00"))
        self.assertEqual(patch.limit_eur_after, Decimal("40.00"))


class OnlyWhenActivityCardOpenTests(unittest.TestCase):
    def test_opening_card_is_not_verified(self) -> None:
        proposal = parse_proposal(json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8")))
        card = build_proposal_card(proposal)
        view = open_proposal_card(card, now_unix=1)
        self.assertEqual(view.state, ACTIVITY_STATE_CARD_OPENED)
        self.assertTrue(view.card_opened)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))

        verified = activity_view_from_outcome_check_success(
            OutcomeCheckSuccess(
                proposal_id=card.proposal_id,
                verify_receipt_sha256="a" * 64,
            )
        )
        self.assertEqual(verified.state, ACTIVITY_STATE_VERIFIED)
        self.assertTrue(activity_state_is_verified(verified))
        self.assertNotEqual(view.state, verified.state)

    def test_open_refuses_expired_card(self) -> None:
        # P3(a): expires_at_unix <= now_unix refuses.
        proposal = parse_proposal(json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8")))
        card = build_proposal_card(proposal)
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            open_proposal_card(card, now_unix=card.expires_at_unix)
        self.assertIn("expired", str(ctx.exception).lower())
        with self.assertRaises(OnlyWhenBudgetError):
            open_proposal_card(card, now_unix=card.expires_at_unix + 1)
        # Still openable before expiry.
        view = open_proposal_card(card, now_unix=card.expires_at_unix - 1)
        self.assertEqual(view.state, ACTIVITY_STATE_CARD_OPENED)

    def test_verified_requires_outcome_check_success_object(self) -> None:
        # P3(b): no public bool forge API.
        self.assertFalse(
            hasattr(budget_mod, "mark_activity_verified_after_outcome_check")
        )
        with self.assertRaises(OnlyWhenBudgetError):
            activity_view_from_outcome_check_success(True)  # type: ignore[arg-type]
        with self.assertRaises(OnlyWhenBudgetError):
            OutcomeCheckSuccess(
                proposal_id="prop-budget-subs-limit",
                verify_receipt_sha256="not-a-digest",
            )

    def test_constructor_and_replace_cannot_forge_verified(self) -> None:
        # P3: ActivityView(state=verified) / dataclasses.replace without seal.
        proposal = parse_proposal(json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8")))
        card = build_proposal_card(proposal)
        opened = open_proposal_card(card, now_unix=1)

        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            ActivityView(
                schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
                proposal_id=card.proposal_id,
                state=ACTIVITY_STATE_VERIFIED,
                verified=True,
                card_opened=True,
                contract_version=CURRENT_CONTRACT_VERSION,
            )
        self.assertIn("sealed", str(ctx.exception).lower())

        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            dataclasses.replace(
                opened,
                state=ACTIVITY_STATE_VERIFIED,
                verified=True,
            )
        self.assertIn("sealed", str(ctx.exception).lower())

        # Seal minted only via OutcomeCheckSuccess path still works.
        sealed = activity_view_from_outcome_check_success(
            OutcomeCheckSuccess(
                proposal_id=card.proposal_id,
                verify_receipt_sha256="b" * 64,
            )
        )
        self.assertTrue(activity_state_is_verified(sealed))
        # Mismatched seal/proposal via replace still refuses.
        with self.assertRaises(OnlyWhenBudgetError):
            dataclasses.replace(sealed, proposal_id="forged-other-id")

    def test_importing_seal_names_cannot_forge_verified(self) -> None:
        # P3: former marker/dataclass forge path must not work via imports.
        self.assertFalse(hasattr(budget_mod, "_OUTCOME_SEAL_MARKER"))
        proposal = parse_proposal(json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8")))
        card = build_proposal_card(proposal)
        sealed = activity_view_from_outcome_check_success(
            OutcomeCheckSuccess(
                proposal_id=card.proposal_id,
                verify_receipt_sha256="c" * 64,
            )
        )
        real_seal = sealed._outcome_seal
        # Empty instance of the seal type is not registry-backed.
        forged_empty = type(real_seal)()
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            ActivityView(
                schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
                proposal_id=card.proposal_id,
                state=ACTIVITY_STATE_VERIFIED,
                verified=True,
                card_opened=True,
                contract_version=CURRENT_CONTRACT_VERSION,
                _outcome_seal=forged_empty,
            )
        self.assertIn("sealed", str(ctx.exception).lower())
        # Arbitrary object pretending to be a seal also refuses.
        with self.assertRaises(OnlyWhenBudgetError):
            ActivityView(
                schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
                proposal_id=card.proposal_id,
                state=ACTIVITY_STATE_VERIFIED,
                verified=True,
                card_opened=True,
                contract_version=CURRENT_CONTRACT_VERSION,
                _outcome_seal=object(),
            )


class OnlyWhenBudgetFixturePackTests(unittest.TestCase):
    def test_checked_in_rehearsal_starts_at_35(self) -> None:
        rehearsal = parse_budget_document(
            json.loads(REHEARSAL.read_text(encoding="utf-8"))
        )
        self.assertEqual(
            rehearsal.category("subscriptions").limit_eur, Decimal("35.00")
        )
        self.assertEqual(rehearsal.planned_annual_total_eur, Decimal("1200.00"))

    def test_nofollow_load_from_repo_fixtures(self) -> None:
        doc = load_budget_document_nofollow(ROOT, DEFAULT_BUDGET_BEFORE_RELPATH)
        self.assertEqual(doc.category("subscriptions").limit_eur, Decimal("35.00"))


class OnlyWhenBudgetP1SymlinkSwapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        budget = self.ws / "docs" / "onlywhen" / "fixtures" / "budget"
        budget.mkdir(parents=True)
        shutil.copy2(BEFORE, budget / "budget-before.json")
        shutil.copy2(AFTER, budget / "budget-after.json")
        budget_mod._seed_rehearsal_copy_from_before(self.ws)
        self.before_bytes = (
            self.ws / DEFAULT_BUDGET_BEFORE_RELPATH
        ).read_bytes()
        self.external = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.external, ignore_errors=True))

    def _swap_fixtures_to_external(self, workspace: Path) -> Path:
        fixtures = workspace / "docs" / "onlywhen" / "fixtures"
        external_fixtures = self.external / "fixtures"
        shutil.copytree(fixtures, external_fixtures)
        # Plant a marker file that must remain untouched if write is redirected.
        marker = (
            external_fixtures / "budget" / "budget-rehearsal-copy.json"
        )
        marker_before = marker.read_bytes()
        shutil.rmtree(fixtures)
        os.symlink(external_fixtures, fixtures)
        return marker_before

    def test_rehearsal_symlink_swap_does_not_write_external(self) -> None:
        marker_path = (
            self.external / "fixtures" / "budget" / "budget-rehearsal-copy.json"
        )

        def _swap(_ws: Path) -> None:
            self._swap_fixtures_to_external(self.ws)
            self.assertTrue(
                (self.ws / "docs" / "onlywhen" / "fixtures").is_symlink()
            )

        # Capture external marker after swap setup path prepares it mid-call.
        original_hook = budget_mod._after_rehearsal_sources_loaded
        external_bytes_after_swap: dict[str, bytes] = {}

        def _hook(ws: Path) -> None:
            _swap(ws)
            external_bytes_after_swap["bytes"] = (
                self.external
                / "fixtures"
                / "budget"
                / "budget-rehearsal-copy.json"
            ).read_bytes()

        budget_mod._after_rehearsal_sources_loaded = _hook  # type: ignore[method-assign]
        self.addCleanup(
            lambda: setattr(
                budget_mod, "_after_rehearsal_sources_loaded", original_hook
            )
        )

        with self.assertRaises(OnlyWhenBudgetError):
            rehearse_budget_patch_on_copy(self.ws)

        self.assertIn("bytes", external_bytes_after_swap)
        self.assertEqual(
            (
                self.external
                / "fixtures"
                / "budget"
                / "budget-rehearsal-copy.json"
            ).read_bytes(),
            external_bytes_after_swap["bytes"],
        )
        # Real before-file under the original tree must remain unchanged if still
        # reachable; after swap the workspace before path is the external copy.
        self.assertEqual(marker_path.read_bytes(), external_bytes_after_swap["bytes"])

    def test_seed_symlink_swap_does_not_write_external(self) -> None:
        # Fresh workspace without rehearsal leaf so seed must create it.
        ws2 = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(ws2, ignore_errors=True))
        budget = ws2 / "docs" / "onlywhen" / "fixtures" / "budget"
        budget.mkdir(parents=True)
        shutil.copy2(BEFORE, budget / "budget-before.json")
        shutil.copy2(AFTER, budget / "budget-after.json")

        external_bytes_after_swap: dict[str, bytes] = {}
        original_hook = budget_mod._after_rehearsal_sources_loaded

        def _hook(ws: Path) -> None:
            fixtures = ws / "docs" / "onlywhen" / "fixtures"
            external_fixtures = self.external / "seed-fixtures"
            if external_fixtures.exists():
                shutil.rmtree(external_fixtures)
            shutil.copytree(fixtures, external_fixtures)
            # Ensure external rehearsal path exists as a marker target.
            ext_reh = external_fixtures / "budget" / "budget-rehearsal-copy.json"
            if not ext_reh.exists():
                ext_reh.write_text('{"marker":true}\n', encoding="utf-8")
            external_bytes_after_swap["bytes"] = ext_reh.read_bytes()
            shutil.rmtree(fixtures)
            os.symlink(external_fixtures, fixtures)

        budget_mod._after_rehearsal_sources_loaded = _hook  # type: ignore[method-assign]
        self.addCleanup(
            lambda: setattr(
                budget_mod, "_after_rehearsal_sources_loaded", original_hook
            )
        )

        with self.assertRaises(OnlyWhenBudgetError):
            budget_mod._seed_rehearsal_copy_from_before(ws2)

        self.assertEqual(
            (
                self.external
                / "seed-fixtures"
                / "budget"
                / "budget-rehearsal-copy.json"
            ).read_bytes(),
            external_bytes_after_swap["bytes"],
        )


class OnlyWhenBudgetP2CardIntegrationTests(unittest.TestCase):
    @staticmethod
    def _finding_id_needs_save_free_body(finding_id: str) -> bool:
        """True when monthly ``not a savings claim`` would co-occur with id.

        #130 treats ``verified`` / ``guarantee`` / ``promised`` / ``proven`` as
        promissory stems; pairing them with the default observation suffix
        refuses at Finding construction. Card ordered-pair probes still need
        constructible findings, so those ids use the uncertain templates
        (subscription wording, no save stem).
        """
        folded = finding_id.casefold()
        return any(
            stem in folded
            for stem in ("verified", "guarantee", "promised", "proven")
        )

    def _renderer_finding(
        self,
        base,
        *,
        finding_id: str,
        title: Optional[str] = None,
        summary: Optional[str] = None,
        last_label: Optional[str] = None,
        expression: Optional[str] = None,
    ):
        """Build a finding; claim fields default to evidence-derived renderers."""
        save_free = self._finding_id_needs_save_free_body(finding_id)
        if save_free:
            cite0 = base.evidence[0]
            evidence = (cite0,)
            title_v = (
                title
                if title is not None
                else render_finding_title(TITLE_TEMPLATE_UNCERTAIN_MATCH, evidence)
            )
            summary_v = (
                summary
                if summary is not None
                else render_finding_summary(
                    SUMMARY_TEMPLATE_UNCERTAIN_MERCHANT_MATCH, evidence
                )
            )
            if last_label is not None:
                step_label = last_label
            else:
                step_label = STEP_LABEL_UNCERTAIN_MERCHANT_MATCH
            expr = (
                expression
                if expression is not None
                else render_finding_expression(evidence, amount=None)
            )
            calc = CalculationTrace(
                expression=expr,
                result_amount=None,
                result_currency="EUR",
                steps=(
                    CalculationStep(
                        op="note",
                        label=step_label,
                        amount=None,
                        currency="EUR",
                        row_ids=(),
                    ),
                ),
            )
            return make_finding(
                finding_id=finding_id,
                kind=FINDING_KIND_UNCERTAIN_MERCHANT_MATCH,
                certainty=CERTAINTY_UNCERTAIN_MERCHANT_MATCH,
                title=title_v,
                summary=summary_v,
                currency="EUR",
                amount=None,
                evidence=evidence,
                calculation=calc,
                labels=(
                    LABEL_UNCERTAIN_MERCHANT_MATCH,
                    LABEL_ESTIMATE,
                    LABEL_OBSERVATION,
                ),
            )

        title_v = (
            title
            if title is not None
            else render_finding_title(TITLE_TEMPLATE_MONTHLY_OBSERVED, base.evidence)
        )
        summary_v = (
            summary
            if summary is not None
            else render_finding_summary(
                SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION, base.evidence
            )
        )
        steps = list(base.calculation.steps)
        if last_label is not None:
            last = steps[-1]
            steps[-1] = CalculationStep(
                op=last.op,
                label=last_label,
                amount=last.amount,
                currency=last.currency,
                row_ids=last.row_ids,
            )
        else:
            # Rebuild step labels through renderers (template-only).
            rebuilt: list[CalculationStep] = []
            for step in steps:
                if step.op == "addend" and len(step.row_ids) == 1:
                    cite = next(
                        c for c in base.evidence if c.row_id == step.row_ids[0]
                    )
                    label = render_addend_step_label(cite)
                elif step.op == "sum":
                    label = render_sum_step_label(base.evidence)
                else:
                    label = step.label
                rebuilt.append(
                    CalculationStep(
                        op=step.op,
                        label=label,
                        amount=step.amount,
                        currency=step.currency,
                        row_ids=step.row_ids,
                    )
                )
            steps = rebuilt
        expr = (
            expression
            if expression is not None
            else render_finding_expression(
                base.evidence, amount=base.calculation.result_amount
            )
        )
        calc = CalculationTrace(
            expression=expr,
            result_amount=base.calculation.result_amount,
            result_currency=base.calculation.result_currency,
            steps=tuple(steps),
        )
        return make_finding(
            finding_id=finding_id,
            kind=base.kind,
            certainty=base.certainty,
            title=title_v,
            summary=summary_v,
            currency="EUR",
            amount=base.amount,
            evidence=base.evidence,
            calculation=calc,
            labels=(LABEL_OBSERVATION,),
        )

    def test_cross_finding_free_text_step_label_refused(self) -> None:
        # Template-only: free-text step labels refuse with the exact template gate.
        base = findings_from_fixture_pack(ROOT)[0]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._renderer_finding(
                base,
                finding_id="finding-a-step",
                last_label="Verified",
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"calculation\.steps\[\d+\]\.label is not an allowed finding template",
        )

    def test_cross_finding_free_text_title_refused(self) -> None:
        # Template-only: free-text titles refuse with the exact template gate.
        base = findings_from_fixture_pack(ROOT)[0]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._renderer_finding(
                base,
                finding_id="fb-x",
                title="savings",
            )
        self.assertEqual(
            str(ctx.exception).lower(),
            "title is not an allowed finding template",
        )

    def test_cross_finding_free_text_summary_refused(self) -> None:
        # Template-only: free-text summary refuses with the exact template gate.
        base = findings_from_fixture_pack(ROOT)[0]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._renderer_finding(
                base,
                finding_id="other-id",
                summary="savings",
            )
        self.assertEqual(
            str(ctx.exception).lower(),
            "summary is not an allowed finding template",
        )

    def _assert_ordered_pair_gate_reached(
        self, findings: tuple, *, ctx_exception: BaseException
    ) -> None:
        """Prove refusal came from ordered-pair straddle, not co-occurrence.

        After #130 savings co-occurrence, ``verified``+``savings`` ids hit the
        contiguous-window gate first. Use ``verif`` / ``ied-savings`` (and
        optional ``fb-x``) so only ``_finding_ordered_pairs_forbidden_hit``
        fires — assert that helper returns a hit on the card line texts and
        that the card error names the ordered-pair path.
        """
        from runspecimen.onlywhen_findings import (
            _contiguous_window_forbidden_hit,
            _ordered_pairs_forbidden_hit,
        )

        lines: list[tuple[str, str]] = []
        for finding in findings:
            lines.extend(finding_prose_display_lines(finding))
        texts = [text for _field, text in lines]
        self.assertIsNone(
            _contiguous_window_forbidden_hit(texts),
            msg="contiguous window must miss so ordered-pair gate is reached",
        )
        pair_hit = _ordered_pairs_forbidden_hit(texts)
        self.assertIsNotNone(
            pair_hit,
            msg="ordered-pair helper must hit verifiedsavings straddle",
        )
        self.assertEqual(pair_hit, "verified savings")
        err = str(ctx_exception).lower()
        self.assertIn("ordered pair", err)
        self.assertRegex(err, r"forbidden claim|verified savings")

    def test_cross_finding_verified_savings_refused(self) -> None:
        # Live surface: finding_id ordered-pair straddle verif→ied-savings
        # must refuse at build_proposal_card via ordered-pair gate (not
        # co-occurrence). ``verif``+``ied-savings`` skeletons form
        # ``verifiedsavings`` only across the pair boundary.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        finding_a = self._renderer_finding(base, finding_id="verif")
        finding_b = self._renderer_finding(base, finding_id="ied-savings")
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(
                proposal, findings=(finding_a, finding_b), workspace=ROOT
            )
        self._assert_ordered_pair_gate_reached(
            (finding_a, finding_b), ctx_exception=ctx.exception
        )

    def test_cross_finding_ordered_pair_with_intervening_id_refused(self) -> None:
        # Contiguous windows miss verif … fb-x … ied-savings; ordered pairs refuse.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        finding_a = self._renderer_finding(base, finding_id="verif")
        finding_mid = self._renderer_finding(base, finding_id="fb-x")
        finding_b = self._renderer_finding(base, finding_id="ied-savings")
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(
                proposal,
                findings=(finding_a, finding_mid, finding_b),
                workspace=ROOT,
            )
        self._assert_ordered_pair_gate_reached(
            (finding_a, finding_mid, finding_b), ctx_exception=ctx.exception
        )

    def test_cross_finding_ordered_pair_intervening_summary_refused(self) -> None:
        # Distinct from intervening_id: a third finding whose rendered summary
        # sits between the straddling finding_ids in T13 order still refuses.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        finding_a = self._renderer_finding(base, finding_id="verif")
        finding_mid = self._renderer_finding(base, finding_id="bridge-obs")
        finding_b = self._renderer_finding(base, finding_id="ied-savings")
        mid_summary = finding_mid.summary
        self.assertTrue(mid_summary)
        # Prove the mid finding's summary (after bridge-obs id) straddles.
        sequence = (
            finding_prose_display_lines(finding_a)
            + finding_prose_display_lines(finding_mid)
            + finding_prose_display_lines(finding_b)
        )
        texts = [text for _field, text in sequence]
        verif_idx = texts.index("verif")
        savings_idx = texts.index("ied-savings")
        bridge_id_idx = next(
            i
            for i, (_field, text) in enumerate(sequence)
            if _field == "finding_id" and text == "bridge-obs"
        )
        mid_summary_idx = next(
            i
            for i, (_field, text) in enumerate(sequence)
            if (
                _field == "summary"
                and text == mid_summary
                and i > bridge_id_idx
                and i < savings_idx
            )
        )
        self.assertLess(verif_idx, bridge_id_idx)
        self.assertLess(bridge_id_idx, mid_summary_idx)
        self.assertLess(mid_summary_idx, savings_idx)
        self.assertNotEqual(finding_mid.finding_id, "fb-x")
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(
                proposal,
                findings=(finding_a, finding_mid, finding_b),
                workspace=ROOT,
            )
        self._assert_ordered_pair_gate_reached(
            (finding_a, finding_mid, finding_b), ctx_exception=ctx.exception
        )

    def test_cross_finding_reverse_order_ordered_pairs_refused(self) -> None:
        # Both-direction ordered pairs: ied-savings then later verif still
        # straddles ``verifiedsavings`` (pair helper is order-agnostic on
        # indices).
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        finding_a = self._renderer_finding(base, finding_id="ied-savings")
        finding_b = self._renderer_finding(base, finding_id="verif")
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(
                proposal, findings=(finding_a, finding_b), workspace=ROOT
            )
        self._assert_ordered_pair_gate_reached(
            (finding_a, finding_b), ctx_exception=ctx.exception
        )

    def test_cross_finding_card_joint_skeleton_still_refuses(self) -> None:
        # Card joint skeleton remains fail-closed on split claim lines even
        # though Finding claim fields are template-only at construction.
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod._assert_card_rendered_claim_skeleton(
                (("title", "Verified"), ("summary", "savings"))
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"forbidden claim|verified savings|joint|ordered pair",
        )

    def test_renderer_findings_build_proposal_card(self) -> None:
        # Happy path: two renderer-built findings still open on a card.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        finding_a = self._renderer_finding(base, finding_id="finding-a")
        finding_b = self._renderer_finding(base, finding_id="finding-b")
        card = build_proposal_card(
            proposal, findings=(finding_a, finding_b), workspace=ROOT
        )
        self.assertEqual(len(card.findings), 2)
        opened = open_proposal_card(
            card, now_unix=1, workspace=ROOT, proposal=proposal
        )
        self.assertEqual(opened.state, ACTIVITY_STATE_CARD_OPENED)

    def test_reconstruction_refuses_fabricated_citation(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        findings = findings_from_fixture_pack(ROOT)
        card = build_proposal_card(proposal, findings=findings, workspace=ROOT)

        # Stale-digest path: findings stay structurally valid so reconstruction
        # reaches ``_assert_card_evidence_digests`` (not an earlier validator).
        payload = card.to_dict()
        payload.pop("finding_prose", None)
        payload["evidence"] = [
            {
                "finding_id": findings[0].finding_id,
                "content_sha256": "0" * 64,
            }
        ]
        digest_calls = {"n": 0}
        real_digest = budget_mod._assert_card_evidence_digests

        def _counting_digest(findings_arg, evidence_raw):  # noqa: ANN001
            digest_calls["n"] += 1
            return real_digest(findings_arg, evidence_raw)

        budget_mod._assert_card_evidence_digests = (  # type: ignore[method-assign]
            _counting_digest
        )
        try:
            with self.assertRaises(OnlyWhenBudgetError) as ctx:
                proposal_card_from_dict(
                    payload, proposal=proposal, workspace=ROOT
                )
            self.assertGreaterEqual(digest_calls["n"], 1)
            self.assertRegex(
                str(ctx.exception).lower(),
                r"digest|stale|fabricat",
            )
            # Prove the refusal is digest-gate-specific: a no-op digest check
            # lets this structurally-valid stale payload reconstruct (so the
            # assertRaises above would fail if digests were not enforced).
            budget_mod._assert_card_evidence_digests = (  # type: ignore[method-assign]
                lambda *_a, **_k: None
            )
            card_noop = proposal_card_from_dict(
                payload, proposal=proposal, workspace=ROOT
            )
            self.assertEqual(
                card_noop.findings[0].finding_id, findings[0].finding_id
            )
        finally:
            budget_mod._assert_card_evidence_digests = (  # type: ignore[method-assign]
                real_digest
            )

        # Even with matching fresh digests, binding must refuse unknown row.
        payload2 = card.to_dict()
        payload2.pop("finding_prose", None)
        f0 = payload2["findings"][0]
        orig = f0["evidence"][0]["row_id"]
        f0["evidence"][0] = dict(f0["evidence"][0])
        f0["evidence"][0]["row_id"] = "charge-999"
        for step in f0["calculation"]["steps"]:
            if "row_ids" in step:
                step["row_ids"] = [
                    "charge-999" if rid == orig else rid for rid in step["row_ids"]
                ]
        # Recompute digests as an attacker who updates them.
        forged = finding_from_dict(f0)
        payload2["findings"][0] = serialize_finding(forged)
        payload2["evidence"] = [
            {
                "finding_id": forged.finding_id,
                "content_sha256": budget_mod._finding_content_digest(forged),
            }
        ]
        with self.assertRaises(OnlyWhenBudgetError) as ctx2:
            proposal_card_from_dict(payload2, proposal=proposal, workspace=ROOT)
        self.assertRegex(str(ctx2.exception).lower(), r"binding|unknown|evidence")

    def test_currency_required_in_canonical_args_and_eur_only(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        patch = handoff_subscriptions_limit_patch()
        self.assertIn("currency", patch.canonical_arguments())
        self.assertEqual(patch.canonical_arguments()["currency"], "EUR")
        assert_proposal_matches_patch(proposal, patch)

        with self.assertRaises(OnlyWhenBudgetError):
            TypedBudgetPatch(
                schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
                category_id="subscriptions",
                currency="USD",
                limit_eur_before=HANDOFF_LIMIT_EUR_BEFORE,
                limit_eur_after=HANDOFF_LIMIT_EUR_AFTER,
                planned_annual_total_eur_before=HANDOFF_ANNUAL_EUR_BEFORE,
                planned_annual_total_eur_after=HANDOFF_ANNUAL_EUR_AFTER,
                contract_version=CURRENT_CONTRACT_VERSION,
            )

        # Missing currency in proposal args refuses (no silent EUR default).
        raw = proposal.to_dict()
        args = dict(raw["canonical_arguments"])
        args.pop("currency", None)
        raw["canonical_arguments"] = args
        stripped = parse_proposal(raw)
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            patch_from_proposal(stripped)
        self.assertIn("currency", str(ctx.exception).lower())

    def test_sub_cent_money_refused(self) -> None:
        payload = handoff_subscriptions_limit_patch().to_dict()
        payload["limit_eur_after"] = "40.004"
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            parse_typed_budget_patch(payload)
        self.assertRegex(str(ctx.exception).lower(), r"cent|sub-cent|exact")

    def test_signed_zero_money_refused(self) -> None:
        # P3: Decimal("-0.00") == 0 but is_signed(); match findings gate.
        for raw in ("-0.00", "-0.0", "-0"):
            with self.assertRaises(OnlyWhenBudgetError, msg=raw) as ctx:
                budget_mod._require_money(raw, "limit_eur")
            self.assertIn("signed zero", str(ctx.exception).lower())
            with self.assertRaises(OnlyWhenBudgetError, msg=raw):
                budget_mod._require_money(Decimal(raw), "limit_eur")
        payload = handoff_subscriptions_limit_patch().to_dict()
        payload["limit_eur_before"] = "-0.00"
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            parse_typed_budget_patch(payload)
        self.assertIn("signed zero", str(ctx.exception).lower())


class OnlyWhenBudgetP3RehearsalCardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        budget = self.ws / "docs" / "onlywhen" / "fixtures" / "budget"
        budget.mkdir(parents=True)
        shutil.copy2(BEFORE, budget / "budget-before.json")
        shutil.copy2(AFTER, budget / "budget-after.json")
        budget_mod._seed_rehearsal_copy_from_before(self.ws)
        self.rehearsal_path = self.ws / DEFAULT_BUDGET_REHEARSAL_RELPATH
        self.before_bytes = (
            self.ws / DEFAULT_BUDGET_BEFORE_RELPATH
        ).read_bytes()

    def test_stale_rehearsal_financially_diverged_refused(self) -> None:
        # Divergent copy: same patch-before money shape but extra category.
        stale = json.loads(self.rehearsal_path.read_text(encoding="utf-8"))
        stale["categories"] = list(stale["categories"]) + [
            {"id": "other", "label": "Other", "limit_eur": "10.00"}
        ]
        self.rehearsal_path.write_text(
            json.dumps(stale, indent=2) + "\n", encoding="utf-8"
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            rehearse_budget_patch_on_copy(self.ws)
        self.assertRegex(str(ctx.exception).lower(), r"stale|divergent|financial")
        self.assertEqual(
            (self.ws / DEFAULT_BUDGET_BEFORE_RELPATH).read_bytes(),
            self.before_bytes,
        )

    def test_before_after_patch_conflict_refused(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        card = build_proposal_card(proposal)
        payload = card.to_dict()
        payload.pop("finding_prose", None)
        payload["patch"] = handoff_subscriptions_limit_patch().to_dict()
        payload["patch"]["limit_eur_after"] = "999.00"
        # before_after still shows 40.00 from to_dict().
        self.assertEqual(payload["before_after"]["limit_eur"]["after"], "40.00")
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            proposal_card_from_dict(payload, proposal=proposal)
        self.assertRegex(
            str(ctx.exception).lower(),
            r"before_after|conflict|match",
        )

    def test_missing_before_after_with_diverging_patch_refused(self) -> None:
        # P3: omit before_after and set patch after=999 — must not reconstruct.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        card = build_proposal_card(proposal)
        payload = card.to_dict()
        payload.pop("finding_prose", None)
        payload.pop("before_after", None)
        payload["patch"] = handoff_subscriptions_limit_patch().to_dict()
        payload["patch"]["limit_eur_after"] = "999.00"
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            proposal_card_from_dict(payload, proposal=proposal)
        self.assertIn("before_after", str(ctx.exception).lower())

    def test_before_after_missing_currency_refused(self) -> None:
        # P3: no silent EUR default (parity with patch_from_proposal).
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        card = build_proposal_card(proposal)
        payload = card.to_dict()
        payload.pop("finding_prose", None)
        before_after = dict(payload["before_after"])
        before_after.pop("currency", None)
        payload["before_after"] = before_after
        # Drop patch so reconstruction goes through _patch_from_before_after only.
        payload.pop("patch", None)
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            proposal_card_from_dict(payload, proposal=proposal)
        self.assertRegex(str(ctx.exception).lower(), r"currency")

    def test_byte_limit_refuses_before_mutation(self) -> None:
        # Allow every fixture read, but inflate only the pre-write encoding of
        # the updated payload past byte_limit so mutation never starts.
        after_size = (self.ws / DEFAULT_BUDGET_AFTER_RELPATH).stat().st_size
        before_size = (self.ws / DEFAULT_BUDGET_BEFORE_RELPATH).stat().st_size
        reh_size = self.rehearsal_path.stat().st_size
        limit = max(after_size, before_size, reh_size)
        real_encode = budget_mod._budget_json_bytes

        def _inflate(payload: dict) -> bytes:
            data = real_encode(payload)
            if str(payload.get("planned_annual_total_eur")) == "1205.00":
                return data + (b"#" * (limit + 32 - len(data)))
            return data

        budget_mod._budget_json_bytes = _inflate  # type: ignore[method-assign]
        self.addCleanup(
            lambda: setattr(budget_mod, "_budget_json_bytes", real_encode)
        )
        before_reh = self.rehearsal_path.read_bytes()
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            rehearse_budget_patch_on_copy(self.ws, byte_limit=limit)
        self.assertIn("before mutation", str(ctx.exception).lower())
        self.assertEqual(self.rehearsal_path.read_bytes(), before_reh)
        self.assertEqual(
            (self.ws / DEFAULT_BUDGET_BEFORE_RELPATH).read_bytes(),
            self.before_bytes,
        )


class OnlyWhenBudgetPr133ClosureTests(unittest.TestCase):
    """Regression gates for confirmed PR #133 budget findings."""

    _LEAK_AMOUNTS = ("12.00", "1.00", "999.00")

    def _assert_amount_free_exception(self, exc: BaseException) -> None:
        self.assertIsNone(exc.__cause__)
        context_text = "" if exc.__context__ is None else str(exc.__context__)
        formatted = "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )
        for amount in self._LEAK_AMOUNTS:
            self.assertNotIn(amount, str(exc))
            self.assertNotIn(amount, context_text)
            self.assertNotIn(amount, formatted)

    @staticmethod
    def _arithmetic_mismatch_finding_dict() -> dict:
        from runspecimen.onlywhen_findings import finding_from_dict as _ffd

        base = findings_from_fixture_pack(ROOT)[0]
        raw = serialize_finding(base)
        raw["calculation"] = json.loads(json.dumps(raw["calculation"]))
        for step in raw["calculation"]["steps"]:
            if step.get("row_ids") == ["charge-1"] or step.get("amount") == "12.00":
                step["amount"] = "1.00"
                break
        else:
            raw["calculation"]["steps"][0]["amount"] = "1.00"
        # Confirm the findings gate still refuses the mismatch with
        # amount-free wording (#130): addend + cited evidence amount, no
        # arithmetic literals echoed in the probe message.
        try:
            _ffd(raw)
        except OnlyWhenFindingError as probe:
            probe_msg = str(probe).lower()
        else:
            raise AssertionError("expected OnlyWhenFindingError from mismatch JSON")
        if "addend" not in probe_msg or "cited evidence amount" not in probe_msg:
            raise AssertionError(f"expected addend mismatch probe, got {probe_msg!r}")
        if re.search(r"\d+\.\d{2}", probe_msg):
            raise AssertionError(
                f"expected amount-free mismatch probe, got {probe_msg!r}"
            )
        return raw

    def test_p2a_alt_charges_source_not_operator_selected(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        raw = serialize_finding(base)
        raw["evidence"] = [dict(e) for e in raw["evidence"]]
        for cite in raw["evidence"]:
            cite["source_relpath"] = (
                "docs/onlywhen/fixtures/statements/alt-charges.csv"
            )
        from runspecimen.onlywhen_findings import finding_from_dict

        alt_finding = finding_from_dict(raw)
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(
                proposal, findings=(alt_finding,), workspace=ROOT
            )
        msg = str(ctx.exception).lower()
        self.assertRegex(msg, r"operator-selected|not operator")
        self.assertNotRegex(str(ctx.exception), r"\d+\.\d{2}")

    def test_p2a_bind_error_omits_amounts(self) -> None:
        # Force amount-mismatch bind path; card wrapper must not echo money
        # on the message, __cause__, __context__, or formatted traceback.
        # Seal evidence_hashes to the mutated bytes so hash check passes and
        # the bind amount-mismatch path is what refuses.
        ws = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(ws, ignore_errors=True))
        stmt = ws / "docs" / "onlywhen" / "fixtures" / "statements"
        stmt.mkdir(parents=True)
        csv_text = (
            ROOT / "docs/onlywhen/fixtures/statements/november-charges.csv"
        ).read_text(encoding="utf-8")
        mutated = csv_text.replace("12.00", "999.00", 1)
        mutated_bytes = mutated.encode("utf-8")
        (stmt / "november-charges.csv").write_bytes(mutated_bytes)
        raw_proposal = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw_proposal["evidence_hashes"] = {
            "november-charges.csv": hashlib.sha256(mutated_bytes).hexdigest()
        }
        proposal = parse_proposal(raw_proposal)
        finding = findings_from_fixture_pack(ROOT)[0]
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(
                proposal, findings=(finding,), workspace=ws
            )
        exc = ctx.exception
        err = str(exc)
        self.assertIn("amount mismatch", err.lower())
        self.assertNotIn("999.00", err)
        self.assertNotIn("12.00", err)
        self.assertNotRegex(err, r"cited\s+\d")
        self.assertIsNone(exc.__cause__)
        context_text = "" if exc.__context__ is None else str(exc.__context__)
        self.assertNotIn("999.00", context_text)
        self.assertNotIn("12.00", context_text)
        formatted = "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )
        self.assertNotIn("999.00", formatted)
        self.assertNotIn("12.00", formatted)

    def test_p2_evidence_hashes_refuse_changed_csv_same_amounts(self) -> None:
        # Sealed evidence_hashes must match nofollow-loaded bytes; a CSV with
        # identical amounts but different bytes must refuse (fails on 6484176).
        ws = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(ws, ignore_errors=True))
        stmt = ws / "docs" / "onlywhen" / "fixtures" / "statements"
        stmt.mkdir(parents=True)
        csv_text = (
            ROOT / "docs/onlywhen/fixtures/statements/november-charges.csv"
        ).read_text(encoding="utf-8")
        (stmt / "november-charges.csv").write_text(
            csv_text + "\n", encoding="utf-8"
        )
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        sealed = proposal.evidence_hashes["november-charges.csv"]
        self.assertEqual(
            sealed,
            hashlib.sha256(
                (
                    ROOT / "docs/onlywhen/fixtures/statements/november-charges.csv"
                ).read_bytes()
            ).hexdigest(),
        )
        finding = findings_from_fixture_pack(ROOT)[0]
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(
                proposal, findings=(finding,), workspace=ws
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"evidence_hashes|does not match sealed",
        )

    def test_p2_stale_evidence_index_cannot_bypass_sealed_csv_bytes(self) -> None:
        # On 38740ee: cache finding+index from CSV A, change a merchant, seal
        # proposal to CSV B's digest, pass workspace+cached index → digest
        # matched B while citations validated against A's index. Index alone
        # also skipped digest verification. Fail closed now.
        from runspecimen.onlywhen_budget import _load_evidence_index_for_sources

        ws = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(ws, ignore_errors=True))
        stmt = ws / "docs" / "onlywhen" / "fixtures" / "statements"
        stmt.mkdir(parents=True)
        source = "docs/onlywhen/fixtures/statements/november-charges.csv"
        csv_text = (
            ROOT / "docs/onlywhen/fixtures/statements/november-charges.csv"
        ).read_text(encoding="utf-8")
        (stmt / "november-charges.csv").write_text(csv_text, encoding="utf-8")
        finding = findings_from_fixture_pack(ROOT)[0]
        cached_index = _load_evidence_index_for_sources(
            ws, [source], byte_limit=1024 * 1024
        )
        mutated = csv_text.replace("Cafe Alba", "Cafe StaleIndex", 1)
        mutated_bytes = mutated.encode("utf-8")
        (stmt / "november-charges.csv").write_bytes(mutated_bytes)
        raw_proposal = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw_proposal["evidence_hashes"] = {
            "november-charges.csv": hashlib.sha256(mutated_bytes).hexdigest()
        }
        proposal = parse_proposal(raw_proposal)
        with self.assertRaises(OnlyWhenBudgetError) as ctx_ws:
            build_proposal_card(
                proposal,
                findings=(finding,),
                workspace=ws,
                evidence_index=cached_index,
            )
        self.assertRegex(
            str(ctx_ws.exception).lower(),
            r"evidence_index|does not match sealed",
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx_idx:
            build_proposal_card(
                proposal,
                findings=(finding,),
                evidence_index=cached_index,
            )
        self.assertRegex(
            str(ctx_idx.exception).lower(),
            r"requires workspace",
        )

    def test_p2_card_claim_check_near_linear_for_300_lines(self) -> None:
        # Cubic window loop on 6484176 took ~33s for 300 lines; near-linear
        # joint helpers must finish well under a few seconds.
        lines = [
            (f"f{i}", f"observation note line number {i} about dining")
            for i in range(300)
        ]
        t0 = time.perf_counter()
        budget_mod._assert_card_rendered_claim_skeleton(lines)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 2.0, f"claim check too slow: {elapsed:.3f}s")

    def test_p3_typed_budget_patch_direct_construction_enforces_schema(self) -> None:
        # Direct TypedBudgetPatch(schema_version=999) skipped parser on 6484176.
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            TypedBudgetPatch(
                schema_version=999,
                category_id="subscriptions",
                currency="EUR",
                limit_eur_before=HANDOFF_LIMIT_EUR_BEFORE,
                limit_eur_after=HANDOFF_LIMIT_EUR_AFTER,
                planned_annual_total_eur_before=HANDOFF_ANNUAL_EUR_BEFORE,
                planned_annual_total_eur_after=HANDOFF_ANNUAL_EUR_AFTER,
                contract_version=CURRENT_CONTRACT_VERSION,
            )
        self.assertRegex(str(ctx.exception).lower(), r"schema_version|unsupported")

    def test_p3_typed_budget_patch_direct_construction_enforces_contract(self) -> None:
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            TypedBudgetPatch(
                schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
                category_id="subscriptions",
                currency="EUR",
                limit_eur_before=HANDOFF_LIMIT_EUR_BEFORE,
                limit_eur_after=HANDOFF_LIMIT_EUR_AFTER,
                planned_annual_total_eur_before=HANDOFF_ANNUAL_EUR_BEFORE,
                planned_annual_total_eur_after=HANDOFF_ANNUAL_EUR_AFTER,
                contract_version=CURRENT_CONTRACT_VERSION + 99,
            )
        self.assertIn("contract_version", str(ctx.exception).lower())

    def test_p3_typed_budget_patch_direct_construction_enforces_category(self) -> None:
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            TypedBudgetPatch(
                schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
                category_id="",
                currency="EUR",
                limit_eur_before=HANDOFF_LIMIT_EUR_BEFORE,
                limit_eur_after=HANDOFF_LIMIT_EUR_AFTER,
                planned_annual_total_eur_before=HANDOFF_ANNUAL_EUR_BEFORE,
                planned_annual_total_eur_after=HANDOFF_ANNUAL_EUR_AFTER,
                contract_version=CURRENT_CONTRACT_VERSION,
            )
        self.assertIn("category_id", str(ctx.exception).lower())

    def test_p3_card_claim_maps_allowlist_and_length_distinctly(self) -> None:
        # 6484176 mapped every FindingError to forbidden-claim language.
        allow_err = OnlyWhenFindingError(
            "card.finding_prose contains disallowed character '\\x01' "
            "(U+0001) after NFKC; free-text prose allows only ASCII; got 1.00"
        )
        length_err = OnlyWhenFindingError(
            "card.finding_prose exceeds max length 16384 characters; saw 999.00"
        )

        def _boom_allow(*_a, **_k):  # noqa: ANN001
            raise allow_err

        real = budget_mod.assert_user_visible_finding_text
        budget_mod.assert_user_visible_finding_text = _boom_allow  # type: ignore[method-assign]
        self.addCleanup(
            lambda: setattr(budget_mod, "assert_user_visible_finding_text", real)
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx_a:
            budget_mod._assert_card_rendered_claim_skeleton(
                (("title", "Observation"),)
            )
        msg_a = str(ctx_a.exception).lower()
        self.assertIn("allowlist", msg_a)
        self.assertNotIn("forbidden claim", msg_a)
        self._assert_amount_free_exception(ctx_a.exception)

        def _boom_len(*_a, **_k):  # noqa: ANN001
            raise length_err

        budget_mod.assert_user_visible_finding_text = _boom_len  # type: ignore[method-assign]
        with self.assertRaises(OnlyWhenBudgetError) as ctx_l:
            budget_mod._assert_card_rendered_claim_skeleton(
                (("title", "Observation"),)
            )
        msg_l = str(ctx_l.exception).lower()
        self.assertIn("max length", msg_l)
        self.assertNotIn("forbidden claim", msg_l)
        self._assert_amount_free_exception(ctx_l.exception)

    def test_p3_json_integer_signed_zero_refused_on_load(self) -> None:
        # json.loads turns JSON -0 into int 0; string '-0' already refuses.
        ws = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(ws, ignore_errors=True))
        rel = "docs/onlywhen/fixtures/budget/budget-negzero.json"
        path = ws / rel
        path.parent.mkdir(parents=True)
        path.write_text(
            "{\n"
            '  "schema": "onlywhen.budget.fixture.v1",\n'
            '  "currency": "EUR",\n'
            '  "planned_annual_total_eur": "1200.00",\n'
            '  "categories": [\n'
            "    {\n"
            '      "id": "subscriptions",\n'
            '      "label": "Subscriptions",\n'
            '      "limit_eur": -0\n'
            "    }\n"
            "  ],\n"
            '  "notes": "signed-zero-probe"\n'
            "}\n",
            encoding="utf-8",
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            load_budget_document_nofollow(ws, rel)
        self.assertRegex(str(ctx.exception).lower(), r"signed zero")

    def test_p3_canonical_equality_rejects_scientific_notation_asymmetry(self) -> None:
        # On 38740ee: Decimal equality accepted '4E1' vs '40.00' on
        # reconstruct while assert_proposal_matches_patch refused at build.
        raw = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw["canonical_arguments"] = dict(raw["canonical_arguments"])
        raw["canonical_arguments"]["limit_eur_after"] = "4E1"
        proposal = parse_proposal(raw)
        typed = TypedBudgetPatch(
            schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
            category_id="subscriptions",
            currency="EUR",
            limit_eur_before=HANDOFF_LIMIT_EUR_BEFORE,
            limit_eur_after=HANDOFF_LIMIT_EUR_AFTER,
            planned_annual_total_eur_before=HANDOFF_ANNUAL_EUR_BEFORE,
            planned_annual_total_eur_after=HANDOFF_ANNUAL_EUR_AFTER,
            contract_version=CURRENT_CONTRACT_VERSION,
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx_build:
            assert_proposal_matches_patch(proposal, typed)
        self.assertIn("canonical_arguments", str(ctx_build.exception).lower())
        with self.assertRaises(OnlyWhenBudgetError) as ctx_recon:
            budget_mod._assert_card_matches_sealed_proposal(
                proposal=proposal,
                proposal_id=proposal.proposal_id,
                proposal_revision=proposal.revision,
                target_path=proposal.target.path,
                target_sha256=proposal.target.sha256,
                typed=typed,
                expires_at_unix=proposal.expires_at_unix,
                operation=proposal.operation,
                contract_version=proposal.contract_version,
            )
        self.assertRegex(
            str(ctx_recon.exception).lower(),
            r"must match sealed|canonical",
        )

    def test_p3_open_proposal_card_caps_findings_count(self) -> None:
        # Cap must refuse oversized finding tuples (quadratic concat path).
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        # Hard-code past the card findings cap (64); do not read the constant
        # so this test still fails closed against 38740ee (no constant yet).
        oversized = tuple([base] * 65)
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(
                proposal, findings=oversized, workspace=ROOT
            )
        self.assertRegex(str(ctx.exception).lower(), r"findings exceeds max")
        # Opening path: bypass ``ProposalCard.__post_init__`` and verify
        # ``open_proposal_card`` itself enforces the same cap.
        card_ok = build_proposal_card(
            proposal, findings=(base,), workspace=ROOT
        )
        object.__setattr__(card_ok, "findings", oversized)
        with self.assertRaises(OnlyWhenBudgetError) as ctx_open:
            open_proposal_card(
                card_ok, now_unix=1, workspace=ROOT, proposal=proposal
            )
        self.assertRegex(str(ctx_open.exception).lower(), r"findings exceeds max")

    def test_p3_rehearsal_authoritative_requires_strict_bool(self) -> None:
        # On 38740ee: bool([]) / bool(None) became False silently.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        card = build_proposal_card(proposal)
        payload = card.to_dict()
        payload.pop("finding_prose", None)
        for bad in ([], None, 0, "false"):
            tainted = dict(payload)
            tainted["rehearsal_authoritative"] = bad
            with self.assertRaises(OnlyWhenBudgetError) as ctx:
                proposal_card_from_dict(tainted, proposal=proposal)
            self.assertIn("rehearsal_authoritative", str(ctx.exception).lower())
            self.assertIn("bool", str(ctx.exception).lower())
        ok = dict(payload)
        ok["rehearsal_authoritative"] = False
        rebuilt = proposal_card_from_dict(ok, proposal=proposal)
        self.assertIs(rebuilt.rehearsal_authoritative, False)

    def test_p3_oversized_json_integer_maps_to_budget_error(self) -> None:
        # Digit limit is enforced before int(); amount-free even if the
        # runtime int digit limit is raised/disabled (3.9+).
        huge = "1" * 5000
        prior = None
        if hasattr(sys, "set_int_max_str_digits"):
            prior = sys.get_int_max_str_digits()
            sys.set_int_max_str_digits(0)  # unlimited — must still refuse
        try:
            try:
                budget_mod._loads_budget_json(f'{{"n": {huge}}}')
            except OnlyWhenBudgetError as exc:
                err = str(exc)
                self.assertRegex(err.lower(), r"json integer|conversion limits")
                self.assertNotIn(huge[:32], err)
                self.assertNotIn("Exceeds the limit", err)
            except ValueError as exc:
                self.fail(f"uncaught ValueError from JSON int parse: {exc}")
            else:
                self.fail("expected OnlyWhenBudgetError for oversized JSON integer")
            # Amount-free quantize path for a huge Decimal.
            with self.assertRaises(OnlyWhenBudgetError) as ctx_q:
                budget_mod._quantize_money(Decimal(huge))
            qerr = str(ctx_q.exception)
            self.assertRegex(qerr.lower(), r"invalid money|cent amount|finite")
            self.assertNotIn(huge[:32], qerr)
        finally:
            if prior is not None:
                sys.set_int_max_str_digits(prior)

    def test_p2b_build_refuses_fabricated_citation(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        raw = serialize_finding(base)
        orig = raw["evidence"][0]["row_id"]
        raw["evidence"] = [dict(e) for e in raw["evidence"]]
        raw["evidence"][0]["row_id"] = "charge-FABRICATED"
        for step in raw["calculation"]["steps"]:
            if "row_ids" in step:
                step["row_ids"] = [
                    "charge-FABRICATED" if rid == orig else rid
                    for rid in step["row_ids"]
                ]
        from runspecimen.onlywhen_findings import finding_from_dict

        forged = finding_from_dict(raw)
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(proposal, findings=(forged,), workspace=ROOT)
        self.assertRegex(
            str(ctx.exception).lower(),
            r"binding|unknown|evidence",
        )

    def test_p2c_reconstruction_binds_money_and_expiry_to_sealed_proposal(
        self,
    ) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        card = build_proposal_card(proposal)
        payload = card.to_dict()
        payload.pop("finding_prose", None)

        money = dict(payload)
        money["before_after"] = dict(payload["before_after"])
        money["before_after"]["limit_eur"] = dict(
            payload["before_after"]["limit_eur"]
        )
        money["before_after"]["limit_eur"]["after"] = "99.00"
        money["patch"] = handoff_subscriptions_limit_patch().to_dict()
        money["patch"]["limit_eur_after"] = "99.00"
        with self.assertRaises(OnlyWhenBudgetError) as ctx_money:
            proposal_card_from_dict(money, proposal=proposal)
        self.assertRegex(
            str(ctx_money.exception).lower(),
            r"sealed proposal|money|match",
        )

        expiry = dict(payload)
        expiry["expires_at_unix"] = payload["expires_at_unix"] + 99_999
        with self.assertRaises(OnlyWhenBudgetError) as ctx_exp:
            proposal_card_from_dict(expiry, proposal=proposal)
        self.assertRegex(
            str(ctx_exp.exception).lower(),
            r"expires_at_unix|sealed proposal",
        )

        # Happy path still reconstructs when sealed values match.
        rebuilt = proposal_card_from_dict(payload, proposal=proposal)
        self.assertEqual(rebuilt.patch.limit_eur_after, HANDOFF_LIMIT_EUR_AFTER)
        self.assertEqual(rebuilt.expires_at_unix, proposal.expires_at_unix)

    def test_p2d_duplicate_category_id_refused_on_document_and_parse(
        self,
    ) -> None:
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod.BudgetDocument(
                schema=budget_mod.SCHEMA_KIND_BUDGET_DOCUMENT,
                currency="EUR",
                planned_annual_total_eur=Decimal("1200.00"),
                categories=(
                    budget_mod.BudgetCategory(
                        "subscriptions", "Subs", Decimal("35.00")
                    ),
                    budget_mod.BudgetCategory(
                        "subscriptions", "Dup", Decimal("99.00")
                    ),
                ),
                notes="x",
            )
        self.assertIn("duplicate", str(ctx.exception).lower())

        raw = json.loads(BEFORE.read_text(encoding="utf-8"))
        raw["categories"] = list(raw["categories"]) + [
            {
                "id": "subscriptions",
                "label": "Dup",
                "limit_eur": "99.00",
            }
        ]
        with self.assertRaises(OnlyWhenBudgetError) as ctx_parse:
            parse_budget_document(raw)
        self.assertIn("duplicate", str(ctx_parse.exception).lower())

    def test_p3_duplicate_json_keys_refused_on_budget_load(self) -> None:
        ws = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(ws, ignore_errors=True))
        budget = ws / "docs" / "onlywhen" / "fixtures" / "budget"
        budget.mkdir(parents=True)
        # Second planned_annual_total_eur must not silently win.
        (budget / "budget-before.json").write_text(
            "{\n"
            '  "schema": "onlywhen.budget.fixture.v1",\n'
            '  "currency": "EUR",\n'
            '  "planned_annual_total_eur": "1200.00",\n'
            '  "planned_annual_total_eur": "9999.00",\n'
            '  "categories": [{"id": "subscriptions", "label": "S", '
            '"limit_eur": "35.00"}],\n'
            '  "notes": "dup"\n'
            "}\n",
            encoding="utf-8",
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            load_budget_document_nofollow(
                ws, "docs/onlywhen/fixtures/budget/budget-before.json"
            )
        self.assertIn("duplicate", str(ctx.exception).lower())

    def test_p3_reconstruct_finding_from_dict_amount_free(self) -> None:
        # proposal_card_from_dict wraps finding_from_dict (~1724).
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        card = build_proposal_card(
            proposal,
            findings=findings_from_fixture_pack(ROOT),
            workspace=ROOT,
        )
        payload = card.to_dict()
        payload.pop("finding_prose", None)
        payload["findings"] = [self._arithmetic_mismatch_finding_dict()]
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            proposal_card_from_dict(payload, proposal=proposal, workspace=ROOT)
        self.assertIn("failed findings validators", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)

    def test_p3_build_finding_from_dict_amount_free(self) -> None:
        # build_proposal_card wraps finding_from_dict (~1576).
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        finding = findings_from_fixture_pack(ROOT)[0]
        leak = OnlyWhenFindingError(
            "calculation addend amount for 'charge-1' must equal cited "
            "evidence amount (got 1.00 != 12.00)"
        )

        def _boom(_raw):  # noqa: ANN001
            raise leak

        real = budget_mod.finding_from_dict
        budget_mod.finding_from_dict = _boom  # type: ignore[method-assign]
        self.addCleanup(lambda: setattr(budget_mod, "finding_from_dict", real))
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(proposal, findings=(finding,), workspace=ROOT)
        self.assertIn("failed findings validators", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)

    def test_p3_proposal_card_init_finding_from_dict_amount_free(self) -> None:
        # ProposalCard.__post_init__ wraps finding_from_dict (~534).
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        finding = findings_from_fixture_pack(ROOT)[0]
        patch = handoff_subscriptions_limit_patch()
        leak = OnlyWhenFindingError(
            "calculation addend amount for 'charge-1' must equal cited "
            "evidence amount (got 1.00 != 12.00); also 999.00"
        )

        def _boom(_raw):  # noqa: ANN001
            raise leak

        real = budget_mod.finding_from_dict
        budget_mod.finding_from_dict = _boom  # type: ignore[method-assign]
        self.addCleanup(lambda: setattr(budget_mod, "finding_from_dict", real))
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            ProposalCard(
                schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
                proposal_id=proposal.proposal_id,
                proposal_revision=proposal.revision,
                target_path=proposal.target.path,
                target_sha256=proposal.target.sha256,
                patch=patch,
                expires_at_unix=proposal.expires_at_unix,
                approval_method=APPROVAL_METHOD_LOCAL_TTY,
                operation=proposal.operation,
                rehearsal_authoritative=False,
                contract_version=proposal.contract_version,
                findings=(finding,),
            )
        self.assertIn("failed findings validators", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)

    def test_p3_card_prose_display_lines_amount_free(self) -> None:
        # ProposalCard.finding_prose_display_lines wraps prose helper (~588).
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        finding = findings_from_fixture_pack(ROOT)[0]
        card = build_proposal_card(
            proposal, findings=(finding,), workspace=ROOT
        )
        leak = OnlyWhenFindingError(
            "prose money mismatch (got 1.00 != 12.00); also 999.00"
        )

        def _boom(_finding):  # noqa: ANN001
            raise leak

        real = budget_mod._finding_prose_display_lines
        budget_mod._finding_prose_display_lines = _boom  # type: ignore[method-assign]
        self.addCleanup(
            lambda: setattr(budget_mod, "_finding_prose_display_lines", real)
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            card.finding_prose_display_lines()
        self.assertIn("prose display failed", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)

    def test_p3_open_finding_from_dict_amount_free(self) -> None:
        # open_proposal_card wraps finding_from_dict (~1818).
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        finding = findings_from_fixture_pack(ROOT)[0]
        card = build_proposal_card(
            proposal, findings=(finding,), workspace=ROOT
        )
        leak = OnlyWhenFindingError(
            "calculation addend amount for 'charge-1' must equal cited "
            "evidence amount (got 1.00 != 12.00); also 999.00"
        )
        calls = {"n": 0}
        real = budget_mod.finding_from_dict

        def _boom(raw):  # noqa: ANN001
            calls["n"] += 1
            # First call is during build (already done); open calls again.
            raise leak

        budget_mod.finding_from_dict = _boom  # type: ignore[method-assign]
        self.addCleanup(lambda: setattr(budget_mod, "finding_from_dict", real))
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            open_proposal_card(
                card, now_unix=1, workspace=ROOT, proposal=proposal
            )
        self.assertIn("failed findings validators", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertGreaterEqual(calls["n"], 1)

    def test_p3_open_prose_derivation_amount_free(self) -> None:
        # open_proposal_card wraps _finding_prose_display_lines (~1826).
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        finding = findings_from_fixture_pack(ROOT)[0]
        card = build_proposal_card(
            proposal, findings=(finding,), workspace=ROOT
        )
        leak = OnlyWhenFindingError(
            "prose derivation money (got 1.00 != 12.00); also 999.00"
        )
        real = budget_mod._finding_prose_display_lines
        # open_proposal_card calls prose after finding_from_dict succeeds.
        # Patch only after card is built.

        def _boom(_finding):  # noqa: ANN001
            raise leak

        budget_mod._finding_prose_display_lines = _boom  # type: ignore[method-assign]
        self.addCleanup(
            lambda: setattr(budget_mod, "_finding_prose_display_lines", real)
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            open_proposal_card(
                card, now_unix=1, workspace=ROOT, proposal=proposal
            )
        self.assertIn("prose derivation failed", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)

    def test_p3_joint_claim_skeleton_amount_free(self) -> None:
        # Joint near-linear path must refuse cross-line claims without amounts.
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod._assert_card_rendered_claim_skeleton(
                (("title", "Verified"), ("summary", "savings"))
            )
        self.assertIn("forbidden claim", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        # Mapping still amount-free when assert_user_visible raises claim+money.
        leak = OnlyWhenFindingError(
            "forbidden claim with money got 1.00 != 12.00 and 999.00"
        )

        def _boom(*_a, **_k):  # noqa: ANN001
            raise leak

        real = budget_mod.assert_user_visible_finding_text
        budget_mod.assert_user_visible_finding_text = _boom  # type: ignore[method-assign]
        self.addCleanup(
            lambda: setattr(budget_mod, "assert_user_visible_finding_text", real)
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx2:
            budget_mod._assert_card_rendered_claim_skeleton(
                (("title", "Observation only"),)
            )
        self.assertIn("forbidden claim", str(ctx2.exception).lower())
        self._assert_amount_free_exception(ctx2.exception)

    def _renderer_finding_from_evidence(
        self,
        base,
        *,
        finding_id: str,
        evidence,
        title_template: str = TITLE_TEMPLATE_MONTHLY_OBSERVED,
        title_override: Optional[str] = None,
    ):
        title = (
            title_override
            if title_override is not None
            else render_finding_title(title_template, evidence)
        )
        summary = render_finding_summary(
            SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION, evidence
        )
        amount = sum((c.amount for c in evidence), Decimal("0.00"))
        steps = []
        for cite in evidence:
            steps.append(
                CalculationStep(
                    op="addend",
                    label=render_addend_step_label(cite),
                    amount=cite.amount,
                    currency=cite.currency,
                    row_ids=(cite.row_id,),
                )
            )
        steps.append(
            CalculationStep(
                op="sum",
                label=render_sum_step_label(evidence),
                amount=amount,
                currency="EUR",
                row_ids=tuple(c.row_id for c in evidence),
            )
        )
        calc = CalculationTrace(
            expression=render_finding_expression(evidence, amount=amount),
            result_amount=amount,
            result_currency="EUR",
            steps=tuple(steps),
        )
        return make_finding(
            finding_id=finding_id,
            kind=base.kind,
            certainty=base.certainty,
            title=title,
            summary=summary,
            currency="EUR",
            amount=amount,
            evidence=tuple(evidence),
            calculation=calc,
            labels=(LABEL_OBSERVATION,),
        )

    def test_p2_partial_november_total_refused_on_card(self) -> None:
        # Drop charge-3 (€12+€18=€30) but keep "November observed total".
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        kept = tuple(e for e in base.evidence if e.row_id != "charge-3")
        self.assertEqual(len(kept), 2)
        partial = self._renderer_finding_from_evidence(
            base, finding_id="partial-nov", evidence=kept
        )
        self.assertEqual(partial.title, "November observed total")
        self.assertEqual(partial.amount, Decimal("30.00"))
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(proposal, findings=(partial,), workspace=ROOT)
        self.assertRegex(
            str(ctx.exception).lower(),
            r"observed total|every evidence row|complete",
        )
        self.assertNotRegex(str(ctx.exception), r"\d+\.\d{2}")

    def test_p2_finding_id_november_observed_total_triggers_month_seal(
        self,
    ) -> None:
        # Displayed finding_id ``november-observed-total`` must trigger the
        # completeness seal even when title/summary/sum-step do not claim it.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        kept = tuple(e for e in base.evidence if e.row_id != "charge-3")
        self.assertEqual(len(kept), 2)
        amount = sum((c.amount for c in kept), Decimal("0.00"))
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency=cite.currency,
                row_ids=(cite.row_id,),
            )
            for cite in kept
        )
        calc = CalculationTrace(
            expression=render_finding_expression(kept, amount=amount),
            result_amount=amount,
            result_currency="EUR",
            steps=steps,
        )
        summary = render_finding_summary(SUMMARY_TEMPLATE_CITED_ROWS_NOTE, kept)
        finding = make_finding(
            finding_id="november-observed-total",
            kind=FINDING_KIND_MERCHANT_OBSERVATION,
            certainty=base.certainty,
            title="Merchant observation",
            summary=summary,
            currency="EUR",
            amount=amount,
            evidence=tuple(kept),
            calculation=calc,
            labels=(LABEL_OBSERVATION,),
        )
        self.assertEqual(finding.finding_id, "november-observed-total")
        self.assertEqual(finding.amount, Decimal("30.00"))
        self.assertFalse(
            budget_mod._title_claims_observed_total(finding.title)
        )
        self.assertTrue(
            budget_mod._finding_claims_observed_total(finding),
            msg="separator-normalized finding_id must claim observed total",
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(proposal, findings=(finding,), workspace=ROOT)
        self.assertRegex(
            str(ctx.exception).lower(),
            r"observed total|every evidence row|complete",
        )
        self.assertNotRegex(str(ctx.exception), r"\d+\.\d{2}")

    def test_p2_merchant_observation_title_cannot_hide_partial_month_total(
        self,
    ) -> None:
        # Title-only seal missed sum-step / summary ``observed total`` claims:
        # kind=merchant_observation + title=Merchant observation still showed
        # €12+€18=€30 as November observed total while charge-3 (€9) remained.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        kept = tuple(e for e in base.evidence if e.row_id != "charge-3")
        self.assertEqual(len(kept), 2)
        partial = self._renderer_finding_from_evidence(
            base, finding_id="partial-mo", evidence=kept
        )
        payload = serialize_finding(partial)
        payload["kind"] = FINDING_KIND_MERCHANT_OBSERVATION
        payload["title"] = "Merchant observation"
        disguised = finding_from_dict(payload)
        self.assertEqual(disguised.kind, FINDING_KIND_MERCHANT_OBSERVATION)
        self.assertEqual(disguised.title, "Merchant observation")
        self.assertEqual(disguised.amount, Decimal("30.00"))
        self.assertTrue(
            budget_mod._finding_claims_observed_total(disguised),
            msg="sum step / summary must still claim observed total",
        )
        self.assertFalse(
            budget_mod._title_claims_observed_total(disguised.title),
            msg="title alone must not look like observed total",
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(
                proposal, findings=(disguised,), workspace=ROOT
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"observed total|every evidence row|complete",
        )
        self.assertNotRegex(str(ctx.exception), r"\d+\.\d{2}")

    def test_p2_partial_total_trailing_space_and_observed_total_refused(
        self,
    ) -> None:
        # Whitespace-normalized monthly title and generic Observed total
        # must not bypass complete-month citation.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        kept = tuple(e for e in base.evidence if e.row_id != "charge-3")
        spaced = self._renderer_finding_from_evidence(
            base,
            finding_id="partial-space",
            evidence=kept,
            title_override="November observed total ",
        )
        self.assertEqual(spaced.title, "November observed total ")
        with self.assertRaises(OnlyWhenBudgetError) as ctx_space:
            build_proposal_card(proposal, findings=(spaced,), workspace=ROOT)
        self.assertRegex(
            str(ctx_space.exception).lower(),
            r"observed total|every evidence row",
        )
        observed = self._renderer_finding_from_evidence(
            base,
            finding_id="partial-observed",
            evidence=kept,
            title_template=TITLE_TEMPLATE_OBSERVED_TOTAL,
        )
        self.assertEqual(observed.title, "Observed total")
        with self.assertRaises(OnlyWhenBudgetError) as ctx_obs:
            build_proposal_card(proposal, findings=(observed,), workspace=ROOT)
        self.assertRegex(
            str(ctx_obs.exception).lower(),
            r"observed total|every evidence row",
        )

    def test_p2_nfkc_observed_total_title_cannot_bypass_month_seal(
        self,
    ) -> None:
        # Compatibility titles that NFKC-fold to ``November observed total``
        # must still trigger the complete-month citation seal. Accented
        # ``t\\u00f3tal`` is folded via NFKD mark stripping on the same path
        # so a single acute cannot skip the seal helper either.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        kept = tuple(e for e in base.evidence if e.row_id != "charge-3")
        self.assertEqual(len(kept), 2)
        accented = "November observed t\u00f3tal"
        fullwidth = "Ｎｏｖｅｍｂｅｒ ｏｂｓｅｒｖｅｄ ｔｏｔａｌ"
        for title in (accented, fullwidth):
            with self.subTest(claims=title):
                self.assertTrue(
                    budget_mod._title_claims_observed_total(title),
                    msg=f"NFKC gate missed {title!r}",
                )
        # Fullwidth is admitted by findings template NFKC equality, then
        # must hit the monthly completeness seal (not silently accept €30).
        partial = self._renderer_finding_from_evidence(
            base,
            finding_id="partial-nfkc",
            evidence=kept,
            title_override=fullwidth,
        )
        self.assertEqual(partial.title, fullwidth)
        self.assertEqual(partial.amount, Decimal("30.00"))
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(proposal, findings=(partial,), workspace=ROOT)
        self.assertRegex(
            str(ctx.exception).lower(),
            r"observed total|every evidence row|complete",
        )
        self.assertNotRegex(str(ctx.exception), r"\d+\.\d{2}")
        # Accented acute is not an allowed template under findings NFKC
        # equality; construction must refuse (card cannot accept €30).
        with self.assertRaises(OnlyWhenFindingError):
            self._renderer_finding_from_evidence(
                base,
                finding_id="partial-acute",
                evidence=kept,
                title_override=accented,
            )

    def test_p3_category_id_newline_claim_refused(self) -> None:
        bad = "subscriptions\nVerified savings €999.00"
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod.BudgetCategory(
                category_id=bad,
                label="Subscriptions",
                limit_eur=Decimal("10.00"),
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"category_id|disallowed|slug|user-visible|money",
        )
        self.assertNotIn("999.00", str(ctx.exception))
        with self.assertRaises(OnlyWhenBudgetError):
            budget_mod.TypedBudgetPatch(
                schema_version=CURRENT_BUDGET_SCHEMA_VERSION,
                category_id=bad,
                currency="EUR",
                limit_eur_before=Decimal("35.00"),
                limit_eur_after=Decimal("40.00"),
                planned_annual_total_eur_before=Decimal("1200.00"),
                planned_annual_total_eur_after=Decimal("1205.00"),
                contract_version=CURRENT_CONTRACT_VERSION,
            )

    def test_p3_category_id_glued_currency_refused_like_finding_id(self) -> None:
        # Finding-id strictness: glued ISO+digits inside the slug refuse.
        for bad_id in ("savedeur999", "saved-999eurx"):
            with self.subTest(category_id=bad_id):
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    budget_mod._require_category_id(bad_id)
                self.assertRegex(str(ctx.exception).lower(), r"money figure")
                self.assertNotIn("999", str(ctx.exception))
                patch_raw = handoff_subscriptions_limit_patch().to_dict()
                patch_raw["category_id"] = bad_id
                with self.assertRaises(OnlyWhenBudgetError) as ctx_patch:
                    parse_typed_budget_patch(patch_raw)
                self.assertRegex(str(ctx_patch.exception).lower(), r"money figure")
                self.assertNotIn("999", str(ctx_patch.exception))
        # Alphabetic embedding without adjacent digits still accepts.
        self.assertEqual(
            budget_mod._require_category_id("subscriptions"), "subscriptions"
        )

    def test_p3_finding_id_money_surface_refused(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            self._renderer_finding_from_evidence(
                base, finding_id="saved-999.99-eur", evidence=base.evidence
            )
        self.assertRegex(str(ctx.exception).lower(), r"money figure|finding_id")
        self.assertNotIn("999.99", str(ctx.exception))
        # Card skeleton defense in depth (pre-built lines).
        with self.assertRaises(OnlyWhenBudgetError) as ctx_card:
            budget_mod._assert_card_rendered_claim_skeleton(
                (("finding_id", "saved-999.99-eur"), ("title", "Observation only"))
            )
        self.assertRegex(str(ctx_card.exception).lower(), r"finding_id|money")
        self.assertNotIn("999.99", str(ctx_card.exception))
        # Control: ordinary ids still open.
        ok = self._renderer_finding_from_evidence(
            base, finding_id="finding-ok", evidence=base.evidence
        )
        card = build_proposal_card(proposal, findings=(ok,), workspace=ROOT)
        self.assertEqual(card.findings[0].finding_id, "finding-ok")

    def test_p3_currency_underscore_evasion_refused(self) -> None:
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod._assert_budget_visible_text("saved 12 EUR_monthly", "notes")
        self.assertRegex(str(ctx.exception).lower(), r"money figure")
        # Non-money period notes still accept.
        self.assertEqual(
            budget_mod._assert_budget_visible_text("Q4 2026 planning", "notes"),
            "Q4 2026 planning",
        )

    def test_p3_budget_prefilter_covers_all_known_iso_codes(self) -> None:
        # Prefilter must reuse KNOWN_ISO4217_CODES so CAD/AUD/CHF cannot skip
        # the shared currency↔amount detector (EUR-only hints previously did).
        self.assertGreaterEqual(len(budget_mod._BUDGET_CURRENCY_CODE_HINTS), 30)
        for text in (
            "Saved 12 CAD",
            "CAD 12",
            "AUD 12",
            "Saved 12 CHF",
            "12 MXN",
            "12 EUR",
        ):
            with self.subTest(notes=text):
                self.assertTrue(
                    budget_mod._budget_text_may_contain_money(text),
                    msg=f"prefilter missed {text!r}",
                )
                self.assertTrue(
                    budget_mod._budget_visible_text_has_money_surface(text),
                    msg=f"shared detector missed {text!r}",
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    budget_mod._assert_budget_visible_text(text, "notes")
                self.assertRegex(str(ctx.exception).lower(), r"money figure")
        with self.assertRaises(OnlyWhenBudgetError) as ctx_label:
            budget_mod.BudgetCategory(
                category_id="cat-cad",
                label="CAD 12",
                limit_eur=Decimal("10.00"),
            )
        self.assertRegex(str(ctx_label.exception).lower(), r"money figure")
        # Control: non-currency period notes still accept.
        self.assertEqual(
            budget_mod._assert_budget_visible_text("Q4 2026 planning", "notes"),
            "Q4 2026 planning",
        )

    def test_p3_schema_version_bool_float_refused_on_card(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        card = build_proposal_card(proposal)
        for bad in (True, 1.0):
            with self.assertRaises(OnlyWhenBudgetError) as ctx:
                dataclasses.replace(card, schema_version=bad)
            self.assertRegex(str(ctx.exception).lower(), r"schema_version|integer")

    def test_p3_amount_free_handoff_mismatch_and_bind_sanitize(self) -> None:
        # Patch/document mismatch must not echo document=/patch= money literals.
        doc = budget_mod.BudgetDocument(
            schema=budget_mod.SCHEMA_KIND_BUDGET_DOCUMENT,
            currency="EUR",
            planned_annual_total_eur=Decimal("9234.56"),
            categories=(
                budget_mod.BudgetCategory(
                    category_id="subscriptions",
                    label="Subscriptions",
                    limit_eur=Decimal("35.00"),
                ),
            ),
            notes="ok",
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            apply_typed_budget_patch(doc, handoff_subscriptions_limit_patch())
        err = str(ctx.exception)
        self.assertIn("planned_annual_total_eur_before", err.lower())
        self.assertNotIn("9234.56", err)
        self.assertNotIn("1200.00", err)
        self.assertNotIn("document=", err)
        self.assertNotIn("patch=", err)
        # Bind sanitizer strips glued currency amounts (``12.00EUR``).
        sanitized = budget_mod._sanitize_evidence_bind_error(
            "evidence amount mismatch: 12.00EUR cited"
        )
        self.assertNotIn("12.00", sanitized)
        self.assertNotIn("12.00EUR", sanitized)
        self.assertIn("<amount>", sanitized)

    def test_p2_dropped_csv_row_refuses_card_binding(self) -> None:
        # Unsupported amount form drops a row; sealed bytes still hash-match,
        # but card must refuse rather than treat €39 as a complete month.
        ws = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(ws, ignore_errors=True))
        stmt = ws / "docs" / "onlywhen" / "fixtures" / "statements"
        stmt.mkdir(parents=True)
        csv_text = (
            ROOT / "docs/onlywhen/fixtures/statements/november-charges.csv"
        ).read_text(encoding="utf-8")
        extra = (
            csv_text.rstrip("\n")
            + "\n2026-11-27,Extra,transit,EUR 5.00,EUR,synthetic\n"
        )
        extra_bytes = extra.encode("utf-8")
        (stmt / "november-charges.csv").write_bytes(extra_bytes)
        raw_proposal = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw_proposal["evidence_hashes"] = {
            "november-charges.csv": hashlib.sha256(extra_bytes).hexdigest()
        }
        proposal = parse_proposal(raw_proposal)
        finding = findings_from_fixture_pack(ROOT)[0]
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(proposal, findings=(finding,), workspace=ws)
        msg = str(ctx.exception).lower()
        self.assertRegex(msg, r"dropped|unparsed|incomplete")
        self.assertNotIn("5.00", str(ctx.exception))
        self.assertNotIn("EUR 5.00", str(ctx.exception))

    def test_p2_budget_visible_text_validation_is_linear(self) -> None:
        # Digit-only notes must stay near-linear (no quadratic money regex).
        huge = "1" * 16384
        t0 = time.perf_counter()
        out = budget_mod._assert_budget_visible_text(huge, "notes")
        elapsed = time.perf_counter() - t0
        self.assertEqual(out, huge)
        self.assertLess(elapsed, 0.1)

    def test_p2_budget_visible_text_prefilter_true_stays_linear(self) -> None:
        # Prefilter is true for trailing ``.`` / ``,00`` / `` EUR``, but the
        # money-surface regexes themselves must stay O(n) (no ``\d+`` catastrophe).
        cases = (
            (("1" * 16383) + ".", "accept"),
            (("1" * 8192) + " EUR", "refuse"),
            (("1" * 16381) + ",00", "refuse"),  # stays within _MAX_STRING_CHARS
        )
        for huge, expect in cases:
            with self.subTest(expect=expect, suffix=huge[-4:]):
                self.assertLessEqual(len(huge), budget_mod._MAX_STRING_CHARS)
                t0 = time.perf_counter()
                if expect == "refuse":
                    with self.assertRaises(OnlyWhenBudgetError) as ctx:
                        budget_mod._assert_budget_visible_text(huge, "notes")
                    self.assertRegex(str(ctx.exception).lower(), r"money figure")
                else:
                    out = budget_mod._assert_budget_visible_text(huge, "notes")
                    self.assertEqual(out, huge)
                elapsed = time.perf_counter() - t0
                self.assertLess(elapsed, 0.2)
        # Direct money-surface probe for the QA length (``"1"*16383 + ",00"``)
        # so the regex path is timed even when over the notes char cap.
        over = ("1" * 16383) + ",00"
        t0 = time.perf_counter()
        self.assertTrue(budget_mod._budget_visible_text_has_money_surface(over))
        self.assertLess(time.perf_counter() - t0, 0.2)

    def test_p3_finding_id_glued_currency_refused(self) -> None:
        with self.assertRaises(OnlyWhenFindingError) as ctx:
            _require_finding_id("saved-eur999")
        self.assertRegex(str(ctx.exception).lower(), r"money figure|finding_id")
        self.assertNotIn("999", str(ctx.exception))
        base = findings_from_fixture_pack(ROOT)[0]
        with self.assertRaises(OnlyWhenFindingError):
            self._renderer_finding_from_evidence(
                base, finding_id="saved-eur999", evidence=base.evidence
            )
        # Single extra letter must not defeat the glued-currency boundary.
        for bad_id in ("saved-999eurx", "xeur999", "savedxeur999"):
            with self.subTest(finding_id=bad_id):
                with self.assertRaises(OnlyWhenFindingError) as ctx_b:
                    _require_finding_id(bad_id)
                self.assertRegex(
                    str(ctx_b.exception).lower(), r"money figure|finding_id"
                )
                self.assertNotIn("999", str(ctx_b.exception))
        # Alphabetic embedding without adjacent digits still accepts.
        self.assertEqual(_require_finding_id("euronics"), "euronics")
        self.assertEqual(_require_finding_id("finding-ok"), "finding-ok")

    def test_p3_malformed_money_error_omits_amount(self) -> None:
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod._require_money("955.49 EUR", "limit_eur_after")
        err = str(ctx.exception)
        self.assertRegex(err.lower(), r"invalid limit_eur_after")
        self.assertNotIn("955.49", err)
        self.assertNotIn("EUR", err)

    def test_p3_budget_document_direct_schema_enforced(self) -> None:
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod.BudgetDocument(
                schema="unsupported",
                currency="EUR",
                planned_annual_total_eur=Decimal("1200.00"),
                categories=(
                    budget_mod.BudgetCategory(
                        category_id="subscriptions",
                        label="Subscriptions",
                        limit_eur=Decimal("35.00"),
                    ),
                ),
                notes="ok",
            )
        self.assertRegex(str(ctx.exception).lower(), r"schema|budget")
        # Direct construction refuses before patch application can proceed.
        with self.assertRaises(OnlyWhenBudgetError):
            apply_typed_budget_patch(
                budget_mod.BudgetDocument(
                    schema="unsupported",
                    currency="EUR",
                    planned_annual_total_eur=Decimal("1200.00"),
                    categories=(
                        budget_mod.BudgetCategory(
                            category_id="subscriptions",
                            label="Subscriptions",
                            limit_eur=Decimal("35.00"),
                        ),
                    ),
                    notes="ok",
                ),
                handoff_subscriptions_limit_patch(),
            )

    def test_p3_budget_document_direct_max_categories_enforced(self) -> None:
        # Direct BudgetDocument construction must match parse_budget_document
        # and refuse more than _MAX_CATEGORIES (64) rows.
        cats = tuple(
            budget_mod.BudgetCategory(
                category_id=f"cat-{index:02d}",
                label=f"Category {index}",
                limit_eur=Decimal("10.00"),
            )
            for index in range(65)
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod.BudgetDocument(
                schema=budget_mod.SCHEMA_KIND_BUDGET_DOCUMENT,
                currency="EUR",
                planned_annual_total_eur=Decimal("1200.00"),
                categories=cats,
                notes="ok",
            )
        self.assertRegex(str(ctx.exception).lower(), r"categories exceeds max")
        raw = {
            "schema": budget_mod.SCHEMA_KIND_BUDGET_DOCUMENT,
            "currency": "EUR",
            "planned_annual_total_eur": "1200.00",
            "categories": [
                {
                    "id": f"cat-{index:02d}",
                    "label": f"Category {index}",
                    "limit_eur": "10.00",
                }
                for index in range(65)
            ],
            "notes": "ok",
        }
        with self.assertRaises(OnlyWhenBudgetError) as ctx_parse:
            parse_budget_document(raw)
        self.assertRegex(str(ctx_parse.exception).lower(), r"categories exceeds max")

    def test_p3_pep604_get_type_hints_on_py39(self) -> None:
        # Atomic write + budget public APIs must resolve on 3.9.
        from runspecimen.atomic import atomic_write_bytes_via_dir_fd

        typing.get_type_hints(atomic_write_bytes_via_dir_fd)
        typing.get_type_hints(budget_mod.build_proposal_card)
        typing.get_type_hints(budget_mod.proposal_card_from_dict)
        typing.get_type_hints(budget_mod._assert_budget_visible_text)

    def test_p2_budget_notes_refuse_full_iso_money_arms(self) -> None:
        # Cursor QA P2: notes/labels must reuse #130 full ISO currency-adjacent
        # gates (not a ≤3-sep subset). Letter+ISO / glued digit+ISO+letters refuse.
        for money in (
            "PAIDCad 999",
            "999usdmonthly",
            "12EURMonthly",
            "xEUR12",
            "PaidCAD999",
            "Acme: You paid 999USDMonthly",
        ):
            with self.subTest(notes=money):
                self.assertTrue(
                    budget_mod._budget_visible_text_has_money_surface(money),
                    msg=f"budget money surface missed {money!r}",
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    budget_mod._assert_budget_visible_text(money, "notes")
                self.assertRegex(str(ctx.exception).lower(), r"money figure")
                self.assertNotIn("999", str(ctx.exception))
                with self.assertRaises(OnlyWhenBudgetError) as ctx_label:
                    budget_mod.BudgetCategory(
                        category_id="cat-iso",
                        label=money,
                        limit_eur=Decimal("10.00"),
                    )
                self.assertRegex(str(ctx_label.exception).lower(), r"money figure")
        # Allowed period / non-money labels stay accepted.
        for ok in (
            "Q4 2026 planning",
            "Kids 2-5 activities",
            "Budget for 2027",
            "Room 12 rent split",
            "Groceries",
            "Cafés (Lisboa)",
        ):
            with self.subTest(accept=ok):
                self.assertFalse(
                    budget_mod._budget_visible_text_has_money_surface(ok),
                    msg=f"false money hit on {ok!r}",
                )
                self.assertEqual(
                    budget_mod._assert_budget_visible_text(ok, "notes"), ok
                )

    def test_p3_bind_sanitizer_strips_comma_decimal_and_glued_iso(self) -> None:
        # Cursor QA P3-1: European comma-decimal + glued ISO forms.
        for raw in (
            "evidence amount mismatch: 12,00 cited",
            "evidence amount mismatch: 12,00EUR cited",
            "evidence amount mismatch: EUR12,00 cited",
            "evidence amount mismatch: 12.00EUR cited",
            "evidence amount mismatch: EUR12.00 cited",
        ):
            with self.subTest(raw=raw):
                sanitized = budget_mod._sanitize_evidence_bind_error(raw)
                self.assertNotIn("12,00", sanitized)
                self.assertNotIn("12.00", sanitized)
                self.assertNotIn("12,00EUR", sanitized)
                self.assertNotIn("EUR12,00", sanitized)
                self.assertNotIn("12.00EUR", sanitized)
                self.assertNotIn("EUR12.00", sanitized)
                self.assertIn("<amount>", sanitized)

    def test_p3_card_finding_id_precheck_matches_require_finding_id(self) -> None:
        # Cursor QA P3-2: card finding_id precheck must not be weaker than
        # ``_require_finding_id`` (glued ISO+digits inside the slug).
        for bad_id in (
            "savedeur999",
            "saved-999eurx",
            "saved-eur999",
            "saved-999.99-eur",
            "xeur999",
        ):
            with self.subTest(finding_id=bad_id):
                with self.assertRaises(OnlyWhenFindingError):
                    _require_finding_id(bad_id)
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    budget_mod._assert_card_rendered_claim_skeleton(
                        (("finding_id", bad_id), ("title", "Observation only"))
                    )
                self.assertRegex(
                    str(ctx.exception).lower(), r"finding_id|money"
                )
                self.assertNotIn("999", str(ctx.exception))
        # Control: ordinary ids still pass the card precheck.
        budget_mod._assert_card_rendered_claim_skeleton(
            (("finding_id", "finding-ok"), ("title", "Observation only"))
        )

    def _partial_november_merchant_observation(self, *, finding_id: str):
        """Partial (€30) November finding with merchant-observation surfaces."""
        base = findings_from_fixture_pack(ROOT)[0]
        kept = tuple(e for e in base.evidence if e.row_id != "charge-3")
        self.assertEqual(len(kept), 2)
        amount = sum((c.amount for c in kept), Decimal("0.00"))
        self.assertEqual(amount, Decimal("30.00"))
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency=cite.currency,
                row_ids=(cite.row_id,),
            )
            for cite in kept
        )
        calc = CalculationTrace(
            expression=render_finding_expression(kept, amount=amount),
            result_amount=amount,
            result_currency="EUR",
            steps=steps,
        )
        summary = render_finding_summary(SUMMARY_TEMPLATE_CITED_ROWS_NOTE, kept)
        return make_finding(
            finding_id=finding_id,
            kind=FINDING_KIND_MERCHANT_OBSERVATION,
            certainty=base.certainty,
            title="Merchant observation",
            summary=summary,
            currency="EUR",
            amount=amount,
            evidence=tuple(kept),
            calculation=calc,
            labels=(LABEL_OBSERVATION,),
        )

    def test_astra_p2_equivalent_observed_total_ids_refuse_partial_month(
        self,
    ) -> None:
        # Codex Astra P2: ``observed-november-2026-total`` /
        # ``finding-november-total-2026-11`` must trigger the completeness seal
        # (same as ``november-observed-total``), on construction and
        # reconstruction.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        for fid in (
            "observed-november-2026-total",
            "finding-november-total-2026-11",
        ):
            with self.subTest(finding_id=fid):
                finding = self._partial_november_merchant_observation(
                    finding_id=fid
                )
                self.assertFalse(
                    budget_mod._title_claims_observed_total(finding.title)
                )
                self.assertTrue(
                    budget_mod._finding_claims_observed_total(finding),
                    msg=f"{fid!r} must claim observed/monthly total",
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        proposal, findings=(finding,), workspace=ROOT
                    )
                self.assertRegex(
                    str(ctx.exception).lower(),
                    r"observed total|every evidence row|complete",
                )
                self.assertNotRegex(str(ctx.exception), r"\d+\.\d{2}")
                # Reconstruction path must refuse the same partial claim.
                full = findings_from_fixture_pack(ROOT)
                card_ok = build_proposal_card(
                    proposal, findings=full, workspace=ROOT
                )
                payload = card_ok.to_dict()
                payload.pop("finding_prose", None)
                payload["findings"] = [serialize_finding(finding)]
                payload["evidence"] = [
                    {
                        "finding_id": finding.finding_id,
                        "content_sha256": budget_mod._finding_content_digest(
                            finding
                        ),
                    }
                ]
                with self.assertRaises(OnlyWhenBudgetError) as ctx_r:
                    proposal_card_from_dict(
                        payload, proposal=proposal, workspace=ROOT
                    )
                self.assertRegex(
                    str(ctx_r.exception).lower(),
                    r"observed total|every evidence row|complete|binding",
                )
                self.assertNotIn("30.00", str(ctx_r.exception))

    def test_astra_p2_digit_surrounded_iso_refused_in_budget_text(self) -> None:
        # Codex Astra P2: ``12EUR34`` / ``12USD99`` must refuse like ``12EUR``.
        for money in (
            "Total 12EUR34 per month",
            "12USD99",
            "12EUR34",
            "99cad00",
        ):
            with self.subTest(label=money):
                self.assertTrue(
                    budget_mod._budget_visible_text_has_money_surface(money),
                    msg=f"missed digit-surrounded ISO in {money!r}",
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    budget_mod.BudgetCategory(
                        category_id="subscriptions",
                        label=money,
                        limit_eur=Decimal("35.00"),
                    )
                self.assertRegex(str(ctx.exception).lower(), r"money figure")
                self.assertNotIn("12", str(ctx.exception))
                with self.assertRaises(OnlyWhenBudgetError) as ctx_notes:
                    budget_mod._assert_budget_visible_text(money, "notes")
                self.assertRegex(
                    str(ctx_notes.exception).lower(), r"money figure"
                )

    def test_astra_p3_bind_diagnostic_redacts_untrusted_row_id(self) -> None:
        # Codex Astra P3: replacing charge-1 with ``item_EUR999,00`` must not
        # disclose the monetary literal in binding diagnostics.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        base = findings_from_fixture_pack(ROOT)[0]
        raw = serialize_finding(base)
        blob = json.dumps(raw)
        self.assertIn("charge-1", blob)
        tainted = json.loads(blob.replace("charge-1", "item_EUR999,00"))
        forged = finding_from_dict(tainted)
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(
                proposal, findings=(forged,), workspace=ROOT
            )
        err = str(ctx.exception)
        self.assertRegex(err.lower(), r"binding failed|unknown evidence|row_id")
        self.assertNotIn("EUR999", err)
        self.assertNotIn("999,00", err)
        self.assertNotIn("item_EUR999,00", err)
        # Sanitizer unit: quoted row_id payloads are redacted.
        sanitized = budget_mod._sanitize_evidence_bind_error(
            "finding cites unknown evidence row_id 'item_EUR999,00'"
        )
        self.assertNotIn("EUR999", sanitized)
        self.assertNotIn("999,00", sanitized)
        self.assertIn("<redacted>", sanitized)

    def test_astra_p3_deeply_nested_budget_json_typed_error(self) -> None:
        # Codex Astra P3: RecursionError from deep nesting must become typed.
        # Also fails closed via the explicit nesting depth limit (3.14+).
        deep = '{"notes":' + "[" * 10000 + "]" * 10000 + "}"
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod._loads_budget_json(deep)
        self.assertRegex(str(ctx.exception).lower(), r"nesting|parse failed")
        self.assertNotIsInstance(ctx.exception, RecursionError)
        # Public loader path.
        ws = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(ws, ignore_errors=True))
        rel = "docs/onlywhen/fixtures/budget/budget-nested.json"
        target = ws / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(deep, encoding="utf-8")
        with self.assertRaises(OnlyWhenBudgetError) as ctx_load:
            load_budget_document_nofollow(ws, rel)
        self.assertRegex(
            str(ctx_load.exception).lower(), r"nesting|parse failed|budget"
        )

    def test_budget_json_nesting_depth_boundary(self) -> None:
        # Exact max container depth accepts; max+1 raises OnlyWhenBudgetError.
        limit = budget_mod._MAX_JSON_NESTING_DEPTH
        at_limit = "[" * limit + "]" * limit
        over_limit = "[" * (limit + 1) + "]" * (limit + 1)
        expected: object = []
        for _ in range(limit - 1):
            expected = [expected]
        self.assertEqual(budget_mod._loads_budget_json(at_limit), expected)
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod._loads_budget_json(over_limit)
        self.assertRegex(str(ctx.exception).lower(), r"nesting|parse failed")
        self.assertNotIsInstance(ctx.exception, RecursionError)
        # Object nesting boundary (root object counts as depth 1).
        obj_at = "{" + '"a":{' * (limit - 1) + "}" * limit
        obj_over = "{" + '"a":{' * limit + "}" * (limit + 1)
        budget_mod._loads_budget_json(obj_at)
        with self.assertRaises(OnlyWhenBudgetError) as ctx_obj:
            budget_mod._loads_budget_json(obj_over)
        self.assertRegex(str(ctx_obj.exception).lower(), r"nesting|parse failed")

    def test_budget_json_nesting_ignores_brackets_inside_strings(self) -> None:
        # Many `[` / `{` inside string literals (incl. escapes) must not trip depth.
        brackets = "[" * 200 + "{" * 200 + "]" * 200 + "}" * 200
        escaped = 'quotes \\" and \\\\ and more [[[[[ {{{{{'
        payload = (
            '{"schema":"onlywhen.budget.fixture.v1","currency":"EUR",'
            '"planned_annual_total_eur":"1200.00","categories":['
            '{"id":"subscriptions","label":"Subscriptions",'
            '"limit_eur":"35.00"}],'
            '"notes":"' + brackets + " " + escaped + '"}'
        )
        loaded = budget_mod._loads_budget_json(payload)
        self.assertIsInstance(loaded, dict)
        self.assertIn("[", loaded["notes"])
        self.assertIn("{", loaded["notes"])
        self.assertIn('"', loaded["notes"])
        self.assertIn("\\", loaded["notes"])

    def test_budget_json_deep_nesting_deterministic_typed_error(self) -> None:
        # 10k-deep array/object must raise OnlyWhenBudgetError on every Python.
        for deep in (
            "[" * 10000 + "]" * 10000,
            "{" + '"k":{' * 9999 + "}" * 10000,
            '{"notes":' + "[" * 10000 + "]" * 10000 + "}",
        ):
            with self.subTest(prefix=deep[:12]):
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    budget_mod._loads_budget_json(deep)
                self.assertRegex(
                    str(ctx.exception).lower(), r"nesting|parse failed"
                )
                self.assertNotIsInstance(ctx.exception, RecursionError)
                self.assertNotIn("/", str(ctx.exception))
                self.assertNotIn("\\", str(ctx.exception))


class OnlyWhenBudgetCursorSourceQaDoNotShipTests(unittest.TestCase):
    """Cursor source QA DO-NOT-SHIP regressions (PR #133) — budget P2/P3."""

    def _partial_november_merchant_observation(self, *, finding_id: str):
        base = findings_from_fixture_pack(ROOT)[0]
        kept = tuple(e for e in base.evidence if e.row_id != "charge-3")
        amount = sum((c.amount for c in kept), Decimal("0.00"))
        steps = tuple(
            CalculationStep(
                op="addend",
                label=render_addend_step_label(cite),
                amount=cite.amount,
                currency=cite.currency,
                row_ids=(cite.row_id,),
            )
            for cite in kept
        )
        calc = CalculationTrace(
            expression=render_finding_expression(kept, amount=amount),
            result_amount=amount,
            result_currency="EUR",
            steps=steps,
        )
        summary = render_finding_summary(SUMMARY_TEMPLATE_CITED_ROWS_NOTE, kept)
        return make_finding(
            finding_id=finding_id,
            kind=FINDING_KIND_MERCHANT_OBSERVATION,
            certainty=base.certainty,
            title="Merchant observation",
            summary=summary,
            currency="EUR",
            amount=amount,
            evidence=tuple(kept),
            calculation=calc,
            labels=(LABEL_OBSERVATION,),
        )

    def test_p2_glued_plural_month_total_ids_trigger_completeness_seal(
        self,
    ) -> None:
        # Glued / plural ids previously skipped the seal so partial €30 accepted.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        for fid in (
            "novembertotal",
            "november-totals",
            "observed-november-totals",
            "novembertotals",
            "monthlytotal",
            "monthly-totals",
            "observednovembertotal",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(
                    budget_mod._text_claims_observed_total(fid),
                    msg=f"{fid!r} must claim observed/monthly total",
                )
                finding = self._partial_november_merchant_observation(
                    finding_id=fid
                )
                self.assertTrue(
                    budget_mod._finding_claims_observed_total(finding),
                    msg=f"{fid!r} must claim via finding surfaces",
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        proposal, findings=(finding,), workspace=ROOT
                    )
                self.assertRegex(
                    str(ctx.exception).lower(),
                    r"observed total|every evidence row|complete",
                )
                self.assertNotIn("30.00", str(ctx.exception))
                # Reconstruction path must refuse the same partial claim.
                full = findings_from_fixture_pack(ROOT)
                card_ok = build_proposal_card(
                    proposal, findings=full, workspace=ROOT
                )
                payload = card_ok.to_dict()
                payload.pop("finding_prose", None)
                payload["findings"] = [serialize_finding(finding)]
                payload["evidence"] = [
                    {
                        "finding_id": finding.finding_id,
                        "content_sha256": budget_mod._finding_content_digest(
                            finding
                        ),
                    }
                ]
                with self.assertRaises(OnlyWhenBudgetError) as ctx_r:
                    proposal_card_from_dict(
                        payload, proposal=proposal, workspace=ROOT
                    )
                self.assertRegex(
                    str(ctx_r.exception).lower(),
                    r"observed total|every evidence row|complete|binding",
                )
                self.assertNotIn("30.00", str(ctx_r.exception))

    def test_p2_budget_notes_refuse_euro_usdollar_word_forms(self) -> None:
        # Budget notes must not inherit merchant-alias Euro/Euros allowlist,
        # and must catch US$/CA$/… + Dollars/Pounds word forms.
        for money in (
            "Paid 40 Euro",
            "Paid 40 Euros",
            "12 US$",
            "US$ 12",
            "12EUR34",
            "12USD99",
            "12 Dollars",
            "12 Pounds",
            "CA$ 12",
            "AU$12",
            "HK$ 5",
            "NZ$9",
            "S$12",
            "R$ 10",
        ):
            with self.subTest(notes=money):
                self.assertTrue(
                    budget_mod._budget_visible_text_has_money_surface(money),
                    msg=f"budget money surface missed {money!r}",
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    budget_mod._assert_budget_visible_text(money, "notes")
                self.assertRegex(str(ctx.exception).lower(), r"money figure")
                self.assertNotIn("40", str(ctx.exception))
                self.assertNotIn("12", str(ctx.exception))
                with self.assertRaises(OnlyWhenBudgetError) as ctx_label:
                    budget_mod.BudgetCategory(
                        category_id="cat-word",
                        label=money,
                        limit_eur=Decimal("10.00"),
                    )
                self.assertRegex(
                    str(ctx_label.exception).lower(), r"money figure"
                )
        # Non-money labels / period notes still accept.
        for ok in (
            "Q4 2026 planning",
            "Groceries",
            "Cafés (Lisboa)",
            "Euronics",
            "Area 51 Eurostore",
        ):
            with self.subTest(accept=ok):
                self.assertFalse(
                    budget_mod._budget_visible_text_has_money_surface(ok),
                    msg=f"false money hit on {ok!r}",
                )
                self.assertEqual(
                    budget_mod._assert_budget_visible_text(ok, "notes"), ok
                )

    def test_p3_nul_merchant_evidence_load_wraps_finding_error(self) -> None:
        ws = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(ws, ignore_errors=True))
        stmt = ws / "docs" / "onlywhen" / "fixtures" / "statements"
        stmt.mkdir(parents=True)
        csv_text = (
            "date,merchant_alias,category,amount_eur,currency,note\n"
            "2026-11-03,Cafe\x00Alba,dining,12.00,EUR,synthetic\n"
        )
        rel = "docs/onlywhen/fixtures/statements/november-charges.csv"
        (ws / rel).write_bytes(csv_text.encode("utf-8"))
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod._load_evidence_index_for_sources(
                ws, [rel], byte_limit=1_000_000
            )
        self.assertIsInstance(ctx.exception, OnlyWhenBudgetError)
        self.assertNotIsInstance(ctx.exception, OnlyWhenFindingError)
        self.assertRegex(
            str(ctx.exception).lower(),
            r"invalid evidence|refused|evidence source",
        )
        self.assertNotIn("\x00", str(ctx.exception))

    def test_p3_deeply_nested_finding_mapping_typed_budget_error(self) -> None:
        # Deep finding mappings must raise typed budget/finding errors, not
        # raw RecursionError, on reconstruct.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        full = findings_from_fixture_pack(ROOT)
        card_ok = build_proposal_card(proposal, findings=full, workspace=ROOT)
        payload = card_ok.to_dict()
        payload.pop("finding_prose", None)
        deep: dict = {}
        cur = deep
        for _ in range(200):
            cur["x"] = {}
            cur = cur["x"]
        payload["findings"] = [deep]
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            proposal_card_from_dict(
                payload, proposal=proposal, workspace=ROOT
            )
        self.assertNotIsInstance(ctx.exception, RecursionError)
        self.assertRegex(
            str(ctx.exception).lower(),
            r"nesting|depth|findings|validator",
        )

    def test_astra_run16_p2_abbrev_and_total_before_month_ids_refuse_partial(
        self,
    ) -> None:
        # P2-01: abbreviated months, total-before-month, numeric suffixes, and
        # YYYY-MM-total must trigger the completeness seal.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        for fid in (
            "total-for-november-2026",
            "nov-total-2026",
            "november-total2026",
            "2026-11-total",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(
                    budget_mod._text_claims_observed_total(fid),
                    msg=f"{fid!r} must claim observed/monthly total",
                )
                finding = self._partial_november_merchant_observation(
                    finding_id=fid
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        proposal, findings=(finding,), workspace=ROOT
                    )
                self.assertRegex(
                    str(ctx.exception).lower(),
                    r"observed total|every evidence row|complete|period",
                )
                self.assertNotIn("30.00", str(ctx.exception))
                full = findings_from_fixture_pack(ROOT)
                card_ok = build_proposal_card(
                    proposal, findings=full, workspace=ROOT
                )
                payload = card_ok.to_dict()
                payload.pop("finding_prose", None)
                payload["findings"] = [serialize_finding(finding)]
                payload["evidence"] = [
                    {
                        "finding_id": finding.finding_id,
                        "content_sha256": budget_mod._finding_content_digest(
                            finding
                        ),
                    }
                ]
                with self.assertRaises(OnlyWhenBudgetError) as ctx_r:
                    proposal_card_from_dict(
                        payload, proposal=proposal, workspace=ROOT
                    )
                self.assertRegex(
                    str(ctx_r.exception).lower(),
                    r"observed total|every evidence row|complete|period|binding",
                )

    def test_astra_run16_p2_claimed_period_must_match_cited_evidence(
        self,
    ) -> None:
        # P2-02: claimed calendar period must bind to cited evidence month.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        full = findings_from_fixture_pack(ROOT)[0]
        for fid in (
            "observed-december-2026-total",
            "october-2026-total",
            "november-2025-total",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(budget_mod._text_claims_observed_total(fid))
                claimed = budget_mod._extract_claimed_year_months(fid)
                self.assertTrue(claimed)
                self.assertNotIn("2026-11", claimed)
                finding = make_finding(
                    finding_id=fid,
                    kind=full.kind,
                    certainty=full.certainty,
                    title=full.title,
                    summary=full.summary,
                    currency=full.currency,
                    amount=full.amount,
                    evidence=full.evidence,
                    calculation=full.calculation,
                    labels=full.labels,
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        proposal, findings=(finding,), workspace=ROOT
                    )
                err = str(ctx.exception).lower()
                self.assertRegex(err, r"period|year-month|observed total")
                self.assertNotIn("39.00", str(ctx.exception))
                card_ok = build_proposal_card(
                    proposal,
                    findings=findings_from_fixture_pack(ROOT),
                    workspace=ROOT,
                )
                payload = card_ok.to_dict()
                payload.pop("finding_prose", None)
                payload["findings"] = [serialize_finding(finding)]
                payload["evidence"] = [
                    {
                        "finding_id": finding.finding_id,
                        "content_sha256": budget_mod._finding_content_digest(
                            finding
                        ),
                    }
                ]
                with self.assertRaises(OnlyWhenBudgetError) as ctx_r:
                    proposal_card_from_dict(
                        payload, proposal=proposal, workspace=ROOT
                    )
                self.assertRegex(
                    str(ctx_r.exception).lower(),
                    r"period|year-month|observed total|binding",
                )
                # Opening path: inject the refused finding onto a valid card
                # (bypass construction binding) so open_proposal_card itself
                # re-binds and rejects.
                card_open = build_proposal_card(
                    proposal,
                    findings=findings_from_fixture_pack(ROOT),
                    workspace=ROOT,
                )
                object.__setattr__(card_open, "findings", (finding,))
                with self.assertRaises(OnlyWhenBudgetError) as ctx_open:
                    open_proposal_card(
                        card_open,
                        now_unix=1,
                        workspace=ROOT,
                        proposal=proposal,
                    )
                self.assertRegex(
                    str(ctx_open.exception).lower(),
                    r"period|year-month|observed total",
                )

    def test_astra_run16_p2_prefixed_dollar_casefold_and_a_dollar(self) -> None:
        # P2-04 / P3-09: A$ / us$ / a$ must refuse like US$. Document path
        # must use the fixture schema string (integer schema=1 fails earlier
        # with ``schema must be a non-empty string`` and masks the label gate).
        for money in (
            "Paid 12 A$",
            "Paid 12 us$",
            "Paid 12 a$",
            "Paid 12 Us$",
            "12 a$",
            "A$ 12",
        ):
            with self.subTest(label=money):
                self.assertTrue(
                    budget_mod._budget_visible_text_has_money_surface(money),
                    msg=f"missed prefixed dollar in {money!r}",
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    budget_mod.BudgetCategory(
                        category_id="subscriptions",
                        label=money,
                        limit_eur=Decimal("35.00"),
                    )
                self.assertRegex(str(ctx.exception).lower(), r"money figure")
                doc = {
                    "schema": budget_mod.SCHEMA_KIND_BUDGET_DOCUMENT,
                    "currency": "EUR",
                    "planned_annual_total_eur": "1200.00",
                    "categories": [
                        {
                            "id": "subscriptions",
                            "label": money,
                            "limit_eur": "35.00",
                        }
                    ],
                    "notes": "ok",
                }
                with self.assertRaises(OnlyWhenBudgetError) as ctx_doc:
                    parse_budget_document(doc)
                self.assertRegex(str(ctx_doc.exception).lower(), r"money figure")
                self.assertNotRegex(
                    str(ctx_doc.exception).lower(), r"schema must be"
                )
        # Control: valid schema + plain label still parses.
        ok_doc = {
            "schema": budget_mod.SCHEMA_KIND_BUDGET_DOCUMENT,
            "currency": "EUR",
            "planned_annual_total_eur": "1200.00",
            "categories": [
                {
                    "id": "subscriptions",
                    "label": "Groceries",
                    "limit_eur": "35.00",
                }
            ],
            "notes": "ok",
        }
        parsed = parse_budget_document(ok_doc)
        self.assertEqual(parsed.categories[0].label, "Groceries")

    def test_astra_run16_p2_monthly_claim_matcher_is_linear(self) -> None:
        # P2-05: long alphanumeric finding ids must not catastrophic-backtrack.
        fid = "november-household-subscriptions-2026"
        t0 = time.perf_counter()
        for _ in range(50):
            self.assertFalse(budget_mod._text_claims_observed_total(fid))
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.05)
        # Card construction path previously took ~2s on this id.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        finding = self._partial_november_merchant_observation(finding_id=fid)
        t0 = time.perf_counter()
        card = build_proposal_card(
            proposal, findings=(finding,), workspace=ROOT
        )
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.5)
        self.assertEqual(card.findings[0].finding_id, fid)

    def test_astra_run16_p2_letter_heavy_budget_label_is_linear(self) -> None:
        # P2-06: ``EUR `` + ``A``*n must stay near-linear (digitless prefilter).
        for n in (256, 1024, 2048):
            label = "EUR " + ("A" * n)
            with self.subTest(n=n):
                t0 = time.perf_counter()
                self.assertFalse(
                    budget_mod._budget_visible_text_has_money_surface(label)
                )
                cat = budget_mod.BudgetCategory(
                    category_id="subscriptions",
                    label=label,
                    limit_eur=Decimal("35.00"),
                )
                elapsed = time.perf_counter() - t0
                self.assertEqual(cat.label, label)
                self.assertLess(elapsed, 0.05)

    def test_astra_run16_p3_escaped_quote_row_id_redacts_amount(self) -> None:
        # P3-01: redaction must not stop at an escaped quote inside the id.
        raw = r"finding cites unknown evidence row_id 'item_\'_EUR999,00'"
        sanitized = budget_mod._sanitize_evidence_bind_error(raw)
        self.assertNotIn("EUR999", sanitized)
        self.assertNotIn("999,00", sanitized)
        self.assertIn("<redacted>", sanitized)
        self.assertRegex(sanitized, r"row_id\s+'<redacted>'")

    def test_astra_run16_p3_source_selection_redacts_path_money(self) -> None:
        # P3-02: monetary literals in source_relpath must not print in refusal.
        finding = findings_from_fixture_pack(ROOT)[0]
        tainted = dataclasses.replace(
            finding.evidence[0],
            source_relpath=(
                "docs/onlywhen/fixtures/statements/invoice_EUR999.00.csv"
            ),
        )
        forged = dataclasses.replace(
            finding, evidence=(tainted,) + finding.evidence[1:]
        )
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(
                proposal, findings=(forged,), workspace=ROOT
            )
        err = str(ctx.exception)
        self.assertRegex(err.lower(), r"not operator-selected|evidence source")
        self.assertNotIn("EUR999.00", err)
        self.assertNotIn("999.00", err)

    def test_astra_run16_p3_csv_header_amount_stays_out_of_budget_context(
        self,
    ) -> None:
        # P3-03: budget wrapper must not retain amount-bearing CSV header errors.
        ws = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(ws, ignore_errors=True))
        stmt = ws / "docs" / "onlywhen" / "fixtures" / "statements"
        stmt.mkdir(parents=True)
        body = "\n".join(
            (
                ROOT / "docs/onlywhen/fixtures/statements/november-charges.csv"
            )
            .read_text(encoding="utf-8")
            .splitlines()[1:]
        )
        rel = "docs/onlywhen/fixtures/statements/november-charges.csv"
        (ws / rel).write_text(
            "date,merchant_alias,category,amount_eur,currency,note,EUR999.00\n"
            + body,
            encoding="utf-8",
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod._load_evidence_index_for_sources(
                ws, [rel], byte_limit=1_000_000
            )
        err = str(ctx.exception)
        self.assertNotIn("EUR999.00", err)
        self.assertNotIn("999.00", err)
        # Retained context must be inspected independently of suppression:
        # ``raise … from None`` can set ``__suppress_context__`` while still
        # holding an amount-bearing ``__context__``.
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)

    def test_astra_run16_p3_rehearsal_byte_limit_is_budget_error(self) -> None:
        # P3-04 / run17 P3-03: input-size refusals must stay inside
        # OnlyWhenBudgetError with no absolute path on message or __context__.
        from runspecimen.onlywhen_snapshots import OnlyWhenSnapshotError

        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            rehearse_budget_patch_on_copy(ROOT, byte_limit=10)
        self.assertIsInstance(ctx.exception, OnlyWhenBudgetError)
        self.assertNotIsInstance(ctx.exception, OnlyWhenSnapshotError)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertRegex(str(ctx.exception).lower(), r"byte_limit|refused")
        err = str(ctx.exception)
        abs_before = str((ROOT / DEFAULT_BUDGET_BEFORE_RELPATH).resolve())
        self.assertNotIn(abs_before, err)
        self.assertNotIn(str(ROOT.resolve()), err)

    def test_astra_run16_p3_load_budget_byte_limit_boundary_no_path_leak(
        self,
    ) -> None:
        # P3-04 / run17 P3-03: exact byte_limit accepts; byte_limit-1 raises
        # path-safe error with cleared exception context.
        from runspecimen.onlywhen_snapshots import OnlyWhenSnapshotError

        abs_path = (ROOT / DEFAULT_BUDGET_BEFORE_RELPATH).resolve()
        size = abs_path.stat().st_size
        ok = load_budget_document_nofollow(
            ROOT, DEFAULT_BUDGET_BEFORE_RELPATH, byte_limit=size
        )
        self.assertEqual(ok.currency, "EUR")

        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            load_budget_document_nofollow(
                ROOT,
                DEFAULT_BUDGET_BEFORE_RELPATH,
                byte_limit=size - 1,
            )
        exc = ctx.exception
        self.assertIsInstance(exc, OnlyWhenBudgetError)
        self.assertNotIsInstance(exc, OnlyWhenSnapshotError)
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        err = str(exc)
        self.assertRegex(err.lower(), r"byte_limit")
        self.assertNotIn(str(abs_path), err)
        self.assertNotIn(str(ROOT.resolve()), err)
        self.assertNotRegex(err, r"(^|[\s:])/(?:tmp|var|home|agent|Users)/")

        # Temp-dir copy: refuse must not embed the absolute /tmp path either.
        ws = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(ws, ignore_errors=True))
        rel = DEFAULT_BUDGET_BEFORE_RELPATH
        target = ws / rel
        target.parent.mkdir(parents=True)
        payload = abs_path.read_bytes()
        target.write_bytes(payload)
        with self.assertRaises(OnlyWhenBudgetError) as ctx_tmp:
            load_budget_document_nofollow(
                ws, rel, byte_limit=max(1, len(payload) - 1)
            )
        tmp_err = str(ctx_tmp.exception)
        self.assertIsNone(ctx_tmp.exception.__cause__)
        self.assertIsNone(ctx_tmp.exception.__context__)
        self.assertNotIn(str(target.resolve()), tmp_err)
        self.assertNotIn(str(ws.resolve()), tmp_err)
        self.assertRegex(tmp_err.lower(), r"byte_limit")

    def test_astra_run17_p2_reversed_and_glued_period_ids_refuse_partial(
        self,
    ) -> None:
        # P2-01: reversed numeric period, glued month+year, and glued
        # observed+month must trigger the completeness seal.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        for fid in (
            "total-2026-11",
            "total-for-2026-11",
            "november2026-total",
            "nov2026-total",
            "observednovember-total",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(
                    budget_mod._text_claims_observed_total(fid),
                    msg=f"{fid!r} must claim observed/monthly total",
                )
                finding = self._partial_november_merchant_observation(
                    finding_id=fid
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        proposal, findings=(finding,), workspace=ROOT
                    )
                self.assertRegex(
                    str(ctx.exception).lower(),
                    r"observed total|every evidence row|complete|period",
                )
                self.assertNotIn("30.00", str(ctx.exception))
                full = findings_from_fixture_pack(ROOT)
                card_ok = build_proposal_card(
                    proposal, findings=full, workspace=ROOT
                )
                payload = card_ok.to_dict()
                payload.pop("finding_prose", None)
                payload["findings"] = [serialize_finding(finding)]
                payload["evidence"] = [
                    {
                        "finding_id": finding.finding_id,
                        "content_sha256": budget_mod._finding_content_digest(
                            finding
                        ),
                    }
                ]
                with self.assertRaises(OnlyWhenBudgetError) as ctx_r:
                    proposal_card_from_dict(
                        payload, proposal=proposal, workspace=ROOT
                    )
                self.assertRegex(
                    str(ctx_r.exception).lower(),
                    r"observed total|every evidence row|complete|period|binding",
                )
                card_open = build_proposal_card(
                    proposal,
                    findings=findings_from_fixture_pack(ROOT),
                    workspace=ROOT,
                )
                object.__setattr__(card_open, "findings", (finding,))
                with self.assertRaises(OnlyWhenBudgetError) as ctx_open:
                    open_proposal_card(
                        card_open,
                        now_unix=1,
                        workspace=ROOT,
                        proposal=proposal,
                    )
                self.assertRegex(
                    str(ctx_open.exception).lower(),
                    r"observed total|every evidence row|complete|period",
                )

    def test_astra_run17_p2_contradictory_unbound_periods_refuse(self) -> None:
        # P2-02: month-name claims that contradict cited evidence (including
        # unbound ``december-total`` with empty YYYY-MM set) must refuse.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        full = findings_from_fixture_pack(ROOT)[0]
        for fid in (
            "december-total",
            "october-observed-total",
            "decembertotal-2026",
            "observeddecembertotal2026",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(budget_mod._text_claims_observed_total(fid))
                months = budget_mod._extract_claimed_month_numbers(fid)
                self.assertTrue(months)
                self.assertNotIn("11", months)
                finding = make_finding(
                    finding_id=fid,
                    kind=full.kind,
                    certainty=full.certainty,
                    title=full.title,
                    summary=full.summary,
                    currency=full.currency,
                    amount=full.amount,
                    evidence=full.evidence,
                    calculation=full.calculation,
                    labels=full.labels,
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        proposal, findings=(finding,), workspace=ROOT
                    )
                err = str(ctx.exception).lower()
                self.assertRegex(err, r"period|year-month|observed total")
                self.assertNotIn("39.00", str(ctx.exception))
                card_ok = build_proposal_card(
                    proposal,
                    findings=findings_from_fixture_pack(ROOT),
                    workspace=ROOT,
                )
                payload = card_ok.to_dict()
                payload.pop("finding_prose", None)
                payload["findings"] = [serialize_finding(finding)]
                payload["evidence"] = [
                    {
                        "finding_id": finding.finding_id,
                        "content_sha256": budget_mod._finding_content_digest(
                            finding
                        ),
                    }
                ]
                with self.assertRaises(OnlyWhenBudgetError) as ctx_r:
                    proposal_card_from_dict(
                        payload, proposal=proposal, workspace=ROOT
                    )
                self.assertRegex(
                    str(ctx_r.exception).lower(),
                    r"period|year-month|observed total|binding",
                )
                card_open = build_proposal_card(
                    proposal,
                    findings=findings_from_fixture_pack(ROOT),
                    workspace=ROOT,
                )
                object.__setattr__(card_open, "findings", (finding,))
                with self.assertRaises(OnlyWhenBudgetError) as ctx_open:
                    open_proposal_card(
                        card_open,
                        now_unix=1,
                        workspace=ROOT,
                        proposal=proposal,
                    )
                self.assertRegex(
                    str(ctx_open.exception).lower(),
                    r"period|year-month|observed total",
                )

    def test_astra_run17_p2_prefixed_dollar_billing_suffix_refused(self) -> None:
        # P2-03: adjoining billing text after prefixed dollars must refuse.
        for money in (
            "Paid 12 US$monthly",
            "Paid 12 A$per month",
            "Billed 12CA$monthly",
            "12 US$yearly",
            "40 AU$perseat",
        ):
            with self.subTest(label=money):
                self.assertTrue(
                    budget_mod._budget_visible_text_has_money_surface(money),
                    msg=f"missed prefixed dollar billing suffix in {money!r}",
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    budget_mod.BudgetCategory(
                        category_id="subscriptions",
                        label=money,
                        limit_eur=Decimal("35.00"),
                    )
                self.assertRegex(str(ctx.exception).lower(), r"money figure")
                doc = {
                    "schema": budget_mod.SCHEMA_KIND_BUDGET_DOCUMENT,
                    "currency": "EUR",
                    "planned_annual_total_eur": "1200.00",
                    "categories": [
                        {
                            "id": "subscriptions",
                            "label": "Groceries",
                            "limit_eur": "35.00",
                        }
                    ],
                    "notes": money,
                }
                with self.assertRaises(OnlyWhenBudgetError) as ctx_notes:
                    parse_budget_document(doc)
                self.assertRegex(
                    str(ctx_notes.exception).lower(), r"money figure"
                )

    def test_astra_run17_p2_letter_heavy_label_with_digit_is_linear(
        self,
    ) -> None:
        # P2-04: ``EUR `` + ``A``*n + `` 1`` must stay near-linear (trailing
        # digit must not re-enter quadratic letter-prefix ISO matching).
        timings = []
        for n in (512, 1024, 2048):
            label = "EUR " + ("A" * n) + " 1"
            with self.subTest(n=n):
                t0 = time.perf_counter()
                self.assertFalse(
                    budget_mod._budget_visible_text_has_money_surface(label)
                )
                cat = budget_mod.BudgetCategory(
                    category_id="subscriptions",
                    label=label,
                    limit_eur=Decimal("35.00"),
                )
                elapsed = time.perf_counter() - t0
                timings.append(elapsed)
                self.assertEqual(cat.label, label)
                self.assertLess(elapsed, 0.05)
        # Doubling n must not roughly quadruple runtime.
        self.assertLess(timings[1], max(0.02, timings[0] * 3.5))
        self.assertLess(timings[2], max(0.03, timings[1] * 3.5))

    def test_astra_run17_p3_source_selection_redacts_integer_path_money(
        self,
    ) -> None:
        # P3-01: integer / single-fraction / glued ISO filenames must redact.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        finding = findings_from_fixture_pack(ROOT)[0]
        for rel in (
            "docs/onlywhen/fixtures/statements/invoice_EUR999.csv",
            "docs/onlywhen/fixtures/statements/invoice_EUR999.5.csv",
            "docs/onlywhen/fixtures/statements/invoiceEUR999.00.csv",
        ):
            with self.subTest(source_relpath=rel):
                tainted = dataclasses.replace(
                    finding.evidence[0], source_relpath=rel
                )
                forged = dataclasses.replace(
                    finding, evidence=(tainted,) + finding.evidence[1:]
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        proposal, findings=(forged,), workspace=ROOT
                    )
                err = str(ctx.exception)
                self.assertRegex(
                    err.lower(), r"not operator-selected|evidence source"
                )
                self.assertNotIn("EUR999", err)
                self.assertNotIn("999.5", err)
                self.assertNotIn("999.00", err)
                self.assertNotIn("999", err)

    def test_astra_run17_p3_evidence_byte_limit_clears_context(self) -> None:
        # P3-03: evidence-load byte_limit refusals clear __context__ too.
        from runspecimen.onlywhen_snapshots import OnlyWhenSnapshotError

        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod._load_evidence_index_for_sources(
                ROOT,
                ["docs/onlywhen/fixtures/statements/november-charges.csv"],
                byte_limit=10,
            )
        self.assertIsInstance(ctx.exception, OnlyWhenBudgetError)
        self.assertNotIsInstance(ctx.exception, OnlyWhenSnapshotError)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        err = str(ctx.exception)
        self.assertRegex(err.lower(), r"byte_limit|refused")
        self.assertNotIn(str(ROOT.resolve()), err)
        self.assertNotRegex(err, r"(^|[\s:])/(?:tmp|var|home|agent|Users)/")


class OnlyWhenBudgetAstraRun19Tests(unittest.TestCase):
    """Codex Astra run19 — PR-specific P2/P3 closures on PR #133."""

    def _partial_november_merchant_observation(
        self, *, finding_id: str
    ) -> object:
        return OnlyWhenBudgetCursorSourceQaDoNotShipTests(
        )._partial_november_merchant_observation(finding_id=finding_id)

    def test_astra_run19_p2_mm_yyyy_numeric_period_ids_refuse_partial(
        self,
    ) -> None:
        # P2-01: month-before-year numeric period ids must trigger the seal.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        for fid in (
            "11-2026-total",
            "total-11-2026",
            "11_2026_total",
            "total_11_2026",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(
                    budget_mod._text_claims_observed_total(fid),
                    msg=f"{fid!r} must claim observed/monthly total",
                )
                self.assertEqual(
                    budget_mod._extract_claimed_year_months(fid), {"2026-11"}
                )
                finding = self._partial_november_merchant_observation(
                    finding_id=fid
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        proposal, findings=(finding,), workspace=ROOT
                    )
                self.assertRegex(
                    str(ctx.exception).lower(),
                    r"observed total|every evidence row|complete|period",
                )
                self.assertNotIn("30.00", str(ctx.exception))

    def test_astra_run19_p2_contradictory_numeric_years_refuse(self) -> None:
        # P2-02: extra / contradictory years beside a matching YYYY-MM must
        # not bind only to the cited evidence month.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        full = findings_from_fixture_pack(ROOT)[0]
        for fid in (
            "2025-2026-11-total",
            "2026-11-and-2025-total",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(budget_mod._text_claims_observed_total(fid))
                claimed = budget_mod._extract_claimed_year_months(fid)
                self.assertIn("2025-11", claimed)
                self.assertIn("2026-11", claimed)
                finding = make_finding(
                    finding_id=fid,
                    kind=full.kind,
                    certainty=full.certainty,
                    title=full.title,
                    summary=full.summary,
                    currency=full.currency,
                    amount=full.amount,
                    evidence=full.evidence,
                    calculation=full.calculation,
                    labels=full.labels,
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        proposal, findings=(finding,), workspace=ROOT
                    )
                self.assertRegex(
                    str(ctx.exception).lower(),
                    r"period|year-month|observed total",
                )
                self.assertNotIn("39.00", str(ctx.exception))

    def test_astra_run19_p2_currency_symbols_refuse_budget_text(self) -> None:
        # P2-03: bare / word-separated currency symbols must refuse.
        for money in (
            "$ amount 12",
            "12 amount $",
            "Subscriptions $",
            "$",
            "€ amount 12",
            "Paid in $ today for 12",
        ):
            with self.subTest(label=money):
                self.assertTrue(
                    budget_mod._budget_visible_text_has_money_surface(money),
                    msg=f"missed currency symbol in {money!r}",
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    budget_mod.BudgetCategory(
                        category_id="subscriptions",
                        label=money,
                        limit_eur=Decimal("35.00"),
                    )
                self.assertRegex(str(ctx.exception).lower(), r"money figure")

    def test_astra_run19_p2_repeated_merchant_label_is_linear(self) -> None:
        # P2-04: ordinary merchant stems repeated with a leading digit must
        # stay near-linear (growth assertion, not a fixed wall-clock ceiling).
        timings = []
        sizes = (32, 64, 128)
        for n in sizes:
            label = "1 Cadence " * n
            with self.subTest(n=n, stem="Cadence"):
                self.assertLessEqual(len(label), budget_mod._MAX_STRING_CHARS)
                t0 = time.perf_counter()
                cat = budget_mod.BudgetCategory(
                    category_id="subscriptions",
                    label=label,
                    limit_eur=Decimal("35.00"),
                )
                elapsed = time.perf_counter() - t0
                timings.append(elapsed)
                self.assertEqual(cat.label, label)
        # Doubling n must not roughly quadruple runtime.
        self.assertLess(timings[1], max(0.05, timings[0] * 3.5))
        self.assertLess(timings[2], max(0.05, timings[1] * 3.5))
        for stem in ("1 Audible ", "51 Eurostore "):
            stem_timings = []
            for n in (32, 64):
                label = stem * n
                with self.subTest(n=n, stem=stem.strip()):
                    self.assertLessEqual(
                        len(label), budget_mod._MAX_STRING_CHARS
                    )
                    t0 = time.perf_counter()
                    cat = budget_mod.BudgetCategory(
                        category_id="subscriptions",
                        label=label,
                        limit_eur=Decimal("35.00"),
                    )
                    stem_timings.append(time.perf_counter() - t0)
                    self.assertEqual(cat.label, label)
            self.assertLess(
                stem_timings[1], max(0.05, stem_timings[0] * 3.5)
            )

    def test_astra_run19_p3_merchant_names_are_not_calendar_months(
        self,
    ) -> None:
        # P3-01: ordinary merchant stems must not invent mar/dec months.
        for text in (
            "Walmart",
            "Market Street",
            "Marriott",
            "Decathlon",
            "november-market-total",
        ):
            with self.subTest(text=text):
                months = budget_mod._extract_claimed_month_numbers(text)
                if text == "november-market-total":
                    self.assertEqual(months, {"11"})
                    self.assertTrue(
                        budget_mod._text_claims_observed_total(text)
                    )
                else:
                    self.assertEqual(months, set())
                expanded = budget_mod._expand_glued_claim_token_boundaries(
                    text
                ).casefold()
                self.assertNotRegex(expanded, r"\bmar\b")
                self.assertNotRegex(expanded, r"\bdec\b")

    def test_astra_run19_p3_money_amounts_are_not_calendar_years(self) -> None:
        # P3-02: four-digit money majors / cents must not invent periods.
        for text in (
            "Observed November total €1026.00",
            "Observed November total €1,026.00",
            "Observed November total €1000.03",
            "November total 1000.03",
        ):
            with self.subTest(text=text):
                claimed = budget_mod._extract_claimed_year_months(text)
                self.assertNotIn("1026-11", claimed)
                self.assertNotIn("1000-03", claimed)
                self.assertNotIn("1000-11", claimed)
                months = budget_mod._extract_claimed_month_numbers(text)
                if "1000.03" in text and "November" not in text:
                    self.assertNotIn("03", months)
                else:
                    self.assertEqual(months, {"11"})

    def test_astra_run19_p3_source_selection_redacts_letter_digit_iso_paths(
        self,
    ) -> None:
        # P3-03: ``a999_USD`` / ``Q999_EUR`` path money must not print.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        finding = findings_from_fixture_pack(ROOT)[0]
        for rel in (
            "docs/onlywhen/fixtures/statements/invoice_a999_USD.csv",
            "docs/onlywhen/fixtures/statements/invoice_Q999_EUR.csv",
            "docs/onlywhen/fixtures/statements/invoice_EUR999.00.csv",
        ):
            with self.subTest(source_relpath=rel):
                safe = budget_mod._redact_diagnostic_money_literals(rel)
                self.assertNotIn("999", safe)
                self.assertNotIn("a999", safe)
                self.assertNotIn("Q999", safe)
                self.assertNotIn("EUR999", safe)
                tainted = dataclasses.replace(
                    finding.evidence[0], source_relpath=rel
                )
                forged = dataclasses.replace(
                    finding, evidence=(tainted,) + finding.evidence[1:]
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        proposal, findings=(forged,), workspace=ROOT
                    )
                err = str(ctx.exception)
                self.assertRegex(
                    err.lower(), r"not operator-selected|evidence source"
                )
                self.assertNotIn("999", err)
                self.assertNotIn("a999", err)
                self.assertNotIn("Q999", err)
                self.assertNotIn("EUR999", err)


class OnlyWhenBudgetAstraRun20OpenP2Tests(unittest.TestCase):
    """Independent QA — close open PR-specific P2s on PR #133."""

    def _partial_november_merchant_observation(
        self, *, finding_id: str
    ) -> object:
        return OnlyWhenBudgetCursorSourceQaDoNotShipTests(
        )._partial_november_merchant_observation(finding_id=finding_id)

    def test_p2_open_a_billing_token_past_scan_cap_refused(self) -> None:
        # P2-OPEN-A: Fee after 16+ filler tokens must still refuse.
        for n in (15, 16, 32, 64, 256):
            label = "12 Cadence " + ("x " * n) + "Fee"
            with self.subTest(n=n):
                self.assertLessEqual(len(label), budget_mod._MAX_STRING_CHARS)
                self.assertTrue(
                    budget_mod._budget_visible_text_has_money_surface(label),
                    msg=f"n={n} must refuse Fee past former 16-token cap",
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    budget_mod.BudgetCategory(
                        category_id="subscriptions",
                        label=label,
                        limit_eur=Decimal("35.00"),
                    )
                self.assertRegex(str(ctx.exception).lower(), r"money figure")
        # Ordinary stem without a billing token still accepts.
        ok = "12 Cadence " + ("x " * 64)
        self.assertFalse(
            budget_mod._budget_visible_text_has_money_surface(ok)
        )
        cat = budget_mod.BudgetCategory(
            category_id="subscriptions",
            label=ok,
            limit_eur=Decimal("35.00"),
        )
        self.assertEqual(cat.label, ok)

    def test_p2_open_a_repeated_stem_with_far_fee_is_linear(self) -> None:
        # P2-OPEN-A: full-stream billing scan must stay O(n) by op count
        # (wall-clock samples of 5/20/80 ms previously still passed).
        import runspecimen.onlywhen_findings as findings_mod

        sizes = (64, 128, 256)
        ops_by_n = []
        for n in sizes:
            label = ("1 Cadence " * n) + "Fee"
            with self.subTest(n=n):
                self.assertLessEqual(len(label), budget_mod._MAX_STRING_CHARS)
                findings_mod._ALIAS_BILLING_SCAN_OPS = [0]
                try:
                    hit = budget_mod._budget_visible_text_has_money_surface(
                        label
                    )
                    ops = findings_mod._ALIAS_BILLING_SCAN_OPS[0]
                finally:
                    findings_mod._ALIAS_BILLING_SCAN_OPS = None
                ops_by_n.append(ops)
                self.assertTrue(hit)
                # Deterministic linear bound: ops grow with input length.
                self.assertLessEqual(ops, 80 * len(label))
        # Doubling repeated stems must not roughly quadruple scan ops.
        self.assertLess(ops_by_n[1], ops_by_n[0] * 2.5)
        self.assertLess(ops_by_n[2], ops_by_n[1] * 2.5)
        # Spot-check BudgetCategory still refuses the far-Fee label.
        with self.assertRaises(OnlyWhenBudgetError):
            budget_mod.BudgetCategory(
                category_id="subscriptions",
                label=("1 Cadence " * 64) + "Fee",
                limit_eur=Decimal("35.00"),
            )

    def test_p2_open_b_glued_yyyymm_mmyyyy_total_ids_refuse_partial(
        self,
    ) -> None:
        # P2-OPEN-B: glued YYYYMM / MMYYYY + total must trigger the seal.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        for fid in (
            "202611-total",
            "total202611",
            "112026-total",
            "total112026",
            "202611total",
            "total_202611",
            "total-202611",
            "202611_total",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(
                    budget_mod._text_claims_observed_total(fid),
                    msg=f"{fid!r} must claim observed/monthly total",
                )
                self.assertEqual(
                    budget_mod._extract_claimed_year_months(fid), {"2026-11"}
                )
                finding = self._partial_november_merchant_observation(
                    finding_id=fid
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        proposal, findings=(finding,), workspace=ROOT
                    )
                self.assertRegex(
                    str(ctx.exception).lower(),
                    r"observed total|every evidence row|complete|period",
                )
                self.assertNotIn("30.00", str(ctx.exception))
        # Unrelated reference-like 6-digit runs must not invent a total claim.
        for fid in (
            "123456-total",
            "order-999999",
            "total999999",
        ):
            with self.subTest(non_claim=fid):
                self.assertFalse(
                    budget_mod._text_claims_observed_total(fid),
                    msg=f"{fid!r} must not claim glued period total",
                )
                self.assertEqual(
                    budget_mod._extract_claimed_year_months(fid), set()
                )
        # Period-shaped but invalid/OOR compact tokens (``201313`` / ``194912``)
        # must claim so the defect gate can refuse them (run21 / run26).
        for fid in ("201313-total", "194912-total", "total-201313"):
            with self.subTest(defect_claim=fid):
                self.assertTrue(
                    budget_mod._text_claims_observed_total(fid),
                    msg=f"{fid!r} must claim so the period defect gate runs",
                )
                self.assertTrue(
                    budget_mod._surface_has_period_claim_defect(fid),
                    msg=f"{fid!r} must be a period claim defect",
                )


class OnlyWhenBudgetCoverageRegressionTests(unittest.TestCase):
    def test_protected_mode_still_refuses_without_docker_proofs(self) -> None:
        _ = handoff_subscriptions_limit_patch()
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


class OnlyWhenBudgetAstraRun21PrSpecificTests(unittest.TestCase):
    """Codex Astra run21 — close remaining PR-specific P2/P3 on #133."""

    def _partial_november_merchant_observation(self, *, finding_id: str):
        return OnlyWhenBudgetCursorSourceQaDoNotShipTests(
        )._partial_november_merchant_observation(finding_id=finding_id)

    def _complete_november_finding(
        self,
        *,
        finding_id: str,
        title: Optional[str] = None,
        summary_kind: str = SUMMARY_TEMPLATE_MONTHLY_TOTAL_EQUATION,
        merchant_alias: Optional[str] = None,
        first_amount: Optional[Decimal] = None,
        top_merchant_alias: Optional[str] = None,
        top_merchant_amount: Optional[Decimal] = None,
    ):
        base = findings_from_fixture_pack(ROOT)[0]
        evidence = list(base.evidence)
        if merchant_alias is not None:
            evidence[0] = dataclasses.replace(
                evidence[0], merchant_alias=merchant_alias
            )
        if first_amount is not None:
            evidence[0] = dataclasses.replace(
                evidence[0], amount=first_amount
            )
        if top_merchant_alias is not None:
            # Replace the largest-amount merchant so rendered
            # total_with_count_and_top summaries name *top_merchant_alias*.
            top_i = max(range(len(evidence)), key=lambda i: evidence[i].amount)
            evidence[top_i] = dataclasses.replace(
                evidence[top_i],
                merchant_alias=top_merchant_alias,
                amount=(
                    top_merchant_amount
                    if top_merchant_amount is not None
                    else evidence[top_i].amount
                ),
            )
        cites = tuple(evidence)
        rebuild_calc = (
            merchant_alias is not None
            or first_amount is not None
            or top_merchant_alias is not None
        )
        if rebuild_calc:
            total = sum((c.amount for c in cites), Decimal("0.00"))
            steps = tuple(
                CalculationStep(
                    op="addend",
                    label=render_addend_step_label(cite),
                    amount=cite.amount,
                    currency=cite.currency,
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
            calc = CalculationTrace(
                expression=render_finding_expression(cites, amount=total),
                result_amount=total,
                result_currency="EUR",
                steps=steps,
            )
            amount = total
        else:
            calc = base.calculation
            amount = base.amount
        summary = render_finding_summary(summary_kind, cites)
        return make_finding(
            finding_id=finding_id,
            kind=base.kind,
            certainty=base.certainty,
            title=title or base.title,
            summary=summary,
            currency="EUR",
            amount=amount,
            evidence=cites,
            calculation=calc,
            labels=base.labels,
        )

    def _assert_refuses_partial_on_all_paths(
        self, proposal, finding, *, pattern: str
    ) -> None:
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            build_proposal_card(
                proposal, findings=(finding,), workspace=ROOT
            )
        self.assertRegex(str(ctx.exception).lower(), pattern)
        self.assertNotIn("30.00", str(ctx.exception))
        card_ok = build_proposal_card(
            proposal,
            findings=findings_from_fixture_pack(ROOT),
            workspace=ROOT,
        )
        payload = card_ok.to_dict()
        payload.pop("finding_prose", None)
        payload["findings"] = [serialize_finding(finding)]
        payload["evidence"] = [
            {
                "finding_id": finding.finding_id,
                "content_sha256": budget_mod._finding_content_digest(finding),
            }
        ]
        with self.assertRaises(OnlyWhenBudgetError) as ctx_r:
            proposal_card_from_dict(
                payload, proposal=proposal, workspace=ROOT
            )
        self.assertRegex(str(ctx_r.exception).lower(), pattern)
        card_open = build_proposal_card(
            proposal,
            findings=findings_from_fixture_pack(ROOT),
            workspace=ROOT,
        )
        object.__setattr__(card_open, "findings", (finding,))
        with self.assertRaises(OnlyWhenBudgetError) as ctx_o:
            open_proposal_card(
                card_open, now_unix=1, workspace=ROOT, proposal=proposal
            )
        self.assertRegex(str(ctx_o.exception).lower(), pattern)

    def test_p2_01_second_numeric_id_keeps_compact_period_claim(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        for fid in (
            "total-202611-ref-123456",
            "total-202611-report-000123",
            "total-112026-ref-123456",
            "total-202611-000001",
            # Preceding numeric reference must not hide the valid period.
            "ref-123456-202611-total",
            "123456-ref-202611-total",
            "000123-202611-total",
            "123456-ref-112026-total",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(budget_mod._text_claims_observed_total(fid))
                self.assertEqual(
                    budget_mod._extract_claimed_year_months(fid), {"2026-11"}
                )
                finding = self._partial_november_merchant_observation(
                    finding_id=fid
                )
                self._assert_refuses_partial_on_all_paths(
                    proposal,
                    finding,
                    pattern=(
                        r"observed total|every evidence row|complete|period"
                    ),
                )

    def test_p2_02_invalid_and_bare_years_refuse(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        full = findings_from_fixture_pack(ROOT)[0]
        for fid in (
            "monthly-total-2025",
            "monthly-total-2026-13",
            "monthly-total-13-2026",
            "monthly-total-2026-00",
            "november-1999-total",
            "monthly-total-1999-12",
            # Invalid / out-of-range compact YYYYMM / MMYYYY must fail closed.
            "monthly-total-202613",
            "monthly-total-132026",
            "monthly-total-199912",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(budget_mod._text_claims_observed_total(fid))
                self.assertTrue(
                    budget_mod._surface_has_period_claim_defect(fid)
                )
                finding = make_finding(
                    finding_id=fid,
                    kind=full.kind,
                    certainty=full.certainty,
                    title=full.title,
                    summary=full.summary,
                    currency=full.currency,
                    amount=full.amount,
                    evidence=full.evidence,
                    calculation=full.calculation,
                    labels=full.labels,
                )
                self._assert_refuses_partial_on_all_paths(
                    proposal,
                    finding,
                    pattern=r"period|year-month|observed total",
                )

    def test_p2_03_abbreviated_month_ids_refuse_keep_merchants(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        for fid in (
            "novcharges-total",
            "novspendingtotal",
            "total-novcharges",
            "maycharges-total",
            # Compound financial wording glued to month names.
            "novemberspend-total",
            "chargesnovember-total",
            "novemberbills-total",
            "total-novemberpayments",
            "decemberfees-total",
            "decemberbills-total",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(budget_mod._text_claims_observed_total(fid))
                finding = self._partial_november_merchant_observation(
                    finding_id=fid
                )
                self._assert_refuses_partial_on_all_paths(
                    proposal,
                    finding,
                    pattern=(
                        r"observed total|every evidence row|complete|period"
                    ),
                )
        # Complete €39 with contradictory abbreviated month must still refuse.
        full = findings_from_fixture_pack(ROOT)[0]
        for fid in ("deccharges-total", "decemberfees-total", "decemberbills-total"):
            with self.subTest(contradictory=fid):
                dec = make_finding(
                    finding_id=fid,
                    kind=full.kind,
                    certainty=full.certainty,
                    title=full.title,
                    summary=full.summary,
                    currency=full.currency,
                    amount=full.amount,
                    evidence=full.evidence,
                    calculation=full.calculation,
                    labels=full.labels,
                )
                self.assertTrue(budget_mod._text_claims_observed_total(fid))
                self._assert_refuses_partial_on_all_paths(
                    proposal, dec, pattern=r"period|year-month|observed total"
                )
        for merchant in ("Walmart", "Marriott", "Decathlon", "Target"):
            with self.subTest(merchant=merchant):
                self.assertFalse(
                    budget_mod._text_claims_observed_total(merchant)
                )
                self.assertEqual(
                    budget_mod._extract_claimed_month_numbers(merchant), set()
                )

    def test_p2_04_cadence_digit_billing_suffix_refused(self) -> None:
        for label in (
            "12 Cadence2Fee",
            "999 Cadence2MonthlyFee",
            "999 Cadence2ndPayment",
            "999 Cadence2Billing",
            # Space-separated digit+UPPER billing must split digit↔letter.
            "12 Cadence 2FEE",
            "12 Cadence 2BILLING",
            "12 Cadence 2FEE2",
            "999 Cadence 2PAYMENT",
        ):
            with self.subTest(label=label):
                self.assertTrue(
                    budget_mod._budget_visible_text_has_money_surface(label)
                )
                with self.assertRaises(OnlyWhenBudgetError):
                    budget_mod.BudgetCategory(
                        category_id="subscriptions",
                        label=label,
                        limit_eur=Decimal("35.00"),
                    )
                with self.assertRaises(OnlyWhenBudgetError):
                    budget_mod.BudgetDocument(
                        schema=budget_mod.SCHEMA_KIND_BUDGET_DOCUMENT,
                        currency="EUR",
                        planned_annual_total_eur=Decimal("1200.00"),
                        categories=(
                            budget_mod.BudgetCategory(
                                category_id="subscriptions",
                                label="Subscriptions",
                                limit_eur=Decimal("35.00"),
                            ),
                        ),
                        notes=label,
                    )
        # Ordinary allowlisted stem without billing stays accepted.
        self.assertFalse(
            budget_mod._budget_visible_text_has_money_surface("12 Cadence")
        )

    def test_p2_05_billing_index_is_linear(self) -> None:
        import runspecimen.onlywhen_findings as findings_mod

        for n in (1024, 4096, 8192):
            label = ("A" * n) + " 1 Cadence"
            with self.subTest(n=n):
                findings_mod._ALIAS_BILLING_SCAN_OPS = [0]
                try:
                    self.assertFalse(
                        budget_mod._budget_visible_text_has_money_surface(
                            label
                        )
                    )
                    ops = findings_mod._ALIAS_BILLING_SCAN_OPS[0]
                finally:
                    findings_mod._ALIAS_BILLING_SCAN_OPS = None
                cat = budget_mod.BudgetCategory(
                    category_id="subscriptions",
                    label=label,
                    limit_eur=Decimal("35.00"),
                )
                self.assertEqual(cat.label, label)
                self.assertLessEqual(ops, 80 * len(label))
        repeated = "1 Cadence " * 2048
        findings_mod._ALIAS_BILLING_SCAN_OPS = [0]
        try:
            self.assertFalse(
                budget_mod._budget_visible_text_has_money_surface(repeated)
            )
            repeated_ops = findings_mod._ALIAS_BILLING_SCAN_OPS[0]
        finally:
            findings_mod._ALIAS_BILLING_SCAN_OPS = None
        self.assertLessEqual(repeated_ops, 80 * len(repeated))
        # Mixed-case billing + long trailing digit run must stay O(n)
        # by character-copy / scan ops (not wall-clock).
        fee_ops = []
        for n in (1024, 2048, 4096, 8192):
            label = "FeE" + "2" * n + " 1 Cadence"
            with self.subTest(fee_n=n):
                findings_mod._ALIAS_BILLING_SCAN_OPS = [0]
                try:
                    budget_mod._budget_visible_text_has_money_surface(label)
                    ops = findings_mod._ALIAS_BILLING_SCAN_OPS[0]
                finally:
                    findings_mod._ALIAS_BILLING_SCAN_OPS = None
                fee_ops.append(ops)
                self.assertLessEqual(ops, 40 * len(label))
        for i in range(len(fee_ops) - 1):
            self.assertLess(
                fee_ops[i + 1],
                fee_ops[i] * 2.5,
                msg="FeE+digits billing scan must stay near-linear in ops",
            )
        # Trailing mixed-case billing after Cadence still refuses.
        self.assertTrue(
            budget_mod._budget_visible_text_has_money_surface(
                "1 Cadence FeE" + "2" * 64
            )
        )
        # Keep P2-04 closed under the linear index.
        self.assertTrue(
            budget_mod._budget_visible_text_has_money_surface(
                "12 Cadence2Fee"
            )
        )
        self.assertTrue(
            budget_mod._budget_visible_text_has_money_surface(
                "12 Cadence 2FEE"
            )
        )

    def test_p2_06_open_binds_card_to_sealed_proposal(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        card = build_proposal_card(
            proposal,
            findings=findings_from_fixture_pack(ROOT),
            workspace=ROOT,
        )
        # Happy path still opens against the matching sealed proposal.
        opened = open_proposal_card(
            card, now_unix=1, workspace=ROOT, proposal=proposal
        )
        self.assertEqual(opened.state, ACTIVITY_STATE_CARD_OPENED)
        # Card against a different sealed proposal must refuse.
        other = parse_proposal(
            {
                **proposal.to_dict(),
                "proposal_id": "other-proposal-id-must-not-match",
            }
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx_id:
            open_proposal_card(
                card, now_unix=1, workspace=ROOT, proposal=other
            )
        self.assertRegex(
            str(ctx_id.exception).lower(),
            r"proposal_id|sealed proposal",
        )
        other_rev = parse_proposal(
            {**proposal.to_dict(), "revision": proposal.revision + 7}
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx_rev:
            open_proposal_card(
                card, now_unix=1, workspace=ROOT, proposal=other_rev
            )
        self.assertRegex(
            str(ctx_rev.exception).lower(),
            r"proposal_revision|sealed proposal",
        )
        other_exp = parse_proposal(
            {
                **proposal.to_dict(),
                "expires_at_unix": proposal.expires_at_unix + 99_999,
            }
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx_exp:
            open_proposal_card(
                card, now_unix=1, workspace=ROOT, proposal=other_exp
            )
        self.assertRegex(
            str(ctx_exp.exception).lower(),
            r"expires_at_unix|sealed proposal",
        )
        # session_id / input_hashes / expected_effects / idempotency_key
        # must also bind to the sealed proposal revision.
        other_sess = parse_proposal(
            {**proposal.to_dict(), "session_id": "sess-must-not-match"}
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx_sess:
            open_proposal_card(
                card, now_unix=1, workspace=ROOT, proposal=other_sess
            )
        self.assertRegex(
            str(ctx_sess.exception).lower(),
            r"session_id|sealed proposal",
        )
        other_idem = parse_proposal(
            {
                **proposal.to_dict(),
                "idempotency_key": "idem-must-not-match-r1",
            }
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx_idem:
            open_proposal_card(
                card, now_unix=1, workspace=ROOT, proposal=other_idem
            )
        self.assertRegex(
            str(ctx_idem.exception).lower(),
            r"idempotency_key|sealed proposal",
        )
        other_in = parse_proposal(
            {
                **proposal.to_dict(),
                "input_hashes": {
                    "budget-before.json": "a" * 64,
                },
            }
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx_in:
            open_proposal_card(
                card, now_unix=1, workspace=ROOT, proposal=other_in
            )
        self.assertRegex(
            str(ctx_in.exception).lower(),
            r"input_hashes|sealed proposal",
        )
        other_fx = parse_proposal(
            {
                **proposal.to_dict(),
                "expected_effects": ["must-not-match-effect"],
            }
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx_fx:
            open_proposal_card(
                card, now_unix=1, workspace=ROOT, proposal=other_fx
            )
        self.assertRegex(
            str(ctx_fx.exception).lower(),
            r"expected_effects|sealed proposal",
        )

    def test_p3_01_merchant_month_substrings_accept(self) -> None:
        src_csv = (
            ROOT / "docs/onlywhen/fixtures/statements/november-charges.csv"
        )
        original = src_csv.read_text(encoding="utf-8")
        for merchant in (
            "Marché",
            "Marché Central",
            "Juneberry",
            "Marchesa",
            "Augustine",
            # Ordinary merchants that name calendar words / years when they
            # are the rendered top merchant must not invent period claims.
            "May Mobility",
            "June Bakery",
            "April Coffee",
            "August Home",
            "March of Dimes",
            "Studio 2000",
            "Club 2000",
            "Studio 1999",
        ):
            with self.subTest(merchant=merchant):
                # Direct extraction for the original five month-substring
                # merchants must stay empty (glued tails, not bare month words).
                if merchant in {
                    "Marché",
                    "Marché Central",
                    "Juneberry",
                    "Marchesa",
                    "Augustine",
                }:
                    self.assertEqual(
                        budget_mod._extract_claimed_month_numbers(merchant),
                        set(),
                    )
                    self.assertEqual(
                        budget_mod._extract_claimed_year_months(merchant),
                        set(),
                    )
                ws = Path(tempfile.mkdtemp())
                self.addCleanup(
                    lambda p=ws: shutil.rmtree(p, ignore_errors=True)
                )
                stmt = ws / "docs/onlywhen/fixtures/statements"
                stmt.mkdir(parents=True)
                # Swap the largest-amount merchant (Northline Transit €18)
                # so total_with_count_and_top renders top merchant <candidate>.
                body = original.replace("Northline Transit", merchant, 1)
                rel = "docs/onlywhen/fixtures/statements/november-charges.csv"
                (ws / rel).write_text(body, encoding="utf-8")
                digest = hashlib.sha256((ws / rel).read_bytes()).hexdigest()
                raw_prop = json.loads(
                    PROPOSAL_FIXTURE.read_text(encoding="utf-8")
                )
                raw_prop["evidence_hashes"] = {
                    "november-charges.csv": digest
                }
                proposal = parse_proposal(raw_prop)
                finding = self._complete_november_finding(
                    finding_id="finding-november-total-2026-11",
                    summary_kind=SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP,
                    top_merchant_alias=merchant,
                )
                self.assertIn(
                    f"top merchant {merchant}", finding.summary
                )
                self.assertFalse(
                    budget_mod._finding_has_period_claim_defect(finding)
                )
                claimed_months = budget_mod._finding_claimed_month_numbers(
                    finding
                )
                # finding_id names November; merchant must not add another.
                self.assertEqual(claimed_months, {"11"})
                card = build_proposal_card(
                    proposal, findings=(finding,), workspace=ws
                )
                payload = card.to_dict()
                payload.pop("finding_prose", None)
                rebuilt = proposal_card_from_dict(
                    payload, proposal=proposal, workspace=ws
                )
                self.assertEqual(
                    rebuilt.findings[0].finding_id, finding.finding_id
                )
                self.assertIn(
                    f"top merchant {merchant}",
                    rebuilt.findings[0].summary,
                )

    def test_p3_02_money_amounts_are_not_calendar_periods(self) -> None:
        # Money majors in claim surfaces / charge amounts must not invent
        # calendar periods (``2025-11`` from total €2025.00, March from
        # ``2000.03``, December from ``€202612.00``). Use a temp workspace
        # so sealed digests match.
        src_csv = (
            ROOT / "docs/onlywhen/fixtures/statements/november-charges.csv"
        )
        original = src_csv.read_text(encoding="utf-8")
        for first, needle in (
            (Decimal("1998.00"), "12.00"),
            (Decimal("2000.03"), "12.00"),
            # 202585 + 18 + 9 = 202612 → summary ``€202612.00`` must not
            # invent ``2026-12``.
            (Decimal("202585.00"), "12.00"),
            (Decimal("202612.00"), "12.00"),
        ):
            with self.subTest(first_amount=str(first)):
                ws = Path(tempfile.mkdtemp())
                self.addCleanup(lambda p=ws: shutil.rmtree(p, ignore_errors=True))
                stmt = ws / "docs/onlywhen/fixtures/statements"
                stmt.mkdir(parents=True)
                # Replace only the first charge amount in the CSV body.
                lines = original.splitlines(keepends=True)
                replaced = False
                out_lines = []
                for line in lines:
                    if (not replaced) and needle in line and "Cafe Alba" in line:
                        out_lines.append(line.replace(needle, f"{first:.2f}", 1))
                        replaced = True
                    else:
                        out_lines.append(line)
                self.assertTrue(replaced)
                rel = "docs/onlywhen/fixtures/statements/november-charges.csv"
                (ws / rel).write_text("".join(out_lines), encoding="utf-8")
                digest = hashlib.sha256((ws / rel).read_bytes()).hexdigest()
                raw_prop = json.loads(
                    PROPOSAL_FIXTURE.read_text(encoding="utf-8")
                )
                raw_prop["evidence_hashes"] = {
                    "november-charges.csv": digest
                }
                proposal = parse_proposal(raw_prop)
                finding = self._complete_november_finding(
                    finding_id="finding-november-total-2026-11",
                    first_amount=first,
                    summary_kind=SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP,
                )
                claimed = budget_mod._finding_claimed_year_months(finding)
                self.assertNotIn("2025-11", claimed)
                self.assertNotIn("2000-03", claimed)
                self.assertNotIn("1998-11", claimed)
                self.assertNotIn("2026-12", claimed)
                self.assertNotIn("2025-85", claimed)
                # Period-claim surfaces themselves must not invent calendar
                # periods from the first-charge money majors.
                for surface in budget_mod._finding_period_claim_surfaces(
                    finding
                ):
                    surface_claimed = budget_mod._extract_claimed_year_months(
                        surface
                    )
                    self.assertNotIn("2025-11", surface_claimed)
                    self.assertNotIn("2000-03", surface_claimed)
                    self.assertNotIn("1998-11", surface_claimed)
                    self.assertNotIn("2026-12", surface_claimed)
                    self.assertNotIn("2025-85", surface_claimed)
                # Summary money must not create a period defect either.
                self.assertFalse(
                    budget_mod._finding_has_period_claim_defect(finding)
                )
                card = build_proposal_card(
                    proposal, findings=(finding,), workspace=ws
                )
                payload = card.to_dict()
                payload.pop("finding_prose", None)
                rebuilt = proposal_card_from_dict(
                    payload, proposal=proposal, workspace=ws
                )
                self.assertEqual(len(rebuilt.findings), 1)

    def test_p3_03_selected_evidence_filenames_redact_amounts(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        finding = findings_from_fixture_pack(ROOT)[0]
        money_paths = (
            "docs/onlywhen/fixtures/statements/invoice_EUR999.00.csv",
            "docs/onlywhen/fixtures/statements/invoice_q999.USD.csv",
            "docs/onlywhen/fixtures/statements/invoice_q999€_final.csv",
        )
        for rel in money_paths:
            with self.subTest(path=rel, mode="unselected"):
                safe = budget_mod._redact_diagnostic_money_literals(rel)
                self.assertNotIn("999.00", safe)
                self.assertNotIn("q999.USD", safe)
                self.assertNotIn("q999€", safe)
                self.assertNotIn("999", safe)
                self.assertNotIn("€", safe)
                tainted = dataclasses.replace(
                    finding.evidence[0], source_relpath=rel
                )
                forged = dataclasses.replace(
                    finding, evidence=(tainted,) + finding.evidence[1:]
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        proposal, findings=(forged,), workspace=ROOT
                    )
                err = str(ctx.exception)
                self.assertNotIn("999.00", err)
                self.assertNotIn("q999.USD", err)
                self.assertNotIn("q999€", err)
                self.assertNotIn("999", err)
                self.assertNotIn("€", err)

        # Bare evidence mapping keys must redact too (unresolved-key path).
        with self.assertRaises(OnlyWhenBudgetError) as ctx_key:
            budget_mod._operator_selected_evidence_bindings(
                parse_proposal(
                    {
                        **proposal.to_dict(),
                        "evidence_hashes": {
                            "invoice_EUR999.00.csv": "a" * 64
                        },
                    }
                )
            )
        err_key = str(ctx_key.exception)
        self.assertNotIn("999.00", err_key)
        self.assertNotIn("999", err_key)
        self.assertNotIn("EUR999", err_key)

        selected = "docs/onlywhen/fixtures/statements/invoice_EUR999.00.csv"
        # Selected + missing file.
        ws_miss = Path(tempfile.mkdtemp())
        self.addCleanup(
            lambda p=ws_miss: shutil.rmtree(p, ignore_errors=True)
        )
        raw_miss = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw_miss["evidence_hashes"] = {selected: "a" * 64}
        prop_miss = parse_proposal(raw_miss)
        forged_miss = dataclasses.replace(
            finding,
            evidence=tuple(
                dataclasses.replace(c, source_relpath=selected)
                for c in finding.evidence
            ),
        )
        # Rebuild calc labels for the new source path is unnecessary for the
        # missing-file refusal (fails before bind amount checks).
        with self.assertRaises(OnlyWhenBudgetError) as ctx_miss:
            budget_mod._load_evidence_index_for_sources(
                ws_miss,
                [selected],
                byte_limit=1_000_000,
                evidence_bindings={selected: "a" * 64},
            )
        err_miss = str(ctx_miss.exception)
        self.assertNotIn("999.00", err_miss)
        self.assertNotIn("999", err_miss)

        # Selected + digest mismatch.
        ws_bad = Path(tempfile.mkdtemp())
        self.addCleanup(
            lambda p=ws_bad: shutil.rmtree(p, ignore_errors=True)
        )
        (ws_bad / "docs/onlywhen/fixtures/statements").mkdir(parents=True)
        (ws_bad / selected).write_text("date,merchant_alias\n", encoding="utf-8")
        with self.assertRaises(OnlyWhenBudgetError) as ctx_dig:
            budget_mod._load_evidence_index_for_sources(
                ws_bad,
                [selected],
                byte_limit=1_000_000,
                evidence_bindings={selected: "b" * 64},
            )
        err_dig = str(ctx_dig.exception)
        self.assertNotIn("999.00", err_dig)
        self.assertNotIn("999", err_dig)

        # Construction/reconstruction with unselected q999 path already covered;
        # also refuse construction when selected money path is missing.
        with self.assertRaises(OnlyWhenBudgetError) as ctx_build:
            build_proposal_card(
                prop_miss, findings=(forged_miss,), workspace=ws_miss
            )
        err_build = str(ctx_build.exception)
        self.assertNotIn("999.00", err_build)
        self.assertNotIn("999", err_build)


class OnlyWhenBudgetAstraRun26PrSpecificTests(unittest.TestCase):
    """Codex Astra run26 — close remaining PR-specific P2/P3 on #133."""

    def _partial_november_merchant_observation(self, *, finding_id: str):
        return OnlyWhenBudgetCursorSourceQaDoNotShipTests(
        )._partial_november_merchant_observation(finding_id=finding_id)

    def _assert_refuses_partial_on_all_paths(
        self, proposal, finding, *, pattern: str
    ) -> None:
        OnlyWhenBudgetAstraRun21PrSpecificTests(
        )._assert_refuses_partial_on_all_paths(
            proposal, finding, pattern=pattern
        )

    def test_p2_01_month_expenses_compounds_trigger_completeness_seal(
        self,
    ) -> None:
        # ``novemberexpenses-total`` previously skipped the seal so partial
        # €30 of €39 opened. Compound ``<month><expenses/spend/…>`` forms
        # must trigger monthly completeness without splitting merchants.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        for fid in (
            "novemberexpenses-total",
            "novemberexpense-total",
            "novembercosts-total",
            "expensesnovember-total",
            "total-novemberexpenses",
            "decemberexpenses-total",
            "novemberoutlays-total",
            "novemberpurchases-total",
            "novemberdebits-total",
            "novemberreceipts-total",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(
                    budget_mod._text_claims_observed_total(fid),
                    msg=f"{fid!r} must claim observed/monthly total",
                )
                finding = self._partial_november_merchant_observation(
                    finding_id=fid
                )
                self._assert_refuses_partial_on_all_paths(
                    proposal,
                    finding,
                    pattern=(
                        r"observed total|every evidence row|complete|period"
                    ),
                )
        for merchant in (
            "Juneberry",
            "Marchesa",
            "Walmart",
            "Decathlon",
            "Maycostco",
            "Costco",
        ):
            with self.subTest(merchant=merchant):
                self.assertFalse(
                    budget_mod._text_claims_observed_total(merchant)
                )
                self.assertEqual(
                    budget_mod._extract_claimed_month_numbers(merchant), set()
                )

    def test_p2_02_out_of_range_compact_period_194912_refuses(self) -> None:
        # ``monthly-total-194912`` previously skipped the period defect gate
        # (shape band started at 1950). 19xx / 21xx compact tokens must refuse.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        full = findings_from_fixture_pack(ROOT)[0]
        for fid in (
            "monthly-total-194912",
            "monthly-total-190001",
            "monthly-total-219912",
            "total-194912",
            "monthly-total-121949",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(budget_mod._text_claims_observed_total(fid))
                self.assertTrue(
                    budget_mod._surface_has_period_claim_defect(fid),
                    msg=f"{fid!r} must be a period claim defect",
                )
                finding = make_finding(
                    finding_id=fid,
                    kind=full.kind,
                    certainty=full.certainty,
                    title=full.title,
                    summary=full.summary,
                    currency=full.currency,
                    amount=full.amount,
                    evidence=full.evidence,
                    calculation=full.calculation,
                    labels=full.labels,
                )
                self._assert_refuses_partial_on_all_paths(
                    proposal,
                    finding,
                    pattern=r"period|year-month|observed total",
                )
        # Non-period reference-like six-digit runs still do not invent defects.
        self.assertFalse(
            budget_mod._glued_six_digit_looks_like_calendar_period("123456")
        )
        self.assertFalse(
            budget_mod._surface_has_period_claim_defect("monthly-total-123456")
        )

    def test_p3_01_missing_evidence_filenames_redact_amounts(self) -> None:
        # Missing sealed-digest diagnostics must redact money-shaped paths
        # the same way unresolved evidence_hashes keys do.
        money_path = (
            "docs/onlywhen/fixtures/statements/invoice_EUR999.00.csv"
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod._load_evidence_index_for_sources(
                ROOT,
                [money_path],
                byte_limit=1_000_000,
                evidence_bindings={},
            )
        err = str(ctx.exception)
        self.assertNotIn("999.00", err)
        self.assertNotIn("999", err)
        self.assertNotIn("EUR999", err)
        self.assertIn("<amount>", err)

        # Currency-symbol filenames on the unresolved-key path.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        for key in (
            "invoice_€999.00.csv",
            "invoice_$999.50.csv",
            "charges-€30-of-€39.csv",
        ):
            with self.subTest(key=key):
                with self.assertRaises(OnlyWhenBudgetError) as ctx_key:
                    budget_mod._operator_selected_evidence_bindings(
                        parse_proposal(
                            {
                                **proposal.to_dict(),
                                "evidence_hashes": {key: "a" * 64},
                            }
                        )
                    )
                err_key = str(ctx_key.exception)
                self.assertNotIn("999", err_key)
                self.assertNotIn("30", err_key)
                self.assertNotIn("39", err_key)
                self.assertNotIn("€", err_key)
                self.assertNotIn("$", err_key)

    def test_p2_03_unresolved_evidence_key_redaction_is_linear(self) -> None:
        # Letter + long digit run previously made diagnostic redaction
        # quadratic (~4x when length doubled; ~12s @ 16k). Must stay
        # near-linear through 16k characters on the unresolved-key path.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        # Warm up so first-sample noise does not dominate tiny baselines.
        warm = "a" + ("1" * 2047)
        budget_mod._redact_diagnostic_money_literals(warm)
        sizes = (1024, 2048, 4096, 8192, 16350)
        times = []
        for n in sizes:
            key = "a" + ("1" * (n - 1))
            self.assertEqual(len(key), n)
            t0 = time.perf_counter()
            safe = budget_mod._redact_diagnostic_money_literals(key)
            # Unresolved bare key path (same redaction helper).
            with self.assertRaises(OnlyWhenBudgetError):
                budget_mod._operator_selected_evidence_bindings(
                    parse_proposal(
                        {
                            **proposal.to_dict(),
                            "evidence_hashes": {key: "a" * 64},
                        }
                    )
                )
            elapsed = time.perf_counter() - t0
            times.append(elapsed)
            self.assertEqual(safe, key)
            # Absolute ceiling: pre-fix was ~12s at 16k; stay well under 1s.
            self.assertLess(elapsed, 1.0)
        # Doubling n must not roughly quadruple runtime (floor avoids flaky
        # ratios when both samples are sub-millisecond).
        for i in range(len(times) - 1):
            self.assertLess(
                times[i + 1],
                max(0.05, times[i] * 3.5),
                msg=(
                    f"redaction/validation grew too fast from n={sizes[i]} "
                    f"({times[i]:.4f}s) to n={sizes[i + 1]} ({times[i + 1]:.4f}s)"
                ),
            )
        # End-to-end: 16x length must stay far below quadratic (~256x).
        self.assertLess(times[-1], max(0.05, times[0] * 40))


class OnlyWhenBudgetAstraRun27PrSpecificTests(unittest.TestCase):
    """Codex Astra run27 — close remaining PR-specific P2/P3 on #133."""

    def _partial_november_merchant_observation(self, *, finding_id: str):
        return OnlyWhenBudgetCursorSourceQaDoNotShipTests(
        )._partial_november_merchant_observation(finding_id=finding_id)

    def _assert_refuses_partial_on_all_paths(
        self, proposal, finding, *, pattern: str
    ) -> None:
        OnlyWhenBudgetAstraRun21PrSpecificTests(
        )._assert_refuses_partial_on_all_paths(
            proposal, finding, pattern=pattern
        )

    def _complete_november_finding(self, **kwargs):
        return OnlyWhenBudgetAstraRun21PrSpecificTests(
        )._complete_november_finding(**kwargs)

    def test_p2_01_month_glued_any_compound_triggers_completeness(self) -> None:
        # ``novembersubscriptions-total`` previously skipped the seal so
        # partial €30 of €39 opened. Any ``<month><alnum>-total`` compound
        # must claim without an enumerated stem list.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        for fid in (
            "novembersubscriptions-total",
            "novembersubscription-total",
            "novemberfoo-total",
            "mayxyz-total",
            "decemberbar-total",
            "total-novembersubscriptions",
            "subscriptionsnovember-total",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(
                    budget_mod._text_claims_observed_total(fid),
                    msg=f"{fid!r} must claim observed/monthly total",
                )
                finding = self._partial_november_merchant_observation(
                    finding_id=fid
                )
                self._assert_refuses_partial_on_all_paths(
                    proposal,
                    finding,
                    pattern=(
                        r"observed total|every evidence row|complete|period"
                    ),
                )
        for merchant in (
            "Juneberry",
            "Marchesa",
            "Walmart",
            "Decathlon",
            "Maycostco",
        ):
            with self.subTest(merchant=merchant):
                self.assertFalse(
                    budget_mod._text_claims_observed_total(merchant)
                )
                self.assertEqual(
                    budget_mod._extract_claimed_month_numbers(merchant), set()
                )

    def test_p2_02_glued_six_digit_22xx_12yyyy_refuse(self) -> None:
        # ``monthly-total-220012`` / ``monthly-total-122200`` previously
        # skipped the period defect gate and opened on November 2026
        # evidence. Any period-shaped six-digit token (incl. 22xx / 12yyyy)
        # that does not equal the evidence period must claim+refuse.
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        full = findings_from_fixture_pack(ROOT)[0]
        for fid in (
            "monthly-total-220012",
            "monthly-total-122200",
            "total-220012",
            "monthly-total-221299",
            "monthly-total-012200",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(budget_mod._text_claims_observed_total(fid))
                self.assertTrue(
                    budget_mod._surface_has_period_claim_defect(fid),
                    msg=f"{fid!r} must be a period claim defect",
                )
                finding = make_finding(
                    finding_id=fid,
                    kind=full.kind,
                    certainty=full.certainty,
                    title=full.title,
                    summary=full.summary,
                    currency=full.currency,
                    amount=full.amount,
                    evidence=full.evidence,
                    calculation=full.calculation,
                    labels=full.labels,
                )
                self._assert_refuses_partial_on_all_paths(
                    proposal,
                    finding,
                    pattern=r"period|year-month|observed total",
                )
        # Reference-like six-digit runs still do not invent defects.
        self.assertFalse(
            budget_mod._glued_six_digit_looks_like_calendar_period("123456")
        )

    def test_p2_03_fee_digit_tail_billing_index_is_linear_ops(self) -> None:
        import runspecimen.onlywhen_findings as findings_mod

        ops_by_n = []
        for n in (1024, 2048, 4096, 8192):
            label = "FeE" + "2" * n + " 1 Cadence"
            with self.subTest(n=n):
                findings_mod._ALIAS_BILLING_SCAN_OPS = [0]
                try:
                    # Accept path: FeE+digits is billing-shaped but Cadence
                    # alone is not a money surface without a digit+ISO stem.
                    budget_mod.BudgetCategory(
                        category_id="subscriptions",
                        label=label,
                        limit_eur=Decimal("35.00"),
                    )
                    ops = findings_mod._ALIAS_BILLING_SCAN_OPS[0]
                finally:
                    findings_mod._ALIAS_BILLING_SCAN_OPS = None
                ops_by_n.append(ops)
                self.assertLessEqual(ops, 40 * len(label))
        for i in range(len(ops_by_n) - 1):
            self.assertLess(
                ops_by_n[i + 1],
                ops_by_n[i] * 2.5,
                msg="FeE+digits must stay near-linear in scan ops",
            )

    def test_p3_01_q999_separator_filenames_redact_digits(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        finding = findings_from_fixture_pack(ROOT)[0]
        money_paths = (
            "docs/onlywhen/fixtures/statements/invoice_q999(USD).csv",
            "docs/onlywhen/fixtures/statements/invoice_q999+USD.csv",
            "docs/onlywhen/fixtures/statements/invoice_q999/USD.csv",
            "docs/onlywhen/fixtures/statements/invoice_q999=USD.csv",
            "docs/onlywhen/fixtures/statements/invoice_q999:USD.csv",
        )
        for rel in money_paths:
            with self.subTest(path=rel):
                safe = budget_mod._redact_diagnostic_money_literals(rel)
                self.assertNotIn("999", safe)
                self.assertFalse(any(ch.isdigit() for ch in safe))
                tainted = dataclasses.replace(
                    finding.evidence[0], source_relpath=rel
                )
                forged = dataclasses.replace(
                    finding, evidence=(tainted,) + finding.evidence[1:]
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        proposal, findings=(forged,), workspace=ROOT
                    )
                err = str(ctx.exception)
                self.assertNotIn("999", err)
                # No digit run from the filename may survive.
                self.assertNotRegex(err, r"q\d+")
                self.assertNotIn("q999", err.lower())

        # Missing-file / digest-mismatch diagnostics for the same shapes.
        for rel in money_paths[:2]:
            with self.subTest(missing=rel):
                ws_miss = Path(tempfile.mkdtemp())
                self.addCleanup(
                    lambda p=ws_miss: shutil.rmtree(p, ignore_errors=True)
                )
                with self.assertRaises(OnlyWhenBudgetError) as ctx_miss:
                    budget_mod._load_evidence_index_for_sources(
                        ws_miss,
                        [rel],
                        byte_limit=1_000_000,
                        evidence_bindings={rel: "a" * 64},
                    )
                err_miss = str(ctx_miss.exception)
                self.assertNotIn("999", err_miss)

    def test_p3_02_monetary_filename_construction_errors_redact(self) -> None:
        proposal_raw = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        for key in (
            "invoice_EUR999.00.csv",
            "docs//invoice_EUR999.00.csv",
            "docs/./invoice_EUR999.00.csv",
        ):
            with self.subTest(key=key):
                with self.assertRaises(OnlyWhenBudgetError) as ctx:
                    build_proposal_card(
                        {
                            **proposal_raw,
                            "evidence_hashes": {key: "x" * 64},
                        },
                        findings=(),
                        workspace=ROOT,
                    )
                err = str(ctx.exception)
                self.assertNotIn("999", err)
                self.assertNotIn("EUR999", err)
                self.assertNotIn("999.00", err)

    def test_p3_03_whitespace_variant_merchant_summary_accepts(self) -> None:
        # ``May  Mobility`` (two spaces) in a template-normalized summary
        # must mask like ``May Mobility`` so card construction still opens.
        src_csv = (
            ROOT / "docs/onlywhen/fixtures/statements/november-charges.csv"
        )
        original = src_csv.read_text(encoding="utf-8")
        for merchant in ("May Mobility", "April Coffee", "Studio 2000"):
            with self.subTest(merchant=merchant):
                ws = Path(tempfile.mkdtemp())
                self.addCleanup(
                    lambda p=ws: shutil.rmtree(p, ignore_errors=True)
                )
                stmt = ws / "docs/onlywhen/fixtures/statements"
                stmt.mkdir(parents=True)
                body = original.replace("Northline Transit", merchant, 1)
                rel = "docs/onlywhen/fixtures/statements/november-charges.csv"
                (ws / rel).write_text(body, encoding="utf-8")
                digest = hashlib.sha256((ws / rel).read_bytes()).hexdigest()
                raw_prop = json.loads(
                    PROPOSAL_FIXTURE.read_text(encoding="utf-8")
                )
                raw_prop["evidence_hashes"] = {
                    "november-charges.csv": digest
                }
                proposal = parse_proposal(raw_prop)
                finding = self._complete_november_finding(
                    finding_id="finding-november-total-2026-11",
                    summary_kind=SUMMARY_TEMPLATE_TOTAL_WITH_COUNT_AND_TOP,
                    top_merchant_alias=merchant,
                )
                spaced = "  ".join(merchant.split())
                if spaced == merchant:
                    spaced = merchant.replace(" ", "  ", 1)
                object.__setattr__(
                    finding,
                    "summary",
                    finding.summary.replace(merchant, spaced, 1),
                )
                # finding_from_dict accepts whitespace-normalized templates.
                rebuilt_finding = finding_from_dict(serialize_finding(finding))
                self.assertFalse(
                    budget_mod._finding_has_period_claim_defect(
                        rebuilt_finding
                    )
                )
                self.assertEqual(
                    budget_mod._finding_claimed_month_numbers(rebuilt_finding),
                    {"11"},
                )
                card = build_proposal_card(
                    proposal, findings=(rebuilt_finding,), workspace=ws
                )
                self.assertEqual(
                    card.findings[0].finding_id, finding.finding_id
                )

    def test_p3_04_uncertain_total_wine_does_not_require_full_month(
        self,
    ) -> None:
        from runspecimen.onlywhen_csv import (
            analyze_charges_csv_text,
        )
        from runspecimen.onlywhen_findings import (
            DEFAULT_NOVEMBER_CHARGES_RELPATH,
            build_uncertain_merchant_match_finding,
        )

        src_csv = ROOT / DEFAULT_NOVEMBER_CHARGES_RELPATH
        original = src_csv.read_text(encoding="utf-8")
        for alias in (
            "Total Wine",
            "Total",
            "Total Fitness",
            "TotalEnergies",
            "TOTAL",
        ):
            with self.subTest(alias=alias):
                ws = Path(tempfile.mkdtemp())
                self.addCleanup(
                    lambda p=ws: shutil.rmtree(p, ignore_errors=True)
                )
                stmt = ws / "docs/onlywhen/fixtures/statements"
                stmt.mkdir(parents=True)
                body = original.replace("Northline Transit", alias, 1)
                rel = DEFAULT_NOVEMBER_CHARGES_RELPATH
                (ws / rel).write_text(body, encoding="utf-8")
                digest = hashlib.sha256((ws / rel).read_bytes()).hexdigest()
                raw_prop = json.loads(
                    PROPOSAL_FIXTURE.read_text(encoding="utf-8")
                )
                raw_prop["evidence_hashes"] = {
                    "november-charges.csv": digest
                }
                proposal = parse_proposal(raw_prop)
                analysis = analyze_charges_csv_text(body)
                row = analysis.rows[1]
                self.assertEqual(row.merchant_alias, alias)
                finding = build_uncertain_merchant_match_finding(
                    [row],
                    source_relpath=rel,
                    candidate_alias=alias,
                )
                self.assertFalse(
                    budget_mod._finding_claims_observed_total(finding),
                    msg=f"{alias!r} must not claim observed total",
                )
                # Single-row uncertain match must open without requiring
                # every November evidence row.
                card = build_proposal_card(
                    proposal, findings=(finding,), workspace=ws
                )
                opened = open_proposal_card(
                    card, now_unix=1, workspace=ws, proposal=proposal
                )
                self.assertEqual(opened.state, ACTIVITY_STATE_CARD_OPENED)

    def test_p3_05_glued_aggregate_period_id_opens_consistently(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        full = findings_from_fixture_pack(ROOT)[0]
        for fid in (
            "2026-11aggregate-total",
            "2026-11-aggregate-total",
        ):
            with self.subTest(finding_id=fid):
                self.assertTrue(budget_mod._text_claims_observed_total(fid))
                self.assertFalse(
                    budget_mod._surface_has_period_claim_defect(fid)
                )
                finding = make_finding(
                    finding_id=fid,
                    kind=full.kind,
                    certainty=full.certainty,
                    title=full.title,
                    summary=full.summary,
                    currency=full.currency,
                    amount=full.amount,
                    evidence=full.evidence,
                    calculation=full.calculation,
                    labels=full.labels,
                )
                card = build_proposal_card(
                    proposal, findings=(finding,), workspace=ROOT
                )
                opened = open_proposal_card(
                    card, now_unix=1, workspace=ROOT, proposal=proposal
                )
                self.assertEqual(opened.state, ACTIVITY_STATE_CARD_OPENED)


if __name__ == "__main__":
    unittest.main()
