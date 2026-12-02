"""PQ-agile hybrid signature receipts (additive sidecar; not a certificate field).

Binds a classical signature (HMAC-SHA256 and/or optional Ed25519) together with
an optional post-quantum signature under a named, versioned algorithm suite.
Existing classical-only receipts remain valid; this module never rewrites
``certificate.json``.

Honesty
-------
A ``hybrid_signature_receipt`` provides crypto-agility and optional hybrid PQ
signatures under approved, bounded conditions recorded in the receipt. It does
**not** prove the chosen PQ algorithm is unbreakable. Security depends on key
management and the algorithms selected. RunSpecimen is tamper-evident
provenance / attestation infrastructure, not an OS sandbox.

When a PQ backend library is unavailable, PQ verification requests fail closed
(no silent downgrade; no pretending a PQ signature was checked). A software-test
mock is never reported as a real ML-DSA / SLH-DSA result. See
``docs/PQ_HYBRID_RECEIPTS.md``.
"""

from __future__ import annotations

import abc
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from runspecimen import __version__
from runspecimen.artifact import (
    assert_artifact_version,
    assert_schema_kind,
    bind_artifact_digest,
    verify_artifact_digest,
)
from runspecimen.atomic import atomic_write_json, read_json
from runspecimen.errors import RunSpecimenError, SigningError
from runspecimen.events import utc_now_iso
from runspecimen.hashutil import canonical_json_bytes
from runspecimen.paths import ensure_dir, resolve_workspace
from runspecimen.signing import (
    SIGNATURE_ALGORITHM as HMAC_ALGORITHM,
    SigningKey,
    validate_certificate_schema,
    validate_key_id,
)

HYBRID_SIGNATURE_RECEIPT_FILENAME = "hybrid_signature_receipt.json"
HYBRID_SIGNATURE_SCHEMA_KIND = "hybrid_signature_receipt"
CURRENT_HYBRID_SIGNATURE_SCHEMA_VERSION = 1

# Named, versioned algorithm suites (crypto-agility). New suites can be added
# without breaking old receipts; unknown suites fail closed.
SUITE_CLASSICAL_HMAC_V1 = "classical-hmac-v1"
SUITE_CLASSICAL_ED25519_V1 = "classical-ed25519-v1"
SUITE_HYBRID_HMAC_MLDSA65_V1 = "hybrid-hmac-mldsa65-v1"
SUITE_HYBRID_ED25519_MLDSA65_V1 = "hybrid-ed25519-mldsa65-v1"
SUITE_PQ_MLDSA65_V1 = "pq-mldsa65-v1"
# Reserved agility name: provider not shipped; selecting it fails closed.
SUITE_HYBRID_HMAC_SLHDSA128F_V1 = "hybrid-hmac-slhdsa128f-v1"

VerifyMode = Literal["classical", "pq", "hybrid"]
SignMode = Literal["classical", "pq", "hybrid"]

CLASSICAL_HMAC = "hmac"
CLASSICAL_ED25519 = "ed25519"
PQ_MLDSA65 = "ml-dsa-65"
PQ_SLHDSA128F = "slh-dsa-sha2-128f"
PQ_SOFTWARE_MOCK = "software-mock-pq"

PROVENANCE_HMAC_LOCAL = "hmac-local"
PROVENANCE_ED25519_SOFT = "ed25519-soft-key"
PROVENANCE_MLDSA_SOFT = "ml-dsa-65-soft-key"
PROVENANCE_SOFTWARE_TEST = "software-test"

PQ_ALGORITHM_MLDSA65_V1 = "ml-dsa-65-v1"
PQ_ALGORITHM_SLHDSA128F_V1 = "slh-dsa-sha2-128f-v1"
PQ_ALGORITHM_SOFTWARE_MOCK_V1 = "software-mock-pq-v1"

LIMITS_PROVES = (
    "Crypto-agility and optional hybrid PQ signatures under approved, bounded "
    "conditions recorded in this receipt (named algorithm suite, classical "
    "and/or PQ signature blocks bound to the named certificate)."
)
LIMITS_DOES_NOT_PROVE = (
    "That the chosen post-quantum algorithm is unbreakable",
    "That key management or soft-key custody is sound",
    "That a scientific or engineering claim in the run is true",
)

_LIMITS_DOC = {
    "proves": LIMITS_PROVES,
    "does_not_prove": list(LIMITS_DOES_NOT_PROVE),
    "note": (
        "This sidecar is additive and does not redesign certificate.json or "
        "core signing schemas. Security depends on key management and the "
        "algorithms selected. A software-test mock is not a real ML-DSA or "
        "SLH-DSA result. RunSpecimen is tamper-evident provenance / "
        "attestation infrastructure, not an OS sandbox."
    ),
}


@dataclass(frozen=True)
class AlgorithmSuite:
    """Named algorithm suite describing classical + optional PQ components."""

    name: str
    classical: str | None  # "hmac" | "ed25519" | None
    pq: str | None  # "ml-dsa-65" | "slh-dsa-sha2-128f" | None
    description: str


ALGORITHM_SUITES: dict[str, AlgorithmSuite] = {
    SUITE_CLASSICAL_HMAC_V1: AlgorithmSuite(
        name=SUITE_CLASSICAL_HMAC_V1,
        classical=CLASSICAL_HMAC,
        pq=None,
        description="HMAC-SHA256 classical MAC only (stdlib)",
    ),
    SUITE_CLASSICAL_ED25519_V1: AlgorithmSuite(
        name=SUITE_CLASSICAL_ED25519_V1,
        classical=CLASSICAL_ED25519,
        pq=None,
        description="Ed25519 classical signature only (optional PyNaCl)",
    ),
    SUITE_HYBRID_HMAC_MLDSA65_V1: AlgorithmSuite(
        name=SUITE_HYBRID_HMAC_MLDSA65_V1,
        classical=CLASSICAL_HMAC,
        pq=PQ_MLDSA65,
        description="HMAC-SHA256 + ML-DSA-65 hybrid",
    ),
    SUITE_HYBRID_ED25519_MLDSA65_V1: AlgorithmSuite(
        name=SUITE_HYBRID_ED25519_MLDSA65_V1,
        classical=CLASSICAL_ED25519,
        pq=PQ_MLDSA65,
        description="Ed25519 + ML-DSA-65 hybrid",
    ),
    SUITE_PQ_MLDSA65_V1: AlgorithmSuite(
        name=SUITE_PQ_MLDSA65_V1,
        classical=None,
        pq=PQ_MLDSA65,
        description="ML-DSA-65 post-quantum signature only",
    ),
    SUITE_HYBRID_HMAC_SLHDSA128F_V1: AlgorithmSuite(
        name=SUITE_HYBRID_HMAC_SLHDSA128F_V1,
        classical=CLASSICAL_HMAC,
        pq=PQ_SLHDSA128F,
        description=(
            "HMAC-SHA256 + SLH-DSA-SHA2-128f hybrid (suite name reserved; "
            "no in-tree provider yet — fail closed)"
        ),
    ),
}


