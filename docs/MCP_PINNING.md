# MCP tool-definition pinning + tool-call receipts

Opt-in defense against MCP **rug-pull**: a connected MCP server silently changes
a tool's name, description, input schema, or server identity mid-session or
between approval and use.

RunSpecimen captures hashes of in-scope tool definitions (and server identity)
under the workspace lease at approval / `mcp-pin capture` time, re-checks them
at preflight/run and on each MCP `tools/call`, and fails closed on mismatch.
Results bind into an ADR-005 sidecar (`schema_kind: mcp_tool_pin_receipt`).
This does **not** redesign `certificate.json`, HMAC/Ed25519 signing, or live
`verify`.

## Honest limits

| Proves | Does **not** prove |
| --- | --- |
| Pinned MCP tool definitions and server identity matched at capture and at each recorded invocation for in-scope tools under the approved, bounded ceremony | The MCP server is trustworthy |
| A tamper-evident record of which pinned tools were called and whether each call matched the pin | A pinned-but-malicious tool is safe |
| | Out-of-scope tools were not used elsewhere |

RunSpecimen is tamper-evident provenance / attestation infrastructure for one
human-approved bounded step. It is **not** an OS sandbox and not a proof that
the connected MCP server, its host, or its tools are benign.

Competitive framing (accurate only as stated): tools such as Invariant or Snyk
MCP-Scan **warn at scan time**. This feature **enforces and records at run
time** for pinned definitions under opt-in, bounded conditions. Do not read
that as broader MCP security or supply-chain assurance.

## Opt-in

### Contract field

```json
{
  "mcp_tool_pinning": {
    "enabled": true
  }
}
```

Rules:

- Absent `mcp_tool_pinning` means disabled.
- Object present defaults `enabled` to true.
- Optional `adapter` (path to the narrow RunSpecimen MCP script) or
  `tools_json` (offline `{server, tools}` catalog) — mutually exclusive.
- When enabled, approve captures pins under the workspace lease and fails
  closed if the catalog cannot be loaded. Preflight and run re-hash and refuse
  on drift (same abort posture as isolation tool/image change).

### CLI (also works without the contract field)

```bash
runspecimen mcp-pin capture --workspace . --campaign-id CAMP --run-id RUN \
  [--contract contract.json] [--adapter path/to/runspecimen_mcp.py | --tools-json catalog.json]
runspecimen mcp-pin assert --workspace . --campaign-id CAMP --run-id RUN
runspecimen mcp-pin check-call --workspace . --campaign-id CAMP --run-id RUN \
  --tool validate --definition-json /tmp/tool.json [--server-json /tmp/server.json]
runspecimen mcp-pin emit --workspace . --campaign-id CAMP --run-id RUN
runspecimen mcp-pin verify --workspace . --campaign-id CAMP --run-id RUN \
  [--require-live-catalog]
runspecimen mcp-pin show --receipt .runspecimen/runs/CAMP/RUN/mcp_tool_pin_receipt.json
```

## MCP adapter enforcement

The narrow Cursor / Codex / Antigravity adapter
(`plugins/runspecimen/scripts/runspecimen_mcp.py`) calls
`runspecimen mcp-pin check-call` before launching the CLI when:

- `mcp_tool_pins.json` exists for the campaign/run (from tool args or
  `RUNSPECIMEN_MCP_WORKSPACE` / `RUNSPECIMEN_MCP_CAMPAIGN_ID` /
  `RUNSPECIMEN_MCP_RUN_ID`), or
- `RUNSPECIMEN_MCP_PINNING=1` is set (then missing workspace/ids or missing
  pins fail closed).

On mismatch the call is refused, the mismatch is appended to the call log, and
an event is recorded when a run state directory exists. No new transport is
invented; the adapter still shells to the existing CLI under the lease domain.

## Sidecar shape

```json
{
  "schema_kind": "mcp_tool_pin_receipt",
  "schema_version": 1,
  "artifact_digest": "…",
  "limits": {
    "proves": "…",
    "does_not_prove": [
      "The MCP server is trustworthy",
      "A pinned-but-malicious tool is safe",
      "Out-of-scope tools were not used elsewhere"
    ]
  },
  "server": {"name": "runspecimen", "version": "…", "protocol_version": "…"},
  "server_identity_hash": "…",
  "toolset_hash": "…",
  "pinned_tools": [{"name": "validate", "definition_hash": "…"}],
  "calls": [
    {
      "tool": "validate",
      "match": true,
      "pinned_definition_hash": "…",
      "live_definition_hash": "…"
    }
  ],
  "summary": {
    "pinned_tool_count": 12,
    "call_count": 1,
    "mismatch_count": 0,
    "all_calls_matched": true
  }
}
```

Unknown `schema_kind` / unsupported `schema_version` fail closed. Digests use
shared evidence-layer `artifact_digest` rules
([ADR-005](ADR-005-evidence-expansion.md),
[SCHEMA_COMPATIBILITY.md](SCHEMA_COMPATIBILITY.md)).

## Events

When pinning is active:

- `mcp_tool_pins_captured`
- `mcp_tool_call_verified`
- `mcp_tool_definition_mismatch`

## Related

| Surface | Role |
| --- | --- |
| `verify` | Live certificate + chain + outputs |
| `mcp-pin …` | This feature (sidecar; not certificate verify) |
| Narrow MCP adapter | Opt-in pin check before each allowed tool call |

## Non-goals

- Redesigning receipt or signing schemas
- Claiming the MCP server, host, or tools are trustworthy
- Proving no out-of-scope MCP tools were used elsewhere
- Inventing an OS sandbox or a new MCP transport
- Replacing scan-time MCP security products
