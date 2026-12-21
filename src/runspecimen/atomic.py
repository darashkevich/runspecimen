"""Atomic file writes for crash-safe state."""

from __future__ import annotations

import errno
import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any, Optional

from runspecimen.errors import PathEscapeError
from runspecimen.paths import assert_control_plane_not_symlinked, ensure_dir


def _cloexec(flags: int) -> int:
    if hasattr(os, "O_CLOEXEC"):
        return flags | os.O_CLOEXEC
    return flags


def atomic_write_bytes_via_dir_fd(
    dir_fd: int,
    name: str,
    data: bytes,
    *,
    tmp_prefix: Optional[str] = None,
) -> None:
    """Atomically write ``name`` relative to a held directory fd.

    Creates a temp leaf with ``O_CREAT|O_EXCL|O_NOFOLLOW`` via ``dir_fd``,
    fsyncs the file, ``os.replace``s with ``src_dir_fd``/``dst_dir_fd``, then
    fsyncs the directory. Callers must open ``dir_fd`` with a nofollow walk so
    a parent-component symlink swap cannot redirect the write.
    """
    if not isinstance(dir_fd, int) or dir_fd < 0:
        raise PathEscapeError("atomic write requires a valid directory fd")
    if not isinstance(name, str) or not name or name in {".", ".."} or "/" in name:
        raise PathEscapeError(f"atomic write leaf name refused: {name!r}")
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("atomic write data must be bytes")
    if tmp_prefix is not None:
        if (
            not isinstance(tmp_prefix, str)
            or not tmp_prefix
            or "/" in tmp_prefix
            or ".." in tmp_prefix
        ):
            raise PathEscapeError(
                f"atomic write tmp_prefix refused: {tmp_prefix!r}"
            )

    # Refuse replacing through an existing symlink leaf (nofollow lstat).
    try:
        existing = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        existing = None
    except OSError as exc:
        if getattr(exc, "errno", None) in {errno.ELOOP, errno.EPERM}:
            raise PathEscapeError(
                f"refusing to write through a symlink leaf: {name}"
            ) from exc
        raise
    else:
        if stat.S_ISLNK(existing.st_mode):
            raise PathEscapeError(f"refusing to write through a symlink leaf: {name}")
        if not stat.S_ISREG(existing.st_mode):
            raise PathEscapeError(
                f"refusing to write to non-regular leaf: {name}"
            )

    prefix = tmp_prefix if tmp_prefix is not None else f".{name}."
    flags = _cloexec(os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW

    tmp_name: Optional[str] = None
    fd = -1
    try:
        for _ in range(128):
            candidate = f"{prefix}{os.urandom(8).hex()}.tmp"
            try:
                # 0o600 regardless of umask; do not broaden existing modes.
                fd = os.open(candidate, flags, 0o600, dir_fd=dir_fd)
            except FileExistsError:
                continue
            except OSError as exc:
                if getattr(exc, "errno", None) in {errno.ELOOP, errno.EPERM}:
                    raise PathEscapeError(
                        f"refusing symlink temp leaf under dir_fd: {candidate}"
                    ) from exc
                raise
            tmp_name = candidate
            break
        if tmp_name is None or fd < 0:
            raise PathEscapeError("could not create exclusive temp leaf via dir_fd")

        try:
            view = memoryview(data)
            written = 0
            while written < len(view):
                n = os.write(fd, view[written:])
                if n <= 0:
                    raise OSError("short write during atomic dir_fd write")
                written += n
            os.fsync(fd)
        finally:
            # Release ownership before close so a raising close() cannot be
            # retried by the outer cleanup (never double-close).
            close_fd = fd
            fd = -1
            os.close(close_fd)

        os.replace(tmp_name, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        tmp_name = None
        os.fsync(dir_fd)
    except Exception:
        if fd >= 0:
            close_fd = fd
            fd = -1
            try:
                os.close(close_fd)
            except OSError:
                pass
        if tmp_name is not None:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass
        raise


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    assert_control_plane_not_symlinked(path)
    if path.is_symlink():
        raise PathEscapeError(
            f"refusing to write through a symlink: {path} -> {path.resolve()}"
        )
    ensure_dir(path.parent)
    if path.parent.is_symlink():
        raise PathEscapeError(
            f"refusing to write through a symlink directory: {path.parent}"
        )
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        # Best-effort directory fsync for durability on crash.
        try:
            dir_fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except Exception:  # noqa: BLE001 — cleanup temp file on write failure; re-raises
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    atomic_write_bytes(path, text.encode(encoding))


def atomic_write_json(path: Path, obj: Any, *, sort_keys: bool = True) -> None:
    payload = json.dumps(obj, indent=2, sort_keys=sort_keys, separators=(",", ": ")) + "\n"
    atomic_write_text(path, payload)


def read_text_nofollow(path: Path, *, encoding: str = "utf-8") -> str:
    """Read a regular file without following a symlink."""
    if path.is_symlink():
        raise PathEscapeError(f"refusing to follow a symlink: {path}")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        if getattr(exc, "errno", None) in {errno.ELOOP, errno.EPERM} or path.is_symlink():
            raise PathEscapeError(f"refusing to follow a symlink: {path}") from exc
        raise
    try:
        info = os.fstat(fd)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise PathEscapeError(f"refusing to follow a symlink: {path}")
        with os.fdopen(fd, "r", encoding=encoding) as fh:
            fd = -1
            return fh.read()
    finally:
        if fd >= 0:
            os.close(fd)


def read_json_nofollow(path: Path) -> Any:
    return json.loads(read_text_nofollow(path))


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)
