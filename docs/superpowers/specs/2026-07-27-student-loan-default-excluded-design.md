# Student loans default to excluded

Status: approved, ready for plan
Branch: `feat/student-loan-default-excluded` (cut from `main`)
Date: 2026-07-27
Related: `2026-07-23-prefi-tradeline-taxonomy-design.md`, `2026-07-23-prefi-soft-pull-ui-design.md`

## Problem

A Pre-Fi pull imports student loans ticked, so they are rolled into the debt
consolidation by default. They should arrive **unticked**: recorded against the
client, visible to the rep, but not consolidated unless the rep deliberately
ticks them. Ticking one must add it to the totals like any other debt.

## What already exists

Most of the surface is built. This is a behaviour change, not new machinery.

- `SoftPullEntry.Category.STUDENT_LOAN` (`models.py:564`)
- A **STUDENT accordion** with included and excluded sections, per-row
  checkboxes and an eye-toggle (`soft_pull.html:1057`)
- `flag_for_including` gates the totals; the page already splits student rows
  into `student_entries_included` / `student_entries_excluded`
  (`views.py:5283-5286`) and sums only ticked rows (`views.py:5345`)
- Pre-Fi already classifies `Education Loan` → `("student_loan", "student")`
  (`mapping.py:188`)

Verified live: user 160623 has 5 Pre-Fi student-loan rows, 312968 has 1
($17,506 / $213). This also retires the open question in
[[prefi-open-blockers]] about whether OPEN student loans classify correctly —
they do.

The gap is that `mapping.py:248` sets `flag_for_including: balance > 0` for
every category alike, so student loans import ticked. All 7 student rows in
production currently have `flag_for_including = True`.

## The hazard this design exists to avoid

Flipping the default alone **destroys data**. Verified in code:

1. Student rows import with `flag_for_including=False`.
2. On Save, `calculate_soft_pull_totals` iterates `included_entries` only
   (`views.py:5880`), so `totals['student_loan_balance']` is `0`.
3. The Friday wipe safeguard does not catch it: `present_categories` is built
   from **all** rows regardless of flag (`views.py:6032`), so `student_loan`
   counts as present and `_preserve_absent('student_loan', …)` returns early at
   `if category in present_categories: return`.
4. `views.py:6105-6106` writes `student_loan_balance = 0` and
   `student_loan_payment = 0`.

A client with a recorded student loan would have it zeroed on the next Save —
the same failure mode as the 2026-07-24 mortgage wipe
([[softpull-save-wipes-financialstatus]]), which `touched_categories` does not
prevent here because the category *has* rows; they are merely unticked.

**Excluded must mean "not consolidated", never "does not exist".**

## Design

### 1. Import excluded

`mapping.py`, tradeline path (~line 248): `flag_for_including` is `False` when
the resolved category is `student_loan`, and remains `balance > 0` otherwise.

Line 111 (`prefi_property`) is untouched — it is the `OpenLoans` fallback and
only ever produces `mortgage`/`heloc`.

Scope is new pulls only. The 7 existing rows are left as they are; nothing
already saved shifts under a rep.

### 2. Keep recording the debt

`calculate_soft_pull_totals` (`views.py:5848`) iterates every row rather than
only included ones, and applies:

| Row | `student_loan_balance` / `_payment` | `all_balances` / `monthly_payment` |
|---|---|---|
| student, ticked | added | added |
| student, unticked | **added** | not added |
| other, ticked | n/a | added |
| other, unticked | n/a | not added |

Student loans already have their own `elif` branch and never contribute to
`current_balances` or `non_mortgage_heloc_balances`, so only `all_balances` and
`monthly_payment` need the guard.

This function has exactly one production caller,
`update_financial_status_from_soft_pull` (`views.py:6020`); every other
reference is in `test_soft_pull_update.py`. The soft-pull page builds its own
included/excluded lists, so the UI is unaffected.

`_preserve_absent('student_loan', …)` stays as-is: with student totals now
derived from all rows, a category with rows reports the correct figure, and the
guard still covers the no-rows case.

### 3. Preserve the rep's tick across re-pulls

A re-pull does a category-scoped replace: for every category Pre-Fi returned it
removes the client's saved rows, then inserts the pulled ones
(`soft_pull.html`, commit `6116638b`). A student loan a rep ticked would
therefore come back unticked.

Before the removal loop, capture `client_token → flag_for_including` for the
rows about to be removed; after inserting the pulled rows, re-apply the
remembered state to rows whose `client_token` matches. Tokens not seen before
keep the imported default (excluded).

`client_token` is stable across re-pulls by construction (`mapping.py`,
migration `0015`), which is what makes the match reliable.

## Testing

- `mapping`: a student tradeline yields `flag_for_including=False`; auto,
  revolving and installment tradelines are unchanged.
- `calculate_soft_pull_totals`: an unticked student row contributes to
  `student_loan_balance`/`student_loan_payment` and **not** to `all_balances`
  or `monthly_payment`; a ticked one contributes to both; a non-student
  unticked row still contributes to neither.
- Regression for the hazard: saving a client whose only student row is unticked
  leaves `financial_status.student_loan_balance` at the real figure rather than
  `0`.
- Existing `test_soft_pull_update` expectations are re-checked, since the
  totals function changes shape.
- Browser check against **160623** (5 Pre-Fi student rows) or **312968** (1):
  pull → student rows land unticked and excluded from Payment Reduction; tick
  one → totals rise by its payment; Save; re-pull → tick survives and the
  balance refreshes.

Local runs use `isa_test_db`; note `update_financial_status_from_soft_pull`
cannot be exercised directly there because the
`financial_status_refresh_cached_savings` post_save signal errors on the
minimal DB — disconnect the signal inside a rolled-back `atomic()`, or lean on
CI ([[softpull-save-wipes-financialstatus]]).

## Out of scope

- The accordion, eye-toggle, category and migration — all already exist.
- `installment_debt_wo_student_loan`: already correct, since `student_loan` is
  its own category and never lands in installment totals.
- Backfilling the 7 existing rows.
- Any other category's default.
