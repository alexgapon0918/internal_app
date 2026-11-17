# Pre-Fi Adverse Credit Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show a rep the vendor-stated adverse credit on a household page — late payments per open account, collections and charge-offs, and the vendor's own credit factors — without printing a single inferred number.

**Architecture:** A new pure-text parser module (`utils/prefi/adverse.py`) reads four sections of the same `ViabilityReportPDF` text `report.py` already receives. Results are persisted at **pull** time (not Save) into two new tables, then projected onto the household view at render. Late-pay rows attach to an open tradeline only when the report says the account is Open and exactly one lender matches.

**Tech Stack:** Python 3 / Django, PostgreSQL, `pypdf` (already a dependency), Django `SimpleTestCase` for parser tests and `TestCase` for model/view tests.

**Spec:** `docs/superpowers/specs/2026-08-06-prefi-adverse-credit-design.md`

---

## The hard constraint

**No displayed number may be inferred.** Every figure on screen must be one the
report states. Specifically forbidden, and each has a test:

- a month-by-month grid, or any "on time" count
- a "months reported" or account-age figure
- a late-payment count printed as exact when the report ended the list with `,...`
- a latest-month or trajectory for the undated `Lates +2yr:` shape
- attaching a `Closed` account's delinquency to an open tradeline

## Running tests

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.<module> --noinput -v 2
```

`DB_*_FOR_TEST` keys already live in `.env` (gitignored) and point at
`isa_test_db` on port **5433**. Never run `manage.py test sales_app` (the whole
suite) — `test_database` hangs forever on a pre-existing unguarded loop. Never
pass `--settings=sales_app.local_settings` to a test run: that module reads
`DB_NAME` from `.env`, which is **production RDS**.

Any `TestCase` that calls `self.client.get()` must be decorated
`@override_settings(SECURE_SSL_REDIRECT=False)`, or SecurityMiddleware 301s the
request before the view runs.

## File structure

| File | Responsibility |
|---|---|
| `sales_app/utils/prefi/adverse.py` | **Create.** Parse the four adverse sections out of report text. Pure text-in/dict-out, no Django, no DB. |
| `sales_app/tests/fixtures/prefi_adverse_sample.txt` | **Create.** Synthetic report text exercising every row shape. No real consumer data. |
| `sales_app/tests/test_prefi_adverse.py` | **Create.** Parser + attach-rule tests (`SimpleTestCase`). |
| `sales_app/models.py` | **Modify.** Add `SoftPullAdverseItem`, `SoftPullCreditSummary`. |
| `sales_app/migrations/0018_adverse_credit.py` | **Create** (generated, not hand-written). |
| `sales_app/views.py` | **Modify.** Persist at pull (~line 6352); annotate `household_view` (~line 6800). |
| `sales_app/utils/household.py` | **Modify.** Carry `client_token` through `entry_as_dict` / `_row_from` / `_joint_row`. |
| `templates/household.html` | **Modify.** Member-card counts, row panel, collections block. |
| `sales_app/tests/test_household_adverse.py` | **Create.** View, persistence and empty-state-copy tests (`TestCase`). |
| `.github/workflows/ci-cd.yml` | **Modify.** Widen the test run beyond `test_services`. |

---

## Task 1: Synthetic fixture and the block reader

**Files:**
- Create: `sales_app/tests/fixtures/prefi_adverse_sample.txt`
- Create: `sales_app/utils/prefi/adverse.py`
- Create: `sales_app/tests/test_prefi_adverse.py`

The fixture is **synthetic**. Every lender name is invented. No value from a real
consumer's report may enter this file, now or later.

- [ ] **Step 1: Create the fixture**

Create `sales_app/tests/fixtures/prefi_adverse_sample.txt` with exactly this
content. The bullet before each credit factor is `·` (U+00B7 MIDDLE DOT) — the
glyph the real report uses.

```
ALERTS SUMMARY
Public Records 1
Collections (Open/Closed) 2 / 3
Inquiries (Last 6 Mos) 4
Late Pay (Last 2/2+ Years) 7 / 3
CATEGORIES (# / BALANCE)
Revolving Accounts (Open) 6 / $5,000
CREDIT FACTORS
·  3 Rev Lates in 12-24 mo
·  $4321 Unpaid Collection(s)
·  Total Rev Usage > 75%
CREDIT ALERTS
INQUIRIES
·  SAMPLE INQUIRY CO - 01/02/26
LATE PAYS
LATE PAYS ACCOUNT STATUS
Lates +2yr: 2/30, 1/60 SAMPLE AGGREGATE CU Open
120 - 05/25, 120 - 04/25,... SAMPLE TRUNCATED BA Open
60 - 07/25, 30 - 10/24 SAMPLE LONG NAME BA... Open
90 - 02/26 SAMPLE UNKNOWN SEV Open
30 - 01/26 SAMPLE DUPE BANK Open
30 - 03/26 SAMPLE CLOSED TRAP Closed - 6/2/25
COLLECTIONS / CHARGE OFFS REMARKS AGE STATUS BALANCE
Sample Collector One Collection account. 2025 OPEN $1,234
Sample Charge Off Co Charged off account. 2022 CLOSED $0
Sample Odd Remark Co Settled for less than full. 2021 CLOSED $0
REVOLVING ACCOUNTS (OPEN)
ACCOUNT RESP AGE BALANCE LIMIT % PAYMENT
SAMPLE AGGREGATE CU (Credit Card - X1111) I 2020 $1,000 $2,000 50% $25
SAMPLE TRUNCATED BA (Credit Card - X2222) I 2021 $2,000 $3,000 66% $50
SAMPLE LONG NAME BANK (Credit Card - X3333) I 2022 $500 $1,000 50% $15
SAMPLE UNKNOWN SEV (Credit Card - X4444) I 2023 $250 $1,000 25% $10
SAMPLE CLOSED TRAP (Credit Card - X5555) I 2019 $100 $500 20% $10
SAMPLE DUPE BANK (Credit Card - X6666) I 2018 $75 $500 15% $10
SAMPLE DUPE BANK (Credit Card - X7777) I 2017 $60 $500 12% $10
```

What each row is for:

| fixture row | exercises |
|---|---|
| `Lates +2yr: 2/30, 1/60` | undated aggregate shape; no latest month, no trajectory |
| `120 - 05/25, 120 - 04/25,...` | the literal `,...` truncation flag |
| `SAMPLE LONG NAME BA...` | truncated account name → prefix match |
| `90 - 02/26` | a severity not seen on either specimen; must not be dropped |
| `SAMPLE DUPE BANK` | two open tradelines at one lender → ambiguous, no attach |
| `SAMPLE CLOSED TRAP` | `Closed` row whose lender **does** match an open tradeline → no attach |
| `Settled for less than full.` | remark outside the known vocabulary |

- [ ] **Step 2: Write the failing test for the block reader**

Create `sales_app/tests/test_prefi_adverse.py`:

```python
"""Tests for parsing adverse credit out of Pre-Fi's ViabilityReportPDF.

SimpleTestCase: pure text-in/dict-out, no models, no database -- same reason
test_prefi_report.py uses it.

FIXTURE IS SYNTHETIC. Every lender name here is invented. No value from a real
consumer's credit report may be added to this file or its fixture.
"""

from pathlib import Path

from django.test import SimpleTestCase

from sales_app.utils.prefi.adverse import _block

FIXTURE = Path(__file__).parent / "fixtures" / "prefi_adverse_sample.txt"


class TestBlockReader(SimpleTestCase):
    def setUp(self):
        self.text = FIXTURE.read_text(encoding="utf-8")

    def test_reads_late_pay_block_and_stops_at_the_next_heading(self):
        lines = _block(self.text, "LATE PAYS ACCOUNT STATUS")
        self.assertEqual(len(lines), 6)
        self.assertTrue(lines[0].startswith("Lates +2yr:"))
        self.assertTrue(lines[-1].startswith("30 - 03/26"))

    def test_block_does_not_run_into_the_collections_section(self):
        """The first probe over-ran by 13 lines into $#,### content."""
        lines = _block(self.text, "LATE PAYS ACCOUNT STATUS")
        self.assertFalse(any("$" in line for line in lines))

    def test_reads_collections_block(self):
        lines = _block(self.text, "COLLECTIONS / CHARGE OFFS")
        self.assertEqual(len(lines), 3)

    def test_reads_credit_factors_block(self):
        self.assertEqual(len(_block(self.text, "CREDIT FACTORS")), 3)

    def test_reads_alerts_summary_block(self):
        self.assertEqual(len(_block(self.text, "ALERTS SUMMARY")), 4)

    def test_a_missing_block_is_empty_not_an_error(self):
        self.assertEqual(_block("nothing here", "LATE PAYS ACCOUNT STATUS"), [])
```

- [ ] **Step 3: Run it and confirm it fails**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_adverse --noinput -v 2
```

Expected: `ModuleNotFoundError: No module named 'sales_app.utils.prefi.adverse'`

- [ ] **Step 4: Create the module with the block reader**

Create `sales_app/utils/prefi/adverse.py`:

```python
"""Parse adverse credit out of Pre-Fi's ViabilityReportPDF.

Vendor vocabulary ONLY. Four sections, all optional -- the report omits any
section it has nothing to print in, so a clean file simply has none of them.
ABSENCE MEANS ZERO ITEMS, NEVER A PARSE FAILURE. Two clean files once led us to
conclude this data did not exist at all; a FICO 500 file proved otherwise.

Every failure here is SOFT, exactly as in report.py: a missing section, an
unrecognised line or an undecodable blob yields fewer items, never an exception.
Nothing in this module may fail a pull that would otherwise have succeeded.

WHAT THIS MODULE MUST NEVER PRODUCE: an inferred number. The report states only
the months that went BAD, so there is no honest way to derive months-reported,
an on-time count, or a month-by-month status grid. See the design doc.
"""

import logging
import re

logger = logging.getLogger(__name__)


def _is_terminator(line):
    """True for a section heading that ends the block being read.

    One rule covers all four blocks: every heading is all-caps with two or more
    words, and every DATA row in every block contains at least one lowercase
    letter ('Lates', 'Open', 'Closed', 'Collection account.', 'Rev Lates in').
    Verified against two real reports -- it bounds all four blocks exactly.
    """
    return (
        bool(line)
        and not any(char.islower() for char in line)
        and len(line.split()) >= 2
    )


def _block(text, heading):
    """The data lines following `heading`, up to the next section heading.

    `heading` matches by prefix, because the collections heading carries its
    column names on the same line ("COLLECTIONS / CHARGE OFFS REMARKS AGE
    STATUS BALANCE").
    """
    lines, started = [], False
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not started:
            if line.startswith(heading):
                started = True
            continue
        if _is_terminator(line):
            break
        if line:
            lines.append(line)
    return lines
```

- [ ] **Step 5: Run the tests and confirm they pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_adverse --noinput -v 2
```

Expected: `OK` (6 tests)

- [ ] **Step 6: Commit**

```bash
git add sales_app/utils/prefi/adverse.py sales_app/tests/test_prefi_adverse.py sales_app/tests/fixtures/prefi_adverse_sample.txt
git commit -m "feat(prefi): block reader for the report's adverse sections"
```

---

## Task 2: Parse late-pay rows

**Files:**
- Modify: `sales_app/utils/prefi/adverse.py`
- Modify: `sales_app/tests/test_prefi_adverse.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_prefi_adverse.py`:

```python
from sales_app.utils.prefi.adverse import parse_late_pays


class TestParseLatePays(SimpleTestCase):
    def setUp(self):
        self.rows = parse_late_pays(FIXTURE.read_text(encoding="utf-8"))
        self.by_lender = {r["lender"]: r for r in self.rows}

    def test_every_row_parses(self):
        self.assertEqual(len(self.rows), 6)

    def test_aggregate_shape_has_counts_but_no_dates(self):
        """'Lates +2yr: 2/30, 1/60' -- N is a COUNT, SEV is DAYS LATE.

        There are no dates in this shape, so inventing a latest month or an
        ordering would be the month-grid error at lower resolution.
        """
        row = self.by_lender["SAMPLE AGGREGATE CU"]
        self.assertEqual(row["event_count"], 3)
        self.assertEqual(row["worst_severity_days"], 60)
        self.assertIsNone(row["latest_event_month"])
        self.assertFalse(row["events_truncated"])
        self.assertEqual(row["account_status"], "Open")

    def test_dated_shape_records_latest_month_and_worst_severity(self):
        row = self.by_lender["SAMPLE LONG NAME BA..."]
        self.assertEqual(row["event_count"], 2)
        self.assertEqual(row["worst_severity_days"], 60)
        self.assertEqual(row["latest_event_month"], date(2025, 7, 1))
        self.assertFalse(row["events_truncated"])

    def test_the_literal_ellipsis_sets_events_truncated(self):
        """The report elides long lists. A count here is a FLOOR, not a total."""
        row = self.by_lender["SAMPLE TRUNCATED BA"]
        self.assertTrue(row["events_truncated"])
        self.assertEqual(row["event_count"], 2)

    def test_an_unseen_severity_is_kept_not_dropped(self):
        self.assertEqual(self.by_lender["SAMPLE UNKNOWN SEV"]["worst_severity_days"], 90)

    def test_closed_status_carries_its_date(self):
        row = self.by_lender["SAMPLE CLOSED TRAP"]
        self.assertEqual(row["account_status"], "Closed")
        self.assertEqual(row["account_closed_date"], date(2025, 6, 2))

    def test_detail_is_the_verbatim_left_column(self):
        self.assertEqual(
            self.by_lender["SAMPLE TRUNCATED BA"]["detail"],
            "120 - 05/25, 120 - 04/25,...",
        )

    def test_a_report_with_no_late_pay_section_yields_nothing(self):
        self.assertEqual(parse_late_pays("REVOLVING ACCOUNTS (OPEN)"), [])
```

Add `from datetime import date` to the imports at the top of the test file.

- [ ] **Step 2: Run and confirm failure**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_adverse.TestParseLatePays --noinput -v 2
```

Expected: `ImportError: cannot import name 'parse_late_pays'`

- [ ] **Step 3: Implement**

Append to `sales_app/utils/prefi/adverse.py`. **Move `from datetime import date`
up to the import block at the top of the file** — it is shown here so the step is
self-contained, not because it belongs mid-module.

```python
from datetime import date

# STATUS anchors the RIGHT end of a late-pay row: "Open" or "Closed - M/D/YY".
_STATUS = re.compile(
    r"\s+(?P<status>Open|Closed)(?:\s+-\s+(?P<closed>\d{1,2}/\d{1,2}/\d{2,4}))?\s*$"
)

# Two mutually exclusive shapes anchor the LEFT end. Whatever sits between the
# two anchors is the account name.
#
#   aggregate:  "Lates +2yr: 2/30, 1/60"   N is a COUNT, SEV is DAYS LATE
#   dated:      "120 - 05/25, 120 - 04/25,..."   trailing ",..." = elided
_AGGREGATE = re.compile(r"^Lates\s+\+2yr:\s*(?P<body>\d+/\d+(?:\s*,\s*\d+/\d+)*)")
_DATED = re.compile(
    r"^(?P<body>\d+\s+-\s+\d{1,2}/\d{2}(?:\s*,\s*\d+\s+-\s+\d{1,2}/\d{2})*)"
    r"(?P<truncated>\s*,\.\.\.)?"
)
_AGG_PAIR = re.compile(r"(\d+)/(\d+)")
_DATED_PAIR = re.compile(r"(\d+)\s+-\s+(\d{1,2})/(\d{2})")


def _closed_date(value):
    """'6/2/25' -> date(2025, 6, 2). Unparseable -> None, never an exception."""
    if not value:
        return None
    try:
        month, day, year = (int(part) for part in value.split("/"))
    except (ValueError, AttributeError):
        return None
    if year < 100:
        year += 2000
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_late_pays(text):
    """The LATE PAYS block -> one dict per account.

    Shape-agnostic keys, so a consumer never has to know which of the two
    layouts a row came from. latest_event_month is None for the aggregate
    shape because that shape carries NO DATES -- do not fill it in.
    """
    rows = []
    for line in _block(text, "LATE PAYS ACCOUNT STATUS"):
        status_match = _STATUS.search(line)
        if not status_match:
            logger.debug("late-pay row has no status anchor; skipped")
            continue
        head = line[: status_match.start()].strip()

        aggregate = _AGGREGATE.match(head)
        dated = None if aggregate else _DATED.match(head)
        shape = aggregate or dated
        if not shape:
            logger.debug("late-pay row matched no known left-column shape; skipped")
            continue

        detail = head[: shape.end()].strip()
        account = head[shape.end():].strip()

        if aggregate:
            pairs = _AGG_PAIR.findall(shape.group("body"))
            counts = [int(count) for count, _ in pairs]
            severities = [int(sev) for _, sev in pairs]
            event_count = sum(counts) if counts else None
            latest_month = None
            truncated = False
        else:
            events = _DATED_PAIR.findall(shape.group("body"))
            severities = [int(sev) for sev, _, _ in events]
            event_count = len(events) or None
            months = [
                date(2000 + int(year), int(month), 1) for _, month, year in events
            ]
            latest_month = max(months) if months else None
            truncated = bool(shape.group("truncated"))

        rows.append(
            {
                "lender": account or None,
                "account_status": status_match.group("status"),
                "account_closed_date": _closed_date(status_match.group("closed")),
                "detail": detail,
                "worst_severity_days": max(severities) if severities else None,
                "latest_event_month": latest_month,
                "event_count": event_count,
                "events_truncated": truncated,
            }
        )
    return rows
```

- [ ] **Step 4: Run and confirm pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_adverse --noinput -v 2
```

Expected: `OK` (14 tests)

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/prefi/adverse.py sales_app/tests/test_prefi_adverse.py
git commit -m "feat(prefi): parse LATE PAYS rows, both column shapes"
```

---

## Task 3: Parse collections, credit factors, alerts summary

**Files:**
- Modify: `sales_app/utils/prefi/adverse.py`
- Modify: `sales_app/tests/test_prefi_adverse.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_prefi_adverse.py`:

```python
from decimal import Decimal

from sales_app.utils.prefi.adverse import (
    parse_alerts_summary,
    parse_collections,
    parse_credit_factors,
)


class TestParseCollections(SimpleTestCase):
    def setUp(self):
        self.rows = parse_collections(FIXTURE.read_text(encoding="utf-8"))

    def test_every_row_parses(self):
        self.assertEqual(len(self.rows), 3)

    def test_lender_keeps_its_full_name(self):
        """A non-greedy lender match once split 'Sample Collector One' into
        'Sample' + 'Collector One Collection account.'
        """
        self.assertEqual(self.rows[0]["lender"], "Sample Collector One")
        self.assertEqual(self.rows[0]["remark"], "Collection account.")

    def test_open_collection_keeps_its_balance(self):
        self.assertEqual(self.rows[0]["account_status"], "OPEN")
        self.assertEqual(self.rows[0]["balance_amount"], Decimal("1234"))
        self.assertEqual(self.rows[0]["opened_year"], 2025)

    def test_an_unknown_remark_keeps_the_whole_prefix_as_the_lender(self):
        """Guessing where an unknown remark starts would corrupt the lender."""
        row = self.rows[2]
        self.assertEqual(row["lender"], "Sample Odd Remark Co Settled for less than full.")
        self.assertIsNone(row["remark"])

    def test_a_report_with_no_collections_section_yields_nothing(self):
        self.assertEqual(parse_collections("REVOLVING ACCOUNTS (OPEN)"), [])


class TestParseCreditFactors(SimpleTestCase):
    def setUp(self):
        self.factors = parse_credit_factors(FIXTURE.read_text(encoding="utf-8"))

    def test_reads_every_factor(self):
        self.assertEqual(len(self.factors), 3)

    def test_the_bullet_is_stripped(self):
        self.assertEqual(self.factors[0], "3 Rev Lates in 12-24 mo")

    def test_a_leading_dollar_sign_survives_the_strip(self):
        """An earlier draft stripped ^\\W+ and turned $4321 into 4321 --
        a wrong figure on a rep's screen."""
        self.assertEqual(self.factors[1], "$4321 Unpaid Collection(s)")


class TestParseAlertsSummary(SimpleTestCase):
    def setUp(self):
        self.summary = parse_alerts_summary(FIXTURE.read_text(encoding="utf-8"))

    def test_reads_the_paired_counts(self):
        self.assertEqual(self.summary["late_pay_2yr"], 7)
        self.assertEqual(self.summary["late_pay_2yr_plus"], 3)
        self.assertEqual(self.summary["collections_open"], 2)
        self.assertEqual(self.summary["collections_closed"], 3)

    def test_reads_the_single_counts(self):
        self.assertEqual(self.summary["public_records"], 1)
        self.assertEqual(self.summary["inquiries_6mo"], 4)

    def test_a_missing_section_yields_all_none(self):
        summary = parse_alerts_summary("REVOLVING ACCOUNTS (OPEN)")
        self.assertEqual(set(summary.values()), {None})
```

- [ ] **Step 2: Run and confirm failure**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_adverse --noinput -v 2
```

Expected: `ImportError: cannot import name 'parse_collections'`

- [ ] **Step 3: Implement**

Append to `sales_app/utils/prefi/adverse.py`. **Move the `decimal` import up to
the top import block**, as in Task 2.

```python
from decimal import Decimal, InvalidOperation

_MONEY = r"-?[\d,]+(?:\.\d{1,2})?"

# A collections row ends with AGE STATUS BALANCE. Anchoring on the right lets
# the lender keep its full name.
_COLLECTION_TAIL = re.compile(
    r"\s+(?P<year>\d{4})\s+(?P<status>OPEN|CLOSED)\s+\$(?P<balance>" + _MONEY + r")\s*$"
)

# CLOSED vocabulary. An unknown remark keeps the whole prefix as the lender and
# records remark=None -- guessing where it starts would corrupt the lender.
_REMARKS = (
    "Collection account.",
    "Paid collection.",
    "Charged off account.",
    "Paid charge off.",
)

# The report's bullet is U+00B7 MIDDLE DOT. Strip leading non-word characters
# but NEVER a '$' -- "$4321 Unpaid Collection(s)" must keep its dollar sign.
_BULLET = re.compile(r"^[^\w$]+")

_SUMMARY_LABELS = (
    ("Late Pay (Last 2/2+ Years)", ("late_pay_2yr", "late_pay_2yr_plus")),
    ("Collections (Open/Closed)", ("collections_open", "collections_closed")),
    ("Public Records", ("public_records",)),
    ("Inquiries (Last 6 Mos)", ("inquiries_6mo",)),
)
_SUMMARY_KEYS = tuple(key for _, keys in _SUMMARY_LABELS for key in keys)


def _decimal(value):
    try:
        return Decimal(str(value).replace(",", ""))
    except (InvalidOperation, ValueError, AttributeError):
        return None


def parse_collections(text):
    """The COLLECTIONS / CHARGE OFFS block -> one dict per account."""
    rows = []
    for line in _block(text, "COLLECTIONS / CHARGE OFFS"):
        tail = _COLLECTION_TAIL.search(line)
        if not tail:
            logger.debug("collections row has no AGE/STATUS/BALANCE tail; skipped")
            continue
        head = line[: tail.start()].strip()
        remark = next((r for r in _REMARKS if head.endswith(r)), None)
        lender = head[: -len(remark)].strip() if remark else head
        rows.append(
            {
                "lender": lender or None,
                "remark": remark,
                "opened_year": int(tail.group("year")),
                "account_status": tail.group("status"),
                "balance_amount": _decimal(tail.group("balance")),
            }
        )
    return rows


def parse_credit_factors(text):
    """The CREDIT FACTORS block -> a list of vendor-stated strings.

    These are the vendor's own computations. They are stored and displayed
    verbatim, never re-derived.
    """
    return [
        stripped
        for line in _block(text, "CREDIT FACTORS")
        if (stripped := _BULLET.sub("", line).strip())
    ]


def parse_alerts_summary(text):
    """The ALERTS SUMMARY block -> report-level counts.

    This is the ONLY trustworthy late-payment count. Per-account lists are
    elided by the report (the literal ",..."), so they cannot be summed.
    """
    summary = {key: None for key in _SUMMARY_KEYS}
    for line in _block(text, "ALERTS SUMMARY"):
        for label, keys in _SUMMARY_LABELS:
            if not line.startswith(label):
                continue
            numbers = re.findall(r"\d+", line[len(label):])
            for key, number in zip(keys, numbers):
                summary[key] = int(number)
            break
    return summary
```

- [ ] **Step 4: Run and confirm pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_adverse --noinput -v 2
```

Expected: `OK` (25 tests)

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/prefi/adverse.py sales_app/tests/test_prefi_adverse.py
git commit -m "feat(prefi): parse collections, credit factors and alerts summary"
```

---

## Task 4: `parse_adverse` entry point and the soft-failure contract

**Files:**
- Modify: `sales_app/utils/prefi/adverse.py`
- Modify: `sales_app/tests/test_prefi_adverse.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_prefi_adverse.py`:

```python
from unittest import mock

from sales_app.utils.prefi.adverse import parse_adverse


class TestParseAdverse(SimpleTestCase):
    def test_returns_all_four_sections(self):
        result = parse_adverse(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(len(result["late_pays"]), 6)
        self.assertEqual(len(result["collections"]), 3)
        self.assertEqual(len(result["credit_factors"]), 3)
        self.assertEqual(result["summary"]["late_pay_2yr"], 7)

    def test_a_clean_report_yields_empty_everything(self):
        """The report omits sections it has nothing to print in. Absence is
        the normal case for a borrower with no adverse history -- it is NOT a
        parse failure."""
        result = parse_adverse("REVOLVING ACCOUNTS (OPEN)\nACCOUNT RESP AGE BALANCE")
        self.assertEqual(result["late_pays"], [])
        self.assertEqual(result["collections"], [])
        self.assertEqual(result["credit_factors"], [])
        self.assertEqual(set(result["summary"].values()), {None})

    def test_empty_and_none_input_are_safe(self):
        for value in ("", None):
            result = parse_adverse(value)
            self.assertEqual(result["late_pays"], [])

    def test_an_exploding_section_parser_cannot_raise(self):
        """Nothing in this module may fail a pull that would otherwise have
        succeeded. The inquiry is already billed by the time we get here."""
        with mock.patch(
            "sales_app.utils.prefi.adverse.parse_late_pays",
            side_effect=ValueError("boom"),
        ):
            result = parse_adverse(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(result["late_pays"], [])
        self.assertEqual(len(result["collections"]), 3)
```

- [ ] **Step 2: Run and confirm failure**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_adverse.TestParseAdverse --noinput -v 2
```

Expected: `ImportError: cannot import name 'parse_adverse'`

- [ ] **Step 3: Implement**

Append to `sales_app/utils/prefi/adverse.py`:

```python
def _safe(parser, text, fallback):
    """Run one section parser. Never raises.

    Each section is isolated: a malformed COLLECTIONS block must not cost us
    the LATE PAYS we parsed correctly.
    """
    try:
        return parser(text)
    except Exception:
        logger.warning("Adverse parser %s failed", parser.__name__, exc_info=True)
        return fallback


def parse_adverse(text):
    """Report text -> all four adverse sections. Never raises.

    Callers get the same keys whatever happened, so no caller needs a
    try/except of its own.
    """
    return {
        "late_pays": _safe(parse_late_pays, text, []),
        "collections": _safe(parse_collections, text, []),
        "credit_factors": _safe(parse_credit_factors, text, []),
        "summary": _safe(parse_alerts_summary, text, {k: None for k in _SUMMARY_KEYS}),
    }
```

- [ ] **Step 4: Run and confirm pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_adverse --noinput -v 2
```

Expected: `OK` (29 tests)

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/prefi/adverse.py sales_app/tests/test_prefi_adverse.py
git commit -m "feat(prefi): parse_adverse entry point with per-section soft failure"
```

---

## Task 5: The attach rule

**Files:**
- Modify: `sales_app/utils/prefi/adverse.py`
- Modify: `sales_app/tests/test_prefi_adverse.py`

Attaches against **soft-pull rows** (which carry `client_token` and
`account_name`), not raw tradelines — `client_token` is minted in
`mapping.py:_tradeline_token`.

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_prefi_adverse.py`:

```python
from sales_app.utils.prefi.adverse import attach_late_pays
from sales_app.utils.prefi.mapping import to_soft_pull_rows
from sales_app.utils.prefi.report import parse_tradelines


class TestAttachRule(SimpleTestCase):
    def setUp(self):
        text = FIXTURE.read_text(encoding="utf-8")
        self.late_pays = parse_late_pays(text)
        # If to_soft_pull_rows({}) raises on the empty vendor dict, call
        # tradelines_to_rows(parse_tradelines(text), user_id=1) instead -- the
        # attach rule only needs account_name and client_token, and that is the
        # function which mints the token.
        self.rows = to_soft_pull_rows({}, user_id=1, report_text=text)
        self.attached = attach_late_pays(self.late_pays, self.rows)
        self.by_lender = {r["lender"]: r for r in self.attached}
        self.token_of = {r["account_name"]: r["client_token"] for r in self.rows}

    def test_an_exact_lender_match_attaches(self):
        self.assertEqual(
            self.by_lender["SAMPLE AGGREGATE CU"]["matched_client_token"],
            self.token_of["SAMPLE AGGREGATE CU"],
        )

    def test_a_truncated_name_attaches_by_prefix(self):
        self.assertEqual(
            self.by_lender["SAMPLE LONG NAME BA..."]["matched_client_token"],
            self.token_of["SAMPLE LONG NAME BANK"],
        )

    def test_a_closed_account_never_attaches(self):
        """THE TRAP. On a real FICO 500 specimen two late-pay rows read
        AMERICAN EXPRESS on CLOSED accounts while the borrower also held an
        OPEN American Express card. Matching on lender alone would paint a
        current account with a closed account's 120-day delinquency.
        """
        row = self.by_lender["SAMPLE CLOSED TRAP"]
        self.assertEqual(row["account_status"], "Closed")
        self.assertIsNone(row["matched_client_token"])
        self.assertIn("SAMPLE CLOSED TRAP", self.token_of)

    def test_two_accounts_at_one_lender_attach_to_neither(self):
        """No guessing. Same call as the household merge rule: matches are
        exact and perfect, or they do not happen."""
        self.assertIsNone(self.by_lender["SAMPLE DUPE BANK"]["matched_client_token"])

    def test_an_unmatched_lender_is_kept_not_dropped(self):
        orphan = [{"lender": "NOT ON ANY TRADELINE", "account_status": "Open"}]
        result = attach_late_pays(orphan, self.rows)
        self.assertEqual(len(result), 1)
        self.assertIsNone(result[0]["matched_client_token"])

    def test_attaching_against_no_rows_is_safe(self):
        result = attach_late_pays(self.late_pays, [])
        self.assertTrue(all(r["matched_client_token"] is None for r in result))
```

- [ ] **Step 2: Run and confirm failure**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_adverse.TestAttachRule --noinput -v 2
```

Expected: `ImportError: cannot import name 'attach_late_pays'`

- [ ] **Step 3: Implement**

Append to `sales_app/utils/prefi/adverse.py`:

```python
# A truncated account name must still be long enough to identify a lender.
# "SAM..." would prefix-match half the book.
_MIN_PREFIX = 8


def attach_late_pays(late_pays, rows):
    """Tag each late-pay row with the client_token of its open tradeline.

    THREE RULES, each earned from a real report:

    1. A CLOSED row never attaches. A real FICO 500 specimen carried two
       AMERICAN EXPRESS late-pay rows on closed accounts while the borrower
       also held an OPEN American Express card. Attaching by name alone would
       have painted a current account with a charged-off one's history.
    2. Exact lender match, else prefix match on the "..."-truncated stem. The
       ACCOUNT column truncates at 18 characters plus "...", while tradeline
       lenders truncate at 20, so the stem is a genuine prefix.
    3. EXACTLY ONE candidate attaches. Two accounts at one lender attach to
       neither -- there is no account mask in this block to tell them apart,
       and guessing is how you file one account's delinquency under another.

    Returns new dicts; the inputs are not mutated. An unmatched row is KEPT
    with matched_client_token=None -- it still belongs in the person-level
    list, and for a borrower whose adverse accounts are all closed it is the
    only record they get.
    """
    attached = []
    for late_pay in late_pays:
        token = None
        if late_pay.get("account_status") == "Open":
            name = (late_pay.get("lender") or "").strip()
            stem = name[:-3].strip() if name.endswith("...") else name
            if len(stem) >= _MIN_PREFIX:
                exact = [r for r in rows if (r.get("account_name") or "") == name]
                candidates = exact or [
                    r for r in rows if (r.get("account_name") or "").startswith(stem)
                ]
                if len(candidates) == 1:
                    token = candidates[0].get("client_token")
        attached.append({**late_pay, "matched_client_token": token})
    return attached
```

- [ ] **Step 4: Run and confirm pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_adverse --noinput -v 2
```

Expected: `OK` (35 tests)

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/prefi/adverse.py sales_app/tests/test_prefi_adverse.py
git commit -m "feat(prefi): attach late pays to open tradelines, never closed ones"
```

---

## Task 6: Models and migration

**Files:**
- Modify: `sales_app/models.py` (after `PreFiPrequalification`, ~line 745)
- Create: `sales_app/migrations/0018_adverse_credit.py` (generated)

- [ ] **Step 1: Add both models**

Insert into `sales_app/models.py` immediately after the `PreFiPrequalification`
class:

```python
class SoftPullAdverseItem(models.Model):
    """One vendor-stated adverse fact from a Pre-Fi credit report.

    Sidecar table, same pattern as SoftPullEntry and PreFiPrequalification,
    because Users is managed=False.

    Written at PULL time, not at Save: these are bureau facts, not rep
    estimates, so there is nothing to review. Routing them through the browser
    (as tradelines are) would also let the client tamper with credit-report
    facts before storage.

    Scoped by user_id AND user_fin_id. Selecting on user_id alone unions every
    financial_status revision, and 3,271 clients have more than one.

    NOTHING DERIVED IS STORED HERE. The report states only the months that went
    bad, so there is no honest months-reported or on-time count to compute.
    """

    class Kind(models.TextChoices):
        LATE_PAY = "late_pay", "Late Pay"
        COLLECTION = "collection", "Collection / Charge-Off"
        CREDIT_FACTOR = "credit_factor", "Credit Factor"

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(help_text="FK to users.user_id")
    user_fin_id = models.IntegerField(
        null=True, blank=True, help_text="FK to financial_status.financial_status_id"
    )
    prequalification_id = models.BigIntegerField(
        null=True, blank=True, help_text="Vendor PreQualificationID that produced it."
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)

    lender = models.CharField(
        max_length=100, null=True, blank=True,
        help_text="As printed. May carry the report's '...' truncation.",
    )
    matched_client_token = models.CharField(
        max_length=64, null=True, blank=True,
        help_text="Set ONLY when the report says the account is Open and exactly "
                  "one tradeline lender matches. Null means show it in the "
                  "person-level list, not against a row.",
    )
    account_status = models.CharField(max_length=10, null=True, blank=True)
    account_closed_date = models.DateField(null=True, blank=True)

    detail = models.TextField(
        null=True, blank=True,
        help_text="Verbatim left column, e.g. '120 - 05/25, 120 - 04/25,...'. "
                  "For credit_factor rows this is the whole fact.",
    )
    worst_severity_days = models.IntegerField(
        null=True, blank=True, help_text="Days late: 30/60/90/120. Not a MOP code."
    )
    latest_event_month = models.DateField(
        null=True, blank=True,
        help_text="First of month. ALWAYS null for the undated 'Lates +2yr:' shape.",
    )
    event_count = models.IntegerField(null=True, blank=True)
    events_truncated = models.BooleanField(
        default=False,
        help_text="The report ended the list with a literal ',...'. When true the "
                  "count is a FLOOR and must render as 'N+', never as 'N'.",
    )

    remark = models.CharField(max_length=60, null=True, blank=True)
    opened_year = models.IntegerField(null=True, blank=True)
    balance_amount = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "soft_pull_adverse_items"
        ordering = ["kind", "lender", "id"]
        managed = True
        indexes = [
            models.Index(fields=["user_id"], name="idx_adverse_user"),
            models.Index(fields=["user_id", "user_fin_id"], name="idx_adverse_user_fin"),
            models.Index(fields=["matched_client_token"], name="idx_adverse_token"),
        ]

    def __str__(self):
        return f"AdverseItem #{self.id} user={self.user_id} {self.kind}"


class SoftPullCreditSummary(models.Model):
    """Report-level adverse counts for one person's most recent pull.

    This is the ONLY trustworthy late-payment count. Per-account lists in the
    LATE PAYS block are elided by the report itself (a literal ",..."), so
    summing them would understate the total while looking exact.

    One row per (user_id, user_fin_id), replaced on re-pull.
    """

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(help_text="FK to users.user_id")
    user_fin_id = models.IntegerField(null=True, blank=True)
    prequalification_id = models.BigIntegerField(null=True, blank=True)

    late_pay_2yr = models.IntegerField(null=True, blank=True)
    late_pay_2yr_plus = models.IntegerField(null=True, blank=True)
    collections_open = models.IntegerField(null=True, blank=True)
    collections_closed = models.IntegerField(null=True, blank=True)
    public_records = models.IntegerField(null=True, blank=True)
    inquiries_6mo = models.IntegerField(null=True, blank=True)

    parse_failed_sections = models.CharField(
        max_length=100, null=True, blank=True,
        help_text="Comma-separated sections whose parser THREW on the last pull. "
                  "Null on a clean read. A section named here has no trustworthy "
                  "data, so a rep-facing page must say 'could not read' rather "
                  "than showing a zero -- and its stored rows were deliberately "
                  "left alone rather than replaced.",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "soft_pull_credit_summary"
        managed = True
        indexes = [
            models.Index(fields=["user_id"], name="idx_creditsum_user"),
            models.Index(fields=["user_id", "user_fin_id"], name="idx_creditsum_user_fin"),
        ]

    def __str__(self):
        return f"CreditSummary user={self.user_id}"
```

- [ ] **Step 2: Generate the migration**

```bash
./.venv/Scripts/python.exe manage.py makemigrations sales_app --name adverse_credit
```

Expected: `Migrations for 'sales_app': 0018_adverse_credit.py` creating both
models. **Read the generated file** and confirm it creates exactly two tables
and touches nothing else. Do not hand-edit it.

- [ ] **Step 3: Confirm it applies to the test DB**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_adverse --noinput -v 2
```

Expected: `OK` (35 tests) — the runner builds `isa_test_db` from the migrations,
so a broken migration fails here.

- [ ] **Step 4: Commit**

```bash
git add sales_app/models.py sales_app/migrations/0018_adverse_credit.py
git commit -m "feat(prefi): tables for adverse items and report-level credit summary"
```

---

## Task 7: Persist at pull time

**Files:**
- Modify: `sales_app/views.py` (~line 6352, just after `to_soft_pull_rows`)
- Create: `sales_app/tests/test_household_adverse.py`

- [ ] **Step 1: Write the failing tests**

Create `sales_app/tests/test_household_adverse.py`:

```python
"""Persistence and display tests for Pre-Fi adverse credit.

All fixture text is SYNTHETIC. No value from a real consumer's credit report
may be added here.
"""

from pathlib import Path

from django.test import TestCase, override_settings

from sales_app.models import SoftPullAdverseItem, SoftPullCreditSummary
from sales_app.views import _persist_adverse

FIXTURE = Path(__file__).parent / "fixtures" / "prefi_adverse_sample.txt"


class TestPersistAdverse(TestCase):
    def setUp(self):
        self.text = FIXTURE.read_text(encoding="utf-8")

    def test_writes_items_and_summary(self):
        _persist_adverse(
            user_id=901, user_fin_id=11, prequalification_id=5, report_text=self.text,
            rows=[],
        )
        self.assertEqual(
            SoftPullAdverseItem.objects.filter(user_id=901, kind="late_pay").count(), 6
        )
        self.assertEqual(
            SoftPullAdverseItem.objects.filter(user_id=901, kind="collection").count(), 3
        )
        self.assertEqual(
            SoftPullAdverseItem.objects.filter(user_id=901, kind="credit_factor").count(), 3
        )
        summary = SoftPullCreditSummary.objects.get(user_id=901, user_fin_id=11)
        self.assertEqual(summary.late_pay_2yr, 7)

    def test_a_repull_replaces_and_does_not_accumulate(self):
        """Re-pulls replace. No growing archive of a consumer's delinquency."""
        for _ in range(2):
            _persist_adverse(
                user_id=902, user_fin_id=12, prequalification_id=6,
                report_text=self.text, rows=[],
            )
        self.assertEqual(SoftPullAdverseItem.objects.filter(user_id=902).count(), 12)
        self.assertEqual(SoftPullCreditSummary.objects.filter(user_id=902).count(), 1)

    def test_a_repull_does_not_touch_another_persons_items(self):
        _persist_adverse(user_id=903, user_fin_id=13, prequalification_id=7,
                         report_text=self.text, rows=[])
        _persist_adverse(user_id=904, user_fin_id=14, prequalification_id=8,
                         report_text=self.text, rows=[])
        self.assertEqual(SoftPullAdverseItem.objects.filter(user_id=903).count(), 12)

    def test_no_financial_status_writes_nothing_and_does_not_raise(self):
        _persist_adverse(user_id=905, user_fin_id=None, prequalification_id=9,
                         report_text=self.text, rows=[])
        self.assertEqual(SoftPullAdverseItem.objects.filter(user_id=905).count(), 0)

    def test_a_clean_report_writes_no_items_but_still_writes_a_summary_row(self):
        _persist_adverse(user_id=906, user_fin_id=15, prequalification_id=10,
                         report_text="REVOLVING ACCOUNTS (OPEN)", rows=[])
        self.assertEqual(SoftPullAdverseItem.objects.filter(user_id=906).count(), 0)
        self.assertTrue(SoftPullCreditSummary.objects.filter(user_id=906).exists())

    def test_a_failed_section_does_not_erase_what_was_already_stored(self):
        """THE ONE THAT MATTERS. A re-pull whose parser throws must not delete
        a consumer's previously-stored delinquency and leave a rep looking at
        a zero. Same failure class as the FinancialStatus wipe."""
        from unittest import mock

        _persist_adverse(user_id=907, user_fin_id=16, prequalification_id=11,
                         report_text=self.text, rows=[])
        before = SoftPullAdverseItem.objects.filter(user_id=907, kind="late_pay").count()
        self.assertEqual(before, 6)

        with mock.patch(
            "sales_app.utils.prefi.adverse.parse_late_pays",
            side_effect=ValueError("boom"),
        ):
            _persist_adverse(user_id=907, user_fin_id=16, prequalification_id=12,
                             report_text=self.text, rows=[])

        self.assertEqual(
            SoftPullAdverseItem.objects.filter(user_id=907, kind="late_pay").count(), 6
        )
        # The sections that DID parse still replaced cleanly.
        self.assertEqual(
            SoftPullAdverseItem.objects.filter(user_id=907, kind="collection").count(), 3
        )

    def test_a_failed_summary_does_not_overwrite_a_stored_summary(self):
        from unittest import mock

        _persist_adverse(user_id=908, user_fin_id=17, prequalification_id=13,
                         report_text=self.text, rows=[])
        with mock.patch(
            "sales_app.utils.prefi.adverse.parse_alerts_summary",
            side_effect=ValueError("boom"),
        ):
            _persist_adverse(user_id=908, user_fin_id=17, prequalification_id=14,
                             report_text=self.text, rows=[])
        self.assertEqual(
            SoftPullCreditSummary.objects.get(user_id=908).late_pay_2yr, 7
        )
```

- [ ] **Step 2: Run and confirm failure**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_adverse --noinput -v 2
```

Expected: `ImportError: cannot import name '_persist_adverse'`

- [ ] **Step 3: Implement the helper**

Add to `sales_app/views.py`, immediately above `def prefi_prequalify` (~line 6187):

```python
def _persist_adverse(user_id, user_fin_id, prequalification_id, report_text, rows):
    """Store the report's adverse sections for one person. Replaces on re-pull.

    Called at PULL time, not Save: these are bureau facts with nothing for a
    rep to review, and keeping them off the browser round-trip means a client
    cannot tamper with credit-report facts before they are stored.

    No financial_status row -> writes nothing. Adverse items are scoped by
    user_fin_id so they line up with soft_pull_entries; without one there is no
    correct row to write, and a retry would not help. Same reasoning as
    PartnerFinancialStatusMissing in _persist_partner_rows.
    """
    from django.db import transaction

    from sales_app.models import SoftPullAdverseItem, SoftPullCreditSummary
    from sales_app.utils.prefi.adverse import attach_late_pays, parse_adverse

    if user_fin_id is None:
        logger.warning(
            "Skipping adverse credit for user %s: no financial_status row", user_id
        )
        return

    parsed = parse_adverse(report_text)
    items = []

    for late_pay in attach_late_pays(parsed["late_pays"], rows or []):
        items.append(
            SoftPullAdverseItem(
                user_id=user_id,
                user_fin_id=user_fin_id,
                prequalification_id=prequalification_id,
                kind=SoftPullAdverseItem.Kind.LATE_PAY,
                lender=(late_pay.get("lender") or "")[:100] or None,
                matched_client_token=late_pay.get("matched_client_token"),
                account_status=late_pay.get("account_status"),
                account_closed_date=late_pay.get("account_closed_date"),
                detail=late_pay.get("detail"),
                worst_severity_days=late_pay.get("worst_severity_days"),
                latest_event_month=late_pay.get("latest_event_month"),
                event_count=late_pay.get("event_count"),
                events_truncated=late_pay.get("events_truncated", False),
            )
        )

    for collection in parsed["collections"]:
        items.append(
            SoftPullAdverseItem(
                user_id=user_id,
                user_fin_id=user_fin_id,
                prequalification_id=prequalification_id,
                kind=SoftPullAdverseItem.Kind.COLLECTION,
                # lender is varchar(100) and the report prefix is untruncated.
                # An oversized value would abort the whole batch -- the exact
                # failure already open against _persist_partner_rows.
                lender=(collection.get("lender") or "")[:100] or None,
                remark=(collection.get("remark") or "")[:60] or None,
                opened_year=collection.get("opened_year"),
                account_status=collection.get("account_status"),
                balance_amount=collection.get("balance_amount"),
            )
        )

    for factor in parsed["credit_factors"]:
        items.append(
            SoftPullAdverseItem(
                user_id=user_id,
                user_fin_id=user_fin_id,
                prequalification_id=prequalification_id,
                kind=SoftPullAdverseItem.Kind.CREDIT_FACTOR,
                detail=factor,
            )
        )

    # ONLY delete the kinds we actually parsed. A section whose parser threw is
    # in failed_sections, and blanket-deleting it would erase a consumer's
    # previously-stored delinquency on a re-pull that hit a parser bug -- then
    # show the rep a zero. That is the same failure class that once wiped a
    # real client's mortgage here; see softpull-save-wipes-financialstatus.
    failed = set(parsed["failed_sections"])
    replaceable = [
        kind
        for section, kind in (
            ("late_pays", SoftPullAdverseItem.Kind.LATE_PAY),
            ("collections", SoftPullAdverseItem.Kind.COLLECTION),
            ("credit_factors", SoftPullAdverseItem.Kind.CREDIT_FACTOR),
        )
        if section not in failed
    ]

    # The summary ROW is always written -- it carries parse_failed_sections,
    # which is how a rep-facing page knows to say "could not read" instead of
    # showing a zero. Only the COUNT columns are withheld when the summary
    # parser threw: a count we could not read is not a count of nothing.
    defaults = {
        "prequalification_id": prequalification_id,
        "parse_failed_sections": ",".join(parsed["failed_sections"]) or None,
    }
    if "summary" not in failed:
        defaults.update(parsed["summary"])

    with transaction.atomic():
        SoftPullAdverseItem.objects.filter(
            user_id=user_id, user_fin_id=user_fin_id, kind__in=replaceable
        ).delete()
        if items:
            SoftPullAdverseItem.objects.bulk_create(items)
        SoftPullCreditSummary.objects.update_or_create(
            user_id=user_id, user_fin_id=user_fin_id, defaults=defaults
        )
```

Note `items` only ever contains rows from sections that parsed, because a failed
section yields an empty list — so no extra filtering is needed on the insert
side. `replaceable` governs the DELETE only.

Also add, immediately before the `parse_adverse` call in `_persist_adverse`:

```python
    # parse_adverse takes only text, so its own failure log cannot name the
    # consumer. Log the ids here so the two lines can be joined in production.
    parsed = parse_adverse(report_text)
    if parsed["failed_sections"]:
        logger.warning(
            "Adverse parse incomplete for user %s (prequalification %s): %s",
            user_id,
            prequalification_id,
            ", ".join(parsed["failed_sections"]),
        )
```

(replacing the plain `parsed = parse_adverse(report_text)` line above).

- [ ] **Step 4: Run and confirm pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_adverse --noinput -v 2
```

Expected: `OK` (5 tests)

- [ ] **Step 5: Wire it into the pull**

In `sales_app/views.py`, replace lines 6352-6355:

```python
    _record("Success", data=data)
    rows = to_soft_pull_rows(
        data, user_id=user_id, report_text=_pdf_text(data.get("ViabilityReportPDF"))
    )
```

with:

```python
    _record("Success", data=data)
    report_text = _pdf_text(data.get("ViabilityReportPDF"))
    rows = to_soft_pull_rows(data, user_id=user_id, report_text=report_text)

    # Adverse credit is persisted HERE, not at Save. Wrapped because the
    # inquiry is already billed and the consent row already written -- losing
    # the report on top of that is the worst outcome available, and no adverse
    # write justifies it. Same reasoning as the autosave guard below.
    try:
        _persist_adverse(
            user_id=user_id,
            user_fin_id=_resolve_user_fin_id(user_id),
            prequalification_id=(data or {}).get("PreQualificationID"),
            report_text=report_text,
            rows=rows,
        )
    except Exception:
        logger.exception("Adverse credit write failed for user %s", user_id)
```

- [ ] **Step 6: Add the `user_fin_id` resolver**

`_persist_partner_rows` already resolves this. Add a shared helper immediately
above `_persist_adverse` in `sales_app/views.py`:

```python
def _resolve_user_fin_id(user_id):
    """The financial_status row soft-pull data is scoped to, or None.

    Mirrors the lookup _persist_partner_rows performs. Returning None rather
    than raising is deliberate: the caller logs and skips, because a person
    with no financial_status row has no correct row to write against.
    """
    from sales_app.models import FinancialStatus

    return (
        FinancialStatus.objects.filter(user_id=user_id)
        .order_by("-financial_status_id")
        .values_list("financial_status_id", flat=True)
        .first()
    )
```

**Before writing this, read `_persist_partner_rows` at `sales_app/views.py:6091`
and match its row-selection order exactly.** If it picks the financial_status row
differently, use its rule and delete this docstring claim. The two must not
diverge, or adverse items and soft-pull entries land on different rows.

- [ ] **Step 7: Run the endpoint tests to confirm nothing regressed**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_endpoint sales_app.tests.test_household_soft_pull sales_app.tests.test_household_adverse --noinput -v 2
```

Expected: `OK`

- [ ] **Step 8: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_household_adverse.py
git commit -m "feat(prefi): persist adverse credit at pull time"
```

---

## Task 8: Carry `client_token` through the household projection

**Files:**
- Modify: `sales_app/utils/household.py:452` (`entry_as_dict`), `:273` (`_row_from`), `:296` (`_joint_row`)
- Modify: `sales_app/tests/test_household_merge.py`

A joint row has two sources, each its own entry with its own token, so the token
belongs on the **source**, not the row.

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_household_merge.py` (match the existing entry-dict
helper in that file; if it builds dicts inline, follow that style):

```python
class TestSourcesCarryClientToken(SimpleTestCase):
    """Adverse items attach by client_token, and a joint row has two entries
    with two different tokens -- so the token lives on the source, not the row.
    """

    def test_a_single_row_source_carries_its_token(self):
        entry = _entry(user_id=1, category="revolving", lender="ONE BANK",
                       balance="100", payment="10", client_token="tok-a")
        rows = merge_entries([entry], [])
        self.assertEqual(rows[0]["sources"][0]["client_token"], "tok-a")

    def test_a_joint_row_keeps_both_tokens(self):
        left = _entry(user_id=1, category="revolving", lender="ONE BANK",
                      balance="100", payment="10", mask="X1", client_token="tok-a")
        right = _entry(user_id=2, category="revolving", lender="ONE BANK",
                       balance="100", payment="10", mask="X1", client_token="tok-b")
        rows = merge_entries([left], [right])
        self.assertTrue(rows[0]["is_joint"])
        tokens = [s["client_token"] for s in rows[0]["sources"]]
        self.assertEqual(tokens, ["tok-a", "tok-b"])
```

`_entry` must be the fixture helper already used in that module. If it does not
accept `client_token`, add the parameter defaulting to `None`.

- [ ] **Step 2: Run and confirm failure**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge --noinput -v 2
```

Expected: `KeyError: 'client_token'`

- [ ] **Step 3: Implement**

In `sales_app/utils/household.py`, add to the dict returned by `entry_as_dict`
(after `"account_responsibility"`):

```python
        "client_token": getattr(entry, "client_token", None),
```

In `_row_from`, add to the single source dict:

```python
                "client_token": entry.get("client_token"),
```

In `_joint_row`, add the same key to the appended source dict:

```python
            "client_token": right.get("client_token"),
```

- [ ] **Step 4: Run and confirm pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_merge sales_app.tests.test_household_linking --noinput -v 2
```

Expected: `OK`

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/household.py sales_app/tests/test_household_merge.py
git commit -m "feat(household): carry client_token onto each row source"
```

---

## Task 9: Annotate the household view

**Files:**
- Modify: `sales_app/views.py` (`household_view`, ~line 6800-6860)
- Modify: `sales_app/tests/test_household_adverse.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_household_adverse.py`:

```python
@override_settings(SECURE_SSL_REDIRECT=False)
class TestHouseholdAdverseContext(TestCase):
    """Builds a two-member household with adverse items on one side.

    Follow the seeding helper already used by TestHouseholdView in
    sales_app/tests/test_household_soft_pull.py -- read it first and reuse it
    rather than writing a second one. Note FinancialStatus.created_at is a
    DateField, purchase_price must be non-zero or calculate_ltv divides by
    zero and 500s every GET, and the financial_status_refresh_cached_savings
    receiver in sales_app/signals.py must be disconnected while seeding.

    SEEDING THE ATTACH LINK: do not round-trip through _persist_adverse to get
    matching tokens. Seed SoftPullEntry rows with known client_token values and
    seed SoftPullAdverseItem rows whose matched_client_token equals them. The
    attach RULE is already covered by TestAttachRule; what these tests check is
    that an attached item reaches its row in the template context.
    """

    def test_member_card_counts_are_two_separate_figures(self):
        """A late payment on a live account and an account written off years
        ago are different facts. The Figma merged them into one number."""
        context = self._render().context["members"][0]
        self.assertEqual(context["late_pay_count"], 6)
        self.assertEqual(context["collection_count"], 3)
        self.assertNotIn("adverse_count", context)

    def test_repeated_lenders_within_a_kind_count_separately(self):
        """Three charge-offs at one lender are three accounts, not one."""
        context = self._render().context["members"][0]
        self.assertEqual(context["collection_count"], 3)

    def test_attached_items_reach_their_row(self):
        rows = self._render().context["profile"]["rows"]
        attached = [r for r in rows if r.get("adverse_late_pays")]
        self.assertTrue(attached)
        for row in attached:
            for item in row["adverse_late_pays"]:
                self.assertEqual(item.account_status, "Open")

    def test_unattached_items_appear_only_in_the_person_level_list(self):
        context = self._render().context["members"][0]
        lenders = [i.lender for i in context["unattached_late_pays"]]
        self.assertIn("SAMPLE CLOSED TRAP", lenders)
        self.assertIn("SAMPLE DUPE BANK", lenders)

    def test_collections_and_factors_reach_the_member_context(self):
        context = self._render().context["members"][0]
        self.assertEqual(len(context["collections"]), 3)
        self.assertEqual(len(context["credit_factors"]), 3)
        self.assertEqual(context["summary"].late_pay_2yr, 7)
```

- [ ] **Step 2: Run and confirm failure**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_adverse.TestHouseholdAdverseContext --noinput -v 2
```

Expected: `KeyError: 'late_pay_count'`

- [ ] **Step 3: Implement**

In `sales_app/views.py`, add to the imports at the top of `household_view`:

```python
    from sales_app.models import SoftPullAdverseItem, SoftPullCreditSummary
```

Then, inside the `for member, entries in zip(members, entry_lists):` loop, before
`member_context.append(...)`:

```python
        adverse = list(
            SoftPullAdverseItem.objects.filter(user_id=member.user_id)
        )
        late_pays = [i for i in adverse if i.kind == SoftPullAdverseItem.Kind.LATE_PAY]
        collections = [
            i for i in adverse if i.kind == SoftPullAdverseItem.Kind.COLLECTION
        ]
        factors = [
            i for i in adverse if i.kind == SoftPullAdverseItem.Kind.CREDIT_FACTOR
        ]
```

and extend the appended dict with:

```python
                # Two counts, never summed into one. Each report row is one
                # account, so these are straight row counts -- three
                # charge-offs at one lender are three accounts.
                "late_pay_count": len(late_pays),
                "collection_count": len(collections),
                "unattached_late_pays": [
                    i for i in late_pays if not i.matched_client_token
                ],
                "collections": collections,
                "credit_factors": factors,
                "summary": SoftPullCreditSummary.objects.filter(
                    user_id=member.user_id
                ).first(),
```

Then, in the `for row in profile["rows"]:` annotation loop, add:

```python
        # Attach by token, per SOURCE -- a joint row has two entries with two
        # tokens, and each spouse's report carries its own late pays.
        row_tokens = {
            source.get("client_token")
            for source in row["sources"]
            if source.get("client_token")
        }
        row["adverse_late_pays"] = [
            item
            for member in member_context
            for item in member["_late_pays"]
            if item.matched_client_token in row_tokens
        ]
```

For that to work, also store the full list on the member dict:

```python
                "_late_pays": late_pays,
```

- [ ] **Step 4: Run and confirm pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_adverse --noinput -v 2
```

Expected: `OK`

- [ ] **Step 5: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_household_adverse.py
git commit -m "feat(household): project adverse credit onto the household view"
```

---

## Task 10: Member-card counts

**Files:**
- Modify: `templates/household.html`
- Modify: `sales_app/tests/test_household_adverse.py`

**Read the member-card markup first.** It was restyled on 2026-08-05
(`1bed871a`); match its existing classes rather than inventing new ones. Use
`{% comment %}`, never `{# #}` — a three-line `{# #}` once rendered verbatim to a
rep, and no assertion caught it.

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_household_adverse.py`:

```python
@override_settings(SECURE_SSL_REDIRECT=False)
class TestMemberCardRendering(TestCase):
    def test_both_counts_render(self):
        html = self._render().content.decode()
        self.assertIn("6 Accounts With Late Payments", html)
        self.assertIn("3 Collections / Charge-Offs", html)

    def test_a_clean_member_shows_neither_line(self):
        html = self._render_clean().content.decode()
        self.assertNotIn("Accounts With Late Payments", html)
        self.assertNotIn("Collections / Charge-Offs", html)

    def test_no_template_comment_markup_leaks(self):
        self.assertNotIn("{#", self._render().content.decode())
```

- [ ] **Step 2: Run and confirm failure**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_adverse.TestMemberCardRendering --noinput -v 2
```

Expected: `AssertionError: '6 Accounts With Late Payments' not found`

- [ ] **Step 3: Implement**

In the member card block of `templates/household.html`, after the
existing "Soft-Pull Data On File" line:

```django
{% comment %}
Two counts, deliberately not summed. A late payment on a live account and an
account charged off years ago are different facts for a rep. Each report row is
one account, so these are straight counts -- repeated lenders stay separate.
{% endcomment %}
{% if member.late_pay_count or member.collection_count %}
  <div class="household-adverse-summary">
    {% if member.late_pay_count %}
      <span class="household-adverse-flag">
        &#9888; {{ member.late_pay_count }} Account{{ member.late_pay_count|pluralize }} With Late Payments
      </span>
    {% endif %}
    {% if member.collection_count %}
      <span class="household-adverse-flag">
        &#9888; {{ member.collection_count }} Collections / Charge-Offs
      </span>
    {% endif %}
  </div>
  {% if member.summary %}
    {% comment %}
    default_if_none, NOT default. `default:"0"` fires on None as well as 0, so
    a count the report never stated would print as a confirmed zero. None here
    means "not reported"; 0 means "reported as none". Those are different
    claims and only one of them is ours to make.
    {% endcomment %}
    <div class="household-adverse-detail">
      Late pays: {{ member.summary.late_pay_2yr|default_if_none:"&mdash;" }} in last 2 years,
      {{ member.summary.late_pay_2yr_plus|default_if_none:"&mdash;" }} older &middot;
      Collections: {{ member.summary.collections_open|default_if_none:"&mdash;" }} open,
      {{ member.summary.collections_closed|default_if_none:"&mdash;" }} closed
    </div>
  {% endif %}
{% endif %}
{% comment %}
A section whose parser threw has NO trustworthy data. Rendering nothing there
reads as "this person is clean" -- the same false claim as printing a zero.
Say so instead. Outside the counts block on purpose: it must show even when
every count is absent, which is exactly the case it exists for.
{% endcomment %}
{% if member.summary.parse_failed_sections %}
  <div class="household-adverse-unread">
    &#9888; Could not read part of this credit report
    ({{ member.summary.parse_failed_sections }}). A blank or zero above is not
    a confirmed zero, and anything shown is from an earlier pull.
  </div>
{% endif %}
```

Note the counts themselves (`3 Accounts With Late Payments`) are guarded by
`{% if member.late_pay_count %}`, so a failed section renders no count at all
rather than a zero — which is why the warning above has to carry the meaning.

Add matching styles near the existing member-card CSS, red to match the design:

```css
.household-adverse-flag { color: #d92b2b; font-weight: 600; margin-right: 1rem; }
.household-adverse-detail { color: #6b7280; font-size: 0.85rem; margin-top: .25rem; }
```

- [ ] **Step 4: Run and confirm pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_adverse --noinput -v 2
```

Expected: `OK`

- [ ] **Step 5: Commit**

```bash
git add templates/household.html sales_app/tests/test_household_adverse.py
git commit -m "feat(household): adverse counts on the member card"
```

---

## Task 11: Row panel

**Files:**
- Modify: `templates/household.html`
- Modify: `sales_app/tests/test_household_adverse.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_household_adverse.py`:

```python
@override_settings(SECURE_SSL_REDIRECT=False)
class TestRowPanelRendering(TestCase):
    def test_a_truncated_count_renders_as_n_plus(self):
        """The report ended that list with a literal ',...'. Printing '2'
        would state a total the report never gave."""
        html = self._render().content.decode()
        self.assertIn("2+ late payments", html)

    def test_an_untruncated_count_renders_exactly(self):
        self.assertIn("2 late payments", self._render().content.decode())

    def test_the_undated_shape_shows_no_month_and_no_trajectory(self):
        """'Lates +2yr: 2/30, 1/60' carries no dates. Inventing an order is
        the month-grid error at lower resolution."""
        html = self._render().content.decode()
        self.assertIn("over 2 years ago", html)
        self.assertNotIn("Latest late: None", html)

    def test_no_month_grid_and_no_on_time_count_anywhere(self):
        """Both would be our inference presented as bureau-reported history."""
        html = self._render().content.decode()
        for forbidden in ("On-Time", "Months Reported", "History Start", "month-cell"):
            self.assertNotIn(forbidden, html)
```

- [ ] **Step 2: Run and confirm failure**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_adverse.TestRowPanelRendering --noinput -v 2
```

Expected: `AssertionError: '2+ late payments' not found`

- [ ] **Step 3: Implement**

In the row loop of `templates/household.html`, after each account row:

```django
{% comment %}
Only vendor-stated facts. NO month grid, NO on-time count, NO months-reported,
NO history start -- the report lists only the months that went bad, so all four
would be our inference printed as bureau-reported history on a page reps quote
from. The aggregate shape carries no dates, so it shows neither a latest month
nor a trajectory.
{% endcomment %}
{% for item in row.adverse_late_pays %}
  <tr class="household-adverse-row">
    <td colspan="3">
      <span class="household-adverse-flag">
        {{ item.event_count }}{% if item.events_truncated %}+{% endif %} late payment{{ item.event_count|pluralize }}
      </span>
      {% if item.worst_severity_days %}
        &middot; worst {{ item.worst_severity_days }} days late
      {% endif %}
      {% if item.latest_event_month %}
        &middot; latest {{ item.latest_event_month|date:"M Y" }}
      {% else %}
        &middot; over 2 years ago
      {% endif %}
      &middot; account {{ item.account_status|lower }}
      <span class="household-adverse-detail">{{ item.detail }}</span>
    </td>
  </tr>
{% endfor %}
```

`{{ item.detail }}` prints the report's own left column verbatim — it is the
audit trail behind every number in the line above it.

- [ ] **Step 4: Run and confirm pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_adverse --noinput -v 2
```

Expected: `OK`

- [ ] **Step 5: Commit**

```bash
git add templates/household.html sales_app/tests/test_household_adverse.py
git commit -m "feat(household): per-row late-payment panel, no inferred figures"
```

---

## Task 12: Collections and credit factors block

**Files:**
- Modify: `templates/household.html`
- Modify: `sales_app/tests/test_household_adverse.py`

This is the block that makes the feature useful for a borrower whose adverse
accounts are all closed — on the FICO 500 specimen, every late-pay row was on a
closed account, so without this block that page shows nothing.

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_household_adverse.py`:

```python
@override_settings(SECURE_SSL_REDIRECT=False)
class TestCollectionsBlockRendering(TestCase):
    def test_collections_render_with_lender_remark_and_balance(self):
        html = self._render().content.decode()
        self.assertIn("Sample Collector One", html)
        self.assertIn("Collection account.", html)
        self.assertIn("1,234", html)

    def test_credit_factors_render_verbatim(self):
        html = self._render().content.decode()
        self.assertIn("3 Rev Lates in 12-24 mo", html)
        self.assertIn("$4321 Unpaid Collection(s)", html)

    def test_unattached_late_pays_render_here(self):
        html = self._render().content.decode()
        self.assertIn("SAMPLE CLOSED TRAP", html)

    def test_a_clean_member_renders_no_block(self):
        self.assertNotIn(
            "Collections &amp; Charge-Offs", self._render_clean().content.decode()
        )
```

- [ ] **Step 2: Run and confirm failure**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_adverse.TestCollectionsBlockRendering --noinput -v 2
```

Expected: `AssertionError: 'Sample Collector One' not found`

- [ ] **Step 3: Implement**

Add below the account table in `templates/household.html`:

```django
{% comment %}
Adverse items that attach to no open account. On a real FICO 500 file every
late-pay row was on a CLOSED account, so a page that only decorated open
tradelines showed that borrower as clean despite thousands in unpaid
collections. This block is why the feature works for them.
{% endcomment %}
{% for member in members %}
  {% if member.collections or member.unattached_late_pays or member.credit_factors %}
    <section class="household-adverse-section">
      <h3>{{ member.user.first_name }} &mdash; Collections &amp; Charge-Offs</h3>
      {% for item in member.collections %}
        <div class="household-adverse-item">
          <strong>{{ item.lender }}</strong>
          {% if item.remark %} &middot; {{ item.remark }}{% endif %}
          {% if item.opened_year %} &middot; {{ item.opened_year }}{% endif %}
          &middot; {{ item.account_status }}
          {% if item.balance_amount %} &middot; ${{ item.balance_amount|floatformat:0 }}{% endif %}
        </div>
      {% endfor %}
      {% for item in member.unattached_late_pays %}
        <div class="household-adverse-item">
          <strong>{{ item.lender }}</strong>
          &middot; {{ item.event_count }}{% if item.events_truncated %}+{% endif %} late payment{{ item.event_count|pluralize }}
          &middot; account {{ item.account_status|lower }}
          <span class="household-adverse-detail">{{ item.detail }}</span>
        </div>
      {% endfor %}
      {% if member.credit_factors %}
        <h4>Credit Factors</h4>
        <ul class="household-credit-factors">
          {% for factor in member.credit_factors %}
            <li>{{ factor.detail }}</li>
          {% endfor %}
        </ul>
      {% endif %}
    </section>
  {% endif %}
{% endfor %}
```

Credit factors are the vendor's own computations, printed verbatim and never
re-derived.

- [ ] **Step 4: Run and confirm pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_adverse --noinput -v 2
```

Expected: `OK`

- [ ] **Step 5: Commit**

```bash
git add templates/household.html sales_app/tests/test_household_adverse.py
git commit -m "feat(household): collections, charge-offs and credit factors block"
```

---

## Task 13: Empty-state copy

**Files:**
- Modify: `templates/household.html:322-346` (member footer), `:352-360` (page empty state)
- Modify: `sales_app/tests/test_household_adverse.py`

Persisting adverse items at pull creates a state the current copy misreads: a
person can carry adverse credit while `has_data` is False, because their
tradelines were never Saved. Today that renders as a flat **"No soft-pull
data"** — directly contradicting the red count sitting above it.

The existing copy is also already wrong on its own terms. Line 338 says *"Run
Pre-Fi to bring this person's debts into the household view"*, but running
Pre-Fi is not enough — `prefi_prequalify` never persists tradelines, so a rep
must click **Save**. That trap has caught real users (household 1: two `Success`
pulls minutes apart, zero saved rows) and it is fixed here because it is the
same sentence.

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_household_adverse.py`:

```python
@override_settings(SECURE_SSL_REDIRECT=False)
class TestEmptyStateCopy(TestCase):
    """Seed a member with adverse items but NO saved SoftPullEntry rows."""

    def test_a_pulled_but_unsaved_member_is_not_called_no_data(self):
        html = self._render_pulled_not_saved().content.decode()
        self.assertNotIn("No soft-pull data", html)
        self.assertIn("Pulled, not saved", html)

    def test_that_member_still_shows_their_adverse_counts(self):
        """The red count and the empty state must not contradict each other."""
        html = self._render_pulled_not_saved().content.decode()
        self.assertIn("Accounts With Late Payments", html)

    def test_the_copy_names_save_not_just_run_pre_fi(self):
        """Running Pre-Fi does not persist tradelines -- a rep must click Save.
        The old sentence sent reps back to re-pull, costing a second inquiry."""
        html = self._render_pulled_not_saved().content.decode()
        self.assertIn("Save", html)

    def test_a_never_pulled_member_still_says_no_soft_pull_data(self):
        html = self._render_never_pulled().content.decode()
        self.assertIn("No soft-pull data", html)

    def test_no_template_comment_markup_leaks(self):
        self.assertNotIn("{#", self._render_pulled_not_saved().content.decode())
```

`_render_pulled_not_saved` seeds a `PreFiPrequalification` row and
`SoftPullAdverseItem` rows but **no** `SoftPullEntry` rows.
`_render_never_pulled` seeds neither.

- [ ] **Step 2: Run and confirm failure**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_adverse.TestEmptyStateCopy --noinput -v 2
```

Expected: `AssertionError: 'No soft-pull data' unexpectedly found`

- [ ] **Step 3: Add the distinguishing flag to the view**

In `sales_app/views.py`, inside `household_view`'s member loop, the `last_pull_at`
lookup already exists. Add to the appended member dict:

```python
                # has_data means SAVED rows. A pull alone persists nothing to
                # soft_pull_entries -- prefi_prequalify deliberately never
                # writes -- so these two are genuinely different states and the
                # copy must not conflate them.
                "pulled_not_saved": bool(last_pull_at) and not entries,
```

- [ ] **Step 4: Replace the member-footer copy**

In `templates/household.html`, replace lines 322-330:

```django
                            {% if member.has_data %}
                                <span class="household-member-status">
                                    &#10003; Soft-pull data on file
                                </span>
                            {% elif member.pulled_not_saved %}
                                {% comment %}
                                A pull persists nothing to soft_pull_entries.
                                Calling this "no data" contradicts the adverse
                                counts rendered just above it.
                                {% endcomment %}
                                <span class="household-member-status household-member-status--missing">
                                    Pulled, not saved
                                </span>
                            {% else %}
                                <span class="household-member-status household-member-status--missing">
                                    No soft-pull data
                                </span>
                            {% endif %}
```

and replace lines 335-346:

```django
                        {% if not member.has_data %}
                        <div class="household-member-footer">
                            <span class="text-muted">
                                {% if member.pulled_not_saved %}
                                    This person's credit was pulled, but the
                                    accounts were never saved. Open their
                                    soft-pull page and click <strong>Save</strong>
                                    &mdash; re-running Pre-Fi costs another
                                    credit inquiry and is not needed.
                                {% else %}
                                    Run Pre-Fi, then click <strong>Save</strong>,
                                    to bring this person's debts into the
                                    household view.
                                {% endif %}
                            </span>
                            <a href="{% url 'soft_pull_view' member.user_id %}"
                               class="btn btn-primary btn-sm">
                                {% if member.pulled_not_saved %}Open &amp; save{% else %}Run Pre-Fi{% endif %}
                            </a>
                        </div>
                        {% endif %}
```

- [ ] **Step 5: Update the page-level empty state**

Replace lines 352-360:

```django
            {% if not profile.left_has_data and not profile.right_has_data %}
            <div class="household-empty-state mb-4">
                <p class="mb-2 text-muted">
                    Neither file has saved soft-pull data yet.
                </p>
                <p class="mb-0">
                    Run Pre-Fi for each person above and click
                    <strong>Save</strong> on their soft-pull page to see their
                    combined debts here. Linking a household moves no data on
                    its own.
                </p>
            </div>
```

That last sentence matters: all 15,584 households were linked on 2026-08-06 and
most render this state. It is correct behaviour that reads like a bug.

- [ ] **Step 6: Run and confirm pass**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_household_adverse sales_app.tests.test_household_soft_pull --noinput -v 2
```

Expected: `OK`. `test_household_soft_pull` is included because existing
`TestHouseholdView` assertions may match the old copy — if one fails, update the
assertion, do not revert the copy.

- [ ] **Step 7: Commit**

```bash
git add sales_app/views.py templates/household.html sales_app/tests/test_household_adverse.py
git commit -m "fix(household): distinguish pulled-not-saved from no data"
```

---

## Task 14: Widen CI

**Files:**
- Modify: `.github/workflows/ci-cd.yml:52`

CI runs only `test_services`, so none of this plan's tests would execute. On
2026-08-05, 34 household and Pre-Fi tests were found failing on a clean checkout
because nothing ran them. This is a prerequisite, not a follow-up.

`test_database` is excluded deliberately — it hangs forever on a pre-existing
unguarded amortization loop. That is a separate open bug.

- [ ] **Step 1: Replace the test step**

```yaml
      - name: Run tests
        run: |
          python manage.py test \
            sales_app.tests.test_services \
            sales_app.tests.test_prefi_adverse \
            sales_app.tests.test_prefi_report \
            sales_app.tests.test_prefi_mapping \
            sales_app.tests.test_prefi_endpoint \
            sales_app.tests.test_household_merge \
            sales_app.tests.test_household_linking \
            sales_app.tests.test_household_soft_pull \
            sales_app.tests.test_household_adverse \
            sales_app.tests.test_soft_pull_update \
            --noinput -v 2
```

- [ ] **Step 2: Run the same set locally**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_services sales_app.tests.test_prefi_adverse sales_app.tests.test_prefi_report sales_app.tests.test_prefi_mapping sales_app.tests.test_prefi_endpoint sales_app.tests.test_household_merge sales_app.tests.test_household_linking sales_app.tests.test_household_soft_pull sales_app.tests.test_household_adverse sales_app.tests.test_soft_pull_update --noinput -v 2
```

Expected: `OK`. **If any pre-existing module fails, stop and report it** — do not
quietly drop it from the list. A module removed to make CI green is the exact
failure this task exists to fix.

- [ ] **Step 3: Commit**

```bash
git add .github/workflows/ci-cd.yml
git commit -m "ci: run the prefi and household modules, not just test_services"
```

---

## Task 15: Production migration — STOP, needs explicit approval

**Do not run any part of this task without asking first.**

`AuthRouter.allow_migrate` returns False for `sales_app` on `default`, so
`manage.py migrate` against prod **records the migration without creating the
tables** — corrupt state. Migration is by hand, code deploys after.

- [ ] **Step 1: Ask for approval, showing the DDL**

First create the throwaway repo-root settings override `prod_migrate_norouter.py`
(also used in Step 3):

```python
from sales_app.settings import *  # noqa: F401,F403

DATABASE_ROUTERS = []
```

Then generate the DDL. With `DB_*` overridden onto the test DB this never touches
prod:

```bash
DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<test-db-password>' \
DB_HOST=127.0.0.1 DB_PORT=5433 \
./.venv/Scripts/python.exe manage.py sqlmigrate sales_app 0018 --settings=prod_migrate_norouter
```

The router must be cleared or `sqlmigrate` prints nothing —
`CreateModel.database_forwards` consults `allow_migrate`. Show the output and
wait for approval before Step 2.

- [ ] **Step 2: Snapshot prod and wait for it**

```bash
aws rds create-db-snapshot --db-instance-identifier goodloan-db-prod-1 \
  --db-snapshot-identifier goodloan-db-prod-1-pre-0018-adverse-<YYYYMMDD-HHMM>
aws rds wait db-snapshot-available \
  --db-snapshot-identifier goodloan-db-prod-1-pre-0018-adverse-<YYYYMMDD-HHMM>
```

Confirm `available` before going further.

- [ ] **Step 3: Apply with the router cleared**

Uses `prod_migrate_norouter.py` from Step 1. `TESTING` stays False, so `DB_*`
resolves from `.env` — which is **production**. Do not pass the test-DB overrides
here.

```bash
./.venv/Scripts/python.exe manage.py migrate sales_app 0018 --settings=prod_migrate_norouter
```

A trailing `django_content_type does not exist` error is **benign** — the schema
has already committed. Verify by SQL, never by the runner's exit code.

- [ ] **Step 4: Verify read-only**

```bash
export PGPASSWORD="$(grep -E '^DB_PASSWORD=' .env | cut -d= -f2-)"
export PGOPTIONS='-c default_transaction_read_only=on'
psql -h "$(grep -E '^DB_HOST=' .env | cut -d= -f2-)" -U postgres -d goodloan -p 5432 \
  -c "SHOW default_transaction_read_only;" \
  -c "\d soft_pull_adverse_items" \
  -c "\d soft_pull_credit_summary" \
  -c "SELECT name FROM django_migrations WHERE app='sales_app' ORDER BY id DESC LIMIT 3;"
```

`default_transaction_read_only` must print `on` before you trust the session.
`0018_adverse_credit` must appear exactly once.

- [ ] **Step 5: Confirm nothing is pending with the router active**

```bash
./.venv/Scripts/python.exe manage.py migrate sales_app --plan
```

Expected: nothing pending. Then delete `prod_migrate_norouter.py`.

---

## Task 16: Deploy — STOP, needs explicit approval

**Do not deploy without asking.**

`main` and `beanstalk` have **diverged**. Resetting one onto the other deletes
prod's WeasyPrint, nginx and EB config. Simulate the merge and diff the four
beanstalk-only files before pushing.

- [ ] **Step 1: Simulate the promotion and confirm the tree**

Follow the recipe in the branch-protection notes: merge into a scratch branch,
compare the resulting tree against the pushed tree, and confirm all four
beanstalk-only prod files are byte-identical.

- [ ] **Step 2: Confirm the migration is already applied**

Task 15 must be complete. Schema leads code — never the reverse.

- [ ] **Step 3: Deploy and verify with AWS, not the watcher**

```bash
aws elasticbeanstalk describe-environments --environment-names goodloan-env5 \
  --query 'Environments[0].[HealthStatus,Status,VersionLabel]'
```

`gh run watch --exit-status` has returned 0 for a run whose deploy job failed.
Verify health and version from AWS.

- [ ] **Step 4: Check the live page**

```bash
curl -s -o /dev/null -w "%{http_code}" https://team.goodloan.ai/health/
```

Expected: `200`. Then open household 21 (Robert Boshears 158880 / Giovanna Uribe
218840) — the only delinquent two-sided household — and confirm Giovanna's open
accounts show late-payment panels while Robert's collections appear in the
person-level block.

---

## Task 17: Brief the sales floor — STOP, needs the user

Four unannounced changes reached this page in 48 hours before this one. This
adds a fifth surface: **delinquency and collections now appear on a rep-facing
page**, sourced from the credit report rather than anything a rep entered.

- [ ] **Step 1: Draft the note and give it to Zaur, do not send it**

It must say: the figures are the bureau's, not ours; a "2+" means the report
elided the rest and the true count is higher; a count of 0 means the report
carried no adverse section, not that we failed to check; and nothing here
appears in client-facing email or PDF.

---

## Self-review notes

**Spec coverage.** §2 grammars → Tasks 1-3. §3.1 soft failure → Task 4. §3.2
call site + §3.3 persist-at-pull → Task 7. §4 tables → Task 6, §4.3 idempotency
→ Task 7 Step 1, §4.4 hand migration → Task 14. §5 attach rule → Task 5. §6 UI →
Tasks 10-12. §7 retention → enforced by Task 7's replace semantics and the
absence of any client-facing template change. §8 tests → throughout; CI widening
→ Task 13.

§6's empty-state requirement → **Task 13**, added 2026-08-06 at Zaur's
instruction. It also repairs a pre-existing wrong sentence in the same markup
("Run Pre-Fi to bring this person's debts into the household view" — a pull
persists nothing; Save does).

**Ordering.** Tasks 1-5 are pure and need no database. Task 6 must precede 7.
Task 8 must precede 9. Task 9 must precede 13 (it adds `pulled_not_saved` to the
same member dict). Tasks 15-17 are gated on explicit approval.
