# ADR OW-003 — OnlyWhen iPhone companion

**Status:** Accepted by Yahor 2026-12-09  

**Date:** 2026-12-07  
**Deciders:** Yahor (product); aligns with accepted ADR-003 / ADR-004  
**Related:** `docs/ADR-003-ios-companion-observation.md`,
`docs/ADR-004-remote-human-confirm.md`, `apps/ios/`

## Context

OnlyWhen’s handoff includes a phone layout for overview / navigation. The repo
already has **RunSpecimen Observe** (`apps/ios`):

- Bundle `com.darashkevich.runspecimen.observe`
- Observe status, attention request, optional open-dashboard
- Optional Mac-armed remote human confirm (challenge + `APPROVE`) — **not**
  TTY-equivalent Community approve
- Client rejects pairing if `can_approve` / execute capabilities are advertised
- Shipping channel: TestFlight / later; portal steps operator-owned

Building a second iOS app would duplicate pairing, Keychain storage, TLS pin
UX, remote-confirm cards, and release-symbol gates.

## Decision

**Extend the Observe companion into an OnlyWhen-branded companion** rather than
creating a separate greenfield iPhone app for v1.

Implications:

1. Preserve ADR-003 / ADR-004 capability matrix (observe + optional Mac-armed
   confirm only).
2. Apply OnlyWhen visual system and copy on the existing SwiftUI surfaces
   (`PairingView`, `StatusObserveView`, remote-confirm views).
3. Keep enforcement in Python `companion.py` / `remote_confirm.py`.
4. Distribution: **TestFlight first**, then App Store when Account Holder /
   trader / provisioning gates are cleared (see `apps/ios/ASC_STATUS.md`).
5. Bundle ID migration (Observe → OnlyWhen) is optional and **operator-gated**;
   prefer display-name / icon / marketing rename before a new bundle ID unless
   App Store positioning requires a clean break — document any break as a
   separate ADR.

## Alternatives considered

| Option | Why not for v1 |
|---|---|
| New OnlyWhen iOS app with approve/run from phone | Violates approval invariants; expands threat model |
| Phone-only product without Mac | First useful experience needs Mac Terminal authorization and local files |
| Defer phone entirely | Loses Activity-on-the-go and armed confirm; acceptable only if resourcing forces it — not preferred |

## Consequences

- iPhone work tracks branding + OnlyWhen session summaries on observe APIs;
  no new mutate routes.
- TestFlight remains the first consumer distribution channel for phone.
- Mac-armed remote confirm stays clearly labeled as weaker than Terminal approve
  in OnlyWhen Activity copy.

## Recommendation

**Extend `apps/ios` Observe into the OnlyWhen companion; TestFlight → App Store;
never grant phone-side Community `can_approve`.**
