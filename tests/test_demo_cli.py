"""Installed-product onboarding must never overwrite or approve a workspace."""

import contextlib
import io
import json
import os
import subprocess
import sys
from unittest.mock import patch

from tests.helpers import RunSpecimenTestCase
from runspecimen.cli import main
from runspecimen.contract import check_contract_paths, load_contract
from runspecimen.demo import init_demo
from runspecimen.errors import RunSpecimenError


class TestDemoCLI(RunSpecimenTestCase):
    def test_demo_creates_valid_unapproved_contract_without_outputs(self):
        destination = self.ws / "new demo"
        result = init_demo(destination)
        contract = load_contract(destination / "contract.json")
        check_contract_paths(contract, destination)
        self.assertFalse(result["approved"])
        self.assertFalse(result["executed"])
        self.assertFalse((destination / ".runspecimen").exists())
        self.assertEqual(list((destination / "outputs").iterdir()), [])
        self.assertEqual(contract.postflight.json_equals[1].equals, 338350)

    def test_demo_uses_cli_interpreter_despite_conflicting_path(self):
        destination = self.ws / "new demo"
        init_demo(destination)
        contract = load_contract(destination / "contract.json")
        self.assertEqual(contract.argv[0], sys.executable)
        self.assertTrue(os.path.isabs(contract.argv[0]))
        fake_bin = self.ws / "conflicting-bin"
        fake_bin.mkdir()
        fake_python = fake_bin / "python3"
        fake_python.write_text("#!/bin/sh\nexit 73\n", encoding="utf-8")
        fake_python.chmod(0o755)
        env = dict(os.environ, PATH=str(fake_bin))
        # Execute only the demo payload, not approval or lifecycle commands.
        result = subprocess.run(contract.argv, cwd=destination, env=env,
                                text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads((destination / "outputs/result.json").read_text(encoding="utf-8"))
        self.assertEqual(output, {"status": "ok", "sum_of_squares": 338350})
        self.assertFalse((destination / ".runspecimen").exists())

    def test_demo_refuses_existing_directory_without_mutation(self):
        sentinel = self.ws / "important.txt"
        sentinel.write_text("preserve me", encoding="utf-8")
        before = sorted(self.ws.rglob("*"))
        with self.assertRaises(RunSpecimenError):
            init_demo(self.ws)
        self.assertEqual(sorted(self.ws.rglob("*")), before)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "preserve me")

    def test_cli_missing_contract_has_readable_error_without_traceback(self):
        error = io.StringIO()
        with contextlib.redirect_stderr(error):
            code = main(["validate", "--workspace", str(self.ws), "--contract", str(self.ws / "missing.json")])
        self.assertEqual(code, 1)
        self.assertIn("RunSpecimen error:", error.getvalue())
        self.assertNotIn("Traceback", error.getvalue())

    def test_interrupted_dashboard_does_not_claim_no_approval_exists(self):
        error = io.StringIO()
        with patch("runspecimen.dashboard.start_dashboard", side_effect=KeyboardInterrupt), contextlib.redirect_stderr(error):
            code = main(["dashboard", "--workspace", str(self.ws), "--contract", "unused.json"])
        self.assertEqual(code, 130)
        self.assertIn("inspect status", error.getvalue())
        self.assertNotIn("no approval was recorded", error.getvalue())

from tests.platform_markers import posix_only_module
posix_only_module('CLI lifecycle')
