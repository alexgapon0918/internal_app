# Student Loans Excluded From Consolidation By Default — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stop rolling every client's student loan into the debt the new loan pays off; make it an explicit, rep-controlled opt-in that defaults to off.

**Architecture:** A new `consolidate_student_loans` boolean on `financial_status` (default `FALSE`) gates two pure helpers in `services.py`. Both the detail-page calculation and the client-list SQL sort annotation call the same rule, pinned together by a parity test. The same helper fixes the `installment_debt − student_loan_balance` negative subtraction that affects 398 production rows.

**Tech Stack:** Django 5.1, PostgreSQL 15.17, `unittest` via `manage.py test`, raw-SQL migrations (`financial_status` is `managed = False`).

**Spec:** `docs/superpowers/specs/2026-07-28-student-loan-consolidation-default-design.md`

**Branch:** `fix/student-loan-consolidation-default` (already cut from `main`; the spec is committed there as `de97c8c6`)

---

## Background you need before touching anything

**`financial_status` is an unmanaged table.** `FinancialStatus.Meta.managed = False` (`sales_app/models.py:403-405`). `makemigrations` will **not** generate DDL for it. Columns are added with `migrations.RunSQL`, exactly as `sales_app/migrations/0012_second_mortgage_fields.py` does. Read that file before writing Task 1.

**Two data regimes.** `installment_debt` means different things depending on how the row was written:

| | `installment_debt` | `installment_debt_wo_student_loan` |
|---|---|---|
| Legacy import | includes student loans | `installment_debt − student` |
| Soft-pull Save | already net of student | `= installment_debt` (`views.py:6107`) |

So `installment_debt_wo_student_loan` is "installment net of student loans" in **both** regimes. Code that computes `installment_debt − student_loan_balance` goes negative in the soft-pull regime. That is the bug in `services.py:2170-2172` and `views.py:1283-1292`.

**`None` becomes `0` before `services.py` sees it.** `get_user_financial_data` does `value if value is not None else 0` at `views.py:1634-1636`. You cannot test for NULL inside `services.py`. This is why the helper tests `> 0` rather than `is None`.

