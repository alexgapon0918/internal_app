# Household Ownership Labels Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give every row on the household view a chip saying whose account it is (BORROWER / SPOUSE / JOINT), plus a second chip for the rare ECOA codes that change how an account is treated (AUTH USER / JOINT PER BUREAU / CO-SIGNER).

**Architecture:** Three layers, matching the boundary `views.py:6349` already documents. A pure `responsibility_flags(row)` in `utils/household.py` derives ECOA chips from a row dict with no Django and no database. `views.py` sets `owner_role` from `HouseholdMember.role`, which needs the ORM. `household.html` renders both. No model change, no migration — `is_joint`, `account_responsibility` and `sources[].user_id` are already produced by the merge.

**Tech Stack:** Django 4, Python 3.11, Bootstrap 4 templates. Tests are Django's runner: `SimpleTestCase` for the pure function, `TestCase` for the view.

**Spec:** `docs/superpowers/specs/2026-07-30-household-ownership-labels-design.md`

**Branch:** `feat/household-view`

---

## Critical context before you start

**Never run the full test suite.** `manage.py test sales_app` hangs forever in
`test_database` on an unguarded amortization loop. Run modules by name only.

The two modules this plan touches:

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge -v 2
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking -v 2
```

Both must be green when you finish. Baseline before you start: 101 household
tests pass.

**Chip vocabulary is fixed by the spec.** Exact strings, uppercase:
`BORROWER`, `SPOUSE`, `JOINT`, `AUTH USER`, `JOINT PER BUREAU`, `CO-SIGNER`.
Rows say `BORROWER`; the member cards keep `PRIMARY` — that inconsistency is
deliberate and was the user's explicit decision. Do not "fix" it.

**`I` earns no chip.** 136 production rows are `I` (individual) and the owner
chip already conveys that. Confirmed with the user.

---

## File structure

| File | Responsibility | Change |
|---|---|---|
| `sales_app/utils/household.py` | Pure merge + label logic, no Django | Add `responsibility_flags(row)` |
| `sales_app/views.py` | Wire DB-backed member roles onto rows | Extend the loop at ~6348 |
| `templates/household.html` | Render chips; fold duplicated joint text | Row `<td>` at ~160, style block at ~29 |
| `sales_app/tests/test_household_merge.py` | `SimpleTestCase`, pure functions | Add `TestResponsibilityFlags` |
| `sales_app/tests/test_household_linking.py` | `TestCase`, view behaviour | Add tests to `TestHouseholdView` |

---

### Task 1: `responsibility_flags()` — the pure ECOA rule

**Files:**
- Modify: `sales_app/utils/household.py`
- Test: `sales_app/tests/test_household_merge.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_household_merge.py`. Add
`responsibility_flags` to the existing `from sales_app.utils.household import (...)`
block at the top of the file, keeping the names alphabetical — it goes between
`norm_mask` and nothing else, i.e. last in the list.

```python
def row(**kw):
    """A household row, reduced to the two keys responsibility_flags reads."""
    base = {"account_responsibility": None, "is_joint": False}
    base.update(kw)
    return base


