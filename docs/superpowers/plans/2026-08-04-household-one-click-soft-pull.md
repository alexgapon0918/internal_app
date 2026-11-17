# One-Click Household Soft Pull Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One action on either spouse's page pulls both credit reports and leaves the household view populated, with `View household` sitting next to the button that produced the data.

**Architecture:** A shared `_household_partner()` lookup makes every touchpoint symmetric between the two spouses. The consent modal grows one checkbox per person so each Pre-Fi call keeps its own truthful FCRA audit row. The partner's pull is persisted server-side via a token-based upsert that preserves the rep's include/exclude decisions and never touches `FinancialStatus`.

**Tech Stack:** Django 4 (function-based views in `sales_app/views.py`), Django templates with Bootstrap 4 + jQuery modals, vanilla `fetch` in `templates/soft_pull.html`, PostgreSQL, `unittest`-style Django tests.

**Design spec:** `docs/superpowers/specs/2026-08-04-household-one-click-soft-pull-design.md`

---

## Environment

Test DB is `isa_test_db` on port **5433** (not 5432); `DB_*_FOR_TEST` keys are already in `.env`.

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull
```

**Never run `manage.py test sales_app`** — `sales_app.tests.test_database` hangs at 100% CPU on an unguarded amortization loop. Run modules individually.

**`.env` points at PRODUCTION RDS.** Only `manage.py test` switches to the test block (`'test' in sys.argv`). Never run `runserver`/`shell`/`migrate` without inline `DB_*` overrides.

## File Structure

| File | Responsibility |
| --- | --- |
| `sales_app/views.py` | `_household_partner`, `_household_autosave_allowed`, `_apply_soft_pull_row`, autosave branch in `prefi_prequalify`, partner in `soft_pull_view` context |
| `templates/user_detail.html` | Move `View household` next to `Update Data From SoftPull` |
| `templates/soft_pull.html` | Two-checkbox consent modal + sequential-pull JS |
| `sales_app/tests/test_household_soft_pull.py` | **New.** All tests for this feature |

---

### Task 1: `_household_partner` lookup

**Files:**
- Modify: `sales_app/views.py` (add above `soft_pull_view`, ~line 5333)
- Test: `sales_app/tests/test_household_soft_pull.py` (create)

- [ ] **Step 1: Write the failing tests**

Create `sales_app/tests/test_household_soft_pull.py`:

```python
"""Tests for the one-click household soft pull.

These need a database (household_members, users), so they are TestCase rather
than SimpleTestCase. Run this module on its own -- the full sales_app suite
never finishes because test_database hangs.
"""

from django.test import TestCase

from sales_app.models import Household, HouseholdMember, Users
from sales_app.views import _household_partner


def make_user(user_id, first_name, last_name="Tester"):
    return Users.objects.create(
        user_id=user_id, first_name=first_name, last_name=last_name,
        address="14 COPPER LOOP", zip_code=27332,
    )


def link(user_a, user_b):
    household = Household.objects.create()
    HouseholdMember.objects.create(
        household=household, user_id=user_a,
        role=HouseholdMember.Role.PRIMARY,
        link_source=HouseholdMember.LinkSource.AUTO,
    )
    HouseholdMember.objects.create(
        household=household, user_id=user_b,
        role=HouseholdMember.Role.SPOUSE,
        link_source=HouseholdMember.LinkSource.AUTO,
    )
    return household


