"""EXSTNGIMPL-391 -- "Years of repayment" printed OVER 11.5 for every client.

The cell sits in the GoodLoan row of the effective-rate comparison (book,
short book, one-pager): GoodLoan principal (newLoanAmountGoodLoan) over N years
-> total interest (interestWithGoodLoanSavingsApplied). N is the term of that
same savings-applied amortisation, termGoodLoanSavingsApplied, in months. It
was a literal 11.5 with an "OVER" in front of it -- the same number on every
client's page.

It now renders termGoodLoanSavingsApplied in whole years (the display layer's
display.years, 2026-10-21 rounding rule), with no "over" (the amortisation
returns the payoff month itself, not a lower bound), and an em dash when there
is no usable term.
"""

import os
import re

from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app.figures import with_display
from sales_app.templatetags.filters import months_as_years
from sales_app.tests.test_book_pack_credentials import Blank, context

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TEMPLATES = (
    "pdf_book.html",
    "partials/short_book/equity_tax_effective_pages.html",
    "one_pagers.html",
)

# 11.5 as a figure on the page. Not "11.5rem": pdf_book sets a font size of
# 11.5rem elsewhere, which is CSS, not a number a client reads.
_LITERAL_11_5 = re.compile(r"(?<![\d.])11\.5(?![\d]|rem)")


def _render(template, term_months):
    calculated = Blank(
        termGoodLoanSavingsApplied=term_months,
        newLoanAmountGoodLoan=500_000,
        interestWithGoodLoanSavingsApplied=200_000,
    )
    ctx = context(show_effective_rate_benefit=True)
    ctx["calculated_data"]["calculatedData"] = calculated
    with_display(ctx["calculated_data"])
    return render_to_string(template, ctx)


def _years_cell(html):
    """The figure printed immediately before the GoodLoan 'Years of repayment'.

    The GoodLoan cell is the last "Years of" on each page: the current-loan
    row comes first.
    """
    index = html.rfind("Years of")
    assert index != -1, "no 'Years of repayment' cell rendered"
    return re.sub(r"<[^>]+>", " ", html[max(0, index - 400) : index])


class MonthsAsYearsFilterTests(SimpleTestCase):
    def test_months_become_years_to_one_decimal(self):
        self.assertEqual(months_as_years(138), "11.5")
        self.assertEqual(months_as_years(141), "11.8")
        self.assertEqual(months_as_years(360), "30.0")
        self.assertEqual(months_as_years("214"), "17.8")

    def test_no_usable_term_is_a_dash_not_a_number(self):
        for value in (None, "", "abc", 0, 0.0, -1, float("nan"), float("inf")):
            with self.subTest(value=value):
                self.assertEqual(months_as_years(value), "—")

    def test_the_filter_is_registered(self):
        html = Template("{% load filters %}{{ m|months_as_years }}").render(
            Context({"m": 97})
        )
        self.assertEqual(html, "8.1")


class RenderedYearsOfRepaymentTests(SimpleTestCase):
    def test_each_document_prints_the_clients_own_term(self):
        for template in TEMPLATES:
            with self.subTest(template=template):
                cell = _years_cell(_render(template, 214))
                self.assertIn("18", cell)  # 17.8 years, whole
                self.assertNotIn("11.5", cell)
                self.assertNotIn("OVER", cell.upper())

    def test_two_clients_get_two_different_figures(self):
        for template in TEMPLATES:
            with self.subTest(template=template):
                self.assertIn("8", _years_cell(_render(template, 97)))
                self.assertIn("25", _years_cell(_render(template, 300)))

    def test_a_missing_term_renders_a_dash(self):
        for template in TEMPLATES:
            for term in (None, 0, -1):
                with self.subTest(template=template, term=term):
                    cell = _years_cell(_render(template, term))
                    self.assertIn("—", cell)
                    self.assertNotIn("11.5", cell)


class NoHardCodedTermInSourceTests(SimpleTestCase):
    def test_no_literal_11_5_remains_in_the_templates(self):
        offenders = []
        for template in TEMPLATES:
            path = os.path.join(REPO, "templates", template)
            with open(path, encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    if _LITERAL_11_5.search(line):
                        offenders.append(f"{template}:{number}")
        self.assertEqual(offenders, [])

    def test_each_template_reads_the_computed_term(self):
        for template in TEMPLATES:
            path = os.path.join(REPO, "templates", template)
            with open(path, encoding="utf-8") as handle:
                source = handle.read()
            with self.subTest(template=template):
                self.assertIn(
                    "calculated_data.display.years.termGoodLoanSavingsApplied",
                    source,
                )
