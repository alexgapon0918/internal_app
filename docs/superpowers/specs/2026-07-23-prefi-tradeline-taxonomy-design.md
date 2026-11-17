# Pre-Fi tradeline type + subcategory

Status: approved, pending one input (see Open Items)
Branch: `feat/prefi-client`
Date: 2026-07-23

## Problem

Soft-pull entries carry a single flat `category` that mixes two levels of
meaning: `mortgage` / `second_mortgage` / `heloc` / `revolving` /
`installment` / `auto_loan` / `student_loan`. There is no way to say
"an installment account that is specifically an auto loan", and no way to
record a credit limit, an account's responsibility party, or which of two
cards from the same issuer a row refers to.

We also could not map auto, student, or revolving debt from Pre-Fi at all.
`mapping.py` reads only `Properties[].OpenLoans[]`, which is county
recording data for mortgage liens.

## What the live pull established

Investigated 2026-07-23 with a consented soft pull on the developer's own
credit file, called through `client.prequalify()` directly so no
`PreFiPrequalification` row was written to the production RDS that `.env`
points at. Raw response kept in scratchpad only; it is a full credit report
and must never enter the repo.

**The production response does not match the vendor documentation.**

| | Documented (v2.0, 06/04/26) | Actually returned |
|---|---|---|
| `ReportText` | present, "Report format w/Markdown" | **absent** |
| `CreditSummaryPDF` | present | **absent** |
| `Offers[].Score` | `"800"` | `"680-700"` — a range |
| `DataEnhance` | not documented | **present** |

`DataEnhance` carries `{DebtToIncome, MonthlyPayments,
MonthlyPaymentsNoRealEstate}`.

**Per-tradeline data exists only inside `ViabilityReportPDF`** (base64,
5 pages). Its credit report section already uses the exact two-level
taxonomy this spec needs:

```
CATEGORIES (# / BALANCE)
Revolving Accounts (Open)        2 / $2,315
Real Estate (Open)               0 / $0
Line of Credit Accounts (Open)   0 / $0
Installment Accounts (Open)      0 / $0
Miscellaneous Accounts (Open)    0 / $0

REVOLVING ACCOUNTS (OPEN)
ACCOUNT                                  RESP AGE  BALANCE LIMIT  %   PAYMENT
JPMCB CARD SERVICES (Credit Card - X9968)  I  2025  $1,799  $2,000 90%  $40
CAPITAL ONE BANK USA (Credit Card - X6854) I  2023    $516    $800 65%  $25
Totals                                                $2,315  $2,800 83%  $65
```

Type is the section header; subcategory is the parenthetical; `RESP` is
I/J/A (individual, joint, authorized user).

Two live bugs surfaced, both invisible against the synthetic fixture:

- `extract_fico()` returns `None` on every real pull. `int("680-700")`
  raises, and the `except` swallows it.
- `to_soft_pull_rows()` returned `[]` — the subject owns no property, so
  `Properties` was absent entirely.

## 1. Model and migration `0015`

`soft_pull_entries` is created by raw SQL in `0003` and has never entered
Django's migration state. This is why `0014` had to hand-delete a spurious
`CreateModel SoftPullEntry` that `makemigrations` proposed — applying it
would collide with the live table. `0013` maintains the category CHECK
constraint in raw SQL for the same reason.

So columns cannot be added with a bare `AddField`:

```python
operations = [
    migrations.SeparateDatabaseAndState(
        state_operations=[migrations.CreateModel(name="SoftPullEntry", ...)],
        database_operations=[],          # table already exists from 0003
    ),
    migrations.AddField("softpullentry", "subcategory", ...),
    # ... remaining AddFields, state + database as normal
    migrations.RunSQL(...),              # subcategory CHECK, mirroring 0013
]
```

`CreateModel` must describe the table **as it exists today**, not as
`models.py` wishes it were (see Out of Scope).

New columns on `soft_pull_entries`, all nullable, nothing dropped or renamed:

| Column | Type | Purpose |
|---|---|---|
| `subcategory` | `varchar(30)` | The request: auto vs student vs credit card |
| `credit_limit` | `numeric(15,2)` | Revolving utilization; the report computes 83% from it |
| `account_responsibility` | `varchar(1)` | I/J/A — authorized-user debt is not the borrower's |
| `account_mask` | `varchar(20)` | Distinguishes two accounts from one lender |
| `source` | `varchar(20)` | `manual` or `prefi`, so the grid can show provenance |
| `client_token` | `varchar(64)` | Stable per-account identity across re-pulls |

New columns on `prefi_prequalifications`:

| Column | Type | Purpose |
|---|---|---|
| `fico_range` | `varchar(20)` | Vendor `Score` string verbatim, e.g. `"680-700"` |

`category` is untouched. All ~30 read sites in `views.py` and the `0013`
CHECK constraint keep working unchanged.

### client_token

`mapping.py` already emits `client_token`, but it is inert: there is no
column, and `save_soft_pull_entry` always creates via `form.save()`, so a
second Pre-Fi pull duplicates every row instead of refreshing it. This
migration adds the column and the save path keys off it, making re-pulls
idempotent.

Token identity must include `account_mask`. The current formula hashes
lender + type + recording date + amount, so two similar cards from the same
issuer can collide into one token.

## 2. Taxonomy

`category` keeps its existing meaning and is chosen to **preserve current
behavior**; `subcategory` carries the finer Pre-Fi detail that `category`
cannot express.

This is load-bearing: `views.py:5295` branches on `category == 'auto_loan'`
to build the auto bucket and `5342` sums it separately, with the same shape
for `student_loan` at `5283`. Routing autos to `installment` would silently
drain the auto bucket into installment and change the totals reps see.

| Pre-Fi section | Subtype | `category` | `subcategory` |
|---|---|---|---|
| REVOLVING | Credit Card | `revolving` | `credit_card` |
| REVOLVING | anything else | `revolving` | slug of subtype |
| LINE OF CREDIT | home-equity flavored | `heloc` | `line_of_credit` |
| LINE OF CREDIT | anything else | `revolving` | `line_of_credit` |
| REAL ESTATE | oldest lien on a property | `mortgage` | slug |
| REAL ESTATE | later lien | `second_mortgage` | slug |
| REAL ESTATE | home-equity flavored | `heloc` | `home_equity` |
| INSTALLMENT | automobile-ish | `auto_loan` | `auto` |
| INSTALLMENT | education-ish | `student_loan` | `student` |
| INSTALLMENT | anything else | `installment` | slug |
| MISCELLANEOUS | any | `installment` | `miscellaneous` |

"Home-equity flavored" means the subtype contains HELOC, HOME EQUITY, or
LINE OF CREDIT — the `_HELOC_HINTS` tuple `mapping.py` already applies to
`LoanType`, reused rather than duplicated. "Slug" means lowercased, runs of
non-alphanumerics collapsed to `_`, truncated to the column's 30 chars.

Unrecognized subtypes fall through to their section's default with the raw
subtype slugged into `subcategory`. A string we have never seen must degrade
to a correct-but-coarse row, never a dropped one: `save_soft_pull_entry`
does `if form.is_valid()` with no `else`, so an invalid category makes a row
vanish with nothing surfaced to the rep.

`second_mortgage` detection comes free here. The REAL ESTATE section lists
liens per property, so oldest-by-recording-date is the first lien and the
rest are seconds — the detection `mapping.py` refused to guess from the
structured JSON, which carries no lien position.

Defaults: **CLOSED sections are skipped entirely** (a closed account is not
a debt). `flag_for_including` keeps today's rule of `balance > 0`.

## 3. Extraction

New module `sales_app/utils/prefi/report.py`, mirroring the existing
separation — `client.py` is transport, `mapping.py` is translation:

```
ViabilityReportPDF (base64)
  → report.parse_tradelines()    # pypdf text → tradelines in Pre-Fi vocabulary
  → mapping.to_soft_pull_rows()  # → category / subcategory rows
```