class TestHouseholdPartner(TestCase):
    def test_partner_is_symmetric(self):
        # role is assigned by user_id order and means nothing financially, so
        # the answer must not depend on which spouse you ask from.
        make_user(98866, "JAMES")
        make_user(270845, "Rebecca")
        household = link(98866, 270845)

        hh_id, partner = _household_partner(98866)
        self.assertEqual(hh_id, household.id)
        self.assertEqual(partner.user_id, 270845)

        hh_id, partner = _household_partner(270845)
        self.assertEqual(hh_id, household.id)
        self.assertEqual(partner.user_id, 98866)

    def test_no_household_returns_none(self):
        make_user(500, "Alone")
        self.assertEqual(_household_partner(500), (None, None))

    def test_an_unlinked_member_has_no_partner(self):
        from django.utils import timezone
        make_user(98866, "JAMES")
        make_user(270845, "Rebecca")
        household = link(98866, 270845)
        HouseholdMember.objects.filter(
            household=household, user_id=270845
        ).update(unlinked_at=timezone.now())
        self.assertEqual(_household_partner(98866), (None, None))

    def test_a_missing_partner_user_row_returns_none(self):
        make_user(98866, "JAMES")
        link(98866, 999999)  # no Users row for 999999
        self.assertEqual(_household_partner(98866), (None, None))
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull`
Expected: FAIL — `ImportError: cannot import name '_household_partner' from 'sales_app.views'`

- [ ] **Step 3: Write the implementation**

In `sales_app/views.py`, directly above `@login_required def soft_pull_view`:

```python
def _household_partner(user_id):
    """The other active member of this user's household.

    Returns (household_id, partner Users row) or (None, None).

    Never branches on HouseholdMember.role. role is assigned by user_id order
    (lower = primary) and carries no financial meaning, so keying off it would
    make the feature behave differently depending on which spouse's file was
    created first. The only distinction is the page you are on versus the other
    member.

    household_members was created by hand-applied SQL rather than manage.py
    migrate (AuthRouter.allow_migrate returns False for sales_app on the
    default database), so a missing table degrades to "no household" rather
    than 500ing the page.
    """
    from sales_app.models import HouseholdMember, Users

    try:
        household_id = (
            HouseholdMember.objects.filter(
                user_id=user_id, unlinked_at__isnull=True
            )
            .values_list("household_id", flat=True)
            .first()
        )
        if not household_id:
            return (None, None)

        partner_ids = list(
            HouseholdMember.objects.filter(
                household_id=household_id, unlinked_at__isnull=True
            )
            .exclude(user_id=user_id)
            .values_list("user_id", flat=True)
        )
        # A household with anything other than exactly one other active member
        # is not a pair, and every downstream assumption here needs a pair.
        if len(partner_ids) != 1:
            return (None, None)

        partner = Users.objects.filter(user_id=partner_ids[0]).first()
        if partner is None:
            return (None, None)
        return (household_id, partner)
    except Exception:
        logger.warning("household_members unavailable", exc_info=True)
        return (None, None)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull`
Expected: `Ran 4 tests` / `OK`

- [ ] **Step 5: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_household_soft_pull.py
git commit -m "feat(household): add symmetric partner lookup"
```

---

### Task 2: Autosave authorisation check

**Files:**
- Modify: `sales_app/views.py` (directly below `_household_partner`)
- Test: `sales_app/tests/test_household_soft_pull.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_household_soft_pull.py`:

```python
from sales_app.views import _household_autosave_allowed


class TestAutosaveAuthorisation(TestCase):
    """Without this check, autosave against an arbitrary user_id is a way to
    write soft-pull rows into any client's file."""

    def setUp(self):
        make_user(98866, "JAMES")
        make_user(270845, "Rebecca")
        make_user(500, "Stranger")
        self.household = link(98866, 270845)

    def test_the_real_pair_is_allowed(self):
        self.assertTrue(
            _household_autosave_allowed(self.household.id, 98866, 270845)
        )
        self.assertTrue(
            _household_autosave_allowed(self.household.id, 270845, 98866)
        )

    def test_an_unrelated_target_is_refused(self):
        self.assertFalse(
            _household_autosave_allowed(self.household.id, 98866, 500)
        )

    def test_the_same_user_twice_is_refused(self):
        self.assertFalse(
            _household_autosave_allowed(self.household.id, 98866, 98866)
        )

    def test_a_missing_household_id_is_refused(self):
        self.assertFalse(_household_autosave_allowed(None, 98866, 270845))

    def test_an_unknown_household_is_refused(self):
        self.assertFalse(_household_autosave_allowed(999999, 98866, 270845))

    def test_an_unlinked_member_is_refused(self):
        from django.utils import timezone
        HouseholdMember.objects.filter(
            household=self.household, user_id=270845
        ).update(unlinked_at=timezone.now())
        self.assertFalse(
            _household_autosave_allowed(self.household.id, 98866, 270845)
        )
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull`
Expected: FAIL — `ImportError: cannot import name '_household_autosave_allowed'`

- [ ] **Step 3: Write the implementation**

In `sales_app/views.py`, directly below `_household_partner`:

```python
def _household_autosave_allowed(household_id, on_behalf_of, target_user_id):
    """True when household_id's active members are exactly the two ids given.

    The autosave branch of prefi_prequalify writes soft-pull rows for a user
    other than the one whose page the rep is on. This is what stops that being
    a way to write into any client's file: the caller must name a household,
    and that household's active membership must be exactly the pair claimed.
    """
    from sales_app.models import HouseholdMember

    if not household_id or on_behalf_of in (None, ""):
        return False
    try:
        on_behalf_of = int(on_behalf_of)
        target_user_id = int(target_user_id)
    except (TypeError, ValueError):
        return False
    if on_behalf_of == target_user_id:
        return False

    try:
        members = set(
            HouseholdMember.objects.filter(
                household_id=household_id, unlinked_at__isnull=True
            ).values_list("user_id", flat=True)
        )
    except Exception:
        logger.warning("household_members unavailable", exc_info=True)
        return False
    return members == {on_behalf_of, target_user_id}
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull`
Expected: `Ran 10 tests` / `OK`