class TestResponsibilityFlags(SimpleTestCase):
    """The ECOA code earns a chip only when it says something the owner chip
    does not. 98.6% of production rows carry no code at all."""

    def test_no_code_earns_no_chip(self):
        self.assertEqual(responsibility_flags(row()), [])

    def test_individual_earns_no_chip(self):
        # The owner chip already says whose it is; 136 rows reading
        # INDIVIDUAL would be noise.
        self.assertEqual(responsibility_flags(row(account_responsibility="I")), [])

    def test_authorized_user_is_flagged(self):
        # The one code with underwriting consequence: Fannie permits
        # excluding an authorised-user account from the borrower entirely.
        self.assertEqual(
            responsibility_flags(row(account_responsibility="A")), ["AUTH USER"]
        )

    def test_co_signer_is_flagged(self):
        self.assertEqual(
            responsibility_flags(row(account_responsibility="C")), ["CO-SIGNER"]
        )

    def test_bureau_joint_on_a_single_report_row_is_flagged_as_such(self):
        # Evidence vs assertion: the merge did NOT see this on both reports,
        # so it must not read as plain JOINT.
        self.assertEqual(
            responsibility_flags(row(account_responsibility="J", is_joint=False)),
            ["JOINT PER BUREAU"],
        )

    def test_bureau_joint_adds_nothing_to_an_already_merged_row(self):
        # The owner chip already says JOINT; two joint chips is noise.
        self.assertEqual(
            responsibility_flags(row(account_responsibility="J", is_joint=True)), []
        )

    def test_an_unrecognised_code_earns_no_chip(self):
        # Better to say nothing than to invent a label for a code we have
        # not confirmed against a source report.
        self.assertEqual(responsibility_flags(row(account_responsibility="Z")), [])
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge.TestResponsibilityFlags -v 2
```

Expected: collection fails with `ImportError: cannot import name 'responsibility_flags' from 'sales_app.utils.household'`.

- [ ] **Step 3: Write the minimal implementation**

Add to `sales_app/utils/household.py`, immediately after `_larger()`:

```python
# ECOA codes that earn a chip. 'I' (individual) is deliberately absent: the
# owner chip already says whose the account is. 'J' is handled separately
# below because it depends on whether the merge already proved the row joint.
_RESPONSIBILITY_CHIPS = {
    "A": "AUTH USER",
    "C": "CO-SIGNER",
}


def responsibility_flags(row):
    """Chips a row earns from its ECOA code, on top of its owner chip.

    Returns a list so the template can render zero or more without branching.
    Most rows return [] -- 98.6% of production entries carry no code.

    'J' never produces a plain JOINT chip. JOINT is reserved for what the
    merge proved: the account was seen on BOTH spouses' reports. A 'J' on a
    row seen only once is the bureau's assertion, which can be true where the
    other spouse has not been pulled, and must not borrow the stronger
    label's authority.
    """
    code = row.get("account_responsibility")
    if not code:
        return []
    if code == "J":
        return [] if row.get("is_joint") else ["JOINT PER BUREAU"]
    chip = _RESPONSIBILITY_CHIPS.get(code)
    return [chip] if chip else []
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge -v 2
```

Expected: OK, with the 7 new tests plus every pre-existing test in the module.

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/household.py sales_app/tests/test_household_merge.py
git commit -m "feat(household): derive ECOA chips from a row's responsibility code"
```

---

### Task 2: `owner_role` on every row

**Files:**
- Modify: `sales_app/views.py` (import at 6297, loop at ~6348)
- Test: `sales_app/tests/test_household_linking.py`

- [ ] **Step 1: Write the failing tests**

Append these to the existing `TestHouseholdView` class in
`sales_app/tests/test_household_linking.py`. That class already sets up
household members 9100 (`John`, primary) and 9101 (`Jane`, spouse), logs a rep
in, and provides `_current_financial_status_id`.

