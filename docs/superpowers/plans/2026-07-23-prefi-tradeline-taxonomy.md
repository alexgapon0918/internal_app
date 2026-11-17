# Pre-Fi Tradeline Type + Subcategory Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give every soft-pull tradeline a coarse `category` (unchanged, keeps driving all existing view logic) plus a new `subcategory`, and populate both from Pre-Fi so auto loans, student loans, and second mortgages arrive distinguishable instead of absent.

**Architecture:** Per-tradeline data exists only inside the base64 `ViabilityReportPDF` — there is no structured tradeline array in the Pre-Fi JSON, and the documented `ReportText` is not returned for this account. A new pure module `report.py` turns that PDF into tradelines in Pre-Fi's own vocabulary; the existing `mapping.py` keeps sole ownership of translating those into soft-pull rows. Both are pure functions with no Django and no network. The database change is additive expand/contract: `category` is never touched, so the ~30 read sites in `views.py` keep working.

**Tech Stack:** Django 5.1, Postgres, `pypdf==5.1.0` (already in `requirements.txt:18`), `django.test.SimpleTestCase`.

**Spec:** `docs/superpowers/specs/2026-07-23-prefi-tradeline-taxonomy-design.md`

---

## Before You Start

**Running tests.** `sales_app/settings.py:149` switches the DATABASES block when `'test' in sys.argv` and reads four env vars that are not in `.env`. Tasks 1–5 are all `SimpleTestCase` and never touch a database, but settings are still imported, so the vars must exist. Use dummy values — the runner prints "Skipping setup of unused database(s)" and never connects:

```bash
cd /c/Users/mamma/internal_sales_app
DB_NAME_FOR_TEST=dummy DB_USER_FOR_TEST=dummy DB_PASSWORD_FOR_TEST=dummy DB_HOST_FOR_TEST=localhost \
  ./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_mapping -v 2
```

Tasks 6–8 touch models and the database and need real `DB_*_FOR_TEST` values pointing at a local Postgres.

**Two facts that will confuse you if you don't know them.**

`soft_pull_entries` is created by raw `CREATE TABLE` SQL in `0003_create_softpullentry.py` and has never entered Django's migration state. `makemigrations` therefore proposes a `CreateModel SoftPullEntry` every time; applying it would collide with the live table. Task 6 handles this with `SeparateDatabaseAndState`. Never run a bare `makemigrations` and commit the output.

`save_soft_pull_entry` (`views.py:5570`) does `if form.is_valid()` with **no else branch**. A row with a category the form rejects vanishes silently — no error reaches the rep. This is why every unrecognized vendor string must degrade to a valid coarse category rather than a novel one.

**Guessing is not required for the unknown subtype strings.** The test subject had no installment accounts, so we have never seen how Pre-Fi spells auto or student subtypes. Classification is therefore keyword-based: `AUTO` matches both "Automobile" and "Auto Loan", `STUDENT`/`EDUCATION` matches both "Student Loan" and "Educational". Task 4 puts those keyword tuples in one place so a real sample can tighten them without touching logic.

---

## File Structure

| File | Responsibility |
|---|---|
| `sales_app/utils/prefi/report.py` | **Create.** Vendor PDF → tradelines in Pre-Fi vocabulary. No Django, no network. |
| `sales_app/utils/prefi/mapping.py` | **Modify.** Sole owner of app vocabulary: tradelines → soft-pull rows. |
| `sales_app/models.py` | **Modify.** Six new `SoftPullEntry` fields, one new `PreFiPrequalification` field. |
| `sales_app/migrations/0015_softpull_subcategory.py` | **Create.** State-only `CreateModel` + additive `AddField`s. |
| `sales_app/views.py` | **Modify.** Persist new fields in the save path; wire tradelines + `fico_range` in the endpoint. |
| `sales_app/tests/fixtures/prefi_viability_sample.txt` | **Create.** Synthetic extracted-PDF text, all five sections. |
| `sales_app/tests/test_prefi_report.py` | **Create.** Parser tests. |
| `sales_app/tests/test_prefi_mapping.py` | **Modify.** Taxonomy tests. |

---

## Task 1: FICO range parsing

Production returns `Offers[].Score` as `"680-700"`, not the documented `"800"`. `int("680-700")` raises, the `except` swallows it, and `extract_fico` returns `None` on every real pull.

**Files:**
- Modify: `sales_app/utils/prefi/mapping.py:93-101`
- Test: `sales_app/tests/test_prefi_mapping.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_prefi_mapping.py`:

```python
class TestExtractFico(SimpleTestCase):
    def test_range_score_yields_low_end(self):
        """Production returns a RANGE. Low end because understating a
        qualifying score is the safe direction to be wrong in."""
        data = {"Offers": [{"Score": "680-700"}]}
        self.assertEqual(extract_fico(data), 680)

    def test_single_value_score_still_works(self):
        data = {"Offers": [{"Score": "800"}]}
        self.assertEqual(extract_fico(data), 800)

    def test_highest_low_end_wins_across_offers(self):
        data = {"Offers": [{"Score": "620-640"}, {"Score": "680-700"}]}
        self.assertEqual(extract_fico(data), 680)

    def test_garbage_score_is_ignored(self):
        data = {"Offers": [{"Score": "N/A"}, {"Score": ""}, {}]}
        self.assertIsNone(extract_fico(data))

    def test_no_offers_yields_none(self):
        self.assertIsNone(extract_fico({}))

    def test_score_range_returns_vendor_string_verbatim(self):
        data = {"Offers": [{"Score": "680-700"}]}
        self.assertEqual(extract_score_range(data), "680-700")

    def test_score_range_none_when_absent(self):
        self.assertIsNone(extract_score_range({}))
```

Update the import at the top of the file:

```python
from sales_app.utils.prefi.mapping import (
    extract_fico,
    extract_score_range,
    to_soft_pull_rows,
)
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
DB_NAME_FOR_TEST=dummy DB_USER_FOR_TEST=dummy DB_PASSWORD_FOR_TEST=dummy DB_HOST_FOR_TEST=localhost \
  ./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_mapping -v 2
```

Expected: `ImportError: cannot import name 'extract_score_range'`.

- [ ] **Step 3: Replace `extract_fico` in `mapping.py`**

Replace lines 93-101 with:

```python
def _first_int(value):
    """Leading integer of a score string.

    Production sends a RANGE ("680-700") where the vendor doc promises a
    single value ("800"). Both forms are accepted; the low end is used
    because understating a qualifying score is the safe direction to be
    wrong in when a rep is quoting a borrower.
    """
    match = re.match(r"\s*(\d+)", str(value or ""))
    return int(match.group(1)) if match else None


def extract_fico(data):
    """Highest low-end Score across Offers[], or None if absent/unparseable."""
    scores = [_first_int(offer.get("Score")) for offer in data.get("Offers") or []]
    scores = [s for s in scores if s is not None]
    return max(scores) if scores else None


def extract_score_range(data):
    """The vendor Score string verbatim, e.g. "680-700". None if absent."""
    for offer in data.get("Offers") or []:
        raw = (offer.get("Score") or "").strip()
        if raw:
            return raw
    return None
```