class HybridPQError(RunSpecimenError):
    """Hybrid / PQ sign or verify failed (fail-closed)."""


@dataclass(frozen=True)
class PQKeyPair:
    """Post-quantum key material (opaque bytes; hex at the document edge)."""

    key_id: str
    algorithm: str
    public_key: bytes
    private_key: bytes
    key_provenance: str


@dataclass(frozen=True)
class PQSignatureResult:
    """Result of a PQ sign operation."""

    algorithm: str
    key_id: str
    key_provenance: str
    public_key_hex: str
    signature_hex: str


class PQProvider(abc.ABC):
    """Pluggable post-quantum signature backend."""

    algorithm_id: str
    pq_family: str  # matches AlgorithmSuite.pq
    key_provenance: str

    @abc.abstractmethod
    def available(self) -> bool:
        """True when this backend can produce/verify real signatures now."""

    @abc.abstractmethod
    def unavailable_reason(self) -> str:
        """Human-readable reason when ``available()`` is false."""

    @abc.abstractmethod
    def generate_keypair(self, key_id: str) -> PQKeyPair:
        """Generate a new key pair. Must fail closed when unavailable."""

    @abc.abstractmethod
    def sign(self, message: bytes, key: PQKeyPair) -> PQSignatureResult:
        """Sign ``message``. Must fail closed when unavailable."""

    @abc.abstractmethod
    def verify(
        self,
        message: bytes,
        signature_hex: str,
        public_key_hex: str,
    ) -> bool:
        """Verify a signature. Must fail closed when unavailable (raise)."""


class UnavailablePQProvider(PQProvider):
    """Provider that always fails closed (missing library / reserved suite)."""

    def __init__(
        self,
        *,
        algorithm_id: str,
        pq_family: str,
        reason: str,
        key_provenance: str = PROVENANCE_MLDSA_SOFT,
    ) -> None:
        self.algorithm_id = algorithm_id
        self.pq_family = pq_family
        self.key_provenance = key_provenance
        self._reason = reason

    def available(self) -> bool:
        return False

    def unavailable_reason(self) -> str:
        return self._reason

    def generate_keypair(self, key_id: str) -> PQKeyPair:
        raise HybridPQError(self.unavailable_reason())

    def sign(self, message: bytes, key: PQKeyPair) -> PQSignatureResult:
        raise HybridPQError(self.unavailable_reason())

    def verify(
        self,
        message: bytes,
        signature_hex: str,
        public_key_hex: str,
    ) -> bool:
        raise HybridPQError(self.unavailable_reason())


class SoftwareMockPQProvider(PQProvider):
    """Test-only software HMAC stand-in for a PQ signature.

    Provenance is always ``software-test``. Algorithm id is
    ``software-mock-pq-v1``. Verify refuses this provenance unless
    ``allow_software_mock=True``. This is **not** ML-DSA or SLH-DSA and must
    never be labeled as a real post-quantum result.
    """

    algorithm_id = PQ_ALGORITHM_SOFTWARE_MOCK_V1
    pq_family = PQ_SOFTWARE_MOCK
    key_provenance = PROVENANCE_SOFTWARE_TEST

    def available(self) -> bool:
        return True

    def unavailable_reason(self) -> str:
        return ""

    def generate_keypair(self, key_id: str) -> PQKeyPair:
        validate_key_id(key_id)
        seed = secrets.token_bytes(32)
        # Derive a deterministic "public" token from the seed (not real PQ).
        public = hashlib.sha256(b"runspecimen-software-mock-pq-pub\0" + seed).digest()
        return PQKeyPair(
            key_id=key_id,
            algorithm=self.algorithm_id,
            public_key=public,
            private_key=seed,
            key_provenance=self.key_provenance,
        )

    def sign(self, message: bytes, key: PQKeyPair) -> PQSignatureResult:
        if key.algorithm != self.algorithm_id:
            raise HybridPQError(
                f"software mock key algorithm mismatch: {key.algorithm!r}"
            )
        if key.key_provenance != PROVENANCE_SOFTWARE_TEST:
            raise HybridPQError("software mock refuses non-test key provenance")
        mac = hmac.new(key.private_key, message, hashlib.sha256).hexdigest()
        return PQSignatureResult(
            algorithm=self.algorithm_id,
            key_id=key.key_id,
            key_provenance=PROVENANCE_SOFTWARE_TEST,
            public_key_hex=key.public_key.hex(),
            signature_hex=mac,
        )

    def verify(
        self,
        message: bytes,
        signature_hex: str,
        public_key_hex: str,
    ) -> bool:
        # Without the private seed we cannot recompute; mock verify in production
        # paths is refused at a higher layer. This method exists for in-process
        # tests that pass the key via provider.sign then re-check with the seed
        # held by the caller — callers should use verify_with_key.
        raise HybridPQError(
            "software-mock-pq verify requires verify_with_key (private seed); "
            "refusing public-only mock verify that could be forged"
        )

    def verify_with_key(
        self,
        message: bytes,
        signature_hex: str,
        key: PQKeyPair,
    ) -> bool:
        expected = hmac.new(key.private_key, message, hashlib.sha256).hexdigest()
        try:
            return hmac.compare_digest(expected, signature_hex)
        except (TypeError, ValueError):
            return False


