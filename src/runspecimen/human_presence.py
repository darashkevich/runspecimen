"""Opt-in human-presence attestation sidecar (additive; not a certificate field).

At approval time (after a real TTY or remote-human confirm has written
``approval.json``), optionally capture a signed proof that a human-presence
challenge was completed under a declared method.

Honesty
-------
A ``human_presence_receipt`` proves that a human-presence attestation was
produced and verified under approved, bounded conditions recorded in the
receipt. It does **not** prove the specific human's identity, that they
understood what they approved, or that no human was coerced.

RunSpecimen is tamper-evident provenance / attestation infrastructure, not an
OS sandbox. This module does not redesign ``certificate.json`` or signing
schemas. See ``docs/HUMAN_PRESENCE.md``.
"""

from __future__ import annotations

import abc
import hmac
import secrets
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from runspecimen import __version__
from runspecimen.approve import (
    approval_document_hash,
    approval_path,
    load_approval,
    require_interactive_tty,
)
from runspecimen.artifact import (
    assert_artifact_version,
    assert_schema_kind,
    bind_artifact_digest,
    verify_artifact_digest,
)
from runspecimen.atomic import atomic_write_json, read_json
from runspecimen.errors import ApprovalError, RunSpecimenError
from runspecimen.events import utc_now_iso
from runspecimen.hashutil import canonical_json_bytes, sha256_bytes
from runspecimen.paths import ensure_dir, resolve_workspace, run_state_dir
from runspecimen.signing import SigningKey, validate_key_id

HUMAN_PRESENCE_RECEIPT_FILENAME = "human_presence_receipt.json"
HUMAN_PRESENCE_CHALLENGE_FILENAME = "human_presence_challenge.json"
HUMAN_PRESENCE_SCHEMA_KIND = "human_presence_receipt"
CURRENT_HUMAN_PRESENCE_SCHEMA_VERSION = 1

METHOD_TTY_CHALLENGE = "tty_challenge"
METHOD_SECURE_ENCLAVE = "secure_enclave"
METHOD_SOFTWARE_MOCK = "software_mock"

PROVENANCE_HMAC_LOCAL = "hmac-local"
PROVENANCE_SECURE_ENCLAVE = "secure-enclave"
PROVENANCE_SOFTWARE_TEST = "software-test"

DEFAULT_CHALLENGE_TTL_SEC = 120
_HMAC_ALGORITHM = "hmac-sha256-v1"
_MOCK_ALGORITHM = "software-mock-hmac-v1"
_ENCLAVE_ALGORITHM = "secure-enclave-p256-v1"

LIMITS_PROVES = (
    "A human-presence attestation was produced and verified under approved, "
    "bounded conditions recorded in this receipt (challenge nonce, method, "
    "and verifying key material bound to the named approval)."
)
LIMITS_DOES_NOT_PROVE = (
    "The specific human's identity",
    "That the human understood what they approved",
    "That no human was coerced",
)

_LIMITS_DOC = {
    "proves": LIMITS_PROVES,
    "does_not_prove": list(LIMITS_DOES_NOT_PROVE),
    "note": (
        "This sidecar is additive and does not redesign certificate.json or "
        "core signing schemas. RunSpecimen is tamper-evident provenance / "
        "attestation infrastructure, not an OS sandbox. A software-test mock "
        "is not a Secure Enclave result."
    ),
}


class HumanPresenceError(RunSpecimenError):
    """Human-presence challenge, emit, or verify failed (fail-closed)."""


@dataclass(frozen=True)
class AttestationResult:
    """Signed response from a presence attestor."""

    method: str
    key_id: str
    key_provenance: str
    algorithm: str
    signature_hex: str
    public_key: str | None = None
    enclave_key_id: str | None = None
    details: dict[str, Any] | None = None


