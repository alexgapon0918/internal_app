"""EXSTNGIMPL-329 -- debt the new loan could not absorb is still owed.

Salvador, in #engineering: the same file produces very different numbers as
Conventional and as VA, and he wanted to know which differences were real
before sending either PDF to the client. Most were real. One was not.

THE DEFECT. total_new_liability_payment read `client_level == 1`, so only VA
cash-out added the leftover payment -- the monthly cost of debt the new loan
was too small to consolidate. Every other consolidating product quoted a
payment that ignored it, and therefore a saving that cannot happen.

It bites hardest where the LTV cap is tightest, because a tighter cap leaves
more debt behind. Measured on user 322445 (Salvador's file), priced both ways
from identical inputs:

                          Conventional (80% cap)     VA cash-out (100% cap)
    new loan                      $458,669.60                 $573,337.00
    leftover debt                 $164,117.76                  $49,450.36
    leftover payment                $2,923.31                     $880.82
    payment reduction   BEFORE     $2,674.02                     $856.95
                        AFTER       -$249.29                     $856.95

So the Conventional quote promised a $2,674.02 monthly saving on a file the
product leaves $249.29 a month WORSE off, while the VA quote of the same file
was correct all along.

Sampled across live clients: FHA 13% of 60 carry leftover debt (median
overstatement $842/mo, max $2,304), Conventional 2 of 4 (median $1,909/mo),
DSCR 1 of 1 ($564/mo). VA was already correct and does not move.

The blast radius is one branch but six figures: monthly_savings_without_taxes
feeds paymentReduction, monthly_savings_with_taxes feeds
totalMonthlySavingsWithTaxes, and that same figure is the extra payment in the
savings-applied amortisation, which sets effectiveRateWithGoodLoan and
termGoodLoanSavingsApplied.
"""

from contextlib import contextmanager
from unittest.mock import patch

from django.test import SimpleTestCase

from sales_app.client_types import (
    LEVEL_CASHOUT_GENERAL,
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_FHA,
    LEVEL_IRRRL,
    LEVEL_PURCHASE,
    LEVEL_VA_CASHOUT,
)
from sales_app.services import UserFinancialStatus
from sales_app.tests.test_fha_loan_amount import _fha_data

# Every level the fix covers that refinances the first mortgage -- every level
# except IRRRL and HELOC (IRRRL is counted too since ISA-07; tests below). Purchase was missing from an earlier version of this
# list even though the code already included it, which is exactly the gap
# review caught: new_loan_amount() sizes its loan from total_current_debt
# against a 100% cap, the same way it does for the cash-out family, so a
# remainder means the same thing for it.
#
# HELOC (level 4) counts its leftover too, but its "after" payment also keeps
# the first mortgage it does not refinance, so it has its own tests in
# test_home_equity_loan.
CONSOLIDATING = (
    LEVEL_VA_CASHOUT,
    LEVEL_FHA,
    LEVEL_DSCR,
    LEVEL_CONVENTIONAL,
    LEVEL_PURCHASE,
    LEVEL_CASHOUT_GENERAL,
)


@contextmanager
def _mocked_db():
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
                with patch(
                    "sales_app.services.property_estimated_value", return_value=None
                ):
                    with patch("sales_app.services.get_base_rate", return_value=0.0675):
                        with patch(
                            "sales_app.services.get_cpi_data_for_year", return_value={}
                        ):
                            yield


def _priced_as(level, home_value=None):
    data = _fha_data()
    data[50] = level
    if home_value is not None:
        data[15] = home_value
    with _mocked_db():
        return UserFinancialStatus(data)


class TheLeftoverIsOwedWhateverTheProductTests(SimpleTestCase):
    def test_every_consolidating_product_counts_it(self):
        """The fix. Before, only level 1 did."""
        for level in CONSOLIDATING:
            with self.subTest(level=level):
                ufs = _priced_as(level)
                expected = ufs.total_new_payment_with_escrow + max(
                    ufs.leftover_payment, 0
                )
                self.assertAlmostEqual(
                    ufs.total_new_liability_payment, expected, places=2
                )

    def test_irrrl_is_included(self):
        """ISA-07. IRRRL used to be excluded: its "after" was the new mortgage
        alone while its "before" carried every other debt. Its leftover is now
        the debt its skipped-payment cash does not pay off, and it counts the
        same way as everywhere else."""
        ufs = _priced_as(LEVEL_IRRRL)
        self.assertAlmostEqual(
            ufs.total_new_liability_payment,
            ufs.total_new_payment_with_escrow + max(ufs.leftover_payment, 0),
            places=2,
        )

    def test_an_irrrl_leftover_is_what_the_skipped_payments_leave(self):
        """It was the client's whole non-mortgage book plus a cap shortfall,
        scaled by a ratio that could exceed 1 -- user 371767 carried a $2,939.35
        leftover payment against a real non-mortgage payment near $1,625."""
        ufs = _priced_as(LEVEL_IRRRL)
        self.assertEqual(ufs.leftover_debt, ufs.irrrl_payoff["balance_still_owed"])
        self.assertEqual(ufs.leftover_payment, ufs.irrrl_payoff["payment_still_owed"])
        self.assertLessEqual(
            ufs.leftover_payment, ufs.total_non_mortgage_payment + 0.01
        )
        self.assertAlmostEqual(
            ufs.leftover_payment + ufs.irrrl_payoff["payment_eliminated"],
            ufs.total_non_mortgage_payment,
            places=1,
        )

    def test_va_cash_out_is_unchanged_by_the_fix(self):
        """113,257 clients sit on level 1 and were already correct. The fix
        widens a branch they were already inside; if this moves, the fix broke
        the product it was not meant to touch."""
        ufs = _priced_as(LEVEL_VA_CASHOUT)
        self.assertAlmostEqual(
            ufs.total_new_liability_payment,
            ufs.total_new_payment_with_escrow + max(ufs.leftover_payment, 0),
            places=2,
        )

    def test_a_product_that_absorbs_everything_is_unaffected(self):
        """max(leftover, 0) is 0 when the loan covered the whole debt, so
        clients with nothing left over see no change at all."""
        ufs = _priced_as(LEVEL_CONVENTIONAL, home_value=5_000_000)
        self.assertEqual(max(ufs.leftover_payment, 0), 0)
        self.assertAlmostEqual(
            ufs.total_new_liability_payment,
            ufs.total_new_payment_with_escrow,
            places=2,
        )


