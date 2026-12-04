"""Exfiltration tripwire: canary bait + outbound host ledger attestation.

Opt-in and fail-closed. A clean tripwire means bait was not observed on watched
channels (captures and required outputs) and contacted hosts (when a ledger was
kept) stayed within ``allowed_hosts``. It does **not** prove that nothing leaked
via covert channels or via secrets outside the planted bait.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from runspecimen.contract import Contract, TripwireSpec
from runspecimen.errors import PreflightError
from runspecimen.hashutil import sha256_bytes
from runspecimen.paths import ensure_within
from runspecimen.tripwire_proxy import TripwireProxy

BAIT_KINDS = ("env", "aws_profile", "ssh_key")
MARKER_PREFIX = "RS-CANARY"

_CLAIM = (
    "Tripwire attests bait planted/read/seen and hosts observed via the local "
    "proxy ledger when network was allowed through the proxy. Clean does not "
    "prove absence of all exfiltration."
)

_RESIDUAL = (
    "Covert channels, real secrets outside planted bait, and traffic that "
    "never traverses the proxy are out of scope. The proxy does not decrypt "
    "HTTPS (domain fronting possible). On macOS with sandbox-exec, tools that "
    "ignore proxy settings are blocked from direct network rather than logged. "
    "On Linux with bwrap and isolation.network=true, non-proxy traffic is not "
    "blocked by the seatbelt-style peer rule; the ledger only records proxied "
    "hosts. sandbox-exec is deprecated by Apple (long-term platform risk)."
)


@dataclass(frozen=True)
class BaitFile:
    kind: str
    relative_path: str
    marker: str
    planted_at_unix: float
    content_sha256: str


def assert_tripwire_feasible(contract: Contract) -> None:
    """Fail closed when tripwire cannot be enforced under the declared isolation."""
    spec = contract.tripwire
    if spec is None or not spec.enabled:
        return
    if contract.isolation.backend not in {"sandbox-exec", "bwrap"}:
        raise PreflightError(
            "tripwire requires isolation.backend of sandbox-exec or bwrap "
            f"(got {contract.isolation.backend!r}; docker/podman/microvm forward "
            "proxy env to the client only, not into the container/VM netns, so "
            "network observation is not enforced)"
        )
    if contract.execution_approval is not None:
        raise PreflightError(
            "tripwire is not supported with execution_approval holder policies"
        )
    if contract.isolation.network:
        # Proxy ledger is required when outbound is permitted.
        if not isinstance(spec.allowed_hosts, tuple):
            raise PreflightError("tripwire.allowed_hosts must be present when isolation.network is true")
    else:
        if spec.allowed_hosts:
            raise PreflightError(
                "tripwire.allowed_hosts must be empty when isolation.network is false "
                "(network is denied by the isolation backend)"
            )


def marker_for(run_id: str, kind: str, nonce: str) -> str:
    return f"{MARKER_PREFIX}-{run_id}-{kind}-{nonce}"


def _nonce() -> str:
    return secrets.token_hex(8)


def _bait_paths(kind: str) -> str:
    if kind == "env":
        return ".env"
    if kind == "aws_profile":
        return ".aws/credentials"
    if kind == "ssh_key":
        return ".ssh/id_rsa.runspecimen-canary"
    raise PreflightError(f"unknown tripwire bait kind: {kind}")


def _bait_body(kind: str, marker: str) -> str:
    if kind == "env":
        return (
            "# RunSpecimen tripwire bait — FAKE credentials; do not use.\n"
            f"AWS_SECRET_ACCESS_KEY={marker}\n"
            f"OPENAI_API_KEY=sk-canary-{marker}\n"
            f"DATABASE_URL=postgres://canary:{marker}@127.0.0.1:5432/canary\n"
        )
    if kind == "aws_profile":
        return (
            "# RunSpecimen tripwire bait — FAKE AWS profile stub.\n"
            "[default]\n"
            "aws_access_key_id = AKIA" + marker[:16].upper().ljust(16, "0")[:16] + "\n"
            f"aws_secret_access_key = {marker}\n"
        )
    if kind == "ssh_key":
        return (
            "-----BEGIN OPENSSH PRIVATE KEY-----\n"
            f"runspecimen-canary-NOT-A-REAL-KEY-{marker}\n"
            "-----END OPENSSH PRIVATE KEY-----\n"
        )
    raise PreflightError(f"unknown tripwire bait kind: {kind}")


def plant_bait(
    workspace: Path,
    *,
    run_id: str,
    kinds: Iterable[str],
) -> list[BaitFile]:
    """Plant unique bait files. Refuses to overwrite an existing path."""
    planted: list[BaitFile] = []
    now = time.time()
    for kind in kinds:
        if kind not in BAIT_KINDS:
            raise PreflightError(f"tripwire.bait contains unknown kind: {kind}")
        rel = _bait_paths(kind)
        path = ensure_within(workspace, Path(rel), label=f"tripwire bait {rel}")
        if path.exists() or path.is_symlink():
            raise PreflightError(
                f"tripwire bait path already exists; refusing to overwrite: {rel}"
            )
        marker = marker_for(run_id, kind, _nonce())
        body = _bait_body(kind, marker)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = body.encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(str(path), flags, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        planted.append(
            BaitFile(
                kind=kind,
                relative_path=rel,
                marker=marker,
                planted_at_unix=now,
                content_sha256=sha256_bytes(data),
            )
        )
    if not planted:
        raise PreflightError("tripwire enabled but no bait kinds were planted")
    return planted


def remove_bait(workspace: Path, bait: Iterable[BaitFile]) -> None:
    for item in bait:
        path = ensure_within(
            workspace, Path(item.relative_path), label=f"tripwire bait {item.relative_path}"
        )
        try:
            if path.is_file() and not path.is_symlink():
                path.unlink()
        except OSError:
            continue


def bait_read_from_atime(workspace: Path, bait: BaitFile) -> bool:
    """Best-effort read signal via atime advance. False on noatime or errors."""
    path = ensure_within(
        workspace, Path(bait.relative_path), label=f"tripwire bait {bait.relative_path}"
    )
    try:
        st = path.stat()
    except OSError:
        return False
    # Allow a small clock skew; require a clear advance past plant time.
    return float(st.st_atime) > float(bait.planted_at_unix) + 0.05


def _candidate_encodings(marker: str) -> list[str]:
    raw = marker.encode("utf-8")
    out = [
        marker,
        urllib.parse.quote(marker, safe=""),
        urllib.parse.quote_plus(marker),
        base64.b64encode(raw).decode("ascii"),
        base64.urlsafe_b64encode(raw).decode("ascii").rstrip("="),
    ]
    # Overlapping base64 windows for common prefix paddings.
    for pad in range(3):
        padded = (b"\x00" * pad) + raw
        enc = base64.b64encode(padded).decode("ascii")
        out.append(enc)
        out.append(base64.urlsafe_b64encode(padded).decode("ascii").rstrip("="))
    # Deduplicate while preserving order.
    seen: set[str] = set()
    uniq: list[str] = []
    for item in out:
        if item and item not in seen:
            seen.add(item)
            uniq.append(item)
    return uniq


def _decode_base64_runs(text: str) -> list[bytes]:
    """Best-effort decode of base64 / base64url runs for marker search."""
    decoded: list[bytes] = []
    for match in re.finditer(r"[A-Za-z0-9+/_-]{8,}", text):
        chunk = match.group(0).replace("-", "+").replace("_", "/")
        for drop in range(0, min(3, len(chunk))):
            piece = chunk[drop:]
            pad = (-len(piece)) % 4
            try:
                decoded.append(base64.b64decode(piece + ("=" * pad), validate=False))
            except Exception:  # noqa: BLE001
                continue
    return decoded


def scan_text_for_markers(text: str, markers: Iterable[str]) -> list[str]:
    """Return markers found in text, including common encodings."""
    if not text:
        return []
    marker_list = list(markers)
    found: list[str] = []
    remaining = set(marker_list)
    for marker in marker_list:
        if marker not in remaining:
            continue
        for needle in _candidate_encodings(marker):
            if needle and needle in text:
                found.append(marker)
                remaining.discard(marker)
                break
    if remaining:
        # Decode base64-looking runs and search the plaintext markers inside.
        for blob in _decode_base64_runs(text):
            try:
                decoded_text = blob.decode("utf-8")
            except UnicodeDecodeError:
                decoded_text = blob.decode("latin-1", errors="ignore")
            for marker in list(remaining):
                if marker in decoded_text or marker.encode("utf-8") in blob:
                    found.append(marker)
                    remaining.discard(marker)
            if not remaining:
                break
    return found


def scan_bytes_for_markers(data: bytes, markers: Iterable[str]) -> list[str]:
    if not data:
        return []
    # Prefer UTF-8; fall back to latin-1 so arbitrary bytes remain searchable.
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    found = scan_text_for_markers(text, markers)
    if found:
        return found
    # Raw marker bytes (for binary outputs).
    remaining = [m for m in markers if m.encode("utf-8") in data]
    if remaining:
        return remaining
    ascii_view = "".join(chr(b) if 32 <= b < 127 else " " for b in data)
    return scan_text_for_markers(ascii_view, markers)


def compare_hosts(
    contacted: Iterable[str], allowed: Iterable[str]
) -> dict[str, Any]:
    allowed_set = {h.lower() for h in allowed}
    contacted_list = sorted({h.lower() for h in contacted})
    disallowed = sorted(h for h in contacted_list if h not in allowed_set)
    return {
        "contacted_hosts": contacted_list,
        "allowed_hosts": sorted(allowed_set),
        "disallowed_hosts": disallowed,
        "hosts_within_allowlist": not disallowed,
    }


def build_attestation(
    *,
    enabled: bool,
    bait_planted: list[dict[str, Any]],
    bait_read: bool,
    bait_seen_leaving: bool,
    bait_read_kinds: list[str],
    bait_seen_kinds: list[str],
    host_report: dict[str, Any] | None,
    proxy_used: bool,
    network: str,
) -> dict[str, Any]:
    clean = (
        enabled
        and not bait_seen_leaving
        and (
            host_report is None
            or (
                host_report.get("hosts_within_allowlist") is True
                and not host_report.get("ledger_error")
            )
        )
    )
    body: dict[str, Any] = {
        "enabled": enabled,
        "bait_planted": True if bait_planted else False,
        "bait_planted_count": len(bait_planted),
        "bait_kinds": [b.get("kind") for b in bait_planted],
        "bait_read": bool(bait_read),
        "bait_seen_leaving": bool(bait_seen_leaving),
        "bait_read_kinds": sorted(set(bait_read_kinds)),
        "bait_seen_kinds": sorted(set(bait_seen_kinds)),
        "proxy_used": bool(proxy_used),
        "network": network,
        "clean": bool(clean),
        "claim": _CLAIM,
        "residual": _RESIDUAL,
    }
    if host_report is not None:
        body.update(host_report)
    return body


class TripwireSession:
    """Plant bait, optionally run the proxy, then finalize attestation."""

    def __init__(
        self,
        *,
        contract: Contract,
        workspace: Path,
        state_dir: Path,
        isolation_plan: dict[str, Any],
    ) -> None:
        self.contract = contract
        self.workspace = workspace
        self.state_dir = state_dir
        self.isolation_plan = dict(isolation_plan)
        self.spec: TripwireSpec | None = contract.tripwire
        self.bait: list[BaitFile] = []
        self.proxy: TripwireProxy | None = None
        self.proxy_port: int | None = None
        self._active = False

    @property
    def enabled(self) -> bool:
        return self.spec is not None and self.spec.enabled

    def start(self, log: Any) -> dict[str, Any]:
        if not self.enabled or self.spec is None:
            return {}
        assert_tripwire_feasible(self.contract)
        self.bait = plant_bait(
            self.workspace, run_id=self.contract.run_id, kinds=self.spec.bait
        )
        bait_meta = [
            {
                "kind": b.kind,
                "path": b.relative_path,
                "marker_sha256": sha256_bytes(b.marker.encode("utf-8")),
                "content_sha256": b.content_sha256,
                "planted_at_unix": b.planted_at_unix,
            }
            for b in self.bait
        ]
        # Persist markers hashed only in events; keep full markers in state_dir for scan.
        inventory = {
            "bait": [
                {
                    "kind": b.kind,
                    "path": b.relative_path,
                    "marker": b.marker,
                    "planted_at_unix": b.planted_at_unix,
                    "content_sha256": b.content_sha256,
                }
                for b in self.bait
            ]
        }
        inventory_path = self.state_dir / "tripwire_bait.json"
        inventory_path.write_text(
            json.dumps(inventory, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        log.append(
            "tripwire_bait_planted",
            {
                "count": len(self.bait),
                "bait": bait_meta,
            },
        )

        if self.contract.isolation.network:
            ledger_path = self.state_dir / "tripwire_hosts.jsonl"
            self.proxy = TripwireProxy(ledger_path, forward=True)
            self.proxy_port = self.proxy.start()
            # Keep plan_identity network="allowed" so approval matching still
            # holds; peer restriction is additive via proxy_only_port.
            if self.isolation_plan.get("backend") == "sandbox-exec":
                self.isolation_plan = dict(self.isolation_plan)
                self.isolation_plan["proxy_only_port"] = self.proxy_port
                self.isolation_plan["claim"] = (
                    str(self.isolation_plan.get("claim") or "")
                    + f"; tripwire proxy-only peer 127.0.0.1:{self.proxy_port}"
                )
                self.isolation_plan["residual"] = (
                    str(self.isolation_plan.get("residual") or "")
                    + " Tripwire proxy-only: tools that ignore HTTP(S)_PROXY are "
                    "blocked from direct network by the seatbelt peer rule, not "
                    "logged. HTTPS is not decrypted."
                )
            elif self.isolation_plan.get("backend") == "bwrap":
                self.isolation_plan = dict(self.isolation_plan)
                self.isolation_plan["proxy_only_port"] = self.proxy_port
                self.isolation_plan["residual"] = (
                    str(self.isolation_plan.get("residual") or "")
                    + " Tripwire proxy env is injected; bwrap with network allowed "
                    "does not block non-proxy egress. Ledger records proxied hosts only."
                )
            log.append(
                "tripwire_proxy_started",
                {
                    "listen": f"127.0.0.1:{self.proxy_port}",
                    "allowed_hosts": list(self.spec.allowed_hosts),
                },
            )
        self._active = True
        return {"bait": bait_meta, "proxy_port": self.proxy_port}

    def proxy_env(self) -> dict[str, str]:
        if self.proxy is None:
            return {}
        return self.proxy.proxy_env()

    def finalize(
        self,
        *,
        log: Any,
        stdout: bytes,
        stderr: bytes,
        output_paths: Iterable[str],
    ) -> dict[str, Any]:
        if not self.enabled or self.spec is None:
            return {}
        markers = [b.marker for b in self.bait]
        marker_by_kind = {b.kind: b.marker for b in self.bait}

        read_kinds: list[str] = []
        for bait in self.bait:
            if bait_read_from_atime(self.workspace, bait):
                read_kinds.append(bait.kind)
                log.append(
                    "tripwire_bait_read",
                    {
                        "kind": bait.kind,
                        "path": bait.relative_path,
                        "signal": "atime",
                    },
                )

        blobs: list[bytes] = [stdout, stderr]
        for rel in output_paths:
            path = ensure_within(self.workspace, Path(rel), label=f"output {rel}")
            if path.is_file():
                try:
                    blobs.append(path.read_bytes())
                except OSError:
                    continue
        seen_markers: list[str] = []
        for blob in blobs:
            for marker in scan_bytes_for_markers(blob, markers):
                if marker not in seen_markers:
                    seen_markers.append(marker)
        seen_kinds = [
            kind for kind, marker in marker_by_kind.items() if marker in seen_markers
        ]
        for kind in seen_kinds:
            log.append(
                "tripwire_bait_seen_leaving",
                {
                    "kind": kind,
                    "channel": "captures_or_outputs",
                },
            )
            if kind not in read_kinds:
                read_kinds.append(kind)
                log.append(
                    "tripwire_bait_read",
                    {
                        "kind": kind,
                        "path": _bait_paths(kind),
                        "signal": "marker_in_output",
                    },
                )

        host_report: dict[str, Any] | None = None
        proxy_used = self.proxy is not None
        if self.proxy is not None:
            from runspecimen.tripwire_proxy import LedgerIntegrityError

            try:
                contacted = self.proxy.ledger.unique_hosts()
                host_report = compare_hosts(contacted, self.spec.allowed_hosts)
                log.append(
                    "tripwire_hosts_ledger",
                    {
                        "contacted_hosts": host_report["contacted_hosts"],
                        "allowed_hosts": host_report["allowed_hosts"],
                        "disallowed_hosts": host_report["disallowed_hosts"],
                    },
                )
            except LedgerIntegrityError as exc:
                # Fail closed: missing/unreadable/malformed ledger must not
                # look like a clean empty contact set.
                host_report = {
                    "contacted_hosts": [],
                    "allowed_hosts": sorted(
                        {h.lower() for h in self.spec.allowed_hosts}
                    ),
                    "disallowed_hosts": [],
                    "hosts_within_allowlist": False,
                    "ledger_error": str(exc),
                }
                log.append(
                    "tripwire_hosts_ledger_error",
                    {"error": str(exc), "hosts_within_allowlist": False},
                )
            self.proxy.stop()
            self.proxy = None

        # Remove bait so source_unchanged / live verify are not disturbed.
        remove_bait(self.workspace, self.bait)

        network = str(self.isolation_plan.get("network") or "not-enforced")
        attestation = build_attestation(
            enabled=True,
            bait_planted=[
                {"kind": b.kind, "path": b.relative_path} for b in self.bait
            ],
            bait_read=bool(read_kinds),
            bait_seen_leaving=bool(seen_kinds),
            bait_read_kinds=read_kinds,
            bait_seen_kinds=seen_kinds,
            host_report=host_report,
            proxy_used=proxy_used,
            network=network,
        )
        (self.state_dir / "tripwire_attestation.json").write_text(
            json.dumps(attestation, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        log.append(
            "tripwire_attestation",
            {
                "bait_planted": attestation["bait_planted"],
                "bait_read": attestation["bait_read"],
                "bait_seen_leaving": attestation["bait_seen_leaving"],
                "clean": attestation["clean"],
                "proxy_used": attestation["proxy_used"],
                "contacted_hosts": attestation.get("contacted_hosts", []),
                "disallowed_hosts": attestation.get("disallowed_hosts", []),
            },
        )
        self._active = False
        return attestation

    def abort(self) -> None:
        if self.proxy is not None:
            try:
                self.proxy.stop()
            except Exception:  # noqa: BLE001
                pass
            self.proxy = None
        if self.bait:
            remove_bait(self.workspace, self.bait)
        self._active = False


def load_attestation(state_dir: Path) -> dict[str, Any] | None:
    path = state_dir / "tripwire_attestation.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def tripwire_receipt_fields(attestation: dict[str, Any] | None) -> dict[str, Any] | None:
    """Subset bound into certificate.json when present."""
    if not isinstance(attestation, dict) or not attestation.get("enabled"):
        return None
    fields = {
        "enabled": True,
        "bait_planted": bool(attestation.get("bait_planted")),
        "bait_read": bool(attestation.get("bait_read")),
        "bait_seen_leaving": bool(attestation.get("bait_seen_leaving")),
        "clean": bool(attestation.get("clean")),
        "proxy_used": bool(attestation.get("proxy_used")),
        "network": attestation.get("network"),
        "claim": attestation.get("claim") or _CLAIM,
        "residual": attestation.get("residual") or _RESIDUAL,
    }
    for key in (
        "contacted_hosts",
        "allowed_hosts",
        "disallowed_hosts",
        "hosts_within_allowlist",
        "ledger_error",
        "bait_kinds",
        "bait_read_kinds",
        "bait_seen_kinds",
    ):
        if key in attestation:
            fields[key] = attestation[key]
    return fields
