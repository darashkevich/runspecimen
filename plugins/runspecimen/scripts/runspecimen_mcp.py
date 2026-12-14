#!/usr/bin/env python3
"""Stdio MCP adapter for RunSpecimen — no approve / settle tools.

Exposes only the same narrow lifecycle surface as ``runspecimen_adapter.py``.
Requires ``runspecimen`` on PATH. Local-only; no network phone-home.

When MCP tool-definition pinning is active for a campaign/run (pins captured
under the workspace lease, or ``RUNSPECIMEN_MCP_PINNING=1`` with campaign/run
env), each ``tools/call`` re-hashes the live tool definition via
``runspecimen mcp-pin check-call`` and refuses on mismatch.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "runspecimen"


def _server_version_from_plugin_manifest() -> str:
    """Read the plugin spelling shipped inside the plugin tree / ZIP.

    ``release_check.build_plugin`` zips only ``plugins/runspecimen`` (+ LICENSE),
    so this must not reach outside the plugin root for ``src/runspecimen``.
    Manifest ``version`` fields are kept equal to
    ``plugin_version_for_python(__version__)`` by ``release_check.check_versions``.
    """
    plugin_root = Path(__file__).resolve().parents[1]
    for relative in (
        ".cursor-plugin/plugin.json",
        ".codex-plugin/plugin.json",
        ".claude-plugin/plugin.json",
        "gemini-extension.json",
    ):
        path = plugin_root / relative
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        version = data.get("version")
        if isinstance(version, str) and version.strip():
            return version.split("+", 1)[0]
    raise RuntimeError(
        f"missing plugin manifest version under {plugin_root} "
        "(expected .cursor-plugin/plugin.json or sibling)"
    )


SERVER_VERSION = _server_version_from_plugin_manifest()

ALLOWED = frozenset({
    "about",
    "dashboard",
    "doctor",
    "validate",
    "status",
    "preflight",
    "run",
    "postflight",
    "verify",
    "decisions_search",
    "requirements_report",
    "freshness_check",
})

TOOLS: list[dict[str, Any]] = [
    {
        "name": "about",
        "description": "Print RunSpecimen product summary (no workspace required).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "doctor",
        "description": "Check local RunSpecimen installation and workspace readiness.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string", "description": "Workspace path"},
            },
            "required": ["workspace"],
            "additionalProperties": False,
        },
    },
    {
        "name": "validate",
        "description": "Validate a RunSpecimen contract against the workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string"},
                "contract": {"type": "string"},
            },
            "required": ["workspace", "contract"],
            "additionalProperties": False,
        },
    },
    {
        "name": "status",
        "description": "Read-only campaign/run status diagnosis.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string"},
                "campaign_id": {"type": "string"},
                "run_id": {"type": "string"},
            },
            "required": ["workspace", "campaign_id", "run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "preflight",
        "description": "Run preflight after the human has approved on a real TTY.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string"},
                "contract": {"type": "string"},
            },
            "required": ["workspace", "contract"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run",
        "description": "Execute one bounded run after preflight (never approves).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string"},
                "contract": {"type": "string"},
            },
            "required": ["workspace", "contract"],
            "additionalProperties": False,
        },
    },
    {
        "name": "postflight",
        "description": "Assert outcomes and issue a receipt after run.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string"},
                "contract": {"type": "string"},
            },
            "required": ["workspace", "contract"],
            "additionalProperties": False,
        },
    },
    {
        "name": "verify",
        "description": "Verify receipts with campaign-id and run-id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string"},
                "contract": {"type": "string"},
                "campaign_id": {"type": "string"},
                "run_id": {"type": "string"},
            },
            "required": ["workspace", "contract", "campaign_id", "run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "dashboard",
        "description": (
            "Start the loopback read-only dashboard (blocking). Prefer a "
            "detached terminal; cannot approve."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string"},
                "contract": {"type": "string"},
                "open": {"type": "boolean", "default": False},
            },
            "required": ["workspace", "contract"],
            "additionalProperties": False,
        },
    },
    {
        "name": "decisions_search",
        "description": "Search the explicit decision provenance registry (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string"},
                "query": {"type": "string"},
            },
            "required": ["workspace", "query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "requirements_report",
        "description": "Read stored evidence report for a campaign/run (not verify).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string"},
                "campaign_id": {"type": "string"},
                "run_id": {"type": "string"},
            },
            "required": ["workspace", "campaign_id", "run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "freshness_check",
        "description": (
            "Evaluate evidence applicability without writing freshness_report.json "
            "(not verify). The writing command is freshness check."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string"},
                "contract": {"type": "string"},
                "manifest": {"type": "string"},
            },
            "required": ["workspace", "contract"],
            "additionalProperties": False,
        },
    },
]


def _message(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _validate_arguments(action: str, arguments: Any) -> str | None:
    """Enforce the small advertised schema without an optional dependency."""
    if not isinstance(arguments, dict):
        return "arguments must be an object"
    schema = next((tool["inputSchema"] for tool in TOOLS if tool["name"] == action), None)
    if schema is None:
        return f"No argument schema registered for action '{action}'"
    properties = schema["properties"]
    if any(key not in properties for key in arguments):
        return "arguments contain unsupported fields"
    for key in schema.get("required", []):
        if key not in arguments:
            return f"{key} is required"
    for key, value in arguments.items():
        kind = properties[key]["type"]
        if kind == "boolean":
            if not isinstance(value, bool):
                return f"{key} must be a boolean"
        elif not isinstance(value, str) or not value.strip() or "\x00" in value:
            return f"{key} must be a non-empty string without NUL bytes"
    return None


def _tool_definition(name: str) -> dict[str, Any] | None:
    for tool in TOOLS:
        if tool.get("name") == name:
            return {
                "name": tool.get("name"),
                "description": tool.get("description", ""),
                "inputSchema": tool.get("inputSchema") or {},
            }
    return None


def _pinning_identity(arguments: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    workspace = arguments.get("workspace") or os.environ.get("RUNSPECIMEN_MCP_WORKSPACE")
    if isinstance(workspace, str):
        workspace = workspace.strip() or None
    else:
        workspace = None
    campaign = arguments.get("campaign_id") or os.environ.get("RUNSPECIMEN_MCP_CAMPAIGN_ID")
    run_id = arguments.get("run_id") or os.environ.get("RUNSPECIMEN_MCP_RUN_ID")
    if isinstance(campaign, str):
        campaign = campaign.strip() or None
    else:
        campaign = None
    if isinstance(run_id, str):
        run_id = run_id.strip() or None
    else:
        run_id = None
    return workspace, campaign, run_id


def _pins_present(workspace: str, campaign_id: str, run_id: str) -> bool:
    root = Path(workspace) / ".runspecimen" / "runs" / campaign_id / run_id / "mcp_tool_pins.json"
    return root.is_file()


def _enforce_tool_pin(name: str, arguments: dict[str, Any], executable: str) -> str | None:
    """Return an error message when a pinned tool definition drifted; else None."""
    workspace, campaign_id, run_id = _pinning_identity(arguments)
    pinning_flag = os.environ.get("RUNSPECIMEN_MCP_PINNING", "").strip() in {"1", "true", "yes"}
    if workspace and campaign_id and run_id and _pins_present(workspace, campaign_id, run_id):
        active = True
    elif pinning_flag:
        active = True
    else:
        return None
    if not workspace or not campaign_id or not run_id:
        return (
            "MCP tool pinning is active but workspace/campaign_id/run_id are "
            "missing (fail closed). Pass them on the tool call or set "
            "RUNSPECIMEN_MCP_CAMPAIGN_ID / RUNSPECIMEN_MCP_RUN_ID."
        )
    if not _pins_present(workspace, campaign_id, run_id):
        return (
            "MCP tool pinning is enabled but mcp_tool_pins.json is missing "
            f"for {campaign_id}/{run_id} (fail closed). Capture pins first."
        )
    definition = _tool_definition(name)
    if definition is None:
        return f"No live tool definition registered for {name!r} (fail closed)"
    with tempfile.TemporaryDirectory(prefix="rs-mcp-pin-") as td:
        def_path = Path(td) / "definition.json"
        server_path = Path(td) / "server.json"
        def_path.write_text(json.dumps(definition) + "\n", encoding="utf-8")
        server_path.write_text(
            json.dumps(
                {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                    "protocol_version": PROTOCOL_VERSION,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        completed = subprocess.run(
            [
                executable,
                "mcp-pin",
                "check-call",
                "--workspace",
                str(workspace),
                "--campaign-id",
                str(campaign_id),
                "--run-id",
                str(run_id),
                "--tool",
                name,
                "--definition-json",
                str(def_path),
                "--server-json",
                str(server_path),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
    if completed.returncode != 0:
        text = ((completed.stdout or "") + (completed.stderr or "")).strip()
        return text or (
            f"MCP tool definition pin check failed for {name!r}; call refused"
        )
    return None


def _run_cli(action: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if action not in ALLOWED:
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Action '{action}' is not allowed via MCP"}],
        }
    problem = _validate_arguments(action, arguments)
    if problem is not None:
        return {"isError": True, "content": [{"type": "text", "text": problem}]}
    executable = shutil.which("runspecimen")
    if executable is None:
        return {
            "isError": True,
            "content": [{
                "type": "text",
                "text": "runspecimen is not installed on PATH. Install the CLI first.",
            }],
        }
    pin_problem = _enforce_tool_pin(action, arguments, executable)
    if pin_problem is not None:
        return {"isError": True, "content": [{"type": "text", "text": pin_problem}]}
    if action == "about":
        completed = subprocess.run(
            [executable, "about"],
            check=False,
            capture_output=True,
            text=True,
        )
    else:
        workspace = arguments.get("workspace")
        if not workspace:
            return {
                "isError": True,
                "content": [{"type": "text", "text": "--workspace is required"}],
            }
        if action == "decisions_search":
            command = [
                executable,
                "decisions",
                "search",
                "--workspace",
                str(workspace),
                "--query",
                str(arguments.get("query") or ""),
            ]
        elif action == "requirements_report":
            command = [
                executable,
                "requirements",
                "report",
                "--workspace",
                str(workspace),
                "--campaign-id",
                str(arguments.get("campaign_id") or ""),
                "--run-id",
                str(arguments.get("run_id") or ""),
            ]
        elif action == "freshness_check":
            command = [
                executable,
                "freshness",
                "evaluate",
                "--workspace",
                str(workspace),
                "--contract",
                str(arguments.get("contract") or ""),
            ]
            if arguments.get("manifest"):
                command.extend(["--manifest", str(arguments["manifest"])])
        else:
            command = [executable, action, "--workspace", str(workspace)]
            contract = arguments.get("contract")
            if contract is not None:
                command.extend(["--contract", str(contract)])
            campaign_id = arguments.get("campaign_id")
            if campaign_id is not None:
                command.extend(["--campaign-id", str(campaign_id)])
            run_id = arguments.get("run_id")
            if run_id is not None:
                command.extend(["--run-id", str(run_id)])
            if arguments.get("open") and action == "dashboard":
                command.append("--open")
        completed = subprocess.run(command, check=False, capture_output=True, text=True)
    text = (completed.stdout or "") + (completed.stderr or "")
    if not text.strip():
        text = f"exit_code={completed.returncode}"
    return {
        "isError": completed.returncode != 0,
        "content": [{"type": "text", "text": text}],
    }


def _handle(request: dict[str, Any]) -> dict[str, Any] | None:
    method = request.get("method")
    msg_id = request.get("id")
    params = request.get("params", {})
    if not isinstance(params, dict):
        return _error(msg_id, -32602, "params must be an object")

    if method == "initialize":
        return _message(msg_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": (
                "RunSpecimen MCP never approves. A human must run "
                "`runspecimen approve` on a real TTY before preflight/run."
            ),
        })
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return _message(msg_id, {})
    if method == "tools/list":
        return _message(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str):
            return _error(msg_id, -32602, "name must be a string")
        if name not in ALLOWED:
            return _message(msg_id, {
                "isError": True,
                "content": [{
                    "type": "text",
                    "text": (
                        f"Tool '{name}' is not available. Approve and remote-confirm "
                        "settle are intentionally excluded from this MCP adapter."
                    ),
                }],
            })
        arguments = params.get("arguments", {})
        return _message(msg_id, _run_cli(name, arguments))
    if msg_id is None:
        return None
    return _error(msg_id, -32601, f"Method not found: {method}")


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(request, dict):
            continue
        response = _handle(request)
        if response is not None:
            sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