```python
    def test_a_primary_only_row_is_labelled_borrower(self):
        SoftPullEntry.objects.create(
            user_id=9100, user_fin_id=_current_financial_status_id(9100),
            category="revolving", lender="DISCOVER CARD",
            balance_amount=Decimal("9981.00"), payment_amount=Decimal("200.00"),
            flag_for_including=True,
        )
        response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )
        row = response.context["profile"]["rows"][0]
        self.assertEqual(row["owner_role"], "BORROWER")
        self.assertEqual(row["responsibility_flags"], [])

    def test_a_spouse_only_row_is_labelled_spouse(self):
        SoftPullEntry.objects.create(
            user_id=9101, user_fin_id=_current_financial_status_id(9101),
            category="revolving", lender="APPLE CARD - GS BANK",
            balance_amount=Decimal("6664.00"), payment_amount=Decimal("200.00"),
            flag_for_including=True,
        )
        response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )
        row = response.context["profile"]["rows"][0]
        self.assertEqual(row["owner_role"], "SPOUSE")

    def test_a_merged_row_is_labelled_joint(self):
        for user_id in (9100, 9101):
            SoftPullEntry.objects.create(
                user_id=user_id, user_fin_id=_current_financial_status_id(user_id),
                category="mortgage", lender="LOANCARE SERVICING C",
                balance_amount=Decimal("302302.00"),
                payment_amount=Decimal("2310.00"), flag_for_including=True,
            )
        response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )
        row = response.context["profile"]["rows"][0]
        self.assertTrue(row["is_joint"])
        self.assertEqual(row["owner_role"], "JOINT")

    def test_an_authorized_user_row_keeps_its_owner_chip(self):
        # Both facts matter: whose file it came from, and that Fannie may
        # permit excluding it. Neither may hide the other.
        SoftPullEntry.objects.create(
            user_id=9101, user_fin_id=_current_financial_status_id(9101),
            category="revolving", lender="APPLE CARD - GS BANK",
            balance_amount=Decimal("6664.00"), payment_amount=Decimal("200.00"),
            flag_for_including=True, account_responsibility="A",
        )
        response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )
        row = response.context["profile"]["rows"][0]
        self.assertEqual(row["owner_role"], "SPOUSE")
        self.assertEqual(row["responsibility_flags"], ["AUTH USER"])
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking.TestHouseholdView -v 2
```

Expected: 4 failures, each `KeyError: 'owner_role'`.

- [ ] **Step 3: Write the minimal implementation**

First extend the in-function import at `sales_app/views.py:6297`:

```python
    from sales_app.utils.household import (
        build_profile,
        entry_as_dict,
        responsibility_flags,
    )
```

Then extend the existing annotation loop at ~6348. It currently reads:

```python
    for row in profile["rows"]:
        # Annotated here rather than in utils/household.py so that module stays
        # free of Django and of anything that needs a database to resolve.
        row["owner_label"] = " + ".join(
            owner_names.get(source["user_id"], str(source["user_id"]))
            for source in row["sources"]
        )
```

Add the role map just above the loop, and two assignments inside it:

```python
    # The chip a rep reads on each row. Roles, not names -- a name on every
    # row was noise and was removed 2026-07-29 -- but a rep still needs to
    # know whose account it is. Rows say BORROWER while the member cards say
    # PRIMARY; that is a deliberate choice, not an oversight.
    owner_roles = {
        m["user_id"]: {
            HouseholdMember.Role.PRIMARY: "BORROWER",
            HouseholdMember.Role.SPOUSE: "SPOUSE",
        }.get(m["role"])
        for m in member_context
    }
    for row in profile["rows"]:
        # Annotated here rather than in utils/household.py so that module stays
        # free of Django and of anything that needs a database to resolve.
        row["owner_label"] = " + ".join(
            owner_names.get(source["user_id"], str(source["user_id"]))
            for source in row["sources"]
        )
        # JOINT means only what the merge proved: seen on both reports. A row
        # whose user_id matches no member gets None, and renders no chip --
        # omitting a label beats inventing one.
        row["owner_role"] = (
            "JOINT"
            if row["is_joint"]
            else owner_roles.get(row["sources"][0]["user_id"])
        )
        row["responsibility_flags"] = responsibility_flags(row)
```

`HouseholdMember` is already imported in `views.py`; confirm with
`grep -n "HouseholdMember" sales_app/views.py | head -3` and add it to the
existing `from sales_app.models import ...` block if it is not.

