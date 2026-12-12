"""OnlyWhen immutable snapshot ingestion (OW-M1-03).

Copy user-selected files into an app-owned session snapshot store, hash them,
enforce size bounds, and emit ``DataGrant`` objects that list **only** those
selected paths. Never writes to source paths. No model calls. No network.

Fail closed
-----------
* Path escape / ``..`` / absolute paths refuse.
* Symlinks refused (``O_NOFOLLOW`` / ``lstat`` / ``fstat``).
* Devices, fifos, sockets, and directories refuse.
* Hardlinked sources (``st_nlink > 1``) refuse (alias / TOCTOU).
* Destinations resolve under the session store root; create with
  ``O_CREAT|O_EXCL|O_NOFOLLOW``.
* Oversized files (per-file or total) refuse.

Proposal ``target.path`` string traversal rules live in
``onlywhen_schemas.validate_onlywhen_relpath`` (wired into ``_parse_target``);
filesystem symlink / hardlink checks for targets are
``assert_proposal_target_path_safe`` here (OW-M1-01 deferred path work).
"""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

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
    ensure_dir,
    ensure_within,
    open_regular_nofollow,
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


def _assert_regular_fd_safe(fd: int, path: Path, *, allow_hardlink: bool = False) -> os.stat_result:
    """Refuse non-regular / symlink / multi-link fds after open."""
    info = os.fstat(fd)
    mode = info.st_mode
    if stat.S_ISLNK(mode):
        raise OnlyWhenSnapshotError(f"refusing symlink: {path}")
    if not stat.S_ISREG(mode):
        if stat.S_ISDIR(mode):
            raise OnlyWhenSnapshotError(f"refusing directory (not a regular file): {path}")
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


def _lstat_refuse_special(path: Path) -> os.stat_result:
    """Pre-open lstat refuse for symlink / non-regular / hardlink."""
    try:
        info = os.lstat(path)
    except FileNotFoundError as exc:
        raise OnlyWhenSnapshotError(f"source does not exist: {path}") from exc
    mode = info.st_mode
    if stat.S_ISLNK(mode):
        raise OnlyWhenSnapshotError(f"refusing symlink: {path}")
    if not stat.S_ISREG(mode):
        if stat.S_ISDIR(mode):
            raise OnlyWhenSnapshotError(f"refusing directory (not a regular file): {path}")
        if stat.S_ISFIFO(mode):
            raise OnlyWhenSnapshotError(f"refusing fifo: {path}")
        if stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
            raise OnlyWhenSnapshotError(f"refusing device node: {path}")
        if stat.S_ISSOCK(mode):
            raise OnlyWhenSnapshotError(f"refusing socket: {path}")
        raise OnlyWhenSnapshotError(f"refusing non-regular file: {path}")
    if info.st_nlink > 1:
        raise OnlyWhenSnapshotError(
            f"refusing hardlinked source (st_nlink={info.st_nlink}): {path}"
        )
    return info


def assert_proposal_target_path_safe(
    workspace: Path | str,
    path_str: str,
    *,
    must_exist: bool = False,
) -> Path:
    """Resolve ``Proposal.target.path`` under workspace; refuse escape / symlink.

    String-level rules match ``validate_onlywhen_relpath``. When the path
    exists, it must be a regular file opened without following links. Hardlink
    refusal applies to existing targets the same way as snapshot sources.
    """
    ws = resolve_workspace(workspace)
    rel = _relpath_or_snapshot_error(path_str, label="target.path")
    try:
        abs_path = ensure_within(ws, Path(rel), label="target.path")
    except PathEscapeError as exc:
        raise OnlyWhenSnapshotError(str(exc)) from exc

    # Refuse symlink components on the relative chain under the workspace.
    cursor = ws
    for part in PurePosixPath(rel).parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise OnlyWhenSnapshotError(
                f"target.path refuses symlink component: {cursor}"
            )

    if abs_path.exists() or abs_path.is_symlink():
        if abs_path.is_symlink():
            raise OnlyWhenSnapshotError(f"target.path refuses symlink: {abs_path}")
        _lstat_refuse_special(abs_path)
        fd = open_regular_nofollow(abs_path, os.O_RDONLY)
        try:
            _assert_regular_fd_safe(fd, abs_path, allow_hardlink=False)
        finally:
            os.close(fd)
    elif must_exist:
        raise OnlyWhenSnapshotError(f"target.path does not exist: {abs_path}")
    return abs_path


