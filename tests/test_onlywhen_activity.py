"""OW-M1-08 Outcome Check wiring in the Activity model.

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
* Green ``verified`` Activity requires a live engine verify bound to
  ``promote_started`` / ``promote_completed`` — bare ``OutcomeCheckSuccess``
  construction is refused.
* Unknown outcome paths set ``needs_reconciliation``.
* Authorize / execute / verify states stay distinct.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import json
import os
import shutil
import sys
import tempfile
import traceback
import typing
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.helpers import ROOT, SRC, approve
from tests.platform_markers import posix_only_reason

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.approve import CONFIRM_PHRASE, latest_approval_event  # noqa: E402
from runspecimen.certificate import CertificateError, verify_run_receipt  # noqa: E402
from runspecimen.errors import (  # noqa: E402
    PathEscapeError,
    PostflightError,
    PreflightError,
    ProvenanceError,
)
from runspecimen.contract import load_contract  # noqa: E402
from runspecimen.coverage_status import (  # noqa: E402
    DOCKER_PROOFS_OUTSTANDING_DETAIL,
    MODE_PROTECTED,
    STATUS_UNSUPPORTED,
    evaluate_coverage_status,
)
from runspecimen.dashboard import make_handler  # noqa: E402
from runspecimen.events import EventLog  # noqa: E402
from runspecimen.onlywhen_activity import (  # noqa: E402
    ACTIVITY_AUTHORIZE_STATES,
    ACTIVITY_EXECUTE_STATES,
    ACTIVITY_STATE_AUTHORIZED,
    ACTIVITY_STATE_AWAITING_AUTH,
    ACTIVITY_STATE_CARD_OPENED,
    ACTIVITY_STATE_CONFLICTED,
    ACTIVITY_STATE_EXECUTED,
    ACTIVITY_STATE_EXECUTING,
    ACTIVITY_STATE_EXPIRED,
    ACTIVITY_STATE_FAILED,
    ACTIVITY_STATE_OUTCOME_UNKNOWN,
    ACTIVITY_STATE_PROPOSED,
    ACTIVITY_STATE_VERIFIED,
    ACTIVITY_VERIFY_STATES,
    ActivityTransition,
    CURRENT_ACTIVITY_SCHEMA_VERSION,
    ILLEGAL_ACTIVITY_TRANSITION_REFUSED,
    OnlyWhenActivityError,
    _is_promote_trail_ordering_refusal,
    _promote_would_refuse,
    _recheck_live_after_under_lease,
    activity_authorized,
    activity_awaiting_auth,
    activity_executed,
    activity_executing,
    activity_failed,
    activity_outcome_unknown,
    activity_proposed,
    activity_state_is_verified,
    assert_activity_transition_allowed,
    derive_budget_activity_state,
    transition_record,
    verify_and_seal_budget_activity,
)
from runspecimen.onlywhen_approve import (  # noqa: E402
    CURRENT_PROPOSAL_SEAL_SCHEMA_VERSION,
    DEFAULT_APPLIED_DIGEST_RELPATH,
    DEFAULT_APPLIED_OUTPUT_RELPATH,
    DEFAULT_CAMPAIGN_ID,
    DEFAULT_CONTRACT_RELPATH,
    DEFAULT_LIVE_BUDGET_RELPATH,
    DEFAULT_PROPOSAL_SEAL_RELPATH,
    DEFAULT_RUN_ID,
    PROMOTE_COMPLETED_EVENT,
    PROMOTE_STARTED_EVENT,
    PROMOTE_TRAIL_ORDERING_REFUSED,
    OnlyWhenApproveError,
    lookup_promote_events_for_binding,
    prepare_budget_approve_binding,
    promote_authorized_budget_patch,
    proposal_seal_document,
    proposal_seal_sha256,
    run_budget_patch_after_approval,
)
import runspecimen.onlywhen_activity as activity_mod  # noqa: E402
import runspecimen.onlywhen_approve as approve_mod  # noqa: E402
from runspecimen.paths import run_state_dir  # noqa: E402
from runspecimen.postflight import postflight  # noqa: E402
from runspecimen.preflight import preflight  # noqa: E402
from runspecimen.run import run_contract  # noqa: E402
from runspecimen.onlywhen_budget import (  # noqa: E402
    ACTIVITY_TERMINAL_FAILURE_STATES,
    DEFAULT_BUDGET_AFTER_RELPATH,
    DEFAULT_BUDGET_BEFORE_RELPATH,
    ActivityView,
    OnlyWhenBudgetError,
    build_proposal_card,
    budget_documents_financially_equal,
    load_budget_document_nofollow,
    open_proposal_card,
)
import runspecimen.onlywhen_budget as budget_mod  # noqa: E402
from runspecimen.onlywhen_schemas import parse_proposal  # noqa: E402
from runspecimen.onlywhen_snapshots import DEFAULT_PER_FILE_BYTE_LIMIT  # noqa: E402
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


class _OnlyWhenActivityWorkspace(unittest.TestCase):
    def _assert_amount_free_exception(self, exc: BaseException) -> None:
        """Refuse amount-bearing exception text / cause / context (#134 pattern)."""
        leak_amounts = ("99.00", "35.00", "40.00", "1200.00", "1205.00", "12.00")
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        for amount in leak_amounts:
            self.assertNotIn(amount, str(exc))
        for amount in leak_amounts:
            self.assertNotIn(
                amount,
                "".join(traceback.format_exception_only(type(exc), exc)),
            )

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        budget = self.ws / "docs" / "onlywhen" / "fixtures" / "budget"
        budget.mkdir(parents=True)
        shutil.copy2(BEFORE, budget / "budget-before.json")
        shutil.copy2(AFTER, budget / "budget-after.json")
        shutil.copy2(BEFORE, self.ws / DEFAULT_LIVE_BUDGET_RELPATH)
        self.live_path = self.ws / DEFAULT_LIVE_BUDGET_RELPATH
        self.live_bytes = self.live_path.read_bytes()
        # Under-lease TTL re-reads wall clock in production; keep synthetic clock.
        self._lease_clock = NOW_UNIX + 20
        lease_patch = patch.object(
            approve_mod,
            "_lease_now_unix",
            side_effect=lambda _entry: self._lease_clock,
        )
        lease_patch.start()
        self.addCleanup(lease_patch.stop)

    def _proposal_for_live_budget(self):
        digest = _sha256_file(self.live_path)
        raw = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw["target"] = {
            "path": DEFAULT_LIVE_BUDGET_RELPATH,
            "sha256": digest,
        }
        return parse_proposal(raw)

    def _prepare_approve_and_promote(self):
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
        return proposal, binding

    def _prepare_approve_through_postflight(self):
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        preflight(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        run_contract(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        postflight(contract_path=contract_path, workspace=self.ws)
        return proposal, binding

    def _state_dir(self) -> Path:
        return run_state_dir(self.ws, DEFAULT_CAMPAIGN_ID, DEFAULT_RUN_ID)

    def _promote_event_body(self, binding, *, after_digest, seal_sha256=None):
        """Promote body bound to the settled approval, as M1-07 records it."""
        approval = latest_approval_event(self._state_dir())
        self.assertIsNotNone(approval)
        return {
            "campaign_id": DEFAULT_CAMPAIGN_ID,
            "run_id": DEFAULT_RUN_ID,
            "approval_event_hash": str(approval.event_hash),
            "proposal_id": binding.proposal_id,
            "proposal_revision": binding.proposal_revision,
            "contract_hash": binding.contract_hash.lower(),
            # Lease-verified seal *file bytes* digest unless a test forges it.
            "proposal_seal_sha256": seal_sha256
            or _sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH),
            "before_digest": binding.live_input_sha256.lower(),
            "after_digest": after_digest,
        }

    def _append_promote_pair(self, body) -> None:
        log = EventLog.for_state_dir(self._state_dir())
        log.append(PROMOTE_STARTED_EVENT, dict(body))
        log.append(PROMOTE_COMPLETED_EVENT, dict(body))

    def _plant_promote_pair_before_postflight(self):
        """Promote pair precedes ``certificate_issued``; all else is genuine.

        ``after_digest`` is the applied output that postflight then certifies,
        and live holds those exact bytes, so event ordering is the only
        remaining reason to refuse.
        """
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        preflight(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        run_contract(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        applied_path = self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH
        applied_digest = _sha256_file(applied_path)
        self._append_promote_pair(
            self._promote_event_body(binding, after_digest=applied_digest)
        )
        cert = postflight(contract_path=contract_path, workspace=self.ws)
        self.assertEqual(
            cert["output_digests"][DEFAULT_APPLIED_OUTPUT_RELPATH], applied_digest
        )
        shutil.copy2(applied_path, self.live_path)
        return proposal, binding

    @contextlib.contextmanager
    def _spy_engine_verify(self):
        """Run the real engine verify and record each refusal it raises."""
        refusals = []

        def _spy(*args, **kwargs):
            try:
                return verify_run_receipt(*args, **kwargs)
            except CertificateError as exc:
                refusals.append(str(exc))
                raise

        with patch(
            "runspecimen.onlywhen_activity.verify_run_receipt", side_effect=_spy
        ):
            yield refusals

    def _assert_engine_refused_promote_ordering(self, refusals) -> None:
        self.assertEqual(len(refusals), 1, msg=refusals)
        self.assertIn("must appear only after certificate_issued", refusals[0])


class OnlyWhenActivityStateMachineTests(unittest.TestCase):
    def test_authorize_execute_verify_states_are_distinct(self) -> None:
        self.assertTrue(ACTIVITY_AUTHORIZE_STATES.isdisjoint(ACTIVITY_EXECUTE_STATES))
        self.assertTrue(ACTIVITY_AUTHORIZE_STATES.isdisjoint(ACTIVITY_VERIFY_STATES))
        self.assertTrue(ACTIVITY_EXECUTE_STATES.isdisjoint(ACTIVITY_VERIFY_STATES))
        self.assertIn(ACTIVITY_STATE_AUTHORIZED, ACTIVITY_AUTHORIZE_STATES)
        self.assertIn(ACTIVITY_STATE_AWAITING_AUTH, ACTIVITY_AUTHORIZE_STATES)
        self.assertIn(ACTIVITY_STATE_EXECUTING, ACTIVITY_EXECUTE_STATES)
        self.assertIn(ACTIVITY_STATE_EXECUTED, ACTIVITY_EXECUTE_STATES)
        self.assertEqual(ACTIVITY_VERIFY_STATES, frozenset({ACTIVITY_STATE_VERIFIED}))

    def test_illegal_transitions_refuse(self) -> None:
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            assert_activity_transition_allowed(
                ACTIVITY_STATE_PROPOSED, ACTIVITY_STATE_VERIFIED
            )
        self.assertEqual(str(ctx.exception), ILLEGAL_ACTIVITY_TRANSITION_REFUSED)
        self.assertIs(ctx.exception.args[0], ILLEGAL_ACTIVITY_TRANSITION_REFUSED)
        # Mutation pin: never echo from/to state names into the refusal.
        self.assertNotIn(ACTIVITY_STATE_PROPOSED, str(ctx.exception))
        self.assertNotIn(ACTIVITY_STATE_VERIFIED, str(ctx.exception))
        self.assertNotIn("->", str(ctx.exception))
        self.assertNotIn("/", str(ctx.exception))
        with self.assertRaises(OnlyWhenActivityError) as ctx2:
            assert_activity_transition_allowed(
                ACTIVITY_STATE_AUTHORIZED, ACTIVITY_STATE_VERIFIED
            )
        self.assertEqual(str(ctx2.exception), ILLEGAL_ACTIVITY_TRANSITION_REFUSED)
        self.assertNotIn(ACTIVITY_STATE_AUTHORIZED, str(ctx2.exception))
        with self.assertRaises(OnlyWhenActivityError) as ctx3:
            assert_activity_transition_allowed(
                ACTIVITY_STATE_CARD_OPENED, ACTIVITY_STATE_EXECUTED
            )
        self.assertEqual(str(ctx3.exception), ILLEGAL_ACTIVITY_TRANSITION_REFUSED)
        self.assertNotIn(ACTIVITY_STATE_CARD_OPENED, str(ctx3.exception))
        self.assertNotIn(ACTIVITY_STATE_EXECUTED, str(ctx3.exception))
        assert_activity_transition_allowed(
            ACTIVITY_STATE_AWAITING_AUTH, ACTIVITY_STATE_AUTHORIZED
        )
        assert_activity_transition_allowed(
            ACTIVITY_STATE_AUTHORIZED, ACTIVITY_STATE_EXECUTING
        )
        assert_activity_transition_allowed(
            ACTIVITY_STATE_EXECUTING, ACTIVITY_STATE_EXECUTED
        )
        assert_activity_transition_allowed(
            ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_VERIFIED
        )

    def test_outcome_unknown_requires_reconciliation(self) -> None:
        view = activity_outcome_unknown("prop-budget-subs-limit")
        self.assertEqual(view.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        with self.assertRaises(OnlyWhenBudgetError):
            ActivityView(
                schema_version=1,
                proposal_id="prop-budget-subs-limit",
                state=ACTIVITY_STATE_OUTCOME_UNKNOWN,
                verified=False,
                card_opened=True,
                needs_reconciliation=False,
                contract_version=1,
            )

    def test_transition_helpers_never_mint_verified(self) -> None:
        proposal = parse_proposal(
            json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        )
        proposed = activity_proposed(proposal)
        self.assertEqual(proposed.state, ACTIVITY_STATE_PROPOSED)
        self.assertFalse(activity_state_is_verified(proposed))
        failed = activity_failed(proposal.proposal_id, previous=None)
        self.assertEqual(failed.state, "failed")
        self.assertFalse(failed.verified)


class OnlyWhenActivityLiveVerifyTests(_OnlyWhenActivityWorkspace):
    def test_live_verify_seals_verified_after_promote(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        awaiting = activity_awaiting_auth(binding)
        authorized = activity_authorized(binding, previous=awaiting)
        executing = activity_executing(binding, previous=authorized)
        self.assertFalse(activity_state_is_verified(executing))

        # Promote trail must carry lease-verified seal *file bytes* digest
        # (not only the canonical seal-field digest on the binding).
        seal_bytes_sha256 = _sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH)
        self.assertNotEqual(
            seal_bytes_sha256.lower(),
            binding.proposal_seal_sha256.lower(),
            msg="fixture assumes seal file bytes digest ≠ canonical field digest",
        )
        from runspecimen.onlywhen_approve import lookup_promote_events_for_binding

        started, completed = lookup_promote_events_for_binding(
            self.ws, binding, now_unix=NOW_UNIX + 20
        )
        self.assertIsNotNone(started)
        self.assertIsNotNone(completed)
        self.assertEqual(
            str(started.body.get("proposal_seal_sha256", "")).lower(),
            seal_bytes_sha256,
        )
        self.assertEqual(
            str(completed.body.get("proposal_seal_sha256", "")).lower(),
            seal_bytes_sha256,
        )

        sealed = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertEqual(sealed.state, ACTIVITY_STATE_VERIFIED)
        self.assertTrue(sealed.verified)
        self.assertFalse(sealed.needs_reconciliation)
        self.assertTrue(activity_state_is_verified(sealed))
        self.assertEqual(sealed.campaign_id, DEFAULT_CAMPAIGN_ID)
        self.assertEqual(sealed.run_id, DEFAULT_RUN_ID)
        self.assertEqual(sealed.contract_hash, binding.contract_hash.lower())
        self.assertIsNotNone(sealed.verify_receipt_sha256)
        self.assertIsNotNone(sealed.promote_completed_event_hash)
        self.assertEqual(len(sealed.verify_receipt_sha256 or ""), 64)
        self.assertEqual(len(sealed.promote_completed_event_hash or ""), 64)

        # Opening a card still ≠ verified.
        card = build_proposal_card(proposal)
        opened = open_proposal_card(card, now_unix=NOW_UNIX)
        self.assertEqual(opened.state, ACTIVITY_STATE_CARD_OPENED)
        self.assertFalse(activity_state_is_verified(opened))
        self.assertNotEqual(opened.state, sealed.state)

        live = load_budget_document_nofollow(self.ws, DEFAULT_LIVE_BUDGET_RELPATH)
        after = load_budget_document_nofollow(self.ws, DEFAULT_BUDGET_AFTER_RELPATH)
        self.assertTrue(budget_documents_financially_equal(live, after))

    def test_bare_outcome_check_success_cannot_seal_verified(self) -> None:
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod.OutcomeCheckSuccess(
                proposal_id="prop-budget-subs-limit",
                verify_receipt_sha256="a" * 64,
                promote_completed_event_hash="b" * 64,
                contract_hash="c" * 64,
                campaign_id=DEFAULT_CAMPAIGN_ID,
                run_id=DEFAULT_RUN_ID,
            )
        self.assertIn("live", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertNotIn("OutcomeCheckSuccess", budget_mod.__all__)
        self.assertNotIn(
            "activity_view_from_outcome_check_success", budget_mod.__all__
        )

    def test_verify_budget_parse_refuse_is_amount_free(self) -> None:
        """Corrupt live after promote: executed + reconciliation (A6), amount-free."""
        proposal, binding = self._prepare_approve_and_promote()
        # Plant amount-bearing invalid JSON that budget parse would echo if re-wrapped.
        self.live_path.write_text(
            '{"schema_kind":"onlywhen.budget","schema_version":1,'
            '"currency":"EUR","notes":"leak 99.00 and 35.00",'
            '"categories":[]}',
            encoding="utf-8",
        )
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))
        self.assertNotEqual(view.state, ACTIVITY_STATE_VERIFIED)

    def test_derive_executed_after_promote_without_verify(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_EXECUTED)
        self.assertFalse(derived.verified)
        self.assertFalse(derived.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(derived))
        self.assertIsNotNone(derived.promote_completed_event_hash)

    def test_derive_after_live_rollback_is_not_clean_executed(self) -> None:
        # P2 regression (a): promote then restore before-bytes → not clean executed.
        proposal, binding = self._prepare_approve_and_promote()
        self.live_path.write_bytes(self.live_bytes)
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertFalse(activity_state_is_verified(derived))
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTED, False),
        )
        self.assertTrue(
            derived.state == ACTIVITY_STATE_OUTCOME_UNKNOWN
            or (
                derived.state == ACTIVITY_STATE_EXECUTED
                and derived.needs_reconciliation is True
            ),
            msg=f"expected reconciling derive after rollback, got {derived}",
        )

    def test_derive_orphan_promote_completed_is_not_clean_executed(self) -> None:
        # P2 regression (b): promote_completed without promote_started → not clean.
        proposal, binding = self._prepare_approve_and_promote()

        class _FakeRec:
            def __init__(self, event_hash: str, body: dict) -> None:
                self.event_hash = event_hash
                self.body = body

        completed = _FakeRec(
            "c" * 64,
            {
                "after_digest": _sha256_file(self.live_path),
                "before_digest": "b" * 64,
            },
        )
        with patch(
            "runspecimen.onlywhen_activity._approve._promote_events_from_seal_and_log",
            return_value=(None, completed),
        ):
            derived = derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertFalse(activity_state_is_verified(derived))
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTED, False),
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertTrue(derived.needs_reconciliation)

    def test_verify_before_promote_refuses(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"approval|promote|outcome check",
        )
        self._assert_amount_free_exception(ctx.exception)
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_verify_orphan_promote_completed_is_outcome_unknown(self) -> None:
        # P3-2: orphan promote_completed must never seal verified (parity
        # with derive_budget_activity_state).
        proposal, binding = self._prepare_approve_and_promote()

        class _FakeRec:
            def __init__(self, event_hash: str, body: dict) -> None:
                self.event_hash = event_hash
                self.body = body

        completed = _FakeRec(
            "c" * 64,
            {
                "after_digest": _sha256_file(self.live_path),
                "before_digest": "b" * 64,
            },
        )
        with patch(
            "runspecimen.onlywhen_activity.lookup_promote_events_for_binding",
            return_value=(None, completed),
        ):
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))
        self.assertNotEqual(view.state, ACTIVITY_STATE_VERIFIED)

    def test_promote_started_without_completed_is_outcome_unknown(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()

        class _FakeRec:
            def __init__(self, event_hash: str) -> None:
                self.event_hash = event_hash

        started = _FakeRec("a" * 64)
        with patch(
            "runspecimen.onlywhen_activity.lookup_promote_events_for_binding",
            return_value=(started, None),
        ):
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        with patch(
            "runspecimen.onlywhen_activity._approve._promote_events_from_seal_and_log",
            return_value=(started, None),
        ):
            derived = derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertEqual(derived.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertTrue(derived.needs_reconciliation)

    def test_verify_failure_after_promote_needs_reconciliation(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()

        with patch(
            "runspecimen.onlywhen_activity.verify_run_receipt",
            side_effect=CertificateError("injected verify failure"),
        ):
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        # Live side effect remains (after-state).
        live = load_budget_document_nofollow(self.ws, DEFAULT_LIVE_BUDGET_RELPATH)
        after = load_budget_document_nofollow(self.ws, DEFAULT_BUDGET_AFTER_RELPATH)
        self.assertTrue(budget_documents_financially_equal(live, after))

    def test_live_swap_mid_verify_never_seals_verified(self) -> None:
        # P2-2 TOCTOU: swap live after engine verify, before mint → reconcile.
        proposal, binding = self._prepare_approve_and_promote()
        before_bytes = self.live_bytes
        real_verify = __import__(
            "runspecimen.certificate", fromlist=["verify_run_receipt"]
        ).verify_run_receipt

        def _verify_then_swap(*args, **kwargs):
            result = real_verify(*args, **kwargs)
            self.live_path.write_bytes(before_bytes)
            return result

        with patch(
            "runspecimen.onlywhen_activity.verify_run_receipt",
            side_effect=_verify_then_swap,
        ):
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))
        self.assertEqual(self.live_path.read_bytes(), before_bytes)

    def test_promote_before_issuance_never_seals_verified(self) -> None:
        """P3 coverage: promote events before certificate_issued never seal verified.

        Restores the #140 regression from 44f190e, adapted to current seal
        semantics: approval-bound proposal seal, lease-verified seal-bytes
        digest in promote events, and Outcome Check
        ``require_trailing_promote=True`` (engine refuses empty trailing trail
        after issuance when promote was recorded earlier).
        """
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        preflight(
            contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX + 5)
        )
        run_contract(
            contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX + 6)
        )

        # Live looks promoted so financial equality is not the refusal reason.
        after_bytes = (self.ws / DEFAULT_BUDGET_AFTER_RELPATH).read_bytes()
        self.live_path.write_bytes(after_bytes)

        contract = load_contract(contract_path)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        approval = latest_approval_event(state_dir)
        self.assertIsNotNone(approval)
        # Promote events record lease-verified seal *file bytes* digest.
        seal_bytes_sha256 = _sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH)
        body = {
            "campaign_id": contract.campaign_id,
            "run_id": contract.run_id,
            "approval_event_hash": str(approval.event_hash),
            "proposal_id": binding.proposal_id,
            "proposal_revision": binding.proposal_revision,
            "contract_hash": binding.contract_hash.lower(),
            "proposal_seal_sha256": seal_bytes_sha256,
            "before_digest": binding.live_input_sha256.lower(),
            "after_digest": _sha256_file(self.live_path),
        }
        log = EventLog.for_state_dir(state_dir)
        log.append(PROMOTE_STARTED_EVENT, dict(body))
        log.append(PROMOTE_COMPLETED_EVENT, dict(body))

        # Issuance after the promote pair → trail after certificate_issued empty.
        postflight(contract_path=contract_path, workspace=self.ws)

        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))
        self.assertNotEqual(view.state, ACTIVITY_STATE_VERIFIED)

    def test_promote_before_postflight_refuses_to_seal(self) -> None:
        # Reviewer probe: promote_* before certificate_issued must not seal.
        proposal, binding = self._plant_promote_pair_before_postflight()
        with self._spy_engine_verify() as refusals:
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self._assert_engine_refused_promote_ordering(refusals)
        self.assertNotEqual(view.state, ACTIVITY_STATE_VERIFIED)
        self.assertFalse(activity_state_is_verified(view))
        self.assertFalse(view.verified)
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))
        self.assertNotEqual(view.state, ACTIVITY_STATE_VERIFIED)

    def test_event_log_eio_after_promote_needs_reconciliation(self) -> None:
        """P3: OSError(EIO) reading the event log after promote → executed+reconcile.

        OW-M1-08: verify failure after a complete promote trail returns
        ``executed`` with ``needs_reconciliation=True`` (never raises / seals).
        Includes Path.exists EIO and lock ``is_symlink`` OSError wrapped as
        PathEscapeError so filesystem errors cannot escape the public seal.
        """
        from runspecimen.onlywhen_activity import (
            _bound_promote_is_engine_trailing_trail,
        )

        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        # Minimal cert / event doubles — helper only needs certificate_id + hashes
        # before it touches the event log.
        class _Evt:
            def __init__(self, event_hash: str) -> None:
                self.event_hash = event_hash

        started = _Evt("a" * 64)
        completed = _Evt("b" * 64)
        cert = {"certificate_id": "c" * 64}

        event_log_path = EventLog.for_state_dir(state_dir).path
        event_log_names = {
            str(event_log_path),
            str(event_log_path.resolve()),
        }
        # Patch Path.exists (not Path.stat): Python 3.14 exists() uses
        # os.path.exists and no longer calls Path.stat.
        real_exists = Path.exists

        def _exists_eio_on_event_log(self: Path, *args: object, **kwargs: object):
            """Raise EIO only for the run event log; other paths keep working."""
            # Compare via str only — Path.resolve() would re-enter this patch.
            if str(self) in event_log_names:
                raise OSError(errno.EIO, "I/O error")
            return real_exists(self, *args, **kwargs)

        # Case 0: Path.exists EIO → helper False (not raise).
        with patch.object(Path, "exists", new=_exists_eio_on_event_log):
            self.assertFalse(
                _bound_promote_is_engine_trailing_trail(
                    state_dir, cert, started=started, completed=completed
                )
            )

        # Case 1: verify_chain raises EIO → helper False (not raise).
        with patch.object(
            EventLog,
            "verify_chain",
            side_effect=OSError(errno.EIO, "injected EIO on verify_chain"),
        ):
            self.assertFalse(
                _bound_promote_is_engine_trailing_trail(
                    state_dir, cert, started=started, completed=completed
                )
            )

        # Case 2: read_all raises EIO after verify_chain ok → helper False.
        with patch.object(EventLog, "verify_chain", return_value=(True, "ok")):
            with patch.object(
                EventLog,
                "read_all",
                side_effect=OSError(errno.EIO, "injected EIO on read_all"),
            ):
                self.assertFalse(
                    _bound_promote_is_engine_trailing_trail(
                        state_dir, cert, started=started, completed=completed
                    )
                )

        # Case 2b (Astra final-main P3-7): corrupt-log ValueError from read_all
        # must reconcile like earlier evidence readers — not escape seal.
        with patch.object(EventLog, "verify_chain", return_value=(True, "ok")):
            with patch.object(
                EventLog,
                "read_all",
                side_effect=ValueError("injected corrupt event log"),
            ):
                self.assertFalse(
                    _bound_promote_is_engine_trailing_trail(
                        state_dir, cert, started=started, completed=completed
                    )
                )

        # Case 3: lock-target is_symlink OSError wraps as PathEscapeError
        # (filelock.assert_lock_target_safe) during read_all → helper False.
        from runspecimen.errors import PathEscapeError

        lock_path = EventLog.for_state_dir(state_dir).append_lock_path
        lock_names = {str(lock_path), lock_path.name}
        real_is_symlink = Path.is_symlink

        def _is_symlink_eio_on_append_lock(self: Path, *args: object, **kwargs: object):
            if str(self) in lock_names or self.name in lock_names:
                raise OSError(errno.EIO, "I/O error")
            return real_is_symlink(self)

        with patch.object(Path, "exists", return_value=True):
            with patch.object(Path, "is_symlink", new=_is_symlink_eio_on_append_lock):
                # Direct lock check raises PathEscapeError caused by OSError.
                with self.assertRaises(PathEscapeError) as lock_ctx:
                    from runspecimen.filelock import assert_lock_target_safe

                    assert_lock_target_safe(lock_path)
                self.assertIsInstance(lock_ctx.exception.__cause__, OSError)
                self.assertFalse(
                    _bound_promote_is_engine_trailing_trail(
                        state_dir, cert, started=started, completed=completed
                    )
                )

        # Public seal: inject Path.exists EIO only inside the trailing-trail
        # helper (after verify_run_receipt) so exists() I/O maps to
        # executed + needs_reconciliation and never raises from seal.
        real_helper = _bound_promote_is_engine_trailing_trail

        def _helper_with_event_log_exists_eio(*args: object, **kwargs: object):
            with patch.object(Path, "exists", new=_exists_eio_on_event_log):
                return real_helper(*args, **kwargs)

        with patch(
            "runspecimen.onlywhen_activity._bound_promote_is_engine_trailing_trail",
            side_effect=_helper_with_event_log_exists_eio,
        ):
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))

        # Public seal: lock is_symlink EIO → PathEscapeError must also map to
        # executed + needs_reconciliation (never raise after completed promote).
        def _helper_with_lock_symlink_eio(*args: object, **kwargs: object):
            with patch.object(Path, "exists", return_value=True):
                with patch.object(Path, "is_symlink", new=_is_symlink_eio_on_append_lock):
                    return real_helper(*args, **kwargs)

        with patch(
            "runspecimen.onlywhen_activity._bound_promote_is_engine_trailing_trail",
            side_effect=_helper_with_lock_symlink_eio,
        ):
            view_lock = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 21
            )
        self.assertEqual(view_lock.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view_lock.needs_reconciliation)
        self.assertFalse(view_lock.verified)
        self.assertFalse(activity_state_is_verified(view_lock))

    def test_public_path_lock_symlink_eio_reconciles_without_helper_patch(
        self,
    ) -> None:
        """QA P2: append-lock is_symlink EIO must not escape public seal/derive.

        Does **not** patch ``_bound_promote_is_engine_trailing_trail``. After a
        complete promote trail, ``PathEscapeError`` (not an ``OSError``) from
        lock validation must map to executed / outcome_unknown + reconciliation
        — never raise, never mint verified.
        """
        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        lock_path = EventLog.for_state_dir(state_dir).append_lock_path
        lock_names = {str(lock_path), lock_path.name}
        real_is_symlink = Path.is_symlink

        def _is_symlink_eio_on_append_lock(self: Path, *args: object, **kwargs: object):
            if str(self) in lock_names or self.name in lock_names:
                raise OSError(errno.EIO, "I/O error")
            return real_is_symlink(self)

        # Direct lock check still raises PathEscapeError with OSError cause.
        with patch.object(Path, "is_symlink", new=_is_symlink_eio_on_append_lock):
            with self.assertRaises(PathEscapeError) as lock_ctx:
                from runspecimen.filelock import assert_lock_target_safe

                assert_lock_target_safe(lock_path)
            self.assertIsInstance(lock_ctx.exception.__cause__, OSError)

            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
            derived = derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )

        self.assertIn(
            view.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))
        self.assertNotEqual(view.state, ACTIVITY_STATE_VERIFIED)

        self.assertIn(
            derived.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        self.assertTrue(derived.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(derived))
        self.assertNotEqual(derived.state, ACTIVITY_STATE_VERIFIED)

    def test_public_path_approval_symlink_reconciles_without_helper_patch(
        self,
    ) -> None:
        """QA P2: approval.json symlink must not escape public seal/derive.

        ``load_approval`` raises ``PathEscapeError`` (not ``OSError``). After a
        complete promote trail, verify/derive must return executed /
        outcome_unknown + reconciliation — never raise, never mint verified.
        """
        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        approval_path = state_dir / "approval.json"
        self.assertTrue(approval_path.is_file())
        # Replace with a symlink (control-plane refuse → PathEscapeError).
        target = state_dir / "approval.json.target"
        approval_path.replace(target)
        approval_path.symlink_to(target.name)
        self.assertTrue(approval_path.is_symlink())

        with self.assertRaises(PathEscapeError) as load_ctx:
            from runspecimen.approve import load_approval

            load_approval(state_dir)
        # Symlink refuse may set __cause__; public Activity paths must not.

        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )

        self.assertIn(
            view.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))
        self.assertNotEqual(view.state, ACTIVITY_STATE_VERIFIED)

        self.assertIn(
            derived.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        self.assertTrue(derived.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(derived))
        self.assertNotEqual(derived.state, ACTIVITY_STATE_VERIFIED)
        # Silence unused load_ctx if assertRaises already consumed it.
        self.assertIsInstance(load_ctx.exception, PathEscapeError)

    def test_public_path_state_json_symlink_reconciles_seal_and_derive(
        self,
    ) -> None:
        """P3-1: state.json symlink must not escape public seal/derive.

        ``load_state`` / ``verify_run_receipt`` raise ``PathEscapeError`` (not
        an ``OSError``). After a complete promote trail, verify/derive must
        reconcile — never raise, never mint verified.

        Mutation pin: removing ``PathEscapeError`` from the ``verify_run_receipt``
        except in ``verify_and_seal_budget_activity`` makes seal raise.
        """
        from runspecimen.state import load_state

        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        state_path = state_dir / "state.json"
        self.assertTrue(state_path.is_file())
        target = state_dir / "state.json.target"
        state_path.replace(target)
        state_path.symlink_to(target.name)
        self.assertTrue(state_path.is_symlink())

        with self.assertRaises(PathEscapeError):
            load_state(state_dir)

        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )

        self.assertIn(
            view.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))
        self.assertNotEqual(view.state, ACTIVITY_STATE_VERIFIED)

        self.assertIn(
            derived.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        self.assertTrue(derived.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(derived))
        self.assertNotEqual(derived.state, ACTIVITY_STATE_VERIFIED)

    def test_duplicate_promote_trail_refuses_to_seal(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        approval = latest_approval_event(state_dir)
        self.assertIsNotNone(approval)
        # Duplicate trail must still carry lease-verified seal bytes digest.
        seal_bytes_sha256 = _sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH)
        body = {
            "campaign_id": contract.campaign_id,
            "run_id": contract.run_id,
            "approval_event_hash": str(approval.event_hash),
            "proposal_id": binding.proposal_id,
            "proposal_revision": binding.proposal_revision,
            "contract_hash": binding.contract_hash.lower(),
            "proposal_seal_sha256": seal_bytes_sha256,
            "before_digest": binding.live_input_sha256.lower(),
            "after_digest": _sha256_file(self.live_path),
        }
        log = EventLog.for_state_dir(state_dir)
        log.append(PROMOTE_STARTED_EVENT, dict(body))
        log.append(PROMOTE_COMPLETED_EVENT, dict(body))
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(view.state, ACTIVITY_STATE_VERIFIED)
        self.assertFalse(activity_state_is_verified(view))
        # Astra P2: duplicates are not clean executed.
        self.assertTrue(view.needs_reconciliation)
        self.assertIn(
            view.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTED, False),
        )
        self.assertTrue(derived.needs_reconciliation)

    def test_missing_promote_trail_refuses_to_seal(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        preflight(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        run_contract(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        postflight(contract_path=contract_path, workspace=self.ws)
        shutil.copy2(self.ws / DEFAULT_BUDGET_AFTER_RELPATH, self.live_path)
        # Live already matches after-state with certificate present but no
        # promote pair: ambiguous side effect must reconcile, never seal
        # verified (Astra run20 P2-4).
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))
        self.assertIn(
            view.state,
            {ACTIVITY_STATE_OUTCOME_UNKNOWN, ACTIVITY_STATE_EXECUTED},
        )
        self.assertFalse(
            activity_state_is_verified(
                activity_executed(binding, promote_completed_event_hash="a" * 64)
            )
        )

    def test_empty_after_digest_toctou_refuses_to_seal(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        real_lookup = __import__(
            "runspecimen.onlywhen_activity",
            fromlist=["lookup_promote_events_for_binding"],
        ).lookup_promote_events_for_binding

        class _EmptyDigestCompleted:
            def __init__(self, real) -> None:
                self.event_hash = real.event_hash
                body = dict(real.body) if isinstance(real.body, dict) else {}
                body["after_digest"] = ""
                self.body = body

        def _lookup_empty_digest(*args, **kwargs):
            started, completed = real_lookup(*args, **kwargs)
            self.assertIsNotNone(completed)
            return started, _EmptyDigestCompleted(completed)

        with patch(
            "runspecimen.onlywhen_activity.lookup_promote_events_for_binding",
            side_effect=_lookup_empty_digest,
        ):
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))

    def test_recheck_empty_after_digest_fails_closed(self) -> None:
        """P3: empty/missing/whitespace after_digest must not soft-skip.

        Exact-reason pin: removing only the empty/blank ``after_digest`` gate
        lets ``""`` / ``"   "`` fall through to the live-digest mismatch
        reason, so this test fails (mutation target). Soft-skip would return
        ok=True.
        """
        empty_reason = (
            "promote after_digest missing or empty; refuse Outcome Check"
        )
        self._prepare_approve_and_promote()
        ok_empty, reason_empty = _recheck_live_after_under_lease(
            self.ws,
            completed_body={"after_digest": ""},
            byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
        )
        self.assertFalse(ok_empty)
        self.assertEqual(reason_empty, empty_reason)

        ok_missing, reason_missing = _recheck_live_after_under_lease(
            self.ws,
            completed_body={},
            byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
        )
        self.assertFalse(ok_missing)
        self.assertEqual(reason_missing, empty_reason)

        ok_ws, reason_ws = _recheck_live_after_under_lease(
            self.ws,
            completed_body={"after_digest": "   "},
            byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
        )
        self.assertFalse(ok_ws)
        self.assertEqual(reason_ws, empty_reason)

        after_digest = _sha256_file(self.live_path)
        ok_good, reason_good = _recheck_live_after_under_lease(
            self.ws,
            completed_body={"after_digest": after_digest},
            byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
        )
        self.assertTrue(ok_good)
        self.assertIsNone(reason_good)

        # Whitespace-padded digests must not soft-match (strip is blank-only).
        ok_pad, reason_pad = _recheck_live_after_under_lease(
            self.ws,
            completed_body={"after_digest": f" {after_digest} "},
            byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
        )
        self.assertFalse(ok_pad)
        self.assertIsNotNone(reason_pad)
        self.assertIn("digest", (reason_pad or "").lower())
        # Padded digest is non-blank — must use the mismatch reason, not empty.
        self.assertNotEqual(reason_pad, empty_reason)
        self.assertEqual(
            reason_pad, "live digest does not match promote after_digest"
        )

    def test_recheck_fails_closed_when_after_digest_missing(self) -> None:
        self._prepare_approve_and_promote()
        ok, reason = _recheck_live_after_under_lease(
            self.ws,
            completed_body={"after_digest": ""},
            byte_limit=1_048_576,
        )
        self.assertFalse(ok)
        self.assertIsNotNone(reason)
        self.assertRegex(str(reason).lower(), r"after_digest|missing|refuse")

    def test_transition_record_tracks_authorize_execute_verify(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        awaiting = activity_awaiting_auth(binding)
        authorized = activity_authorized(binding, previous=awaiting)
        rec1 = transition_record(awaiting, authorized)
        self.assertEqual(rec1.from_state, ACTIVITY_STATE_AWAITING_AUTH)
        self.assertEqual(rec1.to_state, ACTIVITY_STATE_AUTHORIZED)
        self.assertFalse(rec1.verified)

        executing = activity_executing(binding, previous=authorized)
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_EXECUTED)
        rec_exec = transition_record(executing, derived)
        self.assertEqual(rec_exec.to_state, ACTIVITY_STATE_EXECUTED)

        sealed = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertEqual(sealed.state, ACTIVITY_STATE_VERIFIED)
        rec2 = transition_record(derived, sealed)
        self.assertEqual(rec2.from_state, ACTIVITY_STATE_EXECUTED)
        self.assertEqual(rec2.to_state, ACTIVITY_STATE_VERIFIED)
        self.assertTrue(rec2.verified)
        self.assertTrue(rec2.to_dict()["marks_activity_verified"])


