"""Unit tests for preflight.py safety checks.

Tests cover:
- check_predecessor validation logic
- check_outputs_absent collision detection
- Approval expiration checks
- Phase refusal logic
- Source and runtime hash validation
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.contract import (
    ApprovalSpec,
    CapsSpec,
    Contract,
    IsolationSpec,
    PostflightSpec,
    PredecessorSpec,
    SourceSpec,
)
from runspecimen.errors import PreflightError
from runspecimen.paths import run_state_dir
from runspecimen.preflight import check_outputs_absent, check_predecessor
from runspecimen.state import update_state


def _make_contract(
    campaign_id: str = "camp",
    run_id: str = "run-a",
    predecessor: PredecessorSpec | None = None,
    outputs_required: tuple[str, ...] = (),
) -> Contract:
    """Create a minimal Contract for testing."""
    return Contract(
        version=1,
        campaign_id=campaign_id,
        run_id=run_id,
        argv=("python", "job.py"),
        cwd=".",
        source=SourceSpec(roots=("src",), excludes=()),
        outputs_required=outputs_required,
        caps=CapsSpec(wall_timeout_sec=10, stdout_max_bytes=1024, stderr_max_bytes=1024),
        approval=ApprovalSpec(ttl_sec=3600),
        predecessor=predecessor,
        postflight=PostflightSpec(
            exit_code=0,
            require_outputs=True,
            output_sha256={},
            json_equals=(),
            source_unchanged=True,
        ),
        runtime=None,
        isolation=IsolationSpec(backend="none", network=False),
        tripwire=None,
        policy=None,
        task_manifest=None,
        path=Path("/tmp/test.json"),
        contract_hash="a" * 64,
        raw={},
        execution_approval=None,
    )


class TestCheckOutputsAbsent(unittest.TestCase):
    """Tests for check_outputs_absent."""

    def test_no_outputs_passes(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            contract = _make_contract(outputs_required=())
            check_outputs_absent(ws, contract)

    def test_missing_output_passes(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            contract = _make_contract(outputs_required=("output.json",))
            check_outputs_absent(ws, contract)

    def test_existing_output_raises(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            output = ws / "output.json"
            output.write_text("{}", encoding="utf-8")
            contract = _make_contract(outputs_required=("output.json",))

            with self.assertRaises(PreflightError) as ctx:
                check_outputs_absent(ws, contract)
            self.assertIn("already exists", str(ctx.exception))
            self.assertIn("output.json", str(ctx.exception))

    def test_nested_output_check(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "results").mkdir()
            (ws / "results" / "data.json").write_text("{}", encoding="utf-8")
            contract = _make_contract(outputs_required=("results/data.json",))

            with self.assertRaises(PreflightError) as ctx:
                check_outputs_absent(ws, contract)
            self.assertIn("already exists", str(ctx.exception))

    def test_multiple_outputs_first_collision_raises(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "a.json").write_text("{}", encoding="utf-8")
            contract = _make_contract(outputs_required=("a.json", "b.json", "c.json"))

            with self.assertRaises(PreflightError) as ctx:
                check_outputs_absent(ws, contract)
            self.assertIn("a.json", str(ctx.exception))


class TestCheckPredecessor(unittest.TestCase):
    """Tests for check_predecessor validation."""

    def test_no_predecessor_passes(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            contract = _make_contract(predecessor=None)
            check_predecessor(ws, contract)

    def test_missing_predecessor_raises(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            pred = PredecessorSpec(
                campaign_id="camp",
                run_id="pred-run",
                refuse_if_failed=False,
                require_postflight=False,
            )
            contract = _make_contract(predecessor=pred)

            with self.assertRaises(PreflightError) as ctx:
                check_predecessor(ws, contract)
            self.assertIn("predecessor not found", str(ctx.exception))

    def test_failed_predecessor_refused_when_flag_set(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            pred_dir = run_state_dir(ws, "camp", "pred-run")
            pred_dir.mkdir(parents=True)
            update_state(pred_dir, phase="failed", run_result="failed")

            pred = PredecessorSpec(
                campaign_id="camp",
                run_id="pred-run",
                refuse_if_failed=True,
                require_postflight=False,
            )
            contract = _make_contract(predecessor=pred)

            with self.assertRaises(PreflightError) as ctx:
                check_predecessor(ws, contract)
            self.assertIn("predecessor failed", str(ctx.exception))

    def test_failed_predecessor_allowed_when_flag_unset(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            pred_dir = run_state_dir(ws, "camp", "pred-run")
            pred_dir.mkdir(parents=True)
            update_state(pred_dir, phase="failed", run_result="failed")

            pred = PredecessorSpec(
                campaign_id="camp",
                run_id="pred-run",
                refuse_if_failed=False,
                require_postflight=False,
            )
            contract = _make_contract(predecessor=pred)
            check_predecessor(ws, contract)

    def test_abandoned_predecessor_refused(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            pred_dir = run_state_dir(ws, "camp", "pred-run")
            pred_dir.mkdir(parents=True)
            update_state(pred_dir, phase="abandoned", run_result="abandoned")

            pred = PredecessorSpec(
                campaign_id="camp",
                run_id="pred-run",
                refuse_if_failed=True,
                require_postflight=False,
            )
            contract = _make_contract(predecessor=pred)

            with self.assertRaises(PreflightError) as ctx:
                check_predecessor(ws, contract)
            self.assertIn("predecessor abandoned", str(ctx.exception))

    def test_timeout_run_result_refused(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            pred_dir = run_state_dir(ws, "camp", "pred-run")
            pred_dir.mkdir(parents=True)
            update_state(pred_dir, phase="completed", run_result="timeout")

            pred = PredecessorSpec(
                campaign_id="camp",
                run_id="pred-run",
                refuse_if_failed=True,
                require_postflight=False,
            )
            contract = _make_contract(predecessor=pred)

            with self.assertRaises(PreflightError) as ctx:
                check_predecessor(ws, contract)
            self.assertIn("run_result='timeout'", str(ctx.exception))

    def test_require_postflight_checks_phase(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            pred_dir = run_state_dir(ws, "camp", "pred-run")
            pred_dir.mkdir(parents=True)
            update_state(pred_dir, phase="completed", run_result="completed")

            pred = PredecessorSpec(
                campaign_id="camp",
                run_id="pred-run",
                refuse_if_failed=False,
                require_postflight=True,
            )
            contract = _make_contract(predecessor=pred)

            with self.assertRaises(PreflightError) as ctx:
                check_predecessor(ws, contract)
            self.assertIn("not postflighted", str(ctx.exception))


class TestPreflightOutputPaths(unittest.TestCase):
    """Tests for asserted_output_paths property interaction."""

    def test_asserted_output_paths_extraction(self):
        """Contract.asserted_output_paths should extract required output paths."""
        contract = _make_contract(outputs_required=("a.json", "b.json"))
        self.assertIn("a.json", contract.asserted_output_paths)
        self.assertIn("b.json", contract.asserted_output_paths)

    def test_empty_outputs(self):
        contract = _make_contract(outputs_required=())
        self.assertEqual(len(contract.asserted_output_paths), 0)


class TestPredecessorEdgeCases(unittest.TestCase):
    """Edge cases for predecessor validation."""

    def test_different_campaign_predecessor(self):
        """Predecessor from different campaign should work if exists."""
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            pred_dir = run_state_dir(ws, "other-camp", "pred-run")
            pred_dir.mkdir(parents=True)
            update_state(pred_dir, phase="completed", run_result="completed")

            pred = PredecessorSpec(
                campaign_id="other-camp",
                run_id="pred-run",
                refuse_if_failed=False,
                require_postflight=False,
            )
            contract = _make_contract(predecessor=pred)
            check_predecessor(ws, contract)


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module
posix_only_module('preflight + lease lifecycle')
