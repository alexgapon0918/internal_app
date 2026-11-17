# Profile Completeness Audit and Property-Record Backfill Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a repeatable census of every displayed Sales Portal profile field, report what is most commonly missing, and spend the 30,000-call monthly RealEstateAPI allowance to fill the display gaps a public deed record can close.

**Architecture:** A new `sales_app/completeness/` package holds the field list as data, so the census, the report and the fetch targeting all derive from one definition of "missing". Three sidecar tables (`PropertyRecord`, `ApiCallLedger`, `CompletenessSnapshot`) store the vendor answer, every call made, and each run's counts. Two management commands drive it. Fetched deed values reach only the display seam — never a calculation.

**Tech Stack:** Django 5.1, PostgreSQL, `requests` 2.32, `python-decouple` for config, Django's own test runner (not pytest), Black for formatting.

**Spec:** `docs/superpowers/specs/2026-08-17-profile-completeness-audit-design.md`

---

## Things that will bite you if nobody tells you

Read these before Task 1. Every one of them has already cost this project a day.

1. **`Users` and `FinancialStatus` are `managed = False`.** Django's test runner does not create their tables. You **cannot** call `Users.objects.create(...)` in a test. Build unsaved in-memory instances (`Users(user_id=1, ...)`) and use `SimpleTestCase`. See `sales_app/tests/test_positional_contract.py` for the established pattern. The three new tables in this plan are `managed = True` and *do* exist in tests, so they use `TestCase`.

2. **New tables are sidecars keyed by a plain integer.** Because `users` is unmanaged, the codebase does not use real ForeignKeys to it. Follow `PreFiPrequalification`: `user_id = models.IntegerField(help_text="FK to users.user_id")`, `managed = True`, explicit `db_table`, explicitly named indexes.

3. **`ci-cd.yml` lists test modules by name.** A module not in that list never runs in CI. Each task below that creates a test module includes the exact line to add. Do not skip it — on 2026-08-14 a 19-test module was found that had never executed anywhere.

4. **Templates live at repo-root `templates/`,** not `sales_app/templates/`.

5. **Tests run with Django's runner:** `python manage.py test sales_app.tests.test_x -v 2`. There is no pytest config in this repo.

6. **Run `black .` before every commit.** CI runs Black without `--check`, so it cannot fail the build, but the diff stays clean only if you do it.

7. **Never let a fetched deed value reach the calculation.** The seam in Task 11 runs *after* `financialData` is built. If you find yourself editing `services.py`, stop — that is out of scope and re-opens acceptance criterion 5.

---

## File Structure

**Create:**

| Path | Responsibility |
|---|---|
| `sales_app/completeness/__init__.py` | package marker |
| `sales_app/completeness/status.py` | the `Status` vocabulary and the type-level predicates. No models, no DB. |
| `sales_app/completeness/selection.py` | `latest_financial_status` — the single answer to "which row is this client" |
| `sales_app/completeness/registry.py` | the `Field` dataclass and `FIELDS`, the one list everything derives from |
| `sales_app/completeness/deed.py` | parse one PropertyDetail payload into extracted values, an outcome, and a name match |
| `sales_app/completeness/audit.py` | evaluate the registry per user and aggregate |
| `sales_app/completeness/budget.py` | allowance arithmetic against the ledger |
| `sales_app/management/commands/audit_profile_completeness.py` | census, report, CSVs, snapshot |
| `sales_app/management/commands/fetch_property_data.py` | budget-aware fill, preview by default |
| `sales_app/tests/fixtures/property_detail_hit.json` | recorded, scrubbed vendor response |
| `sales_app/tests/fixtures/property_detail_not_found.json` | recorded 404 body |
| `sales_app/tests/test_completeness_status.py` | Task 1 |
| `sales_app/tests/test_completeness_selection.py` | Task 2 |
| `sales_app/tests/test_completeness_registry.py` | Task 3 |
| `sales_app/tests/test_property_deed.py` | Task 4 |
| `sales_app/tests/test_property_models.py` | Task 5 |
| `sales_app/tests/test_completeness_audit.py` | Tasks 6 and 7 |
| `sales_app/tests/test_api_call_ledger.py` | Task 8 |
| `sales_app/tests/test_property_budget.py` | Task 9 |
| `sales_app/tests/test_fetch_property_data.py` | Task 10 |
| `sales_app/tests/test_lender_fallback.py` | Task 11 |

**Modify:**

| Path | Change |
|---|---|
| `sales_app/models.py` | append `PropertyRecord`, `ApiCallLedger`, `CompletenessSnapshot` |
| `sales_app/migrations/0023_property_records.py` | generated in Task 5 |
| `sales_app/views.py:620` | `fetch_property_detail_api` writes a ledger row |
| `sales_app/views.py:1667-1686` | `_TEXT_DISPLAY_FIELDS` / `_restore_text_display_fields` gain the deed fallback |
| `sales_app/views.py:1774, 1854, 2003` | pass the property record to the seam |
| `templates/user_detail.html:273, 702` | label a deed-sourced lender |
| `.github/workflows/ci-cd.yml` | register each new test module |

---

## Task 0: Prerequisite — API key and two recorded payloads

Tasks 1, 2, 3, 5 and 9 need nothing from this. Task 4 cannot be written without it: the parser must be built against a payload that actually exists, not one we imagined. Only `currentMortgages[0].lenderName`, `.interestRate`, `.amount`, `.term`, `.maturityDate` and a document/recording date have ever been confirmed to exist — every other path in this plan is marked and must be reconciled here.

**Files:**
- Modify: `.env` (local only, never committed)
- Create: `sales_app/tests/fixtures/property_detail_hit.json`
- Create: `sales_app/tests/fixtures/property_detail_not_found.json`

- [ ] **Step 1: Confirm `.env` is git-ignored**

```bash
git check-ignore -v .env
```

Expected: a line naming `.gitignore` and the pattern. If it prints nothing, **stop** — add `.env` to `.gitignore` and commit that first. A leaked vendor key is worse than a delayed feature.

- [ ] **Step 2: Add the key**

Add to `.env`:

```
REAL_ESTATE_API_KEY=<value the owner provides>
```

- [ ] **Step 3: Record one real hit**

`user_id` 97513 (STARR HARRIS) is a confirmed real address with a known mortgage.

```bash
python manage.py shell -c "
import json
from sales_app.models import Users
from sales_app.views import fetch_property_detail_api
u = Users.objects.get(pk=97513)
print(json.dumps(fetch_property_detail_api(u), indent=2)[:4000])
"
```

Expected: a JSON object. If it raises `UndefinedValueError`, the key is not being read — check the `.env` name matches exactly.

- [ ] **Step 4: Save both fixtures, scrubbed**

Write the full hit response to `sales_app/tests/fixtures/property_detail_hit.json`, then **replace every real person's name, street address and APN with invented values** — keep the structure and the field names exactly, change only the values. Do the same for a deliberate miss (call with a nonsense address such as `"1 NOWHERE RD, NOWHERE ZZ 00000"`) saved as `property_detail_not_found.json`.

- [ ] **Step 5: Reconcile the deed paths**

Open `property_detail_hit.json` and write down the real dotted path for each of: lender name, interest rate, loan type, loan amount, term, recording date, maturity date, estimated home value, and the owner/grantee name block. **These are the values Task 4 and Task 3 use.** Where a path does not exist in the payload, record it as absent — that field simply gets `deed_path=None` and is reported as unfillable, which is a true and useful answer.

- [ ] **Step 6: Commit the fixtures**

```bash
git add sales_app/tests/fixtures/property_detail_hit.json sales_app/tests/fixtures/property_detail_not_found.json
git commit -m "test(315): record scrubbed PropertyDetail fixtures"
```

---

## Task 1: The status vocabulary

Three states, not two. This ticket exists because values were present and *wrong* — `lender = 0`, `mortgage_current_rate = -1`, `purchase_date = "0"`, rates stored as fractions. A boolean `is_missing` scores every one of those as fine.

**Files:**
- Create: `sales_app/completeness/__init__.py`
- Create: `sales_app/completeness/status.py`
- Test: `sales_app/tests/test_completeness_status.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_completeness_status.py`:

```python
"""The three-state vocabulary the completeness census is built on.

MISSING is absent. SUSPECT is present but not credible -- the class of value
that caused EXSTNGIMPL-315 in the first place (lender 0, rate -1, date "0",
rates stored as a fraction). A boolean is_missing() scores all of those as OK,
which is exactly how they survived a year on the profile.

SimpleTestCase: pure value-in/enum-out, no models, no database.
"""

from datetime import date
from decimal import Decimal

from django.test import SimpleTestCase

from sales_app.completeness.status import (
    Status,
    date_string_status,
    money_status,
    rate_status,
    text_status,
)


class TextStatusTests(SimpleTestCase):
    def test_a_real_name_is_ok(self):
        self.assertEqual(text_status("ROCKET MORTGAGE"), Status.OK)

    def test_none_is_missing(self):
        self.assertEqual(text_status(None), Status.MISSING)

    def test_empty_and_whitespace_are_missing(self):
        self.assertEqual(text_status(""), Status.MISSING)
        self.assertEqual(text_status("   "), Status.MISSING)

    def test_zero_string_is_suspect_not_missing(self):
        """The exact symptom jane reported: a 0 where a lender name belongs."""
        self.assertEqual(text_status("0"), Status.SUSPECT)

    def test_placeholder_words_are_suspect(self):
        for value in ("None", "N/A", "null", "-1"):
            self.assertEqual(text_status(value), Status.SUSPECT, value)


class MoneyStatusTests(SimpleTestCase):
    def test_a_positive_balance_is_ok(self):
        self.assertEqual(money_status(Decimal("254000.00")), Status.OK)

    def test_none_is_missing(self):
        self.assertEqual(money_status(None), Status.MISSING)

    def test_negative_is_suspect(self):
        self.assertEqual(money_status(Decimal("-1")), Status.SUSPECT)

    def test_zero_is_suspect_by_default(self):
        self.assertEqual(money_status(Decimal("0")), Status.SUSPECT)

    def test_zero_is_ok_where_zero_is_a_real_answer(self):
        self.assertEqual(
            money_status(Decimal("0"), zero_is_real=True), Status.OK
        )


class RateStatusTests(SimpleTestCase):
    def test_a_normal_rate_is_ok(self):
        self.assertEqual(rate_status(Decimal("5.75")), Status.OK)

    def test_none_is_missing(self):
        self.assertEqual(rate_status(None), Status.MISSING)

    def test_minus_one_sentinel_is_suspect(self):
        self.assertEqual(rate_status(Decimal("-1")), Status.SUSPECT)

    def test_fraction_is_suspect(self):
        """The PR #267 class: 0.03 meaning 3%, stored unconverted."""
        self.assertEqual(rate_status(Decimal("0.03")), Status.SUSPECT)

    def test_absurdly_high_is_suspect(self):
        self.assertEqual(rate_status(Decimal("42")), Status.SUSPECT)


class DateStringStatusTests(SimpleTestCase):
    TODAY = date(2026, 8, 17)

    def test_year_month_is_ok(self):
        self.assertEqual(date_string_status("202004", today=self.TODAY), Status.OK)

    def test_year_month_day_is_ok(self):
        self.assertEqual(date_string_status("20200415", today=self.TODAY), Status.OK)

    def test_none_is_missing(self):
        self.assertEqual(date_string_status(None, today=self.TODAY), Status.MISSING)

    def test_zero_is_suspect(self):
        """purchase_date renders literally as 0 today."""
        self.assertEqual(date_string_status("0", today=self.TODAY), Status.SUSPECT)

    def test_a_future_date_is_suspect(self):
        self.assertEqual(date_string_status("209912", today=self.TODAY), Status.SUSPECT)

    def test_a_date_before_1950_is_suspect(self):
        self.assertEqual(date_string_status("190001", today=self.TODAY), Status.SUSPECT)

    def test_unparseable_text_is_suspect(self):
        self.assertEqual(date_string_status("soon", today=self.TODAY), Status.SUSPECT)
```

- [ ] **Step 2: Run it to make sure it fails**

```bash
python manage.py test sales_app.tests.test_completeness_status -v 2
```

Expected: FAIL — `ModuleNotFoundError: No module named 'sales_app.completeness'`

- [ ] **Step 3: Write the implementation**

Create `sales_app/completeness/__init__.py` as an empty file.

Create `sales_app/completeness/status.py`:

