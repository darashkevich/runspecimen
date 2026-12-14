"""Paid Audit Pack: verifiable evidence archive + control-mapping report.

Builds on the Community incident bundle (`bundle` / `retain`) and the open
attestation export (`attest`). The pack is **supporting evidence** for
deployer-side questionnaires — not a certification, not a claim of compliance,
and not proof that the audited workload is correct.

Trust model
-----------
If the same user/agent that ran the workload can reach signing keys and the
workspace control plane, pack contents remain self-description. Treat this as
an auditable export of RunSpecimen's human-approval / lease / audit controls,
not as independent proof or a compliance attestation.
"""

from __future__ import annotations

import json
import shutil
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from runspecimen.atomic import atomic_write_json, read_json
from runspecimen.bundle import (
    assert_retention_destination,
    confirm_channel_from_state_dir,
    write_incident_bundle,
)
from runspecimen.certificate import load_certificate
from runspecimen.contract import load_contract
from runspecimen.errors import RunSpecimenError
from runspecimen.events import EventLog
from runspecimen.hashutil import canonical_json_bytes, sha256_bytes, sha256_file
from runspecimen.paths import (
    APPROVAL_FILENAME,
    CERTIFICATE_FILENAME,
    EVENTS_FILENAME,
    STATE_FILENAME,
    ensure_dir,
    resolve_workspace,
    run_state_dir,
)
from runspecimen.schema import certificate_id_material
from runspecimen.state import load_state

AUDIT_PACK_KIND = "audit_pack"
AUDIT_PACK_SCHEMA_VERSION = 1
CONTROL_MAPPING_SCHEMA_VERSION = 1
SBOM_SCHEMA_KIND = "runspecimen_runtime_sbom"
AIBOM_SCHEMA_KIND = "runspecimen_aibom"

_POSITIONING = (
    "Supporting evidence for deployer-side questionnaires about RunSpecimen's "
    "human-approval, lease, allowlist, and audit controls. Not a certification, "
    "not a claim of compliance (including EU AI Act / SOC 2 / ISO 42001), and "
    "not proof that the audited code or agent output is correct."
)

_SELF_DESCRIPTION_NOTICE = (
    "If the signing key or workspace control plane is accessible to the same "
    "user/agent that ran the workload, this Audit Pack is self-description, "
    "not independent proof."
)

_OFFLINE_VERIFY_SCRIPT = '''#!/usr/bin/env python3
"""Offline verifier for a RunSpecimen Audit Pack (stdlib only).

Checks pack file digests, certificate_id recomputation, and the event hash
chain. Does NOT recheck live workspace provenance or output files.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _canonical_json_bytes(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def _certificate_id_material(cert: dict) -> dict:
    # Must match runspecimen.schema.certificate_id_material (kept inline for
    # stdlib-only offline use without importing the package).
    material = {
        "approval_expires_at_unix": cert.get("approval_expires_at_unix"),
        "campaign_id": cert["campaign_id"],
        "contract_hash": cert["contract_hash"],
        "event_head": cert["event_head"],
        "exit_code": cert.get("exit_code"),
        "issued_at": cert["issued_at"],
        "output_digests": cert["output_digests"],
        "run_id": cert["run_id"],
        "run_result": cert.get("run_result"),
        "runtime": cert["runtime"],
        "source_hash": cert["source_hash"],
    }
    if "schema_version" in cert:
        material["schema_version"] = cert["schema_version"]
    for key in (
        "approver",
        "isolation",
        "policy",
        "evidence_attestation",
        "confirm_channel",
        "tripwire",
    ):
        if key in cert:
            material[key] = cert[key]
    return material


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else ".").resolve()
    manifest_path = root / "pack_manifest.json"
    if not manifest_path.is_file():
        print("FAIL: pack_manifest.json missing", file=sys.stderr)
        return 2
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest.get("files") or {}
    errors: list[str] = []
    for rel, expected in sorted(files.items()):
        if rel == "pack_manifest.json":
            continue
        path = root / rel
        if not path.is_file():
            errors.append(f"missing file: {rel}")
            continue
        got = _sha256_file(path)
        if got != expected:
            errors.append(f"digest mismatch: {rel}")
    cert_path = root / "certificate.json"
    if cert_path.is_file():
        cert = json.loads(cert_path.read_text(encoding="utf-8"))
        recomputed = _sha256_bytes(_canonical_json_bytes(_certificate_id_material(cert)))
        if recomputed != cert.get("certificate_id"):
            errors.append("certificate_id mismatch (tampered certificate body)")
    events_path = root / "events.jsonl"
    if events_path.is_file():
        prev = "0" * 64
        for line_no, line in enumerate(events_path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            rec = json.loads(line)
            material = {
                "body": rec["body"],
                "prev_hash": prev,
                "seq": rec["seq"],
                "ts": rec["ts"],
                "type": rec["type"],
            }
            expected = _sha256_bytes(_canonical_json_bytes(material))
            if rec.get("prev_hash") != prev or rec.get("event_hash") != expected:
                errors.append(f"event chain break at line {line_no}")
                break
            prev = rec["event_hash"]
    if errors:
        for err in errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, "pack_root": str(root), "checks": ["file_digests", "certificate_id", "event_chain"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
'''


