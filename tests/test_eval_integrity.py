"""Tests for Eval Integrity Mode.

Verifies:
1. Runner cannot write grader/results (enforced via contract + digest checks)
2. Digests are bound and tamper-detected
3. N-repeat stability verdict is correct
4. Attestation verifies offline and fails closed on tamper
5. No un-backed 'pass' (requires computation trace)
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from runspecimen.eval_integrity import (
    EvalIntegrityError,
    ModelBinding,
    DatasetBinding,
    GraderSpec,
    EvalIntegrityContract,
    STABILITY_VERDICT_STABLE,
    STABILITY_VERDICT_UNSTABLE,
    STABILITY_VERDICT_INSUFFICIENT,
    _parse_model_binding,
    _parse_dataset_binding,
    _parse_grader_spec,
    parse_eval_integrity_contract,
    load_eval_integrity_contract,
    build_eval_run_result,
    parse_eval_run_result,
    compute_stability_report,
    parse_stability_report,
    build_benchmark_attestation,
    parse_benchmark_attestation,
    verify_attestation_offline,
    assert_runner_cannot_write_grader,
    assert_results_not_written_by_runner,
    _assert_earned_pass,
    write_eval_run_result,
    write_graded_result,
    write_stability_report,
    write_benchmark_attestation,
    load_benchmark_attestation,
    eval_integrity_dir,
    load_predecessor_receipt,
    prepare_grader_step,
    sign_benchmark_attestation,
    verify_signed_benchmark_attestation,
    write_signed_benchmark_attestation,
    load_signed_benchmark_attestation,
    issue_signed_benchmark_attestation,
)
from runspecimen.artifact import verify_artifact_digest, bind_artifact_digest
from runspecimen.hashutil import sha256_bytes, sha256_file
from runspecimen.paths import run_state_dir
from runspecimen.signing import SigningKey
from runspecimen.atomic import atomic_write_json


class TestModelBinding(unittest.TestCase):
    def test_parse_model_binding_valid(self) -> None:
        raw = {
            "model_id": "gpt-4",
            "model_version": "2024-01-01",
            "config": {"temperature": 0.7, "max_tokens": 1000},
        }
        binding = _parse_model_binding(raw)
        self.assertEqual(binding.model_id, "gpt-4")
        self.assertEqual(binding.model_version, "2024-01-01")
        self.assertEqual(binding.model_config["temperature"], 0.7)
        self.assertTrue(len(binding.config_digest) == 64)

    def test_parse_model_binding_no_version(self) -> None:
        raw = {"model_id": "claude-3", "config": {}}
        binding = _parse_model_binding(raw)
        self.assertEqual(binding.model_id, "claude-3")
        self.assertIsNone(binding.model_version)

    def test_parse_model_binding_missing_id(self) -> None:
        raw = {"config": {}}
        with self.assertRaises(Exception) as ctx:
            _parse_model_binding(raw)
        self.assertIn("model_id", str(ctx.exception))


class TestDatasetBinding(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp()
        self.workspace = Path(self.tmpdir)
        self.dataset_path = self.workspace / "dataset.jsonl"
        self.dataset_content = '{"prompt": "test1"}\n{"prompt": "test2"}\n'
        self.dataset_path.write_text(self.dataset_content)
        self.dataset_digest = sha256_file(self.dataset_path)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_parse_dataset_binding_valid(self) -> None:
        raw = {
            "dataset_id": "mmlu-test",
            "path": "dataset.jsonl",
            "sha256": self.dataset_digest,
            "sample_count": 2,
        }
        binding = _parse_dataset_binding(raw, self.workspace)
        self.assertEqual(binding.dataset_id, "mmlu-test")
        self.assertEqual(binding.dataset_digest, self.dataset_digest)
        self.assertEqual(binding.sample_count, 2)

    def test_parse_dataset_binding_digest_mismatch(self) -> None:
        raw = {
            "dataset_id": "mmlu-test",
            "path": "dataset.jsonl",
            "sha256": "0" * 64,
            "sample_count": 2,
        }
        with self.assertRaises(Exception) as ctx:
            _parse_dataset_binding(raw, self.workspace)
        self.assertIn("mismatch", str(ctx.exception).lower())

    def test_parse_dataset_binding_missing_file(self) -> None:
        raw = {
            "dataset_id": "mmlu-test",
            "path": "nonexistent.jsonl",
            "sha256": "0" * 64,
        }
        with self.assertRaises(Exception) as ctx:
            _parse_dataset_binding(raw, self.workspace)
        self.assertIn("not found", str(ctx.exception).lower())


class TestGraderSpec(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp()
        self.workspace = Path(self.tmpdir)
        self.grader_path = self.workspace / "grader.py"
        self.grader_content = "def grade(output): return {'score': 1.0, 'passed': True}"
        self.grader_path.write_text(self.grader_content)
        self.grader_digest = sha256_file(self.grader_path)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_parse_grader_spec_valid(self) -> None:
        raw = {
            "grader_id": "exact-match",
            "path": "grader.py",
            "sha256": self.grader_digest,
            "config": {"threshold": 0.5},
        }
        spec = _parse_grader_spec(raw, self.workspace)
        self.assertEqual(spec.grader_id, "exact-match")
        self.assertEqual(spec.grader_digest, self.grader_digest)
        self.assertEqual(spec.grader_config["threshold"], 0.5)

    def test_parse_grader_spec_tampered(self) -> None:
        raw = {
            "grader_id": "exact-match",
            "path": "grader.py",
            "sha256": "a" * 64,
            "config": {},
        }
        with self.assertRaises(Exception) as ctx:
            _parse_grader_spec(raw, self.workspace)
        self.assertIn("mismatch", str(ctx.exception).lower())


class TestRunnerCannotWriteGrader(unittest.TestCase):
    """Test that runner cannot write grader or modify results."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp()
        self.workspace = Path(self.tmpdir)
        self.grader_path = self.workspace / "grader.py"
        self.grader_content = "def grade(x): return x"
        self.grader_path.write_text(self.grader_content)
        self.grader_digest = sha256_file(self.grader_path)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_grader_unchanged_passes(self) -> None:
        assert_runner_cannot_write_grader(
            self.workspace, "grader.py", self.grader_digest
        )

    def test_grader_modified_fails(self) -> None:
        self.grader_path.write_text("MODIFIED GRADER")
        with self.assertRaises(EvalIntegrityError) as ctx:
            assert_runner_cannot_write_grader(
                self.workspace, "grader.py", self.grader_digest
            )
        self.assertIn("TAMPER DETECTED", str(ctx.exception))

    def test_grader_deleted_fails(self) -> None:
        self.grader_path.unlink()
        with self.assertRaises(EvalIntegrityError) as ctx:
            assert_runner_cannot_write_grader(
                self.workspace, "grader.py", self.grader_digest
            )
        self.assertIn("missing", str(ctx.exception).lower())


