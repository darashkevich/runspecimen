"""Human-presence receipts: additive sidecar, fail-closed, honest limits."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import (
    SRC,
    NullWriter,
    PhraseReader,
    RunSpecimenTestCase,
    approve,
    base_contract,
    write_contract,
)

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.artifact import SCHEMA_KINDS
from runspecimen.cli import main
from runspecimen.human_presence import (
    CURRENT_HUMAN_PRESENCE_SCHEMA_VERSION,
    HUMAN_PRESENCE_SCHEMA_KIND,
    LIMITS_DOES_NOT_PROVE,
    LIMITS_PROVES,
    METHOD_SECURE_ENCLAVE,
    METHOD_SOFTWARE_MOCK,
    METHOD_TTY_CHALLENGE,
    PROVENANCE_SOFTWARE_TEST,
    HumanPresenceError,
    SecureEnclaveAttestor,
    SoftwareMockAttestor,
    build_challenge,
    emit_human_presence_receipt,
    load_human_presence_receipt,
    verify_human_presence_receipt,
)
from runspecimen.schema import CERTIFICATE_KNOWN_KEYS
from runspecimen.signing import SigningKey


class HumanPresenceReceiptTests(RunSpecimenTestCase):
    def _approve_only(self, run_id: str = "run-a") -> Path:
        out = f"outputs/{run_id}.json"
        doc = base_contract(run_id=run_id, outputs={"required": [out]})
        (self.ws / "work" / "job.py").write_text(
            "import json\nfrom pathlib import Path\n"
            f"Path({out!r}).write_text(json.dumps({{'status': 'ok'}})+'\\n')\n",
            encoding="utf-8",
        )
        path = write_contract(self.ws, f"{run_id}.json", doc)
        approve(self.ws, path)
        return path

    def test_schema_kind_is_registered(self) -> None:
        self.assertIn(HUMAN_PRESENCE_SCHEMA_KIND, SCHEMA_KINDS)

    def test_certificate_known_keys_unchanged(self) -> None:
        self.assertNotIn("human_presence", {k.lower() for k in CERTIFICATE_KNOWN_KEYS})
        self.assertNotIn(
            "human_presence_receipt", {k.lower() for k in CERTIFICATE_KNOWN_KEYS}
        )

    def test_emit_refuses_without_approval(self) -> None:
        with self.assertRaises(HumanPresenceError) as ctx:
            emit_human_presence_receipt(
                workspace=self.ws,
                campaign_id="camp",
                run_id="missing",
                method=METHOD_SOFTWARE_MOCK,
                allow_software_mock=True,
                skip_tty_check=True,
            )
        self.assertIn("approval.json missing", str(ctx.exception))

    def test_tty_challenge_round_trip(self) -> None:
        self._approve_only()
        key = SigningKey.generate(key_id="hp-tty-test")
        # First call build_challenge to learn the nonce, then emit with reuse.
        built = build_challenge(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            method=METHOD_TTY_CHALLENGE,
            ttl_sec=60,
        )
        nonce = built["challenge"]["nonce"]
        emitted = emit_human_presence_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            method=METHOD_TTY_CHALLENGE,
            key=key,
            stdin=PhraseReader(nonce + "\n"),
            stdout=NullWriter(),
            skip_tty_check=True,
            reuse_challenge=True,
        )
        self.assertTrue(emitted["ok"])
        receipt = emitted["receipt"]
        self.assertEqual(receipt["schema_kind"], HUMAN_PRESENCE_SCHEMA_KIND)
        self.assertEqual(receipt["schema_version"], CURRENT_HUMAN_PRESENCE_SCHEMA_VERSION)
        self.assertEqual(receipt["challenge"]["echoed"], True)
        self.assertEqual(receipt["attestation"]["method"], METHOD_TTY_CHALLENGE)
        self.assertEqual(receipt["limits"]["proves"], LIMITS_PROVES)
        for item in LIMITS_DOES_NOT_PROVE:
            self.assertIn(item, receipt["limits"]["does_not_prove"])

        verified = verify_human_presence_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
        )
        self.assertTrue(verified["ok"])
        self.assertEqual(verified["artifact_digest"], receipt["artifact_digest"])
        self.assertIn("does not prove", verified["note"].lower())

    def test_tty_echo_mismatch_fails(self) -> None:
        self._approve_only()
        built = build_challenge(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            method=METHOD_TTY_CHALLENGE,
        )
        with self.assertRaises(HumanPresenceError) as ctx:
            emit_human_presence_receipt(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                method=METHOD_TTY_CHALLENGE,
                stdin=PhraseReader("wrong-nonce\n"),
                stdout=NullWriter(),
                skip_tty_check=True,
                reuse_challenge=True,
            )
        self.assertIn("echo mismatch", str(ctx.exception))
        self.assertEqual(built["challenge"]["method"], METHOD_TTY_CHALLENGE)

    def test_expired_challenge_fails(self) -> None:
        self._approve_only()
        now = 1_700_000_000.0
        build_challenge(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            method=METHOD_TTY_CHALLENGE,
            ttl_sec=1,
            now=now,
        )
        with self.assertRaises(HumanPresenceError) as ctx:
            emit_human_presence_receipt(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                method=METHOD_TTY_CHALLENGE,
                stdin=PhraseReader("ignored\n"),
                stdout=NullWriter(),
                skip_tty_check=True,
                reuse_challenge=True,
                now=now + 10,
            )
        self.assertIn("expired", str(ctx.exception).lower())

    def test_software_mock_round_trip_and_default_refuse(self) -> None:
        self._approve_only()
        key = SigningKey.generate(key_id="hp-mock-test")
        emitted = emit_human_presence_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            method=METHOD_SOFTWARE_MOCK,
            key=key,
            allow_software_mock=True,
            skip_tty_check=True,
        )
        self.assertTrue(emitted["ok"])
        receipt = emitted["receipt"]
        self.assertEqual(receipt["attestation"]["key_provenance"], PROVENANCE_SOFTWARE_TEST)
        self.assertEqual(receipt["attestation"]["method"], METHOD_SOFTWARE_MOCK)
        self.assertFalse(receipt["challenge"]["echoed"])

        with self.assertRaises(HumanPresenceError) as ctx:
            verify_human_presence_receipt(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                allow_software_mock=False,
            )
        self.assertIn("software-test", str(ctx.exception))

        verified = verify_human_presence_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            allow_software_mock=True,
        )
        self.assertTrue(verified["ok"])

    def test_software_mock_refused_without_flag(self) -> None:
        self._approve_only()
        with self.assertRaises(HumanPresenceError):
            emit_human_presence_receipt(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                method=METHOD_SOFTWARE_MOCK,
                allow_software_mock=False,
            )

    def test_secure_enclave_unavailable_without_helper(self) -> None:
        attestor = SecureEnclaveAttestor(helper_path=None)
        self.assertFalse(attestor.available())
        self.assertIn("helper", attestor.unavailable_reason().lower())
        self._approve_only()
        with self.assertRaises(HumanPresenceError) as ctx:
            emit_human_presence_receipt(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                method=METHOD_SECURE_ENCLAVE,
                skip_tty_check=True,
            )
        self.assertIn("secure_enclave", str(ctx.exception).lower())

    def test_secure_enclave_refuses_to_fake_hardware(self) -> None:
        self._approve_only()
        with tempfile.TemporaryDirectory(prefix="hp-helper-") as td:
            helper = Path(td) / "fake-helper"
            helper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            os.chmod(helper, 0o755)
            attestor = SecureEnclaveAttestor(helper_path=helper)
            self.assertTrue(attestor.available())
            with self.assertRaises(HumanPresenceError) as ctx:
                attestor.attest(b"challenge-bytes")
            msg = str(ctx.exception).lower()
            self.assertIn("refuse", msg)
            self.assertIn("fake", msg)

            with self.assertRaises(HumanPresenceError):
                emit_human_presence_receipt(
                    workspace=self.ws,
                    campaign_id="camp",
                    run_id="run-a",
                    method=METHOD_SECURE_ENCLAVE,
                    helper_path=helper,
                    skip_tty_check=True,
                )

    def test_tampered_receipt_digest_fails(self) -> None:
        self._approve_only()
        emitted = emit_human_presence_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            method=METHOD_SOFTWARE_MOCK,
            allow_software_mock=True,
            skip_tty_check=True,
        )
        path = Path(emitted["path"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["challenge"]["nonce"] = "forged"
        path.write_text(json.dumps(data) + "\n", encoding="utf-8")
        with self.assertRaises(Exception):
            load_human_presence_receipt(path)

    def test_approval_replace_breaks_verify(self) -> None:
        contract_path = self._approve_only()
        emit_human_presence_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            method=METHOD_SOFTWARE_MOCK,
            allow_software_mock=True,
            skip_tty_check=True,
        )
        # Re-approve refreshes the approval document hash.
        approve(self.ws, contract_path)
        with self.assertRaises(HumanPresenceError) as ctx:
            verify_human_presence_receipt(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                allow_software_mock=True,
            )
        self.assertIn("approval_document_hash", str(ctx.exception))

    def test_cli_emit_show_verify_tty(self) -> None:
        self._approve_only()
        built = build_challenge(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            method=METHOD_TTY_CHALLENGE,
        )
        nonce = built["challenge"]["nonce"]
        # Drive emit via API (CLI needs a real TTY); exercise show/verify via CLI.
        emit_human_presence_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            method=METHOD_TTY_CHALLENGE,
            stdin=PhraseReader(nonce + "\n"),
            stdout=NullWriter(),
            skip_tty_check=True,
            reuse_challenge=True,
        )
        state = (
            self.ws
            / ".runspecimen"
            / "runs"
            / "camp"
            / "run-a"
            / "human_presence_receipt.json"
        )
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["human-presence", "show", "--receipt", str(state)])
        self.assertEqual(code, 0)
        shown = json.loads(buf.getvalue())
        self.assertFalse(shown["live_verification"])
        self.assertEqual(shown["receipt"]["schema_kind"], HUMAN_PRESENCE_SCHEMA_KIND)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(
                [
                    "human-presence",
                    "verify",
                    "--workspace",
                    str(self.ws),
                    "--campaign-id",
                    "camp",
                    "--run-id",
                    "run-a",
                ]
            )
        self.assertEqual(code, 0)
        verified = json.loads(buf.getvalue())
        self.assertTrue(verified["ok"])

    def test_cli_challenge_writes_file(self) -> None:
        self._approve_only()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(
                [
                    "human-presence",
                    "challenge",
                    "--workspace",
                    str(self.ws),
                    "--campaign-id",
                    "camp",
                    "--run-id",
                    "run-a",
                    "--method",
                    "tty_challenge",
                    "--ttl-sec",
                    "90",
                ]
            )
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["challenge"]["ttl_sec"], 90)
        self.assertTrue(Path(payload["path"]).is_file())

    def test_docs_state_honest_limits(self) -> None:
        root = Path(__file__).resolve().parents[1]
        doc = (root / "docs" / "HUMAN_PRESENCE.md").read_text(encoding="utf-8")
        lowered = doc.lower()
        self.assertIn("does **not** prove", lowered)
        self.assertIn("specific human's identity", lowered)
        self.assertIn("understood what they approved", lowered)
        self.assertIn("coerced", lowered)
        self.assertIn("not** an os sandbox", lowered)
        self.assertIn("never invents a passing hardware result", lowered)
        # Honesty sentence required by qafix10-style copy discipline.
        self.assertIn(
            "program running as you that can edit RunSpecimen's files can still",
            doc,
        )
        self.assertNotIn("reproduction", {k.lower() for k in CERTIFICATE_KNOWN_KEYS})

    def test_mock_attestor_never_claims_enclave(self) -> None:
        mock = SoftwareMockAttestor(SigningKey.generate(key_id="m1"))
        result = mock.attest(b"material")
        self.assertEqual(result.key_provenance, PROVENANCE_SOFTWARE_TEST)
        self.assertNotEqual(result.method, METHOD_SECURE_ENCLAVE)
        self.assertNotIn("secure-enclave", result.key_provenance)


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module
posix_only_module('process supervision')
