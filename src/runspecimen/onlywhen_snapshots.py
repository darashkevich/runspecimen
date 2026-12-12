"""OnlyWhen immutable snapshot ingestion (OW-M1-03).

Copy user-selected files into an app-owned session snapshot store, hash them,
enforce size bounds, and emit ``DataGrant`` objects that list **only** those
selected paths. Never writes to source paths. No model calls. No network.

Fail closed
-----------
* Path escape / ``..`` / absolute paths refuse.
* Symlinks refused via **dirfd** component walks (``O_DIRECTORY|O_NOFOLLOW``
  per directory component; leaf ``O_NOFOLLOW``). Leaf-only ``O_NOFOLLOW`` is
  not enough — parent-component symlink TOCTOU is closed by holding dir fds.
* Devices, fifos, sockets, and directories refuse.
* Hardlinked sources (``st_nlink > 1``) refuse (alias / TOCTOU).
* Destinations created with ``O_CREAT|O_EXCL|O_NOFOLLOW`` relative to a held
  parent dir fd (``os.mkdir(..., dir_fd=...)`` then reopen nofollow).
* Oversized files (per-file or total) refuse.
* Multi-select failure rolls back copies from that ingest (all-or-nothing)
  via held parent dir fds + inode checks — never path-based ``unlink``
  (intermediate symlink swaps must not delete outside victims).
* Selections that collide after Unicode NFC + casefold refuse.
* Platforms without ``dir_fd`` / ``O_DIRECTORY`` / ``O_NOFOLLOW`` refuse.

Proposal ``target.path`` string traversal rules live in
``onlywhen_schemas.validate_onlywhen_relpath`` (wired into ``_parse_target``);
filesystem symlink / hardlink checks for targets are
``assert_proposal_target_path_safe`` here (same dirfd walk).
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterator, Mapping, Sequence

from runspecimen.errors import PathEscapeError, RunSpecimenError
from runspecimen.onlywhen_schemas import (
    FIRST_PACK_OPERATIONS,
    SCHEMA_KIND_DATA_GRANT,
    DataGrant,
    OnlyWhenSchemaError,
    parse_data_grant,
    validate_onlywhen_relpath,
)
from runspecimen.paths import (
    ensure_within,
    resolve_workspace,
    validate_id,
    workspace_state_root,
)

CURRENT_SNAPSHOT_SCHEMA_VERSION = 1
SUPPORTED_SNAPSHOT_SCHEMA_VERSIONS = frozenset({1})

ONLYWHEN_STATE_SUBDIR = "onlywhen"
SESSIONS_DIRNAME = "sessions"
SNAPSHOTS_DIRNAME = "snapshots"
MANIFEST_FILENAME = "snapshot_manifest.json"
# Create-once revocation marker (OW-M1-09). Written by onlywhen_session.end_session;
# ingest and store opens refuse when present. Never unlinked by engine APIs.
REVOKE_TOMBSTONE_FILENAME = "revoked.tombstone"

# Conservative first-pack bounds for Analyze-only CSV / JSON inputs.
DEFAULT_PER_FILE_BYTE_LIMIT = 1 * 1024 * 1024
DEFAULT_TOTAL_BYTE_LIMIT = 8 * 1024 * 1024

_CHUNK = 1024 * 1024
_MAX_SELECTIONS = 64


class OnlyWhenSnapshotError(RunSpecimenError):
    """Snapshot ingestion refused (fail closed)."""


@dataclass(frozen=True)
class SnapshotFileSelection:
    """One user-selected source file to copy into the session store."""

    resource_id: str
    source_relpath: str

    def to_dict(self) -> dict[str, str]:
        return {
            "resource_id": self.resource_id,
            "source_relpath": self.source_relpath,
        }


@dataclass(frozen=True)
class SnapshotEntry:
    """One ingested copy under the session store."""

    resource_id: str
    origin: str
    store_relpath: str
    snapshot_sha256: str
    byte_size: int
    grant_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "resource_id": self.resource_id,
            "origin": self.origin,
            "store_relpath": self.store_relpath,
            "snapshot_sha256": self.snapshot_sha256,
            "byte_size": self.byte_size,
            "grant_id": self.grant_id,
        }


@dataclass(frozen=True)
class SnapshotIngestResult:
    """Result of copying selected files into the session snapshot store."""

    schema_version: int
    session_id: str
    store_root_relpath: str
    entries: tuple[SnapshotEntry, ...]
    grants: tuple[DataGrant, ...]

    def granted_origins(self) -> tuple[str, ...]:
        """Origins listed by grants — only selected paths."""
        return tuple(g.origin for g in self.grants)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": "onlywhen.snapshot_ingest",
            "schema_version": self.schema_version,
            "session_id": self.session_id,
            "store_root_relpath": self.store_root_relpath,
            "entries": [e.to_dict() for e in self.entries],
            "grants": [g.to_dict() for g in self.grants],
            "granted_origins": list(self.granted_origins()),
        }


def onlywhen_state_root(workspace: Path) -> Path:
    """``.runspecimen/onlywhen`` under the workspace control plane."""
    return workspace_state_root(workspace) / ONLYWHEN_STATE_SUBDIR


def session_snapshot_root(workspace: Path, session_id: str) -> Path:
    """App-owned store for one session's immutable snapshot copies."""
    sid = validate_id(session_id)
    return (
        onlywhen_state_root(workspace)
        / SESSIONS_DIRNAME
        / sid
        / SNAPSHOTS_DIRNAME
    )


def session_revoke_tombstone_path(workspace: Path, session_id: str) -> Path:
    """Path of the create-once revoke tombstone for ``session_id``."""
    sid = validate_id(session_id)
    return onlywhen_state_root(workspace) / SESSIONS_DIRNAME / sid / REVOKE_TOMBSTONE_FILENAME


