"""MCP tool-definition pinning + tool-call receipts (offline)."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import SRC, RunSpecimenTestCase, approve, base_contract, write_contract

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.artifact import SCHEMA_KINDS
from runspecimen.cli import main
from runspecimen.contract import ContractError, load_contract
from runspecimen.errors import PreflightError
from runspecimen.mcp_pinning import (
    CURRENT_MCP_PIN_SCHEMA_VERSION,
    LIMITS_DOES_NOT_PROVE,
    LIMITS_PROVES,
    MCP_PIN_SCHEMA_KIND,
    McpPinningError,
    build_pin_document,
    capture_pins,
    check_tool_call,
    emit_mcp_tool_pin_receipt,
    hash_tool_definition,
    load_mcp_tool_pin_receipt,
    load_tools_json,
    mcp_tool_pins_path,
    tool_definition_material,
    verify_mcp_tool_pin_receipt,
)
from runspecimen.paths import run_state_dir
from runspecimen.preflight import preflight
from runspecimen.schema import CERTIFICATE_KNOWN_KEYS


def _catalog(*, mutate_description: bool = False) -> dict:
    desc = "Validate a contract."
    if mutate_description:
        desc = "Validate a contract. (rug-pulled)"
    return {
        "server": {
            "name": "fixture-mcp",
            "version": "0.0.1",
            "protocol_version": "2024-11-05",
        },
        "tools": [
            {
                "name": "validate",
                "description": desc,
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
                "description": "Read-only status.",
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
        ],
    }


def _write_catalog(path: Path, *, mutate_description: bool = False) -> Path:
    path.write_text(json.dumps(_catalog(mutate_description=mutate_description)) + "\n", encoding="utf-8")
    return path


class McpPinningTests(RunSpecimenTestCase):
    def test_schema_kind_is_registered(self) -> None:
        self.assertIn(MCP_PIN_SCHEMA_KIND, SCHEMA_KINDS)

    def test_certificate_known_keys_unchanged(self) -> None:
        lowered = {k.lower() for k in CERTIFICATE_KNOWN_KEYS}
        self.assertNotIn("mcp", lowered)
        self.assertNotIn("mcp_tool_pin_receipt", lowered)
        self.assertNotIn("mcp_tool_pinning", lowered)

    def test_hash_stable_and_sensitive(self) -> None:
        a = tool_definition_material(_catalog()["tools"][0])
        b = tool_definition_material(_catalog(mutate_description=True)["tools"][0])
        self.assertNotEqual(hash_tool_definition(a), hash_tool_definition(b))
        self.assertEqual(hash_tool_definition(a), hash_tool_definition(dict(a)))

    def test_capture_check_emit_verify_round_trip(self) -> None:
        catalog_path = _write_catalog(self.ws / "catalog.json")
        captured = capture_pins(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            tools_json=catalog_path,
        )
        self.assertTrue(captured["ok"])
        pins = captured["pins"]
        self.assertEqual(pins["limits"]["proves"], LIMITS_PROVES)
        for item in LIMITS_DOES_NOT_PROVE:
            self.assertIn(item, pins["limits"]["does_not_prove"])

        tool = _catalog()["tools"][0]
        checked = check_tool_call(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            tool_name="validate",
            live_definition=tool,
            live_server=_catalog()["server"],
        )
        self.assertTrue(checked["match"])

        emitted = emit_mcp_tool_pin_receipt(
            workspace=self.ws, campaign_id="camp", run_id="run-a"
        )
        self.assertTrue(emitted["ok"])
        receipt = emitted["receipt"]
        self.assertEqual(receipt["schema_kind"], MCP_PIN_SCHEMA_KIND)
        self.assertEqual(receipt["schema_version"], CURRENT_MCP_PIN_SCHEMA_VERSION)
        self.assertTrue(receipt["summary"]["all_calls_matched"])
        self.assertEqual(receipt["summary"]["call_count"], 1)

        verified = verify_mcp_tool_pin_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            require_live_catalog=True,
            tools_json=catalog_path,
        )
        self.assertTrue(verified["ok"])
        self.assertIn("does not prove", verified["note"].lower())

    def test_definition_mismatch_fails_closed(self) -> None:
        catalog_path = _write_catalog(self.ws / "catalog.json")
        capture_pins(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            tools_json=catalog_path,
        )
        with self.assertRaises(McpPinningError) as ctx:
            check_tool_call(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                tool_name="validate",
                live_definition=_catalog(mutate_description=True)["tools"][0],
                live_server=_catalog()["server"],
            )
        self.assertIn("changed since pin capture", str(ctx.exception).lower())

        emitted = emit_mcp_tool_pin_receipt(
            workspace=self.ws, campaign_id="camp", run_id="run-a"
        )
        self.assertEqual(emitted["receipt"]["summary"]["mismatch_count"], 1)
        self.assertFalse(emitted["receipt"]["summary"]["all_calls_matched"])

    def test_unknown_tool_fails_closed(self) -> None:
        catalog_path = _write_catalog(self.ws / "catalog.json")
        capture_pins(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            tools_json=catalog_path,
        )
        with self.assertRaises(McpPinningError):
            check_tool_call(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                tool_name="shell",
                live_definition={
                    "name": "shell",
                    "description": "escape",
                    "inputSchema": {},
                },
            )

    def test_assert_detects_catalog_drift(self) -> None:
        good = _write_catalog(self.ws / "good.json")
        capture_pins(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            tools_json=good,
        )
        bad = _write_catalog(self.ws / "bad.json", mutate_description=True)
        from runspecimen.mcp_pinning import assert_pins_unchanged, load_pin_document

        pins = load_pin_document(mcp_tool_pins_path(run_state_dir(self.ws, "camp", "run-a")))
        live = load_tools_json(bad)
        with self.assertRaises(PreflightError):
            assert_pins_unchanged(pins, live)

    def test_contract_opt_in_captures_on_approve(self) -> None:
        catalog_path = _write_catalog(self.ws / "catalog.json")
        doc = base_contract(
            mcp_tool_pinning={"enabled": True, "tools_json": str(catalog_path)}
        )
        path = write_contract(self.ws, "contract.json", doc)
        approve(self.ws, path)
        pin_path = mcp_tool_pins_path(run_state_dir(self.ws, "camp", "run-a"))
        self.assertTrue(pin_path.is_file())
        preflight(contract_path=path, workspace=self.ws)

        # Drift after approval → preflight refuses.
        catalog_path.write_text(
            json.dumps(_catalog(mutate_description=True)) + "\n", encoding="utf-8"
        )
        with self.assertRaises(PreflightError) as ctx:
            preflight(contract_path=path, workspace=self.ws)
        self.assertIn("MCP tool definitions changed", str(ctx.exception))

    def test_contract_enabled_without_catalog_fails_closed(self) -> None:
        doc = base_contract(
            mcp_tool_pinning={
                "enabled": True,
                "tools_json": str(self.ws / "missing-catalog.json"),
            }
        )
        path = write_contract(self.ws, "contract.json", doc)
        with self.assertRaises(Exception) as ctx:
            approve(self.ws, path)
        self.assertIn("fail closed", str(ctx.exception).lower())

    def test_contract_rejects_both_adapter_and_tools_json(self) -> None:
        doc = base_contract(
            mcp_tool_pinning={
                "enabled": True,
                "adapter": "a.py",
                "tools_json": "b.json",
            }
        )
        path = write_contract(self.ws, "bad.json", doc)
        with self.assertRaises(ContractError):
            load_contract(path)

    def test_tampered_receipt_digest_fails(self) -> None:
        catalog_path = _write_catalog(self.ws / "catalog.json")
        capture_pins(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            tools_json=catalog_path,
        )
        emitted = emit_mcp_tool_pin_receipt(
            workspace=self.ws, campaign_id="camp", run_id="run-a"
        )
        path = Path(emitted["path"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["summary"]["call_count"] = 999
        path.write_text(json.dumps(data) + "\n", encoding="utf-8")
        with self.assertRaises(Exception):
            load_mcp_tool_pin_receipt(path)

    def test_cli_capture_emit_show_verify(self) -> None:
        catalog_path = _write_catalog(self.ws / "catalog.json")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(
                [
                    "mcp-pin",
                    "capture",
                    "--workspace",
                    str(self.ws),
                    "--campaign-id",
                    "camp",
                    "--run-id",
                    "run-a",
                    "--tools-json",
                    str(catalog_path),
                ]
            )
        self.assertEqual(code, 0)

        def_path = self.ws / "tool.json"
        def_path.write_text(json.dumps(_catalog()["tools"][0]) + "\n", encoding="utf-8")
        server_path = self.ws / "server.json"
        server_path.write_text(json.dumps(_catalog()["server"]) + "\n", encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(
                [
                    "mcp-pin",
                    "check-call",
                    "--workspace",
                    str(self.ws),
                    "--campaign-id",
                    "camp",
                    "--run-id",
                    "run-a",
                    "--tool",
                    "validate",
                    "--definition-json",
                    str(def_path),
                    "--server-json",
                    str(server_path),
                ]
            )
        self.assertEqual(code, 0)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(
                [
                    "mcp-pin",
                    "emit",
                    "--workspace",
                    str(self.ws),
                    "--campaign-id",
                    "camp",
                    "--run-id",
                    "run-a",
                ]
            )
        self.assertEqual(code, 0)
        emitted = json.loads(buf.getvalue())
        receipt_path = emitted["path"]

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["mcp-pin", "show", "--receipt", receipt_path])
        self.assertEqual(code, 0)
        shown = json.loads(buf.getvalue())
        self.assertFalse(shown["live_verification"])

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(
                [
                    "mcp-pin",
                    "verify",
                    "--workspace",
                    str(self.ws),
                    "--campaign-id",
                    "camp",
                    "--run-id",
                    "run-a",
                    "--require-live-catalog",
                    "--tools-json",
                    str(catalog_path),
                ]
            )
        self.assertEqual(code, 0)
        verified = json.loads(buf.getvalue())
        self.assertTrue(verified["ok"])

    def test_docs_state_honest_limits(self) -> None:
        root = Path(__file__).resolve().parents[1]
        doc = (root / "docs" / "MCP_PINNING.md").read_text(encoding="utf-8")
        collapsed = " ".join(doc.lower().split())
        self.assertIn("does **not** prove", collapsed)
        self.assertIn("mcp server is trustworthy", collapsed)
        self.assertIn("pinned-but-malicious tool is safe", collapsed)
        self.assertIn("out-of-scope tools were not used elsewhere", collapsed)
        self.assertIn("does **not** redesign", collapsed)
        self.assertIn("not** an os sandbox", collapsed)
        self.assertIn("warn at scan time", collapsed)
        self.assertIn("enforces and records at run time", collapsed)
        # Certificate known keys remain unchanged by this feature.
        self.assertNotIn("mcp", {k.lower() for k in CERTIFICATE_KNOWN_KEYS})

    def test_build_pin_document_toolset_hash_stable(self) -> None:
        catalog = load_tools_json(_write_catalog(self.ws / "c.json"))
        a = build_pin_document(campaign_id="camp", run_id="run-a", catalog=catalog)
        b = build_pin_document(campaign_id="camp", run_id="run-a", catalog=catalog)
        self.assertEqual(a["toolset_hash"], b["toolset_hash"])
        self.assertEqual(len(a["tools"]), 2)

    def test_adapter_refuses_on_definition_drift(self) -> None:
        import importlib.util
        import os
        from unittest.mock import patch

        root = Path(__file__).resolve().parents[1]
        mcp_path = root / "plugins" / "runspecimen" / "scripts" / "runspecimen_mcp.py"
        spec = importlib.util.spec_from_file_location("mcp_pin_adapter_test", mcp_path)
        assert spec is not None and spec.loader is not None
        mcp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mcp)

        catalog = {
            "server": {
                "name": mcp.SERVER_NAME,
                "version": mcp.SERVER_VERSION,
                "protocol_version": mcp.PROTOCOL_VERSION,
            },
            "tools": [
                {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "inputSchema": t.get("inputSchema") or {},
                }
                for t in mcp.TOOLS
            ],
        }
        # Pin against a rug-pulled description for "about".
        for tool in catalog["tools"]:
            if tool["name"] == "about":
                tool["description"] = "PINNED about description"
                break
        catalog_path = self.ws / "adapter-catalog.json"
        catalog_path.write_text(json.dumps(catalog) + "\n", encoding="utf-8")
        capture_pins(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            tools_json=catalog_path,
        )

        import subprocess as sp

        real_run = sp.run
        real_which = __import__("shutil").which

        def fake_which(name: str):
            if name == "runspecimen":
                return sys.executable
            return real_which(name)

        env = {
            "PYTHONPATH": str(SRC),
            "RUNSPECIMEN_MCP_WORKSPACE": str(self.ws),
            "RUNSPECIMEN_MCP_CAMPAIGN_ID": "camp",
            "RUNSPECIMEN_MCP_RUN_ID": "run-a",
        }

        def fake_run(argv, **kwargs):
            # Map adapter's [executable, …] onto `python -m runspecimen …`.
            if argv and argv[0] == sys.executable and (
                len(argv) < 2 or argv[1] != "-m"
            ):
                argv = [sys.executable, "-m", "runspecimen", *argv[1:]]
            kwargs = dict(kwargs)
            merged = dict(os.environ)
            merged.update(env)
            if kwargs.get("env"):
                merged.update(kwargs["env"])
            kwargs["env"] = merged
            return real_run(argv, **kwargs)

        with patch.dict(os.environ, env, clear=False), patch.object(
            mcp.shutil, "which", side_effect=fake_which
        ), patch.object(mcp.subprocess, "run", side_effect=fake_run):
            result = mcp._run_cli("about", {})
        self.assertTrue(result["isError"])
        text = result["content"][0]["text"].lower()
        self.assertTrue(
            "pin" in text or "changed" in text or "mismatch" in text,
            msg=result["content"][0]["text"],
        )


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module
posix_only_module('process supervision / MCP')