class DilithiumPyPQProvider(PQProvider):
    """ML-DSA-65 via optional ``dilithium-py`` (``runspecimen[pq]``)."""

    algorithm_id = PQ_ALGORITHM_MLDSA65_V1
    pq_family = PQ_MLDSA65
    key_provenance = PROVENANCE_MLDSA_SOFT

    def __init__(self) -> None:
        self._impl = None
        self._import_error: str | None = None
        try:
            from dilithium_py.ml_dsa import ML_DSA_65  # type: ignore[import-untyped]

            self._impl = ML_DSA_65
        except ImportError as exc:
            self._import_error = str(exc)

    def available(self) -> bool:
        return self._impl is not None

    def unavailable_reason(self) -> str:
        if self._impl is not None:
            return ""
        detail = self._import_error or "dilithium-py is not installed"
        return (
            "ML-DSA-65 support requires the optional dependency dilithium-py. "
            "Install with: python3 -m pip install 'runspecimen[pq]'. "
            f"({detail}) Without a PQ backend, PQ verification fails closed — "
            "RunSpecimen will not silently downgrade or pretend a PQ signature "
            "was checked. See docs/PQ_HYBRID_RECEIPTS.md."
        )

    def _require(self) -> Any:
        if self._impl is None:
            raise HybridPQError(self.unavailable_reason())
        return self._impl

    def generate_keypair(self, key_id: str) -> PQKeyPair:
        validate_key_id(key_id)
        impl = self._require()
        pk, sk = impl.keygen()
        return PQKeyPair(
            key_id=key_id,
            algorithm=self.algorithm_id,
            public_key=bytes(pk),
            private_key=bytes(sk),
            key_provenance=self.key_provenance,
        )

    def sign(self, message: bytes, key: PQKeyPair) -> PQSignatureResult:
        impl = self._require()
        if key.algorithm != self.algorithm_id:
            raise HybridPQError(
                f"PQ key algorithm mismatch: expected {self.algorithm_id!r}, "
                f"got {key.algorithm!r}"
            )
        sig = impl.sign(key.private_key, message)
        return PQSignatureResult(
            algorithm=self.algorithm_id,
            key_id=key.key_id,
            key_provenance=self.key_provenance,
            public_key_hex=key.public_key.hex(),
            signature_hex=bytes(sig).hex(),
        )

    def verify(
        self,
        message: bytes,
        signature_hex: str,
        public_key_hex: str,
    ) -> bool:
        impl = self._require()
        try:
            sig = bytes.fromhex(signature_hex)
            pk = bytes.fromhex(public_key_hex)
        except ValueError as exc:
            raise HybridPQError(f"invalid PQ hex encoding: {exc}") from exc
        try:
            return bool(impl.verify(pk, message, sig))
        except Exception as exc:  # noqa: BLE001 — any crypto failure is verify-false / refuse
            raise HybridPQError(f"ML-DSA-65 verify failed: {exc}") from exc


def require_pq_mldsa65() -> DilithiumPyPQProvider:
    """Return an available ML-DSA-65 provider or raise HybridPQError."""
    provider = DilithiumPyPQProvider()
    if not provider.available():
        raise HybridPQError(provider.unavailable_reason())
    return provider


def resolve_pq_provider(
    suite: AlgorithmSuite,
    *,
    allow_software_mock: bool = False,
    mock_provider: SoftwareMockPQProvider | None = None,
) -> PQProvider:
    """Select a PQ provider for ``suite.pq``. Fail closed when missing."""
    if suite.pq is None:
        raise HybridPQError(f"suite {suite.name!r} has no PQ component")
    if suite.pq == PQ_SOFTWARE_MOCK:
        if not allow_software_mock:
            raise HybridPQError(
                "software-mock-pq requires allow_software_mock "
                "(test-only; never a real PQ result)"
            )
        return mock_provider or SoftwareMockPQProvider()
    if suite.pq == PQ_MLDSA65:
        if allow_software_mock:
            # Explicit test-only path. Receipt records software-test provenance
            # and must never be reported as a real ML-DSA verification result.
            return mock_provider or SoftwareMockPQProvider()
        real = DilithiumPyPQProvider()
        if real.available():
            return real
        return UnavailablePQProvider(
            algorithm_id=PQ_ALGORITHM_MLDSA65_V1,
            pq_family=PQ_MLDSA65,
            reason=real.unavailable_reason(),
        )
    if suite.pq == PQ_SLHDSA128F:
        return UnavailablePQProvider(
            algorithm_id=PQ_ALGORITHM_SLHDSA128F_V1,
            pq_family=PQ_SLHDSA128F,
            reason=(
                f"suite {suite.name!r} names SLH-DSA-SHA2-128f for crypto-agility, "
                "but no in-tree SLH-DSA provider is shipped yet. PQ sign/verify "
                "for this suite fails closed (no silent downgrade). See "
                "docs/PQ_HYBRID_RECEIPTS.md."
            ),
        )
    return UnavailablePQProvider(
        algorithm_id=f"unknown-{suite.pq}",
        pq_family=suite.pq,
        reason=f"unsupported PQ family in suite {suite.name!r}: {suite.pq!r}",
    )


def get_suite(name: str) -> AlgorithmSuite:
    suite = ALGORITHM_SUITES.get(name)
    if suite is None:
        supported = ", ".join(sorted(ALGORITHM_SUITES))
        raise HybridPQError(
            f"unsupported algorithm suite: {name!r} (supported: {supported}; "
            "see docs/PQ_HYBRID_RECEIPTS.md)"
        )
    return suite


def list_algorithm_suites() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name in sorted(ALGORITHM_SUITES):
        suite = ALGORITHM_SUITES[name]
        pq_status = "none"
        if suite.pq == PQ_MLDSA65:
            pq_status = (
                "available"
                if DilithiumPyPQProvider().available()
                else "unavailable-fail-closed"
            )
        elif suite.pq == PQ_SLHDSA128F:
            pq_status = "reserved-fail-closed"
        elif suite.pq is not None:
            pq_status = "unsupported-fail-closed"
        rows.append(
            {
                "suite": suite.name,
                "classical": suite.classical,
                "pq": suite.pq,
                "pq_provider_status": pq_status,
                "description": suite.description,
            }
        )
    return rows


def _message_for_certificate(certificate: dict[str, Any]) -> bytes:
    ok, msg = validate_certificate_schema(certificate)
    if not ok:
        raise HybridPQError(f"certificate validation failed: {msg}")
    return canonical_json_bytes(certificate)


