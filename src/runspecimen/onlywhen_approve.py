"""OnlyWhen OW-M1-07 — bind budget proposal to existing approve lifecycle.

Dry integration: generate a pinned RunSpecimen contract for the handoff typed
budget patch, surface the exact ``runspecimen approve …`` command, document the
human TTY step, and automate **only** ``preflight`` → ``run`` after a
human-created approval.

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
dir fsync). Every promote path re-checks ``approval_is_valid`` (TTL / chain).
Promote is **at most once** per authorization with the hash-chained event
log as the trust anchor (same model as approvals): under the lease, after
validation, append a durable ``promote_started`` event **before** any live
mutation; then rename + fsyncs; then append ``promote_completed``. A receipt
file is only a derived convenience and never authorizes anything. If
``promote_started`` exists without ``promote_completed`` and live already
equals the bound after-state, recovery appends ``promote_completed`` only
(no mutation). If live is still before (or anything else) after
``promote_started``, refuse and require a fresh human approval — never
re-apply. ``promote_authorized_budget_patch`` is the promote-only resume
seam after ``run`` reaches ``completed`` / ``postflighted`` (no new
approval document; still requires a non-expired approval).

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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from runspecimen.approve import (
    APPROVAL_CONTRACT_HASH_MISMATCH,
    APPROVAL_EVENT_MISMATCH,
    APPROVAL_EXPIRED,
    APPROVAL_RUN_IDENTITY_MISMATCH,
    APPROVAL_SOURCE_HASH_MISMATCH,
    CONFIRM_PHRASE,
    PLANTED_OR_EDITED_APPROVAL,
    approval_is_valid,
    approval_matches_latest_event,
    latest_approval_event,
    load_approval,
)
from runspecimen.atomic import atomic_write_bytes, atomic_write_json
from runspecimen.contract import Contract, load_contract
from runspecimen.errors import (
    ApprovalError,
    LeaseError,
    PathEscapeError,
    PostflightError,
    PreflightError,
    RunSpecimenError,
)
from runspecimen.events import EventLog
from runspecimen.hashutil import hash_source
from runspecimen.lease import hold_workspace_lease
from runspecimen.onlywhen_budget import (
    DEFAULT_BUDGET_AFTER_RELPATH,
    DEFAULT_BUDGET_BEFORE_RELPATH,
    APPROVAL_METHOD_LOCAL_TTY,
    HANDOFF_ANNUAL_EUR_AFTER,
    HANDOFF_CATEGORY_ID,
    HANDOFF_LIMIT_EUR_AFTER,
    OnlyWhenBudgetError,
    TypedBudgetPatch,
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
from runspecimen.paths import ensure_dir, resolve_workspace, run_state_dir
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
# Engine asserted output (outside source roots). Promoted to live after run.
DEFAULT_APPLIED_OUTPUT_RELPATH = "onlywhen/applied/budget-applied.json"
DEFAULT_APPLIED_DIGEST_RELPATH = "onlywhen/applied/budget-applied.bound-sha256"
DEFAULT_LIVE_BUDGET_RELPATH = "budget.json"

_PROMOTE_TEMP_LEAF = ".budget.json.onlywhen-promote"
_APPLIED_DIGEST_LEAF = "budget-applied.bound-sha256"
_APPLIED_OUTPUT_LEAF = "budget-applied.json"
_APPLIED_DIR_PARTS: tuple[str, ...] = ("onlywhen", "applied")
PROMOTE_RECEIPT_FILENAME = "budget-promote.receipt.json"
PROMOTE_STARTED_EVENT = "promote_started"
PROMOTE_COMPLETED_EVENT = "promote_completed"
# Legacy single-shot event from earlier M1-07 revisions (still refuse if present).
PROMOTE_LEGACY_EVENT = "onlywhen_budget_promoted"
SCHEMA_KIND_PROMOTE_RECEIPT = "onlywhen.budget_promote_receipt"

EXECUTOR_IDENTITY = "onlywhen.typed-budget-patch.v1"
DEFAULT_CAMPAIGN_ID = "onlywhen-budget"
DEFAULT_RUN_ID = "budget-patch-r1"
PINNED_AUTH_RESOURCE_IDS: tuple[str, ...] = ("budget-json",)
PINNED_AUTH_POLICY_REVISION = f"{FIRST_POLICY_PACK_ID}:{FIRST_POLICY_PACK_REVISION}"

# Fixed human-step prose (not agent-authored). Display only — does not settle.
HUMAN_APPROVE_STEPS: tuple[str, ...] = (
    "Open a real Terminal or PTY on this Mac (not a pipe, script, or agent).",
    "Run the exact command shown on the proposal / binding card.",
    f"When prompted, type {CONFIRM_PHRASE} exactly. Agents must never type or "
    f"pipe {CONFIRM_PHRASE} and must never pass --human-invoked.",
    "After approval settles, OnlyWhen may automate preflight then run for this "
    "contract. The dashboard stays read-only and cannot approve through "
    "the app.",
)

# Prepare-time disk writers only (never the live budget target).
_PINNED_PREPARE_WRITE_RELPATHS: frozenset[str] = frozenset(
    {
        DEFAULT_CONTRACT_RELPATH,
        DEFAULT_PATCH_RELPATH,
        DEFAULT_EXECUTOR_RELPATH,
        DEFAULT_LIVE_INPUT_RELPATH,
    }
)

_PROTECTED_READ_ONLY_RELPATHS: frozenset[str] = frozenset(
    {
        DEFAULT_BUDGET_BEFORE_RELPATH,
        DEFAULT_BUDGET_AFTER_RELPATH,
    }
)

# Reviewed executor template. Writes the pinned applied output (not live).
_REVIEWED_EXECUTOR_SOURCE = '''\
"""Reviewed OnlyWhen typed-budget-patch executor (OW-M1-07).

