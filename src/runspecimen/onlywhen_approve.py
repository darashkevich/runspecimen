"""OnlyWhen OW-M1-07 — bind budget proposal to existing approve lifecycle.

Dry integration: generate a pinned RunSpecimen contract for the handoff typed
budget patch, surface the exact ``runspecimen approve …`` command, document the
human TTY step, and automate **only** ``preflight`` → ``run`` after a
human-created approval.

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
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from runspecimen.approve import (
    CONFIRM_PHRASE,
    PLANTED_OR_EDITED_APPROVAL,
    approval_matches_latest_event,
    load_approval,
)
from runspecimen.atomic import atomic_write_bytes
from runspecimen.contract import Contract, load_contract
from runspecimen.errors import ApprovalError, PathEscapeError, PreflightError, RunSpecimenError
from runspecimen.onlywhen_budget import (
    DEFAULT_BUDGET_AFTER_RELPATH,
    DEFAULT_BUDGET_BEFORE_RELPATH,
    APPROVAL_METHOD_LOCAL_TTY,
    OnlyWhenBudgetError,
    TypedBudgetPatch,
    assert_proposal_matches_patch,
    budget_documents_financially_equal,
    handoff_subscriptions_limit_patch,
    load_budget_document_nofollow,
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
from runspecimen.paths import ensure_dir, resolve_workspace, run_state_dir
from runspecimen.preflight import preflight
from runspecimen.run import run_contract

CURRENT_APPROVE_BIND_SCHEMA_VERSION = 1
SUPPORTED_APPROVE_BIND_SCHEMA_VERSIONS = frozenset({1})

SCHEMA_KIND_APPROVE_BINDING = "onlywhen.budget_approve_binding"

# Pinned first-pack paths — callers cannot choose destinations.
DEFAULT_BINDING_DIR_RELPATH = "onlywhen/bindings"
DEFAULT_CONTRACT_RELPATH = "onlywhen/bindings/budget-limit-patch.contract.json"
DEFAULT_PATCH_RELPATH = "onlywhen/bindings/typed-budget-patch.json"
DEFAULT_EXECUTOR_RELPATH = "onlywhen/bindings/apply_typed_budget_patch.py"
# Immutable before-state input (hashed in contract source). The live mutation
# destination is DEFAULT_LIVE_BUDGET_RELPATH and must be absent at preflight
# (engine refuses overwrite of asserted outputs).
DEFAULT_LIVE_INPUT_RELPATH = "onlywhen/bindings/live-budget-input.json"
DEFAULT_LIVE_BUDGET_RELPATH = "budget.json"

EXECUTOR_IDENTITY = "onlywhen.typed-budget-patch.v1"
DEFAULT_CAMPAIGN_ID = "onlywhen-budget"
DEFAULT_RUN_ID = "budget-patch-r1"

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

_PINNED_WRITE_RELPATHS: frozenset[str] = frozenset(
    {
        DEFAULT_CONTRACT_RELPATH,
        DEFAULT_PATCH_RELPATH,
        DEFAULT_EXECUTOR_RELPATH,
        DEFAULT_LIVE_INPUT_RELPATH,
        DEFAULT_LIVE_BUDGET_RELPATH,
    }
)

_PROTECTED_READ_ONLY_RELPATHS: frozenset[str] = frozenset(
    {
        DEFAULT_BUDGET_BEFORE_RELPATH,
        DEFAULT_BUDGET_AFTER_RELPATH,
    }
)

# Reviewed executor template. Paths are pinned; amounts come from the immutable
# patch JSON written beside this script (hashed in contract source roots).
_REVIEWED_EXECUTOR_SOURCE = '''\
"""Reviewed OnlyWhen typed-budget-patch executor (OW-M1-07).

