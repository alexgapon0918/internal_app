# FHA-Accurate Savings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the sales portal's savings calculation FHA-accurate for FHA borrowers — FHA base rate (6.75%) floor, financed UFMIP, and monthly MIP — sourced from the pipeline-computed `fha_calculations` table, with zero change for non-FHA users.

**Architecture:** Add a read-only `FhaCalculation` model over the existing `fha_calculations` table. In `UserFinancialStatus.__init__`, self-fetch the FHA row by `user_id`; when present (the FHA flag), override the base rate to the FHA rate, set the amortized loan to the financed FHA loan (`new_offered_loan_amount`), and add `monthly_mip` to the new payment. The savings formulas are unchanged — they just receive a correct new payment. The branch is gated entirely on row presence, so non-FHA users are untouched.

**Tech Stack:** Django (Python 3.11), `managed = False` models over an existing Postgres DB, `django.test` TestCase/SimpleTestCase. Work happens on branch `feat/fha-accurate-savings` (already created; the design spec is committed there).

**Reference spec:** `docs/superpowers/specs/2026-06-25-fha-accurate-savings-design.md`

---

## File Structure

| File | Change | Responsibility |
|---|---|---|
| `sales_app/models.py` | Modify (add model) | `FhaCalculation` read-only model over `fha_calculations` |
| `sales_app/services.py` | Modify | new pure helper `fha_new_monthly_payment`; FHA branch in `UserFinancialStatus.__init__`; FHA fields in output dict |
| `sales_app/tests/test_services.py` | Modify (add tests) | unit tests for the pure helper + the FHA base-rate contract |
| `scripts/run_simple_test.py` | Create (done) | dev-only: boot Django + run a no-DB test class |

Plus a dev-only test runner `scripts/run_simple_test.py` (already added) — see "Test execution" below.

No changes to `precompute_savings`, `views.py`, settings, or the pipeline. The constructor self-fetches the FHA row, so every caller (live page, precompute, mailers) is covered with no caller changes. The extra per-user lookup is a single indexed primary-key query — negligible against the existing per-user calc cost (~330 ms/user), so the spec's "no N+1" intent is met without threading an argument through three functions.

## Test execution (this environment)

`python manage.py test` is **blocked** here: the test settings require a live Postgres
test DB (`DB_*_FOR_TEST`) that is not provisioned. Therefore:
- The new tests are **`SimpleTestCase`** classes that make **no real DB queries** — pure
  functions (Task 2) and a **mocked** base-rate lookup (Task 3). DB access is mocked
  with `unittest.mock.patch`, never a live query.
- Run them with the bootstrap runner (boots Django, no test DB):
  ```
  .\.venv\Scripts\python.exe scripts\run_simple_test.py <dotted.TestClass>
  ```
  (PowerShell on Windows; the runner sets `DJANGO_SETTINGS_MODULE` itself.)
- `python manage.py check` works without a DB and is used to validate model/import changes.
- ⚠️ The runner boots the **normal** settings (prod DB config from `.env`). It is safe
  only because these tests issue no real queries — keep all DB access mocked.

---

## Task 1: Add the `FhaCalculation` read-only model

**Files:**
- Modify: `sales_app/models.py` (append a new model; file ends at line 541)

- [ ] **Step 1: Add the model**

Append to the end of `sales_app/models.py`:

```python
class FhaCalculation(models.Model):
    """Read-only view of the pipeline-owned `fha_calculations` table.

    One row per FHA borrower (the pipeline upserts keyed by user_id). Presence of
    a row IS the FHA flag used by UserFinancialStatus. Do not write to this table
    from the portal — it is maintained by the data pipeline.
    """

    user_id = models.BigIntegerField(primary_key=True)
    loan_type = models.TextField(null=True)
    county_name = models.TextField(null=True)
    county_fips = models.TextField(null=True)
    fha_limit = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    ufmip_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    monthly_mip = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    annual_mip_rate = models.DecimalField(max_digits=6, decimal_places=4, null=True)
    loan_capped = models.BooleanField(null=True)
    limit_year = models.IntegerField(null=True)
    base_loan_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    new_offered_loan_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True)

    class Meta:
        managed = False
        db_table = "fha_calculations"

    def __str__(self):
        return f"FhaCalculation user={self.user_id} loan_type={self.loan_type}"
```

- [ ] **Step 2: Verify it imports (Django check)**

