# Provenance Dot Alignment Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Put every provenance dot on a single vertical rail per column, so they stop shifting left and right as the number beside them changes length.

**Architecture:** Each figure that carries a dot is wrapped in an inline-block "slot" with a measured `min-width`. The dot keeps trailing the figure, so it lands at a constant offset from the figure's left edge — one rail per column — while the numbers' own left edge does not move. The containing cell gets `white-space: nowrap`, which is mandatory: an inline-block is an atomic inline, and the break opportunity before it is not suppressed by the word joiner already in `_provenance_dot.html`.

**Tech Stack:** Django templates, plain CSS in the page's inline `<style>` block, Django `SimpleTestCase` for a source-level markup contract test, Playwright for one-time geometry verification.

**Spec:** `docs/superpowers/specs/2026-08-21-provenance-dot-alignment-design.md`

**Before Task 1:** this work needs its own branch, and it must **not** be cut
from `main`. `origin/main` is 48 commits behind and does not contain the
provenance dots at all (`8670dcec`, `7f5e5fca`, `7053eacf` are all missing), so
every template edit below would fail to apply. `origin/beanstalk` is the branch
that deploys and has the full series.

```bash
git checkout -b fix/EXSTNGIMPL-315-dot-alignment   # from the current HEAD
```

The current HEAD is `origin/beanstalk` plus this spec and plan. Task 8 pushes
this branch and opens the PR against **`beanstalk`**, not `main`.

---

## File Structure

| File | Responsibility | Change |
|---|---|---|
| `templates/user_detail.html` | The only page with provenance dots. Holds both the inline `<style>` block and all 36 dot call sites. | Modify — add 4 CSS rules; wrap 23 figures; add `prov-line` to 9 `<p>` hosts |
| `templates/_provenance_dot.html` | The dot partial. Not restructured. | Modify — comment only, so the word joiner's "unbreakable unit" claim is not read as sufficient |
| `sales_app/tests/test_provenance_dot_alignment.py` | The regression guard: asserts which figures carry which slot, and that no slotted figure can wrap. | Create |

Only one template changes because only one template renders dots. `templates/user_detail.html` is already large, but splitting it is out of scope for this change and not proposed.