def session_has_revoke_tombstone(workspace: Path, session_id: str) -> bool:
    """True when a revoke tombstone regular file exists (dirfd / nofollow)."""
    _require_dir_fd_support()
    sid = validate_id(session_id)
    rel_parts = (
        ".runspecimen",
        ONLYWHEN_STATE_SUBDIR,
        SESSIONS_DIRNAME,
        sid,
    )
    try:
        with _held_dir_walk(
            workspace, rel_parts, create=False, label="/".join(rel_parts)
        ) as (parent_fd, parent_path):
            _confirm_parent_path_matches_fd(parent_path, parent_fd)
            try:
                info = _lstatat(
                    parent_fd, REVOKE_TOMBSTONE_FILENAME, path_label=parent_path
                )
            except OnlyWhenSnapshotError as exc:
                msg = str(exc).lower()
                if "does not exist" in msg or "missing" in msg:
                    return False
                raise
            if stat.S_ISLNK(info.st_mode):
                # Symlink tombstone name is hostile; treat as revoked/closed.
                return True
            return stat.S_ISREG(info.st_mode)
    except OnlyWhenSnapshotError as exc:
        msg = str(exc).lower()
        if "missing" in msg or "does not exist" in msg:
            return False
        # Other failures (symlink parents, etc.) fail closed as revoked.
        return True


def assert_session_store_not_revoked(workspace: Path, session_id: str) -> None:
    """Refuse snapshot ingest / store use when the session was ended."""
    sid = validate_id(session_id)
    if session_has_revoke_tombstone(workspace, sid):
        raise OnlyWhenSnapshotError(
            f"session {sid!r} is revoked; snapshot store closed for ingest/read"
        )


def _session_id_from_onlywhen_store_rel(rel: str) -> str | None:
    """Return session id when ``rel`` is under a session snapshot store."""
    parts = PurePosixPath(rel).parts
    # .runspecimen/onlywhen/sessions/<sid>/snapshots/...
    if (
        len(parts) >= 5
        and parts[0] == ".runspecimen"
        and parts[1] == ONLYWHEN_STATE_SUBDIR
        and parts[2] == SESSIONS_DIRNAME
        and parts[4] == SNAPSHOTS_DIRNAME
    ):
        try:
            return validate_id(parts[3])
        except PathEscapeError:
            return None
    return None


def _relpath_or_snapshot_error(value: str, *, label: str) -> str:
    """Wrap schema path validation as ``OnlyWhenSnapshotError``."""
    try:
        return validate_onlywhen_relpath(value, label=label)
    except OnlyWhenSchemaError as exc:
        raise OnlyWhenSnapshotError(str(exc)) from exc


def parse_snapshot_selection(
    raw: SnapshotFileSelection | Mapping[str, Any],
) -> SnapshotFileSelection:
    if isinstance(raw, SnapshotFileSelection):
        resource_id = validate_id(raw.resource_id)
        source = _relpath_or_snapshot_error(
            raw.source_relpath, label="source_relpath"
        )
        return SnapshotFileSelection(resource_id=resource_id, source_relpath=source)
    if not isinstance(raw, Mapping):
        raise OnlyWhenSnapshotError(
            "selection must be a SnapshotFileSelection or mapping"
        )
    unknown = sorted(set(raw) - {"resource_id", "source_relpath"})
    if unknown:
        raise OnlyWhenSnapshotError(
            f"selection contains unknown field(s): {', '.join(unknown)}"
        )
    try:
        resource_id = validate_id(str(raw.get("resource_id") or ""))
    except PathEscapeError as exc:
        raise OnlyWhenSnapshotError(f"resource_id is not a path-safe id: {exc}") from exc
    source_raw = raw.get("source_relpath")
    if not isinstance(source_raw, str):
        raise OnlyWhenSnapshotError("source_relpath must be a non-empty string")
    source = _relpath_or_snapshot_error(source_raw, label="source_relpath")
    return SnapshotFileSelection(resource_id=resource_id, source_relpath=source)


def _require_positive_limit(value: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise OnlyWhenSnapshotError(f"{label} must be a positive integer")
    return value


def _fold_key(value: str) -> str:
    """APFS-aware collision key: Unicode NFC then casefold."""
    return unicodedata.normalize("NFC", value).casefold()


def _assert_no_fold_collisions(parsed: Sequence[SnapshotFileSelection]) -> None:
    """Refuse selections that collide after casefold + NFC (origins or store)."""
    origin_keys: dict[str, str] = {}
    resource_keys: dict[str, str] = {}
    store_keys: dict[str, str] = {}
    for item in parsed:
        okey = _fold_key(item.source_relpath)
        if okey in origin_keys:
            raise OnlyWhenSnapshotError(
                "selections collide after NFC+casefold on source_relpath: "
                f"{origin_keys[okey]!r} vs {item.source_relpath!r}"
            )
        origin_keys[okey] = item.source_relpath

        rkey = _fold_key(item.resource_id)
        if rkey in resource_keys:
            raise OnlyWhenSnapshotError(
                "selections collide after NFC+casefold on resource_id: "
                f"{resource_keys[rkey]!r} vs {item.resource_id!r}"
            )
        resource_keys[rkey] = item.resource_id

        basename = PurePosixPath(item.source_relpath).name
        skey = _fold_key(f"{item.resource_id}/{basename}")
        if skey in store_keys:
            raise OnlyWhenSnapshotError(
                "selections collide after NFC+casefold on store path: "
                f"{store_keys[skey]!r} vs {item.resource_id}/{basename}"
            )
        store_keys[skey] = f"{item.resource_id}/{basename}"


def _require_dir_fd_support() -> None:
    """Fail closed unless POSIX dir_fd + O_DIRECTORY + O_NOFOLLOW exist."""
    if os.name != "posix":
        raise OnlyWhenSnapshotError(
            "snapshot ingestion requires POSIX dir_fd path walks"
        )
    if not hasattr(os, "O_DIRECTORY") or not hasattr(os, "O_NOFOLLOW"):
        raise OnlyWhenSnapshotError(
            "snapshot ingestion requires O_DIRECTORY and O_NOFOLLOW"
        )


def _cloexec(flags: int) -> int:
    if hasattr(os, "O_CLOEXEC"):
        return flags | os.O_CLOEXEC
    return flags


def _close_quiet(fd: int | None) -> None:
    if fd is None:
        return
    try:
        os.close(fd)
    except OSError:
        pass


def _assert_fd_is_dir(fd: int, *, label: str) -> os.stat_result:
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode):
        raise OnlyWhenSnapshotError(f"{label} is not a directory")
    if stat.S_ISLNK(info.st_mode):
        raise OnlyWhenSnapshotError(f"{label} is a symlink")
    return info


