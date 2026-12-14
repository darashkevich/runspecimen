"""OW-M1-01 Session / DataGrant / Proposal schemas (no model calls)."""

from __future__ import annotations

import copy
import json
import sys
import unittest

from tests.helpers import ROOT, SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.coverage_status import (  # noqa: E402
    DOCKER_PROOFS_OUTSTANDING_DETAIL,
    MODE_PROTECTED,
    STATUS_UNSUPPORTED,
    evaluate_coverage_status,
)
from runspecimen.onlywhen_schemas import (  # noqa: E402
    CURRENT_ONLYWHEN_SCHEMA_VERSION,
    DEFAULT_CONTRACT_VERSION_BINDING,
    FIRST_PACK_OPERATIONS,
    SCHEMA_KIND_AUTHORIZATION_REFERENCE,
    SCHEMA_KIND_DATA_GRANT,
    SCHEMA_KIND_PROPOSAL,
    SCHEMA_KIND_SESSION,
    SUPPORTED_ONLYWHEN_SCHEMA_VERSIONS,
    OnlyWhenSchemaError,
    authorization_reference_valid,
    default_revision_idempotency_key,
    load_json_object,
    parse_authorization_reference,
    parse_data_grant,
    parse_proposal,
    parse_session,
    revise_proposal,
    round_trip_ok,
)
from runspecimen.schema import CURRENT_CONTRACT_VERSION  # noqa: E402

FIXTURES = ROOT / "docs" / "onlywhen" / "fixtures" / "schemas"

_MATCHING_CONTRACT_HASH = (
    "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
)


def _auth_ok(auth, proposal, *, now_unix: int | None = None) -> bool:
    # Equality is expired; default to one second before expiry for "still valid".
    clock = auth.expires_at_unix - 1 if now_unix is None else now_unix
    return authorization_reference_valid(
        auth,
        proposal,
        contract_hash=_MATCHING_CONTRACT_HASH,
        now_unix=clock,
        executor_identity=auth.executor_identity,
        policy_revision=auth.policy_revision,
        resource_ids=auth.resource_ids,
    )


class OnlyWhenSchemaFixtureTests(unittest.TestCase):
    def test_round_trip_fixtures_validate(self) -> None:
        session = parse_session(load_json_object(FIXTURES / "session.v1.json"))
        grant = parse_data_grant(load_json_object(FIXTURES / "data-grant.v1.json"))
        proposal = parse_proposal(load_json_object(FIXTURES / "proposal.v1.json"))
        auth = parse_authorization_reference(
            load_json_object(FIXTURES / "authorization-reference.v1.json")
        )

        self.assertTrue(round_trip_ok(session))
        self.assertTrue(round_trip_ok(grant))
        self.assertTrue(round_trip_ok(proposal))
        self.assertTrue(round_trip_ok(auth))

        self.assertEqual(session.schema_version, CURRENT_ONLYWHEN_SCHEMA_VERSION)
        self.assertEqual(session.contract_version, CURRENT_CONTRACT_VERSION)
        self.assertEqual(session.contract_version, DEFAULT_CONTRACT_VERSION_BINDING)
        self.assertEqual(session.mode, "propose_changes")
        self.assertEqual(session.session_id, proposal.session_id)
        self.assertEqual(grant.to_dict()["schema_kind"], SCHEMA_KIND_DATA_GRANT)
        self.assertEqual(proposal.revision, 1)
        self.assertEqual(auth.proposal_revision, 1)
        self.assertTrue(_auth_ok(auth, proposal))

    def test_fixture_kinds_are_stable(self) -> None:
        self.assertEqual(SUPPORTED_ONLYWHEN_SCHEMA_VERSIONS, frozenset({1}))
        self.assertEqual(CURRENT_ONLYWHEN_SCHEMA_VERSION, 1)
        docs = {
            "session.v1.json": SCHEMA_KIND_SESSION,
            "data-grant.v1.json": SCHEMA_KIND_DATA_GRANT,
            "proposal.v1.json": SCHEMA_KIND_PROPOSAL,
            "authorization-reference.v1.json": SCHEMA_KIND_AUTHORIZATION_REFERENCE,
        }
        for name, kind in docs.items():
            with self.subTest(name=name):
                raw = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
                self.assertEqual(raw["schema_kind"], kind)
                self.assertEqual(raw["contract_version"], 1)