class PresenceAttestor(abc.ABC):
    """Pluggable human-presence attestation backend."""

    method: str

    @abc.abstractmethod
    def available(self) -> bool:
        """True when this backend can produce a real attestation right now."""

    @abc.abstractmethod
    def unavailable_reason(self) -> str:
        """Human-readable reason when ``available()`` is false."""

    @abc.abstractmethod
    def attest(self, challenge_material: bytes) -> AttestationResult:
        """Sign ``challenge_material``. Must fail closed when unavailable."""


class SecureEnclaveAttestor(PresenceAttestor):
    """macOS Secure Enclave / LocalAuthentication-gated attestation interface.

    This tree does not ship a privileged Secure Enclave helper that CI can
    exercise. Without an explicit helper path that reports ready hardware, the
    attestor stays unavailable and never invents a passing hardware result.
    """

    method = METHOD_SECURE_ENCLAVE

    def __init__(self, *, helper_path: Path | None = None) -> None:
        self._helper_path = helper_path

    def available(self) -> bool:
        if self._helper_path is None:
            return False
        path = Path(self._helper_path)
        return path.is_file() and os_access_executable(path)

    def unavailable_reason(self) -> str:
        if self._helper_path is None:
            return (
                "secure_enclave attestation requires a configured companion "
                "helper; none was provided (CI/Linux have no Apple Secure "
                "Enclave path here). See docs/HUMAN_PRESENCE.md."
            )
        path = Path(self._helper_path)
        if not path.is_file():
            return f"secure_enclave helper not found: {path}"
        if not os_access_executable(path):
            return f"secure_enclave helper is not executable: {path}"
        return "secure_enclave helper is not ready"

    def attest(self, challenge_material: bytes) -> AttestationResult:
        if not self.available():
            raise HumanPresenceError(self.unavailable_reason())
        # A real helper would: prompt Touch ID / LocalAuthentication, sign with
        # a non-exportable Secure Enclave key, and return public key + signature.
        # This repository does not fake that path.
        raise HumanPresenceError(
            "secure_enclave helper is present but the in-tree Python path does "
            "not invoke hardware signing (refuse to fake a Secure Enclave "
            "result). Wire a real companion binary under human review; until "
            "then use tty_challenge or the documented software_mock in tests."
        )


class SoftwareMockAttestor(PresenceAttestor):
    """Test-only software HMAC attestor.

    Provenance is always ``software-test``. Verify refuses this provenance
    unless ``allow_software_mock=True``. This is **not** a Secure Enclave
    result and must never be labeled as hardware.
    """

    method = METHOD_SOFTWARE_MOCK

    def __init__(self, key: SigningKey | None = None) -> None:
        self._key = key or SigningKey.generate(key_id="hp-mock")

    def available(self) -> bool:
        return True

    def unavailable_reason(self) -> str:
        return ""

    @property
    def key(self) -> SigningKey:
        return self._key

    def attest(self, challenge_material: bytes) -> AttestationResult:
        return AttestationResult(
            method=METHOD_SOFTWARE_MOCK,
            key_id=self._key.key_id,
            key_provenance=PROVENANCE_SOFTWARE_TEST,
            algorithm=_MOCK_ALGORITHM,
            signature_hex=self._key.sign(challenge_material),
            public_key=None,
            enclave_key_id=None,
            details={
                "note": (
                    "software-test mock only; not Secure Enclave; not biometric "
                    "completion; not proof of a specific human"
                ),
            },
        )


