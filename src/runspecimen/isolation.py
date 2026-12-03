"""Opt-in confinement backends.

``none`` is the default and does not wrap the approved argv. ``sandbox-exec``,
``bwrap``, ``docker``, ``podman``, and ``microvm`` are used only when the
contract names them and the required tool is available. A missing declared
tool or image fails closed. These integrations confine or relocate the
approved payload. They are not an OS sandbox product.

Container / microVM backends also resolve a local image digest into a
clearly-scoped ``isolation_image`` record (see ``isolation_image.py``) for the
event log. That record attests which image was selected; it does not redesign
the core receipt schema.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from runspecimen.contract import IsolationSpec
from runspecimen.errors import PreflightError
from runspecimen.hashutil import sha256_file
from runspecimen.isolation_image import image_attestation, requires_image

_PLAN_IDENTITY_KEYS = ("backend", "enforced", "network", "tool", "tool_sha256")
_OCI_BACKENDS = frozenset({"docker", "podman"})


def is_oci_backend(backend: str | None) -> bool:
    """True for docker/podman backends that need container-id cleanup."""
    return backend in _OCI_BACKENDS


def discover_tool(backend: str) -> str | None:
    """Locate a backend by name. This does not execute it."""
    if backend == "none":
        return None
    if backend == "sandbox-exec":
        return shutil.which("sandbox-exec")
    if backend == "bwrap":
        return shutil.which("bwrap")
    if backend in _OCI_BACKENDS:
        return shutil.which(backend)
    if backend == "microvm":
        env = os.environ.get("RS_MICROVM_LAUNCHER")
        if isinstance(env, str) and env.strip():
            candidate = Path(env.strip()).expanduser()
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
            return None
        return shutil.which("runspecimen-microvm")
    return None


def fingerprint_tool(path: str) -> dict[str, str]:
    """Hash the resolved tool file. Never executes it."""
    try:
        resolved = Path(path).resolve(strict=True)
    except OSError as exc:
        raise PreflightError(f"isolation tool is not a readable file: {path}") from exc
    if not resolved.is_file():
        raise PreflightError(f"isolation tool is not a regular file: {resolved}")
    if not os.access(resolved, os.X_OK):
        raise PreflightError(f"isolation tool is not executable: {resolved}")
    return {"tool": str(resolved), "tool_sha256": sha256_file(resolved)}


def assert_tool_outside_workspace(plan: dict[str, Any], workspace: Path) -> None:
    tool = plan.get("tool")
    if not isinstance(tool, str) or not tool:
        return
    resolved = Path(tool).resolve()
    root = workspace.resolve()
    if resolved == root or root in resolved.parents:
        raise PreflightError(
            "isolation tool must not live inside the workspace "
            f"({resolved})"
        )


def host_capabilities() -> dict[str, Any]:
    """Discovery only. Does not claim a backend is in effect."""
    return {
        "default_backend": "none",
        "claim": (
            "Default execution is not confined. Opt in with contract.isolation. "
            "Resource limits are not an OS sandbox. Container/microVM backends "
            "record a local image digest into the event log; they do not claim "
            "perfect isolation."
        ),
        "backends": {
            "none": {"available": True, "enforced": False},
            "sandbox-exec": {
                "available": discover_tool("sandbox-exec") is not None,
                "platform": "darwin",
            },
            "bwrap": {
                "available": discover_tool("bwrap") is not None,
                "platform": "linux",
            },
            "docker": {
                "available": discover_tool("docker") is not None,
                "platform": "posix",
                "image_digest": True,
            },
            "podman": {
                "available": discover_tool("podman") is not None,
                "platform": "posix",
                "image_digest": True,
            },
            "microvm": {
                "available": discover_tool("microvm") is not None,
                "platform": "posix",
                "image_digest": True,
                "launcher": "runspecimen-microvm or RS_MICROVM_LAUNCHER",
            },
        },
    }


def effective_plan(spec: IsolationSpec) -> dict[str, Any]:
    """Return the receipt object for this host, or refuse a missing backend."""
    if spec.backend == "none":
        if spec.image is not None:
            raise PreflightError(
                "isolation.image is only valid with backend docker, podman, or microvm"
            )
        return {
            "backend": "none",
            "claim": "No isolation backend. The workload is not confined by RunSpecimen.",
            "enforced": False,
            "network": "not-enforced",
            "residual": (
                "Orchestration limits only: one workspace lease, wall clock, "
                "capture bounds, and process-group stop. Writes and network are not confined."
            ),
            "tool": None,
            "tool_sha256": None,
        }

    if requires_image(spec.backend) and (
        not isinstance(spec.image, str) or not spec.image.strip()
    ):
        raise PreflightError(
            f"isolation.image is required when backend is {spec.backend!r}"
        )

    found = discover_tool(spec.backend)
    if found is None:
        raise PreflightError(
            f"isolation backend {spec.backend!r} was declared but is not available on this host"
        )
    finger = fingerprint_tool(found)

    network = "allowed" if spec.network else "denied"
    if spec.backend == "sandbox-exec":
        claim = "seatbelt write confinement to the workspace; network " + network
        residual = (
            "Not an OS sandbox. The seatbelt profile allows host reads, process "
            "execution, and Mach lookup so the approved program can start. It denies "
            "writes outside the workspace"
            + (" and allows network." if spec.network else " and denies network.")
            + " Profile escape and a hostile approved payload stay the operator's risk."
        )
    elif spec.backend == "bwrap":
        claim = "bubblewrap workspace bind with a read-only host root; network " + network
        residual = (
            "Not an OS sandbox. The host root is mounted read-only and the workspace "
            "is bind-mounted read-write. Missing user namespaces or bwrap features fail "
            "the spawn. The approved program keeps whatever authority the mount allows."
        )
    elif spec.backend in _OCI_BACKENDS:
        claim = (
            f"{spec.backend} container run of a locally present image; "
            f"workspace bind-mounted; network {network}"
        )
        residual = (
            "Not an OS sandbox. RunSpecimen invokes the container runtime against a "
            "locally present image (no pull), bind-mounts the workspace, and records "
            "the image digest in the event log. Container escape, runtime compromise, "
            "and a hostile image remain the operator's risk."
        )
    elif spec.backend == "microvm":
        claim = (
            "microVM launcher run of a local image file; network " + network
        )
        residual = (
            "Not an OS sandbox and not a TEE. RunSpecimen hashes the local image "
            "file, records the digest in the event log, and invokes an "
            "operator-supplied launcher. It does not configure a hypervisor itself."
        )
    else:
        raise PreflightError(f"unknown isolation backend {spec.backend!r}")

    plan: dict[str, Any] = {
        "backend": spec.backend,
        "claim": claim,
        "enforced": True,
        "network": network,
        "residual": residual,
        "tool": finger["tool"],
        "tool_sha256": finger["tool_sha256"],
    }
    if isinstance(spec.image, str) and spec.image.strip():
        plan["image"] = spec.image.strip()
    return plan


def assert_tool_unchanged(plan: dict[str, Any]) -> str:
    """Re-read the approved tool file. Refuse if the path or bytes changed."""
    if plan.get("backend") == "none":
        return ""
    tool = plan.get("tool")
    expected = plan.get("tool_sha256")
    if not isinstance(tool, str) or not tool or not isinstance(expected, str) or len(expected) != 64:
        raise PreflightError("isolation plan is missing the approved tool fingerprint")
    current = fingerprint_tool(tool)
    if current["tool"] != str(Path(tool).resolve()) or current["tool_sha256"] != expected:
        raise PreflightError(
            "isolation tool changed since approval; refusing to launch "
            f"(approved {expected}, live {current['tool_sha256']})"
        )
    return current["tool"]


def plan_identity(plan: dict[str, Any]) -> dict[str, Any]:
    return {key: plan.get(key) for key in _PLAN_IDENTITY_KEYS}


def plans_match(approved: dict[str, Any] | None, live: dict[str, Any]) -> bool:
    if not isinstance(approved, dict):
        return False
    return plan_identity(approved) == plan_identity(live)


def _scheme_string(path: Path) -> str:
    text = str(path)
    if any(ch in text for ch in "\n\r()"):
        raise PreflightError(
            "workspace path cannot be expressed in a seatbelt profile; "
            "move the workspace off characters () or newlines"
        )
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return '"' + escaped + '"'


def seatbelt_profile(
    workspace: Path,
    *,
    network_allowed: bool,
    proxy_only_port: int | None = None,
) -> str:
    root = workspace.resolve()
    if root == Path("/"):
        raise PreflightError("refusing seatbelt confinement for a workspace of /")
    workspace_lit = _scheme_string(root)
    if proxy_only_port is not None:
        if not isinstance(proxy_only_port, int) or not (1 <= proxy_only_port <= 65535):
            raise PreflightError("tripwire proxy_only_port must be an integer 1..65535")
        # Deny general network; allow only the local tripwire proxy peer.
        network_rules = [
            f'(allow network-outbound (remote ip "127.0.0.1:{proxy_only_port}"))',
            f'(allow network-outbound (remote ip "localhost:{proxy_only_port}"))',
            "(deny network*)",
        ]
    elif network_allowed:
        network_rules = ["(allow network*)"]
    else:
        network_rules = ["(deny network*)"]
    return "\n".join(
        [
            "(version 1)",
            "(deny default)",
            "(allow process*)",
            "(allow signal)",
            "(allow sysctl-read)",
            "(allow mach-lookup)",
            "(allow ipc-posix-shm*)",
            "(allow system-socket)",
            "(allow file-ioctl)",
            "(allow file-read*)",
            "(allow file-read-metadata)",
            "(allow file-map-executable)",
            f"(allow file-write* (subpath {workspace_lit}))",
            *network_rules,
            "",
        ]
    )


def confinement_argv(
    plan: dict[str, Any],
    launch_argv: list[str],
    *,
    workspace: Path,
    cwd: Path,
    profile_path: Path,
    image_record: dict[str, Any] | None = None,
    cidfile: Path | None = None,
) -> list[str]:
    """Wrap an approved argv. ``none`` returns the argv unchanged.

    For OCI backends, ``cidfile`` (when set) is passed as ``--cidfile`` so the
    caller can kill/confirm the container on timeout. ``--pull=never`` keeps the
    offline/local-image contract fail-closed when the local image is missing.
    """
    backend = plan.get("backend")
    if backend == "none":
        return list(launch_argv)
    tool = assert_tool_unchanged(plan)

    workspace = workspace.resolve()
    if workspace == Path("/"):
        raise PreflightError("refusing confinement for a workspace of /")

    if backend == "sandbox-exec":
        profile_path.parent.mkdir(parents=True, exist_ok=True)
        proxy_port = plan.get("proxy_only_port")
        if proxy_port is not None and not isinstance(proxy_port, int):
            raise PreflightError("isolation plan proxy_only_port must be an integer")
        profile_path.write_text(
            seatbelt_profile(
                workspace,
                network_allowed=plan.get("network") == "allowed",
                proxy_only_port=proxy_port if isinstance(proxy_port, int) else None,
            ),
            encoding="utf-8",
        )
        return [tool, "-f", str(profile_path), *launch_argv]

    if backend == "bwrap":
        # Map this process into a new user namespace as uid/gid 0 so
        # ``--unshare-net`` can configure loopback (needed on GitHub Actions
        # runners where the outer user lacks CAP_NET_ADMIN).
        argv = [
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
            str(workspace),
            str(workspace),
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--chdir",
            str(cwd),
        ]
        if plan.get("network") == "denied":
            argv.append("--unshare-net")
        argv.append("--")
        argv.extend(launch_argv)
        return argv

    if backend in _OCI_BACKENDS:
        if not isinstance(image_record, dict):
            raise PreflightError(
                f"isolation backend {backend!r} requires an isolation_image record"
            )
        pinned = image_record.get("pinned_ref")
        if not isinstance(pinned, str) or not pinned:
            raise PreflightError("isolation_image is missing pinned_ref")
        if cidfile is None:
            raise PreflightError(
                f"isolation backend {backend!r} requires a cidfile path so "
                "timeout cleanup can kill and confirm the container"
            )
        # Resolve so docker/podman and tests see the same real path on macOS
        # (/var vs /private/var TMPDIR aliases).
        cidfile_resolved = Path(cidfile).expanduser().resolve()
        # Fail closed on a missing local image: never pull from a registry.
        argv = [
            tool,
            "run",
            "--rm",
            "--pull",
            "never",
            "--cidfile",
            str(cidfile_resolved),
            "--mount",
            f"type=bind,source={workspace},target={workspace}",
            "--workdir",
            str(cwd.resolve()),
        ]
        if plan.get("network") == "denied":
            argv.extend(["--network", "none"])
        argv.append(pinned)
        argv.extend(launch_argv)
        return argv

    if backend == "microvm":
        if not isinstance(image_record, dict):
            raise PreflightError(
                "isolation backend 'microvm' requires an isolation_image record"
            )
        image_path = image_record.get("image")
        digest = image_record.get("image_digest")
        if not isinstance(image_path, str) or not image_path:
            raise PreflightError("isolation_image is missing image path")
        if not isinstance(digest, str) or not digest:
            raise PreflightError("isolation_image is missing image_digest")
        argv = [
            tool,
            "--image",
            image_path,
            "--digest",
            digest,
            "--workdir",
            str(cwd.resolve()),
            "--network",
            "allow" if plan.get("network") == "allowed" else "deny",
            "--",
            *launch_argv,
        ]
        return argv

    raise PreflightError(f"unknown isolation backend {backend!r}")


def _oci_inspect_says_absent(inspect: Any) -> bool:
    """True only when the runtime explicitly reports the container is gone.

    A non-zero inspect exit is *not* enough: daemon unreachable / auth errors
    also yield non-zero. Confirm removal only on an explicit
    ``No such container`` / ``No such object`` result.
    """
    if getattr(inspect, "returncode", 1) == 0:
        return False
    text = (
        f"{getattr(inspect, 'stderr', '') or ''}\n"
        f"{getattr(inspect, 'stdout', '') or ''}"
    ).lower()
    return (
        "no such container" in text
        or "no such object" in text
        or "no such image" in text  # some runtimes misuse this for missing IDs
    )


def stop_oci_container(
    plan: dict[str, Any],
    cidfile: Path,
    *,
    timeout_sec: float = 5.0,
) -> tuple[bool, str]:
    """Force-remove the container named in ``cidfile`` and confirm it is gone.

    Returns ``(confirmed, detail)``. Confirmation requires an inspect result that
    explicitly says the container/object is absent — never a bare non-zero
    exit (daemon down, permission errors, etc. must stay unconfirmed). Do not
    treat ``--rm`` alone as proof of termination.
    """
    import subprocess

    backend = plan.get("backend")
    if backend not in _OCI_BACKENDS:
        return False, f"not an OCI backend: {backend!r}"
    tool = plan.get("tool")
    if not isinstance(tool, str) or not tool:
        return False, "isolation plan missing tool path"
    if not cidfile.is_file():
        return False, f"oci cidfile missing: {cidfile}"
    try:
        cid = cidfile.read_text(encoding="utf-8").strip()
    except OSError as exc:
        return False, f"cannot read oci cidfile: {exc}"
    if not cid or any(ch.isspace() for ch in cid) or len(cid) > 128:
        return False, "oci cidfile empty or malformed"

    try:
        subprocess.run(  # noqa: S603
            [tool, "rm", "-f", cid],
            check=False,
            capture_output=True,
            timeout=timeout_sec,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"oci rm -f failed: {exc}"

    try:
        inspect = subprocess.run(  # noqa: S603
            [tool, "inspect", "-f", "{{.State.Running}}", cid],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"oci inspect after rm unconfirmed: {exc}"

    if _oci_inspect_says_absent(inspect):
        return True, f"container {cid[:12]} removed"
    if inspect.returncode != 0:
        err = (inspect.stderr or inspect.stdout or "").strip() or f"exit {inspect.returncode}"
        return False, f"oci inspect unconfirmed (not an explicit absence): {err}"
    running = (inspect.stdout or "").strip().lower()
    if running in {"false", "0"}:
        # Still present but not running — attempt a second remove, then re-check.
        try:
            subprocess.run(  # noqa: S603
                [tool, "rm", "-f", cid],
                check=False,
                capture_output=True,
                timeout=timeout_sec,
            )
            inspect2 = subprocess.run(  # noqa: S603
                [tool, "inspect", "-f", "{{.State.Running}}", cid],
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"oci re-rm/inspect unconfirmed: {exc}"
        if _oci_inspect_says_absent(inspect2):
            return True, f"container {cid[:12]} removed after stopped"
        if inspect2.returncode != 0:
            err = (inspect2.stderr or inspect2.stdout or "").strip() or (
                f"exit {inspect2.returncode}"
            )
            return False, f"oci re-inspect unconfirmed (not an explicit absence): {err}"
        return False, f"container {cid[:12]} still present after rm"
    return False, f"container {cid[:12]} still running after rm -f"


def resolve_isolation(
    spec: IsolationSpec,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Return ``(plan, isolation_image_or_none)`` for the contract isolation spec."""
    plan = effective_plan(spec)
    record = image_attestation(spec)
    return plan, record