**On the unknown-member fallback.** The spec's testing section asks for a case
where a row's `user_id` matches no member. There is no test for it here, on
purpose: rows are built from `_soft_pull_entries_for(member.user_id)` for each
member, so a row can only ever carry a member's id. The `.get()` returning
`None` is defensive against a future caller, not a reachable path today.
Writing a test would mean constructing a profile the view cannot produce,
which would assert against a fiction. Leave it untested and leave the comment
explaining why.

- [ ] **Step 4: Run the tests to verify they pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking -v 2
```

Expected: OK. The pre-existing `test_an_ordinary_row_does_not_print_the_owner_name` and `test_a_joint_row_names_both_spouses` must still pass — `owner_label` is untouched.

- [ ] **Step 5: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_household_linking.py
git commit -m "feat(household): label every row with its owner role"
```

---

### Task 3: Render the chips, and fold the duplicated joint text

**Files:**
- Modify: `templates/household.html` (style block ~29, row `<td>` ~160)
- Test: `sales_app/tests/test_household_linking.py`

- [ ] **Step 1: Write the failing tests**

Append to `TestHouseholdView`:

```python
    def test_the_row_renders_its_owner_chip(self):
        SoftPullEntry.objects.create(
            user_id=9100, user_fin_id=_current_financial_status_id(9100),
            category="revolving", lender="DISCOVER CARD",
            balance_amount=Decimal("9981.00"), payment_amount=Decimal("200.00"),
            flag_for_including=True,
        )
        response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )
        self.assertContains(response, "BORROWER")

    def test_the_row_renders_an_authorized_user_chip(self):
        SoftPullEntry.objects.create(
            user_id=9101, user_fin_id=_current_financial_status_id(9101),
            category="revolving", lender="APPLE CARD - GS BANK",
            balance_amount=Decimal("6664.00"), payment_amount=Decimal("200.00"),
            flag_for_including=True, account_responsibility="A",
        )
        response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )
        self.assertContains(response, "AUTH USER")

    def test_a_joint_row_says_on_both_reports_exactly_once(self):
        # Two consecutive {% if row.is_joint %} blocks used to print the
        # phrase twice -- once with names, once with amounts.
        for user_id in (9100, 9101):
            SoftPullEntry.objects.create(
                user_id=user_id, user_fin_id=_current_financial_status_id(user_id),
                category="mortgage", lender="LOANCARE SERVICING C",
                balance_amount=Decimal("302302.00"),
                payment_amount=Decimal("2310.00"), flag_for_including=True,
            )
        response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )
        # The colon form is deliberate: the summary paragraph above the tables
        # also says "on both reports and ... counted once below", so the
        # colonless string legitimately appears twice on a joint household.
        self.assertContains(response, "on both reports:", count=1)
        # Both facts survive the fold: who, and what each report said.
        self.assertContains(response, "on both reports: John + Jane")
        self.assertContains(response, "$302,302.00")
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking.TestHouseholdView -v 2
```

Expected: `test_the_row_renders_its_owner_chip` and `test_the_row_renders_an_authorized_user_chip` fail (chips not rendered); `test_a_joint_row_says_on_both_reports_exactly_once` fails on the colon-form count.

Note the colonless phrase "on both reports" appears **three** times before the
fold, not two — the third is the summary paragraph at template lines 119-125,
"N account(s) appear on both reports and are counted once below", which renders
whenever `profile.joint_count` is truthy. That paragraph is out of scope; assert
on the colon form so this test targets the row and cannot be broken by someone
rewording the summary.

- [ ] **Step 3: Write the minimal implementation**

Add to the `<style>` block in `templates/household.html`, right after the
existing `.household-joint-badge` rule:

```css
            .household-owner-badge,
            .household-flag-badge {
                white-space: nowrap;
            }
```

Then replace the whole row `<td>` — currently the block starting
`<td>` at ~160 and ending `</td>` at ~176, containing the two
`{% if row.is_joint %}` blocks — with:

```html
                                    <td>
                                        {% if row.owner_role %}
                                            <span class="badge badge-secondary household-owner-badge">{{ row.owner_role }}</span>
                                        {% endif %}
                                        {% for flag in row.responsibility_flags %}
                                            <span class="badge badge-warning household-flag-badge">{{ flag }}</span>
                                        {% endfor %}
                                        {% if row.is_joint %}
                                            <span class="badge badge-info household-joint-badge">counted once &mdash; joint</span>
                                            <small class="text-muted d-block">
                                                on both reports: {{ row.owner_label }}
                                                &mdash;
                                                {% for s in row.sources %}${{ s.balance_amount|default_if_none:0|floatformat:2|intcomma }}{% if not forloop.last %} and {% endif %}{% endfor %}
                                            </small>
                                        {% endif %}
                                        {% if not row.flag_for_including %}
                                            <span class="badge badge-light">excluded</span>
                                        {% endif %}
                                    </td>
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_linking -v 2
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge -v 2
```

Expected: OK on both. All 101 pre-existing household tests still pass.

- [ ] **Step 5: Commit**

```bash
git add templates/household.html sales_app/tests/test_household_linking.py
git commit -m "feat(household): render ownership chips and de-duplicate the joint note"
```

---

### Task 4: See it in a browser

The chips are the whole point of the feature, so look at them before calling
it done. This is verification, not a test — nothing to commit unless it
surfaces a defect.

**Files:**
- Create: `tests/browser/seed_household_labels.py`

- [ ] **Step 1: Write the seed script**

No household seed exists in the repo — the one used on 2026-07-29 lived in a
session scratchpad and is gone. Create
`tests/browser/seed_household_labels.py`:

```python
"""Seed isa_test_db with a household covering all four chip states.

Creates users 9200 (John, primary) and 9201 (Jane, spouse), a linked
household, and four rows: borrower-only, spouse-only, a mortgage on both
reports, and an authorized-user card. Prints SESSION=<key>.
"""
import os
import sys
from decimal import Decimal

import django

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sales_app.settings")
django.setup()

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.models.signals import post_save
from django.utils import timezone
from importlib import import_module

from sales_app import signals as sa_signals
from sales_app.models import (
    FinancialStatus, Household, HouseholdMember, SoftPullEntry, Users,
)

post_save.disconnect(
    sa_signals.financial_status_refresh_cached_savings, sender=FinancialStatus
)

IDS = (9200, 9201)

for m in apps.get_app_config("sales_app").get_models(include_auto_created=True):
    if not m._meta.managed and m._meta.db_table not in connection.introspection.table_names():
        with connection.schema_editor() as se:
            se.create_model(m)

SoftPullEntry.objects.filter(user_id__in=IDS).delete()
HouseholdMember.objects.filter(user_id__in=IDS).delete()
Household.objects.filter(members__isnull=True).delete()
FinancialStatus.objects.filter(user_id__in=IDS).delete()
Users.objects.filter(user_id__in=IDS).delete()

fin = {}
for user_id, first in ((9200, "John"), (9201, "Jane")):
    Users.objects.create(user_id=user_id, first_name=first, last_name="Smith")
    fs = FinancialStatus.objects.create(
        user_id=user_id, created_at="2026-07-30", new_term_with_goodloan=360,
        level=1, home_market_value=400000, purchase_price=400000,
        mortgage_overall_balance=200000, mortgage_monthly_payment=1500,
        mortgage_current_rate=6.5, mortgage_term_length=360,
    )
    fin[user_id] = fs.financial_status_id

household = Household.objects.create()
for user_id, role in ((9200, "primary"), (9201, "spouse")):
    HouseholdMember.objects.create(
        household=household, user_id=user_id, role=role,
        link_source="manual_seed", linked_at=timezone.now(),
    )

def spe(user_id, category, lender, bal, pmt, **kw):
    SoftPullEntry.objects.create(
        user_id=user_id, user_fin_id=fin[user_id], category=category,
        lender=lender, balance_amount=Decimal(bal), payment_amount=Decimal(pmt),
        flag_for_including=True, source="prefi", **kw
    )

# BORROWER: only on John's report
spe(9200, "revolving", "DISCOVER CARD", "9981.00", "200.00")
# SPOUSE: only on Jane's report
spe(9201, "revolving", "CITICARDS CBNA", "37881.00", "3479.00")
# JOINT: same mortgage on both reports, merged and counted once
for uid in IDS:
    spe(uid, "mortgage", "LOANCARE SERVICING C", "302302.00", "2310.00")
# SPOUSE + AUTH USER
spe(9201, "revolving", "APPLE CARD - GS BANK", "6664.00", "200.00",
    account_responsibility="A")

user = get_user_model().objects.get(username="prefitest")
engine = import_module(settings.SESSION_ENGINE)
s = engine.SessionStore()
s["_auth_user_id"] = str(user.pk)
s["_auth_user_backend"] = "django.contrib.auth.backends.ModelBackend"
s["_auth_user_hash"] = user.get_session_auth_hash()
device = user.totpdevice_set.filter(confirmed=True).first()
s["otp_device_id"] = f"{device.__class__.__module__}.{device.__class__.__name__}/{device.id}"
s.create()

print(f"SESSION={s.session_key}")
print(f"URL=/household/{household.id}/")
```