class OnlyWhenActivityInvariantTests(_OnlyWhenActivityWorkspace):
    def test_dashboard_remains_read_only(self) -> None:
        from runspecimen.dashboard import dashboard_document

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
        self.assertFalse(binding.to_dict()["marks_activity_verified"])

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

    def test_agents_must_not_type_approve_documented(self) -> None:
        # Module docstring / test plan is the contract; phrase stays exact.
        self.assertEqual(CONFIRM_PHRASE, "APPROVE")
        import runspecimen.onlywhen_activity as mod

        self.assertIn("APPROVE", mod.__doc__ or "")
        self.assertIn("never", (mod.__doc__ or "").lower())


class OnlyWhenActivityAstraQaTests(_OnlyWhenActivityWorkspace):
    """Regressions for Codex Astra DO-NOT-SHIP findings on #136."""

    def test_verify_refuses_binding_proposal_revision_float_amount_free(
        self,
    ) -> None:
        """Exact-type: binding.proposal_revision=1.0 must not soft-match int 1.

        Mutation pin: bare ``!=`` admits ``1.0 == 1``; ``_exact_int_eq`` refuses.
        """
        from dataclasses import replace

        proposal, binding = self._prepare_approve_and_promote()
        forged = replace(binding, proposal_revision=1.0)
        # Soft equality would admit this forge; exact-type must not.
        self.assertTrue(forged.proposal_revision == proposal.revision)
        self.assertIs(type(forged.proposal_revision), float)
        self.assertIs(type(proposal.revision), int)
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            verify_and_seal_budget_activity(
                self.ws, forged, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(
            str(ctx.exception),
            "binding proposal_revision mismatch; revision bump requires fresh review",
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertNotIn("/", str(ctx.exception))
        self._assert_amount_free_exception(ctx.exception)

    def test_derive_refuses_binding_proposal_revision_float_amount_free(
        self,
    ) -> None:
        from dataclasses import replace

        proposal, binding = self._prepare_approve_and_promote()
        forged = replace(binding, proposal_revision=True)
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            derive_budget_activity_state(
                self.ws, forged, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(
            str(ctx.exception),
            "binding proposal_revision mismatch; revision bump requires fresh review",
        )
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
        self.assertNotIn("/", str(ctx.exception))
        self._assert_amount_free_exception(ctx.exception)

    def test_recheck_after_digest_wrong_type_fails_closed(self) -> None:
        """Exact-type: non-str after_digest must not soft-match via str()."""
        self._prepare_approve_and_promote()
        ok, reason = _recheck_live_after_under_lease(
            self.ws,
            completed_body={"after_digest": 1},
            byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
        )
        self.assertFalse(ok)
        self.assertEqual(
            reason, "promote after_digest type mismatch; refuse Outcome Check"
        )
        self.assertNotIn("/", reason or "")

    def test_promote_trail_ordering_refusal_matches_by_identity(self) -> None:
        """Residual (a): identity match — str-sniff fallback must fail this pin.

        Mutation pin: replacing ``args[0] == PROMOTE_TRAIL_ORDERING_REFUSED``
        with ``PROMOTE_TRAIL_ORDERING_REFUSED in str(exc)`` admits a prefixed
        message that is not the fixed constant.
        """
        exact = OnlyWhenApproveError(PROMOTE_TRAIL_ORDERING_REFUSED)
        self.assertTrue(_is_promote_trail_ordering_refusal(exact))
        self.assertIs(exact.args[0], PROMOTE_TRAIL_ORDERING_REFUSED)
        prefixed = OnlyWhenApproveError(
            "note: " + PROMOTE_TRAIL_ORDERING_REFUSED
        )
        self.assertIn(PROMOTE_TRAIL_ORDERING_REFUSED, str(prefixed))
        self.assertFalse(_is_promote_trail_ordering_refusal(prefixed))
        other = OnlyWhenApproveError("unrelated promote lookup refusal")
        self.assertFalse(_is_promote_trail_ordering_refusal(other))

    def test_seal_and_derive_refuse_now_unix_bool_amount_free(self) -> None:
        """Residual (d): public derive/verify refuse now_unix=True (exact-int)."""
        proposal, binding = self._prepare_approve_and_promote()
        with self.assertRaises(OnlyWhenActivityError) as seal_ctx:
            verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=True  # type: ignore[arg-type]
            )
        self.assertEqual(str(seal_ctx.exception), "now_unix must be a JSON integer")
        self.assertIsNone(seal_ctx.exception.__cause__)
        self.assertIsNone(seal_ctx.exception.__context__)
        self.assertNotIn("/", str(seal_ctx.exception))
        self._assert_amount_free_exception(seal_ctx.exception)

        with self.assertRaises(OnlyWhenActivityError) as derive_ctx:
            derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=True  # type: ignore[arg-type]
            )
        self.assertEqual(str(derive_ctx.exception), "now_unix must be a JSON integer")
        self.assertIsNone(derive_ctx.exception.__cause__)
        self.assertIsNone(derive_ctx.exception.__context__)
        self.assertNotIn("/", str(derive_ctx.exception))
        self._assert_amount_free_exception(derive_ctx.exception)

        with self.assertRaises(OnlyWhenActivityError) as float_ctx:
            verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=1.0  # type: ignore[arg-type]
            )
        self.assertEqual(str(float_ctx.exception), "now_unix must be a JSON integer")

    def test_seal_and_derive_live_input_sha256_wrong_type_reconciles(
        self,
    ) -> None:
        """P3-3: non-str live_input_sha256 must not AttributeError after promote.

        After a complete promote trail, seal/derive return executed /
        outcome_unknown + reconcile — never raise, never mint verified.
        Mutation pin: bare ``binding.live_input_sha256.lower()`` raises.
        """
        from dataclasses import replace

        proposal, binding = self._prepare_approve_and_promote()
        forged = replace(binding, live_input_sha256=1)
        self.assertIs(type(forged.live_input_sha256), int)

        view = verify_and_seal_budget_activity(
            self.ws, forged, proposal, now_unix=NOW_UNIX + 20
        )
        derived = derive_budget_activity_state(
            self.ws, forged, proposal, now_unix=NOW_UNIX + 20
        )

        self.assertIn(
            view.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))
        self.assertNotEqual(view.state, ACTIVITY_STATE_VERIFIED)

        self.assertIn(
            derived.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        self.assertTrue(derived.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(derived))
        self.assertNotEqual(derived.state, ACTIVITY_STATE_VERIFIED)

    def test_outcome_check_binds_seal_schema_v2_canonical(self) -> None:
        """#140 Outcome Check must require #134 seal schema v2 + full canonical.

        Prepare writes schema_version=2 with ``proposal_canonical_sha256`` over
        every ``Proposal.to_dict()`` field. Live verify still seals when the
        caller proposal matches; rewriting a non-money field covered only by
        that full canonical (``expires_at_unix``) refuses amount-free and never
        mints verified. Dropping the schema v2 / canonical gate would admit
        this path.
        """
        from runspecimen.hashutil import canonical_json_bytes, sha256_bytes

        proposal, binding = self._prepare_approve_and_promote()
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        seal = json.loads(seal_path.read_text(encoding="utf-8"))
        self.assertEqual(CURRENT_PROPOSAL_SEAL_SCHEMA_VERSION, 2)
        self.assertEqual(seal["schema_version"], 2)
        expected_doc = proposal_seal_document(proposal)
        self.assertEqual(expected_doc["schema_version"], 2)
        self.assertEqual(
            seal["proposal_canonical_sha256"],
            expected_doc["proposal_canonical_sha256"],
        )
        self.assertEqual(
            seal["proposal_canonical_sha256"],
            sha256_bytes(canonical_json_bytes(proposal.to_dict())),
        )
        # Happy path still seals under the v2 trailing-trail contract.
        sealed = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertEqual(sealed.state, ACTIVITY_STATE_VERIFIED)
        self.assertTrue(activity_state_is_verified(sealed))

        # Non-money field rewrite (expiry) must refuse via full canonical bind.
        raw = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw["target"] = {
            "path": proposal.target.path,
            "sha256": proposal.target.sha256,
        }
        raw["canonical_arguments"] = dict(proposal.canonical_arguments)
        raw["proposal_id"] = proposal.proposal_id
        raw["revision"] = proposal.revision
        raw["expires_at_unix"] = int(proposal.expires_at_unix) + 1
        changed = parse_proposal(raw)
        self.assertEqual(changed.proposal_id, proposal.proposal_id)
        self.assertEqual(changed.revision, proposal.revision)
        self.assertEqual(
            changed.canonical_arguments.get("limit_eur_after"),
            proposal.canonical_arguments.get("limit_eur_after"),
        )
        self.assertNotEqual(changed.expires_at_unix, proposal.expires_at_unix)
        self.assertNotEqual(
            sha256_bytes(canonical_json_bytes(changed.to_dict())),
            seal["proposal_canonical_sha256"],
        )
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            verify_and_seal_budget_activity(
                self.ws, binding, changed, now_unix=NOW_UNIX + 20
            )
        self.assertIn("approval-bound seal", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)

    def test_changed_money_cannot_seal_verified(self) -> None:
        # P1: Activity must bind to approval-bound canonical arguments.
        proposal, binding = self._prepare_approve_and_promote()
        # Same id/revision/target as the approved proposal; only money changes.
        raw = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw["target"] = {
            "path": proposal.target.path,
            "sha256": proposal.target.sha256,
        }
        args = dict(proposal.canonical_arguments)
        args["limit_eur_after"] = "99.00"
        args["planned_annual_total_eur_after"] = "1264.00"
        raw["canonical_arguments"] = args
        raw["proposal_id"] = proposal.proposal_id
        raw["revision"] = proposal.revision
        changed = parse_proposal(raw)
        self.assertEqual(changed.proposal_id, proposal.proposal_id)
        self.assertEqual(changed.revision, proposal.revision)
        self.assertEqual(changed.target.sha256, proposal.target.sha256)
        self.assertNotEqual(
            changed.canonical_arguments.get("limit_eur_after"),
            proposal.canonical_arguments.get("limit_eur_after"),
        )
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            verify_and_seal_budget_activity(
                self.ws, binding, changed, now_unix=NOW_UNIX + 20
            )
        self.assertIn("approval-bound seal", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)
        derived = derive_budget_activity_state(
            self.ws, binding, changed, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(derived.state, ACTIVITY_STATE_VERIFIED)
        self.assertFalse(activity_state_is_verified(derived))

    def test_expired_approval_does_not_hide_executed_or_unknown(self) -> None:
        # P2: TTL expiry after promote must not rewrite to awaiting_auth.
        proposal, binding = self._prepare_approve_and_promote()
        expired = NOW_UNIX + 3601
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=expired
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(derived.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(derived))

        # Started-only trail remains outcome_unknown under expiry.
        class _FakeRec:
            def __init__(self, event_hash: str) -> None:
                self.event_hash = event_hash

        with patch(
            "runspecimen.onlywhen_activity._approve._promote_events_from_seal_and_log",
            return_value=(_FakeRec("a" * 64), None),
        ):
            unknown = derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=expired
            )
        self.assertEqual(unknown.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertTrue(unknown.needs_reconciliation)

    def test_failed_phase_is_not_awaiting_auth(self) -> None:
        # P2: failed/abandoned must not fall through to awaiting_auth.
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        contract = load_contract(contract_path)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        from runspecimen.state import update_state

        update_state(state_dir, phase="failed", run_result="failed")
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_FAILED)
        self.assertNotEqual(derived.state, ACTIVITY_STATE_AWAITING_AUTH)

    def test_wrong_before_digest_never_seals_verified(self) -> None:
        # P2: matching after_digest with forged before_digest must not verify.
        # Use real promote event hashes so engine trailing-trail verification
        # still passes; only the forged before_digest must force reconcile
        # (Astra run19 — fake hashes would mask a removed before_digest check).
        from runspecimen.certificate import load_certificate
        from runspecimen.onlywhen_activity import (
            _bound_promote_is_engine_trailing_trail,
        )
        from runspecimen.onlywhen_approve import lookup_promote_events_for_binding

        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        approval = latest_approval_event(state_dir)
        self.assertIsNotNone(approval)
        real_started, real_completed = lookup_promote_events_for_binding(
            self.ws, binding, now_unix=NOW_UNIX + 20
        )
        self.assertIsNotNone(real_started)
        self.assertIsNotNone(real_completed)
        seal_bytes_sha256 = _sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH)
        after_digest = _sha256_file(self.live_path)
        forged_before = "0" * 64
        self.assertNotEqual(forged_before, binding.live_input_sha256.lower())
        body = {
            "campaign_id": contract.campaign_id,
            "run_id": contract.run_id,
            "approval_event_hash": str(approval.event_hash),
            "proposal_id": binding.proposal_id,
            "proposal_revision": binding.proposal_revision,
            "contract_hash": binding.contract_hash.lower(),
            "proposal_seal_sha256": seal_bytes_sha256,
            "before_digest": forged_before,
            "after_digest": after_digest,
        }

        class _ForgedBodyRec:
            def __init__(self, real, body: dict) -> None:
                self.event_hash = real.event_hash
                self.body = body
                self.prev_hash = getattr(real, "prev_hash", "")

        started = _ForgedBodyRec(real_started, dict(body))
        completed = _ForgedBodyRec(real_completed, dict(body))
        cert = load_certificate(state_dir)
        self.assertIsNotNone(cert)
        # Trail check must pass — refusal must be the forged before_digest.
        self.assertTrue(
            _bound_promote_is_engine_trailing_trail(
                state_dir, cert, started=started, completed=completed
            )
        )
        with patch(
            "runspecimen.onlywhen_activity.lookup_promote_events_for_binding",
            return_value=(started, completed),
        ):
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertNotEqual(view.state, ACTIVITY_STATE_VERIFIED)
        self.assertFalse(activity_state_is_verified(view))
        self.assertTrue(view.needs_reconciliation)

    def test_reversed_promote_pair_not_clean_executed(self) -> None:
        # P2: completed-before-started must not derive as clean executed.
        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        approval = latest_approval_event(state_dir)
        self.assertIsNotNone(approval)
        seal_bytes_sha256 = _sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH)
        body = {
            "campaign_id": contract.campaign_id,
            "run_id": contract.run_id,
            "approval_event_hash": str(approval.event_hash),
            "proposal_id": binding.proposal_id,
            "proposal_revision": binding.proposal_revision,
            "contract_hash": binding.contract_hash.lower(),
            "proposal_seal_sha256": seal_bytes_sha256,
            "before_digest": binding.live_input_sha256.lower(),
            "after_digest": _sha256_file(self.live_path),
        }
        log = EventLog.for_state_dir(state_dir)
        # Append reversed extras after the real trail → invalid ordering.
        log.append(PROMOTE_COMPLETED_EVENT, dict(body))
        log.append(PROMOTE_STARTED_EVENT, dict(body))
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTED, False),
        )
        self.assertTrue(derived.needs_reconciliation)

    def test_malformed_certificate_reconciles(self) -> None:
        # P3: garbage certificate.json must not raise JSONDecodeError.
        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        cert_path = state_dir / "certificate.json"
        cert_path.write_text("{", encoding="utf-8")
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(view.state, ACTIVITY_STATE_VERIFIED)
        self.assertFalse(activity_state_is_verified(view))
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)


