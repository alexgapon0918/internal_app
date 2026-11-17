# Household View Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Link the two client files a married couple arrives as, and present their debts as one household profile with joint accounts counted once.

**Architecture:** Two new `managed=True` sidecar tables (`Household`, `HouseholdMember`) link existing `users` rows without touching the `managed=False` `Users` model. All merge and dedup logic lives in a pure module with no ORM imports, so it is testable without the database. The household page is a read-time projection: it never writes to `soft_pull_entries` or `financial_status`.

**Tech Stack:** Python, Django, PostgreSQL, `manage.py test` with `SimpleTestCase` for pure logic and `TestCase` for the linking command.

---

## Context an engineer new to this repo needs

**Read the spec first:** `docs/superpowers/specs/2026-07-29-household-view-design.md`. It carries the production numbers that justify every rule below.

**Run tests like this** (Windows, repo root):

```
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge --noinput -v 2
```

**Never run the whole suite.** `sales_app.tests.test_database` hangs forever on an unguarded amortization loop, and `TestUpdateFinancialStatusFromSoftPull` has 5 pre-existing failures unrelated to this work. Always name the specific test module.

**The test database is real and shared.** `DB_NAME_FOR_TEST=isa_test_db` on `127.0.0.1:5433`, and `sales_app/test_runner.py` forces `keepdb=True`, so tests run against the same database used for manual browser testing. Delete any rows you create manually before running the suite.

**`.env` points at production RDS.** `DB_HOST` was the production RDS endpoint (no longer written down here, ISA-17). Any command that is not explicitly the test runner hits live production data. Never run `manage.py migrate`, `shell`, or the new `link_households` command without `--dry-run` against the default database unless you intend to touch production.

**Migrations do not auto-apply on production.** `settings.py:179` sets `DATABASE_ROUTERS = []` under test, but `:199` sets `["routers.db_router.AuthRouter"]` otherwise, and `AuthRouter.allow_migrate` returns `False` for `sales_app` on the `default` database. So `manage.py migrate` creates these tables in the test database only. Production needs the raw SQL in Task 6, Step 6 — the same manual route migrations 0014 and 0015 took.

**Models are split by managed-ness.** `Users` and `FinancialStatus` are `managed=False` (existing tables owned elsewhere). `SoftPullEntry` and `PreFiPrequalification` are `managed=True` sidecars. The new tables follow the sidecar pattern.

---

## File Structure

| File | Responsibility |
| --- | --- |
| `sales_app/utils/household.py` (create) | Pure merge + dedup. No Django, no ORM, no I/O. |
| `sales_app/models.py` (modify) | Add `Household`, `HouseholdMember`. |
| `sales_app/migrations/0017_household.py` (create) | Create the two tables. |
| `sales_app/management/commands/link_households.py` (create) | Auto-link mutually confirmed pairs. |
| `sales_app/views.py` (modify) | `household_view`, `household_unlink`. |
| `sales_app/urls.py` (modify) | Two routes. |
| `templates/household.html` (create) | The page. |
| `templates/user_detail.html` (modify) | Link to the household. |
| `sales_app/tests/test_household_merge.py` (create) | Pure-logic tests, `SimpleTestCase`. |
| `sales_app/tests/test_household_linking.py` (create) | Command + model tests, `TestCase`. |

The pure module is deliberately separate from `views.py` (5,900+ lines) and `services.py` (2,200+ lines). Merge rules are the part most likely to need changing, and they should be readable and testable on their own.

**Deviation from spec:** the spec names `sales_app/services/household.py`. `services.py` is a module, not a package, so converting it would be an unrelated restructure. The pure module goes to `sales_app/utils/household.py`, following the `sales_app/utils/prefi/` precedent.

---

## Task 1: Entry normalisation and the match key

**Files:**
- Create: `sales_app/utils/household.py`
- Test: `sales_app/tests/test_household_merge.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_household_merge.py`:

```python
"""Tests for merging two spouses' soft-pull entries into one household view.

SimpleTestCase: the household merge module is pure dict-in/dict-out with no
ORM imports, so these run without a database. That matters here -- the full
suite cannot complete (test_database hangs), so new tests must not depend on
database-backed paths.
"""

from decimal import Decimal

from django.test import SimpleTestCase

from sales_app.utils.household import norm_lender, norm_mask


class TestNormalisation(SimpleTestCase):
    def test_lender_is_case_and_whitespace_insensitive(self):
        self.assertEqual(norm_lender("  Bank of AMERICA "), "bank of america")

    def test_lender_collapses_internal_whitespace(self):
        self.assertEqual(norm_lender("SYNCB/JC   PENNEYS"), "syncb/jc penneys")

    def test_lender_handles_none(self):
        self.assertEqual(norm_lender(None), "")

    def test_mask_is_uppercased_and_stripped(self):
        self.assertEqual(norm_mask(" x9968 "), "X9968")

    def test_mask_returns_none_when_absent(self):
        self.assertIsNone(norm_mask(None))
        self.assertIsNone(norm_mask("   "))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge --noinput -v 2`

Expected: FAIL — `ModuleNotFoundError: No module named 'sales_app.utils.household'`

- [ ] **Step 3: Write minimal implementation**

Create `sales_app/utils/household.py`:

```python
"""Merge two spouses' soft-pull entries into one household profile.

Pure functions only -- no Django, no ORM, no I/O. The caller converts model
instances to plain dicts via entry_as_dict() and passes them in. This keeps
the merge rules testable without a database and keeps them out of views.py.

Nothing here writes. The household view is a read-time projection over two
intact client files; every entry keeps its own owning user_id. See
docs/superpowers/specs/2026-07-29-household-view-design.md for why.
"""

import re

_WHITESPACE = re.compile(r"\s+")


def norm_lender(value):
    """Lowercase, strip, and collapse internal whitespace. '' when absent."""
    if value is None:
        return ""
    return _WHITESPACE.sub(" ", str(value).strip().lower())


def norm_mask(value):
    """Uppercase and strip a masked account number. None when absent.

    None means 'unknown', which is NOT the same as 'different' -- see
    can_match() in Task 3.
    """
    if value is None:
        return None
    text = str(value).strip().upper()
    return text or None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge --noinput -v 2`

Expected: PASS, 5 tests

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/household.py sales_app/tests/test_household_merge.py
git commit -m "feat(household): normalise lender and account mask for matching"
```

---

## Task 2: The mask guard — different masks never merge

**Files:**
- Modify: `sales_app/utils/household.py`
- Test: `sales_app/tests/test_household_merge.py`

This is the single most important safety rule. Client 124986 holds three genuine Bank of America cards ($1,464 / $3,749 / $8,659). Any rule that merges on lender similarity destroys real accounts.

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_household_merge.py`:

```python
from sales_app.utils.household import masks_conflict


class TestMaskGuard(SimpleTestCase):
    def test_different_masks_conflict(self):
        self.assertTrue(masks_conflict("X9968", "X6854"))

    def test_same_mask_does_not_conflict(self):
        self.assertFalse(masks_conflict("X9968", "x9968"))

    def test_missing_mask_never_conflicts(self):
        # None means unknown, not different. 11,506 of 11,646 production rows
        # have no mask, so treating unknown as a conflict would disable the
        # fallback rule entirely.
        self.assertFalse(masks_conflict(None, "X9968"))
        self.assertFalse(masks_conflict("X9968", None))
        self.assertFalse(masks_conflict(None, None))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge --noinput -v 2`

Expected: FAIL — `ImportError: cannot import name 'masks_conflict'`