class AuditPackError(RunSpecimenError):
    """Error while building or verifying an Audit Pack."""


@dataclass(frozen=True)
class EvidenceRef:
    """One piece of backing evidence cited by a control mapping."""

    path: str
    field: str | None
    note: str

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"path": self.path, "note": self.note}
        if self.field is not None:
            d["field"] = self.field
        return d


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _write_json(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")


def _copy_file(src: Path, dest: Path) -> bool:
    if not src.is_file():
        return False
    ensure_dir(dest.parent)
    shutil.copy2(src, dest)
    return True


def _collect_file_digests(root: Path) -> dict[str, str]:
    digests: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel == "pack_manifest.json":
            continue
        digests[rel] = sha256_file(path)
    return digests


def _evidence_status(present: bool, *, required: bool = True) -> str:
    if present:
        return "evidence_present"
    if required:
        return "evidence_missing"
    return "evidence_optional_absent"


def build_control_mapping(
    *,
    pack_files: set[str],
    cert: dict[str, Any] | None,
    approval_present: bool,
    policy_present: bool,
    contract_present: bool,
    events_present: bool,
    attestation_present: bool,
    confirm_channel: str | None,
) -> dict[str, Any]:
    """Build a machine-readable control-mapping report.

    Unknown or missing backing evidence fails closed (`evidence_missing`).
    Phrasing is always 'supporting evidence for', never 'compliant with'.
    """

    def has(*names: str) -> bool:
        return all(name in pack_files for name in names)

    controls: list[dict[str, Any]] = []

    # OWASP ASI01 — human approval of elevated / consequential runs
    approver = cert.get("approver") if isinstance(cert, dict) else None
    asi01_present = bool(
        approval_present
        and (isinstance(approver, dict) or confirm_channel is not None)
        and has(CERTIFICATE_FILENAME)
    )
    controls.append(
        {
            "id": "OWASP-ASI01",
            "framework": "OWASP Agentic Top 10",
            "title": "Human approval of elevated agent runs",
            "intent": (
                "Supporting evidence for human settlement of consequential runs "
                "before execution (approver + confirm channel + approval record)."
            ),
            "status": _evidence_status(asi01_present),
            "evidence": [
                EvidenceRef(
                    APPROVAL_FILENAME if approval_present else CERTIFICATE_FILENAME,
                    "approver" if isinstance(approver, dict) else None,
                    "Local approval record and/or certificate-bound approver",
                ).to_dict(),
                EvidenceRef(
                    CERTIFICATE_FILENAME,
                    "confirm_channel",
                    f"confirm_channel={confirm_channel!r}" if confirm_channel else "confirm_channel absent",
                ).to_dict(),
            ],
            "gaps": []
            if asi01_present
            else [
                "Missing approval.json and/or certificate-bound approver/confirm_channel",
            ],
        }
    )

    # OWASP ASI05 — versioned allowlist + audit of generation/runs
    policy = cert.get("policy") if isinstance(cert, dict) else None
    asi05_present = bool(
        (policy_present or isinstance(policy, dict))
        and events_present
        and has(CERTIFICATE_FILENAME, EVENTS_FILENAME)
    )
    controls.append(
        {
            "id": "OWASP-ASI05",
            "framework": "OWASP Agentic Top 10",
            "title": "Version-controlled auto-exec allowlist and audit of runs",
            "intent": (
                "Supporting evidence for a hash-bound policy/argv allowlist and "
                "hash-chained audit of generation and execution events."
            ),
            "status": _evidence_status(asi05_present),
            "evidence": [
                EvidenceRef(
                    "policy.json" if policy_present else CERTIFICATE_FILENAME,
                    "policy" if isinstance(policy, dict) else None,
                    "Hash-bound workspace policy / argv allowlist when configured",
                ).to_dict(),
                EvidenceRef(
                    EVENTS_FILENAME,
                    None,
                    "Append-only hash-chained event log covering approve/run/postflight",
                ).to_dict(),
            ],
            "gaps": []
            if asi05_present
            else [
                "Missing policy binding and/or events.jsonl audit trail",
            ],
        }
    )

    # NIST agent-identity tenets
    ttl = None
    if isinstance(cert, dict):
        ttl = cert.get("approval_expires_at_unix")
    nist_hitl = asi01_present
    controls.append(
        {
            "id": "NIST-AGENT-ID-HITL",
            "framework": "NIST agent-identity tenets",
            "title": "Human-in-the-loop triggers",
            "intent": (
                "Supporting evidence that elevated execution requires an explicit "
                "human approval trigger before launch."
            ),
            "status": _evidence_status(nist_hitl),
            "evidence": [
                EvidenceRef(
                    CERTIFICATE_FILENAME,
                    "approver",
                    "Certificate-bound human approver when present",
                ).to_dict(),
            ],
            "gaps": [] if nist_hitl else ["No certificate-bound human approval evidence"],
        }
    )

    mandate_present = bool(contract_present and has(CERTIFICATE_FILENAME) and isinstance(cert, dict))
    controls.append(
        {
            "id": "NIST-AGENT-ID-MANDATE",
            "framework": "NIST agent-identity tenets",
            "title": "Signed / attenuated mandate",
            "intent": (
                "Supporting evidence for a narrow, hash-bound run contract "
                "(attenuated mandate) optionally covered by receipt signatures "
                "or in-toto/DSSE attestation."
            ),
            "status": _evidence_status(mandate_present),
            "evidence": [
                EvidenceRef(
                    "contract.json" if contract_present else CERTIFICATE_FILENAME,
                    "contract_hash",
                    "Approved contract hash bound into the certificate",
                ).to_dict(),
                EvidenceRef(
                    "attestation.intoto.json" if attestation_present else CERTIFICATE_FILENAME,
                    None,
                    "Optional in-toto/DSSE attestation when included",
                ).to_dict(),
            ],
            "gaps": [] if mandate_present else ["Contract and/or certificate missing"],
        }
    )

    short_lived = bool(mandate_present and ttl is not None)
    controls.append(
        {
            "id": "NIST-AGENT-ID-SHORT-LIVED",
            "framework": "NIST agent-identity tenets",
            "title": "Short-lived / revocable authorization",
            "intent": (
                "Supporting evidence for time-bounded approval (TTL expiry) and "
                "one-approved-run lease semantics recorded in state/events."
            ),
            "status": _evidence_status(short_lived),
            "evidence": [
                EvidenceRef(
                    CERTIFICATE_FILENAME,
                    "approval_expires_at_unix",
                    f"approval_expires_at_unix={ttl!r}" if ttl is not None else "TTL absent",
                ).to_dict(),
                EvidenceRef(
                    STATE_FILENAME if STATE_FILENAME in pack_files else CERTIFICATE_FILENAME,
                    "phase",
                    "Run phase / lease lifecycle recorded in state.json when present",
                ).to_dict(),
            ],
            "gaps": []
            if short_lived
            else ["Missing approval expiry on certificate (TTL not recorded)"],
        }
    )

    questionnaire = [
        {
            "id": "SOC2-CC-CHANGE-AUDIT",
            "framework": "SOC 2 (deployer questionnaire support)",
            "title": "Change / execution audit trail",
            "framing": "supporting_evidence_for",
            "status": _evidence_status(events_present and has(CERTIFICATE_FILENAME)),
            "evidence": [
                EvidenceRef(EVENTS_FILENAME, None, "Hash-chained execution events").to_dict(),
                EvidenceRef(CERTIFICATE_FILENAME, "certificate_id", "Tamper-evident receipt").to_dict(),
            ],
            "disclaimer": _POSITIONING,
        },
        {
            "id": "ISO42001-HUMAN-OVERSIGHT",
            "framework": "ISO 42001 (deployer questionnaire support)",
            "title": "Human oversight of AI system operation",
            "framing": "supporting_evidence_for",
            "status": _evidence_status(asi01_present),
            "evidence": [
                EvidenceRef(
                    CERTIFICATE_FILENAME,
                    "approver",
                    "Human approver bound into the receipt when present",
                ).to_dict(),
            ],
            "disclaimer": _POSITIONING,
        },
        {
            "id": "EU-AIA-ART12-RECORDKEEPING",
            "framework": "EU AI Act Art. 12 (deployer-side record-keeping support)",
            "title": "Automatic recording of relevant process events",
            "framing": "supporting_evidence_for",
            "status": _evidence_status(events_present and has(CERTIFICATE_FILENAME)),
            "evidence": [
                EvidenceRef(EVENTS_FILENAME, None, "Append-only event log").to_dict(),
                EvidenceRef(CERTIFICATE_FILENAME, None, "Issued run certificate").to_dict(),
            ],
            "disclaimer": (
                "Supporting evidence for deployer-side record-keeping questionnaires. "
                "Not a claim of AI Act compliance."
            ),
        },
        {
            "id": "EU-AIA-ART14-HUMAN-OVERSIGHT",
            "framework": "EU AI Act Art. 14 (deployer-side human oversight support)",
            "title": "Human oversight measures for high-risk AI use",
            "framing": "supporting_evidence_for",
            "status": _evidence_status(asi01_present and short_lived),
            "evidence": [
                EvidenceRef(CERTIFICATE_FILENAME, "approver", "Human approval gate").to_dict(),
                EvidenceRef(
                    CERTIFICATE_FILENAME,
                    "approval_expires_at_unix",
                    "Time-bounded authorization when recorded",
                ).to_dict(),
            ],
            "disclaimer": (
                "Supporting evidence for deployer-side oversight questionnaires. "
                "Not a claim of AI Act compliance."
            ),
        },
    ]

    missing = [
        c["id"]
        for c in controls
        if c["status"] == "evidence_missing"
    ] + [
        q["id"]
        for q in questionnaire
        if q["status"] == "evidence_missing"
    ]

    return {
        "kind": "control_mapping_report",
        "schema_version": CONTROL_MAPPING_SCHEMA_VERSION,
        "created_at": _utc_now(),
        "positioning": _POSITIONING,
        "self_description_notice": _SELF_DESCRIPTION_NOTICE,
        "not_a_certification": True,
        "not_a_compliance_claim": True,
        "framing": "supporting_evidence_for",
        "controls": controls,
        "questionnaire_support": questionnaire,
        "missing_evidence_ids": missing,
        "ok": len(missing) == 0,
    }


def render_control_mapping_markdown(report: dict[str, Any]) -> str:
    """Render the control-mapping report as markdown."""
    lines = [
        "# RunSpecimen Audit Pack — Control Mapping",
        "",
        f"> {report.get('positioning')}",
        "",
        f"**Framing:** `{report.get('framing')}` (never `compliant_with`)",
        f"**Not a certification:** `{report.get('not_a_certification')}`",
        f"**Not a compliance claim:** `{report.get('not_a_compliance_claim')}`",
        "",
        "## Control mappings",
        "",
    ]
    for ctrl in report.get("controls", []):
        lines.append(f"### {ctrl['id']} — {ctrl['title']}")
        lines.append("")
        lines.append(f"- Framework: {ctrl['framework']}")
        lines.append(f"- Status: `{ctrl['status']}`")
        lines.append(f"- Intent: {ctrl['intent']}")
        lines.append("- Evidence:")
        for ev in ctrl.get("evidence", []):
            field = f" field `{ev['field']}`" if ev.get("field") else ""
            lines.append(f"  - `{ev['path']}`{field}: {ev['note']}")
        if ctrl.get("gaps"):
            lines.append("- Gaps:")
            for gap in ctrl["gaps"]:
                lines.append(f"  - {gap}")
        lines.append("")

    lines.extend(
        [
            "## Questionnaire support (deployer-side)",
            "",
            "These rows are **supporting evidence for** questionnaires. They are "
            "**not** assertions of SOC 2, ISO 42001, or EU AI Act compliance.",
            "",
        ]
    )
    for row in report.get("questionnaire_support", []):
        lines.append(f"### {row['id']} — {row['title']}")
        lines.append("")
        lines.append(f"- Framework: {row['framework']}")
        lines.append(f"- Status: `{row['status']}`")
        lines.append(f"- Framing: `{row.get('framing')}`")
        lines.append(f"- Disclaimer: {row.get('disclaimer')}")
        lines.append("- Evidence:")
        for ev in row.get("evidence", []):
            field = f" field `{ev['field']}`" if ev.get("field") else ""
            lines.append(f"  - `{ev['path']}`{field}: {ev['note']}")
        lines.append("")

    missing = report.get("missing_evidence_ids") or []
    lines.append("## Missing evidence (fail closed)")
    lines.append("")
    if missing:
        for mid in missing:
            lines.append(f"- `{mid}`")
    else:
        lines.append("- None — every listed control has backing evidence in this pack.")
    lines.append("")
    lines.append(f"_{report.get('self_description_notice')}_")
    lines.append("")
    return "\n".join(lines)


def build_dependency_closure(cert: dict[str, Any] | None) -> dict[str, Any]:
    """Capture runtime dependency closure from the certificate (no network)."""
    runtime = cert.get("runtime") if isinstance(cert, dict) else None
    if not isinstance(runtime, dict):
        return {
            "kind": "dependency_closure",
            "schema_version": 1,
            "status": "evidence_missing",
            "components": [],
            "note": "Certificate runtime provenance absent; closure unavailable.",
        }

    components: list[dict[str, Any]] = []
    exe = runtime.get("resolved_executable")
    if isinstance(exe, str):
        components.append(
            {
                "type": "executable",
                "name": exe,
                "sha256": runtime.get("executable_sha256"),
            }
        )
    interp = runtime.get("interpreter")
    if isinstance(interp, str):
        components.append(
            {
                "type": "interpreter",
                "name": interp,
                "sha256": runtime.get("interpreter_sha256"),
            }
        )
    libs = runtime.get("linked_libraries")
    lib_hashes = runtime.get("library_hashes")
    if isinstance(libs, list):
        hash_map = lib_hashes if isinstance(lib_hashes, dict) else {}
        for lib in libs:
            if not isinstance(lib, str):
                continue
            components.append(
                {
                    "type": "shared_library",
                    "name": lib,
                    "sha256": hash_map.get(lib),
                }
            )
    if runtime.get("capture_libs_error"):
        note = f"Library capture residual: {runtime['capture_libs_error']}"
    else:
        note = (
            "Closure taken from certificate runtime provenance at issuance. "
            "Not a complete OS package inventory."
        )
    return {
        "kind": "dependency_closure",
        "schema_version": 1,
        "status": "evidence_present" if components else "evidence_missing",
        "runtime_id": runtime.get("runtime_id"),
        "components": components,
        "env_allowlist": runtime.get("env_allowlist"),
        "env_hash": runtime.get("env_hash"),
        "libraries_hash": runtime.get("libraries_hash"),
        "note": note,
    }


def build_sbom(closure: dict[str, Any], *, cert: dict[str, Any] | None) -> dict[str, Any]:
    """Export a CycloneDX-shaped SBOM component list from the dependency closure."""
    components = []
    for item in closure.get("components") or []:
        purl_type = {
            "executable": "file",
            "interpreter": "file",
            "shared_library": "file",
        }.get(str(item.get("type")), "file")
        name = str(item.get("name") or "unknown")
        comp: dict[str, Any] = {
            "type": "file",
            "name": name,
            "bom-ref": f"{purl_type}:{name}",
        }
        digest = item.get("sha256")
        if isinstance(digest, str):
            comp["hashes"] = [{"alg": "SHA-256", "content": digest}]
        components.append(comp)

    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "timestamp": _utc_now(),
            "tools": [{"vendor": "RunSpecimen", "name": "audit-pack", "version": "local"}],
            "component": {
                "type": "application",
                "name": "runspecimen-run",
                "version": (cert or {}).get("run_id", "unknown"),
            },
            "properties": [
                {"name": "runspecimen:schema_kind", "value": SBOM_SCHEMA_KIND},
                {
                    "name": "runspecimen:note",
                    "value": (
                        "Runtime dependency SBOM derived from certificate provenance. "
                        "Not a complete product SBOM or vulnerability scan."
                    ),
                },
            ],
        },
        "components": components,
    }