class OnlyWhenActivityAstraRun10Tests(_OnlyWhenActivityWorkspace):
    """Regressions for Codex Astra run10 DO-NOT-SHIP on #136."""

    def test_issue_live_verify_grant_refuses_out_of_band(self) -> None:
        # P3 residual: ungated grant issuer + docstring overclaim.
        # Direct / impostor callers must not obtain a live verify grant.
        import runspecimen.onlywhen_budget as budget_mod

        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            budget_mod._issue_live_verify_grant()
        self.assertRegex(
            str(ctx.exception).lower(),
            r"live verify grant|verify_and_seal_budget_activity",
        )

        def verify_and_seal_budget_activity() -> object:
            # Same name, wrong module file — must still refuse.
            return budget_mod._issue_live_verify_grant()

        with self.assertRaises(OnlyWhenBudgetError) as impostor_ctx:
            verify_and_seal_budget_activity()
        self.assertRegex(
            str(impostor_ctx.exception).lower(),
            r"live verify grant|verify_and_seal_budget_activity",
        )

        # Out-of-band grant must not unlock mint with invented digests.
        with self.assertRaises(OnlyWhenBudgetError):
            budget_mod._mint_live_outcome_token(object())

    def test_issue_live_verify_grant_refuses_spoofed_name_and_filename(self) -> None:
        # Astra P2-1: code-object identity gate — matching co_name + path
        # suffix must not mint a live grant.
        import importlib.util
        import runspecimen.onlywhen_budget as budget_mod
        import textwrap

        spoof_dir = self.ws / "spoof_pkg"
        spoof_dir.mkdir()
        spoof_path = spoof_dir / "onlywhen_activity.py"
        spoof_path.write_text(
            textwrap.dedent(
                """\
                def verify_and_seal_budget_activity():
                    import runspecimen.onlywhen_budget as budget_mod
                    return budget_mod._issue_live_verify_grant()
                """
            ),
            encoding="utf-8",
        )
        spec = importlib.util.spec_from_file_location(
            "spoof_onlywhen_activity", spoof_path
        )
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertTrue(
            mod.verify_and_seal_budget_activity.__code__.co_filename.replace(
                "\\", "/"
            ).endswith("/onlywhen_activity.py")
        )
        self.assertEqual(
            mod.verify_and_seal_budget_activity.__code__.co_name,
            "verify_and_seal_budget_activity",
        )
        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            mod.verify_and_seal_budget_activity()
        self.assertRegex(
            str(ctx.exception).lower(),
            r"live verify grant|verify_and_seal_budget_activity",
        )

    def test_mint_helpers_refuse_without_live_verify_grant(self) -> None:
        # P2-1: invented digests via moved helpers must not seal verified.
        import runspecimen.onlywhen_activity as activity_mod

        with self.assertRaises(OnlyWhenBudgetError) as ctx:
            activity_mod._mint_live_outcome_check_success(
                live_verify_grant=object(),
                proposal_id="prop-budget-subs-limit",
                verify_receipt_sha256="c" * 64,
                promote_completed_event_hash="d" * 64,
                contract_hash="e" * 64,
                campaign_id=DEFAULT_CAMPAIGN_ID,
                run_id=DEFAULT_RUN_ID,
            )
        self.assertRegex(str(ctx.exception).lower(), r"live|grant|invented")

        # Missing grant kwarg must not be callable as the old signature.
        with self.assertRaises(TypeError):
            activity_mod._mint_live_outcome_check_success(  # type: ignore[call-arg]
                proposal_id="prop-budget-subs-limit",
                verify_receipt_sha256="c" * 64,
                promote_completed_event_hash="d" * 64,
                contract_hash="e" * 64,
                campaign_id=DEFAULT_CAMPAIGN_ID,
                run_id=DEFAULT_RUN_ID,
            )

    def test_live_sealed_view_replace_and_unregistered_seal_type(self) -> None:
        # P3: genuine sealed-view replace + empty real seal type refuse.
        import dataclasses

        proposal, binding = self._prepare_approve_and_promote()
        sealed = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(activity_state_is_verified(sealed))

        with self.assertRaises(OnlyWhenBudgetError):
            dataclasses.replace(sealed, proposal_id="forged-other-id")

        real_seal = sealed._outcome_seal
        forged_empty = type(real_seal)()
        with self.assertRaises(OnlyWhenBudgetError) as seal_ctx:
            ActivityView(
                schema_version=sealed.schema_version,
                proposal_id=sealed.proposal_id,
                state=ACTIVITY_STATE_VERIFIED,
                verified=True,
                card_opened=True,
                contract_version=sealed.contract_version,
                verify_receipt_sha256=sealed.verify_receipt_sha256,
                promote_completed_event_hash=sealed.promote_completed_event_hash,
                contract_hash=sealed.contract_hash,
                campaign_id=sealed.campaign_id,
                run_id=sealed.run_id,
                _outcome_seal=forged_empty,
            )
        self.assertIn("sealed", str(seal_ctx.exception).lower())
        # Original live-sealed view remains verified.
        self.assertTrue(activity_state_is_verified(sealed))

    def test_stale_contract_binding_is_not_authorized(self) -> None:
        # P2-2: prepare at expiry-600 then expiry-590; approve only second.
        proposal = self._proposal_for_live_budget()
        expires = int(proposal.expires_at_unix)
        binding_a = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=expires - 600
        )
        hash_a = binding_a.contract_hash.lower()
        binding_b = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=expires - 590
        )
        hash_b = binding_b.contract_hash.lower()
        self.assertNotEqual(hash_a, hash_b)
        self.assertEqual(binding_a.proposal_seal_sha256, binding_b.proposal_seal_sha256)

        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(expires - 590))
        derived = derive_budget_activity_state(
            self.ws, binding_a, proposal, now_unix=expires - 580
        )
        self.assertNotEqual(derived.state, ACTIVITY_STATE_AUTHORIZED)
        self.assertFalse(activity_state_is_verified(derived))
        # Must not advertise the stale binding's contract hash as authorized.
        if derived.contract_hash is not None:
            self.assertNotEqual(
                (derived.state, derived.contract_hash.lower()),
                (ACTIVITY_STATE_AUTHORIZED, hash_a),
            )

    def test_mismatched_after_digest_requires_reconciliation(self) -> None:
        # P2-3: started.after != completed.after (completed matches live).
        # Seal path keeps real promote event hashes so trailing-trail
        # verification passes; only the after_digest mismatch must reconcile
        # (Astra run19 — fake hashes would mask a removed pair-equality check).
        from runspecimen.certificate import load_certificate
        from runspecimen.onlywhen_activity import (
            _bound_promote_is_engine_trailing_trail,
        )
        from runspecimen.onlywhen_approve import lookup_promote_events_for_binding

        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        real_started, real_completed = lookup_promote_events_for_binding(
            self.ws, binding, now_unix=NOW_UNIX + 20
        )
        self.assertIsNotNone(real_started)
        self.assertIsNotNone(real_completed)
        seal_bytes_sha256 = _sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH)

        class _ForgedBodyRec:
            def __init__(self, real, body: dict) -> None:
                self.event_hash = real.event_hash
                self.body = body
                self.prev_hash = getattr(real, "prev_hash", "")

        after_digest = _sha256_file(self.live_path)
        mismatched_started_after = "a" * 64
        self.assertNotEqual(mismatched_started_after, after_digest.lower())
        before = binding.live_input_sha256.lower()
        base = {
            "before_digest": before,
            "proposal_seal_sha256": seal_bytes_sha256,
        }
        started_body = {**base, "after_digest": mismatched_started_after}
        completed_body = {**base, "after_digest": after_digest}
        started = _ForgedBodyRec(real_started, started_body)
        completed = _ForgedBodyRec(real_completed, completed_body)
        with patch(
            "runspecimen.onlywhen_activity._approve._promote_events_from_seal_and_log",
            return_value=(started, completed),
        ):
            derived = derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(derived.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(derived.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(derived))

        cert = load_certificate(state_dir)
        self.assertIsNotNone(cert)
        # Trail check must pass — refusal must be the after_digest mismatch.
        self.assertTrue(
            _bound_promote_is_engine_trailing_trail(
                state_dir, cert, started=started, completed=completed
            )
        )
        with patch(
            "runspecimen.onlywhen_activity.lookup_promote_events_for_binding",
            return_value=(started, completed),
        ):
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

    def test_unavailable_event_log_after_promote_reconciles(self) -> None:
        # P2-4: lookup failure with postflighted must not be clean executing.
        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        from runspecimen.state import update_state

        update_state(state_dir, phase="postflighted")
        with patch(
            "runspecimen.onlywhen_activity._approve._promote_events_from_seal_and_log",
            side_effect=OnlyWhenApproveError("event log chain invalid before promote"),
        ):
            derived = derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertTrue(derived.needs_reconciliation)
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTING, False),
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)

    def test_cleanup_pending_requires_reconciliation(self) -> None:
        # P3: cleanup_pending (lease held) must not be clean awaiting_auth.
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        contract = load_contract(contract_path)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        from runspecimen.state import update_state

        update_state(state_dir, phase="cleanup_pending", cleanup_confirmed=False)
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertTrue(derived.needs_reconciliation)
        self.assertNotEqual(derived.state, ACTIVITY_STATE_AWAITING_AUTH)

    def test_malformed_state_json_array_reconciles(self) -> None:
        # P3: state.json '[]' must not raise AttributeError past Outcome Check.
        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        (state_dir / "state.json").write_text("[]", encoding="utf-8")
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertTrue(derived.needs_reconciliation)


