"""OW-M1-07 bind proposal to approve lifecycle (dry integration).

Test plan (agents must not type APPROVE)
--------------------------------------
* Production ``approve_contract`` still requires an interactive TTY and the
  exact phrase ``APPROVE``. These tests never weaken that gate.
* Lifecycle happy-paths use only the documented ``tests.helpers.approve``
  seam (``skip_tty_check=True`` + ``PhraseReader``). That is a test double,
  not a production auto-approve path.
* Agents / scripts must not type or pipe ``APPROVE`` and must not pass
  ``--human-invoked``.
* Dashboard remains read-only (no mutate / approve routes).
* Planted ``approval.json`` without a matching chained approval event cannot
  launch ``preflight`` / ``run``.
"""

from __future__ import annotations

import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import (
    ROOT,
    SRC,
    NullWriter,
    PhraseReader,
    approve,
)

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.approve import (  # noqa: E402
    CONFIRM_PHRASE,
    PLANTED_OR_EDITED_APPROVAL,
    approve_contract,
    load_approval,
)
from runspecimen.coverage_status import (  # noqa: E402
    DOCKER_PROOFS_OUTSTANDING_DETAIL,
    MODE_PROTECTED,
    STATUS_UNSUPPORTED,
    evaluate_coverage_status,
)
from runspecimen.dashboard import dashboard_document, make_handler  # noqa: E402
from runspecimen.errors import ApprovalError  # noqa: E402
from runspecimen.onlywhen_approve import (  # noqa: E402
    DEFAULT_CONTRACT_RELPATH,
    DEFAULT_LIVE_BUDGET_RELPATH,
    EXECUTOR_IDENTITY,
    HUMAN_APPROVE_STEPS,
    OnlyWhenApproveError,
    format_tty_approve_command,
    prepare_budget_approve_binding,
    run_budget_patch_after_approval,
)
from runspecimen.onlywhen_budget import (  # noqa: E402
    DEFAULT_BUDGET_AFTER_RELPATH,
    DEFAULT_BUDGET_BEFORE_RELPATH,
    activity_state_is_verified,
    build_proposal_card,
    budget_documents_financially_equal,
    handoff_subscriptions_limit_patch,
    load_budget_document_nofollow,
    open_proposal_card,
)
from runspecimen.onlywhen_findings import findings_from_fixture_pack  # noqa: E402
from runspecimen.onlywhen_schemas import parse_proposal  # noqa: E402
from runspecimen.paths import run_state_dir  # noqa: E402

FIXTURES = ROOT / "docs" / "onlywhen" / "fixtures"
BUDGET_DIR = FIXTURES / "budget"
BEFORE = BUDGET_DIR / "budget-before.json"
AFTER = BUDGET_DIR / "budget-after.json"
PROPOSAL_FIXTURE = FIXTURES / "schemas" / "proposal.v1.json"

# Fixed clock inside the proposal fixture expiry window (expires_at_unix=1764886400).
NOW_UNIX = 1_700_000_000


