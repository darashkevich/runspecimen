"""Plugin adapter and approve-gate coverage for Codex/Cursor/Claude/Grok/Gemini/Antigravity/Muse/Junie/Windsurf."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "runspecimen"
ADAPTER = PLUGIN / "scripts" / "runspecimen_adapter.py"
GATE = PLUGIN / "scripts" / "block_approve_gate.py"
MCP = PLUGIN / "scripts" / "runspecimen_mcp.py"
ANTIGRAVITY_MCP = PLUGIN / "antigravity" / "scripts" / "runspecimen_mcp.py"
IDE_ACTIONS = PLUGIN / "jetbrains" / "scripts" / "ide_actions.py"


def _load_release_check():
    spec = importlib.util.spec_from_file_location(
        "release_check_plugins",
        ROOT / "scripts" / "release_check.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _python_version() -> str:
    match = re.search(
        r'^__version__ = "([^"]+)"$',
        (ROOT / "src" / "runspecimen" / "__init__.py").read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert match is not None
    return match.group(1)


def _mcp_initialize(script: Path) -> dict:
    completed = subprocess.run(
        [sys.executable, str(script)],
        input=json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "packaged-plugin-test", "version": "0"},
                },
            }
        )
        + "\n",
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"MCP adapter exit {completed.returncode}\n"
            f"stdout={completed.stdout!r}\nstderr={completed.stderr!r}"
        )
    lines = [line for line in (completed.stdout or "").splitlines() if line.strip()]
    assert lines, f"empty MCP stdout; stderr={completed.stderr!r}"
    return json.loads(lines[0])


class PluginManifestTests(unittest.TestCase):
    def test_host_manifests_share_version_and_name(self) -> None:
        expected = "0.2.0"
        manifests = {
            "codex": PLUGIN / ".codex-plugin" / "plugin.json",
            "cursor": PLUGIN / ".cursor-plugin" / "plugin.json",
            "claude": PLUGIN / ".claude-plugin" / "plugin.json",
            "gemini": PLUGIN / "gemini-extension.json",
        }
        loaded = {key: json.loads(path.read_text(encoding="utf-8")) for key, path in manifests.items()}
        for key, doc in loaded.items():
            self.assertEqual(doc.get("name"), "runspecimen", key)
            version = str(doc.get("version", "")).split("+", 1)[0]
            self.assertEqual(version, expected, key)

    def test_marketplaces_point_at_plugin(self) -> None:
        cursor = json.loads((ROOT / ".cursor-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        claude = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        junie = json.loads((ROOT / ".junie-extension" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(cursor["plugins"][0]["source"], "plugins/runspecimen")
        self.assertEqual(claude["plugins"][0]["source"], "./plugins/runspecimen")
        self.assertEqual(claude["plugins"][0]["version"], "0.2.0")
        self.assertEqual(junie["extensions"][0]["source"], "./plugins/runspecimen")
        self.assertEqual(junie["extensions"][0]["version"], "0.2.0")

    def test_claude_hooks_and_mcp_present(self) -> None:
        hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        claude_hooks = json.loads((PLUGIN / "hooks" / "claude-hooks.json").read_text(encoding="utf-8"))
        self.assertIn("BeforeTool", hooks["hooks"])
        self.assertNotIn("PreToolUse", hooks["hooks"])
        self.assertIn("PreToolUse", claude_hooks["hooks"])
        self.assertNotIn("BeforeTool", claude_hooks["hooks"])
        claude_plugin = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(claude_plugin.get("hooks"), "./hooks/claude-hooks.json")
        mcp = json.loads((PLUGIN / ".mcp.json").read_text(encoding="utf-8"))
        self.assertIn("runspecimen", mcp["mcpServers"])
        self.assertTrue((PLUGIN / "grok" / "README.md").is_file())
        self.assertTrue((PLUGIN / "grok" / "AGENTS.md").is_file())
        self.assertTrue((PLUGIN / "commands" / "request-approval.md").is_file())

    def test_gemini_windsurf_jetbrains_files_present(self) -> None:
        self.assertTrue((PLUGIN / "GEMINI.md").is_file())
        self.assertTrue((PLUGIN / "gemini" / "README.md").is_file())
        self.assertTrue((PLUGIN / "commands" / "validate.toml").is_file())
        self.assertTrue((PLUGIN / "commands" / "request-approval.toml").is_file())
        self.assertTrue((PLUGIN / "extension.json").is_file())
        self.assertTrue((PLUGIN / "jetbrains" / "README.md").is_file())
        self.assertTrue((PLUGIN / "jetbrains" / "intellij-plugin" / "src" / "main" / "resources" / "META-INF" / "plugin.xml").is_file())
        self.assertTrue((PLUGIN / "windsurf" / "skills" / "runspecimen" / "SKILL.md").is_file())
        self.assertTrue((PLUGIN / "windsurf" / "rules" / "runspecimen.md").is_file())
        gemini = json.loads((PLUGIN / "gemini-extension.json").read_text(encoding="utf-8"))
        self.assertIn("runspecimen", gemini["mcpServers"])
        self.assertTrue(any("approve" in item for item in gemini.get("excludeTools", [])))
        plugin_xml = (PLUGIN / "jetbrains" / "intellij-plugin" / "src" / "main" / "resources" / "META-INF" / "plugin.xml").read_text(encoding="utf-8")
        self.assertNotIn("ApproveAction", plugin_xml)
        self.assertIn("RequestApprovalAction", plugin_xml)

    def test_antigravity_and_muse_files_present(self) -> None:
        agy_plugin = json.loads((PLUGIN / "antigravity" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(agy_plugin.get("name"), "runspecimen")
        agy_mcp = json.loads((PLUGIN / "antigravity" / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn("runspecimen", agy_mcp["mcpServers"])
        agy_hooks = json.loads((PLUGIN / "antigravity" / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("PreToolUse", agy_hooks["runspecimen-block-approve"])
        self.assertNotIn("BeforeTool", json.dumps(agy_hooks))
        self.assertIn("block_approve_gate.py", json.dumps(agy_hooks))
        self.assertTrue((PLUGIN / "antigravity" / "skills" / "runspecimen" / "SKILL.md").is_file())
        self.assertTrue((PLUGIN / "antigravity" / "rules" / "runspecimen.md").is_file())
        self.assertTrue((PLUGIN / "antigravity" / "README.md").is_file())
        shared_gate = (PLUGIN / "scripts" / "block_approve_gate.py").read_bytes()
        staged_gate = (PLUGIN / "antigravity" / "scripts" / "block_approve_gate.py").read_bytes()
        self.assertEqual(shared_gate, staged_gate)
        import importlib.util

        def _load(path: Path, name: str):
            spec = importlib.util.spec_from_file_location(name, path)
            self.assertIsNotNone(spec and spec.loader)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module

        canonical = _load(PLUGIN / "scripts" / "runspecimen_mcp.py", "rs_mcp_canonical_test")
        antigravity_mcp = _load(
            PLUGIN / "antigravity" / "scripts" / "runspecimen_mcp.py",
            "rs_mcp_antigravity_test",
        )
        self.assertEqual(canonical.ALLOWED, antigravity_mcp.ALLOWED)
        self.assertEqual(canonical.SERVER_VERSION, antigravity_mcp.SERVER_VERSION)
        self.assertNotIn("approve", antigravity_mcp.ALLOWED)
        self.assertEqual(
            [tool["name"] for tool in canonical.TOOLS],
            [tool["name"] for tool in antigravity_mcp.TOOLS],
        )
        muse_mcp = json.loads(
            (PLUGIN / "muse" / "examples" / "mcp_settings.fragment.json").read_text(encoding="utf-8")
        )
        self.assertIn("runspecimen", muse_mcp["mcp_servers"])
        self.assertNotIn("approve", json.dumps(muse_mcp).lower())
        muse_hooks = json.loads(
            (PLUGIN / "muse" / "examples" / "hooks.beta.json").read_text(encoding="utf-8")
        )
        self.assertIn("PreToolUse", muse_hooks["hooks"])
        self.assertIn("block_approve_gate.py", json.dumps(muse_hooks))
        self.assertTrue((PLUGIN / "muse" / "skills" / "runspecimen" / "SKILL.md").is_file())
        self.assertTrue((PLUGIN / "muse" / "README.md").is_file())
        muse_readme = (PLUGIN / "muse" / "README.md").read_text(encoding="utf-8").lower()
        self.assertIn("beta", muse_readme)
        self.assertIn("--yolo", muse_readme)


class AdapterAllowListTests(unittest.TestCase):
    def test_adapter_rejects_approve(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(ADAPTER), "approve", "--workspace", str(ROOT)],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(completed.returncode, 0)
        combined = (completed.stdout or "") + (completed.stderr or "")
        self.assertTrue("approve" in combined.lower() or "invalid" in combined.lower() or completed.returncode == 2)


class ApproveGateTests(unittest.TestCase):
    def _run_gate(self, payload: dict, extra_args: list[str] | None = None) -> tuple[int, dict | None]:
        completed = subprocess.run(
            [sys.executable, str(GATE), *(extra_args or [])],
            input=json.dumps(payload),
            check=False,
            capture_output=True,
            text=True,
        )
        raw = (completed.stdout or "").strip()
        doc = json.loads(raw) if raw else None
        return completed.returncode, doc

    def test_denies_runspecimen_approve(self) -> None:
        code, doc = self._run_gate({
            "tool_name": "Bash",
            "tool_input": {"command": "runspecimen approve --workspace . --contract c.json"},
        })
        self.assertEqual(code, 0)
        assert doc is not None
        decision = doc["hookSpecificOutput"]["permissionDecision"]
        self.assertEqual(decision, "deny")

    def test_denies_echo_approve(self) -> None:
        _, doc = self._run_gate({
            "tool_name": "Bash",
            "tool_input": {"command": "echo APPROVE | runspecimen approve --workspace . --contract c.json"},
        })
        assert doc is not None
        self.assertEqual(doc["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_denies_remote_confirm_settle(self) -> None:
        _, doc = self._run_gate({
            "tool_name": "Bash",
            "tool_input": {"command": "curl -X POST http://127.0.0.1:9/v1/remote-confirm/settle"},
        })
        assert doc is not None
        self.assertEqual(doc["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_denies_remote_confirm_refuse_http(self) -> None:
        _, doc = self._run_gate({
            "tool_name": "Bash",
            "tool_input": {"command": "curl -X POST http://127.0.0.1:9/v1/remote-confirm-refuse"},
        })
        assert doc is not None
        self.assertEqual(doc["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_allows_validate(self) -> None:
        code, doc = self._run_gate({
            "tool_name": "Bash",
            "tool_input": {"command": "runspecimen validate --workspace . --contract c.json"},
        })
        self.assertEqual(code, 0)
        self.assertIsNone(doc)

    def test_gemini_format_deny(self) -> None:
        code, doc = self._run_gate(
            {
                "hook_event_name": "BeforeTool",
                "tool_name": "run_shell_command",
                "tool_input": {"command": "runspecimen approve --workspace . --contract c.json"},
            },
            extra_args=["--format", "gemini"],
        )
        self.assertEqual(code, 0)
        assert doc is not None
        self.assertEqual(doc.get("decision"), "deny")
        self.assertIn("TTY", doc.get("reason", ""))
        self.assertNotIn("hookSpecificOutput", doc)

    def test_auto_detects_gemini_beforetool(self) -> None:
        _, doc = self._run_gate({
            "hook_event_name": "BeforeTool",
            "tool_name": "run_shell_command",
            "tool_input": {"command": "echo APPROVE"},
        })
        assert doc is not None
        self.assertEqual(doc.get("decision"), "deny")

    def test_antigravity_toolcall_deny(self) -> None:
        code, doc = self._run_gate(
            {
                "toolCall": {
                    "name": "run_command",
                    "args": {
                        "CommandLine": "runspecimen approve --workspace . --contract c.json",
                        "Cwd": "/tmp",
                    },
                },
                "stepIdx": 0,
            },
            extra_args=["--format", "antigravity"],
        )
        self.assertEqual(code, 0)
        assert doc is not None
        self.assertEqual(doc.get("decision"), "deny")
        self.assertIn("TTY", doc.get("reason", ""))
        self.assertNotIn("hookSpecificOutput", doc)

    def test_auto_detects_antigravity_toolcall(self) -> None:
        _, doc = self._run_gate({
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "echo APPROVE"},
            },
        })
        assert doc is not None
        self.assertEqual(doc.get("decision"), "deny")

    def test_antigravity_allows_validate(self) -> None:
        code, doc = self._run_gate({
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "runspecimen validate --workspace . --contract c.json"},
            },
        })
        self.assertEqual(code, 0)
        self.assertIsNone(doc)

    def test_denies_mcp_tool_name_approve(self) -> None:
        _, doc = self._run_gate(
            {
                "hook_event_name": "BeforeTool",
                "tool_name": "mcp_runspecimen_approve",
                "tool_input": {},
            },
            extra_args=["--format", "gemini"],
        )
        assert doc is not None
        self.assertEqual(doc.get("decision"), "deny")

    def test_denies_ide_actions_approve_shell(self) -> None:
        _, doc = self._run_gate({
            "tool_name": "Bash",
            "tool_input": {
                "command": "python3 plugins/runspecimen/jetbrains/scripts/ide_actions.py approve --workspace .",
            },
        })
        assert doc is not None
        self.assertEqual(doc["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_allows_discuss_approve_lowercase(self) -> None:
        code, doc = self._run_gate({
            "tool_name": "Bash",
            "tool_input": {"command": "echo remember human must approve in tty"},
        })
        self.assertEqual(code, 0)
        self.assertIsNone(doc)


class McpAdapterTests(unittest.TestCase):
    def _rpc(self, request: dict) -> dict:
        completed = subprocess.run(
            [sys.executable, str(MCP)],
            input=json.dumps(request) + "\n",
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        lines = [line for line in (completed.stdout or "").splitlines() if line.strip()]
        self.assertTrue(lines)
        return json.loads(lines[0])

    def test_tools_list_excludes_approve(self) -> None:
        init = self._rpc({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
        })
        self.assertEqual(init["result"]["serverInfo"]["name"], "runspecimen")
        import importlib.util
        import re

        version_match = re.search(
            r'^__version__ = "([^"]+)"$',
            (ROOT / "src/runspecimen/__init__.py").read_text(encoding="utf-8"),
            re.MULTILINE,
        )
        self.assertIsNotNone(version_match)
        rc_spec = importlib.util.spec_from_file_location(
            "release_check_mcp_version",
            ROOT / "scripts" / "release_check.py",
        )
        release_check = importlib.util.module_from_spec(rc_spec)
        assert rc_spec is not None and rc_spec.loader is not None
        rc_spec.loader.exec_module(release_check)
        expected = release_check.plugin_version_for_python(version_match.group(1))
        self.assertEqual(init["result"]["serverInfo"]["version"], expected)
        # New process per request (stdio ends); call tools/list alone is enough for allow-list.
        listed = self._rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        names = {tool["name"] for tool in listed["result"]["tools"]}
        self.assertIn("validate", names)
        self.assertIn("verify", names)
        self.assertNotIn("approve", names)
        self.assertNotIn("remote-confirm", names)

    def test_tools_call_rejects_approve_name(self) -> None:
        response = self._rpc({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "approve", "arguments": {}},
        })
        self.assertTrue(response["result"]["isError"])
        text = response["result"]["content"][0]["text"]
        self.assertIn("not available", text.lower())


class JetBrainsIdeActionTests(unittest.TestCase):
    def test_request_approval_prints_handoff_only(self) -> None:
        completed = subprocess.run(
            [
                sys.executable,
                str(IDE_ACTIONS),
                "request-approval",
                "--workspace",
                str(ROOT),
                "--contract",
                str(ROOT / "examples" / "demo_contract.json"),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        out = completed.stdout or ""
        self.assertIn("runspecimen approve", out)
        self.assertIn("Human TTY approval required", out)
        self.assertNotIn("APPROVE\n", out)

    def test_rejects_approve_action_name(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(IDE_ACTIONS), "approve", "--workspace", str(ROOT)],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(completed.returncode, 0)
        combined = (completed.stdout or "") + (completed.stderr or "")
        self.assertTrue("approve" in combined.lower() or "invalid" in combined.lower() or completed.returncode == 2)



class PluginApproveBoundaryExtras(unittest.TestCase):
    """High-value gaps beyond the base approve-gate suite (Track F)."""

    LIFECYCLE = frozenset({
        "about", "dashboard", "doctor", "validate", "status",
        "preflight", "run", "postflight", "verify",
        "decisions_search", "requirements_report", "freshness_check",
    })

    def test_adapter_and_mcp_allowed_sets_match_lifecycle_only(self) -> None:
        adapter_src = ADAPTER.read_text(encoding="utf-8")
        mcp_src = MCP.read_text(encoding="utf-8")
        self.assertIn("ALLOWED = frozenset({", adapter_src)
        self.assertIn("ALLOWED = frozenset({", mcp_src)
        # Import ALLOWED without executing PATH-dependent main paths.
        import importlib.util

        def load_allowed(path: Path) -> frozenset[str]:
            spec = importlib.util.spec_from_file_location(path.stem, path)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return frozenset(mod.ALLOWED)

        adapter_allowed = load_allowed(ADAPTER)
        mcp_allowed = load_allowed(MCP)
        self.assertEqual(adapter_allowed, self.LIFECYCLE)
        self.assertEqual(mcp_allowed, self.LIFECYCLE)
        self.assertEqual(adapter_allowed, mcp_allowed)
        for forbidden in ("approve", "shell", "execute", "remote-confirm", "settle"):
            self.assertNotIn(forbidden, adapter_allowed)
            self.assertNotIn(forbidden, mcp_allowed)

    def test_adapter_rejects_shell_execute_settle_names(self) -> None:
        for action in ("shell", "execute", "remote-confirm", "settle", "approve"):
            completed = subprocess.run(
                [sys.executable, str(ADAPTER), action, "--workspace", str(ROOT)],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(completed.returncode, 0, action)

    def test_mcp_tools_list_equals_lifecycle_and_rejects_shell_execute_settle(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(MCP)],
            input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n",
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        listed = json.loads(completed.stdout.strip().splitlines()[0])
        names = {tool["name"] for tool in listed["result"]["tools"]}
        self.assertEqual(names, self.LIFECYCLE)
        for bad in ("approve", "shell", "execute", "settle", "remote-confirm"):
            response = subprocess.run(
                [sys.executable, str(MCP)],
                input=json.dumps({
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": bad, "arguments": {}},
                }) + "\n",
                check=False,
                capture_output=True,
                text=True,
            )
            doc = json.loads(response.stdout.strip().splitlines()[0])
            self.assertTrue(doc["result"]["isError"], bad)

    def test_mcp_instructions_require_tty_approve(self) -> None:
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
        instructions = json.dumps(doc).lower()
        self.assertTrue("tty" in instructions or "approve" in instructions)

    def test_freshness_check_evaluates_without_writing(self) -> None:
        import os
        import tempfile

        antigravity = PLUGIN / "antigravity" / "scripts" / "runspecimen_mcp.py"
        for source in (MCP, ADAPTER):
            text = source.read_text(encoding="utf-8")
            self.assertIn('"evaluate"', text)
            self.assertNotIn('"freshness",\n                "check"', text)
        self.assertIn("runspecimen_mcp.py", antigravity.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(prefix="rs-mcp-fresh-") as td:
            root = Path(td)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            log = root / "argv.txt"
            stub = bin_dir / "runspecimen"
            stub.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$RS_ARGV_LOG\"\nexit 0\n",
                encoding="utf-8",
            )
            stub.chmod(0o755)
            ws = root / "ws"
            ws.mkdir()
            contract = ws / "contract.json"
            contract.write_text("{}\n", encoding="utf-8")
            env = os.environ.copy()
            env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
            env["RS_ARGV_LOG"] = str(log)
            adapter = subprocess.run(
                [
                    sys.executable,
                    str(ADAPTER),
                    "freshness_check",
                    "--workspace",
                    str(ws),
                    "--contract",
                    str(contract),
                ],
                check=False,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(adapter.returncode, 0, adapter.stderr)
            recorded = log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(recorded[:2], ["freshness", "evaluate"])
            self.assertNotIn("check", recorded)
            self.assertFalse(list(ws.rglob("freshness_report.json")))
            log.write_text("", encoding="utf-8")
            mcp = subprocess.run(
                [sys.executable, str(MCP)],
                input=json.dumps({
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {
                        "name": "freshness_check",
                        "arguments": {
                            "workspace": str(ws),
                            "contract": str(contract),
                        },
                    },
                }) + "\n",
                check=False,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(mcp.returncode, 0, mcp.stderr)
            recorded = log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(recorded[:2], ["freshness", "evaluate"])
            self.assertFalse(list(ws.rglob("freshness_report.json")))
            log.write_text("", encoding="utf-8")
            staged = subprocess.run(
                [sys.executable, str(antigravity)],
                input=json.dumps({
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {
                        "name": "freshness_check",
                        "arguments": {
                            "workspace": str(ws),
                            "contract": str(contract),
                        },
                    },
                }) + "\n",
                check=False,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(staged.returncode, 0, staged.stderr)
            recorded = log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(recorded[:2], ["freshness", "evaluate"])
            self.assertNotIn("approve", recorded)
            self.assertFalse(list(ws.rglob("freshness_report.json")))

    def _gate(self, payload: dict, extra: list[str] | None = None) -> dict | None:
        completed = subprocess.run(
            [sys.executable, str(GATE), *(extra or [])],
            input=json.dumps(payload),
            check=False,
            capture_output=True,
            text=True,
        )
        raw = (completed.stdout or "").strip()
        return json.loads(raw) if raw else None

    def test_gate_denies_printf_and_python_m_approve(self) -> None:
        for command in (
            "printf APPROVE | runspecimen approve --workspace . --contract c.json",
            "python -m runspecimen approve --workspace . --contract c.json",
            "python3 -m runspecimen approve --workspace . --contract c.json",
        ):
            doc = self._gate({"tool_name": "Bash", "tool_input": {"command": command}})
            assert doc is not None
            self.assertEqual(doc["hookSpecificOutput"]["permissionDecision"], "deny", command)

    def test_gate_denies_claude_mcp_tool_name_and_nested_arguments(self) -> None:
        doc = self._gate({
            "tool_name": "mcp__runspecimen__approve",
            "tool_input": {},
        })
        assert doc is not None
        self.assertEqual(doc["hookSpecificOutput"]["permissionDecision"], "deny")
        doc = self._gate({
            "tool_name": "Bash",
            "arguments": {"command": "runspecimen approve --workspace . --contract c.json"},
        })
        assert doc is not None
        self.assertEqual(doc["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_gate_denies_companion_v1_approve_path(self) -> None:
        doc = self._gate({
            "tool_name": "Bash",
            "tool_input": {"command": "curl -X POST http://127.0.0.1:9/v1/approve"},
        })
        assert doc is not None
        self.assertEqual(doc["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_gate_claude_format_forced(self) -> None:
        doc = self._gate(
            {
                "hook_event_name": "BeforeTool",
                "tool_name": "Bash",
                "tool_input": {"command": "echo APPROVE"},
            },
            extra=["--format", "claude"],
        )
        assert doc is not None
        self.assertIn("hookSpecificOutput", doc)
        self.assertEqual(doc["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_skills_rules_commands_forbid_typing_approve(self) -> None:
        paths = [
            PLUGIN / "skills" / "runspecimen" / "SKILL.md",
            PLUGIN / "windsurf" / "skills" / "runspecimen" / "SKILL.md",
            PLUGIN / "windsurf" / "rules" / "runspecimen.md",
            PLUGIN / "commands" / "request-approval.md",
            PLUGIN / "grok" / "AGENTS.md",
            PLUGIN / "GEMINI.md",
            PLUGIN / "antigravity" / "skills" / "runspecimen" / "SKILL.md",
            PLUGIN / "antigravity" / "rules" / "runspecimen.md",
            PLUGIN / "muse" / "skills" / "runspecimen" / "SKILL.md",
        ]
        for path in paths:
            self.assertTrue(path.is_file(), path)
            text = path.read_text(encoding="utf-8").lower()
            self.assertTrue(
                "never type" in text
                or "must not" in text
                or "do not type" in text
                or "do not" in text and "approve" in text,
                path,
            )
            self.assertTrue("pipe" in text or "tty" in text or "real terminal" in text, path)

    def test_approve_safety_docs_cover_cloud_lease_and_yolo(self) -> None:
        integrations = (ROOT / "docs" / "INTEGRATIONS.md").read_text(encoding="utf-8").lower()
        skill = (PLUGIN / "skills" / "runspecimen" / "SKILL.md").read_text(encoding="utf-8").lower()
        for blob in (integrations, skill):
            self.assertIn("cloud", blob)
            self.assertIn("lease", blob)
            self.assertIn("can_approve", blob)
        self.assertIn("--yolo", integrations)
        self.assertIn("not submitted", integrations)
        muse_readme = (PLUGIN / "muse" / "README.md").read_text(encoding="utf-8").lower()
        self.assertIn("--disable-approval", muse_readme)
        self.assertIn("not compatible", muse_readme)
    def test_hooks_wire_claude_and_gemini_gates(self) -> None:
        claude = json.loads((PLUGIN / "hooks" / "claude-hooks.json").read_text(encoding="utf-8"))
        gemini = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("PreToolUse", claude["hooks"])
        self.assertIn("BeforeTool", gemini["hooks"])
        claude_blob = json.dumps(claude)
        gemini_blob = json.dumps(gemini)
        self.assertIn("block_approve_gate.py", claude_blob)
        self.assertIn("block_approve_gate.py", gemini_blob)
        gemini_ext = json.loads((PLUGIN / "gemini-extension.json").read_text(encoding="utf-8"))
        self.assertTrue(any("approve" in str(item).lower() for item in gemini_ext.get("excludeTools", [])))
        agy = json.loads((PLUGIN / "antigravity" / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("block_approve_gate.py", json.dumps(agy))
        self.assertIn("--format antigravity", json.dumps(agy))

    def test_plugin_scripts_have_no_network_phone_home(self) -> None:
        forbidden_imports = ("urllib.request", "http.client", "requests", "aiohttp")
        for path in (ADAPTER, GATE, MCP, IDE_ACTIONS):
            text = path.read_text(encoding="utf-8")
            for item in forbidden_imports:
                self.assertNotIn(f"import {item}", text, path.name)
                self.assertNotIn(f"from {item}", text, path.name)
            # No outbound URL literals; deny-docs may say "no network phone-home".
            for url in ("https://", "http://"):
                residual = text.lower().replace("http://127.0.0.1", "")
                self.assertNotIn(url, residual, path.name)


class PackagedMcpAdapterTests(unittest.TestCase):
    """MCP must start from the plugin ZIP without the git checkout tree."""

    def _extract_plugin_outside_checkout(self) -> tuple[Path, Path, Path]:
        release_check = _load_release_check()
        staging = Path(tempfile.mkdtemp(prefix="rs-plugin-zip-"))
        zip_path = staging / "runspecimen-plugin.zip"
        extract_root = staging / "extracted"
        extract_root.mkdir()
        release_check.build_plugin(ROOT, zip_path)
        with zipfile.ZipFile(zip_path) as archive:
            archive.extractall(extract_root)
        plugin_root = extract_root / "runspecimen"
        self.assertTrue(plugin_root.is_dir(), plugin_root)
        # Prove the extracted tree cannot see the checkout's src/.
        self.assertFalse((plugin_root / "src" / "runspecimen" / "__init__.py").exists())
        self.assertFalse((extract_root / "src").exists())
        canonical = plugin_root / "scripts" / "runspecimen_mcp.py"
        antigravity = plugin_root / "antigravity" / "scripts" / "runspecimen_mcp.py"
        self.assertTrue(canonical.is_file(), canonical)
        self.assertTrue(antigravity.is_file(), antigravity)
        return staging, canonical, antigravity

    def test_packaged_mcp_initialize_reports_package_version(self) -> None:
        py_version = _python_version()
        release_check = _load_release_check()
        expected = release_check.plugin_version_for_python(py_version)
        staging, canonical, antigravity = self._extract_plugin_outside_checkout()
        try:
            for script in (canonical, antigravity):
                with self.subTest(script=script.name, parent=script.parent.name):
                    response = _mcp_initialize(script)
                    server = response["result"]["serverInfo"]
                    self.assertEqual(server["name"], "runspecimen")
                    self.assertEqual(server["version"], expected)
                    # Stable cuts keep python and plugin spellings identical.
                    self.assertEqual(server["version"], py_version)
        finally:
            import shutil

            shutil.rmtree(staging, ignore_errors=True)

    def test_mcp_server_version_comes_from_plugin_manifest(self) -> None:
        text = MCP.read_text(encoding="utf-8")
        self.assertIn("_server_version_from_plugin_manifest", text)
        self.assertNotIn('parents[3]', text)
        self.assertNotIn("src/runspecimen/__init__.py", text)
        manifest = json.loads(
            (PLUGIN / ".cursor-plugin" / "plugin.json").read_text(encoding="utf-8")
        )
        release_check = _load_release_check()
        expected = release_check.plugin_version_for_python(_python_version())
        self.assertEqual(manifest["version"], expected)
        response = _mcp_initialize(MCP)
        self.assertEqual(response["result"]["serverInfo"]["version"], expected)
        response_agy = _mcp_initialize(ANTIGRAVITY_MCP)
        self.assertEqual(
            response_agy["result"]["serverInfo"]["version"],
            expected,
        )


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module
posix_only_module('plugin / lifecycle')
