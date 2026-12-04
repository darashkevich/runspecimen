# RunSpecimen user guide

Practical how-to for the local CLI. This guide matches the installed
`runspecimen` commands and current stable-cut limits
(`0.2.0`, stable cut preparation; tag not pushed). For a short product overview see
[ABOUT.md](ABOUT.md); for product intent see
[PRODUCT_PLAN.md](PRODUCT_PLAN.md); for short Q&A see [FAQ.md](FAQ.md).

## What it is / what it is not

**It is** a local safety and evidence layer for consequential agent-driven
commands: one human-approved, bounded run at a time; crash-safe state;
mandatory postflight before a successor; tamper-evident hash-chained receipts.

**It is not:**

- An OS sandbox. The default `isolation.backend` is `none`: wall timeout,
  process-group cleanup, and path checks do not confine a hostile payload.
  Opt-in `sandbox-exec` (macOS, when installed), `bwrap` (Linux, when
  installed), and `docker` / `podman` / `microvm` (local image digest in the
  event log; no pull) relocate or confine the payload. The receipt records the
  residual risk. A missing declared backend or local image fails closed.
- A job scheduler. No cron, watchers, fan-out, or parallel workers in one
  workspace lease domain.
- Absolute non-repudiation or scientific proof. Receipts are locally
  hash-chained. Default `sign` is shared-secret HMAC. Optional Ed25519
  (`pip install 'runspecimen[ed25519]'`) enables offline public-key verify, but
  trusted success still needs an external trust anchor and soft-key custody is
  not absolute non-repudiation. See [ED25519_RECEIPTS.md](ED25519_RECEIPTS.md).
- Proof that a scientific or engineering claim is true. A green postflight
  means the approved contract ran under recorded provenance and assertions
  passed.

Approval always requires an interactive TTY. Agents and adapters cannot
approve through the app. Planted or edited `approval.json` files fail preflight,
run, and verify. The hash chain is unkeyed: a program running as you that can
edit RunSpecimen's files can still add a fake approval to the record. Signing
with a key the agent can't access lets you check afterwards that a receipt is
authentic, when a signature is required and checked; it does not stop a program
running as you from adding a fake approval or running the job.

## Requirements, evidence, and freshness (ADR-005)

These commands ship in `0.2.0` (they first shipped in rc15 and were not in rc14). They are separate from `verify`:

```bash
runspecimen requirements validate --manifest task_manifest.json
runspecimen requirements check --workspace . --contract contract.json --manifest task_manifest.json
runspecimen requirements report --workspace . --campaign-id CAMP --run-id RUN
runspecimen freshness check --workspace . --contract contract.json --manifest task_manifest.json
runspecimen freshness evaluate --workspace . --contract contract.json
```

`requirements check` writes an evidence report. Exit 0 means `checks_passed`
(aggregate passed and `final_state_certifiable`). `receipt_bound` stays false
until postflight binds the digest. Exit 1 means the checks did not pass.
Exit 2 means the check was refused. The report's `authenticity` field is
unchanged by that exit code. `freshness check` writes `freshness_report.json`.
`freshness evaluate` and the MCP `freshness_check` tool compute applicability
and do not write that file.

Outcomes are provider-collected (`unittest`, optional `pytest`, `command_status`).
Skipped, collection errors, and manual/unverifiable requirements are **not**
success. Passing configured checks is not universal correctness. Source changes
during checks refuse final-state certification. Freshness marks evidence
**stale** without rewriting historical outcomes. The dashboard shows check
outcome and applicability as distinct from receipt authenticity.

Config sync is explicit: `runspecimen config preview|apply|export|rollback`.
`doctor` never silently syncs. Snapshots restore to a separate directory by
default (`runspecimen snapshot …`). Usage imports keep unknown amounts unknown
(`runspecimen usage import|summarize`). Cross-repo readiness and eval compare
are bounded (`coordination`, `eval`). Opt-in exact-match fast path:
`runspecimen eval complete --config … --input …` (see [FASTPATH.md](FASTPATH.md)).
Eval Integrity Mode (runner≠grader, N-repeat stability, HMAC benchmark
attestation) is documented in [EVAL_INTEGRITY.md](EVAL_INTEGRITY.md); CLI:
`runspecimen eval integrity-verify-attestation|integrity-sign-attestation|integrity-verify-signed`.
Local demo: `runspecimen scenes`.

