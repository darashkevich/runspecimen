"""Fail-closed regressions for Codex QA findings on the integration branch.

Each test proves a verification/enforcement path refuses success when it
cannot actually verify — never weakens, skips, or deletes coverage to pass.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import (
    SRC,
    RunSpecimenTestCase,
    assert_paths_same,
    base_contract,
    write_contract,
)

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.artifact import bind_artifact_digest
from runspecimen.atomic import atomic_write_json
from runspecimen.attest import (
    DSSEEnvelope,
    DSSE_PAYLOAD_TYPE,
    InTotoStatement,
    RUNSPECIMEN_PREDICATE_TYPE,
    build_unsigned_envelope,
    sign_envelope_hmac,
    verify_attestation,
)
from runspecimen.audit_pack import _OFFLINE_VERIFY_SCRIPT
from runspecimen.contract import IsolationSpec, TripwireSpec, load_contract
from runspecimen.errors import ContractError, PreflightError, RunError
from runspecimen.eval_integrity import (
    EvalIntegrityError,
    _assert_distinct_repeat_bindings,
)
from runspecimen.events import EventLog
from runspecimen.reproduce import ReproductionError, verify_reproduction_pack
from runspecimen.hybrid_pq import (
    HybridPQError,
    SUITE_CLASSICAL_HMAC_V1,
    SUITE_HYBRID_HMAC_MLDSA65_V1,
    SoftwareMockPQProvider,
    sign_hybrid_receipt,
    verify_hybrid_receipt,
)
from runspecimen.isolation import confinement_argv, effective_plan, stop_oci_container
from runspecimen.isolation_image import image_attestation
from runspecimen.paths import ensure_dir, run_state_dir
from runspecimen.schema import certificate_id_material
from runspecimen.signing import SigningKey, save_signing_key
from runspecimen.state import load_state
from runspecimen.tripwire import (
    TripwireSession,
    assert_tripwire_feasible,
    build_attestation,
)
from runspecimen.tripwire_proxy import LedgerIntegrityError, OutboundLedger, TripwireProxy


_DIGEST = "sha256:" + ("a" * 64)


def _plant_executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


class TestAttestSignatureFailClosed(unittest.TestCase):
    def test_requested_verify_without_signature_returns_ok_false(self) -> None:
        statement = InTotoStatement(
            subjects=[{"name": "t", "digest": {"sha256": "abc"}}],
            predicate_type=RUNSPECIMEN_PREDICATE_TYPE,
            predicate={"certificate_id": "c", "campaign_id": "camp", "run_id": "run"},
        )
        envelope = build_unsigned_envelope(statement)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "att.json"
            atomic_write_json(path, envelope.to_dict())
            result = verify_attestation(path, key_id="k1")
            self.assertFalse(result["ok"])
            self.assertFalse(result["signature_verified"])

    def test_bad_hmac_signature_returns_ok_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            key = SigningKey.generate(key_id="attest-k")
            save_signing_key(ws, key)
            statement = InTotoStatement(
                subjects=[{"name": "t", "digest": {"sha256": "abc"}}],
                predicate_type=RUNSPECIMEN_PREDICATE_TYPE,
                predicate={"certificate_id": "c", "campaign_id": "camp", "run_id": "run"},
            )
            signed = sign_envelope_hmac(build_unsigned_envelope(statement), ws, "attest-k")
            bad = dict(signed.to_dict())
            bad["signatures"] = [
                {
                    "keyid": "hmac:attest-k",
                    "sig": base64.b64encode(b"\x00" * 32).decode("ascii"),
                }
            ]
            path = ws / "att.json"
            atomic_write_json(path, bad)
            result = verify_attestation(path, workspace=ws, key_id="attest-k")
            self.assertFalse(result["ok"])
            self.assertFalse(result["signature_verified"])

    def test_dsse_sig_is_standard_base64(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            key = SigningKey.generate(key_id="b64-k")
            save_signing_key(ws, key)
            envelope = DSSEEnvelope(
                payload_type=DSSE_PAYLOAD_TYPE,
                payload=b'{"test":true}',
                signatures=[],
            )
            signed = sign_envelope_hmac(envelope, ws, "b64-k")
            sig = signed.signatures[0]["sig"]
            # Hex would be [0-9a-f]+; Base64 of HMAC-SHA256 is 44 chars with padding.
            raw = base64.b64decode(sig, validate=True)
            self.assertEqual(len(raw), 32)
            with self.assertRaises(ValueError):
                bytes.fromhex(sig)


class TestOciPullNeverAndCidfile(RunSpecimenTestCase):
    def test_confinement_requires_cidfile_and_pull_never(self) -> None:
        bin_dir = self.ws.parent / f"qa-docker-{self.ws.name}"
        bin_dir.mkdir(exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(bin_dir, ignore_errors=True))
        _plant_executable(
            bin_dir / "docker",
            "#!/bin/sh\n"
            'if [ "$1" = "image" ]; then '
            f'printf \'{{"Id":"{_DIGEST}","RepoDigests":["x@{_DIGEST}"]}}\\n\'; exit 0; fi\n'
            "exit 2\n",
        )
        previous = os.environ.get("PATH", "")
        os.environ["PATH"] = str(bin_dir) + os.pathsep + previous
        self.addCleanup(lambda: os.environ.__setitem__("PATH", previous))
        plan = effective_plan(
            IsolationSpec(backend="docker", network=False, image="example/app:tag")
        )
        record = image_attestation(
            IsolationSpec(backend="docker", network=False, image="example/app:tag")
        )
        with self.assertRaises(PreflightError):
            confinement_argv(
                plan,
                [sys.executable, "-c", "pass"],
                workspace=self.ws,
                cwd=self.ws,
                profile_path=self.ws / "isolation.sb",
                image_record=record,
                cidfile=None,
            )
        cidfile = self.ws / "oci.cid"
        argv = confinement_argv(
            plan,
            [sys.executable, "-c", "pass"],
            workspace=self.ws,
            cwd=self.ws,
            profile_path=self.ws / "isolation.sb",
            image_record=record,
            cidfile=cidfile,
        )
        self.assertIn("--pull", argv)
        self.assertEqual(argv[argv.index("--pull") + 1], "never")
        self.assertIn("--cidfile", argv)
        assert_paths_same(self, argv[argv.index("--cidfile") + 1], cidfile)

    def test_stop_oci_unconfirmed_without_cidfile(self) -> None:
        plan = {"backend": "docker", "tool": "/bin/false"}
        ok, detail = stop_oci_container(plan, self.ws / "missing.cid")
        self.assertFalse(ok)
        self.assertIn("missing", detail.lower())

    def test_stop_oci_daemon_unreachable_is_unconfirmed(self) -> None:
        """P1: non-zero inspect from a dead daemon must not report removed."""
        bin_dir = self.ws.parent / f"docker-daemon-down-{self.ws.name}"
        bin_dir.mkdir(exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(bin_dir, ignore_errors=True))
        tool = _plant_executable(
            bin_dir / "docker",
            "\n".join(
                [
                    "#!/bin/sh",
                    'if [ "$1" = "rm" ]; then',
                    '  echo "Cannot connect to the Docker daemon" >&2',
                    "  exit 1",
                    "fi",
                    'if [ "$1" = "inspect" ]; then',
                    '  echo "Cannot connect to the Docker daemon at '
                    'unix:///var/run/docker.sock. Is the docker daemon running?" >&2',
                    "  exit 1",
                    "fi",
                    "exit 2",
                    "",
                ]
            ),
        )
        cidfile = self.ws / "oci.cid"
        cidfile.write_text("deadbeefcafebabe\n", encoding="utf-8")
        ok, detail = stop_oci_container(
            {"backend": "docker", "tool": str(tool)}, cidfile
        )
        self.assertFalse(ok, detail)
        self.assertIn("unconfirmed", detail.lower())
        self.assertNotIn("removed", detail.lower())

    def test_stop_oci_confirms_only_on_explicit_absence(self) -> None:
        """P1: explicit No such container/object is the only confirm signal."""
        bin_dir = self.ws.parent / f"docker-absent-{self.ws.name}"
        bin_dir.mkdir(exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(bin_dir, ignore_errors=True))
        tool = _plant_executable(
            bin_dir / "docker",
            "\n".join(
                [
                    "#!/bin/sh",
                    'if [ "$1" = "rm" ]; then exit 0; fi',
                    'if [ "$1" = "inspect" ]; then',
                    '  echo "Error: No such container: deadbeefcafebabe" >&2',
                    "  exit 1",
                    "fi",
                    "exit 2",
                    "",
                ]
            ),
        )
        cidfile = self.ws / "oci.cid"
        cidfile.write_text("deadbeefcafebabe\n", encoding="utf-8")
        ok, detail = stop_oci_container(
            {"backend": "docker", "tool": str(tool)}, cidfile
        )
        self.assertTrue(ok, detail)
        self.assertIn("removed", detail.lower())


class TestRetainCleanupOciConfirm(unittest.TestCase):
    def test_retain_cleanup_oci_daemon_unreachable_stays_unconfirmed(self) -> None:
        """P1: deferred cleanup must not set cleanup_confirmed while OCI persists."""
        from runspecimen import run as run_mod

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            mode_file = bin_dir / "mode.txt"
            mode_file.write_text("daemon_down\n", encoding="utf-8")
            tool = _plant_executable(
                bin_dir / "docker",
                "\n".join(
                    [
                        "#!/bin/sh",
                        f'MODE_FILE="{mode_file}"',
                        'MODE=$(tr -d "\\n" < "$MODE_FILE")',
                        'if [ "$1" = "rm" ]; then',
                        '  if [ "$MODE" = "absent" ]; then exit 0; fi',
                        '  echo "Cannot connect to the Docker daemon" >&2',
                        "  exit 1",
                        "fi",
                        'if [ "$1" = "inspect" ]; then',
                        '  if [ "$MODE" = "absent" ]; then',
                        '    echo "Error: No such object: cid123" >&2',
                        "    exit 1",
                        "  fi",
                        '  echo "Cannot connect to the Docker daemon" >&2',
                        "  exit 1",
                        "fi",
                        "exit 2",
                        "",
                    ]
                ),
            )
            state_dir = root / "state"
            ensure_dir(state_dir)
            cidfile = root / "oci.cid"
            cidfile.write_text("cid123abcdef\n", encoding="utf-8")
            isolation = {"backend": "docker", "tool": str(tool)}

            class _Proc:
                pid = 4242
                returncode = -9

            exc = run_mod._CleanupUnconfirmed(
                _Proc(),  # type: ignore[arg-type]
                "oci container cleanup unconfirmed: daemon down",
                isolation=isolation,
                oci_cidfile=cidfile,
            )
            errors: list[BaseException] = []

            def _run_retain() -> None:
                try:
                    with mock.patch.object(run_mod, "_stop_process"):
                        run_mod._retain_cleanup(exc, state_dir)
                except BaseException as raised:  # noqa: BLE001 — capture for assertion
                    errors.append(raised)

            thread = threading.Thread(target=_run_retain, name="retain-oci", daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 5.0
                state: dict = {}
                while time.monotonic() < deadline:
                    state = load_state(state_dir)
                    if state.get("phase") == "cleanup_pending":
                        break
                    time.sleep(0.02)
                self.assertEqual(state.get("phase"), "cleanup_pending", state)
                self.assertFalse(state.get("cleanup_confirmed", True), state)
                self.assertIn("oci", str(state.get("cleanup_scope") or ""))
                # Remain unconfirmed across several retain retries.
                time.sleep(max(0.35, run_mod.RETAIN_RETRY_INTERVAL_SEC * 3))
                state = load_state(state_dir)
                self.assertEqual(state.get("phase"), "cleanup_pending", state)
                self.assertFalse(state.get("cleanup_confirmed", True), state)
                self.assertTrue(thread.is_alive(), "retain loop should still be retrying")

                mode_file.write_text("absent\n", encoding="utf-8")
                confirm_deadline = time.monotonic() + 5.0
                while time.monotonic() < confirm_deadline:
                    state = load_state(state_dir)
                    if state.get("cleanup_confirmed") is True:
                        break
                    time.sleep(0.02)
                self.assertTrue(state.get("cleanup_confirmed"), state)
                self.assertEqual(
                    state.get("cleanup_scope"), "process_group+oci_container", state
                )
            finally:
                mode_file.write_text("absent\n", encoding="utf-8")
                thread.join(timeout=5.0)
            self.assertFalse(thread.is_alive())
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], RunError)
            self.assertIn("deferred cleanup is now confirmed", str(errors[0]).lower())


class TestTripwireLedgerFailClosed(unittest.TestCase):
    def test_missing_ledger_raises_integrity_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hosts.jsonl"
            ledger = OutboundLedger(path)
            path.unlink()
            with self.assertRaises(LedgerIntegrityError) as ctx:
                ledger.read_hosts()
            self.assertIn("missing", str(ctx.exception).lower())

    def test_malformed_ledger_raises_integrity_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hosts.jsonl"
            ledger = OutboundLedger(path)
            path.write_text(
                '{"host":"ok.example","port":443,"method":"CONNECT"}\n'
                "not-json\n",
                encoding="utf-8",
            )
            with self.assertRaises(LedgerIntegrityError) as ctx:
                ledger.unique_hosts()
            self.assertIn("malformed", str(ctx.exception).lower())

    def test_finalize_missing_ledger_is_not_clean(self) -> None:
        """P2: deleted ledger must yield clean=False via real finalize path."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            state_dir = Path(tmp) / "state"
            ensure_dir(state_dir)
            path = write_contract(
                ws,
                "c.json",
                base_contract(
                    isolation={"backend": "bwrap", "network": True},
                    tripwire={
                        "enabled": True,
                        "allowed_hosts": ["pypi.org"],
                        "bait": ["env"],
                    },
                ),
            )
            from runspecimen.contract import load_contract

            contract = load_contract(path)
            session = TripwireSession(
                contract=contract,
                workspace=ws,
                state_dir=state_dir,
                isolation_plan={"backend": "bwrap", "network": "allowed"},
            )
            # Wire proxy ledger without plant_bait side effects.
            session.bait = []
            ledger_path = state_dir / "tripwire_hosts.jsonl"
            proxy = TripwireProxy(ledger_path, forward=False)
            session.proxy = proxy
            ledger_path.unlink()
            log = EventLog.for_state_dir(state_dir)
            attestation = session.finalize(
                log=log, stdout=b"", stderr=b"", output_paths=[]
            )
            self.assertFalse(attestation.get("clean"), attestation)
            self.assertFalse(attestation.get("hosts_within_allowlist"), attestation)
            self.assertIn("ledger_error", attestation)
            self.assertIn("missing", str(attestation["ledger_error"]).lower())

    def test_finalize_malformed_ledger_is_not_clean(self) -> None:
        """P2: malformed ledger line must yield clean=False via finalize."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            state_dir = Path(tmp) / "state"
            ensure_dir(state_dir)
            path = write_contract(
                ws,
                "c.json",
                base_contract(
                    isolation={"backend": "bwrap", "network": True},
                    tripwire={
                        "enabled": True,
                        "allowed_hosts": ["pypi.org"],
                        "bait": ["env"],
                    },
                ),
            )
            from runspecimen.contract import load_contract

            contract = load_contract(path)
            session = TripwireSession(
                contract=contract,
                workspace=ws,
                state_dir=state_dir,
                isolation_plan={"backend": "bwrap", "network": "allowed"},
            )
            session.bait = []
            ledger_path = state_dir / "tripwire_hosts.jsonl"
            proxy = TripwireProxy(ledger_path, forward=False)
            session.proxy = proxy
            ledger_path.write_text("{not valid json}\n", encoding="utf-8")
            log = EventLog.for_state_dir(state_dir)
            attestation = session.finalize(
                log=log, stdout=b"", stderr=b"", output_paths=[]
            )
            self.assertFalse(attestation.get("clean"), attestation)
            self.assertFalse(attestation.get("hosts_within_allowlist"), attestation)
            self.assertIn("malformed", str(attestation.get("ledger_error", "")).lower())

    def test_build_attestation_ledger_error_forces_unclean(self) -> None:
        report = {
            "contacted_hosts": [],
            "allowed_hosts": ["pypi.org"],
            "disallowed_hosts": [],
            "hosts_within_allowlist": False,
            "ledger_error": "tripwire ledger missing",
        }
        att = build_attestation(
            enabled=True,
            bait_planted=[{"kind": "env", "path": ".env"}],
            bait_read=False,
            bait_seen_leaving=False,
            bait_read_kinds=[],
            bait_seen_kinds=[],
            host_report=report,
            proxy_used=True,
            network="allowed",
        )
        self.assertFalse(att["clean"])
        self.assertEqual(att["ledger_error"], "tripwire ledger missing")


class TestTripwireBackendRefuse(unittest.TestCase):
    def test_docker_tripwire_refused_at_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = write_contract(
                Path(tmp),
                "c.json",
                base_contract(
                    isolation={
                        "backend": "docker",
                        "network": False,
                        "image": "example@sha256:" + ("a" * 64),
                    },
                    tripwire={"enabled": True, "allowed_hosts": []},
                ),
            )
            with self.assertRaises(ContractError) as ctx:
                load_contract(path)
            self.assertIn("sandbox-exec or bwrap", str(ctx.exception))

    def test_assert_tripwire_feasible_rejects_podman(self) -> None:
        class _Fake:
            isolation = IsolationSpec(backend="podman", network=False, image="x")
            tripwire = TripwireSpec(enabled=True, allowed_hosts=(), bait=("env",))
            execution_approval = None

        with self.assertRaises(PreflightError) as ctx:
            assert_tripwire_feasible(_Fake())  # type: ignore[arg-type]
        self.assertIn("podman", str(ctx.exception).lower())


class TestHybridFailClosed(unittest.TestCase):
    def _cert(self) -> dict:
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

    def test_unknown_mode_fails_closed(self) -> None:
        hmac_key = SigningKey.generate(key_id="m")
        receipt = sign_hybrid_receipt(
            certificate=self._cert(),
            suite_name=SUITE_CLASSICAL_HMAC_V1,
            mode="classical",
            classical_key=hmac_key,
        )
        with self.assertRaises(HybridPQError) as ctx:
            verify_hybrid_receipt(
                receipt=receipt,
                mode="not-a-mode",  # type: ignore[arg-type]
                classical_hmac_key=hmac_key,
            )
        self.assertIn("unknown verify mode", str(ctx.exception).lower())

    def test_embedded_ed25519_is_consistency_only_not_ok(self) -> None:
        # Skip if PyNaCl unavailable.
        try:
            from runspecimen.pubkey import require_ed25519

            require_ed25519()
        except Exception:
            self.skipTest("PyNaCl not available")
        from runspecimen.hybrid_pq import SUITE_CLASSICAL_ED25519_V1
        from runspecimen.pubkey import Ed25519KeyPair

        pair = Ed25519KeyPair.generate(key_id="ed-qa")
        receipt = sign_hybrid_receipt(
            certificate=self._cert(),
            suite_name=SUITE_CLASSICAL_ED25519_V1,
            mode="classical",
            classical_ed25519_pair=pair,
        )
        result = verify_hybrid_receipt(
            receipt=receipt,
            mode="classical",
            classical_ed25519_public_key_hex=None,
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "consistency_only")
        self.assertFalse(result["classical_trusted"])

    def test_hybrid_suite_scheme_mismatch_fails(self) -> None:
        hmac_key = SigningKey.generate(key_id="hy")
        mock_pq = SoftwareMockPQProvider()
        pq_key = mock_pq.generate_keypair("pq")
        receipt = sign_hybrid_receipt(
            certificate=self._cert(),
            suite_name=SUITE_HYBRID_HMAC_MLDSA65_V1,
            mode="hybrid",
            classical_key=hmac_key,
            pq_key=pq_key,
            allow_software_mock=True,
            mock_provider=mock_pq,
        )
        receipt["classical_signature"]["scheme"] = "ed25519"
        receipt = bind_artifact_digest(receipt)
        with self.assertRaises(HybridPQError) as ctx:
            verify_hybrid_receipt(
                receipt=receipt,
                mode="hybrid",
                classical_hmac_key=hmac_key,
                pq_mock_key=pq_key,
                allow_software_mock=True,
                mock_provider=mock_pq,
            )
        self.assertIn("does not match suite", str(ctx.exception).lower())

    def test_classical_mode_refuses_hybrid_suite_receipt(self) -> None:
        """P3: classical-only verify of a PQ-including suite must refuse."""
        hmac_key = SigningKey.generate(key_id="hy")
        mock_pq = SoftwareMockPQProvider()
        pq_key = mock_pq.generate_keypair("pq")
        receipt = sign_hybrid_receipt(
            certificate=self._cert(),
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
                allow_software_mock=True,
                mock_provider=mock_pq,
            )
        self.assertIn("classical-only verify", str(ctx.exception).lower())
        self.assertIn("refused", str(ctx.exception).lower())


class TestEvalDistinctRepeats(unittest.TestCase):
    def test_duplicate_run_result_digest_refused(self) -> None:
        graded = [
            {
                "repeat_index": i,
                "run_result_digest": "a" * 64,
                "score": 1.0,
                "passed": True,
                "grader_output": {"ok": True},
                "grader_digest": "b" * 64,
                "computation_trace": f"earned {i}",
            }
            for i in range(3)
        ]
        with self.assertRaises(EvalIntegrityError) as ctx:
            _assert_distinct_repeat_bindings(graded, expected_repeats=3)
        self.assertIn("duplicate run_result_digest", str(ctx.exception))

    def test_duplicate_repeat_index_refused(self) -> None:
        graded = [
            {
                "repeat_index": 0,
                "run_result_digest": f"{i:02d}" + ("c" * 62),
                "score": 1.0,
                "passed": True,
                "grader_output": {"ok": True},
                "grader_digest": "b" * 64,
                "computation_trace": f"earned {i}",
            }
            for i in range(3)
        ]
        with self.assertRaises(EvalIntegrityError) as ctx:
            _assert_distinct_repeat_bindings(graded, expected_repeats=3)
        self.assertIn("duplicate repeat_index", str(ctx.exception))


class TestReproduceLiveProvenance(unittest.TestCase):
    def test_missing_contract_refuses_when_live_required(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            atomic_write_json(
                pack / "manifest.json",
                {
                    "kind": "reproduction_pack",
                    "campaign_id": "camp",
                    "run_id": "run-a",
                    "reproduction_artifact_digest": "a" * 64,
                },
            )
            with self.assertRaises(ReproductionError) as ctx:
                verify_reproduction_pack(pack_dir=pack, require_live_provenance=True)
            self.assertIn("require_live_provenance", str(ctx.exception))
            self.assertIn("refusing to weaken", str(ctx.exception).lower())


class TestAuditPackTripwireParity(unittest.TestCase):
    def test_offline_script_material_includes_tripwire(self) -> None:
        self.assertIn('"tripwire"', _OFFLINE_VERIFY_SCRIPT)
        # Execute the embedded helper against a tripwire cert and compare to schema.
        ns: dict = {}
        exec(
            compile(
                "\n".join(
                    line
                    for line in _OFFLINE_VERIFY_SCRIPT.splitlines()
                    if not line.startswith("#!")
                ).split("def main")[0],
                "<offline>",
                "exec",
            ),
            ns,
            ns,
        )
        cert = {
            "approval_expires_at_unix": 1,
            "campaign_id": "camp",
            "contract_hash": "a" * 64,
            "event_head": "b" * 64,
            "exit_code": 0,
            "issued_at": "t",
            "output_digests": {},
            "run_id": "run",
            "run_result": "completed",
            "runtime": {"runtime_id": "c" * 64},
            "source_hash": "d" * 64,
            "schema_version": 2,
            "tripwire": {"clean": True, "bait_planted": True},
        }
        offline = ns["_certificate_id_material"](cert)
        installed = certificate_id_material(cert)
        self.assertEqual(offline, installed)
        self.assertIn("tripwire", offline)
        # Tamper tripwire → digests diverge from a material without tripwire.
        without = {k: v for k, v in offline.items() if k != "tripwire"}
        self.assertNotEqual(offline, without)


class TestRemoteConfirmImageArm(unittest.TestCase):
    def test_pending_records_isolation_image(self) -> None:
        # Structural check: arm pending keys include isolation_image, and
        # settle rechecks image before consuming the challenge.
        from runspecimen import remote_confirm

        src = Path(remote_confirm.__file__).read_text(encoding="utf-8")
        self.assertIn('"isolation_image": isolation_image', src)
        self.assertIn("expected_isolation_image=", src)
        settle = src[src.find("def settle_remote_confirm") :]
        consume_idx = settle.find('pending["consumed"] = True')
        image_check_idx = settle.find("image_records_match(")
        self.assertGreater(image_check_idx, 0)
        self.assertLess(image_check_idx, consume_idx)
        self.assertIn(
            "isolation image digest changed since the challenge was armed",
            settle,
        )


class TestMcpPinBeforeHolder(unittest.TestCase):
    def test_pin_check_precedes_holder_execute(self) -> None:
        from runspecimen import run as run_mod

        src = Path(run_mod.__file__).read_text(encoding="utf-8")
        pin_idx = src.find("assert_contract_pins_unchanged(contract, workspace)")
        holder_idx = src.find("execute_held_execution(")
        self.assertGreater(pin_idx, 0)
        self.assertGreater(holder_idx, 0)
        self.assertLess(pin_idx, holder_idx)


class TestTripwireFinalizeFailClosed(unittest.TestCase):
    def test_run_py_does_not_swallow_finalize_on_success_path(self) -> None:
        from runspecimen import run as run_mod

        src = Path(run_mod.__file__).read_text(encoding="utf-8")
        # Success-path finalize must raise RunError rather than assign {}.
        self.assertIn(
            "tripwire finalize failed; refusing successful certificate path",
            src,
        )
        self.assertNotIn("tripwire_attestation = {}", src)


if __name__ == "__main__":
    unittest.main()
