# Pre-Fi adverse credit — design

**Date:** 2026-08-06
**Status:** approved, ready for an implementation plan
**Supersedes nothing.** Extends the household view shipped 2026-07-31 and
restyled 2026-08-05 (`1bed871a`).

## 1. What this builds, and why it is narrower than the Figma design

Three Figma prints received 2026-08-05 (`goodloan additional - Page 1{,.1,.2}`)
add a per-account payment-history panel to the household view. Two temporary
probes (`4c55f983` → `7f1164a2`, both removed in `af6c525e`) established that the
Pre-Fi `ViabilityReportPDF` carries a `LATE PAYS` section, but only on borrowers
with adverse history.

On 2026-08-06 two real reports were obtained from `dashboard.pre-fi.com` — both
already-run prequalifications, so no new inquiry was originated:

| specimen | user | FICO | prequalification |
|---|---|---|---|
| Robert Boshears | 158880 | 500 | 4431832 |
| Giovanna Uribe | 218840 | 600 | 4432223 |

They are the two members of **household 21**, the first delinquent two-sided
household. Every grammar below was verified against both.

### Design elements that are NOT buildable

| Figma element | Verdict |
|---|---|
| Month-by-month colour grid | ❌ The report lists only the months that went bad. Every green `C · Current` cell would be our inference presented as bureau-reported history. |
| `MONTHS REPORTED` | ❌ Not stated anywhere in the report. |
| `ON-TIME (C)` count | ❌ Same inference as the grid, totalled into a number. "25 months paid on time" would be an assertion the report never makes. |
| `HISTORY START` | ❌ Not present. Also explicitly out of scope — account age is not wanted. |
| `LATEST RATING 9 — charge-off` | ❌ The report prints **day buckets** (`30`, `60`, `120`), not MOP rating codes 1–9. |
| `9←5←5←4←3←2←C` trajectory | ⚠️ Buildable in substance, but reads `120←120←30`. The 1–9 vocabulary does not exist in this data. |

**Rule this encodes: never print an inferred credit fact on a page a rep quotes
from.** The grid and the on-time count are the same violation at different
resolutions.

### What IS built

Vendor-stated facts only, from four sections of the report:

1. **`LATE PAYS`** — per-account delinquency, attachable to open tradelines.
2. **`COLLECTIONS / CHARGE OFFS`** — itemised, with balances.
3. **`CREDIT FACTORS`** — the vendor's own pre-computed adverse flags.
4. **`ALERTS SUMMARY`** — report-level counts.

Sections 2–4 are an expansion beyond the Figma design, added because for Robert
they are the *entire* adverse picture: all three of his late-pay rows are on
**closed** accounts, so a feature that only decorates open tradelines would show
a FICO 500 borrower with $6,921 in unpaid collections as having nothing.

## 2. The report's actual structure

### 2.1 `LATE PAYS`

Three columns — `LATE PAYS | ACCOUNT | STATUS` — flattened by PDF text
extraction into one line per row.

```
Lates +2yr: 1/30, 1/60      DSRM NATIONAL BANK/    Closed - 2/1/24
120 - 05/25, 120 - 04/25,…  AMERICAN EXPRESS       Closed - 7/21/26
30 - 05/26                  BARCLAYS BANK DELA…    Open
```

- **STATUS** anchors the right end: `Open`, or `Closed - M/D/YY`.
- **LATE PAYS** anchors the left end, in one of exactly two shapes:
  - *aggregate, undated* — `Lates +2yr: N/SEV[, N/SEV]*`, where **N is a count
    of late payments and SEV is the severity in days**, all older than two
    years. `Lates +2yr: 2/30` = two 30-day lates on that one account.
  - *dated events* — `SEV - MM/YY[, SEV - MM/YY]*` optionally ending `,...`
- **ACCOUNT** is whatever remains between them.

**Severity is days late** (`30`, `60`, `120`), not a rating code.

**The `,...` is literal.** The report elides the tail of a long event list, so a
per-account late count is a floor, never a total. See §5 for how this constrains
what may be displayed.

