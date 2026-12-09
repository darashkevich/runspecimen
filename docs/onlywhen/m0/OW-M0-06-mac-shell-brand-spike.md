# OW-M0-06 — Mac shell brand spike plan (OnlyWhen on `apps/macos`)

**Status:** Plan only — **no product code**, **no App Store / TestFlight submit**,
**no signing or publishing** in this ticket  
**Ticket:** OW-M0-06  
**ADR:** [`../adrs/OW-001-mac-app-runtime.md`](../adrs/OW-001-mac-app-runtime.md) —
**Evolve `apps/macos`**; keep the RunSpecimen engine and CLI boundary  
**Engine / Mac candidate:** engine `0.2.0`; Mac marketing **0.2.0 (17)** (PR #122)  
**Visual / IA reference:** [`../handoff/OnlyWhen-Handoff.md`](../handoff/OnlyWhen-Handoff.md),
`../handoff/OnlyWhen.html` (design reference only — not the shipping runtime)

Stable identifiers stay unchanged: package/CLI `runspecimen`, state dir
`.runspecimen`, confirm phrase `APPROVE`. Consumer display strings may say
OnlyWhen; receipts and About engine identity remain RunSpecimen.

---

## 1. Current `apps/macos` map (source-backed)

| Current surface | Path | Role today |
|---|---|---|
| Root / empty | `Views/Screens/BrandEmptyState.swift` | No workspace or CLI: brand hero, CLI/workspace CTAs, honesty strip |
| Main console | `Views/Screens/MainConsoleView.swift` | Top bar (contract/workspace/refresh) + split lifecycle/evidence + action bar |
| Lifecycle | `Views/Screens/StatusLifecycleView.swift` | Phase rail, campaign/run/lease/chain metrics |
| Evidence | `Views/Screens/EvidenceInspectorView.swift` | Read-only certificate / expansion fields; `EmptyEvidenceCard` |
| Actions | `Views/Screens/ActionBar.swift` | validate → approve → preflight → run → postflight → verify (+ dashboard) |
| Approve (PTY) | `Views/Sheets/ApproveSheet.swift` + `Services/PTYApprovalSession.swift` | Real PTY for `runspecimen approve`; human types `APPROVE`; app never injects |
| Settings | `Views/Sheets/SettingsView.swift` (+ app `Settings` scene) | CLI discovery, privacy links, product honesty |
| About | `Views/Sheets/AboutView.swift` | Engine / app identity |
| Workflows | `Views/Screens/WorkflowSheet.swift` | Existing workflow confirmation sheet |
| Theme | `Theme/RSTheme.swift` | Dark “signal” palette today — **not** handoff warm ivory / vermilion yet |

There is **no** navigation rail for Overview / Data access / Private Answers /
Proposals / Activity yet. IA is “empty → console with lifecycle + evidence.”

---

## 2. Target OnlyWhen navigation → current views

Plan a **222 px desktop navigation rail** (handoff) that swaps the center canvas.
Collapse to one column under 900 px; compact nav under 700 px. Keep the existing
lifecycle ActionBar reachable from Proposals / Activity (or a persistent
“Engine” overflow) so Community approve→verify remains one gesture away.

| OnlyWhen surface | Maps from / onto | Spike work (UI only later) | Empty state |
|---|---|---|---|
| **Overview** | Evolve `StatusLifecycleView` + new findings column; reuse evidence one click away | Lead with monthly total / history when a session exists; right column: one proposal summary + access summary. Brand wordmark OnlyWhen in rail/header (OW-001 §2) | First launch: short intro + “Try synthetic statements” vs “Choose files” (handoff). Reuse `BrandEmptyState` structure; retitle to OnlyWhen; keep honesty that plugins/agents cannot approve **through the app** |
| **Data access** | New canvas; seed from TopBar workspace/contract pickers + grant list model (M1 schemas) | Show selected snapshot copies, excluded resources, processing location, expiry, End session | No grants: prompt to select files; explain Analyze-only default |
| **Private Answers** | **New** (no current view) | Local minimization preview; aliases; distinguish preview vs transmission | No session: explain local-only default; no network in default path |
| **Proposals** | New proposal card canvas; bind to contract + **retain** Approve sheet entry | Exact before/after, target file, evidence, expiry, show real `runspecimen approve …` command | No proposal: “Analyze first” / dismissed state; never mark verified because the sheet opened |
| **Activity** | Evolve `EvidenceInspectorView` + lifecycle phases toward authorize → execute → verify | Filter by session/receipts; explicit rejected / expired / revoked / failed / unknown | `EmptyEvidenceCard` → OnlyWhen copy (“No activity yet”) |
| **Settings** | Extend `SettingsView` | Plan / trial clock (7-day Pro hypothesis), pricing disclosure (no checkout in spike), privacy, CLI engine section unchanged in behavior | N/A — always structured Form |

### PTY approve sheet (required retention)

- **Keep** `ApproveSheet` / `PTYApprovalSession` as the only Community
  authorization UX from the Mac shell.
- Proposal “Review” opens instructions + the existing sheet; it does **not**
  add a web approve endpoint or auto-type `APPROVE`.
- Dashboard remains read-only (existing ActionBar dashboard path).
- Wording: use the qualified honesty line
  (“plugins/agents cannot approve through the app”); avoid the unqualified
  form that omits the “through …” qualifier in new strings.

### Theme spike (brand, not engine rename)

| Token | Handoff target | Current `RSTheme` |
|---|---|---|
| Paper | `#F5F1E9` | Dark `#070a0f` |
| Ink | `#202421` | Light ink on dark |
| Accent | vermilion `#B9432B` | green “signal” |
| Status | amber review / green **only** with verified text | amber + signal green |

Spike may introduce an OnlyWhen palette alongside channel builds; do not claim
Store readiness. Prefer system sans + tabular numbers in-app; Manrope only for
marketing artwork if needed.

---

## 3. Implementation outline (ordered, still docs)

1. Navigation shell + empty states for all six destinations (strings + layout
   stubs; synthetic fixture data from `docs/onlywhen/fixtures/` later).
2. Retheme Overview empty → populated review session using handoff arithmetic
   (€12+€18+€9, €35→€40) as **fixture UI**, not live connectors.
3. Wire Proposals → existing Approve sheet; Activity reads status/certificate
   JSON already surfaced by `AppModel`.
4. Settings: trial countdown UI mock (sample dates only); keep CLI / privacy
   sections.
5. Accessibility: VoiceOver labels on rail, focus rings, Dynamic Type, Reduce
   Motion (Approve sheet already respects reduce motion).
6. XcodeGen: add files via `project.yml` only; `macos-xcodegen-sync` must stay
   green (OW-001). **No** hand-edits to `project.pbxproj` object IDs in the
   eventual code PR.

Out of scope for this plan and for M0: Store submit, notarized upload, payment
collection, live banking, Windows shell, renaming `runspecimen` / `.runspecimen`
/ `APPROVE`.

---

## 4. Acceptance mapping

| Acceptance | Plan coverage |
|---|---|
| Maps Overview / Data access / Private Answers / Proposals / Activity / Settings | §2 table |
| States PTY approve sheet retained | §2 “PTY approve sheet” |
| References OW-001 | Header + theme/navigation implications |

---

## 5. Non-goals reminder

Per OW-001: thin shell stays thin — no Swift reimplementation of lease / hash /
certificate logic. `OnlyWhen.html` remains a clickable design reference, not the
shipping runtime.
