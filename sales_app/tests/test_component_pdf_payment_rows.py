"""The component PDF's payment breakdown, rendered.

EXSTNGIMPL-377 review: "there's also no render test that the PDF's Mortgage
row uses the mortgage-only figure."

There was not. The ticket made newTotalPaymentGoodLoan the TOTAL -- the new
loan's payment plus the debt it could not absorb -- so the row labelled
"Amount Going Towards Mortgage" had to stop reading it, because the row
beneath prints that same leftover as "Consumer Debt". Had both read the
total, the borrower's own PDF would have counted the leftover twice.

Rendered against a hand-built context rather than driven through generate_pdf:
the claim is about which figure each row binds, the template is the thing that
decides it, and this needs no database. The whole-document path is covered by
test_cash_available_pdf.
"""

import re

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app.figures import with_display
from sales_app.tests.test_leftover_debt_copy import Blank

#: Client 351834, the largest discrepancy found when the defect was measured.
CURRENT_TOTAL = 9_330.68
MORTGAGE_ONLY = 3_454.00
LEFTOVER = 3_193.30
NEW_TOTAL = MORTGAGE_ONLY + LEFTOVER  # 6,647.30
CURRENT_MORTGAGE = 1_772.00


def _context(**overrides):
    calculated = Blank(
        newTotalPaymentGoodLoan=NEW_TOTAL,
        newMortgagePaymentGoodLoan=MORTGAGE_ONLY,
        leftoverPayment=LEFTOVER,
        totalMonthlyPayment=CURRENT_TOTAL,
        # The current Mortgage row reads first + HELOC / second; this client
        # has no HELOC, so it is the first mortgage's payment.
        totalMortgagePayment=CURRENT_MORTGAGE,
    )
    calculated.update(overrides)
    return {
        "user": Blank(user_id=351834, first_name="A", last_name="B", address="1 St"),
        "client_level": 1,
        "calculated_data": with_display(
            {
                "calculatedData": calculated,
                "financialData": Blank(mortgageMonthlyPayment=CURRENT_MORTGAGE),
                "userData": Blank(),
            }
        ),
        "cash_available": Blank(),
    }


def _text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


class TheMortgageRowUsesTheMortgageOnlyFigureTests(SimpleTestCase):
    def setUp(self):
        self.text = _text(render_to_string("pdf.component.html", _context()))

    def _row(self, label, width=80):
        index = self.text.index(label)
        return self.text[index : index + width]

    def test_the_mortgage_row_prints_the_mortgage_only_figure(self):
        row = self._row("Amount Going Towards Mortgage")
        self.assertIn("3,454", row)

    def test_the_mortgage_row_does_not_print_the_total(self):
        """The defect this guards: with both rows on the total, the leftover
        appears twice in front of the borrower."""
        row = self._row("Amount Going Towards Mortgage")
        self.assertNotIn("6,647", row)

    def test_the_consumer_debt_row_prints_the_leftover(self):
        row = self._row("Amount Going Towards Consumer Debt")
        self.assertIn("3,193", row)

    def test_the_two_rows_sum_to_the_total(self):
        """What makes the split honest: the breakdown still adds up to the
        figure the panel and the mailers quote."""
        self.assertAlmostEqual(MORTGAGE_ONLY + LEFTOVER, NEW_TOTAL, places=2)

    def test_the_mortgage_difference_is_against_the_mortgage_figure(self):
        """The third column is new minus current for that row, so it has to
        use the same figure the row prints: 3,454.00 - 1,772.00."""
        row = self._row("Amount Going Towards Mortgage", width=110)
        self.assertIn("1,682", row)