**Running tests.** `DB_*_FOR_TEST` keys live in `.env` (gitignored), so no env prefix is needed:

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_services -v 2
```

Under `TESTING`, `settings.py:179` sets `DATABASE_ROUTERS = []`, so the Task 1 migration **does** apply to `isa_test_db`.

**Known pre-existing failures.** 5 tests in `TestUpdateFinancialStatusFromSoftPull` fail on a clean tree (the minimal test DB cannot complete the savings-computation path). They must remain the *only* failures. If you see a 6th, you broke something.

**Do not run any non-test Django command without explicit local DB overrides.** `.env` points `DB_*` at the production RDS.

---

## File Structure

| File | Responsibility | Change |
|---|---|---|
| `sales_app/migrations/0016_consolidate_student_loans.py` | Add the column via RunSQL | Create |
| `sales_app/models.py` | `consolidate_student_loans` field, appended last on `FinancialStatus` | Modify |
| `sales_app/services.py` | The two pure helpers + three call sites + the new `__init__` kwarg | Modify |
| `sales_app/views.py` | Named-field plumbing, the sort annotation, the Save sync, the form field | Modify |
| `templates/user_edit.html` | Rep checkbox | Modify |
| `sales_app/tests/test_student_loan_consolidation.py` | Helper units, integration, parity matrix | Create |
| `sales_app/tests/test_soft_pull_update.py` | Save-path flag sync | Modify |

---

## Task 1: Add the `consolidate_student_loans` column

**Files:**
- Create: `sales_app/migrations/0016_consolidate_student_loans.py`
- Modify: `sales_app/models.py:385-389` (append after `second_mortgage_term_length`)

- [ ] **Step 1: Read the pattern this follows**

Read `sales_app/migrations/0012_second_mortgage_fields.py` in full. It is 28 lines. Your migration is the same shape with one column.

- [ ] **Step 2: Write the migration**

Create `sales_app/migrations/0016_consolidate_student_loans.py`:

```python
# Student loans are not consolidated unless a rep opts in.
# financial_status is managed = False, so the column is added with raw SQL
# (same approach as 0012_second_mortgage_fields).

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0015_softpull_subcategory"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
                ALTER TABLE financial_status
                ADD COLUMN IF NOT EXISTS consolidate_student_loans
                    BOOLEAN NOT NULL DEFAULT FALSE;
            """,
            reverse_sql="""
                ALTER TABLE financial_status
                DROP COLUMN IF EXISTS consolidate_student_loans;
            """,
        ),
    ]
```

- [ ] **Step 3: Add the model field**

In `sales_app/models.py`, immediately after the `second_mortgage_term_length` field (ends line 389) and **before** `def get_fields(self)`:

```python
    consolidate_student_loans = models.BooleanField(
        default=False,
        help_text=(
            "Roll student loans into the new loan. Off by default: a recorded "
            "student loan is not the same as one the client wants refinanced."
        ),
    )
```

**It must go last in the class.** `services.py` reads `financial_status.__dict__` positionally (`views.py:1627-1633`); a field inserted mid-class shifts every `data[]` index after it.

- [ ] **Step 4: Apply the migration to the test DB**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_services -v 2`

Expected: the suite runs (the test runner migrates `isa_test_db` first). Same failures as before your change — the 5 known `TestUpdateFinancialStatusFromSoftPull` ones only if you ran that module; `test_services` alone should be fully green.

- [ ] **Step 5: Verify the column exists and defaults correctly**

Run:

```bash
DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<test-db-password>' DB_HOST=127.0.0.1 DB_PORT=5433 \
DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres DB_PASSWORD_FOR_AUTH='<test-db-password>' \
./.venv/Scripts/python.exe manage.py shell -c \
"from django.db import connection; c=connection.cursor(); c.execute(\"SELECT column_name, data_type, column_default, is_nullable FROM information_schema.columns WHERE table_name='financial_status' AND column_name='consolidate_student_loans'\"); print(c.fetchall())"
```

Expected: `[('consolidate_student_loans', 'boolean', 'false', 'NO')]`

- [ ] **Step 6: Commit**

```bash
git add sales_app/migrations/0016_consolidate_student_loans.py sales_app/models.py
git commit -m "feat(schema): add financial_status.consolidate_student_loans"
```

---

## Task 2: `installment_debt_excluding_student` helper

**Files:**
- Modify: `sales_app/services.py` (add beside `total_non_mortgage`, which ends at line 480)
- Create: `sales_app/tests/test_student_loan_consolidation.py`

- [ ] **Step 1: Write the failing tests**

Create `sales_app/tests/test_student_loan_consolidation.py`:

```python
"""Student loans are recorded but not consolidated unless a rep opts in."""

from django.test import SimpleTestCase

from sales_app.services import (
    installment_debt_excluding_student,
    student_loan_consolidation,
)


class TestInstallmentDebtExcludingStudent(SimpleTestCase):
    """installment_debt means different things in the legacy and soft-pull regimes."""

    def test_legacy_regime_uses_the_net_column(self):
        # installment_debt INCLUDES the student loan; wo_student is the net figure.
        data = {
            "installmentDebt": 20000.0,
            "installmentDebtWoStudentDebt": 5000.0,
            "studentLoanBalance": 15000.0,
        }
        self.assertEqual(installment_debt_excluding_student(data), 5000.0)

    def test_soft_pull_regime_does_not_go_negative(self):
        # installment_debt is ALREADY net; subtracting student would give -12506.
        data = {
            "installmentDebt": 5000.0,
            "installmentDebtWoStudentDebt": 5000.0,
            "studentLoanBalance": 17506.0,
        }
        self.assertEqual(installment_debt_excluding_student(data), 5000.0)

    def test_all_installment_is_student_loan(self):
        # Production user 143895: the entire installment bucket is the student loan.
        data = {
            "installmentDebt": 564101.0,
            "installmentDebtWoStudentDebt": 0.0,
            "studentLoanBalance": 564101.0,
        }
        self.assertEqual(installment_debt_excluding_student(data), 0.0)

    def test_null_net_column_falls_back_to_subtraction(self):
        # 44 production rows have a NULL wo_student column, which reaches
        # services.py as 0 (views.py:1634-1636). The subtraction is correct there.
        data = {
            "installmentDebt": 20000.0,
            "installmentDebtWoStudentDebt": 0.0,
            "studentLoanBalance": 0.0,
        }
        self.assertEqual(installment_debt_excluding_student(data), 20000.0)

    def test_never_returns_negative(self):
        data = {
            "installmentDebt": 1000.0,
            "installmentDebtWoStudentDebt": 0.0,
            "studentLoanBalance": 90000.0,
        }
        self.assertEqual(installment_debt_excluding_student(data), 0.0)

    def test_missing_keys_are_zero(self):
        self.assertEqual(installment_debt_excluding_student({}), 0.0)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_student_loan_consolidation -v 2`

Expected: `ImportError: cannot import name 'installment_debt_excluding_student' from 'sales_app.services'`

- [ ] **Step 3: Write the implementation**

In `sales_app/services.py`, immediately after `total_non_mortgage` (which ends at line 480) and before `derive_soft_pull_heloc_totals`:

```python
def installment_debt_excluding_student(financial_data: dict) -> float:
    """
    Installment balance net of student loans, in both data regimes.

    Legacy rows: installment_debt INCLUDES student loans, and
    installment_debt_wo_student_loan holds the net figure.
    Soft-pull rows: installment_debt is ALREADY net, and Save writes
    installment_debt_wo_student_loan = installment_debt (views.py:6107).

    So the wo_student column is the net figure in both regimes. It is preferred
    when positive; otherwise fall back to the subtraction, clamped at zero.

    The test is `> 0` rather than `is None` because get_user_financial_data
    normalizes None to 0 (views.py:1634-1636), so a NULL column and a genuine
    zero are indistinguishable here. Both cases yield the same answer: when
    wo_student is genuinely 0 the subtraction is also <= 0 and clamps to 0.

    The clamp is what fixes the negative subtraction (398 production rows);
    preferring wo_student is what stops the soft-pull regime clamping to zero.
    """
    wo_student = float(financial_data.get("installmentDebtWoStudentDebt") or 0)
    if wo_student > 0:
        return wo_student
    return max(
        0.0,
        float(financial_data.get("installmentDebt") or 0)
        - float(financial_data.get("studentLoanBalance") or 0),
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_student_loan_consolidation -v 2`

Expected: `Ran 6 tests` / `OK`

- [ ] **Step 5: Commit**

```bash
git add sales_app/services.py sales_app/tests/test_student_loan_consolidation.py
git commit -m "feat(services): add installment_debt_excluding_student helper"
```

---

## Task 3: `student_loan_consolidation` helper

**Files:**
- Modify: `sales_app/services.py` (directly below the Task 2 helper)
- Modify: `sales_app/tests/test_student_loan_consolidation.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_student_loan_consolidation.py`:

```python
class TestStudentLoanConsolidation(SimpleTestCase):
    """Excluded means 'not consolidated', never 'does not exist'."""

    DATA = {"studentLoanBalance": 564101.0, "studentLoanPayment": 214.0}

    def test_excluded_contributes_nothing(self):
        self.assertEqual(student_loan_consolidation(self.DATA, False), (0.0, 0.0))

    def test_included_contributes_balance_and_payment(self):
        self.assertEqual(
            student_loan_consolidation(self.DATA, True), (564101.0, 214.0)
        )

    def test_excluding_does_not_mutate_the_source_data(self):
        student_loan_consolidation(self.DATA, False)
        self.assertEqual(self.DATA["studentLoanBalance"], 564101.0)

    def test_missing_values_are_zero_when_included(self):
        self.assertEqual(student_loan_consolidation({}, True), (0.0, 0.0))
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_student_loan_consolidation -v 2`

Expected: `ImportError: cannot import name 'student_loan_consolidation'`

- [ ] **Step 3: Write the implementation**

In `sales_app/services.py`, directly below `installment_debt_excluding_student`:

```python
def student_loan_consolidation(financial_data: dict, include: bool) -> tuple:
    """
    The student balance and payment that get rolled into the new loan.

    Returns (0.0, 0.0) when excluded, which is the default. The raw
    studentLoanBalance / studentLoanPayment in financial_data are left alone so
    the detail page keeps displaying the real figures (user_detail.html:365).
    """
    if not include:
        return 0.0, 0.0
    return (
        float(financial_data.get("studentLoanBalance") or 0),
        float(financial_data.get("studentLoanPayment") or 0),
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_student_loan_consolidation -v 2`

Expected: `Ran 10 tests` / `OK`

- [ ] **Step 5: Commit**

```bash
git add sales_app/services.py sales_app/tests/test_student_loan_consolidation.py
git commit -m "feat(services): add student_loan_consolidation helper"
```

---

## Task 4: Wire the helpers into `UserFinancialStatus`

**Files:**
- Modify: `sales_app/services.py:1932-1940` (`__init__` signature), `:2038-2078` (financial_data dict), `:2170-2172`, `:2201-2212`, `:2236-2238`

> **Added during review.** The `total_non_mortgage(...)` call was also passing raw `data[39]` for the argument documented as "installment without student debt loans", so the helper's clamp/branch logic reached the interest calculation but not the balance driving the payoff. For the 44 NULL-`wo_student` rows that silently dropped real installment debt from the payoff and **overstated** savings; for the 323 negative-`wo_student` rows the negative flowed straight through. That argument now receives `self.install_balance_without_edu`. Without this, the Task 6 parity test certifies a parity that does not exist, because `services.py` and the annotation would apply different rules to exactly those rows.
- Modify: `sales_app/tests/test_student_loan_consolidation.py`

- [ ] **Step 1: Write the failing integration test**

Append to `sales_app/tests/test_student_loan_consolidation.py`. Note the imports at the top of the file must grow — add these to the existing import block:

```python
from sales_app.tests.test_services import (
    _mock_user_financial_status_db_dependencies,
)
from sales_app.services import UserFinancialStatus
```

Then append:

```python
def _user_143895_data():
    """Production user 143895, the client that exposed the bug.

    $564,101 of student loans against an $808,000 home. Index map is documented
    in test_services.py near line 1841.
    """
    data = [0] * 53
    data[0] = 143895
    data[1] = "Student"
    data[2] = "Heavy"
    data[4] = "143895@example.com"
    data[6] = "197001"
    data[11] = 720
    data[12] = 139158
    data[13] = 143895
    data[15] = 808000      # homeMarketValue
    data[16] = 700000
    data[17] = 8000        # propertyTaxes
    data[18] = "201501"
    data[20] = 7403        # monthlyPayment
    data[21] = 327702      # currentBalances
    data[22] = 694506      # nonMortgageHelocBalances
    data[23] = 201813      # mortgageOverallBalance
    data[24] = 229042      # originalLoanAmount
    data[26] = 201813      # mortgageHighestBalance
    data[27] = 2443        # mortgageMonthlyPayment
    data[28] = 2443
    data[29] = "20150115"
    data[31] = 2.50        # mortgageCurrentRate
    data[32] = 306         # mortgageTermLength
    data[34] = 94153       # revolvingDebt
    data[35] = 3924        # revolvingDebtMonthlyPayment
    data[36] = 0
    data[38] = 564101      # installmentDebt (legacy regime: includes student)
    data[39] = 0           # installmentDebtWoStudentDebt
    data[40] = 0
    data[41] = 0
    data[43] = 31736       # autoLoanTotalBalance
    data[44] = 662
    data[45] = 374
    data[46] = 564101      # studentLoanBalance
    data[47] = 214         # studentLoanPayment
    data[48] = 360
    data[50] = 1           # level 1
    data[51] = 1500
    return data


class TestStudentLoanEffectOnSavings(SimpleTestCase):
    """The 143895 regression: a large student loan must not eat the offer."""

    def test_excluded_by_default_keeps_the_offer_intact(self):
        with _mock_user_financial_status_db_dependencies():
            u = UserFinancialStatus(_user_143895_data())
        # Student debt is not in the payoff, so the loan stays well under the
        # home value and prices at a normal LTV.
        self.assertAlmostEqual(u.non_mortgage_balance, 125889.0, places=2)
        self.assertEqual(u.leftover_debt, 0)
        self.assertLess(u.new_ltv, 0.5)
        self.assertGreater(u.monthly_savings_with_taxes, 4000.0)

    def test_including_reproduces_the_broken_figure(self):
        with _mock_user_financial_status_db_dependencies():
            u = UserFinancialStatus(
                _user_143895_data(), consolidate_student_loans=True
            )
        # Opting in is still allowed, and still produces the bad offer -- that is
        # the rep's informed choice, not a silent default.
        self.assertAlmostEqual(u.non_mortgage_balance, 689990.0, places=2)
        self.assertGreater(u.leftover_debt, 100000.0)
        self.assertAlmostEqual(u.new_ltv, 1.0, places=4)
        self.assertLess(u.monthly_savings_with_taxes, 0.0)

    def test_raw_student_figures_survive_exclusion(self):
        """Excluded must never mean 'does not exist' -- the page still shows it."""
        with _mock_user_financial_status_db_dependencies():
            u = UserFinancialStatus(_user_143895_data())
        self.assertEqual(u.financial_data["studentLoanBalance"], 564101)
        self.assertEqual(u.financial_data["studentLoanPayment"], 214)
        self.assertFalse(u.financial_data["consolidateStudentLoans"])

    def test_install_balance_without_edu_is_never_negative(self):
        """services.py:2170 used to compute installmentDebt - studentLoanBalance."""
        data = _user_143895_data()
        data[38] = 5000    # soft-pull regime: already net of student
        data[39] = 5000
        data[46] = 17506
        with _mock_user_financial_status_db_dependencies():
            u = UserFinancialStatus(data)
        self.assertEqual(u.install_balance_without_edu, 5000.0)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_student_loan_consolidation -v 2`

Expected: FAIL — `TypeError: __init__() got an unexpected keyword argument 'consolidate_student_loans'`, and `test_excluded_by_default_keeps_the_offer_intact` fails on `non_mortgage_balance` being 689990.0 rather than 125889.0.

- [ ] **Step 3: Add the constructor keyword**

In `sales_app/services.py`, change the `__init__` signature at line 1932-1940 to:

```python
    def __init__(
        self,
        data,
        bankcard_balance=None,
        second_mortgage_balance=None,
        second_mortgage_monthly_payment=None,
        second_mortgage_current_rate=None,
        second_mortgage_term_length=None,
        consolidate_student_loans=False,
    ):
```

And in the docstring's `Args:` block, after the `second_mortgage_*` entry, add:

```
            consolidate_student_loans: whether the rep opted this client's
                student loans into the consolidation. Defaults False -- a
                recorded student loan is not one the client wants refinanced.
```

- [ ] **Step 4: Store the flag and expose it**

Immediately after `_bankcard_balance = _to_float(bankcard_balance)` (line 1963), add:

```python
        self.consolidate_student_loans = bool(consolidate_student_loans)
```

Then in the `self.financial_data = {...}` dict (ends line 2078), add one entry after `"studentLoanPayment": data[47],`:

```python
            "consolidateStudentLoans": bool(consolidate_student_loans),
```

- [ ] **Step 5: Fix the negative subtraction at line 2170-2172**

Replace:

```python
        self.install_balance_without_edu = self.financial_data.get(
            "installmentDebt"
        ) - self.financial_data.get("studentLoanBalance")
```

with:

```python
        self.install_balance_without_edu = installment_debt_excluding_student(
            self.financial_data
        )
```

- [ ] **Step 6: Gate the balance at line 2201-2212**

Replace:

```python
        self.non_mortgage_balance = total_non_mortgage(
            data[22],  # Database Non Mortgage Balance
            data[34],  # Credit card balance
            data[39],  # Installment balance Student debt
            data[43],  # Auto loan
            data[46],  # Student Loan balance
        )
        # Soft-pull student loans are a portal category; include them in non-mortgage totals
        # (same as soft_pull.html household summary). They remain excluded from book line items.
        self.non_mortgage_balance = float(self.non_mortgage_balance or 0) + float(
            self.financial_data.get("studentLoanBalance") or 0
        )
```

with:

```python
        self.non_mortgage_balance = total_non_mortgage(
            data[22],  # Database Non Mortgage Balance
            data[34],  # Credit card balance
            data[39],  # Installment balance Student debt
            data[43],  # Auto loan
            data[46],  # Student Loan balance
        )
        # Student loans join the payoff only when the rep opted in. Rolling a
        # large student balance into the mortgage can push the loan past the
        # home value, which both strands debt as leftover and prices the loan
        # at the worst LTV tier. Keep this in step with _sort_nmb_subquery.
        _student_balance, _student_payment = student_loan_consolidation(
            self.financial_data, self.consolidate_student_loans
        )
        self.non_mortgage_balance = (
            float(self.non_mortgage_balance or 0) + _student_balance
        )
```

- [ ] **Step 7: Gate the payment at line 2236-2238**

Replace:

```python
        self.total_non_mortgage_payment = float(self.total_non_mortgage_payment or 0) + float(
            self.financial_data.get("studentLoanPayment") or 0
        )
```

with:

```python
        self.total_non_mortgage_payment = (
            float(self.total_non_mortgage_payment or 0) + _student_payment
        )
```

`_student_payment` is bound in Step 6, which runs earlier in the same method.

- [ ] **Step 8: Run the tests to verify they pass**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_student_loan_consolidation -v 2`

Expected: `Ran 14 tests` / `OK`

- [ ] **Step 9: Run the full services suite for regressions**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_services -v 2`

Expected: `OK`. If a test fails asserting a savings figure for a fixture with `data[46] > 0`, that test encoded the old behavior — update its expectation and note the change in the commit message. Do not add `consolidate_student_loans=True` to make it pass unless the fixture is genuinely about an opted-in client.

- [ ] **Step 10: Commit**

```bash
git add sales_app/services.py sales_app/tests/test_student_loan_consolidation.py
git commit -m "fix(savings): exclude student loans from consolidation by default"
```

---

## Task 5: Pass the flag from the database

**Files:**
- Modify: `sales_app/views.py:1589-1603` (`_user_financial_status_named_fields`)

- [ ] **Step 1: Add the field to the named-field helper**

In `sales_app/views.py`, add one entry to the dict returned by `_user_financial_status_named_fields`, after the `second_mortgage_term_length` entry:

```python
        "consolidate_student_loans": getattr(
            financial_status, "consolidate_student_loans", False
        ),
```

This routes the flag by name rather than through positional `data[]`, which is the same escape hatch `_named_or_positional` exists for. The `getattr` default keeps hand-built test arrays and any row read before the migration working.

- [ ] **Step 2: Verify it reaches the calculation**

`get_user_financial_data` already splats this dict into `UserFinancialStatus(...)` at `views.py:1638-1641`, and `compute_cached_monthly_savings_decimal` reaches the same constructor via `get_user_financial_data_from_objects`. No other call sites need changing.

Confirm both paths pass the kwarg:

Run: `./.venv/Scripts/python.exe -c "import ast,sys; src=open('sales_app/views.py',encoding='utf-8').read(); print('consolidate_student_loans' in src)"`

Expected: `True`

- [ ] **Step 3: Run the endpoint suite**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_endpoint -v 2`

Expected: `OK`

- [ ] **Step 4: Commit**

```bash
git add sales_app/views.py
git commit -m "feat(views): pass consolidate_student_loans into the calculation"
```

---

## Task 6: Make the list sort agree with the detail page

**Files:**
- Modify: `sales_app/views.py:47` (import), `:1275-1308` (`_sort_nmb_subquery`)
- Modify: `sales_app/tests/test_student_loan_consolidation.py`

- [ ] **Step 1: Write the failing parity test**

Append to `sales_app/tests/test_student_loan_consolidation.py`. This one needs the database, so it uses `TestCase`, not `SimpleTestCase` — add `from django.test import TestCase` to the imports at the top of the file, plus:

```python
from decimal import Decimal

from sales_app.models import FinancialStatus, Users
from sales_app.views import _sort_nmb_subquery, _user_financial_status_named_fields
```

Then append:

```python
class TestSortAnnotationMatchesCalculation(TestCase):
    """The list sort and the detail page must compute one non-mortgage balance.

    They disagreed from 2026-07-16 (006643b9) until this change: the annotation
    subtracted the student balance while services.py added it.
    """

    # (label, installment_debt, wo_student, student, nmh, consolidate)
    CASES = [
        ("legacy excluded", 564101, 0, 564101, 694506, False),
        ("legacy included", 564101, 0, 564101, 694506, True),
        ("soft-pull excluded", 5000, 5000, 17506, 130000, False),
        ("soft-pull included", 5000, 5000, 17506, 130000, True),
        ("no nmh excluded", 20000, 5000, 15000, 0, False),
        ("no nmh included", 20000, 5000, 15000, 0, True),
        ("no student loan", 20000, 20000, 0, 145889, False),
        # The two populations where wo_student is NOT a usable net figure. Without
        # these the matrix certifies a parity it never tested: every case above has
        # either wo_student > 0 or installment_debt - student == 0, so both surfaces
        # agree by accident rather than because they implement the same rule.
        ("null wo_student", 20000, 0, 0, 0, False),        # 44 production rows
        ("negative wo_student", 5000, -12506, 17506, 0, False),  # 323 production rows
    ]

    def _make(self, installment, wo_student, student, nmh, consolidate):
        user = Users.objects.create(
            first_name="Parity", last_name="Case", email="parity@example.com"
        )
        fs = FinancialStatus.objects.create(
            user=user,
            created_at="2026-07-28",
            home_market_value=Decimal("808000.00"),
            resolving_debt=Decimal("94153.00"),
            installment_debt=Decimal(installment),
            installment_debt_wo_student_loan=Decimal(wo_student),
            auto_loan_total_balance=Decimal("31736.00"),
            student_loan_balance=Decimal(student),
            student_loan_payment=Decimal("214.00"),
            non_mortgage_heloc_balances=Decimal(nmh),
            mortgage_overall_balance=Decimal("201813.00"),
            consolidate_student_loans=consolidate,
        )
        return user, fs

    def test_annotation_matches_services_for_every_regime(self):
        for label, installment, wo, student, nmh, consolidate in self.CASES:
            with self.subTest(case=label):
                user, fs = self._make(installment, wo, student, nmh, consolidate)

                # The views-layer wiring is otherwise untested end to end: every
                # other test constructs UserFinancialStatus with the keyword
                # already known. A typo in the getattr attribute string would
                # return False forever and look exactly like "not yet migrated".
                self.assertEqual(
                    _user_financial_status_named_fields(fs)["consolidate_student_loans"],
                    consolidate,
                )

                annotated = (
                    Users.objects.filter(pk=user.pk)
                    .annotate(nmb=_sort_nmb_subquery())
                    .values_list("nmb", flat=True)[0]
                )

                data = _user_143895_data()
                data[22] = nmh
                data[38] = installment
                data[39] = wo
                data[46] = student
                with _mock_user_financial_status_db_dependencies():
                    u = UserFinancialStatus(
                        data, consolidate_student_loans=consolidate
                    )

                self.assertAlmostEqual(
                    float(annotated),
                    float(u.non_mortgage_balance),
                    places=2,
                    msg=f"{label}: sort says {annotated}, detail says {u.non_mortgage_balance}",
                )

    def test_annotation_never_goes_negative(self):
        """398 production rows would go negative under the old subtraction."""
        user, _ = self._make(5000, 5000, 90000, 0, False)
        annotated = (
            Users.objects.filter(pk=user.pk)
            .annotate(nmb=_sort_nmb_subquery())
            .values_list("nmb", flat=True)[0]
        )
        self.assertGreaterEqual(float(annotated), 0.0)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_student_loan_consolidation.TestSortAnnotationMatchesCalculation -v 2`

Expected: FAIL on the first subTest — the annotation subtracts the student balance while `services.py` now adds it only when opted in, so `legacy excluded` reports a different number from the detail page.

- [ ] **Step 3: Add the `Greatest` import**

In `sales_app/views.py`, change line 47 from:

```python
from django.db.models.functions import Concat, Coalesce, Least
```

to:

```python
from django.db.models.functions import Concat, Coalesce, Least, Greatest
```

- [ ] **Step 4: Rewrite the annotation**

Replace the body of `_sort_nmb_subquery` (`views.py:1275-1308`) with:

```python
def _sort_nmb_subquery():
    """
    Non-mortgage balance matching services.total_non_mortgage() plus the student
    consolidation rule, on the latest financial_status row per user (by
    created_at). Pure SQL -- sortable at scale.

    Must stay in step with UserFinancialStatus (services.py:2201-2212). The two
    disagreed from 2026-07-16 until 2026-07-28; TestSortAnnotationMatchesCalculation
    pins them together.
    """
    from .models import FinancialStatus

    Z = Value(Decimal("0"), output_field=DecimalField(max_digits=15, decimal_places=2))

    # installment net of student loans, in both data regimes, never negative.
    # Mirrors services.installment_debt_excluding_student.
    installment_net = Case(
        When(
            installment_debt_wo_student_loan__gt=0,
            then=F("installment_debt_wo_student_loan"),
        ),
        default=Greatest(
            Coalesce(F("installment_debt"), Z) - Coalesce(F("student_loan_balance"), Z),
            Z,
        ),
        output_field=DecimalField(max_digits=15, decimal_places=2),
    )

    # services.total_non_mortgage passes database_non_mortgage RAW -- the student
    # subtraction at services.py:473 is commented out. Do not subtract it here.
    core = (
        Coalesce(F("resolving_debt"), Z)
        + installment_net
        + Coalesce(F("auto_loan_total_balance"), Z)
    )
    nmb_expr = Case(
        When(
            Q(non_mortgage_heloc_balances__isnull=True)
            | Q(non_mortgage_heloc_balances=0),
            then=core,
        ),
        default=Least(Coalesce(F("non_mortgage_heloc_balances"), Z), core),
        output_field=DecimalField(max_digits=15, decimal_places=2),
    )

    # Student loans join the balance only when the rep opted in.
    student_expr = Case(
        When(consolidate_student_loans=True, then=Coalesce(F("student_loan_balance"), Z)),
        default=Z,
        output_field=DecimalField(max_digits=15, decimal_places=2),
    )

    return Subquery(
        FinancialStatus.objects.filter(user_id=OuterRef("pk"))
        .annotate(_nmb=nmb_expr + student_expr)
        .order_by("-created_at")
        .values("_nmb")[:1]
    )
```

- [ ] **Step 5: Run the test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_student_loan_consolidation -v 2`

Expected: `OK`, all subTests included.

- [ ] **Step 6: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_student_loan_consolidation.py
git commit -m "fix(sort): make the client-list non-mortgage balance match the detail page"
```

---

## Task 7: Sync the flag from soft-pull Save

**Files:**
- Modify: `sales_app/views.py:6119-6120` (inside `update_financial_status_from_soft_pull`)
- Modify: `sales_app/tests/test_soft_pull_update.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_soft_pull_update.py`, inside the existing test class that covers `update_financial_status_from_soft_pull` (follow the `_create_financial_status(**kwargs)` helper already in that file):

```python
    def test_ticked_student_loan_sets_the_consolidation_flag(self):
        fs = self._create_financial_status(consolidate_student_loans=False)
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category="student_loan",
            balance_amount=Decimal("17506.00"),
            payment_amount=Decimal("213.00"),
            flag_for_including=True,
        )
        update_financial_status_from_soft_pull(
            self.user.user_id,
            fs.financial_status_id,
            touched_categories={"student_loan"},
        )
        fs.refresh_from_db()
        self.assertTrue(fs.consolidate_student_loans)

    def test_unticked_student_loan_clears_the_consolidation_flag(self):
        fs = self._create_financial_status(consolidate_student_loans=True)
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category="student_loan",
            balance_amount=Decimal("17506.00"),
            payment_amount=Decimal("213.00"),
            flag_for_including=False,
        )
        update_financial_status_from_soft_pull(
            self.user.user_id,
            fs.financial_status_id,
            touched_categories={"student_loan"},
        )
        fs.refresh_from_db()
        self.assertFalse(fs.consolidate_student_loans)
        # The balance is still recorded -- excluded never means "does not exist".
        self.assertEqual(fs.student_loan_balance, Decimal("17506.00"))

    def test_untouched_student_category_preserves_the_rep_decision(self):
        """A pull that returns no student data must not undo a rep's opt-in."""
        fs = self._create_financial_status(consolidate_student_loans=True)
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category="revolving",
            balance_amount=Decimal("5000.00"),
            payment_amount=Decimal("150.00"),
            flag_for_including=True,
        )
        update_financial_status_from_soft_pull(
            self.user.user_id,
            fs.financial_status_id,
            touched_categories={"revolving"},
        )
        fs.refresh_from_db()
        self.assertTrue(fs.consolidate_student_loans)

    def test_removing_every_student_row_clears_the_flag(self):
        """A rep deleting all student rows must not leave the opt-in stranded.

        Distinct from the unticked case: .exists() is False because there are no
        rows at all, not because the rows present are unticked.
        """
        fs = self._create_financial_status(consolidate_student_loans=True)
        update_financial_status_from_soft_pull(
            self.user.user_id,
            fs.financial_status_id,
            touched_categories={"student_loan"},
        )
        fs.refresh_from_db()
        self.assertFalse(fs.consolidate_student_loans)

    def test_legacy_caller_with_no_touched_categories_recomputes(self):
        """touched_categories=None is the pre-safeguard full-recompute path.

        Direct/older callers pass None (views.py:6008 docstring). That branch of
        the guard is otherwise unexercised, so a change to the condition could
        drop it silently.
        """
        fs = self._create_financial_status(consolidate_student_loans=False)
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category="student_loan",
            balance_amount=Decimal("17506.00"),
            payment_amount=Decimal("213.00"),
            flag_for_including=True,
        )
        update_financial_status_from_soft_pull(
            self.user.user_id, fs.financial_status_id
        )
        fs.refresh_from_db()
        self.assertTrue(fs.consolidate_student_loans)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_soft_pull_update -v 2`

Expected: the five new tests FAIL (`consolidate_student_loans` is never written, so the ticked cases stay `False` and the unticked/cleared cases stay `True`). The 5 known pre-existing failures are also present — count them, you should see 10 failures total.

Note `test_untouched_student_category_preserves_the_rep_decision` may *pass* before the implementation lands, since it asserts the flag is unchanged and nothing writes it yet. That is expected — it is a guard against the implementation being too eager, not a red-first test. Say so in your report rather than treating it as a problem.

- [ ] **Step 3: Write the implementation**

In `sales_app/views.py`, immediately after line 6120 (`financial_status.student_loan_payment = totals['student_loan_payment']`) and before `financial_status.save()`:

```python
        # The rep's include/exclude decision, mirrored onto FinancialStatus so the
        # calculation can honor it for clients with no soft-pull rows at all.
        # Guarded the same way as _preserve_absent: a save that did not act on
        # student loans must not undo a decision the rep made earlier.
        if touched_categories is None or 'student_loan' in touched_categories:
            financial_status.consolidate_student_loans = soft_pull_entries.filter(
                category='student_loan', flag_for_including=True
            ).exists()
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_soft_pull_update -v 2`

Expected: the 3 new tests PASS. Exactly the 5 known pre-existing failures remain. If you see 6+, stop and investigate.

- [ ] **Step 5: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_soft_pull_update.py
git commit -m "feat(soft-pull): sync consolidate_student_loans from the student ticks"
```

