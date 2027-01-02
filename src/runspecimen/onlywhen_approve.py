"""OnlyWhen OW-M1-07 — bind budget proposal to existing approve lifecycle.

Dry integration: generate a pinned RunSpecimen contract for the handoff typed
budget patch, surface the exact ``runspecimen approve …`` command, document the
human TTY step, and automate **only** ``preflight`` → ``run`` → ``postflight``
(then a leased promote of validated applied bytes onto live ``budget.json``)
after a human-created approval.

``prepare_budget_approve_binding`` is **non-destructive** to the live
``budget.json``: it copies before-state into a pinned input capture, never
moves or unlinks the live file, and finishes digest / financial validation
before writing binding artifacts. The engine writes a separate pinned applied
output; ``run_budget_patch_after_approval`` runs ``postflight`` then promotes
that output onto the live target under the workspace lease via dirfd (M1-03
pattern) only after a human-created approval. Promote reads applied bytes once
under the lease (``O_NOFOLLOW`` + fstat), validates them against the expected
after-state and the bound proposal/contract/before digests **before** any
replace, then writes those exact validated bytes (write-loop + fsync + parent
dir fsync). Every promote path re-checks ``approval_is_valid`` (TTL / chain) and
pins ``confirm_channel`` to the prepare-recorded local TTY method
(``local_tty_approve`` / threat-model **T1**): ``remote_human_confirm``
cannot satisfy this path even when the engine would accept it (**T8**
planted/cross-channel refusal). Promote itself is the leased at-most-once
live replace (**T14**).
Run and resume re-bind the caller proposal to an **approval-bound** seal:
prepare writes ``onlywhen/bindings/proposal-seal.v1.json`` under contract
source roots as **schema_version 2** (``operation``, ``target`` path+sha256,
``canonical_arguments_sha256``, and full ``proposal_canonical_sha256`` over
``Proposal.to_dict()``) so TTY approval's ``source_hash`` covers it.
Authorize reads those seal bytes exactly once and derives both the field
assert and the audit ``proposal_seal_sha256`` (bytes digest) from that
read. Under the promote lease, after revalidating approval/``source_hash``,
the seal is reloaded and re-asserted against the proposal and the
authorize-time bytes digest; ``promote_started`` / ``promote_completed``
and applied-bind record the lease-verified bytes digest (closes
swap-restore TOCTOU). ``dataclasses.replace`` on the binding cannot forge
past the disk seal. Postflight / lease / preflight refusals are fixed
amount-free ``OnlyWhenApproveError`` messages raised outside ``except``
(no ``__cause__`` / ``__context__``). Promote is **at most once** per
authorization with the hash-chained event log as the trust anchor (same
model as approvals): under the lease, after validation, append a durable
``promote_started`` event **before** any live mutation; then rename +
fsyncs; then append ``promote_completed``. A receipt file is only a
derived convenience and never authorizes anything. If ``promote_started``
exists without ``promote_completed`` and live already equals the bound
after-state, recovery appends ``promote_completed`` only (no mutation). If
live is still before (or anything else) after ``promote_started``, refuse
and require a fresh human approval — never re-apply.
``promote_authorized_budget_patch`` is the promote-only resume seam after
``run`` reaches ``completed`` / ``postflighted`` (no new approval document;
still requires a non-expired approval).

Production approve still requires an interactive TTY and the exact phrase
``APPROVE``. This module never types or pipes ``APPROVE``, never adds a web /
API approve path, and never auto-approves. Tests must use the documented
``tests.helpers.approve`` seam (``skip_tty_check`` + PhraseReader) — not a
weakened production gate.

Agents must never type ``APPROVE`` and must never pass ``--human-invoked``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import stat
import sys
import time
import warnings
from dataclasses import dataclass
from pathlib import PurePosixPath, Path
from typing import Any, Mapping, Optional, Tuple, Union

from runspecimen.approve import (
    CONFIRM_PHRASE,
    PLANTED_OR_EDITED_APPROVAL,
    approval_is_valid,
    approval_matches_latest_event,
    latest_approval_event,
    load_approval,
)
from runspecimen.atomic import atomic_write_bytes_via_dir_fd
from runspecimen.certificate import (
    PROMOTED_OUTPUT_RELPATH,
    certified_promoted_output_digest,
    load_certificate,
    verify_run_receipt,
)
from runspecimen.contract import Contract, ContractError, load_contract
from runspecimen.errors import (
    ApprovalError,
    CertificateError,
    LeaseError,
    PathEscapeError,
    PostflightError,
    PreflightError,
    RunSpecimenError,
)
from runspecimen.events import EventLog
from runspecimen.hashutil import canonical_json_bytes, hash_source, sha256_bytes
from runspecimen.lease import hold_workspace_lease
from runspecimen.onlywhen_budget import (
    DEFAULT_BUDGET_AFTER_RELPATH,
    DEFAULT_BUDGET_BEFORE_RELPATH,
    APPROVAL_METHOD_LOCAL_TTY,
    BudgetDocument,
    OnlyWhenBudgetError,
    TypedBudgetPatch,
    _loads_budget_json,
    apply_typed_budget_patch,
    assert_proposal_matches_patch,
    budget_documents_financially_equal,
    handoff_subscriptions_limit_patch,
    load_budget_document_nofollow,
    parse_budget_document,
    patch_from_proposal,
)
from runspecimen.onlywhen_policy import (
    DECISION_PROPOSE_ONLY,
    FIRST_POLICY_PACK_ID,
    FIRST_POLICY_PACK_REVISION,
    RESOURCE_KIND_BUDGET_FILE,
    OnlyWhenPolicyError,
    PolicyResource,
    decision_is_propose_only,
    evaluate_operation,
)
from runspecimen.onlywhen_schemas import (
    CURRENT_CONTRACT_VERSION,
    CURRENT_ONLYWHEN_SCHEMA_VERSION,
    AuthorizationReference,
    Proposal,
    OnlyWhenSchemaError,
    authorization_reference_valid,
    parse_proposal,
    validate_onlywhen_relpath,
)
from runspecimen.onlywhen_snapshots import (
    DEFAULT_PER_FILE_BYTE_LIMIT,
    OnlyWhenSnapshotError,
    assert_proposal_target_path_safe,
    read_workspace_relpath_bytes,
)
import runspecimen.onlywhen_snapshots as _snaps
from runspecimen.paths import resolve_workspace, run_state_dir
from runspecimen.postflight import postflight
from runspecimen.preflight import preflight
from runspecimen.run import run_contract
from runspecimen.state import load_state

CURRENT_APPROVE_BIND_SCHEMA_VERSION = 1
SUPPORTED_APPROVE_BIND_SCHEMA_VERSIONS = frozenset({1})

SCHEMA_KIND_APPROVE_BINDING = "onlywhen.budget_approve_binding"

# Pinned first-pack paths — callers cannot choose destinations.
DEFAULT_BINDING_DIR_RELPATH = "onlywhen/bindings"
DEFAULT_CONTRACT_RELPATH = "onlywhen/bindings/budget-limit-patch.contract.json"
DEFAULT_PATCH_RELPATH = "onlywhen/bindings/typed-budget-patch.json"
DEFAULT_EXECUTOR_RELPATH = "onlywhen/bindings/apply_typed_budget_patch.py"
# Immutable before-state input (hashed in contract source). Copied from the
# live budget; prepare never moves/unlinks the live file.
DEFAULT_LIVE_INPUT_RELPATH = "onlywhen/bindings/live-budget-input.json"
# Approval-bound proposal seal (under contract source roots → covered by
# approval.source_hash). Digests only — never raw money amounts.
DEFAULT_PROPOSAL_SEAL_RELPATH = "onlywhen/bindings/proposal-seal.v1.json"
SCHEMA_KIND_PROPOSAL_SEAL = "onlywhen.proposal_seal.v1"
# v2: full canonical proposal digest (every Proposal field, expiry included).
CURRENT_PROPOSAL_SEAL_SCHEMA_VERSION = 2
_PROPOSAL_SEAL_FIELDS = frozenset(
    {
        "schema_kind",
        "schema_version",
        "proposal_id",
        "proposal_revision",
        "contract_version",
        "operation",
        "target_path",
        "target_sha256",
        "canonical_arguments_sha256",
        "proposal_canonical_sha256",
        "proposal_seal_sha256",
    }
)
# Engine asserted output (outside source roots). Promoted to live after run.
DEFAULT_APPLIED_OUTPUT_RELPATH = PROMOTED_OUTPUT_RELPATH
DEFAULT_APPLIED_DIGEST_RELPATH = "onlywhen/applied/budget-applied.bound-sha256"
DEFAULT_LIVE_BUDGET_RELPATH = "budget.json"

_PROMOTE_TEMP_LEAF = ".budget.json.onlywhen-promote"
_APPLIED_DIGEST_LEAF = "budget-applied.bound-sha256"
_APPLIED_OUTPUT_LEAF = "budget-applied.json"
_APPLIED_DIR_PARTS: tuple[str, ...] = ("onlywhen", "applied")
PROMOTE_RECEIPT_FILENAME = "budget-promote.receipt.json"
PROMOTE_STARTED_EVENT = "promote_started"
PROMOTE_COMPLETED_EVENT = "promote_completed"
# Fixed amount/path-free trail refusal (also compared by identity in Activity).
PROMOTE_TRAIL_ORDERING_REFUSED = (
    "promote trail ordering invalid; refuse promote lookup"
)
# Fixed path-free binding identity refusal at public lookup entry.
LOOKUP_BINDING_IDENTITY_REFUSED = (
    "binding identity type mismatch; refuse promote lookup"
)
# Fixed path-free PathEscapeError/OSError wrap on public lookup IO.
LOOKUP_PATH_IO_REFUSED = (
    "promote lookup path unreadable; refuse promote lookup"
)
# Legacy single-shot event from earlier M1-07 revisions (still refuse if present).
PROMOTE_LEGACY_EVENT = "onlywhen_budget_promoted"
SCHEMA_KIND_PROMOTE_RECEIPT = "onlywhen.budget_promote_receipt"

EXECUTOR_IDENTITY = "onlywhen.typed-budget-patch.v1"
DEFAULT_CAMPAIGN_ID = "onlywhen-budget"
DEFAULT_RUN_ID = "budget-patch-r1"

# Fixed human-step prose (not agent-authored). Display only — does not settle.
HUMAN_APPROVE_STEPS: tuple[str, ...] = (
    "Open a real Terminal or PTY on this Mac (not a pipe, script, or agent).",
    "Run the exact command shown on the proposal / binding card.",
    f"When prompted, type {CONFIRM_PHRASE} exactly. Agents must never type or "
    f"pipe {CONFIRM_PHRASE} and must never pass --human-invoked.",
    "After approval settles, OnlyWhen may automate preflight → run → "
    "postflight for this contract, then promote validated applied bytes onto "
    "live budget.json under lease. The dashboard stays read-only and cannot "
    "approve through the app.",
)

# Prepare-time disk writers only (never the live budget target).
_PINNED_PREPARE_WRITE_RELPATHS: frozenset[str] = frozenset(
    {
        DEFAULT_CONTRACT_RELPATH,
        DEFAULT_PATCH_RELPATH,
        DEFAULT_EXECUTOR_RELPATH,
        DEFAULT_LIVE_INPUT_RELPATH,
        DEFAULT_PROPOSAL_SEAL_RELPATH,
    }
)

_PROTECTED_READ_ONLY_RELPATHS: frozenset[str] = frozenset(
    {
        DEFAULT_BUDGET_BEFORE_RELPATH,
        DEFAULT_BUDGET_AFTER_RELPATH,
    }
)

# Reviewed executor template. Writes the pinned applied output (not live).
# Atomic write uses held parent dir fds (O_DIRECTORY|O_NOFOLLOW) + exclusive
# temp leaf + os.replace with dir_fds — no path-based tempfile writer.
_REVIEWED_EXECUTOR_SOURCE = '''\
"""Reviewed OnlyWhen typed-budget-patch executor (OW-M1-07).

Reads the immutable patch + live-budget input under onlywhen/bindings/ and
writes the pinned applied output under onlywhen/applied/. Does not touch
budget.json (promotion is post-approval under lease). Not an approve path.