def _assert_regular_fd_safe(
    fd: int, path: Path, *, allow_hardlink: bool = False
) -> os.stat_result:
    """Refuse non-regular / symlink / multi-link fds after open."""
    info = os.fstat(fd)
    mode = info.st_mode
    if stat.S_ISLNK(mode):
        raise OnlyWhenSnapshotError(f"refusing symlink: {path}")
    if not stat.S_ISREG(mode):
        if stat.S_ISDIR(mode):
            raise OnlyWhenSnapshotError(
                f"refusing directory (not a regular file): {path}"
            )
        if stat.S_ISFIFO(mode):
            raise OnlyWhenSnapshotError(f"refusing fifo: {path}")
        if stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
            raise OnlyWhenSnapshotError(f"refusing device node: {path}")
        if stat.S_ISSOCK(mode):
            raise OnlyWhenSnapshotError(f"refusing socket: {path}")
        raise OnlyWhenSnapshotError(f"refusing non-regular file: {path}")
    if not allow_hardlink and info.st_nlink > 1:
        raise OnlyWhenSnapshotError(
            f"refusing hardlinked source (st_nlink={info.st_nlink}): {path}"
        )
    return info


def _open_root_dir(root: Path) -> int:
    """Open ``root`` as a directory without following a final symlink."""
    _require_dir_fd_support()
    if root.is_symlink():
        raise OnlyWhenSnapshotError(f"refusing symlink root: {root}")
    flags = _cloexec(os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(str(root), flags)
    except OSError as exc:
        if getattr(exc, "errno", None) in {errno.ELOOP, errno.EPERM}:
            raise OnlyWhenSnapshotError(f"refusing symlink root: {root}") from exc
        raise OnlyWhenSnapshotError(f"cannot open root directory: {root}") from exc
    try:
        _assert_fd_is_dir(fd, label=f"root {root}")
    except Exception:
        _close_quiet(fd)
        raise
    return fd


def _open_dir_component(parent_fd: int, name: str, *, label: str) -> int:
    """Open one directory component relative to ``parent_fd`` (nofollow)."""
    # Nofollow lstat first: a symlink yields ENOTDIR under O_DIRECTORY on some
    # kernels; classify it explicitly as a symlink refusal.
    try:
        pre = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except TypeError as exc:
        raise OnlyWhenSnapshotError(
            "dir_fd stat unsupported on this platform (fail closed)"
        ) from exc
    except OSError as exc:
        err = getattr(exc, "errno", None)
        if err == errno.ENOENT:
            raise OnlyWhenSnapshotError(
                f"missing or non-directory component {name!r} ({label})"
            ) from exc
        raise OnlyWhenSnapshotError(
            f"cannot lstat directory component {name!r} ({label})"
        ) from exc
    if stat.S_ISLNK(pre.st_mode):
        raise OnlyWhenSnapshotError(
            f"refusing symlink directory component {name!r} ({label})"
        )
    if not stat.S_ISDIR(pre.st_mode):
        raise OnlyWhenSnapshotError(
            f"missing or non-directory component {name!r} ({label})"
        )

    flags = _cloexec(os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(name, flags, dir_fd=parent_fd)
    except TypeError as exc:
        raise OnlyWhenSnapshotError(
            "dir_fd opens unsupported on this platform (fail closed)"
        ) from exc
    except OSError as exc:
        err = getattr(exc, "errno", None)
        if err in {errno.ELOOP, errno.EPERM}:
            raise OnlyWhenSnapshotError(
                f"refusing symlink directory component {name!r} ({label})"
            ) from exc
        if err in {errno.ENOENT, errno.ENOTDIR}:
            raise OnlyWhenSnapshotError(
                f"missing or non-directory component {name!r} ({label})"
            ) from exc
        raise OnlyWhenSnapshotError(
            f"cannot open directory component {name!r} ({label})"
        ) from exc
    try:
        _assert_fd_is_dir(fd, label=f"component {name!r} ({label})")
    except Exception:
        _close_quiet(fd)
        raise
    return fd


def _mkdir_and_open_dir_component(parent_fd: int, name: str, *, label: str) -> int:
    """Create ``name`` under ``parent_fd`` if needed; return nofollow dir fd."""
    try:
        return _open_dir_component(parent_fd, name, label=label)
    except OnlyWhenSnapshotError:
        pass
    try:
        os.mkdir(name, 0o755, dir_fd=parent_fd)
    except TypeError as exc:
        raise OnlyWhenSnapshotError(
            "dir_fd mkdir unsupported on this platform (fail closed)"
        ) from exc
    except FileExistsError:
        # Exists but was not openable as a nofollow directory (symlink/file).
        return _open_dir_component(parent_fd, name, label=label)
    except OSError as exc:
        if getattr(exc, "errno", None) == errno.EEXIST:
            return _open_dir_component(parent_fd, name, label=label)
        raise OnlyWhenSnapshotError(
            f"cannot create directory component {name!r} ({label})"
        ) from exc
    return _open_dir_component(parent_fd, name, label=label)


def _confirm_parent_path_matches_fd(parent_path: Path, parent_fd: int) -> None:
    """Detect parent-dir symlink / retarget TOCTOU after the dir fd is held."""
    try:
        path_info = os.lstat(parent_path)
    except OSError as exc:
        raise OnlyWhenSnapshotError(
            f"parent path vanished during walk (TOCTOU): {parent_path}"
        ) from exc
    if stat.S_ISLNK(path_info.st_mode):
        raise OnlyWhenSnapshotError(
            f"parent path became a symlink (TOCTOU): {parent_path}"
        )
    if not stat.S_ISDIR(path_info.st_mode):
        raise OnlyWhenSnapshotError(
            f"parent path is no longer a directory (TOCTOU): {parent_path}"
        )
    fd_info = os.fstat(parent_fd)
    if (path_info.st_dev, path_info.st_ino) != (fd_info.st_dev, fd_info.st_ino):
        raise OnlyWhenSnapshotError(
            f"parent path retargeted (TOCTOU): {parent_path}"
        )


def _after_parent_dir_opened(kind: str, parent_path: Path, leaf_name: str) -> None:
    """Test seam for deterministic parent-dir symlink swap races.

    Production is a no-op. Tests monkeypatch this to replace ``parent_path``
    with a symlink after the parent dir fd is held and before the leaf open.
    """
    return None


@dataclass
class CreatedStoreCopy:
    """One store leaf created during ingest, tracked for dirfd-safe rollback."""

    workspace: Path
    parent_rel_parts: tuple[str, ...]
    leaf_name: str
    parent_fd: int | None
    leaf_dev: int
    leaf_ino: int
    dest_path: Path

    def release(self) -> None:
        """Close the held parent dir fd (idempotent)."""
        fd = self.parent_fd
        self.parent_fd = None
        _close_quiet(fd)


def _after_copy_created(copy: CreatedStoreCopy) -> None:
    """Test seam after a successful dirfd copy (before later selections / manifest).

    Production is a no-op. Tests monkeypatch this to swap ``snapshots`` or
    ``<resource_id>`` to an outside symlink so rollback must not path-unlink.
    """
    return None


@contextmanager
def _held_dir_walk(
    root: Path,
    dir_parts: Sequence[str],
    *,
    create: bool,
    label: str,
) -> Iterator[tuple[int, Path]]:
    """Yield ``(parent_fd, parent_path)`` for the directory holding the leaf.

    Opens ``root`` then each component with ``O_DIRECTORY|O_NOFOLLOW`` (and
    ``os.mkdir(..., dir_fd=...)`` when ``create``). All dir fds are closed on
    exit. The yielded ``parent_fd`` remains valid until the context exits.
    """
    root_fd = _open_root_dir(root)
    owned: list[int] = [root_fd]
    try:
        current_fd = root_fd
        current_path = root
        for name in dir_parts:
            if create:
                child = _mkdir_and_open_dir_component(
                    current_fd, name, label=label
                )
            else:
                child = _open_dir_component(current_fd, name, label=label)
            owned.append(child)
            current_fd = child
            current_path = current_path / name
        yield current_fd, current_path
    finally:
        for fd in reversed(owned):
            _close_quiet(fd)


def _lstatat(parent_fd: int, name: str, *, path_label: Path) -> os.stat_result:
    """``fstatat``-style nofollow lookup relative to ``parent_fd``."""
    try:
        return os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except TypeError as exc:
        raise OnlyWhenSnapshotError(
            "dir_fd stat unsupported on this platform (fail closed)"
        ) from exc
    except OSError as exc:
        err = getattr(exc, "errno", None)
        if err == errno.ENOENT:
            raise OnlyWhenSnapshotError(f"source does not exist: {path_label}") from exc
        raise OnlyWhenSnapshotError(
            f"cannot lstat path component {name!r}: {path_label}"
        ) from exc


def _refuse_special_lstat(info: os.stat_result, path_label: Path) -> None:
    mode = info.st_mode
    if stat.S_ISLNK(mode):
        raise OnlyWhenSnapshotError(f"refusing symlink: {path_label}")
    if not stat.S_ISREG(mode):
        if stat.S_ISDIR(mode):
            raise OnlyWhenSnapshotError(
                f"refusing directory (not a regular file): {path_label}"
            )
        if stat.S_ISFIFO(mode):
            raise OnlyWhenSnapshotError(f"refusing fifo: {path_label}")
        if stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
            raise OnlyWhenSnapshotError(f"refusing device node: {path_label}")
        if stat.S_ISSOCK(mode):
            raise OnlyWhenSnapshotError(f"refusing socket: {path_label}")
        raise OnlyWhenSnapshotError(f"refusing non-regular file: {path_label}")
    if info.st_nlink > 1:
        raise OnlyWhenSnapshotError(
            f"refusing hardlinked source (st_nlink={info.st_nlink}): {path_label}"
        )


def _open_leaf_readonly(parent_fd: int, name: str, *, path_label: Path) -> int:
    # Refuse fifo/device/symlink via nofollow lstat *before* open so a fifo
    # cannot block O_RDONLY forever.
    _refuse_special_lstat(
        _lstatat(parent_fd, name, path_label=path_label), path_label
    )
    flags = _cloexec(os.O_RDONLY | os.O_NOFOLLOW)
    if hasattr(os, "O_NONBLOCK"):
        # Extra safety if a fifo appears between lstat and open.
        flags |= os.O_NONBLOCK
    try:
        fd = os.open(name, flags, dir_fd=parent_fd)
    except TypeError as exc:
        raise OnlyWhenSnapshotError(
            "dir_fd opens unsupported on this platform (fail closed)"
        ) from exc
    except OSError as exc:
        err = getattr(exc, "errno", None)
        if err in {errno.ELOOP, errno.EPERM}:
            raise OnlyWhenSnapshotError(f"refusing symlink: {path_label}") from exc
        if err in {errno.ENOENT, errno.ENXIO}:
            raise OnlyWhenSnapshotError(f"source does not exist: {path_label}") from exc
        raise OnlyWhenSnapshotError(
            f"cannot open regular file without following a link: {path_label}"
        ) from exc
    try:
        _assert_regular_fd_safe(fd, path_label, allow_hardlink=False)
        # Clear O_NONBLOCK for subsequent reads on platforms that set it.
        if hasattr(os, "O_NONBLOCK") and hasattr(os, "set_blocking"):
            os.set_blocking(fd, True)
    except Exception:
        _close_quiet(fd)
        raise
    return fd


def _create_leaf_exclusive(parent_fd: int, name: str, *, path_label: Path) -> int:
    # If the name already exists (including as a fifo/symlink), refuse before create.
    try:
        _lstatat(parent_fd, name, path_label=path_label)
    except OnlyWhenSnapshotError as exc:
        if "does not exist" not in str(exc):
            raise
    else:
        raise OnlyWhenSnapshotError(
            f"snapshot destination already exists: {path_label}"
        )
    flags = _cloexec(os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW)
    try:
        fd = os.open(name, flags, 0o644, dir_fd=parent_fd)
    except TypeError as exc:
        raise OnlyWhenSnapshotError(
            "dir_fd opens unsupported on this platform (fail closed)"
        ) from exc
    except OSError as exc:
        err = getattr(exc, "errno", None)
        if err in {errno.ELOOP, errno.EPERM}:
            raise OnlyWhenSnapshotError(
                f"refusing symlink destination: {path_label}"
            ) from exc
        if err == errno.EEXIST:
            raise OnlyWhenSnapshotError(
                f"snapshot destination already exists: {path_label}"
            ) from exc
        raise OnlyWhenSnapshotError(
            f"cannot create snapshot destination: {path_label}"
        ) from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OnlyWhenSnapshotError(
                f"snapshot destination is not a regular file: {path_label}"
            )
    except Exception:
        _close_quiet(fd)
        try:
            os.unlink(name, dir_fd=parent_fd)
        except OSError:
            pass
        raise
    return fd


def _unlink_leaf(parent_fd: int, name: str) -> None:
    try:
        os.unlink(name, dir_fd=parent_fd)
    except TypeError:
        pass
    except OSError:
        pass


def _hash_fd(fd: int, *, byte_limit: int, path_label: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    while True:
        block = os.read(fd, _CHUNK)
        if not block:
            break
        total += len(block)
        if total > byte_limit:
            raise OnlyWhenSnapshotError(
                f"source exceeds per-file byte_limit ({byte_limit}): {path_label}"
            )
        digest.update(block)
    return digest.hexdigest(), total


def _open_source_fd(
    workspace: Path, rel: str, *, kind: str = "source"
) -> tuple[int, Path]:
    """Dirfd-walk ``rel`` under ``workspace``; return (leaf_fd, abs_path).

    When ``rel`` addresses an OnlyWhen session snapshot store copy, refuse if
    that session's revoke tombstone is present (OW-M1-09 store-layer gate).
    """
    parts = PurePosixPath(rel).parts
    if not parts:
        raise OnlyWhenSnapshotError(f"{kind} path is empty")
    store_sid = _session_id_from_onlywhen_store_rel(rel)
    if store_sid is not None:
        assert_session_store_not_revoked(workspace, store_sid)
    *dir_parts, leaf = parts
    abs_path = workspace.joinpath(*parts)
    leaf_fd: int | None = None
    with _held_dir_walk(
        workspace, dir_parts, create=False, label=rel
    ) as (parent_fd, parent_path):
        _after_parent_dir_opened(kind, parent_path, leaf)
        _confirm_parent_path_matches_fd(parent_path, parent_fd)
        # Re-check tombstone after parent walk (TOCTOU vs end_session).
        if store_sid is not None:
            assert_session_store_not_revoked(workspace, store_sid)
        opened = _open_leaf_readonly(parent_fd, leaf, path_label=abs_path)
        try:
            _confirm_parent_path_matches_fd(parent_path, parent_fd)
            if store_sid is not None:
                assert_session_store_not_revoked(workspace, store_sid)
        except OnlyWhenSnapshotError:
            _close_quiet(opened)
            raise
        leaf_fd = opened
    if leaf_fd is None:
        raise OnlyWhenSnapshotError(f"internal: dir walk produced no fd for {rel}")
    return leaf_fd, abs_path


def assert_proposal_target_path_safe(
    workspace: Path | str,
    path_str: str,
    *,
    must_exist: bool = False,
) -> Path:
    """Resolve ``Proposal.target.path`` under workspace via dirfd walk.

    String-level rules match ``validate_onlywhen_relpath``. Existing targets
    must open as regular files without following links. Hardlink refusal
    applies to existing targets the same way as snapshot sources.
    """
    ws = resolve_workspace(workspace)
    rel = _relpath_or_snapshot_error(path_str, label="target.path")
    parts = PurePosixPath(rel).parts
    *dir_parts, leaf = parts
    abs_path = ws.joinpath(*parts)
    try:
        ensure_within(ws, abs_path, label="target.path")
    except PathEscapeError as exc:
        raise OnlyWhenSnapshotError(str(exc)) from exc

    with _held_dir_walk(
        ws, dir_parts, create=False, label=f"target.path:{rel}"
    ) as (parent_fd, parent_path):
        _after_parent_dir_opened("target", parent_path, leaf)
        _confirm_parent_path_matches_fd(parent_path, parent_fd)
        try:
            leaf_fd = _open_leaf_readonly(parent_fd, leaf, path_label=abs_path)
        except OnlyWhenSnapshotError as exc:
            if must_exist:
                raise
            msg = str(exc).lower()
            if "does not exist" in msg or "missing" in msg:
                # Leaf absent is OK when must_exist is False; still refuse
                # if a symlink occupies the name (caught as refusing symlink).
                return abs_path
            raise
        try:
            _assert_regular_fd_safe(leaf_fd, abs_path, allow_hardlink=False)
            _confirm_parent_path_matches_fd(parent_path, parent_fd)
        finally:
            _close_quiet(leaf_fd)
    return abs_path


def _ensure_store_tree(workspace: Path, store_rel_parts: Sequence[str]) -> Path:
    """Create ``workspace/store_rel_parts`` via dirfd mkdir walk; return path."""
    if not store_rel_parts:
        raise OnlyWhenSnapshotError("store path is empty")
    with _held_dir_walk(
        workspace,
        store_rel_parts,
        create=True,
        label="/".join(store_rel_parts),
    ) as (_fd, path):
        _confirm_parent_path_matches_fd(path, _fd)
    return workspace.joinpath(*store_rel_parts)


def _copy_source_to_store_dirfd(
    workspace: Path,
    source_rel: str,
    store_root: Path,
    resource_id: str,
    *,
    byte_limit: int,
) -> tuple[str, int, CreatedStoreCopy]:
    """Copy source → store using dirfd walks; return (sha256, size, copy).

    Never mutates the source. Destination leaf is ``O_CREAT|O_EXCL|O_NOFOLLOW``
    relative to a held parent dir fd under ``store_root``. The returned
    ``CreatedStoreCopy`` holds a dup'd parent dir fd + leaf inode identity for
    path-safe rollback (never path-based unlink).
    """
    basename = PurePosixPath(source_rel).name
    dest_path = store_root / resource_id / basename
    store_rel_to_ws = dest_path.relative_to(workspace).as_posix()

    src_parts = PurePosixPath(source_rel).parts
    *src_dirs, src_leaf = src_parts
    abs_src = workspace.joinpath(*src_parts)

    dest_rel_parts = PurePosixPath(
        store_root.relative_to(workspace).as_posix()
    ).parts + (resource_id,)

    created: CreatedStoreCopy | None = None
    digest_hex = ""
    total = 0

    with _held_dir_walk(
        workspace, src_dirs, create=False, label=source_rel
    ) as (src_parent_fd, src_parent_path):
        _after_parent_dir_opened("source", src_parent_path, src_leaf)
        _confirm_parent_path_matches_fd(src_parent_path, src_parent_fd)
        in_fd = _open_leaf_readonly(
            src_parent_fd, src_leaf, path_label=abs_src
        )
        try:
            _confirm_parent_path_matches_fd(src_parent_path, src_parent_fd)
            with _held_dir_walk(
                workspace,
                dest_rel_parts,
                create=True,
                label=store_rel_to_ws,
            ) as (dest_parent_fd, dest_parent_path):
                _after_parent_dir_opened(
                    "dest", dest_parent_path, basename
                )
                _confirm_parent_path_matches_fd(
                    dest_parent_path, dest_parent_fd
                )
                out_fd = _create_leaf_exclusive(
                    dest_parent_fd, basename, path_label=dest_path
                )
                try:
                    _confirm_parent_path_matches_fd(
                        dest_parent_path, dest_parent_fd
                    )
                    digest = hashlib.sha256()
                    total = 0
                    while True:
                        block = os.read(in_fd, _CHUNK)
                        if not block:
                            break
                        total += len(block)
                        if total > byte_limit:
                            raise OnlyWhenSnapshotError(
                                f"source exceeds per-file byte_limit "
                                f"({byte_limit}): {abs_src}"
                            )
                        digest.update(block)
                        written = 0
                        while written < len(block):
                            n = os.write(out_fd, block[written:])
                            if n <= 0:
                                raise OnlyWhenSnapshotError(
                                    f"short write while copying to {dest_path}"
                                )
                            written += n
                    recheck = os.fstat(in_fd)
                    if (
                        not stat.S_ISREG(recheck.st_mode)
                        or recheck.st_nlink > 1
                    ):
                        raise OnlyWhenSnapshotError(
                            f"source changed during copy (fail closed): {abs_src}"
                        )
                    out_info = os.fstat(out_fd)
                    if out_info.st_nlink != 1 or not stat.S_ISREG(
                        out_info.st_mode
                    ):
                        raise OnlyWhenSnapshotError(
                            "snapshot destination is not a single-link "
                            f"regular file: {dest_path}"
                        )
                    in_info = os.fstat(in_fd)
                    if (
                        out_info.st_dev == in_info.st_dev
                        and out_info.st_ino == in_info.st_ino
                    ):
                        raise OnlyWhenSnapshotError(
                            "snapshot destination must not share inode "
                            f"with source: {dest_path}"
                        )
                    _confirm_parent_path_matches_fd(
                        dest_parent_path, dest_parent_fd
                    )
                    _confirm_parent_path_matches_fd(
                        src_parent_path, src_parent_fd
                    )
                    os.fsync(out_fd)
                    # Dup parent dir fd for rollback before the walk closes it.
                    try:
                        parent_keep = os.dup(dest_parent_fd)
                    except OSError as exc:
                        raise OnlyWhenSnapshotError(
                            "cannot retain parent dir fd for rollback"
                        ) from exc
                    created = CreatedStoreCopy(
                        workspace=workspace,
                        parent_rel_parts=tuple(dest_rel_parts),
                        leaf_name=basename,
                        parent_fd=parent_keep,
                        leaf_dev=out_info.st_dev,
                        leaf_ino=out_info.st_ino,
                        dest_path=dest_path,
                    )
                    digest_hex = digest.hexdigest()
                except Exception:
                    _close_quiet(out_fd)
                    _unlink_leaf(dest_parent_fd, basename)
                    raise
                else:
                    _close_quiet(out_fd)
        finally:
            _close_quiet(in_fd)

    if created is None:
        raise OnlyWhenSnapshotError("internal: copy produced no CreatedStoreCopy")
    return digest_hex, total, created


def _hash_source_rel(
    workspace: Path, rel: str, *, byte_limit: int
) -> tuple[str, int]:
    fd, abs_path = _open_source_fd(workspace, rel, kind="source")
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        return _hash_fd(fd, byte_limit=byte_limit, path_label=abs_path)
    finally:
        _close_quiet(fd)


def _unlink_verified_via_dirfd(
    parent_fd: int,
    leaf_name: str,
    leaf_dev: int,
    leaf_ino: int,
    *,
    label: str,
) -> None:
    """Unlink ``leaf_name`` under ``parent_fd`` only if inode still matches."""
    try:
        info = os.stat(leaf_name, dir_fd=parent_fd, follow_symlinks=False)
    except TypeError as exc:
        raise OnlyWhenSnapshotError(
            "dir_fd stat unsupported on this platform (fail closed)"
        ) from exc
    except OSError as exc:
        raise OnlyWhenSnapshotError(
            f"rollback cannot lstat {label}: {exc}"
        ) from exc
    if stat.S_ISLNK(info.st_mode):
        raise OnlyWhenSnapshotError(
            f"rollback refuses symlink at {label} (leave in place)"
        )
    if not stat.S_ISREG(info.st_mode):
        raise OnlyWhenSnapshotError(
            f"rollback refuses non-regular at {label} (leave in place)"
        )
    if (info.st_dev, info.st_ino) != (leaf_dev, leaf_ino):
        raise OnlyWhenSnapshotError(
            f"rollback inode mismatch at {label} (leave in place)"
        )
    try:
        os.unlink(leaf_name, dir_fd=parent_fd)
    except TypeError as exc:
        raise OnlyWhenSnapshotError(
            "dir_fd unlink unsupported on this platform (fail closed)"
        ) from exc
    except OSError as exc:
        raise OnlyWhenSnapshotError(
            f"rollback unlink failed for {label}: {exc}"
        ) from exc


def _rollback_one_created(copy: CreatedStoreCopy) -> str | None:
    """Remove one created leaf via held dir fd (or nofollow re-walk).

    Returns a report string when the orphan is left in place; ``None`` on
    successful removal. Never uses path-based ``unlink`` / ``is_file``.
    """
    label = f"{'/'.join(copy.parent_rel_parts)}/{copy.leaf_name}"
    parent_fd = copy.parent_fd
    if parent_fd is not None:
        try:
            _unlink_verified_via_dirfd(
                parent_fd,
                copy.leaf_name,
                copy.leaf_dev,
                copy.leaf_ino,
                label=label,
            )
            return None
        except OnlyWhenSnapshotError:
            # Fall through to re-walk; held fd may be stale after extreme races.
            pass

    # Held fd unavailable or refused: re-walk nofollow; refuse on symlink /
    # inode mismatch (leave orphan in place and report).
    try:
        with _held_dir_walk(
            copy.workspace,
            copy.parent_rel_parts,
            create=False,
            label=f"rollback:{label}",
        ) as (walk_fd, walk_path):
            _confirm_parent_path_matches_fd(walk_path, walk_fd)
            _unlink_verified_via_dirfd(
                walk_fd,
                copy.leaf_name,
                copy.leaf_dev,
                copy.leaf_ino,
                label=label,
            )
        return None
    except OnlyWhenSnapshotError as exc:
        return f"left orphan in place at {label}: {exc}"
    except OSError as exc:
        return f"left orphan in place at {label}: {exc}"


def _rollback_created(copies: Sequence[CreatedStoreCopy]) -> list[str]:
    """Dirfd-safe rollback of copies from a failed ingest call.

    Removes real orphan inodes via held parent fds. Never follows intermediate
    symlinks to delete outside victims. Returns reports for orphans left in
    place when verification fails.
    """
    reports: list[str] = []
    for copy in reversed(list(copies)):
        note = _rollback_one_created(copy)
        if note is not None:
            reports.append(note)
    return reports


def ingest_selected_snapshots(
    workspace: Path | str,
    session_id: str,
    selections: Sequence[SnapshotFileSelection | Mapping[str, Any]],
    *,
    byte_limit_per_file: int = DEFAULT_PER_FILE_BYTE_LIMIT,
    total_byte_limit: int = DEFAULT_TOTAL_BYTE_LIMIT,
    sensitivity: str = "financial",
    retention: str = "session",
    allowed_destinations: Sequence[str] = ("local",),
    permitted_operations: Sequence[str] = ("read_snapshot",),
    row_limit: int | None = None,
    schema_version: int = CURRENT_SNAPSHOT_SCHEMA_VERSION,
) -> SnapshotIngestResult:
    """Copy selected files into the session store; hash; emit grants.

    The grant list contains **only** the selected origins that were ingested.
    Source files are never written. Fail closed on escape / symlink / special
    files / hardlinks / size bounds. Multi-select failures roll back copies
    created in this call (all-or-nothing).
    """
    _require_dir_fd_support()
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise OnlyWhenSnapshotError("schema_version must be a JSON integer")
    if schema_version not in SUPPORTED_SNAPSHOT_SCHEMA_VERSIONS:
        raise OnlyWhenSnapshotError(
            f"unsupported snapshot schema_version: {schema_version}"
        )
    per_file = _require_positive_limit(byte_limit_per_file, "byte_limit_per_file")
    total_limit = _require_positive_limit(total_byte_limit, "total_byte_limit")
    if per_file > total_limit:
        raise OnlyWhenSnapshotError(
            "byte_limit_per_file must be <= total_byte_limit"
        )
    if not isinstance(selections, Sequence) or isinstance(selections, (str, bytes)):
        raise OnlyWhenSnapshotError("selections must be a sequence")
    if not selections:
        raise OnlyWhenSnapshotError("selections must be non-empty")
    if len(selections) > _MAX_SELECTIONS:
        raise OnlyWhenSnapshotError(
            f"selections exceeds max length {_MAX_SELECTIONS}"
        )

    ws = resolve_workspace(workspace)
    sid = validate_id(session_id)
    # OW-M1-09: revoked sessions cannot re-ingest into the store.
    assert_session_store_not_revoked(ws, sid)

    # Create store root via dirfd walk under the workspace.
    store_rel_parts = (
        ".runspecimen",
        ONLYWHEN_STATE_SUBDIR,
        SESSIONS_DIRNAME,
        sid,
        SNAPSHOTS_DIRNAME,
    )
    store_root = _ensure_store_tree(ws, store_rel_parts)
    # Re-check after mkdir walk in case revoke raced with store creation.
    assert_session_store_not_revoked(ws, sid)
    try:
        ensure_within(ws, store_root, label="snapshot store root")
    except PathEscapeError as exc:
        raise OnlyWhenSnapshotError(str(exc)) from exc

    ops = tuple(permitted_operations)
    if not ops:
        raise OnlyWhenSnapshotError("permitted_operations must be non-empty")
    for op in ops:
        if op not in FIRST_PACK_OPERATIONS:
            raise OnlyWhenSnapshotError(
                f"unknown permitted operation {op!r}; "
                f"known: {sorted(FIRST_PACK_OPERATIONS)}"
            )

    parsed = [parse_snapshot_selection(item) for item in selections]
    seen_resources: set[str] = set()
    seen_origins: set[str] = set()
    for item in parsed:
        if item.resource_id in seen_resources:
            raise OnlyWhenSnapshotError(
                f"duplicate resource_id in selections: {item.resource_id!r}"
            )
        if item.source_relpath in seen_origins:
            raise OnlyWhenSnapshotError(
                f"duplicate source_relpath in selections: {item.source_relpath!r}"
            )
        seen_resources.add(item.resource_id)
        seen_origins.add(item.source_relpath)
    _assert_no_fold_collisions(parsed)

    entries: list[SnapshotEntry] = []
    grants: list[DataGrant] = []
    created: list[CreatedStoreCopy] = []
    total_bytes = 0

    try:
        for item in parsed:
            try:
                ensure_within(
                    ws, Path(item.source_relpath), label="source_relpath"
                )
            except PathEscapeError as exc:
                raise OnlyWhenSnapshotError(str(exc)) from exc

            before_hash, before_size = _hash_source_rel(
                ws, item.source_relpath, byte_limit=per_file
            )

            digest, size, copy = _copy_source_to_store_dirfd(
                ws,
                item.source_relpath,
                store_root,
                item.resource_id,
                byte_limit=per_file,
            )
            created.append(copy)
            _after_copy_created(copy)

            if digest != before_hash or size != before_size:
                raise OnlyWhenSnapshotError(
                    "source digest changed during ingest (fail closed): "
                    f"{item.source_relpath}"
                )
            total_bytes += size
            if total_bytes > total_limit:
                raise OnlyWhenSnapshotError(
                    f"selections exceed total_byte_limit ({total_limit})"
                )

            after_hash, after_size = _hash_source_rel(
                ws, item.source_relpath, byte_limit=per_file
            )
            if after_hash != before_hash or after_size != before_size:
                raise OnlyWhenSnapshotError(
                    "source file changed during ingest (fail closed): "
                    f"{item.source_relpath}"
                )

            store_rel = copy.dest_path.relative_to(ws).as_posix()
            grant_id = f"grant-{item.resource_id}"
            try:
                grant = parse_data_grant(
                    {
                        "schema_kind": SCHEMA_KIND_DATA_GRANT,
                        "schema_version": 1,
                        "grant_id": grant_id,
                        "resource_id": item.resource_id,
                        "snapshot_sha256": digest,
                        "origin": item.source_relpath,
                        "permitted_operations": list(ops),
                        "sensitivity": sensitivity,
                        "row_limit": row_limit,
                        "byte_limit": per_file,
                        "retention": retention,
                        "allowed_destinations": list(allowed_destinations),
                        "contract_version": 1,
                    }
                )
            except OnlyWhenSchemaError as exc:
                raise OnlyWhenSnapshotError(
                    f"grant construction failed: {exc}"
                ) from exc
            entries.append(
                SnapshotEntry(
                    resource_id=item.resource_id,
                    origin=item.source_relpath,
                    store_relpath=store_rel,
                    snapshot_sha256=digest,
                    byte_size=size,
                    grant_id=grant.grant_id,
                )
            )
            grants.append(grant)

        result = SnapshotIngestResult(
            schema_version=schema_version,
            session_id=sid,
            store_root_relpath=store_root.relative_to(ws).as_posix(),
            entries=tuple(entries),
            grants=tuple(grants),
        )
        _write_manifest(store_root, result)
        return result
    except Exception as exc:
        reports = _rollback_created(created)
        if reports:
            detail = "; ".join(reports)
            raise OnlyWhenSnapshotError(
                f"{exc}; rollback: {detail}"
            ) from exc
        raise
    finally:
        for copy in created:
            copy.release()


def _write_manifest(store_root: Path, result: SnapshotIngestResult) -> None:
    """Write an app-owned manifest listing only selected grant origins."""
    import json

    from runspecimen.atomic import atomic_write_json

    manifest_path = store_root / MANIFEST_FILENAME
    payload = result.to_dict()
    json.dumps(payload, sort_keys=True)
    atomic_write_json(manifest_path, payload)


def list_granted_origins(result: SnapshotIngestResult) -> tuple[str, ...]:
    """Public helper: grant list exposes only selected origins."""
    return result.granted_origins()
