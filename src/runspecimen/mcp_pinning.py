"""MCP tool-definition pinning and tool-call receipts.

Opt-in defense against MCP "rug-pull" where a connected server silently changes
a tool's name, description, input schema, or server identity between approval
and use. Pins are captured under the workspace lease; live calls re-hash and
fail closed on mismatch. Results bind into an ADR-005 sidecar
(``schema_kind: mcp_tool_pin_receipt``) — not into ``certificate.json``.

Honesty
-------
This detects and fails closed on changes to pinned MCP tool definitions under
approved, bounded conditions, and signs a record of tool calls under the
evidence-layer digest rules. It does **not** prove the MCP server is
trustworthy, that a pinned-but-malicious tool is safe, or that out-of-scope
tools were not used elsewhere. RunSpecimen remains tamper-evident provenance /
attestation infrastructure, not an OS sandbox.
"""

from __future__ import annotations

import importlib.util
import json
import os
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
from runspecimen.contract import Contract
from runspecimen.errors import ApprovalError, PreflightError, RunSpecimenError
from runspecimen.events import EventLog, utc_now_iso
from runspecimen.hashutil import canonical_json_bytes, sha256_bytes
from runspecimen.lease import hold_workspace_lease
from runspecimen.paths import ensure_dir, ensure_within, resolve_workspace, run_state_dir

MCP_TOOL_PIN_RECEIPT_FILENAME = "mcp_tool_pin_receipt.json"
MCP_TOOL_PINS_FILENAME = "mcp_tool_pins.json"
MCP_TOOL_CALLS_FILENAME = "mcp_tool_calls.jsonl"
MCP_PIN_SCHEMA_KIND = "mcp_tool_pin_receipt"
CURRENT_MCP_PIN_SCHEMA_VERSION = 1

# Working pin document (not an ADR-005 kind; receipt is the signed sidecar).
PINS_DOCUMENT_KIND = "mcp_tool_pins"

LIMITS_PROVES = (
    "Pinned MCP tool definitions (name, description, input schema) and server "
    "identity matched at capture and at each recorded invocation under the "
    "approved, bounded RunSpecimen ceremony for in-scope tools."
)
LIMITS_DOES_NOT_PROVE = (
    "The MCP server is trustworthy",
    "A pinned-but-malicious tool is safe",
    "Out-of-scope tools were not used elsewhere",
)

_LIMITS_DOC = {
    "proves": LIMITS_PROVES,
    "does_not_prove": list(LIMITS_DOES_NOT_PROVE),
    "note": (
        "This sidecar does not redesign certificate.json or signing schemas. "
        "It does not invent an OS sandbox. Scan-time tools (for example "
        "Invariant / Snyk MCP-Scan) warn at scan time; this feature enforces "
        "and records at run time for pinned definitions only."
    ),
}

_DEFAULT_ADAPTER_REL = Path("plugins/runspecimen/scripts/runspecimen_mcp.py")


class McpPinningError(RunSpecimenError):
    """MCP tool-definition pinning or receipt emit/verify failed."""


def mcp_tool_pins_path(state_dir: Path) -> Path:
    return state_dir / MCP_TOOL_PINS_FILENAME


def mcp_tool_calls_path(state_dir: Path) -> Path:
    return state_dir / MCP_TOOL_CALLS_FILENAME


def mcp_tool_pin_receipt_path(state_dir: Path) -> Path:
    return state_dir / MCP_TOOL_PIN_RECEIPT_FILENAME


def pinning_enabled(contract: Contract) -> bool:
    spec = getattr(contract, "mcp_tool_pinning", None)
    return bool(spec is not None and getattr(spec, "enabled", False))


