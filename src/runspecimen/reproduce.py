"""Reproduction receipts for AI-found vulnerability PoC runs.

Wraps an already-issued RunSpecimen certificate / verify result with a
scoped sidecar attestation. Does **not** extend or rewrite
``certificate.json`` schema fields.

Honesty
-------
A reproduction receipt proves that a specific PoC was run under approved,
bounded, unmodified conditions recorded by the underlying receipt. It does
**not** prove the vulnerability is real, exploitable in production, or that
the code is safe. Exploit PoCs remain dual-use: TTY approval stays mandatory.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from runspecimen import __version__
from runspecimen.artifact import (
    assert_artifact_version,
    assert_schema_kind,
    bind_artifact_digest,
    verify_artifact_digest,
)
from runspecimen.atomic import atomic_write_json, read_json
from runspecimen.bundle import write_incident_bundle
from runspecimen.certificate import load_certificate, verify_run_receipt
from runspecimen.contract import Contract, load_contract
from runspecimen.errors import CertificateError, RunSpecimenError
from runspecimen.events import utc_now_iso
from runspecimen.hashutil import sha256_file
from runspecimen.paths import (
    ensure_dir,
    ensure_within,
    resolve_workspace,
    run_state_dir,
)
from runspecimen.schema import assert_supported_receipt_schema

REPRODUCTION_RECEIPT_FILENAME = "reproduction_receipt.json"
REPRODUCTION_SCHEMA_KIND = "reproduction_receipt"
CURRENT_REPRODUCTION_SCHEMA_VERSION = 1

LIMITS_PROVES = (
    "A specific PoC was run under approved, bounded, unmodified conditions "
    "recorded by the underlying RunSpecimen certificate and event chain."
)
LIMITS_DOES_NOT_PROVE = (
    "The vulnerability is real",
    "The vulnerability is exploitable in production",
    "The code under test is safe",
)

_LIMITS_DOC = {
    "proves": LIMITS_PROVES,
    "does_not_prove": list(LIMITS_DOES_NOT_PROVE),
    "note": (
        "This document wraps an existing certificate; it does not redesign "
        "receipt or signing schemas. Offline verifiers should still run "
        "`runspecimen verify` (and optional `verify-signature`) on the bound run."
    ),
}


class ReproductionError(RunSpecimenError):
    """Reproduction receipt emit or verify failed."""


def reproduction_receipt_path(state_dir: Path) -> Path:
    return state_dir / REPRODUCTION_RECEIPT_FILENAME


def load_reproduction_receipt(path: Path) -> dict[str, Any]:
    data = read_json(path)
    if not isinstance(data, dict):
        raise ReproductionError("reproduction receipt must be a JSON object")
    assert_schema_kind(data.get("schema_kind"), expected=REPRODUCTION_SCHEMA_KIND)
    assert_artifact_version(data.get("schema_version"))
    verify_artifact_digest(data)
    return data


def _require_str(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ReproductionError(f"{field} must be a non-empty string")
    return value.strip()


def _normalize_hex_digest(value: str, *, field: str) -> str:
    digest = value.strip().lower()
    if digest.startswith("sha256:"):
        digest = digest[len("sha256:") :]
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ReproductionError(
            f"{field} must be a 64-character SHA-256 hex digest "
            "(optional sha256: prefix allowed)"
        )
    return digest


def _claim_from_args(
    *,
    title: str,
    target_digest: str,
    target_label: str | None,
    advisory_id: str | None,
    notes: str | None,
    assert_exit_code: int | None,
    assert_run_result: str | None,
) -> dict[str, Any]:
    claim: dict[str, Any] = {
        "title": _require_str(title, field="title"),
        "target_digest": _normalize_hex_digest(target_digest, field="target_digest"),
    }
    if target_label is not None and target_label.strip():
        claim["target_label"] = target_label.strip()
    if advisory_id is not None and advisory_id.strip():
        claim["advisory_id"] = advisory_id.strip()
    if notes is not None and notes.strip():
        claim["notes"] = notes.strip()
    asserted: dict[str, Any] = {}
    if assert_exit_code is not None:
        if isinstance(assert_exit_code, bool) or not isinstance(assert_exit_code, int):
            raise ReproductionError("assert_exit_code must be an integer")
        asserted["exit_code"] = assert_exit_code
    if assert_run_result is not None and assert_run_result.strip():
        asserted["run_result"] = assert_run_result.strip()
    if asserted:
        claim["asserted_outcome"] = asserted
    return claim


def _run_snapshot(cert: dict[str, Any]) -> dict[str, Any]:
    snap: dict[str, Any] = {
        "campaign_id": cert["campaign_id"],
        "run_id": cert["run_id"],
        "certificate_id": cert["certificate_id"],
        "contract_hash": cert["contract_hash"],
        "source_hash": cert["source_hash"],
        "event_head": cert["event_head"],
        "exit_code": cert.get("exit_code"),
        "run_result": cert.get("run_result"),
        "output_digests": dict(cert.get("output_digests") or {}),
        "runtime_id": (cert.get("runtime") or {}).get("runtime_id")
        if isinstance(cert.get("runtime"), dict)
        else None,
        "schema_version": cert.get("schema_version", 1),
    }
    for key in ("approver", "isolation", "policy", "confirm_channel"):
        if key in cert:
            snap[key] = cert[key]
    return snap


def _check_asserted_outcome(claim: dict[str, Any], cert: dict[str, Any]) -> None:
    asserted = claim.get("asserted_outcome")
    if not isinstance(asserted, dict) or not asserted:
        return
    if "exit_code" in asserted and asserted["exit_code"] != cert.get("exit_code"):
        raise ReproductionError(
            f"asserted exit_code {asserted['exit_code']!r} does not match "
            f"certificate exit_code {cert.get('exit_code')!r}"
        )
    if "run_result" in asserted and asserted["run_result"] != cert.get("run_result"):
        raise ReproductionError(
            f"asserted run_result {asserted['run_result']!r} does not match "
            f"certificate run_result {cert.get('run_result')!r}"
        )


def build_reproduction_receipt(
    *,
    cert: dict[str, Any],
    verify_result: dict[str, Any],
    claim: dict[str, Any],
    signed_certificate_relpath: str | None = None,
) -> dict[str, Any]:
    """Build an unbound reproduction receipt body (digest applied by caller)."""
    assert_supported_receipt_schema(cert)
    if not verify_result.get("ok"):
        raise ReproductionError("underlying verify must report ok:true before emit")
    if verify_result.get("certificate_id") != cert.get("certificate_id"):
        raise ReproductionError("verify result certificate_id does not match certificate")
    _check_asserted_outcome(claim, cert)

    body: dict[str, Any] = {
        "schema_kind": REPRODUCTION_SCHEMA_KIND,
        "schema_version": CURRENT_REPRODUCTION_SCHEMA_VERSION,
        "kind": "reproduction_receipt",
        "issued_at": utc_now_iso(),
        "engine_version": __version__,
        "limits": dict(_LIMITS_DOC),
        "claim": claim,
        "run": _run_snapshot(cert),
        "verify": {
            "ok": True,
            "certificate_id": verify_result.get("certificate_id"),
            "event_chain": verify_result.get("event_chain"),
            "event_head": verify_result.get("event_head"),
            "confirm_channel": verify_result.get("confirm_channel"),
            "confirm_channel_note": verify_result.get("confirm_channel_note"),
        },
    }
    if signed_certificate_relpath:
        body["signed_certificate"] = signed_certificate_relpath
    return bind_artifact_digest(body)


def emit_reproduction_receipt(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    title: str,
    target_digest: str,
    contract: Contract | None = None,
    target_label: str | None = None,
    advisory_id: str | None = None,
    notes: str | None = None,
    assert_exit_code: int | None = None,
    assert_run_result: str | None = None,
    signed_certificate: Path | None = None,
    out_path: Path | None = None,
) -> dict[str, Any]:
    """Verify the run, then write a reproduction receipt sidecar."""
    workspace = resolve_workspace(workspace)
    state_dir = run_state_dir(workspace, campaign_id, run_id)
    cert = load_certificate(state_dir)
    if cert is None:
        raise ReproductionError(
            f"certificate not found for {campaign_id}/{run_id}; "
            "complete postflight before emit"
        )

    verify_result = verify_run_receipt(
        workspace=workspace,
        campaign_id=campaign_id,
        run_id=run_id,
        contract=contract,
        require_live_provenance=contract is not None,
    )

    claim = _claim_from_args(
        title=title,
        target_digest=target_digest,
        target_label=target_label,
        advisory_id=advisory_id,
        notes=notes,
        assert_exit_code=assert_exit_code,
        assert_run_result=assert_run_result,
    )

    signed_rel: str | None = None
    if signed_certificate is not None:
        signed_path = Path(signed_certificate).expanduser()
        if not signed_path.is_file():
            raise ReproductionError(f"signed certificate not found: {signed_path}")
        # Prefer a workspace-relative path when the file lives inside the workspace.
        try:
            signed_rel = str(signed_path.resolve().relative_to(workspace))
        except ValueError:
            signed_rel = str(signed_path.resolve())

    receipt = build_reproduction_receipt(
        cert=cert,
        verify_result=verify_result,
        claim=claim,
        signed_certificate_relpath=signed_rel,
    )

    if out_path is None:
        dest = reproduction_receipt_path(state_dir)
    else:
        dest = Path(out_path).expanduser()
        if not dest.is_absolute():
            dest = (Path.cwd() / dest).resolve()
        else:
            dest = dest.resolve()
        if _is_under(dest, workspace):
            ensure_within(
                workspace,
                dest.relative_to(workspace.resolve()),
                label="out",
            )
    ensure_dir(dest.parent)
    atomic_write_json(dest, receipt)
    return {
        "ok": True,
        "path": str(dest),
        "receipt": receipt,
        "limits": dict(_LIMITS_DOC),
    }


def _is_under(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True


def verify_reproduction_receipt(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    receipt_path: Path | None = None,
    contract: Contract | None = None,
    require_live_provenance: bool = False,
) -> dict[str, Any]:
    """Re-verify the underlying run and check the reproduction sidecar."""
    workspace = resolve_workspace(workspace)
    state_dir = run_state_dir(workspace, campaign_id, run_id)
    path = receipt_path or reproduction_receipt_path(state_dir)
    path = Path(path)
    if not path.is_file():
        raise ReproductionError(f"reproduction receipt not found: {path}")

    receipt = load_reproduction_receipt(path)
    cert = load_certificate(state_dir)
    if cert is None:
        raise ReproductionError("certificate not found for bound run")

    run = receipt.get("run")
    if not isinstance(run, dict):
        raise ReproductionError("reproduction receipt missing run snapshot")
    if run.get("campaign_id") != campaign_id or run.get("run_id") != run_id:
        raise ReproductionError(
            "reproduction receipt campaign_id/run_id does not match requested identity"
        )
    if run.get("certificate_id") != cert.get("certificate_id"):
        raise ReproductionError(
            "reproduction receipt certificate_id does not match live certificate"
        )
    for field in (
        "contract_hash",
        "source_hash",
        "event_head",
        "exit_code",
        "run_result",
        "output_digests",
    ):
        if run.get(field) != cert.get(field):
            raise ReproductionError(
                f"reproduction receipt run.{field} does not match certificate"
            )

    claim = receipt.get("claim")
    if not isinstance(claim, dict):
        raise ReproductionError("reproduction receipt missing claim")
    _check_asserted_outcome(claim, cert)

    verify_result = verify_run_receipt(
        workspace=workspace,
        campaign_id=campaign_id,
        run_id=run_id,
        contract=contract,
        require_live_provenance=require_live_provenance or contract is not None,
    )

    return {
        "ok": True,
        "receipt_path": str(path),
        "artifact_digest": receipt.get("artifact_digest"),
        "certificate_id": cert.get("certificate_id"),
        "claim": {
            "title": claim.get("title"),
            "target_digest": claim.get("target_digest"),
            "advisory_id": claim.get("advisory_id"),
        },
        "verify": verify_result,
        "limits": receipt.get("limits") or dict(_LIMITS_DOC),
        "note": (
            "Underlying certificate and event chain verified. This does not prove "
            "the vulnerability is real, exploitable in production, or that the code is safe."
        ),
    }


def show_reproduction_receipt(receipt_path: Path) -> dict[str, Any]:
    path = Path(receipt_path).expanduser()
    if not path.is_file():
        raise ReproductionError(f"reproduction receipt not found: {path}")
    receipt = load_reproduction_receipt(path)
    return {
        "ok": True,
        "path": str(path.resolve()),
        "receipt": receipt,
        "limits": receipt.get("limits") or dict(_LIMITS_DOC),
        "live_verification": False,
        "note": (
            "Recorded reproduction receipt fields only. "
            "Use `runspecimen reproduce verify` for live checks."
        ),
    }


def write_reproduction_pack(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    out_dir: Path,
    contract_path: Path | None = None,
    include_outputs: bool = True,
) -> dict[str, Any]:
    """Export a portable pack a third party can verify offline.

    Layout reuses the incident bundle files and adds ``reproduction_receipt.json``.
    When ``include_outputs`` is true, recorded output files are copied so
    ``reproduce verify`` can re-check live digests against the pack as a workspace
    after the caller places/restores the ``.runspecimen`` tree — for the common
    case, verify the pack with ``reproduce verify-pack``.
    """
    workspace = resolve_workspace(workspace)
    state_dir = run_state_dir(workspace, campaign_id, run_id)
    receipt_src = reproduction_receipt_path(state_dir)
    if not receipt_src.is_file():
        raise ReproductionError(
            "reproduction receipt missing; run `runspecimen reproduce emit` first"
        )
    # Fail closed on a tampered sidecar before copying.
    load_reproduction_receipt(receipt_src)

    dest = Path(out_dir).expanduser()
    if not dest.is_absolute():
        dest = (Path.cwd() / dest).resolve()
    ensure_dir(dest)

    # Nested mini-workspace so verify_run_receipt can be pointed at --pack.
    pack_ws = dest
    nested_state = run_state_dir(pack_ws, campaign_id, run_id)
    ensure_dir(nested_state)

    bundle_manifest = write_incident_bundle(
        workspace=workspace,
        campaign_id=campaign_id,
        run_id=run_id,
        out_dir=nested_state,
        contract_path=contract_path,
        include_chain=False,
    )

    shutil.copy2(receipt_src, nested_state / REPRODUCTION_RECEIPT_FILENAME)
    shutil.copy2(receipt_src, dest / REPRODUCTION_RECEIPT_FILENAME)

    files = list(bundle_manifest.get("files") or [])
    files.append(REPRODUCTION_RECEIPT_FILENAME)

    contract_rel = None
    source_files: list[str] = []
    if contract_path is not None:
        contract = load_contract(contract_path)
        if contract.campaign_id != campaign_id or contract.run_id != run_id:
            raise ReproductionError("contract identity does not match campaign_id/run_id")
        contract_dest = dest / "contract.json"
        shutil.copy2(Path(contract_path), contract_dest)
        contract_rel = "contract.json"
        files.append(contract_rel)
        # Copy declared source roots so verify-pack can rehash provenance.
        from runspecimen.hashutil import iter_source_files

        for src in iter_source_files(
            workspace, list(contract.source.roots), list(contract.source.excludes)
        ):
            rel = str(src.relative_to(workspace))
            out_dest = pack_ws / rel
            ensure_dir(out_dest.parent)
            shutil.copy2(src, out_dest)
            source_files.append(rel)
            files.append(rel)

    output_files: list[str] = []
    if include_outputs:
        cert = load_certificate(state_dir)
        digests = (cert or {}).get("output_digests") or {}
        if isinstance(digests, dict):
            for rel in sorted(digests):
                if not isinstance(rel, str):
                    continue
                src = ensure_within(workspace, Path(rel), label=f"output {rel!r}")
                if not src.is_file():
                    raise ReproductionError(f"recorded output missing for pack: {rel}")
                out_dest = pack_ws / rel
                ensure_dir(out_dest.parent)
                shutil.copy2(src, out_dest)
                # Integrity pin for the packed bytes.
                if sha256_file(out_dest) != digests[rel]:
                    raise ReproductionError(f"output digest mismatch while packing: {rel}")
                output_files.append(rel)
                files.append(rel)

    receipt = read_json(dest / REPRODUCTION_RECEIPT_FILENAME)
    manifest = {
        "product": "RunSpecimen",
        "kind": "reproduction_pack",
        "schema_version": 1,
        "campaign_id": campaign_id,
        "run_id": run_id,
        "created_at": utc_now_iso(),
        "certificate_id": receipt.get("run", {}).get("certificate_id"),
        "reproduction_artifact_digest": receipt.get("artifact_digest"),
        "contract": contract_rel,
        "sources": source_files,
        "outputs": output_files,
        "files": files,
        "limits": dict(_LIMITS_DOC),
        "note": (
            "Portable PoC reproduction pack. Verify with "
            "`runspecimen reproduce verify-pack --pack …`. "
            "Not a proof that the vulnerability is real or exploitable in production."
        ),
        "not_a_compliance_product": True,
    }
    (dest / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def verify_reproduction_pack(
    *,
    pack_dir: Path,
    require_live_provenance: bool = True,
) -> dict[str, Any]:
    """Offline-friendly verify of a pack produced by ``write_reproduction_pack``."""
    pack = Path(pack_dir).expanduser()
    if not pack.is_absolute():
        pack = (Path.cwd() / pack).resolve()
    else:
        pack = pack.resolve()
    if not pack.is_dir():
        raise ReproductionError(f"reproduction pack not found: {pack}")

    manifest_path = pack / "manifest.json"
    if not manifest_path.is_file():
        raise ReproductionError("pack missing manifest.json")
    manifest = read_json(manifest_path)
    if not isinstance(manifest, dict) or manifest.get("kind") != "reproduction_pack":
        raise ReproductionError("manifest.kind must be reproduction_pack")

    campaign_id = manifest.get("campaign_id")
    run_id = manifest.get("run_id")
    if not isinstance(campaign_id, str) or not isinstance(run_id, str):
        raise ReproductionError("pack manifest missing campaign_id/run_id")

    receipt_path = pack / REPRODUCTION_RECEIPT_FILENAME
    if not receipt_path.is_file():
        # Fall back to nested state copy.
        receipt_path = reproduction_receipt_path(run_state_dir(pack, campaign_id, run_id))

    contract = None
    contract_rel = manifest.get("contract")
    if isinstance(contract_rel, str) and contract_rel:
        contract = load_contract(pack / contract_rel)

    if require_live_provenance and contract is None:
        raise ReproductionError(
            "require_live_provenance is set but the pack has no contract entry; "
            "refusing to weaken live provenance (pass require_live_provenance=False "
            "/ --skip-live-provenance to opt out explicitly)"
        )

    result = verify_reproduction_receipt(
        workspace=pack,
        campaign_id=campaign_id,
        run_id=run_id,
        receipt_path=receipt_path,
        contract=contract,
        require_live_provenance=require_live_provenance,
    )
    result["pack"] = str(pack)
    result["manifest_kind"] = "reproduction_pack"
    if manifest.get("reproduction_artifact_digest") != result.get("artifact_digest"):
        raise ReproductionError(
            "pack manifest reproduction_artifact_digest does not match receipt"
        )
    return result
