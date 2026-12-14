# OnlyWhen
**AI proposes. You decide.**

Mac product design handoff · 7 December 2026 · For Grok Bot and Grok Build

Library / ticket status for agents: OW-M1-01 … OW-M1-08 are Implemented under
`src/runspecimen/onlywhen_*.py`. Start from [`docs/onlywhen/README.md`](../README.md).
This handoff remains the Mac UX and product-decision brief; it is not the
library API guide. Spelling is **OnlyWhen** (not “Onlywhen”).

## Decisions and open questions

Use **OnlyWhen** with a capital O and W for the consumer app. Use the warm ivory, ink and vermilion direction from the original concept. The **7-day free trial** is decided. The original document’s spelling and alternative brand routes are superseded. Keep RunSpecimen as the engine and preserve existing CLI, package, identifiers, signatures, state paths, receipts and developer links during this design phase.

The clickable OnlyWhen.html is a local demonstration of the proposed Mac experience. All figures and processing states are fictional. This handoff is for design and planning. It gives no authority to change a repository, approve a run, merge, release, deploy, change billing or contact others. Check the current app, engine and repository before estimating, since the earlier research captured an older release candidate.

| Decision still to make | Prototype assumption |
|---|---|
| Trial entitlements and start | Full Pro for 168 hours from first successful analysis. Show the exact end time, including time zone. Sample dates run 5–12 December. |
| Paid plans | Test €12/month Personal and €29/month Pro. Both are hypotheses. No payment collection or automatic renewal is modeled. |
| Expiry | Preserve blocks, revocation, control over data and access to existing receipts. End premium jobs safely. Avoid any silent increase in authority. |
| Platform and integration | Mac first. One tested, constrained runtime. Other platforms and named agent support remain unconfirmed. |
| Identity | The concept mark is provisional. Domain, handles, trademark screening and final vector production remain open. |

## First useful experience

Open OnlyWhen.html in a desktop browser. Start with Overview, select a bar, inspect a merchant, open Private Answers, then choose Review proposal. Preview the change, view the Terminal steps and inspect the separate example receipt. Use New session to try Analyze only, deselect one sample file, then end access. Reset demo restores the original case. The phone layout uses a scrollable navigation strip.

The demo starts with a populated review session so a first-time reviewer can explore immediately. In the real app, a new user should see a short introduction and a choice between trying synthetic statements and choosing their own files. Keep sample use outside the trial clock if the first-success model is adopted. Before analysis, explain the selected copies, processing location and limits. Default to Analyze only. A user must separately select a specific editable target for a real proposal.

| Surface | What the user needs to know | Behavior |
|---|---|---|
| Overview | What did the agent find? | Lead with the monthly total and selectable history. Show evidence for each merchant. Keep one proposed change and access summary in the right column. |
| Data access | Which files, which agent and which model destination? | Show read-only copies, excluded resources, processing location, expiry and End session. Revoke new access immediately. Report any in-flight effects separately. |
| Private Answers | What could leave the Mac? | Calculate locally. Preview the exact minimized summary, names replaced by aliases. Keep account details and raw rows local. Distinguish preview from transmission. Recheck repeated queries for cumulative disclosure. |
| Proposals | What would change, why and where? | Display the exact current and proposed value, target file, scope, expiry and evidence. Rehearse on a copy. Explain dismissal and the real authorization channel. |
| Activity | Did the change happen? | Separate authorization, execution and verification. Filter by session or receipts. Show conflicts, rejected, expired, revoked, failed and unknown outcomes explicitly. |
| Settings and trial | What is included and when does it end? | Give the user the plan, time left, expiration and verified pricing before purchase. No checkout in this prototype. |

**Demo arithmetic.** June through November totals are €30, €30, €32, €34, €36 and €39. November consists of €12, €18 and €9. A €35 subscription budget is €4 below observed charges. The proposed €40 limit leaves €1 and increases the planned total from €1,200 to €1,205. This is a planning change with no money movement. The separate travel receipt illustrates a prior completed action. Never mark the pending budget change as verified merely because someone opens approval instructions.

## Visual system

