# coverage to add
import logging
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, SimpleTestCase

from sales_app.models import CPIData, BaseRate
from sales_app.forms import ChangeBaseRateForm
from sales_app.services import (
    calculate_effective_monthly_rate,
    calculate_payment_without_escrow,
    calculate_total_interest_and_months_with_extra_payments,
    amortization_milestones_by_principal,
    calculate_home_equity_created_monthly,
    date_difference_in_months,
    calculate_loan_term_for_specific_savings,
    how_many_days_one_dollar_saves,
    additional_cash_available,
    calculate_total_cash_available,
    each_day_reduction_saves_money,
    find_mortgage_interest_over_the_term,
    months_ago,
    calculate_age_when_debt_paid,
    calculate_the_remaining_term,
    new_loan_amount,
    proportional_leftover_payment,
    CLOSING_COST_ADJUSTMENT_CASH_OUT,
    projected_balance,
    monthly_tax_savings,
    total_monthly_savings_with_tax,

    calculate_cash_and_term_for_specific_savings,
    LEVEL_MAPPING,
    LEVEL_FHA,
    split_revolving,
    find_heloc_interest_over_30_years,
    find_credit_card_interest_30_years,
    find_total_interest_paid,
    DEFAULT_HELOC_RATE,
    fha_new_monthly_payment,
    get_base_rate,
    UserFinancialStatus,
    calculate_ltv,
)


logger = logging.basicConfig(level=logging.INFO)


class TestCalculateEffectiveMonthlyRate(TestCase):
    """
    Unit tests for the calculate_effective_monthly_rate function.

    The tests cover various scenarios including standard cases, zero interest,
    high interest, short-term loans, different tolerances, and edge cases with
    very high or low principal.
    """

    def test_standard_case(self):
        total_interest = 100000.0
        principal = 200000.0
        periods = 360
        result = calculate_effective_monthly_rate(total_interest, principal, periods)
        expected_rate = 0.002423460507998243  # Calculated accurately
        self.assertAlmostEqual(result, expected_rate, places=9)

    def test_zero_interest(self):
        total_interest = 0.0
        principal = 200000.0
        periods = 360
        expected_rate = 0.0
        result = calculate_effective_monthly_rate(total_interest, principal, periods)
        self.assertAlmostEqual(result, expected_rate, places=9)

    def test_high_interest(self):
        total_interest = 500000.0
        principal = 200000.0
        periods = 360
        result = calculate_effective_monthly_rate(total_interest, principal, periods)
        expected_rate = 0.009385542696691118  # Calculated accurately
        self.assertAlmostEqual(result, expected_rate, places=9)

    def test_short_term(self):
        total_interest = 50000.0
        principal = 200000.0
        periods = 60
        result = calculate_effective_monthly_rate(total_interest, principal, periods)
        expected_rate = 0.00762860280519817  # Calculated accurately
        self.assertAlmostEqual(result, expected_rate, places=9)

    def test_high_tolerance(self):
        total_interest = 100000.0
        principal = 200000.0
        periods = 360
        tolerance = 1e-3
        result = calculate_effective_monthly_rate(
            total_interest, principal, periods, tolerance
        )
        expected_rate = 0.0024234652519226074  # Calculated accurately
        self.assertAlmostEqual(result, expected_rate, places=3)

    def test_low_tolerance(self):
        total_interest = 100000.0
        principal = 200000.0
        periods = 360
        tolerance = 1e-9
        result = calculate_effective_monthly_rate(
            total_interest, principal, periods, tolerance
        )
        expected_rate = 0.0024234605117499086  # Calculated accurately
        self.assertAlmostEqual(result, expected_rate, places=9)

    def test_very_high_principal(self):
        total_interest = 100000.0
        principal = 100000000
        periods = 360
        result = calculate_effective_monthly_rate(total_interest, principal, periods)
        expected_rate = 0.0000055383  # Example value, needs accurate calculation
        self.assertAlmostEqual(result, expected_rate, places=9)

    def test_very_low_principal(self):
        total_interest = 100000.0
        principal = 1.0
        periods = 360
        result = calculate_effective_monthly_rate(total_interest, principal, periods)
        expected_rate = 1.0  # Example value, needs accurate calculation
        self.assertAlmostEqual(result, expected_rate, places=9)

    def test_negative_principal(self):
        total_interest = 100000.0
        principal = -200000.0
        periods = 360
        result = calculate_effective_monthly_rate(total_interest, principal, periods)
        self.assertEqual(result, -1)

    def test_negative_interest(self):
        total_interest = -100000.0
        principal = 200000.0
        periods = 360
        result = calculate_effective_monthly_rate(total_interest, principal, periods)
        self.assertEqual(result, -1)

    def test_zero_principal(self):
        total_interest = 100000.0
        principal = 0.0
        periods = 360
        result = calculate_effective_monthly_rate(total_interest, principal, periods)
        self.assertEqual(result, -1)

    def test_zero_periods(self):
        total_interest = 100000.0
        principal = 200000.0
        periods = 0
        result = calculate_effective_monthly_rate(total_interest, principal, periods)
        self.assertEqual(result, -1)

    def test_one_period(self):
        total_interest = 1000.0
        principal = 10000.0
        periods = 1
        result = calculate_effective_monthly_rate(total_interest, principal, periods)
        expected_rate = 0.1  # Example value, needs accurate calculation
        self.assertAlmostEqual(result, expected_rate, places=9)

    def test_proven_case1(self):
        total_interest = 446474
        principal = 330914
        periods = 360
        result = calculate_effective_monthly_rate(total_interest, principal, periods)
        expected_rate = 0.0056746  # Calculated accurately
        self.assertAlmostEqual(result, expected_rate, places=6)

    def test_proven_case2(self):
        total_interest = 630824
        principal = 568984
        periods = 360
        result = calculate_effective_monthly_rate(total_interest, principal, periods)
        expected_rate = 0.0048201477  # Calculated accurately
        self.assertAlmostEqual(result, expected_rate, places=9)


class TestCalculatePaymentWithoutEscrow(TestCase):
    """
    Unit tests for the calculate_payment_without_escrow function.

    The tests cover various scenarios including varied interest rates,
    negative and zero loan amounts, extreme periods, different payment
    frequencies, future value impacts, and payment timing effects.
    """

    def test_varied_interest_rates(self):
        low_rate = calculate_payment_without_escrow(
            annual_interest_rate=0.065, loan_amount=277199.52
        )
        self.assertAlmostEqual(low_rate, 1752.0895271959873)

    def test_robert_frazier_interest_rates(self):
        low_rate = calculate_payment_without_escrow(
            annual_interest_rate=0.0766, loan_amount=713000
        )
        self.assertAlmostEqual(low_rate, 5063.747354484733)

    def test_varied_interest_rates2(self):
        low_rate = calculate_payment_without_escrow(
            annual_interest_rate=0.0999, loan_amount=999999
        )
        self.assertAlmostEqual(low_rate, 8768.318167276)

    def test_negative_loan_amounts(self):
        # Expecting a ValueError when the loan amount is negative
        with self.assertRaises(ValueError):
            calculate_payment_without_escrow(
                annual_interest_rate=0.05, loan_amount=-100000
            )

    def test_zero_loan_amounts(self):
        # Expecting a ValueError when the loan amount is zero
        with self.assertRaises(ValueError):
            calculate_payment_without_escrow(annual_interest_rate=0.05, loan_amount=0)

    def test_extreme_periods_short(self):
        short_term = calculate_payment_without_escrow(
            annual_interest_rate=0.05, loan_amount=100000, total_periods=12
        )

        self.assertAlmostEqual(short_term, 8560.748178846747)

    def test_extreme_periods_long(self):
        long_term = calculate_payment_without_escrow(
            annual_interest_rate=0.05, loan_amount=100000, total_periods=720
        )

        self.assertAlmostEqual(long_term, 438.64189986067055)

    def test_different_payment_frequencies(self):
        monthly = calculate_payment_without_escrow(
            annual_interest_rate=0.05, loan_amount=100000, periods_per_year=12
        )
        annually = calculate_payment_without_escrow(
            annual_interest_rate=0.05, loan_amount=100000, periods_per_year=1
        )
        self.assertNotEqual(monthly, annually)

    def test_future_value_impacts(self):
        normal = calculate_payment_without_escrow(
            annual_interest_rate=0.05, loan_amount=100000, future_value=10000
        )
        negative_future = calculate_payment_without_escrow(
            annual_interest_rate=0.05, loan_amount=100000, future_value=-10000
        )
        self.assertNotEqual(normal, negative_future)

    def test_zero_periods(self):
        result = calculate_payment_without_escrow(
            annual_interest_rate=0.05, loan_amount=100000, total_periods=0
        )
        expected = calculate_payment_without_escrow(
            annual_interest_rate=0.05, loan_amount=100000, total_periods=360
        )
        self.assertAlmostEqual(result, expected, places=2)

    def test_payment_timing_effects(self):
        beginning = calculate_payment_without_escrow(
            annual_interest_rate=0.05, loan_amount=100000, payment_timing=1
        )
        end = calculate_payment_without_escrow(
            annual_interest_rate=0.05, loan_amount=100000, payment_timing=0
        )
        self.assertNotEqual(beginning, end)

    def test_large_scale_loans(self):
        small_loan = calculate_payment_without_escrow(
            annual_interest_rate=0.05, loan_amount=1000
        )
        large_loan = calculate_payment_without_escrow(
            annual_interest_rate=0.05, loan_amount=1000000
        )
        self.assertNotEqual(small_loan, large_loan)

    def test_zero_rate_is_loan_spread_over_term(self):
        """Audit D13: $300k at 0% over 360 months is $833.33 a month, not -$833.33."""
        payment = calculate_payment_without_escrow(
            annual_interest_rate=0, loan_amount=300000, total_periods=360
        )
        self.assertAlmostEqual(payment, 833.3333333, places=6)

    def test_zero_rate_matches_the_formula_as_the_rate_goes_to_zero(self):
        """The 0% shortcut is the limit of the formula, so a tiny rate is next to it."""
        zero = calculate_payment_without_escrow(
            annual_interest_rate=0, loan_amount=300000, total_periods=360
        )
        tiny = calculate_payment_without_escrow(
            annual_interest_rate=1e-6, loan_amount=300000, total_periods=360
        )
        self.assertAlmostEqual(zero, tiny, places=1)
        self.assertGreater(tiny, zero)

    def test_zero_rate_with_future_value_keeps_the_formula_sign(self):
        payment = calculate_payment_without_escrow(
            annual_interest_rate=0, loan_amount=100000, total_periods=100, future_value=-10000
        )
        self.assertAlmostEqual(payment, 900.0, places=6)


class TestLoanCalculations(TestCase):
    """
    Unit tests for the calculate_total_interest_and_months_with_extra_payments function.

    ISA-05: interest accrues on the balance actually owed. Every expected value
    here was computed independently of the loop, from the closed-form annuity
    formulas at 50-digit Decimal precision:

        n     = ceil(-ln(1 - r*B/P) / ln(1 + r))         P = payment + extra
        B_k   = B(1+r)^k - P((1+r)^k - 1)/r              balance after k months
        total = (n - 1)P + B_(n-1)(1 + r) - B            interest paid

    The values these replace (80490.24 / 245 months for the first case) were
    the old loop's own output, charging interest on the scheduled balance --
    the one with no extra payments -- and so pinned the bug in place.
    """

    def _run(self, rate, loan, periods, extra):
        return calculate_total_interest_and_months_with_extra_payments(
            annual_interest_rate=rate,
            loan_amount=loan,
            total_periods=periods,
            extra_payment=extra,
        )

    def test_normal_values(self):
        """$100,000 at 5% over 360 with $200 extra: 201 months, $47,708.25."""
        total_interest, months = self._run(0.05, 100000, 360, 200)
        self.assertAlmostEqual(total_interest, 47708.25, places=2)
        self.assertEqual(months, 201)

    def test_400k_at_6_75_with_500_extra(self):
        """$400,000 at 6.75% over 360 with $500 extra: 232 months, $316,459.24."""
        total_interest, months = self._run(0.0675, 400000, 360, 500)
        self.assertAlmostEqual(total_interest, 316459.24, places=2)
        self.assertEqual(months, 232)

    def test_400k_at_6_75_without_extra_pays_off_on_schedule(self):
        """No extra payment: exactly the term, never a phantom 361st month."""
        total_interest, months = self._run(0.0675, 400000, 360, 0)
        self.assertAlmostEqual(total_interest, 533981.26, places=2)
        self.assertEqual(months, 360)

    def test_zero_loan_amount(self):
        total_interest, months = self._run(0.05, 0, 360, 200)
        self.assertEqual(total_interest, 0)
        self.assertEqual(months, 0)

    def test_zero_interest_rate(self):
        """$100,000 / ($277.78 + $300) = 173.08 months -> 174."""
        total_interest, months = self._run(0.0, 100000, 360, 300)
        self.assertEqual(total_interest, 0)
        self.assertEqual(months, 174)

    def test_zero_interest_rate_without_extra_is_the_term(self):
        """$36,000 at 0% over 360: 360 months."""
        total_interest, months = self._run(0.0, 36000, 360, 0)
        self.assertEqual(total_interest, 0)
        self.assertEqual(months, 360)

    def test_zero_interest_rate_does_not_bankers_round(self):
        """$36,100 over 361 is exactly 361 months; round(361.5) gave 362."""
        _, months = self._run(0.0, 36100, 361, 0)
        self.assertEqual(months, 361)

    def test_zero_interest_rate_absorbs_float_noise(self):
        """100000 / (100000 / 360) is 360.00000000000006 in floats -- not 361."""
        _, months = self._run(0.0, 100000, 360, 0)
        self.assertEqual(months, 360)

    def test_zero_extra_payment(self):
        total_interest, months = self._run(0.05, 100000, 360, 0)
        self.assertAlmostEqual(total_interest, 93255.78, places=2)
        self.assertEqual(months, 360)

    def test_extra_payment_larger_than_payment(self):
        total_interest, months = self._run(0.05, 100000, 360, 10000)
        self.assertAlmostEqual(total_interest, 2247.90, places=2)
        self.assertEqual(months, 10)

    def test_negative_values(self):
        for kwargs in (
            {"rate": -0.05, "loan": 100000, "periods": 360, "extra": 200},
            {"rate": 0.05, "loan": -100000, "periods": 360, "extra": 200},
            {"rate": 0.05, "loan": 100000, "periods": -360, "extra": 200},
            {"rate": 0.05, "loan": 100000, "periods": 360, "extra": -200},
        ):
            with self.subTest(**kwargs):
                self.assertEqual(self._run(**kwargs), (-1, -1))

    def test_very_low_interest_rate(self):
        total_interest, months = self._run(0.0001, 100000, 360, 200)
        self.assertAlmostEqual(total_interest, 87.65, places=2)
        self.assertEqual(months, 210)

    def test_very_high_interest_rate(self):
        total_interest, months = self._run(0.99, 100000, 360, 200)
        self.assertAlmostEqual(total_interest, 299102.27, places=2)
        self.assertEqual(months, 48)

    def test_large_extra_payment(self):
        total_interest, months = self._run(0.05, 100000, 360, 95000)
        self.assertAlmostEqual(total_interest, 437.00, places=2)
        self.assertEqual(months, 2)

    def test_extra_payment_never_lengthens_the_payoff(self):
        """More extra money, never a later payoff or more interest."""
        previous = (float("inf"), 361)
        for extra in (0, 1, 50, 200, 500, 1000, 5000):
            with self.subTest(extra=extra):
                interest, months = self._run(0.0675, 400000, 360, extra)
                self.assertLessEqual(months, previous[1])
                self.assertLessEqual(interest, previous[0])
                previous = (interest, months)

    def test_a_payment_that_cannot_retire_the_loan_stops_at_the_cap(self):
        """The loop is bounded by the term; past it the -1 sentinel comes back.

        A payment that only just beats the interest would take decades past the
        term. The old loop had no bound -- with a payment at or below the
        interest it never ended, which is what hung test_database.
        """
        interest_only = 400000 * 0.0675 / 12
        for payment in (interest_only, interest_only + 1):
            with self.subTest(payment=payment), patch(
                "sales_app.services.calculate_payment_without_escrow",
                return_value=payment,
            ):
                self.assertEqual(self._run(0.0675, 400000, 360, 0), (-1, -1))

    def test_a_zero_term_is_capped_at_the_default_term(self):
        """total_periods=0 sizes the payment over 360 months; the cap follows."""
        self.assertEqual(
            self._run(0.0675, 400000, 0, 0), self._run(0.0675, 400000, 360, 0)
        )


