"""Tests for the paid Audit Pack (Evidence Pack PART B)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import (
    SRC,
    RunSpecimenTestCase,
    approve,
    base_contract,
    write_contract,
)

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.audit_pack import (
    build_control_mapping,
    render_control_mapping_markdown,
    verify_audit_pack,
    write_audit_pack,
)
from runspecimen.cli import main
from runspecimen.errors import RunSpecimenError
from runspecimen.paths import run_state_dir
from runspecimen.postflight import postflight
from runspecimen.preflight import preflight
from runspecimen.run import run_contract


class AuditPackBuildTests(RunSpecimenTestCase):
    def _complete_with_policy(self, *, run_id: str = "run-a") -> Path:
        policy = {
            "version": 1,
            "id": "research-default",
            "max_wall_timeout_sec": 30,
            "argv0_allow": [sys.executable],
            "require_isolation_backend": "none",
        }
        blob = (json.dumps(policy, indent=2, sort_keys=True) + "\n").encode("utf-8")
        (self.ws / "policy.json").write_bytes(blob)
        digest = hashlib.sha256(blob).hexdigest()
        out = f"outputs/{run_id}.json"
        doc = base_contract(
            run_id=run_id,
            outputs={"required": [out]},
            policy={"id": "research-default", "path": "policy.json", "sha256": digest},
            argv=[sys.executable, "work/job.py"],
        )
        doc["postflight"]["json_equals"] = [{"path": out, "field": "status", "equals": "ok"}]
        (self.ws / "work" / "job.py").write_text(
            "import json\nfrom pathlib import Path\n"
            f"Path({out!r}).parent.mkdir(parents=True, exist_ok=True)\n"
            f"Path({out!r}).write_text(json.dumps({{'status': 'ok'}})+'\\n')\n",
            encoding="utf-8",
        )
        cpath = write_contract(self.ws, f"{run_id}.json", doc)
        approve(self.ws, cpath)
        preflight(contract_path=cpath, workspace=self.ws)
        run_contract(contract_path=cpath, workspace=self.ws)
        postflight(contract_path=cpath, workspace=self.ws)
        return cpath

    def _complete_bare(self, *, run_id: str = "run-a") -> Path:
        out = f"outputs/{run_id}.json"
        doc = base_contract(run_id=run_id, outputs={"required": [out]})
        doc["postflight"]["json_equals"] = [{"path": out, "field": "status", "equals": "ok"}]
        (self.ws / "work" / "job.py").write_text(
            "import json\nfrom pathlib import Path\n"
            f"Path({out!r}).parent.mkdir(parents=True, exist_ok=True)\n"
            f"Path({out!r}).write_text(json.dumps({{'status': 'ok'}})+'\\n')\n",
            encoding="utf-8",
        )
        cpath = write_contract(self.ws, f"{run_id}.json", doc)
        approve(self.ws, cpath)
        preflight(contract_path=cpath, workspace=self.ws)
        run_contract(contract_path=cpath, workspace=self.ws)
        postflight(contract_path=cpath, workspace=self.ws)
        return cpath

    def test_audit_pack_builds_and_verifies_offline(self) -> None:
        cpath = self._complete_with_policy()
        with tempfile.TemporaryDirectory(prefix="rs-audit-out-") as td:
            dest = Path(td) / "pack"
            result = write_audit_pack(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                out_dir=dest,
                contract_path=cpath,
                include_attestation=True,
                zip_archive=True,
                require_complete_controls=True,
            )
            self.assertTrue(result["ok"], result)
            self.assertTrue(result["control_mapping_ok"], result)
            self.assertEqual(result["missing_evidence_ids"], [])
            self.assertTrue((dest / "pack_manifest.json").is_file())
            self.assertTrue((dest / "control_mapping.json").is_file())
            self.assertTrue((dest / "CONTROL_MAPPING.md").is_file())
            self.assertTrue((dest / "dependency_closure.json").is_file())
            self.assertTrue((dest / "sbom.cdx.json").is_file())
            self.assertTrue((dest / "aibom.json").is_file())
            self.assertTrue((dest / "offline_verify.py").is_file())
            self.assertTrue((dest / "contract.json").is_file())
            self.assertTrue((dest / "policy.json").is_file())
            self.assertTrue((dest / "certificate.json").is_file())
            self.assertTrue((dest / "attestation.intoto.json").is_file())
            self.assertTrue(Path(result["zip_path"]).is_file())

            verification = verify_audit_pack(dest)
            self.assertTrue(verification["ok"], verification)
            self.assertFalse(verification["live_provenance_checked"])

            # Stdlib offline script (no runspecimen import required).
            proc = subprocess.run(
                [sys.executable, str(dest / "offline_verify.py"), str(dest)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn('"ok":true', proc.stdout.lower().replace(" ", ""))

            mapping = json.loads((dest / "control_mapping.json").read_text(encoding="utf-8"))
            self.assertEqual(mapping["framing"], "supporting_evidence_for")
            self.assertTrue(mapping["not_a_compliance_claim"])
            self.assertTrue(mapping["not_a_certification"])
            ids = {c["id"] for c in mapping["controls"]}
            self.assertIn("OWASP-ASI01", ids)
            self.assertIn("OWASP-ASI05", ids)
            self.assertIn("NIST-AGENT-ID-HITL", ids)
            self.assertIn("NIST-AGENT-ID-MANDATE", ids)
            self.assertIn("NIST-AGENT-ID-SHORT-LIVED", ids)
            q_ids = {q["id"] for q in mapping["questionnaire_support"]}
            self.assertIn("SOC2-CC-CHANGE-AUDIT", q_ids)
            self.assertIn("ISO42001-HUMAN-OVERSIGHT", q_ids)
            self.assertIn("EU-AIA-ART12-RECORDKEEPING", q_ids)
            self.assertIn("EU-AIA-ART14-HUMAN-OVERSIGHT", q_ids)
            for ctrl in mapping["controls"]:
                self.assertEqual(ctrl["status"], "evidence_present", ctrl)
                self.assertTrue(ctrl["evidence"], ctrl)
            md = (dest / "CONTROL_MAPPING.md").read_text(encoding="utf-8")
            self.assertIn("supporting evidence", md.lower())
            self.assertNotIn("compliant with", md.lower())

            sbom = json.loads((dest / "sbom.cdx.json").read_text(encoding="utf-8"))
            self.assertEqual(sbom["bomFormat"], "CycloneDX")
            self.assertTrue(sbom["components"])
            aibom = json.loads((dest / "aibom.json").read_text(encoding="utf-8"))
            self.assertEqual(aibom["schema_kind"], "runspecimen_aibom")
            self.assertTrue(aibom["components"])

            manifest = json.loads((dest / "pack_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["kind"], "audit_pack")
            self.assertTrue(manifest["not_a_compliance_claim"])
            self.assertIn("Not a certification", manifest["positioning"])

    def test_missing_policy_fails_closed_for_asi05(self) -> None:
        cpath = self._complete_bare()
        with tempfile.TemporaryDirectory(prefix="rs-audit-bare-") as td:
            dest = Path(td) / "pack"
            result = write_audit_pack(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                out_dir=dest,
                contract_path=cpath,
                include_attestation=False,
                zip_archive=False,
                require_complete_controls=False,
            )
            self.assertTrue(result["ok"], result)
            self.assertFalse(result["control_mapping_ok"])
            self.assertIn("OWASP-ASI05", result["missing_evidence_ids"])

            mapping = json.loads((dest / "control_mapping.json").read_text(encoding="utf-8"))
            asi05 = next(c for c in mapping["controls"] if c["id"] == "OWASP-ASI05")
            self.assertEqual(asi05["status"], "evidence_missing")
            self.assertTrue(asi05["gaps"])

            with self.assertRaises(RunSpecimenError):
                write_audit_pack(
                    workspace=self.ws,
                    campaign_id="camp",
                    run_id="run-a",
                    out_dir=Path(td) / "pack2",
                    contract_path=cpath,
                    include_attestation=False,
                    zip_archive=False,
                    require_complete_controls=True,
                )

    def test_tampered_certificate_fails_offline_verify(self) -> None:
        cpath = self._complete_with_policy()
        with tempfile.TemporaryDirectory(prefix="rs-audit-tamper-") as td:
            dest = Path(td) / "pack"
            write_audit_pack(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                out_dir=dest,
                contract_path=cpath,
                include_attestation=False,
                zip_archive=False,
            )
            cert_path = dest / "certificate.json"
            cert = json.loads(cert_path.read_text(encoding="utf-8"))
            cert["run_result"] = "tampered"
            cert_path.write_text(json.dumps(cert, indent=2) + "\n", encoding="utf-8")
            # Refresh pack_manifest digest for certificate so the digest check
            # passes and we specifically exercise certificate_id fail-closed.
            manifest_path = dest / "pack_manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            from runspecimen.hashutil import sha256_file

            manifest["files"]["certificate.json"] = sha256_file(cert_path)
            manifest_path.write_text(
                json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            result = verify_audit_pack(dest)
            self.assertFalse(result["ok"])
            self.assertTrue(any("certificate_id" in e for e in result["errors"]))

    def test_tampered_file_digest_fails(self) -> None:
        cpath = self._complete_bare()
        with tempfile.TemporaryDirectory(prefix="rs-audit-digest-") as td:
            dest = Path(td) / "pack"
            write_audit_pack(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                out_dir=dest,
                contract_path=cpath,
                include_attestation=False,
                zip_archive=False,
            )
            (dest / "README.md").write_text("tampered\n", encoding="utf-8")
            result = verify_audit_pack(dest)
            self.assertFalse(result["ok"])
            self.assertTrue(any("digest mismatch" in e for e in result["errors"]))

    def test_refuse_destination_inside_workspace(self) -> None:
        cpath = self._complete_bare()
        with self.assertRaises(RunSpecimenError):
            write_audit_pack(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                out_dir=self.ws / "inside-pack",
                contract_path=cpath,
                include_attestation=False,
                zip_archive=False,
            )

    def test_cli_build_and_verify(self) -> None:
        cpath = self._complete_with_policy()
        with tempfile.TemporaryDirectory(prefix="rs-audit-cli-") as td:
            dest = Path(td) / "pack"
            code = main(
                [
                    "audit-pack",
                    "build",
                    "--workspace",
                    str(self.ws),
                    "--campaign-id",
                    "camp",
                    "--run-id",
                    "run-a",
                    "--contract",
                    str(cpath),
                    "--out",
                    str(dest),
                    "--no-zip",
                ]
            )
            self.assertEqual(code, 0)
            code = main(["audit-pack", "verify", "--pack", str(dest)])
            self.assertEqual(code, 0)


class ControlMappingUnitTests(unittest.TestCase):
    def test_unknown_missing_evidence_fails_closed(self) -> None:
        report = build_control_mapping(
            pack_files=set(),
            cert=None,
            approval_present=False,
            policy_present=False,
            contract_present=False,
            events_present=False,
            attestation_present=False,
            confirm_channel=None,
        )
        self.assertFalse(report["ok"])
        self.assertTrue(report["missing_evidence_ids"])
        for ctrl in report["controls"]:
            self.assertEqual(ctrl["status"], "evidence_missing")
            self.assertTrue(ctrl["gaps"])
        md = render_control_mapping_markdown(report)
        self.assertIn("fail closed", md.lower())
        self.assertIn("supporting evidence", md.lower())
        self.assertNotIn("compliant with", md.lower())

    def test_cli_help_registers_audit_pack(self) -> None:
        from runspecimen.cli_expansion import register_expansion_parsers
        import argparse

        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="command")
        register_expansion_parsers(sub)
        args = parser.parse_args(
            ["audit-pack", "verify", "--pack", "/tmp/example"]
        )
        self.assertEqual(args.command, "audit-pack")
        self.assertEqual(args.audit_pack_command, "verify")


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module
posix_only_module('process supervision / lifecycle')
