"""Unit tests for the cross-platform filelock module."""

from __future__ import annotations

import multiprocessing
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.errors import PathEscapeError
from runspecimen.filelock import (
    LOCK_EX,
    LOCK_NB,
    LOCK_UN,
    assert_lock_target_safe,
    flock,
)
from runspecimen.paths import open_regular_nofollow


def _child_hold_lock(path: str, ready, release, done) -> None:
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))
    from runspecimen.filelock import LOCK_EX, LOCK_UN, flock
    from runspecimen.paths import open_regular_nofollow

    fd = open_regular_nofollow(Path(path), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        flock(fd, LOCK_EX)
        ready.set()
        release.wait(timeout=30)
        flock(fd, LOCK_UN)
    finally:
        os.close(fd)
        done.set()


class TestFileLock(unittest.TestCase):
    def test_exclusive_contention_nonblocking(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rs-filelock-") as raw:
            path = Path(raw) / "lock"
            ctx = multiprocessing.get_context("spawn")
            ready = ctx.Event()
            release = ctx.Event()
            done = ctx.Event()
            proc = ctx.Process(
                target=_child_hold_lock,
                args=(str(path), ready, release, done),
            )
            proc.start()
            self.assertTrue(ready.wait(timeout=10), "child failed to acquire lock")

            fd = open_regular_nofollow(path, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                with self.assertRaises(BlockingIOError):
                    flock(fd, LOCK_EX | LOCK_NB)
            finally:
                os.close(fd)

            release.set()
            proc.join(timeout=10)
            self.assertTrue(done.is_set() or done.wait(timeout=5))
            self.assertEqual(proc.exitcode, 0)

            fd = open_regular_nofollow(path, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                flock(fd, LOCK_EX | LOCK_NB)
                flock(fd, LOCK_UN)
            finally:
                os.close(fd)

    def test_release_on_close(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rs-filelock-close-") as raw:
            path = Path(raw) / "lock"
            fd = open_regular_nofollow(path, os.O_RDWR | os.O_CREAT, 0o644)
            flock(fd, LOCK_EX)
            os.close(fd)  # unlocks on close (POSIX flock and Win32 handle close)

            fd2 = open_regular_nofollow(path, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                flock(fd2, LOCK_EX | LOCK_NB)
                flock(fd2, LOCK_UN)
            finally:
                os.close(fd2)

    def test_fail_closed_on_symlink(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rs-filelock-symlink-") as raw:
            root = Path(raw)
            target = root / "target"
            target.write_text("x", encoding="utf-8")
            link = root / "link"
            try:
                link.symlink_to(target)
            except OSError as exc:
                raise unittest.SkipTest(f"symlink creation unavailable: {exc}") from exc

            with self.assertRaises(PathEscapeError):
                assert_lock_target_safe(link)
            with self.assertRaises(PathEscapeError):
                open_regular_nofollow(link, os.O_RDWR | os.O_CREAT, 0o644)

    def test_threaded_exclusive_serializes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rs-filelock-thr-") as raw:
            path = Path(raw) / "lock"
            order: list[int] = []
            barrier = threading.Barrier(2)

            def worker(idx: int) -> None:
                fd = open_regular_nofollow(path, os.O_RDWR | os.O_CREAT, 0o644)
                try:
                    barrier.wait(timeout=5)
                    flock(fd, LOCK_EX)
                    order.append(idx)
                    time.sleep(0.05)
                    order.append(idx)
                    flock(fd, LOCK_UN)
                finally:
                    os.close(fd)

            threads = [threading.Thread(target=worker, args=(i,)) for i in (1, 2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            # Under exclusive lock, each worker's pair is contiguous.
            self.assertEqual(len(order), 4)
            self.assertEqual(order[0], order[1])
            self.assertEqual(order[2], order[3])
            self.assertNotEqual(order[0], order[2])


@unittest.skipUnless(sys.platform == "win32", "Windows reparse / LockFileEx behavior")
class TestFileLockWindows(unittest.TestCase):
    """Review fixes for fail-closed reparse checks and blocking LockFileEx errors."""

    def test_dangling_reparse_point_refused_without_exists_gate(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rs-filelock-dangling-") as raw:
            root = Path(raw)
            link = root / "dangling"
            missing_target = root / "does-not-exist"
            try:
                link.symlink_to(missing_target)
            except OSError as exc:
                raise unittest.SkipTest(f"symlink creation unavailable: {exc}") from exc
            self.assertFalse(link.exists(), "dangling reparse must not pass exists()")
            with self.assertRaises(PathEscapeError):
                assert_lock_target_safe(link, allow_missing=False)
            with self.assertRaises(PathEscapeError):
                # Create path must still refuse a dangling reparse at the name.
                assert_lock_target_safe(link, allow_missing=True)
            with self.assertRaises(PathEscapeError):
                open_regular_nofollow(link, os.O_RDWR | os.O_CREAT, 0o644)

    def test_missing_path_allowed_only_for_create(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rs-filelock-missing-") as raw:
            missing = Path(raw) / "absent.lock"
            with self.assertRaises(PathEscapeError):
                assert_lock_target_safe(missing, allow_missing=False)
            assert_lock_target_safe(missing, allow_missing=True)
            fd = open_regular_nofollow(missing, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                flock(fd, LOCK_EX | LOCK_NB)
                flock(fd, LOCK_UN)
            finally:
                os.close(fd)

    def test_invalid_attributes_fail_closed(self) -> None:
        import runspecimen.filelock as filelock

        path = Path(tempfile.gettempdir()) / "rs-filelock-attr-probe"
        real_get = filelock._GetFileAttributesW

        def boom(_name: str) -> int:
            # ACCESS_DENIED — not a missing-file case.
            ctypes_mod = __import__("ctypes")
            ctypes_mod.set_last_error(5)
            return filelock._INVALID_FILE_ATTRIBUTES

        try:
            filelock._GetFileAttributesW = boom  # type: ignore[assignment]
            with self.assertRaises(PathEscapeError) as ctx:
                assert_lock_target_safe(path, allow_missing=True)
            self.assertIn("Win32 error 5", str(ctx.exception))
        finally:
            filelock._GetFileAttributesW = real_get  # type: ignore[assignment]

    def test_lock_violation_blocking_raises_oserror_not_blockingio(self) -> None:
        import runspecimen.filelock as filelock

        with tempfile.TemporaryDirectory(prefix="rs-filelock-blockerr-") as raw:
            path = Path(raw) / "lock"
            fd = open_regular_nofollow(path, os.O_RDWR | os.O_CREAT, 0o644)
            real_lock = filelock._LockFileEx

            def fail_lock(*_args, **_kwargs):
                ctypes_mod = __import__("ctypes")
                ctypes_mod.set_last_error(33)  # ERROR_LOCK_VIOLATION
                return 0

            try:
                filelock._LockFileEx = fail_lock  # type: ignore[assignment]
                with self.assertRaises(OSError) as ctx:
                    flock(fd, LOCK_EX)  # blocking
                self.assertNotIsInstance(ctx.exception, BlockingIOError)
                self.assertEqual(ctx.exception.errno, 33)
            finally:
                filelock._LockFileEx = real_lock  # type: ignore[assignment]
                os.close(fd)

    def test_lock_violation_nonblocking_raises_blockingio(self) -> None:
        import runspecimen.filelock as filelock

        with tempfile.TemporaryDirectory(prefix="rs-filelock-nberr-") as raw:
            path = Path(raw) / "lock"
            fd = open_regular_nofollow(path, os.O_RDWR | os.O_CREAT, 0o644)
            real_lock = filelock._LockFileEx

            def fail_lock(*_args, **_kwargs):
                ctypes_mod = __import__("ctypes")
                ctypes_mod.set_last_error(33)
                return 0

            try:
                filelock._LockFileEx = fail_lock  # type: ignore[assignment]
                with self.assertRaises(BlockingIOError):
                    flock(fd, LOCK_EX | LOCK_NB)
            finally:
                filelock._LockFileEx = real_lock  # type: ignore[assignment]
                os.close(fd)


if __name__ == "__main__":
    unittest.main()
