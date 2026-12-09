# ADR OW-004 — Installers and distribution channels

**Status:** Accepted by Yahor 2026-12-09  

**Date:** 2026-12-07  
**Deciders:** Yahor (product desire); engineering constraints below  
**Related:** `apps/macos/NOTARIZATION.md`, `packaging/homebrew/`,
`apps/ios/ASC_STATUS.md`, ADR OW-002

## Context

OnlyWhen needs consumer-friendly installers:

| Platform | Desired artifact |
|---|---|
| Mac | Developer ID–signed, notarized **`.dmg`** |
| Windows | Signed **`.exe`** installer (Inno Setup / NSIS / MSIX) |
| iPhone | **TestFlight** (then App Store) |

Current repository reality:

| Channel | What exists today |
|---|---|
| Homebrew CLI | `packaging/homebrew/runspecimen.rb` → PyPI `runspecimen-0.2.0` |
| Mac Developer ID app | `sign_and_notarize.sh` produces **`RunSpecimen-macos.zip`** (not DMG) |
| Mac App Store | Archive / export scripts; historical submission docs; operator-owned |
| Windows | W0 engine locks + non-required `windows-engine` CI (#120); **no** installer scripts yet; approve→verify still open |
| iOS | Observe project; TestFlight blocked on portal/account steps per ASC status |

This ADR plans installer **design**. It authorizes **no** signing, notarization,
provisioning, ASC upload, or publishing actions.

## Decision

### Mac

1. Keep shipping the engine via Homebrew / PyPI for developers.
2. For OnlyWhen consumer Mac: plan a **Developer ID–signed, notarized `.dmg`**
   that installs the OnlyWhen / RunSpecimen `.app` (evolved from `apps/macos`).
3. Implement DMG packaging as new scripts (e.g. `hdiutil` / `create-dmg`) beside
   the existing zip notarization path; staple the app inside the DMG.
4. Retain MAS as a parallel track where Store policy and helper freeze allow;
   do not block Developer ID DMG on MAS acceptance.
5. Signing identities, notary credentials, and staple remain **operator-owned**.

### Windows

1. Installer format preference order once OW-002 W2 passes:
   - **MSIX** if Store / clean update story is required;
   - else **Inno Setup** or **NSIS** signed `.exe` for classic desktop install.
2. Bundle a frozen `runspecimen.exe` + thin UI shell; do not require end users
   to install Python.
3. Block consumer “Windows supported” messaging until Windows CI runs
   approve → verify successfully.
4. Code signing certificate acquisition and release publishing are
   **operator-owned** and out of scope for agent runs.

### iPhone

1. **TestFlight** is the first OnlyWhen phone channel (ADR OW-003).
2. App Store follows after Account Holder / trader / provisioning readiness.
3. No public internet control plane; pairing remains out-of-band.

## Alternatives considered

| Option | Notes |
|---|---|
| Ship Mac zip only forever | Works for engineers; weaker consumer first-run than DMG |
| Unsigned Windows exe | Unacceptable for a trust/approval product |
| Rely only on Homebrew for consumers | CLI-centric; not the OnlyWhen guided session UX |
| Agent-performed notarization in CI without human release ownership | Rejected — release identity stays human/operator |

## Consequences

- M0/M1 tickets may **document** installer acceptance criteria but must not
  perform signing or publishing.
- DMG work is net-new relative to today’s zip pipeline.
- Windows installer tickets depend on OW-002; schedule after Mac vertical slice.

## Recommendation

**Plan notarized `.dmg` (Mac), signed `.exe`/MSIX (Windows after engine port),
and TestFlight (iPhone). Execute no signing or publishing in this discovery PR.**