| Element | Specification |
|---|---|
| Paper and surfaces | #F5F1E9 warm paper, #FFFFFF cards, #DDD8CE light separators. Use opaque surfaces behind amounts and permissions. |
| Text and controls | #202421 ink for copy and primary actions, #626861 secondary text, #B9432B vermilion for the mark, focus, selection and active month. |
| Status | Amber for review, muted neutral for analysis, green with explicit verification text only for a verified outcome. Pair states with text and an icon. |
| Mark and typography | Two unequal upright strokes and one detached decision point. Wordmark OnlyWhen. Explore Manrope for brand artwork. Use native system sans and tabular numbers in the app. |
| Layout | 222 px desktop navigation rail, 70 px toolbar, 22 px column gap, 24 px panel padding, 19 px panel corners, 10 px button corners. Collapse to one column at 900 px. Compact navigation below 700 px. |

Keep evidence one interaction away. Use plain verbs, visible keyboard focus and legible amounts. For native implementation support VoiceOver, keyboard navigation, text scaling, increased contrast and reduced motion. Test at narrow widths and with larger text. The prototype’s HTML provides layout and interaction guidance for a native implementation.

## Implementation sequence and boundaries

1. **Verify current capabilities.** Map the existing Mac UI, CLI, approvals, postflight and receipts. Record what can be reused. Establish that the managed agent cannot reach host credentials, approval state, unrestricted network or unrelated files. A gateway only covers routed calls. Show unsupported coverage honestly and fail closed for protected sessions.
2. **Deliver read-only value.** Use selected immutable snapshots and decimal arithmetic. Handle currency, locale, refunds and duplicates. Link every finding to actual rows. Implement bounded local queries for Private Answers. Disclose any cloud destination and exact allowed fields before sharing. Masking cannot guarantee anonymity.
3. **Rehearse one edit.** Use a reviewed typed patch for a chosen budget file. Bind target, source revision, payload, executor identity, policy and expiry to a one-use contract. Recheck all before execution. Changed inputs require fresh review. The existing dashboard stays read-only. The human authorizes locally in Terminal. Do not expose approval to agents, add a web approval endpoint or automate confirmation.
4. **Check the result.** Preserve one exclusive run, preflight, execution, postflight and verification. Compare the requested field and all unaffected fields independently. Prevent retries from duplicating a committed effect. Mark an unknown outcome for reconciliation. Receipts are evidence for the covered operation. Protect trust state separately from the agent.
5. **Test recurring value.** Offer Update Watch to compare new tool access and rerun boundary tests after changes. Decision Packs can present related edits as one comprehensible, exact file diff. Removing a line requires a fresh review. Advisor Rooms are a later exploration with separate identities, time-limited scopes and visible sharing history.

Keep payments, trades, real cancellations, unrestricted shell and universal device-security claims out of the first workflow. Keep basic safety controls usable across tiers. Test willingness to pay for private analysis, rehearsals, independent outcome checks and ongoing update monitoring.

## Launch and validation

Use the headline “AI proposes. You decide.” Show the sample statements, the disclosure preview, the €35 to €40 proposal, the actual human authorization path and a separate outcome check. Until those functions ship, label any marketing walkthrough as a concept. The first materials are a preview page, supported-scope page, a captioned 30-second demo, three social crops, onboarding and a migration FAQ. Keep the consumer explanation separate from CLI instructions until the user needs them.

AgentGate already documents queued writes, Peta desktop reviews and Mirantis masking. Treat the combined workflow as a differentiation hypothesis. Avoid exclusivity claims. See https://agentgate.org/docs, https://docs.peta.io/ and https://docs.mirantis.com/mirantis-agent-platform/latest/security/privacy/ for reference.

For a pilot with 5–10 Mac users, observe whether people can identify file scope, explain cloud disclosure, locate supporting evidence, decline a change and distinguish authorization from verification. Track first useful analysis, rehearsal use, week-one return and trial conversion without capturing private content. Block release for unauthorized access or unintended effects.

**Review status.** Script checks covered the five views, example totals, read scope, dismissal, trial, revocation and example receipt. Browser rendering, accessibility and actual enforcement remain unverified. No live agent, billing or financial integration is present.

**Related files in the same folder**

- OnlyWhen.html contains the clickable design.
- RunSpecimen-Public-Agent-Research-and-Build-Plan.md contains the original competitor analysis, F01–F15 and engineering acceptance tests.
- RunSpecimen-Rebrand-Creative-Brief.md contains the original creative routes, full launch copy, visual asset inventory and marketing plan. Apply route A with the updated capitalization and trial decision above.
- generated_images/exec-8154cc4b-a84b-42fe-b9d7-f3c68792f334.png contains the early comparison board. The left column is the visual reference.