- [ ] **Step 5: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_household_soft_pull.py
git commit -m "feat(household): add autosave authorisation guard"
```

---

### Task 3: Extract row assignment and stop resetting `flag_for_including`

`save_soft_pull_entry` (~line 5693) and `preview_soft_pull_benefits` (~line 5864) each carry a near-identical copy of this block, and both assign `flag_for_including` *outside* the `if existing:` guard — so any re-pull whose payload omits the flag silently resets the rep's include/exclude decisions to default.

**Files:**
- Modify: `sales_app/views.py` (new helper + both call sites)
- Test: `sales_app/tests/test_household_soft_pull.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_household_soft_pull.py`:

```python
from sales_app.models import SoftPullEntry
from sales_app.views import _apply_soft_pull_row


class TestApplySoftPullRow(TestCase):
    def test_a_new_row_defaults_to_included(self):
        entry = _apply_soft_pull_row(
            SoftPullEntry(),
            {"category": "revolving", "account_name": "AMEX",
             "balance_amount": 100, "payment_amount": 25},
            user_id=98866, user_fin_id=1, is_new=True,
        )
        self.assertTrue(entry.flag_for_including)
        self.assertEqual(entry.lender, "AMEX")

    def test_a_new_student_loan_defaults_to_excluded(self):
        entry = _apply_soft_pull_row(
            SoftPullEntry(),
            {"category": "student_loan", "account_name": "NELNET",
             "balance_amount": 100, "payment_amount": 25},
            user_id=98866, user_fin_id=1, is_new=True,
        )
        self.assertFalse(entry.flag_for_including)

    def test_an_existing_excluded_row_stays_excluded_on_refresh(self):
        # The bug this fixes: a rep excluded this debt, then a re-pull whose
        # payload omits the flag silently switched it back on.
        existing = SoftPullEntry(flag_for_including=False)
        entry = _apply_soft_pull_row(
            existing,
            {"category": "revolving", "account_name": "AMEX",
             "balance_amount": 200, "payment_amount": 30},
            user_id=98866, user_fin_id=1, is_new=False,
        )
        self.assertFalse(entry.flag_for_including)
        self.assertEqual(entry.balance_amount, 200)

    def test_an_explicit_flag_in_the_payload_still_wins(self):
        existing = SoftPullEntry(flag_for_including=False)
        entry = _apply_soft_pull_row(
            existing,
            {"category": "revolving", "account_name": "AMEX",
             "balance_amount": 200, "payment_amount": 30,
             "flag_for_including": True},
            user_id=98866, user_fin_id=1, is_new=False,
        )
        self.assertTrue(entry.flag_for_including)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull`
Expected: FAIL — `ImportError: cannot import name '_apply_soft_pull_row'`

- [ ] **Step 3: Write the helper**

In `sales_app/views.py`, above `save_soft_pull_entry`:

```python
def _apply_soft_pull_row(entry, entry_data, *, user_id, user_fin_id, is_new):
    """Assign one soft-pull row's fields onto a SoftPullEntry.

    Shared by save_soft_pull_entry, preview_soft_pull_benefits and the
    household autosave so the three cannot drift.

    flag_for_including is the rep's include/exclude decision, not report data.
    It is defaulted only for a NEW row; an existing row keeps whatever the rep
    chose unless the payload explicitly carries a value. Assigning the default
    unconditionally -- which every call site used to do -- silently reset every
    exclusion on any re-pull that omitted the flag.

    Does NOT save, and does NOT touch FinancialStatus. Callers that need the
    recompute do it themselves.
    """
    category = entry_data.get("category")
    entry.category = category
    entry.balance_amount = entry_data.get("balance_amount", 0)
    entry.payment_amount = entry_data.get("payment_amount", 0)
    entry.lender = entry_data.get("account_name", "")
    entry.user_id = user_id
    entry.user_fin_id = user_fin_id
    if "flag_for_including" in entry_data:
        entry.flag_for_including = entry_data["flag_for_including"]
    elif is_new:
        entry.flag_for_including = (
            category != SoftPullEntry.Category.STUDENT_LOAN
        )
    entry.subcategory = entry_data.get("subcategory")
    entry.credit_limit = entry_data.get("credit_limit")
    entry.account_responsibility = entry_data.get("account_responsibility")
    entry.account_mask = entry_data.get("account_mask")
    entry.source = entry_data.get("source") or "manual"
    entry.client_token = entry_data.get("client_token")
    entry.save_batch_id = None
    return entry
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull`
Expected: `Ran 14 tests` / `OK`

- [ ] **Step 5: Use the helper in `save_soft_pull_entry`**

In `sales_app/views.py`, replace the block from `entry = existing or form.save(commit=False)` through `entry.save_batch_id = None` (~lines 5693–5712) with:

```python
                                    entry = existing or form.save(commit=False)
                                    _apply_soft_pull_row(
                                        entry, entry_data,
                                        user_id=user_id,
                                        user_fin_id=user_fin_id,
                                        is_new=existing is None,
                                    )
                                    entry.save()
