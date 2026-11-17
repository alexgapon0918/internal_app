"""A quoted loan amount / rate must override the derived figures -- and only
for the client it is set on.

`new_loan_amount()` is always total debt x 1.04 and the rate always comes off
the base_rates grid, so there was nowhere to record what underwriting actually
quoted. The dashboard and the client's PDF kept showing the derived numbers,
which for user 360793 meant a $519,456 loan at 6.75% against a real quote of
$525,000 at 7.375% -- overstating his monthly saving by $257.

The columns are nullable and NULL means "derive exactly as before", so these
tests pin both halves: the override applies when set, and nothing moves when it
is not.
"""

from contextlib import contextmanager
from unittest.mock import patch

from django.test import SimpleTestCase

from sales_app.services import UserFinancialStatus


@contextmanager
def _mocked_db():
    """Same shape as test_services._mock_user_financial_status_db_dependencies."""
    with patch("sales_app.services.FinancialMetrics") as mock_fm:
        mock_fm.objects.filter.return_value.values_list.return_value.order_by.return_value = (
            []
        )
        with patch("sales_app.services.FhaCalculation") as mock_fha:
            mock_fha.objects.filter.return_value.first.return_value = None
            with patch(
                "sales_app.services.soft_pull_heloc_totals_from_entries",
                return_value=None,
            ):
                with patch("sales_app.services.get_base_rate", return_value=0.0675):
                    with patch(
                        "sales_app.services.get_cpi_data_for_year", return_value={}
                    ):
                        yield


def _cashout_data():
    """User 360793's real shape: conventional, $499,477 total debt, $750k home."""
    data = [0] * 53
    data[0] = 360793
    data[1] = "Quoted"
    data[2] = "Terms"
    data[4] = "quoted@example.com"
    data[6] = "196809"
    data[11] = 680
    data[12] = 1
    data[13] = 360793
    data[15] = 750000  # home market value
    data[17] = 13200  # property taxes / yr
    data[20] = 8005  # monthly payment (all)
    data[21] = 175781  # current (non-mortgage) balances
    data[22] = 175781
    data[23] = 323696  # mortgage overall balance
    data[26] = 323696  # mortgage highest balance
    data[27] = 3117
    data[28] = 3117
    data[29] = "20201001"
    data[31] = 3.00  # current rate
    data[32] = 360
    data[34] = 68861  # revolving
    data[35] = 1743
    data[38] = 44585  # installment
    data[39] = 44585
    data[40] = 1129
    data[43] = 62335  # auto
    data[44] = 2016
    data[48] = 360  # new term
    data[50] = 6  # conventional
    data[51] = 1800  # homeowners insurance / yr
    return data


class QuotedTermsTests(SimpleTestCase):
    def test_derived_when_no_quote(self):
        """NULL quote -> unchanged: debt x 1.04 and the base-rate grid."""
        with _mocked_db():
            ufs = UserFinancialStatus(_cashout_data())
        self.assertAlmostEqual(ufs.total_current_balance, 499477.0, places=2)
        self.assertAlmostEqual(ufs.new_loan_amount, 499477.0 * 1.04, places=2)
        self.assertAlmostEqual(ufs.new_rate_goodloan, 0.0675, places=6)

    def test_quoted_loan_amount_overrides(self):
        with _mocked_db():
            ufs = UserFinancialStatus(_cashout_data(), quoted_loan_amount=525000)
        self.assertAlmostEqual(ufs.new_loan_amount, 525000.0, places=2)
        # closing cost is what the quote leaves over the debt it retires
        self.assertAlmostEqual(
            ufs.estimated_closing_cost, 525000.0 - 499477.0, places=2
        )
        # the quote covers the whole debt, so nothing is stranded
        self.assertEqual(ufs.leftover_debt, 0.0)
        self.assertEqual(ufs.leftover_payment, 0.0)

    def test_quoted_rate_overrides_and_is_read_as_percent(self):
        """Stored 7.3750 means 7.375%, matching mortgage_current_rate."""
        with _mocked_db():
            ufs = UserFinancialStatus(_cashout_data(), quoted_rate="7.3750")
        self.assertAlmostEqual(ufs.new_rate_goodloan, 0.07375, places=6)

    def test_quote_flows_into_payment_and_savings(self):
        """The whole point: the payment the client is shown reflects the quote."""
        with _mocked_db():
            derived = UserFinancialStatus(_cashout_data())
            quoted = UserFinancialStatus(
                _cashout_data(), quoted_loan_amount=525000, quoted_rate="7.3750"
            )
        # $525k at 7.375% over 360 = 3,626.04 P&I, + 1,250.00 escrow
        self.assertAlmostEqual(quoted.new_payment_without_escrow, 3626.04, places=1)
        self.assertAlmostEqual(quoted.monthly_escrow, 1250.0, places=2)
        self.assertAlmostEqual(quoted.total_new_payment_with_escrow, 4876.04, places=1)
        # a dearer loan must reduce the saving, not raise it
        self.assertLess(
            quoted.monthly_savings_without_taxes,
            derived.monthly_savings_without_taxes,
        )

    def test_a_zero_percent_quote_prices_a_positive_payment(self):
        """Audit D13: a rep's 0% quote used to give a negative P&I, which made
        the new payment smaller than the escrow alone and inflated the saving."""
        with _mocked_db():
            zero = UserFinancialStatus(
                _cashout_data(), quoted_loan_amount=525000, quoted_rate="0"
            )
            quoted = UserFinancialStatus(
                _cashout_data(), quoted_loan_amount=525000, quoted_rate="7.3750"
            )
        self.assertAlmostEqual(zero.new_payment_without_escrow, 525000 / 360, places=2)
        self.assertGreater(zero.total_new_payment_with_escrow, zero.monthly_escrow)
        self.assertLess(
            zero.total_new_payment_with_escrow, quoted.total_new_payment_with_escrow
        )

    def test_a_short_quote_strands_debt(self):
        """A quote below the debt leaves a real leftover, not a hard-coded zero."""
        with _mocked_db():
            ufs = UserFinancialStatus(_cashout_data(), quoted_loan_amount=450000)
        self.assertAlmostEqual(ufs.leftover_debt, 499477.0 - 450000.0, places=2)
        self.assertGreater(ufs.leftover_payment, 0.0)

    def test_quote_beats_the_fha_overlay(self):
        """An explicit quote wins over the pipeline's FHA loan figure."""
        fha = type(
            "Fha",
            (),
            {
                "new_offered_loan_amount": 430726.55,
                "monthly_mip": 176.38,
                "ufmip_amount": 7408.07,
                "county_name": "KANE COUNTY",
                "loan_capped": False,
            },
        )()
        with _mocked_db():
            with patch("sales_app.services.FhaCalculation") as mock_fha:
                mock_fha.objects.filter.return_value.first.return_value = fha
                ufs = UserFinancialStatus(_cashout_data(), quoted_loan_amount=525000)
        self.assertAlmostEqual(ufs.new_loan_amount, 525000.0, places=2)