- [ ] **Step 2: Seed and open the page**

Start the dev server with the test-DB env vars from
`tests/browser/README.md`, then:

```bash
DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<pw>' DB_HOST=127.0.0.1 DB_PORT=5433 \
DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres DB_PASSWORD_FOR_AUTH='<pw>' \
./.venv/Scripts/python.exe tests/browser/seed_household_labels.py
```

Open the printed `URL` in a browser with the printed `SESSION` set as the
`sessionid` cookie, or drive it with playwright-core as
`tests/browser/_harness.js` does.

`DEBUG=False` caches templates — **restart the dev server after editing
`household.html`** or you will be looking at stale markup.

- [ ] **Step 3: Check the four states**

| Row | Expected chips |
|---|---|
| DISCOVER CARD | `BORROWER` only |
| CITICARDS CBNA | `SPOUSE` only |
| LOANCARE SERVICING C | `JOINT`, and "on both reports" printed **once** with both names and both amounts |
| APPLE CARD - GS BANK | `SPOUSE` **and** `AUTH USER` |

- [ ] **Step 4: Clean up and commit the seed**

```bash
psql -h 127.0.0.1 -U postgres -d isa_test_db -p 5433 -c \
  "DELETE FROM soft_pull_entries WHERE user_id IN (9200,9201); \
   DELETE FROM household_members WHERE user_id IN (9200,9201); \
   DELETE FROM financial_status WHERE user_id IN (9200,9201); \
   DELETE FROM users WHERE user_id IN (9200,9201);"
```

Leftover rows make the Django suite error — `DB_NAME_FOR_TEST` points at this
same database with `keepdb=True`.

```bash
git add tests/browser/seed_household_labels.py
git commit -m "test(household): seed script covering all four ownership chip states"
```

---

## Done when

- [ ] `test_household_merge` green, including 7 new `TestResponsibilityFlags` tests
- [ ] `test_household_linking` green, including 7 new `TestHouseholdView` tests
- [ ] All 101 pre-existing household tests still pass
- [ ] Chips verified in a browser across the four states above
- [ ] Seeded rows deleted from `isa_test_db` (users, financial_status, household_members, soft_pull_entries)
- [ ] `tests/browser/seed_household_labels.py` committed

## Explicitly out of scope

- Changing the member card badge from `PRIMARY`. The user chose to keep it.
- An `INDIVIDUAL` chip for `I`. Confirmed unwanted.
- Any change to merge rules, amounts, or totals — these labels are presentational.
- Backfilling `account_responsibility`.