class TestAmortizationMilestonesByPrincipal(SimpleTestCase):
    """ISA-05: the milestone loop had the same scheduled-balance bug."""

    def _milestones(self, extra, **kwargs):
        payment = calculate_payment_without_escrow(
            annual_interest_rate=0.0675, loan_amount=400000, total_periods=360
        )
        return amortization_milestones_by_principal(
            principal=400000,
            annual_rate_decimal=0.0675,
            monthly_payment=payment,
            extra_payment=extra,
            **kwargs,
        )

    def test_payoff_month_with_extra_matches_the_amortization(self):
        """$400k / 6.75% / +$500: paid off in month 232, as in TestLoanCalculations."""
        result = self._milestones(500)
        self.assertEqual(result["milestones"]["paidOff"]["month"], 232)
        self.assertEqual(result["termUsed"], 232)
        self.assertEqual(result["balancesAtSegments"]["afterFinalThird"], 0.0)

    def test_payoff_month_without_extra_is_the_term(self):
        result = self._milestones(0)
        self.assertEqual(result["milestones"]["paidOff"]["month"], 360)

    def test_segments_add_up_to_the_payoff(self):
        durations = self._milestones(500)["durations"]
        self.assertEqual(
            durations["firstThirdMonths"]
            + durations["secondThirdMonths"]
            + durations["finalThirdMonths"],
            durations["overallMonths"],
        )

    def test_the_loop_stops_at_its_cap(self):
        """A payoff beyond max_months_cap is reported as not reached."""
        result = self._milestones(500, max_months_cap=100)
        self.assertIsNone(result["milestones"]["paidOff"]["month"])
        self.assertIsNone(result["termUsed"])


class TestCalculateHomeEquityCreatedMonthly(TestCase):
    """
    Unit tests for the calculate_home_equity_created_monthly function.

    These tests cover various scenarios to ensure correct functionality:
    - Standard case with typical loan amount and term.
    - Case with additional savings applied each month.
    - Edge cases with zero loan amount or term.
    - Edge cases with negative loan amount, term, or savings applied.
    - Case with very large values for loan amount, term, and savings applied.
    - Large loan short term
    """

    def test_standard_case(self):
        result = calculate_home_equity_created_monthly(
            loan_amount=120000, remaining_term=120
        )
        self.assertAlmostEqual(result, 1000)

    def test_with_savings_applied(self):
        result = calculate_home_equity_created_monthly(
            loan_amount=120000, remaining_term=120, savings_applied=200
        )
        self.assertAlmostEqual(result, 800)

    def test_zero_loan_amount(self):
        result = calculate_home_equity_created_monthly(
            loan_amount=0, remaining_term=120
        )
        self.assertEqual(result, -1)

    def test_zero_term(self):
        with self.assertRaises(ZeroDivisionError):
            calculate_home_equity_created_monthly(loan_amount=120000, remaining_term=0)

    def test_negative_loan_amount(self):
        result = calculate_home_equity_created_monthly(
            loan_amount=-120000, remaining_term=120
        )
        self.assertEqual(result, -1)

    def test_negative_term(self):
        result = calculate_home_equity_created_monthly(
            loan_amount=120000, remaining_term=-120
        )
        self.assertEqual(result, -1)

    def test_negative_savings_applied(self):
        result = calculate_home_equity_created_monthly(
            loan_amount=120000, remaining_term=120, savings_applied=-200
        )
        self.assertEqual(result, -1)

    def test_large_values(self):
        result = calculate_home_equity_created_monthly(
            loan_amount=1e12, remaining_term=360, savings_applied=1e6
        )
        self.assertAlmostEqual(result, 2776777777.7777777)

    def test_large_loan_short_term(self):
        result = calculate_home_equity_created_monthly(
            loan_amount=1e7, remaining_term=12
        )
        self.assertAlmostEqual(result, 833333.33, places=2)


class TestDateDifferenceInMonths(TestCase):
    """
    Unit tests for the date_difference_in_months function.
    These tests cover various scenarios to ensure correct functionality:
    - Standard case with a past date.
    - Case with today's date.
    - Edge case with a future date.
    - Case with date at the start of the month.
    - Case with date at the end of the month.
    - Case with leap year dates.
    """

    def setUp(self):
        # Fixed current date for testing
        self.fixed_today = datetime(year=2024, month=6, day=17)

    @patch("sales_app.services.datetime")
    def test_standard_past_date(self, mock_datetime):
        # Mock datetime.today() to return self.fixed_today
        mock_datetime.today.return_value = self.fixed_today
        mock_datetime.strptime = datetime.strptime  # Ensure strptime works correctly

        date_str = "20220101"
        expected_months = (self.fixed_today.year - 2022) * 12 + (
            self.fixed_today.month - 1
        )  # 2*12 +5 =29
        result = date_difference_in_months(date_str)
        self.assertEqual(result, expected_months)  # Expected: 29

    @patch("sales_app.services.datetime")
    def test_today_date(self, mock_datetime):
        mock_datetime.today.return_value = self.fixed_today
        mock_datetime.strptime = datetime.strptime

        date_str = self.fixed_today.strftime("%Y%m%d")  # "20240617"
        expected_months = 0
        result = date_difference_in_months(date_str)
        self.assertEqual(result, expected_months)  # Expected: 0

    @patch("sales_app.services.datetime")
    def test_start_of_month(self, mock_datetime):
        mock_datetime.today.return_value = self.fixed_today
        mock_datetime.strptime = datetime.strptime

        date_str = "20240601"  # June 1, 2024
        expected_months = (self.fixed_today.year - 2024) * 12 + (
            self.fixed_today.month - 6
        )  # 0 +0 =0
        result = date_difference_in_months(date_str)
        self.assertEqual(result, expected_months)  # Expected: 0

    @patch("sales_app.services.datetime")
    def test_end_of_month(self, mock_datetime):
        mock_datetime.today.return_value = self.fixed_today
        mock_datetime.strptime = datetime.strptime

        date_str = "20240531"  # May 31, 2024
        expected_months = (self.fixed_today.year - 2024) * 12 + (
            self.fixed_today.month - 5
        )  # 0 +1 =1
        result = date_difference_in_months(date_str)
        self.assertEqual(result, expected_months)  # Expected: 1

    @patch("sales_app.services.datetime")
    def test_leap_year_date(self, mock_datetime):
        mock_datetime.today.return_value = self.fixed_today
        mock_datetime.strptime = datetime.strptime

        date_str = "20200229"  # February 29, 2020 (leap year)
        expected_months = (self.fixed_today.year - 2020) * 12 + (
            self.fixed_today.month - 2
        )  # 4*12 +4=52
        result = date_difference_in_months(date_str)
        self.assertEqual(result, expected_months)  # Expected: 52

    @patch("sales_app.services.datetime")
    def test_year_end_date(self, mock_datetime):
        mock_datetime.today.return_value = self.fixed_today
        mock_datetime.strptime = datetime.strptime

        date_str = "20221231"  # December 31, 2022
        expected_months = (self.fixed_today.year - 2022) * 12 + (
            self.fixed_today.month - 12
        )  # 2*12 + (-6)=18
        self.assertEqual(
            date_difference_in_months(date_str), expected_months
        )  # Expected: 18


class TestCalculateLoanTerm(TestCase):
    """
    This class contains unit tests for the `calculate_loan_term_for_savings` function.
    The function calculates the loan term required to achieve savings on the
    monthly payment compared to a provided current total payment.
    """

    def test_achievable_payment(self):
        """Tests if the function returns the loan term for an achievable payment."""
        mortgage_rate = 0.065  # 6.5% annual interest
        loan_amount = 367756.48
        yearly_property_taxes = 2238
        current_total_payment = 4492  # Desired monthly payment

        expected_term = 120  # Expected term in months (20 years)

        actual_term = calculate_loan_term_for_specific_savings(
            mortgage_rate, loan_amount, yearly_property_taxes, current_total_payment
        )

        self.assertEqual(
            actual_term, expected_term, msg="Term not calculated correctly"
        )

    def test_achievable_payment2(self):
        """Tests if the function returns the loan term for an achievable payment."""
        mortgage_rate = 0.07  # 7% annual interest
        loan_amount = 650497.12
        yearly_property_taxes = 6611
        current_total_payment = 7302  # Desired monthly payment

        expected_term = 147  # Expected term in months

        actual_term = calculate_loan_term_for_specific_savings(
            mortgage_rate,
            loan_amount,
            yearly_property_taxes,
            current_total_payment,
        )

        self.assertEqual(
            actual_term, expected_term, msg="Term not calculated correctly"
        )

    def test_not_achievable_payment(self):
        """Tests if the function returns 'not achievable' for an unachievable payment."""
        mortgage_rate = 0.05  # 5% annual interest
        loan_amount = 100000
        yearly_property_taxes = 2000
        current_total_payment = 400  # Unreasonably low desired monthly payment

        expected_result = -1

        actual_result = calculate_loan_term_for_specific_savings(
            mortgage_rate, loan_amount, yearly_property_taxes, current_total_payment
        )

        self.assertEqual(
            actual_result, expected_result, msg="Incorrect result for low payment"
        )

    def test_zero_current_payment(self):
        """Tests if the function handles zero desired total payment."""
        mortgage_rate = 0.05  # 5% annual interest
        loan_amount = 100000
        yearly_property_taxes = 2000
        current_total_payment = 0
        result = calculate_loan_term_for_specific_savings(
            mortgage_rate, loan_amount, yearly_property_taxes, current_total_payment
        )
        self.assertEqual(result, -1)

    def test_negative_parameters(self):
        """Tests if the function handles negative input values by returning -1 (no crash)."""
        mortgage_rate = -0.05  # Negative interest rate
        loan_amount = -100000  # Negative loan amount
        yearly_property_taxes = -2000  # Negative property taxes
        current_total_payment = 800

        # Invalid/negative loan_amount (or other invalid combos) yield -1, not ValueError
        for param in [mortgage_rate, loan_amount, yearly_property_taxes]:
            result = calculate_loan_term_for_specific_savings(
                param, loan_amount, yearly_property_taxes, current_total_payment
            )
            self.assertEqual(result, -1, msg=f"Expected -1 for invalid param {param}")

    def test_max_loop_iterations(self):
        """Tests if the function reaches the maximum loop iterations."""
        mortgage_rate = 0.01  # Very low interest rate
        loan_amount = 1000
        yearly_property_taxes = 100
        current_total_payment = 10  # Very low desired monthly payment

        actual_result = calculate_loan_term_for_specific_savings(
            mortgage_rate, loan_amount, yearly_property_taxes, current_total_payment
        )

        self.assertEqual(actual_result, -1, msg="Should not find within limit")

    def test_zero_property_taxes(self):
        """Tests if the function handles zero yearly property taxes."""
        mortgage_rate = 0.05  # 5% annual interest
        loan_amount = 100000
        yearly_property_taxes = 0
        current_total_payment = 800

        expected_term = calculate_loan_term_for_specific_savings(
            mortgage_rate, loan_amount, yearly_property_taxes, current_total_payment
        )

        # Since escrow amount is 0, any term above the
        # minimum for the desired payment should work
        self.assertGreater(expected_term, b=0, msg="Term should be greater than zero")

    def test_large_loan_amount(self):
        """Tests if the function handles a large loan amount."""
        mortgage_rate = 0.07  # 7% annual interest
        loan_amount = 500000
        yearly_property_taxes = 5000
        current_total_payment = 3000

        expected_term = calculate_loan_term_for_specific_savings(
            mortgage_rate, loan_amount, yearly_property_taxes, current_total_payment
        )

        self.assertEqual(expected_term, -1, msg="Term should be greater than zero")

    def test_achievable_savings(self):
        """Tests if the function returns the loan term for achievable savings."""
        mortgage_rate = 0.065  # 6.5% annual interest
        loan_amount = 565986.72
        yearly_property_taxes = 7182.00
        current_total_payment = 4868  # Current total monthly payment
        desired_savings = 20  # Desired monthly savings

        expected_term = 252  # Expected term in months

        actual_term = calculate_loan_term_for_specific_savings(
            mortgage_rate,
            loan_amount,
            yearly_property_taxes,
            current_total_payment,
            desired_savings,
        )

        self.assertEqual(
            actual_term, expected_term, msg="Term not calculated correctly"
        )

    def test_exact_savings(self):
        """Tests if the function returns the loan term for exact desired savings."""
        mortgage_rate = 0.05  # 5% annual interest
        loan_amount = 100000
        yearly_property_taxes = 2000
        current_total_payment = 800  # Current total monthly payment
        desired_savings = 0  # Exact desired savings (no additional savings)

        expected_term = calculate_loan_term_for_specific_savings(
            mortgage_rate,
            loan_amount,
            yearly_property_taxes,
            current_total_payment,
            desired_savings,
        )

        # We don't expect a specific term for exact savings, just a valid term
        self.assertGreater(expected_term, b=0, msg="Term should be greater than zero")

    def test_not_achievable_savings(self):
        """Tests if the function returns -1 for unachievable savings."""
        mortgage_rate = 0.05  # 5% annual interest
        loan_amount = 100000
        yearly_property_taxes = 2000
        current_total_payment = 800  # Current total monthly payment
        desired_savings = 200  # Unreasonably high desired savings

        expected_result = -1

        actual_result = calculate_loan_term_for_specific_savings(
            mortgage_rate,
            loan_amount,
            yearly_property_taxes,
            current_total_payment,
            desired_savings,
        )

        self.assertEqual(
            actual_result, expected_result, msg="Incorrect result for high savings"
        )

    def test_zero_current_payment2(self):
        """Tests if the function handles zero current payment (raises ValueError)."""
        mortgage_rate = 0.05  # 5% annual interest
        loan_amount = 100000
        yearly_property_taxes = 2000
        current_total_payment = 0
        desired_savings = 50
        result = calculate_loan_term_for_specific_savings(
            mortgage_rate,
            loan_amount,
            yearly_property_taxes,
            current_total_payment,
            desired_savings,
        )
        self.assertEqual(result, -1)