class OnlyWhenUnknownFieldPolicyTests(unittest.TestCase):
    def test_unknown_fields_fail_closed_on_each_object(self) -> None:
        parsers = (
            ("session.v1.json", parse_session, "session"),
            ("data-grant.v1.json", parse_data_grant, "data_grant"),
            ("proposal.v1.json", parse_proposal, "proposal"),
            (
                "authorization-reference.v1.json",
                parse_authorization_reference,
                "authorization_reference",
            ),
        )
        for name, parser, label in parsers:
            with self.subTest(name=name):
                raw = load_json_object(FIXTURES / name)
                polluted = copy.deepcopy(raw)
                polluted["smuggled"] = "nope"
                with self.assertRaises(OnlyWhenSchemaError) as ctx:
                    parser(polluted)
                self.assertIn("unknown field", str(ctx.exception))
                self.assertIn("smuggled", str(ctx.exception))
                self.assertIn(label, str(ctx.exception))

    def test_nested_unknown_agent_field_fails_closed(self) -> None:
        raw = load_json_object(FIXTURES / "session.v1.json")
        raw["agent"]["extra"] = True
        with self.assertRaises(OnlyWhenSchemaError) as ctx:
            parse_session(raw)
        self.assertIn("unknown field", str(ctx.exception))

    def test_unsupported_schema_and_contract_versions_fail_closed(self) -> None:
        raw = load_json_object(FIXTURES / "session.v1.json")
        bad_schema = copy.deepcopy(raw)
        bad_schema["schema_version"] = 99
        with self.assertRaises(OnlyWhenSchemaError) as ctx:
            parse_session(bad_schema)
        self.assertIn("unsupported OnlyWhen schema_version: 99", str(ctx.exception))

        bad_contract = copy.deepcopy(raw)
        bad_contract["contract_version"] = 2
        with self.assertRaises(OnlyWhenSchemaError) as ctx:
            parse_session(bad_contract)
        message = str(ctx.exception)
        self.assertIn("unsupported contract_version binding: 2", message)
        self.assertIn(
            f"OnlyWhen requires contract_version == {CURRENT_CONTRACT_VERSION}",
            message,
        )


class ContractVersionPinTests(unittest.TestCase):
    def test_contract_binding_pins_current_not_supported_set(self) -> None:
        """P2-2: future engine contract v2 must not auto-accept OnlyWhen docs."""
        self.assertEqual(CURRENT_CONTRACT_VERSION, 1)
        raw = load_json_object(FIXTURES / "data-grant.v1.json")
        raw["contract_version"] = CURRENT_CONTRACT_VERSION + 1
        with self.assertRaises(OnlyWhenSchemaError) as ctx:
            parse_data_grant(raw)
        self.assertIn(
            f"OnlyWhen requires contract_version == {CURRENT_CONTRACT_VERSION}",
            str(ctx.exception),
        )


class FirstPackOperationTests(unittest.TestCase):
    def test_data_grant_unknown_permitted_operation_fails_closed(self) -> None:
        """P2-3: DataGrant ops use the same closed first-pack set as Proposal."""
        raw = load_json_object(FIXTURES / "data-grant.v1.json")
        raw["permitted_operations"] = ["shell_exec"]
        with self.assertRaises(OnlyWhenSchemaError) as ctx:
            parse_data_grant(raw)
        self.assertIn("unknown permitted_operations operation", str(ctx.exception))
        self.assertIn("shell_exec", str(ctx.exception))

    def test_proposal_unknown_operation_fails_closed(self) -> None:
        raw = load_json_object(FIXTURES / "proposal.v1.json")
        raw["operation"] = "unrestricted_network"
        with self.assertRaises(OnlyWhenSchemaError) as ctx:
            parse_proposal(raw)
        self.assertIn("unknown proposal operation", str(ctx.exception))

    def test_first_pack_set_is_closed_and_shared(self) -> None:
        self.assertEqual(
            FIRST_PACK_OPERATIONS,
            frozenset(
                {
                    "budget_limit_patch",
                    "read_snapshot",
                    "rehearse_budget_patch",
                }
            ),
        )
        grant = parse_data_grant(load_json_object(FIXTURES / "data-grant.v1.json"))
        proposal = parse_proposal(load_json_object(FIXTURES / "proposal.v1.json"))
        for op in grant.permitted_operations:
            self.assertIn(op, FIRST_PACK_OPERATIONS)
        self.assertIn(proposal.operation, FIRST_PACK_OPERATIONS)