- [ ] **Step 3: Write minimal implementation**

Append to `sales_app/utils/household.py`:

```python
def masks_conflict(left_mask, right_mask):
    """True when two masks are both known and different.

    A known-different mask is positive proof of two distinct accounts and
    vetoes every match rule. A missing mask is unknown, not different.
    """
    left = norm_mask(left_mask)
    right = norm_mask(right_mask)
    if left is None or right is None:
        return False
    return left != right
```

- [ ] **Step 4: Run test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge --noinput -v 2`

Expected: PASS, 8 tests

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/household.py sales_app/tests/test_household_merge.py
git commit -m "feat(household): veto a match when two account masks differ"
```

---

## Task 3: The three match rules

**Files:**
- Modify: `sales_app/utils/household.py`
- Test: `sales_app/tests/test_household_merge.py`

Rules from the spec, in priority order. All three are subordinate to the mask guard from Task 2.

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_household_merge.py`:

```python
from sales_app.utils.household import can_match


def entry(**kw):
    """A soft-pull entry dict with sensible defaults, for terse tests."""
    base = {
        "entry_id": 1,
        "user_id": 100,
        "category": "revolving",
        "lender": "Bank of America",
        "balance_amount": Decimal("1464.00"),
        "payment_amount": Decimal("54.00"),
        "credit_limit": Decimal("12000.00"),
        "account_mask": None,
        "account_responsibility": None,
        "flag_for_including": True,
    }
    base.update(kw)
    return base


class TestMatchRules(SimpleTestCase):
    def test_different_categories_never_match(self):
        a = entry(category="revolving")
        b = entry(category="auto_loan")
        self.assertFalse(can_match(a, b))

    # Rule 1: household mortgage, single instance.
    def test_mortgage_matches_on_lender_and_payment_alone(self):
        # The 11,013-couple case: both files record the same mortgage payment
        # but the balances drifted apart between the two pulls.
        a = entry(category="mortgage", lender="EXAMPLE MORTGAGE LLC",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("2019.00"))
        b = entry(category="mortgage", lender="Example Mortgage LLC",
                  balance_amount=Decimal("401050.00"), payment_amount=Decimal("2019.00"))
        self.assertTrue(can_match(a, b))

    def test_mortgage_matches_on_lender_and_balance_alone(self):
        a = entry(category="mortgage", lender="EXAMPLE MORTGAGE LLC",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("2019.00"))
        b = entry(category="mortgage", lender="Example Mortgage LLC",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("1980.00"))
        self.assertTrue(can_match(a, b))

    def test_genuinely_different_mortgages_do_not_match(self):
        a = entry(category="mortgage", lender="EXAMPLE MORTGAGE LLC",
                  balance_amount=Decimal("402199.00"), payment_amount=Decimal("2019.00"))
        b = entry(category="mortgage", lender="SECOND LIEN PARTNERS",
                  balance_amount=Decimal("10000.00"), payment_amount=Decimal("145.00"))
        self.assertFalse(can_match(a, b))

    def test_mortgage_rule_still_respects_the_mask_guard(self):
        a = entry(category="mortgage", lender="EXAMPLE MORTGAGE LLC",
                  payment_amount=Decimal("2019.00"), account_mask="X1122")
        b = entry(category="mortgage", lender="EXAMPLE MORTGAGE LLC",
                  payment_amount=Decimal("2019.00"), account_mask="X9999")
        self.assertFalse(can_match(a, b))

    # Rule 2: strong tradeline match.
    def test_same_lender_and_mask_match(self):
        a = entry(account_mask="X9968")
        b = entry(account_mask="x9968", balance_amount=Decimal("1500.00"),
                  payment_amount=Decimal("60.00"))
        self.assertTrue(can_match(a, b))

    def test_same_mask_different_lender_does_not_match(self):
        a = entry(lender="Bank of America", account_mask="X9968")
        b = entry(lender="Capital One", account_mask="X9968")
        self.assertFalse(can_match(a, b))

    # Rule 3: fallback when a mask is missing.
    def test_fallback_matches_on_lender_balance_and_payment(self):
        a = entry(lender="NAVY FEDERAL CREDIT", balance_amount=Decimal("1722.00"),
                  payment_amount=Decimal("20.00"), account_mask=None)
        b = entry(lender="Navy Federal Credit", balance_amount=Decimal("1722.00"),
                  payment_amount=Decimal("20.00"), account_mask=None)
        self.assertTrue(can_match(a, b))

    def test_fallback_requires_both_amounts_to_agree(self):
        a = entry(balance_amount=Decimal("1722.00"), payment_amount=Decimal("20.00"))
        b = entry(balance_amount=Decimal("1722.00"), payment_amount=Decimal("35.00"))
        self.assertFalse(can_match(a, b))

    def test_124986_three_bank_of_america_cards_stay_separate(self):
        # Real production data. Same lender, same category, different balances.
        card_a = entry(lender="Bank of America", balance_amount=Decimal("1464.00"),
                       payment_amount=Decimal("54.00"))
        card_b = entry(lender="Bank of America", balance_amount=Decimal("3749.00"),
                       payment_amount=Decimal("122.00"))
        card_c = entry(lender="Bank of America", balance_amount=Decimal("8659.00"),
                       payment_amount=Decimal("280.00"))
        self.assertFalse(can_match(card_a, card_b))
        self.assertFalse(can_match(card_b, card_c))
        self.assertFalse(can_match(card_a, card_c))

    def test_joint_responsibility_is_not_required_for_a_match(self):
        # Only 18 'J' rows exist in all of production, so no rule may depend
        # on the flag being present.
        a = entry(account_mask="X9968", account_responsibility=None)
        b = entry(account_mask="X9968", account_responsibility="J")
        self.assertTrue(can_match(a, b))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge --noinput -v 2`

Expected: FAIL — `ImportError: cannot import name 'can_match'`

- [ ] **Step 3: Write minimal implementation**

Append to `sales_app/utils/household.py`:

```python
def can_match(left, right):
    """True when two entries from DIFFERENT spouses are the same account.

    Rules, in priority order, each subordinate to the mask guard:

      1. Household mortgage: same lender and (same balance OR same payment).
         Looser than the tradeline rules on purpose -- a couple's two pulls
         happen days apart, so the shared mortgage balance drifts while the
         payment stays fixed. 11,013 couples in production record an
         identical mortgage payment on both files.
      2. Strong tradeline: same lender and same known mask.
      3. Fallback: same lender, balance, and payment. Needed because 11,506
         of 11,646 production rows carry no mask at all.

    Never call this on two entries from the SAME file. A single credit report
    legitimately lists several accounts from one lender, and rule 3 would
    collapse them.
    """
    if left["category"] != right["category"]:
        return False

    if masks_conflict(left["account_mask"], right["account_mask"]):
        return False

    same_lender = norm_lender(left["lender"]) == norm_lender(right["lender"])
    if not same_lender:
        return False

    if left["category"] == "mortgage":
        same_balance = _amounts_equal(left["balance_amount"], right["balance_amount"])
        same_payment = _amounts_equal(left["payment_amount"], right["payment_amount"])
        return same_balance or same_payment

    left_mask = norm_mask(left["account_mask"])
    right_mask = norm_mask(right["account_mask"])
    if left_mask is not None and right_mask is not None:
        return left_mask == right_mask

    return (
        _amounts_equal(left["balance_amount"], right["balance_amount"])
        and _amounts_equal(left["payment_amount"], right["payment_amount"])
    )