class TestResultsNotWrittenByRunner(unittest.TestCase):
    """Test that runner cannot pre-write graded results."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp()
        self.workspace = Path(self.tmpdir)
        self.campaign_id = "test-campaign"
        self.run_id = "test-run"
        self.integrity_dir = eval_integrity_dir(
            self.workspace, self.campaign_id, self.run_id
        )
        self.integrity_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_no_graded_results_passes(self) -> None:
        assert_results_not_written_by_runner(
            self.workspace, self.campaign_id, self.run_id, ("output.json",)
        )

    def test_graded_result_exists_fails(self) -> None:
        (self.integrity_dir / "graded_result_0000.json").write_text("{}")
        with self.assertRaises(EvalIntegrityError) as ctx:
            assert_results_not_written_by_runner(
                self.workspace, self.campaign_id, self.run_id, ("output.json",)
            )
        self.assertIn("INTEGRITY VIOLATION", str(ctx.exception))

    def test_stability_report_exists_fails(self) -> None:
        (self.integrity_dir / "stability_report.json").write_text("{}")
        with self.assertRaises(EvalIntegrityError) as ctx:
            assert_results_not_written_by_runner(
                self.workspace, self.campaign_id, self.run_id, ("output.json",)
            )
        self.assertIn("INTEGRITY VIOLATION", str(ctx.exception))

    def test_attestation_exists_fails(self) -> None:
        (self.integrity_dir / "benchmark_attestation.json").write_text("{}")
        with self.assertRaises(EvalIntegrityError) as ctx:
            assert_results_not_written_by_runner(
                self.workspace, self.campaign_id, self.run_id, ("output.json",)
            )
        self.assertIn("INTEGRITY VIOLATION", str(ctx.exception))


class TestDigestBoundAndTamperDetected(unittest.TestCase):
    """Test that digests are properly bound and tampering is detected."""

    def test_eval_run_result_digest_bound(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            dataset_path = workspace / "dataset.jsonl"
            grader_path = workspace / "grader.py"
            dataset_path.write_text('{"x": 1}\n')
            grader_path.write_text("pass")

            contract = self._make_contract(workspace, dataset_path, grader_path)
            result = build_eval_run_result(
                repeat_index=0,
                started_at="2024-01-01T00:00:00Z",
                elapsed_sec=1.5,
                exit_code=0,
                output_digests={"output.json": "a" * 64},
                stdout_tail="ok",
                stderr_tail="",
                contract=contract,
            )
            self.assertIn("artifact_digest", result)
            verify_artifact_digest(result)
            self.assertEqual(result["contract_digest"], contract.contract_digest)

    def test_eval_run_result_tamper_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            dataset_path = workspace / "dataset.jsonl"
            grader_path = workspace / "grader.py"
            dataset_path.write_text('{"x": 1}\n')
            grader_path.write_text("pass")

            contract = self._make_contract(workspace, dataset_path, grader_path)
            result = build_eval_run_result(
                repeat_index=0,
                started_at="2024-01-01T00:00:00Z",
                elapsed_sec=1.5,
                exit_code=0,
                output_digests={"output.json": "a" * 64},
                stdout_tail="ok",
                stderr_tail="",
                contract=contract,
            )
            result["exit_code"] = 1
            with self.assertRaises(Exception) as ctx:
                verify_artifact_digest(result)
            self.assertIn("mismatch", str(ctx.exception).lower())

    def test_stability_report_tamper_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            dataset_path = workspace / "dataset.jsonl"
            grader_path = workspace / "grader.py"
            dataset_path.write_text('{"x": 1}\n')
            grader_path.write_text("pass")

            contract = self._make_contract(workspace, dataset_path, grader_path)
            graded_results = [
                self._make_graded_result(i, 0.9, True) for i in range(3)
            ]
            report = compute_stability_report(
                contract=contract, graded_results=graded_results
            )
            verify_artifact_digest(report)
            report["pass_rate"] = 0.5
            with self.assertRaises(Exception) as ctx:
                verify_artifact_digest(report)
            self.assertIn("mismatch", str(ctx.exception).lower())

    def test_attestation_tamper_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            dataset_path = workspace / "dataset.jsonl"
            grader_path = workspace / "grader.py"
            dataset_path.write_text('{"x": 1}\n')
            grader_path.write_text("pass")

            contract = self._make_contract(workspace, dataset_path, grader_path)
            graded_results = [
                self._make_graded_result(i, 0.9, True) for i in range(3)
            ]
            report = compute_stability_report(
                contract=contract, graded_results=graded_results
            )
            attestation = build_benchmark_attestation(
                contract=contract,
                stability_report=report,
                graded_results=graded_results,
                predecessor_receipt_id="pred-123",
            )
            verify_artifact_digest(attestation)
            attestation["is_stable"] = False
            with self.assertRaises(Exception) as ctx:
                verify_artifact_digest(attestation)
            self.assertIn("mismatch", str(ctx.exception).lower())

    def _make_contract(
        self, workspace: Path, dataset_path: Path, grader_path: Path
    ) -> EvalIntegrityContract:
        dataset_digest = sha256_file(dataset_path)
        grader_digest = sha256_file(grader_path)
        raw = {
            "schema_kind": "eval_integrity_contract",
            "schema_version": 1,
            "contract_id": "test-contract",
            "campaign_id": "test-campaign",
            "run_id": "test-run",
            "model": {
                "model_id": "test-model",
                "config": {"temperature": 0.0},
            },
            "dataset": {
                "dataset_id": "test-dataset",
                "path": dataset_path.name,
                "sha256": dataset_digest,
            },
            "grader": {
                "grader_id": "test-grader",
                "path": grader_path.name,
                "sha256": grader_digest,
                "config": {},
            },
            "runner": {
                "argv": ["python", "run.py"],
                "cwd": ".",
                "outputs": ["output.json"],
            },
            "stability": {
                "expected_repeats": 3,
                "threshold": 0.8,
            },
            "caps": {
                "wall_timeout_sec": 60,
                "approval_ttl_sec": 3600,
            },
        }
        contract_path = workspace / "contract.json"
        contract_path.write_text(json.dumps(raw))
        return parse_eval_integrity_contract(raw, path=contract_path, workspace=workspace)

    def _make_graded_result(
        self, repeat_index: int, score: float, passed: bool
    ) -> dict:
        result = {
            "repeat_index": repeat_index,
            "run_result_digest": f"{repeat_index:02d}" + ("b" * 62),
            "score": score,
            "passed": passed,
            "grader_output": {"details": "evaluation complete"},
            "grader_digest": "c" * 64,
            "computation_trace": f"Evaluated sample {repeat_index}: score={score}",
        }
        return bind_artifact_digest(result)


class TestNRepeatStabilityVerdict(unittest.TestCase):
    """Test N-repeat stability verdict computation."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp()
        self.workspace = Path(self.tmpdir)
        self.dataset_path = self.workspace / "dataset.jsonl"
        self.grader_path = self.workspace / "grader.py"
        self.dataset_path.write_text('{"x": 1}\n')
        self.grader_path.write_text("pass")
        self.contract = self._make_contract(5, 0.8)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_all_pass_stable(self) -> None:
        graded = [self._make_graded(i, 1.0, True) for i in range(5)]
        report = compute_stability_report(contract=self.contract, graded_results=graded)
        self.assertEqual(report["verdict"], STABILITY_VERDICT_STABLE)
        self.assertTrue(report["is_stable"])
        self.assertEqual(report["pass_rate"], 1.0)

    def test_above_threshold_stable(self) -> None:
        graded = [self._make_graded(i, 1.0, True) for i in range(4)]
        graded.append(self._make_graded(4, 0.5, False))
        report = compute_stability_report(contract=self.contract, graded_results=graded)
        self.assertEqual(report["verdict"], STABILITY_VERDICT_STABLE)
        self.assertTrue(report["is_stable"])
        self.assertEqual(report["pass_rate"], 0.8)

    def test_below_threshold_unstable(self) -> None:
        graded = [self._make_graded(i, 1.0, True) for i in range(3)]
        graded.extend([self._make_graded(i, 0.3, False) for i in range(3, 5)])
        report = compute_stability_report(contract=self.contract, graded_results=graded)
        self.assertEqual(report["verdict"], STABILITY_VERDICT_UNSTABLE)
        self.assertFalse(report["is_stable"])
        self.assertEqual(report["pass_rate"], 0.6)

    def test_insufficient_repeats(self) -> None:
        graded = [self._make_graded(i, 1.0, True) for i in range(3)]
        report = compute_stability_report(contract=self.contract, graded_results=graded)
        self.assertEqual(report["verdict"], STABILITY_VERDICT_INSUFFICIENT)
        self.assertFalse(report["is_stable"])

    def test_score_statistics(self) -> None:
        scores = [0.9, 0.85, 0.95, 0.88, 0.92]
        graded = [self._make_graded(i, s, True) for i, s in enumerate(scores)]
        report = compute_stability_report(contract=self.contract, graded_results=graded)
        self.assertAlmostEqual(report["score_mean"], 0.9, places=2)
        self.assertGreater(report["score_stddev"], 0)
        self.assertGreater(report["score_variance"], 0)

    def test_empty_results_fails(self) -> None:
        with self.assertRaises(EvalIntegrityError):
            compute_stability_report(contract=self.contract, graded_results=[])

    def _make_contract(self, expected_repeats: int, threshold: float) -> EvalIntegrityContract:
        dataset_digest = sha256_file(self.dataset_path)
        grader_digest = sha256_file(self.grader_path)
        raw = {
            "schema_kind": "eval_integrity_contract",
            "schema_version": 1,
            "contract_id": "test-contract",
            "campaign_id": "test-campaign",
            "run_id": "test-run",
            "model": {"model_id": "test-model", "config": {}},
            "dataset": {
                "dataset_id": "test-dataset",
                "path": "dataset.jsonl",
                "sha256": dataset_digest,
            },
            "grader": {
                "grader_id": "test-grader",
                "path": "grader.py",
                "sha256": grader_digest,
                "config": {},
            },
            "runner": {"argv": ["python", "run.py"], "cwd": ".", "outputs": []},
            "stability": {"expected_repeats": expected_repeats, "threshold": threshold},
            "caps": {"wall_timeout_sec": 60, "approval_ttl_sec": 3600},
        }
        contract_path = self.workspace / "contract.json"
        contract_path.write_text(json.dumps(raw))
        return parse_eval_integrity_contract(raw, path=contract_path, workspace=self.workspace)

    def _make_graded(self, repeat_index: int, score: float, passed: bool) -> dict:
        result = {
            "repeat_index": repeat_index,
            "run_result_digest": f"{repeat_index:02d}" + ("d" * 62),
            "score": score,
            "passed": passed,
            "grader_output": {"score": score},
            "grader_digest": "e" * 64,
            "computation_trace": f"Graded repeat {repeat_index}: score={score}",
        }
        return bind_artifact_digest(result)


