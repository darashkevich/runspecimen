# OW-M1-10 — Privacy defaults for Private Answers (local preview)

**Status:** Implemented (local minimization preview + cloud disclosure gate)  
**Module:** `src/runspecimen/onlywhen_private_answers.py`  
**Depends on:** OW-M1-05 (`onlywhen_findings` template bind + digest finding ids)  
**Fixtures:** `docs/onlywhen/fixtures/private-answers/recurring-charges-preview.v1.json`

## Purpose

Local **Private Answers** minimization preview: field allowlist, stable merchant
aliases (Merchant A/B/C), **preview ≠ transmitted**, and cloud-mode disclosure
that **fails closed** without an explicit destination + disclosed fields.

No model calls. No network in the default local path. Never writes user
sources. Does not weaken TTY `APPROVE`, the read-only dashboard, or
protected-mode coverage refusals. Agents never type `APPROVE` or pass
`--human-invoked`.

Redaction is **minimization, not anonymity** (threat-model T7 / protected
property 6).

## Acceptance (handoff / ticket)

| Check | Expected |
|---|---|
| Preview ≠ transmitted mark | `transmission_state=preview` implies `transmitted=false`; construction refuses the opposite |
| Account identifiers absent from minimized fixture | No IBAN / long digit / card-group values or account-key fields in minimized payload |
| Cloud mode disclosure | Missing destination or empty/`None` field list fails closed; success still keeps `transmitted=false` |

## Minimization surface

| Disclosable (allowlist) | Kept local (closed inventory) |
|---|---|
| `disclosure_alias`, `period_kind`, `amount`, `currency` | `source_files`, `account_identifiers`, `merchant_names`, `exact_dates`, `raw_rows`, `unrelated_purchases` |

`disclosed_fields` must **exactly equal** the set of fields items emit (the
four allowlisted keys) at construction and on parse — under-declaring
(e.g. `["amount"]` while items emit all four) fails closed. `kept_local`
must declare **exactly** the closed inventory above (no custom entries, no
under-claim).

November recurring preview maps the three handoff charge rows to
**Merchant A / B / C** with amounts €12 / €18 / €9. Raw merchant names and
exact dates never appear in the minimized item JSON or in the preview's
Finding wire reference.

## Finding prose / T13 renderer

Previews **never** accept rendered `finding_prose_lines` on input (fail
closed if that key is present). An optional attached Finding stays
**process-local**: preview JSON under `finding` carries only a local
`{"finding_id": …}` reference — never evidence, merchants, dates, or
calculation step labels with raw merchant names (template labels such as
`Evidence row 1 on 2026-11-03` only). Full Finding
payloads on the preview wire are refused. Attached Findings must already
satisfy OW-M1-05 template-only claim fields (`render_finding_summary` /
title / expression / step-label renderers); Private Answers does not invent
free-text finding prose. The in-memory Finding is re-checked via
`serialize_finding` (template-only claims, digest ID, arithmetic) and must
be bound to process-local `source_rows` through OW-M1-05
`assert_evidence_bound` (via `_assert_attached_finding_evidence_bound`).
A Finding body without `source_rows` is refused on every public path
(direct construction, factory, serialize). Wire reload may keep only an
opaque digest `finding_id` with no Finding body and no display prose.
Display lines are always derived afterward with
`finding_prose_display_lines` in canonical order:

`finding_id` → `title` → `summary` → `labels` → `expression` → step labels

(`FINDING_PROSE_DISPLAY_ORDER` in `onlywhen_private_answers.py`). Display
surfaces must not echo evidence merchant aliases; merchants stay on evidence
rows only. Wire `finding_id` values use the OW-M1-05 digest shape only
(`finding-` + 64 lowercase hex). Attached findings must use an allowed
`kind` and, when `period_label` is `YYYY-MM`, every evidence citation date
must fall in that month (typed dates, never finding-id parsing). A
`monthly_total` finding must cite every in-period recurring source row
(completeness by type and evidence dates; unrelated purchases stay local).
Observation and uncertain-match findings may cite a subset. Whenever a
Finding body is attached, disclosed `items` must be exactly
`minimize_charge_rows` of the in-period rows from that same `source_rows`
(shared filters; order and amounts included). Superset, subset, reordered,
or amount-mismatched `items` are refused so a truncated `source_rows` cannot
pair with a full-period disclosure. Consistent subset worlds built through
`build_local_preview(subset)` remain valid. All preview construction /
reload / serialize / `replace` paths share `_validate_preview`, which runs
items↔source_rows consistency, binding, and period/completeness whenever a
Finding body is present.
Private Answers does not deserialize display order from the preview
document. Finding × cloud destination / cloud disclosure stays refused.

## Typed minimization (structural)

Minimized item fields are closed/typed in `__post_init__` and on deserialize:

