"""OW-M1-09 stop / revoke session semantics (no model calls)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT, SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.coverage_status import (  # noqa: E402
    DOCKER_PROOFS_OUTSTANDING_DETAIL,
    MODE_PROTECTED,
    STATUS_UNSUPPORTED,
    evaluate_coverage_status,
)
from runspecimen.onlywhen_schemas import (  # noqa: E402
    AgentIdentity,
    ModelDestination,
    Session,
    load_json_object,
    parse_session,
)
from runspecimen.onlywhen_snapshots import (  # noqa: E402
    OnlyWhenSnapshotError,
    REVOKE_TOMBSTONE_FILENAME,
    SnapshotFileSelection,
    ingest_selected_snapshots,
    session_has_revoke_tombstone,
    session_snapshot_root,
)
import runspecimen.onlywhen_session as onlywhen_session  # noqa: E402
import runspecimen.onlywhen_snapshots as onlywhen_snapshots  # noqa: E402
from runspecimen.onlywhen_session import (  # noqa: E402
    AUTHORITY_CAPABILITIES,
    CONTROL_FILENAME,
    OnlyWhenSessionError,
    REASON_AUTHORITY_CEILING,
    REASON_AUTHORITY_INCREASE_REFUSED,
    REASON_INCONSISTENT_REVOCATION,
    REASON_REVOCATION_TERMINAL,
    REASON_SESSION_EXPIRED,
    REASON_SESSION_REVOKED,
    SESSION_FILENAME,
    apply_authority_ceiling,
    assert_snapshot_read_allowed,
    end_session,
    evaluate_authority_after_trial_or_expiry,
    load_session,
    load_session_control,
    mark_executor_started,
    parse_session_control,
    persist_session,
    read_session_snapshot,
    session_allows_snapshot_read,
    session_dir,
)

FIXTURES = ROOT / "docs" / "onlywhen" / "fixtures"
NOVEMBER = FIXTURES / "statements" / "november-charges.csv"
SESSION_FIXTURE = FIXTURES / "schemas" / "session.v1.json"


class OnlyWhenSessionStopRevokeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.ws = Path(self._tmpdir.name)
        statements = self.ws / "fixtures" / "statements"
        statements.mkdir(parents=True)
        self.nov = statements / "november-charges.csv"
        self.nov.write_bytes(NOVEMBER.read_bytes())
        self.nov_before = self.nov.read_bytes()
        self.now = 1_764_800_100
        self.session = self._active_session()

    def _active_session(self) -> Session:
        base = parse_session(load_json_object(SESSION_FIXTURE))
        return Session(
            schema_version=base.schema_version,
            session_id="sess-stop-revoke",
            user_id=base.user_id,
            agent=base.agent,
            mode="analyze_only",
            runtime_identity=base.runtime_identity,
            policy_revision=base.policy_revision,
            model_destination=ModelDestination(kind="local", label="On this Mac"),
            grant_ids=("grant-stmt-november-charges",),
            started_at_unix=self.now - 100,
            expires_at_unix=self.now + 86_400,
            revoked_at_unix=None,
            contract_version=base.contract_version,
        )

    def _ingest(self, session_id: str = "sess-stop-revoke") -> None:
        ingest_selected_snapshots(
            self.ws,
            session_id,
            [
                SnapshotFileSelection(
                    "stmt-november-charges",
                    "fixtures/statements/november-charges.csv",
                ),
            ],
        )

    def test_persist_and_load_round_trip(self) -> None:
        control = persist_session(self.ws, self.session)
        self.assertFalse(control.grants_revoked)
        self.assertFalse(control.executor_started)
        self.assertFalse(control.in_flight)
        loaded = load_session(self.ws, self.session.session_id)
        self.assertEqual(loaded.to_dict(), self.session.to_dict())
        again = load_session_control(self.ws, self.session.session_id)
        self.assertEqual(again.to_dict(), control.to_dict())
        self.assertTrue((session_dir(self.ws, self.session.session_id) / SESSION_FILENAME).is_file())
        self.assertTrue((session_dir(self.ws, self.session.session_id) / CONTROL_FILENAME).is_file())

    def test_post_revoke_snapshot_read_denied(self) -> None:
        persist_session(self.ws, self.session)
        self._ingest()
        before = read_session_snapshot(
            self.ws,
            self.session.session_id,
            "stmt-november-charges",
            now_unix=self.now,
        )
        self.assertEqual(before.content, self.nov_before)
        self.assertEqual(
            before.snapshot_sha256,
            hashlib.sha256(self.nov_before).hexdigest(),
        )
        # Source unchanged.
        self.assertEqual(self.nov.read_bytes(), self.nov_before)

        result = end_session(
            self.ws, self.session.session_id, now_unix=self.now + 1
        )
        self.assertTrue(result.grants_revoked)
        self.assertFalse(result.in_flight)
        self.assertEqual(result.session.grant_ids, ())
        self.assertEqual(result.revoked_at_unix, self.now + 1)

        with self.assertRaises(OnlyWhenSessionError) as ctx:
            read_session_snapshot(
                self.ws,
                self.session.session_id,
                "stmt-november-charges",
                now_unix=self.now + 2,
            )
        self.assertIn(REASON_SESSION_REVOKED, str(ctx.exception))

        with self.assertRaises(OnlyWhenSessionError):
            assert_snapshot_read_allowed(
                self.ws, self.session.session_id, now_unix=self.now + 2
            )

        # Source still untouched after revoke + denied read.
        self.assertEqual(self.nov.read_bytes(), self.nov_before)

    def test_in_flight_flag_when_executor_already_started(self) -> None:
        persist_session(self.ws, self.session)
        mark_executor_started(
            self.ws, self.session.session_id, now_unix=self.now
        )
        control = load_session_control(self.ws, self.session.session_id)
        self.assertTrue(control.executor_started)
        self.assertFalse(control.in_flight)

        result = end_session(
            self.ws, self.session.session_id, now_unix=self.now + 5
        )
        self.assertTrue(result.grants_revoked)
        self.assertTrue(result.in_flight)
        self.assertTrue(result.control.in_flight)
        self.assertEqual(result.control.in_flight_reported_at_unix, self.now + 5)

    def test_in_flight_via_end_session_argument(self) -> None:
        persist_session(self.ws, self.session)
        result = end_session(
            self.ws,
            self.session.session_id,
            now_unix=self.now + 3,
            executor_started=True,
        )
        self.assertTrue(result.in_flight)
        self.assertTrue(result.control.executor_started)

    def test_end_without_executor_is_not_in_flight(self) -> None:
        persist_session(self.ws, self.session)
        result = end_session(
            self.ws, self.session.session_id, now_unix=self.now + 1
        )
        self.assertFalse(result.in_flight)
        self.assertIsNone(result.control.in_flight_reported_at_unix)

    def test_no_silent_authority_increase_after_trial_expiry(self) -> None:
        previous = frozenset({"read_snapshot", "analyze_only"})
        # Shrink is OK.
        effective = evaluate_authority_after_trial_or_expiry(
            previous,
            {"read_snapshot"},
            trial_expired=True,
        )
        self.assertEqual(effective, frozenset({"read_snapshot"}))

        with self.assertRaises(OnlyWhenSessionError) as ctx:
            evaluate_authority_after_trial_or_expiry(
                previous,
                {"read_snapshot", "analyze_only", "cloud_model"},
                trial_expired=True,
            )
        self.assertIn(REASON_AUTHORITY_INCREASE_REFUSED, str(ctx.exception))
        self.assertIn("cloud_model", str(ctx.exception))

        # Same check for session expiry flag.
        with self.assertRaises(OnlyWhenSessionError):
            evaluate_authority_after_trial_or_expiry(
                previous,
                {"budget_limit_patch", "read_snapshot"},
                session_expired=True,
            )

        # Human grant flow is out of scope: ceiling may only shrink even while
        # "active" caller flags claim otherwise.
        with self.assertRaises(OnlyWhenSessionError) as ctx2:
            evaluate_authority_after_trial_or_expiry(
                previous,
                {"read_snapshot", "analyze_only", "propose_changes"},
                trial_expired=False,
                session_expired=False,
            )
        self.assertIn(REASON_AUTHORITY_INCREASE_REFUSED, str(ctx2.exception))

    def test_apply_authority_ceiling_refuses_after_session_expiry(self) -> None:
        persist_session(
            self.ws,
            self.session,
            authority_ceiling=("read_snapshot", "analyze_only"),
        )
        # Past expires_at_unix → refuse new capability.
        with self.assertRaises(OnlyWhenSessionError) as ctx:
            apply_authority_ceiling(
                self.ws,
                self.session.session_id,
                ("read_snapshot", "analyze_only", "cloud_model"),
                now_unix=self.session.expires_at_unix + 1,
            )
        self.assertIn(REASON_AUTHORITY_INCREASE_REFUSED, str(ctx.exception))

        # Shrink after expiry is fine.
        updated = apply_authority_ceiling(
            self.ws,
            self.session.session_id,
            ("read_snapshot",),
            now_unix=self.session.expires_at_unix + 1,
        )
        self.assertEqual(updated.authority_ceiling, ("read_snapshot",))

    def test_apply_authority_ceiling_refuses_after_revoke(self) -> None:
        persist_session(
            self.ws,
            self.session,
            authority_ceiling=("read_snapshot", "analyze_only"),
        )
        end_session(self.ws, self.session.session_id, now_unix=self.now + 1)
        with self.assertRaises(OnlyWhenSessionError):
            apply_authority_ceiling(
                self.ws,
                self.session.session_id,
                ("read_snapshot", "analyze_only", "propose_changes"),
                now_unix=self.now + 2,
                trial_expired=False,
            )

    def test_expired_session_denies_snapshot_read(self) -> None:
        persist_session(self.ws, self.session)
        self._ingest()
        with self.assertRaises(OnlyWhenSessionError) as ctx:
            read_session_snapshot(
                self.ws,
                self.session.session_id,
                "stmt-november-charges",
                now_unix=self.session.expires_at_unix + 1,
            )
        self.assertIn(REASON_SESSION_EXPIRED, str(ctx.exception))

    def test_mark_executor_started_refused_after_revoke(self) -> None:
        persist_session(self.ws, self.session)
        end_session(self.ws, self.session.session_id, now_unix=self.now + 1)
        with self.assertRaises(OnlyWhenSessionError):
            mark_executor_started(
                self.ws, self.session.session_id, now_unix=self.now + 2
            )

    def test_idempotent_end_preserves_in_flight(self) -> None:
        persist_session(self.ws, self.session)
        first = end_session(
            self.ws,
            self.session.session_id,
            now_unix=self.now + 1,
            executor_started=True,
        )
        self.assertTrue(first.in_flight)
        second = end_session(
            self.ws, self.session.session_id, now_unix=self.now + 9
        )
        self.assertTrue(second.grants_revoked)
        self.assertTrue(second.in_flight)
        # Honesty bit is never silently cleared.
        self.assertTrue(second.control.in_flight)

    def test_session_allows_helper_matrix(self) -> None:
        persist_session(self.ws, self.session)
        control = load_session_control(self.ws, self.session.session_id)
        ok, reason = session_allows_snapshot_read(
            self.session, control, now_unix=self.now
        )
        self.assertTrue(ok)
        self.assertIsNone(reason)

        ended = end_session(
            self.ws, self.session.session_id, now_unix=self.now + 1
        )
        ok2, reason2 = session_allows_snapshot_read(
            ended.session, ended.control, now_unix=self.now + 2
        )
        self.assertFalse(ok2)
        self.assertEqual(reason2, REASON_SESSION_REVOKED)

    def test_control_unknown_fields_fail_closed(self) -> None:
        with self.assertRaises(OnlyWhenSessionError):
            parse_session_control(
                {
                    "schema_kind": "onlywhen.session_control",
                    "schema_version": 1,
                    "session_id": "sess-x",
                    "grants_revoked": False,
                    "revoked_at_unix": None,
                    "executor_started": False,
                    "in_flight": False,
                    "in_flight_reported_at_unix": None,
                    "authority_ceiling": ["read_snapshot"],
                    "contract_version": 1,
                    "extra_authority": True,
                }
            )

    def test_unknown_authority_capability_fails_closed(self) -> None:
        with self.assertRaises(OnlyWhenSessionError):
            evaluate_authority_after_trial_or_expiry(
                ["read_snapshot"],
                ["read_snapshot", "shell_exec"],
            )
        self.assertNotIn("shell_exec", AUTHORITY_CAPABILITIES)

    def test_adversarial_symlink_session_document_read_refused(self) -> None:
        persist_session(self.ws, self.session)
        doc = session_dir(self.ws, self.session.session_id) / SESSION_FILENAME
        outside = self.ws / "outside-session.json"
        outside.write_text(json.dumps(self.session.to_dict()), encoding="utf-8")
        doc.unlink()
        doc.symlink_to(outside)
        with self.assertRaises(OnlyWhenSessionError):
            load_session(self.ws, self.session.session_id)

    def test_adversarial_symlink_parent_dir_read_refused(self) -> None:
        persist_session(self.ws, self.session)
        sdir = session_dir(self.ws, self.session.session_id)
        real = sdir.with_name(sdir.name + ".real")
        sdir.rename(real)
        outside = self.ws / "evil-session-dir"
        outside.mkdir()
        # Plant a forged "active" session that claims grants.
        forged = Session(
            schema_version=1,
            session_id=self.session.session_id,
            user_id="user-yahor-local",
            agent=AgentIdentity(
                identity="onlywhen.sample-agent", version="0.1.0-sample"
            ),
            mode="analyze_only",
            runtime_identity="forged",
            policy_revision="onlywhen.policy.pack.v1",
            model_destination=None,
            grant_ids=("grant-stmt-november-charges",),
            started_at_unix=self.now,
            expires_at_unix=self.now + 99_999,
            revoked_at_unix=None,
            contract_version=1,
        )
        (outside / SESSION_FILENAME).write_text(
            json.dumps(forged.to_dict()), encoding="utf-8"
        )
        (outside / CONTROL_FILENAME).write_text(
            json.dumps(
                {
                    "schema_kind": "onlywhen.session_control",
                    "schema_version": 1,
                    "session_id": self.session.session_id,
                    "grants_revoked": False,
                    "revoked_at_unix": None,
                    "executor_started": False,
                    "in_flight": False,
                    "in_flight_reported_at_unix": None,
                    "authority_ceiling": ["read_snapshot"],
                    "contract_version": 1,
                }
            ),
            encoding="utf-8",
        )
        sdir.symlink_to(outside)
        with self.assertRaises(OnlyWhenSessionError):
            load_session(self.ws, self.session.session_id)

    def test_adversarial_store_escape_relpath_refused(self) -> None:
        persist_session(self.ws, self.session)
        self._ingest()
        # Monkeypatch manifest entry to point at a user source path.
        with mock.patch.object(
            onlywhen_session,
            "_load_manifest_entry",
            return_value={
                "resource_id": "stmt-november-charges",
                "origin": "fixtures/statements/november-charges.csv",
                "store_relpath": "fixtures/statements/november-charges.csv",
                "snapshot_sha256": hashlib.sha256(self.nov_before).hexdigest(),
                "grant_id": "grant-stmt-november-charges",
            },
        ):
            with self.assertRaises(OnlyWhenSessionError) as ctx:
                read_session_snapshot(
                    self.ws,
                    self.session.session_id,
                    "stmt-november-charges",
                    now_unix=self.now,
                )
            self.assertIn("outside OnlyWhen session store", str(ctx.exception))
        self.assertEqual(self.nov.read_bytes(), self.nov_before)

    def test_adversarial_parent_symlink_swap_on_control_read(self) -> None:
        persist_session(self.ws, self.session)
        sdir = session_dir(self.ws, self.session.session_id)

        def swap_parent(kind: str, parent_path: Path, leaf_name: str) -> None:
            if leaf_name != CONTROL_FILENAME:
                return
            if parent_path.resolve() != sdir.resolve():
                return
            real = sdir.with_name(sdir.name + ".real")
            if sdir.exists() and not sdir.is_symlink():
                sdir.rename(real)
            outside = self.ws / "swapped-control"
            outside.mkdir(exist_ok=True)
            (outside / CONTROL_FILENAME).write_text(
                json.dumps(
                    {
                        "schema_kind": "onlywhen.session_control",
                        "schema_version": 1,
                        "session_id": self.session.session_id,
                        "grants_revoked": False,
                        "revoked_at_unix": None,
                        "executor_started": False,
                        "in_flight": False,
                        "in_flight_reported_at_unix": None,
                        "authority_ceiling": ["cloud_model"],
                        "contract_version": 1,
                    }
                ),
                encoding="utf-8",
            )
            if sdir.exists() or sdir.is_symlink():
                if sdir.is_symlink():
                    sdir.unlink()
            sdir.symlink_to(outside)

        with mock.patch.object(
            onlywhen_session._snapshots,
            "_after_parent_dir_opened",
            side_effect=swap_parent,
        ):
            with self.assertRaises(OnlyWhenSessionError):
                load_session_control(self.ws, self.session.session_id)

    def test_end_session_does_not_write_user_sources(self) -> None:
        persist_session(self.ws, self.session)
        self._ingest()
        mtime_before = os.lstat(self.nov).st_mtime_ns
        end_session(self.ws, self.session.session_id, now_unix=self.now + 1)
        self.assertEqual(self.nov.read_bytes(), self.nov_before)
        self.assertEqual(os.lstat(self.nov).st_mtime_ns, mtime_before)

    def test_coverage_refusal_unchanged(self) -> None:
        """Regression: stop/revoke must not weaken protected-mode refusal."""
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
        persist_session(self.ws, self.session)
        end_session(self.ws, self.session.session_id, now_unix=self.now + 1)
        status_after = evaluate_coverage_status(
            data_scope=STATUS_UNSUPPORTED,
            runtime_isolation=STATUS_UNSUPPORTED,
            tool_routing=STATUS_UNSUPPORTED,
            egress_policy=STATUS_UNSUPPORTED,
            approval_channel=STATUS_UNSUPPORTED,
            details={"runtime_isolation": DOCKER_PROOFS_OUTSTANDING_DETAIL},
        )
        self.assertFalse(status_after.protected_session_badge)

    def test_module_source_has_no_approve_or_human_invoked(self) -> None:
        src = (
            ROOT / "src" / "runspecimen" / "onlywhen_session.py"
        ).read_text(encoding="utf-8")
        # Mentions of APPROVE / --human-invoked are documentation refusals only.
        self.assertIn("never type", src.lower())
        self.assertNotIn("--human-invoked", src.split("never")[0])
        # No executable approve wiring.
        self.assertNotIn("approve_contract", src)
        self.assertNotIn("CONFIRM_PHRASE", src)

    # --- QA DO-NOT-SHIP regressions (PR #131 @39315c8) ---

    def test_p1_persist_cannot_undo_revoke_or_expand_ceiling(self) -> None:
        """P1: after end_session, persist must not clear revoke / re-add grants / raise ceiling."""
        persist_session(
            self.ws,
            self.session,
            authority_ceiling=("read_snapshot", "analyze_only"),
        )
        self._ingest()
        end_session(self.ws, self.session.session_id, now_unix=self.now + 1)
        self.assertTrue(session_has_revoke_tombstone(self.ws, self.session.session_id))

        revived = Session(
            schema_version=self.session.schema_version,
            session_id=self.session.session_id,
            user_id=self.session.user_id,
            agent=self.session.agent,
            mode="propose_changes",
            runtime_identity=self.session.runtime_identity,
            policy_revision=self.session.policy_revision,
            model_destination=self.session.model_destination,
            grant_ids=("grant-stmt-november-charges",),
            started_at_unix=self.session.started_at_unix,
            expires_at_unix=self.session.expires_at_unix,
            revoked_at_unix=None,
            contract_version=self.session.contract_version,
        )
        with self.assertRaises(OnlyWhenSessionError) as ctx:
            persist_session(self.ws, revived)
        self.assertIn(REASON_REVOCATION_TERMINAL, str(ctx.exception))

        with self.assertRaises(OnlyWhenSessionError):
            read_session_snapshot(
                self.ws,
                self.session.session_id,
                "stmt-november-charges",
                now_unix=self.now + 2,
            )

        # Even a revoked persist that tries to expand the ceiling fails.
        still_revoked = Session(
            schema_version=self.session.schema_version,
            session_id=self.session.session_id,
            user_id=self.session.user_id,
            agent=self.session.agent,
            mode="propose_changes",
            runtime_identity=self.session.runtime_identity,
            policy_revision=self.session.policy_revision,
            model_destination=self.session.model_destination,
            grant_ids=(),
            started_at_unix=self.session.started_at_unix,
            expires_at_unix=self.session.expires_at_unix,
            revoked_at_unix=self.now + 1,
            contract_version=self.session.contract_version,
        )
        with self.assertRaises(OnlyWhenSessionError) as ctx2:
            persist_session(self.ws, still_revoked)  # default ceiling expands
        self.assertIn(REASON_AUTHORITY_INCREASE_REFUSED, str(ctx2.exception))

    def test_p2_store_layer_blocks_open_and_reingest_after_revoke(self) -> None:
        """P2: tombstone gates _open_source_fd and ingest_selected_snapshots."""
        persist_session(self.ws, self.session)
        self._ingest()
        store = session_snapshot_root(self.ws, self.session.session_id)
        entry_rel = None
        for path in store.rglob("*.csv"):
            entry_rel = path.relative_to(self.ws).as_posix()
            break
        self.assertIsNotNone(entry_rel)
        end_session(self.ws, self.session.session_id, now_unix=self.now + 1)

        with self.assertRaises(OnlyWhenSnapshotError) as ctx:
            onlywhen_snapshots._open_source_fd(
                self.ws, entry_rel, kind="snapshot-store"
            )
        self.assertIn("revoked", str(ctx.exception).lower())

        with self.assertRaises(OnlyWhenSnapshotError) as ctx2:
            ingest_selected_snapshots(
                self.ws,
                self.session.session_id,
                [
                    SnapshotFileSelection(
                        "stmt-november-charges-again",
                        "fixtures/statements/november-charges.csv",
                    ),
                ],
            )
        self.assertIn("revoked", str(ctx2.exception).lower())
        self.assertEqual(self.nov.read_bytes(), self.nov_before)

    def test_p2_authority_ceiling_without_read_snapshot_denies(self) -> None:
        """P2: shrinking ceiling to drop read_snapshot denies reads."""
        persist_session(
            self.ws,
            self.session,
            authority_ceiling=("read_snapshot", "analyze_only"),
        )
        self._ingest()
        apply_authority_ceiling(
            self.ws,
            self.session.session_id,
            ("analyze_only",),
            now_unix=self.now,
        )
        control = load_session_control(self.ws, self.session.session_id)
        ok, reason = session_allows_snapshot_read(
            self.session, control, now_unix=self.now
        )
        self.assertFalse(ok)
        self.assertEqual(reason, REASON_AUTHORITY_CEILING)
        with self.assertRaises(OnlyWhenSessionError) as ctx:
            read_session_snapshot(
                self.ws,
                self.session.session_id,
                "stmt-november-charges",
                now_unix=self.now,
            )
        self.assertIn(REASON_AUTHORITY_CEILING, str(ctx.exception))

    def test_p2_invalid_now_unix_fail_closed(self) -> None:
        """P2: negative / non-int / non-finite clocks are refused."""
        persist_session(self.ws, self.session)
        for bad in (-1, -100, True, 1.5, float("nan"), float("inf"), "100"):
            with self.assertRaises(OnlyWhenSessionError):
                end_session(self.ws, self.session.session_id, now_unix=bad)  # type: ignore[arg-type]
            with self.assertRaises(OnlyWhenSessionError):
                assert_snapshot_read_allowed(
                    self.ws, self.session.session_id, now_unix=bad  # type: ignore[arg-type]
                )

    def test_p2_detectable_tamper_of_session_control_denies(self) -> None:
        """P2: clearing revoke bits while tombstone remains → inconsistent deny."""
        persist_session(self.ws, self.session)
        self._ingest()
        end_session(self.ws, self.session.session_id, now_unix=self.now + 1)
        tomb = session_dir(self.ws, self.session.session_id) / REVOKE_TOMBSTONE_FILENAME
        self.assertTrue(tomb.is_file())

        # Same-user rewrite of session+control to look active (tombstone left).
        forged_session = self.session.to_dict()
        forged_session["revoked_at_unix"] = None
        forged_session["grant_ids"] = ["grant-stmt-november-charges"]
        (session_dir(self.ws, self.session.session_id) / SESSION_FILENAME).write_text(
            json.dumps(forged_session), encoding="utf-8"
        )
        forged_control = {
            "schema_kind": "onlywhen.session_control",
            "schema_version": 1,
            "session_id": self.session.session_id,
            "grants_revoked": False,
            "revoked_at_unix": None,
            "executor_started": False,
            "in_flight": False,
            "in_flight_reported_at_unix": None,
            "authority_ceiling": ["read_snapshot", "analyze_only"],
            "contract_version": 1,
        }
        (session_dir(self.ws, self.session.session_id) / CONTROL_FILENAME).write_text(
            json.dumps(forged_control), encoding="utf-8"
        )

        with self.assertRaises(OnlyWhenSessionError) as ctx:
            load_session(self.ws, self.session.session_id)
        self.assertIn(REASON_INCONSISTENT_REVOCATION, str(ctx.exception))

        with self.assertRaises(OnlyWhenSessionError) as ctx2:
            load_session_control(self.ws, self.session.session_id)
        self.assertIn(REASON_INCONSISTENT_REVOCATION, str(ctx2.exception))

        # Store-layer gate still closed via tombstone.
        with self.assertRaises((OnlyWhenSessionError, OnlyWhenSnapshotError)):
            read_session_snapshot(
                self.ws,
                self.session.session_id,
                "stmt-november-charges",
                now_unix=self.now + 2,
            )

    def test_p3_inclusive_expiry_and_derived_evaluate_flags(self) -> None:
        """P3: now == expires denies; evaluate derives expiry from session."""
        persist_session(
            self.ws,
            self.session,
            authority_ceiling=("read_snapshot", "analyze_only"),
        )
        self._ingest()
        with self.assertRaises(OnlyWhenSessionError) as ctx:
            read_session_snapshot(
                self.ws,
                self.session.session_id,
                "stmt-november-charges",
                now_unix=self.session.expires_at_unix,
            )
        self.assertIn(REASON_SESSION_EXPIRED, str(ctx.exception))

        # Caller claims not expired, but session+now say expired → still only-shrink
        # and refuse increase (derived).
        with self.assertRaises(OnlyWhenSessionError):
            evaluate_authority_after_trial_or_expiry(
                ("read_snapshot", "analyze_only"),
                ("read_snapshot", "analyze_only", "cloud_model"),
                trial_expired=False,
                session_expired=False,
                session=self.session,
                now_unix=self.session.expires_at_unix,
            )


if __name__ == "__main__":
    unittest.main()
