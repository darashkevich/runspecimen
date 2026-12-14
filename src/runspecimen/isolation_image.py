"""Image digest attestation for container / microVM isolation backends.

This module records which OCI image or local microVM image file a run used.
Records go into the approval document and the hash-chained event log as a
clearly-scoped ``isolation_image`` object. They do not redesign the core
receipt / signing schema: ``certificate.json`` continues to carry the existing
``isolation`` plan fields only.

Honest boundary: recording a digest attests which image was selected and that
the run was approved/bounded/unmodified under RunSpecimen's ordinary controls.
It is not a claim of perfect isolation, of a verified build provenance chain,
or of an invented sandbox.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from runspecimen.contract import IsolationSpec
from runspecimen.errors import PreflightError
from runspecimen.hashutil import sha256_file

_IMAGE_BACKENDS = frozenset({"docker", "podman", "microvm"})
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_IMAGE_IDENTITY_KEYS = (
    "kind",
    "backend",
    "image",
    "image_digest",
    "runtime",
    "pinned_ref",
)


def requires_image(backend: str) -> bool:
    return backend in _IMAGE_BACKENDS


def image_attestation(spec: IsolationSpec) -> dict[str, Any] | None:
    """Resolve a local image digest for image-backed isolation backends.

    Returns None for ``none`` / ``sandbox-exec`` / ``bwrap``. Never pulls from
    a registry. A missing local image or runtime fails closed.
    """
    if not requires_image(spec.backend):
        return None
    if not isinstance(spec.image, str) or not spec.image.strip():
        raise PreflightError(
            f"isolation.image is required when backend is {spec.backend!r}"
        )
    image = spec.image.strip()
    if spec.backend in {"docker", "podman"}:
        return _oci_attestation(spec.backend, image)
    return _microvm_attestation(image)


def image_records_match(
    approved: dict[str, Any] | None, live: dict[str, Any] | None
) -> bool:
    """Compare the identity subset of isolation_image records."""
    if approved is None and live is None:
        return True
    if not isinstance(approved, dict) or not isinstance(live, dict):
        return False
    return {key: approved.get(key) for key in _IMAGE_IDENTITY_KEYS} == {
        key: live.get(key) for key in _IMAGE_IDENTITY_KEYS
    }


def assert_image_unchanged(
    approved: dict[str, Any] | None, live: dict[str, Any] | None
) -> None:
    if image_records_match(approved, live):
        return
    raise PreflightError(
        "isolation image digest does not match the approval "
        f"(approved {approved!r}, live {live!r})"
    )


def event_body(record: dict[str, Any]) -> dict[str, Any]:
    """Stable event-log body for an ``isolation_image`` event."""
    return {
        "kind": record.get("kind"),
        "backend": record.get("backend"),
        "image": record.get("image"),
        "image_digest": record.get("image_digest"),
        "runtime": record.get("runtime"),
        "runtime_path": record.get("runtime_path"),
        "pinned_ref": record.get("pinned_ref"),
        "claim": record.get("claim"),
        "residual": record.get("residual"),
    }


def _normalize_digest(value: str) -> str:
    text = value.strip().lower()
    if text.startswith("sha256:") and _DIGEST_RE.match(text):
        return text
    if re.fullmatch(r"[0-9a-f]{64}", text):
        return "sha256:" + text
    raise PreflightError(f"isolation image digest is not a sha256 digest: {value!r}")


def _oci_attestation(backend: str, image: str) -> dict[str, Any]:
    tool = shutil.which(backend)
    if tool is None:
        raise PreflightError(
            f"isolation backend {backend!r} was declared but is not available on this host"
        )
    payload = _oci_inspect(tool, image)
    digest = _digest_from_inspect(payload, image)
    pinned = _pinned_ref_from_inspect(payload, image, digest)
    return {
        "kind": "oci",
        "backend": backend,
        "image": image,
        "image_digest": digest,
        "runtime": backend,
        "runtime_path": str(Path(tool).resolve()),
        "pinned_ref": pinned,
        "claim": (
            f"{backend} run of a locally present image pinned by digest "
            "(no registry pull)"
        ),
        "residual": (
            "Not an OS sandbox and not a verified supply-chain attestation. "
            f"RunSpecimen records the local {backend} image digest and invokes "
            f"`{backend} run` without pulling. Container escape, a hostile "
            "image, a compromised runtime, and host mounts remain the "
            "operator's risk. Eval Integrity Mode can bind this digest in the "
            "event log; it does not invent stronger isolation than the runtime."
        ),
    }


def _oci_inspect(tool: str, image: str) -> dict[str, Any]:
    try:
        completed = subprocess.run(  # noqa: S603 — argv list; image is a contract string
            [tool, "image", "inspect", "--format", "{{json .}}", image],
            check=False,
            capture_output=True,
            timeout=60,
        )
    except OSError as exc:
        raise PreflightError(f"failed to inspect isolation image via {tool}: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise PreflightError(f"timed out inspecting isolation image via {tool}") from exc
    if completed.returncode != 0:
        err = (completed.stderr or b"").decode("utf-8", "replace").strip()
        raise PreflightError(
            "isolation image is not available locally "
            f"(no registry pull is attempted): {image!r}"
            + (f"; {err}" if err else "")
        )
    raw = (completed.stdout or b"").decode("utf-8", "replace").strip()
    if not raw:
        raise PreflightError(f"isolation image inspect returned empty output for {image!r}")
    # docker may emit a JSON array when multiple matches exist; take the first object.
    try:
        parsed: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PreflightError(
            f"isolation image inspect returned non-JSON for {image!r}"
        ) from exc
    if isinstance(parsed, list):
        if not parsed or not isinstance(parsed[0], dict):
            raise PreflightError(f"isolation image inspect returned no image for {image!r}")
        return parsed[0]
    if not isinstance(parsed, dict):
        raise PreflightError(f"isolation image inspect returned unexpected JSON for {image!r}")
    return parsed


def _digest_from_inspect(payload: dict[str, Any], image: str) -> str:
    repo = payload.get("RepoDigests")
    if isinstance(repo, list):
        for item in repo:
            if isinstance(item, str) and "@sha256:" in item:
                return _normalize_digest(item.rsplit("@", 1)[1])
    image_id = payload.get("Id")
    if isinstance(image_id, str) and image_id:
        return _normalize_digest(image_id)
    raise PreflightError(
        f"isolation image inspect did not yield a sha256 digest for {image!r}"
    )


def _pinned_ref_from_inspect(payload: dict[str, Any], image: str, digest: str) -> str:
    repo = payload.get("RepoDigests")
    if isinstance(repo, list):
        for item in repo:
            if isinstance(item, str) and item.endswith("@" + digest):
                return item
    if image.startswith("sha256:") or "@sha256:" in image:
        return image if "@" in image or image.startswith("sha256:") else digest
    # Local tag without a repo digest: pin by image id.
    return digest


def _microvm_attestation(image: str) -> dict[str, Any]:
    path = Path(image).expanduser()
    if not path.is_absolute():
        # Relative paths are resolved from the process cwd at attestation time.
        path = path.resolve()
    else:
        path = path.resolve()
    if not path.is_file():
        raise PreflightError(
            f"microvm isolation.image must be an existing local file: {image!r}"
        )
    digest = "sha256:" + sha256_file(path)
    launcher = _discover_microvm_launcher()
    if launcher is None:
        raise PreflightError(
            "isolation backend 'microvm' requires a launcher on PATH "
            "(runspecimen-microvm) or RS_MICROVM_LAUNCHER; raw hypervisors "
            "are not invoked directly"
        )
    resolved_launcher = str(Path(launcher).resolve())
    return {
        "kind": "microvm_image",
        "backend": "microvm",
        "image": str(path),
        "image_digest": digest,
        "runtime": "microvm-launcher",
        "runtime_path": resolved_launcher,
        "pinned_ref": str(path),
        "claim": (
            "microVM launcher invocation with a local image file pinned by "
            "sha256 digest"
        ),
        "residual": (
            "Not an OS sandbox and not a hardware TEE attestation. RunSpecimen "
            "hashes the local microVM image file and invokes an operator-supplied "
            "launcher (runspecimen-microvm or RS_MICROVM_LAUNCHER). It does not "
            "configure Firecracker/Cloud Hypervisor itself. Launcher compromise, "
            "image substitution before hashing, and host device access remain "
            "outside this record."
        ),
    }


def _discover_microvm_launcher() -> str | None:
    env = os.environ.get("RS_MICROVM_LAUNCHER")
    if isinstance(env, str) and env.strip():
        candidate = Path(env.strip()).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        return None
    return shutil.which("runspecimen-microvm")
