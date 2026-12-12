"""OnlyWhen stop / revoke session semantics (OW-M1-09).

End session revokes new grants immediately, denies post-revoke snapshot
reads, and reports in-flight executor work honestly. Includes a
trial/expiry authority hook that refuses silent capability increases.

No model calls. No network. Never writes user sources. Does not weaken
TTY ``APPROVE``, the read-only dashboard, or protected-mode coverage
refusals. Agents never type ``APPROVE`` or pass ``--human-invoked``.

Filesystem safety
-----------------
Session / control-plane I/O and granted-snapshot reads reuse the
``onlywhen_snapshots`` dirfd patterns: held directory fds,
``O_DIRECTORY|O_NOFOLLOW`` component walks, leaf ``O_NOFOLLOW``, and
inode-checked operations. Path-following resolve/unlink is refused.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

from runspecimen.atomic import atomic_write_json
from runspecimen.errors import PathEscapeError, RunSpecimenError
from runspecimen.onlywhen_schemas import (
    CURRENT_CONTRACT_VERSION,
    CURRENT_ONLYWHEN_SCHEMA_VERSION,
    FIRST_PACK_OPERATIONS,
    SCHEMA_KIND_SESSION,
    Session,
    OnlyWhenSchemaError,
    parse_session,
)
from runspecimen.onlywhen_snapshots import (
    MANIFEST_FILENAME,
    OnlyWhenSnapshotError,
    REVOKE_TOMBSTONE_FILENAME,
    SESSIONS_DIRNAME,
    SNAPSHOTS_DIRNAME,
    assert_session_store_not_revoked,
    onlywhen_state_root,
    session_has_revoke_tombstone,
    session_snapshot_root,
)
import runspecimen.onlywhen_snapshots as _snapshots
from runspecimen.paths import ensure_within, resolve_workspace, validate_id

CURRENT_SESSION_CONTROL_SCHEMA_VERSION = 1
SUPPORTED_SESSION_CONTROL_SCHEMA_VERSIONS = frozenset({1})

SCHEMA_KIND_SESSION_CONTROL = "onlywhen.session_control"
SCHEMA_KIND_REVOKE_TOMBSTONE = "onlywhen.session_revoke_tombstone"

SESSION_FILENAME = "session.json"
CONTROL_FILENAME = "session_control.json"

# Closed vocabulary for the trial/expiry authority ceiling hook. Later
# trial work may expand the set deliberately; unknown names fail closed.
AUTHORITY_CAPABILITIES = frozenset(
    {
        "read_snapshot",
        "rehearse_budget_patch",
        "budget_limit_patch",
        "analyze_only",
        "propose_changes",
        "cloud_model",
    }
)

REASON_SESSION_REVOKED = "session_revoked"
REASON_SESSION_EXPIRED = "session_expired"
REASON_GRANTS_REVOKED = "grants_revoked"
REASON_RESOURCE_NOT_GRANTED = "resource_not_granted"
REASON_AUTHORITY_INCREASE_REFUSED = "authority_increase_after_trial_or_expiry"
REASON_AUTHORITY_CEILING = "authority_ceiling_lacks_read_snapshot"
REASON_INCONSISTENT_REVOCATION = "inconsistent_revocation_state"
REASON_REVOCATION_TERMINAL = "revocation_is_terminal"

# Unix time bounds: reject negatives and absurdly large clocks (fail closed).
_MIN_UNIX_CLOCK = 0
_MAX_UNIX_CLOCK = 4_102_444_800  # 2100-01-01 UTC

_MAX_STRING_CHARS = 16 * 1024


class OnlyWhenSessionError(RunSpecimenError):
    """OnlyWhen session stop / revoke / read gate refused (fail closed)."""


@dataclass(frozen=True)
class SessionControlState:
    """App-owned control-plane record for stop / revoke / in-flight honesty."""

    schema_version: int
    session_id: str
    grants_revoked: bool
    revoked_at_unix: int | None
    executor_started: bool
    in_flight: bool
    in_flight_reported_at_unix: int | None
    authority_ceiling: tuple[str, ...]
    contract_version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": SCHEMA_KIND_SESSION_CONTROL,
            "schema_version": self.schema_version,
            "session_id": self.session_id,
            "grants_revoked": self.grants_revoked,
            "revoked_at_unix": self.revoked_at_unix,
            "executor_started": self.executor_started,
            "in_flight": self.in_flight,
            "in_flight_reported_at_unix": self.in_flight_reported_at_unix,
            "authority_ceiling": list(self.authority_ceiling),
            "contract_version": self.contract_version,
        }


@dataclass(frozen=True)
class EndSessionResult:
    """Result of ending a session: grants revoked; in-flight reported honestly."""

    session: Session
    control: SessionControlState
    grants_revoked: bool
    in_flight: bool
    revoked_at_unix: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": "onlywhen.end_session_result",
            "session": self.session.to_dict(),
            "control": self.control.to_dict(),
            "grants_revoked": self.grants_revoked,
            "in_flight": self.in_flight,
            "revoked_at_unix": self.revoked_at_unix,
        }


@dataclass(frozen=True)
class SnapshotReadResult:
    """Bytes + digest of a granted snapshot copy (active session only)."""

    session_id: str
    resource_id: str
    origin: str
    store_relpath: str
    snapshot_sha256: str
    content: bytes

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": "onlywhen.snapshot_read",
            "session_id": self.session_id,
            "resource_id": self.resource_id,
            "origin": self.origin,
            "store_relpath": self.store_relpath,
            "snapshot_sha256": self.snapshot_sha256,
            "byte_size": len(self.content),
        }


def session_dir(workspace: Path, session_id: str) -> Path:
    """App-owned directory for one session's control plane + snapshots."""
    sid = validate_id(session_id)
    return onlywhen_state_root(workspace) / SESSIONS_DIRNAME / sid


def session_document_path(workspace: Path, session_id: str) -> Path:
    return session_dir(workspace, session_id) / SESSION_FILENAME


