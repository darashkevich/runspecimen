# OnlyWhen approval invariants

**Status:** Discovery (docs only)  
**Precedence:** Aligns with `OnlyWhen-Handoff.md`, engine `approve.py`, Mac
`PTYApprovalSession.swift`, ADR-003 / ADR-004, and `docs/THREAT_MODEL.md`.

These invariants are **non-negotiable** for the first OnlyWhen workflow. Product
UX may explain them in plain language; it must not bypass them.

---

## 1. Only a human authorizes a specific run

1. Authorization settles in a **real Terminal / PTY** attached to
   `runspecimen approve --workspace … --contract …`.
2. The human must type the exact phrase **`APPROVE`**. Agents, plugins, scripts,
   and OnlyWhen UI code **never** type or pipe that phrase.
3. Mac Approve sheets use a first-party PTY (`PTYApprovalSession`) or hand off
   to Terminal.app. The sheet **never auto-types** `APPROVE`.
4. Chat text such as “approved” or “LGTM” does **not** settle local TTY approval.
5. Agents must **not** pass `--human-invoked`. That flag is a macOS Touch ID
   *diagnostic* gate (`TouchIDDiagnosticGate.swift`), not a Community CLI
   approve switch.

---

## 2. Dashboard and companion stay non-authoritative for Community approve

| Surface | May | Must not |
|---|---|---|
| `runspecimen dashboard` | Show status, evidence, receipts (loopback, read-only) | Approve, run, preflight, postflight, inject `APPROVE` |
| HTTP dashboard | Serve GET views | Accept mutating methods that change lifecycle authority |
| iOS Observe / companion | Observe status; request attention; optional Mac-armed remote confirm per ADR-004 | Advertise or exercise `can_approve`; remote `run` / `preflight` / `postflight` |
| Proposal / Review card in OnlyWhen | Show exact diff, target, expiry, and the **real Terminal command** | Expose a web `/approve` endpoint or agent-callable approve API |

Remote human confirm (`confirm_channel = "remote_human_confirm"`) is an
**additive, weaker** evidence channel than local TTY `local_tty_approve`. It
requires a Mac-armed challenge and is **not** TTY-equivalent. Do not market it
as equivalent to sitting at the Mac Terminal.

---

## 3. Separate authorization, execution, and Outcome Check

OnlyWhen Activity copy and receipts must keep these phases distinct:

```text
Proposal (agent / broker)
    → Human authorization          (approve / remote-confirm settle)
    → Preflight recheck            (hashes, policy, expiry, lease)
    → Single bounded execution     (run under exclusive lease)
    → Postflight                   (contract assertions)
    → Outcome Check                (verify — independent of “opened the approve sheet”)
```

| Phase | Engine command | User-facing meaning |
|---|---|---|
| Authorization | `approve` | Human bound this exact contract |
| Execution | `preflight` + `run` | Rechecked, then one exclusive attempt |
| Outcome Check | `postflight` + `verify` | Assertions + independent receipt check |

**Critical UX rule (from the handoff):** never mark a pending budget change as
verified merely because someone opened approval instructions. Green “verified”
appears only after a successful Outcome Check with explicit verification text.

Terminal alternatives stay visible: rejected, expired, revoked, conflicted,
failed, outcome unknown. Verification failure does not erase an already executed
side effect; unknown outcomes require reconciliation.

---

## 4. Binding and one-use semantics

An authorization binds (at minimum) contract hash, source revision, runtime /
executor identity, isolation plan, policy, and expiry under the workspace
lease. Changes to payload, target, policy, or executor after approval require
**fresh review**.

**Expiry rule (inclusive):** a clock value equal to `expires_at_unix` is
already expired (`now >= expires_at`). This matches engine
`approval_is_valid` (`ts >= expires`) and applies to proposal cards (budget
open uses the equivalent `expires_at_unix <= now_unix`), approve
binding/authorize, Activity derivation, and authorization references.

- One exclusive `fcntl` lease per workspace (`execution.lock`).
- Replayed approval, concurrent execution, and cross-session reuse must not
  create an extra local commit.
- Planted or edited `approval.json` without a matching chained `approval` event
  cannot launch (`PLANTED_OR_EDITED_APPROVAL`).
- Crash / restart must not silently repeat a committed change.

For OnlyWhen’s first file edit: prefer a **typed patch** on a user-selected
budget file (reviewed executor + immutable patch input), not an arbitrary shell
string.

---

## 5. Agent and automation rules (operators and coding agents)

From `.cursor/rules/runspecimen.mdc` and product policy:

1. Start with `doctor` / `validate` when using the CLI for consequential work.
2. **Never** type or pipe `APPROVE`; the human completes approve in a real terminal.
3. After approval, invoke `preflight` → `run` → `postflight` → `verify`
   sequentially; stop on refusal.
4. Do not bypass the CLI with internal test helpers for real user runs.
5. Explain honestly: RunSpecimen is orchestration / evidence, not an OS sandbox.

---

## 6. Classification for planning

| Invariant | Classification |
|---|---|
| TTY `APPROVE` gate | **Existing** — preserve |
| Dashboard read-only | **Existing** — preserve |
| Separate verify / Outcome Check | **Existing** — surface clearly in OnlyWhen Activity |
| No agent `/approve` API | **Existing** — preserve |
| Show Terminal command on proposal card | **New UX** on existing CLI |
| Typed budget patch executor | **New** adapter; same lifecycle |
| Native non-TTY approve redesign | **Out of scope** for first release (needs separate security design) |
