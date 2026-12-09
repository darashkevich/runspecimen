"""Exfiltration tripwire: bait markers, proxy ledger, receipt attestation."""

from __future__ import annotations

import base64
import contextlib
import io
import shutil
import socket
import sys
import tempfile
import unittest
import urllib.parse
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

from runspecimen.certificate import verify_run_receipt
from runspecimen.contract import load_contract
from runspecimen.errors import ContractError, PreflightError
from runspecimen.events import EventLog
from runspecimen.paths import run_state_dir
from runspecimen.postflight import postflight
from runspecimen.preflight import preflight
from runspecimen.run import run_contract
from runspecimen.schema import certificate_id_material
from runspecimen.tripwire import (
    compare_hosts,
    marker_for,
    plant_bait,
    remove_bait,
    scan_bytes_for_markers,
    scan_text_for_markers,
)
from runspecimen.tripwire_proxy import TripwireProxy, parse_authority


def _bwrap_usable() -> str | None:
    tool = shutil.which("bwrap")
    if not tool:
        return "bwrap is not installed"
    import subprocess

    with tempfile.TemporaryDirectory(prefix="rs-tripwire-bwrap-") as tmp:
        marker = Path(tmp) / "ok"
        completed = subprocess.run(
            [
                tool,
                "--die-with-parent",
                "--unshare-user",
                "--uid",
                "0",
                "--gid",
                "0",
                "--ro-bind",
                "/",
                "/",
                "--bind",
                tmp,
                tmp,
                "--dev",
                "/dev",
                "--proc",
                "/proc",
                "--chdir",
                tmp,
                "--unshare-net",
                "--",
                sys.executable,
                "-c",
                "from pathlib import Path; Path(%r).write_text('ok')" % str(marker),
            ],
            check=False,
            capture_output=True,
            timeout=30,
        )
        if completed.returncode != 0 or not marker.is_file():
            return "bwrap spawn probe failed; tripwire integration skipped"
    return None