def build_aibom(
    *,
    cert: dict[str, Any] | None,
    contract_doc: dict[str, Any] | None,
    policy_present: bool,
    engine_version: str,
) -> dict[str, Any]:
    """Export an AIBOM-style document for the agent run under audit.

    Covers the orchestrated agent step (contract/mandate), human oversight,
    and tooling — not a claim that a foundation model was evaluated.
    """
    components: list[dict[str, Any]] = [
        {
            "type": "tool",
            "name": "RunSpecimen",
            "version": engine_version,
            "description": "Local human-approved run orchestrator and evidence engine",
        }
    ]
    if isinstance(cert, dict):
        components.append(
            {
                "type": "process",
                "name": "approved_run",
                "bom-ref": f"run:{cert.get('campaign_id')}/{cert.get('run_id')}",
                "properties": [
                    {"name": "certificate_id", "value": cert.get("certificate_id")},
                    {"name": "contract_hash", "value": cert.get("contract_hash")},
                    {"name": "source_hash", "value": cert.get("source_hash")},
                    {"name": "confirm_channel", "value": cert.get("confirm_channel")},
                ],
            }
        )
        runtime = cert.get("runtime")
        if isinstance(runtime, dict):
            components.append(
                {
                    "type": "runtime",
                    "name": runtime.get("resolved_executable") or runtime.get("argv0"),
                    "bom-ref": f"runtime:{runtime.get('runtime_id')}",
                    "hashes": (
                        [{"alg": "SHA-256", "content": runtime["executable_sha256"]}]
                        if runtime.get("executable_sha256")
                        else []
                    ),
                }
            )
    if isinstance(contract_doc, dict):
        components.append(
            {
                "type": "mandate",
                "name": "run_contract",
                "bom-ref": f"contract:{contract_doc.get('run_id')}",
                "properties": [
                    {"name": "campaign_id", "value": contract_doc.get("campaign_id")},
                    {"name": "run_id", "value": contract_doc.get("run_id")},
                    {"name": "argv", "value": json.dumps(contract_doc.get("argv"))},
                ],
            }
        )
    return {
        "bomFormat": "RunSpecimen-AIBOM",
        "specVersion": "1.0",
        "schema_kind": AIBOM_SCHEMA_KIND,
        "version": 1,
        "metadata": {
            "timestamp": _utc_now(),
            "note": (
                "AI/agent bill of materials for one approved RunSpecimen step. "
                "Supporting evidence for deployer questionnaires; not a model card "
                "and not a claim about foundation-model safety."
            ),
            "policy_included": policy_present,
        },
        "components": components,
    }


