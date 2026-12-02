"""Open attestation export using in-toto Statement v1 in DSSE envelope.

Emits a standard in-toto Statement with a RunSpecimen predicate, wrapped
in a DSSE (Dead Simple Signing Envelope) for verification with standard
in-toto/DSSE tooling.

Optionally anchors the attestation with:
- RFC 3161 timestamp from a TSA (network required)
- Rekor transparency-log entry (network required)

Anchoring is opt-in and offline-friendly: without network flags, the
attestation is still valid and verifiable locally.

Trust model
-----------
If the agent and the signing key run on the same machine under the same user,
the attestation is self-description: the agent could fabricate it. State this
clearly in tooling and documentation. This is evidence, not proof.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from runspecimen.atomic import atomic_write_json, read_json
from runspecimen.certificate import load_certificate, verify_run_receipt
from runspecimen.contract import Contract, load_contract
from runspecimen.errors import CertificateError, RunSpecimenError
from runspecimen.hashutil import canonical_json_bytes, sha256_bytes, sha256_file
from runspecimen.paths import ensure_dir, resolve_workspace, run_state_dir
from runspecimen.state import load_state

INTOTO_STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
DSSE_PAYLOAD_TYPE = "application/vnd.in-toto+json"
RUNSPECIMEN_PREDICATE_TYPE = "https://runspecimen.dev/attestation/v1"

ATTESTATION_FILENAME = "attestation.intoto.json"
ANCHORING_FILENAME = "attestation.anchoring.json"

_SELF_DESCRIPTION_NOTICE = (
    "If the signing key is accessible to the same user/agent that ran the workload, "
    "this attestation is self-description, not independent proof. "
    "Treat it as evidence for audit trails, not as absolute non-repudiation."
)


class AttestationError(RunSpecimenError):
    """Error during attestation generation or verification."""

    pass


@dataclass(frozen=True)
class RunSpecimenPredicate:
    """RunSpecimen-specific predicate for in-toto Statement."""

    contract_hash: str
    approver: dict[str, Any] | None
    lease_id: str | None
    isolation: dict[str, Any] | None
    runtime: dict[str, Any]
    certificate_id: str
    campaign_id: str
    run_id: str
    issued_at: str
    exit_code: int | None
    run_result: str | None
    source_hash: str
    output_digests: dict[str, str]
    policy: dict[str, Any] | None
    confirm_channel: str | None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "certificate_id": self.certificate_id,
            "campaign_id": self.campaign_id,
            "run_id": self.run_id,
            "contract_hash": self.contract_hash,
            "source_hash": self.source_hash,
            "issued_at": self.issued_at,
            "runtime": self.runtime,
            "output_digests": self.output_digests,
        }
        if self.approver is not None:
            d["approver"] = self.approver
        if self.lease_id is not None:
            d["lease_id"] = self.lease_id
        if self.isolation is not None:
            d["isolation"] = self.isolation
        if self.exit_code is not None:
            d["exit_code"] = self.exit_code
        if self.run_result is not None:
            d["run_result"] = self.run_result
        if self.policy is not None:
            d["policy"] = self.policy
        if self.confirm_channel is not None:
            d["confirm_channel"] = self.confirm_channel
        return d


@dataclass(frozen=True)
class InTotoStatement:
    """in-toto Statement v1."""

    subjects: list[dict[str, Any]]
    predicate_type: str
    predicate: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "_type": INTOTO_STATEMENT_TYPE,
            "subject": self.subjects,
            "predicateType": self.predicate_type,
            "predicate": self.predicate,
        }


@dataclass(frozen=True)
class DSSEEnvelope:
    """Dead Simple Signing Envelope (DSSE) for in-toto statements.

    The payload is base64-encoded. Signatures are optional and can be
    added after envelope creation.
    """

    payload_type: str
    payload: bytes
    signatures: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "payloadType": self.payload_type,
            "payload": base64.b64encode(self.payload).decode("ascii"),
            "signatures": self.signatures,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DSSEEnvelope":
        if not isinstance(data, dict):
            raise AttestationError("DSSE envelope must be a JSON object")
        payload_type = data.get("payloadType")
        if not isinstance(payload_type, str):
            raise AttestationError("DSSE payloadType must be a string")
        payload_b64 = data.get("payload")
        if not isinstance(payload_b64, str):
            raise AttestationError("DSSE payload must be a base64 string")
        try:
            payload = base64.b64decode(payload_b64)
        except Exception as exc:
            raise AttestationError(f"DSSE payload is not valid base64: {exc}") from exc
        signatures = data.get("signatures", [])
        if not isinstance(signatures, list):
            raise AttestationError("DSSE signatures must be a list")
        return cls(payload_type=payload_type, payload=payload, signatures=signatures)

    def pae(self) -> bytes:
        """Pre-Authentication Encoding for DSSE signing."""
        type_bytes = self.payload_type.encode("utf-8")
        return (
            b"DSSEv1 "
            + str(len(type_bytes)).encode("utf-8")
            + b" "
            + type_bytes
            + b" "
            + str(len(self.payload)).encode("utf-8")
            + b" "
            + self.payload
        )

    def add_signature(self, sig: str, key_id: str | None = None) -> "DSSEEnvelope":
        """Return a new envelope with an additional signature."""
        new_sig: dict[str, Any] = {"sig": sig}
        if key_id is not None:
            new_sig["keyid"] = key_id
        return DSSEEnvelope(
            payload_type=self.payload_type,
            payload=self.payload,
            signatures=[*self.signatures, new_sig],
        )


@dataclass(frozen=True)
class AnchoringResult:
    """Result of optional timestamp/transparency anchoring."""

    rfc3161_timestamp: bytes | None
    rfc3161_tsa_url: str | None
    rekor_entry_url: str | None
    rekor_log_id: str | None
    rekor_log_index: int | None
    anchored_at: str

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"anchored_at": self.anchored_at}
        if self.rfc3161_timestamp is not None:
            d["rfc3161"] = {
                "timestamp_b64": base64.b64encode(self.rfc3161_timestamp).decode("ascii"),
                "tsa_url": self.rfc3161_tsa_url,
            }
        if self.rekor_entry_url is not None:
            d["rekor"] = {
                "entry_url": self.rekor_entry_url,
                "log_id": self.rekor_log_id,
                "log_index": self.rekor_log_index,
            }
        return d


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_predicate_from_certificate(cert: dict[str, Any]) -> RunSpecimenPredicate:
    """Build a RunSpecimen predicate from a verified certificate."""
    return RunSpecimenPredicate(
        contract_hash=cert["contract_hash"],
        approver=cert.get("approver"),
        lease_id=None,
        isolation=cert.get("isolation"),
        runtime=cert["runtime"],
        certificate_id=cert["certificate_id"],
        campaign_id=cert["campaign_id"],
        run_id=cert["run_id"],
        issued_at=cert["issued_at"],
        exit_code=cert.get("exit_code"),
        run_result=cert.get("run_result"),
        source_hash=cert["source_hash"],
        output_digests=cert.get("output_digests", {}),
        policy=cert.get("policy"),
        confirm_channel=cert.get("confirm_channel"),
    )


def build_subjects_from_certificate(
    cert: dict[str, Any], workspace: Path
) -> list[dict[str, Any]]:
    """Build in-toto subjects from certificate output digests."""
    subjects: list[dict[str, Any]] = []
    output_digests = cert.get("output_digests", {})
    for path, digest in sorted(output_digests.items()):
        subjects.append({"name": path, "digest": {"sha256": digest}})
    subjects.append(
        {
            "name": f"runspecimen:certificate:{cert['certificate_id']}",
            "digest": {"sha256": cert["certificate_id"]},
        }
    )
    return subjects


def build_statement(
    cert: dict[str, Any], workspace: Path
) -> InTotoStatement:
    """Build an in-toto Statement v1 from a verified certificate."""
    predicate = build_predicate_from_certificate(cert)
    subjects = build_subjects_from_certificate(cert, workspace)
    return InTotoStatement(
        subjects=subjects,
        predicate_type=RUNSPECIMEN_PREDICATE_TYPE,
        predicate=predicate.to_dict(),
    )


def build_unsigned_envelope(statement: InTotoStatement) -> DSSEEnvelope:
    """Build a DSSE envelope without signatures."""
    payload = canonical_json_bytes(statement.to_dict())
    return DSSEEnvelope(
        payload_type=DSSE_PAYLOAD_TYPE,
        payload=payload,
        signatures=[],
    )


def sign_envelope_hmac(
    envelope: DSSEEnvelope, workspace: Path, key_id: str
) -> DSSEEnvelope:
    """Sign a DSSE envelope with an HMAC key from the workspace.

    The DSSE ``sig`` field is standard Base64 (RFC 4648), not hex.
    """
    from runspecimen.signing import load_signing_key

    key = load_signing_key(workspace, key_id)
    pae = envelope.pae()
    sig_hex = key.sign(pae)
    sig_b64 = base64.b64encode(bytes.fromhex(sig_hex)).decode("ascii")
    return envelope.add_signature(sig_b64, key_id=f"hmac:{key_id}")


def sign_envelope_ed25519(
    envelope: DSSEEnvelope, workspace: Path, key_id: str
) -> DSSEEnvelope:
    """Sign a DSSE envelope with an Ed25519 key from the workspace.

    The DSSE ``sig`` field is standard Base64 (RFC 4648), not hex.
    """
    from runspecimen.pubkey import load_ed25519_keypair

    pair = load_ed25519_keypair(workspace, key_id)
    pae = envelope.pae()
    sig_hex = pair.sign(pae)
    sig_b64 = base64.b64encode(bytes.fromhex(sig_hex)).decode("ascii")
    return envelope.add_signature(sig_b64, key_id=f"ed25519:{key_id}")


def request_rfc3161_timestamp(
    data: bytes, tsa_url: str, *, timeout_sec: int = 30
) -> bytes:
    """Request an RFC 3161 timestamp from a TSA.

    Uses openssl ts command if available. Falls back to refusing if
    openssl is not installed (network-optional design).
    """
    digest = hashlib.sha256(data).digest()
    with tempfile.NamedTemporaryFile(suffix=".tsq", delete=False) as tsq_file:
        tsq_path = tsq_file.name
    with tempfile.NamedTemporaryFile(suffix=".tsr", delete=False) as tsr_file:
        tsr_path = tsr_file.name

    try:
        result = subprocess.run(
            [
                "openssl",
                "ts",
                "-query",
                "-data",
                "/dev/stdin",
                "-sha256",
                "-no_nonce",
                "-out",
                tsq_path,
            ],
            input=data,
            capture_output=True,
            timeout=timeout_sec,
            check=False,
        )
        if result.returncode != 0:
            raise AttestationError(
                f"openssl ts -query failed: {result.stderr.decode('utf-8', errors='replace')}"
            )

        result = subprocess.run(
            [
                "curl",
                "-sSf",
                "-H",
                "Content-Type: application/timestamp-query",
                "--data-binary",
                f"@{tsq_path}",
                "-o",
                tsr_path,
                tsa_url,
            ],
            capture_output=True,
            timeout=timeout_sec,
            check=False,
        )
        if result.returncode != 0:
            raise AttestationError(
                f"TSA request failed: {result.stderr.decode('utf-8', errors='replace')}"
            )

        return Path(tsr_path).read_bytes()
    except FileNotFoundError as exc:
        raise AttestationError(
            f"RFC 3161 timestamping requires openssl and curl: {exc}"
        ) from exc
    finally:
        for p in (tsq_path, tsr_path):
            try:
                os.unlink(p)
            except OSError:
                pass


def submit_to_rekor(
    envelope: DSSEEnvelope,
    *,
    rekor_url: str = "https://rekor.sigstore.dev",
    timeout_sec: int = 30,
) -> dict[str, Any]:
    """Submit a DSSE envelope to Rekor transparency log.

    Uses curl for network requests (offline-friendly: fails cleanly
    when network unavailable).
    """
    entry = {
        "apiVersion": "0.0.1",
        "kind": "dsse",
        "spec": {
            "content": envelope.to_dict(),
        },
    }
    entry_json = json.dumps(entry)

    try:
        result = subprocess.run(
            [
                "curl",
                "-sSf",
                "-H",
                "Content-Type: application/json",
                "-d",
                entry_json,
                f"{rekor_url}/api/v1/log/entries",
            ],
            capture_output=True,
            timeout=timeout_sec,
            check=False,
        )
        if result.returncode != 0:
            raise AttestationError(
                f"Rekor submission failed: {result.stderr.decode('utf-8', errors='replace')}"
            )

        response = json.loads(result.stdout.decode("utf-8"))
        if not isinstance(response, dict):
            raise AttestationError("Rekor returned non-object response")
        log_entry = next(iter(response.values()), {})
        return {
            "entry_url": f"{rekor_url}/api/v1/log/entries/{next(iter(response.keys()), '')}",
            "log_id": log_entry.get("logID"),
            "log_index": log_entry.get("logIndex"),
        }
    except FileNotFoundError as exc:
        raise AttestationError(f"Rekor submission requires curl: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise AttestationError(f"Rekor returned invalid JSON: {exc}") from exc


def anchor_attestation(
    envelope: DSSEEnvelope,
    *,
    rfc3161_tsa_url: str | None = None,
    rekor: bool = False,
    rekor_url: str = "https://rekor.sigstore.dev",
    timeout_sec: int = 30,
) -> AnchoringResult:
    """Anchor an attestation with optional timestamp and transparency log.

    Both anchoring methods are optional. Without flags, returns an
    AnchoringResult with no anchors (still valid for local use).
    """
    rfc3161_ts: bytes | None = None
    rekor_entry: dict[str, Any] | None = None

    if rfc3161_tsa_url:
        envelope_bytes = canonical_json_bytes(envelope.to_dict())
        rfc3161_ts = request_rfc3161_timestamp(
            envelope_bytes, rfc3161_tsa_url, timeout_sec=timeout_sec
        )

    if rekor:
        rekor_entry = submit_to_rekor(
            envelope, rekor_url=rekor_url, timeout_sec=timeout_sec
        )

    return AnchoringResult(
        rfc3161_timestamp=rfc3161_ts,
        rfc3161_tsa_url=rfc3161_tsa_url,
        rekor_entry_url=rekor_entry.get("entry_url") if rekor_entry else None,
        rekor_log_id=rekor_entry.get("log_id") if rekor_entry else None,
        rekor_log_index=rekor_entry.get("log_index") if rekor_entry else None,
        anchored_at=_utc_now_iso(),
    )


def attest_run(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    contract_path: Path | None = None,
    sign_key_id: str | None = None,
    sign_scheme: str = "ed25519",
    rfc3161_tsa_url: str | None = None,
    rekor: bool = False,
    rekor_url: str = "https://rekor.sigstore.dev",
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Generate an in-toto attestation for a verified run.

    Returns the attestation document and writes it to disk.
    """
    workspace = resolve_workspace(workspace)
    state_dir = run_state_dir(workspace, campaign_id, run_id)

    contract = load_contract(contract_path) if contract_path else None
    verify_run_receipt(
        workspace=workspace,
        campaign_id=campaign_id,
        run_id=run_id,
        contract=contract,
        require_live_provenance=contract is not None,
    )

    cert = load_certificate(state_dir)
    if cert is None:
        raise AttestationError("certificate not found after verification")

    statement = build_statement(cert, workspace)
    envelope = build_unsigned_envelope(statement)

    if sign_key_id:
        if sign_scheme == "ed25519":
            envelope = sign_envelope_ed25519(envelope, workspace, sign_key_id)
        elif sign_scheme == "hmac":
            envelope = sign_envelope_hmac(envelope, workspace, sign_key_id)
        else:
            raise AttestationError(f"unsupported signing scheme: {sign_scheme}")

    anchoring: AnchoringResult | None = None
    if rfc3161_tsa_url or rekor:
        anchoring = anchor_attestation(
            envelope,
            rfc3161_tsa_url=rfc3161_tsa_url,
            rekor=rekor,
            rekor_url=rekor_url,
        )

    if output_path is None:
        output_path = state_dir / ATTESTATION_FILENAME
    ensure_dir(output_path.parent)
    atomic_write_json(output_path, envelope.to_dict())

    if anchoring:
        anchoring_path = output_path.parent / ANCHORING_FILENAME
        atomic_write_json(anchoring_path, anchoring.to_dict())

    result: dict[str, Any] = {
        "ok": True,
        "attestation_path": str(output_path),
        "statement_type": INTOTO_STATEMENT_TYPE,
        "predicate_type": RUNSPECIMEN_PREDICATE_TYPE,
        "certificate_id": cert["certificate_id"],
        "subjects_count": len(statement.subjects),
        "signed": sign_key_id is not None,
        "signature_scheme": sign_scheme if sign_key_id else None,
        "self_description_notice": _SELF_DESCRIPTION_NOTICE,
    }
    if anchoring:
        result["anchoring"] = anchoring.to_dict()
        result["anchoring_path"] = str(output_path.parent / ANCHORING_FILENAME)

    return result