**Account names are truncated to 18 characters plus `...`** when long
(`BARCLAYS BANK DELA...`), and carry no account mask. Tradeline lender strings in
the same report are truncated at 20 (`BARCLAYS BANK DELAWA`).

### 2.2 `COLLECTIONS / CHARGE OFFS`

Column header `COLLECTIONS / CHARGE OFFS REMARKS AGE STATUS BALANCE`, then rows:

```
Security Credit Serv   Collection account.     2025  OPEN    $1,472
PENTAGON - BANKCARD    Charged off account.    2021  CLOSED  $0
```

Absent entirely on a borrower with no collections (Giovanna). **Absence means
zero items, not a parse failure.**

### 2.3 `CREDIT FACTORS`

Bullet list, bullet glyph `U+00B7` (middle dot). Vendor-computed:
`7 Rev Lates in 12-24 mo`, `4 Chrgd Off Rev Accts`, `$6921 Unpaid Collection(s)`.

### 2.4 `ALERTS SUMMARY`

`Public Records`, `Collections (Open/Closed)`, `Inquiries (Last 6 Mos)`,
`Late Pay (Last 2/2+ Years)`. Robert: `0`, `2 / 6`, `1`, `8 / 2`.

This is the **only trustworthy late-pay count**, because the per-account lists
are elided.

## 3. Architecture

### 3.1 Parse

New module **`sales_app/utils/prefi/adverse.py`**. `report.py` stays focused on
tradelines; adverse data is a distinct concern with a distinct failure mode.

Single entry point:

```python
parse_adverse(text) -> {
    "late_pays": [...],
    "collections": [...],
    "credit_factors": [...],
    "summary": {...},
}
```

**Every failure is soft.** A missing section, an unrecognised line, or an
undecodable blob yields fewer items — never an exception. Nothing in this module
may fail a pull that would otherwise have succeeded. This is the same contract
`report.py` already states, and it matters more here: the sections are optional
by design.

Block termination ends on the next all-caps heading of two or more words. The
first probe's block over-ran by 13 lines into `$#,###` content because its
terminator was looser than this.

### 3.2 Where it runs

`views.py:6352-6355` already extracts the report text once and passes it to
`to_soft_pull_rows`. Adverse parsing hooks in at that call site, reusing the same
extracted text. No second `_pdf_text` call.

### 3.3 Persist at pull, not at Save

Tradelines are held in the browser and written only when the rep clicks Save.
Adverse items do **not** follow that pattern:

- They are **bureau facts, not rep estimates.** There is nothing to review or
  correct, so a review gate buys nothing.
- Save receives only the JSON rows the browser holds, not the report text.
  Routing delinquency and collections through the browser would let the client
  tamper with credit-report facts before storage.
- It makes the client and the partner **symmetric** — one write path, instead of
  Save for one spouse and autosave for the other.

**Accepted consequence:** a person can show `2 Accounts With Adverse Payment
History` while the household view still reports no soft-pull data, because their
tradelines were never Saved. Copy must not read as a bug — see §5.

The write sits inside the same can't-break-the-response guard
`_persist_partner_rows` uses. The inquiry is already billed and the consent row
already written; losing the response on top of that is the worst outcome
available.

## 4. Data model

Two new managed tables, both scoped by `user_id` **and** `user_fin_id` — the same
scoping `SoftPullEntry` uses, and the reason the 3,271 clients with more than one
`financial_status` row do not read each other's data.

### 4.1 `soft_pull_adverse_items`