def tool_definition_material(tool: dict[str, Any]) -> dict[str, Any]:
    """Canonical subset that a rug-pull would change."""
    if not isinstance(tool, dict):
        raise McpPinningError("tool definition must be a JSON object")
    name = tool.get("name")
    if not isinstance(name, str) or not name.strip():
        raise McpPinningError("tool definition requires a non-empty name")
    description = tool.get("description", "")
    if description is None:
        description = ""
    if not isinstance(description, str):
        raise McpPinningError(f"tool {name!r} description must be a string")
    schema = tool.get("inputSchema", tool.get("input_schema", {}))
    if schema is None:
        schema = {}
    if not isinstance(schema, dict):
        raise McpPinningError(f"tool {name!r} inputSchema must be an object")
    return {
        "name": name.strip(),
        "description": description,
        "inputSchema": schema,
    }


def hash_tool_definition(tool: dict[str, Any]) -> str:
    return sha256_bytes(canonical_json_bytes(tool_definition_material(tool)))


def server_identity_material(
    *,
    name: str,
    version: str,
    protocol_version: str,
) -> dict[str, str]:
    for label, value in (
        ("name", name),
        ("version", version),
        ("protocol_version", protocol_version),
    ):
        if not isinstance(value, str) or not value.strip():
            raise McpPinningError(f"server identity {label} must be a non-empty string")
    return {
        "name": name.strip(),
        "version": version.strip(),
        "protocol_version": protocol_version.strip(),
    }


def hash_server_identity(identity: dict[str, Any]) -> str:
    material = server_identity_material(
        name=str(identity.get("name", "")),
        version=str(identity.get("version", "")),
        protocol_version=str(
            identity.get("protocol_version", identity.get("protocolVersion", ""))
        ),
    )
    return sha256_bytes(canonical_json_bytes(material))


def default_adapter_path() -> Path:
    """Resolve the narrow Cursor/Codex/Antigravity adapter script."""
    env = os.environ.get("RUNSPECIMEN_MCP_ADAPTER")
    if env and env.strip():
        path = Path(env.strip()).expanduser()
        if not path.is_file():
            raise McpPinningError(f"RUNSPECIMEN_MCP_ADAPTER is not a file: {path}")
        return path.resolve()
    # Prefer repo-relative path when developing from a checkout.
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / _DEFAULT_ADAPTER_REL,  # <repo>/src/runspecimen/…
        Path.cwd() / _DEFAULT_ADAPTER_REL,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise McpPinningError(
        "MCP adapter script not found; set RUNSPECIMEN_MCP_ADAPTER or pass "
        "--adapter / --tools-json (fail closed)"
    )