```

Delete the now-duplicated `entry.save()` line that followed the old block.

- [ ] **Step 6: Use the helper in `preview_soft_pull_benefits`**

Replace the block from `entry = existing or form.save(commit=False)` through `entry.save_batch_id = None` (~lines 5864–5883) with:

```python
                entry = existing or form.save(commit=False)
                _apply_soft_pull_row(
                    entry, entry_data,
                    user_id=user_id,
                    user_fin_id=user_fin_id,
                    is_new=existing is None,
                )
                entry.save()
```

Delete the now-duplicated `entry.save()` line that followed.

- [ ] **Step 7: Run the neighbouring suites for regressions**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull sales_app.tests.test_soft_pull_update sales_app.tests.test_student_loan_consolidation`
Expected: `OK`. The student-loan module is included because the defaulting rule it depends on lives in this helper now.

- [ ] **Step 8: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_household_soft_pull.py
git commit -m "fix(soft-pull): stop a re-pull resetting the rep's include flags"
```

---

### Task 4: Persist the partner's rows

**Files:**
- Modify: `sales_app/views.py` (new helper above `prefi_prequalify`)
- Test: `sales_app/tests/test_household_soft_pull.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_household_soft_pull.py`:

```python
from sales_app.models import FinancialStatus
from sales_app.views import _persist_partner_rows


def make_fin(user_id):
    """A FinancialStatus row. The post_save receiver that recomputes cached
    savings aborts the transaction on a bare test DB, so disconnect it."""
    from django.db.models.signals import post_save
    from sales_app.signals import financial_status_refresh_cached_savings
    post_save.disconnect(financial_status_refresh_cached_savings,
                         sender=FinancialStatus)
    try:
        return FinancialStatus.objects.create(
            user_id=user_id, level=1, created_at="2026-08-04T00:00:00Z",
            new_term_with_goodloan=360, home_market_value=0, purchase_price=0,
        )
    finally:
        post_save.connect(financial_status_refresh_cached_savings,
                          sender=FinancialStatus)


ROW = {
    "category": "revolving", "account_name": "AMEX",
    "balance_amount": 100, "payment_amount": 25,
    "client_token": "tok-1", "source": "prefi",
}


class TestPersistPartnerRows(TestCase):
    def setUp(self):
        make_user(270845, "Rebecca")
        self.fin = make_fin(270845)

    def test_rows_are_written_under_the_partners_own_ids(self):
        _persist_partner_rows(270845, [ROW])
        entry = SoftPullEntry.objects.get(user_id=270845)
        self.assertEqual(entry.lender, "AMEX")
        self.assertEqual(entry.user_fin_id, self.fin.financial_status_id)

    def test_a_second_pull_refreshes_rather_than_duplicates(self):
        _persist_partner_rows(270845, [ROW])
        _persist_partner_rows(270845, [dict(ROW, balance_amount=175)])
        self.assertEqual(SoftPullEntry.objects.filter(user_id=270845).count(), 1)
        self.assertEqual(
            SoftPullEntry.objects.get(user_id=270845).balance_amount, 175
        )

    def test_a_refresh_keeps_an_exclusion_the_rep_made(self):
        _persist_partner_rows(270845, [ROW])
        SoftPullEntry.objects.filter(user_id=270845).update(
            flag_for_including=False
        )
        _persist_partner_rows(270845, [dict(ROW, balance_amount=175)])
        self.assertFalse(
            SoftPullEntry.objects.get(user_id=270845).flag_for_including
        )

    def test_a_manual_row_is_never_deleted(self):
        SoftPullEntry.objects.create(
            user_id=270845, user_fin_id=self.fin.financial_status_id,
            category="revolving", lender="HAND ENTERED",
            balance_amount=50, payment_amount=5, source="manual",
        )
        _persist_partner_rows(270845, [ROW])
        self.assertTrue(
            SoftPullEntry.objects.filter(
                user_id=270845, lender="HAND ENTERED"
            ).exists()
        )

    def test_financial_status_is_never_written(self):
        # FinancialStatus has no updated_at, so assert on a debt column the
        # normal save path WOULD recompute. This is the guard that keeps the
        # autosave away from the table where Save once zeroed a real mortgage.
        FinancialStatus.objects.filter(pk=self.fin.pk).update(
            mortgage_monthly_payment=1234
        )
        _persist_partner_rows(270845, [ROW])
        self.assertEqual(
            FinancialStatus.objects.get(pk=self.fin.pk).mortgage_monthly_payment,
            1234,
        )

    def test_a_partner_with_no_financial_status_is_skipped(self):
        make_user(700, "NoFin")
        self.assertEqual(_persist_partner_rows(700, [ROW]), 0)
        self.assertFalse(SoftPullEntry.objects.filter(user_id=700).exists())
```

`FinancialStatus.user` is a ForeignKey to `Users`, so `user_id=` works in both
`create()` and `filter()` — the same form `_soft_pull_entries_for` already uses.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull`
Expected: FAIL — `ImportError: cannot import name '_persist_partner_rows'`

- [ ] **Step 3: Write the implementation**

In `sales_app/views.py`, above `prefi_prequalify`:

```python
def _persist_partner_rows(user_id, rows):
    """Write a household partner's Pre-Fi rows to their own soft_pull_entries.

    Returns the number of rows written.

    Deliberately narrow:

    - Scopes to the partner's LOWEST financial_status_id, the row
      _soft_pull_entries_for selects. Miss this and the rows save but the
      household view cannot see them.
    - Upserts by client_token, so a re-pull refreshes an account in place
      instead of duplicating it.
    - Never deletes. Manual rows carry no token, and an account that dropped
      off the report is a rep's call to remove, not ours.
    - Never touches FinancialStatus. That is where Save previously zeroed real
      debts, and the household view reads soft_pull_entries directly, so the
      recompute buys nothing here. The partner's own page recomputes when a rep
      saves there.
    """
    from sales_app.models import FinancialStatus, SoftPullEntry

    financial_status = (
        FinancialStatus.objects.filter(user_id=user_id)
        .order_by("financial_status_id")
        .first()
    )
    if financial_status is None:
        # Nothing to hang the rows off; the household view would not find them.
        logger.warning("no financial_status for household partner %s", user_id)
        return 0
    user_fin_id = financial_status.financial_status_id

    written = 0
    for entry_data in rows:
        token = entry_data.get("client_token")
        existing = None
        if token:
            existing = SoftPullEntry.objects.filter(
                user_id=user_id, client_token=token
            ).first()
        entry = _apply_soft_pull_row(
            existing or SoftPullEntry(), entry_data,
            user_id=user_id, user_fin_id=user_fin_id,
        )
        entry.save()
        written += 1
    return written
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull`
Expected: `Ran 20 tests` / `OK`

- [ ] **Step 5: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_household_soft_pull.py
git commit -m "feat(household): persist a partner's pulled rows under their own file"
```

---

### Task 5: Wire autosave into `prefi_prequalify`

**Files:**
- Modify: `sales_app/views.py` — `PREFI_DISCLAIMER_VERSION` block (~5928) and `prefi_prequalify` (~5946, plus the success return ~6085)
- Test: `sales_app/tests/test_household_soft_pull.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_household_soft_pull.py`:

```python
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse


class TestPrefiAutosave(TestCase):
    def setUp(self):
        make_user(98866, "JAMES")
        make_user(270845, "Rebecca")
        make_user(500, "Stranger")
        make_fin(270845)
        self.household = link(98866, 270845)
        rep = get_user_model().objects.create_user(
            username="rep", password="pw12345!"
        )
        self.client.force_login(rep)

    def _post(self, target, body):
        return self.client.post(
            f"/user/{target}/soft_pull/prefi/",
            data=json.dumps(body), content_type="application/json",
        )

    @patch("sales_app.views.prefi_client.prequalify")
    @patch("sales_app.views.to_soft_pull_rows")
    def test_autosave_writes_the_partners_rows(self, to_rows, prequalify):
        prequalify.return_value = {"PreQualificationID": "1"}
        to_rows.return_value = [ROW]
        resp = self._post(270845, {
            "consent": True, "disclaimer_version": "v3",
            "autosave": True, "household_id": self.household.id,
            "on_behalf_of": 98866,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["autosaved"], 1)
        self.assertTrue(SoftPullEntry.objects.filter(user_id=270845).exists())

    @patch("sales_app.views.prefi_client.prequalify")
    def test_autosave_for_an_unrelated_user_is_refused_before_any_pull(
        self, prequalify
    ):
        resp = self._post(500, {
            "consent": True, "autosave": True,
            "household_id": self.household.id, "on_behalf_of": 98866,
        })
        self.assertEqual(resp.status_code, 403)
        prequalify.assert_not_called()
        self.assertFalse(SoftPullEntry.objects.filter(user_id=500).exists())

    @patch("sales_app.views.prefi_client.prequalify")
    @patch("sales_app.views.to_soft_pull_rows")
    def test_without_autosave_nothing_is_written(self, to_rows, prequalify):
        prequalify.return_value = {"PreQualificationID": "1"}
        to_rows.return_value = [ROW]
        resp = self._post(270845, {"consent": True})
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("autosaved", resp.json())
        self.assertFalse(SoftPullEntry.objects.filter(user_id=270845).exists())
```

`prefi_client` and `to_soft_pull_rows` are imported inside `prefi_prequalify`;
if patching `sales_app.views.<name>` fails with `AttributeError`, patch the
source module instead (`sales_app.utils.prefi.mapping.to_soft_pull_rows`) and
patch `prefi_client` where it is defined.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull.TestPrefiAutosave`
Expected: FAIL — 403 not returned / `autosaved` missing

- [ ] **Step 3: Add the household disclaimer version**

In `sales_app/views.py`, replace line ~5928:

```python
PREFI_DISCLAIMER_VERSION = "v2"
# Two-borrower household copy is a different disclosure, so it carries its own
# version. The version is stored per PreFiPrequalification row; different text
# must never share a version.
PREFI_DISCLAIMER_VERSION_HOUSEHOLD = "v3"
```

- [ ] **Step 4: Add the authorisation gate**

In `prefi_prequalify`, immediately after the existing `consent` check (~line 5973), before `Users.objects.get`:

```python
    autosave = bool(body.get("autosave"))
    if autosave and not _household_autosave_allowed(
        body.get("household_id"), body.get("on_behalf_of"), user_id
    ):
        return JsonResponse(
            {"error": "Not authorised to save this client's soft pull."},
            status=403,
        )
```

Placing it here means an unauthorised request never reaches the vendor — no
inquiry, no consent row, no cost.

- [ ] **Step 5: Persist on success**

In `prefi_prequalify`, replace the final `return JsonResponse({...})` (~6085) with:

```python
    payload = {
        "rows": rows,
        "warnings": data.get("Errors") or [],
        "summary": {
            "total": len(rows),
            "with_balance": sum(1 for r in rows if r["flag_for_including"]),
            "fico": extract_fico(data),
            "credit_freeze": data.get("CreditFreeze") == "Yes",
            "prequalification_url": data.get("PreQualificationURL"),
        },
    }
    if autosave:
        payload["autosaved"] = _persist_partner_rows(user_id, rows)
    return JsonResponse(payload)
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull`
Expected: `Ran 23 tests` / `OK`

- [ ] **Step 7: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_household_soft_pull.py
git commit -m "feat(household): autosave a partner's pull behind an authorisation gate"
```

---

### Task 6: Put the partner in the soft-pull page context

**Files:**
- Modify: `sales_app/views.py` — `soft_pull_view` (~5337)
- Test: `sales_app/tests/test_household_soft_pull.py`

- [ ] **Step 1: Write the failing test**

```python
class TestSoftPullContext(TestCase):
    def setUp(self):
        make_user(98866, "JAMES")
        make_user(270845, "Rebecca")
        make_fin(98866)
        make_fin(270845)
        self.household = link(98866, 270845)
        rep = get_user_model().objects.create_user(
            username="rep2", password="pw12345!"
        )
        self.client.force_login(rep)

    def test_the_page_knows_the_partner_from_either_side(self):
        for me, them in ((98866, 270845), (270845, 98866)):
            resp = self.client.get(f"/user/{me}/soft_pull/")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.context["household_id"], self.household.id)
            self.assertEqual(
                resp.context["household_partner"].user_id, them
            )