Run: `python manage.py check`
Expected: `System check identified no issues` (0 silenced). This confirms the model is syntactically valid and Django accepts the `managed = False` mapping. (No migration is created or needed — `managed = False`.)

- [ ] **Step 3: Commit**

```bash
git add sales_app/models.py
git commit -m "feat(fha): add read-only FhaCalculation model over fha_calculations"
```

---

## Task 2: Pure helper `fha_new_monthly_payment` (TDD)

The only genuinely new math is "monthly MIP is added on top of the amortized P&I and is not amortized." Implement it as a small pure function next to the other payment functions, matching this repo's pattern of testing pure functions directly.

**Files:**
- Modify: `sales_app/services.py` (add function after `calculate_payment_without_escrow`, which ends at line 795)
- Test: `sales_app/tests/test_services.py`

- [ ] **Step 1: Write the failing tests**

Add to `sales_app/tests/test_services.py`. First add `fha_new_monthly_payment` to the existing `from sales_app.services import (...)` block, then append this test class at the end of the file:

```python
from sales_app.services import (
    fha_new_monthly_payment,  # add this name to the existing services import block
)


class TestFhaNewMonthlyPayment(SimpleTestCase):
    """MIP is added on top of amortized P&I and is not amortized (pipeline parity)."""

    def test_adds_monthly_mip_to_amortized_payment(self):
        result = fha_new_monthly_payment(amortized_payment=1973.93, monthly_mip=124.63)
        self.assertAlmostEqual(result, 2098.56, places=2)

    def test_zero_mip_is_just_the_amortized_payment(self):
        result = fha_new_monthly_payment(amortized_payment=1500.0, monthly_mip=0.0)
        self.assertAlmostEqual(result, 1500.0, places=2)

    def test_end_to_end_fha_payment_for_financed_loan(self):
        # Real FHA borrower 348286: financed loan 304,337.26 @ 6.75% (FHA base),
        # 360 months, monthly MIP 124.63 -> 2098.56/mo.
        amortized = calculate_payment_without_escrow(
            annual_interest_rate=0.0675,
            loan_amount=304337.26,
            total_periods=360,
        )
        result = fha_new_monthly_payment(amortized_payment=amortized, monthly_mip=124.63)
        self.assertAlmostEqual(result, 2098.56, places=2)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.\.venv\Scripts\python.exe scripts\run_simple_test.py sales_app.tests.test_services.TestFhaNewMonthlyPayment`
Expected: FAIL — `ImportError: cannot import name 'fha_new_monthly_payment'`.

- [ ] **Step 3: Implement the helper**

Add to `sales_app/services.py` immediately after `calculate_payment_without_escrow` (after line 795):

```python
def fha_new_monthly_payment(amortized_payment: float, monthly_mip: float) -> float:
    """FHA new monthly payment = amortized P&I + monthly MIP.

    The amortized P&I is computed by calculate_payment_without_escrow on the
    UFMIP-financed FHA loan at the FHA rate. Monthly (annual) MIP is added on top
    and is NOT amortized, matching the back-end pipeline's FHA overlay.
    """
    return float(amortized_payment) + float(monthly_mip)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.\.venv\Scripts\python.exe scripts\run_simple_test.py sales_app.tests.test_services.TestFhaNewMonthlyPayment`
Expected: PASS (3 tests OK).

- [ ] **Step 5: Commit**

```bash
git add sales_app/services.py sales_app/tests/test_services.py
git commit -m "feat(fha): add fha_new_monthly_payment helper (P&I + monthly MIP)"
```

---

## Task 3: Lock the FHA base-rate contract (TDD, mocked — no DB)

`get_base_rate` already maps level → `base_rates.client_type` via `LEVEL_MAPPING` (`3 -> "fha"`). The FHA branch will call `get_base_rate(LEVEL_FHA)`. Add a test that pins this contract so a future change to `LEVEL_MAPPING` or the base-rate lookup can't silently break FHA pricing. The DB lookup is **mocked** (no test DB in this env — see "Test execution").

**Files:**
- Modify: `sales_app/services.py` (import `LEVEL_FHA`)
- Test: `sales_app/tests/test_services.py`

- [ ] **Step 1: Make `LEVEL_FHA` importable from services**

`services.py` imports from `.client_types` (line 33). Add `LEVEL_FHA` to that import block so it is available both for the constructor (Task 4) and for re-import in tests:

```python
from .client_types import (
    dscr_combined_mortgage_balance,
    dscr_combined_mortgage_payment,
    enrich_financial_data_for_dscr,
    is_dscr_level,
    max_ltv_cap_for_level,
    LEVEL_FHA,
)
```

- [ ] **Step 2: Write the test**

Append to `sales_app/tests/test_services.py`. Add `get_base_rate` and `LEVEL_FHA` to the existing `from sales_app.services import (...)` block, and add `from types import SimpleNamespace` near the top imports. `patch` is already imported. The lookup is mocked, so `BaseRate.objects.get` is never actually called against a DB:

```python
class TestFhaBaseRate(SimpleTestCase):
    """FHA borrowers must price off the 'fha' base_rates row, regardless of level."""

    @patch("sales_app.services.BaseRate.objects.get")
    def test_level_fha_looks_up_fha_client_type(self, mock_get):
        mock_get.return_value = SimpleNamespace(base_rate=Decimal("0.06750"))
        rate = get_base_rate(LEVEL_FHA)
        mock_get.assert_called_once_with(client_type="fha")
        self.assertAlmostEqual(rate, 0.0675, places=5)

    @patch("sales_app.services.BaseRate.objects.get")
    def test_irrrl_looks_up_irrrl_client_type(self, mock_get):
        # Guards the mapping: level 2 must NOT resolve to the fha row.
        mock_get.return_value = SimpleNamespace(base_rate=Decimal("0.05750"))
        get_base_rate(2)
        mock_get.assert_called_once_with(client_type="irrrl")
```

- [ ] **Step 3: Run the tests to verify they fail, then pass**

First run (before adding `LEVEL_FHA` to the import in test file / before it exists):
Run: `.\.venv\Scripts\python.exe scripts\run_simple_test.py sales_app.tests.test_services.TestFhaBaseRate`
Expected after Step 1+2 complete: PASS (2 tests OK). (The mapping already exists in `get_base_rate`; this test characterizes and guards it.)

- [ ] **Step 4: Commit**

```bash
git add sales_app/services.py sales_app/tests/test_services.py
git commit -m "test(fha): pin FHA base-rate contract; export LEVEL_FHA from services"
```

---

## Task 4: Wire the FHA branch into `UserFinancialStatus`

Three small edits in `sales_app/services.py`, gated on `self.fha_details`. The DB-heavy constructor is not unit-tested in this repo (consistent with the existing suite); correctness of the math is covered by Tasks 2–3 and the integration spot-check in Task 6.

**Files:**
- Modify: `sales_app/services.py` (import; lines ~1994, ~2132, ~2162)

- [ ] **Step 1: Import the model**

Edit the models import at `sales_app/services.py:10`:

```python
from .models import CPIData, BaseRate, FinancialMetrics, FhaCalculation
```

- [ ] **Step 2: Self-fetch the FHA row and override the base rate**

Find this block (around lines 1993–1995):

```python
        # Fetch the dynamic base rate based on client level
        self.base_rate = get_base_rate(self.client_level)
```

Replace it with:

```python
        # Fetch the dynamic base rate based on client level
        self.base_rate = get_base_rate(self.client_level)

        # FHA overlay. Borrowers the pipeline flagged as FHA have exactly one row in
        # fha_calculations; presence of that row is the FHA flag (NOT client_level,
        # which is the marketing cash-out/IRRRL segment and is never 3 in this data).
        # FHA borrowers price off the FHA base rate regardless of their level.
        self.fha_details = FhaCalculation.objects.filter(
            user_id=self.user_data["userId"]
        ).first()
        if self.fha_details is not None:
            self.base_rate = get_base_rate(LEVEL_FHA)
```

- [ ] **Step 3: Override the new-loan amount with the financed FHA loan**

Find this block (around lines 2134–2139, immediately after the `new_loan_amount(...)` unpack and the `proportional_leftover_payment(...)` call):

```python
        self.leftover_payment = proportional_leftover_payment(
            original_non_mortgage_balance=self.non_mortgage_balance,
            leftover_debt=self.leftover_debt,
            total_non_mortgage_payment=self.total_monthly_payment
            - float(self._mortgage_payment),
        )
```

Insert immediately after it (before the `self.new_ltv = calculate_ltv(...)` line at ~2141):

```python
        if self.fha_details is not None:
            # FHA rate/term refi: amortize the county-capped base + financed 1.75%
            # UFMIP (new_offered_loan_amount). No rolled-in non-mortgage debt, so
            # leftover is zero — this matches how the pipeline modeled these loans.
            self.new_loan_amount = float(self.fha_details.new_offered_loan_amount)
            self.leftover_debt = 0.0
            self.leftover_payment = 0.0
```