---

## Task 8: Rep-facing checkbox

**Files:**
- Modify: `templates/user_edit.html:365-372`
- Modify: `sales_app/views.py:3540-3548` (field mapping) and `:3620-3631` (post-loop handling)
- Modify: `sales_app/forms.py:93-95` (widget list)

- [ ] **Step 1: Add the checkbox to the template**

In `templates/user_edit.html`, after the "Total Student Loan Monthly Payment" block (ends line 372) and before `{% endif %}` on line 373:

```html
                                <div class="col-md-4 mb-3">
                                    <p class="detail-item-title text-capitalize mb-1">Roll Student Loans Into New Loan</p>
                                    <input type="hidden" name="consolidate_student_loans_present" value="1">
                                    <div class="form-check mt-2">
                                        <input type="checkbox" class="form-check-input" id="consolidate_student_loans"
                                               name="consolidate_student_loans"
                                               {% if user.financialstatus_set.first.consolidate_student_loans %}checked{% endif %}>
                                        <label class="form-check-label" for="consolidate_student_loans">
                                            Off by default. Ticking adds the student balance to the debt the new loan pays off.
                                        </label>
                                    </div>
                                </div>
```

The hidden `consolidate_student_loans_present` marker matters: an unchecked checkbox posts **nothing**, so without it there is no way to distinguish "rep unticked it" from "this form did not include the field".

