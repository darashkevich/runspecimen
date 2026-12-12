# OW-M1-10 — Privacy defaults for Private Answers (local preview)

**Status:** Implemented (local minimization preview + cloud disclosure gate)  
**Module:** `src/runspecimen/onlywhen_private_answers.py`  
**Depends on:** OW-M1-05 (`onlywhen_findings` prose validators + T13 display order)  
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

| Disclosable (allowlist) | Kept local (default inventory) |
|---|---|
| `disclosure_alias`, `period_kind`, `amount`, `currency` | `source_files`, `account_identifiers`, `merchant_names`, `exact_dates`, `raw_rows`, `unrelated_purchases` |

November recurring preview maps the three handoff charge rows to
**Merchant A / B / C** with amounts €12 / €18 / €9. Raw merchant names and
exact dates never appear in the minimized JSON.

## Finding prose / T13 renderer

Previews **never** accept rendered `finding_prose_lines` on input (fail
closed if that key is present). An optional attached finding is carried as a
serialized Finding payload under `finding` and rebuilt only via
`onlywhen_findings.finding_from_dict` (allowlist, skeleton, joint / T13
windows — the full findings gate surface). Display lines are always derived
afterward with `finding_prose_display_lines` in canonical order:

`finding_id` → `title` → `summary` → `labels` → `expression` → step labels

(`FINDING_PROSE_DISPLAY_ORDER` in `onlywhen_findings.py`). Private Answers
does not invent a parallel prose gate and does not deserialize display order.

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
model_destination.label, items) is walked; `amount` uses the magnitude rule
above at construction and on payload walk. Attached Findings are local-only —
never cloud disclosure / cloud destination (evidence carries raw merchants and
paths).

## Cloud disclosure (no send path)

`build_cloud_disclosure` / `assert_cloud_mode_disclosed` require
`ModelDestination(kind="cloud", label=…)` and a non-empty allowlisted
`disclosed_fields` list. The resulting object records consent metadata and
keeps **`transmitted=false`** — OW-M1-10 does not implement network send.

## API

- `MinimizedDisclosureItem` / `PrivateAnswerPreview` / `CloudDisclosure`
- `build_local_preview` / `build_november_recurring_preview`
- `november_preview_from_workspace` (nofollow CSV load)
- `minimize_charge_rows` / `disclosure_alias_for_index`
- `assert_preview_not_transmitted` / `assert_no_account_identifiers`
- `assert_cloud_mode_disclosed` / `build_cloud_disclosure`
- `render_finding_for_private_answers` / `PrivateAnswerPreview.finding_prose_display_lines`
- `preview_to_json` / `preview_from_dict` (exact allowlist keys; `finding_prose_lines` refused)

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
