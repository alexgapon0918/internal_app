"""Level 4 prices a fixed home-equity loan BEHIND the first mortgage.

Salvador set the product on 2026-10-15: a fixed home-equity loan at 12% with
no LLPAs, a standard 30-year term, an 80% cap and 6% closing costs. It is sold
two ways -- refinancing an existing HELOC or second mortgage, and as a new
loan against equity to pay off consumer debt -- and both are the same
arithmetic: the first mortgage stays, and the new loan pays off everything
else.

Before this, level 4 was a label. It was sized like a cash-out refinance:
first mortgage, HELOC and cards all rolled into one loan at a 100% cap, priced
at the 6.75% fallback because base_rates had no heloc row.

Every engine test below runs the shared FHA-file fixture (test_fha_loan_amount)
as level 4:

    home value          1,000,000
    first mortgage        302,898   payment 2,381 at 3.10%
    consumer debt         292,511 aggregate (cards, installment, auto)

so the 80% cap leaves 800,000 - 302,898 = 497,102 of room for the new loan.
"""

from contextlib import contextmanager
from unittest.mock import patch

from django.test import SimpleTestCase

from sales_app.client_types import (
    HOME_EQUITY_MAX_CLTV,
    LEVEL_CONVENTIONAL,
    LEVEL_HELOC,
    is_home_equity_level,
    max_ltv_cap_for_level,
)
from sales_app.services import (
    CLOSING_COST_ADJUSTMENT_HOME_EQUITY,
    UserFinancialStatus,
    additional_cash_available,
    calculate_payment_without_escrow,
    home_equity_loan_amount,
    senior_lien_balance,
)
from sales_app.tests.test_fha_loan_amount import HOME_VALUE, _FakeFhaRow, _fha_data

HEL_RATE = 0.12
FIRST_MORTGAGE = 302_898.0
FIRST_MORTGAGE_PAYMENT = 2_381.0


@contextmanager
def _mocked_db(fha_row=None, base_rate=HEL_RATE):
    with patch("sales_app.services.FinancialMetrics") as mock_fm:
        mock_fm.objects.filter.return_value.values_list.return_value.order_by.return_value = []
        with patch("sales_app.services.FhaCalculation") as mock_fha:
            mock_fha.objects.filter.return_value.first.return_value = fha_row
            with patch(
                "sales_app.services.soft_pull_heloc_totals_from_entries",
                return_value=None,
            ), patch(
                "sales_app.services.property_estimated_value", return_value=None
            ), patch(
                "sales_app.services.get_base_rate", return_value=base_rate
            ), patch(
                "sales_app.services.get_cpi_data_for_year", return_value={}
            ):
                yield


def _priced(level=LEVEL_HELOC, home_value=None, fha_row=None, base_rate=HEL_RATE, **kwargs):
    data = _fha_data()
    data[50] = level
    if home_value is not None:
        data[15] = home_value
    with _mocked_db(fha_row=fha_row, base_rate=base_rate):
        return UserFinancialStatus(data, **kwargs)


class ProductRulesTests(SimpleTestCase):
    def test_level_4_is_the_home_equity_loan(self):
        self.assertTrue(is_home_equity_level(LEVEL_HELOC))
        self.assertTrue(is_home_equity_level("4"))
        for level in (1, 2, 3, 5, 6, 7, 8, None, ""):
            self.assertFalse(is_home_equity_level(level))

    def test_cap_is_80_percent(self):
        self.assertEqual(max_ltv_cap_for_level(LEVEL_HELOC), 0.8)
        self.assertEqual(HOME_EQUITY_MAX_CLTV, 0.8)

    def test_closing_costs_are_6_percent(self):
        self.assertEqual(CLOSING_COST_ADJUSTMENT_HOME_EQUITY, 1.06)


