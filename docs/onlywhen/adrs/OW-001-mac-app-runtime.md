# ADR OW-001 — OnlyWhen Mac app runtime

**Status:** Accepted by Yahor 2026-12-09  

**Date:** 2026-12-07  
**Deciders:** Yahor (product); engineering to confirm during M0  
**Related:** `apps/macos/docs/ADR-001-architecture.md`, `ADR-002-embedded-helper.md`,
`handoff/OnlyWhen-Handoff.md`

## Context

OnlyWhen needs a native Mac-first consumer UI. The repository already ships a
SwiftUI control surface (`apps/macos`) that:

- Invokes the RunSpecimen CLI (PATH / bookmark / bundled PyInstaller onedir helper)
- Uses a real PTY for `approve` and never auto-types `APPROVE`
- Targets Mac App Store and Developer ID channels
- Keeps enforcement in the Python engine

A greenfield OnlyWhen `.app` target would duplicate packaging, sandbox,
helper freeze, PTY approval, and review surface already paid for.

## Decision

**Evolve `apps/macos` into the OnlyWhen Mac product shell** (branding, navigation,
Overview / Data access / Private Answers / Proposals / Activity / Settings per
the handoff), while **keeping the RunSpecimen engine** (`runspecimen` CLI,
`.runspecimen` state, contracts, receipts, identifiers) unchanged as the
authority boundary.

Current Mac candidate identity from PR #122: marketing **0.2.0**, build **(17)**
(aligned with engine `0.2.0`). Keep `project.yml` as the XcodeGen source of
truth; CI job `macos-xcodegen-sync` (PR #121) fails when committed
`project.pbxproj` drifts from XcodeGen 2.46.0 output
(`apps/macos/Scripts/check_xcodeproj_sync.sh`).

Concrete implications:

1. Thin shell stays thin: no Swift reimplementation of lease / hash / certificate logic.
2. Consumer copy and visual system follow OnlyWhen (warm ivory / ink / vermilion);
   engine About / CLI names stay `runspecimen` / `RunSpecimen` for developer and
   receipt identity.
3. Bundled helper remains the MAS path; Developer ID may use bundled or external
   CLI per existing channel policy.
4. Proposal cards show the real Terminal approve command; no web approve endpoint.
5. Optional later rename of display strings / bundle marketing name is a packaging
   decision; do **not** rename package `runspecimen`, state dir `.runspecimen`,
   or receipt schema ids in this phase.
6. Do not hand-edit `project.pbxproj` object IDs; regenerate via XcodeGen and let
   `macos-xcodegen-sync` enforce parity.

## Alternatives considered

| Option | Why not for first ship |
|---|---|
| New `apps/onlywhen` Xcode target from scratch | Duplicates helper freeze, sandbox bookmarks, PTY, CI smoke; delays value |
| Electron / WKWebView of `OnlyWhen.html` | Conflicts with native Mac expectations and Store guideline risk; prototype stays design reference only |
| Reimplement engine in Swift | Diverges from trusted CLI; breaks identifier stability |
| Auto-approve from UI | Violates approval invariants |

## Consequences

- M0/M1 tickets work inside `apps/macos` + engine schemas, not a parallel app tree.
- Brand migration (icons, wordmark, empty states) is UI work on the existing shell.
- `OnlyWhen.html` remains a clickable design reference, not the shipping runtime.
- Engine upgrades continue to flow through the existing helper freeze / CLI discovery path.

## Recommendation

**Evolve `apps/macos`; keep the RunSpecimen engine.**