## Reproduction receipts (PoC evidence)

After a verified run, wrap the existing certificate in a scoped
`reproduction_receipt` sidecar for AI-found vulnerability PoCs:

```bash
runspecimen reproduce emit --workspace . --campaign-id CAMP --run-id RUN \
  --contract contract.json \
  --title "PoC title" --target-digest sha256:… [--advisory-id CVE-…]
runspecimen reproduce pack --workspace . --campaign-id CAMP --run-id RUN \
  --contract contract.json --out /tmp/repro-pack
runspecimen reproduce verify-pack --pack /tmp/repro-pack
```

This proves a specific PoC ran under approved, bounded, unmodified conditions.
It does **not** prove the vulnerability is real, exploitable in production, or
that the code is safe. Details: [REPRODUCTION_RECEIPTS.md](REPRODUCTION_RECEIPTS.md).

## Human-presence receipts (opt-in)

After a real-terminal `approve`, optionally bind a presence attestation to that
approval without changing `certificate.json`:

```bash
runspecimen human-presence emit --workspace . --campaign-id CAMP --run-id RUN \
  --method tty_challenge
runspecimen human-presence verify --workspace . --campaign-id CAMP --run-id RUN
```

This proves a human-presence attestation was produced and verified under
approved, bounded conditions. It does **not** prove the specific human's
identity, that they understood what they approved, or that no human was
coerced. The Secure Enclave method is a documented interface that fails closed
without a real helper (never fakes hardware). Details:
[HUMAN_PRESENCE.md](HUMAN_PRESENCE.md).

## MCP tool-definition pinning (opt-in)

Pin in-scope MCP tool definitions at approval / capture time, re-check on
invoke, and emit a `mcp_tool_pin_receipt` sidecar:

```bash
# contract: { "mcp_tool_pinning": { "enabled": true } }
# or capture explicitly:
runspecimen mcp-pin capture --workspace . --campaign-id CAMP --run-id RUN \
  --tools-json catalog.json
runspecimen mcp-pin emit --workspace . --campaign-id CAMP --run-id RUN
runspecimen mcp-pin verify --workspace . --campaign-id CAMP --run-id RUN
```

This detects and fails closed on changes to pinned definitions under approved,
bounded conditions, and records tool calls. It does **not** prove the MCP
server is trustworthy, that a pinned-but-malicious tool is safe, or that
out-of-scope tools were not used elsewhere. Details:
[MCP_PINNING.md](MCP_PINNING.md).

## Open attestation and Audit Pack

After a verified run, optionally export an in-toto/DSSE attestation and/or build
an Audit Pack archive:

```bash
runspecimen attest emit --workspace . --campaign-id CAMP --run-id RUN
runspecimen audit-pack build --workspace . --campaign-id CAMP --run-id RUN \
  --out /tmp/rs-audit-pack
```

If the signing key is reachable by the same user/agent, the attestation is
self-description, not independent proof. Audit Pack control mappings are
supporting evidence — never a compliance claim. Details: [ATTEST.md](ATTEST.md)
and [SPEC_AUDIT_PACK.md](SPEC_AUDIT_PACK.md).

## Install

Requirements: Python 3.9+, POSIX (`fcntl` leases), stdlib only.

### From PyPI

```bash
python3 -m pip install runspecimen==0.2.0
runspecimen --version
```

Pin the version. Until `v0.2.0` is published, install from this tree or keep using `pip install --pre runspecimen==0.2.0rc17`.