class TestHowMuchOneDollarSaves(TestCase):
    """This class contains unit tests for the `how_much_one_dollar_saves` function.
    The function calculates the amount of days one dollar saves when put into paying
    off the loan."""

    def test_typical_case(self):
        """Test with typical values for min_term and max_savings."""
        result = how_many_days_one_dollar_saves(180, 10000)
        self.assertAlmostEqual(result, 0.54, places=2)

    def test_min_term_zero(self):
        """Test when the minimum term is zero."""
        result = how_many_days_one_dollar_saves(0, 10000)
        self.assertAlmostEqual(result, 1.08, places=2)

    def test_max_savings_zero(self):
        """Test when the max_savings is zero to handle ZeroDivisionError."""
        with self.assertRaises(ZeroDivisionError):
            how_many_days_one_dollar_saves(180, 0)

    def test_negative_min_term(self):
        """Test when the min_term is negative to check for ValueError."""
        result = how_many_days_one_dollar_saves(-180, 10000)
        self.assertEqual(result, -1)

    def test_negative_max_savings(self):
        """Test when the max_savings is negative to check for ValueError."""
        result = how_many_days_one_dollar_saves(180, -10000)
        self.assertEqual(result, -1)

    def test_non_default_max_term(self):
        """Test with a non-default max_term value."""
        result = how_many_days_one_dollar_saves(180, 10000, 240)
        self.assertAlmostEqual(result, 0.18, places=2)

    def test_edge_case_equal_terms(self):
        """Test the edge case where min_term equals max_term."""
        result = how_many_days_one_dollar_saves(360, 10000)
        self.assertAlmostEqual(result, 0.0, places=2)

    def test_large_max_savings(self):
        """Test with a large max_savings value."""
        result = how_many_days_one_dollar_saves(180, 1000000)
        self.assertAlmostEqual(result, 0.0054, places=4)


class TestCalculateTotalCashAvailable(TestCase):
    """EXSTNGIMPL-387 rewrote this from an LTV remainder to a loan subtraction.

    The old contract was `max(0, cap - new_ltv) x home price`, and new_ltv is
    measured on the base loan BEFORE a financed fee, so the total came out one
    funding fee above the rows the books print beside it. These pin the new
    contract and keep the defensive cases the old ones covered.
    """

    def test_equity_under_the_cap_is_added_to_the_debt(self):
        # 300,000 home, 215,000 loan -> 85,000 of headroom, plus the debt.
        self.assertEqual(
            calculate_total_cash_available(10000, new_loan_amount=215000, home_price=300000), 95000.00
        )

    def test_a_loan_at_the_ceiling_leaves_only_the_debt(self):
        self.assertEqual(
            calculate_total_cash_available(10000, new_loan_amount=300000, home_price=300000), 10000.00
        )

    def test_a_loan_above_the_home_value_never_goes_negative(self):
        """FHA finances its UFMIP ON TOP of the capped base, so the loan can
        exceed the home. The client has no cash available, not negative cash."""
        self.assertEqual(
            calculate_total_cash_available(10000, new_loan_amount=361822, home_price=356359), 10000.00
        )

    def test_the_cap_limits_the_headroom(self):
        """DSCR and Conventional lend to 80%, so equity above that is not
        available however much of it there is."""
        self.assertEqual(
            calculate_total_cash_available(10000, new_loan_amount=180000, home_price=300000, max_ltv_cap=0.8),
            70000.00,  # 0.8 * 300,000 = 240,000 ceiling, less the 180,000 loan
        )

    def test_the_total_is_always_additional_plus_the_debt_it_is_given(self):
        """Criterion 6 at the level this function can actually guarantee: the
        total is additional_cash_available plus the debt PASSED IN, for any
        inputs.

        Deliberately not claimed as "equals the two rows the book prints".
        views.py lists nonMortgageBalance in BOOK_CURRENT_STATE_CALCULATED_KEYS,
        so the book swaps in checked-plus-unchecked debt while this total stays
        included-only -- see TheBookSubstitutesADifferentDebtTotal below."""
        for debt, loan, home, cap in [
            (10000, 215000, 300000, 1.0),
            (145866, 540000, 540000, 1.0),
            (200645, 361822, 356359, 1.0),
            (0, 180000, 300000, 0.8),
            (50000, 0, 420000, 0.8),
        ]:
            with self.subTest(debt=debt, loan=loan, home=home, cap=cap):
                additional = additional_cash_available(
                    home, loan, max_ltv_cap=cap
                )
                self.assertEqual(
                    calculate_total_cash_available(debt, new_loan_amount=loan, home_price=home, max_ltv_cap=cap),
                    round(debt + additional, 2),
                )

    # --- the defensive cases the old contract covered ---------------------

    def test_negative_debt_is_refused(self):
        self.assertEqual(calculate_total_cash_available(-5000, new_loan_amount=215000, home_price=300000), -1)

    def test_a_home_price_of_zero_falls_back_to_the_debt(self):
        self.assertEqual(calculate_total_cash_available(10000, new_loan_amount=215000, home_price=0), 10000)

    def test_a_negative_home_price_falls_back_to_the_debt(self):
        self.assertEqual(calculate_total_cash_available(10000, new_loan_amount=215000, home_price=-1), 10000)

    def test_none_debt_is_refused(self):
        self.assertEqual(calculate_total_cash_available(None, new_loan_amount=215000, home_price=300000), -1)

    def test_a_none_loan_counts_as_no_loan(self):
        """An unpriced client has the whole cap available, not an error."""
        self.assertEqual(
            calculate_total_cash_available(10000, new_loan_amount=None, home_price=300000), 310000.00
        )

    def test_none_home_price_falls_back_to_the_debt(self):
        self.assertEqual(calculate_total_cash_available(10000, new_loan_amount=215000, home_price=None), 10000)

    def test_an_out_of_range_cap_is_treated_as_one(self):
        for cap in (0, -0.5, 1.5, "nonsense", None):
            with self.subTest(cap=cap):
                self.assertEqual(
                    calculate_total_cash_available(10000, new_loan_amount=215000, home_price=300000, max_ltv_cap=cap),
                    95000.00,
                )


class TheSignatureRefusesTheOldContract(TestCase):
    """EXSTNGIMPL-387 changed the second parameter from an LTV ratio to a
    dollar amount, same arity. Keyword-only is what stops that being silent."""

    def test_a_positional_call_raises_instead_of_lying(self):
        with self.assertRaises(TypeError):
            calculate_total_cash_available(10000, 0.75, 300000)

    def test_what_the_stale_call_would_have_returned(self):
        """Why it matters: passed as a loan, an LTV of 0.75 leaves almost the
        whole home value as 'available cash'."""
        self.assertEqual(
            calculate_total_cash_available(
                10000, new_loan_amount=0.75, home_price=300000
            ),
            309999.25,
        )


class TheBookSubstitutesADifferentDebtTotal(TestCase):
    """The book's total does NOT equal the two rows it prints above it, and
    387 did not change that.

    views.py lists nonMortgageBalance among the keys the book replaces with
    checked-plus-unchecked totals, while additionalCashAvailable and
    totalAvailableCashOut stay included-only. For a client with unchecked
    debt the printed sum is therefore short by whatever was unchecked.

    Pinned rather than fixed: the fix is a product decision about which debt
    the Cash Available page is describing, and it predates this ticket.
    """

    def test_the_book_overrides_the_debt_but_not_the_cash_figures(self):
        from sales_app.views import BOOK_CURRENT_STATE_CALCULATED_KEYS

        self.assertIn("nonMortgageBalance", BOOK_CURRENT_STATE_CALCULATED_KEYS)
        for key in ("additionalCashAvailable", "totalAvailableCashOut"):
            with self.subTest(key=key):
                self.assertNotIn(key, BOOK_CURRENT_STATE_CALCULATED_KEYS)


class TestAdditionalCashAvailable(TestCase):
    """The "estimated additional cash available" row, EXSTNGIMPL-387.

    It used to be a bare subtraction in the book templates, which is how it
    reached a client's PDF as "$-10,533".
    """

    def test_it_is_the_equity_left_under_the_cap(self):
        self.assertEqual(additional_cash_available(300000, 215000), 85000.00)

    def test_it_floors_at_zero(self):
        self.assertEqual(additional_cash_available(356359, 361822), 0.0)

    def test_a_loan_exactly_at_the_ceiling_is_zero_not_a_rounding_artefact(self):
        # Jeffrey Kerr's shape: the VA fee sits inside the cap, so the loan
        # lands a hair over the ceiling in floating point.
        self.assertEqual(additional_cash_available(540000.0, 540000.0039593418), 0.0)

    def test_the_cap_applies(self):
        self.assertEqual(
            additional_cash_available(300000, 180000, max_ltv_cap=0.8), 60000.00
        )

    def test_no_home_value_means_nothing_to_lend_against(self):
        for home in (0, -1, None):
            with self.subTest(home=home):
                self.assertEqual(additional_cash_available(home, 215000), 0.0)


class TestTheBasisCellIsLabelledHonestly(SimpleTestCase):
    """EXSTNGIMPL-387 review: the cell shows the capped basis, not the value.

    The first operand of the printed equation became `cashOutBasisValue`
    (cap x home value) so the three cells would agree. The label above it
    still read "ESTIMATED HOME VALUE", so a DSCR client with a $1,000,000
    house was shown "$800K - Estimated Home Value" on a page they read.
    The figure was right and the sentence over it was false.
    """

    BOOK_TEMPLATES = (
        "templates/pdf_book.html",
        "templates/partials/short_book/equity_tax_effective_pages.html",
    )

    LABEL = (
        "{% if calculated_data.calculatedData.cashOutBasisPercent < 100 %}"
        "{{ calculated_data.calculatedData.cashOutBasisPercent }}% OF HOME VALUE"
        "{% else %}ESTIMATED HOME VALUE{% endif %}"
    )

    def _render(self, calculated):
        from django.template import Context, Template

        return Template(self.LABEL).render(
            Context({"calculated_data": {"calculatedData": calculated}})
        )

    def test_a_capped_client_is_not_told_it_is_the_whole_value(self):
        self.assertEqual(
            self._render({"cashOutBasisPercent": 80}), "80% OF HOME VALUE"
        )

    def test_an_uncapped_client_keeps_the_original_label(self):
        self.assertEqual(
            self._render({"cashOutBasisPercent": 100}), "ESTIMATED HOME VALUE"
        )

    def test_a_missing_key_falls_back_to_the_old_label(self):
        # Django's {% if %} swallows the TypeError and returns False, so a
        # context without the key degrades to the pre-387 wording rather
        # than rendering "% OF HOME VALUE" with no number in front of it.
        self.assertEqual(self._render({}), "ESTIMATED HOME VALUE")

    def test_the_percent_is_an_int_so_the_comparison_cannot_fail_silently(self):
        # The same swallowed TypeError is a hazard the other way: a string
        # "80" compares False and silently restores the wrong label. Pin the
        # type at the source rather than trusting every caller in between.
        with _mock_user_financial_status_db_dependencies():
            from sales_app.tests.test_dscr_mortgage import _dscr_client_data

            calculated = UserFinancialStatus(_dscr_client_data()).to_dict()[
                "calculatedData"
            ]
        self.assertIsInstance(calculated["cashOutBasisPercent"], int)
        self.assertEqual(calculated["cashOutBasisPercent"], 80)
        self.assertEqual(self._render(calculated), "80% OF HOME VALUE")

    def test_the_basis_and_its_label_agree_on_the_same_client(self):
        # 0.8 x $465,000. If one of the pair is ever changed without the
        # other, the page says 80% over a number that is not 80%.
        with _mock_user_financial_status_db_dependencies():
            from sales_app.tests.test_dscr_mortgage import _dscr_client_data

            calculated = UserFinancialStatus(_dscr_client_data()).to_dict()[
                "calculatedData"
            ]
        self.assertEqual(calculated["cashOutBasisValue"], 372000.00)
        self.assertEqual(
            calculated["cashOutBasisValue"],
            round(calculated["cashOutBasisPercent"] / 100 * 465000, 2),
        )

    def test_every_basis_cell_in_the_books_carries_the_switch(self):
        # Four cells across two files. A fifth added later without the
        # conditional is the defect this test exists to catch.
        from pathlib import Path

        from django.conf import settings

        total_cells = 0
        for name in self.BOOK_TEMPLATES:
            body = (Path(settings.BASE_DIR) / name).read_text()
            cells = body.count("calculated_data.calculatedData.cashOutBasisValue")
            switches = body.count(
                "calculated_data.calculatedData.cashOutBasisPercent < 100"
            )
            with self.subTest(template=name):
                self.assertEqual(cells, switches, f"{name}: unlabelled basis cell")
            total_cells += cells
        self.assertEqual(total_cells, 4)


