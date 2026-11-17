# Student loans excluded from consolidation by default

Status: approved, ready for plan
Branch: `fix/student-loan-consolidation-default` (cut from `main`)
Date: 2026-07-28
Related: `2026-07-27-student-loan-default-excluded-design.md`

## Problem

`services.py:2210-2212` adds `studentLoanBalance` into `non_mortgage_balance`
unconditionally, so every client's student loan is rolled into the debt the new
loan pays off. For borrowers with a large student balance this destroys the
offer.

Verified on production user **143895** (`financial_status` id 139158,
read-only):

| | As-is | Student loan removed |
|---|---|---|
| Non-mortgage balance | $689,990 | $125,889 |
| Total debt to consolidate | $896,319 | $332,218 |
| Home value | $808,000 | $808,000 |
| New loan amount | $808,000 (LTV-capped) | $345,507 |
| New LTV | 100.0% | 42.8% |
| Rate priced | 8.5% | 7.75% |
| Leftover debt | $124,172 | $0 |
| New payment + leftover | $8,002 | $3,333 |
| Current payment | $7,617 | $7,403 |
| **Monthly savings w/ taxes** | **−$137.50** | **+$4,286.23** |

A $4,424/mo swing. The LTV cap amplifies it: the $564,101 student balance alone
pushes the payoff past the home value, which both strands $124k as leftover
debt and drops the borrower into the 100%-LTV 8.5% rate tier.

The behaviour arrived in `006643b9` ("add all types", 2026-07-16).

## Why the 2026-07-27 work does not cover this

`2026-07-27-student-loan-default-excluded-design.md` made Pre-Fi student rows
import unticked. That governs only what a soft-pull Save writes to
`FinancialStatus`. The calculation layer reads
`financial_status.student_loan_balance` directly and has no include/exclude
concept at all.

User 143895 has **zero `soft_pull_entries`** — it is legacy imported data.
Production counts (read-only, 2026-07-28):

- **64,035** rows carry `student_loan_balance > 0`, across **63,352** distinct
  clients (of 225,462 total)
- only **109** of those clients have any `soft_pull_entries`
- **26,394** rows have mortgage + non-mortgage + student exceeding 90% of home
  value
- **9,849** distinct clients would be under 90% *without* the student loan — the
  student loan is what breaks their LTV, exactly as with 143895

## The two data regimes

The fix depends on understanding that `installment_debt` means different things
depending on how the row was populated:

| | `installment_debt` | `installment_debt_wo_student_loan` |
|---|---|---|
| **Legacy import** | includes student loans | `installment_debt − student` |
| **Soft-pull Save** | already net of student | `= installment_debt` (`views.py:6107`) |

`installment_debt_wo_student_loan` is therefore "installment net of student
loans" in **both** regimes, and is the field the code should be reading. Its
reliability was checked against production:

- 44 rows (of 64,035) have it NULL — needs a fallback
- 112 rows diverge from `installment_debt − student`; 111 of those are exactly
  the soft-pull regime
- 323 rows are **already negative** in the DB — needs a clamp

This is also the root of the two known negative-subtraction bugs. Both
`services.py:2170-2172` and the sort annotation at `views.py:1283-1292`
compute `installment_debt − student_loan_balance`, which goes negative whenever
`installment_debt` is already net. **398** production rows would go negative
under that subtraction today.

## Design

### 1. Schema — `consolidate_student_loans`

`FinancialStatus` is `managed = False` (`models.py:403-405`), so the column
comes via `RunSQL`, following `0012_second_mortgage_fields.py`:

```sql
ALTER TABLE financial_status
ADD COLUMN IF NOT EXISTS consolidate_student_loans BOOLEAN NOT NULL DEFAULT FALSE;
```

Migration `0016_consolidate_student_loans.py`, with the matching
`DROP COLUMN IF EXISTS` as `reverse_sql`.

The model field is appended at the **end** of the `FinancialStatus` class
(after `second_mortgage_term_length`) so existing positional `data[]` indices in
`services.py` do not shift.

Production runs PostgreSQL **15.17**, where adding a `NOT NULL DEFAULT FALSE`
column is metadata-only — no rewrite of the 229,065-row table.

### 2. Read path — two pure helpers

Both live in `services.py`:

```python
def installment_debt_excluding_student(financial_data) -> float:
    """Installment balance net of student loans, in both data regimes, never negative."""

def student_loan_consolidation(financial_data, include) -> tuple[float, float]:
    """(balance, payment) of student debt rolled into the new loan; (0.0, 0.0) when excluded."""
```

`installment_debt_excluding_student` uses `installmentDebtWoStudentDebt` when it
is greater than 0, and otherwise falls back to
`max(0, installmentDebt − studentLoanBalance)`.