def _amounts_equal(left, right):
    """Decimal-safe equality. Two missing amounts do not count as equal."""
    if left is None or right is None:
        return False
    return left == right
```

- [ ] **Step 4: Run test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge --noinput -v 2`

Expected: PASS, 19 tests

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/household.py sales_app/tests/test_household_merge.py
git commit -m "feat(household): add the three cross-spouse account match rules"
```

---

## Task 4: Merge two entry lists into household rows

**Files:**
- Modify: `sales_app/utils/household.py`
- Test: `sales_app/tests/test_household_merge.py`

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_household_merge.py`:

```python
from sales_app.utils.household import merge_entries


class TestMergeEntries(SimpleTestCase):
    def test_unmatched_entries_pass_through_as_single_source_rows(self):
        left = [entry(entry_id=1, user_id=100, lender="Bank of America")]
        right = [entry(entry_id=2, user_id=200, lender="Capital One")]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(len(r["sources"]) == 1 for r in rows))
        self.assertTrue(all(r["is_joint"] is False for r in rows))

    def test_a_matching_pair_becomes_one_joint_row(self):
        left = [entry(entry_id=1, user_id=100, account_mask="X9968")]
        right = [entry(entry_id=2, user_id=200, account_mask="X9968")]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["is_joint"])
        self.assertEqual(
            [s["user_id"] for s in rows[0]["sources"]], [100, 200]
        )
        self.assertEqual([s["entry_id"] for s in rows[0]["sources"]], [1, 2])

    def test_the_shared_mortgage_is_counted_once(self):
        left = [entry(entry_id=1, user_id=100, category="mortgage",
                      lender="EXAMPLE MORTGAGE LLC",
                      balance_amount=Decimal("402199.00"),
                      payment_amount=Decimal("2019.00"))]
        right = [entry(entry_id=2, user_id=200, category="mortgage",
                       lender="EXAMPLE MORTGAGE LLC",
                       balance_amount=Decimal("401050.00"),
                       payment_amount=Decimal("2019.00"))]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["is_joint"])

    def test_each_entry_is_matched_at_most_once(self):
        # Two identical rows on the right must not both bind to one left row.
        left = [entry(entry_id=1, user_id=100, account_mask="X9968")]
        right = [
            entry(entry_id=2, user_id=200, account_mask="X9968"),
            entry(entry_id=3, user_id=200, account_mask="X9968"),
        ]
        rows = merge_entries(left, right)
        self.assertEqual(len(rows), 2)
        joint = [r for r in rows if r["is_joint"]]
        self.assertEqual(len(joint), 1)

    def test_same_file_duplicates_are_never_merged_with_each_other(self):
        # Both rows belong to user 100. merge_entries only pairs ACROSS files.
        left = [
            entry(entry_id=1, user_id=100, lender="NAVY FEDERAL CREDIT"),
            entry(entry_id=2, user_id=100, lender="NAVY FEDERAL CREDIT"),
        ]
        rows = merge_entries(left, [])
        self.assertEqual(len(rows), 2)

    def test_one_empty_side_returns_the_other_side_intact(self):
        left = [entry(entry_id=1, user_id=100), entry(entry_id=2, user_id=100,
                                                      lender="Capital One")]
        rows = merge_entries(left, [])
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["is_joint"] is False for r in rows))

    def test_both_sides_empty_returns_empty(self):
        self.assertEqual(merge_entries([], []), [])

    def test_joint_row_keeps_the_larger_balance(self):
        # Two pulls days apart disagree; show the more conservative figure.
        left = [entry(entry_id=1, user_id=100, account_mask="X9968",
                      balance_amount=Decimal("1464.00"))]
        right = [entry(entry_id=2, user_id=200, account_mask="X9968",
                       balance_amount=Decimal("1500.00"))]
        rows = merge_entries(left, right)
        self.assertEqual(rows[0]["balance_amount"], Decimal("1500.00"))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge --noinput -v 2`

Expected: FAIL — `ImportError: cannot import name 'merge_entries'`

- [ ] **Step 3: Write minimal implementation**

Append to `sales_app/utils/household.py`:

```python
def merge_entries(left_entries, right_entries):
    """Pair two spouses' entries into household rows.

    Returns a list of row dicts. Each row carries a `sources` list naming the
    contributing entries, so the page can always show a rep exactly which two
    records were collapsed and let them split it back apart.

    Matching is greedy and one-to-one: an entry binds to at most one partner.
    Entries within the same list are never compared to each other -- a single
    credit report legitimately lists several accounts from one lender.
    """
    rows = []
    claimed = set()

    for left in left_entries:
        partner = None
        for index, right in enumerate(right_entries):
            if index in claimed:
                continue
            if can_match(left, right):
                partner = right
                claimed.add(index)
                break

        if partner is None:
            rows.append(_row_from(left))
        else:
            rows.append(_joint_row(left, partner))

    for index, right in enumerate(right_entries):
        if index not in claimed:
            rows.append(_row_from(right))

    return rows


def _row_from(entry):
    """A household row backed by a single spouse's entry."""
    return {
        "category": entry["category"],
        "lender": entry["lender"],
        "balance_amount": entry["balance_amount"],
        "payment_amount": entry["payment_amount"],
        "credit_limit": entry["credit_limit"],
        "account_mask": entry["account_mask"],
        "account_responsibility": entry["account_responsibility"],
        "flag_for_including": entry["flag_for_including"],
        "is_joint": False,
        "sources": [{"user_id": entry["user_id"], "entry_id": entry["entry_id"]}],
    }


def _joint_row(left, right):
    """One row standing for the same account seen on both spouses' reports.

    Amounts take the larger of the two. The pulls happen days apart, so the
    figures disagree; overstating the household's obligation is the safe
    direction for a payment-reduction conversation.
    """
    row = _row_from(left)
    row["is_joint"] = True
    row["sources"].append(
        {"user_id": right["user_id"], "entry_id": right["entry_id"]}
    )
    row["balance_amount"] = _larger(left["balance_amount"], right["balance_amount"])
    row["payment_amount"] = _larger(left["payment_amount"], right["payment_amount"])
    row["credit_limit"] = _larger(left["credit_limit"], right["credit_limit"])
    row["account_mask"] = norm_mask(left["account_mask"]) or norm_mask(
        right["account_mask"]
    )
    row["account_responsibility"] = (
        left["account_responsibility"] or right["account_responsibility"]
    )
    row["flag_for_including"] = (
        left["flag_for_including"] or right["flag_for_including"]
    )
    return row


def _larger(left, right):
    if left is None:
        return right
    if right is None:
        return left
    return max(left, right)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge --noinput -v 2`

Expected: PASS, 27 tests

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/household.py sales_app/tests/test_household_merge.py
git commit -m "feat(household): merge two spouses' entries with joint rows counted once"
```

---

## Task 5: Household totals and the view model

**Files:**
- Modify: `sales_app/utils/household.py`
- Test: `sales_app/tests/test_household_merge.py`

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_household_merge.py`:

```python
from sales_app.utils.household import build_profile, household_totals


class TestTotals(SimpleTestCase):
    def test_totals_sum_included_rows_only(self):
        rows = [
            _row(balance=Decimal("100.00"), payment=Decimal("10.00"), included=True),
            _row(balance=Decimal("500.00"), payment=Decimal("50.00"), included=False),
        ]
        totals = household_totals(rows)
        self.assertEqual(totals["balance"], Decimal("100.00"))
        self.assertEqual(totals["payment"], Decimal("10.00"))

    def test_a_joint_row_is_counted_once_not_twice(self):
        rows = [_row(balance=Decimal("402199.00"), payment=Decimal("2019.00"),
                     included=True, joint=True)]
        totals = household_totals(rows)
        self.assertEqual(totals["balance"], Decimal("402199.00"))

    def test_totals_are_broken_out_by_category(self):
        rows = [
            _row(category="mortgage", balance=Decimal("400000.00"),
                 payment=Decimal("2000.00"), included=True),
            _row(category="revolving", balance=Decimal("1000.00"),
                 payment=Decimal("40.00"), included=True),
        ]
        totals = household_totals(rows)
        self.assertEqual(totals["by_category"]["mortgage"]["balance"],
                         Decimal("400000.00"))
        self.assertEqual(totals["by_category"]["revolving"]["payment"],
                         Decimal("40.00"))

    def test_empty_rows_give_zero_not_none(self):
        totals = household_totals([])
        self.assertEqual(totals["balance"], Decimal("0"))
        self.assertEqual(totals["payment"], Decimal("0"))
        self.assertEqual(totals["by_category"], {})

    def test_missing_amounts_are_treated_as_zero(self):
        rows = [_row(balance=None, payment=None, included=True)]
        totals = household_totals(rows)
        self.assertEqual(totals["balance"], Decimal("0"))


def _row(category="revolving", balance=None, payment=None, included=True,
         joint=False):
    return {
        "category": category,
        "lender": "Test Lender",
        "balance_amount": balance,
        "payment_amount": payment,
        "credit_limit": None,
        "account_mask": None,
        "account_responsibility": None,
        "flag_for_including": included,
        "is_joint": joint,
        "sources": [{"user_id": 100, "entry_id": 1}],
    }


class TestBuildProfile(SimpleTestCase):
    def test_profile_groups_rows_by_category_and_counts_joints(self):
        left = [entry(entry_id=1, user_id=100, account_mask="X9968")]
        right = [entry(entry_id=2, user_id=200, account_mask="X9968")]
        profile = build_profile(left, right)
        self.assertEqual(profile["joint_count"], 1)
        self.assertIn("revolving", profile["rows_by_category"])
        self.assertEqual(len(profile["rows_by_category"]["revolving"]), 1)

    def test_profile_reports_which_sides_have_data(self):
        # The launch state: 0 of 17,310 linkable households have data on both
        # sides, so a half-empty household is the primary visual.
        profile = build_profile([entry(entry_id=1, user_id=100)], [])
        self.assertTrue(profile["left_has_data"])
        self.assertFalse(profile["right_has_data"])

    def test_profile_on_two_empty_sides_is_safe(self):
        profile = build_profile([], [])
        self.assertEqual(profile["joint_count"], 0)
        self.assertEqual(profile["rows_by_category"], {})
        self.assertEqual(profile["totals"]["balance"], Decimal("0"))
        self.assertFalse(profile["left_has_data"])
        self.assertFalse(profile["right_has_data"])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge --noinput -v 2`

Expected: FAIL — `ImportError: cannot import name 'build_profile'`

- [ ] **Step 3: Write minimal implementation**

Append to `sales_app/utils/household.py`:

```python
from decimal import Decimal

CATEGORY_ORDER = [
    "mortgage",
    "second_mortgage",
    "heloc",
    "auto_loan",
    "student_loan",
    "installment",
    "revolving",
]


def household_totals(rows):
    """Sum included rows. A joint row is one row, so it is counted once."""
    total_balance = Decimal("0")
    total_payment = Decimal("0")
    by_category = {}

    for row in rows:
        if not row["flag_for_including"]:
            continue
        balance = row["balance_amount"] or Decimal("0")
        payment = row["payment_amount"] or Decimal("0")
        total_balance += balance
        total_payment += payment

        bucket = by_category.setdefault(
            row["category"], {"balance": Decimal("0"), "payment": Decimal("0")}
        )
        bucket["balance"] += balance
        bucket["payment"] += payment

    return {
        "balance": total_balance,
        "payment": total_payment,
        "by_category": by_category,
    }


def build_profile(left_entries, right_entries):
    """The complete view model for one household page.

    Pure: takes two lists of entry dicts, returns nested plain data. The view
    converts model instances in and renders the result out.
    """
    rows = merge_entries(left_entries, right_entries)

    rows_by_category = {}
    for row in rows:
        rows_by_category.setdefault(row["category"], []).append(row)

    ordered = {}
    for category in CATEGORY_ORDER:
        if category in rows_by_category:
            ordered[category] = rows_by_category.pop(category)
    ordered.update(rows_by_category)

    return {
        "rows": rows,
        "rows_by_category": ordered,
        "totals": household_totals(rows),
        "joint_count": sum(1 for row in rows if row["is_joint"]),
        "left_has_data": bool(left_entries),
        "right_has_data": bool(right_entries),
    }


def entry_as_dict(entry):
    """Adapt a SoftPullEntry model instance to the plain dict used here.

    Lives in this module so the shape is defined in exactly one place, but
    takes a duck-typed object so the tests never need the ORM.
    """
    return {
        "entry_id": entry.id,
        "user_id": entry.user_id,
        "category": entry.category,
        "lender": entry.lender,
        "balance_amount": entry.balance_amount,
        "payment_amount": entry.payment_amount,
        "credit_limit": entry.credit_limit,
        "account_mask": entry.account_mask,
        "account_responsibility": entry.account_responsibility,
        "flag_for_including": entry.flag_for_including,
    }
```

Move the `from decimal import Decimal` line to the top of the file with the other imports.

- [ ] **Step 4: Run test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge --noinput -v 2`

Expected: PASS, 35 tests

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/household.py sales_app/tests/test_household_merge.py
git commit -m "feat(household): build the household view model with totals"
```

---

## Task 6: Household models and migration

**Files:**
- Modify: `sales_app/models.py` (append after `PreFiPrequalification`, which ends around line 740)
- Create: `sales_app/migrations/0017_household.py`
- Test: `sales_app/tests/test_household_linking.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_household_linking.py`:

```python
"""Tests for household linking: the models, the constraint, and the command.

TestCase (not SimpleTestCase) -- these need the database. Run this module by
name; never run the full suite, which hangs in test_database.
"""

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from sales_app.models import Household, HouseholdMember


class TestHouseholdModels(TestCase):
    def test_a_household_holds_two_members(self):
        household = Household.objects.create()
        HouseholdMember.objects.create(
            household=household, user_id=100, role="primary",
            link_source="auto_address_spouse_name",
        )
        HouseholdMember.objects.create(
            household=household, user_id=200, role="spouse",
            link_source="auto_address_spouse_name",
        )
        self.assertEqual(household.members.count(), 2)

    def test_a_user_cannot_be_in_two_active_households(self):
        first = Household.objects.create()
        second = Household.objects.create()
        HouseholdMember.objects.create(
            household=first, user_id=100, role="primary",
            link_source="auto_address_spouse_name",
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                HouseholdMember.objects.create(
                    household=second, user_id=100, role="primary",
                    link_source="auto_address_spouse_name",
                )

    def test_an_unlinked_member_frees_the_user_to_relink(self):
        first = Household.objects.create()
        second = Household.objects.create()
        HouseholdMember.objects.create(
            household=first, user_id=100, role="primary",
            link_source="auto_address_spouse_name",
            unlinked_at=timezone.now(), unlinked_by="rep@example.com",
        )
        # Must not raise: the partial unique constraint only covers active rows.
        HouseholdMember.objects.create(
            household=second, user_id=100, role="primary", link_source="manual",
        )
        self.assertEqual(
            HouseholdMember.objects.filter(user_id=100).count(), 2
        )
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking --noinput -v 2`

