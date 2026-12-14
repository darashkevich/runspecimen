# Quick start — verified receipt in under 10 minutes

This guide produces a **verified receipt** through the full CLI ceremony:
approve → preflight → run → postflight → verify. It works from either a fresh
clone or a pip/Homebrew install on a clean machine.

**Time:** Under 10 minutes including install. The ceremony itself is under
1 minute once the workspace is set up.

## Prerequisites

- Python 3.9+
- A POSIX environment with `fcntl` (macOS, Linux, WSL2)
- A real TTY (not piped input) for the approval step

## Option A: From pip install (recommended for first-time users)

```bash
# 1. Install from PyPI (stdlib-only, no extra dependencies)
python3 -m pip install runspecimen==0.2.0

# 2. Create a fresh demo workspace
runspecimen init-demo --workspace ~/runspecimen-demo
cd ~/runspecimen-demo

# 3. Verify the CLI and workspace
runspecimen doctor --workspace .
runspecimen validate --workspace . --contract contract.json
```

Pin the version. `0.2.0` is the current stable release, so pip needs no `--pre`.

## Option B: From Homebrew

```bash
brew tap darashkevich/runspecimen
brew install runspecimen
runspecimen --version   # 0.2.0

runspecimen init-demo --workspace ~/runspecimen-demo
cd ~/runspecimen-demo
runspecimen doctor --workspace .
runspecimen validate --workspace . --contract contract.json
```

Or as a one-liner: `brew install darashkevich/runspecimen/runspecimen`. The tap
pins the published PyPI `0.2.0` sdist.

## Option C: From git clone (tagged 0.2.0)

```bash
# 1. Clone the published v0.2.0 tag and install
git clone https://github.com/darashkevich/runspecimen
cd runspecimen
git checkout v0.2.0
python3 -m pip install .

# 2. Create a fresh demo workspace (or use the in-tree example)
runspecimen init-demo --workspace ~/runspecimen-demo
cd ~/runspecimen-demo

# 3. Verify the CLI and workspace
runspecimen doctor --workspace .
runspecimen validate --workspace . --contract contract.json
```

Installing from an untagged `main`/dev checkout is a development build, not the
published `0.2.0` release. Prefer Option A/B, or check out `v0.2.0` as above.

## The ceremony: approve → lease → receipt → verify

This is the **real CLI workflow**, not a simulation. Each step runs exactly
as it would in production.

### Step 1: Approve (human TTY required)

```bash
runspecimen approve --workspace . --contract contract.json
```

**You must type `APPROVE` yourself.** Approval binds:
- The contract hash and source-root hashes
- The resolved interpreter
- An expiry timestamp (1 hour by default)

Approval refuses piped input and non-TTY sessions. This is the enforcement
boundary that prevents agents from auto-approving.

### Step 2: Preflight

```bash
runspecimen preflight --workspace . --contract contract.json
```

Preflight rechecks the approval, provenance, and predecessor under the
workspace-wide exclusive lease. It refuses if:
- The approval is stale or missing
- Source files have drifted since approval
- Another run holds the lease

### Step 3: Run

```bash
runspecimen run --workspace . --contract contract.json
```

Execute the approved command (`python3 work/compute.py`) with:
- Bounded wall-clock timeout (30 seconds)
- Bounded stdout/stderr capture (64 KiB each)
- Process-group cleanup on timeout or signals

### Step 4: Postflight

```bash
runspecimen postflight --workspace . --contract contract.json
```

Assert outcomes and issue the certificate:
- Exit code matches the contract (0)
- Required outputs exist and pass assertions
- Source roots are unchanged since approval

### Step 5: Verify

```bash
runspecimen verify --workspace . --contract contract.json \
  --campaign-id demo-campaign --run-id run-001
```

Verify recalculates hashes and compares them to the recorded receipt.
A successful verify means:
- The certificate ID matches the hash-chained events
- Contract, source, and runtime provenance match the approval
- Outputs pass their assertions

## Expected output

```json
{
  "ok": true,
  "certificate_id": "...",
  "event_chain": "ok",
  "event_head": "...",
  "campaign_id": "demo-campaign",
  "run_id": "run-001",
  "confirm_channel": "local_tty_approve",
  "confirm_channel_note": null,
  "evidence_binding": null
}
```

## Full timing

| Step | Typical time |
|------|-------------|
| Install (`pip install` / Homebrew) | 2–5 seconds |
| `init-demo` | <1 second |
| `doctor` + `validate` | <1 second |
| **approve** (interactive) | 5–15 seconds (typing APPROVE) |
| `preflight` + `run` + `postflight` | <2 seconds |
| `verify` | <1 second |
| **Total** | Under 30 seconds after install |

## Automated demo (for reference only)

`scripts/demo_rc.sh` runs the full ceremony in a temp directory. It includes
an adversarial source-drift test that proves preflight blocks modified sources.

```bash
sh scripts/demo_rc.sh
```

This script uses `runspecimen approve` on a real TTY — it is **not** a fake
demo that bypasses approval. It drives the same CLI ceremony documented above.

## What this proves

1. **TTY approval works:** You typed `APPROVE` yourself
2. **Provenance binding works:** Source drift would be blocked
3. **Receipt verification works:** Independent recalculation matches
4. **Run ID reuse is blocked:** Attempting to run again is refused — run ID not reusable
   (same wording as `scripts/demo_rc.sh`). The live refusal is
   `run already in phase='postflighted'; refuse re-entry`. After the
   ceremony the workspace lease is released; the refusal is phase/re-entry,
   not a still-held lease.

## Not covered by this demo

- **Isolation backends:** Default is `none` (not confined). See the contract
  `isolation` field for opt-in `sandbox-exec`, `bwrap`, `docker`, `podman`,
  or `microvm`. Those backends are not an OS sandbox.
- **Signed receipts:** Optional Ed25519/HMAC signing is separate from base
  verification. See [ED25519_RECEIPTS.md](ED25519_RECEIPTS.md).
- **Predecessor chains:** This demo has no predecessor. Multi-run campaigns
  require `predecessor` gates.

## Next steps

- Read the [User guide](USER_GUIDE.md) for the full lifecycle
- Read the [Threat model](THREAT_MODEL.md) for security boundaries
- Run `runspecimen about` for a product summary
- Run `runspecimen dashboard --workspace . --contract contract.json --open`
  to see the read-only local dashboard (cannot approve or execute through the app)
