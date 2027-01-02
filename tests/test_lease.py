"""Lease exclusivity tests — workspace-wide execution lease."""

from __future__ import annotations

import errno
import multiprocessing
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import SRC, RunSpecimenTestCase, approve, base_contract, write_contract

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.errors import ApprovalError, LeaseError, PreflightError
from runspecimen.lease import Lease, hold_workspace_lease
from runspecimen.preflight import preflight
from tests.platform_markers import posix_only_reason


def _hold_workspace_lease_until_event(workspace: str, ready_evt, release_evt, done_evt) -> None:
    src = str(Path(__file__).resolve().parents[1] / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    from pathlib import Path as P

    from runspecimen.lease import hold_workspace_lease as _hold

    with _hold(P(workspace), holder="child"):
        ready_evt.set()
        release_evt.wait(timeout=30)
    done_evt.set()


class TestLease(RunSpecimenTestCase):
    def test_concurrent_lease_refusal(self) -> None:
        ctx = multiprocessing.get_context("spawn")
        ready = ctx.Event()
        release = ctx.Event()
        done = ctx.Event()
        proc = ctx.Process(
            target=_hold_workspace_lease_until_event,
            args=(str(self.ws), ready, release, done),
        )
        proc.start()
        self.assertTrue(ready.wait(timeout=10), "child failed to acquire lease")

        other = Lease.for_workspace(self.ws, holder="parent")
        with self.assertRaises(LeaseError):
            other.acquire(blocking=False)
        self.assertTrue(other.is_locked_by_other())

        release.set()
        proc.join(timeout=10)
        self.assertTrue(done.is_set() or done.wait(timeout=5))
        self.assertEqual(proc.exitcode, 0)

        other.acquire(blocking=False)
        other.release()

    def test_cross_process_different_run_ids_share_workspace_lease(self) -> None:
        """Holding the lease for any reason blocks lifecycle on a different run_id."""
        c_a = write_contract(self.ws, "a.json", base_contract(run_id="run-a"))
        c_b = write_contract(
            self.ws,
            "b.json",
            base_contract(run_id="run-b", outputs={"required": ["outputs/b.json"]}),
        )
        # Approve run-a first while lease is free.
        approve(self.ws, c_a)

        ctx = multiprocessing.get_context("spawn")
        ready = ctx.Event()
        release = ctx.Event()
        done = ctx.Event()
        proc = ctx.Process(
            target=_hold_workspace_lease_until_event,
            args=(str(self.ws), ready, release, done),
        )
        proc.start()
        self.assertTrue(ready.wait(timeout=10))

        with self.assertRaises(ApprovalError):
            approve(self.ws, c_b)
        with self.assertRaises(PreflightError):
            preflight(contract_path=c_a, workspace=self.ws)

        release.set()
        proc.join(timeout=10)
        self.assertEqual(proc.exitcode, 0)

    def test_hold_workspace_lease_context(self) -> None:
        with hold_workspace_lease(self.ws, holder="t") as lease:
            self.assertTrue(lease.held)
            assert lease.meta is not None
            self.assertEqual(lease.meta.holder, "t")
        self.assertFalse(lease.held)
        self.assertIsNone(lease.read_meta())

    @posix_only_reason(
        "POSIX inode-follows-flock: unlink while held replaces the path; "
        "Windows LockFileEx refuses unlink of an open lock (WinError 32)"
    )
    def test_same_user_unlink_replaces_the_held_lease(self) -> None:
        """A workspace lease is not guarantee (2). flock follows the inode, not the path."""
        first = Lease.for_workspace(self.ws, holder="first")
        first.acquire()
        assert first.meta is not None
        held_inode = first.lock_path.stat().st_ino
        os.unlink(first.lock_path)
        second = Lease.for_workspace(self.ws, holder="second")
        second.acquire()
        assert second.meta is not None
        self.assertTrue(first.held)
        self.assertTrue(second.held)
        self.assertNotEqual(held_inode, second.lock_path.stat().st_ino)
        self.assertEqual(second.meta.holder, "second")
        saved = (self.ws / ".runspecimen" / "consumed-marker")
        saved.write_bytes(b"consumed\n")
        copy = saved.read_bytes()
        saved.unlink()
        saved.write_bytes(copy)
        self.assertEqual(saved.read_bytes(), b"consumed\n")
        first.release()
        second.release()

    @unittest.skipUnless(sys.platform == "win32", "Windows locked-file unlink semantics")
    def test_unlink_held_lease_fails_while_locked(self) -> None:
        """Windows refuses unlink of an open LockFileEx-held lease (stricter than POSIX)."""
        lease = Lease.for_workspace(self.ws, holder="held")
        lease.acquire()
        try:
            with self.assertRaises(PermissionError):
                os.unlink(lease.lock_path)
            self.assertTrue(lease.lock_path.exists())
            self.assertTrue(lease.held)
        finally:
            # Release before tearDown so TemporaryDirectory rmtree can delete the lock.
            lease.release()

    def test_status_metadata_only_describes_active_holder(self) -> None:
        from runspecimen.status import status_for

        lease = Lease.for_workspace(self.ws, holder="short-lived")
        lease.acquire()
        lease.release()
        doc = status_for(workspace=self.ws, campaign_id="camp", run_id="unused")
        self.assertFalse(doc["workspace_lease_held_by_other"])
        self.assertIsNone(doc["lease_meta"])

    def test_lease_meta_overflow_is_malformed_not_escape(self) -> None:
        """Oversized numeric metadata must not escape acquire (Astra run20 P3)."""
        from runspecimen.lease import LeaseMeta
        from runspecimen.paths import LEASE_META_FILENAME, workspace_state_root

        with self.assertRaises(ValueError):
            LeaseMeta.from_dict(
                {"pid": 1e400, "created_ts": 1, "holder": "busy"}
            )

        # Hold the lease, then poison meta with a non-JSON-finite float token
        # that json.loads accepts as float('inf') and int() overflows on.
        holder = Lease.for_workspace(self.ws, holder="holder")
        holder.acquire()
        try:
            meta_path = workspace_state_root(self.ws) / LEASE_META_FILENAME
            meta_path.write_text(
                '{"pid":1e400,"created_ts":1,"holder":"busy"}\n',
                encoding="utf-8",
            )
            probe = Lease.for_workspace(self.ws, holder="probe")
            with self.assertRaises(LeaseError) as ctx:
                probe.acquire(blocking=False)
            self.assertIn("unavailable", str(ctx.exception).lower())
            # Malformed meta must not leave OverflowError escaping read_meta.
            self.assertIsNone(probe.read_meta())
        finally:
            holder.release()

    def test_lease_meta_rejects_coerced_and_nonfinite_fields(self) -> None:
        """pid/created_ts/holder must be exact types; inf/nan refuse (P3-12)."""
        from runspecimen.lease import LeaseMeta

        ok = LeaseMeta.from_dict(
            {"pid": 1, "created_ts": 1.5, "holder": "busy"}
        )
        self.assertEqual(ok.pid, 1)
        self.assertEqual(ok.created_ts, 1.5)
        self.assertEqual(ok.holder, "busy")
        ok_int_ts = LeaseMeta.from_dict(
            {"pid": 7, "created_ts": 2, "holder": "busy"}
        )
        self.assertEqual(ok_int_ts.pid, 7)
        self.assertEqual(ok_int_ts.holder, "busy")

        refused = (
            {"pid": True, "created_ts": 1.5, "holder": "busy"},
            {"pid": 1, "created_ts": float("inf"), "holder": "busy"},
            {"pid": 1, "created_ts": float("nan"), "holder": "busy"},
            {"pid": 1, "created_ts": "1.5", "holder": "busy"},
            {"pid": 1, "created_ts": 1.5, "holder": 1},
            {"pid": "1", "created_ts": 1.5, "holder": "busy"},
            {"pid": 1, "created_ts": True, "holder": "busy"},
        )
        for payload in refused:
            with self.subTest(payload=payload):
                with self.assertRaises((TypeError, ValueError)):
                    LeaseMeta.from_dict(payload)

    def test_lease_metadata_keyboardinterrupt_releases_lock(self) -> None:
        """Interrupted meta write must unlock/close then re-raise (run20 P3)."""
        import runspecimen.lease as lease_mod

        original = lease_mod.atomic_write_json

        def _boom(*_args, **_kwargs):
            raise KeyboardInterrupt()

        lease_mod.atomic_write_json = _boom  # type: ignore[assignment]
        lease = Lease.for_workspace(self.ws, holder="interrupt")
        try:
            with self.assertRaises(KeyboardInterrupt):
                lease.acquire(blocking=False)
        finally:
            lease_mod.atomic_write_json = original
        self.assertFalse(lease.held)
        probe = Lease.for_workspace(self.ws, holder="after-interrupt")
        self.assertFalse(probe.is_locked_by_other())
        probe.acquire(blocking=False)
        probe.release()

    def _meta_path(self) -> Path:
        from runspecimen.paths import LEASE_META_FILENAME, workspace_state_root

        return workspace_state_root(self.ws) / LEASE_META_FILENAME

    def _assert_lease_free(self, failed: Lease) -> None:
        self.assertFalse(failed.held)
        self.assertIsNone(failed.meta)
        probe = Lease.for_workspace(self.ws, holder="probe")
        self.assertFalse(probe.is_locked_by_other())

    def test_failed_metadata_write_keeps_existing_metadata(self) -> None:
        """ENOSPC must not delete metadata this attempt never wrote (run22 P3-3)."""
        lease = Lease.for_workspace(self.ws, holder="no-space")
        meta_path = self._meta_path()
        earlier = b'{"created_ts":1.0,"holder":"crashed","pid":1}\n'
        meta_path.write_bytes(earlier)
        with mock.patch(
            "runspecimen.lease.atomic_write_json",
            side_effect=OSError(errno.ENOSPC, "No space left on device"),
        ):
            with self.assertRaises(LeaseError) as ctx:
                lease.acquire()
        assert isinstance(ctx.exception.__cause__, OSError)
        self.assertEqual(ctx.exception.__cause__.errno, errno.ENOSPC)
        self.assertEqual(meta_path.read_bytes(), earlier)
        self._assert_lease_free(lease)

    @posix_only_reason("creating symlinks needs a privilege on Windows")
    def test_refused_metadata_symlink_is_not_deleted(self) -> None:
        """A refused symlink is evidence, not something to clean up (run22 P3-3)."""
        lease = Lease.for_workspace(self.ws, holder="symlink")
        meta_path = self._meta_path()
        target = self.ws / "elsewhere.json"
        target.write_bytes(b"{}\n")
        meta_path.symlink_to(target)
        with self.assertRaises(LeaseError):
            lease.acquire()
        self.assertTrue(meta_path.is_symlink())
        self.assertEqual(target.read_bytes(), b"{}\n")
        self._assert_lease_free(lease)

    def test_failure_after_metadata_write_removes_only_own_metadata(self) -> None:
        """Metadata written by the failed attempt must not name a dead holder."""
        import runspecimen.lease as lease_mod

        original = lease_mod.atomic_write_json

        def _write_then_interrupt(path, doc):
            original(path, doc)
            raise KeyboardInterrupt()

        for earlier in (None, b'{"created_ts":1.0,"holder":"crashed","pid":1}\n'):
            with self.subTest(replaced_existing=earlier is not None):
                lease = Lease.for_workspace(self.ws, holder="interrupted")
                if earlier is not None:
                    self._meta_path().write_bytes(earlier)
                with mock.patch.object(
                    lease_mod, "atomic_write_json", _write_then_interrupt
                ):
                    with self.assertRaises(KeyboardInterrupt):
                        lease.acquire()
                self.assertFalse(self._meta_path().exists())
                self._assert_lease_free(lease)

    def test_cleanup_errors_do_not_mask_the_original_error(self) -> None:
        """PermissionError during cleanup must not replace the cause (run22 P3-3)."""
        import runspecimen.lease as lease_mod

        original_write = lease_mod.atomic_write_json
        real_flock = lease_mod.flock

        def _refuse_unlock(fd, flags):
            if flags == lease_mod.LOCK_UN:
                raise PermissionError("unlock refused")
            return real_flock(fd, flags)

        for error, expected in (
            (KeyboardInterrupt(), KeyboardInterrupt),
            (OSError(errno.EIO, "I/O error"), LeaseError),
        ):

            def _write_then_fail(path, doc, _error=error):
                original_write(path, doc)
                raise _error

            with self.subTest(error=type(error).__name__):
                lease = Lease.for_workspace(self.ws, holder="masked")
                with mock.patch.object(
                    lease_mod, "atomic_write_json", _write_then_fail
                ), mock.patch.object(
                    Path, "unlink", side_effect=PermissionError("unlink refused")
                ) as unlink, mock.patch.object(lease_mod, "flock", _refuse_unlock):
                    with self.assertRaises(expected) as ctx:
                        lease.acquire()
                unlink.assert_called_once()
                raised = ctx.exception
                self.assertIs(
                    raised.__cause__ if expected is LeaseError else raised, error
                )
                # Closing the descriptor frees the lock even when unlock failed.
                self._assert_lease_free(lease)

    def test_uninspectable_metadata_is_left_alone(self) -> None:
        """If the earlier entry cannot be identified, nothing may be deleted."""
        lease = Lease.for_workspace(self.ws, holder="blind")
        meta_path = self._meta_path()
        meta_path.write_bytes(b"{}\n")
        with mock.patch.object(
            lease, "_meta_identity", side_effect=PermissionError("lstat refused")
        ):
            with self.assertRaises(LeaseError):
                lease.acquire()
        self.assertEqual(meta_path.read_bytes(), b"{}\n")
        self._assert_lease_free(lease)


if __name__ == "__main__":
    unittest.main()