| column | type | notes |
|---|---|---|
| `id` | BigAuto | |
| `user_id` | Integer | FK to `users.user_id` |
| `user_fin_id` | Integer, null | FK to `financial_status.financial_status_id` |
| `prequalification_id` | BigInteger, null | which pull produced it; audit trail |
| `kind` | CharField(20) | `late_pay` · `collection` · `credit_factor` |
| `lender` | CharField(100), null | as printed, may carry the `...` truncation |
| `matched_client_token` | CharField(64), null | set **only** when attached to an open tradeline |
| `account_status` | CharField(10), null | `Open` / `Closed` |
| `account_closed_date` | Date, null | from `Closed - M/D/YY` |
| `detail` | TextField, null | verbatim left column, e.g. `120 - 05/25, 120 - 04/25,...` |
| `worst_severity_days` | Integer, null | 30 / 60 / 120 — the highest SEV in the row, whichever shape |
| `latest_event_month` | Date, null | first of month; **always null for the aggregate shape**, which carries no dates |
| `event_count` | Integer, null | dated shape: events actually listed. Aggregate shape: the sum of the N values. |
| `events_truncated` | Boolean | the literal `,...` was present |
| `remark` | CharField(60), null | collections vocabulary |
| `opened_year` | Integer, null | collections `AGE` column |
| `balance_amount` | Decimal(15,2), null | collections balance |
| `created_at` | DateTime | |

Indexes on `user_id`, `(user_id, user_fin_id)`, `matched_client_token`.

`credit_factor` rows use `detail` only; every other field is null.

### 4.2 `soft_pull_credit_summary`

One row per `(user_id, user_fin_id)`, replaced on re-pull.

| column | type |
|---|---|
| `user_id`, `user_fin_id` | Integer |
| `prequalification_id` | BigInteger, null |
| `late_pay_2yr`, `late_pay_2yr_plus` | Integer, null |
| `collections_open`, `collections_closed` | Integer, null |
| `public_records`, `inquiries_6mo` | Integer, null |
| `created_at`, `updated_at` | DateTime |

### 4.3 Re-pull idempotency

Delete-then-insert for `(user_id, user_fin_id)`, inside the transaction. Nothing
here is rep-editable, so there is no preserve-the-rep's-choice rule to get wrong
— deliberately unlike `flag_for_including`, which is where the one-click soft
pull shipped a HIGH bug that nine per-commit reviews missed.

**When `user_fin_id` cannot be resolved** — the person has no `financial_status`
row — no adverse items are written. The condition is logged and the pull still
returns 200 with its tradelines. This matches what `_persist_partner_rows`
already does via `PartnerFinancialStatusMissing`: a retry alone will not help,
so failing loudly into the response buys nothing.

### 4.4 Migration

`AuthRouter.allow_migrate` returns False for `sales_app` on `default`, so
`manage.py migrate` is a no-op against prod. Both tables must be **applied by
hand to prod before the code deploys**, after an RDS snapshot, using
`sqlmigrate` with the router cleared to generate the DDL. Never hand-write it.

## 5. Attach rule

For each `late_pay` row, against the tradelines parsed from the same report:

1. **A `Closed` row never attaches.** Non-negotiable — see below.
2. Exact lender match; failing that, prefix match on the `...`-truncated stem.
3. **Exactly one** candidate attaches. Two or more → `matched_client_token` stays
   null and the item appears only in the person-level list.

**Why rule 1 exists.** Robert has two late-pay rows reading `AMERICAN EXPRESS`,
both on **closed** accounts — and he also holds an **open** `AMERICAN EXPRESS`
tradeline. Matching on lender name alone would paint a current, open card with a
closed account's 120-day delinquency. Verified on the real specimen.

**Why rule 3 exists.** No aliases, no fuzzy matching, no guessing between two
accounts at one lender. This is the same call already made for the household
merge rule: *matches should be exact, punctual and perfect.*

Measured on the specimens: Giovanna 5 of 5 `Open` rows attached (3 exact, 2 by
truncated prefix); Robert 0 of 3, all closed — correct.

## 6. UI — household view only

The soft-pull page is out of scope for this change.

- **Member card:** two separate red counts, **not one combined figure** —

  ```
  3 Accounts With Late Payments  ·  8 Collections / Charge-Offs
  ```

  Each report row is one account, so N is a straight row count per kind. They
  are kept apart deliberately: a late payment on a live account and a
  charged-off account written off years ago are different facts for a rep, and
  the Figma's single `N Accounts With Adverse Payment History` line would have
  merged them. Robert reads `3 · 8`, not `11`.

  No de-duplication across the two kinds. On the specimens no lender appears in
  both, and collapsing a lender that did appear in both would hide one of the
  two facts. Repeated lenders within one kind stay separate — Robert's three
  `PENTAGON - BANKCARD` charge-offs are three accounts.

  Beneath it, the summary line: late pays 2yr / 2yr+, collections open / closed.