The test is `> 0` rather than "is not NULL" because `get_user_financial_data`
normalizes `None → 0` when building `combined_data_list` (`views.py:1634-1636`),
so by the time `services.py` sees the value a NULL column and a genuine zero are
indistinguishable. `> 0` yields the identical result in every case:

| Case | `wo_student` | Fallback | Same? |
|---|---|---|---|
| Legacy, all installment is student | 0 (genuine) | `564101 − 564101 = 0` | yes |
| Soft-pull, no installment | 0 (genuine) | `0 − 17506` → clamped 0 | yes |
| NULL column, legacy row | 0 (was NULL) | `20000 − 0 = 20000` | fallback is **correct**; `wo` would have been wrong |
| Soft-pull with installment | 5000 | `5000 − 17506` → clamped 0 | `wo` is **correct**; this is the bug being fixed |

The clamp is what fixes the negative subtraction; the `> 0` preference is what
stops the soft-pull regime from being clamped down to zero.

Three call sites change:

| Line | Today | After |
|---|---|---|
| `services.py:2170-2172` | `installmentDebt − studentLoanBalance` | `installment_debt_excluding_student(...)` |
| `services.py:2210-2212` | `+ studentLoanBalance` unconditionally | `+ balance` from `student_loan_consolidation(...)` |
| `services.py:2236-2238` | `+ studentLoanPayment` unconditionally | `+ payment` from `student_loan_consolidation(...)` |

`financial_data` keeps the raw `studentLoanBalance` and `studentLoanPayment`
untouched — `user_detail.html:365` still shows the real figure — and gains a
`consolidateStudentLoans` boolean key so the UI can explain the number.

**Excluded means "not consolidated", never "does not exist"** — the same rule
the 2026-07-27 design established for the soft-pull page.

### 3. Passing the flag in

Via `_user_financial_status_named_fields` (`views.py:1589`), as a new keyword
argument on `UserFinancialStatus.__init__` defaulting to `False`. Not
positionally — that is the fragility `_named_or_positional` already exists to
work around for the `second_mortgage_*` fields.

### 4. Sort parity — `views.py:1283-1308`

The annotation is rewritten to mirror the helpers:

```
installment_net = Case(When(wo_student_loan > 0, then=wo_student_loan),
                       default=Greatest(installment_debt - student_loan_balance, 0))
core            = resolving_debt + installment_net + auto_loan_total_balance
nmb             = Case(When(nmh IS NULL or 0, then=core), default=Least(nmh, core))
                  + Case(When(consolidate_student_loans=True, then=student_loan_balance), default=0)
```

Two deliberate corrections against today's annotation:

1. `installment_debt − student` becomes the clamped net field.
2. `Least(nmh − student, core)` becomes `Least(nmh, core)`, because
   `total_non_mortgage` passes `database_non_mortgage` **raw** — the student
   subtraction at `services.py:473` is commented out.

A parity test pins the annotation and `UserFinancialStatus.non_mortgage_balance`
to the same fixtures. The defect being fixed is two surfaces implementing one
rule differently; the test is what stops it recurring.

### 5. Write path

**Soft-pull Save** (`views.py:6119` area): set `consolidate_student_loans` from
whether any `student_loan` entry has `flag_for_including=True` — but only when
`student_loan` is in `touched_categories`. A pull that returns no student data
must leave an existing rep decision alone, the same guard as the 2026-07-24
wipe fix ([[softpull-save-wipes-financialstatus]]).

**Rep UI:** a checkbox on `user_edit.html` beside the existing
`total_student_loan_debt` input, wired through `forms.py`; the current state
shown on `user_detail.html` so a rep can see why the savings figure is what it
is.

### 6. Backfill

`cached_monthly_savings` drives the HIGHEST SAVINGS sort via
`_sort_cached_savings_subquery` (`views.py:1311`). It is not displayed in any
template.

143895's cached value is **$4,315.14** — consistent with a pre-`006643b9`
computation, while the detail page now renders −$137.50. The list and the detail
page have disagreed for the affected population since 2026-07-16; this change
fixes both the cause and the stale cache.

Backfill scope: the **63,352** distinct clients with `student_loan_balance > 0`,
via `precompute_savings --input-csv` (the command already supports
`--input-csv`, `--user-id-column` and `--batch-size`).

## Rollout order

Schema leads code, per the method recorded in [[internal-sales-app-prod-db-hazard]]:

1. `aws rds create-db-snapshot` + `aws rds wait db-snapshot-available`.
2. Apply 0016 by hand with the router-disabled `prod_migrate_norouter.py`
   override; verify by read-only SQL, not the migrate runner's output.