```python
"""Three-state field vocabulary for the profile completeness census.

EXSTNGIMPL-315 was caused by values that were present and wrong, not by values
that were absent: a lender stored as 0, a rate stored as -1, a purchase date
stored as the string "0", rates stored as a decimal fraction. A two-state
missing/not-missing census scores every one of those as healthy, so the census
distinguishes SUSPECT -- present, but not credible for its type.

Pure functions over values. No models, no database, no clock: callers pass
``today`` so the result is deterministic in tests.
"""

from datetime import date
from decimal import Decimal, InvalidOperation
from enum import Enum

# Values that are technically text but mean "we have nothing".
TEXT_SENTINELS = {"0", "0.0", "-1", "none", "n/a", "na", "null"}

# Outside this band a mortgage rate is not credible. The lower bound also
# catches the fraction-vs-percent class repaired in PR #267 (0.03 for 3%).
RATE_MIN = Decimal("0.5")
RATE_MAX = Decimal("20")

# No mortgage in this book predates 1950; anything earlier is a bad parse.
EARLIEST_YEAR = 1950


class Status(str, Enum):
    OK = "ok"
    MISSING = "missing"
    SUSPECT = "suspect"


def text_status(value):
    """A field the template renders as words."""
    if value is None:
        return Status.MISSING
    text = str(value).strip()
    if not text:
        return Status.MISSING
    if text.lower() in TEXT_SENTINELS:
        return Status.SUSPECT
    return Status.OK


def money_status(value, zero_is_real=False):
    """A dollar figure.

    Zero is suspect by default: for a lender balance or a home value it means
    "not loaded", not "genuinely nothing". Pass zero_is_real=True for the
    fields where an actual zero is a real answer, such as a paid-off balance.
    """
    if value is None:
        return Status.MISSING
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Status.SUSPECT
    if amount < 0:
        return Status.SUSPECT
    if amount == 0 and not zero_is_real:
        return Status.SUSPECT
    return Status.OK


def rate_status(value):
    """A mortgage rate, stored as a percent -- 5.75 means 5.75%."""
    if value is None:
        return Status.MISSING
    try:
        rate = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Status.SUSPECT
    if not (RATE_MIN <= rate <= RATE_MAX):
        return Status.SUSPECT
    return Status.OK


def date_string_status(value, today=None):
    """A date held in a CharField as YYYYMM or YYYYMMDD.

    The columns are text, and what is actually in them ranges from "202004" to
    "0". Anything that does not parse to a plausible year and month is suspect
    rather than missing, because something was written -- it just is not a date.
    """
    today = today or date.today()
    if value is None:
        return Status.MISSING
    text = str(value).strip()
    if not text:
        return Status.MISSING
    if not text.isdigit() or len(text) not in (6, 8):
        return Status.SUSPECT
    year = int(text[:4])
    month = int(text[4:6])
    if not (1 <= month <= 12):
        return Status.SUSPECT
    if year < EARLIEST_YEAR:
        return Status.SUSPECT
    if (year, month) > (today.year, today.month):
        return Status.SUSPECT
    return Status.OK
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_completeness_status -v 2
```

Expected: `OK` — 20 tests.

- [ ] **Step 5: Register the module in CI**

In `.github/workflows/ci-cd.yml`, inside the `Run tests` step's list, add in alphabetical position:

```
            sales_app.tests.test_completeness_status \
```

- [ ] **Step 6: Format and commit**

```bash
black sales_app/completeness sales_app/tests/test_completeness_status.py
git add sales_app/completeness .github/workflows/ci-cd.yml sales_app/tests/test_completeness_status.py
git commit -m "feat(315): three-state field vocabulary for the completeness census"
```

---

## Task 2: One helper decides which row a client is

Owner decision, 2026-08-17: **the newest `financial_status` row is the client.** The existing `.first()` calls run on an unordered queryset, which Django orders by primary key ascending — which is why the profile has been showing the *oldest* row while the dashboard shows the newest.

**Files:**
- Create: `sales_app/completeness/selection.py`
- Test: `sales_app/tests/test_completeness_selection.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_completeness_selection.py`:

```python
"""Which financial_status row IS the client.

Owner decision 2026-08-17: the newest one. The portal has been showing the
oldest, because `user.financialstatus_set.first()` runs on an unordered
queryset and Django then orders by pk ASC. Confirmed live on user 97513
(STARR HARRIS), whose displayed row 92817 has a NULL lender while row 229612
holds "Umc Mortgage".

SimpleTestCase with a stub relation: FinancialStatus is managed=False, so the
test runner never creates its table and a real queryset is not available.
Sorting in Python also matters in production -- callers load users with
prefetch_related, and calling .order_by() on a prefetched relation throws the
cache away and issues a fresh query per user.
"""

from django.test import SimpleTestCase

from sales_app.completeness.selection import latest_financial_status


class Row:
    def __init__(self, financial_status_id, lender=None):
        self.financial_status_id = financial_status_id
        self.lender = lender


class StubRelation:
    """Stands in for user.financialstatus_set, returning a fixed list."""

    def __init__(self, rows):
        self._rows = rows
        self.all_calls = 0

    def all(self):
        self.all_calls += 1
        return list(self._rows)


class StubUser:
    def __init__(self, rows):
        self.financialstatus_set = StubRelation(rows)


class LatestFinancialStatusTests(SimpleTestCase):
    def test_returns_the_highest_id_row(self):
        user = StubUser([Row(92817, lender=None), Row(229612, lender="Umc Mortgage")])
        self.assertEqual(latest_financial_status(user).financial_status_id, 229612)

    def test_order_of_the_underlying_rows_does_not_matter(self):
        user = StubUser([Row(229612), Row(92817), Row(150000)])
        self.assertEqual(latest_financial_status(user).financial_status_id, 229612)

    def test_single_row_is_returned(self):
        user = StubUser([Row(5)])
        self.assertEqual(latest_financial_status(user).financial_status_id, 5)

    def test_no_rows_returns_none(self):
        self.assertIsNone(latest_financial_status(StubUser([])))

    def test_relation_is_read_once(self):
        """A per-user extra query over 225k users is a different feature."""
        user = StubUser([Row(1), Row(2)])
        latest_financial_status(user)
        self.assertEqual(user.financialstatus_set.all_calls, 1)
```

- [ ] **Step 2: Run it to make sure it fails**

```bash
python manage.py test sales_app.tests.test_completeness_selection -v 2
```

Expected: FAIL — `ModuleNotFoundError: No module named 'sales_app.completeness.selection'`

- [ ] **Step 3: Write the implementation**

Create `sales_app/completeness/selection.py`:

```python
"""The single answer to "which financial_status row is this client".

Owner decision 2026-08-17: the newest row wins. Five callers in this codebase
disagree about this today -- the profile shows the lowest id, the dashboard's
cached savings comes from the latest. This is written to be the canonical
implementation those callers can adopt; moving them is deliberately not part of
EXSTNGIMPL-315's completeness work, because each has its own blast radius.
"""


def latest_financial_status(user):
    """Return the newest FinancialStatus for ``user``, or None.

    Sorts in Python rather than issuing ``.order_by("-financial_status_id")``:
    callers load users with ``prefetch_related("financialstatus_set")``, and
    ordering a prefetched relation discards the cache and runs a fresh query
    for every user -- 225,000 of them during a census.
    """
    rows = user.financialstatus_set.all()
    if not rows:
        return None
    return max(rows, key=lambda row: row.financial_status_id)
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_completeness_selection -v 2
```

Expected: `OK` — 5 tests.

- [ ] **Step 5: Register the module in CI**

In `.github/workflows/ci-cd.yml`, add to the `Run tests` list:

```
            sales_app.tests.test_completeness_selection \
```

- [ ] **Step 6: Format and commit**

```bash
black sales_app/completeness sales_app/tests/test_completeness_selection.py
git add sales_app/completeness/selection.py .github/workflows/ci-cd.yml sales_app/tests/test_completeness_selection.py
git commit -m "feat(315): canonical newest-row financial status selection"
```

---

## Task 3: The registry

The field list as data. The census, the report and the fetch targeting all read this one list, so "what is missing" has exactly one definition. A field not in this list is invisible to the report *and* unfillable — which is the point: adding an entry is the only action needed to start tracking something.

**Files:**
- Create: `sales_app/completeness/registry.py`
- Test: `sales_app/tests/test_completeness_registry.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_completeness_registry.py`:

```python
"""The registry is the single definition of "what the profile should have".

Only fields the profile actually RENDERS get an entry -- a blank column nobody
displays is not a gap. deed_path is set only where Task 0 confirmed the path
exists in a real PropertyDetail payload; guessing one produces a report that
promises coverage the vendor never returns.

SimpleTestCase with unsaved model instances: Users and FinancialStatus are
managed=False and the test runner does not create their tables.
"""

from decimal import Decimal

from django.test import SimpleTestCase

from sales_app.completeness.registry import FIELDS, GROUPS, Field, field_by_key
from sales_app.completeness.status import Status
from sales_app.models import FinancialStatus, Users


def build_user(**overrides):
    values = dict(
        user_id=183058,
        first_name="DAN",
        last_name="SCHUMACHER",
        email="dan@example.com",
        phone_number="+17018660908",
        birth_date="197908",
        address="30485 RIVER POINTE TRL",
        state="MN",
        zip_code="56586",
        city="UNDERWOOD",
        fico=784,
    )
    values.update(overrides)
    return Users(**values)


def build_status(**overrides):
    values = dict(
        financial_status_id=229612,
        lender="ROCKET MORTGAGE",
        home_market_value=Decimal("410000.00"),
        mortgage_overall_balance=Decimal("254000.00"),
        mortgage_current_rate=Decimal("5.75"),
        mortgage_monthly_payment=Decimal("2280.00"),
        mortgage_term_length=360,
        original_loan_amount=Decimal("300000.00"),
        original_loan_date="202004",
        purchase_date="201806",
        purchase_price=Decimal("320000.00"),
        property_taxes=Decimal("4200.00"),
        homeowners_insurance_annual=Decimal("1800.00"),
        wife_husband_names="JANE SCHUMACHER",
    )
    values.update(overrides)
    return FinancialStatus(**values)


class RegistryShapeTests(SimpleTestCase):
    def test_registry_is_not_empty(self):
        self.assertGreater(len(FIELDS), 10)

    def test_keys_are_unique(self):
        keys = [field.key for field in FIELDS]
        self.assertEqual(len(keys), len(set(keys)))

    def test_every_group_is_declared(self):
        for field in FIELDS:
            self.assertIn(field.group, GROUPS, field.key)

    def test_every_field_has_a_callable_status(self):
        for field in FIELDS:
            self.assertTrue(callable(field.status), field.key)

    def test_field_by_key_finds_the_lender(self):
        self.assertIsInstance(field_by_key("mortgage.lender"), Field)

    def test_field_by_key_raises_on_an_unknown_key(self):
        with self.assertRaises(KeyError):
            field_by_key("mortgage.nonexistent")


class RegistryEvaluationTests(SimpleTestCase):
    """Every status callable takes (user, financial_status) and returns Status."""

    def test_a_complete_client_has_no_gaps(self):
        user, status = build_user(), build_status()
        results = {f.key: f.status(user, status) for f in FIELDS}
        gaps = {k: v for k, v in results.items() if v is not Status.OK}
        # Fields with no source at all in this book are expected to fail here;
        # assert on the ones the fixture populates rather than on emptiness.
        self.assertEqual(results["mortgage.lender"], Status.OK)
        self.assertEqual(results["mortgage.rate"], Status.OK)
        self.assertEqual(results["identity.address"], Status.OK)
        self.assertNotIn("mortgage.lender", gaps)

    def test_zero_lender_reads_as_suspect(self):
        """jane's reported symptom, expressed through the registry."""
        result = field_by_key("mortgage.lender").status(
            build_user(), build_status(lender="0")
        )
        self.assertEqual(result, Status.SUSPECT)

    def test_null_lender_reads_as_missing(self):
        result = field_by_key("mortgage.lender").status(
            build_user(), build_status(lender=None)
        )
        self.assertEqual(result, Status.MISSING)

    def test_minus_one_rate_reads_as_suspect(self):
        result = field_by_key("mortgage.rate").status(
            build_user(), build_status(mortgage_current_rate=Decimal("-1"))
        )
        self.assertEqual(result, Status.SUSPECT)

    def test_a_client_with_no_financial_row_is_all_missing(self):
        user = build_user()
        for field in FIELDS:
            if field.source == "bureau":
                self.assertEqual(field.status(user, None), Status.MISSING, field.key)

    def test_blank_address_reads_as_missing(self):
        result = field_by_key("identity.address").status(
            build_user(address=None), build_status()
        )
        self.assertEqual(result, Status.MISSING)


class DeedPathTests(SimpleTestCase):
    def test_lender_is_marked_deed_fillable(self):
        self.assertIsNotNone(field_by_key("mortgage.lender").deed_path)

    def test_identity_fields_are_not_deed_fillable(self):
        """A deed cannot tell us a client's email address."""
        self.assertIsNone(field_by_key("identity.email").deed_path)

    def test_deed_paths_are_dotted_strings(self):
        for field in FIELDS:
            if field.deed_path is not None:
                self.assertRegex(field.deed_path, r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*$")
```

- [ ] **Step 2: Run it to make sure it fails**

```bash
python manage.py test sales_app.tests.test_completeness_registry -v 2
```

Expected: FAIL — `ModuleNotFoundError: No module named 'sales_app.completeness.registry'`

- [ ] **Step 3: Write the implementation**

Create `sales_app/completeness/registry.py`:

```python
"""Every profile field the census tracks, as data.

The report, the per-user gap CSV and the fetch targeting all derive from this
one list, so "missing" has a single definition. Adding an entry is the only
action needed to start tracking a field; a field absent from this list is
invisible to the report and unfillable by the backfill.

Only fields the profile RENDERS belong here. A blank column nobody displays is
not a gap.

deed_path is the dotted path into a RealEstateAPI PropertyDetail payload that
could fill the field, or None. Set it only for paths confirmed against a real
recorded payload -- a guessed path promises coverage the vendor never returns.
"""

from dataclasses import dataclass
from typing import Callable, Optional

from sales_app.completeness.status import (
    Status,
    date_string_status,
    money_status,
    rate_status,
    text_status,
)

GROUPS = ("Identity", "Property", "Mortgage", "Debts", "Derived")


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    group: str
    source: str  # bureau | users | metrics | computed
    status: Callable  # (user, financial_status) -> Status
    deed_path: Optional[str] = None


def _user_text(column):
    def check(user, financial_status):
        return text_status(getattr(user, column, None))

    return check


def _fs_text(column):
    def check(user, financial_status):
        if financial_status is None:
            return Status.MISSING
        return text_status(getattr(financial_status, column, None))

    return check


def _fs_money(column, zero_is_real=False):
    def check(user, financial_status):
        if financial_status is None:
            return Status.MISSING
        return money_status(
            getattr(financial_status, column, None), zero_is_real=zero_is_real
        )

    return check


def _fs_rate(column):
    def check(user, financial_status):
        if financial_status is None:
            return Status.MISSING
        return rate_status(getattr(financial_status, column, None))

    return check


def _fs_date(column):
    def check(user, financial_status):
        if financial_status is None:
            return Status.MISSING
        return date_string_status(getattr(financial_status, column, None))

    return check


def _fs_count(column, zero_is_real=False):
    def check(user, financial_status):
        if financial_status is None:
            return Status.MISSING
        return money_status(
            getattr(financial_status, column, None), zero_is_real=zero_is_real
        )

    return check


# NOTE: every deed_path below must be replaced with the real path recorded in
# Task 0 Step 5. The five marked CONFIRMED are the only ones prior work has
# actually observed in a payload; the rest start as None and are filled in --
# or left None, which reports honestly that nothing can fill them.
FIELDS = [
    # --- Identity -------------------------------------------------------
    Field("identity.first_name", "First name", "Identity", "users", _user_text("first_name")),
    Field("identity.last_name", "Last name", "Identity", "users", _user_text("last_name")),
    Field("identity.email", "Email", "Identity", "users", _user_text("email")),
    Field("identity.phone", "Phone number", "Identity", "users", _user_text("phone_number")),
    Field("identity.address", "Street address", "Identity", "users", _user_text("address")),
    Field("identity.city", "City", "Identity", "users", _user_text("city")),
    Field("identity.state", "State", "Identity", "users", _user_text("state")),
    Field("identity.zip", "ZIP code", "Identity", "users", _user_text("zip_code")),
    Field("identity.spouse", "Spouse name", "Identity", "bureau", _fs_text("wife_husband_names")),
    # --- Property -------------------------------------------------------
    Field("property.market_value", "Home market value", "Property", "bureau", _fs_money("home_market_value")),
    Field("property.purchase_price", "Purchase price", "Property", "bureau", _fs_money("purchase_price")),
    Field("property.purchase_date", "Purchase date", "Property", "bureau", _fs_date("purchase_date")),
    Field("property.taxes", "Property taxes", "Property", "bureau", _fs_money("property_taxes")),
    Field("property.insurance", "Homeowners insurance", "Property", "bureau", _fs_money("homeowners_insurance_annual")),
    # --- Mortgage -------------------------------------------------------
    Field(
        "mortgage.lender", "Lender", "Mortgage", "bureau", _fs_text("lender"),
        deed_path="currentMortgages.0.lenderName",  # CONFIRMED
    ),
    Field(
        "mortgage.rate", "Mortgage rate", "Mortgage", "bureau", _fs_rate("mortgage_current_rate"),
        deed_path="currentMortgages.0.interestRate",  # CONFIRMED
    ),
    Field("mortgage.balance", "Mortgage balance", "Mortgage", "bureau", _fs_money("mortgage_overall_balance")),
    Field("mortgage.payment", "Mortgage payment", "Mortgage", "bureau", _fs_money("mortgage_monthly_payment")),
    Field(
        "mortgage.original_amount", "Original loan amount", "Mortgage", "bureau",
        _fs_money("original_loan_amount"),
        deed_path="currentMortgages.0.amount",  # CONFIRMED
    ),
    Field(
        "mortgage.original_date", "Original loan date", "Mortgage", "bureau",
        _fs_date("original_loan_date"),
        deed_path=None,  # Task 0 Step 5: documentDate or recordingDate
    ),
    Field(
        "mortgage.term", "Mortgage term", "Mortgage", "bureau",
        _fs_count("mortgage_term_length"),
        deed_path="currentMortgages.0.term",  # CONFIRMED
    ),
    # --- Debts ----------------------------------------------------------
    Field("debts.revolving", "Revolving debt", "Debts", "bureau", _fs_money("resolving_debt", zero_is_real=True)),
    Field("debts.installment", "Installment debt", "Debts", "bureau", _fs_money("installment_debt", zero_is_real=True)),
    Field("debts.auto", "Auto loan balance", "Debts", "bureau", _fs_money("auto_loan_total_balance", zero_is_real=True)),
    Field("debts.student", "Student loan balance", "Debts", "bureau", _fs_money("student_loan_balance", zero_is_real=True)),
    Field("debts.heloc", "HELOC balance", "Debts", "bureau", _fs_money("heloc_balance", zero_is_real=True)),
    # --- Derived --------------------------------------------------------
    Field("derived.savings", "Cached monthly savings", "Derived", "computed", _fs_money("cached_monthly_savings", zero_is_real=True)),
]

_BY_KEY = {field.key: field for field in FIELDS}


def field_by_key(key):
    """Look up one field. Raises KeyError on an unknown key, by design."""
    return _BY_KEY[key]


def deed_fillable_fields():
    return [field for field in FIELDS if field.deed_path is not None]
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_completeness_registry -v 2
```

Expected: `OK` — 15 tests.

- [ ] **Step 5: Register the module in CI**

```
            sales_app.tests.test_completeness_registry \
```

- [ ] **Step 6: Format and commit**

```bash
black sales_app/completeness sales_app/tests/test_completeness_registry.py
git add sales_app/completeness/registry.py .github/workflows/ci-cd.yml sales_app/tests/test_completeness_registry.py
git commit -m "feat(315): declare the profile field registry"
```

---

## Task 4: Parse a deed payload

**Prerequisite: Task 0 must be complete.** Write these tests against the *recorded* fixture, reading the real paths out of it — do not write assertions against paths this plan guessed.

**Files:**
- Create: `sales_app/completeness/deed.py`
- Test: `sales_app/tests/test_property_deed.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_property_deed.py`:

```python
"""Turning one PropertyDetail payload into stored columns.

Fixture-driven on purpose. The vendor schema was never documented here, and a
parser written against an imagined payload silently extracts None for every
field -- which then reads on the report as "the vendor has no data" rather than
"we looked in the wrong place".

Update the EXPECTED_* constants below to match the real recorded fixture from
Task 0 before implementing.

SimpleTestCase: pure JSON-in/dict-out, no models, no database.
"""

import json
from pathlib import Path

from django.test import SimpleTestCase

from sales_app.completeness.deed import (
    Outcome,
    classify_outcome,
    extract_deed,
    name_matches,
    read_path,
)

FIXTURES = Path(__file__).parent / "fixtures"
HIT = json.loads((FIXTURES / "property_detail_hit.json").read_text(encoding="utf-8"))
NOT_FOUND = json.loads(
    (FIXTURES / "property_detail_not_found.json").read_text(encoding="utf-8")
)


class ReadPathTests(SimpleTestCase):
    def test_reads_a_nested_key(self):
        self.assertEqual(read_path({"a": {"b": 1}}, "a.b"), 1)

    def test_reads_a_list_index(self):
        self.assertEqual(read_path({"a": [{"b": 2}]}, "a.0.b"), 2)

    def test_missing_key_returns_none(self):
        self.assertIsNone(read_path({"a": {}}, "a.b"))

    def test_index_past_the_end_returns_none(self):
        self.assertIsNone(read_path({"a": []}, "a.0.b"))

    def test_none_payload_returns_none(self):
        self.assertIsNone(read_path(None, "a.b"))


class ClassifyOutcomeTests(SimpleTestCase):
    def test_a_real_response_with_a_mortgage_is_a_hit(self):
        self.assertEqual(classify_outcome(HIT), Outcome.HIT)

    def test_a_404_body_is_not_found(self):
        self.assertEqual(classify_outcome(NOT_FOUND), Outcome.NOT_FOUND)

    def test_the_error_marker_from_the_client_is_not_found(self):
        """fetch_property_detail_api returns this shape on a 404."""
        self.assertEqual(
            classify_outcome({"_error": "not_found", "statusCode": 404}),
            Outcome.NOT_FOUND,
        )

    def test_a_property_with_no_current_mortgage_is_no_mortgage(self):
        self.assertEqual(
            classify_outcome({"data": {"currentMortgages": []}}), Outcome.NO_MORTGAGE
        )

    def test_none_is_an_error(self):
        self.assertEqual(classify_outcome(None), Outcome.ERROR)


class ExtractDeedTests(SimpleTestCase):
    def test_extracts_the_lender_name(self):
        # Replace with the value in the recorded fixture.
        self.assertEqual(extract_deed(HIT)["lender_name"], "EXAMPLE MORTGAGE CO")

    def test_returns_every_declared_column(self):
        extracted = extract_deed(HIT)
        for key in (
            "lender_name",
            "interest_rate",
            "loan_type",
            "loan_amount",
            "term_months",
            "recording_date",
            "maturity_date",
            "estimated_value",
        ):
            self.assertIn(key, extracted)

    def test_absent_fields_come_back_as_none_not_missing_keys(self):
        extracted = extract_deed({"data": {"currentMortgages": [{}]}})
        self.assertIsNone(extracted["lender_name"])
        self.assertIsNone(extracted["interest_rate"])

    def test_a_not_found_payload_extracts_nothing(self):
        extracted = extract_deed(NOT_FOUND)
        self.assertTrue(all(value is None for value in extracted.values()))


class NameMatchTests(SimpleTestCase):
    def test_exact_owner_name_matches(self):
        payload = {"data": {"ownerInfo": {"owner1FullName": "JOHN KRAKOV"}}}
        self.assertTrue(name_matches(payload, "JOHN", "KRAKOV"))

    def test_middle_initial_still_matches(self):
        payload = {"data": {"ownerInfo": {"owner1FullName": "JOHN D KRAKOV"}}}
        self.assertTrue(name_matches(payload, "JOHN", "KRAKOV"))

    def test_case_and_spacing_are_ignored(self):
        payload = {"data": {"ownerInfo": {"owner1FullName": "  john   krakov "}}}
        self.assertTrue(name_matches(payload, "John", "Krakov"))

    def test_a_different_family_does_not_match(self):
        payload = {"data": {"ownerInfo": {"owner1FullName": "SARAH MILLER"}}}
        self.assertFalse(name_matches(payload, "JOHN", "KRAKOV"))

    def test_same_last_name_different_first_does_not_match(self):
        """Fails closed: a neighbour or relative is not this client."""
        payload = {"data": {"ownerInfo": {"owner1FullName": "SARAH KRAKOV"}}}
        self.assertFalse(name_matches(payload, "JOHN", "KRAKOV"))

    def test_no_owner_block_does_not_match(self):
        self.assertFalse(name_matches({"data": {}}, "JOHN", "KRAKOV"))

    def test_missing_client_name_does_not_match(self):
        payload = {"data": {"ownerInfo": {"owner1FullName": "JOHN KRAKOV"}}}
        self.assertFalse(name_matches(payload, None, None))
```

- [ ] **Step 2: Run it to make sure it fails**

```bash
python manage.py test sales_app.tests.test_property_deed -v 2
```

Expected: FAIL — `ModuleNotFoundError: No module named 'sales_app.completeness.deed'`

- [ ] **Step 3: Write the implementation**

Create `sales_app/completeness/deed.py`. **Set `DEED_PATHS` and `OWNER_NAME_PATHS` to the paths recorded in Task 0 Step 5.**