def _copy_source_to_store(
    src: Path,
    dest: Path,
    *,
    byte_limit: int,
) -> tuple[str, int]:
    """Copy ``src`` → ``dest`` with nofollow opens; return (sha256, size).

    Never mutates ``src``. Destination must not already exist (``O_EXCL``).
    """
    _lstat_refuse_special(src)
    ensure_dir(dest.parent)
    if dest.exists() or dest.is_symlink():
        raise OnlyWhenSnapshotError(f"snapshot destination already exists: {dest}")

    flags_in = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags_in |= os.O_CLOEXEC
    in_fd = open_regular_nofollow(src, flags_in)
    try:
        _assert_regular_fd_safe(in_fd, src, allow_hardlink=False)
        flags_out = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_CLOEXEC"):
            flags_out |= os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags_out |= os.O_NOFOLLOW
        try:
            out_fd = os.open(str(dest), flags_out, 0o644)
        except OSError as exc:
            raise OnlyWhenSnapshotError(
                f"cannot create snapshot destination: {dest}"
            ) from exc
        try:
            out_info = os.fstat(out_fd)
            if not stat.S_ISREG(out_info.st_mode):
                raise OnlyWhenSnapshotError(
                    f"snapshot destination is not a regular file: {dest}"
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
                        f"source exceeds per-file byte_limit ({byte_limit}): {src}"
                    )
                digest.update(block)
                written = 0
                while written < len(block):
                    n = os.write(out_fd, block[written:])
                    if n <= 0:
                        raise OnlyWhenSnapshotError(
                            f"short write while copying to {dest}"
                        )
                    written += n
            # Re-check source inode after copy (TOCTOU: type/nlink swap).
            recheck = os.fstat(in_fd)
            if not stat.S_ISREG(recheck.st_mode) or recheck.st_nlink > 1:
                raise OnlyWhenSnapshotError(
                    f"source changed during copy (fail closed): {src}"
                )
            os.fsync(out_fd)
        except Exception:
            os.close(out_fd)
            try:
                dest.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        else:
            os.close(out_fd)
    finally:
        os.close(in_fd)

    # Destination must remain a distinct regular file (not a link to source).
    dest_info = os.lstat(dest)
    if dest_info.st_nlink != 1 or not stat.S_ISREG(dest_info.st_mode):
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise OnlyWhenSnapshotError(
            f"snapshot destination is not a single-link regular file: {dest}"
        )
    src_info = os.lstat(src)
    if (
        dest_info.st_dev == src_info.st_dev
        and dest_info.st_ino == src_info.st_ino
    ):
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise OnlyWhenSnapshotError(
            f"snapshot destination must not share inode with source: {dest}"
        )
    return digest.hexdigest(), total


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
    files / hardlinks / size bounds.
    """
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
    store_root = session_snapshot_root(ws, sid)
    ensure_dir(store_root)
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

    entries: list[SnapshotEntry] = []
    grants: list[DataGrant] = []
    total_bytes = 0
    # Capture source digests before copy to prove sources were not written.
    source_before: dict[str, tuple[str, int]] = {}

    for item in parsed:
        try:
            src = ensure_within(ws, Path(item.source_relpath), label="source_relpath")
        except PathEscapeError as exc:
            raise OnlyWhenSnapshotError(str(exc)) from exc

        # Refuse symlink components on the relative chain.
        cursor = ws
        for part in PurePosixPath(item.source_relpath).parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise OnlyWhenSnapshotError(
                    f"refusing symlink path component: {cursor}"
                )

        before_hash, before_size = _hash_source_nofollow(src, byte_limit=per_file)
        source_before[item.source_relpath] = (before_hash, before_size)

        basename = PurePosixPath(item.source_relpath).name
        # resource_id is already validate_id-safe; nest under store root.
        dest_dir = store_root / item.resource_id
        ensure_dir(dest_dir)
        try:
            ensure_within(store_root, dest_dir, label="snapshot resource dir")
        except PathEscapeError as exc:
            raise OnlyWhenSnapshotError(str(exc)) from exc
        dest = dest_dir / basename
        try:
            ensure_within(store_root, dest, label="snapshot destination")
        except PathEscapeError as exc:
            raise OnlyWhenSnapshotError(str(exc)) from exc

        digest, size = _copy_source_to_store(src, dest, byte_limit=per_file)
        if digest != before_hash or size != before_size:
            try:
                dest.unlink(missing_ok=True)
            except OSError:
                pass
            raise OnlyWhenSnapshotError(
                f"source digest changed during ingest (fail closed): {src}"
            )
        total_bytes += size
        if total_bytes > total_limit:
            try:
                dest.unlink(missing_ok=True)
            except OSError:
                pass
            raise OnlyWhenSnapshotError(
                f"selections exceed total_byte_limit ({total_limit})"
            )

        # Prove source unchanged after copy.
        after_hash, after_size = _hash_source_nofollow(src, byte_limit=per_file)
        if after_hash != before_hash or after_size != before_size:
            raise OnlyWhenSnapshotError(
                f"source file changed during ingest (fail closed): {src}"
            )

        store_rel = dest.relative_to(ws).as_posix()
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
            try:
                dest.unlink(missing_ok=True)
            except OSError:
                pass
            raise OnlyWhenSnapshotError(f"grant construction failed: {exc}") from exc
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


def _hash_source_nofollow(src: Path, *, byte_limit: int) -> tuple[str, int]:
    _lstat_refuse_special(src)
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    fd = open_regular_nofollow(src, flags)
    try:
        _assert_regular_fd_safe(fd, src, allow_hardlink=False)
        digest = hashlib.sha256()
        total = 0
        while True:
            block = os.read(fd, _CHUNK)
            if not block:
                break
            total += len(block)
            if total > byte_limit:
                raise OnlyWhenSnapshotError(
                    f"source exceeds per-file byte_limit ({byte_limit}): {src}"
                )
            digest.update(block)
        return digest.hexdigest(), total
    finally:
        os.close(fd)


def _write_manifest(store_root: Path, result: SnapshotIngestResult) -> None:
    """Write an app-owned manifest listing only selected grant origins."""
    import json

    from runspecimen.atomic import atomic_write_json

    manifest_path = store_root / MANIFEST_FILENAME
    # atomic_write_json expects a path under a writable dir; store_root is ours.
    payload = result.to_dict()
    # Ensure JSON-serializable and fail closed on unexpected types.
    json.dumps(payload, sort_keys=True)
    atomic_write_json(manifest_path, payload)


def list_granted_origins(result: SnapshotIngestResult) -> tuple[str, ...]:
    """Public helper: grant list exposes only selected origins."""
    return result.granted_origins()
