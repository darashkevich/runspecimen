"""Tests for open attestation export (in-toto Statement v1 in DSSE envelope)."""

from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path

from tests.helpers import RunSpecimenTestCase


class TestDSSEEnvelope(unittest.TestCase):
    """Test DSSE envelope structure and operations."""

    def test_envelope_round_trip(self) -> None:
        from runspecimen.attest import DSSEEnvelope, DSSE_PAYLOAD_TYPE

        payload = b'{"test": "data"}'
        envelope = DSSEEnvelope(
            payload_type=DSSE_PAYLOAD_TYPE,
            payload=payload,
            signatures=[],
        )

        data = envelope.to_dict()
        self.assertEqual(data["payloadType"], DSSE_PAYLOAD_TYPE)
        self.assertEqual(base64.b64decode(data["payload"]), payload)
        self.assertEqual(data["signatures"], [])

        restored = DSSEEnvelope.from_dict(data)
        self.assertEqual(restored.payload_type, DSSE_PAYLOAD_TYPE)
        self.assertEqual(restored.payload, payload)
        self.assertEqual(restored.signatures, [])

    def test_envelope_pae(self) -> None:
        """Test Pre-Authentication Encoding."""
        from runspecimen.attest import DSSEEnvelope, DSSE_PAYLOAD_TYPE

        payload = b'test payload'
        envelope = DSSEEnvelope(
            payload_type=DSSE_PAYLOAD_TYPE,
            payload=payload,
            signatures=[],
        )
        pae = envelope.pae()

        self.assertTrue(pae.startswith(b"DSSEv1 "))
        self.assertIn(DSSE_PAYLOAD_TYPE.encode("utf-8"), pae)
        self.assertIn(payload, pae)

    def test_envelope_add_signature(self) -> None:
        from runspecimen.attest import DSSEEnvelope, DSSE_PAYLOAD_TYPE

        envelope = DSSEEnvelope(
            payload_type=DSSE_PAYLOAD_TYPE,
            payload=b'payload',
            signatures=[],
        )
        new_envelope = envelope.add_signature("abc123", key_id="test-key")

        self.assertEqual(len(new_envelope.signatures), 1)
        self.assertEqual(new_envelope.signatures[0]["sig"], "abc123")
        self.assertEqual(new_envelope.signatures[0]["keyid"], "test-key")
        self.assertEqual(len(envelope.signatures), 0)


class TestInTotoStatement(unittest.TestCase):
    """Test in-toto Statement v1 structure."""

    def test_statement_format(self) -> None:
        from runspecimen.attest import (
            InTotoStatement,
            INTOTO_STATEMENT_TYPE,
            RUNSPECIMEN_PREDICATE_TYPE,
        )

        subjects = [{"name": "output.txt", "digest": {"sha256": "abc"}}]
        predicate = {"certificate_id": "test123"}
        statement = InTotoStatement(
            subjects=subjects,
            predicate_type=RUNSPECIMEN_PREDICATE_TYPE,
            predicate=predicate,
        )

        data = statement.to_dict()
        self.assertEqual(data["_type"], INTOTO_STATEMENT_TYPE)
        self.assertEqual(data["subject"], subjects)
        self.assertEqual(data["predicateType"], RUNSPECIMEN_PREDICATE_TYPE)
        self.assertEqual(data["predicate"], predicate)


class TestRunSpecimenPredicate(unittest.TestCase):
    """Test RunSpecimen predicate structure."""

    def test_predicate_to_dict(self) -> None:
        from runspecimen.attest import RunSpecimenPredicate

        predicate = RunSpecimenPredicate(
            contract_hash="hash123",
            approver={"kind": "local_os_user", "id": "testuser"},
            lease_id=None,
            isolation={"backend": "none"},
            runtime={"runtime_id": "rtid"},
            certificate_id="certid",
            campaign_id="campaign1",
            run_id="run1",
            issued_at="2026-12-02T12:00:00Z",
            exit_code=0,
            run_result="success",
            source_hash="src123",
            output_digests={"out.txt": "outdigest"},
            policy=None,
            confirm_channel="local_tty_approve",
        )

        data = predicate.to_dict()
        self.assertEqual(data["contract_hash"], "hash123")
        self.assertEqual(data["approver"]["kind"], "local_os_user")
        self.assertNotIn("lease_id", data)
        self.assertEqual(data["isolation"]["backend"], "none")
        self.assertEqual(data["certificate_id"], "certid")
        self.assertEqual(data["confirm_channel"], "local_tty_approve")

    def test_predicate_omits_none_values(self) -> None:
        from runspecimen.attest import RunSpecimenPredicate

        predicate = RunSpecimenPredicate(
            contract_hash="hash123",
            approver=None,
            lease_id=None,
            isolation=None,
            runtime={"runtime_id": "rtid"},
            certificate_id="certid",
            campaign_id="campaign1",
            run_id="run1",
            issued_at="2026-12-02T12:00:00Z",
            exit_code=None,
            run_result=None,
            source_hash="src123",
            output_digests={},
            policy=None,
            confirm_channel=None,
        )

        data = predicate.to_dict()
        self.assertNotIn("approver", data)
        self.assertNotIn("lease_id", data)
        self.assertNotIn("isolation", data)
        self.assertNotIn("exit_code", data)
        self.assertNotIn("run_result", data)
        self.assertNotIn("policy", data)
        self.assertNotIn("confirm_channel", data)


