"""CLI parsers and handlers for ADR-005 evidence expansion commands."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from runspecimen.contract import load_contract
from runspecimen.errors import RunSpecimenError
from runspecimen.present import emit_result


def _want_pretty(args: argparse.Namespace) -> bool:
    """Extract pretty flag from args, defaulting to False."""
    return bool(getattr(args, "pretty", False))


def _color_mode(args: argparse.Namespace) -> str:
    """Extract color mode from args, defaulting to 'auto'."""
    return str(getattr(args, "color", "auto") or "auto")


def _cli_context(args: argparse.Namespace) -> dict[str, Any]:
    """Build CLI context dict for emit_result."""
    ctx: dict[str, Any] = {"command": getattr(args, "command", None)}
    workspace = getattr(args, "workspace", None)
    if workspace is not None:
        ctx["workspace"] = str(workspace)
    return ctx


def _emit(
    payload: object,
    args: argparse.Namespace,
    *,
    kind: str,
    json_kwargs: dict[str, Any] | None = None,
) -> None:
    """Emit output using the standard CLI output infrastructure.

    Uses emit_result for consistent handling of --pretty and --color flags.
    """
    kwargs = {"indent": 2, "sort_keys": True, "default": str}
    if json_kwargs:
        kwargs.update(json_kwargs)
    emit_result(
        payload,
        pretty=_want_pretty(args),
        color=_color_mode(args),
        kind=kind,
        context=_cli_context(args),
        json_kwargs=kwargs,
    )


def register_expansion_parsers(sub: Any) -> None:
    # requirements
    p_req = sub.add_parser(
        "requirements",
        help="Validate/run task manifests and emit evidence reports (not verify)",
    )
    req_sub = p_req.add_subparsers(dest="requirements_command", required=True)
    p_req_val = req_sub.add_parser("validate", help="Validate a task manifest")
    p_req_val.add_argument("--manifest", type=Path, required=True)
    p_req_check = req_sub.add_parser(
        "check",
        help=(
            "Run configured checks and write an evidence report. "
            "Exit 0 when checks_passed is true (passed and final_state_certifiable). "
            "receipt_bound stays false until postflight and does not change authenticity. "
            "Exit 1 when the checks did not pass. Exit 2 when the check is refused."
        ),
    )
    _ws(p_req_check)
    p_req_check.add_argument("--contract", type=Path, required=True)
    p_req_check.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Task manifest (defaults to contract.task_manifest.path when bound)",
    )
    p_req_check.add_argument(
        "--write-attestation",
        action="store_true",
        help="Also write a linked evidence_attestation digest document",
    )
    p_req_rep = req_sub.add_parser("report", help="Show stored evidence report + CI summary")
    _ws(p_req_rep)
    p_req_rep.add_argument("--campaign-id", required=True)
    p_req_rep.add_argument("--run-id", required=True)

    # freshness
    p_fr = sub.add_parser(
        "freshness",
        help="Evaluate evidence applicability (separate from verify)",
    )
    fr_sub = p_fr.add_subparsers(dest="freshness_command", required=True)
    p_fr_check = fr_sub.add_parser(
        "check",
        help="On-demand freshness / applicability; writes freshness_report.json",
    )
    _ws(p_fr_check)
    p_fr_check.add_argument("--contract", type=Path, required=True)
    p_fr_check.add_argument("--manifest", type=Path, default=None)
    p_fr_eval = fr_sub.add_parser(
        "evaluate",
        help="Compute freshness / applicability without writing a report",
    )
    _ws(p_fr_eval)
    p_fr_eval.add_argument("--contract", type=Path, required=True)
    p_fr_eval.add_argument("--manifest", type=Path, default=None)
    p_fr_show = fr_sub.add_parser(
        "show",
        help="Show the stored freshness report without recomputing or writing",
    )
    _ws(p_fr_show)
    p_fr_show.add_argument("--campaign-id", required=True)
    p_fr_show.add_argument("--run-id", required=True)

    # config
    p_cfg = sub.add_parser(
        "config",
        help="Inspect/preview/apply/export versioned config bundles (never silent)",
    )
    cfg_sub = p_cfg.add_subparsers(dest="config_command", required=True)
    p_cfg_ins = cfg_sub.add_parser("inspect", help="Same diagnostics surface as doctor+bundle")
    _ws(p_cfg_ins)
    p_cfg_prev = cfg_sub.add_parser("preview", help="Preview applying a config bundle")
    _ws(p_cfg_prev)
    p_cfg_prev.add_argument("--bundle", type=Path, required=True)
    p_cfg_apply = cfg_sub.add_parser("apply", help="Atomically apply a config bundle with backup")
    _ws(p_cfg_apply)
    p_cfg_apply.add_argument("--bundle", type=Path, required=True)
    p_cfg_exp = cfg_sub.add_parser("export", help="Export active bundle (secrets excluded)")
    _ws(p_cfg_exp)
    p_cfg_exp.add_argument("--out", type=Path, required=True)
    p_cfg_rb = cfg_sub.add_parser("rollback", help="Restore active bundle from a backup file")
    _ws(p_cfg_rb)
    p_cfg_rb.add_argument("--backup", type=Path, required=True)

    # decisions
    p_dec = sub.add_parser("decisions", help="Explicit decision provenance registry")
    dec_sub = p_dec.add_subparsers(dest="decisions_command", required=True)
    p_dec_cap = dec_sub.add_parser("capture", help="Capture a decision (explicit only)")
    _ws(p_dec_cap)
    p_dec_cap.add_argument("--id", required=True)
    p_dec_cap.add_argument("--rationale", required=True)
    p_dec_cap.add_argument("--classification", choices=("human", "agent"), required=True)
    p_dec_cap.add_argument("--source-ref", action="append", default=[])
    p_dec_cap.add_argument("--affected-requirement", action="append", default=[])
    p_dec_cap.add_argument("--affected-file", action="append", default=[])
    p_dec_cap.add_argument("--supersedes", default=None)
    p_dec_list = dec_sub.add_parser("list", help="List decisions")
    _ws(p_dec_list)
    p_dec_search = dec_sub.add_parser("search", help="Search decisions")
    _ws(p_dec_search)
    p_dec_search.add_argument("--query", required=True)
    p_dec_show = dec_sub.add_parser("show", help="Show one decision")
    _ws(p_dec_show)
    p_dec_show.add_argument("--id", required=True)
    p_dec_flags = dec_sub.add_parser("review-flags", help="Flag decisions with changed inputs")
    _ws(p_dec_flags)

    # snapshot
    p_snap = sub.add_parser(
        "snapshot",
        help="Local verifiable snapshots (restore defaults to a separate directory)",
    )
    snap_sub = p_snap.add_subparsers(dest="snapshot_command", required=True)
    p_snap_c = snap_sub.add_parser("create", help="Create a local_tar snapshot of source roots")
    _ws(p_snap_c)
    p_snap_c.add_argument("--id", required=True)
    p_snap_c.add_argument("--contract", type=Path, required=True)
    p_snap_p = snap_sub.add_parser("preview-restore", help="Preview restore without writing")
    _ws(p_snap_p)
    p_snap_p.add_argument("--id", required=True)
    p_snap_p.add_argument(
        "--dest",
        type=Path,
        required=True,
        help="Destination directory (use a path outside the workspace)",
    )
    p_snap_r = snap_sub.add_parser("restore", help="Restore archive to a separate directory")
    _ws(p_snap_r)
    p_snap_r.add_argument("--id", required=True)
    p_snap_r.add_argument("--dest", type=Path, required=True)
    p_snap_cmp = snap_sub.add_parser("compare", help="Compare snapshot source hash to workspace")
    _ws(p_snap_cmp)
    p_snap_cmp.add_argument("--id", required=True)

    # usage
    p_usage = sub.add_parser(
        "usage",
        help="Import/summarize external usage (unknown stays unknown; no hard enforcement)",
    )
    usage_sub = p_usage.add_subparsers(dest="usage_command", required=True)
    p_u_imp = usage_sub.add_parser("import", help="Idempotent import from a documented export")
    _ws(p_u_imp)
    p_u_imp.add_argument("--provider", default="local_json")
    p_u_imp.add_argument("--export", type=Path, required=True)
    p_u_sum = usage_sub.add_parser("summarize", help="Summaries by provider/task/campaign/project")
    _ws(p_u_sum)

    # coordination
    p_coord = sub.add_parser(
        "coordination",
        help="Bounded multi-repo readiness (two-repo first slice; no auto-merge)",
    )
    coord_sub = p_coord.add_subparsers(dest="coordination_command", required=True)
    p_c_val = coord_sub.add_parser("validate", help="Validate a coordination plan")
    p_c_val.add_argument("--plan", type=Path, required=True)
    p_c_ready = coord_sub.add_parser("readiness", help="Aggregate readiness from evidence")
    p_c_ready.add_argument("--plan", type=Path, required=True)

    # eval
    p_eval = sub.add_parser(
        "eval",
        help="Workflow regression evaluation (local deterministic suite)",
    )
    eval_sub = p_eval.add_subparsers(dest="eval_command", required=True)
    p_e_run = eval_sub.add_parser("run", help="Run an eval suite in disposable workspaces")
    _ws(p_e_run)
    p_e_run.add_argument("--suite", type=Path, required=True)
    p_e_cmp = eval_sub.add_parser("compare", help="Compare baseline vs candidate eval results")
    p_e_cmp.add_argument("--baseline", type=Path, required=True)
    p_e_cmp.add_argument("--candidate", type=Path, required=True)
    p_e_complete = eval_sub.add_parser(
        "complete",
        help="Resolve one text input against an opt-in fastpath config (no model)",
    )
    _ws(p_e_complete)
    p_e_complete.add_argument("--config", type=Path, required=True)
    p_e_complete.add_argument("--input", required=True)
    p_e_iva = eval_sub.add_parser(
        "integrity-verify-attestation",
        help="Verify a benchmark_attestation artifact_digest offline (Eval Integrity Mode)",
    )
    p_e_iva.add_argument("--attestation", type=Path, required=True)
    p_e_iva.add_argument("--expected-contract-digest", default=None)
    p_e_iva.add_argument("--expected-model-id", default=None)
    p_e_iva.add_argument("--expected-dataset-digest", default=None)
    p_e_iva.add_argument("--expected-grader-digest", default=None)
    p_e_isa = eval_sub.add_parser(
        "integrity-sign-attestation",
        help="HMAC-sign a benchmark attestation (shared-secret MAC; not Ed25519)",
    )
    _ws(p_e_isa)
    p_e_isa.add_argument("--attestation", type=Path, required=True)
    p_e_isa.add_argument("--key-id", required=True)
    p_e_isa.add_argument("--output", type=Path, default=None)
    p_e_ivs = eval_sub.add_parser(
        "integrity-verify-signed",
        help="Verify an HMAC-signed benchmark attestation envelope",
    )
    _ws(p_e_ivs)
    p_e_ivs.add_argument("--signed", type=Path, required=True)
    p_e_ivs.add_argument("--key-id", required=True)
    p_e_ivs.add_argument("--expected-contract-digest", default=None)
    p_e_ivs.add_argument("--expected-model-id", default=None)
    p_e_ivs.add_argument("--expected-dataset-digest", default=None)
    p_e_ivs.add_argument("--expected-grader-digest", default=None)

    # scenes (ten-scene local demo harness)
    p_scenes = sub.add_parser(
        "scenes",
        help="Run the local ten-scene evidence demo (never types APPROVE)",
    )
    _ws(p_scenes)
    p_scenes.add_argument(
        "--prepare-only",
        action="store_true",
        help="Only materialize fixtures and print human APPROVE instructions",
    )

    # reproduce (AI-found vuln PoC receipts; wraps existing certificate/verify)
    p_repro = sub.add_parser(
        "reproduce",
        help=(
            "Emit/verify a reproduction receipt for a PoC run "
            "(wraps existing certificate; not proof the vuln is real)"
        ),
        description=(
            "After the normal approve → preflight → run → postflight → verify "
            "ceremony, wrap the verified certificate in a scoped "
            "reproduction_receipt sidecar. Proves a specific PoC ran under "
            "approved, bounded, unmodified conditions. Does not prove the "
            "vulnerability is real, exploitable in production, or that the "
            "code is safe. See docs/REPRODUCTION_RECEIPTS.md."
        ),
    )
    repro_sub = p_repro.add_subparsers(dest="reproduce_command", required=True)

    p_re_emit = repro_sub.add_parser(
        "emit",
        help="Verify the run, then write a reproduction_receipt sidecar",
    )
    _ws(p_re_emit)
    p_re_emit.add_argument("--campaign-id", required=True)
    p_re_emit.add_argument("--run-id", required=True)
    p_re_emit.add_argument(
        "--contract",
        type=Path,
        default=None,
        help="Optional contract for live provenance re-check during emit",
    )
    p_re_emit.add_argument("--title", required=True, help="Short claim title")
    p_re_emit.add_argument(
        "--target-digest",
        required=True,
        help="Pinned SHA-256 of the vulnerable target (hex; optional sha256: prefix)",
    )
    p_re_emit.add_argument("--target-label", default=None, help="Human label for the target")
    p_re_emit.add_argument("--advisory-id", default=None, help="Optional CVE/GHSA/advisory id")
    p_re_emit.add_argument("--notes", default=None, help="Optional researcher notes")
    p_re_emit.add_argument(
        "--assert-exit-code",
        type=int,
        default=None,
        help="Require certificate exit_code to equal this value",
    )
    p_re_emit.add_argument(
        "--assert-run-result",
        default=None,
        help="Require certificate run_result to equal this value",
    )
    p_re_emit.add_argument(
        "--signed-certificate",
        type=Path,
        default=None,
        help="Optional path to an already-signed certificate blob (HMAC/Ed25519)",
    )
    p_re_emit.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output path (default: .runspecimen/runs/.../reproduction_receipt.json)",
    )

    p_re_verify = repro_sub.add_parser(
        "verify",
        help="Re-verify the bound run and check the reproduction sidecar",
    )
    _ws(p_re_verify)
    p_re_verify.add_argument("--campaign-id", required=True)
    p_re_verify.add_argument("--run-id", required=True)
    p_re_verify.add_argument("--contract", type=Path, default=None)
    p_re_verify.add_argument(
        "--receipt",
        type=Path,
        default=None,
        help="Path to reproduction_receipt.json (default: under the run state dir)",
    )
    p_re_verify.add_argument(
        "--require-live-provenance",
        action="store_true",
        help="Require --contract and rehash live provenance",
    )

    p_re_show = repro_sub.add_parser(
        "show",
        help="Print a recorded reproduction receipt (not live verify)",
    )
    p_re_show.add_argument("--receipt", type=Path, required=True)

    p_re_pack = repro_sub.add_parser(
        "pack",
        help="Export a portable pack a third party can verify offline",
    )
    _ws(p_re_pack)
    p_re_pack.add_argument("--campaign-id", required=True)
    p_re_pack.add_argument("--run-id", required=True)
    p_re_pack.add_argument("--out", type=Path, required=True)
    p_re_pack.add_argument("--contract", type=Path, default=None)
    p_re_pack.add_argument(
        "--no-outputs",
        action="store_true",
        help="Omit copying recorded output files into the pack",
    )

    p_re_vpack = repro_sub.add_parser(
        "verify-pack",
        help="Verify a portable reproduction pack (offline-friendly)",
    )
    p_re_vpack.add_argument("--pack", type=Path, required=True)
    p_re_vpack.add_argument(
        "--skip-live-provenance",
        action="store_true",
        help="Do not require live contract/source rehash even when contract.json is present",
    )


    # human-presence (opt-in proof of human presence at approval time)
    p_hp = sub.add_parser(
        "human-presence",
        help=(
            "Emit/verify an opt-in human_presence_receipt sidecar "
            "(not identity proof; not an OS sandbox)"
        ),
        description=(
            "After a real-terminal approve (or remote-human confirm), optionally "
            "capture a signed human-presence attestation bound to that approval. "
            "Proves a presence attestation was produced and verified under "
            "approved, bounded conditions. Does not prove the specific human's "
            "identity, that they understood what they approved, or that no human "
            "was coerced. Secure Enclave is a documented interface that fails "
            "closed without a real helper (never fakes hardware). See "
            "docs/HUMAN_PRESENCE.md."
        ),
    )
    hp_sub = p_hp.add_subparsers(dest="human_presence_command", required=True)

    p_hp_challenge = hp_sub.add_parser(
        "challenge",
        help="Write a time-bound challenge nonce bound to the live approval",
    )
    _ws(p_hp_challenge)
    p_hp_challenge.add_argument("--campaign-id", required=True)
    p_hp_challenge.add_argument("--run-id", required=True)
    p_hp_challenge.add_argument(
        "--method",
        choices=("tty_challenge", "secure_enclave", "software_mock"),
        default="tty_challenge",
        help="Attestation method to bind into the challenge (default: tty_challenge)",
    )
    p_hp_challenge.add_argument(
        "--ttl-sec",
        type=int,
        default=120,
        help="Challenge lifetime in seconds (default: 120)",
    )

    p_hp_emit = hp_sub.add_parser(
        "emit",
        help="Complete attestation and write human_presence_receipt.json",
    )
    _ws(p_hp_emit)
    p_hp_emit.add_argument("--campaign-id", required=True)
    p_hp_emit.add_argument("--run-id", required=True)
    p_hp_emit.add_argument(
        "--method",
        choices=("tty_challenge", "secure_enclave", "software_mock"),
        default="tty_challenge",
        help="Attestation method (default: tty_challenge)",
    )
    p_hp_emit.add_argument(
        "--ttl-sec",
        type=int,
        default=120,
        help="Challenge lifetime when creating a fresh challenge (default: 120)",
    )
    p_hp_emit.add_argument(
        "--reuse-challenge",
        action="store_true",
        help="Reuse a pending challenge file instead of creating a new one",
    )
    p_hp_emit.add_argument(
        "--helper",
        type=Path,
        default=None,
        help="Optional Secure Enclave companion helper path (fail-closed if missing)",
    )
    p_hp_emit.add_argument(
        "--allow-software-mock",
        action="store_true",
        help="Allow software_mock method (test-only; never claims Secure Enclave)",
    )
    p_hp_emit.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output path (default: .runspecimen/runs/.../human_presence_receipt.json)",
    )

    p_hp_verify = hp_sub.add_parser(
        "verify",
        help="Verify the human-presence sidecar against the live approval",
    )
    _ws(p_hp_verify)
    p_hp_verify.add_argument("--campaign-id", required=True)
    p_hp_verify.add_argument("--run-id", required=True)
    p_hp_verify.add_argument(
        "--receipt",
        type=Path,
        default=None,
        help="Path to human_presence_receipt.json (default: under the run state dir)",
    )
    p_hp_verify.add_argument(
        "--verify-key",
        type=Path,
        default=None,
        help="HMAC verifying key document (default: human_presence_<key_id>.hmac.key)",
    )
    p_hp_verify.add_argument(
        "--allow-software-mock",
        action="store_true",
        help="Allow verifying a software-test mock receipt (tests only)",
    )

    p_hp_show = hp_sub.add_parser(
        "show",
        help="Print a recorded human-presence receipt (not live verify)",
    )
    p_hp_show.add_argument("--receipt", type=Path, required=True)

    # mcp-pin (tool-definition pinning + tool-call receipts; ADR-005 sidecar)
    p_mcp = sub.add_parser(
        "mcp-pin",
        help=(
            "Pin MCP tool definitions and emit tool-call receipts "
            "(does not change certificate.json; not proof the server is safe)"
        ),
    )
    mcp_sub = p_mcp.add_subparsers(dest="mcp_pin_command", required=True)

    p_cap = mcp_sub.add_parser(
        "capture",
        help="Capture and pin in-scope MCP tool definitions + server identity",
    )
    _ws(p_cap)
    p_cap.add_argument("--campaign-id", required=True)
    p_cap.add_argument("--run-id", required=True)
    p_cap.add_argument("--contract", type=Path, default=None)
    p_cap.add_argument(
        "--adapter",
        type=Path,
        default=None,
        help="Path to the narrow RunSpecimen MCP adapter script",
    )
    p_cap.add_argument(
        "--tools-json",
        type=Path,
        default=None,
        help="Offline catalog JSON {server, tools} (mutually exclusive with --adapter)",
    )

    p_assert = mcp_sub.add_parser(
        "assert",
        help="Re-hash the live catalog and refuse on drift from stored pins",
    )
    _ws(p_assert)
    p_assert.add_argument("--campaign-id", required=True)
    p_assert.add_argument("--run-id", required=True)
    p_assert.add_argument("--adapter", type=Path, default=None)
    p_assert.add_argument("--tools-json", type=Path, default=None)

    p_check = mcp_sub.add_parser(
        "check-call",
        help="Verify one live tool definition at invocation time (fail closed)",
    )
    _ws(p_check)
    p_check.add_argument("--campaign-id", required=True)
    p_check.add_argument("--run-id", required=True)
    p_check.add_argument("--tool", required=True)
    p_check.add_argument(
        "--definition-json",
        type=Path,
        required=True,
        help="JSON file with the live tool definition (name/description/inputSchema)",
    )
    p_check.add_argument(
        "--server-json",
        type=Path,
        default=None,
        help="Optional JSON file with live server identity",
    )

    p_emit = mcp_sub.add_parser(
        "emit",
        help="Write mcp_tool_pin_receipt sidecar from stored pins + call log",
    )
    _ws(p_emit)
    p_emit.add_argument("--campaign-id", required=True)
    p_emit.add_argument("--run-id", required=True)
    p_emit.add_argument("--out", type=Path, default=None)

    p_ver = mcp_sub.add_parser(
        "verify",
        help="Verify an mcp_tool_pin_receipt sidecar (not certificate verify)",
    )
    _ws(p_ver)
    p_ver.add_argument("--campaign-id", required=True)
    p_ver.add_argument("--run-id", required=True)
    p_ver.add_argument("--receipt", type=Path, default=None)
    p_ver.add_argument(
        "--require-live-catalog",
        action="store_true",
        help="Also re-check the live adapter/tools-json catalog against pins",
    )
    p_ver.add_argument("--adapter", type=Path, default=None)
    p_ver.add_argument("--tools-json", type=Path, default=None)

    p_show = mcp_sub.add_parser(
        "show",
        help="Show a recorded mcp_tool_pin_receipt without live verification",
    )
    p_show.add_argument("--receipt", type=Path, required=True)



    # attest (open attestation export)
    p_attest = sub.add_parser(
        "attest",
        help="Emit in-toto Statement v1 in DSSE envelope with RunSpecimen predicate",
        description=(
            "Generate a standard in-toto attestation from a verified run receipt. "
            "Verifiable with standard in-toto/DSSE tooling. Optionally anchor with "
            "RFC 3161 timestamp and/or Rekor transparency-log entry. "
            "If the signing key is accessible to the agent, the attestation is "
            "self-description, not independent proof."
        ),
    )
    attest_sub = p_attest.add_subparsers(dest="attest_command", required=True)

    p_att_emit = attest_sub.add_parser(
        "emit",
        help="Generate attestation from a verified run",
    )
    _ws(p_att_emit)
    p_att_emit.add_argument("--campaign-id", required=True)
    p_att_emit.add_argument("--run-id", required=True)
    p_att_emit.add_argument("--contract", type=Path, default=None)
    p_att_emit.add_argument(
        "--sign-key-id",
        default=None,
        help="Key ID for signing (HMAC or Ed25519)",
    )
    p_att_emit.add_argument(
        "--sign-scheme",
        choices=("hmac", "ed25519"),
        default="ed25519",
        help="Signing scheme (default: ed25519)",
    )
    p_att_emit.add_argument(
        "--rfc3161-tsa-url",
        default=None,
        help="RFC 3161 TSA URL for timestamp anchoring (network required)",
    )
    p_att_emit.add_argument(
        "--rekor",
        action="store_true",
        help="Submit to Rekor transparency log (network required)",
    )
    p_att_emit.add_argument(
        "--rekor-url",
        default="https://rekor.sigstore.dev",
        help="Rekor server URL (default: public Sigstore)",
    )
    p_att_emit.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output path (default: state_dir/attestation.intoto.json)",
    )

    p_att_verify = attest_sub.add_parser(
        "verify",
        help="Verify an attestation's envelope and signature",
    )
    _ws(p_att_verify)
    p_att_verify.add_argument("--attestation", type=Path, required=True)
    p_att_verify.add_argument(
        "--public-key",
        type=Path,
        default=None,
        help="Ed25519 public key file for signature verification",
    )
    p_att_verify.add_argument(
        "--key-id",
        default=None,
        help="HMAC key ID for signature verification",
    )

    p_att_show = attest_sub.add_parser(
        "show",
        help="Display attestation contents without verification",
    )
    p_att_show.add_argument("--attestation", type=Path, required=True)

    # audit-pack (paid Audit Pack — supporting evidence, not certification)
    p_audit = sub.add_parser(
        "audit-pack",
        help=(
            "Build a verifiable Audit Pack archive with control-mapping report, "
            "dependency closure, and SBOM/AIBOM export"
        ),
        description=(
            "Bundles receipts, contract, policy, approvals, optional in-toto "
            "attestation, dependency closure, SBOM/AIBOM, and an offline verifier "
            "into one archive. Emits a control-mapping report framed as "
            "supporting evidence for OWASP ASI01/ASI05, NIST agent-identity "
            "tenets, and SOC 2 / ISO 42001 / EU AI Act Art. 12/14 deployer-side "
            "questionnaires — never as a compliance claim. Not a certification "
            "and not proof of workload correctness."
        ),
    )
    audit_sub = p_audit.add_subparsers(dest="audit_pack_command", required=True)

    p_audit_build = audit_sub.add_parser(
        "build",
        help="Build an Audit Pack outside the workspace",
    )
    _ws(p_audit_build)
    p_audit_build.add_argument("--campaign-id", required=True)
    p_audit_build.add_argument("--run-id", required=True)
    p_audit_build.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Empty destination directory outside the workspace",
    )
    p_audit_build.add_argument("--contract", type=Path, default=None)
    p_audit_build.add_argument(
        "--chain",
        action="store_true",
        help="Include predecessor run packs under predecessors/",
    )
    p_audit_build.add_argument(
        "--no-attestation",
        action="store_true",
        help="Do not emit/include an in-toto attestation in the pack",
    )
    p_audit_build.add_argument(
        "--no-zip",
        action="store_true",
        help="Skip writing the companion .zip archive",
    )
    p_audit_build.add_argument(
        "--require-complete-controls",
        action="store_true",
        help="Refuse to finish when any mapped control lacks backing evidence",
    )

    p_audit_verify = audit_sub.add_parser(
        "verify",
        help="Offline-verify an Audit Pack directory (no network)",
    )
    p_audit_verify.add_argument(
        "--pack",
        type=Path,
        required=True,
        help="Path to an Audit Pack directory",
    )



    # hybrid-sign (PQ-agile hybrid signature receipts; additive sidecar)
    p_hs = sub.add_parser(
        "hybrid-sign",
        help=(
            "Sign/verify optional hybrid PQ signature receipts "
            "(crypto-agility; not an OS sandbox; not unbreakable PQ)"
        ),
        description=(
            "Emit or verify an additive hybrid_signature_receipt sidecar that "
            "can carry classical (HMAC or Ed25519) and optional post-quantum "
            "(ML-DSA-65) signatures under a named algorithm suite. Provides "
            "crypto-agility and optional hybrid PQ signatures under approved, "
            "bounded conditions. Does not prove the chosen PQ algorithm is "
            "unbreakable; security depends on key management and the algorithms "
            "selected. Missing PQ backends fail closed (no silent downgrade). "
            "Does not redesign certificate.json. See docs/PQ_HYBRID_RECEIPTS.md."
        ),
    )
    hs_sub = p_hs.add_subparsers(dest="hybrid_sign_command", required=True)

    p_hs_suites = hs_sub.add_parser(
        "suites",
        help="List named algorithm suites and PQ provider availability",
    )

    p_hs_keygen = hs_sub.add_parser(
        "keygen",
        help="Generate classical and/or PQ keys for a named suite",
    )
    _ws(p_hs_keygen)
    p_hs_keygen.add_argument(
        "--suite",
        required=True,
        help="Named algorithm suite (see hybrid-sign suites)",
    )
    p_hs_keygen.add_argument("--classical-key-id", default=None)
    p_hs_keygen.add_argument("--pq-key-id", default=None)
    p_hs_keygen.add_argument(
        "--allow-software-mock",
        action="store_true",
        help="Allow software-mock PQ keys (test-only; never real ML-DSA)",
    )

    p_hs_sign = hs_sub.add_parser(
        "sign",
        help="Sign a certificate into a hybrid_signature_receipt sidecar",
    )
    _ws(p_hs_sign)
    p_hs_sign.add_argument("--certificate", type=Path, required=True)
    p_hs_sign.add_argument(
        "--suite",
        required=True,
        help="Named algorithm suite",
    )
    p_hs_sign.add_argument(
        "--mode",
        choices=("classical", "pq", "hybrid"),
        default="hybrid",
        help="classical-only, pq-only, or hybrid (default: hybrid)",
    )
    p_hs_sign.add_argument("--classical-key-id", default=None)
    p_hs_sign.add_argument("--pq-key-id", default=None)
    p_hs_sign.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output path (default: under the run state dir)",
    )
    p_hs_sign.add_argument(
        "--allow-software-mock",
        action="store_true",
        help="Allow software-mock PQ signatures (test-only)",
    )

    p_hs_verify = hs_sub.add_parser(
        "verify",
        help="Verify a hybrid_signature_receipt (classical / pq / hybrid)",
    )
    _ws(p_hs_verify)
    p_hs_verify.add_argument("--receipt", type=Path, required=True)
    p_hs_verify.add_argument(
        "--mode",
        choices=("classical", "pq", "hybrid"),
        default="hybrid",
        help="Require classical-only, pq-only, or both (default: hybrid)",
    )
    p_hs_verify.add_argument(
        "--classical-key-id",
        default=None,
        help="Workspace HMAC key id for classical HMAC verify",
    )
    p_hs_verify.add_argument(
        "--ed25519-public-key",
        type=Path,
        default=None,
        help="Trusted Ed25519 public key file (hex) for classical Ed25519",
    )
    p_hs_verify.add_argument(
        "--pq-public-key",
        type=Path,
        default=None,
        help="Trusted PQ public key JSON/hex for PQ verify",
    )
    p_hs_verify.add_argument(
        "--pq-key-id",
        default=None,
        help="Workspace PQ key id (needed for software-mock verify)",
    )
    p_hs_verify.add_argument(
        "--require-pq",
        action="store_true",
        help="Fail closed if PQ is not checked (default for mode=pq|hybrid)",
    )
    p_hs_verify.add_argument(
        "--allow-software-mock",
        action="store_true",
        help="Allow verifying software-test mock PQ (tests only)",
    )

    p_hs_show = hs_sub.add_parser(
        "show",
        help="Print a recorded hybrid signature receipt (not live verify)",
    )
    p_hs_show.add_argument("--receipt", type=Path, required=True)



def _ws(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--workspace",
        type=Path,
        default=Path.cwd(),
        help="Workspace root",
    )


def handle_expansion(args: argparse.Namespace, workspace: Path) -> int | None:
    """Return exit code if handled, or None to fall through."""
    cmd = args.command
    if cmd == "requirements":
        return _requirements(args, workspace)
    if cmd == "freshness":
        return _freshness(args, workspace)
    if cmd == "config":
        return _config(args, workspace)
    if cmd == "decisions":
        return _decisions(args, workspace)
    if cmd == "snapshot":
        return _snapshot(args, workspace)
    if cmd == "usage":
        return _usage(args, workspace)
    if cmd == "coordination":
        return _coordination(args)
    if cmd == "eval":
        return _eval(args, workspace)
    if cmd == "scenes":
        from runspecimen.scenes import run_scenes

        result = run_scenes(workspace=workspace, prepare_only=bool(args.prepare_only))
        _emit(result, args, kind="scenes")
        return 0 if result.get("ok") else 1
    if cmd == "reproduce":
        return _reproduce(args, workspace)
    if cmd == "human-presence":
        return _human_presence(args, workspace)
    if cmd == "mcp-pin":
        return _mcp_pin(args, workspace)
    if cmd == "attest":
        return _attest(args, workspace)
    if cmd == "audit-pack":
        return _audit_pack(args, workspace)
    if cmd == "hybrid-sign":
        return _hybrid_sign(args, workspace)
    return None


def _requirements(args: argparse.Namespace, workspace: Path) -> int:
    from runspecimen.requirements import (
        AuthorizationError,
        build_evidence_attestation,
        ci_machine_report,
        load_evidence_report,
        load_task_manifest,
        run_requirements,
        write_evidence_attestation,
        write_evidence_report,
        OUTCOME_PASSED,
    )

    if args.requirements_command == "validate":
        manifest = load_task_manifest(args.manifest)
        _emit(
            {
                "ok": True,
                "manifest_id": manifest.id,
                "manifest_hash": manifest.manifest_hash,
                "requirements": [r.id for r in manifest.requirements],
                "providers_needed": sorted(
                    {r.check.provider for r in manifest.requirements if r.check}
                ),
            },
            args,
            kind="requirements",
        )
        return 0
    if args.requirements_command == "check":
        contract = load_contract(args.contract)
        if args.manifest is not None:
            manifest = load_task_manifest(args.manifest)
        elif contract.task_manifest is not None:
            from runspecimen.paths import ensure_within

            mpath = ensure_within(
                workspace, Path(contract.task_manifest.path), label="task_manifest.path"
            )
            manifest = load_task_manifest(mpath)
        else:
            raise RunSpecimenError(
                "requirements check requires --manifest or a contract.task_manifest binding"
            )
        try:
            report = run_requirements(
                workspace=workspace, contract=contract, manifest=manifest
            )
        except AuthorizationError as exc:
            out = {
                "ok": False,
                "refused": True,
                "error": str(exc),
                "hint": (
                    "Bind task_manifest on the contract, then run the ordinary "
                    "approve → preflight → run lifecycle on a real TTY. "
                    "Agents must not type APPROVE. Unapproved check commands never execute."
                ),
            }
            _emit(out, args, kind="requirements")
            return 2
        path = write_evidence_report(
            workspace, contract.campaign_id, contract.run_id, report
        )
        att_path = None
        if args.write_attestation:
            att = build_evidence_attestation(report)
            att_path = write_evidence_attestation(
                workspace, contract.campaign_id, contract.run_id, att
            )
        annotated = load_evidence_report(
            workspace, contract.campaign_id, contract.run_id
        )
        checks_passed = (
            annotated.get("aggregate_outcome") == OUTCOME_PASSED
            and annotated.get("final_state_certifiable") is True
        )
        receipt_bound = annotated.get("authenticity") == "receipt_bound"
        out = {
            "ok": checks_passed,
            "checks_passed": checks_passed,
            "receipt_bound": receipt_bound,
            "evidence_report": str(path),
            "attestation": str(att_path) if att_path else None,
            "ci": ci_machine_report(annotated),
            "report": annotated,
        }
        _emit(out, args, kind="requirements")
        return 0 if checks_passed else 1
    if args.requirements_command == "report":
        report = load_evidence_report(workspace, args.campaign_id, args.run_id)
        _emit(
            {"report": report, "ci": ci_machine_report(report)},
            args,
            kind="requirements",
        )
        return 0
    raise RunSpecimenError(f"unknown requirements command: {args.requirements_command}")


def _freshness(args: argparse.Namespace, workspace: Path) -> int:
    from runspecimen.freshness import check_freshness_for_run, write_freshness_report
    from runspecimen.paths import ensure_within
    from runspecimen.requirements import load_task_manifest

    if args.freshness_command == "show":
        from runspecimen.freshness import load_freshness_report

        report = load_freshness_report(workspace, args.campaign_id, args.run_id)
        _emit({"report": report}, args, kind="freshness")
        return 0
    if args.freshness_command not in {"check", "evaluate"}:
        raise RunSpecimenError(f"unknown freshness command: {args.freshness_command}")
    contract = load_contract(args.contract)
    manifest = None
    if args.manifest is not None:
        manifest = load_task_manifest(args.manifest)
    elif contract.task_manifest is not None:
        mpath = ensure_within(
            workspace, Path(contract.task_manifest.path), label="task_manifest.path"
        )
        manifest = load_task_manifest(mpath)
    report = check_freshness_for_run(
        workspace=workspace, contract=contract, manifest=manifest
    )
    if args.freshness_command == "evaluate":
        _emit({"wrote": False, "report": report}, args, kind="freshness")
        return 0 if report.get("applicability") == "applicable" else 1
    path = write_freshness_report(
        workspace, contract.campaign_id, contract.run_id, report
    )
    _emit({"freshness_report": str(path), "report": report}, args, kind="freshness")
    return 0 if report.get("applicability") == "applicable" else 1


def _config(args: argparse.Namespace, workspace: Path) -> int:
    from runspecimen.atomic import read_json
    from runspecimen.configsync import (
        apply_bundle,
        export_bundle,
        inspect_environment,
        preview_apply,
        rollback_bundle,
    )

    if args.config_command == "inspect":
        _emit(inspect_environment(workspace=workspace), args, kind="config")
        return 0
    if args.config_command == "preview":
        bundle = read_json(args.bundle)
        _emit(preview_apply(workspace, bundle), args, kind="config")
        return 0
    if args.config_command == "apply":
        bundle = read_json(args.bundle)
        _emit(apply_bundle(workspace, bundle), args, kind="config")
        return 0
    if args.config_command == "export":
        _emit(export_bundle(workspace, args.out), args, kind="config")
        return 0
    if args.config_command == "rollback":
        _emit(rollback_bundle(workspace, args.backup), args, kind="config")
        return 0
    raise RunSpecimenError(f"unknown config command: {args.config_command}")


def _decisions(args: argparse.Namespace, workspace: Path) -> int:
    from runspecimen.decisions import (
        capture_decision,
        list_decisions,
        load_decision,
        review_flags,
        search_decisions,
    )

    if args.decisions_command == "capture":
        doc = capture_decision(
            workspace=workspace,
            decision_id=args.id,
            rationale=args.rationale,
            classification=args.classification,
            source_refs=list(args.source_ref),
            affected_requirements=list(args.affected_requirement),
            affected_files=list(args.affected_file),
            supersedes=args.supersedes,
        )
        _emit(doc, args, kind="decisions")
        return 0
    if args.decisions_command == "list":
        _emit(list_decisions(workspace), args, kind="decisions")
        return 0
    if args.decisions_command == "search":
        _emit(search_decisions(workspace, args.query), args, kind="decisions")
        return 0
    if args.decisions_command == "show":
        _emit(load_decision(workspace, args.id), args, kind="decisions")
        return 0
    if args.decisions_command == "review-flags":
        _emit(review_flags(workspace), args, kind="decisions")
        return 0
    raise RunSpecimenError(f"unknown decisions command: {args.decisions_command}")


def _snapshot(args: argparse.Namespace, workspace: Path) -> int:
    from runspecimen.snapshot import (
        compare_snapshot_to_workspace,
        get_snapshot_provider,
        load_snapshot_record,
    )

    provider = get_snapshot_provider("local_tar")
    if args.snapshot_command == "create":
        contract = load_contract(args.contract)
        record = provider.create(
            workspace=workspace,
            snapshot_id=args.id,
            roots=list(contract.source.roots),
            excludes=list(contract.source.excludes),
        )
        _emit(record, args, kind="snapshot")
        return 0
    record = load_snapshot_record(workspace, args.id)
    if args.snapshot_command == "preview-restore":
        _emit(
            provider.preview_restore(workspace=workspace, record=record, dest=args.dest),
            args,
            kind="snapshot",
        )
        return 0
    if args.snapshot_command == "restore":
        _emit(
            provider.restore(workspace=workspace, record=record, dest=args.dest),
            args,
            kind="snapshot",
        )
        return 0
    if args.snapshot_command == "compare":
        _emit(
            compare_snapshot_to_workspace(workspace, record),
            args,
            kind="snapshot",
        )
        return 0
    raise RunSpecimenError(f"unknown snapshot command: {args.snapshot_command}")


def _usage(args: argparse.Namespace, workspace: Path) -> int:
    from runspecimen.usage import import_usage, summarize_usage

    if args.usage_command == "import":
        _emit(
            import_usage(
                workspace=workspace,
                provider_name=args.provider,
                export_path=args.export,
            ),
            args,
            kind="usage",
        )
        return 0
    if args.usage_command == "summarize":
        _emit(summarize_usage(workspace), args, kind="usage")
        return 0
    raise RunSpecimenError(f"unknown usage command: {args.usage_command}")


def _coordination(args: argparse.Namespace) -> int:
    from runspecimen.coordination import (
        evaluate_readiness,
        load_coordination_plan,
        parse_coordination_plan,
    )
    from runspecimen.artifact import bind_artifact_digest

    plan = load_coordination_plan(args.plan)
    if args.coordination_command == "validate":
        parsed = parse_coordination_plan(plan)
        if "artifact_digest" not in parsed:
            parsed = bind_artifact_digest(parsed)
        _emit({"ok": True, "plan": parsed}, args, kind="coordination")
        return 0
    if args.coordination_command == "readiness":
        result = evaluate_readiness(plan)
        _emit(result, args, kind="coordination")
        return 0 if result.get("ready") else 1
    raise RunSpecimenError(f"unknown coordination command: {args.coordination_command}")


def _eval(args: argparse.Namespace, workspace: Path) -> int:
    from runspecimen.atomic import read_json
    from runspecimen.evalsuite import (
        compare_eval_results,
        load_eval_suite,
        run_eval_suite,
        write_eval_result,
    )
    from runspecimen.artifact import bind_artifact_digest

    if args.eval_command == "run":
        suite = load_eval_suite(args.suite)
        if "artifact_digest" not in suite:
            suite = bind_artifact_digest(suite)
        result = run_eval_suite(workspace=workspace, suite=suite)
        path = write_eval_result(workspace, result)
        _emit({"result_path": str(path), "result": result}, args, kind="eval")
        return 0 if result.get("passed_deterministic") else 1
    if args.eval_command == "complete":
        from runspecimen.fastpath import complete_fastpath_request, load_fastpath_config

        compiled = load_fastpath_config(args.config)
        result = complete_fastpath_request(
            workspace=workspace, text=args.input, config=compiled
        )
        _emit(result, args, kind="eval")
        return 0
    if args.eval_command == "compare":
        baseline = read_json(args.baseline)
        candidate = read_json(args.candidate)
        cmp = compare_eval_results(baseline, candidate)
        _emit(cmp, args, kind="eval")
        drifted = bool(cmp.get("suite_digest_mismatch")) or bool(cmp.get("deltas"))
        return 1 if drifted else 0
    if args.eval_command == "integrity-verify-attestation":
        from runspecimen.eval_integrity import verify_attestation_offline

        attestation = read_json(args.attestation)
        result = verify_attestation_offline(
            attestation,
            expected_contract_digest=args.expected_contract_digest,
            expected_model_id=args.expected_model_id,
            expected_dataset_digest=args.expected_dataset_digest,
            expected_grader_digest=args.expected_grader_digest,
        )
        _emit(result, args, kind="eval-integrity")
        return 0 if result.get("ok") else 1
    if args.eval_command == "integrity-sign-attestation":
        from runspecimen.atomic import atomic_write_json
        from runspecimen.eval_integrity import sign_benchmark_attestation
        from runspecimen.signing import load_signing_key

        attestation = read_json(args.attestation)
        key = load_signing_key(workspace, args.key_id)
        signed = sign_benchmark_attestation(attestation, key)
        output = args.output
        if output is None:
            output = Path(str(args.attestation) + ".signed.json")
        atomic_write_json(output, signed)
        _emit({"signed_path": str(output), "signed": signed}, args, kind="eval-integrity")
        return 0
    if args.eval_command == "integrity-verify-signed":
        from runspecimen.eval_integrity import verify_signed_benchmark_attestation
        from runspecimen.signing import load_signing_key

        signed = read_json(args.signed)
        key = load_signing_key(workspace, args.key_id)
        result = verify_signed_benchmark_attestation(
            signed,
            key,
            expected_contract_digest=args.expected_contract_digest,
            expected_model_id=args.expected_model_id,
            expected_dataset_digest=args.expected_dataset_digest,
            expected_grader_digest=args.expected_grader_digest,
        )
        _emit(result, args, kind="eval-integrity")
        return 0 if result.get("ok") else 1
    raise RunSpecimenError(f"unknown eval command: {args.eval_command}")


def _reproduce(args: argparse.Namespace, workspace: Path) -> int:
    from runspecimen.reproduce import (
        emit_reproduction_receipt,
        show_reproduction_receipt,
        verify_reproduction_pack,
        verify_reproduction_receipt,
        write_reproduction_pack,
    )

    if args.reproduce_command == "show":
        result = show_reproduction_receipt(args.receipt)
        _emit(result, args, kind="reproduce")
        return 0
    if args.reproduce_command == "verify-pack":
        result = verify_reproduction_pack(
            pack_dir=args.pack,
            require_live_provenance=not bool(args.skip_live_provenance),
        )
        _emit(result, args, kind="reproduce")
        return 0 if result.get("ok") else 1

    if args.reproduce_command == "emit":
        contract = load_contract(args.contract) if args.contract is not None else None
        result = emit_reproduction_receipt(
            workspace=workspace,
            campaign_id=args.campaign_id,
            run_id=args.run_id,
            title=args.title,
            target_digest=args.target_digest,
            contract=contract,
            target_label=args.target_label,
            advisory_id=args.advisory_id,
            notes=args.notes,
            assert_exit_code=args.assert_exit_code,
            assert_run_result=args.assert_run_result,
            signed_certificate=args.signed_certificate,
            out_path=args.out,
        )
        _emit(result, args, kind="reproduce")
        return 0 if result.get("ok") else 1

    if args.reproduce_command == "verify":
        contract = load_contract(args.contract) if args.contract is not None else None
        if args.require_live_provenance and contract is None:
            raise RunSpecimenError("--require-live-provenance needs --contract")
        result = verify_reproduction_receipt(
            workspace=workspace,
            campaign_id=args.campaign_id,
            run_id=args.run_id,
            receipt_path=args.receipt,
            contract=contract,
            require_live_provenance=bool(args.require_live_provenance),
        )
        _emit(result, args, kind="reproduce")
        return 0 if result.get("ok") else 1

    if args.reproduce_command == "pack":
        manifest = write_reproduction_pack(
            workspace=workspace,
            campaign_id=args.campaign_id,
            run_id=args.run_id,
            out_dir=args.out,
            contract_path=args.contract,
            include_outputs=not bool(args.no_outputs),
        )
        _emit(manifest, args, kind="reproduce")
        return 0

    raise RunSpecimenError(f"unknown reproduce command: {args.reproduce_command}")

def _human_presence(args: argparse.Namespace, workspace: Path) -> int:
    from runspecimen.human_presence import (
        build_challenge,
        emit_human_presence_receipt,
        show_human_presence_receipt,
        verify_human_presence_receipt,
    )

    if args.human_presence_command == "show":
        result = show_human_presence_receipt(args.receipt)
        _emit(result, args, kind="human-presence")
        return 0

    if args.human_presence_command == "challenge":
        if args.method == "software_mock":
            raise RunSpecimenError(
                "software_mock challenges are test-only; use the Python API with "
                "allow_software_mock, not the public CLI challenge verb"
            )
        result = build_challenge(
            workspace=workspace,
            campaign_id=args.campaign_id,
            run_id=args.run_id,
            method=args.method,
            ttl_sec=int(args.ttl_sec),
        )
        _emit(result, args, kind="human-presence")
        return 0 if result.get("ok") else 1

    if args.human_presence_command == "emit":
        if args.method == "software_mock" and not bool(args.allow_software_mock):
            raise RunSpecimenError(
                "software_mock requires --allow-software-mock (test-only; "
                "never a Secure Enclave result)"
            )
        result = emit_human_presence_receipt(
            workspace=workspace,
            campaign_id=args.campaign_id,
            run_id=args.run_id,
            method=args.method,
            ttl_sec=int(args.ttl_sec),
            helper_path=args.helper,
            allow_software_mock=bool(args.allow_software_mock),
            reuse_challenge=bool(args.reuse_challenge),
            out_path=args.out,
        )
        _emit(result, args, kind="human-presence")
        return 0 if result.get("ok") else 1

    if args.human_presence_command == "verify":
        result = verify_human_presence_receipt(
            workspace=workspace,
            campaign_id=args.campaign_id,
            run_id=args.run_id,
            receipt_path=args.receipt,
            verify_key_path=args.verify_key,
            allow_software_mock=bool(args.allow_software_mock),
        )
        _emit(result, args, kind="human-presence")
        return 0 if result.get("ok") else 1

    raise RunSpecimenError(
        f"unknown human-presence command: {args.human_presence_command}"
    )

def _mcp_pin(args: argparse.Namespace, workspace: Path) -> int:
    from runspecimen.atomic import read_json
    from runspecimen.mcp_pinning import (
        assert_pins_unchanged,
        capture_pins,
        check_tool_call,
        emit_mcp_tool_pin_receipt,
        load_pin_document,
        mcp_tool_pins_path,
        resolve_catalog,
        show_mcp_tool_pin_receipt,
        verify_mcp_tool_pin_receipt,
    )
    from runspecimen.paths import run_state_dir

    if args.mcp_pin_command == "show":
        result = show_mcp_tool_pin_receipt(args.receipt)
        _emit(result, args, kind="mcp-pin")
        return 0

    if args.mcp_pin_command == "capture":
        contract_hash = None
        if args.contract is not None:
            contract = load_contract(args.contract)
            if contract.campaign_id != args.campaign_id or contract.run_id != args.run_id:
                raise RunSpecimenError(
                    "contract campaign_id/run_id do not match --campaign-id/--run-id"
                )
            contract_hash = contract.contract_hash
        result = capture_pins(
            workspace=workspace,
            campaign_id=args.campaign_id,
            run_id=args.run_id,
            contract_hash=contract_hash,
            adapter=args.adapter,
            tools_json=args.tools_json,
        )
        _emit(result, args, kind="mcp-pin")
        return 0

    if args.mcp_pin_command == "assert":
        state_dir = run_state_dir(workspace, args.campaign_id, args.run_id)
        pins = load_pin_document(mcp_tool_pins_path(state_dir))
        catalog = resolve_catalog(adapter=args.adapter, tools_json=args.tools_json)
        assert_pins_unchanged(pins, catalog)
        _emit(
            {
                "ok": True,
                "campaign_id": args.campaign_id,
                "run_id": args.run_id,
                "toolset_hash": pins.get("toolset_hash"),
                "server_identity_hash": pins.get("server_identity_hash"),
            },
            args,
            kind="mcp-pin",
        )
        return 0

    if args.mcp_pin_command == "check-call":
        definition = read_json(args.definition_json)
        if not isinstance(definition, dict):
            raise RunSpecimenError("--definition-json must contain a JSON object")
        server = None
        if args.server_json is not None:
            server = read_json(args.server_json)
            if not isinstance(server, dict):
                raise RunSpecimenError("--server-json must contain a JSON object")
        result = check_tool_call(
            workspace=workspace,
            campaign_id=args.campaign_id,
            run_id=args.run_id,
            tool_name=args.tool,
            live_definition=definition,
            live_server=server,
        )
        _emit(result, args, kind="mcp-pin")
        return 0

    if args.mcp_pin_command == "emit":
        result = emit_mcp_tool_pin_receipt(
            workspace=workspace,
            campaign_id=args.campaign_id,
            run_id=args.run_id,
            out_path=args.out,
        )
        _emit(result, args, kind="mcp-pin")
        return 0

    if args.mcp_pin_command == "verify":
        result = verify_mcp_tool_pin_receipt(
            workspace=workspace,
            campaign_id=args.campaign_id,
            run_id=args.run_id,
            receipt_path=args.receipt,
            require_live_catalog=bool(args.require_live_catalog),
            adapter=args.adapter,
            tools_json=args.tools_json,
        )
        _emit(result, args, kind="mcp-pin")
        return 0

    raise RunSpecimenError(f"unknown mcp-pin command: {args.mcp_pin_command}")



def _attest(args: argparse.Namespace, workspace: Path) -> int:
    from runspecimen.attest import (
        attest_run,
        load_attestation,
        verify_attestation,
    )

    if args.attest_command == "emit":
        result = attest_run(
            workspace=workspace,
            campaign_id=args.campaign_id,
            run_id=args.run_id,
            contract_path=args.contract,
            sign_key_id=args.sign_key_id,
            sign_scheme=args.sign_scheme,
            rfc3161_tsa_url=args.rfc3161_tsa_url,
            rekor=args.rekor,
            rekor_url=args.rekor_url,
            output_path=args.output,
        )
        _emit(result, args, kind="attest")
        return 0 if result.get("ok") else 1
    if args.attest_command == "verify":
        result = verify_attestation(
            attestation_path=args.attestation,
            workspace=workspace,
            public_key_path=args.public_key,
            key_id=args.key_id,
        )
        _emit(result, args, kind="attest")
        return 0 if result.get("ok") else 1
    if args.attest_command == "show":
        data = load_attestation(args.attestation)
        _emit(data, args, kind="attest")
        return 0
    raise RunSpecimenError(f"unknown attest command: {args.attest_command}")


def _audit_pack(args: argparse.Namespace, workspace: Path) -> int:
    from runspecimen.audit_pack import verify_audit_pack, write_audit_pack

    if args.audit_pack_command == "build":
        result = write_audit_pack(
            workspace=workspace,
            campaign_id=args.campaign_id,
            run_id=args.run_id,
            out_dir=args.out,
            contract_path=args.contract,
            include_chain=bool(args.chain),
            include_attestation=not bool(args.no_attestation),
            zip_archive=not bool(args.no_zip),
            require_complete_controls=bool(args.require_complete_controls),
        )
        _emit(result, args, kind="audit-pack")
        return 0 if result.get("ok") else 1
    if args.audit_pack_command == "verify":
        result = verify_audit_pack(args.pack)
        _emit(result, args, kind="audit-pack")
        return 0 if result.get("ok") else 1
    raise RunSpecimenError(f"unknown audit-pack command: {args.audit_pack_command}")

def _hybrid_sign(args: argparse.Namespace, workspace: Path) -> int:
    from runspecimen.atomic import read_json
    from runspecimen.hybrid_pq import (
        HybridPQError,
        emit_hybrid_receipt,
        keygen_hybrid,
        list_algorithm_suites,
        load_pq_keypair,
        load_pq_public_key,
        show_hybrid_receipt,
        verify_hybrid_receipt,
    )
    from runspecimen.signing import load_signing_key

    if args.hybrid_sign_command == "suites":
        rows = list_algorithm_suites()
        _emit(
            {
                "ok": True,
                "suites": rows,
                "note": (
                    "Named suites enable crypto-agility. Missing PQ backends "
                    "fail closed; software-mock is test-only and never a real "
                    "ML-DSA/SLH-DSA result."
                ),
            },
            args,
            kind="hybrid-sign",
        )
        return 0

    if args.hybrid_sign_command == "show":
        result = show_hybrid_receipt(args.receipt)
        _emit(result, args, kind="hybrid-sign")
        return 0 if result.get("ok") else 1

    if args.hybrid_sign_command == "keygen":
        result = keygen_hybrid(
            workspace,
            suite_name=args.suite,
            classical_key_id=args.classical_key_id,
            pq_key_id=args.pq_key_id,
            allow_software_mock=bool(args.allow_software_mock),
        )
        _emit(result, args, kind="hybrid-sign")
        return 0 if result.get("ok") else 1

    if args.hybrid_sign_command == "sign":
        cert = read_json(args.certificate)
        result = emit_hybrid_receipt(
            workspace=workspace,
            certificate=cert,
            suite_name=args.suite,
            mode=args.mode,
            classical_key_id=args.classical_key_id,
            pq_key_id=args.pq_key_id,
            output=args.out,
            allow_software_mock=bool(args.allow_software_mock),
        )
        _emit(result, args, kind="hybrid-sign")
        return 0 if result.get("ok") else 1

    if args.hybrid_sign_command == "verify":
        classical_key = None
        if args.classical_key_id:
            classical_key = load_signing_key(workspace, args.classical_key_id)
        ed_pub = None
        if args.ed25519_public_key is not None:
            from runspecimen.pubkey import load_ed25519_public_key_file

            ed_pub = load_ed25519_public_key_file(args.ed25519_public_key).hex()
        pq_pub = None
        pq_mock_key = None
        if args.pq_public_key is not None:
            meta = load_pq_public_key(args.pq_public_key)
            pq_pub = meta["public_key_hex"]
        if args.allow_software_mock and args.pq_public_key is None:
            # Tests may load mock private key via --classical-key-id sibling;
            # for CLI, require --pq-key-id through workspace when mock verify.
            pass
        # Optional: load mock private key from workspace when allowing mock.
        mock_key_id = getattr(args, "pq_key_id", None)
        if args.allow_software_mock and mock_key_id:
            pq_mock_key = load_pq_keypair(workspace, mock_key_id)
        elif args.allow_software_mock:
            # Infer key id from receipt when present.
            receipt_preview = read_json(args.receipt)
            block = receipt_preview.get("pq_signature") or {}
            kid = block.get("key_id")
            if kid:
                try:
                    pq_mock_key = load_pq_keypair(workspace, str(kid))
                except HybridPQError:
                    pq_mock_key = None
        result = verify_hybrid_receipt(
            receipt_path=args.receipt,
            mode=args.mode,
            classical_hmac_key=classical_key,
            classical_ed25519_public_key_hex=ed_pub,
            pq_public_key_hex=pq_pub,
            pq_mock_key=pq_mock_key,
            allow_software_mock=bool(args.allow_software_mock),
            require_pq=True if args.require_pq else None,
        )
        _emit(result, args, kind="hybrid-sign")
        return 0 if result.get("ok") else 1

    raise RunSpecimenError(f"unknown hybrid-sign command: {args.hybrid_sign_command}")