def load_adapter_catalog(adapter_path: Path | None = None) -> dict[str, Any]:
    """Load server identity + TOOLS from the narrow stdio MCP adapter."""
    path = Path(adapter_path) if adapter_path is not None else default_adapter_path()
    if not path.is_file():
        raise McpPinningError(f"MCP adapter not found: {path}")
    spec = importlib.util.spec_from_file_location("runspecimen_mcp_pin_catalog", path)
    if spec is None or spec.loader is None:
        raise McpPinningError(f"cannot load MCP adapter: {path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 — fail closed on any load error
        raise McpPinningError(f"failed to load MCP adapter {path}: {exc}") from exc
    tools = getattr(module, "TOOLS", None)
    if not isinstance(tools, list) or not tools:
        raise McpPinningError(f"MCP adapter {path} exported empty or invalid TOOLS")
    identity = server_identity_material(
        name=str(getattr(module, "SERVER_NAME", "") or ""),
        version=str(getattr(module, "SERVER_VERSION", "") or ""),
        protocol_version=str(getattr(module, "PROTOCOL_VERSION", "") or ""),
    )
    normalized = [tool_definition_material(t) for t in tools]
    names = [t["name"] for t in normalized]
    if len(names) != len(set(names)):
        raise McpPinningError("MCP adapter TOOLS contains duplicate names")
    return {
        "adapter_path": str(path.resolve()),
        "server": identity,
        "server_identity_hash": hash_server_identity(identity),
        "tools": normalized,
    }


def load_tools_json(path: Path) -> dict[str, Any]:
    """Load a caller-supplied catalog (offline tests / non-default servers)."""
    path = Path(path)
    if not path.is_file():
        raise McpPinningError(f"tools JSON not found (fail closed): {path}")
    data = read_json(path)
    if not isinstance(data, dict):
        raise McpPinningError("tools JSON must be an object")
    server_raw = data.get("server")
    if not isinstance(server_raw, dict):
        raise McpPinningError("tools JSON requires a server object")
    tools_raw = data.get("tools")
    if not isinstance(tools_raw, list) or not tools_raw:
        raise McpPinningError("tools JSON requires a non-empty tools array")
    identity = server_identity_material(
        name=str(server_raw.get("name", "")),
        version=str(server_raw.get("version", "")),
        protocol_version=str(
            server_raw.get("protocol_version", server_raw.get("protocolVersion", ""))
        ),
    )
    tools = [tool_definition_material(t) for t in tools_raw]
    names = [t["name"] for t in tools]
    if len(names) != len(set(names)):
        raise McpPinningError("tools JSON contains duplicate tool names")
    return {
        "adapter_path": str(Path(path).resolve()),
        "server": identity,
        "server_identity_hash": hash_server_identity(identity),
        "tools": tools,
    }


def build_pin_document(
    *,
    campaign_id: str,
    run_id: str,
    catalog: dict[str, Any],
    contract_hash: str | None = None,
) -> dict[str, Any]:
    tools_out: list[dict[str, Any]] = []
    for tool in catalog["tools"]:
        material = tool_definition_material(tool)
        tools_out.append(
            {
                "name": material["name"],
                "definition_hash": hash_tool_definition(material),
                "definition": material,
            }
        )
    tools_out.sort(key=lambda item: item["name"])
    body: dict[str, Any] = {
        "kind": PINS_DOCUMENT_KIND,
        "captured_at": utc_now_iso(),
        "engine_version": __version__,
        "campaign_id": campaign_id,
        "run_id": run_id,
        "server": dict(catalog["server"]),
        "server_identity_hash": catalog["server_identity_hash"],
        "adapter_path": catalog.get("adapter_path"),
        "tools": tools_out,
        "toolset_hash": sha256_bytes(
            canonical_json_bytes(
                {
                    "server_identity_hash": catalog["server_identity_hash"],
                    "tools": [
                        {"name": t["name"], "definition_hash": t["definition_hash"]}
                        for t in tools_out
                    ],
                }
            )
        ),
        "limits": dict(_LIMITS_DOC),
    }
    if contract_hash is not None:
        body["contract_hash"] = contract_hash
    return body


def write_pin_document(state_dir: Path, doc: dict[str, Any]) -> Path:
    path = mcp_tool_pins_path(state_dir)
    ensure_dir(state_dir)
    atomic_write_json(path, doc)
    return path


def load_pin_document(path: Path) -> dict[str, Any]:
    data = read_json(path)
    if not isinstance(data, dict):
        raise McpPinningError("mcp tool pins must be a JSON object")
    if data.get("kind") != PINS_DOCUMENT_KIND:
        raise McpPinningError(
            f"expected kind {PINS_DOCUMENT_KIND!r}, got {data.get('kind')!r}"
        )
    tools = data.get("tools")
    if not isinstance(tools, list) or not tools:
        raise McpPinningError("mcp tool pins missing tools")
    if not isinstance(data.get("server_identity_hash"), str):
        raise McpPinningError("mcp tool pins missing server_identity_hash")
    return data


def live_catalog_matches_pins(
    pins: dict[str, Any], catalog: dict[str, Any]
) -> tuple[bool, str]:
    if catalog["server_identity_hash"] != pins.get("server_identity_hash"):
        return False, "server identity hash mismatch"
    pinned = {
        t["name"]: t["definition_hash"]
        for t in pins.get("tools", [])
        if isinstance(t, dict) and isinstance(t.get("name"), str)
    }
    live = {
        tool_definition_material(t)["name"]: hash_tool_definition(t)
        for t in catalog["tools"]
    }
    if set(pinned) != set(live):
        return False, "pinned tool name set does not match live catalog"
    for name, digest in pinned.items():
        if live.get(name) != digest:
            return False, f"tool definition hash mismatch for {name!r}"
    return True, "ok"


def assert_pins_unchanged(pins: dict[str, Any], catalog: dict[str, Any]) -> None:
    ok, reason = live_catalog_matches_pins(pins, catalog)
    if ok:
        return
    raise PreflightError(
        f"MCP tool definitions changed since pin capture; refusing ({reason})"
    )


def resolve_catalog(
    *,
    adapter: Path | None = None,
    tools_json: Path | None = None,
) -> dict[str, Any]:
    if tools_json is not None and adapter is not None:
        raise McpPinningError("pass only one of --adapter or --tools-json")
    if tools_json is not None:
        return load_tools_json(Path(tools_json))
    return load_adapter_catalog(adapter)


def capture_pins(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    contract_hash: str | None = None,
    adapter: Path | None = None,
    tools_json: Path | None = None,
    append_event: bool = True,
    hold_lease: bool = True,
) -> dict[str, Any]:
    """Capture and persist pinned tool definitions under the workspace lease."""
    workspace = resolve_workspace(workspace)
    state_dir = run_state_dir(workspace, campaign_id, run_id)

    def _under_lease() -> dict[str, Any]:
        catalog = resolve_catalog(adapter=adapter, tools_json=tools_json)
        doc = build_pin_document(
            campaign_id=campaign_id,
            run_id=run_id,
            catalog=catalog,
            contract_hash=contract_hash,
        )
        path = write_pin_document(state_dir, doc)
        # Reset call log for a fresh pin set.
        calls = mcp_tool_calls_path(state_dir)
        if calls.exists():
            calls.unlink()
        if append_event:
            log = EventLog.for_state_dir(state_dir)
            log.append(
                "mcp_tool_pins_captured",
                {
                    "campaign_id": campaign_id,
                    "run_id": run_id,
                    "server_identity_hash": doc["server_identity_hash"],
                    "toolset_hash": doc["toolset_hash"],
                    "tool_count": len(doc["tools"]),
                    "path": str(path),
                },
            )
        return {
            "ok": True,
            "path": str(path),
            "pins": doc,
            "limits": dict(_LIMITS_DOC),
        }

    if hold_lease:
        with hold_workspace_lease(workspace, holder="mcp-pin-capture"):
            return _under_lease()
    return _under_lease()


def capture_pins_for_contract(
    contract: Contract,
    workspace: Path,
    *,
    hold_lease: bool = False,
) -> dict[str, Any] | None:
    """Lifecycle helper: capture when contract.mcp_tool_pinning is enabled."""
    if not pinning_enabled(contract):
        return None
    spec = contract.mcp_tool_pinning
    adapter = Path(spec.adapter) if spec is not None and spec.adapter else None
    tools_json = Path(spec.tools_json) if spec is not None and spec.tools_json else None
    try:
        return capture_pins(
            workspace=workspace,
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
            contract_hash=contract.contract_hash,
            adapter=adapter,
            tools_json=tools_json,
            append_event=True,
            hold_lease=hold_lease,
        )
    except McpPinningError as exc:
        raise ApprovalError(
            f"mcp_tool_pinning enabled but pin capture failed (fail closed): {exc}"
        ) from exc


def assert_contract_pins_unchanged(
    contract: Contract,
    workspace: Path,
) -> None:
    """Lifecycle helper: re-check live catalog against stored pins."""
    if not pinning_enabled(contract):
        return
    workspace = resolve_workspace(workspace)
    state_dir = run_state_dir(workspace, contract.campaign_id, contract.run_id)
    path = mcp_tool_pins_path(state_dir)
    if not path.is_file():
        raise PreflightError(
            "mcp_tool_pinning is enabled but mcp_tool_pins.json is missing "
            "(fail closed; re-run approve or mcp-pin capture)"
        )
    pins = load_pin_document(path)
    spec = contract.mcp_tool_pinning
    adapter = Path(spec.adapter) if spec is not None and spec.adapter else None
    tools_json = Path(spec.tools_json) if spec is not None and spec.tools_json else None
    try:
        catalog = resolve_catalog(adapter=adapter, tools_json=tools_json)
    except McpPinningError as exc:
        raise PreflightError(
            f"mcp_tool_pinning enabled but live catalog unavailable (fail closed): {exc}"
        ) from exc
    assert_pins_unchanged(pins, catalog)


def _pinned_tool(pins: dict[str, Any], name: str) -> dict[str, Any] | None:
    for item in pins.get("tools", []):
        if isinstance(item, dict) and item.get("name") == name:
            return item
    return None


def append_call_record(state_dir: Path, record: dict[str, Any]) -> None:
    ensure_dir(state_dir)
    path = mcp_tool_calls_path(state_dir)
    line = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def load_call_records(state_dir: Path) -> list[dict[str, Any]]:
    path = mcp_tool_calls_path(state_dir)
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        data = json.loads(line)
        if isinstance(data, dict):
            records.append(data)
    return records


def check_tool_call(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    tool_name: str,
    live_definition: dict[str, Any] | None = None,
    live_server: dict[str, Any] | None = None,
    append_event: bool = True,
    record: bool = True,
) -> dict[str, Any]:
    """Re-hash a live tool definition at invocation time; fail closed on mismatch."""
    workspace = resolve_workspace(workspace)
    state_dir = run_state_dir(workspace, campaign_id, run_id)
    pin_path = mcp_tool_pins_path(state_dir)
    if not pin_path.is_file():
        raise McpPinningError(
            "mcp_tool_pins.json missing; capture pins before check-call (fail closed)"
        )
    pins = load_pin_document(pin_path)
    pinned = _pinned_tool(pins, tool_name)
    if pinned is None:
        result = {
            "ok": False,
            "match": False,
            "tool": tool_name,
            "reason": "tool not in pinned set (out of scope / unauthorized)",
            "action": "refuse",
        }
        if record:
            _record_and_maybe_event(
                state_dir,
                campaign_id=campaign_id,
                run_id=run_id,
                result=result,
                append_event=append_event,
                event_type="mcp_tool_definition_mismatch",
            )
        raise McpPinningError(result["reason"])

    if live_definition is None:
        raise McpPinningError("live tool definition is required for check-call")
    live_material = tool_definition_material(live_definition)
    live_hash = hash_tool_definition(live_material)
    pinned_hash = pinned.get("definition_hash")
    server_ok = True
    server_reason = "ok"
    if live_server is not None:
        live_server_hash = hash_server_identity(live_server)
        if live_server_hash != pins.get("server_identity_hash"):
            server_ok = False
            server_reason = "server identity hash mismatch"

    match = live_hash == pinned_hash and server_ok
    result = {
        "ok": match,
        "match": match,
        "tool": tool_name,
        "pinned_definition_hash": pinned_hash,
        "live_definition_hash": live_hash,
        "server_identity_ok": server_ok,
        "reason": "ok" if match else (
            server_reason if not server_ok else "tool definition hash mismatch"
        ),
        "action": "allow" if match else "refuse",
        "checked_at": utc_now_iso(),
    }
    if record:
        event_type = (
            "mcp_tool_call_verified" if match else "mcp_tool_definition_mismatch"
        )
        _record_and_maybe_event(
            state_dir,
            campaign_id=campaign_id,
            run_id=run_id,
            result=result,
            append_event=append_event,
            event_type=event_type,
        )
    if not match:
        # Fail closed: same posture as isolation tool/image drift abort.
        raise McpPinningError(
            f"MCP tool definition changed since pin capture; aborting call "
            f"({result['reason']})"
        )
    return result


def _record_and_maybe_event(
    state_dir: Path,
    *,
    campaign_id: str,
    run_id: str,
    result: dict[str, Any],
    append_event: bool,
    event_type: str,
) -> None:
    record = {
        "ts": result.get("checked_at") or utc_now_iso(),
        "campaign_id": campaign_id,
        "run_id": run_id,
        "tool": result.get("tool"),
        "match": bool(result.get("match")),
        "pinned_definition_hash": result.get("pinned_definition_hash"),
        "live_definition_hash": result.get("live_definition_hash"),
        "server_identity_ok": result.get("server_identity_ok"),
        "reason": result.get("reason"),
        "action": result.get("action"),
    }
    append_call_record(state_dir, record)
    if append_event:
        try:
            log = EventLog.for_state_dir(state_dir)
            log.append(event_type, dict(record))
        except Exception:  # noqa: BLE001 — call log is primary; events best-effort
            pass


def build_mcp_tool_pin_receipt(
    *,
    pins: dict[str, Any],
    calls: list[dict[str, Any]],
    campaign_id: str,
    run_id: str,
    contract_hash: str | None = None,
) -> dict[str, Any]:
    mismatches = [c for c in calls if not c.get("match")]
    body: dict[str, Any] = {
        "schema_kind": MCP_PIN_SCHEMA_KIND,
        "schema_version": CURRENT_MCP_PIN_SCHEMA_VERSION,
        "kind": MCP_PIN_SCHEMA_KIND,
        "issued_at": utc_now_iso(),
        "engine_version": __version__,
        "limits": dict(_LIMITS_DOC),
        "campaign_id": campaign_id,
        "run_id": run_id,
        "server": pins.get("server"),
        "server_identity_hash": pins.get("server_identity_hash"),
        "toolset_hash": pins.get("toolset_hash"),
        "pinned_tools": [
            {
                "name": t.get("name"),
                "definition_hash": t.get("definition_hash"),
            }
            for t in pins.get("tools", [])
            if isinstance(t, dict)
        ],
        "calls": list(calls),
        "summary": {
            "pinned_tool_count": len(pins.get("tools") or []),
            "call_count": len(calls),
            "mismatch_count": len(mismatches),
            "all_calls_matched": len(mismatches) == 0,
        },
    }
    if contract_hash is not None:
        body["contract_hash"] = contract_hash
    elif isinstance(pins.get("contract_hash"), str):
        body["contract_hash"] = pins["contract_hash"]
    return bind_artifact_digest(body)


def emit_mcp_tool_pin_receipt(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    out_path: Path | None = None,
) -> dict[str, Any]:
    workspace = resolve_workspace(workspace)
    state_dir = run_state_dir(workspace, campaign_id, run_id)
    pin_path = mcp_tool_pins_path(state_dir)
    if not pin_path.is_file():
        raise McpPinningError(
            f"mcp tool pins not found for {campaign_id}/{run_id}; "
            "capture pins before emit"
        )
    pins = load_pin_document(pin_path)
    if pins.get("campaign_id") != campaign_id or pins.get("run_id") != run_id:
        raise McpPinningError("pins campaign_id/run_id do not match requested identity")
    calls = load_call_records(state_dir)
    receipt = build_mcp_tool_pin_receipt(
        pins=pins,
        calls=calls,
        campaign_id=campaign_id,
        run_id=run_id,
    )
    if out_path is None:
        dest = mcp_tool_pin_receipt_path(state_dir)
    else:
        dest = Path(out_path).expanduser()
        if not dest.is_absolute():
            dest = (Path.cwd() / dest).resolve()
        else:
            dest = dest.resolve()
        try:
            rel = dest.relative_to(workspace.resolve())
            ensure_within(workspace, rel, label="out")
        except ValueError:
            pass
    ensure_dir(dest.parent)
    atomic_write_json(dest, receipt)
    return {
        "ok": True,
        "path": str(dest),
        "receipt": receipt,
        "limits": dict(_LIMITS_DOC),
        "note": (
            "Receipt records pinned definitions and call match/mismatch. "
            "It does not prove the MCP server is trustworthy, that a "
            "pinned-but-malicious tool is safe, or that out-of-scope tools "
            "were not used elsewhere."
        ),
    }


def load_mcp_tool_pin_receipt(path: Path) -> dict[str, Any]:
    data = read_json(path)
    if not isinstance(data, dict):
        raise McpPinningError("mcp tool pin receipt must be a JSON object")
    assert_schema_kind(data.get("schema_kind"), expected=MCP_PIN_SCHEMA_KIND)
    assert_artifact_version(data.get("schema_version"))
    verify_artifact_digest(data)
    return data


def verify_mcp_tool_pin_receipt(
    *,
    workspace: Path,
    campaign_id: str,
    run_id: str,
    receipt_path: Path | None = None,
    require_live_catalog: bool = False,
    adapter: Path | None = None,
    tools_json: Path | None = None,
) -> dict[str, Any]:
    workspace = resolve_workspace(workspace)
    state_dir = run_state_dir(workspace, campaign_id, run_id)
    path = receipt_path or mcp_tool_pin_receipt_path(state_dir)
    path = Path(path)
    if not path.is_file():
        raise McpPinningError(f"mcp tool pin receipt not found: {path}")
    receipt = load_mcp_tool_pin_receipt(path)
    if receipt.get("campaign_id") != campaign_id or receipt.get("run_id") != run_id:
        raise McpPinningError(
            "receipt campaign_id/run_id does not match requested identity"
        )
    pin_path = mcp_tool_pins_path(state_dir)
    if pin_path.is_file():
        pins = load_pin_document(pin_path)
        if pins.get("toolset_hash") != receipt.get("toolset_hash"):
            raise McpPinningError(
                "receipt toolset_hash does not match stored mcp_tool_pins.json"
            )
        if pins.get("server_identity_hash") != receipt.get("server_identity_hash"):
            raise McpPinningError(
                "receipt server_identity_hash does not match stored pins"
            )
    live_note = "stored pins/receipt only"
    if require_live_catalog:
        catalog = resolve_catalog(adapter=adapter, tools_json=tools_json)
        if not pin_path.is_file():
            raise McpPinningError(
                "live catalog check requires mcp_tool_pins.json (fail closed)"
            )
        pins = load_pin_document(pin_path)
        assert_pins_unchanged(pins, catalog)
        live_note = "live adapter catalog matches stored pins"
    summary = receipt.get("summary") or {}
    return {
        "ok": True,
        "receipt_path": str(path),
        "artifact_digest": receipt.get("artifact_digest"),
        "summary": summary,
        "limits": receipt.get("limits") or dict(_LIMITS_DOC),
        "live_catalog": live_note,
        "note": (
            "Sidecar digest and pin binding verified. This does not prove the "
            "MCP server is trustworthy, that a pinned-but-malicious tool is "
            "safe, or that out-of-scope tools were not used elsewhere."
        ),
    }


def show_mcp_tool_pin_receipt(receipt_path: Path) -> dict[str, Any]:
    path = Path(receipt_path).expanduser()
    if not path.is_file():
        raise McpPinningError(f"mcp tool pin receipt not found: {path}")
    receipt = load_mcp_tool_pin_receipt(path)
    return {
        "ok": True,
        "path": str(path.resolve()),
        "receipt": receipt,
        "limits": receipt.get("limits") or dict(_LIMITS_DOC),
        "live_verification": False,
        "note": (
            "Recorded mcp_tool_pin_receipt fields only. "
            "Use `runspecimen mcp-pin verify` for live checks."
        ),
    }
