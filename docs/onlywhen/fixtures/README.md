# Synthetic acceptance fixtures (OnlyWhen first flow)

Fictional data for planning and future automated tests. **Not** live banking
data. No real account numbers.

Handoff arithmetic (authoritative):

- Monthly totals Jun–Nov: €30, €30, €32, €34, €36, **€39**
- November rows: **€12 + €18 + €9 = €39**
- Subscription budget limit **€35** is €4 below November observed charges
- Proposed limit **€40** leaves €1 headroom
- Planned annual total moves **€1,200 → €1,205** (planning only; no money movement)

Automated by OW-M1-04 (`src/runspecimen/onlywhen_csv.py`,
`tests/test_onlywhen_csv.py`), OW-M1-05
(`src/runspecimen/onlywhen_findings.py`, `tests/test_onlywhen_findings.py`),
OW-M1-06 (`src/runspecimen/onlywhen_budget.py`,
`tests/test_onlywhen_budget.py`), and OW-M1-10
(`src/runspecimen/onlywhen_private_answers.py`,
`tests/test_onlywhen_private_answers.py`).

Files:

| File | Role |
|---|---|
| `statements/november-charges.csv` | November merchant rows (€12, €18, €9) |
| `statements/monthly-totals.csv` | Jun–Nov totals for Overview history |
| `budget/budget-before.json` | Category limit €35 before proposal |
| `budget/budget-after.json` | Expected post-execution / post-rehearsal limit €40 |
| `budget/budget-rehearsal-copy.json` | Copy used for rehearsal (starts at €35) |
| `findings/november-total.v2.json` | OW-M1-05 November €39 finding round-trip fixture (schema v2 / digest IDs) |
| `private-answers/recurring-charges-preview.v1.json` | OW-M1-10 Private Answers minimized preview fixture |
| `schemas/session.v1.json` | OW-M1-01 Session round-trip fixture |
| `schemas/data-grant.v1.json` | OW-M1-01 DataGrant round-trip fixture |
| `schemas/proposal.v1.json` | OW-M1-01 Proposal revision 1 fixture |
| `schemas/authorization-reference.v1.json` | OW-M1-01 auth ref bound to revision 1 |