class HomeEquityLoanAmountTests(SimpleTestCase):
    def test_under_the_cap_the_loan_is_payoff_plus_6_percent(self):
        loan, closing, leftover = home_equity_loan_amount(
            payoff=100_000, first_mortgage_balance=200_000, home_value=500_000, max_cltv=0.8
        )
        self.assertAlmostEqual(loan, 106_000, places=2)
        self.assertAlmostEqual(closing, 6_000, places=2)
        self.assertEqual(leftover, 0.0)

    def test_the_cap_is_combined_with_the_first_mortgage(self):
        """Room is 80% x 500,000 - 300,000 = 100,000, not 400,000."""
        loan, closing, leftover = home_equity_loan_amount(
            payoff=300_000, first_mortgage_balance=300_000, home_value=500_000, max_cltv=0.8
        )
        funded = 100_000 / 1.06
        self.assertAlmostEqual(loan, 100_000, places=2)
        self.assertAlmostEqual(closing, 100_000 - funded, places=2)
        # Closing costs are charged only on money lent, so the leftover is the
        # payoff the loan did not reach -- no 6% uplift on it.
        self.assertAlmostEqual(leftover, 300_000 - funded, places=2)

    def test_no_room_means_no_loan(self):
        loan, closing, leftover = home_equity_loan_amount(
            payoff=50_000, first_mortgage_balance=450_000, home_value=500_000, max_cltv=0.8
        )
        self.assertEqual((loan, closing), (0.0, 0.0))
        self.assertAlmostEqual(leftover, 50_000, places=2)


class CashAvailableTests(SimpleTestCase):
    def test_subtracts_the_senior_lien(self):
        self.assertEqual(
            additional_cash_available(
                500_000, 100_000, max_ltv_cap=0.8, senior_lien_balance=250_000
            ),
            50_000.0,
        )

    def test_unchanged_without_a_senior_lien(self):
        self.assertEqual(
            additional_cash_available(500_000, 100_000, max_ltv_cap=0.8), 300_000.0
        )

    def test_senior_lien_is_the_subject_first_mortgage_for_level_4_only(self):
        fd = {
            "level": LEVEL_HELOC,
            "mortgageHighestBalance": 250_000,
            "mortgageOverallBalance": 400_000,
        }
        self.assertEqual(senior_lien_balance(fd), 250_000)
        self.assertEqual(senior_lien_balance({**fd, "level": LEVEL_CONVENTIONAL}), 0.0)


class EngineKeepsTheFirstMortgageTests(SimpleTestCase):
    def setUp(self):
        self.ufs = _priced()

    def test_loan_pays_off_everything_except_the_first_mortgage(self):
        ufs = self.ufs
        payoff = float(ufs.total_current_balance) - FIRST_MORTGAGE
        self.assertAlmostEqual(ufs.payoff_balance, payoff, places=2)
        self.assertAlmostEqual(ufs.new_loan_amount, payoff * 1.06, places=2)
        self.assertAlmostEqual(ufs.estimated_closing_cost, payoff * 0.06, places=2)
        self.assertEqual(ufs.leftover_debt, 0.0)

    def test_rate_is_a_flat_12_percent_with_no_llpas(self):
        # The fixture's 651 FICO would add 0.25% through calculate_new_rate.
        self.assertEqual(self.ufs.new_rate_goodloan, HEL_RATE)

    def test_payment_is_30_year_amortizing_with_no_escrow(self):
        ufs = self.ufs
        expected = calculate_payment_without_escrow(
            annual_interest_rate=HEL_RATE,
            loan_amount=ufs.new_loan_amount,
            total_periods=360,
        )
        self.assertAlmostEqual(ufs.new_payment_without_escrow, expected, places=2)
        self.assertAlmostEqual(ufs.total_new_payment_with_escrow, expected, places=2)
        self.assertEqual(ufs.monthly_escrow, 0.0)

    def test_new_outlay_keeps_the_first_mortgage_payment(self):
        ufs = self.ufs
        self.assertAlmostEqual(
            ufs.total_new_liability_payment,
            FIRST_MORTGAGE_PAYMENT + ufs.new_payment_without_escrow,
            places=2,
        )
        self.assertAlmostEqual(
            ufs.monthly_savings_without_taxes,
            ufs.total_monthly_payment - ufs.total_new_liability_payment,
            places=2,
        )

    def test_ltv_is_combined(self):
        ufs = self.ufs
        self.assertAlmostEqual(
            ufs.new_ltv, (FIRST_MORTGAGE + ufs.new_loan_amount) / HOME_VALUE, places=6
        )

    def test_cash_available_is_measured_behind_the_first_mortgage(self):
        ufs = self.ufs
        self.assertAlmostEqual(
            ufs.additional_cash_available,
            0.8 * HOME_VALUE - FIRST_MORTGAGE - ufs.new_loan_amount,
            places=2,
        )

    def test_no_deferred_payments_and_no_invented_tax_savings(self):
        ufs = self.ufs
        self.assertEqual(ufs.two_deferred_payment, 0.0)
        self.assertEqual(ufs.cash_benefit_deferred_payment_5escrows, 0.0)
        self.assertEqual(ufs.monthly_tax_savings_delta, 0.0)
        self.assertEqual(ufs.yearly_tax_benefit_difference, 0.0)

    def test_blended_rate_excludes_the_kept_first_mortgage(self):
        """Blending in a 3.10% first mortgage would drag the comparison down."""
        conventional = _priced(level=LEVEL_CONVENTIONAL)
        self.assertGreater(self.ufs.blended_rate, conventional.blended_rate)

    def test_output_flags_the_product(self):
        ufs = self.ufs
        out = ufs.to_dict()
        calc = out.get("calculatedData", out)
        self.assertTrue(calc["isHomeEquityLoan"])
        self.assertEqual(calc["keptMortgagePayment"], FIRST_MORTGAGE_PAYMENT)
        self.assertEqual(calc["seniorLienBalance"], FIRST_MORTGAGE)