def _classical_sign_hmac(
    message: bytes,
    key: SigningKey,
) -> dict[str, Any]:
    return {
        "scheme": CLASSICAL_HMAC,
        "algorithm": key.algorithm,
        "key_id": key.key_id,
        "key_provenance": PROVENANCE_HMAC_LOCAL,
        "signature": key.sign(message),
        "public_key": None,
    }


def _classical_verify_hmac(
    message: bytes,
    block: dict[str, Any],
    key: SigningKey,
) -> None:
    if block.get("scheme") != CLASSICAL_HMAC:
        raise HybridPQError("classical block is not hmac")
    if block.get("key_id") != key.key_id:
        raise HybridPQError(
            f"classical key_id mismatch: expected {key.key_id}, got {block.get('key_id')}"
        )
    if block.get("algorithm") != key.algorithm:
        raise HybridPQError(
            f"classical algorithm mismatch: expected {key.algorithm}, "
            f"got {block.get('algorithm')}"
        )
    if not key.verify(message, str(block.get("signature") or "")):
        raise HybridPQError("classical HMAC verification failed")


def _classical_sign_ed25519(
    message: bytes,
    key_id: str,
    *,
    workspace: Path | None = None,
    pair: Any | None = None,
) -> dict[str, Any]:
    from runspecimen.pubkey import Ed25519KeyPair, load_ed25519_keypair, require_ed25519

    require_ed25519()
    if pair is None:
        if workspace is None:
            raise HybridPQError("Ed25519 classical sign requires workspace or pair")
        pair = load_ed25519_keypair(workspace, key_id)
    if not isinstance(pair, Ed25519KeyPair):
        raise HybridPQError("invalid Ed25519 key pair")
    if pair.key_id != key_id:
        raise HybridPQError("Ed25519 key_id mismatch")
    return {
        "scheme": CLASSICAL_ED25519,
        "algorithm": pair.algorithm,
        "key_id": pair.key_id,
        "key_provenance": PROVENANCE_ED25519_SOFT,
        "signature": pair.sign(message),
        "public_key": pair.public_hex(),
    }


def _classical_verify_ed25519(
    message: bytes,
    block: dict[str, Any],
    *,
    public_key_hex: str | None = None,
    allow_embedded: bool = False,
) -> bool:
    """Verify Ed25519 classical block.

    Returns ``True`` when an external trust anchor was used (authenticated),
    ``False`` when only the receipt-embedded public key was checked
    (consistency-only). Raises on crypto failure or missing trust material.
    """
    from runspecimen.pubkey import require_ed25519

    nacl_signing = require_ed25519()
    if block.get("scheme") != CLASSICAL_ED25519:
        raise HybridPQError("classical block is not ed25519")
    trusted = False
    if public_key_hex:
        trust = public_key_hex
        trusted = True
        embedded = block.get("public_key")
        if embedded and str(embedded).lower() != str(public_key_hex).lower():
            raise HybridPQError(
                "trusted Ed25519 public key does not match receipt public_key"
            )
    elif allow_embedded and block.get("public_key"):
        trust = block.get("public_key")
        trusted = False
    else:
        raise HybridPQError(
            "Ed25519 classical verify requires an externally trusted public key "
            "(--ed25519-public-key); receipt-embedded keys alone are consistency-only"
        )
    try:
        vk = nacl_signing.VerifyKey(bytes.fromhex(str(trust)))
        vk.verify(message, bytes.fromhex(str(block.get("signature") or "")))
    except Exception as exc:  # noqa: BLE001 — any crypto failure is classical verify failure
        raise HybridPQError(f"classical Ed25519 verification failed: {exc}") from exc
    return trusted


def _pq_keys_dir(workspace: Path) -> Path:
    return resolve_workspace(workspace) / ".runspecimen" / "keys"


def save_pq_keypair(workspace: Path, key: PQKeyPair) -> tuple[Path, Path]:
    """Persist PQ private/public hex files (0600 / 0644)."""
    validate_key_id(key.key_id)
    workspace = resolve_workspace(workspace)
    kdir = _pq_keys_dir(workspace)
    ensure_dir(kdir)
    priv = kdir / f"{key.key_id}.pq.priv"
    pub = kdir / f"{key.key_id}.pq.pub"
    if priv.exists() or pub.exists():
        raise HybridPQError(f"PQ key {key.key_id!r} already exists")
    meta_priv = {
        "key_id": key.key_id,
        "algorithm": key.algorithm,
        "key_provenance": key.key_provenance,
        "private_key_hex": key.private_key.hex(),
        "public_key_hex": key.public_key.hex(),
    }
    meta_pub = {
        "key_id": key.key_id,
        "algorithm": key.algorithm,
        "key_provenance": key.key_provenance,
        "public_key_hex": key.public_key.hex(),
    }
    atomic_write_json(priv, meta_priv)
    priv.chmod(0o600)
    atomic_write_json(pub, meta_pub)
    pub.chmod(0o644)
    return priv, pub


def load_pq_keypair(workspace: Path, key_id: str) -> PQKeyPair:
    validate_key_id(key_id)
    workspace = resolve_workspace(workspace)
    priv_path = _pq_keys_dir(workspace) / f"{key_id}.pq.priv"
    if not priv_path.is_file():
        raise HybridPQError(f"PQ private key not found: {key_id}")
    data = read_json(priv_path)
    if data.get("key_id") != key_id:
        raise HybridPQError("PQ key file key_id mismatch")
    try:
        return PQKeyPair(
            key_id=key_id,
            algorithm=str(data["algorithm"]),
            public_key=bytes.fromhex(str(data["public_key_hex"])),
            private_key=bytes.fromhex(str(data["private_key_hex"])),
            key_provenance=str(data.get("key_provenance") or PROVENANCE_MLDSA_SOFT),
        )
    except (KeyError, ValueError) as exc:
        raise HybridPQError(f"invalid PQ key file: {exc}") from exc


