# Student Loans Default To Excluded — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Pre-Fi pull imports student loans unticked, so they are recorded against the client but not rolled into the debt consolidation until a rep ticks them.

**Architecture:** Three independent changes. `mapping.py` stops ticking student rows on import. `calculate_soft_pull_totals` learns that a student loan is recorded whether or not it is ticked — without this, an unticked student loan is zeroed out of `FinancialStatus` on Save. `soft_pull.html` remembers a rep's tick by `client_token` so a re-pull does not silently undo it.

**Tech Stack:** Django 4 / Python 3.11, Postgres, vanilla JS + Bootstrap 4 templates. Tests are Django `TestCase`/`SimpleTestCase` run through `manage.py test`.

**Spec:** `docs/superpowers/specs/2026-07-27-student-loan-default-excluded-design.md`

---

## Background you need before starting

`SoftPullEntry.flag_for_including` is the "tick" — it decides whether a debt is rolled into the consolidation. Every category already has an accordion in the soft-pull page with included and excluded sections, an eye-toggle, and per-row checkboxes. **None of that needs building.** The only reason student loans arrive ticked is that `mapping.py` sets `flag_for_including: balance > 0` for every category alike.

The trap: `calculate_soft_pull_totals` currently sums **included rows only**, and its output is written straight onto `FinancialStatus`. Flip the import default without Task 2 and every Save zeroes `student_loan_balance` for clients who have a student loan. Task 2 is not optional polish — do not ship Task 1 without it.

Run tests with:

```bash
./.venv/Scripts/python.exe manage.py test <dotted.path> -v 2
```

The test DB is `isa_test_db` on port **5433**; `DB_*_FOR_TEST` keys are already in `.env`, so the command above just works.

---

## File Structure

| File | Change | Responsibility |
|---|---|---|
| `sales_app/utils/prefi/mapping.py` | Modify `_row_from_tradeline` (~line 248) | Decides the import-time tick |
| `sales_app/views.py` | Modify `calculate_soft_pull_totals` (line 5848) | Decides what reaches `FinancialStatus` |
| `templates/soft_pull.html` | Modify `insertPrefiRows` (line 3360) | Preserves a rep's tick across re-pulls |
| `sales_app/tests/test_prefi_mapping.py` | Add tests | Guards the import default |
| `sales_app/tests/test_soft_pull_update.py` | Add tests | Guards the totals split and the wipe regression |

No new files, no migration — `student_loan` and `flag_for_including` already exist on the model.

---

### Task 1: Student loans import unticked

**Files:**
- Modify: `sales_app/utils/prefi/mapping.py:236-251` (`_row_from_tradeline`)
- Test: `sales_app/tests/test_prefi_mapping.py`

- [ ] **Step 1: Write the failing tests**

Add these to the class that already does `self.rows = tradelines_to_rows(tradelines, user_id=42)` and builds `self.by_lender` (the class containing `test_student_loan_keeps_its_own_category`, around line 143):

```python
    def test_student_loan_imports_unticked(self):
        """Student loans are recorded but not consolidated until a rep ticks them."""
        row = self.by_lender["DEPT OF EDUCATION"]
        # Guard the premise: a zero balance would make this False anyway.
        self.assertGreater(row["balance_amount"], 0)
        self.assertFalse(row["flag_for_including"])

    def test_other_categories_still_import_ticked(self):
        """Only student loans change; everything else keeps balance > 0."""
        self.assertTrue(self.by_lender["EXAMPLE AUTO FINANCE"]["flag_for_including"])
        self.assertTrue(self.by_lender["EXAMPLE CARD SERVICES"]["flag_for_including"])
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_mapping -v 2
```

Expected: `test_student_loan_imports_unticked` FAILS with `True is not false`. `test_other_categories_still_import_ticked` PASSES already (it documents behaviour we must not break).

- [ ] **Step 3: Make the change**

In `_row_from_tradeline`, replace this line:

```python
        "flag_for_including": balance > 0,
```

with:

```python
        # Student loans import unticked: recorded against the client, but not
        # rolled into the consolidation until a rep deliberately ticks them.
        "flag_for_including": balance > 0 and category != "student_loan",
```

`category` is already a parameter of `_row_from_tradeline`, so nothing else changes. Leave the identical line in the `prefi_property` block (~line 111) alone — that path is the `OpenLoans` fallback and only ever yields `mortgage`/`heloc`.

- [ ] **Step 4: Run the tests to verify they pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_mapping -v 2
```

Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/prefi/mapping.py sales_app/tests/test_prefi_mapping.py
git commit -m "feat(prefi): import student loans unticked"
```