Project page: [runspecimen 0.2.0 on PyPI](https://pypi.org/project/runspecimen/0.2.0/) (not published until the stable cut is released)

### From Homebrew

```bash
brew tap darashkevich/runspecimen
brew install runspecimen
runspecimen --version
```

Or: `brew install darashkevich/runspecimen/runspecimen`.

Tap: [darashkevich/homebrew-runspecimen](https://github.com/darashkevich/homebrew-runspecimen). On 2026-11-01 the tap still installed the published `v0.2.0-rc.15` sdist, not rc16. Default backend `none` does not confine the process.

**PATH shadowing:** if `~/.local/bin/runspecimen` (old pip / `bootstrap_dev`
shim) sits ahead of Homebrew on `PATH`, you will keep seeing an older version.
Confirm with `which -a runspecimen`, then rename the obsolete shim
(`mv ~/.local/bin/runspecimen ~/.local/bin/runspecimen.bak-shadow`) and
`hash -r`. See [FAQ.md](FAQ.md#why-does-runspecimen---version-show-an-older-build-than-homebrew).

### From GitHub release

After `v0.2.0` is tagged and published (this tree is cut preparation only):

```bash
python3 -m pip install https://github.com/darashkevich/runspecimen/releases/download/v0.2.0/runspecimen-0.2.0-py3-none-any.whl

runspecimen --version
```

Checksums: published with the GitHub Release as `SHA256SUMS` beside the wheel/sdist
(same post-publish pattern as the Homebrew formula digest — do not invent
checksums in this prep tree). Until then, use the last public RC assets under
`v0.2.0-rc.17` / see [RELEASE_IDENTITY.md](RELEASE_IDENTITY.md).

### From source clone

From a clone of https://github.com/darashkevich/runspecimen:

```bash
# Preferred: regular local install (avoids editable-install import edge cases)
sh scripts/bootstrap_dev.sh

# Or manually
python3 -m pip install --upgrade 'setuptools>=77' wheel
python3 -m pip install --no-build-isolation .

# Version check
runspecimen --version
command -v runspecimen
```

`bootstrap_dev.sh` deliberately does **not** use `pip install -e`. Some Python
builds ignore the editable `.pth`, leaving a console script that cannot import
`runspecimen`. After source edits, re-run the install.

Optional: create a fresh demo workspace that does not touch an existing tree:

```bash
runspecimen init-demo --workspace ./runspecimen-demo
```

Host and contract checks before approval:

```bash
runspecimen doctor --workspace .
runspecimen validate --workspace . --contract examples/demo_contract.json
```

## Core lifecycle

Exactly one step at a time. Do not run lifecycle commands concurrently in the
same workspace.

```bash
# 1) Human TTY approval (binds contract + source + resolved executable hashes)
runspecimen approve --workspace . --contract examples/demo_contract.json
# When prompted, type APPROVE exactly

# 2) Optional explicit preflight (run also rechecks under lease)
runspecimen preflight --workspace . --contract examples/demo_contract.json

# 3) Execute one bounded run
runspecimen run --workspace . --contract examples/demo_contract.json

# 4) Assert outcomes and issue certificate (required before a successor)
runspecimen postflight --workspace . --contract examples/demo_contract.json

# 5) Verify receipts against live contract, source, runtime, and outputs
runspecimen verify --workspace . --contract examples/demo_contract.json \
  --campaign-id demo-campaign --run-id run-001

# Read-only diagnosis (does not take the execution lease)
runspecimen status --workspace . --campaign-id demo-campaign --run-id run-001
# Optional: also bind a contract path for identity / argv display
runspecimen status --workspace . --campaign-id demo-campaign --run-id run-001 \
  --contract examples/demo_contract.json
```

Interactive demo that exercises drift refusal and second-launch refusal:

```bash
sh scripts/demo_rc.sh
```

### CLI map

| Command | Role | Takes workspace lease? |
| --- | --- | --- |
| `about` | Product summary + documentation URLs | No |
| `quickstart` | Copy-pasteable first-run command sequence (human text) | No |
| `init-demo` | Create a new unapproved demo directory | N/A (new path) |
| `doctor` | Host/workspace readiness JSON (includes docs URLs) | No (probes only) |
| `validate` | Contract paths + runtime provenance | No |
| `approve` | TTY bind of contract/source/runtime | Yes |
| `preflight` | Refuse unsafe/stale conditions | Yes |
| `run` | Recheck + execute one bounded run | Yes |
| `postflight` | Assert outcomes + write certificate | Yes |
| `verify` | Rehash live evidence; require campaign/run IDs | No |
| `status` | Phase, approval, lease, chain health (JSON) | No |
| `dashboard` | Loopback read-only UI with About + docs links (blocking) | No |

Global flags: `runspecimen --version`. Opt-in human view: `--pretty` and
`--color auto|always|never` (also accepted after the subcommand, e.g.
`runspecimen status --pretty …`). JSON remains the **default** for every
command so tests and agents keep a stable contract. `--pretty` never changes
exit codes, hashes, or approval behavior.

`status` without `--pretty` still prints a single JSON document. `status --pretty`
is a human diagnosis view; it is not live `verify`.

## Contracts

Start from `examples/demo_contract.json`. Minimal surface (version 1):

| Field | Role |
| --- | --- |
| `campaign_id` / `run_id` | Identity; run ID cannot be reused after execution starts |
| `argv` | Argument vector; always executed with `shell=False` |
| `cwd` | Working directory inside the workspace |
| `source.roots` / `excludes` | Deterministic source hashing / provenance |
| `outputs.required` | Must be absent at preflight; present at postflight when required |
| `caps.*` | Wall timeout + bounded stdout/stderr capture |
| `approval.ttl_sec` | Approval expiry bound into the approval document and the latest chained `approval` event. A TTY re-approve while `phase=approved` (or `preflighted`) is a TTL refresh: it appends a new approval event and the latest event governs. Remote confirm cannot refresh. |
| `predecessor` | Gate on a prior run’s postflight / failure, or `null` |
| `postflight.*` | Exit code, output existence/SHA, JSON field equality, source unchanged |
| `isolation` | Optional. `backend`: `none` (default), `sandbox-exec`, `bwrap`, `docker`, `podman`, or `microvm`. `network: true` is refused when backend is `none`. `image` is required for `docker` / `podman` / `microvm` and records a local digest into the event log (no pull); see [ISOLATION_IMAGE.md](ISOLATION_IMAGE.md) |
| `tripwire` | Optional. Exfiltration tripwire: plant canary bait and (when network is allowed) record hosts via a local proxy. Requires `isolation.backend` of `sandbox-exec` or `bwrap`. See [TRIPWIRE.md](TRIPWIRE.md). Honest limit: clean ≠ proved no leak |
| `policy` | Optional. `{id, path, sha256}` of a JSON file inside the workspace. Ceilings apply before approval |

`runspecimen isolation` lists backends on this host. `runspecimen retain` copies
an incident pack outside the workspace and refuses a destination inside it.
The approval receipt records the local OS user as `approver`. That is not an
SSO identity.

`runspecimen digest` prints recorded certificate fields. `runspecimen diff`
compares two receipts in one workspace. Neither checks the event chain,
HMAC or Ed25519 signatures, or live provenance. `verify` checks receipt
integrity, the event chain, and live provenance; it does not check HMAC or
Ed25519 signatures. `verify-signature` does that, and requires its trust
inputs (`--contract` for HMAC; `--public-key` or `--key-id` for Ed25519).
Optional PQ-agile hybrid receipts (`runspecimen hybrid-sign …`) add a
classical and/or PQ signature sidecar under a named algorithm suite; they
provide crypto-agility and optional hybrid PQ signatures under approved,
bounded conditions, do not prove the chosen PQ algorithm is unbreakable, and
fail closed when a required PQ backend is missing. See
[PQ_HYBRID_RECEIPTS.md](PQ_HYBRID_RECEIPTS.md).
`digest --live` only compares output file bytes to `output_digests`. A diff
that finds differences still exits 0.

These commands and fields ship in `0.2.0` (they first shipped in rc15). Published `0.2.0rc12`
rejects `isolation` and `policy` as unknown and does not provide `digest`,
`diff`, or `retain`.

Hard tool maxima (refuse out-of-range contracts):

- Wall timeout: 1 … 86400 seconds
- Capture sizes: 1 … 50 MiB each for stdout/stderr
- Approval TTL: 1 … 7 days

### Hashing caveats (raw bytes)

- **Contract hash** is SHA-256 of the contract file’s **raw bytes**, not a
  canonicalized JSON object. Reformatting, reordering keys, or changing
  whitespace changes the hash even when the parsed command is identical.
- **Source hash** walks `source.roots` (fail-closed on unexcluded symlinks),
  hashes each file’s bytes, then digests a canonical manifest.
- **Runtime** resolves `argv[0]` the same way launch will, hashes that
  executable, and binds `runtime_id`. Native libraries, env vars, and datasets
  are **not** auto-fingerprinted—put material inputs in `source.roots` or assert
  them in postflight.
- Every path used in an output existence, SHA-256, or JSON assertion must be
  absent before launch and is hashed into the receipt after it passes.

Default source excludes always include `.runspecimen`, VCS dirs, `__pycache__`,
`*.pyc`, `.DS_Store`, and `.tools`, plus your contract `excludes`.

## Campaigns, predecessors, postflight, verify, certificates

**Campaign / run.** State lives under:

```text
{workspace}/.runspecimen/runs/{campaign_id}/{run_id}/
```

Files: `approval.json`, `state.json`, `events.jsonl` (+ append lock),
bounded `stdout.capture` / `stderr.capture`, and `certificate.json` after a
successful postflight. Workspace-wide lease:
`{workspace}/.runspecimen/execution.lock`.

**Predecessor.** A non-null `predecessor` must name a prior run and currently
requires both `require_postflight: true` and `refuse_if_failed: true`. Preflight
and run refuse if the predecessor is missing, failed/timed out, not
postflighted, or its receipt fails verification.

**Postflight.** Rechecks approval, contract/source/runtime hashes, exit code,
required outputs, optional `output_sha256` and `json_equals`, and optionally
`source_unchanged`. On success it appends chain events and writes
`certificate.json`. Timeout or orchestration failure cannot become a certified
success. A successor must not start until this completes.

**Verify.** CLI `verify` always rehashes live contract, source, runtime, and
outputs (`require_live_provenance=True`). `--campaign-id` and `--run-id` must
match the contract identity. Success prints JSON including certificate details.

**Certificate.** Locally verifiable receipt: bound hashes, output digests,
event head, runtime, and a `certificate_id` derived from that body. Not an
external signature.

## Doctor, validate, status

Verified acceptance uses the absolute venv launcher
(`$VENV/bin/runspecimen`). `python -m runspecimen` from an untrusted cwd is
not a supported verified path: a `json.py` in that cwd can shadow stdlib.

After approve, `run` launches the job with an explicit environment built from
the bound `runtime.env_allowlist` values plus a documented minimal set
(`HOME`, `PATH`, `LANG` / locale, `TZ`, `TMPDIR`, `USER`, `LOGNAME`, `TERM`,
and Windows `SYSTEMROOT` / `SYSTEMDRIVE` / `WINDIR` / `COMSPEC` / `PATHEXT`).
Parent `PYTHONPATH` and `PYTHONHOME` are not inherited. If an allowlisted
variable's current value differs from the bound value, run refuses.

```bash
runspecimen doctor --workspace .
# { ok, platform, python, workspace, workspace_writable,
#   workspace_lease_held, active_lease, loaded_module_origins }

runspecimen validate --workspace . --contract path/to/contract.json
# { ok, campaign_id, run_id, contract_hash, runtime }

runspecimen status --workspace . --campaign-id … --run-id …
# Full JSON: phase, state, approval, certificate summary, event_chain_ok,
# lease_meta, optional contract info
```

`doctor` exits non-zero when the workspace is missing or not writable.
`status` never takes the execution lease; use it while diagnosing a stuck run.

## Dashboard

```bash
runspecimen dashboard --workspace . --contract path/to/contract.json --open
# Optional: --port N  (0 = OS-chosen; must be 0..65535)
```

- Binds **only** to `127.0.0.1` (loopback).
- **Read-only**: first viewport answers what the run is, what happened, whether
  it is safe to continue, and the next CLI step; shows contract review, a trust
  ladder (recorded history ≠ live verification), and exact lifecycle commands.
  It cannot approve or execute through the app.
- **Blocks** in the foreground (`serve_forever`). Background it (`&`), detach
  it, or use another terminal if you still need the shell for `approve` /
  lifecycle commands. Agents must not wait on it in the main turn.
- Startup prints JSON like `{"ok": true, "url": "http://127.0.0.1:…/", "loopback_only": true}`.

## Plugins (Cursor / Codex / Claude / Grok)

Package root: `plugins/runspecimen`. The plugin is an **adapter**; the CLI on
`PATH` remains the enforcement boundary. Status ledger:
[INTEGRATIONS.md](INTEGRATIONS.md).

Install:

- **Codex:** not submitted and not listed. There is no public Codex plugin
  listing. Install from this repository: symlink or copy `plugins/runspecimen`
  (package root; skill under `skills/runspecimen/`) into the local Codex
  plugins directory this host uses. Confirm `runspecimen` is on `PATH` in
  the environment Codex uses, and that `which runspecimen` is the intended
  install (Homebrew vs a shadowed `~/.local/bin` shim — see Install above).
- **Cursor (local):** symlink `plugins/runspecimen` to
  `~/.cursor/plugins/local/runspecimen`, reload Cursor, confirm skill/rule in
  Customize.
- **Claude Code:** add this repo as a marketplace (`.claude-plugin/marketplace.json`)
  and install `runspecimen`, or symlink `plugins/runspecimen` into a Claude
  plugin/skills directory. Includes commands, PreToolUse approve-gate hook, and
  stdio MCP (`.mcp.json`).
- **Grok Build:** Grok reads Claude Code plugins — symlink to
  `~/.grok/plugins/runspecimen` (see `plugins/runspecimen/grok/README.md`).
  Optional: copy `plugins/runspecimen/grok/AGENTS.md` into the project.

Adapter limits (`scripts/runspecimen_adapter.py` and `scripts/runspecimen_mcp.py`):

- Allowed: `about`, `dashboard`, `doctor`, `validate`, `status`, `preflight`, `run`,
  `postflight`, `verify`
- **Not allowed:** `approve`, remote-confirm settle/refuse, companion `/v1/approve`.
  A human must run `runspecimen approve …` in a real terminal (or Mac-armed
  remote confirm on the paired phone). Claude/Grok also get a PreToolUse deny
  hook (`scripts/block_approve_gate.py`). Local `runspecimen bundle` is a human
  CLI for incident packs; it is not an adapter approve path.

## Showcase refresh (host-bound)

`examples/showcase/` holds a regeneratable postflight receipt with
`outputs/result.json`. Live `verify` binds this machine's interpreter hash, so
lead with a refresh (or treat the committed receipt as host-specific):

```bash
python3 scripts/refresh_showcase.py
runspecimen verify --workspace examples/showcase \
  --contract examples/showcase/contract.json \
  --campaign-id showcase-campaign --run-id run-001
```

`refresh_showcase.py` uses the library test hook `skip_tty_check` — **not** for
production approvals. After cloning onto another host, re-run
`refresh_showcase.py` (or an interactive approve/run path) before expecting
verify to pass. Historical pre-`runtime` certificates from earlier RCs are
not verifiable on current builds.

## Integrating a research script

1. Put the script and material inputs under `source.roots`.
2. Set `argv` to the interpreter/binary plus script path (no shell string).
3. Declare required outputs and postflight assertions (`exit_code`,
   `json_equals`, optional `output_sha256`, `source_unchanged`).
4. Choose a fresh `run_id` for each execution attempt.
5. Chain campaigns with `predecessor` when a later step must only run after a
   certified prior receipt.
6. Keep human TTY `approve` in the terminal; let agents run
   validate → preflight → run → postflight → verify after you approve.

## External tandem (Grok)

When you want a second model to critique pitches, prioritize roadmap items, or
adversarially review docs **without** using Cursor’s in-chat model alone, use
**xAI Grok via Composio** the same way ChatGPT tandem was used.

| Role | Tooling |
| --- | --- |
| Connect | Composio toolkit `grok` + xAI API key from [console.x.ai](https://console.x.ai) |
| Chat | Prefer tools whose slug starts with `GROK_` (e.g. `GROK_CREATE_RESPONSE`) |
| Log | Append only real replies to a review log in your own notes (no Grok log file is committed in this repository) |
| ChatGPT history | [CHATGPT_TANDEM.md](CHATGPT_TANDEM.md) (often quota-blocked) |

**Footgun:** Composio search often confuses **Grok / Groq / OpenAI**. Reject any
“Grok chat” that resolves to `COMPOSIO_SEARCH_GROQ_*` or
`OPENAI_CREATE_CHAT_COMPLETION`.

**Brief shape:** paste [ABOUT.md](ABOUT.md) constraints → attach
[MARKETING_PITCHES.md](MARKETING_PITCHES.md) or [NEXT_CHANGES.md](NEXT_CHANGES.md)
→ ask for ranked picks, cuts, honesty risks → log Q/A → attribute accepted
advice in the artifact (`## Grok evaluation`).

**Hard stop:** Grok (and ChatGPT, Gemini, Cursor agents) must **not** type
`APPROVE`. RunSpecimen approval stays an interactive TTY action; adapters
exclude `approve` and cannot approve through the app.

## Store approval and the Developer ID holder

The Mac App Store app is guarantee (1). An ordinary contract is bound when a person types `APPROVE` in a real terminal. That phrase does not authorize a contract whose policy is local, companion, or dual.

Guarantee (2) is a separate Developer ID holder. It is not in the Store app, it is not installed from this guide, and a software test double is not Touch ID or Face ID. Do not describe the approved 0.1.4 (9) app as the protected holder. A biometric press does not close holder engineering. Apple's current guidance says a root launchd daemon cannot create a Secure Enclave key, so installed admission stays closed. A holder signature over a caller-supplied key is not that proof. A Mac-session signature proves possession of the pinned key and does not by itself prove that protected holder state committed that key. Phone review of an exact run is not physical presence at the Mac.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| `workspace execution lease unavailable` | Another lifecycle command holds `.runspecimen/execution.lock`. `doctor` / `status` show `workspace_lease_held` / `lease_meta`. Wait for the holder to finish, or inspect whether a crashed process left confusion (status can report running with no active lease). |
| Stuck in `running` | Inspect `status`. A human can `abandon` that run on a TTY. Do not reuse the same `run_id`. |
| `approval requires an interactive TTY` | Run `approve` in a real terminal (stdin and stdout must be TTYs). Do not pipe `APPROVE`. |
| Approval expired / hash mismatch | Re-approve after fixing contract or source drift. Contract hash is raw bytes. |
| Runtime / executable mismatch | Interpreter or binary path changed since approval (common after clone or PATH change). Re-approve on this host. |
| Verify fails after clone | Showcase and any receipt with live runtime binding are host-specific. Refresh on the new host; ensure outputs and contract bytes match the certificate. |
| Predecessor refused | Prior run not postflighted, failed/timed out, or receipt invalid. Fix predecessor first. |
| Second `run` refused | Expected: a run ID cannot be reused after execution starts. New contract + new `run_id`. |
| Outputs already exist at preflight | Delete or move asserted output paths before launch (they must start absent). |
| Untrusted payload | Default backend `none` does not confine the process. Opt-in `sandbox-exec`, `bwrap`, `docker`, `podman`, or `microvm` only when declared and installed; read `isolation.residual` and, for image backends, the `isolation_image` event. They are not an OS sandbox. Published `0.2.0rc12` has neither field; `0.2.0` does. |

## Related docs

- [ABOUT.md](ABOUT.md)
- [FAQ.md](FAQ.md)
- [PRODUCT_PLAN.md](PRODUCT_PLAN.md)
- [THREAT_MODEL.md](THREAT_MODEL.md)
- [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md)
- [Integrations](INTEGRATIONS.md) — adapter status ledger + frontier research
- [CHATGPT_TANDEM.md](CHATGPT_TANDEM.md) — ChatGPT tandem history
- [SECURITY.md](../SECURITY.md)