```python
"""Turn one RealEstateAPI PropertyDetail payload into stored columns.

A deed lender and a credit-bureau servicer are different facts and legitimately
differ -- loans get sold and serviced elsewhere. Nothing here decides which is
"right"; it records what public records say so the display layer can fall back
to it, labelled.

Every path below was read out of a real recorded payload (Task 0). If the
vendor changes shape, the parser returns None rather than raising, and the
outcome column records that we looked.
"""

from decimal import Decimal, InvalidOperation

# Paths confirmed against sales_app/tests/fixtures/property_detail_hit.json.
DEED_PATHS = {
    "lender_name": "data.currentMortgages.0.lenderName",
    "interest_rate": "data.currentMortgages.0.interestRate",
    "loan_type": "data.currentMortgages.0.loanType",
    "loan_amount": "data.currentMortgages.0.amount",
    "term_months": "data.currentMortgages.0.term",
    "recording_date": "data.currentMortgages.0.recordingDate",
    "maturity_date": "data.currentMortgages.0.maturityDate",
    "estimated_value": "data.estimatedValue",
}

# Checked in order; the first non-empty one is used for the name confirmation.
OWNER_NAME_PATHS = (
    "data.ownerInfo.owner1FullName",
    "data.lastSale.grantee",
)

MORTGAGES_PATH = "data.currentMortgages"


class Outcome:
    HIT = "hit"
    NOT_FOUND = "not_found"
    NO_MORTGAGE = "no_mortgage"
    ERROR = "error"


def read_path(payload, path):
    """Read a dotted path, treating an integer segment as a list index.

    Returns None for any break in the chain rather than raising -- a missing
    key and a null value are the same answer for our purposes.
    """
    current = payload
    for segment in path.split("."):
        if current is None:
            return None
        if segment.isdigit():
            if not isinstance(current, (list, tuple)):
                return None
            index = int(segment)
            if index >= len(current):
                return None
            current = current[index]
            continue
        if not isinstance(current, dict):
            return None
        current = current.get(segment)
    return current


def classify_outcome(payload):
    """What kind of answer did we get."""
    if not isinstance(payload, dict):
        return Outcome.ERROR
    if payload.get("_error") == "not_found" or payload.get("statusCode") == 404:
        return Outcome.NOT_FOUND
    mortgages = read_path(payload, MORTGAGES_PATH)
    if mortgages is None:
        mortgages = payload.get("currentMortgages")
    if mortgages is None:
        return Outcome.NOT_FOUND
    if len(mortgages) == 0:
        return Outcome.NO_MORTGAGE
    return Outcome.HIT


def _to_decimal(value):
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _to_int(value):
    if value in (None, ""):
        return None
    try:
        return int(Decimal(str(value)))
    except (InvalidOperation, ValueError):
        return None


def _to_text(value):
    if value in (None, ""):
        return None
    text = str(value).strip()
    return text or None


_COERCE = {
    "lender_name": _to_text,
    "interest_rate": _to_decimal,
    "loan_type": _to_text,
    "loan_amount": _to_decimal,
    "term_months": _to_int,
    "recording_date": _to_text,
    "maturity_date": _to_text,
    "estimated_value": _to_decimal,
}


def extract_deed(payload):
    """Every declared column, always present, None where the vendor had nothing.

    Returning the full key set unconditionally matters: a caller that does
    ``extracted.get("lender_name")`` cannot tell a typo from an absent value,
    and this is how a wrong path masquerades as poor vendor coverage.
    """
    extracted = {}
    for column, path in DEED_PATHS.items():
        raw = read_path(payload, path) if isinstance(payload, dict) else None
        extracted[column] = _COERCE[column](raw)
    return extracted


def _tokens(text):
    return [part for part in str(text).upper().replace(",", " ").split() if part]


def name_matches(payload, first_name, last_name):
    """Confirm the property belongs to this client.

    The address already found the property; this only guards against the
    address resolving to a different household. Requires BOTH the last name and
    the first name (or its initial) to appear in the owner block, so a relative
    or a previous owner sharing a surname fails closed to no match.
    """
    if not first_name or not last_name:
        return False
    owner = None
    for path in OWNER_NAME_PATHS:
        owner = read_path(payload, path)
        if owner:
            break
    if not owner:
        return False
    owner_tokens = _tokens(owner)
    if not owner_tokens:
        return False
    last = str(last_name).upper().strip()
    first = str(first_name).upper().strip()
    if last not in owner_tokens:
        return False
    return first in owner_tokens or any(
        token == first[0] or token.startswith(first) for token in owner_tokens
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_property_deed -v 2
```

Expected: `OK` — 21 tests. If `test_extracts_the_lender_name` fails, the fixture value and the assertion disagree — fix the *assertion* to match the recorded fixture, never the fixture to match the plan.

- [ ] **Step 5: Register the module in CI**

```
            sales_app.tests.test_property_deed \
```

- [ ] **Step 6: Format and commit**

```bash
black sales_app/completeness sales_app/tests/test_property_deed.py
git add sales_app/completeness/deed.py .github/workflows/ci-cd.yml sales_app/tests/test_property_deed.py
git commit -m "feat(315): parse PropertyDetail payloads into stored columns"
```

---

## Task 5: The three sidecar tables

**Files:**
- Modify: `sales_app/models.py` (append at end of file)
- Create: `sales_app/migrations/0023_property_records.py` (generated)
- Test: `sales_app/tests/test_property_models.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_property_models.py`:

```python
"""The three sidecar tables.

TestCase, not SimpleTestCase: unlike Users and FinancialStatus these are
managed=True, so the test runner creates them and real ORM writes work.

They are sidecars keyed by a plain integer, following PreFiPrequalification --
there is no ForeignKey to users because that table is managed=False and Django
cannot enforce the constraint from here.
"""

from decimal import Decimal

from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone

from sales_app.models import ApiCallLedger, CompletenessSnapshot, PropertyRecord


class PropertyRecordTests(TestCase):
    def test_stores_a_hit_with_extracted_columns(self):
        record = PropertyRecord.objects.create(
            user_id=97513,
            address_used="30485 RIVER POINTE TRL, UNDERWOOD MN 56586",
            outcome=PropertyRecord.Outcome.HIT,
            payload={"data": {"currentMortgages": [{"lenderName": "UMC MORTGAGE"}]}},
            lender_name="UMC MORTGAGE",
            interest_rate=Decimal("4.250"),
            loan_amount=Decimal("254000.00"),
            term_months=360,
            name_confirmed=True,
            fetched_at=timezone.now(),
        )
        self.assertEqual(
            PropertyRecord.objects.get(pk=record.pk).lender_name, "UMC MORTGAGE"
        )

    def test_raw_payload_survives_a_round_trip(self):
        """A field we did not extract must be a migration later, not a re-fetch."""
        PropertyRecord.objects.create(
            user_id=1,
            address_used="X",
            outcome=PropertyRecord.Outcome.HIT,
            payload={"data": {"unexpected": {"nested": [1, 2, 3]}}},
            fetched_at=timezone.now(),
        )
        stored = PropertyRecord.objects.get(user_id=1)
        self.assertEqual(stored.payload["data"]["unexpected"]["nested"], [1, 2, 3])

    def test_one_record_per_user(self):
        PropertyRecord.objects.create(
            user_id=42, address_used="X", outcome="hit", fetched_at=timezone.now()
        )
        with self.assertRaises(IntegrityError):
            PropertyRecord.objects.create(
                user_id=42, address_used="Y", outcome="hit", fetched_at=timezone.now()
            )

    def test_name_confirmed_defaults_to_false(self):
        """Fails closed: an unconfirmed record must never reach the profile."""
        record = PropertyRecord.objects.create(
            user_id=7, address_used="X", outcome="hit", fetched_at=timezone.now()
        )
        self.assertFalse(record.name_confirmed)

    def test_a_miss_is_recorded_too(self):
        """Not storing misses means paying for the same nothing every month."""
        PropertyRecord.objects.create(
            user_id=8,
            address_used="1 NOWHERE RD",
            outcome=PropertyRecord.Outcome.NOT_FOUND,
            fetched_at=timezone.now(),
        )
        self.assertEqual(
            PropertyRecord.objects.filter(outcome="not_found").count(), 1
        )


class ApiCallLedgerTests(TestCase):
    def test_records_a_call(self):
        ApiCallLedger.objects.create(
            caller=ApiCallLedger.Caller.BACKFILL,
            user_id=97513,
            outcome="hit",
            called_at=timezone.now(),
        )
        self.assertEqual(ApiCallLedger.objects.count(), 1)

    def test_endpoint_defaults_to_property_detail(self):
        entry = ApiCallLedger.objects.create(
            caller=ApiCallLedger.Caller.PAGE_VIEW, called_at=timezone.now()
        )
        self.assertEqual(entry.endpoint, "PropertyDetail")

    def test_user_id_is_optional(self):
        """A page view we cannot attribute still consumed an allowance call."""
        ApiCallLedger.objects.create(
            caller=ApiCallLedger.Caller.OTHER, called_at=timezone.now()
        )
        self.assertEqual(ApiCallLedger.objects.count(), 1)


class CompletenessSnapshotTests(TestCase):
    def test_stores_one_row_per_field_per_run(self):
        run_at = timezone.now()
        CompletenessSnapshot.objects.create(
            run_at=run_at, field_key="mortgage.lender", ok=198108, missing=27354, suspect=0
        )
        CompletenessSnapshot.objects.create(
            run_at=run_at, field_key="mortgage.rate", ok=214285, missing=1, suspect=0
        )
        self.assertEqual(CompletenessSnapshot.objects.filter(run_at=run_at).count(), 2)
```

- [ ] **Step 2: Run it to make sure it fails**

```bash
python manage.py test sales_app.tests.test_property_models -v 2
```

Expected: FAIL — `ImportError: cannot import name 'PropertyRecord' from 'sales_app.models'`

- [ ] **Step 3: Write the models**

Append to `sales_app/models.py`:

```python
class PropertyRecord(models.Model):
    """What public deed records say about one client's property.

    Sidecar table rather than columns on FinancialStatus, because that table is
    managed=False and its positional contract breaks if its field count changes
    (see views._user_positional_data).

    Nothing here feeds a calculation. A deed lender and a credit-bureau
    servicer are different facts and legitimately differ, so these values fill
    display gaps only, labelled as public-record sourced.
    """

    class Outcome(models.TextChoices):
        HIT = "hit", "Hit"
        NOT_FOUND = "not_found", "Address not found"
        NO_MORTGAGE = "no_mortgage", "No mortgage on record"
        ERROR = "error", "Error"

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(unique=True, help_text="FK to users.user_id")
    address_used = models.CharField(
        max_length=255,
        help_text="The address the call was made with; detects a moved client.",
    )
    outcome = models.CharField(max_length=20, choices=Outcome.choices)
    payload = models.JSONField(
        null=True,
        blank=True,
        help_text="Raw vendor response, kept whole so a new field is a migration, not a re-fetch.",
    )
    lender_name = models.CharField(max_length=255, null=True, blank=True)
    interest_rate = models.DecimalField(
        max_digits=6, decimal_places=3, null=True, blank=True
    )
    loan_type = models.CharField(max_length=64, null=True, blank=True)
    loan_amount = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    term_months = models.IntegerField(null=True, blank=True)
    recording_date = models.CharField(max_length=32, null=True, blank=True)
    maturity_date = models.CharField(max_length=32, null=True, blank=True)
    estimated_value = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    name_confirmed = models.BooleanField(
        default=False,
        help_text="Client name matched the owner block. Unconfirmed records never display.",
    )
    fetched_at = models.DateTimeField(help_text="Drives the re-fetch cooldown.")

    class Meta:
        db_table = "property_records"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(fields=["outcome"], name="idx_property_outcome"),
            models.Index(fields=["fetched_at"], name="idx_property_fetched"),
        ]

    def __str__(self):
        return f"PropertyRecord user={self.user_id} outcome={self.outcome}"


class ApiCallLedger(models.Model):
    """One row per RealEstateAPI call, whoever made it.

    The portal calls PropertyDetail on every Property Data page view, and that
    spend was invisible. Without counting it, "30,000 free calls a month" is a
    number we cannot check a backfill against.
    """

    class Caller(models.TextChoices):
        PAGE_VIEW = "page_view", "Portal page view"
        BACKFILL = "backfill", "Backfill command"
        OTHER = "other", "Other"

    id = models.BigAutoField(primary_key=True)
    called_at = models.DateTimeField(db_index=True)
    endpoint = models.CharField(max_length=64, default="PropertyDetail")
    caller = models.CharField(max_length=20, choices=Caller.choices)
    user_id = models.IntegerField(null=True, blank=True, help_text="FK to users.user_id")
    outcome = models.CharField(max_length=20, null=True, blank=True)

    class Meta:
        db_table = "api_call_ledger"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(fields=["called_at", "endpoint"], name="idx_ledger_month"),
        ]

    def __str__(self):
        return f"ApiCallLedger {self.endpoint} by {self.caller} at {self.called_at}"


class CompletenessSnapshot(models.Model):
    """One audit run's counts for one field, so progress is visible over time."""

    id = models.BigAutoField(primary_key=True)
    run_at = models.DateTimeField(db_index=True)
    field_key = models.CharField(max_length=64)
    ok = models.IntegerField(default=0)
    missing = models.IntegerField(default=0)
    suspect = models.IntegerField(default=0)

    class Meta:
        db_table = "completeness_snapshots"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(fields=["run_at", "field_key"], name="idx_snapshot_run"),
        ]

    def __str__(self):
        return f"CompletenessSnapshot {self.field_key} @ {self.run_at}"
```

- [ ] **Step 4: Generate the migration**

```bash
python manage.py makemigrations sales_app --name property_records
```

Expected: `Migrations for 'sales_app': sales_app/migrations/0023_property_records.py` creating three models.

If it also proposes changes to `Users`, `FinancialStatus` or any other `managed = False` model, **stop and discard** — that means an unrelated drift is being swept in. Regenerate after resolving it separately.

- [ ] **Step 5: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_property_models -v 2
```

Expected: `OK` — 9 tests.

- [ ] **Step 6: Register the module in CI**

```
            sales_app.tests.test_property_models \
```

- [ ] **Step 7: Format and commit**

```bash
black sales_app/models.py sales_app/tests/test_property_models.py
git add sales_app/models.py sales_app/migrations/0023_property_records.py .github/workflows/ci-cd.yml sales_app/tests/test_property_models.py
git commit -m "feat(315): add property record, api call ledger and snapshot tables"
```

---

## Task 6: Evaluate and aggregate

**Files:**
- Create: `sales_app/completeness/audit.py`
- Test: `sales_app/tests/test_completeness_audit.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_completeness_audit.py`:

```python
"""Evaluating the registry per client and rolling the results up.

SimpleTestCase with stub users: Users and FinancialStatus are managed=False so
the runner creates no tables, and these functions take already-loaded objects
anyway -- the queryset lives in the command, not here.
"""

from django.test import SimpleTestCase