- [ ] **Step 2: Handle the boolean in the POST extractor**

In `sales_app/views.py`, after the `total_balances_with_mortgage` block (ends line 3629) and before `return financial_data` on line 3631:

```python
    # Checkboxes post nothing when unchecked, so the hidden marker tells us the
    # form actually rendered this field. Without it a partial post would silently
    # clear a rep's opt-in.
    if post_data.get('consolidate_student_loans_present'):
        financial_data['consolidate_student_loans'] = (
            post_data.get('consolidate_student_loans') is not None
        )

    return financial_data
```

Do **not** add `consolidate_student_loans` to the `field_mapping` dict at line 3509-3548 — that loop does `if not value: continue`, which can never write `False`.

- [ ] **Step 3: Add the form widget**

In `sales_app/forms.py`, after the `'student_loan_payment'` widget entry (line 94):

```python
            'consolidate_student_loans': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
```

`FinancialStatusForm.Meta.fields` is `"__all__"` (`forms.py:55`), so the new field is already included — only the widget needs adding.

- [ ] **Step 3b: Test the three-state marker logic**

The marker is the subtlest part of this task and a browser click-through will not
distinguish its three states reliably. Add to `sales_app/tests/test_student_loan_consolidation.py`:

```python
from sales_app.views import extract_financial_status_data


class TestConsolidateStudentLoansPostHandling(SimpleTestCase):
    """An unchecked checkbox posts nothing, so absence is ambiguous without the marker."""

    def test_marker_absent_leaves_the_field_untouched(self):
        """A partial post must not silently clear a rep's opt-in."""
        result = extract_financial_status_data({})
        self.assertNotIn("consolidate_student_loans", result)

    def test_marker_present_and_box_ticked_sets_true(self):
        result = extract_financial_status_data({
            "consolidate_student_loans_present": "1",
            "consolidate_student_loans": "on",
        })
        self.assertIs(result["consolidate_student_loans"], True)

    def test_marker_present_and_box_unticked_sets_false(self):
        """The case field_mapping's `if not value: continue` could never express."""
        result = extract_financial_status_data({
            "consolidate_student_loans_present": "1",
        })
        self.assertIs(result["consolidate_student_loans"], False)
```

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_student_loan_consolidation -v 2`

Expected: the three new tests fail before Step 2's implementation and pass after.
Note `extract_financial_status_data` takes a plain dict, so no request factory or
database is needed — `SimpleTestCase` is correct.

- [ ] **Step 4: Verify by hand in a browser**

Start the dev server against the **test** database (never the default `.env`, which points at production):

```bash
DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<test-db-password>' DB_HOST=127.0.0.1 DB_PORT=5433 \
DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres DB_PASSWORD_FOR_AUTH='<test-db-password>' \
./.venv/Scripts/python.exe manage.py runserver 127.0.0.1:8000 --noreload
```

Log in as `prefitest` / `PrefiTest123!@#`, open the edit page for `user_id=154`, tick the box, save, reopen. Expected: the box stays ticked, and the savings figure on the detail page drops. Untick, save, reopen: unticked, savings recover.

