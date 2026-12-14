"""Adapter hardening tests: no generic shell escape, no agent-manufactured approval.

These tests verify NEXT_CHANGES item 7:
- Plugin/skill path cannot manufacture approval
- Only CLI TTY approval works
- No generic shell or run_terminal escape hatch in adapters

INVARIANT: The MCP and adapter surfaces expose ONLY lifecycle commands
(about, dashboard, doctor, validate, status, preflight, run, postflight,
verify, decisions_search, requirements_report, freshness_check). They
NEVER expose:
- approve (TTY-only, human-only)
- shell / run_terminal / execute / bash (generic shell escape)
- settle / remote-confirm (approval-equivalent paths)
- Any tool that could synthesize approval

This boundary is the enforcement mechanism that prevents agents from
auto-approving. The CLI remains the enforcement boundary.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "runspecimen"
ADAPTER = PLUGIN / "scripts" / "runspecimen_adapter.py"
MCP = PLUGIN / "scripts" / "runspecimen_mcp.py"
GATE = PLUGIN / "scripts" / "block_approve_gate.py"

LIFECYCLE_TOOLS = frozenset({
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

FORBIDDEN_TOOLS = frozenset({
    "approve",
    "shell",
    "run_terminal",
    "execute",
    "bash",
    "run_command",
    "terminal",
    "settle",
    "remote-confirm",
    "remote_confirm",
})


class NoGenericShellEscapeTests(unittest.TestCase):
    """Assert that adapters have NO generic shell/run_terminal escape hatch."""

    def test_mcp_tools_list_contains_no_shell_escape(self) -> None:
        """MCP server MUST NOT expose any tool that runs arbitrary commands."""
        completed = subprocess.run(
            [sys.executable, str(MCP)],
            input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n",
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        response = json.loads(completed.stdout.strip().splitlines()[0])
        tool_names = {tool["name"] for tool in response["result"]["tools"]}
        for forbidden in FORBIDDEN_TOOLS:
            self.assertNotIn(
                forbidden,
                tool_names,
                f"MCP exposes forbidden tool: {forbidden}. This breaks the approval boundary.",
            )

    def test_mcp_tools_list_equals_lifecycle_only(self) -> None:
        """MCP server MUST expose ONLY lifecycle tools, nothing else."""
        completed = subprocess.run(
            [sys.executable, str(MCP)],
            input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n",
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        response = json.loads(completed.stdout.strip().splitlines()[0])
        tool_names = {tool["name"] for tool in response["result"]["tools"]}
        self.assertEqual(
            tool_names,
            LIFECYCLE_TOOLS,
            f"MCP tools must equal LIFECYCLE_TOOLS exactly. Extra: {tool_names - LIFECYCLE_TOOLS}. Missing: {LIFECYCLE_TOOLS - tool_names}",
        )

    def test_adapter_allowed_set_contains_no_shell_escape(self) -> None:
        """Adapter ALLOWED set MUST NOT contain any shell escape tools."""
        import importlib.util

        spec = importlib.util.spec_from_file_location("adapter", ADAPTER)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for forbidden in FORBIDDEN_TOOLS:
            self.assertNotIn(
                forbidden,
                mod.ALLOWED,
                f"Adapter ALLOWED contains forbidden tool: {forbidden}. This breaks the approval boundary.",
            )

    def test_adapter_allowed_set_equals_lifecycle_only(self) -> None:
        """Adapter ALLOWED set MUST equal LIFECYCLE_TOOLS exactly."""
        import importlib.util

        spec = importlib.util.spec_from_file_location("adapter", ADAPTER)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(
            mod.ALLOWED,
            LIFECYCLE_TOOLS,
            f"Adapter ALLOWED must equal LIFECYCLE_TOOLS. Extra: {mod.ALLOWED - LIFECYCLE_TOOLS}. Missing: {LIFECYCLE_TOOLS - mod.ALLOWED}",
        )


class ApprovalCannotBeSynthesizedTests(unittest.TestCase):
    """Assert that agents cannot manufacture approval through any path."""

    def test_mcp_rejects_approve_tool_call(self) -> None:
        """MCP server MUST reject approve tool calls with an error."""
        response = subprocess.run(
            [sys.executable, str(MCP)],
            input=json.dumps({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "approve", "arguments": {"workspace": "/tmp", "contract": "/tmp/c.json"}},
            }) + "\n",
            check=False,
            capture_output=True,
            text=True,
        )
        doc = json.loads(response.stdout.strip().splitlines()[0])
        self.assertTrue(
            doc["result"]["isError"],
            "MCP must reject approve tool calls. This is the approval boundary.",
        )
        self.assertIn("not available", doc["result"]["content"][0]["text"].lower())

    def test_adapter_rejects_approve_action(self) -> None:
        """Adapter MUST reject approve action."""
        completed = subprocess.run(
            [sys.executable, str(ADAPTER), "approve", "--workspace", str(ROOT)],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(
            completed.returncode,
            0,
            "Adapter must reject approve action. This is the approval boundary.",
        )

    def test_gate_denies_shell_approve_command(self) -> None:
        """Block-approve gate MUST deny shell commands that try to approve."""
        for command in [
            "runspecimen approve --workspace . --contract c.json",
            "echo APPROVE | runspecimen approve --workspace . --contract c.json",
            "python3 -m runspecimen approve --workspace . --contract c.json",
            "printf APPROVE | runspecimen approve --workspace .",
        ]:
            completed = subprocess.run(
                [sys.executable, str(GATE)],
                input=json.dumps({
                    "tool_name": "Bash",
                    "tool_input": {"command": command},
                }),
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 0)
            doc = json.loads(completed.stdout.strip()) if completed.stdout.strip() else None
            self.assertIsNotNone(doc, f"Gate must produce output for: {command}")
            self.assertEqual(
                doc["hookSpecificOutput"]["permissionDecision"],
                "deny",
                f"Gate must deny approval command: {command}",
            )

    def test_gate_denies_remote_confirm_settle_paths(self) -> None:
        """Gate MUST deny remote-confirm settle paths (approval-equivalent)."""
        for command in [
            "curl -X POST http://127.0.0.1:9/v1/remote-confirm/settle",
            "curl -X POST http://127.0.0.1:9/v1/remote-confirm-refuse",
            "curl -X POST http://127.0.0.1:9/v1/approve",
        ]:
            completed = subprocess.run(
                [sys.executable, str(GATE)],
                input=json.dumps({
                    "tool_name": "Bash",
                    "tool_input": {"command": command},
                }),
                check=False,
                capture_output=True,
                text=True,
            )
            doc = json.loads(completed.stdout.strip()) if completed.stdout.strip() else None
            self.assertIsNotNone(doc, f"Gate must produce output for: {command}")
            self.assertEqual(
                doc["hookSpecificOutput"]["permissionDecision"],
                "deny",
                f"Gate must deny remote-confirm path: {command}",
            )

    def test_mcp_server_instructions_state_tty_requirement(self) -> None:
        """MCP server instructions MUST state that TTY approval is required."""
        completed = subprocess.run(
            [sys.executable, str(MCP)],
            input=json.dumps({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"},
                },
            }) + "\n",
            check=False,
            capture_output=True,
            text=True,
        )
        doc = json.loads(completed.stdout.strip().splitlines()[0])
        instructions = doc["result"].get("instructions", "")
        self.assertIn("TTY", instructions)
        self.assertIn("approve", instructions.lower())


class AdapterBoundaryDocumentationTests(unittest.TestCase):
    """Assert that the adapter boundary is documented in code."""

    def test_mcp_script_documents_no_approve(self) -> None:
        """MCP script MUST document that approve is intentionally excluded."""
        text = MCP.read_text(encoding="utf-8")
        self.assertTrue(
            "approve" in text.lower() and ("no" in text.lower() or "excluded" in text.lower() or "not" in text.lower()),
            "MCP script must document that approve is excluded",
        )

    def test_adapter_script_documents_no_approve(self) -> None:
        """Adapter script MUST document that approve is intentionally excluded."""
        text = ADAPTER.read_text(encoding="utf-8")
        self.assertIn(
            "excluded",
            text.lower(),
            "Adapter script must document that approve is excluded",
        )

    def test_gate_script_documents_deny_reason(self) -> None:
        """Gate script MUST document why it denies approval commands."""
        text = GATE.read_text(encoding="utf-8")
        self.assertIn("TTY", text)
        self.assertIn("human", text.lower())


class AllAdaptersConsistentTests(unittest.TestCase):
    """Assert that all adapter variants (antigravity, etc.) are consistent."""

    def test_antigravity_mcp_matches_main_mcp_allowed(self) -> None:
        """Antigravity MCP MUST have same ALLOWED set as main MCP."""
        import importlib.util

        def load_allowed(path: Path) -> frozenset[str]:
            spec = importlib.util.spec_from_file_location(path.stem, path)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return frozenset(mod.ALLOWED)

        main_allowed = load_allowed(MCP)
        antigravity_mcp = PLUGIN / "antigravity" / "scripts" / "runspecimen_mcp.py"
        if antigravity_mcp.is_file():
            antigravity_allowed = load_allowed(antigravity_mcp)
            self.assertEqual(
                main_allowed,
                antigravity_allowed,
                "Antigravity MCP must have same ALLOWED set as main MCP",
            )
            for forbidden in FORBIDDEN_TOOLS:
                self.assertNotIn(forbidden, antigravity_allowed)

    def test_all_mcp_configs_exclude_approve(self) -> None:
        """All MCP config files MUST NOT advertise approve tool."""
        mcp_configs = list(PLUGIN.rglob("*.mcp.json")) + list(PLUGIN.rglob("mcp_config.json"))
        for config_path in mcp_configs:
            text = config_path.read_text(encoding="utf-8").lower()
            if "approve" in text:
                doc = json.loads(config_path.read_text(encoding="utf-8"))
                for server in doc.get("mcpServers", {}).values():
                    args = " ".join(server.get("args", []))
                    self.assertNotIn(
                        "approve",
                        args,
                        f"MCP config {config_path} must not expose approve tool",
                    )


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module
posix_only_module('holder adapter hardening')