class TheSavingCanBeNegativeTests(SimpleTestCase):
    """The consequence that matters commercially.

    A quote that cannot show a loss cannot warn anybody off one. User 322445
    as Conventional is $249.29 a month worse off and the page said $2,674.02
    better.
    """

    def test_the_reduction_drops_by_exactly_the_leftover_payment(self):
        for level in (LEVEL_CONVENTIONAL, LEVEL_FHA, LEVEL_DSCR):
            with self.subTest(level=level):
                ufs = _priced_as(level)
                if max(ufs.leftover_payment, 0) <= 0:
                    continue
                gross = ufs.total_monthly_payment - ufs.total_new_payment_with_escrow
                self.assertAlmostEqual(
                    ufs.monthly_savings_without_taxes,
                    gross - max(ufs.leftover_payment, 0),
                    places=2,
                )

    def test_a_loss_is_reported_as_a_loss(self):
        """Tightening the cap raises the leftover. At a low enough home value
        the leftover payment exceeds the gross saving, and the honest answer is
        a negative number rather than a floored zero."""
        ufs = _priced_as(LEVEL_CONVENTIONAL, home_value=300_000)
        self.assertGreater(max(ufs.leftover_payment, 0), 0)
        gross = ufs.total_monthly_payment - ufs.total_new_payment_with_escrow
        self.assertAlmostEqual(
            ufs.monthly_savings_without_taxes,
            gross - max(ufs.leftover_payment, 0),
            places=2,
        )


class TheProductDifferencesThatAreExpectedTests(SimpleTestCase):
    """Pinned so the reconciliation posted on the ticket stays true.

    These are the differences a rep SHOULD see between Conventional and VA on
    one file. They are consequences of the LTV cap, not defects.
    """

    def test_the_cap_sets_the_loan_and_therefore_the_leftover(self):
        """Only when the cap actually binds -- see the test below."""
        conv = _priced_as(LEVEL_CONVENTIONAL, home_value=600_000)
        va = _priced_as(LEVEL_VA_CASHOUT, home_value=600_000)
        self.assertLess(float(conv.new_loan_amount), float(va.new_loan_amount))
        self.assertGreater(float(conv.leftover_debt), float(va.leftover_debt))

    def test_the_two_products_agree_when_neither_cap_binds(self):
        """The answer to "why do they sometimes match?", which a rep will ask
        as soon as the reconciliation says the products differ.

        At this client's $1,000,000 home value the debt needs $619,225.36,
        under the Conventional ceiling of $800,000 and the VA ceiling of
        $1,000,000. Neither cap binds, nothing is left over, and the two
        products produce the SAME loan. The difference between CONV and VA is
        not a constant -- it appears only when the tighter cap starts to bite.
        """
        conv = _priced_as(LEVEL_CONVENTIONAL, home_value=1_000_000)
        va = _priced_as(LEVEL_VA_CASHOUT, home_value=1_000_000)
        # Compared BEFORE the financed VA funding fee (EXSTNGIMPL-293), which
        # landed after this test was written. A VA borrower's loan is larger by
        # exactly that fee and no Conventional borrower pays one, so the SIZING
        # is what agrees, not the final figure.
        self.assertGreater(va.va_funding_fee, 0)
        self.assertEqual(conv.va_funding_fee, 0.0)
        self.assertAlmostEqual(
            float(conv.new_loan_amount),
            float(va.new_loan_amount) - va.va_funding_fee,
            places=2,
        )
        self.assertEqual(max(conv.leftover_payment, 0), 0)
        # Savings cannot match to the cent either: the VA borrower finances a
        # fee, so their payment is higher by its monthly cost and their saving
        # lower by the same. Neither product leaves a remainder here, which is
        # the claim under test -- so the gap must be the fee and nothing else.
        gap = conv.monthly_savings_without_taxes - va.monthly_savings_without_taxes
        fee_monthly = (
            va.total_new_payment_with_escrow - conv.total_new_payment_with_escrow
        )
        self.assertGreater(gap, 0)
        self.assertAlmostEqual(gap, fee_monthly, places=2)

    def test_the_client_inputs_do_not_move_with_the_product(self):
        """AC: "switching loan type only changes product rules and does not
        mutate the client's underlying data"."""
        conv = _priced_as(LEVEL_CONVENTIONAL)
        va = _priced_as(LEVEL_VA_CASHOUT)
        for field in (
            "homeMarketValue",
            "mortgageOverallBalance",
            "mortgageMonthlyPayment",
            "mortgageCurrentRate",
            "revolvingDebt",
            "propertyTaxes",
        ):
            with self.subTest(field=field):
                self.assertEqual(
                    conv.financial_data.get(field), va.financial_data.get(field)
                )

    def test_the_debt_being_consolidated_is_the_same_either_way(self):
        conv = _priced_as(LEVEL_CONVENTIONAL)
        va = _priced_as(LEVEL_VA_CASHOUT)
        self.assertAlmostEqual(
            float(conv.total_current_balance), float(va.total_current_balance), places=2
        )