`report.py` returns dicts of `{section, lender, subtype, mask, resp,
balance, limit, payment}` and knows nothing about `SoftPullEntry`.
`mapping.py` keeps sole ownership of app vocabulary. Both are pure
functions with no Django and no network, so they test under
`SimpleTestCase` — the same reason the client tests avoid standing up a
database against a `.env` pointed at production RDS.

Parsing walks the extracted text for known section headers, then matches
rows within each section. Rows read
`LENDER (Subtype - Xmask) RESP YEAR $BAL $LIMIT PCT% $PAY`, with `LIMIT`
and `%` optional since installment accounts have no limit. `Totals` and
`No X Accounts` lines are skipped.

`pypdf==5.1.0` is already in `requirements.txt:18`. No new dependency.

### Mortgage precedence

The same mortgage can appear both in `Properties[].OpenLoans[]` and in the
credit report's REAL ESTATE section. **The credit report wins.** When the
PDF parses, REAL ESTATE tradelines are the mortgage rows and OpenLoans rows
are dropped; OpenLoans is the fallback only when the PDF is absent or
unparseable.

Rationale: the credit report is the actual tradeline with a reported
balance and payment, while OpenLoans is county recording data where both
figures are vendor estimates.

### FICO

Store the vendor `Score` string verbatim in `fico_range`, and the **low end**
in `fico_score` (`"680-700"` → `680`), still accepting the documented
single-value form. Low end because understating a qualifying score is the
safe direction to be wrong in when a rep is quoting a borrower.

## Error handling

Extraction failure is always soft. A missing `ViabilityReportPDF`, an
undecodable PDF, or a section matching nothing all yield zero tradelines
rather than raising. The rep still receives the property-derived rows and
types the rest. Nothing in this path may fail a pull that would otherwise
have succeeded.

The endpoint's existing error contract is unchanged: missing consent → 400,
missing contact fields → 400, `PreFiError` → 422, `PreFiAuthError` →
502, and a `PreFiPrequalification` row written on every attempt.

## Testing

- `report.py`: section splitting, row regex with and without the LIMIT/%
  columns, `Totals` and `No X Accounts` skipping, closed-section exclusion,
  and every soft-failure path (absent key, undecodable base64, empty text).
- `mapping.py`: one test per taxonomy row above; unrecognized subtype
  degrades rather than drops; lien ordering produces exactly one `mortgage`
  and N `second_mortgage`; mortgage precedence with and without a parseable
  PDF.
- `extract_fico`: range form, single-value form, garbage form.
- Regression: the existing 24 prefi tests must stay green.

The committed fixture is **synthetic** — real layout, fabricated names and
numbers — as `prefi_sample_response.json` already is. No real consumer
credit report enters the repo.

## Open items

**Exact subtype strings are unknown.** The sample has only revolving
accounts, so the column layout and section headers are confirmed but the
installment subtype vocabulary is not — whether Pre-Fi writes "Automobile"
or "Auto Loan", "Educational" or "Student Loan". Blocked on a viability PDF
from the Pre-Fi dashboard for a borrower with auto, student, and mortgage
accounts. The fall-through rule keeps this from being a correctness risk,
but the subcategory values stay coarse until it lands.

**`ReportText` entitlement.** Markdown would be materially more robust than
extracted PDF text. Worth asking the account manager whether `ReportText`
and `CreditSummaryPDF` can be enabled for OM Mortgage LLC, which would let
`report.py` grow a markdown path and demote PDF parsing to fallback.

## Out of scope

- **Index drift.** `models.py` declares five indexes and a
  `softpull_nonnegative_amounts` constraint that `0003`'s raw SQL never
  created. Once `CreateModel` enters state Django will believe they exist
  and will never create them. This is already true today; documented, not
  silently widened into this migration.
- **`opened_year`.** Present in the PDF, consumed by nothing in this app —
  not the totals, not DTI, not the books. A one-line migration if a use
  appears.
- **Authorized-user exclusion.** `account_responsibility` is captured, but
  defaulting `RESP = A` rows to `flag_for_including=False` changes the
  totals reps see and is a separate product decision.
- **Frontend.** The soft-pull UI has no Pre-Fi wiring at all yet; that
  remains the next feature after this one.