def load_pq_public_key(path: Path) -> dict[str, str]:
    data = read_json(path)
    if "public_key_hex" not in data:
        # Allow bare hex file like Ed25519 export.
        raw = path.read_text(encoding="utf-8").strip()
        if all(c in "0123456789abcdefABCDEF" for c in raw) and len(raw) >= 64:
            return {
                "key_id": "external",
                "algorithm": PQ_ALGORITHM_MLDSA65_V1,
                "key_provenance": PROVENANCE_MLDSA_SOFT,
                "public_key_hex": raw.lower(),
            }
        raise HybridPQError(f"PQ public key missing public_key_hex: {path}")
    return {
        "key_id": str(data.get("key_id") or "external"),
        "algorithm": str(data.get("algorithm") or PQ_ALGORITHM_MLDSA65_V1),
        "key_provenance": str(data.get("key_provenance") or PROVENANCE_MLDSA_SOFT),
        "public_key_hex": str(data["public_key_hex"]).lower(),
    }


def keygen_hybrid(
    workspace: Path,
    *,
    suite_name: str,
    classical_key_id: str | None = None,
    pq_key_id: str | None = None,
    allow_software_mock: bool = False,
    mock_provider: SoftwareMockPQProvider | None = None,
) -> dict[str, Any]:
    """Generate classical and/or PQ keys for a suite."""
    suite = get_suite(suite_name)
    workspace = resolve_workspace(workspace)
    result: dict[str, Any] = {
        "ok": True,
        "suite": suite.name,
        "classical": None,
        "pq": None,
        "limits": dict(_LIMITS_DOC),
        "engine_version": __version__,
    }
    if suite.classical == CLASSICAL_HMAC:
        from runspecimen.signing import save_signing_key

        kid = classical_key_id or "hybrid-hmac"
        validate_key_id(kid)
        key = SigningKey.generate(key_id=kid)
        path = save_signing_key(workspace, key)
        result["classical"] = {
            "scheme": CLASSICAL_HMAC,
            "key_id": key.key_id,
            "path": str(path),
            "algorithm": key.algorithm,
        }
    elif suite.classical == CLASSICAL_ED25519:
        from runspecimen.pubkey import Ed25519KeyPair, save_ed25519_keypair

        kid = classical_key_id or "hybrid-ed25519"
        validate_key_id(kid)
        pair = Ed25519KeyPair.generate(key_id=kid)
        priv, pub = save_ed25519_keypair(workspace, pair)
        result["classical"] = {
            "scheme": CLASSICAL_ED25519,
            "key_id": pair.key_id,
            "private_path": str(priv),
            "public_path": str(pub),
            "algorithm": pair.algorithm,
        }
    if suite.pq is not None:
        provider = resolve_pq_provider(
            suite,
            allow_software_mock=allow_software_mock,
            mock_provider=mock_provider,
        )
        if not provider.available():
            raise HybridPQError(provider.unavailable_reason())
        kid = pq_key_id or "hybrid-pq"
        validate_key_id(kid)
        pq_key = provider.generate_keypair(kid)
        priv, pub = save_pq_keypair(workspace, pq_key)
        result["pq"] = {
            "family": suite.pq if not allow_software_mock or provider.algorithm_id != PQ_ALGORITHM_SOFTWARE_MOCK_V1 else PQ_SOFTWARE_MOCK,
            "key_id": pq_key.key_id,
            "algorithm": pq_key.algorithm,
            "key_provenance": pq_key.key_provenance,
            "private_path": str(priv),
            "public_path": str(pub),
        }
        if pq_key.key_provenance == PROVENANCE_SOFTWARE_TEST:
            result["pq"]["warning"] = (
                "software-test mock key — not a real ML-DSA/SLH-DSA key"
            )
    return result


def build_hybrid_receipt(
    *,
    certificate: dict[str, Any],
    suite_name: str,
    mode: SignMode,
    classical_block: dict[str, Any] | None,
    pq_block: dict[str, Any] | None,
) -> dict[str, Any]:
    suite = get_suite(suite_name)
    if mode == "classical":
        if classical_block is None:
            raise HybridPQError("classical mode requires a classical signature block")
        if suite.classical is None:
            raise HybridPQError(f"suite {suite.name!r} has no classical component")
    elif mode == "pq":
        if pq_block is None:
            raise HybridPQError("pq mode requires a PQ signature block")
        if suite.pq is None:
            raise HybridPQError(f"suite {suite.name!r} has no PQ component")
    elif mode == "hybrid":
        if classical_block is None or pq_block is None:
            raise HybridPQError("hybrid mode requires both classical and PQ blocks")
        if suite.classical is None or suite.pq is None:
            raise HybridPQError(f"suite {suite.name!r} is not a hybrid suite")
    else:
        raise HybridPQError(f"unsupported sign mode: {mode!r}")

    doc: dict[str, Any] = {
        "schema_kind": HYBRID_SIGNATURE_SCHEMA_KIND,
        "schema_version": CURRENT_HYBRID_SIGNATURE_SCHEMA_VERSION,
        "kind": HYBRID_SIGNATURE_SCHEMA_KIND,
        "issued_at": utc_now_iso(),
        "engine_version": __version__,
        "algorithm_suite": suite.name,
        "sign_mode": mode,
        "limits": dict(_LIMITS_DOC),
        "certificate": certificate,
        "certificate_id": certificate.get("certificate_id"),
        "classical_signature": classical_block,
        "pq_signature": pq_block,
    }
    return bind_artifact_digest(doc)


