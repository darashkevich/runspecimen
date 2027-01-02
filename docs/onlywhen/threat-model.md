# OnlyWhen threat model (discovery)

**Status:** Discovery (docs only)  
**Base:** Extends `docs/THREAT_MODEL.md` for the consumer financial CSV → budget
file workflow. Does **not** replace the engine threat model.

Honesty rule: OnlyWhen does not claim universal device security, market
exclusivity, or that a gateway alone isolates an unrestricted host agent.

---

## 1. Assets

| Asset | Why it matters |
|---|---|
| User-selected statement snapshots | Personal financial rows; may leave the device if cloud model mode is chosen |
| Budget / planning files | Local planning data; first mutation target |
| Approval / lease / event / key material under `.runspecimen/` | Authority and evidence of a bounded run |
| Signing / connector credentials (future) | Forgery and exfiltration risk if readable by the agent |
| Pairing tokens / TLS fingerprints (companion) | Phone observe authenticity |
| Proposal payloads and contracts | Exact change the human thinks they authorized |

---

## 2. Actors

| Actor | Trust posture |
|---|---|
| Human at the Mac Terminal / PTY | Authorization authority for Community TTY approve |
| OnlyWhen Mac UI (Swift) | Untrusted for authority; trusted only as UX that shells to CLI |
| Managed agent / model | Untrusted; receives grants and reviewed tools only |
| Same-user malware or co-resident process | Can forge consistent local evidence if it can rewrite `.runspecimen/` — **E2 not closed** |
| Remote paired phone | Observe (+ optional Mac-armed confirm); never Community `can_approve` |
| Network / model provider | Egress destination when cloud mode is disclosed |
| Root / kernel / hypervisor | Out of scope |

---

## 3. Protected properties (OnlyWhen first flow)

1. Agent cannot settle Community approval or call approve/run/preflight/postflight
   through the app, dashboard, or companion as plugin APIs.
2. Only explicitly granted, hashed snapshots are readable in Analyze-only mode.
3. A budget edit executes at most once per authorized contract under the lease,
   after preflight recheck.
4. Outcome Check is independent of “opened the Review proposal sheet.”
5. Coverage UI distinguishes: data scope, runtime isolation, tool routing, egress
   policy, approval channel. Missing containment → no protected-session badge;
   fail closed for protected sessions.
6. Cloud disclosure: exact fields / destination shown before transmission;
   redaction is minimization, not anonymity.
7. Stop / End session revokes new access; in-flight effects reported honestly.

---

## 4. Explicit non-goals

- Inventing a general OS sandbox inside the Community engine.
- Claiming App Sandbox on the Mac UI confines Terminal CLI or the approved payload.
- Treating MCP / HTTP “read-only” annotations as proof of no side effects.
- Preventing a same-user process that can rewrite evidence from fabricating a
  consistent record (signatures help detect authenticity afterward when checked).
- Live banking, payments, trades, tax filing, autonomous cancellations.
- Equating remote human confirm with local TTY approve.

---

## 5. Threat scenarios and mitigations