Expected: FAIL — `ImportError: cannot import name 'Household' from 'sales_app.models'`

- [ ] **Step 3: Write the models**

Append to `sales_app/models.py`:

```python
class Household(models.Model):
    """Two client files belonging to one household.

    Sidecar table rather than columns on Users, because Users is
    managed=False. Same pattern SoftPullEntry and PreFiPrequalification
    established.

    A household owns no financial data of its own. The household view is a
    read-time projection over its members' intact files -- see
    sales_app/utils/household.py.
    """

    id = models.BigAutoField(primary_key=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "households"
        managed = True

    def __str__(self):
        return f"Household #{self.id}"

    @property
    def active_members(self):
        return self.members.filter(unlinked_at__isnull=True).order_by("user_id")


class HouseholdMember(models.Model):
    """One client file's membership of a household.

    Rows are never deleted. An unlink sets unlinked_at, which both frees the
    user to be linked elsewhere and stops link_households from recreating the
    pair on its next run.
    """

    class Role(models.TextChoices):
        PRIMARY = "primary", "Primary"
        SPOUSE = "spouse", "Spouse"

    class LinkSource(models.TextChoices):
        AUTO = "auto_address_spouse_name", "Matched on address and spouse name"
        MANUAL = "manual", "Linked by a rep"

    id = models.BigAutoField(primary_key=True)
    household = models.ForeignKey(
        Household, on_delete=models.CASCADE, related_name="members"
    )
    user_id = models.IntegerField(help_text="FK to users.user_id")
    role = models.CharField(max_length=10, choices=Role.choices)
    link_source = models.CharField(max_length=30, choices=LinkSource.choices)
    linked_by = models.CharField(
        max_length=254, null=True, blank=True,
        help_text="Rep who linked them. Null when matched automatically.",
    )
    linked_at = models.DateTimeField(auto_now_add=True)
    unlinked_at = models.DateTimeField(null=True, blank=True)
    unlinked_by = models.CharField(max_length=254, null=True, blank=True)

    class Meta:
        db_table = "household_members"
        managed = True
        indexes = [
            models.Index(fields=["household"], name="idx_hhmember_household"),
            models.Index(fields=["user_id"], name="idx_hhmember_user"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["user_id"],
                condition=models.Q(unlinked_at__isnull=True),
                name="uniq_active_household_member",
            ),
        ]

    def __str__(self):
        return f"HouseholdMember user={self.user_id} household={self.household_id}"
```

- [ ] **Step 4: Create the migration**

Create `sales_app/migrations/0017_household.py`:

```python
# Household linking for spouse client files.
#
# NOTE: AuthRouter.allow_migrate returns False for sales_app on the "default"
# database (routers/db_router.py:31), so manage.py migrate applies this in the
# TEST database only -- settings.py:179 clears DATABASE_ROUTERS under test.
# Production needs the equivalent SQL applied by hand, exactly as migrations
# 0014 and 0015 were. See the plan's Task 6 Step 6.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0016_consolidate_student_loans"),
    ]

    operations = [
        migrations.CreateModel(
            name="Household",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={"db_table": "households", "managed": True},
        ),
        migrations.CreateModel(
            name="HouseholdMember",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("user_id", models.IntegerField(help_text="FK to users.user_id")),
                ("role", models.CharField(choices=[("primary", "Primary"), ("spouse", "Spouse")], max_length=10)),
                ("link_source", models.CharField(choices=[("auto_address_spouse_name", "Matched on address and spouse name"), ("manual", "Linked by a rep")], max_length=30)),
                ("linked_by", models.CharField(blank=True, help_text="Rep who linked them. Null when matched automatically.", max_length=254, null=True)),
                ("linked_at", models.DateTimeField(auto_now_add=True)),
                ("unlinked_at", models.DateTimeField(blank=True, null=True)),
                ("unlinked_by", models.CharField(blank=True, max_length=254, null=True)),
                ("household", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="members", to="sales_app.household")),
            ],
            options={"db_table": "household_members", "managed": True},
        ),
        migrations.AddIndex(
            model_name="householdmember",
            index=models.Index(fields=["household"], name="idx_hhmember_household"),
        ),
        migrations.AddIndex(
            model_name="householdmember",
            index=models.Index(fields=["user_id"], name="idx_hhmember_user"),
        ),
        migrations.AddConstraint(
            model_name="householdmember",
            constraint=models.UniqueConstraint(
                condition=models.Q(("unlinked_at__isnull", True)),
                fields=("user_id",),
                name="uniq_active_household_member",
            ),
        ),
    ]
```

- [ ] **Step 5: Run test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking --noinput -v 2`

Expected: PASS, 3 tests

If the tables are missing, the keepdb test database has not picked up the new migration. Force a rebuild:

Run: `./.venv/Scripts/python.exe manage.py migrate sales_app 0017 --database=default`

with `DB_HOST` pointed at the test database, **never** production.

- [ ] **Step 6: Record the production SQL**

Create `docs/superpowers/plans/2026-07-29-household-view-prod-migration.sql`:

```sql
-- Apply by hand to the production goodloan RDS at deploy time.
-- AuthRouter blocks sales_app migrations on the default database, so
-- manage.py migrate will NOT create these. Take an RDS snapshot first.

