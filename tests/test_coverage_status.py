"""OW-M0-04 coverage status schema: badge allow/deny matrix (no model calls)."""

from __future__ import annotations

import sys
import unittest

from tests.helpers import SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.coverage_status import (
    COVERAGE_DIMENSIONS,
    CURRENT_COVERAGE_SCHEMA_VERSION,
    DOCKER_PROOFS_OUTSTANDING_DETAIL,
    MODE_INTEGRATION_ONLY,
    MODE_PROTECTED,
    MODE_UNPROTECTED,
    STATUS_SUPPORTED,
    STATUS_UNSUPPORTED,
    SUPPORTED_COVERAGE_SCHEMA_VERSIONS,
    CoverageStatusError,
    evaluate_coverage_status,
    protected_badge_allowed,
)


def _all_supported(**overrides: str) -> dict[str, str]:
    base = {name: STATUS_SUPPORTED for name in COVERAGE_DIMENSIONS}
    base.update(overrides)
    return base


class CoverageStatusSchemaTests(unittest.TestCase):
    def test_five_dimensions_are_stable(self) -> None:
        self.assertEqual(
            COVERAGE_DIMENSIONS,
            (
                "data_scope",
                "runtime_isolation",
                "tool_routing",
                "egress_policy",
                "approval_channel",
            ),
        )
        self.assertEqual(CURRENT_COVERAGE_SCHEMA_VERSION, 1)
        self.assertEqual(SUPPORTED_COVERAGE_SCHEMA_VERSIONS, frozenset({1}))

    def test_unsupported_schema_version_fails_closed(self) -> None:
        with self.assertRaises(CoverageStatusError) as ctx:
            evaluate_coverage_status(**_all_supported(), schema_version=99)
        self.assertIn("unsupported coverage schema_version: 99", str(ctx.exception))
        with self.assertRaises(CoverageStatusError):
            evaluate_coverage_status(**_all_supported(), schema_version=True)  # type: ignore[arg-type]

    def test_all_supported_allows_protected_badge(self) -> None:
        status = evaluate_coverage_status(**_all_supported())
        self.assertEqual(status.mode, MODE_PROTECTED)
        self.assertTrue(status.protected_session_badge)
        self.assertTrue(protected_badge_allowed(status))
        self.assertEqual(status.gaps, ())
        self.assertEqual(len(status.dimensions), 5)
        self.assertEqual(
            [d.status for d in status.dimensions],
            [STATUS_SUPPORTED] * 5,
        )

    def test_each_unsupported_dimension_blocks_badge(self) -> None:
        for dimension in COVERAGE_DIMENSIONS:
            with self.subTest(dimension=dimension):
                status = evaluate_coverage_status(
                    **_all_supported(**{dimension: STATUS_UNSUPPORTED}),
                    details={dimension: f"{dimension} missing"},
                )
                self.assertFalse(status.protected_session_badge)
                self.assertIn(dimension, status.gaps)
                self.assertNotEqual(status.mode, MODE_PROTECTED)

    def test_gateway_without_isolation_is_integration_only(self) -> None:
        status = evaluate_coverage_status(
            **_all_supported(runtime_isolation=STATUS_UNSUPPORTED),
            gateway_routing_present=True,
            details={
                "runtime_isolation": "containment not established",
                "tool_routing": "gateway present",
            },
        )
        self.assertEqual(status.mode, MODE_INTEGRATION_ONLY)
        self.assertFalse(status.protected_session_badge)
        self.assertEqual(status.gaps, ("runtime_isolation",))

    def test_no_gateway_without_isolation_is_unprotected(self) -> None:
        status = evaluate_coverage_status(
            **_all_supported(runtime_isolation=STATUS_UNSUPPORTED),
            gateway_routing_present=False,
        )
        self.assertEqual(status.mode, MODE_UNPROTECTED)
        self.assertFalse(status.protected_session_badge)

    def test_gateway_with_full_isolation_stays_protected(self) -> None:
        status = evaluate_coverage_status(
            **_all_supported(),
            gateway_routing_present=True,
        )
        self.assertEqual(status.mode, MODE_PROTECTED)
        self.assertTrue(status.protected_session_badge)

    def test_docker_proofs_outstanding_default_refuses_badge(self) -> None:
        """Honest M0 posture: docker chosen, live proofs not run → refuse."""
        status = evaluate_coverage_status(
            **_all_supported(runtime_isolation=STATUS_UNSUPPORTED),
            details={"runtime_isolation": DOCKER_PROOFS_OUTSTANDING_DETAIL},
        )
        self.assertFalse(status.protected_session_badge)
        self.assertEqual(status.mode, MODE_UNPROTECTED)
        self.assertIn(DOCKER_PROOFS_OUTSTANDING_DETAIL, status.dimensions[1].detail)

    def test_to_dict_round_trip_shape(self) -> None:
        status = evaluate_coverage_status(
            **_all_supported(egress_policy=STATUS_UNSUPPORTED),
            details={"egress_policy": "no allowlist"},
        )
        payload = status.to_dict()
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["mode"], MODE_UNPROTECTED)
        self.assertFalse(payload["protected_session_badge"])
        self.assertEqual(payload["gaps"], ["egress_policy"])
        self.assertEqual(len(payload["dimensions"]), 5)

    def test_unknown_status_fails_closed(self) -> None:
        with self.assertRaises(CoverageStatusError) as ctx:
            evaluate_coverage_status(**_all_supported(data_scope="partial"))
        self.assertIn("data_scope", str(ctx.exception))

    def test_unknown_detail_key_fails_closed(self) -> None:
        with self.assertRaises(CoverageStatusError) as ctx:
            evaluate_coverage_status(
                **_all_supported(),
                details={"not_a_dimension": "x"},
            )
        self.assertIn("unknown coverage detail keys", str(ctx.exception))

    def test_badge_matrix_summary(self) -> None:
        """Compact allow/deny matrix for the three session modes."""
        cases = [
            (_all_supported(), False, MODE_PROTECTED, True),
            (
                _all_supported(runtime_isolation=STATUS_UNSUPPORTED),
                True,
                MODE_INTEGRATION_ONLY,
                False,
            ),
            (
                _all_supported(approval_channel=STATUS_UNSUPPORTED),
                False,
                MODE_UNPROTECTED,
                False,
            ),
            (
                _all_supported(
                    data_scope=STATUS_UNSUPPORTED,
                    runtime_isolation=STATUS_UNSUPPORTED,
                ),
                True,
                MODE_INTEGRATION_ONLY,
                False,
            ),
        ]
        for dims, gateway, mode, badge in cases:
            with self.subTest(mode=mode, gateway=gateway, dims=dims):
                status = evaluate_coverage_status(
                    **dims, gateway_routing_present=gateway
                )
                self.assertEqual(status.mode, mode)
                self.assertEqual(status.protected_session_badge, badge)


if __name__ == "__main__":
    unittest.main()
