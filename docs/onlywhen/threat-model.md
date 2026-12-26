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
| T1 | Agent types `APPROVE` or calls `/approve` | No agent approve API; PTY never auto-types; companion `can_approve: false` | UI bugs that inject phrase — test fail-closed |
| T2 | Gateway-only deployment; host agent uses shell/browser/direct API | Refuse protected badge without containment; integration-only mode labeled honestly | User ignores warning |
| T3 | Prompt injection in CSV cells / filenames / tool metadata expands grants | Deterministic policy; unknown ops deny; grants outside agent-writable state | Model social-engineering the human |
| T4 | Path traversal / symlink swap on snapshot or budget target | `O_NOFOLLOW` / nofollow reads; path escape fail-closed; recheck at preflight | TOCTOU races — revalidate under lease |
| T5 | Stale approval reuse after budget or contract edit | Bind hashes; invalidate on revision; exclusive lease | Operator force-copies state trees |
| T6 | Double execution / crash retry commits twice | Lease + recovery / abandon semantics; typed idempotent local patch | External systems without idempotency (out of first scope) |
| T7 | Cloud model exfiltration inside allowlisted domain | Disclose fields; local-only mode disables cloud; minimize Private Answers payload (OW-M1-10: minimized **items** and cloud disclosure are allowlisted aliases/amounts only; preview JSON may carry Finding only as a local `finding_id` reference — evidence/merchants/dates stay process-local; Finding×cloud refused; `disclosed_fields` must match emitted item fields; preview ≠ transmitted; cloud mode / cloud-destination preview fails closed without destination + field disclosure; `destination.label` account-scanned; account-id patterns refused in minimized JSON) | Content inside allowed request; minimization ≠ anonymity; money amounts with 8–12 integer digits (PAN refuse ≥13) |
| T8 | Same-user forges `approval.json` + event chain | Detect inconsistent planted approvals; optional Ed25519 with key unavailable to agent | Full rewrite of evidence still possible (E2) |
| T9 | Companion LAN MITM | Default loopback; LAN requires TLS + fingerprint pin; no public control plane | Weak operator pairing hygiene |
| T10 | Marking pending change “verified” from UI alone | Separate Activity states; green only after `verify` | Copy/marketing mistakes — review gates |
| T11 | Spreadsheet formula injection in exports | Treat CSV as data; neutralize formula-leading cells on export | User opens hostile file outside app |
| T12 | Mixed-currency false totals | Decimal/minor-unit math; refuse silent FX aggregation | Bad fixtures — acceptance tests |
| T13 | Finding serializer / UI reassembles banned claim phrases (“verified savings” / “guaranteed saving”) by splitting them across fields | OW-M1-05 prose allowlist + claim skeleton; joint checks on each string, full payload-walk concat, **canonical prose-order** concat (`finding_id` → `title` → `summary` → `labels` → `expression` → step labels) with contiguous sliding windows, and ordered pairs **in both concat directions** (construct / serialize / deserialize). Count/length bounds run before joint/skeleton scans. Renderers must use that display order. | Reassembly across **3+ non-adjacent, out-of-render-order** fields (accepted residual). Digits-for-letters obfuscation is a documented non-goal. |
| T14 | In-process tampering: `object.__setattr__` mutates nested enum/op fields after construction; `serialize_finding` / `to_dict` re-run finding invariants but do not re-validate every nested closed enum if bypassed mid-graph | Construction + serialize re-check finding-level invariants; treat full in-process object graph rewrite as outside the Finding boundary (same class as E2 evidence rewrite) | Requires already-compromised in-process attacker with object-graph write access — not a prose/CSV injection path |
| T15 | Direct `Finding(...)` / nested dataclass construction could parse fields before string length bounds | Citation / mapping paths check emptiness and `_MAX_STRING_CHARS` before date/currency parse; deserialize runs `_assert_finding_mapping_bounds` first | Exotic in-process construction that skips `__post_init__` entirely (same residual class as T14) |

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
