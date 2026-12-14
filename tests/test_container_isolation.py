"""Container / microVM isolation adapters record a local image digest.

These tests never pull images from a network. They plant fake docker/podman/
microvm launchers that return fixture digests, or skip when a real runtime is
absent and the case needs one.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import unittest
from pathlib import Path

from tests.helpers import (
    SRC,
    RunSpecimenTestCase,
    approve,
    assert_paths_same,
    base_contract,
    write_contract,
)

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.contract import IsolationSpec, load_contract
from runspecimen.errors import ContractError, PreflightError
from runspecimen.events import EventLog
from runspecimen.isolation import confinement_argv, effective_plan, host_capabilities
from runspecimen.isolation_image import image_attestation, image_records_match
from runspecimen.paths import run_state_dir
from runspecimen.preflight import preflight
from runspecimen.run import run_contract

_DIGEST = "sha256:" + ("a" * 64)
_DIGEST_B = "sha256:" + ("b" * 64)


def _plant_executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


class ContainerIsolationContractTests(unittest.TestCase):
    def test_docker_requires_image(self) -> None:
        doc = base_contract(isolation={"backend": "docker", "network": False})
        with self.assertRaises(ContractError) as ctx:
            # write via temp path through load_contract needs a file
            import tempfile

            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "c.json"
                path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
                # Also need workspace scaffolding for load? load_contract only reads JSON
                load_contract(path)
        self.assertIn("isolation.image", str(ctx.exception))

    def test_image_rejected_for_none(self) -> None:
        doc = base_contract(
            isolation={"backend": "none", "image": "example@sha256:" + ("c" * 64)}
        )
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
            with self.assertRaises(ContractError) as ctx:
                load_contract(path)
        self.assertIn("isolation.image", str(ctx.exception))

    def test_host_capabilities_lists_image_backends(self) -> None:
        caps = host_capabilities()
        self.assertIn("docker", caps["backends"])
        self.assertIn("podman", caps["backends"])
        self.assertIn("microvm", caps["backends"])
        self.assertTrue(caps["backends"]["docker"]["image_digest"])


class FakeDockerIsolationTests(RunSpecimenTestCase):
    def _plant_docker(self, *, digest: str = _DIGEST, also_run: bool = True) -> Path:
        bin_dir = self.ws.parent / f"docker-bin-{self.ws.name}"
        bin_dir.mkdir(exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(bin_dir, ignore_errors=True))
        digest_file = bin_dir / "digest.txt"
        digest_file.write_text(digest + "\n", encoding="utf-8")
        self._docker_digest_file = digest_file
        lines = [
            "#!/bin/sh",
            f'DIGEST_FILE="{digest_file}"',
            'if [ "$1" = "image" ] && [ "$2" = "inspect" ]; then',
            '  DIGEST=$(tr -d "\\n" < "$DIGEST_FILE")',
            '  printf \'{"Id":"%s","RepoDigests":["example/app@%s"]}\\n\' "$DIGEST" "$DIGEST"',
            "  exit 0",
            "fi",
        ]
        if also_run:
            lines.extend(
                [
                    'if [ "$1" = "run" ]; then',
                    "  shift",
                    '  while [ "$#" -gt 0 ]; do',
                    '    case "$1" in',
                    '      --rm) shift ;;',
                    '      --pull) shift; shift ;;',
                    '      --cidfile)',
                    '        echo "fake-cid-$$" > "$2"',
                    "        shift; shift ;;",
                    '      --network) shift; shift ;;',
                    '      --mount|--workdir) shift; shift ;;',
                    "      *)",
                    "        shift",
                    '        exec "$@"',
                    "        ;;",
                    "    esac",
                    "  done",
                    "  exit 1",
                    "fi",
                    'if [ "$1" = "rm" ]; then exit 0; fi',
                    'if [ "$1" = "inspect" ]; then echo "Error: No such object" >&2; exit 1; fi',
                ]
            )
        lines.extend(['echo "unexpected docker argv: $*" >&2', "exit 2", ""])
        tool = _plant_executable(bin_dir / "docker", "\n".join(lines))
        previous = os.environ.get("PATH", "")
        os.environ["PATH"] = str(bin_dir) + os.pathsep + previous
        self.addCleanup(lambda: os.environ.__setitem__("PATH", previous))
        return tool

    def test_attestation_records_digest_without_pull(self) -> None:
        self._plant_docker()
        record = image_attestation(
            IsolationSpec(backend="docker", network=False, image="example/app:tag")
        )
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record["image_digest"], _DIGEST)
        self.assertEqual(record["kind"], "oci")
        self.assertEqual(record["pinned_ref"], f"example/app@{_DIGEST}")
        self.assertIn("no registry pull", record["claim"].lower() + record["residual"].lower())

    def test_confinement_argv_pins_digest(self) -> None:
        tool = self._plant_docker()
        plan = effective_plan(
            IsolationSpec(backend="docker", network=False, image="example/app:tag")
        )
        record = image_attestation(
            IsolationSpec(backend="docker", network=False, image="example/app:tag")
        )
        cidfile = self.ws / "oci.cid"
        argv = confinement_argv(
            plan,
            [sys.executable, "-c", "print('hi')"],
            workspace=self.ws,
            cwd=self.ws,
            profile_path=self.ws / "isolation.sb",
            image_record=record,
            cidfile=cidfile,
        )
        self.assertEqual(argv[0], str(Path(tool).resolve()))
        self.assertEqual(argv[1], "run")
        self.assertIn("--network", argv)
        self.assertIn("none", argv)
        self.assertIn(f"example/app@{_DIGEST}", argv)
        self.assertIn("--pull", argv)
        pull_idx = argv.index("--pull")
        self.assertEqual(argv[pull_idx + 1], "never")
        self.assertIn("--cidfile", argv)
        assert_paths_same(self, argv[argv.index("--cidfile") + 1], cidfile)

    def test_missing_local_image_fails_closed(self) -> None:
        bin_dir = self.ws.parent / f"docker-miss-{self.ws.name}"
        bin_dir.mkdir(exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(bin_dir, ignore_errors=True))
        _plant_executable(
            bin_dir / "docker",
            "#!/bin/sh\necho 'Error: No such image' >&2\nexit 1\n",
        )
        previous = os.environ.get("PATH", "")
        os.environ["PATH"] = str(bin_dir) + os.pathsep + previous
        self.addCleanup(lambda: os.environ.__setitem__("PATH", previous))
        with self.assertRaises(PreflightError) as ctx:
            image_attestation(
                IsolationSpec(backend="docker", network=False, image="missing:latest")
            )
        self.assertIn("not available locally", str(ctx.exception))
        self.assertIn("no registry pull", str(ctx.exception).lower())

    def test_run_records_isolation_image_event(self) -> None:
        self._plant_docker()
        (self.ws / "work" / "job.py").write_text(
            "import json\nfrom pathlib import Path\n"
            "Path('outputs/out.json').write_text(json.dumps({'status':'ok'})+'\\n')\n",
            encoding="utf-8",
        )
        path = write_contract(
            self.ws,
            "c.json",
            base_contract(
                isolation={
                    "backend": "docker",
                    "network": False,
                    "image": "example/app:tag",
                }
            ),
        )
        approve(self.ws, path)
        run_contract(contract_path=path, workspace=self.ws)
        state_dir = run_state_dir(self.ws, "camp", "run-a")
        events = list(EventLog.for_state_dir(state_dir).iter_types("isolation_image"))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].body.get("image_digest"), _DIGEST)
        approval = json.loads((state_dir / "approval.json").read_text(encoding="utf-8"))
        self.assertEqual(approval["isolation_image"]["image_digest"], _DIGEST)
        # Core receipt schema unchanged: certificate has isolation, not a new top-level key.
        # Certificate is only written after postflight; ensure approval stayed scoped.
        self.assertIn("isolation", approval)
        self.assertIn("isolation_image", approval)

    def test_digest_change_after_approval_fails_closed(self) -> None:
        tool = self._plant_docker(digest=_DIGEST)
        (self.ws / "work" / "job.py").write_text(
            "import json\nfrom pathlib import Path\n"
            "Path('outputs/out.json').write_text(json.dumps({'status':'ok'})+'\\n')\n",
            encoding="utf-8",
        )
        path = write_contract(
            self.ws,
            "c.json",
            base_contract(
                isolation={
                    "backend": "docker",
                    "network": False,
                    "image": "example/app:tag",
                }
            ),
        )
        approve(self.ws, path)
        self._docker_digest_file.write_text(_DIGEST_B + "\n", encoding="utf-8")
        with self.assertRaises(PreflightError) as ctx:
            preflight(contract_path=path, workspace=self.ws)
        self.assertIn("digest", str(ctx.exception).lower())


class FakeMicrovmIsolationTests(RunSpecimenTestCase):
    def _plant_launcher(self) -> tuple[Path, Path]:
        bin_dir = self.ws.parent / f"microvm-bin-{self.ws.name}"
        bin_dir.mkdir(exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(bin_dir, ignore_errors=True))
        image = self.ws.parent / f"microvm-image-{self.ws.name}.img"
        image.write_bytes(b"fixture-rootfs-v1\n")
        self.addCleanup(image.unlink, missing_ok=True)
        launcher = _plant_executable(
            bin_dir / "runspecimen-microvm",
            "\n".join(
                [
                    "#!/bin/sh",
                    'while [ "$#" -gt 0 ]; do',
                    '  case "$1" in',
                    "    --image|--digest|--workdir|--network) shift; shift ;;",
                    '    --) shift; exec "$@" ;;',
                    "    *) shift ;;",
                    "  esac",
                    "done",
                    "exit 1",
                    "",
                ]
            ),
        )
        previous = os.environ.get("PATH", "")
        os.environ["PATH"] = str(bin_dir) + os.pathsep + previous
        self.addCleanup(lambda: os.environ.__setitem__("PATH", previous))
        return launcher, image

    def test_microvm_hashes_local_file(self) -> None:
        _launcher, image = self._plant_launcher()
        from runspecimen.hashutil import sha256_file

        record = image_attestation(
            IsolationSpec(backend="microvm", network=False, image=str(image))
        )
        assert record is not None
        self.assertEqual(record["kind"], "microvm_image")
        self.assertEqual(record["image_digest"], "sha256:" + sha256_file(image))
        plan = effective_plan(
            IsolationSpec(backend="microvm", network=False, image=str(image))
        )
        argv = confinement_argv(
            plan,
            [sys.executable, "-c", "print('ok')"],
            workspace=self.ws,
            cwd=self.ws,
            profile_path=self.ws / "isolation.sb",
            image_record=record,
        )
        self.assertEqual(argv[1], "--image")
        self.assertEqual(argv[3], "--digest")
        self.assertEqual(argv[4], record["image_digest"])

    def test_microvm_missing_launcher_fails_closed(self) -> None:
        image = self.ws.parent / f"microvm-nol-{self.ws.name}.img"
        image.write_bytes(b"x\n")
        self.addCleanup(image.unlink, missing_ok=True)
        empty = self.ws.parent / f"empty-path-{self.ws.name}"
        empty.mkdir(exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(empty, ignore_errors=True))
        previous = os.environ.get("PATH", "")
        os.environ["PATH"] = str(empty)
        os.environ.pop("RS_MICROVM_LAUNCHER", None)
        self.addCleanup(lambda: os.environ.__setitem__("PATH", previous))
        with self.assertRaises(PreflightError) as ctx:
            image_attestation(
                IsolationSpec(backend="microvm", network=False, image=str(image))
            )
        self.assertIn("launcher", str(ctx.exception).lower())


class RealRuntimeSkipTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("docker"), "docker is not installed")
    def test_real_docker_inspect_skips_when_image_absent(self) -> None:
        # Do not pull. A clearly nonexistent local name must fail closed.
        with self.assertRaises(PreflightError) as ctx:
            image_attestation(
                IsolationSpec(
                    backend="docker",
                    network=False,
                    image="runspecimen-ci-missing-image:never-pull",
                )
            )
        self.assertIn("not available locally", str(ctx.exception))


class ImageRecordMatchTests(unittest.TestCase):
    def test_records_match_on_identity_keys(self) -> None:
        a = {
            "kind": "oci",
            "backend": "docker",
            "image": "x",
            "image_digest": _DIGEST,
            "runtime": "docker",
            "pinned_ref": f"x@{_DIGEST}",
            "claim": "one",
            "residual": "two",
        }
        b = dict(a)
        b["claim"] = "changed claim text"
        self.assertTrue(image_records_match(a, b))
        b["image_digest"] = _DIGEST_B
        self.assertFalse(image_records_match(a, b))


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module
posix_only_module('container isolation backends')