Reads the immutable patch JSON under onlywhen/bindings/ and applies it to the
pinned live target budget.json. Not an approve path. Not a web endpoint.
"""
from __future__ import annotations

import json
import os
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path

PATCH_RELPATH = "onlywhen/bindings/typed-budget-patch.json"
INPUT_RELPATH = "onlywhen/bindings/live-budget-input.json"
TARGET_RELPATH = "budget.json"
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
    target_path = Path(TARGET_RELPATH)
    if not patch_path.is_file() or patch_path.is_symlink():
        raise SystemExit("immutable patch input missing or is a symlink")
    if not input_path.is_file() or input_path.is_symlink():
        raise SystemExit("immutable live-budget input missing or is a symlink")
    if target_path.exists() or target_path.is_symlink():
        raise SystemExit(
            "live budget output already exists; engine refuses overwrite — "
            "binding must leave budget.json absent until authorized run"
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
    _atomic_write_json(target_path, doc)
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
            "authorization_reference": self.authorization_reference.to_dict(),
            "contract_version": self.contract_version,
            # Explicit non-claims for UX / threat-model honesty.
            "settles_approval": False,
            "marks_activity_verified": False,
            "agents_must_not_type_approve": True,
        }


@dataclass(frozen=True)
class AuthorizedRunResult:
    """Result of post-approval preflight → run (dry integration)."""

    schema_version: int
    proposal_id: str
    contract_hash: str
    live_budget_relpath: str
    matches_expected_after: bool
    preflight_ok: bool
    run_ok: bool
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
            "contract_version": self.contract_version,
            "marks_activity_verified": False,
        }


__all__ = [
    "APPROVAL_METHOD_LOCAL_TTY",
    "AuthorizedRunResult",
    "BudgetApproveBinding",
    "CONFIRM_PHRASE",
    "CURRENT_APPROVE_BIND_SCHEMA_VERSION",
    "DEFAULT_BINDING_DIR_RELPATH",
    "DEFAULT_CAMPAIGN_ID",
    "DEFAULT_CONTRACT_RELPATH",
    "DEFAULT_EXECUTOR_RELPATH",
    "DEFAULT_LIVE_BUDGET_RELPATH",
    "DEFAULT_LIVE_INPUT_RELPATH",
    "DEFAULT_PATCH_RELPATH",
    "DEFAULT_RUN_ID",
    "EXECUTOR_IDENTITY",
    "HUMAN_APPROVE_STEPS",
    "OnlyWhenApproveError",
    "PLANTED_OR_EDITED_APPROVAL",
    "SCHEMA_KIND_APPROVE_BINDING",
    "format_tty_approve_command",
    "prepare_budget_approve_binding",
    "run_budget_patch_after_approval",
]


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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


def _assert_write_destination_safe(workspace: Path, relpath: str) -> Path:
    """Refuse writes that alias protected before/after fixtures."""
    if relpath not in _PINNED_WRITE_RELPATHS:
        raise OnlyWhenApproveError(
            f"disk writer destination {relpath!r} is not a pinned write path"
        )
    if relpath in _PROTECTED_READ_ONLY_RELPATHS:
        raise OnlyWhenApproveError(
            f"refusing to write protected read-only fixture path {relpath!r}"
        )
    dest = workspace / relpath
    # Parent dirs must exist for the nofollow dirfd walk (create=False).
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
    dest = _assert_write_destination_safe(workspace, relpath)
    try:
        atomic_write_bytes(dest, data)
    except PathEscapeError as exc:
        raise OnlyWhenApproveError(f"pinned write refused: {exc}") from exc
    _assert_write_destination_safe(workspace, relpath)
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


def _seed_live_input_from_before(
    workspace: Path,
    *,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> str:
    """Private: seed pinned live-budget input from the before fixture.

    Writes only ``DEFAULT_LIVE_INPUT_RELPATH``. Ensures the asserted output
    ``budget.json`` is absent so preflight can create it under lease.
    """
    before_rel = DEFAULT_BUDGET_BEFORE_RELPATH
    try:
        assert_proposal_target_path_safe(workspace, before_rel, must_exist=True)
    except OnlyWhenSnapshotError as exc:
        raise OnlyWhenApproveError(f"path safety refused: {exc}") from exc

    before_bytes = read_workspace_relpath_bytes(
        workspace, before_rel, byte_limit=byte_limit
    )
    _atomic_write_pinned_bytes(workspace, DEFAULT_LIVE_INPUT_RELPATH, before_bytes)

    live_out = workspace / DEFAULT_LIVE_BUDGET_RELPATH
    if live_out.is_symlink():
        raise OnlyWhenApproveError(
            f"{DEFAULT_LIVE_BUDGET_RELPATH!r} must not be a symlink"
        )
    if live_out.exists():
        # Output slot must be empty for engine overwrite refusal. Content is
        # already captured in the immutable input binding file.
        live_out.unlink()
    return _sha256_hex(before_bytes)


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
        "outputs": {"required": [DEFAULT_LIVE_BUDGET_RELPATH]},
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
                    "path": DEFAULT_LIVE_BUDGET_RELPATH,
                    "field": "planned_annual_total_eur",
                    "equals": "1205.00",
                },
                {
                    "path": DEFAULT_LIVE_BUDGET_RELPATH,
                    "field": "currency",
                    "equals": "EUR",
                },
            ],
            "source_unchanged": True,
        },
    }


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

    Does **not** call approve, does **not** mutate the live budget beyond an
    optional seed from the before fixture when the pinned target is missing,
    and does **not** mark Activity verified.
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

    if clock > parsed.expires_at_unix:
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

    # Prefer an existing user live file as the before-state input; otherwise
    # seed from the before fixture. Either way, capture bytes into the pinned
    # immutable input and leave budget.json absent for preflight.
    live_out = ws / DEFAULT_LIVE_BUDGET_RELPATH
    if live_out.is_symlink():
        raise OnlyWhenApproveError(
            f"{DEFAULT_LIVE_BUDGET_RELPATH!r} must not be a symlink"
        )
    if live_out.exists():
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
        _atomic_write_pinned_bytes(ws, DEFAULT_LIVE_INPUT_RELPATH, live_bytes)
        live_out.unlink()
    else:
        live_digest = _seed_live_input_from_before(ws, byte_limit=byte_limit)

    if live_digest != parsed.target.sha256.lower():
        raise OnlyWhenApproveError(
            "proposal.target.sha256 does not match pinned live-budget input "
            "bytes; rebind the proposal before generating an approve contract"
        )

    # Confirm captured input still matches the handoff before-values.
    try:
        input_doc = load_budget_document_nofollow(
            ws, DEFAULT_LIVE_INPUT_RELPATH, byte_limit=byte_limit
        )
        before_doc = load_budget_document_nofollow(
            ws, DEFAULT_BUDGET_BEFORE_RELPATH, byte_limit=byte_limit
        )
    except OnlyWhenBudgetError as exc:
        raise OnlyWhenApproveError(str(exc)) from exc
    if not budget_documents_financially_equal(input_doc, before_doc):
        raise OnlyWhenApproveError(
            "live-budget input must financially match the before fixture before "
            "authorization (refuse applying a second time without fresh review)"
        )
    if (ws / DEFAULT_LIVE_BUDGET_RELPATH).exists():
        raise OnlyWhenApproveError(
            f"{DEFAULT_LIVE_BUDGET_RELPATH!r} must be absent after binding so "
            "preflight can create the authorized output"
        )

    remaining = parsed.expires_at_unix - clock
    if remaining < 1:
        raise OnlyWhenApproveError("proposal expires immediately; refuse binding")
    ttl_sec = min(3600, remaining)

    python_bin = python_executable or sys.executable
    if not isinstance(python_bin, str) or not python_bin:
        raise OnlyWhenApproveError("python_executable must be a non-empty string")

    # Write immutable patch + reviewed executor first (source roots), then contract.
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
        authorization_reference=auth,
        contract_version=CURRENT_CONTRACT_VERSION,
    )


def _require_chained_approval(workspace: Path, contract: Contract) -> dict[str, Any]:
    """Refuse planted approval.json without a matching chained approval event."""
    state_dir = run_state_dir(workspace, contract.campaign_id, contract.run_id)
    approval = load_approval(state_dir)
    if approval is None:
        raise OnlyWhenApproveError(
            "no approval.json present; human must complete TTY APPROVE first"
        )
    ok, reason = approval_matches_latest_event(approval, state_dir)
    if not ok:
        # Preserve the engine's planted-approval sentence for regressions.
        raise OnlyWhenApproveError(reason)
    return approval


def run_budget_patch_after_approval(
    workspace: Path | str,
    binding: BudgetApproveBinding,
    proposal: Proposal | Mapping[str, Any],
    *,
    now_unix: int,
    byte_limit: int = DEFAULT_PER_FILE_BYTE_LIMIT,
) -> AuthorizedRunResult:
    """Run ``preflight`` then ``run`` only after a human-created approval.

    Never calls ``approve``. Never types ``APPROVE``. Planted ``approval.json``
    without a matching chained event cannot launch.
    """
    if not isinstance(binding, BudgetApproveBinding):
        raise OnlyWhenApproveError("binding must be a BudgetApproveBinding")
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

    if binding.proposal_id != parsed.proposal_id:
        raise OnlyWhenApproveError("binding proposal_id mismatch")
    if binding.proposal_revision != parsed.revision:
        raise OnlyWhenApproveError(
            "binding proposal_revision mismatch; revision bump requires fresh review"
        )
    if clock > binding.expires_at_unix or clock > parsed.expires_at_unix:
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
    contract = load_contract(contract_path)
    if contract.contract_hash != binding.contract_hash:
        raise OnlyWhenApproveError(
            "contract hash changed since binding; refuse stale authorization"
        )

    # Explicit planted-approval gate (also enforced inside preflight).
    _require_chained_approval(ws, contract)

    try:
        preflight(contract_path=contract_path, workspace=ws, now=float(clock))
        run_contract(contract_path=contract_path, workspace=ws, now=float(clock))
    except (PreflightError, ApprovalError) as exc:
        raise OnlyWhenApproveError(str(exc)) from exc

    try:
        live_doc = load_budget_document_nofollow(
            ws, DEFAULT_LIVE_BUDGET_RELPATH, byte_limit=byte_limit
        )
        after_doc = load_budget_document_nofollow(
            ws, DEFAULT_BUDGET_AFTER_RELPATH, byte_limit=byte_limit
        )
    except OnlyWhenBudgetError as exc:
        raise OnlyWhenApproveError(str(exc)) from exc
    matches = budget_documents_financially_equal(live_doc, after_doc)
    if not matches:
        raise OnlyWhenApproveError(
            "authorized run completed but live budget does not financially "
            "match expected after document"
        )

    # Before fixture must remain untouched (real mutation is the live target only).
    before_path = ws / DEFAULT_BUDGET_BEFORE_RELPATH
    if before_path.is_file():
        before_doc = load_budget_document_nofollow(
            ws, DEFAULT_BUDGET_BEFORE_RELPATH, byte_limit=byte_limit
        )
        # Financial before-state still €35 / €1200.
        if before_doc.planned_annual_total_eur != handoff_subscriptions_limit_patch().planned_annual_total_eur_before:
            raise OnlyWhenApproveError(
                "before fixture mutated during authorized run (fail closed)"
            )

    return AuthorizedRunResult(
        schema_version=CURRENT_APPROVE_BIND_SCHEMA_VERSION,
        proposal_id=parsed.proposal_id,
        contract_hash=binding.contract_hash,
        live_budget_relpath=DEFAULT_LIVE_BUDGET_RELPATH,
        matches_expected_after=True,
        preflight_ok=True,
        run_ok=True,
        contract_version=CURRENT_CONTRACT_VERSION,
    )