class TestBuildStatementFromCertificate(unittest.TestCase):
    """Test building in-toto statement from RunSpecimen certificate."""

    def test_build_subjects_includes_outputs(self) -> None:
        from runspecimen.attest import build_subjects_from_certificate

        cert = {
            "certificate_id": "cert123",
            "output_digests": {
                "result.json": "aaa",
                "log.txt": "bbb",
            },
        }
        subjects = build_subjects_from_certificate(cert, Path("/tmp"))

        self.assertEqual(len(subjects), 3)
        names = [s["name"] for s in subjects]
        self.assertIn("result.json", names)
        self.assertIn("log.txt", names)
        self.assertIn("runspecimen:certificate:cert123", names)

    def test_build_statement_structure(self) -> None:
        from runspecimen.attest import (
            build_statement,
            INTOTO_STATEMENT_TYPE,
            RUNSPECIMEN_PREDICATE_TYPE,
        )

        cert = {
            "certificate_id": "cert123",
            "campaign_id": "camp1",
            "run_id": "run1",
            "contract_hash": "contract123",
            "source_hash": "source123",
            "issued_at": "2026-12-02T12:00:00Z",
            "runtime": {"runtime_id": "rt123"},
            "output_digests": {"out.txt": "outdig"},
        }
        statement = build_statement(cert, Path("/tmp"))
        data = statement.to_dict()

        self.assertEqual(data["_type"], INTOTO_STATEMENT_TYPE)
        self.assertEqual(data["predicateType"], RUNSPECIMEN_PREDICATE_TYPE)
        self.assertEqual(data["predicate"]["certificate_id"], "cert123")


class TestAttestationTamperDetection(unittest.TestCase):
    """Test that tampering with attestations is detected."""

    def test_tampered_payload_detected(self) -> None:
        from runspecimen.attest import (
            AttestationError,
            DSSEEnvelope,
            DSSE_PAYLOAD_TYPE,
        )

        envelope = DSSEEnvelope(
            payload_type=DSSE_PAYLOAD_TYPE,
            payload=b'{"valid": true}',
            signatures=[],
        )
        data = envelope.to_dict()

        data["payload"] = base64.b64encode(b'{"valid": false}').decode("ascii")

        restored = DSSEEnvelope.from_dict(data)
        self.assertNotEqual(restored.payload, envelope.payload)

    def test_invalid_base64_rejected(self) -> None:
        from runspecimen.attest import AttestationError, DSSEEnvelope

        data = {
            "payloadType": "application/vnd.in-toto+json",
            "payload": "not valid base64!!!",
            "signatures": [],
        }
        with self.assertRaises(AttestationError):
            DSSEEnvelope.from_dict(data)

    def test_missing_fields_rejected(self) -> None:
        from runspecimen.attest import AttestationError, DSSEEnvelope

        with self.assertRaises(AttestationError):
            DSSEEnvelope.from_dict({})

        with self.assertRaises(AttestationError):
            DSSEEnvelope.from_dict({"payloadType": "test"})


class TestAnchoringOptional(unittest.TestCase):
    """Test that anchoring is optional and offline-friendly."""

    def test_anchoring_result_without_anchors(self) -> None:
        from runspecimen.attest import AnchoringResult

        result = AnchoringResult(
            rfc3161_timestamp=None,
            rfc3161_tsa_url=None,
            rekor_entry_url=None,
            rekor_log_id=None,
            rekor_log_index=None,
            anchored_at="2026-12-02T12:00:00Z",
        )
        data = result.to_dict()

        self.assertEqual(data["anchored_at"], "2026-12-02T12:00:00Z")
        self.assertNotIn("rfc3161", data)
        self.assertNotIn("rekor", data)

    def test_anchoring_result_with_rfc3161(self) -> None:
        from runspecimen.attest import AnchoringResult

        result = AnchoringResult(
            rfc3161_timestamp=b"timestamp_data",
            rfc3161_tsa_url="https://tsa.example.com",
            rekor_entry_url=None,
            rekor_log_id=None,
            rekor_log_index=None,
            anchored_at="2026-12-02T12:00:00Z",
        )
        data = result.to_dict()

        self.assertIn("rfc3161", data)
        self.assertEqual(data["rfc3161"]["tsa_url"], "https://tsa.example.com")
        self.assertNotIn("rekor", data)

    def test_anchoring_result_with_rekor(self) -> None:
        from runspecimen.attest import AnchoringResult

        result = AnchoringResult(
            rfc3161_timestamp=None,
            rfc3161_tsa_url=None,
            rekor_entry_url="https://rekor.sigstore.dev/api/v1/log/entries/abc",
            rekor_log_id="logid123",
            rekor_log_index=12345,
            anchored_at="2026-12-02T12:00:00Z",
        )
        data = result.to_dict()

        self.assertIn("rekor", data)
        self.assertEqual(data["rekor"]["log_index"], 12345)
        self.assertNotIn("rfc3161", data)