def _sha256_file(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


class _OnlyWhenApproveWorkspace(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        budget = self.ws / "docs" / "onlywhen" / "fixtures" / "budget"
        budget.mkdir(parents=True)
        shutil.copy2(BEFORE, budget / "budget-before.json")
        shutil.copy2(AFTER, budget / "budget-after.json")

    def _proposal_for_live_budget(self):
        # Proposal binds to the before-state digest that prepare will capture
        # into the immutable live-budget input (budget.json starts absent or
        # is moved into that input and removed so preflight can create it).
        before_digest = _sha256_file(self.ws / DEFAULT_BUDGET_BEFORE_RELPATH)
        raw = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw["target"] = {
            "path": DEFAULT_LIVE_BUDGET_RELPATH,
            "sha256": before_digest,
        }
        return parse_proposal(raw)


class OnlyWhenApproveCommandTests(_OnlyWhenApproveWorkspace):
    def test_format_command_is_exact_and_pinned(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        expected = format_tty_approve_command(workspace=self.ws)
        self.assertEqual(binding.tty_approve_command, expected)
        self.assertIn("runspecimen approve", expected)
        self.assertIn("--workspace", expected)
        self.assertIn("--contract", expected)
        self.assertIn(CONFIRM_PHRASE, " ".join(HUMAN_APPROVE_STEPS))
        self.assertTrue(binding.to_dict()["agents_must_not_type_approve"])
        self.assertFalse(binding.to_dict()["settles_approval"])
        self.assertFalse(binding.to_dict()["marks_activity_verified"])
        self.assertEqual(binding.executor_identity, EXECUTOR_IDENTITY)
        with self.assertRaises(OnlyWhenApproveError):
            format_tty_approve_command(
                workspace=self.ws, contract_relpath="other/contract.json"
            )

    def test_prepare_refuses_expired_proposal(self) -> None:
        proposal = self._proposal_for_live_budget()
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(
                self.ws, proposal, now_unix=proposal.expires_at_unix + 1
            )
        self.assertIn("expired", str(ctx.exception).lower())

    def test_prepare_refuses_caller_chosen_contract_relpath(self) -> None:
        proposal = self._proposal_for_live_budget()
        with self.assertRaises(OnlyWhenApproveError):
            prepare_budget_approve_binding(
                self.ws,
                proposal,
                now_unix=NOW_UNIX,
                contract_relpath="attacker/contract.json",
            )

    def test_prepare_refuses_non_handoff_patch(self) -> None:
        proposal = self._proposal_for_live_budget()
        other = handoff_subscriptions_limit_patch()
        # TypedBudgetPatch is frozen; build a mismatched proposal instead.
        raw = proposal.to_dict()
        raw["canonical_arguments"] = {
            **raw["canonical_arguments"],
            "limit_eur_after": "99.00",
        }
        tampered = parse_proposal(raw)
        with self.assertRaises(OnlyWhenApproveError):
            prepare_budget_approve_binding(self.ws, tampered, now_unix=NOW_UNIX)
        del other


class OnlyWhenApproveLifecycleTests(_OnlyWhenApproveWorkspace):
    def test_happy_path_uses_documented_test_double_then_preflight_run(self) -> None:
        proposal = self._proposal_for_live_budget()
        before_bytes = (self.ws / DEFAULT_BUDGET_BEFORE_RELPATH).read_bytes()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        self.assertTrue(contract_path.is_file())

        # Documented test seam only — not a production weaken.
        approval = approve(self.ws, contract_path, now=float(NOW_UNIX))
        self.assertEqual(approval["confirm_channel"], "local_tty_approve")
        self.assertEqual(CONFIRM_PHRASE, "APPROVE")

        result = run_budget_patch_after_approval(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertTrue(result.preflight_ok)
        self.assertTrue(result.run_ok)
        self.assertTrue(result.matches_expected_after)
        self.assertFalse(result.to_dict()["marks_activity_verified"])

        live = load_budget_document_nofollow(self.ws, DEFAULT_LIVE_BUDGET_RELPATH)
        after = load_budget_document_nofollow(self.ws, DEFAULT_BUDGET_AFTER_RELPATH)
        self.assertTrue(budget_documents_financially_equal(live, after))
        self.assertEqual(
            (self.ws / DEFAULT_BUDGET_BEFORE_RELPATH).read_bytes(), before_bytes
        )

        # Opening the proposal card still ≠ verified Activity.
        findings = findings_from_fixture_pack(ROOT)
        card = build_proposal_card(proposal, findings=findings)
        opened = open_proposal_card(card, now_unix=NOW_UNIX)
        self.assertFalse(activity_state_is_verified(opened))
        self.assertFalse(opened.verified)

    def test_run_without_approval_refused(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX
            )
        self.assertIn("approval", str(ctx.exception).lower())

    def test_planted_approval_without_chained_event_cannot_launch(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        state_dir = run_state_dir(self.ws, "onlywhen-budget", "budget-patch-r1")
        events = state_dir / "events.jsonl"
        self.assertTrue(events.is_file())
        events.unlink()
        planted = load_approval(state_dir)
        self.assertIsNotNone(planted)

        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertEqual(str(ctx.exception), PLANTED_OR_EDITED_APPROVAL)

        # Output must remain absent; before fixture unchanged.
        self.assertFalse((self.ws / DEFAULT_LIVE_BUDGET_RELPATH).exists())
        before = load_budget_document_nofollow(
            self.ws, DEFAULT_BUDGET_BEFORE_RELPATH
        )
        self.assertEqual(
            before.planned_annual_total_eur,
            handoff_subscriptions_limit_patch().planned_annual_total_eur_before,
        )


class OnlyWhenApproveGateRegressionTests(_OnlyWhenApproveWorkspace):
    def test_production_approve_requires_interactive_tty(self) -> None:
        proposal = self._proposal_for_live_budget()
        prepare_budget_approve_binding(self.ws, proposal, now_unix=NOW_UNIX)
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        with self.assertRaises(ApprovalError) as ctx:
            approve_contract(
                contract_path=contract_path,
                workspace=self.ws,
                stdin=io.StringIO(f"{CONFIRM_PHRASE}\n"),
                stdout=io.StringIO(),
                # Production path: skip_tty_check defaults False.
            )
        self.assertIn("interactive TTY", str(ctx.exception))

    def test_production_approve_refuses_wrong_phrase_even_with_tty_double(
        self,
    ) -> None:
        proposal = self._proposal_for_live_budget()
        prepare_budget_approve_binding(self.ws, proposal, now_unix=NOW_UNIX)
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        with self.assertRaises(ApprovalError) as ctx:
            approve_contract(
                contract_path=contract_path,
                workspace=self.ws,
                skip_tty_check=True,
                stdin=PhraseReader("APPROVED\n"),
                stdout=NullWriter(),
            )
        self.assertIn("confirmation phrase", str(ctx.exception).lower())

    def test_dashboard_remains_read_only(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        handler = make_handler(workspace=self.ws, contract_path=contract_path)
        self.assertTrue(issubclass(handler, object))
        page = dashboard_document(
            workspace=self.ws.resolve(),
            contract_path=contract_path.resolve(),
            status={"phase": "none"},
        )
        self.assertIn("Approve in a terminal", page)
        self.assertNotIn("/api/run", page)
        self.assertNotIn('method="post"', page.lower())
        self.assertNotIn("/approve", page.lower().split("approve in a terminal")[0])
        # Binding surfaces the real command; dashboard still cannot settle it.
        self.assertIn("runspecimen approve", binding.tty_approve_command)

    def test_protected_coverage_still_refuses_without_docker_proofs(self) -> None:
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