Reads the immutable patch + live-budget input under onlywhen/bindings/ and
writes the pinned applied output under onlywhen/applied/. Does not touch
budget.json (promotion is post-approval under lease). Not an approve path.
"""
from __future__ import annotations

import json
import os
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path

PATCH_RELPATH = "onlywhen/bindings/typed-budget-patch.json"
INPUT_RELPATH = "onlywhen/bindings/live-budget-input.json"
APPLIED_RELPATH = "onlywhen/applied/budget-applied.json"
HANDOFF_LIMIT_BEFORE = Decimal("35.00")
HANDOFF_LIMIT_AFTER = Decimal("40.00")
HANDOFF_ANNUAL_BEFORE = Decimal("1200.00")
HANDOFF_ANNUAL_AFTER = Decimal("1205.00")


def _money(value: object, label: str) -> Decimal:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise SystemExit(f"{label} is not a decimal money amount") from exc
    if amount != amount.quantize(Decimal("0.01")):
        raise SystemExit(f"{label} must have at most two decimal places")
    return amount


def _atomic_write_json(path: Path, payload: dict) -> None:
    text = json.dumps(payload, indent=2, sort_keys=False) + "\\n"
    data = text.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def main() -> None:
    patch_path = Path(PATCH_RELPATH)
    input_path = Path(INPUT_RELPATH)
    applied_path = Path(APPLIED_RELPATH)
    if not patch_path.is_file() or patch_path.is_symlink():
        raise SystemExit("immutable patch input missing or is a symlink")
    if not input_path.is_file() or input_path.is_symlink():
        raise SystemExit("immutable live-budget input missing or is a symlink")
    if applied_path.exists() or applied_path.is_symlink():
        raise SystemExit(
            "applied output already exists; engine refuses overwrite"
        )

    patch = json.loads(patch_path.read_text(encoding="utf-8"))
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

    doc = json.loads(input_path.read_text(encoding="utf-8"))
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
    _atomic_write_json(applied_path, doc)
    print("onlywhen.typed-budget-patch.v1 applied")


if __name__ == "__main__":
    main()
'''


# Structured refuse codes for Activity / callers (map on ``.code``, not text).
REFUSE_CODE_AWAITING_AUTH = "awaiting_auth"
REFUSE_CODE_EXPIRED = "expired"
REFUSE_CODE_CONFLICTED = "conflicted"
REFUSE_CODE_OUTCOME_UNKNOWN = "outcome_unknown"
REFUSE_CODE_FAILED = "failed"

_REFUSE_CODES = frozenset(
    {
        REFUSE_CODE_AWAITING_AUTH,
        REFUSE_CODE_EXPIRED,
        REFUSE_CODE_CONFLICTED,
        REFUSE_CODE_OUTCOME_UNKNOWN,
        REFUSE_CODE_FAILED,
    }
)

# Engine approval_is_valid / chain reasons → refuse codes.
# Keys are the shared constants from ``runspecimen.approve`` (same objects
# returned at the raise / return sites — wording drift fails at import/test).
_APPROVAL_REASON_REFUSE_CODES: dict[str, str] = {
    PLANTED_OR_EDITED_APPROVAL: REFUSE_CODE_CONFLICTED,
    APPROVAL_EVENT_MISMATCH: REFUSE_CODE_CONFLICTED,
    APPROVAL_CONTRACT_HASH_MISMATCH: REFUSE_CODE_CONFLICTED,
    APPROVAL_SOURCE_HASH_MISMATCH: REFUSE_CODE_CONFLICTED,
    APPROVAL_RUN_IDENTITY_MISMATCH: REFUSE_CODE_CONFLICTED,
    APPROVAL_EXPIRED: REFUSE_CODE_EXPIRED,
}

# Public set of engine reason strings the refuse table keys on (tests pin this).
ENGINE_APPROVAL_REFUSE_REASONS: frozenset[str] = frozenset(
    _APPROVAL_REASON_REFUSE_CODES
)


class OnlyWhenApproveError(RunSpecimenError):
    """OnlyWhen approve-binding input or gate failed (fail closed).

    ``code`` is a structured refuse token from ``REFUSE_CODE_*`` (or ``None``
    for legacy/unclassified raises). Activity maps promote-lookup failures on
    ``code``, never on message substrings.
    """

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code is not None and code not in _REFUSE_CODES:
            raise ValueError(f"unknown OnlyWhenApproveError code: {code!r}")
        self.code = code


def _refuse(message: str, code: str) -> OnlyWhenApproveError:
    """Build a coded OnlyWhenApproveError (Activity maps on ``code``)."""
    return OnlyWhenApproveError(message, code=code)


def _refuse_code_for_approval_reason(reason: str) -> str:
    return _APPROVAL_REASON_REFUSE_CODES.get(reason, REFUSE_CODE_FAILED)


@dataclass(frozen=True)
class BudgetApproveBinding:
    """Contract + exact TTY approve command for one proposal revision.

    Displaying this object or its command does **not** settle approval and does
    **not** mark Activity verified.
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
    expected_after_sha256: str
    authorization_reference: AuthorizationReference
    contract_version: int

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
            "expected_after_sha256": self.expected_after_sha256,
            "authorization_reference": self.authorization_reference.to_dict(),
            "contract_version": self.contract_version,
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
    "DEFAULT_RUN_ID",
    "ENGINE_APPROVAL_REFUSE_REASONS",
    "EXECUTOR_IDENTITY",
    "HUMAN_APPROVE_STEPS",
    "OnlyWhenApproveError",
    "PINNED_AUTH_POLICY_REVISION",
    "PINNED_AUTH_RESOURCE_IDS",
    "PLANTED_OR_EDITED_APPROVAL",
    "PROMOTE_COMPLETED_EVENT",
    "PROMOTE_LEGACY_EVENT",
    "PROMOTE_RECEIPT_FILENAME",
    "PROMOTE_STARTED_EVENT",
    "REFUSE_CODE_AWAITING_AUTH",
    "REFUSE_CODE_CONFLICTED",
    "REFUSE_CODE_EXPIRED",
    "REFUSE_CODE_FAILED",
    "REFUSE_CODE_OUTCOME_UNKNOWN",
    "SCHEMA_KIND_APPROVE_BINDING",
    "SCHEMA_KIND_PROMOTE_RECEIPT",
    "format_tty_approve_command",
    "lookup_promote_events_for_binding",
    "prepare_budget_approve_binding",
    "promote_authorized_budget_patch",
    "run_budget_patch_after_approval",
]


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _expected_applied_bytes_from_live(live_bytes: bytes) -> bytes:
    """Predict pinned applied output bytes (same mutation as the reviewed executor)."""
    try:
        doc = json.loads(live_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OnlyWhenApproveError(
            f"cannot derive expected after digest from live budget: {exc}"
        ) from exc
    if not isinstance(doc, dict):
        raise OnlyWhenApproveError(
            "live budget must be a JSON object to derive expected after digest"
        )
    categories = doc.get("categories")
    if not isinstance(categories, list):
        raise OnlyWhenApproveError(
            "live budget categories must be a list to derive expected after digest"
        )
    updated: list[Any] = []
    found = False
    for entry in categories:
        if not isinstance(entry, dict):
            raise OnlyWhenApproveError(
                "live budget category entry must be an object to derive "
                "expected after digest"
            )
        item = dict(entry)
        if item.get("id") == HANDOFF_CATEGORY_ID:
            item["limit_eur"] = f"{HANDOFF_LIMIT_EUR_AFTER:.2f}"
            found = True
        updated.append(item)
    if not found:
        raise OnlyWhenApproveError(
            f"{HANDOFF_CATEGORY_ID!r} category missing; cannot derive "
            "expected after digest"
        )
    doc["categories"] = updated
    doc["planned_annual_total_eur"] = f"{HANDOFF_ANNUAL_EUR_AFTER:.2f}"
    return (json.dumps(doc, indent=2, sort_keys=False) + "\n").encode("utf-8")


def _require_unix_clock(value: Any, label: str = "now_unix") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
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


def _assert_prepare_write_destination_safe(workspace: Path, relpath: str) -> Path:
    """Refuse prepare-time writes that alias protected before/after fixtures."""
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
    dest = workspace / relpath
    ensure_dir(dest.parent)
    try:
        assert_proposal_target_path_safe(workspace, relpath, must_exist=False)
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenApproveError(f"path safety refused: {exc}") from exc

    resolved = dest.resolve()
    for protected in _PROTECTED_READ_ONLY_RELPATHS:
        protected_path = workspace / protected
        if not protected_path.exists():
            continue
        try:
            if resolved.samefile(protected_path):
                raise OnlyWhenApproveError(
                    f"write destination {relpath!r} aliases protected path "
                    f"{protected!r} (realpath/inode/hardlink)"
                )
        except OSError:
            continue
    return resolved


def _atomic_write_pinned_bytes(workspace: Path, relpath: str, data: bytes) -> Path:
    dest = _assert_prepare_write_destination_safe(workspace, relpath)
    try:
        atomic_write_bytes(dest, data)
    except PathEscapeError as exc:
        raise OnlyWhenApproveError(f"pinned write refused: {exc}") from exc
    _assert_prepare_write_destination_safe(workspace, relpath)
    return dest


def _atomic_write_pinned_json(
    workspace: Path, relpath: str, payload: Mapping[str, Any]
) -> Path:
    text = json.dumps(dict(payload), indent=2, sort_keys=False) + "\n"
    return _atomic_write_pinned_bytes(workspace, relpath, text.encode("utf-8"))


def format_tty_approve_command(
    *,
    workspace: Path | str,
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
    try:
        contract_abs.relative_to(ws)
    except ValueError as exc:
        raise OnlyWhenApproveError("contract path escapes workspace") from exc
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
        try:
            existing = read_workspace_relpath_bytes(
                workspace, input_rel, byte_limit=byte_limit
            )
        except OnlyWhenSnapshotError as exc:
            raise OnlyWhenApproveError(f"path safety refused: {exc}") from exc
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
    try:
        info = os.stat(leaf_name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise OnlyWhenApproveError(
            f"cannot inspect promote temp leaf {leaf_name!r}: {exc}"
        ) from exc
    if stat.S_ISLNK(info.st_mode):
        raise OnlyWhenApproveError(
            f"refusing symlink promote temp leaf {leaf_name!r}"
        )
    if not stat.S_ISREG(info.st_mode):
        raise OnlyWhenApproveError(
            f"refusing non-regular promote temp leaf {leaf_name!r}"
        )
    try:
        _snaps._unlink_verified_via_dirfd(
            parent_fd,
            leaf_name,
            info.st_dev,
            info.st_ino,
            label=leaf_name,
        )
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenApproveError(f"promote temp cleanup refused: {exc}") from exc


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
    try:
        with _snaps._held_dir_walk(
            workspace, dir_parts, create=False, label=label
        ) as (parent_fd, _parent_path):
            try:
                fd = _snaps._open_leaf_readonly(
                    parent_fd, leaf_name, path_label=path_label
                )
            except OnlyWhenSnapshotError as exc:
                raise OnlyWhenApproveError(
                    f"{label} unreadable: {exc}"
                ) from exc
            try:
                _snaps._assert_regular_fd_safe(
                    fd, path_label, allow_hardlink=False
                )
                return _snaps._read_fd_bounded(
                    fd, byte_limit=byte_limit, path_label=path_label
                )
            finally:
                _snaps._close_quiet(fd)
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenApproveError(f"{label} path refused: {exc}") from exc


def _validate_applied_bytes(
    applied_bytes: bytes,
    *,
    workspace: Path,
    binding: BudgetApproveBinding,
    byte_limit: int,
) -> None:
    """Validate applied payload before any live replace (fail closed)."""
    try:
        applied_doc = parse_budget_document(
            json.loads(applied_bytes.decode("utf-8"))
        )
        after_doc = load_budget_document_nofollow(
            workspace, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
        )
    except (OnlyWhenBudgetError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise OnlyWhenApproveError(
            f"applied output failed validation: {exc}"
        ) from exc
    if not budget_documents_financially_equal(applied_doc, after_doc):
        raise OnlyWhenApproveError(
            "applied output does not financially match expected after-state; "
            "refuse promote (live unchanged)"
        )
    # Bind to authorized before digest: applied must be the handoff patch of that before.
    try:
        input_doc = load_budget_document_nofollow(
            workspace, DEFAULT_LIVE_INPUT_RELPATH, byte_limit=byte_limit
        )
    except OnlyWhenBudgetError as exc:
        raise OnlyWhenApproveError(f"live-budget input unreadable: {exc}") from exc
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


def _applied_bind_payload(
    applied_bytes: bytes, binding: BudgetApproveBinding
) -> dict[str, Any]:
    """Canonical bind record: applied digest + proposal/contract/before digests."""
    return {
        "schema_kind": "onlywhen.budget_applied_bind",
        "schema_version": 1,
        "applied_sha256": _sha256_hex(applied_bytes),
        "contract_hash": binding.contract_hash.lower(),
        "proposal_id": binding.proposal_id,
        "proposal_revision": binding.proposal_revision,
        "live_input_sha256": binding.live_input_sha256.lower(),
    }


def _bind_or_verify_applied_digest(
    applied_parent_fd: int,
    applied_bytes: bytes,
    *,
    workspace: Path,
    binding: BudgetApproveBinding,
    require_existing: bool = False,
) -> str:
    """Bind applied digest under the applied dirfd, or verify an existing bind."""
    expected = _applied_bind_payload(applied_bytes, binding)
    digest = expected["applied_sha256"]
    digest_label = workspace.joinpath(*_APPLIED_DIR_PARTS, _APPLIED_DIGEST_LEAF)
    try:
        existing_info = os.stat(
            _APPLIED_DIGEST_LEAF, dir_fd=applied_parent_fd, follow_symlinks=False
        )
    except FileNotFoundError:
        existing_info = None
    except OSError as exc:
        raise OnlyWhenApproveError(
            f"cannot inspect applied digest bind: {exc}"
        ) from exc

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
        try:
            bound = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OnlyWhenApproveError(
                f"applied digest bind is not valid JSON: {exc}"
            ) from exc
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
        return digest

    if require_existing:
        raise OnlyWhenApproveError(
            "applied digest bind missing; refuse promote resume without a "
            "prior validated bind"
        )

    payload = (json.dumps(expected, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    try:
        fd = _snaps._create_leaf_exclusive(
            applied_parent_fd, _APPLIED_DIGEST_LEAF, path_label=digest_label
        )
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenApproveError(
            f"cannot bind applied digest: {exc}"
        ) from exc
    try:
        _write_all_fsync(fd, payload)
    finally:
        _snaps._close_quiet(fd)
    return digest


def _promote_receipt_path(state_dir: Path) -> Path:
    return state_dir / PROMOTE_RECEIPT_FILENAME


def _promote_auth_body(
    *,
    binding: BudgetApproveBinding,
    contract: Contract,
    approval_event_hash: str,
    before_digest: str,
    after_digest: str,
) -> dict[str, Any]:
    """Fields that bind a promote event to one authorization."""
    return {
        "campaign_id": contract.campaign_id,
        "run_id": contract.run_id,
        "approval_event_hash": approval_event_hash,
        "proposal_id": binding.proposal_id,
        "proposal_revision": binding.proposal_revision,
        "contract_hash": binding.contract_hash.lower(),
        "before_digest": before_digest.lower(),
        "after_digest": after_digest.lower(),
    }


def _promote_body_matches_auth(
    body: Mapping[str, Any],
    *,
    binding: BudgetApproveBinding,
    contract: Contract,
    approval_event_hash: str,
) -> bool:
    """Full authorization match including before/after digests (fail closed)."""
    return (
        body.get("campaign_id") == contract.campaign_id
        and body.get("run_id") == contract.run_id
        and body.get("approval_event_hash") == approval_event_hash
        and body.get("proposal_id") == binding.proposal_id
        and body.get("proposal_revision") == binding.proposal_revision
        and str(body.get("contract_hash", "")).lower()
        == binding.contract_hash.lower()
        and str(body.get("before_digest", "")).lower()
        == binding.live_input_sha256.lower()
        and str(body.get("after_digest", "")).lower()
        == binding.expected_after_sha256.lower()
    )


def _verified_event_log(state_dir: Path) -> EventLog:
    log = EventLog.for_state_dir(state_dir)
    if log.path.exists():
        ok, msg = log.verify_chain()
        if not ok:
            raise _refuse(
                f"event log chain invalid before promote: {msg}",
                REFUSE_CODE_OUTCOME_UNKNOWN,
            )
    return log


def _find_promote_events_for_auth(
    state_dir: Path,
    *,
    binding: BudgetApproveBinding,
    contract: Contract,
    approval_event_hash: str,
) -> tuple[Any | None, Any | None]:
    """Return modern (promote_started, promote_completed) for this authorization.

    Legacy ``onlywhen_budget_promoted`` events are ignored for Activity promote
    lookup; only modern ``promote_started`` / ``promote_completed`` count.
    """
    log = _verified_event_log(state_dir)
    if not log.path.exists():
        return None, None
    started = None
    completed = None
    for rec in log.read_all():
        if not isinstance(rec.body, dict):
            continue
        if rec.type == PROMOTE_LEGACY_EVENT:
            # Ignored for Activity promote lookup (modern events only).
            continue
        if not _promote_body_matches_auth(
            rec.body,
            binding=binding,
            contract=contract,
            approval_event_hash=approval_event_hash,
        ):
            continue
        if rec.type == PROMOTE_STARTED_EVENT and started is None:
            started = rec
        elif rec.type == PROMOTE_COMPLETED_EVENT:
            completed = rec
    return started, completed


def lookup_promote_events_for_binding(
    workspace: Path | str,
    binding: BudgetApproveBinding,
    *,
    now_unix: int,
) -> tuple[Any | None, Any | None]:
    """Public read of chained promote_started / promote_completed for a binding.

    Does not mutate disk. Requires a still-valid approval (TTL / chain). Used by
    OW-M1-08 Outcome Check wiring to bind verified Activity to the promote
    events from M1-07. Raises ``OnlyWhenApproveError`` with a ``REFUSE_CODE_*``
    on ``.code`` for Activity mapping.
    """
    if not isinstance(binding, BudgetApproveBinding):
        raise _refuse(
            "binding must be a BudgetApproveBinding", REFUSE_CODE_FAILED
        )
    try:
        clock = _require_unix_clock(now_unix)
    except OnlyWhenApproveError as exc:
        raise _refuse(str(exc), REFUSE_CODE_FAILED) from exc
    ws = resolve_workspace(workspace)
    contract_path = ws / DEFAULT_CONTRACT_RELPATH
    if not contract_path.is_file():
        raise _refuse(
            "pinned contract missing; prepare binding first",
            REFUSE_CODE_FAILED,
        )
    contract = load_contract(contract_path)
    if contract.contract_hash != binding.contract_hash:
        raise _refuse(
            "contract hash changed since binding; refuse stale promote lookup",
            REFUSE_CODE_CONFLICTED,
        )
    _require_valid_approval(ws, contract, now_unix=clock)
    state_dir = run_state_dir(ws, contract.campaign_id, contract.run_id)
    approval_rec = latest_approval_event(state_dir)
    if approval_rec is None:
        raise _refuse(PLANTED_OR_EDITED_APPROVAL, REFUSE_CODE_CONFLICTED)
    return _find_promote_events_for_auth(
        state_dir,
        binding=binding,
        contract=contract,
        approval_event_hash=str(approval_rec.event_hash),
    )


def _write_derived_promote_receipt(
    state_dir: Path,
    body: Mapping[str, Any],
) -> None:
    """Optional convenience mirror of the completed promote. Never authoritative."""
    ensure_dir(state_dir)
    receipt = {
        "schema_kind": SCHEMA_KIND_PROMOTE_RECEIPT,
        "schema_version": CURRENT_APPROVE_BIND_SCHEMA_VERSION,
        **dict(body),
        "live_budget_relpath": DEFAULT_LIVE_BUDGET_RELPATH,
        "applied_output_relpath": DEFAULT_APPLIED_OUTPUT_RELPATH,
        "derived_only": True,
        "authoritative": False,
    }
    atomic_write_json(_promote_receipt_path(state_dir), receipt)


def _append_promote_completed(
    state_dir: Path,
    body: Mapping[str, Any],
) -> None:
    log = EventLog.for_state_dir(state_dir)
    log.append(PROMOTE_COMPLETED_EVENT, dict(body))
    _write_derived_promote_receipt(state_dir, body)


def _recover_or_refuse_started_promote(
    workspace: Path,
    state_dir: Path,
    started_body: Mapping[str, Any],
    *,
    binding: BudgetApproveBinding,
    byte_limit: int,
) -> str:
    """Recovery when ``promote_started`` exists without ``promote_completed``.

    Requires the started body digests to match this binding's pinned before /
    expected-after. If live equals the bound after digest, append
    ``promote_completed`` only. Otherwise refuse — never re-apply; require a
    fresh human approval.
    """
    after_digest = str(started_body.get("after_digest", "")).lower()
    before_digest = str(started_body.get("before_digest", "")).lower()
    if before_digest != binding.live_input_sha256.lower():
        raise OnlyWhenApproveError(
            "promote_started before_digest does not match binding; "
            "refuse recovery (fresh human approval required; live unchanged)"
        )
    if after_digest != binding.expected_after_sha256.lower():
        raise OnlyWhenApproveError(
            "promote_started after_digest does not match binding expected "
            "after; refuse recovery (fresh human approval required; live unchanged)"
        )
    live_now = read_workspace_relpath_bytes(
        workspace, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
    )
    live_digest = _sha256_hex(live_now)
    if after_digest and live_digest == after_digest:
        _append_promote_completed(state_dir, started_body)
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


def _promote_under_lease(
    workspace: Path,
    binding: BudgetApproveBinding,
    contract: Contract,
    *,
    now_unix: int,
    byte_limit: int,
    require_existing_bind: bool = False,
) -> str:
    """Validate, consume via ``promote_started``, mutate, then ``promote_completed``.

    The hash-chained event log is the single source of truth. Receipt files are
    derived only and never authorize. On failure before ``promote_started``,
    live remains at the authorized before-state.
    """
    try:
        with hold_workspace_lease(workspace, holder="onlywhen-budget-promote"):
            state_dir = run_state_dir(
                workspace, contract.campaign_id, contract.run_id
            )
            # Re-check approval TTL / chain under the promote lease.
            _require_valid_approval(workspace, contract, now_unix=now_unix)
            approval_rec = latest_approval_event(state_dir)
            if approval_rec is None:
                raise OnlyWhenApproveError(PLANTED_OR_EDITED_APPROVAL)
            approval_event_hash = str(approval_rec.event_hash)

            started, completed = _find_promote_events_for_auth(
                state_dir,
                binding=binding,
                contract=contract,
                approval_event_hash=approval_event_hash,
            )
            # Receipt presence/absence never authorizes (ignore orphan receipts).

            if completed is not None:
                raise OnlyWhenApproveError(
                    "promote already completed for this authorization "
                    "(chained promote_completed present); refuse replay "
                    "(live unchanged)"
                )

            if started is not None:
                body = started.body if isinstance(started.body, dict) else {}
                return _recover_or_refuse_started_promote(
                    workspace,
                    state_dir,
                    body,
                    binding=binding,
                    byte_limit=byte_limit,
                )

            try:
                assert_proposal_target_path_safe(
                    workspace, DEFAULT_LIVE_BUDGET_RELPATH, must_exist=True
                )
            except OnlyWhenSnapshotError as exc:
                raise OnlyWhenApproveError(
                    f"live budget missing or unsafe at promote: {exc}"
                ) from exc
            live_now = read_workspace_relpath_bytes(
                workspace, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
            )
            live_digest = _sha256_hex(live_now)
            try:
                live_doc = parse_budget_document(
                    json.loads(live_now.decode("utf-8"))
                )
                after_doc = load_budget_document_nofollow(
                    workspace, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
                )
            except (
                OnlyWhenBudgetError,
                json.JSONDecodeError,
                UnicodeDecodeError,
            ) as exc:
                raise OnlyWhenApproveError(str(exc)) from exc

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

            with _snaps._held_dir_walk(
                workspace,
                _APPLIED_DIR_PARTS,
                create=False,
                label="onlywhen-bind-applied-digest",
            ) as (applied_fd, _applied_path):
                bound_digest = _bind_or_verify_applied_digest(
                    applied_fd,
                    applied_bytes,
                    workspace=workspace,
                    binding=binding,
                    require_existing=require_existing_bind,
                )

            after_digest = _sha256_hex(applied_bytes)
            if after_digest != binding.expected_after_sha256.lower():
                raise OnlyWhenApproveError(
                    "applied digest does not match binding expected_after_sha256; "
                    "refuse promote (live unchanged)"
                )
            auth_body = _promote_auth_body(
                binding=binding,
                contract=contract,
                approval_event_hash=approval_event_hash,
                before_digest=binding.live_input_sha256.lower(),
                after_digest=after_digest,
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
                try:
                    tmp_fd = _snaps._create_leaf_exclusive(
                        root_fd, _PROMOTE_TEMP_LEAF, path_label=tmp_label
                    )
                except OnlyWhenSnapshotError as exc:
                    raise OnlyWhenApproveError(
                        f"cannot create promote temp leaf: {exc}"
                    ) from exc
                try:
                    _write_all_fsync(tmp_fd, applied_bytes)
                finally:
                    _snaps._close_quiet(tmp_fd)
                try:
                    os.rename(
                        _PROMOTE_TEMP_LEAF,
                        DEFAULT_LIVE_BUDGET_RELPATH,
                        src_dir_fd=root_fd,
                        dst_dir_fd=root_fd,
                    )
                except TypeError as exc:
                    raise OnlyWhenApproveError(
                        "dir_fd rename unsupported on this platform (fail closed)"
                    ) from exc
                except OSError as exc:
                    try:
                        _dirfd_unlink_temp_if_present(root_fd, _PROMOTE_TEMP_LEAF)
                    except OnlyWhenApproveError:
                        pass
                    raise OnlyWhenApproveError(
                        f"promote rename failed: {exc}"
                    ) from exc
                try:
                    os.fsync(root_fd)
                except OSError as exc:
                    raise OnlyWhenApproveError(
                        f"promote parent-directory fsync failed: {exc}"
                    ) from exc

            live_after = read_workspace_relpath_bytes(
                workspace, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
            )
            if live_after != applied_bytes:
                raise OnlyWhenApproveError(
                    "post-promote live bytes differ from validated applied bytes"
                )

            _append_promote_completed(state_dir, auth_body)
            return bound_digest
    except LeaseError as exc:
        raise OnlyWhenApproveError(str(exc)) from exc


def prepare_budget_approve_binding(
    workspace: Path | str,
    proposal: Proposal | Mapping[str, Any],
    *,
    now_unix: int,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
    patch: TypedBudgetPatch | None = None,
    contract_relpath: str = DEFAULT_CONTRACT_RELPATH,
    live_budget_relpath: str = DEFAULT_LIVE_BUDGET_RELPATH,
    python_executable: str | None = None,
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

    if isinstance(proposal, Mapping):
        try:
            parsed = parse_proposal(proposal)
        except OnlyWhenSchemaError as exc:
            raise OnlyWhenApproveError(f"invalid proposal: {exc}") from exc
    elif isinstance(proposal, Proposal):
        parsed = proposal
    else:
        raise OnlyWhenApproveError("proposal must be a Proposal or mapping")

    if clock >= parsed.expires_at_unix:
        raise OnlyWhenApproveError(
            "proposal expired; refuse approve binding (fresh review required)"
        )

    if parsed.target.path != DEFAULT_LIVE_BUDGET_RELPATH:
        raise OnlyWhenApproveError(
            f"proposal target.path is pinned to {DEFAULT_LIVE_BUDGET_RELPATH!r} "
            f"for first-pack dry integration; got {parsed.target.path!r}"
        )

    handoff = handoff_subscriptions_limit_patch()
    typed = patch if patch is not None else patch_from_proposal(parsed)
    if not isinstance(typed, TypedBudgetPatch):
        raise OnlyWhenApproveError("patch must be a TypedBudgetPatch")
    if typed != handoff:
        raise OnlyWhenApproveError(
            "approve binding is pinned to the handoff subscriptions patch "
            "(€35→€40 / €1200→€1205); arbitrary TypedBudgetPatch refused"
        )
    try:
        assert_proposal_matches_patch(parsed, typed)
    except OnlyWhenBudgetError as exc:
        raise OnlyWhenApproveError(str(exc)) from exc

    try:
        decision = evaluate_operation(
            "budget_limit_patch",
            PolicyResource(
                resource_id="budget-json",
                kind=RESOURCE_KIND_BUDGET_FILE,
            ),
        )
    except OnlyWhenPolicyError as exc:
        raise OnlyWhenApproveError(f"policy evaluation failed: {exc}") from exc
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

    try:
        assert_proposal_target_path_safe(
            ws, DEFAULT_LIVE_BUDGET_RELPATH, must_exist=True
        )
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenApproveError(f"path safety refused: {exc}") from exc

    live_bytes = read_workspace_relpath_bytes(
        ws, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
    )
    live_digest = _sha256_hex(live_bytes)

    # Finish digest + financial validation BEFORE any capture / binding writes.
    if live_digest != parsed.target.sha256.lower():
        raise OnlyWhenApproveError(
            "proposal.target.sha256 does not match live budget bytes; "
            "rebind the proposal before generating an approve contract"
        )
    try:
        live_doc = parse_budget_document(json.loads(live_bytes.decode("utf-8")))
        before_doc = load_budget_document_nofollow(
            ws, DEFAULT_BUDGET_BEFORE_RELPATH, byte_limit=byte_limit
        )
    except (OnlyWhenBudgetError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise OnlyWhenApproveError(str(exc)) from exc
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

    # Write immutable patch + reviewed executor + contract (not the live target).
    _atomic_write_pinned_json(ws, DEFAULT_PATCH_RELPATH, typed.to_dict())
    _atomic_write_pinned_bytes(
        ws, DEFAULT_EXECUTOR_RELPATH, _REVIEWED_EXECUTOR_SOURCE.encode("utf-8")
    )
    contract_doc = _build_contract_document(
        python_executable=python_bin,
        ttl_sec=ttl_sec,
    )
    contract_path = _atomic_write_pinned_json(
        ws, DEFAULT_CONTRACT_RELPATH, contract_doc
    )
    contract = load_contract(contract_path)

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
        policy_revision=PINNED_AUTH_POLICY_REVISION,
        executor_identity=EXECUTOR_IDENTITY,
        resource_ids=PINNED_AUTH_RESOURCE_IDS,
        expires_at_unix=parsed.expires_at_unix,
        approval_artifact="approval.json",
        contract_version=CURRENT_CONTRACT_VERSION,
    )
    if not authorization_reference_valid(
        auth,
        parsed,
        contract_hash=contract.contract_hash,
        now_unix=clock,
        executor_identity=EXECUTOR_IDENTITY,
        policy_revision=PINNED_AUTH_POLICY_REVISION,
        resource_ids=PINNED_AUTH_RESOURCE_IDS,
    ):
        raise OnlyWhenApproveError(
            "authorization reference failed validity checks at bind time"
        )

    command = format_tty_approve_command(workspace=ws)
    expected_after_digest = _sha256_hex(_expected_applied_bytes_from_live(live_bytes))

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
        expected_after_sha256=expected_after_digest,
        authorization_reference=auth,
        contract_version=CURRENT_CONTRACT_VERSION,
    )


def _require_valid_approval(
    workspace: Path,
    contract: Contract,
    *,
    now_unix: int,
) -> dict[str, Any]:
    """Require a chained, non-expired approval (engine ``approval_is_valid``).

    Fail-closed: after TTL expiry a human must re-approve. Planted
    ``approval.json`` without a matching chained event cannot promote.
    A broken event-log chain is ``outcome_unknown`` (not conflated with planted).
    """
    state_dir = run_state_dir(workspace, contract.campaign_id, contract.run_id)
    # Distinguish broken chains from planted approvals before engine helpers
    # collapse both into PLANTED_OR_EDITED_APPROVAL (latest_approval_event
    # returns None when verify_chain fails).
    log = EventLog.for_state_dir(state_dir)
    if log.path.exists():
        ok_log, log_msg = log.verify_chain()
        if not ok_log:
            raise _refuse(
                f"event log chain invalid before promote: {log_msg}",
                REFUSE_CODE_OUTCOME_UNKNOWN,
            )
    approval = load_approval(state_dir)
    if approval is None:
        raise _refuse(
            "no approval.json present; human must complete TTY APPROVE first",
            REFUSE_CODE_AWAITING_AUTH,
        )
    # Preserve planted-approval sentence when the chain alone is wrong.
    ok_chain, chain_reason = approval_matches_latest_event(approval, state_dir)
    if not ok_chain:
        raise _refuse(chain_reason, _refuse_code_for_approval_reason(chain_reason))
    source_hash, _ = hash_source(
        workspace, list(contract.source.roots), list(contract.source.excludes)
    )
    ok, reason = approval_is_valid(
        approval,
        contract,
        source_hash,
        now=float(now_unix),
        state_dir=state_dir,
    )
    if not ok:
        raise _refuse(reason, _refuse_code_for_approval_reason(reason))
    return approval


def _parse_proposal_arg(
    proposal: Proposal | Mapping[str, Any],
) -> Proposal:
    if isinstance(proposal, Mapping):
        try:
            return parse_proposal(proposal)
        except OnlyWhenSchemaError as exc:
            raise OnlyWhenApproveError(f"invalid proposal: {exc}") from exc
    if isinstance(proposal, Proposal):
        return proposal
    raise OnlyWhenApproveError("proposal must be a Proposal or mapping")


def _authorize_binding_context(
    workspace: Path | str,
    binding: BudgetApproveBinding,
    proposal: Proposal | Mapping[str, Any],
    *,
    now_unix: int,
) -> tuple[Path, Contract, Path, Proposal, int]:
    """Shared auth gate for run and promote-only resume (no new approval)."""
    if not isinstance(binding, BudgetApproveBinding):
        raise OnlyWhenApproveError("binding must be a BudgetApproveBinding")
    clock = _require_unix_clock(now_unix)
    parsed = _parse_proposal_arg(proposal)

    if binding.proposal_id != parsed.proposal_id:
        raise OnlyWhenApproveError("binding proposal_id mismatch")
    if binding.proposal_revision != parsed.revision:
        raise OnlyWhenApproveError(
            "binding proposal_revision mismatch; revision bump requires fresh review"
        )
    if clock >= binding.expires_at_unix or clock >= parsed.expires_at_unix:
        raise OnlyWhenApproveError("proposal/binding expired; refuse execution")

    # Re-pin executor identity to the first-pack constant (fail closed).
    if binding.executor_identity != EXECUTOR_IDENTITY:
        raise OnlyWhenApproveError(
            "binding executor_identity mismatch; refuse execution"
        )
    if binding.authorization_reference.executor_identity != EXECUTOR_IDENTITY:
        raise OnlyWhenApproveError(
            "authorization reference executor_identity mismatch; refuse execution"
        )

    if not authorization_reference_valid(
        binding.authorization_reference,
        parsed,
        contract_hash=binding.contract_hash,
        now_unix=clock,
        executor_identity=EXECUTOR_IDENTITY,
        policy_revision=PINNED_AUTH_POLICY_REVISION,
        resource_ids=PINNED_AUTH_RESOURCE_IDS,
    ):
        raise OnlyWhenApproveError(
            "authorization reference no longer valid for this proposal/contract"
        )

    ws = resolve_workspace(workspace)
    contract_path = ws / DEFAULT_CONTRACT_RELPATH
    if not contract_path.is_file():
        raise OnlyWhenApproveError("pinned contract missing; prepare binding first")
    contract = load_contract(contract_path)
    if contract.contract_hash != binding.contract_hash:
        raise OnlyWhenApproveError(
            "contract hash changed since binding; refuse stale authorization"
        )
    _require_valid_approval(ws, contract, now_unix=clock)
    return ws, contract, contract_path, parsed, clock


def _ensure_contract_postflight(
    workspace: Path,
    contract: Contract,
    contract_path: Path,
) -> None:
    """Run contract postflight when phase is completed; honor postflighted."""
    state_dir = run_state_dir(workspace, contract.campaign_id, contract.run_id)
    state = load_state(state_dir)
    phase = state.get("phase")
    if phase == "postflighted":
        return
    if phase != "completed":
        raise OnlyWhenApproveError(
            f"promote requires completed or postflighted run; phase={phase!r}"
        )
    try:
        postflight(contract_path=contract_path, workspace=workspace)
    except PostflightError as exc:
        raise OnlyWhenApproveError(f"contract postflight refused: {exc}") from exc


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
    try:
        live_doc = load_budget_document_nofollow(
            workspace, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
        )
        after_doc = load_budget_document_nofollow(
            workspace, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
        )
    except OnlyWhenBudgetError as exc:
        raise OnlyWhenApproveError(str(exc)) from exc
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
    workspace: Path | str,
    binding: BudgetApproveBinding,
    proposal: Proposal | Mapping[str, Any],
    *,
    now_unix: int,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> AuthorizedRunResult:
    """Run ``preflight`` → ``run`` → ``postflight``, then promote under lease.

    Never calls ``approve``. Never types ``APPROVE``. Planted ``approval.json``
    without a matching chained event cannot launch. Live ``budget.json`` is
    replaced only after postflight and under-lease validation of the exact
    applied bytes (no re-read path).
    """
    ws, contract, contract_path, parsed, clock = _authorize_binding_context(
        workspace, binding, proposal, now_unix=now_unix
    )

    # Live must still be the authorized before-state before run/promote.
    live_before_run = read_workspace_relpath_bytes(
        ws, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
    )
    if _sha256_hex(live_before_run) != binding.live_input_sha256.lower():
        raise OnlyWhenApproveError(
            "live budget no longer matches authorized input digest; refuse run"
        )

    try:
        preflight(contract_path=contract_path, workspace=ws, now=float(clock))
        run_contract(contract_path=contract_path, workspace=ws, now=float(clock))
    except (PreflightError, ApprovalError) as exc:
        raise OnlyWhenApproveError(str(exc)) from exc

    # Contract postflight (json_equals / source_unchanged) before any live replace.
    _ensure_contract_postflight(ws, contract, contract_path)

    # Promote: dirfd read → validate → bind → write exact validated bytes.
    _promote_under_lease(
        ws, binding, contract, now_unix=clock, byte_limit=byte_limit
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
    workspace: Path | str,
    binding: BudgetApproveBinding,
    proposal: Proposal | Mapping[str, Any],
    *,
    now_unix: int,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> AuthorizedRunResult:
    """Promote-only resume after ``run`` reached ``completed`` / ``postflighted``.

    Needs no new approval document, but the existing approval must still pass
    ``approval_is_valid`` (TTL / chain). The chained ``promote_completed``
    event is the at-most-once authority (receipt files are ignored and never
    authorize). Refuses when ``promote_completed`` is already present even
    after a live-file revert. Re-verifies under lease that the approved run
    completed and the applied bytes match the bound digest. Fresh promote
    still requires live == authorized before; crash recovery after
    ``promote_started`` allows live == bound after (append completed only)
    and refuses re-apply when live is still before or anything else.
    """
    ws, contract, contract_path, parsed, clock = _authorize_binding_context(
        workspace, binding, proposal, now_unix=now_unix
    )

    state_dir = run_state_dir(ws, contract.campaign_id, contract.run_id)
    state = load_state(state_dir)
    phase = state.get("phase")
    if phase not in {"completed", "postflighted"}:
        raise OnlyWhenApproveError(
            f"promote resume requires completed or postflighted run; "
            f"phase={phase!r}"
        )

    # Honor or run contract postflight before promote.
    _ensure_contract_postflight(ws, contract, contract_path)

    # Under lease: TTL + chained promote_completed authority + validate + write.
    _promote_under_lease(
        ws, binding, contract, now_unix=clock, byte_limit=byte_limit
    )

    return _finalize_promoted_result(
        parsed=parsed,
        binding=binding,
        workspace=ws,
        byte_limit=byte_limit,
        preflight_ok=True,
        run_ok=True,
    )
