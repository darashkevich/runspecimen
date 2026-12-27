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

import errno
import json
import shutil
import sys
import tempfile
import traceback
import typing
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.helpers import ROOT, SRC, approve

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.approve import CONFIRM_PHRASE, latest_approval_event  # noqa: E402
from runspecimen.certificate import CertificateError  # noqa: E402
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
    ACTIVITY_STATE_EXECUTED,
    ACTIVITY_STATE_EXECUTING,
    ACTIVITY_STATE_OUTCOME_UNKNOWN,
    ACTIVITY_STATE_PROPOSED,
    ACTIVITY_STATE_VERIFIED,
    ACTIVITY_VERIFY_STATES,
    OnlyWhenActivityError,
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
    DEFAULT_CAMPAIGN_ID,
    DEFAULT_CONTRACT_RELPATH,
    DEFAULT_LIVE_BUDGET_RELPATH,
    DEFAULT_PROPOSAL_SEAL_RELPATH,
    DEFAULT_RUN_ID,
    PROMOTE_COMPLETED_EVENT,
    PROMOTE_STARTED_EVENT,
    prepare_budget_approve_binding,
    run_budget_patch_after_approval,
)
from runspecimen.paths import run_state_dir  # noqa: E402
from runspecimen.postflight import postflight  # noqa: E402
from runspecimen.preflight import preflight  # noqa: E402
from runspecimen.run import run_contract  # noqa: E402
from runspecimen.onlywhen_budget import (  # noqa: E402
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
from runspecimen.paths import run_state_dir  # noqa: E402
from runspecimen.postflight import postflight  # noqa: E402
from runspecimen.preflight import preflight  # noqa: E402
from runspecimen.run import run_contract  # noqa: E402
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
        with self.assertRaises(OnlyWhenActivityError):
            assert_activity_transition_allowed(
                ACTIVITY_STATE_PROPOSED, ACTIVITY_STATE_VERIFIED
            )
        with self.assertRaises(OnlyWhenActivityError):
            assert_activity_transition_allowed(
                ACTIVITY_STATE_AUTHORIZED, ACTIVITY_STATE_VERIFIED
            )
        with self.assertRaises(OnlyWhenActivityError):
            assert_activity_transition_allowed(
                ACTIVITY_STATE_CARD_OPENED, ACTIVITY_STATE_EXECUTED
            )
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
        """Corrupt live budget after promote: Outcome Check refuse stays amount-free."""
        proposal, binding = self._prepare_approve_and_promote()
        # Plant amount-bearing invalid JSON that budget parse would echo if re-wrapped.
        self.live_path.write_text(
            '{"schema_kind":"onlywhen.budget","schema_version":1,'
            '"currency":"EUR","notes":"leak 99.00 and 35.00",'
            '"categories":[]}',
            encoding="utf-8",
        )
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self._assert_amount_free_exception(ctx.exception)
        self.assertRegex(
            str(ctx.exception).lower(),
            r"budget|outcome check|refuse|validation",
        )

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
            "runspecimen.onlywhen_activity.lookup_promote_events_for_binding",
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

    def test_event_log_eio_after_promote_needs_reconciliation(self) -> None:
        """P3: OSError(EIO) reading the event log after promote → executed+reconcile.

        OW-M1-08: verify failure after a complete promote trail returns
        ``executed`` with ``needs_reconciliation=True`` (never raises / seals).
        Includes Path.stat EIO on the pre-verify ``exists()`` check so
        filesystem errors cannot escape the public seal operation.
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
        real_stat = Path.stat

        def _stat_eio_on_event_log(self: Path, *args: object, **kwargs: object):
            """Raise EIO only for the run event log; other paths keep working."""
            # Compare via str only — Path.resolve() would re-enter this patch.
            if str(self) in event_log_names:
                raise OSError(errno.EIO, "I/O error")
            return real_stat(self, *args, **kwargs)

        # Case 0: Path.stat EIO during log.path.exists() → helper False (not raise).
        with patch.object(Path, "stat", new=_stat_eio_on_event_log):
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

        # Public seal: inject Path.stat EIO only inside the trailing-trail
        # helper (after verify_run_receipt) so exists() I/O maps to
        # executed + needs_reconciliation and never raises from seal.
        real_helper = _bound_promote_is_engine_trailing_trail

        def _helper_with_event_log_stat_eio(*args: object, **kwargs: object):
            with patch.object(Path, "stat", new=_stat_eio_on_event_log):
                return real_helper(*args, **kwargs)

        with patch(
            "runspecimen.onlywhen_activity._bound_promote_is_engine_trailing_trail",
            side_effect=_helper_with_event_log_stat_eio,
        ):
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(view.verified)
        self.assertFalse(activity_state_is_verified(view))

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
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)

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
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"promote_started|promote_completed|outcome check",
        )
        self._assert_amount_free_exception(ctx.exception)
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
        """P3: empty/missing/whitespace after_digest must not soft-skip."""
        self._prepare_approve_and_promote()
        ok_empty, reason_empty = _recheck_live_after_under_lease(
            self.ws,
            completed_body={"after_digest": ""},
            byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
        )
        self.assertFalse(ok_empty)
        self.assertIsNotNone(reason_empty)
        self.assertIn("after_digest", (reason_empty or "").lower())

        ok_missing, reason_missing = _recheck_live_after_under_lease(
            self.ws,
            completed_body={},
            byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
        )
        self.assertFalse(ok_missing)
        self.assertIsNotNone(reason_missing)
        self.assertIn("after_digest", (reason_missing or "").lower())

        ok_ws, reason_ws = _recheck_live_after_under_lease(
            self.ws,
            completed_body={"after_digest": "   "},
            byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
        )
        self.assertFalse(ok_ws)
        self.assertIsNotNone(reason_ws)
        self.assertIn("after_digest", (reason_ws or "").lower())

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


if __name__ == "__main__":
    unittest.main()