def sign_hybrid_receipt(
    *,
    certificate: dict[str, Any],
    suite_name: str,
    mode: SignMode = "hybrid",
    classical_key: SigningKey | None = None,
    classical_ed25519_pair: Any | None = None,
    classical_key_id: str | None = None,
    workspace: Path | None = None,
    pq_key: PQKeyPair | None = None,
    pq_key_id: str | None = None,
    allow_software_mock: bool = False,
    mock_provider: SoftwareMockPQProvider | None = None,
) -> dict[str, Any]:
    """Sign a certificate under the named suite and mode; return the sidecar doc."""
    suite = get_suite(suite_name)
    message = _message_for_certificate(certificate)
    classical_block: dict[str, Any] | None = None
    pq_block: dict[str, Any] | None = None

    need_classical = mode in ("classical", "hybrid")
    need_pq = mode in ("pq", "hybrid")

    if need_classical:
        if suite.classical is None:
            raise HybridPQError(
                f"mode {mode!r} needs classical but suite {suite.name!r} has none"
            )
        if suite.classical == CLASSICAL_HMAC:
            key = classical_key
            if key is None:
                if workspace is None or classical_key_id is None:
                    raise HybridPQError("HMAC classical sign needs key or workspace+key_id")
                from runspecimen.signing import load_signing_key

                key = load_signing_key(workspace, classical_key_id)
            classical_block = _classical_sign_hmac(message, key)
        elif suite.classical == CLASSICAL_ED25519:
            kid = classical_key_id or (
                classical_ed25519_pair.key_id if classical_ed25519_pair is not None else None
            )
            if kid is None:
                raise HybridPQError("Ed25519 classical sign needs classical_key_id")
            classical_block = _classical_sign_ed25519(
                message,
                kid,
                workspace=workspace,
                pair=classical_ed25519_pair,
            )
        else:
            raise HybridPQError(f"unsupported classical scheme: {suite.classical!r}")

    if need_pq:
        if suite.pq is None:
            raise HybridPQError(
                f"mode {mode!r} needs PQ but suite {suite.name!r} has none"
            )
        provider = resolve_pq_provider(
            suite,
            allow_software_mock=allow_software_mock,
            mock_provider=mock_provider,
        )
        if not provider.available():
            raise HybridPQError(provider.unavailable_reason())
        key = pq_key
        if key is None:
            if workspace is None or pq_key_id is None:
                raise HybridPQError("PQ sign needs pq_key or workspace+pq_key_id")
            key = load_pq_keypair(workspace, pq_key_id)
        # When using software mock provider with a real-looking suite for
        # structure tests, re-wrap key algorithm if needed.
        if isinstance(provider, SoftwareMockPQProvider) and key.algorithm != provider.algorithm_id:
            if not allow_software_mock:
                raise HybridPQError("PQ key is not a software-mock key")
            # Refuse to silently treat a real key as mock.
            raise HybridPQError(
                "software-mock provider cannot sign with a non-mock PQ key"
            )
        signed = provider.sign(message, key)
        pq_block = {
            "scheme": "pq",
            "family": (
                PQ_SOFTWARE_MOCK
                if signed.key_provenance == PROVENANCE_SOFTWARE_TEST
                else suite.pq
            ),
            "algorithm": signed.algorithm,
            "key_id": signed.key_id,
            "key_provenance": signed.key_provenance,
            "public_key": signed.public_key_hex,
            "signature": signed.signature_hex,
        }

    return build_hybrid_receipt(
        certificate=certificate,
        suite_name=suite.name,
        mode=mode,
        classical_block=classical_block,
        pq_block=pq_block,
    )


def emit_hybrid_receipt(
    *,
    workspace: Path,
    certificate: dict[str, Any],
    suite_name: str,
    mode: SignMode = "hybrid",
    classical_key_id: str | None = None,
    pq_key_id: str | None = None,
    output: Path | None = None,
    allow_software_mock: bool = False,
    mock_provider: SoftwareMockPQProvider | None = None,
) -> dict[str, Any]:
    """Sign and write ``hybrid_signature_receipt.json``."""
    workspace = resolve_workspace(workspace)
    receipt = sign_hybrid_receipt(
        certificate=certificate,
        suite_name=suite_name,
        mode=mode,
        classical_key_id=classical_key_id,
        workspace=workspace,
        pq_key_id=pq_key_id,
        allow_software_mock=allow_software_mock,
        mock_provider=mock_provider,
    )
    if output is None:
        output = workspace / ".runspecimen" / HYBRID_SIGNATURE_RECEIPT_FILENAME
        # Prefer next to certificate when campaign/run known.
        campaign_id = certificate.get("campaign_id")
        run_id = certificate.get("run_id")
        if isinstance(campaign_id, str) and isinstance(run_id, str):
            from runspecimen.paths import run_state_dir

            output = run_state_dir(workspace, campaign_id, run_id) / HYBRID_SIGNATURE_RECEIPT_FILENAME
    output = output.resolve()
    try:
        output.relative_to(workspace)
    except ValueError as exc:
        raise HybridPQError("--out must be inside the workspace") from exc
    ensure_dir(output.parent)
    atomic_write_json(output, receipt)
    return {
        "ok": True,
        "path": str(output),
        "receipt": receipt,
        "algorithm_suite": receipt["algorithm_suite"],
        "sign_mode": receipt["sign_mode"],
        "artifact_digest": receipt["artifact_digest"],
        "limits": receipt["limits"],
        "note": (
            "Hybrid signature receipt written. Provides crypto-agility and "
            "optional hybrid PQ signatures under approved, bounded conditions; "
            "does not prove the chosen PQ algorithm is unbreakable. Security "
            "depends on key management and the algorithms selected."
        ),
    }


def load_hybrid_receipt(path: Path) -> dict[str, Any]:
    doc = read_json(path)
    assert_schema_kind(doc.get("schema_kind"), expected=HYBRID_SIGNATURE_SCHEMA_KIND)
    assert_artifact_version(doc.get("schema_version"))
    verify_artifact_digest(doc)
    return doc