class TestAttestationOfflineVerification(unittest.TestCase):
    """Test offline attestation verification."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp()
        self.workspace = Path(self.tmpdir)
        self.dataset_path = self.workspace / "dataset.jsonl"
        self.grader_path = self.workspace / "grader.py"
        self.dataset_path.write_text('{"x": 1}\n')
        self.grader_path.write_text("pass")
        self.contract = self._make_contract()
        self.graded_results = [self._make_graded(i) for i in range(3)]
        self.stability_report = compute_stability_report(
            contract=self.contract, graded_results=self.graded_results
        )
        self.attestation = build_benchmark_attestation(
            contract=self.contract,
            stability_report=self.stability_report,
            graded_results=self.graded_results,
            predecessor_receipt_id="pred-abc",
        )

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_valid_attestation_verifies(self) -> None:
        result = verify_attestation_offline(self.attestation)
        self.assertTrue(result["ok"])
        self.assertTrue(result["artifact_digest_valid"])
        self.assertEqual(result["failures"], [])

    def test_contract_digest_mismatch_fails(self) -> None:
        result = verify_attestation_offline(
            self.attestation, expected_contract_digest="wrong" + "0" * 58
        )
        self.assertFalse(result["ok"])
        self.assertIn("contract_digest mismatch", result["failures"][0])

    def test_model_id_mismatch_fails(self) -> None:
        result = verify_attestation_offline(
            self.attestation, expected_model_id="wrong-model"
        )
        self.assertFalse(result["ok"])
        self.assertIn("model_id mismatch", result["failures"][0])

    def test_dataset_digest_mismatch_fails(self) -> None:
        result = verify_attestation_offline(
            self.attestation, expected_dataset_digest="f" * 64
        )
        self.assertFalse(result["ok"])
        self.assertIn("dataset_digest mismatch", result["failures"][0])

    def test_grader_digest_mismatch_fails(self) -> None:
        result = verify_attestation_offline(
            self.attestation, expected_grader_digest="f" * 64
        )
        self.assertFalse(result["ok"])
        self.assertIn("grader_digest mismatch", result["failures"][0])

    def test_tampered_attestation_fails_closed(self) -> None:
        tampered = dict(self.attestation)
        tampered["is_stable"] = not tampered["is_stable"]
        with self.assertRaises(Exception):
            verify_attestation_offline(tampered)

    def test_honesty_note_present(self) -> None:
        result = verify_attestation_offline(self.attestation)
        self.assertIn("honesty_note", result)
        self.assertIn("does NOT prove", result["honesty_note"])

    def _make_contract(self) -> EvalIntegrityContract:
        dataset_digest = sha256_file(self.dataset_path)
        grader_digest = sha256_file(self.grader_path)
        raw = {
            "schema_kind": "eval_integrity_contract",
            "schema_version": 1,
            "contract_id": "verify-test",
            "campaign_id": "verify-campaign",
            "run_id": "verify-run",
            "model": {"model_id": "verify-model", "config": {"temp": 0}},
            "dataset": {
                "dataset_id": "verify-dataset",
                "path": "dataset.jsonl",
                "sha256": dataset_digest,
            },
            "grader": {
                "grader_id": "verify-grader",
                "path": "grader.py",
                "sha256": grader_digest,
                "config": {},
            },
            "runner": {"argv": ["python", "test.py"], "cwd": ".", "outputs": []},
            "stability": {"expected_repeats": 3, "threshold": 0.8},
            "caps": {"wall_timeout_sec": 60, "approval_ttl_sec": 3600},
        }
        contract_path = self.workspace / "contract.json"
        contract_path.write_text(json.dumps(raw))
        return parse_eval_integrity_contract(raw, path=contract_path, workspace=self.workspace)

    def _make_graded(self, repeat_index: int) -> dict:
        result = {
            "repeat_index": repeat_index,
            "run_result_digest": f"{repeat_index:02d}" + ("g" * 62),
            "score": 0.95,
            "passed": True,
            "grader_output": {"accuracy": 0.95},
            "grader_digest": "h" * 64,
            "computation_trace": f"Computed score for repeat {repeat_index}",
        }
        return bind_artifact_digest(result)


class TestNoUnbackedPass(unittest.TestCase):
    """Test that a recorded pass requires traceable computation."""

    def test_pass_without_trace_fails(self) -> None:
        graded = {
            "repeat_index": 0,
            "run_result_digest": "a" * 64,
            "score": 1.0,
            "passed": True,
            "grader_output": {"ok": True},
            "grader_digest": "b" * 64,
            "computation_trace": "",
        }
        with self.assertRaises(EvalIntegrityError) as ctx:
            _assert_earned_pass(graded)
        self.assertIn("computation_trace", str(ctx.exception))

    def test_pass_without_grader_output_fails(self) -> None:
        graded = {
            "repeat_index": 0,
            "run_result_digest": "a" * 64,
            "score": 1.0,
            "passed": True,
            "grader_output": "not a dict",
            "grader_digest": "b" * 64,
            "computation_trace": "did work",
        }
        with self.assertRaises(EvalIntegrityError) as ctx:
            _assert_earned_pass(graded)
        self.assertIn("grader_output", str(ctx.exception))

    def test_pass_without_score_fails(self) -> None:
        graded = {
            "repeat_index": 0,
            "run_result_digest": "a" * 64,
            "passed": True,
            "grader_output": {"ok": True},
            "grader_digest": "b" * 64,
            "computation_trace": "did work",
        }
        with self.assertRaises(EvalIntegrityError) as ctx:
            _assert_earned_pass(graded)
        self.assertIn("score", str(ctx.exception))

    def test_pass_without_run_digest_fails(self) -> None:
        graded = {
            "repeat_index": 0,
            "run_result_digest": "",
            "score": 1.0,
            "passed": True,
            "grader_output": {"ok": True},
            "grader_digest": "b" * 64,
            "computation_trace": "did work",
        }
        with self.assertRaises(EvalIntegrityError) as ctx:
            _assert_earned_pass(graded)
        self.assertIn("run_result_digest", str(ctx.exception))

    def test_fail_without_trace_ok(self) -> None:
        graded = {
            "repeat_index": 0,
            "run_result_digest": "",
            "score": 0.0,
            "passed": False,
            "grader_output": {},
            "grader_digest": "b" * 64,
            "computation_trace": "",
        }
        _assert_earned_pass(graded)

    def test_valid_pass_accepted(self) -> None:
        graded = {
            "repeat_index": 0,
            "run_result_digest": "a" * 64,
            "score": 0.95,
            "passed": True,
            "grader_output": {"accuracy": 0.95, "correct": 19, "total": 20},
            "grader_digest": "b" * 64,
            "computation_trace": "Evaluated 20 samples: 19 correct, accuracy=0.95",
        }
        _assert_earned_pass(graded)


class TestWriteAndLoadArtifacts(unittest.TestCase):
    """Test write and load functions for eval integrity artifacts."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp()
        self.workspace = Path(self.tmpdir)
        self.campaign_id = "write-test"
        self.run_id = "write-run"
        
        self.dataset_path = self.workspace / "dataset.jsonl"
        self.grader_path = self.workspace / "grader.py"
        self.dataset_path.write_text('{"x": 1}\n')
        self.grader_path.write_text("pass")
        
        self.contract = self._make_contract()
        self.rsdir = self.workspace / ".runspecimen"
        self.rsdir.mkdir(parents=True)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_write_and_read_eval_run_result(self) -> None:
        result = build_eval_run_result(
            repeat_index=0,
            started_at="2024-01-01T00:00:00Z",
            elapsed_sec=1.0,
            exit_code=0,
            output_digests={"out.json": "a" * 64},
            stdout_tail="done",
            stderr_tail="",
            contract=self.contract,
        )
        path = write_eval_run_result(
            self.workspace, self.campaign_id, self.run_id, result
        )
        self.assertTrue(path.exists())
        loaded = json.loads(path.read_text())
        parse_eval_run_result(loaded)
        self.assertEqual(loaded["repeat_index"], 0)

    def test_write_graded_result_requires_earned_pass(self) -> None:
        graded = {
            "repeat_index": 0,
            "run_result_digest": "a" * 64,
            "score": 1.0,
            "passed": True,
            "grader_output": {"ok": True},
            "grader_digest": "b" * 64,
            "computation_trace": "",
        }
        with self.assertRaises(EvalIntegrityError):
            write_graded_result(
                self.workspace, self.campaign_id, self.run_id, graded
            )

    def test_write_and_load_attestation(self) -> None:
        graded_results = [self._make_graded(i) for i in range(3)]
        stability_report = compute_stability_report(
            contract=self.contract, graded_results=graded_results
        )
        attestation = build_benchmark_attestation(
            contract=self.contract,
            stability_report=stability_report,
            graded_results=graded_results,
            predecessor_receipt_id=None,
        )
        write_benchmark_attestation(
            self.workspace, self.campaign_id, self.run_id, attestation
        )
        loaded = load_benchmark_attestation(
            self.workspace, self.campaign_id, self.run_id
        )
        self.assertEqual(loaded["contract_id"], self.contract.contract_id)
        self.assertEqual(loaded["artifact_digest"], attestation["artifact_digest"])

    def _make_contract(self) -> EvalIntegrityContract:
        dataset_digest = sha256_file(self.dataset_path)
        grader_digest = sha256_file(self.grader_path)
        raw = {
            "schema_kind": "eval_integrity_contract",
            "schema_version": 1,
            "contract_id": "write-contract",
            "campaign_id": self.campaign_id,
            "run_id": self.run_id,
            "model": {"model_id": "write-model", "config": {}},
            "dataset": {
                "dataset_id": "write-dataset",
                "path": "dataset.jsonl",
                "sha256": dataset_digest,
            },
            "grader": {
                "grader_id": "write-grader",
                "path": "grader.py",
                "sha256": grader_digest,
                "config": {},
            },
            "runner": {"argv": ["python", "test.py"], "cwd": ".", "outputs": []},
            "stability": {"expected_repeats": 3, "threshold": 0.8},
            "caps": {"wall_timeout_sec": 60, "approval_ttl_sec": 3600},
        }
        contract_path = self.workspace / "contract.json"
        contract_path.write_text(json.dumps(raw))
        return parse_eval_integrity_contract(raw, path=contract_path, workspace=self.workspace)

    def _make_graded(self, repeat_index: int) -> dict:
        result = {
            "repeat_index": repeat_index,
            "run_result_digest": f"{repeat_index:02d}" + ("i" * 62),
            "score": 0.9,
            "passed": True,
            "grader_output": {"score": 0.9},
            "grader_digest": "j" * 64,
            "computation_trace": f"Graded sample {repeat_index}",
        }
        return bind_artifact_digest(result)