CREATE TABLE IF NOT EXISTS households (
    id          BIGSERIAL PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS household_members (
    id            BIGSERIAL PRIMARY KEY,
    household_id  BIGINT NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    user_id       INTEGER NOT NULL,
    role          VARCHAR(10) NOT NULL,
    link_source   VARCHAR(30) NOT NULL,
    linked_by     VARCHAR(254),
    linked_at     TIMESTAMPTZ NOT NULL,
    unlinked_at   TIMESTAMPTZ,
    unlinked_by   VARCHAR(254)
);

CREATE INDEX IF NOT EXISTS idx_hhmember_household ON household_members (household_id);
CREATE INDEX IF NOT EXISTS idx_hhmember_user      ON household_members (user_id);

CREATE UNIQUE INDEX IF NOT EXISTS uniq_active_household_member
    ON household_members (user_id) WHERE unlinked_at IS NULL;

-- Mark the migration applied so Django does not try again:
INSERT INTO django_migrations (app, name, applied)
VALUES ('sales_app', '0017_household', now())
ON CONFLICT DO NOTHING;
```

- [ ] **Step 7: Commit**

```bash
git add sales_app/models.py sales_app/migrations/0017_household.py \
        sales_app/tests/test_household_linking.py \
        docs/superpowers/plans/2026-07-29-household-view-prod-migration.sql
git commit -m "feat(household): add Household and HouseholdMember models"
```

---

## Task 7: The link_households command

**Files:**
- Create: `sales_app/management/commands/link_households.py`
- Test: `sales_app/tests/test_household_linking.py`

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_household_linking.py`:

```python
from io import StringIO

from django.core.management import call_command

from sales_app.models import FinancialStatus, Users


def make_client(user_id, first, last, address, zip_code, spouse_first):
    """Seed one client file.

    Users and FinancialStatus are managed=False, so Django's test runner does
    NOT create their tables. This works only because keepdb=True runs against
    isa_test_db, where both tables already exist. If these tests fail with
    'relation "users" does not exist', the test database is missing its
    unmanaged tables -- see the local-test-database notes, not this plan.
    """
    Users.objects.create(
        user_id=user_id, first_name=first, last_name=last,
        address=address, zip_code=zip_code, city="San Diego", state="CA",
        email=f"{first.lower()}@example.com", phone_number="6195550100",
    )
    # created_at, new_term_with_goodloan and level are NOT NULL with no default
    # in the legacy financial_status table, even though the managed=False model
    # declares them nullable. The model and the real schema disagree; the table
    # wins. test_database.py:121 and test_soft_pull_update.py:295 do the same.
    FinancialStatus.objects.create(
        user_id=user_id, wife_husband_names=spouse_first,
        created_at=date.today(), new_term_with_goodloan=180, level=1,
    )


class TestLinkHouseholds(TestCase):
    def test_a_mutually_confirmed_pair_is_linked(self):
        make_client(9001, "John", "Smith", "14 Union St", "92101", "Jane")
        make_client(9002, "Jane", "Smith", "14 Union St", "92101", "John")
        call_command("link_households", stdout=StringIO())
        self.assertEqual(Household.objects.count(), 1)
        self.assertEqual(
            set(HouseholdMember.objects.values_list("user_id", flat=True)),
            {9001, 9002},
        )

    def test_a_single_direction_match_is_not_linked(self):
        make_client(9003, "John", "Smith", "20 Union St", "92101", "Jane")
        make_client(9004, "Jane", "Smith", "20 Union St", "92101", "")
        call_command("link_households", stdout=StringIO())
        self.assertEqual(Household.objects.count(), 0)

    def test_an_address_with_three_occupants_is_skipped(self):
        make_client(9005, "John", "Smith", "30 Union St", "92101", "Jane")
        make_client(9006, "Jane", "Smith", "30 Union St", "92101", "John")
        make_client(9007, "Kid", "Smith", "30 Union St", "92101", "")
        call_command("link_households", stdout=StringIO())
        self.assertEqual(Household.objects.count(), 0)

    def test_the_command_is_idempotent(self):
        make_client(9008, "John", "Smith", "40 Union St", "92101", "Jane")
        make_client(9009, "Jane", "Smith", "40 Union St", "92101", "John")
        call_command("link_households", stdout=StringIO())
        call_command("link_households", stdout=StringIO())
        self.assertEqual(Household.objects.count(), 1)
        self.assertEqual(HouseholdMember.objects.count(), 2)

    def test_an_unlinked_pair_is_never_recreated(self):
        make_client(9010, "John", "Smith", "50 Union St", "92101", "Jane")
        make_client(9011, "Jane", "Smith", "50 Union St", "92101", "John")
        call_command("link_households", stdout=StringIO())
        HouseholdMember.objects.update(
            unlinked_at=timezone.now(), unlinked_by="rep@example.com"
        )
        call_command("link_households", stdout=StringIO())
        self.assertEqual(
            HouseholdMember.objects.filter(unlinked_at__isnull=True).count(), 0
        )

    def test_dry_run_writes_nothing(self):
        make_client(9012, "John", "Smith", "60 Union St", "92101", "Jane")
        make_client(9013, "Jane", "Smith", "60 Union St", "92101", "John")
        out = StringIO()
        call_command("link_households", "--dry-run", stdout=out)
        self.assertEqual(Household.objects.count(), 0)
        self.assertIn("1", out.getvalue())

    def test_matching_ignores_case_and_surrounding_whitespace(self):
        make_client(9014, "John", "Smith", " 70 UNION ST ", "92101", " jane ")
        make_client(9015, "Jane", "Smith", "70 union st", "92101", "JOHN")
        call_command("link_households", stdout=StringIO())
        self.assertEqual(Household.objects.count(), 1)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking --noinput -v 2`

Expected: FAIL — `CommandError: Unknown command: 'link_households'`

- [ ] **Step 3: Write the command**

Create `sales_app/management/commands/link_households.py`:

```python
"""Link mutually confirmed spouse pairs into households.

A pair qualifies when both files share a normalised address and ZIP, AND each
file's wife_husband_names equals the other's first_name. That mutual agreement
across two independent fields is what makes the match trustworthy: 17,310
production pairs qualify, out of 25,194 that merely share an address.

Deliberately NOT linked:
  - single-direction confirmations (only one file names the other)
  - bare address matches with no name corroboration
  - any address with 3+ occupants -- roommates and multi-generational homes
    are where a wrong link is most likely and most confusing

Idempotent. Never recreates a pair a rep has unlinked.

WARNING: .env points at production RDS. Use --dry-run first.
"""

from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import transaction

from sales_app.models import FinancialStatus, Household, HouseholdMember, Users


def _norm(value):
    if value is None:
        return ""
    return " ".join(str(value).strip().lower().split())


class Command(BaseCommand):
    help = "Link mutually confirmed spouse pairs into households."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true",
            help="Report what would be linked without writing anything.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]

        spouse_by_user = dict(
            FinancialStatus.objects.exclude(wife_husband_names__isnull=True)
            .values_list("user_id", "wife_husband_names")
        )

        by_address = defaultdict(list)
        fields = ("user_id", "first_name", "address", "zip_code")
        for user_id, first_name, address, zip_code in (
            Users.objects.exclude(address__isnull=True)
            .exclude(address="")
            .values_list(*fields)
            .iterator(chunk_size=2000)
        ):
            by_address[(_norm(address), _norm(zip_code))].append(
                (user_id, _norm(first_name))
            )

        already_linked = set(
            HouseholdMember.objects.filter(unlinked_at__isnull=True)
            .values_list("user_id", flat=True)
        )
        ever_unlinked = set(
            HouseholdMember.objects.filter(unlinked_at__isnull=False)
            .values_list("user_id", flat=True)
        )

        pairs = []
        skipped_crowded = 0
        for occupants in by_address.values():
            if len(occupants) != 2:
                if len(occupants) > 2:
                    skipped_crowded += 1
                continue

            (a_id, a_first), (b_id, b_first) = occupants
            a_names_b = _norm(spouse_by_user.get(a_id)) == b_first and b_first
            b_names_a = _norm(spouse_by_user.get(b_id)) == a_first and a_first
            if not (a_names_b and b_names_a):
                continue

            if a_id in already_linked or b_id in already_linked:
                continue
            if a_id in ever_unlinked or b_id in ever_unlinked:
                continue

            pairs.append(tuple(sorted((a_id, b_id))))

        self.stdout.write(
            f"{len(pairs)} households to link "
            f"({skipped_crowded} crowded addresses skipped)"
        )

        if dry_run:
            self.stdout.write("--dry-run: nothing written")
            return

        created = 0
        for primary_id, spouse_id in pairs:
            with transaction.atomic():
                household = Household.objects.create()
                HouseholdMember.objects.create(
                    household=household, user_id=primary_id,
                    role=HouseholdMember.Role.PRIMARY,
                    link_source=HouseholdMember.LinkSource.AUTO,
                )
                HouseholdMember.objects.create(
                    household=household, user_id=spouse_id,
                    role=HouseholdMember.Role.SPOUSE,
                    link_source=HouseholdMember.LinkSource.AUTO,
                )
            created += 1

        self.stdout.write(self.style.SUCCESS(f"Linked {created} households"))
```

- [ ] **Step 4: Run test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking --noinput -v 2`

Expected: PASS, 10 tests

- [ ] **Step 5: Clean the test database**

The tests create rows in `isa_test_db`, which is shared with manual browser testing. Confirm no strays remain:

Run: `./.venv/Scripts/python.exe manage.py shell -c "from sales_app.models import Household; print(Household.objects.count())"`

with `DB_HOST` pointed at the test database. Expected: `0` (Django rolls back `TestCase` transactions).

- [ ] **Step 6: Commit**

```bash
git add sales_app/management/commands/link_households.py \
        sales_app/tests/test_household_linking.py
git commit -m "feat(household): add link_households command for confirmed pairs"
```

---

## Task 8: The household view

**Files:**
- Modify: `sales_app/views.py` (append near `soft_pull_view`, around line 5272)
- Modify: `sales_app/urls.py` (after line 80)
- Test: `sales_app/tests/test_household_linking.py`

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_household_linking.py`:

```python
from django.urls import reverse

from auth_app.models import InternalUser
from sales_app.models import SoftPullEntry


class TestHouseholdView(TestCase):
    def setUp(self):
        self.rep = InternalUser.objects.create_user(
            username="rep@example.com", password="test-pass-12345"
        )
        self.client.force_login(self.rep)
        make_client(9100, "John", "Smith", "80 Union St", "92101", "Jane")
        make_client(9101, "Jane", "Smith", "80 Union St", "92101", "John")
        call_command("link_households", stdout=StringIO())
        self.household = Household.objects.get()

    def test_the_page_renders_for_a_linked_household(self):
        response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "John")
        self.assertContains(response, "Jane")

    def test_a_joint_account_is_counted_once_in_the_totals(self):
        for user_id in (9100, 9101):
            SoftPullEntry.objects.create(
                user_id=user_id, category="mortgage",
                lender="EXAMPLE MORTGAGE LLC",
                balance_amount=Decimal("402199.00"),
                payment_amount=Decimal("2019.00"),
                flag_for_including=True,
            )
        response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )
        profile = response.context["profile"]
        self.assertEqual(profile["joint_count"], 1)
        self.assertEqual(profile["totals"]["balance"], Decimal("402199.00"))

    def test_an_unknown_household_404s(self):
        response = self.client.get(reverse("household_view", args=[999999]))
        self.assertEqual(response.status_code, 404)

    def test_unlink_marks_both_members_and_redirects(self):
        response = self.client.post(
            reverse("household_unlink", args=[self.household.id])
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            HouseholdMember.objects.filter(unlinked_at__isnull=True).count(), 0
        )

    def test_unlink_rejects_GET(self):
        response = self.client.get(
            reverse("household_unlink", args=[self.household.id])
        )
        self.assertEqual(response.status_code, 405)

    def test_the_page_flags_a_shared_contact(self):
        # 1,872 production couples share an email and 3,130 share a phone,
        # which makes per-person consent unattributable from the record alone.
        Users.objects.filter(user_id=9101).update(email="john@example.com")
        response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )
        self.assertTrue(response.context["shared_contact"])
```

Add `from decimal import Decimal` to the imports at the top of this test module.

- [ ] **Step 2: Run test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking --noinput -v 2`

Expected: FAIL — `NoReverseMatch: Reverse for 'household_view' not found`

- [ ] **Step 3: Write the view**

Append to `sales_app/views.py`:

```python
@login_required
def household_view(request, household_id):
    """Merged financial profile for two linked spouse files.

    READ ONLY. This view never writes to soft_pull_entries or
    financial_status. Each entry keeps its own owning user_id; the household
    profile is a projection computed on render. See the spec for why a
    materialised merge is unsafe here.
    """
    from sales_app.models import Household, SoftPullEntry, Users
    from sales_app.utils.household import build_profile, entry_as_dict

    household = get_object_or_404(Household, pk=household_id)
    members = list(household.active_members)
    if len(members) != 2:
        raise Http404("Household has no active pair.")

    users_by_id = {
        u.user_id: u
        for u in Users.objects.filter(
            user_id__in=[m.user_id for m in members]
        )
    }

    entry_lists = []
    for member in members:
        entries = SoftPullEntry.objects.filter(user_id=member.user_id).order_by(
            "category", "id"
        )
        entry_lists.append([entry_as_dict(e) for e in entries])

    profile = build_profile(entry_lists[0], entry_lists[1])

    member_context = []
    for member, entries in zip(members, entry_lists):
        user = users_by_id.get(member.user_id)
        member_context.append(
            {
                "user_id": member.user_id,
                "role": member.role,
                "user": user,
                "has_data": bool(entries),
            }
        )

    emails = [
        (m["user"].email or "").strip().lower()
        for m in member_context
        if m["user"] and m["user"].email
    ]
    phones = [
        str(m["user"].phone_number or "").strip()
        for m in member_context
        if m["user"] and m["user"].phone_number
    ]
    shared_contact = (len(emails) == 2 and emails[0] == emails[1]) or (
        len(phones) == 2 and phones[0] == phones[1]
    )

    return render(
        request,
        "household.html",
        {
            "household": household,
            "members": member_context,
            "profile": profile,
            "shared_contact": shared_contact,
            "link_source": members[0].link_source,
        },
    )


@login_required
@require_http_methods(["POST"])
def household_unlink(request, household_id):
    """Mark every active member of this household unlinked.

    Rows are never deleted: the tombstone is what stops link_households from
    recreating the pair on its next run.
    """
    from sales_app.models import Household

    household = get_object_or_404(Household, pk=household_id)
    first_member = household.active_members.first()
    household.members.filter(unlinked_at__isnull=True).update(
        unlinked_at=timezone.now(), unlinked_by=request.user.get_username()
    )
    target = first_member.user_id if first_member else None
    if target:
        return redirect("user_detail", user_id=target)
    return redirect("index")
```

`render` and `get_object_or_404` (`views.py:32`), `redirect` (`:33`), and
`timezone` are already imported. **`Http404` is not** — line 41 imports only
`HttpResponse` and `JsonResponse`. Change it to:

```python
from django.http import Http404, HttpResponse, JsonResponse
```

- [ ] **Step 4: Add the routes**

In `sales_app/urls.py`, after line 80:

```python
    path("household/<int:household_id>/", views.household_view, name="household_view"),
    path("household/<int:household_id>/unlink/", views.household_unlink, name="household_unlink"),
```

- [ ] **Step 5: Run test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking --noinput -v 2`

Expected: PASS, 16 tests

- [ ] **Step 6: Commit**

```bash
git add sales_app/views.py sales_app/urls.py sales_app/tests/test_household_linking.py
git commit -m "feat(household): add the read-only household view and unlink"
```

---

## Task 9: The household template

**Files:**
- Create: `templates/household.html`

- [ ] **Step 1: Write the template**

Create `templates/household.html`.

**This codebase has no template inheritance.** There is no `base.html`; every
template is a standalone HTML document that loads Bootstrap 4 from the CDN and
repeats the navbar. Do not add a base template as part of this work — matching
the existing convention keeps the diff reviewable.

```html
{% load static %}
{% load humanize %}
<!DOCTYPE html>
<html>
  <head>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Household</title>
    <link rel="stylesheet"
          href="https://stackpath.bootstrapcdn.com/bootstrap/4.5.0/css/bootstrap.min.css">
  </head>
  <body>
    <nav class="navbar navbar-expand-md navbar-light bg-light">
      <a class="navbar-brand" href="/">GoodLoan Sales Portal</a>
    </nav>

<div class="container-fluid soft-pull-credit">

  <h1 class="mb-1">Household</h1>
  <p class="text-muted">
    Linked automatically: both files share an address and each names the other
    as spouse.
    <form method="post" action="{% url 'household_unlink' household.id %}"
          class="d-inline">
      {% csrf_token %}
      <button type="submit" class="btn btn-link btn-sm p-0 align-baseline">
        Unlink
      </button>
    </form>
  </p>

  {% if shared_contact %}
  <div class="alert alert-warning">
    Both files share a contact detail. Confirm each person gave consent
    personally before running a second soft pull.
  </div>
  {% endif %}

  <div class="row mb-4">
    {% for member in members %}
    <div class="col-md-6">
      <div class="card h-100">
        <div class="card-body">
          <h5 class="card-title">
            {{ member.user.first_name }} {{ member.user.last_name }}
            <small class="text-muted">({{ member.role }})</small>
          </h5>
          {% if member.has_data %}
            <p class="mb-0">Soft-pull data on file.</p>
          {% else %}
            <p class="mb-2 text-muted">No soft-pull data.</p>
            <a href="{% url 'soft_pull_view' member.user_id %}"
               class="btn btn-primary btn-sm">Run Pre-Fi</a>
          {% endif %}
        </div>
      </div>
    </div>
    {% endfor %}
  </div>

  {% if profile.joint_count %}
  <p class="text-muted">
    {{ profile.joint_count }} account{{ profile.joint_count|pluralize }}
    appear on both reports and {{ profile.joint_count|pluralize:"is,are" }}
    counted once.
  </p>
  {% endif %}

  {% for category, rows in profile.rows_by_category.items %}
  <div class="card mb-3">
    <div class="card-header text-uppercase">
      {{ category }} ({{ rows|length }})
    </div>
    <div class="card-body p-0">
      <table class="table mb-0">
        <thead>
          <tr>
            <th>Account</th><th>Balance</th><th>Payment</th><th></th>
          </tr>
        </thead>
        <tbody>
          {% for row in rows %}
          <tr{% if not row.flag_for_including %} class="text-muted"{% endif %}>
            <td>
              {{ row.lender|default:"(no lender)" }}
              {% if row.account_mask %}
                <small class="text-muted">{{ row.account_mask }}</small>
              {% endif %}
            </td>
            <td>${{ row.balance_amount|default_if_none:0|floatformat:2|intcomma }}</td>
            <td>${{ row.payment_amount|default_if_none:0|floatformat:2|intcomma }}</td>
            <td>
              {% if row.is_joint %}
                <span class="badge badge-info">counted once — joint</span>
              {% endif %}
            </td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
    </div>
  </div>
  {% empty %}
  <div class="alert alert-info">
    Neither file has soft-pull data yet. Run Pre-Fi for each person above.
  </div>
  {% endfor %}

  <div class="card">
    <div class="card-body d-flex justify-content-between">
      <strong>HOUSEHOLD TOTAL</strong>
      <span>
        ${{ profile.totals.balance|floatformat:2|intcomma }} balance ·
        ${{ profile.totals.payment|floatformat:2|intcomma }} monthly
      </span>
    </div>
  </div>

</div>

  </body>
</html>
```

Note: `django.contrib.humanize` is already in `INSTALLED_APPS` (`settings.py:100`),
so `{% load humanize %}` and `|intcomma` work without further setup.

- [ ] **Step 2: Verify the page renders**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking.TestHouseholdView --noinput -v 2`

Expected: PASS, 6 tests. `assertContains` proves the template compiled and rendered both members.

- [ ] **Step 3: Commit**

```bash
git add templates/household.html
git commit -m "feat(household): add the household profile template"
```

---

## Task 10: Link to the household from the client detail page

**Files:**
- Modify: `sales_app/views.py` (`user_detail`)
- Modify: `templates/user_detail.html`
- Test: `sales_app/tests/test_household_linking.py`

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_household_linking.py`, inside `TestHouseholdView`:

```python
    def test_client_detail_exposes_the_household_link(self):
        response = self.client.get(reverse("user_detail", args=[9100]))
        self.assertEqual(
            response.context["household_id"], self.household.id
        )

    def test_client_detail_has_no_household_when_unlinked(self):
        make_client(9200, "Solo", "Person", "90 Union St", "92101", "")
        response = self.client.get(reverse("user_detail", args=[9200]))
        self.assertIsNone(response.context["household_id"])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking --noinput -v 2`

Expected: FAIL — `KeyError: 'household_id'`

- [ ] **Step 3: Add the context**

In `sales_app/views.py`, inside `user_detail`, before the `render(...)` call, add:

```python
    from sales_app.models import HouseholdMember

    household_membership = (
        HouseholdMember.objects.filter(
            user_id=user_id, unlinked_at__isnull=True
        )
        .values_list("household_id", flat=True)
        .first()
    )
```

and add `"household_id": household_membership,` to the context dict passed to `render`.

- [ ] **Step 4: Add the link to the template**

In `templates/user_detail.html`, inside the main client header block:

```html
{% if household_id %}
<a href="{% url 'household_view' household_id %}" class="btn btn-outline-primary btn-sm">
  View household
</a>
{% endif %}
```

- [ ] **Step 5: Run test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking --noinput -v 2`

Expected: PASS, 18 tests

- [ ] **Step 6: Commit**

```bash
git add sales_app/views.py templates/user_detail.html \
        sales_app/tests/test_household_linking.py
git commit -m "feat(household): link to the household from client detail"
```

---

## Task 11: Full-module verification

**Files:** none changed.

- [ ] **Step 1: Run both new modules together**

Run:
```
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge sales_app.tests.test_household_linking --noinput -v 2
```

Expected: PASS, 71 tests, 0 failures. (Grew past the planned 53 as review rounds added regression tests.)

- [ ] **Step 2: Confirm nothing existing regressed**

Run:
```
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_endpoint sales_app.tests.test_soft_pull_update --noinput -v 2
```

Expected: same results as before this branch. `test_prefi_endpoint` + `test_soft_pull_update` + `test_student_loan_consolidation` = 63 green, matching the pre-branch baseline. Do **not** run the full suite.

- [ ] **Step 3: Commit any fixes**

```bash
git add -A
git commit -m "test(household): verify merge and linking modules together"
```

---

## Deployment notes

1. Take an RDS snapshot before touching production. The prior Pre-Fi work retained `goodloan-prefi-premig-20260724` for exactly this reason.
2. Apply `docs/superpowers/plans/2026-07-29-household-view-prod-migration.sql` by hand. `manage.py migrate` will **not** create these tables on production — `AuthRouter.allow_migrate` blocks it.
3. Run `link_households --dry-run` first, confirm the count, then run it for
   real. **This must come after step 2** — the command queries
   `household_members`, so it fails with `relation "household_members" does not
   exist` if the tables are not there yet. Expect approximately
   `17310 households to link`. Investigate before running it for real if the
   number differs materially; the spec's counts were taken 2026-07-29.
4. Deploy through the `beanstalk` branch. `main` does not auto-deploy.
5. Verify with `aws elasticbeanstalk describe-environments`, not the CI watcher's exit code — it has returned 0 for a failed deploy before.
6. An Elastic Beanstalk environment-variable change blanks collected static files. If you change any env var, redeploy so the predeploy `collectstatic` confighook runs.

## Out of scope — do not let these creep in

- The savings engine, `FinancialStatus` totals, client email, and PDF book stay per client. Household numbers are displayed only.
- No repair of the 97 existing single-file duplicate rows.
- No fix for the 124986 rendering defect (17 rows shown against 13 stored).
- No bulk or automatic Pre-Fi pulling. Every call stays rep-initiated with per-person consent.
- No households larger than two.