class TtyChallengeAttestor(PresenceAttestor):
    """TTY human-presence challenge: human must echo a time-bound nonce."""

    method = METHOD_TTY_CHALLENGE

    def __init__(
        self,
        key: SigningKey | None = None,
        *,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        skip_tty_check: bool = False,
    ) -> None:
        self._key = key or SigningKey.generate(key_id="hp-tty")
        self._stdin = stdin
        self._stdout = stdout
        self._skip_tty_check = skip_tty_check

    def available(self) -> bool:
        return True

    def unavailable_reason(self) -> str:
        return ""

    @property
    def key(self) -> SigningKey:
        return self._key

    def attest(self, challenge_material: bytes) -> AttestationResult:
        # Signing happens after the caller confirms the human echoed the nonce.
        return AttestationResult(
            method=METHOD_TTY_CHALLENGE,
            key_id=self._key.key_id,
            key_provenance=PROVENANCE_HMAC_LOCAL,
            algorithm=_HMAC_ALGORITHM,
            signature_hex=self._key.sign(challenge_material),
            public_key=None,
            enclave_key_id=None,
            details={
                "note": (
                    "HMAC key_id is a verifying identifier for this local "
                    "challenge key (shared-secret MAC, not a public-key "
                    "certificate and not Secure Enclave)."
                ),
            },
        )

    def prompt_echo(
        self,
        *,
        nonce: str,
        expires_at_unix: float,
        now: float | None = None,
    ) -> None:
        """Require the human to echo ``nonce`` on an interactive TTY."""
        stdin = self._stdin or sys.stdin
        stdout = self._stdout or sys.stdout
        if not self._skip_tty_check:
            try:
                require_interactive_tty(stdin, stdout)
            except ApprovalError as exc:
                raise HumanPresenceError(str(exc)) from exc
        ts = time.time() if now is None else now
        if ts > expires_at_unix:
            raise HumanPresenceError("human-presence challenge expired before echo")
        stdout.write(
            "Human-presence challenge (TTY).\n"
            f"Echo this nonce exactly, then press Enter (expires unix={expires_at_unix:.0f}):\n"
            f"{nonce}\n"
            "> "
        )
        stdout.flush()
        line = stdin.readline()
        if line is None:
            raise HumanPresenceError("no input for human-presence challenge echo")
        if line.strip() != nonce:
            raise HumanPresenceError(
                "human-presence challenge echo mismatch "
                "(refusing automated / incorrect response)"
            )
        ts2 = time.time() if now is None else now
        if ts2 > expires_at_unix:
            raise HumanPresenceError("human-presence challenge expired after echo")


def os_access_executable(path: Path) -> bool:
    import os

    return os.access(path, os.X_OK)


def human_presence_receipt_path(state_dir: Path) -> Path:
    return state_dir / HUMAN_PRESENCE_RECEIPT_FILENAME


def human_presence_challenge_path(state_dir: Path) -> Path:
    return state_dir / HUMAN_PRESENCE_CHALLENGE_FILENAME


def load_human_presence_receipt(path: Path) -> dict[str, Any]:
    data = read_json(path)
    if not isinstance(data, dict):
        raise HumanPresenceError("human presence receipt must be a JSON object")
    assert_schema_kind(data.get("schema_kind"), expected=HUMAN_PRESENCE_SCHEMA_KIND)
    assert_artifact_version(data.get("schema_version"))
    verify_artifact_digest(data)
    return data


