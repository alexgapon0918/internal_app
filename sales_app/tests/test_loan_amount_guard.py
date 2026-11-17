"""
EXSTNGIMPL-160 follow-up: an original_loan_amount the client's payment cannot
support must not be used to synthesise their current mortgage payment.

Background
----------
For level-2 clients the engine recomputes the *current* mortgage payment from
``originalLoanAmount`` whenever that and the term are both present, in
preference to the payment actually on file. When the amount is wrong the
synthesised payment is wrong, and the quoted saving is the gap between that
fiction and our offer.

Two real classes were found in prod on 2026-09-17, 164 clients in total:

* a decimal shift -- 4,645,850 stored for 464,585 (160 clients). Client 196031
  was quoted **$27,020/month** on a $471,276 balance.
* a business loan recorded against the home -- an SBA or credit-union lien in
  *subordinate* position whose face value is a recorded maximum, not a
  disbursement (3 clients). Client 328647 carried $5,000,000 behind a $41,221
  HELOC and was quoted $10,562/month.

The discriminator that separated them, tested against all 164, is the client's
own monthly payment: if the amount were real its principal-and-interest would
be at or below what they pay, because their payment also carries escrow.
Measured across 20,000 clients with a trustworthy rate, a stored payment is a
median 1.38x the true P&I, so P&I above 2x the payment is beyond anything
escrow, PMI and HOA can account for. Every one of the 156 corrected amounts
lands at 1.3x or below, so the threshold rejects nothing real.

2x rather than 3x because of the hard case: 328647's payment was inflated too,
putting his $5,000,000 lien at a ratio of only 2.3. A threshold loose enough
to leave every decimal shift comfortably clear would have passed him.

The guard only ever *declines* an amount. It never invents one: the caller
falls back to the payment on file, which is a real figure.
"""

from decimal import Decimal

from django.test import SimpleTestCase, TestCase

from sales_app.services import (
    LOAN_AMOUNT_PAYMENT_MULTIPLE,
    loan_amount_supported_by_payment,
)
from sales_app.tests.test_services import (
    _level2_combined_data_list,
    _mock_user_financial_status_db_dependencies,
)


class LoanAmountSupportedByPaymentTests(SimpleTestCase):
    """The rule itself, as a pure function."""

    def test_a_normal_loan_is_supported(self):
        """$464,585 at 2.25% is about $1,776 P&I against a $2,707 payment."""
        self.assertTrue(
            loan_amount_supported_by_payment(464585, 2707, 2.25, 360)
        )

    def test_the_decimal_shift_is_rejected(self):
        """The same client's stored 4,645,850 implies about $17,800 a month."""
        self.assertFalse(
            loan_amount_supported_by_payment(4645850, 2707, 2.25, 360)
        )

    def test_a_business_lien_recorded_against_the_home_is_rejected(self):
        """328647: $5,000,000 over 120 months against a $14,115 payment."""
        self.assertFalse(
            loan_amount_supported_by_payment(5000000, 14115, 6.95, 360)
        )

    def test_a_loan_slightly_above_the_payment_is_still_accepted(self):
        """Escrow means P&I legitimately sits near, and can exceed, the payment.

        Rejecting these would discard good data, which is the costlier mistake:
        the fallback is a payment we already have.
        """
        self.assertTrue(
            loan_amount_supported_by_payment(500000, 2600, 5.75, 360)
        )

    def test_decimal_input_is_accepted(self):
        self.assertTrue(
            loan_amount_supported_by_payment(
                Decimal("464585.00"), Decimal("2707.00"), Decimal("2.25"), 360
            )
        )

    def test_an_unusable_payment_means_we_cannot_judge_so_we_accept(self):
        """No payment on file is not evidence against the amount."""
        for payment in (None, 0, -1, "", "n/a"):
            with self.subTest(payment=payment):
                self.assertTrue(
                    loan_amount_supported_by_payment(464585, payment, 2.25, 360)
                )

    def test_an_unusable_rate_means_we_cannot_judge_so_we_accept(self):
        for rate in (None, 0, "", "n/a"):
            with self.subTest(rate=rate):
                self.assertTrue(
                    loan_amount_supported_by_payment(464585, 2707, rate, 360)
                )

    def test_a_missing_amount_is_not_supported(self):
        for amount in (None, 0, -5, "", "n/a"):
            with self.subTest(amount=amount):
                self.assertFalse(
                    loan_amount_supported_by_payment(amount, 2707, 2.25, 360)
                )

    def test_a_bad_term_falls_back_to_thirty_years_rather_than_raising(self):
        for term in (None, 0, -12, "", "n/a"):
            with self.subTest(term=term):
                self.assertTrue(
                    loan_amount_supported_by_payment(464585, 2707, 2.25, term)
                )

    def test_the_threshold_is_the_documented_one(self):
        """Pin the multiple: loosening it silently would re-admit the bug.

        At 3x client 328647 passes, because his payment is inflated as well.
        """
        self.assertEqual(LOAN_AMOUNT_PAYMENT_MULTIPLE, 2.0)


class Level2CurrentPaymentFallsBackTests(TestCase):
    """The engine must not build a current payment from an unsupported amount."""

    def _status(self, original_loan_amount, payment):
        from sales_app.services import UserFinancialStatus

        data = _level2_combined_data_list()
        data[24] = original_loan_amount  # original_loan_amount
        data[27] = payment  # mortgage_monthly_payment
        data[31] = 2.25  # a believable rate
        data[29] = "20210415"
        data[32] = 360  # term
        with _mock_user_financial_status_db_dependencies():
            return UserFinancialStatus(data)

    def test_a_credible_amount_still_drives_the_current_payment(self):
        """Unchanged behaviour: this is the path the guard must not disturb."""
        status = self._status(464585, 2707)
        self.assertGreater(status.current_mortgage_payment, 0)
        # P&I on 464,585 at 2.25% is well below the 2,707 payment.
        self.assertLess(status.current_mortgage_payment, 2707)

    def test_a_decimal_shifted_amount_falls_back_to_the_payment_on_file(self):
        status = self._status(4645850, 2707)
        self.assertEqual(float(status.current_mortgage_payment), 2707.0)

    def test_the_fallback_matches_having_no_amount_at_all(self):
        """The guard should land exactly where a missing amount already lands."""
        self.assertEqual(
            self._status(4645850, 2707).current_mortgage_payment,
            self._status(None, 2707).current_mortgage_payment,
        )