def verify_attestation(
    attestation_path: Path,
    *,
    workspace: Path | None = None,
    public_key_path: Path | None = None,
    key_id: str | None = None,
) -> dict[str, Any]:
    """Verify an in-toto attestation in DSSE envelope.

    Checks:
    1. DSSE envelope structure
    2. in-toto Statement v1 format
    3. RunSpecimen predicate type
    4. Signature verification (if signed and key provided)
    """
    attestation_path = attestation_path.resolve()
    if not attestation_path.exists():
        raise AttestationError(f"attestation not found: {attestation_path}")

    data = read_json(attestation_path)
    envelope = DSSEEnvelope.from_dict(data)

    if envelope.payload_type != DSSE_PAYLOAD_TYPE:
        raise AttestationError(
            f"unexpected payload type: {envelope.payload_type} "
            f"(expected {DSSE_PAYLOAD_TYPE})"
        )

    try:
        statement_data = json.loads(envelope.payload.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AttestationError(f"payload is not valid JSON: {exc}") from exc

    if statement_data.get("_type") != INTOTO_STATEMENT_TYPE:
        raise AttestationError(
            f"unexpected statement type: {statement_data.get('_type')} "
            f"(expected {INTOTO_STATEMENT_TYPE})"
        )

    if statement_data.get("predicateType") != RUNSPECIMEN_PREDICATE_TYPE:
        raise AttestationError(
            f"unexpected predicate type: {statement_data.get('predicateType')} "
            f"(expected {RUNSPECIMEN_PREDICATE_TYPE})"
        )

    predicate = statement_data.get("predicate", {})
    subjects = statement_data.get("subject", [])

    signature_verified = False
    signature_key_id = None
    verification_requested = bool(public_key_path or key_id)

    if verification_requested:
        if not envelope.signatures:
            return {
                "ok": False,
                "envelope_valid": True,
                "statement_type": INTOTO_STATEMENT_TYPE,
                "predicate_type": RUNSPECIMEN_PREDICATE_TYPE,
                "subjects_count": len(subjects),
                "certificate_id": predicate.get("certificate_id"),
                "campaign_id": predicate.get("campaign_id"),
                "run_id": predicate.get("run_id"),
                "signed": False,
                "signature_verified": False,
                "signature_key_id": None,
                "error": (
                    "signature verification requested but attestation has no "
                    "signatures"
                ),
                "self_description_notice": _SELF_DESCRIPTION_NOTICE,
            }

        pae = envelope.pae()
        verify_errors: list[str] = []

        for sig_entry in envelope.signatures:
            sig_keyid = sig_entry.get("keyid", "")
            sig_value = sig_entry.get("sig", "")
            if not isinstance(sig_value, str) or not sig_value:
                verify_errors.append(f"{sig_keyid or 'sig'}: empty signature")
                continue
            try:
                sig_bytes = base64.b64decode(sig_value, validate=True)
            except Exception as exc:
                verify_errors.append(
                    f"{sig_keyid or 'sig'}: DSSE sig is not standard Base64 ({exc})"
                )
                continue

            if sig_keyid.startswith("ed25519:") and public_key_path:
                from runspecimen.pubkey import require_ed25519

                nacl_signing = require_ed25519()
                try:
                    pub_bytes = Path(public_key_path).read_text().strip()
                    vk = nacl_signing.VerifyKey(bytes.fromhex(pub_bytes))
                    vk.verify(pae, sig_bytes)
                    signature_verified = True
                    signature_key_id = sig_keyid
                    break
                except Exception as exc:  # noqa: BLE001
                    verify_errors.append(f"{sig_keyid}: {exc}")

            elif sig_keyid.startswith("hmac:") and workspace and key_id:
                from runspecimen.signing import load_signing_key

                hmac_key_id = sig_keyid[5:]
                if hmac_key_id != key_id:
                    verify_errors.append(
                        f"{sig_keyid}: key id does not match requested {key_id!r}"
                    )
                    continue
                try:
                    key = load_signing_key(workspace, key_id)
                    if key.verify(pae, sig_bytes.hex()):
                        signature_verified = True
                        signature_key_id = sig_keyid
                        break
                    verify_errors.append(f"{sig_keyid}: HMAC signature mismatch")
                except Exception as exc:  # noqa: BLE001
                    verify_errors.append(f"{sig_keyid}: {exc}")
            else:
                verify_errors.append(
                    f"{sig_keyid or 'sig'}: no matching trust input for this signature"
                )

        if not signature_verified:
            detail = "; ".join(verify_errors) if verify_errors else "no matching signature"
            return {
                "ok": False,
                "envelope_valid": True,
                "statement_type": INTOTO_STATEMENT_TYPE,
                "predicate_type": RUNSPECIMEN_PREDICATE_TYPE,
                "subjects_count": len(subjects),
                "certificate_id": predicate.get("certificate_id"),
                "campaign_id": predicate.get("campaign_id"),
                "run_id": predicate.get("run_id"),
                "signed": bool(envelope.signatures),
                "signature_verified": False,
                "signature_key_id": None,
                "error": f"signature verification failed: {detail}",
                "self_description_notice": _SELF_DESCRIPTION_NOTICE,
            }

    return {
        "ok": True,
        "envelope_valid": True,
        "statement_type": INTOTO_STATEMENT_TYPE,
        "predicate_type": RUNSPECIMEN_PREDICATE_TYPE,
        "subjects_count": len(subjects),
        "certificate_id": predicate.get("certificate_id"),
        "campaign_id": predicate.get("campaign_id"),
        "run_id": predicate.get("run_id"),
        "signed": bool(envelope.signatures),
        "signature_verified": signature_verified,
        "signature_key_id": signature_key_id,
        "self_description_notice": _SELF_DESCRIPTION_NOTICE,
    }


def load_attestation(attestation_path: Path) -> dict[str, Any]:
    """Load and parse an attestation file without verification."""
    data = read_json(attestation_path)
    envelope = DSSEEnvelope.from_dict(data)
    statement_data = json.loads(envelope.payload.decode("utf-8"))
    return {
        "envelope": envelope.to_dict(),
        "statement": statement_data,
        "predicate": statement_data.get("predicate", {}),
    }