class TestEachDayReductionSavesMoney(TestCase):
    """Unit tests for the each_day_reduction_saves_money function."""

    def test_typical_values(self):
        """Test with typical positive values for interests and valid term differences."""
        result = each_day_reduction_saves_money(150000, 100000, 120, 360)
        expected = 50000 / (20 * 365)
        self.assertAlmostEqual(result, expected, places=5)

    def test_zero_years_difference(self):
        """Test the scenario where min_term equals max_term, resulting in zero years difference."""
        result = each_day_reduction_saves_money(150000, 100000, 360, 360)
        self.assertEqual(result, 0.0)

    def test_negative_interest(self):
        """Test with negative interest values to ensure function returns -1."""
        self.assertEqual(each_day_reduction_saves_money(-150000, 100000, 120, 360), -1)
        self.assertEqual(each_day_reduction_saves_money(150000, -100000, 120, 360), -1)

    def test_negative_terms(self):
        """Test with negative term values to ensure function returns -1."""
        self.assertEqual(each_day_reduction_saves_money(150000, 100000, -120, 360), -1)
        self.assertEqual(each_day_reduction_saves_money(150000, 100000, 120, -360), -1)

    def test_min_term_greater_than_max_term(self):
        """Test scenario where min_term is greater than max_term, expecting a return value of -1."""
        self.assertEqual(each_day_reduction_saves_money(150000, 100000, 400, 360), -1)

    def test_zero_interest_difference(self):
        """Test with equal interest values to ensure interest difference is zero and function returns 0.0."""
        result = each_day_reduction_saves_money(100000, 100000, 120, 360)
        self.assertAlmostEqual(result, 0.0, places=5)

    def test_small_term_difference(self):
        """Test with a very small term difference to validate precise daily savings calculation."""
        result = each_day_reduction_saves_money(105000, 100000, 359, 360)
        expected = 5000 / ((1 / 12) * 365)
        self.assertAlmostEqual(result, expected, places=5)

    def test_none_values(self):
        """Test that passing None as any input returns -1."""
        self.assertEqual(each_day_reduction_saves_money(None, 100000, 120, 360), -1)
        self.assertEqual(each_day_reduction_saves_money(150000, None, 120, 360), -1)
        self.assertEqual(each_day_reduction_saves_money(150000, 100000, None, 360), -1)
        self.assertEqual(each_day_reduction_saves_money(150000, 100000, 120, None), -1)

    def test_non_numeric_values(self):
        """Test that passing non-numeric inputs for any parameter returns -1."""
        self.assertEqual(each_day_reduction_saves_money("abc", 100000, 120, 360), -1)
        self.assertEqual(each_day_reduction_saves_money(150000, "xyz", 120, 360), -1)
        self.assertEqual(
            each_day_reduction_saves_money(150000, 100000, "one twenty", 360), -1
        )
        self.assertEqual(
            each_day_reduction_saves_money(150000, 100000, 120, "three sixty"), -1
        )


class TestFindMortgageInterestOverTheTerm(TestCase):
    """
    Unit tests for the find_mortgage_interest_over_the_term function.
    """

    def test_standard_case(self):
        """
        Test with typical mortgage values: $100,000 loan, 5% annual rate, 30-year term.
        """
        interest = find_mortgage_interest_over_the_term(
            balance=100000, annual_rate=5, term_months=360
        )
        # Expected interest ≈ $93,255.78 (calculated via amortization formula)
        self.assertAlmostEqual(interest, 93255.78, places=2)

    def test_zero_term(self):
        """
        Test with zero term months; should return 0.0.
        """
        interest = find_mortgage_interest_over_the_term(
            balance=100000, annual_rate=5, term_months=0
        )
        self.assertEqual(interest, 0.0)

    def test_zero_balance(self):
        """
        Test with zero balance; should return 0.0.
        """
        interest = find_mortgage_interest_over_the_term(
            balance=0, annual_rate=5, term_months=360
        )
        self.assertEqual(interest, 0.0)

    def test_zero_rate(self):
        """
        Test with zero annual rate; should return 0.0.
        """
        interest = find_mortgage_interest_over_the_term(
            balance=100000, annual_rate=0, term_months=360
        )
        self.assertEqual(interest, 0.0)

    def test_negative_term(self):
        """
        Test with negative term; should return 0.0.
        """
        interest = find_mortgage_interest_over_the_term(
            balance=100000, annual_rate=5, term_months=-1
        )
        self.assertEqual(interest, 0.0)

    def test_negative_balance(self):
        """
        Test with negative balance; should return 0.0.
        """
        interest = find_mortgage_interest_over_the_term(
            balance=-100000, annual_rate=5, term_months=360
        )
        self.assertEqual(interest, 0.0)

    def test_negative_rate(self):
        """
        Test with negative annual rate; should return 0.0.
        """
        interest = find_mortgage_interest_over_the_term(
            balance=100000, annual_rate=-5, term_months=360
        )
        self.assertEqual(interest, 0.0)

    def test_none_values(self):
        """
        Test with None inputs; should handle gracefully and return 0.0.
        """
        interest = find_mortgage_interest_over_the_term(
            balance=None, annual_rate=5, term_months=360
        )
        self.assertEqual(interest, 0.0)
        interest = find_mortgage_interest_over_the_term(
            balance=100000, annual_rate=None, term_months=360
        )
        self.assertEqual(interest, 0.0)

    def test_none_term(self):
        """
        Test with a None term (e.g. mortgage_term_length NULL in the DB); should
        return 0.0, never raise. Regression for the dashboard 'no data' crash
        ('<=' not supported between NoneType and int).
        """
        interest = find_mortgage_interest_over_the_term(
            balance=100000, annual_rate=5, term_months=None
        )
        self.assertEqual(interest, 0.0)