`DEBUG=False` means templates are cached — restart the server after editing the template or you will test stale markup.

- [ ] **Step 5: Commit**

```bash
git add templates/user_edit.html sales_app/views.py sales_app/forms.py sales_app/tests/test_student_loan_consolidation.py
git commit -m "feat(ui): let a rep opt a client's student loans into the consolidation"
```

---

## Task 9: Full verification

**Files:** none modified

- [ ] **Step 1: Run the whole suite**

Run: `./.venv/Scripts/python.exe manage.py test sales_app`

Expected: **fully green.** Read the summary line at the end — do not skim the middle.

> **Corrected 2026-07-28.** Earlier drafts of this plan said to expect "5 known
> pre-existing failures" in `TestUpdateFinancialStatusFromSoftPull`. That is
> **wrong** and came from a 2026-07-24 note. Those failures were caused by the
> test database lacking tables for `managed = False` models, which was fixed on
> 2026-07-27 by creating them directly. The real baseline is zero failures.
> Do not accept any failure as expected noise.

Two practical notes, both learned the hard way:

- The suite is **slow and CPU-bound** — well over 15 minutes of wall clock at
  ~100% of a core. An output file that appears frozen is not a hung process;
  Python block-buffers stdout when redirected. Check progress with the process's
  CPU time, not the file size.