Live-budget JSON uses the same fail-closed gates as
``onlywhen_budget._loads_budget_json`` / approve
``_budget_document_from_utf8_bytes`` (digit limit, signed-zero, duplicate
keys). Helpers are inlined because the contract job env does not inherit
``PYTHONPATH`` and must stay import-free of ``runspecimen``.
"""
from __future__ import annotations

import errno
import json
import os
import stat
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PATCH_RELPATH = "onlywhen/bindings/typed-budget-patch.json"
INPUT_RELPATH = "onlywhen/bindings/live-budget-input.json"
APPLIED_RELPATH = "onlywhen/applied/budget-applied.json"
HANDOFF_LIMIT_BEFORE = Decimal("35.00")
HANDOFF_LIMIT_AFTER = Decimal("40.00")
HANDOFF_ANNUAL_BEFORE = Decimal("1200.00")
HANDOFF_ANNUAL_AFTER = Decimal("1205.00")
# Match onlywhen_budget._MAX_JSON_INT_DIGITS (approve / #133 JSON gates).
_MAX_JSON_INT_DIGITS = 4300
# Match onlywhen_budget._MAX_JSON_NESTING_DEPTH (interpreter-independent).
_MAX_JSON_NESTING_DEPTH = 64


class _BudgetJsonGateError(Exception):
    """Internal JSON gate refusal (amount-free; never echoed via str(exc))."""


def _money(value: object, label: str) -> Decimal:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise SystemExit(f"{label} is not a decimal money amount") from exc
    if amount != amount.quantize(Decimal("0.01")):
        raise SystemExit(f"{label} must have at most two decimal places")
    return amount


def _object_without_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    """``object_pairs_hook`` that refuses duplicate JSON object keys."""
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _BudgetJsonGateError("duplicate JSON field")
        result[key] = value
    return result


def _json_parse_int_refuse_signed_zero(token: str) -> int:
    """``parse_int`` hook: refuse ``-0`` and oversized integers (pre-int)."""
    if token == "-0":
        raise _BudgetJsonGateError("JSON number must not be signed zero")
    body = token[1:] if token.startswith("-") else token
    if not body.isdigit() or len(body) > _MAX_JSON_INT_DIGITS:
        raise _BudgetJsonGateError("JSON integer exceeds conversion limits")
    try:
        return int(token)
    except ValueError as exc:
        raise _BudgetJsonGateError("JSON integer exceeds conversion limits") from exc


def _json_parse_float_refuse_signed_zero(token: str) -> float:
    """``parse_float`` hook: refuse signed-zero float tokens."""
    try:
        value = Decimal(token)
    except (InvalidOperation, ValueError) as exc:
        raise _BudgetJsonGateError("invalid JSON number token") from exc
    if value == 0 and (token.startswith("-") or value.is_signed()):
        raise _BudgetJsonGateError("JSON number must not be signed zero")
    return float(token)


def _assert_budget_json_nesting_within_limit(text: str) -> None:
    """Refuse JSON whose brace/bracket container nesting exceeds the max depth.

    Linear scan; characters inside JSON string literals (backslash escapes
    included) do not affect depth. Matches onlywhen_budget nesting gate.
    """
    if not isinstance(text, str):
        raise _BudgetJsonGateError("budget JSON must be a string")
    depth = 0
    in_string = False
    escape = False
    for ch in text:
        if in_string:
            if escape:
                escape = False
                continue
            if ch == "\\\\":
                escape = True
                continue
            if ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
            continue
        if ch == "{" or ch == "[":
            depth += 1
            if depth > _MAX_JSON_NESTING_DEPTH:
                raise _BudgetJsonGateError(
                    "budget JSON parse failed: nesting too deep"
                )
        elif ch == "}" or ch == "]":
            if depth > 0:
                depth -= 1


def _loads_budget_json(text: str) -> Any:
    """Parse budget JSON; refuse duplicate keys and signed-zero number tokens.

    Same contract as runspecimen.onlywhen_budget._loads_budget_json.
    """
    _assert_budget_json_nesting_within_limit(text)
    try:
        return json.loads(
            text,
            object_pairs_hook=_object_without_duplicate_keys,
            parse_int=_json_parse_int_refuse_signed_zero,
            parse_float=_json_parse_float_refuse_signed_zero,
        )
    except RecursionError as exc:
        raise _BudgetJsonGateError(
            "budget JSON parse failed: nesting too deep"
        ) from exc


def _load_live_budget_input_dict(raw: bytes) -> Dict[str, Any]:
    """Decode + ``_loads_budget_json`` with amount-free SystemExit wrapping."""
    parse_failure = False
    payload: Any = None
    try:
        text = raw.decode("utf-8")
        payload = _loads_budget_json(text)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, _BudgetJsonGateError):
        # Amount-free: never echo token / ``str(exc)`` / cause chain.
        parse_failure = True
    if parse_failure:
        raise SystemExit("live-budget input JSON parse failed")
    if not isinstance(payload, dict):
        raise SystemExit("budget document must be a JSON object")
    return payload


def _require_dir_fd_support() -> None:
    """Fail closed unless POSIX dir_fd + O_DIRECTORY + O_NOFOLLOW exist."""
    if os.name != "posix":
        raise SystemExit("reviewed executor requires POSIX dir_fd path walks")
    if not hasattr(os, "O_DIRECTORY") or not hasattr(os, "O_NOFOLLOW"):
        raise SystemExit(
            "reviewed executor requires O_DIRECTORY and O_NOFOLLOW"
        )


def _cloexec(flags: int) -> int:
    if hasattr(os, "O_CLOEXEC"):
        return flags | os.O_CLOEXEC
    return flags


def _open_dir_nofollow(parent_fd: Optional[int], name: str) -> int:
    _require_dir_fd_support()
    flags = _cloexec(os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if parent_fd is None:
            return os.open(name, flags)
        return os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        if getattr(exc, "errno", None) in {errno.ELOOP, errno.EPERM}:
            raise SystemExit(f"refusing symlink directory: {name}") from exc
        raise


def _mkdir_dir_nofollow(parent_fd: int, name: str) -> int:
    try:
        os.mkdir(name, 0o755, dir_fd=parent_fd)
    except FileExistsError:
        pass
    except OSError as exc:
        if getattr(exc, "errno", None) not in {errno.EEXIST}:
            if getattr(exc, "errno", None) in {errno.ELOOP, errno.EPERM}:
                raise SystemExit(f"refusing symlink directory: {name}") from exc
            raise
    return _open_dir_nofollow(parent_fd, name)


def _walk_dir_parts_nofollow(
    dir_parts: tuple[str, ...], *, create: bool
) -> tuple[list[int], int]:
    """Open ``.`` then each dir component with O_DIRECTORY|O_NOFOLLOW.

    Returns ``(owned_fds, leaf_parent_fd)``. Caller must close every fd in
    ``owned_fds`` (leaf parent is included).
    """
    root_fd = _open_dir_nofollow(None, ".")
    owned = [root_fd]
    current = root_fd
    try:
        for name in dir_parts:
            child = (
                _mkdir_dir_nofollow(current, name)
                if create
                else _open_dir_nofollow(current, name)
            )
            owned.append(child)
            current = child
    except Exception:
        for fd in reversed(owned):
            try:
                os.close(fd)
            except OSError:
                pass
        raise
    return owned, current


def _read_bytes_via_dirfd(relpath: str) -> bytes:
    """Read a regular leaf via held parent dir fds + O_NOFOLLOW (no path read)."""
    parts = Path(relpath).parts
    if not parts or any(p in {"", ".", ".."} for p in parts):
        raise SystemExit(f"refusing path: {relpath!r}")
    *dir_parts, leaf = parts
    owned, current = _walk_dir_parts_nofollow(tuple(dir_parts), create=False)
    try:
        try:
            existing = os.stat(leaf, dir_fd=current, follow_symlinks=False)
        except FileNotFoundError as exc:
            raise SystemExit(f"immutable input missing: {relpath}") from exc
        except OSError as exc:
            if getattr(exc, "errno", None) in {errno.ELOOP, errno.EPERM}:
                raise SystemExit(f"refusing symlink leaf: {leaf}") from exc
            raise
        if stat.S_ISLNK(existing.st_mode):
            raise SystemExit(f"refusing symlink leaf: {leaf}")
        if not stat.S_ISREG(existing.st_mode):
            raise SystemExit(f"refusing non-regular leaf: {leaf}")
        _require_dir_fd_support()
        flags = _cloexec(os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fd = os.open(leaf, flags, dir_fd=current)
        except OSError as exc:
            if getattr(exc, "errno", None) in {errno.ELOOP, errno.EPERM}:
                raise SystemExit(f"refusing symlink leaf: {leaf}") from exc
            raise
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode) or stat.S_ISLNK(opened.st_mode):
                raise SystemExit(f"refusing non-regular leaf: {leaf}")
            chunks: list[bytes] = []
            while True:
                block = os.read(fd, 1024 * 1024)
                if not block:
                    break
                chunks.append(block)
            return b"".join(chunks)
        finally:
            os.close(fd)
    finally:
        for fd in reversed(owned):
            try:
                os.close(fd)
            except OSError:
                pass


def _assert_absent_via_dirfd(relpath: str) -> None:
    """Refuse if leaf exists (including as a symlink) via nofollow dirfd walk.

    Missing parent directories mean the leaf is absent (OK). A symlink as a
    parent component is still refused (fail closed).
    """
    parts = Path(relpath).parts
    if not parts or any(p in {"", ".", ".."} for p in parts):
        raise SystemExit(f"refusing applied path: {relpath!r}")
    *dir_parts, leaf = parts
    root_fd = _open_dir_nofollow(None, ".")
    owned = [root_fd]
    try:
        current = root_fd
        for name in dir_parts:
            try:
                child = _open_dir_nofollow(current, name)
            except FileNotFoundError:
                return
            except OSError as exc:
                if getattr(exc, "errno", None) == errno.ENOENT:
                    return
                raise
            owned.append(child)
            current = child
        try:
            os.stat(leaf, dir_fd=current, follow_symlinks=False)
        except FileNotFoundError:
            return
        except OSError as exc:
            if getattr(exc, "errno", None) in {errno.ELOOP, errno.EPERM}:
                raise SystemExit(f"refusing symlink leaf: {leaf}") from exc
            if getattr(exc, "errno", None) == errno.ENOENT:
                return
            raise
        raise SystemExit(
            "applied output already exists; engine refuses overwrite"
        )
    finally:
        for fd in reversed(owned):
            try:
                os.close(fd)
            except OSError:
                pass


def _atomic_write_json_via_dirfd(relpath: str, payload: dict) -> None:
    text = json.dumps(payload, indent=2, sort_keys=False) + "\\n"
    data = text.encode("utf-8")
    parts = Path(relpath).parts
    if not parts or any(p in {"", ".", ".."} for p in parts):
        raise SystemExit(f"refusing applied path: {relpath!r}")
    *dir_parts, leaf = parts
    owned, current = _walk_dir_parts_nofollow(tuple(dir_parts), create=True)
    try:
        try:
            existing = os.stat(leaf, dir_fd=current, follow_symlinks=False)
        except FileNotFoundError:
            existing = None
        except OSError as exc:
            if getattr(exc, "errno", None) in {errno.ELOOP, errno.EPERM}:
                raise SystemExit(f"refusing symlink leaf: {leaf}") from exc
            raise
        else:
            if stat.S_ISLNK(existing.st_mode):
                raise SystemExit(f"refusing symlink leaf: {leaf}")
            if not stat.S_ISREG(existing.st_mode):
                raise SystemExit(f"refusing non-regular leaf: {leaf}")
        _require_dir_fd_support()
        flags = _cloexec(os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW)
        tmp_name = None
        fd = -1
        try:
            for _ in range(128):
                candidate = f".{leaf}.{os.urandom(8).hex()}.tmp"
                try:
                    fd = os.open(candidate, flags, 0o644, dir_fd=current)
                except FileExistsError:
                    continue
                except OSError as exc:
                    if getattr(exc, "errno", None) in {errno.ELOOP, errno.EPERM}:
                        raise SystemExit(
                            f"refusing symlink temp leaf: {candidate}"
                        ) from exc
                    raise
                tmp_name = candidate
                break
            if tmp_name is None or fd < 0:
                raise SystemExit("could not create exclusive temp leaf via dir_fd")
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
                # retried by the outer cleanup (never double-close; mirrors
                # atomic_write_bytes_via_dir_fd / Astra final-main P3).
                close_fd = fd
                fd = -1
                os.close(close_fd)
            os.replace(tmp_name, leaf, src_dir_fd=current, dst_dir_fd=current)
            tmp_name = None
            os.fsync(current)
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
                    os.unlink(tmp_name, dir_fd=current)
                except OSError:
                    pass
            raise
    finally:
        for owned_fd in reversed(owned):
            try:
                os.close(owned_fd)
            except OSError:
                pass


def main() -> None:
    _require_dir_fd_support()
    _assert_absent_via_dirfd(APPLIED_RELPATH)

    patch = json.loads(_read_bytes_via_dirfd(PATCH_RELPATH).decode("utf-8"))
    if patch.get("schema_kind") != "onlywhen.typed_budget_patch":
        raise SystemExit("patch schema_kind mismatch")
    if patch.get("category_id") != "subscriptions":
        raise SystemExit("patch category_id must be subscriptions")
    if patch.get("currency") != "EUR":
        raise SystemExit("patch currency must be EUR")
    if _money(patch.get("limit_eur_before"), "limit_eur_before") != HANDOFF_LIMIT_BEFORE:
        raise SystemExit("patch limit_eur_before mismatch")
    if _money(patch.get("limit_eur_after"), "limit_eur_after") != HANDOFF_LIMIT_AFTER:
        raise SystemExit("patch limit_eur_after mismatch")
    if (
        _money(patch.get("planned_annual_total_eur_before"), "annual_before")
        != HANDOFF_ANNUAL_BEFORE
    ):
        raise SystemExit("patch planned_annual_total_eur_before mismatch")
    if (
        _money(patch.get("planned_annual_total_eur_after"), "annual_after")
        != HANDOFF_ANNUAL_AFTER
    ):
        raise SystemExit("patch planned_annual_total_eur_after mismatch")

    doc = _load_live_budget_input_dict(_read_bytes_via_dirfd(INPUT_RELPATH))
    if doc.get("currency") != "EUR":
        raise SystemExit("budget currency must be EUR")
    if _money(doc.get("planned_annual_total_eur"), "planned_annual") != HANDOFF_ANNUAL_BEFORE:
        raise SystemExit("budget planned_annual_total_eur before-value mismatch")

    categories = doc.get("categories")
    if not isinstance(categories, list):
        raise SystemExit("budget categories must be a list")
    found = False
    updated_categories = []
    for entry in categories:
        if not isinstance(entry, dict):
            raise SystemExit("budget category entry must be an object")
        item = dict(entry)
        if item.get("id") == "subscriptions":
            if _money(item.get("limit_eur"), "subscriptions.limit_eur") != HANDOFF_LIMIT_BEFORE:
                raise SystemExit("subscriptions.limit_eur before-value mismatch")
            item["limit_eur"] = f"{HANDOFF_LIMIT_AFTER:.2f}"
            found = True
        updated_categories.append(item)
    if not found:
        raise SystemExit("subscriptions category missing")

    doc["categories"] = updated_categories
    doc["planned_annual_total_eur"] = f"{HANDOFF_ANNUAL_AFTER:.2f}"
    _atomic_write_json_via_dirfd(APPLIED_RELPATH, doc)
    print("onlywhen.typed-budget-patch.v1 applied")


if __name__ == "__main__":
    main()
'''


class OnlyWhenApproveError(RunSpecimenError):
    """OnlyWhen approve-binding input or gate failed (fail closed)."""


@dataclass(frozen=True)
class BudgetApproveBinding:
    """Contract + exact TTY approve command for one proposal revision.

    Displaying this object or its command does **not** settle approval and does
    **not** mark Activity verified. Sealed ``operation``, ``target_*``, and
    ``canonical_arguments_sha256`` bind run/resume to the approved proposal
    (money / target / operation) without storing raw amounts in errors.
    """

    schema_version: int
    proposal_id: str
    proposal_revision: int
    contract_relpath: str
    contract_hash: str
    tty_approve_command: str
    approval_method: str
    human_steps: tuple[str, ...]
    expires_at_unix: int
    executor_identity: str
    live_budget_relpath: str
    live_input_sha256: str
    authorization_reference: AuthorizationReference
    contract_version: int
    operation: str
    target_path: str
    target_sha256: str
    canonical_arguments_sha256: str
    proposal_seal_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": SCHEMA_KIND_APPROVE_BINDING,
            "schema_version": self.schema_version,
            "proposal_id": self.proposal_id,
            "proposal_revision": self.proposal_revision,
            "contract_relpath": self.contract_relpath,
            "contract_hash": self.contract_hash,
            "tty_approve_command": self.tty_approve_command,
            "approval_method": self.approval_method,
            "human_steps": list(self.human_steps),
            "expires_at_unix": self.expires_at_unix,
            "executor_identity": self.executor_identity,
            "live_budget_relpath": self.live_budget_relpath,
            "live_input_sha256": self.live_input_sha256,
            "authorization_reference": self.authorization_reference.to_dict(),
            "contract_version": self.contract_version,
            "operation": self.operation,
            "target_path": self.target_path,
            "target_sha256": self.target_sha256,
            "canonical_arguments_sha256": self.canonical_arguments_sha256,
            "proposal_seal_sha256": self.proposal_seal_sha256,
            # Explicit non-claims for UX / threat-model honesty.
            "settles_approval": False,
            "marks_activity_verified": False,
            "agents_must_not_type_approve": True,
            "prepare_mutates_live_budget": False,
        }


@dataclass(frozen=True)
class AuthorizedRunResult:
    """Result of post-approval preflight → run → postflight → promote."""

    schema_version: int
    proposal_id: str
    contract_hash: str
    live_budget_relpath: str
    matches_expected_after: bool
    preflight_ok: bool
    run_ok: bool
    promoted: bool
    contract_version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "proposal_id": self.proposal_id,
            "contract_hash": self.contract_hash,
            "live_budget_relpath": self.live_budget_relpath,
            "matches_expected_after": self.matches_expected_after,
            "preflight_ok": self.preflight_ok,
            "run_ok": self.run_ok,
            "promoted": self.promoted,
            "contract_version": self.contract_version,
            "marks_activity_verified": False,
        }


__all__ = [
    "APPROVAL_METHOD_LOCAL_TTY",
    "AuthorizedRunResult",
    "BudgetApproveBinding",
    "CONFIRM_PHRASE",
    "CURRENT_APPROVE_BIND_SCHEMA_VERSION",
    "DEFAULT_APPLIED_DIGEST_RELPATH",
    "DEFAULT_APPLIED_OUTPUT_RELPATH",
    "DEFAULT_BINDING_DIR_RELPATH",
    "DEFAULT_CAMPAIGN_ID",
    "DEFAULT_CONTRACT_RELPATH",
    "DEFAULT_EXECUTOR_RELPATH",
    "DEFAULT_LIVE_BUDGET_RELPATH",
    "DEFAULT_LIVE_INPUT_RELPATH",
    "DEFAULT_PATCH_RELPATH",
    "DEFAULT_PROPOSAL_SEAL_RELPATH",
    "DEFAULT_RUN_ID",
    "EXECUTOR_IDENTITY",
    "HUMAN_APPROVE_STEPS",
    "LOOKUP_BINDING_IDENTITY_REFUSED",
    "LOOKUP_PATH_IO_REFUSED",
    "OnlyWhenApproveError",
    "PLANTED_OR_EDITED_APPROVAL",
    "PROMOTE_COMPLETED_EVENT",
    "PROMOTE_RECEIPT_FILENAME",
    "PROMOTE_STARTED_EVENT",
    "PROMOTE_TRAIL_ORDERING_REFUSED",
    "SCHEMA_KIND_APPROVE_BINDING",
    "SCHEMA_KIND_PROMOTE_RECEIPT",
    "SCHEMA_KIND_PROPOSAL_SEAL",
    "format_tty_approve_command",
    "lookup_promote_events_for_binding",
    "prepare_budget_approve_binding",
    "promote_authorized_budget_patch",
    "proposal_seal_document",
    "proposal_seal_sha256",
    "run_budget_patch_after_approval",
]


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _wall_clock_unix() -> int:
    """Current wall-clock unix seconds (tests may monkeypatch)."""
    return int(time.time())


def _lease_now_unix(entry_now_unix: int) -> int:
    """Clock for under-lease approval TTL checks (Astra final-main P2).

    Production re-reads the wall clock so a stale entry-time value cannot
    outrun approval expiry under the lease. Tests may monkeypatch this to
    return ``entry_now_unix`` (synthetic campaign clock).
    """
    del entry_now_unix
    return _require_unix_clock(_wall_clock_unix())


def _require_unix_clock(value: Any, label: str = "now_unix") -> int:
    # Exact int only — ``isinstance(..., int)`` admits IntEnum / bool subclasses.
    if type(value) is not int:
        raise OnlyWhenApproveError(f"{label} must be a JSON integer")
    if value < 0:
        raise OnlyWhenApproveError(f"{label} must be >= 0")
    return value


def _assert_pinned_relpath(relpath: str, expected: str, *, label: str) -> str:
    cleaned = validate_onlywhen_relpath(relpath)
    if cleaned != expected:
        raise OnlyWhenApproveError(
            f"{label} is pinned to {expected!r}; caller-chosen paths refused"
        )
    return cleaned


def _assert_prepare_write_relpath_allowed(relpath: str) -> None:
    """Refuse prepare writes except to the pinned binding/input/executor paths."""
    if relpath not in _PINNED_PREPARE_WRITE_RELPATHS:
        raise OnlyWhenApproveError(
            f"disk writer destination {relpath!r} is not a pinned prepare path"
        )
    if relpath in _PROTECTED_READ_ONLY_RELPATHS:
        raise OnlyWhenApproveError(
            f"refusing to write protected read-only fixture path {relpath!r}"
        )
    if relpath == DEFAULT_LIVE_BUDGET_RELPATH:
        raise OnlyWhenApproveError(
            "prepare must not write the live budget target"
        )


def _assert_prepare_write_destination_safe(workspace: Path, relpath: str) -> Path:
    """Refuse prepare-time writes that alias protected before/after fixtures."""
    _assert_prepare_write_relpath_allowed(relpath)
    dest = workspace / relpath
    path_failure: Optional[OnlyWhenApproveError] = None
    try:
        assert_proposal_target_path_safe(workspace, relpath, must_exist=False)
    except OnlyWhenSnapshotError:
        path_failure = OnlyWhenApproveError(
            "prepare path safety refused (live unchanged)"
        )
    if path_failure is not None:
        raise path_failure

    resolved = dest.resolve()
    for protected in _PROTECTED_READ_ONLY_RELPATHS:
        protected_path = workspace / protected
        if not protected_path.exists():
            continue
        try:
            if resolved.samefile(protected_path):
                raise OnlyWhenApproveError(
                    "prepare write destination aliases a protected fixture "
                    "(live unchanged)"
                )
        except OSError:
            continue
    return resolved


def _atomic_write_pinned_bytes(workspace: Path, relpath: str, data: bytes) -> Path:
    """Atomically write a pinned prepare leaf via held parent dir fd.

    Mirrors OW-M1-06 rehearsal writes: ``_held_dir_walk`` (create parents)
    + ``atomic_write_bytes_via_dir_fd`` so a parent-component symlink swap
    cannot redirect the write outside the workspace.

    Full destination-safe alias checks (not only the relpath allowlist) run
    **before** any leaf byte is written — after parent dirs are held/created —
    and again after the write (TOCTOU).
    """
    _assert_prepare_write_relpath_allowed(relpath)
    parts = PurePosixPath(relpath).parts
    *dir_parts, leaf = parts
    write_failure: Optional[OnlyWhenApproveError] = None
    try:
        with _snaps._held_dir_walk(
            workspace, dir_parts, create=True, label=relpath
        ) as (parent_fd, _parent_path):
            # Parents exist under the held walk; refuse unsafe destinations
            # before atomic_write_bytes_via_dir_fd mutates any leaf.
            _assert_prepare_write_destination_safe(workspace, relpath)
            try:
                atomic_write_bytes_via_dir_fd(parent_fd, leaf, data)
            except (PathEscapeError, OSError):
                write_failure = OnlyWhenApproveError(
                    "pinned prepare write refused (live unchanged)"
                )
    except OnlyWhenSnapshotError:
        write_failure = OnlyWhenApproveError(
            "pinned prepare write path refused (live unchanged)"
        )
    if write_failure is not None:
        raise write_failure
    # Re-check after write (TOCTOU: refuse if dest now aliases a protected file).
    return _assert_prepare_write_destination_safe(workspace, relpath)


def _atomic_write_pinned_json(
    workspace: Path, relpath: str, payload: Mapping[str, Any]
) -> Path:
    text = json.dumps(dict(payload), indent=2, sort_keys=False) + "\n"
    return _atomic_write_pinned_bytes(workspace, relpath, text.encode("utf-8"))


def format_tty_approve_command(
    *,
    workspace: Union[Path, str],
    contract_relpath: str = DEFAULT_CONTRACT_RELPATH,
) -> str:
    """Return the exact Terminal command for Community TTY approve.

    Display only — does not settle approval. Agents must not run this in a way
    that types or pipes ``APPROVE``.
    """
    _assert_pinned_relpath(
        contract_relpath, DEFAULT_CONTRACT_RELPATH, label="contract_relpath"
    )
    ws = resolve_workspace(workspace)
    contract_abs = (ws / DEFAULT_CONTRACT_RELPATH).resolve()
    escape_failure: Optional[OnlyWhenApproveError] = None
    try:
        contract_abs.relative_to(ws)
    except ValueError:
        escape_failure = OnlyWhenApproveError("contract path escapes workspace")
    if escape_failure is not None:
        raise escape_failure
    return (
        "runspecimen approve"
        f" --workspace {shlex.quote(str(ws))}"
        f" --contract {shlex.quote(str(contract_abs))}"
    )


def _capture_live_input_copy(
    workspace: Path,
    live_bytes: bytes,
    *,
    byte_limit: int,
) -> None:
    """Copy ``live_bytes`` into the pinned input path (never move/unlink live).

    Idempotent: an existing capture with identical bytes is accepted. An
    existing capture whose bytes differ is refused (never overwritten).
    """
    input_rel = DEFAULT_LIVE_INPUT_RELPATH
    input_path = workspace / input_rel
    if input_path.is_symlink():
        raise OnlyWhenApproveError(
            f"{input_rel!r} must not be a symlink"
        )
    if input_path.exists():
        capture_read_failure: Optional[OnlyWhenApproveError] = None
        try:
            existing = read_workspace_relpath_bytes(
                workspace, input_rel, byte_limit=byte_limit
            )
        except (OnlyWhenSnapshotError, OSError):
            capture_read_failure = OnlyWhenApproveError(
                "live-budget input capture path refused (live unchanged)"
            )
        if capture_read_failure is not None:
            raise capture_read_failure
        if existing != live_bytes:
            raise OnlyWhenApproveError(
                "live-budget input capture already exists with different bytes; "
                "refusing overwrite (rebind with a fresh capture path / review)"
            )
        return
    _atomic_write_pinned_bytes(workspace, input_rel, live_bytes)


def _build_contract_document(
    *,
    python_executable: str,
    ttl_sec: int,
) -> dict[str, Any]:
    return {
        "version": CURRENT_CONTRACT_VERSION,
        "campaign_id": DEFAULT_CAMPAIGN_ID,
        "run_id": DEFAULT_RUN_ID,
        "argv": [python_executable, DEFAULT_EXECUTOR_RELPATH],
        "cwd": ".",
        "source": {
            "roots": [DEFAULT_BINDING_DIR_RELPATH],
            "excludes": ["*.pyc", "__pycache__"],
        },
        "outputs": {"required": [DEFAULT_APPLIED_OUTPUT_RELPATH]},
        "caps": {
            "wall_timeout_sec": 30,
            "stdout_max_bytes": 65536,
            "stderr_max_bytes": 65536,
        },
        "approval": {"ttl_sec": ttl_sec},
        "predecessor": None,
        "postflight": {
            "exit_code": 0,
            "require_outputs": True,
            "output_sha256": {},
            "json_equals": [
                {
                    "path": DEFAULT_APPLIED_OUTPUT_RELPATH,
                    "field": "planned_annual_total_eur",
                    "equals": "1205.00",
                },
                {
                    "path": DEFAULT_APPLIED_OUTPUT_RELPATH,
                    "field": "currency",
                    "equals": "EUR",
                },
            ],
            "source_unchanged": True,
        },
    }


def _dirfd_unlink_temp_if_present(parent_fd: int, leaf_name: str) -> None:
    """Remove a leftover promote temp leaf via dirfd (never path-based unlink)."""
    inspect_failure: Optional[OnlyWhenApproveError] = None
    try:
        info = os.stat(leaf_name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError:
        inspect_failure = OnlyWhenApproveError(
            "cannot inspect promote temp leaf; refuse promote (live unchanged)"
        )
    if inspect_failure is not None:
        raise inspect_failure
    if stat.S_ISLNK(info.st_mode):
        raise OnlyWhenApproveError(
            "refusing symlink promote temp leaf; refuse promote (live unchanged)"
        )
    if not stat.S_ISREG(info.st_mode):
        raise OnlyWhenApproveError(
            "refusing non-regular promote temp leaf; refuse promote (live unchanged)"
        )
    cleanup_failure: Optional[OnlyWhenApproveError] = None
    try:
        _snaps._unlink_verified_via_dirfd(
            parent_fd,
            leaf_name,
            info.st_dev,
            info.st_ino,
            label=leaf_name,
        )
    except OnlyWhenSnapshotError:
        cleanup_failure = OnlyWhenApproveError(
            "promote temp cleanup refused (live unchanged)"
        )
    if cleanup_failure is not None:
        raise cleanup_failure


def _write_all_fsync(fd: int, data: bytes) -> None:
    """Write every byte (loop on partial writes) and fsync the file."""
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OnlyWhenApproveError("promote write made no progress")
        view = view[written:]
    os.fsync(fd)


def _read_leaf_bytes_dirfd(
    workspace: Path,
    dir_parts: tuple[str, ...],
    leaf_name: str,
    *,
    byte_limit: int,
    label: str,
) -> bytes:
    """Read a regular leaf via dirfd ``O_NOFOLLOW`` + fstat (caller holds lease)."""
    path_label = workspace.joinpath(*dir_parts, leaf_name)
    read_failure: Optional[OnlyWhenApproveError] = None
    result: Optional[bytes] = None
    try:
        with _snaps._held_dir_walk(
            workspace, dir_parts, create=False, label=label
        ) as (parent_fd, _parent_path):
            fd = _snaps._open_leaf_readonly(
                parent_fd, leaf_name, path_label=path_label
            )
            try:
                _snaps._assert_regular_fd_safe(
                    fd, path_label, allow_hardlink=False
                )
                result = _snaps._read_fd_bounded(
                    fd, byte_limit=byte_limit, path_label=path_label
                )
            finally:
                _snaps._close_quiet(fd)
    except OnlyWhenSnapshotError:
        read_failure = OnlyWhenApproveError(
            "applied output unreadable; refuse promote (live unchanged)"
        )
    if read_failure is not None:
        raise read_failure
    if result is None:
        raise OnlyWhenApproveError(
            "applied output unreadable; refuse promote (live unchanged)"
        )
    return result


def _budget_document_from_utf8_bytes(raw: bytes) -> BudgetDocument:
    """Parse budget UTF-8 bytes via ``_loads_budget_json`` (fail closed).

    Uses the shared budget JSON loader so digit-limit, signed-zero, and
    duplicate-key refusals apply on approve prepare/promote/applied paths —
    never bare ``json.loads``.
    """
    text = raw.decode("utf-8")
    try:
        payload = _loads_budget_json(text)
    except json.JSONDecodeError as exc:
        raise OnlyWhenBudgetError("budget JSON parse failed") from exc
    except OnlyWhenBudgetError:
        raise
    except ValueError as exc:
        # Defense: runtime int-digit conversion may still raise ValueError.
        raise OnlyWhenBudgetError("budget JSON parse failed") from exc
    if not isinstance(payload, dict):
        raise OnlyWhenBudgetError("budget document must be a JSON object")
    return parse_budget_document(payload)


def _validate_applied_bytes(
    applied_bytes: bytes,
    *,
    workspace: Path,
    binding: BudgetApproveBinding,
    byte_limit: int,
) -> None:
    """Validate applied payload before any live replace (fail closed)."""
    applied_parse_failure: Optional[OnlyWhenApproveError] = None
    try:
        applied_doc = _budget_document_from_utf8_bytes(applied_bytes)
        after_doc = load_budget_document_nofollow(
            workspace, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
        )
    except (
        OnlyWhenBudgetError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        ValueError,
    ):
        # Amount-free: budget errors may echo Decimal money; never re-wrap
        # ``str(exc)`` / ``from exc`` into OnlyWhenApproveError.
        applied_parse_failure = OnlyWhenApproveError(
            "applied output failed validation; refuse promote (live unchanged)"
        )
        applied_doc = None  # type: ignore[assignment]
        after_doc = None  # type: ignore[assignment]
    if applied_parse_failure is not None:
        raise applied_parse_failure
    if not budget_documents_financially_equal(applied_doc, after_doc):
        raise OnlyWhenApproveError(
            "applied output does not financially match expected after-state; "
            "refuse promote (live unchanged)"
        )
    # Bind to authorized before digest: applied must be the handoff patch of that before.
    input_parse_failure: Optional[OnlyWhenApproveError] = None
    try:
        input_doc = load_budget_document_nofollow(
            workspace, DEFAULT_LIVE_INPUT_RELPATH, byte_limit=byte_limit
        )
    except OnlyWhenBudgetError:
        input_parse_failure = OnlyWhenApproveError(
            "live-budget input unreadable; refuse promote (live unchanged)"
        )
        input_doc = None  # type: ignore[assignment]
    if input_parse_failure is not None:
        raise input_parse_failure
    patched = apply_typed_budget_patch(
        input_doc, handoff_subscriptions_limit_patch()
    )
    if not budget_documents_financially_equal(applied_doc, patched):
        raise OnlyWhenApproveError(
            "applied output is not the handoff patch of the authorized before "
            "capture; refuse promote (live unchanged)"
        )
    if binding.live_input_sha256.lower() != _sha256_hex(
        read_workspace_relpath_bytes(
            workspace, DEFAULT_LIVE_INPUT_RELPATH, byte_limit=byte_limit
        )
    ):
        raise OnlyWhenApproveError(
            "authorized before capture digest mismatch; refuse promote"
        )


def _require_certified_promote_digest(state_dir: Path, digest: str) -> None:
    """Refuse to promote bytes that postflight did not certify.

    The engine rejects a promote trail whose ``after_digest`` differs from the
    certificate, so an uncertified promote could never verify. Checking here
    refuses while the live budget is still untouched (Astra run22 P2-1).
    """
    certified = ""
    try:
        certified = certified_promoted_output_digest(load_certificate(state_dir))
    except (
        CertificateError,
        PathEscapeError,
        OSError,
        OverflowError,
        RecursionError,
        TypeError,
        ValueError,
    ):
        # Missing or malformed certificate: nothing vouches for these bytes.
        certified = ""
    if not certified or digest.lower() != certified:
        raise OnlyWhenApproveError(
            "promoted bytes do not match the certified applied output digest; "
            "refuse promote"
        )


def _require_engine_verified_receipt(
    workspace: Path,
    contract: Contract,
    *,
    require_trailing_promote: bool,
) -> None:
    """Require full engine certificate verification before promote (fail closed).

    Digest equality against ``load_certificate`` alone is not enough — Activity's
    stronger path calls ``verify_run_receipt`` with live provenance. Promote
    must do the same before touching live bytes (Astra final-main P2).
    """
    verify_failure: Optional[OnlyWhenApproveError] = None
    result: Any = None
    try:
        result = verify_run_receipt(
            workspace=workspace,
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
            contract=contract,
            require_live_provenance=True,
            require_trailing_promote=require_trailing_promote,
        )
    except (
        CertificateError,
        ContractError,
        PathEscapeError,
        OSError,
        OverflowError,
        RecursionError,
        TypeError,
        ValueError,
        AttributeError,
        KeyError,
        RunSpecimenError,
    ):
        verify_failure = OnlyWhenApproveError(
            "certificate engine verification refused; refuse promote"
        )
    if verify_failure is not None:
        raise verify_failure
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise OnlyWhenApproveError(
            "certificate engine verification refused; refuse promote"
        )


def _applied_bind_payload(
    applied_bytes: bytes,
    binding: BudgetApproveBinding,
    *,
    verified_seal_bytes_sha256: str,
) -> dict[str, Any]:
    """Canonical bind record: applied digest + proposal/contract/before digests.

    ``proposal_seal_sha256`` is the digest of the seal *file bytes* verified
    for this authorization (not a caller-supplied binding claim alone).
    """
    return {
        "schema_kind": "onlywhen.budget_applied_bind",
        "schema_version": 1,
        "applied_sha256": _sha256_hex(applied_bytes),
        "contract_hash": binding.contract_hash.lower(),
        "proposal_id": binding.proposal_id,
        "proposal_revision": binding.proposal_revision,
        "live_input_sha256": binding.live_input_sha256.lower(),
        "proposal_seal_sha256": verified_seal_bytes_sha256.lower(),
    }


def _existing_applied_bind_matches(
    applied_parent_fd: int,
    expected: Mapping[str, Any],
    *,
    digest_label: Path,
) -> bool:
    """Verify an existing applied-digest bind; False when none exists yet.

    Read-only. Raises when a bind exists but is unreadable, malformed, or
    records different bytes or a different authorization.
    """
    inspect_failure: Optional[OnlyWhenApproveError] = None
    try:
        existing_info = os.stat(
            _APPLIED_DIGEST_LEAF, dir_fd=applied_parent_fd, follow_symlinks=False
        )
    except FileNotFoundError:
        existing_info = None
    except OSError:
        inspect_failure = OnlyWhenApproveError(
            "cannot inspect applied digest bind; refuse promote (live unchanged)"
        )
    if inspect_failure is not None:
        raise inspect_failure

    if existing_info is not None:
        if stat.S_ISLNK(existing_info.st_mode) or not stat.S_ISREG(
            existing_info.st_mode
        ):
            raise OnlyWhenApproveError(
                "applied digest bind is not a regular file; refuse promote"
            )
        fd = _snaps._open_leaf_readonly(
            applied_parent_fd, _APPLIED_DIGEST_LEAF, path_label=digest_label
        )
        try:
            _snaps._assert_regular_fd_safe(
                fd, digest_label, allow_hardlink=False
            )
            raw = _snaps._read_fd_bounded(
                fd, byte_limit=4096, path_label=digest_label
            )
        finally:
            _snaps._close_quiet(fd)
        bind_parse_failure: Optional[OnlyWhenApproveError] = None
        try:
            bound = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            bind_parse_failure = OnlyWhenApproveError(
                "applied digest bind is not valid JSON; refuse promote "
                "(live unchanged)"
            )
            bound = None
        if bind_parse_failure is not None:
            raise bind_parse_failure
        if not isinstance(bound, dict):
            raise OnlyWhenApproveError(
                "applied digest bind must be a JSON object; refuse promote"
            )
        for key, value in expected.items():
            if bound.get(key) != value:
                raise OnlyWhenApproveError(
                    "applied output bytes do not match the bound digest / "
                    "proposal/contract/before binding; refuse promote "
                    "(live unchanged)"
                )
        return True
    return False


def _bind_or_verify_applied_digest(
    applied_parent_fd: int,
    applied_bytes: bytes,
    *,
    workspace: Path,
    binding: BudgetApproveBinding,
    verified_seal_bytes_sha256: str,
) -> str:
    """Bind applied digest under the applied dirfd, or verify an existing bind."""
    expected = _applied_bind_payload(
        applied_bytes,
        binding,
        verified_seal_bytes_sha256=verified_seal_bytes_sha256,
    )
    digest = expected["applied_sha256"]
    digest_label = workspace.joinpath(*_APPLIED_DIR_PARTS, _APPLIED_DIGEST_LEAF)
    if _existing_applied_bind_matches(
        applied_parent_fd, expected, digest_label=digest_label
    ):
        return digest

    payload = (json.dumps(expected, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    bind_create_failure: Optional[OnlyWhenApproveError] = None
    try:
        fd = _snaps._create_leaf_exclusive(
            applied_parent_fd, _APPLIED_DIGEST_LEAF, path_label=digest_label
        )
    except OnlyWhenSnapshotError:
        bind_create_failure = OnlyWhenApproveError(
            "cannot bind applied digest; refuse promote (live unchanged)"
        )
        fd = None  # type: ignore[assignment]
    if bind_create_failure is not None:
        raise bind_create_failure
    try:
        _write_all_fsync(fd, payload)
    finally:
        _snaps._close_quiet(fd)
    return digest


def _assert_applied_output_promotable(
    workspace: Path,
    binding: BudgetApproveBinding,
    *,
    verified_seal_bytes_sha256: str,
    byte_limit: int,
) -> str:
    """Refuse when promote would refuse the applied output; return its digest.

    Runs promote's own validation and digest-bind checks without writing the
    bind, so Activity cannot call a run resumable that promote rejects
    (Astra run22 P2-8).
    """
    applied_bytes = _read_leaf_bytes_dirfd(
        workspace,
        _APPLIED_DIR_PARTS,
        _APPLIED_OUTPUT_LEAF,
        byte_limit=byte_limit,
        label="applied-output",
    )
    _validate_applied_bytes(
        applied_bytes, workspace=workspace, binding=binding, byte_limit=byte_limit
    )
    expected = _applied_bind_payload(
        applied_bytes,
        binding,
        verified_seal_bytes_sha256=verified_seal_bytes_sha256,
    )
    with _snaps._held_dir_walk(
        workspace,
        _APPLIED_DIR_PARTS,
        create=False,
        label="onlywhen-check-applied-digest",
    ) as (applied_fd, applied_path):
        _existing_applied_bind_matches(
            applied_fd, expected, digest_label=applied_path / _APPLIED_DIGEST_LEAF
        )
    return str(expected["applied_sha256"])


def _promote_receipt_path(state_dir: Path) -> Path:
    return state_dir / PROMOTE_RECEIPT_FILENAME


def _promote_auth_body(
    *,
    binding: BudgetApproveBinding,
    contract: Contract,
    approval_event_hash: str,
    before_digest: str,
    after_digest: str,
    verified_seal_bytes_sha256: str,
) -> dict[str, Any]:
    """Fields that bind a promote event to one authorization.

    ``proposal_seal_sha256`` is the digest of seal file bytes verified under
    the promote lease (audit identity), not a forgeable binding claim alone.
    """
    return {
        "campaign_id": contract.campaign_id,
        "run_id": contract.run_id,
        "approval_event_hash": approval_event_hash,
        "proposal_id": binding.proposal_id,
        "proposal_revision": binding.proposal_revision,
        "contract_hash": binding.contract_hash.lower(),
        "proposal_seal_sha256": verified_seal_bytes_sha256.lower(),
        "before_digest": before_digest.lower(),
        "after_digest": after_digest.lower(),
    }


def _promote_body_matches_auth(
    body: Mapping[str, Any],
    *,
    binding: BudgetApproveBinding,
    contract: Contract,
    approval_event_hash: str,
    verified_seal_bytes_sha256: str,
    require_seal_bytes: bool = True,
) -> bool:
    """True when promote event body binds to this authorization (exact types).

    Disk JSON values must match expected types exactly before equality —
    bare ``==`` would admit ``1.0`` / ``True`` for int fields and coerce
    non-str digests via ``str(...)``.

    When ``require_seal_bytes`` is False, ``proposal_seal_sha256`` may differ
    (seal file byte drift after promote). Callers that relax the seal check
    must reconcile and must never mint verified from a drifted trail.
    """
    # Binding fields themselves must be exact types so a forged float/bool
    # revision cannot soft-match an int event field via ``1.0 == 1``.
    if (
        type(binding.proposal_id) is not str
        or type(binding.proposal_revision) is not int
        or type(binding.contract_hash) is not str
        or type(verified_seal_bytes_sha256) is not str
        or type(approval_event_hash) is not str
    ):
        return False
    if not (
        _exact_str_eq(body.get("campaign_id"), contract.campaign_id)
        and _exact_str_eq(body.get("run_id"), contract.run_id)
        and _exact_str_eq(body.get("approval_event_hash"), approval_event_hash)
        and _exact_str_eq(body.get("proposal_id"), binding.proposal_id)
        and _exact_int_eq(body.get("proposal_revision"), binding.proposal_revision)
        and _exact_str_eq(
            body.get("contract_hash"),
            binding.contract_hash,
            casefold=True,
        )
    ):
        return False
    if not require_seal_bytes:
        return True
    return _exact_str_eq(
        body.get("proposal_seal_sha256"),
        verified_seal_bytes_sha256,
        casefold=True,
    )



def _verified_event_log(state_dir: Path) -> EventLog:
    log = EventLog.for_state_dir(state_dir)
    if log.path.exists():
        ok, _msg = log.verify_chain()
        if not ok:
            # Path/amount-free: never echo chain diagnostic text.
            raise OnlyWhenApproveError(
                "event log chain invalid; refuse promote lookup"
            )
    return log


_LEGACY_PROMOTE_IDENTITY_KEYS: tuple[str, ...] = (
    "approval_event_hash",
    "proposal_id",
    "proposal_revision",
    "contract_hash",
    "campaign_id",
)


def _legacy_promote_body_has_bind_identity(body: Mapping[str, Any]) -> bool:
    """True when a legacy promote body carries approval/bind identity fields."""
    return any(body.get(key) not in (None, "") for key in _LEGACY_PROMOTE_IDENTITY_KEYS)


def _scan_promote_events_for_auth(
    log: EventLog,
    *,
    binding: BudgetApproveBinding,
    contract: Contract,
    approval_event_hash: str,
    verified_seal_bytes_sha256: str,
    require_seal_bytes: bool,
) -> Tuple[Optional[Any], Optional[Any]]:
    """Scan one event log for a well-formed promote trail matching auth."""
    started = None
    completed = None
    for rec in log.read_all():
        if rec.type == PROMOTE_LEGACY_EVENT:
            body = rec.body if isinstance(rec.body, dict) else {}
            if _legacy_promote_body_has_bind_identity(body):
                if _promote_body_matches_auth(
                    body,
                    binding=binding,
                    contract=contract,
                    approval_event_hash=approval_event_hash,
                    verified_seal_bytes_sha256=verified_seal_bytes_sha256,
                    require_seal_bytes=require_seal_bytes,
                ):
                    # Legacy single-shot event counts as both started and completed.
                    return rec, rec
            elif body.get("run_id") == contract.run_id:
                # Residual: run_id-only legacy bodies have no bind identity to check.
                return rec, rec
            continue
        if not isinstance(rec.body, dict):
            continue
        if not _promote_body_matches_auth(
            rec.body,
            binding=binding,
            contract=contract,
            approval_event_hash=approval_event_hash,
            verified_seal_bytes_sha256=verified_seal_bytes_sha256,
            require_seal_bytes=require_seal_bytes,
        ):
            continue
        if rec.type == PROMOTE_STARTED_EVENT:
            if started is not None or completed is not None:
                # Duplicate started, or started after a completed (reorder).
                raise OnlyWhenApproveError(PROMOTE_TRAIL_ORDERING_REFUSED)
            started = rec
        elif rec.type == PROMOTE_COMPLETED_EVENT:
            if started is None or completed is not None:
                # Completed without started, duplicate completed, or reorder.
                raise OnlyWhenApproveError(PROMOTE_TRAIL_ORDERING_REFUSED)
            if not _exact_str_eq(
                getattr(rec, "prev_hash", None),
                str(getattr(started, "event_hash", "") or ""),
            ):
                raise OnlyWhenApproveError(PROMOTE_TRAIL_ORDERING_REFUSED)
            completed = rec
    return started, completed


def _find_promote_events_for_auth(
    state_dir: Path,
    *,
    binding: BudgetApproveBinding,
    contract: Contract,
    approval_event_hash: str,
    verified_seal_bytes_sha256: str,
    allow_seal_bytes_relax: bool = False,
) -> Tuple[Optional[Any], Optional[Any]]:
    """Return (promote_started, promote_completed) for this authorization.

    Accepts only a well-formed trail: at most one matching ``promote_started``
    then at most one matching ``promote_completed`` (completed must hash-chain
    to started). Duplicates, reversed order, or completed-without-started are
    refused (``OnlyWhenApproveError``) so callers cannot treat a malformed
    trail as clean execution (OW-M1-08 / Astra P2).

    Legacy ``onlywhen_budget_promoted`` events that already carry approval/bind
    identity fields must match those fields. Bodies that only record ``run_id``
    (pre-identity schema) still match on ``run_id`` alone — a documented residual
    that cannot be tightened further without rewriting historical event bodies.

    Strict seal-file bytes matching is the default. When
    ``allow_seal_bytes_relax`` is True (Activity derive/verify only), a second
    scan without the seal-bytes pin surfaces trails after post-promote seal
    file drift so Activity can reconcile — never mint verified, and never use
    a relaxed match to complete promotion recovery (Astra run20 P2).
    """
    log = _verified_event_log(state_dir)
    if not log.path.exists():
        return None, None
    started, completed = _scan_promote_events_for_auth(
        log,
        binding=binding,
        contract=contract,
        approval_event_hash=approval_event_hash,
        verified_seal_bytes_sha256=verified_seal_bytes_sha256,
        require_seal_bytes=True,
    )
    if started is not None or completed is not None:
        return started, completed
    if not allow_seal_bytes_relax:
        return None, None
    # Activity-only: seal byte drift (e.g. trailing newline) must still surface
    # the auth-bound trail for reconciliation — never for promote completion.
    return _scan_promote_events_for_auth(
        log,
        binding=binding,
        contract=contract,
        approval_event_hash=approval_event_hash,
        verified_seal_bytes_sha256=verified_seal_bytes_sha256,
        require_seal_bytes=False,
    )


def _promote_events_from_seal_and_log(
    workspace: Path,
    binding: BudgetApproveBinding,
    contract: Contract,
    *,
    allow_seal_bytes_relax: bool = False,
) -> Tuple[Optional[Any], Optional[Any]]:
    """Read seal + event log promote trail (no approval TTL gate).

    Used by public lookup (after TTL pin) and by OW-M1-08 derive so expired
    approval cannot hide a completed or incomplete promote trail.

    Strict by default. A caller that passes ``allow_seal_bytes_relax=True``
    asks for trails whose recorded seal digest does not match the seal file,
    and must treat every trail it gets back as needing reconciliation.
    """
    _seal_raw, seal_doc, verified_seal_bytes_sha256 = (
        _read_approval_bound_proposal_seal(workspace)
    )
    disk_digest_raw = seal_doc.get("proposal_seal_sha256")
    if type(disk_digest_raw) is not str:
        raise OnlyWhenApproveError(
            "approval-bound proposal seal proposal_seal_sha256 type mismatch"
        )
    if not disk_digest_raw:
        raise OnlyWhenApproveError(
            "approval-bound proposal seal missing proposal_seal_sha256"
        )
    if type(binding.proposal_seal_sha256) is not str or not _exact_str_eq(
        binding.proposal_seal_sha256,
        disk_digest_raw,
        casefold=True,
    ):
        raise OnlyWhenApproveError(
            "binding proposal seal does not match approval-bound seal; "
            "refuse forged binding"
        )
    state_dir = run_state_dir(workspace, contract.campaign_id, contract.run_id)
    approval_rec = latest_approval_event(state_dir)
    if approval_rec is None:
        raise OnlyWhenApproveError(PLANTED_OR_EDITED_APPROVAL)
    approval_event_hash = getattr(approval_rec, "event_hash", None)
    if type(approval_event_hash) is not str or not approval_event_hash:
        raise OnlyWhenApproveError(PLANTED_OR_EDITED_APPROVAL)
    return _find_promote_events_for_auth(
        state_dir,
        binding=binding,
        contract=contract,
        approval_event_hash=approval_event_hash,
        verified_seal_bytes_sha256=verified_seal_bytes_sha256,
        allow_seal_bytes_relax=allow_seal_bytes_relax,
    )


def _require_exact_binding_identity_for_lookup(binding: BudgetApproveBinding) -> None:
    """Refuse forged binding identity types at public lookup entry.

    ``_promote_body_matches_auth`` returning False for a float/bool revision
    would soft-admit an empty trail ``(None, None)`` while the real promote
    events remain on disk. Exact-type gate fails closed with a fixed message.
    """
    # Identity fields compared into promote bodies / seal. live_input_sha256 is
    # Activity-side (before_digest); non-str there reconciles after promote
    # rather than refusing lookup.
    if (
        type(binding.proposal_id) is not str
        or type(binding.proposal_revision) is not int
        or type(binding.proposal_seal_sha256) is not str
        or type(binding.contract_hash) is not str
    ):
        raise OnlyWhenApproveError(LOOKUP_BINDING_IDENTITY_REFUSED)


def lookup_promote_events_for_binding(
    workspace: Union[Path, str],
    binding: BudgetApproveBinding,
    *,
    now_unix: int,
) -> Tuple[Optional[Any], Optional[Any]]:
    """Public read of chained promote_started / promote_completed for a binding.

    Does not mutate disk. Requires a still-valid local-TTY approval (TTL /
    chain / prepare-recorded ``confirm_channel``). Used by OW-M1-08 Outcome
    Check wiring to bind verified Activity to the promote events from M1-07.

    Promote bodies record the lease-verified seal *file bytes* digest. This
    lookup re-reads the seal once, refuses a forged binding claim against the
    approval-bound seal field, and matches ``proposal_seal_sha256`` on promote
    events to that bytes digest (same identity promote recorded under lease).
    A trail recorded under any other seal digest is not returned.
    """
    if not isinstance(binding, BudgetApproveBinding):
        raise OnlyWhenApproveError("binding must be a BudgetApproveBinding")
    _require_exact_binding_identity_for_lookup(binding)
    clock = _require_unix_clock(now_unix)
    ws = resolve_workspace(workspace)
    contract_path = ws / DEFAULT_CONTRACT_RELPATH
    if not contract_path.is_file():
        raise OnlyWhenApproveError("pinned contract missing; prepare binding first")
    # Path-free: load_contract wraps PermissionError into ContractError with paths.
    contract_load_failure: Optional[OnlyWhenApproveError] = None
    try:
        contract = load_contract(contract_path)
    except (OSError, ContractError):
        contract_load_failure = OnlyWhenApproveError(
            "pinned contract unreadable or invalid; refuse promote lookup "
            "(live unchanged)"
        )
    if contract_load_failure is not None:
        raise contract_load_failure
    if not _exact_str_eq(
        binding.contract_hash,
        contract.contract_hash,
        casefold=True,
    ):
        raise OnlyWhenApproveError(
            "contract hash changed since binding; refuse stale promote lookup"
        )
    # Path-free: PathEscapeError is not an OSError; wrap both so public lookup
    # never leaks abs paths / __cause__. Trail-ordering OnlyWhenApproveError
    # (PROMOTE_TRAIL_ORDERING_REFUSED) must still propagate by identity so
    # Activity reconcile mapping keeps working.
    lookup_io_failure: Optional[OnlyWhenApproveError] = None
    started: Optional[Any] = None
    completed: Optional[Any] = None
    try:
        # Pin confirm_channel to prepare-recorded local TTY (same as run/promote).
        _require_valid_approval(
            ws,
            contract,
            now_unix=clock,
            expected_confirm_channel=binding.approval_method,
        )
        started, completed = _promote_events_from_seal_and_log(ws, binding, contract)
    except (PathEscapeError, OSError):
        lookup_io_failure = OnlyWhenApproveError(LOOKUP_PATH_IO_REFUSED)
    if lookup_io_failure is not None:
        raise lookup_io_failure
    return started, completed


def _write_derived_promote_receipt(
    workspace: Path,
    state_dir: Path,
    body: Mapping[str, Any],
) -> None:
    """Optional convenience mirror of the completed promote. Never authoritative.

    Opens every ``state_dir`` component under ``workspace`` via
    ``_held_dir_walk`` (``O_DIRECTORY|O_NOFOLLOW``) before
    ``atomic_write_bytes_via_dir_fd``. Path ``os.open`` on the final
    directory alone is insufficient: an intermediate symlink would still
    redirect the write.
    """
    rel_failure: Optional[OnlyWhenApproveError] = None
    try:
        rel = state_dir.relative_to(workspace)
    except ValueError:
        rel_failure = OnlyWhenApproveError(
            "promote receipt state_dir escapes workspace"
        )
    if rel_failure is not None:
        raise rel_failure
    dir_parts = PurePosixPath(rel.as_posix()).parts
    if not dir_parts or any(p in {"", ".", ".."} for p in dir_parts):
        raise OnlyWhenApproveError(
            "invalid promote receipt state_dir relative path"
        )
    receipt = {
        "schema_kind": SCHEMA_KIND_PROMOTE_RECEIPT,
        "schema_version": CURRENT_APPROVE_BIND_SCHEMA_VERSION,
        **dict(body),
        "live_budget_relpath": DEFAULT_LIVE_BUDGET_RELPATH,
        "applied_output_relpath": DEFAULT_APPLIED_OUTPUT_RELPATH,
        "derived_only": True,
        "authoritative": False,
    }
    data = (
        json.dumps(receipt, indent=2, sort_keys=True, separators=(",", ": "))
        + "\n"
    ).encode("utf-8")
    receipt_failure: Optional[OnlyWhenApproveError] = None
    try:
        with _snaps._held_dir_walk(
            workspace, dir_parts, create=True, label="promote-receipt"
        ) as (dir_fd, _dir_path):
            atomic_write_bytes_via_dir_fd(dir_fd, PROMOTE_RECEIPT_FILENAME, data)
    except (OnlyWhenSnapshotError, PathEscapeError):
        receipt_failure = OnlyWhenApproveError(
            "promote receipt write refused (live unchanged)"
        )
    if receipt_failure is not None:
        raise receipt_failure


def _append_promote_completed(
    workspace: Path,
    state_dir: Path,
    body: Mapping[str, Any],
) -> None:
    """Append durable ``promote_completed``; derived receipt is best-effort only."""
    log = EventLog.for_state_dir(state_dir)
    log.append(PROMOTE_COMPLETED_EVENT, dict(body))
    # Receipts are non-authoritative; I/O failure must not undo a completed promote.
    try:
        _write_derived_promote_receipt(workspace, state_dir, body)
    except (OSError, OnlyWhenApproveError, PathEscapeError) as exc:
        warnings.warn(
            f"derived promote receipt write failed (non-authoritative; "
            f"promote_completed already durable): {exc}",
            RuntimeWarning,
            stacklevel=2,
        )


def _recover_or_refuse_started_promote(
    workspace: Path,
    state_dir: Path,
    started_body: Mapping[str, Any],
    *,
    byte_limit: int,
    contract: Contract,
) -> str:
    """Recovery when ``promote_started`` exists without ``promote_completed``.

    If live equals the bound after digest and that digest is certified, append
    ``promote_completed`` only.
    Otherwise refuse — never re-apply; require a fresh human approval.
    """
    after_digest = str(started_body.get("after_digest", "")).lower()
    before_digest = str(started_body.get("before_digest", "")).lower()
    live_now = read_workspace_relpath_bytes(
        workspace, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
    )
    live_digest = _sha256_hex(live_now)
    if after_digest and live_digest == after_digest:
        _require_engine_verified_receipt(
            workspace,
            contract,
            require_trailing_promote=False,
        )
        _require_certified_promote_digest(state_dir, after_digest)
        _append_promote_completed(workspace, state_dir, started_body)
        return after_digest
    if before_digest and live_digest == before_digest:
        raise OnlyWhenApproveError(
            "promote_started already recorded for this authorization but "
            "live file still equals the before-state; refuse re-apply "
            "(fresh human approval required; live unchanged)"
        )
    raise OnlyWhenApproveError(
        "promote_started already recorded for this authorization but live "
        "file does not match the bound after-state; refuse re-apply "
        "(fresh human approval required; live unchanged)"
    )


def _reassert_seal_under_promote_lease(
    workspace: Path,
    binding: BudgetApproveBinding,
    proposal: Proposal,
    *,
    expected_seal_bytes_sha256: str,
) -> str:
    """Reload seal under lease; re-assert; return verified bytes digest.

    Closes the authorize-time TOCTOU window: a swap-restore between
    ``source_hash`` validation and the authorize seal read cannot survive
    into applied-bind / promote events.
    """
    _raw, seal_doc, lease_seal_bytes_sha256 = _read_approval_bound_proposal_seal(
        workspace
    )
    _assert_proposal_matches_approval_bound_seal(
        proposal, binding, seal_doc=seal_doc
    )
    if lease_seal_bytes_sha256 != expected_seal_bytes_sha256.lower():
        raise OnlyWhenApproveError(
            "proposal seal changed under promote lease "
            "(authorize-time digest mismatch); refuse promote"
        )
    return lease_seal_bytes_sha256


def _promote_under_lease(
    workspace: Path,
    binding: BudgetApproveBinding,
    contract: Contract,
    proposal: Proposal,
    *,
    now_unix: int,
    byte_limit: int,
    expected_seal_bytes_sha256: str,
) -> str:
    """Validate, consume via ``promote_started``, mutate, then ``promote_completed``.

    The hash-chained event log is the single source of truth. Receipt files are
    derived only and never authorize. On failure before ``promote_started``,
    live remains at the authorized before-state. When ``promote_completed``
    already exists and live matches the recorded after-state digest, return
    that digest as an idempotent success acknowledgement. Under the lease,
    revalidates approval via ``approval_is_valid`` (TTL / chain) and the
    prepare-recorded local-TTY ``confirm_channel`` pin, then reloads seal file
    bytes; promote events record that lease-verified bytes digest.
    """
    lease_failure: Optional[OnlyWhenApproveError] = None
    try:
        with hold_workspace_lease(workspace, holder="onlywhen-budget-promote"):
            state_dir = run_state_dir(
                workspace, contract.campaign_id, contract.run_id
            )
            # Re-read clock under lease so entry-time cannot outrun TTL
            # (Astra final-main P2). Re-check approval TTL / chain / channel.
            lease_now = _lease_now_unix(now_unix)
            _require_valid_approval(
                workspace,
                contract,
                now_unix=lease_now,
                expected_confirm_channel=binding.approval_method,
            )
            # Immediately re-read seal under the same lease critical section.
            verified_seal_bytes_sha256 = _reassert_seal_under_promote_lease(
                workspace,
                binding,
                proposal,
                expected_seal_bytes_sha256=expected_seal_bytes_sha256,
            )
            approval_rec = latest_approval_event(state_dir)
            if approval_rec is None:
                raise OnlyWhenApproveError(PLANTED_OR_EDITED_APPROVAL)
            approval_event_hash = str(approval_rec.event_hash)

            started, completed = _find_promote_events_for_auth(
                state_dir,
                binding=binding,
                contract=contract,
                approval_event_hash=approval_event_hash,
                verified_seal_bytes_sha256=verified_seal_bytes_sha256,
            )
            # Receipt presence/absence never authorizes (ignore orphan receipts).

            if completed is not None:
                body = completed.body if isinstance(completed.body, dict) else {}
                after_digest = str(body.get("after_digest", "")).lower()
                live_now = read_workspace_relpath_bytes(
                    workspace, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
                )
                live_digest = _sha256_hex(live_now)
                if after_digest and live_digest == after_digest:
                    _require_engine_verified_receipt(
                        workspace,
                        contract,
                        require_trailing_promote=True,
                    )
                    _require_certified_promote_digest(state_dir, after_digest)
                    # Idempotent ack: promote already durable and live matches.
                    return after_digest
                raise OnlyWhenApproveError(
                    "promote already completed for this authorization "
                    "(chained promote_completed present); refuse replay "
                    "(live does not match recorded after-state)"
                )

            if started is not None:
                body = started.body if isinstance(started.body, dict) else {}
                return _recover_or_refuse_started_promote(
                    workspace,
                    state_dir,
                    body,
                    byte_limit=byte_limit,
                    contract=contract,
                )

            live_promote_failure: Optional[OnlyWhenApproveError] = None
            try:
                assert_proposal_target_path_safe(
                    workspace, DEFAULT_LIVE_BUDGET_RELPATH, must_exist=True
                )
                live_now = read_workspace_relpath_bytes(
                    workspace, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
                )
            except (OnlyWhenSnapshotError, OSError):
                live_promote_failure = OnlyWhenApproveError(
                    "live budget missing or unsafe at promote; refuse promote "
                    "(live unchanged)"
                )
            if live_promote_failure is not None:
                raise live_promote_failure
            live_digest = _sha256_hex(live_now)
            promote_parse_failure: Optional[OnlyWhenApproveError] = None
            try:
                live_doc = _budget_document_from_utf8_bytes(live_now)
                after_doc = load_budget_document_nofollow(
                    workspace, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
                )
            except (
                OnlyWhenBudgetError,
                json.JSONDecodeError,
                UnicodeDecodeError,
                ValueError,
            ):
                # Amount-free: never echo budget/Decimal money via str(exc)/cause.
                promote_parse_failure = OnlyWhenApproveError(
                    "budget documents failed validation at promote; "
                    "refuse promote (live unchanged)"
                )
                live_doc = None  # type: ignore[assignment]
                after_doc = None  # type: ignore[assignment]
            if promote_parse_failure is not None:
                raise promote_parse_failure

            # Defense in depth when no promote_started yet.
            if budget_documents_financially_equal(live_doc, after_doc):
                raise OnlyWhenApproveError(
                    "live budget already matches after-state; "
                    "refuse double promote"
                )
            if live_digest != binding.live_input_sha256.lower():
                raise OnlyWhenApproveError(
                    "live budget changed since authorize binding; refuse promote"
                )

            # Read applied once via dirfd O_NOFOLLOW + fstat under this lease.
            applied_bytes = _read_leaf_bytes_dirfd(
                workspace,
                _APPLIED_DIR_PARTS,
                _APPLIED_OUTPUT_LEAF,
                byte_limit=byte_limit,
                label="applied-output",
            )
            _validate_applied_bytes(
                applied_bytes,
                workspace=workspace,
                binding=binding,
                byte_limit=byte_limit,
            )
            # Before the digest bind and ``promote_started``: a refusal here
            # leaves no trace and consumes nothing. Full engine verification
            # (not merely load_certificate + digest) is required (Astra P2).
            _require_engine_verified_receipt(
                workspace,
                contract,
                require_trailing_promote=False,
            )
            _require_certified_promote_digest(state_dir, _sha256_hex(applied_bytes))

            with _snaps._held_dir_walk(
                workspace,
                _APPLIED_DIR_PARTS,
                create=False,
                label="onlywhen-bind-applied-digest",
            ) as (applied_fd, _applied_path):
                # Bind/verify records lease-verified seal bytes digest; an
                # existing applied-bind with a different seal digest refuses.
                bound_digest = _bind_or_verify_applied_digest(
                    applied_fd,
                    applied_bytes,
                    workspace=workspace,
                    binding=binding,
                    verified_seal_bytes_sha256=verified_seal_bytes_sha256,
                )

            after_digest = _sha256_hex(applied_bytes)
            auth_body = _promote_auth_body(
                binding=binding,
                contract=contract,
                approval_event_hash=approval_event_hash,
                before_digest=binding.live_input_sha256.lower(),
                after_digest=after_digest,
                verified_seal_bytes_sha256=verified_seal_bytes_sha256,
            )

            # Consume BEFORE mutate: durable chained promote_started (fsync'd).
            EventLog.for_state_dir(state_dir).append(
                PROMOTE_STARTED_EVENT, dict(auth_body)
            )

            # Write exactly the validated in-memory bytes (no re-read path).
            with _snaps._held_dir_walk(
                workspace,
                (),
                create=False,
                label="onlywhen-promote-live",
            ) as (root_fd, _root_path):
                _dirfd_unlink_temp_if_present(root_fd, _PROMOTE_TEMP_LEAF)
                tmp_label = workspace / _PROMOTE_TEMP_LEAF
                temp_create_failure: Optional[OnlyWhenApproveError] = None
                try:
                    tmp_fd = _snaps._create_leaf_exclusive(
                        root_fd, _PROMOTE_TEMP_LEAF, path_label=tmp_label
                    )
                except OnlyWhenSnapshotError:
                    temp_create_failure = OnlyWhenApproveError(
                        "cannot create promote temp leaf; refuse promote "
                        "(live unchanged)"
                    )
                    tmp_fd = None  # type: ignore[assignment]
                if temp_create_failure is not None:
                    raise temp_create_failure
                try:
                    _write_all_fsync(tmp_fd, applied_bytes)
                finally:
                    _snaps._close_quiet(tmp_fd)
                rename_failure: Optional[OnlyWhenApproveError] = None
                try:
                    os.rename(
                        _PROMOTE_TEMP_LEAF,
                        DEFAULT_LIVE_BUDGET_RELPATH,
                        src_dir_fd=root_fd,
                        dst_dir_fd=root_fd,
                    )
                except TypeError:
                    rename_failure = OnlyWhenApproveError(
                        "dir_fd rename unsupported on this platform (fail closed)"
                    )
                except OSError:
                    try:
                        _dirfd_unlink_temp_if_present(root_fd, _PROMOTE_TEMP_LEAF)
                    except OnlyWhenApproveError:
                        pass
                    rename_failure = OnlyWhenApproveError(
                        "promote rename failed; refuse promote (live unchanged)"
                    )
                if rename_failure is not None:
                    raise rename_failure
                fsync_failure: Optional[OnlyWhenApproveError] = None
                try:
                    os.fsync(root_fd)
                except OSError:
                    fsync_failure = OnlyWhenApproveError(
                        "promote parent-directory fsync failed; refuse promote"
                    )
                if fsync_failure is not None:
                    raise fsync_failure

            live_after = read_workspace_relpath_bytes(
                workspace, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
            )
            if live_after != applied_bytes:
                raise OnlyWhenApproveError(
                    "post-promote live bytes differ from validated applied bytes"
                )

            _append_promote_completed(workspace, state_dir, auth_body)
            return bound_digest
    except LeaseError:
        # Amount-free: LeaseError text can embed paths / holder metadata.
        # Raise a fixed message outside the except block so __cause__ /
        # __context__ stay unset (same pattern as postflight).
        lease_failure = OnlyWhenApproveError(
            "workspace promote lease unavailable; refuse promote (live unchanged)"
        )
    if lease_failure is not None:
        raise lease_failure


def prepare_budget_approve_binding(
    workspace: Union[Path, str],
    proposal: Union[Proposal, Mapping[str, Any]],
    *,
    now_unix: int,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
    patch: Optional[TypedBudgetPatch] = None,
    contract_relpath: str = DEFAULT_CONTRACT_RELPATH,
    live_budget_relpath: str = DEFAULT_LIVE_BUDGET_RELPATH,
    python_executable: Optional[str] = None,
) -> BudgetApproveBinding:
    """Write pinned contract + patch + reviewed executor; return approve binding.

    Non-destructive to the live ``budget.json``: copies before-state into the
    pinned input capture only after digest and financial checks succeed. Never
    moves, unlinks, or replaces the live target. Does **not** call approve and
    does **not** mark Activity verified.
    """
    _assert_pinned_relpath(
        contract_relpath, DEFAULT_CONTRACT_RELPATH, label="contract_relpath"
    )
    _assert_pinned_relpath(
        live_budget_relpath, DEFAULT_LIVE_BUDGET_RELPATH, label="live_budget_relpath"
    )
    clock = _require_unix_clock(now_unix)

    # Typed Proposal objects take the same validation path as mappings so a
    # forged/bool revision or unsupported schema_version cannot skip gates
    # (Astra final-main P3).
    parsed = _parse_proposal_arg(proposal)

    # Inclusive expiry: now >= expires_at is expired (engine approval_is_valid).
    if clock >= parsed.expires_at_unix:
        raise OnlyWhenApproveError(
            "proposal expired; refuse approve binding (fresh review required)"
        )

    if parsed.target.path != DEFAULT_LIVE_BUDGET_RELPATH:
        raise OnlyWhenApproveError(
            "proposal target.path is pinned for first-pack dry integration"
        )

    handoff = handoff_subscriptions_limit_patch()
    patch_mismatch: Optional[OnlyWhenApproveError] = None
    try:
        typed = patch if patch is not None else patch_from_proposal(parsed)
    except OnlyWhenBudgetError:
        patch_mismatch = OnlyWhenApproveError(
            "proposal money fields are not a valid typed budget patch"
        )
        typed = None  # type: ignore[assignment]
    if patch_mismatch is not None:
        raise patch_mismatch
    if not isinstance(typed, TypedBudgetPatch):
        raise OnlyWhenApproveError("patch must be a TypedBudgetPatch")
    if typed != handoff:
        raise OnlyWhenApproveError(
            "approve binding is pinned to the handoff subscriptions patch; "
            "arbitrary TypedBudgetPatch refused"
        )
    money_mismatch: Optional[OnlyWhenApproveError] = None
    try:
        assert_proposal_matches_patch(parsed, typed)
    except OnlyWhenBudgetError:
        money_mismatch = OnlyWhenApproveError(
            "proposal money fields do not match sealed handoff patch"
        )
    if money_mismatch is not None:
        raise money_mismatch

    policy_failure: Optional[OnlyWhenApproveError] = None
    try:
        decision = evaluate_operation(
            "budget_limit_patch",
            PolicyResource(
                resource_id="budget-json",
                kind=RESOURCE_KIND_BUDGET_FILE,
            ),
        )
    except OnlyWhenPolicyError:
        # Path-/detail-free: policy errors can embed resource ids / reasons.
        policy_failure = OnlyWhenApproveError(
            "policy evaluation failed; refuse prepare (live unchanged)"
        )
        decision = None  # type: ignore[assignment]
    if policy_failure is not None:
        raise policy_failure
    if not decision_is_propose_only(decision):
        raise OnlyWhenApproveError(
            "budget_limit_patch must remain propose_only until TTY APPROVE"
        )
    if decision.decision != DECISION_PROPOSE_ONLY:
        raise OnlyWhenApproveError(
            f"budget_limit_patch must be propose_only; got {decision.decision!r}"
        )

    ws = resolve_workspace(workspace)
    live_out = ws / DEFAULT_LIVE_BUDGET_RELPATH
    if live_out.is_symlink():
        raise OnlyWhenApproveError(
            f"{DEFAULT_LIVE_BUDGET_RELPATH!r} must not be a symlink"
        )
    if not live_out.exists():
        raise OnlyWhenApproveError(
            f"live budget {DEFAULT_LIVE_BUDGET_RELPATH!r} must exist before "
            "prepare (copy from before fixture); prepare never creates it by "
            "moving/unlinking another file"
        )

    live_path_failure: Optional[OnlyWhenApproveError] = None
    try:
        assert_proposal_target_path_safe(
            ws, DEFAULT_LIVE_BUDGET_RELPATH, must_exist=True
        )
    except OnlyWhenSnapshotError:
        live_path_failure = OnlyWhenApproveError(
            "live budget path safety refused; refuse prepare (live unchanged)"
        )
    if live_path_failure is not None:
        raise live_path_failure

    live_read_failure: Optional[OnlyWhenApproveError] = None
    try:
        live_bytes = read_workspace_relpath_bytes(
            ws, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
        )
    except (OnlyWhenSnapshotError, OSError):
        live_read_failure = OnlyWhenApproveError(
            "live budget unreadable; refuse prepare (live unchanged)"
        )
    if live_read_failure is not None:
        raise live_read_failure
    # Executor compares raw JSON currency to exact "EUR" (no casefold). Prepare
    # must refuse lowercase/aliased currency before capture (Astra final-main P3).
    # Malformed JSON is left to the existing prepare validation path below.
    try:
        live_raw = _loads_budget_json(live_bytes.decode("utf-8"))
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        OnlyWhenBudgetError,
        ValueError,
        RecursionError,
    ):
        live_raw = None
    if isinstance(live_raw, dict) and live_raw.get("currency") != "EUR":
        raise OnlyWhenApproveError("budget currency must be EUR")
    live_digest = _sha256_hex(live_bytes)

    # Finish digest + financial validation BEFORE any capture / binding writes.
    if live_digest != parsed.target.sha256.lower():
        raise OnlyWhenApproveError(
            "proposal.target.sha256 does not match live budget bytes; "
            "rebind the proposal before generating an approve contract"
        )
    budget_parse_failure: Optional[OnlyWhenApproveError] = None
    try:
        live_doc = _budget_document_from_utf8_bytes(live_bytes)
        before_doc = load_budget_document_nofollow(
            ws, DEFAULT_BUDGET_BEFORE_RELPATH, byte_limit=byte_limit
        )
    except (
        OnlyWhenBudgetError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        ValueError,
    ):
        # Amount-free: budget parse may echo Decimal money; raise outside except.
        budget_parse_failure = OnlyWhenApproveError(
            "budget documents failed validation at prepare; refuse binding"
        )
        live_doc = None  # type: ignore[assignment]
        before_doc = None  # type: ignore[assignment]
    if budget_parse_failure is not None:
        raise budget_parse_failure
    if not budget_documents_financially_equal(live_doc, before_doc):
        raise OnlyWhenApproveError(
            "live budget must financially match the before fixture before "
            "authorization (refuse applying a second time without fresh review)"
        )

    remaining = parsed.expires_at_unix - clock
    if remaining < 1:
        raise OnlyWhenApproveError("proposal expires immediately; refuse binding")
    ttl_sec = min(3600, remaining)

    python_bin = python_executable or sys.executable
    if not isinstance(python_bin, str) or not python_bin:
        raise OnlyWhenApproveError("python_executable must be a non-empty string")

    # Capture is copy-only and idempotent (refuse differing existing capture).
    _capture_live_input_copy(ws, live_bytes, byte_limit=byte_limit)

    # Re-assert live untouched after capture.
    after_capture = read_workspace_relpath_bytes(
        ws, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
    )
    if after_capture != live_bytes:
        raise OnlyWhenApproveError(
            "live budget changed during prepare capture (fail closed)"
        )

    # Write immutable patch + reviewed executor + approval-bound seal + contract.
    # Seal is under source.roots so TTY approval's source_hash covers it.
    seal_doc = proposal_seal_document(parsed)
    seal_digest = proposal_seal_sha256(parsed)
    seal_doc["proposal_seal_sha256"] = seal_digest
    _atomic_write_pinned_json(ws, DEFAULT_PATCH_RELPATH, typed.to_dict())
    _atomic_write_pinned_bytes(
        ws, DEFAULT_EXECUTOR_RELPATH, _REVIEWED_EXECUTOR_SOURCE.encode("utf-8")
    )
    _atomic_write_pinned_json(ws, DEFAULT_PROPOSAL_SEAL_RELPATH, seal_doc)
    contract_doc = _build_contract_document(
        python_executable=python_bin,
        ttl_sec=ttl_sec,
    )
    contract_path = _atomic_write_pinned_json(
        ws, DEFAULT_CONTRACT_RELPATH, contract_doc
    )
    # Path-free: load_contract wraps PermissionError into ContractError with paths.
    prepare_contract_failure: Optional[OnlyWhenApproveError] = None
    try:
        contract = load_contract(contract_path)
    except (OSError, ContractError):
        prepare_contract_failure = OnlyWhenApproveError(
            "pinned contract unreadable or invalid; refuse prepare (live unchanged)"
        )
    if prepare_contract_failure is not None:
        raise prepare_contract_failure

    # Final integrity: live still present and byte-identical.
    final_live = read_workspace_relpath_bytes(
        ws, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
    )
    if final_live != live_bytes:
        raise OnlyWhenApproveError(
            "live budget changed during prepare binding writes (fail closed)"
        )

    auth = AuthorizationReference(
        schema_version=CURRENT_ONLYWHEN_SCHEMA_VERSION,
        proposal_id=parsed.proposal_id,
        proposal_revision=parsed.revision,
        contract_hash=contract.contract_hash,
        policy_revision=f"{FIRST_POLICY_PACK_ID}:{FIRST_POLICY_PACK_REVISION}",
        executor_identity=EXECUTOR_IDENTITY,
        resource_ids=("budget-json",),
        expires_at_unix=parsed.expires_at_unix,
        approval_artifact="approval.json",
        contract_version=CURRENT_CONTRACT_VERSION,
    )
    if not authorization_reference_valid(
        auth,
        parsed,
        contract_hash=contract.contract_hash,
        now_unix=clock,
    ):
        raise OnlyWhenApproveError(
            "authorization reference failed validity checks at bind time"
        )

    command = format_tty_approve_command(workspace=ws)

    return BudgetApproveBinding(
        schema_version=CURRENT_APPROVE_BIND_SCHEMA_VERSION,
        proposal_id=parsed.proposal_id,
        proposal_revision=parsed.revision,
        contract_relpath=DEFAULT_CONTRACT_RELPATH,
        contract_hash=contract.contract_hash,
        tty_approve_command=command,
        approval_method=APPROVAL_METHOD_LOCAL_TTY,
        human_steps=HUMAN_APPROVE_STEPS,
        expires_at_unix=parsed.expires_at_unix,
        executor_identity=EXECUTOR_IDENTITY,
        live_budget_relpath=DEFAULT_LIVE_BUDGET_RELPATH,
        live_input_sha256=live_digest,
        authorization_reference=auth,
        contract_version=CURRENT_CONTRACT_VERSION,
        operation=parsed.operation,
        target_path=parsed.target.path,
        target_sha256=parsed.target.sha256.lower(),
        canonical_arguments_sha256=_canonical_arguments_sha256(
            parsed.canonical_arguments
        ),
        proposal_seal_sha256=seal_digest,
    )


def _assert_approval_matches_prepare_channel(
    approval: Mapping[str, Any],
    *,
    expected_confirm_channel: str,
) -> None:
    """Fail closed unless settled ``confirm_channel`` equals prepare method.

    OnlyWhen budget run/promote requires interactive local TTY approve
    (``APPROVAL_METHOD_LOCAL_TTY``). Engine ``approval_is_valid`` also accepts
    ``remote_human_confirm``; that channel must not authorize this path.
    Amount-free: refusal text never echoes monetary amounts.
    """
    if expected_confirm_channel != APPROVAL_METHOD_LOCAL_TTY:
        raise OnlyWhenApproveError(
            "prepare-recorded approval_method is not local TTY; refuse"
        )
    channel = approval.get("confirm_channel")
    if not isinstance(channel, str) or not channel.strip():
        raise OnlyWhenApproveError(
            "approval confirm_channel missing; "
            "OnlyWhen budget path requires local TTY approve"
        )
    if channel != expected_confirm_channel:
        raise OnlyWhenApproveError(
            "approval confirm_channel does not match prepare-recorded "
            "local TTY method; OnlyWhen budget path refuses non-TTY approve"
        )


def _require_valid_approval(
    workspace: Path,
    contract: Contract,
    *,
    now_unix: int,
    expected_confirm_channel: str,
) -> dict[str, Any]:
    """Require a chained, non-expired local-TTY approval for OnlyWhen promote.

    Uses engine ``approval_is_valid`` for TTL/chain/provenance, then pins
    ``confirm_channel`` to the prepare-recorded local TTY method. Fail-closed:
    after TTL expiry a human must re-approve. Planted ``approval.json`` without
    a matching chained event cannot promote. ``remote_human_confirm`` cannot
    authorize this path.
    """
    state_dir = run_state_dir(workspace, contract.campaign_id, contract.run_id)
    approval_load_failure: Optional[OnlyWhenApproveError] = None
    approval: Any = None
    try:
        approval = load_approval(state_dir)
    except (
        OSError,
        PathEscapeError,
        ValueError,
        TypeError,
        AttributeError,
        json.JSONDecodeError,
        OverflowError,
        RecursionError,
    ):
        approval_load_failure = OnlyWhenApproveError(
            "approval.json unreadable or invalid; refuse execution"
        )
    if approval_load_failure is not None:
        raise approval_load_failure
    if approval is None:
        raise OnlyWhenApproveError(
            "no approval.json present; human must complete TTY APPROVE first"
        )
    if not isinstance(approval, dict):
        raise OnlyWhenApproveError(
            "approval.json must be a JSON object; refuse execution"
        )
    # Preserve planted-approval sentence when the chain alone is wrong.
    ok_chain, chain_reason = approval_matches_latest_event(approval, state_dir)
    if not ok_chain:
        raise OnlyWhenApproveError(chain_reason)
    # Path-free: hash_source may raise PermissionError (chmod) with abs paths.
    source_hash_failure: Optional[OnlyWhenApproveError] = None
    try:
        source_hash, _ = hash_source(
            workspace, list(contract.source.roots), list(contract.source.excludes)
        )
    except OSError:
        source_hash_failure = OnlyWhenApproveError(
            "approval source hash unavailable; refuse execution (live unchanged)"
        )
    if source_hash_failure is not None:
        raise source_hash_failure
    ok, reason = approval_is_valid(
        approval,
        contract,
        source_hash,
        now=float(now_unix),
        state_dir=state_dir,
    )
    if not ok:
        raise OnlyWhenApproveError(reason)
    _assert_approval_matches_prepare_channel(
        approval, expected_confirm_channel=expected_confirm_channel
    )
    return approval


def _parse_proposal_arg(
    proposal: Union[Proposal, Mapping[str, Any]],
) -> Proposal:
    if isinstance(proposal, Mapping):
        parse_failure: Optional[OnlyWhenApproveError] = None
        try:
            return parse_proposal(proposal)
        except OnlyWhenSchemaError:
            # Amount-free: schema errors may echo money literals.
            parse_failure = OnlyWhenApproveError("invalid proposal")
        if parse_failure is not None:
            raise parse_failure
    if isinstance(proposal, Proposal):
        # Re-validate via the mapping parser so typed objects cannot carry a
        # bool revision / unsupported schema_version past prepare (Astra P3).
        reparse_failure: Optional[OnlyWhenApproveError] = None
        try:
            return parse_proposal(proposal.to_dict())
        except OnlyWhenSchemaError:
            reparse_failure = OnlyWhenApproveError("invalid proposal")
        if reparse_failure is not None:
            raise reparse_failure
    raise OnlyWhenApproveError("proposal must be a Proposal or mapping")


def _canonical_arguments_sha256(args: Mapping[str, str]) -> str:
    """Digest of sealed proposal money/category/currency map (no raw amounts)."""
    return sha256_bytes(canonical_json_bytes(dict(args)))


def proposal_seal_document(proposal: Proposal) -> dict[str, Any]:
    """Approval-bound seal fields for one proposal revision (amount-free).

    Digests only — never embeds raw monetary amounts. Written under contract
    source roots at prepare so TTY approval's ``source_hash`` covers it.

    Includes a full ``proposal_canonical_sha256`` over ``Proposal.to_dict()``
    so every defining field (session, agent, evidence/input hashes,
    preconditions, expected_effects, idempotency_key, expiry, …) is bound —
    not only operation / target / money.
    """
    if not isinstance(proposal, Proposal):
        raise OnlyWhenApproveError("proposal must be a Proposal")
    args_digest = _canonical_arguments_sha256(proposal.canonical_arguments)
    # Full canonical digest of every proposal field (amounts appear only as
    # already-stringified canonical_arguments values hashed here — never
    # re-echoed into refusal text).
    proposal_canonical_sha256 = sha256_bytes(
        canonical_json_bytes(proposal.to_dict())
    )
    return {
        "schema_kind": SCHEMA_KIND_PROPOSAL_SEAL,
        "schema_version": CURRENT_PROPOSAL_SEAL_SCHEMA_VERSION,
        "proposal_id": proposal.proposal_id,
        "proposal_revision": proposal.revision,
        "contract_version": proposal.contract_version,
        "operation": proposal.operation,
        "target_path": proposal.target.path,
        "target_sha256": proposal.target.sha256.lower(),
        "canonical_arguments_sha256": args_digest,
        "proposal_canonical_sha256": proposal_canonical_sha256,
    }


def proposal_seal_sha256(proposal: Proposal) -> str:
    """Canonical digest of ``proposal_seal_document`` (approval-bound)."""
    return sha256_bytes(canonical_json_bytes(proposal_seal_document(proposal)))


def _exact_int_eq(got: Any, expected: int) -> bool:
    """True only when ``got`` is a real ``int`` (not bool/float) equal to expected."""
    return type(got) is int and got == expected


def _exact_str_eq(got: Any, expected: str, *, casefold: bool = False) -> bool:
    """True only when ``got`` is a real ``str`` equal to expected."""
    if type(got) is not str:
        return False
    if casefold:
        return got.lower() == expected.lower()
    return got == expected


def _read_approval_bound_proposal_seal(
    workspace: Path,
) -> tuple[bytes, dict[str, Any], str]:
    """Read seal bytes once; return ``(raw, doc, sha256(raw))``.

    Assert and audit digests must both derive from this single read so a
    swap-restore between parse and record cannot diverge.
    """
    # Amount/path-free: snapshot refusals embed abs paths / hardlink detail.
    seal_read_failure: Optional[OnlyWhenApproveError] = None
    try:
        raw = read_workspace_relpath_bytes(
            workspace,
            DEFAULT_PROPOSAL_SEAL_RELPATH,
            byte_limit=DEFAULT_PER_FILE_BYTE_LIMIT,
        )
    except (OnlyWhenSnapshotError, OSError):
        seal_read_failure = OnlyWhenApproveError(
            "approval-bound proposal seal unreadable"
        )
    if seal_read_failure is not None:
        raise seal_read_failure
    bytes_digest = _sha256_hex(raw)
    load_failure: Optional[OnlyWhenApproveError] = None
    try:
        # Depth-limit via shared budget JSON loader (64-level cap; Python 3.14
        # does not raise RecursionError on deep nests — Astra P2).
        text = raw.decode("utf-8")
        doc = _loads_budget_json(text)
    except RecursionError:
        load_failure = OnlyWhenApproveError(
            "approval-bound proposal seal is not valid JSON"
        )
        doc = None
    except (UnicodeDecodeError, json.JSONDecodeError, OnlyWhenBudgetError, ValueError):
        load_failure = OnlyWhenApproveError(
            "approval-bound proposal seal is not valid JSON"
        )
        doc = None
    if load_failure is not None:
        raise load_failure
    if not isinstance(doc, dict):
        raise OnlyWhenApproveError(
            "approval-bound proposal seal must be a JSON object"
        )
    unknown = set(doc) - _PROPOSAL_SEAL_FIELDS
    if unknown:
        raise OnlyWhenApproveError(
            "approval-bound proposal seal has unknown fields"
        )
    if not _exact_str_eq(doc.get("schema_kind"), SCHEMA_KIND_PROPOSAL_SEAL):
        raise OnlyWhenApproveError(
            "approval-bound proposal seal schema_kind mismatch"
        )
    # Exact int (not bool / float / str): ``2.0 == 2`` and ``isinstance(True, int)``.
    if not _exact_int_eq(doc.get("schema_version"), CURRENT_PROPOSAL_SEAL_SCHEMA_VERSION):
        raise OnlyWhenApproveError(
            "approval-bound proposal seal schema_version mismatch"
        )
    _assert_proposal_seal_fields_structurally_valid(doc)
    return raw, doc, bytes_digest


# Distinct refuse token so Activity can reconcile corrupt stored seals without
# treating them as a changed caller proposal / money rewrite (Astra run20 P2).
PROPOSAL_SEAL_STRUCTURALLY_INVALID = (
    "approval-bound proposal seal has structurally invalid fields"
)


def _assert_proposal_seal_fields_structurally_valid(
    seal_doc: Mapping[str, Any],
) -> None:
    """Refuse seals with missing / null / empty / container-shaped fields.

    Corrupt stored evidence (Astra run20 / run22 P2-3) — Activity maps this
    token to reconciliation. JSON scalars of the wrong type (``1`` / ``1.0`` /
    ``True`` / ``"1"``) fall through to the exact-type field gates so authorize
    can emit the fixed mismatch messages. Non-hex or wrong-length digest
    *strings* stay structural.
    """

    def _container_or_none(value: Any) -> bool:
        return value is None or isinstance(value, (list, dict))

    for key in ("proposal_id", "operation", "target_path"):
        if key not in seal_doc:
            raise OnlyWhenApproveError(PROPOSAL_SEAL_STRUCTURALLY_INVALID)
        value = seal_doc.get(key)
        if _container_or_none(value):
            raise OnlyWhenApproveError(PROPOSAL_SEAL_STRUCTURALLY_INVALID)
        if isinstance(value, str) and not value:
            raise OnlyWhenApproveError(PROPOSAL_SEAL_STRUCTURALLY_INVALID)
    for key in (
        "target_sha256",
        "canonical_arguments_sha256",
        "proposal_canonical_sha256",
        "proposal_seal_sha256",
    ):
        if key not in seal_doc:
            raise OnlyWhenApproveError(PROPOSAL_SEAL_STRUCTURALLY_INVALID)
        value = seal_doc.get(key)
        if _container_or_none(value):
            raise OnlyWhenApproveError(PROPOSAL_SEAL_STRUCTURALLY_INVALID)
        if isinstance(value, str):
            if (
                not value
                or len(value) != 64
                or any(ch not in "0123456789abcdef" for ch in value.lower())
            ):
                raise OnlyWhenApproveError(PROPOSAL_SEAL_STRUCTURALLY_INVALID)
    for key in ("proposal_revision", "contract_version"):
        if key not in seal_doc:
            raise OnlyWhenApproveError(PROPOSAL_SEAL_STRUCTURALLY_INVALID)
        number = seal_doc.get(key)
        if _container_or_none(number):
            raise OnlyWhenApproveError(PROPOSAL_SEAL_STRUCTURALLY_INVALID)
        if isinstance(number, str) and not number:
            raise OnlyWhenApproveError(PROPOSAL_SEAL_STRUCTURALLY_INVALID)


def _assert_proposal_matches_approval_bound_seal(
    parsed: Proposal,
    binding: BudgetApproveBinding,
    *,
    seal_doc: Mapping[str, Any],
) -> str:
    """Compare caller proposal to the approval-bound seal (amount-free).

    The seal document derived from the single read of seal *bytes* (under
    contract source roots, covered by approval ``source_hash``) is
    authoritative — not the caller-supplied ``BudgetApproveBinding`` fields
    alone. Returns the embedded canonical ``proposal_seal_sha256`` field from
    ``seal_doc`` after checks. Failures never echo money literals and never
    set ``__cause__`` / ``__context__``. Disk JSON values must match expected
    types exactly (``type is int`` / ``type is str``) before equality — bare
    ``!=`` would admit ``1.0`` / ``True`` for int fields.
    """
    if not _exact_str_eq(binding.proposal_id, parsed.proposal_id):
        raise OnlyWhenApproveError("binding proposal_id mismatch")
    if not _exact_int_eq(binding.proposal_revision, parsed.revision):
        raise OnlyWhenApproveError(
            "binding proposal_revision mismatch; revision bump requires fresh review"
        )

    # Corrupt stored evidence (malformed fields) is distinct from a changed
    # caller proposal; Activity maps this token to reconciliation.
    _assert_proposal_seal_fields_structurally_valid(seal_doc)

    expected = proposal_seal_document(parsed)
    seal_digest = proposal_seal_sha256(parsed)
    disk_digest_raw = seal_doc.get("proposal_seal_sha256")
    if type(disk_digest_raw) is not str:
        raise OnlyWhenApproveError(
            "approval-bound proposal seal proposal_seal_sha256 type mismatch"
        )
    disk_digest = disk_digest_raw.lower()
    if not disk_digest:
        raise OnlyWhenApproveError(
            "approval-bound proposal seal missing proposal_seal_sha256"
        )

    # Field-level checks against the approval-bound disk seal (not binding).
    if not _exact_str_eq(seal_doc.get("proposal_id"), expected["proposal_id"]):
        raise OnlyWhenApproveError(
            "proposal_id does not match sealed approved proposal"
        )
    if not _exact_int_eq(
        seal_doc.get("proposal_revision"), expected["proposal_revision"]
    ):
        raise OnlyWhenApproveError(
            "proposal_revision does not match sealed approved proposal"
        )
    if not _exact_int_eq(
        seal_doc.get("contract_version"), expected["contract_version"]
    ):
        raise OnlyWhenApproveError(
            "proposal contract_version does not match sealed approved proposal"
        )
    if not _exact_str_eq(seal_doc.get("operation"), expected["operation"]):
        raise OnlyWhenApproveError(
            "proposal operation does not match sealed approved proposal"
        )
    if not _exact_str_eq(seal_doc.get("target_path"), expected["target_path"]):
        raise OnlyWhenApproveError(
            "proposal target.path does not match sealed approved proposal"
        )
    if not _exact_str_eq(
        seal_doc.get("target_sha256"),
        expected["target_sha256"],
        casefold=True,
    ):
        raise OnlyWhenApproveError(
            "proposal target.sha256 does not match sealed approved proposal"
        )
    if not _exact_str_eq(
        seal_doc.get("canonical_arguments_sha256"),
        expected["canonical_arguments_sha256"],
        casefold=True,
    ):
        raise OnlyWhenApproveError(
            "proposal money fields do not match sealed approved proposal"
        )
    if not _exact_str_eq(
        seal_doc.get("proposal_canonical_sha256"),
        expected["proposal_canonical_sha256"],
        casefold=True,
    ):
        raise OnlyWhenApproveError(
            "proposal canonical digest does not match sealed approved proposal"
        )

    # Full seal-document digest must match disk (covers combined rewrites).
    if not _exact_str_eq(seal_digest, disk_digest, casefold=True):
        raise OnlyWhenApproveError(
            "proposal does not match approval-bound proposal seal; refuse execution"
        )

    # Binding seal claim must also equal the approval-bound digest (forge refuse).
    if not _exact_str_eq(binding.proposal_seal_sha256, disk_digest, casefold=True):
        raise OnlyWhenApproveError(
            "binding proposal seal does not match approval-bound seal; "
            "refuse forged binding"
        )
    return disk_digest


def _authorize_binding_context(
    workspace: Union[Path, str],
    binding: BudgetApproveBinding,
    proposal: Union[Proposal, Mapping[str, Any]],
    *,
    now_unix: int,
) -> tuple[Path, Contract, Path, Proposal, int, str]:
    """Shared auth gate for run and promote-only resume (no new approval).

    Requires a chained, non-expired approval whose ``confirm_channel`` matches
    the prepare-recorded local TTY method (engine ``approval_is_valid`` plus
    ``_assert_approval_matches_prepare_channel``). Returns
    ``verified_seal_bytes_sha256`` — digest of the seal file bytes read exactly
    once for this authorization (assert + audit identity).
    """
    if not isinstance(binding, BudgetApproveBinding):
        raise OnlyWhenApproveError("binding must be a BudgetApproveBinding")
    clock = _require_unix_clock(now_unix)
    parsed = _parse_proposal_arg(proposal)

    # Inclusive expiry: now >= expires_at is expired (engine approval_is_valid).
    if clock >= binding.expires_at_unix or clock >= parsed.expires_at_unix:
        raise OnlyWhenApproveError("proposal/binding expired; refuse execution")

    if not authorization_reference_valid(
        binding.authorization_reference,
        parsed,
        contract_hash=binding.contract_hash,
        now_unix=clock,
    ):
        raise OnlyWhenApproveError(
            "authorization reference no longer valid for this proposal/contract"
        )

    ws = resolve_workspace(workspace)
    contract_path = ws / DEFAULT_CONTRACT_RELPATH
    if not contract_path.is_file():
        raise OnlyWhenApproveError("pinned contract missing; prepare binding first")
    # Path-free: load_contract wraps PermissionError into ContractError with paths.
    contract_load_failure: Optional[OnlyWhenApproveError] = None
    try:
        contract = load_contract(contract_path)
    except (OSError, ContractError):
        contract_load_failure = OnlyWhenApproveError(
            "pinned contract unreadable or invalid; refuse execution (live unchanged)"
        )
    if contract_load_failure is not None:
        raise contract_load_failure
    if contract.contract_hash != binding.contract_hash:
        raise OnlyWhenApproveError(
            "contract hash changed since binding; refuse stale authorization"
        )
    # Approval binds contract_hash + source_hash; seal lives under source roots.
    # Pin confirm_channel to prepare-recorded local TTY (not remote confirm).
    _require_valid_approval(
        ws,
        contract,
        now_unix=clock,
        expected_confirm_channel=binding.approval_method,
    )
    # Single read: assert + recorded audit digest both come from these bytes.
    _seal_raw, seal_doc, verified_seal_bytes_sha256 = (
        _read_approval_bound_proposal_seal(ws)
    )
    _assert_proposal_matches_approval_bound_seal(
        parsed, binding, seal_doc=seal_doc
    )
    return ws, contract, contract_path, parsed, clock, verified_seal_bytes_sha256


def _ensure_contract_postflight(
    workspace: Path,
    contract: Contract,
    contract_path: Path,
) -> None:
    """Run contract postflight when phase is completed; honor postflighted."""
    state_dir = run_state_dir(workspace, contract.campaign_id, contract.run_id)
    state_load_failure: Optional[OnlyWhenApproveError] = None
    state: Any = None
    try:
        state = load_state(state_dir)
    except (
        OSError,
        PathEscapeError,
        ValueError,
        TypeError,
        AttributeError,
        json.JSONDecodeError,
        OverflowError,
        RecursionError,
        KeyError,
    ):
        state_load_failure = OnlyWhenApproveError(
            "run state unreadable or invalid; refuse promote"
        )
    if state_load_failure is not None:
        raise state_load_failure
    if not isinstance(state, dict):
        raise OnlyWhenApproveError(
            "run state must be a JSON object; refuse promote"
        )
    phase = state.get("phase")
    if phase == "postflighted":
        return
    if phase != "completed":
        raise OnlyWhenApproveError(
            "promote requires completed or postflighted run"
        )
    # Amount-free: PostflightError text embeds expected/got money literals
    # (json_equals). Raise a fixed message outside the except block so
    # __cause__ / __context__ stay unset (``raise … from None`` alone is not
    # enough when context would otherwise leak).
    postflight_failure: Optional[OnlyWhenApproveError] = None
    try:
        postflight(contract_path=contract_path, workspace=workspace)
    except PostflightError:
        postflight_failure = OnlyWhenApproveError("contract postflight refused")
    if postflight_failure is not None:
        raise postflight_failure


def _assert_before_fixture_untouched(
    workspace: Path, *, byte_limit: int
) -> None:
    before_path = workspace / DEFAULT_BUDGET_BEFORE_RELPATH
    if not before_path.is_file():
        return
    before_doc = load_budget_document_nofollow(
        workspace, DEFAULT_BUDGET_BEFORE_RELPATH, byte_limit=byte_limit
    )
    if (
        before_doc.planned_annual_total_eur
        != handoff_subscriptions_limit_patch().planned_annual_total_eur_before
    ):
        raise OnlyWhenApproveError(
            "before fixture mutated during authorized run (fail closed)"
        )


def _finalize_promoted_result(
    *,
    parsed: Proposal,
    binding: BudgetApproveBinding,
    workspace: Path,
    byte_limit: int,
    preflight_ok: bool,
    run_ok: bool,
) -> AuthorizedRunResult:
    finalize_parse_failure: Optional[OnlyWhenApproveError] = None
    try:
        live_doc = load_budget_document_nofollow(
            workspace, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
        )
        after_doc = load_budget_document_nofollow(
            workspace, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
        )
    except OnlyWhenBudgetError:
        # Amount-free: never echo budget/Decimal money via str(exc)/cause.
        finalize_parse_failure = OnlyWhenApproveError(
            "budget documents failed validation after promote; refuse result"
        )
        live_doc = None  # type: ignore[assignment]
        after_doc = None  # type: ignore[assignment]
    if finalize_parse_failure is not None:
        raise finalize_parse_failure
    if not budget_documents_financially_equal(live_doc, after_doc):
        raise OnlyWhenApproveError(
            "authorized promote completed but live budget does not financially "
            "match expected after document"
        )
    _assert_before_fixture_untouched(workspace, byte_limit=byte_limit)
    return AuthorizedRunResult(
        schema_version=CURRENT_APPROVE_BIND_SCHEMA_VERSION,
        proposal_id=parsed.proposal_id,
        contract_hash=binding.contract_hash,
        live_budget_relpath=DEFAULT_LIVE_BUDGET_RELPATH,
        matches_expected_after=True,
        preflight_ok=preflight_ok,
        run_ok=run_ok,
        promoted=True,
        contract_version=CURRENT_CONTRACT_VERSION,
    )


def run_budget_patch_after_approval(
    workspace: Union[Path, str],
    binding: BudgetApproveBinding,
    proposal: Union[Proposal, Mapping[str, Any]],
    *,
    now_unix: int,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> AuthorizedRunResult:
    """Run ``preflight`` → ``run`` → ``postflight``, then promote under lease.

    Never calls ``approve``. Never types ``APPROVE``. Planted ``approval.json``
    without a matching chained event cannot launch. Settled approval must also
    pass the local-TTY ``confirm_channel`` pin (``remote_human_confirm``
    cannot authorize). Live ``budget.json`` is replaced only after postflight
    and under-lease validation of the exact applied bytes (no re-read path).
    """
    (
        ws,
        contract,
        contract_path,
        parsed,
        clock,
        verified_seal_bytes_sha256,
    ) = _authorize_binding_context(
        workspace, binding, proposal, now_unix=now_unix
    )

    # Live must still be the authorized before-state before run/promote.
    live_read_failure: Optional[OnlyWhenApproveError] = None
    try:
        live_before_run = read_workspace_relpath_bytes(
            ws, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
        )
    except (OnlyWhenSnapshotError, OSError):
        live_read_failure = OnlyWhenApproveError(
            "live budget unreadable; refuse execution (live unchanged)"
        )
    if live_read_failure is not None:
        raise live_read_failure
    if _sha256_hex(live_before_run) != binding.live_input_sha256.lower():
        raise OnlyWhenApproveError(
            "live budget no longer matches authorized input digest; refuse run"
        )

    # Amount-free: PreflightError / ApprovalError text can embed raw values
    # from public inputs. Raise a fixed message outside the except block so
    # __cause__ / __context__ stay unset (same pattern as postflight).
    preflight_run_failure: Optional[OnlyWhenApproveError] = None
    try:
        preflight(contract_path=contract_path, workspace=ws, now=float(clock))
        run_contract(contract_path=contract_path, workspace=ws, now=float(clock))
    except (PreflightError, ApprovalError):
        preflight_run_failure = OnlyWhenApproveError(
            "contract preflight or run refused; refuse execution (live unchanged)"
        )
    if preflight_run_failure is not None:
        raise preflight_run_failure

    # Contract postflight (json_equals / source_unchanged) before any live replace.
    _ensure_contract_postflight(ws, contract, contract_path)

    # Promote: dirfd read → validate → bind → write exact validated bytes.
    _promote_under_lease(
        ws,
        binding,
        contract,
        parsed,
        now_unix=clock,
        byte_limit=byte_limit,
        expected_seal_bytes_sha256=verified_seal_bytes_sha256,
    )

    return _finalize_promoted_result(
        parsed=parsed,
        binding=binding,
        workspace=ws,
        byte_limit=byte_limit,
        preflight_ok=True,
        run_ok=True,
    )


def promote_authorized_budget_patch(
    workspace: Union[Path, str],
    binding: BudgetApproveBinding,
    proposal: Union[Proposal, Mapping[str, Any]],
    *,
    now_unix: int,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> AuthorizedRunResult:
    """Promote-only resume after ``run`` reached ``completed`` / ``postflighted``.

    Needs no new approval document, but the existing approval must still pass
    ``approval_is_valid`` (TTL / chain) and the local-TTY ``confirm_channel``
    pin (``_assert_approval_matches_prepare_channel`` under lease via
    ``_require_valid_approval``). Consume-once is event-log gated: refuses
    when a chained ``promote_completed`` already exists and live diverges from
    the recorded after-state (including after a live-file revert). When live
    already matches that after-state digest, resume is an idempotent success.
    Re-verifies under lease that the approved run completed, the applied bytes
    match the bound digest, and the live file still equals the authorized
    before digest when a fresh promote is still required.
    """
    (
        ws,
        contract,
        contract_path,
        parsed,
        clock,
        verified_seal_bytes_sha256,
    ) = _authorize_binding_context(
        workspace, binding, proposal, now_unix=now_unix
    )

    state_dir = run_state_dir(ws, contract.campaign_id, contract.run_id)
    state_load_failure: Optional[OnlyWhenApproveError] = None
    state: Any = None
    try:
        state = load_state(state_dir)
    except (
        OSError,
        PathEscapeError,
        ValueError,
        TypeError,
        AttributeError,
        json.JSONDecodeError,
        OverflowError,
        RecursionError,
        KeyError,
    ):
        state_load_failure = OnlyWhenApproveError(
            "run state unreadable or invalid; refuse promote"
        )
    if state_load_failure is not None:
        raise state_load_failure
    if not isinstance(state, dict):
        raise OnlyWhenApproveError(
            "run state must be a JSON object; refuse promote"
        )
    phase = state.get("phase")
    if phase not in {"completed", "postflighted"}:
        raise OnlyWhenApproveError(
            "promote resume requires completed or postflighted run"
        )

    # Honor or run contract postflight before promote.
    _ensure_contract_postflight(ws, contract, contract_path)

    # Under lease: TTL/chain + local-TTY channel + consume-once + validate + write.
    _promote_under_lease(
        ws,
        binding,
        contract,
        parsed,
        now_unix=clock,
        byte_limit=byte_limit,
        expected_seal_bytes_sha256=verified_seal_bytes_sha256,
    )

    return _finalize_promoted_result(
        parsed=parsed,
        binding=binding,
        workspace=ws,
        byte_limit=byte_limit,
        preflight_ok=True,
        run_ok=True,
    )