class TestDateFunctions(TestCase):
    def test_months_ago_empty_string(self):
        self.assertIsNone(months_ago(""))

    def test_months_ago_short_string(self):
        self.assertIsNone(months_ago("2024"))

    def test_calculate_age_invalid_loan_date(self):
        result = calculate_age_when_debt_paid("198001", "", 360)
        self.assertIsNone(result)

    def test_calculate_age_valid(self):
        with patch("sales_app.services.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2024, 6, 17)
            result = calculate_age_when_debt_paid("198001", "20100101", 360)
            self.assertEqual(result, 60)

    def test_calculate_age_valid_non_standard_term(self):
        with patch("sales_app.services.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2024, 6, 17)
            result = calculate_age_when_debt_paid("198001", "20100101", 180)
            self.assertEqual(result, 45)

    def test_date_difference_in_months_invalid_inputs(self):
        """Test that invalid date strings return None."""
        invalid_inputs = ["0", "", "202301", "20230101a", "abcdefgh"]
        for date_str in invalid_inputs:
            with self.subTest(date_str=date_str):
                result = date_difference_in_months(date_str)
                self.assertIsNone(
                    result, f"Expected None for '{date_str}', got {result}"
                )

    def test_date_difference_in_months_valid_input(self):
        """Test a valid date returns an integer."""
        result = date_difference_in_months("20230101")  # Jan 1, 2023
        self.assertIsInstance(result, int)
        self.assertGreater(result, 0)  # Assuming test runs after Jan 2023

    def test_calculate_the_remaining_term_none_input(self):
        """Test that None input returns None."""
        result = calculate_the_remaining_term(None)
        self.assertIsNone(result)

    def test_calculate_the_remaining_term_valid_input(self):
        """Test a valid difference returns correct remaining term."""
        result = calculate_the_remaining_term(12)  # 12 months elapsed
        self.assertEqual(result, 348)  # 360 - 12


class TestNewLoanAmountFunction(TestCase):
    """
    Tests for the 'new_loan_amount' function.
    """

    def test_cash_out_under_ltv(self):
        """
        Scenario (level != 2, e.g. level=1):
        - total_current_debt * 1.04 does NOT exceed max_ltv_value,
          so no leftover debt.
        """
        total_current_debt = 100_000
        mortgage_balance = 80_000
        level = 1
        home_value = 150_000

        new_loan, closing_cost, leftover = new_loan_amount(
            total_current_debt, mortgage_balance, level, home_value
        )

        # new_loan should be total_current_debt * 1.04 = 104,000
        self.assertAlmostEqual(new_loan, 104_000, places=2)
        # leftover should be 0
        self.assertEqual(leftover, 0)
        # closing_cost = new_loan - total_current_debt = 4,000
        self.assertAlmostEqual(closing_cost, 4_000, places=2)

    def test_cash_out_over_ltv_shawna_richardson(self):
        """
        Real client. level=1:
        """
        total_current_debt = 840_064
        mortgage_balance = 767_724
        level = 1
        home_value = 841_215

        new_loan, closing_cost, leftover = new_loan_amount(
            total_current_debt, mortgage_balance, level, home_value
        )

        self.assertAlmostEqual(new_loan, 841_215.00, places=2)
        # The capped loan pays its own 4%; the rest goes to debt.
        self.assertAlmostEqual(leftover, 840_064 - 841_215 / 1.04, places=2)
        self.assertAlmostEqual(closing_cost, 841_215 - 841_215 / 1.04, places=2)

    def test_cash_out_over_ltv(self):
        """
        Scenario (level != 2, e.g. level=1):
        - total_current_debt * 1.04 EXCEEDS max_ltv_value,
          so leftover > 0 and new_loan gets clamped at max_ltv_value.
        """
        total_current_debt = 200_000
        mortgage_balance = 150_000
        level = 1  # Cash-Out
        home_value = 180_000

        new_loan, closing_cost, leftover = new_loan_amount(
            total_current_debt, mortgage_balance, level, home_value
        )

        # max_ltv_value = max(home_value, mortgage_balance) = 180,000
        # naive_new_loan = 200k * 1.04 = 208,000 -> exceeds 180,000
        self.assertAlmostEqual(new_loan, 180_000, places=2)
        # Debt funded = 180,000 / 1.04; no uplift on the debt left over.
        funded = 180_000 / CLOSING_COST_ADJUSTMENT_CASH_OUT
        self.assertAlmostEqual(leftover, 200_000 - funded, places=2)
        self.assertAlmostEqual(closing_cost, 180_000 - funded, places=2)

    def test_dscr_cash_out_capped_at_80_percent_ltv(self):
        """DSCR (level 5): max loan from property is 80% of home value, not 100%."""
        total_current_debt = 400_000
        mortgage_balance = 300_000
        level = 5
        home_value = 500_000

        new_loan, closing_cost, leftover = new_loan_amount(
            total_current_debt, mortgage_balance, level, home_value
        )

        # 80% of 500k = 400k; 400k * 1.04 = 416k -> clamped to 400k
        self.assertAlmostEqual(new_loan, 400_000, places=2)
        funded = 400_000 / CLOSING_COST_ADJUSTMENT_CASH_OUT
        self.assertAlmostEqual(leftover, 400_000 - funded, places=2)
        self.assertAlmostEqual(closing_cost, 400_000 - funded, places=2)

    def test_irrrl_under_ltv(self):
        """
        IRRRL scenario (level=2) with new_loan <= max_ltv_value => no leftover.
        For IRRRL, current_debt = mortgage_balance * 1.025 if it doesn't exceed LTV.
        """
        total_current_debt = 250_000
        mortgage_balance = 200_000
        level = 2
        home_value = 300_000

        new_loan, closing_cost, leftover = new_loan_amount(
            total_current_debt, mortgage_balance, level, home_value
        )

        # IRRRL => current_debt = mortgage_balance => 200,000
        # new_loan = 200,000 * 1.025 = 205,000
        self.assertAlmostEqual(new_loan, 205_000, places=2)
        self.assertEqual(leftover, 50_000, "No leftover if under LTV")

        # estimated_closing_cost = new_loan - current_debt
        # = 205,000 - 200,000 = 5,000
        self.assertAlmostEqual(closing_cost, 5_000, places=2)

    def test_irrrl_over_ltv(self):
        """
        IRRRL scenario (level=2) but new_loan exceeds max_ltv_value => leftover.
        Also leftover is adjusted by (total_current_debt - mortgage_balance).
        """
        total_current_debt = 300_000
        mortgage_balance = 290_000
        level = 2
        home_value = 280_000  # max_ltv_value = max(280k, 290k) => 290k

        new_loan, closing_cost, leftover = new_loan_amount(
            total_current_debt, mortgage_balance, level, home_value
        )

        # For IRRRL, current_debt = mortgage_balance => 290,000
        # new_loan = 290k * 1.025 = 297,250
        self.assertAlmostEqual(new_loan, 297_250, places=2)

        # leftover_debt = 0
        # Then we add (total_current_debt - mortgage_balance) => (300k - 290k) = 10k
        # leftover => 0 + 10,000 => 10,000
        self.assertAlmostEqual(leftover, 10_000, places=2)

        # closing_cost = (1.025 - 1) * new_loan = 0.025 * 290,000 => 7,250
        self.assertAlmostEqual(closing_cost, 7_250, places=2)

    def test_leftover_debt_negative_warning(self):
        """
        Scenario: leftover_debt < 0 after leftover_debt += (total_current_debt - mortgage_balance).
        That can happen if total_current_debt < mortgage_balance for IRRRL scenario.
        """
        total_current_debt = 200_000
        mortgage_balance = 250_000
        level = 2
        home_value = 300_000

        with self.assertLogs("sales_app.services", level="WARNING") as cm:
            new_loan, closing_cost, leftover = new_loan_amount(
                total_current_debt, mortgage_balance, level, home_value
            )

        # For IRRRL => current_debt = mortgage_balance=250k
        # naive_new_loan=250k*1.025=256,250 => well under max_ltv_value= max(300k,250k)->300k
        # so leftover=0, closing_cost=256,250-200,000=56,250
        # BUT leftover+= (200k-250k)= -50k => leftover => -50k => logs WARNING
        self.assertLess(leftover, 0)
        self.assertIn("Leftover debt is below 0", cm.output[0])
        self.assertAlmostEqual(new_loan, 256_250, places=2)
        self.assertAlmostEqual(closing_cost, 6_250, places=2)

    def test_negative_home_value(self):
        """
        A negative home value is not a value: the pipeline writes -1 for "could
        not determine" (home_value.py). CALC-09: unknown collateral applies no
        cap -- it used to clamp to the mortgage balance and invent a leftover --
        and the engine reports the quote as unavailable instead.
        """
        total_current_debt = 100_000
        mortgage_balance = 80_000
        home_value = -50_000  # negative
        level = 1

        new_loan, closing_cost, leftover = new_loan_amount(
            total_current_debt, mortgage_balance, level, home_value
        )
        self.assertAlmostEqual(new_loan, 104_000)
        self.assertEqual(leftover, 0)
        self.assertAlmostEqual(closing_cost, 4_000)

    def test_negative_mortgage_balance_and_home_value(self):
        """
        If both mortgage_balance and home_value are negative, max_ltv_value might be 0 or negative.
        This scenario is bizarre but let's see how function handles it.
        """
        total_current_debt = 50_000
        mortgage_balance = -10_000
        home_value = -5_000
        level = 1

        new_loan, closing_cost, leftover = new_loan_amount(
            total_current_debt, mortgage_balance, level, home_value
        )

        # CALC-09: unknown collateral is not capped (it used to size a
        # negative loan with a leftover bigger than the debt).
        self.assertAlmostEqual(new_loan, 52_000)
        self.assertEqual(leftover, 0)

    def test_negative_total_current_debt(self):
        """
        total_current_debt negative => function might produce negative or weird leftover.
        Possibly you'd raise an error in production.
        We'll see if it just goes through the logic.
        """
        total_current_debt = -20_000
        mortgage_balance = 50_000
        home_value = 100_000
        level = 1

        new_loan, closing_cost, leftover = new_loan_amount(
            total_current_debt, mortgage_balance, level, home_value
        )

        self.assertLess(
            new_loan, 0, "We ended up with negative new_loan again, weird but no error."
        )
        self.assertEqual(leftover, 0, "No leftover by code logic.")
        self.assertLess(
            closing_cost, 0, "Likely negative, as new_loan < abs(current_debt)."
        )

    def test_level_not_1_or_2(self):
        """
        If 'level' is something else (3, 99, or None), the code doesn't do IRRRL logic,
        so it treats it like the cash-out path.
        """
        total_current_debt = 80_000
        mortgage_balance = 30_000
        home_value = 150_000
        level = 99  # or None

        new_loan, closing_cost, leftover = new_loan_amount(
            total_current_debt, mortgage_balance, level, home_value
        )

        self.assertEqual(leftover, 0)
        self.assertAlmostEqual(new_loan, 83_200, places=2)
        self.assertAlmostEqual(closing_cost, 3_200, places=2)

    def test_extremely_large_values(self):
        """
        Very large numbers to see if we handle them or cause float overflow.
        """
        total_current_debt = 1e12  # 1 trillion
        mortgage_balance = 8e11  # 800 billion
        home_value = 1.1e12  # 1.1 trillion
        level = 1

        new_loan, closing_cost, leftover = new_loan_amount(
            total_current_debt, mortgage_balance, level, home_value
        )
        # naive_new_loan=1e12*1.04=1.04e12 => less than 1.1e12 => leftover=0 => closing_cost=0.04e12= 4e10
        self.assertEqual(leftover, 0)
        self.assertAlmostEqual(new_loan, 1.04e12, places=0)
        self.assertAlmostEqual(closing_cost, 4e10, places=0)

    def test_zero_everything(self):
        """
        Zero for all arguments => basically all results zero or negative
        """
        total_current_debt = 0
        mortgage_balance = 0
        home_value = 0
        level = 2

        with self.assertLogs("sales_app.services", level="WARNING") as cm:
            new_loan, closing_cost, leftover = new_loan_amount(
                total_current_debt, mortgage_balance, level, home_value
            )
        # IRRRL => current_debt => mortgage_balance => 0 => new_loan => 0 => leftover => 0 + (0 - 0)=>0 => no warning
        self.assertEqual(new_loan, 0)
        self.assertEqual(closing_cost, 0)
        self.assertEqual(leftover, 0)

    def test_irrrl_extreme_leftover(self):
        """
        IRRRL scenario with extremely large total_current_debt but smaller mortgage_balance => leftover >> 0
        """
        total_current_debt = 1e10
        mortgage_balance = 1e6
        home_value = 5e9
        level = 2

        new_loan, closing_cost, leftover = new_loan_amount(
            total_current_debt, mortgage_balance, level, home_value
        )
        # current_debt => mortgage_balance => 1e6 => naive_new_loan=1e6*1.025=>1.025e6
        # max_ltv_value => max(5e9,1e6)=>5e9 => 1.025e6 < 5e9 => leftover= 0 + (1e10-1e6)=> leftover= ~9.999e9
        self.assertAlmostEqual(new_loan, 1.025e6, places=0)
        self.assertAlmostEqual(leftover, 9.999e9, places=0)
        # closing_cost => new_loan - current_debt=1.025e6 - 1e6=25k
        self.assertAlmostEqual(closing_cost, 25_000, places=0)


class TestProportionalLeftoverPayment(TestCase):
    """
    Comprehensive tests for 'proportional_leftover_payment'.
    """

    def test_no_leftover_zero_payment(self):
        """If leftover <= 0 or original balance <= 0, result is 0."""
        self.assertEqual(proportional_leftover_payment(30_000, 0, 600), 0)
        self.assertEqual(proportional_leftover_payment(0, 10_000, 600), 0)
        self.assertEqual(proportional_leftover_payment(0, 0, 600), 0)

    def test_partial_leftover(self):
        """
        If leftover is some fraction of the original balance,
        the payment is scaled proportionally.
        """
        original_balance = 30_000
        leftover_debt = 10_000
        original_payment = 600

        # leftover is 1/3 of original => leftover_payment = 600 * 1/3 => 200
        result = proportional_leftover_payment(
            original_balance, leftover_debt, original_payment
        )
        self.assertEqual(result, 200)

    def test_leftover_exceeds_original_balance(self):
        """
        leftover_debt > original balance => proportion > 1 => leftover payment is > original monthly?
        Some designs might clamp, but let's confirm we follow the function's logic.
        """
        original_balance = 30_000
        leftover_debt = 50_000
        original_payment = 600

        # proportion => 50k / 30k = ~1.666..., leftover_payment => 600*1.6667 => ~1000
        result = proportional_leftover_payment(
            original_balance, leftover_debt, original_payment
        )
        self.assertAlmostEqual(result, 1000, places=0)

    def test_float_precision(self):
        """Check leftover payment with floating inputs."""
        original_balance = 27500.75
        leftover_debt = 13750.375
        original_payment = 589.55

        # fraction => 13750.375 / 27500.75 = 0.5
        # => leftover_payment= 589.55*0.5= ~294.775
        result = proportional_leftover_payment(
            original_balance, leftover_debt, original_payment
        )
        self.assertAlmostEqual(result, 294.775, places=3)

    def test_real_client_shawna_richardson(self):
        """Check leftover payment with floating inputs."""
        original_non_mtg_balance = 72_340
        leftover_debt = 32_451.56
        original_payment = 2_383

        result = proportional_leftover_payment(
            original_non_mtg_balance, leftover_debt, original_payment
        )
        self.assertAlmostEqual(result, 1069.0083975670445, places=3)

class TestProjectedBalance(TestCase):
    """
    Unit tests for the projected_balance function.
    This function calculates the remaining balance after a number of payments.
    """

    def test_standard_amortization(self):
        principal = 100000
        rate = 5
        term = 360
        r = rate / 12
        monthly_pmt = principal * r * (1 + r) ** term / ((1 + r) ** term - 1)
        result = projected_balance(principal, rate, monthly_pmt, term)
        self.assertAlmostEqual(result, 0.0, places=2)

    def test_zero_principal(self):
        result = projected_balance(0.0, 5, 500, 360)
        self.assertEqual(result, 0.0)

    def test_negative_principal(self):
        result = projected_balance(-1000, 5, 500, 360)
        self.assertEqual(result, 0.0)

    def test_payment_does_not_pay_off_early(self):
        principal = 100000
        annual_rate_pct = 5
        monthly_pmt = 2000
        months = 12
        result = projected_balance(principal, annual_rate_pct, monthly_pmt, months)
        self.assertGreater(result, 0.0, "Loan should not be fully paid off in 12 months")

    def test_insufficient_payment(self):
        principal = 100000
        annual_rate_pct = 5
        monthly_pmt = 100
        months = 12
        result = projected_balance(principal, annual_rate_pct, monthly_pmt, months)
        self.assertGreater(result, 0.0)

    def test_zero_payment(self):
        principal = 100000
        annual_rate_pct = 5
        monthly_pmt = 0.0
        months = 12
        result = projected_balance(principal, annual_rate_pct, monthly_pmt, months)
        expected_balance = principal * ((1 + 0.05 / 12) ** 12)
        self.assertAlmostEqual(result, expected_balance, places=2)

    def test_zero_months(self):
        principal = 100000
        result = projected_balance(principal, 5, 500, 0)
        self.assertEqual(result, principal)

    def test_full_amortization_edge_case(self):
        # Check very close to full payoff
        principal = 50000
        annual_rate_pct = 6
        monthly_pmt = 966.64
        months = 60
        result = projected_balance(principal, annual_rate_pct, monthly_pmt, months)
        self.assertAlmostEqual(result, 0.0, places=1)

    def test_float_precision(self):
        principal = 250000.55
        annual_rate_pct = 4.5
        monthly_pmt = 1266.71
        months = 24
        result = projected_balance(principal, annual_rate_pct, monthly_pmt, months)
        self.assertIsInstance(result, float)
        self.assertGreaterEqual(result, 0)


class TestCalculateCashAndTermForSpecificSavings(TestCase):
    """The terms (162 / 190 / 213 months) were 213 / 244 / 266 until ISA-05:
    they came from the amortization that charged interest on the scheduled
    balance. Each was re-derived from the closed-form annuity payoff for the
    loan and extra payment the function passes to it.
    """

    def test_case1_typical_valid(self):
        case = dict(
            mortgage_rate=0.0638,
            current_loan_amount=304_749.12,
            yearly_property_taxes=2554,
            current_total_payment=4777,
            current_savings=2636,
            home_value=548_704,
            max_ltv=1,
            term_months=360,
        )
        self.assertEqual(calculate_cash_and_term_for_specific_savings(**case), (175000.0, 162, True, 1444.5872645920404))

    def test_case2_valid(self):
        case = dict(
            mortgage_rate=0.06,
            current_loan_amount=526_176.56,
            yearly_property_taxes=3277,
            current_total_payment=6736,
            current_savings=3267,
            home_value=971_003,
            max_ltv=1,
            term_months=360,
        )
        self.assertEqual(calculate_cash_and_term_for_specific_savings(**case), (250000.0, 190, True, 1684.3460250740636))


    def test_case3_valid(self):
        case = dict(
            mortgage_rate=0.0575,
            current_loan_amount=467_830.48,
            yearly_property_taxes=7442,
            current_total_payment=5380,
            current_savings=1904,
            home_value=781_276,
            max_ltv=1,
            term_months=360,
        )
        self.assertEqual(calculate_cash_and_term_for_specific_savings(**case), (150000.0, 213, True, 1029.3423532184433))



    def test_ltv_blocked_allowed_new_loan_le_current(self):
        case = dict(
            mortgage_rate=0.06,
            current_loan_amount=300_000,
            yearly_property_taxes=3600,
            current_total_payment=2500,
            current_savings=800,
            home_value=295_000,   # max_ltv*home_value <= current_loan_amount
            max_ltv=1,
            term_months=360,
        )
        self.assertEqual(calculate_cash_and_term_for_specific_savings(**case), (0, 0, False, 0))

    def test_available_cash_under_50k(self):
        case = dict(
            mortgage_rate=0.06,
            current_loan_amount=300_000,
            yearly_property_taxes=3600,
            current_total_payment=2500,
            current_savings=800,
            home_value=340_000,   # only 40k available
            max_ltv=1,
            term_months=360,
        )
        self.assertEqual(calculate_cash_and_term_for_specific_savings(**case), (0, 0, False, 0))

    def test_half_savings_ge_total_payment_invalid(self):
        case = dict(
            mortgage_rate=0.06,
            current_loan_amount=300_000,
            yearly_property_taxes=3600,
            current_total_payment=2000,
            current_savings=4000,  # half >= current payment => invalid
            home_value=800_000,
            max_ltv=1,
            term_months=360,
        )
        self.assertEqual(calculate_cash_and_term_for_specific_savings(**case), (-1, -1, False, -1))


    def test_no_candidate_preserves_half_savings(self):
        # Escrow is large; "half savings" threshold is too demanding to hit.
        case = dict(
            mortgage_rate=0.06,
            current_loan_amount=300_000,
            yearly_property_taxes=20000,   # escrow ≈ 1,791/mo
            current_total_payment=2000,
            current_savings=3000,          # need >= 1500 savings -> new total <= 500 (impossible due to escrow)
            home_value=700_000,            # >$50k available so it doesn’t short-circuit earlier
            max_ltv=1,
            term_months=360,
        )
        self.assertEqual(calculate_cash_and_term_for_specific_savings(**case), (0, 0, False, -1))

    def test_negative_inputs(self):
        case = dict(
            mortgage_rate=-0.01,           # any negative triggers invalid
            current_loan_amount=300_000,
            yearly_property_taxes=3600,
            current_total_payment=2500,
            current_savings=800,
            home_value=600_000,
            max_ltv=1,
            term_months=360,
        )
        self.assertEqual(calculate_cash_and_term_for_specific_savings(**case), (-1, -1, False, -1))

    def test_max_ltv_over_one_invalid(self):
        case = dict(
            mortgage_rate=0.06,
            current_loan_amount=300_000,
            yearly_property_taxes=3600,
            current_total_payment=2500,
            current_savings=800,
            home_value=600_000,
            max_ltv=1.05,  # invalid
            term_months=360,
        )
        self.assertEqual(calculate_cash_and_term_for_specific_savings(**case), (-1, -1, False, -1))


class TestTotalInterestAndMonthsNegativeExtraPayment(TestCase):
    """
    When extra_payment is negative, calculate_total_interest_and_months_with_extra_payments
    returns (-1, -1). The portal fix clamps extra_payment to max(..., 0) at call sites
    so this sentinel is never used for effective-rate calculation (avoids -1200% display).
    """

    def test_negative_extra_payment_returns_sentinel(self):
        interest, months = calculate_total_interest_and_months_with_extra_payments(
            annual_interest_rate=0.0575,
            loan_amount=300_000.0,
            total_periods=360,
            extra_payment=-500.0,
        )
        self.assertEqual(interest, -1)
        self.assertEqual(months, -1)

    def test_zero_extra_payment_returns_valid_result(self):
        interest, months = calculate_total_interest_and_months_with_extra_payments(
            annual_interest_rate=0.0575,
            loan_amount=300_000.0,
            total_periods=360,
            extra_payment=0.0,
        )
        self.assertGreater(interest, 0)
        self.assertGreater(months, 0)


def _level2_combined_data_list():
    """
    Build a minimal combined_data_list for Level 2 (IRRRL) negative-savings scenario
    using the same indices as UserFinancialStatus in services.py. No DB (Users/
    FinancialStatus) required, so tests pass when schema lacks columns like cognito_sub.
    """
    # At least 53 elements so data[52] exists (campaignDate). Unset indices are 0.
    data = [0] * 53
    # User: 0=userId, 1=firstName, 2=lastName, 4=email, 5=phone, 6=birthYearMonth,
    # 7=address, 8=state, 9=zip, 10=city, 11=fico
    data[0] = 99999
    data[1] = "Level2"
    data[2] = "NegativeSavings"
    data[4] = "level2test@example.com"
    data[6] = "199001"
    data[11] = 720
    # Financial: 12=financialStatusId, 13=userId, 15=homeMarketValue, 16=purchasePrice,
    # 17=propertyTaxes, 18=purchaseDate, 20=monthlyPayment, 21=currentBalances,
    # 22=nonMortgageHelocBalances, 23=mortgageOverallBalance, 24=originalLoanAmount,
    # 26=mortgageHighestBalance, 27=mortgageMonthlyPayment, 28=mortgageHighestPayment,
    # 29=originalLoanDate, 31=mortgageCurrentRate, 32=mortgageTermLength,
    # 34=revolvingDebt, 35=revolvingDebtMonthlyPayment, 36=bankcardTradeBalance,
    # 38=installmentDebt, 39=installmentDebtWoStudentDebt, 40/41=installment payments,
    # 43=autoLoanTotalBalance, 44/45=auto payments, 46=studentLoanBalance, 47=studentLoanPayment,
    # 48=newTermWithGoodloan, 49=spouseName, 50=level, 51=homeownersInsuranceAnnual
    data[12] = 1
    data[13] = 99999
    data[15] = 400000
    data[16] = 350000
    data[17] = 4800
    data[18] = "201801"
    data[20] = 0
    data[21] = 50000
    data[22] = 50000
    data[23] = 280000
    data[24] = 300000
    data[26] = 285000
    data[27] = 0  # let service compute from rate/term/amount
    data[28] = 0
    data[29] = "20180115"
    data[31] = 2.80  # low current rate
    data[32] = 360
    data[34] = 18000
    data[35] = 541
    data[36] = 0
    data[38] = 10000
    data[39] = 10000
    data[40] = 250
    data[41] = 250
    data[43] = 15000
    data[44] = 400
    data[45] = 0
    data[46] = 0
    data[47] = 0
    data[48] = 360
    data[50] = 2  # Level 2 IRRRL
    data[51] = 1500
    return data


@contextmanager
def _mock_user_financial_status_db_dependencies():
    """Mock ORM lookups for UserFinancialStatus unit tests (managed=False tables)."""
    with patch("sales_app.services.FinancialMetrics") as mock_fm:
        mock_fm.objects.filter.return_value.values_list.return_value.order_by.return_value = []
        with patch("sales_app.services.FhaCalculation") as mock_fha:
            mock_fha.objects.filter.return_value.first.return_value = None
            with patch(
                "sales_app.services.soft_pull_heloc_totals_from_entries",
                return_value=None,
            ):
                with patch("sales_app.services.get_base_rate", return_value=0.0575):
                    with patch("sales_app.services.get_cpi_data_for_year", return_value={}):
                        yield


class TestLevel2NegativeSavingsScenario(TestCase):
    """
    Unit tests for the Level 2 (IRRRL) negative-savings scenario fix.

    When current mortgage rate is low (e.g. 2.8%) and today's best IRRRL rate is higher
    (e.g. 5.75%), mortgage-only comparison would show negative savings and the old code
    produced -1200% Effective Rate. The fix: (A) total_monthly_payment includes all
    debts so savings = total obligation - new payment; (B) extra_payment is clamped to
    >= 0; (C) invalid effective rate is stored as None and displayed as N/A.

    Uses a hand-built combined_data_list and mocks so no User/FinancialStatus/FhaCalculation
    rows or cognito_sub (etc.) columns are required.
    """

    def test_level2_total_monthly_payment_includes_non_mortgage(self):
        """Level 2 total_monthly_payment = current_mortgage_payment + total_non_mortgage_payment."""
        from sales_app.services import UserFinancialStatus
        data = _level2_combined_data_list()
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(data)
        self.assertEqual(ufs.client_level, 2)
        self.assertIsNotNone(getattr(ufs, "current_mortgage_payment", None))
        self.assertGreaterEqual(
            ufs.total_monthly_payment,
            ufs.current_mortgage_payment or 0,
            msg="Level 2 total_monthly_payment should include non-mortgage payments",
        )
        if (ufs.total_non_mortgage_payment or 0) > 0:
            self.assertGreater(
                ufs.total_monthly_payment,
                ufs.current_mortgage_payment or 0,
            )

    def test_level2_effective_rate_never_negative_sentinel_display(self):
        """effectiveRateWithGoodLoan must not be the -1 sentinel (no -1200% display)."""
        from sales_app.services import UserFinancialStatus
        data = _level2_combined_data_list()
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(data)
        out = ufs.to_dict()
        calc = out.get("calculatedData") or {}
        eff = calc.get("effectiveRateWithGoodLoan")
        if eff is not None:
            self.assertIsInstance(eff, (int, float))
            self.assertGreaterEqual(eff, 0, "Effective rate must not be negative (sentinel -1)")
            self.assertLessEqual(eff, 1, "Effective rate must be decimal form (e.g. 0.0575)")

    def test_level2_blended_rate_invalid_stored_as_none(self):
        """When blended rate would be invalid (<0 or >1), it is stored as None."""
        from sales_app.services import UserFinancialStatus
        data = _level2_combined_data_list()
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(data)
        out = ufs.to_dict()
        calc = out.get("calculatedData") or {}
        blended = calc.get("currentBlendedRate")
        if blended is not None:
            self.assertIsInstance(blended, (int, float))
            self.assertGreaterEqual(blended, 0)
            self.assertLessEqual(blended, 1)

    def test_public_records_collections_flows_to_calculated_data(self):
        """EXSTNGIMPL-217: financial_metrics.public_records_collections (HDEROG08)
        surfaces as calculatedData.publicRecordsAndCollections for audience
        pp_public_records. Also guards the 5-tuple fm_rows unpacking — the sibling
        open-accounts / DTI metrics must still map from their correct positions."""
        from sales_app.services import UserFinancialStatus
        data = _level2_combined_data_list()
        with patch("sales_app.services.FinancialMetrics") as mock_fm, \
                patch("sales_app.services.FhaCalculation") as mock_fha, \
                patch(
                    "sales_app.services.soft_pull_heloc_totals_from_entries",
                    return_value=None,
                ), \
                patch("sales_app.services.get_base_rate", return_value=0.0575), \
                patch("sales_app.services.get_cpi_data_for_year", return_value={}):
            # (metrics_id, open_accounts_count, credit_card_utilization,
            #  debt_to_income, public_records_collections, refinance_count)
            mock_fm.objects.filter.return_value.values_list.return_value.order_by.return_value = [
                (1, 10, 50, 40, 3, 2),
            ]
            mock_fha.objects.filter.return_value.first.return_value = None
            ufs = UserFinancialStatus(data)
        calc = ufs.to_dict().get("calculatedData") or {}
        self.assertEqual(calc.get("publicRecordsAndCollections"), 3)
        # 5-tuple unpacking sanity: siblings still map from correct positions.
        self.assertEqual(calc.get("openAccountsCount"), 10)
        self.assertEqual(calc.get("debtToIncome"), 40)

    def test_public_records_collections_absent_is_none(self):
        """No financial_metrics rows -> publicRecordsAndCollections is None (NaN
        per the audience contract downstream), never a crash."""
        from sales_app.services import UserFinancialStatus
        data = _level2_combined_data_list()
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(data)
        calc = ufs.to_dict().get("calculatedData") or {}
        self.assertIsNone(calc.get("publicRecordsAndCollections"))

    def test_refinance_count_flows_to_calculated_data(self):
        """EXSTNGIMPL-217: financial_metrics.refinance_count (Step-4 mortgage-history
        event count) surfaces as calculatedData.refinanceCount for audience
        mod_refi_frequency. Also guards the 6-tuple fm_rows unpacking — the sibling
        metrics must still map from their correct positions."""
        from sales_app.services import UserFinancialStatus
        data = _level2_combined_data_list()
        with patch("sales_app.services.FinancialMetrics") as mock_fm, \
                patch("sales_app.services.FhaCalculation") as mock_fha, \
                patch(
                    "sales_app.services.soft_pull_heloc_totals_from_entries",
                    return_value=None,
                ), \
                patch("sales_app.services.get_base_rate", return_value=0.0575), \
                patch("sales_app.services.get_cpi_data_for_year", return_value={}):
            # (metrics_id, open_accounts_count, credit_card_utilization,
            #  debt_to_income, public_records_collections, refinance_count)
            mock_fm.objects.filter.return_value.values_list.return_value.order_by.return_value = [
                (1, 10, 50, 40, 3, 5),
            ]
            mock_fha.objects.filter.return_value.first.return_value = None
            ufs = UserFinancialStatus(data)
        calc = ufs.to_dict().get("calculatedData") or {}
        self.assertEqual(calc.get("refinanceCount"), 5)
        # 6-tuple unpacking sanity: siblings still map from correct positions.
        self.assertEqual(calc.get("openAccountsCount"), 10)
        self.assertEqual(calc.get("publicRecordsAndCollections"), 3)

    def test_refinance_count_absent_is_none(self):
        """No financial_metrics rows -> refinanceCount is None (NaN downstream)."""
        from sales_app.services import UserFinancialStatus
        data = _level2_combined_data_list()
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(data)
        calc = ufs.to_dict().get("calculatedData") or {}
        self.assertIsNone(calc.get("refinanceCount"))

    def test_bankcard_balance_param_is_source_of_truth_for_balance(self):
        """Expand/contract (EXSTNGIMPL-217): the bankcardTradeBalance export (which
        also feeds split_revolving) comes from the NEW bankcard_balance column value
        passed in by name, NOT from data[36] (the legacy BC01 trade COUNT). NULL ->
        None -> split_revolving falls back to status-quo."""
        from sales_app.services import UserFinancialStatus
        data = _level2_combined_data_list()
        data[36] = 99  # legacy count column value: must be IGNORED for the balance
        with _mock_user_financial_status_db_dependencies():
            ufs_with = UserFinancialStatus(data, bankcard_balance=8000)
            ufs_null = UserFinancialStatus(data, bankcard_balance=None)
        self.assertEqual(ufs_with.financial_data["bankcardTradeBalance"], 8000.0)
        self.assertIsNone(ufs_null.financial_data["bankcardTradeBalance"])

    def test_second_mortgage_params_are_source_of_truth(self):
        """EXSTNGIMPL-259: second mortgage fields are passed by name, not positional."""
        from sales_app.services import UserFinancialStatus
        data = _level2_combined_data_list()
        data.extend([0] * 7)  # room for indices 53–59
        data[56] = 1
        data[57] = 2
        data[58] = 3
        data[59] = 4
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(
                data,
                second_mortgage_balance=75000,
                second_mortgage_monthly_payment=550,
                second_mortgage_current_rate=7.5,
                second_mortgage_term_length=360,
            )
        self.assertEqual(ufs.financial_data["secondMortgageBalance"], 75000.0)
        self.assertEqual(ufs.financial_data["secondMortgageMonthlyPayment"], 550.0)
        self.assertEqual(ufs.financial_data["secondMortgageCurrentRate"], 7.5)
        self.assertEqual(ufs.financial_data["secondMortgageTermLength"], 360.0)


class TestGetCPIData(TestCase):
    pass  # TODO: Add unit tests for get_cpi_data_for_year"


class TestBaseRateCalculations(TestCase):
    """Tests for BaseRate LEVEL_MAPPING and ChangeBaseRateForm."""
    databases = ['default', 'for_auth']

    def setUp(self):
        # The test runner seeds every product's row (test_runner.py); these
        # tests exercise the model and form from an empty table.
        BaseRate.objects.all().delete()

    def test_level_mapping_returns_valid_string_for_all_levels(self):
        """Verify LEVEL_MAPPING.get(level, 'cashout') returns a valid BaseRate client_type string."""
        valid_types = {choice[0] for choice in BaseRate.LEVEL_CHOICES}

        # Valid levels should return their mapped string
        for level in [1, 2, 3, 4, 5, 6, 7]:
            result = LEVEL_MAPPING.get(level, "cashout")
            self.assertIn(result, valid_types, f"Level {level} mapped to invalid type '{result}'")

        # Invalid/missing levels should fall back to "cashout"
        for level in [None, 0, 99, -1, "invalid"]:
            result = LEVEL_MAPPING.get(level, "cashout")
            self.assertEqual(result, "cashout", f"Level {level} should default to 'cashout', got '{result}'")

    def test_base_rate_form_has_percentage_field(self):
        """Verify ChangeBaseRateForm includes base_rate_percentage with correct initial value."""
        base_rate = BaseRate.objects.create(
            client_type="cashout",
            base_rate=Decimal("0.065")
        )
        form = ChangeBaseRateForm(instance=base_rate)

        self.assertIn("base_rate_percentage", form.fields)
        self.assertEqual(form.fields["base_rate_percentage"].initial, "6.5")

    def test_base_rate_form_save_converts_percentage_to_decimal(self):
        """Verify form save converts percentage (7.25) to decimal (0.0725) in DB."""
        base_rate = BaseRate.objects.create(
            client_type="cashout",
            base_rate=Decimal("0.065")
        )
        form = ChangeBaseRateForm(
            data={"base_rate_percentage": "7.25"},
            instance=base_rate
        )
        self.assertTrue(form.is_valid(), f"Form errors: {form.errors}")
        saved = form.save()
        saved.refresh_from_db()
        self.assertEqual(saved.base_rate, Decimal("0.0725"))


class TestSplitRevolving(SimpleTestCase):
    """split_revolving separates revolving into (card, heloc) portions.

    Conservative rule: only peel out HELOC when bankcard is known (> 0).
    """

    def test_known_bankcard_smaller_than_revolving(self):
        card, heloc = split_revolving(100000.0, 6000.0)
        self.assertEqual(card, 6000.0)
        self.assertEqual(heloc, 94000.0)

    def test_known_bankcard_preserves_total(self):
        card, heloc = split_revolving(100000.0, 6000.0)
        self.assertAlmostEqual(card + heloc, 100000.0, places=6)

    def test_null_bankcard_is_status_quo(self):
        card, heloc = split_revolving(50000.0, None)
        self.assertEqual(card, 50000.0)
        self.assertEqual(heloc, 0.0)

    def test_zero_bankcard_is_status_quo(self):
        card, heloc = split_revolving(50000.0, 0)
        self.assertEqual(card, 50000.0)
        self.assertEqual(heloc, 0.0)

    def test_bankcard_greater_than_revolving_is_clamped(self):
        card, heloc = split_revolving(5000.0, 8000.0)
        self.assertEqual(card, 5000.0)
        self.assertEqual(heloc, 0.0)

    def test_none_revolving_returns_zeros(self):
        card, heloc = split_revolving(None, 6000.0)
        self.assertEqual(card, 0.0)
        self.assertEqual(heloc, 0.0)

    def test_negative_revolving_clamped_to_zero(self):
        card, heloc = split_revolving(-100.0, 0)
        self.assertEqual(card, 0.0)
        self.assertEqual(heloc, 0.0)


class TestFindHelocInterest(SimpleTestCase):
    """find_heloc_interest_over_30_years prices a HELOC at 9%, not 22%."""

    def test_zero_balance_returns_zero(self):
        self.assertEqual(find_heloc_interest_over_30_years(0), 0.0)

    def test_none_balance_returns_zero(self):
        self.assertEqual(find_heloc_interest_over_30_years(None), 0.0)

    def test_typical_balance_is_positive(self):
        self.assertGreater(find_heloc_interest_over_30_years(94000.0), 0.0)

    def test_heloc_cheaper_than_credit_card_same_balance(self):
        # 9% home-equity must cost less interest than 22% credit card.
        balance = 94000.0
        heloc = find_heloc_interest_over_30_years(balance)
        card = find_credit_card_interest_30_years(balance)
        self.assertLess(heloc, card)


class TestFindTotalInterestPaidWithHeloc(SimpleTestCase):
    """find_total_interest_paid accepts an optional heloc_interest term."""

    def _base_args(self):
        # mortgage, rate, term, car_bal, car_pmt, other_bal, other_pmt, cc_int
        return (0, 0, 0, 0, 0, 0, 0, 1000.0)

    def test_heloc_defaults_to_zero_backward_compatible(self):
        # Existing callers that pass 8 positional args are unaffected.
        total = find_total_interest_paid(*self._base_args())
        self.assertAlmostEqual(total, 1000.0, places=6)

    def test_heloc_interest_is_added(self):
        total = find_total_interest_paid(*self._base_args(), heloc_interest=500.0)
        self.assertAlmostEqual(total, 1500.0, places=6)

    def test_none_heloc_treated_as_zero(self):
        total = find_total_interest_paid(*self._base_args(), heloc_interest=None)
        self.assertAlmostEqual(total, 1000.0, places=6)

    def test_split_lowers_total_vs_full_revolving_at_card_rate(self):
        # Regression for the bug: a known-bankcard HELOC user's total interest
        # must be LESS than charging the whole revolving at 22%.
        revolving, bankcard = 100000.0, 6000.0
        old_total = find_total_interest_paid(
            0, 0, 0, 0, 0, 0, 0,
            find_credit_card_interest_30_years(revolving),  # whole revolving @22%
        )
        card, heloc = split_revolving(revolving, bankcard)
        new_total = find_total_interest_paid(
            0, 0, 0, 0, 0, 0, 0,
            find_credit_card_interest_30_years(card),       # bankcard @22%
            heloc_interest=find_heloc_interest_over_30_years(heloc),  # rest @9%
        )
        self.assertLess(new_total, old_total)

    def test_null_bankcard_total_unchanged(self):
        # NULL bankcard: split is a no-op, so total equals the old behavior.
        revolving = 50000.0
        old_total = find_total_interest_paid(
            0, 0, 0, 0, 0, 0, 0,
            find_credit_card_interest_30_years(revolving),
        )
        card, heloc = split_revolving(revolving, None)
        new_total = find_total_interest_paid(
            0, 0, 0, 0, 0, 0, 0,
            find_credit_card_interest_30_years(card),
            heloc_interest=find_heloc_interest_over_30_years(heloc),
        )
        self.assertAlmostEqual(new_total, old_total, places=6)


class TestFindTotalInterestPaidWithSecondMortgage(SimpleTestCase):
    """find_total_interest_paid includes optional second-mortgage interest."""

    def test_second_mortgage_interest_is_added(self):
        base = find_total_interest_paid(200000, 4.0, 360, 0, 0, 0, 0, 0)
        with_second = find_total_interest_paid(
            200000,
            4.0,
            360,
            0,
            0,
            0,
            0,
            0,
            second_mortgage_balance=50000,
            second_mortgage_rate=7.5,
            second_mortgage_term=360,
        )
        self.assertGreater(with_second, base)


class TestFhaNewMonthlyPayment(SimpleTestCase):
    """MIP is added on top of amortized P&I and is not amortized (pipeline parity)."""

    def test_adds_monthly_mip_to_amortized_payment(self):
        result = fha_new_monthly_payment(amortized_payment=1973.93, monthly_mip=124.63)
        self.assertAlmostEqual(result, 2098.56, places=2)

    def test_zero_mip_is_just_the_amortized_payment(self):
        result = fha_new_monthly_payment(amortized_payment=1500.0, monthly_mip=0.0)
        self.assertAlmostEqual(result, 1500.0, places=2)

    def test_end_to_end_fha_payment_for_financed_loan(self):
        # Real FHA borrower 348286: financed loan 304,337.26 @ 6.75% (FHA base),
        # 360 months, monthly MIP 124.63 -> 2098.56/mo.
        amortized = calculate_payment_without_escrow(
            annual_interest_rate=0.0675,
            loan_amount=304337.26,
            total_periods=360,
        )
        result = fha_new_monthly_payment(amortized_payment=amortized, monthly_mip=124.63)
        self.assertAlmostEqual(result, 2098.56, places=2)


class TestFhaBaseRate(SimpleTestCase):
    """FHA borrowers must price off the 'fha' base_rates row, regardless of level."""

    @patch("sales_app.services.BaseRate.objects.get")
    def test_level_fha_looks_up_fha_client_type(self, mock_get):
        mock_get.return_value = SimpleNamespace(base_rate=Decimal("0.06750"))
        rate = get_base_rate(LEVEL_FHA)
        mock_get.assert_called_once_with(client_type="fha")
        self.assertAlmostEqual(rate, 0.0675, places=5)

    @patch("sales_app.services.BaseRate.objects.get")
    def test_irrrl_looks_up_irrrl_client_type(self, mock_get):
        # Guards the mapping: level 2 must NOT resolve to the fha row.
        mock_get.return_value = SimpleNamespace(base_rate=Decimal("0.05750"))
        rate = get_base_rate(2)
        mock_get.assert_called_once_with(client_type="irrrl")
        self.assertAlmostEqual(rate, 0.0575, places=5)


class TestTaxSavingsDeltaFloor(SimpleTestCase):
    """Lower GoodLoan rate reduces deductible interest; never show negative tax savings."""

    def test_raw_delta_matches_rate_spread_for_152443_fixture(self):
        balance = 277127.0
        property_taxes = 0.0
        goodloan = monthly_tax_savings(balance, 0.0675, property_taxes)
        current = monthly_tax_savings(balance, 0.0695, property_taxes)
        self.assertAlmostEqual(goodloan - current, -11.085, places=2)

    def test_floored_delta_keeps_headline_at_payment_reduction(self):
        payment_reduction = 1572.16
        raw_delta = -11.085
        floored = max(raw_delta, 0.0)
        headline = total_monthly_savings_with_tax(payment_reduction, floored)
        self.assertEqual(floored, 0.0)
        self.assertAlmostEqual(headline, 1572.16, places=2)


class TestCalculateLtvUnvaluedHome(SimpleTestCase):
    """EXSTNGIMPL-315: calculate_ltv must not divide by an unknown home value.

    The builders normalise a NULL home_market_value to 0, so an unvalued home
    reached ``loan_amount / home_price`` and raised ZeroDivisionError. In
    production user 157268 (home_market_value and mortgage_overall_balance both
    NULL) could not be opened at all, and the failure also blocked every deploy
    from beanstalk because it broke a test in test_soft_pull_update.
    """

    def test_normal_home_price_is_unchanged(self):
        self.assertAlmostEqual(calculate_ltv(200000.0, 400000.0), 0.5, places=6)

    def test_ltv_can_still_exceed_the_surcharge_threshold(self):
        self.assertGreater(calculate_ltv(380000.0, 400000.0), 0.9)

    def test_zero_home_price_does_not_raise(self):
        self.assertEqual(calculate_ltv(250000.0, 0), 1.0)

    def test_none_home_price_does_not_raise(self):
        self.assertEqual(calculate_ltv(250000.0, None), 1.0)

    def test_negative_home_price_does_not_raise(self):
        self.assertEqual(calculate_ltv(250000.0, -1.0), 1.0)

    def test_unvalued_home_is_priced_conservatively_not_generously(self):
        """The fallback must sit above the 0.9 surcharge, not below it.

        calculate_new_rate only reads the ratio as ``if ltv > 0.9``. Returning
        0.0 for an unvalued home would hand the borrower the best available
        rate on collateral we cannot value -- the opposite of conservative.
        """
        unvalued = calculate_ltv(250000.0, 0)
        self.assertGreater(unvalued, 0.9)
        # and stays inside the domain calculate_total_cash_available validates
        self.assertLessEqual(unvalued, 1.0)


class TestUnavailableSentinelBlanking(SimpleTestCase):
    """EXSTNGIMPL-315: a -1 'could not compute' marker must not look like a figure.

    Helpers in services.py signal failure by returning -1 across 25 sites, and
    those values reach calculatedData unchanged, where -1 is indistinguishable
    from a real dollar amount or day count. Roughly 22% of clients carry at
    least one. Nothing renders them today -- the book's scenario-2 card is
    wrapped in {% if flagScenario2 == True %} -- so this is hygiene against the
    next consumer of these keys.
    """

    def _blank(self, calculated):
        # Exercise the method without running the heavy __init__.
        ufs = UserFinancialStatus.__new__(UserFinancialStatus)
        return ufs._blank_unavailable_values(calculated)

    def test_scenario2_blanked_when_flag_is_false(self):
        out = self._blank({
            "flagScenario2": False, "extraCashWithScenario2": -1,
            "termWithScenario2": -1, "savingsWithScenario2": -1})
        self.assertIsNone(out["extraCashWithScenario2"])
        self.assertIsNone(out["termWithScenario2"])
        self.assertIsNone(out["savingsWithScenario2"])

    def test_scenario2_preserved_when_flag_is_true(self):
        out = self._blank({
            "flagScenario2": True, "extraCashWithScenario2": 50000.0,
            "termWithScenario2": 282, "savingsWithScenario2": 511.55})
        self.assertEqual(out["extraCashWithScenario2"], 50000.0)
        self.assertEqual(out["termWithScenario2"], 282)
        self.assertEqual(out["savingsWithScenario2"], 511.55)

    def test_scenario2_uses_the_flag_not_the_value(self):
        """A legitimate 0 must survive; the flag is the authoritative signal."""
        out = self._blank({
            "flagScenario2": True, "extraCashWithScenario2": 0,
            "termWithScenario2": 0, "savingsWithScenario2": 0})
        self.assertEqual(out["extraCashWithScenario2"], 0)

    def test_sentinel_day_field_is_blanked(self):
        out = self._blank({"flagScenario2": True,
                           "eachDayReductionSavesInInterest": -1})
        self.assertIsNone(out["eachDayReductionSavesInInterest"])

    def test_legitimate_negative_is_preserved(self):
        """User 218130 genuinely computes -3.33 days; only exact -1 is a marker."""
        out = self._blank({"flagScenario2": True, "oneDollarSavesDays": -3.327})
        self.assertAlmostEqual(out["oneDollarSavesDays"], -3.327, places=3)

    def test_compounded_product_is_blanked(self):
        """Two sentinels multiply to a plausible +1; the product must not survive.

        soOneDollarYouPutIntoLoanPayment is days * interest, computed upstream,
        so -1 * -1 yields 1 -- a failure disguised as a real figure.
        """
        out = self._blank({
            "flagScenario2": True, "oneDollarSavesDays": -1,
            "eachDayReductionSavesInInterest": -1,
            "soOneDollarYouPutIntoLoanPayment": 1})
        self.assertIsNone(out["soOneDollarYouPutIntoLoanPayment"])

    def test_product_preserved_when_both_inputs_are_real(self):
        out = self._blank({
            "flagScenario2": True, "oneDollarSavesDays": 6.03,
            "eachDayReductionSavesInInterest": 16.66,
            "soOneDollarYouPutIntoLoanPayment": 100.48})
        self.assertAlmostEqual(out["soOneDollarYouPutIntoLoanPayment"], 100.48, places=2)

    def test_flag_itself_is_never_blanked(self):
        """The template reads flagScenario2; False must stay False, not None."""
        out = self._blank({"flagScenario2": False})
        self.assertIs(out["flagScenario2"], False)

    def test_booleans_are_not_treated_as_sentinels(self):
        ufs = UserFinancialStatus.__new__(UserFinancialStatus)
        self.assertFalse(ufs._is_unavailable_sentinel(True))
        self.assertFalse(ufs._is_unavailable_sentinel(False))
        self.assertFalse(ufs._is_unavailable_sentinel(None))
        self.assertTrue(ufs._is_unavailable_sentinel(-1))
        self.assertTrue(ufs._is_unavailable_sentinel(-1.0))

    def test_blanking_is_idempotent(self):
        data = {"flagScenario2": False, "extraCashWithScenario2": -1}
        once = self._blank(dict(data))
        twice = self._blank(once)
        self.assertEqual(once, twice)


def _equity_combined_data_list(home_value, purchase_price, original_loan, current_balance):
    """Positional list for the equity-graph block, with the four inputs it reads.

    Starts from the level-2 fixture because it is the known-good minimal list;
    the equity block does not branch on level.
    """
    data = _level2_combined_data_list()
    data[15] = home_value
    data[16] = purchase_price
    data[23] = current_balance
    data[24] = original_loan
    data[26] = current_balance  # mortgageHighestBalance, kept consistent
    return data


class TestEquityBreakdown(TestCase):
    """The equity graph's two pieces must add up to the equity headline.

    calculatedData feeds the graph downPayment / equityThroughPayments /
    equityThroughOwnership next to totalAvailableEquity. Measuring "through
    payments" from original_loan_amount -- the balance the day the loan funded
    -- left the buyer's own down payment in no bucket at all.

    User 346868 is the reported case, real prod row: $1,036,433 home bought for
    $630,000 in 2021 on a $548,250 loan, now down to $495,924. Their $81,750
    down payment appeared nowhere, so the pieces came up $81,750 short of the
    $540,509 headline.
    """

    USER_346868 = dict(
        home_value=1036433.0,
        purchase_price=630000.0,
        original_loan=548250.0,
        current_balance=495924.0,
    )

    def _calc(self, **kwargs):
        from sales_app.services import UserFinancialStatus
        data = _equity_combined_data_list(**kwargs)
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(data)
        return ufs.to_dict()["calculatedData"]

    def test_user_346868_equity_through_payments_includes_the_down_payment(self):
        calc = self._calc(**self.USER_346868)
        # $81,750 down + $52,326 of principal paid since
        self.assertAlmostEqual(calc["equityThroughPayments"], 134076.0, places=2)

    def test_user_346868_pieces_add_up_to_total_available_equity(self):
        calc = self._calc(**self.USER_346868)
        self.assertAlmostEqual(calc["totalAvailableEquity"], 540509.0, places=2)
        self.assertAlmostEqual(
            calc["equityThroughPayments"] + calc["equityThroughOwnership"],
            calc["totalAvailableEquity"],
            places=2,
            msg="the graph's pieces must reconstruct the headline equity figure",
        )

    def test_user_346868_down_payment_is_still_reported_separately(self):
        calc = self._calc(**self.USER_346868)
        self.assertAlmostEqual(calc["downPayment"], 81750.0, places=2)

    def test_user_346868_appreciation_is_unchanged(self):
        """Ownership equity stays what it always was: value today minus what they paid."""
        calc = self._calc(**self.USER_346868)
        self.assertAlmostEqual(calc["equityThroughOwnership"], 406433.0, places=2)

    def test_cash_out_refi_does_not_count_withdrawn_cash_as_equity(self):
        """Balance above the purchase price means their own money is back out again.

        89,239 prod clients have original_loan_amount above purchase_price.
        Measuring from the loan counted the cash they took out as equity they
        had built.
        """
        calc = self._calc(
            home_value=400000.0,
            purchase_price=200000.0,
            original_loan=350000.0,
            current_balance=300000.0,
        )
        self.assertAlmostEqual(calc["totalAvailableEquity"], 100000.0, places=2)
        self.assertAlmostEqual(calc["equityThroughPayments"], 0.0, places=2)
        self.assertAlmostEqual(
            calc["equityThroughPayments"] + calc["equityThroughOwnership"],
            calc["totalAvailableEquity"],
            places=2,
        )

    def test_home_worth_less_than_purchase_price_reports_no_appreciation(self):
        calc = self._calc(
            home_value=250000.0,
            purchase_price=300000.0,
            original_loan=280000.0,
            current_balance=200000.0,
        )
        self.assertAlmostEqual(calc["totalAvailableEquity"], 50000.0, places=2)
        self.assertAlmostEqual(calc["equityThroughOwnership"], 0.0, places=2)
        self.assertAlmostEqual(calc["equityThroughPayments"], 50000.0, places=2)

    def test_missing_purchase_price_falls_back_to_principal_paid(self):
        """34,027 prod clients have no purchase price; principal paid is still known.

        Without it the split is unknowable, but the pieces must still not add up
        to more equity than the client has.
        """
        calc = self._calc(
            home_value=400000.0,
            purchase_price=0.0,
            original_loan=300000.0,
            current_balance=250000.0,
        )
        self.assertAlmostEqual(calc["totalAvailableEquity"], 150000.0, places=2)
        self.assertAlmostEqual(calc["equityThroughPayments"], 50000.0, places=2)
        self.assertAlmostEqual(calc["equityThroughOwnership"], 100000.0, places=2)

    def test_no_piece_is_ever_negative(self):
        calc = self._calc(
            home_value=200000.0,
            purchase_price=300000.0,
            original_loan=300000.0,
            current_balance=280000.0,
        )
        self.assertGreaterEqual(calc["equityThroughPayments"], 0)
        self.assertGreaterEqual(calc["equityThroughOwnership"], 0)
        self.assertGreaterEqual(calc["downPayment"], 0)


def _two_property_combined_data_list(overall_balance, highest_balance, home_value=500000.0):
    """Positional list for a client whose mortgage debt spans two properties.

    calculate_soft_pull_totals (views.py:7088-7094) writes two consistent pairs:
    mortgageOverallBalance is the SUM over every mortgage tradeline and
    mortgageHighestBalance is the MAX over that same set. A client with a
    $300,000 lien on the home they live in and a $100,000 lien on a rental
    therefore has overall=400,000 and highest=300,000.

    The level-2 fixture is the known-good minimal list; the equity block does
    not branch on level.
    """
    data = _level2_combined_data_list()
    data[15] = home_value
    data[16] = 0.0            # no purchase price: keeps the ownership/payments
    data[24] = 0.0            # split out of these assertions entirely
    data[23] = overall_balance
    data[26] = highest_balance
    return data


class TestSubjectPropertyUsesHighestBalance(TestCase):
    """Figures describing THIS home must be built from the lien on THIS home.

    mortgageOverallBalance is a portfolio total across every mortgage the client
    carries. Feeding it to math whose other inputs describe a single loan --
    mortgageCurrentRate, mortgageTermLength, originalLoanDate -- mixes the two
    pairs and produces a per-property figure computed from a multi-property sum.

    16,423 prod clients (7.17% of financial_status) have overall > highest, a
    median $74,655 apart, and these figures reach client-facing PDFs.

    EXSTNGIMPL-313 already moved new-loan sizing onto mortgageHighestBalance
    (services.py:2528, client_types.py:153-166). These two surfaces never got
    the same treatment.
    """

    SUBJECT_LIEN = 300000.0
    RENTAL_LIEN = 100000.0
    PORTFOLIO = SUBJECT_LIEN + RENTAL_LIEN
    HOME_VALUE = 500000.0

    def _calc(self, overall_balance, highest_balance):
        from sales_app.services import UserFinancialStatus
        data = _two_property_combined_data_list(
            overall_balance=overall_balance,
            highest_balance=highest_balance,
            home_value=self.HOME_VALUE,
        )
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(data)
        return ufs.to_dict()["calculatedData"]

    def _two_property(self):
        return self._calc(self.PORTFOLIO, self.SUBJECT_LIEN)

    def _one_property(self):
        return self._calc(self.SUBJECT_LIEN, self.SUBJECT_LIEN)

    # --- totalAvailableEquity -------------------------------------------

    def test_available_equity_ignores_debt_on_another_property(self):
        """Equity in this home is its value minus the lien on it.

        Subtracting the rental's $100,000 understates this home's equity by
        exactly that much, which shrinks the cash-out story we show the client.
        """
        calc = self._two_property()
        self.assertAlmostEqual(
            calc["totalAvailableEquity"],
            self.HOME_VALUE - self.SUBJECT_LIEN,
            places=2,
        )

    def test_available_equity_unchanged_for_a_single_mortgage_client(self):
        """The 92.8% of clients with one mortgage must see no movement."""
        calc = self._one_property()
        self.assertAlmostEqual(
            calc["totalAvailableEquity"],
            self.HOME_VALUE - self.SUBJECT_LIEN,
            places=2,
        )

    # --- monthlyHomeEquityCurrently -------------------------------------

    def test_monthly_equity_created_ignores_debt_on_another_property(self):
        """Paired with remaining_term, which comes from the subject loan alone.

        Asserted against the single-mortgage client rather than a literal: the
        remaining term is derived from originalLoanDate and so moves with the
        calendar.
        """
        self.assertAlmostEqual(
            self._two_property()["monthlyHomeEquityCurrently"],
            self._one_property()["monthlyHomeEquityCurrently"],
            places=2,
            msg="a rental's mortgage must not change the equity built in this home",
        )

    # --- guard for the malformed rows -----------------------------------

    def test_missing_highest_balance_falls_back_to_the_portfolio_total(self):
        """4 prod rows have highest = 0 with overall > 0.

        calculate_home_equity_created_monthly returns the sentinel -1 for a
        loan_amount of 0, which would render as "$-1/mo" on a client's PDF.
        Falling back to overall keeps a sane figure for a malformed row.
        """
        calc = self._calc(overall_balance=self.SUBJECT_LIEN, highest_balance=0.0)
        self.assertAlmostEqual(
            calc["totalAvailableEquity"],
            self.HOME_VALUE - self.SUBJECT_LIEN,
            places=2,
        )
        self.assertGreater(calc["monthlyHomeEquityCurrently"], 0)


class TestAprD3(SimpleTestCase):
    """Audit D3, Salvador 2026-10-19: the VA funding fee is assumed waived for
    the APR; FHA MIP (upfront and monthly) always counts toward it.

    Expected APRs were computed independently at 50-digit Decimal precision:
    P&I from the closed-form annuity, then the monthly rate found by bisection
    on the present value of the payment stream, times 12.
    """

    def _ufs(self, **attrs):
        from sales_app.services import UserFinancialStatus

        ufs = UserFinancialStatus.__new__(UserFinancialStatus)
        defaults = dict(
            is_home_equity_loan=False,
            va_funding_fee=0.0,
            fha_ufmip=0.0,
            fha_monthly_mip=0.0,
            fha_details=None,
            fha_mip_duration=None,
            estimated_closing_cost=0.0,
            new_payment_without_escrow=0.0,
        )
        defaults.update(attrs)
        for name, value in defaults.items():
            setattr(ufs, name, value)
        return ufs

    def test_conventional_is_unchanged_by_the_fix(self):
        """$300k at 7.25%: 4% prepaid charges, constant payment."""
        ufs = self._ufs(new_loan_amount=300_000, new_rate_goodloan=0.0725)
        self.assertAlmostEqual(ufs.calculate_apr(360), 0.0766576739, places=8)

    def test_va_funding_fee_is_waived(self):
        """$400k base + 2.15% fee financed: the APR is the base loan's, 7.1532%."""
        with_fee = self._ufs(
            new_loan_amount=408_600, va_funding_fee=8_600, new_rate_goodloan=0.0675
        )
        without = self._ufs(new_loan_amount=400_000, new_rate_goodloan=0.0675)
        self.assertAlmostEqual(with_fee.calculate_apr(360), 0.0715320070, places=8)
        self.assertAlmostEqual(
            with_fee.calculate_apr(360), without.calculate_apr(360), places=10
        )

    def test_fha_upfront_and_life_of_loan_mip_count(self):
        """FHA $300k base, $5,250 UFMIP financed, 6.5%, $137.50/mo MIP for life.

        The old method gave 7.5891%: UFMIP counted as cash to the borrower."""
        ufs = self._ufs(
            new_loan_amount=305_250,
            fha_ufmip=5_250,
            fha_monthly_mip=137.50,
            fha_details=SimpleNamespace(),
            fha_mip_duration="life of loan",
            new_rate_goodloan=0.065,
        )
        self.assertAlmostEqual(ufs.calculate_apr(360), 0.0776818530, places=8)

    def test_fha_eleven_year_mip_stops_after_132_payments(self):
        ufs = self._ufs(
            new_loan_amount=305_250,
            fha_ufmip=5_250,
            fha_monthly_mip=137.50,
            fha_details=SimpleNamespace(),
            fha_mip_duration="11 years",
            new_rate_goodloan=0.065,
        )
        self.assertAlmostEqual(ufs.calculate_apr(360), 0.0750980398, places=8)

    def test_apr_is_none_when_nothing_is_financed(self):
        ufs = self._ufs(new_loan_amount=0, new_rate_goodloan=0.0725)
        self.assertIsNone(ufs.calculate_apr(360))

    def test_solver_round_trips_a_known_rate(self):
        from sales_app.services import annual_percentage_rate

        payment = calculate_payment_without_escrow(0.06, 200_000, 360)
        self.assertAlmostEqual(
            annual_percentage_rate(200_000, payment, 360), 0.06, places=10
        )


class TestConformingLoanLimitD11(TestCase):
    """Audit D11: the high-balance line is the conforming baseline in force on
    the pricing date, not 806,500 (the 2025 limit) hardcoded. Each year's limit
    takes effect on October 1 of the year before (Salvador, 2026-10-19). The
    rows live in conforming_loan_limits, edited on the Base Rates page."""

    def test_limit_follows_the_effective_date(self):
        from datetime import date

        from sales_app.loan_limits import conforming_loan_limit

        self.assertEqual(conforming_loan_limit(date(2025, 9, 30)), 806_500)
        self.assertEqual(conforming_loan_limit(date(2025, 10, 1)), 832_750)
        self.assertEqual(conforming_loan_limit(date(2026, 1, 1)), 832_750)
        self.assertEqual(conforming_loan_limit(date(2026, 10, 19), "HI"), 1_249_125)

    def test_a_stale_table_keeps_the_newest_limit_and_warns(self):
        from datetime import date

        from sales_app.loan_limits import conforming_loan_limit

        from sales_app import loan_limits

        loan_limits._warned_stale.clear()
        with self.assertLogs("sales_app.loan_limits", level="WARNING"):
            self.assertEqual(conforming_loan_limit(date(2026, 10, 1)), 832_750)

    def test_a_row_added_to_the_table_prices_from_its_date_without_a_warning(self):
        from datetime import date

        from sales_app import loan_limits
        from sales_app.loan_limits import conforming_loan_limit
        from sales_app.models import ConformingLoanLimit

        # Not FHFA's 2027 figures: a test value.
        ConformingLoanLimit.objects.create(
            effective=date(2026, 10, 1), baseline=900_000, high_baseline=1_350_000
        )
        loan_limits._warned_stale.clear()
        with self.assertNoLogs("sales_app.loan_limits", level="WARNING"):
            self.assertEqual(conforming_loan_limit(date(2026, 9, 30)), 832_750)
            self.assertEqual(conforming_loan_limit(date(2026, 10, 1)), 900_000)
            self.assertEqual(conforming_loan_limit(date(2026, 10, 1), "AK"), 1_350_000)

    def test_an_unreadable_table_prices_from_the_built_in_rows(self):
        from datetime import date

        from django.db import DatabaseError

        from sales_app.loan_limits import conforming_loan_limit

        with patch(
            "sales_app.models.ConformingLoanLimit.objects.values_list",
            side_effect=DatabaseError("no table"),
        ), self.assertLogs("sales_app.loan_limits", level="WARNING"):
            self.assertEqual(conforming_loan_limit(date(2026, 1, 1)), 832_750)

    # High balance is now the rate sheets' own high-balance pricing, switched on
    # by the dated limit (rate-sheet LLPAs, Salvador 2026-10-14). One VA sheet
    # whose only adjustment is a 1-point high-balance hit: par is 6.750 at
    # 100.000, and with the hit the first rung at par is 7.000 (101.000 - 1),
    # so high balance costs +0.250 -- the same quarter point as the old add-on.
    _HIGH_BALANCE_SHEET = {
        "lender": "Test",
        "effective": "2026-10-14T08:00:00-04:00",
        "products": {
            "va_30": [["6.750", "100.000"], ["7.000", "101.000"], ["7.250", "102.000"]]
        },
        "adjustments": [
            {"name": "HB", "value": "-1.000", "when": {"high_balance": True}}
        ],
    }

    def _va_rate(self, loan_amount, as_of, state=None):
        from sales_app.services import calculate_new_rate

        with patch(
            "sales_app.rate_sheets.pricer.load_sheets",
            return_value=(self._HIGH_BALANCE_SHEET,),
        ):
            return calculate_new_rate(
                0.80, loan_amount, 740, 0.0725, state, as_of, family="va"
            )

    def test_2026_loan_between_the_two_limits_is_not_high_balance(self):
        from datetime import date

        on_2026 = self._va_rate(820_000, date(2026, 10, 19))
        on_2025 = self._va_rate(820_000, date(2025, 9, 19))
        self.assertAlmostEqual(on_2026, 0.0725, places=10)
        self.assertAlmostEqual(on_2025, 0.0750, places=10)

    def test_above_the_2026_limit_is_high_balance(self):
        from datetime import date

        self.assertAlmostEqual(self._va_rate(850_000, date(2026, 10, 19)), 0.0750, places=10)
        # AK, HI, GU and VI have the higher baseline.
        self.assertAlmostEqual(
            self._va_rate(850_000, date(2026, 10, 19), "HI"), 0.0725, places=10
        )

    def test_products_without_a_sheet_take_no_high_balance_add_on(self):
        from datetime import date

        from sales_app.services import calculate_new_rate

        rate = calculate_new_rate(0.80, 850_000, 740, 0.0725, as_of=date(2026, 10, 19))
        self.assertAlmostEqual(rate, 0.0725, places=10)