**Class names** (all four widths were measured; see the spec's "How wide the figures actually get"):

| Class | Width | Used by |
|---|---|---|
| `prov-figure` | 9.25ch | Debt table, Balance column |
| `prov-figure prov-figure--pay` | 8.25ch | Debt table, Payments column |
| `prov-figure prov-figure--wide` | 10.75ch | Property rows **and** overview card column 3 |
| `prov-figure prov-figure--card` | 9.5ch | Overview card column 5 |

`--wide` is shared by two contexts that happen to need the same width. That is intentional; do not split it into two identical classes.

**Line numbers in this plan drift as you work.** They were captured before Task 2
inserted ~49 lines of CSS, so from Task 3 onward every quoted line number in
`templates/user_detail.html` is low by roughly that amount. Each figure's field
name is unique to its line — **locate edits by field name, not by line number**,
and verify the line's content matches before changing it.

---

## Task 1: The markup-contract test harness

Establishes the test module and the census of dot call sites. This test passes immediately — it pins down *where* the dots are so later tasks can assert *what* wraps them.

**Files:**
- Create: `sales_app/tests/test_provenance_dot_alignment.py`

- [ ] **Step 1: Write the test module**

```python
"""The provenance dot must sit on one vertical rail per column.

EXSTNGIMPL-315 follow-up. These tests read the template SOURCE rather than
rendering it. The rail is a markup contract -- figure wrapped in a slot, dot
trailing it -- and a source-level check needs no database, no fixtures and none
of the managed=False tables that make a rendered user_detail expensive to set
up. It fails loudly when someone adds a new dotted money field to a railed
column without giving it a slot.

Widths and the reasoning behind them:
docs/superpowers/specs/2026-08-21-provenance-dot-alignment-design.md
"""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

TEMPLATE = Path(settings.BASE_DIR) / "templates" / "user_detail.html"

DOT_INCLUDE = re.compile(
    r'\{%\s*include\s+"_provenance_dot\.html"\s+with\s+dot=provenance\.(\w+)\s*%\}'
)
FIGURE_CLASS = re.compile(r'class="(prov-figure[^"]*)"')

# Slot classes, spelled exactly as they must appear in the template.
BAL = "prov-figure"
PAY = "prov-figure prov-figure--pay"
WIDE = "prov-figure prov-figure--wide"
CARD = "prov-figure prov-figure--card"

# Every dot on the page, in document order. A dot is railed only where two or
# more dots stack vertically in the same column and share a format; the None
# entries each have a reason recorded in the spec.
EXPECTED = [
    ("spouseName", None),
    ("estimatedAnnualSalary", None),
    ("lender", None),
    ("homeMarketValue", WIDE),
    ("propertyTaxes", WIDE),
    ("homeownersInsuranceAnnual", WIDE),
    ("mortgageCurrentRate", WIDE),
    ("installmentDebtWoStudentDebt", BAL),
    ("revolvingDebt", BAL),
    ("revolvingDebtMonthlyPayment", PAY),
    ("studentLoanBalance", BAL),
    ("studentLoanPayment", PAY),
    ("primaryMortgageBalance", BAL),
    ("primaryMortgagePayment", PAY),
    ("investmentMortgageBalance", BAL),
    ("investmentMortgagePayment", PAY),
    ("mortgageOverallBalance", BAL),
    ("mortgageMonthlyPayment", PAY),
    ("helocSecondMortgageBalance", BAL),
    ("helocSecondMortgageMonthlyPayment", PAY),
    ("totalMonthlyPayment", PAY),
    ("totalMonthlyPayment", WIDE),
    ("currentBlendedRate", None),
    ("currentYearlyTaxBenefit", CARD),
    ("newTotalPaymentGoodLoan", WIDE),
    ("leftoverPayment", None),
    ("effectiveRateWithGoodLoan", None),
    ("potentialTaxBenefitsStartingFirstYear", CARD),
    ("paymentReduction", WIDE),
    ("savingsInvestedSNP15y", None),
    ("savingsInvestedSNP20y", None),
    ("savingsInvestedSNP30y", None),
    ("mortgageHighestBalance", None),
    ("mortgageCurrentRate", None),
    ("lender", None),
    ("originalLoanDate", None),
]


def source():
    return TEMPLATE.read_text(encoding="utf-8")


def dot_sites():
    """(field, slot_class_or_None, line_prefix) for each dot, in document order.

    line_prefix is the markup between the start of the dot's line and the
    include tag -- i.e. the figure the dot annotates.
    """
    text = source()
    sites = []
    for match in DOT_INCLUDE.finditer(text):
        line_start = text.rfind("\n", 0, match.start()) + 1
        prefix = text[line_start:match.start()]
        classes = FIGURE_CLASS.findall(prefix)
        sites.append((match.group(1), classes[-1] if classes else None, prefix))
    return sites


def slot_of(field, occurrence=0):
    """The slot class on the nth dot for `field`, or None if it has no slot."""
    hits = [s for s in dot_sites() if s[0] == field]
    if len(hits) <= occurrence:
        raise AssertionError(
            f"{field!r} occurrence {occurrence} not found; "
            f"{len(hits)} occurrence(s) in the template"
        )
    return hits[occurrence][1]


class TestDotCensus(SimpleTestCase):
    """The set of dots on the page is what the plan assumed it was."""

    def test_every_dot_is_accounted_for(self):
        found = [(field, slot) for field, slot, _ in dot_sites()]
        self.assertEqual(
            len(found),
            len(EXPECTED),
            "A provenance dot was added or removed. Decide whether the new "
            "figure stacks vertically with others in its column: if it does it "
            "needs a slot, if it does not it must be listed with None and the "
            "reason recorded in the spec.",
        )

    def test_the_dots_appear_in_the_expected_order(self):
        self.assertEqual(
            [field for field, _, _ in dot_sites()],
            [field for field, _ in EXPECTED],
        )
```

- [ ] **Step 2: Run the test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment -v 2`

Expected: `OK`, 2 tests. Both assert the *current* template, so they pass before any change. If `test_the_dots_appear_in_the_expected_order` fails, the template has drifted since the spec was written — stop and reconcile `EXPECTED` with the template before continuing.

- [ ] **Step 3: Commit**

```bash
git add sales_app/tests/test_provenance_dot_alignment.py
git commit -m "test(315): pin down where every provenance dot lives"
```

---

## Task 2: The CSS

**Files:**
- Modify: `templates/user_detail.html` (inline `<style>`, after the `.prov-dot` block that ends at line 53)
- Test: `sales_app/tests/test_provenance_dot_alignment.py`

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_provenance_dot_alignment.py`:

```python
class TestSlotCss(SimpleTestCase):
    """The four measured widths, and the nowrap that keeps the dot on the line."""

    def test_each_slot_class_declares_its_measured_width(self):
        css = source()
        for selector, width in (
            (".prov-figure {", "min-width: 9.25ch;"),
            (".prov-figure--pay", "min-width: 8.25ch;"),
            (".prov-figure--wide", "min-width: 10.75ch;"),
            (".prov-figure--card", "min-width: 9.5ch;"),
        ):
            self.assertIn(selector, css)
            self.assertIn(width, css)

    def test_the_slot_is_an_inline_block(self):
        self.assertIn("display: inline-block;", source())

    def test_nowrap_covers_both_railed_table_columns(self):
        css = source()
        self.assertIn(".finance-table td:nth-child(2)", css)
        self.assertIn(".finance-table td:nth-child(3)", css)
        self.assertIn("p.prov-line", css)
        self.assertIn("white-space: nowrap;", css)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment.TestSlotCss -v 2`

Expected: FAIL — 3 failures, first is `AssertionError: '.prov-figure {' not found in ...`

- [ ] **Step 3: Add the CSS**

In `templates/user_detail.html`, insert immediately after the closing `}` of the `@supports` block (line 53, the line before `/* Custom modal styles for favorite loading */`):

```css

            /* EXSTNGIMPL-315 follow-up: the dot trails its figure, so its
               x-position tracked the figure's width and the dots zigzagged
               down a column -- 74px of travel in the Balance column. A
               fixed-width slot under the figure puts every dot on one rail
               without moving the numbers' left edge, which 7f5e5fca
               deliberately protected.

               The widths are in ch and were MEASURED, not guessed. The page
               font is Object Sans, which has NO tabular figures: '1' is 6.4px
               and '0' is 11.7px, so two 13-character values can differ by
               17px and a slot cannot be sized from a character count. There is
               deliberately no font-variant-numeric here -- it is inert with
               this font, and once the figure sits in a slot the dot's position
               no longer depends on the figure's width anyway.
               docs/superpowers/specs/2026-08-21-provenance-dot-alignment-design.md */
            .prov-figure {
                display: inline-block;
                /* 9.25ch. Debt table, Balance column. Covers 99.61% of the
                   229,064 prod rows; the widest is 10.42ch. Sized BELOW full
                   coverage on purpose: 10.5ch would rail the last 0.39% but
                   forces the table 50px wider for every client, which hands a
                   horizontal scrollbar to clients who have none today -- and
                   those 0.39% already scroll. Do not raise without
                   re-measuring the table against the 422px card at 1440px. */
                min-width: 9.25ch;
            }
            /* Payments column: widest client 8.62ch. */
            .prov-figure--pay { min-width: 8.25ch; }
            /* Property rows and overview card column 3: widest 10.63ch. These
               are not width-constrained, so they get 100% coverage. */
            .prov-figure--wide { min-width: 10.75ch; }
            /* Overview card column 5. */
            .prov-figure--card { min-width: 9.5ch; }

            /* LOAD-BEARING. .prov-figure is an inline-block, i.e. an atomic
               inline, and the boundary before an atomic inline is a break
               opportunity that the word joiner in _provenance_dot.html does
               NOT suppress. Without this the dot drops onto a line of its own
               at the cell's left edge -- measured at dot_x=18, dot_y=45 --
               which is exactly the bug the joiner was added to prevent.
               Do not remove. Safe on these two columns because they contain
               nothing but a figure and its dot; the Account column, whose
               labels must wrap, is nth-child(1) and is untouched. */
            .finance-table td:nth-child(2),
            .finance-table td:nth-child(3),
            p.prov-line {
                white-space: nowrap;
            }
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment -v 2`

Expected: `OK`, 5 tests.

- [ ] **Step 5: Commit**

```bash
git add templates/user_detail.html sales_app/tests/test_provenance_dot_alignment.py
git commit -m "style(315): add the measured slot widths for the dot rail"
```

---

## Task 3: Debt table — Balance column

Seven figures, all in `<td>` cells, all get the base `prov-figure` (9.25ch).

**Files:**
- Modify: `templates/user_detail.html:375,394,408,419,424,435,441`
- Test: `sales_app/tests/test_provenance_dot_alignment.py`

- [ ] **Step 1: Write the failing test**

Append to the test module:

```python
class TestBalanceColumnRail(SimpleTestCase):
    """Seven stacked balances share the 9.25ch rail."""

    def test_every_balance_figure_sits_in_the_base_slot(self):
        for field in (
            "installmentDebtWoStudentDebt",
            "revolvingDebt",
            "studentLoanBalance",
            "primaryMortgageBalance",
            "investmentMortgageBalance",
            "mortgageOverallBalance",
            "helocSecondMortgageBalance",
        ):
            self.assertEqual(slot_of(field), BAL, f"{field} is off the rail")
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment.TestBalanceColumnRail -v 2`

Expected: FAIL — `AssertionError: None != 'prov-figure' : installmentDebtWoStudentDebt is off the rail`

- [ ] **Step 3: Wrap the seven figures**

Each edit wraps the figure expression in `<span class="prov-figure">…</span>`, leaving the include untouched.

`templates/user_detail.html:375`
```
- <td>${{ calculated_data.financialData.installmentDebtWoStudentDebt|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.installmentDebtWoStudentDebt %}</td>
+ <td><span class="prov-figure">${{ calculated_data.financialData.installmentDebtWoStudentDebt|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.installmentDebtWoStudentDebt %}</td>
```

`templates/user_detail.html:394`
```
- <td>${{ calculated_data.financialData.revolvingDebt|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.revolvingDebt %}</td>
+ <td><span class="prov-figure">${{ calculated_data.financialData.revolvingDebt|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.revolvingDebt %}</td>
```

`templates/user_detail.html:408`
```
- <td>${{ calculated_data.financialData.studentLoanBalance|default:0|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.studentLoanBalance %}</td>
+ <td><span class="prov-figure">${{ calculated_data.financialData.studentLoanBalance|default:0|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.studentLoanBalance %}</td>
```

`templates/user_detail.html:419`
```
- <td>${{ calculated_data.financialData.primaryMortgageBalance|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.primaryMortgageBalance %}</td>
+ <td><span class="prov-figure">${{ calculated_data.financialData.primaryMortgageBalance|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.primaryMortgageBalance %}</td>
```

`templates/user_detail.html:424`
```
- <td>${{ calculated_data.financialData.investmentMortgageBalance|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.investmentMortgageBalance %}</td>
+ <td><span class="prov-figure">${{ calculated_data.financialData.investmentMortgageBalance|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.investmentMortgageBalance %}</td>
```

`templates/user_detail.html:435`
```
- <td>${{ calculated_data.financialData.mortgageOverallBalance|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.mortgageOverallBalance %}</td>
+ <td><span class="prov-figure">${{ calculated_data.financialData.mortgageOverallBalance|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.mortgageOverallBalance %}</td>
```

`templates/user_detail.html:441` — note the `{% if %}` guard: the em dash branch has no dot and stays bare.
```
- <td>{% if calculated_data.financialData.helocSecondMortgageBalance is None %}—{% else %}${{ calculated_data.financialData.helocSecondMortgageBalance|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.helocSecondMortgageBalance %}{% endif %}</td>
+ <td>{% if calculated_data.financialData.helocSecondMortgageBalance is None %}—{% else %}<span class="prov-figure">${{ calculated_data.financialData.helocSecondMortgageBalance|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.helocSecondMortgageBalance %}{% endif %}</td>
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment -v 2`

Expected: `OK`, 6 tests.

- [ ] **Step 5: Commit**

```bash
git add templates/user_detail.html sales_app/tests/test_provenance_dot_alignment.py
git commit -m "fix(315): rail the Balance column dots"
```

---

## Task 4: Debt table — Payments column

Seven figures, all `<td>`, all get `prov-figure prov-figure--pay` (8.25ch).

**Files:**
- Modify: `templates/user_detail.html:395,409,420,425,436,442,447`
- Test: `sales_app/tests/test_provenance_dot_alignment.py`

- [ ] **Step 1: Write the failing test**

Append to the test module:

```python
class TestPaymentsColumnRail(SimpleTestCase):
    """The Payments column gets its own, narrower rail.

    It is not given the Balance column's 9.25ch: its widest client is 8.62ch,
    and the extra width would both strand every dot further from its number and
    cost table width the debt table does not have to spare.
    """

    def test_every_payment_figure_sits_in_the_narrow_slot(self):
        for field in (
            "revolvingDebtMonthlyPayment",
            "studentLoanPayment",
            "primaryMortgagePayment",
            "investmentMortgagePayment",
            "mortgageMonthlyPayment",
            "helocSecondMortgageMonthlyPayment",
        ):
            self.assertEqual(slot_of(field), PAY, f"{field} is off the rail")

    def test_the_totals_row_payment_shares_the_payments_rail(self):
        # totalMonthlyPayment appears twice on the page; occurrence 0 is the
        # debt table's "Total With Mortgage" row, occurrence 1 is an overview
        # card and is handled in TestOverviewCardRails.
        self.assertEqual(slot_of("totalMonthlyPayment", 0), PAY)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment.TestPaymentsColumnRail -v 2`

Expected: FAIL — `AssertionError: None != 'prov-figure prov-figure--pay' : revolvingDebtMonthlyPayment is off the rail`

- [ ] **Step 3: Wrap the seven figures**

`templates/user_detail.html:395`
```
- <td>${{ calculated_data.financialData.revolvingDebtMonthlyPayment|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.revolvingDebtMonthlyPayment %}</td>
+ <td><span class="prov-figure prov-figure--pay">${{ calculated_data.financialData.revolvingDebtMonthlyPayment|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.revolvingDebtMonthlyPayment %}</td>
```

`templates/user_detail.html:409`
```
- <td>${{ calculated_data.financialData.studentLoanPayment|default:0|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.studentLoanPayment %}</td>
+ <td><span class="prov-figure prov-figure--pay">${{ calculated_data.financialData.studentLoanPayment|default:0|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.studentLoanPayment %}</td>
```

`templates/user_detail.html:420`
```
- <td>${{ calculated_data.financialData.primaryMortgagePayment|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.primaryMortgagePayment %}</td>
+ <td><span class="prov-figure prov-figure--pay">${{ calculated_data.financialData.primaryMortgagePayment|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.primaryMortgagePayment %}</td>
```

`templates/user_detail.html:425`
```
- <td>${{ calculated_data.financialData.investmentMortgagePayment|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.investmentMortgagePayment %}</td>
+ <td><span class="prov-figure prov-figure--pay">${{ calculated_data.financialData.investmentMortgagePayment|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.investmentMortgagePayment %}</td>
```

`templates/user_detail.html:436`
```
- <td>${{ calculated_data.financialData.mortgageMonthlyPayment|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.mortgageMonthlyPayment %}</td>
+ <td><span class="prov-figure prov-figure--pay">${{ calculated_data.financialData.mortgageMonthlyPayment|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.mortgageMonthlyPayment %}</td>
```

`templates/user_detail.html:442`
```
- <td>{% if calculated_data.financialData.helocSecondMortgageMonthlyPayment is None %}—{% else %}${{ calculated_data.financialData.helocSecondMortgageMonthlyPayment|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.helocSecondMortgageMonthlyPayment %}{% endif %}</td>
+ <td>{% if calculated_data.financialData.helocSecondMortgageMonthlyPayment is None %}—{% else %}<span class="prov-figure prov-figure--pay">${{ calculated_data.financialData.helocSecondMortgageMonthlyPayment|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.helocSecondMortgageMonthlyPayment %}{% endif %}</td>
```

`templates/user_detail.html:447`
```
- <td>${{ calculated_data.calculatedData.totalMonthlyPayment|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.totalMonthlyPayment %}</td>
+ <td><span class="prov-figure prov-figure--pay">${{ calculated_data.calculatedData.totalMonthlyPayment|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.totalMonthlyPayment %}</td>
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment -v 2`

Expected: `OK`, 8 tests.

- [ ] **Step 5: Commit**

```bash
git add templates/user_detail.html sales_app/tests/test_provenance_dot_alignment.py
git commit -m "fix(315): rail the Payments column dots"
```

---

## Task 5: Property rows

Four figures in `<p>` hosts. These need **two** changes each: the slot on the figure and `prov-line` on the `<p>`, because the `nth-child` nowrap rule only covers table cells.

`mortgageCurrentRate` is a constant 5 characters and never danced on its own, but it shares a vertical column with three money figures — joining their rail is better than sitting outside it.

**Files:**
- Modify: `templates/user_detail.html:326,334,342,350`
- Test: `sales_app/tests/test_provenance_dot_alignment.py`

- [ ] **Step 1: Write the failing test**

Append to the test module:

```python
class TestPropertyRowRail(SimpleTestCase):
    """The property card's four figures share the 10.75ch rail."""

    def test_every_property_figure_sits_in_the_wide_slot(self):
        for field in (
            "homeMarketValue",
            "propertyTaxes",
            "homeownersInsuranceAnnual",
        ):
            self.assertEqual(slot_of(field), WIDE, f"{field} is off the rail")

    def test_the_rate_joins_the_money_rail_beside_it(self):
        # Constant-width, so it never danced -- but it stacks with the three
        # money figures above it, and one rail beats a rail plus an outlier.
        self.assertEqual(slot_of("mortgageCurrentRate", 0), WIDE)

    def test_the_second_cards_rate_is_left_alone(self):
        # Occurrence 1 is in the mortgage-detail card, where the only other
        # dots are a lender name and a date. Nothing to align to.
        self.assertIsNone(slot_of("mortgageCurrentRate", 1))
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment.TestPropertyRowRail -v 2`

Expected: FAIL — `AssertionError: None != 'prov-figure prov-figure--wide' : homeMarketValue is off the rail`

- [ ] **Step 3: Wrap the four figures and mark their paragraphs**

`templates/user_detail.html:326`
```
- <p>${{ calculated_data.financialData.homeMarketValue|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.homeMarketValue %}</p>
+ <p class="prov-line"><span class="prov-figure prov-figure--wide">${{ calculated_data.financialData.homeMarketValue|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.homeMarketValue %}</p>
```

`templates/user_detail.html:334`
```
- <p>${{ calculated_data.financialData.propertyTaxes|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.propertyTaxes %}</p>
+ <p class="prov-line"><span class="prov-figure prov-figure--wide">${{ calculated_data.financialData.propertyTaxes|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.propertyTaxes %}</p>
```

`templates/user_detail.html:342`
```
- <p>${{ calculated_data.financialData.homeownersInsuranceAnnual|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.homeownersInsuranceAnnual %}</p>
+ <p class="prov-line"><span class="prov-figure prov-figure--wide">${{ calculated_data.financialData.homeownersInsuranceAnnual|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.homeownersInsuranceAnnual %}</p>
```

`templates/user_detail.html:350`
```
- <p>{{ calculated_data.financialData.mortgageCurrentRate|floatformat:2 }}%{% include "_provenance_dot.html" with dot=provenance.mortgageCurrentRate %}</p>
+ <p class="prov-line"><span class="prov-figure prov-figure--wide">{{ calculated_data.financialData.mortgageCurrentRate|floatformat:2 }}%</span>{% include "_provenance_dot.html" with dot=provenance.mortgageCurrentRate %}</p>
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment -v 2`

Expected: `OK`, 11 tests.

- [ ] **Step 5: Commit**

```bash
git add templates/user_detail.html sales_app/tests/test_provenance_dot_alignment.py
git commit -m "fix(315): rail the property row dots"
```

---

## Task 6: Overview cards

Five figures across two card columns. Column 3 (monthly payments and the reduction) takes `--wide`; column 5 (the two annual write-offs) takes `--card`. All five also need `prov-line`.

**Files:**
- Modify: `templates/user_detail.html:515,527,546,561,580`
- Test: `sales_app/tests/test_provenance_dot_alignment.py`

- [ ] **Step 1: Write the failing test**

Append to the test module:

```python
class TestOverviewCardRails(SimpleTestCase):
    """The Now / GoodLoan / Difference rows stack, so each card column rails.

    Column 3 floors at 1px rather than 0px in the browser -- that 1px is the
    Bootstrap grid, measured with the slot removed, and no slot width can
    close it.
    """

    def test_card_column_three_shares_the_wide_rail(self):
        self.assertEqual(slot_of("totalMonthlyPayment", 1), WIDE)
        self.assertEqual(slot_of("newTotalPaymentGoodLoan"), WIDE)
        self.assertEqual(slot_of("paymentReduction"), WIDE)

    def test_card_column_five_has_its_own_rail(self):
        self.assertEqual(slot_of("currentYearlyTaxBenefit"), CARD)
        self.assertEqual(slot_of("potentialTaxBenefitsStartingFirstYear"), CARD)

    def test_the_rate_cards_are_left_alone(self):
        # Column 4 holds two constant-width rates that already align.
        self.assertIsNone(slot_of("currentBlendedRate"))
        self.assertIsNone(slot_of("effectiveRateWithGoodLoan"))
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment.TestOverviewCardRails -v 2`

Expected: FAIL — `AssertionError: None != 'prov-figure prov-figure--wide'`

- [ ] **Step 3: Wrap the five figures and mark their paragraphs**

`templates/user_detail.html:515`
```
- <p class="mb-0">${{ calculated_data.calculatedData.totalMonthlyPayment|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.totalMonthlyPayment %}</p>
+ <p class="mb-0 prov-line"><span class="prov-figure prov-figure--wide">${{ calculated_data.calculatedData.totalMonthlyPayment|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.totalMonthlyPayment %}</p>
```

`templates/user_detail.html:527`
```
- <p class="mb-0">${{ calculated_data.calculatedData.currentYearlyTaxBenefit|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.currentYearlyTaxBenefit %}</p>
+ <p class="mb-0 prov-line"><span class="prov-figure prov-figure--card">${{ calculated_data.calculatedData.currentYearlyTaxBenefit|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.currentYearlyTaxBenefit %}</p>
```

`templates/user_detail.html:546`
```
- <p class="mb-0">${{ calculated_data.calculatedData.newTotalPaymentGoodLoan|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.newTotalPaymentGoodLoan %}</p>
+ <p class="mb-0 prov-line"><span class="prov-figure prov-figure--wide">${{ calculated_data.calculatedData.newTotalPaymentGoodLoan|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.newTotalPaymentGoodLoan %}</p>
```

`templates/user_detail.html:561`
```
- <p class="mb-0">${{ calculated_data.calculatedData.potentialTaxBenefitsStartingFirstYear|floatformat:2|intcomma }}{% include "_provenance_dot.html" with dot=provenance.potentialTaxBenefitsStartingFirstYear %}</p>
+ <p class="mb-0 prov-line"><span class="prov-figure prov-figure--card">${{ calculated_data.calculatedData.potentialTaxBenefitsStartingFirstYear|floatformat:2|intcomma }}</span>{% include "_provenance_dot.html" with dot=provenance.potentialTaxBenefitsStartingFirstYear %}</p>
```

`templates/user_detail.html:580`
```
- <p class="mb-0">${{ calculated_data.calculatedData.paymentReduction|floatformat:2 }}{% include "_provenance_dot.html" with dot=provenance.paymentReduction %}</p>
+ <p class="mb-0 prov-line"><span class="prov-figure prov-figure--wide">${{ calculated_data.calculatedData.paymentReduction|floatformat:2 }}</span>{% include "_provenance_dot.html" with dot=provenance.paymentReduction %}</p>
```

Note `paymentReduction` has no `intcomma` — that is pre-existing and deliberately left alone; changing number formatting is not in scope.

- [ ] **Step 4: Run the test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment -v 2`

Expected: `OK`, 14 tests.

- [ ] **Step 5: Commit**

```bash
git add templates/user_detail.html sales_app/tests/test_provenance_dot_alignment.py
git commit -m "fix(315): rail the overview card dots"
```

---

## Task 7: Lock the exclusions and the wrap guard

The 13 unrailed dots are a deliberate decision, not an oversight. This task makes that explicit so a future reader does not "finish the job", and guards the two things that silently break the rail.

**Files:**
- Modify: `templates/_provenance_dot.html:12-16` (comment only)
- Test: `sales_app/tests/test_provenance_dot_alignment.py`

- [ ] **Step 1: Write the failing test**

Append to the test module:

```python
class TestDeliberateExclusions(SimpleTestCase):
    """Thirteen dots are deliberately left trailing. Each has a reason."""

    def test_free_text_figures_have_no_rail(self):
        # A lender name, a spouse name and a date have no common width.
        self.assertIsNone(slot_of("spouseName"))
        self.assertIsNone(slot_of("lender", 0))
        self.assertIsNone(slot_of("lender", 1))
        self.assertIsNone(slot_of("originalLoanDate"))

    def test_lone_figures_have_nothing_to_align_with(self):
        # estimatedAnnualSalary is the only dotted figure in its block;
        # mortgageHighestBalance the only dotted MONEY figure in its card.
        self.assertIsNone(slot_of("estimatedAnnualSalary"))
        self.assertIsNone(slot_of("mortgageHighestBalance"))

    def test_the_leftover_payment_sentence_is_not_torn_open(self):
        # Renders mid-sentence: "+ $1,234.00 * leftover debt (LTV limited)".
        self.assertIsNone(slot_of("leftoverPayment"))

    def test_the_snp_projections_cannot_dance(self):
        # Three <td>s in ONE row. Dancing is a vertical-scanning problem.
        for field in (
            "savingsInvestedSNP15y",
            "savingsInvestedSNP20y",
            "savingsInvestedSNP30y",
        ):
            self.assertIsNone(slot_of(field), f"{field} does not need a rail")


class TestNothingSlottedCanWrap(SimpleTestCase):
    """A slotted figure outside the debt table must carry prov-line.

    The nth-child rule covers the two table columns. Everything else relies on
    prov-line, and without it the dot drops to a line of its own.
    """

    def test_every_slotted_paragraph_is_marked(self):
        for field, slot, prefix in dot_sites():
            if slot is None or "<td" in prefix:
                continue
            self.assertIn(
                "prov-line",
                prefix,
                f"{field} has a slot but its <p> is missing prov-line, so the "
                f"dot can wrap onto its own line",
            )


class TestExpectedTableIsTheTruth(SimpleTestCase):
    """One assertion covering all 36 sites at once.

    The per-context tests above read better when one fails; this one catches a
    site that no per-context test happens to name. It lives here rather than in
    Task 1 because it cannot pass until every context has been wrapped.
    """

    def test_every_site_matches_the_expected_table(self):
        self.assertEqual([(field, slot) for field, slot, _ in dot_sites()], EXPECTED)


class TestWordJoinerSurvives(SimpleTestCase):
    """The joiner still protects the 13 unslotted sites."""

    def test_the_partial_still_emits_the_word_joiner(self):
        partial = (
            Path(settings.BASE_DIR) / "templates" / "_provenance_dot.html"
        ).read_text(encoding="utf-8")
        self.assertIn("&#8288;", partial)

    def test_the_partial_points_at_the_nowrap_rule(self):
        partial = (
            Path(settings.BASE_DIR) / "templates" / "_provenance_dot.html"
        ).read_text(encoding="utf-8")
        self.assertIn("white-space: nowrap", partial)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment -v 2`

Expected: FAIL — one failure, `test_the_partial_points_at_the_nowrap_rule`: `AssertionError: 'white-space: nowrap' not found in ...`. Every other test in the new classes passes, because the exclusions, `prov-line` and the full `EXPECTED` table are already correct from Tasks 3–6.

If `test_every_site_matches_the_expected_table` also fails, a slot was missed or mistyped in Tasks 3–6; its diff names the exact site.

- [ ] **Step 3: Correct the partial's comment**

In `templates/_provenance_dot.html`, replace the word-joiner paragraph (lines 12–16):

```
- The &#8288; (word joiner) is load-bearing. The dot is an atomic inline, and
- a browser may break the line between the figure and it even with no space
- in the markup -- in the narrow Balance/Payments columns that dropped the
- dot onto a line of its own, under the number it belongs to. The joiner
- makes figure+dot one unbreakable unit. Do not remove it.
+ The &#8288; (word joiner) is load-bearing. The dot is an atomic inline, and
+ a browser may break the line between the figure and it even with no space
+ in the markup -- in the narrow Balance/Payments columns that dropped the
+ dot onto a line of its own, under the number it belongs to. Do not remove it.
+
+ The joiner is NOT sufficient on its own where the figure is wrapped in a
+ .prov-figure slot (EXSTNGIMPL-315 follow-up). A slot is an inline-block,
+ i.e. an atomic inline, and the break opportunity before an atomic inline
+ survives the joiner -- measured, the dot landed at the cell's left edge one
+ line down. Those sites are held on the line by `white-space: nowrap` in
+ user_detail.html instead. The joiner covers the 13 sites that have no slot.
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment -v 2`

Expected: `OK`, 22 tests.

- [ ] **Step 5: Commit**

```bash
git add templates/_provenance_dot.html sales_app/tests/test_provenance_dot_alignment.py
git commit -m "test(315): lock the deliberate exclusions and the wrap guard"
```

---

## Task 8: Browser geometry verification

The markup test proves the slots are *present*. It cannot prove they *work* — that needs a browser. Run once, record the numbers on the PR, do not commit the harness.

**Files:**
- Create (temporary, deleted in Step 6): `_verify_rails.py`

- [ ] **Step 1: Start the server with static files served**

```bash
DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<test-db-password>' DB_HOST=127.0.0.1 DB_PORT=5433 \
DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres DB_PASSWORD_FOR_AUTH='<test-db-password>' \
./.venv/Scripts/python.exe manage.py runserver 127.0.0.1:8000 --noreload --insecure --settings=sales_app.local_settings
```

`--insecure` is **mandatory**. Without it `styles.css` 404s (DEBUG=False does not serve static, and `staticfiles/` is gitignored), the page renders with only Bootstrap from the CDN, and every measurement is wrong while looking entirely plausible. This cost four measurement passes during design.

- [ ] **Step 2: Verify the stylesheet is actually being served**

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/static/css/styles.css
```

Expected: `200`. **If this prints 404, stop.** Nothing measured after a 404 here means anything.

- [ ] **Step 3: Mint a session**

```bash
cat > _mint.py <<'PY'
import os, django
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sales_app.local_settings")
django.setup()
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.conf import settings
u = get_user_model().objects.using("for_auth").get(username="dotshot")
s = SessionStore()
s["_auth_user_id"] = str(u.pk)
s["_auth_user_backend"] = settings.AUTHENTICATION_BACKENDS[0]
s["_auth_user_hash"] = u.get_session_auth_hash()
from django_otp.plugins.otp_totp.models import TOTPDevice
d = TOTPDevice.objects.using("for_auth").filter(user=u, confirmed=True).first()
if d:
    s["otp_device_id"] = f"{d.__class__.__module__}.{d.__class__.__name__}/{d.pk}"
s.save()
print("SESSION:", s.session_key)
PY
DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<test-db-password>' DB_HOST=127.0.0.1 DB_PORT=5433 \
DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres DB_PASSWORD_FOR_AUTH='<test-db-password>' \
./.venv/Scripts/python.exe _mint.py
```

Expected: `SESSION: <32-char key>`. If the user `dotshot` does not exist, create a superuser and a confirmed TOTP device first, or substitute an existing username.

- [ ] **Step 4: Write the verification script**

Paste the session key into `SESSION` below.

```python
# _verify_rails.py -- one-time geometry check, not committed.
from playwright.sync_api import sync_playwright

CHROME = (r"C:\Users\mamma\AppData\Local\ms-playwright"
          r"\chromium-1228\chrome-win64\chrome.exe")
URL = "http://127.0.0.1:8000/user/154/"
SESSION = "PASTE_KEY_HERE"

# Values spanning each column's measured prod range, chosen to include the
# wide-digit worst case ('0' is 11.7px, '1' is 6.4px -- the font has no
# tabular figures, so digit choice matters more than digit count).
BAL = ["$0.00", "$8,900.00", "$450,000.00", "$1,250,000.00", "$8,000,000.00"]
PAY = ["$0.00", "$450.00", "$3,600.00", "$90,000.00", "$800,000.00"]

JS = r"""
window.__set = function (bals, pays) {
    const seen = {1: 0, 2: 0};
    document.querySelectorAll('.finance-table tbody tr').forEach(tr => {
        const tds = [...tr.querySelectorAll('td')];
        if (tds.length < 3) return;
        [1, 2].forEach(ci => {
            const td = tds[ci];
            const fig = td.querySelector('.prov-figure');
            const pool = ci === 1 ? bals : pays;
            if (!fig) return;
            fig.textContent = pool[seen[ci]++ % pool.length];
        });
    });
};
window.__rail = function (sel) {
    const xs = [], drops = [];
    document.querySelectorAll(sel).forEach(host => {
        const dot = host.querySelector('.prov-dot');
        const fig = host.querySelector('.prov-figure');
        if (!dot || !fig) return;
        const d = dot.getBoundingClientRect(), f = fig.getBoundingClientRect();
        xs.push(d.left);
        // A wrap moves the dot a full line below the figure. Compare CENTRES:
        // the dot is a 7px box baseline-aligned in a ~19px line, so its TOP is
        // always ~10px below the figure's top even on the same line.
        drops.push(Math.abs((d.top + d.height / 2) - (f.top + f.height / 2)) > 8);
    });
    return {
        n: xs.length,
        spread: xs.length ? Math.round((Math.max(...xs) - Math.min(...xs)) * 10) / 10 : 0,
        wrapped: drops.filter(Boolean).length,
    };
};
window.__table = function () {
    const t = document.querySelector('.finance-table');
    const box = t.closest('div[style*="overflow-x"]') || t.parentElement;
    return {w: Math.round(t.getBoundingClientRect().width), avail: box.clientWidth};
};
"installed";
"""

GROUPS = [
    ("Balance column", ".finance-table tbody tr td:nth-child(2)"),
    ("Payments column", ".finance-table tbody tr td:nth-child(3)"),
    ("Property + cards", "p.prov-line"),
]

with sync_playwright() as p:
    b = p.chromium.launch(executable_path=CHROME)
    c = b.new_context()
    c.add_cookies([{"name": "sessionid", "value": SESSION,
                    "domain": "127.0.0.1", "path": "/"}])
    pg = c.new_page()
    for vw in (1200, 1440):
        pg.set_viewport_size({"width": vw, "height": 1400})
        pg.goto(URL, wait_until="networkidle")
        assert pg.evaluate("!!document.querySelector('.prov-figure')"), "no slots rendered"
        pg.evaluate(JS)
        pg.evaluate("a => window.__set(a[0], a[1])", [BAL, PAY])
        t = pg.evaluate("window.__table()")
        print(f"=== {vw}px === table={t['w']}px avail={t['avail']}px "
              f"scrollbar={t['w'] > t['avail']}")
        for name, sel in GROUPS:
            r = pg.evaluate("s => window.__rail(s)", sel)
            print(f"    {name:<18} n={r['n']:>2} spread={r['spread']:>5}px "
                  f"wrapped={r['wrapped']}")
        pg.locator(".finance-table").screenshot(path=f"_rail_{vw}.png")
    b.close()
```

- [ ] **Step 5: Run it and check against the design measurements**

Run: `./.venv/Scripts/python.exe _verify_rails.py`

Expected, at **both** viewports:
- `Balance column` — `spread` ≤ 15px, `wrapped=0`. It is not 0px: the slot is deliberately sized for 99.61% of clients, and the test values include the wide-digit worst case that falls in the other 0.39%. Compare against 74.2px before the change.
- `Payments column` — `spread=0.0px`, `wrapped=0`
- `Property + cards` — `spread` reflects three different rails measured together, so it will be large and is **not** meaningful as a single number; what matters is `wrapped=0`. Confirm the rails themselves from the screenshots.
- At 1440px, `table` ≈ 416px against `avail` 422px → `scrollbar=False` for a narrow-value client. **If `scrollbar=True` at 1440px with narrow values, the slot is too wide — stop and re-measure before shipping.**

Open `_rail_1200.png` and `_rail_1440.png` and confirm by eye that every dot sits beside its number, not beneath it. A metric alone is not enough here: during design a wrapped-dot layout reported a perfect `0px` spread, because the dots were all aligned — on the line below.

- [ ] **Step 6: Clean up**

```bash
rm -f _verify_rails.py _mint.py _rail_1200.png _rail_1440.png
```

Stop the server (Ctrl-C, or `pkill -f "manage.py runserver"`).

- [ ] **Step 7: Full test run and push**

```bash
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_provenance_dot_alignment sales_app.tests.test_provenance -v 2
```

Expected: `OK`. `test_provenance` is included because it covers the same partial; it must not regress.

Do **not** run `manage.py test sales_app` — the full suite never finishes (`test_database` hangs on an unguarded amortization loop; pre-existing).

Never run `black` on this repo — it produces a 4,148-line phantom diff.

```bash
git push -u origin fix/EXSTNGIMPL-315-dot-alignment
```

Then open a PR against **`beanstalk`**, quoting the before/after spreads from Step 5.

---

## Notes for the reviewer

- **Deploys come from `beanstalk`, not `main`.** This branch is cut from `beanstalk` and the PR targets `beanstalk`. `main` is 48 commits behind and does not contain the dots.
- **No migration, no Python logic change.** This is one template and one test file.
- **The one judgment call worth re-examining** is the 9.25ch Balance slot. It leaves 0.39% of clients with a ~15px residual instead of a perfect rail, in exchange for not giving every other client a horizontal scrollbar. The full trade-off table is in the spec under "The trade-off in the debt table". If the business would rather have the perfect rail, change `min-width: 9.25ch` to `10.5ch` and `--pay` to `9.25ch`, and expect the debt table to scroll horizontally at 1440px for everyone.
- **A visible inconsistency ships with this change:** in the property card, Lender's dot sits ~50px right of the rail the four figures below it now share, because a lender name has no common width to align to. This is a stated cost, and it is more noticeable now that its neighbours line up.
