# RunSpecimen FAQ

Quick answers to common questions about RunSpecimen. For a full overview, see [ABOUT.md](ABOUT.md). For detailed instructions, see [USER_GUIDE.md](USER_GUIDE.md).

## How is this different from ChatGPT / an agent chat?

Chat answers and tool suggestions are not an execution gate. RunSpecimen sits
**beside** the agent: a human TTY approval binds the contract, source tree, and
resolved executable; a workspace lease allows only one mutating lifecycle step
at a time; postflight and verify produce a local receipt. The agent may draft
contracts and run preflight/run/postflight/verify after you approve—it must not
type `APPROVE` for you.

## How is this different from CI?

CI usually runs many jobs, often without interactive human binding of exact
local source + binary hashes, and is oriented to remote pipelines. RunSpecimen
is **local**, **one run at a time** per workspace lease, with mandatory
interactive approval expiry and predecessor gating before the next campaign
step. It does not replace CI; you can still verify receipts in CI if you ship
the workspace evidence with matching host runtime expectations.

## Which build is current?

**Prepared cut (pending publish):** CLI **0.2.0**, plugin **0.2.0** (the `plugin.json` spelling). This cut includes the #114 evidence surfaces (container isolation, Eval Integrity, reproduction receipts, tripwire, human presence, MCP pinning, PQ hybrid, attest/audit-pack), MCP call validation (#89), demo interpreter fixes (#90), evidence-expansion commands (ADR-005) from rc15, and the SIGTERM/SIGHUP cleanup fix in [GHSA-8357-m9wf-gjh9](https://github.com/darashkevich/runspecimen/security/advisories/GHSA-8357-m9wf-gjh9) from rc16. Tag `v0.2.0` is not yet pushed.

**Previous / last public:** **0.2.0rc17** remains the last published cut until stable `0.2.0` ships. **0.2.0rc16** introduced the signal-cleanup fix. **0.2.0rc15** does not include that fix. **0.2.0rc14** does not include the evidence-expansion features.

The Homebrew tap and the product site (`darashkevich/darashkevich.com` `sites/runspecimen/`) still served rc15 on 2026-11-01.

<details>
<summary>Mac App Store details</summary>

The Mac App Store package recorded in Connect on 2026-09-28 as **historical 0.1.4 (9)** `Removed from App Store` (EU trader status missing) freezes engine **0.2.0rc14**. The Store app is guarantee (1) only and does not include the Developer ID holder. This branch's local label is **0.1.6 (16)** and is not an upload.
</details>

## What does GHSA-8357-m9wf-gjh9 change?

