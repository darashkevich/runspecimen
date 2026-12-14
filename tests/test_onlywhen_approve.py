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
  ``promote_completed`` only; revert-replay refused; deleted/forged/orphan
  receipts never authorize; expired approval on resume refused.
"""

from __future__ import annotations

import dataclasses
import io
import json
import shutil
import sys
import tempfile
import unittest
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
    APPROVAL_CONTRACT_HASH_MISMATCH,
    APPROVAL_EVENT_MISMATCH,
    APPROVAL_EXPIRED,
    APPROVAL_RUN_IDENTITY_MISMATCH,
    APPROVAL_SOURCE_HASH_MISMATCH,
    CONFIRM_PHRASE,
    PLANTED_OR_EDITED_APPROVAL,
    approve_contract,
    latest_approval_event,
    load_approval,
)
from runspecimen.contract import load_contract  # noqa: E402
from runspecimen.coverage_status import (  # noqa: E402
    DOCKER_PROOFS_OUTSTANDING_DETAIL,
    MODE_PROTECTED,
    STATUS_UNSUPPORTED,
    evaluate_coverage_status,
)
from runspecimen.dashboard import dashboard_document, make_handler  # noqa: E402
from runspecimen.errors import ApprovalError  # noqa: E402
from runspecimen.events import EventLog  # noqa: E402
from runspecimen.onlywhen_activity import (  # noqa: E402
    ACTIVITY_STATE_EXECUTED,
    derive_budget_activity_state,
)
from runspecimen.onlywhen_approve import (  # noqa: E402
    DEFAULT_APPLIED_DIGEST_RELPATH,
    DEFAULT_APPLIED_OUTPUT_RELPATH,
    DEFAULT_CAMPAIGN_ID,
    DEFAULT_CONTRACT_RELPATH,
    DEFAULT_LIVE_BUDGET_RELPATH,
    DEFAULT_LIVE_INPUT_RELPATH,
    DEFAULT_RUN_ID,
    ENGINE_APPROVAL_REFUSE_REASONS,
    EXECUTOR_IDENTITY,
    HUMAN_APPROVE_STEPS,
    OnlyWhenApproveError,
    PINNED_AUTH_POLICY_REVISION,
    PINNED_AUTH_RESOURCE_IDS,
    PROMOTE_COMPLETED_EVENT,
    PROMOTE_LEGACY_EVENT,
    PROMOTE_RECEIPT_FILENAME,
    PROMOTE_STARTED_EVENT,
    format_tty_approve_command,
    lookup_promote_events_for_binding,
    prepare_budget_approve_binding,
    promote_authorized_budget_patch,
    run_budget_patch_after_approval,
)
import runspecimen.onlywhen_approve as onlywhen_approve_mod  # noqa: E402
from runspecimen.preflight import preflight  # noqa: E402
from runspecimen.run import run_contract  # noqa: E402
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

    def _proposal_for_live_budget(self, *, live_path: Path | None = None):
        path = live_path or self.live_path
        digest = _sha256_file(path)
        raw = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw["target"] = {
            "path": DEFAULT_LIVE_BUDGET_RELPATH,
            "sha256": digest,
        }
        return parse_proposal(raw)

    def _unique_live_bytes(self) -> bytes:
        """Financially equal to before, with a unique notes marker."""
        doc = json.loads(self.live_bytes.decode("utf-8"))
        doc["notes"] = "UNIQUE_MARKER_OW_M1_07_DO_NOT_LOSE"
        return (json.dumps(doc, indent=2) + "\n").encode("utf-8")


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

    def test_prepare_refuses_at_expiry_equality(self) -> None:
        """P2: expired at equality (now_unix == expires_at_unix)."""
        proposal = self._proposal_for_live_budget()
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            prepare_budget_approve_binding(
                self.ws, proposal, now_unix=proposal.expires_at_unix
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


class OnlyWhenApprovePromoteSafetyTests(_OnlyWhenApproveWorkspace):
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
        self.assertIn("promote rename failed", str(ctx.exception).lower())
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

        # Revert then promote must still refuse.
        self.live_path.write_bytes(self.live_bytes)
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 30
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"already completed|refuse replay",
        )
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
        self.assertIn("fsync", str(ctx.exception).lower())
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

    def test_double_promote_refused(self) -> None:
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
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"already completed|double promote|refuse replay",
        )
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
        self.assertRegex(
            str(ctx.exception).lower(),
            r"already completed|refuse replay",
        )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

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
        self.assertRegex(
            str(ctx.exception).lower(),
            r"already completed|refuse replay",
        )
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
        self.assertRegex(
            str(ctx2.exception).lower(),
            r"already completed|refuse replay",
        )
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
        self.assertRegex(
            str(ctx.exception).lower(),
            r"already completed|refuse replay",
        )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)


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


class OnlyWhenApproveAuthMatchHardeningTests(_OnlyWhenApproveWorkspace):
    """P1 legacy promote + P2 digest / executor re-pin hardening."""

    def _prepare_and_approve(self):
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        return proposal, binding, contract_path

    def _full_auth_body(self, binding, contract, approval_event_hash: str) -> dict:
        return {
            "campaign_id": contract.campaign_id,
            "run_id": contract.run_id,
            "approval_event_hash": approval_event_hash,
            "proposal_id": binding.proposal_id,
            "proposal_revision": binding.proposal_revision,
            "contract_hash": binding.contract_hash.lower(),
            "before_digest": binding.live_input_sha256.lower(),
            "after_digest": binding.expected_after_sha256.lower(),
        }

    def test_legacy_promote_never_counts_as_activity_completed(self) -> None:
        proposal, binding, contract_path = self._prepare_and_approve()
        contract = load_contract(contract_path)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        approval = latest_approval_event(state_dir)
        self.assertIsNotNone(approval)
        body = self._full_auth_body(binding, contract, str(approval.event_hash))
        EventLog.for_state_dir(state_dir).append(PROMOTE_LEGACY_EVENT, body)

        started, completed = lookup_promote_events_for_binding(
            self.ws, binding, now_unix=NOW_UNIX + 5
        )
        self.assertIsNone(started)
        self.assertIsNone(completed)

        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 5
        )
        self.assertNotEqual(derived.state, ACTIVITY_STATE_EXECUTED)

    def test_legacy_run_id_alone_does_not_match(self) -> None:
        proposal, binding, contract_path = self._prepare_and_approve()
        contract = load_contract(contract_path)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        # run_id-only legacy body (historical bug path).
        EventLog.for_state_dir(state_dir).append(
            PROMOTE_LEGACY_EVENT,
            {"run_id": contract.run_id},
        )
        started, completed = lookup_promote_events_for_binding(
            self.ws, binding, now_unix=NOW_UNIX + 5
        )
        self.assertIsNone(started)
        self.assertIsNone(completed)
        _ = proposal

    def test_modern_events_preferred_over_legacy(self) -> None:
        proposal, binding, contract_path = self._prepare_and_approve()
        result = run_budget_patch_after_approval(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertTrue(result.promoted)
        contract = load_contract(contract_path)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        approval = latest_approval_event(state_dir)
        self.assertIsNotNone(approval)
        # Append a full-match legacy event after modern promote; lookup must
        # still return modern started/completed (not legacy-as-completed).
        body = self._full_auth_body(binding, contract, str(approval.event_hash))
        EventLog.for_state_dir(state_dir).append(PROMOTE_LEGACY_EVENT, body)
        started, completed = lookup_promote_events_for_binding(
            self.ws, binding, now_unix=NOW_UNIX + 20
        )
        self.assertIsNotNone(started)
        self.assertIsNotNone(completed)
        self.assertEqual(started.type, PROMOTE_STARTED_EVENT)
        self.assertEqual(completed.type, PROMOTE_COMPLETED_EVENT)
        self.assertNotEqual(started.type, PROMOTE_LEGACY_EVENT)

    def test_auth_match_requires_before_after_digests(self) -> None:
        proposal, binding, contract_path = self._prepare_and_approve()
        contract = load_contract(contract_path)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        approval = latest_approval_event(state_dir)
        self.assertIsNotNone(approval)
        body = self._full_auth_body(binding, contract, str(approval.event_hash))
        body["after_digest"] = "a" * 64
        EventLog.for_state_dir(state_dir).append(PROMOTE_STARTED_EVENT, body)
        EventLog.for_state_dir(state_dir).append(PROMOTE_COMPLETED_EVENT, body)
        started, completed = lookup_promote_events_for_binding(
            self.ws, binding, now_unix=NOW_UNIX + 5
        )
        self.assertIsNone(started)
        self.assertIsNone(completed)
        _ = proposal

    def test_recovery_refuses_foreign_after_digest(self) -> None:
        proposal, binding, contract_path = self._prepare_and_approve()
        contract = load_contract(contract_path)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        approval = latest_approval_event(state_dir)
        self.assertIsNotNone(approval)
        body = self._full_auth_body(binding, contract, str(approval.event_hash))
        body["after_digest"] = "a" * 64
        import runspecimen.onlywhen_approve as approve_mod
        from runspecimen.onlywhen_snapshots import DEFAULT_PER_FILE_BYTE_LIMIT

        with self.assertRaises(OnlyWhenApproveError) as ctx:
            approve_mod._recover_or_refuse_started_promote(
                self.ws,
                state_dir,
                body,
                binding=binding,
                byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"after_digest|expected after|refuse recovery",
        )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        _ = (proposal, contract_path)

    def test_recovery_refuses_foreign_before_digest(self) -> None:
        proposal, binding, contract_path = self._prepare_and_approve()
        contract = load_contract(contract_path)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        approval = latest_approval_event(state_dir)
        self.assertIsNotNone(approval)
        body = self._full_auth_body(binding, contract, str(approval.event_hash))
        body["before_digest"] = "c" * 64
        import runspecimen.onlywhen_approve as approve_mod
        from runspecimen.onlywhen_snapshots import DEFAULT_PER_FILE_BYTE_LIMIT

        with self.assertRaises(OnlyWhenApproveError) as ctx:
            approve_mod._recover_or_refuse_started_promote(
                self.ws,
                state_dir,
                body,
                binding=binding,
                byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"before_digest|refuse recovery",
        )
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        _ = (proposal, contract_path)

    def test_run_repins_executor_identity(self) -> None:
        proposal, binding, contract_path = self._prepare_and_approve()
        evil = dataclasses.replace(binding, executor_identity="evil.executor")
        with self.assertRaises(OnlyWhenApproveError) as ctx:
            run_budget_patch_after_approval(
                self.ws, evil, proposal, now_unix=NOW_UNIX + 10
            )
        self.assertIn("executor_identity", str(ctx.exception).lower())
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        _ = contract_path

    def test_prepare_pins_auth_policy_resources_and_expected_after(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        self.assertEqual(binding.executor_identity, EXECUTOR_IDENTITY)
        self.assertEqual(
            binding.authorization_reference.executor_identity, EXECUTOR_IDENTITY
        )
        self.assertEqual(
            binding.authorization_reference.policy_revision,
            PINNED_AUTH_POLICY_REVISION,
        )
        self.assertEqual(
            tuple(binding.authorization_reference.resource_ids),
            PINNED_AUTH_RESOURCE_IDS,
        )
        self.assertEqual(len(binding.expected_after_sha256), 64)
        self.assertNotEqual(
            binding.expected_after_sha256.lower(),
            binding.live_input_sha256.lower(),
        )


class OnlyWhenApproveRefuseReasonTableTests(unittest.TestCase):
    def test_reason_table_keys_are_shared_engine_constants(self) -> None:
        """P3: refuse-table keys must be the same constants approve.py returns."""
        expected = {
            PLANTED_OR_EDITED_APPROVAL,
            APPROVAL_EVENT_MISMATCH,
            APPROVAL_CONTRACT_HASH_MISMATCH,
            APPROVAL_SOURCE_HASH_MISMATCH,
            APPROVAL_RUN_IDENTITY_MISMATCH,
            APPROVAL_EXPIRED,
        }
        self.assertEqual(ENGINE_APPROVAL_REFUSE_REASONS, frozenset(expected))
        table = onlywhen_approve_mod._APPROVAL_REASON_REFUSE_CODES
        self.assertEqual(set(table), expected)
        # Same object identity as engine raise/return sites (not just equal text).
        for const in expected:
            self.assertIn(const, table)
            self.assertIs(const, next(k for k in table if k == const))


if __name__ == "__main__":
    unittest.main()