| Field | Rule |
|---|---|
| `disclosure_alias` | `^Merchant [A-Z]{1,2}$` (raw merchant / email / path refused) |
| `period_kind` | Closed enum (`Monthly` in the first pack) |
| `amount` | Finite `Decimal` (no float). No general amount cap. PAN-sized integer magnitudes (≥13 digits, e.g. stuffed card numbers) are refused by magnitude rules — not by scanning the serialized amount as an 8+ digit text run (so `10000000.00` stays valid money). |
| `currency` | ISO 4217 via `onlywhen_findings` currency validator |

Payload keys must **exactly** equal the allowlist at each nesting level
(no soft/NFKC key matching). Homoglyph / ZWSP key variants fail closed.
Account-id scanning remains defence in depth: NFKC, then treat **every
non-alphanumeric** character as a digit-group separator (Unicode P*/S*/Z*/Cf
and NFKC products such as `.` from U+2024 / U+FF0E), then refuse 8+ digit
runs. The full preview envelope (query, period_label, preview_id, kept_local,
model_destination.label, items, and the local finding_id ref) is walked;
`amount` uses the magnitude rule above at construction and on payload walk.
Money amounts with 8–12 integer digits remain an accepted residual tradeoff
(legitimate large money; PAN refuse starts at ≥13 integer digits).

**T7 residual (cloud envelope strings):** local-only previews may carry
free-text `query` / `period_label` / destination labels subject to the
account-id walk above. Cloud-intent previews
(`model_destination.kind=cloud`) further constrain those fields to closed
forms — allowlisted query text (default recurring question), `YYYY-MM`
period labels (ASCII digits only), opaque / allowlisted `preview_id`
values (`pa-…` generated shape; free-text merchant names and paths
refused), and allowlisted `model_destination.label` values — so caller
merchant / email / path text cannot reach serialized preview or
cloud-disclosure JSON. Cloud disclosure destinations must match the
preview's bound `model_destination`. Refusal messages for typed fields
(alias, period_kind, currency, disclosed / kept_local entries, etc.)
never interpolate the rejected value, and wrapped findings errors are
raised outside `except` so `__cause__` / `__context__` stay empty.

Attached Findings are process-local (wire: `finding_id` only; the id
round-trips, the Finding body does not) — never cloud disclosure / cloud
destination (evidence carries raw merchants and paths). OW-M1-10 does not
persist Private Answers previews to disk; any future persistence must use
existing atomic / `O_NOFOLLOW` write helpers (`runspecimen.atomic`,
snapshot-style dirfd writes) — never ad-hoc open/write paths.

## Cloud disclosure (no send path)

`build_cloud_disclosure` / `assert_cloud_mode_disclosed` require
`ModelDestination(kind="cloud", label=…)` (kind validated in
`ModelDestination.__post_init__`; direct construction refuses e.g.
`webhook`) and a non-empty allowlisted `disclosed_fields` list.
`destination.label` must be an allowlisted closed form (same cloud envelope
rule as query / period_label; merchant- or email-shaped free text is
refused), and is still account-scanned in depth. A Private Answers preview
whose `model_destination.kind` is `cloud` must satisfy the same disclosure
gate at construction (or is refused). The resulting cloud-disclosure object
records consent metadata and keeps **`transmitted=false`** — OW-M1-10 does
not implement network send. Typed disclosure amounts reuse the findings
non-negative money gate (negative / signed-zero / sub-cent refused).

## API

- `MinimizedDisclosureItem` / `PrivateAnswerPreview` / `CloudDisclosure`
- `build_local_preview` / `build_november_recurring_preview`
- `november_preview_from_workspace` (nofollow CSV load)
- `minimize_charge_rows` / `disclosure_alias_for_index`
- `assert_preview_not_transmitted` / `assert_no_account_identifiers`
- `assert_cloud_mode_disclosed` / `build_cloud_disclosure`
- `render_finding_for_private_answers` / `PrivateAnswerPreview.finding_prose_display_lines`
- `preview_to_json` / `preview_from_dict` (exact allowlist keys; `finding_prose_lines` refused; `finding` is local `finding_id` ref only)

## Tests

`tests/test_onlywhen_private_answers.py` (no model calls / no network),
including alias minimization, preview≠transmitted, account-id refusal,
cloud disclosure fail-closed, finding T13 render order, workspace nofollow
load, and coverage-refusal regression.

## Non-goals (this ticket)

- Actual cloud / model network transmission
- Cumulative disclosure accounting across repeated queries (handoff note;
  later)
- Budget proposal / rehearsal (OW-M1-06)
- Binding proposals into live `approve` (OW-M1-07)
- Guaranteeing anonymity after minimization (explicit non-claim)
- Weakening coverage, Docker-proof refusals, TTY `APPROVE`, or the read-only
  dashboard