def verify_hybrid_receipt(
    *,
    receipt: dict[str, Any] | None = None,
    receipt_path: Path | None = None,
    mode: VerifyMode = "hybrid",
    classical_hmac_key: SigningKey | None = None,
    classical_ed25519_public_key_hex: str | None = None,
    pq_public_key_hex: str | None = None,
    pq_mock_key: PQKeyPair | None = None,
    allow_software_mock: bool = False,
    mock_provider: SoftwareMockPQProvider | None = None,
    require_pq: bool | None = None,
) -> dict[str, Any]:
    """Verify classical and/or PQ blocks according to ``mode``.

    Fail-closed rules:
    - Unknown suite / schema / mode → refuse.
    - Suite classical/PQ components must match signature blocks present.
    - A hybrid suite must not authenticate as classical-only HMAC/Ed25519.
    - ``mode=pq`` or ``mode=hybrid`` (or ``require_pq=True``) with missing PQ
      backend → refuse (no silent classical-only success).
    - Software-test PQ provenance refused unless ``allow_software_mock``.
    - Authenticated ``ok: true`` requires external trust inputs for Ed25519/PQ
      (receipt-embedded keys alone yield consistency-only, ``ok: false``).
    """
    if mode not in ("classical", "pq", "hybrid"):
        raise HybridPQError(
            f"unknown verify mode: {mode!r} (expected classical|pq|hybrid); fail closed"
        )

    if receipt is None:
        if receipt_path is None:
            raise HybridPQError("verify needs receipt or receipt_path")
        receipt = load_hybrid_receipt(receipt_path)
    else:
        assert_schema_kind(receipt.get("schema_kind"), expected=HYBRID_SIGNATURE_SCHEMA_KIND)
        assert_artifact_version(receipt.get("schema_version"))
        verify_artifact_digest(receipt)

    suite = get_suite(str(receipt.get("algorithm_suite") or ""))
    certificate = receipt.get("certificate")
    if not isinstance(certificate, dict):
        raise HybridPQError("hybrid receipt missing certificate object")
    message = _message_for_certificate(certificate)

    sign_mode = receipt.get("sign_mode")
    if sign_mode is not None and sign_mode not in ("classical", "pq", "hybrid"):
        raise HybridPQError(f"receipt has unknown sign_mode: {sign_mode!r}")

    # A suite that includes PQ must not authenticate under classical-only mode.
    if suite.pq is not None and mode == "classical":
        raise HybridPQError(
            f"suite {suite.name!r} includes a PQ component; classical-only verify "
            "is refused (would report ok without checking the PQ block). Use "
            "mode=hybrid or mode=pq."
        )
    if suite.classical is None and mode == "classical":
        raise HybridPQError(
            f"suite {suite.name!r} has no classical component; classical verify refused"
        )
    if suite.pq is None and mode == "pq":
        raise HybridPQError(
            f"suite {suite.name!r} has no PQ component; pq verify refused"
        )
    if suite.classical is None and mode == "hybrid":
        raise HybridPQError(
            f"suite {suite.name!r} has no classical component; hybrid verify refused"
        )
    if suite.pq is None and mode == "hybrid":
        raise HybridPQError(
            f"suite {suite.name!r} has no PQ component; hybrid verify refused "
            "(use mode=classical for classical-only suites)"
        )

    if require_pq is None:
        require_pq = mode in ("pq", "hybrid")

    classical_block = receipt.get("classical_signature")
    pq_block = receipt.get("pq_signature")

    classical_checked = False
    classical_ok = False
    classical_trusted = False
    pq_checked = False
    pq_ok = False
    pq_trusted = False
    pq_status = "not_requested"
    status = "authenticated"

    if mode in ("classical", "hybrid"):
        if not isinstance(classical_block, dict):
            raise HybridPQError("receipt missing classical_signature block")
        scheme = classical_block.get("scheme")
        if suite.classical is not None and scheme != suite.classical:
            raise HybridPQError(
                f"classical scheme {scheme!r} does not match suite "
                f"{suite.name!r} classical={suite.classical!r}"
            )
        if scheme == CLASSICAL_HMAC:
            if classical_hmac_key is None:
                raise HybridPQError(
                    "classical HMAC verify requires classical_hmac_key "
                    "(workspace key material)"
                )
            _classical_verify_hmac(message, classical_block, classical_hmac_key)
            classical_checked = True
            classical_ok = True
            classical_trusted = True  # HMAC key is always an external trust input
        elif scheme == CLASSICAL_ED25519:
            # Authenticated path requires external pubkey; otherwise try
            # consistency-only against the embedded key and refuse ok:true.
            if classical_ed25519_public_key_hex:
                classical_trusted = _classical_verify_ed25519(
                    message,
                    classical_block,
                    public_key_hex=classical_ed25519_public_key_hex,
                )
                classical_checked = True
                classical_ok = True
            else:
                classical_trusted = _classical_verify_ed25519(
                    message,
                    classical_block,
                    public_key_hex=None,
                    allow_embedded=True,
                )
                classical_checked = True
                classical_ok = True
                status = "consistency_only"
        else:
            raise HybridPQError(f"unsupported classical scheme in receipt: {scheme!r}")

    if mode in ("pq", "hybrid") or require_pq:
        if not isinstance(pq_block, dict):
            raise HybridPQError("receipt missing pq_signature block")
        provenance = str(pq_block.get("key_provenance") or "")
        algorithm = str(pq_block.get("algorithm") or "")
        family = str(pq_block.get("family") or "")
        software_mock_block = (
            provenance == PROVENANCE_SOFTWARE_TEST
            or algorithm == PQ_ALGORITHM_SOFTWARE_MOCK_V1
            or family == PQ_SOFTWARE_MOCK
        )
        # Refuse software-mock provenance before suite/family checks so the
        # failure reason stays "software-test", not a misleading family mismatch.
        if software_mock_block and not allow_software_mock:
            raise HybridPQError(
                "PQ block has software-test / software-mock-pq provenance; "
                "refusing (not a real ML-DSA/SLH-DSA result). Pass "
                "allow_software_mock only in tests."
            )
        if suite.pq is not None and family and family != suite.pq:
            # Software-mock receipts may claim family software-mock-pq under a
            # real suite name only when allow_software_mock is set.
            if not (allow_software_mock and software_mock_block and family == PQ_SOFTWARE_MOCK):
                raise HybridPQError(
                    f"PQ family {family!r} does not match suite "
                    f"{suite.name!r} pq={suite.pq!r}"
                )
        if provenance == PROVENANCE_SOFTWARE_TEST or algorithm == PQ_ALGORITHM_SOFTWARE_MOCK_V1:
            if not allow_software_mock:
                raise HybridPQError(
                    "PQ block has software-test / software-mock-pq provenance; "
                    "refusing (not a real ML-DSA/SLH-DSA result). Pass "
                    "allow_software_mock only in tests."
                )
            provider: PQProvider = mock_provider or SoftwareMockPQProvider()
            if not isinstance(provider, SoftwareMockPQProvider):
                raise HybridPQError("software-mock receipt requires SoftwareMockPQProvider")
            if pq_mock_key is None:
                raise HybridPQError(
                    "software-mock PQ verify requires the mock private key "
                    "(public-only mock verify is refused)"
                )
            if not provider.verify_with_key(
                message,
                str(pq_block.get("signature") or ""),
                pq_mock_key,
            ):
                raise HybridPQError("software-mock PQ verification failed")
            # Compare public key binding when present.
            if pq_block.get("public_key") and pq_block["public_key"] != pq_mock_key.public_key.hex():
                raise HybridPQError("software-mock PQ public key mismatch")
            pq_checked = True
            pq_ok = True
            pq_trusted = True  # mock private key is an explicit trust input
            pq_status = "software-mock-verified"
        else:
            # Real PQ path — never silently skip.
            provider = resolve_pq_provider(suite, allow_software_mock=False)
            if not provider.available():
                raise HybridPQError(
                    "PQ verification requested but PQ backend is unavailable "
                    f"(fail closed): {provider.unavailable_reason()}"
                )
            if not pq_public_key_hex:
                # Consistency-only against embedded key — not authenticated.
                trust_hex = pq_block.get("public_key")
                if not trust_hex:
                    raise HybridPQError(
                        "PQ verify requires an externally trusted public key "
                        "(--pq-public-key); receipt-embedded keys alone are "
                        "consistency-only and no embedded key is present"
                    )
                if algorithm != provider.algorithm_id:
                    raise HybridPQError(
                        f"PQ algorithm mismatch: provider {provider.algorithm_id!r}, "
                        f"receipt {algorithm!r}"
                    )
                if not provider.verify(
                    message,
                    str(pq_block.get("signature") or ""),
                    str(trust_hex),
                ):
                    raise HybridPQError("PQ signature verification failed")
                pq_checked = True
                pq_ok = True
                pq_trusted = False
                pq_status = "consistency_only"
                status = "consistency_only"
            else:
                if pq_block.get("public_key") and (
                    pq_public_key_hex.lower() != str(pq_block["public_key"]).lower()
                ):
                    raise HybridPQError(
                        "trusted PQ public key does not match receipt public_key"
                    )
                if algorithm != provider.algorithm_id:
                    raise HybridPQError(
                        f"PQ algorithm mismatch: provider {provider.algorithm_id!r}, "
                        f"receipt {algorithm!r}"
                    )
                if not provider.verify(
                    message,
                    str(pq_block.get("signature") or ""),
                    str(pq_public_key_hex),
                ):
                    raise HybridPQError("PQ signature verification failed")
                pq_checked = True
                pq_ok = True
                pq_trusted = True
                pq_status = "pq-verified"
    elif mode == "classical":
        pq_status = "absent"

    crypto_ok = True
    if mode in ("classical", "hybrid") and not (classical_checked and classical_ok):
        crypto_ok = False
    if mode in ("pq", "hybrid") and not (pq_checked and pq_ok):
        crypto_ok = False
    if require_pq and not (pq_checked and pq_ok):
        crypto_ok = False

    if not crypto_ok:
        raise HybridPQError("hybrid signature verification failed")

    # Authenticated success requires external trust for every checked block.
    authenticated = True
    if mode in ("classical", "hybrid") and classical_checked and not classical_trusted:
        authenticated = False
    if mode in ("pq", "hybrid") and pq_checked and not pq_trusted:
        authenticated = False

    if not authenticated:
        status = "consistency_only"
        return {
            "ok": False,
            "status": status,
            "algorithm_suite": suite.name,
            "verify_mode": mode,
            "classical_checked": classical_checked,
            "classical_ok": classical_ok,
            "classical_trusted": classical_trusted,
            "pq_checked": pq_checked,
            "pq_ok": pq_ok,
            "pq_trusted": pq_trusted,
            "pq_status": pq_status,
            "artifact_digest": receipt.get("artifact_digest"),
            "certificate_id": receipt.get("certificate_id"),
            "limits": receipt.get("limits") or dict(_LIMITS_DOC),
            "note": (
                "Crypto consistency checked against receipt-embedded keys only; "
                "not authenticated. Supply external classical/PQ trust inputs "
                "(--ed25519-public-key / --pq-public-key / workspace HMAC key) "
                "for authenticated verification. Not an OS sandbox."
            ),
        }

    return {
        "ok": True,
        "status": "authenticated",
        "algorithm_suite": suite.name,
        "verify_mode": mode,
        "classical_checked": classical_checked,
        "classical_ok": classical_ok,
        "classical_trusted": classical_trusted,
        "pq_checked": pq_checked,
        "pq_ok": pq_ok,
        "pq_trusted": pq_trusted,
        "pq_status": pq_status,
        "artifact_digest": receipt.get("artifact_digest"),
        "certificate_id": receipt.get("certificate_id"),
        "limits": receipt.get("limits") or dict(_LIMITS_DOC),
        "note": (
            "Verified under approved, bounded conditions for the requested mode. "
            "Provides crypto-agility and optional hybrid PQ signatures; does not "
            "prove the chosen PQ algorithm is unbreakable. Security depends on "
            "key management and the algorithms selected. Not an OS sandbox."
        ),
    }


