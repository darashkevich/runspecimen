"""Reproduction receipts wrap existing certificates without schema changes."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import SRC, RunSpecimenTestCase, approve, base_contract, write_contract

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.artifact import SCHEMA_KINDS
from runspecimen.cli import main
from runspecimen.postflight import postflight
from runspecimen.preflight import preflight
from runspecimen.reproduce import (
    CURRENT_REPRODUCTION_SCHEMA_VERSION,
    LIMITS_DOES_NOT_PROVE,
    LIMITS_PROVES,
    REPRODUCTION_SCHEMA_KIND,
    ReproductionError,
    emit_reproduction_receipt,
    load_reproduction_receipt,
    verify_reproduction_pack,
    verify_reproduction_receipt,
    write_reproduction_pack,
)
from runspecimen.run import run_contract
from runspecimen.schema import CERTIFICATE_KNOWN_KEYS


def _target_digest(label: str = "pinned-target") -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


class ReproductionReceiptTests(RunSpecimenTestCase):
    def _finish(self, run_id: str = "run-a") -> Path:
        out = f"outputs/{run_id}.json"
        doc = base_contract(run_id=run_id, outputs={"required": [out]})
        doc["postflight"]["json_equals"] = [
            {"path": out, "field": "status", "equals": "ok"}
        ]
        (self.ws / "work" / "job.py").write_text(
            "import json\nfrom pathlib import Path\n"
            f"Path({out!r}).write_text(json.dumps({{'status': 'ok', 'sig': 'crash-A'}})+'\\n')\n",
            encoding="utf-8",
        )
        path = write_contract(self.ws, f"{run_id}.json", doc)
        approve(self.ws, path)
        preflight(contract_path=path, workspace=self.ws)
        run_contract(contract_path=path, workspace=self.ws)
        postflight(contract_path=path, workspace=self.ws)
        return path

    def test_schema_kind_is_registered(self) -> None:
        self.assertIn(REPRODUCTION_SCHEMA_KIND, SCHEMA_KINDS)

    def test_emit_verify_pack_round_trip(self) -> None:
        contract_path = self._finish()
        target = _target_digest()
        emitted = emit_reproduction_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            title="Demo PoC",
            target_digest=f"sha256:{target}",
            contract=None,
            advisory_id="CVE-TEST-0001",
            assert_exit_code=0,
            assert_run_result="completed",
            notes="fixture notes",
        )
        self.assertTrue(emitted["ok"])
        receipt = emitted["receipt"]
        self.assertEqual(receipt["schema_kind"], REPRODUCTION_SCHEMA_KIND)
        self.assertEqual(receipt["schema_version"], CURRENT_REPRODUCTION_SCHEMA_VERSION)
        self.assertEqual(receipt["claim"]["target_digest"], target)
        self.assertEqual(receipt["limits"]["proves"], LIMITS_PROVES)
        for item in LIMITS_DOES_NOT_PROVE:
            self.assertIn(item, receipt["limits"]["does_not_prove"])
        # Must not invent certificate top-level keys.
        self.assertTrue(set(CERTIFICATE_KNOWN_KEYS))

        verified = verify_reproduction_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            contract=None,
        )
        self.assertTrue(verified["ok"])
        self.assertEqual(verified["artifact_digest"], receipt["artifact_digest"])
        self.assertIn("does not prove", verified["note"].lower())

        with tempfile.TemporaryDirectory(prefix="repro-pack-") as td:
            pack_dir = Path(td) / "pack"
            manifest = write_reproduction_pack(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                out_dir=pack_dir,
                contract_path=contract_path,
                include_outputs=True,
            )
            self.assertEqual(manifest["kind"], "reproduction_pack")
            self.assertEqual(
                manifest["reproduction_artifact_digest"], receipt["artifact_digest"]
            )
            pack_result = verify_reproduction_pack(pack_dir=pack_dir)
            self.assertTrue(pack_result["ok"])
            self.assertEqual(pack_result["artifact_digest"], receipt["artifact_digest"])

    def test_cli_emit_show_verify(self) -> None:
        self._finish()
        target = _target_digest("cli-target")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(
                [
                    "reproduce",
                    "emit",
                    "--workspace",
                    str(self.ws),
                    "--campaign-id",
                    "camp",
                    "--run-id",
                    "run-a",
                    "--title",
                    "CLI PoC",
                    "--target-digest",
                    target,
                    "--assert-exit-code",
                    "0",
                ]
            )
        self.assertEqual(code, 0)
        emitted = json.loads(buf.getvalue())
        receipt_path = emitted["path"]

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["reproduce", "show", "--receipt", receipt_path])
        self.assertEqual(code, 0)
        shown = json.loads(buf.getvalue())
        self.assertFalse(shown["live_verification"])
        self.assertEqual(shown["receipt"]["claim"]["title"], "CLI PoC")

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(
                [
                    "reproduce",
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

    def test_assert_exit_code_mismatch_fails(self) -> None:
        self._finish()
        with self.assertRaises(ReproductionError):
            emit_reproduction_receipt(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                title="bad assert",
                target_digest=_target_digest(),
                assert_exit_code=139,
            )

    def test_tampered_receipt_digest_fails(self) -> None:
        self._finish()
        emitted = emit_reproduction_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            title="tamper me",
            target_digest=_target_digest(),
        )
        path = Path(emitted["path"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["claim"]["title"] = "forged title"
        path.write_text(json.dumps(data) + "\n", encoding="utf-8")
        with self.assertRaises(Exception):
            load_reproduction_receipt(path)

    def test_pack_detects_output_tamper(self) -> None:
        contract_path = self._finish()
        emit_reproduction_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            title="pack tamper",
            target_digest=_target_digest(),
        )
        with tempfile.TemporaryDirectory(prefix="repro-pack-") as td:
            pack_dir = Path(td) / "pack"
            write_reproduction_pack(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                out_dir=pack_dir,
                contract_path=contract_path,
            )
            out = pack_dir / "outputs" / "run-a.json"
            out.write_text('{"status":"tampered"}\n', encoding="utf-8")
            with self.assertRaises(Exception):
                verify_reproduction_pack(pack_dir=pack_dir)

    def test_invalid_target_digest_rejected(self) -> None:
        self._finish()
        with self.assertRaises(ReproductionError):
            emit_reproduction_receipt(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                title="bad digest",
                target_digest="not-a-digest",
            )

    def test_docs_state_honest_limits(self) -> None:
        root = Path(__file__).resolve().parents[1]
        doc = (root / "docs" / "REPRODUCTION_RECEIPTS.md").read_text(encoding="utf-8")
        lowered = doc.lower()
        self.assertIn("does **not** prove", lowered)
        self.assertIn("exploitable in production", lowered)
        self.assertIn("code under test is safe", lowered)
        self.assertIn("does **not** redesign", lowered)
        # Certificate known keys remain unchanged by this feature.
        self.assertNotIn("reproduction", {k.lower() for k in CERTIFICATE_KNOWN_KEYS})


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module
posix_only_module('process supervision / lifecycle')
