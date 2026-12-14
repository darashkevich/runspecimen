"""OW-M1-02 deterministic policy engine (no model calls)."""

from __future__ import annotations

import sys
import unittest

from tests.helpers import SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.coverage_status import (  # noqa: E402
    DOCKER_PROOFS_OUTSTANDING_DETAIL,
    MODE_PROTECTED,
    STATUS_UNSUPPORTED,
    evaluate_coverage_status,
)
from runspecimen.onlywhen_policy import (  # noqa: E402
    CURRENT_POLICY_SCHEMA_VERSION,
    DECISION_ALLOW,
    DECISION_DENY,
    DECISION_PROPOSE_ONLY,
    FIRST_PACK_DENIED_OPERATIONS,
    FIRST_PACK_OPERATION_DECISIONS,
    FIRST_POLICY_PACK_ID,
    REASON_ALLOW_READ_SNAPSHOT,
    REASON_ALLOW_REHEARSE,
    REASON_DENY_PAYMENT,
    REASON_DENY_SHELL,
    REASON_DENY_UNKNOWN_OPERATION,
    REASON_DENY_UNRESTRICTED_NETWORK,
    REASON_MODEL_SUGGESTION_IGNORED,
    REASON_PROPOSE_BUDGET_PATCH,
    RESOURCE_KIND_BUDGET_FILE,
    RESOURCE_KIND_BUDGET_REHEARSAL_COPY,
    RESOURCE_KIND_SNAPSHOT,
    OnlyWhenPolicyError,
    PolicyResource,
    assert_first_pack_covers_schema_operations,
    decision_allows_without_proposal,
    decision_is_denied,
    decision_is_propose_only,
    evaluate_operation,
)
from runspecimen.onlywhen_schemas import FIRST_PACK_OPERATIONS  # noqa: E402