Add `import re` beside `import hashlib` at the top of `mapping.py`.

- [ ] **Step 4: Run tests to verify they pass**

Same command as Step 2. Expected: OK, 18 tests.

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/prefi/mapping.py sales_app/tests/test_prefi_mapping.py
git commit -m "fix(prefi): parse range-form FICO scores

Production returns Offers[].Score as "680-700"; the vendor doc promises
"800". int() raised on every real pull and the except swallowed it, so
extract_fico returned None every time. Found against a live response --
invisible against the synthetic fixture."
```

---

## Task 2: Synthetic viability fixture

**Files:**
- Create: `sales_app/tests/fixtures/prefi_viability_sample.txt`

- [ ] **Step 1: Create the fixture**

Layout is copied from a real `ViabilityReportPDF`; **all names, balances, and account numbers are fabricated.** No real consumer credit report enters this repo. The installment and real-estate rows use provisional subtype spellings — see Task 4 on why classification does not depend on them.

```
CREDIT REPORT
CREDIT REPORT DETAILS
Report Date 01/02/2026
Report Type Credit Report
Mid-Mortgage 680-700
Name Jane Testcase
Age 44
Address 14 UNION ST
SAN DIEGO, CA 92101
ALERTS SUMMARY
Public Records 0
Collections (Open/Closed) 0 / 0
Inquiries (Last 6 Mos) 1
Late Pay (Last 2/2+ Years) 0 / 0
CATEGORIES (# / BALANCE)
Revolving Accounts (Open) 2 / $2,315
Real Estate (Open) 2 / $412,199
Line of Credit Accounts (Open) 1 / $15,000
Installment Accounts (Open) 2 / $41,500
Miscellaneous Accounts (Open) 0 / $0
CREDIT FACTORS
·  Total Rev Usage > 75%
REVOLVING ACCOUNTS (OPEN)
ACCOUNT RESP AGE BALANCE LIMIT % PAYMENT
EXAMPLE CARD SERVICES (Credit Card - X9968) I 2025 $1,799 $2,000 90% $40
SAMPLE BANK USA (Credit Card - X6854) J 2023 $516 $800 65% $25
Totals $2,315 $2,800 83% $65
LINE OF CREDIT ACCOUNTS (OPEN)
ACCOUNT RESP AGE BALANCE LIMIT % PAYMENT
EXAMPLE CREDIT UNION (Home Equity Line of Credit - X4471) I 2021 $15,000 $50,000 30% $210
Totals $15,000 $50,000 30% $210
REAL ESTATE ACCOUNTS (OPEN)
ACCOUNT RESP AGE BALANCE LIMIT % PAYMENT
EXAMPLE MORTGAGE LLC (Conventional Real Estate Mortgage - X1122) I 2020 $402,199 $2,019
SECOND LIEN PARTNERS (Real Estate Junior Liens - X7788) I 2024 $10,000 $145
Totals $412,199 $2,164
INSTALLMENT ACCOUNTS (OPEN)
ACCOUNT RESP AGE BALANCE LIMIT % PAYMENT
EXAMPLE AUTO FINANCE (Automobile - X3310) I 2022 $18,500 $410
DEPT OF EDUCATION (Student Loan - X0091) I 2016 $23,000 $260
Totals $41,500 $670
MISCELLANEOUS ACCOUNTS (OPEN)
No Miscellaneous Accounts
REVOLVING ACCOUNTS (CLOSED)
OLD CLOSED CARD (Credit Card - X5555) I 2015 $0 $1,000 0% $0
LINE OF CREDIT ACCOUNTS (CLOSED)
No Closed Line of Credit Accounts
REAL ESTATE ACCOUNTS (CLOSED)
No Closed Real Estate Accounts
INSTALLMENT ACCOUNTS (CLOSED)
No Closed Installment Accounts
MISCELLANEOUS ACCOUNTS (CLOSED)
No Closed Miscellaneous Accounts
```

Note the real-estate and installment rows have **no LIMIT/% columns** — that asymmetry is real and the row regex must tolerate it.

- [ ] **Step 2: Commit**

```bash
git add sales_app/tests/fixtures/prefi_viability_sample.txt
git commit -m "test(prefi): synthetic viability report fixture

Layout copied from a real ViabilityReportPDF; every name, balance and
account number is fabricated. Real-estate and installment rows carry no
LIMIT/% columns -- that asymmetry is real."
```

---

## Task 3: `report.py` — PDF to tradelines

**Files:**
- Create: `sales_app/utils/prefi/report.py`
- Test: `sales_app/tests/test_prefi_report.py`

- [ ] **Step 1: Write the failing tests**

Create `sales_app/tests/test_prefi_report.py`:

```python
"""Tests for parsing tradelines out of Pre-Fi's ViabilityReportPDF.

SimpleTestCase: pure text-in/dict-out, no models, no database. See the note
in test_prefi_client.py for why that matters in this checkout.
"""

from pathlib import Path

from django.test import SimpleTestCase

from sales_app.utils.prefi.report import parse_tradelines, tradelines_from_response

FIXTURE = Path(__file__).parent / "fixtures" / "prefi_viability_sample.txt"


class TestParseTradelines(SimpleTestCase):
    def setUp(self):
        self.text = FIXTURE.read_text(encoding="utf-8")
        self.rows = parse_tradelines(self.text)

    def test_finds_every_open_tradeline(self):
        self.assertEqual(len(self.rows), 7)

    def test_closed_accounts_are_skipped(self):
        """A closed account is not a debt."""
        lenders = [r["lender"] for r in self.rows]
        self.assertNotIn("OLD CLOSED CARD", lenders)

    def test_revolving_row_fields(self):
        row = next(r for r in self.rows if r["lender"] == "EXAMPLE CARD SERVICES")
        self.assertEqual(row["section"], "revolving")
        self.assertEqual(row["subtype"], "Credit Card")
        self.assertEqual(row["mask"], "X9968")
        self.assertEqual(row["resp"], "I")
        self.assertEqual(row["opened_year"], 2025)
        self.assertEqual(row["balance"], 1799.0)
        self.assertEqual(row["limit"], 2000.0)
        self.assertEqual(row["payment"], 40.0)

    def test_row_without_limit_columns_parses(self):
        """Real-estate and installment rows have no LIMIT/% columns."""
        row = next(r for r in self.rows if r["lender"] == "EXAMPLE AUTO FINANCE")
        self.assertEqual(row["section"], "installment")
        self.assertEqual(row["balance"], 18500.0)
        self.assertEqual(row["payment"], 410.0)
        self.assertIsNone(row["limit"])

    def test_joint_responsibility_is_captured(self):
        row = next(r for r in self.rows if r["lender"] == "SAMPLE BANK USA")
        self.assertEqual(row["resp"], "J")

    def test_totals_and_column_headers_are_not_tradelines(self):
        for row in self.rows:
            self.assertNotIn(row["lender"], ("Totals", "ACCOUNT"))

    def test_sections_are_all_recognised(self):
        self.assertEqual(
            {r["section"] for r in self.rows},
            {"revolving", "line_of_credit", "real_estate", "installment"},
        )

    def test_empty_text_yields_nothing(self):
        self.assertEqual(parse_tradelines(""), [])


class TestTradelinesFromResponse(SimpleTestCase):
    """Extraction failure must be SOFT -- a rep still gets the other rows."""

    def test_missing_pdf_key_yields_nothing(self):
        self.assertEqual(tradelines_from_response({}), [])

    def test_undecodable_base64_yields_nothing(self):
        self.assertEqual(tradelines_from_response({"ViabilityReportPDF": "!!!"}), [])

    def test_valid_base64_that_is_not_a_pdf_yields_nothing(self):
        self.assertEqual(
            tradelines_from_response({"ViabilityReportPDF": "aGVsbG8gd29ybGQ="}), []
        )
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
DB_NAME_FOR_TEST=dummy DB_USER_FOR_TEST=dummy DB_PASSWORD_FOR_TEST=dummy DB_HOST_FOR_TEST=localhost \
  ./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_report -v 2
```

Expected: `ModuleNotFoundError: No module named 'sales_app.utils.prefi.report'`.

- [ ] **Step 3: Create `sales_app/utils/prefi/report.py`**

```python
"""Parse per-tradeline data out of Pre-Fi's ViabilityReportPDF.

Vendor vocabulary ONLY -- section names and column values as the credit
report prints them. mapping.py owns translation to soft-pull categories.

WHY A PDF: there is no structured tradeline array anywhere in the Pre-Fi
JSON, and the documented ReportText (markdown) is NOT returned for this
account. Verified against a live production response 2026-07-23. If
ReportText is ever enabled, add a markdown path here and demote this one to
a fallback -- markdown is materially more robust than extracted PDF text.

Every failure here is SOFT. A missing key, an undecodable blob, or a layout
we do not recognise yields zero tradelines, never an exception: the rep
still gets the property-derived rows and types the rest. Nothing in this
module may fail a pull that would otherwise have succeeded.
"""

import base64
import io
import logging
import re

logger = logging.getLogger(__name__)

# Section header -> our stable key. OPEN only: a closed account is not a debt.
SECTIONS = {
    "REVOLVING ACCOUNTS (OPEN)": "revolving",
    "LINE OF CREDIT ACCOUNTS (OPEN)": "line_of_credit",
    "REAL ESTATE ACCOUNTS (OPEN)": "real_estate",
    "INSTALLMENT ACCOUNTS (OPEN)": "installment",
    "MISCELLANEOUS ACCOUNTS (OPEN)": "miscellaneous",
}

_MONEY = r"\$(-?[\d,]+(?:\.\d{1,2})?)"

# LENDER (Subtype - Xmask) RESP YEAR $BAL [$LIMIT PCT%] $PAY
# The LIMIT/% group is optional: real-estate and installment rows omit it.
_ROW = re.compile(
    r"^(?P<lender>.+?)\s*\("
    r"(?P<subtype>[^)]+?)"
    r"(?:\s*-\s*(?P<mask>[A-Za-z]?\d[\w]*))?"
    r"\)\s+"
    r"(?P<resp>[A-Z])\s+"
    r"(?P<year>\d{4})\s+"
    + _MONEY
    + r"(?:\s+" + _MONEY + r"\s+\d+%)?"
    r"\s+" + _MONEY + r"\s*$"
)


def _money(value):
    if value is None:
        return None
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return None


def parse_tradelines(text):
    """Extracted report text -> list of tradeline dicts in vendor vocabulary."""
    rows = []
    section = None

    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue

        if line in SECTIONS:
            section = SECTIONS[line]
            continue

        # The column header sits inside a section and must not close it.
        if line.startswith("ACCOUNT RESP"):
            continue

        # Any other all-caps heading ends the current section. This is what
        # excludes every (CLOSED) block without enumerating them.
        if line.isupper():
            section = None
            continue

        if section is None:
            continue

        if line.startswith("Totals") or line.startswith("No "):
            continue

        match = _ROW.match(line)
        if not match:
            logger.debug("Unparsed line in %s section", section)
            continue

        groups = match.groupdict()
        rows.append(
            {
                "section": section,
                "lender": groups["lender"].strip(),
                "subtype": (groups["subtype"] or "").strip(),
                "mask": groups["mask"],
                "resp": groups["resp"],
                "opened_year": int(groups["year"]),
                "balance": _money(match.group(6)),
                "limit": _money(match.group(7)),
                "payment": _money(match.group(8)),
            }
        )

    return rows


def _pdf_text(encoded):
    """base64 PDF -> extracted text, or "" on any failure."""
    if not encoded:
        return ""
    try:
        from pypdf import PdfReader

        raw = base64.b64decode(encoded, validate=True)
        reader = PdfReader(io.BytesIO(raw))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception:
        logger.warning("Could not extract text from ViabilityReportPDF", exc_info=True)
        return ""


def tradelines_from_response(data):
    """Vendor response dict -> tradelines. Never raises."""
    return parse_tradelines(_pdf_text((data or {}).get("ViabilityReportPDF")))
```

Note on the numbered `match.group(6/7/8)` calls: `_MONEY` is interpolated three times and each copy contributes one unnamed group, so they cannot be named. Groups 1–5 are `lender`, `subtype`, `mask`, `resp`, `year`.

The bare `Exception` in `_pdf_text` is deliberate and is the one place in this feature where it is correct: `pypdf` raises a wide and version-dependent set of errors on malformed input, and the module contract is that extraction failure never propagates.

- [ ] **Step 4: Run tests to verify they pass**

Same command as Step 2. Expected: OK, 11 tests.

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/prefi/report.py sales_app/tests/test_prefi_report.py
git commit -m "feat(prefi): parse tradelines from ViabilityReportPDF

Per-tradeline data exists ONLY in this PDF -- the Pre-Fi JSON has no
tradeline array and the documented ReportText is not returned for this
account. Vendor vocabulary only; mapping.py owns the translation.

Every failure path is soft: missing key, undecodable base64, or an
unrecognised layout yields zero tradelines rather than failing a pull that
would otherwise have succeeded."
```

---

## Task 4: Taxonomy — tradelines to soft-pull rows

`category` keeps its existing meaning and is chosen to preserve current behavior; `subcategory` carries the finer detail. This is load-bearing: `views.py:5295` branches on `category == 'auto_loan'` for the auto bucket and `5342` sums it separately, with the same shape for `student_loan` at `5283`. Routing autos to `installment` would silently drain the auto bucket.

**Files:**
- Modify: `sales_app/utils/prefi/mapping.py`
- Test: `sales_app/tests/test_prefi_mapping.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_prefi_mapping.py`:

```python
from sales_app.utils.prefi.report import parse_tradelines

VIABILITY = Path(__file__).parent / "fixtures" / "prefi_viability_sample.txt"


class TestTradelineTaxonomy(SimpleTestCase):
    def setUp(self):
        tradelines = parse_tradelines(VIABILITY.read_text(encoding="utf-8"))
        self.rows = tradelines_to_rows(tradelines, user_id=42)
        self.by_lender = {r["account_name"]: r for r in self.rows}

    def test_credit_card_is_revolving(self):
        row = self.by_lender["EXAMPLE CARD SERVICES"]
        self.assertEqual(row["category"], "revolving")
        self.assertEqual(row["subcategory"], "credit_card")

    def test_auto_loan_keeps_its_own_category(self):
        """Not 'installment' -- views.py:5295 buckets auto separately."""
        row = self.by_lender["EXAMPLE AUTO FINANCE"]
        self.assertEqual(row["category"], "auto_loan")
        self.assertEqual(row["subcategory"], "auto")

    def test_student_loan_keeps_its_own_category(self):
        row = self.by_lender["DEPT OF EDUCATION"]
        self.assertEqual(row["category"], "student_loan")
        self.assertEqual(row["subcategory"], "student")

    def test_home_equity_line_of_credit_is_heloc(self):
        row = self.by_lender["EXAMPLE CREDIT UNION"]
        self.assertEqual(row["category"], "heloc")
        self.assertEqual(row["subcategory"], "line_of_credit")

    def test_oldest_real_estate_lien_is_the_first_mortgage(self):
        self.assertEqual(self.by_lender["EXAMPLE MORTGAGE LLC"]["category"], "mortgage")

    def test_later_real_estate_lien_is_a_second_mortgage(self):
        self.assertEqual(
            self.by_lender["SECOND LIEN PARTNERS"]["category"], "second_mortgage"
        )

    def test_exactly_one_first_mortgage(self):
        firsts = [r for r in self.rows if r["category"] == "mortgage"]
        self.assertEqual(len(firsts), 1)

    def test_carries_the_new_columns(self):
        row = self.by_lender["EXAMPLE CARD SERVICES"]
        self.assertEqual(row["credit_limit"], 2000.0)
        self.assertEqual(row["account_responsibility"], "I")
        self.assertEqual(row["account_mask"], "X9968")
        self.assertEqual(row["source"], "prefi")

    def test_every_category_is_valid_for_the_save_form(self):
        """save_soft_pull_entry does `if form.is_valid()` with NO else, so an
        invalid category makes a row vanish with nothing shown to the rep."""
        valid = {
            "mortgage", "second_mortgage", "heloc",
            "revolving", "installment", "auto_loan", "student_loan",
        }
        for row in self.rows:
            self.assertIn(row["category"], valid)


class TestUnknownSubtypesDegrade(SimpleTestCase):
    """A vendor string we have never seen must land coarse, never dropped."""

    def test_unknown_installment_subtype_falls_back_to_installment(self):
        tradelines = [{
            "section": "installment", "lender": "MYSTERY FINANCE",
            "subtype": "Recreational Vehicle", "mask": "X1", "resp": "I",
            "opened_year": 2020, "balance": 5000.0, "limit": None,
            "payment": 100.0,
        }]
        row = tradelines_to_rows(tradelines, user_id=1)[0]
        self.assertEqual(row["category"], "installment")
        self.assertEqual(row["subcategory"], "recreational_vehicle")

    def test_auto_keyword_matches_either_vendor_spelling(self):
        for spelling in ("Automobile", "Auto Loan", "AUTO LEASE"):
            tradelines = [{
                "section": "installment", "lender": "X", "subtype": spelling,
                "mask": None, "resp": "I", "opened_year": 2020,
                "balance": 1.0, "limit": None, "payment": 1.0,
            }]
            row = tradelines_to_rows(tradelines, user_id=1)[0]
            self.assertEqual(row["category"], "auto_loan", spelling)

    def test_student_keyword_matches_either_vendor_spelling(self):
        for spelling in ("Student Loan", "Educational", "EDUCATION LOAN"):
            tradelines = [{
                "section": "installment", "lender": "X", "subtype": spelling,
                "mask": None, "resp": "I", "opened_year": 2020,
                "balance": 1.0, "limit": None, "payment": 1.0,
            }]
            row = tradelines_to_rows(tradelines, user_id=1)[0]
            self.assertEqual(row["category"], "student_loan", spelling)

    def test_miscellaneous_lands_as_installment(self):
        tradelines = [{
            "section": "miscellaneous", "lender": "X", "subtype": "Unknown",
            "mask": None, "resp": "I", "opened_year": 2020,
            "balance": 1.0, "limit": None, "payment": 1.0,
        }]
        row = tradelines_to_rows(tradelines, user_id=1)[0]
        self.assertEqual(row["category"], "installment")
        self.assertEqual(row["subcategory"], "miscellaneous")
```

Update the mapping import to add `tradelines_to_rows`.

- [ ] **Step 2: Run tests to verify they fail**

```bash
DB_NAME_FOR_TEST=dummy DB_USER_FOR_TEST=dummy DB_PASSWORD_FOR_TEST=dummy DB_HOST_FOR_TEST=localhost \
  ./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_mapping -v 2
```

Expected: `ImportError: cannot import name 'tradelines_to_rows'`.

- [ ] **Step 3: Add the taxonomy to `mapping.py`**

Append to `sales_app/utils/prefi/mapping.py`:

```python
# Keyword matching, not exact strings. We have never seen how Pre-Fi spells
# installment subtypes -- the test subject had no installment accounts -- so
# AUTO matches both "Automobile" and "Auto Loan", and STUDENT/EDUCATION
# matches both "Student Loan" and "Educational". Tighten these when a real
# sample with installment rows lands; nothing else needs to change.
_AUTO_HINTS = ("AUTO", "VEHICLE")
_STUDENT_HINTS = ("STUDENT", "EDUCATION")


def _slug(value):
    """Lowercase, non-alphanumeric runs to underscore, capped at the column."""
    slug = re.sub(r"[^a-z0-9]+", "_", (value or "").lower()).strip("_")
    return slug[:30] or None


def _is_home_equity(subtype):
    return any(hint in (subtype or "").upper() for hint in _HELOC_HINTS)


def _classify(section, subtype):
    """(category, subcategory) for everything except real estate.

    category must stay inside SoftPullEntry.Category: save_soft_pull_entry
    drops invalid rows silently.
    """
    upper = (subtype or "").upper()

    if section == "revolving":
        return "revolving", _slug(subtype)

    if section == "line_of_credit":
        if _is_home_equity(subtype):
            return "heloc", "line_of_credit"
        return "revolving", "line_of_credit"

    if section == "installment":
        if any(hint in upper for hint in _AUTO_HINTS):
            return "auto_loan", "auto"
        if any(hint in upper for hint in _STUDENT_HINTS):
            return "student_loan", "student"
        return "installment", _slug(subtype)

    if section == "miscellaneous":
        return "installment", "miscellaneous"

    return "installment", _slug(subtype)


def _classify_real_estate(tradelines):
    """Oldest lien is the first mortgage, the rest are seconds.

    The credit report carries no lien position, but AGE (year opened) orders
    them. Home-equity products are heloc regardless of position. Note the
    report lists real-estate accounts flat, NOT grouped by property, so this
    orders across all of them.
    """
    ordered = sorted(tradelines, key=lambda t: t.get("opened_year") or 9999)
    out = []
    first_taken = False
    for tradeline in ordered:
        subtype = tradeline.get("subtype")
        if _is_home_equity(subtype):
            out.append((tradeline, "heloc", "home_equity"))
        elif not first_taken:
            out.append((tradeline, "mortgage", _slug(subtype)))
            first_taken = True
        else:
            out.append((tradeline, "second_mortgage", _slug(subtype)))
    return out


def _tradeline_token(user_id, tradeline):
    """Stable across re-pulls. Includes the mask so two cards from the same
    issuer cannot collide into one token."""
    identity = "|".join(
        [
            str(user_id),
            (tradeline.get("lender") or "").strip().upper(),
            (tradeline.get("subtype") or "").strip().upper(),
            str(tradeline.get("mask") or ""),
            str(tradeline.get("opened_year") or ""),
        ]
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:_TOKEN_HASH_LEN]
    return f"{_TOKEN_PREFIX}{digest}"


def _row_from_tradeline(tradeline, category, subcategory, user_id):
    balance = tradeline.get("balance") or 0
    return {
        "account_name": tradeline.get("lender") or "Unknown Lender",
        "balance_amount": balance,
        "payment_amount": tradeline.get("payment") or 0,
        "category": category,
        "subcategory": subcategory,
        "credit_limit": tradeline.get("limit"),
        "account_responsibility": tradeline.get("resp"),
        "account_mask": tradeline.get("mask"),
        "source": "prefi",
        "flag_for_including": balance > 0,
        "client_token": _tradeline_token(user_id, tradeline),
    }


def tradelines_to_rows(tradelines, user_id):
    """Vendor tradelines -> soft-pull rows."""
    rows = []
    real_estate = [t for t in tradelines if t.get("section") == "real_estate"]
    others = [t for t in tradelines if t.get("section") != "real_estate"]

    for tradeline, category, subcategory in _classify_real_estate(real_estate):
        rows.append(_row_from_tradeline(tradeline, category, subcategory, user_id))

    for tradeline in others:
        category, subcategory = _classify(tradeline.get("section"), tradeline.get("subtype"))
        rows.append(_row_from_tradeline(tradeline, category, subcategory, user_id))

    return rows
```

- [ ] **Step 4: Run tests to verify they pass**

Same command as Step 2. Expected: OK, 31 tests.

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/prefi/mapping.py sales_app/tests/test_prefi_mapping.py
git commit -m "feat(prefi): map tradelines to category + subcategory

category keeps its existing meaning and is chosen to PRESERVE behaviour --
auto stays auto_loan rather than becoming installment, because views.py:5295
buckets it separately and 5342 sums it separately. subcategory carries the
finer detail category cannot express.

Subtype classification is keyword-based, not exact-string: we have never
seen how Pre-Fi spells installment subtypes, so AUTO matches both
'Automobile' and 'Auto Loan'. Unknown strings degrade to a valid coarse
category rather than a novel one -- save_soft_pull_entry drops rows with an
invalid category silently.

Second-mortgage detection falls out of AGE ordering: oldest lien is the
first, the rest are seconds."
```

---

## Task 5: Mortgage precedence

The same mortgage can appear both in `Properties[].OpenLoans[]` (county recording data, estimates) and in the credit report's REAL ESTATE section (reported figures). Emitting both double-counts.

**Refinement of the spec:** the spec says the credit report wins outright. Implement it as *the credit report wins **when it has real-estate rows***. A borrower can have a mortgage that the PDF failed to parse, and dropping OpenLoans unconditionally would lose it. Non-real-estate tradelines are always added regardless.

**Files:**
- Modify: `sales_app/utils/prefi/mapping.py:76-90` (`to_soft_pull_rows`)
- Test: `sales_app/tests/test_prefi_mapping.py`

- [ ] **Step 1: Write the failing tests**

```python
class TestMortgagePrecedence(SimpleTestCase):
    def setUp(self):
        self.data = json.loads(FIXTURE.read_text())
        self.viability = VIABILITY.read_text(encoding="utf-8")

    def test_openloans_used_when_no_pdf(self):
        rows = to_soft_pull_rows(self.data, user_id=42)
        self.assertEqual([r["category"] for r in rows], ["mortgage"])
        self.assertEqual(rows[0]["source"], "prefi_property")

    def test_credit_report_replaces_openloans_mortgages(self):
        """Reported balances beat county-recording estimates."""
        rows = to_soft_pull_rows(self.data, user_id=42, report_text=self.viability)
        lenders = [r["account_name"] for r in rows]
        self.assertNotIn("Lender Name LLC", lenders)
        self.assertIn("EXAMPLE MORTGAGE LLC", lenders)

    def test_no_double_counted_mortgage(self):
        rows = to_soft_pull_rows(self.data, user_id=42, report_text=self.viability)
        self.assertEqual(len([r for r in rows if r["category"] == "mortgage"]), 1)

    def test_openloans_survive_when_report_has_no_real_estate(self):
        """A mortgage the PDF missed must not disappear."""
        text = "REVOLVING ACCOUNTS (OPEN)\nA BANK (Credit Card - X1) I 2020 $5 $10 50% $1\n"
        rows = to_soft_pull_rows(self.data, user_id=42, report_text=text)
        self.assertIn("Lender Name LLC", [r["account_name"] for r in rows])
        self.assertIn("A BANK", [r["account_name"] for r in rows])

    def test_non_real_estate_tradelines_always_added(self):
        rows = to_soft_pull_rows(self.data, user_id=42, report_text=self.viability)
        self.assertIn("EXAMPLE AUTO FINANCE", [r["account_name"] for r in rows])
```

- [ ] **Step 2: Run tests to verify they fail**

Same command. Expected: `TypeError: to_soft_pull_rows() got an unexpected keyword argument 'report_text'`.

- [ ] **Step 3: Rewrite `to_soft_pull_rows`**

Replace the existing function (lines 76-90) with:

```python
def to_soft_pull_rows(data, user_id, report_text=None):
    """Vendor response -> soft-pull rows.

    Mortgage precedence: when the credit report yields real-estate
    tradelines they REPLACE Properties[].OpenLoans[], because the credit
    report carries reported balances and payments while OpenLoans is county
    recording data where both are vendor estimates. OpenLoans survives when
    the report has no real-estate rows -- a mortgage the PDF missed must not
    disappear.
    """
    tradelines = parse_tradelines(report_text) if report_text else []
    rows = tradelines_to_rows(tradelines, user_id)
    has_reported_mortgage = any(t.get("section") == "real_estate" for t in tradelines)

    if not has_reported_mortgage:
        for loan in _open_loans(data):
            balance = loan.get("EstimatedBalance") or 0
            rows.append(
                {
                    "account_name": loan.get("LenderName") or "Unknown Lender",
                    "balance_amount": balance,
                    "payment_amount": loan.get("EstimatedPayment") or 0,
                    "category": _category(loan),
                    "subcategory": None,
                    "credit_limit": None,
                    "account_responsibility": None,
                    "account_mask": None,
                    "source": "prefi_property",
                    "flag_for_including": balance > 0,
                    "client_token": _client_token(user_id, loan),
                }
            )

    return rows
```

Add the import at the top of `mapping.py`:

```python
from .report import parse_tradelines
```

Update the module docstring's SCOPE paragraph, which currently says only OpenLoans become rows — that is no longer true.

- [ ] **Step 4: Run tests to verify they pass**

Same command. Expected: OK, 36 tests. The two pre-existing tests that assert on OpenLoans rows still pass because the no-PDF path is unchanged apart from the new always-present keys.

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/prefi/mapping.py sales_app/tests/test_prefi_mapping.py
git commit -m "feat(prefi): credit report takes precedence over OpenLoans

The same mortgage appears in both Properties[].OpenLoans[] (county
recording data, estimated balance and payment) and the credit report's REAL
ESTATE section (reported figures). Emitting both double-counts it.

Reported wins WHEN PRESENT -- narrower than the spec's 'credit report wins'
so that a mortgage the PDF failed to parse does not silently disappear."
```

---

## Task 6: Model fields and migration 0015

**Files:**
- Modify: `sales_app/models.py:556-613` (`SoftPullEntry`), `:683` (`PreFiPrequalification`)
- Create: `sales_app/migrations/0015_softpull_subcategory.py`

Needs real `DB_*_FOR_TEST` values from here on.

- [ ] **Step 1: Add the fields to `SoftPullEntry`**

Insert after `lender` (`models.py:585`):

```python
    subcategory = models.CharField(
        max_length=30, null=True, blank=True,
        help_text="Finer Pre-Fi detail category cannot express, e.g. credit_card.",
    )
    credit_limit = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True,
        help_text="Revolving limit; enables utilization.",
    )
    account_responsibility = models.CharField(
        max_length=1, null=True, blank=True,
        help_text="I individual / J joint / A authorized user.",
    )
    account_mask = models.CharField(
        max_length=20, null=True, blank=True,
        help_text="Masked account number, e.g. X9968. Distinguishes two accounts from one lender.",
    )
    source = models.CharField(
        max_length=20, null=True, blank=True,
        help_text="manual, prefi, or prefi_property.",
    )
    client_token = models.CharField(
        max_length=64, null=True, blank=True, db_index=False,
        help_text="Stable per-account identity across re-pulls; makes re-pulls idempotent.",
    )
```

Add to `PreFiPrequalification` after `fico_score` (`models.py:683`):

```python
    fico_range = models.CharField(
        max_length=20, null=True, blank=True,
        help_text='Vendor Score string verbatim, e.g. "680-700".',
    )
```

- [ ] **Step 2: Write the migration by hand**

Do **not** run `makemigrations` and commit its output — it will propose a `CreateModel SoftPullEntry` whose database half would collide with the live table created by `0003`'s raw SQL.

Create `sales_app/migrations/0015_softpull_subcategory.py`:

```python
# Tradeline type + subcategory. See
# docs/superpowers/specs/2026-07-23-prefi-tradeline-taxonomy-design.md
#
# soft_pull_entries is created by raw SQL in 0003 and has NEVER been in
# Django's migration state, which is why 0014 had to hand-delete a spurious
# CreateModel for it. SeparateDatabaseAndState registers the table in state
# without touching the database, so the AddFields below can run normally.
#
# The state CreateModel mirrors models.py, INCLUDING the five indexes and the
# check constraint that 0003's raw SQL never actually created. With
# database_operations=[] they stay state-only, so Django will believe they
# exist and never create them. That drift predates this migration; it is
# documented in the spec's Out of Scope rather than silently widened here.
#
# NO CHECK constraint on subcategory, deliberately -- unlike category (0013),
# its value space is vendor-defined and open. Enumerating it would make an
# unseen vendor string fail validation, and save_soft_pull_entry drops
# invalid rows silently.

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0014_prefi_prequalification"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name="SoftPullEntry",
                    fields=[
                        ("id", models.BigAutoField(primary_key=True, serialize=False)),
                        ("user_id", models.IntegerField(help_text="FK to users.user_id")),
                        ("user_fin_id", models.IntegerField(blank=True, null=True, help_text="FK to financial_status.financial_status_id")),
                        ("category", models.CharField(max_length=20, choices=[
                            ("mortgage", "Mortgage"),
                            ("second_mortgage", "Second Mortgage"),
                            ("heloc", "HELOC"),
                            ("revolving", "Revolving"),
                            ("installment", "Installment"),
                            ("auto_loan", "Auto Loan"),
                            ("student_loan", "Student Loan"),
                        ])),
                        ("balance_amount", models.DecimalField(blank=True, decimal_places=2, max_digits=15, null=True, help_text="Current balance for this entry (nullable if only payment is known).")),
                        ("payment_amount", models.DecimalField(blank=True, decimal_places=2, max_digits=15, null=True, help_text="Monthly payment amount.")),
                        ("lender", models.CharField(blank=True, max_length=100, null=True)),
                        ("flag_for_including", models.BooleanField(default=True)),
                        ("save_batch_id", models.CharField(blank=True, max_length=50, null=True)),
                        ("created_at", models.DateTimeField(auto_now_add=True)),
                        ("updated_at", models.DateTimeField(auto_now=True)),
                    ],
                    options={
                        "db_table": "soft_pull_entries",
                        "ordering": ["-created_at"],
                        "managed": True,
                    },
                ),
                migrations.AddIndex(model_name="softpullentry", index=models.Index(fields=["user_id"], name="idx_softpull_user")),
                migrations.AddIndex(model_name="softpullentry", index=models.Index(fields=["user_id", "save_batch_id"], name="idx_softpull_user_batch")),
                migrations.AddIndex(model_name="softpullentry", index=models.Index(fields=["save_batch_id"], name="idx_softpull_batch")),
                migrations.AddIndex(model_name="softpullentry", index=models.Index(fields=["category"], name="idx_softpull_category")),
                migrations.AddIndex(model_name="softpullentry", index=models.Index(fields=["created_at"], name="idx_softpull_created")),
                migrations.AddConstraint(
                    model_name="softpullentry",
                    constraint=models.CheckConstraint(
                        check=(
                            (models.Q(balance_amount__gte=0) | models.Q(balance_amount__isnull=True))
                            & (models.Q(payment_amount__gte=0) | models.Q(payment_amount__isnull=True))
                        ),
                        name="softpull_nonnegative_amounts",
                    ),
                ),
            ],
            database_operations=[],
        ),
        migrations.AddField(
            model_name="softpullentry", name="subcategory",
            field=models.CharField(blank=True, max_length=30, null=True, help_text="Finer Pre-Fi detail category cannot express, e.g. credit_card."),
        ),
        migrations.AddField(
            model_name="softpullentry", name="credit_limit",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=15, null=True, help_text="Revolving limit; enables utilization."),
        ),
        migrations.AddField(
            model_name="softpullentry", name="account_responsibility",
            field=models.CharField(blank=True, max_length=1, null=True, help_text="I individual / J joint / A authorized user."),
        ),
        migrations.AddField(
            model_name="softpullentry", name="account_mask",
            field=models.CharField(blank=True, max_length=20, null=True, help_text="Masked account number, e.g. X9968. Distinguishes two accounts from one lender."),
        ),
        migrations.AddField(
            model_name="softpullentry", name="source",
            field=models.CharField(blank=True, max_length=20, null=True, help_text="manual, prefi, or prefi_property."),
        ),
        migrations.AddField(
            model_name="softpullentry", name="client_token",
            field=models.CharField(blank=True, max_length=64, null=True, help_text="Stable per-account identity across re-pulls; makes re-pulls idempotent."),
        ),
        migrations.AddField(
            model_name="prefiprequalification", name="fico_range",
            field=models.CharField(blank=True, max_length=20, null=True, help_text='Vendor Score string verbatim, e.g. "680-700".'),
        ),
    ]
```

- [ ] **Step 3: Verify no drift remains**

```bash
./.venv/Scripts/python.exe manage.py makemigrations sales_app --check --dry-run
```

Expected: the only proposed operations relate to `FhaCalculation` / `baserate.client_type`, which are pre-existing drift documented in `0014`'s commit message. **Nothing about `SoftPullEntry` or `PreFiPrequalification` may appear.** If it does, the state `CreateModel` does not match `models.py` — fix it before proceeding.

- [ ] **Step 4: Apply it for real against a local Postgres**

```bash
./.venv/Scripts/python.exe manage.py migrate sales_app 0015
```

Then confirm the columns exist rather than trusting the runner:

```bash
./.venv/Scripts/python.exe manage.py dbshell -c "\d soft_pull_entries"
```

Expected: `subcategory`, `credit_limit`, `account_responsibility`, `account_mask`, `source`, `client_token` all present and nullable.

- [ ] **Step 5: Commit**

```bash
git add sales_app/models.py sales_app/migrations/0015_softpull_subcategory.py
git commit -m "feat(prefi): add subcategory + tradeline metadata columns

Additive expand/contract: category is untouched, so all ~30 read sites in
views.py and the 0013 CHECK constraint keep working.

soft_pull_entries has never been in Django's migration state (0003 creates
it with raw SQL), so SeparateDatabaseAndState registers it in state with
database_operations=[] before the AddFields can run. Do not regenerate this
with makemigrations.

No CHECK on subcategory, deliberately: unlike category its value space is
vendor-defined and open, and an unseen string that failed validation would
be dropped silently by save_soft_pull_entry."
```

---

## Task 7: Persist the new fields and make re-pulls idempotent

`mapping.py` has emitted `client_token` since day one but it was inert — no column, and `save_soft_pull_entry` always creates via `form.save()`, so a second Pre-Fi pull duplicates every row.

**Files:**
- Modify: `sales_app/views.py:5561-5581`
- Test: `sales_app/tests/test_prefi_endpoint.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_prefi_endpoint.py`, following the DB setup already used in that file:

```python
class TestSoftPullSaveIdempotency(TestCase):
    def test_new_entry_persists_tradeline_metadata(self):
        SoftPullEntry.objects.filter(user_id=self.user_id).delete()
        self._post_entries([{
            "category": "revolving", "subcategory": "credit_card",
            "account_name": "EXAMPLE CARD", "balance_amount": 100,
            "payment_amount": 10, "credit_limit": 500,
            "account_responsibility": "I", "account_mask": "X9968",
            "source": "prefi", "client_token": "prefi_abc123",
            "flag_for_including": True,
        }])
        entry = SoftPullEntry.objects.get(user_id=self.user_id)
        self.assertEqual(entry.subcategory, "credit_card")
        self.assertEqual(entry.account_mask, "X9968")
        self.assertEqual(entry.source, "prefi")
        self.assertEqual(entry.client_token, "prefi_abc123")

    def test_repulling_the_same_token_updates_instead_of_duplicating(self):
        SoftPullEntry.objects.filter(user_id=self.user_id).delete()
        row = {
            "category": "revolving", "subcategory": "credit_card",
            "account_name": "EXAMPLE CARD", "balance_amount": 100,
            "payment_amount": 10, "client_token": "prefi_abc123",
            "flag_for_including": True,
        }
        self._post_entries([row])
        self._post_entries([{**row, "balance_amount": 250}])

        entries = SoftPullEntry.objects.filter(user_id=self.user_id)
        self.assertEqual(entries.count(), 1)
        self.assertEqual(entries.first().balance_amount, 250)

    def test_rows_without_a_token_still_create(self):
        """Manual rep entry has no token and must keep working."""
        SoftPullEntry.objects.filter(user_id=self.user_id).delete()
        manual = {"category": "revolving", "account_name": "TYPED BY REP",
                  "balance_amount": 50, "payment_amount": 5}
        self._post_entries([manual])
        self._post_entries([manual])
        self.assertEqual(SoftPullEntry.objects.filter(user_id=self.user_id).count(), 2)
```

Add a `_post_entries` helper to the test class that POSTs to `save_soft_pull_entry` with `new_entries` set to the given list, matching how the existing tests in this file build their requests.

- [ ] **Step 2: Run tests to verify they fail**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_endpoint -v 2
```

Expected: FAIL — the metadata is not persisted and the second post creates a duplicate.

- [ ] **Step 3: Update the create branch**

Replace `views.py:5561-5581` with:

```python
                            # Create new entries
                            for entry_data in new_entries:
                                form = SoftPullEntryForm({
                                    'category': entry_data.get('category'),
                                    'balance_amount': entry_data.get('balance_amount', 0),
                                    'payment_amount': entry_data.get('payment_amount', 0),
                                    'lender': entry_data.get('account_name', '')
                                })

                                if form.is_valid():
                                    category = entry_data.get('category')
                                    token = entry_data.get('client_token')

                                    # A token identifies the same account across
                                    # re-pulls, so a second Pre-Fi pull refreshes
                                    # the row instead of duplicating it. Manual
                                    # rows have no token and always create.
                                    existing = None
                                    if token:
                                        existing = SoftPullEntry.objects.filter(
                                            user_id=user_id, client_token=token
                                        ).first()

                                    entry = existing or form.save(commit=False)
                                    if existing:
                                        entry.category = category
                                        entry.balance_amount = entry_data.get('balance_amount', 0)
                                        entry.payment_amount = entry_data.get('payment_amount', 0)
                                        entry.lender = entry_data.get('account_name', '')

                                    entry.user_id = user_id
                                    entry.user_fin_id = user_fin_id
                                    entry.flag_for_including = entry_data.get(
                                        'flag_for_including',
                                        category != SoftPullEntry.Category.STUDENT_LOAN,
                                    )
                                    entry.subcategory = entry_data.get('subcategory')
                                    entry.credit_limit = entry_data.get('credit_limit')
                                    entry.account_responsibility = entry_data.get('account_responsibility')
                                    entry.account_mask = entry_data.get('account_mask')
                                    entry.source = entry_data.get('source') or 'manual'
                                    entry.client_token = token
                                    entry.save_batch_id = None
                                    entry.save()
                                    if not existing:
                                        saved_new_entries += 1
```

- [ ] **Step 4: Run tests to verify they pass**

Same command. Expected: OK — the 8 existing endpoint tests plus the 3 new ones.

- [ ] **Step 5: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_prefi_endpoint.py
git commit -m "feat(prefi): persist tradeline metadata, make re-pulls idempotent

client_token has been emitted since the first mapping commit but was inert:
no column, and the save path always created via form.save(), so a second
Pre-Fi pull duplicated every row. It now keys an update. Manual rows carry
no token and keep creating, so rep-typed entries are unaffected."
```

---

## Task 8: Wire the endpoint

**Files:**
- Modify: `sales_app/views.py:5659-5789` (`prefi_prequalify`)
- Test: `sales_app/tests/test_prefi_endpoint.py`

- [ ] **Step 1: Write the failing tests**

```python
class TestPrefiEndpointTradelines(TestCase):
    def test_tradelines_reach_the_response(self):
        viability = (Path(__file__).parent / "fixtures" / "prefi_viability_sample.txt").read_text(encoding="utf-8")
        with patch("sales_app.utils.prefi.client.prequalify") as mock:
            mock.return_value = {"Status": "Success", "Offers": [{"Score": "680-700"}]}
            with patch("sales_app.utils.prefi.report._pdf_text", return_value=viability):
                resp = self.client.post(
                    f"/user/{self.user_id}/soft_pull/prefi/",
                    data=json.dumps({"consent": True}),
                    content_type="application/json",
                )
        rows = resp.json()["rows"]
        self.assertIn("auto_loan", [r["category"] for r in rows])
        self.assertIn("credit_card", [r["subcategory"] for r in rows])

    def test_fico_range_is_recorded_verbatim(self):
        with patch("sales_app.utils.prefi.client.prequalify") as mock:
            mock.return_value = {"Status": "Success", "Offers": [{"Score": "680-700"}]}
            self.client.post(
                f"/user/{self.user_id}/soft_pull/prefi/",
                data=json.dumps({"consent": True}),
                content_type="application/json",
            )
        record = PreFiPrequalification.objects.filter(user_id=self.user_id).latest("id")
        self.assertEqual(record.fico_range, "680-700")
        self.assertEqual(record.fico_score, 680)

    def test_unparseable_pdf_does_not_fail_the_pull(self):
        """Extraction failure is soft."""
        with patch("sales_app.utils.prefi.client.prequalify") as mock:
            mock.return_value = {"Status": "Success", "ViabilityReportPDF": "!!!"}
            resp = self.client.post(
                f"/user/{self.user_id}/soft_pull/prefi/",
                data=json.dumps({"consent": True}),
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 200)
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_endpoint -v 2
```

Expected: FAIL — `subcategory` absent from the rows, `fico_range` not set.

- [ ] **Step 3: Update `prefi_prequalify`**

Change the import block inside the view to add:

```python
    from sales_app.utils.prefi.mapping import extract_fico, extract_score_range, to_soft_pull_rows
    from sales_app.utils.prefi.report import _pdf_text
```

In `_record`, add `fico_range` beside `fico_score`:

```python
            fico_score=extract_fico(data or {}),
            fico_range=extract_score_range(data or {}),
```

Where the view currently calls `to_soft_pull_rows(data, user_id)` on success, pass the extracted report text:

```python
    rows = to_soft_pull_rows(
        data, user_id, report_text=_pdf_text(data.get("ViabilityReportPDF"))
    )
```

- [ ] **Step 4: Run the whole prefi suite**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_client \
  sales_app.tests.test_prefi_mapping sales_app.tests.test_prefi_report \
  sales_app.tests.test_prefi_endpoint -v 2
```

Expected: OK. No regressions in the original 24.

- [ ] **Step 5: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_prefi_endpoint.py
git commit -m "feat(prefi): return tradeline rows from the prequalify endpoint

Rows now carry category + subcategory from the credit report inside
ViabilityReportPDF, and the consent record keeps the vendor Score string
verbatim alongside the parsed low end. An unparseable PDF still returns 200
with the property-derived rows."
```

---

## Self-Review Notes

**Spec coverage.** Section 1 (model/migration) → Task 6. Section 2 (taxonomy) → Tasks 4 and 5. Section 3 (extraction, precedence, FICO) → Tasks 1, 3, 5, 8. `client_token` → Tasks 4 and 7. Error handling → Task 3 soft-failure tests and Task 8's unparseable-PDF test. Testing → every task is TDD.

**Two deliberate deviations from the spec**, both flagged in place:

1. **No CHECK constraint on `subcategory`** (Task 6). The spec says mirror `0013`'s idiom. `category` can be enumerated; `subcategory` cannot, because its value space is vendor-defined and open, and a value that failed validation would be dropped silently by `save_soft_pull_entry`.
2. **Mortgage precedence is conditional** (Task 5). The spec says the credit report wins; the implementation says it wins *when it has real-estate rows*, so a mortgage the PDF failed to parse is not lost.

**Known-provisional.** The installment subtype spellings in the Task 2 fixture are invented. Task 4's keyword matching is designed so that both plausible vendor spellings classify correctly, which reduces this from a correctness risk to a fixture-fidelity one. Replace the fixture rows with real layout when a dashboard PDF for a borrower with auto and student debt arrives, then re-run Task 4's tests — they should pass unchanged.

**Not in this plan.** The soft-pull UI has no Pre-Fi wiring at all; `subcategory` will be stored and returned but not yet displayed. That is the next feature.
