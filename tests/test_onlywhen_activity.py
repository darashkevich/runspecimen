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
from runspecimen.errors import PathEscapeError, ProvenanceError  # noqa: E402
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
    ILLEGAL_ACTIVITY_TRANSITION_REFUSED,
    OnlyWhenActivityError,
    _is_promote_trail_ordering_refusal,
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
    DEFAULT_CAMPAIGN_ID,
    DEFAULT_CONTRACT_RELPATH,
    DEFAULT_LIVE_BUDGET_RELPATH,
    DEFAULT_PROPOSAL_SEAL_RELPATH,
    DEFAULT_RUN_ID,
    PROMOTE_COMPLETED_EVENT,
    PROMOTE_STARTED_EVENT,
    PROMOTE_TRAIL_ORDERING_REFUSED,
    OnlyWhenApproveError,
    prepare_budget_approve_binding,
    proposal_seal_document,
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
        proposal = self._proposal_for_live_budget()
        binding = prepare_budget_approve_binding(
            self.ws, proposal, now_unix=NOW_UNIX
        )
        contract_path = self.ws / DEFAULT_CONTRACT_RELPATH
        approve(self.ws, contract_path, now=float(NOW_UNIX))
        preflight(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        run_contract(contract_path=contract_path, workspace=self.ws, now=float(NOW_UNIX))
        contract = load_contract(contract_path)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        approval = latest_approval_event(state_dir)
        self.assertIsNotNone(approval)
        after_digest = _sha256_file(self.ws / DEFAULT_BUDGET_AFTER_RELPATH)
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
            "after_digest": after_digest,
        }
        log = EventLog.for_state_dir(state_dir)
        log.append(PROMOTE_STARTED_EVENT, dict(body))
        log.append(PROMOTE_COMPLETED_EVENT, dict(body))
        postflight(contract_path=contract_path, workspace=self.ws)
        shutil.copy2(self.ws / DEFAULT_BUDGET_AFTER_RELPATH, self.live_path)

        derived = derive_budget_activity_state(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
        self.assertEqual(derived.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(derived.needs_reconciliation)
        view = verify_and_seal_budget_activity(
            self.ws, binding, proposal, now_unix=NOW_UNIX + 20
        )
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
        )
        with self.assertRaises(OnlyWhenActivityError) as ctx:
            transition_record(awaiting, mismatched)
        self.assertIn("contract_hash", str(ctx.exception).lower())

        executed = activity_executed(
            binding, promote_completed_event_hash="a" * 64
        )
        other_exec = activity_executed(
            binding, promote_completed_event_hash="b" * 64
        )
        with self.assertRaises(OnlyWhenActivityError) as promote_ctx:
            # Illegal jump executed→executed is also refused; use authorized→executed
            # with mismatched promote hashes via a custom previous executed view.
            transition_record(executed, other_exec)
        self.assertRegex(
            str(promote_ctx.exception).lower(),
            r"promote_completed_event_hash|illegal activity transition",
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
        # Keep the real certificate for trailing-trail verification so a
        # removed hex-id gate cannot hide behind certificate_id mismatch in
        # the trail helper (Astra run19). Only verify_run_receipt returns
        # the non-hex id under test.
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
        non_hex_id = "g" * 64
        self.assertEqual(len(non_hex_id), 64)
        self.assertTrue(
            any(ch not in "0123456789abcdef" for ch in non_hex_id.lower())
        )
        with patch(
            "runspecimen.onlywhen_activity.verify_run_receipt",
            return_value={"ok": True, "certificate_id": non_hex_id},
        ):
            view = verify_and_seal_budget_activity(
                self.ws, binding, proposal, now_unix=NOW_UNIX + 20
            )
        self.assertEqual(view.state, ACTIVITY_STATE_EXECUTED)
        self.assertTrue(view.needs_reconciliation)
        self.assertFalse(activity_state_is_verified(view))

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


if __name__ == "__main__":
    unittest.main()
