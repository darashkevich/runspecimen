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
* ``prepare_budget_approve_binding`` is non-destructive: wrong digest, deny,
  expiry, abandon, and mid-prepare interrupt each leave the live budget
  intact; a second prepare never overwrites a differing input capture.
* Promote safety: live edit between approval and promote refused; tampered
  applied refused with live intact; crash after ``promote_started`` before
  rename refused on retry; crash/fsync after rename recovers via
  ``promote_completed`` only; completed+live-after is idempotent; revert-
  replay refused without claiming live unchanged; receipt write failure is
  best-effort; deleted/forged/orphan receipts never authorize; expired
  approval on resume refused.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import tempfile
import traceback
import typing
import unittest
import warnings
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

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
    latest_approval_event,
    load_approval,
)
from runspecimen.coverage_status import (  # noqa: E402
    DOCKER_PROOFS_OUTSTANDING_DETAIL,
    MODE_PROTECTED,
    STATUS_UNSUPPORTED,
    evaluate_coverage_status,
)
from runspecimen.dashboard import dashboard_document, make_handler  # noqa: E402
from runspecimen.errors import (  # noqa: E402
    ApprovalError,
    CertificateError,
    LeaseError,
    PathEscapeError,
    PreflightError,
)
from runspecimen.postflight import postflight  # noqa: E402
from runspecimen.lease import hold_workspace_lease  # noqa: E402
from runspecimen.events import EventLog  # noqa: E402
from runspecimen.contract import ContractError, load_contract  # noqa: E402
from runspecimen.onlywhen_activity import (  # noqa: E402
    OnlyWhenActivityError,
    verify_and_seal_budget_activity,
)
from runspecimen.onlywhen_approve import (  # noqa: E402
    APPROVAL_METHOD_LOCAL_TTY,
    DEFAULT_APPLIED_DIGEST_RELPATH,
    DEFAULT_APPLIED_OUTPUT_RELPATH,
    DEFAULT_CAMPAIGN_ID,
    DEFAULT_CONTRACT_RELPATH,
    DEFAULT_EXECUTOR_RELPATH,
    DEFAULT_LIVE_BUDGET_RELPATH,
    DEFAULT_LIVE_INPUT_RELPATH,
    DEFAULT_PROPOSAL_SEAL_RELPATH,
    DEFAULT_RUN_ID,
    EXECUTOR_IDENTITY,
    HUMAN_APPROVE_STEPS,
    LOOKUP_BINDING_IDENTITY_REFUSED,
    LOOKUP_PATH_IO_REFUSED,
    OnlyWhenApproveError,
    PROMOTE_COMPLETED_EVENT,
    PROMOTE_LEGACY_EVENT,
    PROMOTE_RECEIPT_FILENAME,
    PROMOTE_STARTED_EVENT,
    PROMOTE_TRAIL_ORDERING_REFUSED,
    _REVIEWED_EXECUTOR_SOURCE,
    _assert_approval_matches_prepare_channel,
    _atomic_write_pinned_bytes,
    _budget_document_from_utf8_bytes,
    _canonical_arguments_sha256,
    _finalize_promoted_result,
    _find_promote_events_for_auth,
    _validate_applied_bytes,
    _write_derived_promote_receipt,
    format_tty_approve_command,
    lookup_promote_events_for_binding,
    prepare_budget_approve_binding,
    promote_authorized_budget_patch,
    proposal_seal_sha256,
    run_budget_patch_after_approval,
)
import runspecimen.onlywhen_approve as approve_mod  # noqa: E402
from runspecimen.remote_confirm import (  # noqa: E402
    arm_remote_confirm,
    read_local_challenge_for_display,
    settle_remote_confirm,
)
from runspecimen.atomic import atomic_write_bytes_via_dir_fd  # noqa: E402
from runspecimen.preflight import preflight  # noqa: E402
from runspecimen.run import run_contract  # noqa: E402
from runspecimen.onlywhen_budget import (  # noqa: E402
    DEFAULT_BUDGET_AFTER_RELPATH,
    DEFAULT_BUDGET_BEFORE_RELPATH,
    OnlyWhenBudgetError,
    activity_state_is_verified,
    build_proposal_card,
    budget_documents_financially_equal,
    handoff_subscriptions_limit_patch,
    load_budget_document_nofollow,
    open_proposal_card,
)
from runspecimen.onlywhen_findings import findings_from_fixture_pack  # noqa: E402
from runspecimen.onlywhen_policy import (  # noqa: E402
    DECISION_DENY,
    PolicyDecisionResult,
    PolicyResource,
)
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
        # Live target starts as a copy of before; prepare must leave it intact.
        shutil.copy2(BEFORE, self.ws / DEFAULT_LIVE_BUDGET_RELPATH)
        self.live_path = self.ws / DEFAULT_LIVE_BUDGET_RELPATH
        self.live_bytes = self.live_path.read_bytes()
        # Under-lease TTL re-reads wall clock in production; keep the synthetic
        # campaign clock for existing lifecycle tests (Astra final-main P2).
        self._lease_clock = NOW_UNIX + 10
        lease_patch = patch.object(
            approve_mod,
            "_lease_now_unix",
            side_effect=lambda _entry: self._lease_clock,
        )
        lease_patch.start()
        self.addCleanup(lease_patch.stop)

    def _proposal_for_live_budget(self, *, live_path: Path | None = None):
        path = live_path or self.live_path
        digest = _sha256_file(path)
        raw = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw["target"] = {
            "path": DEFAULT_LIVE_BUDGET_RELPATH,
            "sha256": digest,
        }
        return parse_proposal(raw)

    def _rewrite_proposal(
        self,
        proposal,
        *,
        operation: str | None = None,
        target_path: str | None = None,
        target_sha256: str | None = None,
        canonical_arguments: dict | None = None,
        session_id: str | None = None,
        evidence_hashes: dict | None = None,
        expected_effects: list | None = None,
        agent: dict | None = None,
        preconditions: list | None = None,
        idempotency_key: str | None = None,
        expires_at_unix: int | None = None,
        input_hashes: dict | None = None,
    ):
        raw = proposal.to_dict()
        if operation is not None:
            raw["operation"] = operation
        if target_path is not None or target_sha256 is not None:
            raw["target"] = {
                "path": target_path if target_path is not None else raw["target"]["path"],
                "sha256": (
                    target_sha256
                    if target_sha256 is not None
                    else raw["target"]["sha256"]
                ),
            }
        if canonical_arguments is not None:
            raw["canonical_arguments"] = {
                **raw["canonical_arguments"],
                **canonical_arguments,
            }
        if session_id is not None:
            raw["session_id"] = session_id
        if evidence_hashes is not None:
            raw["evidence_hashes"] = evidence_hashes
        if expected_effects is not None:
            raw["expected_effects"] = expected_effects
        if agent is not None:
            raw["agent"] = agent
        if preconditions is not None:
            raw["preconditions"] = preconditions
        if idempotency_key is not None:
            raw["idempotency_key"] = idempotency_key
        if expires_at_unix is not None:
            raw["expires_at_unix"] = expires_at_unix
        if input_hashes is not None:
            raw["input_hashes"] = input_hashes
        return parse_proposal(raw)

    def _assert_amount_free_exception(self, exc: BaseException) -> None:
        """Refuse amount-bearing exception text / cause / context (PR #133 pattern)."""
        leak_amounts = ("99.00", "35.00", "40.00", "1200.00", "1205.00", "12.00")
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        for amount in leak_amounts:
            self.assertNotIn(amount, str(exc))
        # Also scan formatted message lines (not full traceback source).
        for amount in leak_amounts:
            self.assertNotIn(amount, "".join(traceback.format_exception_only(type(exc), exc)))

    def _assert_no_input_digit_runs(
        self, exc: BaseException, *markers: str
    ) -> None:
        """Fail if any digit run from *markers* appears in the exception chain."""
        texts: list[str] = []
        stack: list[BaseException | None] = [exc]
        seen: set[int] = set()
        while stack:
            cur = stack.pop()
            if cur is None or id(cur) in seen:
                continue
            seen.add(id(cur))
            texts.append(str(cur))
            texts.append(repr(cur))
            stack.append(cur.__cause__)
            stack.append(cur.__context__)
        blob = "\n".join(texts)
        for marker in markers:
            self.assertNotIn(marker, blob)
            for run in re.findall(r"\d+", marker):
                if len(run) < 3:
                    continue
                self.assertNotIn(
                    run,
                    blob,
                    msg=f"digit run {run!r} from marker {marker!r} leaked",
                )

    def _write_subcent_budget_fixture(self, relpath: str, marker: str) -> None:
        """Overwrite a workspace budget fixture with a sub-cent annual total."""
        path = self.ws / relpath
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["planned_annual_total_eur"] = marker
        path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    def _unique_live_bytes(self) -> bytes:
        """Financially equal to before, with a unique notes marker."""
        doc = json.loads(self.live_bytes.decode("utf-8"))
        doc["notes"] = "UNIQUE_MARKER_OW_M1_07_DO_NOT_LOSE"
        return (json.dumps(doc, indent=2) + "\n").encode("utf-8")

    def _approve_run_stop_before_promote(self, binding, proposal):
        """Approve + preflight + run only (phase=completed; live still before)."""
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        preflight(
            contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX)
        )
        run_contract(
            contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX)
        )
        self.assertTrue((self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH).is_file())
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)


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
        steps = " ".join(HUMAN_APPROVE_STEPS)
        self.assertIn(CONFIRM_PHRASE, steps)
        steps_l = steps.lower()
        self.assertIn("postflight", steps_l)
        self.assertIn("budget.json", steps_l)
        self.assertIn("promote", steps_l)
        self.assertTrue(binding.to_dict()["agents_must_not_type_approve"])
        self.assertFalse(binding.to_dict()["settles_approval"])
        self.assertFalse(binding.to_dict()["marks_activity_verified"])
        self.assertFalse(binding.to_dict()["prepare_mutates_live_budget"])
        self.assertEqual(binding.executor_identity, EXECUTOR_IDENTITY)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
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
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_prepare_refuses_caller_chosen_contract_relpath(self) -> None:
        proposal = self._proposal_for_live_budget()
        with self.assertRaises(OnlyWhenApproveError):
            prepare_budget_approve_binding(
                self.ws,
                proposal,
                now_unix=NOW_UNIX,
                contract_relpath="attacker/contract.json",
            )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_prepare_refuses_non_handoff_patch(self) -> None:
        proposal = self._proposal_for_live_budget()
        raw = proposal.to_dict()
        raw["canonical_arguments"] = {
            **raw["canonical_arguments"],
            "limit_eur_after": "99.00",
        }
        tampered = parse_proposal(raw)
        with self.assertRaises(OnlyWhenApproveError):
            prepare_budget_approve_binding(self.ws, tampered, now_unix=NOW_UNIX)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)


