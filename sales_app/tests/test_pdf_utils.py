"""Tests for benefit narrative (total paid vs rate fallback)."""

import unittest

from sales_app.benefit_narrative import show_effective_rate_benefit_from_totals


class TestShowEffectiveRateBenefitFromTotals(unittest.TestCase):
    def test_lower_effective_but_higher_total_paid_prefers_cash_narrative(self):
        """Requirement edge case: better headline rate, worse total dollars (246261-style)."""
        calculated = {
            "totalCurrentBalance": 334_000.0,
            "totalInterestToBePaid": 264_000.0,
            "newLoanAmountGoodLoan": 347_000.0,
            "interestWithGoodLoanSavingsApplied": 257_000.0,
        }
        # Rate would say "effective win" (blended 4.3 > effective 4.1 → rate_diff_book > 0)
        self.assertFalse(
            show_effective_rate_benefit_from_totals(calculated, rate_diff_book=0.2)
        )

    def test_lower_total_goodloan_still_shows_effective_benefit(self):
        calculated = {
            "totalCurrentBalance": 400_000.0,
            "totalInterestToBePaid": 200_000.0,
            "newLoanAmountGoodLoan": 380_000.0,
            "interestWithGoodLoanSavingsApplied": 150_000.0,
        }
        self.assertTrue(
            show_effective_rate_benefit_from_totals(calculated, rate_diff_book=-1.0)
        )

    def test_equal_totals_shows_effective_benefit(self):
        calculated = {
            "totalCurrentBalance": 300_000.0,
            "totalInterestToBePaid": 200_000.0,
            "newLoanAmountGoodLoan": 400_000.0,
            "interestWithGoodLoanSavingsApplied": 100_000.0,
        }
        self.assertTrue(
            show_effective_rate_benefit_from_totals(calculated, rate_diff_book=-5.0)
        )

    def test_missing_components_falls_back_to_rate_diff_book(self):
        calculated = {
            "totalCurrentBalance": 100.0,
            "totalInterestToBePaid": None,
            "newLoanAmountGoodLoan": 50.0,
            "interestWithGoodLoanSavingsApplied": 25.0,
        }
        self.assertTrue(
            show_effective_rate_benefit_from_totals(calculated, rate_diff_book=0.1)
        )
        self.assertFalse(
            show_effective_rate_benefit_from_totals(calculated, rate_diff_book=-0.1)
        )