from sales_app.completeness.audit import (
    aggregate,
    deed_fillable_gaps,
    evaluate_user,
    has_usable_address,
    most_common_gaps,
)
from sales_app.completeness.registry import Field
from sales_app.completeness.status import Status


def field(key, result, deed_path=None, group="Mortgage"):
    return Field(
        key=key,
        label=key,
        group=group,
        source="bureau",
        status=lambda user, fs: result,
        deed_path=deed_path,
    )


class StubUser:
    def __init__(self, address="1 MAIN ST", zip_code="55555", first_name="A", last_name="B"):
        self.address = address
        self.zip_code = zip_code
        self.first_name = first_name
        self.last_name = last_name


class EvaluateUserTests(SimpleTestCase):
    def test_returns_a_status_per_field(self):
        fields = [field("a", Status.OK), field("b", Status.MISSING)]
        self.assertEqual(
            evaluate_user(StubUser(), None, fields),
            {"a": Status.OK, "b": Status.MISSING},
        )


class AggregateTests(SimpleTestCase):
    def test_counts_each_state_per_field(self):
        fields = [field("a", Status.OK)]
        rows = [
            {"a": Status.OK},
            {"a": Status.MISSING},
            {"a": Status.MISSING},
            {"a": Status.SUSPECT},
        ]
        totals = aggregate(rows, fields)
        self.assertEqual(totals["a"]["ok"], 1)
        self.assertEqual(totals["a"]["missing"], 2)
        self.assertEqual(totals["a"]["suspect"], 1)

    def test_a_field_nobody_had_still_appears_with_zeros(self):
        """A field absent from the report reads as healthy. It is not."""
        totals = aggregate([], [field("a", Status.OK)])
        self.assertEqual(totals["a"], {"ok": 0, "missing": 0, "suspect": 0})


class MostCommonGapsTests(SimpleTestCase):
    def test_orders_by_missing_plus_suspect_descending(self):
        totals = {
            "small": {"ok": 100, "missing": 1, "suspect": 0},
            "big": {"ok": 10, "missing": 50, "suspect": 41},
            "medium": {"ok": 50, "missing": 20, "suspect": 0},
        }
        self.assertEqual(
            [key for key, _ in most_common_gaps(totals)], ["big", "medium", "small"]
        )

    def test_suspect_counts_toward_the_ranking(self):
        """A field that is 100% present-but-wrong is a total gap, not a clean one."""
        totals = {
            "wrong": {"ok": 0, "missing": 0, "suspect": 99},
            "absent": {"ok": 0, "missing": 50, "suspect": 0},
        }
        self.assertEqual([key for key, _ in most_common_gaps(totals)][0], "wrong")


class DeedFillableGapsTests(SimpleTestCase):
    def test_lists_only_gap_fields_that_a_deed_can_fill(self):
        fields = [
            field("fillable", Status.MISSING, deed_path="a.b"),
            field("not_fillable", Status.MISSING),
            field("fine", Status.OK, deed_path="c.d"),
        ]
        statuses = {"fillable": Status.MISSING, "not_fillable": Status.MISSING, "fine": Status.OK}
        self.assertEqual(deed_fillable_gaps(statuses, fields), ["fillable"])

    def test_a_suspect_value_counts_as_a_gap(self):
        fields = [field("f", Status.SUSPECT, deed_path="a.b")]
        self.assertEqual(deed_fillable_gaps({"f": Status.SUSPECT}, fields), ["f"])


class UsableAddressTests(SimpleTestCase):
    def test_a_full_address_is_usable(self):
        self.assertTrue(has_usable_address(StubUser()))

    def test_a_blank_street_is_not(self):
        """Calling on a blank address is a guaranteed wasted allowance call."""
        self.assertFalse(has_usable_address(StubUser(address="")))

    def test_a_missing_zip_is_not(self):
        self.assertFalse(has_usable_address(StubUser(zip_code=None)))

    def test_a_zero_sentinel_address_is_not(self):
        self.assertFalse(has_usable_address(StubUser(address="0")))
```

- [ ] **Step 2: Run it to make sure it fails**

```bash
python manage.py test sales_app.tests.test_completeness_audit -v 2
```

Expected: FAIL — `ModuleNotFoundError: No module named 'sales_app.completeness.audit'`

- [ ] **Step 3: Write the implementation**

Create `sales_app/completeness/audit.py`:

```python
"""Evaluate the registry for one client and roll many clients up.

Takes already-loaded objects. The queryset that streams 225,000 users lives in
the command, so these stay unit-testable against stubs -- which matters here,
because Users and FinancialStatus are managed=False and no test can create one.
"""

from sales_app.completeness.registry import FIELDS
from sales_app.completeness.status import Status, text_status


def evaluate_user(user, financial_status, fields=None):
    """Every field's status for one client."""
    fields = FIELDS if fields is None else fields
    return {field.key: field.status(user, financial_status) for field in fields}


def aggregate(rows, fields=None):
    """Count ok/missing/suspect per field across many evaluate_user results.

    Every field is seeded at zero first: a field that appeared in no row would
    otherwise be absent from the report, which reads exactly like a field with
    no problems.
    """
    fields = FIELDS if fields is None else fields
    totals = {
        field.key: {"ok": 0, "missing": 0, "suspect": 0} for field in fields
    }
    for row in rows:
        for key, status in row.items():
            if key in totals:
                totals[key][status.value] += 1
    return totals


def most_common_gaps(totals):
    """Fields ordered by how often they are not usable, worst first.

    missing and suspect are summed. A field that is present but wrong for every
    client is a complete gap, not a clean one -- that is the whole reason this
    census counts three states.
    """
    return sorted(
        totals.items(),
        key=lambda item: (item[1]["missing"] + item[1]["suspect"]),
        reverse=True,
    )


def deed_fillable_gaps(statuses, fields=None):
    """Which of this client's gaps a deed record could actually close."""
    fields = FIELDS if fields is None else fields
    return [
        field.key
        for field in fields
        if field.deed_path is not None
        and statuses.get(field.key) in (Status.MISSING, Status.SUSPECT)
    ]


def has_usable_address(user):
    """A call without a street and a ZIP is spent allowance with no answer."""
    street = text_status(getattr(user, "address", None))
    zip_code = text_status(getattr(user, "zip_code", None))
    return street is Status.OK and zip_code is Status.OK
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_completeness_audit -v 2
```

Expected: `OK` — 12 tests.

- [ ] **Step 5: Register the module in CI**

```
            sales_app.tests.test_completeness_audit \
```

- [ ] **Step 6: Format and commit**

```bash
black sales_app/completeness sales_app/tests/test_completeness_audit.py
git add sales_app/completeness/audit.py .github/workflows/ci-cd.yml sales_app/tests/test_completeness_audit.py
git commit -m "feat(315): evaluate and aggregate profile completeness"
```

---

## Task 7: The audit command

**Files:**
- Create: `sales_app/management/commands/audit_profile_completeness.py`
- Test: `sales_app/tests/test_completeness_audit.py` (append)

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_completeness_audit.py`:

```python
from sales_app.completeness.audit import render_report_rows


class RenderReportRowsTests(SimpleTestCase):
    def test_one_row_per_field_with_counts_and_fillability(self):
        totals = {"mortgage.lender": {"ok": 198108, "missing": 27354, "suspect": 0}}
        fields = [field("mortgage.lender", Status.OK, deed_path="a.b")]
        rows = render_report_rows(totals, fields)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["label"], "mortgage.lender")
        self.assertEqual(row["ok"], 198108)
        self.assertEqual(row["missing"], 27354)
        self.assertEqual(row["suspect"], 0)
        self.assertTrue(row["deed"])

    def test_rows_are_ordered_worst_first(self):
        totals = {
            "a": {"ok": 100, "missing": 1, "suspect": 0},
            "b": {"ok": 1, "missing": 100, "suspect": 0},
        }
        fields = [field("a", Status.OK), field("b", Status.OK)]
        self.assertEqual([r["key"] for r in render_report_rows(totals, fields)], ["b", "a"])

    def test_a_field_with_no_deed_path_is_marked_unfillable(self):
        totals = {"a": {"ok": 1, "missing": 1, "suspect": 0}}
        rows = render_report_rows(totals, [field("a", Status.OK)])
        self.assertFalse(rows[0]["deed"])
```

- [ ] **Step 2: Run it to make sure it fails**

```bash
python manage.py test sales_app.tests.test_completeness_audit -v 2
```

Expected: FAIL — `ImportError: cannot import name 'render_report_rows'`

- [ ] **Step 3: Add `render_report_rows` to `audit.py`**

Append to `sales_app/completeness/audit.py`:

```python
def render_report_rows(totals, fields=None):
    """Report rows, worst gap first, ready to print or write to CSV."""
    fields = FIELDS if fields is None else fields
    by_key = {field.key: field for field in fields}
    rows = []
    for key, counts in most_common_gaps(totals):
        field = by_key.get(key)
        rows.append(
            {
                "key": key,
                "label": field.label if field else key,
                "group": field.group if field else "",
                "ok": counts["ok"],
                "missing": counts["missing"],
                "suspect": counts["suspect"],
                "deed": bool(field and field.deed_path),
            }
        )
    return rows
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_completeness_audit -v 2
```

Expected: `OK` — 15 tests.

- [ ] **Step 5: Write the command**

Create `sales_app/management/commands/audit_profile_completeness.py`:

```python
"""EXSTNGIMPL-315: census of every displayed profile field.

Answers "what is most commonly missing" with one row per field, worst first,
and separates MISSING (absent) from SUSPECT (present but not credible) --
because this ticket was caused by the second kind: a lender stored as 0, a rate
stored as -1, a purchase date stored as the string "0".

Read-only. Writes nothing to users or financial_status. --snapshot stores the
counts so progress across months is visible; --write-gap-csv produces the input
fetch_property_data consumes.

    python manage.py audit_profile_completeness --snapshot \\
        --write-summary-csv completeness.csv --write-gap-csv gaps.csv
"""

import csv
import logging

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from sales_app.completeness.audit import (
    aggregate,
    deed_fillable_gaps,
    evaluate_user,
    has_usable_address,
    render_report_rows,
)
from sales_app.completeness.registry import FIELDS
from sales_app.completeness.selection import latest_financial_status
from sales_app.models import CompletenessSnapshot, Users

logger = logging.getLogger(__name__)

CHUNK_SIZE = 2000


class Command(BaseCommand):
    help = (
        "Census of every displayed profile field. Reports what is most commonly "
        "missing, separating absent values from present-but-not-credible ones."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Only examine the first N clients. For a quick look; omit for the full book.",
        )
        parser.add_argument(
            "--write-summary-csv",
            type=str,
            default=None,
            help="Write the per-field counts to this path.",
        )
        parser.add_argument(
            "--write-gap-csv",
            type=str,
            default=None,
            help="Write per-user deed-fillable gaps here; this is fetch_property_data's input.",
        )
        parser.add_argument(
            "--snapshot",
            action="store_true",
            help="Store this run's counts in completeness_snapshots.",
        )

    def handle(self, *args, **options):
        limit = options["limit"]
        if limit is not None and limit < 1:
            raise CommandError("--limit must be at least 1")

        queryset = Users.objects.prefetch_related("financialstatus_set").order_by(
            "user_id"
        )
        if limit:
            queryset = queryset[:limit]

        evaluations = []
        gap_rows = []
        clients = 0
        with_any_gap = 0
        deed_fillable_clients = 0
        fetchable_clients = 0

        for user in queryset.iterator(chunk_size=CHUNK_SIZE):
            clients += 1
            financial_status = latest_financial_status(user)
            statuses = evaluate_user(user, financial_status)
            evaluations.append(statuses)

            gaps = [k for k, v in statuses.items() if v.value != "ok"]
            if gaps:
                with_any_gap += 1
            fillable = deed_fillable_gaps(statuses)
            if fillable:
                deed_fillable_clients += 1
                usable = has_usable_address(user)
                if usable:
                    fetchable_clients += 1
                gap_rows.append(
                    {
                        "user_id": user.user_id,
                        "gaps": ";".join(fillable),
                        "usable_address": "yes" if usable else "no",
                    }
                )

            if clients % 25000 == 0:
                self.stdout.write(f"  examined {clients}...")

        totals = aggregate(evaluations)
        rows = render_report_rows(totals)

        self.stdout.write("")
        self.stdout.write(
            f"{'Field':<28}{'OK':>10}{'MISSING':>11}{'SUSPECT':>10}{'Deed?':>8}"
        )
        self.stdout.write("-" * 67)
        for row in rows:
            self.stdout.write(
                f"{row['label'][:27]:<28}{row['ok']:>10,}{row['missing']:>11,}"
                f"{row['suspect']:>10,}{'yes' if row['deed'] else 'no':>8}"
            )

        self.stdout.write("")
        self.stdout.write(f"clients examined: {clients:,}")
        self.stdout.write(f"  with at least one gap: {with_any_gap:,}")
        self.stdout.write(f"  with a deed-fillable gap: {deed_fillable_clients:,}")
        self.stdout.write(
            f"  ...of those, with a usable address: {fetchable_clients:,}"
        )
        self.stdout.write(
            self.style.WARNING(
                f"estimated calls to close the deed-fillable gaps: {fetchable_clients:,}"
            )
        )

        if options["write_summary_csv"]:
            path = options["write_summary_csv"]
            with open(path, "w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=["key", "label", "group", "ok", "missing", "suspect", "deed"],
                )
                writer.writeheader()
                writer.writerows(rows)
            self.stdout.write(f"wrote {len(rows)} field rows to {path}")

        if options["write_gap_csv"]:
            path = options["write_gap_csv"]
            with open(path, "w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(
                    handle, fieldnames=["user_id", "gaps", "usable_address"]
                )
                writer.writeheader()
                writer.writerows(gap_rows)
            self.stdout.write(f"wrote {len(gap_rows)} client rows to {path}")

        if options["snapshot"]:
            run_at = timezone.now()
            CompletenessSnapshot.objects.bulk_create(
                [
                    CompletenessSnapshot(
                        run_at=run_at,
                        field_key=row["key"],
                        ok=row["ok"],
                        missing=row["missing"],
                        suspect=row["suspect"],
                    )
                    for row in rows
                ]
            )
            self.stdout.write(
                self.style.SUCCESS(f"stored a snapshot of {len(rows)} fields at {run_at}")
            )

        logger.info(
            "audit_profile_completeness: %s clients, %s with a gap, %s fetchable",
            clients,
            with_any_gap,
            fetchable_clients,
        )
```