- **Row panel** — expandable, rendered only on rows with an attached `late_pay`:
  worst severity, latest late month, trajectory (`120←120←30`), account status.
  No month grid, no on-time count, no months reported, no history start.

  For the **aggregate shape**, which carries no dates, the panel shows the
  counts and worst severity with the qualifier the report itself gives —
  *"2 × 30-day, over 2 years ago"* — and renders **no** latest month and **no**
  trajectory. Inventing an ordering for undated events is the same error as the
  month grid.
- **Collections & Charge-Offs block**, per person: every item that attached to
  nothing, with lender, remark, year, status and balance. Then the credit-factor
  list.
- Where `events_truncated` is true, the count prints as **"3+ late payments"**,
  never "3".
- When adverse items exist but no tradelines were Saved, the card shows the
  adverse count above copy explaining the file has not been Saved yet — not the
  bare "no soft-pull data" that currently reads as a bug.

Nothing adverse appears in any client-facing email or PDF. Rep screens only.

## 7. Data sensitivity

`PreFiPrequalification`'s docstring records a deliberate decision that raw vendor
responses are **not** stored, because they contain full credit data and
DataPerfection PII. This design stores derived delinquency history, charge-offs
and collection balances — a step up in sensitivity from the balances, lenders and
masks `SoftPullEntry` already holds.

This was raised and accepted explicitly on 2026-08-06. Two constraints follow:

1. **Re-pulls replace.** No accumulating delinquency archive.
2. **Rep screens only.** Never in client-facing email or PDF output.

## 8. Testing

Fixtures are **synthetic**, modelled on the layout only. No real consumer's name,
lender, date or amount enters the repo, tests or commits. The two specimens are
reference material for building the grammar, nothing more.

Parser:
- each late-pay row shape — aggregate, single dated event, multiple dated events
- the `,...` truncation sets `events_truncated`
- `Open` and `Closed - M/D/YY` status parsing
- collections: known remark, and an **unknown** remark keeping the full lender
  with `remark=None`
- credit-factor bullet strip preserves a leading `$` (an earlier draft's
  `^\W+` strip silently ate it, turning `$6921` into `6921`)
- block termination stops at the next heading — the probe's over-run
- a clean report yields zero items and no exception

Attach rule:
- the closed-AmEx trap: closed row + open same-lender tradeline → no attach
- truncated prefix attaches when exactly one candidate
- two candidates at one lender → no attach

View:
- member-card counts are two separate figures, and repeated lenders within a
  kind are counted separately (Robert reads `3 · 8`, not `11` and not `3 · 5`)
- the aggregate shape renders no latest month and no trajectory
- panel renders only for attached items
- collections block renders unattached items
- `events_truncated` renders "N+"

Persistence:
- re-pull replaces, does not accumulate
- a write failure cannot break the pull response

**CI runs only `test_services`,** so none of these execute in CI as things
stand. Adding the prefi and household modules to `ci-cd.yml` is a prerequisite,
not a follow-up — 34 tests were already found silently failing on a clean
checkout on 2026-08-05.

## 9. Open questions

- **Severity vocabulary is incomplete.** Only `30`, `60` and `120` were observed.
  `90` and `150` almost certainly exist; the parser must handle any integer
  rather than an enum, and unknown values must not be dropped silently.
- **Two specimens is thin.** Both are one household at one moment. A third
  delinquent file from a different lender mix would raise confidence in the
  truncation width and remark vocabulary.
- **`ReportText` remains unentitled.** If Pre-Fi enables it, these grammars
  should be demoted to a fallback behind structured markdown, exactly as
  `report.py` already notes for tradelines.