class OnlyWhenActivityAstraFindings11Tests(_OnlyWhenActivityWorkspace):
    """Regressions for all 11 Codex Astra QA findings (8 P2 + 3 P3) on #136."""

    def test_p2_2_fresh_prepare_is_awaiting_auth_not_unknown(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_AWAITING_AUTH)
        self.assertFalse(derived.needs_reconciliation)
        self.assertNotEqual(derived.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)

    def test_p2_3_expired_or_stale_target_not_authorized(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))

        # Changed live target digest after approval — execution would refuse.
        shutil.copy2(self.ws / DEFAULT_BUDGET_AFTER_RELPATH, self.live_path)
        stale = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertNotEqual(stale.state, ACTIVITY_STATE_AUTHORIZED)
        self.assertEqual(stale.state, ACTIVITY_STATE_CONFLICTED)

        # Explicit proposal/binding expiry must not display authorized either.
        with patch(
            "runspecimen.onlywhen_activity._approve._require_valid_approval",
            return_value={"confirm_channel": binding.approval_method},
        ):
            expired = derive_budget_activity_state(
                self.ws,
                binding,
                proposal,
                now_unix=binding.expires_at_unix + 1,
            )
        self.assertNotEqual(expired.state, ACTIVITY_STATE_AUTHORIZED)
        self.assertEqual(expired.state, ACTIVITY_STATE_EXPIRED)

    def test_p2_4_unreadable_contract_after_promote_reconciles(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        (self.ws / DEFAULT_CONTRACT_RELPATH).write_text("{", encoding="utf-8")
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_AWAITING_AUTH, False),
        )
        self.assertTrue(derived.needs_reconciliation)
        self.assertIn(
            derived.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )

    def test_p2_4_unreadable_seal_after_promote_reconciles(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        (self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH).write_text("{", encoding="utf-8")
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_AWAITING_AUTH, False),
        )
        self.assertTrue(derived.needs_reconciliation)
        self.assertIn(
            derived.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )

    def test_p2_5_corrupt_event_log_reconciles(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        log_path = state_dir / "events.jsonl"
        log_path.write_bytes(log_path.read_bytes()[:-20])
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(derived.needs_reconciliation)
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

    def test_p2_5_corrupt_approval_doc_reconciles(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        (state_dir / "approval.json").write_text("[]", encoding="utf-8")
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(derived.needs_reconciliation)
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

    def test_p2_6_approval_expiry_during_live_verify_reconciles(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        expired = NOW_UNIX + 3601
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=expired
        )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

        class _FakeRec:
            def __init__(self, event_hash: str) -> None:
                self.event_hash = event_hash
                self.body = {}

        with patch(
            "runspecimen.onlywhen_activity.lookup_promote_events_for_binding",
            side_effect=OnlyWhenApproveError("approval expired (stale)"),
        ):
            with patch(
                "runspecimen.onlywhen_activity._approve._promote_events_from_seal_and_log",
                return_value=(_FakeRec("a" * 64), None),
            ):
                unknown = verify_and_seal_budget_activity(
                    self.ws, binding, proposal, now_unix=expired
                )
        self.assertEqual(unknown.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertTrue(unknown.needs_reconciliation)

    def test_p2_7_provenance_and_certificate_io_reconcile(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        with patch(
            "runspecimen.onlywhen_activity.verify_run_receipt",
            side_effect=ProvenanceError("executable not found on PATH"),
        ):
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

        with patch(
            "runspecimen.onlywhen_activity.load_certificate",
            side_effect=PermissionError("certificate unreadable"),
        ):
            view2 = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view2.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view2.needs_reconciliation)

    def test_p2_8_promote_before_postflight_not_clean_in_derive(self) -> None:
        # Promote pair before postflight — verification reconciles; derive must too.
        proposal, binding = self._plant_promote_pair_before_postflight()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        approval = latest_approval_event(state_dir)
        self.assertIsNotNone(approval)
        with self._spy_engine_verify() as refusals:
            derived = derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self._assert_engine_refused_promote_ordering(refusals)
        self.assertEqual(derived.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(derived.needs_reconciliation)
        with self._spy_engine_verify() as refusals:
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self._assert_engine_refused_promote_ordering(refusals)
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)

    def test_p2_8_extra_event_after_promote_pair_not_clean_in_derive(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        log = EventLog.for_state_dir(state_dir)
        log.append("noise_after_promote", {"note": "extra"})
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTED, False),
        )
        self.assertTrue(derived.needs_reconciliation)

    def test_p3_1_transition_record_requires_contract_and_promote_identity(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        awaiting = activity_awaiting_auth(binding)
        other = activity_authorized(binding)
        # Force a different contract hash on the next view.
        from runspecimen.onlywhen_budget import ActivityView as AV
        from runspecimen.onlywhen_schemas import CURRENT_CONTRACT_VERSION as CV

        mismatched = AV(
            schema_version=other.schema_version,
            proposal_id=other.proposal_id,
            state=ACTIVITY_STATE_AUTHORIZED,
            verified=False,
            card_opened=True,
            contract_version=CV,
            contract_hash="f" * 64,
            campaign_id=DEFAULT_CAMPAIGN_ID,
            run_id=DEFAULT_RUN_ID,
        )
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            transition_record(awaiting, mismatched)
        self.assertIn("contract_hash", str(ctx.exception).lower())

        # Astra P3-2: legal executed→verified pair with differing completion
        # hashes must refuse on the identity-specific check (not a generic
        # illegal-transition for executed→executed).
        sealed = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertEqual(sealed.state, ACTIVITY_STATE_VERIFIED)
        other_exec = activity_executed(
            binding, promote_completed_event_hash="b" * 64
        )
        with self.assertRaises(OnlyWhenActivityError) as promote_ctx:
            transition_record(other_exec, sealed)
        self.assertIn(
            "promote_completed_event_hash",
            str(promote_ctx.exception).lower(),
        )
        self.assertNotIn(
            "illegal activity transition",
            str(promote_ctx.exception).lower(),
        )

    def test_p3_2_non_string_phase_reconciles(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        contract = load_contract(contract_path)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        (state_dir / "state.json").write_text(
            json.dumps({"phase": []}), encoding="utf-8"
        )
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertTrue(derived.needs_reconciliation)

        (state_dir / "state.json").write_text(
            json.dumps({"phase": {}}), encoding="utf-8"
        )
        derived2 = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertEqual(derived2.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertTrue(derived2.needs_reconciliation)

    def test_p3_3_non_hex_certificate_id_reconciles(self) -> None:
        """Short/non-hex receipt ids must hit the real length/hex gate.

        Keep the real certificate for trailing-trail verification so a
        removed hex-id gate cannot hide behind certificate_id mismatch in
        the trail helper (Astra run19). Only ``verify_run_receipt`` is
        stubbed; ``load_certificate`` and the live re-check stay real
        (Astra final-main P3-14).
        """
        from runspecimen.certificate import load_certificate
        from runspecimen.onlywhen_activity import (
            _bound_promote_is_engine_trailing_trail,
        )
        from runspecimen.onlywhen_approve import lookup_promote_events_for_binding

        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        started, completed = lookup_promote_events_for_binding(
            self.ws, binding, now_unix=NOW_UNIX + 20
        )
        self.assertIsNotNone(started)
        self.assertIsNotNone(completed)
        cert = load_certificate(state_dir)
        self.assertIsNotNone(cert)
        self.assertTrue(
            _bound_promote_is_engine_trailing_trail(
                state_dir, cert, started=started, completed=completed
            )
        )
        # #140 pin: non-hex right-length id; #136 also covers short/None ids.
        non_hex_id = "g" * 64
        self.assertEqual(len(non_hex_id), 64)
        self.assertTrue(
            any(ch not in "0123456789abcdef" for ch in non_hex_id.lower())
        )
        for bad_id in (non_hex_id, "a" * 63, None):
            with self.subTest(certificate_id=bad_id):
                with patch(
                    "runspecimen.onlywhen_activity.verify_run_receipt",
                    return_value={"ok": True, "certificate_id": bad_id},
                ) as engine_verify, patch.object(
                    activity_mod,
                    "_recheck_live_after_under_lease",
                    wraps=activity_mod._recheck_live_after_under_lease,
                ) as recheck:
                    view = verify_and_seal_budget_activity(
                        self.ws, binding, proposal, now_unix=NOW_UNIX + 20
                    )
                engine_verify.assert_called_once()
                # Length/hex gate refuses before the pre-mint re-check.
                recheck.assert_not_called()
                self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
                self.assertTrue(view.needs_reconciliation)
                self.assertFalse(activity_state_is_verified(view))


class OnlyWhenActivityAstraRun17Tests(_OnlyWhenActivityWorkspace):
    """Regressions for Codex Astra run17 DO-NOT-SHIP findings on #136."""

    def test_p2_1_postflight_before_promote_is_executing_not_unknown(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        preflight(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        run_contract(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        postflight(contract_path=contract_path, workspace=self.ws)
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_EXECUTING)
        self.assertFalse(derived.needs_reconciliation)
        self.assertNotEqual(derived.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        # Promote-only resume → executed must be a legal transition.
        result = promote_authorized_budget_patch(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(result.promoted)
        executed = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 30
        )
        self.assertEqual(executed.state, ACTIVITY_STATE_EXECUTED)
        rec = transition_record(derived, executed)
        self.assertEqual(rec.from_state, ACTIVITY_STATE_EXECUTING)
        self.assertEqual(rec.to_state, ACTIVITY_STATE_EXECUTED)

    def test_p2_2_expired_approval_is_expired_not_awaiting_auth(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        authorized = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertEqual(authorized.state, ACTIVITY_STATE_AUTHORIZED)
        expired = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 3600
        )
        self.assertEqual(expired.state, ACTIVITY_STATE_EXPIRED)
        self.assertNotEqual(expired.state, ACTIVITY_STATE_AWAITING_AUTH)
        # authorized → expired is legal (unlike authorized → awaiting_auth).
        rec = transition_record(authorized, expired)
        self.assertEqual(rec.to_state, ACTIVITY_STATE_EXPIRED)
        with self.assertRaises(OnlyWhenActivityError):
            assert_activity_transition_allowed(
                ACTIVITY_STATE_AUTHORIZED, ACTIVITY_STATE_AWAITING_AUTH
            )
        # Both proposal and approval deadlines passed still yield expired.
        both = derive_budget_activity_state(
            self.ws,
            binding,
            proposal,
            now_unix=max(binding.expires_at_unix, proposal.expires_at_unix) + 1,
        )
        self.assertEqual(both.state, ACTIVITY_STATE_EXPIRED)

    def test_p2_3_contract_trailing_newline_keeps_completed(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        contract_path.write_bytes(contract_path.read_bytes() + b"\n")
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_AWAITING_AUTH, False),
        )
        self.assertTrue(derived.needs_reconciliation)
        self.assertIn(
            derived.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertIn(
            view.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        self.assertFalse(activity_state_is_verified(view))

    def test_p2_3_malformed_seal_keeps_completed_without_raise(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        (self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH).write_text("{", encoding="utf-8")
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(derived.needs_reconciliation)
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertIn(
            view.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )

    def test_p2_3_malformed_contract_keeps_completed_without_raise(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        (self.ws / DEFAULT_CONTRACT_RELPATH).write_text("{", encoding="utf-8")
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(derived.needs_reconciliation)
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(view.needs_reconciliation)

    def test_p2_4_provenance_path_escape_overflow_reconcile(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        with patch(
            "runspecimen.onlywhen_approve.hash_source",
            side_effect=ProvenanceError("source roots unavailable"),
        ):
            derived = derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertTrue(derived.needs_reconciliation)
        self.assertIn(
            derived.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertIn(
            view.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )

        with patch(
            "runspecimen.onlywhen_activity._approve._promote_events_from_seal_and_log",
            side_effect=PathEscapeError("refusing to follow a symlink: events"),
        ):
            derived_pe = derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(derived_pe.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertTrue(derived_pe.needs_reconciliation)

        with patch(
            "runspecimen.onlywhen_activity.lookup_promote_events_for_binding",
            side_effect=PathEscapeError("refusing to follow a symlink: events"),
        ):
            with patch(
                "runspecimen.onlywhen_activity._approve._promote_events_from_seal_and_log",
                side_effect=PathEscapeError("refusing lock I/O"),
            ):
                view_pe = verify_and_seal_budget_activity(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 20
                )
        self.assertTrue(view_pe.needs_reconciliation)

        with patch(
            "runspecimen.onlywhen_activity._approve._promote_events_from_seal_and_log",
            side_effect=OverflowError("cannot convert float infinity to integer"),
        ):
            derived_ov = derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(derived_ov.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertTrue(derived_ov.needs_reconciliation)

    def test_p2_5_final_lease_io_failure_reconciles(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        with patch(
            "runspecimen.onlywhen_activity.hold_workspace_lease",
            side_effect=PermissionError("execution.lock unreadable"),
        ):
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

        with patch(
            "runspecimen.onlywhen_activity.hold_workspace_lease",
            side_effect=PathEscapeError("refusing lock target I/O"),
        ):
            view2 = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view2.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view2.needs_reconciliation)

    def test_p3_1_verified_transition_requires_all_identities(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        sealed = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(activity_state_is_verified(sealed))
        bare_executed = ActivityView(
            schema_version=sealed.schema_version,
            proposal_id=sealed.proposal_id,
            state=ACTIVITY_STATE_EXECUTED,
            verified=False,
            card_opened=True,
            needs_reconciliation=False,
            contract_version=sealed.contract_version,
        )
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            transition_record(bare_executed, sealed)
        self.assertRegex(
            str(ctx.exception).lower(),
            r"contract_hash|promote_completed_event_hash|campaign_id|run_id",
        )
        # Conflicting run_id on the previous executed view must refuse.
        wrong_prev = ActivityView(
            schema_version=sealed.schema_version,
            proposal_id=sealed.proposal_id,
            state=ACTIVITY_STATE_EXECUTED,
            verified=False,
            card_opened=True,
            needs_reconciliation=False,
            contract_version=sealed.contract_version,
            contract_hash=sealed.contract_hash,
            campaign_id=sealed.campaign_id,
            run_id="other-run",
            promote_completed_event_hash=sealed.promote_completed_event_hash,
        )
        with self.assertRaises(OnlyWhenActivityError) as run_ctx:
            transition_record(wrong_prev, sealed)
        self.assertIn("run_id", str(run_ctx.exception).lower())

    def test_p3_3_transition_invariants_and_no_previous_verified(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        sealed = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            transition_record(None, sealed)
        self.assertRegex(str(ctx.exception).lower(), r"proposed|verified")
        with self.assertRaises(OnlyWhenActivityError):
            ActivityTransition(
                schema_version=CURRENT_ACTIVITY_SCHEMA_VERSION,
                proposal_id=sealed.proposal_id,
                from_state=ACTIVITY_STATE_PROPOSED,
                to_state=ACTIVITY_STATE_VERIFIED,
                verified=True,
                needs_reconciliation=False,
                contract_version=sealed.contract_version,
            )
        with self.assertRaises(OnlyWhenActivityError):
            ActivityTransition(
                schema_version=CURRENT_ACTIVITY_SCHEMA_VERSION,
                proposal_id=sealed.proposal_id,
                from_state=ACTIVITY_STATE_EXECUTING,
                to_state=ACTIVITY_STATE_OUTCOME_UNKNOWN,
                verified=False,
                needs_reconciliation=False,
                contract_version=sealed.contract_version,
            )

    def test_p3_4_invalid_clock_refused_by_derive(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        for bad in (-1, True):
            with self.assertRaises(OnlyWhenActivityError) as ctx:
                derive_budget_activity_state(
                    self.ws, binding, proposal, now_unix=bad  # type: ignore[arg-type]
                )
            self.assertIn("now_unix", str(ctx.exception).lower())
            with self.assertRaises(OnlyWhenActivityError):
                verify_and_seal_budget_activity(
                    self.ws, binding, proposal, now_unix=bad  # type: ignore[arg-type]
                )


class OnlyWhenActivityAstraRun18Tests(_OnlyWhenActivityWorkspace):
    """Regressions for Codex Astra run18 DO-NOT-SHIP findings on #136."""

    def test_p2_1_contract_run_id_drift_keeps_completed(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        doc = json.loads(contract_path.read_text(encoding="utf-8"))
        doc["run_id"] = "drifted-run-id"
        contract_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_AWAITING_AUTH, False),
        )
        self.assertTrue(derived.needs_reconciliation)
        self.assertIn(
            derived.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

    def test_p2_1_contract_campaign_id_drift_keeps_completed(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        doc = json.loads(contract_path.read_text(encoding="utf-8"))
        doc["campaign_id"] = "drifted-campaign"
        contract_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_AWAITING_AUTH, False),
        )
        self.assertTrue(derived.needs_reconciliation)
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

    def test_p2_2_proposal_seal_byte_drift_keeps_completed(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        seal_path.write_bytes(seal_path.read_bytes() + b"\n")
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_AWAITING_AUTH, False),
        )
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTING, False),
        )
        self.assertTrue(derived.needs_reconciliation)
        self.assertIn(
            derived.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertIn(
            view.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        self.assertFalse(activity_state_is_verified(view))

    def test_p2_3_postflight_expired_cannot_resume_is_expired(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        preflight(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        run_contract(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        postflight(contract_path=contract_path, workspace=self.ws)
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 3600
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_EXPIRED)
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTING, False),
        )

    def test_p2_3_postflight_live_drift_cannot_resume_is_conflicted(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        preflight(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        run_contract(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        postflight(contract_path=contract_path, workspace=self.ws)
        self.live_path.write_text('{"broken": true}\n', encoding="utf-8")
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_CONFLICTED)
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTING, False),
        )

    def test_p2_4_lost_approval_evidence_not_awaiting_auth(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        authorized = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertEqual(authorized.state, ACTIVITY_STATE_AUTHORIZED)
        contract = load_contract(contract_path)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        (state_dir / "approval.json").unlink()
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(derived.state, ACTIVITY_STATE_AWAITING_AUTH)
        self.assertEqual(derived.state, ACTIVITY_STATE_CONFLICTED)
        # authorized → conflicted is legal; authorized → awaiting_auth is not.
        rec = transition_record(authorized, derived)
        self.assertEqual(rec.to_state, ACTIVITY_STATE_CONFLICTED)
        with self.assertRaises(OnlyWhenActivityError):
            assert_activity_transition_allowed(
                ACTIVITY_STATE_AUTHORIZED, ACTIVITY_STATE_AWAITING_AUTH
            )

    def test_p2_5_filesystem_exceptions_reconcile(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        for exc in (
            IsADirectoryError("contract is a directory"),
            FileNotFoundError("contract missing"),
            PermissionError("contract unreadable"),
        ):
            with patch(
                "runspecimen.onlywhen_activity._approve._read_leaf_bytes_dirfd",
                side_effect=exc,
            ):
                derived = derive_budget_activity_state(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 20
                )
                view = verify_and_seal_budget_activity(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 20
                )
            self.assertTrue(derived.needs_reconciliation)
            self.assertTrue(view.needs_reconciliation)
            self.assertNotEqual(
                (derived.state, derived.needs_reconciliation),
                (ACTIVITY_STATE_AWAITING_AUTH, False),
            )

    def test_p2_6_deeply_nested_evidence_json_reconciles(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        deep_obj = '{"a":1}'
        for _ in range(70):
            deep_obj = '{"n":' + deep_obj + "}"
        (state_dir / "certificate.json").write_text(deep_obj, encoding="utf-8")
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

        deep = "1"
        for _ in range(70):
            deep = "[" + deep + "]"
        (self.ws / DEFAULT_CONTRACT_RELPATH).write_text(deep, encoding="utf-8")
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        view2 = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(derived.needs_reconciliation)
        self.assertTrue(view2.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view2))

    def test_p2_7_lease_metadata_failure_releases_lock(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        import runspecimen.lease as lease_mod
        from runspecimen.lease import Lease

        original = lease_mod.atomic_write_json

        def _boom(*_args, **_kwargs):
            raise OSError("lease metadata write failed")

        lease_mod.atomic_write_json = _boom  # type: ignore[assignment]
        try:
            ok, reason = _recheck_live_after_under_lease(
                self.ws,
                completed_body={"after_digest": "a" * 64},
                byte_limit=1_000_000,
            )
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        finally:
            lease_mod.atomic_write_json = original
        self.assertFalse(ok)
        self.assertIn("refused", (reason or "").lower())
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        probe = Lease.for_workspace(self.ws, holder="run18-probe")
        self.assertFalse(probe.is_locked_by_other())

    def test_p3_1_bare_verified_transition_requires_seal(self) -> None:
        import dataclasses

        # Residual P3: boolean / invented seal must not forge verified.
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            ActivityTransition(
                schema_version=CURRENT_ACTIVITY_SCHEMA_VERSION,
                proposal_id="prop-budget-subs-limit",
                from_state=ACTIVITY_STATE_EXECUTED,
                to_state=ACTIVITY_STATE_VERIFIED,
                verified=True,
                needs_reconciliation=False,
                contract_version=1,
            )
        self.assertIn("seal", str(ctx.exception).lower())
        with self.assertRaises(OnlyWhenActivityError) as bool_ctx:
            ActivityTransition(
                schema_version=CURRENT_ACTIVITY_SCHEMA_VERSION,
                proposal_id="prop-budget-subs-limit",
                from_state=ACTIVITY_STATE_EXECUTED,
                to_state=ACTIVITY_STATE_VERIFIED,
                verified=True,
                needs_reconciliation=False,
                contract_version=1,
                _sealed_verified=True,  # type: ignore[arg-type]
            )
        self.assertIn("seal", str(bool_ctx.exception).lower())
        with self.assertRaises(OnlyWhenActivityError) as fake_ctx:
            ActivityTransition(
                schema_version=CURRENT_ACTIVITY_SCHEMA_VERSION,
                proposal_id="prop-budget-subs-limit",
                from_state=ACTIVITY_STATE_EXECUTED,
                to_state=ACTIVITY_STATE_VERIFIED,
                verified=True,
                needs_reconciliation=False,
                contract_version=1,
                _sealed_verified=object(),
            )
        self.assertIn("seal", str(fake_ctx.exception).lower())

        unsealed = ActivityTransition(
            schema_version=CURRENT_ACTIVITY_SCHEMA_VERSION,
            proposal_id="prop-budget-subs-limit",
            from_state=ACTIVITY_STATE_EXECUTING,
            to_state=ACTIVITY_STATE_EXECUTED,
            verified=False,
            needs_reconciliation=False,
            contract_version=1,
        )
        self.assertFalse(unsealed.to_dict()["marks_activity_verified"])
        with self.assertRaises(OnlyWhenActivityError) as replace_bool_ctx:
            dataclasses.replace(
                unsealed,
                from_state=ACTIVITY_STATE_EXECUTED,
                to_state=ACTIVITY_STATE_VERIFIED,
                verified=True,
                _sealed_verified=True,  # type: ignore[arg-type]
            )
        self.assertIn("seal", str(replace_bool_ctx.exception).lower())
        with self.assertRaises(OnlyWhenActivityError) as replace_fake_ctx:
            dataclasses.replace(
                unsealed,
                from_state=ACTIVITY_STATE_EXECUTED,
                to_state=ACTIVITY_STATE_VERIFIED,
                verified=True,
                _sealed_verified=object(),
            )
        self.assertIn("seal", str(replace_fake_ctx.exception).lower())

        # Sealed views can still serialize a verified transition.
        proposal, binding = self._prepare_approve_and_promote()
        sealed = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        executed = ActivityView(
            schema_version=sealed.schema_version,
            proposal_id=sealed.proposal_id,
            state=ACTIVITY_STATE_EXECUTED,
            verified=False,
            card_opened=True,
            needs_reconciliation=False,
            contract_version=sealed.contract_version,
            contract_hash=sealed.contract_hash,
            campaign_id=sealed.campaign_id,
            run_id=sealed.run_id,
            promote_completed_event_hash=sealed.promote_completed_event_hash,
        )
        rec = transition_record(executed, sealed)
        self.assertTrue(rec.to_dict()["marks_activity_verified"])
        # Seal metadata is bound to transition identity: a live-minted seal
        # cannot re-bind onto a different proposal_id via replace.
        with self.assertRaises(OnlyWhenActivityError) as borrow_ctx:
            dataclasses.replace(
                unsealed,
                proposal_id="forged-other-proposal",
                from_state=ACTIVITY_STATE_EXECUTED,
                to_state=ACTIVITY_STATE_VERIFIED,
                verified=True,
                _sealed_verified=rec._sealed_verified,
            )
        self.assertIn("seal", str(borrow_ctx.exception).lower())

    def test_p3_2_promotion_recovery_from_outcome_unknown(self) -> None:
        assert_activity_transition_allowed(
            ACTIVITY_STATE_OUTCOME_UNKNOWN, ACTIVITY_STATE_EXECUTED
        )
        proposal, binding = self._prepare_approve_and_promote()
        unknown = activity_outcome_unknown(
            binding.proposal_id,
            contract_version=binding.contract_version,
            contract_hash=binding.contract_hash.lower(),
            campaign_id=DEFAULT_CAMPAIGN_ID,
            run_id=DEFAULT_RUN_ID,
        )
        executed = activity_executed(
            binding,
            promote_completed_event_hash="a" * 64,
            needs_reconciliation=False,
        )
        rec = transition_record(unknown, executed)
        self.assertEqual(rec.from_state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertEqual(rec.to_state, ACTIVITY_STATE_EXECUTED)

    def test_p3_3_malformed_lease_metadata_reconciles(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        import runspecimen.lease as lease_mod
        from runspecimen.lease import Lease

        original = lease_mod.atomic_write_json

        def _boom(*_args, **_kwargs):
            raise ValueError("malformed lease metadata")

        lease_mod.atomic_write_json = _boom  # type: ignore[assignment]
        try:
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        finally:
            lease_mod.atomic_write_json = original
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))
        self.assertFalse(Lease.for_workspace(self.ws, holder="p3-3").is_locked_by_other())

    def test_p3_4_docs_list_campaign_id_and_proposal_seal(self) -> None:
        schema_doc = (
            ROOT / "docs" / "SCHEMA_COMPATIBILITY.md"
        ).read_text(encoding="utf-8")
        m1_doc = (
            ROOT
            / "docs"
            / "onlywhen"
            / "m1"
            / "OW-M1-08-outcome-check-activity.md"
        ).read_text(encoding="utf-8")
        for text in (schema_doc, m1_doc):
            self.assertIn("campaign_id", text)
            self.assertIn("proposal_seal_sha256", text)


class OnlyWhenActivityAstraRun20Tests(_OnlyWhenActivityWorkspace):
    """Regressions for Codex Astra run20 DO-NOT-SHIP findings on #136."""

    def test_p2_1_verified_requires_certified_applied_equals_promoted_live(
        self,
    ) -> None:
        proposal, binding = self._prepare_approve_through_postflight()
        applied_path = self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH
        after_path = self.ws / DEFAULT_BUDGET_AFTER_RELPATH
        # Promote now refuses these bytes (run22 P2-1), so plant the trail an
        # older build could have recorded: same money, different notes.
        self.assertNotEqual(_sha256_file(applied_path), _sha256_file(after_path))
        self._append_promote_pair(
            self._promote_event_body(binding, after_digest=_sha256_file(after_path))
        )
        shutil.copy2(after_path, self.live_path)
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 30
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(derived.needs_reconciliation)
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 30
        )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

    def test_p2_2_relaxed_seal_match_cannot_complete_promotion(self) -> None:
        proposal, binding = self._prepare_approve_through_postflight()
        # A lone promote_started that is genuine except for its seal digest
        # (canonical field digest, not seal-file bytes), with live already at
        # the certified after-state. Only seal matching can refuse it.
        applied_path = self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH
        canonical_digest = proposal_seal_sha256(proposal)
        self.assertNotEqual(
            _sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH), canonical_digest
        )
        log = EventLog.for_state_dir(self._state_dir())
        log.append(
            PROMOTE_STARTED_EVENT,
            self._promote_event_body(
                binding,
                after_digest=_sha256_file(applied_path),
                seal_sha256=canonical_digest,
            ),
        )
        shutil.copy2(applied_path, self.live_path)
        with self.assertRaises(OnlyWhenApproveError):
            promote_authorized_budget_patch(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        # Strict matching must not have appended promote_completed.
        types = [rec.type for rec in log.read_all()]
        self.assertIn(PROMOTE_STARTED_EVENT, types)
        self.assertNotIn(PROMOTE_COMPLETED_EVENT, types)

    def test_p2_3_structurally_invalid_seal_fields_reconcile(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        doc = json.loads(seal_path.read_text(encoding="utf-8"))
        self.assertEqual(doc.get("schema_version"), 2)
        self.assertEqual(len(doc.get("proposal_canonical_sha256", "")), 64)
        for field, bad in (
            ("proposal_revision", []),
            ("proposal_id", ["x"]),
            ("target_sha256", ["a" * 64]),
            ("canonical_arguments_sha256", ["b" * 64]),
            # OW-M1-07 seal v2: missing/null/bad-hex canonical digest is
            # corrupt stored evidence (reconcile), not a caller mismatch.
            ("proposal_canonical_sha256", None),
            ("proposal_canonical_sha256", ""),
            ("proposal_canonical_sha256", "g" * 64),
            ("proposal_canonical_sha256", ["c" * 64]),
        ):
            mutated = dict(doc)
            mutated[field] = bad
            seal_path.write_text(
                json.dumps(mutated, indent=2) + "\n", encoding="utf-8"
            )
            derived = derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
            self.assertTrue(derived.needs_reconciliation)
            self.assertIn(
                derived.state,
                {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
            )
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
            self.assertTrue(view.needs_reconciliation)
            self.assertFalse(activity_state_is_verified(view))
            self.assertIn(
                view.state,
                {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
            )

    def test_p2_3_seal_schema_v1_reconciles_after_promote(self) -> None:
        """Seal schema_version != 2 must not mint verified after promote.

        #134 writes schema v2 with proposal_canonical_sha256. Downgrading the
        stored seal to v1 (even with an otherwise intact canonical digest) is
        damaged stored evidence: Activity reconciles, never seals verified.
        """
        proposal, binding = self._prepare_approve_and_promote()
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        doc = json.loads(seal_path.read_text(encoding="utf-8"))
        self.assertEqual(doc["schema_version"], 2)
        self.assertEqual(len(doc["proposal_canonical_sha256"]), 64)
        mutated = dict(doc)
        mutated["schema_version"] = 1
        seal_path.write_text(
            json.dumps(mutated, indent=2) + "\n", encoding="utf-8"
        )
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(derived.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(derived))
        self.assertIn(
            derived.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))
        self.assertIn(
            view.state,
            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
        )

    def test_p2_3_changed_money_still_raises_on_verify(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        raw = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw["target"] = {
            "path": DEFAULT_LIVE_BUDGET_RELPATH,
            "sha256": binding.live_input_sha256,
        }
        # Structurally valid but money-changed proposal under same id/revision.
        args = dict(raw["canonical_arguments"])
        args["to_limit"] = "99.00"
        raw["canonical_arguments"] = args
        changed = parse_proposal(raw)
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            verify_and_seal_budget_activity(
                self.ws, binding, changed, now_unix=NOW_UNIX + 20
            )
        self._assert_amount_free_exception(ctx.exception)

    def test_p3_a_activity_json_refuses_duplicate_keys(self) -> None:
        """Activity JSON loader shares budget/approve duplicate-key refusal."""
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            activity_mod._loads_activity_json(
                '{"a": 1, "a": 2, "notes": "dup"}'
            )
        self.assertEqual(str(ctx.exception), "duplicate JSON field")
        self._assert_amount_free_exception(ctx.exception)

    def test_p3_a_activity_json_refuses_signed_zero_int(self) -> None:
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            activity_mod._loads_activity_json('{"n": -0}')
        self.assertIn("signed zero", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)

    def test_p3_a_activity_json_refuses_signed_zero_float(self) -> None:
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            activity_mod._loads_activity_json('{"n": -0.0}')
        self.assertIn("signed zero", str(ctx.exception).lower())
        self._assert_amount_free_exception(ctx.exception)

    def test_p3_c_seal_match_wrap_swallows_amount_bearing_inner(
        self,
    ) -> None:
        """Outer seal-match wrap must not echo / chain the inner approve error.

        Drives ``_require_proposal_matches_approval_bound_seal`` directly so a
        mutation to ``raise OnlyWhenActivityError(str(exc)) from exc`` is
        visible (verify_and_seal would otherwise replace the wrapped error
        with a fresh fixed ``seal_mismatch``).
        """
        proposal, binding = self._prepare_approve_and_promote()
        amount_bearing = OnlyWhenApproveError(
            "proposal money fields do not match sealed approved proposal "
            "(to_limit=99.00 path=/tmp/budget.json)"
        )
        amount_bearing.__cause__ = ValueError("leak 99.00")
        amount_bearing.__context__ = RuntimeError("ctx 35.00")

        def _boom(*_args, **_kwargs):
            raise amount_bearing

        with patch.object(
            approve_mod,
            "_assert_proposal_matches_approval_bound_seal",
            side_effect=_boom,
        ):
            with self.assertRaises(OnlyWhenActivityError) as ctx:
                activity_mod._require_proposal_matches_approval_bound_seal(
                    self.ws, binding, proposal
                )
        self.assertEqual(
            str(ctx.exception), activity_mod._SEAL_CALLER_MISMATCH
        )
        self._assert_amount_free_exception(ctx.exception)
        self.assertNotIn("/tmp", str(ctx.exception))
        self.assertNotIn("budget.json", str(ctx.exception))

    def test_p2_4_lost_promote_suffix_reconciles(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        log_path = state_dir / "events.jsonl"
        lines = log_path.read_text(encoding="utf-8").splitlines(keepends=True)
        kept = []
        for line in lines:
            rec = json.loads(line)
            kept.append(line)
            if rec.get("type") == "certificate_issued":
                break
        log_path.write_text("".join(kept), encoding="utf-8")
        # Live remains at after-state; phase remains postflighted.
        self.assertTrue(
            budget_documents_financially_equal(
                load_budget_document_nofollow(
                    self.ws, DEFAULT_LIVE_BUDGET_RELPATH
                ),
                load_budget_document_nofollow(
                    self.ws, DEFAULT_BUDGET_AFTER_RELPATH
                ),
            )
        )
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(derived.needs_reconciliation)
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_CONFLICTED, False),
        )
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

    def test_p2_5a_prepare_past_expiry_is_expired(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        expired = derive_budget_activity_state(
            self.ws,
            binding,
            proposal,
            now_unix=proposal.expires_at_unix + 1,
        )
        self.assertEqual(expired.state, ACTIVITY_STATE_EXPIRED)
        self.assertNotEqual(
            (expired.state, expired.needs_reconciliation),
            (ACTIVITY_STATE_AWAITING_AUTH, False),
        )

    def test_p2_5b_preflight_past_proposal_expiry_not_executing(self) -> None:
        expire_at = 1_764_886_400
        prepare_clock = expire_at - 590
        raw = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw["target"] = {
            "path": DEFAULT_LIVE_BUDGET_RELPATH,
            "sha256": _sha256_file(self.live_path),
        }
        raw["expires_at_unix"] = expire_at
        proposal = parse_proposal(raw)
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=prepare_clock
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(prepare_clock + 100))
        preflight(
            contract_path=contract_path,
            workspace=self.ws,
            now=float(prepare_clock + 100),
        )
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=expire_at + 1
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_EXPIRED)
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTING, False),
        )

    def test_p2_5c_preflight_live_after_state_not_executing(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        preflight(
            contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX)
        )
        self.live_path.write_bytes(
            (self.ws / DEFAULT_BUDGET_AFTER_RELPATH).read_bytes()
        )
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(
            (derived.state, derived.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTING, False),
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_CONFLICTED)

    def test_p2_6_missing_invalid_applied_not_resumable(self) -> None:
        proposal, binding = self._prepare_approve_through_postflight()
        applied_path = self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH
        after_path = self.ws / DEFAULT_BUDGET_AFTER_RELPATH
        original_applied = applied_path.read_bytes()
        original_after = after_path.read_bytes()

        applied_path.unlink()
        derived_missing = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(
            (derived_missing.state, derived_missing.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTING, False),
        )

        applied_path.write_text("{}\n", encoding="utf-8")
        derived_empty = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(
            (derived_empty.state, derived_empty.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTING, False),
        )

        applied_path.write_bytes(original_applied)
        after_path.unlink()
        derived_no_after = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(
            (derived_no_after.state, derived_no_after.needs_reconciliation),
            (ACTIVITY_STATE_EXECUTING, False),
        )
        after_path.write_bytes(original_after)

    def test_p2_7_lost_auth_evidence_not_backward(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        authorized = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertEqual(authorized.state, ACTIVITY_STATE_AUTHORIZED)

        # Missing pinned contract.
        contract_bytes = contract_path.read_bytes()
        contract_path.unlink()
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(derived.state, ACTIVITY_STATE_AWAITING_AUTH)
        self.assertEqual(derived.state, ACTIVITY_STATE_CONFLICTED)
        transition_record(authorized, derived)
        contract_path.write_bytes(contract_bytes)

        # Trailing newline in pinned contract (hash drift).
        contract_path.write_bytes(contract_path.read_bytes() + b"\n")
        derived_nl = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(derived_nl.state, ACTIVITY_STATE_AWAITING_AUTH)
        self.assertEqual(derived_nl.state, ACTIVITY_STATE_CONFLICTED)
        transition_record(authorized, derived_nl)
        contract_path.write_bytes(contract_bytes)

        # Missing proposal seal.
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        seal_bytes = seal_path.read_bytes()
        seal_path.unlink()
        derived_seal = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(derived_seal.state, ACTIVITY_STATE_AWAITING_AUTH)
        self.assertEqual(derived_seal.state, ACTIVITY_STATE_CONFLICTED)
        transition_record(authorized, derived_seal)
        seal_path.write_bytes(seal_bytes)

        # Missing state.json.
        contract = load_contract(contract_path)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        state_path = state_dir / "state.json"
        state_bytes = state_path.read_bytes()
        state_path.unlink()
        derived_state = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(derived_state.state, ACTIVITY_STATE_AWAITING_AUTH)
        self.assertNotEqual(derived_state.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertEqual(derived_state.state, ACTIVITY_STATE_CONFLICTED)
        transition_record(authorized, derived_state)
        state_path.write_bytes(state_bytes)

        # Missing event log after settle.
        log_path = state_dir / "events.jsonl"
        log_bytes = log_path.read_bytes()
        log_path.unlink()
        derived_log = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertNotEqual(derived_log.state, ACTIVITY_STATE_AWAITING_AUTH)
        self.assertNotEqual(derived_log.state, ACTIVITY_STATE_AUTHORIZED)
        self.assertNotEqual(derived_log.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
        self.assertEqual(derived_log.state, ACTIVITY_STATE_CONFLICTED)
        transition_record(authorized, derived_log)
        log_path.write_bytes(log_bytes)

    def test_p2_8_executing_to_expired_is_legal(self) -> None:
        assert_activity_transition_allowed(
            ACTIVITY_STATE_EXECUTING, ACTIVITY_STATE_EXPIRED
        )
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        preflight(
            contract_path=contract_path,
            workspace=self.ws,
            now=float(NOW_UNIX),
        )
        executing = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertEqual(executing.state, ACTIVITY_STATE_EXECUTING)
        expired = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 3600
        )
        self.assertEqual(expired.state, ACTIVITY_STATE_EXPIRED)
        rec = transition_record(executing, expired)
        self.assertEqual(rec.from_state, ACTIVITY_STATE_EXECUTING)
        self.assertEqual(rec.to_state, ACTIVITY_STATE_EXPIRED)

        run_contract(
            contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX)
        )
        executing_done = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertEqual(executing_done.state, ACTIVITY_STATE_EXECUTING)
        expired_done = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 3600
        )
        self.assertEqual(expired_done.state, ACTIVITY_STATE_EXPIRED)
        transition_record(executing_done, expired_done)

        postflight(contract_path=contract_path, workspace=self.ws)
        executing_pf = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 10
        )
        self.assertEqual(executing_pf.state, ACTIVITY_STATE_EXECUTING)
        expired_pf = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 3600
        )
        self.assertEqual(expired_pf.state, ACTIVITY_STATE_EXPIRED)
        transition_record(executing_pf, expired_pf)

    def test_p2_9_path_escape_and_contract_error_reconcile(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        with patch(
            "runspecimen.onlywhen_activity.run_state_dir",
            side_effect=PathEscapeError("unsafe run state id"),
        ):
            derived = derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertTrue(derived.needs_reconciliation)
        self.assertEqual(derived.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)

        # verify_and_seal also hits run_state_dir after the promote trail is
        # found; patch only that later call site via the certificate path.
        with patch(
            "runspecimen.onlywhen_activity.run_state_dir",
            side_effect=PathEscapeError("unsafe run state id"),
        ):
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

        from runspecimen.errors import ContractError

        with patch(
            "runspecimen.onlywhen_approve.load_contract",
            side_effect=ContractError("EIO reading contract"),
        ):
            # lookup_promote_events_for_binding uses load_contract; verify must
            # reconcile rather than propagate ContractError (run20 P2).
            view2 = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertTrue(view2.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view2))

    def test_p2_10_oversized_json_integer_reconciles(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        huge = '{"n":' + ("9" * 4301) + "}"
        (self.ws / DEFAULT_CONTRACT_RELPATH).write_text(huge, encoding="utf-8")
        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertTrue(derived.needs_reconciliation)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

    def test_p3_1_mint_requires_live_verified_view(self) -> None:
        import runspecimen.onlywhen_activity as activity_mod

        with self.assertRaises((TypeError, OnlyWhenActivityError)):
            activity_mod._mint_verified_transition_seal(
                proposal_id="prop-budget-subs-limit",
                from_state=ACTIVITY_STATE_EXECUTED,
                to_state=ACTIVITY_STATE_VERIFIED,
                contract_version=1,
            )
        unsealed = ActivityView(
            schema_version=CURRENT_ACTIVITY_SCHEMA_VERSION,
            proposal_id="prop-budget-subs-limit",
            state=ACTIVITY_STATE_EXECUTED,
            verified=False,
            card_opened=True,
            needs_reconciliation=False,
            contract_version=1,
        )
        with self.assertRaises(OnlyWhenActivityError):
            activity_mod._mint_verified_transition_seal(
                live_view=unsealed,
                from_state=ACTIVITY_STATE_EXECUTED,
            )

    def test_p3_2_unsupported_and_bool_versions_refused(self) -> None:
        import dataclasses

        with self.assertRaises(OnlyWhenActivityError):
            ActivityTransition(
                999,
                "demo",
                ACTIVITY_STATE_AUTHORIZED,
                ACTIVITY_STATE_EXECUTING,
                False,
                False,
                999,
            ).to_dict()
        with self.assertRaises(OnlyWhenActivityError):
            ActivityTransition(
                schema_version=CURRENT_ACTIVITY_SCHEMA_VERSION,
                proposal_id="demo",
                from_state=ACTIVITY_STATE_AUTHORIZED,
                to_state=ACTIVITY_STATE_EXECUTING,
                verified=False,
                needs_reconciliation=False,
                contract_version=True,  # type: ignore[arg-type]
            )
        proposal, binding = self._prepare_approve_and_promote()
        sealed = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        executed = ActivityView(
            schema_version=sealed.schema_version,
            proposal_id=sealed.proposal_id,
            state=ACTIVITY_STATE_EXECUTED,
            verified=False,
            card_opened=True,
            needs_reconciliation=False,
            contract_version=sealed.contract_version,
            contract_hash=sealed.contract_hash,
            campaign_id=sealed.campaign_id,
            run_id=sealed.run_id,
            promote_completed_event_hash=sealed.promote_completed_event_hash,
        )
        rec = transition_record(executed, sealed)
        self.assertTrue(rec.to_dict()["marks_activity_verified"])
        with self.assertRaises(OnlyWhenActivityError):
            dataclasses.replace(rec, schema_version=17)
        with self.assertRaises(OnlyWhenActivityError):
            dataclasses.replace(
                rec, contract_version=True  # type: ignore[arg-type]
            )

    def test_p3_3_outcome_unknown_not_terminal_failure(self) -> None:
        self.assertNotIn(
            ACTIVITY_STATE_OUTCOME_UNKNOWN, ACTIVITY_TERMINAL_FAILURE_STATES
        )
        assert_activity_transition_allowed(
            ACTIVITY_STATE_OUTCOME_UNKNOWN, ACTIVITY_STATE_EXECUTED
        )
        assert_activity_transition_allowed(
            ACTIVITY_STATE_OUTCOME_UNKNOWN, ACTIVITY_STATE_FAILED
        )
        assert_activity_transition_allowed(
            ACTIVITY_STATE_OUTCOME_UNKNOWN, ACTIVITY_STATE_CONFLICTED
        )


class OnlyWhenActivityAstraRun22Tests(_OnlyWhenActivityWorkspace):
    """Regressions for Codex Astra run22 findings on #136.

    Where a finding is "Activity says active, production refuses", the test
    asks production too, so the two cannot drift apart again.
    """

    LATE = 4_000  # past the 3600 s approval TTL, inside the proposal expiry

    def _prepare(self, **kwargs):
        self.proposal = self._proposal_for_live_budget()
        self.binding = prepare_budget_approve_binding(
            self.ws, self.proposal, now_unix=NOW_UNIX, **kwargs
        )
        self.contract_path = self.ws / DEFAULT_CONTRACT_RELPATH

    def _approve(self, offset: int = 0) -> None:
        approve(self.ws, self.contract_path, now=float(NOW_UNIX + offset))

    def _preflight(self, offset: int = 0) -> None:
        preflight(
            contract_path=self.contract_path,
            workspace=self.ws,
            now=float(NOW_UNIX + offset),
        )

    def _run(self, offset: int = 0) -> None:
        run_contract(
            contract_path=self.contract_path,
            workspace=self.ws,
            now=float(NOW_UNIX + offset),
        )

    def _postflight(self) -> None:
        postflight(contract_path=self.contract_path, workspace=self.ws)

    def _promote(self, offset: int = 20) -> None:
        promote_authorized_budget_patch(
            self.ws, self.binding, self.proposal, now_unix=NOW_UNIX + offset
        )

    def _through_postflight(self) -> None:
        self.proposal, self.binding = self._prepare_approve_through_postflight()
        self.contract_path = self.ws / DEFAULT_CONTRACT_RELPATH

    def _through_promote(self) -> None:
        self._through_postflight()
        self._promote()

    def _derive(self, offset: int = 30) -> ActivityView:
        return derive_budget_activity_state(
            self.ws, self.binding, self.proposal, now_unix=NOW_UNIX + offset
        )

    def _verify(self, offset: int = 30) -> ActivityView:
        return verify_and_seal_budget_activity(
            self.ws, self.binding, self.proposal, now_unix=NOW_UNIX + offset
        )

    def _assert_view(self, view: ActivityView, state: str, *, recon: bool) -> None:
        self.assertEqual((view.state, view.needs_reconciliation), (state, recon))
        self.assertFalse(activity_state_is_verified(view))

    def _assert_history(self, *views: ActivityView) -> None:
        for previous, nxt in zip(views, views[1:]):
            if previous.state != nxt.state:
                record = transition_record(previous, nxt)
                self.assertEqual(
                    (record.from_state, record.to_state), (previous.state, nxt.state)
                )

    def _event_types(self) -> list:
        log = EventLog.for_state_dir(self._state_dir())
        return [record.type for record in log.read_all()]

    @contextlib.contextmanager
    def _replaced(self, path: Path, data: bytes):
        """Temporarily replace (or create) *path* with *data*."""
        earlier = path.read_bytes() if path.exists() else None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        try:
            yield
        finally:
            if earlier is None:
                path.unlink()
            else:
                path.write_bytes(earlier)

    # -- P2-1 -----------------------------------------------------------------

    def test_p2_1_promote_refuses_uncertified_bytes_without_side_effects(
        self,
    ) -> None:
        self._through_postflight()
        applied = self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH
        same_money = (self.ws / DEFAULT_BUDGET_AFTER_RELPATH).read_bytes()
        self.assertNotEqual(applied.read_bytes(), same_money)
        with self._replaced(applied, same_money):
            with self.assertRaises(OnlyWhenApproveError) as ctx:
                self._promote()
            self.assertRegex(
                str(ctx.exception).lower(),
                r"certified applied output digest|certificate engine verification",
            )
            self._assert_amount_free_exception(ctx.exception)
        self.assertNotIn(PROMOTE_STARTED_EVENT, self._event_types())
        self.assertFalse((self.ws / DEFAULT_APPLIED_DIGEST_RELPATH).exists())
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        # The refusal consumed nothing: the certified bytes still promote.
        self._promote()
        self.assertTrue(activity_state_is_verified(self._verify()))

    def test_p2_1_promote_refuses_without_a_readable_certificate(self) -> None:
        self._through_postflight()
        cert_path = self._state_dir() / "certificate.json"
        with self._replaced(cert_path, b"{}\n"):
            with self.assertRaises(OnlyWhenApproveError):
                self._promote()
        self.assertNotIn(PROMOTE_STARTED_EVENT, self._event_types())
        self.assertEqual(self.live_path.read_bytes(), self.live_bytes)

    def test_p2_1_promote_never_completes_or_acknowledges_uncertified_bytes(
        self,
    ) -> None:
        """Recovery and the idempotent ack need the certificate too."""
        self._through_postflight()
        after = self.ws / DEFAULT_BUDGET_AFTER_RELPATH
        body = self._promote_event_body(
            self.binding, after_digest=_sha256_file(after)
        )
        shutil.copy2(after, self.live_path)
        log = EventLog.for_state_dir(self._state_dir())
        for event_type, expected in (
            (PROMOTE_STARTED_EVENT, [PROMOTE_STARTED_EVENT]),
            (
                PROMOTE_COMPLETED_EVENT,
                [PROMOTE_STARTED_EVENT, PROMOTE_COMPLETED_EVENT],
            ),
        ):
            log.append(event_type, dict(body))
            with self.subTest(trail=expected):
                with self.assertRaises(OnlyWhenApproveError) as ctx:
                    self._promote()
                self.assertRegex(
                    str(ctx.exception).lower(),
                    r"certified applied output digest|certificate engine verification",
                )
                self.assertEqual(self._event_types()[-len(expected):], expected)

    def test_p2_1_engine_refuses_uncertified_promoted_digest(self) -> None:
        self._through_postflight()
        after = self.ws / DEFAULT_BUDGET_AFTER_RELPATH
        self._append_promote_pair(
            self._promote_event_body(self.binding, after_digest=_sha256_file(after))
        )
        contract = load_contract(self.contract_path)
        for require_trailing_promote in (False, True):
            with self.subTest(require_trailing_promote=require_trailing_promote):
                with self.assertRaises(CertificateError) as ctx:
                    verify_run_receipt(
                        workspace=self.ws,
                        campaign_id=DEFAULT_CAMPAIGN_ID,
                        run_id=DEFAULT_RUN_ID,
                        contract=contract,
                        require_trailing_promote=require_trailing_promote,
                    )
                self.assertIn("certified output digest", str(ctx.exception))

    # -- P2-2 -----------------------------------------------------------------

    def test_p2_2_canonical_seal_digest_pair_is_never_clean(self) -> None:
        self._through_postflight()
        applied = self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH
        self._append_promote_pair(
            self._promote_event_body(
                self.binding,
                after_digest=_sha256_file(applied),
                seal_sha256=proposal_seal_sha256(self.proposal),
            )
        )
        shutil.copy2(applied, self.live_path)
        self.assertEqual(
            lookup_promote_events_for_binding(
                self.ws, self.binding, now_unix=NOW_UNIX + 30
            ),
            (None, None),
        )
        self._assert_view(self._derive(), ACTIVITY_STATE_EXECUTED, recon=True)
        self._assert_view(self._verify(), ACTIVITY_STATE_EXECUTED, recon=True)
        self._assert_view(
            self._derive(self.LATE), ACTIVITY_STATE_EXECUTED, recon=True
        )

    # -- P2-3 -----------------------------------------------------------------

    def test_p2_3_damaged_seal_fields_reconcile_after_promote(self) -> None:
        self._through_promote()
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        genuine = json.loads(seal_path.read_text(encoding="utf-8"))
        missing = object()
        for field, bad in (
            ("proposal_revision", missing),
            ("proposal_revision", None),
            ("operation", missing),
            ("operation", None),
            ("target_sha256", "abc"),
            ("target_sha256", None),
            ("proposal_seal_sha256", missing),
            ("contract_version", None),
            # Well-formed but wrong: the caller's proposal still matches the
            # binding, so the stored seal is what changed.
            ("target_sha256", "0" * 64),
            ("proposal_revision", 7),
        ):
            damaged = dict(genuine)
            if bad is missing:
                del damaged[field]
            else:
                damaged[field] = bad
            with self.subTest(field=field, bad="missing" if bad is missing else bad):
                with self._replaced(seal_path, json.dumps(damaged).encode("utf-8")):
                    for view in (self._derive(), self._verify()):
                        self.assertTrue(view.needs_reconciliation)
                        self.assertIn(
                            view.state,
                            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
                        )
                        self.assertFalse(activity_state_is_verified(view))
        self.assertTrue(activity_state_is_verified(self._verify()))

    def test_p2_3_caller_mismatch_still_raises(self) -> None:
        self._through_promote()
        raw = json.loads(PROPOSAL_FIXTURE.read_text(encoding="utf-8"))
        raw["target"] = {
            "path": DEFAULT_LIVE_BUDGET_RELPATH,
            "sha256": self.binding.live_input_sha256,
        }
        raw["canonical_arguments"] = dict(
            raw["canonical_arguments"], to_limit="99.00"
        )
        changed = parse_proposal(raw)
        rebound = dataclasses.replace(
            self.binding, proposal_seal_sha256=proposal_seal_sha256(changed)
        )
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        for label, binding, seal_bytes in (
            ("changed proposal", self.binding, seal_path.read_bytes()),
            ("changed proposal over a damaged seal", self.binding, b"{}\n"),
            # Re-pointing the binding at the changed proposal must not pass off
            # the genuine, still-approved seal as the damaged side.
            ("changed proposal and binding", rebound, seal_path.read_bytes()),
        ):
            with self.subTest(label):
                with self._replaced(seal_path, seal_bytes):
                    with self.assertRaises(OnlyWhenActivityError) as ctx:
                        verify_and_seal_budget_activity(
                            self.ws, binding, changed, now_unix=NOW_UNIX + 30
                        )
                self._assert_amount_free_exception(ctx.exception)

    def test_p2_3_damaged_seal_before_any_run_still_raises(self) -> None:
        self._prepare()
        self._approve()
        with self._replaced(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH, b"{}\n"):
            with self.assertRaises(OnlyWhenActivityError):
                self._verify()

    @posix_only_reason("creating hardlinks needs a privilege on Windows")
    def test_p2_3_hardlinked_seal_reconciles_after_promote(self) -> None:
        """Hardlinked approval-bound seal must reconcile after promote.

        ``read_workspace_relpath_bytes`` refuses ``st_nlink > 1``, but
        ``hash_source`` / ``sha256_file`` still accept the same bytes, so
        ``seal_is_approved`` alone must not reclassify this as a caller
        proposal mismatch (Astra run22 P2-3 hardlink residual).

        Plant the hardlink alias *outside* ``contract.source.roots`` so
        ``source_hash`` is unchanged and approval-at-``now_unix=0`` stays
        ``valid``. An alias under the seal's parent would change the hash,
        make approval ``unusable``, and let pre-fix code reconcile for the
        wrong reason.
        """
        from runspecimen.onlywhen_activity import (
            _APPROVAL_VALID,
            _approval_status,
        )

        self._through_promote()
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        # Sibling temp dir outside the workspace (and source.roots) so the
        # extra nlink does not change approval source_hash. Same parent FS
        # as ``self.ws`` keeps ``os.link`` viable.
        alias_tmp = tempfile.TemporaryDirectory(dir=str(self.ws.parent))
        self.addCleanup(alias_tmp.cleanup)
        alias = Path(alias_tmp.name) / "proposal-seal.v1.hardlink-alias.json"
        try:
            os.link(seal_path, alias)
        except OSError as exc:
            self.skipTest(f"hardlink not supported: {exc}")
        self.assertGreater(seal_path.stat().st_nlink, 1)
        self.assertEqual(seal_path.read_bytes(), alias.read_bytes())
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        self.assertEqual(
            _approval_status(self.ws, contract, self.binding, now_unix=0),
            _APPROVAL_VALID,
        )
        for view in (self._derive(), self._verify()):
            self.assertTrue(view.needs_reconciliation)
            self.assertEqual(view.state, ACTIVITY_STATE_OUTCOME_UNKNOWN)
            self.assertFalse(activity_state_is_verified(view))

    # -- P2-4 -----------------------------------------------------------------

    def test_p2_4_run_state_dir_failures_reconcile(self) -> None:
        self._through_promote()
        errors = (
            PathEscapeError("unsafe run state path"),
            PermissionError(13, "Permission denied"),
            OSError(5, "Input/output error"),
        )
        # ``paths._assert_unlinked`` sits under every ``run_state_dir`` import,
        # so patching it reaches the approve and approval helpers as well.
        for target in (
            "runspecimen.paths._assert_unlinked",
            "runspecimen.onlywhen_approve.run_state_dir",
            "runspecimen.onlywhen_activity.run_state_dir",
        ):
            for error in errors:
                with self.subTest(target=target, error=type(error).__name__):
                    with patch(target, side_effect=error):
                        views = (self._derive(), self._verify())
                    for view in views:
                        self.assertTrue(view.needs_reconciliation)
                        self.assertIn(
                            view.state,
                            {ACTIVITY_STATE_EXECUTED, ACTIVITY_STATE_OUTCOME_UNKNOWN},
                        )
                        self.assertFalse(activity_state_is_verified(view))

    def test_p2_4_unreadable_run_state_is_unknown_in_every_phase(self) -> None:
        self._prepare()
        stages = (None, self._approve, self._preflight, self._run, self._postflight)
        for stage in stages:
            if stage is not None:
                stage()
            readable = self._derive()
            with self.subTest(state=readable.state):
                with patch(
                    "runspecimen.onlywhen_activity.os.lstat",
                    side_effect=PermissionError(13, "Permission denied"),
                ):
                    unreadable = self._derive()
                self._assert_view(
                    unreadable, ACTIVITY_STATE_OUTCOME_UNKNOWN, recon=True
                )
                self._assert_history(readable, unreadable)

    @posix_only_reason("creating symlinks needs a privilege on Windows")
    def test_p2_4_symlinked_run_state_root_reconciles(self) -> None:
        self._through_promote()
        root = self.ws / ".runspecimen"
        moved = self.ws / "moved-state"
        root.rename(moved)
        root.symlink_to(moved, target_is_directory=True)
        self._assert_view(self._derive(), ACTIVITY_STATE_OUTCOME_UNKNOWN, recon=True)
        self._assert_view(self._verify(), ACTIVITY_STATE_OUTCOME_UNKNOWN, recon=True)

    # -- P2-5 -----------------------------------------------------------------

    def test_p2_5_lost_promote_suffix_stays_ambiguous_across_expiry(self) -> None:
        self._through_promote()
        executed = self._derive()
        self._assert_view(executed, ACTIVITY_STATE_EXECUTED, recon=False)
        log_path = self._state_dir() / "events.jsonl"
        kept = []
        for line in log_path.read_bytes().splitlines(keepends=True):
            kept.append(line)
            if json.loads(line)["type"] == "certificate_issued":
                break
        with self._replaced(log_path, b"".join(kept)):
            self.assertNotIn(PROMOTE_STARTED_EVENT, self._event_types())
            views = [
                look(offset)
                for offset in (30, self.LATE)
                for look in (self._derive, self._verify)
            ]
            for view in views:
                self._assert_view(view, ACTIVITY_STATE_OUTCOME_UNKNOWN, recon=True)
        self._assert_history(executed, views[0], self._derive())

    def test_p2_5_ambiguity_survives_loss_of_the_after_fixture(self) -> None:
        self._through_run()
        applied = self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH
        shutil.copy2(applied, self.live_path)
        (self.ws / DEFAULT_BUDGET_AFTER_RELPATH).unlink()

        def _assert_unknown(witness: str) -> None:
            for offset in (30, self.LATE):
                with self.subTest(witness=witness, offset=offset):
                    self._assert_view(
                        self._derive(offset),
                        ACTIVITY_STATE_OUTCOME_UNKNOWN,
                        recon=True,
                    )

        _assert_unknown("applied output")
        self._postflight()
        applied.unlink()
        _assert_unknown("certified digest")

    def test_p2_5_expiry_keeps_reconciliation_for_conflicts(self) -> None:
        self._prepare()
        self._approve()
        self._preflight()
        self._assert_view(
            self._derive(self.LATE), ACTIVITY_STATE_EXPIRED, recon=False
        )
        with self._replaced(self.live_path, b"{}\n"):
            conflicted = self._derive()
            expired = self._derive(self.LATE)
        self._assert_view(conflicted, ACTIVITY_STATE_CONFLICTED, recon=True)
        self._assert_view(expired, ACTIVITY_STATE_EXPIRED, recon=True)
        self._assert_history(conflicted, expired)

    # -- P2-6 -----------------------------------------------------------------

    def test_p2_6_expired_prepared_proposal_is_never_awaiting_auth(self) -> None:
        self._prepare()
        contract_bytes = self.contract_path.read_bytes()
        renamed = json.loads(contract_bytes)
        renamed["run_id"] = "another-run"
        seal_path = self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH
        past_expiry = self.binding.expires_at_unix - NOW_UNIX + 1
        for label, path, data in (
            ("intact", self.contract_path, contract_bytes),
            ("contract newline", self.contract_path, contract_bytes + b"\n"),
            ("contract unreadable", self.contract_path, b"{"),
            ("contract identity", self.contract_path, json.dumps(renamed).encode()),
            ("empty seal", seal_path, b"{}"),
        ):
            with self.subTest(label):
                with self._replaced(path, data):
                    waiting = self._derive()
                    expired = self._derive(past_expiry)
                self._assert_view(waiting, ACTIVITY_STATE_AWAITING_AUTH, recon=False)
                self._assert_view(expired, ACTIVITY_STATE_EXPIRED, recon=False)
                self._assert_history(waiting, expired)

    # -- P2-7 -----------------------------------------------------------------

    def _assert_not_launchable(self, active_state: str) -> None:
        """Preflight refuses, and Activity says so without looking active."""
        view = self._derive()
        self._assert_view(view, ACTIVITY_STATE_CONFLICTED, recon=True)
        with self.assertRaises(PreflightError):
            self._preflight()
        self._assert_view(
            self._derive(self.LATE), ACTIVITY_STATE_EXPIRED, recon=True
        )
        assert_activity_transition_allowed(active_state, view.state)
        assert_activity_transition_allowed(view.state, active_state)

    def test_p2_7_existing_applied_output_is_not_active(self) -> None:
        self._prepare()
        self._approve()
        applied = self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH
        after_bytes = (self.ws / DEFAULT_BUDGET_AFTER_RELPATH).read_bytes()
        for advance, active_state in (
            (None, ACTIVITY_STATE_AUTHORIZED),
            (self._preflight, ACTIVITY_STATE_EXECUTING),
        ):
            if advance is not None:
                advance()
            self._assert_view(self._derive(), active_state, recon=False)
            for data in (after_bytes, b"unrelated\n"):
                with self.subTest(state=active_state, planted=data[:9]):
                    with self._replaced(applied, data):
                        self._assert_not_launchable(active_state)
            self._assert_view(self._derive(), active_state, recon=False)

    @posix_only_reason("uses a shell script as the approved executable")
    def test_p2_7_changed_executable_is_not_active(self) -> None:
        python_bin = self.ws / "bin" / "python3"
        python_bin.parent.mkdir()
        python_bin.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8"
        )
        python_bin.chmod(0o755)
        self._prepare(python_executable=str(python_bin))
        self._approve()
        changed = python_bin.read_bytes() + b"# changed after approval\n"
        for advance, active_state in (
            (None, ACTIVITY_STATE_AUTHORIZED),
            (self._preflight, ACTIVITY_STATE_EXECUTING),
        ):
            if advance is not None:
                advance()
            self._assert_view(self._derive(), active_state, recon=False)
            with self.subTest(state=active_state):
                with self._replaced(python_bin, changed):
                    self._assert_not_launchable(active_state)

    def test_p2_7_running_ignores_its_own_output(self) -> None:
        """While running, the output appearing is progress, not a conflict."""
        self._prepare()
        self._approve()
        self._preflight()
        state_path = self._state_dir() / "state.json"
        state_doc = json.loads(state_path.read_text(encoding="utf-8"))
        state_doc["phase"] = "running"
        state_path.write_text(json.dumps(state_doc), encoding="utf-8")
        after_bytes = (self.ws / DEFAULT_BUDGET_AFTER_RELPATH).read_bytes()
        with self._replaced(self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH, after_bytes):
            self._assert_view(self._derive(), ACTIVITY_STATE_EXECUTING, recon=False)
        with patch(
            "runspecimen.preflight.runtime_provenance",
            side_effect=ProvenanceError("executable not found on PATH"),
        ):
            self._assert_view(self._derive(), ACTIVITY_STATE_CONFLICTED, recon=True)

    # -- P2-8 -----------------------------------------------------------------

    def test_p2_8_foreign_authorization_reference_is_not_active(self) -> None:
        self._through_postflight()
        genuine = self.binding
        self.binding = dataclasses.replace(
            genuine,
            authorization_reference=dataclasses.replace(
                genuine.authorization_reference, contract_hash="0" * 64
            ),
        )
        self._assert_not_resumable()
        with self.assertRaises(OnlyWhenApproveError):
            self._promote()
        self.binding = genuine
        self._assert_view(self._derive(), ACTIVITY_STATE_EXECUTING, recon=False)

    def _through_run(self) -> None:
        self._prepare()
        self._approve()
        self._preflight()
        self._run()

    def _assert_not_resumable(self) -> None:
        self._assert_view(self._derive(), ACTIVITY_STATE_CONFLICTED, recon=True)
        self._assert_view(
            self._derive(self.LATE), ACTIVITY_STATE_EXPIRED, recon=True
        )

    def test_p2_8_completed_run_that_postflight_refuses_is_not_active(self) -> None:
        applied_relpath = DEFAULT_APPLIED_OUTPUT_RELPATH
        self._through_run()
        self._assert_view(self._derive(), ACTIVITY_STATE_EXECUTING, recon=False)
        applied = self.ws / applied_relpath
        after = self.ws / DEFAULT_BUDGET_AFTER_RELPATH
        state_path = self._state_dir() / "state.json"
        state_doc = json.loads(state_path.read_text(encoding="utf-8"))

        with self.subTest("applied total 1205.0"):
            loose = applied.read_bytes().replace(b'"1205.00"', b'"1205.0"')
            with self._replaced(applied, loose):
                self._assert_not_resumable()

        with self.subTest("applied and expected totals 1206.00"):
            with self._replaced(
                applied, applied.read_bytes().replace(b"1205.00", b"1206.00")
            ), self._replaced(
                after, after.read_bytes().replace(b"1205.00", b"1206.00")
            ):
                self._assert_not_resumable()

        with self.subTest("evaluation left no trace"):
            self.assertEqual(
                json.loads(state_path.read_text(encoding="utf-8")), state_doc
            )
            self.assertNotIn("postflight_failed", self._event_types())
            self._assert_view(self._derive(), ACTIVITY_STATE_EXECUTING, recon=False)

        with self.subTest("exit_code=1"):
            state_path.write_text(
                json.dumps(dict(state_doc, exit_code=1)), encoding="utf-8"
            )
            conflicted = self._derive()
            self._assert_not_resumable()
            with self.assertRaises(PostflightError):
                self._postflight()
            failed = self._derive()
            self.assertEqual(failed.state, ACTIVITY_STATE_FAILED)
            self._assert_history(conflicted, failed)

    def test_p2_8_postflighted_run_that_promote_refuses_is_not_active(self) -> None:
        self._through_postflight()
        self._assert_view(self._derive(), ACTIVITY_STATE_EXECUTING, recon=False)
        applied = self.ws / DEFAULT_APPLIED_OUTPUT_RELPATH
        after = self.ws / DEFAULT_BUDGET_AFTER_RELPATH
        state_path = self._state_dir() / "state.json"
        state_doc = json.loads(state_path.read_text(encoding="utf-8"))

        def _assert_promote_refused() -> None:
            self._assert_not_resumable()
            with self.assertRaises(OnlyWhenApproveError):
                self._promote()
            self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
            self.assertNotIn(PROMOTE_STARTED_EVENT, self._event_types())

        with self.subTest("applied total 1205.0"):
            loose = applied.read_bytes().replace(b'"1205.00"', b'"1205.0"')
            with self._replaced(applied, loose):
                _assert_promote_refused()

        with self.subTest("applied and expected totals 1206.00"):
            with self._replaced(
                applied, applied.read_bytes().replace(b"1205.00", b"1206.00")
            ), self._replaced(
                after, after.read_bytes().replace(b"1205.00", b"1206.00")
            ):
                _assert_promote_refused()

        # Promote trusts the certificate and never rereads these fields, so
        # Activity is deliberately stricter: contradictory evidence is not clean.
        for field, bad in (("exit_code", 1), ("run_result", "failed")):
            with self.subTest(f"{field}={bad}"):
                with self._replaced(
                    state_path, json.dumps(dict(state_doc, **{field: bad})).encode()
                ):
                    self._assert_not_resumable()

        self._assert_view(self._derive(), ACTIVITY_STATE_EXECUTING, recon=False)

    def test_p2_8_applied_digest_bind_after_interrupted_promote(self) -> None:
        self._through_postflight()
        real_append = EventLog.append

        def _interrupt_started(log, event_type, body):
            if event_type == PROMOTE_STARTED_EVENT:
                raise KeyboardInterrupt()
            return real_append(log, event_type, body)

        with patch.object(EventLog, "append", _interrupt_started):
            with self.assertRaises(KeyboardInterrupt):
                self._promote()
        bind_path = self.ws / DEFAULT_APPLIED_DIGEST_RELPATH
        self.assertTrue(bind_path.exists())
        # A genuine leftover bind is resumable, and reading it changes nothing.
        self._assert_view(self._derive(), ACTIVITY_STATE_EXECUTING, recon=False)

        mismatched = json.loads(bind_path.read_text(encoding="utf-8"))
        mismatched["applied_sha256"] = "0" * 64
        for label, data in (
            ("other digest", json.dumps(mismatched).encode("utf-8")),
            ("not JSON", b"{"),
        ):
            with self.subTest(label):
                with self._replaced(bind_path, data):
                    self._assert_not_resumable()
                    with self.assertRaises(OnlyWhenApproveError):
                        self._promote()
                    self.assertEqual(self.live_path.read_bytes(), self.live_bytes)
        self._promote()
        self.assertTrue(activity_state_is_verified(self._verify()))

    # -- P2-9 / P3-1 / P3-2 ---------------------------------------------------

    def test_p2_9_malformed_state_json_is_recordable(self) -> None:
        self._prepare()
        self._approve()
        authorized = self._derive()
        self._assert_view(authorized, ACTIVITY_STATE_AUTHORIZED, recon=False)
        state_path = self._state_dir() / "state.json"
        for data in (b"{}", b'{"phase":[]}', b"{", b"[]", b'{"phase":null}'):
            with self.subTest(data=data):
                with self._replaced(state_path, data):
                    malformed = self._derive()
                self.assertTrue(malformed.needs_reconciliation)
                self.assertIn(
                    malformed.state,
                    {ACTIVITY_STATE_OUTCOME_UNKNOWN, ACTIVITY_STATE_CONFLICTED},
                )
                self._assert_history(authorized, malformed, self._derive())

    def test_p3_1_early_outcome_check_keeps_a_recordable_history(self) -> None:
        self._through_postflight()
        executing = self._derive()
        early = self._verify()
        self._assert_view(executing, ACTIVITY_STATE_EXECUTING, recon=False)
        self._assert_view(early, ACTIVITY_STATE_OUTCOME_UNKNOWN, recon=True)
        still_executing = self._derive()
        self._assert_view(still_executing, ACTIVITY_STATE_EXECUTING, recon=False)
        self._assert_history(early, self._derive(self.LATE))
        self._promote()
        executed = self._derive()
        verified = self._verify()
        self._assert_view(executed, ACTIVITY_STATE_EXECUTED, recon=False)
        self.assertTrue(activity_state_is_verified(verified))
        self._assert_history(executing, early, still_executing, executed, verified)

    def test_p3_2_approval_refresh_is_recordable(self) -> None:
        self._prepare()
        self._approve()
        history = [self._derive()]
        for refresh, advance in ((4_000, None), (8_000, self._preflight)):
            if advance is not None:
                advance(refresh - 4_000)
                history.append(self._derive(refresh - 3_990))
                self._assert_view(history[-1], ACTIVITY_STATE_EXECUTING, recon=False)
            history.append(self._derive(refresh))
            self._assert_view(history[-1], ACTIVITY_STATE_EXPIRED, recon=False)
            self._approve(refresh)
            history.append(self._derive(refresh + 10))
            self._assert_view(history[-1], ACTIVITY_STATE_AUTHORIZED, recon=False)
        self._assert_history(*history)

    def test_p3_2_refresh_while_preflighted_is_recordable(self) -> None:
        self._prepare()
        self._approve()
        self._preflight()
        executing = self._derive()
        self._approve(20)
        refreshed = self._derive()
        self._assert_view(executing, ACTIVITY_STATE_EXECUTING, recon=False)
        self._assert_view(refreshed, ACTIVITY_STATE_AUTHORIZED, recon=False)
        self._assert_history(executing, refreshed)

    def test_transition_map_keeps_its_closed_rules(self) -> None:
        """Widening for late evidence must not open a shortcut to ``verified``."""
        from runspecimen.onlywhen_activity import _ALLOWED_TRANSITIONS

        self.assertEqual(
            [
                state
                for state, targets in _ALLOWED_TRANSITIONS.items()
                if ACTIVITY_STATE_VERIFIED in targets
            ],
            [ACTIVITY_STATE_EXECUTED],
        )
        for state in (
            ACTIVITY_STATE_AUTHORIZED,
            ACTIVITY_STATE_EXECUTING,
            ACTIVITY_STATE_EXECUTED,
            ACTIVITY_STATE_OUTCOME_UNKNOWN,
            ACTIVITY_STATE_EXPIRED,
            ACTIVITY_STATE_CONFLICTED,
        ):
            self.assertNotIn(ACTIVITY_STATE_AWAITING_AUTH, _ALLOWED_TRANSITIONS[state])
        for state in (ACTIVITY_STATE_VERIFIED, ACTIVITY_STATE_FAILED):
            self.assertEqual(_ALLOWED_TRANSITIONS[state], frozenset())

    # -- P3-4 -----------------------------------------------------------------

    def test_p3_4_transition_proposal_id_must_be_a_real_string(self) -> None:
        def _transition(proposal_id) -> ActivityTransition:
            return ActivityTransition(
                schema_version=CURRENT_ACTIVITY_SCHEMA_VERSION,
                proposal_id=proposal_id,
                from_state=ACTIVITY_STATE_AUTHORIZED,
                to_state=ACTIVITY_STATE_EXECUTING,
                verified=False,
                needs_reconciliation=False,
                contract_version=1,
            )

        self.assertEqual(_transition("demo").to_dict()["proposal_id"], "demo")
        for bad in (None, "", [], ["demo"], {}, {"id": "demo"}, 7, True, "a\x00b"):
            with self.subTest(proposal_id=bad):
                with self.assertRaises(OnlyWhenActivityError) as ctx:
                    _transition(bad)
                self._assert_amount_free_exception(ctx.exception)

    def test_p3_3_non_hex_right_length_charset_gate_uniquely_pinned(
        self,
    ) -> None:
        """Charset gate alone must refuse a non-hex but len-64 certificate_id.

        Mutation pin: if only the ``0123456789abcdef`` charset check is
        removed, mint would be reached. This test stubs mint to raise so a
        removed gate fails loudly instead of soft-reconciling inside mint.
        """
        from runspecimen.certificate import load_certificate
        from runspecimen.onlywhen_activity import (
            _bound_promote_is_engine_trailing_trail,
        )
        from runspecimen.onlywhen_approve import lookup_promote_events_for_binding

        proposal, binding = self._prepare_approve_and_promote()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        started, completed = lookup_promote_events_for_binding(
            self.ws, binding, now_unix=NOW_UNIX + 20
        )
        self.assertIsNotNone(started)
        self.assertIsNotNone(completed)
        cert = load_certificate(state_dir)
        self.assertIsNotNone(cert)
        self.assertTrue(
            _bound_promote_is_engine_trailing_trail(
                state_dir, cert, started=started, completed=completed
            )
        )
        # Right length, wrong alphabet — length-only gates must not admit this.
        non_hex_id = "g" * 64
        self.assertEqual(len(non_hex_id), 64)
        self.assertTrue(
            any(ch not in "0123456789abcdef" for ch in non_hex_id.lower())
        )
        with patch(
            "runspecimen.onlywhen_activity.verify_run_receipt",
            return_value={"ok": True, "certificate_id": non_hex_id},
        ):
            with patch(
                "runspecimen.onlywhen_activity._mint_live_outcome_check_success",
                side_effect=AssertionError(
                    "charset gate must refuse before live mint"
                ),
            ) as mint:
                view = verify_and_seal_budget_activity(
                    self.ws, binding, proposal, now_unix=NOW_UNIX + 20
                )
        mint.assert_not_called()
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))
        self.assertNotEqual(view.state, ACTIVITY_STATE_VERIFIED)


class OnlyWhenActivityPy39TypeHintsTests(unittest.TestCase):
    """Every public activity callable/class must support ``get_type_hints`` on 3.9.

    Closes delta-QA ``bc-0eac1cd4`` / ``bc-5b3fd5b3``: PEP 604 ``X | Y``
    annotations break ``get_type_hints`` under 3.9 even with
    ``from __future__ import annotations``. Iterates
    ``onlywhen_activity.__all__`` so no public symbol can be omitted (P3).
    Skips non-callable constants (state strings, frozensets, ints).
    """

    def test_activity_view_and_public_apis_get_type_hints(self) -> None:
        import runspecimen.onlywhen_activity as activity_mod
        import runspecimen.onlywhen_budget as budget_mod

        hints = typing.get_type_hints(budget_mod.ActivityView)
        self.assertIsInstance(hints, dict)
        self.assertIn("needs_reconciliation", hints)
        self.assertIn("_outcome_seal", hints)

        # Nested seal_matches (closure) must also resolve on 3.9.
        seal_hints = typing.get_type_hints(budget_mod._outcome_seal_matches)
        self.assertIsInstance(seal_hints, dict)
        self.assertIn("verify_receipt_sha256", seal_hints)

        covered = 0
        for name in activity_mod.__all__:
            obj = getattr(activity_mod, name)
            if not (isinstance(obj, type) or callable(obj)):
                continue
            covered += 1
            with self.subTest(api=name):
                api_hints = typing.get_type_hints(obj)
                self.assertIsInstance(api_hints, dict)
        self.assertGreater(
            covered,
            0,
            msg="expected at least one callable/class in onlywhen_activity.__all__",
        )



class OnlyWhenActivityFinalMainQaTests(_OnlyWhenActivityWorkspace):
    """Regressions for Codex Astra final-main QA on Activity."""

    def test_p2_2_completed_trail_checks_authorization_reference(self) -> None:
        proposal, binding = self._prepare_approve_and_promote()
        # Foreign authorization reference must force reconciliation on the
        # completed-trail path (same gate as pre-promote).
        foreign = dataclasses.replace(
            binding.authorization_reference,
            contract_hash="f" * 64,
        )
        bad_binding = dataclasses.replace(
            binding, authorization_reference=foreign
        )
        view = derive_budget_activity_state(
            self.ws, bad_binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)

    def test_p3_3_activity_expires_at_exact_boundary(self) -> None:
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        view = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=binding.expires_at_unix
        )
        self.assertEqual(view.state, ACTIVITY_STATE_EXPIRED)

    def test_p3_4_activity_intenum_clock_refused(self) -> None:
        import enum

        class Clock(enum.IntEnum):
            NOW = NOW_UNIX

        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            derive_budget_activity_state(
                self.ws, binding, proposal, now_unix=Clock.NOW
            )
        self.assertIn("json integer", str(ctx.exception).lower())

    def test_p3_5_activity_exit_code_requires_exact_int(self) -> None:
        """False/0.0 must not satisfy postflighted exit_code==0 (Astra P3-5)."""
        proposal, binding = self._prepare_approve_through_postflight()
        contract = load_contract(self.ws / DEFAULT_CONTRACT_RELPATH)
        state_dir = self._state_dir()
        state_doc = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
        seal_sha = _sha256_file(self.ws / DEFAULT_PROPOSAL_SEAL_RELPATH)
        self.assertIs(type(state_doc.get("exit_code")), int)
        self.assertEqual(state_doc.get("exit_code"), 0)
        self.assertFalse(
            _promote_would_refuse(
                self.ws,
                contract,
                binding,
                state_dir,
                state_doc,
                phase="postflighted",
                seal_bytes_sha256=seal_sha,
                byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
            )
        )
        for bad in (False, 0.0):
            with self.subTest(exit_code=bad):
                tampered = dict(state_doc)
                tampered["exit_code"] = bad
                self.assertTrue(
                    _promote_would_refuse(
                        self.ws,
                        contract,
                        binding,
                        state_dir,
                        tampered,
                        phase="postflighted",
                        seal_bytes_sha256=seal_sha,
                        byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
                    )
                )


if __name__ == "__main__":
    unittest.main()