- [ ] **Step 6: Smoke-test the command against a small slice**

```bash
python manage.py audit_profile_completeness --limit 200
```

Expected: a field table, then the four summary lines. If it raises `ValueError` about the positional contract, a caller lost its `prefetch_related` — the queryset above must keep it.

- [ ] **Step 7: Format and commit**

```bash
black sales_app/completeness sales_app/management/commands/audit_profile_completeness.py sales_app/tests/test_completeness_audit.py
git add sales_app/completeness/audit.py sales_app/management/commands/audit_profile_completeness.py sales_app/tests/test_completeness_audit.py
git commit -m "feat(315): add the profile completeness audit command"
```

---

## Task 8: Count every call

Without this the budget guard is fiction: reps already spend the allowance on Property Data page views and nothing records it.

**Files:**
- Modify: `sales_app/views.py:620` (`fetch_property_detail_api`)
- Test: `sales_app/tests/test_api_call_ledger.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_api_call_ledger.py`:

```python
"""Every RealEstateAPI call gets a ledger row, whoever made it.

The portal has always called PropertyDetail on each Property Data page view.
That spend was invisible, so "30,000 free calls a month" was a number no
backfill could be checked against.

TestCase: ApiCallLedger is managed=True so its table exists. Users is not, so
the user is an unsaved in-memory instance and the HTTP call is mocked.
"""

from unittest.mock import patch

from django.test import TestCase

from sales_app.models import ApiCallLedger, Users
from sales_app.views import fetch_property_detail_api


def build_user():
    return Users(
        user_id=97513,
        first_name="STARR",
        last_name="HARRIS",
        address="30485 RIVER POINTE TRL",
        city="UNDERWOOD",
        state="MN",
        zip_code="56586",
    )


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class LedgerTests(TestCase):
    @patch("sales_app.views.config", return_value="test-key")
    @patch("sales_app.views.requests.post")
    def test_a_successful_call_is_recorded(self, post, _config):
        post.return_value = FakeResponse({"data": {"currentMortgages": [{}]}})
        fetch_property_detail_api(build_user())
        entry = ApiCallLedger.objects.get()
        self.assertEqual(entry.endpoint, "PropertyDetail")
        self.assertEqual(entry.user_id, 97513)

    @patch("sales_app.views.config", return_value="test-key")
    @patch("sales_app.views.requests.post")
    def test_the_caller_defaults_to_page_view(self, post, _config):
        post.return_value = FakeResponse({"data": {"currentMortgages": [{}]}})
        fetch_property_detail_api(build_user())
        self.assertEqual(ApiCallLedger.objects.get().caller, "page_view")

    @patch("sales_app.views.config", return_value="test-key")
    @patch("sales_app.views.requests.post")
    def test_the_backfill_identifies_itself(self, post, _config):
        post.return_value = FakeResponse({"data": {"currentMortgages": [{}]}})
        fetch_property_detail_api(build_user(), caller="backfill")
        self.assertEqual(ApiCallLedger.objects.get().caller, "backfill")

    @patch("sales_app.views.config", return_value="test-key")
    @patch("sales_app.views.requests.post")
    def test_a_404_still_consumed_a_call_and_is_recorded(self, post, _config):
        post.return_value = FakeResponse({"statusCode": 404, "statusMessage": "Not Found"})
        fetch_property_detail_api(build_user())
        self.assertEqual(ApiCallLedger.objects.count(), 1)

    @patch("sales_app.views.config", return_value="test-key")
    @patch("sales_app.views.requests.post")
    def test_a_ledger_failure_never_breaks_the_page(self, post, _config):
        """A rep opening a profile must not 500 because bookkeeping failed."""
        post.return_value = FakeResponse({"data": {"currentMortgages": [{}]}})
        with patch(
            "sales_app.views.ApiCallLedger.objects.create",
            side_effect=RuntimeError("db down"),
        ):
            result = fetch_property_detail_api(build_user())
        self.assertIsNotNone(result)
```

- [ ] **Step 2: Run it to make sure it fails**

```bash
python manage.py test sales_app.tests.test_api_call_ledger -v 2
```

Expected: FAIL — `ApiCallLedger.DoesNotExist` on the first test (no ledger row is written yet).

- [ ] **Step 3: Wire the ledger into the client**

In `sales_app/views.py`, add `ApiCallLedger` to the existing `from sales_app.models import (...)` block.

Change the signature at line 620:

```python
def fetch_property_detail_api(user, comps=False, caller="page_view"):
```

Add this helper immediately above `fetch_property_detail_api`:

```python
def _record_api_call(user, outcome, caller, endpoint="PropertyDetail"):
    """Record one vendor call against the monthly allowance.

    Wrapped: a rep opening a client profile must not see a 500 because
    bookkeeping failed. An unrecorded call under-counts the month, which the
    budget guard's reserve absorbs.
    """
    try:
        ApiCallLedger.objects.create(
            called_at=timezone.now(),
            endpoint=endpoint,
            caller=caller,
            user_id=getattr(user, "user_id", None),
            outcome=outcome,
        )
    except Exception:
        logger.exception("failed to record an %s call in the ledger", endpoint)
```

If `timezone` is not already imported in `views.py`, add `from django.utils import timezone`.

Then, inside `fetch_property_detail_api`, call `_record_api_call` on **every path that actually issued a request**:

- immediately after `response = requests.post(...)` succeeds and the body is parsed, before the `statusCode` branching, record with the outcome derived from the body: `_record_api_call(user, "not_found" if data.get("statusCode") == 404 else "hit", caller)`
- in each `except` branch around the request, record `_record_api_call(user, "error", caller)`

A retry issues a new request and therefore gets its own row — that is correct, the vendor charged for it.

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_api_call_ledger -v 2
```

Expected: `OK` — 5 tests.

- [ ] **Step 5: Register the module in CI**

```
            sales_app.tests.test_api_call_ledger \
```

- [ ] **Step 6: Format and commit**

```bash
black sales_app/views.py sales_app/tests/test_api_call_ledger.py
git add sales_app/views.py .github/workflows/ci-cd.yml sales_app/tests/test_api_call_ledger.py
git commit -m "feat(315): record every RealEstateAPI call in a ledger"
```

---

## Task 9: The allowance arithmetic

**Files:**
- Create: `sales_app/completeness/budget.py`
- Test: `sales_app/tests/test_property_budget.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_property_budget.py`:

```python
"""Spending the 30,000-call monthly allowance deliberately.

The allowance is shared with live rep traffic, so a backfill cannot claim all
of it: the reserve is what stops a bulk run from leaving reps unable to open a
Property Data page for the rest of the month.

TestCase: ApiCallLedger is managed=True. Times are passed in rather than read
from a clock, so the month boundary is testable.
"""

from datetime import datetime, timezone as dt_timezone

from django.test import SimpleTestCase, TestCase

from sales_app.completeness.budget import (
    LIVE_TRAFFIC_RESERVE,
    MONTHLY_ALLOWANCE,
    calls_this_month,
    month_start,
    remaining_for_backfill,
)
from sales_app.models import ApiCallLedger

AUGUST = datetime(2026, 8, 17, 12, 0, tzinfo=dt_timezone.utc)
JULY = datetime(2026, 7, 30, 12, 0, tzinfo=dt_timezone.utc)


class MonthStartTests(SimpleTestCase):
    def test_is_the_first_of_the_month_at_midnight(self):
        start = month_start(AUGUST)
        self.assertEqual((start.year, start.month, start.day), (2026, 8, 1))
        self.assertEqual((start.hour, start.minute, start.second), (0, 0, 0))


class CallsThisMonthTests(TestCase):
    def make(self, when, endpoint="PropertyDetail"):
        ApiCallLedger.objects.create(
            called_at=when, endpoint=endpoint, caller="page_view"
        )

    def test_counts_calls_inside_the_month(self):
        self.make(AUGUST)
        self.make(AUGUST)
        self.assertEqual(calls_this_month(AUGUST), 2)

    def test_ignores_last_month(self):
        self.make(JULY)
        self.assertEqual(calls_this_month(AUGUST), 0)

    def test_counts_page_views_and_backfill_alike(self):
        """Both come out of the same allowance."""
        self.make(AUGUST)
        ApiCallLedger.objects.create(
            called_at=AUGUST, endpoint="PropertyDetail", caller="backfill"
        )
        self.assertEqual(calls_this_month(AUGUST), 2)

    def test_ignores_a_different_endpoint(self):
        self.make(AUGUST, endpoint="SomethingElse")
        self.assertEqual(calls_this_month(AUGUST), 0)


class RemainingForBackfillTests(TestCase):
    def test_a_fresh_month_leaves_allowance_minus_reserve(self):
        self.assertEqual(
            remaining_for_backfill(AUGUST), MONTHLY_ALLOWANCE - LIVE_TRAFFIC_RESERVE
        )

    def test_spend_reduces_what_is_left(self):
        ApiCallLedger.objects.bulk_create(
            [
                ApiCallLedger(called_at=AUGUST, endpoint="PropertyDetail", caller="backfill")
                for _ in range(1000)
            ]
        )
        self.assertEqual(
            remaining_for_backfill(AUGUST),
            MONTHLY_ALLOWANCE - LIVE_TRAFFIC_RESERVE - 1000,
        )

    def test_never_goes_negative(self):
        ApiCallLedger.objects.bulk_create(
            [
                ApiCallLedger(called_at=AUGUST, endpoint="PropertyDetail", caller="backfill")
                for _ in range(MONTHLY_ALLOWANCE + 10)
            ]
        )
        self.assertEqual(remaining_for_backfill(AUGUST), 0)

    def test_the_reserve_is_protected(self):
        """With only the reserve left, a backfill gets nothing."""
        ApiCallLedger.objects.bulk_create(
            [
                ApiCallLedger(called_at=AUGUST, endpoint="PropertyDetail", caller="page_view")
                for _ in range(MONTHLY_ALLOWANCE - LIVE_TRAFFIC_RESERVE)
            ]
        )
        self.assertEqual(remaining_for_backfill(AUGUST), 0)
```

- [ ] **Step 2: Run it to make sure it fails**

```bash
python manage.py test sales_app.tests.test_property_budget -v 2
```

Expected: FAIL — `ModuleNotFoundError: No module named 'sales_app.completeness.budget'`

- [ ] **Step 3: Write the implementation**

Create `sales_app/completeness/budget.py`:

```python
"""How much of the monthly RealEstateAPI allowance a backfill may spend.

The allowance is shared: the portal calls PropertyDetail on every Property Data
page view. A bulk run that claimed all 30,000 would leave reps unable to open a
property page for the rest of the month, so a reserve is held back.

Callers pass ``now`` rather than this module reading a clock, so month
boundaries are testable.
"""

from django.utils import timezone

from sales_app.models import ApiCallLedger

MONTHLY_ALLOWANCE = 30_000
LIVE_TRAFFIC_RESERVE = 3_000
ENDPOINT = "PropertyDetail"


def month_start(now=None):
    now = now or timezone.now()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def calls_this_month(now=None):
    """Every call against the endpoint this calendar month, whoever made it."""
    now = now or timezone.now()
    return ApiCallLedger.objects.filter(
        endpoint=ENDPOINT, called_at__gte=month_start(now), called_at__lte=now
    ).count()


def remaining_for_backfill(now=None):
    """Calls a bulk run may make right now, never below zero."""
    now = now or timezone.now()
    left = MONTHLY_ALLOWANCE - calls_this_month(now) - LIVE_TRAFFIC_RESERVE
    return max(0, left)
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_property_budget -v 2
```

Expected: `OK` — 9 tests.

- [ ] **Step 5: Register the module in CI**

```
            sales_app.tests.test_property_budget \
```

- [ ] **Step 6: Format and commit**

```bash
black sales_app/completeness sales_app/tests/test_property_budget.py
git add sales_app/completeness/budget.py .github/workflows/ci-cd.yml sales_app/tests/test_property_budget.py
git commit -m "feat(315): budget the monthly RealEstateAPI allowance"
```

---

## Task 10: The fetch command

**Files:**
- Create: `sales_app/management/commands/fetch_property_data.py`
- Test: `sales_app/tests/test_fetch_property_data.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_fetch_property_data.py`:

```python
"""Choosing who to fetch, and stopping when the allowance runs out.

The selection logic is pure so it can be tested without a vendor or a users
table. The command wires it to the queryset.

TestCase: PropertyRecord is managed=True and the cooldown reads it.
"""