def verify_audit_pack(pack_dir: Path) -> dict[str, Any]:
    """Offline verification of an Audit Pack directory (no network)."""
    pack_dir = Path(pack_dir).resolve()
    manifest_path = pack_dir / "pack_manifest.json"
    if not manifest_path.is_file():
        raise AuditPackError("pack_manifest.json missing")
    manifest = read_json(manifest_path)
    if manifest.get("kind") != AUDIT_PACK_KIND:
        raise AuditPackError(f"unexpected pack kind: {manifest.get('kind')!r}")

    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise AuditPackError("pack_manifest.files missing or empty")

    errors: list[str] = []
    for rel, expected in sorted(files.items()):
        if rel == "pack_manifest.json":
            continue
        path = pack_dir / rel
        if not path.is_file():
            errors.append(f"missing file: {rel}")
            continue
        got = sha256_file(path)
        if got != expected:
            errors.append(f"digest mismatch: {rel}")

    cert_path = pack_dir / CERTIFICATE_FILENAME
    if cert_path.is_file():
        cert = read_json(cert_path)
        recomputed = sha256_bytes(canonical_json_bytes(certificate_id_material(cert)))
        if recomputed != cert.get("certificate_id"):
            errors.append("certificate_id mismatch (tampered certificate body)")

    events_path = pack_dir / EVENTS_FILENAME
    if events_path.is_file():
        log = EventLog(events_path)
        ok, msg = log.verify_chain()
        if not ok:
            errors.append(f"event chain invalid: {msg}")

    mapping_path = pack_dir / "control_mapping.json"
    if mapping_path.is_file():
        mapping = read_json(mapping_path)
        if mapping.get("framing") != "supporting_evidence_for":
            errors.append("control_mapping framing must be supporting_evidence_for")
        if mapping.get("not_a_compliance_claim") is not True:
            errors.append("control_mapping must set not_a_compliance_claim=true")
        for ctrl in mapping.get("controls") or []:
            if ctrl.get("status") not in {
                "evidence_present",
                "evidence_missing",
                "evidence_optional_absent",
            }:
                errors.append(f"unknown control status for {ctrl.get('id')}")
            if ctrl.get("status") == "evidence_missing" and not ctrl.get("gaps"):
                errors.append(f"missing evidence without gaps for {ctrl.get('id')}")

    if errors:
        return {
            "ok": False,
            "pack_dir": str(pack_dir),
            "errors": errors,
            "self_description_notice": _SELF_DESCRIPTION_NOTICE,
            "positioning": _POSITIONING,
        }
    return {
        "ok": True,
        "pack_dir": str(pack_dir),
        "checks": [
            "file_digests",
            "certificate_id",
            "event_chain",
            "control_mapping_honesty",
        ],
        "self_description_notice": _SELF_DESCRIPTION_NOTICE,
        "positioning": _POSITIONING,
        "live_provenance_checked": False,
        "note": (
            "Offline pack integrity only. Live output/provenance verification "
            "requires the original workspace via runspecimen verify."
        ),
    }