- **Do not pipe the run** through `tail`, `head`, or PowerShell `Select-Object`.
  Those buffer everything until the process exits, so you get nothing at all
  until the end and lose the ability to watch progress.

- [ ] **Step 2: Clean up test-DB scratch rows**

The parity test creates `Users` and `FinancialStatus` rows in `isa_test_db`, which `keepdb=True` preserves between runs. `TestCase` wraps each test in a rolled-back transaction so they should not persist — confirm:

```bash
DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<test-db-password>' DB_HOST=127.0.0.1 DB_PORT=5433 \
DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres DB_PASSWORD_FOR_AUTH='<test-db-password>' \
./.venv/Scripts/python.exe manage.py shell -c \
"from sales_app.models import Users; print(Users.objects.filter(email='parity@example.com').count())"
```

Expected: `0`. If not, delete them — leftover rows break later suite runs.

- [ ] **Step 3: Confirm the diff is only what this plan touched**

Run: `git diff main --stat`

Expected exactly these files: `sales_app/migrations/0016_consolidate_student_loans.py`, `sales_app/models.py`, `sales_app/services.py`, `sales_app/views.py`, `sales_app/forms.py`, `templates/user_edit.html`, `sales_app/tests/test_student_loan_consolidation.py`, `sales_app/tests/test_soft_pull_update.py`, and the spec doc.