from datetime import datetime, timedelta, timezone as dt_timezone

from django.test import SimpleTestCase, TestCase

from sales_app.completeness.fetch import (
    COOLDOWN_DAYS,
    NOT_FOUND_COOLDOWN_DAYS,
    needs_fetch,
    plan_fetch,
)
from sales_app.models import PropertyRecord

NOW = datetime(2026, 8, 17, 12, 0, tzinfo=dt_timezone.utc)


class NeedsFetchTests(SimpleTestCase):
    def test_a_client_with_no_record_needs_one(self):
        self.assertTrue(needs_fetch(None, NOW))

    def test_a_recent_hit_is_skipped(self):
        record = PropertyRecord(outcome="hit", fetched_at=NOW - timedelta(days=10))
        self.assertFalse(needs_fetch(record, NOW))

    def test_a_stale_hit_is_refetched(self):
        record = PropertyRecord(
            outcome="hit", fetched_at=NOW - timedelta(days=COOLDOWN_DAYS + 1)
        )
        self.assertTrue(needs_fetch(record, NOW))

    def test_a_recent_miss_is_skipped_for_longer(self):
        """An address does not start resolving; re-asking is pure waste."""
        record = PropertyRecord(
            outcome="not_found", fetched_at=NOW - timedelta(days=COOLDOWN_DAYS + 1)
        )
        self.assertFalse(needs_fetch(record, NOW))

    def test_a_very_stale_miss_is_eventually_retried(self):
        record = PropertyRecord(
            outcome="not_found",
            fetched_at=NOW - timedelta(days=NOT_FOUND_COOLDOWN_DAYS + 1),
        )
        self.assertTrue(needs_fetch(record, NOW))

    def test_refresh_overrides_the_cooldown(self):
        record = PropertyRecord(outcome="hit", fetched_at=NOW)
        self.assertTrue(needs_fetch(record, NOW, refresh=True))

    def test_an_error_is_always_retried(self):
        record = PropertyRecord(outcome="error", fetched_at=NOW)
        self.assertTrue(needs_fetch(record, NOW))


class PlanFetchTests(TestCase):
    def test_caps_at_the_remaining_allowance(self):
        plan = plan_fetch([1, 2, 3, 4, 5], remaining=2, max_calls=None, now=NOW)
        self.assertEqual(plan.to_call, [1, 2])
        self.assertEqual(plan.skipped_for_budget, 3)

    def test_max_calls_can_be_stricter_than_the_allowance(self):
        plan = plan_fetch([1, 2, 3, 4, 5], remaining=100, max_calls=2, now=NOW)
        self.assertEqual(plan.to_call, [1, 2])

    def test_the_allowance_wins_when_it_is_stricter(self):
        plan = plan_fetch([1, 2, 3, 4, 5], remaining=1, max_calls=4, now=NOW)
        self.assertEqual(plan.to_call, [1])

    def test_no_allowance_left_plans_nothing(self):
        plan = plan_fetch([1, 2, 3], remaining=0, max_calls=None, now=NOW)
        self.assertEqual(plan.to_call, [])
        self.assertEqual(plan.skipped_for_budget, 3)

    def test_clients_on_cooldown_are_dropped_before_the_cap(self):
        PropertyRecord.objects.create(
            user_id=2, address_used="X", outcome="hit", fetched_at=NOW
        )
        plan = plan_fetch([1, 2, 3], remaining=10, max_calls=None, now=NOW)
        self.assertEqual(plan.to_call, [1, 3])
        self.assertEqual(plan.skipped_for_cooldown, 1)
```

- [ ] **Step 2: Run it to make sure it fails**

```bash
python manage.py test sales_app.tests.test_fetch_property_data -v 2
```

Expected: FAIL — `ModuleNotFoundError: No module named 'sales_app.completeness.fetch'`

- [ ] **Step 3: Write the selection module**

Create `sales_app/completeness/fetch.py`:

```python
"""Who to fetch, and how many of them the allowance permits.

Kept out of the command so it is testable without a vendor, and so the cap
arithmetic -- the part that decides how much money gets spent -- is covered by
plain unit tests.
"""

from dataclasses import dataclass, field
from datetime import timedelta

from sales_app.models import PropertyRecord

COOLDOWN_DAYS = 180
NOT_FOUND_COOLDOWN_DAYS = 365


def needs_fetch(record, now, refresh=False):
    """Would a call for this client tell us anything new.

    An address that did not resolve does not start resolving, so a miss is held
    for a full year rather than the standard cooldown. An error is retried
    immediately -- it means we never got an answer, not that there is none.
    """
    if refresh or record is None:
        return True
    if record.outcome == PropertyRecord.Outcome.ERROR:
        return True
    if record.outcome == PropertyRecord.Outcome.NOT_FOUND:
        cooldown = NOT_FOUND_COOLDOWN_DAYS
    else:
        cooldown = COOLDOWN_DAYS
    return record.fetched_at <= now - timedelta(days=cooldown)


@dataclass
class FetchPlan:
    to_call: list = field(default_factory=list)
    skipped_for_cooldown: int = 0
    skipped_for_budget: int = 0