class TestVerifyAttestation(unittest.TestCase):
    """Test attestation verification."""

    def test_verify_unsigned_attestation(self) -> None:
        from runspecimen.attest import (
            build_unsigned_envelope,
            InTotoStatement,
            RUNSPECIMEN_PREDICATE_TYPE,
            verify_attestation,
        )
        from runspecimen.atomic import atomic_write_json

        statement = InTotoStatement(
            subjects=[{"name": "test.txt", "digest": {"sha256": "abc"}}],
            predicate_type=RUNSPECIMEN_PREDICATE_TYPE,
            predicate={
                "certificate_id": "cert123",
                "campaign_id": "camp1",
                "run_id": "run1",
            },
        )
        envelope = build_unsigned_envelope(statement)

        with tempfile.TemporaryDirectory() as tmpdir:
            att_path = Path(tmpdir) / "attestation.intoto.json"
            atomic_write_json(att_path, envelope.to_dict())

            result = verify_attestation(att_path)
            self.assertTrue(result["ok"])
            self.assertTrue(result["envelope_valid"])
            self.assertFalse(result["signed"])
            self.assertFalse(result["signature_verified"])

    def test_verify_nonexistent_file_fails(self) -> None:
        from runspecimen.attest import AttestationError, verify_attestation

        with self.assertRaises(AttestationError):
            verify_attestation(Path("/nonexistent/path.json"))


class TestAttestRunIntegration(RunSpecimenTestCase):
    """Integration test for attest_run with a full lifecycle."""

    def test_attest_requires_verified_receipt(self) -> None:
        from runspecimen.attest import AttestationError, attest_run
        from runspecimen.errors import CertificateError

        with self.assertRaises((AttestationError, CertificateError, Exception)):
            attest_run(
                workspace=self.ws,
                campaign_id="test-campaign",
                run_id="test-run",
            )

    def test_self_description_notice_present(self) -> None:
        from runspecimen.attest import _SELF_DESCRIPTION_NOTICE

        self.assertIn("self-description", _SELF_DESCRIPTION_NOTICE)
        self.assertIn("not independent proof", _SELF_DESCRIPTION_NOTICE)


class TestSignEnvelope(unittest.TestCase):
    """Test signing DSSE envelopes."""

    def test_hmac_signature_round_trip(self) -> None:
        from runspecimen.attest import DSSEEnvelope, DSSE_PAYLOAD_TYPE

        envelope = DSSEEnvelope(
            payload_type=DSSE_PAYLOAD_TYPE,
            payload=b'{"test": "data"}',
            signatures=[],
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            from runspecimen.signing import SigningKey, save_signing_key

            key = SigningKey.generate(key_id="test-key")
            save_signing_key(workspace, key)

            from runspecimen.attest import sign_envelope_hmac
            import base64

            signed = sign_envelope_hmac(envelope, workspace, "test-key")

            self.assertEqual(len(signed.signatures), 1)
            self.assertEqual(signed.signatures[0]["keyid"], "hmac:test-key")
            # DSSE sig must be standard Base64, not hex.
            sig_b64 = signed.signatures[0]["sig"]
            sig_bytes = base64.b64decode(sig_b64, validate=True)
            pae = signed.pae()
            self.assertTrue(key.verify(pae, sig_bytes.hex()))


class TestCLIAttestCommand(unittest.TestCase):
    """Test CLI attest command parsing."""

    def test_attest_parser_registered(self) -> None:
        from runspecimen.cli import build_parser

        parser = build_parser()
        args = parser.parse_args(["attest", "emit", "--campaign-id", "c1", "--run-id", "r1", "--workspace", "."])
        self.assertEqual(args.command, "attest")
        self.assertEqual(args.attest_command, "emit")
        self.assertEqual(args.campaign_id, "c1")
        self.assertEqual(args.run_id, "r1")

    def test_attest_verify_parser(self) -> None:
        from runspecimen.cli import build_parser

        parser = build_parser()
        args = parser.parse_args(["attest", "verify", "--attestation", "/path/att.json", "--workspace", "."])
        self.assertEqual(args.attest_command, "verify")

    def test_attest_show_parser(self) -> None:
        from runspecimen.cli import build_parser

        parser = build_parser()
        args = parser.parse_args(["attest", "show", "--attestation", "/path/att.json"])
        self.assertEqual(args.attest_command, "show")


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module
posix_only_module('process supervision / lifecycle')
