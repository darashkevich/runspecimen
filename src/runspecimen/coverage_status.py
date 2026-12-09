"""OnlyWhen coverage status schema (OW-M0-04).

Pure evaluation of five coverage dimensions for UI and policy. No model calls
and no live runtime proofs. Callers declare each dimension as supported or
unsupported; this module only computes mode, gaps, and whether the
protected-session badge is allowed.

Rules
-----
* Any unsupported dimension refuses the protected-session badge.
* When gateway / tool routing is present without runtime isolation, the mode
  label is ``integration_only`` (never a protected badge).
* Live docker proofs are out of scope here. Until those proofs pass, callers
  must keep ``runtime_isolation`` unsupported so protected mode refuses.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from runspecimen.errors import RunSpecimenError

CURRENT_COVERAGE_SCHEMA_VERSION = 1
SUPPORTED_COVERAGE_SCHEMA_VERSIONS = frozenset({1})

COVERAGE_DIMENSIONS: tuple[str, ...] = (
    "data_scope",
    "runtime_isolation",
    "tool_routing",
    "egress_policy",
    "approval_channel",
)

STATUS_SUPPORTED = "supported"
STATUS_UNSUPPORTED = "unsupported"
_VALID_STATUSES = frozenset({STATUS_SUPPORTED, STATUS_UNSUPPORTED})

MODE_PROTECTED = "protected"
MODE_INTEGRATION_ONLY = "integration_only"
MODE_UNPROTECTED = "unprotected"

# Honest default detail when OW-M0-03 docker proofs have not been run.
DOCKER_PROOFS_OUTSTANDING_DETAIL = (
    "Live docker host-home / trust / network proofs have not been run; "
    "protected mode must refuse until they pass."
)


class CoverageStatusError(RunSpecimenError):
    """Coverage status input failed validation (fail closed)."""


@dataclass(frozen=True)
class DimensionReport:
    """One coverage dimension and its declared support status."""

    dimension: str
    status: str
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {
            "dimension": self.dimension,
            "status": self.status,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class CoverageStatus:
    """Evaluated coverage snapshot for UI + policy."""

    schema_version: int
    dimensions: tuple[DimensionReport, ...]
    mode: str
    protected_session_badge: bool
    gaps: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "dimensions": [d.to_dict() for d in self.dimensions],
            "mode": self.mode,
            "protected_session_badge": self.protected_session_badge,
            "gaps": list(self.gaps),
        }


def _normalize_status(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise CoverageStatusError(f"{label} must be a non-empty string")
    if value not in _VALID_STATUSES:
        raise CoverageStatusError(
            f"{label} must be one of {sorted(_VALID_STATUSES)}; got {value!r}"
        )
    return value


def _assert_supported_schema_version(version: Any) -> int:
    if isinstance(version, bool) or not isinstance(version, int):
        raise CoverageStatusError("schema_version must be a JSON integer")
    if version not in SUPPORTED_COVERAGE_SCHEMA_VERSIONS:
        supported = ", ".join(
            str(v) for v in sorted(SUPPORTED_COVERAGE_SCHEMA_VERSIONS)
        )
        raise CoverageStatusError(
            f"unsupported coverage schema_version: {version} "
            f"(supported: {supported})"
        )
    return version


def evaluate_coverage_status(
    *,
    data_scope: str,
    runtime_isolation: str,
    tool_routing: str,
    egress_policy: str,
    approval_channel: str,
    gateway_routing_present: bool = False,
    details: Mapping[str, str] | None = None,
    schema_version: int = CURRENT_COVERAGE_SCHEMA_VERSION,
) -> CoverageStatus:
    """Evaluate the five coverage dimensions into mode + badge + gaps.

    ``gateway_routing_present`` is independent of the ``tool_routing``
    dimension status: a gateway may be present while still being incomplete
    or unsupported as a reviewed routing surface. Unsupported
    ``schema_version`` values fail closed.
    """
    version = _assert_supported_schema_version(schema_version)
    if not isinstance(gateway_routing_present, bool):
        raise CoverageStatusError("gateway_routing_present must be a bool")

    raw_statuses = {
        "data_scope": data_scope,
        "runtime_isolation": runtime_isolation,
        "tool_routing": tool_routing,
        "egress_policy": egress_policy,
        "approval_channel": approval_channel,
    }
    detail_map = dict(details or {})
    unknown_details = set(detail_map) - set(COVERAGE_DIMENSIONS)
    if unknown_details:
        raise CoverageStatusError(
            "unknown coverage detail keys: "
            + ", ".join(sorted(unknown_details))
        )

    reports: list[DimensionReport] = []
    gaps: list[str] = []
    for name in COVERAGE_DIMENSIONS:
        status = _normalize_status(raw_statuses[name], label=name)
        detail = detail_map.get(name, "")
        if not isinstance(detail, str):
            raise CoverageStatusError(f"details[{name!r}] must be a string")
        reports.append(DimensionReport(dimension=name, status=status, detail=detail))
        if status != STATUS_SUPPORTED:
            gaps.append(name)

    isolation_ok = runtime_isolation == STATUS_SUPPORTED
    all_supported = not gaps
    if gateway_routing_present and not isolation_ok:
        mode = MODE_INTEGRATION_ONLY
        badge = False
    elif all_supported:
        mode = MODE_PROTECTED
        badge = True
    else:
        mode = MODE_UNPROTECTED
        badge = False

    return CoverageStatus(
        schema_version=version,
        dimensions=tuple(reports),
        mode=mode,
        protected_session_badge=badge,
        gaps=tuple(gaps),
    )


def protected_badge_allowed(status: CoverageStatus) -> bool:
    """Return whether the protected-session badge may be shown."""
    return bool(status.protected_session_badge)
