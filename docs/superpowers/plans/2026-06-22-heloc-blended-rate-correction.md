# HELOC Blended-Rate Correction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stop charging a client's HELOC portion of revolving debt the 22% credit-card rate; charge it 9% instead so the blended rate is realistic — interest-only, conservative (known-bankcard users only), revolving bucket only.

**Architecture:** Two new pure functions in `sales_app/services.py` (`split_revolving` to separate the credit-card vs HELOC portions of the revolving aggregate, and `find_heloc_interest_over_30_years` to price the HELOC at 9%), a backward-compatible new `heloc_interest` parameter on `find_total_interest_paid`, and a 4-line wiring change in the `UserFinancialStatus.__init__` constructor. No balance field is modified — only the interest numerator that feeds the blended rate.

**Tech Stack:** Python, Django, `manage.py test` (Django `TestCase`).

**Spec:** `docs/superpowers/specs/2026-06-22-heloc-blended-rate-correction-design.md`

**Repo / branch:** `internal_sales_app`, branch `fix/heloc-blended-rate-correction`.

**Test runner:** all test/shell commands use the webapp venv python:
`./.venv/Scripts/python.exe` (run from the `internal_sales_app` repo root).

---

## File Structure

- **Modify** `sales_app/services.py`:
  - Add constant `DEFAULT_HELOC_RATE = 9` (in the constants block, ~line 18).
  - Add pure functions `split_revolving` and `find_heloc_interest_over_30_years`
    immediately before `find_total_interest_paid` (~line 202).
  - Add `heloc_interest` parameter to `find_total_interest_paid` (~line 202).
  - Wire the split into `UserFinancialStatus.__init__` (~lines 1960 and 1984).
- **Modify** `sales_app/tests/test_services.py`:
  - Extend the `from sales_app.services import (...)` block.
  - Add test classes `TestSplitRevolving`, `TestFindHelocInterest`,
    `TestFindTotalInterestPaidWithHeloc`.

---

## Task 1: `split_revolving` + `DEFAULT_HELOC_RATE`

**Files:**
- Modify: `sales_app/services.py:18` (constant), `sales_app/services.py:200` (new function before `find_total_interest_paid`)
- Test: `sales_app/tests/test_services.py`

- [ ] **Step 1: Add the new imports to the test file**

In `sales_app/tests/test_services.py`, inside the existing
`from sales_app.services import (` block (starts line 11), add these names
(keep alphabetical-ish; just append before the closing `)`):

```python
    split_revolving,
    find_heloc_interest_over_30_years,
    find_total_interest_paid,
    find_credit_card_interest_30_years,
    DEFAULT_HELOC_RATE,
    DEFAULT_CREDIT_CARD_RATE,
```

- [ ] **Step 2: Write the failing test**

Append to `sales_app/tests/test_services.py`:

```python
class TestSplitRevolving(TestCase):
    """split_revolving separates revolving into (card, heloc) portions.

    Conservative rule: only peel out HELOC when bankcard is known (> 0).
    """

    def test_known_bankcard_smaller_than_revolving(self):
        card, heloc = split_revolving(100000.0, 6000.0)
        self.assertEqual(card, 6000.0)
        self.assertEqual(heloc, 94000.0)

    def test_known_bankcard_preserves_total(self):
        card, heloc = split_revolving(100000.0, 6000.0)
        self.assertAlmostEqual(card + heloc, 100000.0, places=6)

    def test_null_bankcard_is_status_quo(self):
        # NULL/None bankcard -> all revolving stays as credit card, no HELOC.
        card, heloc = split_revolving(50000.0, None)
        self.assertEqual(card, 50000.0)
        self.assertEqual(heloc, 0.0)

    def test_zero_bankcard_is_status_quo(self):
        card, heloc = split_revolving(50000.0, 0)
        self.assertEqual(card, 50000.0)
        self.assertEqual(heloc, 0.0)

    def test_bankcard_greater_than_revolving_is_clamped(self):
        # Degenerate data: bankcard > revolving. Never charge cards on more
        # than the revolving balance; no HELOC.
        card, heloc = split_revolving(5000.0, 8000.0)
        self.assertEqual(card, 5000.0)
        self.assertEqual(heloc, 0.0)

    def test_none_revolving_returns_zeros(self):
        card, heloc = split_revolving(None, 6000.0)
        self.assertEqual(card, 0.0)
        self.assertEqual(heloc, 0.0)

    def test_negative_revolving_clamped_to_zero(self):
        card, heloc = split_revolving(-100.0, 0)
        self.assertEqual(card, 0.0)
        self.assertEqual(heloc, 0.0)
```