def plan_fetch(user_ids, remaining, max_calls, now, refresh=False):
    """Decide exactly which user ids this run will spend a call on."""
    records = {
        record.user_id: record
        for record in PropertyRecord.objects.filter(user_id__in=list(user_ids))
    }
    eligible = []
    skipped_cooldown = 0
    for user_id in user_ids:
        if needs_fetch(records.get(user_id), now, refresh=refresh):
            eligible.append(user_id)
        else:
            skipped_cooldown += 1

    cap = remaining if max_calls is None else min(remaining, max_calls)
    return FetchPlan(
        to_call=eligible[:cap],
        skipped_for_cooldown=skipped_cooldown,
        skipped_for_budget=max(0, len(eligible) - cap),
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_fetch_property_data -v 2
```

Expected: `OK` — 12 tests.

- [ ] **Step 5: Write the command**

Create `sales_app/management/commands/fetch_property_data.py`:

```python
"""EXSTNGIMPL-315: fill display gaps from public deed records.

Reads the gap CSV that audit_profile_completeness produces, or falls back to
every client with a deed-fillable gap and a usable address, and fetches one
PropertyDetail record each. Results land in property_records; nothing is written
to users or financial_status, and nothing reaches a calculation.

Previews unless --apply, so a bare run costs nothing and shows the plan:

    python manage.py audit_profile_completeness --write-gap-csv gaps.csv
    python manage.py fetch_property_data --input-csv gaps.csv --sample 300 --apply
"""

import csv
import logging
import time

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from sales_app.completeness.audit import deed_fillable_gaps, evaluate_user, has_usable_address
from sales_app.completeness.budget import (
    LIVE_TRAFFIC_RESERVE,
    MONTHLY_ALLOWANCE,
    calls_this_month,
    remaining_for_backfill,
)
from sales_app.completeness.deed import classify_outcome, extract_deed, name_matches
from sales_app.completeness.fetch import plan_fetch
from sales_app.completeness.selection import latest_financial_status
from sales_app.models import PropertyRecord, Users
from sales_app.views import fetch_property_detail_api

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Fetch public deed records for clients with a fillable display gap. "
        "Previews unless --apply. Respects the monthly allowance and its reserve."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Actually call the vendor.")
        parser.add_argument("--input-csv", type=str, default=None, help="Gap CSV from the audit command.")
        parser.add_argument("--sample", type=int, default=None, help="Only the first N candidates. Use for the coverage probe.")
        parser.add_argument("--max-calls", type=int, default=None, help="Hard cap for this run.")
        parser.add_argument("--refresh", action="store_true", help="Ignore the cooldown and re-fetch.")
        parser.add_argument("--sleep", type=float, default=0.2, help="Seconds between calls (default: 0.2).")

    def handle(self, *args, **options):
        now = timezone.now()
        remaining = remaining_for_backfill(now)

        self.stdout.write(f"allowance {MONTHLY_ALLOWANCE:,}/month")
        self.stdout.write(f"  used this month (all callers): {calls_this_month(now):,}")
        self.stdout.write(f"  held back for live rep traffic: {LIVE_TRAFFIC_RESERVE:,}")
        self.stdout.write(f"  available to this run: {remaining:,}")

        candidates = self._candidates(options["input_csv"])
        if options["sample"]:
            candidates = candidates[: options["sample"]]

        plan = plan_fetch(
            candidates,
            remaining=remaining,
            max_calls=options["max_calls"],
            now=now,
            refresh=options["refresh"],
        )

        self.stdout.write("")
        self.stdout.write(f"candidates: {len(candidates):,}")
        self.stdout.write(f"  skipped, fetched recently: {plan.skipped_for_cooldown:,}")
        self.stdout.write(f"  skipped, no allowance left: {plan.skipped_for_budget:,}")
        self.stdout.write(f"  will call: {len(plan.to_call):,}")

        if not options["apply"]:
            self.stdout.write(self.style.WARNING("preview only -- pass --apply to spend calls"))
            return

        if not plan.to_call:
            self.stdout.write(self.style.WARNING("nothing to do"))
            return

        counts = {"hit": 0, "not_found": 0, "no_mortgage": 0, "error": 0}
        lender_found = 0
        rate_found = 0
        confirmed = 0

        for index, user_id in enumerate(plan.to_call, start=1):
            try:
                user = Users.objects.get(pk=user_id)
            except Users.DoesNotExist:
                logger.warning("fetch_property_data: user %s no longer exists", user_id)
                continue

            payload = fetch_property_detail_api(user, caller="backfill")
            outcome = classify_outcome(payload)
            extracted = extract_deed(payload)
            matched = name_matches(payload, user.first_name, user.last_name)

            counts[outcome] = counts.get(outcome, 0) + 1
            if extracted["lender_name"]:
                lender_found += 1
            if extracted["interest_rate"] is not None:
                rate_found += 1
            if matched:
                confirmed += 1

            PropertyRecord.objects.update_or_create(
                user_id=user_id,
                defaults={
                    "address_used": f"{user.address}, {user.city} {user.state} {user.zip_code}",
                    "outcome": outcome,
                    "payload": payload if isinstance(payload, dict) else None,
                    "name_confirmed": matched,
                    "fetched_at": timezone.now(),
                    **extracted,
                },
            )

            if index % 100 == 0:
                self.stdout.write(f"  {index}/{len(plan.to_call)}")
            time.sleep(options["sleep"])

        called = sum(counts.values())
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(f"called {called:,}"))
        for outcome, count in counts.items():
            share = (count / called * 100) if called else 0
            self.stdout.write(f"  {outcome}: {count:,} ({share:.1f}%)")
        self.stdout.write(f"lender name returned: {lender_found:,}")
        self.stdout.write(f"interest rate returned: {rate_found:,}")
        self.stdout.write(f"name confirmed (displayable): {confirmed:,}")
        logger.info("fetch_property_data: %s calls, %s confirmed", called, confirmed)

    def _candidates(self, input_csv):
        """User ids to consider, from the audit's gap CSV or computed fresh."""
        if input_csv:
            with open(input_csv, newline="", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
            if not rows:
                raise CommandError(f"{input_csv} has no rows")
            return [
                int(row["user_id"])
                for row in rows
                if row.get("usable_address", "yes") == "yes"
            ]

        self.stdout.write("no --input-csv; recomputing candidates (slower)")
        candidates = []
        queryset = Users.objects.prefetch_related("financialstatus_set").order_by("user_id")
        for user in queryset.iterator(chunk_size=2000):
            statuses = evaluate_user(user, latest_financial_status(user))
            if deed_fillable_gaps(statuses) and has_usable_address(user):
                candidates.append(user.user_id)
        return candidates
```

- [ ] **Step 6: Verify the preview costs nothing**

```bash
python manage.py fetch_property_data --sample 5
```

Expected: the allowance block, the candidate counts, then `preview only -- pass --apply to spend calls`. Confirm no ledger rows were added:

```bash
python manage.py shell -c "from sales_app.models import ApiCallLedger; print(ApiCallLedger.objects.count())"
```

Expected: unchanged from before the command ran.

- [ ] **Step 7: Register the module in CI**

```
            sales_app.tests.test_fetch_property_data \
```

- [ ] **Step 8: Format and commit**

```bash
black sales_app/completeness sales_app/management/commands/fetch_property_data.py sales_app/tests/test_fetch_property_data.py
git add sales_app/completeness/fetch.py sales_app/management/commands/fetch_property_data.py .github/workflows/ci-cd.yml sales_app/tests/test_fetch_property_data.py
git commit -m "feat(315): add the budget-aware property data fetch command"
```

---

## Task 11: The display fallback

**Files:**
- Modify: `sales_app/views.py:1667-1686` and the three call sites at 1774, 1854, 2003
- Modify: `templates/user_detail.html:273`
- Test: `sales_app/tests/test_lender_fallback.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_lender_fallback.py`:

```python
"""A blank bureau lender falls back to the public deed record.

The two are different facts -- a bureau tradeline names the current servicer, a
deed names who wrote the loan -- and they legitimately differ when a loan is
sold. So the fallback is labelled rather than silently substituted, and it never
overwrites a bureau value that exists.

lender feeds NO calculation: it appears once in services.py (the data[25]
assignment) and is otherwise pure display. That is what makes this safe.

SimpleTestCase: FinancialStatus is managed=False, so instances are unsaved and
the property record is a stub.
"""

from django.test import SimpleTestCase

from sales_app.models import FinancialStatus
from sales_app.views import _restore_text_display_fields


class StubRecord:
    def __init__(self, lender_name="DEED LENDER LLC", loan_type=None, name_confirmed=True):
        self.lender_name = lender_name
        self.loan_type = loan_type
        self.name_confirmed = name_confirmed


def calculated():
    return {"financialData": {"lender": 0, "spouseName": 0}}


class LenderFallbackTests(SimpleTestCase):
    def test_a_bureau_lender_is_never_overwritten(self):
        data = calculated()
        _restore_text_display_fields(
            data, FinancialStatus(lender="ROCKET MORTGAGE"), StubRecord()
        )
        self.assertEqual(data["financialData"]["lender"], "ROCKET MORTGAGE")
        self.assertNotIn("lenderSource", data["financialData"])

    def test_a_null_bureau_lender_falls_back(self):
        data = calculated()
        _restore_text_display_fields(data, FinancialStatus(lender=None), StubRecord())
        self.assertEqual(data["financialData"]["lender"], "DEED LENDER LLC")
        self.assertEqual(data["financialData"]["lenderSource"], "deed")

    def test_a_zero_bureau_lender_falls_back(self):
        """The literal symptom on the ticket: a 0 where a name belongs."""
        data = calculated()
        _restore_text_display_fields(data, FinancialStatus(lender="0"), StubRecord())
        self.assertEqual(data["financialData"]["lender"], "DEED LENDER LLC")

    def test_an_unconfirmed_record_is_not_used(self):
        """Fails closed: the address may have resolved to another household."""
        data = calculated()
        _restore_text_display_fields(
            data, FinancialStatus(lender=None), StubRecord(name_confirmed=False)
        )
        self.assertEqual(data["financialData"]["lender"], "")
        self.assertNotIn("lenderSource", data["financialData"])

    def test_a_record_with_no_lender_name_leaves_it_blank(self):
        data = calculated()
        _restore_text_display_fields(
            data, FinancialStatus(lender=None), StubRecord(lender_name=None)
        )
        self.assertEqual(data["financialData"]["lender"], "")

    def test_no_record_at_all_behaves_exactly_as_before(self):
        data = calculated()
        _restore_text_display_fields(data, FinancialStatus(lender=None), None)
        self.assertEqual(data["financialData"]["lender"], "")

    def test_spouse_name_is_still_restored(self):
        data = calculated()
        _restore_text_display_fields(
            data, FinancialStatus(wife_husband_names="JANE DOE"), None
        )
        self.assertEqual(data["financialData"]["spouseName"], "JANE DOE")

    def test_the_deed_loan_type_is_exposed_when_present(self):
        data = calculated()
        _restore_text_display_fields(
            data, FinancialStatus(lender=None), StubRecord(loan_type="FHA")
        )
        self.assertEqual(data["financialData"]["deedLoanType"], "FHA")
```

- [ ] **Step 2: Run it to make sure it fails**

```bash
python manage.py test sales_app.tests.test_lender_fallback -v 2
```

Expected: FAIL — `TypeError: _restore_text_display_fields() takes 2 positional arguments but 3 were given`

- [ ] **Step 3: Extend the seam**

Replace `_restore_text_display_fields` in `sales_app/views.py` with:

```python
def _restore_text_display_fields(calculated_data, financial_status, property_record=None):
    """Undo the NULL->0 coercion for text columns (EXSTNGIMPL-315).

    Only fields the templates render as words. Numeric fields keep the 0
    default, which the calculation engine depends on.

    When the bureau has no lender and a NAME-CONFIRMED public deed record does,
    the deed name is shown and flagged as such. The two are different facts --
    the bureau names the current servicer, the deed names who wrote the loan --
    so the flag is required, not cosmetic. Nothing here reaches a calculation:
    this runs after financialData is built, and lender feeds no arithmetic.
    """
    if not financial_status or not calculated_data:
        return
    financial_data = calculated_data.get("financialData")
    if not financial_data:
        return
    for out_key, column in _TEXT_DISPLAY_FIELDS:
        value = getattr(financial_status, column, None)
        financial_data[out_key] = "" if value is None else value

    if not property_record or not property_record.name_confirmed:
        return

    if property_record.loan_type:
        financial_data["deedLoanType"] = property_record.loan_type

    current = str(financial_data.get("lender") or "").strip()
    if current and current not in _LENDER_PLACEHOLDERS:
        return
    if property_record.lender_name:
        financial_data["lender"] = property_record.lender_name
        financial_data["lenderSource"] = "deed"
```

Add above it, next to `_TEXT_DISPLAY_FIELDS`:

```python
# A lender that is present but means nothing. "0" is what the NULL->0 coercion
# at views.py:1666 produced for 27,354 clients before PR #260.
_LENDER_PLACEHOLDERS = {"0", "-1", "None", "N/A"}
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_lender_fallback -v 2
```

Expected: `OK` — 8 tests.

- [ ] **Step 5: Pass the record at the three call sites**

Add this helper near `_restore_text_display_fields`:

```python
def _property_record_for(user_id):
    """The displayable deed record for a client, or None.

    Unconfirmed and non-hit records are excluded here so no caller has to
    remember the rule.
    """
    return PropertyRecord.objects.filter(
        user_id=user_id,
        outcome=PropertyRecord.Outcome.HIT,
        name_confirmed=True,
    ).first()
```

Add `PropertyRecord` to the `from sales_app.models import (...)` block.

At each of the three existing call sites (around lines 1774, 1854 and 2003), change:

```python
    _restore_text_display_fields(calculated_data, financial_status)
```

to:

```python
    _restore_text_display_fields(
        calculated_data, financial_status, _property_record_for(user.user_id)
    )
```

Use whatever the local variable holding the client is at each site — check that it is in scope; at line 1854 the variable is `full_calculated` for the data argument, so only the third argument is new.

- [ ] **Step 6: Run the full existing suite to prove nothing regressed**

```bash
python manage.py test sales_app.tests.test_positional_contract sales_app.tests.test_services -v 2
```

Expected: `OK`. `test_positional_contract` already exercises `_restore_text_display_fields` with two arguments — the new parameter defaults to `None`, so those calls must still pass unchanged.

- [ ] **Step 7: Label the fallback in the template**

In `templates/user_detail.html`, replace line 273:

```html
                                    <p>{{ calculated_data.financialData.lender }}</p>
```

with:

```html
                                    <p>{{ calculated_data.financialData.lender }}{% if calculated_data.financialData.lenderSource == "deed" %} <small class="text-muted">(public records)</small>{% endif %}</p>
```

Make the same change at line 702.

- [ ] **Step 8: Register the module in CI**

```
            sales_app.tests.test_lender_fallback \
```

- [ ] **Step 9: Format and commit**

```bash
black sales_app/views.py sales_app/tests/test_lender_fallback.py
git add sales_app/views.py templates/user_detail.html .github/workflows/ci-cd.yml sales_app/tests/test_lender_fallback.py
git commit -m "feat(315): fall back to the deed lender when the bureau has none"
```

---

## Task 12: Full-suite verification and the coverage probe

- [ ] **Step 1: Run every test module named in CI**

```bash
python manage.py test sales_app.tests.test_api_call_ledger sales_app.tests.test_campaigns sales_app.tests.test_client_types sales_app.tests.test_completeness_audit sales_app.tests.test_completeness_registry sales_app.tests.test_completeness_selection sales_app.tests.test_completeness_status sales_app.tests.test_dedupe_soft_pull_entries sales_app.tests.test_fetch_property_data sales_app.tests.test_fraction_mortgage_rate sales_app.tests.test_generate_credentials sales_app.tests.test_household_adverse sales_app.tests.test_household_linking sales_app.tests.test_household_merge sales_app.tests.test_household_soft_pull sales_app.tests.test_hud_fha_limits sales_app.tests.test_leftover_debt_copy sales_app.tests.test_lender_fallback sales_app.tests.test_loan_type_copy sales_app.tests.test_pdf_filename sales_app.tests.test_pdf_utils sales_app.tests.test_positional_contract sales_app.tests.test_prefi_adverse sales_app.tests.test_prefi_client sales_app.tests.test_prefi_endpoint sales_app.tests.test_prefi_mapping sales_app.tests.test_prefi_report sales_app.tests.test_print_copy sales_app.tests.test_property_budget sales_app.tests.test_property_deed sales_app.tests.test_property_models sales_app.tests.test_services sales_app.tests.test_soft_pull_update sales_app.tests.test_softpull_adverse sales_app.tests.test_student_loan_consolidation sales_app.tests.test_unknown_mortgage_rate sales_app.tests.test_userform_dedup -v 1
```

Expected: `OK`, with a total roughly 100 tests above the 811 baseline. **Do not proceed on a failure, and do not describe the work as green until this command has actually printed `OK`.**

- [ ] **Step 2: Confirm the CI list matches the modules on disk**

```bash
ls sales_app/tests/test_*.py | sed 's#sales_app/tests/##; s#\.py##' | sort > /tmp/on_disk.txt
grep -o 'sales_app\.tests\.test_[a-z_]*' .github/workflows/ci-cd.yml | sed 's#sales_app\.tests\.##' | sort > /tmp/in_ci.txt
diff /tmp/on_disk.txt /tmp/in_ci.txt
```

Expected: only `test_database` appears on disk and not in CI (deliberately excluded — it hangs on an unguarded amortization loop). Anything else missing is a module CI will never run.

- [ ] **Step 3: Run the census on the full book**

```bash
python manage.py audit_profile_completeness --snapshot \
    --write-summary-csv completeness_2026-08-17.csv \
    --write-gap-csv gaps_2026-08-17.csv
```

Expected: roughly 225,000 clients examined. Record the table — **this is the report the owner asked for.** Sanity-check two known figures: `mortgage.lender` should show a gap near 27,201 (not 27,354, which was counted on the old lowest-id row), and `mortgage.rate` should show close to zero suspects, since PR #262 and PR #267 repaired both bad-rate classes.

If the lender gap comes back at 27,354, the newest-row selection is not being used — check that the command calls `latest_financial_status`.

- [ ] **Step 4: Run the 300-call coverage probe**

```bash
python manage.py fetch_property_data --input-csv gaps_2026-08-17.csv --sample 300 --apply
```

Expected: 300 calls, then the outcome breakdown. **Record `lender name returned`, `interest rate returned` and `name confirmed` as percentages** — these are the numbers that decide whether the full backfill is worth 27,000 calls, and they have never been measured.

- [ ] **Step 5: Report before spending more**

Take the probe percentages back to the owner before Task 13. If `name confirmed` is low, the gate in `name_matches` is too strict for the vendor's owner block and should be revisited — that is a tuning question with a real cost attached, not a decision to make alone.

- [ ] **Step 6: Commit the report artifacts**

```bash
git add completeness_2026-08-17.csv
git commit -m "docs(315): record the first full profile completeness census"
```

Do **not** commit `gaps_2026-08-17.csv` — it is a per-client file and belongs in the scratchpad, not the repo.

---

## Task 13: The full backfill (gated on Task 12's numbers)

Do not start this until the probe percentages have been reported and the owner has said go. It spends most of a month's allowance.

- [ ] **Step 1: Check what the allowance has left**

```bash
python manage.py fetch_property_data --input-csv gaps_2026-08-17.csv
```

Expected: a preview showing available calls and how many clients would be called. No calls are made.

- [ ] **Step 2: Run in bounded batches**

```bash
python manage.py fetch_property_data --input-csv gaps_2026-08-17.csv --max-calls 5000 --apply
```

Repeat until the preview reports nothing left to call. Batching means a vendor problem costs 5,000 calls, not 27,000, and the cooldown makes every re-run resume rather than repeat.

- [ ] **Step 3: Re-run the census and compare**

```bash
python manage.py audit_profile_completeness --snapshot --write-summary-csv completeness_after.csv
```

Expected: the `mortgage.lender` gap falls by the number of confirmed hits. Compare against the snapshot from Task 12 — that comparison is the evidence the work landed, and it is what goes to jane.

---

## Self-Review Notes

**Spec coverage.** Registry → Task 3. Three states → Task 1. Newest-row selection → Task 2. `PropertyRecord` / `ApiCallLedger` / `CompletenessSnapshot` → Task 5. Deed parsing and the name gate → Task 4. Targeting, budget guard, reserve, cooldowns, preview/`--apply`, `--sample` probe → Tasks 9, 10, 12. Report with most-missing ordering, summary CSV, gap CSV, snapshot → Tasks 6, 7. Display seam with the `name_confirmed` gate and the label → Task 11. `ci-cd.yml` registration → every task that adds a module, verified in Task 12 Step 2.

**Deliberately not covered**, matching the spec's non-goals: no `services.py` change, no savings recompute, no adoption of `latest_financial_status` by the other four callers, no portal dashboard, no `book_email_template.html:83` copy change.

**Known soft spot.** Every `deed_path` in Task 3 and every path in `DEED_PATHS` in Task 4 is provisional until Task 0 Step 5 reconciles it against a real payload. Five have been observed in prior work; the rest may not exist. A path that does not exist must become `None`, not a guess — a wrong path reports as "the vendor has no data", which is indistinguishable from poor coverage and would be acted on as if it were true.