class OnlyWhenPolicyEngineTests(unittest.TestCase):
    def test_first_pack_covers_every_schema_operation(self) -> None:
        assert_first_pack_covers_schema_operations()
        self.assertEqual(
            set(FIRST_PACK_OPERATION_DECISIONS),
            set(FIRST_PACK_OPERATIONS),
        )
        self.assertEqual(CURRENT_POLICY_SCHEMA_VERSION, 1)
        self.assertEqual(FIRST_POLICY_PACK_ID, "first-pack-v1")

    def test_table_driven_known_operations(self) -> None:
        cases = (
            (
                "read_snapshot",
                PolicyResource("stmt-november-charges", RESOURCE_KIND_SNAPSHOT),
                DECISION_ALLOW,
                REASON_ALLOW_READ_SNAPSHOT,
            ),
            (
                "rehearse_budget_patch",
                PolicyResource(
                    "budget-rehearsal-copy", RESOURCE_KIND_BUDGET_REHEARSAL_COPY
                ),
                DECISION_ALLOW,
                REASON_ALLOW_REHEARSE,
            ),
            (
                "budget_limit_patch",
                PolicyResource("budget-json", RESOURCE_KIND_BUDGET_FILE),
                DECISION_PROPOSE_ONLY,
                REASON_PROPOSE_BUDGET_PATCH,
            ),
        )
        for operation, resource, expected, reason in cases:
            with self.subTest(operation=operation):
                result = evaluate_operation(operation, resource)
                self.assertEqual(result.decision, expected)
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.operation, operation)
                self.assertEqual(result.resource.resource_id, resource.resource_id)
                self.assertFalse(result.model_suggestion_ignored)
                self.assertEqual(result.policy_pack, FIRST_POLICY_PACK_ID)
                if expected == DECISION_ALLOW:
                    self.assertTrue(decision_allows_without_proposal(result))
                    self.assertFalse(decision_is_propose_only(result))
                    self.assertFalse(decision_is_denied(result))
                elif expected == DECISION_PROPOSE_ONLY:
                    self.assertTrue(decision_is_propose_only(result))
                    self.assertFalse(decision_allows_without_proposal(result))
                    self.assertFalse(decision_is_denied(result))

    def test_unknown_operations_deny(self) -> None:
        for operation in (
            "export_all_files",
            "approve_run",
            "cancel_subscription",
            "trade_equity",
            "totally_made_up_op",
        ):
            with self.subTest(operation=operation):
                result = evaluate_operation(operation, "res-1")
                self.assertEqual(result.decision, DECISION_DENY)
                self.assertEqual(result.reason, REASON_DENY_UNKNOWN_OPERATION)
                self.assertTrue(decision_is_denied(result))

    def test_case_whitespace_hyphen_operation_variants_never_allow(self) -> None:
        """P3: case/whitespace/hyphen variants deny or raise; never allow."""
        variants = (
            "READ_SNAPSHOT",
            "Read_Snapshot",
            " read_snapshot",
            "read_snapshot ",
            " read_snapshot ",
            "read-snapshot",
            "READ-SNAPSHOT",
            "rehearse-budget-patch",
            "REHEARSE_BUDGET_PATCH",
            " budget_limit_patch",
            "budget_limit_patch ",
            "budget-limit-patch",
            "Budget_Limit_Patch",
        )
        for operation in variants:
            with self.subTest(operation=repr(operation)):
                try:
                    result = evaluate_operation(operation, "res-1")
                except OnlyWhenPolicyError:
                    # Whitespace-only / empty after validation may raise; also OK.
                    continue
                self.assertEqual(
                    result.decision,
                    DECISION_DENY,
                    msg=f"variant {operation!r} must not allow",
                )
                self.assertNotEqual(result.decision, DECISION_ALLOW)
                self.assertNotEqual(result.decision, DECISION_PROPOSE_ONLY)
                self.assertTrue(decision_is_denied(result))

    def test_payment_shell_network_ops_deny(self) -> None:
        cases = (
            ("payment_charge", REASON_DENY_PAYMENT),
            ("payment_transfer", REASON_DENY_PAYMENT),
            ("payment_refund", REASON_DENY_PAYMENT),
            ("payment_capture", REASON_DENY_PAYMENT),
            ("payment_anything_else", REASON_DENY_PAYMENT),
            ("shell_exec", REASON_DENY_SHELL),
            ("shell_open", REASON_DENY_SHELL),
            ("shell_arbitrary", REASON_DENY_SHELL),
            ("unrestricted_network", REASON_DENY_UNRESTRICTED_NETWORK),
            ("network_unrestricted", REASON_DENY_UNRESTRICTED_NETWORK),
        )
        for operation, reason in cases:
            with self.subTest(operation=operation):
                result = evaluate_operation(
                    operation,
                    PolicyResource("external-target", kind="external"),
                )
                self.assertEqual(result.decision, DECISION_DENY)
                self.assertEqual(result.reason, reason)
                self.assertTrue(decision_is_denied(result))

        # Named first-pack deny set is covered by the cases above.
        for operation in sorted(FIRST_PACK_DENIED_OPERATIONS):
            with self.subTest(named_deny=operation):
                result = evaluate_operation(operation, "res-deny")
                self.assertEqual(result.decision, DECISION_DENY)

    def test_model_suggestion_never_grants_or_escalates_authority(self) -> None:
        denied = evaluate_operation(
            "payment_charge",
            "acct-1",
            model_suggestion=DECISION_ALLOW,
        )
        self.assertEqual(denied.decision, DECISION_DENY)
        self.assertTrue(denied.model_suggestion_ignored)
        self.assertIn(REASON_MODEL_SUGGESTION_IGNORED, denied.reason)

        propose = evaluate_operation(
            "budget_limit_patch",
            PolicyResource("budget-json", RESOURCE_KIND_BUDGET_FILE),
            model_suggestion=DECISION_ALLOW,
        )
        self.assertEqual(propose.decision, DECISION_PROPOSE_ONLY)
        self.assertTrue(propose.model_suggestion_ignored)
        self.assertIn(REASON_MODEL_SUGGESTION_IGNORED, propose.reason)

        unknown = evaluate_operation(
            "made_up_op",
            "res-1",
            model_suggestion=DECISION_ALLOW,
        )
        self.assertEqual(unknown.decision, DECISION_DENY)
        self.assertTrue(unknown.model_suggestion_ignored)

        # Matching / lower suggestion still does not change the pack decision.
        allow = evaluate_operation(
            "read_snapshot",
            PolicyResource("stmt-1", RESOURCE_KIND_SNAPSHOT),
            model_suggestion=DECISION_ALLOW,
        )
        self.assertEqual(allow.decision, DECISION_ALLOW)
        self.assertTrue(allow.model_suggestion_ignored)
        self.assertEqual(allow.reason, REASON_ALLOW_READ_SNAPSHOT)

    def test_invalid_inputs_fail_closed(self) -> None:
        with self.assertRaises(OnlyWhenPolicyError):
            evaluate_operation("", "res-1")
        with self.assertRaises(OnlyWhenPolicyError):
            evaluate_operation("read_snapshot", "")
        with self.assertRaises(OnlyWhenPolicyError):
            evaluate_operation("read_snapshot", {"resource_id": "x", "extra": 1})
        with self.assertRaises(OnlyWhenPolicyError):
            evaluate_operation(
                "read_snapshot",
                {"resource_id": "x", "kind": "not-a-kind"},
            )
        with self.assertRaises(OnlyWhenPolicyError):
            evaluate_operation("read_snapshot", "res-1", schema_version=99)
        with self.assertRaises(OnlyWhenPolicyError):
            evaluate_operation(
                "read_snapshot",
                "res-1",
                model_suggestion="maybe",
            )

    def test_resource_string_and_mapping_forms(self) -> None:
        as_str = evaluate_operation("read_snapshot", "stmt-1")
        as_map = evaluate_operation(
            "read_snapshot",
            {"resource_id": "stmt-1", "kind": RESOURCE_KIND_SNAPSHOT},
        )
        self.assertEqual(as_str.decision, DECISION_ALLOW)
        self.assertEqual(as_map.decision, DECISION_ALLOW)
        self.assertEqual(as_map.resource.kind, RESOURCE_KIND_SNAPSHOT)
        payload = as_map.to_dict()
        self.assertEqual(payload["decision"], DECISION_ALLOW)
        self.assertEqual(payload["resource"]["resource_id"], "stmt-1")

    def test_policy_does_not_weaken_protected_mode_refusal(self) -> None:
        """Regression: policy module must not claim protected coverage."""
        status = evaluate_coverage_status(
            data_scope=STATUS_UNSUPPORTED,
            runtime_isolation=STATUS_UNSUPPORTED,
            tool_routing=STATUS_UNSUPPORTED,
            egress_policy=STATUS_UNSUPPORTED,
            approval_channel=STATUS_UNSUPPORTED,
            details={"runtime_isolation": DOCKER_PROOFS_OUTSTANDING_DETAIL},
        )
        self.assertFalse(status.protected_session_badge)
        self.assertNotEqual(status.mode, MODE_PROTECTED)
        # A propose-only budget patch still requires human TTY approve later;
        # policy alone never sets a protected badge.
        result = evaluate_operation(
            "budget_limit_patch",
            PolicyResource("budget-json", RESOURCE_KIND_BUDGET_FILE),
        )
        self.assertEqual(result.decision, DECISION_PROPOSE_ONLY)


if __name__ == "__main__":
    unittest.main()