---

### Task 2: Record student debt even when unticked

This is the task that prevents data loss. See "Background" above.

**Files:**
- Modify: `sales_app/views.py:5878-5885` (inside `calculate_soft_pull_totals`)
- Test: `sales_app/tests/test_soft_pull_update.py`

- [ ] **Step 1: Write the failing tests**

Add to `class TestCalculateSoftPullTotals`:

```python
    def test_unticked_student_loan_is_recorded_but_not_consolidated(self):
        """Excluded means 'not consolidated', never 'does not exist'."""
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.STUDENT_LOAN,
            balance_amount=Decimal("17506.00"),
            payment_amount=Decimal("213.00"),
            flag_for_including=False,
        )
        entries = SoftPullEntry.objects.filter(user_id=self.user.user_id)
        totals = calculate_soft_pull_totals(entries)

        self.assertEqual(totals["student_loan_balance"], Decimal("17506.00"))
        self.assertEqual(totals["student_loan_payment"], Decimal("213.00"))
        self.assertEqual(totals["all_balances"], 0)
        self.assertEqual(totals["monthly_payment"], 0)

    def test_ticked_student_loan_counts_everywhere(self):
        """Ticking one adds it to the consolidation aggregates too."""
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.STUDENT_LOAN,
            balance_amount=Decimal("17506.00"),
            payment_amount=Decimal("213.00"),
            flag_for_including=True,
        )
        entries = SoftPullEntry.objects.filter(user_id=self.user.user_id)
        totals = calculate_soft_pull_totals(entries)

        self.assertEqual(totals["student_loan_balance"], Decimal("17506.00"))
        self.assertEqual(totals["all_balances"], Decimal("17506.00"))
        self.assertEqual(totals["monthly_payment"], Decimal("213.00"))

    def test_unticked_non_student_row_is_still_ignored_entirely(self):
        """The new rule is student-only; other categories are unchanged."""
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            category=SoftPullEntry.Category.AUTO_LOAN,
            balance_amount=Decimal("9000.00"),
            payment_amount=Decimal("300.00"),
            flag_for_including=False,
        )
        entries = SoftPullEntry.objects.filter(user_id=self.user.user_id)
        totals = calculate_soft_pull_totals(entries)

        self.assertEqual(totals["auto_loan_total_balance"], 0)
        self.assertEqual(totals["all_balances"], 0)
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_soft_pull_update.TestCalculateSoftPullTotals -v 2
```

Expected: `test_unticked_student_loan_is_recorded_but_not_consolidated` FAILS (`student_loan_balance` is `0`, expected `17506.00`). The other two PASS.

- [ ] **Step 3: Make the change**

In `calculate_soft_pull_totals`, replace these lines:

```python
    included_entries = soft_pull_entries.filter(flag_for_including=True)
    
    for entry in included_entries:
        balance = entry.balance_amount or 0
        payment = entry.payment_amount or 0
        
        totals['all_balances'] += balance
        totals['monthly_payment'] += payment
        
        if entry.category == 'mortgage':
```

with:

```python
    for entry in soft_pull_entries:
        balance = entry.balance_amount or 0
        payment = entry.payment_amount or 0

        # A student loan is recorded whether or not the rep ticked it: unticked
        # means "not consolidated", not "does not exist". Writing 0 here would
        # zero financial_status.student_loan_balance on the next save, which the
        # touched_categories guard does NOT catch -- the category has rows, they
        # are merely unticked. Every other category contributes only when ticked.
        if not entry.flag_for_including:
            if entry.category == 'student_loan':
                totals['student_loan_balance'] += balance
                totals['student_loan_payment'] += payment
            continue

        totals['all_balances'] += balance
        totals['monthly_payment'] += payment

        if entry.category == 'mortgage':
```

Everything below `if entry.category == 'mortgage':` stays exactly as it is. The `if not soft_pull_entries: return totals` guard above also stays.

- [ ] **Step 4: Run the whole file to verify nothing regressed**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_soft_pull_update -v 2
```

Expected: the three new `TestCalculateSoftPullTotals` tests PASS, and the pre-existing ones in that class still PASS — in particular `test_no_flagged_entries_returns_all_zeros`, which uses MORTGAGE and REVOLVING rows and must stay all-zero.

Note: the 5 tests in `TestUpdateFinancialStatusFromSoftPull` fail on the local minimal DB **before any of your changes** — the `financial_status_refresh_cached_savings` post_save signal errors there. Confirm they fail identically on a clean checkout before blaming yourself; CI has the full DB.

- [ ] **Step 5: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_soft_pull_update.py
git commit -m "fix(soft-pull): record student debt even when it is not consolidated"
```