- [ ] **Step 3: Run test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_services.TestSplitRevolving --noinput -v 2`
Expected: FAIL — `ImportError: cannot import name 'split_revolving'` (or `DEFAULT_HELOC_RATE`).

- [ ] **Step 4: Add the constant**

In `sales_app/services.py`, after line 18 (`DEFAULT_ANNUAL_OTHER_DEBT_RATE = 10`), add:

```python
DEFAULT_HELOC_RATE = 9
```

- [ ] **Step 5: Add the `split_revolving` function**

In `sales_app/services.py`, immediately before `def find_total_interest_paid(` (~line 202), add:

```python
def split_revolving(
    revolving: Union[float, Decimal, None],
    bankcard: Union[float, Decimal, None],
) -> Tuple[float, float]:
    """Split the revolving aggregate into (credit-card, HELOC) portions.

    The revolving aggregate includes bankcards + HELOC + other revolving. The
    bankcard trade balance is the real credit-card debt, so
    ``HELOC ~= revolving - bankcard``.

    Conservative / known-only rule: only treat part of revolving as HELOC when
    the bankcard balance is known (> 0). When bankcard is NULL/0/missing we
    cannot distinguish cards from HELOC, so the full revolving balance is
    treated as credit card (status quo, no rate change).

    Interest-only: the returned amounts are for pricing interest. Callers must
    NOT use them to modify balance fields.
    """
    revolving = max(float(revolving or 0), 0.0)
    bankcard = float(bankcard or 0)
    if bankcard > 0:
        card_balance = min(bankcard, revolving)
        heloc_balance = max(revolving - bankcard, 0.0)
    else:
        card_balance = revolving
        heloc_balance = 0.0
    return card_balance, heloc_balance
```

- [ ] **Step 6: Run test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_services.TestSplitRevolving --noinput -v 2`
Expected: PASS (7 tests OK).

- [ ] **Step 7: Commit**

```bash
git add sales_app/services.py sales_app/tests/test_services.py
git commit -m "feat(heloc): add split_revolving + DEFAULT_HELOC_RATE"
```

---

## Task 2: `find_heloc_interest_over_30_years`

**Files:**
- Modify: `sales_app/services.py:200` (new function before `find_total_interest_paid`, after `split_revolving`)
- Test: `sales_app/tests/test_services.py`

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_services.py`:

```python
class TestFindHelocInterest(TestCase):
    """find_heloc_interest_over_30_years prices a HELOC at 9%, not 22%."""

    def test_zero_balance_returns_zero(self):
        self.assertEqual(find_heloc_interest_over_30_years(0), 0.0)

    def test_none_balance_returns_zero(self):
        self.assertEqual(find_heloc_interest_over_30_years(None), 0.0)

    def test_typical_balance_is_positive(self):
        self.assertGreater(find_heloc_interest_over_30_years(94000.0), 0.0)

    def test_heloc_cheaper_than_credit_card_same_balance(self):
        # 9% home-equity must cost less interest than 22% credit card.
        balance = 94000.0
        heloc = find_heloc_interest_over_30_years(balance)
        card = find_credit_card_interest_30_years(balance)
        self.assertLess(heloc, card)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_services.TestFindHelocInterest --noinput -v 2`
Expected: FAIL — `ImportError: cannot import name 'find_heloc_interest_over_30_years'`.

- [ ] **Step 3: Add the function**

In `sales_app/services.py`, immediately after `split_revolving` and before
`def find_total_interest_paid(`, add:

```python
def find_heloc_interest_over_30_years(
    heloc_balance: Union[float, Decimal, None],
) -> float:
    """Total interest on a HELOC / home-equity balance over 30 years at 9%.

    Priced like a home-secured loan (DEFAULT_HELOC_RATE), not the 22% credit
    card rate. Returns 0.0 for a 0/None balance.
    """
    balance = float(heloc_balance or 0)
    if balance <= 0:
        return 0.0
    return find_mortgage_interest_over_the_term(
        balance, DEFAULT_HELOC_RATE, DEFAULT_LOAN_TERM
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_services.TestFindHelocInterest --noinput -v 2`
Expected: PASS (4 tests OK).

- [ ] **Step 5: Commit**

```bash
git add sales_app/services.py sales_app/tests/test_services.py
git commit -m "feat(heloc): add find_heloc_interest_over_30_years (9%)"
```

---

## Task 3: `heloc_interest` parameter on `find_total_interest_paid`

**Files:**
- Modify: `sales_app/services.py:202-252` (`find_total_interest_paid`)
- Test: `sales_app/tests/test_services.py`

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_services.py`:

```python
class TestFindTotalInterestPaidWithHeloc(TestCase):
    """find_total_interest_paid accepts an optional heloc_interest term."""

    def _base_args(self):
        # mortgage, rate, term, car_bal, car_pmt, other_bal, other_pmt, cc_int
        return (0, 0, 0, 0, 0, 0, 0, 1000.0)

    def test_heloc_defaults_to_zero_backward_compatible(self):
        # Existing callers that pass 8 positional args are unaffected.
        total = find_total_interest_paid(*self._base_args())
        self.assertAlmostEqual(total, 1000.0, places=6)

    def test_heloc_interest_is_added(self):
        total = find_total_interest_paid(*self._base_args(), heloc_interest=500.0)
        self.assertAlmostEqual(total, 1500.0, places=6)

    def test_none_heloc_treated_as_zero(self):
        total = find_total_interest_paid(*self._base_args(), heloc_interest=None)
        self.assertAlmostEqual(total, 1000.0, places=6)

    def test_split_lowers_total_vs_full_revolving_at_card_rate(self):
        # Regression for the bug: a known-bankcard HELOC user's total interest
        # must be LESS than charging the whole revolving at 22%.
        revolving, bankcard = 100000.0, 6000.0
        old_total = find_total_interest_paid(
            0, 0, 0, 0, 0, 0, 0,
            find_credit_card_interest_30_years(revolving),  # whole revolving @22%
        )
        card, heloc = split_revolving(revolving, bankcard)
        new_total = find_total_interest_paid(
            0, 0, 0, 0, 0, 0, 0,
            find_credit_card_interest_30_years(card),       # bankcard @22%
            heloc_interest=find_heloc_interest_over_30_years(heloc),  # rest @9%
        )
        self.assertLess(new_total, old_total)

    def test_null_bankcard_total_unchanged(self):
        # NULL bankcard: split is a no-op, so total equals the old behavior.
        revolving = 50000.0
        old_total = find_total_interest_paid(
            0, 0, 0, 0, 0, 0, 0,
            find_credit_card_interest_30_years(revolving),
        )
        card, heloc = split_revolving(revolving, None)
        new_total = find_total_interest_paid(
            0, 0, 0, 0, 0, 0, 0,
            find_credit_card_interest_30_years(card),
            heloc_interest=find_heloc_interest_over_30_years(heloc),
        )
        self.assertAlmostEqual(new_total, old_total, places=6)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_services.TestFindTotalInterestPaidWithHeloc --noinput -v 2`
Expected: FAIL — `TypeError: find_total_interest_paid() got an unexpected keyword argument 'heloc_interest'`.

- [ ] **Step 3: Add the parameter**

In `sales_app/services.py`, change the `find_total_interest_paid` signature to add
the new trailing parameter (line 210, after `credit_card_interest`):

```python
    credit_card_interest: Union[float, Decimal, None],
    heloc_interest: Union[float, Decimal, None] = 0,
) -> float:
```

In the body, after the existing `credit_card_interest = float(credit_card_interest or 0)`
(line 238), add:

```python
    heloc_interest = float(heloc_interest or 0)
```

Change the return statement (line 252) from:

```python
    return mortgage_interest + car_interest + other_debt_interest + credit_card_interest
```

to:

```python
    return (
        mortgage_interest
        + car_interest
        + other_debt_interest
        + credit_card_interest
        + heloc_interest
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_services.TestFindTotalInterestPaidWithHeloc --noinput -v 2`
Expected: PASS (5 tests OK).

- [ ] **Step 5: Commit**

```bash
git add sales_app/services.py sales_app/tests/test_services.py
git commit -m "feat(heloc): add optional heloc_interest term to find_total_interest_paid"
```

---

## Task 4: Wire the split into `UserFinancialStatus.__init__`

**Files:**
- Modify: `sales_app/services.py:1960-1993` (constructor)

- [ ] **Step 1: Replace the credit-card interest computation with the split**

In `sales_app/services.py`, replace the current block (lines 1960-1962):

```python
        self.credit_card_interest_to_pay = find_credit_card_interest_30_years(
            float(self.financial_data.get("revolvingDebt"))
        )
```

with:

```python
        # Split revolving into credit-card vs HELOC portions and price each at
        # its real rate (cards 22%, HELOC 9%). Conservative: HELOC is only
        # peeled out when bankcard is known. Interest-only — balance fields
        # below still use the full revolvingDebt.
        card_balance, heloc_balance = split_revolving(
            self.financial_data.get("revolvingDebt"),
            self.financial_data.get("bankcardTradeBalance"),
        )
        self.credit_card_interest_to_pay = find_credit_card_interest_30_years(
            card_balance
        )
        self.heloc_interest_to_pay = find_heloc_interest_over_30_years(heloc_balance)
```

- [ ] **Step 2: Pass the HELOC interest into the total**

In `sales_app/services.py`, in the `self.total_interest_to_pay = find_total_interest_paid(`
call (lines 1984-1993), add the new argument after the credit-card interest line.
Change:

```python
            float(self.credit_card_interest_to_pay),
        )
```

to:

```python
            float(self.credit_card_interest_to_pay),
            heloc_interest=float(self.heloc_interest_to_pay),
        )
```

- [ ] **Step 3: Run the full services test suite (no regressions)**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_services --noinput -v 2`
Expected: PASS — all existing tests plus the 3 new classes (16 new tests) green.

- [ ] **Step 4: Shell smoke — confirm an affected user's blended rate drops**

This verifies the constructor wiring end-to-end against real data (the
constructor is DB-backed, so this is a read-only manual check, not an automated
test). Run against a DB that has client data (staging or a read replica).

Run: `./.venv/Scripts/python.exe manage.py shell`

Paste:

```python
from sales_app.services import split_revolving, find_credit_card_interest_30_years, find_heloc_interest_over_30_years

# Sanity on the documented HELOC profile: large revolving, small known bankcard.
revolving, bankcard = 100000.0, 6000.0
card, heloc = split_revolving(revolving, bankcard)
old = find_credit_card_interest_30_years(revolving)
new = find_credit_card_interest_30_years(card) + find_heloc_interest_over_30_years(heloc)
print("card=%s heloc=%s" % (card, heloc))
print("old_interest=%.2f new_interest=%.2f lower=%s" % (old, new, new < old))

# NULL bankcard is unchanged.
c2, h2 = split_revolving(50000.0, None)
print("null-bankcard card=%s heloc=%s (expect 50000.0, 0.0)" % (c2, h2))
```

Expected output: `lower=True`; null-bankcard prints `card=50000.0 heloc=0.0`.

- [ ] **Step 5: Commit**

```bash
git add sales_app/services.py
git commit -m "fix(heloc): charge HELOC portion of revolving at 9% in blended rate"
```

---

## Self-Review

**Spec coverage:**
- `DEFAULT_HELOC_RATE = 9` → Task 1.
- `split_revolving` (conservative known-only, min guard) → Task 1.
- `find_heloc_interest_over_30_years` (9%, 30yr amortized, 0 for 0/None) → Task 2.
- `heloc_interest` param defaulted on `find_total_interest_paid` → Task 3.
- Constructor wiring; balances untouched → Task 4 (full revolving still used for
  `credit_card_interest_quick_repay`, `future_current_balance_with_goodloan_term`,
  display breakdown — those lines are not modified).
- Blended rate drops for known-bankcard HELOC users; unchanged for NULL bankcard
  → Task 3 regression tests + Task 4 smoke.
- Out of scope (display breakdown split, installment-bucket variant, aggressive
  NULL strategy) → not implemented, per spec.

**Placeholder scan:** none — every code/command step has concrete content.

**Type consistency:** `split_revolving(revolving, bankcard) -> (card_balance, heloc_balance)`,
`find_heloc_interest_over_30_years(heloc_balance) -> float`,
`find_total_interest_paid(..., heloc_interest=0)`, and constructor attribute
`self.heloc_interest_to_pay` are used identically everywhere they appear.