| ID | Scenario | Mitigation direction | Residual |
|---|---|---|---|
| T1 | Agent types `APPROVE` or calls `/approve` | No agent approve API; PTY never auto-types; companion `can_approve: false`. OW-M1-07: proposal binding surfaces the exact `runspecimen approve …` command and fixed human steps only; `prepare_budget_approve_binding` / `run_budget_patch_after_approval` never call approve or type the phrase; tests use documented `tests.helpers.approve` doubles without weakening production TTY gates | UI bugs that inject phrase — test fail-closed |
| T2 | Gateway-only deployment; host agent uses shell/browser/direct API | Refuse protected badge without containment; integration-only mode labeled honestly | User ignores warning |
| T3 | Prompt injection in CSV cells / filenames / tool metadata expands grants | Deterministic policy; unknown ops deny; grants outside agent-writable state | Model social-engineering the human |
| T4 | Path traversal / symlink swap on snapshot or budget target | `O_NOFOLLOW` / nofollow reads; path escape fail-closed; recheck at preflight. OW-M1-08: Outcome Check / derive loads the pinned contract via dirfd `O_NOFOLLOW`; run `state.json` already uses `read_json_nofollow`; live budget re-checks use dirfd + byte_limit | TOCTOU races — revalidate under lease. Accepted residual: certificate presence still uses engine `load_certificate` (path API) before `verify_run_receipt`; event log + `verify_run_receipt` remain authoritative |
| T5 | Stale approval reuse after budget or contract edit | Bind hashes; invalidate on revision; exclusive lease | Operator force-copies state trees |
| T6 | Double execution / crash retry commits twice | Lease + recovery / abandon semantics; typed idempotent local patch | External systems without idempotency (out of first scope) |
| T7 | Cloud model exfiltration inside allowlisted domain | Disclose fields; local-only mode disables cloud; minimize Private Answers payload (OW-M1-10: minimized **items** and cloud disclosure are allowlisted aliases/amounts only; preview JSON may carry Finding only as a local `finding_id` reference — evidence/merchants/dates stay process-local; Finding×cloud refused; `disclosed_fields` must match emitted item fields; preview ≠ transmitted; cloud mode / cloud-destination preview fails closed without destination + field disclosure; `destination.label` account-scanned; account-id patterns refused in minimized JSON) | Content inside allowed request; minimization ≠ anonymity; money amounts with 8–12 integer digits (PAN refuse ≥13) |
| T8 | Same-user forges `approval.json` + event chain | Detect inconsistent planted approvals; optional Ed25519 with key unavailable to agent. OW-M1-07: `run_budget_patch_after_approval` refuses planted `approval.json` without a matching chained approval event (`PLANTED_OR_EDITED_APPROVAL`) before preflight/run | Full rewrite of evidence still possible (E2) |
| T9 | Companion LAN MITM | Default loopback; LAN requires TLS + fingerprint pin; no public control plane | Weak operator pairing hygiene |
| T10 | Marking pending change “verified” from UI alone | Separate Activity states; green only after live Outcome Check. OW-M1-06: `open_proposal_card` → `card_opened` with `verified=False`. OW-M1-07 binding / post-approval run explicitly set `marks_activity_verified=False`. OW-M1-08: authorize / execute / verify states are distinct; public `OutcomeCheckSuccess` mint is **closed** (bare construction refused — live token via per-process closure registry); `ActivityView(state=verified)` requires a seal minted only by `verify_and_seal_budget_activity` after chained `promote_started`/`promote_completed` + engine `verify_run_receipt` (exact bound trailing promote rule) + immediate pre-mint dirfd live re-check. Seal meta (also closure-registered) binds proposal_id / verify receipt / contract_version / promote_completed hash / contract_hash / campaign_id / run_id / live flag — importing former marker names or constructing an empty seal type is not enough; constructor / `dataclasses.replace` / deserialize cannot forge; `activity_state_is_verified` re-validates the seal. `outcome_unknown` always sets `needs_reconciliation=True`. | Copy/marketing mistakes — review gates; same-process residual: inspecting the mint function’s `__closure__` (or otherwise mutating process memory) can plant a registry entry; in-process `object.__setattr__`/`__new__` flips are E2-class (same-user memory rewrite) — seal re-check reduces but does not close that residual |
| T11 | Spreadsheet formula injection in exports | Treat CSV as data; neutralize formula-leading cells on export | User opens hostile file outside app |
| T12 | Mixed-currency false totals | Decimal/minor-unit math; refuse silent FX aggregation | Bad fixtures — acceptance tests |
| T13 | Finding claim fields smuggle merchant free text or banned savings phrases into title/summary/step labels | OW-M1-05 free-text redesign: rendered prose is **template-only** (typed amounts/counts/dates/fixed labels). Merchant aliases stay on evidence rows only. Digest `finding_id` binds typed content. Closed kind/certainty/label policy. Shared `_validate_finding` on construct/serialize/deserialize/bind. OW-M1-06 proposal cards **carry validated+bound `Finding` objects** via factories only (`finding_from_dict` then `finding_from_dict_bound`); direct `ProposalCard` construction with findings is refused; display prose is always derived — never stored or accepted raw. Reconstruction requires an explicit `findings` key, evidence digests + `assert_evidence_bound`. | Digits-for-letters obfuscation is a documented non-goal. UI must display evidence `merchant_alias` as quoted source data, not as a finding claim. |
| T14 | Rehearsal write mutates the real budget before-file, is redirected outside the workspace by a parent symlink swap, or is treated as authorized execution | OW-M1-06: `rehearse_budget_patch` is `allow` in the first-pack **operation table** (policy does **not** bind `resource.kind` / path for authority — open M1-02 P3). Writer pins fixture rehearsal/before/after relpaths, requires rehearsal financially match before-file, pre-checks output `byte_limit`, applies only the handoff patch amounts, atomically writes the rehearsal path via a **held nofollow parent dir fd**, rechecks before-file bytes, and labels the result `non_authoritative_rehearsal`. OW-M1-07: `prepare_budget_approve_binding` is **non-destructive** to live `budget.json` (copy-only input capture; digest/financial checks before any capture write; never move/unlink live). Engine `run` writes pinned `onlywhen/applied/budget-applied.json`; contract **postflight** runs before promote; every promote path re-checks `approval_is_valid` (TTL/chain) and pins settled `confirm_channel` to prepare-recorded `local_tty_approve` only (`remote_human_confirm` refused even when the engine would accept it). Live replace is a leased dirfd promote that reads applied once (`O_NOFOLLOW` + fstat), validates financial after-state + bound proposal/contract/before digests, then **consumes before mutate**: appends chained `promote_started` (fsync'd) before rename, then rename + fsyncs, then `promote_completed`. The event log is the trust anchor (same model as approvals); receipt files are derived only and never authorize. If `promote_started` exists without `promote_completed` and live equals the bound after-state, recovery appends `promote_completed` only; if live is still before (or anything else), refuse and require fresh human approval — never re-apply. At most once per authorization. `promote_authorized_budget_patch` resumes after `completed`/`postflighted` without a new approval document but still requires a non-expired chained local-TTY approval. Policy remains `propose_only` for agent-side proposal formation. Real mutation stays `propose_only` until TTY `APPROVE` (OW-M1-07). OW-M1-08: Activity `executed` / `verified` bind to those promote events; live Outcome Check refuses to seal verified without both promote events + matching live after-state; promote-started-without-completed surfaces `outcome_unknown` + reconciliation (never treats promote as verified). | Same-user rewrite of the hash-chained event log / both files (E2 residual); policy kind/path binding still open (M1-02 P3) |
| T15 | In-process tampering: `object.__setattr__` mutates nested enum/op fields after construction; `serialize_finding` / `to_dict` re-run finding invariants but do not re-validate every nested closed enum if bypassed mid-graph | Construction + serialize re-check finding-level invariants via the shared validation path; treat full in-process object graph rewrite as outside the Finding boundary (same class as E2 evidence rewrite) | Requires already-compromised in-process attacker with object-graph write access — not a prose/CSV injection path |
| T16 | Direct `Finding(...)` / nested dataclass construction could parse fields before string length bounds | Citation / mapping paths check emptiness and `_MAX_STRING_CHARS` before date/currency parse; deserialize runs `_assert_finding_mapping_bounds` first; evidence-row text has structural control-character limits only | Exotic in-process construction that skips `__post_init__` entirely (same residual class as T15) |
| T17 | In-process `dataclasses.replace` / memory tampering forges a `ProposalCard` after build (swap findings, patch, or digests) | Direct `ProposalCard(..., findings=non_empty)` is refused. Factories (`build_proposal_card` / `proposal_card_from_dict`) validate via `finding_from_dict` then bind via `finding_from_dict_bound` / `assert_evidence_bound` against sealed workspace evidence, derive template prose, and bind citations to sealed `evidence_hashes` (nofollow byte sha256). `open_proposal_card` requires workspace + sealed proposal when findings are present, re-binds evidence, and refuses expired cards. | Requires same-process in-memory tampering (accepted residual; not a remote/UI attacker). Cheap open-path re-bind without workspace cannot re-hash operator CSV bytes. |

---

## 6. Isolation vs gateway (summary)

An MCP or personal-service **gateway** can queue writes and inject credentials for
traffic that flows through it. An **unrestricted host agent** can bypass that
gateway. OnlyWhen’s protected mode therefore requires a managed runtime with
filesystem / network / credential boundaries, or it must refuse the badge.

See [`agentgate-docker-comparison.md`](agentgate-docker-comparison.md).

---

## 7. Mapping to engine threat model

| Engine statement | OnlyWhen implication |
|---|---|
| Not an OS sandbox by default (`isolation.backend = none`) | Coverage UI must say so; first protected demo needs a real backend |
| D1/D2 fail-closed; E2 not closed | Pilot messaging: receipts + optional signatures; isolate agent from trust state |
| Dashboard read-only; remote confirm ≠ TTY | Preserve in OnlyWhen Activity and Settings copy |
| Opt-in docker/podman/microvm/bwrap/sandbox-exec | Candidate containment backends for managed agent — verify mounts/egress |

---

## 8. Release blockers (security)

From the research brief, retained for OnlyWhen pilot gates:

1. Unauthorized access to host credentials, approval state, or unrelated files.
2. Unintended mutation of source records or budget file outside the authorized patch.
3. Approval replay or concurrent double commit.
4. Protected-session badge shown without demonstrated containment.
5. Agent-settled approval or web approve endpoint.

Track these as blockers, not as averaged success rates.
