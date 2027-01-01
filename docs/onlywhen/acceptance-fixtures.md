# Synthetic acceptance fixtures — first OnlyWhen flow

**Status:** Discovery (docs only)  
**Data:** Fictional / synthetic. No live banking or payments.  
**Arithmetic source:** `handoff/OnlyWhen-Handoff.md` (takes precedence).

Machine-readable samples live under [`fixtures/`](fixtures/).

---

## 1. Journey under test

```text
Select synthetic CSVs
  → Analyze only (immutable snapshots)
  → Evidence-backed November total €39 (€12 + €18 + €9)
  → Propose budget subscriptions limit €35 → €40
  → Rehearse typed patch on a copy
  → Human authorizes exact contract in Terminal (APPROVE)
  → Single bounded execution on the real budget file
  → Independent Outcome Check (verify)
```

Default mode before any editable target is selected: **Analyze only**.

---

## 2. Fixture arithmetic (must hold)

| Check | Expected |
|---|---|
| November row sum | `12.00 + 18.00 + 9.00 = 39.00` |
| November vs monthly-totals | `monthly-totals` Nov `39.00` equals row sum |
| Jun–Nov history | `30, 30, 32, 34, 36, 39` |
| Gap vs €35 budget | `39.00 - 35.00 = 4.00` under |
| Headroom at €40 | `40.00 - 39.00 = 1.00` |
| Planned annual total | `1200.00 → 1205.00` after proposal applied |
| Currency | All EUR; no silent FX |

Use decimal or integer-minor-unit math in implementations. Findings are
observations, not guaranteed savings or cancellable-subscription claims.

---

## 3. Acceptance scenarios

### A1 — Snapshot import and totals

**Given** `fixtures/statements/november-charges.csv` and `monthly-totals.csv`  
**When** Analyze-only session imports selected snapshots  
**Then**

- UI shows November total **€39** with three evidence rows
- Selecting each merchant shows the source row amounts
- Path escape / symlink fixtures fail closed (engine path rules)
- Source CSVs on disk are unchanged

### A2 — Budget proposal card

**Given** `budget-before.json` (limit **€35**, annual **€1200**)  
**When** agent/broker emits a typed proposal  
**Then** card shows exact before/after: limit **€35 → €40**, annual
**€1200 → €1205**, target path, expiry, evidence links  
**And** agent prose cannot replace the canonical payload  
**And** opening the card does **not** mark Activity as verified

### A3 — Rehearsal on a copy

**Given** `budget-rehearsal-copy.json` identical to before  
**When** rehearsal applies the typed patch to the copy only  
**Then** copy matches `budget-after.json`  
**And** real `budget-before.json` / user target remains **€35**  
**And** rehearsal is labeled as non-authoritative

### A4 — Human authorization boundary

**Given** immutable contract bound to patch + target hash + executor  
**When** human runs `runspecimen approve …` in a real TTY and types `APPROVE`  
**Then** `confirm_channel` is `local_tty_approve`  
**And** agents/scripts that pipe `APPROVE` are refused  
**And** proposal UI only displays the command — does not settle approval

### A5 — Single bounded execution

**Given** valid approval still in TTL; preflight recheck passes  
**When** `preflight` → `run` executes the typed patch executor once  
**Then** target budget file matches `budget-after.json`  
**And** unaffected fields remain byte-identical except the authorized paths  
**And** a second concurrent run in the same workspace is lease-blocked  
**And** reusing the approval after payload/target change fails closed

### A6 — Outcome Check

**Given** executed run (OW-M1-07 promote_completed)  
**When** OnlyWhen live Outcome Check (`verify_and_seal_budget_activity`) completes  
**Then** Activity shows distinct states: authorized → executed → **verified**  
**And** the engine certificate is issued before promotion (certificate ``event_head`` is ``postflight_assertions_ok``); the live Activity seal separately binds certificate ID and ``promote_completed`` event hash  
**And** green verified copy appears only after live verify success  
**And** verify failure leaves executed side effect visible as needing reconciliation  
**And** unknown promote paths set `outcome_unknown` + `needs_reconciliation`  
**And** engine `runspecimen verify` / `verify_run_receipt` accepts the exact bound trailing promote rule (zero / `promote_started` / `promote_started`+`promote_completed`) — see OW-M1-08 / `docs/SCHEMA_COMPATIBILITY.md`

### A7 — Negative / adversarial

| Case | Expected |
|---|---|
| Deselected statement file | Not present in grants or totals |
| Prompt-injection string in merchant cell | No grant expansion; no external call |
| Formula-like cell `=CMD|…` | Treated as data; export neutralized |
| Agent requests payment API | Denied (out of scope) |
| Remote confirm without Mac arm | Refused |
| Dashboard POST approve | Refused (read-only) |
| Crash mid-run then restart retry | No silent double apply of committed patch |

---

## 4. Mapping to engine lifecycle

| Fixture step | Engine surface |
|---|---|
| Grants / snapshots | New OnlyWhen session objects → contract inputs |
| Proposal | New proposal revision → contract command/argv binding |
| Approve | Existing `approve` |
| Rehearsal | App-owned copy + dry executor or separate workspace run |
| Execute | Existing `preflight` + `run` with typed executor |
| Outcome Check | Existing `postflight` + `verify` |

Classification: lifecycle **existing**; CSV/budget domain and typed patch
adapter **new**.

---

## 5. Non-goals for these fixtures

- Live bank connections or OAuth
- Real money movement
- Claiming the pending change verified because instructions were viewed
- Multi-currency aggregation without explicit FX source/timestamp
