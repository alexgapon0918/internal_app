"""EXSTNGIMPL-288 -- the book's financing figures come from the client.

Zaur closed EXSTNGIMPL-313 with "Calc issue is fixed and deployed. 288 and 299
can start", and named what is and is not derivable. This module covers the two
consequences for the book's cash-flow pages.

    new loan      derivable, and was not being derived. cashflow_summary read
                  it from an authored sample constant, so a real portfolio
                  printed an em dash on page 7 -- and the sample printed
                  $675,000 there while pages 3 and 10 printed $1,120,000 for
                  the same properties.

    portfolio     NOT derivable. Zaur, 2026-09-08: "Per-property taxes,
    PITIA         insurance and the HOA amount are still missing. Needed for
                  PITIA." PropertyEntry stores has_hoa as a boolean and has no
                  tax or insurance column, so the loan payment is the only
                  term we hold.
"""

from decimal import Decimal

from django.test import SimpleTestCase

from sales_app import dscr_book
from sales_app.dscr_book import (
    aggregate,
    cash_available_summary,
    cashflow_summary,
)

PRIMARY = {
    "address": "1 Main St",
    "estimated_value": Decimal("400000"),
    "estimated_equity": Decimal("150000"),
    "open_loan_balance": Decimal("250000"),
    "open_loan_payment": Decimal("1400"),
    "monthly_rent": None,
    "owner_names": "",
    "property_type": "Single Family",
    "is_primary": True,
}
RENTAL = {
    "address": "2 Oak Ave",
    "estimated_value": Decimal("300000"),
    "estimated_equity": Decimal("120000"),
    "open_loan_balance": Decimal("180000"),
    "open_loan_payment": Decimal("1100"),
    "monthly_rent": Decimal("2200"),
    "owner_names": "HOLDINGS LLC",
    "property_type": "Single Family",
    "is_primary": False,
}


def _portfolio(*rows):
    return aggregate([dict(r) for r in (rows or (PRIMARY, RENTAL))])


class TheBookQuotesOneLoanTests(SimpleTestCase):
    """Page 7 says "the $X loan clears in ...". Pages 3 and 10 say what the
    cash-out against that loan pays off. They are the same loan.
    """

    def test_the_two_pages_agree_on_a_portfolio(self):
        portfolio = _portfolio()
        self.assertEqual(
            cashflow_summary(portfolio, {})["new_loan_amount"],
            cash_available_summary(portfolio, {})["new_loan"],
        )

    def test_a_real_portfolio_gets_a_real_loan_amount(self):
        """It was None for every real client: the figure existed only in the
        sample constant, so page 7 printed an em dash."""
        amount = cashflow_summary(_portfolio(), {})["new_loan_amount"]
        self.assertIsNotNone(amount)
        self.assertGreater(amount, 0)

    def test_it_is_the_cash_out_ltv_against_the_investment_value(self):
        """One rental at $300,000, 80% cash-out LTV."""
        self.assertEqual(
            cashflow_summary(_portfolio(), {})["new_loan_amount"],
            Decimal("300000") * dscr_book.DSCR_CASH_OUT_LTV,
        )

    def test_the_primary_residence_is_not_borrowed_against(self):
        """A DSCR cash-out is against the rentals. Including the home would
        inflate the loan by its whole value."""
        with_home = cashflow_summary(_portfolio(PRIMARY, RENTAL), {})
        rental_only = cashflow_summary(_portfolio(RENTAL), {})
        self.assertEqual(
            with_home["new_loan_amount"], rental_only["new_loan_amount"]
        )

    def test_a_real_portfolio_reports_no_pitia(self):
        summary = cashflow_summary(_portfolio(), {})
        self.assertIsNone(summary["pitia_current"])
        self.assertIsNone(summary["pitia_new"])

    def test_the_absence_is_carried_down_the_column(self):
        """Not silently defaulted to zero, which would print a cash flow that
        looks banked."""
        summary = cashflow_summary(
            _portfolio(), {"totalNonMortgagePayment": 900}
        )
        self.assertIsNone(summary["properties_clearing"])
        self.assertIsNone(summary["cash_flow_today"])
        self.assertIsNone(summary["cash_flow_new"])
        self.assertIsNone(summary["cash_flow_delta"])

    def test_no_per_property_tax_or_insurance_column_exists(self):
        """The test that should start failing when the data lands -- at which
        point PITIA becomes computable and this module should grow a real
        derivation."""
        from sales_app.models import PropertyEntry

        fields = {f.name for f in PropertyEntry._meta.get_fields()}
        self.assertNotIn("property_taxes", fields)
        self.assertNotIn("insurance", fields)
        self.assertNotIn("hoa_amount", fields)
        # What we do have is only whether an HOA exists, not what it costs.
        self.assertIn("has_hoa", fields)

    def test_rent_and_doors_come_from_the_portfolio(self):
        summary = cashflow_summary(_portfolio(), {})
        self.assertEqual(summary["gross_rent"], Decimal("2200"))
        self.assertEqual(summary["door_count"], 1)

    def test_the_primary_residence_is_not_a_door(self):
        """Its rent is None and it is not let."""
        self.assertEqual(cashflow_summary(_portfolio(), {})["door_count"], 1)

    def test_consumer_payment_comes_from_the_calculation_engine(self):
        summary = cashflow_summary(
            _portfolio(), {"totalNonMortgagePayment": 1881}
        )
        self.assertEqual(summary["consumer_payment"], Decimal("1881"))