class EngineCapTests(SimpleTestCase):
    def test_cap_leaves_the_unfunded_payoff_owed(self):
        """At a 500,000 home the room is 400,000 - 302,898 = 97,102."""
        ufs = _priced(home_value=500_000)
        room = 0.8 * 500_000 - FIRST_MORTGAGE
        funded = room / 1.06
        self.assertAlmostEqual(ufs.new_loan_amount, room, places=2)
        self.assertAlmostEqual(ufs.leftover_debt, ufs.payoff_balance - funded, places=2)
        self.assertAlmostEqual(
            ufs.leftover_payment,
            ufs.payoff_payment * ufs.leftover_debt / ufs.payoff_balance,
            places=2,
        )
        self.assertAlmostEqual(
            ufs.total_new_liability_payment,
            FIRST_MORTGAGE_PAYMENT + ufs.new_payment_without_escrow + ufs.leftover_payment,
            places=2,
        )
        self.assertAlmostEqual(ufs.new_ltv, 0.8, places=6)

    def test_unfunded_cash_request_is_not_debt(self):
        """Debt is funded first; cash the cap cannot reach is simply not lent."""
        ufs = _priced(requested_cash_out=500_000)
        self.assertAlmostEqual(ufs.new_loan_amount, 0.8 * HOME_VALUE - FIRST_MORTGAGE, places=2)
        self.assertEqual(ufs.leftover_debt, 0.0)


class FhaOverlayTests(SimpleTestCase):
    def test_an_fha_row_does_not_reprice_or_resize_the_loan(self):
        row = _FakeFhaRow(new_offered_loan_amount=520_437.57, fha_limit=400_000.0)
        with_row = _priced(fha_row=row)
        without_row = _priced()
        self.assertIsNone(with_row.fha_details)
        self.assertEqual(with_row.fha_ufmip, 0.0)
        self.assertAlmostEqual(
            with_row.new_loan_amount, without_row.new_loan_amount, places=2
        )
        self.assertEqual(with_row.new_rate_goodloan, HEL_RATE)


class OtherLevelsUnchangedTests(SimpleTestCase):
    def test_conventional_still_refinances_the_first_mortgage(self):
        ufs = _priced(level=LEVEL_CONVENTIONAL, base_rate=0.07375)
        self.assertFalse(ufs.is_home_equity_loan)
        self.assertEqual(ufs.senior_lien_balance, 0.0)
        self.assertGreater(ufs.new_loan_amount, float(ufs.total_current_balance))
        self.assertAlmostEqual(
            ufs.new_ltv, ufs.new_loan_amount / HOME_VALUE, places=6
        )