def session_control_path(workspace: Path, session_id: str) -> Path:
    return session_dir(workspace, session_id) / CONTROL_FILENAME


def _require_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise OnlyWhenSessionError(f"{label} must be a JSON integer")
    return value


def _require_unix_clock(value: Any, label: str = "now_unix") -> int:
    """Require a finite non-negative unix clock integer (fail closed)."""
    # Reject bools, floats (incl. nan/inf), strings, and negatives.
    if isinstance(value, bool) or not isinstance(value, int):
        raise OnlyWhenSessionError(
            f"{label} must be a finite non-negative JSON integer"
        )
    if value < _MIN_UNIX_CLOCK or value > _MAX_UNIX_CLOCK:
        raise OnlyWhenSessionError(
            f"{label} out of accepted unix range "
            f"[{_MIN_UNIX_CLOCK}, {_MAX_UNIX_CLOCK}]: {value}"
        )
    return value


def _require_optional_int(value: Any, label: str) -> int | None:
    if value is None:
        return None
    return _require_int(value, label)


def _require_optional_unix_clock(value: Any, label: str) -> int | None:
    if value is None:
        return None
    return _require_unix_clock(value, label)


def _require_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise OnlyWhenSessionError(f"{label} must be a JSON boolean")
    return value


def _require_nonempty_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise OnlyWhenSessionError(f"{label} must be a non-empty string")
    if "\x00" in value:
        raise OnlyWhenSessionError(f"{label} must not contain NUL bytes")
    if len(value) > _MAX_STRING_CHARS:
        raise OnlyWhenSessionError(
            f"{label} exceeds max length {_MAX_STRING_CHARS} characters"
        )
    return value


def _normalize_authority_ceiling(
    raw: Sequence[str] | frozenset[str] | set[str],
    *,
    label: str,
) -> tuple[str, ...]:
    if not isinstance(raw, (Sequence, set, frozenset)) or isinstance(
        raw, (str, bytes)
    ):
        raise OnlyWhenSessionError(f"{label} must be a sequence of capability names")
    out: list[str] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        name = _require_nonempty_str(item, f"{label}[{i}]")
        if name not in AUTHORITY_CAPABILITIES:
            raise OnlyWhenSessionError(
                f"unknown authority capability {name!r}; "
                f"known: {sorted(AUTHORITY_CAPABILITIES)}"
            )
        if name in seen:
            raise OnlyWhenSessionError(f"duplicate authority capability {name!r}")
        seen.add(name)
        out.append(name)
    return tuple(sorted(out))


def default_authority_ceiling_for_session(session: Session) -> tuple[str, ...]:
    """Derive a conservative ceiling from session mode + first-pack ops."""
    caps: set[str] = set(FIRST_PACK_OPERATIONS)
    caps.add(session.mode)
    if session.model_destination is not None and session.model_destination.kind == "cloud":
        caps.add("cloud_model")
    return tuple(sorted(caps & AUTHORITY_CAPABILITIES))


def parse_session_control(
    raw: Mapping[str, Any] | dict[str, Any],
) -> SessionControlState:
    """Parse control-plane state; unknown fields fail closed."""
    if not isinstance(raw, Mapping):
        raise OnlyWhenSessionError("session_control must be an object")
    allowed = {
        "schema_kind",
        "schema_version",
        "session_id",
        "grants_revoked",
        "revoked_at_unix",
        "executor_started",
        "in_flight",
        "in_flight_reported_at_unix",
        "authority_ceiling",
        "contract_version",
    }
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise OnlyWhenSessionError(
            f"session_control contains unknown field(s): {', '.join(unknown)}"
        )
    kind = _require_nonempty_str(raw.get("schema_kind"), "schema_kind")
    if kind != SCHEMA_KIND_SESSION_CONTROL:
        raise OnlyWhenSessionError(
            f"session_control.schema_kind must be {SCHEMA_KIND_SESSION_CONTROL!r}; "
            f"got {kind!r}"
        )
    schema_version = _require_int(raw.get("schema_version"), "schema_version")
    if schema_version not in SUPPORTED_SESSION_CONTROL_SCHEMA_VERSIONS:
        raise OnlyWhenSessionError(
            f"unsupported session_control schema_version: {schema_version}"
        )
    contract_version = _require_int(raw.get("contract_version"), "contract_version")
    if contract_version != CURRENT_CONTRACT_VERSION:
        raise OnlyWhenSessionError(
            f"unsupported contract_version binding: {contract_version} "
            f"(OnlyWhen requires contract_version == {CURRENT_CONTRACT_VERSION})"
        )
    ceiling_raw = raw.get("authority_ceiling")
    if not isinstance(ceiling_raw, list):
        raise OnlyWhenSessionError("authority_ceiling must be an array")
    return SessionControlState(
        schema_version=schema_version,
        session_id=validate_id(
            _require_nonempty_str(raw.get("session_id"), "session_id")
        ),
        grants_revoked=_require_bool(raw.get("grants_revoked"), "grants_revoked"),
        revoked_at_unix=_require_optional_unix_clock(
            raw.get("revoked_at_unix"), "revoked_at_unix"
        ),
        executor_started=_require_bool(
            raw.get("executor_started"), "executor_started"
        ),
        in_flight=_require_bool(raw.get("in_flight"), "in_flight"),
        in_flight_reported_at_unix=_require_optional_unix_clock(
            raw.get("in_flight_reported_at_unix"), "in_flight_reported_at_unix"
        ),
        authority_ceiling=_normalize_authority_ceiling(
            ceiling_raw, label="authority_ceiling"
        ),
        contract_version=contract_version,
    )


def _ensure_session_tree(workspace: Path, session_id: str) -> Path:
    """Create ``.runspecimen/onlywhen/sessions/<id>`` via dirfd mkdir walk."""
    sid = validate_id(session_id)
    parts = (
        ".runspecimen",
        _snapshots.ONLYWHEN_STATE_SUBDIR,
        SESSIONS_DIRNAME,
        sid,
    )
    return _snapshots._ensure_store_tree(workspace, parts)


