"""Verify QUICKSTART.md documents the real CLI ceremony accurately."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

from tests.helpers import ROOT, SRC

QUICKSTART = ROOT / "docs" / "QUICKSTART.md"
DEMO_RC = ROOT / "scripts" / "demo_rc.sh"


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
