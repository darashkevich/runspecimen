"""Verify QUICKSTART.md documents the real CLI ceremony accurately."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tests.helpers import ROOT, SRC, approve

QUICKSTART = ROOT / "docs" / "QUICKSTART.md"
DEMO_RC = ROOT / "scripts" / "demo_rc.sh"

# Stable verify fields documented in QUICKSTART.md (values for hashes vary).
VERIFY_STATIC_FIELDS = {
    "ok": True,
    "campaign_id": "demo-campaign",
    "run_id": "run-001",
    "confirm_channel": "local_tty_approve",
    "confirm_channel_note": None,
    "evidence_binding": None,
    "event_chain": "ok",
}
VERIFY_DYNAMIC_KEYS = ("certificate_id", "event_head")


def _expected_verify_json_from_quickstart() -> dict:
    text = QUICKSTART.read_text(encoding="utf-8")
    match = re.search(r"## Expected output\s+```json\s*(\{.*?\})\s*```", text, re.DOTALL)
    if match is None:
        raise AssertionError("QUICKSTART.md missing Expected output JSON fence")
    return json.loads(match.group(1))


def _live_verify_payload() -> dict:
    """Drive init-demo → approve → … → verify via the real CLI modules."""
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))
    from runspecimen.cli import main
    from runspecimen.contract import load_contract
    from runspecimen.postflight import postflight
    from runspecimen.preflight import preflight
    from runspecimen.run import run_contract

    parent = Path(tempfile.mkdtemp(prefix="rs-quickstart-verify-"))
    ws = parent / "demo"
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = main(["init-demo", "--workspace", str(ws)])
    if rc != 0:
        raise AssertionError(f"init-demo failed: {err.getvalue()}")
    contract_path = ws / "contract.json"
    contract = load_contract(contract_path)
    approve(ws, contract_path)
    preflight(contract_path=contract_path, workspace=ws)
    run_contract(contract_path=contract_path, workspace=ws)
    postflight(contract_path=contract_path, workspace=ws)
    verify_out, verify_err = io.StringIO(), io.StringIO()
    with redirect_stdout(verify_out), redirect_stderr(verify_err):
        verify_rc = main(
            [
                "verify",
                "--workspace",
                str(ws),
                "--contract",
                str(contract_path),
                "--campaign-id",
                contract.campaign_id,
                "--run-id",
                contract.run_id,
            ]
        )
    if verify_rc != 0:
        raise AssertionError(f"verify failed: {verify_err.getvalue()}")
    return json.loads(verify_out.getvalue())


class QuickstartDocTests(unittest.TestCase):
    """Verify QUICKSTART.md accurately documents the CLI ceremony."""

    def test_quickstart_exists_and_has_ceremony_steps(self) -> None:
        self.assertTrue(QUICKSTART.is_file())
        text = QUICKSTART.read_text(encoding="utf-8")
        for step in ["approve", "preflight", "run", "postflight", "verify"]:
            self.assertIn(f"runspecimen {step}", text)
        self.assertIn("campaign-id demo-campaign", text)
        self.assertIn("run-id run-001", text)

    def test_quickstart_links_threat_model_and_user_guide(self) -> None:
        text = QUICKSTART.read_text(encoding="utf-8")
        self.assertIn("THREAT_MODEL.md", text)
        self.assertIn("USER_GUIDE.md", text)

    def test_quickstart_mentions_tty_requirement(self) -> None:
        text = QUICKSTART.read_text(encoding="utf-8").lower()
        self.assertIn("tty", text)
        self.assertIn("type", text)
        self.assertIn("approve", text)

    def test_quickstart_does_not_promise_scheduler_or_remote(self) -> None:
        text = QUICKSTART.read_text(encoding="utf-8").lower()
        for forbidden in ["scheduler", "cron", "remote exec", "parallel worker"]:
            self.assertNotIn(forbidden, text)

    def test_quickstart_disclaims_isolation_default(self) -> None:
        text = QUICKSTART.read_text(encoding="utf-8").lower()
        self.assertIn("none", text)
        self.assertIn("not confined", text.replace("not covered", "").replace("not a ", ""))

    def test_demo_rc_script_exists_and_drives_real_cli(self) -> None:
        self.assertTrue(DEMO_RC.is_file())
        text = DEMO_RC.read_text(encoding="utf-8")
        self.assertIn("runspecimen approve", text)
        self.assertIn("runspecimen preflight", text)
        self.assertIn("runspecimen run", text)
        self.assertIn("runspecimen postflight", text)
        self.assertIn("runspecimen verify", text)
        self.assertIn("REAL", text.upper())
        self.assertNotIn("skip_tty_check", text)

    def test_demo_rc_includes_adversarial_tests(self) -> None:
        text = DEMO_RC.read_text(encoding="utf-8")
        self.assertIn("provenance drift", text.lower())
        self.assertIn("second launch", text.lower())
        self.assertIn("was blocked", text.lower())

    def test_quickstart_commands_match_quickstart_output(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
        completed = subprocess.run(
            [sys.executable, "-m", "runspecimen", "quickstart"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            cwd=str(ROOT),
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        quickstart_text = QUICKSTART.read_text(encoding="utf-8")
        for cmd in ["init-demo", "doctor", "validate", "approve"]:
            self.assertIn(f"runspecimen {cmd}", completed.stdout)
            self.assertIn(f"runspecimen {cmd}", quickstart_text)

    def test_quickstart_verify_json_matches_live_cli(self) -> None:
        """Pin Expected output JSON fields (incl. confirm_channel) to live verify."""
        documented = _expected_verify_json_from_quickstart()
        live = _live_verify_payload()

        self.assertEqual(set(documented), set(live), "documented verify keys must match live CLI")
        for key, expected in VERIFY_STATIC_FIELDS.items():
            self.assertEqual(
                documented.get(key),
                expected,
                f"QUICKSTART.md verify field {key!r} must document {expected!r}",
            )
            self.assertEqual(
                live.get(key),
                expected,
                f"live verify field {key!r} must be {expected!r}",
            )
            self.assertEqual(
                documented.get(key),
                live.get(key),
                f"QUICKSTART.md verify field {key!r} drifted from live CLI",
            )
        for key in VERIFY_DYNAMIC_KEYS:
            self.assertIn(key, documented)
            self.assertIsInstance(live.get(key), str)
            self.assertTrue(live[key], f"live {key} must be non-empty")

        text = QUICKSTART.read_text(encoding="utf-8")
        lowered = text.lower().replace("run-id", "run id")
        self.assertIn("local_tty_approve", text)
        self.assertNotIn('"confirm_channel": "local_tty"', text)
        # After the ceremony the lease is released; refusal is run-ID reuse.
        self.assertNotIn("No second run can start", text)
        self.assertIn("run id not reusable", lowered)
        self.assertIn("run already in phase='postflighted'; refuse re-entry", text)

    def test_quickstart_timing_table_present(self) -> None:
        text = QUICKSTART.read_text(encoding="utf-8")
        self.assertIn("Typical time", text)
        self.assertIn("Under", text)


class DemoRcScriptTests(unittest.TestCase):
    """Verify demo_rc.sh is well-documented and adversarial."""

    def test_script_has_header_comment(self) -> None:
        text = DEMO_RC.read_text(encoding="utf-8")
        lines = text.split("\n")
        self.assertTrue(lines[0].startswith("#!/bin/sh"))
        self.assertIn("demo_rc.sh", lines[1])

    def test_script_documents_tty_requirement(self) -> None:
        text = DEMO_RC.read_text(encoding="utf-8")
        self.assertIn("TTY", text.upper())
        self.assertTrue(
            "type approve" in text.lower() or "you typed approve" in text.lower(),
            "Script should document TTY approval requirement",
        )

    def test_script_references_quickstart_docs(self) -> None:
        text = DEMO_RC.read_text(encoding="utf-8")
        self.assertIn("QUICKSTART.md", text)


if __name__ == "__main__":
    unittest.main()
