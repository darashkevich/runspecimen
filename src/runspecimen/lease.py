"""Cross-process exclusive workspace execution lease via filelock with PID metadata."""

from __future__ import annotations

import contextlib
import json
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional, Tuple

from runspecimen.atomic import atomic_write_json, read_json_nofollow
from runspecimen.errors import LeaseError, PathEscapeError
from runspecimen.filelock import LOCK_EX, LOCK_NB, LOCK_UN, flock
from runspecimen.paths import (
    LEASE_FILENAME,
    LEASE_META_FILENAME,
    ensure_dir,
    open_regular_nofollow,
    resolve_workspace,
    workspace_state_root,
)


@dataclass
class LeaseMeta:
    pid: int
    created_ts: float
    holder: str

    def to_dict(self) -> dict:
        return {
            "created_ts": self.created_ts,
            "holder": self.holder,
            "pid": self.pid,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "LeaseMeta":
        if not isinstance(data, dict):
            raise TypeError("lease metadata must be a JSON object")
        try:
            pid = data["pid"]
            created_ts = data["created_ts"]
            holder = data["holder"]
        except KeyError as exc:
            raise ValueError("malformed lease metadata") from exc
        # Exact types only: no int()/float()/str() coercion, and no bool
        # (bool is a subclass of int). Non-finite timestamps fail closed.
        if type(pid) is not int:
            raise ValueError("malformed lease metadata")
        if type(created_ts) is bool or type(created_ts) not in (int, float):
            raise ValueError("malformed lease metadata")
        if not math.isfinite(created_ts):
            raise ValueError("malformed lease metadata")
        if type(holder) is not str:
            raise ValueError("malformed lease metadata")
        return cls(pid=pid, created_ts=float(created_ts), holder=holder)


class Lease:
    """Exclusive advisory lock held for the lifetime of the open lock file fd."""

    def __init__(self, lock_dir: Path, *, holder: str) -> None:
        self.lock_dir = ensure_dir(lock_dir)
        self.lock_path = self.lock_dir / LEASE_FILENAME
        self.meta_path = self.lock_dir / LEASE_META_FILENAME
        self.holder = holder
        self._fd: Optional[int] = None
        self.meta: Optional[LeaseMeta] = None

    @classmethod
    def for_workspace(cls, workspace: Path, *, holder: str) -> Lease:
        ws = resolve_workspace(workspace)
        return cls(workspace_state_root(ws), holder=holder)

    @property
    def held(self) -> bool:
        return self._fd is not None

    def fileno(self) -> Optional[int]:
        """Return the lock fd so a child can inherit the flock, or None."""
        return self._fd

    def acquire(self, *, blocking: bool = False) -> None:
        if self._fd is not None:
            return
        try:
            fd = open_regular_nofollow(self.lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        except PathEscapeError as exc:
            raise LeaseError(f"refusing to follow a symlink: {self.lock_path}") from exc
        flags = LOCK_EX
        if not blocking:
            flags |= LOCK_NB
        try:
            flock(fd, flags)
        except OSError as exc:
            os.close(fd)
            existing = None
            try:
                existing = self.read_meta()
            except (LeaseError, PathEscapeError, OSError, ValueError, TypeError):
                existing = None
            detail = ""
            if existing is not None:
                detail = f" (held by pid={existing.pid} holder={existing.holder!r})"
            raise LeaseError(f"workspace execution lease unavailable{detail}") from exc
        # Hold the fd only after flock succeeds; metadata failure must not
        # leave the workspace lease stuck (Astra P2/P3). Cleanup must cover
        # BaseException (KeyboardInterrupt) as well as ordinary errors
        # (Astra run20 P3).
        self._fd = fd
        may_remove_meta = False
        previous_meta: Optional[Tuple[int, int]] = None
        try:
            previous_meta = self._meta_identity()
            may_remove_meta = True
            self.meta = LeaseMeta(
                pid=os.getpid(), created_ts=time.time(), holder=self.holder
            )
            atomic_write_json(self.meta_path, self.meta.to_dict())
        except BaseException as exc:
            self._abandon_acquire(
                previous_meta=previous_meta, may_remove_meta=may_remove_meta
            )
            if isinstance(exc, Exception):
                raise LeaseError(
                    "workspace execution lease metadata failed"
                ) from exc
            raise

    def _meta_identity(self) -> Optional[Tuple[int, int]]:
        """Device and inode of the metadata path itself, or None when absent."""
        try:
            info = os.lstat(self.meta_path)
        except FileNotFoundError:
            return None
        return (info.st_dev, info.st_ino)

    def _abandon_acquire(
        self,
        *,
        previous_meta: Optional[Tuple[int, int]],
        may_remove_meta: bool,
    ) -> None:
        """Undo a failed acquire without replacing the error that caused it.

        Removes metadata only when this attempt wrote it (Astra run22 P3-3).
        ``atomic_write_json`` renames a new file into place, so metadata from
        this attempt has a different inode than whatever was there before; a
        write that failed earlier leaves the previous entry, or a refused
        symlink, untouched.
        """
        fd = self._fd
        self._fd = None
        self.meta = None
        if fd is None:
            return
        try:
            if may_remove_meta:
                with contextlib.suppress(Exception):
                    current_meta = self._meta_identity()
                    if current_meta is not None and current_meta != previous_meta:
                        self.meta_path.unlink()
            with contextlib.suppress(Exception):
                flock(fd, LOCK_UN)
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            try:
                self.meta_path.unlink()
            except FileNotFoundError:
                pass
            flock(self._fd, LOCK_UN)
        finally:
            os.close(self._fd)
            self._fd = None
            self.meta = None

    def read_meta(self) -> Optional[LeaseMeta]:
        if not self.meta_path.exists():
            return None
        try:
            raw = read_json_nofollow(self.meta_path)
        except PathEscapeError:
            # Preserve PathEscapeError for metadata symlink (parent regression
            # test_latest04_lease_meta_symlink_is_refused / Astra run20 P3).
            raise
        except (OSError, ValueError, TypeError, json.JSONDecodeError, OverflowError):
            return None
        if not isinstance(raw, dict):
            return None
        try:
            return LeaseMeta.from_dict(raw)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            json.JSONDecodeError,
            OverflowError,
        ):
            return None

    def is_locked_by_other(self) -> bool:
        """Non-destructive probe: True if another process holds the lease."""
        if self._fd is not None:
            return False
        ensure_dir(self.lock_dir)
        try:
            fd = open_regular_nofollow(self.lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        except PathEscapeError as exc:
            raise LeaseError(f"refusing to follow a symlink: {self.lock_path}") from exc
        try:
            flock(fd, LOCK_EX | LOCK_NB)
        except OSError:
            return True
        else:
            flock(fd, LOCK_UN)
            return False
        finally:
            os.close(fd)


@contextlib.contextmanager
def hold_lease(lock_dir: Path, *, holder: str, blocking: bool = False) -> Iterator[Lease]:
    lease = Lease(lock_dir, holder=holder)
    lease.acquire(blocking=blocking)
    try:
        yield lease
    finally:
        lease.release()


@contextlib.contextmanager
def hold_workspace_lease(
    workspace: Path, *, holder: str, blocking: bool = False
) -> Iterator[Lease]:
    """Exclusive workspace-wide lease for lifecycle mutations."""
    lease = Lease.for_workspace(workspace, holder=holder)
    lease.acquire(blocking=blocking)
    try:
        yield lease
    finally:
        lease.release()
