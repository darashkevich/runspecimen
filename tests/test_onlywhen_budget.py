"""OW-M1-06 budget proposal + rehearsal-on-copy (no model calls)."""

from __future__ import annotations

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
from runspecimen.onlywhen_budget import (  # noqa: E402
    ACTIVITY_STATE_CARD_OPENED,
    ACTIVITY_STATE_VERIFIED,
    APPROVAL_METHOD_LOCAL_TTY,
    DEFAULT_BUDGET_AFTER_RELPATH,
    DEFAULT_BUDGET_BEFORE_RELPATH,
    DEFAULT_BUDGET_REHEARSAL_RELPATH,
    HANDOFF_ANNUAL_EUR_AFTER,
    HANDOFF_ANNUAL_EUR_BEFORE,
    HANDOFF_LIMIT_EUR_AFTER,
    HANDOFF_LIMIT_EUR_BEFORE,
    REHEARSAL_LABEL_NON_AUTHORITATIVE,
    OnlyWhenBudgetError,
    activity_state_is_verified,
    apply_typed_budget_patch,
    assert_proposal_matches_patch,
    budget_documents_financially_equal,
    build_proposal_card,
    handoff_subscriptions_limit_patch,
    load_budget_document_nofollow,
    mark_activity_verified_after_outcome_check,
    open_proposal_card,
    parse_budget_document,
    parse_typed_budget_patch,
    patch_from_proposal,
    rehearse_budget_patch_on_copy,
    seed_rehearsal_copy_from_before,
)
from runspecimen.onlywhen_findings import (  # noqa: E402
    finding_prose_render_sequence,
    findings_from_fixture_pack,
    serialize_finding,
)
from runspecimen.onlywhen_schemas import parse_proposal  # noqa: E402

FIXTURES = ROOT / "docs" / "onlywhen" / "fixtures"
BUDGET_DIR = FIXTURES / "budget"
BEFORE = BUDGET_DIR / "budget-before.json"
AFTER = BUDGET_DIR / "budget-after.json"
REHEARSAL = BUDGET_DIR / "budget-rehearsal-copy.json"
PROPOSAL_FIXTURE = FIXTURES / "schemas" / "proposal.v1.json"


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
        seed_rehearsal_copy_from_before(
            self.ws,
            notes="Rehearsal starts identical to budget-before.json.",
        )
        self.before_path = self.ws / DEFAULT_BUDGET_BEFORE_RELPATH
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

    def test_rehearsal_refuses_identical_before_path(self) -> None:
        with self.assertRaises(OnlyWhenBudgetError):
            rehearse_budget_patch_on_copy(
                self.ws,
                rehearsal_relpath=DEFAULT_BUDGET_BEFORE_RELPATH,
            )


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

        # Finding prose on the card is gated + ordered (T13).
        expected_prose = finding_prose_render_sequence(findings[0])
        self.assertEqual(card.finding_prose[: len(expected_prose)], expected_prose)
        self.assertEqual(
            [entry["field"] for entry in payload["finding_prose"][:3]],
            ["finding_id", "title", "summary"],
        )
        # serialize_finding already ran; banned claims cannot appear.
        serialize_finding(findings[0])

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
        view = open_proposal_card(card)
        self.assertEqual(view.state, ACTIVITY_STATE_CARD_OPENED)
        self.assertTrue(view.card_opened)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))

        verified = mark_activity_verified_after_outcome_check(
            card.proposal_id, outcome_check_passed=True
        )
        self.assertEqual(verified.state, ACTIVITY_STATE_VERIFIED)
        self.assertTrue(activity_state_is_verified(verified))
        self.assertNotEqual(view.state, verified.state)

    def test_verified_refused_without_outcome_check(self) -> None:
        with self.assertRaises(OnlyWhenBudgetError):
            mark_activity_verified_after_outcome_check(
                "prop-budget-subs-limit", outcome_check_passed=False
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