class OnlyWhenApproveNonDestructivePrepareTests(_OnlyWhenApproveWorkspace):
    def test_wrong_digest_leaves_live_budget_intact(self) -> None:
        unique = self._unique_live_bytes()
        self.live_path.write_bytes(unique)
        # Proposal still binds to original before digest (wrong for unique live).
        proposal = self._proposal_for_live_budget(
            live_path=self.ws / DEFAULT_BUDGET_BEFORE_RELPATH
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(self.ws, proposal, now_unix=NOW_UNIX)
        self.assertIn("sha256", str(ctx.exception).lower())
        self.assertEqual(self.live_path.read_bytes(), unique)
        self.assertFalse((self.ws / DEFAULT_LIVE_INPUT_RELPATH).exists())

    def test_policy_deny_leaves_live_budget_intact(self) -> None:
        proposal = self._proposal_for_live_budget()

        def _deny(*_a, **_k):
            return PolicyDecisionResult(
                schema_version=1,
                decision=DECISION_DENY,
                operation="budget_limit_patch",
                resource=PolicyResource(resource_id="budget-json", kind="budget_file"),
                policy_pack="first-pack-v1",
                policy_revision="1",
                reason="test_deny",
                model_suggestion_ignored=True,
            )

        with patch(
            "runspecimen.onlywhen_approve.evaluate_operation", side_effect=_deny
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                prepare_budget_approve_binding(
                    self.ws, proposal, now_unix=NOW_UNIX
                )
        self.assertIn("propose_only", str(ctx.exception).lower())
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        self.assertFalse((self.ws / DEFAULT_LIVE_INPUT_RELPATH).exists())

    def test_expiry_leaves_live_budget_intact(self) -> None:
        unique = self._unique_live_bytes()
        self.live_path.write_bytes(unique)
        proposal = self._proposal_for_live_budget()
        with self.assertRaises(OnlyWhenApproveError):
            prepare_budget_approve_binding(
                self.ws, proposal, now_unix=proposal.expires_at_unix + 5
            )
        self.assertEqual(self.live_path.read_bytes(), unique)

    def test_abandon_after_prepare_leaves_live_budget_intact(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        with self.assertRaises(OnlyWhenApproveError):
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX
            )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        self.assertFalse((self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH).exists())

    def test_interrupt_between_steps_leaves_live_budget_intact(self) -> None:
        unique = self._unique_live_bytes()
        self.live_path.write_bytes(unique)
        proposal = self._proposal_for_live_budget()

        import runspecimen.onlywhen_approve as mod

        real_json = mod._atomic_write_pinned_json

        def _boom(workspace, relpath, payload):
            # Allow input capture (bytes path); fail on first post-capture
            # artifact write (patch JSON).
            if relpath == DEFAULT_LIVE_INPUT_RELPATH:
                return real_json(workspace, relpath, payload)
            raise OnlyWhenApproveError("injected interrupt after capture")

        with patch.object(mod, "_atomic_write_pinned_json", side_effect=_boom):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                prepare_budget_approve_binding(
                    self.ws, proposal, now_unix=NOW_UNIX
                )
        self.assertIn("interrupt", str(ctx.exception).lower())
        self.assertEqual(self.live_path.read_bytes(), unique)
        # Capture may exist (copy-only); live must still be present.
        self.assertTrue(self.live_path.is_file())

    def test_double_prepare_after_failure_never_loses_unique_marker(self) -> None:
        unique = self._unique_live_bytes()
        self.live_path.write_bytes(unique)
        proposal = self._proposal_for_live_budget()

        # First prepare succeeds far enough to capture unique input, then fails.
        import runspecimen.onlywhen_approve as mod

        real_write = mod._atomic_write_pinned_json

        def _fail_contract(workspace, relpath, payload):
            if relpath == DEFAULT_CONTRACT_RELPATH:
                raise OnlyWhenApproveError("injected failure after capture")
            return real_write(workspace, relpath, payload)

        with patch.object(mod, "_atomic_write_pinned_json", side_effect=_fail_contract):
            with self.assertRaises(OnlyWhenApproveError):
                prepare_budget_approve_binding(
                    self.ws, proposal, now_unix=NOW_UNIX
                )

        self.assertEqual(self.live_path.read_bytes(), unique)
        captured = (self.ws / DEFAULT_LIVE_INPUT_RELPATH).read_bytes()
        self.assertEqual(captured, unique)
        self.assertIn(b"UNIQUE_MARKER_OW_M1_07_DO_NOT_LOSE", captured)

        # Reset live to plain before while leaving unique capture in place.
        self.live_path.write_bytes(self.live_bytes)
        before_proposal = self._proposal_for_live_budget(
            live_path=self.ws / DEFAULT_BUDGET_BEFORE_RELPATH
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(
                self.ws, before_proposal, now_unix=NOW_UNIX
            )
        self.assertRegex(
            str(ctx.exception).lower(), r"different bytes|refusing overwrite"
        )
        # Unique capture must not have been replaced with the before fixture.
        self.assertEqual(
            (self.ws / DEFAULT_LIVE_INPUT_RELPATH).read_bytes(), unique
        )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)


class OnlyWhenApproveLifecycleTests(_OnlyWhenApproveWorkspace):
    def test_happy_path_uses_documented_test_double_then_preflight_run(self) -> None:
        proposal = self._proposal_for_live_budget()
        before_bytes = (self.ws / DEFAULT_BUDGET_BEFORE_RELPATH).read_bytes()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        # Prepare left live untouched (still before-state).
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        self.assertTrue(contract_path.is_file())

        approval = approve(self.ws, contract_path, now=float(NOW_UNIX))
        self.assertEqual(approval["confirm_channel"], "local_tty_approve")
        self.assertEqual(CONFIRM_PHRASE, "APPROVE")

        result = run_budget_patch_after_approval(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertTrue(result.preflight_ok)
        self.assertTrue(result.run_ok)
        self.assertTrue(result.promoted)
        self.assertTrue(result.matches_expected_after)
        self.assertFalse(result.to_dict()["marks_activity_verified"])

        live = load_budget_document_nofollow(self.ws, DEFAULT_LIVE_BUDGET_RELPATH)
        after = load_budget_document_nofollow(self.ws, DEFAULT_BUDGET_AFTER_RELPATH)
        self.assertTrue(budget_documents_financially_equal(live, after))
        self.assertEqual(
            (self.ws / DEFAULT_BUDGET_BEFORE_RELPATH).read_bytes(), before_bytes
        )
        self.assertTrue((self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH).is_file())

        findings = findings_from_fixture_pack(ROOT)
        card = build_proposal_card(
            proposal, findings=findings, workspace=ROOT
        )
        # Findings-bearing cards re-bind on open (workspace + sealed proposal).
        # Three-way negatives: omit both, workspace-only, proposal-only.
        with self.assertRaises(OnlyWhenBudgetError) as ctx_none:
            open_proposal_card(card, now_unix=NOW_UNIX)
        self.assertRegex(
            str(ctx_none.exception).lower(),
            r"requires workspace|sealed proposal|evidence binding",
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx_ws:
            open_proposal_card(card, now_unix=NOW_UNIX, workspace=ROOT)
        self.assertRegex(
            str(ctx_ws.exception).lower(),
            r"requires workspace|sealed proposal|evidence binding",
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx_prop:
            open_proposal_card(card, now_unix=NOW_UNIX, proposal=proposal)
        self.assertRegex(
            str(ctx_prop.exception).lower(),
            r"requires workspace|sealed proposal|evidence binding",
        )
        opened = open_proposal_card(
            card, now_unix=NOW_UNIX, workspace=ROOT, proposal=proposal
        )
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
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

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

        # Live remains at before amounts; applied output not created.
        live = load_budget_document_nofollow(self.ws, DEFAULT_LIVE_BUDGET_RELPATH)
        before = load_budget_document_nofollow(
            self.ws, DEFAULT_BUDGET_BEFORE_RELPATH
        )
        self.assertTrue(budget_documents_financially_equal(live, before))
        self.assertFalse((self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH).exists())


class OnlyWhenApproveConfirmChannelPinTests(_OnlyWhenApproveWorkspace):
    """OnlyWhen budget path requires prepare-recorded local TTY confirm_channel."""

    def _settle_remote_human_confirm(self, contract_path: Path) -> None:
        arm_remote_confirm(
            contract_path=contract_path,
            workspace=self.ws,
            stdin=PhraseReader(""),
            stdout=NullWriter(),
            skip_tty_check=True,
            now=float(NOW_UNIX),
        )
        state_dir = run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        challenge = read_local_challenge_for_display(state_dir)
        self.assertIsNotNone(challenge)
        settle_remote_confirm(
            contract_path=contract_path,
            workspace=self.ws,
            challenge=challenge or "",
            phrase="APPROVE",
            now=float(NOW_UNIX),
        )

    def test_assert_refuses_missing_confirm_channel(self) -> None:
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            _assert_approval_matches_prepare_channel(
                {},
                expected_confirm_channel=APPROVAL_METHOD_LOCAL_TTY,
            )
        self.assertIn("missing", str(ctx.exception).lower())
        self.assertIn("local tty", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)

    def test_assert_refuses_unknown_confirm_channel(self) -> None:
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            _assert_approval_matches_prepare_channel(
                {"confirm_channel": "agent_auto_approve"},
                expected_confirm_channel=APPROVAL_METHOD_LOCAL_TTY,
            )
        self.assertIn("local tty", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)

    def test_assert_refuses_remote_human_confirm_channel(self) -> None:
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            _assert_approval_matches_prepare_channel(
                {"confirm_channel": "remote_human_confirm"},
                expected_confirm_channel=APPROVAL_METHOD_LOCAL_TTY,
            )
        self.assertIn("local tty", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)

    def test_assert_accepts_local_tty_channel(self) -> None:
        _assert_approval_matches_prepare_channel(
            {"confirm_channel": APPROVAL_METHOD_LOCAL_TTY},
            expected_confirm_channel=APPROVAL_METHOD_LOCAL_TTY,
        )

    def test_run_refuses_remote_human_confirm(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self.assertEqual(binding.approval_method, APPROVAL_METHOD_LOCAL_TTY)
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        self._settle_remote_human_confirm(contract_path)
        approval = load_approval(
            run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        )
        self.assertIsNotNone(approval)
        self.assertEqual(approval["confirm_channel"], "remote_human_confirm")
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertIn("local tty", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_resume_refuses_remote_human_confirm(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        self._settle_remote_human_confirm(contract_path)
        # Engine accepts remote_human_confirm for preflight/run.
        preflight(
            contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX)
        )
        run_contract(
            contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX)
        )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertIn("local tty", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_run_accepts_local_tty_confirm_channel(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approval = approve(self.ws, contract_path, now=float(NOW_UNIX))
        self.assertEqual(approval["confirm_channel"], APPROVAL_METHOD_LOCAL_TTY)
        result = run_budget_patch_after_approval(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertTrue(result.promoted)

    def test_forged_binding_approval_method_remote_refused(self) -> None:
        """``dataclasses.replace(binding, approval_method=remote)`` must refuse.

        Prepare always records ``local_tty_approve``. Forging the binding to
        ``remote_human_confirm`` plus a remote settle must not promote; live
        stays unchanged. Deleting the prepare-method pin admits this path.
        """
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self.assertEqual(binding.approval_method, APPROVAL_METHOD_LOCAL_TTY)
        forged = replace(binding, approval_method="remote_human_confirm")
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        self._settle_remote_human_confirm(contract_path)
        approval = load_approval(
            run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        )
        self.assertIsNotNone(approval)
        self.assertEqual(approval["confirm_channel"], "remote_human_confirm")
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, forged, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertIn("local tty", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def _prepare_and_tty_approve(self):
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approval = approve(self.ws, contract_path, now=float(NOW_UNIX))
        return proposal, binding, contract_path, approval

    def _lookup_with_channel_override(self, binding, *, confirm_channel):
        """Drive lookup's channel pin with a synthetic approval document.

        Chain / TTL checks are stubbed so the refusal under test is only the
        prepare-recorded local-TTY ``confirm_channel`` gate on the Outcome
        Check lookup path (not a planted-approval / chain failure).
        """
        if confirm_channel is None:
            synthetic = {"schema_version": 1}
        else:
            synthetic = {
                "schema_version": 1,
                "confirm_channel": confirm_channel,
            }
        # Nested ``with`` (not parenthesized multi-context) for Python 3.9.
        with patch(
            "runspecimen.onlywhen_approve.load_approval",
            return_value=synthetic,
        ):
            with patch(
                "runspecimen.onlywhen_approve.approval_matches_latest_event",
                return_value=(True, ""),
            ):
                with patch(
                    "runspecimen.onlywhen_approve.approval_is_valid",
                    return_value=(True, ""),
                ):
                    return lookup_promote_events_for_binding(
                        self.ws, binding, now_unix=NOW_UNIX + 10
                    )

    def test_lookup_refuses_remote_human_confirm(self) -> None:
        # P3: Outcome Check lookup itself pins confirm_channel (not only run).
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        self._settle_remote_human_confirm(contract_path)
        approval = load_approval(
            run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        )
        self.assertIsNotNone(approval)
        self.assertEqual(approval["confirm_channel"], "remote_human_confirm")
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            lookup_promote_events_for_binding(
                self.ws, binding, now_unix=NOW_UNIX + 10
            )
        self.assertIn("local tty", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_lookup_refuses_missing_confirm_channel(self) -> None:
        _proposal, binding, _cpath, _approval = self._prepare_and_tty_approve()
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            self._lookup_with_channel_override(binding, confirm_channel=None)
        self.assertIn("missing", str(ctx.exception).lower())
        self.assertIn("local tty", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)

    def test_lookup_refuses_unknown_confirm_channel(self) -> None:
        _proposal, binding, _cpath, _approval = self._prepare_and_tty_approve()
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            self._lookup_with_channel_override(
                binding, confirm_channel="agent_auto_approve"
            )
        self.assertIn("local tty", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)

    def test_lookup_accepts_local_tty_confirm_channel(self) -> None:
        proposal, binding, _cpath, approval = self._prepare_and_tty_approve()
        self.assertEqual(approval["confirm_channel"], APPROVAL_METHOD_LOCAL_TTY)
        started, completed = lookup_promote_events_for_binding(
            self.ws, binding, now_unix=NOW_UNIX + 10
        )
        self.assertIsNone(started)
        self.assertIsNone(completed)
        result = run_budget_patch_after_approval(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertTrue(result.promoted)
        started, completed = lookup_promote_events_for_binding(
            self.ws, binding, now_unix=NOW_UNIX + 20
        )
        self.assertIsNotNone(started)
        self.assertIsNotNone(completed)

    def test_lookup_load_contract_wrap_is_path_free(self) -> None:
        """#140 lookup must wrap load_contract like #134 authorize/prepare."""
        if os.geteuid() == 0:
            self.skipTest("chmod 000 is not an effective refusal when running as root")
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        os.chmod(contract_path, 0o000)
        try:
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                lookup_promote_events_for_binding(
                    self.ws, binding, now_unix=NOW_UNIX + 10
                )
            message = str(ctx.exception)
            cause = ctx.exception.__cause__
            context = ctx.exception.__context__
        finally:
            os.chmod(contract_path, 0o644)
        self.assertEqual(
            message,
            "pinned contract unreadable or invalid; refuse promote lookup "
            "(live unchanged)",
        )
        self.assertIsNone(cause)
        self.assertIsNone(context)
        self.assertNotIn("/", message)
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_lookup_refuses_binding_proposal_seal_wrong_type_amount_free(
        self,
    ) -> None:
        """Exact-type: non-str binding.proposal_seal_sha256 must refuse lookup."""
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        forged = replace(binding, proposal_seal_sha256=1)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            lookup_promote_events_for_binding(
                self.ws, forged, now_unix=NOW_UNIX + 10
            )
        self.assertEqual(str(ctx.exception), LOOKUP_BINDING_IDENTITY_REFUSED)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertNotIn("/", str(ctx.exception))
        self._assert_amount_free_exception(ctx.exception)

    def test_lookup_refuses_forged_binding_revision_float_not_empty_trail(
        self,
    ) -> None:
        """P3-2: proposal_revision=1.0 must raise, not return (None, None).

        Mutation pin: removing the entry identity gate lets soft ``1.0 == 1``
        match promote bodies and return the real trail while the suite stays
        green on older empty-trail soft-miss behavior.
        """
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        result = run_budget_patch_after_approval(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertTrue(result.promoted)
        real_started, real_completed = lookup_promote_events_for_binding(
            self.ws, binding, now_unix=NOW_UNIX + 20
        )
        self.assertIsNotNone(real_started)
        self.assertIsNotNone(real_completed)
        forged = replace(binding, proposal_revision=1.0)
        self.assertTrue(forged.proposal_revision == binding.proposal_revision)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            lookup_promote_events_for_binding(
                self.ws, forged, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(str(ctx.exception), LOOKUP_BINDING_IDENTITY_REFUSED)
        self.assertIs(ctx.exception.args[0], LOOKUP_BINDING_IDENTITY_REFUSED)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertNotIn("/", str(ctx.exception))
        self._assert_amount_free_exception(ctx.exception)

    def test_lookup_refuses_forged_binding_revision_bool_not_empty_trail(
        self,
    ) -> None:
        """P3-2: proposal_revision=True must raise at lookup entry."""
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        result = run_budget_patch_after_approval(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertTrue(result.promoted)
        forged = replace(binding, proposal_revision=True)
        self.assertTrue(forged.proposal_revision == 1)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            lookup_promote_events_for_binding(
                self.ws, forged, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(str(ctx.exception), LOOKUP_BINDING_IDENTITY_REFUSED)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertNotIn("/", str(ctx.exception))
        self._assert_amount_free_exception(ctx.exception)

    def test_lookup_refuses_forged_binding_proposal_id_non_str(
        self,
    ) -> None:
        """P3-2: non-str proposal_id must raise at lookup entry."""
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        forged = replace(binding, proposal_id=1)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            lookup_promote_events_for_binding(
                self.ws, forged, now_unix=NOW_UNIX + 10
            )
        self.assertEqual(str(ctx.exception), LOOKUP_BINDING_IDENTITY_REFUSED)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertNotIn("/", str(ctx.exception))
        self._assert_amount_free_exception(ctx.exception)

    def test_lookup_path_escape_and_oserror_wrap_is_path_free(self) -> None:
        """Residual (c): public lookup wraps PathEscapeError/OSError path-free.

        Trail-ordering ``PROMOTE_TRAIL_ORDERING_REFUSED`` still propagates by
        identity for Activity reconcile mapping.
        """
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        with patch(
            "runspecimen.onlywhen_approve._require_valid_approval",
            side_effect=PathEscapeError("escaped /abs/path/approval.json"),
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                lookup_promote_events_for_binding(
                    self.ws, binding, now_unix=NOW_UNIX + 10
                )
        self.assertEqual(str(ctx.exception), LOOKUP_PATH_IO_REFUSED)
        self.assertIs(ctx.exception.args[0], LOOKUP_PATH_IO_REFUSED)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertNotIn("/", str(ctx.exception))
        self.assertNotIn("approval.json", str(ctx.exception))
        self._assert_amount_free_exception(ctx.exception)

        with patch(
            "runspecimen.onlywhen_approve._require_valid_approval",
            side_effect=OSError(13, "Permission denied: /abs/events.jsonl"),
        ):
            with self.assertRaises(OnlyWhenApproveError) as os_ctx:
                lookup_promote_events_for_binding(
                    self.ws, binding, now_unix=NOW_UNIX + 10
                )
        self.assertEqual(str(os_ctx.exception), LOOKUP_PATH_IO_REFUSED)
        self.assertIsNone(os_ctx.exception.__cause__)
        self.assertIsNone(os_ctx.exception.__context__)
        self.assertNotIn("/", str(os_ctx.exception))
        self._assert_amount_free_exception(os_ctx.exception)

        # Identity: trail-ordering refusal must not be rewritten by the IO wrap.
        with patch(
            "runspecimen.onlywhen_approve._require_valid_approval",
            return_value=None,
        ):
            with patch(
                "runspecimen.onlywhen_approve._promote_events_from_seal_and_log",
                side_effect=OnlyWhenApproveError(PROMOTE_TRAIL_ORDERING_REFUSED),
            ):
                with self.assertRaises(OnlyWhenApproveError) as trail_ctx:
                    lookup_promote_events_for_binding(
                        self.ws, binding, now_unix=NOW_UNIX + 10
                    )
        self.assertIs(
            trail_ctx.exception.args[0], PROMOTE_TRAIL_ORDERING_REFUSED
        )
        self.assertEqual(str(trail_ctx.exception), PROMOTE_TRAIL_ORDERING_REFUSED)

    def test_outcome_check_refuses_remote_human_confirm_never_verified(
        self,
    ) -> None:
        # End-to-end: remote settle must not mint verified Activity.
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        self._settle_remote_human_confirm(contract_path)
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        msg = str(ctx.exception).lower()
        self.assertIn("local tty", msg)
        # Wrapped OnlyWhenApproveError may be __cause__; still amount-free text.
        for amount in ("99.00", "35.00", "40.00", "1200.00", "1205.00", "12.00"):
            self.assertNotIn(amount, str(ctx.exception))
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

class OnlyWhenApproveSealedProposalBindTests(_OnlyWhenApproveWorkspace):
    """Run/resume must bind to approval-bound seal (not forgeable binding)."""

    def _prepare_and_approve(self):
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        return proposal, binding

    def _prepare_approve_run_only(self):
        proposal, binding = self._prepare_and_approve()
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        preflight(
            contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX)
        )
        run_contract(
            contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX)
        )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        return proposal, binding

    def _forge_binding_for_proposal(self, binding, tampered):
        """``dataclasses.replace`` binding fields to match a rewritten proposal."""
        return replace(
            binding,
            operation=tampered.operation,
            target_path=tampered.target.path,
            target_sha256=tampered.target.sha256.lower(),
            canonical_arguments_sha256=_canonical_arguments_sha256(
                tampered.canonical_arguments
            ),
            proposal_seal_sha256=proposal_seal_sha256(tampered),
        )

    def test_binding_seals_operation_target_and_money_digest(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self.assertEqual(binding.operation, "budget_limit_patch")
        self.assertEqual(binding.target_path, DEFAULT_LIVE_BUDGET_RELPATH)
        self.assertEqual(binding.target_sha256, proposal.target.sha256.lower())
        self.assertEqual(len(binding.canonical_arguments_sha256), 64)
        self.assertEqual(binding.proposal_seal_sha256, proposal_seal_sha256(proposal))
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        self.assertTrue(seal_path.is_file())
        seal = json.loads(seal_path.read_text(encoding="utf-8"))
        self.assertEqual(seal["proposal_seal_sha256"], binding.proposal_seal_sha256)
        self.assertEqual(seal["schema_version"], 2)
        self.assertEqual(len(seal["proposal_canonical_sha256"]), 64)
        self.assertIn("proposal_canonical_sha256", seal)
        payload = binding.to_dict()
        self.assertEqual(payload["operation"], "budget_limit_patch")
        self.assertEqual(
            payload["canonical_arguments_sha256"],
            binding.canonical_arguments_sha256,
        )

    def _rewrite_seal_after_prepare(self, **fields):
        """Rewrite seal fields after prepare; return (proposal, binding, seal_doc).

        Caller must approve afterward so ``source_hash`` covers the rewritten
        bytes. Embedded digests / other fields are left alone unless overridden.
        """
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        seal = json.loads(seal_path.read_text(encoding="utf-8"))
        seal.update(fields)
        seal_path.write_text(
            json.dumps(seal, indent=2, sort_keys=False) + "\n", encoding="utf-8"
        )
        rewritten = json.loads(seal_path.read_text(encoding="utf-8"))
        for key, value in fields.items():
            self.assertEqual(rewritten.get(key), value)
        return proposal, binding, rewritten

    def _approve_engine_run_only(self, binding, proposal):
        """Approve + engine preflight/run (no authorize seal gate) for resume tests."""
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        preflight(
            contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX)
        )
        run_contract(
            contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX)
        )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        return proposal, binding

    def _assert_schema_version_refusal(self, ctx) -> None:
        self.assertEqual(
            str(ctx.exception),
            "approval-bound proposal seal schema_version mismatch",
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_run_refuses_seal_schema_version_mismatch_amount_free(self) -> None:
        """Seal schema_version != 2 must refuse even with a correct canonical digest.

        Rewrite the on-disk seal to schema_version=1 after prepare (keeping every
        other field, including ``proposal_canonical_sha256`` and the embedded
        ``proposal_seal_sha256``), then approve so ``source_hash`` covers the
        rewritten bytes. Authorize must refuse at the dedicated schema_version
        gate; live stays unchanged. Removing only that gate lets this path
        succeed (mutation target).
        """
        proposal, binding, rewritten = self._rewrite_seal_after_prepare(
            schema_version=1
        )
        self.assertEqual(rewritten["schema_version"], 1)
        self.assertEqual(
            rewritten["proposal_seal_sha256"], binding.proposal_seal_sha256
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_schema_version_refusal(ctx)

    def test_run_refuses_seal_schema_version_float_2_0_amount_free(self) -> None:
        """JSON float ``2.0`` must not satisfy ``type is int`` (``2.0 == 2``)."""
        proposal, binding, rewritten = self._rewrite_seal_after_prepare(
            schema_version=2.0
        )
        self.assertIs(type(rewritten["schema_version"]), float)
        self.assertEqual(rewritten["schema_version"], 2.0)
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_schema_version_refusal(ctx)

    def test_run_refuses_seal_schema_version_bool_true_amount_free(self) -> None:
        """Bool ``True`` is an ``int`` subclass; ``type is int`` must refuse it."""
        proposal, binding, rewritten = self._rewrite_seal_after_prepare(
            schema_version=True
        )
        self.assertIs(type(rewritten["schema_version"]), bool)
        self.assertIs(rewritten["schema_version"], True)
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_schema_version_refusal(ctx)

    def test_run_refuses_seal_schema_version_str_2_amount_free(self) -> None:
        """String ``\"2\"`` must not satisfy the exact-int schema_version gate."""
        proposal, binding, rewritten = self._rewrite_seal_after_prepare(
            schema_version="2"
        )
        self.assertIs(type(rewritten["schema_version"]), str)
        self.assertEqual(rewritten["schema_version"], "2")
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_schema_version_refusal(ctx)

    def test_resume_refuses_seal_schema_version_float_2_0_amount_free(self) -> None:
        proposal, binding, rewritten = self._rewrite_seal_after_prepare(
            schema_version=2.0
        )
        self.assertIs(type(rewritten["schema_version"]), float)
        self._approve_engine_run_only(binding, proposal)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_schema_version_refusal(ctx)

    def test_resume_refuses_seal_schema_version_bool_true_amount_free(self) -> None:
        proposal, binding, rewritten = self._rewrite_seal_after_prepare(
            schema_version=True
        )
        self.assertIs(type(rewritten["schema_version"]), bool)
        self._approve_engine_run_only(binding, proposal)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_schema_version_refusal(ctx)

    def test_resume_refuses_seal_schema_version_str_2_amount_free(self) -> None:
        proposal, binding, rewritten = self._rewrite_seal_after_prepare(
            schema_version="2"
        )
        self.assertIs(type(rewritten["schema_version"]), str)
        self._approve_engine_run_only(binding, proposal)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_schema_version_refusal(ctx)

    def _assert_fixed_seal_refusal(self, ctx, message: str) -> None:
        self.assertEqual(str(ctx.exception), message)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self._assert_amount_free_exception(ctx.exception)
        self.assertNotIn("/", str(ctx.exception))
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def _run_seal_rewrite_refusal(self, message: str, **fields) -> None:
        proposal, binding, _rewritten = self._rewrite_seal_after_prepare(**fields)
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_fixed_seal_refusal(ctx, message)

    def _resume_seal_rewrite_refusal(self, message: str, **fields) -> None:
        proposal, binding, _rewritten = self._rewrite_seal_after_prepare(**fields)
        self._approve_engine_run_only(binding, proposal)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_fixed_seal_refusal(ctx, message)

    # --- Exact-type int field negatives (float / bool / str) ---

    def test_run_refuses_seal_proposal_revision_float_amount_free(self) -> None:
        self._run_seal_rewrite_refusal(
            "proposal_revision does not match sealed approved proposal",
            proposal_revision=1.0,
        )

    def test_run_refuses_seal_proposal_revision_bool_amount_free(self) -> None:
        self._run_seal_rewrite_refusal(
            "proposal_revision does not match sealed approved proposal",
            proposal_revision=True,
        )

    def test_run_refuses_seal_proposal_revision_str_amount_free(self) -> None:
        self._run_seal_rewrite_refusal(
            "proposal_revision does not match sealed approved proposal",
            proposal_revision="1",
        )

    def test_resume_refuses_seal_proposal_revision_float_amount_free(self) -> None:
        self._resume_seal_rewrite_refusal(
            "proposal_revision does not match sealed approved proposal",
            proposal_revision=1.0,
        )

    def test_resume_refuses_seal_proposal_revision_bool_amount_free(self) -> None:
        self._resume_seal_rewrite_refusal(
            "proposal_revision does not match sealed approved proposal",
            proposal_revision=True,
        )

    def test_resume_refuses_seal_proposal_revision_str_amount_free(self) -> None:
        self._resume_seal_rewrite_refusal(
            "proposal_revision does not match sealed approved proposal",
            proposal_revision="1",
        )

    def test_run_refuses_seal_contract_version_float_amount_free(self) -> None:
        self._run_seal_rewrite_refusal(
            "proposal contract_version does not match sealed approved proposal",
            contract_version=1.0,
        )

    def test_run_refuses_seal_contract_version_bool_amount_free(self) -> None:
        self._run_seal_rewrite_refusal(
            "proposal contract_version does not match sealed approved proposal",
            contract_version=True,
        )

    def test_run_refuses_seal_contract_version_str_amount_free(self) -> None:
        self._run_seal_rewrite_refusal(
            "proposal contract_version does not match sealed approved proposal",
            contract_version="1",
        )

    def test_resume_refuses_seal_contract_version_float_amount_free(self) -> None:
        self._resume_seal_rewrite_refusal(
            "proposal contract_version does not match sealed approved proposal",
            contract_version=1.0,
        )

    def test_resume_refuses_seal_contract_version_bool_amount_free(self) -> None:
        self._resume_seal_rewrite_refusal(
            "proposal contract_version does not match sealed approved proposal",
            contract_version=True,
        )

    def test_resume_refuses_seal_contract_version_str_amount_free(self) -> None:
        self._resume_seal_rewrite_refusal(
            "proposal contract_version does not match sealed approved proposal",
            contract_version="1",
        )

    # --- Exact-type string field wrong-type negatives ---

    def test_run_refuses_seal_schema_kind_wrong_type_amount_free(self) -> None:
        self._run_seal_rewrite_refusal(
            "approval-bound proposal seal schema_kind mismatch",
            schema_kind=1,
        )

    def test_resume_refuses_seal_schema_kind_wrong_type_amount_free(self) -> None:
        self._resume_seal_rewrite_refusal(
            "approval-bound proposal seal schema_kind mismatch",
            schema_kind=1,
        )

    def test_run_refuses_seal_proposal_id_wrong_type_amount_free(self) -> None:
        self._run_seal_rewrite_refusal(
            "proposal_id does not match sealed approved proposal",
            proposal_id=1,
        )

    def test_resume_refuses_seal_proposal_id_wrong_type_amount_free(self) -> None:
        self._resume_seal_rewrite_refusal(
            "proposal_id does not match sealed approved proposal",
            proposal_id=1,
        )

    def test_run_refuses_seal_operation_wrong_type_amount_free(self) -> None:
        self._run_seal_rewrite_refusal(
            "proposal operation does not match sealed approved proposal",
            operation=1,
        )

    def test_resume_refuses_seal_operation_wrong_type_amount_free(self) -> None:
        self._resume_seal_rewrite_refusal(
            "proposal operation does not match sealed approved proposal",
            operation=1,
        )

    def test_run_refuses_seal_target_path_wrong_type_amount_free(self) -> None:
        self._run_seal_rewrite_refusal(
            "proposal target.path does not match sealed approved proposal",
            target_path=1,
        )

    def test_resume_refuses_seal_target_path_wrong_type_amount_free(self) -> None:
        self._resume_seal_rewrite_refusal(
            "proposal target.path does not match sealed approved proposal",
            target_path=1,
        )

    def test_run_refuses_seal_target_sha256_wrong_type_amount_free(self) -> None:
        self._run_seal_rewrite_refusal(
            "proposal target.sha256 does not match sealed approved proposal",
            target_sha256=1,
        )

    def test_resume_refuses_seal_target_sha256_wrong_type_amount_free(self) -> None:
        self._resume_seal_rewrite_refusal(
            "proposal target.sha256 does not match sealed approved proposal",
            target_sha256=1,
        )

    def test_run_refuses_seal_canonical_arguments_sha256_wrong_type_amount_free(
        self,
    ) -> None:
        self._run_seal_rewrite_refusal(
            "proposal money fields do not match sealed approved proposal",
            canonical_arguments_sha256=1,
        )

    def test_resume_refuses_seal_canonical_arguments_sha256_wrong_type_amount_free(
        self,
    ) -> None:
        self._resume_seal_rewrite_refusal(
            "proposal money fields do not match sealed approved proposal",
            canonical_arguments_sha256=1,
        )

    def test_run_refuses_seal_proposal_canonical_sha256_wrong_type_amount_free(
        self,
    ) -> None:
        self._run_seal_rewrite_refusal(
            "proposal canonical digest does not match sealed approved proposal",
            proposal_canonical_sha256=1,
        )

    def test_resume_refuses_seal_proposal_canonical_sha256_wrong_type_amount_free(
        self,
    ) -> None:
        self._resume_seal_rewrite_refusal(
            "proposal canonical digest does not match sealed approved proposal",
            proposal_canonical_sha256=1,
        )

    def test_run_refuses_missing_proposal_canonical_sha256_structurally_invalid(
        self,
    ) -> None:
        """Missing ``proposal_canonical_sha256`` under covering approval.

        Mutation lock: removing that key from the structural digest loop
        admits this path (field compare would see ``None`` / absent and emit a
        different mismatch message, or worse accept).
        """
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        seal = json.loads(seal_path.read_text(encoding="utf-8"))
        self.assertIn("proposal_canonical_sha256", seal)
        del seal["proposal_canonical_sha256"]
        seal_path.write_text(
            json.dumps(seal, indent=2, sort_keys=False) + "\n", encoding="utf-8"
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_fixed_seal_refusal(
            ctx, approve_mod.PROPOSAL_SEAL_STRUCTURALLY_INVALID
        )

    def test_run_refuses_malformed_proposal_canonical_sha256_structurally_invalid(
        self,
    ) -> None:
        """Non-hex digest string is corrupt stored evidence, not a mismatch."""
        self._run_seal_rewrite_refusal(
            approve_mod.PROPOSAL_SEAL_STRUCTURALLY_INVALID,
            proposal_canonical_sha256="g" * 64,
        )

    def test_run_refuses_null_proposal_canonical_sha256_structurally_invalid(
        self,
    ) -> None:
        self._run_seal_rewrite_refusal(
            approve_mod.PROPOSAL_SEAL_STRUCTURALLY_INVALID,
            proposal_canonical_sha256=None,
        )

    def test_run_refuses_seal_proposal_seal_sha256_wrong_type_amount_free(self) -> None:
        self._run_seal_rewrite_refusal(
            "approval-bound proposal seal proposal_seal_sha256 type mismatch",
            proposal_seal_sha256=1,
        )

    def test_resume_refuses_seal_proposal_seal_sha256_wrong_type_amount_free(
        self,
    ) -> None:
        self._resume_seal_rewrite_refusal(
            "approval-bound proposal seal proposal_seal_sha256 type mismatch",
            proposal_seal_sha256=1,
        )

    # --- P2-X hardlink / P2-Y chmod seal IO ---

    def test_run_refuses_hardlinked_seal_amount_free(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        alias = self.ws / "outside-source-seal-alias.json"
        try:
            os.link(seal_path, alias)
        except OSError as exc:
            self.skipTest(f"hardlink unavailable: {exc}")
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_fixed_seal_refusal(
            ctx, "approval-bound proposal seal unreadable"
        )

    def test_resume_refuses_hardlinked_seal_amount_free(self) -> None:
        proposal, binding = self._prepare_approve_run_only()
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        alias = self.ws / "outside-source-seal-alias.json"
        try:
            os.link(seal_path, alias)
        except OSError as exc:
            self.skipTest(f"hardlink unavailable: {exc}")
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_fixed_seal_refusal(
            ctx, "approval-bound proposal seal unreadable"
        )

    def test_run_refuses_chmod_000_seal_amount_free(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("chmod 000 is not an effective refusal when running as root")
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        os.chmod(seal_path, 0o000)
        try:
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                run_budget_patch_after_approval(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
            self._assert_fixed_seal_refusal(
                ctx,
                "approval source hash unavailable; refuse execution (live unchanged)",
            )
        finally:
            os.chmod(seal_path, 0o644)

    def test_resume_refuses_chmod_000_seal_amount_free(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("chmod 000 is not an effective refusal when running as root")
        proposal, binding = self._prepare_approve_run_only()
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        os.chmod(seal_path, 0o000)
        try:
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                promote_authorized_budget_patch(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
            self._assert_fixed_seal_refusal(
                ctx,
                "approval source hash unavailable; refuse execution (live unchanged)",
            )
        finally:
            os.chmod(seal_path, 0o644)

    # --- P2-1: binding exact-type gates ---

    def _run_forged_binding_refusal(self, message: str, **binding_fields) -> None:
        proposal, binding = self._prepare_and_approve()
        forged = replace(binding, **binding_fields)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, forged, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_fixed_seal_refusal(ctx, message)

    def _resume_forged_binding_refusal(self, message: str, **binding_fields) -> None:
        proposal, binding = self._prepare_approve_run_only()
        forged = replace(binding, **binding_fields)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, forged, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_fixed_seal_refusal(ctx, message)

    def test_run_refuses_binding_proposal_revision_float_amount_free(self) -> None:
        self._run_forged_binding_refusal(
            "binding proposal_revision mismatch; revision bump requires fresh review",
            proposal_revision=1.0,
        )

    def test_run_refuses_binding_proposal_revision_bool_amount_free(self) -> None:
        self._run_forged_binding_refusal(
            "binding proposal_revision mismatch; revision bump requires fresh review",
            proposal_revision=True,
        )

    def test_resume_refuses_binding_proposal_revision_float_amount_free(self) -> None:
        self._resume_forged_binding_refusal(
            "binding proposal_revision mismatch; revision bump requires fresh review",
            proposal_revision=1.0,
        )

    def test_resume_refuses_binding_proposal_revision_bool_amount_free(self) -> None:
        self._resume_forged_binding_refusal(
            "binding proposal_revision mismatch; revision bump requires fresh review",
            proposal_revision=True,
        )

    def test_run_refuses_binding_proposal_id_wrong_type_amount_free(self) -> None:
        self._run_forged_binding_refusal(
            "binding proposal_id mismatch",
            proposal_id=1,
        )

    def test_resume_refuses_binding_proposal_id_wrong_type_amount_free(self) -> None:
        self._resume_forged_binding_refusal(
            "binding proposal_id mismatch",
            proposal_id=1,
        )

    def test_run_refuses_binding_proposal_seal_sha256_wrong_type_amount_free(
        self,
    ) -> None:
        self._run_forged_binding_refusal(
            "binding proposal seal does not match approval-bound seal; "
            "refuse forged binding",
            proposal_seal_sha256=1,
        )

    def test_resume_refuses_binding_proposal_seal_sha256_wrong_type_amount_free(
        self,
    ) -> None:
        self._resume_forged_binding_refusal(
            "binding proposal seal does not match approval-bound seal; "
            "refuse forged binding",
            proposal_seal_sha256=b"not-a-digest",
        )

    def test_run_refuses_rewritten_money_amount_free(self) -> None:
        proposal, binding = self._prepare_and_approve()
        tampered = self._rewrite_proposal(
            proposal,
            canonical_arguments={"limit_eur_after": "99.00"},
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self.assertIn("money", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_run_refuses_rewritten_target_sha256_amount_free(self) -> None:
        proposal, binding = self._prepare_and_approve()
        tampered = self._rewrite_proposal(
            proposal,
            target_sha256="a" * 64,
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self.assertIn("target.sha256", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_run_refuses_rewritten_target_path_amount_free(self) -> None:
        proposal, binding = self._prepare_and_approve()
        tampered = self._rewrite_proposal(
            proposal,
            target_path="other-budget.json",
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self.assertIn("target.path", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_run_refuses_rewritten_operation_amount_free(self) -> None:
        proposal, binding = self._prepare_and_approve()
        tampered = self._rewrite_proposal(proposal, operation="read_snapshot")
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self.assertIn("operation", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_run_refuses_combined_rewrites_amount_free(self) -> None:
        proposal, binding = self._prepare_and_approve()
        tampered = self._rewrite_proposal(
            proposal,
            operation="read_snapshot",
            target_path="other-budget.json",
            target_sha256="c" * 64,
            canonical_arguments={"limit_eur_after": "99.00"},
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_run_refuses_forged_binding_matching_rewritten_proposal(self) -> None:
        proposal, binding = self._prepare_and_approve()
        tampered = self._rewrite_proposal(
            proposal,
            canonical_arguments={"limit_eur_after": "99.00"},
        )
        forged = self._forge_binding_for_proposal(binding, tampered)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, forged, tampered, now_unix=NOW_UNIX + 10
            )
        # Approval-bound disk seal still refuses even when binding matches.
        self.assertIn("money", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def _assert_canonical_seal_refusal(self, ctx) -> None:
        """Pin the field-level canonical-digest refusal (not a generic seal miss)."""
        self.assertEqual(
            str(ctx.exception),
            "proposal canonical digest does not match sealed approved proposal",
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_run_refuses_disk_rewritten_canonical_digest_amount_free(self) -> None:
        """Disk-only ``proposal_canonical_sha256`` rewrite must hit the field check.

        Keeps embedded ``proposal_seal_sha256`` so removing only the canonical
        compare would admit this path (mutation target).
        """
        forged = "0" * 64
        proposal, binding, rewritten = self._rewrite_seal_after_prepare(
            proposal_canonical_sha256=forged
        )
        self.assertEqual(rewritten["proposal_canonical_sha256"], forged)
        self.assertEqual(
            rewritten["proposal_seal_sha256"], binding.proposal_seal_sha256
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_canonical_seal_refusal(ctx)

    def test_resume_refuses_disk_rewritten_canonical_digest_amount_free(self) -> None:
        forged = "0" * 64
        proposal, binding, rewritten = self._rewrite_seal_after_prepare(
            proposal_canonical_sha256=forged
        )
        self.assertEqual(rewritten["proposal_canonical_sha256"], forged)
        self._approve_engine_run_only(binding, proposal)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_canonical_seal_refusal(ctx)

    def test_run_refuses_rewritten_session_id_amount_free(self) -> None:
        proposal, binding = self._prepare_and_approve()
        tampered = self._rewrite_proposal(
            proposal, session_id="sess-forged-other"
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self._assert_canonical_seal_refusal(ctx)

    def test_run_refuses_rewritten_evidence_hashes_amount_free(self) -> None:
        proposal, binding = self._prepare_and_approve()
        tampered = self._rewrite_proposal(
            proposal,
            evidence_hashes={"november-charges.csv": "ab" * 32},
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self._assert_canonical_seal_refusal(ctx)

    def test_run_refuses_rewritten_expected_effects_amount_free(self) -> None:
        proposal, binding = self._prepare_and_approve()
        tampered = self._rewrite_proposal(
            proposal,
            expected_effects=["forged_effect_without_money"],
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self._assert_canonical_seal_refusal(ctx)

    def test_run_refuses_rewritten_agent_amount_free(self) -> None:
        proposal, binding = self._prepare_and_approve()
        tampered = self._rewrite_proposal(
            proposal,
            agent={"identity": "onlywhen.forged-agent", "version": "9.9.9"},
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self._assert_canonical_seal_refusal(ctx)

    def test_run_refuses_rewritten_preconditions_amount_free(self) -> None:
        proposal, binding = self._prepare_and_approve()
        tampered = self._rewrite_proposal(
            proposal,
            preconditions=["forged_precondition_only"],
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self._assert_canonical_seal_refusal(ctx)

    def test_run_refuses_rewritten_idempotency_key_amount_free(self) -> None:
        proposal, binding = self._prepare_and_approve()
        tampered = self._rewrite_proposal(
            proposal, idempotency_key="idem-forged-other-r1"
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self._assert_canonical_seal_refusal(ctx)

    def test_run_refuses_rewritten_expires_at_unix_amount_free(self) -> None:
        proposal, binding = self._prepare_and_approve()
        # Keep expiry in the future so the clock gate is not what refuses.
        tampered = self._rewrite_proposal(
            proposal, expires_at_unix=proposal.expires_at_unix + 3600
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self._assert_canonical_seal_refusal(ctx)

    def test_resume_refuses_rewritten_money_amount_free(self) -> None:
        proposal, binding = self._prepare_approve_run_only()
        tampered = self._rewrite_proposal(
            proposal,
            canonical_arguments={"planned_annual_total_eur_after": "99.00"},
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self.assertIn("money", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_resume_refuses_rewritten_target_sha256_amount_free(self) -> None:
        proposal, binding = self._prepare_approve_run_only()
        tampered = self._rewrite_proposal(
            proposal,
            target_sha256="b" * 64,
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self.assertIn("target.sha256", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_resume_refuses_rewritten_target_path_amount_free(self) -> None:
        proposal, binding = self._prepare_approve_run_only()
        tampered = self._rewrite_proposal(
            proposal,
            target_path="other-budget.json",
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self.assertIn("target.path", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_resume_refuses_rewritten_operation_amount_free(self) -> None:
        proposal, binding = self._prepare_approve_run_only()
        tampered = self._rewrite_proposal(proposal, operation="read_snapshot")
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self.assertIn("operation", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_resume_refuses_combined_rewrites_amount_free(self) -> None:
        proposal, binding = self._prepare_approve_run_only()
        tampered = self._rewrite_proposal(
            proposal,
            operation="read_snapshot",
            target_path="other-budget.json",
            target_sha256="d" * 64,
            canonical_arguments={"limit_eur_after": "99.00"},
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, tampered, now_unix=NOW_UNIX + 10
            )
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_resume_refuses_forged_binding_matching_rewritten_proposal(self) -> None:
        proposal, binding = self._prepare_approve_run_only()
        tampered = self._rewrite_proposal(
            proposal,
            operation="read_snapshot",
            canonical_arguments={"limit_eur_after": "99.00"},
        )
        forged = self._forge_binding_for_proposal(binding, tampered)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, forged, tampered, now_unix=NOW_UNIX + 10
            )
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_run_and_resume_accept_identical_sealed_proposal(self) -> None:
        proposal, binding = self._prepare_and_approve()
        # Positive: same sealed proposal succeeds through run+promote.
        result = run_budget_patch_after_approval(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertTrue(result.promoted)
        live = load_budget_document_nofollow(self.ws, DEFAULT_LIVE_BUDGET_RELPATH)
        after = load_budget_document_nofollow(self.ws, DEFAULT_BUDGET_AFTER_RELPATH)
        self.assertTrue(budget_documents_financially_equal(live, after))
        # Audit identity: promote events record seal *file bytes* digest.
        state_dir = run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        true_seal_bytes = _sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH)
        started, completed = _find_promote_events_for_auth(
            state_dir,
            binding=binding,
            contract=load_contract(self.ws / DEFAULT_CONTRACT_RELPATH),
            approval_event_hash=str(latest_approval_event(state_dir).event_hash),
            verified_seal_bytes_sha256=true_seal_bytes,
        )
        self.assertIsNotNone(started)
        self.assertIsNotNone(completed)
        self.assertEqual(
            str(started.body.get("proposal_seal_sha256")).lower(),
            true_seal_bytes,
        )

    def _install_seal_swap_restore_race(self, mod):
        """After approval source_hash check, swap seal to forged then restore.

        Forged seal parses identically (assert still passes) but has a different
        bytes digest — the authorize-time TOCTOU the lease re-assert closes.
        """
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        original = seal_path.read_bytes()
        # Same JSON object, different serialization → different bytes digest.
        forged_doc = json.loads(original.decode("utf-8"))
        forged = (json.dumps(forged_doc, indent=4, sort_keys=False) + "\n").encode(
            "utf-8"
        )
        self.assertNotEqual(original, forged)
        self.assertEqual(
            json.loads(original.decode("utf-8")),
            json.loads(forged.decode("utf-8")),
        )
        true_digest = _sha256_file(seal_path)
        forged_digest = __import__("hashlib").sha256(forged).hexdigest()
        self.assertNotEqual(true_digest, forged_digest)

        real_require = mod._require_valid_approval
        real_read = mod._read_approval_bound_proposal_seal
        state = {"swapped_for_authorize": False, "restored": False}

        def require_then_swap(
            workspace, contract, *, now_unix, expected_confirm_channel
        ):
            out = real_require(
                workspace,
                contract,
                now_unix=now_unix,
                expected_confirm_channel=expected_confirm_channel,
            )
            # Only arm the authorize-time window (first call); lease recheck
            # must see the restored original.
            if not state["swapped_for_authorize"]:
                seal_path.write_bytes(forged)
                state["swapped_for_authorize"] = True
            return out

        def read_and_maybe_restore(workspace):
            out = real_read(workspace)
            if state["swapped_for_authorize"] and not state["restored"]:
                seal_path.write_bytes(original)
                state["restored"] = True
            return out

        return require_then_swap, read_and_maybe_restore, state, true_digest, forged_digest

    def test_run_refuses_seal_swap_restore_toctou(self) -> None:
        proposal, binding = self._prepare_and_approve()
        import runspecimen.onlywhen_approve as mod

        require_then_swap, read_and_restore, state, true_digest, forged_digest = (
            self._install_seal_swap_restore_race(mod)
        )
        with patch.object(mod, "_require_valid_approval", side_effect=require_then_swap):
            with patch.object(
                mod, "_read_approval_bound_proposal_seal", side_effect=read_and_restore
            ):
                with self.assertRaises(OnlyWhenApproveError) as ctx:
                    run_budget_patch_after_approval(
                        self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                    )
        self.assertTrue(state["swapped_for_authorize"])
        self.assertTrue(state["restored"])
        self.assertIn("seal", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        # True seal restored on disk; forged digest must not be durable.
        self.assertEqual(_sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH), true_digest)
        self.assertNotEqual(true_digest, forged_digest)

    def test_resume_refuses_seal_swap_restore_toctou(self) -> None:
        proposal, binding = self._prepare_approve_run_only()
        import runspecimen.onlywhen_approve as mod

        require_then_swap, read_and_restore, state, true_digest, forged_digest = (
            self._install_seal_swap_restore_race(mod)
        )
        with patch.object(mod, "_require_valid_approval", side_effect=require_then_swap):
            with patch.object(
                mod, "_read_approval_bound_proposal_seal", side_effect=read_and_restore
            ):
                with self.assertRaises(OnlyWhenApproveError) as ctx:
                    promote_authorized_budget_patch(
                        self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                    )
        self.assertTrue(state["swapped_for_authorize"])
        self.assertTrue(state["restored"])
        self.assertIn("seal", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        self.assertEqual(_sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH), true_digest)
        self.assertNotEqual(true_digest, forged_digest)


class OnlyWhenApprovePromoteSafetyTests(_OnlyWhenApproveWorkspace):
    def test_live_edited_between_approval_and_promote_refused(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        edited = self._unique_live_bytes()
        self.live_path.write_bytes(edited)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"live budget.*(no longer matches|changed)",
        )
        self.assertEqual(self.live_path.read_bytes(), edited)

    def test_tampered_applied_refused_live_intact(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        applied = self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH
        tampered = json.loads(applied.read_text(encoding="utf-8"))
        tampered["planned_annual_total_eur"] = "9999.00"
        applied.write_text(
            json.dumps(tampered, indent=2) + "\n", encoding="utf-8"
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"applied|postflight|financial|match",
        )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_crash_after_promote_started_before_rename_retry_refused(
        self,
    ) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        import runspecimen.onlywhen_approve as mod

        def _fail_rename(*_a, **_k):
            raise OSError("injected promote rename failure")

        with patch.object(mod.os, "rename", side_effect=_fail_rename):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                promote_authorized_budget_patch(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
        self.assertEqual(
            str(ctx.exception),
            "promote rename failed; refuse promote (live unchanged)",
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        state_dir = run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        events = (state_dir / "events.jsonl").read_text(encoding="utf-8")
        self.assertIn(PROMOTE_STARTED_EVENT, events)
        self.assertNotIn(f'"{PROMOTE_COMPLETED_EVENT}"', events)

        # Retry must refuse (never re-apply); live stays before.
        with self.assertRaises(OnlyWhenApproveError) as ctx2:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertRegex(
            str(ctx2.exception).lower(),
            r"promote_started|refuse re-apply|fresh human approval",
        )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_crash_after_rename_before_completed_recovers_without_mutation(
        self,
    ) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        import runspecimen.onlywhen_approve as mod

        real_append = EventLog.append

        def _crash_on_completed(self, event_type, body, **kwargs):
            if event_type == PROMOTE_COMPLETED_EVENT:
                raise OSError("injected crash before promote_completed")
            return real_append(self, event_type, body, **kwargs)

        with patch.object(EventLog, "append", _crash_on_completed):
            with self.assertRaises(OSError):
                promote_authorized_budget_patch(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
        # Mutation applied; started present; completed missing.
        after = load_budget_document_nofollow(
            self.ws, DEFAULT_BUDGET_AFTER_RELPATH
        )
        live = load_budget_document_nofollow(self.ws, DEFAULT_LIVE_BUDGET_RELPATH)
        self.assertTrue(budget_documents_financially_equal(live, after))
        after_bytes = self.live_path.read_bytes()
        state_dir = run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        events = (state_dir / "events.jsonl").read_text(encoding="utf-8")
        self.assertIn(PROMOTE_STARTED_EVENT, events)
        self.assertNotIn(f'"{PROMOTE_COMPLETED_EVENT}"', events)

        # Recovery: append completed only, no further mutation.
        result = promote_authorized_budget_patch(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(result.promoted)
        self.assertEqual(self.live_path.read_bytes(), after_bytes)
        events2 = (state_dir / "events.jsonl").read_text(encoding="utf-8")
        self.assertIn(PROMOTE_COMPLETED_EVENT, events2)

        # Revert then promote must still refuse (accurate diverge message).
        self.live_path.write_bytes(self.live_bytes)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 30
            )
        msg = str(ctx.exception).lower()
        self.assertRegex(
            msg,
            r"already completed|refuse replay",
        )
        self.assertIn("does not match recorded after-state", msg)
        self.assertNotIn("live unchanged", msg)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_parent_fsync_raise_after_rename_recovers_like_crash(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        import runspecimen.onlywhen_approve as mod

        renamed = {"done": False}
        real_rename = mod.os.rename
        real_fsync = mod.os.fsync

        def _rename(*args, **kwargs):
            result = real_rename(*args, **kwargs)
            renamed["done"] = True
            return result

        def _fsync(fd):
            if renamed["done"]:
                raise OSError("injected parent-directory fsync failure")
            return real_fsync(fd)

        with patch.object(mod.os, "rename", side_effect=_rename):
            with patch.object(mod.os, "fsync", side_effect=_fsync):
                with self.assertRaises(OnlyWhenApproveError) as ctx:
                    promote_authorized_budget_patch(
                        self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                    )
        self.assertEqual(
            str(ctx.exception),
            "promote parent-directory fsync failed; refuse promote",
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        after = load_budget_document_nofollow(
            self.ws, DEFAULT_BUDGET_AFTER_RELPATH
        )
        live = load_budget_document_nofollow(self.ws, DEFAULT_LIVE_BUDGET_RELPATH)
        self.assertTrue(budget_documents_financially_equal(live, after))
        after_bytes = self.live_path.read_bytes()

        result = promote_authorized_budget_patch(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(result.promoted)
        self.assertEqual(self.live_path.read_bytes(), after_bytes)

        self.live_path.write_bytes(self.live_bytes)
        with self.assertRaises(OnlyWhenApproveError):
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 30
            )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_completed_promote_resume_idempotent_when_live_matches_after(
        self,
    ) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        result = run_budget_patch_after_approval(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertTrue(result.promoted)
        after_bytes = self.live_path.read_bytes()
        # Resume with live already at after-state is an idempotent success.
        again = promote_authorized_budget_patch(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(again.promoted)
        self.assertEqual(self.live_path.read_bytes(), after_bytes)

    def test_crash_between_run_and_promote_can_resume(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        # Simulate crash: run completed, no postflight/promote yet.
        result = promote_authorized_budget_patch(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertTrue(result.promoted)
        live = load_budget_document_nofollow(self.ws, DEFAULT_LIVE_BUDGET_RELPATH)
        after = load_budget_document_nofollow(self.ws, DEFAULT_BUDGET_AFTER_RELPATH)
        self.assertTrue(budget_documents_financially_equal(live, after))

    def test_expired_approval_on_resume_refused_live_intact(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        state_dir = run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        approval = load_approval(state_dir)
        self.assertIsNotNone(approval)
        expires = int(approval["expires_at_unix"])
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=expires + 1
            )
        self.assertIn("expired", str(ctx.exception).lower())
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_promote_revert_promote_refused_consume_once(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        result = run_budget_patch_after_approval(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertTrue(result.promoted)
        state_dir = run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        self.assertTrue((state_dir / PROMOTE_RECEIPT_FILENAME).is_file())
        # Revert live to before-state; same approval must not promote again.
        self.live_path.write_bytes(self.live_bytes)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        msg = str(ctx.exception).lower()
        self.assertRegex(
            msg,
            r"already completed|refuse replay",
        )
        self.assertIn("does not match recorded after-state", msg)
        self.assertNotIn("live unchanged", msg)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_receipt_write_failure_after_completed_still_succeeds(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        import runspecimen.onlywhen_approve as mod

        with patch.object(
            mod,
            "_write_derived_promote_receipt",
            side_effect=OSError("injected receipt write failure"),
        ):
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                result = promote_authorized_budget_patch(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
        self.assertTrue(result.promoted)
        live = load_budget_document_nofollow(self.ws, DEFAULT_LIVE_BUDGET_RELPATH)
        after = load_budget_document_nofollow(self.ws, DEFAULT_BUDGET_AFTER_RELPATH)
        self.assertTrue(budget_documents_financially_equal(live, after))
        state_dir = run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        events = (state_dir / "events.jsonl").read_text(encoding="utf-8")
        self.assertIn(PROMOTE_COMPLETED_EVENT, events)
        self.assertFalse((state_dir / PROMOTE_RECEIPT_FILENAME).is_file())
        self.assertTrue(
            any(
                issubclass(w.category, RuntimeWarning)
                and "receipt" in str(w.message).lower()
                for w in caught
            )
        )

    def test_deleted_or_forged_receipt_has_no_effect(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        result = run_budget_patch_after_approval(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertTrue(result.promoted)
        state_dir = run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        receipt_path = state_dir / PROMOTE_RECEIPT_FILENAME
        self.assertTrue(receipt_path.is_file())

        # Deleted receipt + reverted live must still refuse (event log).
        receipt_path.unlink()
        self.live_path.write_bytes(self.live_bytes)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        msg = str(ctx.exception).lower()
        self.assertRegex(
            msg,
            r"already completed|refuse replay",
        )
        self.assertNotIn("live unchanged", msg)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

        # Forged receipt cannot clear the event-log block.
        receipt_path.write_text(
            json.dumps(
                {
                    "schema_kind": "onlywhen.budget_promote_receipt",
                    "proposal_id": "forged",
                    "run_id": DEFAULT_RUN_ID,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx2:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 30
            )
        msg2 = str(ctx2.exception).lower()
        self.assertRegex(
            msg2,
            r"already completed|refuse replay",
        )
        self.assertNotIn("live unchanged", msg2)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_orphan_receipt_ignored_and_revert_still_refused(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        state_dir = run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        planted = state_dir / PROMOTE_RECEIPT_FILENAME
        planted.write_text(
            json.dumps({"schema_kind": "forged", "run_id": DEFAULT_RUN_ID})
            + "\n",
            encoding="utf-8",
        )
        # Orphan receipt alone must be ignored (not a planted refusal).
        result = promote_authorized_budget_patch(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertTrue(result.promoted)
        events = (state_dir / "events.jsonl").read_text(encoding="utf-8")
        self.assertIn(PROMOTE_STARTED_EVENT, events)
        self.assertIn(PROMOTE_COMPLETED_EVENT, events)

        # After success: orphan/deleted receipt + revert still refused.
        planted.unlink(missing_ok=True)
        planted.write_text('{"orphan": true}\n', encoding="utf-8")
        self.live_path.write_bytes(self.live_bytes)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        msg = str(ctx.exception).lower()
        self.assertRegex(
            msg,
            r"already completed|refuse replay",
        )
        self.assertNotIn("live unchanged", msg)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)


class OnlyWhenApproveLegacyPromoteMatchTests(_OnlyWhenApproveWorkspace):
    def test_legacy_promote_with_identity_fields_must_bind(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        state_dir = run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        approval_rec = latest_approval_event(state_dir)
        self.assertIsNotNone(approval_rec)
        contract = load_contract(contract_path)
        # Wrong identity + matching run_id must not count as this authorization.
        EventLog.for_state_dir(state_dir).append(
            PROMOTE_LEGACY_EVENT,
            {
                "run_id": DEFAULT_RUN_ID,
                "campaign_id": DEFAULT_CAMPAIGN_ID,
                "approval_event_hash": "0" * 64,
                "proposal_id": "wrong-proposal",
                "proposal_revision": binding.proposal_revision,
                "contract_hash": binding.contract_hash,
            },
        )
        seal_bytes_sha256 = _sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH)
        started, completed = _find_promote_events_for_auth(
            state_dir,
            binding=binding,
            contract=contract,
            approval_event_hash=str(approval_rec.event_hash),
            verified_seal_bytes_sha256=seal_bytes_sha256,
        )
        self.assertIsNone(started)
        self.assertIsNone(completed)

    def test_legacy_promote_run_id_only_still_matches(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        state_dir = run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        approval_rec = latest_approval_event(state_dir)
        self.assertIsNotNone(approval_rec)
        contract = load_contract(contract_path)
        EventLog.for_state_dir(state_dir).append(
            PROMOTE_LEGACY_EVENT,
            {"run_id": DEFAULT_RUN_ID},
        )
        seal_bytes_sha256 = _sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH)
        started, completed = _find_promote_events_for_auth(
            state_dir,
            binding=binding,
            contract=contract,
            approval_event_hash=str(approval_rec.event_hash),
            verified_seal_bytes_sha256=seal_bytes_sha256,
        )
        self.assertIsNotNone(started)
        self.assertIsNotNone(completed)
        self.assertIs(started, completed)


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
            )
        self.assertIn("interactive TTY", str(ctx.exception))
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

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


class OnlyWhenApprovePathHardeningP3Tests(_OnlyWhenApproveWorkspace):
    """Fail-closed regressions for promote receipt / prepare / executor I/O."""

    def _load_reviewed_executor_module(self):
        """Import the reviewed executor source with cwd pinned to the workspace."""
        import importlib.util

        path = self.ws / "_reviewed_executor_under_test.py"
        path.write_text(_REVIEWED_EXECUTOR_SOURCE, encoding="utf-8")
        spec = importlib.util.spec_from_file_location(
            "reviewed_ow_executor_under_test", path
        )
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        prev = os.getcwd()
        os.chdir(self.ws)
        self.addCleanup(os.chdir, prev)
        spec.loader.exec_module(module)
        return module

    def test_promote_receipt_held_walk_refuses_where_path_open_writes(self) -> None:
        """Held walk closes intermediate symlink that path os.open would follow."""
        real_run = (
            self.ws
            / ".runspecimen"
            / "runs-real"
            / DEFAULT_CAMPAIGN_ID
            / DEFAULT_RUN_ID
        )
        real_run.mkdir(parents=True)
        (self.ws / ".runspecimen").mkdir(exist_ok=True)
        (self.ws / ".runspecimen" / "runs").symlink_to("runs-real")
        state_dir = (
            self.ws
            / ".runspecimen"
            / "runs"
            / DEFAULT_CAMPAIGN_ID
            / DEFAULT_RUN_ID
        )

        # Path open of the final directory only guards the last component, so an
        # intermediate ``runs`` symlink still yields a writable dir fd.
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        path_fd = os.open(str(state_dir), flags)
        try:
            atomic_write_bytes_via_dir_fd(path_fd, "path-open-canary", b"through\n")
        finally:
            os.close(path_fd)
        canary = real_run / "path-open-canary"
        self.assertTrue(canary.is_file())
        canary.unlink()

        with self.assertRaises(OnlyWhenApproveError) as ctx:
            _write_derived_promote_receipt(
                self.ws,
                state_dir,
                {
                    "proposal_id": "p",
                    "run_id": DEFAULT_RUN_ID,
                    "after_digest": "abc",
                },
            )
        self.assertEqual(
            str(ctx.exception),
            "promote receipt write refused (live unchanged)",
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertFalse((real_run / PROMOTE_RECEIPT_FILENAME).exists())

    def test_pinned_write_refuses_unsafe_destination_before_any_byte(self) -> None:
        """(b) Hardlinked prepare dest must refuse before dirfd write."""
        bindings = self.ws / "onlywhen" / "bindings"
        bindings.mkdir(parents=True)
        dest = self.ws / DEFAULT_LIVE_INPUT_RELPATH
        protected = self.ws / DEFAULT_BUDGET_BEFORE_RELPATH
        protected_bytes = protected.read_bytes()
        os.link(protected, dest)

        write_calls: list[tuple[int, str, bytes]] = []
        real_write = atomic_write_bytes_via_dir_fd

        def _spy(dir_fd: int, name: str, data: bytes, **kwargs):
            write_calls.append((dir_fd, name, data))
            return real_write(dir_fd, name, data, **kwargs)

        with patch(
            "runspecimen.onlywhen_approve.atomic_write_bytes_via_dir_fd",
            side_effect=_spy,
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                _atomic_write_pinned_bytes(
                    self.ws, DEFAULT_LIVE_INPUT_RELPATH, b'{"evil":true}\n'
                )
        # Hardlinks hit path-safety before the samefile alias message.
        self.assertEqual(
            str(ctx.exception),
            "prepare path safety refused (live unchanged)",
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertEqual(write_calls, [])
        self.assertEqual(protected.read_bytes(), protected_bytes)
        self.assertEqual(dest.read_bytes(), protected_bytes)

    def test_reviewed_executor_read_refuses_leaf_swap_between_lstat_and_open(
        self,
    ) -> None:
        """O_NOFOLLOW open closes TOCTOU after a successful nofollow lstat.

        Plants a regular leaf so early is_symlink-style checks would pass, then
        swaps it to a symlink only when the read helper opens the leaf — the
        gap the old planted-before-start test never covered.
        """
        proposal = self._proposal_for_live_budget()
        prepare_budget_approve_binding(self.ws, proposal, now_unix=NOW_UNIX)
        input_path = self.ws / DEFAULT_LIVE_INPUT_RELPATH
        self.assertTrue(input_path.is_file())
        self.assertFalse(input_path.is_symlink())
        good_bytes = input_path.read_bytes()

        external = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(external, ignore_errors=True))
        bait = external / "bait-budget.json"
        bait.write_bytes(
            b'{"currency":"EUR","planned_annual_total_eur":"999.00",'
            b'"categories":[]}\n'
        )

        exe = self._load_reviewed_executor_module()
        leaf_name = Path(exe.INPUT_RELPATH).name
        real_open = os.open
        swapped = {"done": False}

        def open_after_swap(path, flags, mode=0o777, *, dir_fd=None):
            name = path if isinstance(path, str) else os.fsdecode(path)
            # Swap only on the leaf open after nofollow lstat already succeeded.
            if (
                not swapped["done"]
                and name == leaf_name
                and dir_fd is not None
                and (flags & os.O_RDONLY) == os.O_RDONLY
                and (flags & os.O_CREAT) == 0
                and (flags & os.O_DIRECTORY) == 0
            ):
                swapped["done"] = True
                input_path.unlink()
                input_path.symlink_to(bait)
                self.assertTrue(input_path.is_symlink())
            if dir_fd is None:
                return real_open(path, flags, mode)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        with patch.object(exe.os, "open", side_effect=open_after_swap):
            with self.assertRaises(SystemExit) as ctx:
                exe._read_bytes_via_dirfd(exe.INPUT_RELPATH)
        self.assertIn("symlink", str(ctx.exception).lower())
        self.assertTrue(swapped["done"])
        self.assertTrue(input_path.is_symlink())
        # Bait must not have been consumed as a successful read result.
        self.assertNotEqual(bait.read_bytes(), good_bytes)

    def test_reviewed_executor_refuses_without_dir_fd_nofollow_support(self) -> None:
        """Executor startup fails closed when O_NOFOLLOW is unavailable."""
        exe = self._load_reviewed_executor_module()
        saved = os.O_NOFOLLOW
        try:
            delattr(os, "O_NOFOLLOW")
            with self.assertRaises(SystemExit) as ctx:
                exe._require_dir_fd_support()
            self.assertIn("o_nofollow", str(ctx.exception).lower())
            with self.assertRaises(SystemExit) as ctx_main:
                exe.main()
            self.assertIn("o_nofollow", str(ctx_main.exception).lower())
        finally:
            if not hasattr(os, "O_NOFOLLOW"):
                os.O_NOFOLLOW = saved  # type: ignore[attr-defined]

    def test_reviewed_executor_live_input_uses_loads_budget_json_gates(
        self,
    ) -> None:
        """Live-budget-input parse matches ``_loads_budget_json`` (not bare loads).

        Bare ``json.loads`` would accept signed-zero ``-0`` and duplicate keys;
        the reviewed executor must refuse both with amount-free SystemExit.
        """
        proposal = self._proposal_for_live_budget()
        prepare_budget_approve_binding(self.ws, proposal, now_unix=NOW_UNIX)
        input_path = self.ws / DEFAULT_LIVE_INPUT_RELPATH
        self.assertTrue(input_path.is_file())
        exe = self._load_reviewed_executor_module()

        # Signed zero: bare json.loads → 0; gated loader must refuse.
        signed = (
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
            "}\n"
        )
        input_path.write_text(signed, encoding="utf-8")
        with self.assertRaises(SystemExit) as ctx_z:
            exe.main()
        self.assertIn("parse failed", str(ctx_z.exception).lower())
        self.assertIsNone(ctx_z.exception.__cause__)
        self.assertIsNone(ctx_z.exception.__context__)
        self.assertNotIn("-0", str(ctx_z.exception))

        # Duplicate keys (same values): bare json.loads last-wins; gate refuses.
        dup = (
            "{\n"
            '  "schema": "onlywhen.budget.fixture.v1",\n'
            '  "currency": "EUR",\n'
            '  "planned_annual_total_eur": "1200.00",\n'
            '  "categories": [\n'
            "    {\n"
            '      "id": "subscriptions",\n'
            '      "label": "Subscriptions",\n'
            '      "limit_eur": "35.00"\n'
            "    }\n"
            "  ],\n"
            '  "notes": "dup-key-probe",\n'
            '  "notes": "dup-key-probe"\n'
            "}\n"
        )
        input_path.write_text(dup, encoding="utf-8")
        with self.assertRaises(SystemExit) as ctx_d:
            exe.main()
        self.assertIn("parse failed", str(ctx_d.exception).lower())
        self.assertIsNone(ctx_d.exception.__cause__)
        self.assertIsNone(ctx_d.exception.__context__)

        # Oversized JSON int: digit-limit before int(); amount-free refuse.
        huge = "1" * 5000
        huge_doc = (
            "{\n"
            '  "schema": "onlywhen.budget.fixture.v1",\n'
            '  "currency": "EUR",\n'
            '  "planned_annual_total_eur": "1200.00",\n'
            '  "categories": [\n'
            "    {\n"
            '      "id": "subscriptions",\n'
            '      "label": "Subscriptions",\n'
            f'      "limit_eur": {huge}\n'
            "    }\n"
            "  ],\n"
            '  "notes": "huge-int-probe"\n'
            "}\n"
        )
        input_path.write_text(huge_doc, encoding="utf-8")
        with self.assertRaises(SystemExit) as ctx_h:
            exe.main()
        self.assertIn("parse failed", str(ctx_h.exception).lower())
        blob = f"{ctx_h.exception!s}\n{ctx_h.exception!r}"
        self.assertNotIn(huge[:32], blob)
        self.assertIsNone(ctx_h.exception.__cause__)
        self.assertIsNone(ctx_h.exception.__context__)


class OnlyWhenApprovePy39TypeHintsTests(unittest.TestCase):
    """Every public approve callable/class must support ``get_type_hints`` on 3.9.

    Iterates ``onlywhen_approve.__all__`` so no public symbol can be omitted
    (QA ``bc-5b3fd5b3`` P3). Skips non-callable constants (paths, ints, strings).
    """

    def test_public_approve_apis_get_type_hints(self) -> None:
        import runspecimen.onlywhen_approve as approve_mod

        covered = 0
        for name in approve_mod.__all__:
            obj = getattr(approve_mod, name)
            if not (isinstance(obj, type) or callable(obj)):
                continue
            covered += 1
            with self.subTest(api=name):
                hints = typing.get_type_hints(obj)
                self.assertIsInstance(hints, dict)
        self.assertGreater(
            covered,
            0,
            msg="expected at least one callable/class in onlywhen_approve.__all__",
        )


class OnlyWhenApprovePublicIoWrapTests(_OnlyWhenApproveWorkspace):
    """Authorize/run/promote/prepare file-IO wraps must be fixed and path-free."""

    def _assert_fixed_io_refusal(self, ctx, message: str) -> None:
        self.assertEqual(str(ctx.exception), message)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertNotIn("/", str(ctx.exception))
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_authorize_load_contract_wrap_is_path_free(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("chmod 000 is not an effective refusal when running as root")
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        os.chmod(contract_path, 0o000)
        try:
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                run_budget_patch_after_approval(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
            message = str(ctx.exception)
            cause = ctx.exception.__cause__
            context = ctx.exception.__context__
        finally:
            os.chmod(contract_path, 0o644)
        self.assertEqual(
            message,
            "pinned contract unreadable or invalid; refuse execution "
            "(live unchanged)",
        )
        self.assertIsNone(cause)
        self.assertIsNone(context)
        self.assertNotIn("/", message)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_run_live_read_wrap_is_path_free(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("chmod 000 is not an effective refusal when running as root")
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        os.chmod(self.live_path, 0o000)
        try:
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                run_budget_patch_after_approval(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
            message = str(ctx.exception)
            cause = ctx.exception.__cause__
            context = ctx.exception.__context__
        finally:
            os.chmod(self.live_path, 0o644)
        self.assertEqual(
            message,
            "live budget unreadable; refuse execution (live unchanged)",
        )
        self.assertIsNone(cause)
        self.assertIsNone(context)
        self.assertNotIn("/", message)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_promote_live_read_wrap_is_path_free(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("chmod 000 is not an effective refusal when running as root")
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        from runspecimen.postflight import postflight

        postflight(
            contract_path=self.ws / DEFAULT_CONTRACT_RELPATH,
            workspace=self.ws,
        )
        os.chmod(self.live_path, 0o000)
        try:
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                promote_authorized_budget_patch(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
            message = str(ctx.exception)
            cause = ctx.exception.__cause__
            context = ctx.exception.__context__
        finally:
            os.chmod(self.live_path, 0o644)
        self.assertEqual(
            message,
            "live budget missing or unsafe at promote; refuse promote "
            "(live unchanged)",
        )
        self.assertIsNone(cause)
        self.assertIsNone(context)
        self.assertNotIn("/", message)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_prepare_load_contract_wrap_is_path_free(self) -> None:
        proposal = self._proposal_for_live_budget()
        import runspecimen.onlywhen_approve as mod

        with patch.object(
            mod, "load_contract", side_effect=OSError("permission denied /abs/path")
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                prepare_budget_approve_binding(
                    self.ws, proposal, now_unix=NOW_UNIX
                )
        self._assert_fixed_io_refusal(
            ctx,
            "pinned contract unreadable or invalid; refuse prepare (live unchanged)",
        )

    def test_prepare_load_contract_wrap_refuses_contract_error(self) -> None:
        proposal = self._proposal_for_live_budget()
        import runspecimen.onlywhen_approve as mod

        with patch.object(
            mod,
            "load_contract",
            side_effect=ContractError("invalid contract JSON: /abs/path"),
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                prepare_budget_approve_binding(
                    self.ws, proposal, now_unix=NOW_UNIX
                )
        self._assert_fixed_io_refusal(
            ctx,
            "pinned contract unreadable or invalid; refuse prepare (live unchanged)",
        )

    def test_prepare_live_path_safety_wrap_is_path_free(self) -> None:
        proposal = self._proposal_for_live_budget()
        import runspecimen.onlywhen_approve as mod
        from runspecimen.onlywhen_snapshots import OnlyWhenSnapshotError

        with patch.object(
            mod,
            "assert_proposal_target_path_safe",
            side_effect=OnlyWhenSnapshotError(
                f"refusing hardlinked source: {self.live_path}"
            ),
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                prepare_budget_approve_binding(
                    self.ws, proposal, now_unix=NOW_UNIX
                )
        self._assert_fixed_io_refusal(
            ctx,
            "live budget path safety refused; refuse prepare (live unchanged)",
        )

    def test_prepare_live_read_wrap_is_path_free(self) -> None:
        proposal = self._proposal_for_live_budget()
        import runspecimen.onlywhen_approve as mod
        from runspecimen.onlywhen_snapshots import OnlyWhenSnapshotError

        with patch.object(
            mod,
            "read_workspace_relpath_bytes",
            side_effect=OnlyWhenSnapshotError(
                f"nofollow read refused (fail closed): {self.live_path}"
            ),
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                prepare_budget_approve_binding(
                    self.ws, proposal, now_unix=NOW_UNIX
                )
        self._assert_fixed_io_refusal(
            ctx,
            "live budget unreadable; refuse prepare (live unchanged)",
        )

    def test_prepare_write_destination_path_safety_wrap_is_path_free(self) -> None:
        import runspecimen.onlywhen_approve as mod
        from runspecimen.onlywhen_snapshots import OnlyWhenSnapshotError

        (self.ws / "onlywhen" / "bindings").mkdir(parents=True, exist_ok=True)
        with patch.object(
            mod,
            "assert_proposal_target_path_safe",
            side_effect=OnlyWhenSnapshotError(
                f"refusing hardlinked source: {self.ws / DEFAULT_LIVE_INPUT_RELPATH}"
            ),
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                _atomic_write_pinned_bytes(
                    self.ws, DEFAULT_LIVE_INPUT_RELPATH, b'{"x":1}\n'
                )
        self._assert_fixed_io_refusal(
            ctx,
            "prepare path safety refused (live unchanged)",
        )

    def test_prepare_write_destination_alias_wrap_is_path_free(self) -> None:
        """samefile alias refusal after path_safe allows the leaf."""
        import runspecimen.onlywhen_approve as mod

        (self.ws / "onlywhen" / "bindings").mkdir(parents=True, exist_ok=True)
        dest = self.ws / DEFAULT_LIVE_INPUT_RELPATH
        protected = self.ws / DEFAULT_BUDGET_BEFORE_RELPATH
        protected_bytes = protected.read_bytes()
        os.link(protected, dest)

        with patch.object(
            mod,
            "assert_proposal_target_path_safe",
            return_value=dest,
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                mod._assert_prepare_write_destination_safe(
                    self.ws, DEFAULT_LIVE_INPUT_RELPATH
                )
        self._assert_fixed_io_refusal(
            ctx,
            "prepare write destination aliases a protected fixture "
            "(live unchanged)",
        )
        self.assertEqual(protected.read_bytes(), protected_bytes)

    def test_pinned_prepare_write_oserror_wrap_is_path_free(self) -> None:
        import runspecimen.onlywhen_approve as mod
        from runspecimen.errors import PathEscapeError

        (self.ws / "onlywhen" / "bindings").mkdir(parents=True, exist_ok=True)
        with patch.object(
            mod,
            "atomic_write_bytes_via_dir_fd",
            side_effect=OSError("EACCES /abs/protected"),
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                _atomic_write_pinned_bytes(
                    self.ws, DEFAULT_LIVE_INPUT_RELPATH, b'{"x":1}\n'
                )
        self._assert_fixed_io_refusal(
            ctx,
            "pinned prepare write refused (live unchanged)",
        )
        with patch.object(
            mod,
            "atomic_write_bytes_via_dir_fd",
            side_effect=PathEscapeError("escaped /abs"),
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx2:
                _atomic_write_pinned_bytes(
                    self.ws, DEFAULT_LIVE_INPUT_RELPATH, b'{"x":1}\n'
                )
        self._assert_fixed_io_refusal(
            ctx2,
            "pinned prepare write refused (live unchanged)",
        )

    def test_pinned_prepare_write_path_refused_wrap_is_path_free(self) -> None:
        import runspecimen.onlywhen_approve as mod
        from runspecimen.onlywhen_snapshots import OnlyWhenSnapshotError

        (self.ws / "onlywhen" / "bindings").mkdir(parents=True, exist_ok=True)
        with patch.object(
            mod._snaps,
            "_held_dir_walk",
            side_effect=OnlyWhenSnapshotError("refusing symlink directory: /abs"),
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                _atomic_write_pinned_bytes(
                    self.ws, DEFAULT_LIVE_INPUT_RELPATH, b'{"x":1}\n'
                )
        self._assert_fixed_io_refusal(
            ctx,
            "pinned prepare write path refused (live unchanged)",
        )

    def test_capture_live_input_read_wrap_is_path_free(self) -> None:
        import runspecimen.onlywhen_approve as mod
        from runspecimen.onlywhen_snapshots import OnlyWhenSnapshotError

        dest = self.ws / DEFAULT_LIVE_INPUT_RELPATH
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b'{"captured":true}\n')
        with patch.object(
            mod,
            "read_workspace_relpath_bytes",
            side_effect=OnlyWhenSnapshotError(
                f"nofollow read refused (fail closed): {dest}"
            ),
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                mod._capture_live_input_copy(
                    self.ws, b'{"captured":true}\n', byte_limit=1_000_000
                )
        self._assert_fixed_io_refusal(
            ctx,
            "live-budget input capture path refused (live unchanged)",
        )

    def test_promote_temp_create_wrap_is_path_free(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        import runspecimen.onlywhen_approve as mod
        from runspecimen.onlywhen_snapshots import OnlyWhenSnapshotError

        real_create = mod._snaps._create_leaf_exclusive

        def _create(parent_fd, name, *, path_label):
            if name == mod._PROMOTE_TEMP_LEAF:
                raise OnlyWhenSnapshotError(
                    f"cannot create snapshot destination: {path_label}"
                )
            return real_create(parent_fd, name, path_label=path_label)

        with patch.object(mod._snaps, "_create_leaf_exclusive", side_effect=_create):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                promote_authorized_budget_patch(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
        self._assert_fixed_io_refusal(
            ctx,
            "cannot create promote temp leaf; refuse promote (live unchanged)",
        )

    def test_promote_parent_fsync_wrap_is_path_free(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        import runspecimen.onlywhen_approve as mod

        real_fsync = mod.os.fsync
        fail_next = {"armed": False}

        def _fsync(fd):
            if fail_next["armed"]:
                raise OSError(f"EIO on fd={fd} path=/abs/live")
            return real_fsync(fd)

        real_rename = mod.os.rename

        def _rename(*args, **kwargs):
            fail_next["armed"] = True
            return real_rename(*args, **kwargs)

        with patch.object(mod.os, "fsync", side_effect=_fsync):
            with patch.object(mod.os, "rename", side_effect=_rename):
                with self.assertRaises(OnlyWhenApproveError) as ctx:
                    promote_authorized_budget_patch(
                        self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                    )
        # fsync fails after rename; assert fixed path-free message only.
        self.assertEqual(
            str(ctx.exception),
            "promote parent-directory fsync failed; refuse promote",
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertNotIn("/", str(ctx.exception))
        self._assert_amount_free_exception(ctx.exception)

    def test_applied_output_read_wrap_is_path_free(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        import runspecimen.onlywhen_approve as mod
        from runspecimen.onlywhen_snapshots import OnlyWhenSnapshotError

        real_open = mod._snaps._open_leaf_readonly

        def _open_applied_only(parent_fd, name, *, path_label):
            if name == mod._APPLIED_OUTPUT_LEAF:
                raise OnlyWhenSnapshotError(
                    f"refusing hardlinked source: {path_label}"
                )
            return real_open(parent_fd, name, path_label=path_label)

        with patch.object(
            mod._snaps, "_open_leaf_readonly", side_effect=_open_applied_only
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                promote_authorized_budget_patch(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
        self._assert_fixed_io_refusal(
            ctx,
            "applied output unreadable; refuse promote (live unchanged)",
        )

    def test_prepare_policy_evaluation_wrap_is_path_free(self) -> None:
        proposal = self._proposal_for_live_budget()
        import runspecimen.onlywhen_approve as mod
        from runspecimen.onlywhen_policy import OnlyWhenPolicyError

        with patch.object(
            mod,
            "evaluate_operation",
            side_effect=OnlyWhenPolicyError(
                "policy denied resource /abs/budget.json amount=12.34"
            ),
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                prepare_budget_approve_binding(
                    self.ws, proposal, now_unix=NOW_UNIX
                )
        self._assert_fixed_io_refusal(
            ctx,
            "policy evaluation failed; refuse prepare (live unchanged)",
        )


class OnlyWhenApproveBudgetParseAmountFreeTests(_OnlyWhenApproveWorkspace):
    """Budget-parse wraps must not re-echo Decimal money (P2 / #134)."""

    SUBCENT_MARKER = "1205.001"

    def test_prepare_refuses_subcent_before_amount_free(self) -> None:
        self._write_subcent_budget_fixture(
            DEFAULT_BUDGET_BEFORE_RELPATH, self.SUBCENT_MARKER
        )
        proposal = self._proposal_for_live_budget()
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(
                self.ws, proposal, now_unix=NOW_UNIX
            )
        self.assertIn("validation at prepare", str(ctx.exception).lower())
        self._assert_no_input_digit_runs(ctx.exception, self.SUBCENT_MARKER)
        self._assert_amount_free_exception(ctx.exception)

    def test_validate_applied_refuses_subcent_after_amount_free(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._write_subcent_budget_fixture(
            DEFAULT_BUDGET_AFTER_RELPATH, self.SUBCENT_MARKER
        )
        applied = (self.ws / DEFAULT_BUDGET_AFTER_RELPATH).read_bytes()
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            _validate_applied_bytes(
                applied, workspace=self.ws, binding=binding, byte_limit=1_000_000
            )
        self.assertIn("applied output failed validation", str(ctx.exception).lower())
        self._assert_no_input_digit_runs(ctx.exception, self.SUBCENT_MARKER)
        self._assert_amount_free_exception(ctx.exception)

    def test_promote_refuses_subcent_after_amount_free(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        self._write_subcent_budget_fixture(
            DEFAULT_BUDGET_AFTER_RELPATH, self.SUBCENT_MARKER
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertIn("validation at promote", str(ctx.exception).lower())
        self._assert_no_input_digit_runs(ctx.exception, self.SUBCENT_MARKER)
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_finalize_refuses_subcent_after_amount_free(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        run_budget_patch_after_approval(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self._write_subcent_budget_fixture(
            DEFAULT_BUDGET_AFTER_RELPATH, self.SUBCENT_MARKER
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            _finalize_promoted_result(
                parsed=proposal,
                binding=binding,
                workspace=self.ws,
                byte_limit=1_000_000,
                preflight_ok=True,
                run_ok=True,
            )
        self.assertIn("validation after promote", str(ctx.exception).lower())
        self._assert_no_input_digit_runs(ctx.exception, self.SUBCENT_MARKER)
        self._assert_amount_free_exception(ctx.exception)

    def test_run_refuses_subcent_after_amount_free(self) -> None:
        """End-to-end: sub-cent after fixture must not leak via run/promote wrap."""
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        self._write_subcent_budget_fixture(
            DEFAULT_BUDGET_AFTER_RELPATH, self.SUBCENT_MARKER
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self._assert_no_input_digit_runs(ctx.exception, self.SUBCENT_MARKER)
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_postflight_refusal_is_amount_free(self) -> None:
        """Rewritten applied annual total must not leak via postflight wrap."""
        marker = "9999.99"
        expected = "1205.00"
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        applied_path = self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH
        doc = json.loads(applied_path.read_text(encoding="utf-8"))
        doc["planned_annual_total_eur"] = marker
        applied_path.write_text(
            json.dumps(doc, indent=2) + "\n", encoding="utf-8"
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertEqual(str(ctx.exception), "contract postflight refused")
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self._assert_no_input_digit_runs(ctx.exception, marker, expected)
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_lease_wrap_refusal_is_amount_free(self) -> None:
        """LeaseError text must not leak via promote wrap (digit-run regression)."""
        marker = "9999.99"
        expected = "1205.00"
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        import runspecimen.onlywhen_approve as mod

        def _boom(*_a, **_k):
            raise LeaseError(
                f"workspace execution lease unavailable "
                f"(held by pid=4242 holder={marker!r} expected={expected!r})"
            )

        with patch.object(mod, "hold_workspace_lease", side_effect=_boom):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                promote_authorized_budget_patch(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
        self.assertEqual(
            str(ctx.exception),
            "workspace promote lease unavailable; refuse promote (live unchanged)",
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self._assert_no_input_digit_runs(ctx.exception, marker, expected)
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_preflight_wrap_refusal_is_amount_free(self) -> None:
        """PreflightError text must not leak via run wrap (digit-run regression)."""
        marker = "9999.99"
        expected = "1205.00"
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        import runspecimen.onlywhen_approve as mod

        def _boom(*_a, **_k):
            raise PreflightError(
                f"json_equals budget.json:planned_annual_total_eur: "
                f"expected {expected!r}, got {marker!r}"
            )

        with patch.object(mod, "preflight", side_effect=_boom):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                run_budget_patch_after_approval(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
        self.assertEqual(
            str(ctx.exception),
            "contract preflight or run refused; refuse execution (live unchanged)",
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self._assert_no_input_digit_runs(ctx.exception, marker, expected)
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_held_lease_public_path_refusal_is_amount_free(self) -> None:
        """Real held-lease conflict on promote (public path) uses fixed message.

        Finish contract postflight first so resume reaches ``_promote_under_lease``
        (postflight itself also takes the workspace lease).
        """
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        from runspecimen.postflight import postflight

        postflight(
            contract_path=self.ws / DEFAULT_CONTRACT_RELPATH,
            workspace=self.ws,
        )
        holder = "qa-held-lease-9999.99"
        with hold_workspace_lease(self.ws, holder=holder):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                promote_authorized_budget_patch(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
        self.assertEqual(
            str(ctx.exception),
            "workspace promote lease unavailable; refuse promote (live unchanged)",
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        # Holder string embeds digit runs; fixed wrap must not echo LeaseError.
        self._assert_no_input_digit_runs(ctx.exception, holder, "9999.99")
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_held_lease_preflight_public_path_refusal_is_amount_free(self) -> None:
        """Held lease during run hits preflight wrap with a fixed amount-free message."""
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        with hold_workspace_lease(self.ws, holder="qa-preflight-lease-9999"):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                run_budget_patch_after_approval(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
        self.assertEqual(
            str(ctx.exception),
            "contract preflight or run refused; refuse execution (live unchanged)",
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self._assert_no_input_digit_runs(ctx.exception, "qa-preflight-lease-9999")
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)


class OnlyWhenApproveBudgetJsonGateTests(_OnlyWhenApproveWorkspace):
    """Approve paths must use ``_loads_budget_json`` (#133 digit/-0/dup gates)."""

    HUGE_INT = "1" * 5000

    def _budget_shell_with_limit_token(self, limit_token: str) -> str:
        """Budget JSON text with a raw JSON number token as limit_eur."""
        return (
            "{\n"
            '  "schema": "onlywhen.budget.fixture.v1",\n'
            '  "currency": "EUR",\n'
            '  "planned_annual_total_eur": "1200.00",\n'
            '  "categories": [\n'
            "    {\n"
            '      "id": "subscriptions",\n'
            '      "label": "Subscriptions",\n'
            f'      "limit_eur": {limit_token}\n'
            "    }\n"
            "  ],\n"
            '  "notes": "json-gate-probe"\n'
            "}\n"
        )

    def _budget_shell_with_duplicate_notes(self) -> str:
        """Duplicate keys with same values — bare ``json.loads`` would accept."""
        return (
            "{\n"
            '  "schema": "onlywhen.budget.fixture.v1",\n'
            '  "currency": "EUR",\n'
            '  "planned_annual_total_eur": "1200.00",\n'
            '  "categories": [\n'
            "    {\n"
            '      "id": "subscriptions",\n'
            '      "label": "Subscriptions",\n'
            '      "limit_eur": "35.00"\n'
            "    }\n"
            "  ],\n"
            '  "notes": "dup-key-probe",\n'
            '  "notes": "dup-key-probe"\n'
            "}\n"
        )

    def _assert_approve_json_gate_refused(self, exc: BaseException) -> None:
        self.assertIsInstance(exc, OnlyWhenApproveError)
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        blob = f"{exc!s}\n{exc!r}"
        self.assertNotIn(self.HUGE_INT[:32], blob)
        self.assertNotIn("Exceeds the limit", blob)

    def test_helper_refuses_5000_digit_int_signed_zero_and_duplicate_keys(
        self,
    ) -> None:
        """Direct shared helper: fails on bare json.loads tip; passes on head."""
        from runspecimen.onlywhen_budget import OnlyWhenBudgetError as BudgetErr

        huge = self._budget_shell_with_limit_token(self.HUGE_INT).encode("utf-8")
        with self.assertRaises(BudgetErr) as ctx_h:
            _budget_document_from_utf8_bytes(huge)
        self.assertRegex(
            str(ctx_h.exception).lower(), r"json integer|conversion limits|parse"
        )
        self.assertNotIn(self.HUGE_INT[:32], str(ctx_h.exception))

        signed = self._budget_shell_with_limit_token("-0").encode("utf-8")
        with self.assertRaises(BudgetErr) as ctx_z:
            _budget_document_from_utf8_bytes(signed)
        self.assertIn("signed zero", str(ctx_z.exception).lower())

        dup = self._budget_shell_with_duplicate_notes().encode("utf-8")
        with self.assertRaises(BudgetErr) as ctx_d:
            _budget_document_from_utf8_bytes(dup)
        self.assertIn("duplicate", str(ctx_d.exception).lower())
        # a9e25888 bare json.loads + parse_budget_document would accept this.

    def test_prepare_refuses_5000_digit_json_int(self) -> None:
        self.live_path.write_text(
            self._budget_shell_with_limit_token(self.HUGE_INT), encoding="utf-8"
        )
        self.live_bytes = self.live_path.read_bytes()
        proposal = self._proposal_for_live_budget()
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(
                self.ws, proposal, now_unix=NOW_UNIX
            )
        self.assertIn("validation at prepare", str(ctx.exception).lower())
        self._assert_approve_json_gate_refused(ctx.exception)

    def test_prepare_refuses_signed_zero_json_number(self) -> None:
        self.live_path.write_text(
            self._budget_shell_with_limit_token("-0"), encoding="utf-8"
        )
        self.live_bytes = self.live_path.read_bytes()
        proposal = self._proposal_for_live_budget()
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(
                self.ws, proposal, now_unix=NOW_UNIX
            )
        self.assertIn("validation at prepare", str(ctx.exception).lower())
        self._assert_approve_json_gate_refused(ctx.exception)

    def test_prepare_refuses_duplicate_json_keys(self) -> None:
        self.live_path.write_text(
            self._budget_shell_with_duplicate_notes(), encoding="utf-8"
        )
        self.live_bytes = self.live_path.read_bytes()
        proposal = self._proposal_for_live_budget()
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(
                self.ws, proposal, now_unix=NOW_UNIX
            )
        self.assertIn("validation at prepare", str(ctx.exception).lower())
        self._assert_approve_json_gate_refused(ctx.exception)

    def test_validate_applied_refuses_5000_digit_json_int(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        applied = self._budget_shell_with_limit_token(self.HUGE_INT).encode(
            "utf-8"
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            _validate_applied_bytes(
                applied, workspace=self.ws, binding=binding, byte_limit=1_000_000
            )
        self.assertIn("applied output failed validation", str(ctx.exception).lower())
        self._assert_approve_json_gate_refused(ctx.exception)

    def test_promote_refuses_signed_zero_on_live(self) -> None:
        """Live parse under lease uses ``_loads_budget_json`` (before digest check)."""
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        # Corrupt live after run: parse runs before digest compare under lease.
        self.live_path.write_text(
            self._budget_shell_with_limit_token("-0"), encoding="utf-8"
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertIn("validation at promote", str(ctx.exception).lower())
        self._assert_approve_json_gate_refused(ctx.exception)

    def test_promote_refuses_duplicate_keys_on_live(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        self.live_path.write_text(
            self._budget_shell_with_duplicate_notes(), encoding="utf-8"
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertIn("validation at promote", str(ctx.exception).lower())
        self._assert_approve_json_gate_refused(ctx.exception)

    def test_promote_refuses_5000_digit_json_int_on_live(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        self.live_path.write_text(
            self._budget_shell_with_limit_token(self.HUGE_INT), encoding="utf-8"
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertIn("validation at promote", str(ctx.exception).lower())
        self._assert_approve_json_gate_refused(ctx.exception)



class OnlyWhenApproveFinalMainQaTests(_OnlyWhenApproveWorkspace):
    """Regressions for Codex Astra final-main QA on approve (DO-NOT-SHIP)."""

    def test_p2_1_promote_requires_engine_certificate_verification(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        # Postflight so phase is postflighted and applied digest is certified.
        postflight(
            contract_path=self.ws / DEFAULT_CONTRACT_RELPATH,
            workspace=self.ws,
        )
        with patch.object(
            approve_mod,
            "verify_run_receipt",
            side_effect=CertificateError("planted certificate"),
        ):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                promote_authorized_budget_patch(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 10
                )
        self.assertIn("certificate engine verification", str(ctx.exception).lower())
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_p2_3_under_lease_expiry_rereads_clock(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        postflight(
            contract_path=self.ws / DEFAULT_CONTRACT_RELPATH,
            workspace=self.ws,
        )
        # Entry clock still valid; under-lease clock past approval TTL.
        self._lease_clock = NOW_UNIX + 10_000
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertRegex(str(ctx.exception).lower(), r"expir|stale")
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_p2_5_prepare_target_path_error_is_path_free(self) -> None:
        proposal = self._rewrite_proposal(
            self._proposal_for_live_budget(),
            target_path="other-budget.json",
            target_sha256="a" * 64,
        )
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(self.ws, proposal, now_unix=NOW_UNIX)
        msg = str(ctx.exception)
        self.assertIn("pinned for first-pack", msg.lower())
        self.assertNotIn("other-budget.json", msg)
        self.assertNotIn(DEFAULT_LIVE_BUDGET_RELPATH, msg)
        self._assert_amount_free_exception(ctx.exception)

    def test_p3_1_typed_proposal_bool_revision_refused(self) -> None:
        proposal = self._proposal_for_live_budget()
        forged = replace(proposal, revision=True)  # type: ignore[arg-type]
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(self.ws, forged, now_unix=NOW_UNIX)
        self.assertIn("invalid proposal", str(ctx.exception).lower())

    def test_p3_1_typed_proposal_unsupported_schema_version_refused(self) -> None:
        proposal = self._proposal_for_live_budget()
        forged = replace(proposal, schema_version=99)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(self.ws, forged, now_unix=NOW_UNIX)
        self.assertIn("invalid proposal", str(ctx.exception).lower())

    def test_p3_2_seal_reader_rejects_unknown_fields(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        doc = json.loads(seal_path.read_text(encoding="utf-8"))
        doc["extra_field"] = "nope"
        seal_path.write_text(json.dumps(doc), encoding="utf-8")
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertIn("unknown fields", str(ctx.exception).lower())

    def test_p3_3_prepare_expires_at_exact_boundary(self) -> None:
        proposal = self._proposal_for_live_budget()
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(
                self.ws, proposal, now_unix=proposal.expires_at_unix
            )
        self.assertIn("expired", str(ctx.exception).lower())

    def test_p3_4_intenum_clock_refused(self) -> None:
        import enum

        class Clock(enum.IntEnum):
            NOW = NOW_UNIX

        proposal = self._proposal_for_live_budget()
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(
                self.ws, proposal, now_unix=Clock.NOW
            )
        self.assertIn("json integer", str(ctx.exception).lower())

    def test_p3_6_malformed_approval_raises_typed_error(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self._approve_run_stop_before_promote(binding, proposal)
        state_dir = run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        (state_dir / "approval.json").write_text("[1,2,3]\n", encoding="utf-8")
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertIsInstance(ctx.exception, OnlyWhenApproveError)
        self.assertNotIn("AttributeError", type(ctx.exception).__name__)

    def test_p3_6_unexpected_phase_does_not_echo_value(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        state_dir = run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)
        state_path = state_dir / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["phase"] = "weird-phase-token-xyz"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 10
            )
        msg = str(ctx.exception)
        self.assertIn("completed or postflighted", msg.lower())
        self.assertNotIn("weird-phase-token-xyz", msg)

    def test_p3_9_prepare_refuses_lowercase_eur(self) -> None:
        doc = json.loads(self.live_path.read_text(encoding="utf-8"))
        doc["currency"] = "eur"
        self.live_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        proposal = self._proposal_for_live_budget()
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(self.ws, proposal, now_unix=NOW_UNIX)
        self.assertIn("currency must be eur", str(ctx.exception).lower())

    def test_p3_11_executor_close_releases_fd_before_close(self) -> None:
        # Mirror atomic.py: ownership cleared before os.close so a raising
        # close cannot be retried (double-close).
        src = _REVIEWED_EXECUTOR_SOURCE
        self.assertIn("close_fd = fd", src)
        self.assertIn("fd = -1", src)
        # close_fd assignment must precede os.close(close_fd) in the write path.
        write_idx = src.index("os.fsync(fd)")
        snippet = src[write_idx : write_idx + 400]
        self.assertLess(snippet.index("close_fd = fd"), snippet.index("os.close(close_fd)"))



if __name__ == "__main__":
    unittest.main()