```

Confirm the soft-pull URL with `grep -n "soft_pull" sales_app/urls.py` before
running; use the real path if it differs.

- [ ] **Step 2: Run the test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull.TestSoftPullContext`
Expected: FAIL — `KeyError: 'household_id'`

- [ ] **Step 3: Add the context**

In `soft_pull_view`, after `soft_pull_entries = _soft_pull_entries_for(user_id)`:

```python
    household_id, household_partner = _household_partner(user_id)
    context["household_id"] = household_id
    context["household_partner"] = household_partner
```

- [ ] **Step 4: Run the test to verify it passes**

Expected: `OK`

- [ ] **Step 5: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_household_soft_pull.py
git commit -m "feat(household): expose the partner to the soft-pull page"
```

---

### Task 7: Move the `View household` button

**Files:**
- Modify: `templates/user_detail.html` (~88–95 and ~441–450)

- [ ] **Step 1: Remove it from the heading row**

Replace lines ~88–95:

```html
                    <div class="d-flex justify-content-between align-items-center">
                        <h4>User Details</h4>
                        {% if household_id %}
                        <a href="{% url 'household_view' household_id %}" class="btn btn-outline-primary btn-sm">
                            View household
                        </a>
                        {% endif %}
                    </div>
```

with:

```html
                    <div class="d-flex justify-content-between align-items-center">
                        <h4>User Details</h4>
                    </div>
```

- [ ] **Step 2: Add it below the soft-pull button**

Replace lines ~441–450:

```html
                            <div class="row">
                                <div class="col-md-12">
                                    <a class="btn btn-primary btn-modern btn-block" href="{% url 'soft_pull_view' user.user_id %}">
                                        <img src="{% static 'images/circle-plus.svg' %}"
                                             alt="Add"
                                             class="btn-icon mr-2">
                                        Update Data From SoftPull
                                    </a>
                                </div>
                            </div>
```

with:

```html
                            <div class="row">
                                <div class="col-md-12">
                                    <a class="btn btn-primary btn-modern btn-block" href="{% url 'soft_pull_view' user.user_id %}">
                                        <img src="{% static 'images/circle-plus.svg' %}"
                                             alt="Add"
                                             class="btn-icon mr-2">
                                        Update Data From SoftPull
                                    </a>
                                    {% if household_id %}
                                    <a class="btn btn-outline-primary btn-modern btn-block mt-2"
                                       href="{% url 'household_view' household_id %}">
                                        View household
                                    </a>
                                    {% endif %}
                                </div>
                            </div>