def _write_json_via_dirfd(
    workspace: Path,
    rel_parts: Sequence[str],
    payload: Mapping[str, Any],
) -> Path:
    """Write JSON under workspace using a held parent dir fd (nofollow).

    Creates parent components with the snapshot dirfd mkdir walk, confirms the
    parent path still matches the held fd, then uses ``atomic_write_json`` on
    the confirmed path (symlink parents / leaves refuse). Never writes sources
    outside the app-owned control plane.
    """
    if not rel_parts:
        raise OnlyWhenSessionError("control-plane relative path is empty")
    *dir_parts, leaf = tuple(rel_parts)
    if not leaf or leaf in {".", ".."} or "/" in leaf or "\\" in leaf:
        raise OnlyWhenSessionError(f"refusing unsafe control-plane leaf {leaf!r}")
    if dir_parts:
        parent = _snapshots._ensure_store_tree(workspace, dir_parts)
    else:
        parent = workspace
    abs_path = parent / leaf
    try:
        ensure_within(workspace, abs_path, label="session control path")
    except PathEscapeError as exc:
        raise OnlyWhenSessionError(str(exc)) from exc

    with _snapshots._held_dir_walk(
        workspace, dir_parts, create=True, label="/".join(rel_parts)
    ) as (parent_fd, parent_path):
        _snapshots._confirm_parent_path_matches_fd(parent_path, parent_fd)
        # Refuse writing through a symlink leaf name.
        existing = None
        try:
            existing = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        except OSError as exc:
            err = getattr(exc, "errno", None)
            if err not in {errno.ENOENT}:
                raise OnlyWhenSessionError(
                    f"cannot lstat control-plane leaf {leaf!r}"
                ) from exc
        if existing is not None and stat.S_ISLNK(existing.st_mode):
            raise OnlyWhenSessionError(
                f"refusing symlink control-plane leaf: {abs_path}"
            )
        atomic_write_json(abs_path, dict(payload))
        _snapshots._confirm_parent_path_matches_fd(parent_path, parent_fd)
    return abs_path


def _read_json_via_dirfd(
    workspace: Path, rel_parts: Sequence[str]
) -> dict[str, Any]:
    """Read a JSON object via dirfd leaf open (O_NOFOLLOW)."""
    if not rel_parts:
        raise OnlyWhenSessionError("control-plane relative path is empty")
    *dir_parts, leaf = tuple(rel_parts)
    abs_path = workspace.joinpath(*rel_parts)
    try:
        ensure_within(workspace, abs_path, label="session control path")
    except PathEscapeError as exc:
        raise OnlyWhenSessionError(str(exc)) from exc

    leaf_fd: int | None = None
    try:
        with _snapshots._held_dir_walk(
            workspace, dir_parts, create=False, label="/".join(rel_parts)
        ) as (parent_fd, parent_path):
            _snapshots._after_parent_dir_opened("session", parent_path, leaf)
            _snapshots._confirm_parent_path_matches_fd(parent_path, parent_fd)
            leaf_fd = _snapshots._open_leaf_readonly(
                parent_fd, leaf, path_label=abs_path
            )
            _snapshots._assert_regular_fd_safe(
                leaf_fd, abs_path, allow_hardlink=True
            )
            _snapshots._confirm_parent_path_matches_fd(parent_path, parent_fd)
            # Dup so we can leave the walk context (which closes parent fds)
            # while still reading the leaf.
            dup = os.dup(leaf_fd)
            _snapshots._close_quiet(leaf_fd)
            leaf_fd = dup
        with os.fdopen(leaf_fd, "rb") as fh:
            leaf_fd = None
            raw = fh.read()
        try:
            text = raw.decode("utf-8")
            payload = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OnlyWhenSessionError(
                f"control-plane JSON is not valid UTF-8 JSON: {abs_path}"
            ) from exc
        if not isinstance(payload, dict):
            raise OnlyWhenSessionError(
                f"control-plane JSON must be an object: {abs_path}"
            )
        return payload
    finally:
        _snapshots._close_quiet(leaf_fd)


def _session_rel_parts(session_id: str, filename: str) -> tuple[str, ...]:
    sid = validate_id(session_id)
    return (
        ".runspecimen",
        _snapshots.ONLYWHEN_STATE_SUBDIR,
        SESSIONS_DIRNAME,
        sid,
        filename,
    )


def _try_load_existing_control(
    workspace: Path, session_id: str
) -> SessionControlState | None:
    try:
        return load_session_control(workspace, session_id)
    except OnlyWhenSessionError:
        return None


def _try_load_existing_session(
    workspace: Path, session_id: str
) -> Session | None:
    try:
        payload = _read_json_via_dirfd(
            workspace, _session_rel_parts(session_id, SESSION_FILENAME)
        )
    except (OnlyWhenSessionError, OnlyWhenSnapshotError):
        return None
    try:
        session = parse_session(payload)
    except OnlyWhenSchemaError:
        return None
    if session.session_id != session_id:
        return None
    return session


