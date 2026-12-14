# OnlyWhen design handoff (planning context)

OnlyWhen (spelled with a capital O and W) is the planned consumer product built on the RunSpecimen engine.
RunSpecimen stays the engine; its CLI, package, trust and receipt identifiers stay stable.

These files are **planning and design context only**. They authorize no code changes, approvals, merges,
releases, deployments, purchases or outreach. All figures and processing states in them are fictional/synthetic.

**Current entry point** (architecture, ADRs, fixtures, M0/M1 tickets, and the implemented M1 library
quickstart), grounded in engine **0.2.0**: see the parent [`docs/onlywhen/README.md`](../README.md).
OW-M1-01 … OW-M1-08 are Implemented in `src/runspecimen/onlywhen_*.py`; this handoff folder remains
design/UX context, not the library API surface.

## Precedence and staleness

- **`OnlyWhen-Handoff.md` takes precedence** over the older briefs in this folder.
- The research plan and creative brief were written against an earlier pre-release cut.
  **Those version notes are stale: the engine is 0.2.0** (released, tag `v0.2.0`) and the
  Mac app candidate is **0.2.0 (17)** (PR #122). Recheck the current repository before
  relying on any earlier version notes or estimates.
- Use the spelling **OnlyWhen** throughout. Older drafts that wrote “Onlywhen” are superseded.
- Product tagline remains **AI proposes. You decide.** (from `OnlyWhen-Handoff.md`). Do not
  revive alternate creative-route headlines as current product copy.

## Files

| File | What it is |
|---|---|
| [`OnlyWhen-Handoff.md`](OnlyWhen-Handoff.md) | **Current decisions, UX, feature priorities, launch and validation plan. Takes precedence.** |
| [`OnlyWhen.html`](OnlyWhen.html) | Self-contained clickable Mac interface prototype with synthetic data. Design reference only; open in a desktop browser. |
| [`RunSpecimen-Public-Agent-Research-and-Build-Plan.md`](RunSpecimen-Public-Agent-Research-and-Build-Plan.md) | 11 comparable tools, features F01–F15, scope, threat model, acceptance tests and build sequence. Pre-release-as-current version notes inside are stale (engine is 0.2.0; Mac app 0.2.0 (17)). |
| [`agent-permissions-brief.md`](agent-permissions-brief.md) | DevBot's copy of the "RunSpecimen: personal agent permissions and approval" brief. Kept in sync with `RunSpecimen-Public-Agent-Research-and-Build-Plan.md`. |
| [`RunSpecimen-Rebrand-Creative-Brief.md`](RunSpecimen-Rebrand-Creative-Brief.md) | Original creative routes, launch copy, visual asset inventory and marketing plan. Historical; use route A with spelling **OnlyWhen**. |
| [`brand-board-early.png`](brand-board-early.png) | Early brand exploration board (originally `generated_images/exec-8154cc4b-….png`). **Only the left column (OnlyWhen) is relevant.** |

## Confirmed direction (summary; see the handoff for detail)

- OnlyWhen, capital O and W. Tagline: “AI proposes. You decide.”
- Palette: warm ivory `#F5F1E9`, ink `#202421`, vermilion `#B9432B`, white `#FFFFFF`, secondary `#626861`, separators `#DDD8CE`.
- Mark: two unequal upright strokes and a detached decision point (provisional).
- Native Mac first. 7-day free trial confirmed. €12 Personal / €29 Pro per month are proposals only.
- Preserve basic safety, revocation and receipt access after trial expiry.
- Only a human authorizes a specific run in Terminal; no agent or web approval. No live banking or payments.