def _maybe_include_attestation(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    contract_path: Path | None,
    dest: Path,
    include_attestation: bool,
) -> bool:
    if not include_attestation:
        state_dir = run_state_dir(workspace, campaign_id, run_id)
        for name in ("attestation.intoto.json", "attestation.anchoring.json"):
            if _copy_file(state_dir / name, dest / name):
                pass
        return (dest / "attestation.intoto.json").is_file()

    try:
        from runspecimen.attest import attest_run
    except ImportError:
        state_dir = run_state_dir(workspace, campaign_id, run_id)
        return _copy_file(
            state_dir / "attestation.intoto.json", dest / "attestation.intoto.json"
        )

    try:
        attest_run(
            workspace=workspace,
            campaign_id=campaign_id,
            run_id=run_id,
            contract_path=contract_path,
            output_path=dest / "attestation.intoto.json",
        )
        return True
    except Exception:
        # Fail soft for attestation inclusion: pack still builds; mapping marks gap.
        state_dir = run_state_dir(workspace, campaign_id, run_id)
        return _copy_file(
            state_dir / "attestation.intoto.json", dest / "attestation.intoto.json"
        )


def write_audit_pack(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    out_dir: Path,
    contract_path: Path | None = None,
    include_chain: bool = False,
    include_attestation: bool = True,
    zip_archive: bool = True,
    require_complete_controls: bool = False,
) -> dict[str, Any]:
    """Build an Audit Pack archive outside the workspace.

    Layout (directory, optionally zipped):
      pack_manifest.json
      manifest.json                 # incident bundle manifest
      state.json / events.jsonl / approval.json / certificate.json / ...
      contract.json                # when --contract provided
      policy.json                  # when contract binds a policy file
      attestation.intoto.json      # when available / generated (PART A)
      dependency_closure.json
      sbom.cdx.json
      aibom.json
      control_mapping.json
      CONTROL_MAPPING.md
      offline_verify.py
      verify.json                  # when run is postflighted
    """
    from runspecimen import __version__ as engine_version

    workspace = resolve_workspace(workspace)
    dest = assert_retention_destination(workspace, out_dir)
    if dest.exists() and any(dest.iterdir()):
        raise AuditPackError(f"audit pack destination is not empty: {dest}")
    ensure_dir(dest)

    # Base evidence: Community incident bundle (receipts, approvals, verifier output).
    bundle_manifest = write_incident_bundle(
        workspace=workspace,
        campaign_id=campaign_id,
        run_id=run_id,
        out_dir=dest,
        contract_path=contract_path,
        include_chain=include_chain,
    )

    state_dir = run_state_dir(workspace, campaign_id, run_id)
    cert = load_certificate(state_dir)
    state = load_state(state_dir) if (state_dir / STATE_FILENAME).exists() else {}
    confirm_channel = confirm_channel_from_state_dir(state_dir)

    contract_doc: dict[str, Any] | None = None
    policy_present = False
    if contract_path is not None:
        contract = load_contract(contract_path)
        contract_doc = read_json(Path(contract_path))
        _write_json(dest / "contract.json", contract_doc)
        if contract.policy is not None:
            from runspecimen.paths import ensure_within

            policy_src = ensure_within(
                workspace, Path(contract.policy.path), label="policy.path"
            )
            if policy_src.is_file():
                shutil.copy2(policy_src, dest / "policy.json")
                policy_present = True

    attestation_present = _maybe_include_attestation(
        workspace=workspace,
        campaign_id=campaign_id,
        run_id=run_id,
        contract_path=contract_path,
        dest=dest,
        include_attestation=include_attestation,
    )

    closure = build_dependency_closure(cert)
    _write_json(dest / "dependency_closure.json", closure)
    sbom = build_sbom(closure, cert=cert)
    _write_json(dest / "sbom.cdx.json", sbom)
    aibom = build_aibom(
        cert=cert,
        contract_doc=contract_doc,
        policy_present=policy_present,
        engine_version=engine_version,
    )
    _write_json(dest / "aibom.json", aibom)

    pack_files_preview = {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()}
    mapping = build_control_mapping(
        pack_files=pack_files_preview,
        cert=cert,
        approval_present=(dest / APPROVAL_FILENAME).is_file(),
        policy_present=policy_present or bool(isinstance(cert, dict) and cert.get("policy")),
        contract_present=(dest / "contract.json").is_file(),
        events_present=(dest / EVENTS_FILENAME).is_file(),
        attestation_present=attestation_present,
        confirm_channel=confirm_channel,
    )
    _write_json(dest / "control_mapping.json", mapping)
    (dest / "CONTROL_MAPPING.md").write_text(
        render_control_mapping_markdown(mapping), encoding="utf-8"
    )

    verifier_path = dest / "offline_verify.py"
    verifier_path.write_text(_OFFLINE_VERIFY_SCRIPT, encoding="utf-8")
    verifier_path.chmod(verifier_path.stat().st_mode | 0o111)

    # README for the pack
    (dest / "README.md").write_text(
        "\n".join(
            [
                "# RunSpecimen Audit Pack",
                "",
                _POSITIONING,
                "",
                _SELF_DESCRIPTION_NOTICE,
                "",
                "## Offline verify",
                "",
                "```bash",
                "python3 offline_verify.py .",
                "# or, with RunSpecimen installed:",
                "runspecimen audit-pack verify --pack .",
                "```",
                "",
                "Offline verify checks pack digests, certificate_id, and the event "
                "chain. It does not recheck live workspace provenance.",
                "",
            ]
        ),
        encoding="utf-8",
    )

    file_digests = _collect_file_digests(dest)
    pack_manifest: dict[str, Any] = {
        "product": "RunSpecimen",
        "kind": AUDIT_PACK_KIND,
        "schema_version": AUDIT_PACK_SCHEMA_VERSION,
        "campaign_id": campaign_id,
        "run_id": run_id,
        "created_at": _utc_now(),
        "engine_version": engine_version,
        "phase": state.get("phase") or bundle_manifest.get("phase"),
        "confirm_channel": confirm_channel,
        "certificate_id": cert.get("certificate_id") if cert else None,
        "positioning": _POSITIONING,
        "self_description_notice": _SELF_DESCRIPTION_NOTICE,
        "not_a_certification": True,
        "not_a_compliance_claim": True,
        "not_proof_of_workload_correctness": True,
        "bundle_kind": bundle_manifest.get("kind"),
        "control_mapping_ok": mapping.get("ok"),
        "missing_evidence_ids": mapping.get("missing_evidence_ids"),
        "files": file_digests,
        "attestation_included": attestation_present,
        "sbom": "sbom.cdx.json",
        "aibom": "aibom.json",
        "dependency_closure": "dependency_closure.json",
        "control_mapping": "control_mapping.json",
        "offline_verifier": "offline_verify.py",
    }
    _write_json(dest / "pack_manifest.json", pack_manifest)

    # Recompute digests including pack_manifest itself for the returned summary,
    # but keep pack_manifest.files excluding itself (verifier skips it).
    zip_path: Path | None = None
    if zip_archive:
        zip_path = dest.with_suffix(dest.suffix + ".zip") if dest.suffix else Path(str(dest) + ".zip")
        if zip_path.exists():
            raise AuditPackError(f"zip destination already exists: {zip_path}")
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(dest.rglob("*")):
                if path.is_file():
                    zf.write(path, arcname=path.relative_to(dest).as_posix())
        pack_manifest["zip_path"] = str(zip_path)
        pack_manifest["zip_sha256"] = sha256_file(zip_path)
        _write_json(dest / "pack_manifest.json", pack_manifest)

    verification = verify_audit_pack(dest)
    if require_complete_controls and not mapping.get("ok"):
        raise AuditPackError(
            "audit pack control mapping has missing evidence: "
            + ", ".join(mapping.get("missing_evidence_ids") or [])
        )

    return {
        "ok": verification.get("ok", False) and (
            mapping.get("ok") if require_complete_controls else True
        ),
        "kind": AUDIT_PACK_KIND,
        "pack_dir": str(dest),
        "zip_path": str(zip_path) if zip_path else None,
        "zip_sha256": pack_manifest.get("zip_sha256"),
        "campaign_id": campaign_id,
        "run_id": run_id,
        "certificate_id": pack_manifest.get("certificate_id"),
        "control_mapping_ok": mapping.get("ok"),
        "missing_evidence_ids": mapping.get("missing_evidence_ids"),
        "attestation_included": attestation_present,
        "verification": verification,
        "positioning": _POSITIONING,
        "self_description_notice": _SELF_DESCRIPTION_NOTICE,
        "files": sorted(file_digests),
    }