---

### Task 3: Regression test — Save must not zero `student_loan_balance`

Task 2 makes this pass. This task pins the behaviour so nobody reintroduces the wipe.

**Files:**
- Test: `sales_app/tests/test_soft_pull_update.py` (`class TestUpdateFinancialStatusFromSoftPull`)

- [ ] **Step 1: Write the test**

Add to `class TestUpdateFinancialStatusFromSoftPull`:

```python
    def test_unticked_student_loan_is_not_zeroed_on_save(self):
        """Regression: an unticked student loan must survive a save.

        The touched_categories guard does not protect this case -- the category
        HAS rows, they are just unticked -- so the protection has to come from
        calculate_soft_pull_totals recording student debt regardless of the tick.
        """
        fs = self._create_financial_status(
            student_loan_balance=Decimal("17506.00"),
            student_loan_payment=Decimal("213.00"),
        )
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=fs.financial_status_id,
            category=SoftPullEntry.Category.STUDENT_LOAN,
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
        self.assertEqual(fs.student_loan_balance, Decimal("17506.00"))
        self.assertEqual(fs.student_loan_payment, Decimal("213.00"))
```

`_create_financial_status(**kwargs)` does `defaults.update(kwargs)` before creating, so passing `student_loan_balance` and `student_loan_payment` as above overrides the defaults correctly — no change to the helper needed.

- [ ] **Step 2: Run the test**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_soft_pull_update.TestUpdateFinancialStatusFromSoftPull.test_unticked_student_loan_is_not_zeroed_on_save -v 2
```

Expected on the local minimal DB: it may ERROR on the `financial_status_refresh_cached_savings` signal like its 5 siblings. That is environmental, not your change.

To verify locally anyway, run it with the signal disconnected inside a rolled-back transaction:

```python
# scratchpad script, not committed. The receiver lives in sales_app/signals.py:12,
# NOT in models.py.
from django.db.models.signals import post_save
from sales_app.models import FinancialStatus
from sales_app.signals import financial_status_refresh_cached_savings

post_save.disconnect(financial_status_refresh_cached_savings, sender=FinancialStatus)
```

Then build the fixture and call `update_financial_status_from_soft_pull` inside a
`transaction.atomic()` block you roll back, so the test DB is left clean.

- [ ] **Step 3: Commit**

```bash
git add sales_app/tests/test_soft_pull_update.py
git commit -m "test(soft-pull): pin that an unticked student loan survives a save"
```

---

### Task 4: Preserve the rep's tick across re-pulls

A re-pull removes the client's saved rows in every category Pre-Fi returned, then inserts fresh ones. Without this task, a student loan a rep ticked comes back unticked and the totals silently drop.

**Files:**
- Modify: `templates/soft_pull.html:3360-3405` (`insertPrefiRows`)

- [ ] **Step 1: Capture the tick before the replace removes the row**

Replace this block (starts at line 3363):

```javascript
                const prefiCategories = new Set(
                    rows.map(r => r.category).filter(Boolean)
                );
                Array.from(
                    document.querySelectorAll('.entry-row[data-entry-id]:not([data-temp-id])')
                ).forEach(function(existing) {
                    const cat = existing.getAttribute('data-selected-category');
                    if (cat && prefiCategories.has(cat)) {
                        removeAccordionRow(existing);
                    }
                });
```

with:

```javascript
                const prefiCategories = new Set(
                    rows.map(r => r.category).filter(Boolean)
                );
                // A rep's include/exclude decision is theirs, not the vendor's.
                // The replace below deletes the row, so remember its tick by
                // client_token first and re-apply it to the matching pulled row.
                // Tokens we have not seen before keep the imported default,
                // which for student loans is unticked.
                const priorInclude = new Map();
                Array.from(
                    document.querySelectorAll('.entry-row[data-entry-id]:not([data-temp-id])')
                ).forEach(function(existing) {
                    const cat = existing.getAttribute('data-selected-category');
                    if (cat && prefiCategories.has(cat)) {
                        const token = existing.dataset.clientToken;
                        if (token) {
                            const box = existing.querySelector('input[type="checkbox"]');
                            priorInclude.set(token, box ? box.checked : true);
                        }
                        removeAccordionRow(existing);
                    }
                });