class ProposalRevisionInvalidatesAuthTests(unittest.TestCase):
    def test_revision_bump_invalidates_prior_authorization_reference(self) -> None:
        proposal = parse_proposal(load_json_object(FIXTURES / "proposal.v1.json"))
        auth = parse_authorization_reference(
            load_json_object(FIXTURES / "authorization-reference.v1.json")
        )
        self.assertTrue(_auth_ok(auth, proposal))

        revised = revise_proposal(
            proposal,
            canonical_arguments={
                **proposal.canonical_arguments,
                "limit_eur_after": "41.00",
            },
        )
        self.assertEqual(revised.revision, 2)
        self.assertEqual(revised.proposal_id, proposal.proposal_id)
        self.assertFalse(_auth_ok(auth, revised))
        # Prior revision still matches the old object.
        self.assertTrue(_auth_ok(auth, proposal))

    def test_revise_proposal_defaults_to_fresh_idempotency_key(self) -> None:
        """P2-4: revision bump must not reuse the prior idempotency_key."""
        proposal = parse_proposal(load_json_object(FIXTURES / "proposal.v1.json"))
        revised = revise_proposal(proposal)
        self.assertEqual(revised.revision, 2)
        expected = default_revision_idempotency_key(proposal.proposal_id, 2)
        self.assertEqual(revised.idempotency_key, expected)
        self.assertNotEqual(revised.idempotency_key, proposal.idempotency_key)

    def test_revise_proposal_refuses_reused_idempotency_key(self) -> None:
        proposal = parse_proposal(load_json_object(FIXTURES / "proposal.v1.json"))
        with self.assertRaises(OnlyWhenSchemaError) as ctx:
            revise_proposal(proposal, idempotency_key=proposal.idempotency_key)
        self.assertIn("must change across proposal revisions", str(ctx.exception))

    def test_revise_proposal_omit_key_avoids_next_revision_default_collision(self) -> None:
        """P3: if revision N already holds {id}-r{N+1}, omit-key must not reuse it."""
        raw = load_json_object(FIXTURES / "proposal.v1.json")
        colliding = default_revision_idempotency_key(raw["proposal_id"], 2)
        raw["idempotency_key"] = colliding
        proposal = parse_proposal(raw)
        self.assertEqual(proposal.revision, 1)
        self.assertEqual(proposal.idempotency_key, colliding)

        revised = revise_proposal(proposal)
        self.assertEqual(revised.revision, 2)
        self.assertNotEqual(revised.idempotency_key, proposal.idempotency_key)
        self.assertEqual(
            revised.idempotency_key,
            f"{proposal.proposal_id}-r2-n",
        )

    def test_contract_hash_and_now_unix_are_required(self) -> None:
        """P2-1: omitting contract_hash or now_unix must not silently skip checks."""
        proposal = parse_proposal(load_json_object(FIXTURES / "proposal.v1.json"))
        auth = parse_authorization_reference(
            load_json_object(FIXTURES / "authorization-reference.v1.json")
        )
        with self.assertRaises(TypeError):
            authorization_reference_valid(auth, proposal)  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            authorization_reference_valid(  # type: ignore[call-arg]
                auth, proposal, contract_hash=_MATCHING_CONTRACT_HASH
            )
        with self.assertRaises(TypeError):
            authorization_reference_valid(  # type: ignore[call-arg]
                auth, proposal, now_unix=auth.expires_at_unix
            )
        with self.assertRaises(TypeError):
            authorization_reference_valid(  # type: ignore[call-arg]
                auth,
                proposal,
                contract_hash=_MATCHING_CONTRACT_HASH,
                now_unix=auth.expires_at_unix - 1,
            )

    def test_contract_hash_mismatch_and_expiry_invalidate(self) -> None:
        proposal = parse_proposal(load_json_object(FIXTURES / "proposal.v1.json"))
        auth = parse_authorization_reference(
            load_json_object(FIXTURES / "authorization-reference.v1.json")
        )
        pinned = dict(
            executor_identity=auth.executor_identity,
            policy_revision=auth.policy_revision,
            resource_ids=auth.resource_ids,
        )
        self.assertFalse(
            authorization_reference_valid(
                auth,
                proposal,
                contract_hash="ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
                now_unix=auth.expires_at_unix - 1,
                **pinned,
            )
        )
        self.assertFalse(
            authorization_reference_valid(
                auth,
                proposal,
                contract_hash=_MATCHING_CONTRACT_HASH,
                now_unix=auth.expires_at_unix + 1,
                **pinned,
            )
        )
        # Expired at equality.
        self.assertFalse(
            authorization_reference_valid(
                auth,
                proposal,
                contract_hash=_MATCHING_CONTRACT_HASH,
                now_unix=auth.expires_at_unix,
                **pinned,
            )
        )
        self.assertTrue(
            authorization_reference_valid(
                auth,
                proposal,
                contract_hash=_MATCHING_CONTRACT_HASH,
                now_unix=auth.expires_at_unix - 1,
                **pinned,
            )
        )

    def test_executor_policy_resource_mismatch_invalidate(self) -> None:
        proposal = parse_proposal(load_json_object(FIXTURES / "proposal.v1.json"))
        auth = parse_authorization_reference(
            load_json_object(FIXTURES / "authorization-reference.v1.json")
        )
        base = dict(
            contract_hash=_MATCHING_CONTRACT_HASH,
            now_unix=auth.expires_at_unix - 1,
            executor_identity=auth.executor_identity,
            policy_revision=auth.policy_revision,
            resource_ids=auth.resource_ids,
        )
        self.assertFalse(
            authorization_reference_valid(
                auth,
                proposal,
                **{**base, "executor_identity": "evil.executor"},
            )
        )
        self.assertFalse(
            authorization_reference_valid(
                auth,
                proposal,
                **{**base, "policy_revision": "evil.policy:9"},
            )
        )
        self.assertFalse(
            authorization_reference_valid(
                auth,
                proposal,
                **{**base, "resource_ids": ("other-resource",)},
            )
        )

    def test_approved_true_field_is_rejected(self) -> None:
        raw = load_json_object(FIXTURES / "authorization-reference.v1.json")
        raw["approved"] = True
        with self.assertRaises(OnlyWhenSchemaError) as ctx:
            parse_authorization_reference(raw)
        self.assertIn("approved", str(ctx.exception))
        self.assertIn("must not contain client-supplied", str(ctx.exception))


class ProtectedModeRefusalUntouchedTests(unittest.TestCase):
    def test_schemas_do_not_grant_protected_badge_while_docker_proofs_outstanding(
        self,
    ) -> None:
        """OW-M1-01 must not weaken coverage refusals (OW-M0-03 / OW-M0-04)."""
        status = evaluate_coverage_status(
            data_scope="supported",
            runtime_isolation=STATUS_UNSUPPORTED,
            tool_routing="supported",
            egress_policy="supported",
            approval_channel="supported",
            details={"runtime_isolation": DOCKER_PROOFS_OUTSTANDING_DETAIL},
        )
        self.assertFalse(status.protected_session_badge)
        self.assertNotEqual(status.mode, MODE_PROTECTED)
        self.assertIn("runtime_isolation", status.gaps)


if __name__ == "__main__":
    unittest.main()
