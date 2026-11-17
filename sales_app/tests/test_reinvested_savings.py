"""A client who saves no cash has nothing to reinvest.

"Remaining term with reinvestment of monthly savings" amortises the new loan
with the monthly savings as an extra payment. That extra payment was
max(monthly_savings_with_taxes, 0), and monthly_savings_with_taxes is the cash
savings PLUS the monthly tax-deduction delta. When the new rate is higher than
the old one, the delta is positive (more deductible interest), so it could
outweigh negative cash savings.

Jeffrey Brooks, offer 129240 (4299 Maclaren Ct): $4,855.00 today vs
$5,114.66 proposed, i.e. -$259.66 a month. His mortgage goes from 2.75% to
7.75% on $370,883, a tax delta of +$370.88, so the page reinvested +$111.22 a
month and quoted 328 months (27.3 years) on a 30-year loan. It also put the
reinvested effective rate (7.05%) below the 7.75% note rate.

The rule: the tax delta is added on top of real cash savings, never in place of
it. Zero or negative cash savings reinvests nothing.
"""

from unittest.mock import patch

from django.test import TestCase

from sales_app.services import calculate_total_interest_and_months_with_extra_payments
from sales_app.tests.test_services import (
    _level2_combined_data_list,
    _mock_user_financial_status_db_dependencies,
)

# Small enough that this fixture's ~$165 tax delta flips it positive: the
# Brooks shape (-$259.66 cash, +$111.22 after tax) on the shared fixture.
NEGATIVE_CASH = -50.0


def _status(cash_savings):
    from sales_app.services import UserFinancialStatus

    data = _level2_combined_data_list()
    with _mock_user_financial_status_db_dependencies(), patch(
        "sales_app.services.monthly_savings_without_taxes",
        return_value=cash_savings,
    ):
        return UserFinancialStatus(data)


class NoCashSavingsReinvestsNothingTests(TestCase):
    def test_the_fixture_has_a_positive_tax_delta(self):
        """2.80% today, 5.75% base rate: the case that hid the bug."""
        status = _status(NEGATIVE_CASH)
        self.assertGreater(status.monthly_tax_savings_delta, 0)
        self.assertGreater(status.monthly_savings_with_taxes, 0)

    def test_negative_cash_savings_keeps_the_full_term(self):
        status = _status(NEGATIVE_CASH)
        self.assertEqual(status.reinvested_monthly_savings, 0)
        self.assertEqual(status.term_when_savings_applied, 360)

    def test_zero_cash_savings_keeps_the_full_term(self):
        status = _status(0.0)
        self.assertEqual(status.reinvested_monthly_savings, 0)
        self.assertEqual(status.term_when_savings_applied, 360)

    def test_negative_cash_savings_earns_no_term_reduction(self):
        status = _status(NEGATIVE_CASH)
        self.assertEqual(status.term_reduction_with_savings_to_30years_term, 0)

    def test_the_extra_payment_scenarios_start_from_zero(self):
        """+$500 means $500, not $500 plus the tax delta."""
        status = _status(NEGATIVE_CASH)
        _, expected = calculate_total_interest_and_months_with_extra_payments(
            annual_interest_rate=status.new_rate_goodloan,
            loan_amount=status.new_loan_amount,
            total_periods=360,
            extra_payment=500,
        )
        self.assertEqual(status.term_when_savings_applied_plus_500, expected)


class RealCashSavingsStillIncludeTheTaxDeltaTests(TestCase):
    def test_positive_cash_savings_reinvest_cash_plus_tax_delta(self):
        status = _status(100.0)
        self.assertAlmostEqual(
            status.reinvested_monthly_savings,
            100.0 + status.monthly_tax_savings_delta,
        )
        self.assertLess(status.term_when_savings_applied, 360)