```

- [ ] **Step 2: Re-apply the remembered tick to the replacement row**

In the same function, inside `rows.forEach(...)`, replace this line of the `prefill` object:

```javascript
                        flag_for_including: row.flag_for_including,
```

with:

```javascript
                        flag_for_including: (row.client_token && priorInclude.has(row.client_token))
                            ? priorInclude.get(row.client_token)
                            : row.flag_for_including,
```

Leave every other `prefill` key untouched.

- [ ] **Step 3: Verify the template still compiles**

```bash
./.venv/Scripts/python.exe -c "
import os, sys
sys.path.insert(0, r'C:\Users\mamma\internal_sales_app')
os.environ.setdefault('DJANGO_SETTINGS_MODULE','sales_app.settings')
import django; django.setup()
from django.template.loader import get_template
get_template('soft_pull.html'); print('OK compiles')
"
```

Expected: `OK compiles`.

- [ ] **Step 4: Commit**

```bash
git add templates/soft_pull.html
git commit -m "fix(soft-pull): keep the rep's include choice across a re-pull"
```

---

### Task 5: Verify in a browser against a real client

Unit tests cannot cover the JS path. This is the only step that proves the feature end to end.

**Test subjects (confirmed to have Pre-Fi student-loan rows):**
- **160623** — 5 student rows, $51,850 total
- **312968** — 1 student row, $17,506 / $213

- [ ] **Step 1: Start the dev server against the test DB**

The `.env` defaults point at **production**, so the env overrides are mandatory:

```bash
DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<test-db-password>' DB_HOST=127.0.0.1 DB_PORT=5433 \
DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres DB_PASSWORD_FOR_AUTH='<test-db-password>' \
./.venv/Scripts/python.exe manage.py runserver 127.0.0.1:8000 --noreload
```

`DEBUG=False` caches templates — restart the server after any template edit or you will test stale markup.

- [ ] **Step 2: Walk the flow and confirm each point**

1. Open the client's soft-pull page and run a pull.
2. Student rows land in the **STUDENT** accordion's excluded section, header shows `+ N excluded`.
3. Payment Reduction does **not** include the student payment.
4. Tick one student row — totals rise by exactly that payment.
5. Save.
6. Query the DB: the row has `flag_for_including = true`, and `financial_status.student_loan_balance` still holds the real balance (**not 0**) — this is the wipe regression in the real system.
7. Re-pull the same client. The ticked row stays ticked; balance/payment refresh from the new pull.
8. Any student loan not seen before arrives unticked.

- [ ] **Step 3: Clean up the test DB**

Manual rows collide with the suite because `DB_NAME_FOR_TEST=isa_test_db` plus `keepdb=True` means tests run against the same database you just browsed:

```bash
DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<test-db-password>' DB_HOST=127.0.0.1 DB_PORT=5433 \
DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres DB_PASSWORD_FOR_AUTH='<test-db-password>' \
./.venv/Scripts/python.exe manage.py shell -c "
from sales_app.models import SoftPullEntry
qs = SoftPullEntry.objects.filter(user_id__in=[160623, 312968])
print('deleting', qs.count(), 'rows'); qs.delete()
"
```

Substitute the user ids you actually browsed. Skip this if you tested against a seeded local client rather than a copied-in one.

- [ ] **Step 4: Run the full Pre-Fi and soft-pull suites**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_mapping sales_app.tests.test_prefi_endpoint sales_app.tests.test_soft_pull_update -v 2
```

Expected: all pass except the 5 pre-existing `TestUpdateFinancialStatusFromSoftPull` environmental failures noted in Task 2.

- [ ] **Step 5: Commit any fixes and open the PR**

```bash
git push -u origin feat/student-loan-default-excluded
gh pr create --repo goodloan-ai/internal_sales_app --base main \
  --title "feat(soft-pull): student loans default to excluded"
```

Deploying needs a second step — merge `main` into `beanstalk`, the only branch CI/CD deploys from.

---

## Notes for whoever executes this

- **Do not ship Task 1 without Task 2.** Alone, Task 1 zeroes `student_loan_balance` for every client with a student loan on their next Save.
- **Do not backfill the 7 existing student rows.** Out of scope by decision; they stay ticked until someone re-pulls those clients (160623, 312968, 133660).
- **Do not touch `installment_debt_wo_student_loan`.** It is already correct — `student_loan` is its own category and never lands in installment totals.
- `client_token` is stable across re-pulls by construction, which is what makes the Task 4 match reliable. If a token were unstable, the tick would be lost rather than misapplied — a safe failure.