- [ ] **Step 4: Open the PR**

```bash
git push -u origin fix/student-loan-consolidation-default
gh pr create --base main --title "fix(savings): student loans excluded from consolidation by default" --body "$(cat <<'EOF'
`services.py:2210-2212` rolled every client's student loan into the debt the new loan pays off. On production user 143895 a $564,101 student balance pushes the payoff past the home value, capping the loan at 100% LTV and pricing it at 8.5% — turning +$4,286/mo of savings into −$137.50.

Adds `financial_status.consolidate_student_loans` (default false), routes the balance and payment through one helper shared with the client-list sort annotation, and fixes the `installment_debt − student_loan_balance` negative subtraction affecting 398 production rows.

Spec: `docs/superpowers/specs/2026-07-28-student-loan-consolidation-default-design.md`

## Deploy gates
- [ ] Apply migration 0016 to prod BEFORE deploying code (see the rollout section in the spec)
- [ ] Run the `precompute_savings` backfill for the 63,352 affected clients AFTER deploy
- [ ] Tell the sales floor before the backfill lands — savings figures move for those clients

🤖 Generated with [Claude Code](https://claude.com/claude-code)
EOF
)"
```

---

## Task 10: Production rollout

**Do not start until the PR is approved and merged to `main`.** These steps touch the live database and the live environment.