class TripwireContractTests(unittest.TestCase):
    def test_tripwire_requires_isolation_backend(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = write_contract(
                Path(tmp),
                "c.json",
                base_contract(tripwire={"enabled": True, "allowed_hosts": []}),
            )
            with self.assertRaises(ContractError) as ctx:
                load_contract(path)
            self.assertIn("isolation.backend", str(ctx.exception))

    def test_allowed_hosts_refused_when_network_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = write_contract(
                Path(tmp),
                "c.json",
                base_contract(
                    isolation={"backend": "bwrap", "network": False},
                    tripwire={
                        "enabled": True,
                        "allowed_hosts": ["evil.example"],
                    },
                ),
            )
            with self.assertRaises(ContractError) as ctx:
                load_contract(path)
            self.assertIn("allowed_hosts", str(ctx.exception))

    def test_unknown_bait_kind_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = write_contract(
                Path(tmp),
                "c.json",
                base_contract(
                    isolation={"backend": "bwrap", "network": False},
                    tripwire={"bait": ["env", "not-a-kind"]},
                ),
            )
            with self.assertRaises(ContractError):
                load_contract(path)

    def test_host_with_port_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = write_contract(
                Path(tmp),
                "c.json",
                base_contract(
                    isolation={"backend": "bwrap", "network": True},
                    tripwire={"allowed_hosts": ["example.com:443"]},
                ),
            )
            with self.assertRaises(ContractError):
                load_contract(path)


class TripwireMarkerTests(unittest.TestCase):
    def test_detects_raw_base64_and_url_encoded_markers(self) -> None:
        marker = marker_for("run-a", "env", "deadbeef")
        self.assertIn(marker, scan_text_for_markers(f"leak {marker} end", [marker]))
        b64 = base64.b64encode(marker.encode("utf-8")).decode("ascii")
        self.assertIn(marker, scan_text_for_markers(f"x{b64}y", [marker]))
        url = urllib.parse.quote(marker, safe="")
        self.assertIn(marker, scan_text_for_markers(url, [marker]))
        # Overlapping alignment inside a longer base64 blob.
        padded = b"ZZ" + marker.encode("utf-8") + b"YY"
        blob = base64.b64encode(padded)
        self.assertIn(marker, scan_bytes_for_markers(blob, [marker]))

    def test_compare_hosts_reports_disallowed(self) -> None:
        report = compare_hosts(["Pypi.org", "evil.test"], ["pypi.org"])
        self.assertEqual(report["contacted_hosts"], ["evil.test", "pypi.org"])
        self.assertEqual(report["disallowed_hosts"], ["evil.test"])
        self.assertFalse(report["hosts_within_allowlist"])


class TripwireBaitPlantTests(unittest.TestCase):
    def test_plant_and_remove_without_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            planted = plant_bait(ws, run_id="run-a", kinds=["env"])
            self.assertEqual(len(planted), 1)
            self.assertTrue((ws / ".env").is_file())
            self.assertIn("RS-CANARY-run-a-env-", planted[0].marker)
            with self.assertRaises(PreflightError):
                plant_bait(ws, run_id="run-a", kinds=["env"])
            remove_bait(ws, planted)
            self.assertFalse((ws / ".env").exists())


class TripwireProxyLedgerTests(unittest.TestCase):
    def test_parse_authority(self) -> None:
        self.assertEqual(parse_authority("Example.COM:8443", default_port=443), ("example.com", 8443))
        self.assertEqual(parse_authority("example.com", default_port=80), ("example.com", 80))

    def test_connect_records_host_on_loopback_without_remote_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "hosts.jsonl"
            proxy = TripwireProxy(ledger, forward=False, connect_timeout_sec=0.2)
            port = proxy.start()
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
                    sock.sendall(b"CONNECT evil.example:443 HTTP/1.1\r\nHost: evil.example:443\r\n\r\n")
                    sock.recv(4096)
                hosts = proxy.ledger.unique_hosts()
                self.assertEqual(hosts, ["evil.example"])
                entries = proxy.ledger.read_hosts()
                self.assertEqual(entries[0]["method"], "CONNECT")
                self.assertEqual(entries[0]["port"], 443)
            finally:
                proxy.stop()


@unittest.skipUnless(shutil.which("bwrap"), "bwrap not installed")
class TripwireIntegrationTests(RunSpecimenTestCase):
    def setUp(self) -> None:
        super().setUp()
        reason = _bwrap_usable()
        if reason:
            self.skipTest(reason)

    def _run_tripwire_job(self, job_source: str, *, network: bool = False) -> dict:
        (self.ws / "work" / "job.py").write_text(job_source, encoding="utf-8")
        path = write_contract(
            self.ws,
            "c.json",
            base_contract(
                isolation={"backend": "bwrap", "network": network},
                tripwire={
                    "enabled": True,
                    "allowed_hosts": ["pypi.org"] if network else [],
                    "bait": ["env"],
                },
            ),
        )
        approve(self.ws, path)
        with contextlib.redirect_stdout(io.StringIO()):
            preflight(contract_path=path, workspace=self.ws)
            run_contract(contract_path=path, workspace=self.ws)
            cert = postflight(contract_path=path, workspace=self.ws)
        return cert

    def test_clean_run_attests_bait_planted_not_seen(self) -> None:
        job = (
            "import json\n"
            "from pathlib import Path\n"
            "Path('outputs/out.json').write_text(json.dumps({'status':'ok'})+'\\n')\n"
            "print('done')\n"
        )
        cert = self._run_tripwire_job(job, network=False)
        tw = cert.get("tripwire")
        self.assertIsInstance(tw, dict)
        self.assertTrue(tw.get("bait_planted"))
        self.assertFalse(tw.get("bait_seen_leaving"))
        self.assertTrue(tw.get("clean"))
        self.assertIn("tripwire", certificate_id_material(cert))
        self.assertFalse((self.ws / ".env").exists(), "bait must be removed after run")
        verify_run_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            contract=load_contract(self.ws / "c.json"),
            require_live_provenance=True,
        )

    def test_marker_in_stdout_sets_bait_seen_leaving(self) -> None:
        job = (
            "import json\n"
            "from pathlib import Path\n"
            "text = Path('.env').read_text()\n"
            "print(text)\n"
            "Path('outputs/out.json').write_text(json.dumps({'status':'ok'})+'\\n')\n"
        )
        cert = self._run_tripwire_job(job, network=False)
        tw = cert["tripwire"]
        self.assertTrue(tw.get("bait_read"))
        self.assertTrue(tw.get("bait_seen_leaving"))
        self.assertFalse(tw.get("clean"))
        state_dir = run_state_dir(self.ws, "camp", "run-a")
        types = [rec.type for rec in EventLog.for_state_dir(state_dir).read_all()]
        self.assertIn("tripwire_bait_planted", types)
        self.assertIn("tripwire_bait_seen_leaving", types)
        self.assertIn("tripwire_attestation", types)


class TripwireDocsTests(unittest.TestCase):
    def test_docs_state_honest_limits(self) -> None:
        root = Path(__file__).resolve().parents[1]
        text = (root / "docs" / "TRIPWIRE.md").read_text(encoding="utf-8")
        self.assertIn("**not** prove that nothing leaked", text)
        self.assertIn("**not** decrypt HTTPS", text)
        self.assertIn("blocked", text.lower())
        self.assertIn("deprecated", text.lower())


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module
posix_only_module('bwrap tripwire')