def show_hybrid_receipt(path: Path) -> dict[str, Any]:
    receipt = load_hybrid_receipt(path)
    return {
        "ok": True,
        "path": str(path),
        "algorithm_suite": receipt.get("algorithm_suite"),
        "sign_mode": receipt.get("sign_mode"),
        "certificate_id": receipt.get("certificate_id"),
        "artifact_digest": receipt.get("artifact_digest"),
        "classical_signature": receipt.get("classical_signature"),
        "pq_signature": {
            k: v
            for k, v in (receipt.get("pq_signature") or {}).items()
            if k != "signature"
        }
        if isinstance(receipt.get("pq_signature"), dict)
        else receipt.get("pq_signature"),
        "limits": receipt.get("limits"),
        "note": "show prints recorded fields; it is not live verify.",
    }


# Re-export SigningError alias used by optional Ed25519 import failures.
__all__ = [
    "ALGORITHM_SUITES",
    "HYBRID_SIGNATURE_SCHEMA_KIND",
    "HybridPQError",
    "SoftwareMockPQProvider",
    "DilithiumPyPQProvider",
    "emit_hybrid_receipt",
    "keygen_hybrid",
    "list_algorithm_suites",
    "require_pq_mldsa65",
    "sign_hybrid_receipt",
    "verify_hybrid_receipt",
    "show_hybrid_receipt",
    "SigningError",
]