- [ ] **Step 1: Snapshot production**

```bash
aws rds create-db-snapshot --db-instance-identifier goodloan-db-prod-1 \
  --db-snapshot-identifier goodloan-preconsolidate-20260728 --region us-east-1
aws rds wait db-snapshot-available \
  --db-snapshot-identifier goodloan-preconsolidate-20260728 --region us-east-1
```

- [ ] **Step 2: Apply migration 0016 to production**

The `AuthRouter` no-ops sales_app DDL on `default` but still *records* the migration as applied, which corrupts migration state. Create a throwaway repo-root `prod_migrate_norouter.py`:

```python
from sales_app.settings import *  # noqa: F401,F403

DATABASE_ROUTERS = []
```

Then:

```bash
./.venv/Scripts/python.exe manage.py migrate sales_app 0016 --settings=prod_migrate_norouter
```

A trailing `django_content_type does not exist` error is benign — the schema has already committed.

- [ ] **Step 3: Verify by read-only SQL, not the migrate runner**

```bash
./.venv/Scripts/python.exe manage.py shell -c \
"from django.db import connection; c=connection.cursor(); c.execute(\"SELECT column_name, column_default, is_nullable FROM information_schema.columns WHERE table_name='financial_status' AND column_name='consolidate_student_loans'\"); print(c.fetchall()); c.execute('SELECT count(*) FROM financial_status WHERE consolidate_student_loans'); print('opted in:', c.fetchone()[0])"
```

Expected: `[('consolidate_student_loans', 'false', 'NO')]` and `opted in: 0`.

Then delete `prod_migrate_norouter.py`.

- [ ] **Step 4: Deploy**

```bash
gh pr create --base beanstalk --head main --title "deploy: student loan consolidation default" --body "Deploys #<PR number from Task 9>."
```

Merge it. `beanstalk` is the only branch CI/CD deploys from.

- [ ] **Step 5: Verify the deploy actually succeeded**

```bash
aws elasticbeanstalk describe-environments --environment-names goodloan-env5 \
  --region us-east-1 --query "Environments[0].[VersionLabel,Health,Status]"
```

Expected: a new `app-*` version label, `Green`, `Ready`.

**Do not trust `gh run watch --exit-status`** — on 2026-07-27 it returned 0 for a run whose `deploy` job had failed.

- [ ] **Step 5b: Confirm the sort index exists before announcing**

`_sort_nmb_subquery` is a correlated subquery evaluated once per user, and
`high_non_mortgage` sorts on it (`views.py:1457`), so Postgres evaluates it for
all 225,462 rows before it can paginate. It wants an index on
`financial_status(user_id, created_at DESC)`. The Task 6 rewrite did not change
plan shape — every new expression sits in the subquery's SELECT list, never in
`WHERE` or `ORDER BY` — but the announcement will drive reps to that sort, so
confirm the index is present first:

```bash
./.venv/Scripts/python.exe manage.py shell -c \
"from django.db import connection; c=connection.cursor(); c.execute(\"SELECT indexname, indexdef FROM pg_indexes WHERE tablename='financial_status'\"); [print(r) for r in c.fetchall()]"
```

Remember the DB_* override prefix if you run this against anything but prod
intentionally — unprefixed, this reads production, which is what you want here.

- [ ] **Step 6: Export the backfill id list**

```bash
./.venv/Scripts/python.exe manage.py shell -c \
"import csv; from django.db import connection; c=connection.cursor(); c.execute('SELECT DISTINCT user_id FROM financial_status WHERE student_loan_balance > 0'); rows=c.fetchall(); w=csv.writer(open('student_loan_clients.csv','w',newline='')); w.writerow(['user_id']); w.writerows(rows); print(len(rows))"
```

Expected: roughly `63352`.

- [ ] **Step 7: Run the backfill**

```bash
./.venv/Scripts/python.exe manage.py precompute_savings \
  --input-csv student_loan_clients.csv --user-id-column user_id --batch-size 1000
```

- [ ] **Step 8: Spot-check user 143895**

```bash
./.venv/Scripts/python.exe manage.py shell -c \
"from sales_app.models import Users; from sales_app.views import get_user_financial_data; fs=Users.objects.get(pk=143895).financialstatus_set.first(); print('cached:', fs.cached_monthly_savings); print('live:', get_user_financial_data(143895)['calculated_data']['calculatedData']['totalMonthlySavingsWithTaxes'])"
```

Expected: both roughly **+4286**, and agreeing with each other. Before this change they read `4315.14` and `−137.51`.

- [ ] **Step 9: Delete the snapshot once prod is trusted**

Leave `goodloan-preconsolidate-20260728` in place for at least a week.

---

## Notes for whoever picks this up

- **Announce the change before Step 7.** 63,352 clients' savings figures move. That is the intended correction, but a rep who watches a number change mid-call will file it as a bug.
- **Out of scope, each needs its own ticket:** the `proportional_leftover_payment` allocation (overstates the leftover payment by ~$884/mo for 143895); the display surfaces (`pdf_book`, `one_pagers`, `rebuttals`, client email) that still print `financialData.installmentDebt` including student loans for 28,305 clients; and whether 143895's $564,101 balance against a $214/mo payment is real data or a bad import.
