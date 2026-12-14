"""PQ-agile hybrid signature receipts: additive sidecar, fail-closed, honest limits."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.artifact import SCHEMA_KINDS
from runspecimen.cli import main
from runspecimen.hybrid_pq import (
    ALGORITHM_SUITES,
    CURRENT_HYBRID_SIGNATURE_SCHEMA_VERSION,
    HYBRID_SIGNATURE_SCHEMA_KIND,
    LIMITS_DOES_NOT_PROVE,
    LIMITS_PROVES,
    PROVENANCE_SOFTWARE_TEST,
    PQ_ALGORITHM_SOFTWARE_MOCK_V1,
    SUITE_CLASSICAL_HMAC_V1,
    SUITE_HYBRID_HMAC_MLDSA65_V1,
    SUITE_HYBRID_HMAC_SLHDSA128F_V1,
    SUITE_PQ_MLDSA65_V1,
    DilithiumPyPQProvider,
    HybridPQError,
    SoftwareMockPQProvider,
    emit_hybrid_receipt,
    get_suite,
    keygen_hybrid,
    list_algorithm_suites,
    load_hybrid_receipt,
    load_pq_keypair,
    require_pq_mldsa65,
    resolve_pq_provider,
    sign_hybrid_receipt,
    verify_hybrid_receipt,
)
from runspecimen.schema import CERTIFICATE_KNOWN_KEYS
from runspecimen.signing import SigningKey


def _sample_cert() -> dict:
    from runspecimen.hashutil import canonical_json_bytes, sha256_bytes

    body = {
        "approval_expires_at_unix": 1,
        "campaign_id": "camp",
        "contract_hash": "a" * 64,
        "event_head": "b" * 64,
        "exit_code": 0,
        "issued_at": "2026-01-01T00:00:00Z",
        "output_digests": {},
        "run_id": "run-a",
        "run_result": "completed",
        "runtime": {"runtime_id": "c" * 64},
        "schema_version": 1,
        "source_hash": "d" * 64,
    }
    return {"certificate_id": sha256_bytes(canonical_json_bytes(body)), **body}


try:
    require_pq_mldsa65()
    HAS_DILITHIUM = True
except HybridPQError:
    HAS_DILITHIUM = False


class HybridPQReceiptTests(unittest.TestCase):
    def test_schema_kind_is_registered(self) -> None:
        self.assertIn(HYBRID_SIGNATURE_SCHEMA_KIND, SCHEMA_KINDS)

    def test_certificate_known_keys_unchanged(self) -> None:
        lowered = {k.lower() for k in CERTIFICATE_KNOWN_KEYS}
        self.assertNotIn("hybrid_signature", lowered)
        self.assertNotIn("hybrid_signature_receipt", lowered)
        self.assertNotIn("pq_signature", lowered)
        self.assertNotIn("algorithm_suite", lowered)

    def test_suites_are_named_and_versioned(self) -> None:
        suites = list_algorithm_suites()
        names = {row["suite"] for row in suites}
        self.assertIn(SUITE_CLASSICAL_HMAC_V1, names)
        self.assertIn(SUITE_HYBRID_HMAC_MLDSA65_V1, names)
        self.assertIn(SUITE_PQ_MLDSA65_V1, names)
        self.assertIn(SUITE_HYBRID_HMAC_SLHDSA128F_V1, names)
        for row in suites:
            self.assertTrue(row["suite"].endswith("-v1") or "-v" in row["suite"])

    def test_unknown_suite_fails_closed(self) -> None:
        with self.assertRaises(HybridPQError) as ctx:
            get_suite("not-a-real-suite-v9")
        self.assertIn("unsupported algorithm suite", str(ctx.exception))

    def test_slhdsa_suite_fails_closed_without_provider(self) -> None:
        suite = get_suite(SUITE_HYBRID_HMAC_SLHDSA128F_V1)
        provider = resolve_pq_provider(suite)
        self.assertFalse(provider.available())
        self.assertRegex(provider.unavailable_reason().lower(), r"fails?\s+closed")
        with self.assertRaises(HybridPQError):
            provider.sign(b"msg", SoftwareMockPQProvider().generate_keypair("x"))

    def test_classical_hmac_only_round_trip(self) -> None:
        cert = _sample_cert()
        key = SigningKey.generate(key_id="hmac-only")
        receipt = sign_hybrid_receipt(
            certificate=cert,
            suite_name=SUITE_CLASSICAL_HMAC_V1,
            mode="classical",
            classical_key=key,
        )
        self.assertEqual(receipt["schema_kind"], HYBRID_SIGNATURE_SCHEMA_KIND)
        self.assertEqual(receipt["schema_version"], CURRENT_HYBRID_SIGNATURE_SCHEMA_VERSION)
        self.assertEqual(receipt["algorithm_suite"], SUITE_CLASSICAL_HMAC_V1)
        self.assertIsNone(receipt["pq_signature"])
        self.assertEqual(receipt["limits"]["proves"], LIMITS_PROVES)
        for item in LIMITS_DOES_NOT_PROVE:
            self.assertIn(item, receipt["limits"]["does_not_prove"])

        verified = verify_hybrid_receipt(
            receipt=receipt,
            mode="classical",
            classical_hmac_key=key,
        )
        self.assertTrue(verified["ok"])
        self.assertTrue(verified["classical_ok"])
        self.assertFalse(verified["pq_checked"])
        self.assertEqual(verified["pq_status"], "absent")

    def test_hybrid_software_mock_round_trip(self) -> None:
        cert = _sample_cert()
        hmac_key = SigningKey.generate(key_id="hy-hmac")
        mock_pq = SoftwareMockPQProvider()
        pq_key = mock_pq.generate_keypair("hy-pq")
        receipt = sign_hybrid_receipt(
            certificate=cert,
            suite_name=SUITE_HYBRID_HMAC_MLDSA65_V1,
            mode="hybrid",
            classical_key=hmac_key,
            pq_key=pq_key,
            allow_software_mock=True,
            mock_provider=mock_pq,
        )
        self.assertEqual(receipt["sign_mode"], "hybrid")
        self.assertEqual(
            receipt["pq_signature"]["key_provenance"], PROVENANCE_SOFTWARE_TEST
        )
        self.assertEqual(
            receipt["pq_signature"]["algorithm"], PQ_ALGORITHM_SOFTWARE_MOCK_V1
        )
        self.assertNotEqual(receipt["pq_signature"]["algorithm"], "ml-dsa-65-v1")

        with self.assertRaises(HybridPQError) as ctx:
            verify_hybrid_receipt(
                receipt=receipt,
                mode="hybrid",
                classical_hmac_key=hmac_key,
                pq_mock_key=pq_key,
                allow_software_mock=False,
                mock_provider=mock_pq,
            )
        self.assertIn("software-test", str(ctx.exception).lower())

        verified = verify_hybrid_receipt(
            receipt=receipt,
            mode="hybrid",
            classical_hmac_key=hmac_key,
            pq_mock_key=pq_key,
            allow_software_mock=True,
            mock_provider=mock_pq,
        )
        self.assertTrue(verified["ok"])
        self.assertTrue(verified["classical_ok"])
        self.assertTrue(verified["pq_ok"])
        self.assertEqual(verified["pq_status"], "software-mock-verified")
        self.assertIn("does not prove", verified["note"].lower())
        self.assertIn("unbreakable", verified["note"].lower())

    def test_classical_verify_of_hybrid_suite_fails_closed(self) -> None:
        cert = _sample_cert()
        hmac_key = SigningKey.generate(key_id="hy-hmac2")
        mock_pq = SoftwareMockPQProvider()
        pq_key = mock_pq.generate_keypair("hy-pq2")
        receipt = sign_hybrid_receipt(
            certificate=cert,
            suite_name=SUITE_HYBRID_HMAC_MLDSA65_V1,
            mode="hybrid",
            classical_key=hmac_key,
            pq_key=pq_key,
            allow_software_mock=True,
            mock_provider=mock_pq,
        )
        with self.assertRaises(HybridPQError) as ctx:
            verify_hybrid_receipt(
                receipt=receipt,
                mode="classical",
                classical_hmac_key=hmac_key,
                require_pq=False,
            )
        self.assertIn("pq component", str(ctx.exception).lower())

    def test_pq_required_fails_closed_when_backend_unavailable(self) -> None:
        cert = _sample_cert()
        hmac_key = SigningKey.generate(key_id="hy-hmac3")
        mock_pq = SoftwareMockPQProvider()
        pq_key = mock_pq.generate_keypair("hy-pq3")
        # Build a receipt that *claims* real ML-DSA (not software-test).
        receipt = sign_hybrid_receipt(
            certificate=cert,
            suite_name=SUITE_HYBRID_HMAC_MLDSA65_V1,
            mode="hybrid",
            classical_key=hmac_key,
            pq_key=pq_key,
            allow_software_mock=True,
            mock_provider=mock_pq,
        )
        # Forge provenance to look like real PQ so verify must use real backend.
        receipt["pq_signature"]["key_provenance"] = "ml-dsa-65-soft-key"
        receipt["pq_signature"]["algorithm"] = "ml-dsa-65-v1"
        receipt["pq_signature"]["family"] = "ml-dsa-65"
        from runspecimen.artifact import bind_artifact_digest

        receipt = bind_artifact_digest(receipt)

        with mock.patch(
            "runspecimen.hybrid_pq.DilithiumPyPQProvider.available",
            return_value=False,
        ), mock.patch(
            "runspecimen.hybrid_pq.DilithiumPyPQProvider.unavailable_reason",
            return_value="PQ backend missing for test",
        ):
            with self.assertRaises(HybridPQError) as ctx:
                verify_hybrid_receipt(
                    receipt=receipt,
                    mode="hybrid",
                    classical_hmac_key=hmac_key,
                    pq_public_key_hex=pq_key.public_key.hex(),
                    allow_software_mock=False,
                )
            msg = str(ctx.exception).lower()
            self.assertIn("fail closed", msg)
            self.assertNotIn("silently", msg)  # still refuse; wording may vary
            self.assertIn("unavailable", msg)

    def test_tampered_receipt_digest_fails(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hybrid-pq-") as td:
            ws = Path(td)
            hmac_key = SigningKey.generate(key_id="t-hmac")
            from runspecimen.signing import save_signing_key

            save_signing_key(ws, hmac_key)
            mock_pq = SoftwareMockPQProvider()
            pq_key = mock_pq.generate_keypair("t-pq")
            from runspecimen.hybrid_pq import save_pq_keypair

            save_pq_keypair(ws, pq_key)
            emitted = emit_hybrid_receipt(
                workspace=ws,
                certificate=_sample_cert(),
                suite_name=SUITE_HYBRID_HMAC_MLDSA65_V1,
                mode="hybrid",
                classical_key_id="t-hmac",
                pq_key_id="t-pq",
                allow_software_mock=True,
                mock_provider=mock_pq,
            )
            path = Path(emitted["path"])
            data = json.loads(path.read_text(encoding="utf-8"))
            data["algorithm_suite"] = SUITE_CLASSICAL_HMAC_V1
            path.write_text(json.dumps(data) + "\n", encoding="utf-8")
            with self.assertRaises(Exception):
                load_hybrid_receipt(path)

    def test_docs_state_honest_limits(self) -> None:
        root = Path(__file__).resolve().parents[1]
        doc = (root / "docs" / "PQ_HYBRID_RECEIPTS.md").read_text(encoding="utf-8")
        self.assertIn("crypto-agility", doc.lower())
        self.assertIn("unbreakable", doc.lower())
        self.assertIn("key management", doc.lower())
        self.assertRegex(doc, r"(?i)not(\*\*)?\s+an OS sandbox")
        self.assertIn("fail closed", doc.lower())
        self.assertNotIn("is an OS sandbox", doc)
        # Must not claim absolute PQ security.
        lowered = doc.lower()
        self.assertNotIn("quantum-proof", lowered)
        self.assertNotIn("unbreakable post-quantum", lowered)

    def test_honesty_copy_in_module_limits(self) -> None:
        self.assertIn("crypto-agility", LIMITS_PROVES.lower())
        self.assertTrue(
            any("unbreakable" in item.lower() for item in LIMITS_DOES_NOT_PROVE)
        )
        self.assertTrue(
            any("key management" in item.lower() for item in LIMITS_DOES_NOT_PROVE)
        )

    def test_cli_suites_and_mock_sign_verify(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hybrid-cli-") as td:
            ws = Path(td)
            cert_path = ws / "certificate.json"
            cert_path.write_text(json.dumps(_sample_cert()) + "\n", encoding="utf-8")
            self.assertEqual(main(["hybrid-sign", "suites"]), 0)
            self.assertEqual(
                main(
                    [
                        "hybrid-sign",
                        "keygen",
                        "--workspace",
                        str(ws),
                        "--suite",
                        SUITE_HYBRID_HMAC_MLDSA65_V1,
                        "--classical-key-id",
                        "cli-hmac",
                        "--pq-key-id",
                        "cli-pq",
                        "--allow-software-mock",
                    ]
                ),
                0,
            )
            out = ws / "hybrid_signature_receipt.json"
            self.assertEqual(
                main(
                    [
                        "hybrid-sign",
                        "sign",
                        "--workspace",
                        str(ws),
                        "--certificate",
                        str(cert_path),
                        "--suite",
                        SUITE_HYBRID_HMAC_MLDSA65_V1,
                        "--mode",
                        "hybrid",
                        "--classical-key-id",
                        "cli-hmac",
                        "--pq-key-id",
                        "cli-pq",
                        "--out",
                        str(out),
                        "--allow-software-mock",
                    ]
                ),
                0,
            )
            receipt = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(
                receipt["pq_signature"]["key_provenance"], PROVENANCE_SOFTWARE_TEST
            )
            self.assertEqual(
                main(
                    [
                        "hybrid-sign",
                        "verify",
                        "--workspace",
                        str(ws),
                        "--receipt",
                        str(out),
                        "--mode",
                        "hybrid",
                        "--classical-key-id",
                        "cli-hmac",
                        "--pq-key-id",
                        "cli-pq",
                        "--allow-software-mock",
                    ]
                ),
                0,
            )
            self.assertEqual(
                main(["hybrid-sign", "show", "--receipt", str(out)]),
                0,
            )

    def test_software_mock_never_labeled_as_real_mldsa_in_verify_status(self) -> None:
        cert = _sample_cert()
        hmac_key = SigningKey.generate(key_id="lbl-hmac")
        mock_pq = SoftwareMockPQProvider()
        pq_key = mock_pq.generate_keypair("lbl-pq")
        receipt = sign_hybrid_receipt(
            certificate=cert,
            suite_name=SUITE_HYBRID_HMAC_MLDSA65_V1,
            mode="hybrid",
            classical_key=hmac_key,
            pq_key=pq_key,
            allow_software_mock=True,
            mock_provider=mock_pq,
        )
        verified = verify_hybrid_receipt(
            receipt=receipt,
            mode="hybrid",
            classical_hmac_key=hmac_key,
            pq_mock_key=pq_key,
            allow_software_mock=True,
            mock_provider=mock_pq,
        )
        self.assertEqual(verified["pq_status"], "software-mock-verified")
        self.assertNotEqual(verified["pq_status"], "pq-verified")


@unittest.skipUnless(HAS_DILITHIUM, "dilithium-py not installed; pip install 'runspecimen[pq]'")
class HybridPQRealDilithiumTests(unittest.TestCase):
    def test_real_mldsa65_hybrid_round_trip(self) -> None:
        cert = _sample_cert()
        hmac_key = SigningKey.generate(key_id="real-hmac")
        provider = DilithiumPyPQProvider()
        self.assertTrue(provider.available())
        pq_key = provider.generate_keypair("real-pq")
        receipt = sign_hybrid_receipt(
            certificate=cert,
            suite_name=SUITE_HYBRID_HMAC_MLDSA65_V1,
            mode="hybrid",
            classical_key=hmac_key,
            pq_key=pq_key,
            allow_software_mock=False,
        )
        self.assertEqual(receipt["pq_signature"]["algorithm"], "ml-dsa-65-v1")
        self.assertNotEqual(
            receipt["pq_signature"]["key_provenance"], PROVENANCE_SOFTWARE_TEST
        )
        verified = verify_hybrid_receipt(
            receipt=receipt,
            mode="hybrid",
            classical_hmac_key=hmac_key,
            pq_public_key_hex=pq_key.public_key.hex(),
        )
        self.assertTrue(verified["ok"])
        self.assertEqual(verified["pq_status"], "pq-verified")

        # Tamper message binding.
        receipt["pq_signature"]["signature"] = "00" * 32
        from runspecimen.artifact import bind_artifact_digest

        receipt = bind_artifact_digest(receipt)
        with self.assertRaises(HybridPQError):
            verify_hybrid_receipt(
                receipt=receipt,
                mode="pq",
                pq_public_key_hex=pq_key.public_key.hex(),
            )

    def test_keygen_persist_and_sign(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hybrid-real-") as td:
            ws = Path(td)
            result = keygen_hybrid(
                ws,
                suite_name=SUITE_HYBRID_HMAC_MLDSA65_V1,
                classical_key_id="persist-hmac",
                pq_key_id="persist-pq",
                allow_software_mock=False,
            )
            self.assertTrue(result["ok"])
            pq_loaded = load_pq_keypair(ws, "persist-pq")
            self.assertEqual(pq_loaded.algorithm, "ml-dsa-65-v1")
            emitted = emit_hybrid_receipt(
                workspace=ws,
                certificate=_sample_cert(),
                suite_name=SUITE_HYBRID_HMAC_MLDSA65_V1,
                mode="hybrid",
                classical_key_id="persist-hmac",
                pq_key_id="persist-pq",
            )
            verified = verify_hybrid_receipt(
                receipt_path=Path(emitted["path"]),
                mode="hybrid",
                classical_hmac_key=__import__(
                    "runspecimen.signing", fromlist=["load_signing_key"]
                ).load_signing_key(ws, "persist-hmac"),
                pq_public_key_hex=pq_loaded.public_key.hex(),
            )
            self.assertTrue(verified["ok"])


class HybridPQPackagingTests(unittest.TestCase):
    def test_algorithm_suites_constant_covers_docs_table(self) -> None:
        # Keep suite registry and docs table aligned on known names.
        for name in (
            SUITE_CLASSICAL_HMAC_V1,
            SUITE_HYBRID_HMAC_MLDSA65_V1,
            SUITE_PQ_MLDSA65_V1,
            SUITE_HYBRID_HMAC_SLHDSA128F_V1,
        ):
            self.assertIn(name, ALGORITHM_SUITES)


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module
posix_only_module('optional PQ + lifecycle')