3. Merge to `main`, then `main` → `beanstalk` to deploy.
4. Verify the deploy with `aws elasticbeanstalk describe-environments` — **not**
   `gh run watch --exit-status`, which returned 0 for a failed deploy job on
   2026-07-27.
5. Run the backfill.
6. Spot-check 143895: detail page and cached value should agree at roughly
   +$4,286.

Step 2 is behaviorally inert on its own: the default is `FALSE` and nothing
reads the column until step 3.

## Testing

Written first, per TDD.

- **Unit, `installment_debt_excluding_student`:** legacy regime; soft-pull
  regime; NULL `wo_student_loan` fallback; negative input clamped to 0.
- **Unit, `student_loan_consolidation`:** returns `(0.0, 0.0)` when excluded;
  returns balance and payment when included; treats NULL as 0.
- **Integration:** a 143895-shaped fixture yields roughly +$4,286 excluded, and
  reproduces today's −$137.50 when included.
- **Parity matrix:** ORM annotation vs `UserFinancialStatus.non_mortgage_balance`
  across legacy × soft-pull regimes, included × excluded, `nmh` set × zero.
- **Save path:** a touched student category sets the flag from the ticks; an
  untouched category leaves the existing value alone; all-unticked sets `False`.

The 5 `TestUpdateFinancialStatusFromSoftPull` failures are pre-existing (they
fail on a clean tree — the minimal test DB cannot complete the savings path) and
must remain the only failures.

## Risks

- The clamp changes the numbers for the **398** rows currently producing a
  negative subtraction. The movement is in the correct direction, but those
  clients' figures do change.
- The design depends on the invariant that `installment_debt_wo_student_loan` is
  net of student loans in both regimes. Soft-pull Save maintains it by writing
  `= installment_debt` (`views.py:6107`). The parity test pins the invariant so a
  future change to that line fails loudly.
- Up to 63,352 clients see a different savings figure after the backfill. This
  is the intended correction, but it is a visible change for the sales floor and
  should be announced rather than discovered.

## Out of scope

Each needs its own ticket:

- **The list and the detail page read different `financial_status` rows.** Found
  during code review of Task 6, 2026-07-28. `_sort_nmb_subquery` selects
  `order_by("-created_at")[:1]` — the **newest** row — while
  `get_user_financial_data` uses `user.financialstatus_set.first()`, and
  `FinancialStatus.Meta` declares no `ordering`, so Django falls back to
  `order_by("pk")` — the **oldest** row. Demonstrated with two rows for one user
  differing only in `installment_debt` (1,000 vs 50,000): the annotation returned
  175,889 while the detail page computed 126,889, a **$49,000** disagreement with
  the expression itself in perfect parity.

  Measured against production (read-only, 2026-07-28):

  | | count |
  |---|---|
  | Clients with more than one `financial_status` row | **3,271** |
  | ...where the two rules select a **different row** | **3,271** (all of them) |
  | ...where the selected rows differ in nmh / student / installment | **2,917** |
  | ...where they differ specifically in `student_loan_balance` | **1,003** |
  | ...carrying a student loan on either row (overlap with this change) | **1,020** |

  So for every multi-row client the two surfaces read different rows, and for
  2,917 of them that changes the figures. This is pre-existing and independent of
  student loans, but it is the one remaining place where "one rule, stated once"
  leaks — the Task 6 parity test creates a single row per user and structurally
  cannot see it. Note the 1,020-client overlap: for those, the list and the
  detail page may still disagree after this change ships, for this unrelated
  reason. **Fixing it would move savings figures a second time**, so it should
  not ride along here.

- **Leftover-payment allocation.** `proportional_leftover_payment` charges
  leftover debt at the portfolio-average payment ratio — $931/mo for 143895
  where the real student payment is $214/mo, overstating it by roughly $884.
  Mostly moot once student loans leave the payoff (`leftover_debt` drops to 0 for
  most clients), but still wrong for genuinely LTV-capped borrowers.
- **Downstream display surfaces.** `pdf_book`, `one_pagers`, `rebuttals` and the
  client email print `financialData.installmentDebt`, which still includes the
  student balance for the 28,305 clients where
  `installment_debt == student_loan_balance`. Display-only, but it will
  contradict the corrected savings figure.
- **Data quality.** 143895 shows $564,101 against a $214/mo payment — 2,635
  months to amortize. Across production, 28,305 of the 64,035 rows have
  `student_loan_balance` exactly equal to `installment_debt`, 35,950 have a
  NULL/zero student payment, and 2,842 imply more than 600 months. The maximum
  student balance in production is $1,463,268. Whether these balances are real
  (income-driven repayment, deferment) or bad imports needs a human to check
  with clients; it is not a code question.