Advisory [GHSA-8357-m9wf-gjh9](https://github.com/darashkevich/runspecimen/security/advisories/GHSA-8357-m9wf-gjh9) covers SIGTERM/SIGHUP orphaning of an approved contract. Affected versions are `>=0.2.0rc3,<0.2.0rc16`. Those builds started the contract in its own session and only handled SIGINT, so a closed terminal, `kill`, or a supervisor/CI cancel could leave the contract running and free the workspace lease. Fixed in rc16 and later.

**Upgrade:**

```bash
python3 -m pip install --upgrade runspecimen==0.2.0
runspecimen --version
```

`0.2.0rc16` and later routes SIGTERM, SIGHUP, and SIGINT through process-group cleanup, records an interrupted outcome, and keeps a detached supervisor so `wall_timeout_sec` still bounds the group if the CLI is SIGKILLed, its group dies, or it is SIGSTOPped. The lease stays held until the group is confirmed empty; otherwise the run is recorded as `cleanup_pending`.

**Residual limits** (also stated as `cleanup_scope=process_group` in state):

- A descendant that calls `setsid()` leaves the process group and can outlive cleanup.
- SIGKILL of both the supervisor and the bind watchdog can still orphan remaining work.
- A permanently unwritable state directory either keeps the lease (retry) or, if the group was already stopped, leaves a stale `phase=running` record plus an error that state could not be persisted.

This is not an OS sandbox. Default `isolation.backend` remains `none`.

## Does the Mac App Store app include the protected holder?

No. The Store app and the Developer ID holder are different products with different guarantees.

**Store app (guarantee 1):** You type `APPROVE` in a terminal for an ordinary contract. The approved **historical 0.1.4 (9)** is this app. It does not ship the Developer ID holder.

**Developer ID holder (guarantee 2):** A separate component for enrollment, policy, and leases. It is not installed and not notarized in this release.

<details>
<summary>Technical details about Secure Enclave and phone pairing</summary>

The Secure Enclave integration and phone pairing features are under development:

- Installed Secure Enclave admission stays fail-closed (D1, 2026-10-05)
- The `run_integration_complete` flag is false
- HMAC, software Ed25519 signatures, and CryptoKit P-256 checks are not hardware verifiers (not Touch ID or Face ID)
- The pure wheel does not contain the Darwin verifier
- Phone pairing via RunSpecimenObserve is implemented but not production-ready

See [SECURE_ENCLAVE_ADMISSION.md](SECURE_ENCLAVE_ADMISSION.md) for the complete technical status.
</details>

## How is this different from a sandbox?

A sandbox limits what a process can reach. RunSpecimen records whether an approved, exclusive step happened and whether declared outcomes passed. **RunSpecimen is not an OS sandbox** — use a container when you need real process isolation.

The default isolation backend is `none`: it enforces timeouts, capture limits, and path checks, but does not confine filesystem or network access.

<details>
<summary>Opt-in isolation backends</summary>

RunSpecimen supports opt-in isolation backends:

- **sandbox-exec** (macOS): Confines writes to the workspace and denies network unless the contract sets `isolation.network` to true
- **bwrap** (Linux): Same workspace and network restrictions using bubblewrap
- **docker** / **podman**: Run the approved argv in a locally present image (no registry pull) and record the image digest in the event log
- **microvm**: Hash a local image file, record the digest, and invoke an operator-supplied launcher

If you declare an isolation backend that isn't installed, or an image that is not present locally, the run fails closed. The receipt field `isolation.residual` describes what the profile still allows. Digests live in the scoped `isolation_image` approval/event record — not as a redesigned receipt schema. CPU and memory limits are not part of these backends. See [ISOLATION_IMAGE.md](ISOLATION_IMAGE.md).
</details>

<details>
<summary>Exfiltration tripwire (opt-in)</summary>

Optional contract `tripwire` plants unique fake credentials and, when network
is allowed through isolation, records outbound hosts via a local proxy. The
receipt attests bait planted/read/seen and hosts contacted vs allowed. A clean
tripwire only means bait was not seen on watched channels — it does **not**
prove nothing leaked. On macOS the ledger only sees proxied traffic; tools that
ignore proxy settings are blocked, not logged. The proxy does not decrypt HTTPS.
See [TRIPWIRE.md](TRIPWIRE.md).
</details>

## Why does approval require a terminal?

Approval must happen in a real terminal where a human types `APPROVE`. This prevents scripts or AI agents from automatically approving commands without human oversight.

The `approve` command requires both interactive stdin and stdout (a real TTY) and the exact phrase `APPROVE`. Piping or automating approval is intentionally blocked.

## How do I get human-readable CLI output?

JSON is the default for every command (agents, tests, and scripts depend on it).
Pass `--pretty` for a table-style view of the same result:

```bash
runspecimen --pretty doctor --workspace .
runspecimen status --pretty --workspace . --campaign-id demo-campaign --run-id run-001
```

`--pretty` does not change exit codes, hashes, or the approval gate. Color is
`--color auto|always|never` (`NO_COLOR` disables auto). For a copy-paste first
run: `runspecimen quickstart`.

## What is the eval fast path?

An opt-in exact-match step on `runspecimen eval` that can finish a configured
phrase (`thank you`, `ok`, …) for an explicit `text_completion` task without
calling that task's provider. It does not pass requirement checks, approve a
run, or count a model call unless the skipped task was a model judgment. See
[FASTPATH.md](FASTPATH.md). Disabled unless you add a `fastpath` block or
`fastpath_config`.

## Can agents approve runs?

**Not through the app.** Codex/Cursor plugins and the narrow adapter
(`about`, `dashboard`, `doctor`, `validate`, `status`, `preflight`, `run`, `postflight`,
`verify`) deliberately exclude `approve`. A human must run
`runspecimen approve --workspace … --contract …` in a real terminal.

RunSpecimen stops agents from approving through the app. Inconsistent edits to
local records can be detected, but a program that can rewrite those files can
fabricate consistent evidence. Signing with a key the agent can't access lets
you check afterwards that a receipt is authentic, when a signature is required
and checked; it does not stop a program running as you from adding a fake
approval or running the job.

## What is MCP tool-definition pinning?

Opt-in (`mcp_tool_pinning` / `runspecimen mcp-pin …`) capture of hashes for
in-scope MCP tool definitions and server identity, re-checked at preflight/run
and on each adapter `tools/call`. Mismatches fail closed and are recorded in a
`mcp_tool_pin_receipt` sidecar. It detects definition drift under approved,
bounded conditions and records tool calls. It does **not** prove the MCP server
is trustworthy, that a pinned-but-malicious tool is safe, or that out-of-scope
tools were not used elsewhere. It does not change `certificate.json`. See
[MCP_PINNING.md](MCP_PINNING.md).

## Why does verify fail after I clone the repo?

CLI `verify` rehashes **live** contract bytes, source, outputs, and **runtime**
(resolved interpreter/executable on this machine). Showcase receipts and any
certificate that bound another host’s Python binary will fail until you refresh
on the new host (`python3 scripts/refresh_showcase.py` for the example, or a
full approve → run → postflight path). Also remember: contract hash is raw
file bytes—line endings or whitespace edits change it.

## What is a reproduction receipt?

A scoped sidecar (`runspecimen reproduce …`) that wraps a verified certificate
for an AI-found vulnerability PoC run. It proves that specific PoC ran under
approved, bounded, unmodified conditions. It does **not** prove the
vulnerability is real, exploitable in production, or that the code is safe.
It does not change the certificate schema. See
[REPRODUCTION_RECEIPTS.md](REPRODUCTION_RECEIPTS.md).

## What is a human-presence receipt?

An opt-in sidecar (`runspecimen human-presence …`) captured at approval time
after a real-terminal approve (or remote-human confirm). It proves a
human-presence attestation was produced and verified under approved, bounded
conditions (challenge nonce, method, verifying key material bound to that
approval). It does **not** prove the specific human's identity, that they
understood what they approved, or that no human was coerced. It does not
change the certificate schema and does not make RunSpecimen an OS sandbox.
See [HUMAN_PRESENCE.md](HUMAN_PRESENCE.md).

## Can I run two jobs in parallel?

**Not in the same workspace.** One exclusive `fcntl` lease covers the whole
workspace for `approve` / `preflight` / `run` / `postflight`, regardless of
`campaign_id` or `run_id`. Use separate workspaces (separate lease domains) if
you need concurrency. There is no built-in worker pool or scheduler.

## Is the hash chain a signature?

**No.** Events and certificates are SHA-256 hash-chained and locally
recomputable. Inconsistent edits to local records can be detected. A writer
who controls the evidence can fabricate a consistent record. The chain is
unkeyed: a program running as you
that can edit RunSpecimen's files can still add a fake approval to the record.
Signing with a key the agent can't access lets you check afterwards that a
receipt is authentic, when a signature is required and checked
(`verify-signature` with an out-of-reach key, or an installed holder —
fail-closed under D1/D2); it does not stop a program running as you from
adding a fake approval or running the job.

The default `sign` command provides HMAC-SHA256 authentication (a shared-secret
Message Authentication Code), not digital signatures. Anyone with the key
can both verify and forge authenticated certificates. Optional Ed25519 signing
(`pip install 'runspecimen[ed25519]'`, `--scheme ed25519`) enables offline
public-key verification without sharing the private key; trusted success still
requires an externally trusted public key (not a key embedded only in the
receipt). See [ED25519_RECEIPTS.md](ED25519_RECEIPTS.md). Soft keys on disk are
not absolute non-repudiation, and Ed25519 is not an OS sandbox.

## What is a PQ-agile hybrid signature receipt?

An opt-in sidecar (`runspecimen hybrid-sign …`) that can carry classical
(HMAC or Ed25519) and optional post-quantum (ML-DSA-65) signatures under a
named algorithm suite. It provides crypto-agility and optional hybrid PQ
signatures under approved, bounded conditions. It does **not** prove the
chosen PQ algorithm is unbreakable; security depends on key management and
the algorithms selected. Missing PQ backends fail closed (no silent
downgrade). It does not change the certificate schema and does not make
RunSpecimen an OS sandbox. See [PQ_HYBRID_RECEIPTS.md](PQ_HYBRID_RECEIPTS.md).

## How do I integrate with my research script?

Point `argv` at your interpreter and script (`shell=False`), put code and
material inputs under `source.roots`, declare outputs and postflight
assertions, use a fresh `run_id` per attempt, and chain steps with
`predecessor` when needed. See [USER_GUIDE.md](USER_GUIDE.md#integrating-a-research-script).

## Where is the GitHub repo / what version am I on?

- Repository: https://github.com/darashkevich/runspecimen
- Check installed CLI: `runspecimen --version` (engine package version, e.g.
  `0.2.0`; last public PyPI pin remains `0.2.0rc17` until the stable cut is published)
- Plugin version: `0.2.0` (`.codex-plugin/plugin.json` and the other adapter manifests)

## Why does `runspecimen --version` show an older build than Homebrew?

`~/.local/bin` often precedes `/opt/homebrew/bin` on `PATH`. An old pip or
dev install leaves a `~/.local/bin/runspecimen` shim that **shadows** Homebrew’s
`/opt/homebrew/bin/runspecimen`, so `which runspecimen` and plugins that call
the CLI can keep an obsolete build (for example rc11) while brew has
`0.2.0rc15` (the tap still lagged published `0.2.0rc16` on 2026-11-01; tap update for rc17 pending).

Check:

```bash
which -a runspecimen
runspecimen --version
brew --prefix runspecimen 2>/dev/null; ls -la "$(brew --prefix)/bin/runspecimen" 2>/dev/null
```

Prefer one install path. For the published bottle/sdist pin:

```bash
brew tap darashkevich/runspecimen
brew install darashkevich/runspecimen/runspecimen
```

Then retire the obsolete user shim **by rename/backup** (do not delete other
files under `~/.local`):

```bash
mv ~/.local/bin/runspecimen ~/.local/bin/runspecimen.bak-shadow
hash -r
which runspecimen
runspecimen --version
```

Plugins (Cursor / Codex / Claude / Grok) resolve whatever `runspecimen` is first
on that environment’s `PATH` — fix the CLI install before debugging the adapter.

## Is the dashboard safe to leave open?

It listens on **loopback only** (`127.0.0.1`), has no remote service or
telemetry, and is **read-only** (no approve/run APIs). It still exposes local
run evidence to anything that can reach that port on your machine—treat it like
other localhost debug UIs. It **blocks** the foreground shell; background or
detach it so approval and lifecycle commands stay usable. It does not replace
TTY approval. A certificate shown as issued is recorded history only—the
dashboard never marks live verification green; run `runspecimen verify` in a
terminal.

## How do contract and receipt versions work?

Contracts require `"version": 1`. New certificates set `"schema_version": 2`
and bind that value into `certificate_id`. Receipts may omit `schema_version`
(legacy v1) or set `"schema_version": 1`; those still parse, then fail closed
unless a bound approval event or holder receipt is present. Unknown versions
fail closed. See [SCHEMA_COMPATIBILITY.md](SCHEMA_COMPATIBILITY.md).

## HMAC vs Ed25519 — what do authenticated receipts prove?

- **HMAC** (`keygen` / `sign` default): shared-secret MAC. Anyone with the key can
  forge. Useful for controlled sharing, not independent third-party trust.
- **Ed25519** (optional `pip install 'runspecimen[ed25519]'`, `--scheme ed25519`):
  offline public-key verification without sharing the private key. Trusted
  success requires an external trust anchor (`--public-key` or workspace
  `--key-id`); a public key embedded only in the receipt proves consistency,
  not trust. Soft-key custody ≠ absolute non-repudiation; not scientific proof;
  not a sandbox. See [ED25519_RECEIPTS.md](ED25519_RECEIPTS.md).