This runs before `new_ltv`, `new_rate_goodloan`, and the payment calc, so all three use the FHA loan.

- [ ] **Step 4: Add monthly MIP to the new payment**

Find this block (around lines 2153–2162):

```python
        if self.new_loan_amount and float(self.new_loan_amount) > 0:
            self.new_payment_without_escrow = calculate_payment_without_escrow(
                annual_interest_rate=self.new_rate_goodloan,
                loan_amount=self.new_loan_amount,
                total_periods=int(
                    self.financial_data.get("newTermWithGoodloan", DEFAULT_LOAN_TERM)
                ),
            )
        else:
            self.new_payment_without_escrow = 0.0
```

Insert immediately after it (before the `# logging.info(...)` line at 2163):

```python
        if self.fha_details is not None and self.new_payment_without_escrow:
            # Monthly MIP rides on top of P&I (not amortized). It flows from here
            # into total_new_payment_with_escrow and the savings delta.
            self.new_payment_without_escrow = fha_new_monthly_payment(
                amortized_payment=self.new_payment_without_escrow,
                monthly_mip=float(self.fha_details.monthly_mip or 0),
            )
```

- [ ] **Step 5: Validate imports and re-run the new tests (regression guard)**

Run: `.\.venv\Scripts\python.exe manage.py check`
Expected: `System check identified no issues` — confirms the new imports/edits load cleanly.

Run: `.\.venv\Scripts\python.exe scripts\run_simple_test.py sales_app.tests.test_services.TestFhaNewMonthlyPayment`
Run: `.\.venv\Scripts\python.exe scripts\run_simple_test.py sales_app.tests.test_services.TestFhaBaseRate`
Expected: both PASS. (The DB-heavy `UserFinancialStatus` constructor is not unit-tested here — it is verified by the prod spot-check in Task 6. `manage.py check` plus the pure/mocked tests are the local guard.)

- [ ] **Step 6: Commit**

```bash
git add sales_app/services.py
git commit -m "feat(fha): FHA-aware UserFinancialStatus (FHA rate, financed UFMIP, MIP)"
```

---

## Task 5: Expose FHA fields in the calculation output (display)

So the detail page can show why an FHA payment is higher. Additive keys only.

**Files:**
- Modify: `sales_app/services.py` (the output dict, near line 2607)

- [ ] **Step 1: Add FHA keys to the output dict**

Find this line in the `financial_calculations` dict (line 2607):

```python
            "totalMonthlySavingsWithTaxes": self.monthly_savings_with_taxes,
```

Insert immediately after it:

```python
            "isFhaClient": self.fha_details is not None,
            "fhaMonthlyMip": float(self.fha_details.monthly_mip or 0) if self.fha_details else None,
            "fhaUfmip": float(self.fha_details.ufmip_amount or 0) if self.fha_details else None,
            "fhaNewOfferedLoan": float(self.fha_details.new_offered_loan_amount or 0) if self.fha_details else None,
            "fhaCountyName": self.fha_details.county_name if self.fha_details else None,
            "fhaLoanCapped": self.fha_details.loan_capped if self.fha_details else None,
```

- [ ] **Step 2: Validate the change loads**

Run: `.\.venv\Scripts\python.exe manage.py check`
Expected: `System check identified no issues` (the added keys are static dict entries; `check` confirms no syntax/import breakage).

- [ ] **Step 3: Commit**

```bash
git add sales_app/services.py
git commit -m "feat(fha): expose FHA fields (MIP, UFMIP, financed loan, county) in calc output"
```

---

## Task 6: Integration spot-check + rollout (no code change)

Verify against a real FHA borrower, then refresh the cache. These run against the **prod** DB, so do them deliberately.

- [ ] **Step 1: Spot-check FHA borrower 348286 via Django shell**

Run: `python manage.py shell`
Then:

```python
from sales_app.models import Users, FinancialStatus, FinancialMetrics
from sales_app.views import get_user_financial_data_from_objects

user = Users.objects.get(user_id=348286)
fs = FinancialStatus.objects.filter(user_id=348286).order_by('-created_at').first()
fm = {348286: list(FinancialMetrics.objects.filter(user_id=348286))}
data = get_user_financial_data_from_objects(user=user, financial_status=fs, financial_metrics_dict=fm)
calc = data["calculated_data"]["calculatedData"]
print("isFhaClient        :", calc["isFhaClient"])          # expect True
print("newRateGoodLoan    :", calc["newRateGoodLoan"])      # expect 0.0675 + adjustments
print("fhaNewOfferedLoan  :", calc["fhaNewOfferedLoan"])    # expect ~304337.26
print("fhaMonthlyMip      :", calc["fhaMonthlyMip"])        # expect ~124.63
print("newPaymentGoodLoanNoEscrow:", calc["newPaymentGoodLoanNoEscrow"])  # expect ~2098.56 (P&I+MIP)
print("totalMonthlySavingsWithTaxes:", calc["totalMonthlySavingsWithTaxes"])
```

Expected: `isFhaClient=True`, rate floor 6.75%, financed loan ≈ 304,337.26, monthly MIP ≈ 124.63, and the no-escrow payment ≈ 2098.56 (P&I 1973.93 + MIP 124.63).

- [ ] **Step 2: Spot-check a NON-FHA borrower is unchanged**

In the same shell, pick a CONV-batch user (no `fha_calculations` row), e.g. one in 321938–348284:

```python
from sales_app.models import FhaCalculation
u = 322000  # any canonical CONV-batch id
print("has fha row:", FhaCalculation.objects.filter(user_id=u).exists())  # expect False
user = Users.objects.get(user_id=u)
fs = FinancialStatus.objects.filter(user_id=u).order_by('-created_at').first()
fm = {u: list(FinancialMetrics.objects.filter(user_id=u))}
calc = get_user_financial_data_from_objects(user=user, financial_status=fs, financial_metrics_dict=fm)["calculated_data"]["calculatedData"]
print("isFhaClient:", calc["isFhaClient"])  # expect False
```

Expected: `has fha row=False`, `isFhaClient=False`. (Confirms the branch does not fire for non-FHA.)

- [ ] **Step 3: Refresh `cached_monthly_savings` for the FHA batch**

After the branch is deployed, recompute the cache for the FHA id range (full recompute, idempotent):

Run:
```bash
python manage.py precompute_savings --input-csv data/fha/step09_precompute_ids.csv
```
(The CSV is a `user_id` column for ids 348286–371771. If not already present, generate it from the FHA batch range.)
Expected: log shows the FHA ids processed, `Errors: <small tail>` (the known no-benefit borrowers), and `cached_monthly_savings` populated for the rest.

- [ ] **Step 4: Verify the cache reflects MIP**

Spot-check that user 348286's cached value now matches the FHA-accurate savings printed in Step 1 (within rounding).

---

## Self-Review

**1. Spec coverage:**
- FHA detection by `fha_calculations` row → Task 4 Step 2. ✓
- FHA base rate (6.75%) floor → Task 3 (contract) + Task 4 Step 2. ✓
- Financed UFMIP (amortized loan = `new_offered_loan_amount`) → Task 4 Step 3. ✓
- Monthly MIP added (not amortized) → Task 2 helper + Task 4 Step 4. ✓
- Shared calc fixes both live page and cache → constructor change (Task 4) covers both; cache refresh in Task 6. ✓
- Non-FHA users untouched → branch gated on `self.fha_details`; regression covered by Task 4 Step 5 + Task 6 Step 2. ✓
- Read-only `FhaCalculation` model, same DB → Task 1. ✓
- Output/display fields → Task 5. ✓
- Rollout (recompute FHA ids) → Task 6 Step 3. ✓

**2. Placeholder scan:** No TBD/TODO/"handle edge cases" in steps; every code step shows complete code. The `data/fha/step09_precompute_ids.csv` reference in Task 6 includes how to produce it. ✓

**3. Type/name consistency:** `fha_new_monthly_payment(amortized_payment, monthly_mip)` — defined Task 2, called Task 4 Step 4 with the same kwargs. ✓ `self.fha_details` — set Task 4 Step 2, read in Steps 3–4 and Task 5. ✓ `LEVEL_FHA` — imported Task 3 Step 2, used Task 4 Step 2. ✓ `FhaCalculation` — defined Task 1, imported Task 4 Step 1, used Task 4 Step 2 and Task 6. ✓ Field names (`new_offered_loan_amount`, `monthly_mip`, `ufmip_amount`, `county_name`, `loan_capped`) match the model (Task 1) and the live table columns. ✓

No gaps found.