def _require_str(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HumanPresenceError(f"{field} must be a non-empty string")
    return value.strip()


def _load_bound_approval(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
) -> tuple[Path, dict[str, Any], str]:
    state_dir = run_state_dir(workspace, campaign_id, run_id)
    path = approval_path(state_dir)
    try:
        approval = load_approval(state_dir)
    except Exception as exc:  # noqa: BLE001 — surface as presence fail-closed
        raise HumanPresenceError(f"cannot load approval for presence binding: {exc}") from exc
    if approval is None:
        raise HumanPresenceError(
            f"approval.json missing for {campaign_id}/{run_id}; "
            "complete a real-terminal approve (or remote-human confirm) first"
        )
    if approval.get("campaign_id") != campaign_id or approval.get("run_id") != run_id:
        raise HumanPresenceError("approval campaign_id/run_id does not match request")
    try:
        approval_hash = approval_document_hash(approval)
    except ApprovalError as exc:
        raise HumanPresenceError(str(exc)) from exc
    return state_dir, approval, approval_hash


def build_challenge(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    method: str,
    ttl_sec: int = DEFAULT_CHALLENGE_TTL_SEC,
    now: float | None = None,
    nonce: str | None = None,
) -> dict[str, Any]:
    """Create a time-bound challenge bound to the live approval document."""
    workspace = resolve_workspace(workspace)
    if method not in {METHOD_TTY_CHALLENGE, METHOD_SECURE_ENCLAVE, METHOD_SOFTWARE_MOCK}:
        raise HumanPresenceError(f"unsupported human-presence method: {method!r}")
    if isinstance(ttl_sec, bool) or not isinstance(ttl_sec, int) or ttl_sec <= 0:
        raise HumanPresenceError("ttl_sec must be a positive integer")
    state_dir, approval, approval_hash = _load_bound_approval(
        workspace=workspace, campaign_id=campaign_id, run_id=run_id
    )
    ts = time.time() if now is None else now
    challenge_nonce = nonce or secrets.token_hex(16)
    body = {
        "kind": "human_presence_challenge",
        "schema_version": 1,
        "created_at": utc_now_iso(),
        "created_at_unix": ts,
        "expires_at_unix": ts + ttl_sec,
        "ttl_sec": ttl_sec,
        "method": method,
        "nonce": challenge_nonce,
        "binding": {
            "campaign_id": campaign_id,
            "run_id": run_id,
            "approval_document_hash": approval_hash,
            "contract_hash": approval.get("contract_hash"),
            "confirm_channel": approval.get("confirm_channel"),
        },
    }
    dest = human_presence_challenge_path(state_dir)
    ensure_dir(state_dir)
    atomic_write_json(dest, body)
    return {"ok": True, "path": str(dest), "challenge": body}


def _challenge_material(challenge: dict[str, Any]) -> bytes:
    material = {
        "kind": "human_presence_challenge_v1",
        "nonce": challenge["nonce"],
        "method": challenge["method"],
        "created_at_unix": challenge["created_at_unix"],
        "expires_at_unix": challenge["expires_at_unix"],
        "binding": challenge["binding"],
    }
    return canonical_json_bytes(material)


def _attestation_dict(result: AttestationResult) -> dict[str, Any]:
    out: dict[str, Any] = {
        "method": result.method,
        "key_id": result.key_id,
        "key_provenance": result.key_provenance,
        "algorithm": result.algorithm,
        "signature": result.signature_hex,
    }
    if result.public_key is not None:
        out["public_key"] = result.public_key
    if result.enclave_key_id is not None:
        out["enclave_key_id"] = result.enclave_key_id
    if result.details:
        out["details"] = dict(result.details)
    return out


def build_human_presence_receipt(
    *,
    challenge: dict[str, Any],
    attestation: AttestationResult,
    echoed: bool,
) -> dict[str, Any]:
    """Build an unbound human-presence receipt body (digest applied here)."""
    if challenge.get("method") != attestation.method:
        raise HumanPresenceError(
            f"attestation method {attestation.method!r} does not match "
            f"challenge method {challenge.get('method')!r}"
        )
    if attestation.method == METHOD_SECURE_ENCLAVE:
        if attestation.key_provenance != PROVENANCE_SECURE_ENCLAVE:
            raise HumanPresenceError(
                "secure_enclave method requires key_provenance "
                f"{PROVENANCE_SECURE_ENCLAVE!r} (refusing software substitute)"
            )
        if not attestation.public_key and not attestation.enclave_key_id:
            raise HumanPresenceError(
                "secure_enclave attestation must carry public_key or enclave_key_id"
            )
    if attestation.method == METHOD_SOFTWARE_MOCK:
        if attestation.key_provenance != PROVENANCE_SOFTWARE_TEST:
            raise HumanPresenceError(
                "software_mock must declare key_provenance software-test"
            )
    if attestation.method == METHOD_TTY_CHALLENGE and not echoed:
        raise HumanPresenceError("tty_challenge receipt requires echoed=true")

    body: dict[str, Any] = {
        "schema_kind": HUMAN_PRESENCE_SCHEMA_KIND,
        "schema_version": CURRENT_HUMAN_PRESENCE_SCHEMA_VERSION,
        "kind": "human_presence_receipt",
        "issued_at": utc_now_iso(),
        "engine_version": __version__,
        "limits": dict(_LIMITS_DOC),
        "binding": dict(challenge["binding"]),
        "challenge": {
            "nonce": challenge["nonce"],
            "created_at_unix": challenge["created_at_unix"],
            "expires_at_unix": challenge["expires_at_unix"],
            "method": challenge["method"],
            "echoed": bool(echoed),
        },
        "attestation": _attestation_dict(attestation),
    }
    return bind_artifact_digest(body)


def resolve_attestor(
    method: str,
    *,
    key: SigningKey | None = None,
    helper_path: Path | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    skip_tty_check: bool = False,
    allow_software_mock: bool = False,
) -> PresenceAttestor:
    if method == METHOD_TTY_CHALLENGE:
        return TtyChallengeAttestor(
            key=key,
            stdin=stdin,
            stdout=stdout,
            skip_tty_check=skip_tty_check,
        )
    if method == METHOD_SECURE_ENCLAVE:
        return SecureEnclaveAttestor(helper_path=helper_path)
    if method == METHOD_SOFTWARE_MOCK:
        if not allow_software_mock:
            raise HumanPresenceError(
                "software_mock is test-only; pass allow_software_mock only in "
                "controlled tests (never label it as Secure Enclave)"
            )
        return SoftwareMockAttestor(key=key)
    raise HumanPresenceError(f"unsupported human-presence method: {method!r}")


def emit_human_presence_receipt(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    method: str = METHOD_TTY_CHALLENGE,
    ttl_sec: int = DEFAULT_CHALLENGE_TTL_SEC,
    key: SigningKey | None = None,
    helper_path: Path | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    skip_tty_check: bool = False,
    allow_software_mock: bool = False,
    now: float | None = None,
    out_path: Path | None = None,
    reuse_challenge: bool = False,
) -> dict[str, Any]:
    """Create (or reuse) a challenge, complete attestation, write the sidecar."""
    workspace = resolve_workspace(workspace)
    state_dir, _approval, _approval_hash = _load_bound_approval(
        workspace=workspace, campaign_id=campaign_id, run_id=run_id
    )

    challenge_path = human_presence_challenge_path(state_dir)
    if reuse_challenge and challenge_path.is_file():
        challenge = read_json(challenge_path)
        if not isinstance(challenge, dict):
            raise HumanPresenceError("pending challenge must be a JSON object")
        if challenge.get("method") != method:
            raise HumanPresenceError(
                f"pending challenge method {challenge.get('method')!r} does not "
                f"match requested method {method!r}"
            )
    else:
        built = build_challenge(
            workspace=workspace,
            campaign_id=campaign_id,
            run_id=run_id,
            method=method,
            ttl_sec=ttl_sec,
            now=now,
        )
        challenge = built["challenge"]

    ts = time.time() if now is None else now
    expires = challenge.get("expires_at_unix")
    if not isinstance(expires, (int, float)) or ts > float(expires):
        raise HumanPresenceError("human-presence challenge expired or missing expiry")

    attestor = resolve_attestor(
        method,
        key=key,
        helper_path=helper_path,
        stdin=stdin,
        stdout=stdout,
        skip_tty_check=skip_tty_check,
        allow_software_mock=allow_software_mock,
    )
    if not attestor.available():
        raise HumanPresenceError(attestor.unavailable_reason())

    echoed = False
    if method == METHOD_TTY_CHALLENGE:
        if not isinstance(attestor, TtyChallengeAttestor):
            raise HumanPresenceError("internal error: expected TtyChallengeAttestor")
        attestor.prompt_echo(
            nonce=_require_str(challenge.get("nonce"), field="challenge.nonce"),
            expires_at_unix=float(expires),
            now=now,
        )
        echoed = True
    elif method == METHOD_SOFTWARE_MOCK:
        # Mock path does not claim a human echo; tests exercise crypto only.
        echoed = False
    elif method == METHOD_SECURE_ENCLAVE:
        # Real hardware would gate on biometric success inside attest().
        echoed = False

    material = _challenge_material(challenge)
    attestation = attestor.attest(material)
    receipt = build_human_presence_receipt(
        challenge=challenge,
        attestation=attestation,
        echoed=echoed,
    )

    if out_path is None:
        dest = human_presence_receipt_path(state_dir)
    else:
        dest = Path(out_path).expanduser()
        if not dest.is_absolute():
            dest = (Path.cwd() / dest).resolve()
        else:
            dest = dest.resolve()
    ensure_dir(dest.parent)
    atomic_write_json(dest, receipt)

    # Persist verifying key material for offline verify of HMAC methods.
    verify_key_path = None
    if isinstance(attestor, (TtyChallengeAttestor, SoftwareMockAttestor)):
        verify_key_path = state_dir / f"human_presence_{attestation.key_id}.hmac.key"
        atomic_write_json(
            verify_key_path,
            {
                "key_id": attestation.key_id,
                "algorithm": attestation.algorithm,
                "key_provenance": attestation.key_provenance,
                "key_hex": attestor.key.to_hex(),
                "note": (
                    "Local verifying material for this human-presence receipt. "
                    "HMAC is a shared-secret MAC; custody matters. Not a "
                    "Secure Enclave public key."
                ),
            },
        )

    return {
        "ok": True,
        "path": str(dest),
        "receipt": receipt,
        "limits": dict(_LIMITS_DOC),
        "verify_key_path": str(verify_key_path) if verify_key_path else None,
        "note": (
            "Human-presence attestation recorded. This does not prove the "
            "specific human's identity, that they understood what they "
            "approved, or that no human was coerced."
        ),
    }


def _verify_hmac_attestation(
    *,
    receipt: dict[str, Any],
    challenge_view: dict[str, Any],
    key_hex: str,
) -> None:
    attestation = receipt.get("attestation")
    if not isinstance(attestation, dict):
        raise HumanPresenceError("receipt missing attestation")
    key_id = _require_str(attestation.get("key_id"), field="attestation.key_id")
    validate_key_id(key_id)
    key = SigningKey.from_hex(key_id, key_hex)
    material = _challenge_material(
        {
            "nonce": challenge_view["nonce"],
            "method": challenge_view["method"],
            "created_at_unix": challenge_view["created_at_unix"],
            "expires_at_unix": challenge_view["expires_at_unix"],
            "binding": receipt["binding"],
        }
    )
    sig = attestation.get("signature")
    if not isinstance(sig, str) or not key.verify(material, sig):
        raise HumanPresenceError("human-presence attestation signature mismatch")


def verify_human_presence_receipt(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    receipt_path: Path | None = None,
    verify_key_path: Path | None = None,
    allow_software_mock: bool = False,
) -> dict[str, Any]:
    """Verify the sidecar against the live approval binding (fail-closed)."""
    workspace = resolve_workspace(workspace)
    state_dir, approval, approval_hash = _load_bound_approval(
        workspace=workspace, campaign_id=campaign_id, run_id=run_id
    )
    path = Path(receipt_path) if receipt_path else human_presence_receipt_path(state_dir)
    if not path.is_file():
        raise HumanPresenceError(f"human presence receipt not found: {path}")

    receipt = load_human_presence_receipt(path)
    binding = receipt.get("binding")
    if not isinstance(binding, dict):
        raise HumanPresenceError("receipt missing binding")
    if binding.get("campaign_id") != campaign_id or binding.get("run_id") != run_id:
        raise HumanPresenceError("receipt binding does not match requested identity")
    if binding.get("approval_document_hash") != approval_hash:
        raise HumanPresenceError(
            "receipt approval_document_hash does not match live approval.json "
            "(approval changed or was replaced after the presence attestation)"
        )
    if binding.get("contract_hash") != approval.get("contract_hash"):
        raise HumanPresenceError("receipt contract_hash does not match live approval")
    if binding.get("confirm_channel") != approval.get("confirm_channel"):
        raise HumanPresenceError("receipt confirm_channel does not match live approval")

    challenge = receipt.get("challenge")
    if not isinstance(challenge, dict):
        raise HumanPresenceError("receipt missing challenge")
    attestation = receipt.get("attestation")
    if not isinstance(attestation, dict):
        raise HumanPresenceError("receipt missing attestation")

    method = attestation.get("method")
    provenance = attestation.get("key_provenance")
    if method == METHOD_SOFTWARE_MOCK or provenance == PROVENANCE_SOFTWARE_TEST:
        if not allow_software_mock:
            raise HumanPresenceError(
                "refusing software-test / software_mock attestation "
                "(not Secure Enclave; enable allow_software_mock only in tests)"
            )
    if method == METHOD_SECURE_ENCLAVE:
        if provenance != PROVENANCE_SECURE_ENCLAVE:
            raise HumanPresenceError(
                "secure_enclave method with non-enclave provenance is refused"
            )
        # Without a real enclave verifier helper, cryptographic check of SE
        # signatures is unavailable — fail closed rather than claim success.
        raise HumanPresenceError(
            "secure_enclave verify requires the companion verifier helper; "
            "this tree fails closed instead of faking hardware verification"
        )
    if method in {METHOD_TTY_CHALLENGE, METHOD_SOFTWARE_MOCK}:
        key_path = Path(verify_key_path) if verify_key_path else None
        if key_path is None:
            key_id = attestation.get("key_id")
            if isinstance(key_id, str) and key_id:
                candidate = state_dir / f"human_presence_{key_id}.hmac.key"
                if candidate.is_file():
                    key_path = candidate
        if key_path is None or not key_path.is_file():
            raise HumanPresenceError(
                "verifying key material missing for human-presence HMAC "
                "attestation (expected human_presence_<key_id>.hmac.key)"
            )
        key_doc = read_json(key_path)
        if not isinstance(key_doc, dict):
            raise HumanPresenceError("verifying key document must be a JSON object")
        if key_doc.get("key_id") != attestation.get("key_id"):
            raise HumanPresenceError("verifying key_id does not match attestation")
        if key_doc.get("key_provenance") != provenance:
            raise HumanPresenceError("verifying key_provenance does not match attestation")
        key_hex = key_doc.get("key_hex")
        if not isinstance(key_hex, str) or not key_hex:
            raise HumanPresenceError("verifying key document missing key_hex")
        _verify_hmac_attestation(
            receipt=receipt,
            challenge_view=challenge,
            key_hex=key_hex,
        )
    else:
        raise HumanPresenceError(f"unsupported attestation method for verify: {method!r}")

    if method == METHOD_TTY_CHALLENGE and not challenge.get("echoed"):
        raise HumanPresenceError("tty_challenge receipt must record echoed=true")

    return {
        "ok": True,
        "receipt_path": str(path),
        "artifact_digest": receipt.get("artifact_digest"),
        "approval_document_hash": approval_hash,
        "method": method,
        "key_id": attestation.get("key_id"),
        "key_provenance": provenance,
        "limits": receipt.get("limits") or dict(_LIMITS_DOC),
        "note": (
            "Human-presence attestation verified under the recorded method. "
            "This does not prove the specific human's identity, that they "
            "understood what they approved, or that no human was coerced."
        ),
    }


def show_human_presence_receipt(receipt_path: Path) -> dict[str, Any]:
    path = Path(receipt_path).expanduser()
    if not path.is_file():
        raise HumanPresenceError(f"human presence receipt not found: {path}")
    receipt = load_human_presence_receipt(path)
    return {
        "ok": True,
        "path": str(path.resolve()),
        "receipt": receipt,
        "limits": receipt.get("limits") or dict(_LIMITS_DOC),
        "live_verification": False,
        "note": (
            "Recorded human-presence receipt fields only. "
            "Use `runspecimen human-presence verify` for live checks. "
            "Does not prove identity, understanding, or lack of coercion."
        ),
    }


def challenge_material_digest(challenge: dict[str, Any]) -> str:
    """Stable hex digest of challenge material (tests / diagnostics)."""
    return sha256_bytes(_challenge_material(challenge))


def constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