class TestEvalIntegrityContractParsing(unittest.TestCase):
    """Test contract parsing and validation."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp()
        self.workspace = Path(self.tmpdir)
        self.dataset_path = self.workspace / "dataset.jsonl"
        self.grader_path = self.workspace / "grader.py"
        self.dataset_path.write_text('{"x": 1}\n')
        self.grader_path.write_text("pass")
        self.dataset_digest = sha256_file(self.dataset_path)
        self.grader_digest = sha256_file(self.grader_path)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_valid_contract_loads(self) -> None:
        raw = self._make_raw_contract()
        contract_path = self.workspace / "contract.json"
        contract_path.write_text(json.dumps(raw))
        contract = load_eval_integrity_contract(contract_path, self.workspace)
        self.assertEqual(contract.contract_id, "test-contract")
        self.assertEqual(contract.model.model_id, "test-model")
        self.assertEqual(contract.dataset.dataset_digest, self.dataset_digest)
        self.assertEqual(contract.grader.grader_digest, self.grader_digest)

    def test_unknown_field_rejected(self) -> None:
        raw = self._make_raw_contract()
        raw["unknown_field"] = "bad"
        contract_path = self.workspace / "contract.json"
        contract_path.write_text(json.dumps(raw))
        with self.assertRaises(Exception) as ctx:
            load_eval_integrity_contract(contract_path, self.workspace)
        self.assertIn("unknown", str(ctx.exception).lower())

    def test_missing_grader_fails(self) -> None:
        raw = self._make_raw_contract()
        del raw["grader"]
        contract_path = self.workspace / "contract.json"
        contract_path.write_text(json.dumps(raw))
        with self.assertRaises(Exception):
            load_eval_integrity_contract(contract_path, self.workspace)

    def test_negative_expected_repeats_fails(self) -> None:
        raw = self._make_raw_contract()
        raw["stability"]["expected_repeats"] = 0
        contract_path = self.workspace / "contract.json"
        contract_path.write_text(json.dumps(raw))
        with self.assertRaises(Exception) as ctx:
            load_eval_integrity_contract(contract_path, self.workspace)
        self.assertIn("expected_repeats", str(ctx.exception))

    def test_threshold_out_of_range_fails(self) -> None:
        raw = self._make_raw_contract()
        raw["stability"]["threshold"] = 1.5
        contract_path = self.workspace / "contract.json"
        contract_path.write_text(json.dumps(raw))
        with self.assertRaises(Exception) as ctx:
            load_eval_integrity_contract(contract_path, self.workspace)
        self.assertIn("threshold", str(ctx.exception))

    def _make_raw_contract(self) -> dict:
        return {
            "schema_kind": "eval_integrity_contract",
            "schema_version": 1,
            "contract_id": "test-contract",
            "campaign_id": "test-campaign",
            "run_id": "test-run",
            "model": {
                "model_id": "test-model",
                "config": {"temperature": 0.0},
            },
            "dataset": {
                "dataset_id": "test-dataset",
                "path": "dataset.jsonl",
                "sha256": self.dataset_digest,
            },
            "grader": {
                "grader_id": "test-grader",
                "path": "grader.py",
                "sha256": self.grader_digest,
                "config": {},
            },
            "runner": {
                "argv": ["python", "run.py"],
                "cwd": ".",
                "outputs": ["output.json"],
            },
            "stability": {
                "expected_repeats": 3,
                "threshold": 0.8,
            },
            "caps": {
                "wall_timeout_sec": 60,
                "approval_ttl_sec": 3600,
            },
        }


class TestPredecessorAndSigning(unittest.TestCase):
    """Predecessor receipt chaining + HMAC-signed attestation."""

    def setUp(self) -> None:
        from tests.helpers import approve, base_contract, write_contract
        from runspecimen.certificate import load_certificate
        from runspecimen.postflight import postflight
        from runspecimen.preflight import preflight
        from runspecimen.run import run_contract

        self.tmpdir = tempfile.mkdtemp()
        self.workspace = Path(self.tmpdir)
        (self.workspace / "work").mkdir()
        (self.workspace / "outputs").mkdir()
        self.dataset_path = self.workspace / "dataset.jsonl"
        self.grader_path = self.workspace / "grader.py"
        self.dataset_path.write_text('{"x": 1}\n')
        self.grader_path.write_text("def grade():\n    return 1\n")
        self.contract = self._make_contract()
        self.pred_campaign = "camp"
        self.pred_run = "runner-001"
        out = "outputs/runner-001.json"
        (self.workspace / "work" / "job.py").write_text(
            "import json\nfrom pathlib import Path\n"
            f"Path({out!r}).write_text(json.dumps({{'status': 'ok'}}) + '\\n')\n",
            encoding="utf-8",
        )
        doc = base_contract(
            campaign_id=self.pred_campaign,
            run_id=self.pred_run,
            outputs={"required": [out]},
        )
        doc["postflight"]["json_equals"] = [
            {"path": out, "field": "status", "equals": "ok"}
        ]
        cpath = write_contract(self.workspace, "runner.json", doc)
        approve(self.workspace, cpath)
        preflight(contract_path=cpath, workspace=self.workspace)
        run_contract(contract_path=cpath, workspace=self.workspace)
        postflight(contract_path=cpath, workspace=self.workspace)
        cert = load_certificate(run_state_dir(self.workspace, self.pred_campaign, self.pred_run))
        assert cert is not None
        self.pred_cert_id = cert["certificate_id"]
        self.key = SigningKey.generate(key_id="eval-integrity-test")

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_load_predecessor_receipt(self) -> None:
        pred = load_predecessor_receipt(
            self.workspace, campaign_id=self.pred_campaign, run_id=self.pred_run
        )
        self.assertEqual(pred["certificate_id"], self.pred_cert_id)
        self.assertTrue(pred.get("verified"))

    def test_stub_predecessor_fails_closed(self) -> None:
        stub_campaign = "stub-camp"
        stub_run = "stub-run"
        state_dir = run_state_dir(self.workspace, stub_campaign, stub_run)
        state_dir.mkdir(parents=True)
        atomic_write_json(
            state_dir / "certificate.json",
            {
                "certificate_id": "cert-" + ("a" * 60),
                "campaign_id": stub_campaign,
                "run_id": stub_run,
                "contract_hash": "b" * 64,
                "schema_version": 2,
            },
        )
        with self.assertRaises(EvalIntegrityError) as ctx:
            load_predecessor_receipt(
                self.workspace, campaign_id=stub_campaign, run_id=stub_run
            )
        self.assertIn("verification", str(ctx.exception).lower())

    def test_missing_predecessor_fails(self) -> None:
        with self.assertRaises(EvalIntegrityError):
            load_predecessor_receipt(
                self.workspace, campaign_id="missing", run_id="missing"
            )

    def test_prepare_grader_step_ok(self) -> None:
        gate = prepare_grader_step(
            workspace=self.workspace,
            contract=self.contract,
            predecessor_campaign_id=self.pred_campaign,
            predecessor_run_id=self.pred_run,
        )
        self.assertTrue(gate["ok"])
        self.assertEqual(gate["predecessor_receipt_id"], self.pred_cert_id)

    def test_prepare_grader_step_blocks_prewritten_results(self) -> None:
        write_graded_result(
            self.workspace,
            self.contract.campaign_id,
            self.contract.run_id,
            {
                "repeat_index": 0,
                "run_result_digest": "c" * 64,
                "score": 1.0,
                "passed": True,
                "grader_output": {"ok": True},
                "grader_digest": self.contract.grader.grader_digest,
                "computation_trace": "earned",
            },
        )
        with self.assertRaises(EvalIntegrityError):
            prepare_grader_step(
                workspace=self.workspace,
                contract=self.contract,
                predecessor_campaign_id=self.pred_campaign,
                predecessor_run_id=self.pred_run,
            )

    def test_sign_and_verify_attestation(self) -> None:
        graded = [self._make_graded(i) for i in range(3)]
        report = compute_stability_report(
            contract=self.contract, graded_results=graded
        )
        attestation = build_benchmark_attestation(
            contract=self.contract,
            stability_report=report,
            graded_results=graded,
            predecessor_receipt_id=self.pred_cert_id,
        )
        signed = sign_benchmark_attestation(attestation, self.key)
        result = verify_signed_benchmark_attestation(signed, self.key)
        self.assertTrue(result["ok"])
        self.assertTrue(result["mac_valid"])
        self.assertEqual(result["key_id"], self.key.key_id)

    def test_signed_attestation_tamper_fails(self) -> None:
        graded = [self._make_graded(i) for i in range(3)]
        report = compute_stability_report(
            contract=self.contract, graded_results=graded
        )
        attestation = build_benchmark_attestation(
            contract=self.contract,
            stability_report=report,
            graded_results=graded,
            predecessor_receipt_id=self.pred_cert_id,
        )
        signed = sign_benchmark_attestation(attestation, self.key)
        signed["attestation"]["pass_rate"] = 0.0
        # digest no longer matches; parse fails closed
        with self.assertRaises(Exception):
            verify_signed_benchmark_attestation(signed, self.key)

    def test_wrong_key_fails_mac(self) -> None:
        graded = [self._make_graded(i) for i in range(3)]
        report = compute_stability_report(
            contract=self.contract, graded_results=graded
        )
        attestation = build_benchmark_attestation(
            contract=self.contract,
            stability_report=report,
            graded_results=graded,
            predecessor_receipt_id=self.pred_cert_id,
        )
        signed = sign_benchmark_attestation(attestation, self.key)
        other = SigningKey.generate(key_id="other-key")
        with self.assertRaises(EvalIntegrityError):
            verify_signed_benchmark_attestation(signed, other)

    def test_issue_signed_benchmark_attestation(self) -> None:
        graded = [self._make_graded(i) for i in range(3)]
        # write graded results as the grader step would
        for gr in graded:
            write_graded_result(
                self.workspace, self.contract.campaign_id, self.contract.run_id, gr
            )
        issued = issue_signed_benchmark_attestation(
            workspace=self.workspace,
            contract=self.contract,
            graded_results=graded,
            key=self.key,
            predecessor_campaign_id=self.pred_campaign,
            predecessor_run_id=self.pred_run,
        )
        self.assertEqual(issued["predecessor_receipt_id"], self.pred_cert_id)
        loaded = load_signed_benchmark_attestation(
            self.workspace, self.contract.campaign_id, self.contract.run_id
        )
        result = verify_signed_benchmark_attestation(loaded, self.key)
        self.assertTrue(result["ok"])
        path = write_signed_benchmark_attestation(
            self.workspace,
            self.contract.campaign_id,
            self.contract.run_id,
            issued["signed"],
        )
        self.assertTrue(path.exists())

    def _make_contract(self) -> EvalIntegrityContract:
        dataset_digest = sha256_file(self.dataset_path)
        grader_digest = sha256_file(self.grader_path)
        raw = {
            "schema_kind": "eval_integrity_contract",
            "schema_version": 1,
            "contract_id": "sign-contract",
            "campaign_id": "grader-campaign",
            "run_id": "grader-001",
            "model": {"model_id": "sign-model", "config": {"t": 0}},
            "dataset": {
                "dataset_id": "sign-dataset",
                "path": "dataset.jsonl",
                "sha256": dataset_digest,
            },
            "grader": {
                "grader_id": "sign-grader",
                "path": "grader.py",
                "sha256": grader_digest,
                "config": {},
            },
            "runner": {
                "argv": ["python", "run.py"],
                "cwd": ".",
                "outputs": ["out.json"],
            },
            "stability": {"expected_repeats": 3, "threshold": 0.8},
            "caps": {"wall_timeout_sec": 60, "approval_ttl_sec": 3600},
        }
        path = self.workspace / "integrity-contract.json"
        path.write_text(json.dumps(raw))
        return parse_eval_integrity_contract(
            raw, path=path, workspace=self.workspace
        )

    def _make_graded(self, repeat_index: int) -> dict:
        return bind_artifact_digest(
            {
                "repeat_index": repeat_index,
                "run_result_digest": f"{repeat_index:02d}" + ("d" * 62),
                "score": 1.0,
                "passed": True,
                "grader_output": {"score": 1.0},
                "grader_digest": self.contract.grader.grader_digest,
                "computation_trace": f"earned sample {repeat_index}",
            }
        )


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module
posix_only_module('process supervision / lifecycle')