```

- [ ] **Step 3: Verify the template still renders**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_soft_pull`
Expected: `OK` (no template syntax error surfaces at import; the browser check in Task 10 is the real proof)

- [ ] **Step 4: Commit**

```bash
git add templates/user_detail.html
git commit -m "feat(household): move View household next to Update Data From SoftPull"
```

---

### Task 8: Two-checkbox consent modal

**Files:**
- Modify: `templates/soft_pull.html` (~1161–1181)

- [ ] **Step 1: Replace the modal body**

Replace the contents of `<div class="modal-body p-4">` in `#prefiConsentModal` with:

```html
                                            <h4 class="modal-title mb-3 font-weight-bold" id="prefiConsentLabel">Update Soft Credit Pull</h4>
                                            {% if household_partner %}
                                            <!-- FCRA disclaimer copy (disclaimer_version v3, two borrowers).
                                                 When wording changes, bump the version in BOTH the fetch body
                                                 below and views.PREFI_DISCLAIMER_VERSION_HOUSEHOLD. -->
                                            <div class="mb-3" style="max-height: 240px; overflow-y: auto; font-size: 0.9rem;">
                                                <p>By continuing, each borrower checked below authorizes a soft inquiry of their own consumer credit report under the Fair Credit Reporting Act (FCRA). A soft inquiry does not affect a credit score. Check a borrower only if that person has been informed and consents to this inquiry.</p>
                                            </div>
                                            <div class="form-check mb-2">
                                                <input class="form-check-input prefi-consent-box" type="checkbox" id="prefiConsentCheck" data-user-id="{{ user.user_id }}">
                                                <label class="form-check-label" for="prefiConsentCheck">{{ user.first_name }} {{ user.last_name }} agreed to the disclaimer</label>
                                            </div>
                                            <div class="form-check mb-3">
                                                <input class="form-check-input prefi-consent-box" type="checkbox" id="prefiConsentCheckPartner" data-user-id="{{ household_partner.user_id }}">
                                                <label class="form-check-label" for="prefiConsentCheckPartner">{{ household_partner.first_name }} {{ household_partner.last_name }} agreed to the disclaimer</label>
                                            </div>
                                            {% else %}
                                            <!-- FCRA disclaimer copy (disclaimer_version v2). When wording changes, bump the version in BOTH the fetch body below and views.PREFI_DISCLAIMER_VERSION. -->
                                            <div class="mb-3" style="max-height: 240px; overflow-y: auto; font-size: 0.9rem;">
                                                <p>By continuing, the borrower authorizes a soft inquiry of their consumer credit report under the Fair Credit Reporting Act (FCRA). A soft inquiry does not affect the borrower's credit score. The borrower has been informed and consents to this inquiry.</p>
                                            </div>
                                            <div class="form-check mb-3">
                                                <input class="form-check-input prefi-consent-box" type="checkbox" id="prefiConsentCheck" data-user-id="{{ user.user_id }}">
                                                <label class="form-check-label" for="prefiConsentCheck">The borrower agreed to the disclaimer above.</label>
                                            </div>
                                            {% endif %}
                                            <div class="d-flex justify-content-end">
                                                <button type="button" class="btn btn-outline-secondary rounded-pill mr-2" id="prefiConsentCancel">Cancel</button>
                                                <button type="button" class="btn btn-primary rounded-pill" id="prefiConsentRun" disabled>Run pull</button>
                                            </div>
```

- [ ] **Step 2: Commit**

```bash
git add templates/soft_pull.html
git commit -m "feat(household): consent checkbox per borrower in the soft-pull modal"
```

---

### Task 9: Sequential pulls in JS

**Files:**
- Modify: `templates/soft_pull.html` — `wirePrefi()` (~3137–3190)

- [ ] **Step 1: Replace the wiring**

Replace the body of `wirePrefi()` from `const runBtn = ...` to the end of the `confirmRun` listener with:

```js
                const runBtn = document.getElementById('runPrefiBtn');
                const modalEl = document.getElementById('prefiConsentModal');
                const boxes = Array.prototype.slice.call(
                    document.querySelectorAll('.prefi-consent-box'));
                const selfBox = document.getElementById('prefiConsentCheck');
                const partnerBox = document.getElementById('prefiConsentCheckPartner');
                const confirmRun = document.getElementById('prefiConsentRun');
                const cancelBtn = document.getElementById('prefiConsentCancel');
                const banner = document.getElementById('prefiResultBanner');
                const householdId = {{ household_id|default:"null" }};
                const selfUserId = {{ user.user_id }};
                if (!runBtn || !modalEl) return;

                const showBanner = (cls, html) => {
                    banner.className = 'alert ' + cls;
                    banner.innerHTML = html;
                    banner.style.display = 'block';
                };

                const callPrefi = (targetId, body) => fetch(
                    `/user/${targetId}/soft_pull/prefi/`, {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/json',
                            'X-CSRFToken': getCookie('csrftoken')
                        },
                        body: JSON.stringify(body)
                    });

                runBtn.addEventListener('click', function() {
                    boxes.forEach(b => { b.checked = false; });
                    confirmRun.disabled = true;
                    $('#prefiConsentModal').modal('show');
                });
                boxes.forEach(b => b.addEventListener('change', function() {
                    confirmRun.disabled = !boxes.some(x => x.checked);
                }));
                cancelBtn.addEventListener('click', function() {
                    $('#prefiConsentModal').modal('hide');
                });

                confirmRun.addEventListener('click', async function() {
                    const doSelf = selfBox && selfBox.checked;
                    const doPartner = partnerBox && partnerBox.checked;
                    const version = partnerBox ? 'v3' : 'v2';
                    $('#prefiConsentModal').modal('hide');
                    showLoadingOverlay('Updating Soft Pull...');
                    const notes = [];
                    try {
                        if (doSelf) {
                            const resp = await callPrefi(selfUserId, {
                                consent: true, disclaimer_version: version
                            });
                            const payload = await resp.json().catch(() => ({}));
                            if (!resp.ok) {
                                showBanner('alert-danger', payload.error ||
                                    'The soft pull lookup failed. Enter the accounts manually.');
                                return;  // never half-run: skip the partner
                            }
                            const rows = payload.rows || [];
                            const inserted = insertPrefiRows(rows);
                            renderPrefiSummary(payload.summary || {}, rows.length,
                                               inserted, showBanner);
                        }
                        if (doPartner) {
                            const targetId = partnerBox.getAttribute('data-user-id');
                            const resp = await callPrefi(targetId, {
                                consent: true, disclaimer_version: version,
                                autosave: true, household_id: householdId,
                                on_behalf_of: selfUserId
                            });
                            const payload = await resp.json().catch(() => ({}));
                            if (!resp.ok) {
                                notes.push('The spouse\'s pull failed &mdash; open their page and run it there.');
                            } else {
                                notes.push(`Saved ${payload.autosaved || 0} row(s) to the spouse's file.`);
                            }
                        }
                        if (notes.length) {
                            const existing = banner.style.display === 'block'
                                ? banner.innerHTML + '<hr class="my-2">' : '';
                            showBanner(banner.className.indexOf('alert-danger') >= 0
                                       ? 'alert-warning' : 'alert-info',
                                       existing + notes.join('<br>'));
                        }
                    } catch (e) {
                        showBanner('alert-danger',
                            'Could not reach the soft pull service. Enter the accounts manually.');
                    } finally {
                        hideLoadingOverlay();
                    }
                });
```

- [ ] **Step 2: Commit**

```bash
git add templates/soft_pull.html
git commit -m "feat(household): run both spouses' pulls from one action"
```

---

### Task 10: Browser verification

Unit tests cannot cover the modal or the fetch sequence. This step is the only
proof the feature works end to end.

**Test subjects:** `98866` JAMES JOHNSON and `270845` Rebecca Martinez,
14 COPPER LOOP — household 1, the only production household with data on both
sides. Both already have saved rows, so this also exercises the refresh path.

- [ ] **Step 1: Start the dev server against the TEST database**

```bash
DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<test-db-password>' \
DB_HOST=127.0.0.1 DB_PORT=5433 \
DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres \
DB_PASSWORD_FOR_AUTH='<test-db-password>' \
./.venv/Scripts/python.exe manage.py runserver 127.0.0.1:8000 --noreload
```

`DEBUG=False` caches templates — restart the server after any template edit or
you will test stale markup.

- [ ] **Step 2: Seed a household and check both directions**

Adapt `tests/browser/seed_household_labels.py`, which already creates two linked
users and mints a pre-verified session. Route `**/soft_pull/prefi/**` to a canned
response so no real credit pull fires.

- [ ] **Step 3: Confirm each item**

- `View household` sits directly under `Update Data From SoftPull` on the client page
- The modal lists **both** names with a checkbox each
- `Run pull` stays disabled until at least one box is ticked
- Ticking both writes rows to the partner and the household view shows both sides
- Ticking only the partner runs exactly one pull
- A client with no household sees the original single-checkbox modal and no `View household`
- Zero JS console errors

- [ ] **Step 4: Clean up the seeded rows**

Delete them or the next test run collides.

- [ ] **Step 5: Commit any fixes**

```bash
git add -A
git commit -m "fix(household): browser-verification fixes"
```

---

## Self-review notes

- Spec §1 → Task 1; §2 → Task 7; §3 → Task 8; §4 → Task 9; §5 → Tasks 2, 4, 5;
  §6 → Task 3; §7 → Task 9; §8 is a documented limitation, asserted by Task 4's
  `test_financial_status_is_never_written`.
- `_apply_soft_pull_row`, `_persist_partner_rows`, `_household_partner` and
  `_household_autosave_allowed` keep the same names and signatures across
  Tasks 1–6.
- Task 3 changes shared code. Run the neighbouring suites there, not just this
  module.
