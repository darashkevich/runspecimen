"""OnlyWhen Session / DataGrant / Proposal schemas (OW-M1-01).

Versioned domain objects that map onto RunSpecimen contract ``version: 1``
bindings. Pure validation and revision helpers — no model calls, no approve
path, and no weakening of protected-mode / coverage refusals.

Unknown-field policy
--------------------
Unknown fields **fail closed** (rejected), matching contract ``version: 1``
behavior documented in ``docs/SCHEMA_COMPATIBILITY.md``. Values are never
stripped silently.

Proposal revision
-----------------
Editing a proposal yields a new revision and a fresh idempotency key. Any
prior ``AuthorizationReference`` bound to an older revision is invalid for
execution. ``authorization_reference_valid`` requires ``contract_hash`` and
``now_unix`` (fail closed). An authorization reference is not a
client-supplied ``approved: true`` flag; it binds contract hash, proposal
revision, policy, executor, resources, and expiry.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Optional, Union

from runspecimen.errors import PathEscapeError, RunSpecimenError
from runspecimen.paths import validate_id
from runspecimen.schema import CURRENT_CONTRACT_VERSION

CURRENT_ONLYWHEN_SCHEMA_VERSION = 1
SUPPORTED_ONLYWHEN_SCHEMA_VERSIONS = frozenset({1})

SCHEMA_KIND_SESSION = "onlywhen.session"
SCHEMA_KIND_DATA_GRANT = "onlywhen.data_grant"
SCHEMA_KIND_PROPOSAL = "onlywhen.proposal"
SCHEMA_KIND_AUTHORIZATION_REFERENCE = "onlywhen.authorization_reference"

SESSION_MODES = frozenset({"analyze_only", "propose_changes"})
SENSITIVITY_LEVELS = frozenset({"financial", "personal", "other"})
MODEL_DESTINATION_KINDS = frozenset({"local", "cloud", "none"})

# Closed first-pack operation vocabulary shared by Proposal.operation and
# DataGrant.permitted_operations. Broader policy (allow / propose-only /
# deny) is OW-M1-02; here unknown ops fail closed.
FIRST_PACK_OPERATIONS = frozenset(
    {
        "budget_limit_patch",
        "read_snapshot",
        "rehearse_budget_patch",
    }
)
# Alias retained for callers/tests that named the proposal set.
KNOWN_PROPOSAL_OPERATIONS = FIRST_PACK_OPERATIONS

_HEX_CHARS = set("0123456789abcdefABCDEF")
_MAX_STRING_CHARS = 16 * 1024
_MAX_LIST_LEN = 256
_MAX_MAP_ENTRIES = 64


class OnlyWhenSchemaError(RunSpecimenError):
    """OnlyWhen domain object failed schema validation (fail closed)."""


def _reject_unknown(obj: Mapping[str, Any], allowed: set[str], label: str) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise OnlyWhenSchemaError(
            f"{label} contains unknown field(s): {', '.join(unknown)}"
        )


def _object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise OnlyWhenSchemaError(f"duplicate JSON field: {key!r}")
        result[key] = value
    return result


def _require_dict(obj: Any, label: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise OnlyWhenSchemaError(f"{label} must be an object")
    return obj


def _require_str(obj: Any, label: str) -> str:
    if not isinstance(obj, str) or not obj:
        raise OnlyWhenSchemaError(f"{label} must be a non-empty string")
    if "\x00" in obj:
        raise OnlyWhenSchemaError(f"{label} must not contain NUL bytes")
    if len(obj) > _MAX_STRING_CHARS:
        raise OnlyWhenSchemaError(
            f"{label} exceeds max length {_MAX_STRING_CHARS} characters"
        )
    return obj


def _require_id(obj: Any, label: str) -> str:
    value = _require_str(obj, label)
    try:
        return validate_id(value)
    except PathEscapeError as exc:
        raise OnlyWhenSchemaError(f"{label} is not a path-safe id: {exc}") from exc


def _require_int(obj: Any, label: str) -> int:
    if isinstance(obj, bool) or not isinstance(obj, int):
        raise OnlyWhenSchemaError(f"{label} must be a JSON integer")
    return obj


def _require_optional_int(obj: Any, label: str) -> Optional[int]:
    if obj is None:
        return None
    return _require_int(obj, label)


def _require_list(obj: Any, label: str) -> list[Any]:
    if not isinstance(obj, list):
        raise OnlyWhenSchemaError(f"{label} must be an array")
    if len(obj) > _MAX_LIST_LEN:
        raise OnlyWhenSchemaError(f"{label} exceeds max length {_MAX_LIST_LEN}")
    return obj


def _require_sha256_hex(obj: Any, label: str) -> str:
    if not isinstance(obj, str) or len(obj) != 64:
        raise OnlyWhenSchemaError(f"{label} must be a 64-character SHA-256 hex digest")
    if any(c not in _HEX_CHARS for c in obj):
        raise OnlyWhenSchemaError(f"{label} must be hexadecimal")
    return obj.lower()


def _assert_schema_version(version: Any) -> int:
    if isinstance(version, bool) or not isinstance(version, int):
        raise OnlyWhenSchemaError("schema_version must be a JSON integer")
    if version not in SUPPORTED_ONLYWHEN_SCHEMA_VERSIONS:
        supported = ", ".join(
            str(v) for v in sorted(SUPPORTED_ONLYWHEN_SCHEMA_VERSIONS)
        )
        raise OnlyWhenSchemaError(
            f"unsupported OnlyWhen schema_version: {version} "
            f"(supported: {supported})"
        )
    return version


def _assert_contract_version_binding(version: Any) -> int:
    """Pin OnlyWhen objects to CURRENT_CONTRACT_VERSION (1), not the engine set.

    A future engine ``SUPPORTED_CONTRACT_VERSIONS`` expansion must not auto-
    accept OnlyWhen documents until this pin is raised deliberately.
    """
    if isinstance(version, bool) or not isinstance(version, int):
        raise OnlyWhenSchemaError("contract_version must be a JSON integer")
    if version != CURRENT_CONTRACT_VERSION:
        raise OnlyWhenSchemaError(
            f"unsupported contract_version binding: {version} "
            f"(OnlyWhen requires contract_version == {CURRENT_CONTRACT_VERSION})"
        )
    return version


def _require_first_pack_operations(
    raw: Any, label: str
) -> tuple[str, ...]:
    """Parse a non-empty list of first-pack ops; unknown names fail closed."""
    ops_raw = _require_list(raw, label)
    ops: list[str] = []
    for i, item in enumerate(ops_raw):
        op = _require_str(item, f"{label}[{i}]")
        if op not in FIRST_PACK_OPERATIONS:
            raise OnlyWhenSchemaError(
                f"unknown {label} operation {op!r}; "
                f"known: {sorted(FIRST_PACK_OPERATIONS)}"
            )
        ops.append(op)
    if not ops:
        raise OnlyWhenSchemaError(f"{label} must be non-empty")
    return tuple(ops)


def default_revision_idempotency_key(proposal_id: str, revision: int) -> str:
    """Path-safe idempotency key derived from proposal id + revision."""
    if revision < 1:
        raise OnlyWhenSchemaError("revision must be >= 1")
    return _require_id(f"{proposal_id}-r{revision}", "idempotency_key")


def _require_str_map(obj: Any, label: str) -> dict[str, str]:
    mapping = _require_dict(obj, label)
    if len(mapping) > _MAX_MAP_ENTRIES:
        raise OnlyWhenSchemaError(f"{label} exceeds max entries {_MAX_MAP_ENTRIES}")
    out: dict[str, str] = {}
    for key, value in mapping.items():
        if not isinstance(key, str) or not key:
            raise OnlyWhenSchemaError(f"{label} keys must be non-empty strings")
        out[key] = _require_str(value, f"{label}.{key}")
    return out


def _require_sha256_map(obj: Any, label: str) -> dict[str, str]:
    mapping = _require_dict(obj, label)
    if len(mapping) > _MAX_MAP_ENTRIES:
        raise OnlyWhenSchemaError(f"{label} exceeds max entries {_MAX_MAP_ENTRIES}")
    out: dict[str, str] = {}
    for key, value in mapping.items():
        if not isinstance(key, str) or not key:
            raise OnlyWhenSchemaError(f"{label} keys must be non-empty strings")
        out[key] = _require_sha256_hex(value, f"{label}.{key}")
    return out


@dataclass(frozen=True)
class AgentIdentity:
    """Agent identity + version string (not authority)."""

    identity: str
    version: str

    def to_dict(self) -> dict[str, str]:
        return {"identity": self.identity, "version": self.version}


def _parse_agent(raw: Any, label: str) -> AgentIdentity:
    obj = _require_dict(raw, label)
    _reject_unknown(obj, {"identity", "version"}, label)
    return AgentIdentity(
        identity=_require_str(obj.get("identity"), f"{label}.identity"),
        version=_require_str(obj.get("version"), f"{label}.version"),
    )


@dataclass(frozen=True)
class ModelDestination:
    """Where model processing is intended (disclosure only; not a grant)."""

    kind: str
    label: str

    def __post_init__(self) -> None:
        # Direct construction must match parse: refuse kinds like "webhook",
        # enforce the same max label length, and never echo rejected values.
        if not isinstance(self.kind, str) or not self.kind:
            raise OnlyWhenSchemaError("model destination kind must be a non-empty string")
        if self.kind not in MODEL_DESTINATION_KINDS:
            raise OnlyWhenSchemaError(
                f"model destination kind must be one of "
                f"{sorted(MODEL_DESTINATION_KINDS)}; value refused"
            )
        if not isinstance(self.label, str) or not self.label:
            raise OnlyWhenSchemaError(
                "model destination label must be a non-empty string"
            )
        if "\x00" in self.label:
            raise OnlyWhenSchemaError(
                "model destination label must not contain NUL bytes"
            )
        if len(self.label) > _MAX_STRING_CHARS:
            raise OnlyWhenSchemaError(
                f"model destination label exceeds max length "
                f"{_MAX_STRING_CHARS} characters"
            )

    def to_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "label": self.label}


def _parse_model_destination(raw: Any, label: str) -> Optional[ModelDestination]:
    if raw is None:
        return None
    obj = _require_dict(raw, label)
    _reject_unknown(obj, {"kind", "label"}, label)
    kind = _require_str(obj.get("kind"), f"{label}.kind")
    if kind not in MODEL_DESTINATION_KINDS:
        raise OnlyWhenSchemaError(
            f"{label}.kind must be one of {sorted(MODEL_DESTINATION_KINDS)}; "
            "value refused"
        )
    return ModelDestination(
        kind=kind,
        label=_require_str(obj.get("label"), f"{label}.label"),
    )


def validate_onlywhen_relpath(value: str, *, label: str = "path") -> str:
    """Fail-closed relative POSIX path (OW-M1-03; used by ``target.path``).

    Rejects absolute paths, drive/UNC forms, backslashes, ``.`` / ``..``
    components, empty segments, and leading/trailing whitespace. Symlink and
    filesystem checks require a workspace and live in
    ``onlywhen_snapshots.assert_proposal_target_path_safe``.
    """
    if not isinstance(value, str) or not value:
        raise OnlyWhenSchemaError(f"{label} must be a non-empty string")
    if "\x00" in value:
        raise OnlyWhenSchemaError(f"{label} must not contain NUL bytes")
    if value != value.strip():
        raise OnlyWhenSchemaError(
            f"{label} must not have leading/trailing whitespace"
        )
    if "\\" in value:
        raise OnlyWhenSchemaError(
            f"{label} must use POSIX separators (no backslash)"
        )
    if value.startswith("/"):
        raise OnlyWhenSchemaError(
            f"{label} must be a relative path (got absolute)"
        )
    if len(value) >= 2 and value[1] == ":":
        raise OnlyWhenSchemaError(
            f"{label} must be a relative path (got drive path)"
        )
    if value.startswith("//"):
        raise OnlyWhenSchemaError(
            f"{label} must be a relative path (got UNC-style)"
        )
    posix = PurePosixPath(value)
    if posix.is_absolute():
        raise OnlyWhenSchemaError(f"{label} must be a relative path")
    parts = posix.parts
    if not parts:
        raise OnlyWhenSchemaError(f"{label} must be a non-empty relative path")
    for part in parts:
        if part in {"", ".", ".."}:
            raise OnlyWhenSchemaError(
                f"{label} must not contain '.' or '..' path components"
            )
    normalized = posix.as_posix()
    if normalized != value:
        raise OnlyWhenSchemaError(
            f"{label} must be a clean relative POSIX path "
            f"(got {value!r}; normalized {normalized!r})"
        )
    return normalized


@dataclass(frozen=True)
class ProposalTarget:
    """Exact target file for a typed proposal (path + content hash)."""

    path: str
    sha256: str

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "sha256": self.sha256}


def _parse_target(raw: Any, label: str) -> ProposalTarget:
    obj = _require_dict(raw, label)
    _reject_unknown(obj, {"path", "sha256"}, label)
    return ProposalTarget(
        path=validate_onlywhen_relpath(obj.get("path"), label=f"{label}.path"),
        sha256=_require_sha256_hex(obj.get("sha256"), f"{label}.sha256"),
    )


@dataclass(frozen=True)
class DataGrant:
    """Scoped, hashed snapshot grant (Analyze-only by default)."""

    schema_version: int
    grant_id: str
    resource_id: str
    snapshot_sha256: str
    origin: str
    permitted_operations: tuple[str, ...]
    sensitivity: str
    row_limit: Optional[int]
    byte_limit: int
    retention: str
    allowed_destinations: tuple[str, ...]
    contract_version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": SCHEMA_KIND_DATA_GRANT,
            "schema_version": self.schema_version,
            "grant_id": self.grant_id,
            "resource_id": self.resource_id,
            "snapshot_sha256": self.snapshot_sha256,
            "origin": self.origin,
            "permitted_operations": list(self.permitted_operations),
            "sensitivity": self.sensitivity,
            "row_limit": self.row_limit,
            "byte_limit": self.byte_limit,
            "retention": self.retention,
            "allowed_destinations": list(self.allowed_destinations),
            "contract_version": self.contract_version,
        }


@dataclass(frozen=True)
class Session:
    """OnlyWhen session: grants, mode, expiry, revocation."""

    schema_version: int
    session_id: str
    user_id: str
    agent: AgentIdentity
    mode: str
    runtime_identity: str
    policy_revision: str
    model_destination: Optional[ModelDestination]
    grant_ids: tuple[str, ...]
    started_at_unix: int
    expires_at_unix: int
    revoked_at_unix: Optional[int]
    contract_version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": SCHEMA_KIND_SESSION,
            "schema_version": self.schema_version,
            "session_id": self.session_id,
            "user_id": self.user_id,
            "agent": self.agent.to_dict(),
            "mode": self.mode,
            "runtime_identity": self.runtime_identity,
            "policy_revision": self.policy_revision,
            "model_destination": (
                None
                if self.model_destination is None
                else self.model_destination.to_dict()
            ),
            "grant_ids": list(self.grant_ids),
            "started_at_unix": self.started_at_unix,
            "expires_at_unix": self.expires_at_unix,
            "revoked_at_unix": self.revoked_at_unix,
            "contract_version": self.contract_version,
        }


@dataclass(frozen=True)
class Proposal:
    """Typed proposal. Edits create a new revision (invalidates prior auth)."""

    schema_version: int
    proposal_id: str
    revision: int
    session_id: str
    agent: AgentIdentity
    operation: str
    target: ProposalTarget
    canonical_arguments: dict[str, str]
    preconditions: tuple[str, ...]
    input_hashes: dict[str, str]
    evidence_hashes: dict[str, str]
    expected_effects: tuple[str, ...]
    expires_at_unix: int
    idempotency_key: str
    contract_version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": SCHEMA_KIND_PROPOSAL,
            "schema_version": self.schema_version,
            "proposal_id": self.proposal_id,
            "revision": self.revision,
            "session_id": self.session_id,
            "agent": self.agent.to_dict(),
            "operation": self.operation,
            "target": self.target.to_dict(),
            "canonical_arguments": dict(self.canonical_arguments),
            "preconditions": list(self.preconditions),
            "input_hashes": dict(self.input_hashes),
            "evidence_hashes": dict(self.evidence_hashes),
            "expected_effects": list(self.expected_effects),
            "expires_at_unix": self.expires_at_unix,
            "idempotency_key": self.idempotency_key,
            "contract_version": self.contract_version,
        }


@dataclass(frozen=True)
class AuthorizationReference:
    """Binds a human approval artifact to one proposal revision + contract hash.

    Not a client-supplied ``approved: true`` field. A revision bump on the
    proposal invalidates this reference for execution.
    """

    schema_version: int
    proposal_id: str
    proposal_revision: int
    contract_hash: str
    policy_revision: str
    executor_identity: str
    resource_ids: tuple[str, ...]
    expires_at_unix: int
    approval_artifact: str
    contract_version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_kind": SCHEMA_KIND_AUTHORIZATION_REFERENCE,
            "schema_version": self.schema_version,
            "proposal_id": self.proposal_id,
            "proposal_revision": self.proposal_revision,
            "contract_hash": self.contract_hash,
            "policy_revision": self.policy_revision,
            "executor_identity": self.executor_identity,
            "resource_ids": list(self.resource_ids),
            "expires_at_unix": self.expires_at_unix,
            "approval_artifact": self.approval_artifact,
            "contract_version": self.contract_version,
        }


_DATA_GRANT_FIELDS = {
    "schema_kind",
    "schema_version",
    "grant_id",
    "resource_id",
    "snapshot_sha256",
    "origin",
    "permitted_operations",
    "sensitivity",
    "row_limit",
    "byte_limit",
    "retention",
    "allowed_destinations",
    "contract_version",
}

_SESSION_FIELDS = {
    "schema_kind",
    "schema_version",
    "session_id",
    "user_id",
    "agent",
    "mode",
    "runtime_identity",
    "policy_revision",
    "model_destination",
    "grant_ids",
    "started_at_unix",
    "expires_at_unix",
    "revoked_at_unix",
    "contract_version",
}

_PROPOSAL_FIELDS = {
    "schema_kind",
    "schema_version",
    "proposal_id",
    "revision",
    "session_id",
    "agent",
    "operation",
    "target",
    "canonical_arguments",
    "preconditions",
    "input_hashes",
    "evidence_hashes",
    "expected_effects",
    "expires_at_unix",
    "idempotency_key",
    "contract_version",
}

_AUTH_REF_FIELDS = {
    "schema_kind",
    "schema_version",
    "proposal_id",
    "proposal_revision",
    "contract_hash",
    "policy_revision",
    "executor_identity",
    "resource_ids",
    "expires_at_unix",
    "approval_artifact",
    "contract_version",
}


def parse_data_grant(raw: Union[Mapping[str, Any], dict[str, Any]]) -> DataGrant:
    """Parse and validate a DataGrant document (unknown fields fail closed)."""
    obj = _require_dict(raw, "data_grant")
    _reject_unknown(obj, _DATA_GRANT_FIELDS, "data_grant")
    kind = _require_str(obj.get("schema_kind"), "data_grant.schema_kind")
    if kind != SCHEMA_KIND_DATA_GRANT:
        raise OnlyWhenSchemaError(
            f"data_grant.schema_kind must be {SCHEMA_KIND_DATA_GRANT!r}; got {kind!r}"
        )
    schema_version = _assert_schema_version(obj.get("schema_version"))
    contract_version = _assert_contract_version_binding(obj.get("contract_version"))
    ops = _require_first_pack_operations(
        obj.get("permitted_operations"), "permitted_operations"
    )
    dests_raw = _require_list(obj.get("allowed_destinations"), "allowed_destinations")
    dests = tuple(
        _require_str(item, f"allowed_destinations[{i}]") for i, item in enumerate(dests_raw)
    )
    if not dests:
        raise OnlyWhenSchemaError("allowed_destinations must be non-empty")
    sensitivity = _require_str(obj.get("sensitivity"), "sensitivity")
    if sensitivity not in SENSITIVITY_LEVELS:
        raise OnlyWhenSchemaError(
            f"sensitivity must be one of {sorted(SENSITIVITY_LEVELS)}; "
            f"got {sensitivity!r}"
        )
    byte_limit = _require_int(obj.get("byte_limit"), "byte_limit")
    if byte_limit < 1:
        raise OnlyWhenSchemaError("byte_limit must be >= 1")
    row_limit = _require_optional_int(obj.get("row_limit"), "row_limit")
    if row_limit is not None and row_limit < 1:
        raise OnlyWhenSchemaError("row_limit must be >= 1 when set")
    return DataGrant(
        schema_version=schema_version,
        grant_id=_require_id(obj.get("grant_id"), "grant_id"),
        resource_id=_require_id(obj.get("resource_id"), "resource_id"),
        snapshot_sha256=_require_sha256_hex(obj.get("snapshot_sha256"), "snapshot_sha256"),
        origin=_require_str(obj.get("origin"), "origin"),
        permitted_operations=ops,
        sensitivity=sensitivity,
        row_limit=row_limit,
        byte_limit=byte_limit,
        retention=_require_str(obj.get("retention"), "retention"),
        allowed_destinations=dests,
        contract_version=contract_version,
    )


def parse_session(raw: Union[Mapping[str, Any], dict[str, Any]]) -> Session:
    """Parse and validate a Session document (unknown fields fail closed)."""
    obj = _require_dict(raw, "session")
    _reject_unknown(obj, _SESSION_FIELDS, "session")
    kind = _require_str(obj.get("schema_kind"), "session.schema_kind")
    if kind != SCHEMA_KIND_SESSION:
        raise OnlyWhenSchemaError(
            f"session.schema_kind must be {SCHEMA_KIND_SESSION!r}; got {kind!r}"
        )
    schema_version = _assert_schema_version(obj.get("schema_version"))
    contract_version = _assert_contract_version_binding(obj.get("contract_version"))
    mode = _require_str(obj.get("mode"), "mode")
    if mode not in SESSION_MODES:
        raise OnlyWhenSchemaError(
            f"mode must be one of {sorted(SESSION_MODES)}; got {mode!r}"
        )
    grant_ids_raw = _require_list(obj.get("grant_ids"), "grant_ids")
    grant_ids = tuple(
        _require_id(item, f"grant_ids[{i}]") for i, item in enumerate(grant_ids_raw)
    )
    started = _require_int(obj.get("started_at_unix"), "started_at_unix")
    expires = _require_int(obj.get("expires_at_unix"), "expires_at_unix")
    if expires < started:
        raise OnlyWhenSchemaError("expires_at_unix must be >= started_at_unix")
    revoked = _require_optional_int(obj.get("revoked_at_unix"), "revoked_at_unix")
    return Session(
        schema_version=schema_version,
        session_id=_require_id(obj.get("session_id"), "session_id"),
        user_id=_require_id(obj.get("user_id"), "user_id"),
        agent=_parse_agent(obj.get("agent"), "agent"),
        mode=mode,
        runtime_identity=_require_str(obj.get("runtime_identity"), "runtime_identity"),
        policy_revision=_require_str(obj.get("policy_revision"), "policy_revision"),
        model_destination=_parse_model_destination(
            obj.get("model_destination"), "model_destination"
        ),
        grant_ids=grant_ids,
        started_at_unix=started,
        expires_at_unix=expires,
        revoked_at_unix=revoked,
        contract_version=contract_version,
    )


def parse_proposal(raw: Union[Mapping[str, Any], dict[str, Any]]) -> Proposal:
    """Parse and validate a Proposal document (unknown fields fail closed)."""
    obj = _require_dict(raw, "proposal")
    _reject_unknown(obj, _PROPOSAL_FIELDS, "proposal")
    kind = _require_str(obj.get("schema_kind"), "proposal.schema_kind")
    if kind != SCHEMA_KIND_PROPOSAL:
        raise OnlyWhenSchemaError(
            f"proposal.schema_kind must be {SCHEMA_KIND_PROPOSAL!r}; got {kind!r}"
        )
    schema_version = _assert_schema_version(obj.get("schema_version"))
    contract_version = _assert_contract_version_binding(obj.get("contract_version"))
    revision = _require_int(obj.get("revision"), "revision")
    if revision < 1:
        raise OnlyWhenSchemaError("revision must be >= 1")
    operation = _require_str(obj.get("operation"), "operation")
    if operation not in FIRST_PACK_OPERATIONS:
        raise OnlyWhenSchemaError(
            f"unknown proposal operation {operation!r}; "
            f"known: {sorted(FIRST_PACK_OPERATIONS)}"
        )
    preconditions_raw = _require_list(obj.get("preconditions"), "preconditions")
    preconditions = tuple(
        _require_str(item, f"preconditions[{i}]")
        for i, item in enumerate(preconditions_raw)
    )
    effects_raw = _require_list(obj.get("expected_effects"), "expected_effects")
    effects = tuple(
        _require_str(item, f"expected_effects[{i}]") for i, item in enumerate(effects_raw)
    )
    return Proposal(
        schema_version=schema_version,
        proposal_id=_require_id(obj.get("proposal_id"), "proposal_id"),
        revision=revision,
        session_id=_require_id(obj.get("session_id"), "session_id"),
        agent=_parse_agent(obj.get("agent"), "agent"),
        operation=operation,
        target=_parse_target(obj.get("target"), "target"),
        canonical_arguments=_require_str_map(
            obj.get("canonical_arguments"), "canonical_arguments"
        ),
        preconditions=preconditions,
        input_hashes=_require_sha256_map(obj.get("input_hashes"), "input_hashes"),
        evidence_hashes=_require_sha256_map(obj.get("evidence_hashes"), "evidence_hashes"),
        expected_effects=effects,
        expires_at_unix=_require_int(obj.get("expires_at_unix"), "expires_at_unix"),
        idempotency_key=_require_id(obj.get("idempotency_key"), "idempotency_key"),
        contract_version=contract_version,
    )


def parse_authorization_reference(
    raw: Union[Mapping[str, Any], dict[str, Any]],
) -> AuthorizationReference:
    """Parse and validate an AuthorizationReference (unknown fields fail closed)."""
    obj = _require_dict(raw, "authorization_reference")
    if "approved" in obj:
        # Never accept a client-supplied approved flag (checked before the
        # generic unknown-field refusal so the error names the invariant).
        raise OnlyWhenSchemaError(
            "authorization_reference must not contain client-supplied "
            "'approved' field; bind a genuine approval artifact instead"
        )
    _reject_unknown(obj, _AUTH_REF_FIELDS, "authorization_reference")
    kind = _require_str(obj.get("schema_kind"), "authorization_reference.schema_kind")
    if kind != SCHEMA_KIND_AUTHORIZATION_REFERENCE:
        raise OnlyWhenSchemaError(
            "authorization_reference.schema_kind must be "
            f"{SCHEMA_KIND_AUTHORIZATION_REFERENCE!r}; got {kind!r}"
        )
    schema_version = _assert_schema_version(obj.get("schema_version"))
    contract_version = _assert_contract_version_binding(obj.get("contract_version"))
    revision = _require_int(obj.get("proposal_revision"), "proposal_revision")
    if revision < 1:
        raise OnlyWhenSchemaError("proposal_revision must be >= 1")
    resources_raw = _require_list(obj.get("resource_ids"), "resource_ids")
    resources = tuple(
        _require_id(item, f"resource_ids[{i}]") for i, item in enumerate(resources_raw)
    )
    return AuthorizationReference(
        schema_version=schema_version,
        proposal_id=_require_id(obj.get("proposal_id"), "proposal_id"),
        proposal_revision=revision,
        contract_hash=_require_sha256_hex(obj.get("contract_hash"), "contract_hash"),
        policy_revision=_require_str(obj.get("policy_revision"), "policy_revision"),
        executor_identity=_require_str(
            obj.get("executor_identity"), "executor_identity"
        ),
        resource_ids=resources,
        expires_at_unix=_require_int(obj.get("expires_at_unix"), "expires_at_unix"),
        approval_artifact=_require_str(
            obj.get("approval_artifact"), "approval_artifact"
        ),
        contract_version=contract_version,
    )


def revise_proposal(
    proposal: Proposal,
    *,
    canonical_arguments: Optional[Mapping[str, str]] = None,
    target: Optional[ProposalTarget] = None,
    input_hashes: Optional[Mapping[str, str]] = None,
    evidence_hashes: Optional[Mapping[str, str]] = None,
    expected_effects: Optional[tuple[str, ...]] = None,
    expires_at_unix: Optional[int] = None,
    idempotency_key: Optional[str] = None,
) -> Proposal:
    """Return a new proposal with ``revision + 1`` (invalidates prior auth refs).

    When ``idempotency_key`` is omitted, a fresh revision-derived key is
    assigned so keys never collide across revisions. If revision ``N`` already
    holds ``{proposal_id}-r{N+1}``, the default path picks
    ``{proposal_id}-r{N+1}-n`` instead of reusing the prior key. An explicit
    key that equals the prior revision's key is refused.
    """
    next_revision = proposal.revision + 1
    if idempotency_key is None:
        new_key = default_revision_idempotency_key(
            proposal.proposal_id, next_revision
        )
        # P3: omit-key must not reuse a key that already equals the next
        # revision's default (e.g. revision N holding {id}-r{N+1}).
        if new_key == proposal.idempotency_key:
            new_key = _require_id(
                f"{proposal.proposal_id}-r{next_revision}-n",
                "idempotency_key",
            )
    else:
        new_key = _require_id(idempotency_key, "idempotency_key")
    if new_key == proposal.idempotency_key:
        raise OnlyWhenSchemaError(
            "idempotency_key must change across proposal revisions; "
            f"got reused key {new_key!r}"
        )
    return Proposal(
        schema_version=proposal.schema_version,
        proposal_id=proposal.proposal_id,
        revision=next_revision,
        session_id=proposal.session_id,
        agent=proposal.agent,
        operation=proposal.operation,
        target=target if target is not None else proposal.target,
        canonical_arguments=(
            dict(canonical_arguments)
            if canonical_arguments is not None
            else dict(proposal.canonical_arguments)
        ),
        preconditions=proposal.preconditions,
        input_hashes=(
            dict(input_hashes)
            if input_hashes is not None
            else dict(proposal.input_hashes)
        ),
        evidence_hashes=(
            dict(evidence_hashes)
            if evidence_hashes is not None
            else dict(proposal.evidence_hashes)
        ),
        expected_effects=(
            expected_effects
            if expected_effects is not None
            else proposal.expected_effects
        ),
        expires_at_unix=(
            expires_at_unix
            if expires_at_unix is not None
            else proposal.expires_at_unix
        ),
        idempotency_key=new_key,
        contract_version=proposal.contract_version,
    )


def authorization_reference_valid(
    auth: AuthorizationReference,
    proposal: Proposal,
    *,
    contract_hash: str,
    now_unix: int,
) -> bool:
    """Return whether ``auth`` still authorizes ``proposal``.

    ``contract_hash`` and ``now_unix`` are required (fail closed): callers
    must not silently skip expiry or contract-hash checks. A proposal
    revision bump, id mismatch, contract-hash mismatch, or expiry
    invalidates the reference. Does not inspect or invent an ``approved``
    flag.
    """
    expected_hash = _require_sha256_hex(contract_hash, "contract_hash")
    clock = _require_int(now_unix, "now_unix")
    if auth.proposal_id != proposal.proposal_id:
        return False
    if auth.proposal_revision != proposal.revision:
        return False
    if auth.contract_hash != expected_hash:
        return False
    # Inclusive expiry: now >= expires_at is expired (engine approval_is_valid).
    if clock >= auth.expires_at_unix:
        return False
    return True


def load_json_object(path: Path) -> dict[str, Any]:
    """Load a JSON object from disk, refusing duplicate keys."""
    text = path.read_text(encoding="utf-8")
    raw = json.loads(text, object_pairs_hook=_object_without_duplicates)
    return _require_dict(raw, path.name)


def round_trip_ok(obj: Union[Session, DataGrant, Proposal, AuthorizationReference]) -> bool:
    """Serialize → parse and require equality of ``to_dict()`` payloads."""
    payload = obj.to_dict()
    if isinstance(obj, Session):
        again = parse_session(payload)
    elif isinstance(obj, DataGrant):
        again = parse_data_grant(payload)
    elif isinstance(obj, Proposal):
        again = parse_proposal(payload)
    elif isinstance(obj, AuthorizationReference):
        again = parse_authorization_reference(payload)
    else:
        raise OnlyWhenSchemaError(f"unsupported round-trip type: {type(obj).__name__}")
    return again.to_dict() == payload


# Re-export for callers that pin contract binding explicitly.
DEFAULT_CONTRACT_VERSION_BINDING = CURRENT_CONTRACT_VERSION
