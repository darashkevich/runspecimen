"""OnlyWhen deterministic policy engine (OW-M1-02).

Pure ``operation + resource → decision`` evaluation for the first policy pack.
No model calls. LLM / agent suggestions never grant or escalate authority.

Decisions
---------
* ``allow`` — operation may proceed under an existing grant without a new
  human authorization for that mutation.
* ``propose_only`` — agent may form a typed proposal; execution still requires
  the existing TTY ``APPROVE`` lifecycle (never agent-typed).
* ``deny`` — refused. Unknown operations and first-pack dangerous classes
  (payment / shell / unrestricted network) always deny.

Fail closed
-----------
Empty or invalid operation / resource inputs deny. Missing pack entries deny.
A ``model_suggestion`` argument is accepted only so callers can prove it is
ignored for authority — it never upgrades ``deny`` or ``propose_only``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Union

from runspecimen.errors import RunSpecimenError
from runspecimen.onlywhen_schemas import FIRST_PACK_OPERATIONS

CURRENT_POLICY_SCHEMA_VERSION = 1
SUPPORTED_POLICY_SCHEMA_VERSIONS = frozenset({1})

DECISION_ALLOW = "allow"
DECISION_PROPOSE_ONLY = "propose_only"
DECISION_DENY = "deny"
DECISIONS = frozenset({DECISION_ALLOW, DECISION_PROPOSE_ONLY, DECISION_DENY})

FIRST_POLICY_PACK_ID = "first-pack-v1"
FIRST_POLICY_PACK_REVISION = "1"

# Resource kinds recognized by the first pack. Unknown kinds fail closed in
# parse_policy_resource (OnlyWhenPolicyError); they do not evaluate by
# operation alone. Known kinds are recorded on PolicyResource for audits.
RESOURCE_KIND_SNAPSHOT = "snapshot"
RESOURCE_KIND_BUDGET_FILE = "budget_file"
RESOURCE_KIND_BUDGET_REHEARSAL_COPY = "budget_rehearsal_copy"
RESOURCE_KIND_EXTERNAL = "external"
RESOURCE_KIND_OTHER = "other"
KNOWN_RESOURCE_KINDS = frozenset(
    {
        RESOURCE_KIND_SNAPSHOT,
        RESOURCE_KIND_BUDGET_FILE,
        RESOURCE_KIND_BUDGET_REHEARSAL_COPY,
        RESOURCE_KIND_EXTERNAL,
        RESOURCE_KIND_OTHER,
    }
)

# Closed first-pack decisions for FIRST_PACK_OPERATIONS. Every known op must
# appear here; missing entries fail closed to deny at evaluate time.
FIRST_PACK_OPERATION_DECISIONS: dict[str, str] = {
    "read_snapshot": DECISION_ALLOW,
    "rehearse_budget_patch": DECISION_ALLOW,
    "budget_limit_patch": DECISION_PROPOSE_ONLY,
}

# Named dangerous operations denied in the first policy pack. These are not
# FIRST_PACK_OPERATIONS (schema validators reject them on grants/proposals);
# the policy engine still names them so callers get an explicit deny reason
# rather than a generic unknown-op path.
FIRST_PACK_DENIED_OPERATIONS: frozenset[str] = frozenset(
    {
        "payment_charge",
        "payment_transfer",
        "payment_refund",
        "payment_capture",
        "shell_exec",
        "shell_open",
        "unrestricted_network",
        "network_unrestricted",
    }
)

REASON_ALLOW_READ_SNAPSHOT = "first_pack_allow_read_snapshot"
REASON_ALLOW_REHEARSE = "first_pack_allow_rehearse_on_copy"
REASON_PROPOSE_BUDGET_PATCH = "first_pack_propose_only_budget_limit_patch"
REASON_DENY_UNKNOWN_OPERATION = "unknown_operation_denied"
REASON_DENY_PAYMENT = "first_pack_deny_payment"
REASON_DENY_SHELL = "first_pack_deny_shell"
REASON_DENY_UNRESTRICTED_NETWORK = "first_pack_deny_unrestricted_network"
REASON_DENY_MISSING_PACK_ENTRY = "known_operation_missing_pack_entry"
REASON_MODEL_SUGGESTION_IGNORED = "model_suggestion_ignored_for_authority"

_MAX_STRING_CHARS = 16 * 1024


class OnlyWhenPolicyError(RunSpecimenError):
    """OnlyWhen policy input failed validation (fail closed)."""


@dataclass(frozen=True)
class PolicyResource:
    """Resource identity presented to the policy engine."""

    resource_id: str
    kind: str = RESOURCE_KIND_OTHER

    def to_dict(self) -> dict[str, str]:
        return {"resource_id": self.resource_id, "kind": self.kind}


@dataclass(frozen=True)
class PolicyDecisionResult:
    """Deterministic policy outcome for one operation + resource pair."""

    schema_version: int
    decision: str
    operation: str
    resource: PolicyResource
    policy_pack: str
    policy_revision: str
    reason: str
    model_suggestion_ignored: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "decision": self.decision,
            "operation": self.operation,
            "resource": self.resource.to_dict(),
            "policy_pack": self.policy_pack,
            "policy_revision": self.policy_revision,
            "reason": self.reason,
            "model_suggestion_ignored": self.model_suggestion_ignored,
        }


def _require_nonempty_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise OnlyWhenPolicyError(f"{label} must be a non-empty string")
    if "\x00" in value:
        raise OnlyWhenPolicyError(f"{label} must not contain NUL bytes")
    if len(value) > _MAX_STRING_CHARS:
        raise OnlyWhenPolicyError(
            f"{label} exceeds max length {_MAX_STRING_CHARS} characters"
        )
    return value


def parse_policy_resource(raw: Union[PolicyResource, Mapping[str, Any], str]) -> PolicyResource:
    """Normalize a resource argument; invalid input fails closed."""
    if isinstance(raw, PolicyResource):
        resource_id = _require_nonempty_str(raw.resource_id, "resource_id")
        kind = _require_nonempty_str(raw.kind, "resource.kind")
        if kind not in KNOWN_RESOURCE_KINDS:
            raise OnlyWhenPolicyError(
                f"unknown resource.kind {kind!r}; known: {sorted(KNOWN_RESOURCE_KINDS)}"
            )
        return PolicyResource(resource_id=resource_id, kind=kind)
    if isinstance(raw, str):
        return PolicyResource(
            resource_id=_require_nonempty_str(raw, "resource_id"),
            kind=RESOURCE_KIND_OTHER,
        )
    if isinstance(raw, Mapping):
        unknown = sorted(set(raw) - {"resource_id", "kind"})
        if unknown:
            raise OnlyWhenPolicyError(
                f"resource contains unknown field(s): {', '.join(unknown)}"
            )
        resource_id = _require_nonempty_str(raw.get("resource_id"), "resource_id")
        kind_raw = raw.get("kind", RESOURCE_KIND_OTHER)
        kind = _require_nonempty_str(kind_raw, "resource.kind")
        if kind not in KNOWN_RESOURCE_KINDS:
            raise OnlyWhenPolicyError(
                f"unknown resource.kind {kind!r}; known: {sorted(KNOWN_RESOURCE_KINDS)}"
            )
        return PolicyResource(resource_id=resource_id, kind=kind)
    raise OnlyWhenPolicyError(
        "resource must be a PolicyResource, mapping, or non-empty string"
    )


def _deny_reason_for_named_dangerous(operation: str) -> Optional[str]:
    """Return a deny reason for first-pack payment / shell / network ops."""
    if operation.startswith("payment_"):
        return REASON_DENY_PAYMENT
    if operation.startswith("shell_"):
        return REASON_DENY_SHELL
    if operation in {"unrestricted_network", "network_unrestricted"}:
        return REASON_DENY_UNRESTRICTED_NETWORK
    if operation in FIRST_PACK_DENIED_OPERATIONS:
        # Named entries without the prefixes above (should not happen).
        return REASON_DENY_UNRESTRICTED_NETWORK
    return None


def _decision_for_first_pack_operation(operation: str) -> tuple[str, str]:
    """Return (decision, reason) for a known first-pack operation."""
    decision = FIRST_PACK_OPERATION_DECISIONS.get(operation)
    if decision is None:
        # Known schema op missing from pack table — fail closed.
        return DECISION_DENY, REASON_DENY_MISSING_PACK_ENTRY
    if operation == "read_snapshot":
        return decision, REASON_ALLOW_READ_SNAPSHOT
    if operation == "rehearse_budget_patch":
        return decision, REASON_ALLOW_REHEARSE
    if operation == "budget_limit_patch":
        return decision, REASON_PROPOSE_BUDGET_PATCH
    return decision, REASON_DENY_MISSING_PACK_ENTRY


def _suggestion_would_escalate(decision: str, suggestion: str) -> bool:
    """True when a model suggestion tries to grant more authority than policy."""
    rank = {
        DECISION_DENY: 0,
        DECISION_PROPOSE_ONLY: 1,
        DECISION_ALLOW: 2,
    }
    return rank.get(suggestion, -1) > rank.get(decision, -1)


def assert_first_pack_covers_schema_operations() -> None:
    """Invariant: every FIRST_PACK_OPERATIONS name has a pack decision."""
    missing = sorted(FIRST_PACK_OPERATIONS - set(FIRST_PACK_OPERATION_DECISIONS))
    extra = sorted(set(FIRST_PACK_OPERATION_DECISIONS) - FIRST_PACK_OPERATIONS)
    if missing or extra:
        raise OnlyWhenPolicyError(
            "FIRST_PACK_OPERATION_DECISIONS must match FIRST_PACK_OPERATIONS; "
            f"missing={missing!r} extra={extra!r}"
        )
    for op, decision in FIRST_PACK_OPERATION_DECISIONS.items():
        if decision not in DECISIONS:
            raise OnlyWhenPolicyError(
                f"invalid decision {decision!r} for operation {op!r}"
            )


def evaluate_operation(
    operation: Any,
    resource: Union[PolicyResource, Mapping[str, Any], str],
    *,
    model_suggestion: Optional[str] = None,
    schema_version: int = CURRENT_POLICY_SCHEMA_VERSION,
) -> PolicyDecisionResult:
    """Map ``operation + resource`` to allow / propose_only / deny.

    ``model_suggestion`` is never used to grant or escalate authority. When
    present it is recorded as ignored; the deterministic pack decision wins.
    """
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise OnlyWhenPolicyError("schema_version must be a JSON integer")
    if schema_version not in SUPPORTED_POLICY_SCHEMA_VERSIONS:
        supported = ", ".join(
            str(v) for v in sorted(SUPPORTED_POLICY_SCHEMA_VERSIONS)
        )
        raise OnlyWhenPolicyError(
            f"unsupported policy schema_version: {schema_version} "
            f"(supported: {supported})"
        )

    op = _require_nonempty_str(operation, "operation")
    parsed_resource = parse_policy_resource(resource)

    suggestion_ignored = False
    normalized_suggestion: Optional[str] = None
    if model_suggestion is not None:
        suggestion_ignored = True
        if not isinstance(model_suggestion, str) or not model_suggestion:
            raise OnlyWhenPolicyError(
                "model_suggestion must be a non-empty string when provided"
            )
        if model_suggestion not in DECISIONS:
            raise OnlyWhenPolicyError(
                f"model_suggestion must be one of {sorted(DECISIONS)}; "
                f"got {model_suggestion!r}"
            )
        normalized_suggestion = model_suggestion

    dangerous_reason = _deny_reason_for_named_dangerous(op)
    if dangerous_reason is not None:
        decision = DECISION_DENY
        reason = dangerous_reason
    elif op in FIRST_PACK_OPERATIONS:
        decision, reason = _decision_for_first_pack_operation(op)
    else:
        decision = DECISION_DENY
        reason = REASON_DENY_UNKNOWN_OPERATION

    # Authority invariant: never escalate based on model output.
    if normalized_suggestion is not None and _suggestion_would_escalate(
        decision, normalized_suggestion
    ):
        if REASON_MODEL_SUGGESTION_IGNORED not in reason:
            reason = f"{reason};{REASON_MODEL_SUGGESTION_IGNORED}"

    return PolicyDecisionResult(
        schema_version=schema_version,
        decision=decision,
        operation=op,
        resource=parsed_resource,
        policy_pack=FIRST_POLICY_PACK_ID,
        policy_revision=FIRST_POLICY_PACK_REVISION,
        reason=reason,
        model_suggestion_ignored=suggestion_ignored,
    )


def decision_allows_without_proposal(result: PolicyDecisionResult) -> bool:
    """True only for deterministic ``allow`` (never for model suggestions)."""
    return result.decision == DECISION_ALLOW


def decision_is_propose_only(result: PolicyDecisionResult) -> bool:
    return result.decision == DECISION_PROPOSE_ONLY


def decision_is_denied(result: PolicyDecisionResult) -> bool:
    return result.decision == DECISION_DENY


# Fail closed at import if pack table drifts from schema ops.
assert_first_pack_covers_schema_operations()
