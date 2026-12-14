"""OW-M1-06 budget proposal + rehearsal-on-copy (no model calls)."""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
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
    TypedBudgetPatch,
    activity_state_is_verified,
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
    finding_prose_display_lines,
    findings_from_fixture_pack,
    serialize_finding,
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
        card = build_proposal_card(proposal, findings=findings)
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
        card = build_proposal_card(proposal, findings=findings)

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
            proposal_card_from_dict(payload)
        self.assertIn("finding_prose is not accepted", str(ctx.exception))

        # Happy path still derives prose; concatenated display must not form
        # the banned claim (findings gates already enforce this).
        opened = open_proposal_card(card, now_unix=1)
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
        self.assertFalse(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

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

    def test_public_outcome_check_success_mint_is_closed(self) -> None:
        # OW-M1-08: bare OutcomeCheckSuccess / public mint path closed.
        self.assertNotIn(
            "activity_view_from_outcome_check_success", budget_mod.__all__
        )
        self.assertNotIn("OutcomeCheckSuccess", budget_mod.__all__)
        self.assertFalse(
            hasattr(budget_mod, "mark_activity_verified_after_outcome_check")
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod.OutcomeCheckSuccess(
                proposal_id="prop-budget-subs-limit",
                verify_receipt_sha256="a" * 64,
                promote_completed_event_hash="b" * 64,
                contract_hash="c" * 64,
                campaign_id="onlywhen-budget",
                run_id="budget-patch-r1",
            )
        self.assertIn("live", str(ctx.exception).lower())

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

        # Deserialize cannot restore verified; unknown keys refuse.
        from runspecimen.onlywhen_budget import activity_view_from_dict

        round_trip = activity_view_from_dict(opened.to_dict())
        self.assertEqual(round_trip.state, ACTIVITY_STATE_CARD_OPENED)
        self.assertFalse(round_trip.verified)
        forged = opened.to_dict()
        forged["state"] = ACTIVITY_STATE_VERIFIED
        forged["verified"] = True
        with self.assertRaises(OnlyWhenBudgetError):
            activity_view_from_dict(forged)
        forged_unknown = opened.to_dict()
        forged_unknown["extra"] = "nope"
        with self.assertRaises(OnlyWhenBudgetError):
            activity_view_from_dict(forged_unknown)

    def test_activity_state_is_verified_revalidates_seal(self) -> None:
        # P3: flag flips via object.__setattr__ are not trusted without seal.
        proposal = parse_proposal(json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8")))
        card = build_proposal_card(proposal)
        opened = open_proposal_card(card, now_unix=1)
        object.__setattr__(opened, "state", ACTIVITY_STATE_VERIFIED)
        object.__setattr__(opened, "verified", True)
        self.assertFalse(activity_state_is_verified(opened))

    def test_importing_seal_names_cannot_forge_verified(self) -> None:
        # Former importable markers / public mint must not forge sealed or live.
        for name in (
            "_OUTCOME_SEAL_MARKER",
            "_LIVE_OUTCOME_MARKER",
            "_OutcomeCheckSeal",
            "activity_view_from_outcome_check_success",
        ):
            self.assertFalse(hasattr(budget_mod, name), name)
        self.assertNotIn("OutcomeCheckSuccess", budget_mod.__all__)

        proposal = parse_proposal(json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8")))
        card = build_proposal_card(proposal)

        # Live mint via private closure helpers still seals (public APIs closed).
        live = budget_mod._mint_live_outcome_check_success(
            proposal_id=card.proposal_id,
            verify_receipt_sha256="c" * 64,
            promote_completed_event_hash="d" * 64,
            contract_hash="e" * 64,
            campaign_id="onlywhen-budget",
            run_id="budget-patch-r1",
        )
        sealed = budget_mod._activity_view_from_live_outcome_check(live)
        self.assertTrue(activity_state_is_verified(sealed))
        self.assertEqual(sealed.promote_completed_event_hash, "d" * 64)
        self.assertFalse(sealed.needs_reconciliation)

        # Mismatched seal/proposal via replace still refuses.
        with self.assertRaises(OnlyWhenBudgetError):
            dataclasses.replace(sealed, proposal_id="forged-other-id")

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
                verify_receipt_sha256="c" * 64,
                promote_completed_event_hash="d" * 64,
                contract_hash="e" * 64,
                campaign_id="onlywhen-budget",
                run_id="budget-patch-r1",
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

        # Inventing a live-token field / arbitrary object cannot mint live success.
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod.OutcomeCheckSuccess(
                proposal_id=card.proposal_id,
                verify_receipt_sha256="a" * 64,
                promote_completed_event_hash="b" * 64,
                contract_hash="c" * 64,
                campaign_id="onlywhen-budget",
                run_id="budget-patch-r1",
                _live_token=object(),
            )
        self.assertIn("live", str(ctx.exception).lower())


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


if __name__ == "__main__":
    unittest.main()