def _write_revoke_tombstone(
    workspace: Path, session_id: str, *, revoked_at_unix: int
) -> None:
    """Create-once revoke tombstone via dirfd ``O_CREAT|O_EXCL`` (never unlink)."""
    sid = validate_id(session_id)
    clock = _require_unix_clock(revoked_at_unix, "revoked_at_unix")
    _ensure_session_tree(workspace, sid)
    rel_parts = _session_rel_parts(sid, REVOKE_TOMBSTONE_FILENAME)
    *dir_parts, leaf = rel_parts
    abs_path = workspace.joinpath(*rel_parts)
    payload = {
        "schema_kind": SCHEMA_KIND_REVOKE_TOMBSTONE,
        "schema_version": 1,
        "session_id": sid,
        "revoked_at_unix": clock,
        "contract_version": CURRENT_CONTRACT_VERSION,
    }
    raw = (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode(
        "utf-8"
    )
    with _snapshots._held_dir_walk(
        workspace, dir_parts, create=True, label="/".join(rel_parts)
    ) as (parent_fd, parent_path):
        _snapshots._confirm_parent_path_matches_fd(parent_path, parent_fd)
        flags = _snapshots._cloexec(os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW)
        try:
            fd = os.open(leaf, flags, 0o644, dir_fd=parent_fd)
        except FileExistsError:
            # Already revoked — leave existing tombstone untouched (monotonic).
            _snapshots._confirm_parent_path_matches_fd(parent_path, parent_fd)
            return
        except OSError as exc:
            err = getattr(exc, "errno", None)
            if err == errno.EEXIST:
                return
            raise OnlyWhenSessionError(
                f"cannot create revoke tombstone: {abs_path}"
            ) from exc
        try:
            os.write(fd, raw)
            os.fsync(fd)
        finally:
            _snapshots._close_quiet(fd)
        _snapshots._confirm_parent_path_matches_fd(parent_path, parent_fd)


def _assert_revocation_consistent(
    workspace: Path,
    session: Session,
    control: SessionControlState,
) -> None:
    """Fail closed when tombstone / session / control disagree on revoke."""
    tomb = session_has_revoke_tombstone(workspace, session.session_id)
    session_revoked = session.revoked_at_unix is not None
    control_revoked = bool(control.grants_revoked) or control.revoked_at_unix is not None
    if tomb and not (session_revoked and control_revoked):
        raise OnlyWhenSessionError(
            f"session {session.session_id!r}: {REASON_INCONSISTENT_REVOCATION} "
            "(revoke tombstone present but session/control not revoked)"
        )
    if (session_revoked or control_revoked) and not (session_revoked and control_revoked):
        raise OnlyWhenSessionError(
            f"session {session.session_id!r}: {REASON_INCONSISTENT_REVOCATION} "
            "(session/control revoke bits disagree)"
        )
    if tomb or session_revoked or control_revoked:
        if session.grant_ids:
            raise OnlyWhenSessionError(
                f"session {session.session_id!r}: {REASON_INCONSISTENT_REVOCATION} "
                "(revoked session still lists grant_ids)"
            )


def _ceiling_is_subset(
    proposed: Sequence[str], previous: Sequence[str]
) -> bool:
    return set(proposed) <= set(previous)


def persist_session(
    workspace: Path | str,
    session: Session,
    *,
    authority_ceiling: Sequence[str] | None = None,
    executor_started: bool = False,
) -> SessionControlState:
    """Write the session document + control plane (app-owned only).

    Revocation is **terminal and monotonic**: once a tombstone exists or the
    persisted session/control is revoked, this refuses clearing
    ``revoked_at_unix``, re-adding grants, or raising the authority ceiling.
    Ceiling changes without a fresh human-approved grant flow may only shrink.
    """
    if not isinstance(session, Session):
        raise OnlyWhenSessionError("session must be a Session object")
    ws = resolve_workspace(workspace)
    sid = session.session_id
    _ensure_session_tree(ws, sid)

    tomb = session_has_revoke_tombstone(ws, sid)
    prior_session = _try_load_existing_session(ws, sid)
    prior_control = _try_load_existing_control(ws, sid)
    prior_revoked = bool(
        tomb
        or (prior_session is not None and prior_session.revoked_at_unix is not None)
        or (
            prior_control is not None
            and (
                prior_control.grants_revoked
                or prior_control.revoked_at_unix is not None
            )
        )
    )

    if authority_ceiling is None:
        ceiling = default_authority_ceiling_for_session(session)
    else:
        ceiling = _normalize_authority_ceiling(
            authority_ceiling, label="authority_ceiling"
        )

    # Terminal revoke checks first (clearer than ceiling errors on undo attempts).
    if prior_revoked:
        if session.revoked_at_unix is None:
            raise OnlyWhenSessionError(
                f"session {sid!r}: {REASON_REVOCATION_TERMINAL} "
                "(cannot clear revoked_at_unix after end_session)"
            )
        if session.grant_ids:
            raise OnlyWhenSessionError(
                f"session {sid!r}: {REASON_REVOCATION_TERMINAL} "
                "(cannot re-add grants after end_session)"
            )

    if prior_control is not None:
        # No silent ceiling increase (human grant flow is out of scope).
        if not _ceiling_is_subset(ceiling, prior_control.authority_ceiling):
            raise OnlyWhenSessionError(
                f"{REASON_AUTHORITY_INCREASE_REFUSED}: persist_session cannot "
                f"raise authority_ceiling (previous={list(prior_control.authority_ceiling)} "
                f"proposed={list(ceiling)})"
            )

    if prior_revoked:
        prior_revoked_at = None
        if prior_session is not None and prior_session.revoked_at_unix is not None:
            prior_revoked_at = prior_session.revoked_at_unix
        if prior_control is not None and prior_control.revoked_at_unix is not None:
            if prior_revoked_at is None:
                prior_revoked_at = prior_control.revoked_at_unix
            else:
                prior_revoked_at = min(prior_revoked_at, prior_control.revoked_at_unix)
        # Monotonic: revoked_at may not move earlier than the first revoke,
        # and may not be cleared. Later timestamps on re-persist of an already
        # revoked doc are refused if they would rewrite history oddly — keep
        # the earliest known revoke time.
        if prior_revoked_at is not None and session.revoked_at_unix != prior_revoked_at:
            # Allow only keeping the same timestamp.
            raise OnlyWhenSessionError(
                f"session {sid!r}: {REASON_REVOCATION_TERMINAL} "
                "(cannot rewrite revoked_at_unix)"
            )
        if not tomb:
            # Heal missing tombstone when control/session already revoked.
            _write_revoke_tombstone(
                ws, sid, revoked_at_unix=session.revoked_at_unix
            )
        control = SessionControlState(
            schema_version=CURRENT_SESSION_CONTROL_SCHEMA_VERSION,
            session_id=sid,
            grants_revoked=True,
            revoked_at_unix=session.revoked_at_unix,
            executor_started=bool(
                executor_started
                or (prior_control.executor_started if prior_control else False)
            ),
            in_flight=bool(prior_control.in_flight) if prior_control else False,
            in_flight_reported_at_unix=(
                prior_control.in_flight_reported_at_unix if prior_control else None
            ),
            authority_ceiling=ceiling,
            contract_version=CURRENT_CONTRACT_VERSION,
        )
    else:
        if session.revoked_at_unix is not None:
            # Persisting an already-revoked document for a fresh tree: write
            # tombstone and force grants empty.
            if session.grant_ids:
                raise OnlyWhenSessionError(
                    f"session {sid!r}: revoked session must not list grant_ids"
                )
            _write_revoke_tombstone(
                ws, sid, revoked_at_unix=session.revoked_at_unix
            )
            control = SessionControlState(
                schema_version=CURRENT_SESSION_CONTROL_SCHEMA_VERSION,
                session_id=sid,
                grants_revoked=True,
                revoked_at_unix=session.revoked_at_unix,
                executor_started=bool(executor_started),
                in_flight=False,
                in_flight_reported_at_unix=None,
                authority_ceiling=ceiling,
                contract_version=CURRENT_CONTRACT_VERSION,
            )
        else:
            control = SessionControlState(
                schema_version=CURRENT_SESSION_CONTROL_SCHEMA_VERSION,
                session_id=sid,
                grants_revoked=False,
                revoked_at_unix=None,
                executor_started=bool(executor_started),
                in_flight=False,
                in_flight_reported_at_unix=None,
                authority_ceiling=ceiling,
                contract_version=CURRENT_CONTRACT_VERSION,
            )

    _write_json_via_dirfd(ws, _session_rel_parts(sid, SESSION_FILENAME), session.to_dict())
    _write_json_via_dirfd(
        ws, _session_rel_parts(sid, CONTROL_FILENAME), control.to_dict()
    )
    return control


def load_session(workspace: Path | str, session_id: str) -> Session:
    """Load a persisted Session document via dirfd (fail closed).

    Detectable tamper: revoke tombstone present while the document claims
    active → ``OnlyWhenSessionError``.
    """
    ws = resolve_workspace(workspace)
    sid = validate_id(session_id)
    try:
        payload = _read_json_via_dirfd(ws, _session_rel_parts(sid, SESSION_FILENAME))
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenSessionError(f"cannot load session document: {exc}") from exc
    try:
        session = parse_session(payload)
    except OnlyWhenSchemaError as exc:
        raise OnlyWhenSessionError(f"session document invalid: {exc}") from exc
    if session.session_id != sid:
        raise OnlyWhenSessionError(
            f"session_id mismatch: path {sid!r} vs document {session.session_id!r}"
        )
    tomb = session_has_revoke_tombstone(ws, sid)
    if tomb and session.revoked_at_unix is None:
        raise OnlyWhenSessionError(
            f"session {sid!r}: {REASON_INCONSISTENT_REVOCATION} "
            "(tombstone present but session.revoked_at_unix is null)"
        )
    if tomb and session.grant_ids:
        raise OnlyWhenSessionError(
            f"session {sid!r}: {REASON_INCONSISTENT_REVOCATION} "
            "(tombstone present but grant_ids non-empty)"
        )
    return session


def load_session_control(
    workspace: Path | str, session_id: str
) -> SessionControlState:
    """Load control-plane state via dirfd (fail closed).

    Detectable tamper: revoke tombstone present while control claims active
    → ``OnlyWhenSessionError``.
    """
    ws = resolve_workspace(workspace)
    sid = validate_id(session_id)
    try:
        payload = _read_json_via_dirfd(ws, _session_rel_parts(sid, CONTROL_FILENAME))
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenSessionError(f"cannot load session control: {exc}") from exc
    control = parse_session_control(payload)
    if control.session_id != sid:
        raise OnlyWhenSessionError(
            f"session_id mismatch: path {sid!r} vs control {control.session_id!r}"
        )
    tomb = session_has_revoke_tombstone(ws, sid)
    if tomb and not (control.grants_revoked and control.revoked_at_unix is not None):
        raise OnlyWhenSessionError(
            f"session {sid!r}: {REASON_INCONSISTENT_REVOCATION} "
            "(tombstone present but control not fully revoked)"
        )
    return control


def mark_executor_started(
    workspace: Path | str,
    session_id: str,
    *,
    now_unix: int,
) -> SessionControlState:
    """Record that a bounded executor has already started for this session.

    Fails closed when the session is revoked or expired — starting new
    execution after stop/expiry is refused.
    """
    ws = resolve_workspace(workspace)
    sid = validate_id(session_id)
    clock = _require_unix_clock(now_unix, "now_unix")
    session = load_session(ws, sid)
    control = load_session_control(ws, sid)
    _assert_revocation_consistent(ws, session, control)
    _assert_session_active_for_new_work(ws, session, control, now_unix=clock)

    updated = SessionControlState(
        schema_version=control.schema_version,
        session_id=control.session_id,
        grants_revoked=control.grants_revoked,
        revoked_at_unix=control.revoked_at_unix,
        executor_started=True,
        in_flight=control.in_flight,
        in_flight_reported_at_unix=control.in_flight_reported_at_unix,
        authority_ceiling=control.authority_ceiling,
        contract_version=control.contract_version,
    )
    _write_json_via_dirfd(
        ws, _session_rel_parts(sid, CONTROL_FILENAME), updated.to_dict()
    )
    return updated


def _session_is_expired(session: Session, *, now_unix: int) -> bool:
    """Inclusive expiry: ``now_unix >= expires_at_unix`` is expired."""
    return now_unix >= session.expires_at_unix


def _assert_session_active_for_new_work(
    workspace: Path,
    session: Session,
    control: SessionControlState,
    *,
    now_unix: int,
) -> None:
    if session_has_revoke_tombstone(workspace, session.session_id):
        raise OnlyWhenSessionError(
            f"session {session.session_id!r} is revoked ({REASON_SESSION_REVOKED})"
        )
    if session.revoked_at_unix is not None or control.grants_revoked:
        raise OnlyWhenSessionError(
            f"session {session.session_id!r} is revoked ({REASON_SESSION_REVOKED})"
        )
    if control.revoked_at_unix is not None:
        raise OnlyWhenSessionError(
            f"session {session.session_id!r} is revoked ({REASON_SESSION_REVOKED})"
        )
    if _session_is_expired(session, now_unix=now_unix):
        raise OnlyWhenSessionError(
            f"session {session.session_id!r} is expired ({REASON_SESSION_EXPIRED})"
        )


def end_session(
    workspace: Path | str,
    session_id: str,
    *,
    now_unix: int,
    executor_started: bool | None = None,
) -> EndSessionResult:
    """Stop the session: revoke new grants; report in-flight honestly.

    * Sets ``revoked_at_unix`` on the session document.
    * Clears ``grant_ids`` so no new grant list remains authoritative.
    * Marks control-plane ``grants_revoked``.
    * When the executor already started (persisted flag and/or
      ``executor_started=True`` argument), sets ``in_flight`` rather than
      claiming a clean stop.
    * Idempotent if already revoked: preserves an existing ``in_flight``
      flag (never silently clears honesty bits).
    """
    ws = resolve_workspace(workspace)
    sid = validate_id(session_id)
    clock = _require_unix_clock(now_unix, "now_unix")
    session = load_session(ws, sid)
    control = load_session_control(ws, sid)
    _assert_revocation_consistent(ws, session, control)

    already_started = bool(control.executor_started)
    if executor_started is not None:
        if not isinstance(executor_started, bool):
            raise OnlyWhenSessionError("executor_started must be a boolean when set")
        already_started = already_started or executor_started

    if (
        session.revoked_at_unix is not None
        or control.grants_revoked
        or session_has_revoke_tombstone(ws, sid)
    ):
        # Already stopped: keep honesty bits; optionally raise in_flight if
        # caller now reports an already-started executor that was missed.
        in_flight = bool(control.in_flight) or already_started
        reported_at = control.in_flight_reported_at_unix
        if in_flight and reported_at is None:
            reported_at = clock
        revoked_at = (
            session.revoked_at_unix
            if session.revoked_at_unix is not None
            else control.revoked_at_unix
        )
        if revoked_at is None:
            revoked_at = clock
        updated_control = SessionControlState(
            schema_version=control.schema_version,
            session_id=control.session_id,
            grants_revoked=True,
            revoked_at_unix=revoked_at,
            executor_started=already_started or control.executor_started,
            in_flight=in_flight,
            in_flight_reported_at_unix=reported_at if in_flight else None,
            authority_ceiling=control.authority_ceiling,
            contract_version=control.contract_version,
        )
        revoked_session = Session(
            schema_version=session.schema_version,
            session_id=session.session_id,
            user_id=session.user_id,
            agent=session.agent,
            mode=session.mode,
            runtime_identity=session.runtime_identity,
            policy_revision=session.policy_revision,
            model_destination=session.model_destination,
            grant_ids=(),  # new grants revoked
            started_at_unix=session.started_at_unix,
            expires_at_unix=session.expires_at_unix,
            revoked_at_unix=revoked_at,
            contract_version=session.contract_version,
        )
        _write_revoke_tombstone(ws, sid, revoked_at_unix=revoked_at)
        _write_json_via_dirfd(
            ws, _session_rel_parts(sid, SESSION_FILENAME), revoked_session.to_dict()
        )
        _write_json_via_dirfd(
            ws, _session_rel_parts(sid, CONTROL_FILENAME), updated_control.to_dict()
        )
        return EndSessionResult(
            session=revoked_session,
            control=updated_control,
            grants_revoked=True,
            in_flight=in_flight,
            revoked_at_unix=revoked_at,
        )

    in_flight = already_started
    revoked_session = Session(
        schema_version=session.schema_version,
        session_id=session.session_id,
        user_id=session.user_id,
        agent=session.agent,
        mode=session.mode,
        runtime_identity=session.runtime_identity,
        policy_revision=session.policy_revision,
        model_destination=session.model_destination,
        grant_ids=(),  # revoke new grants immediately
        started_at_unix=session.started_at_unix,
        expires_at_unix=session.expires_at_unix,
        revoked_at_unix=clock,
        contract_version=session.contract_version,
    )
    updated_control = SessionControlState(
        schema_version=control.schema_version,
        session_id=control.session_id,
        grants_revoked=True,
        revoked_at_unix=clock,
        executor_started=already_started,
        in_flight=in_flight,
        in_flight_reported_at_unix=clock if in_flight else None,
        authority_ceiling=control.authority_ceiling,
        contract_version=control.contract_version,
    )
    # Tombstone first so concurrent ingest/read races fail closed.
    _write_revoke_tombstone(ws, sid, revoked_at_unix=clock)
    _write_json_via_dirfd(
        ws, _session_rel_parts(sid, SESSION_FILENAME), revoked_session.to_dict()
    )
    _write_json_via_dirfd(
        ws, _session_rel_parts(sid, CONTROL_FILENAME), updated_control.to_dict()
    )
    return EndSessionResult(
        session=revoked_session,
        control=updated_control,
        grants_revoked=True,
        in_flight=in_flight,
        revoked_at_unix=clock,
    )


def session_allows_snapshot_read(
    session: Session,
    control: SessionControlState,
    *,
    now_unix: int,
    tombstone_present: bool = False,
) -> tuple[bool, str | None]:
    """Return ``(allowed, deny_reason)`` for a snapshot read under this session.

    Checks revocation, inclusive expiry, grant list, and whether
    ``read_snapshot`` remains in ``authority_ceiling``.
    """
    clock = _require_unix_clock(now_unix, "now_unix")
    if (
        tombstone_present
        or control.grants_revoked
        or session.revoked_at_unix is not None
        or control.revoked_at_unix is not None
    ):
        return False, REASON_SESSION_REVOKED
    if _session_is_expired(session, now_unix=clock):
        return False, REASON_SESSION_EXPIRED
    if "read_snapshot" not in control.authority_ceiling:
        return False, REASON_AUTHORITY_CEILING
    if not session.grant_ids:
        # Empty grant list after revoke, or never granted — deny new reads.
        return False, REASON_GRANTS_REVOKED
    return True, None


def assert_snapshot_read_allowed(
    workspace: Path | str,
    session_id: str,
    *,
    now_unix: int,
) -> tuple[Session, SessionControlState]:
    """Fail closed unless the session still authorizes snapshot reads."""
    ws = resolve_workspace(workspace)
    sid = validate_id(session_id)
    clock = _require_unix_clock(now_unix, "now_unix")
    # Store-layer gate (tombstone) before reading control-plane docs.
    try:
        assert_session_store_not_revoked(ws, sid)
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenSessionError(
            f"snapshot read denied for session {sid!r}: {REASON_SESSION_REVOKED}"
        ) from exc
    session = load_session(ws, sid)
    control = load_session_control(ws, sid)
    _assert_revocation_consistent(ws, session, control)
    allowed, reason = session_allows_snapshot_read(
        session,
        control,
        now_unix=clock,
        tombstone_present=session_has_revoke_tombstone(ws, sid),
    )
    if not allowed:
        raise OnlyWhenSessionError(
            f"snapshot read denied for session {sid!r}: {reason}"
        )
    return session, control


def _load_manifest_entry(
    workspace: Path, session_id: str, resource_id: str
) -> dict[str, Any]:
    """Load one snapshot manifest entry via dirfd; fail closed if missing."""
    rid = validate_id(resource_id)
    store = session_snapshot_root(workspace, session_id)
    rel = store.relative_to(workspace).as_posix()
    parts = PurePosixPath(rel).parts + (MANIFEST_FILENAME,)
    try:
        payload = _read_json_via_dirfd(workspace, parts)
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenSessionError(f"cannot load snapshot manifest: {exc}") from exc
    entries = payload.get("entries")
    if not isinstance(entries, list):
        raise OnlyWhenSessionError("snapshot manifest entries must be an array")
    for item in entries:
        if not isinstance(item, dict):
            continue
        if item.get("resource_id") == rid:
            return item
    raise OnlyWhenSessionError(
        f"resource {rid!r} is not in the session snapshot grant list "
        f"({REASON_RESOURCE_NOT_GRANTED})"
    )


def _read_store_bytes(workspace: Path, store_relpath: str) -> tuple[bytes, str]:
    """Read a store copy via dirfd; return (content, sha256 hex)."""
    try:
        rel = _snapshots._relpath_or_snapshot_error(
            store_relpath, label="store_relpath"
        )
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenSessionError(str(exc)) from exc
    try:
        ensure_within(workspace, Path(rel), label="store_relpath")
    except PathEscapeError as exc:
        raise OnlyWhenSessionError(str(exc)) from exc

    # Must stay under the onlywhen sessions tree (never user sources).
    if not rel.startswith(".runspecimen/onlywhen/sessions/"):
        raise OnlyWhenSessionError(
            f"refusing store_relpath outside OnlyWhen session store: {rel}"
        )

    try:
        leaf_fd, abs_path = _snapshots._open_source_fd(
            workspace, rel, kind="snapshot-store"
        )
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenSessionError(f"cannot open snapshot copy: {exc}") from exc
    try:
        _snapshots._assert_regular_fd_safe(
            leaf_fd, abs_path, allow_hardlink=True
        )
        hasher = hashlib.sha256()
        chunks: list[bytes] = []
        total = 0
        limit = _snapshots.DEFAULT_PER_FILE_BYTE_LIMIT
        while True:
            block = os.read(leaf_fd, _snapshots._CHUNK)
            if not block:
                break
            total += len(block)
            if total > limit:
                raise OnlyWhenSessionError(
                    f"snapshot copy exceeds byte limit ({limit}): {abs_path}"
                )
            hasher.update(block)
            chunks.append(block)
        return b"".join(chunks), hasher.hexdigest()
    finally:
        _snapshots._close_quiet(leaf_fd)


def read_session_snapshot(
    workspace: Path | str,
    session_id: str,
    resource_id: str,
    *,
    now_unix: int,
) -> SnapshotReadResult:
    """Read a granted snapshot copy; denied after revoke / expiry.

    Never writes sources. Opens the app-owned store copy with dirfd
    ``O_NOFOLLOW`` walks. Post-revoke and post-expiry reads fail closed.
    """
    ws = resolve_workspace(workspace)
    sid = validate_id(session_id)
    rid = validate_id(resource_id)
    clock = _require_unix_clock(now_unix, "now_unix")
    assert_snapshot_read_allowed(ws, sid, now_unix=clock)

    entry = _load_manifest_entry(ws, sid, rid)
    origin = entry.get("origin")
    store_relpath = entry.get("store_relpath")
    expected_hash = entry.get("snapshot_sha256")
    if not isinstance(origin, str) or not origin:
        raise OnlyWhenSessionError("manifest entry missing origin")
    if not isinstance(store_relpath, str) or not store_relpath:
        raise OnlyWhenSessionError("manifest entry missing store_relpath")
    if not isinstance(expected_hash, str) or len(expected_hash) != 64:
        raise OnlyWhenSessionError("manifest entry missing snapshot_sha256")

    # Grant id must still be listed on the active session document.
    grant_id = entry.get("grant_id")
    session = load_session(ws, sid)
    if not isinstance(grant_id, str) or grant_id not in session.grant_ids:
        raise OnlyWhenSessionError(
            f"snapshot read denied for session {sid!r}: {REASON_RESOURCE_NOT_GRANTED}"
        )

    content, digest = _read_store_bytes(ws, store_relpath)
    if digest != expected_hash.lower():
        raise OnlyWhenSessionError(
            f"snapshot copy digest mismatch for resource {rid!r} (fail closed)"
        )
    return SnapshotReadResult(
        session_id=sid,
        resource_id=rid,
        origin=origin,
        store_relpath=store_relpath,
        snapshot_sha256=digest,
        content=content,
    )


def evaluate_authority_after_trial_or_expiry(
    previous_ceiling: Sequence[str] | frozenset[str] | set[str],
    proposed_ceiling: Sequence[str] | frozenset[str] | set[str],
    *,
    trial_expired: bool = False,
    session_expired: bool = False,
    session: Session | None = None,
    control: SessionControlState | None = None,
    now_unix: int | None = None,
) -> frozenset[str]:
    """Hook for later trial work: refuse silent authority increases.

    Ceiling changes without a fresh human-approved grant flow may **only
    shrink** (proposed must be a subset of previous). When ``session`` /
    ``control`` are provided, expired/revoked flags are **derived** from
    that state (inclusive expiry; tombstone/control/session revoke bits)
    rather than trusting caller booleans alone.

    Returns the effective frozenset ceiling (``previous & proposed``).
    """
    previous = frozenset(
        _normalize_authority_ceiling(previous_ceiling, label="previous_ceiling")
    )
    proposed = frozenset(
        _normalize_authority_ceiling(proposed_ceiling, label="proposed_ceiling")
    )

    derived_expired = False
    derived_revoked = False
    if session is not None:
        if now_unix is None:
            raise OnlyWhenSessionError(
                "now_unix is required when session is provided to "
                "evaluate_authority_after_trial_or_expiry"
            )
        clock = _require_unix_clock(now_unix, "now_unix")
        derived_expired = _session_is_expired(session, now_unix=clock)
        derived_revoked = session.revoked_at_unix is not None
    if control is not None:
        derived_revoked = derived_revoked or bool(control.grants_revoked)
        derived_revoked = derived_revoked or control.revoked_at_unix is not None

    # Prefer derived state; OR with caller flags only when no session/control
    # was supplied for that dimension.
    effective_expired = (
        derived_expired if session is not None else bool(session_expired)
    )
    effective_revoked = derived_revoked
    if session is None and control is None:
        effective_expired = bool(session_expired)
        # Caller cannot invent "not revoked" against nothing; flags unused.

    # Always only-shrink (human grant flow out of scope for M1-09).
    extras = sorted(proposed - previous)
    if extras:
        context = []
        if trial_expired:
            context.append("trial_expired")
        if effective_expired:
            context.append("session_expired")
        if effective_revoked:
            context.append("session_revoked")
        suffix = f" ({', '.join(context)})" if context else ""
        raise OnlyWhenSessionError(
            f"{REASON_AUTHORITY_INCREASE_REFUSED}: cannot add {extras} "
            f"without fresh human-approved grant flow{suffix} "
            f"(previous={sorted(previous)})"
        )
    return previous & proposed


def apply_authority_ceiling(
    workspace: Path | str,
    session_id: str,
    proposed_ceiling: Sequence[str] | frozenset[str] | set[str],
    *,
    now_unix: int,
    trial_expired: bool = False,
) -> SessionControlState:
    """Persist a new authority ceiling; only shrink (no silent increase).

    Expired/revoked flags are derived from the persisted session + control
    (+ revoke tombstone), not trusted from the caller alone.
    """
    ws = resolve_workspace(workspace)
    sid = validate_id(session_id)
    clock = _require_unix_clock(now_unix, "now_unix")
    session = load_session(ws, sid)
    control = load_session_control(ws, sid)
    _assert_revocation_consistent(ws, session, control)
    effective = evaluate_authority_after_trial_or_expiry(
        control.authority_ceiling,
        proposed_ceiling,
        trial_expired=trial_expired,
        session=session,
        control=control,
        now_unix=clock,
    )
    updated = SessionControlState(
        schema_version=control.schema_version,
        session_id=control.session_id,
        grants_revoked=control.grants_revoked,
        revoked_at_unix=control.revoked_at_unix,
        executor_started=control.executor_started,
        in_flight=control.in_flight,
        in_flight_reported_at_unix=control.in_flight_reported_at_unix,
        authority_ceiling=tuple(sorted(effective)),
        contract_version=control.contract_version,
    )
    _write_json_via_dirfd(
        ws, _session_rel_parts(sid, CONTROL_FILENAME), updated.to_dict()
    )
    return updated


# Re-export schema constants useful to callers / tests.
__all__ = [
    "AUTHORITY_CAPABILITIES",
    "CONTROL_FILENAME",
    "CURRENT_SESSION_CONTROL_SCHEMA_VERSION",
    "EndSessionResult",
    "OnlyWhenSessionError",
    "REASON_AUTHORITY_CEILING",
    "REASON_AUTHORITY_INCREASE_REFUSED",
    "REASON_GRANTS_REVOKED",
    "REASON_INCONSISTENT_REVOCATION",
    "REASON_RESOURCE_NOT_GRANTED",
    "REASON_REVOCATION_TERMINAL",
    "REASON_SESSION_EXPIRED",
    "REASON_SESSION_REVOKED",
    "REVOKE_TOMBSTONE_FILENAME",
    "SCHEMA_KIND_REVOKE_TOMBSTONE",
    "SCHEMA_KIND_SESSION_CONTROL",
    "SESSION_FILENAME",
    "SnapshotReadResult",
    "SessionControlState",
    "apply_authority_ceiling",
    "assert_snapshot_read_allowed",
    "default_authority_ceiling_for_session",
    "end_session",
    "evaluate_authority_after_trial_or_expiry",
    "load_session",
    "load_session_control",
    "mark_executor_started",
    "parse_session_control",
    "persist_session",
    "read_session_snapshot",
    "session_allows_snapshot_read",
    "session_control_path",
    "session_dir",
    "session_document_path",
]

# Silence unused import lint for schema constant kept for doc cross-refs.
_ = (SCHEMA_KIND_SESSION, CURRENT_ONLYWHEN_SCHEMA_VERSION)
