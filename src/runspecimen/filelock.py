"""Cross-platform advisory file locking for RunSpecimen control-plane locks.

POSIX keeps ``fcntl.flock`` semantics unchanged (advisory, whole-file, unlock
on close, ``LOCK_EX`` / ``LOCK_SH`` / ``LOCK_NB`` / ``LOCK_UN``).

Windows uses ``LockFileEx`` / ``UnlockFileEx`` via ``ctypes`` (stdlib only) so
exclusive, shared, and non-blocking modes are available. Callers that already
open through ``open_regular_nofollow`` keep symlink refusal; this module also
exposes ``assert_lock_target_safe`` for an explicit Windows reparse-point check.
"""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path

from runspecimen.errors import PathEscapeError

__all__ = [
    "LOCK_EX",
    "LOCK_NB",
    "LOCK_SH",
    "LOCK_UN",
    "assert_lock_target_safe",
    "flock",
]

if sys.platform == "win32":  # pragma: no cover - exercised on windows-engine CI
    # Match fcntl flag bit values so callers can OR flags identically.
    LOCK_SH = 1
    LOCK_EX = 2
    LOCK_NB = 4
    LOCK_UN = 8

    import ctypes
    from ctypes import wintypes

    _LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
    _LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
    _ERROR_FILE_NOT_FOUND = 2
    _ERROR_PATH_NOT_FOUND = 3
    _ERROR_LOCK_VIOLATION = 33
    _ERROR_IO_PENDING = 997

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_ulonglong),
            ("InternalHigh", ctypes.c_ulonglong),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _LockFileEx = _kernel32.LockFileEx
    _LockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_OVERLAPPED),
    ]
    _LockFileEx.restype = wintypes.BOOL
    _UnlockFileEx = _kernel32.UnlockFileEx
    _UnlockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_OVERLAPPED),
    ]
    _UnlockFileEx.restype = wintypes.BOOL
    _GetFileAttributesW = _kernel32.GetFileAttributesW
    _GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
    _GetFileAttributesW.restype = wintypes.DWORD
    _FILE_ATTRIBUTE_REPARSE_POINT = 0x400
    _INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF

    import msvcrt

    def _handle_from_fd(fd: int) -> int:
        return msvcrt.get_osfhandle(fd)

    def _overlapped() -> _OVERLAPPED:
        ov = _OVERLAPPED()
        ov.Offset = 0
        ov.OffsetHigh = 0
        ov.hEvent = None
        return ov

    def _lock_win(fd: int, *, exclusive: bool, nonblocking: bool) -> None:
        flags = 0
        if exclusive:
            flags |= _LOCKFILE_EXCLUSIVE_LOCK
        if nonblocking:
            flags |= _LOCKFILE_FAIL_IMMEDIATELY
        handle = wintypes.HANDLE(_handle_from_fd(fd))
        ov = _overlapped()
        # Length 0xFFFFFFFF / 0xFFFFFFFF = entire file (LockFileEx convention).
        ok = _LockFileEx(handle, flags, 0, 0xFFFFFFFF, 0xFFFFFFFF, ctypes.byref(ov))
        if ok:
            return
        err = ctypes.get_last_error()
        # ERROR_LOCK_VIOLATION / ERROR_IO_PENDING map to would-block only for
        # non-blocking acquires; blocking mode keeps a hard OSError.
        if nonblocking and err in {_ERROR_LOCK_VIOLATION, _ERROR_IO_PENDING}:
            raise BlockingIOError(errno.EWOULDBLOCK, "Resource temporarily unavailable")
        raise OSError(err, f"LockFileEx failed with Win32 error {err}")

    def _unlock_win(fd: int) -> None:
        handle = wintypes.HANDLE(_handle_from_fd(fd))
        ov = _overlapped()
        ok = _UnlockFileEx(handle, 0, 0xFFFFFFFF, 0xFFFFFFFF, ctypes.byref(ov))
        if not ok:
            err = ctypes.get_last_error()
            raise OSError(err, f"UnlockFileEx failed with Win32 error {err}")

    def flock(fd: int, operation: int) -> None:
        """Apply a Windows LockFileEx lock matching fcntl.flock flag bits."""
        if operation & LOCK_UN:
            _unlock_win(fd)
            return
        exclusive = bool(operation & LOCK_EX)
        nonblocking = bool(operation & LOCK_NB)
        _lock_win(fd, exclusive=exclusive, nonblocking=nonblocking)

    def _assert_not_reparse_point(path: Path, *, allow_missing: bool) -> None:
        """Fail closed on reparse points and unreadable attributes.

        ``GetFileAttributesW`` does not follow reparse points for the
        ``FILE_ATTRIBUTE_REPARSE_POINT`` bit, so dangling symlinks/junctions
        are still detected. ``INVALID_FILE_ATTRIBUTES`` is unsafe unless the
        Win32 error is file/path-not-found and the caller is creating the file.
        """
        attrs = _GetFileAttributesW(str(path))
        if attrs == _INVALID_FILE_ATTRIBUTES:
            err = ctypes.get_last_error()
            if allow_missing and err in {_ERROR_FILE_NOT_FOUND, _ERROR_PATH_NOT_FOUND}:
                return
            raise PathEscapeError(
                f"refusing lock target; cannot read attributes for {path} "
                f"(Win32 error {err})"
            )
        if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise PathEscapeError(
                f"refusing to follow a Windows reparse point (symlink/junction): {path}"
            )

else:
    import fcntl

    LOCK_SH = fcntl.LOCK_SH
    LOCK_EX = fcntl.LOCK_EX
    LOCK_NB = fcntl.LOCK_NB
    LOCK_UN = fcntl.LOCK_UN

    def flock(fd: int, operation: int) -> None:
        """POSIX ``fcntl.flock`` — behavior unchanged from direct fcntl use."""
        fcntl.flock(fd, operation)

    def _assert_not_reparse_point(path: Path, *, allow_missing: bool) -> None:
        return


def assert_lock_target_safe(path: Path, *, allow_missing: bool = False) -> None:
    """Refuse symlinks (all platforms) and Windows reparse points/junctions.

    Fail closed: a target that cannot be proven regular is refused.

    On Windows, attributes are always queried (no ``exists()`` gate, which
    would follow reparse points and miss dangling ones). Pass
    ``allow_missing=True`` only for create paths (``O_CREAT`` / ``O_EXCL``);
    then ``ERROR_FILE_NOT_FOUND`` / ``ERROR_PATH_NOT_FOUND`` are allowed.
    """
    path = Path(path)
    try:
        if path.is_symlink():
            raise PathEscapeError(f"refusing to follow a symlink: {path}")
    except OSError as exc:
        raise PathEscapeError(f"refusing to follow a symlink: {path}") from exc
    if sys.platform == "win32":
        _assert_not_reparse_point(path, allow_missing=allow_missing)
